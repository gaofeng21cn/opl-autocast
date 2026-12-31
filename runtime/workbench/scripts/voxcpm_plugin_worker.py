#!/usr/bin/env python3
"""Load VoxCPM2 once and synthesize a private local narration job with 5D acoustic & pace continuity locking.

Supports both one-shot CLI mode (`--job job.json`) and persistent single-process worker mode
(`--daemon-worker`, newline-delimited JSON protocol over stdin/stdout) used by `voxcpm_daemon.py`.
"""

from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
from collections import OrderedDict
import concurrent.futures as _cf
import contextlib
import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only CI runner
    np = None  # type: ignore[assignment]

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import voxcpm_plugin_backends as _tts_backends  # noqa: E402
import voice_noise_guard as _vng  # noqa: E402

CJK_OR_FULLWIDTH_END_RE = re.compile(r"[\u3400-\u9fff。！？；：，、》”’）」』]$")
_LEADING_STYLE_PAREN_RE = re.compile(r"^\([^)]{1,240}\)")
_BRACE_ANNOTATION_RE = re.compile(r"\{[^}]*\}")
_CJK_UNIT_RE = re.compile(r"[\u3400-\u9fff]")
_WORD_UNIT_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F0-9]+")
PROMPT_CACHE_LRU_MAX = 12
_PROMPT_LRU_GLOBAL_LOCK = threading.RLock()
_PROMPT_LRU_INFLIGHT: dict[tuple[int, tuple[Any, ...]], threading.Event] = {}


def normalize_continuation_prompt_text(prompt_text: str | None) -> str:
    """Ensure non-CJK `prompt_text` carries a trailing space so `prompt_text + target_text` never glues words."""
    val = (prompt_text or "").strip()
    if not val:
        return ""
    if CJK_OR_FULLWIDTH_END_RE.search(val):
        return val
    return val + " "


_CMU_ARPABET_VOWELS = frozenset("AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW".split())
_CMU_ARPABET_CONSONANTS = frozenset("B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH".split())


def _count_brace_phoneme_units(text: str) -> float:
    """Count spoken syllabic units inside VoxCPM2 `{...}` pinyin / CMUDict ARPAbet blocks."""
    units = 0.0
    for m in _BRACE_ANNOTATION_RE.finditer(text):
        inner = m.group(0)[1:-1].strip()
        if not inner:
            continue
        toks = inner.split()
        is_cmu = True
        vowel_count = 0
        for tok in toks:
            u = tok.upper()
            if u in _CMU_ARPABET_CONSONANTS:
                continue
            if len(u) >= 3 and u[-1] in "012" and u[:-1] in _CMU_ARPABET_VOWELS:
                vowel_count += 1
                continue
            is_cmu = False
            break
        if is_cmu and vowel_count > 0:
            units += float(vowel_count)
        else:
            units += float(len(toks))
    return units


def estimate_spoken_units(text: str | None) -> float:
    """Estimate spoken syllabic units for generation-time articulation-rate (`voiced_cps`) gating."""
    cleaned = _LEADING_STYLE_PAREN_RE.sub("", str(text or "").strip())
    brace_units = _count_brace_phoneme_units(cleaned)
    cleaned = _BRACE_ANNOTATION_RE.sub(" ", cleaned)
    cjk_n = len(_CJK_UNIT_RE.findall(cleaned))
    rest = _CJK_UNIT_RE.sub(" ", cleaned)
    words = _WORD_UNIT_RE.findall(rest)
    word_units = sum(max(1.0, min(3.2, len(w) / 3.2)) for w in words)
    return float(cjk_n) + float(word_units) + float(brace_units)


def _is_wsl2_dxg() -> bool:
    """Detect Windows WSL2 paravirtualized /dev/dxg WDDM GPU runtime."""
    if Path("/dev/dxg").exists():
        return True
    try:
        return "microsoft" in os.uname().release.lower()
    except AttributeError:
        return False


