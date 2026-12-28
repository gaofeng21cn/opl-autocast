#!/usr/bin/env python3
"""Persistent `--daemon-worker` plugin for Chatterbox Multilingual TTS (`48 kHz PCM_16`).

Runs strictly offline (`HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1`) inside an isolated
Chatterbox virtualenv (`~/ai/breeze-polyglot-eval/.venv-chatterbox/bin/python`) and speaks
the unified JSON-lines protocol (`ready` / `synthesize` / `done` / `ping` / `shutdown`)
so `tts_daemon.py` (`:18940`) can hot-swap VRAM across Breeze TTS 2, full-blooded VoxCPM2,
and Chatterbox Multilingual without dependency conflicts.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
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


def _normalize_lang_id(raw_lang: str | None) -> str:
    val = str(raw_lang or "en").strip().lower().replace("_", "-")
    primary = val.split("-")[0]
    return primary or "en"


def _synthesize_job(
    mod: Any,
    torch_mod: Any,
    job: dict[str, Any],
    *,
    runtime_root: Path | None,
) -> dict[str, Any]:
    import soundfile as sf

    t0 = time.perf_counter()
    beats = list(job.get("beats") or [])
    job_ref = _resolve_anchor_file(job.get("reference") or job.get("prompt_wav_path"), runtime_root)
    job_lang = _normalize_lang_id(job.get("language"))
    base_seed = int(job.get("seed") or 2026)
    src_sr = int(mod.sr)

    outputs: list[str] = []
    beat_events: list[dict[str, Any]] = []
    total_audio_s = 0.0

    for bi, beat in enumerate(beats):
        b_ref = _resolve_anchor_file(beat.get("reference") or beat.get("prompt_wav_path") or job_ref, runtime_root)
        if not b_ref or not Path(b_ref).is_file():
            raise FileNotFoundError(f"Chatterbox reference audio not found: {b_ref!r}")
        b_txt = str(beat.get("model_text") or beat.get("tts_text") or beat.get("text") or "").strip()
        b_lang = _normalize_lang_id(beat.get("lang") or beat.get("language") or job_lang)
        seed = int(beat.get("seed") or (base_seed + bi * 17))
        torch_mod.manual_seed(seed)
        np.random.seed(seed % (2**32 - 1))

        wav_t = mod.generate(b_txt, language_id=b_lang, audio_prompt_path=b_ref)
        if torch_mod.cuda.is_available():
            torch_mod.cuda.synchronize()
        arr = wav_t.detach().float().cpu().numpy().reshape(-1)
        del wav_t
        arr = _trim_waveform_breath_edges(arr, src_sr)
        if src_sr != OUTPUT_SAMPLE_RATE:
            arr = _upsample_to_48k(arr, src_sr, OUTPUT_SAMPLE_RATE)
        pk = float(np.max(np.abs(arr))) if arr.size else 0.0
        if pk > 0.98:
            arr = arr * (0.95 / pk)
        out_p = Path(str(beat["output"]))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_p), np.clip(arr, -1.0, 1.0), OUTPUT_SAMPLE_RATE, subtype="PCM_16")
        dur_s = round(arr.size / float(OUTPUT_SAMPLE_RATE), 3)
        total_audio_s += dur_s
        outputs.append(str(out_p))
        beat_events.append({
            "beat": str(beat.get("id") or f"B{bi + 1:02d}"),
            "id": str(beat.get("id") or f"B{bi + 1:02d}"),
            "key": str(beat.get("key") or ""),
            "lang": b_lang,
            "duration_seconds": dur_s,
            "sample_rate": OUTPUT_SAMPLE_RATE,
            "tts_backend": "chatterbox",
            "engine_plugin": "chatterbox",
        })

    wall_s = round(time.perf_counter() - t0, 3)
    return {
        "ok": True,
        "tts_backend": "chatterbox",
        "engine_plugin": "chatterbox",
        "engine_backend": "chatterbox_mtl",
        "voice_engine": "3.0.0",
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "outputs": outputs,
        "beats": beat_events,
        "wall_seconds": wall_s,
        "total_audio_seconds": round(total_audio_s, 3),
        "rtf": round(wall_s / max(0.01, total_audio_s), 3) if total_audio_s > 0 else 0.0,
    }


def _run_daemon_worker_loop(device: str) -> None:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    proto_out = sys.stdout
    sys.stdout = sys.stderr

    def send(obj: dict[str, Any]) -> None:
        proto_out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proto_out.flush()

    import torch
    import perth

    if getattr(perth, "PerthImplicitWatermarker", None) is None:
        class _NoWatermark:
            def apply_watermark(self, wav: Any, sample_rate: int = 24000) -> Any:
                return wav

        perth.PerthImplicitWatermarker = _NoWatermark

    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    t0 = time.perf_counter()
    mod = ChatterboxMultilingualTTS.from_pretrained(device=device)
    load_s = round(time.perf_counter() - t0, 3)
    send({
        "event": "ready",
        "pid": os.getpid(),
        "device": device,
        "tts_backend": "chatterbox",
        "engine_plugin": "chatterbox",
        "engine_backend": "chatterbox_mtl",
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "source_sample_rate": int(mod.sr),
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
        req_id = req.get("req_id")
        if cmd == "shutdown":
            send({"event": "bye", "req_id": req_id})
            break
        if cmd == "ping":
            send({"event": "pong", "req_id": req_id, "pid": os.getpid(), "tts_backend": "chatterbox"})
            continue
        if cmd == "synthesize":
            job = dict(req.get("job") or {})
            rt_raw = str(job.get("runtime_root") or "").strip()
            rt_path = Path(rt_raw) if rt_raw else None
            try:
                receipt = _synthesize_job(mod, torch, job, runtime_root=rt_path)
                send({"event": "done", "req_id": req_id, "receipt": receipt})
            except Exception as exc:
                send({
                    "event": "done",
                    "req_id": req_id,
                    "receipt": {"ok": False, "error": repr(exc), "traceback": traceback.format_exc()[-1500:]},
                })
        else:
            send({"event": "error", "req_id": req_id, "error": f"unknown_cmd: {cmd}"})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--daemon-worker", action="store_true")
    ap.add_argument("--model-root", type=str, default="")
    ap.add_argument("--device", type=str, default="cuda")
    args = ap.parse_args()
    if not args.daemon_worker:
        raise SystemExit("--daemon-worker is required")
    _run_daemon_worker_loop(args.device)


if __name__ == "__main__":
    main()
