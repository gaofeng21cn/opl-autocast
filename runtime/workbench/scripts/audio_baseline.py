#!/usr/bin/env python3
"""Measure narration loudness; acoustic checks never approve emotional tone."""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import array
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Any

try:
    import numpy as _np
except Exception:  # pragma: no cover
    _np = None  # type: ignore[assignment]

try:
    import soundfile as _sf  # type: ignore[import-not-found]
    HAS_SOUNDFILE = True
except Exception:
    _sf = None  # type: ignore[assignment]
    HAS_SOUNDFILE = False

try:
    import pyloudnorm as _pyln  # type: ignore[import-not-found]
    HAS_PYLOUDNORM = True
except Exception:
    _pyln = None  # type: ignore[assignment]
    HAS_PYLOUDNORM = False

try:
    from pedalboard import Gain as _PbGain, HighpassFilter as _PbHighpass, Limiter as _PbLimiter, Pedalboard as _Pedalboard  # type: ignore[import-not-found]
    HAS_PEDALBOARD = True
except Exception:
    _Pedalboard = _PbGain = _PbHighpass = _PbLimiter = None  # type: ignore[assignment]
    HAS_PEDALBOARD = False

try:
    from tinytag import TinyTag as _TinyTag  # type: ignore[import-not-found]
    HAS_TINYTAG = True
except Exception:
    _TinyTag = None  # type: ignore[assignment]
    HAS_TINYTAG = False

try:
    import opl_audio_dsp_rs as _opl_audio_dsp_rs  # type: ignore[import-not-found]
except Exception:
    _opl_audio_dsp_rs = None  # type: ignore[assignment]


