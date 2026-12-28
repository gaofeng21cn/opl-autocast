#!/usr/bin/env python3
"""Minimal native VoxCPM2 (48 kHz, 25 steps) daemon sidecar worker for Cantonese (`yue`) & A/B audition.

Runs inside the isolated VoxCPM2 virtualenv (`~/ai/voxcpm-remote.retired-20261227/.venv/bin/python`)
and speaks the same JSON-lines daemon protocol as `tts_worker.py --daemon-worker`, so `tts_daemon.py`
can mutually-exclusively swap VRAM between `breeze_tts_2` (Mandarin) and `voxcpm_2` (Cantonese/audition).
Never calls `Path.resolve()` on `.venv/bin/python` symlinks.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import traceback
from typing import Any

import numpy as np

OUTPUT_SAMPLE_RATE = 48000


def _resolve_anchor_file(raw_path: str | None, runtime_root: Path | None) -> str:
    if not raw_path:
        return ""
    p = Path(raw_path)
    if p.is_file():
        return str(p)
    if runtime_root is not None:
        for cand in (runtime_root / "anchors" / p.name, runtime_root / p.name):
            if cand.is_file():
                return str(cand)
    return str(p)


def _upsample_to_48k(audio: np.ndarray, src_sr: int, dst_sr: int = OUTPUT_SAMPLE_RATE) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or arr.size == 0:
        return arr
    from math import gcd
    from scipy.signal import resample_poly

    g = gcd(int(dst_sr), int(src_sr))
    return resample_poly(arr, int(dst_sr) // g, int(src_sr) // g).astype(np.float32)


def _trim_waveform_breath_edges(
    audio: np.ndarray,
    sample_rate: int,
    *,
    pre_cushion_ms: int = 105,
    post_cushion_ms: int = 145,
    fade_in_ms: int = 12,
    fade_out_ms: int = 20,
) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return arr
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


def _estimate_median_f0_hz(audio: np.ndarray, sr: int) -> float | None:
    arr = np.asarray(audio, dtype=np.float64).reshape(-1)
    win = max(64, int(round(0.040 * sr)))
    hop = max(16, int(round(0.010 * sr)))
    if arr.size < win * 3:
        return None
    n_f = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(arr, shape=(n_f, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    p85 = float(np.percentile(rms, 85))
    act = frames[rms >= max(0.008, p85 * 0.22)]
    if act.shape[0] < 5:
        return None
    min_lag, max_lag = max(8, int(sr / 440.0)), min(win - 2, int(sr / 75.0))
    c = act - np.mean(act, axis=1, keepdims=True)
    n_fft = 1 << (2 * win - 1).bit_length()
    spec = np.fft.rfft(c, n=n_fft, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :win]
    ok = ac[:, 0] > 1e-9
    if not np.any(ok):
        return None
    sub = ac[ok, min_lag : max_lag + 1] / ac[ok, 0:1]
    idx = np.argmax(sub, axis=1)
    pk = sub[np.arange(sub.shape[0]), idx]
    good = pk >= 0.45
    if not np.any(good):
        return None
    f0s = float(sr) / np.maximum(1.0, (min_lag + idx[good]).astype(np.float64))
    f0s = f0s[(f0s >= 75.0) & (f0s <= 440.0)]
    return float(np.median(f0s)) if f0s.size >= 5 else None


_CJK_OR_FULLWIDTH_END_RE = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]$")


def normalize_continuation_prompt_text(prompt_text: str | None) -> str:
    """Strip prompt text and append trailing space for non-CJK continuation so words never glue."""
    val = (prompt_text or "").strip()
    if not val:
        return ""
    if _CJK_OR_FULLWIDTH_END_RE.search(val):
        return val
    return val + " "


def build_target_text(
    model_text: str,
    direction: str | None,
    prompt_text: str | None,
    *,
    disable_direction_prefix: bool = False,
) -> str:
    """Only attach VoxCPM2 parenthesized style instructions when prompt_text continuation is NOT active."""
    b_dir = (direction or "").strip()
    if b_dir and not disable_direction_prefix and not (prompt_text or "").strip():
        return f"({b_dir}){model_text}"
    return model_text


def _build_prompt_cache(model: Any, ref_wav: str, prompt_wav: str, prompt_text: str) -> Any:
    tm = model.tts_model
    if prompt_wav and prompt_text and Path(prompt_wav).is_file():
        try:
            return tm.build_prompt_cache(
                prompt_text=prompt_text,
                prompt_wav_path=str(prompt_wav),
                reference_wav_path=str(ref_wav or prompt_wav),
            )
        except TypeError:
            pass
        try:
            return tm.build_prompt_cache(
                prompt_text=prompt_text,
                prompt_wav_path=str(prompt_wav),
            )
        except TypeError:
            pass
    return tm.build_prompt_cache(reference_wav_path=str(ref_wav or prompt_wav))


def _synthesize_job(
    model: Any,
    torch_mod: Any,
    prompt_cache_map: dict[tuple[str, str, str], tuple[Any, float | None]],
    job: dict[str, Any],
    *,
    runtime_root: Path | None,
) -> dict[str, Any]:
    import soundfile as sf

    t0 = time.perf_counter()
    rt = dict(job.get("runtime_profile") or {})
    beats = list(job.get("beats") or [])
    default_steps = int(rt.get("inference_timesteps") or job.get("inference_timesteps") or 25)
    default_cfg = float(rt.get("cfg_value") or job.get("cfg_value") or 2.0)
    default_dir = str(job.get("direction") or "").strip()
    base_seed = int(job.get("seed") or 1601)
    best_of_n = max(1, min(3, int(rt.get("best_of_n") or 1)))
    src_sr = int(model.tts_model.sample_rate)

    job_ref = _resolve_anchor_file(job.get("reference") or job.get("prompt_wav_path"), runtime_root)
    job_pwav = _resolve_anchor_file(job.get("prompt_wav_path") or job_ref, runtime_root)
    job_ptxt = str(job.get("prompt_text") or "").strip()

    outputs: list[str] = []
    beat_events: list[dict[str, Any]] = []
    total_audio_s = 0.0

    for bi, beat in enumerate(beats):
        brt = {**rt, **(beat.get("runtime_profile") or {})}
        b_ref = _resolve_anchor_file(beat.get("reference") or job_ref, runtime_root)
        b_pwav = _resolve_anchor_file(beat.get("prompt_wav_path") or job_pwav or b_ref, runtime_root)
        b_ptxt = normalize_continuation_prompt_text(beat["prompt_text"] if "prompt_text" in beat else job_ptxt)
        if not b_ref or not Path(b_ref).is_file():
            raise FileNotFoundError(f"VoxCPM2 reference audio not found: {b_ref!r}")
        ck = (os.path.abspath(b_ref), os.path.abspath(b_pwav), b_ptxt)
        if ck not in prompt_cache_map:
            pc = _build_prompt_cache(model, b_ref, b_pwav, b_ptxt)
            ref_np, ref_sr = sf.read(b_ref, dtype="float32")
            if ref_np.ndim > 1:
                ref_np = ref_np.mean(axis=1)
            ref_f0 = _estimate_median_f0_hz(ref_np, int(ref_sr))
            if len(prompt_cache_map) >= 16:
                prompt_cache_map.pop(next(iter(prompt_cache_map)), None)
            prompt_cache_map[ck] = (pc, ref_f0)
        pc, ref_f0 = prompt_cache_map[ck]

        b_txt = str(beat.get("model_text") or beat.get("tts_text") or beat.get("text") or "").strip()
        b_dir = str(beat.get("direction") or default_dir).strip()
        target_text = build_target_text(
            b_txt,
            b_dir,
            b_ptxt,
            disable_direction_prefix=bool(brt.get("disable_direction_prefix", False)),
        )
        steps = int(brt.get("inference_timesteps") or default_steps)
        cfg = float(brt.get("cfg_value") or default_cfg)
        n_cand = max(1, min(3, int(brt.get("best_of_n") or best_of_n)))
        max_len = int(brt.get("max_len") or 3072)

        best_wav = None
        best_score = -1e9
        best_f0 = None
        for ci in range(n_cand):
            seed = base_seed + bi * 17 + ci * 97
            torch_mod.manual_seed(seed)
            np.random.seed(seed % (2**32 - 1))
            wav_t, _, _ = model.tts_model.generate_with_prompt_cache(
                target_text=target_text,
                prompt_cache=pc,
                cfg_value=cfg,
                inference_timesteps=steps,
                max_len=max_len,
                retry_badcase=bool(brt.get("retry_badcase", True)),
            )
            if torch_mod.cuda.is_available():
                torch_mod.cuda.synchronize()
            arr = wav_t.squeeze(0).detach().float().cpu().numpy().reshape(-1)
            del wav_t
            arr = _trim_waveform_breath_edges(arr, src_sr)
            if src_sr != OUTPUT_SAMPLE_RATE:
                arr = _upsample_to_48k(arr, src_sr, OUTPUT_SAMPLE_RATE)
            f0_med = _estimate_median_f0_hz(arr, OUTPUT_SAMPLE_RATE)
            score = 0.0
            if ref_f0 and f0_med and ref_f0 > 0 and f0_med > 0:
                score -= abs(12.0 * math.log2(f0_med / ref_f0))
            pk = float(np.max(np.abs(arr))) if arr.size else 0.0
            if pk >= 0.999:
                score -= 5.0
            if arr.size < int(OUTPUT_SAMPLE_RATE * 0.25):
                score -= 10.0
            if score > best_score:
                best_score = score
                best_wav = arr
                best_f0 = f0_med

        assert best_wav is not None
        out_p = Path(str(beat["output"]))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        pk = float(np.max(np.abs(best_wav))) if best_wav.size else 0.0
        if pk > 0.98:
            best_wav = best_wav * (0.95 / pk)
        sf.write(str(out_p), np.clip(best_wav, -1.0, 1.0), OUTPUT_SAMPLE_RATE, subtype="PCM_16")
        dur_s = round(best_wav.size / float(OUTPUT_SAMPLE_RATE), 3)
        total_audio_s += dur_s
        outputs.append(str(out_p))
        spoken_chars = len(re.sub(r"[\s，。！？；：、,.!?;:\"'“”‘’（）()—…\-]", "", b_txt))
        beat_events.append({
            "id": str(beat.get("id") or f"B{bi+1:02d}"),
            "key": str(beat.get("key") or ""),
            "duration_seconds": dur_s,
            "spoken_chars": spoken_chars,
            "effective_cps": round(spoken_chars / max(0.05, dur_s), 2),
            "f0_med_hz": round(float(best_f0), 1) if best_f0 else None,
            "inference_timesteps": steps,
            "cfg_value": cfg,
        })

    wall_s = round(time.perf_counter() - t0, 3)
    return {
        "ok": True,
        "tts_backend": "voxcpm_2",
        "voice_engine": "3.0.0",
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "inference_timesteps": default_steps,
        "cfg_value": default_cfg,
        "outputs": outputs,
        "beats": beat_events,
        "wall_seconds": wall_s,
        "total_audio_seconds": round(total_audio_s, 3),
        "rtf": round(wall_s / max(0.01, total_audio_s), 3) if total_audio_s > 0 else 0.0,
    }


def _run_daemon_worker_loop(model_root: str, device: str) -> None:
    def send(obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    import torch
    from voxcpm import VoxCPM

    t0 = time.perf_counter()
    eff_dev = "cuda" if device == "auto" and torch.cuda.is_available() else device
    model = VoxCPM.from_pretrained(str(model_root), load_denoiser=False, optimize=False, device=eff_dev)
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    load_s = round(time.perf_counter() - t0, 2)
    prompt_cache_map: dict[tuple[str, str, str], tuple[Any, float | None]] = {}

    send({
        "event": "ready",
        "pid": os.getpid(),
        "tts_backend": "voxcpm_2",
        "device": eff_dev,
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "model_sample_rate": int(model.tts_model.sample_rate),
        "load_seconds": load_s,
    })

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
        rid = req.get("req_id")
        if cmd == "shutdown":
            send({"event": "bye", "req_id": rid})
            break
        if cmd == "ping":
            send({"event": "pong", "req_id": rid, "pid": os.getpid(), "tts_backend": "voxcpm_2"})
            continue
        if cmd == "synthesize":
            try:
                job = req.get("job") or {}
                rt_root = Path(job["runtime_root"]) if job.get("runtime_root") else None
                receipt = _synthesize_job(model, torch, prompt_cache_map, job, runtime_root=rt_root)
                send({"event": "done", "req_id": rid, "receipt": receipt})
            except Exception as exc:
                send({
                    "event": "done",
                    "req_id": rid,
                    "receipt": {
                        "ok": False,
                        "tts_backend": "voxcpm_2",
                        "error": repr(exc),
                        "traceback": traceback.format_exc()[-1200:],
                    },
                })
        else:
            send({"event": "error", "req_id": rid, "error": f"unknown_cmd: {cmd}"})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--daemon-worker", action="store_true")
    ap.add_argument("--model-root", required=True)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--job", help="Optional standalone one-shot JSON job path")
    args = ap.parse_args()
    if args.daemon_worker:
        _run_daemon_worker_loop(args.model_root, args.device)
        return
    if args.job:
        import torch
        from voxcpm import VoxCPM

        job = json.loads(Path(args.job).read_text(encoding="utf-8"))
        eff_dev = "cuda" if args.device == "auto" and torch.cuda.is_available() else args.device
        model = VoxCPM.from_pretrained(str(args.model_root), load_denoiser=False, optimize=False, device=eff_dev)
        rt_root = Path(job["runtime_root"]) if job.get("runtime_root") else None
        receipt = _synthesize_job(model, torch, {}, job, runtime_root=rt_root)
        print(json.dumps(receipt, ensure_ascii=False))
        return
    ap.error("Pass --daemon-worker or --job <path>")


if __name__ == "__main__":
    main()
