#!/usr/bin/env python3
"""Read-only first-draft quality brief for one paper-theatre project."""
from __future__ import annotations

import argparse, json, re
from pathlib import Path
from typing import Any

from _opl_file_hash import sha256_file
from check_animation_assets import check_assets
from scene_scale_contract import READY_STATUSES, TEST_FIT_READY_STATUSES, diagram_class, is_diagram, is_human
from workbench_core.native_exec import run_compat as _v4_run_cmd

SCHEMA = "medical_first_draft_preflight/v1"
_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_STRING_LITERAL_RE = re.compile(r"(['\"`])((?:\\.|(?!\1)[^\\\n])*)\1")
_DOUBLE_NEG_CROSS_RE = re.compile(r"[×✕✖].*(?:不能|不是|别|勿|并非|不要|不可|不用|不该)|(?:不能|不是|别|勿|并非|不要|不可|不用|不该).*[×✕✖]")
_KAITI_FONT_RE = re.compile(r"['\"][^'\"]*(?:Kaiti\s*SC|STKaiti)[^'\"]*['\"]")
_PIXEL_STRICT_REVEAL_RE = re.compile(r"\b(?:im|imgA|aImg)\.width\s*!==\s*(?:other|imgB|bImg)\.width\b")
_DARK_MAT_HEADING_RE = re.compile(r"\b(?:title|drawFittedStageHeading)\s*\([^;\n]*,\s*(?:true\b|\{[^{}\n]*\bdark\s*:\s*true\b)")
_DARK_INK_ARG_RE = re.compile(r"^(?:ink|_ink|['\"]#(?:163f3a|0a1917|132a25|111|000)['\"])$", re.IGNORECASE)
_REVIEW_KEYS = ("text_readability", "complete_body_continuity", "action_causality", "contact_and_settle", "text_free_readback", "mobile_readability")
_used_asset_ids = lambda m: {a for s in m.get("shots", []) if isinstance(s, dict) for a in s.get("asset_ids", []) if isinstance(a, str)}


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _image_size(path: Path) -> tuple[int, int] | None:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return (int(im.size[0]), int(im.size[1])) if im.size[0] > 0 and im.size[1] > 0 else None
    except (ImportError, OSError):
        return None


def _check_rig_atlas_bounds(project: Path, all_assets: list[dict[str, Any]], human_assets: list[dict[str, Any]]) -> list[str]:
    if not human_assets:
        return []
    rig_files: dict[str, list[Path]] = {}
    for a in all_assets:
        if isinstance(a, dict) and a.get("role") == "rig" and isinstance(a.get("path"), str) and (p := (project / a["path"]).resolve()).is_file():
            aid = str(a.get("asset_id") or "")
            rig_files.setdefault(aid[:-4] if aid.endswith("_rig") else aid, []).append(p)
    src_rigs, mismatches = (sorted((project / "src").glob("*rig*.json")) if (project / "src").is_dir() else []), []
    for item in human_assets:
        aid, rel = str(item.get("asset_id") or ""), item.get("path")
        if not isinstance(rel, str) or not rel.strip() or not (dims := _image_size((project / rel).resolve())):
            continue
        iw, ih = dims
        cal = ((item.get("human_scale") or {}).get("calibration")) or {}
        sz = cal.get("source_size")
        if cal.get("status") == "calibrated" and isinstance(sz, dict) and isinstance(sz.get("width"), int) and isinstance(sz.get("height"), int) and (sz["width"], sz["height"]) != (iw, ih):
            mismatches.append(f"{aid}:calibrated_size_mismatch({iw}x{ih}!={sz['width']}x{sz['height']})")
        paired = list(rig_files.get(aid, [])) + [c for c in src_rigs if c not in rig_files.get(aid, []) and isinstance((rd := _load_json(c)), dict) and isinstance(rd.get("parts"), dict) and (rd.get("imageId") == aid or rd.get("actorId") == aid or (len(human_assets) == 1 and item.get("role") == "atlas"))]
        for rp in paired:
            if isinstance(parts := ((rd := _load_json(rp)) and isinstance(rd, dict) and rd.get("parts")), dict):
                for pn, rect in parts.items():
                    if isinstance(rect, dict) and all(isinstance(rect.get(k), (int, float)) for k in ("x", "y", "w", "h")) and (rect["x"] < 0 or rect["y"] < 0 or rect["x"] + rect["w"] > iw or rect["y"] + rect["h"] > ih):
                        mismatches.append(f"{aid}:{rp.name}:{pn}_out_of_bounds({rect['x']}+{rect['w']}>{iw} or {rect['y']}+{rect['h']}>{ih})"); break
    return mismatches


