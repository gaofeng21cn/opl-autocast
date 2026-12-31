#!/usr/bin/env python3
"""Unconstrained-duration looped BGM sidechain-ducked mixer, harmonic-preserved denoiser & LUFS master for OPL AutoCast."""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_duration(media_path: Path) -> float:
    cp = _v4_run_cmd(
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
    denoise_master: bool | None = None,
) -> dict[str, Any]:
    eff_denoise = (
        bool(denoise_master)
        if denoise_master is not None
        else (_v4_cfg_get('bgm_mix_denoise', "1").strip() != "0")
    )
    if _v4_cfg_get('disable_rust_audio_dsp', "").strip().lower() not in ("1", "true", "yes", "on"):
        try:
            import numpy as _np
            import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
            import soundfile as _sf  # type: ignore[import-not-found]
            import voice_noise_guard as _vng

            v_arr, v_sr = _sf.read(str(voice_wav), dtype="float32", always_2d=True)
            b_arr, b_sr = _sf.read(str(bgm_wav), dtype="float32", always_2d=True)
            v_2d = _np.ascontiguousarray(v_arr, dtype=_np.float32)
            b_2d = _np.ascontiguousarray(b_arr, dtype=_np.float32)
            out_2d, total_dur_rs, rep_rs = _dsp.mix_sidechain_bgm_rs(
                v_2d,
                int(v_sr),
                b_2d,
                int(b_sr),
                float(target_lufs),
                float(true_peak_db),
                float(bgm_gain_db),
                float(tail_pad_sec),
                bool(eff_denoise),
            )
            _vng._write_wav_pcm16_atomic(out_wav, out_2d, 48000)
            return {
                "ok": True,
                "voice_wav": str(voice_wav),
                "bgm_wav": str(bgm_wav),
                "output_wav": str(out_wav),
                "duration_seconds": float(total_dur_rs),
                "target_lufs": target_lufs,
                "voice_sha256": sha256_file(voice_wav),
                "bgm_sha256": sha256_file(bgm_wav),
                "output_sha256": sha256_file(out_wav),
                "master_denoise": dict(rep_rs),
                "dsp_kernel": f"opl_audio_dsp_rs/{_dsp.kernel_version()}",
            }
        except Exception:
            pass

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
    _v4_run_cmd(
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
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )

    eff_denoise = (
        bool(denoise_master)
        if denoise_master is not None
        else (_v4_cfg_get('bgm_mix_denoise', "1").strip() != "0")
    )
    denoise_report: dict[str, Any] = {"enabled": eff_denoise, "denoised": False}
    if eff_denoise:
        try:
            import voice_noise_guard as vng

            if getattr(vng, "np", None) is not None:
                audio_f32, sr = vng._read_wav_f32(out_wav)
                cleaned_f32, dsp_rep = vng.denoise_mixed_program_waveform(audio_f32, sr)
                if dsp_rep.get("denoised"):
                    vng._write_wav_pcm16_atomic(out_wav, cleaned_f32, sr)
                denoise_report = {"enabled": True, **dsp_rep}
        except Exception as exc:
            denoise_report = {"enabled": True, "denoised": False, "skipped_reason": repr(exc)}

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
        "master_denoise": denoise_report,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--voice", type=Path, required=True)
    ap.add_argument("--bgm", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--target-lufs", type=float, default=-16.0)
    ap.add_argument("--true-peak-db", type=float, default=-1.5)
    ap.add_argument("--bgm-gain-db", type=float, default=-17.5)
    ap.add_argument("--no-denoise-master", action="store_true", help="Disable post-mix harmonic-preserving broadband static removal")
    args = ap.parse_args()
    res = mix_looped_bgm(
        args.voice.resolve(),
        args.bgm.resolve(),
        args.output.resolve(),
        target_lufs=args.target_lufs,
        true_peak_db=args.true_peak_db,
        bgm_gain_db=args.bgm_gain_db,
        denoise_master=not bool(args.no_denoise_master),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
