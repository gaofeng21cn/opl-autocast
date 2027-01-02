#!/usr/bin/env python3
"""Load VoxCPM2 once and synthesize narration jobs with 6D acoustic & pace continuity locking."""
from __future__ import annotations
import argparse, concurrent.futures as _cf, contextlib, json, math, os, re, shutil, sys, threading, time, traceback
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable
from workbench_core.native_exec import run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get

try: import numpy as np
except ImportError: np = None  # type: ignore[assignment]

if str(_sd := Path(__file__).resolve().parent) not in sys.path: sys.path.insert(0, str(_sd))
import voice_noise_guard as _vng, voxcpm_plugin_backends as _tts_backends  # noqa: E401,E402
from tts_worker import _timbre_distance, measure_waveform_acoustics, trim_waveform_breath_edges  # noqa: E402

CJK_OR_FULLWIDTH_END_RE = re.compile(r"[\u3400-\u9fff。！？；：，、》”’）」』]$")
_LEADING_STYLE_PAREN_RE, _BRACE_ANNOTATION_RE = re.compile(r"^\([^)]{1,240}\)"), re.compile(r"\{[^}]*\}")
_CJK_UNIT_RE, _WORD_UNIT_RE = re.compile(r"[\u3400-\u9fff]"), re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u052F\u0900-\u097F0-9]+")
_RESCUE_PINYIN_TAG_RE, _RESCUE_SPLIT_PUNCT_RE = re.compile(r"<[^<>|]+\|[^<>|]+>"), re.compile(r"[，。；！？、,;!?]")
_CMU_VOWELS, _CMU_CONS = frozenset("AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW".split()), frozenset("B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH".split())
PROMPT_CACHE_LRU_MAX = 12
_PROMPT_LRU_GLOBAL_LOCK, _PROMPT_LRU_INFLIGHT, _LOCAL_DARWIN_VOXCPM_THREAD_LOCK = threading.RLock(), {}, threading.Lock()

normalize_continuation_prompt_text = lambda pt: "" if not (v := (pt or "").strip()) else (v if CJK_OR_FULLWIDTH_END_RE.search(v) else v + " ")
def build_target_text(mt: str, direction: str, pt: str, *, disable_direction_prefix: bool = False) -> str:
    return f"({direction}){mt}" if (direction and not disable_direction_prefix and not (pt or "").strip()) else mt
_is_wsl2_dxg = lambda: Path("/dev/dxg").exists() or "microsoft" in getattr(os, "uname", lambda: type("U", (), {"release": ""})())().release.lower()
_has_c_compiler = lambda: bool((cc := os.environ.get("CC", "").strip()) and (shutil.which(cc) or Path(cc).is_file())) or any(shutil.which(n) for n in ("gcc", "cc", "clang"))
_file_sig = lambda ps: (os.path.abspath(str(p)), int((st := p.stat()).st_mtime_ns), int(st.st_size)) if (ps and (p := Path(ps)).is_file()) else None


def _count_brace_phoneme_units(text: str) -> float:
    bu = 0.0
    for m in _BRACE_ANNOTATION_RE.finditer(text):
        toks = m.group(0)[1:-1].strip().split()
        if toks:
            is_cmu = all((u := t.upper()) in _CMU_CONS or (len(u) >= 3 and u[-1] in "012" and u[:-1] in _CMU_VOWELS) for t in toks)
            vc = sum(1 for t in toks if len(t) >= 3 and t[-1] in "012" and t[:-1].upper() in _CMU_VOWELS)
            bu += float(vc if (is_cmu and vc > 0) else len(toks))
    return bu


def estimate_spoken_units(text: str | None) -> float:
    cl = _LEADING_STYLE_PAREN_RE.sub("", str(text or "").strip())
    bu = _count_brace_phoneme_units(cl)
    cl = _BRACE_ANNOTATION_RE.sub(" ", cl)
    return float(len(_CJK_UNIT_RE.findall(cl))) + sum(max(1.0, min(3.2, len(w) / 3.2)) for w in _WORD_UNIT_RE.findall(_CJK_UNIT_RE.sub(" ", cl))) + bu


def _configure_cuda_env_before_import() -> None:
    cd = Path(os.environ.get("TORCHINDUCTOR_CACHE_DIR") or (Path.home() / ".cache/opl_voxcpm_inductor"))
    with contextlib.suppress(OSError): cd.mkdir(parents=True, exist_ok=True)
    for k, v in (("TORCHINDUCTOR_FX_GRAPH_CACHE", "1"), ("TORCHINDUCTOR_AUTOGRAD_CACHE", "1"), ("TORCHINDUCTOR_CACHE_DIR", str(cd)), ("TRITON_DEFAULT_FP_FUSION", "1"), ("TORCHINDUCTOR_COMPILE_THREADS", "1"), ("OMP_NUM_THREADS", "4"), ("MKL_NUM_THREADS", "4")):
        os.environ.setdefault(k, v)
    if _is_wsl2_dxg(): os.environ.setdefault("TORCHINDUCTOR_CUDAGRAPHS", "0")


def _configure_cuda_runtime_flags(torch_mod: Any) -> None:
    if not torch_mod.cuda.is_available(): return
    with contextlib.suppress(Exception):
        torch_mod.set_float32_matmul_precision("high"); torch_mod.backends.cuda.matmul.allow_tf32 = torch_mod.backends.cudnn.allow_tf32 = torch_mod.backends.cudnn.benchmark = True
    with contextlib.suppress(Exception):
        import torch._inductor.config as _ic  # type: ignore
        _ic.compile_threads = 1
        if _is_wsl2_dxg(): _ic.triton.cudagraphs = _ic.triton.cudagraph_trees = False
    if _is_wsl2_dxg() and not getattr(torch_mod.compile, "_opl_wsl_safe_wrapped", False):
        orig = torch_mod.compile
        w = lambda model=None, *a, **kw: orig(model, *a, **({**kw, "mode": "default"} if kw.get("mode") in ("reduce-overhead", "max-autotune") else kw))
        w._opl_wsl_safe_wrapped = True; torch_mod.compile = w  # type: ignore[attr-defined]


