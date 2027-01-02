#!/usr/bin/env python3
"""Pluggable `TTSBackend` adapter layer & intra-batch parallel candidate `f0_max_retries` selector."""
from __future__ import annotations

import asyncio, atexit, gc, importlib.util, io, json, os, struct, subprocess, sys, tempfile, threading, time, wave
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib import request as urlrequest

from workbench_core.native_exec import run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get

try: import numpy as np  # type: ignore
except ModuleNotFoundError: np = None  # type: ignore

VALID_TTS_BACKENDS = ("auto", "pytorch_legacy", "nano_vllm", "mlx", "vllm_omni", "openai_compat")
_PROBE_MODULES = ("torch", "voxcpm", "triton", "nanovllm_voxcpm", "nano_vllm_voxcpm", "nano_vllm", "vllm", "flash_attn", "mlx", "mlx_audio")
_truthy_env = lambda n, d=False: d if not (r := (os.environ.get(n) or "").strip()) else r.lower() in ("1", "true", "yes", "on")
_parse_cuda_idx = lambda dev: max(0, int(dev.split(":", 1)[1].strip())) if (":" in dev and dev.split(":", 1)[1].strip().isdigit()) else 0
_infer_fmt = lambda p: ext if (ext := Path(p).suffix.lstrip(".").lower()) in ("wav", "flac", "mp3", "ogg", "m4a") else "wav"


def _concat_f32(chunks: list[Any]) -> Any:
    if not chunks: return np.zeros((0,), dtype=np.float32) if np is not None else []
    if np is not None:
        arrs = [np.asarray(c, dtype=np.float32).reshape(-1) for c in chunks]
        return np.concatenate(arrs, axis=0) if len(arrs) > 1 else arrs[0]
    return [float(x) for c in chunks for v in (c.tolist() if hasattr(c, "tolist") else list(c)) for x in (v if isinstance(v, (list, tuple)) else (v,))]


def _clear_mlx_cache() -> None:
    try:
        import mlx.core as mx  # type: ignore
        (getattr(mx, "clear_cache", None) or getattr(getattr(mx, "metal", None), "clear_cache", lambda: None))()
    except Exception: pass


def probe_tts_backends(python_exe: str | Path | None = None) -> dict[str, Any]:
    if python_exe and os.path.abspath(str(python_exe)) != os.path.abspath(sys.executable):
        try:
            cp = _v4_run_cmd([str(python_exe), "-c", f"import importlib.util as u,json;print(json.dumps({{m:bool(u.find_spec(m)) for m in {list(_PROBE_MODULES)!r}}}))"], capture_output=True, text=True, timeout=10, check=False)
            specs = json.loads(cp.stdout.strip()) if (cp.returncode == 0 and cp.stdout.strip()) else {}
        except Exception: specs = {}
    else: specs = {m: bool(importlib.util.find_spec(m)) for m in _PROBE_MODULES}
    has_nv = bool(specs.get("nanovllm_voxcpm") or specs.get("nano_vllm_voxcpm") or specs.get("nano_vllm"))
    flags = {"pytorch_legacy": bool(specs.get("torch") and specs.get("voxcpm")), "nano_vllm": bool(has_nv and specs.get("flash_attn")), "mlx": bool(sys.platform == "darwin" and specs.get("mlx") and specs.get("mlx_audio")), "vllm_omni": bool(specs.get("vllm") or _v4_cfg_get("vllm_omni_url", "").strip()), "openai_compat": bool(_v4_cfg_get("tts_api_url", "").strip())}
    return {
        "available_backends": [k for k, ok in flags.items() if ok], "modules_detected": specs,
        "capabilities": {
            "pytorch_legacy": {"ready": flags["pytorch_legacy"], "triton": bool(specs.get("triton"))},
            "nano_vllm": {"ready": flags["nano_vllm"], "missing_wheels": ([] if has_nv else ["nanovllm_voxcpm"]) + ([] if specs.get("flash_attn") else ["flash_attn"])},
            "mlx": {"ready": flags["mlx"], "missing_wheels": [w for w in ("mlx", "mlx_audio") if not specs.get(w)] if sys.platform == "darwin" else ["darwin_only"]},
            "vllm_omni": {"ready": flags["vllm_omni"], "missing_wheels": [] if flags["vllm_omni"] else ["vllm"]},
            "openai_compat": {"ready": flags["openai_compat"], "missing_wheels": [] if flags["openai_compat"] else ["OPL_TTS_API_URL"]},
        },
    }


