#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail-closed Anti-PPT Structural Gate & Authentic 50-Point Visual/Motion Evaluator
for `opl-autocast` and `med-autocast`.

Eliminates the 7 root causes of slideshow/PPT & stage-typography degeneration:
1. Storyboard & silent-read contract (`preproduction/storyboard.json`, `autocast_storyboard/v2`)
2. Bans `bi % N` 3-column ChecklistCard slot templates (`<= 20%` ChecklistCard cap, 0 consecutive, 0 duplicate labels)
3. Enforces 2.5D `depth: "theatre"` parallax (`depth: "flat"` capped at `<= 25%`) & real `camera(ctx)` choreography (`>= 70%`)
4. Bans fake `AUTO_SUBSHOTS` cloned render functions & enforces real multi-apparatus / `actions.ts` physical motion
5. Enforces dynamic puppet blocking variety (walk-ins, left/right counter-blocking, desk close-ups, and `>= 20%` offstage full-bleed shots)
6. Fail-closed stage typography & layout hygiene: bans leaked placeholder strings (`Verified Contrast #`, `Key Mechanism #`, `对照线索·第`, `核心物证·第`), dummy badge codes (`KEY`, `STAR`, `OBS`), internal stage-craft recipe titles (`1:1 剪纸叠化`, `Global Hook:`), unbalanced quotes, and bottom `drawFittedStageNote` overlapping object tags.
7. Computes an authentic, earned 50-point visual & temporal-motion QA report (`qa/visual_review_report.json`) bound to `video_sha256`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.probabilistic_profiles import load_stage_constraints as _v4_load_stage_constraints, get_stage_section as _v4_get_stage_section
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import hashlib
import json
import math
import os
import uuid
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

PHYSICAL_MECHANISM_TOKENS = (
    "drawOpenChronicleCodex",
    "drawUnfoldingExpeditionMap",
    "drawArticulatedBalanceScale",
    "drawPeelingStrataCutaway",
    "drawMagnifyingLoupeInspection",
    "drawUnrollingChronologyScroll",
    "drawSplitWorldTornCompare",
    "drawCausalDominoWorkbench",
    "drawDetectiveEvidenceBoard",
    "drawKineticDialAndRevealStage",
    "drawEvidenceDossierCard",
    "drawArticulatedRig",
    "drawComposableAssembly",
    "drawStoryPuppetTheatreStage",
    "drawComicPanelStrip",
    "drawChapterScrollInterlude",
    "actStoryPuppetVignette",
    "drawComicFxBadge",
    "drawNarrativePointCard",
    "drawStoryMapRoute",
    "drawSplitContrastStage",
    "drawArtifactLedgerBoard",
    "drawIllustratedStoryStage",
    "drawParallaxDioramaStage",
    "turnPage",
    "unfoldMap",
    "tearSheet",
    "foldPanel",
    "liftCorner",
    "pullStrip",
    "unrollTape",
    "wrapAround",
    "cutOpen",
    "penStroke",
    "dropSheet",
    "drawPapercutClinicFullRoom",
    "freeform_custom_canvas",
)

