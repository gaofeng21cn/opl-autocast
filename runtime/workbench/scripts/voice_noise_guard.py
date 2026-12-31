#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upstream Voice Anchor & Program Audio Broadband Noise-Floor Guard.

Eliminates the 3-link neural zero-shot voice-cloning background-noise chain:
1. Reference / prosody anchor contamination (`-37..-45 dBFS` `0..3.6 kHz` room static)
   encoded directly into `AudioVAE` `ref_audio_latents` / `prompt_latents`.
2. Rolling continuation compounding (`rolling_beat_continuation=True`) across beats.
3. Inter-sentence `0x0000` splice-gap pumping contrast when a static curtain switches
   on/off at every sentence boundary.

All STFT/iSTFT, high-pass, frequency-median, and morphological dilation primitives are
implemented in pure vectorized NumPy (4x-overlap exact-COLA Hann window, exact sample
length conservation, bounded chunked memory `SE-R5`) with optional SciPy acceleration.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import hashlib
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only environment
    np = None  # type: ignore[assignment]

try:
    import soundfile as sf
except ImportError:  # pragma: no cover
    sf = None  # type: ignore[assignment]

try:
    from scipy.signal import butter as _sp_butter, sosfiltfilt as _sp_sosfiltfilt
except Exception:  # pragma: no cover
    _sp_butter = None  # type: ignore[assignment]
    _sp_sosfiltfilt = None  # type: ignore[assignment]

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


from workbench_core.probabilistic_profiles import get_voice_defaults as _v4_voice_defaults
_V4_VDEF = _v4_voice_defaults()
ANCHOR_MAX_PAUSE_P12_DBFS = float(_V4_VDEF.get("anchor_max_pause_p12_dbfs", -58.0))
ANCHOR_MAX_PAUSE_MID_DB = float(_V4_VDEF.get("anchor_max_pause_mid_db", -64.0))
TAKE_MAX_PAUSE_MID_DB = float(_V4_VDEF.get("take_max_pause_mid_db", -62.0))
TAKE_MAX_PAUSE_HISS_DB = float(_V4_VDEF.get("take_max_pause_hiss_db", -65.0))
SANITIZED_ANCHOR_CACHE_MAX_FILES = int(_V4_VDEF.get("sanitized_anchor_cache_max_files", 32))

_ANCHOR_CACHE_LOCK = threading.RLock()
_ANCHOR_MEMO: dict[tuple[str, int, int], tuple[str, bool, dict[str, Any]]] = {}


def _read_wav_f32(path: Path | str) -> tuple[np.ndarray, int]:
    if np is None:
        raise RuntimeError("voice_noise_guard requires numpy")
    if sf is not None:
        arr, sr = sf.read(str(path), dtype="float32")
        return np.asarray(arr, dtype=np.float32), int(sr)
    import wave

    with wave.open(str(path), "rb") as wf:
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        pcm = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sw}")
    if nch > 1:
        pcm = pcm.reshape(-1, nch)
    return pcm, int(sr)


def _write_wav_pcm16_atomic(path: Path, data: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".wav", dir=str(path.parent))
    os.close(fd)
    tmp_p = Path(tmp_str)
    try:
        arr = np.clip(np.asarray(data, dtype=np.float32), -0.995, 0.995)
        if sf is not None:
            sf.write(str(tmp_p), arr, int(sr), format="WAV", subtype="PCM_16")
        else:
            import wave

            nch = 1 if arr.ndim <= 1 else int(arr.shape[1])
            pcm16 = np.round(arr * 32767.0).astype("<i2")
            with wave.open(str(tmp_p), "wb") as wf:
                wf.setnchannels(nch)
                wf.setsampwidth(2)
                wf.setframerate(int(sr))
                wf.writeframes(pcm16.tobytes())
        with open(tmp_p, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_p, path)
    finally:
        tmp_p.unlink(missing_ok=True)


def _zero_phase_highpass(x: np.ndarray, sr: int, cutoff_hz: float) -> np.ndarray:
    if cutoff_hz <= 5.0 or x.size < 256:
        return x
    if _sp_butter is not None and _sp_sosfiltfilt is not None:
        sos = _sp_butter(2, float(cutoff_hz), btype="highpass", fs=float(sr), output="sos")
        return _sp_sosfiltfilt(sos, x)
    # Exact zero-phase 4th-order Butterworth magnitude response via real FFT
    n = int(x.size)
    n_fft = 1 << (n + 512 - 1).bit_length()
    spec = np.fft.rfft(x, n=n_fft)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))
    ratio = float(cutoff_hz) / np.maximum(freqs, 1e-4)
    resp = 1.0 / (1.0 + (ratio ** 4))
    resp[0] = 0.0
    return np.fft.irfft(spec * resp, n=n_fft)[:n]