def resolve_effective_tts_backend(requested: str | None, *, device: str, probe: dict[str, Any] | None = None) -> tuple[str, str, str | None]:
    req = (requested or _v4_cfg_get("tts_backend", None) or "auto").strip().lower()
    req = req if req in VALID_TTS_BACKENDS else "auto"
    pr = probe or probe_tts_backends(); avail = set(pr.get("available_backends") or [])
    if req == "auto":
        order = (["mlx"] if (device == "mps" and _truthy_env("OPL_TTS_AUTO_ACCELERATE")) else (["nano_vllm"] if (device.startswith("cuda") and _truthy_env("OPL_TTS_AUTO_ACCELERATE")) else [])) + ["pytorch_legacy", *(["mlx"] if device == "mps" else []), *(["nano_vllm"] if device.startswith("cuda") else []), "openai_compat"]
        return ("auto", next((c for c in order if c in avail), "pytorch_legacy"), None)
    if req in avail: return (req, req, None)
    miss = ",".join(((pr.get("capabilities") or {}).get(req) or {}).get("missing_wheels") or [req])
    return (req, "pytorch_legacy", f"requested_backend_{req}_unavailable(missing={miss})->degraded_to_pytorch_legacy")


class TTSBackend(Protocol):
    backend_id: str; sample_rate: int; optimized: bool; load_seconds: float; supports_concurrent_streams: bool
    def build_prompt_cache(self, *, reference_wav_path: str | None = None, prompt_text: str | None = None, prompt_wav_path: str | None = None) -> dict[str, Any]: ...
    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None: ...
    def generate_candidates_batch(self, *, target_text: str, prompt_cache: dict[str, Any], candidate_seeds: list[int], candidate_cfgs: list[float], base_settings: dict[str, Any]) -> list[tuple[np.ndarray, Any]]: ...


class PyTorchLegacyTTSBackend:
    backend_id, supports_concurrent_streams = "pytorch_legacy", False

    def __init__(self, model: Any, *, device: str, optimized: bool, load_seconds: float) -> None:
        self.model, self.device, self.optimized, self.load_seconds = model, device, optimized, load_seconds
        self.sample_rate, self._infer_lock = int(model.tts_model.sample_rate), threading.RLock()

    def build_prompt_cache(self, *, reference_wav_path: str | None = None, prompt_text: str | None = None, prompt_wav_path: str | None = None) -> dict[str, Any]:
        kw = {k: v for k, v in (("prompt_text", prompt_text), ("prompt_wav_path", prompt_wav_path), ("reference_wav_path", reference_wav_path)) if v}
        with self._infer_lock: return self.model.tts_model.build_prompt_cache(**kw)

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        if pred_feat_cpu is not None and hasattr(self.model.tts_model, "merge_prompt_cache"):
            with self._infer_lock: return self.model.tts_model.merge_prompt_cache(base_cache, prompt_text, pred_feat_cpu)
        return None

    def generate_candidates_batch(self, *, target_text: str, prompt_cache: dict[str, Any], candidate_seeds: list[int], candidate_cfgs: list[float], base_settings: dict[str, Any]) -> list[tuple[np.ndarray, Any]]:
        import torch
        with self._infer_lock:
            tts_m = self.model.tts_model
            if len(candidate_seeds) > 1 and hasattr(tts_m, "generate_batch_with_prompt_cache"):
                bo = tts_m.generate_batch_with_prompt_cache(target_texts=[target_text] * len(candidate_seeds), prompt_cache=prompt_cache, seeds=candidate_seeds, cfg_values=candidate_cfgs, **{k: v for k, v in base_settings.items() if k != "cfg_value"})
                return [(w.squeeze(0).detach().cpu().numpy(), pf.detach().cpu() if pf is not None else None) for w, pf in bo]
            out = []
            with torch.inference_mode():
                for sv, cv in zip(candidate_seeds, candidate_cfgs):
                    torch.manual_seed(int(sv)); np.random.seed(int(sv) & 0x7FFFFFFF)
                    if self.device.startswith("cuda") and hasattr(getattr(torch, "compiler", None), "cudagraph_mark_step_begin"):
                        try: torch.compiler.cudagraph_mark_step_begin()
                        except Exception: pass
                    w, _, pf = tts_m.generate_with_prompt_cache(target_text=target_text, prompt_cache=prompt_cache, **{**base_settings, "cfg_value": cv})
                    out.append((w.squeeze(0).detach().cpu().numpy(), pf.detach().cpu() if pf is not None else None)); del w, pf
            return out


