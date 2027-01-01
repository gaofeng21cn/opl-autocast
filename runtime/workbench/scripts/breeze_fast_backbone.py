#!/usr/bin/env python3
"""Zero-mutation fast backbone wrapper for Breeze TTS 2 (`output_hidden_states` stripping & optional `torch.compile`).

Why this module exists:
- `models/generation_breeze.py` passes `output_hidden_states=True` on every backbone
  prefill and decode step solely to retrieve the last-layer hidden state for the depth
  decoder.
- `models/breeze.py` (`BreezeForConditionalGeneration.forward`) ALREADY falls back to
  `(backbone_hidden_states_for_depth_decoder,)` when `backbone_outputs.hidden_states` is
  `None`.
- Stripping `output_hidden_states=True` inside `backbone_model.forward` when
  `generation_config.output_hidden_states` is `False` avoids allocating and retaining a
  full 29-layer hidden-state tuple on every single 12.5 Hz decode step with bit-exact
  identical outputs across `single_turn`, `two_turn`, and `cross_lingual_edit (cfg=4.0)`.

Controlled via `OPL_BREEZE_FAST_BACKBONE`:
- `auto` (default): `compile` on CUDA (fail-open to `hook_only`), `hook_only` on non-CUDA.
- `hook_only`: strip redundant `output_hidden_states=True` tuple allocations only.
- `compile`: `hook_only` + lazy `torch.compile(mode="default", dynamic=True)` on
  single-token decode steps (CUDA only, fail-open to `hook_only`).
- `compile_ro`: `hook_only` + lazy `torch.compile(mode="reduce-overhead", dynamic=True)`
  for A/B benchmarking (CUDA only, fail-open to `hook_only`).
- `off`: leave `model.backbone_model.forward` untouched.
"""
from __future__ import annotations

from workbench_core.node_config import get_setting as _v4_cfg_get

import logging
import os
from typing import Any

_LOG = logging.getLogger(__name__)


def resolve_fast_backbone_mode(raw: str | None = None, *, is_cuda: bool = False) -> str:
    env_raw = os.environ.get("OPL_BREEZE_FAST_BACKBONE") if raw is None else raw
    val = str(
        env_raw if env_raw is not None else _v4_cfg_get("breeze_fast_backbone", "auto")
    ).strip().lower()
    if val in ("0", "off", "false", "none", "eager"):
        return "off"
    if val in ("compile_ro", "reduce_overhead", "reduce-overhead"):
        return "compile_ro" if is_cuda else "hook_only"
    if val in ("compile", "inductor"):
        return "compile" if is_cuda else "hook_only"
    if val in ("hook", "hook_only", "strip"):
        return "hook_only"
    # `auto` promotes `compile` on CUDA (verified <70s cold compile, 0 fallbacks, ~27.7x RT at bs=24
    # and ~41.1x RT at bs=56 on WS-4090; ~21.0x RT at bs=24 on WS-3090). `compile_ro` is rejected
    # as default: DynamicCache triggers non-GPU cudagraph partitions + Inductor g++ missing in the
    # slim runtime image, falling back to hook_only (-16% to -18% slower). Keeps zero-compile
    # `hook_only` on MPS/CPU.
    return "compile" if is_cuda else "hook_only"


def _is_single_token_decode_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
    if kwargs.get("past_key_values") is None:
        return False
    if kwargs.get("output_hidden_states") or kwargs.get("output_attentions"):
        return False
    if kwargs.get("text_encoder_layer_hidden_states") is not None:
        return False
    cache_pos = kwargs.get("cache_position")
    if cache_pos is not None and hasattr(cache_pos, "numel"):
        try:
            if int(cache_pos.numel()) == 1:
                return True
        except Exception:
            pass
    for key in ("inputs_embeds", "input_ids"):
        t = kwargs.get(key)
        if t is not None and hasattr(t, "shape"):
            try:
                if len(t.shape) >= 2 and int(t.shape[1]) == 1:
                    return True
            except Exception:
                pass
    if args and hasattr(args[0], "shape"):
        try:
            if len(args[0].shape) >= 2 and int(args[0].shape[1]) == 1:
                return True
        except Exception:
            pass
    return False


