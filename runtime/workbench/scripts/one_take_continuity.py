#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Universal One-Take Voice Continuity & Shared-Stage Acoustic Co-Presence DSP Engine (`opl_audio_dsp_rs`)."""
from __future__ import annotations

from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has  # noqa: F401

import math
import os
import re
import threading
from pathlib import Path
from typing import Any

import numpy as np
import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
import soundfile as sf

_BRACE_NOTE_RE = re.compile(r"\{[^}]*\}")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff]")
_LATIN_OR_SCRIPT_WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F0-9]+")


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


def _read_wav_f32(path: Path | str) -> tuple[np.ndarray, int]:
    arr, sr = sf.read(str(path), dtype="float32")
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim > 1:
        a = a.mean(axis=1, dtype=np.float32)
    return np.ascontiguousarray(a.reshape(-1), dtype=np.float32), int(sr)


def _write_wav_pcm16_atomic(path: Path, data: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}.wav")
    sf.write(str(tmp_p), np.clip(np.asarray(data, dtype=np.float32), -0.995, 0.995), int(sr), subtype="PCM_16")
    os.replace(tmp_p, path)


def count_spoken_units(text: str) -> float:
    """Estimate spoken syllabic units across CJK characters and non-CJK words."""
    clean = _BRACE_NOTE_RE.sub("", str(text or ""))
    cjk_count = len(_CJK_CHAR_RE.findall(clean))
    non_cjk = _CJK_CHAR_RE.sub(" ", clean)
    word_units = sum(max(1.0, min(3.2, len(w) / 3.2)) for w in _LATIN_OR_SCRIPT_WORD_RE.findall(non_cjk))
    return max(1.0, float(cjk_count) + float(word_units))


def _snap_to_zero_crossing(audio: np.ndarray, idx: int, radius: int) -> int:
    lo, hi = max(1, idx - radius), min(audio.size - 1, idx + radius)
    if hi <= lo:
        return max(0, min(audio.size, idx))
    seg = audio[lo - 1 : hi + 1]
    zc = np.where(np.signbit(seg[:-1]) != np.signbit(seg[1:]))[0]
    if zc.size > 0:
        cand = lo + zc
        return int(cand[int(np.argmin(np.abs(cand - idx)))])
    return int(lo + int(np.argmin(np.abs(audio[lo:hi]))))


