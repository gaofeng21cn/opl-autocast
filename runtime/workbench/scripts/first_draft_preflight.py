#!/usr/bin/env python3
"""Create a read-only first-draft quality brief for one paper-theatre project.

Read asset admission, pose-specific scale calibration and existing review
evidence. Visual composition and character performance are reviewed on preview
frames and normal-speed motion.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
from _opl_file_hash import sha256_file
import json
import re
from pathlib import Path
from typing import Any

from check_animation_assets import check_assets
from scene_scale_contract import (
    READY_STATUSES,
    diagram_class,
    TEST_FIT_READY_STATUSES,
    is_diagram,
    is_human,
)


SCHEMA = "medical_first_draft_preflight/v1"


def _used_asset_ids(manifest: dict[str, Any]) -> set[str]:
    used: set[str] = set()
    for shot in manifest.get("shots", []):
        if isinstance(shot, dict):
            used.update(item for item in shot.get("asset_ids", []) if isinstance(item, str))
    return used


def _human_asset(item: dict[str, Any]) -> bool:
    return is_human(item)


def _check_rig_atlas_bounds(
    project: Path,
    all_assets: list[dict[str, Any]],
    human_assets: list[dict[str, Any]],
) -> list[str]:
    """Verify calibrated source_size and puppet rig.json part bounds against actual character atlas pixels."""
    try:
        from PIL import Image
    except ImportError:
        return []
    if not human_assets:
        return []

    rig_files: dict[str, list[Path]] = {}
    for asset in all_assets:
        if isinstance(asset, dict) and asset.get("role") == "rig" and isinstance(asset.get("path"), str):
            aid = str(asset.get("asset_id") or "")
            base_id = aid[:-4] if aid.endswith("_rig") else aid
            candidate = (project / asset["path"]).resolve()
            if candidate.is_file():
                rig_files.setdefault(base_id, []).append(candidate)

    src_rigs = sorted((project / "src").glob("*rig*.json")) if (project / "src").is_dir() else []
    mismatches: list[str] = []

    for item in human_assets:
        aid = str(item.get("asset_id") or "")
        rel_path = item.get("path")
        if not isinstance(rel_path, str) or not rel_path.strip():
            continue
        source = (project / rel_path).resolve()
        if not source.is_file():
            continue
        try:
            with Image.open(source) as im:
                img_w, img_h = im.size
        except OSError:
            continue

        calibration = ((item.get("human_scale") or {}).get("calibration")) or {}
        src_size = calibration.get("source_size")
        if calibration.get("status") == "calibrated" and isinstance(src_size, dict):
            sw, sh = src_size.get("width"), src_size.get("height")
            if isinstance(sw, int) and isinstance(sh, int) and (sw, sh) != (img_w, img_h):
                mismatches.append(f"{aid}:calibrated_size_mismatch({img_w}x{img_h}!={sw}x{sh})")

        paired_rigs = list(rig_files.get(aid, []))
        for candidate in src_rigs:
            if candidate in paired_rigs:
                continue
            try:
                rdata = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rdata, dict) or not isinstance(rdata.get("parts"), dict):
                continue
            if (
                rdata.get("imageId") == aid
                or rdata.get("actorId") == aid
                or (len(human_assets) == 1 and item.get("role") == "atlas")
            ):
                paired_rigs.append(candidate)

        for rig_path in paired_rigs:
            try:
                rdata = json.loads(rig_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            parts = rdata.get("parts") if isinstance(rdata, dict) else None
            if not isinstance(parts, dict):
                continue
            for pname, rect in parts.items():
                if not isinstance(rect, dict):
                    continue
                x, y, w, h = rect.get("x"), rect.get("y"), rect.get("w"), rect.get("h")
                if all(isinstance(v, (int, float)) for v in (x, y, w, h)):
                    if x < 0 or y < 0 or x + w > img_w or y + h > img_h:
                        mismatches.append(
                            f"{aid}:{rig_path.name}:{pname}_out_of_bounds({x}+{w}>{img_w} or {y}+{h}>{img_h})"
                        )
                        break
    return mismatches


def _manifest_brief(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {
            "status": "missing",
            "path": str(manifest_path),
            "assets": 0,
            "used_assets": 0,
            "human_assets": 0,
            "human_scale_calibrated": 0,
            "human_scale_pending": [],
            "animation_references": 0,
            "scale_contract": {"status": "missing", "enforcement_required": False},
            "check": {"status": "missing_manifest"},
        }
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hydration_path = manifest_path.parent / "storage-hydration.json"
    hydrated_shas: dict[str, str] = {}
    if hydration_path.is_file():
        try:
            hdata = json.loads(hydration_path.read_text(encoding="utf-8"))
            hydrated_shas = {
                str(e.get("rel_path")): str(e.get("sha256"))
                for e in (hdata.get("entries") or [])
                if isinstance(e, dict) and e.get("rel_path") and e.get("sha256")
            }
        except (OSError, ValueError):
            hydrated_shas = {}
    try:
        check = check_assets(manifest_path)
    except ValueError as exc:
        msg = str(exc)
        prefix = "Missing asset or evidence: "
        if hydrated_shas and msg.startswith(prefix) and msg[len(prefix):] in hydrated_shas:
            check = {"status": "sealed_dehydrated", "hydrated_entries": len(hydrated_shas)}
        else:
            raise
    assets = manifest.get("assets", [])
    by_id = {item.get("asset_id"): item for item in assets if isinstance(item, dict)}
    used_ids = _used_asset_ids(manifest)
    used = [by_id[aid] for aid in sorted(used_ids) if aid in by_id]
    contract = manifest.get("scale_contract") or {}
    declared_human_ids = contract.get("human_asset_ids")
    if not isinstance(declared_human_ids, list):
        declared_human_ids = []
    declared_human_ids = [item for item in declared_human_ids if isinstance(item, str)]
    # Semantic identity is declared by the director; labels and names are not proof.
    human = [item for item in used if _human_asset(item) or item.get("asset_id") in declared_human_ids]
    diagrams = [item for item in used if is_diagram(item)]
    pending = []
    calibrated = 0
    for item in human:
        scale = item.get("human_scale") or {}
        calibration = scale.get("calibration") or {}
        if calibration.get("status") == "calibrated" and calibration.get("source_sha256"):
            rel_item = item.get("path", "")
            source = (manifest_path.parent / rel_item).resolve()
            actual_sha = (
                sha256_file(source)
                if source.is_file()
                else hydrated_shas.get(rel_item)
            )
            if actual_sha == calibration.get("source_sha256"):
                calibrated += 1
                continue
        pending.append(item.get("asset_id"))
    rig_mismatches = _check_rig_atlas_bounds(manifest_path.parent, assets, human)
    ppcm = contract.get("pixels_per_cm")
    human_ids = [item.get("asset_id") for item in human]
    human_id_mismatch = sorted(set(human_ids) ^ set(declared_human_ids))
    human_diagram_conflict = sorted(
        item.get("asset_id") for item in diagrams if item.get("asset_id") in declared_human_ids
    )
    test_fit = contract.get("same_scene_test_fit") or {}
    test_fit_status = test_fit.get("status") if isinstance(test_fit, dict) else None
    test_fit_ready = not human or test_fit_status in TEST_FIT_READY_STATUSES
    contract_ready = bool(
        human
        and isinstance(ppcm, (int, float))
        and not isinstance(ppcm, bool)
        and ppcm > 0
        and contract.get("status") in READY_STATUSES
        and not pending
        and not rig_mismatches
        and not human_id_mismatch
        and not human_diagram_conflict
        and test_fit_ready
    ) if human else (not human_id_mismatch and not rig_mismatches)
    scale_summary = {
        "status": contract.get("status", "not_applicable" if not human else "missing"),
        "enforcement_required": contract.get("enforcement") == "required",
        "pixels_per_cm": ppcm,
        "human_asset_ids": human_ids,
        "declared_human_asset_ids": declared_human_ids,
        "human_asset_id_mismatch": human_id_mismatch,
        "human_diagram_conflict": human_diagram_conflict,
        "human_scale_pending": pending,
        "rig_atlas_mismatches": rig_mismatches,
        "diagram_layer_exempt": [item.get("asset_id") for item in diagrams],
        "diagram_classes": {item.get("asset_id"): diagram_class(item) for item in diagrams},
        "same_scene_test_fit": test_fit,
        "same_scene_test_fit_ready": test_fit_ready,
        "ready": contract_ready,
        "basis": contract.get("basis"),
    }
    return {
        "status": "present",
        "path": str(manifest_path),
        "assets": len(assets),
        "used_assets": len(used),
        "human_assets": len(human),
        "human_scale_calibrated": calibrated,
        "human_scale_pending": pending,
        "animation_references": len(manifest.get("animation_references") or []),
        "scale_contract": scale_summary,
        "check": check,
    }


def _naturalness_brief(project: Path) -> dict[str, Any]:
    """Read deterministic evidence bindings without approving naturalness.

    A JSON file is a handoff record, not a quality gate.  In particular, a
    root ``status: passed`` plus present keys is never promoted to a machine
    approval.  The actual decision remains a per-shot visual review at the
    original, mobile and normal-speed views.
    """
    path = project / "qa" / "naturalness-review.json"
    required = [
        "text_readability", "complete_body_continuity", "action_causality",
        "contact_and_settle", "text_free_readback", "mobile_readability",
    ]
    if not path.is_file():
        return {
            "status": "not_provided",
            "path": str(path),
            "declared_status": None,
            "missing": required,
            "review_required": True,
            "binding": {"evidence_refs": [], "missing_evidence": [], "shot_records": 0},
            "note": "JSON不是自然性门；导演和视觉QA须回到逐镜实际帧、手机宽度和正常速度复核。",
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "status": "unreadable",
            "path": str(path),
            "declared_status": None,
            "error": str(exc),
            "missing": required,
            "review_required": True,
            "binding": {"evidence_refs": [], "missing_evidence": [], "shot_records": 0},
            "note": "记录不可读；不得把机器错误或缺失记录写成自然性通过。",
        }

    def _refs(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str) and item]
        return []

    # Support both the older flat review and the newer per-shot review, but
    # only inspect whether evidence is bound to files that exist.  The values
    # of text/body/action fields are semantic judgements for a human reviewer.
    evidence_refs = _refs(payload.get("evidence"))
    shot_records = payload.get("shots") if isinstance(payload.get("shots"), dict) else {}
    if isinstance(shot_records, dict):
        for record in shot_records.values():
            if isinstance(record, dict):
                evidence_refs.extend(_refs(record.get("evidence")))
    evidence_refs = list(dict.fromkeys(evidence_refs))
    missing_evidence = []
    for ref in evidence_refs:
        candidate = (project / ref).resolve()
        try:
            candidate.relative_to(project)
        except ValueError:
            missing_evidence.append(ref)
            continue
        if not candidate.is_file():
            missing_evidence.append(ref)
    missing = [key for key in required if key in payload and payload.get(key) in (None, "", "pending")]
    return {
        "status": "review_required",
        "path": str(path),
        "declared_status": payload.get("status"),
        "missing": missing,
        "reviewed_version": payload.get("reviewed_version"),
        "scope": payload.get("scope") or payload.get("review_method"),
        "review_required": True,
        "binding": {
            "evidence_refs": evidence_refs,
            "missing_evidence": missing_evidence,
            "shot_records": len(shot_records) if isinstance(shot_records, dict) else 0,
        },
        "note": "仅回读版本、范围和证据路径；根 status/字段存在不构成自然性通过，必须逐镜视觉Review。",
    }


_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_STRING_LITERAL_RE = re.compile(r"(['\"`])((?:\\.|(?!\1)[^\\\n])*)\1")
_DOUBLE_NEG_CROSS_RE = re.compile(r"[×✕✖].*(?:不能|不是|别|勿|并非|不要|不可|不用|不该)|(?:不能|不是|别|勿|并非|不要|不可|不用|不该).*[×✕✖]")
_KAITI_FONT_RE = re.compile(r"['\"][^'\"]*(?:Kaiti\s*SC|STKaiti)[^'\"]*['\"]")
_PIXEL_STRICT_REVEAL_RE = re.compile(r"\b(?:im|imgA|aImg)\.width\s*!==\s*(?:other|imgB|bImg)\.width\b")
_DARK_MAT_HEADING_RE = re.compile(
    r"\b(?:title|drawFittedStageHeading)\s*\([^;\n]*,\s*(?:true\b|\{[^{}\n]*\bdark\s*:\s*true\b)"
)
_DARK_INK_ARG_RE = re.compile(r"^(?:ink|_ink|['\"]#(?:163f3a|0a1917|132a25|111|000)['\"])$", re.IGNORECASE)


def _extract_balanced_span(text: str, open_pos: int, open_ch: str, close_ch: str) -> str:
    depth = 0
    quote: str | None = None
    escaped = False
    for idx in range(open_pos, len(text)):
        ch = text[idx]
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[open_pos : idx + 1]
    return text[open_pos : min(len(text), open_pos + 1200)]


def _split_call_args(call_expr: str) -> list[str]:
    inner = call_expr.strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1]
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    quote: str | None = None
    escaped = False
    for ch in inner:
        if quote is not None:
            cur.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            cur.append(ch)
        elif ch in ("(", "[", "{"):
            depth += 1
            cur.append(ch)
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def _load_manifest_asset_dimensions(project: Path) -> dict[str, tuple[int, int]]:
    """Read header-only image dimensions for declared assets so reveal pairs are validated pre-render."""
    manifest_path = project / "asset_manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        from PIL import Image
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (ImportError, OSError, ValueError):
        return {}
    dims: dict[str, tuple[int, int]] = {}
    for item in manifest.get("assets") or []:
        if not isinstance(item, dict):
            continue
        aid = item.get("asset_id")
        rel = item.get("path")
        if not isinstance(aid, str) or not isinstance(rel, str) or not rel.strip():
            continue
        cand = (project / rel).resolve()
        if not cand.is_file():
            continue
        try:
            with Image.open(cand) as im:
                w, h = im.size
                if w > 0 and h > 0:
                    dims[aid] = (w, h)
        except OSError:
            continue
    return dims


def _unquote_ts_string(expr: str) -> str | None:
    expr = expr.strip()
    if len(expr) >= 2 and expr[0] in ("'", '"', "`") and expr[-1] == expr[0]:
        body = expr[1:-1]
        if "${" not in body:
            return body
    return None


def inspect_visual_guardrails(project: Path) -> dict[str, Any]:
    """Fast static pre-render lint for recurring stage typography, contrast, and 1:1 reveal defects."""
    src_dir = project / "src"
    if not src_dir.is_dir():
        return {"count": 0, "by_rule": {}, "findings": []}
    asset_dims = _load_manifest_asset_dimensions(project)
    findings: list[dict[str, Any]] = []
    for ts_path in sorted(src_dir.rglob("*.ts")):
        if "kit" in ts_path.parts:
            continue
        raw = ts_path.read_text(encoding="utf-8", errors="ignore")
        clean = _COMMENT_RE.sub(lambda m: "".join("\n" if ch == "\n" else " " for ch in m.group(0)), raw)
        rel_name = ts_path.name
        line_no = lambda pos: clean.count("\n", 0, pos) + 1

        for m in _KAITI_FONT_RE.finditer(clean):
            findings.append({
                "rule_id": "G10_legacy_kaiti_font",
                "file": rel_name,
                "line": line_no(m.start()),
                "message": "源码显式使用 Kaiti SC/STKaiti 细楷体，360px 易粘连；请改用无衬线粗体",
            })
        for m in _STRING_LITERAL_RE.finditer(clean):
            lit = m.group(2)
            if _DOUBLE_NEG_CROSS_RE.search(lit):
                findings.append({
                    "rule_id": "G02_double_negation_cross",
                    "file": rel_name,
                    "line": line_no(m.start()),
                    "message": f"反例卡命中红叉×与否定词双重否定（{lit[:36]}）",
                })
        for m in re.finditer(r"\bfunction\s+(pillTag|checklistCard)\s*\(", clean):
            bstart = clean.find("{", m.end())
            if bstart != -1:
                body = _extract_balanced_span(clean, bstart, "{", "}")
                if not re.search(
                    r"\b(?:drawFittedPillTag|drawFittedChecklistCard|fitCanvasFontSize|fitFontSize|measureText)\b|\.label\s*\(",
                    body,
                ):
                    findings.append({
                        "rule_id": "G12_unfitted_card_fixed_font",
                        "file": rel_name,
                        "line": line_no(m.start()),
                        "message": f"{m.group(1)}() 固定字号配限宽纸卡易致长阈值文案溢边；请使用 kit/papercutStage 自适应卡片原语",
                    })
        for m in _PIXEL_STRICT_REVEAL_RE.finditer(clean):
            findings.append({
                "rule_id": "G23_pixel_strict_reveal_throw",
                "file": rel_name,
                "line": line_no(m.start()),
                "message": "reveal() 使用严格像素相等校验会阻断同比例不同分辨率 1:1 剪纸对；请改用 drawAspectMatchedReveal",
            })
        if asset_dims:
            for rm in re.finditer(r"(?<![A-Za-z0-9_.])(reveal|drawAspectMatchedReveal)\s*\(", clean):
                prefix = clean[max(0, rm.start() - 16) : rm.start()]
                if re.search(r"\bfunction\s+$", prefix):
                    continue
                call_args = _split_call_args(_extract_balanced_span(clean, rm.end() - 1, "(", ")"))
                if len(call_args) < 3:
                    continue
                aid_a = _unquote_ts_string(call_args[1])
                aid_b = _unquote_ts_string(call_args[2])
                if not aid_a or not aid_b or aid_a not in asset_dims or aid_b not in asset_dims:
                    continue
                opts_arg = call_args[7] if len(call_args) >= 8 else ""
                if "side_by_side" in opts_arg:
                    continue
                wa, ha = asset_dims[aid_a]
                wb, hb = asset_dims[aid_b]
                if abs((wa / ha) - (wb / hb)) > 0.05:
                    findings.append({
                        "rule_id": "G23_reveal_aspect_ratio_mismatch",
                        "file": rel_name,
                        "line": line_no(rm.start()),
                        "message": (
                            f"叠化素材外框宽高比不一致（{aid_a} {wa}x{ha} vs {aid_b} {wb}x{hb}）将在渲染期报错；"
                            "请改用左右并排 piece(...) 或 drawAdaptiveRevealOrCompare"
                        ),
                    })
        shot_matches = list(re.finditer(r"\bid\s*:\s*(['\"])S\d+\1", clean))
        blocks = (
            [(0, clean)]
            if not shot_matches
            else [
                (
                    m.start(),
                    clean[m.start() : (shot_matches[i + 1].start() if i + 1 < len(shot_matches) else len(clean))],
                )
                for i, m in enumerate(shot_matches)
            ]
        )
        for offset, block in blocks:
            if _DARK_MAT_HEADING_RE.search(block):
                for nm in re.finditer(r"(?<![A-Za-z0-9_.])note\s*\(", block):
                    prefix = block[max(0, nm.start() - 16) : nm.start()]
                    if re.search(r"\bfunction\s+$", prefix):
                        continue
                    args = _split_call_args(_extract_balanced_span(block, nm.end() - 1, "(", ")"))
                    if len(args) <= 5 or (len(args) >= 6 and _DARK_INK_ARG_RE.match(args[5])):
                        findings.append({
                            "rule_id": "G10_dark_mat_low_contrast_note",
                            "file": rel_name,
                            "line": line_no(offset + nm.start()),
                            "message": "深色底板（title(..., true)）下 note() 缺省深墨色导致低对比隐字；请传 '#fff3d8' 或 drawFittedStageNote(..., { darkMat: true })",
                        })
    by_rule: dict[str, int] = {}
    for item in findings:
        rid = item["rule_id"]
        by_rule[rid] = by_rule.get(rid, 0) + 1
    return {"count": len(findings), "by_rule": by_rule, "findings": findings}


def interaction_source(project: Path, parser: Path | None = None) -> dict[str, Any]:
    """Collect source findings with the same parser used by the batch locator."""
    command = ["node", str(Path(__file__).with_name("locate_interaction_source.mjs")),
               "--project", str(project)]
    if parser is not None:
        command.append(str(parser))
    try:
        result = _v4_run_cmd(command, capture_output=True, text=True, check=True, timeout=20)
        return json.loads(result.stdout)
    except (OSError, ValueError, Exception) as exc:
        return {"status": "scanner_unavailable", "findings": [], "error": str(exc)}


def preflight(project: Path, manifest_ref: Path | None = None,
              *, scan_interactions: bool = True) -> dict[str, Any]:
    project = project.resolve()
    manifest_path = (project / manifest_ref).resolve() if manifest_ref else project / "asset_manifest.json"
    brief = _manifest_brief(manifest_path)
    naturalness = _naturalness_brief(project)
    guardrail_lint = inspect_visual_guardrails(project)
    anti_ppt_report = None
    verbatim_violations: list[dict[str, Any]] = []
    score_file = project / "score.json"
    sc_data: dict[str, Any] | None = None
    if score_file.is_file():
        try:
            sc_data = json.loads(score_file.read_text(encoding="utf-8"))
            st_id = str((sc_data.get("style") or {}).get("styleId") or "")
            if st_id.startswith("papercut_theatre"):
                import anti_ppt_gate
                anti_ppt_report = anti_ppt_gate.audit_project_anti_ppt(project)
        except Exception as exc:
            anti_ppt_report = {"ok": False, "violations": [{"code": "anti_ppt_preflight_error", "message": str(exc)}]}
    nar_cand = next(
        (project / rel_n for rel_n in ("preproduction/narration.json", "narration.json") if (project / rel_n).is_file()),
        None,
    )
    if nar_cand is not None:
        try:
            from chinese_prosody_lexicon import audit_timed_cues_and_srt_verbatim
            srt_cand = next(
                (project / rel_s for rel_s in ("subtitles.srt", "audio/subtitles.srt") if (project / rel_s).is_file()),
                None,
            )
            verbatim_violations = audit_timed_cues_and_srt_verbatim(
                json.loads(nar_cand.read_text(encoding="utf-8")),
                cues=(sc_data or {}).get("cues") if isinstance(sc_data, dict) else None,
                srt_text=srt_cand.read_text(encoding="utf-8", errors="ignore") if srt_cand else None,
            )
        except Exception as exc:
            verbatim_violations = [{"code": "verbatim_preflight_error", "message": str(exc)}]
    parser = None
    if scan_interactions and (project / "package.json").is_file():
        from shared_node_deps import dependency_fingerprint, shared_cache_root

        workspace = next((parent for parent in project.parents
                          if (parent / "workbench.yaml").is_file()), None)
        try:
            fingerprint, _ = dependency_fingerprint(project)
        except (OSError, ValueError, TypeError):
            fingerprint = None
        if fingerprint:
            shared = shared_cache_root(workspace) / fingerprint / "node_modules/typescript/lib/typescript.js"
            if shared.is_file():
                parser = shared
    interactions = interaction_source(project, parser) if scan_interactions else None
    debts: list[str] = []
    if interactions and interactions.get("findings"):
        debts.append("interaction_source_review_pending")
    if guardrail_lint.get("count", 0) > 0:
        debts.append("visual_guardrail_lint_hits")
    if anti_ppt_report is not None and not anti_ppt_report.get("ok", True):
        debts.append("anti_ppt_storyboard_v2_blocked")
    if verbatim_violations:
        debts.append("subtitles_not_verbatim_with_narration")
    if brief["status"] == "missing":
        debts.append("asset_manifest_missing")
    if brief.get("human_scale_pending"):
        debts.append("human_scale_calibration_pending")
    scale = brief.get("scale_contract") or {}
    if brief.get("human_assets") and not scale.get("ready"):
        debts.append("scale_contract_pending")
    if scale.get("human_asset_id_mismatch"):
        debts.append("scale_contract_human_asset_ids_mismatch")
    if scale.get("human_diagram_conflict"):
        debts.append("scale_contract_human_diagram_conflict")
    if scale.get("rig_atlas_mismatches"):
        debts.append("puppet_rig_atlas_bounds_mismatch")
    if brief.get("human_assets") and not scale.get("same_scene_test_fit_ready"):
        debts.append("same_scene_test_fit_pending")
    if brief.get("human_assets"):
        debts.append("shared_scene_scale_visual_review_pending")
    return {
        "schema": SCHEMA,
        "project": str(project),
        "status": (
            "blocked"
            if brief["status"] == "missing"
            or ((brief.get("scale_contract") or {}).get("enforcement_required")
                and not (brief.get("scale_contract") or {}).get("ready"))
            or (anti_ppt_report is not None and not anti_ppt_report.get("ok", True))
            or bool(verbatim_violations)
            else "candidate"
        ),
        "manifest": brief,
        "naturalness": naturalness,
        "guardrail_lint": guardrail_lint,
        "anti_ppt_storyboard_v2": anti_ppt_report,
        "verbatim_subtitles": {"ok": len(verbatim_violations) == 0, "violations": verbatim_violations},
        "interaction_source": interactions,
        "quality_debt": sorted(set(debts)),
        "required_next_checks": [
            "先回读scale_contract的共同场景pixels_per_cm与每个真实人物标定；医学示意层可单独按解释职责定比例",
            "首次真实素材试装用原尺寸和手机宽核对人物身体段、躯干与腿和椅子朝向、座面承托及脚底。查看接近、承重、落定、遮挡最大处和邻镜",
            "按源码定位的镜号和时码核对落脚、椅背、持物接触和前景。首轮预览同时看整件道具的遮挡极值、纸面露出与文字显隐",
            "复杂主体按解释任务取得足够阅读面积；必要时改近景、拆分或换简化版本",
            "确认医生镜头实际加载当前作者私有主讲人形象，回读源码路径与当前图像",
            "核对有意遮挡是否仍让观众读清关键脸部、手部、身体连接与握持点。查文字归属、动作因果和去文字读图，并写入qa/naturalness-review.json",
            "完成代表镜头、整集 animatic、正常速度动态、最终 MP4 听辨和医学复核",
        ],
        "note": "只读定位与交接报告；不批准素材、动画、听感、医学或发布资格。",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()
    try:
        result = preflight(args.project)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result = {"schema": SCHEMA, "status": "blocked", "error": str(exc)}
    rendered = json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if result.get("status") == "candidate" else 2


if __name__ == "__main__":
    raise SystemExit(main())