def _manifest_brief(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"status": "missing", "path": str(manifest_path), "assets": 0, "used_assets": 0, "human_assets": 0, "human_scale_calibrated": 0, "human_scale_pending": [], "animation_references": 0, "scale_contract": {"status": "missing", "enforcement_required": False}, "check": {"status": "missing_manifest"}}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hdata = _load_json(manifest_path.parent / "storage-hydration.json")
    hshas = {str(e["rel_path"]): str(e["sha256"]) for e in (hdata.get("entries") or []) if isinstance(e, dict) and e.get("rel_path") and e.get("sha256")} if isinstance(hdata, dict) else {}
    try:
        check = check_assets(manifest_path)
    except ValueError as exc:
        if hshas and str(exc).startswith("Missing asset or evidence: ") and str(exc)[27:] in hshas:
            check = {"status": "sealed_dehydrated", "hydrated_entries": len(hshas)}
        else:
            raise
    assets = manifest.get("assets", [])
    by_id = {x.get("asset_id"): x for x in assets if isinstance(x, dict)}
    used = [by_id[a] for a in sorted(_used_asset_ids(manifest)) if a in by_id]
    contract = manifest.get("scale_contract") or {}
    decl = [x for x in (contract.get("human_asset_ids") or []) if isinstance(x, str)] if isinstance(contract.get("human_asset_ids"), list) else []
    human, diagrams = [x for x in used if is_human(x) or x.get("asset_id") in decl], [x for x in used if is_diagram(x)]
    pending, cal_n = [], 0
    for item in human:
        cal, rel = ((item.get("human_scale") or {}).get("calibration")) or {}, item.get("path", "")
        sha = sha256_file(src) if (src := (manifest_path.parent / rel).resolve()).is_file() else hshas.get(rel)
        if cal.get("status") == "calibrated" and cal.get("source_sha256") and sha == cal["source_sha256"]:
            cal_n += 1
        else:
            pending.append(item.get("asset_id"))
    rig_mm, ppcm, hids = _check_rig_atlas_bounds(manifest_path.parent, assets, human), contract.get("pixels_per_cm"), [x.get("asset_id") for x in human]
    id_mm, diag_conf = sorted(set(hids) ^ set(decl)), sorted(x.get("asset_id") for x in diagrams if x.get("asset_id") in decl)
    tfit = contract.get("same_scene_test_fit") or {}
    tfit_ok = not human or (isinstance(tfit, dict) and tfit.get("status") in TEST_FIT_READY_STATUSES)
    ready = bool(human and isinstance(ppcm, (int, float)) and not isinstance(ppcm, bool) and ppcm > 0 and contract.get("status") in READY_STATUSES and not pending and not rig_mm and not id_mm and not diag_conf and tfit_ok) if human else (not id_mm and not rig_mm)
    return {
        "status": "present", "path": str(manifest_path), "assets": len(assets), "used_assets": len(used), "human_assets": len(human),
        "human_scale_calibrated": cal_n, "human_scale_pending": pending, "animation_references": len(manifest.get("animation_references") or []), "check": check,
        "scale_contract": {
            "status": contract.get("status", "not_applicable" if not human else "missing"), "enforcement_required": contract.get("enforcement") == "required",
            "pixels_per_cm": ppcm, "human_asset_ids": hids, "declared_human_asset_ids": decl, "human_asset_id_mismatch": id_mm, "human_diagram_conflict": diag_conf,
            "human_scale_pending": pending, "rig_atlas_mismatches": rig_mm, "diagram_layer_exempt": [x.get("asset_id") for x in diagrams],
            "diagram_classes": {x.get("asset_id"): diagram_class(x) for x in diagrams}, "same_scene_test_fit": tfit, "same_scene_test_fit_ready": tfit_ok, "ready": ready, "basis": contract.get("basis"),
        },
    }