def segment_speech_and_pause_islands(
    audio: np.ndarray,
    sr: int,
    *,
    min_pause_ms: int = 120,
    rel_db_below_speech: float = 22.0,
) -> list[tuple[str, int, int]]:
    """Segment mono waveform into `[('speech'|'pause', start_sample, end_sample)]` islands."""
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    n = arr.size
    if n == 0 or sr <= 0:
        return []
    win, hop = max(64, int(round(0.020 * sr))), max(32, int(round(0.010 * sr)))
    if n < win * 3:
        return [("speech", 0, n)]
    nf = (n - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(arr, shape=(nf, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size >= 3:
        padded = np.pad(rms, (1, 1), mode="edge")
        rms = np.median(np.stack([padded[:-2], padded[1:-1], padded[2:]], axis=1), axis=1)
    p85 = float(np.percentile(rms, 85))
    if p85 <= 1e-5:
        return [("speech", 0, n)]
    is_speech = rms >= max(10.0 ** (-44.0 / 20.0), p85 * (10.0 ** (-abs(rel_db_below_speech) / 20.0)))
    min_pause_frames = max(2, int(round((min_pause_ms / 1000.0) / (hop / float(sr)))))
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
    for k in range(1, is_speech.size - 1):
        if is_speech[k] and not is_speech[k - 1] and not is_speech[k + 1]:
            is_speech[k] = False
    snap_r = max(8, int(round(0.010 * sr)))
    islands: list[tuple[str, int, int]] = []
    cur_kind, cur_start = ("speech" if bool(is_speech[0]) else "pause"), 0
    for f_idx in range(1, is_speech.size):
        nxt_kind = "speech" if bool(is_speech[f_idx]) else "pause"
        if nxt_kind != cur_kind:
            snapped = _snap_to_zero_crossing(arr, min(n, f_idx * hop + win // 2), snap_r)
            if snapped > cur_start + int(0.025 * sr):
                islands.append((cur_kind, cur_start, snapped))
                cur_start, cur_kind = snapped, nxt_kind
    if cur_start < n:
        islands.append((cur_kind, cur_start, n))
    return islands or [("speech", 0, n)]


def _crossfade_concat(chunks: list[np.ndarray], xfade_samples: int) -> np.ndarray:
    if not chunks:
        return np.zeros(0, dtype=np.float64)
    out = chunks[0].astype(np.float64, copy=True)
    for nxt in chunks[1:]:
        nxt_arr = nxt.astype(np.float64, copy=False)
        if nxt_arr.size == 0:
            continue
        xf = min(xfade_samples, out.size // 3, nxt_arr.size // 3)
        if xf <= 2:
            out = np.concatenate([out, nxt_arr])
        else:
            phase = np.linspace(0.0, math.pi, xf, dtype=np.float64)
            blended = out[-xf:] * (0.5 * (1.0 + np.cos(phase))) + nxt_arr[:xf] * (0.5 * (1.0 - np.cos(phase)))
            out = np.concatenate([out[:-xf], blended, nxt_arr[xf:]])
    return out


def measure_beat_articulation(audio: np.ndarray, sr: int, text: str) -> dict[str, Any]:
    """Measure spoken units, voiced speech duration, pause duration, and `voiced_cps`."""
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    total_s = arr.size / float(max(1, sr))
    units = count_spoken_units(text)
    islands = segment_speech_and_pause_islands(arr, sr)
    voiced_s = max(0.08, sum(en - st for kind, st, en in islands if kind == "speech") / float(max(1, sr)))
    return {
        "spoken_units": round(units, 2),
        "total_duration_s": round(total_s, 3),
        "voiced_duration_s": round(voiced_s, 3),
        "pause_duration_s": round(max(0.0, total_s - voiced_s), 3),
        "total_cps": round(units / max(0.08, total_s), 3),
        "voiced_cps": round(units / voiced_s, 3),
        "speech_island_count": sum(1 for kind, _, _ in islands if kind == "speech"),
    }


def coalesce_vocative_honorific_pause(
    audio: np.ndarray,
    sr: int,
    text: str,
    *,
    max_allowed_gap_ms: float = 26.0,
    target_gap_ms: float = 12.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Compact any stochastic intra-name gap (>26ms) in vocative openings matching configured brand patterns."""
    spec = _resolve_vocative_spec(text)
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    if arr.size < int(0.45 * sr) or sr <= 0 or spec is None:
        return arr, {"coalesced": False}
    rel_lo, rel_hi, dur_a_hi, prefix_cjk = spec
    extra_s = max(0, prefix_cjk - 1) * 0.22 if prefix_cjk > 1 else 0.0
    sub = arr[: min(arr.size, int(round((1.38 + extra_s + (0.20 if prefix_cjk >= 2 else 0.0)) * sr)))]
    islands = segment_speech_and_pause_islands(sub, sr, min_pause_ms=26, rel_db_below_speech=21.0)
    speech_idxs = [i for i, (k, _st, _en) in enumerate(islands) if k == "speech"]
    if len(speech_idxs) < 2:
        return arr, {"coalesced": False}
    onset = islands[speech_idxs[0]][1]
    for pos_i in range(len(speech_idxs) - 1):
        idx_a, idx_b = speech_idxs[pos_i], speech_idxs[pos_i + 1]
        if idx_b != idx_a + 2 or islands[idx_a + 1][0] != "pause":
            continue
        st_a, en_a = islands[idx_a][1], islands[idx_a][2]
        st_p, en_p = islands[idx_a + 1][1], islands[idx_a + 1][2]
        st_b, en_b = islands[idx_b][1], islands[idx_b][2]
        rel_gap_start_s = (st_p - onset) / float(sr)
        dur_a_s, dur_b_s = (en_a - st_a) / float(sr), (en_b - st_b) / float(sr)
        gap_ms = ((en_p - st_p) / float(sr)) * 1000.0
        if rel_lo <= rel_gap_start_s <= rel_hi and 0.16 <= dur_a_s <= dur_a_hi and dur_b_s >= 0.10 and max_allowed_gap_ms < gap_ms <= 250.0:
            keep = max(4, int(round((target_gap_ms / 1000.0) * sr)))
            half = keep // 2
            merged = _crossfade_concat([arr[: st_p + half], arr[en_p - (keep - half) :]], max(8, int(round(0.008 * sr))))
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
    """Universal pre-splice one-take continuity processor via Rust DSP."""
    work_dir.mkdir(parents=True, exist_ok=True)
    if not beat_specs:
        return {"wav_paths": [], "telemetry": {"dual_speaker_harmonize": dual_speaker_harmonize, "denoised_beat_count": 0, "speakers": {}, "beats": []}}
    pcms: list[np.ndarray] = []
    srs: list[int] = []
    beat_ids: list[str] = []
    speakers: list[str] = []
    units_list: list[float] = []
    skip_flags: list[bool] = []
    voc_specs: list[tuple[float, float, float, int] | None] = []
    for idx, b in enumerate(beat_specs):
        w, sr = _read_wav_f32(Path(b["wav_path"]))
        pcms.append(w)
        srs.append(sr)
        beat_ids.append(str(b.get("id") or idx))
        speakers.append(str(b.get("speaker") or "default"))
        txt = str(b.get("text") or "")
        units_list.append(float(count_spoken_units(txt)))
        skip_flags.append(bool(b.get("skip_pace")))
        voc_specs.append(_resolve_vocative_spec(txt))
    min_r = float(pace_clamp[0]) if pace_clamp else (0.85 if dual_speaker_harmonize else 0.89)
    max_r = float(pace_clamp[1]) if pace_clamp else (1.16 if dual_speaker_harmonize else 1.11)
    ov_map = {str(k): float(v) for k, v in (target_voiced_cps_by_speaker or {}).items() if v and float(v) > 0.0}
    out_wavs, telemetry = _dsp.equalize_episode_takes_rs(
        pcms, srs, beat_ids, speakers, units_list, skip_flags, voc_specs, ov_map,
        bool(dual_speaker_harmonize), min_r, max_r, float(deadband), -16.0,
    )
    final_paths: list[Path] = []
    for idx, (arr, sr_i) in enumerate(zip(out_wavs, srs)):
        out_p = work_dir / f"otc_{idx:03d}_final.wav"
        _write_wav_pcm16_atomic(out_p, arr, sr_i)
        final_paths.append(out_p)
    return {"wav_paths": final_paths, "telemetry": dict(telemetry)}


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
    spec = np.fft.rfft(rng.standard_normal(n_samples))
    freqs = np.fft.rfftfreq(n_samples, d=1.0 / float(sr))
    scale = np.zeros_like(freqs)
    scale[1:] = 1.0 / (freqs[1:] ** alpha)
    bed = np.fft.irfft(spec * scale, n=n_samples)
    rms = float(np.sqrt(np.mean(bed * bed))) + 1e-12
    return bed * ((10.0 ** (target_dbfs / 20.0)) / rms)


def apply_shared_stage_acoustics(
    voice_wav: Path,
    output_wav: Path,
    *,
    rt60: float = 0.19,
    wet_db: float = -25.0,
    room_tone_dbfs: float = -82.0,
    seed: int = 42,
) -> dict[str, Any]:
    """Apply shared wooden-stage early reflections and continuous room-tone bed via Rust DSP."""
    audio, sr = _read_wav_f32(voice_wav)
    mixed_rs, meta_rs = _dsp.apply_shared_stage_acoustics_rs(
        audio, int(sr), float(rt60), float(wet_db), float(room_tone_dbfs), int(seed) & 0xFFFFFFFFFFFFFFFF,
    )
    _write_wav_pcm16_atomic(output_wav, mixed_rs, sr)
    return dict(meta_rs)
