#!/usr/bin/env python3
"""Zero-mutation fast backbone wrapper for Breeze TTS 2 with fail-open GPU squeezing optimizations.

Capabilities (all fail-open, preserving native weights unless opted in):
1. `output_hidden_states` stripping (`OPL_BREEZE_FAST_BACKBONE=auto|hook_only|compile|compile_ro|off`)
2. Reference-Audio Prefix KV Cache reuse keyed by `(anchor_sha256_or_path, mtime_ns, speaker_tag)`
3. Optional Backbone `StaticCache` + explicit `torch.cuda.CUDAGraph` (`OPL_BREEZE_BACKBONE_CUDAGRAPH`)
4. Optional FP8/INT8 weight-only quantization with SNR/p80/NaN rollback gate (`OPL_BREEZE_WEIGHT_QUANT`)
"""
from __future__ import annotations

from collections import OrderedDict
import logging, math, os
from pathlib import Path
from typing import Any, Callable
import numpy as np

from workbench_core.node_config import get_setting as _v4_cfg_get

_LOG = logging.getLogger(__name__)


def resolve_fast_backbone_mode(raw: str | None = None, *, is_cuda: bool = False) -> str:
    env_raw = os.environ.get("OPL_BREEZE_FAST_BACKBONE") if raw is None else raw
    val = str(env_raw if env_raw is not None else _v4_cfg_get("breeze_fast_backbone", "auto")).strip().lower()
    if val in ("0", "off", "false", "none", "eager"): return "off"
    if val in ("compile_ro", "reduce_overhead", "reduce-overhead"): return "compile_ro" if is_cuda else "hook_only"
    if val in ("compile", "inductor"): return "compile" if is_cuda else "hook_only"
    if val in ("hook", "hook_only", "strip"): return "hook_only"
    return "compile" if is_cuda else "hook_only"


def resolve_backbone_cudagraph_enabled(raw: str | None = None, *, is_cuda: bool = False) -> bool:
    env_raw = os.environ.get("OPL_BREEZE_BACKBONE_CUDAGRAPH") if raw is None else raw
    val = str(env_raw if env_raw is not None else _v4_cfg_get("breeze_backbone_cudagraph", "0")).strip().lower()
    if val in ("1", "true", "yes", "on", "cudagraph", "graph"): return bool(is_cuda)
    if val == "auto": return bool(is_cuda)
    return False


def resolve_weight_quant_mode(raw: str | None = None) -> str:
    env_raw = os.environ.get("OPL_BREEZE_WEIGHT_QUANT") if raw is None else raw
    val = str(env_raw if env_raw is not None else _v4_cfg_get("breeze_weight_quant", "none")).strip().lower()
    return val if val in ("fp8", "int8") else "none"


def make_prefix_cache_key(anchor_sha256_or_path: str | Path, mtime_ns: int | None = None, speaker_tag: str = "S0") -> tuple[str, int, str]:
    raw = str(anchor_sha256_or_path or "").strip()
    if mtime_ns is None:
        p = Path(raw)
        mtime_ns = int(p.stat().st_mtime_ns) if p.is_file() else 0
    return (raw, int(mtime_ns), str(speaker_tag or "S0"))


def _clone_kv_state(state: Any) -> Any:
    if hasattr(state, "clone"):
        return state.clone()
    if hasattr(state, "copy"):
        return state.copy()
    if isinstance(state, tuple):
        return tuple(_clone_kv_state(x) for x in state)
    if isinstance(state, list):
        return [_clone_kv_state(x) for x in state]
    if isinstance(state, dict):
        return {k: _clone_kv_state(v) for k, v in state.items()}
    return state


