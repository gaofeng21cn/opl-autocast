#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail-closed Anti-PPT Structural Gate & Authentic 50-Point Visual/Motion Evaluator."""
from __future__ import annotations

import argparse, hashlib, json, math, os, re, shutil, uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from workbench_core.native_exec import run_compat as _v4_run_cmd

if TYPE_CHECKING:
    import numpy as np

PHYSICAL_MECHANISM_TOKENS = (
    "drawOpenChronicleCodex", "drawUnfoldingExpeditionMap", "drawArticulatedBalanceScale",
    "drawPeelingStrataCutaway", "drawMagnifyingLoupeInspection", "drawUnrollingChronologyScroll",
    "drawSplitWorldTornCompare", "drawCausalDominoWorkbench", "drawDetectiveEvidenceBoard",
    "drawKineticDialAndRevealStage", "drawEvidenceDossierCard", "drawArticulatedRig",
    "drawComposableAssembly", "drawStoryPuppetTheatreStage", "drawComicPanelStrip",
    "drawChapterScrollInterlude", "actStoryPuppetVignette", "drawComicFxBadge",
    "drawNarrativePointCard", "drawStoryMapRoute", "drawSplitContrastStage",
    "drawArtifactLedgerBoard", "drawIllustratedStoryStage", "drawParallaxDioramaStage",
    "turnPage", "unfoldMap", "tearSheet", "foldPanel", "liftCorner", "pullStrip",
    "unrollTape", "wrapAround", "cutOpen", "penStroke", "dropSheet",
    "drawPapercutClinicFullRoom", "freeform_custom_canvas",
)
CHECKLIST_CALL_RE = re.compile(r"\b(?:drawFittedChecklistCard|checklistCard)\s*\(")
DEPTH_FLAT_RE = re.compile(r'(?:\bdepth|"depth")\s*:\s*(?:"flat"|\'flat\'|0(?![.\d]))')
CAMERA_PROP_RE = re.compile(r'(?:\bcamera|"camera")\s*(?::|\()')
FAKE_SUBSHOT_RE = re.compile(r"AUTO_SUBSHOTS|shots\.find\(\(s\)\s*=>\s*s\.id\s*===")
BESPOKE_CANVAS_CALL_RE = re.compile(r'\b((?:drawBespoke|drawCustom|renderFreeform|drawProcedural)[A-Z]\w*)(?:\s*\(|")')
RAW_CANVAS_DRAW_RE = re.compile(r"\b(?:g|ctx)\.(?:bezierCurveTo|quadraticCurveTo|arc|ellipse|clip)\s*\(")
HEADING_STRING_RE = re.compile(r'\bdrawFittedStageHeading\s*\(\s*c\s*,\s*(?:"([^"]*)"|\'([^\']*)\')')
STAGE_TEXT_CALL_RE = re.compile(r'\b(?:drawFittedStageHeading|drawAnchoredObjectTag|drawFittedStageNote|drawTopScholarlyNote|drawFittedPillTag|drawFittedChecklistCard)\s*\(\s*c\s*,\s*(?:"([^"]*)"|\'([^\']*)\')(?:\s*,\s*(?:"([^"]*)"|\'([^\']*)\'))?')
OBJECT_TAG_PROP_RE = re.compile(r'(?:\b|")(?:leftTag|rightTag|tagA|tagB|tagPrimary|tagSecondary|tagVessel|tagPort|tagDeep|tagSurface|tagOre|tagCast|tagScript|tagCognate|tagInflow|tagOrgan|tagShield|tagTrigger|clueTag|contextTag|centralTag|surfaceTag|deepTag|tag)(?:")?\s*:\s*(?:"([^"]*)"|\'([^\']*)\')')
BADGE_PROP_RE = re.compile(r'(?:\b|")badge[A-Za-z]*(?:")?\s*:\s*(?:"([^"]+)"|\'([^\']+)\')')
BOTTOM_STAGE_NOTE_RE = re.compile(r"\bdrawFittedStageNote\s*\(\s*c\s*,\s*(?:\"[^\"]*\"|'[^']*'|[^,]+)\s*,\s*[-+]?\d+(?:\.\d+)?\s*,\s*(4[3-9]\d|5\d\d)\b")
PLACEHOLDER_LEAK_RE = re.compile(r"(?i)\b(?:verified\s+con(?:trast|tact)|key\s+mechanism)\b(?:\s*#\s*\d+)?|对照线索\s*[·:：#]?\s*第?\s*\d+\s*幕?|核心物证\s*[·:：#]?\s*第?\s*\d+\s*幕?|1\s*:\s*1\s*剪纸(?:叠化)?|^(?:global\s+hook|opening\s+hook|closing\s+resonance|closing\s*&\s*episode\s*\d+\s*teaser|episode\s*\d+\s*teaser)\s*:")
DUMMY_BADGE_RE = re.compile(r"^(?:KEY|STAR|OBS|SEA|PORT|LAYER|TOP|GRID|LOAD|RAW|CAST|TONE|ROOT|BP|MMHG|IN|OUT|GUARD|RISK)$")
NARRATIVE_STORYTELLER_MODES = frozenset({"solo_storyteller", "cantonese_storyteller", "sindarin_storyteller", "solo_polyglot_storyteller", "solo_fieldwork_flaneur"})
NARRATIVE_STANDUP_MODES = frozenset({"solo_standup", "solo_standup_social"})
LEGACY_PAPER_COLLAGE_ACTOR_RE = re.compile(r"\b(?:dr_mie_acting_v2|dr_mie_acting_consult_v1|dr_mie_walk_cycle_v2|dr_mie_consult_20261112|drawActorAtlas|drawActorWalk|atlasFromSequence)\b")
SKELETAL_PUPPET_DRIVER_RE = re.compile(r'\b(?:actStagePuppet|drawPuppetRig|solvePuppetPose|actStoryPuppetVignette)\b|"puppet"\s*:')
NARRATIVE_FILLER_TAG_RE = re.compile(r"(?:我是\s*Dr\.?\s*咩|醒木一拍|各位好|大家好|欢迎回到|欢迎来到|今天咱们聊聊|咱们先把时间拨回|啥也没吃|听着是不是|先问大家|且听下回)")
CJK_CHAR_RE, LETTER_OR_CJK_RE = re.compile(r"[\u4e00-\u9fff]"), re.compile(r"[A-Za-z\u4e00-\u9fff]")
TAG_STRING_RE = re.compile(r'\b(?:drawFittedChecklistCard|checklistCard|drawAnchoredObjectTag)\s*\(\s*c\s*,\s*(?:"([^"]+)"|\'([^\']+)\')(?:\s*,\s*(?:"([^"]+)"|\'([^\']+)\'))?')
_APOS_RE = re.compile(r"(?<=[A-Za-z0-9])'(?=[A-Za-z0-9])")


