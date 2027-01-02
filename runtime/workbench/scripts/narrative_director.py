#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Schema-tolerant parser, validator, and cast/plate expander for `opl.narrative_director.v1`."""
from __future__ import annotations
import json, re
from pathlib import Path
from typing import Any
import narration_text_guard

DEFAULT_STORYBOOK_STYLE_BIBLE = (
    "Handcrafted layered 2.5D papercut diorama storybook illustration, warm museum-gallery key lighting, "
    "tactile fibrous matte cardstock cutouts with subtle cream deckled edges and soft layered drop shadows, "
    "rich historical editorial palette (deep teal, warm ochre, antique ivory, vermilion accents). "
    "STRICTLY NO TEXT, NO LETTERS, NO NUMBERS, NO CAPTIONS, NO SPEECH BUBBLES, NO SIGNAGE, NO WATERMARKS."
)
ALLOWED_DIRECTOR_ROLES = frozenset({"opener", "chapter_interlude", "puppet_skit", "comic_strip", "illustrated_stage", "parallax_diorama", "map_route", "split_contrast", "artifact_ledger", "host_closeup", "closing_dossier"})
ALLOWED_BACKDROP_THEMES = frozenset({"vienna_snow_street", "hospital_twin_doors", "anatomy_crossroad", "laboratory_bench", "victorian_salon", "teahouse_parlor", "evolution_blueprint", "harbor_bazaar", "stock_exchange_hall", "european_palace_court", "office_cubicle_floor", "railway_terminal_platform", "artisan_workshop_guild", "generic_theatre"})
NON_MEDICAL_ARCHETYPE_FALLBACKS = frozenset({"merchant_trader", "aristocrat_dandy", "craftsman_artisan", "office_worker", "customs_clerk", "traveler_explorer"})
ALLOWED_ARCHETYPES = NON_MEDICAL_ARCHETYPE_FALLBACKS | frozenset({"historical_doctor", "pompous_authority", "citizen_patient", "cantonese_elder", "organ_worker", "midwife_nurse"})
ALLOWED_MOODS = frozenset({"neutral", "happy", "shocked", "smug", "annoyed", "panicked"})
ALLOWED_ACTIONS = frozenset({"idle", "talk", "argue", "point", "hold_prop", "panic_wave", "bow", "work_lever", "recoil"})
ALLOWED_PROPS = frozenset({"none", "clipboard", "flask", "loupe", "soap_basin", "wrench", "signboard", "paintbrush", "teacup", "fan", "bell", "magnet_wand", "ledger_book", "coin_pouch", "suitcase", "spyglass", "coffee_cup", "briefcase", "quill_pen", "map_scroll", "scroll_edict", "money_bag", "mirror_hand", "gavel_small", "letter_sealed", "lantern"})
ALLOWED_HATS = frozenset({"none", "crown", "top_hat", "tricorn", "beret", "turban", "scholar_cap", "hood", "laurel", "bowler", "cap"})
ALLOWED_FACIAL_HAIR = frozenset({"none", "mustache", "goatee", "full_beard", "mutton_chops"})
ALLOWED_EYEWEAR = frozenset({"none", "round_glasses", "monocle", "sunglasses"})
ALLOWED_BUBBLE_STYLES = frozenset({"speech", "shout", "thought", "whisper"})
ALLOWED_FOLEY_KINDS = frozenset({"gavel", "fan_snap", "paper", "whoosh_flip", "rimshot", "stamp_thud", "bell_cue", "record_stop"})
ALLOWED_PLATE_KINDS = frozenset({"story_plate", "comic_triptych", "comic_panel_set", "parallax_diorama"})
ALLOWED_ATMOSPHERES = frozenset({"dust", "snow", "mist", "sparks", "none"})
ALLOWED_CAMERA_PRESETS = frozenset({"push_in", "pull_back", "pan_follow", "rack_focus", "comic_sweep", "punch_in", "impact_shake", "tabletop_drift"})
ALLOWED_TRANSITIONS = frozenset({"none", "page_turn", "curtain_wipe", "origami_cut"})
_LEAD_ORPHAN_RE = re.compile(r"^[的了着把被在而却但也又就才让给这那个条枚只件位名段句项种款次份]+(?=.{3,})")


def _clean_short_text(raw: Any, max_len: int) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip())[:max_len]


def _sanitize_panel_title(raw: Any) -> str:
    return _LEAD_ORPHAN_RE.sub("", _clean_short_text(raw, 10)).strip()[:10]


def _pick(val: Any, allowed: frozenset[str], default: str) -> str:
    s = str(val or default).strip()
    return s if s in allowed else default


