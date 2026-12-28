#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Schema-tolerant parser, validator, and cast/plate expander for `opl.narrative_director.v1`."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import narration_text_guard

DEFAULT_STORYBOOK_STYLE_BIBLE = (
    "Handcrafted layered 2.5D papercut diorama storybook illustration, warm museum-gallery key lighting, "
    "tactile fibrous matte cardstock cutouts with subtle cream deckled edges and soft layered drop shadows, "
    "rich historical editorial palette (deep teal, warm ochre, antique ivory, vermilion accents). "
    "STRICTLY NO TEXT, NO LETTERS, NO NUMBERS, NO CAPTIONS, NO SPEECH BUBBLES, NO SIGNAGE, NO WATERMARKS."
)

ALLOWED_DIRECTOR_ROLES = frozenset({
    "opener",
    "chapter_interlude",
    "puppet_skit",
    "comic_strip",
    "illustrated_stage",
    "parallax_diorama",
    "map_route",
    "split_contrast",
    "artifact_ledger",
    "host_closeup",
    "closing_dossier",
})

ALLOWED_BACKDROP_THEMES = frozenset({
    "vienna_snow_street",
    "hospital_twin_doors",
    "anatomy_crossroad",
    "laboratory_bench",
    "victorian_salon",
    "teahouse_parlor",
    "evolution_blueprint",
    "harbor_bazaar",
    "stock_exchange_hall",
    "european_palace_court",
    "office_cubicle_floor",
    "railway_terminal_platform",
    "artisan_workshop_guild",
    "generic_theatre",
})

ALLOWED_ARCHETYPES = frozenset({
    "historical_doctor",
    "pompous_authority",
    "citizen_patient",
    "cantonese_elder",
    "organ_worker",
    "midwife_nurse",
    "merchant_trader",
    "aristocrat_dandy",
    "craftsman_artisan",
    "office_worker",
    "customs_clerk",
    "traveler_explorer",
})

NON_MEDICAL_ARCHETYPE_FALLBACKS = frozenset({
    "merchant_trader",
    "aristocrat_dandy",
    "craftsman_artisan",
    "office_worker",
    "customs_clerk",
    "traveler_explorer",
})

ALLOWED_MOODS = frozenset({"neutral", "happy", "shocked", "smug", "annoyed", "panicked"})
ALLOWED_ACTIONS = frozenset({"idle", "talk", "argue", "point", "hold_prop", "panic_wave", "bow", "work_lever", "recoil"})
ALLOWED_PROPS = frozenset({
    "none", "clipboard", "flask", "loupe", "soap_basin", "wrench", "signboard", "paintbrush",
    "teacup", "fan", "bell", "magnet_wand", "ledger_book", "coin_pouch", "suitcase",
    "spyglass", "coffee_cup", "briefcase", "quill_pen", "map_scroll",
    "scroll_edict", "money_bag", "mirror_hand", "gavel_small", "letter_sealed", "lantern",
})
ALLOWED_HATS = frozenset({
    "none", "crown", "top_hat", "tricorn", "beret", "turban",
    "scholar_cap", "hood", "laurel", "bowler", "cap",
})
ALLOWED_FACIAL_HAIR = frozenset({"none", "mustache", "goatee", "full_beard", "mutton_chops"})
ALLOWED_EYEWEAR = frozenset({"none", "round_glasses", "monocle", "sunglasses"})
ALLOWED_BUBBLE_STYLES = frozenset({"speech", "shout", "thought", "whisper"})
ALLOWED_FOLEY_KINDS = frozenset({
    "gavel", "fan_snap", "paper", "whoosh_flip", "rimshot", "stamp_thud", "bell_cue", "record_stop",
})
ALLOWED_PLATE_KINDS = frozenset({"story_plate", "comic_triptych", "comic_panel_set", "parallax_diorama"})
ALLOWED_ATMOSPHERES = frozenset({"dust", "snow", "mist", "sparks", "none"})
ALLOWED_CAMERA_PRESETS = frozenset({
    "push_in",
    "pull_back",
    "pan_follow",
    "rack_focus",
    "comic_sweep",
    "punch_in",
    "impact_shake",
    "tabletop_drift",
})
ALLOWED_TRANSITIONS = frozenset({"none", "page_turn", "curtain_wipe", "origami_cut"})

