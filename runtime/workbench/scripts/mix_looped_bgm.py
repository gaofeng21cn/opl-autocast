#!/usr/bin/env python3
"""Unconstrained-duration looped BGM sidechain-ducked mixer & LUFS master for OPL AutoCast."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_duration(media_path: Path) -> float:
    cp = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return float(cp.stdout.strip())


def mix_looped_bgm(
    voice_wav: Path,
    bgm_wav: Path,
    out_wav: Path,
    *,
    target_lufs: float = -16.0,
    true_peak_db: float = -1.5,
    bgm_gain_db: float = -17.5,
    tail_pad_sec: float = 0.8,
) -> dict:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe are required for looped BGM mastering")
    voice_dur = probe_duration(voice_wav)
    total_dur = round(voice_dur + max(0.0, tail_pad_sec), 3)
    fade_out_start = max(0.0, round(total_dur - 1.6, 3))
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    fc = (
        f"[0:a]apad=pad_dur={tail_pad_sec},atrim=0:{total_dur},asetpts=PTS-STARTPTS,asplit=2[v_sc][v_mix];"
        f"[1:a]atrim=0:{total_dur},asetpts=PTS-STARTPTS,volume={bgm_gain_db}dB,"
        f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start}:d=1.6[bgm_pre];"
        f"[bgm_pre][v_sc]sidechaincompress=threshold=0.03:ratio=4.5:attack=25:release=320[bgm_duck];"
        f"[v_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=0,"
        f"loudnorm=I={target_lufs}:TP={true_peak_db}:LRA=11[aout]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(voice_wav),
            "-stream_loop",
            "-1",
            "-i",
            str(bgm_wav),
            "-filter_complex",
            fc,
            "-map",
            "[aout]",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return {
        "ok": True,
        "voice_wav": str(voice_wav),
        "bgm_wav": str(bgm_wav),
        "output_wav": str(out_wav),
        "duration_seconds": total_dur,
        "target_lufs": target_lufs,
        "voice_sha256": sha256_file(voice_wav),
        "bgm_sha256": sha256_file(bgm_wav),
        "output_sha256": sha256_file(out_wav),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--voice", type=Path, required=True)
    ap.add_argument("--bgm", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--target-lufs", type=float, default=-16.0)
    ap.add_argument("--true-peak-db", type=float, default=-1.5)
    ap.add_argument("--bgm-gain-db", type=float, default=-17.5)
    args = ap.parse_args()
    res = mix_looped_bgm(
        args.voice.resolve(),
        args.bgm.resolve(),
        args.output.resolve(),
        target_lufs=args.target_lufs,
        true_peak_db=args.true_peak_db,
        bgm_gain_db=args.bgm_gain_db,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