def _naturalness_brief(project: Path) -> dict[str, Any]:
    path = project / "qa/naturalness-review.json"
    base = {"path": str(path), "declared_status": None, "missing": list(_REVIEW_KEYS), "review_required": True, "binding": {"evidence_refs": [], "missing_evidence": [], "shot_records": 0}}
    if not path.is_file():
        return {**base, "status": "not_provided", "note": "JSON不是自然性门；须逐镜原尺寸、手机宽与正常速度复核。"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {**base, "status": "unreadable", "error": str(exc), "note": "记录不可读；须逐镜视觉复核。"}
    _refs = lambda v: [v] if isinstance(v, str) else ([x for x in v if isinstance(x, str) and x] if isinstance(v, list) else [])
    shots = payload.get("shots") if isinstance(payload.get("shots"), dict) else {}
    refs = list(dict.fromkeys([*_refs(payload.get("evidence")), *(r for s in shots.values() if isinstance(s, dict) for r in _refs(s.get("evidence")))]))
    missing_ev = [r for r in refs if not ((c := (project / r).resolve()).is_file() and c.is_relative_to(project))]
    return {"status": "review_required", "path": str(path), "declared_status": payload.get("status"), "missing": [k for k in _REVIEW_KEYS if k in payload and payload.get(k) in (None, "", "pending")], "reviewed_version": payload.get("reviewed_version"), "scope": payload.get("scope") or payload.get("review_method"), "review_required": True, "binding": {"evidence_refs": refs, "missing_evidence": missing_ev, "shot_records": len(shots)}, "note": "仅回读版本、范围和证据路径；须逐镜视觉Review。"}


def _extract_balanced_span(text: str, open_pos: int, open_ch: str, close_ch: str) -> str:
    depth, quote, esc = 0, None, False
    for idx in range(open_pos, len(text)):
        ch = text[idx]
        if quote is not None:
            esc = (not esc) if ch == "\\" else False
            if ch == quote and not esc: quote = None
            continue
        if ch in ("'", '"', "`"): quote = ch
        elif ch == open_ch: depth += 1
        elif ch == close_ch and (depth := depth - 1) == 0:
            return text[open_pos:idx + 1]
    return text[open_pos:min(len(text), open_pos + 1200)]


def _split_call_args(call_expr: str) -> list[str]:
    s = call_expr.strip()
    inner, args, cur, depth, quote, esc = (s[1:-1] if s.startswith("(") and s.endswith(")") else s), [], [], 0, None, False
    for ch in inner:
        if quote is not None:
            cur.append(ch); esc = (not esc) if ch == "\\" else False
            if ch == quote and not esc: quote = None
            continue
        if ch in ("'", '"', "`"): quote = ch; cur.append(ch)
        elif ch in ("(", "[", "{"): depth += 1; cur.append(ch)
        elif ch in (")", "]", "}"): depth = max(0, depth - 1); cur.append(ch)
        elif ch == "," and depth == 0: args.append("".join(cur).strip()); cur = []
        else: cur.append(ch)
    if tail := "".join(cur).strip():
        args.append(tail)
    return args


_unquote_ts_string = lambda e: (s[1:-1] if len(s := e.strip()) >= 2 and s[0] in ("'", '"', "`") and s[-1] == s[0] and "${" not in s else None)


def inspect_visual_guardrails(project: Path) -> dict[str, Any]:
    """Static pre-render lint for recurring stage typography, contrast, and 1:1 reveal defects."""
    src_dir = project / "src"
    if not src_dir.is_dir():
        return {"count": 0, "by_rule": {}, "findings": []}
    manifest = _load_json(project / "asset_manifest.json")
    dims = {a["asset_id"]: sz for a in (manifest.get("assets") or []) if isinstance(a, dict) and isinstance(a.get("asset_id"), str) and isinstance(a.get("path"), str) and a["path"].strip() and (sz := _image_size((project / a["path"]).resolve()))} if isinstance(manifest, dict) else {}
    findings: list[dict[str, Any]] = []
    for ts in sorted(src_dir.rglob("*.ts")):
        if "kit" in ts.parts:
            continue
        clean = _COMMENT_RE.sub(lambda m: "".join("\n" if c == "\n" else " " for c in m.group(0)), ts.read_text(encoding="utf-8", errors="ignore"))
        add = lambda rid, pos, msg: findings.append({"rule_id": rid, "file": ts.name, "line": clean.count("\n", 0, pos) + 1, "message": msg})
        for m in _KAITI_FONT_RE.finditer(clean):
            add("G10_legacy_kaiti_font", m.start(), "源码使用 Kaiti SC/STKaiti 细楷体，360px 易粘连；请改用无衬线粗体")
        for m in _STRING_LITERAL_RE.finditer(clean):
            if _DOUBLE_NEG_CROSS_RE.search(m.group(2)):
                add("G02_double_negation_cross", m.start(), f"反例卡命中红叉×与否定词双重否定（{m.group(2)[:36]}）")
        for m in re.finditer(r"\bfunction\s+(pillTag|checklistCard)\s*\(", clean):
            if (bs := clean.find("{", m.end())) != -1 and not re.search(r"\b(?:drawFittedPillTag|drawFittedChecklistCard|fitCanvasFontSize|fitFontSize|measureText)\b|\.label\s*\(", _extract_balanced_span(clean, bs, "{", "}")):
                add("G12_unfitted_card_fixed_font", m.start(), f"{m.group(1)}() 固定字号配限宽纸卡易溢边；请使用 kit/papercutStage 自适应原语")
        for m in _PIXEL_STRICT_REVEAL_RE.finditer(clean):
            add("G23_pixel_strict_reveal_throw", m.start(), "reveal() 严格像素相等校验会阻断同比例剪纸对；请改用 drawAspectMatchedReveal")
        if dims:
            for rm in re.finditer(r"(?<![A-Za-z0-9_.])(reveal|drawAspectMatchedReveal)\s*\(", clean):
                if re.search(r"\bfunction\s+$", clean[max(0, rm.start() - 16):rm.start()]):
                    continue
                args = _split_call_args(_extract_balanced_span(clean, rm.end() - 1, "(", ")"))
                a, b = (_unquote_ts_string(args[1]), _unquote_ts_string(args[2])) if len(args) >= 3 else (None, None)
                if a and b and a in dims and b in dims and "side_by_side" not in (args[7] if len(args) >= 8 else "") and abs((dims[a][0] / dims[a][1]) - (dims[b][0] / dims[b][1])) > 0.05:
                    add("G23_reveal_aspect_ratio_mismatch", rm.start(), f"叠化素材宽高比不一致（{a} vs {b}）；请改用左右并排 piece(...) 或 drawAdaptiveRevealOrCompare")
        shots = list(re.finditer(r"\bid\s*:\s*(['\"])S\d+\1", clean))
        for off, blk in ([(0, clean)] if not shots else [(m.start(), clean[m.start():shots[i + 1].start() if i + 1 < len(shots) else len(clean)]) for i, m in enumerate(shots)]):
            if _DARK_MAT_HEADING_RE.search(blk):
                for nm in re.finditer(r"(?<![A-Za-z0-9_.])note\s*\(", blk):
                    if not re.search(r"\bfunction\s+$", blk[max(0, nm.start() - 16):nm.start()]) and (len(args := _split_call_args(_extract_balanced_span(blk, nm.end() - 1, "(", ")"))) <= 5 or _DARK_INK_ARG_RE.match(args[5])):
                        add("G10_dark_mat_low_contrast_note", off + nm.start(), "深色底板 note() 缺省深墨色低对比；请传 '#fff3d8' 或 darkMat: true")
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f["rule_id"]] = by_rule.get(f["rule_id"], 0) + 1
    return {"count": len(findings), "by_rule": by_rule, "findings": findings}


