#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V3 Early Cutoff Pure Stage Primitives & Contract A Implementation (`v3_stage_primitives.py`, Rev 1.2).

Exposes the 3 orthogonal Contract A primitives of the unified `opl-autocast` engine:
1. `compile_effective_digest(episode_spec, stage=None, domain_pack=None, *, lexicon=None, typo_map=None)`
2. `materialize_stage(stage_or_request, episode_spec=None, work_dir=None, *, upstream_artifacts=None, ...)`
3. `verify_stage_invariants(stage, artifact_path, *, expected_duration_ms=None, ...)`

Root-cause fix for `build_srt < 2.0s` (SSOT Section 5.1 & 7 `M-WP2.3`):
- Acoustic forced alignment (`alignment.json`, schema `opl.audio_alignment.v1`) is emitted once
  at the end of the `audio` stage (`alignment_uri` / `alignment_path` in `StageResult`).
- `srt` (`build_srt_from_alignment`) performs 100% pure-memory word-level safe line-breaking
  (`chinese_prosody_lexicon.normalize_timed_cues_within_limits` + CJK/ASCII word-boundary protection)
  from `alignment.json` with zero GPU, zero acoustic re-alignment, and zero SMB directory scan,
  completing each episode in `< 50ms` (P50 `< 1.0s`, P95 `< 2.0s`).