def _cola_stft(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, int, int, int]:
    """4x-overlap periodic-Hann STFT satisfying exact constant-overlap-add (`sum w^2 == 1.5`)."""
    hop = max(16, int(round(0.008 * sr)))
    nperseg = 4 * hop
    pad = 3 * hop
    orig_len = int(x.size)
    rem = (orig_len + 2 * pad - nperseg) % hop
    tail_extra = (hop - rem) % hop
    x_pad = np.pad(np.ascontiguousarray(x, dtype=np.float64), (pad, pad + tail_extra), mode="constant")
    n_frames = (x_pad.size - nperseg) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        x_pad,
        shape=(n_frames, nperseg),
        strides=(x_pad.strides[0] * hop, x_pad.strides[0]),
    )
    n_grid = np.arange(nperseg, dtype=np.float64)
    win = 0.5 * (1.0 - np.cos(2.0 * math.pi * n_grid / float(nperseg)))
    Zxx = np.fft.rfft(frames * win[None, :], axis=1).T  # (F, T)
    freqs = np.fft.rfftfreq(nperseg, d=1.0 / float(sr))
    return freqs, Zxx, nperseg, hop, orig_len


def _cola_istft(Zxx: np.ndarray, nperseg: int, hop: int, orig_len: int) -> np.ndarray:
    """Exact inverse of `_cola_stft` returning `orig_len` samples with `< 1e-14` reconstruction error."""
    pad = 3 * hop
    n_frames = int(Zxx.shape[1])
    total_len = (n_frames - 1) * hop + nperseg
    n_grid = np.arange(nperseg, dtype=np.float64)
    # For 4x-overlap periodic Hann, sum_m w[n - m*hop]^2 == 1.5 identically at all interior samples.
    synth_win = (0.5 * (1.0 - np.cos(2.0 * math.pi * n_grid / float(nperseg)))) / 1.5
    time_frames = np.fft.irfft(Zxx.T, n=nperseg, axis=1) * synth_win[None, :]
    out = np.zeros(total_len, dtype=np.float64)
    # Vectorized 4-phase overlap-add (zero Python frame loop!)
    for phase in range(4):
        sub = time_frames[phase::4]  # (K, 4*hop)
        if sub.size == 0:
            continue
        flat = sub.reshape(-1)
        start = phase * hop
        out[start : start + flat.size] += flat
    return out[pad : pad + orig_len]


def _smooth_gain_2d(gain: np.ndarray) -> np.ndarray:
    """Fast 3x2 frequency-time smoothing equivalent to `uniform_filter(size=(3, 2), mode='nearest')`."""
    g_f = np.pad(gain, ((1, 1), (0, 0)), mode="edge")
    sm_f = (g_f[:-2, :] + g_f[1:-1, :] + g_f[2:, :]) / 3.0
    g_t = np.pad(sm_f, ((0, 0), (1, 0)), mode="edge")
    return 0.5 * (g_t[:, :-1] + g_t[:, 1:])


def _dilate_1d_5(vec: np.ndarray) -> np.ndarray:
    """Exact 1D max-filter (`size=5`, `mode='edge'`) in pure NumPy."""
    if vec.size == 0:
        return vec
    vp = np.pad(vec, (2, 2), mode="edge")
    n = vec.size
    return np.maximum.reduce([vp[i : i + n] for i in range(5)])


def _freq_median_1d(col: np.ndarray, width: int = 9) -> np.ndarray:
    """1D median filter along frequency bins (`col` shape `(F, 1)` or `(F,)`) to reject narrow harmonic peaks."""
    arr = np.asarray(col, dtype=np.float64).reshape(-1)
    half = width // 2
    padded = np.pad(arr, (half, half), mode="edge")
    view = np.lib.stride_tricks.as_strided(
        padded,
        shape=(arr.size, width),
        strides=(padded.strides[0], padded.strides[0]),
    )
    return np.median(view, axis=1)


def _sliding_local_noise_floor(mag2: np.ndarray, hop_sec: float = 0.008) -> np.ndarray:
    """Fast block-strided 14th-percentile local minimum-statistics noise floor over ~1.5s windows."""
    n_frames = int(mag2.shape[1])
    block = 8  # 64ms per block
    n_blocks = n_frames // block
    if n_blocks < 8:
        return np.percentile(mag2, 15, axis=1, keepdims=True)
    trimmed = mag2[:, : n_blocks * block].reshape(mag2.shape[0], n_blocks, block)
    blk_min = np.mean(trimmed, axis=2)  # (F, B)
    win_b = min(n_blocks, max(6, int(round(1.5 / (hop_sec * block)))))
    half_l = win_b // 2
    half_r = win_b - 1 - half_l
    padded = np.pad(blk_min, ((0, 0), (half_l, half_r)), mode="edge")
    view = np.lib.stride_tricks.as_strided(
        padded,
        shape=(blk_min.shape[0], n_blocks, win_b),
        strides=(padded.strides[0], padded.strides[1], padded.strides[1]),
    )
    blk_p14 = np.percentile(view, 14, axis=2)  # (F, B)
    expanded = np.repeat(blk_p14, block, axis=1)
    if expanded.shape[1] < n_frames:
        tail = np.repeat(blk_p14[:, -1:], n_frames - expanded.shape[1], axis=1)
        expanded = np.concatenate([expanded, tail], axis=1)
    return expanded[:, :n_frames]


