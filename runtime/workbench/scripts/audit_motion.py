#!/usr/bin/env python3
"""Locate motion review points from Score declarations and timing.

This is a locating report, not a semantic approval gate.  It reads the current
Score, identifies repeated shot recipes, missing action-arc evidence, long
event gaps and absent representative-shot metadata, then writes a stable JSON
report.  All findings are non-blocking so directors can continue with a
partial or exploratory score.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from _opl_file_hash import sha256_file
from typing import Any


SCHEMA = "medical_motion_audit/v1"
PHASES = ("prepare", "action", "reaction", "settle")
REQUIRED_RECIPE_FIELDS = ("audience_read", "visual_anchor", "primary_motion", "motion_arc")


def canonical(value: Any) -> str:
    if isinstance(value, dict):
        value = {str(k): value[k] for k in sorted(value)}
    return " ".join(json.dumps(value, ensure_ascii=False, sort_keys=True).split())


def sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return sha256_file(path)


def load_score(project: Path, explicit: Path | None) -> tuple[dict, Path]:
    score_path = explicit or project / "score.json"
    if not score_path.is_absolute():
        score_path = project / score_path
    payload = json.loads(score_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("score.json 必须是对象")
    return payload, score_path


def event_points(shot: dict) -> list[tuple[str, float, str]]:
    points: list[tuple[str, float, str]] = []
    for name, raw in (shot.get("events") or {}).items():
        if isinstance(raw, dict):
            value = raw.get("time", raw.get("at"))
            phase = str(raw.get("phase", ""))
        else:
            value = raw
            phase = ""
        try:
            local = float(value)
        except (TypeError, ValueError):
            continue
        if local < 0:
            continue
        points.append((str(name), local, phase))
    return sorted(points, key=lambda item: item[1])


def explicit_phase_evidence(shot: dict, points: list[tuple[str, float, str]]) -> dict[str, list[str]]:
    """Read phase declarations attached to events or director metadata."""
    phases: dict[str, list[str]] = {phase: [] for phase in PHASES}
    for name, _time, phase in points:
        if phase in phases:
            phases[phase].append(name)
    mapping = shot.get("event_phases")
    if isinstance(mapping, dict):
        for name, values in mapping.items():
            values = values if isinstance(values, list) else [values]
            for phase in PHASES:
                if phase in values:
                    phases[phase].append(str(name))
    evidence = shot.get("phase_evidence")
    if isinstance(evidence, dict):
        for phase in PHASES:
            if evidence.get(phase):
                phases[phase].append("director_evidence")
    return phases


def debt(code: str, detail: str, *, shot: str | None = None, owner: str = "story-directing", **extra: Any) -> dict:
    item = {
        "code": code,
        "owner_stage": owner,
        "blocks_stage_progress": False,
        "detail": detail,
    }
    if shot:
        item["shot"] = shot
    item.update(extra)
    return item


def audit(project: Path, score_path: Path | None = None) -> dict:
    score, resolved_score = load_score(project, score_path)
    shots = [shot for shot in score.get("shots", []) if isinstance(shot, dict)]
    duration = float(score.get("duration", 0) or 0)
    debts: list[dict] = []
    signatures: defaultdict[str, list[str]] = defaultdict(list)
    event_signatures: defaultdict[str, list[str]] = defaultdict(list)
    per_shot: list[dict] = []

    legacy_generated = (score.get("motion_review") or {}).get("schema") == "motion_director_evidence/v1"
    previous_end = 0.0
    for index, shot in enumerate(shots):
        shot_id = str(shot.get("id", f"shot-{index + 1}"))
        try:
            start = float(shot.get("start", 0))
            end = float(shot.get("end", start))
        except (TypeError, ValueError):
            start, end = 0.0, 0.0
        span = max(0.0, end - start)
        points = event_points(shot)
        recipe = shot.get("shot_recipe", shot.get("recipe"))
        recipe_key = canonical(recipe) if recipe else ""
        if recipe_key:
            signatures[recipe_key].append(shot_id)
        # Keep raw event order visible even when prose differs. This locates
        # possible reuse; it never decides whether the stories are identical.
        event_key = canonical([name for name, _time, _phase in points]) if points else ""
        if event_key:
            event_signatures[event_key].append(shot_id)
        phases = {phase: [] for phase in PHASES} if legacy_generated else explicit_phase_evidence(shot, points)
        missing_phases = [phase for phase in PHASES if not phases[phase]]
        if isinstance(recipe, dict):
            for field in REQUIRED_RECIPE_FIELDS:
                value = recipe.get(field, "")
                if field == "motion_arc" and not str(value).strip():
                    value = shot.get("motion_arc", "")
                if not str(value).strip():
                    debts.append(debt("shot_recipe_missing_field", f"缺少导演交接字段 {field}", shot=shot_id))
        elif not str(recipe or "").strip():
            debts.append(debt("shot_recipe_missing", "镜头没有自然语言导演交接，无法判断观看任务与动作责任", shot=shot_id))
        if any(phases.values()) and missing_phases:
            debts.append(debt(
                "motion_phase_evidence_incomplete",
                "动作弧缺少 " + ", ".join(missing_phases) + " 的事件或导演说明",
                shot=shot_id,
                missing_phases=missing_phases,
            ))
        if not points:
            debts.append(debt("shot_has_no_named_events", "镜头没有命名事件；可能是有意静止，也可能无法定位动作落点", shot=shot_id, owner="visual-review"))
        event_times = [time for _name, time, _phase in points if 0 <= time <= span]
        gaps = []
        if event_times:
            anchors = [0.0, *event_times, span]
            gaps = [round(b - a, 3) for a, b in zip(anchors, anchors[1:]) if b >= a]
        max_gap = max(gaps, default=span)
        hold_review = shot.get("motion_quality_review") if isinstance(shot.get("motion_quality_review"), dict) else {}
        hold_reason = shot.get("hold_reason") or (recipe.get("hold_reason") if isinstance(recipe, dict) else None)
        # Keep long intervals visible even with a declared reading/settle
        # responsibility; declarations are context for watching the scene.
        intentional_hold = bool(not legacy_generated and hold_reason and hold_review.get("status") == "intentional_reading_hold")
        # We have read no implementation or frames. A declaration cannot remove
        # a locating interval or certify its actual pacing.
        if span >= 6 and max_gap >= max(2.5, span * 0.45):
            debts.append(debt(
                "long_motion_dead_zone",
                f"最长事件间隔 {max_gap:.2f}s；需确认这是有意呼吸/阅读停留，还是没有发展与结果",
                shot=shot_id,
                owner="visual-review",
                max_gap=max_gap,
            ))
        if event_times and span >= 2.0:
            first_event = min(event_times)
            last_event = max(event_times)
            tail_margin = round(span - last_event, 3)
            if span >= 3.5 and first_event >= 1.8:
                debts.append(debt(
                    "opening_empty_wait",
                    f"镜头开场 {first_event:.2f}s 后才出现首个命名事件；核对开镜是否已有稳定承接画面，避免空台干等",
                    shot=shot_id,
                    owner="visual-review",
                    first_event_seconds=round(first_event, 3),
                ))
            if tail_margin < 0.65:
                debts.append(debt(
                    "event_too_close_to_shot_end",
                    f"末个命名事件距镜尾仅 {tail_margin:.2f}s（< 0.65s 保护带）；核对落定结果或结论文字是否来得及读完",
                    shot=shot_id,
                    owner="story-directing",
                    tail_margin_seconds=tail_margin,
                ))
        if index and start < previous_end - 0.02:
            debts.append(debt("shot_overlap", f"镜头与前一镜重叠 {previous_end - start:.3f}s", shot=shot_id, owner="media-production"))
        if start > previous_end + 0.02:
            debts.append(debt("shot_gap", f"镜头之间存在 {start - previous_end:.3f}s 未归属区间", shot=shot_id, owner="story-directing"))
        previous_end = max(previous_end, end)
        per_shot.append({
            "id": shot_id,
            "start": start,
            "end": end,
            "duration": round(span, 3),
            "event_count": len(points),
            "event_names": [name for name, _time, _phase in points],
            "max_event_gap": round(max_gap, 3),
            "phase_coverage": {phase: bool(values) for phase, values in phases.items()},
            "missing_phases": missing_phases,
            "phase_evidence_source": "explicit_declarations" if any(phases.values()) else None,
            "evidence_scope": "score_declarations_only_no_frame_observation",
            "legacy_auto_enriched": legacy_generated,
            "hold_review": {
                "status": hold_review.get("status") if hold_review else None,
                "reason": hold_reason,
                "intentional": intentional_hold,
            },
        })

    for key, ids in signatures.items():
        if len(ids) > 1:
            debts.append(debt(
                "repeated_shot_recipe",
                f"多个镜头共享相同导演交接（{len(ids)} 个）",
                owner="story-directing",
                shots=ids,
                signature_sha256=hashlib.sha256(key.encode("utf-8")).hexdigest(),
            ))
    for key, ids in event_signatures.items():
        if len(ids) > 1 and len(shots) >= 4:
            debts.append(debt("repeated_event_signature", f"多个镜头的事件命名与顺序相同（{len(ids)} 个）", owner="story-directing", shots=ids))

    representative = score.get("signature_shot") or score.get("representative_shot")
    if not representative:
        debts.append(debt(
            "representative_shot_unregistered",
            "Score 没有登记 signature_shot/representative_shot；本集缺少可先验收的代表镜头入口",
            owner="story-directing",
        ))

    def has_carrier(shot: dict) -> bool:
        if isinstance(shot.get("carrier"), str) and shot.get("carrier", "").strip():
            return True
        recipe = shot.get("shot_recipe")
        return isinstance(recipe, dict) and isinstance(recipe.get("carrier"), str) and bool(recipe.get("carrier", "").strip())

    if shots and not all(has_carrier(shot) for shot in shots):
        debts.append(debt("carrier_continuity_unreported", "至少一个镜头没有登记跨镜承接物，需在邻镜审片确认桌面状态是否连续", owner="story-directing"))
    if shots and len(shots) > 1 and not all("transition" in shot for shot in shots[1:]):
        debts.append(debt("transition_intent_unreported", "镜头之间未登记转场/承接意图；允许硬切，但需要导演在邻镜中说明关系", owner="visual-review"))
    positive_spans = [row["duration"] for row in per_shot if row["duration"] > 0]
    if len(positive_spans) >= 5:
        cadence_ratio = round(max(positive_spans) / min(positive_spans), 3)
        if cadence_ratio < 1.35:
            debts.append(debt(
                "uniform_shot_cadence",
                f"全片 {len(positive_spans)} 个镜头时长极差比仅 {cadence_ratio:.2f}x（最长 {max(positive_spans):.2f}s / 最短 {min(positive_spans):.2f}s）；核对节奏是否过于均等像翻页",
                owner="story-directing",
                cadence_ratio=cadence_ratio,
            ))
    if duration and previous_end > duration + 0.02:
        debts.append(debt("score_exceeds_duration", "镜头尾部超出 Score duration", owner="media-production"))

    # These findings locate material for a director or visual reviewer. They
    # are not confirmed defects because this command has not watched source
    # frames or normal-speed motion. Keep them separate from structural debts
    # (invalid timing, missing recipe data, or overlaps) so a report cannot
    # imply that a large count of locators is a large count of broken shots.
    locator_codes = {
        "motion_phase_evidence_incomplete", "long_motion_dead_zone",
        "shot_has_no_named_events", "repeated_shot_recipe",
        "repeated_event_signature", "representative_shot_unregistered",
        "carrier_continuity_unreported",
        "transition_intent_unreported",
        "event_too_close_to_shot_end", "opening_empty_wait",
        "uniform_shot_cadence",
    }
    review_locators = [item for item in debts if item.get("code") in locator_codes]
    debts = [item for item in debts if item.get("code") not in locator_codes]
    repeated_count = sum(max(0, len(ids) - 1) for ids in signatures.values())
    return {
        "schema": SCHEMA,
        "status": "completed",
        "project": str(project),
        "score": str(resolved_score),
        "score_sha256": sha256(resolved_score),
        "duration": duration,
        "shot_count": len(shots),
        "event_count": sum(row["event_count"] for row in per_shot),
        "unique_recipe_count": len(signatures),
        "recipe_repetition_ratio": round(repeated_count / len(shots), 4) if shots else 0,
        "representative_shot": representative,
        "shots": per_shot,
        "quality_debt": debts,
        "review_locators": review_locators,
        "summary": {
            "quality_debt_count": len(debts),
            "review_locator_count": len(review_locators),
            "blocking_debt_count": 0,
            "next_owner_stages": sorted({item["owner_stage"] for item in debts}),
            "progress_first": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--score", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()
    try:
        report = audit(args.project.resolve(), args.score)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        report = {
            "schema": SCHEMA,
            "status": "diagnostic",
            "project": str(args.project.resolve()),
            "quality_debt": [debt("motion_audit_unavailable", str(exc), owner="story-directing")],
            "summary": {"quality_debt_count": 1, "blocking_debt_count": 0, "progress_first": True},
        }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))


if __name__ == "__main__":
    main()