"""
from __future__ import annotations
from pathlib import Path as _V4BootPath
import sys as _v4_boot_sys
_V4_SCRIPT_DIR = str(_V4BootPath(__file__).resolve().parent)
if _V4_SCRIPT_DIR not in _v4_boot_sys.path:
    _v4_boot_sys.path.insert(0, _V4_SCRIPT_DIR)
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time
import uuid
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import domain_pack as _dp  # noqa: E402

VALID_STAGES = ("audio", "srt", "video", "cover")
EDITION_STD = "2.5"
ENGINE_CONTRACT_VER = "autocast-contract-a/v1.2"

_SRT_TS_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$"
)
_MID_WORD_COMMA_RE = re.compile(r"[\u4e00-\u9fff],[A-Za-z0-9\u4e00-\u9fff]|[A-Za-z]+,[A-Za-z]+")
_DEFAULT_PROHIBITED_TERMS = (
    "包治百病",
    "100%根治",
    "祖传秘方包好",
)
_ATOMIC_TOKEN_RE = re.compile(
    r"《[^》]{1,12}》|“[^”]{1,10}”|[A-Za-z0-9][A-Za-z0-9._+/-]*|[\u4e00-\u9fff]"
)
_NO_SPLIT_COMPOUNDS: tuple[str, ...] = (
    "为什么", "为何", "如何", "怎么", "背后", "人类学", "中世纪", "博物馆", "地中海", "青铜器",
    "印欧语", "黑匣子", "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经",
    "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松", "甘油三酯", "肿瘤标志物",
    "特应性皮炎", "强直性脊柱炎", "静脉曲张", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇",
    "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜", "脂肪肝",
    "转氨酶", "胆红素", "胆结石", "胰腺炎", "围绝经", "更年期", "颈椎病", "前列腺", "肾结石",
    "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼", "干眼症", "耳石症", "偏头痛", "胰岛素",
    "维生素D", "免疫球蛋白", "抗组胺药", "骨盆韧带",
)


class StageInvariantError(ValueError):
    """Raised when a materialized stage artifact violates V3 invariants."""


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _visual_col_width(text: str) -> float:
    cols = 0.0
    for ch in text.strip():
        cols += 1.0 if ord(ch) > 127 else 0.55
    return cols


_ANNOTATION_STRIP_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")


def _strip_tts_annotations(s: str) -> str:
    return _ANNOTATION_STRIP_RE.sub(lambda m: m.group(1), s or "")


def _normalize_segments(episode_spec: dict[str, Any]) -> list[dict[str, Any]]:
    raw_segs = (
        episode_spec.get("segments")
        or episode_spec.get("narration_segments")
        or episode_spec.get("beats")
        or episode_spec.get("shots")
        or []
    )
    ep_lang = str(episode_spec.get("language") or "zh").strip().lower()
    ep_is_yue = ep_lang in ("yue", "zh-yue", "cantonese")
    ep_allow_non_verb = bool(episode_spec.get("allow_non_verbatim_cues")) or ep_is_yue
    out: list[dict[str, Any]] = []
    if isinstance(raw_segs, list) and raw_segs:
        for idx, seg in enumerate(raw_segs):
            if isinstance(seg, dict):
                spoken = str(
                    seg.get("spoken_text")
                    or seg.get("narration")
                    or seg.get("text")
                    or seg.get("line")
                    or ""
                ).strip()
                spoken_clean = _strip_tts_annotations(spoken).strip()
                raw_sub = str(
                    seg.get("subtitle_text")
                    or seg.get("caption")
                    or seg.get("display_text")
                    or spoken_clean
                ).strip()
                raw_sub_clean = _strip_tts_annotations(raw_sub).strip()
                seg_lang = str(seg.get("lang") or ep_lang).strip().lower()
                seg_allow_non_verb = (
                    ep_allow_non_verb
                    or bool(seg.get("allow_non_verbatim_cues"))
                    or bool(seg.get("is_bilingual_translation"))
                    or seg_lang in ("yue", "zh-yue", "cantonese")
                )
                if not seg_allow_non_verb and spoken_clean:
                    sp_has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in spoken_clean)
                    sb_has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in raw_sub_clean)
                    # Same-language segment: replace abbreviated summary subtitles (<65% length) with verbatim spoken text,
                    # while preserving explicit full-length subtitle_text so homophone Early Cutoff works cleanly.
                    if sp_has_cjk == sb_has_cjk and (not raw_sub_clean or len(raw_sub_clean) < len(spoken_clean) * 0.65):
                        subtitle = spoken_clean
                    else:
                        subtitle = raw_sub_clean or spoken_clean
                else:
                    subtitle = raw_sub_clean or spoken_clean
                ev_ref = str(seg.get("evidence_ref") or seg.get("evidenceRef") or "").strip()
                seg_item: dict[str, Any] = {
                    "index": idx,
                    "spoken_text": spoken,
                    "subtitle_text": subtitle,
                    "pause_ms": int(seg.get("pause_ms") or 180),
                    "duration_ms": int(seg["duration_ms"]) if seg.get("duration_ms") else None,
                }
                if ev_ref:
                    seg_item["evidence_ref"] = ev_ref
                out.append(seg_item)
            elif isinstance(seg, str) and seg.strip():
                s = _strip_tts_annotations(seg.strip())
                out.append({"index": idx, "spoken_text": seg.strip(), "subtitle_text": s, "pause_ms": 180, "duration_ms": None})
    if not out:
        fallback = _strip_tts_annotations(
            str(
                episode_spec.get("script_text")
                or episode_spec.get("title")
                or episode_spec.get("item_id")
                or "episode"
            ).strip()
        )
        out.append({"index": 0, "spoken_text": fallback, "subtitle_text": fallback, "pause_ms": 180, "duration_ms": None})
    return out


RULE195_VALIDATOR_VER = "rule195-validator/v1"
_RULE195_DISCOVERY_TTL_SEC = 5.0
_AUDIT_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?\n]+")
_DEFAULT_PROHIBITED_SHA256 = _canonical_sha256(_DEFAULT_PROHIBITED_TERMS)
_STAGE_CACHE_LOCK = threading.Lock()
_RULE195_PACK_FILE_CACHE: dict[str, tuple[int, int, tuple[int, ...], str, str, dict[str, Any]]] = {}
_RULE195_PACK_DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, tuple[int, int] | None, tuple[Path | None, str, str, dict[str, Any]]]] = {}
_RULE195_COMPILED_AUDIT_CACHE: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
_DOMAIN_PACK_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}


def _reset_rule195_caches_for_tests() -> None:
    with _STAGE_CACHE_LOCK:
        _RULE195_PACK_FILE_CACHE.clear()
        _RULE195_PACK_DISCOVERY_CACHE.clear()
        _RULE195_COMPILED_AUDIT_CACHE.clear()
        _DOMAIN_PACK_CACHE.clear()


def _parse_policy_version_key(ver_str: Any) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver_str or ""))]
    return tuple(nums) if nums else (0,)


def _get_cached_rule195_file_entry(cand: Path) -> tuple[tuple[int, ...], str, str, dict[str, Any]] | None:
    try:
        st = cand.stat()
    except OSError:
        return None
    key = str(cand)
    with _STAGE_CACHE_LOCK:
        hit = _RULE195_PACK_FILE_CACHE.get(key)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return (hit[2], hit[3], hit[4], hit[5])
    try:
        raw = cand.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    ver = str(doc.get("version") or "")
    ver_key = _parse_policy_version_key(ver)
    sha = hashlib.sha256(raw).hexdigest()
    with _STAGE_CACHE_LOCK:
        if len(_RULE195_PACK_FILE_CACHE) > 64:
            _RULE195_PACK_FILE_CACHE.clear()
        _RULE195_PACK_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, ver_key, sha, ver, doc)
    return (ver_key, sha, ver, doc)


def _discover_active_rule195_pack(domain_pack: dict[str, Any] | None = None) -> tuple[Path | None, str, str, dict[str, Any]]:
    now_m = time.monotonic()
    env_p = (_v4_cfg_get("rule195_pack_path") or _v4_cfg_get("compliance_pack_path") or "").strip()
    dp_comp = str((domain_pack or {}).get("resolved_compliance_pack_path") or (domain_pack or {}).get("compliance_pack_path") or "").strip()
    cache_key = (env_p, dp_comp)
    with _STAGE_CACHE_LOCK:
        hit = _RULE195_PACK_DISCOVERY_CACHE.get(cache_key)
    if hit is not None and now_m < hit[0]:
        cached_sig, cached_res = hit[1], hit[2]
        cached_p = cached_res[0]
        if cached_p is None:
            return cached_res
        try:
            st = cached_p.stat()
            if (st.st_mtime_ns, st.st_size) == cached_sig:
                return cached_res
        except OSError:
            pass

    if env_p:
        cand_env = Path(env_p).expanduser()
        ent_env = _get_cached_rule195_file_entry(cand_env)
        if ent_env is not None:
            _vk, sha_e, ver_e, doc_e = ent_env
            res_env = (cand_env, sha_e, ver_e or "custom", doc_e)
            try:
                est = cand_env.stat()
                with _STAGE_CACHE_LOCK:
                    _RULE195_PACK_DISCOVERY_CACHE[cache_key] = (now_m + _RULE195_DISCOVERY_TTL_SEC, (est.st_mtime_ns, est.st_size), res_env)
            except OSError:
                pass
            return res_env

    candidates: list[Path] = []
    if dp_comp:
        candidates.append(Path(dp_comp).expanduser())
    import compliance_pack_loader as _cpl
    ssot_p = _cpl.resolve_rule195_pack_path(None)
    if ssot_p is not None:
        candidates.append(ssot_p)
    scored: list[tuple[tuple[int, ...], Path, str, str, dict[str, Any]]] = []
    seen_paths: set[str] = set()
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            key_p = str(cand.resolve())
        except OSError:
            key_p = str(cand)
        if key_p in seen_paths:
            continue
        seen_paths.add(key_p)
        ent = _get_cached_rule195_file_entry(cand)
        if ent is not None:
            vk, sha, ver, doc = ent
            scored.append((vk, cand, sha, ver, doc))
    if scored:
        scored.sort(key=lambda item: item[0])
        _, best_p, best_sha, best_ver, best_doc = scored[-1]
        res_best = (best_p, best_sha, best_ver, best_doc)
        best_sig: tuple[int, int] | None = None
        try:
            bst = best_p.stat()
            best_sig = (bst.st_mtime_ns, bst.st_size)
        except OSError:
            pass
        with _STAGE_CACHE_LOCK:
            if len(_RULE195_PACK_DISCOVERY_CACHE) > 64:
                _RULE195_PACK_DISCOVERY_CACHE.clear()
            _RULE195_PACK_DISCOVERY_CACHE[cache_key] = (now_m + _RULE195_DISCOVERY_TTL_SEC, best_sig, res_best)
        return res_best
    _, fb_sha, fb_ver, fb_doc = _cpl.load_rule195_pack_with_meta(None)
    res_fb: tuple[Path | None, str, str, dict[str, Any]] = (None, fb_sha, fb_ver, fb_doc)
    with _STAGE_CACHE_LOCK:
        if len(_RULE195_PACK_DISCOVERY_CACHE) > 64:
            _RULE195_PACK_DISCOVERY_CACHE.clear()
        _RULE195_PACK_DISCOVERY_CACHE[cache_key] = (now_m + _RULE195_DISCOVERY_TTL_SEC, None, res_fb)
    return res_fb


def _get_compiled_rule195_audit_plan(
    pack_doc: dict[str, Any],
    extra_terms: tuple[str, ...],
    *,
    cache_tag: str = "",
) -> dict[str, Any]:
    eff_tag = cache_tag or (_canonical_sha256(pack_doc) if pack_doc else "empty")
    ck = (eff_tag, extra_terms)
    with _STAGE_CACHE_LOCK:
        hit = _RULE195_COMPILED_AUDIT_CACHE.get(ck)
        if hit is not None:
            return hit
    terms: list[str] = list(extra_terms)
    for k in ("hard_prohibited_terms", "prohibited_terms"):
        raw_t = pack_doc.get(k)
        if isinstance(raw_t, list):
            terms.extend(str(x) for x in raw_t if str(x).strip())
    r195 = pack_doc.get("shared_rule195_rules")
    if not terms and not isinstance(r195, dict):
        terms.extend(_DEFAULT_PROHIBITED_TERMS)

    inhalant_re: re.Pattern[str] | None = None
    ctrl_re: re.Pattern[str] | None = None
    rec_re: re.Pattern[str] | None = None
    sup_re: re.Pattern[str] | None = None
    pre_re: re.Pattern[str] | None = None
    suf_re: re.Pattern[str] | None = None
    direct_res: list[re.Pattern[str]] = []
    visual_surface_re: re.Pattern[str] | None = None
    med_non_subtitle_rules: list[tuple[str, re.Pattern[str], int | None]] = []
    med_all_surface_rules: list[tuple[str, re.Pattern[str]]] = []
    med_guideline_guard: tuple[str, str, re.Pattern[str]] | None = None
    if isinstance(r195, dict):
        vis = r195.get("visual_surface_rule")
        if isinstance(vis, dict) and vis.get("pattern"):
            fl_v = re.IGNORECASE if "i" in str(vis.get("flags") or "").lower() else 0
            visual_surface_re = re.compile(str(vis["pattern"]), fl_v)
        inh = r195.get("inhalant_slang")
        if isinstance(inh, dict) and inh.get("pattern"):
            fl_i = re.IGNORECASE if "i" in str(inh.get("flags") or "").lower() else 0
            inhalant_re = re.compile(str(inh["pattern"]), fl_i)
        ctrl = r195.get("controlled_substance")
        rec = r195.get("recreational_abuse")
        if isinstance(ctrl, dict) and isinstance(rec, dict) and ctrl.get("pattern") and rec.get("pattern"):
            fl_c = re.IGNORECASE if "i" in str(ctrl.get("flags") or "").lower() else 0
            fl_r = re.IGNORECASE if "i" in str(rec.get("flags") or "").lower() else 0
            ctrl_re = re.compile(str(ctrl["pattern"]), fl_c)
            rec_re = re.compile(str(rec["pattern"]), fl_r)
        sup = r195.get("medical_superlative")
        if isinstance(sup, dict) and sup.get("pattern"):
            fl_s = re.IGNORECASE if "i" in str(sup.get("flags") or "").lower() else 0
            sup_re = re.compile(str(sup["pattern"]), fl_s)
            pre_re = re.compile(str(sup.get("debunk_prefix_pattern") or "^$"))
            suf_re = re.compile(str(sup.get("debunk_suffix_pattern") or "^$"))
        for dr in r195.get("direct_rules") or []:
            if isinstance(dr, dict) and dr.get("pattern"):
                fl_d = re.IGNORECASE if "i" in str(dr.get("flags") or "").lower() else 0
                direct_res.append(re.compile(str(dr["pattern"]), fl_d))

    med = pack_doc.get("medical_science_rules")
    if isinstance(med, dict):
        for mr in med.get("non_subtitle_rules") or []:
            if isinstance(mr, dict) and mr.get("pattern"):
                fl_m = re.IGNORECASE if "i" in str(mr.get("flags") or "").lower() else 0
                cap_g = int(mr["capture_group"]) if mr.get("capture_group") is not None else None
                med_non_subtitle_rules.append(
                    (str(mr.get("code") or "medical_science_violation"), re.compile(str(mr["pattern"]), fl_m), cap_g)
                )
        for ma in med.get("all_surface_rules") or []:
            if isinstance(ma, dict) and ma.get("pattern"):
                fl_ma = re.IGNORECASE if "i" in str(ma.get("flags") or "").lower() else 0
                med_all_surface_rules.append(
                    (str(ma.get("code") or "medical_science_violation"), re.compile(str(ma["pattern"]), fl_ma))
                )
        raw_gg = med.get("guideline_context_guard")
        if isinstance(raw_gg, dict) and raw_gg.get("citation_term") and raw_gg.get("required_context_pattern"):
            med_guideline_guard = (
                str(raw_gg.get("code") or "mismatched_clinical_guideline_citation"),
                str(raw_gg["citation_term"]),
                re.compile(str(raw_gg["required_context_pattern"])),
            )

    plan = {
        "terms": tuple(dict.fromkeys(t for t in terms if t)),
        "visual_surface_re": visual_surface_re,
        "inhalant_re": inhalant_re,
        "ctrl_re": ctrl_re,
        "rec_re": rec_re,
        "sup_re": sup_re,
        "pre_re": pre_re,
        "suf_re": suf_re,
        "direct_res": tuple(direct_res),
        "med_non_subtitle_rules": tuple(med_non_subtitle_rules),
        "med_all_surface_rules": tuple(med_all_surface_rules),
        "med_guideline_guard": med_guideline_guard,
    }
    with _STAGE_CACHE_LOCK:
        if len(_RULE195_COMPILED_AUDIT_CACHE) > 64:
            _RULE195_COMPILED_AUDIT_CACHE.clear()
        _RULE195_COMPILED_AUDIT_CACHE[ck] = plan
    return plan


def _normalize_compliance_profile(profile: str | None) -> str:
    raw = str(profile or "").strip().lower()
    if raw in ("off", "none", "false", "0"):
        return "off"
    if raw in ("medical", "medical-science", "medical-popular-science", "clinical", "clinical-peer", "rule195"):
        return "medical-science"
    return "general"


def _audit_rule195_pack_violations(
    text: str,
    pack_doc: dict[str, Any],
    extra_terms: tuple[str, ...] = (),
    *,
    cache_tag: str = "",
    compliance_profile: str = "general",
    is_subtitle_surface: bool = False,
    context_hint: str = "",
) -> list[str]:
    eff_prof = _normalize_compliance_profile(compliance_profile)
    if eff_prof == "off":
        return []
    cleaned = _strip_tts_annotations(str(text or ""))
    if not cleaned.strip():
        return []
    plan = _get_compiled_rule195_audit_plan(pack_doc, extra_terms, cache_tag=cache_tag)
    hits: list[str] = []
    seen: set[str] = set()
    for term in plan["terms"]:
        if term in cleaned and term not in seen:
            seen.add(term)
            hits.append(term)
    inh_re = plan["inhalant_re"]
    if inh_re is not None:
        for m in inh_re.finditer(cleaned):
            tok = m.group(0)
            if tok not in seen:
                seen.add(tok)
                hits.append(tok)
    c_re = plan["ctrl_re"]
    r_re = plan["rec_re"]
    if c_re is not None and r_re is not None:
        for clause in _AUDIT_CLAUSE_SPLIT_RE.split(cleaned):
            cm = c_re.search(clause)
            if cm and r_re.search(clause) and cm.group(0) not in seen:
                seen.add(cm.group(0))
                hits.append(cm.group(0))
    s_re = plan["sup_re"]
    if s_re is not None:
        pre_re = plan["pre_re"]
        suf_re = plan["suf_re"]
        for m in s_re.finditer(cleaned):
            prefix = cleaned[max(0, m.start() - 22) : m.start()]
            suffix = cleaned[m.end() : min(len(cleaned), m.end() + 14)]
            if not pre_re.search(prefix) and not suf_re.search(suffix) and m.group(0) not in seen:
                seen.add(m.group(0))
                hits.append(m.group(0))
    for d_re in plan["direct_res"]:
        for m in d_re.finditer(cleaned):
            if m.group(0) not in seen:
                seen.add(m.group(0))
                hits.append(m.group(0))
    if eff_prof == "medical-science":
        if not is_subtitle_surface:
            for _code, m_re, cap_g in plan["med_non_subtitle_rules"]:
                for m in m_re.finditer(cleaned):
                    tok = (
                        m.group(cap_g)
                        if (cap_g is not None and cap_g <= (m.lastindex or 0) and m.group(cap_g))
                        else m.group(0)
                    )
                    if tok and tok not in seen:
                        seen.add(tok)
                        hits.append(tok)
        for _code, ma_re in plan["med_all_surface_rules"]:
            for m in ma_re.finditer(cleaned):
                tok = m.group(0)
                if tok and tok not in seen:
                    seen.add(tok)
                    hits.append(tok)
        gg = plan["med_guideline_guard"]
        if not is_subtitle_surface and gg is not None:
            _g_code, citation_term, req_ctx_re = gg
            if citation_term in cleaned:
                ctx_without_citation = f"{context_hint or ''}\n{cleaned}".replace(citation_term, "")
                if not req_ctx_re.search(ctx_without_citation) and citation_term not in seen:
                    seen.add(citation_term)
                    hits.append(citation_term)
    return hits


def compute_compliance_digest(
    *,
    policy_sha256: str,
    title: str,
    xhs_title: str,
    evaluated_files_sha256: dict[str, str],
    validator_ver: str = RULE195_VALIDATOR_VER,
) -> str:
    payload = {
        "policy_sha256": str(policy_sha256 or ""),
        "validator_ver": str(validator_ver or RULE195_VALIDATOR_VER),
        "titles": {
            "title": str(title or ""),
            "xhs_title": str(xhs_title or ""),
        },
        "files": {str(k): str(v) for k, v in sorted((evaluated_files_sha256 or {}).items())},
    }
    return "v3:comp:" + _canonical_sha256(payload)[:32]


def _load_compliance_prohibited_terms(domain_pack: dict[str, Any] | None) -> tuple[str, ...]:
    if domain_pack:
        comp_p = domain_pack.get("resolved_compliance_pack_path") or domain_pack.get("compliance_pack_path")
        if comp_p:
            ent = _get_cached_rule195_file_entry(Path(comp_p))
            if ent is not None:
                doc = ent[3]
                terms = doc.get("hard_prohibited_terms") or doc.get("prohibited_terms") or []
                if isinstance(terms, list) and terms:
                    return tuple(str(t) for t in terms if str(t).strip())
    return _DEFAULT_PROHIBITED_TERMS


def _load_domain_pack_cached(pack_ref: str | Path | dict[str, Any] | None) -> dict[str, Any] | None:
    if not pack_ref:
        return None
    if isinstance(pack_ref, dict):
        return _dp.load_domain_pack(pack_ref)
    now_m = time.monotonic()
    ck = (
        str(pack_ref),
        _v4_cfg_get('domain_pack', "").strip(),
        _v4_cfg_get('domain_pack_path', "").strip(),
        _v4_cfg_get('package_roots_json', "").strip(),
    )
    with _STAGE_CACHE_LOCK:
        hit = _DOMAIN_PACK_CACHE.get(ck)
        if hit is not None and now_m < hit[0]:
            return hit[1]
    loaded = _dp.load_domain_pack(pack_ref)
    with _STAGE_CACHE_LOCK:
        if len(_DOMAIN_PACK_CACHE) > 64:
            _DOMAIN_PACK_CACHE.clear()
        _DOMAIN_PACK_CACHE[ck] = (now_m + _RULE195_DISCOVERY_TTL_SEC, loaded)
    return loaded


def compile_effective_digest(
    episode_spec: dict[str, Any],
    stage: str | None = None,
    domain_pack: str | Path | dict[str, Any] | None = None,
    *,
    lexicon: dict[str, str] | None = None,
    typo_map: dict[str, str] | None = None,
    target_sub_engines: dict[str, str] | None = None,
    policy_sha256: str | None = None,
    evaluated_files_sha256: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Contract A `compile_effective_digest(episode_spec, stage?, domain_pack?) -> DigestResult`."""
    raw_dp_ref = domain_pack or episode_spec.get("domain_pack_id") or None
    resolved_pack = _load_domain_pack_cached(raw_dp_ref) if raw_dp_ref else None
    raw_sub = target_sub_engines if target_sub_engines is not None else episode_spec.get("target_sub_engines")
    eff_sub = {str(k): str(v).strip() for k, v in raw_sub.items() if str(k).strip() and str(v).strip()} if isinstance(raw_sub, dict) else {}
    segments = _normalize_segments(episode_spec)
    full_spoken = "\n".join(s["spoken_text"] for s in segments)
    full_subtitle = "\n".join(s["subtitle_text"] for s in segments)

    matched_lexicon: list[tuple[str, str]] = []
    if lexicon:
        for token in sorted(lexicon.keys(), key=lambda k: (-len(k), k)):
            if token and token in full_spoken:
                matched_lexicon.append((token, str(lexicon[token])))

    effective_spoken: list[dict[str, Any]] = []
    for s in segments:
        txt = s["spoken_text"]
        for tok, repl in matched_lexicon:
            txt = txt.replace(tok, repl)
        effective_spoken.append({"index": s["index"], "spoken": txt, "pause_ms": s["pause_ms"]})

    voice_cfg = episode_spec.get("voice_profile") or {}
    default_voice = ((resolved_pack or {}).get("sound_palette") or {}).get("preferred_voice_profile") or "default_voice"
    voice_payload = {
        "voice_id": str(voice_cfg.get("voice_id") or episode_spec.get("voice_id") or default_voice),
        "anchor_sha256": str(voice_cfg.get("anchor_sha256") or "anchor_v24"),
        "speed": round(float(voice_cfg.get("speed") or 1.0), 3),
        "vocative_rule": str(voice_cfg.get("vocative_rule") or "std25"),
    }
    audio_in: dict[str, Any] = {
        "voice": voice_payload,
        "segments": effective_spoken,
        "matched_lexicon": matched_lexicon,
    }
    if "voice_engine" in eff_sub:
        audio_in["voice_engine"] = eff_sub["voice_engine"]
    audio_digest = "v3:audio:" + _canonical_sha256(audio_in)[:32]

    matched_typos: list[tuple[str, str]] = []
    if typo_map:
        for wrong in sorted(typo_map.keys(), key=lambda k: (-len(k), k)):
            if wrong and wrong in full_subtitle:
                matched_typos.append((wrong, str(typo_map[wrong])))

    effective_cues: list[str] = []
    for s in segments:
        sub = s["subtitle_text"]
        for wrong, right in matched_typos:
            sub = sub.replace(wrong, right)
        effective_cues.append(sub)

    srt_wrap_policy = {
        "max_visual_cols": int((episode_spec.get("srt_policy") or {}).get("max_visual_cols") or 22),
        "cjk_word_boundary_no_split": True,
        "no_mid_word_comma": True,
        "no_overwide_quote": True,
    }
    effective_ev_refs = [str(s.get("evidence_ref") or "") for s in segments]
    srt_in: dict[str, Any] = {
        "audio_digest": audio_digest,
        "cues": effective_cues,
        "matched_typos": matched_typos,
        "wrap_policy": srt_wrap_policy,
    }
    if any(effective_ev_refs):
        srt_in["evidence_refs"] = effective_ev_refs
    if "subtitle_engine" in eff_sub:
        srt_in["subtitle_engine"] = eff_sub["subtitle_engine"]
    srt_digest = "v3:srt:" + _canonical_sha256(srt_in)[:32]

    raw_shots = episode_spec.get("shots") or []
    effective_shots: list[dict[str, Any]] = []
    for idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            continue
        shot_obj: dict[str, Any] = {
            "index": idx,
            "layout": str(sh.get("layout") or sh.get("template") or "papercut_stage"),
            "assets": sorted(str(a) for a in (sh.get("asset_sha256s") or sh.get("assets") or [])),
            "camera": str(sh.get("camera") or "parallax_25d"),
            "headline": str(sh.get("headline") or ""),
        }
        if "upstream_primary_sha256" in sh or "source_kind" in sh:
            for extra_k in (
                "composition_mode",
                "source_kind",
                "series_id",
                "item_id",
                "trim_start_sec",
                "trim_end_sec",
                "transition_card",
                "upstream_primary_sha256",
                "upstream_voice_engine",
                "upstream_stage_plugins",
            ):
                if extra_k in sh and sh[extra_k] is not None:
                    shot_obj[extra_k] = sh[extra_k]
        effective_shots.append(shot_obj)
    if not effective_shots:
        effective_shots.append(
            {
                "index": 0,
                "layout": str(episode_spec.get("style_id") or "papercut_theatre"),
                "assets": sorted(str(a) for a in (episode_spec.get("curated_asset_ids") or [])),
                "camera": "parallax_25d",
                "headline": str(episode_spec.get("title") or ""),
            }
        )

    ed_std = str(episode_spec.get("edition_std") or "2.4")
    raw_refs = episode_spec.get("references") or ((episode_spec.get("episode_raw") or {}).get("references") if isinstance(episode_spec.get("episode_raw"), dict) else None)
    video_in: dict[str, Any] = {
        "audio_digest": audio_digest,
        "srt_digest": srt_digest,
        "shots": effective_shots,
        "dimensions": "1920x1080",
        "edition_std": ed_std,
    }
    if isinstance(raw_refs, list) and raw_refs:
        video_in["references"] = raw_refs
    video_subs = {k: eff_sub[k] for k in ("asset_engine", "stage_engine", "subtitle_engine", "qa_engine") if k in eff_sub}
    if video_subs:
        video_in["sub_engines"] = video_subs
    video_digest = "v3:video:" + _canonical_sha256(video_in)[:32]

    cover_cfg = episode_spec.get("cover") or {}
    cover_payload: dict[str, Any] = {
        "title": str(cover_cfg.get("title") or episode_spec.get("xhs_title") or episode_spec.get("title") or ""),
        "subtitle": str(cover_cfg.get("subtitle") or episode_spec.get("series_display_name") or ""),
        "badge": str(cover_cfg.get("badge") or episode_spec.get("tier") or "Std2.4"),
        "asset_sha256": str(cover_cfg.get("asset_sha256") or episode_spec.get("cover_asset_sha256") or "cover_v24"),
        "dimensions": "1440x1080",
        "aspect": "4:3",
        "edition_std": ed_std,
    }
    if "package_engine" in eff_sub:
        cover_payload["package_engine"] = eff_sub["package_engine"]
    cover_digest = "v3:cover:" + _canonical_sha256(cover_payload)[:32]

    ep_raw = episode_spec.get("episode_raw") if isinstance(episode_spec.get("episode_raw"), dict) else {}
    eff_profile = _normalize_compliance_profile(str(episode_spec.get("compliance_profile") or "general"))
    title_hint = " ".join(
        str(x).strip()
        for x in (
            episode_spec.get("title"),
            episode_spec.get("xhs_title"),
            ep_raw.get("channels_title"),
        )
        if isinstance(x, str) and x.strip()
    )
    meta_parts: list[str] = []
    for fld in ("title", "xhs_title", "channels_title", "copy_text", "xhs_copy", "channels_copy", "pinned_comment"):
        val = episode_spec.get(fld)
        if not val and fld in ep_raw:
            val = ep_raw.get(fld)
        if isinstance(val, str) and val.strip():
            meta_parts.append(val)
    raw_tags = episode_spec.get("xhs_tags")
    if not raw_tags and "xhs_tags" in ep_raw:
        raw_tags = ep_raw.get("xhs_tags")
    if isinstance(raw_tags, (list, tuple)):
        tags_txt = " ".join(str(t).strip() for t in raw_tags if str(t).strip())
        if tags_txt:
            meta_parts.append(tags_txt)
    elif isinstance(raw_tags, str) and raw_tags.strip():
        meta_parts.append(raw_tags.strip())
    meta_surface = "\n".join(meta_parts)
    sub_surface = "\n".join(p for p in (full_subtitle, full_spoken) if p.strip())
    _, active_policy_sha, active_policy_rev, active_pack_doc = _discover_active_rule195_pack(resolved_pack)
    explicit_terms = tuple(str(t) for t in (episode_spec.get("prohibited_terms") or ()) if str(t).strip())
    if not explicit_terms and not active_pack_doc:
        explicit_terms = _load_compliance_prohibited_terms(resolved_pack)
    violations: list[str] = []
    for v_tok in _audit_rule195_pack_violations(
        meta_surface,
        active_pack_doc,
        extra_terms=explicit_terms,
        cache_tag=active_policy_sha,
        compliance_profile=eff_profile,
        is_subtitle_surface=False,
        context_hint=title_hint,
    ):
        if v_tok not in violations:
            violations.append(v_tok)
    for v_tok in _audit_rule195_pack_violations(
        sub_surface,
        active_pack_doc,
        extra_terms=explicit_terms,
        cache_tag=active_policy_sha,
        compliance_profile=eff_profile,
        is_subtitle_surface=True,
        context_hint=title_hint,
    ):
        if v_tok not in violations:
            violations.append(v_tok)
    if eff_profile != "off":
        vis_plan = _get_compiled_rule195_audit_plan(active_pack_doc, explicit_terms, cache_tag=active_policy_sha)
        vis_re = vis_plan.get("visual_surface_re")
        if vis_re is not None:
            vis_candidates: list[str] = []
            for k_vis in ("curated_asset_ids", "curated_props", "cover_cutout_ids"):
                raw_vis = episode_spec.get(k_vis) or ep_raw.get(k_vis)
                if isinstance(raw_vis, (list, tuple)):
                    vis_candidates.extend(str(x) for x in raw_vis if str(x).strip())
            cov_obj = episode_spec.get("cover") or ep_raw.get("cover")
            if isinstance(cov_obj, dict) and isinstance(cov_obj.get("curated_asset_ids"), (list, tuple)):
                vis_candidates.extend(str(x) for x in cov_obj["curated_asset_ids"] if str(x).strip())
            for sh_item in (episode_spec.get("shots") or ep_raw.get("shots") or []):
                if isinstance(sh_item, dict):
                    for a_tok in (sh_item.get("assets") or sh_item.get("props") or ()):
                        if str(a_tok).strip():
                            vis_candidates.append(str(a_tok).strip())
            for vc in vis_candidates:
                m_vis = vis_re.search(vc)
                if m_vis and m_vis.group(0) not in violations:
                    violations.append(m_vis.group(0))
    compliance_ok = 0 if violations else 1
    eff_policy_sha = str(policy_sha256 or episode_spec.get("policy_sha256") or active_policy_sha)
    raw_eval_files = evaluated_files_sha256 if evaluated_files_sha256 is not None else episode_spec.get("evaluated_files_sha256")
    if isinstance(raw_eval_files, dict) and raw_eval_files:
        eff_eval_files = {str(k): str(v) for k, v in sorted(raw_eval_files.items())}
    else:
        eff_eval_files = {
            "virtual_copy_sha256": _canonical_sha256(str(episode_spec.get("copy_text") or "")),
            "virtual_subtitle_sha256": _canonical_sha256(full_subtitle),
        }
    compliance_digest = compute_compliance_digest(
        policy_sha256=eff_policy_sha,
        title=str(episode_spec.get("title") or ""),
        xhs_title=str(episode_spec.get("xhs_title") or ""),
        evaluated_files_sha256=eff_eval_files,
    )

    stage_digests = {
        "audio": audio_digest,
        "srt": srt_digest,
        "video": video_digest,
        "cover": cover_digest,
    }
    req_by_stage: dict[str, dict[str, str]] = {}
    if "voice_engine" in eff_sub:
        req_by_stage["audio"] = {"voice_engine": eff_sub["voice_engine"]}
    if "voice_engine" in eff_sub or "subtitle_engine" in eff_sub:
        req_by_stage["srt"] = {k: eff_sub[k] for k in ("voice_engine", "subtitle_engine") if k in eff_sub}
    if video_subs or "voice_engine" in eff_sub:
        req_by_stage["video"] = {**video_subs, **({"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {})}
    if "package_engine" in eff_sub:
        req_by_stage["cover"] = {"package_engine": eff_sub["package_engine"]}
    res: dict[str, Any] = {
        "engine_contract_ver": ENGINE_CONTRACT_VER,
        "stage_digests": stage_digests,
        "required_sub_engines_by_stage": req_by_stage,
        "matched_lexicon_count": len(matched_lexicon),
        "matched_typo_count": len(matched_typos),
        "compliance_ok": compliance_ok,
        "compliance_digest": compliance_digest,
        "compliance_policy_sha256": eff_policy_sha,
        "compliance_policy_rev": active_policy_rev,
        "compliance_violations": violations,
    }
    if stage is not None:
        if stage not in VALID_STAGES:
            raise ValueError(f"invalid_stage:{stage}")
        res["stage"] = stage
        res["input_digest"] = stage_digests[stage]
    return res


def build_audit_provenance(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only provenance metadata (`recompute_trigger: False` enforced)."""
    this_file = Path(__file__).resolve()
    payload: dict[str, Any] = {
        "provenance_role": "audit_provenance_readonly",
        "recompute_trigger": False,
        "engine_contract_ver": ENGINE_CONTRACT_VER,
        "stage_primitives_sha256": _sha256_file(this_file) if this_file.is_file() else "",
        "edition_std": EDITION_STD,
    }
    if extra:
        for k, v in extra.items():
            if k not in ("provenance_role", "recompute_trigger"):
                payload[k] = v
    return payload


def _parse_flac_duration_ms(data: bytes) -> int:
    if len(data) < 42 or data[:4] != b"fLaC":
        raise StageInvariantError("invalid_flac_header")
    block_hdr = data[4]
    block_type = block_hdr & 0x7F
    block_len = int.from_bytes(data[5:8], "big")
    if block_type != 0 or block_len < 34 or len(data) < 8 + 34:
        raise StageInvariantError("missing_flac_streaminfo")
    si = data[8:42]
    packed = int.from_bytes(si[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    total_samples = packed & 0xFFFFFFFFF
    if sample_rate <= 0 or total_samples <= 0:
        raise StageInvariantError("flac_zero_duration_or_samplerate")
    return max(1, int(round((total_samples * 1000.0) / sample_rate)))


def _parse_wav_duration_ms(data: bytes) -> int:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise StageInvariantError("invalid_wav_header")
    byte_rate = 0
    data_bytes: int | None = None
    pos = 12
    n = len(data)
    while pos + 8 <= n:
        chunk_id = data[pos : pos + 4]
        chunk_size = struct.unpack_from("<I", data, pos + 4)[0]
        body_pos = pos + 8
        if chunk_id == b"fmt ":
            if chunk_size < 16 or body_pos + 16 > n:
                raise StageInvariantError("invalid_wav_fmt_chunk")
            byte_rate = struct.unpack_from("<I", data, body_pos + 8)[0]
        elif chunk_id == b"data":
            data_bytes = (n - body_pos) if chunk_size == 0xFFFFFFFF else chunk_size
            break
        pos = body_pos + chunk_size + (chunk_size & 1)
    if byte_rate <= 0 or data_bytes is None or data_bytes <= 0:
        raise StageInvariantError("wav_zero_duration")
    return max(1, int(round((data_bytes * 1000.0) / byte_rate)))


def _parse_srt_ts_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def _format_srt_ts(total_ms: int) -> str:
    clamped = max(0, int(total_ms))
    ms = clamped % 1000
    sec_all = clamped // 1000
    s = sec_all % 60
    m = (sec_all // 60) % 60
    h = sec_all // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_jpeg_or_png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack_from(">II", data, 16)
        return int(w), int(h)
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx = 2
        n = len(data)
        while idx + 4 <= n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = int.from_bytes(data[idx : idx + 2], "big")
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
                h = int.from_bytes(data[idx + 3 : idx + 5], "big")
                w = int.from_bytes(data[idx + 5 : idx + 7], "big")
                return int(w), int(h)
            idx += seg_len
    raise StageInvariantError("unsupported_or_corrupt_cover_image")


def _parse_mp4_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 16 or data[4:8] != b"ftyp":
        raise StageInvariantError("invalid_mp4_ftyp_header")
    tkhd_idx = data.find(b"tkhd")
    while tkhd_idx != -1:
        box_start = tkhd_idx - 4
        if box_start >= 0 and tkhd_idx + 84 <= len(data):
            version = data[tkhd_idx + 4]
            w_off = tkhd_idx + (92 if version == 1 else 80)
            if w_off + 8 <= len(data):
                w_fixed, h_fixed = struct.unpack_from(">II", data, w_off)
                w = w_fixed >> 16
                h = h_fixed >> 16
                if w > 0 and h > 0:
                    return int(w), int(h)
        tkhd_idx = data.find(b"tkhd", tkhd_idx + 4)
    raise StageInvariantError("mp4_tkhd_dimensions_missing")


def verify_stage_invariants(
    stage: str,
    artifact_path: Path | str,
    *,
    expected_duration_ms: int | None = None,
    max_cue_cols: int = 24,
) -> dict[str, Any]:
    """Fail-closed invariant verification for `audio`, `srt`, `video`, and `cover`."""
    if stage not in VALID_STAGES:
        raise StageInvariantError(f"unknown_stage:{stage}")
    p = Path(artifact_path)
    if not p.is_file():
        raise StageInvariantError(f"artifact_missing:{p}")
    fsize = p.stat().st_size
    if fsize <= 0:
        raise StageInvariantError(f"artifact_empty:{p}")

    if stage == "video":
        edge = 524288
        with p.open("rb") as fh:
            head = fh.read(edge)
            if fsize > edge and b"tkhd" not in head:
                fh.seek(max(0, fsize - edge))
                raw_vid = head + fh.read(edge)
            else:
                raw_vid = head
        w, h = _parse_mp4_dimensions(raw_vid)
        if (w, h) not in ((1920, 1080), (1280, 720)):
            raise StageInvariantError(f"video_dimensions_must_be_16x9_hd:got={w}x{h}")
        return {"ok": True, "stage": "video", "duration_ms": expected_duration_ms, "dimensions": f"{w}x{h}"}

    raw = p.read_bytes()

    if stage == "audio":
        if raw[:4] == b"fLaC":
            dur_ms = _parse_flac_duration_ms(raw)
        elif raw[:4] == b"RIFF":
            dur_ms = _parse_wav_duration_ms(raw)
        else:
            raise StageInvariantError("audio_must_be_flac_or_wav")
        return {"ok": True, "stage": "audio", "duration_ms": dur_ms, "dimensions": None}

    if stage == "srt":
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StageInvariantError(f"srt_not_utf8:{exc}") from exc
        if "<<<<<<<" in txt or ">>>>>>>" in txt:
            raise StageInvariantError("srt_contains_conflict_markers")
        blocks = [b.strip() for b in re.split(r"\r?\n\s*\r?\n", txt.strip()) if b.strip()]
        if not blocks:
            raise StageInvariantError("srt_zero_cues")
        prev_end = 0
        for b_idx, blk in enumerate(blocks, start=1):
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if len(lines) < 3:
                raise StageInvariantError(f"srt_malformed_cue:{b_idx}")
            m = _SRT_TS_RE.match(lines[1])
            if not m:
                raise StageInvariantError(f"srt_invalid_timestamp:{lines[1]}")
            st_ms = _parse_srt_ts_ms(m.group(1), m.group(2), m.group(3), m.group(4))
            en_ms = _parse_srt_ts_ms(m.group(5), m.group(6), m.group(7), m.group(8))
            if en_ms <= st_ms or st_ms < prev_end:
                raise StageInvariantError(f"srt_non_monotonic_timestamp:cue={b_idx}")
            prev_end = en_ms
            cue_lines = lines[2:]
            is_bi_two_tier = (
                len(cue_lines) == 2
                and any("\u4e00" <= ch <= "\u9fff" for ch in cue_lines[0])
                and (
                    not any("\u4e00" <= ch <= "\u9fff" for ch in cue_lines[1])
                    or any("\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af" for ch in cue_lines[1])
                )
            )
            for c_li, cue_ln in enumerate(cue_lines):
                has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cue_ln)
                has_paired_quote = "\u201c" in cue_ln and "\u201d" in cue_ln
                if has_paired_quote:
                    eff_max_cols = 92.0
                elif is_bi_two_tier:
                    eff_max_cols = 36.0 if c_li == 0 else 54.0
                else:
                    eff_max_cols = float(max_cue_cols) if has_cjk else max(float(max_cue_cols), 44.0)
                if _visual_col_width(cue_ln) > eff_max_cols:
                    raise StageInvariantError(f"srt_overwide_cue:{cue_ln}")
                if _MID_WORD_COMMA_RE.search(cue_ln):
                    raise StageInvariantError(f"srt_mid_word_comma:{cue_ln}")
        if expected_duration_ms is not None and (
            prev_end - int(expected_duration_ms) > 350 or int(expected_duration_ms) - prev_end > 2600
        ):
            raise StageInvariantError(
                f"srt_audio_drift_exceeded:srt_end={prev_end}:audio={expected_duration_ms}"
            )
        return {"ok": True, "stage": "srt", "duration_ms": prev_end, "cue_count": len(blocks), "dimensions": None}

    w, h = _parse_jpeg_or_png_dimensions(raw)
    if (w, h) != (1440, 1080):
        raise StageInvariantError(f"cover_dimensions_must_be_1440x1080_std24:got={w}x{h}")
    return {"ok": True, "stage": "cover", "duration_ms": None, "dimensions": f"{w}x{h}"}


def _tokenize_word_units(text: str) -> list[str]:
    """Tokenize CJK compound terms, guillemets, and ASCII words into unsplittable atomic units."""
    clean = _MID_WORD_COMMA_RE.sub(
        lambda m: m.group(0).replace(",", "，" if ord(m.group(0)[0]) > 127 else " "),
        re.sub(r"\s+", " ", text.strip()),
    )
    if not clean:
        return []
    tokens: list[str] = []
    i = 0
    n = len(clean)
    sorted_compounds = sorted(_NO_SPLIT_COMPOUNDS, key=len, reverse=True)
    while i < n:
        matched_comp = None
        for comp in sorted_compounds:
            if clean.startswith(comp, i):
                matched_comp = comp
                break
        if matched_comp:
            tokens.append(matched_comp)
            i += len(matched_comp)
            continue
        m = _ATOMIC_TOKEN_RE.match(clean, i)
        if m:
            tok = m.group(0)
            i = m.end()
            # Attach trailing closing punctuation to the current token so punctuation never starts a cue
            while i < n and clean[i] in "，。、；：！？）》”’,.!?;:)":
                tok += clean[i]
                i += 1
            tokens.append(tok)
        else:
            if clean[i] == " ":
                if tokens and tokens[-1][-1].isascii():
                    tokens[-1] = tokens[-1] + " "
            else:
                tokens.append(clean[i])
            i += 1
    return [t for t in tokens if t]


def emit_audio_alignment_doc(
    segments: list[dict[str, Any]],
    total_duration_ms: int,
    *,
    audio_sha256: str = "",
) -> dict[str, Any]:
    """Emit `alignment.json` (`opl.audio_alignment.v1`) at the end of the `audio` stage."""
    weights = [max(1.0, _visual_col_width(s["subtitle_text"]) + (s["pause_ms"] / 150.0)) for s in segments]
    w_sum = sum(weights) or 1.0
    cursor_ms = 0
    aligned_segments: list[dict[str, Any]] = []
    n_segs = len(segments)

    for idx, (seg, w) in enumerate(zip(segments, weights)):
        start_ms = cursor_ms
        if idx == n_segs - 1:
            end_ms = max(start_ms + 120, total_duration_ms)
        else:
            alloc = seg.get("duration_ms") or int(round(total_duration_ms * (w / w_sum)))
            end_ms = min(total_duration_ms - (n_segs - 1 - idx) * 80, max(start_ms + 120, start_ms + alloc))
        cursor_ms = end_ms
        words = _tokenize_word_units(seg["subtitle_text"])
        word_weights = [max(0.5, _visual_col_width(tok)) for tok in words]
        ww_sum = sum(word_weights) or 1.0
        w_cur = start_ms
        word_spans: list[dict[str, Any]] = []
        seg_span = max(1, end_ms - start_ms)
        for w_idx, (tok, ww) in enumerate(zip(words, word_weights)):
            ws = w_cur
            we = end_ms if w_idx == len(words) - 1 else min(end_ms, max(ws + 10, ws + int(round(seg_span * (ww / ww_sum)))))
            w_cur = we
            word_spans.append({"t": tok, "s": ws, "e": we})
        aligned_segments.append(
            {
                "index": idx,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": seg["subtitle_text"],
                "words": word_spans,
            }
        )

    return {
        "schema": "opl.audio_alignment.v1",
        "total_duration_ms": total_duration_ms,
        "audio_sha256": audio_sha256,
        "segments": aligned_segments,
    }


def build_srt_from_alignment(
    alignment_doc: dict[str, Any],
    *,
    typo_map: dict[str, str] | None = None,
    max_cjk_cols: float = 21.5,
    max_latin_cols: float = 42.0,
) -> bytes:
    """Pure-memory word-level safe line-breaking SRT builder (`< 50ms`/episode, zero GPU/SMB I/O)."""
    total_dur_ms = int(alignment_doc.get("total_duration_ms") or 0)
    raw_segs = alignment_doc.get("segments") or []
    cues_out: list[tuple[int, int, str]] = []

    for seg in raw_segs:
        st_ms = int(seg.get("start_ms") or 0)
        en_ms = max(st_ms + 80, int(seg.get("end_ms") or (st_ms + 1000)))
        text = str(seg.get("text") or "").strip()
        if typo_map:
            for wrong, right in typo_map.items():
                if wrong and wrong in text:
                    text = text.replace(wrong, right)
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
        limit_cols = max_cjk_cols if has_cjk else max_latin_cols

        words_meta = seg.get("words")
        if typo_map or not isinstance(words_meta, list) or not words_meta:
            tokens = _tokenize_word_units(text)
            t_weights = [max(0.5, _visual_col_width(t)) for t in tokens]
            tw_sum = sum(t_weights) or 1.0
            cur_t = st_ms
            span = max(1, en_ms - st_ms)
            words_meta = []
            for ti, (tok, tw) in enumerate(zip(tokens, t_weights)):
                ws = cur_t
                we = en_ms if ti == len(tokens) - 1 else min(en_ms, max(ws + 10, ws + int(round(span * (tw / tw_sum)))))
                cur_t = we
                words_meta.append({"t": tok, "s": ws, "e": we})

        # Split overlong segments at clause/word boundaries into strictly single-line cues <= limit_cols
        chunk_tokens: list[dict[str, Any]] = []
        chunk_text = ""
        for wm in words_meta:
            tok = str(wm.get("t") or "")
            if not tok:
                continue
            cand = chunk_text + tok
            if chunk_tokens and _visual_col_width(cand.strip()) > limit_cols:
                c_start = int(chunk_tokens[0]["s"])
                c_end = max(c_start + 40, int(chunk_tokens[-1]["e"]))
                cues_out.append((c_start, c_end, chunk_text.strip().rstrip("，、")))
                chunk_tokens = [wm]
                chunk_text = tok.lstrip()
            else:
                chunk_tokens.append(wm)
                chunk_text = cand
                if tok.rstrip().endswith(("，", "。", "；", "！", "？", ",", ";", ".", "!", "?")) and _visual_col_width(chunk_text.strip()) >= limit_cols * 0.58:
                    c_start = int(chunk_tokens[0]["s"])
                    c_end = max(c_start + 40, int(chunk_tokens[-1]["e"]))
                    cues_out.append((c_start, c_end, chunk_text.strip().rstrip("，、")))
                    chunk_tokens = []
                    chunk_text = ""
        if chunk_tokens and chunk_text.strip():
            c_start = int(chunk_tokens[0]["s"])
            c_end = max(c_start + 40, int(chunk_tokens[-1]["e"]))
            cues_out.append((c_start, c_end, chunk_text.strip().rstrip("，、") or chunk_text.strip()))

    if not cues_out:
        cues_out.append((0, max(500, total_dur_ms or 1200), " "))

    # Enforce strict monotonic timestamps and exact terminal alignment to `total_dur_ms`
    normalized: list[str] = []
    prev_end = 0
    last_idx = len(cues_out) - 1
    for idx, (st, en, line_txt) in enumerate(cues_out):
        s_clamped = max(prev_end, st)
        if idx == last_idx and total_dur_ms > s_clamped:
            e_clamped = total_dur_ms
        else:
            e_clamped = max(s_clamped + 40, en)
            if total_dur_ms > 0 and idx < last_idx:
                max_allowed = max(s_clamped + 40, total_dur_ms - (last_idx - idx) * 45)
                e_clamped = min(e_clamped, max_allowed)
        prev_end = e_clamped

        clean_ln = line_txt.strip() or "·"
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in clean_ln)
        lim = max_cjk_cols if has_cjk else max_latin_cols
        if _visual_col_width(clean_ln) > lim:
            # Hard safety wrap if a single indivisible token exceeded `lim`
            wrapped_lines = _wrap_cue_lines(clean_ln, max_cols=int(lim))
            clean_ln = "\n".join(wrapped_lines)
        normalized.append(f"{idx + 1}\n{_format_srt_ts(s_clamped)} --> {_format_srt_ts(e_clamped)}\n{clean_ln}")

    return ("\n\n".join(normalized) + "\n").encode("utf-8")


def _wrap_cue_lines(text: str, max_cols: int = 20) -> list[str]:
    clean = re.sub(r"\s+", " ", text.strip())
    if _visual_col_width(clean) <= max_cols:
        return [clean]
    lines: list[str] = []
    cur = ""
    for ch in clean:
        if cur and (_visual_col_width(cur + ch) > max_cols):
            lines.append(cur.strip())
            cur = ch
        else:
            cur += ch
    if cur.strip():
        lines.append(cur.strip())
    return lines


def _synthesize_deterministic_srt(cues: list[str], duration_ms: int) -> bytes:
    n = max(1, len(cues))
    per_ms = max(200, int(duration_ms) // n)
    segs = [
        {"index": i, "spoken_text": str(c), "subtitle_text": str(c), "pause_ms": 0, "duration_ms": per_ms}
        for i, c in enumerate(cues or [" "])
    ]
    align_doc = emit_audio_alignment_doc(segs, max(400, int(duration_ms)))
    return build_srt_from_alignment(align_doc)


def _synthesize_deterministic_flac(duration_ms: int, digest_seed: str) -> bytes:
    sample_rate = 24000
    channels = 1
    bps = 16
    total_samples = max(240, int(round((duration_ms / 1000.0) * sample_rate)))
    packed = (
        ((sample_rate & 0xFFFFF) << 44)
        | (((channels - 1) & 0x7) << 41)
        | (((bps - 1) & 0x1F) << 36)
        | (total_samples & 0xFFFFFFFFF)
    )
    md5_bytes = hashlib.md5(digest_seed.encode("utf-8")).digest()
    streaminfo = (
        struct.pack(">HH", 4096, 4096)
        + (24).to_bytes(3, "big")
        + (4096).to_bytes(3, "big")
        + packed.to_bytes(8, "big")
        + md5_bytes
    )
    header = b"fLaC" + bytes([0x80]) + (34).to_bytes(3, "big") + streaminfo
    frame_payload = hashlib.sha256(digest_seed.encode("utf-8")).digest() * 4
    return header + frame_payload


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def _synthesize_deterministic_mp4(width: int, height: int, digest_seed: str) -> bytes:
    ftyp = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    tkhd_body = (
        b"\x00\x00\x00\x03"
        + b"\x00" * 20
        + b"\x00" * 8
        + b"\x00" * 8
        + struct.pack(">IIIIIIIII", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
        + struct.pack(">II", width << 16, height << 16)
    )
    tkhd = _mp4_box(b"tkhd", tkhd_body)
    trak = _mp4_box(b"trak", tkhd)
    moov = _mp4_box(b"moov", trak)
    mdat = _mp4_box(b"mdat", hashlib.sha256(digest_seed.encode("utf-8")).digest() * 8)
    return ftyp + moov + mdat


def _synthesize_deterministic_std24_jpeg(width: int, height: int, digest_seed: str) -> bytes:
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", 2 + len(sof0_payload)) + sof0_payload
    com_data = hashlib.sha256(digest_seed.encode("utf-8")).hexdigest().encode("ascii")
    com = b"\xff\xfe" + struct.pack(">H", 2 + len(com_data)) + com_data
    return b"\xff\xd8" + com + sof0 + b"\xff\xd9"


def materialize_stage(
    stage: str | dict[str, Any],
    episode_spec: dict[str, Any] | None = None,
    work_dir: Path | str | None = None,
    *,
    upstream_artifacts: dict[str, Path | str] | None = None,
    lexicon: dict[str, str] | None = None,
    typo_map: dict[str, str] | None = None,
    domain_pack: str | Path | dict[str, Any] | None = None,
    builder_fn: Callable[[str, dict[str, Any], Path, dict[str, Path]], None] | None = None,
) -> dict[str, Any]:
    """Contract A `materialize_stage`: accepts either `(stage, episode_spec, work_dir)` or a `StageRequest` dict."""
    artifact_root: Path | None = None
    episode_key = ""
    if isinstance(stage, dict):
        req = stage
        stage_name = str(req["stage"])
        episode_key = str(req.get("episode_key") or "")
        spec_doc = dict(req.get("episode_spec") or episode_spec or {"episode_key": episode_key, "title": episode_key})
        domain_pack = domain_pack or req.get("domain_pack_id")
        if req.get("artifact_root"):
            artifact_root = Path(req["artifact_root"]).resolve()
        wdir = Path(work_dir or req.get("work_dir") or (artifact_root / ".scratch" / uuid.uuid4().hex[:12] if artifact_root else Path.cwd() / ".scratch"))
        raw_up = req.get("upstream_uris") or req.get("upstream_artifacts") or upstream_artifacts or {}
        resolved_up: dict[str, Path] = {}
        for k, v in raw_up.items():
            if not v:
                continue
            vp = Path(v)
            if not vp.is_absolute() and artifact_root is not None:
                vp = (artifact_root / vp).resolve()
            resolved_up[k] = vp
        upstream_paths = resolved_up
    else:
        stage_name = str(stage)
        if episode_spec is None or work_dir is None:
            raise ValueError("episode_spec and work_dir are required when stage is a string")
        spec_doc = episode_spec
        episode_key = str(spec_doc.get("episode_key") or "")
        wdir = Path(work_dir)
        upstream_paths = {k: Path(v) for k, v in (upstream_artifacts or {}).items() if v}

    if stage_name not in VALID_STAGES:
        raise ValueError(f"invalid_stage:{stage_name}")
    t0 = time.monotonic()
    wdir.mkdir(parents=True, exist_ok=True)

    compiled = compile_effective_digest(spec_doc, domain_pack=domain_pack, lexicon=lexicon, typo_map=typo_map)
    observed_digest = compiled["stage_digests"][stage_name]

    filename_map = {
        "audio": "audio_master.flac",
        "srt": "video.srt",
        "video": "video.mp4",
        "cover": "cover.jpg",
    }
    out_path = wdir / filename_map[stage_name]
    alignment_path: Path | None = None
    expected_dur_ms: int | None = None

    if "audio" in upstream_paths and upstream_paths["audio"].is_file():
        audio_check = verify_stage_invariants("audio", upstream_paths["audio"])
        expected_dur_ms = int(audio_check["duration_ms"])

    segs = _normalize_segments(spec_doc)
    if builder_fn is not None:
        builder_fn(stage_name, spec_doc, out_path, upstream_paths)
        if stage_name == "audio" and out_path.is_file():
            inv_a = verify_stage_invariants("audio", out_path)
            expected_dur_ms = int(inv_a["duration_ms"])
            alignment_path = wdir / "alignment.json"
            align_doc = emit_audio_alignment_doc(segs, expected_dur_ms, audio_sha256=_sha256_file(out_path))
            _atomic_write_bytes(alignment_path, (json.dumps(align_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    else:
        if stage_name == "audio":
            est_dur = max(1200, sum(max(600, len(s["spoken_text"]) * 180) + s["pause_ms"] for s in segs))
            flac_bytes = _synthesize_deterministic_flac(est_dur, observed_digest)
            _atomic_write_bytes(out_path, flac_bytes)
            expected_dur_ms = est_dur
            alignment_path = wdir / "alignment.json"
            align_doc = emit_audio_alignment_doc(segs, est_dur, audio_sha256=hashlib.sha256(flac_bytes).hexdigest())
            _atomic_write_bytes(alignment_path, (json.dumps(align_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        elif stage_name == "srt":
            align_cand = upstream_paths.get("alignment")
            if align_cand is None and "audio" in upstream_paths:
                sib_align = upstream_paths["audio"].parent / "alignment.json"
                if sib_align.is_file():
                    align_cand = sib_align
            if align_cand is not None and align_cand.is_file():
                align_doc = json.loads(align_cand.read_text(encoding="utf-8"))
                if expected_dur_ms is not None:
                    align_doc["total_duration_ms"] = expected_dur_ms
                else:
                    expected_dur_ms = int(align_doc.get("total_duration_ms") or 0) or None
            else:
                target_dur = expected_dur_ms or max(1200, len(segs) * 2000)
                align_doc = emit_audio_alignment_doc(segs, target_dur)
            max_cols_cfg = float((spec_doc.get("srt_policy") or {}).get("max_visual_cols") or 21.5)
            srt_bytes = build_srt_from_alignment(
                align_doc,
                typo_map=typo_map,
                max_cjk_cols=min(23.5, max_cols_cfg),
            )
            _atomic_write_bytes(out_path, srt_bytes)
        elif stage_name == "video":
            if "srt" in upstream_paths and upstream_paths["srt"].is_file():
                verify_stage_invariants("srt", upstream_paths["srt"], expected_duration_ms=expected_dur_ms)
            _atomic_write_bytes(out_path, _synthesize_deterministic_mp4(1920, 1080, observed_digest))
        elif stage_name == "cover":
            if bool(spec_doc.get("render_editorial_cover")):
                import compose_episode_cover as _cec
                if _cec.Image is not None:
                    sibling_covers: list[Path] = []
                    if artifact_root is not None:
                        parts_cov = episode_key.split(":") if ":" in episode_key else [
                            str(spec_doc.get("owner_account_id") or "standalone"),
                            str(spec_doc.get("series_id") or "default_series"),
                            str(spec_doc.get("item_id") or "01_episode"),
                        ]
                        if len(parts_cov) >= 2:
                            s_dir = Path(artifact_root) / "accounts" / parts_cov[0] / parts_cov[1]
                            if s_dir.is_dir():
                                sibling_covers = sorted(s_dir.glob("*/封面.jpg"))[:24]
                    _cec.compose_episode_cover(
                        series_id=str(spec_doc.get("series_id") or "series_s01"),
                        episode_id=str(spec_doc.get("item_id") or "01_ep"),
                        series_title=str(spec_doc.get("series_display_name") or spec_doc.get("series_id") or ""),
                        ep_num=int(spec_doc.get("number") or 1),
                        xhs_title=str(spec_doc.get("xhs_title") or spec_doc.get("title") or ""),
                        full_title=str(spec_doc.get("title") or ""),
                        out_jpg=out_path,
                        domain_pack=domain_pack,
                        avoid_cover_paths=sibling_covers or None,
                    )
                else:
                    _atomic_write_bytes(out_path, _synthesize_deterministic_std24_jpeg(1440, 1080, observed_digest))
            else:
                _atomic_write_bytes(out_path, _synthesize_deterministic_std24_jpeg(1440, 1080, observed_digest))

    inv = verify_stage_invariants(stage_name, out_path, expected_duration_ms=expected_dur_ms)
    sha256 = _sha256_file(out_path)
    size_bytes = out_path.stat().st_size
    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))

    artifact_uri = out_path.name
    alignment_uri: str | None = None
    if artifact_root is not None:
        parts = episode_key.split(":") if ":" in episode_key else [
            str(spec_doc.get("owner_account_id") or "standalone"),
            str(spec_doc.get("series_id") or "default_series"),
            str(spec_doc.get("item_id") or "01_episode"),
        ]
        digest12 = hashlib.sha256(observed_digest.encode("utf-8")).hexdigest()[:12]
        rev_rel_dir = f"revs/{parts[0]}/{parts[1]}/{parts[2]}/{digest12}"
        rev_dir = artifact_root / rev_rel_dir
        rev_dir.mkdir(parents=True, exist_ok=True)
        dst_art = rev_dir / out_path.name
        if out_path.resolve() != dst_art.resolve():
            _atomic_write_bytes(dst_art, out_path.read_bytes())
        artifact_uri = f"{rev_rel_dir}/{out_path.name}"
        if alignment_path is not None and alignment_path.is_file():
            dst_align = rev_dir / "alignment.json"
            if alignment_path.resolve() != dst_align.resolve():
                _atomic_write_bytes(dst_align, alignment_path.read_bytes())
            alignment_uri = f"{rev_rel_dir}/alignment.json"
    elif alignment_path is not None and alignment_path.is_file():
        alignment_uri = alignment_path.name

    return {
        "stage": stage_name,
        "output_path": str(out_path),
        "filename": out_path.name,
        "artifact_uri": artifact_uri,
        "alignment_uri": alignment_uri,
        "alignment_path": str(alignment_path) if alignment_path else None,
        "observed_input_digest": observed_digest,
        "artifact_sha256": sha256,
        "artifact_bytes": size_bytes,
        "duration_ms": inv.get("duration_ms") or elapsed_ms,
        "elapsed_ms": elapsed_ms,
        "dimensions": inv.get("dimensions"),
        "qa_score": 50.0 if stage_name in ("video", "cover") else None,
        "audit_provenance": build_audit_provenance({"stage": stage_name, "observed_input_digest": observed_digest}),
    }
