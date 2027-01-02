#!/usr/bin/env python3
"""V3 Early Cutoff pure stage primitives and Contract A implementation."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import compliance_pack_loader as _cpl  # noqa: E402
import domain_pack as _dp  # noqa: E402
from workbench_core.node_config import get_setting as _v4_cfg_get  # noqa: E402

VALID_STAGES = ("audio", "srt", "video", "cover")
EDITION_STD = "2.5"
ENGINE_CONTRACT_VER = "autocast-contract-a/v1.2"
RULE195_VALIDATOR_VER = "rule195-validator/v1"
_RULE195_TTL_SEC = 5.0

_SRT_TS_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$")
_MID_WORD_COMMA_RE = re.compile(r"[\u4e00-\u9fff],[A-Za-z0-9\u4e00-\u9fff]|[A-Za-z]+,[A-Za-z]+")
_ANNOTATION_STRIP_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
_AUDIT_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?\n]+")
_ATOMIC_TOKEN_RE = re.compile(r"《[^》]{1,12}》|“[^”]{1,10}”|[A-Za-z0-9][A-Za-z0-9._+/-]*|[\u4e00-\u9fff]")
_DEFAULT_PROHIBITED_TERMS = ("包治百病", "100%根治", "祖传秘方包好")
_NO_SPLIT_COMPOUNDS = (
    "为什么", "为何", "如何", "怎么", "背后", "人类学", "中世纪", "博物馆", "地中海", "青铜器",
    "印欧语", "黑匣子", "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经",
    "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松", "甘油三酯", "肿瘤标志物",
    "特应性皮炎", "强直性脊柱炎", "静脉曲张", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇",
    "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜", "脂肪肝",
    "转氨酶", "胆红素", "胆结石", "胰腺炎", "围绝经", "更年期", "颈椎病", "前列腺", "肾结石",
    "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼", "干眼症", "耳石症", "偏头痛", "胰岛素",
    "维生素D", "免疫球蛋白", "抗组胺药", "骨盆韧带",
)
_SORTED_COMPOUNDS = tuple(sorted(_NO_SPLIT_COMPOUNDS, key=len, reverse=True))

_CACHE_LOCK = threading.Lock()
_PACK_FILE_CACHE: dict[str, tuple[int, int, tuple[int, ...], str, str, dict[str, Any]]] = {}
_PACK_DISC_CACHE: dict[tuple[str, str], tuple[float, tuple[int, int] | None, tuple[Path | None, str, str, dict[str, Any]]]] = {}
_AUDIT_PLAN_CACHE: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
_DOMAIN_PACK_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}


class StageInvariantError(ValueError):
    """Raised when a materialized stage artifact violates V3 invariants."""


def _canonical_sha256(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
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
        tmp.unlink(missing_ok=True)


def _visual_col_width(text: str) -> float:
    return sum(1.0 if ord(ch) > 127 else 0.55 for ch in text.strip())


def _strip_tts_annotations(s: str) -> str:
    return _ANNOTATION_STRIP_RE.sub(lambda m: m.group(1), s or "")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _normalize_segments(episode_spec: dict[str, Any]) -> list[dict[str, Any]]:
    raw = episode_spec.get("segments") or episode_spec.get("narration_segments") or episode_spec.get("beats") or episode_spec.get("shots") or []
    ep_lang = str(episode_spec.get("language") or "zh").strip().lower()
    ep_non_verb = bool(episode_spec.get("allow_non_verbatim_cues")) or ep_lang in ("yue", "zh-yue", "cantonese")
    out: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for idx, seg in enumerate(raw):
            if isinstance(seg, dict):
                spoken = str(seg.get("spoken_text") or seg.get("narration") or seg.get("text") or seg.get("line") or "").strip()
                spoken_c = _strip_tts_annotations(spoken).strip()
                sub_c = _strip_tts_annotations(str(seg.get("subtitle_text") or seg.get("caption") or seg.get("display_text") or spoken_c).strip()).strip()
                slang = str(seg.get("lang") or ep_lang).strip().lower()
                non_verb = ep_non_verb or bool(seg.get("allow_non_verbatim_cues")) or bool(seg.get("is_bilingual_translation")) or slang in ("yue", "zh-yue", "cantonese")
                if not non_verb and spoken_c and _has_cjk(spoken_c) == _has_cjk(sub_c) and (not sub_c or len(sub_c) < len(spoken_c) * 0.65):
                    subtitle = spoken_c
                else:
                    subtitle = sub_c or spoken_c
                item: dict[str, Any] = {"index": idx, "spoken_text": spoken, "subtitle_text": subtitle, "pause_ms": int(seg.get("pause_ms") or 180), "duration_ms": int(seg["duration_ms"]) if seg.get("duration_ms") else None}
                if ev_ref := str(seg.get("evidence_ref") or seg.get("evidenceRef") or "").strip():
                    item["evidence_ref"] = ev_ref
                out.append(item)
            elif isinstance(seg, str) and seg.strip():
                out.append({"index": idx, "spoken_text": seg.strip(), "subtitle_text": _strip_tts_annotations(seg.strip()), "pause_ms": 180, "duration_ms": None})
    if not out:
        fb = _strip_tts_annotations(str(episode_spec.get("script_text") or episode_spec.get("title") or episode_spec.get("item_id") or "episode").strip())
        out.append({"index": 0, "spoken_text": fb, "subtitle_text": fb, "pause_ms": 180, "duration_ms": None})
    return out


def _reset_rule195_caches_for_tests() -> None:
    with _CACHE_LOCK:
        for cache in (_PACK_FILE_CACHE, _PACK_DISC_CACHE, _AUDIT_PLAN_CACHE, _DOMAIN_PACK_CACHE):
            cache.clear()


def _re_flags(node: dict[str, Any]) -> int:
    return re.IGNORECASE if "i" in str(node.get("flags") or "").lower() else 0


def _read_rule195_file_cached(cand: Path) -> tuple[tuple[int, ...], str, str, dict[str, Any]] | None:
    try:
        st = cand.stat()
    except OSError:
        return None
    key = str(cand)
    with _CACHE_LOCK:
        hit = _PACK_FILE_CACHE.get(key)
        if hit is not None and hit[:2] == (st.st_mtime_ns, st.st_size):
            return hit[2:]
    try:
        raw = cand.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    ver = str(doc.get("version") or "")
    vkey = tuple(int(x) for x in re.findall(r"\d+", ver)) or (0,)
    sha = hashlib.sha256(raw).hexdigest()
    with _CACHE_LOCK:
        if len(_PACK_FILE_CACHE) > 64:
            _PACK_FILE_CACHE.clear()
        _PACK_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, vkey, sha, ver, doc)
    return vkey, sha, ver, doc


def _discover_active_rule195_pack(domain_pack: dict[str, Any] | None = None) -> tuple[Path | None, str, str, dict[str, Any]]:
    now_m = time.monotonic()
    env_p = (_v4_cfg_get("rule195_pack_path") or _v4_cfg_get("compliance_pack_path") or "").strip()
    dp_comp = str((domain_pack or {}).get("resolved_compliance_pack_path") or (domain_pack or {}).get("compliance_pack_path") or "").strip()
    ck = (env_p, dp_comp)
    with _CACHE_LOCK:
        hit = _PACK_DISC_CACHE.get(ck)
    if hit is not None and now_m < hit[0]:
        cp = hit[2][0]
        if cp is None:
            return hit[2]
        try:
            st = cp.stat()
            if (st.st_mtime_ns, st.st_size) == hit[1]:
                return hit[2]
        except OSError:
            pass

    def _store(res: tuple[Path | None, str, str, dict[str, Any]], sig: tuple[int, int] | None) -> tuple[Path | None, str, str, dict[str, Any]]:
        with _CACHE_LOCK:
            if len(_PACK_DISC_CACHE) > 64:
                _PACK_DISC_CACHE.clear()
            _PACK_DISC_CACHE[ck] = (now_m + _RULE195_TTL_SEC, sig, res)
        return res

    if env_p and (ent := _read_rule195_file_cached(cp := Path(env_p).expanduser())) is not None:
        return _store((cp, ent[1], ent[2] or "custom", ent[3]), (cp.stat().st_mtime_ns, cp.stat().st_size))
    cands = [Path(dp_comp).expanduser()] if dp_comp else []
    if (ssot_p := _cpl.resolve_rule195_pack_path(None)) is not None:
        cands.append(ssot_p)
    seen, scored = set(), []
    for cand in cands:
        if not cand.is_file():
            continue
        k = str(cand.resolve()) if cand.exists() else str(cand)
        if k not in seen and (ent := _read_rule195_file_cached(cand)) is not None:
            seen.add(k)
            scored.append((ent[0], cand, ent[1], ent[2], ent[3]))
    if scored:
        _, bp, bsha, bver, bdoc = max(scored, key=lambda item: item[0])
        st = bp.stat()
        return _store((bp, bsha, bver, bdoc), (st.st_mtime_ns, st.st_size))
    _, fb_sha, fb_ver, fb_doc = _cpl.load_rule195_pack_with_meta(None)
    return _store((None, fb_sha, fb_ver, fb_doc), None)


def _get_compiled_rule195_audit_plan(pack_doc: dict[str, Any], extra_terms: tuple[str, ...], *, cache_tag: str = "") -> dict[str, Any]:
    ck = (cache_tag or (_canonical_sha256(pack_doc) if pack_doc else "empty"), extra_terms)
    with _CACHE_LOCK:
        if (hit := _AUDIT_PLAN_CACHE.get(ck)) is not None:
            return hit
    terms = list(extra_terms)
    for k in ("hard_prohibited_terms", "prohibited_terms"):
        if isinstance(raw_t := pack_doc.get(k), list):
            terms.extend(str(x) for x in raw_t if str(x).strip())
    r195 = pack_doc.get("shared_rule195_rules")
    if not terms and not isinstance(r195, dict):
        terms.extend(_DEFAULT_PROHIBITED_TERMS)
    rx = lambda node: re.compile(str(node["pattern"]), _re_flags(node)) if isinstance(node, dict) and node.get("pattern") else None
    r195d = r195 if isinstance(r195, dict) else {}
    sup = r195d.get("medical_superlative") if isinstance(r195d.get("medical_superlative"), dict) else {}
    med = pack_doc.get("medical_science_rules") if isinstance(pack_doc.get("medical_science_rules"), dict) else {}
    gg = med.get("guideline_context_guard")
    plan = {
        "terms": tuple(dict.fromkeys(t for t in terms if t)),
        "visual_surface_re": rx(r195d.get("visual_surface_rule")),
        "inhalant_re": rx(r195d.get("inhalant_slang")),
        "ctrl_re": rx(r195d.get("controlled_substance")),
        "rec_re": rx(r195d.get("recreational_abuse")),
        "sup_re": rx(sup),
        "pre_re": re.compile(str(sup.get("debunk_prefix_pattern") or "^$")),
        "suf_re": re.compile(str(sup.get("debunk_suffix_pattern") or "^$")),
        "direct_res": tuple(p for dr in (r195d.get("direct_rules") or ()) if (p := rx(dr)) is not None),
        "med_non_subtitle_rules": tuple(
            (str(mr.get("code") or "medical_science_violation"), re.compile(str(mr["pattern"]), _re_flags(mr)), int(mr["capture_group"]) if mr.get("capture_group") is not None else None)
            for mr in (med.get("non_subtitle_rules") or ()) if isinstance(mr, dict) and mr.get("pattern")
        ),
        "med_all_surface_rules": tuple(
            (str(ma.get("code") or "medical_science_violation"), re.compile(str(ma["pattern"]), _re_flags(ma)))
            for ma in (med.get("all_surface_rules") or ()) if isinstance(ma, dict) and ma.get("pattern")
        ),
        "med_guideline_guard": (str(gg.get("code") or "mismatched_clinical_guideline_citation"), str(gg["citation_term"]), re.compile(str(gg["required_context_pattern"])))
        if isinstance(gg, dict) and gg.get("citation_term") and gg.get("required_context_pattern") else None,
    }
    with _CACHE_LOCK:
        if len(_AUDIT_PLAN_CACHE) > 64:
            _AUDIT_PLAN_CACHE.clear()
        _AUDIT_PLAN_CACHE[ck] = plan
    return plan


def _normalize_compliance_profile(profile: str | None) -> str:
    raw = str(profile or "").strip().lower()
    if raw in ("off", "none", "false", "0"):
        return "off"
    return "medical-science" if raw in ("medical", "medical-science", "medical-popular-science", "clinical", "clinical-peer", "rule195") else "general"


def _audit_rule195_pack_violations(
    text: str, pack_doc: dict[str, Any], extra_terms: tuple[str, ...] = (), *,
    cache_tag: str = "", compliance_profile: str = "general", is_subtitle_surface: bool = False, context_hint: str = "",
) -> list[str]:
    eff_prof = _normalize_compliance_profile(compliance_profile)
    cleaned = _strip_tts_annotations(str(text or ""))
    if eff_prof == "off" or not cleaned.strip():
        return []
    plan = _get_compiled_rule195_audit_plan(pack_doc, extra_terms, cache_tag=cache_tag)
    hits: list[str] = []
    seen: set[str] = set()
    add = lambda tok: (seen.add(tok), hits.append(tok)) if tok and tok not in seen else None
    for term in plan["terms"]:
        if term in cleaned:
            add(term)
    if plan["inhalant_re"] is not None:
        for m in plan["inhalant_re"].finditer(cleaned):
            add(m.group(0))
    if plan["ctrl_re"] is not None and plan["rec_re"] is not None:
        for clause in _AUDIT_CLAUSE_SPLIT_RE.split(cleaned):
            if (cm := plan["ctrl_re"].search(clause)) and plan["rec_re"].search(clause):
                add(cm.group(0))
    if plan["sup_re"] is not None:
        for m in plan["sup_re"].finditer(cleaned):
            if not plan["pre_re"].search(cleaned[max(0, m.start() - 22):m.start()]) and not plan["suf_re"].search(cleaned[m.end():m.end() + 14]):
                add(m.group(0))
    for d_re in plan["direct_res"]:
        for m in d_re.finditer(cleaned):
            add(m.group(0))
    if eff_prof == "medical-science":
        if not is_subtitle_surface:
            for _code, m_re, cap_g in plan["med_non_subtitle_rules"]:
                for m in m_re.finditer(cleaned):
                    add(m.group(cap_g) if (cap_g is not None and cap_g <= (m.lastindex or 0) and m.group(cap_g)) else m.group(0))
        for _code, ma_re in plan["med_all_surface_rules"]:
            for m in ma_re.finditer(cleaned):
                add(m.group(0))
        if not is_subtitle_surface and (gg := plan["med_guideline_guard"]) is not None and gg[1] in cleaned:
            if not gg[2].search(f"{context_hint or ''}\n{cleaned}".replace(gg[1], "")):
                add(gg[1])
    return hits


def compute_compliance_digest(
    *, policy_sha256: str, title: str, xhs_title: str, evaluated_files_sha256: dict[str, str], validator_ver: str = RULE195_VALIDATOR_VER,
) -> str:
    payload = {"policy_sha256": str(policy_sha256 or ""), "validator_ver": str(validator_ver or RULE195_VALIDATOR_VER), "titles": {"title": str(title or ""), "xhs_title": str(xhs_title or "")}, "files": {str(k): str(v) for k, v in sorted((evaluated_files_sha256 or {}).items())}}
    return "v3:comp:" + _canonical_sha256(payload)[:32]


def _load_domain_pack_cached(pack_ref: str | Path | dict[str, Any] | None) -> dict[str, Any] | None:
    if not pack_ref or isinstance(pack_ref, dict):
        return _dp.load_domain_pack(pack_ref) if pack_ref else None
    now_m = time.monotonic()
    ck = (str(pack_ref), _v4_cfg_get("domain_pack", "").strip(), _v4_cfg_get("domain_pack_path", "").strip(), _v4_cfg_get("package_roots_json", "").strip())
    with _CACHE_LOCK:
        if (hit := _DOMAIN_PACK_CACHE.get(ck)) is not None and now_m < hit[0]:
            return hit[1]
    loaded = _dp.load_domain_pack(pack_ref)
    with _CACHE_LOCK:
        if len(_DOMAIN_PACK_CACHE) > 64:
            _DOMAIN_PACK_CACHE.clear()
        _DOMAIN_PACK_CACHE[ck] = (now_m + _RULE195_TTL_SEC, loaded)
    return loaded


def compile_effective_digest(
    episode_spec: dict[str, Any], stage: str | None = None, domain_pack: str | Path | dict[str, Any] | None = None, *,
    lexicon: dict[str, str] | None = None, typo_map: dict[str, str] | None = None,
    target_sub_engines: dict[str, str] | None = None, policy_sha256: str | None = None,
    evaluated_files_sha256: dict[str, str] | None = None,
) -> dict[str, Any]:
    raw_dp_ref = domain_pack or episode_spec.get("domain_pack_id") or None
    resolved_pack = _load_domain_pack_cached(raw_dp_ref) if raw_dp_ref else None
    raw_sub = target_sub_engines if target_sub_engines is not None else episode_spec.get("target_sub_engines")
    eff_sub = {str(k): str(v).strip() for k, v in raw_sub.items() if str(k).strip() and str(v).strip()} if isinstance(raw_sub, dict) else {}
    segments = _normalize_segments(episode_spec)
    full_spoken = "\n".join(s["spoken_text"] for s in segments)
    full_subtitle = "\n".join(s["subtitle_text"] for s in segments)

    matched_lex = [(t, str(lexicon[t])) for t in sorted((lexicon or {}).keys(), key=lambda k: (-len(k), k)) if t and t in full_spoken]
    eff_spoken = []
    for s in segments:
        txt = s["spoken_text"]
        for tok, repl in matched_lex:
            txt = txt.replace(tok, repl)
        eff_spoken.append({"index": s["index"], "spoken": txt, "pause_ms": s["pause_ms"]})

    vcfg = episode_spec.get("voice_profile") or {}
    def_voice = ((resolved_pack or {}).get("sound_palette") or {}).get("preferred_voice_profile") or "default_voice"
    audio_in: dict[str, Any] = {
        "voice": {"voice_id": str(vcfg.get("voice_id") or episode_spec.get("voice_id") or def_voice), "anchor_sha256": str(vcfg.get("anchor_sha256") or "anchor_v24"), "speed": round(float(vcfg.get("speed") or 1.0), 3), "vocative_rule": str(vcfg.get("vocative_rule") or "std25")},
        "segments": eff_spoken,
        "matched_lexicon": matched_lex,
        **({"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {}),
    }
    audio_digest = "v3:audio:" + _canonical_sha256(audio_in)[:32]

    matched_typos = [(w, str(typo_map[w])) for w in sorted((typo_map or {}).keys(), key=lambda k: (-len(k), k)) if w and w in full_subtitle]
    eff_cues = []
    for s in segments:
        sub = s["subtitle_text"]
        for w, r in matched_typos:
            sub = sub.replace(w, r)
        eff_cues.append(sub)
    ev_refs = [str(s.get("evidence_ref") or "") for s in segments]
    srt_in: dict[str, Any] = {
        "audio_digest": audio_digest, "cues": eff_cues, "matched_typos": matched_typos,
        "wrap_policy": {"max_visual_cols": int((episode_spec.get("srt_policy") or {}).get("max_visual_cols") or 22), "cjk_word_boundary_no_split": True, "no_mid_word_comma": True, "no_overwide_quote": True},
        **({"evidence_refs": ev_refs} if any(ev_refs) else {}),
        **({"subtitle_engine": eff_sub["subtitle_engine"]} if "subtitle_engine" in eff_sub else {}),
    }
    srt_digest = "v3:srt:" + _canonical_sha256(srt_in)[:32]

    eff_shots: list[dict[str, Any]] = []
    for idx, sh in enumerate(episode_spec.get("shots") or []):
        if not isinstance(sh, dict):
            continue
        so: dict[str, Any] = {"index": idx, "layout": str(sh.get("layout") or sh.get("template") or "papercut_stage"), "assets": sorted(str(a) for a in (sh.get("asset_sha256s") or sh.get("assets") or [])), "camera": str(sh.get("camera") or "parallax_25d"), "headline": str(sh.get("headline") or "")}
        if "upstream_primary_sha256" in sh or "source_kind" in sh:
            for k in ("composition_mode", "source_kind", "series_id", "item_id", "trim_start_sec", "trim_end_sec", "transition_card", "upstream_primary_sha256", "upstream_voice_engine", "upstream_stage_plugins"):
                if sh.get(k) is not None:
                    so[k] = sh[k]
        eff_shots.append(so)
    if not eff_shots:
        eff_shots.append({"index": 0, "layout": str(episode_spec.get("style_id") or "papercut_theatre"), "assets": sorted(str(a) for a in (episode_spec.get("curated_asset_ids") or [])), "camera": "parallax_25d", "headline": str(episode_spec.get("title") or "")})

    ed_std = str(episode_spec.get("edition_std") or "2.4")
    ep_raw = episode_spec.get("episode_raw") if isinstance(episode_spec.get("episode_raw"), dict) else {}
    raw_refs = episode_spec.get("references") or ep_raw.get("references")
    video_subs = {k: eff_sub[k] for k in ("asset_engine", "stage_engine", "subtitle_engine", "qa_engine") if k in eff_sub}
    video_in: dict[str, Any] = {"audio_digest": audio_digest, "srt_digest": srt_digest, "shots": eff_shots, "dimensions": "1920x1080", "edition_std": ed_std, **({"references": raw_refs} if isinstance(raw_refs, list) and raw_refs else {}), **({"sub_engines": video_subs} if video_subs else {})}
    video_digest = "v3:video:" + _canonical_sha256(video_in)[:32]

    ccfg = episode_spec.get("cover") or {}
    cover_payload = {"title": str(ccfg.get("title") or episode_spec.get("xhs_title") or episode_spec.get("title") or ""), "subtitle": str(ccfg.get("subtitle") or episode_spec.get("series_display_name") or ""), "badge": str(ccfg.get("badge") or episode_spec.get("tier") or "Std2.4"), "asset_sha256": str(ccfg.get("asset_sha256") or episode_spec.get("cover_asset_sha256") or "cover_v24"), "dimensions": "1440x1080", "aspect": "4:3", "edition_std": ed_std, **({"package_engine": eff_sub["package_engine"]} if "package_engine" in eff_sub else {})}
    cover_digest = "v3:cover:" + _canonical_sha256(cover_payload)[:32]

    eff_prof = _normalize_compliance_profile(str(episode_spec.get("compliance_profile") or "general"))
    title_hint = " ".join(str(x).strip() for x in (episode_spec.get("title"), episode_spec.get("xhs_title"), ep_raw.get("channels_title")) if isinstance(x, str) and x.strip())
    meta_parts = [str(episode_spec.get(f) or ep_raw.get(f)) for f in ("title", "xhs_title", "channels_title", "copy_text", "xhs_copy", "channels_copy", "pinned_comment") if isinstance(episode_spec.get(f) or ep_raw.get(f), str) and str(episode_spec.get(f) or ep_raw.get(f)).strip()]
    raw_tags = episode_spec.get("xhs_tags") or ep_raw.get("xhs_tags")
    if isinstance(raw_tags, (list, tuple)) and (tt := " ".join(str(t).strip() for t in raw_tags if str(t).strip())):
        meta_parts.append(tt)
    elif isinstance(raw_tags, str) and raw_tags.strip():
        meta_parts.append(raw_tags.strip())

    _, active_sha, active_rev, active_doc = _discover_active_rule195_pack(resolved_pack)
    explicit_terms = tuple(str(t) for t in (episode_spec.get("prohibited_terms") or ()) if str(t).strip())
    if not explicit_terms and not active_doc:
        explicit_terms = _DEFAULT_PROHIBITED_TERMS
    violations = list(dict.fromkeys([
        *_audit_rule195_pack_violations("\n".join(meta_parts), active_doc, extra_terms=explicit_terms, cache_tag=active_sha, compliance_profile=eff_prof, is_subtitle_surface=False, context_hint=title_hint),
        *_audit_rule195_pack_violations("\n".join(p for p in (full_subtitle, full_spoken) if p.strip()), active_doc, extra_terms=explicit_terms, cache_tag=active_sha, compliance_profile=eff_prof, is_subtitle_surface=True, context_hint=title_hint),
    ]))
    if eff_prof != "off" and (vis_re := _get_compiled_rule195_audit_plan(active_doc, explicit_terms, cache_tag=active_sha).get("visual_surface_re")) is not None:
        vis_cands = [str(x) for k in ("curated_asset_ids", "curated_props", "cover_cutout_ids") for x in ((episode_spec.get(k) or ep_raw.get(k)) if isinstance(episode_spec.get(k) or ep_raw.get(k), (list, tuple)) else ()) if str(x).strip()]
        cov_obj = episode_spec.get("cover") or ep_raw.get("cover")
        if isinstance(cov_obj, dict) and isinstance(cov_obj.get("curated_asset_ids"), (list, tuple)):
            vis_cands.extend(str(x) for x in cov_obj["curated_asset_ids"] if str(x).strip())
        vis_cands.extend(str(a).strip() for sh in (episode_spec.get("shots") or ep_raw.get("shots") or ()) if isinstance(sh, dict) for a in (sh.get("assets") or sh.get("props") or ()) if str(a).strip())
        for vc in vis_cands:
            if (mv := vis_re.search(vc)) and mv.group(0) not in violations:
                violations.append(mv.group(0))

    eff_policy_sha = str(policy_sha256 or episode_spec.get("policy_sha256") or active_sha)
    raw_ef = evaluated_files_sha256 if evaluated_files_sha256 is not None else episode_spec.get("evaluated_files_sha256")
    eff_ef = {str(k): str(v) for k, v in sorted(raw_ef.items())} if isinstance(raw_ef, dict) and raw_ef else {"virtual_copy_sha256": _canonical_sha256(str(episode_spec.get("copy_text") or "")), "virtual_subtitle_sha256": _canonical_sha256(full_subtitle)}
    stage_digests = {"audio": audio_digest, "srt": srt_digest, "video": video_digest, "cover": cover_digest}
    req_by_stage = {k: v for k, v in (
        ("audio", {"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {}),
        ("srt", {k: eff_sub[k] for k in ("voice_engine", "subtitle_engine") if k in eff_sub}),
        ("video", {**video_subs, **({"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {})}),
        ("cover", {"package_engine": eff_sub["package_engine"]} if "package_engine" in eff_sub else {}),
    ) if v}
    res: dict[str, Any] = {
        "engine_contract_ver": ENGINE_CONTRACT_VER, "stage_digests": stage_digests, "required_sub_engines_by_stage": req_by_stage,
        "matched_lexicon_count": len(matched_lex), "matched_typo_count": len(matched_typos), "compliance_ok": 0 if violations else 1,
        "compliance_digest": compute_compliance_digest(policy_sha256=eff_policy_sha, title=str(episode_spec.get("title") or ""), xhs_title=str(episode_spec.get("xhs_title") or ""), evaluated_files_sha256=eff_ef),
        "compliance_policy_sha256": eff_policy_sha, "compliance_policy_rev": active_rev, "compliance_violations": violations,
    }
    if stage is not None:
        if stage not in VALID_STAGES:
            raise ValueError(f"invalid_stage:{stage}")
        res["stage"], res["input_digest"] = stage, stage_digests[stage]
    return res


def build_audit_provenance(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    this_file = Path(__file__).resolve()
    payload: dict[str, Any] = {"provenance_role": "audit_provenance_readonly", "recompute_trigger": False, "engine_contract_ver": ENGINE_CONTRACT_VER, "stage_primitives_sha256": _sha256_file(this_file) if this_file.is_file() else "", "edition_std": EDITION_STD}
    if extra:
        payload.update({k: v for k, v in extra.items() if k not in ("provenance_role", "recompute_trigger")})
    return payload


def _parse_flac_duration_ms(data: bytes) -> int:
    if len(data) < 42 or data[:4] != b"fLaC" or (data[4] & 0x7F) != 0 or int.from_bytes(data[5:8], "big") < 34:
        raise StageInvariantError("invalid_flac_header" if len(data) < 42 or data[:4] != b"fLaC" else "missing_flac_streaminfo")
    packed = int.from_bytes(data[18:26], "big")
    sr, total = (packed >> 44) & 0xFFFFF, packed & 0xFFFFFFFFF
    if sr <= 0 or total <= 0:
        raise StageInvariantError("flac_zero_duration_or_samplerate")
    return max(1, int(round((total * 1000.0) / sr)))


def _parse_wav_duration_ms(data: bytes) -> int:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise StageInvariantError("invalid_wav_header")
    byte_rate, data_bytes, pos, n = 0, None, 12, len(data)
    while pos + 8 <= n:
        cid, csz = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        bp = pos + 8
        if cid == b"fmt ":
            if csz < 16 or bp + 16 > n:
                raise StageInvariantError("invalid_wav_fmt_chunk")
            byte_rate = struct.unpack_from("<I", data, bp + 8)[0]
        elif cid == b"data":
            data_bytes = (n - bp) if csz == 0xFFFFFFFF else csz
            break
        pos = bp + csz + (csz & 1)
    if byte_rate <= 0 or not data_bytes or data_bytes <= 0:
        raise StageInvariantError("wav_zero_duration")
    return max(1, int(round((data_bytes * 1000.0) / byte_rate)))


def _parse_srt_ts_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def _format_srt_ts(total_ms: int) -> str:
    c = max(0, int(total_ms))
    sec, ms = divmod(c, 1000)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_jpeg_or_png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return tuple(map(int, struct.unpack_from(">II", data, 16)))  # type: ignore[return-value]
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        idx, n = 2, len(data)
        while idx + 4 <= n:
            if data[idx] != 0xFF:
                idx += 1; continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = data[idx]; idx += 1
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = int.from_bytes(data[idx:idx + 2], "big")
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
                return int.from_bytes(data[idx + 5:idx + 7], "big"), int.from_bytes(data[idx + 3:idx + 5], "big")
            idx += seg_len
    raise StageInvariantError("unsupported_or_corrupt_cover_image")


def _parse_mp4_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 16 or data[4:8] != b"ftyp":
        raise StageInvariantError("invalid_mp4_ftyp_header")
    idx = data.find(b"tkhd")
    while idx != -1:
        if idx >= 4 and idx + 84 <= len(data):
            w_off = idx + (92 if data[idx + 4] == 1 else 80)
            if w_off + 8 <= len(data):
                wf, hf = struct.unpack_from(">II", data, w_off)
                if (wf >> 16) > 0 and (hf >> 16) > 0:
                    return int(wf >> 16), int(hf >> 16)
        idx = data.find(b"tkhd", idx + 4)
    raise StageInvariantError("mp4_tkhd_dimensions_missing")


def verify_stage_invariants(stage: str, artifact_path: Path | str, *, expected_duration_ms: int | None = None, max_cue_cols: int = 24) -> dict[str, Any]:
    if stage not in VALID_STAGES:
        raise StageInvariantError(f"unknown_stage:{stage}")
    p = Path(artifact_path)
    if not p.is_file() or (fsize := p.stat().st_size) <= 0:
        raise StageInvariantError(f"artifact_{'missing' if not p.is_file() else 'empty'}:{p}")
    if stage == "video":
        with p.open("rb") as fh:
            head = fh.read(524288)
            if fsize > 524288 and b"tkhd" not in head:
                fh.seek(max(0, fsize - 524288))
                raw_vid = head + fh.read(524288)
            else:
                raw_vid = head
        w, h = _parse_mp4_dimensions(raw_vid)
        if (w, h) not in ((1920, 1080), (1280, 720)):
            raise StageInvariantError(f"video_dimensions_must_be_16x9_hd:got={w}x{h}")
        return {"ok": True, "stage": "video", "duration_ms": expected_duration_ms, "dimensions": f"{w}x{h}"}
    raw = p.read_bytes()
    if stage == "audio":
        if raw[:4] == b"fLaC":
            return {"ok": True, "stage": "audio", "duration_ms": _parse_flac_duration_ms(raw), "dimensions": None}
        if raw[:4] == b"RIFF":
            return {"ok": True, "stage": "audio", "duration_ms": _parse_wav_duration_ms(raw), "dimensions": None}
        raise StageInvariantError("audio_must_be_flac_or_wav")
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
        for b_idx, blk in enumerate(blocks, 1):
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if len(lines) < 3 or not (m := _SRT_TS_RE.match(lines[1])):
                raise StageInvariantError(f"srt_malformed_cue:{b_idx}" if len(lines) < 3 else f"srt_invalid_timestamp:{lines[1]}")
            st_ms, en_ms = _parse_srt_ts_ms(*m.groups()[:4]), _parse_srt_ts_ms(*m.groups()[4:])
            if en_ms <= st_ms or st_ms < prev_end:
                raise StageInvariantError(f"srt_non_monotonic_timestamp:cue={b_idx}")
            prev_end = en_ms
            clns = lines[2:]
            is_bi = len(clns) == 2 and _has_cjk(clns[0]) and (not _has_cjk(clns[1]) or any("\u3040" <= c <= "\u30ff" or "\uac00" <= c <= "\ud7af" for c in clns[1]))
            for ci, ln in enumerate(clns):
                lim = 92.0 if ("\u201c" in ln and "\u201d" in ln) else ((36.0 if ci == 0 else 54.0) if is_bi else (float(max_cue_cols) if _has_cjk(ln) else max(float(max_cue_cols), 44.0)))
                if _visual_col_width(ln) > lim:
                    raise StageInvariantError(f"srt_overwide_cue:{ln}")
                if _MID_WORD_COMMA_RE.search(ln):
                    raise StageInvariantError(f"srt_mid_word_comma:{ln}")
        if expected_duration_ms is not None and (prev_end - int(expected_duration_ms) > 350 or int(expected_duration_ms) - prev_end > 2600):
            raise StageInvariantError(f"srt_audio_drift_exceeded:srt_end={prev_end}:audio={expected_duration_ms}")
        return {"ok": True, "stage": "srt", "duration_ms": prev_end, "cue_count": len(blocks), "dimensions": None}
    w, h = _parse_jpeg_or_png_dimensions(raw)
    if (w, h) != (1440, 1080):
        raise StageInvariantError(f"cover_dimensions_must_be_1440x1080_std24:got={w}x{h}")
    return {"ok": True, "stage": "cover", "duration_ms": None, "dimensions": f"{w}x{h}"}


def _tokenize_word_units(text: str) -> list[str]:
    clean = _MID_WORD_COMMA_RE.sub(lambda m: m.group(0).replace(",", "，" if ord(m.group(0)[0]) > 127 else " "), re.sub(r"\s+", " ", text.strip()))
    tokens, i, n = [], 0, len(clean)
    while i < n:
        if (comp := next((c for c in _SORTED_COMPOUNDS if clean.startswith(c, i)), None)):
            tokens.append(comp); i += len(comp)
        elif (m := _ATOMIC_TOKEN_RE.match(clean, i)):
            tok, i = m.group(0), m.end()
            while i < n and clean[i] in "，。、；：！？）》”’,.!?;:)":
                tok += clean[i]; i += 1
            tokens.append(tok)
        elif clean[i] == " ":
            if tokens and tokens[-1][-1].isascii():
                tokens[-1] += " "
            i += 1
        else:
            tokens.append(clean[i]); i += 1
    return [t for t in tokens if t]


def _alloc_word_spans(tokens: list[str], st_ms: int, en_ms: int) -> list[dict[str, Any]]:
    weights = [max(0.5, _visual_col_width(t)) for t in tokens]
    wsum, cur, span, out = sum(weights) or 1.0, st_ms, max(1, en_ms - st_ms), []
    for i, (tok, w) in enumerate(zip(tokens, weights)):
        we = en_ms if i == len(tokens) - 1 else min(en_ms, max(cur + 10, cur + int(round(span * (w / wsum)))))
        out.append({"t": tok, "s": cur, "e": we}); cur = we
    return out


def emit_audio_alignment_doc(segments: list[dict[str, Any]], total_duration_ms: int, *, audio_sha256: str = "") -> dict[str, Any]:
    weights = [max(1.0, _visual_col_width(s["subtitle_text"]) + (s["pause_ms"] / 150.0)) for s in segments]
    wsum, cur, n, out = sum(weights) or 1.0, 0, len(segments), []
    for idx, (seg, w) in enumerate(zip(segments, weights)):
        en = max(cur + 120, total_duration_ms) if idx == n - 1 else min(total_duration_ms - (n - 1 - idx) * 80, max(cur + 120, cur + (seg.get("duration_ms") or int(round(total_duration_ms * (w / wsum))))))
        out.append({"index": idx, "start_ms": cur, "end_ms": en, "text": seg["subtitle_text"], "words": _alloc_word_spans(_tokenize_word_units(seg["subtitle_text"]), cur, en)})
        cur = en
    return {"schema": "opl.audio_alignment.v1", "total_duration_ms": total_duration_ms, "audio_sha256": audio_sha256, "segments": out}


def _wrap_cue_lines(text: str, max_cols: int = 20) -> list[str]:
    clean = re.sub(r"\s+", " ", text.strip())
    if _visual_col_width(clean) <= max_cols:
        return [clean]
    lines, cur = [], ""
    for ch in clean:
        if cur and _visual_col_width(cur + ch) > max_cols:
            lines.append(cur.strip()); cur = ch
        else:
            cur += ch
    return lines + ([cur.strip()] if cur.strip() else [])


def build_srt_from_alignment(alignment_doc: dict[str, Any], *, typo_map: dict[str, str] | None = None, max_cjk_cols: float = 21.5, max_latin_cols: float = 42.0) -> bytes:
    total_ms, cues = int(alignment_doc.get("total_duration_ms") or 0), []
    for seg in alignment_doc.get("segments") or []:
        st, en, text = int(seg.get("start_ms") or 0), max(int(seg.get("start_ms") or 0) + 80, int(seg.get("end_ms") or 1000)), str(seg.get("text") or "").strip()
        for wrong, right in (typo_map or {}).items():
            if wrong and wrong in text:
                text = text.replace(wrong, right)
        lim = max_cjk_cols if _has_cjk(text) else max_latin_cols
        words = seg.get("words") if (not typo_map and isinstance(seg.get("words"), list) and seg.get("words")) else _alloc_word_spans(_tokenize_word_units(text), st, en)
        chunk, buf = [], ""
        for wm in words:
            if not (tok := str(wm.get("t") or "")):
                continue
            if chunk and _visual_col_width((buf + tok).strip()) > lim:
                cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、")))
                chunk, buf = [wm], tok.lstrip()
            else:
                chunk.append(wm); buf += tok
                if tok.rstrip().endswith(("，", "。", "；", "！", "？", ",", ";", ".", "!", "?")) and _visual_col_width(buf.strip()) >= lim * 0.58:
                    cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、")))
                    chunk, buf = [], ""
        if chunk and buf.strip():
            cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、") or buf.strip()))
    cues = cues or [(0, max(500, total_ms or 1200), " ")]
    norm, prev, last = [], 0, len(cues) - 1
    for idx, (st, en, txt) in enumerate(cues):
        sc = max(prev, st)
        ec = total_ms if (idx == last and total_ms > sc) else min(max(sc + 40, total_ms - (last - idx) * 45), max(sc + 40, en)) if (total_ms > 0 and idx < last) else max(sc + 40, en)
        prev = ec
        ln = txt.strip() or "·"
        lim = max_cjk_cols if _has_cjk(ln) else max_latin_cols
        norm.append(f"{idx + 1}\n{_format_srt_ts(sc)} --> {_format_srt_ts(ec)}\n" + ("\n".join(_wrap_cue_lines(ln, int(lim))) if _visual_col_width(ln) > lim else ln))
    return ("\n\n".join(norm) + "\n").encode("utf-8")


def _synthesize_deterministic_srt(cues: list[str], duration_ms: int) -> bytes:
    per = max(200, int(duration_ms) // max(1, len(cues)))
    return build_srt_from_alignment(emit_audio_alignment_doc([{"index": i, "spoken_text": str(c), "subtitle_text": str(c), "pause_ms": 0, "duration_ms": per} for i, c in enumerate(cues or [" "])], max(400, int(duration_ms))))


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def _synthesize_deterministic_flac(duration_ms: int, seed: str) -> bytes:
    sr, total = 24000, max(240, int(round((duration_ms / 1000.0) * 24000)))
    packed = ((sr & 0xFFFFF) << 44) | ((15 & 0x1F) << 36) | (total & 0xFFFFFFFFF)
    si = struct.pack(">HH", 4096, 4096) + (24).to_bytes(3, "big") + (4096).to_bytes(3, "big") + packed.to_bytes(8, "big") + hashlib.md5(seed.encode("utf-8")).digest()
    return b"fLaC\x80" + (34).to_bytes(3, "big") + si + hashlib.sha256(seed.encode("utf-8")).digest() * 4


def _synthesize_deterministic_mp4(w: int, h: int, seed: str) -> bytes:
    tkhd = _mp4_box(b"tkhd", b"\x00\x00\x00\x03" + b"\x00" * 36 + struct.pack(">IIIIIIIII", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000) + struct.pack(">II", w << 16, h << 16))
    return _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + _mp4_box(b"moov", _mp4_box(b"trak", tkhd)) + _mp4_box(b"mdat", hashlib.sha256(seed.encode("utf-8")).digest() * 8)


def _synthesize_deterministic_std24_jpeg(w: int, h: int, seed: str) -> bytes:
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, h, w, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    com_d = hashlib.sha256(seed.encode("utf-8")).hexdigest().encode("ascii")
    return b"\xff\xd8\xff\xfe" + struct.pack(">H", 2 + len(com_d)) + com_d + sof0 + b"\xff\xd9"


def materialize_stage(
    stage: str | dict[str, Any], episode_spec: dict[str, Any] | None = None, work_dir: Path | str | None = None, *,
    upstream_artifacts: dict[str, Path | str] | None = None, lexicon: dict[str, str] | None = None,
    typo_map: dict[str, str] | None = None, domain_pack: str | Path | dict[str, Any] | None = None,
    builder_fn: Callable[[str, dict[str, Any], Path, dict[str, Path]], None] | None = None,
) -> dict[str, Any]:
    artifact_root: Path | None = None
    if isinstance(stage, dict):
        stage_name, ep_key = str(stage["stage"]), str(stage.get("episode_key") or "")
        spec_doc = dict(stage.get("episode_spec") or episode_spec or {"episode_key": ep_key, "title": ep_key})
        domain_pack = domain_pack or stage.get("domain_pack_id")
        artifact_root = Path(stage["artifact_root"]).resolve() if stage.get("artifact_root") else None
        wdir = Path(work_dir or stage.get("work_dir") or (artifact_root / ".scratch" / uuid.uuid4().hex[:12] if artifact_root else Path.cwd() / ".scratch"))
        up_paths = {k: (Path(v) if Path(v).is_absolute() or artifact_root is None else (artifact_root / v).resolve()) for k, v in (stage.get("upstream_uris") or stage.get("upstream_artifacts") or upstream_artifacts or {}).items() if v}
    else:
        if episode_spec is None or work_dir is None:
            raise ValueError("episode_spec and work_dir are required when stage is a string")
        stage_name, spec_doc, ep_key, wdir = str(stage), episode_spec, str(episode_spec.get("episode_key") or ""), Path(work_dir)
        up_paths = {k: Path(v) for k, v in (upstream_artifacts or {}).items() if v}
    if stage_name not in VALID_STAGES:
        raise ValueError(f"invalid_stage:{stage_name}")
    t0 = time.monotonic()
    wdir.mkdir(parents=True, exist_ok=True)
    obs_digest = compile_effective_digest(spec_doc, domain_pack=domain_pack, lexicon=lexicon, typo_map=typo_map)["stage_digests"][stage_name]
    out_path = wdir / {"audio": "audio_master.flac", "srt": "video.srt", "video": "video.mp4", "cover": "cover.jpg"}[stage_name]
    align_path: Path | None = None
    exp_dur = int(verify_stage_invariants("audio", up_paths["audio"])["duration_ms"]) if ("audio" in up_paths and up_paths["audio"].is_file()) else None
    segs = _normalize_segments(spec_doc)

    if builder_fn is not None:
        builder_fn(stage_name, spec_doc, out_path, up_paths)
        if stage_name == "audio" and out_path.is_file():
            exp_dur = int(verify_stage_invariants("audio", out_path)["duration_ms"])
            align_path = wdir / "alignment.json"
            _atomic_write_bytes(align_path, (json.dumps(emit_audio_alignment_doc(segs, exp_dur, audio_sha256=_sha256_file(out_path)), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    elif stage_name == "audio":
        exp_dur = max(1200, sum(max(600, len(s["spoken_text"]) * 180) + s["pause_ms"] for s in segs))
        fb = _synthesize_deterministic_flac(exp_dur, obs_digest)
        _atomic_write_bytes(out_path, fb); align_path = wdir / "alignment.json"
        _atomic_write_bytes(align_path, (json.dumps(emit_audio_alignment_doc(segs, exp_dur, audio_sha256=hashlib.sha256(fb).hexdigest()), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    elif stage_name == "srt":
        acand = up_paths.get("alignment") or (up_paths["audio"].parent / "alignment.json" if "audio" in up_paths else None)
        if acand is not None and acand.is_file():
            adoc = json.loads(acand.read_text(encoding="utf-8"))
            if exp_dur is not None:
                adoc["total_duration_ms"] = exp_dur
            else:
                exp_dur = int(adoc.get("total_duration_ms") or 0) or None
        else:
            adoc = emit_audio_alignment_doc(segs, exp_dur or max(1200, len(segs) * 2000))
        _atomic_write_bytes(out_path, build_srt_from_alignment(adoc, typo_map=typo_map, max_cjk_cols=min(23.5, float((spec_doc.get("srt_policy") or {}).get("max_visual_cols") or 21.5))))
    elif stage_name == "video":
        if "srt" in up_paths and up_paths["srt"].is_file():
            verify_stage_invariants("srt", up_paths["srt"], expected_duration_ms=exp_dur)
        _atomic_write_bytes(out_path, _synthesize_deterministic_mp4(1920, 1080, obs_digest))
    elif bool(spec_doc.get("render_editorial_cover")):
        import compose_episode_cover as _cec
        if _cec.Image is not None:
            parts = ep_key.split(":") if ":" in ep_key else [str(spec_doc.get("owner_account_id") or "standalone"), str(spec_doc.get("series_id") or "default_series"), str(spec_doc.get("item_id") or "01_episode")]
            sibs = sorted((Path(artifact_root) / "accounts" / parts[0] / parts[1]).glob("*/封面.jpg"))[:24] if artifact_root is not None and len(parts) >= 2 and (Path(artifact_root) / "accounts" / parts[0] / parts[1]).is_dir() else None
            _cec.compose_episode_cover(series_id=str(spec_doc.get("series_id") or "series_s01"), episode_id=str(spec_doc.get("item_id") or "01_ep"), series_title=str(spec_doc.get("series_display_name") or spec_doc.get("series_id") or ""), ep_num=int(spec_doc.get("number") or 1), xhs_title=str(spec_doc.get("xhs_title") or spec_doc.get("title") or ""), full_title=str(spec_doc.get("title") or ""), out_jpg=out_path, domain_pack=domain_pack, avoid_cover_paths=sibs)
        else:
            _atomic_write_bytes(out_path, _synthesize_deterministic_std24_jpeg(1440, 1080, obs_digest))
    else:
        _atomic_write_bytes(out_path, _synthesize_deterministic_std24_jpeg(1440, 1080, obs_digest))

    inv = verify_stage_invariants(stage_name, out_path, expected_duration_ms=exp_dur)
    sha256, sz, elapsed_ms = _sha256_file(out_path), out_path.stat().st_size, max(1, int((time.monotonic() - t0) * 1000))
    art_uri, align_uri = out_path.name, (align_path.name if align_path is not None and align_path.is_file() else None)
    if artifact_root is not None:
        parts = ep_key.split(":") if ":" in ep_key else [str(spec_doc.get("owner_account_id") or "standalone"), str(spec_doc.get("series_id") or "default_series"), str(spec_doc.get("item_id") or "01_episode")]
        rel_dir = f"revs/{parts[0]}/{parts[1]}/{parts[2]}/{hashlib.sha256(obs_digest.encode('utf-8')).hexdigest()[:12]}"
        rev_dir = artifact_root / rel_dir
        rev_dir.mkdir(parents=True, exist_ok=True)
        for src_p, name in ((out_path, out_path.name), *(([(align_path, "alignment.json")] if align_path is not None and align_path.is_file() else []))):
            if src_p.resolve() != (dst := rev_dir / name).resolve():
                _atomic_write_bytes(dst, src_p.read_bytes())
        art_uri = f"{rel_dir}/{out_path.name}"
        align_uri = f"{rel_dir}/alignment.json" if align_path is not None and align_path.is_file() else None
    return {
        "stage": stage_name, "output_path": str(out_path), "filename": out_path.name, "artifact_uri": art_uri,
        "alignment_uri": align_uri, "alignment_path": str(align_path) if align_path else None,
        "observed_input_digest": obs_digest, "artifact_sha256": sha256, "artifact_bytes": sz,
        "duration_ms": inv.get("duration_ms") or elapsed_ms, "elapsed_ms": elapsed_ms, "dimensions": inv.get("dimensions"),
        "qa_score": 50.0 if stage_name in ("video", "cover") else None,
        "audit_provenance": build_audit_provenance({"stage": stage_name, "observed_input_digest": obs_digest}),
    }
