#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fixed SSOT A/B benchmark harness for VoxCPM2 `TTSBackend` implementations.

Measures:
- `load_seconds`, `warmup_seconds`, `synthesis_seconds`, `total_audio_seconds`, `rtf`
- `peak_mem_mib` (CUDA via `nvidia-smi` / `torch.cuda.max_memory_allocated`, MLX via `mx.get_peak_memory` + RSS)
- 4D `score_f0_guard` metrics (`max_f0_penalty`, `mean_f0_penalty`, `zero_penalty_ratio`,
  `max_adj_f0_jump_st`, `max_adj_tilt_jump_db`, `max_adj_timbre_dist`, `rerolled_count`, `total_attempts`)
- Waveform validity (`all_finite_non_silent`, `sample_rate`)
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
import json
import math
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time
from typing import Any

import numpy as np
import soundfile as sf

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import tts_backends as _tb
import voxcpm_worker as _vw

BENCHMARK_BEATS_20: tuple[str, ...] = (
    "很多人以为痛风只是吃海鲜引起的，其实体内嘌呤代谢才是真正的主因。",
    "当血尿酸浓度长期超过四百二十微摩尔每升，尿酸盐结晶就会悄悄沉积在关节滑膜。",
    "幽门螺杆菌能在强酸胃液中生存，靠的是它分泌的尿素酶不断中和周围氢离子。",
    "胃食管反流并不只是烧心，夜间干咳和晨起咽喉异物感同样是常见的临床信号。",
    "心脏的窦房结每分钟发出六十到一百次电脉冲，像精密节拍器一样驱动全身血液循环。",
    "低密度脂蛋白胆固醇穿过受损的血管内皮后，被巨噬细胞吞噬并逐步形成动脉粥样硬化斑块。",
    "糖化血红蛋白反映的是过去两到三个月的平均血糖水平，而不是某一次餐后的短暂波动。",
    "甲状腺功能减退会导致基础代谢率下降，患者常出现怕冷、乏力与体重轻度增加。",
    "在临床诊断中，阿司匹林通过不可逆抑制环氧合酶一，减少血小板聚集与血栓形成。",
    "如果长期熬夜打乱昼夜节律，皮质醇分泌曲线就会偏移，连带着胰岛素敏感性也会下降。",
    "骨质疏松早期往往没有明显疼痛，直到椎体压缩性骨折发生时才被首次发现。",
    "慢性肾脏病患者的肾小球滤过率会逐年缓降，控制血压与尿蛋白是延缓进展的关键。",
    "支气管哮喘的核心病理机制是气道慢性嗜酸性粒细胞炎症与可逆性气流受限。",
    "抗生素只对细菌感染有效，面对流感病毒或普通鼻病毒感冒时滥用反而增加耐药风险。",
    "人体肝脏拥有惊人的再生能力，但长期脂肪浸润与炎症纤维化仍可能演变为肝硬化。",
    "睡眠呼吸暂停综合征不仅影响白天精力，还会通过反复低氧加重高血压和心律失常。",
    "膳食纤维在结肠中被肠道菌群发酵成短链脂肪酸，为肠上皮细胞提供重要能量来源。",
    "视网膜黄斑区的叶黄素与玉米黄质能够吸收部分高能蓝光，减轻感光细胞的氧化应激。",
    "剧烈运动后肌肉酸痛多属于延迟性微损伤，并不只是大家口中常说的乳酸堆积。",
    "理解疾病机制从来不是为了制造焦虑，而是帮我们在日常生活中做出更理性的健康选择。",
)


def _peak_rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux reports KiB
    if sys.platform == "darwin":
        return float(rss) / (1024.0 * 1024.0)
    return float(rss) / 1024.0


def _query_gpu_used_mib() -> float | None:
    try:
        cp = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if cp.returncode == 0 and cp.stdout.strip():
            first = cp.stdout.strip().splitlines()[0].strip()
            return float(first)
    except Exception:
        pass
    return None


