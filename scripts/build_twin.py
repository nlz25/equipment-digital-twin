# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["cadquery-ocp-novtk==8.0.1.1.0", "numpy>=2,<3", "trimesh==5.2.4"]
# ///
"""Build a metre-scale GLB and a private, mm-based inspection report in a new folder."""

import argparse
import hashlib
import json
import math
import os
import tempfile
from collections import Counter
from pathlib import Path

# Constrain workers before importing NumPy and the geometry kernel.
# ruff: noqa: E402
for env in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "TBB_NUM_THREADS",
):
    os.environ[env] = "1"
import geometry
import glb
import inventory
import numpy as np
import rig


def parse():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("--out", type=Path, required=True, help="New output directory, never overwrite")
    ap.add_argument(
        "--inspect-only",
        action="store_true",
        help="Write only report.json. Measure analytic cylinder patches on CAD without tessellation.",
    )
    ap.add_argument("--model", default="", help="Check model identity against filename/header")
    ap.add_argument("--title", help="Public label for the model")
    ap.add_argument(
        "--up",
        choices=["X", "Y", "Z", "-X", "-Y", "-Z"],
        help="Axis pointing up in input. For a negative axis use --up=-X.",
    )
    ap.add_argument(
        "--front",
        choices=["X", "Y", "Z", "-X", "-Y", "-Z"],
        help="Outward direction of the front panel in source axes",
    )
    ap.add_argument("--unit", choices=["mm", "cm", "m", "in"], help="Mandatory for meshes only")
    ap.add_argument("--rig", type=Path, help="Edited rig.json from a previous pass")
    ap.add_argument("--chord-mm", type=float, default=0.10)
    ap.add_argument("--angle-rad", type=float, default=0.22)
    ap.add_argument(
        "--expected-mm",
        type=float,
        nargs=3,
        metavar=("X", "Y", "Z"),
        help="Independent envelope in the upright Z-up frame",
    )
    ap.add_argument(
        "--tolerance-mm",
        type=float,
        default=0.1,
        help="Absolute comparison tolerance, not a manufacturing tolerance",
    )
    return ap, ap.parse_args()


