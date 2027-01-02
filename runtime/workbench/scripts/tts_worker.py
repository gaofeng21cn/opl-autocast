#!/usr/bin/env python3
"""Breeze TTS 2 (`voice_engine = 3.0.0`) production worker with 4D/6D acoustic continuity gating.

Replaces legacy `voxcpm_worker.py`. Supports:
- One-shot CLI mode (`--job job.json`)
- Persistent daemon-worker mode (`--daemon-worker`, newline-delimited JSON over stdin/stdout)

Key production design (Phase 2 dual-GPU verified):
- Groups episode beats by `(speaker, lang, synthesis_mode, anchor_signature, preset, guidance_scale, instruction)`.
- Uses fill-to-batch scheduling (packs mixed-length beats together up to `max_batch_size` to avoid artificial split overhead).
- Runs Wave-0 Best-of-N (`N=2` default) candidates in the SAME batch (verified distinct waveforms, ~4.6-6.2x RT).
- Evaluates every candidate with vectorized 4D/6D F0 + intra-segment stability + timbre + pace scoring.
- Runs targeted Rescue micro-batch (`N=3`, orthogonal seed) ONLY for beats that fail acoustic limits.
- Saves 48 kHz PCM_16 WAVs (polyphase-upsampled from Breeze 24 kHz output) with consonant-preserving breath trim.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import breeze_homophone_compiler as _bhc  # noqa: E402
import polyglot_seedvc as _polyglot_seedvc  # noqa: E402
import tts_backends as _tts_backends  # noqa: E402

_CJK_UNIT_RE = re.compile(r"[\u3400-\u9fff]")
_WORD_UNIT_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F0-9]+")


def estimate_spoken_units(text: str | None) -> float:
    cleaned = str(text or "").strip()
    cjk_n = len(_CJK_UNIT_RE.findall(cleaned))
    rest = _CJK_UNIT_RE.sub(" ", cleaned)
    words = _WORD_UNIT_RE.findall(rest)
    word_units = sum(max(1.0, min(3.2, len(w) / 3.2)) for w in words)
    return float(cjk_n) + float(word_units)


def _median_filter_5_vec(raw: np.ndarray) -> np.ndarray:
    med5 = np.empty_like(raw)
    n_raw = raw.size
    if n_raw >= 5:
        wins5 = np.lib.stride_tricks.as_strided(
            raw, shape=(n_raw - 4, 5), strides=(raw.strides[0], raw.strides[0])
        )
        med5[2 : n_raw - 2] = np.median(wins5, axis=1)
        for j in (0, 1, n_raw - 2, n_raw - 1):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])
    else:
        for j in range(n_raw):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])
    return med5


def measure_waveform_f0(audio: np.ndarray, sample_rate: int) -> dict[str, float | int | None]:
    """Measure sustained F0 contour via vectorized FFT autocorrelation + 5-frame median filter."""
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None:
        a_in = np.asarray(audio, dtype=np.float32)
        if a_in.ndim > 1:
            a_in = np.mean(a_in, axis=-1, dtype=np.float32)
        a_1d = np.ascontiguousarray(a_in.reshape(-1), dtype=np.float32)
        if a_1d.size == 0 or int(sample_rate) <= 0:
            return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}
        rs_out = dsp.measure_waveform_f0_rs(a_1d, int(sample_rate), 85.0, 520.0, False)
        return {
            "voiced_frames": int(rs_out["voiced_frames"]),
            "f0_med": rs_out["f0_med"],
            "f0_p10": rs_out["f0_p10"],
            "f0_p90": rs_out["f0_p90"],
            "f0_p98": rs_out["f0_p98"],
            "f0_max": rs_out["f0_max"],
            "pct_gt300": rs_out["pct_gt300"],
        }
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    stride = max(1, int(sample_rate // 16000))
    x = arr[::stride]
    sr = float(sample_rate) / float(stride)
    win = max(64, int(round(0.040 * sr)))
    hop = max(16, int(round(0.010 * sr)))
    if len(x) < win * 2:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    min_lag = max(8, int(sr / 520.0))
    max_lag = min(win - 2, int(sr / 85.0))
    if max_lag <= min_lag + 2:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    x_c = np.ascontiguousarray(x, dtype=np.float64)
    n_frames = (x_c.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        x_c, shape=(n_frames, win), strides=(x_c.strides[0] * hop, x_c.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-5:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    thr = max(0.012, float(np.percentile(rms, 85)) * 0.22)
    active_frames = frames[rms >= thr]
    if active_frames.shape[0] < 5:
        return {"voiced_frames": int(active_frames.shape[0]), "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    centered = active_frames - np.mean(active_frames, axis=1, keepdims=True)
    n_fft = 1 << (2 * win - 1).bit_length()
    spec = np.fft.rfft(centered, n=n_fft, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :win]
    ac0 = ac[:, 0]
    valid_energy = ac0 > 1e-9
    if not np.any(valid_energy):
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    sub = ac[valid_energy, min_lag : max_lag + 1] / ac0[valid_energy][:, None]
    peak_idx = np.argmax(sub, axis=1)
    peak_val = sub[np.arange(sub.shape[0]), peak_idx]
    voiced_sel = peak_val >= 0.45
    if not np.any(voiced_sel):
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    sub_ok = sub[voiced_sel]
    k_ok = peak_idx[voiced_sel]
    lag = (min_lag + k_ok).astype(np.float64)
    im = (k_ok > 0) & (k_ok < (sub_ok.shape[1] - 1))
    if np.any(im):
        ri = np.nonzero(im)[0]
        kk = k_ok[im]
        ym1, y0, yp1 = sub_ok[ri, kk - 1], sub_ok[ri, kk], sub_ok[ri, kk + 1]
        denom = ym1 - 2.0 * y0 + yp1
        safe = np.abs(denom) > 1e-9
        delta = np.zeros_like(denom)
        delta[safe] = 0.5 * (ym1[safe] - yp1[safe]) / denom[safe]
        lag[im] = lag[im] + delta

    f0_arr = sr / np.maximum(1.0, lag)
    raw = f0_arr[(f0_arr >= 85.0) & (f0_arr <= 520.0)]
    if raw.size < 5:
        return {"voiced_frames": int(raw.size), "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    med5 = _median_filter_5_vec(raw)
    return {
        "voiced_frames": int(raw.size),
        "f0_med": round(float(np.median(med5)), 1),
        "f0_p10": round(float(np.percentile(med5, 10)), 1),
        "f0_p90": round(float(np.percentile(med5, 90)), 1),
        "f0_p98": round(float(np.percentile(med5, 98)), 1),
        "f0_max": round(float(np.max(med5)), 1),
        "pct_gt300": round(float(np.mean(med5 >= 300.0) * 100.0), 2),
    }


def _timbre_vec_from_psd(psd: np.ndarray, freqs: np.ndarray, sample_rate: int) -> list[float] | None:
    f_hi = min(7200.0, float(sample_rate) * 0.46)
    edges = np.geomspace(110.0, max(1200.0, f_hi), 17)
    band_logs = [
        math.log10(max(1e-14, float(np.mean(psd[(freqs >= edges[i]) & (freqs < edges[i + 1])]))))
        if np.any((freqs >= edges[i]) & (freqs < edges[i + 1]))
        else -14.0
        for i in range(16)
    ]
    vec = np.asarray(band_logs, dtype=np.float64)
    vec -= float(np.mean(vec))
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-8:
        return None
    return [round(float(v / norm), 5) for v in vec]


def _timbre_distance(vec_a: list[float] | None, vec_b: list[float] | None) -> float | None:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    return float(math.sqrt(sum((a - b) * (a - b) for a, b in zip(vec_a, vec_b))))


def measure_waveform_acoustics(
    audio: np.ndarray,
    sample_rate: int,
    *,
    spoken_units: float | None = None,
) -> dict[str, Any]:
    """Measure F0 contour, spectral tilt, 16-band timbre, voiced_cps, and intra-segment F0 span."""
    dsp = _rust_dsp_mod()
    if dsp is not None and np is not None:
        a_in = np.asarray(audio, dtype=np.float32)
        if a_in.ndim > 1:
            a_in = np.mean(a_in, axis=-1, dtype=np.float32)
        a_1d = np.ascontiguousarray(a_in.reshape(-1), dtype=np.float32)
        if int(sample_rate) > 0:
            su = float(spoken_units) if spoken_units is not None else None
            ac = dict(dsp.measure_waveform_acoustics_rs(a_1d, int(sample_rate), su, 85.0, 520.0, 16))
            ac.pop("voiced_ratio", None)
            return ac
    base: dict[str, Any] = dict(measure_waveform_f0(audio, sample_rate))
    base.update({
        "spectral_tilt_db": None,
        "timbre_vec": None,
        "active_rms_db": None,
        "voiced_duration_s": None,
        "voiced_cps": None,
        "head_f0_med": base.get("f0_med"),
        "tail_f0_med": base.get("f0_med"),
        "intra_f0_min": base.get("f0_med"),
        "intra_f0_max": base.get("f0_med"),
        "intra_f0_span_st": 0.0,
        "intra_timbre_max_dist": 0.0,
        "peak_abs": 0.0,
        "p80_pause_db": -96.0,
    })
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size < max(512, int(sample_rate * 0.16)) or sample_rate <= 0:
        return base
    base["peak_abs"] = round(float(np.max(np.abs(arr))), 4)

    win = max(256, int(round(0.025 * sample_rate)))
    hop = max(128, int(round(0.010 * sample_rate)))
    if arr.size < win * 2:
        return base
    n_frames = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return base
    thr = max(0.010, float(np.percentile(rms, 85)) * 0.24)
    active = rms >= thr
    act_cnt = int(np.sum(active))
    if act_cnt < 4:
        return base

    voiced_dur = act_cnt * (hop / float(sample_rate))
    base["voiced_duration_s"] = round(voiced_dur, 3)
    if spoken_units is not None and spoken_units >= 2.0 and voiced_dur >= 0.20:
        base["voiced_cps"] = round(float(spoken_units) / voiced_dur, 3)
    base["active_rms_db"] = round(20.0 * math.log10(max(1e-6, float(np.mean(rms[active])))), 2)
    inactive = rms[~active]
    if inactive.size >= 4:
        base["p80_pause_db"] = round(20.0 * math.log10(max(1e-6, float(np.percentile(inactive, 80)))), 2)

    voiced = frames[active]
    psd = np.mean(np.abs(np.fft.rfft(voiced * np.hanning(win), axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(sample_rate))
    lo_m = (freqs >= 120.0) & (freqs <= 1000.0)
    hi_m = (freqs >= 2000.0) & (freqs <= 6000.0)
    if np.any(lo_m) and np.any(hi_m):
        e_lo, e_hi = float(np.mean(psd[lo_m])), float(np.mean(psd[hi_m]))
        if e_lo > 1e-12 and e_hi > e_lo * 1e-7:
            base["spectral_tilt_db"] = round(10.0 * math.log10(e_hi / e_lo), 2)
            base["timbre_vec"] = _timbre_vec_from_psd(psd, freqs, sample_rate)

    # Lightweight sliding-window intra-segment span check
    sub_win = int(round(2.2 * sample_rate))
    sub_hop = int(round(1.1 * sample_rate))
    if arr.size >= int(round(3.1 * sample_rate)):
        win_f0s: list[float] = []
        pos = 0
        while pos + int(round(1.5 * sample_rate)) <= arr.size:
            end_p = min(arr.size, pos + sub_win)
            wf = measure_waveform_f0(arr[pos:end_p], sample_rate)
            if wf.get("f0_med") is not None and int(wf.get("voiced_frames") or 0) >= 16:
                win_f0s.append(float(wf["f0_med"]))
            if pos + sub_win >= arr.size:
                break
            pos += sub_hop
        if win_f0s:
            base["head_f0_med"] = round(win_f0s[0], 1)
            base["tail_f0_med"] = round(win_f0s[-1], 1)
            base["intra_f0_min"] = round(min(win_f0s), 1)
            base["intra_f0_max"] = round(max(win_f0s), 1)
            if len(win_f0s) >= 2 and min(win_f0s) > 0:
                base["intra_f0_span_st"] = round(12.0 * math.log2(max(win_f0s) / min(win_f0s)), 3)
    return base


def resolve_f0_guard_limits(
    ref_f0_med: float | None,
    runtime_profile: dict[str, Any],
    *,
    synthesis_mode: str | None = None,
) -> dict[str, float | int]:
    anchor = float(ref_f0_med) if (ref_f0_med and ref_f0_med > 0) else 185.0
    eff_mode = str(synthesis_mode or runtime_profile.get("synthesis_mode") or "single_turn").strip().lower()
    is_xling = eff_mode == "cross_lingual_edit"
    out: dict[str, float | int] = {
        "max_median_hz": float(runtime_profile.get("f0_max_median_hz", min(285.0, max(136.0, round(anchor * 1.23, 1))))),
        "min_median_hz": float(runtime_profile.get("f0_min_median_hz", max(82.0, round(anchor * 0.80, 1)))),
        "max_p98_hz": float(
            runtime_profile.get(
                "f0_max_p98_hz",
                min(390.0, max(200.0, round(anchor * 1.85, 1))) if is_xling else min(365.0, max(178.0, round(anchor * 1.56, 1))),
            )
        ),
        "max_jump_semitones": float(runtime_profile.get("f0_max_beat_jump_semitones", 2.2)),
        "max_adj_jump_semitones": float(runtime_profile.get("f0_max_adj_jump_semitones", 1.9)),
        "max_intra_span_semitones": float(runtime_profile.get("f0_max_intra_span_semitones", 5.5 if is_xling else 4.5)),
        "max_tilt_jump_db": float(runtime_profile.get("max_tilt_jump_db", 3.8)),
        "max_timbre_dist": float(runtime_profile.get("max_timbre_dist", 0.32)),
        "max_cps_drift_ratio": float(runtime_profile.get("max_cps_drift_ratio", 0.14)),
        "target_voiced_cps": float(runtime_profile.get("target_voiced_cps") or 0.0),
        "pace_guard": 0 if is_xling else int(bool(runtime_profile.get("pace_guard", True))),
        "cross_lingual": 1 if is_xling else 0,
        "max_retries": max(0, int(runtime_profile.get("f0_max_retries", 3))),
    }
    if is_xling:
        out["max_anc_tilt_jump_db"] = float(runtime_profile.get("max_anc_tilt_jump_db", 7.5))
        out["max_anc_timbre_dist"] = float(runtime_profile.get("max_anc_timbre_dist", 0.40))
    return out


def score_f0_guard_batch(
    candidates: list[dict[str, Any]],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
    target_cps: float | None = None,
) -> list[tuple[float, list[str]]]:
    if not candidates:
        return []
    dsp = _rust_dsp_mod()
    if dsp is not None:
        am = float(anchor_med) if (anchor_med is not None and anchor_med > 0) else None
        tc = float(target_cps) if (target_cps is not None and target_cps > 0) else None
        return list(dsp.score_f0_guard_batch_rs(candidates, anchor_stats, limits, prev_stats, am, tc))
    return [
        _score_f0_guard_py(
            c,
            anchor_med,
            limits,
            prev_stats=prev_stats,
            anchor_stats=anchor_stats,
            target_cps=target_cps,
        )
        for c in candidates
    ]


def score_f0_guard(
    stats: dict[str, Any],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
    target_cps: float | None = None,
) -> tuple[float, list[str]]:
    dsp = _rust_dsp_mod()
    if dsp is not None:
        am = float(anchor_med) if (anchor_med is not None and anchor_med > 0) else None
        tc = float(target_cps) if (target_cps is not None and target_cps > 0) else None
        return dsp.score_f0_guard_batch_rs([stats], anchor_stats, limits, prev_stats, am, tc)[0]
    return _score_f0_guard_py(
        stats,
        anchor_med,
        limits,
        prev_stats=prev_stats,
        anchor_stats=anchor_stats,
        target_cps=target_cps,
    )


def _score_f0_guard_py(
    stats: dict[str, Any],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
    target_cps: float | None = None,
) -> tuple[float, list[str]]:
    f0_med = stats.get("f0_med")
    f0_p98 = stats.get("f0_p98")
    if f0_med is None or f0_p98 is None:
        return 0.0, []
    med, p98 = float(f0_med), float(f0_p98)
    penalty = 0.0
    reasons: list[str] = []

    if med > float(limits["max_median_hz"]):
        penalty += (med - float(limits["max_median_hz"])) * 2.2
        reasons.append(f"f0_med={med:.1f}>{float(limits['max_median_hz']):.1f}Hz")
    if med < float(limits["min_median_hz"]):
        penalty += (float(limits["min_median_hz"]) - med) * 2.2
        reasons.append(f"f0_med={med:.1f}<{float(limits['min_median_hz']):.1f}Hz")
    if p98 > float(limits["max_p98_hz"]):
        penalty += (p98 - float(limits["max_p98_hz"])) * 1.6
        reasons.append(f"f0_p98={p98:.1f}>{float(limits['max_p98_hz']):.1f}Hz")

    intra = float(stats.get("intra_f0_span_st") or 0.0)
    if intra > float(limits["max_intra_span_semitones"]):
        penalty += (intra - float(limits["max_intra_span_semitones"])) * 24.0
        reasons.append(f"intra_span={intra:.2f}st>{float(limits['max_intra_span_semitones']):.2f}st")

    if anchor_med and anchor_med > 0 and med > 0:
        jump = abs(12.0 * math.log2(med / float(anchor_med)))
        if jump > float(limits["max_jump_semitones"]):
            penalty += (jump - float(limits["max_jump_semitones"])) * 18.0
            reasons.append(f"beat_jump={jump:.2f}st>{float(limits['max_jump_semitones']):.2f}st")

    if prev_stats and prev_stats.get("f0_med") and med > 0:
        adj = abs(12.0 * math.log2(med / float(prev_stats["f0_med"])))
        if adj > float(limits["max_adj_jump_semitones"]):
            penalty += (adj - float(limits["max_adj_jump_semitones"])) * 21.0
            reasons.append(f"adj_jump={adj:.2f}st>{float(limits['max_adj_jump_semitones']):.2f}st")
    if prev_stats and prev_stats.get("tail_f0_med") and stats.get("head_f0_med"):
        p_tail = float(prev_stats["tail_f0_med"])
        c_head = float(stats["head_f0_med"])
        if p_tail > 0 and c_head > 0:
            seam_st = abs(12.0 * math.log2(c_head / p_tail))
            seam_lim = float(limits["max_adj_jump_semitones"])
            if seam_st > seam_lim:
                penalty += (seam_st - seam_lim) * 20.0
                reasons.append(f"seam_jump={seam_st:.2f}st>{seam_lim:.2f}st")

    cur_tilt = stats.get("spectral_tilt_db")
    cur_tvec = stats.get("timbre_vec")
    for label, ref_s in (("adj", prev_stats), ("anc", anchor_stats)):
        if not ref_s:
            continue
        is_xling_anc = label == "anc" and bool(limits.get("cross_lingual"))
        eff_tilt_lim = (
            float(limits.get("max_anc_tilt_jump_db", limits["max_tilt_jump_db"]))
            if is_xling_anc
            else float(limits["max_tilt_jump_db"])
        )
        eff_timbre_lim = (
            float(limits.get("max_anc_timbre_dist", limits["max_timbre_dist"]))
            if is_xling_anc
            else float(limits["max_timbre_dist"])
        )
        if cur_tilt is not None and ref_s.get("spectral_tilt_db") is not None:
            dt = abs(float(cur_tilt) - float(ref_s["spectral_tilt_db"]))
            if dt > eff_tilt_lim:
                penalty += (dt - eff_tilt_lim) * 7.5
                reasons.append(f"{label}_tilt={dt:.2f}dB>{eff_tilt_lim:.2f}dB")
        tdist = _timbre_distance(cur_tvec, ref_s.get("timbre_vec"))
        if tdist is not None and tdist > eff_timbre_lim:
            penalty += (tdist - eff_timbre_lim) * 85.0
            reasons.append(f"{label}_timbre={tdist:.3f}>{eff_timbre_lim:.3f}")

    cur_cps = stats.get("voiced_cps")
    eff_cps = float(target_cps) if (target_cps and target_cps > 0.5) else float(limits.get("target_voiced_cps") or 0.0)
    if bool(limits.get("pace_guard", 1)) and cur_cps is not None and cur_cps > 0.5 and eff_cps > 0.5:
        drift = abs(float(cur_cps) - eff_cps) / eff_cps
        if drift > float(limits["max_cps_drift_ratio"]):
            penalty += (drift - float(limits["max_cps_drift_ratio"])) * 85.0
            reasons.append(f"pace_drift={drift*100:.1f}%")

    if not reasons and stats.get("peak_abs") is not None and float(stats["peak_abs"]) >= 0.999:
        penalty += 35.0
        reasons.append(f"clipping_peak={float(stats['peak_abs']):.4f}")
    if stats.get("active_rms_db") is not None and float(stats["active_rms_db"]) < -38.0:
        penalty += 40.0
        reasons.append(f"near_silent_rms={float(stats['active_rms_db']):.1f}dB")
    if stats.get("p80_pause_db") is not None and float(stats["p80_pause_db"]) > -40.0:
        penalty += (float(stats["p80_pause_db"]) + 40.0) * 6.0
        reasons.append(f"pause_hiss_p80={float(stats['p80_pause_db']):.1f}dB>-40.0dB")

    return round(penalty, 3), reasons


def needs_rescue_from_guard(
    stats: dict[str, Any],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
    target_cps: float | None = None,
    strict_repair: bool = False,
) -> tuple[bool, list[str]]:
    """Decouple fine-grained candidate ranking (`score_f0_guard`) from hard Rescue triggers.

    Hard Rescue triggers align safely inside `render_narration.py`'s `audit_episode_voice_consistency_v30`
    episode caps so expressive clean beats are not re-synthesized 3-5x while real audio/pitch/timbre
    faults still trigger targeted Rescue (and `strict_repair` / `OPL_BREEZE_STRICT_RESCUE=1` stays strict).
    """
    if strict_repair or _v4_cfg_get('breeze_strict_rescue', "").strip() == "1":
        pen, reasons = score_f0_guard(
            stats,
            anchor_med,
            limits,
            prev_stats=prev_stats,
            anchor_stats=anchor_stats,
            target_cps=target_cps,
        )
        if bool(limits.get("cross_lingual")):
            _xling_soft_prefixes = ("seam_jump=", "anc_tilt=", "anc_timbre=", "f0_p98=")
            filtered = [r for r in reasons if not str(r).startswith(_xling_soft_prefixes)]
            return (bool(filtered), filtered)
        return (pen > 0.0, reasons)
    if int(limits.get("max_retries", 0)) <= 0:
        return False, []

    hard_reasons: list[str] = []
    # 1. Hard audio faults (always active)
    if stats.get("peak_abs") is not None and float(stats["peak_abs"]) >= 0.999:
        hard_reasons.append(f"clipping_peak={float(stats['peak_abs']):.4f}")
    if stats.get("active_rms_db") is not None and float(stats["active_rms_db"]) < -38.0:
        hard_reasons.append(f"near_silent_rms={float(stats['active_rms_db']):.1f}dB")
    if stats.get("p80_pause_db") is not None and float(stats["p80_pause_db"]) > -40.0:
        hard_reasons.append(f"pause_hiss_p80={float(stats['p80_pause_db']):.1f}dB>-40.0dB")

    # 2. F0 & consistency guards (only when voiced F0 is measured)
    f0_med = stats.get("f0_med")
    f0_p98 = stats.get("f0_p98")
    if f0_med is not None:
        med = float(f0_med)
        if med > float(limits["max_median_hz"]):
            hard_reasons.append(f"f0_med={med:.1f}>{float(limits['max_median_hz']):.1f}Hz")
        if med < float(limits["min_median_hz"]):
            hard_reasons.append(f"f0_med={med:.1f}<{float(limits['min_median_hz']):.1f}Hz")

        anchor_intra = float((anchor_stats or {}).get("intra_f0_span_st") or 0.0)
        anchor_intra_cap = min(7.8, anchor_intra + 0.35) if anchor_intra > 0 else 0.0
        ep_intra_cap = max(4.35, float(limits["max_intra_span_semitones"]) + 0.35, anchor_intra_cap)
        hard_intra_lim = max(4.5, ep_intra_cap - 0.15)
        intra = float(stats.get("intra_f0_span_st") or 0.0)
        if intra > hard_intra_lim:
            hard_reasons.append(f"intra_span={intra:.2f}st>{hard_intra_lim:.2f}st")

        hard_jump_lim = max(3.2, float(limits["max_jump_semitones"]) + 1.0)
        if anchor_med and anchor_med > 0 and med > 0:
            jump = abs(12.0 * math.log2(med / float(anchor_med)))
            if jump > hard_jump_lim:
                hard_reasons.append(f"beat_jump={jump:.2f}st>{hard_jump_lim:.2f}st")

        # Never trigger Rescue on falling-tail -> rising-onset `seam_jump`
        ep_adj_cap = max(3.95, float(limits["max_adj_jump_semitones"]) + 1.85)
        hard_adj_lim = max(3.2, ep_adj_cap - 0.55)
        if prev_stats and prev_stats.get("f0_med") and med > 0:
            adj = abs(12.0 * math.log2(med / float(prev_stats["f0_med"])))
            if adj > hard_adj_lim:
                hard_reasons.append(f"adj_jump={adj:.2f}st>{hard_adj_lim:.2f}st")

        anchor_ref = float(anchor_med) if (anchor_med and anchor_med > 0) else 185.0
        if anchor_ref < 175.0:
            pct_gt300 = float(stats.get("pct_gt300") or 0.0)
            if pct_gt300 > 12.0:
                hard_reasons.append(f"pct_gt300={pct_gt300:.1f}%>12.0%")
        else:
            hard_p98_lim = max(420.0, float(limits["max_p98_hz"]) * 1.25)
            if f0_p98 is not None and float(f0_p98) > hard_p98_lim:
                hard_reasons.append(f"f0_p98={float(f0_p98):.1f}>{hard_p98_lim:.1f}Hz")

    cur_tilt = stats.get("spectral_tilt_db")
    cur_tvec = stats.get("timbre_vec")
    hard_tilt_lim = max(7.0, float(limits["max_tilt_jump_db"]) + 3.2)
    hard_timbre_lim = max(0.42, float(limits["max_timbre_dist"]) + 0.10)
    hard_anc_tilt = max(10.5, float(limits.get("max_anc_tilt_jump_db", 7.5)) + 3.0)
    hard_anc_timbre = max(0.50, float(limits.get("max_anc_timbre_dist", 0.40)) + 0.10)
    for label, ref_s in (("adj", prev_stats), ("anc", anchor_stats)):
        if not ref_s:
            continue
        is_xling_anc = label == "anc" and bool(limits.get("cross_lingual"))
        eff_hard_tilt = hard_anc_tilt if is_xling_anc else hard_tilt_lim
        eff_hard_timbre = hard_anc_timbre if is_xling_anc else hard_timbre_lim
        if cur_tilt is not None and ref_s.get("spectral_tilt_db") is not None:
            dt = abs(float(cur_tilt) - float(ref_s["spectral_tilt_db"]))
            if dt > eff_hard_tilt:
                hard_reasons.append(f"{label}_tilt={dt:.2f}dB>{eff_hard_tilt:.2f}dB")
        tdist = _timbre_distance(cur_tvec, ref_s.get("timbre_vec"))
        if tdist is not None and tdist > eff_hard_timbre:
            hard_reasons.append(f"{label}_timbre={tdist:.3f}>{eff_hard_timbre:.3f}")

    cur_cps = stats.get("voiced_cps")
    eff_cps = float(target_cps) if (target_cps and target_cps > 0.5) else float(limits.get("target_voiced_cps") or 0.0)
    if bool(limits.get("pace_guard", 1)) and cur_cps is not None and cur_cps > 0.5 and eff_cps > 0.5:
        hard_cps_drift = max(0.32, float(limits["max_cps_drift_ratio"]) * 2.2)
        drift = abs(float(cur_cps) - eff_cps) / eff_cps
        if drift > hard_cps_drift:
            hard_reasons.append(f"pace_drift={drift*100:.1f}%>{hard_cps_drift*100:.1f}%")

    return bool(hard_reasons), hard_reasons


def trim_waveform_breath_edges(
    audio: np.ndarray,
    sample_rate: int,
    *,
    pre_cushion_ms: int = 105,
    post_cushion_ms: int = 145,
    fade_in_ms: int = 12,
    fade_out_ms: int = 20,
) -> np.ndarray:
    arr = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return arr
    dsp = _rust_dsp_mod()
    if dsp is not None:
        return dsp.trim_breath_edges_and_valley_rs(
            arr,
            int(sample_rate),
            int(pre_cushion_ms),
            int(post_cushion_ms),
            int(fade_out_ms),
            int(fade_in_ms),
        )
    win = max(1, int(round(sample_rate * 0.005)))
    if arr.size < win * 12:
        return arr
    n_win = arr.size // win
    env = np.sqrt(np.mean(arr[: n_win * win].reshape(n_win, win) ** 2, axis=1))
    peak = float(np.max(env))
    if peak <= 1e-5:
        return arr

    hi_thr = max(0.007, peak * 0.055)
    lo_thr = max(0.0018, peak * 0.010)
    first_v = next((i for i in range(max(1, n_win - 3)) if bool(np.all(env[i : i + 4] >= hi_thr))), 0)
    onset = first_v
    min_back = max(0, first_v - 42)
    while onset > min_back and env[onset - 1] >= lo_thr:
        onset -= 1

    hi_t, lo_t = max(0.008, peak * 0.055), max(0.0025, peak * 0.013)
    last_v = next((i + 3 for i in range(n_win - 4, -1, -1) if bool(np.all(env[i : i + 4] >= hi_t))), n_win - 1)
    offset = last_v
    max_fwd = min(n_win - 1, last_v + 36)
    while offset < max_fwd and env[offset + 1] >= lo_t:
        offset += 1

    s_idx = max(0, onset * win - int(round(sample_rate * pre_cushion_ms / 1000.0)))
    e_idx = min(arr.size, (offset + 1) * win + int(round(sample_rate * post_cushion_ms / 1000.0)))
    if e_idx <= s_idx + win * 8:
        return arr
    out = arr[s_idx:e_idx].copy()
    fi = min(out.size // 4, int(round(sample_rate * fade_in_ms / 1000.0)))
    if fi > 1:
        out[:fi] *= 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32)))
    fo = min(out.size // 4, int(round(sample_rate * fade_out_ms / 1000.0)))
    if fo > 1:
        out[-fo:] *= 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32)))
    return out


_ORIG_MEASURE_WAVEFORM_ACOUSTICS = measure_waveform_acoustics
_ORIG_SCORE_F0_GUARD = score_f0_guard
_ORIG_TRIM_WAVEFORM_BREATH_EDGES = trim_waveform_breath_edges


def _can_use_fused_rust_batch() -> Any:
    dsp = _rust_dsp_mod()
    if dsp is None:
        return None
    if (
        measure_waveform_acoustics is not _ORIG_MEASURE_WAVEFORM_ACOUSTICS
        or score_f0_guard is not _ORIG_SCORE_F0_GUARD
        or trim_waveform_breath_edges is not _ORIG_TRIM_WAVEFORM_BREATH_EDGES
    ):
        return None
    return dsp


def _resolve_anchor_file(raw_path: str | None, runtime_root: Path | None) -> str:
    if not raw_path:
        return ""
    p = Path(raw_path)
    if p.is_file():
        return str(p)
    if runtime_root is not None:
        cand = runtime_root / "anchors" / p.name
        if cand.is_file():
            return str(cand)
        cand2 = runtime_root / p.name
        if cand2.is_file():
            return str(cand2)
    return str(p)


def _resolve_beat_request(beat: dict[str, Any], job: dict[str, Any], runtime_root: Path | None) -> dict[str, Any]:
    rt = dict(job.get("runtime_profile") or {})
    if isinstance(beat.get("runtime_profile"), dict):
        rt.update(beat["runtime_profile"])
    lang = str(beat.get("lang") or job.get("language") or "zh").strip().lower()
    raw_txt = str(beat.get("model_text") or beat.get("tts_text") or beat.get("text") or "")
    is_polyglot = _polyglot_seedvc.is_polyglot_seedvc_lang(lang)
    if is_polyglot:
        # Preserve native script & punctuation (avoid applying Chinese CJK punctuation rewrites to Japanese Kanji, etc.)
        tts_txt = _polyglot_seedvc.sanitize_foreign_text(raw_txt)
        compiled = {"tts_text": tts_txt, "applied_rules": [], "has_brand_dr_mie": False}
    else:
        compiled = _bhc.compile_for_breeze(raw_txt, lang=lang, use_homophones=True, heal_commas=True)
        tts_txt = compiled["tts_text"]

    ref_wav = _resolve_anchor_file(beat.get("reference") or job.get("reference"), runtime_root)
    beat_ref_txt = str(beat.get("prompt_text") or "").strip()
    ref_txt = beat_ref_txt or str(job.get("prompt_text") or "").strip()
    mode = str(beat.get("synthesis_mode") or rt.get("synthesis_mode") or "").strip().lower()
    pair = beat.get("two_turn_anchor_pair") or rt.get("two_turn_anchor_pair")
    brand_pair = beat.get("brand_anchor_pair") or rt.get("brand_anchor_pair")
    instruction = str(beat.get("instruction") or rt.get("instruction") or "").strip()
    cfg = float(beat.get("guidance_scale") or rt.get("guidance_scale") or 1.0)
    preset = str(beat.get("sampling_preset") or rt.get("sampling_preset") or "mid").strip().lower()

    if is_polyglot:
        mode = "polyglot_seedvc"
        cfg = float(beat.get("polyglot_cfg_rate") or 0.7)
        instruction = ""
        pair = None
    elif _bhc.is_cantonese_lang(lang):
        mode = "two_turn"
        cfg = 1.0
        instruction = ""
        if not pair:
            pair = brand_pair
    elif lang.split("-", 1)[0] == "en":
        mode = "cross_lingual_edit"
        cfg = float(beat.get("guidance_scale") or rt.get("guidance_scale") or 4.0)
        if not instruction:
            instruction = "Warm, clear natural native English narrator voice, balanced cadence."
    elif not mode:
        if compiled["has_brand_dr_mie"] and isinstance(brand_pair, list) and len(brand_pair) == 2:
            mode = "two_turn"
            pair = brand_pair
            preset = str(rt.get("brand_sampling_preset") or "mid").strip().lower()
        else:
            mode = "single_turn"

    resolved_pair = None
    if mode == "two_turn" and isinstance(pair, list) and len(pair) == 2:
        resolved_pair = [
            {"wav": _resolve_anchor_file(pair[0]["wav"], runtime_root), "text": str(pair[0]["text"])},
            {"wav": _resolve_anchor_file(pair[1]["wav"], runtime_root), "text": str(pair[1]["text"])},
        ]

    return {
        "beat": beat,
        "lang": lang,
        "tts_text": tts_txt,
        "applied_rules": compiled["applied_rules"],
        "has_brand_dr_mie": compiled["has_brand_dr_mie"],
        "synthesis_mode": mode,
        "ref_audio_path": ref_wav,
        "ref_text": ref_txt,
        "two_turn_anchor_pair": resolved_pair,
        "guidance_scale": cfg,
        "instruction": instruction,
        "preset": preset,
        "rt": rt,
    }


def synthesize_job_with_backend(
    backend: Any,
    job: dict[str, Any],
    *,
    runtime_root: Path | None = None,
    polyglot_client: Any | None = None,
) -> dict[str, Any]:
    """Synthesize all beats in `job` using Breeze TTS 2 (`zh`/`en`/`yue`) + lazy `PolyglotSeedVC` (30+ langs)."""
    import soundfile as sf

    t_start = time.perf_counter()
    beats = list(job.get("beats") or [])
    if not beats:
        return {"ok": True, "outputs": [], "beats": [], "voice_engine": "3.0.0", "tts_backend": "breeze_tts_2"}

    rt_global = dict(job.get("runtime_profile") or {})
    explicit_best_of_n = rt_global.get("best_of_n")
    single_wave0_n = max(1, min(4, int((explicit_best_of_n if explicit_best_of_n is not None else _v4_cfg_get('breeze_best_of_n', "1")) or 1)))
    two_turn_wave0_n = max(1, min(4, int((explicit_best_of_n if explicit_best_of_n is not None else _v4_cfg_get('breeze_two_turn_best_of_n', "2")) or 2)))
    rescue_n = max(2, min(4, int(_v4_cfg_get('breeze_rescue_n', "2") or 2)))
    seed_base = int(job.get("seed", 42))
    sr = int(getattr(backend, "sample_rate", _tts_backends.OUTPUT_SAMPLE_RATE))

    resolved = [_resolve_beat_request(b, job, Path(os.path.abspath(str(job.get("runtime_root") or runtime_root or SCRIPT_DIR)))) for b in beats]
    owns_polyglot = False
    active_polyglot = polyglot_client
    source_engine_by_idx: dict[int, str] = {}

    def _get_polyglot_client() -> Any:
        nonlocal active_polyglot, owns_polyglot
        if active_polyglot is None:
            rt_eff = Path(os.path.abspath(str(job.get("runtime_root") or runtime_root or SCRIPT_DIR)))
            active_polyglot = _polyglot_seedvc.PolyglotSeedVCClient(runtime_root=rt_eff)
            owns_polyglot = True
        return active_polyglot

    def _build_group_reqs(
        idxs: list[int],
        n_cand: int,
        id_prefix: str,
        *,
        per_idx_cand_counts: dict[int, int] | None = None,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        reqs: list[dict[str, Any]] = []
        owners: list[int] = []
        for idx in idxs:
            r = resolved[idx]
            eff_n = per_idx_cand_counts.get(idx, n_cand) if per_idx_cand_counts else n_cand
            anc_stats = anchor_stats_cache.get(r["ref_audio_path"]) or {}
            explicit_g = str(r["rt"].get("gender") or "").strip().lower()
            gender = (
                explicit_g
                if explicit_g in ("male", "female")
                else _polyglot_seedvc.infer_anchor_gender(
                    r["ref_audio_path"],
                    str(r["beat"].get("speaker") or ""),
                    anc_stats.get("f0_med"),
                )
            )
            for c_i in range(eff_n):
                reqs.append({
                    "id": f"{id_prefix}{idx}_c{c_i}",
                    "lang": r["lang"],
                    "speaker": r["beat"].get("speaker"),
                    "gender": gender,
                    "tts_text": r["tts_text"],
                    "synthesis_mode": r["synthesis_mode"],
                    "ref_audio_path": r["ref_audio_path"],
                    "ref_text": r["ref_text"],
                    "two_turn_anchor_pair": r["two_turn_anchor_pair"],
                    "guidance_scale": r["guidance_scale"],
                    "instruction": r["instruction"],
                })
                owners.append(idx)
        return reqs, owners

    try:
        # Measure anchor F0 reference once per unique reference WAV
        anchor_stats_cache: dict[str, dict[str, Any]] = {}
        for r in resolved:
            rp = r["ref_audio_path"]
            if rp and rp not in anchor_stats_cache and Path(rp).is_file():
                try:
                    ax, asr = sf.read(rp, dtype="float32")
                    anchor_stats_cache[rp] = measure_waveform_acoustics(ax, int(asr))
                except Exception:
                    anchor_stats_cache[rp] = {}

        # Group beats by compatible synthesis signature so fill-to-batch packs them densely
        groups: dict[tuple[Any, ...], list[int]] = {}
        for idx, r in enumerate(resolved):
            pair_key = tuple((p["wav"], p["text"]) for p in r["two_turn_anchor_pair"]) if r["two_turn_anchor_pair"] else ()
            gkey = (r["synthesis_mode"], r["preset"], r["guidance_scale"], r["instruction"], r["ref_audio_path"], r["ref_text"], pair_key)
            groups.setdefault(gkey, []).append(idx)

        # Wave-0 generation: mode-aware candidate count packed inside the SAME batch!
        t_w0 = time.perf_counter()
        wave0_reqs_n = 0
        free_slack_raw = os.environ.get("OPL_BREEZE_FREE_SLACK_N2")
        free_slack_n2 = str(free_slack_raw if free_slack_raw is not None else _v4_cfg_get("breeze_free_slack_n2", "1")).strip().lower() not in ("0", "false", "no", "off")
        # `OPL_BREEZE_PRE_RESCUE` defaults to "1" (opt-out "0" for maximum batch throughput)
        pre_rescue_raw = os.environ.get("OPL_BREEZE_PRE_RESCUE")
        pre_rescue_enabled = str(pre_rescue_raw if pre_rescue_raw is not None else _v4_cfg_get("breeze_pre_rescue", "1")).strip().lower() not in ("0", "false", "no", "off")
        backend_max_bs_attr = getattr(backend, "max_batch_size", None)
        candidates_by_idx: dict[int, list[np.ndarray]] = {i: [] for i in range(len(resolved))}
        for gkey, idxs in groups.items():
            mode, preset, _cfg, _ins, _ref_w, _ref_t, _ = gkey
            eff_wave0_n = 1 if mode == "polyglot_seedvc" else (two_turn_wave0_n if mode == "two_turn" else single_wave0_n)
            per_idx_counts: dict[int, int] | None = None
            if free_slack_n2 and mode == "single_turn" and eff_wave0_n == 1 and idxs:
                max_bs = max(1, int(backend_max_bs_attr or 24))
                rem_in_tail = len(idxs) % max_bs
                slack = (max_bs - rem_in_tail) if rem_in_tail > 0 else 0
                if slack > 0 and len(idxs) < max_bs:
                    units_map = {idx_c: estimate_spoken_units(resolved[idx_c]["tts_text"]) for idx_c in idxs}
                    max_chunk_units = max(units_map.values()) if units_map else 0.0
                    seen_subjobs: set[str] = set()
                    priority_idxs: list[int] = []
                    for idx_c in idxs:
                        sub_id = str(resolved[idx_c]["beat"].get("_subjob_id") or "")
                        is_first = sub_id not in seen_subjobs
                        if is_first:
                            seen_subjobs.add(sub_id)
                        units_c = units_map[idx_c]
                        if units_c <= max_chunk_units and (units_c >= 28.0 or (is_first and len(idxs) >= 4 and backend_max_bs_attr is not None)):
                            priority_idxs.append(idx_c)
                    if priority_idxs:
                        per_idx_counts = {}
                        for idx_c in priority_idxs[:slack]:
                            per_idx_counts[idx_c] = 2
            reqs_expanded, owner_map = _build_group_reqs(idxs, eff_wave0_n, "b", per_idx_cand_counts=per_idx_counts)
            wave0_reqs_n += len(reqs_expanded)
            if mode == "polyglot_seedvc":
                wavs, metas = _get_polyglot_client().synthesize_batch(reqs_expanded, seed=seed_base)
                for o_idx, meta in zip(owner_map, metas):
                    if isinstance(meta, dict) and meta.get("source_engine"):
                        source_engine_by_idx[o_idx] = str(meta["source_engine"])
            else:
                wavs = backend.generate_batch_requests(
                    reqs_expanded,
                    preset=preset,
                    seed=seed_base,
                    max_new_tokens=int(rt_global.get("max_new_tokens", 1100)),
                )
            for o_idx, wav in zip(owner_map, wavs):
                candidates_by_idx[o_idx].append(np.asarray(wav, dtype=np.float32).reshape(-1))
        wave0_s = round(time.perf_counter() - t_w0, 3)

        # Parallel GIL-free Rayon pre-trim + acoustic analysis across all Wave-0 candidates across the episode
        precomputed_wave0_by_idx: dict[int, list[tuple[np.ndarray, dict[str, Any]]]] = {}
        fused_dsp = _can_use_fused_rust_batch()
        if fused_dsp is not None and resolved:
            flat_wavs: list[np.ndarray] = []
            flat_meta: list[tuple[int, float, bool, int, int]] = []
            # Group by (do_trim, pre_ms, post_ms) so a single Rayon call runs across the entire episode
            by_trim_cfg: dict[tuple[bool, int, int], list[tuple[int, float, np.ndarray]]] = {}
            for idx_w, r_w in enumerate(resolved):
                do_t = bool(r_w["rt"].get("trim_preroll_breath", True))
                p_pre = 140 if r_w["synthesis_mode"] == "polyglot_seedvc" else 105
                p_post = 180 if r_w["synthesis_mode"] == "polyglot_seedvc" else 145
                u_w = estimate_spoken_units(r_w["tts_text"])
                for w_cand in candidates_by_idx[idx_w]:
                    by_trim_cfg.setdefault((do_t, p_pre, p_post), []).append(
                        (idx_w, u_w, np.ascontiguousarray(w_cand, dtype=np.float32).reshape(-1))
                    )
            dummy_limits = resolve_f0_guard_limits(185.0, {})
            for (do_t, p_pre, p_post), items_cfg in by_trim_cfg.items():
                batch_out = fused_dsp.evaluate_candidates_waveforms_batch_rs(
                    [it[2] for it in items_cfg],
                    int(sr),
                    dummy_limits,
                    None,
                    None,
                    None,
                    None,
                    do_t,
                    p_pre,
                    p_post,
                )
                for (idx_w, u_w, _), (_pen0, trim_w, ac_d, _rs0) in zip(items_cfg, batch_out):
                    ac = dict(ac_d)
                    ac.pop("voiced_ratio", None)
                    vd = ac.get("voiced_duration_s")
                    if u_w >= 2.0 and vd is not None and float(vd) >= 0.20:
                        ac["voiced_cps"] = round(float(u_w) / float(vd), 3)
                    else:
                        ac["voiced_cps"] = None
                    precomputed_wave0_by_idx.setdefault(idx_w, []).append((trim_w, ac))

        # Sequential 4D/6D scoring across beat order + collect rescue list for beats failing hard limits
        spk_by_idx: dict[int, Any] = {}
        prev_idx_by_idx: dict[int, int | None] = {}
        last_idx_by_spk: dict[Any, int] = {}
        strict_repair_by_idx: dict[int, bool] = {}
        chosen: dict[int, tuple[float, np.ndarray, dict[str, Any], list[str]]] = {}
        rescue_idxs: list[int] = []
        rescue_set: set[int] = set()
        rescue_reasons_counts: dict[str, int] = {}
        rescue_s = 0.0
        pre_rescue_s = 0.0
        pre_rescue_beats_n = 0

        for idx, r in enumerate(resolved):
            raw_spk = str(r["beat"].get("speaker") or r["ref_audio_path"] or "default")
            sub_id = str(r["beat"].get("_subjob_id") or "")
            spk: Any = (sub_id, raw_spk) if sub_id else raw_spk
            spk_by_idx[idx] = spk
            prev_idx = last_idx_by_spk.get(spk)
            prev_idx_by_idx[idx] = prev_idx
            prev_stats = chosen[prev_idx][2] if (prev_idx is not None and prev_idx in chosen) else None
            anc_stats = anchor_stats_cache.get(r["ref_audio_path"]) or None
            anc_f0 = anc_stats.get("f0_med") if anc_stats else None
            limits = resolve_f0_guard_limits(anc_f0, r["rt"], synthesis_mode=r["synthesis_mode"])
            # Only explicit `strict_repair=True` (e.g. `render_narration.py` AUTO_REPAIR passes) enables
            # zero-tolerance Rescue; normal Wave-0 production tracks (even `preset="tight"`) use the
            # decoupled hard-gate thresholds in `needs_rescue_from_guard`.
            strict_repair_by_idx[idx] = bool(r["rt"].get("strict_repair", False))
            if r["synthesis_mode"] == "polyglot_seedvc":
                # Keep full 4D F0/tilt/timbre/clipping/noise guard; disable CJK/Latin `voiced_cps` heuristic on non-Latin scripts
                limits["pace_guard"] = 0
            units = estimate_spoken_units(r["tts_text"])

            best_tuple = None
            do_trim = bool(r["rt"].get("trim_preroll_breath", True))
            pre_ms = 140 if r["synthesis_mode"] == "polyglot_seedvc" else 105
            post_ms = 180 if r["synthesis_mode"] == "polyglot_seedvc" else 145
            if idx in precomputed_wave0_by_idx and precomputed_wave0_by_idx[idx]:
                pre_items = precomputed_wave0_by_idx[idx]
                scored_batch = score_f0_guard_batch(
                    [it[1] for it in pre_items],
                    anc_f0,
                    limits,
                    prev_stats=prev_stats,
                    anchor_stats=anc_stats,
                )
                for (trimmed, ac), (pen, reasons) in zip(pre_items, scored_batch):
                    if best_tuple is None or pen < best_tuple[0]:
                        best_tuple = (pen, trimmed, ac, list(reasons))
            else:
                for wav in candidates_by_idx[idx]:
                    if do_trim:
                        trimmed = trim_waveform_breath_edges(wav, sr, pre_cushion_ms=pre_ms, post_cushion_ms=post_ms)
                    else:
                        trimmed = wav
                    ac = measure_waveform_acoustics(trimmed, sr, spoken_units=units)
                    pen, reasons = score_f0_guard(
                        ac,
                        anc_f0,
                        limits,
                        prev_stats=prev_stats,
                        anchor_stats=anc_stats,
                    )
                    if best_tuple is None or pen < best_tuple[0]:
                        best_tuple = (pen, trimmed, ac, reasons)
            assert best_tuple is not None
            chosen[idx] = best_tuple
            last_idx_by_spk[spk] = idx
            do_rescue, hard_reasons = needs_rescue_from_guard(
                best_tuple[2],
                anc_f0,
                limits,
                prev_stats=prev_stats,
                anchor_stats=anc_stats,
                strict_repair=strict_repair_by_idx[idx],
            )
            if do_rescue:
                rescue_idxs.append(idx)
                rescue_set.add(idx)
                for _hr in hard_reasons:
                    _rk = str(_hr).split("=", 1)[0].strip() or "other"
                    rescue_reasons_counts[_rk] = rescue_reasons_counts.get(_rk, 0) + 1

        # Single targeted Rescue micro-batch (N=2 orthogonal seed) ONLY for failed beats
        if rescue_idxs:
            t_res = time.perf_counter()
            r_groups: dict[tuple[Any, ...], list[int]] = {}
            for idx in rescue_idxs:
                r = resolved[idx]
                pair_key = tuple((p["wav"], p["text"]) for p in r["two_turn_anchor_pair"]) if r["two_turn_anchor_pair"] else ()
                gkey = (r["synthesis_mode"], r["preset"], r["guidance_scale"], r["instruction"], r["ref_audio_path"], r["ref_text"], pair_key)
                r_groups.setdefault(gkey, []).append(idx)
            rescue_candidates_by_idx: dict[int, list[np.ndarray]] = {}
            for gkey, idxs in r_groups.items():
                mode, preset, _cfg, _ins, _ref_w, _ref_t, _ = gkey
                r_reqs, r_owners = _build_group_reqs(idxs, rescue_n, "res")
                if mode == "polyglot_seedvc":
                    r_wavs, r_metas = _get_polyglot_client().synthesize_batch(r_reqs, seed=seed_base + 10007)
                    for o_idx, meta in zip(r_owners, r_metas):
                        if isinstance(meta, dict) and meta.get("source_engine"):
                            source_engine_by_idx[o_idx] = str(meta["source_engine"])
                else:
                    r_wavs = backend.generate_batch_requests(
                        r_reqs,
                        preset=preset,
                        seed=seed_base + 10007,
                        max_new_tokens=int(rt_global.get("max_new_tokens", 1100)),
                    )
                for o_idx, wav in zip(r_owners, r_wavs):
                    rescue_candidates_by_idx.setdefault(o_idx, []).append(np.asarray(wav, dtype=np.float32).reshape(-1))
            for o_idx in sorted(rescue_candidates_by_idx.keys()):
                r = resolved[o_idx]
                prev_idx = prev_idx_by_idx.get(o_idx)
                prev_stats = chosen[prev_idx][2] if (prev_idx is not None and prev_idx in chosen) else None
                anc_stats = anchor_stats_cache.get(r["ref_audio_path"]) or None
                anc_f0 = anc_stats.get("f0_med") if anc_stats else None
                limits = resolve_f0_guard_limits(anc_f0, r["rt"], synthesis_mode=r["synthesis_mode"])
                if r["synthesis_mode"] == "polyglot_seedvc":
                    limits["pace_guard"] = 0
                units = estimate_spoken_units(r["tts_text"])
                best_tuple = chosen[o_idx]
                for wav in rescue_candidates_by_idx[o_idx]:
                    if bool(r["rt"].get("trim_preroll_breath", True)):
                        if r["synthesis_mode"] == "polyglot_seedvc":
                            trimmed = trim_waveform_breath_edges(wav, sr, pre_cushion_ms=140, post_cushion_ms=180)
                        else:
                            trimmed = trim_waveform_breath_edges(wav, sr)
                    else:
                        trimmed = wav
                    ac = measure_waveform_acoustics(trimmed, sr, spoken_units=units)
                    pen, reasons = score_f0_guard(ac, anc_f0, limits, prev_stats=prev_stats, anchor_stats=anc_stats)
                    if pen < best_tuple[0]:
                        best_tuple = (pen, trimmed, ac, reasons)
                chosen[o_idx] = best_tuple
            rescue_s = round(time.perf_counter() - t_res, 3)

            # Lightweight in-worker tight pre-rescue: catch residual hard adj_jump / intra_span / f0_med faults
            # inside the same shard RPC so fewer episodes bounce back for tiny AUTO_REPAIR RPCs.
            pre_rescue_idxs: list[int] = []
            for o_idx in sorted(rescue_candidates_by_idx.keys()):
                r = resolved[o_idx]
                if r["synthesis_mode"] == "polyglot_seedvc":
                    continue
                if r["synthesis_mode"] == "cross_lingual_edit" and strict_repair_by_idx.get(o_idx, False):
                    continue
                prev_idx = prev_idx_by_idx.get(o_idx)
                prev_stats = chosen[prev_idx][2] if (prev_idx is not None and prev_idx in chosen) else None
                anc_stats = anchor_stats_cache.get(r["ref_audio_path"]) or None
                anc_f0 = anc_stats.get("f0_med") if anc_stats else None
                limits = resolve_f0_guard_limits(anc_f0, r["rt"], synthesis_mode=r["synthesis_mode"])
                still_bad, hard_reasons = needs_rescue_from_guard(
                    chosen[o_idx][2],
                    anc_f0,
                    limits,
                    prev_stats=prev_stats,
                    anchor_stats=anc_stats,
                    strict_repair=strict_repair_by_idx.get(o_idx, False),
                )
                if still_bad and any(
                    ("adj_jump" in str(rs) or "intra_span" in str(rs) or "f0_med" in str(rs))
                    for rs in hard_reasons
                ):
                    pre_rescue_idxs.append(o_idx)
            if pre_rescue_enabled and 1 <= len(pre_rescue_idxs) <= 6:
                pre_rescue_beats_n = len(pre_rescue_idxs)
                t_pre = time.perf_counter()
                t_groups: dict[tuple[Any, ...], list[int]] = {}
                for idx in pre_rescue_idxs:
                    r = resolved[idx]
                    pair_key = tuple((p["wav"], p["text"]) for p in r["two_turn_anchor_pair"]) if r["two_turn_anchor_pair"] else ()
                    gkey = (r["synthesis_mode"], r["guidance_scale"], r["instruction"], r["ref_audio_path"], r["ref_text"], pair_key)
                    t_groups.setdefault(gkey, []).append(idx)
                tight_cands: dict[int, list[np.ndarray]] = {}
                for gkey, idxs in t_groups.items():
                    t_reqs, t_owners = _build_group_reqs(idxs, 2, "pre")
                    t_wavs = backend.generate_batch_requests(
                        t_reqs,
                        preset="tight",
                        seed=seed_base + 20011,
                        max_new_tokens=int(rt_global.get("max_new_tokens", 1100)),
                    )
                    for o_idx, wav in zip(t_owners, t_wavs):
                        tight_cands.setdefault(o_idx, []).append(np.asarray(wav, dtype=np.float32).reshape(-1))
                for o_idx in sorted(tight_cands.keys()):
                    r = resolved[o_idx]
                    prev_idx = prev_idx_by_idx.get(o_idx)
                    prev_stats = chosen[prev_idx][2] if (prev_idx is not None and prev_idx in chosen) else None
                    anc_stats = anchor_stats_cache.get(r["ref_audio_path"]) or None
                    anc_f0 = anc_stats.get("f0_med") if anc_stats else None
                    limits = resolve_f0_guard_limits(anc_f0, r["rt"], synthesis_mode=r["synthesis_mode"])
                    units = estimate_spoken_units(r["tts_text"])
                    best_tuple = chosen[o_idx]
                    for wav in tight_cands[o_idx]:
                        trimmed = trim_waveform_breath_edges(wav, sr) if bool(r["rt"].get("trim_preroll_breath", True)) else wav
                        ac = measure_waveform_acoustics(trimmed, sr, spoken_units=units)
                        pen, reasons = score_f0_guard(ac, anc_f0, limits, prev_stats=prev_stats, anchor_stats=anc_stats)
                        if pen < best_tuple[0]:
                            best_tuple = (pen, trimmed, ac, reasons)
                    chosen[o_idx] = best_tuple
                pre_rescue_s = round(time.perf_counter() - t_pre, 3)

        # Write final 48 kHz PCM_16 WAVs
        outputs: list[str] = []
        beat_events: list[dict[str, Any]] = []
        total_dur_s = 0.0
        for idx, r in enumerate(resolved):
            pen, wav, ac, reasons = chosen[idx]
            out_p = Path(str(r["beat"]["output"]))
            out_p.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out_p), np.clip(wav, -1.0, 1.0), sr, subtype="PCM_16")
            dur_s = float(wav.size) / float(sr)
            total_dur_s += dur_s
            outputs.append(str(out_p))
            evt: dict[str, Any] = {
                "key": str(r["beat"].get("key") or r["beat"].get("id") or f"b{idx}"),
                "lang": r["lang"],
                "duration_seconds": round(dur_s, 3),
                "sample_rate": sr,
                "synthesis_mode": r["synthesis_mode"],
                "preset": r["preset"],
                "tts_text": r["tts_text"],
                "applied_rules": r["applied_rules"],
                "penalty": pen,
                "guard_reasons": reasons,
                "rescued": bool(idx in rescue_set),
                "f0_med": ac.get("f0_med"),
                "intra_f0_span_st": ac.get("intra_f0_span_st"),
                "voiced_cps": ac.get("voiced_cps"),
                "spectral_tilt_db": ac.get("spectral_tilt_db"),
                "timbre_vec": ac.get("timbre_vec"),
                "snr_db": ac.get("snr_db"),
                "pause_hiss_p80_db": ac.get("pause_hiss_p80_db"),
                "active_rms_db": ac.get("active_rms_db"),
                "output": str(out_p),
            }
            if idx in source_engine_by_idx:
                evt["polyglot_source_engine"] = source_engine_by_idx[idx]
            if r["beat"].get("_subjob_id"):
                evt["_subjob_id"] = str(r["beat"]["_subjob_id"])
            beat_events.append(evt)

        fd_obj = getattr(backend, "_fast_depth", None)
        fd_mode = str(getattr(fd_obj, "active_mode", getattr(backend, "fast_depth_mode", "off")) or "off")
        wall_s = round(time.perf_counter() - t_start, 3)
        return {
            "ok": True,
            "tts_backend": "breeze_tts_2",
            "voice_engine": "3.0.0",
            "sample_rate": sr,
            "outputs": outputs,
            "beats": beat_events,
            "total_audio_seconds": round(total_dur_s, 3),
            "wall_seconds": wall_s,
            "rtf": round(wall_s / max(total_dur_s, 1e-6), 4),
            "rescued_beats": len(rescue_idxs),
            "wave_timings": {
                "wave0_s": wave0_s,
                "rescue_s": rescue_s,
                "pre_rescue_s": pre_rescue_s,
                "groups_n": len(groups),
                "wave0_reqs_n": wave0_reqs_n,
                "rescue_beats_n": len(rescue_idxs),
                "rescue_reasons_counts": dict(sorted(rescue_reasons_counts.items(), key=lambda kv: -kv[1])[:8]),
                "pre_rescue_beats_n": pre_rescue_beats_n,
                "fast_depth_mode": fd_mode,
            },
        }
    finally:
        if owns_polyglot and active_polyglot is not None:
            active_polyglot.close()


def resolve_worker_runtime_root(model_root: str | Path, *, script_dir: Path | None = None) -> Path:
    """Resolve `runtime_root` WITHOUT dereferencing symlinked `checkpoints/` into `breeze-tts-eval/`."""
    env_rt = _v4_cfg_get('tts_runtime_root', "").strip()
    if env_rt:
        return Path(os.path.abspath(env_rt))
    mr_abs = os.path.abspath(os.path.expanduser(str(model_root)))
    if os.path.sep + "checkpoints" + os.path.sep in mr_abs:
        return Path(mr_abs.split(os.path.sep + "checkpoints" + os.path.sep, 1)[0])
    return Path(os.path.abspath(str(script_dir or SCRIPT_DIR)))


def _run_daemon_worker_loop(model_root: str, device: str, max_batch_size: int) -> None:
    def send(obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    runtime_root = resolve_worker_runtime_root(model_root)
    backend = _tts_backends.BreezeTTS2Backend(
        model_root,
        device=device,
        attn_implementation="sdpa",
        max_batch_size=max_batch_size,
    )
    polyglot_client = _polyglot_seedvc.PolyglotSeedVCClient(runtime_root=runtime_root, device=device)
    send({
        "event": "ready",
        "pid": os.getpid(),
        "tts_backend": "breeze_tts_2",
        "voice_engine": "3.0.0",
        "polyglot_seedvc_ready": _polyglot_seedvc.is_polyglot_runtime_ready(runtime_root),
        "max_streams": 1,
        "max_batch_size": backend.max_batch_size,
        "sample_rate": backend.sample_rate,
        "load_seconds": backend.load_seconds,
    })

    try:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except Exception as exc:
                send({"event": "error", "error": f"bad_json: {exc}"})
                continue
            cmd = req.get("cmd")
            req_id = req.get("req_id")
            if cmd == "shutdown":
                send({"event": "bye", "req_id": req_id})
                break
            if cmd == "ping":
                send({
                    "event": "pong",
                    "req_id": req_id,
                    "pid": os.getpid(),
                    "tts_backend": "breeze_tts_2",
                    "voice_engine": "3.0.0",
                    "polyglot_seedvc_ready": _polyglot_seedvc.is_polyglot_runtime_ready(runtime_root),
                    "max_streams": 1,
                    "max_batch_size": backend.max_batch_size,
                })
                continue
            if cmd == "clear_cache":
                backend.clear_cache()
                polyglot_client.unload()
                send({"event": "cleared", "req_id": req_id})
                continue
            if cmd == "synthesize":
                try:
                    receipt = synthesize_job_with_backend(
                        backend,
                        req.get("job") or {},
                        runtime_root=runtime_root,
                        polyglot_client=polyglot_client,
                    )
                    send({"event": "done", "req_id": req_id, "receipt": receipt})
                except Exception as exc:
                    import traceback
                    send({
                        "event": "done",
                        "req_id": req_id,
                        "receipt": {"ok": False, "error": repr(exc), "traceback": traceback.format_exc()[-1500:]},
                    })
            else:
                send({"event": "error", "req_id": req_id, "error": f"unknown_cmd: {cmd}"})
    finally:
        polyglot_client.close()
        backend.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--job", type=Path)
    ap.add_argument("--daemon-worker", action="store_true")
    ap.add_argument("--model-root", type=str, default=str(Path.home() / "ai/breeze-tts-prod/checkpoints/Breeze-TTS-2"))
    ap.add_argument("--device", type=str, default="cuda")
    ap.add_argument("--max-batch-size", type=int, default=int(_v4_cfg_get('breeze_max_batch_size', "24") or 24))
    args = ap.parse_args()

    if args.daemon_worker:
        _run_daemon_worker_loop(args.model_root, args.device, args.max_batch_size)
        return
    if not args.job:
        raise SystemExit("--job is required")
    job = json.loads(args.job.read_text(encoding="utf-8"))
    m_root = str(job.get("model_root") or args.model_root)
    rt_root = Path(job.get("runtime_root") or (Path.home() / "ai/breeze-tts-prod"))
    backend = _tts_backends.BreezeTTS2Backend(
        m_root,
        device=str(job.get("device") or args.device),
        attn_implementation="sdpa",
        max_batch_size=args.max_batch_size,
    )
    try:
        receipt = synthesize_job_with_backend(backend, job, runtime_root=rt_root)
        print(json.dumps(receipt, ensure_ascii=False), flush=True)
    finally:
        backend.close()


if __name__ == "__main__":
    main()
