#!/usr/bin/env python3
"""Local, read-only triage. Does not extract archives, load executable models, or use a network."""

import argparse
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath

KINDS = {
    "exchange_cad": "stp step stpz igs iges x_t x_b sat sab brep jt",
    "native_cad": "sldprt sldasm ipt iam catpart catproduct prt asm f3d f3z fcstd",
    "mesh": "stl obj ply off 3mf",
    "scene": "glb gltf usd usda usdc usdz blend fbx dae",
    "kinematics": "urdf xacro mjcf sdf srdf",
    "drawing": "pdf dwg dxf svg slddrw",
    "photo": "heic heif jpg jpeg tif tiff png dng webp",
    "recording": "mp4 mov mkv avi webm",
    "data": "json jsonl csv tsv yaml yml xml",
    "archive": "zip rar tar tgz gz 7z",
    "sidecar": "bin mtl ktx2",
}
TYPES = {ext: group for group, exts in KINDS.items() for ext in exts.split()}
MODELS = {"exchange_cad", "native_cad", "mesh", "scene", "kinematics"}
SKIP = {".git", ".venv", "node_modules", "__pycache__", "__MACOSX", ".cache"}


def digest(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def decode(raw):
    for enc in ("utf-8", "gb18030", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            pass
    return raw.decode("utf-8", "replace")


def normalized(name):
    return unicodedata.normalize("NFKC", name).strip().casefold()


def unescape_step(data):
    """Common extended encodings in STEP labels. Leave unusual escapes visible."""
    value = decode(data).replace("''", "'")

    def convert(m):
        try:
            return bytes.fromhex(m[2]).decode({"2": "utf-16-be", "4": "utf-32-be"}[m[1]])
        except (ValueError, UnicodeError):
            return m[0]

    return re.sub(r"\\X([24])\\([0-9A-Fa-f]+)\\X0\\", convert, value)


def sample_products(raw):
    # A bounded hint for files where the internal drawing number differs from the SKU.
    seen = []
    fields = rb"\s*'((?:[^']|''){0,512})'\s*"
    for m in re.finditer(rb"\bPRODUCT\s*\(" + fields + rb"," + fields + rb",", raw, re.I):
        item = {"id": unescape_step(m[1]), "name": unescape_step(m[2])}
        if item not in seen:
            seen.append(item)
            if len(seen) >= 12:
                break
    return seen


def step_header(p):
    with p.open("rb") as f:
        raw = f.read(4 * 1024 * 1024)
    info = {}
    issues = []
    if b"ISO-10303-21" not in raw[:1024].upper():
        return info, ["missing_step_signature"]
    text = decode(raw.split(b"ENDSEC;", 1)[0][:65536])
    info["product_sample"] = sample_products(raw)
    m = re.search(r"\bFILE_NAME\s*\(\s*'((?:''|[^'])*)'", text, re.I)
    if m:
        name = PureWindowsPath(m[1].replace("''", "'")).name
        if name:
            info["declared_name"] = name
            if normalized(Path(name).stem) != normalized(p.stem):
                issues.append("file_and_header_names_differ")
    m = re.search(r"\bFILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text, re.I)
    if m:
        info["schema"] = m[1]
    return info, issues


def describe(p, model=""):
    ext = p.suffix.lower().lstrip(".")
    kind = TYPES.get(ext, "unknown")
    item = {"kind": kind, "bytes": p.stat().st_size}
    notes = []
    if kind in MODELS:
        item["sha256"] = digest(p)
    if ext in {"stp", "step"}:
        info, notes = step_header(p)
        item.update(info)
    elif ext in {"obj", "ply", "stl", "off"}:
        notes.append("confirm_length_unit_and_up_axis")
    if ext == "glb" or kind in {"mesh", "scene", "native_cad", "exchange_cad"}:
        with p.open("rb") as f:
            head = f.read(1024).lstrip()
        if (
            head.lower().startswith((b"<!doctype html", b"<html", b"version https://git-lfs"))
            or not head
        ):
            notes.append("empty_or_download_placeholder")
        if ext == "glb" and head[:4] != b"glTF":
            notes.append("missing_glb_signature")
    if model and kind in MODELS:
        pattern = r"(?<![a-z0-9])" + re.escape(normalized(model)) + r"(?![a-z0-9])"
        fields = {"filename": p.stem}
        if item.get("declared_name"):
            fields["header"] = Path(item["declared_name"]).stem
        item["model_text_match"] = [
            k for k, v in fields.items() if re.search(pattern, normalized(v))
        ]
        if len(item["model_text_match"]) < len(fields):
            notes.append("model_not_confirmed_by_all_names")
    if notes:
        item["review"] = notes
    return item


def inventory(source, model="", exclude=None):
    rows, faults = [], []
    if source.is_file():
        inputs = [source]
    elif source.is_dir():
        inputs = []

        def report_error(err):
            faults.append({"path": os.path.relpath(err.filename, source), "error": err.strerror})

        for folder, directories, names in os.walk(source, onerror=report_error, followlinks=False):
            directories[:] = sorted(
                n for n in directories if n not in SKIP and not n.startswith(".")
            )
            inputs.extend(
                Path(folder) / n
                for n in names
                if not n.startswith(".") and Path(n).suffix[1:].lower() in TYPES
            )
    else:
        raise ValueError("Provide a readable file or directory.")
    groups = defaultdict(list)
    for p in sorted(inputs):
        rel = str(p.relative_to(source)) if source.is_dir() else p.name
        if p.is_symlink() or not p.is_file() or p == exclude:
            continue
        try:
            result = describe(p, model)
        except OSError as e:
            faults.append({"path": rel, "error": e.strerror})
            continue
        rows.append({"path": rel, **result})
        if "sha256" in result:
            groups[result["sha256"]].append(rel)
    return {
        "model_query": model,
        "counts": dict(Counter(r["kind"] for r in rows)),
        "identical_models": [g for g in groups.values() if len(g) > 1],
        "files": rows,
        "errors": faults,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("--model", default="", help="Exact public model text to check in local names")
    ap.add_argument("--out", type=Path, help="A new private JSON file. Defaults to stdout.")
    args = ap.parse_args()
    try:
        report = inventory(
            args.source.resolve(), args.model, args.out.resolve() if args.out else None
        )
        data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            with args.out.open("x", encoding="utf-8") as fp:
                fp.write(data)
            print(report["counts"], "read errors:", len(report["errors"]))
        else:
            print(data, end="")
    except (OSError, ValueError) as e:
        ap.error(str(e))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