class NanoVllmTTSBackend:
    """`nanovllm-voxcpm` Continuous Batching + PagedAttention CUDA backend."""
    backend_id, supports_concurrent_streams = "nano_vllm", True

    def __init__(self, model_root: str, *, device: str = "cuda", inference_timesteps: int | None = None, max_streams: int = 2) -> None:
        t0 = time.perf_counter()
        for mod_name in ("nanovllm_voxcpm", "nano_vllm_voxcpm", "nano_vllm"):
            try: VoxCPM = __import__(mod_name, fromlist=["VoxCPM"]).VoxCPM; break
            except ModuleNotFoundError: continue
        else: raise ModuleNotFoundError("nanovllm_voxcpm")
        dev_i, eff_s = _parse_cuda_idx(device), max(1, int(max_streams))
        self.gpu_memory_utilization, enforce_eager = float(_v4_cfg_get("nanovllm_gpu_mem_util", "0.68")), _truthy_env("OPL_NANOVLLM_ENFORCE_EAGER")
        self.max_num_seqs = max(int(_v4_cfg_get("nanovllm_max_num_seqs", "16")), 8 * eff_s)
        self.max_batched_tokens = max(int(_v4_cfg_get("nanovllm_max_batched_tokens", "8192")), min(16384, 8192 * eff_s), 4096)
        raw_st = _v4_cfg_get("nanovllm_inference_timesteps", "").strip()
        self.inference_timesteps = max(1, int(raw_st) if raw_st else (int(inference_timesteps) if inference_timesteps is not None else (25 if device.startswith("cuda") else 10)))
        self._server = VoxCPM.from_pretrained(model=model_root, inference_timesteps=self.inference_timesteps, max_num_batched_tokens=self.max_batched_tokens, max_num_seqs=self.max_num_seqs, max_model_len=4096, gpu_memory_utilization=self.gpu_memory_utilization, enforce_eager=enforce_eager, devices=[dev_i])
        self._closed, self.device, self.max_streams, self.optimized = False, device, eff_s, not enforce_eager
        info = self._server.get_model_info() if hasattr(self._server, "get_model_info") else {}
        self.sample_rate = int(info.get("sample_rate") or info.get("output_sample_rate") or 48000)
        self._loop, self._pool, self._loop_thread = getattr(self._server, "loop", None), getattr(self._server, "server_pool", None), None
        if self._loop is not None and self._pool is not None and not self._loop.is_running():
            ev = threading.Event()
            def _bg() -> None: asyncio.set_event_loop(self._loop); self._loop.call_soon(ev.set); self._loop.run_forever()
            self._loop_thread = threading.Thread(target=_bg, name=f"opl-nanovllm-loop-cuda{dev_i}", daemon=True); self._loop_thread.start()
            if not ev.wait(timeout=5.0): raise RuntimeError("NanoVllmTTSBackend background event loop failed to start within 5s")
        self.load_seconds = time.perf_counter() - t0; atexit.register(self.close)

    def _run_async(self, coro: Any, *, timeout: float = 900.0) -> Any:
        if self._loop and self._loop.is_running(): return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)
        if self._loop and not self._loop.is_closed(): return self._loop.run_until_complete(coro)
        raise RuntimeError("NanoVllmTTSBackend event loop is not running")

    def _enc(self, data: bytes, fmt: str) -> bytes:
        return self._run_async(self._pool.encode_latents(data, fmt), timeout=180.0) if (self._pool and self._loop and hasattr(self._pool, "encode_latents")) else self._server.encode_latents(data, fmt)

    def close(self) -> None:
        if getattr(self, "_closed", True): return
        self._closed = True; loop, pool, th, srv = self._loop, self._pool, self._loop_thread, self._server
        if loop and pool and loop.is_running():
            stopped = False
            try: asyncio.run_coroutine_threadsafe(pool.stop(), loop).result(timeout=5.0); stopped = True
            except Exception: pass
            try: loop.call_soon_threadsafe(loop.stop)
            except Exception: pass
            if th and th.is_alive(): th.join(timeout=2.5)
            if not stopped and srv and hasattr(srv, "stop"):
                try: srv.stop()
                except Exception: pass
            try: loop.close() if (not loop.is_running() and not loop.is_closed()) else None
            except Exception: pass
        elif srv and hasattr(srv, "stop"):
            try: srv.stop()
            except Exception: pass

    def build_prompt_cache(self, *, reference_wav_path: str | None = None, prompt_text: str | None = None, prompt_wav_path: str | None = None) -> dict[str, Any]:
        ref_l = self._enc(Path(reference_wav_path).read_bytes(), _infer_fmt(reference_wav_path)) if reference_wav_path else None
        cpt = (prompt_text or "").strip(); pr_l = self._enc(Path(prompt_wav_path).read_bytes(), _infer_fmt(prompt_wav_path)) if (cpt and prompt_wav_path) else None
        if pr_l is None or not cpt: pr_l, cpt = None, ""
        return {"mode": "combined" if (ref_l and pr_l) else ("continuation" if pr_l else "reference"), "ref_audio_latents": ref_l, "prompt_latents": pr_l, "prompt_text": cpt}

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        cpt = (prompt_text or "").strip()
        if not cpt or not isinstance(pred_feat_cpu, dict) or "_wav_f32" not in pred_feat_cpu or not (hasattr(self._pool, "encode_latents") or hasattr(self._server, "encode_latents")): return None
        import soundfile as sf  # type: ignore
        buf = io.BytesIO(); sf.write(buf, pred_feat_cpu["_wav_f32"], int(pred_feat_cpu.get("_sr") or self.sample_rate), format="WAV")
        rl = base_cache.get("ref_audio_latents")
        return {"mode": "combined" if rl is not None else "continuation", "ref_audio_latents": rl, "prompt_latents": self._enc(buf.getvalue(), "wav"), "prompt_text": cpt}

    def _unpack_pc(self, pc: dict[str, Any]) -> tuple[Any, str, Any]:
        pl, pt = pc.get("prompt_latents"), str(pc.get("prompt_text") or "")
        return (None, "", pc.get("ref_audio_latents")) if (pl is None or not pt) else (pl, pt, pc.get("ref_audio_latents"))

    def generate_candidates_batch(self, *, target_text: str, prompt_cache: dict[str, Any], candidate_seeds: list[int], candidate_cfgs: list[float], base_settings: dict[str, Any]) -> list[tuple[np.ndarray, Any]]:
        if not candidate_seeds: return []
        return self.generate_multi_beat_candidates_batch([{"target_text": target_text, "prompt_cache": prompt_cache, "candidate_seeds": candidate_seeds, "candidate_cfgs": candidate_cfgs, "base_settings": base_settings}])[0]

    def generate_multi_beat_candidates_batch(self, requests: list[dict[str, Any]]) -> list[list[tuple[np.ndarray, Any]]]:
        if not requests: return []
        if not (self._loop and self._pool):
            out = []
            for req in requests:
                pl, pt, rl = self._unpack_pc(req["prompt_cache"]); mgl = min(int((req.get("base_settings") or {}).get("max_len", 2000)), 2000)
                out.append([(w := _concat_f32(list(self._server.generate(target_text=req["target_text"], prompt_latents=pl, prompt_text=pt, max_generate_length=mgl, cfg_value=float(c), ref_audio_latents=rl, seed=int(s)))), {"_wav_f32": w, "_sr": self.sample_rate}) for s, c in zip(req["candidate_seeds"], req["candidate_cfgs"])])
            return out
        async def _one(tt: str, pl: Any, pt: str, rl: Any, mgl: int, sv: int, cv: float) -> Any:
            return _concat_f32([d async for d in self._pool.generate(target_text=tt, prompt_latents=pl, prompt_text=pt, max_generate_length=mgl, cfg_value=cv, ref_audio_latents=rl, seed=sv)])
        coros, slices, cur = [], [], 0
        for req in requests:
            pl, pt, rl = self._unpack_pc(req["prompt_cache"]); mgl = min(int((req.get("base_settings") or {}).get("max_len", 2000)), 2000)
            for s, c in zip(req["candidate_seeds"], req["candidate_cfgs"]): coros.append(_one(req["target_text"], pl, pt, rl, mgl, int(s), float(c)))
            slices.append((cur, cur + len(req["candidate_seeds"]))); cur += len(req["candidate_seeds"])
        async def _ga() -> list[Any]: return list(await asyncio.gather(*coros))
        flat = self._run_async(_ga(), timeout=900.0)
        return [[(w, {"_wav_f32": w, "_sr": self.sample_rate}) for w in flat[a:b]] for a, b in slices]