def _decision_directed_wiener_gain(
    mag2: np.ndarray,
    noise_eff: np.ndarray,
    *,
    g_min: float,
    alpha_dd: float = 0.92,
) -> np.ndarray:
    """Ephraim-Malah decision-directed a-priori SNR Wiener gain (`(F, T)`)."""
    post_snr = mag2 / np.maximum(noise_eff, 1e-18)
    gain = np.empty_like(post_snr)
    single_col = noise_eff.shape[1] == 1
    n0 = np.maximum(noise_eff[:, 0], 1e-18)
    prev_clean2 = np.maximum(mag2[:, 0] - n0, 0.0)
    one_minus_a = 1.0 - alpha_dd
    for t in range(mag2.shape[1]):
        n_col = n0 if single_col else np.maximum(noise_eff[:, t], 1e-18)
        xi = alpha_dd * (prev_clean2 / n_col) + one_minus_a * np.maximum(post_snr[:, t] - 1.0, 0.0)
        g_col = np.maximum(g_min, xi / (1.0 + xi))
        gain[:, t] = g_col
        prev_clean2 = (g_col * g_col) * mag2[:, t]
    return gain


def measure_pause_noise_floor(audio: np.ndarray, sr: int) -> dict[str, Any]:
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None and int(sr) > 0:
        a_in = np.asarray(audio, dtype=np.float32)
        if a_in.ndim > 1:
            a_in = np.mean(a_in, axis=-1, dtype=np.float32)
        a_1d = np.ascontiguousarray(a_in.reshape(-1), dtype=np.float32)
        return dict(dsp.measure_pause_noise_floor_rs(a_1d, int(sr)))
    """Measure intra-pause noise floor (dBFS) and STFT mid/hiss pause band PSDs.

    Uses the 60th-75th percentile across detected non-speech pause frames (`<= speech_p85 - 16 dB`)
    so that:
    - Continuous tones/utterances with zero pauses are never misclassified as noisy (`has_pauses=False`).
    - Already-clean anchors with `-85..-120 dBFS` pauses measure `<= -80 dBFS` (`is_noisy_anchor=False`).
    - Spliced tracks mixing `0x0000` inter-beat gaps with noisy intra-beat pauses accurately report
      the intra-beat pause static level rather than being masked by the `0x0000` gaps.
    """
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size < max(512, int(0.12 * sr)) or sr <= 0:
        return {
            "has_pauses": False,
            "pause_p12_dbfs": -120.0,
            "pause_mid_250_4200_db": -120.0,
            "pause_hiss_900_3800_db": -120.0,
            "speech_p85_dbfs": -120.0,
            "snr_db": 99.0,
            "is_noisy_anchor": False,
            "is_noisy_take": False,
        }

    w = max(64, int(round(0.020 * sr)))
    h = max(32, int(round(0.010 * sr)))
    nf = max(1, (arr.size - w) // h + 1)
    frames = np.lib.stride_tricks.as_strided(
        arr, shape=(nf, w), strides=(arr.strides[0] * h, arr.strides[0])
    )
    rms_db = 20.0 * np.log10(np.sqrt(np.mean(frames * frames, axis=1)) + 1e-12)
    active_cand = rms_db[rms_db > -70.0]
    if active_cand.size < 4:
        return {
            "has_pauses": False,
            "pause_p12_dbfs": -120.0,
            "pause_mid_250_4200_db": -120.0,
            "pause_hiss_900_3800_db": -120.0,
            "speech_p85_dbfs": -120.0,
            "snr_db": 99.0,
            "is_noisy_anchor": False,
            "is_noisy_take": False,
        }
    speech_p85 = float(np.percentile(active_cand, 85))
    pause_rms_mask = rms_db <= (speech_p85 - 16.0)
    if int(np.sum(pause_rms_mask)) < 6:
        return {
            "has_pauses": False,
            "pause_p12_dbfs": -120.0,
            "pause_mid_250_4200_db": -120.0,
            "pause_hiss_900_3800_db": -120.0,
            "speech_p85_dbfs": round(speech_p85, 2),
            "snr_db": 99.0,
            "is_noisy_anchor": False,
            "is_noisy_take": False,
        }

    p_vals = rms_db[pause_rms_mask]
    nz_p_vals = p_vals[p_vals > -92.0]
    if nz_p_vals.size >= max(4, int(0.15 * p_vals.size)):
        pause_floor_db = float(np.percentile(nz_p_vals, 60))
    else:
        pause_floor_db = float(np.percentile(p_vals, 75))

    freqs, Zxx, nperseg, _hop, _olen = _cola_stft(arr, sr)
    parseval_norm = 0.5 * (float(nperseg) ** 2) * 0.375
    mag2_norm = (np.abs(Zxx) ** 2) / max(1.0, parseval_norm)
    tot_db = 10.0 * np.log10(np.sum(mag2_norm, axis=0) + 1e-16)
    p_stft_mask = tot_db <= (speech_p85 - 16.0)
    if int(np.sum(p_stft_mask)) >= 6:
        mid_bins = (freqs >= 380.0) & (freqs <= 4200.0)
        hiss_bins = (freqs >= 900.0) & (freqs <= 3800.0)
        mid_p = 10.0 * np.log10(np.sum(mag2_norm[mid_bins][:, p_stft_mask], axis=0) + 1e-16)
        hiss_p = 10.0 * np.log10(np.sum(mag2_norm[hiss_bins][:, p_stft_mask], axis=0) + 1e-16)
        nz_mid = mid_p[tot_db[p_stft_mask] > -92.0]
        nz_hiss = hiss_p[tot_db[p_stft_mask] > -92.0]
        if nz_mid.size >= max(4, int(0.15 * mid_p.size)):
            mid_db = float(np.percentile(nz_mid, 60))
            hiss_db = float(np.percentile(nz_hiss, 60))
        else:
            mid_db = float(np.percentile(mid_p, 75))
            hiss_db = float(np.percentile(hiss_p, 75))
    else:
        mid_db = pause_floor_db
        hiss_db = pause_floor_db

    snr_db = speech_p85 - pause_floor_db
    is_noisy_anchor = (pause_floor_db > ANCHOR_MAX_PAUSE_P12_DBFS) or (mid_db > ANCHOR_MAX_PAUSE_MID_DB)
    is_noisy_take = (
        (snr_db < 38.0)
        and ((mid_db > TAKE_MAX_PAUSE_MID_DB) or (hiss_db > TAKE_MAX_PAUSE_HISS_DB))
    )
    return {
        "has_pauses": True,
        "pause_p12_dbfs": round(pause_floor_db, 2),
        "pause_mid_250_4200_db": round(mid_db, 2),
        "pause_hiss_900_3800_db": round(hiss_db, 2),
        "speech_p85_dbfs": round(speech_p85, 2),
        "snr_db": round(snr_db, 2),
        "is_noisy_anchor": bool(is_noisy_anchor),
        "is_noisy_take": bool(is_noisy_take),
    }


def denoise_voice_waveform(
    audio: np.ndarray,
    sr: int,
    *,
    floor_gain_db: float = -34.0,
    oversub: float = 1.85,
    hpf_hz: float = 52.0,
) -> np.ndarray:
    """F0-preserving decision-directed STFT Wiener + soft speech-presence pause denoiser for pure voice."""
    orig_dtype = audio.dtype if hasattr(audio, "dtype") else np.float32
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None and int(sr) > 0:
        if audio.ndim > 1:
            chans = [
                dsp.denoise_voice_waveform_rs(
                    np.ascontiguousarray(audio[:, c], dtype=np.float32).reshape(-1),
                    int(sr),
                    float(floor_gain_db),
                    float(oversub),
                    float(hpf_hz),
                )
                for c in range(audio.shape[1])
            ]
            out_nd = np.stack(chans, axis=1)
            return out_nd.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=False)
        x_f32 = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        out_1d = dsp.denoise_voice_waveform_rs(
            x_f32,
            int(sr),
            float(floor_gain_db),
            float(oversub),
            float(hpf_hz),
        )
        return out_1d.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=False)
    if audio.ndim > 1:
        chans = [
            denoise_voice_waveform(audio[:, c], sr, floor_gain_db=floor_gain_db, oversub=oversub, hpf_hz=hpf_hz)
            for c in range(audio.shape[1])
        ]
        out_nd = np.stack(chans, axis=1)
        return out_nd.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=False)

    x = np.asarray(audio, dtype=np.float64).reshape(-1)
    if x.size < max(256, int(0.10 * sr)) or sr <= 0:
        return x.astype(np.float64 if orig_dtype == np.float64 else np.float32)

    x_hp = _zero_phase_highpass(x, sr, hpf_hz)
    freqs, Zxx, nperseg, hop, orig_len = _cola_stft(x_hp, sr)
    mag2 = np.abs(Zxx) ** 2
    win_norm2 = float(nperseg) ** 2 * 0.375
    frame_energy_db = 10.0 * np.log10((np.sum(mag2, axis=0) / max(1.0, win_norm2)) + 1e-16)

    non_zero = frame_energy_db > -84.0
    if int(np.sum(non_zero)) < 8:
        return x_hp.astype(np.float64 if orig_dtype == np.float64 else np.float32)

    nz_vals = frame_energy_db[non_zero]
    p85 = float(np.percentile(nz_vals, 85))
    p15 = float(np.percentile(nz_vals, 15))
    noise_thr = min(p85 - 20.0, max(p15 + 2.5, -38.0))
    noise_mask = non_zero & (frame_energy_db <= noise_thr)
    if int(np.sum(noise_mask)) < 6:
        noise_mask = non_zero & (frame_energy_db <= np.percentile(nz_vals, 20))

    noise_psd = np.percentile(mag2[:, noise_mask], 78, axis=1, keepdims=True)
    if mag2.shape[1] > 160:
        local_noise = _sliding_local_noise_floor(mag2, hop / float(sr)) * 1.35
        noise_psd = np.maximum(noise_psd * 0.72, local_noise)

    # Protect F0 fundamental band (75..235 Hz) while targeting 235..4500 Hz broadband room-static shelf
    f_weight = np.ones((freqs.size, 1), dtype=np.float64)
    f_weight[(freqs >= 75.0) & (freqs < 235.0), 0] = 0.85
    f_weight[(freqs >= 235.0) & (freqs <= 4500.0), 0] = float(oversub)
    f_weight[(freqs > 4500.0) & (freqs <= 7500.0), 0] = 1.0 + 0.40 * (float(oversub) - 1.0)
    f_weight[freqs > 7500.0, 0] = 1.0

    noise_eff = noise_psd * f_weight
    g_min = 10.0 ** (float(floor_gain_db) / 20.0)
    gain = _decision_directed_wiener_gain(mag2, noise_eff, g_min=g_min, alpha_dd=0.92)
    gain = _smooth_gain_2d(gain)

    # Soft downward pause gate driven strictly by speech-band (160..4500 Hz) SNR
    sp_bins = (freqs >= 160.0) & (freqs <= 4500.0)
    noise_ref_sp = noise_psd[sp_bins, :] if noise_psd.shape[1] == mag2.shape[1] else noise_psd[sp_bins, :1]
    frame_snr_lin = np.sum(mag2[sp_bins, :], axis=0) / np.maximum(np.sum(noise_ref_sp, axis=0), 1e-16)
    frame_snr_db = 10.0 * np.log10(frame_snr_lin + 1e-12)
    gate_lin = np.clip((frame_snr_db - 2.5) / 5.5, 0.0, 1.0)
    gate_gain = g_min + (1.0 - g_min) * (gate_lin ** 1.15)
    gate_gain = _dilate_1d_5(gate_gain)

    f0_bins = (freqs >= 80.0) & (freqs < 235.0)
    voiced_cols = gate_gain > 0.82
    total_gain = np.maximum(g_min * 0.5, gain * gate_gain[None, :])
    if np.any(voiced_cols):
        total_gain[np.ix_(f0_bins, voiced_cols)] = np.maximum(total_gain[np.ix_(f0_bins, voiced_cols)], 0.92)

    x_clean = _cola_istft(Zxx * total_gain, nperseg, hop, orig_len)
    x_clean = np.clip(x_clean, -0.995, 0.995)
    return x_clean.astype(np.float64 if orig_dtype == np.float64 else np.float32)