def resolve_should_optimize(device: str, runtime_profile: dict[str, Any], num_beats: int) -> bool:
    if not str(device).startswith("cuda"): return False
    if not _has_c_compiler(): print("[voxcpm_worker] WARN: no C compiler found; falling back to eager mode", file=sys.stderr, flush=True); return False
    env = _v4_cfg_get("voxcpm_optimize", "").strip().lower()
    if env in ("1", "true", "yes", "on", "0", "false", "no", "off"): return env in ("1", "true", "yes", "on")
    return bool(runtime_profile["optimize"]) if runtime_profile.get("optimize") is not None else num_beats >= 3


def _split_clause_for_intra_rescue(text: str, *, min_half_cjk: int = 6) -> tuple[str, str] | None:
    if not (raw := str(text or "").strip()): return None
    prot, mid, best = [m.span() for m in _RESCUE_PINYIN_TAG_RE.finditer(raw)], len(raw) / 2.0, None
    for m in _RESCUE_SPLIT_PUNCT_RE.finditer(raw):
        ep = m.end()
        if any(s < ep < e for s, e in prot): continue
        l, r = raw[:ep].strip(), raw[ep:].strip()
        if l and r and len(_CJK_UNIT_RE.findall(_RESCUE_PINYIN_TAG_RE.sub("", l))) >= min_half_cjk and len(_CJK_UNIT_RE.findall(_RESCUE_PINYIN_TAG_RE.sub("", r))) >= min_half_cjk and (best is None or abs(ep - mid) < best[0]):
            best = (abs(ep - mid), l, r)
    return (best[1], best[2]) if best else None


def resolve_f0_guard_limits(ref_f0_med: float | None, rt: dict) -> dict[str, float | int]:
    anc = float(ref_f0_med) if (ref_f0_med and ref_f0_med > 0) else 185.0
    return {
        "max_median_hz": float(rt.get("f0_max_median_hz", min(285.0, max(136.0, round(anc * 1.23, 1))))), "min_median_hz": float(rt.get("f0_min_median_hz", max(82.0, round(anc * 0.80, 1)))),
        "max_p98_hz": float(rt.get("f0_max_p98_hz", min(365.0, max(178.0, round(anc * 1.56, 1))))), "max_jump_semitones": float(rt.get("f0_max_beat_jump_semitones", 2.2)),
        "max_adj_jump_semitones": float(rt.get("f0_max_adj_jump_semitones", 1.8)), "max_intra_span_semitones": float(rt.get("f0_max_intra_span_semitones", 2.7)),
        "max_intra_timbre_dist": float(rt.get("max_intra_timbre_dist", 0.27)), "max_tilt_jump_db": float(rt.get("max_tilt_jump_db", 3.6)),
        "max_timbre_dist": float(rt.get("max_timbre_dist", 0.29)), "max_cps_drift_ratio": float(rt.get("max_cps_drift_ratio", 0.11)),
        "target_voiced_cps": float(rt.get("target_voiced_cps") or 0.0), "pace_guard": int(bool(rt.get("pace_guard", True))), "max_retries": max(0, int(rt.get("f0_max_retries", 5))),
    }


def score_f0_guard(stats: dict[str, Any], anchor_med: float | None, limits: dict[str, float | int], *, prev_stats: dict[str, Any] | None = None, anchor_stats: dict[str, Any] | None = None, target_cps: float | None = None) -> tuple[float, list[str]]:
    if stats.get("f0_med") is None or stats.get("f0_p98") is None: return 0.0, []
    med, p98, mx, mn, mp = float(stats["f0_med"]), float(stats["f0_p98"]), float(limits["max_median_hz"]), float(limits["min_median_hz"]), float(limits["max_p98_hz"])
    ma, pen, reasons = float(limits.get("max_adj_jump_semitones", limits["max_jump_semitones"])), 0.0, []
    add = lambda p, msg: (reasons.append(msg), p)[1]
    if med > mx: pen += add((med - mx) * 2.2, f"f0_med={med:.1f}>{mx:.1f}Hz")
    if med < mn: pen += add((mn - med) * 2.2, f"f0_med={med:.1f}<{mn:.1f}Hz")
    if p98 > mp: pen += add((p98 - mp) * 1.6, f"f0_p98={p98:.1f}>{mp:.1f}Hz")
    for k, lk, wt, lbl, fmt in (("intra_f0_span_st", "max_intra_span_semitones", 22.0, "intra_span", "st"), ("intra_timbre_max_dist", "max_intra_timbre_dist", 75.0, "intra_timbre", "")):
        if (v := float(stats.get(k) or 0.0)) > (cap := float(limits.get(lk, 2.7 if fmt else 0.27))):
            pen += add((v - cap) * wt, f"{lbl}={v:.2f}{fmt}>{cap:.2f}{fmt}" if fmt else f"{lbl}={v:.3f}>{cap:.3f}")
    if stats.get("intra_f0_max") is not None and (imax := float(stats["intra_f0_max"])) > mx * 1.05: pen += add((imax - mx * 1.05) * 1.8, f"intra_f0_max={imax:.1f}>{mx * 1.05:.1f}Hz")
    if stats.get("intra_f0_min") is not None and (imin := float(stats["intra_f0_min"])) < mn * 0.94: pen += add((mn * 0.94 - imin) * 1.8, f"intra_f0_min={imin:.1f}<{mn * 0.94:.1f}Hz")
    if anchor_med and anchor_med > 0 and med > 0 and (jst := abs(12.0 * math.log2(med / float(anchor_med)))) > (mj := float(limits["max_jump_semitones"])): pen += add((jst - mj) * 19.0, f"beat_jump={jst:.2f}st>{mj:.2f}st")
    if prev_stats and prev_stats.get("f0_med") and med > 0:
        if float(prev_stats["f0_med"]) > 0 and (ast := abs(12.0 * math.log2(med / float(prev_stats["f0_med"])))) > ma: pen += add((ast - ma) * 21.0, f"adj_jump={ast:.2f}st>{ma:.2f}st")
        pt, ch = prev_stats.get("tail_f0_med") or prev_stats.get("f0_med"), stats.get("head_f0_med") or med
        if pt and float(pt) > 0 and float(ch) > 0 and (sst := abs(12.0 * math.log2(float(ch) / float(pt)))) > ma + 0.45: pen += add((sst - ma - 0.45) * 16.0, f"seam_jump={sst:.2f}st>{ma + 0.45:.2f}st")
    ct, cv, mt, mtd = stats.get("spectral_tilt_db"), stats.get("timbre_vec"), float(limits.get("max_tilt_jump_db", 3.6)), float(limits.get("max_timbre_dist", 0.29))
    for lbl, rs in (("adj", prev_stats), ("anc", anchor_stats)):
        if rs:
            if ct is not None and rs.get("spectral_tilt_db") is not None and (dt := abs(float(ct) - float(rs["spectral_tilt_db"]))) > mt: pen += add((dt - mt) * 7.5, f"{lbl}_tilt={dt:.2f}dB>{mt:.2f}dB")
            if (td := _timbre_distance(cv, rs.get("timbre_vec"))) is not None and td > mtd: pen += add((td - mtd) * 85.0, f"{lbl}_timbre={td:.3f}>{mtd:.3f}")
    ec = float(target_cps) if (target_cps and target_cps > 0.5) else float(limits.get("target_voiced_cps") or 0.0)
    if bool(limits.get("pace_guard", 1)) and (cc := stats.get("voiced_cps")) and cc > 0.5 and ec > 0.5 and (cd := abs(float(cc) - ec) / ec) > (mcd := float(limits.get("max_cps_drift_ratio", 0.11))):
        pen += add((cd - mcd) * 95.0, f"pace_drift={cd * 100:.1f}%>{mcd * 100:.1f}%({cc:.2f}vs{ec:.2f}cps)")
    return round(pen, 3), reasons


