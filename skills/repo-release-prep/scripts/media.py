"""Produce a short silent preview of a local recording using existing FFmpeg."""

import argparse
from pathlib import Path
import subprocess
import json


def probe(path):
    argv = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration",
        "-of",
        "json",
        str(path),
    ]
    result = json.loads(subprocess.check_output(argv, timeout=20))
    return result["streams"][0]


def make(src, dst):
    if not src.is_file() or src.suffix.lower() not in {".mp4", ".webm", ".mov"}:
        raise ValueError("Select a reviewed local MP4, WebM or MOV")
    if dst.exists() or dst.is_symlink() or dst.suffix.lower() != ".gif":
        raise ValueError("Choose a new GIF path")
    print("Source", probe(src.resolve()))
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-protocol_whitelist",
            "file",
            "-i",
            str(src.resolve()),
            "-t",
            "8",
            "-an",
            "-map_metadata",
            "-1",
            "-vf",
            "fps=6,scale=min(720\\,iw):-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
            "-loop",
            "0",
            str(dst.resolve()),
        ],
        check=True,
        timeout=90,
    )
    print("Preview", probe(dst.resolve()))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    make(args.source, args.output)