class MlxAudioTTSBackend:
    """`mlx-audio` unified-memory Apple Silicon backend."""
    backend_id, supports_concurrent_streams = "mlx", False

    def __init__(self, model_root: str) -> None:
        t0 = time.perf_counter()
        from mlx_audio.tts.utils import load_model  # type: ignore
        self.model_root = _v4_cfg_get("mlx_model_root", "").strip() or model_root
        self._model, self.device = load_model(self.model_root), "mps"
        try:
            import mlx.core as mx  # type: ignore
            for ek, attr in (("mlx_cache_limit_mb", "set_cache_limit"), ("mlx_memory_limit_mb", "set_memory_limit")):
                raw = _v4_cfg_get(ek, "2048" if attr == "set_cache_limit" else "").strip()
                if raw and int(raw) > 0: (getattr(mx, attr, None) or getattr(getattr(mx, "metal", None), attr, lambda _x: None))(int(raw) << 20)
        except Exception: pass
        self.optimized = bool(_v4_cfg_get("mlx_compile", "0").strip().lower() in ("1", "true", "yes", "on") and hasattr(self._model, "compile_model"))
        if self.optimized: self._model.compile_model()
        self.sample_rate, self.load_seconds = int(getattr(self._model, "sample_rate", 48000)), time.perf_counter() - t0
        self._tmp_anchor_files: list[str] = []; self._infer_lock, self._closed = threading.RLock(), False; atexit.register(self.close)

    def close(self) -> None:
        if getattr(self, "_closed", True): return
        self._closed = True
        with self._infer_lock:
            for p in self._tmp_anchor_files: Path(p).unlink(missing_ok=True)
            self._tmp_anchor_files.clear(); _clear_mlx_cache(); gc.collect()

    def build_prompt_cache(self, *, reference_wav_path: str | None = None, prompt_text: str | None = None, prompt_wav_path: str | None = None) -> dict[str, Any]:
        cpt = (prompt_text or "").strip(); hp = bool(cpt and prompt_wav_path)
        return {"mode": "combined" if (reference_wav_path and hp) else ("continuation" if hp else "reference"), "reference_wav_path": reference_wav_path, "prompt_wav_path": prompt_wav_path if hp else None, "prompt_text": cpt if hp else None}

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        cpt = (prompt_text or "").strip()
        if not cpt or not isinstance(pred_feat_cpu, dict) or "_wav_f32" not in pred_feat_cpu: return None
        import soundfile as sf  # type: ignore
        fd, tp = tempfile.mkstemp(prefix="opl_mlx_anchor_", suffix=".wav"); os.close(fd)
        try: sf.write(tp, pred_feat_cpu["_wav_f32"], int(pred_feat_cpu.get("_sr") or self.sample_rate), format="WAV")
        except Exception: Path(tp).unlink(missing_ok=True); raise
        with self._infer_lock:
            self._tmp_anchor_files.append(tp)
            while len(self._tmp_anchor_files) > 16: Path(self._tmp_anchor_files.pop(0)).unlink(missing_ok=True)
        rp = base_cache.get("reference_wav_path")
        return {"mode": "combined" if rp else "continuation", "reference_wav_path": rp, "prompt_wav_path": tp, "prompt_text": cpt}

    def generate_candidates_batch(self, *, target_text: str, prompt_cache: dict[str, Any], candidate_seeds: list[int], candidate_cfgs: list[float], base_settings: dict[str, Any]) -> list[tuple[np.ndarray, Any]]:
        import mlx.core as mx  # type: ignore
        with self._infer_lock:
            out, rpa, rpt = [], prompt_cache.get("prompt_wav_path"), (prompt_cache.get("prompt_text") or "").strip()
            pa, pt = (str(rpa), rpt) if (rpa and rpt) else (None, None)
            steps, max_t = int(base_settings.get("inference_timesteps", 10)), min(int(base_settings.get("max_len", 2000)), 2000)
            for sv, cv in zip(candidate_seeds, candidate_cfgs):
                try:
                    mx.random.seed(int(sv))
                    gen = self._model.generate(text=target_text, ref_audio=prompt_cache.get("reference_wav_path"), prompt_audio=pa, prompt_text=pt, cfg_value=float(cv), inference_timesteps=steps, max_tokens=max_t)
                    w = _concat_f32([getattr(it, "audio", it) for it in (gen if isinstance(gen, (list, tuple)) else list(gen)) if getattr(it, "audio", it) is not None])
                    out.append((w, {"_wav_f32": w, "_sr": self.sample_rate}))
                finally: _clear_mlx_cache()
            return out


