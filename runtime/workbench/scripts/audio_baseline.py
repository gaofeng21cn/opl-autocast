#!/usr/bin/env python3
"""Measure narration loudness; acoustic checks never approve emotional tone."""
from __future__ import annotations

import argparse
import array
import json
import math
import os
import shutil
import statistics
import subprocess
import wave
from pathlib import Path

try:
    import numpy as _np
except Exception:  # pragma: no cover
    _np = None  # type: ignore[assignment]


AUDIO_HEADERS = (b"RIFF", b"fLaC", b"OggS")


def is_audio_container(path: Path) -> bool:
    """Return True when file starts with a recognized audio container signature."""
    try:
        with path.open("rb") as handle:
            return handle.read(4) in AUDIO_HEADERS
    except OSError:
        return False


def measure(path: Path, start=None, end=None) -> dict:
    command = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        command += ["-ss", str(start), "-t", str(end - start)]
    command += ["-i", str(path), "-vn", "-af", "loudnorm=I=-16:TP=-1:LRA=7:print_format=json", "-f", "null", "-"]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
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
            raw_bytes = subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", str(path), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "-"],
                stderr=subprocess.PIPE,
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
    tmp = output.with_name(f".{output.name}.tmp.{os.getpid()}")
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
    if not _apply_linear_gain_pcm16_fast(source, output, gain_db):
        subprocess.run(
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


def normalize(source: Path, output: Path) -> dict:
    values = measure(source)
    if not all(math.isfinite(v) for v in values.values()):
        raise ValueError("Cannot normalize silent or invalid audio")
    filter_text = ("loudnorm=I=-16:TP=-1:LRA=7:linear=true:"
                   f"measured_I={values['input_i']}:measured_TP={values['input_tp']}:"
                   f"measured_LRA={values['input_lra']}:measured_thresh={values['input_thresh']}:"
                   f"offset={values['target_offset']}")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-af", filter_text,
                    "-ar", "24000", "-ac", "1", str(output)], check=True)
    return measure(output)


def inspect_audio(source: Path, beats: list[dict] | None = None) -> dict:
    metadata = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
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