_LEAD_ORPHAN_RE = re.compile(r"^[的了着把被在而却但也又就才让给这那个条枚只件位名段句项种款次份]+(?=.{3,})")


def _clean_short_text(raw: Any, max_len: int) -> str:
    txt = str(raw or "").strip()
    txt = re.sub(r"\s+", " ", txt)
    return txt[:max_len]


def _sanitize_panel_title(raw: Any) -> str:
    txt = _clean_short_text(raw, 10)
    txt = _LEAD_ORPHAN_RE.sub("", txt).strip()
    return txt[:10]


def _resolve_actor_spec(
    raw_actor: dict[str, Any],
    cast_map: dict[str, dict[str, Any]],
    *,
    is_medical: bool,
    fallback_id: str,
    default_x: float = 0,
    default_facing: str = "right",
) -> dict[str, Any]:
    cast_id = str(raw_actor.get("cast_id") or "").strip()
    base = dict(cast_map.get(cast_id) or {})
    merged = {**base, **raw_actor}

    arch = str(merged.get("archetype") or ("historical_doctor" if is_medical else "merchant_trader")).strip()
    if arch not in ALLOWED_ARCHETYPES:
        arch = "historical_doctor" if is_medical else "merchant_trader"
    if (not is_medical) and arch not in NON_MEDICAL_ARCHETYPE_FALLBACKS:
        arch = "merchant_trader"

    mood = str(merged.get("mood") or "neutral").strip()
    if mood not in ALLOWED_MOODS:
        mood = "neutral"
    action = str(merged.get("action") or "talk").strip()
    if action not in ALLOWED_ACTIONS:
        action = "talk"
    prop = str(merged.get("prop") or "none").strip()
    if prop not in ALLOWED_PROPS:
        prop = "none"
    facing = str(merged.get("facing") or default_facing).strip()
    if facing not in ("left", "right"):
        facing = default_facing

    out: dict[str, Any] = {
        "id": _clean_short_text(merged.get("id") or fallback_id, 40) or fallback_id,
        "archetype": arch,
        "x": float(merged.get("x") if merged.get("x") is not None else default_x),
        "y": float(merged.get("y") if merged.get("y") is not None else 462),
        "facing": facing,
        "mood": mood,
        "action": action,
        "prop": prop,
    }
    if merged.get("variant") in ("a", "b"):
        out["variant"] = merged["variant"]
    if merged.get("walkFromX") is not None:
        out["walkFromX"] = float(merged["walkFromX"])
    if merged.get("walkDuration") is not None:
        out["walkDuration"] = float(merged["walkDuration"])
    if merged.get("scale") is not None:
        out["scale"] = max(0.65, min(1.3, float(merged["scale"])))
    if merged.get("speaking") is not None:
        out["speaking"] = bool(merged["speaking"])
    if merged.get("enterAt") is not None:
        out["enterAt"] = max(0.0, float(merged["enterAt"]))
    if merged.get("label"):
        out["label"] = _clean_short_text(merged["label"], 8)
    if merged.get("coatColor"):
        out["coatColor"] = _clean_short_text(merged["coatColor"], 20)
    if merged.get("accentColor"):
        out["accentColor"] = _clean_short_text(merged["accentColor"], 20)
    if merged.get("hatOverride") in ALLOWED_HATS:
        out["hatOverride"] = merged["hatOverride"]
    if merged.get("facialHair") in ALLOWED_FACIAL_HAIR:
        out["facialHair"] = merged["facialHair"]
    if merged.get("eyewear") in ALLOWED_EYEWEAR:
        out["eyewear"] = merged["eyewear"]
    if merged.get("cape") is not None:
        out["cape"] = bool(merged["cape"])

    raw_bubble = merged.get("speechBubble")
    if isinstance(raw_bubble, dict) and str(raw_bubble.get("text") or "").strip():
        b_style = str(raw_bubble.get("style") or "speech")
        if b_style not in ALLOWED_BUBBLE_STYLES:
            b_style = "speech"
        b_out: dict[str, Any] = {
            "text": _clean_short_text(raw_bubble["text"], 12),
            "style": b_style,
        }
        if raw_bubble.get("at") is not None:
            b_out["at"] = max(0.0, float(raw_bubble["at"]))
        if raw_bubble.get("duration") is not None:
            b_out["duration"] = max(0.6, min(6.0, float(raw_bubble["duration"])))
        if raw_bubble.get("side") in ("left", "right", "top"):
            b_out["side"] = raw_bubble["side"]
        out["speechBubble"] = b_out

    raw_beats = merged.get("beats")
    if isinstance(raw_beats, list) and raw_beats:
        norm_beats: list[dict[str, Any]] = []
        for b in raw_beats[:6]:
            if not isinstance(b, dict) or b.get("at") is None:
                continue
            nb: dict[str, Any] = {"at": max(0.0, float(b["at"]))}
            if b.get("mood") in ALLOWED_MOODS:
                nb["mood"] = b["mood"]
            if b.get("action") in ALLOWED_ACTIONS:
                nb["action"] = b["action"]
            if b.get("prop") in ALLOWED_PROPS:
                nb["prop"] = b["prop"]
            if b.get("facing") in ("left", "right"):
                nb["facing"] = b["facing"]
            if b.get("moveToX") is not None:
                nb["moveToX"] = float(b["moveToX"])
            if b.get("moveDuration") is not None:
                nb["moveDuration"] = max(0.25, float(b["moveDuration"]))
            if b.get("speaking") is not None:
                nb["speaking"] = bool(b["speaking"])
            sb = b.get("speechBubble")
            if isinstance(sb, dict) and str(sb.get("text") or "").strip():
                b_style = str(sb.get("style") or "speech")
                if b_style not in ALLOWED_BUBBLE_STYLES:
                    b_style = "speech"
                sb_out: dict[str, Any] = {
                    "text": _clean_short_text(sb["text"], 12),
                    "style": b_style,
                }
                if sb.get("duration") is not None:
                    sb_out["duration"] = max(0.6, min(6.0, float(sb["duration"])))
                if sb.get("side") in ("left", "right", "top"):
                    sb_out["side"] = sb["side"]
                nb["speechBubble"] = sb_out
            norm_beats.append(nb)
        if norm_beats:
            norm_beats.sort(key=lambda item: float(item["at"]))
            out["beats"] = norm_beats
    return out


