"""Spec coordinates use a common Z-up frame at the initial pose."""

import hashlib
import json
import math
import re

import numpy as np

EVIDENCE = ("drawing", "measured", "video", "log", "estimated", "illustrative")
FINISH = {  # base colour, metalness, roughness, opacity
    "satin": ("#bdc7ce", 0.21, 0.42, 1.0),
    "aluminium": ("#c6cdd4", 0.84, 0.32, 1.0),
    "steel": ("#bec6cd", 0.92, 0.245, 1.0),
    "enamel": ("#ebefef", 0.06, 0.34, 1.0),
    "polymer": ("#323941", 0.015, 0.43, 1.0),
    "rubber": ("#24282c", 0.0, 0.75, 1.0),
    "glass": ("#b8e4eb", 0.0, 0.115, 0.26),
}
TO_Y = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])


def signature(source, up, unit, parts):
    # A material edit may be reused after retessellation but never silently after reordering.
    key = [source, up, unit, [[p.path, p.kind, p.bounds.round(5).tolist()] for p in parts]]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def check_keys(obj, allowed, label):
    if not isinstance(obj, dict) or set(obj) - set(allowed.split()):
        raise ValueError(f"Invalid fields in {label}. Allowed: {allowed}")


def scalar(x):
    if type(x) not in (int, float) or not math.isfinite(x):
        raise ValueError("Expected a finite number")
    return float(x)


def vector(v, n):
    if not isinstance(v, list) or len(v) != n:
        raise ValueError(f"Expected {n} numbers")
    return np.array([scalar(x) for x in v])


def short(s):
    if not isinstance(s, str) or not s.strip() or len(s) > 120 or any(ord(c) < 32 for c in s):
        raise ValueError("Label must be 1–120 printable characters")
    return s.strip()


def style(part, opt):
    check_keys(opt, "label finish color metalness roughness opacity", "part")
    kind = opt.get("finish", "satin")
    if kind not in FINISH:
        raise ValueError("Unknown finish. Choose from " + ", ".join(FINISH))
    base, m, r, a = FINISH[kind]
    m, r, a = (
        scalar(opt.get(name, default))
        for name, default in (("metalness", m), ("roughness", r), ("opacity", a))
    )
    if any(x < 0 or x > 1 for x in (m, r, a)):
        raise ValueError("Metalness, roughness and opacity must be in [0,1]")
    color = opt.get("color", part.rgb or base)
    if not isinstance(color, str) or not re.fullmatch(r"#[\da-fA-F]{6}", color):
        raise ValueError("Expected an sRGB hex colour #RRGGBB")
    rgb = np.array([int(color[i : i + 2], 16) / 255.0 for i in (1, 3, 5)])
    rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    mat = {
        "name": kind,
        "pbrMetallicRoughness": {
            "baseColorFactor": [*rgb.tolist(), a],
            "metallicFactor": m,
            "roughnessFactor": r,
        },
        "doubleSided": part.kind != "SOLID" or a < 1,
    }
    if a < 1:
        mat["alphaMode"] = "BLEND"
    return mat


def validate(spec, signature, ids):
    check_keys(spec, "layout_sha256 title parts joints events", "rig")
    if spec.get("layout_sha256") != signature:
        raise ValueError(
            "Source, orientation, units or part layout changed. Match the new report before reusing a rig."
        )
    short(spec["title"])
    opts = spec.get("parts", {})
    if not isinstance(opts, dict) or set(opts) - ids:
        raise ValueError("Unknown part IDs in parts")
    seen = set()
    owners = {}
    end = 0
    for item in spec.get("joints", []):
        check_keys(item, "id parent type axis pivot_mm limits keys parts evidence source", "joint")
        name = item["id"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,55}", name) or name in seen | ids | {
            "Device",
            "Looks",
        }:
            raise ValueError(f"Invalid or duplicate joint id {name}")
        if item.get("parent", "Device") not in seen | {"Device"}:
            raise ValueError(f"{name} must follow its parent")
        seen.add(name)
        if item["type"] not in ("revolute", "prismatic") or item["evidence"] not in EVIDENCE:
            raise ValueError(f"{name} needs a joint type and evidence class")
        vector(item["pivot_mm"], 3)
        if not np.isclose(np.linalg.norm(vector(item["axis"], 3)), 1, rtol=1.0e-6):
            raise ValueError(f"{name} axis must have unit length")
        lo, hi = vector(item["limits"], 2)
        if lo >= hi:
            raise ValueError(f"{name} invalid limits")
        samples = item["keys"]
        if not isinstance(samples, list) or len(samples) < 2 or samples[0] != [0, 0]:
            raise ValueError(f"{name} keys must start at [0,0] in the imported pose")
        last = -1
        for pair in samples:
            t, q = vector(pair, 2)
            if t <= last or not lo <= q <= hi:
                raise ValueError(f"{name} out of order or outside limits at t={t}")
            last = t
        end = max(end, last)
        if not isinstance(item["parts"], list):
            raise ValueError("Joint parts must be an array")
        for p in item["parts"]:
            if p not in ids or p in owners:
                raise ValueError(f"{p} is missing or belongs to more than one joint")
            owners[p] = name
    last = -1
    for event in spec.get("events", []):
        check_keys(event, "t label part", "event")
        t = scalar(event["t"])
        short(event["label"])
        if t <= last or t < 0 or t > end or event.get("part", "Device") not in ids | {"Device"}:
            raise ValueError("Events need increasing in-range seconds and valid part IDs")
        last = t
    for joint in spec.get("joints", []):
        if not joint["parts"] and not any(j.get("parent") == joint["id"] for j in spec["joints"]):
            raise ValueError("Joint has no affected parts: " + joint["id"])
    return owners


def track(item):
    # A sign-changing 360-degree quaternion would otherwise interpolate as zero.
    angular = item["type"] == "revolute"
    samples = item["keys"]
    times, q = [0.0], [0.0]
    for (start, v0), (end, v1) in zip(samples, samples[1:]):
        n = max(1, math.ceil(abs(v1 - v0) / 90.0)) if angular else 1
        if n + len(times) > 1000000:
            raise ValueError("Too many keyframes. Check degrees and time units.")
        for i in range(1, n + 1):
            times.append(start + (end - start) * i / n)
            q.append(v0 + (v1 - v0) * i / n)
    if not (np.diff(np.asarray(times, dtype=np.float32)) > 0).all():
        raise ValueError("Keyframe times collide at GLB precision")
    axis = TO_Y @ np.asarray(item["axis"])
    axis /= np.linalg.norm(axis)
    q = np.asarray(q)[:, None]
    if angular:
        phi = np.deg2rad(q * 0.5)
        return times, "rotation", np.hstack([np.sin(phi) * axis, np.cos(phi)])
    return times, "translation", q * axis / 1000.0