def _run_hard_gate_rescue_wave(*, backend: Any, target_text: str, studio_prompt_cache: Any, base_seed: int, base_cfg: float, cand_batch_width: int, call_base_settings: dict[str, Any], eval_fn: Any, best_tuple: tuple, beat_f0_limits: dict[str, Any], sample_rate: int, spoken_units: float | None):
    del spoken_units
    bp, ba, bac, breas, att, bfeat, waves = best_tuple
    lo, hi, cap = float(beat_f0_limits["min_median_hz"]) - 5.0, float(beat_f0_limits["max_median_hz"]) + 7.0, max(4.20, float(beat_f0_limits.get("max_intra_span_semitones", 2.7)) + 0.35)
    oob = lambda ac: ac.get("f0_med") is not None and not (lo <= float(ac["f0_med"]) <= hi)
    ci, co = float(bac.get("intra_f0_span_st") or 0.0), oob(bac)
    if ci <= cap and not co: return (*best_tuple, False)
    rescued = False
    r1 = _tts_backends.select_best_candidate_from_waves(backend=backend, target_text=target_text, prompt_cache=studio_prompt_cache, base_seed=int(base_seed) + 10007, base_cfg=round(float(base_cfg) + 0.12, 3), max_attempts=4, batch_width=min(4, max(2, int(cand_batch_width))), base_settings=call_base_settings, eval_fn=eval_fn, precomputed_wave0=None)
    att += r1[4]; waves += r1[6]; r1i, r1o = float(r1[2].get("intra_f0_span_st") or 0.0), oob(r1[2])
    if (not r1o and co) or (r1o == co and (r1i < ci - 1e-3 or (abs(r1i - ci) <= 1e-3 and r1[0] < bp))):
        bp, ba, bac, breas, bfeat, ci, co, rescued = r1[0], r1[1], r1[2], r1[3], r1[5], r1i, r1o, True
    if ci > cap and (parts := _split_clause_for_intra_rescue(target_text)) is not None and np is not None:
        halves = []
        for idx, pt in enumerate(parts):
            pu = estimate_spoken_units(pt)
            hr = _tts_backends.select_best_candidate_from_waves(backend=backend, target_text=pt, prompt_cache=studio_prompt_cache, base_seed=int(base_seed) + 20011 + idx * 1009, base_cfg=round(float(base_cfg) + 0.12, 3), max_attempts=3, batch_width=min(3, max(1, int(cand_batch_width))), base_settings=call_base_settings, eval_fn=lambda arr, _pu=pu: (lambda ac: (*score_f0_guard(ac, beat_f0_limits.get("anchor_med"), beat_f0_limits)[:1], ac, score_f0_guard(ac, beat_f0_limits.get("anchor_med"), beat_f0_limits)[1]))(measure_waveform_acoustics(arr, sample_rate, spoken_units=_pu)), precomputed_wave0=None)
            att += hr[4]; waves += hr[6]; arr = np.asarray(hr[1], dtype=np.float32).reshape(-1).copy()
            if (fn := min(int(round(0.015 * sample_rate)), arr.size // 4)) > 1:
                ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(fn, dtype=np.float32) / float(fn)))
                if idx == 1: arr[:fn] *= ramp
                else: arr[-fn:] *= ramp[::-1]
            halves.append(arr)
        sp = np.concatenate([halves[0], np.zeros(int(round(0.12 * sample_rate)), dtype=np.float32), halves[1]]); spp, spac, spr = eval_fn(sp)
        if float(spac.get("intra_f0_span_st") or 0.0) < ci and (not oob(spac) or co): bp, ba, bac, breas, bfeat, rescued = spp, sp, spac, spr, None, True
    return bp, ba, bac, breas, att, bfeat, waves, rescued


