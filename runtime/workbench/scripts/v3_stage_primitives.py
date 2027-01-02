#!/usr/bin/env python3
"""V3 Early Cutoff pure stage primitives and Contract A implementation."""
from __future__ import annotations
import hashlib, json, os, re, struct, sys, threading, time, uuid
from pathlib import Path
from typing import Any, Callable

if (_sd := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, _sd)
import compliance_pack_loader as _cpl, domain_pack as _dp  # noqa: E401,E402
from workbench_core.node_config import get_setting as _v4_cfg_get  # noqa: E402

VALID_STAGES = ("audio", "srt", "video", "cover")
EDITION_STD, ENGINE_CONTRACT_VER, RULE195_VALIDATOR_VER, _RULE195_TTL_SEC = "2.5", "autocast-contract-a/v1.2", "rule195-validator/v1", 5.0
_SRT_TS_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$")
_MID_WORD_COMMA_RE = re.compile(r"[\u4e00-\u9fff],[A-Za-z0-9\u4e00-\u9fff]|[A-Za-z]+,[A-Za-z]+")
_ANNOTATION_STRIP_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
_AUDIT_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?\n]+")
_ATOMIC_TOKEN_RE = re.compile(r"《[^》]{1,12}》|“[^”]{1,10}”|[A-Za-z0-9][A-Za-z0-9._+/-]*|[\u4e00-\u9fff]")
_DEFAULT_PROHIBITED_TERMS = ("包治百病", "100%根治", "祖传秘方包好")
_SORTED_COMPOUNDS = tuple(sorted((
    "为什么", "为何", "如何", "怎么", "背后", "人类学", "中世纪", "博物馆", "地中海", "青铜器", "印欧语", "黑匣子", "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经",
    "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松", "甘油三酯", "肿瘤标志物", "特应性皮炎", "强直性脊柱炎", "静脉曲张", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇",
    "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜", "脂肪肝", "转氨酶", "胆红素", "胆结石", "胰腺炎", "围绝经", "更年期", "颈椎病", "前列腺", "肾结石",
    "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼", "干眼症", "耳石症", "偏头痛", "胰岛素", "维生素D", "免疫球蛋白", "抗组胺药", "骨盆韧带",
), key=len, reverse=True))
_CACHE_LOCK = threading.Lock()
_PACK_FILE_CACHE: dict[str, tuple[int, int, tuple[int, ...], str, str, dict[str, Any]]] = {}
_PACK_DISC_CACHE: dict[tuple[str, str], tuple[float, tuple[int, int] | None, tuple[Path | None, str, str, dict[str, Any]]]] = {}
_AUDIT_PLAN_CACHE: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
_DOMAIN_PACK_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}


class StageInvariantError(ValueError):
    """Raised when a materialized stage artifact violates V3 invariants."""


_canonical_sha256 = lambda p: hashlib.sha256(json.dumps(p, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
_visual_col_width = lambda t: sum(1.0 if ord(ch) > 127 else 0.55 for ch in t.strip())
_strip_tts_annotations = lambda s: _ANNOTATION_STRIP_RE.sub(lambda m: m.group(1), s or "")
_has_cjk = lambda t: any("\u4e00" <= ch <= "\u9fff" for ch in t)
_re_flags = lambda node: re.IGNORECASE if "i" in str(node.get("flags") or "").lower() else 0
_parse_srt_ts_ms = lambda h, m, s, ms: ((int(h) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)
_mp4_box = lambda t, p: struct.pack(">I", 8 + len(p)) + t + p


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for ch in iter(lambda: fh.read(1 << 20), b""): h.update(ch)
    return h.hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh: fh.write(data); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)


def _normalize_segments(episode_spec: dict[str, Any]) -> list[dict[str, Any]]:
    raw = episode_spec.get("segments") or episode_spec.get("narration_segments") or episode_spec.get("beats") or episode_spec.get("shots") or []
    ep_lang = str(episode_spec.get("language") or "zh").strip().lower()
    ep_nv, out = bool(episode_spec.get("allow_non_verbatim_cues")) or ep_lang in ("yue", "zh-yue", "cantonese"), []
    for idx, seg in enumerate(raw if isinstance(raw, list) else ()):
        if isinstance(seg, dict):
            spoken = str(seg.get("spoken_text") or seg.get("narration") or seg.get("text") or seg.get("line") or "").strip()
            sc, sub_c = _strip_tts_annotations(spoken).strip(), _strip_tts_annotations(str(seg.get("subtitle_text") or seg.get("caption") or seg.get("display_text") or _strip_tts_annotations(spoken)).strip()).strip()
            nv = ep_nv or bool(seg.get("allow_non_verbatim_cues")) or bool(seg.get("is_bilingual_translation")) or str(seg.get("lang") or ep_lang).strip().lower() in ("yue", "zh-yue", "cantonese")
            sub = sc if (not nv and sc and _has_cjk(sc) == _has_cjk(sub_c) and (not sub_c or len(sub_c) < len(sc) * 0.65)) else (sub_c or sc)
            item: dict[str, Any] = {"index": idx, "spoken_text": spoken, "subtitle_text": sub, "pause_ms": int(seg.get("pause_ms") or 180), "duration_ms": int(seg["duration_ms"]) if seg.get("duration_ms") else None}
            if (ev := str(seg.get("evidence_ref") or seg.get("evidenceRef") or "").strip()): item["evidence_ref"] = ev
            out.append(item)
        elif isinstance(seg, str) and seg.strip():
            out.append({"index": idx, "spoken_text": seg.strip(), "subtitle_text": _strip_tts_annotations(seg.strip()), "pause_ms": 180, "duration_ms": None})
    if not out:
        fb = _strip_tts_annotations(str(episode_spec.get("script_text") or episode_spec.get("title") or episode_spec.get("item_id") or "episode").strip())
        out.append({"index": 0, "spoken_text": fb, "subtitle_text": fb, "pause_ms": 180, "duration_ms": None})
    return out


def _reset_rule195_caches_for_tests() -> None:
    with _CACHE_LOCK:
        for c in (_PACK_FILE_CACHE, _PACK_DISC_CACHE, _AUDIT_PLAN_CACHE, _DOMAIN_PACK_CACHE): c.clear()


def _read_rule195_file_cached(cand: Path) -> tuple[tuple[int, ...], str, str, dict[str, Any]] | None:
    try: st = cand.stat()
    except OSError: return None
    key = str(cand)
    with _CACHE_LOCK:
        if (hit := _PACK_FILE_CACHE.get(key)) is not None and hit[:2] == (st.st_mtime_ns, st.st_size): return hit[2:]
    try: raw = cand.read_bytes(); doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError): return None
    if not isinstance(doc, dict): return None
    ver = str(doc.get("version") or ""); val = (tuple(int(x) for x in re.findall(r"\d+", ver)) or (0,), hashlib.sha256(raw).hexdigest(), ver, doc)
    with _CACHE_LOCK:
        if len(_PACK_FILE_CACHE) > 64: _PACK_FILE_CACHE.clear()
        _PACK_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, *val)
    return val


