#!/usr/bin/env python3
"""Pluggable `TTSBackend` adapter layer & intra-batch parallel candidate `f0_max_retries` selector.

Supported backends (`--backend` / `OPL_TTS_BACKEND`):
- `pytorch_legacy`: Native PyTorch/Triton VoxCPM2 (`VoxCPM.from_pretrained`) safety baseline on CUDA & MPS.
- `nano_vllm`     : PagedAttention + Continuous Batching (`nanovllm_voxcpm`, `devices=[idx]`).
- `mlx`           : Native Apple Silicon Metal unified-memory INT8/BF16 (`mlx_audio` / `mlx`).
- `vllm_omni`     : Multi-modal Continuous Batching (`vllm` Omni `/v1/audio/speech` or in-process engine).

All backends share the identical 4D/5D `score_f0_guard` gate (F0 jump <= 1.9st, spectral tilt <= 3.8 dB,
16-band timbre <= 0.32, speaking rate continuity) and automatically degrade safely to `pytorch_legacy`
with truthful `backend_fallback_reason` telemetry when optional community wheels are not installed.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import asyncio
import atexit
import gc
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Protocol

try:
    import numpy as np  # type: ignore
except ModuleNotFoundError:
    np = None  # type: ignore

VALID_TTS_BACKENDS: tuple[str, ...] = ("auto", "pytorch_legacy", "nano_vllm", "mlx", "vllm_omni", "openai_compat")
_PROBE_MODULES: tuple[str, ...] = (
    "torch",
    "voxcpm",
    "triton",
    "nanovllm_voxcpm",
    "nano_vllm_voxcpm",
    "nano_vllm",
    "vllm",
    "flash_attn",
    "mlx",
    "mlx_audio",
)


def _truthy_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_cuda_device_index(device: str) -> int:
    if ":" in device:
        suffix = device.split(":", 1)[1].strip()
        try:
            return max(0, int(suffix))
        except ValueError:
            return 0
    return 0


def _infer_audio_format(path_str: str) -> str:
    ext = Path(path_str).suffix.lstrip(".").lower()
    if ext in ("wav", "flac", "mp3", "ogg", "m4a"):
        return ext
    return "wav"


def _concat_float32_chunks(chunks: list[Any]) -> Any:
    if not chunks:
        return np.zeros((0,), dtype=np.float32) if np is not None else []
    if np is None:
        flat: list[float] = []
        for c in chunks:
            if hasattr(c, "tolist"):
                vals = c.tolist()
            else:
                vals = list(c)
            for v in vals:
                if isinstance(v, (list, tuple)):
                    flat.extend(float(x) for x in v)
                else:
                    flat.append(float(v))
        return flat
    arrs = [np.asarray(c, dtype=np.float32).reshape(-1) for c in chunks]
    return np.concatenate(arrs, axis=0) if len(arrs) > 1 else arrs[0]


def probe_tts_backends(python_exe: str | Path | None = None) -> dict[str, Any]:
    """Truthfully detect installed optional TTS backend wheels in the target Python runtime."""
    # Compare abspath (NOT resolve()) because uv/venv interpreters symlink to the same base CPython binary.
    if python_exe and os.path.abspath(str(python_exe)) != os.path.abspath(sys.executable):
        import json
        import subprocess

        code = (
            "import importlib.util as u, json; "
            f"mods={list(_PROBE_MODULES)!r}; "
            "print(json.dumps({m: bool(u.find_spec(m)) for m in mods}))"
        )
        try:
            cp = _v4_run_cmd([str(python_exe), "-c", code], capture_output=True, text=True, timeout=10, check=False)
            specs = json.loads(cp.stdout.strip()) if cp.returncode == 0 and cp.stdout.strip() else {}
        except Exception:
            specs = {}
    else:
        specs = {m: bool(importlib.util.find_spec(m)) for m in _PROBE_MODULES}

    pytorch_ok = bool(specs.get("torch") and specs.get("voxcpm"))
    has_nanovllm_pkg = bool(specs.get("nanovllm_voxcpm") or specs.get("nano_vllm_voxcpm") or specs.get("nano_vllm"))
    nano_vllm_ok = bool(has_nanovllm_pkg and specs.get("flash_attn"))
    mlx_ok = bool(sys.platform == "darwin" and specs.get("mlx") and specs.get("mlx_audio"))
    vllm_omni_ok = bool(specs.get("vllm") or _v4_cfg_get('vllm_omni_url', "").strip())
    openai_compat_ok = bool(_v4_cfg_get('tts_api_url', "").strip())

    available = []
    if pytorch_ok:
        available.append("pytorch_legacy")
    if nano_vllm_ok:
        available.append("nano_vllm")
    if mlx_ok:
        available.append("mlx")
    if vllm_omni_ok:
        available.append("vllm_omni")
    if openai_compat_ok:
        available.append("openai_compat")

    nano_missing = []
    if not has_nanovllm_pkg:
        nano_missing.append("nanovllm_voxcpm")
    if not specs.get("flash_attn"):
        nano_missing.append("flash_attn")

    return {
        "available_backends": available,
        "modules_detected": specs,
        "capabilities": {
            "pytorch_legacy": {"ready": pytorch_ok, "triton": bool(specs.get("triton"))},
            "nano_vllm": {
                "ready": nano_vllm_ok,
                "missing_wheels": nano_missing,
            },
            "mlx": {
                "ready": mlx_ok,
                "missing_wheels": [w for w in ("mlx", "mlx_audio") if not specs.get(w)] if sys.platform == "darwin" else ["darwin_only"],
            },
            "vllm_omni": {
                "ready": vllm_omni_ok,
                "missing_wheels": [] if vllm_omni_ok else ["vllm"],
            },
            "openai_compat": {
                "ready": openai_compat_ok,
                "missing_wheels": [] if openai_compat_ok else ["OPL_TTS_API_URL"],
            },
        },
    }


def resolve_effective_tts_backend(
    requested: str | None,
    *,
    device: str,
    probe: dict[str, Any] | None = None,
) -> tuple[str, str, str | None]:
    """Return `(requested_norm, effective_backend, fallback_reason)` without crashing on missing optional wheels.

    Safe canary default: `auto` stays on `pytorch_legacy` unless `OPL_TTS_AUTO_ACCELERATE=1` is set.
    Explicitly requesting `nano_vllm` / `mlx` / `vllm_omni` activates it when ready, otherwise falls back.
    """
    req = (requested or _v4_cfg_get('tts_backend', None) or "auto").strip().lower()
    if req not in VALID_TTS_BACKENDS:
        req = "auto"
    pr = probe or probe_tts_backends()
    avail = set(pr.get("available_backends") or [])

    if req == "auto":
        if _truthy_env("OPL_TTS_AUTO_ACCELERATE", False):
            if device == "mps" and "mlx" in avail:
                return ("auto", "mlx", None)
            if device.startswith("cuda") and "nano_vllm" in avail:
                return ("auto", "nano_vllm", None)
        if "pytorch_legacy" in avail:
            return ("auto", "pytorch_legacy", None)
        if device == "mps" and "mlx" in avail:
            return ("auto", "mlx", None)
        if device.startswith("cuda") and "nano_vllm" in avail:
            return ("auto", "nano_vllm", None)
        if "openai_compat" in avail:
            return ("auto", "openai_compat", None)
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
    supports_concurrent_streams: bool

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
    supports_concurrent_streams = False

    def __init__(self, model: Any, *, device: str, optimized: bool, load_seconds: float) -> None:
        self.model = model
        self.device = device
        self.optimized = optimized
        self.load_seconds = load_seconds
        self.sample_rate = int(model.tts_model.sample_rate)
        self._infer_lock = threading.RLock()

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
        with self._infer_lock:
            return self.model.tts_model.build_prompt_cache(**kwargs)

    def merge_prompt_cache(
        self,
        base_cache: dict[str, Any],
        prompt_text: str,
        pred_feat_cpu: Any,
    ) -> dict[str, Any] | None:
        if hasattr(self.model.tts_model, "merge_prompt_cache") and pred_feat_cpu is not None:
            with self._infer_lock:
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

        with self._infer_lock:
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
    """`nanovllm-voxcpm` Continuous Batching + PagedAttention CUDA backend with thread-safe multi-stream multiplexing.

    Runs `SyncVoxCPM2ServerPool.loop` permanently on a dedicated background event-loop thread and routes all
    `encode_latents` / `generate` calls via `asyncio.run_coroutine_threadsafe`, allowing 2+ concurrent episode
    synthesis streams inside ONE OS worker process to share the same GPU weights, single WSL2 `/dev/dxg` CUDA
    context, and unified PagedAttention KV-cache pool without `run_until_complete` re-entrancy hazards.
    """

    backend_id = "nano_vllm"
    supports_concurrent_streams = True

    def __init__(
        self,
        model_root: str,
        *,
        device: str = "cuda",
        inference_timesteps: int | None = None,
        max_streams: int = 2,
    ) -> None:
        t0 = time.perf_counter()
        try:
            from nanovllm_voxcpm import VoxCPM  # type: ignore
        except ModuleNotFoundError:
            try:
                from nano_vllm_voxcpm import VoxCPM  # type: ignore
            except ModuleNotFoundError:
                from nano_vllm import VoxCPM  # type: ignore

        dev_idx = _parse_cuda_device_index(device)
        eff_streams = max(1, int(max_streams))
        gpu_mem_util = float(_v4_cfg_get('nanovllm_gpu_mem_util', "0.68"))
        enforce_eager = _truthy_env("OPL_NANOVLLM_ENFORCE_EAGER", False)
        raw_max_seqs = int(_v4_cfg_get('nanovllm_max_num_seqs', "16"))
        max_num_seqs = max(raw_max_seqs, 8 * eff_streams)
        raw_batched_tokens = int(_v4_cfg_get('nanovllm_max_batched_tokens', "8192"))
        max_batched_tokens = max(raw_batched_tokens, min(16384, 8192 * eff_streams), 4096)
        default_steps = 25 if device.startswith("cuda") else 10
        base_steps = int(inference_timesteps) if inference_timesteps is not None else default_steps
        env_steps_raw = _v4_cfg_get('nanovllm_inference_timesteps', "").strip()
        eff_steps = max(1, int(env_steps_raw) if env_steps_raw else base_steps)

        self._server = VoxCPM.from_pretrained(
            model=model_root,
            inference_timesteps=eff_steps,
            max_num_batched_tokens=max_batched_tokens,
            max_num_seqs=max_num_seqs,
            max_model_len=4096,
            gpu_memory_utilization=gpu_mem_util,
            enforce_eager=enforce_eager,
            devices=[dev_idx],
        )
        self._closed = False
        self.device = device
        self.inference_timesteps = eff_steps
        self.max_streams = eff_streams
        self.max_num_seqs = max_num_seqs
        self.max_batched_tokens = max_batched_tokens
        self.gpu_memory_utilization = gpu_mem_util
        self.optimized = not enforce_eager
        info = self._server.get_model_info() if hasattr(self._server, "get_model_info") else {}
        self.sample_rate = int(info.get("sample_rate") or info.get("output_sample_rate") or 48000)

        self._loop: asyncio.AbstractEventLoop | None = getattr(self._server, "loop", None)
        self._pool: Any = getattr(self._server, "server_pool", None)
        self._loop_thread: threading.Thread | None = None
        if self._loop is not None and self._pool is not None and not self._loop.is_running():
            started_ev = threading.Event()

            def _run_bg_loop() -> None:
                assert self._loop is not None
                asyncio.set_event_loop(self._loop)
                self._loop.call_soon(started_ev.set)
                self._loop.run_forever()

            self._loop_thread = threading.Thread(
                target=_run_bg_loop,
                name=f"opl-nanovllm-loop-cuda{dev_idx}",
                daemon=True,
            )
            self._loop_thread.start()
            if not started_ev.wait(timeout=5.0):
                raise RuntimeError("NanoVllmTTSBackend background event loop failed to start within 5s")

        self.load_seconds = time.perf_counter() - t0
        atexit.register(self.close)

    def _run_async(self, coro: Any, *, timeout: float = 900.0) -> Any:
        loop = self._loop
        if loop is not None and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            return fut.result(timeout=timeout)
        if loop is not None and not loop.is_closed():
            return loop.run_until_complete(coro)
        raise RuntimeError("NanoVllmTTSBackend event loop is not running")

    def _encode_latents_bytes(self, wav_bytes: bytes, wav_format: str) -> bytes:
        if self._pool is not None and self._loop is not None and hasattr(self._pool, "encode_latents"):
            return self._run_async(self._pool.encode_latents(wav_bytes, wav_format), timeout=180.0)
        return self._server.encode_latents(wav_bytes, wav_format)

    def close(self) -> None:
        if getattr(self, "_closed", True):
            return
        self._closed = True
        loop = getattr(self, "_loop", None)
        pool = getattr(self, "_pool", None)
        th = getattr(self, "_loop_thread", None)
        srv = getattr(self, "_server", None)
        if loop is not None and pool is not None and loop.is_running():
            pool_stopped = False
            if hasattr(pool, "stop"):
                try:
                    asyncio.run_coroutine_threadsafe(pool.stop(), loop).result(timeout=5.0)
                    pool_stopped = True
                except Exception:
                    pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
            if th is not None and th.is_alive():
                th.join(timeout=2.5)
            if not pool_stopped and srv is not None and hasattr(srv, "stop"):
                try:
                    srv.stop()
                except Exception:
                    pass
            try:
                if not loop.is_running() and not loop.is_closed():
                    loop.close()
            except Exception:
                pass
            return
        if srv is not None and hasattr(srv, "stop"):
            try:
                srv.stop()
            except Exception:
                pass

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        ref_latents: bytes | None = None
        if reference_wav_path:
            ref_bytes = Path(reference_wav_path).read_bytes()
            ref_latents = self._encode_latents_bytes(ref_bytes, _infer_audio_format(reference_wav_path))

        clean_pt = (prompt_text or "").strip()
        prompt_latents: bytes | None = None
        if clean_pt and prompt_wav_path:
            p_bytes = Path(prompt_wav_path).read_bytes()
            prompt_latents = self._encode_latents_bytes(p_bytes, _infer_audio_format(prompt_wav_path))

        # Strict VoxCPM2ServerImpl.add_request invariant: prompt_latents & prompt_text must be paired.
        if prompt_latents is None or not clean_pt:
            prompt_latents = None
            clean_pt = ""

        if ref_latents is not None and prompt_latents is not None:
            mode = "combined"
        elif prompt_latents is not None:
            mode = "continuation"
        else:
            mode = "reference"

        return {
            "mode": mode,
            "ref_audio_latents": ref_latents,
            "prompt_latents": prompt_latents,
            "prompt_text": clean_pt,
        }

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        clean_pt = (prompt_text or "").strip()
        if not clean_pt or not isinstance(pred_feat_cpu, dict) or "_wav_f32" not in pred_feat_cpu:
            return None
        if not (
            (self._pool is not None and hasattr(self._pool, "encode_latents"))
            or hasattr(self._server, "encode_latents")
        ):
            return None
        import soundfile as sf  # type: ignore

        buf = io.BytesIO()
        sf.write(buf, pred_feat_cpu["_wav_f32"], int(pred_feat_cpu.get("_sr") or self.sample_rate), format="WAV")
        prompt_latents = self._encode_latents_bytes(buf.getvalue(), "wav")
        ref_latents = base_cache.get("ref_audio_latents")
        return {
            "mode": "combined" if ref_latents is not None else "continuation",
            "ref_audio_latents": ref_latents,
            "prompt_latents": prompt_latents,
            "prompt_text": clean_pt,
        }

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[np.ndarray, Any]]:
        if not candidate_seeds:
            return []
        prompt_latents = prompt_cache.get("prompt_latents")
        prompt_text = str(prompt_cache.get("prompt_text") or "")
        if prompt_latents is None or not prompt_text:
            prompt_latents = None
            prompt_text = ""
        ref_latents = prompt_cache.get("ref_audio_latents")
        max_gen_len = min(int(base_settings.get("max_len", 2000)), 2000)

        loop = self._loop
        pool = self._pool
        if loop is not None and pool is not None:
            async def _collect_one(seed_val: int, cfg_val: float) -> Any:
                chunks: list[Any] = []
                async for data in pool.generate(
                    target_text=target_text,
                    prompt_latents=prompt_latents,
                    prompt_text=prompt_text,
                    max_generate_length=max_gen_len,
                    cfg_value=float(cfg_val),
                    ref_audio_latents=ref_latents,
                    seed=int(seed_val),
                ):
                    chunks.append(data)
                return _concat_float32_chunks(chunks)

            async def _collect_all() -> list[Any]:
                return list(
                    await asyncio.gather(
                        *[_collect_one(int(s), float(c)) for s, c in zip(candidate_seeds, candidate_cfgs)]
                    )
                )

            wavs = self._run_async(_collect_all(), timeout=900.0)
            return [(w, {"_wav_f32": w, "_sr": self.sample_rate}) for w in wavs]

        out: list[tuple[np.ndarray, Any]] = []
        for s_val, cfg_val in zip(candidate_seeds, candidate_cfgs):
            chunks = list(
                self._server.generate(
                    target_text=target_text,
                    prompt_latents=prompt_latents,
                    prompt_text=prompt_text,
                    max_generate_length=max_gen_len,
                    cfg_value=float(cfg_val),
                    ref_audio_latents=ref_latents,
                    seed=int(s_val),
                )
            )
            wav = _concat_float32_chunks(chunks)
            out.append((wav, {"_wav_f32": wav, "_sr": self.sample_rate}))
        return out

    def generate_multi_beat_candidates_batch(
        self,
        requests: list[dict[str, Any]],
    ) -> list[list[tuple[np.ndarray, Any]]]:
        """Submit Wave-0 candidates across multiple beats in ONE asyncio.gather continuous batch.

        Each request dict carries: `target_text`, `prompt_cache`, `candidate_seeds`,
        `candidate_cfgs`, and `base_settings`.
        """
        if not requests:
            return []
        loop = self._loop
        pool = self._pool
        if loop is None or pool is None or len(requests) == 1:
            return [
                self.generate_candidates_batch(
                    target_text=req["target_text"],
                    prompt_cache=req["prompt_cache"],
                    candidate_seeds=req["candidate_seeds"],
                    candidate_cfgs=req["candidate_cfgs"],
                    base_settings=req["base_settings"],
                )
                for req in requests
            ]

        async def _collect_one(
            target_text: str,
            prompt_latents: Any,
            prompt_text: str,
            ref_latents: Any,
            max_gen_len: int,
            seed_val: int,
            cfg_val: float,
        ) -> Any:
            chunks: list[Any] = []
            async for data in pool.generate(
                target_text=target_text,
                prompt_latents=prompt_latents,
                prompt_text=prompt_text,
                max_generate_length=max_gen_len,
                cfg_value=float(cfg_val),
                ref_audio_latents=ref_latents,
                seed=int(seed_val),
            ):
                chunks.append(data)
            return _concat_float32_chunks(chunks)

        coros = []
        slices: list[tuple[int, int]] = []
        cursor = 0
        for req in requests:
            pc = req["prompt_cache"]
            p_lat = pc.get("prompt_latents")
            p_txt = str(pc.get("prompt_text") or "")
            if p_lat is None or not p_txt:
                p_lat = None
                p_txt = ""
            r_lat = pc.get("ref_audio_latents")
            max_gen_len = min(int((req.get("base_settings") or {}).get("max_len", 2000)), 2000)
            seeds = req["candidate_seeds"]
            cfgs = req["candidate_cfgs"]
            for s_val, c_val in zip(seeds, cfgs):
                coros.append(
                    _collect_one(
                        req["target_text"],
                        p_lat,
                        p_txt,
                        r_lat,
                        max_gen_len,
                        int(s_val),
                        float(c_val),
                    )
                )
            slices.append((cursor, cursor + len(seeds)))
            cursor += len(seeds)

        async def _gather_all() -> list[Any]:
            return list(await asyncio.gather(*coros))

        flat_wavs = self._run_async(_gather_all(), timeout=900.0)
        grouped: list[list[tuple[np.ndarray, Any]]] = []
        for s0, s1 in slices:
            grouped.append([(w, {"_wav_f32": w, "_sr": self.sample_rate}) for w in flat_wavs[s0:s1]])
        return grouped


class MlxAudioTTSBackend:
    """`mlx-audio` unified-memory Apple Silicon backend (supports BF16 & INT8 VoxCPM2)."""

    backend_id = "mlx"
    supports_concurrent_streams = False

    def __init__(self, model_root: str) -> None:
        t0 = time.perf_counter()
        from mlx_audio.tts.utils import load_model  # type: ignore

        eff_model_root = _v4_cfg_get('mlx_model_root', "").strip() or model_root
        self._model = load_model(eff_model_root)
        self.model_root = eff_model_root
        self.device = "mps"
        try:
            import mlx.core as mx  # type: ignore

            cache_limit_mb = int(_v4_cfg_get('mlx_cache_limit_mb', "2048") or "2048")
            if cache_limit_mb > 0:
                limit_bytes = cache_limit_mb * 1024 * 1024
                if hasattr(mx, "set_cache_limit"):
                    mx.set_cache_limit(limit_bytes)
                elif hasattr(mx, "metal") and hasattr(mx.metal, "set_cache_limit"):
                    mx.metal.set_cache_limit(limit_bytes)
            mem_limit_mb_raw = _v4_cfg_get('mlx_memory_limit_mb', "").strip()
            if mem_limit_mb_raw and int(mem_limit_mb_raw) > 0:
                mem_bytes = int(mem_limit_mb_raw) * 1024 * 1024
                if hasattr(mx, "set_memory_limit"):
                    mx.set_memory_limit(mem_bytes)
                elif hasattr(mx, "metal") and hasattr(mx.metal, "set_memory_limit"):
                    mx.metal.set_memory_limit(mem_bytes)
        except Exception:
            pass
        compile_env = _v4_cfg_get('mlx_compile', "0").strip().lower()
        use_compile = compile_env in ("1", "true", "yes", "on")
        if use_compile and hasattr(self._model, "compile_model"):
            self._model.compile_model()
            self.optimized = True
        else:
            self.optimized = False
        self.sample_rate = int(getattr(self._model, "sample_rate", 48000))
        self.load_seconds = time.perf_counter() - t0
        self._tmp_anchor_files: list[str] = []
        self._infer_lock = threading.RLock()
        self._closed = False
        atexit.register(self.close)

    def close(self) -> None:
        if getattr(self, "_closed", True):
            return
        self._closed = True
        with self._infer_lock:
            for p in getattr(self, "_tmp_anchor_files", []):
                try:
                    Path(p).unlink(missing_ok=True)
                except Exception:
                    pass
            self._tmp_anchor_files = []
            try:
                import mlx.core as mx  # type: ignore

                if hasattr(mx, "clear_cache"):
                    mx.clear_cache()
                elif hasattr(mx, "metal") and hasattr(mx.metal, "clear_cache"):
                    mx.metal.clear_cache()
            except Exception:
                pass
            gc.collect()

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        clean_pt = (prompt_text or "").strip()
        has_prompt = bool(clean_pt and prompt_wav_path)
        if reference_wav_path and has_prompt:
            mode = "combined"
        elif has_prompt:
            mode = "continuation"
        else:
            mode = "reference"
        return {
            "mode": mode,
            "reference_wav_path": reference_wav_path,
            "prompt_wav_path": prompt_wav_path if has_prompt else None,
            "prompt_text": clean_pt if has_prompt else None,
        }

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        clean_pt = (prompt_text or "").strip()
        if not clean_pt or not isinstance(pred_feat_cpu, dict) or "_wav_f32" not in pred_feat_cpu:
            return None
        import soundfile as sf  # type: ignore

        fd, tmp_path = tempfile.mkstemp(prefix="opl_mlx_anchor_", suffix=".wav")
        os.close(fd)
        try:
            sf.write(tmp_path, pred_feat_cpu["_wav_f32"], int(pred_feat_cpu.get("_sr") or self.sample_rate), format="WAV")
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise
        with self._infer_lock:
            self._tmp_anchor_files.append(tmp_path)
            # Bound temp anchor cache to avoid unbounded disk accumulation across long daemon lifetimes.
            while len(self._tmp_anchor_files) > 16:
                old_p = self._tmp_anchor_files.pop(0)
                try:
                    Path(old_p).unlink(missing_ok=True)
                except Exception:
                    pass
        ref_path = base_cache.get("reference_wav_path")
        return {
            "mode": "combined" if ref_path else "continuation",
            "reference_wav_path": ref_path,
            "prompt_wav_path": tmp_path,
            "prompt_text": clean_pt,
        }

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

        with self._infer_lock:
            out: list[tuple[np.ndarray, Any]] = []
            ref_audio = prompt_cache.get("reference_wav_path")
            raw_pa = prompt_cache.get("prompt_wav_path")
            raw_pt = (prompt_cache.get("prompt_text") or "").strip()
            if raw_pa and raw_pt:
                prompt_audio: str | None = str(raw_pa)
                prompt_text: str | None = raw_pt
            else:
                prompt_audio = None
                prompt_text = None

            steps = int(base_settings.get("inference_timesteps", 10))
            max_tokens = min(int(base_settings.get("max_len", 2000)), 2000)

            for s_val, cfg_val in zip(candidate_seeds, candidate_cfgs):
                try:
                    mx.random.seed(int(s_val))
                    gen = self._model.generate(
                        text=target_text,
                        ref_audio=ref_audio,
                        prompt_audio=prompt_audio,
                        prompt_text=prompt_text,
                        cfg_value=float(cfg_val),
                        inference_timesteps=steps,
                        max_tokens=max_tokens,
                    )
                    chunks: list[Any] = []
                    if isinstance(gen, (list, tuple)):
                        items = gen
                    else:
                        items = list(gen)
                    for item in items:
                        raw_aud = getattr(item, "audio", item)
                        if raw_aud is None:
                            continue
                        chunks.append(raw_aud)
                    wav = _concat_float32_chunks(chunks)
                    out.append((wav, {"_wav_f32": wav, "_sr": self.sample_rate}))
                finally:
                    if hasattr(mx, "clear_cache"):
                        mx.clear_cache()
                    elif hasattr(mx, "metal") and hasattr(mx.metal, "clear_cache"):
                        mx.metal.clear_cache()
            return out


class OpenAICompatTTSBackend:
    """Zero-GPU HTTP TTS backend compatible with OpenAI `/v1/audio/speech` endpoints."""

    backend_id = "openai_compat"
    supports_concurrent_streams = True

    def __init__(
        self,
        *,
        api_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        voice: str | None = None,
        sample_rate: int = 24000,
        timeout_sec: float = 60.0,
    ) -> None:
        resolved_url = (api_url if api_url is not None else _v4_cfg_get('tts_api_url', "")).strip()
        if not resolved_url:
            raise ValueError("openai_compat TTS backend requires OPL_TTS_API_URL")
        self.api_url = resolved_url
        self.api_key = (api_key if api_key is not None else _v4_cfg_get('tts_api_key', "")).strip()
        self.model = (model if model is not None else _v4_cfg_get('tts_api_model', "tts-1")).strip() or "tts-1"
        self.voice = (voice if voice is not None else _v4_cfg_get('tts_api_voice', "alloy")).strip() or "alloy"
        self.sample_rate = int(sample_rate)
        self.timeout_sec = max(5.0, float(timeout_sec))
        self.optimized = True
        self.load_seconds = 0.0

    def build_prompt_cache(
        self,
        *,
        reference_wav_path: str | None = None,
        prompt_text: str | None = None,
        prompt_wav_path: str | None = None,
    ) -> dict[str, Any]:
        return {
            "mode": "cloud_api",
            "reference_wav_path": reference_wav_path,
            "prompt_wav_path": prompt_wav_path,
            "prompt_text": (prompt_text or "").strip() or None,
        }

    def merge_prompt_cache(
        self,
        base_cache: dict[str, Any],
        prompt_text: str,
        pred_feat_cpu: Any,
    ) -> dict[str, Any] | None:
        _ = pred_feat_cpu
        out = dict(base_cache)
        if prompt_text and prompt_text.strip():
            out["prompt_text"] = prompt_text.strip()
        return out

    @staticmethod
    def _decode_audio_bytes(raw_bytes: bytes, default_sr: int) -> tuple[Any, int]:
        import struct
        import subprocess
        import wave

        if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
            try:
                import soundfile as sf  # type: ignore

                arr, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32", always_2d=False)
                if np is not None:
                    a = np.asarray(arr, dtype=np.float32)
                    if a.ndim > 1:
                        a = np.mean(a, axis=1)
                    return a, int(sr)
            except Exception:
                pass
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
                sr = wf.getframerate()
                nch = wf.getnchannels()
                sw = wf.getsampwidth()
                frames = wf.readframes(wf.getnframes())
            if sw == 2:
                vals = struct.unpack(f"<{len(frames) // 2}h", frames)
                samples = [v / 32768.0 for v in vals]
            elif sw == 4:
                vals = struct.unpack(f"<{len(frames) // 4}i", frames)
                samples = [v / 2147483648.0 for v in vals]
            elif sw == 1:
                samples = [(b - 128) / 128.0 for b in frames]
            else:
                raise ValueError(f"unsupported_wav_sample_width:{sw}")
            if nch > 1:
                samples = [sum(samples[i : i + nch]) / nch for i in range(0, len(samples), nch)]
            if np is not None:
                return np.asarray(samples, dtype=np.float32), int(sr)
            return samples, int(sr)

        # Fallback: decode arbitrary codec (mp3/ogg/flac/m4a) via ffmpeg to mono PCM16 WAV.
        proc = _v4_run_cmd(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(default_sr), "-f", "wav", "pipe:1"],
            input=raw_bytes,
            capture_output=True,
            timeout=30,
            check=True,
        )
        return OpenAICompatTTSBackend._decode_audio_bytes(proc.stdout, default_sr)

    def generate_candidates_batch(
        self,
        *,
        target_text: str,
        prompt_cache: dict[str, Any],
        candidate_seeds: list[int],
        candidate_cfgs: list[float],
        base_settings: dict[str, Any],
    ) -> list[tuple[Any, Any]]:
        import json
        from urllib import request as urlrequest

        _ = (prompt_cache, candidate_cfgs)
        out: list[tuple[Any, Any]] = []
        voice = str(base_settings.get("voice") or self.voice)
        model = str(base_settings.get("model") or self.model)
        speed = base_settings.get("speed")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        for _seed in candidate_seeds:
            payload: dict[str, Any] = {
                "model": model,
                "input": target_text,
                "voice": voice,
                "response_format": "wav",
            }
            if speed is not None:
                payload["speed"] = float(speed)
            req = urlrequest.Request(
                self.api_url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            with urlrequest.urlopen(req, timeout=self.timeout_sec) as resp:
                raw_bytes = resp.read()
            wav_arr, sr = self._decode_audio_bytes(raw_bytes, self.sample_rate)
            self.sample_rate = sr
            out.append((wav_arr, {"_wav_f32": wav_arr, "_sr": sr}))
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
    precomputed_wave0: list[tuple[np.ndarray, Any]] | None = None,
) -> tuple[float, np.ndarray, dict[str, Any], list[str], int, Any, int]:
    """Evaluate `f0_max_retries` using intra-batch candidate waves (`batch_width >= 2` for Continuous Batching,
    or adaptive 1-then-parallel-wave so `penalty == 0.0` beats pay zero extra compute while retries batch in parallel!).

    When `precomputed_wave0` is supplied (from multi-beat Wave-0 micro-batching), candidate evaluation runs
    strictly in order against the exact `eval_fn` (using true accepted `prev_stats`), and only triggers
    targeted retry waves if no Wave-0 candidate reaches `penalty == 0.0`.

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
        if cursor == 0 and precomputed_wave0 is not None:
            cands = list(precomputed_wave0)
            wave_len = max(1, min(len(cands), total_cap))
            waves += 1
        else:
            # For continuous-batching backends (`nano_vllm` / `vllm_omni`), Wave-0 defaults to `wave0_width`
            # (typically 2) so clean beats stop early without wasting 4-way compute; retries draw remaining slots.
            # On sequential backends (`pytorch_legacy` / `mlx`), probe candidate 0 first.
            if cursor == 0 and backend.backend_id in ("pytorch_legacy", "mlx") and eff_width > 1 and base_settings.get("eager_parallel_wave0") is not True:
                wave_len = 1
            elif cursor == 0 and base_settings.get("wave0_width") is not None:
                wave_len = max(1, min(total_cap, int(base_settings["wave0_width"])))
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
                base_settings={k: v for k, v in base_settings.items() if k not in ("eager_parallel_wave0", "wave0_width")},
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
