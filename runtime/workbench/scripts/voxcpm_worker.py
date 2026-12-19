#!/usr/bin/env python3
"""Load VoxCPM2 once and synthesize a private local narration job with 4D acoustic continuity locking."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np

CJK_OR_FULLWIDTH_END_RE = re.compile(r"[\u3400-\u9fff。！？；：，、》”’）」』]$")


def normalize_continuation_prompt_text(prompt_text: str | None) -> str:
    """Ensure non-CJK `prompt_text` carries a trailing space so `prompt_text + target_text` never glues words."""
    val = (prompt_text or "").strip()
    if not val:
        return ""
    if CJK_OR_FULLWIDTH_END_RE.search(val):
        return val
    return val + " "


def measure_waveform_f0(audio: np.ndarray, sample_rate: int) -> dict[str, float | int | None]:
    """Measure sustained F0 contour via normalized autocorrelation + 5-frame median filter."""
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

    starts = range(0, len(x) - win + 1, hop)
    rms = np.array([math.sqrt(float(np.mean(x[i : i + win] ** 2))) for i in starts], dtype=np.float64)
    if rms.size == 0 or float(np.max(rms)) < 1e-5:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    thr = max(0.012, float(np.percentile(rms, 85)) * 0.22)
    f0s: list[float] = []
    for idx, i in enumerate(starts):
        if rms[idx] < thr:
            continue
        frame = x[i : i + win]
        frame = frame - float(np.mean(frame))
        ac = np.correlate(frame, frame, mode="full")[win - 1 :]
        if ac[0] <= 1e-9:
            continue
        sub = ac[min_lag : max_lag + 1] / ac[0]
        if sub.size == 0:
            continue
        k = int(np.argmax(sub))
        if sub[k] >= 0.45:
            lag = float(min_lag + k)
            if 0 < k < sub.size - 1:
                denom = float(sub[k - 1] - 2.0 * sub[k] + sub[k + 1])
                if abs(denom) > 1e-9:
                    lag += float(0.5 * (sub[k - 1] - sub[k + 1]) / denom)
            f0 = sr / max(1.0, lag)
            if 85.0 <= f0 <= 520.0:
                f0s.append(float(f0))

    if len(f0s) < 5:
        return {"voiced_frames": len(f0s), "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    raw = np.asarray(f0s, dtype=np.float64)
    med5 = np.array(
        [float(np.median(raw[max(0, j - 2) : min(len(raw), j + 3)])) for j in range(len(raw))],
        dtype=np.float64,
    )
    return {
        "voiced_frames": int(len(med5)),
        "f0_med": round(float(np.median(med5)), 1),
        "f0_p10": round(float(np.percentile(med5, 10)), 1),
        "f0_p90": round(float(np.percentile(med5, 90)), 1),
        "f0_p98": round(float(np.percentile(med5, 98)), 1),
        "f0_max": round(float(np.max(med5)), 1),
        "pct_gt300": round(float(np.mean(med5 >= 300.0) * 100.0), 2),
    }


def measure_waveform_acoustics(audio: np.ndarray, sample_rate: int) -> dict[str, Any]:
    """Measure F0 contour plus active-speech spectral tilt (2-6 kHz / 0.12-1 kHz) and 16-band timbre profile."""
    base: dict[str, Any] = dict(measure_waveform_f0(audio, sample_rate))
    base["spectral_tilt_db"] = None
    base["timbre_vec"] = None
    base["active_rms_db"] = None

    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size < max(512, int(sample_rate * 0.16)) or sample_rate <= 0:
        return base

    win = max(256, int(round(0.025 * sample_rate)))
    hop = max(128, int(round(0.010 * sample_rate)))
    if arr.size < win * 2:
        return base

    n_frames = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return base

    thr = max(0.010, float(np.percentile(rms, 85)) * 0.24)
    active_mask = rms >= thr
    if int(np.sum(active_mask)) < 4:
        return base

    active_rms = float(np.mean(rms[active_mask]))
    base["active_rms_db"] = round(20.0 * math.log10(max(1e-6, active_rms)), 2)

    voiced = frames[active_mask]
    window = np.hanning(win)
    psd = np.mean(np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(sample_rate))

    lo_mask = (freqs >= 120.0) & (freqs <= 1000.0)
    hi_mask = (freqs >= 2000.0) & (freqs <= 6000.0)
    if np.any(lo_mask) and np.any(hi_mask):
        e_lo = float(np.mean(psd[lo_mask]))
        e_hi = float(np.mean(psd[hi_mask]))
        if e_lo > 1e-12 and e_hi > e_lo * 1e-7:
            base["spectral_tilt_db"] = round(10.0 * math.log10(e_hi / e_lo), 2)
            # 16 log-spaced subbands from 110 Hz to min(7200 Hz, Nyquist * 0.92)
            f_hi = min(7200.0, float(sample_rate) * 0.46)
            edges = np.geomspace(110.0, max(1200.0, f_hi), 17)
            band_logs: list[float] = []
            for bi in range(16):
                b_mask = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
                if np.any(b_mask):
                    band_logs.append(math.log10(max(1e-14, float(np.mean(psd[b_mask])))))
                else:
                    band_logs.append(-14.0)
            vec = np.asarray(band_logs, dtype=np.float64)
            vec = vec - float(np.mean(vec))
            norm = float(np.linalg.norm(vec))
            if norm > 1e-8:
                base["timbre_vec"] = [round(float(v / norm), 5) for v in vec]

    return base


def _timbre_distance(vec_a: list[float] | None, vec_b: list[float] | None) -> float | None:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    return float(math.sqrt(sum((a - b) * (a - b) for a, b in zip(vec_a, vec_b))))


def resolve_f0_guard_limits(ref_f0_med: float | None, runtime_profile: dict) -> dict[str, float | int]:
    """Compute speaker-anchored 4D F0 + spectral continuity guard limits from reference pitch and overrides."""
    anchor = float(ref_f0_med) if (ref_f0_med and ref_f0_med > 0) else 185.0
    return {
        "max_median_hz": float(
            runtime_profile.get("f0_max_median_hz", min(285.0, max(232.0, round(anchor * 1.26, 1))))
        ),
        "min_median_hz": float(runtime_profile.get("f0_min_median_hz", max(82.0, round(anchor * 0.78, 1)))),
        "max_p98_hz": float(
            runtime_profile.get("f0_max_p98_hz", min(365.0, max(290.0, round(anchor * 1.62, 1))))
        ),
        "max_jump_semitones": float(runtime_profile.get("f0_max_beat_jump_semitones", 2.4)),
        "max_adj_jump_semitones": float(runtime_profile.get("f0_max_adj_jump_semitones", 1.9)),
        "max_tilt_jump_db": float(runtime_profile.get("max_tilt_jump_db", 3.8)),
        "max_timbre_dist": float(runtime_profile.get("max_timbre_dist", 0.32)),
        "max_retries": max(0, int(runtime_profile.get("f0_max_retries", 4))),
    }


def score_f0_guard(
    stats: dict[str, Any],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
) -> tuple[float, list[str]]:
    """Return `(penalty, reasons)` evaluating global F0 range, anchor drift, AND consecutive-sentence continuity."""
    f0_med = stats.get("f0_med")
    f0_p98 = stats.get("f0_p98")
    if f0_med is None or f0_p98 is None:
        return 0.0, []
    med = float(f0_med)
    p98 = float(f0_p98)
    max_med = float(limits["max_median_hz"])
    min_med = float(limits["min_median_hz"])
    max_p98 = float(limits["max_p98_hz"])
    max_jump = float(limits["max_jump_semitones"])
    max_adj_jump = float(limits.get("max_adj_jump_semitones", max_jump))
    max_tilt_jump = float(limits.get("max_tilt_jump_db", 3.8))
    max_timbre_dist = float(limits.get("max_timbre_dist", 0.32))

    penalty = 0.0
    reasons: list[str] = []
    if med > max_med:
        penalty += (med - max_med) * 2.0
        reasons.append(f"f0_med={med:.1f}>{max_med:.1f}Hz")
    if med < min_med:
        penalty += (min_med - med) * 2.0
        reasons.append(f"f0_med={med:.1f}<{min_med:.1f}Hz")
    if p98 > max_p98:
        penalty += (p98 - max_p98) * 1.5
        reasons.append(f"f0_p98={p98:.1f}>{max_p98:.1f}Hz")
    if anchor_med and anchor_med > 0 and med > 0:
        jump_st = abs(12.0 * math.log2(med / float(anchor_med)))
        if jump_st > max_jump:
            penalty += (jump_st - max_jump) * 18.0
            reasons.append(f"beat_jump={jump_st:.2f}st>{max_jump:.2f}st")

    # Adjacent-sentence pitch continuity check (blocks -2st -> +2st = 4st consecutive swings)
    if prev_stats and prev_stats.get("f0_med") and med > 0:
        prev_med = float(prev_stats["f0_med"])
        if prev_med > 0:
            adj_st = abs(12.0 * math.log2(med / prev_med))
            if adj_st > max_adj_jump:
                penalty += (adj_st - max_adj_jump) * 20.0
                reasons.append(f"adj_jump={adj_st:.2f}st>{max_adj_jump:.2f}st")

    # Spectral tilt & 16-band vocal-tract timbre continuity checks
    cur_tilt = stats.get("spectral_tilt_db")
    cur_tvec = stats.get("timbre_vec")
    for label, ref_s in (("adj", prev_stats), ("anc", anchor_stats)):
        if not ref_s:
            continue
        ref_tilt = ref_s.get("spectral_tilt_db")
        if cur_tilt is not None and ref_tilt is not None:
            dt = abs(float(cur_tilt) - float(ref_tilt))
            if dt > max_tilt_jump:
                penalty += (dt - max_tilt_jump) * 7.5
                reasons.append(f"{label}_tilt={dt:.2f}dB>{max_tilt_jump:.2f}dB")
        ref_tvec = ref_s.get("timbre_vec")
        tdist = _timbre_distance(cur_tvec, ref_tvec)
        if tdist is not None and tdist > max_timbre_dist:
            penalty += (tdist - max_timbre_dist) * 85.0
            reasons.append(f"{label}_timbre={tdist:.3f}>{max_timbre_dist:.3f}")

    return round(penalty, 3), reasons


def trim_waveform_breath_edges(
    audio: np.ndarray,
    sample_rate: int,
    *,
    pre_cushion_ms: int = 105,
    post_cushion_ms: int = 145,
    fade_in_ms: int = 12,
    fade_out_ms: int = 20,
) -> np.ndarray:
    """Remove detached pre-roll dead air and isolated opening/closing breath noise while preserving fricative/lateral attacks."""
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return arr
    win = max(1, int(round(sample_rate * 0.005)))
    if arr.size < win * 12:
        return arr
    n_win = arr.size // win
    trimmed_view = arr[: n_win * win].reshape(n_win, win)
    env = np.sqrt(np.mean(trimmed_view * trimmed_view, axis=1))
    peak = float(np.max(env))
    if peak <= 1e-5:
        return arr

    hi_thr = max(0.007, peak * 0.055)
    lo_thr = max(0.0018, peak * 0.010)
    first_voicing = 0
    for idx in range(max(1, n_win - 3)):
        if bool(np.all(env[idx : idx + 4] >= hi_thr)):
            first_voicing = idx
            break
    onset_win = first_voicing
    min_back = max(0, first_voicing - 42)
    while onset_win > min_back and env[onset_win - 1] >= lo_thr:
        onset_win -= 1

    hi_tail_thr = max(0.008, peak * 0.055)
    lo_tail_thr = max(0.0025, peak * 0.013)
    last_voicing = n_win - 1
    for idx in range(n_win - 4, -1, -1):
        if bool(np.all(env[idx : idx + 4] >= hi_tail_thr)):
            last_voicing = idx + 3
            break
    offset_win = last_voicing
    max_fwd = min(n_win - 1, last_voicing + 36)
    while offset_win < max_fwd and env[offset_win + 1] >= lo_tail_thr:
        offset_win += 1

    start_sample = max(0, onset_win * win - int(round(sample_rate * pre_cushion_ms / 1000.0)))
    end_sample = min(arr.size, (offset_win + 1) * win + int(round(sample_rate * post_cushion_ms / 1000.0)))
    if end_sample <= start_sample + win * 8:
        return arr

    out = arr[start_sample:end_sample].copy()
    fi = min(out.size // 4, int(round(sample_rate * fade_in_ms / 1000.0)))
    if fi > 1:
        ramp_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32)))
        out[:fi] *= ramp_in
    fo = min(out.size // 4, int(round(sample_rate * fade_out_ms / 1000.0)))
    if fo > 1:
        ramp_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32)))
        out[-fo:] *= ramp_out
    return out


def build_target_text(model_text: str, direction: str | None, prompt_text: str | None) -> str:
    """Only attach parenthesized style instructions when prompt_text continuation is not active."""
    if direction and not (prompt_text or "").strip():
        return f"({direction}){model_text}"
    return model_text


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", type=Path, required=True)
    args = parser.parse_args()
    job = json.loads(args.job.read_text(encoding="utf-8"))

    runtime_profile = job.get("runtime_profile", {})
    # MPS reads these at initialization, so apply them before importing Torch.
    for key in ("low", "high"):
        ratio = runtime_profile.get(f"mps_{key}_watermark_ratio")
        if ratio is not None:
            os.environ[f"PYTORCH_MPS_{key.upper()}_WATERMARK_RATIO"] = str(float(ratio))
    if runtime_profile.get("normalize", False):
        raise ValueError("Cached VoxCPM generation requires normalize=false")
    started = time.perf_counter()

    import soundfile as sf
    import torch
    from voxcpm import VoxCPM

    device = job.get("device") or (
        "cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")
    )
    model = VoxCPM.from_pretrained(
        job["model_root"],
        load_denoiser=bool(runtime_profile.get("load_denoiser", False)),
        optimize=bool(runtime_profile.get("optimize", False)),
        device=device,
    )
    reference = job["reference"]
    raw_prompt_text = (job.get("prompt_text") or "").strip()
    prompt_text = normalize_continuation_prompt_text(raw_prompt_text)
    prompt_wav = job.get("prompt_wav_path") or (reference if raw_prompt_text else None)
    direction = (job.get("direction") or "").strip() or (
        "Professional science education narration, clear and composed."
    )
    job_primary_lang = str(job.get("language") or "zh").strip().lower().split("-")[0]
    auto_lang_continuation = bool(runtime_profile.get("auto_lang_continuation", True))
    seed = int(job.get("seed", 1601))
    settings = {
        "cfg_value": float(runtime_profile.get("cfg_value", 2.0)),
        "inference_timesteps": int(runtime_profile.get("inference_timesteps", 10)),
        "max_len": int(runtime_profile.get("max_len", 4096)),
        "retry_badcase": bool(runtime_profile.get("retry_badcase", False)),
    }
    if "retry_badcase_max_times" in runtime_profile:
        settings["retry_badcase_max_times"] = int(runtime_profile["retry_badcase_max_times"])
    if "retry_badcase_ratio_threshold" in runtime_profile:
        settings["retry_badcase_ratio_threshold"] = float(runtime_profile["retry_badcase_ratio_threshold"])

    ref_audio, ref_sr = sf.read(reference, dtype="float32")
    ref_stats = measure_waveform_acoustics(ref_audio, int(ref_sr))
    ref_f0_med = ref_stats.get("f0_med")
    prompt_anchor_stats: dict[str, Any] | None = None
    if prompt_wav and Path(prompt_wav).is_file() and os.path.abspath(prompt_wav) != os.path.abspath(reference):
        p_audio, p_sr = sf.read(prompt_wav, dtype="float32")
        prompt_anchor_stats = measure_waveform_acoustics(p_audio, int(p_sr))
        if prompt_anchor_stats.get("f0_med"):
            ref_f0_med = prompt_anchor_stats["f0_med"]

    f0_guard_enabled = bool(runtime_profile.get("f0_guard", True))
    f0_limits = resolve_f0_guard_limits(ref_f0_med, runtime_profile)

    def sync() -> None:
        if device.startswith("cuda") and torch.cuda.is_available():
            torch.cuda.synchronize()
        elif device.startswith("mps") and hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.synchronize()

    if prompt_text and prompt_wav:
        prompt_cache = model.tts_model.build_prompt_cache(
            prompt_text=prompt_text,
            prompt_wav_path=prompt_wav,
            reference_wav_path=reference,
        )
        ref_only_prompt_cache = None
    else:
        prompt_cache = model.tts_model.build_prompt_cache(reference_wav_path=reference)
        ref_only_prompt_cache = prompt_cache
    sync()
    print(
        json.dumps(
            {
                "status": "model_and_reference_ready",
                "reference_encodings": 1,
                "clone_mode": prompt_cache.get("mode", "reference"),
                "auto_lang_continuation": auto_lang_continuation,
                "ref_f0_med": ref_f0_med,
                "f0_guard": f0_guard_enabled,
                "f0_limits": f0_limits if f0_guard_enabled else None,
                "seconds": round(time.perf_counter() - started, 3),
                "device": device,
                "mps_watermarks": {
                    key: os.environ.get(f"PYTORCH_MPS_{key.upper()}_WATERMARK_RATIO")
                    for key in ("low", "high")
                },
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    sample_rate = int(model.tts_model.sample_rate)
    pitch_shift_ratio = float(job.get("pitch_shift_ratio", 1.0))
    max_attempts = 1 + (int(f0_limits["max_retries"]) if f0_guard_enabled else 0)

    lang_accepted_medians: dict[str, list[float]] = {}
    lang_prev_stats: dict[str, dict[str, Any]] = {}
    lang_anchor_stats: dict[str, dict[str, Any]] = {}
    if prompt_anchor_stats is not None:
        lang_anchor_stats[job_primary_lang] = prompt_anchor_stats
    lang_dynamic_caches: dict[str, dict[str, Any]] = {}

    for beat in job["beats"]:
        started = time.perf_counter()
        model_text = beat.get("model_text", beat.get("text", ""))
        beat_direction = (beat.get("direction") or "").strip() or direction
        beat_lang = str(beat.get("lang") or job_primary_lang).strip().lower().split("-")[0]
        raw_beat_pt = (
            str(beat["prompt_text"]).strip()
            if "prompt_text" in beat and beat["prompt_text"] is not None
            else raw_prompt_text
        )
        beat_prompt_text = normalize_continuation_prompt_text(raw_beat_pt)

        used_dynamic_anchor = False
        if not beat_prompt_text:
            if auto_lang_continuation and beat_lang in lang_dynamic_caches:
                active_prompt_cache = lang_dynamic_caches[beat_lang]
                effective_pt_for_target = active_prompt_cache.get("prompt_text", "anchor ")
                used_dynamic_anchor = True
            else:
                if ref_only_prompt_cache is None:
                    ref_only_prompt_cache = model.tts_model.build_prompt_cache(reference_wav_path=reference)
                active_prompt_cache = ref_only_prompt_cache
                effective_pt_for_target = ""
        else:
            active_prompt_cache = prompt_cache
            effective_pt_for_target = beat_prompt_text

        prompt = build_target_text(model_text, beat_direction, effective_pt_for_target)
        med_hist = lang_accepted_medians.get(beat_lang) or []
        anchor_med = float(np.median(med_hist)) if med_hist else ref_f0_med
        prev_st = lang_prev_stats.get(beat_lang)
        anc_st = lang_anchor_stats.get(beat_lang)

        best_candidate: tuple[float, np.ndarray, dict[str, Any], list[str], int, Any] | None = None
        attempts_used = 0
        for attempt in range(max_attempts):
            attempts_used = attempt + 1
            attempt_seed = seed + attempt * 997
            attempt_settings = dict(settings)
            if attempt >= 1:
                attempt_settings["cfg_value"] = round(
                    max(1.55, float(settings["cfg_value"]) - 0.12 * attempt), 3
                )
            torch.manual_seed(attempt_seed)
            np.random.seed(attempt_seed)
            sync()
            wav, _, pred_feat = model.tts_model.generate_with_prompt_cache(
                target_text=prompt, prompt_cache=active_prompt_cache, **attempt_settings
            )
            audio = wav.squeeze(0).cpu().numpy()
            pred_feat_cpu = pred_feat.detach().cpu() if pred_feat is not None else None
            del wav, pred_feat
            if not audio.size or not np.isfinite(audio).all() or np.max(np.abs(audio)) < 1e-6:
                raise ValueError(f"Invalid waveform for {beat['id']}")

            ac_stats = measure_waveform_acoustics(audio, sample_rate)
            penalty, reasons = (
                score_f0_guard(ac_stats, anchor_med, f0_limits, prev_stats=prev_st, anchor_stats=anc_st)
                if f0_guard_enabled
                else (0.0, [])
            )
            if best_candidate is None or penalty < best_candidate[0]:
                best_candidate = (penalty, audio, ac_stats, reasons, attempts_used, pred_feat_cpu)
            if penalty == 0.0:
                break

        assert best_candidate is not None
        best_penalty, best_audio, best_ac, best_reasons, _, best_feat_cpu = best_candidate

        # Promote the first clean isolated-reference utterance of `beat_lang` into a `ref_continuation` anchor
        # so Beat 2..N of that language lock onto identical pitch register, spectral tilt, and speaking cadence.
        raw_dur_s = float(best_audio.size) / float(max(1, sample_rate))
        if (
            auto_lang_continuation
            and not beat_prompt_text
            and not used_dynamic_anchor
            and beat_lang not in lang_dynamic_caches
            and best_feat_cpu is not None
            and ref_only_prompt_cache is not None
            and hasattr(model.tts_model, "merge_prompt_cache")
            and 1.6 <= raw_dur_s <= 11.5
            and best_penalty <= 12.0
        ):
            lang_dynamic_caches[beat_lang] = model.tts_model.merge_prompt_cache(
                ref_only_prompt_cache,
                normalize_continuation_prompt_text(prompt),
                best_feat_cpu,
            )

        if bool(runtime_profile.get("trim_preroll_breath", False)):
            best_audio = trim_waveform_breath_edges(best_audio, sample_rate)
            best_ac = measure_waveform_acoustics(best_audio, sample_rate)

        if best_ac.get("f0_med") is not None and best_penalty <= 30.0:
            lang_accepted_medians.setdefault(beat_lang, []).append(float(best_ac["f0_med"]))
            lang_prev_stats[beat_lang] = best_ac
            if beat_lang not in lang_anchor_stats:
                lang_anchor_stats[beat_lang] = best_ac

        output = Path(beat["output"])
        output.parent.mkdir(parents=True, exist_ok=True)
        if abs(pitch_shift_ratio - 1.0) > 1e-4:
            raw_out = output.with_name(f".{output.stem}.raw{output.suffix}")
            sf.write(raw_out, best_audio, sample_rate)
            tempo = 1.0 / pitch_shift_ratio
            filt = f"asetrate={sample_rate}*{pitch_shift_ratio:.8f},aresample={sample_rate},atempo={tempo:.8f}"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(raw_out), "-af", filt, "-c:a", "pcm_s16le", str(output)],
                check=True,
            )
            raw_out.unlink(missing_ok=True)
        else:
            sf.write(output, best_audio, sample_rate)
        del best_audio, best_feat_cpu
        sync()
        print(
            json.dumps(
                {
                    "beat": beat["id"],
                    "lang": beat_lang,
                    "clone_mode": active_prompt_cache.get("mode", "reference"),
                    "status": "synthesized",
                    "sample_rate": sample_rate,
                    "f0_med": best_ac.get("f0_med"),
                    "f0_p98": best_ac.get("f0_p98"),
                    "spectral_tilt_db": best_ac.get("spectral_tilt_db"),
                    "active_rms_db": best_ac.get("active_rms_db"),
                    "attempts": attempts_used,
                    "rerolled": attempts_used > 1,
                    "f0_penalty": best_penalty,
                    "f0_guard_reasons": best_reasons,
                    "seconds": round(time.perf_counter() - started, 3),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