def _discover_active_rule195_pack(domain_pack: dict[str, Any] | None = None) -> tuple[Path | None, str, str, dict[str, Any]]:
    now_m, env_p = time.monotonic(), (_v4_cfg_get("rule195_pack_path") or _v4_cfg_get("compliance_pack_path") or "").strip()
    dp_comp = str((domain_pack or {}).get("resolved_compliance_pack_path") or (domain_pack or {}).get("compliance_pack_path") or "").strip()
    ck = (env_p, dp_comp)
    with _CACHE_LOCK: hit = _PACK_DISC_CACHE.get(ck)
    if hit is not None and now_m < hit[0]:
        cp = hit[2][0]
        if cp is None: return hit[2]
        try:
            if ((st := cp.stat()).st_mtime_ns, st.st_size) == hit[1]: return hit[2]
        except OSError: pass
    def _store(res: tuple[Path | None, str, str, dict[str, Any]], sig: tuple[int, int] | None):
        with _CACHE_LOCK:
            if len(_PACK_DISC_CACHE) > 64: _PACK_DISC_CACHE.clear()
            _PACK_DISC_CACHE[ck] = (now_m + _RULE195_TTL_SEC, sig, res)
        return res
    if env_p and (ent := _read_rule195_file_cached(cp := Path(env_p).expanduser())) is not None:
        return _store((cp, ent[1], ent[2] or "custom", ent[3]), (cp.stat().st_mtime_ns, cp.stat().st_size))
    cands = ([Path(dp_comp).expanduser()] if dp_comp else []) + ([sp] if (sp := _cpl.resolve_rule195_pack_path(None)) is not None else [])
    seen, scored = set(), []
    for cand in cands:
        if not cand.is_file(): continue
        k = str(cand.resolve()) if cand.exists() else str(cand)
        if k not in seen and (ent := _read_rule195_file_cached(cand)) is not None: seen.add(k); scored.append((ent[0], cand, ent[1], ent[2], ent[3]))
    if scored:
        _, bp, bsha, bver, bdoc = max(scored, key=lambda i: i[0]); st = bp.stat()
        return _store((bp, bsha, bver, bdoc), (st.st_mtime_ns, st.st_size))
    _, fb_sha, fb_ver, fb_doc = _cpl.load_rule195_pack_with_meta(None)
    return _store((None, fb_sha, fb_ver, fb_doc), None)


def _get_compiled_rule195_audit_plan(pack_doc: dict[str, Any], extra_terms: tuple[str, ...], *, cache_tag: str = "") -> dict[str, Any]:
    ck = (cache_tag or (_canonical_sha256(pack_doc) if pack_doc else "empty"), extra_terms)
    with _CACHE_LOCK:
        if (hit := _AUDIT_PLAN_CACHE.get(ck)) is not None: return hit
    terms = list(extra_terms) + [str(x) for k in ("hard_prohibited_terms", "prohibited_terms") if isinstance(pack_doc.get(k), list) for x in pack_doc[k] if str(x).strip()]
    r195 = pack_doc.get("shared_rule195_rules")
    if not terms and not isinstance(r195, dict): terms.extend(_DEFAULT_PROHIBITED_TERMS)
    rx = lambda n: re.compile(str(n["pattern"]), _re_flags(n)) if isinstance(n, dict) and n.get("pattern") else None
    rd, med = (r195 if isinstance(r195, dict) else {}), (pack_doc.get("medical_science_rules") if isinstance(pack_doc.get("medical_science_rules"), dict) else {})
    sup, gg = (rd.get("medical_superlative") if isinstance(rd.get("medical_superlative"), dict) else {}), med.get("guideline_context_guard")
    plan = {
        "terms": tuple(dict.fromkeys(t for t in terms if t)), "visual_surface_re": rx(rd.get("visual_surface_rule")),
        "inhalant_re": rx(rd.get("inhalant_slang")), "ctrl_re": rx(rd.get("controlled_substance")), "rec_re": rx(rd.get("recreational_abuse")),
        "sup_re": rx(sup), "pre_re": re.compile(str(sup.get("debunk_prefix_pattern") or "^$")), "suf_re": re.compile(str(sup.get("debunk_suffix_pattern") or "^$")),
        "direct_res": tuple(p for dr in (rd.get("direct_rules") or ()) if (p := rx(dr)) is not None),
        "med_non_subtitle_rules": tuple((str(mr.get("code") or "medical_science_violation"), re.compile(str(mr["pattern"]), _re_flags(mr)), int(mr["capture_group"]) if mr.get("capture_group") is not None else None) for mr in (med.get("non_subtitle_rules") or ()) if isinstance(mr, dict) and mr.get("pattern")),
        "med_all_surface_rules": tuple((str(ma.get("code") or "medical_science_violation"), re.compile(str(ma["pattern"]), _re_flags(ma))) for ma in (med.get("all_surface_rules") or ()) if isinstance(ma, dict) and ma.get("pattern")),
        "med_guideline_guard": (str(gg.get("code") or "mismatched_clinical_guideline_citation"), str(gg["citation_term"]), re.compile(str(gg["required_context_pattern"]))) if isinstance(gg, dict) and gg.get("citation_term") and gg.get("required_context_pattern") else None,
    }
    with _CACHE_LOCK:
        if len(_AUDIT_PLAN_CACHE) > 64: _AUDIT_PLAN_CACHE.clear()
        _AUDIT_PLAN_CACHE[ck] = plan
    return plan