def _configure_cuda_env_before_import() -> None:
    """Enable persistent TorchInductor FX graph cache & Triton fusion before importing torch.

    Strictly forces `TORCHINDUCTOR_COMPILE_THREADS=1` (prevents `os.fork()` compile-worker pool
    from inheriting open `/dev/dxg` WDDM descriptors) and disables CUDA Graphs on WSL2 `/dev/dxg`
    to prevent WDDM FECS (`nvlddmkm` Event ID 13 `0x2`) deadlocks alongside concurrent NVENC.
    """
    cache_dir = Path(os.environ.get("TORCHINDUCTOR_CACHE_DIR") or (Path.home() / ".cache/opl_voxcpm_inductor"))
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    os.environ.setdefault("TORCHINDUCTOR_FX_GRAPH_CACHE", "1")
    os.environ.setdefault("TORCHINDUCTOR_AUTOGRAD_CACHE", "1")
    os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", str(cache_dir))
    os.environ.setdefault("TRITON_DEFAULT_FP_FUSION", "1")
    os.environ.setdefault("TORCHINDUCTOR_COMPILE_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    os.environ.setdefault("MKL_NUM_THREADS", "4")
    if _is_wsl2_dxg():
        os.environ.setdefault("TORCHINDUCTOR_CUDAGRAPHS", "0")


def _configure_cuda_runtime_flags(torch_mod: Any) -> None:
    if not torch_mod.cuda.is_available():
        return
    try:
        torch_mod.set_float32_matmul_precision("high")
    except Exception:
        pass
    try:
        torch_mod.backends.cuda.matmul.allow_tf32 = True
        torch_mod.backends.cudnn.allow_tf32 = True
        torch_mod.backends.cudnn.benchmark = True
    except Exception:
        pass
    try:
        import torch._inductor.config as _icfg  # type: ignore
        _icfg.compile_threads = 1
        if _is_wsl2_dxg():
            _icfg.triton.cudagraphs = False
            _icfg.triton.cudagraph_trees = False
    except Exception:
        pass
    if _is_wsl2_dxg() and not getattr(torch_mod.compile, "_opl_wsl_safe_wrapped", False):
        _orig_compile = torch_mod.compile

        def _wsl_safe_compile(model: Any = None, *args: Any, **kwargs: Any) -> Any:
            if kwargs.get("mode") in ("reduce-overhead", "max-autotune"):
                kwargs = dict(kwargs)
                kwargs["mode"] = "default"
            return _orig_compile(model, *args, **kwargs)

        _wsl_safe_compile._opl_wsl_safe_wrapped = True  # type: ignore[attr-defined]
        torch_mod.compile = _wsl_safe_compile


def _has_c_compiler() -> bool:
    import shutil
    cc = os.environ.get("CC", "").strip()
    if cc and (shutil.which(cc) or Path(cc).is_file()):
        return True
    return any(shutil.which(name) for name in ("gcc", "cc", "clang"))


def resolve_should_optimize(device: str, runtime_profile: dict[str, Any], num_beats: int) -> bool:
    """Decide whether to enable VoxCPM2 `torch.compile(mode='reduce-overhead', fullgraph=True)` on CUDA."""
    if not str(device).startswith("cuda"):
        return False
    if not _has_c_compiler():
        print("[voxcpm_worker] WARN: no C compiler (gcc/cc/clang) found; falling back to eager mode", file=sys.stderr, flush=True)
        return False
    env_override = _v4_cfg_get('voxcpm_optimize', "").strip().lower()
    if env_override in ("1", "true", "yes", "on"):
        return True
    if env_override in ("0", "false", "no", "off"):
        return False
    if "optimize" in runtime_profile and runtime_profile["optimize"] is not None:
        return bool(runtime_profile["optimize"])
    return num_beats >= 3


def measure_waveform_f0(audio: np.ndarray, sample_rate: int) -> dict[str, float | int | None]:
    """Measure sustained F0 contour via vectorized FFT autocorrelation + 5-frame median filter."""
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    stride = max(1, int(sample_rate // 16000))
    x = arr[::stride]
    sr = float(sample_rate) / float(stride)

    win = max(64, int(round(0.040 * sr)))
    hop = max(16, int(round(0.010 * sr)))
    if len(x) < win * 2:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    min_lag = max(8, int(sr / 520.0))
    max_lag = min(win - 2, int(sr / 85.0))
    if max_lag <= min_lag + 2:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    x_c = np.ascontiguousarray(x, dtype=np.float64)
    n_frames = (x_c.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        x_c, shape=(n_frames, win), strides=(x_c.strides[0] * hop, x_c.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-5:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    thr = max(0.012, float(np.percentile(rms, 85)) * 0.22)
    active_frames = frames[rms >= thr]
    if active_frames.shape[0] < 5:
        return {"voiced_frames": int(active_frames.shape[0]), "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    centered = active_frames - np.mean(active_frames, axis=1, keepdims=True)
    n_fft = 1 << (2 * win - 1).bit_length()
    spec = np.fft.rfft(centered, n=n_fft, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :win]

    ac0 = ac[:, 0]
    valid_energy = ac0 > 1e-9
    if not np.any(valid_energy):
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    ac_v = ac[valid_energy]
    ac0_v = ac0[valid_energy][:, None]
    sub = ac_v[:, min_lag : max_lag + 1] / ac0_v
    if sub.shape[1] == 0:
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    peak_idx = np.argmax(sub, axis=1)
    row_idx = np.arange(sub.shape[0])
    peak_val = sub[row_idx, peak_idx]
    voiced_sel = peak_val >= 0.45
    if not np.any(voiced_sel):
        return {"voiced_frames": 0, "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    sub_ok = sub[voiced_sel]
    k_ok = peak_idx[voiced_sel]
    lag = (min_lag + k_ok).astype(np.float64)
    interp_mask = (k_ok > 0) & (k_ok < (sub_ok.shape[1] - 1))
    if np.any(interp_mask):
        r_idx = np.nonzero(interp_mask)[0]
        kk = k_ok[interp_mask]
        y_m1 = sub_ok[r_idx, kk - 1]
        y_0 = sub_ok[r_idx, kk]
        y_p1 = sub_ok[r_idx, kk + 1]
        denom = y_m1 - 2.0 * y_0 + y_p1
        safe = np.abs(denom) > 1e-9
        delta = np.zeros_like(denom)
        delta[safe] = 0.5 * (y_m1[safe] - y_p1[safe]) / denom[safe]
        lag[interp_mask] = lag[interp_mask] + delta

    f0_arr = sr / np.maximum(1.0, lag)
    raw = f0_arr[(f0_arr >= 85.0) & (f0_arr <= 520.0)]
    if raw.size < 5:
        return {"voiced_frames": int(raw.size), "f0_med": None, "f0_p10": None, "f0_p90": None, "f0_p98": None, "f0_max": None, "pct_gt300": None}

    med5 = np.empty_like(raw)
    n_raw = raw.size
    if n_raw >= 5:
        wins5 = np.lib.stride_tricks.as_strided(
            raw, shape=(n_raw - 4, 5), strides=(raw.strides[0], raw.strides[0])
        )
        med5[2 : n_raw - 2] = np.median(wins5, axis=1)
        for j in (0, 1, n_raw - 2, n_raw - 1):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])
    else:
        for j in range(n_raw):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])

    return {
        "voiced_frames": int(n_raw),
        "f0_med": round(float(np.median(med5)), 1),
        "f0_p10": round(float(np.percentile(med5, 10)), 1),
        "f0_p90": round(float(np.percentile(med5, 90)), 1),
        "f0_p98": round(float(np.percentile(med5, 98)), 1),
        "f0_max": round(float(np.max(med5)), 1),
        "pct_gt300": round(float(np.mean(med5 >= 300.0) * 100.0), 2),
    }


def _median_filter_5_vec(raw: np.ndarray) -> np.ndarray:
    med5 = np.empty_like(raw)
    n_raw = raw.size
    if n_raw >= 5:
        wins5 = np.lib.stride_tricks.as_strided(
            raw, shape=(n_raw - 4, 5), strides=(raw.strides[0], raw.strides[0])
        )
        med5[2 : n_raw - 2] = np.median(wins5, axis=1)
        for j in (0, 1, n_raw - 2, n_raw - 1):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])
    else:
        for j in range(n_raw):
            lo = 0 if j < 2 else j - 2
            hi = n_raw if j + 3 > n_raw else j + 3
            med5[j] = np.median(raw[lo:hi])
    return med5


def _precompute_f0_frames(audio: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, int] | None:
    """Compute per-10ms RMS, autocorrelation peak, and interpolated F0 once so sliding windows reuse them identically."""
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return None
    stride = max(1, int(sample_rate // 16000))
    x = arr[::stride]
    sr = float(sample_rate) / float(stride)
    win = max(64, int(round(0.040 * sr)))
    hop = max(16, int(round(0.010 * sr)))
    if len(x) < win * 2:
        return None
    min_lag = max(8, int(sr / 520.0))
    max_lag = min(win - 2, int(sr / 85.0))
    if max_lag <= min_lag + 2:
        return None
    x_c = np.ascontiguousarray(x, dtype=np.float64)
    n_frames = (x_c.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        x_c, shape=(n_frames, win), strides=(x_c.strides[0] * hop, x_c.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak_val = np.zeros(n_frames, dtype=np.float64)
    f0_vals = np.zeros(n_frames, dtype=np.float64)
    # Only run FFT on frames that could pass any window's minimum active RMS threshold (>= 0.012)
    cand_idx = np.nonzero(rms >= 0.012)[0]
    if cand_idx.size > 0:
        centered = frames[cand_idx] - np.mean(frames[cand_idx], axis=1, keepdims=True)
        n_fft = 1 << (2 * win - 1).bit_length()
        spec = np.fft.rfft(centered, n=n_fft, axis=1)
        ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :win]
        ac0 = ac[:, 0]
        valid_e = ac0 > 1e-9
        if np.any(valid_e):
            v_pos = cand_idx[valid_e]
            sub = ac[valid_e, min_lag : max_lag + 1] / ac0[valid_e][:, None]
            if sub.shape[1] > 0:
                pk_idx = np.argmax(sub, axis=1)
                row_i = np.arange(sub.shape[0])
                pk_v = sub[row_i, pk_idx]
                lag = (min_lag + pk_idx).astype(np.float64)
                im = (pk_idx > 0) & (pk_idx < (sub.shape[1] - 1))
                if np.any(im):
                    ri = np.nonzero(im)[0]
                    kk = pk_idx[im]
                    ym1 = sub[ri, kk - 1]
                    y0 = sub[ri, kk]
                    yp1 = sub[ri, kk + 1]
                    denom = ym1 - 2.0 * y0 + yp1
                    safe = np.abs(denom) > 1e-9
                    delta = np.zeros_like(denom)
                    delta[safe] = 0.5 * (ym1[safe] - yp1[safe]) / denom[safe]
                    lag[im] = lag[im] + delta
                peak_val[v_pos] = pk_v
                f0_vals[v_pos] = sr / np.maximum(1.0, lag)
    return rms, peak_val, f0_vals, win, hop


def _window_f0_med_from_frames(
    rms: np.ndarray,
    peak_val: np.ndarray,
    f0_vals: np.ndarray,
    start_f: int,
    end_f: int,
) -> tuple[float | None, int]:
    w_rms = rms[start_f:end_f]
    if w_rms.size == 0 or float(np.max(w_rms)) < 1e-5:
        return None, 0
    thr = max(0.012, float(np.percentile(w_rms, 85)) * 0.22)
    act = w_rms >= thr
    if int(np.sum(act)) < 5:
        return None, 0
    w_pk = peak_val[start_f:end_f][act]
    w_f0 = f0_vals[start_f:end_f][act]
    voiced = w_f0[w_pk >= 0.45]
    raw = voiced[(voiced >= 85.0) & (voiced <= 520.0)]
    if raw.size < 5:
        return None, int(raw.size)
    med5 = _median_filter_5_vec(raw)
    return round(float(np.median(med5)), 1), int(raw.size)


def _timbre_vec_from_psd(psd: np.ndarray, freqs: np.ndarray, sample_rate: int) -> list[float] | None:
    f_hi = min(7200.0, float(sample_rate) * 0.46)
    edges = np.geomspace(110.0, max(1200.0, f_hi), 17)
    band_logs: list[float] = []
    for bi in range(16):
        b_mask = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
        if np.any(b_mask):
            band_logs.append(math.log10(max(1e-14, float(np.mean(psd[b_mask])))))
        else:
            band_logs.append(-14.0)
    vec = np.asarray(band_logs, dtype=np.float64)
    vec = vec - float(np.mean(vec))
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-8:
        return None
    return [round(float(v / norm), 5) for v in vec]


def _measure_subslice_timbre_vec(arr: np.ndarray, sample_rate: int) -> list[float] | None:
    win = max(256, int(round(0.025 * sample_rate)))
    hop = max(128, int(round(0.010 * sample_rate)))
    if arr.size < win * 2:
        return None
    n_frames = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return None
    thr = max(0.010, float(np.percentile(rms, 85)) * 0.24)
    active_mask = rms >= thr
    if int(np.sum(active_mask)) < 4:
        return None
    voiced = frames[active_mask]
    window = np.hanning(win)
    psd = np.mean(np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(sample_rate))
    f_hi = min(7200.0, float(sample_rate) * 0.46)
    edges = np.geomspace(110.0, max(1200.0, f_hi), 17)
    band_logs: list[float] = []
    for bi in range(16):
        b_mask = (freqs >= edges[bi]) & (freqs < edges[bi + 1])
        if np.any(b_mask):
            band_logs.append(math.log10(max(1e-14, float(np.mean(psd[b_mask])))))
        else:
            band_logs.append(-14.0)
    vec = np.asarray(band_logs, dtype=np.float64)
    vec = vec - float(np.mean(vec))
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-8:
        return None
    return [round(float(v / norm), 5) for v in vec]


def measure_waveform_acoustics(
    audio: np.ndarray,
    sample_rate: int,
    *,
    spoken_units: float | None = None,
) -> dict[str, Any]:
    """Measure F0 contour, active-speech spectral tilt, 16-band timbre profile, `voiced_cps`, and intra-segment drift."""
    base: dict[str, Any] = dict(measure_waveform_f0(audio, sample_rate))
    base["spectral_tilt_db"] = None
    base["timbre_vec"] = None
    base["active_rms_db"] = None
    base["voiced_duration_s"] = None
    base["voiced_cps"] = None
    base["head_f0_med"] = base.get("f0_med")
    base["tail_f0_med"] = base.get("f0_med")
    base["intra_f0_min"] = base.get("f0_med")
    base["intra_f0_max"] = base.get("f0_med")
    base["intra_f0_span_st"] = 0.0
    base["intra_timbre_max_dist"] = 0.0

    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    arr = arr.reshape(-1)
    if arr.size < max(512, int(sample_rate * 0.16)) or sample_rate <= 0:
        return base

    win = max(256, int(round(0.025 * sample_rate)))
    hop = max(128, int(round(0.010 * sample_rate)))
    if arr.size < win * 2:
        return base

    n_frames = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(
        arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0])
    )
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return base

    thr = max(0.010, float(np.percentile(rms, 85)) * 0.24)
    active_mask = rms >= thr
    active_cnt = int(np.sum(active_mask))
    if active_cnt < 4:
        return base

    voiced_dur_s = active_cnt * (hop / float(sample_rate))
    base["voiced_duration_s"] = round(voiced_dur_s, 3)
    if spoken_units is not None and spoken_units >= 2.0 and voiced_dur_s >= 0.20:
        base["voiced_cps"] = round(float(spoken_units) / voiced_dur_s, 3)

    active_rms = float(np.mean(rms[active_mask]))
    base["active_rms_db"] = round(20.0 * math.log10(max(1e-6, active_rms)), 2)

    voiced = frames[active_mask]
    window = np.hanning(win)
    voiced_psd_frames = np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2
    psd = np.mean(voiced_psd_frames, axis=0)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(sample_rate))

    lo_mask = (freqs >= 120.0) & (freqs <= 1000.0)
    hi_mask = (freqs >= 2000.0) & (freqs <= 6000.0)
    if np.any(lo_mask) and np.any(hi_mask):
        e_lo = float(np.mean(psd[lo_mask]))
        e_hi = float(np.mean(psd[hi_mask]))
        if e_lo > 1e-12 and e_hi > e_lo * 1e-7:
            base["spectral_tilt_db"] = round(10.0 * math.log10(e_hi / e_lo), 2)
            base["timbre_vec"] = _timbre_vec_from_psd(psd, freqs, sample_rate)

    # Sliding-window intra-segment F0 & timbre stability check (reuses precomputed frames for zero redundant FFTs)
    sub_win_n = int(round(2.2 * sample_rate))
    sub_hop_n = int(round(1.1 * sample_rate))
    if arr.size >= int(round(3.1 * sample_rate)) and sub_win_n > 0 and sub_hop_n > 0:
        win_f0s: list[float] = []
        win_tvecs: list[list[float]] = []
        f0_cache = _precompute_f0_frames(arr, sample_rate)
        stride_f0 = max(1, int(sample_rate // 16000))
        active_indices = np.nonzero(active_mask)[0]
        # Precompute 16-band power per active 25ms frame once so sliding timbre windows avoid repeating rfft
        f_hi_tb = min(7200.0, float(sample_rate) * 0.46)
        edges_tb = np.geomspace(110.0, max(1200.0, f_hi_tb), 17)
        band_masks = [(freqs >= edges_tb[bi]) & (freqs < edges_tb[bi + 1]) for bi in range(16)]
        pos = 0
        while pos + int(round(1.5 * sample_rate)) <= arr.size:
            end_pos = min(arr.size, pos + sub_win_n)
            wf_med = None
            wf_cnt = 0
            if f0_cache is not None:
                f_rms, f_pk, f_f0, f_win, f_hop = f0_cache
                p0_ds = pos // stride_f0
                p1_ds = end_pos // stride_f0
                n_ds = max(0, p1_ds - p0_ds)
                if n_ds >= f_win * 2:
                    s_f = p0_ds // f_hop
                    w_nf = (n_ds - f_win) // f_hop + 1
                    e_f = min(f_rms.size, s_f + w_nf)
                    if e_f > s_f:
                        wf_med, wf_cnt = _window_f0_med_from_frames(f_rms, f_pk, f_f0, s_f, e_f)
            else:
                wf = measure_waveform_f0(arr[pos:end_pos], sample_rate)
                wf_med = wf.get("f0_med")
                wf_cnt = int(wf.get("voiced_frames") or 0)
            if wf_med is not None and wf_cnt >= 16:
                win_f0s.append(float(wf_med))
                s_tb = pos // hop
                n_tb = max(0, (end_pos - pos - win) // hop + 1)
                e_tb = min(n_frames, s_tb + n_tb)
                if e_tb > s_tb and n_tb >= 4:
                    w_rms_tb = rms[s_tb:e_tb]
                    if w_rms_tb.size > 0 and float(np.max(w_rms_tb)) >= 1e-4:
                        w_thr_tb = max(0.010, float(np.percentile(w_rms_tb, 85)) * 0.24)
                        sel_global = (active_indices >= s_tb) & (active_indices < e_tb) & (rms[active_indices] >= w_thr_tb)
                        if int(np.sum(sel_global)) >= 4:
                            w_psd = np.mean(voiced_psd_frames[sel_global], axis=0)
                            band_logs = [
                                math.log10(max(1e-14, float(np.mean(w_psd[bm])))) if np.any(bm) else -14.0
                                for bm in band_masks
                            ]
                            tv_arr = np.asarray(band_logs, dtype=np.float64)
                            tv_arr = tv_arr - float(np.mean(tv_arr))
                            tv_norm = float(np.linalg.norm(tv_arr))
                            if tv_norm > 1e-8:
                                win_tvecs.append([round(float(v / tv_norm), 5) for v in tv_arr])
                        elif w_thr_tb < thr:
                            # Fallback only if window threshold drops below global active threshold
                            tv = _measure_subslice_timbre_vec(arr[pos:end_pos], sample_rate)
                            if tv is not None:
                                win_tvecs.append(tv)
            if pos + sub_win_n >= arr.size:
                break
            pos += sub_hop_n
        if win_f0s:
            base["head_f0_med"] = round(win_f0s[0], 1)
            base["tail_f0_med"] = round(win_f0s[-1], 1)
            base["intra_f0_min"] = round(min(win_f0s), 1)
            base["intra_f0_max"] = round(max(win_f0s), 1)
            if len(win_f0s) >= 2 and min(win_f0s) > 0:
                base["intra_f0_span_st"] = round(12.0 * math.log2(max(win_f0s) / min(win_f0s)), 3)
        if len(win_tvecs) >= 2:
            adj_dists = [
                _timbre_distance(win_tvecs[i], win_tvecs[i + 1]) or 0.0
                for i in range(len(win_tvecs) - 1)
            ]
            if adj_dists:
                base["intra_timbre_max_dist"] = round(max(adj_dists), 4)

    return base


def _timbre_distance(vec_a: list[float] | None, vec_b: list[float] | None) -> float | None:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    return float(math.sqrt(sum((a - b) * (a - b) for a, b in zip(vec_a, vec_b))))


_RESCUE_SPLIT_PUNCT_RE = re.compile(r"(——|[，；：、。！？])")
_RESCUE_PINYIN_TAG_RE = re.compile(r"<[^<>|]+\|[^<>|]+>")
_RESCUE_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def _split_clause_for_intra_rescue(text: str, *, min_half_cjk: int = 6) -> tuple[str, str] | None:
    """Split a long Chinese clause at the natural punctuation closest to midpoint.

    Never splits inside `<词|PIN1 YIN2>` pinyin annotations and requires at least
    `min_half_cjk` CJK characters in both halves.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    protected_spans = [m.span() for m in _RESCUE_PINYIN_TAG_RE.finditer(raw)]
    midpoint = len(raw) / 2.0
    best_split: tuple[float, str, str] | None = None
    for m in _RESCUE_SPLIT_PUNCT_RE.finditer(raw):
        end_pos = m.end()
        if any(s < end_pos < e for s, e in protected_spans):
            continue
        left = raw[:end_pos].strip()
        right = raw[end_pos:].strip()
        if not left or not right:
            continue
        left_cjk = len(_RESCUE_CJK_CHAR_RE.findall(_RESCUE_PINYIN_TAG_RE.sub("", left)))
        right_cjk = len(_RESCUE_CJK_CHAR_RE.findall(_RESCUE_PINYIN_TAG_RE.sub("", right)))
        if left_cjk < min_half_cjk or right_cjk < min_half_cjk:
            continue
        dist = abs(end_pos - midpoint)
        if best_split is None or dist < best_split[0]:
            best_split = (dist, left, right)
    if best_split is None:
        return None
    return best_split[1], best_split[2]


def _run_hard_gate_rescue_wave(
    *,
    backend: Any,
    target_text: str,
    studio_prompt_cache: Any,
    base_seed: int,
    base_cfg: float,
    cand_batch_width: int,
    call_base_settings: dict[str, Any],
    eval_fn: Any,
    best_tuple: tuple[float, Any, dict[str, Any], list[str], int, Any, int],
    beat_f0_limits: dict[str, Any],
    sample_rate: int,
    spoken_units: float | None,
) -> tuple[float, Any, dict[str, Any], list[str], int, Any, int, bool]:
    """Two-stage rescue when Wave 0/retries still breach hard `voice_engine 2.8.0` bounds.

    Stage 1: Reset to immutable `studio_prompt_cache` with orthogonal seed (`+10007`) and slightly firmer CFG.
    Stage 2: If `intra_f0_span_st > 4.20`, split long clause at midpoint punctuation, synthesize halves
             independently against `studio_prompt_cache`, and splice with a 120ms cushion + 15ms cosine fade.
    """
    best_penalty, best_audio, best_ac, best_reasons, attempts_used, best_feat_cpu, waves_used = best_tuple
    lo_bound = float(beat_f0_limits["min_median_hz"]) - 5.0
    hi_bound = float(beat_f0_limits["max_median_hz"]) + 7.0
    intra_rescue_cap = max(4.20, float(beat_f0_limits.get("max_intra_span_semitones", 2.7)) + 0.35)

    def _is_oob(ac_d: dict[str, Any]) -> bool:
        fm = ac_d.get("f0_med")
        return fm is not None and (float(fm) < lo_bound or float(fm) > hi_bound)

    cur_intra = float(best_ac.get("intra_f0_span_st") or 0.0)
    cur_oob = _is_oob(best_ac)
    if cur_intra <= intra_rescue_cap and not cur_oob:
        return (*best_tuple, False)

    rescued_used = False
    # Stage 1: Immutable studio anchor reset + orthogonal seeds
    r1_pen, r1_audio, r1_ac, r1_reasons, r1_att, r1_feat, r1_waves = _tts_backends.select_best_candidate_from_waves(
        backend=backend,
        target_text=target_text,
        prompt_cache=studio_prompt_cache,
        base_seed=int(base_seed) + 10007,
        base_cfg=round(float(base_cfg) + 0.12, 3),
        max_attempts=4,
        batch_width=min(4, max(2, int(cand_batch_width))),
        base_settings=call_base_settings,
        eval_fn=eval_fn,
        precomputed_wave0=None,
    )
    attempts_used += r1_att
    waves_used += r1_waves
    r1_intra = float(r1_ac.get("intra_f0_span_st") or 0.0)
    r1_oob = _is_oob(r1_ac)
    if (not r1_oob and cur_oob) or (
        r1_oob == cur_oob and (r1_intra < cur_intra - 1e-3 or (abs(r1_intra - cur_intra) <= 1e-3 and r1_pen < best_penalty))
    ):
        best_penalty, best_audio, best_ac, best_reasons, best_feat_cpu = r1_pen, r1_audio, r1_ac, r1_reasons, r1_feat
        cur_intra = r1_intra
        cur_oob = r1_oob
        rescued_used = True

    # Stage 2: Punctuation sub-split rescue when single long clause still swings > intra_rescue_cap
    if cur_intra > intra_rescue_cap:
        parts = _split_clause_for_intra_rescue(target_text)
        if parts is not None and np is not None:
            left_txt, right_txt = parts
            half_audios = []
            half_att = 0
            half_waves = 0
            for idx, part_txt in enumerate(parts):
                p_units = estimate_spoken_units(part_txt)
                def _eval_half(a_arr: Any, _pu: float = p_units) -> tuple[float, dict[str, Any], list[str]]:
                    ac_h = measure_waveform_acoustics(a_arr, sample_rate, spoken_units=_pu)
                    pen_h, reas_h = score_f0_guard(ac_h, beat_f0_limits.get("anchor_med"), beat_f0_limits)
                    return pen_h, ac_h, reas_h
                _, h_audio, _h_ac, _h_reas, h_att, _h_feat, h_waves = _tts_backends.select_best_candidate_from_waves(
                    backend=backend,
                    target_text=part_txt,
                    prompt_cache=studio_prompt_cache,
                    base_seed=int(base_seed) + 20011 + idx * 1009,
                    base_cfg=round(float(base_cfg) + 0.12, 3),
                    max_attempts=3,
                    batch_width=min(3, max(1, int(cand_batch_width))),
                    base_settings=call_base_settings,
                    eval_fn=_eval_half,
                    precomputed_wave0=None,
                )
                half_att += h_att
                half_waves += h_waves
                h_arr = np.asarray(h_audio, dtype=np.float32).reshape(-1)
                fade_n = min(int(round(0.015 * sample_rate)), h_arr.size // 4)
                if fade_n > 1:
                    ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(fade_n, dtype=np.float32) / float(fade_n)))
                    if idx == 1:
                        h_arr = h_arr.copy()
                        h_arr[:fade_n] *= ramp
                    else:
                        h_arr = h_arr.copy()
                        h_arr[-fade_n:] *= ramp[::-1]
                half_audios.append(h_arr)
            attempts_used += half_att
            waves_used += half_waves
            gap = np.zeros(int(round(0.120 * sample_rate)), dtype=np.float32)
            spliced = np.concatenate([half_audios[0], gap, half_audios[1]])
            sp_pen, sp_ac, sp_reasons = eval_fn(spliced)
            sp_intra = float(sp_ac.get("intra_f0_span_st") or 0.0)
            if sp_intra < cur_intra and (not _is_oob(sp_ac) or cur_oob):
                best_penalty, best_audio, best_ac, best_reasons, best_feat_cpu = sp_pen, spliced, sp_ac, sp_reasons, None
                rescued_used = True

    return best_penalty, best_audio, best_ac, best_reasons, attempts_used, best_feat_cpu, waves_used, rescued_used


def resolve_f0_guard_limits(ref_f0_med: float | None, runtime_profile: dict) -> dict[str, float | int]:
    """Compute speaker-anchored 6D F0 + intra-segment stability + spectral + speaking-rate continuity guard limits.

    Scales relative to `anchor` (`ref_f0_med`) without clamping baritone voices (`~118-123 Hz`) up to a female `232 Hz` ceiling.
    """
    anchor = float(ref_f0_med) if (ref_f0_med and ref_f0_med > 0) else 185.0
    return {
        "max_median_hz": float(
            runtime_profile.get("f0_max_median_hz", min(285.0, max(136.0, round(anchor * 1.23, 1))))
        ),
        "min_median_hz": float(runtime_profile.get("f0_min_median_hz", max(82.0, round(anchor * 0.80, 1)))),
        "max_p98_hz": float(
            runtime_profile.get("f0_max_p98_hz", min(365.0, max(178.0, round(anchor * 1.56, 1))))
        ),
        "max_jump_semitones": float(runtime_profile.get("f0_max_beat_jump_semitones", 2.2)),
        "max_adj_jump_semitones": float(runtime_profile.get("f0_max_adj_jump_semitones", 1.8)),
        "max_intra_span_semitones": float(runtime_profile.get("f0_max_intra_span_semitones", 2.7)),
        "max_intra_timbre_dist": float(runtime_profile.get("max_intra_timbre_dist", 0.27)),
        "max_tilt_jump_db": float(runtime_profile.get("max_tilt_jump_db", 3.6)),
        "max_timbre_dist": float(runtime_profile.get("max_timbre_dist", 0.29)),
        "max_cps_drift_ratio": float(runtime_profile.get("max_cps_drift_ratio", 0.11)),
        "target_voiced_cps": float(runtime_profile.get("target_voiced_cps") or 0.0),
        "pace_guard": int(bool(runtime_profile.get("pace_guard", True))),
        "max_retries": max(0, int(runtime_profile.get("f0_max_retries", 5))),
    }


def score_f0_guard(
    stats: dict[str, Any],
    anchor_med: float | None,
    limits: dict[str, float | int],
    *,
    prev_stats: dict[str, Any] | None = None,
    anchor_stats: dict[str, Any] | None = None,
    target_cps: float | None = None,
) -> tuple[float, list[str]]:
    """Return `(penalty, reasons)` evaluating F0 range, anchor drift, intra-segment collapse, timbre, AND speaking-rate continuity."""
    f0_med = stats.get("f0_med")
    f0_p98 = stats.get("f0_p98")
    if f0_med is None or f0_p98 is None:
        return 0.0, []
    med = float(f0_med)
    p98 = float(f0_p98)
    max_med = float(limits["max_median_hz"])
    min_med = float(limits["min_median_hz"])
    max_p98 = float(limits["max_p98_hz"])
    max_jump = float(limits["max_jump_semitones"])
    max_adj_jump = float(limits.get("max_adj_jump_semitones", max_jump))
    max_intra_span = float(limits.get("max_intra_span_semitones", 2.7))
    max_intra_timbre = float(limits.get("max_intra_timbre_dist", 0.27))
    max_tilt_jump = float(limits.get("max_tilt_jump_db", 3.6))
    max_timbre_dist = float(limits.get("max_timbre_dist", 0.29))
    max_cps_drift = float(limits.get("max_cps_drift_ratio", 0.11))
    pace_guard_on = bool(limits.get("pace_guard", 1))

    penalty = 0.0
    reasons: list[str] = []
    if med > max_med:
        penalty += (med - max_med) * 2.2
        reasons.append(f"f0_med={med:.1f}>{max_med:.1f}Hz")
    if med < min_med:
        penalty += (min_med - med) * 2.2
        reasons.append(f"f0_med={med:.1f}<{min_med:.1f}Hz")
    if p98 > max_p98:
        penalty += (p98 - max_p98) * 1.6
        reasons.append(f"f0_p98={p98:.1f}>{max_p98:.1f}Hz")

    intra_span = float(stats.get("intra_f0_span_st") or 0.0)
    if intra_span > max_intra_span:
        penalty += (intra_span - max_intra_span) * 22.0
        reasons.append(f"intra_span={intra_span:.2f}st>{max_intra_span:.2f}st")
    intra_max = stats.get("intra_f0_max")
    if intra_max is not None and float(intra_max) > max_med * 1.05:
        over_hi = float(intra_max) - max_med * 1.05
        penalty += over_hi * 1.8
        reasons.append(f"intra_f0_max={float(intra_max):.1f}>{max_med * 1.05:.1f}Hz")
    intra_min = stats.get("intra_f0_min")
    if intra_min is not None and float(intra_min) < min_med * 0.94:
        under_lo = min_med * 0.94 - float(intra_min)
        penalty += under_lo * 1.8
        reasons.append(f"intra_f0_min={float(intra_min):.1f}<{min_med * 0.94:.1f}Hz")
    intra_td = float(stats.get("intra_timbre_max_dist") or 0.0)
    if intra_td > max_intra_timbre:
        penalty += (intra_td - max_intra_timbre) * 75.0
        reasons.append(f"intra_timbre={intra_td:.3f}>{max_intra_timbre:.3f}")

    if anchor_med and anchor_med > 0 and med > 0:
        jump_st = abs(12.0 * math.log2(med / float(anchor_med)))
        if jump_st > max_jump:
            penalty += (jump_st - max_jump) * 19.0
            reasons.append(f"beat_jump={jump_st:.2f}st>{max_jump:.2f}st")

    if prev_stats and prev_stats.get("f0_med") and med > 0:
        prev_med = float(prev_stats["f0_med"])
        if prev_med > 0:
            adj_st = abs(12.0 * math.log2(med / prev_med))
            if adj_st > max_adj_jump:
                penalty += (adj_st - max_adj_jump) * 21.0
                reasons.append(f"adj_jump={adj_st:.2f}st>{max_adj_jump:.2f}st")
        prev_tail = prev_stats.get("tail_f0_med") or prev_stats.get("f0_med")
        cur_head = stats.get("head_f0_med") or med
        if prev_tail and float(prev_tail) > 0 and float(cur_head) > 0:
             seam_st = abs(12.0 * math.log2(float(cur_head) / float(prev_tail)))
             seam_cap = max_adj_jump + 0.45
             if seam_st > seam_cap:
                 penalty += (seam_st - seam_cap) * 16.0
                 reasons.append(f"seam_jump={seam_st:.2f}st>{seam_cap:.2f}st")

    cur_tilt = stats.get("spectral_tilt_db")
    cur_tvec = stats.get("timbre_vec")
    for label, ref_s in (("adj", prev_stats), ("anc", anchor_stats)):
        if not ref_s:
            continue
        ref_tilt = ref_s.get("spectral_tilt_db")
        if cur_tilt is not None and ref_tilt is not None:
            dt = abs(float(cur_tilt) - float(ref_tilt))
            if dt > max_tilt_jump:
                penalty += (dt - max_tilt_jump) * 7.5
                reasons.append(f"{label}_tilt={dt:.2f}dB>{max_tilt_jump:.2f}dB")
        ref_tvec = ref_s.get("timbre_vec")
        tdist = _timbre_distance(cur_tvec, ref_tvec)
        if tdist is not None and tdist > max_timbre_dist:
            penalty += (tdist - max_timbre_dist) * 85.0
            reasons.append(f"{label}_timbre={tdist:.3f}>{max_timbre_dist:.3f}")

    cur_cps = stats.get("voiced_cps")
    eff_target_cps = float(target_cps) if (target_cps and target_cps > 0.5) else float(limits.get("target_voiced_cps") or 0.0)
    if pace_guard_on and cur_cps is not None and cur_cps > 0.5 and eff_target_cps > 0.5:
        cps_drift = abs(float(cur_cps) - eff_target_cps) / eff_target_cps
        if cps_drift > max_cps_drift:
            penalty += (cps_drift - max_cps_drift) * 95.0
            reasons.append(f"pace_drift={cps_drift * 100.0:.1f}%>{max_cps_drift * 100.0:.1f}%({cur_cps:.2f}vs{eff_target_cps:.2f}cps)")

    return round(penalty, 3), reasons


def trim_waveform_breath_edges(
    audio: np.ndarray,
    sample_rate: int,
    *,
    pre_cushion_ms: int = 105,
    post_cushion_ms: int = 145,
    fade_in_ms: int = 12,
    fade_out_ms: int = 20,
) -> np.ndarray:
    """Remove detached pre-roll dead air and isolated opening/closing breath noise while preserving fricative/lateral attacks."""
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return arr
    win = max(1, int(round(sample_rate * 0.005)))
    if arr.size < win * 12:
        return arr
    n_win = arr.size // win
    trimmed_view = arr[: n_win * win].reshape(n_win, win)
    env = np.sqrt(np.mean(trimmed_view * trimmed_view, axis=1))
    peak = float(np.max(env))
    if peak <= 1e-5:
        return arr

    hi_thr = max(0.007, peak * 0.055)
    lo_thr = max(0.0018, peak * 0.010)
    first_voicing = 0
    for idx in range(max(1, n_win - 3)):
        if bool(np.all(env[idx : idx + 4] >= hi_thr)):
            first_voicing = idx
            break
    onset_win = first_voicing
    min_back = max(0, first_voicing - 42)
    while onset_win > min_back and env[onset_win - 1] >= lo_thr:
        onset_win -= 1

    hi_tail_thr = max(0.008, peak * 0.055)
    lo_tail_thr = max(0.0025, peak * 0.013)
    last_voicing = n_win - 1
    for idx in range(n_win - 4, -1, -1):
        if bool(np.all(env[idx : idx + 4] >= hi_tail_thr)):
            last_voicing = idx + 3
            break
    offset_win = last_voicing
    max_fwd = min(n_win - 1, last_voicing + 36)
    while offset_win < max_fwd and env[offset_win + 1] >= lo_tail_thr:
        offset_win += 1

    start_sample = max(0, onset_win * win - int(round(sample_rate * pre_cushion_ms / 1000.0)))
    end_sample = min(arr.size, (offset_win + 1) * win + int(round(sample_rate * post_cushion_ms / 1000.0)))
    if end_sample <= start_sample + win * 8:
        return arr

    out = arr[start_sample:end_sample].copy()
    fi = min(out.size // 4, int(round(sample_rate * fade_in_ms / 1000.0)))
    if fi > 1:
        ramp_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fi, dtype=np.float32)))
        out[:fi] *= ramp_in
    fo = min(out.size // 4, int(round(sample_rate * fade_out_ms / 1000.0)))
    if fo > 1:
        ramp_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fo, dtype=np.float32)))
        out[-fo:] *= ramp_out
    return out


def _resolve_plugin_anchor_path(raw_path: str | None, runtime_root: Path | None) -> str:
    """Remap missing host anchor paths onto `<runtime_root>/anchors/<basename>` or `<vox_root>/<basename>`."""
    if not raw_path:
        return ""
    p = Path(raw_path)
    if p.is_file():
        return str(p)
    cands: list[Path] = []
    if runtime_root is not None:
        cands.extend([runtime_root / "anchors" / p.name, runtime_root / p.name])
    vox_env = _v4_cfg_get('voxcpm_root', "").strip()
    if vox_env:
        vr = Path(vox_env).expanduser()
        cands.extend([vr / p.name, vr / "anchors" / p.name])
    for cand in cands:
        if cand.is_file():
            return str(cand)
    return str(p)


def build_target_text(
    model_text: str,
    direction: str | None,
    prompt_text: str | None,
    *,
    disable_direction_prefix: bool = False,
) -> str:
    """Only attach parenthesized style instructions when prompt_text continuation is not active."""
    if direction and not disable_direction_prefix and not (prompt_text or "").strip():
        return f"({direction}){model_text}"
    return model_text


def _file_sig(path_str: str | None) -> tuple[str, int, int] | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        return None
    st = p.stat()
    return (os.path.abspath(str(p)), int(st.st_mtime_ns), int(st.st_size))


def _lru_get_prompt_bundle(
    model: Any,
    lru: OrderedDict[tuple[Any, ...], dict[str, Any]],
    *,
    reference: str,
    prompt_wav: str | None,
    prompt_text: str,
    sf_mod: Any,
    prompt_only_continuation: bool = False,
) -> tuple[dict[str, Any], bool]:
    ref_sig = _file_sig(reference)
    pw_sig = _file_sig(prompt_wav) if (prompt_text and prompt_wav) else None
    key = (ref_sig, pw_sig, prompt_text if (prompt_text and prompt_wav) else "", bool(prompt_only_continuation))
    flight_key = (id(lru), key)

    while True:
        with _PROMPT_LRU_GLOBAL_LOCK:
            cached = lru.get(key)
            if cached is not None:
                lru.move_to_end(key)
                return cached, True
            wait_ev = _PROMPT_LRU_INFLIGHT.get(flight_key)
            if wait_ev is None:
                own_ev = threading.Event()
                _PROMPT_LRU_INFLIGHT[flight_key] = own_ev
                break
        # Another stream is encoding this cold speaker anchor right now; await singleflight completion.
        wait_ev.wait(timeout=120.0)
        with _PROMPT_LRU_GLOBAL_LOCK:
            cached = lru.get(key)
            if cached is not None:
                lru.move_to_end(key)
                return cached, True
            if _PROMPT_LRU_INFLIGHT.get(flight_key) is wait_ev:
                # Timed out waiting on stuck builder; fall through to encode independently.
                own_ev = threading.Event()
                _PROMPT_LRU_INFLIGHT[flight_key] = own_ev
                break

    try:
        auto_sanitize = _v4_cfg_get('voxcpm_disable_anchor_sanitize', "0").strip() != "1"
        ref_audio, ref_sr = sf_mod.read(reference, dtype="float32")
        eff_ref = reference
        eff_prompt_wav = prompt_wav
        if auto_sanitize:
            san_ref, was_ref_san, ref_noise_meta = _vng.sanitize_anchor_wav_file(
                reference,
                preloaded=(ref_audio, int(ref_sr)),
            )
            if san_ref and was_ref_san:
                eff_ref = san_ref
                ref_audio, ref_sr = _vng._read_wav_f32(eff_ref)
                print(
                    f"[voxcpm_worker] INFO: auto-sanitized noisy reference anchor {Path(reference).name} "
                    f"(pause_p12 {ref_noise_meta.get('before', {}).get('pause_p12_dbfs')} -> "
                    f"{ref_noise_meta.get('after', {}).get('pause_p12_dbfs')} dBFS)",
                    file=sys.stderr,
                    flush=True,
                )
            if prompt_wav and Path(prompt_wav).is_file() and os.path.abspath(prompt_wav) == os.path.abspath(reference):
                eff_prompt_wav = eff_ref

        ref_stats = measure_waveform_acoustics(ref_audio, int(ref_sr))
        ref_f0_med = ref_stats.get("f0_med")
        prompt_anchor_stats: dict[str, Any] | None = None
        if prompt_wav and Path(prompt_wav).is_file() and os.path.abspath(prompt_wav) != os.path.abspath(reference):
            p_audio, p_sr = sf_mod.read(prompt_wav, dtype="float32")
            if auto_sanitize:
                san_pw, was_pw_san, pw_noise_meta = _vng.sanitize_anchor_wav_file(
                    prompt_wav,
                    preloaded=(p_audio, int(p_sr)),
                )
                if san_pw and was_pw_san:
                    eff_prompt_wav = san_pw
                    p_audio, p_sr = _vng._read_wav_f32(eff_prompt_wav)
                    print(
                        f"[voxcpm_worker] INFO: auto-sanitized noisy prompt anchor {Path(prompt_wav).name} "
                        f"(pause_p12 {pw_noise_meta.get('before', {}).get('pause_p12_dbfs')} -> "
                        f"{pw_noise_meta.get('after', {}).get('pause_p12_dbfs')} dBFS)",
                        file=sys.stderr,
                        flush=True,
                    )
            prompt_anchor_stats = measure_waveform_acoustics(
                p_audio,
                int(p_sr),
                spoken_units=estimate_spoken_units(prompt_text) if prompt_text else None,
            )
            # Keep true speaker F0 anchor from `reference` when using Two-Stage Style-Anchor (`prompt_only_continuation`),
            # so an expressive style anchor never shifts the speaker's F0 guard range away from their true voice!
            if prompt_anchor_stats.get("f0_med") and not prompt_only_continuation:
                ref_f0_med = prompt_anchor_stats["f0_med"]

        build_pc = model.build_prompt_cache if hasattr(model, "build_prompt_cache") else model.tts_model.build_prompt_cache
        if prompt_text and eff_prompt_wav:
            ref_only_prompt_cache = build_pc(reference_wav_path=eff_ref)
            if prompt_only_continuation:
                prompt_cache = build_pc(prompt_text=prompt_text, prompt_wav_path=eff_prompt_wav)
            else:
                prompt_cache = build_pc(prompt_text=prompt_text, prompt_wav_path=eff_prompt_wav, reference_wav_path=eff_ref)
        else:
            prompt_cache = build_pc(reference_wav_path=eff_ref)
            ref_only_prompt_cache = prompt_cache

        bundle = {
            "prompt_cache": prompt_cache,
            "ref_only_prompt_cache": ref_only_prompt_cache,
            "ref_f0_med": ref_f0_med,
            "ref_stats": ref_stats,
            "prompt_anchor_stats": prompt_anchor_stats or ref_stats,
        }
        with _PROMPT_LRU_GLOBAL_LOCK:
            lru[key] = bundle
            while len(lru) > PROMPT_CACHE_LRU_MAX:
                lru.popitem(last=False)
        return bundle, False
    finally:
        with _PROMPT_LRU_GLOBAL_LOCK:
            if _PROMPT_LRU_INFLIGHT.get(flight_key) is own_ev:
                _PROMPT_LRU_INFLIGHT.pop(flight_key, None)
        own_ev.set()


def _sync_device(torch_mod: Any, device: str) -> None:
    if torch_mod is None:
        return
    if device.startswith("cuda") and torch_mod.cuda.is_available():
        torch_mod.cuda.synchronize()
    elif device.startswith("mps") and hasattr(torch_mod, "mps") and torch_mod.backends.mps.is_available():
        torch_mod.mps.synchronize()


def _mark_cudagraph_step(torch_mod: Any, device: str) -> None:
    if device.startswith("cuda") and hasattr(torch_mod, "compiler") and hasattr(torch_mod.compiler, "cudagraph_mark_step_begin"):
        try:
            torch_mod.compiler.cudagraph_mark_step_begin()
        except Exception:
            pass


def synthesize_job_with_model(
    model: Any,
    job: dict[str, Any],
    *,
    device: str,
    prompt_cache_lru: OrderedDict[tuple[Any, ...], dict[str, Any]] | None = None,
    emit_fn: Callable[[dict[str, Any]], None] | None = None,
    load_seconds: float = 0.0,
    optimized: bool = False,
    active_streams_fn: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Synthesize all beats in `job` using an already-loaded VoxCPM2 model & bounded prompt_cache LRU."""
    import soundfile as sf
    try:
        import torch  # type: ignore
    except ModuleNotFoundError:
        torch = None  # type: ignore

    started_job = time.perf_counter()
    runtime_profile = job.get("runtime_profile", {})
    if runtime_profile.get("normalize", False):
        raise ValueError("Cached VoxCPM generation requires normalize=false")

    backend = model if hasattr(model, "generate_candidates_batch") else _tts_backends.PyTorchLegacyTTSBackend(model, device=device, optimized=optimized, load_seconds=load_seconds)
    # Skip redundant parent-process CUDA sync when backend runs out-of-process (`nano_vllm`) or non-PyTorch (`mlx`/`openai_compat`),
    # avoiding an extra ~400 MiB WSL2 `/dev/dxg` WDDM CUDA context inside the worker dispatcher process.
    need_torch_sync = backend.backend_id == "pytorch_legacy"

    lru = prompt_cache_lru if prompt_cache_lru is not None else OrderedDict()
    rt_root_raw = str(job.get("runtime_root") or "").strip()
    rt_root_path = Path(rt_root_raw) if rt_root_raw else None
    reference = _resolve_plugin_anchor_path(job.get("reference"), rt_root_path)
    raw_prompt_text = (job.get("prompt_text") or "").strip()
    prompt_text = normalize_continuation_prompt_text(raw_prompt_text)
    raw_prompt_wav = job.get("prompt_wav_path") or (reference if raw_prompt_text else None)
    prompt_wav = _resolve_plugin_anchor_path(raw_prompt_wav, rt_root_path) if raw_prompt_wav else None
    patched_beats_in: list[dict[str, Any]] = []
    for _b in (job.get("beats") or []):
        if isinstance(_b, dict):
            _bc = dict(_b)
            if _bc.get("reference"):
                _bc["reference"] = _resolve_plugin_anchor_path(str(_bc["reference"]), rt_root_path)
            if _bc.get("prompt_wav_path"):
                _bc["prompt_wav_path"] = _resolve_plugin_anchor_path(str(_bc["prompt_wav_path"]), rt_root_path)
            patched_beats_in.append(_bc)
        else:
            patched_beats_in.append(_b)
    job = {**job, "reference": reference, "prompt_wav_path": prompt_wav, "beats": patched_beats_in}
    prompt_only_cont = bool(runtime_profile.get("prompt_only_continuation", False))
    direction = (job.get("direction") or "").strip() or (
        "Professional science education narration, clear and composed."
    )
    job_primary_lang = str(job.get("language") or "zh").strip().lower().split("-")[0]
    auto_lang_continuation = bool(runtime_profile.get("auto_lang_continuation", True))
    rolling_beat_continuation = bool(runtime_profile.get("rolling_beat_continuation", False))
    seed = int(job.get("seed", 1601))
    settings: dict[str, Any] = {
        "cfg_value": float(runtime_profile.get("cfg_value", 2.0)),
        "inference_timesteps": int(runtime_profile.get("inference_timesteps", 10)),
        "max_len": int(runtime_profile.get("max_len", 4096)),
        "retry_badcase": bool(runtime_profile.get("retry_badcase", False)),
    }
    if "retry_badcase_max_times" in runtime_profile:
        settings["retry_badcase_max_times"] = int(runtime_profile["retry_badcase_max_times"])
    if "retry_badcase_ratio_threshold" in runtime_profile:
        settings["retry_badcase_ratio_threshold"] = float(runtime_profile["retry_badcase_ratio_threshold"])

    t_pc = time.perf_counter()
    pc_bundle, cache_hit = _lru_get_prompt_bundle(
        model,
        lru,
        reference=reference,
        prompt_wav=prompt_wav,
        prompt_text=prompt_text,
        sf_mod=sf,
        prompt_only_continuation=prompt_only_cont,
    )
    prompt_cache = pc_bundle["prompt_cache"]
    ref_only_prompt_cache = pc_bundle["ref_only_prompt_cache"]
    ref_f0_med = pc_bundle["ref_f0_med"]
    prompt_anchor_stats = pc_bundle["prompt_anchor_stats"]
    if need_torch_sync:
        _sync_device(torch, device)

    f0_guard_enabled = bool(runtime_profile.get("f0_guard", True))
    f0_limits = resolve_f0_guard_limits(ref_f0_med, runtime_profile)

    ready_evt = {
        "status": "model_and_reference_ready",
        "reference_encodings": 0 if cache_hit else 1,
        "prompt_cache_hit": cache_hit,
        "clone_mode": prompt_cache.get("mode", "reference"),
        "auto_lang_continuation": auto_lang_continuation,
        "ref_f0_med": ref_f0_med,
        "f0_guard": f0_guard_enabled,
        "f0_limits": f0_limits if f0_guard_enabled else None,
        "optimize": optimized,
        "tts_backend": backend.backend_id,
        "load_seconds": round(load_seconds, 3),
        "seconds": round(time.perf_counter() - t_pc + load_seconds, 3),
        "device": device,
        "mps_watermarks": {
            key: os.environ.get(f"PYTORCH_MPS_{key.upper()}_WATERMARK_RATIO")
            for key in ("low", "high")
        },
    }
    if emit_fn is not None:
        emit_fn(ready_evt)

    sample_rate = int(backend.sample_rate)
    default_pitch_shift_ratio = float(job.get("pitch_shift_ratio", 1.0))

    default_spk_key = str(job.get("speaker") or os.path.abspath(reference))
    spk_accepted_medians: dict[tuple[str, str], list[float]] = {}
    spk_accepted_cps: dict[tuple[str, str], list[float]] = {}
    spk_prev_stats: dict[tuple[str, str], dict[str, Any]] = {}
    spk_anchor_stats: dict[tuple[str, str], dict[str, Any]] = {}
    if prompt_anchor_stats is not None:
        spk_anchor_stats[(default_spk_key, job_primary_lang)] = prompt_anchor_stats
        if prompt_anchor_stats.get("voiced_cps"):
            spk_accepted_cps[(default_spk_key, job_primary_lang)] = [float(prompt_anchor_stats["voiced_cps"])]
    spk_dynamic_caches: dict[tuple[str, str], dict[str, Any]] = {}
    spk_rolling_caches: dict[tuple[str, str], dict[str, Any]] = {}

    beat_events: list[dict[str, Any]] = []
    total_audio_s = 0.0
    total_attempts = 0
    rerolled_count = 0
    outputs_written: list[str] = []

    cb_backend = backend.backend_id in ("nano_vllm", "vllm_omni")
    wave0_env_raw = _v4_cfg_get('nanovllm_wave0_width', "").strip()
    # Default off: 2-stream 25-step audit showed wave0_width=1 degrades max_adj_jump_st (2.40 -> 4.03); opt in explicitly only.
    adaptive_wave0 = _v4_cfg_get('nanovllm_adaptive_wave0', "0").strip().lower() in ("1", "true", "yes", "on")
    wave0_width_cfg = max(1, int(wave0_env_raw or "2")) if cb_backend else 1
    microbatch_cap = (
        max(1, int(_v4_cfg_get('nanovllm_beat_microbatch', "4") or 4))
        if (cb_backend and hasattr(backend, "generate_multi_beat_candidates_batch"))
        else 1
    )

    def _prepare_beat_ctx(beat_obj: dict[str, Any]) -> dict[str, Any]:
        model_text = beat_obj.get("model_text", beat_obj.get("text", ""))
        beat_direction = (beat_obj.get("direction") or "").strip() or direction
        beat_lang = str(beat_obj.get("lang") or job_primary_lang).strip().lower().split("-")[0]

        beat_rt = dict(runtime_profile)
        if isinstance(beat_obj.get("runtime_profile"), dict):
            beat_rt.update(beat_obj["runtime_profile"])
        if isinstance(beat_obj.get("f0_limits_override"), dict):
            beat_rt.update(beat_obj["f0_limits_override"])
        beat_po_cont = bool(beat_rt.get("prompt_only_continuation", prompt_only_cont))

        beat_ref = str(beat_obj.get("reference") or reference)
        has_custom_ref = os.path.abspath(beat_ref) != os.path.abspath(reference)
        raw_beat_pt = (
            str(beat_obj["prompt_text"]).strip()
            if "prompt_text" in beat_obj and beat_obj["prompt_text"] is not None
            else ("" if has_custom_ref else raw_prompt_text)
        )
        beat_prompt_text = normalize_continuation_prompt_text(raw_beat_pt)
        beat_prompt_wav = (
            str(beat_obj["prompt_wav_path"])
            if beat_obj.get("prompt_wav_path")
            else (beat_ref if raw_beat_pt else (None if has_custom_ref else prompt_wav))
        )

        if has_custom_ref or beat_obj.get("prompt_wav_path") or ("prompt_text" in beat_obj and beat_prompt_text) or (beat_po_cont != prompt_only_cont):
            cur_bundle, _ = _lru_get_prompt_bundle(
                model,
                lru,
                reference=beat_ref,
                prompt_wav=beat_prompt_wav,
                prompt_text=beat_prompt_text,
                sf_mod=sf,
                prompt_only_continuation=beat_po_cont,
            )
        else:
            cur_bundle = pc_bundle

        cur_prompt_cache = cur_bundle["prompt_cache"]
        cur_ref_only_cache = cur_bundle["ref_only_prompt_cache"]
        cur_ref_f0_med = cur_bundle["ref_f0_med"]
        cur_prompt_anchor_stats = cur_bundle["prompt_anchor_stats"]

        spk_key = str(beat_obj.get("speaker") or os.path.abspath(beat_ref))
        trk_key = (spk_key, beat_lang)
        if cur_prompt_anchor_stats is not None and trk_key not in spk_anchor_stats:
            spk_anchor_stats[trk_key] = cur_prompt_anchor_stats

        beat_f0_guard = bool(beat_rt.get("f0_guard", f0_guard_enabled))
        beat_f0_limits = resolve_f0_guard_limits(cur_ref_f0_med, beat_rt)
        beat_max_attempts = 1 + (int(beat_f0_limits["max_retries"]) if beat_f0_guard else 0)
        beat_pitch_shift = float(beat_obj.get("pitch_shift_ratio", default_pitch_shift_ratio))

        used_dynamic_anchor = False
        used_rolling_continuation = False
        if (
            rolling_beat_continuation
            and not beat_po_cont
            and not beat_obj.get("prompt_wav_path")
            and trk_key in spk_rolling_caches
        ):
            # Dual-anchor rolling continuation: permanently anchor speaker identity on original
            # studio `cur_ref_only_cache` while conditioning prosody tail on the previous sentence.
            active_prompt_cache = spk_rolling_caches[trk_key]
            effective_pt_for_target = str(active_prompt_cache.get("prompt_text") or "")
            used_rolling_continuation = True
        elif not beat_prompt_text:
            if auto_lang_continuation and trk_key in spk_dynamic_caches:
                active_prompt_cache = spk_dynamic_caches[trk_key]
                effective_pt_for_target = active_prompt_cache.get("prompt_text", "anchor ")
                used_dynamic_anchor = True
            else:
                if cur_ref_only_cache is None:
                    ref_only_bundle, _ = _lru_get_prompt_bundle(
                        model,
                        lru,
                        reference=beat_ref,
                        prompt_wav=None,
                        prompt_text="",
                        sf_mod=sf,
                    )
                    cur_ref_only_cache = ref_only_bundle["prompt_cache"]
                    cur_bundle["ref_only_prompt_cache"] = cur_ref_only_cache
                active_prompt_cache = cur_ref_only_cache
                effective_pt_for_target = ""
        else:
            active_prompt_cache = cur_prompt_cache
            effective_pt_for_target = beat_prompt_text

        prompt = build_target_text(
            model_text,
            beat_direction,
            effective_pt_for_target,
            disable_direction_prefix=bool(beat_rt.get("disable_direction_prefix", False)),
        )
        spoken_units = estimate_spoken_units(model_text)
        base_cfg = float(beat_rt.get("cfg_value", settings["cfg_value"]))
        cand_batch_width = int(beat_rt.get("f0_candidate_batch_width") or (4 if cb_backend else 3))
        call_base_settings = dict(settings)
        if beat_rt.get("eager_parallel_wave0"):
            call_base_settings["eager_parallel_wave0"] = True
        if cb_backend:
            if beat_rt.get("wave0_width") is not None:
                eff_w0 = int(beat_rt["wave0_width"])
            elif wave0_env_raw:
                eff_w0 = wave0_width_cfg
            else:
                live_streams = int(active_streams_fn()) if callable(active_streams_fn) else 1
                eff_w0 = 1 if (adaptive_wave0 and live_streams >= 2) else 2
            call_base_settings["wave0_width"] = max(1, min(beat_max_attempts, eff_w0))

        # Anchor-ready means this beat won't mint a new dynamic/rolling cache needed by the next beat.
        anchor_locked = (
            (not rolling_beat_continuation)
            and (bool(beat_prompt_text) or (not auto_lang_continuation) or (trk_key in spk_dynamic_caches))
        )
        return {
            "beat": beat_obj,
            "model_text": model_text,
            "beat_lang": beat_lang,
            "beat_rt": beat_rt,
            "beat_prompt_text": beat_prompt_text,
            "cur_prompt_cache": cur_prompt_cache,
            "cur_ref_only_cache": cur_ref_only_cache,
            "cur_ref_f0_med": cur_ref_f0_med,
            "trk_key": trk_key,
            "beat_f0_guard": beat_f0_guard,
            "beat_f0_limits": beat_f0_limits,
            "beat_max_attempts": beat_max_attempts,
            "beat_pitch_shift": beat_pitch_shift,
            "used_dynamic_anchor": used_dynamic_anchor,
            "used_rolling_continuation": used_rolling_continuation,
            "beat_po_cont": beat_po_cont,
            "active_prompt_cache": active_prompt_cache,
            "prompt": prompt,
            "spoken_units": spoken_units,
            "base_cfg": base_cfg,
            "cand_batch_width": cand_batch_width,
            "call_base_settings": call_base_settings,
            "anchor_locked": anchor_locked,
            "has_custom_ref": has_custom_ref,
        }

    beats_list = list(job["beats"])
    b_idx = 0
    while b_idx < len(beats_list):
        group_ctxs: list[dict[str, Any]] = []
        first_ctx = _prepare_beat_ctx(beats_list[b_idx])
        group_ctxs.append(first_ctx)
        b_idx += 1

        # Pack up to `microbatch_cap` consecutive same-track, anchor-locked beats sharing the same prompt cache.
        if microbatch_cap > 1 and first_ctx["anchor_locked"] and first_ctx["beat_f0_guard"]:
            first_trk = first_ctx["trk_key"]
            first_pc = first_ctx["active_prompt_cache"]
            while len(group_ctxs) < microbatch_cap and b_idx < len(beats_list):
                nxt_ctx = _prepare_beat_ctx(beats_list[b_idx])
                if (
                    nxt_ctx["anchor_locked"]
                    and nxt_ctx["trk_key"] == first_trk
                    and nxt_ctx["active_prompt_cache"] is first_pc
                    and not nxt_ctx["has_custom_ref"]
                ):
                    group_ctxs.append(nxt_ctx)
                    b_idx += 1
                else:
                    # Process this boundary beat in the next iteration cleanly.
                    pending_boundary_ctx = nxt_ctx
                    break
            else:
                pending_boundary_ctx = None
        else:
            pending_boundary_ctx = None

        precomputed_waves: list[list[tuple[np.ndarray, Any]] | None] = [None] * len(group_ctxs)
        t_batch_start = time.perf_counter()
        if len(group_ctxs) > 1:
            mb_reqs = []
            for ctx in group_ctxs:
                b_seed = int(ctx["beat"].get("seed", seed))
                b_cfg = float(ctx["base_cfg"])
                w0 = max(1, min(int(ctx["beat_max_attempts"]), int(ctx["call_base_settings"].get("wave0_width") or wave0_width_cfg)))
                w_seeds = [b_seed + i * 997 for i in range(w0)]
                w_cfgs = [b_cfg if i == 0 else round(max(1.55, b_cfg - 0.10 * i), 3) for i in range(w0)]
                mb_reqs.append({
                    "target_text": ctx["prompt"],
                    "prompt_cache": ctx["active_prompt_cache"],
                    "candidate_seeds": w_seeds,
                    "candidate_cfgs": w_cfgs,
                    "base_settings": {k: v for k, v in ctx["call_base_settings"].items() if k not in ("eager_parallel_wave0", "wave0_width")},
                })
            mb_results = backend.generate_multi_beat_candidates_batch(mb_reqs)
            for gi, res_list in enumerate(mb_results):
                precomputed_waves[gi] = res_list

        batch_gen_elapsed = time.perf_counter() - t_batch_start

        for gi, ctx in enumerate(group_ctxs):
            t_b = time.perf_counter()
            beat = ctx["beat"]
            model_text = ctx["model_text"]
            beat_lang = ctx["beat_lang"]
            beat_rt = ctx["beat_rt"]
            beat_prompt_text = ctx["beat_prompt_text"]
            cur_ref_only_cache = ctx["cur_ref_only_cache"]
            cur_ref_f0_med = ctx["cur_ref_f0_med"]
            trk_key = ctx["trk_key"]
            beat_f0_guard = ctx["beat_f0_guard"]
            beat_f0_limits = ctx["beat_f0_limits"]
            beat_max_attempts = ctx["beat_max_attempts"]
            beat_pitch_shift = ctx["beat_pitch_shift"]
            used_dynamic_anchor = ctx["used_dynamic_anchor"]
            used_rolling_continuation = ctx["used_rolling_continuation"]
            beat_po_cont = ctx["beat_po_cont"]
            active_prompt_cache = ctx["active_prompt_cache"]
            prompt = ctx["prompt"]
            spoken_units = ctx["spoken_units"]
            base_cfg = ctx["base_cfg"]
            cand_batch_width = ctx["cand_batch_width"]
            call_base_settings = ctx["call_base_settings"]

            med_hist = spk_accepted_medians.get(trk_key) or []
            if cur_ref_f0_med and float(cur_ref_f0_med) > 0:
                if med_hist:
                    hist_med = float(np.median(med_hist))
                    # Clamp running median within +-1.2st of studio anchor and blend 65% studio + 35% episode
                    lo_clamp = float(cur_ref_f0_med) * (2.0 ** (-1.2 / 12.0))
                    hi_clamp = float(cur_ref_f0_med) * (2.0 ** (1.2 / 12.0))
                    clamped_hist = min(hi_clamp, max(lo_clamp, hist_med))
                    anchor_med = round(0.65 * float(cur_ref_f0_med) + 0.35 * clamped_hist, 2)
                else:
                    anchor_med = float(cur_ref_f0_med)
            else:
                anchor_med = float(np.median(med_hist)) if med_hist else None
            cps_hist = spk_accepted_cps.get(trk_key) or []
            explicit_target_cps = float(beat_f0_limits.get("target_voiced_cps") or 0.0)
            eff_target_cps = explicit_target_cps if explicit_target_cps > 0.5 else (float(np.median(cps_hist)) if cps_hist else None)
            prev_st = spk_prev_stats.get(trk_key)
            anc_st = spk_anchor_stats.get(trk_key)

            def _eval_cand_waveform(audio_arr: np.ndarray) -> tuple[float, dict[str, Any], list[str]]:
                ac_s = measure_waveform_acoustics(audio_arr, sample_rate, spoken_units=spoken_units)
                if not beat_f0_guard:
                    return 0.0, ac_s, []
                pen, reas = score_f0_guard(
                    ac_s,
                    anchor_med,
                    beat_f0_limits,
                    prev_stats=prev_st,
                    anchor_stats=anc_st,
                    target_cps=eff_target_cps,
                )
                return pen, ac_s, reas

            best_penalty, best_audio, best_ac, best_reasons, attempts_used, best_feat_cpu, waves_used = (
                _tts_backends.select_best_candidate_from_waves(
                    backend=backend,
                    target_text=prompt,
                    prompt_cache=active_prompt_cache,
                    base_seed=int(beat.get("seed", seed)),
                    base_cfg=base_cfg,
                    max_attempts=beat_max_attempts,
                    batch_width=cand_batch_width,
                    base_settings=call_base_settings,
                    eval_fn=_eval_cand_waveform,
                    precomputed_wave0=precomputed_waves[gi],
                )
            )
            studio_prompt_cache = ctx.get("cur_prompt_cache")
            rescue_triggered = False
            if beat_f0_guard and studio_prompt_cache is not None:
                best_penalty, best_audio, best_ac, best_reasons, attempts_used, best_feat_cpu, waves_used, rescue_triggered = (
                    _run_hard_gate_rescue_wave(
                        backend=backend,
                        target_text=prompt,
                        studio_prompt_cache=studio_prompt_cache,
                        base_seed=int(beat.get("seed", seed)),
                        base_cfg=base_cfg,
                        cand_batch_width=cand_batch_width,
                        call_base_settings=call_base_settings,
                        eval_fn=_eval_cand_waveform,
                        best_tuple=(best_penalty, best_audio, best_ac, best_reasons, attempts_used, best_feat_cpu, waves_used),
                        beat_f0_limits={**beat_f0_limits, "anchor_med": anchor_med},
                        sample_rate=sample_rate,
                        spoken_units=spoken_units,
                    )
                )
                if rescue_triggered:
                    spk_rolling_caches.pop(trk_key, None)

            raw_dur_s = float(best_audio.size) / float(max(1, sample_rate))
            if rolling_beat_continuation and not beat_po_cont:
                cand_f0_med = best_ac.get("f0_med")
                cand_intra_span = float(best_ac.get("intra_f0_span_st") or 0.0)
                ref_drift_ok = True
                if cur_ref_f0_med and float(cur_ref_f0_med) > 0 and cand_f0_med and float(cand_f0_med) > 0:
                    ref_drift_ok = abs(12.0 * math.log2(float(cand_f0_med) / float(cur_ref_f0_med))) <= 1.75
                timbre_drift_ok = True
                if anc_st and anc_st.get("timbre_vec") and best_ac.get("timbre_vec"):
                    td_anc = _timbre_distance(best_ac.get("timbre_vec"), anc_st.get("timbre_vec"))
                    if td_anc is not None and td_anc > 0.26:
                        timbre_drift_ok = False
                if (
                    best_feat_cpu is not None
                    and cur_ref_only_cache is not None
                    and 1.6 <= raw_dur_s <= 11.5
                    and best_penalty <= 6.5
                    and cand_intra_span <= 2.6
                    and ref_drift_ok
                    and timbre_drift_ok
                ):
                    roll_anchor_txt = normalize_continuation_prompt_text(model_text)
                    roll_merged = backend.merge_prompt_cache(cur_ref_only_cache, roll_anchor_txt, best_feat_cpu)
                    if roll_merged is not None:
                        spk_rolling_caches[trk_key] = roll_merged
                elif best_penalty > 9.0 or not ref_drift_ok or not timbre_drift_ok:
                    # Snap back to immutable studio `cur_prompt_cache` on the next sentence so drift never propagates
                    spk_rolling_caches.pop(trk_key, None)

            if (
                auto_lang_continuation
                and not rolling_beat_continuation
                and not beat_prompt_text
                and not used_dynamic_anchor
                and trk_key not in spk_dynamic_caches
                and best_feat_cpu is not None
                and cur_ref_only_cache is not None
                and 1.6 <= raw_dur_s <= 11.5
                and best_penalty <= 8.0
            ):
                clean_anchor_txt = normalize_continuation_prompt_text(model_text)
                merged_cache = backend.merge_prompt_cache(cur_ref_only_cache, clean_anchor_txt, best_feat_cpu)
                if merged_cache is not None:
                    spk_dynamic_caches[trk_key] = merged_cache

            if bool(beat_rt.get("trim_preroll_breath", False)):
                pre_trim_size = int(best_audio.size)
                best_audio = trim_waveform_breath_edges(best_audio, sample_rate)
                if abs(int(best_audio.size) - pre_trim_size) > int(0.15 * sample_rate):
                    best_ac = measure_waveform_acoustics(best_audio, sample_rate, spoken_units=spoken_units)

            if best_ac.get("f0_med") is not None and best_penalty <= 18.0:
                spk_accepted_medians.setdefault(trk_key, []).append(float(best_ac["f0_med"]))
                if best_ac.get("voiced_cps") is not None:
                    spk_accepted_cps.setdefault(trk_key, []).append(float(best_ac["voiced_cps"]))
                spk_prev_stats[trk_key] = best_ac
                if trk_key not in spk_anchor_stats:
                    spk_anchor_stats[trk_key] = best_ac

            output = Path(beat["output"])
            output.parent.mkdir(parents=True, exist_ok=True)
            tid = threading.get_ident()
            tmp_out = output.with_name(f".{output.stem}.tmp.{os.getpid()}.{tid}{output.suffix}")
            if abs(beat_pitch_shift - 1.0) > 1e-4:
                raw_out = output.with_name(f".{output.stem}.raw.{os.getpid()}.{tid}{output.suffix}")
                sf.write(raw_out, best_audio, sample_rate, format="WAV")
                tempo = 1.0 / beat_pitch_shift
                filt = f"asetrate={sample_rate}*{beat_pitch_shift:.8f},aresample={sample_rate},atempo={tempo:.8f}"
                _v4_run_cmd(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(raw_out), "-af", filt, "-c:a", "pcm_s16le", str(tmp_out)],
                    check=True,
                )
                raw_out.unlink(missing_ok=True)
                os.replace(tmp_out, output)
            else:
                sf.write(tmp_out, best_audio, sample_rate, format="WAV")
                os.replace(tmp_out, output)

            final_dur_s = float(best_audio.size) / float(max(1, sample_rate))
            total_audio_s += final_dur_s
            total_attempts += attempts_used
            if attempts_used > 1:
                rerolled_count += 1
            outputs_written.append(str(output))
            del best_audio, best_feat_cpu
            if need_torch_sync:
                _sync_device(torch, device)

            per_beat_sec = (batch_gen_elapsed / len(group_ctxs)) + (time.perf_counter() - t_b) if len(group_ctxs) > 1 else (time.perf_counter() - t_b)
            b_evt = {
                "beat": beat["id"],
                "speaker": beat.get("speaker"),
                "lang": beat_lang,
                "clone_mode": active_prompt_cache.get("mode", "reference"),
                "rolling_continuation_used": used_rolling_continuation,
                "status": "synthesized",
                "sample_rate": sample_rate,
                "duration_seconds": round(final_dur_s, 3),
                "voiced_cps": best_ac.get("voiced_cps"),
                "f0_med": best_ac.get("f0_med"),
                "f0_p98": best_ac.get("f0_p98"),
                "spectral_tilt_db": best_ac.get("spectral_tilt_db"),
                "active_rms_db": best_ac.get("active_rms_db"),
                "attempts": attempts_used,
                "wave0_width": call_base_settings.get("wave0_width"),
                "candidate_waves": waves_used,
                "microbatch_size": len(group_ctxs),
                "tts_backend": backend.backend_id,
                "rerolled": attempts_used > 1,
                "f0_penalty": best_penalty,
                "f0_guard_reasons": best_reasons,
                "seconds": round(per_beat_sec, 3),
            }
            beat_events.append(b_evt)
            if emit_fn is not None:
                emit_fn(b_evt)
        del pending_boundary_ctx

    elapsed_gen_s = time.perf_counter() - started_job
    actual_inference_timesteps = (
        int(backend.inference_timesteps)
        if backend.backend_id == "nano_vllm" and getattr(backend, "inference_timesteps", None)
        else int(settings.get("inference_timesteps") or 10)
    )
    return {
        "ok": True,
        "voice_engine": "3.0.0",
        "engine_plugin": "voxcpm_2",
        "engine_backend": backend.backend_id,
        "tts_backend": "voxcpm_2",
        "inference_timesteps": actual_inference_timesteps,
        "beats_count": len(beat_events),
        "outputs": outputs_written,
        "total_audio_seconds": round(total_audio_s, 3),
        "synthesis_seconds": round(elapsed_gen_s, 3),
        "rtf": round(elapsed_gen_s / max(0.01, total_audio_s), 3) if total_audio_s > 0 else 0.0,
        "total_attempts": total_attempts,
        "rerolled_count": rerolled_count,
        "prompt_cache_hit": cache_hit,
        "optimize": optimized,
        "load_seconds": round(load_seconds, 3),
        "beats": beat_events,
    }


def _load_backend_for_job(
    model_root: str,
    runtime_profile: dict[str, Any],
    device: str,
    num_beats: int,
    requested_backend: str = "auto",
    *,
    max_streams: int = 1,
) -> tuple[_tts_backends.TTSBackend, bool, float, str | None]:
    _req_b, eff_b, fallback_reason = _tts_backends.resolve_effective_tts_backend(
        requested_backend or runtime_profile.get("tts_backend"),
        device=device,
    )
    if fallback_reason:
        print(f"[voxcpm_worker] INFO: {fallback_reason}", file=sys.stderr, flush=True)
    if eff_b == "nano_vllm":
        req_steps = runtime_profile.get("inference_timesteps")
        b_nv = _tts_backends.NanoVllmTTSBackend(
            model_root,
            device=device,
            inference_timesteps=(int(req_steps) if req_steps is not None else None),
            max_streams=max(1, int(max_streams)),
        )
        return b_nv, True, b_nv.load_seconds, fallback_reason
    if eff_b == "mlx":
        b_mlx = _tts_backends.MlxAudioTTSBackend(model_root)
        return b_mlx, True, b_mlx.load_seconds, fallback_reason

    if device.startswith("cuda"):
        _configure_cuda_env_before_import()
    import torch
    from voxcpm import VoxCPM

    if device.startswith("cuda"):
        _configure_cuda_runtime_flags(torch)
    use_opt = resolve_should_optimize(device, runtime_profile, num_beats)
    t0 = time.perf_counter()
    model = VoxCPM.from_pretrained(
        model_root,
        load_denoiser=bool(runtime_profile.get("load_denoiser", False)),
        optimize=use_opt,
        device=device,
    )
    _sync_device(torch, device)
    load_s = time.perf_counter() - t0
    return (
        _tts_backends.PyTorchLegacyTTSBackend(model, device=device, optimized=use_opt, load_seconds=load_s),
        use_opt,
        load_s,
        fallback_reason,
    )


def _run_daemon_worker_loop(
    model_root: str,
    device: str,
    optimize_flag: bool,
    requested_backend: str = "auto",
    *,
    max_streams: int = 0,
    inference_timesteps: int = 25,
) -> None:
    proto_out = sys.stdout
    sys.stdout = sys.stderr
    write_lock = threading.Lock()

    def send(obj: dict[str, Any]) -> None:
        encoded = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            proto_out.write(encoded)
            proto_out.flush()

    use_opt_hint = bool(optimize_flag and device.startswith("cuda") and _has_c_compiler())
    if use_opt_hint and _is_wsl2_dxg():
        print("[voxcpm_worker] INFO: WSL2 /dev/dxg active; running Triton mode=default (zero CUDA Graphs, zero fork pool)", file=sys.stderr, flush=True)
    if optimize_flag and device.startswith("cuda") and not use_opt_hint:
        print("[voxcpm_worker] WARN: no C compiler (gcc/cc/clang) found; daemon worker running eager", file=sys.stderr, flush=True)

    req_streams = int(max_streams or int(_v4_cfg_get('voxcpm_streams_per_worker', "0") or 0))
    target_streams_hint = req_streams if req_streams > 0 else (2 if device.startswith("cuda") else 1)
    backend, use_opt, load_s, fallback_reason = _load_backend_for_job(
        model_root,
        {"optimize": use_opt_hint, "inference_timesteps": int(inference_timesteps)},
        device,
        10,
        requested_backend=requested_backend,
        max_streams=target_streams_hint,
    )
    supports_multi = bool(getattr(backend, "supports_concurrent_streams", False))
    eff_streams = max(1, target_streams_hint) if supports_multi else 1
    lru: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
    send({
        "event": "ready",
        "pid": os.getpid(),
        "device": device,
        "tts_backend": backend.backend_id,
        "inference_timesteps": (int(getattr(backend, "inference_timesteps", 0) or 0) or None),
        "backend_fallback_reason": fallback_reason,
        "optimize": use_opt,
        "max_streams": eff_streams,
        "supports_concurrent_streams": supports_multi,
        "load_seconds": round(load_s, 3),
    })

    inflight_lock = threading.Lock()
    inflight_count = 0

    def _current_inflight_streams() -> int:
        with inflight_lock:
            return inflight_count

    def _exec_synth(req_id_val: Any, job_doc: dict[str, Any]) -> None:
        nonlocal inflight_count
        try:
            receipt = synthesize_job_with_model(
                backend,
                job_doc,
                device=device,
                prompt_cache_lru=lru,
                emit_fn=None,
                load_seconds=0.0,
                optimized=use_opt,
                active_streams_fn=_current_inflight_streams,
            )
            send({"event": "done", "req_id": req_id_val, "receipt": receipt})
        except Exception as exc:
            import traceback
            send({
                "event": "done",
                "req_id": req_id_val,
                "receipt": {"ok": False, "error": repr(exc), "traceback": traceback.format_exc()[-1500:]},
            })
        finally:
            with inflight_lock:
                inflight_count = max(0, inflight_count - 1)

    stream_pool = _cf.ThreadPoolExecutor(max_workers=eff_streams, thread_name_prefix="voxcpm-stream")
    try:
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
                stream_pool.shutdown(wait=True)
                send({"event": "bye", "req_id": req_id})
                break
            if cmd == "ping":
                with _PROMPT_LRU_GLOBAL_LOCK:
                    cache_n = len(lru)
                with inflight_lock:
                    cur_in = inflight_count
                send({
                    "event": "pong",
                    "req_id": req_id,
                    "pid": os.getpid(),
                    "tts_backend": backend.backend_id,
                    "max_streams": eff_streams,
                    "inflight_streams": cur_in,
                    "cache_entries": cache_n,
                })
                continue
            if cmd == "clear_cache":
                with _PROMPT_LRU_GLOBAL_LOCK:
                    lru.clear()
                send({"event": "cleared", "req_id": req_id})
                continue
            if cmd == "synthesize":
                job = req.get("job") or {}
                with inflight_lock:
                    inflight_count += 1
                stream_pool.submit(_exec_synth, req_id, job)
            else:
                send({"event": "error", "req_id": req_id, "error": f"unknown_cmd: {cmd}"})
    finally:
        stream_pool.shutdown(wait=True)
        if hasattr(backend, "close"):
            backend.close()


_LOCAL_DARWIN_VOXCPM_THREAD_LOCK = threading.Lock()


@contextlib.contextmanager
def _local_darwin_voxcpm_job_lock(lock_path: Path | None = None, timeout_sec: float = 900.0):
    """In-process MPS serialization guard (cross-process MPS slots are governed solely by :18950 resource_grants)."""
    del lock_path
    if sys.platform != "darwin":
        yield
        return
    acquired = _LOCAL_DARWIN_VOXCPM_THREAD_LOCK.acquire(timeout=max(0.1, float(timeout_sec)))
    if not acquired:
        raise TimeoutError(f"local_voxcpm_mps_inproc_lock_timeout:{timeout_sec}s")
    try:
        yield
    finally:
        _LOCAL_DARWIN_VOXCPM_THREAD_LOCK.release()

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", type=Path)
    parser.add_argument("--daemon-worker", action="store_true")
    parser.add_argument("--model-root", type=str)
    parser.add_argument("--device", type=str, default="cuda")
    parser.add_argument("--backend", choices=_tts_backends.VALID_TTS_BACKENDS, default=_v4_cfg_get('tts_backend', "auto"))
    parser.add_argument("--optimize", type=int, default=1)
    parser.add_argument("--max-streams", type=int, default=int(_v4_cfg_get('voxcpm_streams_per_worker', "0") or 0))
    parser.add_argument("--inference-timesteps", type=int, default=int(_v4_cfg_get('voxcpm_inference_timesteps', "25") or 25))
    args = parser.parse_args()

    if args.daemon_worker:
        if not args.model_root:
            raise SystemExit("--model-root is required with --daemon-worker")
        _run_daemon_worker_loop(
            args.model_root,
            args.device,
            bool(args.optimize),
            requested_backend=args.backend,
            max_streams=args.max_streams,
            inference_timesteps=args.inference_timesteps,
        )
        return

    if not args.job:
        raise SystemExit("--job is required")
    job = json.loads(args.job.read_text(encoding="utf-8"))
    runtime_profile = job.get("runtime_profile", {})
    for key in ("low", "high"):
        ratio = runtime_profile.get(f"mps_{key}_watermark_ratio")
        if ratio is not None:
            os.environ[f"PYTORCH_MPS_{key.upper()}_WATERMARK_RATIO"] = str(float(ratio))

    try:
        import torch  # type: ignore
    except ModuleNotFoundError:
        torch = None  # type: ignore

    if job.get("device"):
        device = str(job["device"])
    elif torch is not None:
        device = "cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")
    else:
        device = "mps" if sys.platform == "darwin" else "cpu"

    req_backend = str(job.get("tts_backend") or args.backend)
    lock_ctx = _local_darwin_voxcpm_job_lock() if req_backend != "openai_compat" else contextlib.nullcontext()
    with lock_ctx:
        backend, used_opt, load_s, _fb = _load_backend_for_job(
            job["model_root"],
            runtime_profile,
            device,
            len(job.get("beats") or []),
            requested_backend=req_backend,
        )
        try:
            synthesize_job_with_model(
                backend,
                job,
                device=device,
                prompt_cache_lru=OrderedDict(),
                emit_fn=lambda evt: print(json.dumps(evt, ensure_ascii=False), flush=True),
                load_seconds=load_s,
                optimized=used_opt,
            )
        finally:
            if hasattr(backend, "close"):
                backend.close()
            if device == "mps" and torch is not None and hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                try:
                    torch.mps.empty_cache()
                except Exception:
                    pass


if __name__ == "__main__":
    main()
