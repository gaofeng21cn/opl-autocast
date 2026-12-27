#!/usr/bin/env python3
"""Validate the machine-readable storyboard contract (`autocast_storyboard/v3`, `v2`, or legacy `v1`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

SCRIPT_DIR = Path(__file__).resolve().parent
SHARED_ENGINES_DIR = SCRIPT_DIR.parents[1] / "engines" / "shared"
for _p in (SCRIPT_DIR, SHARED_ENGINES_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from engine_registry import DEFAULT_ENGINE_ID, discover_engines
from theme_tokens import (
    SandboxPathError,
    is_safe_relative_script_ref,
    load_director_routing,
    resolve_sandboxed_script_path,
    resolve_shot_engine,
)

REQUIRED_V3_ROOT = ["schema", "episode_id", "title", "shots"]
REQUIRED_V3_SHOT = ["shot_id", "silent_read"]

ALLOWED_CHROME_PRESETS = {"papercut_walnut", "editorial_clean", "clinical_minimal", "none", "legacy_inset"}
ALLOWED_CHROME_MODES = {"external", "legacy_inset", "none"}
ALLOWED_TRANSITION_TYPES = {"cut", "fade", "wipeleft", "slideleft", "smoothleft"}
NARRATIVE_FORMAT_MODES = frozenset({
    "solo_storyteller",
    "cantonese_storyteller",
    "solo_polyglot_storyteller",
    "solo_fieldwork_flaneur",
    "solo_standup",
    "solo_standup_social",
})
CONTINUOUS_NARRATIVE_MECHANISMS = frozenset({
    "drawStoryPuppetTheatreStage",
    "drawComicPanelStrip",
    "drawStoryMapRoute",
    "drawSplitContrastStage",
    "drawArtifactLedgerBoard",
    "drawIllustratedStoryStage",
    "drawParallaxDioramaStage",
})

REQUIRED_V2_ROOT = ["schema", "episode_id", "title", "shots"]
REQUIRED_V2_SHOT = [
    "shot_id",
    "visual_mechanism",
    "camera_mode",
    "host_blocking",
    "silent_read",
]

REQUIRED_V1_ROOT = ["schema", "episode_id", "series_bible_ref", "logline", "anchor_prop", "visual_arc", "asset_plan", "shots", "review"]
REQUIRED_V1_SHOT = [
    "shot_id", "beat_ids", "fact_ids", "narration_ref", "visual_intent", "framing",
    "reading_order", "action_start", "action_change", "action_result", "carry_to_next",
    "asset_ids", "layer_order", "subtitle_safe_zone", "motion_envelope_notes", "events", "must_not_imply",
]
REQUIRED_V1_REVIEW = [
    "story_logic", "blocking", "asset_alpha_and_color", "exact_first_frame",
    "subtitle_clearance", "continuous_motion", "full_listening", "medical_review", "evidence_refs",
]


def missing(value: dict, keys: list[str], prefix: str) -> list[str]:
    return [f"{prefix}.{key}" for key in keys if key not in value or value[key] in (None, "", [], {})]


def _infer_project_root(storyboard_path: Path) -> Path:
    parent = storyboard_path.parent
    if parent.name == "preproduction":
        return parent.parent
    return parent


def _validate_script_ref(
    raw_ref: object,
    field_label: str,
    project_root: Path,
    engine_dir: Path | None,
    errors: list[str],
) -> None:
    if raw_ref is None or raw_ref == "":
        return
    if not isinstance(raw_ref, str) or not is_safe_relative_script_ref(raw_ref):
        errors.append(f"{field_label} '{raw_ref}' violates relative path sandbox (no '..', '~', or absolute paths)")
        return
    try:
        resolve_sandboxed_script_path(raw_ref, project_root, engine_dir, must_exist=False)
    except SandboxPathError as exc:
        errors.append(f"{field_label} failed sandbox check: {exc}")


def validate_v3(data: dict, path: Path) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    errors.extend(missing(data, REQUIRED_V3_ROOT, "root"))
    default_engine = str(data.get("engine_id") or DEFAULT_ENGINE_ID).strip() or DEFAULT_ENGINE_ID
    registry = discover_engines(probe_runtime=False)
    routes = load_director_routing()
    project_root = _infer_project_root(path)

    if default_engine not in registry:
        errors.append(f"root.engine_id '{default_engine}' is not registered in engine_registry")

    chrome_preset = data.get("chrome_preset")
    if chrome_preset is not None:
        if not isinstance(chrome_preset, str) or chrome_preset not in ALLOWED_CHROME_PRESETS:
            errors.append(f"root.chrome_preset '{chrome_preset}' must be one of {sorted(ALLOWED_CHROME_PRESETS)}")

    if "theme_tokens" in data and data["theme_tokens"] is not None and not isinstance(data["theme_tokens"], dict):
        errors.append("root.theme_tokens must be a mapping")

    shots = data.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("root.shots must contain at least 1 shot for autocast_storyboard/v3")
        shots = []

    used_engines: list[str] = []
    papercut_shots: list[dict] = []
    prev_t_end: float | None = None
    for index, shot in enumerate(shots):
        prefix = f"root.shots[{index}]"
        if not isinstance(shot, dict):
            errors.append(f"{prefix} must be a mapping")
            continue
        errors.extend(missing(shot, REQUIRED_V3_SHOT, prefix))
        sr = str(shot.get("silent_read") or "").strip()
        if len(sr) < 8:
            errors.append(f"{prefix}.silent_read must be >=8 chars")

        vkind = shot.get("visual_kind")
        if vkind is not None and vkind != "":
            if not isinstance(vkind, str) or vkind.strip() not in routes:
                errors.append(f"{prefix}.visual_kind '{vkind}' is not defined in director_routing.json")

        eff_eng = resolve_shot_engine(
            shot,
            root_engine_id=default_engine,
            engines_availability=None,
            routes=routes,
        )
        eng_dir: Path | None = None
        if eff_eng not in ("source_passthrough", "passthrough"):
            if eff_eng not in registry:
                errors.append(f"{prefix} resolved engine '{eff_eng}' is not registered in engine_registry")
            else:
                eng_dir = Path(registry[eff_eng]["engine_dir"])
                if not registry[eff_eng]["available"]:
                    warnings.append(
                        f"{prefix} engine '{eff_eng}' missing capabilities: {registry[eff_eng]['missing_capabilities']}"
                    )
        used_engines.append(eff_eng)
        if eff_eng == DEFAULT_ENGINE_ID:
            papercut_shots.append(shot)

        chrome_mode = shot.get("chrome_mode")
        if chrome_mode is not None:
            if not isinstance(chrome_mode, str) or chrome_mode not in ALLOWED_CHROME_MODES:
                errors.append(f"{prefix}.chrome_mode '{chrome_mode}' must be one of {sorted(ALLOWED_CHROME_MODES)}")

        if "theme_tokens" in shot and shot["theme_tokens"] is not None and not isinstance(shot["theme_tokens"], dict):
            errors.append(f"{prefix}.theme_tokens must be a mapping")

        # Validate sandboxed script references on shot, engine_params, and scene_deck custom_modules
        _validate_script_ref(shot.get("scene_script"), f"{prefix}.scene_script", project_root, eng_dir, errors)
        ep = shot.get("engine_params")
        if ep is not None and not isinstance(ep, dict):
            errors.append(f"{prefix}.engine_params must be a mapping")
        elif isinstance(ep, dict):
            _validate_script_ref(ep.get("scene_script"), f"{prefix}.engine_params.scene_script", project_root, eng_dir, errors)
            sdeck = ep.get("scene_deck")
            if isinstance(sdeck, dict) and isinstance(sdeck.get("scenes"), list):
                for s_idx, sc in enumerate(sdeck["scenes"]):
                    if isinstance(sc, dict) and sc.get("kind") == "custom_module":
                        mpath = sc.get("module_path")
                        if not mpath:
                            errors.append(f"{prefix}.engine_params.scene_deck.scenes[{s_idx}].module_path is required for custom_module")
                        else:
                            _validate_script_ref(
                                mpath,
                                f"{prefix}.engine_params.scene_deck.scenes[{s_idx}].module_path",
                                project_root,
                                eng_dir,
                                errors,
                            )

        # Validate overlays[]
        overlays = shot.get("overlays")
        if overlays is not None:
            if not isinstance(overlays, list):
                errors.append(f"{prefix}.overlays must be a list")
            else:
                for ov_idx, ov in enumerate(overlays):
                    ov_prefix = f"{prefix}.overlays[{ov_idx}]"
                    if not isinstance(ov, dict):
                        errors.append(f"{ov_prefix} must be a mapping")
                        continue
                    ov_eid = str(ov.get("engine_id") or "").strip()
                    if not ov_eid:
                        errors.append(f"{ov_prefix}.engine_id is required")
                        ov_eng_dir = None
                    elif ov_eid not in registry:
                        errors.append(f"{ov_prefix}.engine_id '{ov_eid}' is not registered in engine_registry")
                        ov_eng_dir = None
                    else:
                        ov_eng_dir = Path(registry[ov_eid]["engine_dir"])
                        used_engines.append(ov_eid)
                    _validate_script_ref(ov.get("scene_script"), f"{ov_prefix}.scene_script", project_root, ov_eng_dir, errors)
                    ov_ep = ov.get("engine_params")
                    if isinstance(ov_ep, dict):
                        _validate_script_ref(
                            ov_ep.get("scene_script"),
                            f"{ov_prefix}.engine_params.scene_script",
                            project_root,
                            ov_eng_dir,
                            errors,
                        )
                    if "t_offset" in ov and ov["t_offset"] is not None:
                        try:
                            if float(ov["t_offset"]) < 0.0:
                                errors.append(f"{ov_prefix}.t_offset must be >= 0")
                        except (TypeError, ValueError):
                            errors.append(f"{ov_prefix}.t_offset must be numeric")
                    if "duration" in ov and ov["duration"] is not None:
                        try:
                            if float(ov["duration"]) <= 0.0:
                                errors.append(f"{ov_prefix}.duration must be > 0")
                        except (TypeError, ValueError):
                            errors.append(f"{ov_prefix}.duration must be numeric")

        # Validate transition_in
        trans = shot.get("transition_in")
        if trans is not None:
            if not isinstance(trans, dict):
                errors.append(f"{prefix}.transition_in must be a mapping")
            else:
                ttype = str(trans.get("type") or "").strip()
                if ttype not in ALLOWED_TRANSITION_TYPES:
                    errors.append(f"{prefix}.transition_in.type '{ttype}' must be one of {sorted(ALLOWED_TRANSITION_TYPES)}")
                if "duration" in trans and trans["duration"] is not None:
                    try:
                        tdur = float(trans["duration"])
                        if tdur < 0.0 or tdur > 0.5:
                            errors.append(f"{prefix}.transition_in.duration ({tdur}) must be within [0.0, 0.5]")
                    except (TypeError, ValueError):
                        errors.append(f"{prefix}.transition_in.duration must be numeric")

        if "t_start" in shot or "t_end" in shot:
            try:
                ts = float(shot.get("t_start", 0.0))
                te = float(shot.get("t_end", 0.0))
                if te <= ts:
                    errors.append(f"{prefix} t_end ({te}) must exceed t_start ({ts})")
                if prev_t_end is not None and ts < prev_t_end - 1e-3:
                    errors.append(f"{prefix} t_start ({ts}) overlaps previous t_end ({prev_t_end})")
                prev_t_end = te
            except (TypeError, ValueError):
                errors.append(f"{prefix} t_start/t_end must be numeric")

    # Apply papercut-specific staging checks strictly to papercut_theatre shots when >=4 papercut shots exist.
    format_mode = str(data.get("format_mode") or "standard").strip() or "standard"
    director_profile = str(data.get("director_profile") or "").strip()
    is_narrative = format_mode in NARRATIVE_FORMAT_MODES or director_profile in ("narrative_storyteller", "narrative_standup")
    if len(papercut_shots) >= 4:
        blockings = {str(s.get("host_blocking") or (s.get("engine_params") or {}).get("host_blocking") or "").strip() for s in papercut_shots}
        blockings.discard("")
        offstage = sum(
            1
            for s in papercut_shots
            if str(s.get("host_blocking") or (s.get("engine_params") or {}).get("host_blocking") or "").strip() == "offstage"
        )
        min_blks = 2 if is_narrative else 3
        min_off = 0.35 if is_narrative else 0.20
        if len(blockings) < min_blks:
            errors.append(f"papercut_theatre shots require >={min_blks} distinct host_blocking modes (got {sorted(blockings)})")
        if (offstage / len(papercut_shots)) < min_off:
            errors.append(f"papercut_theatre shots require >={int(min_off * 100)}% offstage (got {offstage}/{len(papercut_shots)})")

    return {
        "status": "passed" if not errors else "blocked",
        "schema": "autocast_storyboard/v3",
        "path": str(path),
        "default_engine": default_engine,
        "engines_used": sorted(set(used_engines)),
        "shots": len(shots),
        "warnings": warnings,
        "errors": errors,
        "note": "Validates pluggable multi-engine storyboard/v3 contract with engine-scoped rules and path sandboxing.",
    }


def validate_v2(data: dict, path: Path) -> dict:
    errors: list[str] = []
    errors.extend(missing(data, REQUIRED_V2_ROOT, "root"))
    shots = data.get("shots")
    min_shots = 3 if data.get("episode_id") == "01_starter_episode" else 4
    if not isinstance(shots, list) or len(shots) < min_shots:
        errors.append(f"root.shots must contain at least {min_shots} shots for autocast_storyboard/v2")
        shots = shots if isinstance(shots, list) else []

    format_mode = str(data.get("format_mode") or "standard").strip() or "standard"
    director_profile = str(data.get("director_profile") or "").strip()
    is_narrative = format_mode in NARRATIVE_FORMAT_MODES or director_profile in ("narrative_storyteller", "narrative_standup")

    mechanisms: list[str] = []
    blockings: set[str] = set()
    offstage_count = 0
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append(f"root.shots[{index}] must be a mapping")
            continue
        errors.extend(missing(shot, REQUIRED_V2_SHOT, f"root.shots[{index}]"))
        sr = str(shot.get("silent_read") or "").strip()
        if len(sr) < 12:
            errors.append(f"root.shots[{index}].silent_read must describe a concrete >=12-char silent visual event")
        mech = str(shot.get("visual_mechanism") or "").strip()
        if mech:
            allow_repeat = mech.startswith("freeform_canvas:") or (is_narrative and mech in CONTINUOUS_NARRATIVE_MECHANISMS)
            if mechanisms and mechanisms[-1] == mech and not allow_repeat:
                errors.append(f"root.shots[{index}].visual_mechanism repeats previous shot mechanism ({mech})")
            mechanisms.append(mech)
        blk = str(shot.get("host_blocking") or "").strip()
        if blk:
            blockings.add(blk)
            if blk == "offstage":
                offstage_count += 1

    if shots:
        min_mechs = min(2 if len(shots) <= 4 else 3, len(shots)) if is_narrative else min(4, len(shots))
        min_blks = 2 if is_narrative else 3
        min_off = 0.35 if is_narrative else 0.20
        if len(set(mechanisms)) < min_mechs:
            errors.append(f"autocast_storyboard/v2 requires >={min_mechs} distinct visual_mechanism values (got {len(set(mechanisms))})")
        if len(blockings) < min_blks:
            errors.append(f"autocast_storyboard/v2 requires >={min_blks} distinct host_blocking modes (got {sorted(blockings)})")
        if (offstage_count / len(shots)) < min_off:
            errors.append(f"autocast_storyboard/v2 requires >={int(min_off * 100)}% offstage shots (got {offstage_count}/{len(shots)})")

    return {
        "status": "passed" if not errors else "blocked",
        "schema": "autocast_storyboard/v2",
        "path": str(path),
        "default_engine": DEFAULT_ENGINE_ID,
        "engines_used": [DEFAULT_ENGINE_ID],
        "shots": len(shots),
        "distinct_mechanisms": len(set(mechanisms)),
        "distinct_blockings": sorted(blockings),
        "offstage_ratio": round(offstage_count / len(shots), 3) if shots else 0.0,
        "errors": errors,
        "note": "Validates autocast_storyboard/v2 Anti-PPT & freeform Canvas2D planning contract.",
    }


def validate(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw) if path.suffix.lower() == ".json" else yaml.safe_load(raw)
    errors: list[str] = []
    if not isinstance(data, dict):
        errors.append("root must be a mapping")
        return {"status": "blocked", "path": str(path), "errors": errors}
    schema = data.get("schema")
    if schema == "autocast_storyboard/v3":
        return validate_v3(data, path)
    if schema == "autocast_storyboard/v2":
        return validate_v2(data, path)
    if schema != "paper_theatre_storyboard/v1":
        errors.append("root.schema must be autocast_storyboard/v3 (preferred), autocast_storyboard/v2, or paper_theatre_storyboard/v1")
    errors.extend(missing(data, REQUIRED_V1_ROOT, "root"))
    shots = data.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("root.shots must contain at least one shot")
        shots = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append(f"root.shots[{index}] must be a mapping")
            continue
        errors.extend(missing(shot, REQUIRED_V1_SHOT, f"root.shots[{index}]"))
        if shot.get("reading_order") and len(shot["reading_order"]) < 2:
            errors.append(f"root.shots[{index}].reading_order needs at least 2 reads")
        if shot.get("events") and not isinstance(shot["events"], list):
            errors.append(f"root.shots[{index}].events must be a list")
    review = data.get("review")
    if not isinstance(review, dict):
        errors.append("root.review must be a mapping")
    else:
        errors.extend(missing(review, REQUIRED_V1_REVIEW, "root.review"))
    return {
        "status": "passed" if not errors else "blocked",
        "schema": str(schema or ""),
        "path": str(path),
        "shots": len(shots),
        "errors": errors,
        "note": "This validates the planning contract; it does not approve medical meaning, assets, motion, listening, or release.",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("storyboard", type=Path)
    args = parser.parse_args()
    result = validate(args.storyboard.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
