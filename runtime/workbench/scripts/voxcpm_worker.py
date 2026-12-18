#!/usr/bin/env python3
"""Load VoxCPM2 once and synthesize a private local narration job."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import time
from pathlib import Path

import numpy as np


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


def resolve_f0_guard_limits(ref_f0_med: float | None, runtime_profile: dict) -> dict[str, float | int]:
    """Compute speaker-anchored F0 guard limits from reference pitch and runtime overrides."""
    anchor = float(ref_f0_med) if (ref_f0_med and ref_f0_med > 0) else 185.0
    return {
        "max_median_hz": float(runtime_profile.get("f0_max_median_hz", min(232.0, round(anchor * 1.24, 1)))),
        "min_median_hz": float(runtime_profile.get("f0_min_median_hz", max(125.0, round(anchor * 0.80, 1)))),
        "max_p98_hz": float(runtime_profile.get("f0_max_p98_hz", min(290.0, round(anchor * 1.56, 1)))),
        "max_jump_semitones": float(runtime_profile.get("f0_max_beat_jump_semitones", 3.0)),
        "max_retries": max(0, int(runtime_profile.get("f0_max_retries", 3))),
    }


def score_f0_guard(
    stats: dict[str, float | int | None],
    anchor_med: float | None,
    limits: dict[str, float | int],
) -> tuple[float, list[str]]:
    """Return (penalty, reasons). Zero penalty means the synthesized take stays comfortably in-range."""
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
    return round(penalty, 3), reasons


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
    prompt_text = (job.get("prompt_text") or "").strip()
    prompt_wav = job.get("prompt_wav_path") or (reference if prompt_text else None)
    direction = (job.get("direction") or "").strip() or (
        "Professional medical education narration, clear and composed."
    )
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
    ref_stats = measure_waveform_f0(ref_audio, int(ref_sr))
    ref_f0_med = ref_stats.get("f0_med")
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
    else:
        prompt_cache = model.tts_model.build_prompt_cache(reference_wav_path=reference)
    sync()
    print(
        json.dumps(
            {
                "status": "model_and_reference_ready",
                "reference_encodings": 1,
                "clone_mode": prompt_cache.get("mode", "reference"),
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
    accepted_medians: list[float] = []
    max_attempts = 1 + (int(f0_limits["max_retries"]) if f0_guard_enabled else 0)

    for beat in job["beats"]:
        started = time.perf_counter()
        model_text = beat.get("model_text", beat.get("text", ""))
        prompt = build_target_text(model_text, direction, prompt_text)
        anchor_med = float(np.median(accepted_medians)) if accepted_medians else ref_f0_med

        best_candidate: tuple[float, np.ndarray, dict, list[str], int] | None = None
        attempts_used = 0
        for attempt in range(max_attempts):
            attempts_used = attempt + 1
            attempt_seed = seed + attempt * 997
            attempt_settings = dict(settings)
            if attempt >= 1:
                attempt_settings["cfg_value"] = round(
                    max(1.55, float(settings["cfg_value"]) - 0.15 * attempt), 3
                )
            torch.manual_seed(attempt_seed)
            np.random.seed(attempt_seed)
            sync()
            wav, _, _ = model.tts_model.generate_with_prompt_cache(
                target_text=prompt, prompt_cache=prompt_cache, **attempt_settings
            )
            audio = wav.squeeze(0).cpu().numpy()
            del wav
            if not audio.size or not np.isfinite(audio).all() or np.max(np.abs(audio)) < 1e-6:
                raise ValueError(f"Invalid waveform for {beat['id']}")

            f0_stats = measure_waveform_f0(audio, sample_rate)
            penalty, reasons = (
                score_f0_guard(f0_stats, anchor_med, f0_limits)
                if f0_guard_enabled
                else (0.0, [])
            )
            if best_candidate is None or penalty < best_candidate[0]:
                best_candidate = (penalty, audio, f0_stats, reasons, attempts_used)
            if penalty == 0.0:
                break

        assert best_candidate is not None
        best_penalty, best_audio, best_f0, best_reasons, _ = best_candidate
        if best_f0.get("f0_med") is not None:
            accepted_medians.append(float(best_f0["f0_med"]))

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
        del best_audio
        sync()
        print(
            json.dumps(
                {
                    "beat": beat["id"],
                    "status": "synthesized",
                    "sample_rate": sample_rate,
                    "f0_med": best_f0.get("f0_med"),
                    "f0_p98": best_f0.get("f0_p98"),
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