def _has_unbalanced_quotes(text: str) -> bool:
    if not text: return False
    ms = _APOS_RE.sub("", text)
    return any(text.count(a) != text.count(b) for a, b in (("“", "”"), ("《", "》"), ("（", "）"), ("(", ")"))) or (text.count('"') % 2 != 0) or (ms.count("'") % 2 != 0) or ms.startswith("' ") or ms.endswith(" '")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()


def atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh: fh.write((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)


def _split_shot_blocks(ts_source: str) -> list[tuple[str, str]]:
    ms = list(re.finditer(r'(?:\bid|"id")\s*:\s*["\'](S\d+[a-z]?)["\']', ts_source))
    return [(m.group(1), ts_source[max(0, ts_source.rfind("{", 0, m.start())) : (ms[i + 1].start() if i + 1 < len(ms) else len(ts_source))]) for i, m in enumerate(ms)]


def audit_project_anti_ppt(project_dir: Path) -> dict[str, Any]:
    pdir, violations, warnings = project_dir.resolve(), [], []
    score_p = pdir / "score.json"
    if not score_p.is_file():
        return {"ok": False, "project": str(pdir), "violations": [{"code": "missing_score_json", "message": "score.json missing"}]}
    score = json.loads(score_p.read_text(encoding="utf-8")); score_shots = score.get("shots") or []; shot_cnt = len(score_shots)
    if shot_cnt < 4: violations.append({"code": "too_few_shots", "message": f"Expected >= 4 shots, found {shot_cnt}"})
    sb_p, sb_by_id, sb_leaks, filler_leaks = pdir / "preproduction/storyboard.json", {}, [], []
    is_v3, format_mode, director_profile = False, "standard", "standard"
    v3_pc_ids, v3_other_mechs = set(), set()
    if not sb_p.is_file():
        violations.append({"code": "missing_storyboard_v2", "message": "Missing preproduction/storyboard.json (autocast_storyboard/v2); skipped storyboarding step!"})
    else:
        sb = json.loads(sb_p.read_text(encoding="utf-8")); sb_schema = sb.get("schema")
        if sb_schema not in ("autocast_storyboard/v2", "autocast_storyboard/v3"):
            violations.append({"code": "invalid_storyboard_schema", "message": f"Expected schema 'autocast_storyboard/v2' or 'autocast_storyboard/v3', got {sb_schema!r}"})
        is_v3 = sb_schema == "autocast_storyboard/v3"; format_mode = str(sb.get("format_mode") or "standard").strip() or "standard"
        director_profile = str(sb.get("director_profile") or ("narrative_storyteller" if format_mode in NARRATIVE_STORYTELLER_MODES else ("narrative_standup" if format_mode in NARRATIVE_STANDUP_MODES else "standard"))).strip() or "standard"
        min_sr, root_eng = (8 if is_v3 else 10), str(sb.get("engine_id") or "papercut_theatre").strip() or "papercut_theatre"
        for s_item in sb.get("shots") or []:
            sid = str(s_item.get("shot_id") or ""); sb_by_id[sid] = s_item
            if len(str(s_item.get("silent_read") or "").strip()) < min_sr:
                violations.append({"code": "empty_silent_read", "shot_id": sid, "message": f"Shot recipe must define a concrete mute/text-free visual event (`silent_read` >= {min_sr} chars)."})
            if is_v3:
                vk = str(s_item.get("visual_kind") or "").strip()
                s_eng = str(s_item.get("engine_override") or "").strip() or (("papercut_theatre" if vk == "papercut_story" else f"route:{vk}") if vk else root_eng)
                v3_pc_ids.add(sid) if s_eng == "papercut_theatre" else v3_other_mechs.add(f"engine:{s_eng}:{vk or s_item.get('visual_mechanism') or sid}")
            elif not s_item.get("camera_mode") or s_item.get("camera_mode") == "static_flat":
                warnings.append(f"{sid}:static_camera_mode")
            sb_leaks.extend(f"{sid}:{st[:34]}" for tv in [s_item.get("heading"), *(s_item.get("object_tags") or [])] if (st := str(tv or "").strip()) and (PLACEHOLDER_LEAK_RE.search(st) or _has_unbalanced_quotes(st)))
            if format_mode in (NARRATIVE_STORYTELLER_MODES | NARRATIVE_STANDUP_MODES):
                filler_leaks.extend(f"{sid}:{ts[:24]}" for tv in (s_item.get("object_tags") or []) if (ts := str(tv or "").strip()) and NARRATIVE_FILLER_TAG_RE.search(ts))
        if (miss := [s["id"] for s in score_shots if s["id"] not in sb_by_id]):
            violations.append({"code": "incomplete_storyboard_shots", "message": f"storyboard.json missing shot recipes for: {miss[:6]}"})

    am_p = pdir / "asset_manifest.json"
    if am_p.is_file():
        try:
            exempt = {"character", "environment", "backdrop", "story_plate", "comic_panel", "parallax_bg", "parallax_mid", "parallax_fg"}
            bad_props = [aid for a in (json.loads(am_p.read_text(encoding="utf-8")).get("assets") or []) if (aid := str(a.get("asset_id") or a.get("id") or "")) and "fullbody" not in aid and "puppet" not in aid and str(a.get("visual_layer") or "") not in exempt and str(a.get("source") or "") != "narrative_plate_studio" and ((isinstance(a.get("alpha_bounds"), list) and len(a["alpha_bounds"]) == 4 and a.get("width") and a.get("height") and a["alpha_bounds"] == [0, 0, a["width"], a["height"]]) or "/keyframes/" in str(a.get("source") or "") or re.search(r"-(?:dark|light|color)$", aid))]
            if bad_props: violations.append({"code": "non_cutout_or_opaque_prop", "message": f"Opaque full-frame keyframe or QA test render staged as 2.5D prop: {bad_props[:5]}"})
        except Exception: pass

    ts_files = [p for p in (pdir / "src/episodeshots.ts", pdir / "src/shots.ts") if p.is_file()] or sorted((pdir / "src").glob("*.ts"))
    combined_ts = "\n".join(p.read_text(encoding="utf-8") for p in ts_files)
    if FAKE_SUBSHOT_RE.search(combined_ts):
        violations.append({"code": "fake_cloned_subshots_banned", "message": "Detected AUTO_SUBSHOTS cloned render() workaround; author genuine distinct visual shots instead."})
    shot_blocks = _split_shot_blocks(combined_ts)
    flat_s, cam_s, cl_s, consec_cl, mechs, labels, overlap_s, prev_cl, prev_sid = [], [], [], [], set(), [], [], False, ""
    for sid, blk in shot_blocks:
        if DEPTH_FLAT_RE.search(blk): flat_s.append(sid)
        if CAMERA_PROP_RE.search(blk): cam_s.append(sid)
        has_cl = bool(CHECKLIST_CALL_RE.search(blk))
        if has_cl:
            cl_s.append(sid)
            if prev_cl: consec_cl.append((prev_sid, sid))
        prev_cl, prev_sid = has_cl, sid
        mechs.update(t for t in PHYSICAL_MECHANISM_TOKENS if t in blk)
        mechs.update(f"bespoke:{m.group(1)}" for m in BESPOKE_CANVAS_CALL_RE.finditer(blk))
        sm = str((sb_by_id.get(sid) or {}).get("visual_mechanism") or "").strip()
        if sm.startswith(("freeform_canvas:", "bespoke_canvas:")) and (RAW_CANVAS_DRAW_RE.search(blk) or BESPOKE_CANVAS_CALL_RE.search(blk)): mechs.add(sm)
        if BOTTOM_STAGE_NOTE_RE.search(blk) and ("drawAnchoredObjectTag" in blk or any(t in blk for t in PHYSICAL_MECHANISM_TOKENS) or BESPOKE_CANVAS_CALL_RE.search(blk)): overlap_s.append(sid)
        for m in TAG_STRING_RE.finditer(blk):
            g1, g2 = (m.group(1) or m.group(2) or ""), (m.group(3) or m.group(4) or "")
            if len(lbl := (g2 if len(g2) > len(g1) else g1).strip()) >= 8: labels.append((sid, lbl))
        labels.extend((sid, ol) for om in OBJECT_TAG_PROP_RE.finditer(blk) if len(ol := (om.group(1) if om.group(1) is not None else om.group(2) or "").strip()) >= 8)
    if overlap_s: violations.append({"code": "overlapping_stage_note_and_tags", "message": f"Bottom drawFittedStageNote (y >= 430) overlaps object tags in shots: {overlap_s[:5]}"})
    if is_v3: mechs.update(v3_other_mechs)
    enforce_pc = (not is_v3) or (len(v3_pc_ids) >= 4 and len(shot_blocks) > 0)
    if enforce_pc:
        if is_v3:
            pc_b = [pair for pair in shot_blocks if pair[0] in v3_pc_ids] or shot_blocks; pc_ids = {p[0] for p in pc_b}; denom = max(1, len(pc_b))
            flat_r, cam_r, cl_r = len([s for s in flat_s if s in pc_ids]) / denom, len([s for s in cam_s if s in pc_ids]) / denom, len([s for s in cl_s if s in pc_ids]) / denom
        else:
            denom = max(1, len(shot_blocks) or shot_cnt); flat_r, cam_r, cl_r = len(flat_s) / denom, len(cam_s) / denom, len(cl_s) / denom
        if flat_r > 0.25: violations.append({"code": "excessive_flat_depth", "message": f"depth:'flat' used on {len(flat_s)}/{denom} shots ({flat_r:.0%} > 25% cap)."})
        if cam_r < 0.70: violations.append({"code": "insufficient_camera_choreography", "message": f"Active camera(ctx) defined on only {len(cam_s)}/{denom} shots ({cam_r:.0%} < 70% min)."})
        if cl_r > 0.20: violations.append({"code": "ppt_checklist_overload", "message": f"ChecklistCard used on {len(cl_s)}/{denom} shots ({cl_r:.0%} > 20% cap)."})
        if consec_cl: violations.append({"code": "consecutive_checklist_cards", "message": f"Consecutive ChecklistCard slides banned: {consec_cl[:4]}"})
    else: denom, flat_r, cam_r, cl_r = max(1, shot_cnt), 0.0, 1.0, 0.0

    seen_l, dup_l = {}, []
    for sid, lbl in labels:
        if (ps := seen_l.get(lbl)) and ps != sid: dup_l.append(f"{ps}=={sid}:{lbl[:22]}")
        else: seen_l[lbl] = sid
    if dup_l: violations.append({"code": "duplicate_card_text_across_shots", "message": f"Copy-pasted card/tag text across shots: {dup_l[:4]}"})

    style_id = str((score.get("style") or {}).get("styleId") or "")
    pure_en = style_id == "papercut_theatre_en" or (sb_p.is_file() and json.loads(sb_p.read_text(encoding="utf-8")).get("language_mode") == "pure_en")
    degen, cjk_l, ph_l = [], [], list(sb_leaks)
    for hm in HEADING_STRING_RE.finditer(combined_ts):
        hv = (hm.group(1) if hm.group(1) is not None else hm.group(2) or "").strip()
        if not LETTER_OR_CJK_RE.search(hv): degen.append(f"heading:{hv!r}")
        if PLACEHOLDER_LEAK_RE.search(hv) or _has_unbalanced_quotes(hv): ph_l.append(f"heading:{hv[:36]}")
    for sm in STAGE_TEXT_CALL_RE.finditer(combined_ts):
        for sv in ((sm.group(1) if sm.group(1) is not None else sm.group(2) or "").strip(), (sm.group(3) if sm.group(3) is not None else sm.group(4) or "").strip()):
            if not sv: continue
            if not LETTER_OR_CJK_RE.search(sv) and not sv.isdigit(): degen.append(sv)
            if pure_en and CJK_CHAR_RE.search(sv): cjk_l.append(sv[:24])
            if PLACEHOLDER_LEAK_RE.search(sv) or _has_unbalanced_quotes(sv): ph_l.append(sv[:36])
    for om in OBJECT_TAG_PROP_RE.finditer(combined_ts):
        if (ov := (om.group(1) if om.group(1) is not None else om.group(2) or "").strip()):
            if pure_en and CJK_CHAR_RE.search(ov): cjk_l.append(ov[:24])
            if PLACEHOLDER_LEAK_RE.search(ov) or _has_unbalanced_quotes(ov): ph_l.append(ov[:36])
    ph_l.extend(f"badge:{bv}" for bm in BADGE_PROP_RE.finditer(combined_ts) if (bv := (bm.group(1) if bm.group(1) is not None else bm.group(2) or "").strip()) and DUMMY_BADGE_RE.match(bv))
    if degen: violations.append({"code": "degenerate_stage_heading_or_tag", "message": f"Stage heading/tag lacks readable text: {degen[:4]}"})
    if cjk_l: violations.append({"code": "pure_en_stage_cjk_leak", "message": f"Pure-English stage contains CJK text: {cjk_l[:4]}"})
    if ph_l: violations.append({"code": "placeholder_or_recipe_label_leak", "message": f"Placeholder/recipe/unbalanced quote leaked onto stage: {list(dict.fromkeys(ph_l))[:6]}"})

    is_st = format_mode in NARRATIVE_STORYTELLER_MODES or director_profile == "narrative_storyteller"
    is_su = format_mode in NARRATIVE_STANDUP_MODES or director_profile == "narrative_standup"
    is_nar = is_st or is_su
    if filler_leaks: violations.append({"code": "conversational_filler_stage_tag", "message": f"Conversational filler leaked into narrative object_tags: {filler_leaks[:5]}"})
    if enforce_pc:
        min_m = (2 if denom <= 4 else 3) if is_nar else (3 if denom <= 6 else 5)
        if len(mechs) < min_m: violations.append({"code": "low_physical_mechanism_diversity", "message": f"Only {len(mechs)} physical paper mechanisms used ({sorted(mechs)}); require >= {min_m}."})
    if is_nar and enforce_pc and float(score.get("duration") or 0.0) >= 90.0 and score_shots:
        over_sc, act1_m, stag = [], set(), []
        for si in score_shots:
            dur_s, sm = max(0.0, float(si.get("end") or si.get("start") or 0) - float(si.get("start") or 0)), str((sb_by_id.get(str(si.get("id") or "")) or {}).get("visual_mechanism") or "").split(":", 1)[0]
            if float(si.get("start") or 0) < 60.0 and sm: act1_m.add(sm)
            if sm == "drawChapterScrollInterlude" and dur_s > 7.5: over_sc.append(f"{si['id']}={dur_s:.1f}s")
            if dur_s > 12.0 and si.get("subshot_index") is None and sm not in ("drawStoryPuppetTheatreStage", "drawComicPanelStrip", "drawParallaxDioramaStage", "drawStoryMapRoute"): stag.append(f"{si['id']}({sm})={dur_s:.1f}s")
        if over_sc: violations.append({"code": "opener_scroll_overlong", "message": f"Chapter scroll interlude exceeded 7.5s cap: {over_sc[:4]}"})
        if len(act1_m) < 3 or stag: violations.append({"code": "act1_visual_stagnation", "message": f"Narrative pacing stalled (first_60s_mechs={len(act1_m)}, stagnant_gt_12s={stag[:4]})."})

    if enforce_pc and (not style_id or style_id.startswith("papercut_theatre")):
        leg = [f"ts:{m.group(0)}" for m in LEGACY_PAPER_COLLAGE_ACTOR_RE.finditer(combined_ts)]
        if am_p.is_file():
            try:
                for a in (json.loads(am_p.read_text(encoding="utf-8")).get("assets") or []):
                    leg.extend(f"manifest:{m.group(0)}" for m in LEGACY_PAPER_COLLAGE_ACTOR_RE.finditer(" ".join(str(a.get(k) or "") for k in ("asset_id", "id", "path", "source"))))
            except Exception: pass
        if leg: violations.append({"code": "legacy_paper_collage_actor_in_papercut", "message": f"Use skeletal puppet rigs instead of retired paper_collage atlases: {list(dict.fromkeys(leg))[:6]}"})
        if any(str(r.get("host_blocking") or "").strip() not in ("", "offstage", "unknown") for r in sb_by_id.values()):
            rigs = sorted((pdir / "src").glob("*-rig.json")) if (pdir / "src").is_dir() else []
            has_drv = bool(SKELETAL_PUPPET_DRIVER_RE.search(combined_ts))
            if not rigs or not has_drv: violations.append({"code": "missing_skeletal_puppet_rig_in_papercut", "message": f"Onstage host requires src/*-rig.json (found={len(rigs)}) and skeletal driver (found={has_drv})."})

    if sb_by_id and enforce_pc:
        scoped = [s for s in score_shots if s["id"] in v3_pc_ids] if is_v3 else score_shots; sc_n = len(scoped)
        if sc_n >= 4:
            blks = [str(sb_by_id.get(s["id"], {}).get("host_blocking") or "unknown") for s in scoped]
            off_n, dist_b = sum(1 for b in blks if b == "offstage"), {b for b in blks if b != "unknown"}
            if is_nar:
                min_off_r = 0.40 if is_st else 0.35
                if off_n < max(1, int(math.floor(sc_n * min_off_r))): violations.append({"code": "missing_offstage_fullbleed_shots", "message": f"Narrative mode requires >= {int(min_off_r * 100)}% offstage shots (got {off_n}/{sc_n})."})
                if len(dist_b) < 2: violations.append({"code": "monotonous_puppet_blocking", "message": f"Narrative mode requires >= 2 blocking modes (got {sorted(dist_b)})."})
                if is_st and not any(b.startswith("storyteller_desk") for b in blks): violations.append({"code": "missing_storyteller_anchor_blocking", "message": f"Storyteller mode must anchor host at storyteller_desk (got {sorted(dist_b)})."})
                if is_su and not any(b.startswith(("standup_mic", "standup_spotlight")) for b in blks): violations.append({"code": "missing_standup_anchor_blocking", "message": f"Stand-up mode must anchor host at standup_mic_*/standup_spotlight_center (got {sorted(dist_b)})."})
                max_run = 4
            else:
                if off_n < max(1, int(math.floor(sc_n * 0.20))): violations.append({"code": "missing_offstage_fullbleed_shots", "message": f"Host offstage={off_n}/{sc_n} (<20% min)."})
                if len(dist_b) < 3: violations.append({"code": "monotonous_puppet_blocking", "message": f"Only {len(dist_b)} host blocking modes ({sorted(dist_b)}); require >= 3."})
                max_run = 3
            run = 1
            for i in range(1, len(blks)):
                run = run + 1 if (blks[i] == blks[i - 1] and blks[i] != "offstage") else 1
                if run > max_run: violations.append({"code": "pinned_host_slot_run", "message": f"Host stuck in '{blks[i]}' > {max_run} shots around #{i+1}."}); break

    return {"ok": not violations, "project": str(pdir), "shot_count": shot_cnt, "metrics": {"format_mode": format_mode, "director_profile": director_profile, "flat_depth_ratio": round(flat_r, 3), "camera_choreography_ratio": round(cam_r, 3), "checklist_card_ratio": round(cl_r, 3), "distinct_physical_mechanisms": sorted(mechs), "distinct_mechanism_count": len(mechs), "narrative_pacing": {"transition_count": sum(1 for r in sb_by_id.values() if r.get("transition_in")), "dynamic_camera_ratio": round(cam_r, 3)}}, "violations": violations, "warnings": warnings}


def _extract_frame_rgb(video_mp4: Path, t_sec: float, tmp_png: Path) -> "np.ndarray":
    import numpy as np; from PIL import Image
    _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.05, t_sec):.3f}", "-i", str(video_mp4), "-frames:v", "1", str(tmp_png)], check=True, timeout=30)
    return np.asarray(Image.open(tmp_png).convert("RGB"), dtype=np.float32)