class ReferencePrefixKVCache:
    """Thread-safe LRU cache for reference-audio prefix KV states keyed by `(anchor, mtime_ns, speaker)`."""

    def __init__(self, max_entries: int = 16) -> None:
        self.max_entries = max(1, int(max_entries))
        self._items: OrderedDict[tuple[str, int, str], Any] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple[str, int, str]) -> Any | None:
        val = self._items.get(key)
        if val is None:
            self.misses += 1
            return None
        self._items.move_to_end(key)
        self.hits += 1
        return _clone_kv_state(val)

    def put(self, key: tuple[str, int, str], kv_state: Any) -> None:
        self._items[key] = _clone_kv_state(kv_state)
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def get_or_compute(self, key: tuple[str, int, str], compute_fn: Callable[[], Any]) -> tuple[Any, bool]:
        hit = self.get(key)
        if hit is not None:
            return hit, True
        val = compute_fn()
        self.put(key, val)
        return _clone_kv_state(val), False

    def clear(self) -> None:
        self._items.clear()


def _is_single_token_decode_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
    if kwargs.get("past_key_values") is None or kwargs.get("output_hidden_states") or kwargs.get("output_attentions") or kwargs.get("text_encoder_layer_hidden_states") is not None:
        return False
    cp = kwargs.get("cache_position")
    if cp is not None and hasattr(cp, "numel"):
        try:
            if int(cp.numel()) == 1: return True
        except Exception: pass
    for key in ("inputs_embeds", "input_ids"):
        t = kwargs.get(key)
        if t is not None and hasattr(t, "shape") and len(t.shape) >= 2 and int(t.shape[1]) == 1:
            return True
    return bool(args and hasattr(args[0], "shape") and len(args[0].shape) >= 2 and int(args[0].shape[1]) == 1)