def asjson(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def main(args):
    source = args.source.resolve(strict=True)
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        raise ValueError("Choose a new output directory. Existing results are left intact.")
    if not (
        0 < args.chord_mm
        and math.isfinite(args.chord_mm)
        and 0 < args.angle_rad < math.pi
        and 0 <= args.tolerance_mm
        and math.isfinite(args.tolerance_mm)
    ):
        raise ValueError("Invalid tolerance or tessellation parameters")
    if args.inspect_only and args.rig:
        raise ValueError("--rig builds a model. Remove it for inspection only.")
    meta = inventory.describe(source, args.model)
    notes = list(meta.get("review", []))
    if any(q in notes for q in ("empty_or_download_placeholder", "missing_step_signature")):
        raise ValueError("Source is incomplete or does not match its file format")
    if not args.up:
        notes.append("Up axis assumed +Z. Confirm against a mounting face.")
    if not args.expected_mm:
        notes.append("External dimensions have not been independently verified")
    up = args.up or "Z"
    if not args.front:
        notes.append("Front direction unconfirmed. Check the view against a photograph.")
    parts = list(
        geometry.read_parts(
            source,
            args.unit,
            up,
            args.front,
            args.chord_mm,
            args.angle_rad,
            notes,
            args.inspect_only,
        )
    )
    if not parts:
        raise ValueError("No surface parts")
    if inventory.digest(source) != meta["sha256"]:
        raise ValueError("Source changed while being read")
    fingerprint = rig.signature(meta["sha256"], [up, args.front], args.unit, parts)
    cfg = (
        json.loads(args.rig.read_text(encoding="utf-8"))
        if args.rig
        else {
            "layout_sha256": fingerprint,
            "title": "Instrument",
            "parts": {},
            "joints": [],
            "events": [],
        }
    )
    if args.title is not None:
        cfg["title"] = args.title
    bounds = np.stack([p.bounds for p in parts])
    bb = np.stack([bounds[:, 0].min(0), bounds[:, 1].max(0)])
    size = bb[1] - bb[0]

    if args.expected_mm is not None:
        expected = np.asarray(args.expected_mm)
        if (
            not np.isfinite(expected).all()
            or (expected < 0).any()
            or abs(size - expected).max() > args.tolerance_mm + 1e-6
        ):
            raise ValueError(
                f"Extent mismatch. Upright XYZ is {size.round(5)} mm, expected {expected} mm. Check units, mounting face and variant."
            )
    rows = []
    for i, p in enumerate(parts, 1):
        rows.append(
            dict(
                id=f"P{i:04d}",
                occurrence=p.path,
                cad_labels=p.labels,
                kind=p.kind,
                source_rgb=p.rgb,
                valid_brep=p.valid,
                bounds_mm=p.bounds.round(6).tolist(),
                triangles=len(p.triangles) if p.triangles is not None else None,
            )
        )
        if p.cylinders is not None:
            rows[-1]["cylindrical_faces"] = p.cylinders
    report = {
        "source_file": source.name,
        "model_query": args.model,
        "input": meta,
        "up_in_source": up,
        "front_in_source": args.front,
        "source_unit": args.unit or "file → mm (Open CASCADE)",
        "frame": "right-handed Z-up mm; GLB uses (X,Z,-Y) in metres",
        "layout_sha256": fingerprint,
        "bounds_mm": bb.round(6).tolist(),
        "size_mm": size.round(6).tolist(),
        "expected_mm": args.expected_mm,
        "tolerance_mm": args.tolerance_mm if args.expected_mm else None,
        "inspect_only": args.inspect_only,
        "part_types": dict(Counter(p.kind for p in parts)),
        "invalid_breps": [r["id"] for r in rows if r["valid_brep"] is False],
        "parts": rows,
        "review": notes,
    }
    if not args.inspect_only:
        envelope = np.stack(
            [
                np.min([p.vertices.min(0) for p in parts], axis=0),
                np.max([p.vertices.max(0) for p in parts], axis=0),
            ]
        )
        if (abs(envelope - bb) > args.chord_mm * 2 + 1e-4).any():
            notes.append(
                "Display bounds differ from source bounds. Review tessellation or hidden geometry."
            )
        raw, doc = glb.encode(parts, cfg, fingerprint)
        report.update(
            display_bounds_mm=envelope.round(6).tolist(),
            chord_mm=args.chord_mm,
            angle_rad=args.angle_rad,
            unique_display_meshes=len(doc["meshes"]),
            total_triangles=sum(len(p.triangles) for p in parts),
            joint_count=len(cfg.get("joints", [])),
            glb_sha256=hashlib.sha256(raw).hexdigest(),
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        d = Path(tmp) / "result"
        d.mkdir()
        (d / "report.json").write_text(asjson(report), encoding="utf-8")
        if not args.inspect_only:
            (d / "rig.json").write_text(asjson(cfg), encoding="utf-8")
            (d / "model.glb").write_bytes(raw)
        d.rename(out)
    if args.inspect_only:
        print(f"{out}/report.json | {len(parts)} parts | {size.round(5)} mm XYZ")
    else:
        print(
            f"{out}/model.glb | {len(parts)} parts | {report['total_triangles']} triangles | {size.round(5)} mm XYZ"
        )
    print(
        f"{len(notes)} notes, {len(report['invalid_breps'])} invalid B-reps. See private report.json."
    )
    if report["invalid_breps"]:
        raise SystemExit("Review geometry before delivery. Diagnostic results were retained.")


if __name__ == "__main__":
    parser, opts = parse()
    try:
        main(opts)
    except (ValueError, KeyError, TypeError, RuntimeError, OSError) as e:
        parser.error(str(e))
