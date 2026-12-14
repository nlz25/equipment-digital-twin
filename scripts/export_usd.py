# /// script
# requires-python = ">=3.11,<3.12"
# dependencies = ["usd-core==26.11", "numpy==1.26.4"]
# ///
"""Export this skill's GLB + report to a standalone Z-up USDC. No physical properties are inferred."""

import argparse
import hashlib
import json
import os
import struct
import tempfile
from pathlib import Path

# ruff: noqa: E402
for name in [
    "PXR_WORK_THREAD_LIMIT",
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
]:
    os.environ[name] = "1"
import numpy as np
from glb import GENERATOR
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, UsdValidation, Vt

FPS = 24


def unpack(src):
    data = src.read_bytes()
    report = json.loads(src.with_name("report.json").read_text(encoding="utf-8"))
    if hashlib.sha256(data).hexdigest() != report["glb_sha256"]:
        raise ValueError("Model and private report do not match. Rebuild them together.")
    tag, version, size, length, kind = struct.unpack_from("<4sIII4s", data)
    if tag != b"glTF" or version != 2 or size != len(data) or kind != b"JSON":
        raise ValueError("Invalid GLB")
    doc = json.loads(data[20 : 20 + length])
    n, kind = struct.unpack_from("<I4s", data, 20 + length)
    start = 28 + length
    if (
        doc["asset"]["generator"] != GENERATOR
        or kind != b"BIN\0"
        or start + n != size
        or len(doc["buffers"]) != 1
        or "uri" in doc["buffers"][0]
        or len(doc.get("animations", [])) > 1
    ):
        raise ValueError("Only unmodified GLBs from build_twin.py are supported")

    def array(i):
        a = doc["accessors"][i]
        view = doc["bufferViews"][a["bufferView"]]
        width = {"VEC3": 3, "VEC4": 4, "SCALAR": 1}[a["type"]]
        dtype = {5126: "<f4", 5125: "<u4"}[a["componentType"]]
        length = a["count"] * width
        pos = view["byteOffset"]
        if pos < 0 or view["byteLength"] != length * 4 or pos + length * 4 > n:
            raise ValueError("Unsupported GLB accessor")
        return np.frombuffer(data, dtype=dtype, count=length, offset=start + pos).reshape(-1, width)

    return doc, array, len(report["parts"])


def zup(data):
    # Rotate +90° around X. Applying the same basis change to each local
    # translation, mesh and quaternion keeps joint axes Z-up in the local frames.
    return np.ascontiguousarray(np.asarray(data)[..., [0, 2, 1]] * [1, -1, 1], dtype=np.float32)


def materials(stage, doc):
    UsdGeom.Scope.Define(stage, "/Device/Looks")
    result = []
    for i, item in enumerate(doc["materials"]):
        path = f"/Device/Looks/M{i}"
        mat = UsdShade.Material.Define(stage, path)
        mat.GetPrim().SetDisplayName(item["name"])
        shader = UsdShade.Shader.Define(stage, path + "/Surface")
        shader.CreateIdAttr("UsdPreviewSurface")
        pbr = item["pbrMetallicRoughness"]
        r, g, b, a = pbr["baseColorFactor"]
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(r, g, b))
        for key, value in [
            ("opacity", a),
            ("metallic", pbr["metallicFactor"]),
            ("roughness", pbr["roughnessFactor"]),
        ]:
            shader.CreateInput(key, Sdf.ValueTypeNames.Float).Set(value)
        shader.CreateOutput("surface", Sdf.ValueTypeNames.Token)
        mat.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        result.append(mat)
    return result