CHECKLIST_CALL_RE = re.compile(r"\b(?:drawFittedChecklistCard|checklistCard)\s*\(")
DEPTH_FLAT_RE = re.compile(r'(?:\bdepth|"depth")\s*:\s*(?:"flat"|\'flat\'|0(?![.\d]))')
DEPTH_THEATRE_RE = re.compile(r'(?:\bdepth|"depth")\s*:\s*(?:"theatre"|\'theatre\'|0\.[5-9]\d*|1(?:\.\d+)?)')
CAMERA_PROP_RE = re.compile(r'(?:\bcamera|"camera")\s*(?::|\()')
FAKE_SUBSHOT_RE = re.compile(r"AUTO_SUBSHOTS|shots\.find\(\(s\)\s*=>\s*s\.id\s*===")
BESPOKE_CANVAS_CALL_RE = re.compile(r'\b((?:drawBespoke|drawCustom|renderFreeform|drawProcedural)[A-Z]\w*)(?:\s*\(|")')
RAW_CANVAS_DRAW_RE = re.compile(r"\b(?:g|ctx)\.(?:bezierCurveTo|quadraticCurveTo|arc|ellipse|clip)\s*\(")
HEADING_STRING_RE = re.compile(r'\bdrawFittedStageHeading\s*\(\s*c\s*,\s*(?:"([^"]*)"|\'([^\']*)\')')
STAGE_TEXT_CALL_RE = re.compile(
    r'\b(?:drawFittedStageHeading|drawAnchoredObjectTag|drawFittedStageNote|drawTopScholarlyNote|drawFittedPillTag|drawFittedChecklistCard)\s*\(\s*c\s*,\s*(?:"([^"]*)"|\'([^\']*)\')(?:\s*,\s*(?:"([^"]*)"|\'([^\']*)\'))?'
)
OBJECT_TAG_PROP_RE = re.compile(
    r'(?:\b|")(?:leftTag|rightTag|tagA|tagB|tagPrimary|tagSecondary|tagVessel|tagPort|tagDeep|tagSurface|tagOre|tagCast|tagScript|tagCognate|tagInflow|tagOrgan|tagShield|tagTrigger|clueTag|contextTag|centralTag|surfaceTag|deepTag|tag)(?:")?\s*:\s*(?:"([^"]*)"|\'([^\']*)\')'
)
BADGE_PROP_RE = re.compile(
    r'(?:\b|")badge[A-Za-z]*(?:")?\s*:\s*(?:"([^"]+)"|\'([^\']+)\')'
)
BOTTOM_STAGE_NOTE_RE = re.compile(
    r"\bdrawFittedStageNote\s*\(\s*c\s*,\s*(?:\"[^\"]*\"|'[^']*'|[^,]+)\s*,\s*[-+]?\d+(?:\.\d+)?\s*,\s*(4[3-9]\d|5\d\d)\b"
)
PLACEHOLDER_LEAK_RE = re.compile(
    r"(?i)\b(?:verified\s+con(?:trast|tact)|key\s+mechanism)\b(?:\s*#\s*\d+)?"
    r"|对照线索\s*[·:：#]?\s*第?\s*\d+\s*幕?"
    r"|核心物证\s*[·:：#]?\s*第?\s*\d+\s*幕?"
    r"|1\s*:\s*1\s*剪纸(?:叠化)?"
    r"|^(?:global\s+hook|opening\s+hook|closing\s+resonance|closing\s*&\s*episode\s*\d+\s*teaser|episode\s*\d+\s*teaser)\s*:"
)
DUMMY_BADGE_RE = re.compile(
    r"^(?:KEY|STAR|OBS|SEA|PORT|LAYER|TOP|GRID|LOAD|RAW|CAST|TONE|ROOT|BP|MMHG|IN|OUT|GUARD|RISK)$"
)
NARRATIVE_STORYTELLER_MODES = frozenset({
    "solo_storyteller",
    "cantonese_storyteller",
    "sindarin_storyteller",
    "solo_polyglot_storyteller",
    "solo_fieldwork_flaneur",
})
LEGACY_PAPER_COLLAGE_ACTOR_RE = re.compile(
    r"\b(?:dr_mie_acting_v2|dr_mie_acting_consult_v1|dr_mie_walk_cycle_v2|dr_mie_consult_20261112|drawActorAtlas|drawActorWalk|atlasFromSequence)\b"
)
SKELETAL_PUPPET_DRIVER_RE = re.compile(
    r'\b(?:actStagePuppet|drawPuppetRig|solvePuppetPose|actStoryPuppetVignette)\b|"puppet"\s*:'
)
NARRATIVE_STANDUP_MODES = frozenset({"solo_standup", "solo_standup_social"})
NARRATIVE_FILLER_TAG_RE = re.compile(
    r"(?:我是\s*Dr\.?\s*咩|醒木一拍|各位好|大家好|欢迎回到|欢迎来到|今天咱们聊聊|咱们先把时间拨回|啥也没吃|听着是不是|先问大家|且听下回)"
)
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
LETTER_OR_CJK_RE = re.compile(r"[A-Za-z\u4e00-\u9fff]")
TAG_STRING_RE = re.compile(
    r'\b(?:drawFittedChecklistCard|checklistCard|drawAnchoredObjectTag)\s*\(\s*c\s*,\s*(?:"([^"]+)"|\'([^\']+)\')(?:\s*,\s*(?:"([^"]+)"|\'([^\']+)\'))?'
)


_APOSTROPHE_IN_WORD_RE = re.compile(r"(?<=[A-Za-z0-9])'(?=[A-Za-z0-9])")


def _has_unbalanced_quotes(text: str) -> bool:
    if not text:
        return False
    if text.count("“") != text.count("”"):
        return True
    if text.count("《") != text.count("》"):
        return True
    if text.count("（") != text.count("）"):
        return True
    if text.count("(") != text.count(")"):
        return True
    if text.count('"') % 2 != 0:
        return True
    masked_sq = _APOSTROPHE_IN_WORD_RE.sub("", text)
    if masked_sq.count("'") % 2 != 0 or masked_sq.startswith("' ") or masked_sq.endswith(" '"):
        return True
    return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _split_shot_blocks(ts_source: str) -> list[tuple[str, str]]:
    """Extract `(shot_id, block_source)` pairs from `episodeshots.ts` / `shots.ts`."""
    matches = list(re.finditer(r'(?:\bid|"id")\s*:\s*["\'](S\d+[a-z]?)["\']', ts_source))
    blocks: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        sid = m.group(1)
        start = max(0, ts_source.rfind("{", 0, m.start()))
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(ts_source)
        blocks.append((sid, ts_source[start:end]))
    return blocks