class OpenAICompatTTSBackend:
    """Zero-GPU HTTP TTS backend compatible with OpenAI `/v1/audio/speech` endpoints."""
    backend_id, supports_concurrent_streams, optimized, load_seconds = "openai_compat", True, True, 0.0

    def __init__(self, *, api_url: str | None = None, api_key: str | None = None, model: str | None = None, voice: str | None = None, sample_rate: int = 24000, timeout_sec: float = 60.0) -> None:
        self.api_url = (api_url if api_url is not None else _v4_cfg_get("tts_api_url", "")).strip()
        if not self.api_url: raise ValueError("openai_compat TTS backend requires OPL_TTS_API_URL")
        self.api_key = (api_key if api_key is not None else _v4_cfg_get("tts_api_key", "")).strip()
        self.model = (model if model is not None else _v4_cfg_get("tts_api_model", "tts-1")).strip() or "tts-1"
        self.voice = (voice if voice is not None else _v4_cfg_get("tts_api_voice", "alloy")).strip() or "alloy"
        self.sample_rate, self.timeout_sec = int(sample_rate), max(5.0, float(timeout_sec))

    def build_prompt_cache(self, *, reference_wav_path: str | None = None, prompt_text: str | None = None, prompt_wav_path: str | None = None) -> dict[str, Any]:
        return {"mode": "cloud_api", "reference_wav_path": reference_wav_path, "prompt_wav_path": prompt_wav_path, "prompt_text": (prompt_text or "").strip() or None}

    def merge_prompt_cache(self, base_cache: dict[str, Any], prompt_text: str, pred_feat_cpu: Any) -> dict[str, Any] | None:
        _ = pred_feat_cpu; return {**base_cache, **({"prompt_text": prompt_text.strip()} if prompt_text and prompt_text.strip() else {})}

    @staticmethod
    def _decode_audio_bytes(raw_bytes: bytes, default_sr: int) -> tuple[Any, int]:
        if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
            try:
                import soundfile as sf  # type: ignore
                arr, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32", always_2d=False)
                if np is not None: a = np.asarray(arr, dtype=np.float32); return (np.mean(a, axis=1) if a.ndim > 1 else a), int(sr)
            except Exception: pass
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf: sr, nch, sw, fr = wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.readframes(wf.getnframes())
            if sw == 2: s = [v / 32768.0 for v in struct.unpack(f"<{len(fr)//2}h", fr)]
            elif sw == 4: s = [v / 2147483648.0 for v in struct.unpack(f"<{len(fr)//4}i", fr)]
            elif sw == 1: s = [(b - 128) / 128.0 for b in fr]
            else: raise ValueError(f"unsupported_wav_sample_width:{sw}")
            if nch > 1: s = [sum(s[i : i + nch]) / nch for i in range(0, len(s), nch)]
            return (np.asarray(s, dtype=np.float32) if np is not None else s), int(sr)
        return OpenAICompatTTSBackend._decode_audio_bytes(_v4_run_cmd(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(default_sr), "-f", "wav", "pipe:1"], input=raw_bytes, capture_output=True, timeout=30, check=True).stdout, default_sr)

    def generate_candidates_batch(self, *, target_text: str, prompt_cache: dict[str, Any], candidate_seeds: list[int], candidate_cfgs: list[float], base_settings: dict[str, Any]) -> list[tuple[Any, Any]]:
        _ = (prompt_cache, candidate_cfgs); out = []
        hdrs = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})}
        payload = {"model": str(base_settings.get("model") or self.model), "input": target_text, "voice": str(base_settings.get("voice") or self.voice), "response_format": "wav", **({"speed": float(base_settings["speed"])} if base_settings.get("speed") is not None else {})}
        for _ in candidate_seeds:
            with urlrequest.urlopen(urlrequest.Request(self.api_url, data=json.dumps(payload).encode(), method="POST", headers=hdrs), timeout=self.timeout_sec) as r: raw = r.read()
            wav, self.sample_rate = self._decode_audio_bytes(raw, self.sample_rate); out.append((wav, {"_wav_f32": wav, "_sr": self.sample_rate}))
        return out