class FastBackboneAccelerator:
    """Reversible wrapper around `model.backbone_model.forward` keeping all weights untouched."""

    def __init__(
        self,
        model: Any,
        *,
        mode: str = "auto",
        torch_mod: Any | None = None,
    ) -> None:
        self.model = model
        self.backbone_model = model.backbone_model
        self._torch = torch_mod
        is_cuda = False
        if torch_mod is not None:
            try:
                dev = str(getattr(model, "device", "cpu"))
                is_cuda = dev.startswith("cuda") and bool(torch_mod.cuda.is_available())
            except Exception:
                is_cuda = False
        self.requested_mode = str(mode or "auto")
        self.active_mode = resolve_fast_backbone_mode(mode, is_cuda=is_cuda)
        self._orig_forward: Any | None = None
        self._had_instance_forward = False
        self._compiled_decode: Any | None = None
        self._compile_disabled_reason: str | None = None
        self._installed = False
        self.stats: dict[str, int] = {
            "total_calls": 0,
            "stripped_hidden_states_calls": 0,
            "preserved_hidden_states_calls": 0,
            "compiled_decode_calls": 0,
            "compile_fallbacks": 0,
        }

    def _should_preserve_hidden_states(self) -> bool:
        gen_cfg = getattr(self.model, "generation_config", None)
        return bool(getattr(gen_cfg, "output_hidden_states", False))

    def _get_compiled_decode(self) -> Any | None:
        if self.active_mode not in ("compile", "compile_ro"):
            return None
        if self._compile_disabled_reason is not None or self._torch is None or self._orig_forward is None:
            return None
        if self._compiled_decode is not None:
            return self._compiled_decode
        compile_fn = getattr(self._torch, "compile", None)
        if compile_fn is None:
            self._compile_disabled_reason = "torch.compile unavailable"
            return None
        c_mode = "reduce-overhead" if self.active_mode == "compile_ro" else "default"
        try:
            self._compiled_decode = compile_fn(self._orig_forward, mode=c_mode, dynamic=True)
            _LOG.info("FastBackboneAccelerator enabled torch.compile(mode=%r, dynamic=True)", c_mode)
            return self._compiled_decode
        except Exception as exc:
            self._compile_disabled_reason = repr(exc)
            self.stats["compile_fallbacks"] += 1
            _LOG.warning("FastBackboneAccelerator compile setup failed (%r); falling back to hook_only", exc)
            return None

    def _wrapped_forward(self, *args: Any, **kwargs: Any) -> Any:
        self.stats["total_calls"] += 1
        if kwargs.get("output_hidden_states"):
            if self._should_preserve_hidden_states():
                self.stats["preserved_hidden_states_calls"] += 1
            else:
                kwargs = dict(kwargs)
                kwargs["output_hidden_states"] = False
                self.stats["stripped_hidden_states_calls"] += 1

        if (
            self.active_mode in ("compile", "compile_ro")
            and self._compile_disabled_reason is None
            and _is_single_token_decode_call(args, kwargs)
        ):
            compiled = self._get_compiled_decode()
            if compiled is not None:
                try:
                    self.stats["compiled_decode_calls"] += 1
                    return compiled(*args, **kwargs)
                except Exception as exc:
                    self._compile_disabled_reason = repr(exc)
                    self.stats["compile_fallbacks"] += 1
                    _LOG.warning("FastBackboneAccelerator compiled decode failed (%r); falling back to hook_only", exc)

        assert self._orig_forward is not None
        return self._orig_forward(*args, **kwargs)

    def install(self) -> None:
        if self._installed or self.active_mode == "off":
            return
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


def install_fast_backbone(
    model: Any,
    *,
    mode: str | None = None,
    torch_mod: Any | None = None,
) -> FastBackboneAccelerator | None:
    """Attach a reversible zero-mutation fast backbone wrapper to `model.backbone_model`."""
    if not hasattr(model, "backbone_model") or not hasattr(model.backbone_model, "forward"):
        return None
    if torch_mod is None:
        try:
            import torch as _torch  # type: ignore[import-not-found]
            torch_mod = _torch
        except Exception:
            torch_mod = None
    is_cuda = False
    if torch_mod is not None:
        try:
            dev = str(getattr(model, "device", "cpu"))
            is_cuda = dev.startswith("cuda") and bool(torch_mod.cuda.is_available())
        except Exception:
            is_cuda = False
    eff_mode = resolve_fast_backbone_mode(mode, is_cuda=is_cuda)
    if eff_mode == "off":
        return None
    accel = FastBackboneAccelerator(model, mode=eff_mode, torch_mod=torch_mod)
    accel.install()
    return accel