def _zone_edge_density(rgb: "np.ndarray") -> float:
    import numpy as np
    g = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    return float(np.mean((np.abs(g[:, 1:] - g[:, :-1])[:-1, :] + np.abs(g[1:, :] - g[:-1, :])[:, :-1]) > 14.0))


def evaluate_rendered_video_50pt(project_dir: Path, video_mp4: Path, out_report_json: Path | None = None, out_grid_jpg: Path | None = None, inline_qa_telemetry: dict[str, Any] | None = None) -> dict[str, Any]:
    pdir, vpath = project_dir.resolve(), video_mp4.resolve()
    anti_ppt, score_p = audit_project_anti_ppt(pdir), pdir / "score.json"
    score_doc = json.loads(score_p.read_text(encoding="utf-8")); shots, dur = score_doc.get("shots") or [], float(score_doc.get("duration") or 0.0)
    inline_doc = inline_qa_telemetry
    if inline_doc is None and (sc := Path(f"{vpath}.qa_inline.json")).is_file():
        try: inline_doc = d if isinstance(d := json.loads(sc.read_text(encoding="utf-8")), dict) else None
        except Exception: inline_doc = None
    if isinstance(inline_doc, dict) and int(inline_doc.get("sampled_shots") or 0) >= 1 and "mean_intra_shot_motion_l1" in inline_doc and isinstance(inline_doc.get("zone_edge_density"), dict) and "blank_strip_violations" in inline_doc and (out_grid_jpg is None or out_grid_jpg.is_file()):
        qa_src, n_samp, mean_m, act_f, mean_id = "rust_opl_renderd_inline", int(inline_doc["sampled_shots"]), float(inline_doc["mean_intra_shot_motion_l1"]), float(inline_doc.get("active_motion_shot_fraction") or 0.0), float(inline_doc.get("mean_inter_shot_diff_l1") or 18.0)
        zd = inline_doc["zone_edge_density"]; ml, mc, mr, blank_v = float(zd.get("left") or 0.0), float(zd.get("center") or 0.0), float(zd.get("right") or 0.0), int(inline_doc["blank_strip_violations"])
    else:
        import numpy as np; from PIL import Image, ImageDraw
        qa_src, ns = "ffmpeg_decode", min(8, len(shots))
        idxs = sorted(dict.fromkeys(int(round(i * (len(shots) - 1) / max(1, ns - 1))) for i in range(ns))); n_samp = len(idxs)
        tmp_dir = pdir / "qa/.eval_frames_tmp"; shutil.rmtree(tmp_dir, ignore_errors=True); tmp_dir.mkdir(parents=True, exist_ok=True)
        md, ld, cd, rd, mids, blank_v, thumbs = [], [], [], [], [], 0, []
        try:
            for si in idxs:
                sh = shots[si]; s0, s1 = float(sh["start"]), min(dur - 0.08, float(sh["end"])); span = max(0.8, s1 - s0)
                ae = _extract_frame_rgb(vpath, round(s0 + min(0.55, span * 0.16), 3), tmp_dir / f"{sh['id']}_e.png")
                tl = round(s0 + max(0.65, min(span - 0.25, span * 0.76)), 3); al = _extract_frame_rgb(vpath, tl, tmp_dir / f"{sh['id']}_l.png")
                if float(al[704:720].mean()) > 165.0 and (float(al[704:720].mean()) - float(al[580:645].mean())) > 75.0: blank_v += 1
                st_l = al[96:540, 68:1212]; diff = float(np.mean(np.abs(st_l - ae[96:540, 68:1212]))); md.append(diff); mids.append(st_l)
                ld.append(_zone_edge_density(al[116:516, 76:456])); cd.append(_zone_edge_density(al[116:516, 456:824])); rd.append(_zone_edge_density(al[116:516, 824:1204]))
                th = Image.fromarray(al.astype(np.uint8), "RGB").resize((640, 360), Image.Resampling.LANCZOS); dr = ImageDraw.Draw(th)
                dr.rectangle([442, 6, 634, 28], fill=(18, 28, 36)); dr.text((448, 10), f"{sh['id']}@{tl:.1f}s dM={diff:.1f}", fill=(246, 231, 196)); thumbs.append(th)
            if out_grid_jpg and thumbs:
                grid = Image.new("RGB", (1280, 360 * math.ceil(len(thumbs) / 2)), (20, 24, 30))
                for i, th in enumerate(thumbs): grid.paste(th, ((i % 2) * 640, (i // 2) * 360))
                out_grid_jpg.parent.mkdir(parents=True, exist_ok=True); grid.save(out_grid_jpg, format="JPEG", quality=91)
        finally: shutil.rmtree(tmp_dir, ignore_errors=True)
        mean_m = float(np.mean(md)) if md else 0.0; act_f = sum(1 for d in md if d >= 2.2) / max(1, len(md))
        mean_id = float(np.mean([float(np.mean(np.abs(mids[i] - mids[i - 1]))) for i in range(1, len(mids))])) if len(mids) > 1 else 18.0
        ml, mc, mr = (float(np.mean(ld)) if ld else 0.0), (float(np.mean(cd)) if cd else 0.0), (float(np.mean(rd)) if rd else 0.0)
    mi = anti_ppt.get("metrics") or {}
    s_dc = 5.0 * (1.0 - min(1.0, float(mi.get("flat_depth_ratio", 1.0)) / 0.35)) + 5.0 * min(1.0, float(mi.get("camera_choreography_ratio", 0.0)) / 0.85)
    s_mo = 5.5 * min(1.0, mean_m / 7.5) + 4.5 * min(1.0, act_f / 0.90)
    s_bl = 5.5 * min(1.0, (mc + mr) / 0.11) + 4.5 * min(1.0, min(ml, mc, mr) / 0.032)
    s_vr = 5.0 * min(1.0, mean_id / 22.0) + 5.0 * min(1.0, float(mi.get("distinct_mechanism_count", 0)) / (4.0 if len(shots) <= 6 else 6.0))
    s_cr = (7.0 if blank_v == 0 else 0.0) + (3.0 if ((pdir / "audio/mix-receipt.json").is_file() or (pdir / "audio.wav").is_file()) else 1.5)
    tot = round(max(0.0, min(50.0, s_dc + s_mo + s_bl + s_vr + s_cr - 4.0 * len(anti_ppt.get("violations") or []))), 2)
    rep = {"schema": "opl_visual_review_report/v2", "layout_gate_version": "2026-12-20-v2.2-zero-leak-layout", "qa_source": qa_src, "ok": anti_ppt["ok"] and blank_v == 0 and tot >= 43.0 and mean_m >= 2.0, "anti_ppt_passed": anti_ppt["ok"], "project": str(pdir), "video_path": str(vpath), "video_sha256": sha256_file(vpath), "score_sha256": sha256_file(score_p), "total_score_50": tot, "subscores_10": {"depth_and_camera": round(s_dc, 2), "intra_shot_physical_motion": round(s_mo, 2), "stage_zone_visual_density": round(s_bl, 2), "inter_shot_apparatus_variety": round(s_vr, 2), "craft_apron_and_audio_sync": round(s_cr, 2)}, "measured_telemetry": {"sampled_shots": n_samp, "mean_intra_shot_motion_l1": round(mean_m, 3), "active_motion_shot_fraction": round(act_f, 3), "mean_inter_shot_diff_l1": round(mean_id, 3), "zone_edge_density": {"left": round(ml, 4), "center": round(mc, 4), "right": round(mr, 4)}, "blank_strip_violations": blank_v}, "anti_ppt_audit": anti_ppt}
    atomic_write_json(out_report_json or (pdir / "qa/visual_review_report.json"), rep); return rep


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", type=Path, required=True); ap.add_argument("--video", type=Path, default=None)
    ap.add_argument("--report-out", type=Path, default=None); ap.add_argument("--grid-out", type=Path, default=None)
    a = ap.parse_args(); rep = evaluate_rendered_video_50pt(a.project, a.video, a.report_out, a.grid_out) if a.video else audit_project_anti_ppt(a.project)
    print(json.dumps(rep, ensure_ascii=False, indent=2)); return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
