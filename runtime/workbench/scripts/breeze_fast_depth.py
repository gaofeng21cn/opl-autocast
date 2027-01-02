#!/usr/bin/env python3
"""Pure-bfloat16 fast depth decoder for Breeze TTS 2 (`single_turn`, `two_turn`, and `cfg>1.0`).

Keeps ALL model weights in native `bfloat16` (casting only per-step output logits to `float32`)
so `cfg=1.0` and `cross_lingual_edit (cfg=4.0)` interleave safely inside shared workers.
Controlled via `OPL_BREEZE_FAST_DEPTH=auto|cudagraph|static_loop|off`.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from workbench_core.node_config import get_setting as _v4_cfg_get

_LOG = logging.getLogger(__name__)


def resolve_fast_depth_mode(raw: str | None = None, *, is_cuda: bool = False) -> str:
    val = str(raw if raw is not None else _v4_cfg_get("breeze_fast_depth", "auto")).strip().lower()
    if val in ("0", "off", "false", "none", "eager"): return "off"
    if val in ("static", "static_loop", "loop"): return "static_loop"
    return "cudagraph" if is_cuda else "static_loop"


def next_power_of_two_bucket(batch_size: int, *, max_bucket: int = 32) -> int | None:
    bs = max(1, int(batch_size))
    return None if bs > int(max_bucket) else (1 << (bs - 1).bit_length())


def _sample_logits_tensor(
    logits_3d: Any, *, torch_mod: Any, f_mod: Any, codebook_size: int, vocab_size: int,
    temperature_buf: Any, top_k_buf: Any, top_p_buf: Any, do_sample_buf: Any,
    topk_ranks: Any, max_k: int, out_tok_buf: Any,
) -> None:
    raw = logits_3d[:, 0, :].float()
    if codebook_size < vocab_size:
        raw[..., codebook_size:vocab_size] = float("-inf")
    scaled = raw / temperature_buf
    eff_k = torch_mod.where(top_k_buf > 0, top_k_buf, torch_mod.full_like(top_k_buf, max_k))
    tk_vals, tk_idx = torch_mod.topk(scaled, max_k)
    tk_vals = torch_mod.where(topk_ranks < eff_k, tk_vals, torch_mod.full_like(tk_vals, float("-inf")))
    scaled = torch_mod.full_like(scaled, float("-inf")).scatter_(1, tk_idx, tk_vals)
    sorted_l, sorted_i = torch_mod.sort(scaled, descending=True)
    rem = f_mod.pad((torch_mod.cumsum(f_mod.softmax(sorted_l, dim=-1), dim=-1) > top_p_buf)[..., :-1], (1, 0), value=False)
    sorted_l = torch_mod.where(rem, torch_mod.full_like(sorted_l, float("-inf")), sorted_l)
    scaled = torch_mod.full_like(scaled, float("-inf")).scatter_(1, sorted_i, sorted_l)
    out_tok_buf.copy_(torch_mod.where(do_sample_buf.bool(), torch_mod.multinomial(f_mod.softmax(scaled, dim=-1), 1).squeeze(-1), torch_mod.argmax(raw, dim=-1)))


@dataclass
class _BucketState:
    batch_size: int
    is_cfg: bool
    graph: Any | None
    static_cache: Any
    backbone_hidden_buf: Any
    first_cb_token_buf: Any
    prefill_input_ids: Any
    tok2_buf: Any | None
    output_tokens: Any
    tok_buf: Any
    prefill_attn: Any
    decode_attn: list[Any]
    cfg_scale_buf: Any | None
    temperature_buf: Any
    top_k_buf: Any
    top_p_buf: Any
    do_sample_buf: Any


class PureBf16FastDepthDecoder:
    """Drop-in pure-bf16 `depth_decoder.generate()` and `_depth_decoder_generate_with_cfg()` accelerator."""

    def __init__(self, model: Any, *, mode: str = "auto", max_bucket_batch_size: int = 32, torch_mod: Any | None = None) -> None:
        import torch, torch.nn.functional as F
        from transformers import StaticCache
        from transformers.masking_utils import create_causal_mask

        self._torch, self._F, self._StaticCache, self._create_causal_mask = (torch_mod or torch), F, StaticCache, create_causal_mask
        self.model, self.depth_decoder = model, model.depth_decoder
        self.depth_model, self.codebooks_head = self.depth_decoder.model, self.depth_decoder.codebooks_head
        self.embed_tokens, self.inputs_embeds_projector = self.depth_model.embed_tokens, self.depth_model.inputs_embeds_projector
        self.backbone_hidden_state_projector = getattr(self.depth_model, "backbone_hidden_state_projector", None)
        cfg = self.config = model.config.depth_decoder_config
        self.device, self.dtype = model.device, next(self.depth_model.parameters()).dtype
        self.hidden_size, self.backbone_hidden_size = int(cfg.hidden_size), int(cfg.backbone_hidden_size)
        self.num_codebooks = int(model.config.num_codebooks)
        self.num_decode_codebooks = self.num_codebooks - 1
        self.max_seq, self.vocab_size = self.num_codebooks + 1, int(cfg.vocab_size)
        self.codec_codebook_size = int(getattr(getattr(model.config, "codec_config", None), "codebook_size", self.vocab_size))
        self.max_bucket_batch_size = max(1, int(max_bucket_batch_size))
        is_cuda = str(self.device).startswith("cuda") and self._torch.cuda.is_available()
        self.requested_mode, self.active_mode = str(mode or "auto"), resolve_fast_depth_mode(mode, is_cuda=is_cuda)
        self._graph_disabled_reason: dict[bool, str | None] = {False: None, True: None}
        self._max_k = min(1024, self.vocab_size)
        self._topk_ranks = self._torch.arange(self._max_k, device=self.device)
        self.prefill_cache_pos = self._torch.arange(2, device=self.device)
        self.decode_cache_positions = [self._torch.tensor([2 + i], device=self.device) for i in range(max(0, self.num_decode_codebooks - 1))]
        self.head_prefill_pos = self._torch.tensor([1], device=self.device)
        self.codebook_offsets = [self._torch.tensor([i * self.vocab_size], dtype=self._torch.long, device=self.device) for i in range(self.num_decode_codebooks)]
        self._buckets: dict[tuple[bool, bool, int], _BucketState] = {}  # (is_cfg, is_graph, size)
        self._orig_generate = getattr(self.depth_decoder, "generate", None)
        self._orig_generate_with_cfg = getattr(self.model, "_depth_decoder_generate_with_cfg", None)
        self._installed = False
        self.stats: dict[str, int] = {"calls": 0, "graph_replays": 0, "static_runs": 0, "graph_fallbacks": 0, "cfg_calls": 0, "cfg_graph_replays": 0, "cfg_static_runs": 0, "cfg_graph_fallbacks": 0}

    def _create_bucket_state(self, bsz: int, *, is_cfg: bool) -> _BucketState:
        t, cfg, eff_b = self._torch, self.config, (2 * bsz if is_cfg else bsz)
        sc = self._StaticCache(config=cfg, max_cache_len=self.max_seq, batch_size=eff_b)
        n_kv, hd = int(getattr(cfg, "num_key_value_heads", cfg.num_attention_heads)), int(getattr(cfg, "head_dim", cfg.hidden_size // cfg.num_attention_heads))
        dk = t.zeros(eff_b, n_kv, 1, hd, dtype=self.dtype, device=self.device)
        for layer in sc.layers:
            if not getattr(layer, "is_initialized", True): layer.lazy_initialization(dk)
        mk = lambda em, cp: self._create_causal_mask(config=self.depth_model.config, input_embeds=em, attention_mask=None, cache_position=cp, past_key_values=sc)
        pre_d, dec_d = t.zeros(eff_b, 2, self.hidden_size, dtype=self.dtype, device=self.device), t.zeros(eff_b, 1, self.hidden_size, dtype=self.dtype, device=self.device)
        return _BucketState(
            batch_size=bsz, is_cfg=is_cfg, graph=None, static_cache=sc,
            backbone_hidden_buf=t.zeros(eff_b, self.backbone_hidden_size, dtype=self.dtype, device=self.device),
            first_cb_token_buf=t.zeros(eff_b, dtype=t.long, device=self.device),
            prefill_input_ids=t.zeros(eff_b, 2, dtype=t.long, device=self.device),
            tok2_buf=t.zeros(eff_b, 1, dtype=t.long, device=self.device) if is_cfg else None,
            output_tokens=t.zeros(bsz, self.num_decode_codebooks, dtype=t.long, device=self.device),
            tok_buf=t.zeros(bsz, dtype=t.long, device=self.device),
            prefill_attn=mk(pre_d, self.prefill_cache_pos), decode_attn=[mk(dec_d, p) for p in self.decode_cache_positions],
            cfg_scale_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device) if is_cfg else None,
            temperature_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            top_k_buf=t.full((bsz, 1), 50, dtype=t.long, device=self.device),
            top_p_buf=t.full((bsz, 1), 1.0, dtype=t.float32, device=self.device),
            do_sample_buf=t.full((bsz,), 1, dtype=t.long, device=self.device),
        )

    def _step_layers(self, st: _BucketState, hs: Any, attn: Any, pos: Any) -> Any:
        pids = pos.unsqueeze(0); pe = self.depth_model.rotary_emb(hs, pids)
        for layer in self.depth_model.layers:
            out = layer(hs, attention_mask=attn, position_ids=pids, past_key_values=st.static_cache, use_cache=True, cache_position=pos, position_embeddings=pe)
            hs = out[0] if isinstance(out, tuple) else out
        return self.depth_model.norm(hs)

    def _sample_step(self, st: _BucketState, logits: Any, cb_idx: int) -> None:
        if st.is_cfg and st.cfg_scale_buf is not None:
            b = st.batch_size; cl, ul = logits[:b].float(), logits[b:].float()
            logits = ul + st.cfg_scale_buf.unsqueeze(1) * (cl - ul)
        _sample_logits_tensor(logits, torch_mod=self._torch, f_mod=self._F, codebook_size=self.codec_codebook_size, vocab_size=self.vocab_size, temperature_buf=st.temperature_buf, top_k_buf=st.top_k_buf, top_p_buf=st.top_p_buf, do_sample_buf=st.do_sample_buf, topk_ranks=self._topk_ranks, max_k=self._max_k, out_tok_buf=st.tok_buf)
        st.tok_buf.clamp_(0, self.vocab_size - 1); st.output_tokens[:, cb_idx] = st.tok_buf

    def _run_full_loop(self, st: _BucketState) -> None:
        st.prefill_input_ids[:, 0] = 0; st.prefill_input_ids[:, 1] = st.first_cb_token_buf
        pre_emb = self.embed_tokens(st.prefill_input_ids)
        bh = self.backbone_hidden_state_projector(st.backbone_hidden_buf) if self.backbone_hidden_state_projector is not None else st.backbone_hidden_buf
        pre_emb[:, 0] = bh.to(pre_emb.dtype) if bh.dtype != pre_emb.dtype else bh
        hs = self._step_layers(st, self.inputs_embeds_projector(pre_emb), st.prefill_attn, self.prefill_cache_pos)
        self._sample_step(st, self.codebooks_head(hs[:, 1:, :], cache_position=self.head_prefill_pos), 0)
        max_idx, b = self.num_codebooks * self.vocab_size - 1, st.batch_size
        for cb_idx in range(1, self.num_decode_codebooks):
            tok_off = (st.tok_buf + self.codebook_offsets[cb_idx]).clamp_(0, max_idx)
            if st.is_cfg and st.tok2_buf is not None:
                st.tok2_buf[:b, 0].copy_(tok_off); st.tok2_buf[b:, 0].copy_(tok_off); inp_tok = st.tok2_buf
            else: inp_tok = tok_off.unsqueeze(1)
            cp = self.decode_cache_positions[cb_idx - 1]
            hs = self._step_layers(st, self.inputs_embeds_projector(self.embed_tokens(inp_tok)), st.decode_attn[cb_idx - 1], cp)
            self._sample_step(st, self.codebooks_head(hs, cache_position=cp), cb_idx)

    def _fill_inputs(self, st: _BucketState, input_ids: Any, cond_h: Any, uncond_h: Any = None, cfg_scale: float = 1.0) -> int:
        actual, b = int(input_ids.shape[0]), st.batch_size
        ch = cond_h.to(self.dtype) if cond_h.dtype != self.dtype else cond_h
        st.backbone_hidden_buf[:actual].copy_(ch); st.first_cb_token_buf[:actual].copy_(input_ids[:, 1])
        if actual < b: st.backbone_hidden_buf[actual:b].zero_(); st.first_cb_token_buf[actual:b].zero_()
        if st.is_cfg and uncond_h is not None and st.cfg_scale_buf is not None:
            uh = uncond_h.to(self.dtype) if uncond_h.dtype != self.dtype else uncond_h
            st.backbone_hidden_buf[b : b + actual].copy_(uh); st.first_cb_token_buf[b : b + actual].copy_(input_ids[:, 1])
            if actual < b: st.backbone_hidden_buf[b + actual : 2 * b].zero_(); st.first_cb_token_buf[b + actual : 2 * b].zero_()
            st.cfg_scale_buf.fill_(float(cfg_scale))
        gc = self.depth_decoder.generation_config
        do_s, raw_t = (1 if bool(getattr(gc, "do_sample", True)) else 0), getattr(gc, "temperature", 1.0)
        temp = float(1.0 if raw_t is None else raw_t)
        if temp <= 0.0: do_s, temp = 0, 1.0
        st.temperature_buf.fill_(temp); st.do_sample_buf.fill_(do_s)
        st.top_k_buf.fill_(min(self._max_k, max(0, int(0 if getattr(gc, "top_k", 0) is None else getattr(gc, "top_k", 0)))))
        st.top_p_buf.fill_(min(1.0, max(1e-5, float(1.0 if getattr(gc, "top_p", 1.0) is None else getattr(gc, "top_p", 1.0)))))
        return actual

    def _get_or_capture_graph(self, bucket: int, *, is_cfg: bool) -> _BucketState:
        key = (is_cfg, True, bucket)
        if (st := self._buckets.get(key)) is not None: return st
        t, st = self._torch, self._create_bucket_state(bucket, is_cfg=is_cfg)
        with t.inference_mode():
            for _ in range(2): st.static_cache.reset(); self._run_full_loop(st)
            t.cuda.synchronize(device=self.device)
            stream = t.cuda.Stream(device=self.device); stream.wait_stream(t.cuda.current_stream(device=self.device))
            with t.cuda.stream(stream):
                g = t.cuda.CUDAGraph(); st.static_cache.reset(); self._run_full_loop(st); t.cuda.synchronize(device=self.device)
                st.static_cache.reset()
                with t.cuda.graph(g): self._run_full_loop(st)
            t.cuda.current_stream(device=self.device).wait_stream(stream); t.cuda.synchronize(device=self.device)
        st.graph = g; self._buckets[key] = st
        _LOG.info("PureBf16FastDepthDecoder captured %sgraph bucket=%d (weights %s)", "CFG " if is_cfg else "", bucket, self.dtype)
        return st

    def _dispatch(self, input_ids: Any, cond_h: Any, uncond_h: Any = None, cfg_scale: float = 1.0, *, is_cfg: bool) -> Any:
        actual, pfx = int(input_ids.shape[0]), ("cfg_" if is_cfg else "")
        self.stats[f"{pfx}calls"] += 1
        use_g = self.active_mode == "cudagraph" and self._graph_disabled_reason[is_cfg] is None
        bucket = next_power_of_two_bucket(actual, max_bucket=self.max_bucket_batch_size) if use_g else None
        if use_g and bucket is not None:
            try:
                st = self._get_or_capture_graph(bucket, is_cfg=is_cfg)
                self._fill_inputs(st, input_ids, cond_h, uncond_h, cfg_scale); st.graph.replay()
                self.stats[f"{pfx}graph_replays"] += 1
                return self._torch.cat([input_ids, st.output_tokens[:actual].to(input_ids.dtype)], dim=-1)
            except Exception as exc:
                self._graph_disabled_reason[is_cfg] = repr(exc); self.stats[f"{pfx}graph_fallbacks"] += 1
                if not is_cfg: self.active_mode = "static_loop"
                _LOG.warning("PureBf16FastDepthDecoder %sCUDA graph failed (%r); falling back to static_loop", "CFG " if is_cfg else "", exc)
        st = self._buckets.get((is_cfg, False, actual))
        if st is None: st = self._buckets.setdefault((is_cfg, False, actual), self._create_bucket_state(actual, is_cfg=is_cfg))
        self._fill_inputs(st, input_ids, cond_h, uncond_h, cfg_scale); st.static_cache.reset()
        with self._torch.inference_mode(): self._run_full_loop(st)
        self.stats[f"{pfx}static_runs"] += 1
        return self._torch.cat([input_ids, st.output_tokens[:actual].to(input_ids.dtype)], dim=-1)

    def generate_fast(self, *, input_ids: Any, backbone_last_hidden_state: Any, suppress_tokens: Any = None, **_kw: Any) -> Any:
        _ = suppress_tokens
        return self._dispatch(input_ids, backbone_last_hidden_state, is_cfg=False)

    def generate_fast_with_cfg(self, depth_decoder_input_ids: Any, cond_backbone_hidden_state: Any, uncond_backbone_hidden_state: Any, cfg_scale: float = 1.0, **_kw: Any) -> Any:
        return self._dispatch(depth_decoder_input_ids, cond_backbone_hidden_state, uncond_backbone_hidden_state, cfg_scale, is_cfg=True)

    def install(self) -> None:
        if self._installed or self.active_mode == "off": return
        self.depth_decoder.generate = self.generate_fast
        if self._orig_generate_with_cfg is not None: self.model._depth_decoder_generate_with_cfg = self.generate_fast_with_cfg
        self._installed = True

    def uninstall(self) -> None:
        if self._installed and self._orig_generate is not None: self.depth_decoder.generate = self._orig_generate
        if self._installed and self._orig_generate_with_cfg is not None: self.model._depth_decoder_generate_with_cfg = self._orig_generate_with_cfg
        self._installed = False; self._buckets.clear()


def install_fast_depth_decoder(model: Any, *, mode: str | None = None, max_bucket_batch_size: int = 32) -> PureBf16FastDepthDecoder | None:
    try: import torch
    except Exception: return None
    is_cuda = str(getattr(model, "device", "cpu")).startswith("cuda") and torch.cuda.is_available()
    eff = resolve_fast_depth_mode(mode, is_cuda=is_cuda)
    if eff == "off" or not hasattr(model, "depth_decoder") or not hasattr(model.depth_decoder, "codebooks_head"): return None
    accel = PureBf16FastDepthDecoder(model, mode=eff, max_bucket_batch_size=max_bucket_batch_size, torch_mod=torch)
    accel.install(); return accel