def _audit_text_compliance_soft(text: str, warnings: list[str], field: str) -> None:
    if not text:
        return
    issues = narration_text_guard.audit_platform_compliance_text(text, surface=f"director/{field}")
    if issues:
        warnings.append(f"compliance:{field}:{issues[0].get('rule_id', 'flagged')}")


def load_and_validate_director_plan(
    project_dir: Path,
    score_shots: list[dict[str, Any]],
    *,
    is_medical: bool = False,
) -> dict[str, Any] | None:
    """Load `preproduction/narrative_director.json` with forward-compatible Fail-Open normalization."""
    plan_path = Path(project_dir) / "preproduction" / "narrative_director.json"
    if not plan_path.is_file():
        return None
    raw = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None

    warnings: list[str] = []
    valid_shot_ids = {str(s.get("id") or "") for s in score_shots if s.get("id")}
    beat_to_shot_ids: dict[str, list[str]] = {}
    subshot_parent: dict[str, str] = {}
    for s in score_shots:
        sc_sid = str(s.get("id") or "").strip()
        if not sc_sid:
            continue
        bid = str(s.get("beat_id") or "").strip()
        if bid:
            beat_to_shot_ids.setdefault(bid, []).append(sc_sid)
        m_sub = re.match(r"^(S\d+)[a-z]$", sc_sid)
        if m_sub:
            subshot_parent[sc_sid] = m_sub.group(1)
    cast_map: dict[str, dict[str, Any]] = {}
    if isinstance(raw.get("cast"), dict):
        for cid, cspec in raw["cast"].items():
            if isinstance(cspec, dict):
                cast_map[str(cid)] = dict(cspec)

    norm_plates: list[dict[str, Any]] = []
    for pl in raw.get("visual_plates") or []:
        if not isinstance(pl, dict):
            continue
        pid = str(pl.get("plate_id") or "").strip()
        kind = str(pl.get("kind") or "story_plate").strip()
        if not pid:
            continue
        if kind not in ALLOWED_PLATE_KINDS:
            warnings.append(f"unknown_plate_kind:{pid}:{kind}")
            kind = "story_plate"
        norm_plates.append({
            **pl,
            "plate_id": pid,
            "kind": kind,
            "aspect_ratio": str(pl.get("aspect_ratio") or ("16:9" if kind != "comic_triptych" else "16:9")),
        })

    shots_by_id: dict[str, dict[str, Any]] = {}
    raw_by_stem: dict[str, dict[str, Any]] = {}
    raw_by_beat: dict[str, dict[str, Any]] = {}
    for idx, sh in enumerate(raw.get("shots") or []):
        if not isinstance(sh, dict):
            continue
        sid = str(sh.get("shot_id") or "").strip()
        bid_raw = str(sh.get("beat_id") or "").strip()
        is_exact = bool(sid and (not valid_shot_ids or sid in valid_shot_ids))
        is_parent_or_beat = bool(
            (sid and any(parent == sid for parent in subshot_parent.values()))
            or (bid_raw and bid_raw in beat_to_shot_ids)
        )
        if not is_exact and not is_parent_or_beat:
            if sid:
                warnings.append(f"unmatched_shot_id:{sid}")
            continue
        role = str(sh.get("role") or "puppet_skit").strip()
        if role not in ALLOWED_DIRECTOR_ROLES:
            warnings.append(f"unknown_role:{sid}:{role}")
            role = "puppet_skit"
        theme = str(sh.get("backdrop_theme") or "generic_theatre").strip()
        if theme not in ALLOWED_BACKDROP_THEMES:
            theme = "generic_theatre"
        atm = str(sh.get("atmosphere") or "dust").strip()
        if atm not in ALLOWED_ATMOSPHERES:
            atm = "dust"

        entry: dict[str, Any] = {
            **sh,
            "shot_id": sid,
            "role": role,
            "backdrop_theme": theme,
            "atmosphere": atm,
        }
        if sh.get("heading"):
            entry["heading"] = _clean_short_text(sh["heading"], 20)
            _audit_text_compliance_soft(entry["heading"], warnings, f"{sid}.heading")
        if sh.get("stage_heading"):
            entry["stage_heading"] = _clean_short_text(sh["stage_heading"], 26)
        if sh.get("stamp_text"):
            entry["stamp_text"] = _clean_short_text(sh["stamp_text"], 6)
        if sh.get("evidence_metric"):
            entry["evidence_metric"] = _clean_short_text(sh["evidence_metric"], 14)
        if sh.get("metric_label"):
            entry["metric_label"] = _clean_short_text(sh["metric_label"], 10)
        if sh.get("target_duration_sec") is not None:
            entry["target_duration_sec"] = max(2.0, float(sh["target_duration_sec"]))
        if sh.get("max_duration_sec") is not None:
            entry["max_duration_sec"] = max(2.0, float(sh["max_duration_sec"]))

        # Normalize actors list
        if isinstance(sh.get("actors"), list):
            default_xs = (640,) if len(sh["actors"]) == 1 else (470, 810) if len(sh["actors"]) == 2 else (410, 640, 870)
            norm_actors = []
            for ai, act_raw in enumerate(sh["actors"][:4]):
                if not isinstance(act_raw, dict):
                    continue
                dx = default_xs[min(ai, len(default_xs) - 1)]
                df = "right" if ai % 2 == 0 else "left"
                norm_actors.append(
                    _resolve_actor_spec(
                        act_raw,
                        cast_map,
                        is_medical=is_medical,
                        fallback_id=f"{sid}_a{ai + 1}",
                        default_x=dx,
                        default_facing=df,
                    )
                )
                if norm_actors[-1].get("speechBubble"):
                    _audit_text_compliance_soft(norm_actors[-1]["speechBubble"]["text"], warnings, f"{sid}.bubble")
            entry["actors"] = norm_actors

        if isinstance(sh.get("side_actor"), dict):
            entry["side_actor"] = _resolve_actor_spec(
                sh["side_actor"],
                cast_map,
                is_medical=is_medical,
                fallback_id=f"{sid}_side",
                default_x=1010,
                default_facing="left",
            )

        # Normalize comic panels
        if isinstance(sh.get("panels"), list):
            norm_panels: list[dict[str, Any]] = []
            for pi, p_raw in enumerate(sh["panels"][:3]):
                if not isinstance(p_raw, dict):
                    continue
                p_out: dict[str, Any] = {
                    **p_raw,
                    "id": _clean_short_text(p_raw.get("id") or f"{sid}_p{pi + 1}", 40),
                    "backdropTheme": p_raw.get("backdropTheme") if p_raw.get("backdropTheme") in ALLOWED_BACKDROP_THEMES else theme,
                }
                if p_raw.get("title"):
                    p_out["title"] = _sanitize_panel_title(p_raw["title"])
                    _audit_text_compliance_soft(p_out["title"], warnings, f"{sid}.p{pi + 1}.title")
                if p_raw.get("speechBubble"):
                    p_out["speechBubble"] = _clean_short_text(p_raw["speechBubble"], 9)
                if isinstance(p_raw.get("actor"), dict):
                    p_out["actor"] = _resolve_actor_spec(
                        p_raw["actor"],
                        cast_map,
                        is_medical=is_medical,
                        fallback_id=f"{sid}_pa{pi + 1}",
                        default_x=0,
                        default_facing="right" if pi != 1 else "left",
                    )
                norm_panels.append(p_out)
            entry["panels"] = norm_panels

        # Normalize split contrast halves
        for half_key, df in (("left", "right"), ("right", "left")):
            half_raw = sh.get(half_key)
            if isinstance(half_raw, dict):
                h_out = {**half_raw}
                h_out["header"] = _clean_short_text(half_raw.get("header") or "", 12)
                if half_raw.get("caption"):
                    h_out["caption"] = _clean_short_text(half_raw["caption"], 14)
                if half_raw.get("badge"):
                    h_out["badge"] = _clean_short_text(half_raw["badge"], 6)
                if half_raw.get("backdropTheme") not in ALLOWED_BACKDROP_THEMES:
                    h_out["backdropTheme"] = theme
                if isinstance(half_raw.get("actor"), dict):
                    h_out["actor"] = _resolve_actor_spec(
                        half_raw["actor"],
                        cast_map,
                        is_medical=is_medical,
                        fallback_id=f"{sid}_{half_key}_actor",
                        default_x=0,
                        default_facing=df,
                    )
                entry[half_key] = h_out

        # Normalize callouts
        if isinstance(sh.get("callouts"), list):
            entry["callouts"] = [
                {
                    "xRatio": max(0.08, min(0.92, float(co.get("xRatio", 0.5)))),
                    "yRatio": max(0.14, min(0.86, float(co.get("yRatio", 0.45)))),
                    "label": _clean_short_text(co.get("label") or "", 12),
                    **({"at": max(0.0, float(co["at"]))} if co.get("at") is not None else {}),
                    **({"accent": _clean_short_text(co["accent"], 20)} if co.get("accent") else {}),
                }
                for co in sh["callouts"][:4]
                if isinstance(co, dict) and str(co.get("label") or "").strip()
            ]

        # Normalize optional camera override (Fail-Open)
        cam_raw = sh.get("camera")
        if isinstance(cam_raw, dict):
            cam_preset = str(cam_raw.get("preset") or "").strip()
            if cam_preset in ALLOWED_CAMERA_PRESETS:
                cam_out: dict[str, Any] = {"preset": cam_preset}
                for num_k, lo, hi in (
                    ("zoom", 1.0, 1.48),
                    ("zoom_to", 1.0, 1.48),
                    ("focus_x_ratio", 0.05, 0.95),
                    ("focus_y_ratio", 0.05, 0.95),
                    ("punch_at", 0.0, 30.0),
                    ("drift_x", 0.0, 80.0),
                ):
                    if cam_raw.get(num_k) is not None:
                        try:
                            cam_out[num_k] = max(lo, min(hi, float(cam_raw[num_k])))
                        except (TypeError, ValueError):
                            pass
                entry["camera"] = cam_out
            elif cam_preset:
                warnings.append(f"unknown_camera_preset:{sid}:{cam_preset}")
                entry.pop("camera", None)
            else:
                entry.pop("camera", None)

        # Normalize optional transition_in override (Fail-Open)
        tr_raw = sh.get("transition_in")
        if isinstance(tr_raw, dict):
            tr_kind = str(tr_raw.get("kind") or "none").strip()
            if tr_kind in ALLOWED_TRANSITIONS:
                tr_out: dict[str, Any] = {"kind": tr_kind}
                if tr_raw.get("duration") is not None:
                    try:
                        tr_out["duration"] = max(0.18, min(0.50, float(tr_raw["duration"])))
                    except (TypeError, ValueError):
                        pass
                tr_dir = str(tr_raw.get("direction") or "").strip()
                if tr_dir in ("left", "right"):
                    tr_out["direction"] = tr_dir
                entry["transition_in"] = tr_out
            else:
                warnings.append(f"unknown_transition_kind:{sid}:{tr_kind}")
                entry.pop("transition_in", None)

        # Normalize foley cues
        if isinstance(sh.get("foley"), list):
            entry["foley"] = [
                {
                    "event": _clean_short_text(f.get("event") or f"cue_{fi}", 32),
                    "kind": str(f.get("kind")) if f.get("kind") in ALLOWED_FOLEY_KINDS else "paper",
                    "at": max(0.0, float(f.get("at", 0.25))),
                    "gain": max(0.2, min(1.3, float(f.get("gain", 0.9)))),
                }
                for fi, f in enumerate(sh["foley"][:4])
                if isinstance(f, dict)
            ]

        if sid:
            raw_by_stem[sid] = entry
        if bid_raw:
            raw_by_beat[bid_raw] = entry
        if is_exact and sid:
            shots_by_id[sid] = entry

    # Audio-decoupling fallback: map beat_id bindings & inherit parent shot directives for subdivided subshots (e.g. S03a/S03b -> S03)
    for sc_sh in score_shots:
        sc_sid = str(sc_sh.get("id") or "").strip()
        if not sc_sid:
            continue
        if sc_sid in shots_by_id:
            if sc_sh.get("subshot_index") is not None:
                shots_by_id[sc_sid]["subshot_index"] = int(sc_sh["subshot_index"])
            if sc_sh.get("subshot_total") is not None:
                shots_by_id[sc_sid]["subshot_total"] = int(sc_sh["subshot_total"])
            continue
        sc_bid = str(sc_sh.get("beat_id") or "").strip()
        sc_parent = str(sc_sh.get("parent_shot_id") or "").strip()
        extra_sub = {}
        if sc_sh.get("subshot_index") is not None:
            extra_sub["subshot_index"] = int(sc_sh["subshot_index"])
        if sc_sh.get("subshot_total") is not None:
            extra_sub["subshot_total"] = int(sc_sh["subshot_total"])
        if sc_parent and sc_parent in raw_by_stem:
            shots_by_id[sc_sid] = {**raw_by_stem[sc_parent], "shot_id": sc_sid, "inherited_from": sc_parent, **extra_sub}
        elif sc_bid and sc_bid in raw_by_beat:
            shots_by_id[sc_sid] = {**raw_by_beat[sc_bid], "shot_id": sc_sid, "inherited_from": f"beat:{sc_bid}", **extra_sub}
        elif sc_sid in subshot_parent and subshot_parent[sc_sid] in raw_by_stem:
            p_sid = subshot_parent[sc_sid]
            shots_by_id[sc_sid] = {**raw_by_stem[p_sid], "shot_id": sc_sid, "inherited_from": p_sid, **extra_sub}

    return {
        "schema": str(raw.get("schema") or "opl.narrative_director.v1"),
        "style_bible": str(raw.get("style_bible") or DEFAULT_STORYBOOK_STYLE_BIBLE).strip(),
        "cast": cast_map,
        "acts": raw.get("acts") if isinstance(raw.get("acts"), list) else [],
        "visual_plates": norm_plates,
        "shots_by_id": shots_by_id,
        "warnings": warnings,
        "source_path": str(plan_path),
    }