def select_best_candidate_from_waves(
    *, backend: TTSBackend, target_text: str, prompt_cache: dict[str, Any], base_seed: int, base_cfg: float,
    max_attempts: int, batch_width: int, base_settings: dict[str, Any],
    eval_fn: Callable[[np.ndarray], tuple[float, dict[str, Any], list[str]]], precomputed_wave0: list[tuple[np.ndarray, Any]] | None = None,
) -> tuple[float, np.ndarray, dict[str, Any], list[str], int, Any, int]:
    cap, eff_w = max(1, int(max_attempts)), max(1, min(max(1, int(max_attempts)), int(batch_width)))
    seeds, cfgs = [int(base_seed) + i * 997 for i in range(cap)], [base_cfg if i == 0 else round(max(1.55, base_cfg - 0.10 * i), 3) for i in range(cap)]
    best, attempts, waves, cursor = None, 0, 0, 0
    while cursor < cap:
        if cursor == 0 and precomputed_wave0 is not None: cands, wlen = list(precomputed_wave0), max(1, min(len(precomputed_wave0), cap)); waves += 1
        else:
            wlen = 1 if (cursor == 0 and backend.backend_id in ("pytorch_legacy", "mlx") and eff_w > 1 and base_settings.get("eager_parallel_wave0") is not True) else (max(1, min(cap, int(base_settings["wave0_width"]))) if (cursor == 0 and base_settings.get("wave0_width") is not None) else min(eff_w, cap - cursor))
            waves += 1; cands = backend.generate_candidates_batch(target_text=target_text, prompt_cache=prompt_cache, candidate_seeds=seeds[cursor : cursor + wlen], candidate_cfgs=cfgs[cursor : cursor + wlen], base_settings={k: v for k, v in base_settings.items() if k not in ("eager_parallel_wave0", "wave0_width")})
        for off, (audio, feat) in enumerate(cands):
            attempts = cursor + off + 1
            if (np is not None and (not (arr := np.asarray(audio)).size or not np.isfinite(arr).all() or float(np.max(np.abs(arr))) < 1e-6)) or (np is None and not audio): raise ValueError("Invalid waveform generated by TTSBackend")
            pen, ac, reasons = eval_fn(audio)
            if best is None or pen < best[0]: best = (pen, audio, ac, reasons, attempts, feat)
            if pen == 0.0: return (*best, waves)
        cursor += wlen
    assert best is not None; return (*best, waves)
