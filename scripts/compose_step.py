# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["cadquery-ocp-novtk==8.0.1.1.0", "numpy>=2,<3"]
# ///
"""Compose local STEP parts and dimensioned primitives in an explicit right-handed frame."""

import argparse
import json
import os
import re
import tempfile
from pathlib import Path

# ruff: noqa: E402
for env in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "TBB_NUM_THREADS",
):
    os.environ[env] = "1"
import inventory
import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_Reader
from OCP.TCollection import TCollection_ExtendedString as Label
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_DocumentTool
from rig import check_keys, scalar, short, vector


def direction(values):
    v = vector(values, 3)
    if abs(np.linalg.norm(v) - 1) > 1e-7:
        raise ValueError("Directions must be unit vectors")
    return v


def placement(cfg):
    check_keys(cfg, "origin_mm x_axis z_axis", "placement")
    origin = vector(cfg["origin_mm"], 3)
    x = direction(cfg.get("x_axis", [1, 0, 0]))
    z = direction(cfg.get("z_axis", [0, 0, 1]))
    if abs(x @ z) > 1e-7:
        raise ValueError("Local X and Z must be perpendicular")
    m = np.column_stack([x, np.cross(z, x), z, origin])
    transform = gp_Trsf()
    transform.SetValues(*m.ravel().tolist())
    return TopLoc_Location(transform)


def primitive(spec):
    pos = gp_Pnt(*vector(spec["at_mm"], 3))
    if "box_mm" in spec:
        check_keys(spec, "at_mm box_mm", "box")
        size = vector(spec["box_mm"], 3)
        if min(size) <= 0:
            raise ValueError("Box dimensions must be positive")
        return BRepPrimAPI_MakeBox(pos, *size).Shape()
    check_keys(spec, "at_mm diameter_mm length_mm axis", "cylinder")
    diameter = scalar(spec["diameter_mm"])
    length = scalar(spec["length_mm"])
    if min(diameter, length) <= 0:
        raise ValueError("Cylinder size must be positive")
    axis = gp_Ax2(pos, gp_Dir(*direction(spec.get("axis", [0, 0, 1]))))
    return BRepPrimAPI_MakeCylinder(axis, diameter / 2, length).Shape()


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, True)
    return props.Mass()


def component(spec, base):
    if "step" in spec:
        check_keys(spec, "id evidence placements step sha256", "STEP component")
        path = (base / spec["step"]).resolve(strict=True)
        if path.suffix.lower() not in (".stp", ".step") or inventory.digest(path) != spec["sha256"]:
            raise ValueError("Verify the STEP file and copy its SHA-256 from the inventory")
        reader = STEPControl_Reader()
        if reader.ReadFile(str(path)) != IFSelect_RetDone:
            raise ValueError("Unreadable STEP ingredient")
        reader.SetSystemLengthUnit(1.0)
        count = reader.NbRootsForTransfer()
        if not count or reader.TransferRoots() != count:
            raise ValueError("Incomplete STEP transfer")
        return reader.OneShape()
    check_keys(spec, "id evidence placements body cuts", "reconstructed component")
    shape = primitive(spec["body"])
    for cut in spec.get("cuts", []):
        tool = BRepAlgoAPI_Cut(shape, primitive(cut))
        if (
            not tool.IsDone()
            or tool.Shape().IsNull()
            or not 0 < volume(tool.Shape()) < volume(shape) - 1e-9
        ):
            raise ValueError(
                "Cut must remove material and leave a solid. Check its axis and position."
            )
        shape = tool.Shape()
    return shape


def compose(recipe, target):
    if target.suffix.lower() not in (".step", ".stp") or target.exists() or target.is_symlink():
        raise ValueError("Choose a new STEP output")
    cfg = json.loads(recipe.read_text(encoding="utf-8"))
    check_keys(cfg, "unit components", "recipe")
    if cfg["unit"] != "mm" or not cfg["components"]:
        raise ValueError("Supply components and use millimetres")
    doc = TDocStd_Document(Label("BinXCAF"))
    table = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    root = table.NewShape()
    TDataStd_Name.Set_s(root, Label("DerivedAssembly"))
    seen = set()
    count = 0
    for c in cfg["components"]:
        name = c["id"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,55}", name) or name in seen:
            raise ValueError("Use distinct ASCII part identifiers")
        seen.add(name)
        short(c["evidence"])
        shape = component(c, recipe.parent)
        if shape.IsNull() or not BRepCheck_Analyzer(shape, True).IsValid():
            raise ValueError(name + " is not valid CAD")
        part = table.AddShape(shape, False)
        TDataStd_Name.Set_s(part, Label(name))
        if not c["placements"]:
            raise ValueError(name + " needs at least one placement")
        for pose in c["placements"]:
            table.AddComponent(root, part, placement(pose))
            count += 1
    table.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.SetNameMode(True)
    if not writer.Transfer(doc):
        raise ValueError("Assembly transfer failed")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as d:
        tmp = Path(d) / "derived.step"
        if writer.Write(str(tmp)) != IFSelect_RetDone:
            raise ValueError("STEP export failed")
        os.link(tmp, target)
    print(f"{target}: {count} placed components. Reimport and verify the assembly.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("recipe", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    try:
        compose(args.recipe.resolve(strict=True), args.output)
    except (ValueError, RuntimeError, TypeError, OSError, KeyError) as e:
        ap.error(str(e))
