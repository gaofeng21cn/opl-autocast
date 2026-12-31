#!/usr/bin/env python3
"""Pure-bfloat16 fast depth decoder for Breeze TTS 2 (`cfg=1.0` single-turn path).

Why this module exists:
- In `models/generation_breeze.py`, the `cfg=1.0` branch calls HuggingFace
  `self.depth_decoder.generate(...)` once per generated codec frame (12.5 Hz).
  Each call pays full `GenerationMixin` Python overhead and runs `num_codebooks - 1`
  uncompiled eager forward passes without static KV caching, pinning worker CPU at
  ~100% while RTX 4090/3090 GPUs sit underutilized (111 W / 39% util).
- Upstream `BatchDepthDecoder` / `DepthDecoderGraph` casts
  `depth_decoder.codebooks_head.weight` to `float32` in place, which breaks
  interleaved `cfg=1.0` requests inside shared workers.

This module keeps ALL model weights untouched in native `bfloat16` (casting only
the small per-step output logits tensor to `float32` for numerical-stability
sampling), so `single_turn`, `two_turn`, and `cross_lingual_edit (cfg=4.0)`
interleave safely inside the same worker process.

Controlled via `OPL_BREEZE_FAST_DEPTH`:
- `auto` (default): `cudagraph` on CUDA, `static_loop` otherwise, with fail-open
  fallback to `static_loop` if CUDA Graph capture/replay raises.
- `cudagraph`: power-of-2 bucketed pure-bf16 `torch.cuda.CUDAGraph` replay.
- `static_loop`: direct unrolled `StaticCache` loop (zero HF `generate()` overhead).
- `off`: leave upstream `self.depth_decoder.generate` untouched.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import logging
import os
from dataclasses import dataclass
from typing import Any

_LOG = logging.getLogger(__name__)


def resolve_fast_depth_mode(raw: str | None = None, *, is_cuda: bool = False) -> str:
    val = str(raw if raw is not None else _v4_cfg_get('breeze_fast_depth', "auto")).strip().lower()
    if val in ("0", "off", "false", "none", "eager"):
        return "off"
    if val in ("static", "static_loop", "loop"):
        return "static_loop"
    if val in ("cudagraph", "graph", "cg"):
        return "cudagraph" if is_cuda else "static_loop"
    return "cudagraph" if is_cuda else "static_loop"


def next_power_of_two_bucket(batch_size: int, *, max_bucket: int = 32) -> int | None:
    bs = max(1, int(batch_size))
    if bs > int(max_bucket):
        return None
    return 1 << (bs - 1).bit_length()


def _extract_layer_hidden(out: Any) -> Any:
    return out[0] if isinstance(out, tuple) else out


def _mask_reserved_logits(logits: Any, codebook_size: int, vocab_size: int) -> None:
    if codebook_size < vocab_size:
        logits[..., codebook_size:vocab_size] = float("-inf")


def _sample_logits_tensor(
    logits_3d: Any,
    *,
    torch_mod: Any,
    f_mod: Any,
    codebook_size: int,
    vocab_size: int,
    temperature_buf: Any,
    top_k_buf: Any,
    top_p_buf: Any,
    do_sample_buf: Any,
    topk_ranks: Any,
    max_k: int,
    out_tok_buf: Any,
) -> None:
    """Graph-safe sampling matching HF `temperature -> top_k -> top_p -> softmax -> multinomial`."""
    raw = logits_3d[:, 0, :].float()
    _mask_reserved_logits(raw, codebook_size, vocab_size)

    scaled = raw / temperature_buf
    effective_k = torch_mod.where(
        top_k_buf > 0,
        top_k_buf,
        torch_mod.full_like(top_k_buf, max_k),
    )
    topk_vals, topk_idx = torch_mod.topk(scaled, max_k)
    topk_mask = topk_ranks < effective_k
    neg_inf_topk = torch_mod.full_like(topk_vals, float("-inf"))
    topk_vals = torch_mod.where(topk_mask, topk_vals, neg_inf_topk)
    scaled = torch_mod.full_like(scaled, float("-inf")).scatter_(1, topk_idx, topk_vals)

    sorted_logits, sorted_idx = torch_mod.sort(scaled, descending=True)
    cumprobs = torch_mod.cumsum(f_mod.softmax(sorted_logits, dim=-1), dim=-1)
    remove = cumprobs > top_p_buf
    remove = f_mod.pad(remove[..., :-1], (1, 0), value=False)
    sorted_logits = torch_mod.where(remove, torch_mod.full_like(sorted_logits, float("-inf")), sorted_logits)
    scaled = torch_mod.full_like(scaled, float("-inf")).scatter_(1, sorted_idx, sorted_logits)

    probs = f_mod.softmax(scaled, dim=-1)
    greedy_toks = torch_mod.argmax(raw, dim=-1)
    sampled_toks = torch_mod.multinomial(probs, 1).squeeze(-1)
    toks = torch_mod.where(do_sample_buf.bool(), sampled_toks, greedy_toks)
    out_tok_buf.copy_(toks)


@dataclass
class _BucketState:
    batch_size: int
    graph: Any | None
    static_cache: Any
    backbone_hidden_buf: Any
    first_cb_token_buf: Any
    output_tokens: Any
    tok_buf: Any
    prefill_input_ids: Any
    prefill_attn: Any
    decode_attn: list[Any]
    temperature_buf: Any
    top_k_buf: Any
    top_p_buf: Any
    do_sample_buf: Any


@dataclass
class _CfgBucketState:
    batch_size: int
    graph: Any | None
    static_cache: Any
    backbone_hidden_buf: Any
    first_cb_token_buf: Any
    prefill_input_ids: Any
    tok2_buf: Any
    output_tokens: Any
    tok_buf: Any
    prefill_attn: Any
    decode_attn: list[Any]
    cfg_scale_buf: Any
    temperature_buf: Any
    top_k_buf: Any
    top_p_buf: Any
    do_sample_buf: Any


class PureBf16FastDepthDecoder:
    """Drop-in `depth_decoder.generate()` and `_depth_decoder_generate_with_cfg()` accelerator keeping weights in native `bfloat16`."""

    def __init__(
        self,
        model: Any,
        *,
        mode: str = "auto",
        max_bucket_batch_size: int = 32,
        torch_mod: Any | None = None,
    ) -> None:
        import torch
        import torch.nn.functional as F
        from transformers import StaticCache
        from transformers.masking_utils import create_causal_mask

        self._torch = torch_mod or torch
        self._F = F
        self._StaticCache = StaticCache
        self._create_causal_mask = create_causal_mask

        self.model = model
        self.depth_decoder = model.depth_decoder
        self.depth_model = self.depth_decoder.model
        self.codebooks_head = self.depth_decoder.codebooks_head
        self.embed_tokens = self.depth_model.embed_tokens
        self.inputs_embeds_projector = self.depth_model.inputs_embeds_projector
        self.backbone_hidden_state_projector = getattr(self.depth_model, "backbone_hidden_state_projector", None)

        cfg = model.config.depth_decoder_config
        self.config = cfg
        self.device = model.device
        self.dtype = next(self.depth_model.parameters()).dtype
        self.hidden_size = int(cfg.hidden_size)
        self.backbone_hidden_size = int(cfg.backbone_hidden_size)
        self.num_codebooks = int(model.config.num_codebooks)
        self.num_decode_codebooks = self.num_codebooks - 1
        self.max_seq = self.num_codebooks + 1
        self.vocab_size = int(cfg.vocab_size)
        self.codec_codebook_size = int(getattr(getattr(model.config, "codec_config", None), "codebook_size", self.vocab_size))
        self.max_bucket_batch_size = max(1, int(max_bucket_batch_size))

        is_cuda = str(self.device).startswith("cuda") and self._torch.cuda.is_available()
        self.requested_mode = str(mode or "auto")
        self.active_mode = resolve_fast_depth_mode(mode, is_cuda=is_cuda)
        self._graph_disabled_reason: str | None = None
        self._cfg_graph_disabled_reason: str | None = None

        self._max_k = min(1024, self.vocab_size)
        self._topk_ranks = self._torch.arange(self._max_k, device=self.device)
        self.prefill_cache_pos = self._torch.arange(2, device=self.device)
        self.decode_cache_positions = [
            self._torch.tensor([2 + i], device=self.device) for i in range(max(0, self.num_decode_codebooks - 1))
        ]
        self.head_prefill_pos = self._torch.tensor([1], device=self.device)
        self.codebook_offsets = [
            self._torch.tensor([i * self.vocab_size], dtype=self._torch.long, device=self.device)
            for i in range(self.num_decode_codebooks)
        ]

        self._graph_buckets: dict[int, _BucketState] = {}
        self._static_buckets: dict[int, _BucketState] = {}
        self._cfg_graph_buckets: dict[int, _CfgBucketState] = {}
        self._cfg_static_buckets: dict[int, _CfgBucketState] = {}
        self._orig_generate = getattr(self.depth_decoder, "generate", None)
        self._orig_generate_with_cfg = getattr(self.model, "_depth_decoder_generate_with_cfg", None)
        self._installed = False
        self.stats: dict[str, int] = {
            "calls": 0,
            "graph_replays": 0,
            "static_runs": 0,
            "graph_fallbacks": 0,
            "cfg_calls": 0,
            "cfg_graph_replays": 0,
            "cfg_static_runs": 0,
            "cfg_graph_fallbacks": 0,
        }

    def _init_cache_layers(self, static_cache: Any, batch_size: int) -> None:
        cfg = self.config
        num_kv_heads = int(getattr(cfg, "num_key_value_heads", cfg.num_attention_heads))
        head_dim = int(getattr(cfg, "head_dim", cfg.hidden_size // cfg.num_attention_heads))
        dummy_k = self._torch.zeros(batch_size, num_kv_heads, 1, head_dim, dtype=self.dtype, device=self.device)
        for layer in static_cache.layers:
            if not getattr(layer, "is_initialized", True):
                layer.lazy_initialization(dummy_k)

    def _make_attn_mask(self, static_cache: Any, input_embeds: Any, cache_position: Any) -> Any:
        return self._create_causal_mask(
            config=self.depth_model.config,
            input_embeds=input_embeds,
            attention_mask=None,
            cache_position=cache_position,
            past_key_values=static_cache,
        )

    def _create_bucket_state(self, bsz: int) -> _BucketState:
        t = self._torch
        static_cache = self._StaticCache(config=self.config, max_cache_len=self.max_seq, batch_size=bsz)
        self._init_cache_layers(static_cache, bsz)

        dummy_prefill = t.zeros(bsz, 2, self.hidden_size, dtype=self.dtype, device=self.device)
        dummy_decode = t.zeros(bsz, 1, self.hidden_size, dtype=self.dtype, device=self.device)
        prefill_attn = self._make_attn_mask(static_cache, dummy_prefill, self.prefill_cache_pos)
        decode_attn = [self._make_attn_mask(static_cache, dummy_decode, pos) for pos in self.decode_cache_positions]

        return _BucketState(
            batch_size=bsz,
            graph=None,
            static_cache=static_cache,
            backbone_hidden_buf=t.zeros(bsz, self.backbone_hidden_size, dtype=self.dtype, device=self.device),
            first_cb_token_buf=t.zeros(bsz, dtype=t.long, device=self.device),
            output_tokens=t.zeros(bsz, self.num_decode_codebooks, dtype=t.long, device=self.device),
            tok_buf=t.zeros(bsz, dtype=t.long, device=self.device),
            prefill_input_ids=t.zeros(bsz, 2, dtype=t.long, device=self.device),
            prefill_attn=prefill_attn,
            decode_attn=decode_attn,
            temperature_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            top_k_buf=t.full((bsz, 1), 50, dtype=t.long, device=self.device),
            top_p_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            do_sample_buf=t.full((bsz,), 1, dtype=t.long, device=self.device),
        )

    def _run_full_loop(self, st: _BucketState) -> None:
        st.prefill_input_ids[:, 0] = 0
        st.prefill_input_ids[:, 1] = st.first_cb_token_buf

        prefill_embeds = self.embed_tokens(st.prefill_input_ids)
        backbone_h = st.backbone_hidden_buf
        if self.backbone_hidden_state_projector is not None:
            backbone_h = self.backbone_hidden_state_projector(backbone_h)
        if backbone_h.dtype != prefill_embeds.dtype:
            backbone_h = backbone_h.to(prefill_embeds.dtype)
        prefill_embeds[:, 0] = backbone_h
        prefill_embeds = self.inputs_embeds_projector(prefill_embeds)

        hidden_states = prefill_embeds
        pos_ids = self.prefill_cache_pos.unsqueeze(0)
        pos_emb = self.depth_model.rotary_emb(hidden_states, pos_ids)
        for layer in self.depth_model.layers:
            hidden_states = _extract_layer_hidden(
                layer(
                    hidden_states,
                    attention_mask=st.prefill_attn,
                    position_ids=pos_ids,
                    past_key_values=st.static_cache,
                    use_cache=True,
                    cache_position=self.prefill_cache_pos,
                    position_embeddings=pos_emb,
                )
            )
        hidden_states = self.depth_model.norm(hidden_states)
        first_logits = self.codebooks_head(hidden_states[:, 1:, :], cache_position=self.head_prefill_pos)
        _sample_logits_tensor(
            first_logits,
            torch_mod=self._torch,
            f_mod=self._F,
            codebook_size=self.codec_codebook_size,
            vocab_size=self.vocab_size,
            temperature_buf=st.temperature_buf,
            top_k_buf=st.top_k_buf,
            top_p_buf=st.top_p_buf,
            do_sample_buf=st.do_sample_buf,
            topk_ranks=self._topk_ranks,
            max_k=self._max_k,
            out_tok_buf=st.tok_buf,
        )
        st.tok_buf.clamp_(0, self.vocab_size - 1)
        st.output_tokens[:, 0] = st.tok_buf

        embed_max_idx = self.num_codebooks * self.vocab_size - 1
        for cb_idx in range(1, self.num_decode_codebooks):
            offset_tok = (st.tok_buf + self.codebook_offsets[cb_idx]).unsqueeze(1).clamp_(0, embed_max_idx)
            emb = self.inputs_embeds_projector(self.embed_tokens(offset_tok))
            cache_pos = self.decode_cache_positions[cb_idx - 1]
            d_pos_ids = cache_pos.unsqueeze(0)
            d_pos_emb = self.depth_model.rotary_emb(emb, d_pos_ids)
            hidden_states = emb
            attn = st.decode_attn[cb_idx - 1]
            for layer in self.depth_model.layers:
                hidden_states = _extract_layer_hidden(
                    layer(
                        hidden_states,
                        attention_mask=attn,
                        position_ids=d_pos_ids,
                        past_key_values=st.static_cache,
                        use_cache=True,
                        cache_position=cache_pos,
                        position_embeddings=d_pos_emb,
                    )
                )
            hidden_states = self.depth_model.norm(hidden_states)
            logits = self.codebooks_head(hidden_states, cache_position=cache_pos)
            _sample_logits_tensor(
                logits,
                torch_mod=self._torch,
                f_mod=self._F,
                codebook_size=self.codec_codebook_size,
                vocab_size=self.vocab_size,
                temperature_buf=st.temperature_buf,
                top_k_buf=st.top_k_buf,
                top_p_buf=st.top_p_buf,
                do_sample_buf=st.do_sample_buf,
                topk_ranks=self._topk_ranks,
                max_k=self._max_k,
                out_tok_buf=st.tok_buf,
            )
            st.tok_buf.clamp_(0, self.vocab_size - 1)
            st.output_tokens[:, cb_idx] = st.tok_buf

    def _read_gen_params(self) -> tuple[float, int, float, int]:
        gc = self.depth_decoder.generation_config
        do_sample = 1 if bool(getattr(gc, "do_sample", True)) else 0
        raw_temp = getattr(gc, "temperature", 1.0)
        temp = float(1.0 if raw_temp is None else raw_temp)
        if temp <= 0.0:
            do_sample = 0
            temp = 1.0
        raw_k = getattr(gc, "top_k", 0)
        top_k = min(self._max_k, max(0, int(0 if raw_k is None else raw_k)))
        raw_p = getattr(gc, "top_p", 1.0)
        top_p = float(1.0 if raw_p is None else raw_p)
        top_p = min(1.0, max(1e-5, top_p))
        return temp, top_k, top_p, do_sample

    def _fill_bucket_inputs(self, st: _BucketState, input_ids: Any, backbone_hidden: Any) -> int:
        actual = int(input_ids.shape[0])
        bhs = backbone_hidden
        if bhs.dtype != self.dtype:
            bhs = bhs.to(self.dtype)
        st.backbone_hidden_buf[:actual].copy_(bhs)
        st.first_cb_token_buf[:actual].copy_(input_ids[:, 1])
        if actual < st.batch_size:
            st.backbone_hidden_buf[actual:].zero_()
            st.first_cb_token_buf[actual:].zero_()

        temp, top_k, top_p, do_sample = self._read_gen_params()
        st.temperature_buf.fill_(temp)
        st.top_k_buf.fill_(top_k)
        st.top_p_buf.fill_(top_p)
        st.do_sample_buf.fill_(do_sample)
        return actual

    def _get_or_capture_graph(self, bucket: int) -> _BucketState:
        st = self._graph_buckets.get(bucket)
        if st is not None:
            return st
        t = self._torch
        st = self._create_bucket_state(bucket)
        with t.inference_mode():
            for _ in range(2):
                st.static_cache.reset()
                self._run_full_loop(st)
            t.cuda.synchronize(device=self.device)
            stream = t.cuda.Stream(device=self.device)
            stream.wait_stream(t.cuda.current_stream(device=self.device))
            with t.cuda.stream(stream):
                graph = t.cuda.CUDAGraph()
                st.static_cache.reset()
                self._run_full_loop(st)
                t.cuda.synchronize(device=self.device)
                st.static_cache.reset()
                with t.cuda.graph(graph):
                    self._run_full_loop(st)
            t.cuda.current_stream(device=self.device).wait_stream(stream)
            t.cuda.synchronize(device=self.device)
        st.graph = graph
        self._graph_buckets[bucket] = st
        _LOG.info("PureBf16FastDepthDecoder captured CUDA graph bucket=%d (weights stay %s)", bucket, self.dtype)
        return st

    def _get_static_state(self, batch_size: int) -> _BucketState:
        st = self._static_buckets.get(batch_size)
        if st is None:
            st = self._create_bucket_state(batch_size)
            self._static_buckets[batch_size] = st
        return st

    def generate_fast(
        self,
        *,
        input_ids: Any,
        backbone_last_hidden_state: Any,
        suppress_tokens: Any = None,
        **_kwargs: Any,
    ) -> Any:
        _ = suppress_tokens  # reserved codec mask `[codec_codebook_size:vocab_size]` is always enforced
        actual = int(input_ids.shape[0])
        self.stats["calls"] += 1

        use_graph = self.active_mode == "cudagraph" and self._graph_disabled_reason is None
        bucket = next_power_of_two_bucket(actual, max_bucket=self.max_bucket_batch_size) if use_graph else None

        if use_graph and bucket is not None:
            try:
                st = self._get_or_capture_graph(bucket)
                self._fill_bucket_inputs(st, input_ids, backbone_last_hidden_state)
                st.graph.replay()
                self.stats["graph_replays"] += 1
                gen_cbs = st.output_tokens[:actual].to(input_ids.dtype)
                return self._torch.cat([input_ids, gen_cbs], dim=-1)
            except Exception as exc:
                self._graph_disabled_reason = repr(exc)
                self.stats["graph_fallbacks"] += 1
                self.active_mode = "static_loop"
                _LOG.warning(
                    "PureBf16FastDepthDecoder CUDA graph failed (%r); falling back to pure-bf16 static_loop",
                    exc,
                )

        st = self._get_static_state(actual)
        self._fill_bucket_inputs(st, input_ids, backbone_last_hidden_state)
        st.static_cache.reset()
        with self._torch.inference_mode():
            self._run_full_loop(st)
        self.stats["static_runs"] += 1
        gen_cbs = st.output_tokens[:actual].to(input_ids.dtype)
        return self._torch.cat([input_ids, gen_cbs], dim=-1)

    def _create_cfg_bucket_state(self, bsz: int) -> _CfgBucketState:
        t = self._torch
        double_b = 2 * bsz
        static_cache = self._StaticCache(config=self.config, max_cache_len=self.max_seq, batch_size=double_b)
        self._init_cache_layers(static_cache, double_b)

        dummy_prefill = t.zeros(double_b, 2, self.hidden_size, dtype=self.dtype, device=self.device)
        dummy_decode = t.zeros(double_b, 1, self.hidden_size, dtype=self.dtype, device=self.device)
        prefill_attn = self._make_attn_mask(static_cache, dummy_prefill, self.prefill_cache_pos)
        decode_attn = [self._make_attn_mask(static_cache, dummy_decode, pos) for pos in self.decode_cache_positions]

        return _CfgBucketState(
            batch_size=bsz,
            graph=None,
            static_cache=static_cache,
            backbone_hidden_buf=t.zeros(double_b, self.backbone_hidden_size, dtype=self.dtype, device=self.device),
            first_cb_token_buf=t.zeros(double_b, dtype=t.long, device=self.device),
            prefill_input_ids=t.zeros(double_b, 2, dtype=t.long, device=self.device),
            tok2_buf=t.zeros(double_b, 1, dtype=t.long, device=self.device),
            output_tokens=t.zeros(bsz, self.num_decode_codebooks, dtype=t.long, device=self.device),
            tok_buf=t.zeros(bsz, dtype=t.long, device=self.device),
            prefill_attn=prefill_attn,
            decode_attn=decode_attn,
            cfg_scale_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            temperature_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            top_k_buf=t.full((bsz, 1), 50, dtype=t.long, device=self.device),
            top_p_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            do_sample_buf=t.full((bsz,), 1, dtype=t.long, device=self.device),
        )

    def _run_cfg_full_loop(self, st: _CfgBucketState) -> None:
        b = st.batch_size
        st.prefill_input_ids[:, 0] = 0
        st.prefill_input_ids[:, 1] = st.first_cb_token_buf

        prefill_embeds = self.embed_tokens(st.prefill_input_ids)
        backbone_h = st.backbone_hidden_buf
        if self.backbone_hidden_state_projector is not None:
            backbone_h = self.backbone_hidden_state_projector(backbone_h)
        if backbone_h.dtype != prefill_embeds.dtype:
            backbone_h = backbone_h.to(prefill_embeds.dtype)
        prefill_embeds[:, 0] = backbone_h
        prefill_embeds = self.inputs_embeds_projector(prefill_embeds)

        hidden_states = prefill_embeds
        pos_ids = self.prefill_cache_pos.unsqueeze(0)
        pos_emb = self.depth_model.rotary_emb(hidden_states, pos_ids)
        for layer in self.depth_model.layers:
            hidden_states = _extract_layer_hidden(
                layer(
                    hidden_states,
                    attention_mask=st.prefill_attn,
                    position_ids=pos_ids,
                    past_key_values=st.static_cache,
                    use_cache=True,
                    cache_position=self.prefill_cache_pos,
                    position_embeddings=pos_emb,
                )
            )
        hidden_states = self.depth_model.norm(hidden_states)
        first_logits = self.codebooks_head(hidden_states[:, 1:, :], cache_position=self.head_prefill_pos)
        cond_l = first_logits[:b, :, :].float()
        uncond_l = first_logits[b:, :, :].float()
        cfg_l = uncond_l + st.cfg_scale_buf.unsqueeze(1) * (cond_l - uncond_l)
        _sample_logits_tensor(
            cfg_l,
            torch_mod=self._torch,
            f_mod=self._F,
            codebook_size=self.codec_codebook_size,
            vocab_size=self.vocab_size,
            temperature_buf=st.temperature_buf,
            top_k_buf=st.top_k_buf,
            top_p_buf=st.top_p_buf,
            do_sample_buf=st.do_sample_buf,
            topk_ranks=self._topk_ranks,
            max_k=self._max_k,
            out_tok_buf=st.tok_buf,
        )
        st.tok_buf.clamp_(0, self.vocab_size - 1)
        st.output_tokens[:, 0] = st.tok_buf

        embed_max_idx = self.num_codebooks * self.vocab_size - 1
        for cb_idx in range(1, self.num_decode_codebooks):
            offset_single = (st.tok_buf + self.codebook_offsets[cb_idx]).clamp_(0, embed_max_idx)
            st.tok2_buf[:b, 0].copy_(offset_single)
            st.tok2_buf[b:, 0].copy_(offset_single)
            emb = self.inputs_embeds_projector(self.embed_tokens(st.tok2_buf))
            cache_pos = self.decode_cache_positions[cb_idx - 1]
            d_pos_ids = cache_pos.unsqueeze(0)
            d_pos_emb = self.depth_model.rotary_emb(emb, d_pos_ids)
            hidden_states = emb
            attn = st.decode_attn[cb_idx - 1]
            for layer in self.depth_model.layers:
                hidden_states = _extract_layer_hidden(
                    layer(
                        hidden_states,
                        attention_mask=attn,
                        position_ids=d_pos_ids,
                        past_key_values=st.static_cache,
                        use_cache=True,
                        cache_position=cache_pos,
                        position_embeddings=d_pos_emb,
                    )
                )
            hidden_states = self.depth_model.norm(hidden_states)
            logits = self.codebooks_head(hidden_states, cache_position=cache_pos)
            cond_l = logits[:b, :, :].float()
            uncond_l = logits[b:, :, :].float()
            cfg_l = uncond_l + st.cfg_scale_buf.unsqueeze(1) * (cond_l - uncond_l)
            _sample_logits_tensor(
                cfg_l,
                torch_mod=self._torch,
                f_mod=self._F,
                codebook_size=self.codec_codebook_size,
                vocab_size=self.vocab_size,
                temperature_buf=st.temperature_buf,
                top_k_buf=st.top_k_buf,
                top_p_buf=st.top_p_buf,
                do_sample_buf=st.do_sample_buf,
                topk_ranks=self._topk_ranks,
                max_k=self._max_k,
                out_tok_buf=st.tok_buf,
            )
            st.tok_buf.clamp_(0, self.vocab_size - 1)
            st.output_tokens[:, cb_idx] = st.tok_buf

    def _fill_cfg_bucket_inputs(
        self,
        st: _CfgBucketState,
        input_ids: Any,
        cond_hidden: Any,
        uncond_hidden: Any,
        cfg_scale: float,
    ) -> int:
        actual = int(input_ids.shape[0])
        b = st.batch_size
        ch = cond_hidden.to(self.dtype) if cond_hidden.dtype != self.dtype else cond_hidden
        uh = uncond_hidden.to(self.dtype) if uncond_hidden.dtype != self.dtype else uncond_hidden
        st.backbone_hidden_buf[:actual].copy_(ch)
        st.backbone_hidden_buf[b : b + actual].copy_(uh)
        st.first_cb_token_buf[:actual].copy_(input_ids[:, 1])
        st.first_cb_token_buf[b : b + actual].copy_(input_ids[:, 1])
        if actual < b:
            st.backbone_hidden_buf[actual:b].zero_()
            st.backbone_hidden_buf[b + actual : 2 * b].zero_()
            st.first_cb_token_buf[actual:b].zero_()
            st.first_cb_token_buf[b + actual : 2 * b].zero_()

        st.cfg_scale_buf.fill_(float(cfg_scale))
        temp, top_k, top_p, do_sample = self._read_gen_params()
        st.temperature_buf.fill_(temp)
        st.top_k_buf.fill_(top_k)
        st.top_p_buf.fill_(top_p)
        st.do_sample_buf.fill_(do_sample)
        return actual

    def _get_or_capture_cfg_graph(self, bucket: int) -> _CfgBucketState:
        st = self._cfg_graph_buckets.get(bucket)
        if st is not None:
            return st
        t = self._torch
        st = self._create_cfg_bucket_state(bucket)
        with t.inference_mode():
            for _ in range(2):
                st.static_cache.reset()
                self._run_cfg_full_loop(st)
            t.cuda.synchronize(device=self.device)
            stream = t.cuda.Stream(device=self.device)
            stream.wait_stream(t.cuda.current_stream(device=self.device))
            with t.cuda.stream(stream):
                graph = t.cuda.CUDAGraph()
                st.static_cache.reset()
                self._run_cfg_full_loop(st)
                t.cuda.synchronize(device=self.device)
                st.static_cache.reset()
                with t.cuda.graph(graph):
                    self._run_cfg_full_loop(st)
            t.cuda.current_stream(device=self.device).wait_stream(stream)
            t.cuda.synchronize(device=self.device)
        st.graph = graph
        self._cfg_graph_buckets[bucket] = st
        _LOG.info("PureBf16FastDepthDecoder captured CFG CUDA graph bucket=%d (2B=%d, weights stay %s)", bucket, 2 * bucket, self.dtype)
        return st

    def _get_cfg_static_state(self, batch_size: int) -> _CfgBucketState:
        st = self._cfg_static_buckets.get(batch_size)
        if st is None:
            st = self._create_cfg_bucket_state(batch_size)
            self._cfg_static_buckets[batch_size] = st
        return st

    def generate_fast_with_cfg(
        self,
        depth_decoder_input_ids: Any,
        cond_backbone_hidden_state: Any,
        uncond_backbone_hidden_state: Any,
        cfg_scale: float = 1.0,
        **_kwargs: Any,
    ) -> Any:
        actual = int(depth_decoder_input_ids.shape[0])
        self.stats["cfg_calls"] += 1

        use_graph = self.active_mode == "cudagraph" and self._cfg_graph_disabled_reason is None
        bucket = next_power_of_two_bucket(actual, max_bucket=self.max_bucket_batch_size) if use_graph else None

        if use_graph and bucket is not None:
            try:
                st = self._get_or_capture_cfg_graph(bucket)
                self._fill_cfg_bucket_inputs(
                    st, depth_decoder_input_ids, cond_backbone_hidden_state, uncond_backbone_hidden_state, cfg_scale
                )
                st.graph.replay()
                self.stats["cfg_graph_replays"] += 1
                gen_cbs = st.output_tokens[:actual].to(depth_decoder_input_ids.dtype)
                return self._torch.cat([depth_decoder_input_ids, gen_cbs], dim=-1)
            except Exception as exc:
                self._cfg_graph_disabled_reason = repr(exc)
                self.stats["cfg_graph_fallbacks"] += 1
                _LOG.warning(
                    "PureBf16FastDepthDecoder CFG CUDA graph failed (%r); falling back to pure-bf16 CFG static_loop",
                    exc,
                )

        st = self._get_cfg_static_state(actual)
        self._fill_cfg_bucket_inputs(
            st, depth_decoder_input_ids, cond_backbone_hidden_state, uncond_backbone_hidden_state, cfg_scale
        )
        st.static_cache.reset()
        with self._torch.inference_mode():
            self._run_cfg_full_loop(st)
        self.stats["cfg_static_runs"] += 1
        gen_cbs = st.output_tokens[:actual].to(depth_decoder_input_ids.dtype)
        return self._torch.cat([depth_decoder_input_ids, gen_cbs], dim=-1)

    def install(self) -> None:
        if self._installed or self.active_mode == "off":
            return
        self.depth_decoder.generate = self.generate_fast
        if self._orig_generate_with_cfg is not None:
            self.model._depth_decoder_generate_with_cfg = self.generate_fast_with_cfg
        self._installed = True

    def uninstall(self) -> None:
        if self._installed and self._orig_generate is not None:
            self.depth_decoder.generate = self._orig_generate
        if self._installed and self._orig_generate_with_cfg is not None:
            self.model._depth_decoder_generate_with_cfg = self._orig_generate_with_cfg
        self._installed = False
        self._graph_buckets.clear()
        self._static_buckets.clear()
        self._cfg_graph_buckets.clear()
        self._cfg_static_buckets.clear()


def install_fast_depth_decoder(
    model: Any,
    *,
    mode: str | None = None,
    max_bucket_batch_size: int = 32,
) -> PureBf16FastDepthDecoder | None:
    """Attach a reversible pure-bf16 fast depth decoder to `model.depth_decoder`."""
    try:
        import torch
    except Exception:
        return None
    dev = str(getattr(model, "device", "cpu"))
    is_cuda = dev.startswith("cuda") and torch.cuda.is_available()
    eff_mode = resolve_fast_depth_mode(mode, is_cuda=is_cuda)
    if eff_mode == "off":
        return None
    if not hasattr(model, "depth_decoder") or not hasattr(model.depth_decoder, "codebooks_head"):
        return None
    accel = PureBf16FastDepthDecoder(
        model,
        mode=eff_mode,
        max_bucket_batch_size=max_bucket_batch_size,
        torch_mod=torch,
    )
    accel.install()
    return accel