def build(doc, array):
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    stage.SetFramesPerSecond(FPS)
    stage.SetTimeCodesPerSecond(FPS)
    root = UsdGeom.Xform.Define(stage, "/Device")
    stage.SetDefaultPrim(root.GetPrim())
    mats = materials(stage, doc)
    tracks = {}
    duration = 0.0
    for clip in doc.get("animations", []):
        for ch in clip["channels"]:
            t = ch["target"]
            sampler = clip["samplers"][ch["sampler"]]
            times = array(sampler["input"]).ravel()
            values = array(sampler["output"])
            if len(times) != len(values) or t["path"] not in ("rotation", "translation"):
                raise ValueError("Unsupported track")
            duration = max(duration, float(times[-1]))
            tracks[t["node"]] = (t["path"], times, values)
    if tracks:
        stage.SetStartTimeCode(0)
        stage.SetEndTimeCode(duration * FPS)
    visited = set()

    def emit(i, parent):
        if i in visited:
            raise ValueError("Unexpected multi-parent or cyclic node")
        visited.add(i)
        node = doc["nodes"][i]
        path = parent + "/" + node["name"]
        extras = node.get("extras", {})
        if "mesh" in node:
            geom = UsdGeom.Mesh.Define(stage, path)
            prim = doc["meshes"][node["mesh"]]["primitives"][0]
            pos = zup(array(prim["attributes"]["POSITION"]))
            norm = zup(array(prim["attributes"]["NORMAL"]))
            indices = array(prim["indices"]).ravel()
            if len(indices) % 3 or indices.max() >= len(pos) or indices.max() >= 2**31:
                raise ValueError("Out of range triangle index")
            points = Vt.Vec3fArray.FromNumpy(pos)
            geom.CreatePointsAttr(points)
            geom.CreateExtentAttr(UsdGeom.PointBased.ComputeExtent(points))
            geom.CreateFaceVertexCountsAttr(
                Vt.IntArray.FromNumpy(np.full(len(indices) // 3, 3, np.int32))
            )
            geom.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(indices.astype(np.int32)))
            geom.CreateNormalsAttr(Vt.Vec3fArray.FromNumpy(norm))
            geom.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
            geom.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
            mat = prim["material"]
            geom.CreateDoubleSidedAttr(doc["materials"][mat]["doubleSided"])
            UsdShade.MaterialBindingAPI.Apply(geom.GetPrim()).Bind(mats[mat])
        else:
            geom = UsdGeom.Xform.Define(stage, path)
        prim = geom.GetPrim()
        prim.SetDisplayName(extras.get("label", extras.get("title", node["name"])))
        if "motionEvidence" in extras:
            prim.SetCustomDataByKey("motionEvidence", extras["motionEvidence"])
        if extras.get("events"):
            prim.SetCustomDataByKey("eventsJson", json.dumps(extras["events"], ensure_ascii=False))
        if "translation" in node:
            tr = geom.AddTranslateOp()
            x, y, z = node["translation"]
            tr.Set(Gf.Vec3d(x, -z, y))
            if i in tracks:
                attr, times, values = tracks[i]
                if attr == "rotation":
                    rotation = geom.AddOrientOp(UsdGeom.XformOp.PrecisionFloat)
                    rotation.Set(Gf.Quatf(1.0))
                for t, vals in zip(times, values):
                    x, y, z, *w = map(float, vals)
                    tick = float(t) * FPS
                    if attr == "rotation":
                        rotation.Set(Gf.Quatf(w[0], Gf.Vec3f(x, -z, y)), tick)
                    else:
                        tr.Set(Gf.Vec3d(x, -z, y), tick)
        for child in node.get("children", []):
            emit(child, path)

    emit(0, "")
    if len(visited) != len(doc["nodes"]):
        raise ValueError("Unconnected node")
    return stage


def check(path, count):
    stage = Usd.Stage.Open(str(path))
    if (
        not stage
        or not stage.GetDefaultPrim()
        or stage.GetCompositionErrors()
        or UsdGeom.GetStageMetersPerUnit(stage) != 1.0
        or UsdGeom.GetStageUpAxis(stage) != UsdGeom.Tokens.z
    ):
        raise ValueError("USD composition, root or unit check failed")
    meshes = [p for p in stage.Traverse() if p.IsA(UsdGeom.Mesh)]
    if len(meshes) != count or not all(
        UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial()[0] for p in meshes
    ):
        raise ValueError("Part count or material binding mismatch")
    validators = UsdValidation.ValidationRegistry().GetOrLoadAllValidators()
    errors = UsdValidation.ValidationContext(validators).Validate(stage)
    for issue in errors:
        print(issue.GetType(), issue.GetMessage())
    if any(e.GetType() == UsdValidation.ValidationErrorType.Error for e in errors):
        raise ValueError("USD validation failed")
    print(f"Read back {count} parts, {len(validators)} validators, {len(errors)} notices")


def main(src, out):
    if out.suffix != ".usdc" or out.exists() or out.is_symlink():
        raise ValueError("Specify a new .usdc output")
    doc, array, count = unpack(src)
    stage = build(doc, array)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as d:
        tmp = Path(d) / "model.usdc"
        if not stage.GetRootLayer().Export(str(tmp)):
            raise ValueError("Could not export USDC")
        check(tmp, count)
        os.link(tmp, out)
    print(f"{out}: Z-up metres, visual asset only")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    try:
        main(args.model, args.output)
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError, OSError, struct.error) as e:
        ap.error(str(e))
