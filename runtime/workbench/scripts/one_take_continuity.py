#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Universal One-Take Voice Continuity & Shared-Stage Acoustic Co-Presence DSP Engine.

Eliminates three structural artifacts of multi-segment neural TTS in long-form and
multi-speaker animated productions:
1. Inter-sentence speaking-rate (`voiced_cps`) whiplash — via pause-preserving WSOLA
   (`ffmpeg atempo` applied strictly to padded voiced speech islands while preserving
   breath and punctuation pauses untouched).
2. Inter-sentence & cross-speaker microphone coloration jumps — via active-RMS-normalized,
   fractional-octave-smoothed Damped Partial-LTAS FIR matching (stabilizing proximity
   `120-260 Hz` and capsule presence `2.4-8.5 kHz` while protecting `F0/F1/F2` vocal
   tract identity).
3. Dead digital zero (`0x0000`) cuts & "separate booth" dryness — via shared intimate
   wooden-stage early-reflection convolution (`ITDG ~ 8-18 ms`, `RT60 ~ 0.19 s`,
   `200-5500 Hz` damped, `-25 dB` wet) and a continuous `-68.0 dBFS` pink-brown studio
   room-tone bed.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import concurrent.futures as _cf
import math
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional DSP runtime dependency
    np = None  # type: ignore[assignment]

try:
    import soundfile as sf
except ImportError:  # pragma: no cover - optional DSP runtime dependency
    sf = None  # type: ignore[assignment]

try:
    from scipy.signal import butter, fftconvolve, firwin2, sosfiltfilt
except Exception:  # pragma: no cover
    butter = None  # type: ignore[assignment]
    fftconvolve = None  # type: ignore[assignment]
    firwin2 = None  # type: ignore[assignment]
    sosfiltfilt = None  # type: ignore[assignment]

try:
    import opl_audio_dsp_rs as _opl_audio_dsp_rs  # type: ignore[import-not-found]
except Exception:
    _opl_audio_dsp_rs = None  # type: ignore[assignment]


def _rust_dsp_mod() -> Any:
    if _opl_audio_dsp_rs is None:
        return None
    env_raw = os.environ.get("OPL_DISABLE_RUST_AUDIO_DSP")
    flag = env_raw if env_raw is not None else _v4_cfg_get("disable_rust_audio_dsp", "")
    if str(flag).strip().lower() in ("1", "true", "yes", "on"):
        return None
    if not (hasattr(_opl_audio_dsp_rs, "equalize_episode_takes_rs") and hasattr(_opl_audio_dsp_rs, "apply_shared_stage_acoustics_rs")):
        return None
    return _opl_audio_dsp_rs


def _resolve_vocative_spec(text: str) -> tuple[float, float, float, int] | None:
    from brand_rules import get_vocative_head_patterns

    clean_txt = _BRACE_NOTE_RE.sub("", str(text or "")).strip()
    m_head = None
    for pat in get_vocative_head_patterns():
        m_head = pat.match(clean_txt)
        if m_head is not None:
            break
    if m_head is None:
        return None
    prefix_txt = m_head.group("prefix") if "prefix" in m_head.re.groupindex else ""
    prefix_cjk = len(_CJK_CHAR_RE.findall(prefix_txt or ""))
    rel_lo = 0.18 + (max(0, prefix_cjk - 1) * 0.12 if prefix_cjk >= 2 else 0.0)
    rel_hi = 0.74 + (prefix_cjk * 0.22 if prefix_cjk >= 2 else 0.0)
    dur_a_hi = 0.70 + (prefix_cjk * 0.22 if prefix_cjk >= 2 else 0.0)
    return (rel_lo, rel_hi, dur_a_hi, prefix_cjk)


def _read_wav_f64(path: Path | str) -> tuple[np.ndarray, int]:
    """Read a WAV file into float64 [-1.0, 1.0] array + sample rate with stdlib `wave` fallback when `soundfile` is absent."""
    if sf is not None:
        arr, sr = sf.read(str(path), dtype="float64")
        return np.asarray(arr, dtype=np.float64), int(sr)
    if np is None:
        raise RuntimeError("one_take_continuity requires numpy for waveform DSP")
    import wave

    try:
        with wave.open(str(path), "rb") as wf:
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            pcm = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
        elif sw == 4:
            pcm = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
        elif sw == 1:
            pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
        elif sw == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
            signed = (
                b[:, 0].astype(np.int32)
                | (b[:, 1].astype(np.int32) << 8)
                | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
            )
            pcm = signed.astype(np.float64) / 8388608.0
        else:
            raise wave.Error(f"Unsupported PCM sample width: {sw}")
        if nch > 1:
            pcm = pcm.reshape(-1, nch)
        return pcm, int(sr)
    except wave.Error:
        probe = _v4_run_cmd(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        sr = int(probe.stdout.strip().splitlines()[0])
        dec = _v4_run_cmd(
            ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-f", "f64le", "-acodec", "pcm_f64le", "pipe:1"],
            capture_output=True,
            timeout=30,
            check=True,
        )
        return np.frombuffer(dec.stdout, dtype="<f8").copy(), sr


def _write_wav_pcm16(path: Path | str, data: np.ndarray, sr: int) -> None:
    """Write waveform as 16-bit PCM WAV with stdlib `wave` fallback when `soundfile` is absent."""
    if sf is not None:
        sf.write(str(path), data, int(sr), subtype="PCM_16")
        return
    if np is None:
        raise RuntimeError("one_take_continuity requires numpy for waveform DSP")
    import wave

    arr = np.asarray(data, dtype=np.float64)
    nch = 1 if arr.ndim <= 1 else int(arr.shape[1])
    clipped = np.clip(arr, -1.0, 32767.0 / 32768.0)
    pcm16 = np.round(clipped * 32768.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(nch)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm16.tobytes())


_BRACE_NOTE_RE = re.compile(r"\{[^}]*\}")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff]")
_LATIN_OR_SCRIPT_WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F0-9]+")