def _prune_sanitized_cache_dir(cache_dir: Path, max_files: int = SANITIZED_ANCHOR_CACHE_MAX_FILES) -> None:
    try:
        wavs = [p for p in cache_dir.glob("*.wav") if p.is_file()]
        if len(wavs) <= max_files:
            return
        wavs.sort(key=lambda p: p.stat().st_mtime)
        for stale in wavs[: len(wavs) - max_files]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass


def sanitize_anchor_wav_file(
    wav_path: str | Path | None,
    *,
    cache_dir: Path | None = None,
    preloaded: tuple[np.ndarray, int] | None = None,
) -> tuple[str | None, bool, dict[str, Any]]:
    """Inspect a speaker/prosody anchor WAV and return `(effective_wav_path, was_sanitized, metrics)`.

    Clean studio anchors (`pause_p12 <= -58 dBFS` and `pause_mid <= -64 dB`) pass through untouched
    with zero disk writes. Contaminated anchors are denoised with F0 fundamental protection into an
    atomic content-addressed cache file so `AudioVAE.encode_latents` never clones room static.
    """
    if not wav_path:
        return None, False, {}
    p = Path(wav_path)
    if not p.is_file() or np is None:
        return str(wav_path), False, {}

    st = p.stat()
    if int(st.st_size) < 128 and preloaded is None:
        return str(wav_path), False, {}
    sig = (os.path.abspath(str(p)), int(st.st_mtime_ns), int(st.st_size))
    with _ANCHOR_CACHE_LOCK:
        hit = _ANCHOR_MEMO.get(sig)
        if hit is not None:
            cached_path, was_san, meta = hit
            if Path(cached_path).is_file():
                return cached_path, was_san, dict(meta)

    try:
        audio, sr = preloaded if preloaded is not None else _read_wav_f32(p)
    except Exception:
        return str(wav_path), False, {}
    before = measure_pause_noise_floor(audio, sr)
    if not before.get("is_noisy_anchor"):
        res = (str(p), False, before)
        with _ANCHOR_CACHE_LOCK:
            _ANCHOR_MEMO[sig] = res
        return res[0], res[1], dict(res[2])

    eff_dir = cache_dir or Path(
        _v4_cfg_get('tts_sanitized_anchor_dir', None)
        or (Path(tempfile.gettempdir()) / "opl_tts_sanitized_anchors")
    )
    eff_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    safe_stem = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in p.stem)[:48]
    out_path = eff_dir / f"{safe_stem}_{digest}_clean.wav"
    if not out_path.is_file():
        cleaned = denoise_voice_waveform(audio, sr, floor_gain_db=-36.0, oversub=1.85, hpf_hz=52.0)
        _write_wav_pcm16_atomic(out_path, cleaned, sr)
        _prune_sanitized_cache_dir(eff_dir)
    else:
        cleaned, _ = _read_wav_f32(out_path)
    after = measure_pause_noise_floor(cleaned, sr)
    improved_p12 = float(before.get("pause_p12_dbfs", -99.0)) - float(after.get("pause_p12_dbfs", -99.0))
    improved_mid = float(before.get("pause_mid_250_4200_db", -99.0)) - float(after.get("pause_mid_250_4200_db", -99.0))
    if improved_p12 < 1.5 and improved_mid < 1.5:
        # Do-No-Harm guard: never keep a spectral-subtracted clip that fails to lower pause floor
        # (prevents crushing 4-12 kHz sibilance on clean, tight-padded speech clips).
        out_path.unlink(missing_ok=True)
        meta_out = {"before": before, "after": after, "reverted_no_gain": True}
        res = (str(p), False, meta_out)
        with _ANCHOR_CACHE_LOCK:
            _ANCHOR_MEMO[sig] = res
        return res[0], res[1], dict(res[2])
    meta_out = {"before": before, "after": after}
    res = (str(out_path), True, meta_out)
    with _ANCHOR_CACHE_LOCK:
        _ANCHOR_MEMO[sig] = res
    return res[0], res[1], dict(res[2])