def _resolve_plugin_anchor_path(raw_path: str | None, runtime_root: Path | None) -> str:
    if not raw_path or (p := Path(raw_path)).is_file(): return str(raw_path or "")
    cands = ([runtime_root / "anchors" / p.name, runtime_root / p.name] if runtime_root else []) + ([Path(v).expanduser() / p.name, Path(v).expanduser() / "anchors" / p.name] if (v := _v4_cfg_get("voxcpm_root", "").strip()) else [])
    return str(next((c for c in cands if c.is_file()), p))


def _lru_get_prompt_bundle(model: Any, lru: OrderedDict, *, reference: str, prompt_wav: str | None, prompt_text: str, sf_mod: Any, prompt_only_continuation: bool = False) -> tuple[dict[str, Any], bool]:
    key = (_file_sig(reference), _file_sig(prompt_wav) if (prompt_text and prompt_wav) else None, prompt_text if (prompt_text and prompt_wav) else "", bool(prompt_only_continuation))
    fkey = (id(lru), key)
    while True:
        with _PROMPT_LRU_GLOBAL_LOCK:
            if (c := lru.get(key)) is not None: lru.move_to_end(key); return c, True
            if (ev := _PROMPT_LRU_INFLIGHT.get(fkey)) is None: own_ev = threading.Event(); _PROMPT_LRU_INFLIGHT[fkey] = own_ev; break
        ev.wait(timeout=120.0)
        with _PROMPT_LRU_GLOBAL_LOCK:
            if (c := lru.get(key)) is not None: lru.move_to_end(key); return c, True
            if _PROMPT_LRU_INFLIGHT.get(fkey) is ev: own_ev = threading.Event(); _PROMPT_LRU_INFLIGHT[fkey] = own_ev; break
    try:
        auto_san = _v4_cfg_get("voxcpm_disable_anchor_sanitize", "0").strip() != "1"
        def _load(ps: str, su: float | None = None) -> tuple[str, dict[str, Any]]:
            aud, sr = sf_mod.read(ps, dtype="float32"); eff = ps
            if auto_san and (s := _vng.sanitize_anchor_wav_file(ps, preloaded=(aud, int(sr))))[0] and s[1]:
                eff, (aud, sr) = s[0], _vng._read_wav_f32(s[0])
            return eff, measure_waveform_acoustics(aud, int(sr), spoken_units=su)
        er, rs = _load(reference); rf0, epw, pstat = rs.get("f0_med"), (er if (prompt_wav and os.path.abspath(prompt_wav) == os.path.abspath(reference)) else prompt_wav), None
        if prompt_wav and Path(prompt_wav).is_file() and os.path.abspath(prompt_wav) != os.path.abspath(reference):
            epw, pstat = _load(prompt_wav, estimate_spoken_units(prompt_text) if prompt_text else None)
            if pstat.get("f0_med") and not prompt_only_continuation: rf0 = pstat["f0_med"]
        bpc = model.build_prompt_cache if hasattr(model, "build_prompt_cache") else model.tts_model.build_prompt_cache
        if prompt_text and epw: ro_pc, pc = bpc(reference_wav_path=er), (bpc(prompt_text=prompt_text, prompt_wav_path=epw) if prompt_only_continuation else bpc(prompt_text=prompt_text, prompt_wav_path=epw, reference_wav_path=er))
        else: pc = ro_pc = bpc(reference_wav_path=er)
        bun = {"prompt_cache": pc, "ref_only_prompt_cache": ro_pc, "ref_f0_med": rf0, "ref_stats": rs, "prompt_anchor_stats": pstat or rs}
        with _PROMPT_LRU_GLOBAL_LOCK:
            lru[key] = bun
            while len(lru) > PROMPT_CACHE_LRU_MAX: lru.popitem(last=False)
        return bun, False
    finally:
        with _PROMPT_LRU_GLOBAL_LOCK:
            if _PROMPT_LRU_INFLIGHT.get(fkey) is own_ev: _PROMPT_LRU_INFLIGHT.pop(fkey, None)
        own_ev.set()


def _sync_device(torch_mod: Any, device: str) -> None:
    if torch_mod is None: return
    if device.startswith("cuda") and torch_mod.cuda.is_available(): torch_mod.cuda.synchronize()
    elif device.startswith("mps") and hasattr(torch_mod, "mps") and torch_mod.backends.mps.is_available(): torch_mod.mps.synchronize()