def count_spoken_units(text: str) -> float:
    """Estimate spoken syllabic units across CJK characters and non-CJK words."""
    clean = _BRACE_NOTE_RE.sub("", str(text or ""))
    cjk_count = len(_CJK_CHAR_RE.findall(clean))
    non_cjk = _CJK_CHAR_RE.sub(" ", clean)
    words = _LATIN_OR_SCRIPT_WORD_RE.findall(non_cjk)
    word_units = sum(max(1.0, min(3.2, len(w) / 3.2)) for w in words)
    return max(1.0, float(cjk_count) + float(word_units))


def _snap_to_zero_crossing(audio: np.ndarray, idx: int, radius: int) -> int:
    lo = max(1, idx - radius)
    hi = min(audio.size - 1, idx + radius)
    if hi <= lo:
        return max(0, min(audio.size, idx))
    seg = audio[lo - 1 : hi + 1]
    zc = np.where(np.signbit(seg[:-1]) != np.signbit(seg[1:]))[0]
    if zc.size > 0:
        candidates = lo + zc
        return int(candidates[int(np.argmin(np.abs(candidates - idx)))])
    local_idx = int(np.argmin(np.abs(audio[lo:hi])))
    return int(lo + local_idx)


def segment_speech_and_pause_islands(
    audio: np.ndarray,
    sr: int,
    *,
    min_pause_ms: int = 120,
    rel_db_below_speech: float = 22.0,
) -> list[tuple[str, int, int]]:
    """Segment mono waveform into `[('speech'|'pause', start_sample, end_sample)]` islands.

    Low-energy gaps shorter than `min_pause_ms` (e.g. stop-consonant closures `p/t/k`)
    stay merged inside their surrounding speech island so consonant timing is untouched.
    """
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    n = arr.size
    if n == 0 or sr <= 0:
        return []
    win = max(64, int(round(0.020 * sr)))
    hop = max(32, int(round(0.010 * sr)))
    if n < win * 3:
        return [("speech", 0, n)]

    n_frames = (n - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size >= 3:
        med3 = np.empty_like(rms)
        med3[0] = np.median(rms[:2])
        med3[-1] = np.median(rms[-2:])
        for i in range(1, rms.size - 1):
            med3[i] = np.median(rms[i - 1 : i + 2])
        rms = med3

    p85 = float(np.percentile(rms, 85))
    if p85 <= 1e-5:
        return [("speech", 0, n)]
    abs_floor = 10.0 ** (-44.0 / 20.0)
    rel_floor = p85 * (10.0 ** (-abs(rel_db_below_speech) / 20.0))
    thr = max(abs_floor, rel_floor)

    is_speech = rms >= thr
    min_pause_frames = max(2, int(round((min_pause_ms / 1000.0) / (hop / float(sr)))))

    # Fill short silence gaps (< min_pause_ms) inside speech so plosive closures stay intact.
    i = 0
    while i < is_speech.size:
        if not is_speech[i]:
            j = i + 1
            while j < is_speech.size and not is_speech[j]:
                j += 1
            if i > 0 and j < is_speech.size and (j - i) < min_pause_frames:
                is_speech[i:j] = True
            i = j
        else:
            i += 1

    # Also absorb isolated 1-frame micro-blips in deep silence.
    for k in range(1, is_speech.size - 1):
        if is_speech[k] and not is_speech[k - 1] and not is_speech[k + 1]:
            is_speech[k] = False

    snap_r = max(8, int(round(0.010 * sr)))
    islands: list[tuple[str, int, int]] = []
    cur_kind = "speech" if bool(is_speech[0]) else "pause"
    cur_start_sample = 0
    for f_idx in range(1, is_speech.size):
        nxt_kind = "speech" if bool(is_speech[f_idx]) else "pause"
        if nxt_kind != cur_kind:
            raw_boundary = min(n, f_idx * hop + win // 2)
            snapped = _snap_to_zero_crossing(arr, raw_boundary, snap_r)
            if snapped > cur_start_sample + int(0.025 * sr):
                islands.append((cur_kind, cur_start_sample, snapped))
                cur_start_sample = snapped
                cur_kind = nxt_kind
    if cur_start_sample < n:
        islands.append((cur_kind, cur_start_sample, n))
    return islands or [("speech", 0, n)]


def measure_beat_articulation(audio: np.ndarray, sr: int, text: str) -> dict[str, Any]:
    """Measure spoken units, voiced speech duration, pause duration, and `voiced_cps`."""
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    total_s = arr.size / float(max(1, sr))
    units = count_spoken_units(text)
    islands = segment_speech_and_pause_islands(arr, sr)
    speech_samples = sum(en - st for kind, st, en in islands if kind == "speech")
    voiced_s = max(0.08, speech_samples / float(max(1, sr)))
    pause_s = max(0.0, total_s - voiced_s)
    return {
        "spoken_units": round(units, 2),
        "total_duration_s": round(total_s, 3),
        "voiced_duration_s": round(voiced_s, 3),
        "pause_duration_s": round(pause_s, 3),
        "total_cps": round(units / max(0.08, total_s), 3),
        "voiced_cps": round(units / voiced_s, 3),
        "speech_island_count": sum(1 for kind, _, _ in islands if kind == "speech"),
    }


def _stretch_island_wsola_ffmpeg(island_with_pad: np.ndarray, sr: int, tempo_ratio: float) -> np.ndarray:
    """Apply C WSOLA (`ffmpeg atempo`) to a context-padded float64 mono buffer."""
    if abs(tempo_ratio - 1.0) < 1e-4 or island_with_pad.size < max(256, int(0.06 * sr)):
        return island_with_pad.copy()
    pcm_in = np.clip(np.rint(island_with_pad * 32767.0), -32768.0, 32767.0).astype(np.int16).tobytes()
    out_bytes = _v4_chk_out(
        [
            "ffmpeg",
            "-hide_banner",
            "-v",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(sr),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            f"atempo={tempo_ratio:.5f}",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "pipe:1",
        ],
        input=pcm_in,
        stderr=_V4_PIPE,
    )
    arr_out = np.frombuffer(out_bytes, dtype=np.int16).astype(np.float64) / 32768.0
    return arr_out if arr_out.size > 0 else island_with_pad.copy()


def _crossfade_concat(chunks: list[np.ndarray], xfade_samples: int) -> np.ndarray:
    if not chunks:
        return np.zeros(0, dtype=np.float64)
    out = chunks[0].astype(np.float64, copy=True)
    for nxt in chunks[1:]:
        nxt_arr = nxt.astype(np.float64, copy=False)
        if nxt_arr.size == 0:
            continue
        if out.size == 0:
            out = nxt_arr.copy()
            continue
        xf = min(xfade_samples, out.size // 3, nxt_arr.size // 3)
        if xf <= 2:
            out = np.concatenate([out, nxt_arr])
        else:
            phase = np.linspace(0.0, math.pi, xf, dtype=np.float64)
            w_out = 0.5 * (1.0 + np.cos(phase))
            w_in = 0.5 * (1.0 - np.cos(phase))
            blended = out[-xf:] * w_out + nxt_arr[:xf] * w_in
            out = np.concatenate([out[:-xf], blended, nxt_arr[xf:]])
    return out


def equalize_beat_articulation_pace(
    source: Path,
    output: Path,
    *,
    text: str,
    target_voiced_cps: float,
    min_ratio: float = 0.89,
    max_ratio: float = 1.11,
    deadband: float = 0.035,
) -> dict[str, Any]:
    """Equalize a beat's voiced speaking rate to `target_voiced_cps` without distorting pauses."""
    audio, sr = _read_wav_f64(source)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = audio.reshape(-1)
    before = measure_beat_articulation(audio, sr, text)
    raw_cps = float(before["voiced_cps"])
    if target_voiced_cps <= 0.1 or raw_cps <= 0.1:
        if source.resolve() != output.resolve():
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, output)
        return {"stretched": False, "tempo_ratio": 1.0, "before": before, "after": before}

    # FFmpeg atempo > 1.0 speeds up audio (increases CPS); atempo < 1.0 slows down audio (decreases CPS).
    tempo_ratio = max(min_ratio, min(max_ratio, float(target_voiced_cps) / raw_cps))
    if abs(tempo_ratio - 1.0) < deadband:
        if source.resolve() != output.resolve():
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, output)
        return {"stretched": False, "tempo_ratio": 1.0, "before": before, "after": before}

    islands = segment_speech_and_pause_islands(audio, sr)
    pad_samples = int(round(0.025 * sr))
    xfade_samples = int(round(0.012 * sr))
    rebuilt_parts: list[np.ndarray] = []

    for kind, st, en in islands:
        seg = audio[st:en]
        if kind != "speech" or seg.size < int(0.080 * sr):
            rebuilt_parts.append(seg)
            continue
        left_pad_start = max(0, st - pad_samples)
        right_pad_end = min(audio.size, en + pad_samples)
        actual_left_pad = st - left_pad_start
        actual_right_pad = right_pad_end - en
        padded = audio[left_pad_start:right_pad_end]
        if actual_left_pad < pad_samples:
            padded = np.concatenate([np.zeros(pad_samples - actual_left_pad, dtype=np.float64), padded])
            actual_left_pad = pad_samples
        if actual_right_pad < pad_samples:
            padded = np.concatenate([padded, np.zeros(pad_samples - actual_right_pad, dtype=np.float64)])
            actual_right_pad = pad_samples

        stretched = _stretch_island_wsola_ffmpeg(padded, sr, tempo_ratio)
        trim_l = int(round(actual_left_pad / tempo_ratio))
        trim_r = int(round(actual_right_pad / tempo_ratio))
        core_end = max(trim_l + 16, stretched.size - trim_r)
        rebuilt_parts.append(stretched[trim_l:core_end])

    assembled = _crossfade_concat(rebuilt_parts, xfade_samples)
    assembled = np.clip(assembled, -0.995, 0.995)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = output.with_name(f".{output.stem}.pace.{os.getpid()}.{threading.get_ident()}.wav")
    _write_wav_pcm16(tmp_p, assembled, sr)
    os.replace(tmp_p, output)
    after = measure_beat_articulation(assembled, sr, text)
    return {
        "stretched": True,
        "tempo_ratio": round(tempo_ratio, 4),
        "before": before,
        "after": after,
    }


def _normalize_active_rms_array(audio: np.ndarray, sr: int, target_dbfs: float = -20.0) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    win = max(64, int(round(0.020 * sr)))
    hop = max(32, int(round(0.010 * sr)))
    if arr.size < win * 2:
        return arr
    n_f = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(arr, shape=(n_f, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    p85 = float(np.percentile(rms, 85))
    if p85 <= 1e-6:
        return arr
    act = rms[rms >= max(1e-4, p85 * 0.22)]
    if act.size == 0:
        return arr
    cur_rms = float(np.mean(act))
    target_rms = 10.0 ** (target_dbfs / 20.0)
    return arr * (target_rms / max(1e-6, cur_rms))


def compute_voiced_ltas_db(audio: np.ndarray, sr: int, n_fft: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """Compute intensity-normalized Long-Term Average Spectrum (dB) over voiced speech frames."""
    normed = _normalize_active_rms_array(audio, sr, target_dbfs=-20.0)
    hop = n_fft // 2
    if normed.size < n_fft:
        padded = np.zeros(n_fft, dtype=np.float64)
        padded[: normed.size] = normed
        normed = padded
    n_f = max(1, (normed.size - n_fft) // hop + 1)
    frames = np.lib.stride_tricks.as_strided(
        normed, shape=(n_f, n_fft), strides=(normed.strides[0] * hop, normed.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    p85 = float(np.percentile(rms, 85))
    voiced = frames[rms >= max(1e-4, p85 * 0.24)]
    if voiced.shape[0] < 2:
        voiced = frames
    window = np.hanning(n_fft)
    psd = np.mean(np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))
    ltas_db = 10.0 * np.log10(np.maximum(1e-12, psd))
    return freqs, ltas_db


def fractional_octave_smooth_db(freqs: np.ndarray, spec_db: np.ndarray, octave_fraction: float = 1.0) -> np.ndarray:
    """Smooth dB spectrum across `octave_fraction` octaves (e.g. 0.5 = half-octave, 1.0 = full octave)."""
    out = np.copy(spec_db)
    half_bw = 2.0 ** (0.5 * max(0.08, octave_fraction))
    for i, f in enumerate(freqs):
        if f <= 20.0:
            continue
        f_lo = f / half_bw
        f_hi = f * half_bw
        i0 = int(np.searchsorted(freqs, f_lo, side="left"))
        i1 = int(np.searchsorted(freqs, f_hi, side="right"))
        if i1 > i0:
            out[i] = float(np.mean(spec_db[i0:i1]))
    return out


def design_damped_ltas_fir(
    freqs: np.ndarray,
    source_ltas_db: np.ndarray,
    target_ltas_db: np.ndarray,
    sr: int,
    *,
    strength: float = 0.55,
    max_gain_db: float = 3.2,
    protect_formant_core: bool = False,
    numtaps: int = 257,
) -> np.ndarray:
    """Design a linear-phase FIR EQ filter harmonizing mic/room tilt without distorting identity formants."""
    nyq = 0.5 * float(sr)
    raw_delta = (target_ltas_db - source_ltas_db) * float(strength)
    mask = np.ones_like(freqs, dtype=np.float64)

    for i, f in enumerate(freqs):
        if f < 85.0:
            mask[i] = 0.0
        elif f < 165.0:
            mask[i] = (f - 85.0) / 80.0
        elif protect_formant_core and 320.0 <= f <= 1900.0:
            # Dampen correction across F1/F2 vowel-formant core so male vs female vocal tract stays authentic.
            mask[i] = 0.36
        elif f > min(9600.0, nyq * 0.88):
            hi_start = min(9600.0, nyq * 0.88)
            hi_end = min(11500.0, nyq * 0.98)
            mask[i] = max(0.0, 1.0 - (f - hi_start) / max(100.0, hi_end - hi_start))

    clamped_db = np.clip(raw_delta * mask, -abs(max_gain_db), abs(max_gain_db))
    clamped_db = fractional_octave_smooth_db(freqs, clamped_db, octave_fraction=0.35)
    clamped_db[0] = 0.0
    clamped_db[-1] = 0.0
    gains = 10.0 ** (clamped_db / 20.0)

    if numtaps % 2 == 0:
        numtaps += 1
    if firwin2 is not None:
        norm_f = np.clip(freqs / nyq, 0.0, 1.0)
        norm_f[0] = 0.0
        norm_f[-1] = 1.0
        # Ensure strictly non-decreasing grid
        return firwin2(numtaps, norm_f, gains)

    # Pure-NumPy linear-phase FIR fallback via windowed real IFFT
    h_full = np.fft.irfft(gains, n=(freqs.size - 1) * 2)
    half = numtaps // 2
    h_centered = np.concatenate([h_full[-half:], h_full[: half + 1]])
    return h_centered * np.hanning(numtaps)


def apply_fir_filter(audio: np.ndarray, fir: np.ndarray) -> np.ndarray:
    if fftconvolve is not None:
        return fftconvolve(audio, fir, mode="same")
    return np.convolve(audio, fir, mode="same")


def coalesce_vocative_honorific_pause(
    audio: np.ndarray,
    sr: int,
    text: str,
    *,
    max_allowed_gap_ms: float = 26.0,
    target_gap_ms: float = 12.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Compact any stochastic intra-name gap (>26ms) in vocative/greeting openings matching configured brand patterns."""
    from brand_rules import get_vocative_head_patterns
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    clean_txt = _BRACE_NOTE_RE.sub("", str(text or "")).strip()
    m_head = None
    for pat in get_vocative_head_patterns():
        m_head = pat.match(clean_txt)
        if m_head is not None:
            break
    if arr.size < int(0.45 * sr) or sr <= 0 or m_head is None:
        return arr, {"coalesced": False}

    prefix_txt = m_head.group("prefix") if "prefix" in m_head.re.groupindex else ""
    prefix_cjk = len(_CJK_CHAR_RE.findall(prefix_txt or ""))
    extra_s = max(0, prefix_cjk - 1) * 0.22 if prefix_cjk > 1 else 0.0
    scan_end = min(arr.size, int(round((1.38 + extra_s + (0.20 if prefix_cjk >= 2 else 0.0)) * sr)))
    sub = arr[:scan_end]
    islands = segment_speech_and_pause_islands(sub, sr, min_pause_ms=26, rel_db_below_speech=21.0)
    speech_idxs = [i for i, (k, _st, _en) in enumerate(islands) if k == "speech"]
    if len(speech_idxs) < 2:
        return arr, {"coalesced": False}

    # Check consecutive speech-pause-speech triples inside the opening honorific window
    onset_sample = islands[speech_idxs[0]][1]
    rel_lo = 0.18 + (max(0, prefix_cjk - 1) * 0.12 if prefix_cjk >= 2 else 0.0)
    rel_hi = 0.74 + (prefix_cjk * 0.22 if prefix_cjk >= 2 else 0.0)
    dur_a_hi = 0.70 + (prefix_cjk * 0.22 if prefix_cjk >= 2 else 0.0)
    for pos_i in range(len(speech_idxs) - 1):
        idx_a = speech_idxs[pos_i]
        idx_b = speech_idxs[pos_i + 1]
        if idx_b != idx_a + 2 or islands[idx_a + 1][0] != "pause":
            continue
        _ka, st_a, en_a = islands[idx_a]
        _kp, st_p, en_p = islands[idx_a + 1]
        _kb, st_b, en_b = islands[idx_b]
        rel_gap_start_s = (st_p - onset_sample) / float(sr)
        dur_a_s = (en_a - st_a) / float(sr)
        dur_b_s = (en_b - st_b) / float(sr)
        gap_ms = ((en_p - st_p) / float(sr)) * 1000.0
        # Opening honorific span (>=0.10s) with spurious internal gap 27..250ms
        if rel_lo <= rel_gap_start_s <= rel_hi and 0.16 <= dur_a_s <= dur_a_hi and dur_b_s >= 0.10 and max_allowed_gap_ms < gap_ms <= 250.0:
            keep_samples = max(4, int(round((target_gap_ms / 1000.0) * sr)))
            half_keep = keep_samples // 2
            left_part = arr[: st_p + half_keep]
            right_part = arr[en_p - (keep_samples - half_keep) :]
            xfade = max(8, int(round(0.008 * sr)))
            merged = _crossfade_concat([left_part, right_part], xfade)
            return merged, {
                "coalesced": True,
                "before_gap_ms": round(gap_ms, 1),
                "after_gap_ms": round(target_gap_ms, 1),
                "rel_gap_start_s": round(rel_gap_start_s, 3),
            }
    return arr, {"coalesced": False}


def equalize_episode_takes(
    beat_specs: list[dict[str, Any]],
    work_dir: Path,
    *,
    target_voiced_cps_by_speaker: dict[str, float] | None = None,
    dual_speaker_harmonize: bool = False,
    pace_clamp: tuple[float, float] | None = None,
    deadband: float = 0.035,
) -> dict[str, Any]:
    """Universal pre-splice one-take continuity processor across all beats of an episode.

    Each item in `beat_specs` is `{"id": str, "speaker": str, "text": str, "wav_path": Path, "skip_pace": bool?}`.
    Writes equalized WAVs into `work_dir` and returns `{"wav_paths": [...], "telemetry": {...}}`.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None and beat_specs:
        try:
            pcms: list[np.ndarray] = []
            srs: list[int] = []
            beat_ids: list[str] = []
            speakers: list[str] = []
            units_list: list[float] = []
            skip_flags: list[bool] = []
            voc_specs: list[tuple[float, float, float, int] | None] = []
            for idx, b in enumerate(beat_specs):
                w, sr = _read_wav_f64(Path(b["wav_path"]))
                if w.ndim > 1:
                    w = w.mean(axis=1)
                pcms.append(np.ascontiguousarray(w.reshape(-1), dtype=np.float32))
                srs.append(int(sr))
                beat_ids.append(str(b.get("id") or idx))
                speakers.append(str(b.get("speaker") or "default"))
                txt = str(b.get("text") or "")
                units_list.append(float(count_spoken_units(txt)))
                skip_flags.append(bool(b.get("skip_pace")))
                voc_specs.append(_resolve_vocative_spec(txt))
            min_r = float(pace_clamp[0]) if pace_clamp else (0.85 if dual_speaker_harmonize else 0.89)
            max_r = float(pace_clamp[1]) if pace_clamp else (1.16 if dual_speaker_harmonize else 1.11)
            ov_map = {
                str(k): float(v)
                for k, v in (target_voiced_cps_by_speaker or {}).items()
                if v and float(v) > 0.0
            }
            out_wavs, telemetry = dsp.equalize_episode_takes_rs(
                pcms,
                srs,
                beat_ids,
                speakers,
                units_list,
                skip_flags,
                voc_specs,
                ov_map,
                bool(dual_speaker_harmonize),
                min_r,
                max_r,
                float(deadband),
                -16.0,
            )
            final_paths: list[Path] = []
            for idx, (arr, sr_i) in enumerate(zip(out_wavs, srs)):
                out_p = work_dir / f"otc_{idx:03d}_final.wav"
                tmp_p = work_dir / f".otc_{idx:03d}_final.{os.getpid()}.{threading.get_ident()}.wav"
                _write_wav_pcm16(tmp_p, np.clip(np.asarray(arr, dtype=np.float64), -0.995, 0.995), sr_i)
                os.replace(tmp_p, out_p)
                final_paths.append(out_p)
            return {"wav_paths": final_paths, "telemetry": dict(telemetry)}
        except Exception:
            pass

    import audio_baseline
    import voice_noise_guard as _vng
    par_workers = min(8, max(1, len(beat_specs)))

    def _pass0_one(item: tuple[int, dict[str, Any]]) -> tuple[int, Path, dict[str, Any], dict[str, Any] | None, bool]:
        idx, b = item
        src_p = Path(b["wav_path"])
        w, sr = _read_wav_f64(src_p)
        if w.ndim > 1:
            w = w.mean(axis=1)
        noise_info = _vng.measure_pause_noise_floor(w, sr)
        was_denoised = False
        if noise_info.get("is_noisy_take"):
            w = _vng.denoise_voice_waveform(w, sr, floor_gain_db=-26.0, oversub=1.60, hpf_hz=52.0)
            was_denoised = True
        w, voc_info = coalesce_vocative_honorific_pause(w, sr, str(b.get("text") or ""))
        voc_meta_local: dict[str, Any] | None = None
        if was_denoised or voc_info.get("coalesced"):
            coal_p = work_dir / f"otc_{idx:03d}_preclean.wav"
            _write_wav_pcm16(coal_p, np.clip(w, -0.995, 0.995), sr)
            src_p = coal_p
            if voc_info.get("coalesced"):
                voc_meta_local = voc_info
        m = measure_beat_articulation(w, sr, str(b.get("text") or ""))
        return idx, src_p, m, voc_meta_local, was_denoised

    if par_workers > 1:
        with _cf.ThreadPoolExecutor(max_workers=par_workers) as pool:
            pass0_rows = sorted(pool.map(_pass0_one, enumerate(beat_specs)), key=lambda r: r[0])
    else:
        pass0_rows = [_pass0_one(pair) for pair in enumerate(beat_specs)]

    raw_measurements: list[dict[str, Any]] = []
    cps_by_spk: dict[str, list[float]] = {}
    effective_src_paths: list[Path] = []
    vocative_coalesce_receipts: dict[str, dict[str, Any]] = {}
    denoised_beat_count = 0
    for idx, src_p, m, voc_meta_local, was_denoised in pass0_rows:
        b = beat_specs[idx]
        if was_denoised:
            denoised_beat_count += 1
        if voc_meta_local is not None:
            vocative_coalesce_receipts[str(b.get("id") or idx)] = voc_meta_local
        effective_src_paths.append(src_p)
        raw_measurements.append(m)
        if not b.get("skip_pace"):
            cps_by_spk.setdefault(str(b.get("speaker") or "default"), []).append(float(m["voiced_cps"]))

    # Determine per-speaker target `voiced_cps`. In dual-speaker dialogue, converge both speakers
    # 70% toward their shared conversational midpoint so neither speaker drags or rushes!
    resolved_targets: dict[str, float] = {}
    spk_medians = {
        spk: float(np.median(vals))
        for spk, vals in cps_by_spk.items()
        if vals
    }
    if dual_speaker_harmonize and len(spk_medians) >= 2:
        shared_conversational_cps = float(np.mean(list(spk_medians.values())))
        for spk, med_v in spk_medians.items():
            resolved_targets[spk] = round(0.22 * med_v + 0.78 * shared_conversational_cps, 3)
    else:
        for spk, med_v in spk_medians.items():
            resolved_targets[spk] = round(med_v, 3)

    if target_voiced_cps_by_speaker:
        for spk, ov in target_voiced_cps_by_speaker.items():
            if ov and ov > 0:
                resolved_targets[spk] = float(ov)

    # Pass 1: Pause-preserving articulation pace equalization (parallel per beat)
    def _pass1_one(item: tuple[int, dict[str, Any]]) -> tuple[int, Path, dict[str, Any]]:
        idx, b = item
        spk = str(b.get("speaker") or "default")
        p_out = work_dir / f"otc_{idx:03d}_paced.wav"
        src_for_pace = effective_src_paths[idx]
        voc_meta = vocative_coalesce_receipts.get(str(b.get("id") or idx))
        if b.get("skip_pace") or spk not in resolved_targets:
            shutil.copy2(src_for_pace, p_out)
            rec_item: dict[str, Any] = {
                "id": b["id"],
                "speaker": spk,
                "stretched": False,
                "tempo_ratio": 1.0,
                "before": raw_measurements[idx],
                "after": raw_measurements[idx],
            }
            if voc_meta:
                rec_item["vocative_coalesced"] = voc_meta
            return idx, p_out, rec_item
        rep = equalize_beat_articulation_pace(
            src_for_pace,
            p_out,
            text=str(b.get("text") or ""),
            target_voiced_cps=resolved_targets[spk],
            min_ratio=(pace_clamp[0] if pace_clamp else (0.85 if dual_speaker_harmonize else 0.89)),
            max_ratio=(pace_clamp[1] if pace_clamp else (1.16 if dual_speaker_harmonize else 1.11)),
            deadband=deadband,
        )
        rec_item = {"id": b["id"], "speaker": spk, **rep}
        if voc_meta:
            rec_item["vocative_coalesced"] = voc_meta
        return idx, p_out, rec_item

    if par_workers > 1:
        with _cf.ThreadPoolExecutor(max_workers=par_workers) as pool:
            pass1_rows = sorted(pool.map(_pass1_one, enumerate(beat_specs)), key=lambda r: r[0])
    else:
        pass1_rows = [_pass1_one(pair) for pair in enumerate(beat_specs)]
    paced_paths: list[Path] = [r[1] for r in pass1_rows]
    pace_receipts: list[dict[str, Any]] = [r[2] for r in pass1_rows]

    # Pass 2a: Parallel HPF + LTAS extraction
    def _pass2a_one(item: tuple[int, dict[str, Any], Path]) -> tuple[int, np.ndarray, np.ndarray, np.ndarray, int]:
        idx, _b, p_wav = item
        w, sr = _read_wav_f64(p_wav)
        if w.ndim > 1:
            w = w.mean(axis=1)
        w = w.reshape(-1)
        if butter is not None and sosfiltfilt is not None and w.size > 256:
            sos_hp = butter(2, 80.0, btype="highpass", fs=sr, output="sos")
            w = sosfiltfilt(sos_hp, w)
        freqs, ltas_db = compute_voiced_ltas_db(w, sr, n_fft=2048)
        return idx, w, freqs, ltas_db, sr

    p2a_inputs = [(i, b, p) for i, (b, p) in enumerate(zip(beat_specs, paced_paths))]
    if par_workers > 1:
        with _cf.ThreadPoolExecutor(max_workers=par_workers) as pool:
            pass2a_rows = sorted(pool.map(_pass2a_one, p2a_inputs), key=lambda r: r[0])
    else:
        pass2a_rows = [_pass2a_one(item) for item in p2a_inputs]

    ltas_by_idx: list[tuple[np.ndarray, np.ndarray, np.ndarray, int]] = []
    spk_ltas_stack: dict[str, list[np.ndarray]] = {}
    ref_freqs: np.ndarray | None = None
    for idx, w, freqs, ltas_db, sr in pass2a_rows:
        ref_freqs = freqs
        ltas_by_idx.append((w, freqs, ltas_db, sr))
        spk_ltas_stack.setdefault(str(beat_specs[idx].get("speaker") or "default"), []).append(ltas_db)

    spk_median_ltas: dict[str, np.ndarray] = {
        spk: np.median(np.vstack(rows), axis=0)
        for spk, rows in spk_ltas_stack.items()
        if rows
    }

    # If dual-speaker dialogue, compute a shared 1-octave-smoothed room/mic target spectrum!
    shared_room_ltas_1oct: np.ndarray | None = None
    if dual_speaker_harmonize and len(spk_median_ltas) >= 2 and ref_freqs is not None:
        smoothed_spks = [
            fractional_octave_smooth_db(ref_freqs, med_db, octave_fraction=1.0)
            for med_db in spk_median_ltas.values()
        ]
        shared_room_ltas_1oct = np.mean(np.vstack(smoothed_spks), axis=0)

    # Pass 2b: Parallel FIR filtering, leveling & final spectral centroid measurement
    def _pass2b_one(item: tuple[int, dict[str, Any], tuple[np.ndarray, np.ndarray, np.ndarray, int]]) -> tuple[int, Path, str, float | None, float]:
        idx, b, (w, freqs, beat_ltas_db, sr) = item
        spk = str(b.get("speaker") or "default")
        spk_med = spk_median_ltas.get(spk, beat_ltas_db)
        fir_intra = design_damped_ltas_fir(
            freqs,
            fractional_octave_smooth_db(freqs, beat_ltas_db, octave_fraction=0.5),
            fractional_octave_smooth_db(freqs, spk_med, octave_fraction=0.5),
            sr,
            strength=0.65,
            max_gain_db=2.6,
            protect_formant_core=False,
            numtaps=257,
        )
        w_eq = apply_fir_filter(w, fir_intra)
        if shared_room_ltas_1oct is not None:
            spk_1oct = fractional_octave_smooth_db(freqs, spk_med, octave_fraction=1.0)
            fir_room = design_damped_ltas_fir(
                freqs,
                spk_1oct,
                shared_room_ltas_1oct,
                sr,
                strength=0.54,
                max_gain_db=3.6,
                protect_formant_core=True,
                numtaps=257,
            )
            w_eq = apply_fir_filter(w_eq, fir_room)
        w_eq = np.clip(w_eq, -0.99, 0.99)
        eq_tmp = work_dir / f"otc_{idx:03d}_eq.wav"
        lv_out = work_dir / f"otc_{idx:03d}_final.wav"
        _write_wav_pcm16(eq_tmp, w_eq, sr)
        lv_info = audio_baseline.level_beat(eq_tmp, lv_out, target_lufs=-16.0)
        use_p = lv_out if lv_info.get("leveled") else eq_tmp
        w_fin, sr_fin = _read_wav_f64(use_p)
        if w_fin.ndim > 1:
            w_fin = w_fin.mean(axis=1)
        m_fin = measure_beat_articulation(w_fin, sr_fin, str(b.get("text") or ""))
        cps_val = None if b.get("skip_pace") else float(m_fin["voiced_cps"])
        spec_mag = np.abs(np.fft.rfft(w_fin))
        f_grid = np.fft.rfftfreq(w_fin.size, 1.0 / float(sr_fin))
        cent = round(float(np.sum(f_grid * spec_mag) / max(1e-9, float(np.sum(spec_mag)))), 1)
        return idx, use_p, spk, cps_val, cent

    p2b_inputs = [(i, b, ltas_by_idx[i]) for i, b in enumerate(beat_specs)]
    if par_workers > 1:
        with _cf.ThreadPoolExecutor(max_workers=par_workers) as pool:
            pass2b_rows = sorted(pool.map(_pass2b_one, p2b_inputs), key=lambda r: r[0])
    else:
        pass2b_rows = [_pass2b_one(item) for item in p2b_inputs]

    final_paths: list[Path] = []
    after_cps_by_spk: dict[str, list[float]] = {}
    after_centroids_by_spk: dict[str, list[float]] = {}
    for _idx, use_p, spk, cps_val, cent in pass2b_rows:
        final_paths.append(use_p)
        if cps_val is not None:
            after_cps_by_spk.setdefault(spk, []).append(cps_val)
        after_centroids_by_spk.setdefault(spk, []).append(cent)

    spk_summary: dict[str, Any] = {}
    for spk in set(list(cps_by_spk.keys()) + list(after_cps_by_spk.keys())):
        b_vals = cps_by_spk.get(spk) or [0.0]
        a_vals = after_cps_by_spk.get(spk) or b_vals
        c_vals = after_centroids_by_spk.get(spk) or [0.0]
        spk_summary[spk] = {
            "target_voiced_cps": resolved_targets.get(spk),
            "before_voiced_cps_min": round(min(b_vals), 3),
            "before_voiced_cps_max": round(max(b_vals), 3),
            "before_max_min_ratio": round(max(b_vals) / max(0.05, min(b_vals)), 3),
            "after_voiced_cps_min": round(min(a_vals), 3),
            "after_voiced_cps_max": round(max(a_vals), 3),
            "after_max_min_ratio": round(max(a_vals) / max(0.05, min(a_vals)), 3),
            "after_mean_centroid_hz": round(float(np.mean(c_vals)), 1),
            "after_centroid_std_hz": round(float(np.std(c_vals)), 1),
        }

    return {
        "wav_paths": final_paths,
        "telemetry": {
            "dual_speaker_harmonize": dual_speaker_harmonize,
            "denoised_beat_count": denoised_beat_count,
            "speakers": spk_summary,
            "beats": pace_receipts,
        },
    }


def build_wooden_stage_ir(sr: int = 24000, rt60: float = 0.19, seed: int = 42) -> np.ndarray:
    """Build a unit-energy intimate wooden-stage early-reflection impulse response (`ITDG = 8.3-14.9 ms`)."""
    rng = np.random.default_rng(seed)
    length = max(64, int(round(sr * rt60 * 1.30)))
    ir = np.zeros(length, dtype=np.float64)

    # Incommensurate early-reflection taps (prevents metallic comb ringing)
    taps_ms = (8.3, 11.7, 14.9, 18.2, 21.8, 25.4, 29.1, 33.6)
    amps = (0.85, -0.72, 0.64, -0.58, 0.48, -0.40, 0.34, -0.28)
    for t_ms, amp in zip(taps_ms, amps):
        idx = int(round(t_ms * 1e-3 * sr))
        if idx < length:
            ir[idx] += amp

    tail_start = min(length - 1, int(round(0.021 * sr)))
    if length > tail_start + 4:
        t = np.arange(length - tail_start, dtype=np.float64) / float(sr)
        decay = np.exp(-6.907755 * t / max(0.08, rt60))
        ir[tail_start:] += rng.standard_normal(length - tail_start) * decay * 0.13

    if butter is not None and sosfiltfilt is not None and length > 64:
        hi_cut = min(5500.0, 0.45 * float(sr))
        sos_bp = butter(2, [200.0, hi_cut], btype="bandpass", fs=sr, output="sos")
        ir = sosfiltfilt(sos_bp, ir)

    norm = float(np.linalg.norm(ir))
    if norm > 1e-12:
        ir = ir / norm
    return ir


def generate_pink_brown_room_tone(
    n_samples: int,
    sr: int = 24000,
    *,
    alpha: float = 0.70,
    target_dbfs: float = -82.0,
    seed: int = 7,
) -> np.ndarray:
    """Generate a seamless continuous pink-brown (`1/f^alpha`) studio air bed across the full episode."""
    if n_samples <= 0:
        return np.zeros(0, dtype=np.float64)
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n_samples)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n_samples, d=1.0 / float(sr))
    scale = np.zeros_like(freqs)
    scale[1:] = 1.0 / (freqs[1:] ** alpha)
    bed = np.fft.irfft(spec * scale, n=n_samples)
    if butter is not None and sosfiltfilt is not None and n_samples > 128:
        hi_cut = min(7600.0, 0.45 * float(sr))
        sos_bp = butter(2, [55.0, hi_cut], btype="bandpass", fs=sr, output="sos")
        bed = sosfiltfilt(sos_bp, bed)
    rms = float(np.sqrt(np.mean(bed * bed))) + 1e-12
    target_rms = 10.0 ** (target_dbfs / 20.0)
    return bed * (target_rms / rms)


def apply_shared_stage_acoustics(
    voice_wav: Path,
    output_wav: Path,
    *,
    rt60: float = 0.19,
    wet_db: float = -25.0,
    room_tone_dbfs: float = -82.0,
    seed: int = 42,
) -> dict[str, Any]:
    """Apply shared wooden-stage early reflections and continuous `-82.0 dBFS` room-tone bed after loudness norm."""
    audio, sr = _read_wav_f64(voice_wav)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = audio.reshape(-1)
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None:
        try:
            mixed_rs, meta_rs = dsp.apply_shared_stage_acoustics_rs(
                np.ascontiguousarray(audio, dtype=np.float32),
                int(sr),
                float(rt60),
                float(wet_db),
                float(room_tone_dbfs),
                int(seed) & 0xFFFFFFFFFFFFFFFF,
            )
            output_wav.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = output_wav.with_name(f".{output_wav.stem}.stage.{os.getpid()}.{threading.get_ident()}.wav")
            _write_wav_pcm16(tmp_p, np.asarray(mixed_rs, dtype=np.float64), sr)
            os.replace(tmp_p, output_wav)
            return dict(meta_rs)
        except Exception:
            pass
    ir = build_wooden_stage_ir(sr=sr, rt60=rt60, seed=seed)
    if fftconvolve is not None:
        wet = fftconvolve(audio, ir, mode="full")[: audio.size]
    else:
        wet = np.convolve(audio, ir, mode="full")[: audio.size]
    wet_gain = 10.0 ** (wet_db / 20.0)
    room_bed = generate_pink_brown_room_tone(audio.size, sr=sr, target_dbfs=room_tone_dbfs, seed=seed + 5)

    # Fade room bed smoothly over first/last 120ms so file edges never click
    edge = min(audio.size // 6, int(round(0.120 * sr)))
    if edge > 4:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, edge, dtype=np.float64)))
        room_bed[:edge] *= ramp
        room_bed[-edge:] *= ramp[::-1]

    mixed = audio + wet_gain * wet + room_bed
    ceiling = 10.0 ** (-1.05 / 20.0)
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > ceiling:
        mixed = mixed * (ceiling / peak)

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = output_wav.with_name(f".{output_wav.stem}.stage.{os.getpid()}.{threading.get_ident()}.wav")
    _write_wav_pcm16(tmp_p, mixed, sr)
    os.replace(tmp_p, output_wav)
    return {
        "rt60_s": rt60,
        "wet_db": wet_db,
        "room_tone_dbfs": room_tone_dbfs,
        "sample_rate": sr,
        "duration_s": round(mixed.size / float(sr), 3),
    }