def _measure_peak_mem_mib(device: str, backend_id: str, cuda_before_mib: float | None) -> dict[str, Any]:
    out: dict[str, Any] = {"rss_peak_mib": round(_peak_rss_mib(), 1)}
    if backend_id == "mlx":
        try:
            import mlx.core as mx  # type: ignore

            if hasattr(mx, "get_peak_memory"):
                out["mlx_peak_mib"] = round(float(mx.get_peak_memory()) / (1024.0 * 1024.0), 1)
                out["peak_mem_mib"] = out["mlx_peak_mib"]
                return out
        except Exception:
            pass
    if device.startswith("cuda"):
        gpu_now = _query_gpu_used_mib()
        if gpu_now is not None:
            out["gpu_used_total_mib"] = round(gpu_now, 1)
            if cuda_before_mib is not None:
                out["gpu_delta_mib"] = round(max(0.0, gpu_now - cuda_before_mib), 1)
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                out["torch_cuda_peak_mib"] = round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 1)
        except Exception:
            pass
        out["peak_mem_mib"] = out.get("gpu_delta_mib") or out.get("torch_cuda_peak_mib") or out["rss_peak_mib"]
        return out
    out["peak_mem_mib"] = out["rss_peak_mib"]
    return out


def _compute_adjacent_continuity(beat_events: list[dict[str, Any]], outputs: list[str]) -> dict[str, float]:
    max_f0_st = 0.0
    max_tilt_db = 0.0
    max_timbre = 0.0
    prev_ac: dict[str, Any] | None = None
    for idx, wav_path in enumerate(outputs):
        audio, sr = sf.read(wav_path, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        ac = _vw.measure_waveform_acoustics(audio, int(sr))
        if prev_ac is not None:
            f0_prev = prev_ac.get("f0_med")
            f0_cur = ac.get("f0_med")
            if f0_prev and f0_cur and f0_prev > 0 and f0_cur > 0:
                jump = abs(12.0 * math.log2(float(f0_cur) / float(f0_prev)))
                max_f0_st = max(max_f0_st, jump)
            t_prev = prev_ac.get("spectral_tilt_db")
            t_cur = ac.get("spectral_tilt_db")
            if t_prev is not None and t_cur is not None:
                max_tilt_db = max(max_tilt_db, abs(float(t_cur) - float(t_prev)))
            dist = _vw._timbre_distance(prev_ac.get("timbre_vec"), ac.get("timbre_vec"))
            if dist is not None:
                max_timbre = max(max_timbre, float(dist))
        prev_ac = ac
    return {
        "max_adj_f0_jump_st": round(max_f0_st, 3),
        "max_adj_tilt_jump_db": round(max_tilt_db, 3),
        "max_adj_timbre_dist": round(max_timbre, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--backend", choices=_tb.VALID_TTS_BACKENDS, required=True)
    ap.add_argument("--model-root", type=str, required=True)
    ap.add_argument("--device", type=str, default=("mps" if sys.platform == "darwin" else "cuda"))
    ap.add_argument("--reference", type=str, required=True)
    ap.add_argument("--prompt-wav", type=str, default=None)
    ap.add_argument("--prompt-text", type=str, default="")
    ap.add_argument("--num-beats", type=int, default=10)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--optimize", type=int, default=1)
    ap.add_argument("--inference-timesteps", type=int, default=10)
    ap.add_argument("--f0-max-retries", type=int, default=4)
    ap.add_argument("--seed", type=int, default=1601)
    ap.add_argument("--out-json", type=Path, required=True)
    args = ap.parse_args()

    n_beats = max(1, min(len(BENCHMARK_BEATS_20), int(args.num_beats)))
    texts = list(BENCHMARK_BEATS_20[:n_beats])
    cuda_before = _query_gpu_used_mib() if args.device.startswith("cuda") else None

    if args.device.startswith("cuda"):
        os.environ.setdefault("TORCHINDUCTOR_COMPILE_THREADS", "1")
        if _vw._is_wsl2_dxg():
            os.environ.setdefault("TORCHINDUCTOR_CUDAGRAPHS", "0")

    rt_profile: dict[str, Any] = {
        "normalize": False,
        "f0_guard": True,
        "f0_max_retries": int(args.f0_max_retries),
        "inference_timesteps": int(args.inference_timesteps),
        "cfg_value": 2.0,
        "optimize": bool(args.optimize and args.device.startswith("cuda")),
        "auto_lang_continuation": True,
        "trim_preroll_breath": True,
    }

    t_load = time.perf_counter()
    backend, use_opt, load_s, fallback_reason = _vw._load_backend_for_job(
        args.model_root,
        rt_profile,
        args.device,
        n_beats,
        requested_backend=args.backend,
    )
    load_wall_s = time.perf_counter() - t_load

    lru: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
    try:
        with tempfile.TemporaryDirectory(prefix="opl_tts_bench_") as td:
            tdir = Path(td)
            warmup_s = 0.0
            if args.warmup > 0:
                t_w = time.perf_counter()
                warm_job: dict[str, Any] = {
                    "model_root": args.model_root,
                    "reference": args.reference,
                    "language": "zh",
                    "seed": int(args.seed),
                    "runtime_profile": dict(rt_profile, f0_guard=False, f0_max_retries=0),
                    "beats": [
                        {
                            "id": f"warm_{i}",
                            "text": "这是一句预热测试文本，用于消除首次编译和缓存开销。",
                            "output": str(tdir / f"warm_{i}.wav"),
                        }
                        for i in range(args.warmup)
                    ],
                }
                if args.prompt_wav and args.prompt_text.strip():
                    warm_job["prompt_wav_path"] = args.prompt_wav
                    warm_job["prompt_text"] = args.prompt_text.strip()
                _vw.synthesize_job_with_model(
                    backend,
                    warm_job,
                    device=args.device,
                    prompt_cache_lru=lru,
                    emit_fn=None,
                    load_seconds=0.0,
                    optimized=use_opt,
                )
                warmup_s = time.perf_counter() - t_w

            bench_job: dict[str, Any] = {
                "model_root": args.model_root,
                "reference": args.reference,
                "language": "zh",
                "seed": int(args.seed),
                "runtime_profile": rt_profile,
                "beats": [
                    {
                        "id": f"b_{i:02d}",
                        "text": txt,
                        "output": str(tdir / f"b_{i:02d}.wav"),
                    }
                    for i, txt in enumerate(texts)
                ],
            }
            if args.prompt_wav and args.prompt_text.strip():
                bench_job["prompt_wav_path"] = args.prompt_wav
                bench_job["prompt_text"] = args.prompt_text.strip()

            receipt = _vw.synthesize_job_with_model(
                backend,
                bench_job,
                device=args.device,
                prompt_cache_lru=lru,
                emit_fn=None,
                load_seconds=0.0,
                optimized=use_opt,
            )

            beat_evts = receipt.get("beats") or []
            outputs = receipt.get("outputs") or []
            all_valid = len(outputs) == n_beats
            for wp in outputs:
                arr, _sr = sf.read(wp, dtype="float32")
                if not arr.size or not np.isfinite(arr).all() or float(np.max(np.abs(arr))) < 1e-5:
                    all_valid = False
                    break

            penalties = [float(b.get("f0_penalty") or 0.0) for b in beat_evts]
            adj = _compute_adjacent_continuity(beat_evts, outputs)
            mem = _measure_peak_mem_mib(args.device, backend.backend_id, cuda_before)

            report: dict[str, Any] = {
                "ok": bool(receipt.get("ok") and all_valid),
                "requested_backend": args.backend,
                "backend_id": backend.backend_id,
                "backend_fallback_reason": fallback_reason,
                "model_root": os.environ.get("OPL_MLX_MODEL_ROOT") or args.model_root,
                "device": args.device,
                "optimize": bool(use_opt),
                "sample_rate": int(backend.sample_rate),
                "num_beats": n_beats,
                "load_seconds": round(load_wall_s, 3),
                "warmup_seconds": round(warmup_s, 3),
                "synthesis_seconds": receipt.get("synthesis_seconds"),
                "total_audio_seconds": receipt.get("total_audio_seconds"),
                "rtf": receipt.get("rtf"),
                "total_attempts": receipt.get("total_attempts"),
                "rerolled_count": receipt.get("rerolled_count"),
                "max_f0_penalty": round(max(penalties) if penalties else 0.0, 3),
                "mean_f0_penalty": round(sum(penalties) / max(1, len(penalties)), 3),
                "zero_penalty_ratio": round(sum(1 for p in penalties if p == 0.0) / max(1, len(penalties)), 3),
                "all_finite_non_silent": all_valid,
                **adj,
                **mem,
                "env_overrides": {
                    k: os.environ.get(k)
                    for k in (
                        "OPL_MLX_MODEL_ROOT",
                        "OPL_MLX_COMPILE",
                        "OPL_NANOVLLM_GPU_MEM_UTIL",
                        "OPL_NANOVLLM_ENFORCE_EAGER",
                        "OPL_NANOVLLM_MAX_NUM_SEQS",
                        "OPL_NANOVLLM_MAX_BATCHED_TOKENS",
                    )
                    if os.environ.get(k) is not None
                },
            }
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 2
    finally:
        if hasattr(backend, "close"):
            backend.close()


if __name__ == "__main__":
    raise SystemExit(main())