def _estimate_mixed_program_static_psd(mono: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, bool]:
    """Sample up to 12 evenly spaced 20s windows across a long program to isolate broadband voice-pause static."""
    win_len = min(mono.size, int(round(20.0 * sr)))
    if mono.size <= win_len * 2:
        sample_audio = mono
    else:
        n_win = min(12, max(2, mono.size // win_len))
        starts = np.linspace(0, mono.size - win_len, n_win, dtype=np.int64)
        sample_audio = np.concatenate([mono[int(s) : int(s) + win_len] for s in starts])

    freqs, Zxx, nperseg, _hop, _olen = _cola_stft(sample_audio, sr)
    mag2 = np.abs(Zxx) ** 2
    win_norm2 = float(nperseg) ** 2 * 0.375

    hiss_band = (freqs >= 900.0) & (freqs <= 3800.0)
    hiss_db = 10.0 * np.log10((np.sum(mag2[hiss_band, :], axis=0) / max(1.0, win_norm2)) + 1e-16)
    tot_db = 10.0 * np.log10((np.sum(mag2, axis=0) / max(1.0, win_norm2)) + 1e-16)

    nz = tot_db > -78.0
    if int(np.sum(nz)) < 12:
        return freqs, np.zeros((freqs.size, 1), dtype=np.float64), False

    quiet_cut = float(np.percentile(tot_db[nz], 30))
    # Intra-beat noisy pauses sit around -51..-68 dB in 900..3800 Hz, whereas 0x0000 splice gaps sit < -72 dB.
    active_beat_pauses = nz & (hiss_db > -69.5) & (tot_db <= quiet_cut)
    if int(np.sum(active_beat_pauses)) >= 8:
        static_psd = np.percentile(mag2[:, active_beat_pauses], 72, axis=1, keepdims=True)
        has_static = True
    else:
        # Check if overall quiet frames still carry > -68 dB midband static
        fallback_pauses = nz & (tot_db <= float(np.percentile(tot_db[nz], 22)))
        med_hiss = float(np.median(hiss_db[fallback_pauses])) if np.any(fallback_pauses) else -90.0
        if med_hiss <= -69.5:
            return freqs, np.zeros((freqs.size, 1), dtype=np.float64), False
        static_psd = np.percentile(mag2[:, fallback_pauses], 68, axis=1, keepdims=True)
        has_static = True

    # Frequency-axis median filter below 1800 Hz protects narrowband harmonic BGM chords/notes during pauses!
    lo_bins = freqs < 1800.0
    if int(np.sum(lo_bins)) > 11:
        med_col = _freq_median_1d(static_psd[:, 0], width=9)
        static_psd[lo_bins, 0] = np.minimum(static_psd[lo_bins, 0], med_col[lo_bins])

    return freqs, static_psd, has_static


def _denoise_mixed_channels_with_psd(
    channels_2d: np.ndarray,
    sr: int,
    freqs_ref: np.ndarray,
    static_psd: np.ndarray,
    *,
    floor_gain_db: float,
    oversub: float,
    chunk_sec: float,
) -> np.ndarray:
    """Joint-channel STFT denoiser preserving L/R stereo phase/image and <360 Hz harmonic BGM."""
    n_samples, n_ch = channels_2d.shape
    hp_ch = np.stack([_zero_phase_highpass(channels_2d[:, c], sr, 60.0) for c in range(n_ch)], axis=1)

    f_weight = np.ones((freqs_ref.size, 1), dtype=np.float64)
    f_weight[freqs_ref < 160.0, 0] = 0.45
    f_weight[(freqs_ref >= 160.0) & (freqs_ref < 420.0), 0] = 1.15
    f_weight[(freqs_ref >= 420.0) & (freqs_ref <= 4600.0), 0] = float(oversub)
    f_weight[(freqs_ref > 4600.0) & (freqs_ref <= 8000.0), 0] = 1.0 + 0.35 * (float(oversub) - 1.0)
    f_weight[freqs_ref > 8000.0, 0] = 1.05
    noise_eff = static_psd * f_weight
    g_min = 10.0 ** (float(floor_gain_db) / 20.0)
    bgm_warm_bins = freqs_ref < 360.0
    f0_bins = (freqs_ref >= 80.0) & (freqs_ref < 235.0)
    sp_bins = (freqs_ref >= 520.0) & (freqs_ref <= 4200.0)

    # Frequency taper for speech-pause expansion: 0.0 below 360 Hz (BGM untouched), 1.0 above 600 Hz
    hi_taper = np.clip((freqs_ref - 360.0) / 240.0, 0.0, 1.0)[:, None]
    hi_taper = 0.5 * (1.0 - np.cos(math.pi * hi_taper))

    chunk_n = max(int(round(10.0 * sr)), int(round(chunk_sec * sr)))
    ov_n = min(chunk_n // 5, int(round(0.50 * sr)))
    noise_sp_sum = max(float(np.sum(static_psd[sp_bins, 0])), 1e-16)

    def _proc_chunk_2d(seg_2d: np.ndarray) -> np.ndarray:
        z_list: list[np.ndarray] = []
        nperseg = 0
        hop = 0
        olen = int(seg_2d.shape[0])
        for c in range(n_ch):
            _f, Zc, nperseg, hop, olen = _cola_stft(seg_2d[:, c], sr)
            z_list.append(Zc)
        if n_ch == 1:
            mag2_joint = np.abs(z_list[0]) ** 2
        else:
            mag2_joint = sum((np.abs(Zc) ** 2) for Zc in z_list) / float(n_ch)

        gain = _decision_directed_wiener_gain(mag2_joint, noise_eff, g_min=g_min, alpha_dd=0.91)
        gain = _smooth_gain_2d(gain)

        # High-band (>480 Hz) soft speech-presence pause gate strips residual static curtain in pauses
        snr_sp_lin = np.sum(mag2_joint[sp_bins, :], axis=0) / noise_sp_sum
        snr_sp_db = 10.0 * np.log10(snr_sp_lin + 1e-12)
        gate_lin = np.clip((snr_sp_db - 2.2) / 5.5, 0.0, 1.0)
        gate_hi = _dilate_1d_5(g_min + (1.0 - g_min) * (gate_lin ** 1.15))
        freq_gate = (1.0 - hi_taper) + hi_taper * gate_hi[None, :]
        total_gain = np.maximum(g_min * 0.65, gain * freq_gate)

        # Preserve warm BGM bass/chords (<360 Hz) during pauses
        total_gain[bgm_warm_bins, :] = np.maximum(total_gain[bgm_warm_bins, :], 0.68)
        # Protect baritone vocal F0 fundamental (80..235 Hz) whenever speech is active
        voiced_cols = gate_hi > 0.80
        if np.any(voiced_cols):
            total_gain[np.ix_(f0_bins, voiced_cols)] = np.maximum(total_gain[np.ix_(f0_bins, voiced_cols)], 0.93)

        rec_ch = [_cola_istft(Zc * total_gain, nperseg, hop, olen) for Zc in z_list]
        return np.stack(rec_ch, axis=1)

    if n_samples <= chunk_n + ov_n:
        return _proc_chunk_2d(hp_ch)

    out = np.zeros_like(hp_ch)
    ramp = (0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, ov_n, dtype=np.float64))))[:, None]
    pos = 0
    step = chunk_n - ov_n
    first = True
    while pos < n_samples:
        end = min(n_samples, pos + chunk_n)
        y_seg = _proc_chunk_2d(hp_ch[pos:end, :])
        if first:
            out[pos:end, :] = y_seg
            first = False
        else:
            xf = min(ov_n, y_seg.shape[0])
            r = ramp[:xf, :]
            out[pos : pos + xf, :] = out[pos : pos + xf, :] * (1.0 - r) + y_seg[:xf, :] * r
            if y_seg.shape[0] > xf:
                out[pos + xf : end, :] = y_seg[xf:, :]
        if end >= n_samples:
            break
        pos += step
    return out