def _norm_bubble(raw: Any, *, include_at: bool = False) -> dict[str, Any] | None:
    if not (isinstance(raw, dict) and str(raw.get("text") or "").strip()):
        return None
    out: dict[str, Any] = {"text": _clean_short_text(raw["text"], 12), "style": _pick(raw.get("style"), ALLOWED_BUBBLE_STYLES, "speech")}
    if include_at and raw.get("at") is not None:
        out["at"] = max(0.0, float(raw["at"]))
    if raw.get("duration") is not None:
        out["duration"] = max(0.6, min(6.0, float(raw["duration"])))
    if raw.get("side") in ("left", "right", "top"):
        out["side"] = raw["side"]
    return out


def _resolve_actor_spec(raw_actor: dict[str, Any], cast_map: dict[str, dict[str, Any]], *, is_medical: bool, fallback_id: str, default_x: float = 0, default_facing: str = "right") -> dict[str, Any]:
    merged = {**(cast_map.get(str(raw_actor.get("cast_id") or "").strip()) or {}), **raw_actor}
    default_arch = "historical_doctor" if is_medical else "merchant_trader"
    arch = _pick(merged.get("archetype"), ALLOWED_ARCHETYPES, default_arch)
    if (not is_medical) and arch not in NON_MEDICAL_ARCHETYPE_FALLBACKS:
        arch = "merchant_trader"
    out: dict[str, Any] = {
        "id": _clean_short_text(merged.get("id") or fallback_id, 40) or fallback_id,
        "archetype": arch,
        "x": float(merged["x"] if merged.get("x") is not None else default_x),
        "y": float(merged["y"] if merged.get("y") is not None else 462),
        "facing": merged.get("facing") if merged.get("facing") in ("left", "right") else default_facing,
        "mood": _pick(merged.get("mood"), ALLOWED_MOODS, "neutral"),
        "action": _pick(merged.get("action"), ALLOWED_ACTIONS, "talk"),
        "prop": _pick(merged.get("prop"), ALLOWED_PROPS, "none"),
    }
    for k, fn in (("walkFromX", float), ("walkDuration", float), ("scale", lambda v: max(0.65, min(1.3, float(v)))), ("speaking", bool), ("enterAt", lambda v: max(0.0, float(v))), ("label", lambda v: _clean_short_text(v, 8)), ("coatColor", lambda v: _clean_short_text(v, 20)), ("accentColor", lambda v: _clean_short_text(v, 20)), ("cape", bool)):
        if merged.get(k) is not None and (merged.get(k) or k in ("speaking", "cape", "walkFromX", "enterAt")):
            out[k] = fn(merged[k])
    if merged.get("variant") in ("a", "b"):
        out["variant"] = merged["variant"]
    for k, allowed in (("hatOverride", ALLOWED_HATS), ("facialHair", ALLOWED_FACIAL_HAIR), ("eyewear", ALLOWED_EYEWEAR)):
        if merged.get(k) in allowed:
            out[k] = merged[k]
    if (b := _norm_bubble(merged.get("speechBubble"), include_at=True)):
        out["speechBubble"] = b
    if isinstance(merged.get("beats"), list) and merged["beats"]:
        norm_beats = []
        for b in merged["beats"][:6]:
            if not isinstance(b, dict) or b.get("at") is None:
                continue
            nb: dict[str, Any] = {"at": max(0.0, float(b["at"]))}
            for k, allowed in (("mood", ALLOWED_MOODS), ("action", ALLOWED_ACTIONS), ("prop", ALLOWED_PROPS), ("facing", frozenset({"left", "right"}))):
                if b.get(k) in allowed:
                    nb[k] = b[k]
            if b.get("moveToX") is not None: nb["moveToX"] = float(b["moveToX"])
            if b.get("moveDuration") is not None: nb["moveDuration"] = max(0.25, float(b["moveDuration"]))
            if b.get("speaking") is not None: nb["speaking"] = bool(b["speaking"])
            if (sb := _norm_bubble(b.get("speechBubble"))): nb["speechBubble"] = sb
            norm_beats.append(nb)
        if norm_beats:
            norm_beats.sort(key=lambda item: float(item["at"]))
            out["beats"] = norm_beats
    return out


def _audit_soft(text: str, warnings: list[str], field: str) -> None:
    if text and (issues := narration_text_guard.audit_platform_compliance_text(text, surface=f"director/{field}")):
        warnings.append(f"compliance:{field}:{issues[0].get('rule_id', 'flagged')}")