def synthesize_job_with_model(model: Any, job: dict[str, Any], *, device: str, prompt_cache_lru: OrderedDict | None = None, emit_fn: Callable[[dict[str, Any]], None] | None = None, load_seconds: float = 0.0, optimized: bool = False, active_streams_fn: Callable[[], int] | None = None) -> dict[str, Any]:
    import soundfile as sf
    try: import torch  # type: ignore
    except ModuleNotFoundError: torch = None  # type: ignore
    t_job, rt = time.perf_counter(), job.get("runtime_profile", {})
    if rt.get("normalize", False): raise ValueError("Cached VoxCPM generation requires normalize=false")
    backend = model if hasattr(model, "generate_candidates_batch") else _tts_backends.PyTorchLegacyTTSBackend(model, device=device, optimized=optimized, load_seconds=load_seconds)
    need_sync, lru = backend.backend_id == "pytorch_legacy", (prompt_cache_lru if prompt_cache_lru is not None else OrderedDict())
    rr = Path(r) if (r := str(job.get("runtime_root") or "").strip()) else None
    ref, raw_pt = _resolve_plugin_anchor_path(job.get("reference"), rr), (job.get("prompt_text") or "").strip()
    pt = normalize_continuation_prompt_text(raw_pt); pw = _resolve_plugin_anchor_path(job.get("prompt_wav_path") or (ref if raw_pt else None), rr) if (job.get("prompt_wav_path") or raw_pt) else None
    job = {**job, "reference": ref, "prompt_wav_path": pw, "beats": [{**b, **({"reference": _resolve_plugin_anchor_path(str(b["reference"]), rr)} if b.get("reference") else {}), **({"prompt_wav_path": _resolve_plugin_anchor_path(str(b["prompt_wav_path"]), rr)} if b.get("prompt_wav_path") else {})} if isinstance(b, dict) else b for b in (job.get("beats") or [])]}
    po_cont, direction, jlang = bool(rt.get("prompt_only_continuation", False)), (job.get("direction") or "").strip() or "Professional science education narration, clear and composed.", str(job.get("language") or "zh").strip().lower().split("-")[0]
    auto_lc, roll_c, seed = bool(rt.get("auto_lang_continuation", True)), bool(rt.get("rolling_beat_continuation", False)), int(job.get("seed", 1601))
    settings = {"cfg_value": float(rt.get("cfg_value", 2.0)), "inference_timesteps": int(rt.get("inference_timesteps", 10)), "max_len": int(rt.get("max_len", 4096)), "retry_badcase": bool(rt.get("retry_badcase", False)), **{k: int(rt[k]) if k == "retry_badcase_max_times" else float(rt[k]) for k in ("retry_badcase_max_times", "retry_badcase_ratio_threshold") if k in rt}}
    t_pc = time.perf_counter(); pc_b, hit = _lru_get_prompt_bundle(model, lru, reference=ref, prompt_wav=pw, prompt_text=pt, sf_mod=sf, prompt_only_continuation=po_cont)
    if need_sync: _sync_device(torch, device)
    f0_on, f0_lims = bool(rt.get("f0_guard", True)), resolve_f0_guard_limits(pc_b["ref_f0_med"], rt)
    if emit_fn: emit_fn({"status": "model_and_reference_ready", "reference_encodings": 0 if hit else 1, "prompt_cache_hit": hit, "clone_mode": pc_b["prompt_cache"].get("mode", "reference"), "auto_lang_continuation": auto_lc, "ref_f0_med": pc_b["ref_f0_med"], "f0_guard": f0_on, "f0_limits": f0_lims if f0_on else None, "optimize": optimized, "tts_backend": backend.backend_id, "load_seconds": round(load_seconds, 3), "seconds": round(time.perf_counter() - t_pc + load_seconds, 3), "device": device, "mps_watermarks": {k: os.environ.get(f"PYTORCH_MPS_{k.upper()}_WATERMARK_RATIO") for k in ("low", "high")}})
    sr, def_psr, def_trk = int(backend.sample_rate), float(job.get("pitch_shift_ratio", 1.0)), (str(job.get("speaker") or os.path.abspath(ref)), jlang)
    spk_meds, spk_cps, spk_prev, spk_anc, spk_dyn, spk_roll = {}, {}, {}, {}, {}, {}
    if (pas := pc_b["prompt_anchor_stats"]) is not None:
        spk_anc[def_trk] = pas
        if pas.get("voiced_cps"): spk_cps[def_trk] = [float(pas["voiced_cps"])]
    cb = backend.backend_id in ("nano_vllm", "vllm_omni")
    w0_env, adapt_w0 = _v4_cfg_get("nanovllm_wave0_width", "").strip(), _v4_cfg_get("nanovllm_adaptive_wave0", "0").strip().lower() in ("1", "true", "yes", "on")
    w0_cfg, mb_cap = (max(1, int(w0_env or "2")) if cb else 1), (max(1, int(_v4_cfg_get("nanovllm_beat_microbatch", "4") or 4)) if (cb and hasattr(backend, "generate_multi_beat_candidates_batch")) else 1)

    def _prep(b: dict[str, Any]) -> dict[str, Any]:
        mt, bl = b.get("model_text", b.get("text", "")), str(b.get("lang") or jlang).strip().lower().split("-")[0]
        brt = {**rt, **(b.get("runtime_profile") or {}), **(b.get("f0_limits_override") or {})}
        bpo, bref = bool(brt.get("prompt_only_continuation", po_cont)), str(b.get("reference") or ref); cust = os.path.abspath(bref) != os.path.abspath(ref)
        rpt = str(b["prompt_text"]).strip() if b.get("prompt_text") is not None else ("" if cust else raw_pt)
        bpt, bpw = normalize_continuation_prompt_text(rpt), str(b.get("prompt_wav_path") or (bref if rpt else ("" if cust else (pw or "")))) or None
        cbun = _lru_get_prompt_bundle(model, lru, reference=bref, prompt_wav=bpw, prompt_text=bpt, sf_mod=sf, prompt_only_continuation=bpo)[0] if (cust or b.get("prompt_wav_path") or (b.get("prompt_text") and bpt) or bpo != po_cont) else pc_b
        ro_pc, rf0, trk = cbun["ref_only_prompt_cache"], cbun["ref_f0_med"], (str(b.get("speaker") or os.path.abspath(bref)), bl)
        if cbun["prompt_anchor_stats"] is not None and trk not in spk_anc: spk_anc[trk] = cbun["prompt_anchor_stats"]
        bf0, blim = bool(brt.get("f0_guard", f0_on)), resolve_f0_guard_limits(rf0, brt); bmax, ud, ur = 1 + (int(blim["max_retries"]) if bf0 else 0), False, False
        if roll_c and not bpo and not b.get("prompt_wav_path") and trk in spk_roll: act_pc, ept, ur = spk_roll[trk], str(spk_roll[trk].get("prompt_text") or ""), True
        elif not bpt:
            if auto_lc and trk in spk_dyn: act_pc, ept, ud = spk_dyn[trk], spk_dyn[trk].get("prompt_text", "anchor "), True
            else:
                if ro_pc is None: ro_pc = cbun["ref_only_prompt_cache"] = _lru_get_prompt_bundle(model, lru, reference=bref, prompt_wav=None, prompt_text="", sf_mod=sf)[0]["prompt_cache"]
                act_pc, ept = ro_pc, ""
        else: act_pc, ept = cbun["prompt_cache"], bpt
        cs = {**settings, **({"eager_parallel_wave0": True} if brt.get("eager_parallel_wave0") else {})}
        if cb: cs["wave0_width"] = max(1, min(bmax, int(brt["wave0_width"]) if brt.get("wave0_width") is not None else (w0_cfg if w0_env else (1 if (adapt_w0 and callable(active_streams_fn) and int(active_streams_fn()) >= 2) else 2))))
        return {"beat": b, "mt": mt, "bl": bl, "brt": brt, "bpt": bpt, "spc": cbun["prompt_cache"], "ropc": ro_pc, "rf0": rf0, "trk": trk, "f0": bf0, "lim": blim, "max_att": bmax, "psr": float(b.get("pitch_shift_ratio", def_psr)), "ud": ud, "ur": ur, "bpo": bpo, "apc": act_pc, "pr": build_target_text(mt, (b.get("direction") or "").strip() or direction, ept, disable_direction_prefix=bool(brt.get("disable_direction_prefix", False))), "u": estimate_spoken_units(mt), "bcfg": float(brt.get("cfg_value", settings["cfg_value"])), "bw": int(brt.get("f0_candidate_batch_width") or (4 if cb else 3)), "cs": cs, "locked": (not roll_c) and (bool(bpt) or not auto_lc or trk in spk_dyn), "cust": cust}

    blist, evts, outs, tot_s, tot_a, rerolled, bi = list(job["beats"]), [], [], 0.0, 0, 0, 0
    while bi < len(blist):
        grp = [_prep(blist[bi])]; bi += 1
        while mb_cap > 1 and grp[0]["locked"] and grp[0]["f0"] and len(grp) < mb_cap and bi < len(blist):
            nx = _prep(blist[bi])
            if nx["locked"] and nx["trk"] == grp[0]["trk"] and nx["apc"] is grp[0]["apc"] and not nx["cust"]: grp.append(nx); bi += 1
            else: break
        pre_w, t_bg = [None] * len(grp), time.perf_counter()
        if len(grp) > 1:
            reqs = [{"target_text": c["pr"], "prompt_cache": c["apc"], "candidate_seeds": [int(c["beat"].get("seed", seed)) + i * 997 for i in range(max(1, min(c["max_att"], int(c["cs"].get("wave0_width") or w0_cfg))))], "candidate_cfgs": [c["bcfg"] if i == 0 else round(max(1.55, c["bcfg"] - 0.1 * i), 3) for i in range(max(1, min(c["max_att"], int(c["cs"].get("wave0_width") or w0_cfg))))], "base_settings": {k: v for k, v in c["cs"].items() if k not in ("eager_parallel_wave0", "wave0_width")}} for c in grp]
            for gi, rl in enumerate(backend.generate_multi_beat_candidates_batch(reqs)): pre_w[gi] = rl
        bg_el = time.perf_counter() - t_bg
        for gi, c in enumerate(grp):
            tb, trk, rf0, mh, ch = time.perf_counter(), c["trk"], c["rf0"], spk_meds.get(c["trk"]) or [], spk_cps.get(c["trk"]) or []
            am = (round(0.65 * float(rf0) + 0.35 * min(float(rf0) * 2.0 ** (1.2 / 12.0), max(float(rf0) * 2.0 ** (-1.2 / 12.0), float(np.median(mh)))), 2) if mh else float(rf0)) if (rf0 and float(rf0) > 0) else (float(np.median(mh)) if mh else None)
            ec, ps, ast = (float(c["lim"].get("target_voiced_cps") or 0.0) or (float(np.median(ch)) if ch else 0.0) or None), spk_prev.get(trk), spk_anc.get(trk)
            evf = lambda arr, _c=c, _am=am, _ec=ec, _ps=ps, _as=ast: (lambda ac: (0.0, ac, []) if not _c["f0"] else (lambda p, r: (p, ac, r))(*score_f0_guard(ac, _am, _c["lim"], prev_stats=_ps, anchor_stats=_as, target_cps=_ec)))(measure_waveform_acoustics(arr, sr, spoken_units=_c["u"]))
            best = _tts_backends.select_best_candidate_from_waves(backend=backend, target_text=c["pr"], prompt_cache=c["apc"], base_seed=int(c["beat"].get("seed", seed)), base_cfg=c["bcfg"], max_attempts=c["max_att"], batch_width=c["bw"], base_settings=c["cs"], eval_fn=evf, precomputed_wave0=pre_w[gi])
            if c["f0"] and c["spc"] is not None:
                *best, rescued = _run_hard_gate_rescue_wave(backend=backend, target_text=c["pr"], studio_prompt_cache=c["spc"], base_seed=int(c["beat"].get("seed", seed)), base_cfg=c["bcfg"], cand_batch_width=c["bw"], call_base_settings=c["cs"], eval_fn=evf, best_tuple=best, beat_f0_limits={**c["lim"], "anchor_med": am}, sample_rate=sr, spoken_units=c["u"])
                if rescued: spk_roll.pop(trk, None)
            bp, ba, bac, breas, att_u, bfeat, waves_u = best; rdur = float(ba.size) / float(max(1, sr))
            if roll_c and not c["bpo"]:
                fm = bac.get("f0_med")
                r_ok = not (rf0 and float(rf0) > 0 and fm and float(fm) > 0) or abs(12.0 * math.log2(float(fm) / float(rf0))) <= 1.75
                t_ok = not (ast and ast.get("timbre_vec") and bac.get("timbre_vec")) or ((td := _timbre_distance(bac.get("timbre_vec"), ast.get("timbre_vec"))) is None or td <= 0.26)
                if bfeat is not None and c["ropc"] is not None and 1.6 <= rdur <= 11.5 and bp <= 6.5 and float(bac.get("intra_f0_span_st") or 0.0) <= 2.6 and r_ok and t_ok:
                    if (rm := backend.merge_prompt_cache(c["ropc"], normalize_continuation_prompt_text(c["mt"]), bfeat)) is not None: spk_roll[trk] = rm
                elif bp > 9.0 or not r_ok or not t_ok: spk_roll.pop(trk, None)
            elif auto_lc and not roll_c and not c["bpt"] and not c["ud"] and trk not in spk_dyn and bfeat is not None and c["ropc"] is not None and 1.6 <= rdur <= 11.5 and bp <= 8.0:
                if (mc := backend.merge_prompt_cache(c["ropc"], normalize_continuation_prompt_text(c["mt"]), bfeat)) is not None: spk_dyn[trk] = mc
            if bool(c["brt"].get("trim_preroll_breath", False)):
                pre_sz = int(ba.size); ba = trim_waveform_breath_edges(ba, sr)
                if abs(int(ba.size) - pre_sz) > int(0.15 * sr): bac = measure_waveform_acoustics(ba, sr, spoken_units=c["u"])
            if bac.get("f0_med") is not None and bp <= 18.0:
                spk_meds.setdefault(trk, []).append(float(bac["f0_med"]))
                if bac.get("voiced_cps") is not None: spk_cps.setdefault(trk, []).append(float(bac["voiced_cps"]))
                spk_prev[trk] = bac; spk_anc.setdefault(trk, bac)
            op = Path(c["beat"]["output"]); op.parent.mkdir(parents=True, exist_ok=True); tid = threading.get_ident(); to = op.with_name(f".{op.stem}.tmp.{os.getpid()}.{tid}{op.suffix}")
            ro: Path | None = None
            try:
                if abs(c["psr"] - 1.0) > 1e-4:
                    ro = op.with_name(f".{op.stem}.raw.{os.getpid()}.{tid}{op.suffix}"); sf.write(ro, ba, sr, format="WAV")
                    _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(ro), "-af", f"asetrate={sr}*{c['psr']:.8f},aresample={sr},atempo={1.0 / c['psr']:.8f}", "-c:a", "pcm_s16le", str(to)], check=True)
                else: sf.write(to, ba, sr, format="WAV")
                os.replace(to, op)
            finally:
                if ro is not None: ro.unlink(missing_ok=True)
                to.unlink(missing_ok=True); fd = float(ba.size) / float(max(1, sr)); tot_s += fd; tot_a += att_u; rerolled += int(att_u > 1); outs.append(str(op))
            del ba, bfeat
            if need_sync: _sync_device(torch, device)
            evt = {"beat": c["beat"]["id"], "speaker": c["beat"].get("speaker"), "lang": c["bl"], "clone_mode": c["apc"].get("mode", "reference"), "rolling_continuation_used": c["ur"], "status": "synthesized", "sample_rate": sr, "duration_seconds": round(fd, 3), **{k: bac.get(k) for k in ("voiced_cps", "f0_med", "f0_p98", "voiced_frames", "voiced_duration_s", "intra_f0_span_st", "spectral_tilt_db", "active_rms_db", "timbre_vec")}, "attempts": att_u, "wave0_width": c["cs"].get("wave0_width"), "candidate_waves": waves_u, "microbatch_size": len(grp), "tts_backend": backend.backend_id, "rerolled": att_u > 1, "f0_penalty": bp, "f0_guard_reasons": breas, "seconds": round((bg_el / len(grp) if len(grp) > 1 else 0.0) + (time.perf_counter() - tb), 3)}
            evts.append(evt); emit_fn and emit_fn(evt)
    el = time.perf_counter() - t_job
    return {"ok": True, "voice_engine": "3.0.0", "engine_plugin": "voxcpm_2", "engine_backend": backend.backend_id, "tts_backend": "voxcpm_2", "inference_timesteps": int(getattr(backend, "inference_timesteps", 0) or settings["inference_timesteps"]) if backend.backend_id == "nano_vllm" else int(settings["inference_timesteps"]), "beats_count": len(evts), "outputs": outs, "total_audio_seconds": round(tot_s, 3), "synthesis_seconds": round(el, 3), "rtf": round(el / max(0.01, tot_s), 3) if tot_s > 0 else 0.0, "total_attempts": tot_a, "rerolled_count": rerolled, "prompt_cache_hit": hit, "optimize": optimized, "load_seconds": round(load_seconds, 3), "beats": evts}


