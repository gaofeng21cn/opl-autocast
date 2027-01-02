#!/usr/bin/env python3
"""Measure narration loudness via `opl_audio_dsp_rs` (with `ffmpeg` strictly for non-PCM containers)."""
from __future__ import annotations

from workbench_core.native_exec import (
    PIPE_SENTINEL as _V4_PIPE,
    check_output_compat as _v4_chk_out,
    run_compat as _v4_run_cmd,
)
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has  # noqa: F401

import argparse
import json
import math
import os
import re
import shutil
import statistics
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as _np
import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
import soundfile as _sf

try:
    from tinytag import TinyTag as _TinyTag  # type: ignore[import-not-found]
except Exception:
    _TinyTag = None  # type: ignore[assignment]

AUDIO_HEADERS = (b"RIFF", b"fLaC", b"OggS")
_SF_EXTS = (".wav", ".flac", ".ogg")


def is_audio_container(path: Path) -> bool:
    """Return True when file starts with a recognized audio container signature."""
    try:
        with path.open("rb") as handle:
            return handle.read(4) in AUDIO_HEADERS
    except OSError:
        return False


def _read_pcm_f32_slice(path: Path, start: float | None = None, end: float | None = None) -> tuple[_np.ndarray, int, int] | None:
    if path.suffix.lower() not in _SF_EXTS:
        return None
    info = _sf.info(str(path))
    sr = int(info.samplerate)
    f0 = max(0, int(round(float(start) * sr))) if start is not None else 0
    f1 = min(info.frames, int(round(float(end) * sr))) if end is not None else info.frames
    if f1 <= f0:
        return None
    data, _ = _sf.read(str(path), start=f0, stop=f1, dtype="float32", always_2d=True)
    return data, sr, int(data.shape[1])


def measure(path: Path, start: float | None = None, end: float | None = None) -> dict:
    """Fast zero-subprocess ITU-R BS.1770-4 measurement via `opl_audio_dsp_rs`, falling back to `ffmpeg` for video/MP3."""
    if _v4_cfg_get("audio_force_ffmpeg", None) != "1" and path.suffix.lower() in _SF_EXTS:
        try:
            sl = _read_pcm_f32_slice(path, start, end)
            if sl is not None and sl[0].shape[0] >= int(sl[1] * 0.45):
                return dict(_dsp.measure_ebur128_rs(_np.ascontiguousarray(sl[0].reshape(-1), dtype=_np.float32), sl[1], sl[2], -16.0))
        except Exception:
            pass
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", str(start), "-t", str(end - start)]
    cmd += ["-i", str(path), "-vn", "-af", "loudnorm=I=-16:TP=-1:LRA=7:print_format=json", "-f", "null", "-"]
    res = _v4_run_cmd(cmd, capture_output=True, text=True, check=True)
    data, _ = json.JSONDecoder().raw_decode(res.stderr[res.stderr.rfind("{") :])
    return {key: float(data[key]) for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}