def load_and_validate_director_plan(project_dir: Path, score_shots: list[dict[str, Any]], *, is_medical: bool = False) -> dict[str, Any] | None:
    """Load `preproduction/narrative_director.json` with forward-compatible Fail-Open normalization."""
    plan_path = Path(project_dir) / "preproduction" / "narrative_director.json"
    if not plan_path.is_file() or not isinstance(raw := json.loads(plan_path.read_text(encoding="utf-8")), dict):
        return None
    warnings: list[str] = []
    valid_ids = {str(s.get("id") or "") for s in score_shots if s.get("id")}
    beat_to_sids, sub_parent = {}, {}
    for s in score_shots:
        sc_sid = str(s.get("id") or "").strip()
        if not sc_sid: continue
        if (bid := str(s.get("beat_id") or "").strip()): beat_to_sids.setdefault(bid, []).append(sc_sid)
        if (m := re.match(r"^(S\d+)[a-z]$", sc_sid)): sub_parent[sc_sid] = m.group(1)
    cast_map = {str(cid): dict(cs) for cid, cs in (raw.get("cast") or {}).items() if isinstance(cs, dict)} if isinstance(raw.get("cast"), dict) else {}
    norm_plates = []
    for pl in raw.get("visual_plates") or []:
        if not isinstance(pl, dict) or not (pid := str(pl.get("plate_id") or "").strip()): continue
        kind = str(pl.get("kind") or "story_plate").strip()
        if kind not in ALLOWED_PLATE_KINDS: warnings.append(f"unknown_plate_kind:{pid}:{kind}"); kind = "story_plate"
        norm_plates.append({**pl, "plate_id": pid, "kind": kind, "aspect_ratio": str(pl.get("aspect_ratio") or "16:9")})

    shots_by_id, raw_by_stem, raw_by_beat = {}, {}, {}
    for sh in raw.get("shots") or []:
        if not isinstance(sh, dict): continue
        sid, bid_raw = str(sh.get("shot_id") or "").strip(), str(sh.get("beat_id") or "").strip()
        is_exact = bool(sid and (not valid_ids or sid in valid_ids))
        if not is_exact and not ((sid and sid in sub_parent.values()) or (bid_raw and bid_raw in beat_to_sids)):
            if sid: warnings.append(f"unmatched_shot_id:{sid}")
            continue
        role = str(sh.get("role") or "puppet_skit").strip()
        if role not in ALLOWED_DIRECTOR_ROLES: warnings.append(f"unknown_role:{sid}:{role}"); role = "puppet_skit"
        theme = _pick(sh.get("backdrop_theme"), ALLOWED_BACKDROP_THEMES, "generic_theatre")
        entry: dict[str, Any] = {**sh, "shot_id": sid, "role": role, "backdrop_theme": theme, "atmosphere": _pick(sh.get("atmosphere"), ALLOWED_ATMOSPHERES, "dust")}
        for k, lim in (("heading", 20), ("stage_heading", 26), ("stamp_text", 6), ("evidence_metric", 14), ("metric_label", 10)):
            if sh.get(k): entry[k] = _clean_short_text(sh[k], lim)
        if entry.get("heading"): _audit_soft(entry["heading"], warnings, f"{sid}.heading")
        for k in ("target_duration_sec", "max_duration_sec"):
            if sh.get(k) is not None: entry[k] = max(2.0, float(sh[k]))
        if isinstance(sh.get("actors"), list):
            dxs = (640,) if len(sh["actors"]) == 1 else (470, 810) if len(sh["actors"]) == 2 else (410, 640, 870)
            entry["actors"] = [_resolve_actor_spec(a, cast_map, is_medical=is_medical, fallback_id=f"{sid}_a{i + 1}", default_x=dxs[min(i, len(dxs) - 1)], default_facing="right" if i % 2 == 0 else "left") for i, a in enumerate(sh["actors"][:4]) if isinstance(a, dict)]
            for a in entry["actors"]:
                if a.get("speechBubble"): _audit_soft(a["speechBubble"]["text"], warnings, f"{sid}.bubble")
        if isinstance(sh.get("side_actor"), dict):
            entry["side_actor"] = _resolve_actor_spec(sh["side_actor"], cast_map, is_medical=is_medical, fallback_id=f"{sid}_side", default_x=1010, default_facing="left")
        if isinstance(sh.get("panels"), list):
            entry["panels"] = []
            for pi, pr in enumerate(sh["panels"][:3]):
                if not isinstance(pr, dict): continue
                po = {**pr, "id": _clean_short_text(pr.get("id") or f"{sid}_p{pi + 1}", 40), "backdropTheme": pr["backdropTheme"] if pr.get("backdropTheme") in ALLOWED_BACKDROP_THEMES else theme}
                if pr.get("title"): po["title"] = _sanitize_panel_title(pr["title"]); _audit_soft(po["title"], warnings, f"{sid}.p{pi + 1}.title")
                if pr.get("speechBubble"): po["speechBubble"] = _clean_short_text(pr["speechBubble"], 9)
                if isinstance(pr.get("actor"), dict): po["actor"] = _resolve_actor_spec(pr["actor"], cast_map, is_medical=is_medical, fallback_id=f"{sid}_pa{pi + 1}", default_facing="right" if pi != 1 else "left")
                entry["panels"].append(po)
        for hk, df in (("left", "right"), ("right", "left")):
            if isinstance(hr := sh.get(hk), dict):
                ho = {**hr, "header": _clean_short_text(hr.get("header") or "", 12), "backdropTheme": hr["backdropTheme"] if hr.get("backdropTheme") in ALLOWED_BACKDROP_THEMES else theme}
                if hr.get("caption"): ho["caption"] = _clean_short_text(hr["caption"], 14)
                if hr.get("badge"): ho["badge"] = _clean_short_text(hr["badge"], 6)
                if isinstance(hr.get("actor"), dict): ho["actor"] = _resolve_actor_spec(hr["actor"], cast_map, is_medical=is_medical, fallback_id=f"{sid}_{hk}_actor", default_facing=df)
                entry[hk] = ho
        if isinstance(sh.get("callouts"), list):
            entry["callouts"] = [{"xRatio": max(0.08, min(0.92, float(co.get("xRatio", 0.5)))), "yRatio": max(0.14, min(0.86, float(co.get("yRatio", 0.45)))), "label": _clean_short_text(co.get("label") or "", 12), **({"at": max(0.0, float(co["at"]))} if co.get("at") is not None else {}), **({"accent": _clean_short_text(co["accent"], 20)} if co.get("accent") else {})} for co in sh["callouts"][:4] if isinstance(co, dict) and str(co.get("label") or "").strip()]
        if isinstance(cam_raw := sh.get("camera"), dict):
            if (cp := str(cam_raw.get("preset") or "").strip()) in ALLOWED_CAMERA_PRESETS:
                co_out: dict[str, Any] = {"preset": cp}
                for nk, lo, hi in (("zoom", 1.0, 1.48), ("zoom_to", 1.0, 1.48), ("focus_x_ratio", 0.05, 0.95), ("focus_y_ratio", 0.05, 0.95), ("punch_at", 0.0, 30.0), ("drift_x", 0.0, 80.0)):
                    if cam_raw.get(nk) is not None:
                        try: co_out[nk] = max(lo, min(hi, float(cam_raw[nk])))
                        except (TypeError, ValueError): pass
                entry["camera"] = co_out
            else:
                if cp: warnings.append(f"unknown_camera_preset:{sid}:{cp}")
                entry.pop("camera", None)
        if isinstance(tr_raw := sh.get("transition_in"), dict):
            if (tk := str(tr_raw.get("kind") or "none").strip()) in ALLOWED_TRANSITIONS:
                to: dict[str, Any] = {"kind": tk}
                if tr_raw.get("duration") is not None:
                    try: to["duration"] = max(0.18, min(0.50, float(tr_raw["duration"])))
                    except (TypeError, ValueError): pass
                if tr_raw.get("direction") in ("left", "right"): to["direction"] = tr_raw["direction"]
                entry["transition_in"] = to
            else: warnings.append(f"unknown_transition_kind:{sid}:{tk}"); entry.pop("transition_in", None)
        if isinstance(sh.get("foley"), list):
            entry["foley"] = [{"event": _clean_short_text(f.get("event") or f"cue_{fi}", 32), "kind": _pick(f.get("kind"), ALLOWED_FOLEY_KINDS, "paper"), "at": max(0.0, float(f.get("at", 0.25))), "gain": max(0.2, min(1.3, float(f.get("gain", 0.9))))} for fi, f in enumerate(sh["foley"][:4]) if isinstance(f, dict)]
        if sid: raw_by_stem[sid] = entry
        if bid_raw: raw_by_beat[bid_raw] = entry
        if is_exact and sid: shots_by_id[sid] = entry

    for sc_sh in score_shots:
        sc_sid = str(sc_sh.get("id") or "").strip()
        if not sc_sid: continue
        extra = {k: int(sc_sh[k]) for k in ("subshot_index", "subshot_total") if sc_sh.get(k) is not None}
        if sc_sid in shots_by_id: shots_by_id[sc_sid].update(extra); continue
        sc_bid, sc_par = str(sc_sh.get("beat_id") or "").strip(), str(sc_sh.get("parent_shot_id") or "").strip()
        if sc_par and sc_par in raw_by_stem: shots_by_id[sc_sid] = {**raw_by_stem[sc_par], "shot_id": sc_sid, "inherited_from": sc_par, **extra}
        elif sc_bid and sc_bid in raw_by_beat: shots_by_id[sc_sid] = {**raw_by_beat[sc_bid], "shot_id": sc_sid, "inherited_from": f"beat:{sc_bid}", **extra}
        elif sc_sid in sub_parent and sub_parent[sc_sid] in raw_by_stem: shots_by_id[sc_sid] = {**raw_by_stem[sub_parent[sc_sid]], "shot_id": sc_sid, "inherited_from": sub_parent[sc_sid], **extra}
    return {"schema": str(raw.get("schema") or "opl.narrative_director.v1"), "style_bible": str(raw.get("style_bible") or DEFAULT_STORYBOOK_STYLE_BIBLE).strip(), "cast": cast_map, "acts": raw.get("acts") if isinstance(raw.get("acts"), list) else [], "visual_plates": norm_plates, "shots_by_id": shots_by_id, "warnings": warnings, "source_path": str(plan_path)}