def _load_backend_for_job(model_root: str, rt: dict[str, Any], device: str, num_beats: int, requested_backend: str = "auto", *, max_streams: int = 1):
    _, eb, fb = _tts_backends.resolve_effective_tts_backend(requested_backend or rt.get("tts_backend"), device=device)
    if fb: print(f"[voxcpm_worker] INFO: {fb}", file=sys.stderr, flush=True)
    if eb == "nano_vllm": b = _tts_backends.NanoVllmTTSBackend(model_root, device=device, inference_timesteps=int(rt["inference_timesteps"]) if rt.get("inference_timesteps") is not None else None, max_streams=max(1, int(max_streams))); return b, True, b.load_seconds, fb
    if eb == "mlx": b = _tts_backends.MlxAudioTTSBackend(model_root); return b, True, b.load_seconds, fb
    if device.startswith("cuda"): _configure_cuda_env_before_import()
    import torch; from voxcpm import VoxCPM
    if device.startswith("cuda"): _configure_cuda_runtime_flags(torch)
    opt, t0 = resolve_should_optimize(device, rt, num_beats), time.perf_counter()
    m = VoxCPM.from_pretrained(model_root, load_denoiser=bool(rt.get("load_denoiser", False)), optimize=opt, device=device); _sync_device(torch, device); ls = time.perf_counter() - t0
    return _tts_backends.PyTorchLegacyTTSBackend(m, device=device, optimized=opt, load_seconds=ls), opt, ls, fb