def _read_pcm16_rate(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as wf:
            return int(wf.getframerate())
    except (wave.Error, OSError, EOFError):
        return 24000


def level_beat(
    source: Path,
    output: Path,
    *,
    target_lufs: float = -16.0,
    max_gain_db: float = 6.0,
    max_tp: float = -1.2,
    tolerance_db: float = 0.35,
) -> dict:
    """Apply pure linear gain leveling via `opl_audio_dsp_rs` so beats & short `<4.2s` segments share uniform loudness."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if not is_audio_container(source):
        if source.resolve() != output.resolve():
            shutil.copy2(source, output)
        return {"leveled": False, "reason": "non_audio_header", "gain_db": 0.0}

    data_2d, sr = _sf.read(str(source), dtype="float32", always_2d=True)
    nch = int(data_2d.shape[1])
    mono = data_2d[:, 0] if nch == 1 else _np.mean(data_2d, axis=1, dtype=_np.float32)
    rs_lvl = dict(
        _dsp.measure_lufs_and_level_rs(
            _np.ascontiguousarray(mono.reshape(-1), dtype=_np.float32),
            int(sr),
            float(target_lufs),
            float(target_lufs - 3.5),
            float(max_gain_db),
            float(max_tp),
            float(tolerance_db),
            nch == 1,
        )
    )
    if not rs_lvl.get("leveled"):
        if source.resolve() != output.resolve():
            shutil.copy2(source, output)
        out_d: dict[str, Any] = {"leveled": False, "reason": rs_lvl.get("reason", "within_tolerance"), "gain_db": 0.0}
        if rs_lvl.get("method") and rs_lvl.get("reason") == "within_tolerance":
            out_d["method"] = rs_lvl["method"]
            out_d["input_i"] = rs_lvl["input_i"]
        return out_d

    gain_db = float(rs_lvl["gain_db"])
    ceiling = float(10.0 ** (float(max_tp) / 20.0))
    scaled = rs_lvl["pcm"] if (nch == 1 and rs_lvl.get("pcm") is not None) else _np.clip(data_2d * (10.0 ** (gain_db / 20.0)), -ceiling, ceiling)
    tmp = output.with_name(f".{output.name}.rs.{os.getpid()}.{threading.get_ident()}.wav")
    try:
        _sf.write(str(tmp), scaled, int(sr), format="WAV", subtype="PCM_16")
        os.replace(tmp, output)
    finally:
        tmp.unlink(missing_ok=True)
    return {"leveled": True, "method": rs_lvl["method"], "input_i": rs_lvl["input_i"], "input_tp": rs_lvl["input_tp"], "gain_db": gain_db}


def normalize(source: Path, output: Path, *, rate: int | None = None) -> dict:
    values = measure(source)
    if not all(math.isfinite(v) for v in values.values()):
        raise ValueError("Cannot normalize silent or invalid audio")
    eff_rate = int(rate) if rate else max(16000, _read_pcm16_rate(source))
    filter_text = (
        "loudnorm=I=-16:TP=-1:LRA=7:linear=true:"
        f"measured_I={values['input_i']}:measured_TP={values['input_tp']}:"
        f"measured_LRA={values['input_lra']}:measured_thresh={values['input_thresh']}:"
        f"offset={values['target_offset']}"
    )
    _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-af", filter_text, "-ar", str(eff_rate), "-ac", "1", str(output)], check=True)
    return measure(output)


def inspect_audio(source: Path, beats: list[dict] | None = None) -> dict:
    duration = probe_media_duration_sec(source)
    rows, previous = [], 0.0
    for beat in beats or []:
        start, end = float(beat["start"]), float(beat["end"])
        if not all(math.isfinite(v) for v in (start, end)) or start < previous - 0.002 or not 0 <= start < end <= duration + 0.05:
            raise ValueError("Invalid or overlapping narration beat interval")
        previous = end
        rows.append({"id": beat["id"], "start": start, "end": end, **measure(source, start, end)})
    finite = [row["input_i"] for row in rows if math.isfinite(row["input_i"])]
    center = statistics.median(finite) if finite else None
    flags = []
    for row in rows:
        if not math.isfinite(row["input_i"]):
            flags.append({"id": row["id"], "reason": "silent_or_unmeasurable"})
        elif center is not None and abs(row["input_i"] - center) > 3:
            flags.append({"id": row["id"], "reason": "scene_loudness_outlier", "delta_lu": round(row["input_i"] - center, 2)})
    overall = measure(source)
    if not math.isfinite(overall["input_i"]) or abs(overall["input_i"] + 16) > 1 or overall["input_tp"] > -0.8:
        flags.append({"reason": "outside_narration_loudness_target"})

    def clean(value: Any) -> Any:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    return clean({
        "schema": "medical_narration_audio_qa/v1",
        "audio": str(source.resolve()),
        "duration": duration,
        "overall": overall,
        "scenes": rows,
        "flags": flags,
        "acoustic_status": "needs_audio_review" if flags else "passed",
        "scene_check": "measured" if rows else "not_measured",
        "full_listening": "pending",
        "tone_consistency": "pending",
        "note": "Loudness is not emotion. Review scene transitions and the full narration by listening.",
    })


def probe_media_duration_sec(media_path: Path) -> float:
    """Probe container duration via `soundfile` / `tinytag` fast header read, falling back to `ffprobe`."""
    if media_path.suffix.lower() in _SF_EXTS:
        try:
            return float(_sf.info(str(media_path)).duration)
        except Exception:
            pass
    if _TinyTag is not None:
        try:
            tag = _TinyTag.get(str(media_path))
            if tag.duration and tag.duration > 0:
                return float(tag.duration)
        except Exception:
            pass
    out = _v4_chk_out(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(media_path)],
        text=True, stderr=_V4_PIPE, timeout=30,
    ).strip()
    return float(out)


def read_pcm_rms_curve_db(
    media_path: Path,
    *,
    ss: float,
    dur: float,
    sample_rate: int = 24000,
    win_sec: float = 0.04,
    hop_sec: float = 0.02,
) -> tuple[list[float], list[float]]:
    """Extract mono PCM16 slice via ffmpeg stdout and return `(times_abs, rms_db)`."""
    cmd = ["ffmpeg", "-v", "error"]
    if ss > 0.001:
        cmd += ["-ss", f"{ss:.3f}"]
    if dur > 0.05:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", str(media_path), "-vn", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", "-f", "s16le", "-"]
    raw_bytes = _v4_chk_out(cmd, stderr=_V4_PIPE, timeout=45)
    if len(raw_bytes) % 2:
        raw_bytes = raw_bytes[:-1]
    data = _np.frombuffer(raw_bytes, dtype="<i2").astype(_np.float32) / 32768.0
    if data.size == 0:
        return [], []
    win_n, hop_n = max(1, int(round(win_sec * sample_rate))), max(1, int(round(hop_sec * sample_rate)))
    if data.size < win_n:
        return [round(ss, 4)], [round(float(20.0 * math.log10(float(_np.sqrt(_np.mean(data * data))) + 1e-12)), 2)]
    nf = (data.size - win_n) // hop_n + 1
    frames = _np.lib.stride_tricks.as_strided(data, shape=(nf, win_n), strides=(data.strides[0] * hop_n, data.strides[0]))
    dbs = (20.0 * _np.log10(_np.sqrt(_np.mean(frames * frames, axis=1)) + 1e-12)).tolist()
    times = (ss + (_np.arange(nf) * hop_n + win_n * 0.5) / sample_rate).tolist()
    return times, dbs


def snap_trim_end_to_silence_valley(
    src_media: Path,
    target_end_sec: float,
    *,
    search_back_sec: float = 0.90,
    search_fwd_sec: float = 0.55,
    media_duration_sec: float | None = None,
) -> tuple[float, dict[str, Any]]:
    """Snap an SRT-derived trim timestamp to the nearest acoustic silence valley via Rust DSP."""
    raw_dur = float(media_duration_sec) if media_duration_sec is not None else probe_media_duration_sec(src_media)
    tgt = max(0.5, min(raw_dur, float(target_end_sec)))
    ss = max(0.0, tgt - search_back_sec - 0.65)
    ee = min(raw_dur, tgt + search_fwd_sec + 0.65)
    if src_media.suffix.lower() in _SF_EXTS:
        sl = _read_pcm_f32_slice(src_media, ss, max(ss + 0.5, ee))
        if sl is not None:
            mono = sl[0][:, 0] if sl[2] == 1 else _np.mean(sl[0], axis=1, dtype=_np.float32)
            snapped_t, meta_d = _dsp.snap_silence_valley_rs(
                _np.ascontiguousarray(mono.reshape(-1), dtype=_np.float32),
                sl[1], float(ss), float(tgt), float(raw_dur), float(search_back_sec), float(search_fwd_sec),
            )
            return round(float(snapped_t), 3), dict(meta_d)
    sr = 24000
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{ss:.3f}", "-t", f"{max(0.5, ee - ss):.3f}", "-i", str(src_media), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    raw = _v4_chk_out(cmd, stderr=_V4_PIPE, timeout=45)
    if len(raw) < 16:
        return round(tgt, 3), {"requested_end_sec": round(tgt, 3), "snapped_end_sec": round(tgt, 3), "snapped": False, "reason": "insufficient_audio"}
    mono = _np.frombuffer(raw[: len(raw) - (len(raw) % 4)], dtype="<f4").copy()
    snapped_t, meta_d = _dsp.snap_silence_valley_rs(mono, sr, float(ss), float(tgt), float(raw_dur), float(search_back_sec), float(search_fwd_sec))
    return round(float(snapped_t), 3), dict(meta_d)


def verify_trim_tail_no_speech_bleed(media_path: Path, *, tail_window_sec: float = 0.75, media_duration_sec: float | None = None) -> dict[str, Any]:
    """Fail closed if a trimmed tail chops mid-syllable or leaks speech after a silence dip."""
    dur = float(media_duration_sec) if media_duration_sec is not None else probe_media_duration_sec(media_path)
    ss = max(0.0, dur - float(tail_window_sec))
    times, dbs = read_pcm_rms_curve_db(media_path, ss=ss, dur=dur - ss)
    if len(dbs) < 5:
        return {"ok": True, "tail_max_db": None, "bleed_detected": False}
    tail_end_max = float(max(dbs[-6:]))
    in_valley_run, saw_valley = 0, False
    bleed_peak_db: float | None = None
    bleed_at_sec: float | None = None
    for t_val, db_val in zip(times, dbs):
        if db_val < -38.0:
            in_valley_run += 1
            if in_valley_run >= 3:
                saw_valley = True
        else:
            in_valley_run = 0
            if saw_valley and db_val > -26.0 and (bleed_peak_db is None or db_val > bleed_peak_db):
                bleed_peak_db, bleed_at_sec = float(db_val), float(t_val)
    audit = {
        "ok": True,
        "duration_sec": round(dur, 3),
        "tail_end_120ms_max_db": round(tail_end_max, 1),
        "bleed_detected": bleed_peak_db is not None,
        "bleed_peak_db": round(bleed_peak_db, 1) if bleed_peak_db is not None else None,
        "bleed_at_sec": round(bleed_at_sec, 3) if bleed_at_sec is not None else None,
    }
    if tail_end_max > -32.0:
        raise ValueError(f"Trim tail gate failed on {media_path.name}: abrupt mid-syllable cut (final 120ms max={tail_end_max:.1f} dB > -32.0 dB)")
    if bleed_peak_db is not None:
        raise ValueError(f"Trim tail speech-bleed gate failed on {media_path.name}: leaked syllable ({bleed_peak_db:.1f} dB at {bleed_at_sec:.3f}s after silence valley)")
    return audit


def measure_integrated_lufs(media_path: Path, ss: float = 0.0, dur: float = 12.0) -> float:
    """Measure integrated EBU R128 loudness `I (LUFS)` over `[ss, ss + dur]` via `opl_audio_dsp_rs` or ffmpeg."""
    val = float(measure(media_path, ss if ss > 0.01 else None, (ss + dur) if dur > 0.2 else None)["input_i"])
    if not math.isfinite(val):
        raise ValueError(f"Unable to measure EBU R128 integrated LUFS from {media_path} @ {ss:.2f}s+{dur:.2f}s")
    return val


def verify_audio_seam_continuity(seams: list[tuple[str, float, float]], *, max_delta_lufs: float = 1.2) -> list[dict[str, Any]]:
    """Fail closed if any transition seam jumps by more than `max_delta_lufs` LUFS."""
    report, violations = [], []
    for name, before_lufs, after_lufs in seams:
        delta = round(float(after_lufs) - float(before_lufs), 2)
        ok = abs(delta) <= float(max_delta_lufs)
        report.append({"seam": name, "before_lufs": round(float(before_lufs), 2), "after_lufs": round(float(after_lufs), 2), "delta_lufs": delta, "ok": ok})
        if not ok:
            violations.append(f"{name}: {before_lufs:.2f} -> {after_lufs:.2f} LUFS (Δ={delta:+.2f}, limit ±{max_delta_lufs:.1f})")
    if violations:
        raise ValueError("Audio seam loudness continuity gate failed: " + "; ".join(violations))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--beats", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    beats = json.loads(args.beats.read_text())["beats"] if args.beats else None
    report = inspect_audio(args.audio, beats)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
