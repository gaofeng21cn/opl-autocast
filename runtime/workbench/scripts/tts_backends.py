#!/usr/bin/env python3
"""Pluggable `TTSBackend` adapter layer & intra-batch parallel candidate `f0_max_retries` selector.

Supported backends (`--backend` / `OPL_TTS_BACKEND`):
- `pytorch_legacy`: Native PyTorch/Triton VoxCPM2 (`VoxCPM.from_pretrained`) safety baseline on CUDA & MPS.
- `nano_vllm`     : PagedAttention + Continuous Batching (`nano_vllm_voxcpm` / `nano_vllm`, `tensor_parallel_size=1`).
- `mlx`           : Native Apple Silicon Metal unified-memory INT8/FP16 (`mlx_audio` / `mlx`).
- `vllm_omni`     : Multi-modal Continuous Batching (`vllm` Omni `/v1/audio/speech` or in-process engine).

All backends share the identical 4D/5D `score_f0_guard` gate (F0 jump <= 1.9st, spectral tilt <= 3.8 dB,
16-band timbre <= 0.32, speaking rate continuity) and automatically degrade safely to `pytorch_legacy`
with truthful `backend_fallback_reason` telemetry when optional community wheels are not installed.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Protocol

try:
    import numpy as np  # type: ignore
except ModuleNotFoundError:
    np = None  # type: ignore

VALID_TTS_BACKENDS: tuple[str, ...] = ("auto", "pytorch_legacy", "nano_vllm", "mlx", "vllm_omni")


def probe_tts_backends(python_exe: str | Path | None = None) -> dict[str, Any]:
    """Truthfully detect installed optional TTS backend wheels in the target Python runtime."""
    if python_exe and Path(python_exe).resolve() != Path(sys.executable).resolve():
        import json
        import subprocess

        code = (
            "import importlib.util as u, json, sys; "
            "mods=['torch','voxcpm','triton','nano_vllm','nano_vllm_voxcpm','vllm','flash_attn','mlx','mlx_audio']; "
            "print(json.dumps({m: bool(u.find_spec(m)) for m in mods}))"
        )
        try:
            cp = subprocess.run([str(python_exe), "-c", code], capture_output=True, text=True, timeout=10, check=False)
            specs = json.loads(cp.stdout.strip()) if cp.returncode == 0 and cp.stdout.strip() else {}
        except Exception:
            specs = {}
    else:
        specs = {
            m: bool(importlib.util.find_spec(m))
            for m in ("torch", "voxcpm", "triton", "nano_vllm", "nano_vllm_voxcpm", "vllm", "flash_attn", "mlx", "mlx_audio")
        }

    pytorch_ok = bool(specs.get("torch") and specs.get("voxcpm"))
    nano_vllm_ok = bool((specs.get("nano_vllm_voxcpm") or specs.get("nano_vllm")) and specs.get("flash_attn"))
    mlx_ok = bool(sys.platform == "darwin" and specs.get("mlx") and specs.get("mlx_audio"))
    vllm_omni_ok = bool(specs.get("vllm") or os.environ.get("OPL_VLLM_OMNI_URL", "").strip())

    available = []
    if pytorch_ok:
        available.append("pytorch_legacy")
    if nano_vllm_ok:
        available.append("nano_vllm")
    if mlx_ok:
        available.append("mlx")
    if vllm_omni_ok:
        available.append("vllm_omni")

    return {
        "available_backends": available,
        "modules_detected": specs,
        "capabilities": {
            "pytorch_legacy": {"ready": pytorch_ok, "triton": bool(specs.get("triton"))},
            "nano_vllm": {
                "ready": nano_vllm_ok,
                "missing_wheels": [w for w in ("nano_vllm_voxcpm", "flash_attn") if not specs.get(w)],
            },
            "mlx": {
                "ready": mlx_ok,
                "missing_wheels": [w for w in ("mlx", "mlx_audio") if not specs.get(w)] if sys.platform == "darwin" else ["darwin_only"],
            },
            "vllm_omni": {
                "ready": vllm_omni_ok,
                "missing_wheels": [] if vllm_omni_ok else ["vllm"],
            },
        },
    }


def resolve_effective_tts_backend(
    requested: str | None,
    *,
    device: str,
    probe: dict[str, Any] | None = None,
) -> tuple[str, str, str | None]:
    """Return `(requested_norm, effective_backend, fallback_reason)` without crashing on missing optional wheels."""
    req = (requested or os.environ.get("OPL_TTS_BACKEND") or "auto").strip().lower()
    if req not in VALID_TTS_BACKENDS:
        req = "auto"
    pr = probe or probe_tts_backends()
    avail = set(pr.get("available_backends") or [])

    if req == "auto":
        if device == "mps" and "mlx" in avail:
            return ("auto", "mlx", None)
        if device.startswith("cuda") and "nano_vllm" in avail:
            return ("auto", "nano_vllm", None)
        return ("auto", "pytorch_legacy", None)

    if req in avail:
        return (req, req, None)

    caps = (pr.get("capabilities") or {}).get(req) or {}
    missing = ",".join(caps.get("missing_wheels") or [req])
    return (req, "pytorch_legacy", f"requested_backend_{req}_unavailable(missing={missing})->degraded_to_pytorch_legacy")


class TTSBackend(Protocol):
    """Unified pluggable TTS inference backend interface."""

    backend_id: str
    sample_rate: int
    optimized: bool
    load_seconds: float

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]: ...

    def merge_prompt_cache(
        self,
        base_cache: dict[str, Any],
        prompt_text: str,
        pred_feat_cpu: Any,
    ) -> dict[str, Any] | None: ...

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[np.ndarray, Any]]: ...


class PyTorchLegacyTTSBackend:
    """Production PyTorch/Triton VoxCPM2 backend with intra-batch candidate `f0_max_retries` support."""

    backend_id = "pytorch_legacy"

    def __init__(self, model: Any, *, device: str, optimized: bool, load_seconds: float) -> None:
        self.model = model
        self.device = device
        self.optimized = optimized
        self.load_seconds = load_seconds
        self.sample_rate = int(model.tts_model.sample_rate)

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if prompt_text:
            kwargs["prompt_text"] = prompt_text
        if prompt_wav_path:
            kwargs["prompt_wav_path"] = prompt_wav_path
        if reference_wav_path:
            kwargs["reference_wav_path"] = reference_wav_path
        return self.model.tts_model.build_prompt_cache(**kwargs)

    def merge_prompt_cache(
        self,
        base_cache: dict[str, Any],
        prompt_text: str,
        pred_feat_cpu: Any,
    ) -> dict[str, Any] | None:
        if hasattr(self.model.tts_model, "merge_prompt_cache") and pred_feat_cpu is not None:
            return self.model.tts_model.merge_prompt_cache(base_cache, prompt_text, pred_feat_cpu)
        return None

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[np.ndarray, Any]]:
        import torch

        results: list[tuple[np.ndarray, Any]] = []
        tts_m = self.model.tts_model
        # If underlying model exposes native batched prompt-cache generation, invoke once for all K candidates
        if len(candidate_seeds) > 1 and hasattr(tts_m, "generate_batch_with_prompt_cache"):
            batch_out = tts_m.generate_batch_with_prompt_cache(
                target_texts=[target_text] * len(candidate_seeds),
                prompt_cache=prompt_cache,
                seeds=candidate_seeds,
                cfg_values=candidate_cfgs,
                **{k: v for k, v in base_settings.items() if k != "cfg_value"},
            )
            for wav, pred_feat in batch_out:
                audio = wav.squeeze(0).detach().cpu().numpy()
                feat_cpu = pred_feat.detach().cpu() if pred_feat is not None else None
                results.append((audio, feat_cpu))
            return results

        with torch.inference_mode():
            for seed_val, cfg_val in zip(candidate_seeds, candidate_cfgs):
                call_settings = dict(base_settings)
                call_settings["cfg_value"] = cfg_val
                torch.manual_seed(int(seed_val))
                np.random.seed(int(seed_val) & 0x7FFFFFFF)
                if self.device.startswith("cuda") and hasattr(torch, "compiler") and hasattr(torch.compiler, "cudagraph_mark_step_begin"):
                    try:
                        torch.compiler.cudagraph_mark_step_begin()
                    except Exception:
                        pass
                wav, _, pred_feat = tts_m.generate_with_prompt_cache(
                    target_text=target_text,
                    prompt_cache=prompt_cache,
                    **call_settings,
                )
                audio = wav.squeeze(0).detach().cpu().numpy()
                feat_cpu = pred_feat.detach().cpu() if pred_feat is not None else None
                del wav, pred_feat
                results.append((audio, feat_cpu))
        return results


class NanoVllmTTSBackend:
    """`nano-vllm-voxcpm` Continuous Batching + PagedAttention CUDA backend (`tensor_parallel_size=1`)."""

    backend_id = "nano_vllm"

    def __init__(self, model_root: str, *, device: str = "cuda") -> None:
        t0 = time.perf_counter()
        try:
            import nano_vllm_voxcpm as nv_mod  # type: ignore
        except ModuleNotFoundError:
            import nano_vllm as nv_mod  # type: ignore
        self._engine = nv_mod.VoxCPMEngine.from_pretrained(
            model_root,
            tensor_parallel_size=1,
            device=device,
        )
        self.device = device
        self.optimized = True
        self.sample_rate = int(getattr(self._engine, "sample_rate", 24000))
        self.load_seconds = time.perf_counter() - t0

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        if hasattr(self._engine, "build_prompt_cache"):
            return self._engine.build_prompt_cache(
                reference_wav_path=reference_wav_path,
                prompt_text=prompt_text,
                prompt_wav_path=prompt_wav_path,
            )
        return {
            "mode": "continuation" if prompt_text else "reference",
            "reference_wav_path": reference_wav_path,
            "prompt_text": prompt_text,
            "prompt_wav_path": prompt_wav_path,
        }

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        return None

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[np.ndarray, Any]]:
        # Continuous Batching evaluates all K candidate seeds in one parallel PagedAttention batch!
        reqs = [
            {
                "target_text": target_text,
                "prompt_cache": prompt_cache,
                "seed": int(s),
                "cfg_value": float(c),
                "inference_timesteps": int(base_settings.get("inference_timesteps", 10)),
            }
            for s, c in zip(candidate_seeds, candidate_cfgs)
        ]
        wavs = self._engine.generate_batch(reqs)
        return [(np.asarray(w, dtype=np.float32).reshape(-1), None) for w in wavs]


class MlxAudioTTSBackend:
    """`mlx-audio` INT8 unified-memory Apple Silicon backend."""

    backend_id = "mlx"

    def __init__(self, model_root: str) -> None:
        t0 = time.perf_counter()
        from mlx_audio.tts.utils import load_model  # type: ignore

        self._model = load_model(model_root)
        self.device = "mps"
        self.optimized = True
        self.sample_rate = int(getattr(self._model, "sample_rate", 24000))
        self.load_seconds = time.perf_counter() - t0

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        return {
            "mode": "continuation" if prompt_text else "reference",
            "reference_wav_path": reference_wav_path,
            "prompt_text": prompt_text,
            "prompt_wav_path": prompt_wav_path,
        }

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        return None

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[np.ndarray, Any]]:
        import mlx.core as mx  # type: ignore

        out: list[tuple[np.ndarray, Any]] = []
        ref_wav = prompt_cache.get("prompt_wav_path") or prompt_cache.get("reference_wav_path")
        ref_txt = prompt_cache.get("prompt_text")
        for s_val, cfg_val in zip(candidate_seeds, candidate_cfgs):
            mx.random.seed(int(s_val))
            res = self._model.generate(
                text=target_text,
                ref_audio=ref_wav,
                ref_text=ref_txt,
                cfg_value=float(cfg_val),
                steps=int(base_settings.get("inference_timesteps", 10)),
            )
            arr = np.asarray(res[0] if isinstance(res, (list, tuple)) else res, dtype=np.float32).reshape(-1)
            out.append((arr, None))
        return out


def select_best_candidate_from_waves(
    *,
    backend: TTSBackend,
    target_text: str,
    prompt_cache: dict[str, Any],
    base_seed: int,
    base_cfg: float,
    max_attempts: int,
    batch_width: int,
    base_settings: dict[str, Any],
    eval_fn: Callable[[np.ndarray], tuple[float, dict[str, Any], list[str]]],
) -> tuple[float, np.ndarray, dict[str, Any], list[str], int, Any, int]:
    """Evaluate `f0_max_retries` using intra-batch candidate waves (`batch_width >= 2` for Continuous Batching,
    or adaptive 1-then-parallel-wave so `penalty == 0.0` beats pay zero extra compute while retries batch in parallel!).

    Returns `(best_penalty, best_audio, best_ac_stats, best_reasons, attempts_used, best_feat_cpu, waves_executed)`.
    """
    total_cap = max(1, int(max_attempts))
    eff_width = max(1, min(total_cap, int(batch_width)))

    all_seeds = [int(base_seed) + i * 997 for i in range(total_cap)]
    all_cfgs = [
        base_cfg if i == 0 else round(max(1.55, base_cfg - 0.10 * i), 3)
        for i in range(total_cap)
    ]

    best: tuple[float, np.ndarray, dict[str, Any], list[str], int, Any] | None = None
    attempts_used = 0
    waves = 0
    cursor = 0

    while cursor < total_cap:
        # For continuous-batching backends (`nano_vllm` / `vllm_omni`) or explicit `parallel_first_wave`,
        # run full `eff_width` immediately; on `pytorch_legacy`, probe candidate 0 first so 90%+ clean beats
        # exit immediately in 1 step, and if `penalty > 0`, batch the remaining retry candidates together!
        if cursor == 0 and backend.backend_id == "pytorch_legacy" and eff_width > 1 and base_settings.get("eager_parallel_wave0") is not True:
            wave_len = 1
        else:
            wave_len = min(eff_width, total_cap - cursor)

        w_seeds = all_seeds[cursor : cursor + wave_len]
        w_cfgs = all_cfgs[cursor : cursor + wave_len]
        waves += 1
        cands = backend.generate_candidates_batch(
            target_text=target_text,
            prompt_cache=prompt_cache,
            candidate_seeds=w_seeds,
            candidate_cfgs=w_cfgs,
            base_settings={k: v for k, v in base_settings.items() if k != "eager_parallel_wave0"},
        )
        for offset, (audio, feat_cpu) in enumerate(cands):
            attempts_used = cursor + offset + 1
            if np is not None:
                arr = np.asarray(audio)
                if not arr.size or not np.isfinite(arr).all() or float(np.max(np.abs(arr))) < 1e-6:
                    raise ValueError("Invalid waveform generated by TTSBackend")
            elif not audio:
                raise ValueError("Invalid waveform generated by TTSBackend")
            penalty, ac_stats, reasons = eval_fn(audio)
            if best is None or penalty < best[0]:
                best = (penalty, audio, ac_stats, reasons, attempts_used, feat_cpu)
            if penalty == 0.0:
                assert best is not None
                return (*best, waves)
        cursor += wave_len

    assert best is not None
    return (*best, waves)