def _normalize_compliance_profile(profile: str | None) -> str:
    raw = str(profile or "").strip().lower()
    return "off" if raw in ("off", "none", "false", "0") else ("medical-science" if raw in ("medical", "medical-science", "medical-popular-science", "clinical", "clinical-peer", "rule195") else "general")


def _audit_rule195_pack_violations(text: str, pack_doc: dict[str, Any], extra_terms: tuple[str, ...] = (), *, cache_tag: str = "", compliance_profile: str = "general", is_subtitle_surface: bool = False, context_hint: str = "") -> list[str]:
    eff_prof, cleaned = _normalize_compliance_profile(compliance_profile), _strip_tts_annotations(str(text or ""))
    if eff_prof == "off" or not cleaned.strip(): return []
    plan, hits, seen = _get_compiled_rule195_audit_plan(pack_doc, extra_terms, cache_tag=cache_tag), [], set()
    add = lambda tok: (seen.add(tok), hits.append(tok)) if tok and tok not in seen else None
    for t in plan["terms"]:
        if t in cleaned: add(t)
    if plan["inhalant_re"] is not None:
        for m in plan["inhalant_re"].finditer(cleaned): add(m.group(0))
    if plan["ctrl_re"] is not None and plan["rec_re"] is not None:
        for cl in _AUDIT_CLAUSE_SPLIT_RE.split(cleaned):
            if (cm := plan["ctrl_re"].search(cl)) and plan["rec_re"].search(cl): add(cm.group(0))
    if plan["sup_re"] is not None:
        for m in plan["sup_re"].finditer(cleaned):
            if not plan["pre_re"].search(cleaned[max(0, m.start() - 22):m.start()]) and not plan["suf_re"].search(cleaned[m.end():m.end() + 14]): add(m.group(0))
    for rx in plan["direct_res"]:
        for m in rx.finditer(cleaned): add(m.group(0))
    if eff_prof == "medical-science":
        if not is_subtitle_surface:
            for _, rx, cg in plan["med_non_subtitle_rules"]:
                for m in rx.finditer(cleaned): add(m.group(cg) if (cg is not None and cg <= (m.lastindex or 0) and m.group(cg)) else m.group(0))
        for _, rx in plan["med_all_surface_rules"]:
            for m in rx.finditer(cleaned): add(m.group(0))
        if not is_subtitle_surface and (gg := plan["med_guideline_guard"]) is not None and gg[1] in cleaned and not gg[2].search(f"{context_hint or ''}\n{cleaned}".replace(gg[1], "")):
            add(gg[1])
    return hits


def compute_compliance_digest(*, policy_sha256: str, title: str, xhs_title: str, evaluated_files_sha256: dict[str, str], validator_ver: str = RULE195_VALIDATOR_VER) -> str:
    return "v3:comp:" + _canonical_sha256({"policy_sha256": str(policy_sha256 or ""), "validator_ver": str(validator_ver or RULE195_VALIDATOR_VER), "titles": {"title": str(title or ""), "xhs_title": str(xhs_title or "")}, "files": {str(k): str(v) for k, v in sorted((evaluated_files_sha256 or {}).items())}})[:32]


def _load_domain_pack_cached(pack_ref: str | Path | dict[str, Any] | None) -> dict[str, Any] | None:
    if not pack_ref or isinstance(pack_ref, dict): return _dp.load_domain_pack(pack_ref) if pack_ref else None
    now_m, ck = time.monotonic(), (str(pack_ref), _v4_cfg_get("domain_pack", "").strip(), _v4_cfg_get("domain_pack_path", "").strip(), _v4_cfg_get("package_roots_json", "").strip())
    with _CACHE_LOCK:
        if (hit := _DOMAIN_PACK_CACHE.get(ck)) is not None and now_m < hit[0]: return hit[1]
    loaded = _dp.load_domain_pack(pack_ref)
    with _CACHE_LOCK:
        if len(_DOMAIN_PACK_CACHE) > 64: _DOMAIN_PACK_CACHE.clear()
        _DOMAIN_PACK_CACHE[ck] = (now_m + _RULE195_TTL_SEC, loaded)
    return loaded