def _run_daemon_worker_loop(model_root: str, device: str, optimize_flag: bool, requested_backend: str = "auto", *, max_streams: int = 0, inference_timesteps: int = 25) -> None:
    pout, sys.stdout, wl = sys.stdout, sys.stderr, threading.Lock()
    def send(obj):
        with wl: pout.write(json.dumps(obj, ensure_ascii=False) + "\n"); pout.flush()
    rs = int(max_streams or int(_v4_cfg_get("voxcpm_streams_per_worker", "0") or 0)); hs = rs if rs > 0 else (2 if device.startswith("cuda") else 1)
    backend, use_opt, ls, fb = _load_backend_for_job(model_root, {"optimize": bool(optimize_flag and device.startswith("cuda") and _has_c_compiler()), "inference_timesteps": int(inference_timesteps)}, device, 10, requested_backend=requested_backend, max_streams=hs)
    multi, lru, il, inf = bool(getattr(backend, "supports_concurrent_streams", False)), OrderedDict(), threading.Lock(), 0
    eff_s = max(1, hs) if multi else 1
    send({"event": "ready", "pid": os.getpid(), "device": device, "tts_backend": backend.backend_id, "inference_timesteps": int(getattr(backend, "inference_timesteps", 0) or 0) or None, "backend_fallback_reason": fb, "optimize": use_opt, "max_streams": eff_s, "supports_concurrent_streams": multi, "load_seconds": round(ls, 3)})
    def _exec(rid, jd):
        nonlocal inf
        try: send({"event": "done", "req_id": rid, "receipt": synthesize_job_with_model(backend, jd, device=device, prompt_cache_lru=lru, optimized=use_opt, active_streams_fn=lambda: inf)})
        except Exception as exc: send({"event": "done", "req_id": rid, "receipt": {"ok": False, "error": repr(exc), "traceback": traceback.format_exc()[-1500:]}})
        finally:
            with il: inf = max(0, inf - 1)
    pool = _cf.ThreadPoolExecutor(max_workers=eff_s, thread_name_prefix="voxcpm-stream")
    try:
        for line in sys.stdin:
            if not (raw := line.strip()): continue
            try: req = json.loads(raw)
            except Exception as exc: send({"event": "error", "error": f"bad_json: {exc}"}); continue
            cmd, rid = req.get("cmd"), req.get("req_id")
            if cmd == "shutdown": pool.shutdown(wait=True); send({"event": "bye", "req_id": rid}); break
            elif cmd == "ping":
                with _PROMPT_LRU_GLOBAL_LOCK: cn = len(lru)
                with il: ci = inf
                send({"event": "pong", "req_id": rid, "pid": os.getpid(), "tts_backend": backend.backend_id, "max_streams": eff_s, "inflight_streams": ci, "cache_entries": cn})
            elif cmd == "clear_cache":
                with _PROMPT_LRU_GLOBAL_LOCK: lru.clear()
                send({"event": "cleared", "req_id": rid})
            elif cmd == "synthesize":
                with il: inf += 1
                pool.submit(_exec, rid, req.get("job") or {})
            else: send({"event": "error", "req_id": rid, "error": f"unknown_cmd: {cmd}"})
    finally:
        pool.shutdown(wait=True)
        if hasattr(backend, "close"): backend.close()


