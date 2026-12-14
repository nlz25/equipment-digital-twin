"""Small, self-contained glTF writer for rigid equipment parts and joint tracks."""

import hashlib
import json
import struct

import numpy as np
from rig import TO_Y, short, style, track, validate

GENERATOR = "equipment-digital-twin/1"


def put(seq, value):
    seq.append(value)
    return len(seq) - 1


def chunk(tag, data, pad):
    data += pad * ((-len(data)) % 4)
    return struct.pack("<I4s", len(data), tag) + data


def encode(parts, spec, signature):
    ids = [f"P{i:04d}" for i in range(1, len(parts) + 1)]
    owners = validate(spec, signature, set(ids))
    root = {"name": "Device", "extras": {"title": spec["title"], "events": spec.get("events", [])}}
    meshes, mats, views, acc, nodes = [], [], [], [], [root]
    doc = {
        "asset": {"version": "2.0", "generator": GENERATOR},
        "scene": 0,
        "scenes": [{"nodes": [0], "name": spec["title"]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": mats,
        "accessors": acc,
        "bufferViews": views,
    }
    buf = bytearray()

    def array(data, index=False, extent=False, vertex=False):
        a = np.asarray(data, dtype="<u4" if index else "<f4", order="C")
        if not np.isfinite(a).all():
            raise ValueError("Non-finite GLB data")
        kind = "SCALAR" if a.ndim == 1 else "VEC" + str(a.shape[1])
        i = put(views, {"buffer": 0, "byteOffset": len(buf), "byteLength": a.nbytes})
        if index or vertex:
            views[i]["target"] = 34963 if index else 34962
        buf.extend(a.tobytes())
        obj = {
            "bufferView": i,
            "componentType": 5125 if index else 5126,
            "count": len(a),
            "type": kind,
        }
        if extent:
            obj["min"] = np.atleast_1d(a.min(axis=0)).tolist()
            obj["max"] = np.atleast_1d(a.max(axis=0)).tolist()
        return put(acc, obj)

    parents = {"Device": 0}
    pivots = {"Device": np.zeros(3)}

    def add(name, point, parent, **kwargs):
        pos = (TO_Y @ (point - pivots[parent]) / 1000).tolist()
        i = put(nodes, dict(name=name, translation=pos, **kwargs))
        nodes[parents[parent]].setdefault("children", []).append(i)
        return i

    samplers, channels = [], []
    for joint in spec.get("joints", []):
        name = joint["id"]
        pivot = np.asarray(joint["pivot_mm"])
        i = add(
            name, pivot, joint.get("parent", "Device"), extras={"motionEvidence": joint["evidence"]}
        )
        parents[name] = i
        pivots[name] = pivot
        t, attr, values = track(joint)
        if attr == "translation":
            values = values + nodes[i]["translation"]
        idx = put(
            samplers,
            {"input": array(t, extent=True), "output": array(values), "interpolation": "LINEAR"},
        )
        channels.append({"sampler": idx, "target": {"node": i, "path": attr}})
    if channels:
        doc["animations"] = [{"name": "Playback", "samplers": samplers, "channels": channels}]
    shared = {}
    for name, p in zip(ids, parts):
        opt = spec.get("parts", {}).get(name, {})
        material = style(p, opt)
        if material not in mats:
            mats.append(material)
        mi = mats.index(material)
        center = p.bounds.mean(0)
        pos = ((p.vertices - center) @ TO_Y.T / 1000.0).astype("<f4")
        norm = (p.normals @ TO_Y.T).astype("<f4")
        idx = p.triangles.astype("<u4").ravel()
        h = hashlib.sha256()
        for a in (pos, norm, idx):
            h.update(struct.pack("<Q", a.nbytes))
            h.update(a.tobytes())
        signature = (h.digest(), mi)
        if signature not in shared:
            prim = {
                "attributes": {
                    "POSITION": array(pos, extent=True, vertex=True),
                    "NORMAL": array(norm, vertex=True),
                },
                "indices": array(idx, index=True),
                "material": mi,
            }
            shared[signature] = put(meshes, {"primitives": [prim]})
        extra = {"label": short(opt.get("label", name))}
        add(name, center, owners.get(name, "Device"), mesh=shared[signature], extras=extra)
    doc["buffers"] = [{"byteLength": len(buf)}]
    header = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    result = chunk(b"JSON", header, b" ") + chunk(b"BIN\0", buf, b"\0")
    return struct.pack("<4sII", b"glTF", 2, len(result) + 12) + result, doc