def audit_project_anti_ppt(project_dir: Path) -> dict[str, Any]:
    """Static & structural Anti-PPT verification across `score.json`, `storyboard.json`, and `src/*.ts`."""
    pdir = project_dir.resolve()
    violations: list[dict[str, Any]] = []
    warnings: list[str] = []

    score_p = pdir / "score.json"
    if not score_p.is_file():
        return {
            "ok": False,
            "project": str(pdir),
            "violations": [{"code": "missing_score_json", "message": "score.json missing"}],
        }
    score = json.loads(score_p.read_text(encoding="utf-8"))
    score_shots = score.get("shots") or []
    shot_cnt = len(score_shots)
    if shot_cnt < 4:
        violations.append({"code": "too_few_shots", "message": f"Expected >= 4 shots, found {shot_cnt}"})

    # 1. Storyboard & Shot Recipe v2 / Multi-Engine v3 Check
    sb_p = pdir / "preproduction/storyboard.json"
    sb_shots_by_id: dict[str, dict[str, Any]] = {}
    sb_leaks: list[str] = []
    narrative_filler_leaks: list[str] = []
    is_v3_storyboard = False
    format_mode = "standard"
    director_profile = "standard"
    v3_papercut_shot_ids: set[str] = set()
    v3_non_papercut_mechanisms: set[str] = set()
    if not sb_p.is_file():
        violations.append({
            "code": "missing_storyboard_v2",
            "message": "Missing preproduction/storyboard.json (autocast_storyboard/v2); skipped storyboarding step!",
        })
    else:
        sb = json.loads(sb_p.read_text(encoding="utf-8"))
        sb_schema = sb.get("schema")
        if sb_schema not in ("autocast_storyboard/v2", "autocast_storyboard/v3"):
            violations.append({
                "code": "invalid_storyboard_schema",
                "message": f"Expected schema 'autocast_storyboard/v2' or 'autocast_storyboard/v3', got {sb_schema!r}",
            })
        is_v3_storyboard = sb_schema == "autocast_storyboard/v3"
        format_mode = str(sb.get("format_mode") or "standard").strip() or "standard"
        director_profile = str(sb.get("director_profile") or (
            "narrative_storyteller"
            if format_mode in NARRATIVE_STORYTELLER_MODES
            else "narrative_standup"
            if format_mode in NARRATIVE_STANDUP_MODES
            else "standard"
        )).strip() or "standard"
        min_sr_len = 8 if is_v3_storyboard else 10
        root_eng = str(sb.get("engine_id") or "papercut_theatre").strip() or "papercut_theatre"
        for s_item in sb.get("shots") or []:
            sid = str(s_item.get("shot_id") or "")
            sb_shots_by_id[sid] = s_item
            if len(str(s_item.get("silent_read") or "").strip()) < min_sr_len:
                violations.append({
                    "code": "empty_silent_read",
                    "shot_id": sid,
                    "message": f"Shot recipe must define a concrete mute/text-free visual event (`silent_read` >= {min_sr_len} chars).",
                })
            if is_v3_storyboard:
                s_eng = str(s_item.get("engine_override") or "").strip()
                if not s_eng and s_item.get("visual_kind"):
                    vk = str(s_item.get("visual_kind") or "").strip()
                    s_eng = "papercut_theatre" if vk == "papercut_story" else f"route:{vk}"
                s_eng = s_eng or root_eng
                if s_eng == "papercut_theatre":
                    v3_papercut_shot_ids.add(sid)
                else:
                    v3_non_papercut_mechanisms.add(
                        f"engine:{s_eng}:{s_item.get('visual_kind') or s_item.get('visual_mechanism') or sid}"
                    )
            else:
                if not s_item.get("camera_mode") or s_item.get("camera_mode") == "static_flat":
                    warnings.append(f"{sid}:static_camera_mode")
            for txt_val in [s_item.get("heading"), *(s_item.get("object_tags") or [])]:
                s_txt = str(txt_val or "").strip()
                if not s_txt:
                    continue
                if PLACEHOLDER_LEAK_RE.search(s_txt) or _has_unbalanced_quotes(s_txt):
                    sb_leaks.append(f"{sid}:{s_txt[:34]}")
            if format_mode in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES):
                for tag_val in (s_item.get("object_tags") or []):
                    t_str = str(tag_val or "").strip()
                    if t_str and NARRATIVE_FILLER_TAG_RE.search(t_str):
                        narrative_filler_leaks.append(f"{sid}:{t_str[:24]}")
        missing_sb_ids = [s["id"] for s in score_shots if s["id"] not in sb_shots_by_id]
        if missing_sb_ids:
            violations.append({
                "code": "incomplete_storyboard_shots",
                "message": f"storyboard.json missing shot recipes for: {missing_sb_ids[:6]}",
            })

    # 1b. Transparent RGBA Cutout Prop Integrity Check
    am_p = pdir / "asset_manifest.json"
    if am_p.is_file():
        try:
            am_doc = json.loads(am_p.read_text(encoding="utf-8"))
            bad_props: list[str] = []
            for a_item in am_doc.get("assets") or []:
                aid = str(a_item.get("asset_id") or a_item.get("id") or "")
                vlayer = str(a_item.get("visual_layer") or "")
                if (
                    not aid
                    or "fullbody" in aid
                    or "puppet" in aid
                    or vlayer in (
                        "character",
                        "environment",
                        "backdrop",
                        "story_plate",
                        "comic_panel",
                        "parallax_bg",
                        "parallax_mid",
                        "parallax_fg",
                    )
                    or str(a_item.get("source") or "") == "narrative_plate_studio"
                ):
                    continue
                ab = a_item.get("alpha_bounds")
                w = a_item.get("width")
                h = a_item.get("height")
                src_s = str(a_item.get("source") or "")
                if (
                    (isinstance(ab, list) and len(ab) == 4 and w and h and ab == [0, 0, w, h])
                    or "/keyframes/" in src_s
                    or re.search(r"-(?:dark|light|color)$", aid)
                ):
                    bad_props.append(aid)
            if bad_props:
                violations.append({
                    "code": "non_cutout_or_opaque_prop",
                    "message": f"Opaque full-frame keyframe or QA test render staged as 2.5D prop (require transparent RGBA papercut cutouts): {bad_props[:5]}",
                })
        except Exception:
            pass

    # 2. TypeScript Scene Code Anti-PPT & Layout/Placeholder Inspection
    ts_candidates = [pdir / "src/episodeshots.ts", pdir / "src/shots.ts"]
    ts_files = [p for p in ts_candidates if p.is_file()] or sorted((pdir / "src").glob("*.ts"))
    combined_ts = "\n".join(p.read_text(encoding="utf-8") for p in ts_files)

    if FAKE_SUBSHOT_RE.search(combined_ts):
        violations.append({
            "code": "fake_cloned_subshots_banned",
            "message": "Detected AUTO_SUBSHOTS cloned render() workaround; author genuine distinct visual shots instead.",
        })

    shot_blocks = _split_shot_blocks(combined_ts)
    flat_shots: list[str] = []
    camera_shots: list[str] = []
    checklist_shots: list[str] = []
    consecutive_checklists: list[tuple[str, str]] = []
    mechanisms_used: set[str] = set()
    label_texts_by_shot: list[tuple[str, str]] = []
    note_tag_overlap_shots: list[str] = []

    prev_had_checklist = False
    prev_sid = ""
    for sid, blk in shot_blocks:
        is_flat = bool(DEPTH_FLAT_RE.search(blk))
        if is_flat:
            flat_shots.append(sid)
        if CAMERA_PROP_RE.search(blk):
            camera_shots.append(sid)
        has_cl = bool(CHECKLIST_CALL_RE.search(blk))
        if has_cl:
            checklist_shots.append(sid)
            if prev_had_checklist:
                consecutive_checklists.append((prev_sid, sid))
        prev_had_checklist = has_cl
        prev_sid = sid

        for mech in PHYSICAL_MECHANISM_TOKENS:
            if mech in blk:
                mechanisms_used.add(mech)

        for bm in BESPOKE_CANVAS_CALL_RE.finditer(blk):
            mechanisms_used.add(f"bespoke:{bm.group(1)}")
        sb_item = sb_shots_by_id.get(sid) or {}
        sb_mech = str(sb_item.get("visual_mechanism") or "").strip()
        if sb_mech.startswith(("freeform_canvas:", "bespoke_canvas:")):
            if RAW_CANVAS_DRAW_RE.search(blk) or BESPOKE_CANVAS_CALL_RE.search(blk):
                mechanisms_used.add(sb_mech)

        if BOTTOM_STAGE_NOTE_RE.search(blk) and (
            "drawAnchoredObjectTag" in blk
            or any(t in blk for t in PHYSICAL_MECHANISM_TOKENS)
            or bool(BESPOKE_CANVAS_CALL_RE.search(blk))
        ):
            note_tag_overlap_shots.append(sid)

        for m in TAG_STRING_RE.finditer(blk):
            g1 = m.group(1) or m.group(2) or ""
            g2 = m.group(3) or m.group(4) or ""
            full_lbl = (g2 if len(g2) > len(g1) else g1).strip()
            if len(full_lbl) >= 8:
                label_texts_by_shot.append((sid, full_lbl))
        for om in OBJECT_TAG_PROP_RE.finditer(blk):
            olbl = (om.group(1) if om.group(1) is not None else om.group(2) or "").strip()
            if len(olbl) >= 8:
                label_texts_by_shot.append((sid, olbl))

    if note_tag_overlap_shots:
        violations.append({
            "code": "overlapping_stage_note_and_tags",
            "message": f"Bottom drawFittedStageNote (y >= 430) overlaps apparatus object tags in shots: {note_tag_overlap_shots[:5]}",
        })

    if is_v3_storyboard:
        mechanisms_used.update(v3_non_papercut_mechanisms)

    enforce_papercut_ts_rules = (not is_v3_storyboard) or (len(v3_papercut_shot_ids) >= 4 and len(shot_blocks) > 0)
    if enforce_papercut_ts_rules:
        if is_v3_storyboard:
            pc_blocks = [sb_pair for sb_pair in shot_blocks if sb_pair[0] in v3_papercut_shot_ids] or shot_blocks
            pc_ids = {sb_pair[0] for sb_pair in pc_blocks}
            denom = max(1, len(pc_blocks))
            flat_ratio = len([s for s in flat_shots if s in pc_ids]) / denom
            camera_ratio = len([s for s in camera_shots if s in pc_ids]) / denom
            checklist_ratio = len([s for s in checklist_shots if s in pc_ids]) / denom
        else:
            denom = max(1, len(shot_blocks) or shot_cnt)
            flat_ratio = len(flat_shots) / denom
            camera_ratio = len(camera_shots) / denom
            checklist_ratio = len(checklist_shots) / denom

        if flat_ratio > 0.25:
            violations.append({
                "code": "excessive_flat_depth",
                "message": f"depth:'flat' used on {len(flat_shots)}/{denom} shots ({flat_ratio:.0%} > 25% cap). Enable 2.5D 'theatre' parallax.",
            })

        if camera_ratio < 0.70:
            violations.append({
                "code": "insufficient_camera_choreography",
                "message": f"Active camera(ctx) defined on only {len(camera_shots)}/{denom} shots ({camera_ratio:.0%} < 70% minimum).",
            })

        if checklist_ratio > 0.20:
            violations.append({
                "code": "ppt_checklist_overload",
                "message": f"ChecklistCard used on {len(checklist_shots)}/{denom} shots ({checklist_ratio:.0%} > 20% cap).",
            })

        if consecutive_checklists:
            violations.append({
                "code": "consecutive_checklist_cards",
                "message": f"Consecutive ChecklistCard slides banned: {consecutive_checklists[:4]}",
            })
    else:
        denom = max(1, shot_cnt)
        flat_ratio = 0.0
        camera_ratio = 1.0
        checklist_ratio = 0.0

    # Duplicate card/callout text check across shots
    seen_labels: dict[str, str] = {}
    dup_labels: list[str] = []
    for sid, lbl in label_texts_by_shot:
        prior_sid = seen_labels.get(lbl)
        if prior_sid and prior_sid != sid:
            dup_labels.append(f"{prior_sid}=={sid}:{lbl[:22]}")
        else:
            seen_labels[lbl] = sid
    if dup_labels:
        violations.append({
            "code": "duplicate_card_text_across_shots",
            "message": f"Copy-pasted card/tag text across shots: {dup_labels[:4]}",
        })

    # Placeholder, dummy badge, recipe heading, unbalanced quote & pure-English CJK leak checks
    style_id_str = str((score.get("style") or {}).get("styleId") or "")
    is_pure_en_stage = style_id_str == "papercut_theatre_en"
    if sb_p.is_file():
        try:
            if json.loads(sb_p.read_text(encoding="utf-8")).get("language_mode") == "pure_en":
                is_pure_en_stage = True
        except Exception:
            pass

    degenerate_texts: list[str] = []
    cjk_leaks: list[str] = []
    placeholder_leaks: list[str] = list(sb_leaks)

    for hm in HEADING_STRING_RE.finditer(combined_ts):
        h_val = (hm.group(1) if hm.group(1) is not None else hm.group(2) or "").strip()
        if not LETTER_OR_CJK_RE.search(h_val):
            degenerate_texts.append(f"heading:{h_val!r}")
        if PLACEHOLDER_LEAK_RE.search(h_val) or _has_unbalanced_quotes(h_val):
            placeholder_leaks.append(f"heading:{h_val[:36]}")

    for sm in STAGE_TEXT_CALL_RE.finditer(combined_ts):
        s1 = (sm.group(1) if sm.group(1) is not None else sm.group(2) or "").strip()
        s2 = (sm.group(3) if sm.group(3) is not None else sm.group(4) or "").strip()
        for sv in (s1, s2):
            if not sv:
                continue
            if not LETTER_OR_CJK_RE.search(sv) and not sv.isdigit():
                degenerate_texts.append(sv)
            if is_pure_en_stage and CJK_CHAR_RE.search(sv):
                cjk_leaks.append(sv[:24])
            if PLACEHOLDER_LEAK_RE.search(sv) or _has_unbalanced_quotes(sv):
                placeholder_leaks.append(sv[:36])

    for om in OBJECT_TAG_PROP_RE.finditer(combined_ts):
        ov = (om.group(1) if om.group(1) is not None else om.group(2) or "").strip()
        if not ov:
            continue
        if is_pure_en_stage and CJK_CHAR_RE.search(ov):
            cjk_leaks.append(ov[:24])
        if PLACEHOLDER_LEAK_RE.search(ov) or _has_unbalanced_quotes(ov):
            placeholder_leaks.append(ov[:36])

    for bm in BADGE_PROP_RE.finditer(combined_ts):
        bv = (bm.group(1) if bm.group(1) is not None else bm.group(2) or "").strip()
        if bv and DUMMY_BADGE_RE.match(bv):
            placeholder_leaks.append(f"badge:{bv}")

    if degenerate_texts:
        violations.append({
            "code": "degenerate_stage_heading_or_tag",
            "message": f"Stage heading/tag lacks readable letters or CJK characters: {degenerate_texts[:4]}",
        })
    if cjk_leaks:
        violations.append({
            "code": "pure_en_stage_cjk_leak",
            "message": f"Pure-English papercut_theatre_en stage contains CJK text: {cjk_leaks[:4]}",
        })
    if placeholder_leaks:
        dedup_leaks = list(dict.fromkeys(placeholder_leaks))
        violations.append({
            "code": "placeholder_or_recipe_label_leak",
            "message": f"Placeholder tag, dummy badge, internal recipe title, or unbalanced quote leaked onto stage: {dedup_leaks[:6]}",
        })

    is_narrative_storyteller = format_mode in NARRATIVE_STORYTELLER_MODES or director_profile == "narrative_storyteller"
    is_narrative_standup = format_mode in NARRATIVE_STANDUP_MODES or director_profile == "narrative_standup"
    is_narrative_format = is_narrative_storyteller or is_narrative_standup

    if narrative_filler_leaks:
        violations.append({
            "code": "conversational_filler_stage_tag",
            "message": f"Conversational filler fragment leaked into narrative stage object_tags: {narrative_filler_leaks[:5]}",
        })

    if enforce_papercut_ts_rules:
        min_mechs = (2 if denom <= 4 else 3) if is_narrative_format else (3 if denom <= 6 else 5)
        if len(mechanisms_used) < min_mechs:
            violations.append({
                "code": "low_physical_mechanism_diversity",
                "message": f"Only {len(mechanisms_used)} physical paper mechanisms used ({sorted(mechanisms_used)}); require >= {min_mechs}.",
            })

    # 2b. Narrative Pacing Gate: prevent stagnant static holds (>12s unsplit) & long opener scrolls
    ep_duration = float(score.get("duration") or 0.0)
    if is_narrative_format and enforce_papercut_ts_rules and ep_duration >= 90.0 and score_shots:
        overlong_scrolls = []
        act1_mechs: set[str] = set()
        stagnant_shots = []
        for s_item in score_shots:
            s_id = str(s_item.get("id") or "")
            s_start = float(s_item.get("start") or 0.0)
            s_end = float(s_item.get("end") or s_start)
            s_dur = max(0.0, s_end - s_start)
            sb_row = sb_shots_by_id.get(s_id) or {}
            s_mech = str(sb_row.get("visual_mechanism") or "").split(":", 1)[0]
            if s_start < 60.0 and s_mech:
                act1_mechs.add(s_mech)
            if s_mech == "drawChapterScrollInterlude" and s_dur > 7.5:
                overlong_scrolls.append(f"{s_id}={s_dur:.1f}s")
            if (
                s_dur > 12.0
                and s_item.get("subshot_index") is None
                and s_mech not in (
                    "drawStoryPuppetTheatreStage",
                    "drawComicPanelStrip",
                    "drawParallaxDioramaStage",
                    "drawStoryMapRoute",
                )
            ):
                stagnant_shots.append(f"{s_id}({s_mech})={s_dur:.1f}s")
        if overlong_scrolls:
            violations.append({
                "code": "opener_scroll_overlong",
                "message": f"Chapter scroll interlude exceeded 7.5s cap: {overlong_scrolls[:4]}. Split beat into opener (<=5.5s) + visual storytelling shots.",
            })
        if len(act1_mechs) < 3 or stagnant_shots:
            violations.append({
                "code": "act1_visual_stagnation",
                "message": f"Narrative pacing stalled (first_60s_mechs={len(act1_mechs)} {sorted(act1_mechs)}, stagnant_gt_12s={stagnant_shots[:4]}).",
            })

    # 3. Host Blocking Diversity & Skeletal Puppet Rig Enforcement (papercut_theatre* only)
    is_papercut_style = (not style_id_str) or style_id_str.startswith("papercut_theatre")
    if enforce_papercut_ts_rules and is_papercut_style:
        # 3a. Fail-closed ban on retired paper_collage static actor atlases inside papercut_theatre*
        legacy_hits: list[str] = []
        for m in LEGACY_PAPER_COLLAGE_ACTOR_RE.finditer(combined_ts):
            legacy_hits.append(f"ts:{m.group(0)}")
        if am_p.is_file():
            try:
                am_scan = json.loads(am_p.read_text(encoding="utf-8"))
                for a_item in am_scan.get("assets") or []:
                    blob = " ".join(
                        str(a_item.get(k) or "") for k in ("asset_id", "id", "path", "source")
                    )
                    for m in LEGACY_PAPER_COLLAGE_ACTOR_RE.finditer(blob):
                        legacy_hits.append(f"manifest:{m.group(0)}")
            except Exception:
                pass
        if legacy_hits:
            violations.append({
                "code": "legacy_paper_collage_actor_in_papercut",
                "message": (
                    "papercut_theatre* must use 2.5-head skeletal puppet rigs (`dr-mie-rig.json` + `puppetRig.ts`), "
                    f"not retired paper_collage static actor atlases: {list(dict.fromkeys(legacy_hits))[:6]}"
                ),
            })

        # 3b. Require real *-rig.json and skeletal driver when any shot places host onstage
        has_onstage_host = any(
            str(s_rec.get("host_blocking") or "").strip() not in ("", "offstage", "unknown")
            for s_rec in sb_shots_by_id.values()
        )
        if has_onstage_host:
            rig_files = sorted((pdir / "src").glob("*-rig.json")) if (pdir / "src").is_dir() else []
            has_driver = bool(SKELETAL_PUPPET_DRIVER_RE.search(combined_ts))
            if not rig_files or not has_driver:
                violations.append({
                    "code": "missing_skeletal_puppet_rig_in_papercut",
                    "message": (
                        "papercut_theatre* with onstage host requires both `src/*-rig.json` "
                        f"(found={len(rig_files)}) and skeletal puppet driver call "
                        f"(`actStagePuppet`/`drawPuppetRig`/`solvePuppetPose`/`actStoryPuppetVignette`, found={has_driver})."
                    ),
                })

    if sb_shots_by_id and enforce_papercut_ts_rules:
        scoped_score_shots = (
            [s for s in score_shots if s["id"] in v3_papercut_shot_ids]
            if is_v3_storyboard
            else score_shots
        )
        scoped_cnt = len(scoped_score_shots)
        if scoped_cnt >= 4:
            blockings = [str(sb_shots_by_id.get(s["id"], {}).get("host_blocking") or "unknown") for s in scoped_score_shots]
            offstage_cnt = sum(1 for b in blockings if b == "offstage")
            distinct_blockings = {b for b in blockings if b != "unknown"}
            if is_narrative_format:
                min_offstage_ratio = 0.40 if is_narrative_storyteller else 0.35
                if offstage_cnt < max(1, int(math.floor(scoped_cnt * min_offstage_ratio))):
                    violations.append({
                        "code": "missing_offstage_fullbleed_shots",
                        "message": f"Narrative mode requires >= {int(min_offstage_ratio * 100)}% offstage story-world shots (got {offstage_cnt}/{scoped_cnt}).",
                    })
                if len(distinct_blockings) < 2:
                    violations.append({
                        "code": "monotonous_puppet_blocking",
                        "message": f"Narrative mode requires >= 2 blocking modes (fixed anchor + offstage, got {sorted(distinct_blockings)}).",
                    })
                if is_narrative_storyteller and not any(b.startswith("storyteller_desk") for b in blockings):
                    violations.append({
                        "code": "missing_storyteller_anchor_blocking",
                        "message": f"Storyteller mode must anchor host at storyteller_desk / storyteller_desk_closeup (got {sorted(distinct_blockings)}).",
                    })
                if is_narrative_standup and not any(b.startswith(("standup_mic", "standup_spotlight")) for b in blockings):
                    violations.append({
                        "code": "missing_standup_anchor_blocking",
                        "message": f"Stand-up mode must anchor host at standup_mic_* / standup_spotlight_center (got {sorted(distinct_blockings)}).",
                    })
                max_run = 4
            else:
                if offstage_cnt < max(1, int(math.floor(scoped_cnt * 0.20))):
                    violations.append({
                        "code": "missing_offstage_fullbleed_shots",
                        "message": f"Host puppet appears in almost every shot (offstage={offstage_cnt}/{scoped_cnt}, require >= 20% full-stage visual shots).",
                    })
                if len(distinct_blockings) < 3:
                    violations.append({
                        "code": "monotonous_puppet_blocking",
                        "message": f"Only {len(distinct_blockings)} host blocking modes ({sorted(distinct_blockings)}); require >= 3 (e.g. left, right, desk, offstage).",
                    })
                max_run = 3
            run_len = 1
            for i in range(1, len(blockings)):
                if blockings[i] == blockings[i - 1] and blockings[i] != "offstage":
                    run_len += 1
                    if run_len > max_run:
                        violations.append({
                            "code": "pinned_host_slot_run",
                            "message": f"Host stuck in identical blocking '{blockings[i]}' for > {max_run} consecutive shots around shot #{i + 1}.",
                        })
                        break
                else:
                    run_len = 1

    return {
        "ok": len(violations) == 0,
        "project": str(pdir),
        "shot_count": shot_cnt,
        "metrics": {
            "format_mode": format_mode,
            "director_profile": director_profile,
            "flat_depth_ratio": round(flat_ratio, 3),
            "camera_choreography_ratio": round(camera_ratio, 3),
            "checklist_card_ratio": round(checklist_ratio, 3),
            "distinct_physical_mechanisms": sorted(mechanisms_used),
            "distinct_mechanism_count": len(mechanisms_used),
            "narrative_pacing": {
                "transition_count": sum(1 for row in sb_shots_by_id.values() if row.get("transition_in")),
                "dynamic_camera_ratio": round(camera_ratio, 3),
            },
        },
        "violations": violations,
        "warnings": warnings,
    }