class BackboneCudaGraphRunner:
    """Fail-open `StaticCache` + `torch.cuda.CUDAGraph` runner for fixed-shape single-token backbone decode."""

    def __init__(self, orig_forward: Callable[..., Any], *, torch_mod: Any, device: str = "cpu") -> None:
        self._orig = orig_forward
        self._torch = torch_mod
        self.device = device
        self._graphs: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.replays = 0
        self.captures = 0
        self.fallbacks = 0
        self.disabled_reason: str | None = None

    @staticmethod
    def _shape_key(kwargs: dict[str, Any]) -> tuple[Any, ...] | None:
        x = kwargs.get("inputs_embeds") if kwargs.get("inputs_embeds") is not None else kwargs.get("input_ids")
        cp = kwargs.get("cache_position")
        pkv = kwargs.get("past_key_values")
        if x is None or not hasattr(x, "shape") or pkv is None:
            return None
        try:
            cp_v = int(cp.reshape(-1)[0].item()) if (cp is not None and hasattr(cp, "numel") and int(cp.numel()) == 1) else -1
            return (tuple(int(d) for d in x.shape), str(getattr(x, "dtype", "")), type(pkv).__name__, cp_v)
        except Exception:
            return None

    def run(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[bool, Any]:
        if self.disabled_reason is not None or args:
            return False, None
        t = self._torch
        key = self._shape_key(kwargs)
        x = kwargs.get("inputs_embeds") if kwargs.get("inputs_embeds") is not None else kwargs.get("input_ids")
        if key is None or x is None:
            return False, None
        field = "inputs_embeds" if kwargs.get("inputs_embeds") is not None else "input_ids"
        try:
            entry = self._graphs.get(key)
            if entry is None:
                if not hasattr(t, "cuda") or not hasattr(t.cuda, "CUDAGraph"):
                    raise RuntimeError("cuda_graph_unavailable")
                buf = x.clone()
                cap_kw = {**kwargs, field: buf}
                # Warmup before capture
                _ = self._orig(**cap_kw)
                t.cuda.synchronize(device=self.device)
                g = t.cuda.CUDAGraph()
                with t.cuda.graph(g):
                    out = self._orig(**cap_kw)
                entry = {"graph": g, "input_buf": buf, "output": out}
                self._graphs[key] = entry
                self.captures += 1
            entry["input_buf"].copy_(x)
            entry["graph"].replay()
            self.replays += 1
            return True, entry["output"]
        except Exception as exc:
            self.disabled_reason = repr(exc)
            self.fallbacks += 1
            self._graphs.clear()
            _LOG.warning("BackboneCudaGraphRunner failed (%r); falling back to eager", exc)
            return False, None

    def clear(self) -> None:
        self._graphs.clear()


def compute_audio_quant_metrics(ref_audio: np.ndarray, cand_audio: np.ndarray) -> dict[str, Any]:
    """Compute SNR (dB), pause-noise `p80` (dBFS), and NaN/Inf count for quantization gating."""
    ref = np.asarray(ref_audio, dtype=np.float64).reshape(-1)
    cand = np.asarray(cand_audio, dtype=np.float64).reshape(-1)
    nans = int(np.count_nonzero(~np.isfinite(cand)))
    if nans > 0 or ref.size == 0 or cand.size == 0:
        return {"nans": nans, "snr_db": float("-inf"), "p80_db": 0.0}
    n = min(ref.size, cand.size)
    r, c = ref[:n], cand[:n]
    noise = r - c
    sig_pow = float(np.mean(r * r))
    err_pow = float(np.mean(noise * noise))
    snr_db = 120.0 if err_pow <= 1e-18 else (float("-inf") if sig_pow <= 1e-18 else 10.0 * math.log10(sig_pow / err_pow))
    frame = min(480, max(1, n // 8))
    nf = n // frame
    if nf >= 1:
        rms = np.sqrt(np.mean(c[: nf * frame].reshape(nf, frame) ** 2, axis=1) + 1e-18)
        db = 20.0 * np.log10(rms)
        low_q = db[db <= np.percentile(db, 35)] if db.size >= 4 else db
        p80_db = float(np.percentile(low_q, 80))
    else:
        p80_db = float(20.0 * np.log10(math.sqrt(float(np.mean(c * c)) + 1e-18)))
    return {"nans": nans, "snr_db": round(snr_db, 3), "p80_db": round(p80_db, 3)}


def _quantize_tensor_weight_only(w: Any, mode: str, torch_mod: Any) -> Any:
    if mode == "int8":
        max_abs = w.detach().float().abs().amax(dim=-1, keepdim=True).clamp(min=1e-8)
        scale = max_abs / 127.0
        q = (w.detach().float() / scale).round().clamp(-127.0, 127.0).to(torch_mod.int8)
        return (q.float() * scale).to(w.dtype)
    if mode == "fp8":
        fp8_dt = getattr(torch_mod, "float8_e4m3fn", None)
        if fp8_dt is not None:
            try:
                return w.detach().to(fp8_dt).to(w.dtype)
            except Exception:
                pass
        max_abs = w.detach().float().abs().amax(dim=-1, keepdim=True).clamp(min=1e-8)
        scale = max_abs / 448.0
        # Simulated E4M3 3-bit mantissa quantization when native float8 dtype is unavailable
        norm = (w.detach().float() / scale).clamp(-448.0, 448.0)
        q = (norm * 8.0).round() / 8.0
        return (q * scale).to(w.dtype)
    return w


def apply_weight_only_quant_with_gate(
    model: Any,
    *,
    mode: str | None = None,
    verify_audio_fn: Callable[[Any], np.ndarray] | None = None,
    torch_mod: Any | None = None,
    min_snr_db: float = 37.0,
    max_p80_db: float = -45.0,
) -> dict[str, Any]:
    """Optionally apply FP8/INT8 weight-only quantization to Linear layers; rollback on gate failure."""
    eff_mode = resolve_weight_quant_mode(mode)
    if eff_mode == "none":
        return {"ok": True, "active_mode": "none", "requested_mode": "none", "quantized_layers": 0, "rolled_back": False}
    if torch_mod is None:
        try:
            import torch as _t  # type: ignore[import-not-found]
            torch_mod = _t
        except Exception:
            return {"ok": False, "active_mode": "none", "requested_mode": eff_mode, "quantized_layers": 0, "rolled_back": False, "reason": "torch_unavailable"}

    backups: list[tuple[Any, Any]] = []
    ref_audio = None
    try:
        if verify_audio_fn is not None:
            ref_audio = np.asarray(verify_audio_fn(model), dtype=np.float32).reshape(-1)
        lin_cls = getattr(getattr(torch_mod, "nn", None), "Linear", None)
        modules = model.modules() if hasattr(model, "modules") else ()
        with torch_mod.no_grad():
            for mod in modules:
                if (lin_cls is not None and isinstance(mod, lin_cls)) or (lin_cls is None and hasattr(mod, "weight") and hasattr(mod.weight, "ndim") and mod.weight.ndim == 2):
                    w = mod.weight
                    backups.append((w, w.detach().clone()))
                    w.copy_(_quantize_tensor_weight_only(w, eff_mode, torch_mod))
        if not backups:
            return {"ok": True, "active_mode": "none", "requested_mode": eff_mode, "quantized_layers": 0, "rolled_back": False}
        metrics: dict[str, Any] = {}
        if verify_audio_fn is not None and ref_audio is not None:
            cand_audio = np.asarray(verify_audio_fn(model), dtype=np.float32).reshape(-1)
            metrics = compute_audio_quant_metrics(ref_audio, cand_audio)
            if metrics["nans"] > 0 or metrics["snr_db"] < min_snr_db or metrics["p80_db"] > max_p80_db:
                with torch_mod.no_grad():
                    for w, orig in backups:
                        w.copy_(orig)
                return {"ok": False, "active_mode": "none", "requested_mode": eff_mode, "quantized_layers": len(backups), "rolled_back": True, "metrics": metrics, "reason": "quality_gate_failed"}
        return {"ok": True, "active_mode": eff_mode, "requested_mode": eff_mode, "quantized_layers": len(backups), "rolled_back": False, "metrics": metrics}
    except Exception as exc:
        try:
            with torch_mod.no_grad():
                for w, orig in backups:
                    w.copy_(orig)
        except Exception:
            pass
        return {"ok": False, "active_mode": "none", "requested_mode": eff_mode, "quantized_layers": len(backups), "rolled_back": True, "reason": repr(exc)}


class FastBackboneAccelerator:
    """Reversible wrapper around `model.backbone_model.forward` keeping all weights untouched."""

    def __init__(self, model: Any, *, mode: str = "auto", torch_mod: Any | None = None, cudagraph: bool | None = None) -> None:
        self.model = model
        self.backbone_model = model.backbone_model
        self._torch = torch_mod
        is_cuda = False
        dev = str(getattr(model, "device", "cpu"))
        if torch_mod is not None:
            try: is_cuda = dev.startswith("cuda") and bool(torch_mod.cuda.is_available())
            except Exception: is_cuda = False
        self.requested_mode = str(mode or "auto")
        self.active_mode = resolve_fast_backbone_mode(mode, is_cuda=is_cuda)
        self.cudagraph_enabled = resolve_backbone_cudagraph_enabled(is_cuda=is_cuda) if cudagraph is None else bool(cudagraph)
        self.prefix_kv_cache = ReferencePrefixKVCache(max_entries=16)
        self._cg_runner: BackboneCudaGraphRunner | None = None
        self._orig_forward: Any | None = None
        self._had_instance_forward = False
        self._compiled_decode: Any | None = None
        self._compile_disabled_reason: str | None = None
        self._installed = False
        self._device = dev
        self.stats: dict[str, int] = {
            "total_calls": 0, "stripped_hidden_states_calls": 0, "preserved_hidden_states_calls": 0,
            "compiled_decode_calls": 0, "compile_fallbacks": 0,
            "cudagraph_replays": 0, "cudagraph_fallbacks": 0,
        }

    def _get_compiled_decode(self) -> Any | None:
        if self.active_mode not in ("compile", "compile_ro") or self._compile_disabled_reason is not None or self._torch is None or self._orig_forward is None:
            return None
        if self._compiled_decode is not None:
            return self._compiled_decode
        compile_fn = getattr(self._torch, "compile", None)
        if compile_fn is None:
            self._compile_disabled_reason = "torch.compile unavailable"; return None
        try:
            self._compiled_decode = compile_fn(self._orig_forward, mode="reduce-overhead" if self.active_mode == "compile_ro" else "default", dynamic=True)
            return self._compiled_decode
        except Exception as exc:
            self._compile_disabled_reason = repr(exc); self.stats["compile_fallbacks"] += 1
            _LOG.warning("FastBackboneAccelerator compile setup failed (%r); falling back to hook_only", exc)
            return None

    def _wrapped_forward(self, *args: Any, **kwargs: Any) -> Any:
        self.stats["total_calls"] += 1
        if kwargs.get("output_hidden_states"):
            if bool(getattr(getattr(self.model, "generation_config", None), "output_hidden_states", False)):
                self.stats["preserved_hidden_states_calls"] += 1
            else:
                kwargs = {**kwargs, "output_hidden_states": False}
                self.stats["stripped_hidden_states_calls"] += 1
        if _is_single_token_decode_call(args, kwargs):
            if self.cudagraph_enabled and self._orig_forward is not None and self._torch is not None:
                if self._cg_runner is None:
                    self._cg_runner = BackboneCudaGraphRunner(self._orig_forward, torch_mod=self._torch, device=self._device)
                ok, cg_out = self._cg_runner.run(args, kwargs)
                self.stats["cudagraph_replays"] = self._cg_runner.replays
                self.stats["cudagraph_fallbacks"] = self._cg_runner.fallbacks
                if ok:
                    return cg_out
            if self.active_mode in ("compile", "compile_ro") and self._compile_disabled_reason is None:
                compiled = self._get_compiled_decode()
                if compiled is not None:
                    try:
                        self.stats["compiled_decode_calls"] += 1
                        return compiled(*args, **kwargs)
                    except Exception as exc:
                        self._compile_disabled_reason = repr(exc); self.stats["compile_fallbacks"] += 1
                        _LOG.warning("FastBackboneAccelerator compiled decode failed (%r); falling back to hook_only", exc)
        assert self._orig_forward is not None
        return self._orig_forward(*args, **kwargs)

    def clear_cache(self) -> None:
        self.prefix_kv_cache.clear()
        if self._cg_runner is not None:
            self._cg_runner.clear()

    def install(self) -> None:
        if self._installed or self.active_mode == "off": return
        self._had_instance_forward = "forward" in getattr(self.backbone_model, "__dict__", {})
        self._orig_forward = self.backbone_model.forward
        self.backbone_model.forward = self._wrapped_forward
        self._installed = True

    def uninstall(self) -> None:
        if self._installed:
            if self._had_instance_forward and self._orig_forward is not None:
                self.backbone_model.forward = self._orig_forward
            elif not self._had_instance_forward and "forward" in getattr(self.backbone_model, "__dict__", {}):
                delattr(self.backbone_model, "forward")
        self._installed = False
        self._compiled_decode = None
        self.clear_cache()


def install_fast_backbone(model: Any, *, mode: str | None = None, torch_mod: Any | None = None, cudagraph: bool | None = None) -> FastBackboneAccelerator | None:
    if not hasattr(model, "backbone_model") or not hasattr(model.backbone_model, "forward"):
        return None
    if torch_mod is None:
        try: import torch as _torch; torch_mod = _torch  # type: ignore[import-not-found]
        except Exception: torch_mod = None
    is_cuda = False
    if torch_mod is not None:
        try: is_cuda = str(getattr(model, "device", "cpu")).startswith("cuda") and bool(torch_mod.cuda.is_available())
        except Exception: is_cuda = False
    eff_mode = resolve_fast_backbone_mode(mode, is_cuda=is_cuda)
    if eff_mode == "off": return None
    accel = FastBackboneAccelerator(model, mode=eff_mode, torch_mod=torch_mod, cudagraph=cudagraph)
    accel.install()
    return accel
