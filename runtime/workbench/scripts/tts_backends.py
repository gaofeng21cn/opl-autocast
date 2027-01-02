#!/usr/bin/env python3
"""Sole production TTS backend (`breeze_tts_2` / `voice_engine = 3.0.0`).

All legacy VoxCPM2 / nano_vllm / MLX / OpenAI-compat backends have been removed.
Production defaults (verified in Phase 2 dual-GPU ablation on RTX 4090 & RTX 3090):
- Native `bfloat16` weights with `attn_implementation="sdpa"` and thread-safe reference audio-token LRU cache.
- NEVER initializes `FastBreezeStreamingRuntime` or `BatchDepthDecoder` inside shared worker processes
  (`DepthDecoderGraph.capture()` casts `codebooks_head` to fp32 and breaks subsequent `cfg=1.0` calls).
- Low-variance sampling presets (`PRESET_TIGHT` / `PRESET_MID`) + `GeneratedTokenRepetitionPenaltyLogitsProcessor(1.1)`.
- Supports 3 native modes:
  1. `single_turn` (`ref_clone_tata`, `cfg=1.0`) — Mandarin clean/style single anchor.
  2. `two_turn` (`[r1_txt, r1_wav, r2_txt, r2_wav, target_txt]`, `cfg=1.0`) — Mandarin `Dr.咩` brand pair & Cantonese.
  3. `cross_lingual_edit` (`ref_edit_tata`, `cfg=4.0`) — Pure-Mandarin anchor cross-lingual English (hard-blocks Cantonese `cfg=4.0`).
- Fill-to-batch scheduling (mixed lengths in a single batch up to `max_batch_size`, avoiding artificial short/long split overhead).
- Native 24 kHz output resampled via polyphase filter (`scipy.signal.resample_poly`) to 48 kHz `float32`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import concurrent.futures as _cf
import importlib.util
from math import gcd
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable, Protocol

try:
    import numpy as np  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    np = None  # type: ignore

try:
    import opl_audio_dsp_rs as _opl_audio_dsp_rs  # type: ignore[import-not-found]
except Exception:
    _opl_audio_dsp_rs = None  # type: ignore[assignment]


def _rust_dsp_mod() -> Any:
    if _opl_audio_dsp_rs is None:
        return None
    if _v4_cfg_get('disable_rust_audio_dsp', "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    return _opl_audio_dsp_rs

VALID_TTS_BACKENDS: tuple[str, ...] = ("breeze_tts_2",)
DEFAULT_TTS_BACKEND: str = "breeze_tts_2"
MODEL_SAMPLE_RATE: int = 24000
OUTPUT_SAMPLE_RATE: int = 48000

PRESET_TIGHT: dict[str, Any] = {
    "do_sample": True,
    "temperature": 0.72,
    "top_p": 0.85,
    "top_k": 30,
    "depth_decoder_do_sample": True,
    "depth_decoder_temperature": 0.50,
    "depth_decoder_top_p": 0.85,
    "depth_decoder_top_k": 30,
    "max_new_tokens": 1100,
}

PRESET_MID: dict[str, Any] = {
    "do_sample": True,
    "temperature": 0.80,
    "top_p": 0.90,
    "top_k": 40,
    "depth_decoder_do_sample": True,
    "depth_decoder_temperature": 0.65,
    "depth_decoder_top_p": 0.90,
    "depth_decoder_top_k": 40,
    "max_new_tokens": 1100,
}

_PROBE_MODULES: tuple[str, ...] = ("torch", "transformers", "scipy", "soundfile", "pypinyin", "jieba")
_BREEZE_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_BREEZE_WORD_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F]+")
_BREEZE_DIGIT_RE = re.compile(r"[0-9]+")
_BREEZE_PUNCT_RE = re.compile(r"[，。！？；：、,.;!?]+")


def estimate_breeze_spoken_units(text: str | None) -> float:
    """Estimate spoken units for Breeze 12.5 Hz dynamic token caps and length bucketing."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return 0.0
    cjk_n = len(_BREEZE_CJK_RE.findall(cleaned))
    rest = _BREEZE_CJK_RE.sub(" ", cleaned)
    word_n = len(_BREEZE_WORD_RE.findall(rest))
    digit_n = len(_BREEZE_DIGIT_RE.findall(rest))
    punct_n = len(_BREEZE_PUNCT_RE.findall(cleaned))
    return float(cjk_n) + 1.6 * float(word_n) + 0.8 * float(digit_n) + 0.5 * float(punct_n)