def _rust_dsp_mod() -> Any:
    if _opl_audio_dsp_rs is None:
        return None
    if _v4_cfg_get('disable_rust_audio_dsp', "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    return _opl_audio_dsp_rs


AUDIO_HEADERS = (b"RIFF", b"fLaC", b"OggS")


def is_audio_container(path: Path) -> bool:
    """Return True when file starts with a recognized audio container signature."""
    try:
        with path.open("rb") as handle:
            return handle.read(4) in AUDIO_HEADERS
    except OSError:
        return False


def _measure_in_process_ebur128(path: Path, start: float | None = None, end: float | None = None) -> dict | None:
    """Fast zero-subprocess ITU-R BS.1770-4 measurement via `opl_audio_dsp_rs` (or `soundfile` + `pyloudnorm`)."""
    if _v4_cfg_get('audio_force_ffmpeg', None) == "1":
        return None
    dsp = _rust_dsp_mod()
    if dsp is not None and HAS_SOUNDFILE and _np is not None and _sf is not None:
        try:
            info = _sf.info(str(path))
            sr = int(info.samplerate)
            f_start = max(0, int(round(float(start) * sr))) if start is not None else 0
            f_stop = min(info.frames, int(round(float(end) * sr))) if end is not None else info.frames
            if f_stop - f_start >= int(sr * 0.45):
                data_f32, _ = _sf.read(str(path), start=f_start, stop=f_stop, dtype="float32", always_2d=True)
                nch = int(data_f32.shape[1])
                flat = _np.ascontiguousarray(data_f32.reshape(-1), dtype=_np.float32)
                return dict(dsp.measure_ebur128_rs(flat, sr, nch, -16.0))
        except Exception:
            pass
    if not (HAS_SOUNDFILE and HAS_PYLOUDNORM and _np is not None and _sf is not None and _pyln is not None):
        return None
    try:
        info = _sf.info(str(path))
        sr = int(info.samplerate)
        f_start = max(0, int(round(float(start) * sr))) if start is not None else 0
        f_stop = min(info.frames, int(round(float(end) * sr))) if end is not None else info.frames
        if f_stop - f_start < int(sr * 0.45):
            return None
        data, _ = _sf.read(str(path), start=f_start, stop=f_stop, dtype="float64", always_2d=False)
        meter = _pyln.Meter(sr)
        lufs = float(meter.integrated_loudness(data))
        peak_lin = float(_np.max(_np.abs(data)))
        tp_db = 20.0 * math.log10(peak_lin) if peak_lin > 1e-9 else -99.0
        return {
            "input_i": round(lufs, 2) if math.isfinite(lufs) else float("-inf"),
            "input_tp": round(tp_db, 2),
            "input_lra": 4.0,
            "input_thresh": round(lufs - 10.0, 2) if math.isfinite(lufs) else float("-inf"),
            "target_offset": round(-16.0 - lufs, 2) if math.isfinite(lufs) else 0.0,
        }
    except Exception:
        return None


def _apply_pedalboard_gain_and_limit(source: Path, output: Path, gain_db: float, max_tp_db: float = -1.2) -> bool:
    """In-process DSP gain + true-peak ceiling via `soundfile` + `pedalboard` when installed."""
    if not (HAS_SOUNDFILE and HAS_PEDALBOARD and _np is not None and _sf is not None and _Pedalboard is not None):
        return False
    try:
        audio, sr = _sf.read(str(source), dtype="float32", always_2d=True)
        # Note: `pedalboard.Limiter` applies JUCE auto-makeup gain even well below threshold,
        # which defeats negative leveling gains. Use HPF + Gain + pure ceiling clamp instead.
        board = _Pedalboard([
            _PbHighpass(cutoff_frequency_hz=45.0),
            _PbGain(gain_db=float(gain_db)),
        ])
        processed = board(audio.T, sr).T
        ceiling_lin = float(10.0 ** (float(max_tp_db) / 20.0))
        processed = _np.clip(processed, -ceiling_lin, ceiling_lin)
        tmp = output.with_name(f".{output.name}.pb.{os.getpid()}.{threading.get_ident()}.wav")
        try:
            _sf.write(str(tmp), processed[:, 0] if processed.shape[1] == 1 else processed, sr, format="WAV", subtype="PCM_16")
            os.replace(tmp, output)
            return True
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    except Exception:
        return False


def measure(path: Path, start=None, end=None) -> dict:
    fast = _measure_in_process_ebur128(path, start, end)
    if fast is not None:
        return fast
    command = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        command += ["-ss", str(start), "-t", str(end - start)]
    command += ["-i", str(path), "-vn", "-af", "loudnorm=I=-16:TP=-1:LRA=7:print_format=json", "-f", "null", "-"]
    result = _v4_run_cmd(command, capture_output=True, text=True, check=True)
    data, _ = json.JSONDecoder().raw_decode(result.stderr[result.stderr.rfind("{"):])
    return {key: float(data[key]) for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}


def _read_pcm16_mono(path: Path) -> tuple[bytes, int, int, int] | None:
    """Return `(raw_frames, rate, ch, nframes)` if `path` is a standard 16-bit PCM mono/stereo WAV."""
    try:
        with wave.open(str(path), "rb") as wf:
            if wf.getsampwidth() == 2 and wf.getnchannels() in (1, 2) and wf.getnframes() > 0:
                return wf.readframes(wf.getnframes()), wf.getframerate(), wf.getnchannels(), wf.getnframes()
    except (wave.Error, OSError, EOFError):
        return None
    return None


def _measure_active_speech_rms_and_peak(path: Path) -> dict[str, float] | None:
    """Measure clip duration, sample peak (dBFS), and active-speech RMS (dBFS) for short-clip leveling."""
    pcm = _read_pcm16_mono(path)
    rate = 24000
    raw_bytes = b""
    ch = 1
    if pcm is not None:
        raw_bytes, rate, ch, _ = pcm
    else:
        try:
            raw_bytes = _v4_chk_out(
                ["ffmpeg", "-v", "error", "-i", str(path), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
                stderr=_V4_PIPE,
            )
            rate = 24000
            ch = 1
        except (subprocess.SubprocessError, OSError):
            return None

    if _np is not None:
        arr = _np.frombuffer(raw_bytes, dtype=_np.int16)
        if ch == 2:
            arr = ((arr[0::2].astype(_np.int32) + arr[1::2].astype(_np.int32)) // 2).astype(_np.int16)
        if arr.size < max(64, int(rate * 0.05)):
            return None
        dur_s = arr.size / float(rate)
        max_abs = int(_np.max(_np.abs(arr.astype(_np.int32))))
        if max_abs <= 1:
            return None
        peak_dbfs = 20.0 * math.log10(max_abs / 32768.0)

        win = max(32, int(round(rate * 0.010)))
        n_win = arr.size // win
        if n_win < 1:
            return None
        blocks = arr[: n_win * win].reshape(n_win, win).astype(_np.float64)
        env = _np.sqrt(_np.mean(blocks * blocks, axis=1))
        p85 = float(_np.sort(env)[int(0.85 * (env.size - 1))])
        thr = max(32.0, p85 * 0.22)
        active = env[env >= thr]
        if active.size == 0:
            return None
        mean_rms = float(_np.mean(active))
        active_rms_db = 20.0 * math.log10(max(1.0, mean_rms) / 32768.0)
        return {
            "duration_s": round(dur_s, 3),
            "active_rms_db": round(active_rms_db, 3),
            "peak_dbfs": round(peak_dbfs, 3),
        }

    samples = array.array("h")
    samples.frombytes(raw_bytes)
    if ch == 2:
        samples = array.array("h", [int((samples[i] + samples[i + 1]) // 2) for i in range(0, len(samples) - 1, 2)])
    if len(samples) < max(64, int(rate * 0.05)):
        return None
    dur_s = len(samples) / float(rate)
    max_abs = max(abs(int(x)) for x in samples)
    if max_abs <= 1:
        return None
    peak_dbfs = 20.0 * math.log10(max_abs / 32768.0)

    win = max(32, int(round(rate * 0.010)))
    env_list = [
        math.sqrt(sum(int(x) * int(x) for x in samples[i : i + win]) / win)
        for i in range(0, len(samples) - win + 1, win)
    ]
    if not env_list:
        return None
    sorted_env = sorted(env_list)
    p85 = sorted_env[int(0.85 * (len(sorted_env) - 1))]
    thr = max(32.0, p85 * 0.22)
    active_list = [v for v in env_list if v >= thr]
    if not active_list:
        return None
    mean_rms = sum(active_list) / len(active_list)
    active_rms_db = 20.0 * math.log10(max(1.0, mean_rms) / 32768.0)
    return {
        "duration_s": round(dur_s, 3),
        "active_rms_db": round(active_rms_db, 3),
        "peak_dbfs": round(peak_dbfs, 3),
    }


def _apply_linear_gain_pcm16_fast(source: Path, output: Path, gain_db: float) -> bool:
    """Apply pure linear gain in memory via numpy for standard 16-bit PCM WAVs (<1ms)."""
    if _np is None:
        return False
    pcm = _read_pcm16_mono(source)
    if pcm is None:
        return False
    raw_bytes, rate, ch, _ = pcm
    gain = 10.0 ** (gain_db / 20.0)
    arr = _np.frombuffer(raw_bytes, dtype=_np.int16).astype(_np.float64)
    scaled = _np.clip(_np.rint(arr * gain), -32768.0, 32767.0).astype(_np.int16)
    tmp = output.with_name(f".{output.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        with wave.open(str(tmp), "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(scaled.tobytes())
        os.replace(tmp, output)
        return True
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def level_beat(
    source: Path,
    output: Path,
    *,
    target_lufs: float = -16.0,
    max_gain_db: float = 6.0,
    max_tp: float = -1.2,
    tolerance_db: float = 0.35,
) -> dict:
    """Apply pure linear gain leveling so beats & short `<4.2s` sub-segments share uniform loudness."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if not is_audio_container(source):
        if source.resolve() != output.resolve():
            shutil.copy2(source, output)
        return {"leveled": False, "reason": "non_audio_header", "gain_db": 0.0}

    dsp = _rust_dsp_mod()
    if dsp is not None and HAS_SOUNDFILE and _np is not None and _sf is not None and source.suffix.lower() in (".wav", ".flac", ".ogg"):
        try:
            data_2d, sr = _sf.read(str(source), dtype="float32", always_2d=True)
            nch = int(data_2d.shape[1])
            mono = data_2d[:, 0] if nch == 1 else _np.mean(data_2d, axis=1, dtype=_np.float32)
            mono_c = _np.ascontiguousarray(mono.reshape(-1), dtype=_np.float32)
            rs_lvl = dict(
                dsp.measure_lufs_and_level_rs(
                    mono_c,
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
                out_d = {
                    "leveled": False,
                    "reason": rs_lvl.get("reason", "within_tolerance"),
                    "gain_db": 0.0,
                }
                if rs_lvl.get("method") and rs_lvl.get("reason") == "within_tolerance":
                    out_d["method"] = rs_lvl["method"]
                    out_d["input_i"] = rs_lvl["input_i"]
                return out_d
            gain_db_rs = float(rs_lvl["gain_db"])
            if nch == 1 and rs_lvl.get("pcm") is not None:
                tmp = output.with_name(f".{output.name}.rs.{os.getpid()}.{threading.get_ident()}.wav")
                try:
                    _sf.write(str(tmp), rs_lvl["pcm"], int(sr), format="WAV", subtype="PCM_16")
                    os.replace(tmp, output)
                finally:
                    if tmp.exists():
                        tmp.unlink(missing_ok=True)
                return {
                    "leveled": True,
                    "method": rs_lvl["method"],
                    "input_i": rs_lvl["input_i"],
                    "input_tp": rs_lvl["input_tp"],
                    "gain_db": gain_db_rs,
                }
        except Exception:
            pass

    rms_info = _measure_active_speech_rms_and_peak(source)
    short_clip = rms_info is not None and rms_info["duration_s"] < 4.2

    # Short clips (<4.2s): skip slow ffmpeg EBU R128 subprocess entirely and level via active-speech RMS.
    if short_clip and rms_info is not None:
        target_rms_db = target_lufs - 3.5
        measured_level = rms_info["active_rms_db"]
        measured_tp = rms_info["peak_dbfs"]
        raw_delta = target_rms_db - measured_level
        level_method = "active_rms_short_clip"
    else:
        values = measure(source)
        ebur_finite = math.isfinite(values["input_i"]) and math.isfinite(values["input_tp"]) and values["input_i"] > -65.0
        if ebur_finite:
            measured_level = values["input_i"]
            measured_tp = values["input_tp"]
            raw_delta = target_lufs - measured_level
            level_method = "ebur128_integrated"
        elif rms_info is not None:
            target_rms_db = target_lufs - 3.5
            measured_level = rms_info["active_rms_db"]
            measured_tp = max(rms_info["peak_dbfs"], values["input_tp"] if math.isfinite(values["input_tp"]) else rms_info["peak_dbfs"])
            raw_delta = target_rms_db - measured_level
            level_method = "active_rms_short_clip"
        else:
            if source.resolve() != output.resolve():
                shutil.copy2(source, output)
            return {"leveled": False, "reason": "unmeasurable", "gain_db": 0.0}

    gain_db = max(-max_gain_db, min(max_gain_db, raw_delta))
    headroom = max_tp - measured_tp
    if gain_db > headroom:
        gain_db = headroom
    if abs(gain_db) < tolerance_db:
        if source.resolve() != output.resolve():
            shutil.copy2(source, output)
        return {
            "leveled": False,
            "reason": "within_tolerance",
            "method": level_method,
            "input_i": measured_level,
            "gain_db": 0.0,
        }
    if not (_apply_pedalboard_gain_and_limit(source, output, gain_db, max_tp) or _apply_linear_gain_pcm16_fast(source, output, gain_db)):
        _v4_run_cmd(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(source),
                "-af",
                f"volume={gain_db:.4f}dB",
                "-c:a",
                "pcm_s16le",
                str(output),
            ],
            check=True,
        )
    return {
        "leveled": True,
        "method": level_method,
        "input_i": measured_level,
        "input_tp": measured_tp,
        "gain_db": round(gain_db, 3),
    }


def normalize(source: Path, output: Path, *, rate: int | None = None) -> dict:
    values = measure(source)
    if not all(math.isfinite(v) for v in values.values()):
        raise ValueError("Cannot normalize silent or invalid audio")
    eff_rate = int(rate) if rate else 0
    if eff_rate <= 0:
        pcm_info = _read_pcm16_mono(source)
        eff_rate = int(pcm_info[1]) if (pcm_info is not None and pcm_info[1] >= 16000) else 24000
    filter_text = ("loudnorm=I=-16:TP=-1:LRA=7:linear=true:"
                   f"measured_I={values['input_i']}:measured_TP={values['input_tp']}:"
                   f"measured_LRA={values['input_lra']}:measured_thresh={values['input_thresh']}:"
                   f"offset={values['target_offset']}")
    _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-af", filter_text,
                    "-ar", str(eff_rate), "-ac", "1", str(output)], check=True)
    return measure(output)


def inspect_audio(source: Path, beats: list[dict] | None = None) -> dict:
    metadata = json.loads(_v4_chk_out(["ffprobe", "-v", "error", "-show_entries",
        "format=duration", "-of", "json", str(source)], text=True))
    duration = float(metadata["format"]["duration"])
    rows = []
    previous = 0.0
    for beat in beats or []:
        start, end = float(beat["start"]), float(beat["end"])
        if not all(math.isfinite(v) for v in (start, end)) or start < previous - .002 or not 0 <= start < end <= duration + .05:
            raise ValueError("Invalid or overlapping narration beat interval")
        previous = end
        rows.append({"id": beat["id"], "start": start, "end": end, **measure(source, start, end)})
    finite = [row["input_i"] for row in rows if math.isfinite(row["input_i"])]
    center = statistics.median(finite) if finite else None
    flags = []
    for row in rows:
        if not math.isfinite(row["input_i"]):
            flags.append({"id": row["id"], "reason": "silent_or_unmeasurable"})
        elif abs(row["input_i"] - center) > 3:
            flags.append({"id": row["id"], "reason": "scene_loudness_outlier", "delta_lu": round(row["input_i"] - center, 2)})
    overall = measure(source)
    if not math.isfinite(overall["input_i"]) or abs(overall["input_i"] + 16) > 1 or overall["input_tp"] > -.8:
        flags.append({"reason": "outside_narration_loudness_target"})
    result = {"schema": "medical_narration_audio_qa/v1", "audio": str(source.resolve()),
              "duration": duration, "overall": overall, "scenes": rows, "flags": flags,
              "acoustic_status": "needs_audio_review" if flags else "passed",
              "scene_check": "measured" if rows else "not_measured",
              "full_listening": "pending", "tone_consistency": "pending",
              "note": "Loudness is not emotion. Review scene transitions and the full narration by listening."}
    def clean(value):
        if isinstance(value, float) and not math.isfinite(value): return None
        if isinstance(value, dict): return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list): return [clean(v) for v in value]
        return value
    return clean(result)


def _percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile without requiring numpy."""
    if not values:
        return 0.0
    if _np is not None:
        return float(_np.percentile(values, pct))
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    pos = (max(0.0, min(100.0, float(pct))) / 100.0) * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    frac = pos - lo
    return float(s[lo] + (s[hi] - s[lo]) * frac)


def probe_media_duration_sec(media_path: Path) -> float:
    """Probe container duration in seconds via `soundfile` / `tinytag` fast header read, falling back to `ffprobe`."""
    if HAS_SOUNDFILE and _sf is not None and media_path.suffix.lower() in (".wav", ".flac", ".ogg"):
        try:
            return float(_sf.info(str(media_path)).duration)
        except Exception:
            pass
    if HAS_TINYTAG and _TinyTag is not None:
        try:
            tag = _TinyTag.get(str(media_path))
            if tag.duration and tag.duration > 0:
                return float(tag.duration)
        except Exception:
            pass
    out = _v4_chk_out(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(media_path),
        ],
        text=True,
        stderr=_V4_PIPE,
        timeout=30,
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
    cmd += [
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        "-",
    ]
    raw_bytes = _v4_chk_out(cmd, stderr=_V4_PIPE, timeout=45)
    # Truncate any odd trailing byte safely
    if len(raw_bytes) % 2:
        raw_bytes = raw_bytes[:-1]
    win_n = max(1, int(round(win_sec * sample_rate)))
    hop_n = max(1, int(round(hop_sec * sample_rate)))
    n_samples = len(raw_bytes) // 2
    if n_samples == 0:
        return [], []

    if _np is not None:
        data = _np.frombuffer(raw_bytes, dtype="<i2").astype(_np.float32) / 32768.0
        if len(data) < win_n:
            db = float(20.0 * math.log10(float(_np.sqrt(_np.mean(_np.square(data)))) + 1e-12))
            return [round(ss, 4)], [round(db, 2)]
        times: list[float] = []
        dbs: list[float] = []
        for pos in range(0, len(data) - win_n + 1, hop_n):
            seg = data[pos : pos + win_n]
            rms = float(_np.sqrt(_np.mean(_np.square(seg))))
            dbs.append(float(20.0 * math.log10(rms + 1e-12)))
            times.append(ss + (pos + win_n * 0.5) / sample_rate)
        return times, dbs

    arr = array.array("h")
    arr.frombytes(raw_bytes)
    if sys.byteorder == "big":
        arr.byteswap()
    scale = 1.0 / 32768.0
    if len(arr) < win_n:
        mean_sq = sum((v * scale) ** 2 for v in arr) / float(len(arr))
        db = float(20.0 * math.log10(math.sqrt(mean_sq) + 1e-12))
        return [round(ss, 4)], [round(db, 2)]
    times = []
    dbs = []
    for pos in range(0, len(arr) - win_n + 1, hop_n):
        mean_sq = sum((v * scale) ** 2 for v in arr[pos : pos + win_n]) / float(win_n)
        dbs.append(float(20.0 * math.log10(math.sqrt(mean_sq) + 1e-12)))
        times.append(ss + (pos + win_n * 0.5) / sample_rate)
    return times, dbs


def snap_trim_end_to_silence_valley(
    src_media: Path,
    target_end_sec: float,
    *,
    search_back_sec: float = 0.90,
    search_fwd_sec: float = 0.55,
    media_duration_sec: float | None = None,
) -> tuple[float, dict[str, Any]]:
    """Snap an SRT-derived trim timestamp to the nearest true acoustic silence valley.

    Prevents ghost speech bleed when subtitle timestamps lag real audio onset under a fade-out.
    """
    raw_dur = float(media_duration_sec) if media_duration_sec is not None else probe_media_duration_sec(src_media)
    tgt = max(0.5, min(raw_dur, float(target_end_sec)))
    ss = max(0.0, tgt - search_back_sec - 0.65)
    ee = min(raw_dur, tgt + search_fwd_sec + 0.65)
    dsp = _rust_dsp_mod()
    if dsp is not None and HAS_SOUNDFILE and _np is not None and _sf is not None and src_media.suffix.lower() in (".wav", ".flac", ".ogg"):
        try:
            info = _sf.info(str(src_media))
            sr = int(info.samplerate)
            f0 = max(0, int(round(ss * sr)))
            f1 = min(info.frames, int(round(max(ss + 0.5, ee) * sr)))
            if f1 > f0:
                seg_2d, _ = _sf.read(str(src_media), start=f0, stop=f1, dtype="float32", always_2d=True)
                mono = seg_2d[:, 0] if seg_2d.shape[1] == 1 else _np.mean(seg_2d, axis=1, dtype=_np.float32)
                mono_c = _np.ascontiguousarray(mono.reshape(-1), dtype=_np.float32)
                snapped_t, meta_d = dsp.snap_silence_valley_rs(
                    mono_c,
                    sr,
                    float(f0) / float(sr),
                    float(tgt),
                    float(raw_dur),
                    float(search_back_sec),
                    float(search_fwd_sec),
                )
                return round(float(snapped_t), 3), dict(meta_d)
        except Exception:
            pass
    times, dbs = read_pcm_rms_curve_db(src_media, ss=ss, dur=max(0.5, ee - ss))
    if len(dbs) < 5:
        return round(tgt, 3), {
            "requested_end_sec": round(tgt, 3),
            "snapped_end_sec": round(tgt, 3),
            "snapped": False,
            "reason": "insufficient_audio",
        }

    floor_p10 = _percentile(dbs, 10.0)
    thr_db = max(-36.0, min(-31.0, floor_p10 + 7.0))
    hop_sec = 0.02

    valleys: list[tuple[int, int]] = []
    i = 0
    while i < len(dbs):
        if dbs[i] < thr_db:
            j = i
            while j < len(dbs) and dbs[j] < thr_db:
                j += 1
            if (j - i) >= 3:
                valleys.append((i, j))
            i = j
        else:
            i += 1

    win_lo = max(0.0, tgt - search_back_sec)
    win_hi = min(raw_dur, tgt + search_fwd_sec)
    candidates: list[tuple[float, float, dict[str, Any]]] = []
    for vi, vj in valleys:
        v_start = times[vi]
        v_end = times[vj - 1]
        v_mid = 0.5 * (v_start + v_end)
        if not (win_lo <= v_mid <= win_hi):
            continue
        v_dur = max(hop_sec, v_end - v_start + hop_sec)
        pre_dbs = [dbs[k] for k in range(len(times)) if (v_start - 0.85) <= times[k] < v_start]
        post_dbs = [dbs[k] for k in range(len(times)) if v_end < times[k] <= (v_end + 0.85)]
        flanked = bool(pre_dbs and max(pre_dbs) > -28.0 and post_dbs and max(post_dbs) > -28.0)
        flank_pen = 0.0 if flanked else 1.5
        score = abs(v_mid - tgt) - 0.12 * min(v_dur, 0.45) + flank_pen
        snapped = v_start + min(0.12, v_dur * 0.50)
        min_db = float(min(dbs[vi:vj]))
        candidates.append(
            (
                score,
                snapped,
                {
                    "requested_end_sec": round(tgt, 3),
                    "snapped_end_sec": round(snapped, 3),
                    "valley_start_sec": round(v_start, 3),
                    "valley_end_sec": round(v_end, 3),
                    "valley_dur_sec": round(v_dur, 3),
                    "valley_db": round(min_db, 1),
                    "threshold_db": round(thr_db, 1),
                    "flanked_by_speech": flanked,
                    "snapped": True,
                },
            )
        )
    if not candidates:
        return round(tgt, 3), {
            "requested_end_sec": round(tgt, 3),
            "snapped_end_sec": round(tgt, 3),
            "threshold_db": round(thr_db, 1),
            "snapped": False,
            "reason": "no_valley_in_window",
        }
    candidates.sort(key=lambda item: item[0])
    _, best_t, best_meta = candidates[0]
    return round(best_t, 3), best_meta


def verify_trim_tail_no_speech_bleed(
    media_path: Path,
    *,
    tail_window_sec: float = 0.75,
    media_duration_sec: float | None = None,
) -> dict[str, Any]:
    """Fail closed if a trimmed tail chops mid-syllable or leaks speech after a silence dip."""
    dur = float(media_duration_sec) if media_duration_sec is not None else probe_media_duration_sec(media_path)
    ss = max(0.0, dur - float(tail_window_sec))
    times, dbs = read_pcm_rms_curve_db(media_path, ss=ss, dur=dur - ss)
    if len(dbs) < 5:
        return {"ok": True, "tail_max_db": None, "bleed_detected": False}

    tail_end_max = float(max(dbs[-6:]))
    in_valley_run = 0
    saw_valley = False
    bleed_peak_db: float | None = None
    bleed_at_sec: float | None = None
    for t_val, db_val in zip(times, dbs):
        if db_val < -38.0:
            in_valley_run += 1
            if in_valley_run >= 3:
                saw_valley = True
        else:
            in_valley_run = 0
            if saw_valley and db_val > -26.0:
                if bleed_peak_db is None or db_val > bleed_peak_db:
                    bleed_peak_db = float(db_val)
                    bleed_at_sec = float(t_val)

    audit = {
        "ok": True,
        "duration_sec": round(dur, 3),
        "tail_end_120ms_max_db": round(tail_end_max, 1),
        "bleed_detected": bleed_peak_db is not None,
        "bleed_peak_db": round(bleed_peak_db, 1) if bleed_peak_db is not None else None,
        "bleed_at_sec": round(bleed_at_sec, 3) if bleed_at_sec is not None else None,
    }
    if tail_end_max > -32.0:
        audit["ok"] = False
        raise ValueError(
            f"Trim tail gate failed on {media_path.name}: abrupt mid-syllable cut "
            f"(final 120ms max={tail_end_max:.1f} dB > -32.0 dB)"
        )
    if bleed_peak_db is not None:
        audit["ok"] = False
        raise ValueError(
            f"Trim tail speech-bleed gate failed on {media_path.name}: leaked syllable "
            f"({bleed_peak_db:.1f} dB at {bleed_at_sec:.3f}s after silence valley)"
        )
    return audit


def measure_integrated_lufs(media_path: Path, ss: float = 0.0, dur: float = 12.0) -> float:
    """Measure integrated EBU R128 loudness `I (LUFS)` over `[ss, ss + dur]` via `opl_audio_dsp_rs` or ffmpeg."""
    if _v4_cfg_get('audio_force_ffmpeg', None) != "1":
        dsp = _rust_dsp_mod()
        if dsp is not None and HAS_SOUNDFILE and _np is not None and _sf is not None and media_path.suffix.lower() in (".wav", ".flac", ".ogg"):
            try:
                info = _sf.info(str(media_path))
                sr = int(info.samplerate)
                f0 = max(0, int(round(max(0.0, float(ss)) * sr)))
                f1 = min(info.frames, f0 + int(round(float(dur) * sr))) if dur > 0.2 else info.frames
                if f1 - f0 >= int(sr * 0.45):
                    seg_2d, _ = _sf.read(str(media_path), start=f0, stop=f1, dtype="float32", always_2d=True)
                    flat = _np.ascontiguousarray(seg_2d.reshape(-1), dtype=_np.float32)
                    eb = dsp.measure_ebur128_rs(flat, sr, int(seg_2d.shape[1]), -16.0)
                    val = float(eb["input_i"])
                    if math.isfinite(val):
                        return val
            except Exception:
                pass
    cmd = ["ffmpeg", "-v", "info"]
    if ss > 0.01:
        cmd += ["-ss", f"{ss:.3f}"]
    if dur > 0.2:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", str(media_path), "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    proc = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=45, check=True)
    matches = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr or "")
    if not matches:
        raise ValueError(f"Unable to parse EBU R128 integrated LUFS from {media_path} @ {ss:.2f}s+{dur:.2f}s")
    return float(matches[-1])


def verify_audio_seam_continuity(
    seams: list[tuple[str, float, float]],
    *,
    max_delta_lufs: float = 1.2,
) -> list[dict[str, Any]]:
    """Fail closed if any transition seam jumps by more than `max_delta_lufs` LUFS."""
    report: list[dict[str, Any]] = []
    violations: list[str] = []
    for name, before_lufs, after_lufs in seams:
        delta = round(float(after_lufs) - float(before_lufs), 2)
        ok = abs(delta) <= float(max_delta_lufs)
        report.append(
            {
                "seam": name,
                "before_lufs": round(float(before_lufs), 2),
                "after_lufs": round(float(after_lufs), 2),
                "delta_lufs": delta,
                "ok": ok,
            }
        )
        if not ok:
            violations.append(
                f"{name}: {before_lufs:.2f} -> {after_lufs:.2f} LUFS (Δ={delta:+.2f}, limit ±{max_delta_lufs:.1f})"
            )
    if violations:
        raise ValueError("Audio seam loudness continuity gate failed: " + "; ".join(violations))
    return report


def main():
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