@contextlib.contextmanager
def _local_darwin_voxcpm_job_lock(lock_path: Path | None = None, timeout_sec: float = 900.0):
    del lock_path
    if sys.platform != "darwin": yield; return
    if not _LOCAL_DARWIN_VOXCPM_THREAD_LOCK.acquire(timeout=max(0.1, float(timeout_sec))): raise TimeoutError(f"local_voxcpm_mps_inproc_lock_timeout:{timeout_sec}s")
    try: yield
    finally: _LOCAL_DARWIN_VOXCPM_THREAD_LOCK.release()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", type=Path); ap.add_argument("--daemon-worker", action="store_true"); ap.add_argument("--model-root", type=str); ap.add_argument("--device", type=str, default="cuda")
    ap.add_argument("--backend", choices=_tts_backends.VALID_TTS_BACKENDS, default=_v4_cfg_get("tts_backend", "auto")); ap.add_argument("--optimize", type=int, default=1)
    ap.add_argument("--max-streams", type=int, default=int(_v4_cfg_get("voxcpm_streams_per_worker", "0") or 0)); ap.add_argument("--inference-timesteps", type=int, default=int(_v4_cfg_get("voxcpm_inference_timesteps", "25") or 25))
    a = ap.parse_args()
    if a.daemon_worker:
        if not a.model_root: raise SystemExit("--model-root is required with --daemon-worker")
        _run_daemon_worker_loop(a.model_root, a.device, bool(a.optimize), requested_backend=a.backend, max_streams=a.max_streams, inference_timesteps=a.inference_timesteps); return
    if not a.job: raise SystemExit("--job is required")
    job, rt = json.loads(a.job.read_text(encoding="utf-8")), {}
    rt = job.get("runtime_profile", {})
    for k in ("low", "high"):
        if (ratio := rt.get(f"mps_{k}_watermark_ratio")) is not None: os.environ[f"PYTORCH_MPS_{k.upper()}_WATERMARK_RATIO"] = str(float(ratio))
    try: import torch  # type: ignore
    except ModuleNotFoundError: torch = None  # type: ignore
    dev = str(job["device"]) if job.get("device") else (("cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")) if torch is not None else ("mps" if sys.platform == "darwin" else "cpu"))
    req_b = str(job.get("tts_backend") or a.backend)
    with (_local_darwin_voxcpm_job_lock() if req_b != "openai_compat" else contextlib.nullcontext()):
        b, uo, ls, _ = _load_backend_for_job(job["model_root"], rt, dev, len(job.get("beats") or []), requested_backend=req_b)
        try: synthesize_job_with_model(b, job, device=dev, prompt_cache_lru=OrderedDict(), emit_fn=lambda e: print(json.dumps(e, ensure_ascii=False), flush=True), load_seconds=ls, optimized=uo)
        finally:
            if hasattr(b, "close"): b.close()
            if dev == "mps" and torch is not None and hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                with contextlib.suppress(Exception): torch.mps.empty_cache()


if __name__ == "__main__": main()