def compute_dynamic_breeze_max_new_tokens(
    max_units: float,
    *,
    hard_cap: int = 1100,
    mode: str = "single_turn",
) -> int:
    """Compute a per-batch `max_new_tokens` cap matched to Mimi 12.5 Hz codec frame rate."""
    cap = max(1, int(hard_cap))
    flag = _v4_cfg_get('breeze_dynamic_token_cap', "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return cap
    units = max(0.0, float(max_units))
    if str(mode or "").strip().lower() == "cross_lingual_edit":
        slope = float(_v4_cfg_get('breeze_token_cap_en_slope', "6.0"))
        bias = float(_v4_cfg_get('breeze_token_cap_en_bias', "80"))
        dyn = max(140, int(round(units * slope + bias)))
    else:
        slope = float(_v4_cfg_get('breeze_token_cap_slope', "5.2"))
        bias = float(_v4_cfg_get('breeze_token_cap_bias', "70"))
        dyn = max(120, int(round(units * slope + bias)))
    return min(cap, dyn)


def resolve_sampling_preset(name_or_dict: Any) -> dict[str, Any]:
    if isinstance(name_or_dict, dict):
        base = dict(PRESET_MID)
        base.update({k: v for k, v in name_or_dict.items() if v is not None})
        return base
    norm = str(name_or_dict or "mid").strip().lower()
    if norm == "tight":
        return dict(PRESET_TIGHT)
    return dict(PRESET_MID)


def _is_cantonese(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower()
    prim = raw.split("-", 1)[0]
    return raw == "zh-yue" or prim in ("yue", "cantonese")


def normalize_breeze_device(device: str | None, torch_mod: Any) -> str:
    """Normalize CLI/config device aliases so `torch.cuda.set_device(...)` receives indexed `cuda:N`."""
    raw = str(device or "").strip().lower()
    local_rank = int(os.environ.get("LOCAL_RANK", os.environ.get("RANK", "0")) or "0")
    if raw in ("", "auto"):
        if torch_mod is not None and torch_mod.cuda.is_available():
            return f"cuda:{local_rank}"
        mps_mod = getattr(getattr(torch_mod, "backends", None), "mps", None)
        if mps_mod is not None and mps_mod.is_available():
            return "mps"
        return "cpu"
    if raw == "cuda":
        return f"cuda:{local_rank}"
    return raw


def decode_codec_tokens_bucketed(
    audio_tokenizer: Any,
    token_seqs: list[Any],
    *,
    bucket_size: int = 4,
    max_batch_size: int = 8,
    pad_token_id: int = 0,
    samples_per_token: int | None = None,
) -> list[np.ndarray]:
    """Length-bucketed batched Mimi/codec decode to cut padding waste; fail-open to per-item decode."""
    if not token_seqs:
        return []
    def _seq_len(seq: Any) -> int:
        if hasattr(seq, "shape"): return int(seq.shape[-1])
        return len(seq[-1]) if (isinstance(seq, (list, tuple)) and seq and isinstance(seq[0], (list, tuple))) else len(seq)
    def _to_1d(wav: Any) -> np.ndarray:
        if hasattr(wav, "detach"): wav = wav.detach().float().cpu().numpy()
        return np.asarray(wav, dtype=np.float32).reshape(-1)
    def _single(seq: Any) -> np.ndarray:
        fn = getattr(audio_tokenizer, "decode", None)
        if fn is None: raise RuntimeError("audio_tokenizer_missing_decode")
        return _to_1d(fn(seq))
    indexed = sorted(((i, s, _seq_len(s)) for i, s in enumerate(token_seqs)), key=lambda it: (it[2], it[0]))
    out: dict[int, np.ndarray] = {}
    step = max(1, min(int(bucket_size), int(max_batch_size)))
    batch_fn = getattr(audio_tokenizer, "decode_batch", None) or getattr(audio_tokenizer, "decode", None)
    for start in range(0, len(indexed), step):
        chunk = indexed[start : start + step]
        if len(chunk) == 1 or batch_fn is None:
            for orig_i, seq, _ in chunk: out[orig_i] = _single(seq)
            continue
        max_l = max(c[2] for c in chunk)
        try:
            padded = []
            for _, seq, slen in chunk:
                arr = np.asarray(seq.detach().cpu().numpy() if hasattr(seq, "detach") else seq)
                if slen < max_l:
                    pw = [(0, 0)] * (arr.ndim - 1) + [(0, max_l - slen)]
                    arr = np.pad(arr, pw, mode="constant", constant_values=pad_token_id)
                padded.append(arr)
            batch_arr = np.stack(padded, axis=0)
            decoded = batch_fn(batch_arr)
            if len(decoded) != len(chunk): raise RuntimeError("batch_decode_len_mismatch")
            for (orig_i, _, slen), wav in zip(chunk, decoded):
                w1 = _to_1d(wav)
                if samples_per_token is not None and slen < max_l:
                    w1 = w1[: slen * int(samples_per_token)]
                elif slen < max_l and max_l > 0:
                    w1 = w1[: max(1, int(round(w1.size * (slen / max_l))))]
                out[orig_i] = w1
        except Exception:
            for orig_i, seq, _ in chunk: out[orig_i] = _single(seq)
    return [out[i] for i in range(len(token_seqs))]


def upsample_24k_to_48k(audio: Any, src_sr: int = MODEL_SAMPLE_RATE, dst_sr: int = OUTPUT_SAMPLE_RATE) -> Any:
    """Polyphase/sinc resample Breeze 24 kHz mono float32 audio up to 48 kHz studio PCM."""
    if np is None:
        return audio
    arr = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or int(src_sr) == int(dst_sr) or int(src_sr) <= 0:
        return arr
    dsp = _rust_dsp_mod()
    if dsp is not None:
        return dsp.resample_poly_48k_rs(arr, int(src_sr), int(dst_sr))
    from scipy.signal import resample_poly

    g = gcd(int(dst_sr), int(src_sr))
    up = int(dst_sr) // g
    down = int(src_sr) // g
    out = resample_poly(arr, up, down).astype(np.float32)
    return np.clip(out, -1.0, 1.0)


def probe_tts_backends(python_exe: str | Path | None = None) -> dict[str, Any]:
    """Detect whether the target Python runtime can execute `breeze_tts_2`."""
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

    ready = bool(specs.get("torch") and specs.get("transformers") and specs.get("soundfile"))
    missing = [m for m in ("torch", "transformers", "soundfile", "scipy", "pypinyin", "jieba") if not specs.get(m)]
    return {
        "available_backends": ["breeze_tts_2"] if ready else [],
        "modules_detected": specs,
        "capabilities": {
            "breeze_tts_2": {
                "ready": ready,
                "missing_wheels": missing,
                "sample_rate_hz": OUTPUT_SAMPLE_RATE,
                "voice_engine": "3.0.0",
            }
        },
    }


def resolve_effective_tts_backend(
    requested: str | None = None,
    *,
    device: str = "cuda",
    probe: dict[str, Any] | None = None,
) -> tuple[str, str, str | None]:
    """Route to unified daemon engine plugins: `breeze_tts_2`, `voxcpm_2`, or `chatterbox`."""
    _ = (device, probe)
    req = str(requested or DEFAULT_TTS_BACKEND).strip().lower()
    if req in ("", "auto", "breeze", "breeze_tts_2", "breeze-tts-2"):
        return ("breeze_tts_2", "breeze_tts_2", None)
    if req in ("voxcpm_2", "voxcpm2", "voxcpm"):
        return ("voxcpm_2", "voxcpm_2", None)
    if req in ("chatterbox", "chatterbox_mtl", "chatterbox-multilingual"):
        return ("chatterbox", "chatterbox", None)
    raise ValueError(
        f"Unsupported TTS backend {req!r}: use 'breeze_tts_2', 'voxcpm_2', or 'chatterbox'."
    )


class TTSBackend(Protocol):
    """Unified Breeze TTS 2 inference backend interface."""

    backend_id: str
    sample_rate: int
    load_seconds: float
    supports_concurrent_streams: bool
    max_batch_size: int

    def generate_batch_requests(
        self,
        requests: list[dict[str, Any]],
        *,
        preset: str | dict[str, Any] = "mid",
        seed: int = 42,
        max_new_tokens: int = 1100,
    ) -> list[Any]: ...

    def close(self) -> None: ...


def validate_breeze_request_mode(req: dict[str, Any]) -> str:
    """Validate and return canonical Breeze synthesis mode: `single_turn` | `two_turn` | `cross_lingual_edit`."""
    lang = str(req.get("lang") or req.get("language") or "zh").strip().lower()
    mode = str(req.get("synthesis_mode") or "single_turn").strip().lower()
    cfg = float(req.get("guidance_scale") or 1.0)
    ins = str(req.get("instruction") or "").strip()

    if _is_cantonese(lang):
        if mode == "cross_lingual_edit" or cfg > 1.01 or (ins and ("广东话" in ins or "粤语" in ins or "cantonese" in ins.lower())):
            raise ValueError(
                "Cantonese (yue) instruction+CFG>1.0 is forbidden in Breeze TTS 2 (regresses to Mandarin). "
                "Use `two_turn` with [dr_mie_02_explainer_clean, dr_mie_yue_guide] and guidance_scale=1.0."
            )
        if mode != "two_turn":
            raise ValueError(f"Cantonese (yue) must use `two_turn` mode in Breeze TTS 2, got {mode!r}")

    if mode not in ("single_turn", "two_turn", "cross_lingual_edit"):
        raise ValueError(f"Unknown Breeze TTS 2 synthesis_mode: {mode!r}")
    if mode == "two_turn":
        pair = req.get("two_turn_anchor_pair")
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("`two_turn` mode requires `two_turn_anchor_pair` with exactly 2 {wav, text} items")
    if mode == "cross_lingual_edit" and not ins:
        raise ValueError("`cross_lingual_edit` mode requires non-empty `instruction`")
    return mode


class BreezeTTS2Backend:
    """Native `bfloat16` + `sdpa` + reference audio-token LRU cache Breeze TTS 2 CUDA backend."""

    backend_id = "breeze_tts_2"
    supports_concurrent_streams = False

    def __init__(
        self,
        model_root: str | Path,
        *,
        breeze_repo_root: str | Path | None = None,
        device: str = "cuda",
        attn_implementation: str = "sdpa",
        max_batch_size: int = 24,
    ) -> None:
        t0 = time.perf_counter()
        self.model_root = Path(model_root).expanduser()
        self.device = device
        self.attn_implementation = attn_implementation
        self.max_batch_size = max(1, int(max_batch_size))
        self.sample_rate = OUTPUT_SAMPLE_RATE
        self._lock = threading.RLock()
        self._audio_token_cache: dict[tuple[str, int, int], Any] = {}

        if breeze_repo_root is None:
            env_repo = _v4_cfg_get('breeze_tts_repo', "").strip()
            if env_repo and Path(env_repo).expanduser().is_dir():
                breeze_repo_root = Path(env_repo).expanduser()
            else:
                cand_repo = self.model_root.parents[1] / "breeze-tts"
                if not cand_repo.is_dir():
                    cand_repo = Path.home() / "ai/breeze-tts-prod/breeze-tts"
                breeze_repo_root = cand_repo
        self.breeze_repo_root = Path(breeze_repo_root).expanduser()
        if str(self.breeze_repo_root) not in sys.path:
            sys.path.insert(0, str(self.breeze_repo_root))

        import torch
        from transformers import LogitsProcessorList

        from breeze_infer import templates as b_templates
        from breeze_infer.runtime import (
            load_runtime,
            set_all_seeds,
            update_generation_config_for_breeze,
        )
        from models.logits_process import GeneratedTokenRepetitionPenaltyLogitsProcessor

        self._torch = torch
        self._templates = b_templates
        self._set_all_seeds = set_all_seeds
        self._update_gen_cfg = update_generation_config_for_breeze
        self._logits_proc = LogitsProcessorList([GeneratedTokenRepetitionPenaltyLogitsProcessor(1.1)])

        eff_dev = normalize_breeze_device(device, torch)
        self.device = eff_dev
        if torch.cuda.is_available() and hasattr(torch, "set_float32_matmul_precision"):
            torch.set_float32_matmul_precision("high")
        self.tokenizer, self.model, self.audio_tokenizer = load_runtime(
            self.model_root,
            device=eff_dev,
            attn_implementation=attn_implementation,
        )

        # Install thread-safe reference audio-token LRU cache (eliminates 0.2s+ repeat encode per batch)
        self._orig_encode = b_templates._encode_prompt_audio
        backend_ref = self

        def _cached_encode(audio_tokenizer: Any, audio_path: str) -> Any:
            p = Path(audio_path)
            st = p.stat()
            ck = (os.path.abspath(str(p)), int(st.st_mtime_ns), int(st.st_size))
            with backend_ref._lock:
                hit = backend_ref._audio_token_cache.get(ck)
                if hit is not None:
                    return hit
            codes = backend_ref._orig_encode(audio_tokenizer, audio_path)
            with backend_ref._lock:
                if len(backend_ref._audio_token_cache) >= 32:
                    oldest = next(iter(backend_ref._audio_token_cache))
                    backend_ref._audio_token_cache.pop(oldest, None)
                backend_ref._audio_token_cache[ck] = codes
            return codes

        b_templates._encode_prompt_audio = _cached_encode
        self._fast_depth = None
        self.fast_depth_mode = "off"
        try:
            import breeze_fast_depth as _bfd

            depth_bucket_cap = max(64 if self.max_batch_size > 32 else 32, self.max_batch_size)
            self._fast_depth = _bfd.install_fast_depth_decoder(
                self.model,
                max_bucket_batch_size=depth_bucket_cap,
            )
            if self._fast_depth is not None:
                self.fast_depth_mode = self._fast_depth.active_mode
        except Exception as _fd_exc:
            print(f"[breeze_tts_2] fast depth decoder disabled: {_fd_exc!r}", flush=True)
        self._fast_backbone = None
        self.fast_backbone_mode = "off"
        try:
            import breeze_fast_backbone as _bfb

            self._fast_backbone = _bfb.install_fast_backbone(self.model, torch_mod=self._torch)
            if self._fast_backbone is not None:
                self.fast_backbone_mode = self._fast_backbone.active_mode
        except Exception as _fb_exc:
            print(f"[breeze_tts_2] fast backbone disabled: {_fb_exc!r}", flush=True)
        self.quant_report: dict[str, Any] = {"ok": True, "active_mode": "none", "requested_mode": "none", "quantized_layers": 0, "rolled_back": False}
        try:
            import breeze_fast_backbone as _bfb_q
            if _bfb_q.resolve_weight_quant_mode() != "none":
                self.quant_report = _bfb_q.apply_weight_only_quant_with_gate(self.model, torch_mod=self._torch)
        except Exception as _q_exc:
            print(f"[breeze_tts_2] weight quant disabled: {_q_exc!r}", flush=True)
        self.load_seconds = round(time.perf_counter() - t0, 3)

    def decode_codec_tokens(self, token_seqs: list[Any], *, bucket_size: int = 4, samples_per_token: int | None = 1920) -> list[Any]:
        return decode_codec_tokens_bucketed(self.audio_tokenizer, token_seqs, bucket_size=bucket_size, max_batch_size=self.max_batch_size, samples_per_token=samples_per_token)

    def clear_cache(self) -> None:
        with self._lock:
            self._audio_token_cache.clear()
            if getattr(self, "_fast_backbone", None) is not None and hasattr(self._fast_backbone, "clear_cache"):
                self._fast_backbone.clear_cache()

    def _prepare_batch_inputs(self, requests: list[dict[str, Any]], mode: str) -> dict[str, Any]:
        if mode == "two_turn":
            segs = []
            for req in requests:
                p0, p1 = req["two_turn_anchor_pair"]
                segs.append([
                    {"type": "text", "text": f"[S0]{p0['text']}"},
                    {"type": "audio", "audio_path": str(p0["wav"]), "append_eos": True, "drop_last_frame": False},
                    {"type": "text", "text": f"[S0]{p1['text']}"},
                    {"type": "audio", "audio_path": str(p1["wav"]), "append_eos": True, "drop_last_frame": False},
                    {"type": "text", "text": f"[S0]{req['tts_text']}"},
                ])
            return self._templates._prepare_segment_batches(
                self.tokenizer,
                self.audio_tokenizer,
                self.model.config,
                self.model.device,
                segs,
            )

        cfg = float(requests[0].get("guidance_scale") or (4.0 if mode == "cross_lingual_edit" else 1.0))
        norm_reqs = []
        for idx, req in enumerate(requests):
            item: dict[str, Any] = {
                "id": str(req.get("id") or f"r{idx}"),
                "text": str(req["tts_text"]),
                "speaker": "S0",
                "ref_audio_path": str(req["ref_audio_path"]),
                "ref_text": str(req["ref_text"]),
            }
            if mode == "cross_lingual_edit":
                item["instruction"] = str(req["instruction"])
            norm_reqs.append(item)
        tmpl_name = self._templates.select_template_name(norm_reqs[0])
        return self._templates.prepare_inputs(
            self.tokenizer,
            self.audio_tokenizer,
            self.model,
            norm_reqs,
            self._templates.get_template(tmpl_name),
            guidance_scale=cfg,
            guidance_scale_ref=None,
            guidance_scale_ins=None,
        )

    def _resample_w24_list_to_48k(self, w24_list: list[Any]) -> list[Any]:
        dsp = _rust_dsp_mod()
        if dsp is not None and hasattr(dsp, "resample_poly_batch_48k_rs") and w24_list:
            return list(
                dsp.resample_poly_batch_48k_rs(
                    [np.ascontiguousarray(w, dtype=np.float32).reshape(-1) for w in w24_list],
                    MODEL_SAMPLE_RATE,
                    OUTPUT_SAMPLE_RATE,
                )
            )
        if len(w24_list) >= 4:
            with _cf.ThreadPoolExecutor(max_workers=min(8, len(w24_list))) as pool:
                return list(
                    pool.map(
                        lambda w: upsample_24k_to_48k(w, MODEL_SAMPLE_RATE, OUTPUT_SAMPLE_RATE),
                        w24_list,
                    )
                )
        return [upsample_24k_to_48k(w, MODEL_SAMPLE_RATE, OUTPUT_SAMPLE_RATE) for w in w24_list]

    def generate_batch_requests(
        self,
        requests: list[dict[str, Any]],
        *,
        preset: str | dict[str, Any] = "mid",
        seed: int = 42,
        max_new_tokens: int = 1100,
    ) -> list[Any]:
        """Generate a homogeneous-mode batch of requests (fill-to-batch, mixed lengths allowed)."""
        if not requests:
            return []
        modes = {validate_breeze_request_mode(r) for r in requests}
        if len(modes) != 1:
            raise ValueError(f"All items in a single Breeze batch must share one synthesis_mode, got {modes}")
        mode = next(iter(modes))

        gen_cfg = resolve_sampling_preset(preset)
        hard_cap = int(max_new_tokens)
        gen_cfg["max_new_tokens"] = hard_cap

        indexed = [
            (orig_idx, req, estimate_breeze_spoken_units(req.get("tts_text")))
            for orig_idx, req in enumerate(requests)
        ]
        bucket_flag = _v4_cfg_get('breeze_length_bucket', "1").strip().lower()
        if bucket_flag not in ("0", "false", "no", "off") and len(indexed) > 1:
            ordered = sorted(indexed, key=lambda item: (item[2], item[0]))
        else:
            ordered = indexed

        out_by_idx: dict[int, Any] = {}
        step = self.max_batch_size
        use_async_resample = len(ordered) > step
        pending_resamples: list[tuple[list[tuple[int, dict[str, Any], float]], _cf.Future[list[Any]]]] = []
        with self._lock:
            resample_pool = _cf.ThreadPoolExecutor(max_workers=1) if use_async_resample else None
            try:
                for start in range(0, len(ordered), step):
                    chunk_items = ordered[start : start + step]
                    chunk_reqs = [it[1] for it in chunk_items]
                    chunk_max_units = max(it[2] for it in chunk_items)
                    chunk_cap = compute_dynamic_breeze_max_new_tokens(
                        chunk_max_units,
                        hard_cap=hard_cap,
                        mode=mode,
                    )
                    gen_cfg_chunk = dict(gen_cfg)
                    gen_cfg_chunk["max_new_tokens"] = chunk_cap
                    self._update_gen_cfg(self.model, gen_cfg_chunk)
                    inp = self._prepare_batch_inputs(chunk_reqs, mode)
                    self._set_all_seeds(int(seed) + start * 31)
                    with self._torch.inference_mode():
                        audios = self.model.generate(
                            **inp,
                            output_audio=True,
                            audio_tokenizer=self.audio_tokenizer,
                            logits_processor=self._logits_proc,
                            max_new_tokens=chunk_cap,
                        )
                    if self._torch.cuda.is_available():
                        self._torch.cuda.synchronize()
                    elif str(self.device).startswith("mps") and hasattr(self._torch, "mps"):
                        self._torch.mps.synchronize()
                    w24_list = [seg.detach().float().cpu().numpy().reshape(-1) for seg in audios]
                    if resample_pool is not None:
                        fut = resample_pool.submit(self._resample_w24_list_to_48k, w24_list)
                        pending_resamples.append((chunk_items, fut))
                    else:
                        w48_list = self._resample_w24_list_to_48k(w24_list)
                        for (orig_idx, _req, _units), w48 in zip(chunk_items, w48_list):
                            out_by_idx[orig_idx] = w48
                for chunk_items, fut in pending_resamples:
                    w48_list = fut.result()
                    for (orig_idx, _req, _units), w48 in zip(chunk_items, w48_list):
                        out_by_idx[orig_idx] = w48
            finally:
                if resample_pool is not None:
                    resample_pool.shutdown(wait=True)
        return [out_by_idx[i] for i in range(len(requests))]

    def close(self) -> None:
        with self._lock:
            if getattr(self, "_fast_backbone", None) is not None:
                try:
                    self._fast_backbone.uninstall()
                except Exception:
                    pass
                self._fast_backbone = None
            if getattr(self, "_fast_depth", None) is not None:
                try:
                    self._fast_depth.uninstall()
                except Exception:
                    pass
                self._fast_depth = None
            self._audio_token_cache.clear()
            if hasattr(self, "_orig_encode") and hasattr(self, "_templates"):
                self._templates._encode_prompt_audio = self._orig_encode
            for attr in ("model", "audio_tokenizer", "tokenizer"):
                if hasattr(self, attr):
                    delattr(self, attr)
        try:
            import gc
            gc.collect()
            if self._torch.cuda.is_available():
                self._torch.cuda.empty_cache()
            elif str(self.device).startswith("mps") and hasattr(self._torch, "mps"):
                self._torch.mps.empty_cache()
        except Exception:
            pass