def suggest_story_plates_from_director(director_doc: dict[str, Any], *, style_bible: str | None = None) -> list[dict[str, Any]]:
    bible = (style_bible or director_doc.get("style_bible") or DEFAULT_STORYBOOK_STYLE_BIBLE).strip()
    guard = "NO TEXT, NO LETTERS, NO NUMBERS, NO CAPTIONS, NO SPEECH BUBBLES, NO SIGNAGE, NO WATERMARKS."
    out: list[dict[str, Any]] = []
    for pl in director_doc.get("visual_plates") or []:
        if not (pid := str(pl.get("plate_id") or "").strip()): continue
        kind = str(pl.get("kind") or "story_plate").strip()
        spec: dict[str, Any] = {"plate_id": pid, "kind": kind, "aspect_ratio": str(pl.get("aspect_ratio") or "16:9"), "prompt_en": f"{str(pl.get('prompt_en') or '').strip()}. {bible} {guard}".strip()}
        if kind == "comic_triptych":
            spec.update(target_assets=[f"{pid}_p1", f"{pid}_p2", f"{pid}_p3"], raw_path=f"preproduction/story_plates/raw/{pid}.png")
        elif kind == "comic_panel_set":
            pps = (pl.get("panel_prompts_en") or [])[:3]
            spec.update(panel_prompts_en=[f"{str(pp).strip()}. {bible} {guard}".strip() for pp in pps], target_assets=[f"{pid}_p{i + 1}" for i in range(max(1, len(pps)))], raw_paths=[f"preproduction/story_plates/raw/{pid}_p{i + 1}.png" for i in range(max(1, len(pps)))])
        elif kind == "parallax_diorama":
            bg_p, far_p = str(pl.get("bg_clean_prompt_en") or "").strip(), str(pl.get("bg_far_prompt_en") or "").strip()
            spec.update(
                bg_clean_prompt_en=f"{bg_p}. Maintain IDENTICAL framing, lighting, horizon line, colors, and architecture. {guard}" if bg_p else f"Edit the reference image to REMOVE all foreground characters, boats, and close foreground objects completely, reconstructing the clean uninterrupted background architecture, sky, and water/ground behind them. Maintain IDENTICAL framing, lighting, colors, and perspective. {guard}",
                bg_far_prompt_en=f"{far_p}. Maintain IDENTICAL framing, lighting, horizon line, palette, and cotton paper texture. {guard}" if far_p else f"Edit the reference image to REMOVE ONLY all midground buildings, pillars, furniture, trees, lamps, arches, and secondary props completely, reconstructing ONLY the clean distant background sky, horizon, distant hills, or far room wall behind them. Maintain IDENTICAL framing, lighting, palette, and paper texture. {guard}",
                raw_path=f"preproduction/story_plates/raw/{pid}.png", bg_clean_raw_path=f"preproduction/story_plates/raw/{pid}_bg_clean.png", bg_far_raw_path=f"preproduction/story_plates/raw/{pid}_bg_far.png", target_assets=[f"{pid}_bg", f"{pid}_mid", f"{pid}_fg"],
            )
        else:
            spec.update(raw_path=f"preproduction/story_plates/raw/{pid}.png", target_assets=[pid])
        if pl.get("reference_plate_id"): spec["reference_plate_id"] = str(pl["reference_plate_id"])
        out.append(spec)
    return out