def _extract_frame_rgb(video_mp4: Path, t_sec: float, tmp_png: Path) -> "np.ndarray":
    import numpy as np
    from PIL import Image

    _v4_run_cmd(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.05, t_sec):.3f}",
            "-i",
            str(video_mp4),
            "-frames:v",
            "1",
            str(tmp_png),
        ],
        check=True,
        timeout=30,
    )
    return np.asarray(Image.open(tmp_png).convert("RGB"), dtype=np.float32)


def _zone_edge_density(rgb: "np.ndarray") -> float:
    """Measure crisp cut-paper structural detail density via Sobel-like gradient magnitude."""
    import numpy as np

    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    gx = np.abs(gray[:, 1:] - gray[:, :-1])
    gy = np.abs(gray[1:, :] - gray[:-1, :])
    grad = gx[:-1, :] + gy[:, :-1]
    return float(np.mean(grad > 14.0))


def evaluate_rendered_video_50pt(
    project_dir: Path,
    video_mp4: Path,
    out_report_json: Path | None = None,
    out_grid_jpg: Path | None = None,
    inline_qa_telemetry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute an authentic, non-hardcoded 50-point visual & temporal-motion QA score on `video_mp4`.

    Fast-path: automatically reuses Rust `opl-renderd` zero-decode inline QA telemetry written to
    `<video_mp4>.qa_inline.json` (or passed via `inline_qa_telemetry`) when valid, skipping 16x
    post-render FFmpeg frame decodes while preserving exact 50-point scoring parity.
    """
    pdir = project_dir.resolve()
    vpath = video_mp4.resolve()
    anti_ppt = audit_project_anti_ppt(pdir)
    score_p = pdir / "score.json"
    score_doc = json.loads(score_p.read_text(encoding="utf-8"))
    shots = score_doc.get("shots") or []
    dur = float(score_doc.get("duration") or 0.0)

    qa_source = "ffmpeg_decode"
    inline_doc: dict[str, Any] | None = inline_qa_telemetry
    if inline_doc is None:
        sidecar = Path(f"{vpath}.qa_inline.json")
        if sidecar.is_file():
            try:
                loaded = json.loads(sidecar.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    inline_doc = loaded
            except Exception:
                inline_doc = None

    has_valid_inline = (
        isinstance(inline_doc, dict)
        and int(inline_doc.get("sampled_shots") or 0) >= 1
        and "mean_intra_shot_motion_l1" in inline_doc
        and isinstance(inline_doc.get("zone_edge_density"), dict)
        and "blank_strip_violations" in inline_doc
        and (out_grid_jpg is None or out_grid_jpg.is_file())
    )

    if has_valid_inline and inline_doc is not None:
        qa_source = "rust_opl_renderd_inline"
        n_sampled = int(inline_doc["sampled_shots"])
        mean_motion = float(inline_doc["mean_intra_shot_motion_l1"])
        active_shot_frac = float(inline_doc.get("active_motion_shot_fraction") or 0.0)
        mean_inter_diff = float(inline_doc.get("mean_inter_shot_diff_l1") or 18.0)
        zd = inline_doc["zone_edge_density"]
        mean_left = float(zd.get("left") or 0.0)
        mean_center = float(zd.get("center") or 0.0)
        mean_right = float(zd.get("right") or 0.0)
        blank_strip_violations = int(inline_doc["blank_strip_violations"])
        balanced_zones = min(mean_left, mean_center, mean_right)
    else:
        import numpy as np
        from PIL import Image, ImageDraw

        # Pick up to 8 evenly distributed shots across the episode
        n_sample = min(8, len(shots))
        sample_indices = [int(round(i * (len(shots) - 1) / max(1, n_sample - 1))) for i in range(n_sample)]
        sample_indices = sorted(dict.fromkeys(sample_indices))
        n_sampled = len(sample_indices)

        tmp_dir = pdir / "qa/.eval_frames_tmp"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)

        motion_deltas: list[float] = []
        left_densities: list[float] = []
        center_densities: list[float] = []
        right_densities: list[float] = []
        mid_frames_stage: list[np.ndarray] = []
        blank_strip_violations = 0
        thumbs: list[Image.Image] = []

        try:
            for s_idx in sample_indices:
                sh = shots[s_idx]
                s0 = float(sh["start"])
                s1 = min(dur - 0.08, float(sh["end"]))
                span = max(0.8, s1 - s0)
                t_early = round(s0 + min(0.55, span * 0.16), 3)
                t_late = round(s0 + max(0.65, min(span - 0.25, span * 0.76)), 3)

                arr_early = _extract_frame_rgb(vpath, t_early, tmp_dir / f"{sh['id']}_e.png")
                arr_late = _extract_frame_rgb(vpath, t_late, tmp_dir / f"{sh['id']}_l.png")

                # Check bottom walnut apron integrity (zero blank white strip at y=704..720)
                bot_lum = float(arr_late[704:720, :, :].mean())
                apron_lum = float(arr_late[580:645, :, :].mean())
                if bot_lum > 165.0 and (bot_lum - apron_lum) > 75.0:
                    blank_strip_violations += 1

                # Stage action window (excluding top heading y<84 and bottom caption apron y>544)
                st_e = arr_early[96:540, 68:1212, :]
                st_l = arr_late[96:540, 68:1212, :]
                diff = float(np.mean(np.abs(st_l - st_e)))
                motion_deltas.append(diff)
                mid_frames_stage.append(st_l)

                left_densities.append(_zone_edge_density(arr_late[116:516, 76:456, :]))
                center_densities.append(_zone_edge_density(arr_late[116:516, 456:824, :]))
                right_densities.append(_zone_edge_density(arr_late[116:516, 824:1204, :]))

                im_thumb = Image.fromarray(arr_late.astype(np.uint8), "RGB").resize(
                    (640, 360), Image.Resampling.LANCZOS
                )
                dr = ImageDraw.Draw(im_thumb)
                dr.rectangle([442, 6, 634, 28], fill=(18, 28, 36))
                dr.text((448, 10), f"{sh['id']}@{t_late:.1f}s dM={diff:.1f}", fill=(246, 231, 196))
                thumbs.append(im_thumb)

            if out_grid_jpg and thumbs:
                rows = math.ceil(len(thumbs) / 2)
                grid = Image.new("RGB", (1280, 360 * rows), (20, 24, 30))
                for idx, th in enumerate(thumbs):
                    grid.paste(th, ((idx % 2) * 640, (idx // 2) * 360))
                out_grid_jpg.parent.mkdir(parents=True, exist_ok=True)
                grid.save(out_grid_jpg, format="JPEG", quality=91)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        # Inter-shot dissimilarity
        inter_diffs: list[float] = []
        for i in range(1, len(mid_frames_stage)):
            inter_diffs.append(float(np.mean(np.abs(mid_frames_stage[i] - mid_frames_stage[i - 1]))))

        mean_motion = float(np.mean(motion_deltas)) if motion_deltas else 0.0
        active_shot_frac = (
            sum(1 for d in motion_deltas if d >= 2.2) / max(1, len(motion_deltas))
        )
        mean_inter_diff = float(np.mean(inter_diffs)) if inter_diffs else 18.0
        mean_left = float(np.mean(left_densities)) if left_densities else 0.0
        mean_center = float(np.mean(center_densities)) if center_densities else 0.0
        mean_right = float(np.mean(right_densities)) if right_densities else 0.0
        balanced_zones = min(mean_left, mean_center, mean_right)

    # 5 Authentic 10-point sub-scores:
    m_info = anti_ppt.get("metrics") or {}
    s_depth_cam = (
        5.0 * (1.0 - min(1.0, float(m_info.get("flat_depth_ratio", 1.0)) / 0.35))
        + 5.0 * min(1.0, float(m_info.get("camera_choreography_ratio", 0.0)) / 0.85)
    )
    s_motion = (
        5.5 * min(1.0, mean_motion / 7.5)
        + 4.5 * min(1.0, active_shot_frac / 0.90)
    )
    s_stage_balance = (
        5.5 * min(1.0, (mean_center + mean_right) / 0.11)
        + 4.5 * min(1.0, balanced_zones / 0.032)
    )
    mech_target = 4.0 if len(shots) <= 6 else 6.0
    s_variety = (
        5.0 * min(1.0, mean_inter_diff / 22.0)
        + 5.0 * min(1.0, float(m_info.get("distinct_mechanism_count", 0)) / mech_target)
    )
    has_mix = (pdir / "audio/mix-receipt.json").is_file() or (pdir / "audio.wav").is_file()
    s_craft = (7.0 if blank_strip_violations == 0 else 0.0) + (3.0 if has_mix else 1.5)

    penalty = 4.0 * len(anti_ppt.get("violations") or [])
    raw_total = s_depth_cam + s_motion + s_stage_balance + s_variety + s_craft - penalty
    total_50 = round(max(0.0, min(50.0, raw_total)), 2)

    passed = (
        anti_ppt["ok"]
        and blank_strip_violations == 0
        and total_50 >= 43.0
        and mean_motion >= 2.0
    )

    report = {
        "schema": "opl_visual_review_report/v2",
        "layout_gate_version": "2026-12-20-v2.2-zero-leak-layout",
        "qa_source": qa_source,
        "ok": passed,
        "anti_ppt_passed": anti_ppt["ok"],
        "project": str(pdir),
        "video_path": str(vpath),
        "video_sha256": sha256_file(vpath),
        "score_sha256": sha256_file(score_p),
        "total_score_50": total_50,
        "subscores_10": {
            "depth_and_camera": round(s_depth_cam, 2),
            "intra_shot_physical_motion": round(s_motion, 2),
            "stage_zone_visual_density": round(s_stage_balance, 2),
            "inter_shot_apparatus_variety": round(s_variety, 2),
            "craft_apron_and_audio_sync": round(s_craft, 2),
        },
        "measured_telemetry": {
            "sampled_shots": n_sampled,
            "mean_intra_shot_motion_l1": round(mean_motion, 3),
            "active_motion_shot_fraction": round(active_shot_frac, 3),
            "mean_inter_shot_diff_l1": round(mean_inter_diff, 3),
            "zone_edge_density": {
                "left": round(mean_left, 4),
                "center": round(mean_center, 4),
                "right": round(mean_right, 4),
            },
            "blank_strip_violations": blank_strip_violations,
        },
        "anti_ppt_audit": anti_ppt,
    }

    target_report = out_report_json or (pdir / "qa/visual_review_report.json")
    atomic_write_json(target_report, report)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--video", type=Path, default=None, help="Optional rendered MP4 to run 50pt visual+motion evaluation")
    ap.add_argument("--report-out", type=Path, default=None)
    ap.add_argument("--grid-out", type=Path, default=None)
    args = ap.parse_args()

    if args.video:
        rep = evaluate_rendered_video_50pt(args.project, args.video, args.report_out, args.grid_out)
    else:
        rep = audit_project_anti_ppt(args.project)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