def interaction_source(project: Path, parser: Path | None = None) -> dict[str, Any]:
    cmd = ["node", str(Path(__file__).with_name("locate_interaction_source.mjs")), "--project", str(project)] + ([str(parser)] if parser else [])
    try:
        return json.loads(_v4_run_cmd(cmd, capture_output=True, text=True, check=True, timeout=20).stdout)
    except Exception as exc:
        return {"status": "scanner_unavailable", "findings": [], "error": str(exc)}


def preflight(project: Path, manifest_ref: Path | None = None, *, scan_interactions: bool = True) -> dict[str, Any]:
    project = project.resolve()
    brief, naturalness, lint, sc_data = _manifest_brief((project / manifest_ref).resolve() if manifest_ref else project / "asset_manifest.json"), _naturalness_brief(project), inspect_visual_guardrails(project), _load_json(project / "score.json")
    anti_ppt: dict[str, Any] | None = None
    if isinstance(sc_data, dict) and str((sc_data.get("style") or {}).get("styleId") or "").startswith("papercut_theatre"):
        try:
            import anti_ppt_gate; anti_ppt = anti_ppt_gate.audit_project_anti_ppt(project)
        except Exception as exc:
            anti_ppt = {"ok": False, "violations": [{"code": "anti_ppt_preflight_error", "message": str(exc)}]}
    verbatim_viols: list[dict[str, Any]] = []
    if nar_p := next((project / r for r in ("preproduction/narration.json", "narration.json") if (project / r).is_file()), None):
        try:
            from chinese_prosody_lexicon import audit_timed_cues_and_srt_verbatim
            srt_p = next((project / r for r in ("subtitles.srt", "audio/subtitles.srt") if (project / r).is_file()), None)
            verbatim_viols = audit_timed_cues_and_srt_verbatim(json.loads(nar_p.read_text(encoding="utf-8")), cues=sc_data.get("cues") if isinstance(sc_data, dict) else None, srt_text=srt_p.read_text(encoding="utf-8", errors="ignore") if srt_p else None)
        except Exception as exc:
            verbatim_viols = [{"code": "verbatim_preflight_error", "message": str(exc)}]
    parser = None
    if scan_interactions and (project / "package.json").is_file():
        from shared_node_deps import dependency_fingerprint, shared_cache_root
        try: fp, _ = dependency_fingerprint(project)
        except (OSError, ValueError, TypeError): fp = None
        if fp and (cand := shared_cache_root(next((p for p in project.parents if (p / "workbench.yaml").is_file()), None)) / fp / "node_modules/typescript/lib/typescript.js").is_file():
            parser = cand
    interactions, scale = (interaction_source(project, parser) if scan_interactions else None), (brief.get("scale_contract") or {})
    debts = sorted({d for cond, d in (
        (bool(interactions and interactions.get("findings")), "interaction_source_review_pending"), (lint.get("count", 0) > 0, "visual_guardrail_lint_hits"),
        (anti_ppt is not None and not anti_ppt.get("ok", True), "anti_ppt_storyboard_v2_blocked"), (bool(verbatim_viols), "subtitles_not_verbatim_with_narration"),
        (brief["status"] == "missing", "asset_manifest_missing"), (bool(brief.get("human_scale_pending")), "human_scale_calibration_pending"),
        (bool(brief.get("human_assets") and not scale.get("ready")), "scale_contract_pending"), (bool(scale.get("human_asset_id_mismatch")), "scale_contract_human_asset_ids_mismatch"),
        (bool(scale.get("human_diagram_conflict")), "scale_contract_human_diagram_conflict"), (bool(scale.get("rig_atlas_mismatches")), "puppet_rig_atlas_bounds_mismatch"),
        (bool(brief.get("human_assets") and not scale.get("same_scene_test_fit_ready")), "same_scene_test_fit_pending"), (bool(brief.get("human_assets")), "shared_scene_scale_visual_review_pending"),
    ) if cond})
    blocked = brief["status"] == "missing" or (scale.get("enforcement_required") and not scale.get("ready")) or (anti_ppt is not None and not anti_ppt.get("ok", True)) or bool(verbatim_viols)
    return {
        "schema": SCHEMA, "project": str(project), "status": "blocked" if blocked else "candidate", "manifest": brief, "naturalness": naturalness,
        "guardrail_lint": lint, "anti_ppt_storyboard_v2": anti_ppt, "verbatim_subtitles": {"ok": not verbatim_viols, "violations": verbatim_viols},
        "interaction_source": interactions, "quality_debt": debts,
        "required_next_checks": ["回读 scale_contract 的 pixels_per_cm 与每个人物标定，并核对首次试装原尺寸/手机宽落脚与接触", "按源码定位的镜号核对道具遮挡极值、纸面露出、文字归属、动作因果和去文字读图，写入 qa/naturalness-review.json", "完成代表镜头、整集 animatic、正常速度动态与最终 MP4 听辨复核"],
        "note": "只读定位与交接报告；不批准素材、动画、听感、医学或发布资格。",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, type=Path); ap.add_argument("--output", type=Path); ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()
    try: result = preflight(args.project)
    except (OSError, ValueError, TypeError, KeyError) as exc: result = {"schema": SCHEMA, "status": "blocked", "error": str(exc)}
    rendered = json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True); args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if result.get("status") == "candidate" else 2


if __name__ == "__main__":
    raise SystemExit(main())
