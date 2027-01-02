#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Upstream Voice Anchor & Program Audio Broadband Noise-Floor Guard (`opl_audio_dsp_rs`)."""
from __future__ import annotations

from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has  # noqa: F401

import hashlib
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

import numpy as np
import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
import soundfile as sf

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
    arr, sr = sf.read(str(path), dtype="float32")
    return np.asarray(arr, dtype=np.float32), int(sr)


def _write_wav_pcm16_atomic(path: Path, data: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".wav", dir=str(path.parent))
    os.close(fd)
    tmp_p = Path(tmp_str)
    try:
        arr = np.clip(np.asarray(data, dtype=np.float32), -0.995, 0.995)
        sf.write(str(tmp_p), arr, int(sr), format="WAV", subtype="PCM_16")
        with open(tmp_p, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_p, path)
    finally:
        tmp_p.unlink(missing_ok=True)


def measure_pause_noise_floor(audio: np.ndarray, sr: int) -> dict[str, Any]:
    """Measure intra-pause noise floor (dBFS) and STFT mid/hiss pause band PSDs via Rust DSP."""
    if int(sr) <= 0:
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
    a_in = np.asarray(audio, dtype=np.float32)
    if a_in.ndim > 1:
        a_in = np.mean(a_in, axis=-1, dtype=np.float32)
    return dict(_dsp.measure_pause_noise_floor_rs(np.ascontiguousarray(a_in.reshape(-1), dtype=np.float32), int(sr)))


def denoise_voice_waveform(
    audio: np.ndarray,
    sr: int,
    *,
    floor_gain_db: float = -34.0,
    oversub: float = 1.85,
    hpf_hz: float = 52.0,
) -> np.ndarray:
    """F0-preserving decision-directed STFT Wiener + soft pause denoiser via Rust DSP."""
    orig_dtype = audio.dtype if hasattr(audio, "dtype") else np.float32
    out_dtype = np.float64 if orig_dtype == np.float64 else np.float32
    if int(sr) <= 0:
        return np.asarray(audio, dtype=out_dtype)
    if audio.ndim > 1:
        chans = [
            _dsp.denoise_voice_waveform_rs(
                np.ascontiguousarray(audio[:, c], dtype=np.float32).reshape(-1),
                int(sr),
                float(floor_gain_db),
                float(oversub),
                float(hpf_hz),
            )
            for c in range(audio.shape[1])
        ]
        return np.stack(chans, axis=1).astype(out_dtype, copy=False)
    x_f32 = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    out_1d = _dsp.denoise_voice_waveform_rs(x_f32, int(sr), float(floor_gain_db), float(oversub), float(hpf_hz))
    return out_1d.astype(out_dtype, copy=False)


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
    """Inspect a speaker/prosody anchor WAV and return `(effective_wav_path, was_sanitized, metrics)`."""
    if not wav_path:
        return None, False, {}
    p = Path(wav_path)
    if not p.is_file():
        return str(wav_path), False, {}

    st = p.stat()
    if int(st.st_size) < 128 and preloaded is None:
        return str(wav_path), False, {}
    sig = (os.path.abspath(str(p)), int(st.st_mtime_ns), int(st.st_size))
    with _ANCHOR_CACHE_LOCK:
        hit = _ANCHOR_MEMO.get(sig)
        if hit is not None and Path(hit[0]).is_file():
            return hit[0], hit[1], dict(hit[2])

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
        _v4_cfg_get("tts_sanitized_anchor_dir", None)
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
        out_path.unlink(missing_ok=True)
        res = (str(p), False, {"before": before, "after": after, "reverted_no_gain": True})
    else:
        res = (str(out_path), True, {"before": before, "after": after})
    with _ANCHOR_CACHE_LOCK:
        _ANCHOR_MEMO[sig] = res
    return res[0], res[1], dict(res[2])


def denoise_mixed_program_waveform(
    audio: np.ndarray,
    sr: int,
    *,
    floor_gain_db: float = -28.0,
    oversub: float = 2.10,
    chunk_sec: float = 45.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Sample-exact, joint-stereo, harmonic-BGM-preserving broadband static remover via Rust DSP."""
    orig_dtype = audio.dtype if hasattr(audio, "dtype") else np.float32
    arr_f32 = np.asarray(audio, dtype=np.float32)
    is_1d = arr_f32.ndim == 1
    arr_2d = np.ascontiguousarray(arr_f32.reshape(-1, 1) if is_1d else arr_f32, dtype=np.float32)
    out_2d, rep_d = _dsp.denoise_mixed_program_rs(
        arr_2d,
        int(sr),
        float(floor_gain_db),
        float(oversub),
        float(min(chunk_sec, 20.0)),
    )
    out_rs = out_2d[:, 0] if is_1d else out_2d
    return out_rs.astype(np.float64 if orig_dtype == np.float64 else np.float32, copy=False), dict(rep_d)
