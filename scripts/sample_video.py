#!/usr/bin/env python3
"""Extract time-coded evidence from an authorized local clip with FFmpeg 5.1+.

This tool never downloads media. Decode one local video track, preserve display
orientation and full resolution, and report actual presentation times relative
to the media origin. No audio is processed. Review the resulting frames.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path


def seconds(value: str) -> float:
    bits = value.split(":")
    if not 1 <= len(bits) <= 3 or not re.fullmatch(r"\d+(?::\d+){0,2}(?:\.\d+)?", value):
        raise argparse.ArgumentTypeError("Use seconds or HH:MM:SS.sss")
    result = 0.0
    for i, text in enumerate(bits):
        x = float(text)
        if i and x >= 60:
            raise argparse.ArgumentTypeError("Invalid minute or second")
        result = result * 60 + x
    if not math.isfinite(result):
        raise argparse.ArgumentTypeError("Expected finite seconds")
    return result


def stamp(value: float) -> str:
    minutes, ms = divmod(round(value * 1000), 60000)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{ms // 1000:02}.{ms % 1000:03}"


def digest(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024**2), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list, cwd=None) -> str:
    p = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        cwd=cwd,
    )
    if p.returncode:
        raise SystemExit("FFmpeg failed on the local clip.\n" + p.stderr[-620:])
    return p.stderr


def sample(args):
    src = args.source.resolve()
    out = args.out.resolve()
    if not src.is_file() or src.suffix.lower() not in {
        ".mp4",
        ".m4v",
        ".mov",
        ".mkv",
        ".avi",
        ".webm",
        ".mts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".ts",
    }:
        raise SystemExit("Supply an authorized local video file, not a URL or playlist.")
    if out.exists() or args.out.is_symlink():
        raise SystemExit("Choose a new output directory.")
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("FFmpeg 5.1+ is required. A local video player can also inspect the clip.")
    # No shell, network protocols, stream playlists or external media references.
    base = [
        exe,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-filter_threads",
        "1",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg",
        "-copyts",
        "-start_at_zero",
    ]
    stream = ["-i", str(src), "-map", "0:v:0", "-an", "-sn", "-dn"]
    metadata = run(base + stream + ["-c:v", "copy", "-frames:v", "0", "-f", "null", "-"])
    fields = re.search(r"Duration:\s*(\d+:\d+:\d+(?:\.\d+)?),\s*start:\s*(-?[\d.]+)", metadata)
    duration = seconds(fields[1]) if fields else None
    origin = float(fields[2]) if fields else None
    end = args.end if args.end is not None else duration
    if args.end is None and origin and origin > 0 and src.suffix.lower() in {".mkv", ".webm"}:
        # Some Matroska files store the last timestamp rather than a span.
        end = duration - origin
    if end is None or end <= args.start:
        raise SystemExit("Supply --end later than --start. The clip length may be unavailable.")
    if not 1 <= args.count <= 48:
        raise SystemExit("--count must be in 1…48. Use several small windows for longer sequences.")
    if args.every_frame and args.end is None:
        raise SystemExit("Choose a short explicit --start / --end window for --every-frame.")
    start = args.start
    limit = 120 if args.every_frame else args.count
    spacing = (end - start) / args.count
    # Seek to the previous keyframe. Accurate seek and the timestamp filter discard preroll.
    # Sampling starts at the leading edge of each bin, never by frame_number / assumed_fps.
    expr = f"gte(t,{start:.9f})*lt(t,{end:.9f})"
    if not args.every_frame:
        expr += f"*gte(t,{start:.9f}+selected_n*{spacing:.9f})"
    cmd = (
        base
        + (["-ss", f"{start:.9f}"] if start else [])
        + stream
        + [
            "-vf",
            f"select='{expr}',showinfo",
            "-fps_mode",
            "passthrough",
            "-frames:v",
            str(limit + 1),
            "-threads",
            "1",
            "-c:v",
            "png",
            "frame-%03d.png",
        ]
    )
    # Limit decoder work past the interval as well as limiting the number of written frames.
    cmd[cmd.index("-i") : cmd.index("-i")] = ["-t", f"{end - start:.9f}"]
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".frame-review-") as tmp:
        root = Path(tmp)
        log = run(cmd, root)
        files = sorted(root.glob("frame-*.png"))
        if len(files) > limit:
            raise SystemExit("More than 120 frames in the window. Choose a shorter interval.")
        if not files:
            raise SystemExit("No frames found in this window. Check timecodes and media duration.")
        # showinfo prints a shortened decimal pts_time on long media, so recover it from PTS.
        tb = re.findall(r"config in time_base:\s*(\d+/\d+)", log)
        pts = re.findall(
            r"\[Parsed_showinfo_\d+[^\]]*\]\s+n:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:", log
        )
        if len(set(tb)) != 1 or len(pts) != len(files) or not Fraction(tb[0]):
            raise SystemExit("Could not verify frame times. Check this segment manually.")
        items = []
        for i, (filename, (n, tick)) in enumerate(zip(files, pts)):
            t = float(int(tick) * Fraction(tb[0]))
            if (
                int(n) != i
                or not start - 1e-6 <= t < end + 1e-6
                or (items and t < items[-1]["seconds"] - 1e-6)
            ):
                raise SystemExit("Unexpected timestamps. Check the source in a player.")
            items.append(
                {
                    "file": filename.name,
                    "pts": int(tick),
                    "seconds": round(t, 9),
                    "timecode": stamp(t),
                    "sha256": digest(filename),
                }
            )
        result = {
            "source_filename": src.name,
            "sha256": digest(src),
            "duration_metadata_s": duration,
            "origin_metadata_s": origin,
            "presentation_time_base": tb[0],
            "clock": "elapsed from media origin using FFmpeg copyts and start_at_zero",
            "audio_reviewed": False,
            "window_s": [start, end],
            "mode": "every_frame" if args.every_frame else "sparse",
            "requested_count": None if args.every_frame else args.count,
            "frames": items,
        }
        (root / "frames.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        review = [
            "# 视频动作复核",
            "",
            "稀疏帧只用于定位。核对原视频相邻帧后填写动作。此表不能证明音频内容。",
            "",
            "| 时间 | 帧 | 可见前态 | 操作及反馈 | 依据与疑点 |",
            "|---|---|---|---|---|",
        ]
        review.extend(f"| {x['timecode']} | [{x['file']}]({x['file']}) | | | |" for x in items)
        (root / "review.md").write_text("\n".join(review) + "\n", encoding="utf8")
        if out.exists():
            raise SystemExit("The output directory now exists. Choose a new one.")
        root.rename(out)
    print(
        f"{len(items)} frames, {items[0]['timecode']} – {items[-1]['timecode']}. See {out / 'review.md'}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--start", type=seconds, default=0.0)
    parser.add_argument("--end", type=seconds)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--count", type=int, default=10, help="Sparse samples over the requested interval"
    )
    group.add_argument(
        "--every-frame", action="store_true", help="Decode one short interval with up to 120 frames"
    )
    sample(parser.parse_args())