def suggest_story_plates_from_director(
    director_doc: dict[str, Any],
    *,
    style_bible: str | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic text-free generation specs from a validated director plan."""
    bible = (style_bible or director_doc.get("style_bible") or DEFAULT_STORYBOOK_STYLE_BIBLE).strip()
    no_text_guard = "NO TEXT, NO LETTERS, NO NUMBERS, NO CAPTIONS, NO SPEECH BUBBLES, NO SIGNAGE, NO WATERMARKS."
    out: list[dict[str, Any]] = []
    for pl in director_doc.get("visual_plates") or []:
        pid = str(pl.get("plate_id") or "").strip()
        kind = str(pl.get("kind") or "story_plate").strip()
        if not pid:
            continue
        base_prompt = str(pl.get("prompt_en") or "").strip()
        spec: dict[str, Any] = {
            "plate_id": pid,
            "kind": kind,
            "aspect_ratio": str(pl.get("aspect_ratio") or "16:9"),
            "prompt_en": f"{base_prompt}. {bible} {no_text_guard}".strip(),
        }
        if kind == "comic_triptych":
            spec["target_assets"] = [f"{pid}_p1", f"{pid}_p2", f"{pid}_p3"]
            spec["raw_path"] = f"preproduction/story_plates/raw/{pid}.png"
        elif kind == "comic_panel_set":
            p_prompts = pl.get("panel_prompts_en") or []
            spec["panel_prompts_en"] = [
                f"{str(pp).strip()}. {bible} {no_text_guard}".strip()
                for pp in p_prompts[:3]
            ]
            spec["target_assets"] = [f"{pid}_p{i + 1}" for i in range(max(1, len(p_prompts[:3])))]
            spec["raw_paths"] = [
                f"preproduction/story_plates/raw/{pid}_p{i + 1}.png"
                for i in range(max(1, len(p_prompts[:3])))
            ]
        elif kind == "parallax_diorama":
            bg_p = str(pl.get("bg_clean_prompt_en") or "").strip()
            spec["bg_clean_prompt_en"] = (
                f"{bg_p}. Maintain IDENTICAL framing, lighting, horizon line, colors, and architecture. {no_text_guard}"
                if bg_p
                else f"Edit the reference image to REMOVE all foreground characters, boats, and close foreground objects completely, reconstructing the clean uninterrupted background architecture, sky, and water/ground behind them. Maintain IDENTICAL framing, lighting, colors, and perspective. {no_text_guard}"
            )
            bg_far_p = str(pl.get("bg_far_prompt_en") or "").strip()
            spec["bg_far_prompt_en"] = (
                f"{bg_far_p}. Maintain IDENTICAL framing, lighting, horizon line, palette, and cotton paper texture. {no_text_guard}"
                if bg_far_p
                else f"Edit the reference image to REMOVE ONLY all midground buildings, pillars, furniture, trees, lamps, arches, and secondary props completely, reconstructing ONLY the clean distant background sky, horizon, distant hills, or far room wall behind them. Maintain IDENTICAL framing, lighting, palette, and paper texture. {no_text_guard}"
            )
            spec["raw_path"] = f"preproduction/story_plates/raw/{pid}.png"
            spec["bg_clean_raw_path"] = f"preproduction/story_plates/raw/{pid}_bg_clean.png"
            spec["bg_far_raw_path"] = f"preproduction/story_plates/raw/{pid}_bg_far.png"
            spec["target_assets"] = [f"{pid}_bg", f"{pid}_mid", f"{pid}_fg"]
        else:
            spec["raw_path"] = f"preproduction/story_plates/raw/{pid}.png"
            spec["target_assets"] = [pid]
        if pl.get("reference_plate_id"):
            spec["reference_plate_id"] = str(pl["reference_plate_id"])
        out.append(spec)
    return out