def compile_effective_digest(episode_spec: dict[str, Any], stage: str | None = None, domain_pack: str | Path | dict[str, Any] | None = None, *, lexicon: dict[str, str] | None = None, typo_map: dict[str, str] | None = None, target_sub_engines: dict[str, str] | None = None, policy_sha256: str | None = None, evaluated_files_sha256: dict[str, str] | None = None) -> dict[str, Any]:
    dp_ref = domain_pack or episode_spec.get("domain_pack_id") or None
    pack = _load_domain_pack_cached(dp_ref) if dp_ref else None
    raw_sub = target_sub_engines if target_sub_engines is not None else episode_spec.get("target_sub_engines")
    eff_sub = {str(k): str(v).strip() for k, v in raw_sub.items() if str(k).strip() and str(v).strip()} if isinstance(raw_sub, dict) else {}
    segs = _normalize_segments(episode_spec)
    full_sp, full_sub = "\n".join(s["spoken_text"] for s in segs), "\n".join(s["subtitle_text"] for s in segs)
    m_lex = [(t, str(lexicon[t])) for t in sorted((lexicon or {}).keys(), key=lambda k: (-len(k), k)) if t and t in full_sp]
    m_typ = [(w, str(typo_map[w])) for w in sorted((typo_map or {}).keys(), key=lambda k: (-len(k), k)) if w and w in full_sub]
    _apply = lambda s, pairs: s if not pairs else _apply(s.replace(pairs[0][0], pairs[0][1]), pairs[1:])
    vc, ed_std = episode_spec.get("voice_profile") or {}, str(episode_spec.get("edition_std") or "2.4")
    audio_d = "v3:audio:" + _canonical_sha256({"voice": {"voice_id": str(vc.get("voice_id") or episode_spec.get("voice_id") or ((pack or {}).get("sound_palette") or {}).get("preferred_voice_profile") or "default_voice"), "anchor_sha256": str(vc.get("anchor_sha256") or "anchor_v24"), "speed": round(float(vc.get("speed") or 1.0), 3), "vocative_rule": str(vc.get("vocative_rule") or "std25")}, "segments": [{"index": s["index"], "spoken": _apply(s["spoken_text"], m_lex), "pause_ms": s["pause_ms"]} for s in segs], "matched_lexicon": m_lex, **({"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {})})[:32]
    ev_refs = [str(s.get("evidence_ref") or "") for s in segs]
    srt_d = "v3:srt:" + _canonical_sha256({"audio_digest": audio_d, "cues": [_apply(s["subtitle_text"], m_typ) for s in segs], "matched_typos": m_typ, "wrap_policy": {"max_visual_cols": int((episode_spec.get("srt_policy") or {}).get("max_visual_cols") or 22), "cjk_word_boundary_no_split": True, "no_mid_word_comma": True, "no_overwide_quote": True}, **({"evidence_refs": ev_refs} if any(ev_refs) else {}), **({"subtitle_engine": eff_sub["subtitle_engine"]} if "subtitle_engine" in eff_sub else {})})[:32]
    eff_shots = [{"index": i, "layout": str(sh.get("layout") or sh.get("template") or "papercut_stage"), "assets": sorted(str(a) for a in (sh.get("asset_sha256s") or sh.get("assets") or [])), "camera": str(sh.get("camera") or "parallax_25d"), "headline": str(sh.get("headline") or ""), **({k: sh[k] for k in ("composition_mode", "source_kind", "series_id", "item_id", "trim_start_sec", "trim_end_sec", "transition_card", "upstream_primary_sha256", "upstream_voice_engine", "upstream_stage_plugins") if sh.get(k) is not None} if ("upstream_primary_sha256" in sh or "source_kind" in sh) else {})} for i, sh in enumerate(episode_spec.get("shots") or ()) if isinstance(sh, dict)] or [{"index": 0, "layout": str(episode_spec.get("style_id") or "papercut_theatre"), "assets": sorted(str(a) for a in (episode_spec.get("curated_asset_ids") or [])), "camera": "parallax_25d", "headline": str(episode_spec.get("title") or "")}]
    ep_raw = episode_spec.get("episode_raw") if isinstance(episode_spec.get("episode_raw"), dict) else {}
    vsubs = {k: eff_sub[k] for k in ("asset_engine", "stage_engine", "subtitle_engine", "qa_engine") if k in eff_sub}
    raw_refs = episode_spec.get("references") or ep_raw.get("references")
    vid_d = "v3:video:" + _canonical_sha256({"audio_digest": audio_d, "srt_digest": srt_d, "shots": eff_shots, "dimensions": "1920x1080", "edition_std": ed_std, **({"references": raw_refs} if isinstance(raw_refs, list) and raw_refs else {}), **({"sub_engines": vsubs} if vsubs else {})})[:32]
    cc = episode_spec.get("cover") or {}
    cov_d = "v3:cover:" + _canonical_sha256({"title": str(cc.get("title") or episode_spec.get("xhs_title") or episode_spec.get("title") or ""), "subtitle": str(cc.get("subtitle") or episode_spec.get("series_display_name") or ""), "badge": str(cc.get("badge") or episode_spec.get("tier") or "Std2.4"), "asset_sha256": str(cc.get("asset_sha256") or episode_spec.get("cover_asset_sha256") or "cover_v24"), "dimensions": "1440x1080", "aspect": "4:3", "edition_std": ed_std, **({"package_engine": eff_sub["package_engine"]} if "package_engine" in eff_sub else {})})[:32]

    eff_prof, title_hint = _normalize_compliance_profile(str(episode_spec.get("compliance_profile") or "general")), " ".join(str(x).strip() for x in (episode_spec.get("title"), episode_spec.get("xhs_title"), ep_raw.get("channels_title")) if isinstance(x, str) and x.strip())
    meta_parts = [str(episode_spec.get(f) or ep_raw.get(f)) for f in ("title", "xhs_title", "channels_title", "copy_text", "xhs_copy", "channels_copy", "pinned_comment") if isinstance(episode_spec.get(f) or ep_raw.get(f), str) and str(episode_spec.get(f) or ep_raw.get(f)).strip()]
    rt = episode_spec.get("xhs_tags") or ep_raw.get("xhs_tags")
    if isinstance(rt, (list, tuple)) and (tt := " ".join(str(t).strip() for t in rt if str(t).strip())): meta_parts.append(tt)
    elif isinstance(rt, str) and rt.strip(): meta_parts.append(rt.strip())
    _, a_sha, a_rev, a_doc = _discover_active_rule195_pack(pack)
    ex_terms = tuple(str(t) for t in (episode_spec.get("prohibited_terms") or ()) if str(t).strip()) or (() if a_doc else _DEFAULT_PROHIBITED_TERMS)
    viols = list(dict.fromkeys([*_audit_rule195_pack_violations("\n".join(meta_parts), a_doc, extra_terms=ex_terms, cache_tag=a_sha, compliance_profile=eff_prof, is_subtitle_surface=False, context_hint=title_hint), *_audit_rule195_pack_violations("\n".join(p for p in (full_sub, full_sp) if p.strip()), a_doc, extra_terms=ex_terms, cache_tag=a_sha, compliance_profile=eff_prof, is_subtitle_surface=True, context_hint=title_hint)]))
    if eff_prof != "off" and (vis_re := _get_compiled_rule195_audit_plan(a_doc, ex_terms, cache_tag=a_sha).get("visual_surface_re")) is not None:
        cov_o = episode_spec.get("cover") or ep_raw.get("cover")
        vcands = [str(x).strip() for k in ("curated_asset_ids", "curated_props", "cover_cutout_ids") for x in ((episode_spec.get(k) or ep_raw.get(k)) if isinstance(episode_spec.get(k) or ep_raw.get(k), (list, tuple)) else ()) if str(x).strip()] + ([str(x).strip() for x in cov_o["curated_asset_ids"] if str(x).strip()] if isinstance(cov_o, dict) and isinstance(cov_o.get("curated_asset_ids"), (list, tuple)) else []) + [str(a).strip() for sh in (episode_spec.get("shots") or ep_raw.get("shots") or ()) if isinstance(sh, dict) for a in (sh.get("assets") or sh.get("props") or ()) if str(a).strip()]
        for v in vcands:
            if (mv := vis_re.search(v)) and mv.group(0) not in viols: viols.append(mv.group(0))
    eff_psha, raw_ef = str(policy_sha256 or episode_spec.get("policy_sha256") or a_sha), (evaluated_files_sha256 if evaluated_files_sha256 is not None else episode_spec.get("evaluated_files_sha256"))
    eff_ef = {str(k): str(v) for k, v in sorted(raw_ef.items())} if isinstance(raw_ef, dict) and raw_ef else {"virtual_copy_sha256": _canonical_sha256(str(episode_spec.get("copy_text") or "")), "virtual_subtitle_sha256": _canonical_sha256(full_sub)}
    sd = {"audio": audio_d, "srt": srt_d, "video": vid_d, "cover": cov_d}
    req_by = {k: v for k, v in (("audio", {"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {}), ("srt", {k: eff_sub[k] for k in ("voice_engine", "subtitle_engine") if k in eff_sub}), ("video", {**vsubs, **({"voice_engine": eff_sub["voice_engine"]} if "voice_engine" in eff_sub else {})}), ("cover", {"package_engine": eff_sub["package_engine"]} if "package_engine" in eff_sub else {})) if v}
    res: dict[str, Any] = {"engine_contract_ver": ENGINE_CONTRACT_VER, "stage_digests": sd, "required_sub_engines_by_stage": req_by, "matched_lexicon_count": len(m_lex), "matched_typo_count": len(m_typ), "compliance_ok": 0 if viols else 1, "compliance_digest": compute_compliance_digest(policy_sha256=eff_psha, title=str(episode_spec.get("title") or ""), xhs_title=str(episode_spec.get("xhs_title") or ""), evaluated_files_sha256=eff_ef), "compliance_policy_sha256": eff_psha, "compliance_policy_rev": a_rev, "compliance_violations": viols}
    if stage is not None:
        if stage not in VALID_STAGES: raise ValueError(f"invalid_stage:{stage}")
        res["stage"], res["input_digest"] = stage, sd[stage]
    return res


def build_audit_provenance(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    tf = Path(__file__).resolve()
    return {"provenance_role": "audit_provenance_readonly", "recompute_trigger": False, "engine_contract_ver": ENGINE_CONTRACT_VER, "stage_primitives_sha256": _sha256_file(tf) if tf.is_file() else "", "edition_std": EDITION_STD, **{k: v for k, v in (extra or {}).items() if k not in ("provenance_role", "recompute_trigger")}}


def _parse_flac_duration_ms(data: bytes) -> int:
    if len(data) < 42 or data[:4] != b"fLaC" or (data[4] & 0x7F) != 0 or int.from_bytes(data[5:8], "big") < 34:
        raise StageInvariantError("invalid_flac_header" if len(data) < 42 or data[:4] != b"fLaC" else "missing_flac_streaminfo")
    pk = int.from_bytes(data[18:26], "big"); sr, tot = (pk >> 44) & 0xFFFFF, pk & 0xFFFFFFFFF
    if sr <= 0 or tot <= 0: raise StageInvariantError("flac_zero_duration_or_samplerate")
    return max(1, int(round((tot * 1000.0) / sr)))


def _parse_wav_duration_ms(data: bytes) -> int:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE": raise StageInvariantError("invalid_wav_header")
    br, db, pos, n = 0, None, 12, len(data)
    while pos + 8 <= n:
        cid, csz = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]; bp = pos + 8
        if cid == b"fmt ":
            if csz < 16 or bp + 16 > n: raise StageInvariantError("invalid_wav_fmt_chunk")
            br = struct.unpack_from("<I", data, bp + 8)[0]
        elif cid == b"data": db = (n - bp) if csz == 0xFFFFFFFF else csz; break
        pos = bp + csz + (csz & 1)
    if br <= 0 or not db or db <= 0: raise StageInvariantError("wav_zero_duration")
    return max(1, int(round((db * 1000.0) / br)))


def _format_srt_ts(total_ms: int) -> str:
    sec, ms = divmod(max(0, int(total_ms)), 1000); h, rem = divmod(sec, 3600); m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_jpeg_or_png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return tuple(map(int, struct.unpack_from(">II", data, 16)))  # type: ignore[return-value]
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        i, n = 2, len(data)
        while i + 4 <= n:
            if data[i] != 0xFF: i += 1; continue
            while i < n and data[i] == 0xFF: i += 1
            if i >= n: break
            mk = data[i]; i += 1
            if mk in (0xD8, 0xD9) or (0xD0 <= mk <= 0xD7): continue
            if i + 2 > n or (sl := int.from_bytes(data[i:i + 2], "big")) < 2 or i + sl > n: break
            if mk in (0xC0, 0xC1, 0xC2) and sl >= 7: return int.from_bytes(data[i + 5:i + 7], "big"), int.from_bytes(data[i + 3:i + 5], "big")
            i += sl
    raise StageInvariantError("unsupported_or_corrupt_cover_image")


def _parse_mp4_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 16 or data[4:8] != b"ftyp": raise StageInvariantError("invalid_mp4_ftyp_header")
    idx = data.find(b"tkhd")
    while idx != -1:
        if idx >= 4 and idx + 84 <= len(data) and (wo := idx + (92 if data[idx + 4] == 1 else 80)) + 8 <= len(data):
            wf, hf = struct.unpack_from(">II", data, wo)
            if (wf >> 16) > 0 and (hf >> 16) > 0: return int(wf >> 16), int(hf >> 16)
        idx = data.find(b"tkhd", idx + 4)
    raise StageInvariantError("mp4_tkhd_dimensions_missing")


def verify_stage_invariants(stage: str, artifact_path: Path | str, *, expected_duration_ms: int | None = None, max_cue_cols: int = 24) -> dict[str, Any]:
    if stage not in VALID_STAGES: raise StageInvariantError(f"unknown_stage:{stage}")
    p = Path(artifact_path)
    if not p.is_file() or (fsz := p.stat().st_size) <= 0: raise StageInvariantError(f"artifact_{'missing' if not p.is_file() else 'empty'}:{p}")
    if stage == "video":
        with p.open("rb") as fh:
            head = fh.read(524288)
            raw_v = head + fh.read(524288) if (fsz > 524288 and b"tkhd" not in head and (fh.seek(max(0, fsz - 524288)) or True)) else head
        w, h = _parse_mp4_dimensions(raw_v)
        if (w, h) not in ((1920, 1080), (1280, 720)): raise StageInvariantError(f"video_dimensions_must_be_16x9_hd:got={w}x{h}")
        return {"ok": True, "stage": "video", "duration_ms": expected_duration_ms, "dimensions": f"{w}x{h}"}
    raw = p.read_bytes()
    if stage == "audio":
        if raw[:4] in (b"fLaC", b"RIFF"): return {"ok": True, "stage": "audio", "duration_ms": (_parse_flac_duration_ms if raw[:4] == b"fLaC" else _parse_wav_duration_ms)(raw), "dimensions": None}
        raise StageInvariantError("audio_must_be_flac_or_wav")
    if stage == "srt":
        try: txt = raw.decode("utf-8")
        except UnicodeDecodeError as e: raise StageInvariantError(f"srt_not_utf8:{e}") from e
        if "<<<<<<<" in txt or ">>>>>>>" in txt: raise StageInvariantError("srt_contains_conflict_markers")
        if not (blocks := [b.strip() for b in re.split(r"\r?\n\s*\r?\n", txt.strip()) if b.strip()]): raise StageInvariantError("srt_zero_cues")
        prev = 0
        for bi, blk in enumerate(blocks, 1):
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if len(lines) < 3 or not (m := _SRT_TS_RE.match(lines[1])): raise StageInvariantError(f"srt_malformed_cue:{bi}" if len(lines) < 3 else f"srt_invalid_timestamp:{lines[1]}")
            st, en = _parse_srt_ts_ms(*m.groups()[:4]), _parse_srt_ts_ms(*m.groups()[4:])
            if en <= st or st < prev: raise StageInvariantError(f"srt_non_monotonic_timestamp:cue={bi}")
            prev, clns = en, lines[2:]
            is_bi = len(clns) == 2 and _has_cjk(clns[0]) and (not _has_cjk(clns[1]) or any("\u3040" <= c <= "\u30ff" or "\uac00" <= c <= "\ud7af" for c in clns[1]))
            for ci, ln in enumerate(clns):
                lim = 92.0 if ("\u201c" in ln and "\u201d" in ln) else ((36.0 if ci == 0 else 54.0) if is_bi else (float(max_cue_cols) if _has_cjk(ln) else max(float(max_cue_cols), 44.0)))
                if _visual_col_width(ln) > lim: raise StageInvariantError(f"srt_overwide_cue:{ln}")
                if _MID_WORD_COMMA_RE.search(ln): raise StageInvariantError(f"srt_mid_word_comma:{ln}")
        if expected_duration_ms is not None and (prev - int(expected_duration_ms) > 350 or int(expected_duration_ms) - prev > 2600):
            raise StageInvariantError(f"srt_audio_drift_exceeded:srt_end={prev}:audio={expected_duration_ms}")
        return {"ok": True, "stage": "srt", "duration_ms": prev, "cue_count": len(blocks), "dimensions": None}
    w, h = _parse_jpeg_or_png_dimensions(raw)
    if (w, h) != (1440, 1080): raise StageInvariantError(f"cover_dimensions_must_be_1440x1080_std24:got={w}x{h}")
    return {"ok": True, "stage": "cover", "duration_ms": None, "dimensions": f"{w}x{h}"}


def _tokenize_word_units(text: str) -> list[str]:
    clean = _MID_WORD_COMMA_RE.sub(lambda m: m.group(0).replace(",", "，" if ord(m.group(0)[0]) > 127 else " "), re.sub(r"\s+", " ", text.strip()))
    toks, i, n = [], 0, len(clean)
    while i < n:
        if (comp := next((c for c in _SORTED_COMPOUNDS if clean.startswith(c, i)), None)): toks.append(comp); i += len(comp)
        elif (m := _ATOMIC_TOKEN_RE.match(clean, i)):
            tk, i = m.group(0), m.end()
            while i < n and clean[i] in "，。、；：！？）》”’,.!?;:)": tk += clean[i]; i += 1
            toks.append(tk)
        elif clean[i] == " ":
            if toks and toks[-1][-1].isascii(): toks[-1] += " "
            i += 1
        else: toks.append(clean[i]); i += 1
    return [t for t in toks if t]


def _alloc_word_spans(tokens: list[str], st_ms: int, en_ms: int) -> list[dict[str, Any]]:
    ws = [max(0.5, _visual_col_width(t)) for t in tokens]; wsum, cur, sp, out = sum(ws) or 1.0, st_ms, max(1, en_ms - st_ms), []
    for i, (t, w) in enumerate(zip(tokens, ws)):
        we = en_ms if i == len(tokens) - 1 else min(en_ms, max(cur + 10, cur + int(round(sp * (w / wsum)))))
        out.append({"t": t, "s": cur, "e": we}); cur = we
    return out


def emit_audio_alignment_doc(segments: list[dict[str, Any]], total_duration_ms: int, *, audio_sha256: str = "") -> dict[str, Any]:
    ws = [max(1.0, _visual_col_width(s["subtitle_text"]) + (s["pause_ms"] / 150.0)) for s in segments]; wsum, cur, n, out = sum(ws) or 1.0, 0, len(segments), []
    for i, (seg, w) in enumerate(zip(segments, ws)):
        en = max(cur + 120, total_duration_ms) if i == n - 1 else min(total_duration_ms - (n - 1 - i) * 80, max(cur + 120, cur + (seg.get("duration_ms") or int(round(total_duration_ms * (w / wsum))))))
        out.append({"index": i, "start_ms": cur, "end_ms": en, "text": seg["subtitle_text"], "words": _alloc_word_spans(_tokenize_word_units(seg["subtitle_text"]), cur, en)}); cur = en
    return {"schema": "opl.audio_alignment.v1", "total_duration_ms": total_duration_ms, "audio_sha256": audio_sha256, "segments": out}


def _wrap_cue_lines(text: str, max_cols: int = 20) -> list[str]:
    clean = re.sub(r"\s+", " ", text.strip())
    if _visual_col_width(clean) <= max_cols: return [clean]
    lines, cur = [], ""
    for ch in clean:
        if cur and _visual_col_width(cur + ch) > max_cols: lines.append(cur.strip()); cur = ch
        else: cur += ch
    return lines + ([cur.strip()] if cur.strip() else [])


def build_srt_from_alignment(alignment_doc: dict[str, Any], *, typo_map: dict[str, str] | None = None, max_cjk_cols: float = 21.5, max_latin_cols: float = 42.0) -> bytes:
    total_ms, cues = int(alignment_doc.get("total_duration_ms") or 0), []
    for seg in alignment_doc.get("segments") or []:
        st, en, text = int(seg.get("start_ms") or 0), max(int(seg.get("start_ms") or 0) + 80, int(seg.get("end_ms") or 1000)), str(seg.get("text") or "").strip()
        for w, r in (typo_map or {}).items():
            if w and w in text: text = text.replace(w, r)
        lim = max_cjk_cols if _has_cjk(text) else max_latin_cols
        words = seg.get("words") if (not typo_map and isinstance(seg.get("words"), list) and seg.get("words")) else _alloc_word_spans(_tokenize_word_units(text), st, en)
        chunk, buf = [], ""
        for wm in words:
            if not (tok := str(wm.get("t") or "")): continue
            if chunk and _visual_col_width((buf + tok).strip()) > lim:
                cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、"))); chunk, buf = [wm], tok.lstrip()
            else:
                chunk.append(wm); buf += tok
                if tok.rstrip().endswith(("，", "。", "；", "！", "？", ",", ";", ".", "!", "?")) and _visual_col_width(buf.strip()) >= lim * 0.58:
                    cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、"))); chunk, buf = [], ""
        if chunk and buf.strip(): cues.append((int(chunk[0]["s"]), max(int(chunk[0]["s"]) + 40, int(chunk[-1]["e"])), buf.strip().rstrip("，、") or buf.strip()))
    cues = cues or [(0, max(500, total_ms or 1200), " ")]
    norm, prev, last = [], 0, len(cues) - 1
    for i, (st, en, txt) in enumerate(cues):
        sc = max(prev, st)
        ec = total_ms if (i == last and total_ms > sc) else (min(max(sc + 40, total_ms - (last - i) * 45), max(sc + 40, en)) if (total_ms > 0 and i < last) else max(sc + 40, en))
        prev, ln = ec, txt.strip() or "·"; lim = max_cjk_cols if _has_cjk(ln) else max_latin_cols
        norm.append(f"{i + 1}\n{_format_srt_ts(sc)} --> {_format_srt_ts(ec)}\n" + ("\n".join(_wrap_cue_lines(ln, int(lim))) if _visual_col_width(ln) > lim else ln))
    return ("\n\n".join(norm) + "\n").encode("utf-8")


_synthesize_deterministic_srt = lambda cues, ms: build_srt_from_alignment(emit_audio_alignment_doc([{"index": i, "spoken_text": str(c), "subtitle_text": str(c), "pause_ms": 0, "duration_ms": max(200, int(ms) // max(1, len(cues)))} for i, c in enumerate(cues or [" "])], max(400, int(ms))))


def _synthesize_deterministic_flac(duration_ms: int, seed: str) -> bytes:
    sr, tot = 24000, max(240, int(round((duration_ms / 1000.0) * 24000)))
    pk = ((sr & 0xFFFFF) << 44) | ((15 & 0x1F) << 36) | (tot & 0xFFFFFFFFF)
    return b"fLaC\x80" + (34).to_bytes(3, "big") + struct.pack(">HH", 4096, 4096) + (24).to_bytes(3, "big") + (4096).to_bytes(3, "big") + pk.to_bytes(8, "big") + hashlib.md5(seed.encode("utf-8")).digest() + hashlib.sha256(seed.encode("utf-8")).digest() * 4


def _synthesize_deterministic_mp4(w: int, h: int, seed: str) -> bytes:
    tkhd = _mp4_box(b"tkhd", b"\x00\x00\x00\x03" + b"\x00" * 36 + struct.pack(">IIIIIIIII", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000) + struct.pack(">II", w << 16, h << 16))
    return _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + _mp4_box(b"moov", _mp4_box(b"trak", tkhd)) + _mp4_box(b"mdat", hashlib.sha256(seed.encode("utf-8")).digest() * 8)


def _synthesize_deterministic_std24_jpeg(w: int, h: int, seed: str) -> bytes:
    cd = hashlib.sha256(seed.encode("utf-8")).hexdigest().encode("ascii")
    return b"\xff\xd8\xff\xfe" + struct.pack(">H", 2 + len(cd)) + cd + b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, h, w, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00\xff\xd9"


def materialize_stage(stage: str | dict[str, Any], episode_spec: dict[str, Any] | None = None, work_dir: Path | str | None = None, *, upstream_artifacts: dict[str, Path | str] | None = None, lexicon: dict[str, str] | None = None, typo_map: dict[str, str] | None = None, domain_pack: str | Path | dict[str, Any] | None = None, builder_fn: Callable[[str, dict[str, Any], Path, dict[str, Path]], None] | None = None) -> dict[str, Any]:
    art_root: Path | None = None
    if isinstance(stage, dict):
        sn, ep_key = str(stage["stage"]), str(stage.get("episode_key") or "")
        spec_d = dict(stage.get("episode_spec") or episode_spec or {"episode_key": ep_key, "title": ep_key})
        domain_pack, art_root = (domain_pack or stage.get("domain_pack_id")), (Path(stage["artifact_root"]).resolve() if stage.get("artifact_root") else None)
        wdir = Path(work_dir or stage.get("work_dir") or (art_root / ".scratch" / uuid.uuid4().hex[:12] if art_root else Path.cwd() / ".scratch"))
        up_p = {k: (Path(v) if Path(v).is_absolute() or art_root is None else (art_root / v).resolve()) for k, v in (stage.get("upstream_uris") or stage.get("upstream_artifacts") or upstream_artifacts or {}).items() if v}
    else:
        if episode_spec is None or work_dir is None: raise ValueError("episode_spec and work_dir are required when stage is a string")
        sn, spec_d, ep_key, wdir, up_p = str(stage), episode_spec, str(episode_spec.get("episode_key") or ""), Path(work_dir), {k: Path(v) for k, v in (upstream_artifacts or {}).items() if v}
    if sn not in VALID_STAGES: raise ValueError(f"invalid_stage:{sn}")
    t0 = time.monotonic(); wdir.mkdir(parents=True, exist_ok=True)
    obs_d = compile_effective_digest(spec_d, domain_pack=domain_pack, lexicon=lexicon, typo_map=typo_map)["stage_digests"][sn]
    out_p = wdir / {"audio": "audio_master.flac", "srt": "video.srt", "video": "video.mp4", "cover": "cover.jpg"}[sn]
    align_p: Path | None = None
    exp_dur = int(verify_stage_invariants("audio", up_p["audio"])["duration_ms"]) if ("audio" in up_p and up_p["audio"].is_file()) else None
    segs = _normalize_segments(spec_d)
    if builder_fn is not None:
        builder_fn(sn, spec_d, out_p, up_p)
        if sn == "audio" and out_p.is_file():
            exp_dur, align_p = int(verify_stage_invariants("audio", out_p)["duration_ms"]), wdir / "alignment.json"
            _atomic_write_bytes(align_p, (json.dumps(emit_audio_alignment_doc(segs, exp_dur, audio_sha256=_sha256_file(out_p)), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    elif sn == "audio":
        exp_dur = max(1200, sum(max(600, len(s["spoken_text"]) * 180) + s["pause_ms"] for s in segs)); fb = _synthesize_deterministic_flac(exp_dur, obs_d)
        _atomic_write_bytes(out_p, fb); align_p = wdir / "alignment.json"
        _atomic_write_bytes(align_p, (json.dumps(emit_audio_alignment_doc(segs, exp_dur, audio_sha256=hashlib.sha256(fb).hexdigest()), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    elif sn == "srt":
        ac = up_p.get("alignment") or (up_p["audio"].parent / "alignment.json" if "audio" in up_p else None)
        if ac is not None and ac.is_file():
            adoc = json.loads(ac.read_text(encoding="utf-8"))
            if exp_dur is not None: adoc["total_duration_ms"] = exp_dur
            else: exp_dur = int(adoc.get("total_duration_ms") or 0) or None
        else: adoc = emit_audio_alignment_doc(segs, exp_dur or max(1200, len(segs) * 2000))
        _atomic_write_bytes(out_p, build_srt_from_alignment(adoc, typo_map=typo_map, max_cjk_cols=min(23.5, float((spec_d.get("srt_policy") or {}).get("max_visual_cols") or 21.5))))
    elif sn == "video":
        if "srt" in up_p and up_p["srt"].is_file(): verify_stage_invariants("srt", up_p["srt"], expected_duration_ms=exp_dur)
        _atomic_write_bytes(out_p, _synthesize_deterministic_mp4(1920, 1080, obs_d))
    elif bool(spec_d.get("render_editorial_cover")):
        import compose_episode_cover as _cec
        if _cec.Image is not None:
            pts = ep_key.split(":") if ":" in ep_key else [str(spec_d.get("owner_account_id") or "standalone"), str(spec_d.get("series_id") or "default_series"), str(spec_d.get("item_id") or "01_episode")]
            sibs = sorted((Path(art_root) / "accounts" / pts[0] / pts[1]).glob("*/封面.jpg"))[:24] if art_root is not None and len(pts) >= 2 and (Path(art_root) / "accounts" / pts[0] / pts[1]).is_dir() else None
            _cec.compose_episode_cover(series_id=str(spec_d.get("series_id") or "series_s01"), episode_id=str(spec_d.get("item_id") or "01_ep"), series_title=str(spec_d.get("series_display_name") or spec_d.get("series_id") or ""), ep_num=int(spec_d.get("number") or 1), xhs_title=str(spec_d.get("xhs_title") or spec_d.get("title") or ""), full_title=str(spec_d.get("title") or ""), out_jpg=out_p, domain_pack=domain_pack, avoid_cover_paths=sibs)
        else: _atomic_write_bytes(out_p, _synthesize_deterministic_std24_jpeg(1440, 1080, obs_d))
    else: _atomic_write_bytes(out_p, _synthesize_deterministic_std24_jpeg(1440, 1080, obs_d))
    inv, sha, sz, el_ms = verify_stage_invariants(sn, out_p, expected_duration_ms=exp_dur), _sha256_file(out_p), out_p.stat().st_size, max(1, int((time.monotonic() - t0) * 1000))
    art_uri, align_uri = out_p.name, (align_p.name if align_p is not None and align_p.is_file() else None)
    if art_root is not None:
        pts = ep_key.split(":") if ":" in ep_key else [str(spec_d.get("owner_account_id") or "standalone"), str(spec_d.get("series_id") or "default_series"), str(spec_d.get("item_id") or "01_episode")]
        rrel = f"revs/{pts[0]}/{pts[1]}/{pts[2]}/{hashlib.sha256(obs_d.encode('utf-8')).hexdigest()[:12]}"; rdir = art_root / rrel; rdir.mkdir(parents=True, exist_ok=True)
        for sp, nm in ((out_p, out_p.name), *(([(align_p, "alignment.json")] if align_p is not None and align_p.is_file() else []))):
            if sp.resolve() != (dst := rdir / nm).resolve(): _atomic_write_bytes(dst, sp.read_bytes())
        art_uri, align_uri = f"{rrel}/{out_p.name}", (f"{rrel}/alignment.json" if align_p is not None and align_p.is_file() else None)
    return {"stage": sn, "output_path": str(out_p), "filename": out_p.name, "artifact_uri": art_uri, "alignment_uri": align_uri, "alignment_path": str(align_p) if align_p else None, "observed_input_digest": obs_d, "artifact_sha256": sha, "artifact_bytes": sz, "duration_ms": inv.get("duration_ms") or el_ms, "elapsed_ms": el_ms, "dimensions": inv.get("dimensions"), "qa_score": 50.0 if sn in ("video", "cover") else None, "audit_provenance": build_audit_provenance({"stage": sn, "observed_input_digest": obs_d})}