def denoise_mixed_program_waveform(
    audio: np.ndarray,
    sr: int,
    *,
    floor_gain_db: float = -28.0,
    oversub: float = 2.10,
    chunk_sec: float = 45.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Sample-exact, joint-stereo, harmonic-BGM-preserving broadband static remover for mixed master tracks."""
    orig_dtype = audio.dtype if hasattr(audio, "dtype") else np.float32
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None and int(sr) > 0:
        arr_f32 = np.asarray(audio, dtype=np.float32)
        is_1d_rs = arr_f32.ndim == 1
        arr_2d_rs = np.ascontiguousarray(arr_f32.reshape(-1, 1) if is_1d_rs else arr_f32, dtype=np.float32)
        out_2d, rep_d = dsp.denoise_mixed_program_rs(
            arr_2d_rs,
            int(sr),
            float(floor_gain_db),
            float(oversub),
            float(min(chunk_sec, 20.0)),
        )
        out_rs = out_2d[:, 0] if is_1d_rs else out_2d
        return out_rs.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=False), dict(rep_d)
    arr = np.asarray(audio, dtype=np.float64)
    is_1d = arr.ndim == 1
    arr_2d = arr.reshape(-1, 1) if is_1d else arr
    mono_before = np.mean(arr_2d, axis=1)
    before_metrics = measure_pause_noise_floor(mono_before, sr)

    freqs, static_psd, has_static = _estimate_mixed_program_static_psd(mono_before, sr)
    if not has_static:
        unchanged = arr.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=True)
        return unchanged, {"denoised": False, "before": before_metrics, "after": before_metrics, "makeup_gain_db": 0.0}

    cleaned_2d = _denoise_mixed_channels_with_psd(
        arr_2d,
        sr,
        freqs,
        static_psd,
        floor_gain_db=floor_gain_db,
        oversub=oversub,
        chunk_sec=chunk_sec,
    )
    cleaned = cleaned_2d[:, 0] if is_1d else cleaned_2d

    # Active voiced-frame loudness conservation (prevents broadband noise subtraction from shifting LUFS)
    mono_after = np.mean(cleaned_2d, axis=1)
    w = max(64, int(round(0.025 * sr)))
    h = max(32, int(round(0.0125 * sr)))
    makeup_db = 0.0
    if mono_before.size >= w * 4:
        nf = (mono_before.size - w) // h + 1
        fb = np.lib.stride_tricks.as_strided(mono_before, shape=(nf, w), strides=(mono_before.strides[0] * h, mono_before.strides[0]))
        fa = np.lib.stride_tricks.as_strided(mono_after, shape=(nf, w), strides=(mono_after.strides[0] * h, mono_after.strides[0]))
        rms_b = np.sqrt(np.mean(fb * fb, axis=1))
        rms_a = np.sqrt(np.mean(fa * fa, axis=1))
        thr = max(1e-3, float(np.percentile(rms_b, 85)) * 0.28)
        voiced = rms_b >= thr
        if int(np.sum(voiced)) >= 8:
            eb = float(np.sqrt(np.mean(rms_b[voiced] ** 2)))
            ea = float(np.sqrt(np.mean(rms_a[voiced] ** 2)))
            if ea > 1e-6 and eb > 1e-6:
                ratio = min(1.18, max(0.92, eb / ea))
                cleaned = cleaned * ratio
                makeup_db = round(20.0 * math.log10(ratio), 3)

    peak_before = float(np.max(np.abs(arr))) if arr.size else 0.98
    ceiling = max(10.0 ** (-1.0 / 20.0), min(0.995, peak_before))
    peak_after = float(np.max(np.abs(cleaned))) if cleaned.size else 0.0
    if peak_after > ceiling and peak_after > 1e-6:
        cleaned = cleaned * (ceiling / peak_after)

    mono_final = np.mean(cleaned, axis=1) if cleaned.ndim > 1 else cleaned.reshape(-1)
    after_metrics = measure_pause_noise_floor(mono_final, sr)
    assert cleaned.shape == audio.shape, f"Sample conservation violated: {cleaned.shape} != {audio.shape}"
    out_arr = cleaned.astype(np.float64 if orig_dtype == np.float64 else np.float32)
    return out_arr, {
        "denoised": True,
        "before": before_metrics,
        "after": after_metrics,
        "makeup_gain_db": makeup_db,
        "pause_mid_reduction_db": round(
            float(before_metrics["pause_mid_250_4200_db"]) - float(after_metrics["pause_mid_250_4200_db"]),
            2,
        ),
        "pause_hiss_reduction_db": round(
            float(before_metrics["pause_hiss_900_3800_db"]) - float(after_metrics["pause_hiss_900_3800_db"]),
            2,
        ),
    }
