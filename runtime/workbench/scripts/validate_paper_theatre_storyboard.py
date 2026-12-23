#!/usr/bin/env python3
"""Validate the machine-readable storyboard contract (`autocast_storyboard/v3`, `v2`, or legacy `v1`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from engine_registry import DEFAULT_ENGINE_ID, discover_engines

REQUIRED_V3_ROOT = ["schema", "episode_id", "title", "shots"]
REQUIRED_V3_SHOT = ["shot_id", "silent_read"]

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


def validate_v3(data: dict, path: Path) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    errors.extend(missing(data, REQUIRED_V3_ROOT, "root"))
    default_engine = str(data.get("engine_id") or DEFAULT_ENGINE_ID).strip() or DEFAULT_ENGINE_ID
    registry = discover_engines(probe_runtime=False)
    if default_engine not in registry:
        errors.append(f"root.engine_id '{default_engine}' is not registered in engine_registry")

    shots = data.get("shots")
    if not isinstance(shots, list) or not shots:
        errors.append("root.shots must contain at least 1 shot for autocast_storyboard/v3")
        shots = []

    used_engines: list[str] = []
    papercut_shots: list[dict] = []
    prev_t_end: float | None = None
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            errors.append(f"root.shots[{index}] must be a mapping")
            continue
        errors.extend(missing(shot, REQUIRED_V3_SHOT, f"root.shots[{index}]"))
        sr = str(shot.get("silent_read") or "").strip()
        if len(sr) < 8:
            errors.append(f"root.shots[{index}].silent_read must be >=8 chars")
        eff_eng = str(shot.get("engine_override") or default_engine).strip() or default_engine
        if eff_eng not in ("source_passthrough", "passthrough"):
            if eff_eng not in registry:
                errors.append(f"root.shots[{index}].engine_override '{eff_eng}' is not registered in engine_registry")
            elif not registry[eff_eng]["available"]:
                warnings.append(
                    f"root.shots[{index}] engine '{eff_eng}' missing capabilities: {registry[eff_eng]['missing_capabilities']}"
                )
        used_engines.append(eff_eng)
        if eff_eng == DEFAULT_ENGINE_ID:
            papercut_shots.append(shot)

        if "t_start" in shot or "t_end" in shot:
            try:
                ts = float(shot.get("t_start", 0.0))
                te = float(shot.get("t_end", 0.0))
                if te <= ts:
                    errors.append(f"root.shots[{index}] t_end ({te}) must exceed t_start ({ts})")
                if prev_t_end is not None and ts < prev_t_end - 1e-3:
                    errors.append(f"root.shots[{index}] t_start ({ts}) overlaps previous t_end ({prev_t_end})")
                prev_t_end = te
            except (TypeError, ValueError):
                errors.append(f"root.shots[{index}] t_start/t_end must be numeric")

    # Apply papercut-specific staging checks strictly to papercut_theatre shots when >=4 papercut shots exist.
    if len(papercut_shots) >= 4:
        blockings = {str(s.get("host_blocking") or (s.get("engine_params") or {}).get("host_blocking") or "").strip() for s in papercut_shots}
        blockings.discard("")
        offstage = sum(
            1
            for s in papercut_shots
            if str(s.get("host_blocking") or (s.get("engine_params") or {}).get("host_blocking") or "").strip() == "offstage"
        )
        if len(blockings) < 3:
            errors.append(f"papercut_theatre shots require >=3 distinct host_blocking modes (got {sorted(blockings)})")
        if (offstage / len(papercut_shots)) < 0.20:
            errors.append(f"papercut_theatre shots require >=20% offstage (got {offstage}/{len(papercut_shots)})")

    return {
        "status": "passed" if not errors else "blocked",
        "schema": "autocast_storyboard/v3",
        "path": str(path),
        "default_engine": default_engine,
        "engines_used": sorted(set(used_engines)),
        "shots": len(shots),
        "warnings": warnings,
        "errors": errors,
        "note": "Validates pluggable multi-engine storyboard/v3 contract with engine-scoped rules.",
    }


def validate_v2(data: dict, path: Path) -> dict:
    errors: list[str] = []
    errors.extend(missing(data, REQUIRED_V2_ROOT, "root"))
    shots = data.get("shots")
    min_shots = 3 if data.get("episode_id") == "01_starter_episode" else 4
    if not isinstance(shots, list) or len(shots) < min_shots:
        errors.append(f"root.shots must contain at least {min_shots} shots for autocast_storyboard/v2")
        shots = shots if isinstance(shots, list) else []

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
            if mechanisms and mechanisms[-1] == mech and not mech.startswith("freeform_canvas:"):
                errors.append(f"root.shots[{index}].visual_mechanism repeats previous shot mechanism ({mech})")
            mechanisms.append(mech)
        blk = str(shot.get("host_blocking") or "").strip()
        if blk:
            blockings.add(blk)
            if blk == "offstage":
                offstage_count += 1

    if shots:
        if len(set(mechanisms)) < min(4, len(shots)):
            errors.append(f"autocast_storyboard/v2 requires >=4 distinct visual_mechanism values (got {len(set(mechanisms))})")
        if len(blockings) < 3:
            errors.append(f"autocast_storyboard/v2 requires >=3 distinct host_blocking modes (got {sorted(blockings)})")
        if (offstage_count / len(shots)) < 0.20:
            errors.append(f"autocast_storyboard/v2 requires >=20% offstage shots (got {offstage_count}/{len(shots)})")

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
