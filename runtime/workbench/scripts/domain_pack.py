#!/usr/bin/env python3
"""Declarative DomainPack loader & resolver for unified `opl-autocast` single-engine runtime.

Resolves `domain_pack.json` from:
1. Explicit path or dict passed to `load_domain_pack(pack_ref)`
2. `OPL_DOMAIN_PACK` environment variable (file path, directory containing `domain_pack.json`, or pack/package ID)
3. Workspace `workbench.yaml` (`domain_pack` field) or `domain_pack.json` inside workspace
4. Sibling/installed domain pack directories (e.g. `../med-autocast/domain_pack.json`)
5. Fallback to `contracts/default_domain_pack.json` inside `opl-autocast`.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore[import-untyped]
except ModuleNotFoundError:
    yaml = None  # type: ignore[assignment]

ENGINE_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PACK_PATH = ENGINE_ROOT / "contracts/default_domain_pack.json"


def _read_json(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"DomainPack must be a JSON object: {path}")
    return doc


def _merge_defaults(raw: dict[str, Any], base_dir: Path | None = None) -> dict[str, Any]:
    default_doc = _read_json(DEFAULT_PACK_PATH) if DEFAULT_PACK_PATH.is_file() else {}
    merged = copy.deepcopy(default_doc)
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    pkg_id = str(merged.get("package_id") or "opl-autocast")
    mini = merged.setdefault("miniapp", {})
    mini.setdefault("workspace_namespace", f"{pkg_id}.workspace.v1")
    mini.setdefault("data_schema", "med_autocast_miniapp/v1")
    mini.setdefault("note_schema", "med_autocast_review_note/v1")
    if base_dir is not None:
        merged["_pack_dir"] = str(base_dir.resolve())
        tax_rel = str((merged.get("asset_library") or {}).get("taxonomy_path") or "").strip()
        if tax_rel and not Path(tax_rel).is_absolute():
            cand_tax = (base_dir / tax_rel).resolve()
            if cand_tax.is_file():
                merged["asset_library"]["resolved_taxonomy_path"] = str(cand_tax)
        comp_rel = str(merged.get("compliance_pack_path") or "").strip()
        if comp_rel and not Path(comp_rel).is_absolute():
            for root_cand in (base_dir, ENGINE_ROOT):
                cand_comp = (root_cand / comp_rel).resolve()
                if cand_comp.is_file():
                    merged["resolved_compliance_pack_path"] = str(cand_comp)
                    break
    return merged


def _resolve_candidate_path(ref: str | Path, workspace: Path | None = None) -> Path | None:
    s = str(ref).strip()
    if not s:
        return None
    p = Path(s).expanduser()
    search_bases = [b for b in (workspace, Path.cwd(), ENGINE_ROOT, ENGINE_ROOT.parent) if b is not None]
    if p.is_absolute():
        if p.is_file():
            return p.resolve()
        if p.is_dir() and (p / "domain_pack.json").is_file():
            return (p / "domain_pack.json").resolve()
        return None

    for base in search_bases:
        cand = (base / p).resolve()
        if cand.is_file():
            return cand
        if cand.is_dir() and (cand / "domain_pack.json").is_file():
            return (cand / "domain_pack.json").resolve()

    # Lookup by domain pack id or package_id (e.g. "med-autocast" or "medical")
    alias_dirs = [s]
    if s in ("medical", "med", "clinical"):
        alias_dirs.append("med-autocast")
    for name in alias_dirs:
        sib = (ENGINE_ROOT.parent / name / "domain_pack.json").resolve()
        if sib.is_file():
            return sib
    return None


def load_domain_pack(
    pack_ref: str | Path | dict[str, Any] | None = None,
    *,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Load and normalize a `DomainPack` dictionary (`opl.autocast.domain_pack.v1`)."""
    if isinstance(pack_ref, dict):
        base_d = Path(pack_ref["_pack_dir"]) if pack_ref.get("_pack_dir") else ENGINE_ROOT
        return _merge_defaults(pack_ref, base_dir=base_d)

    refs_to_try: list[str | Path] = []
    if pack_ref is not None and str(pack_ref).strip():
        refs_to_try.append(pack_ref)
    env_ref = os.environ.get("OPL_DOMAIN_PACK", "").strip()
    if env_ref:
        refs_to_try.append(env_ref)
    env_pkg = os.environ.get("OPL_PACKAGE_ID", "").strip()
    if env_pkg and env_pkg != "opl-autocast":
        refs_to_try.append(env_pkg)

    if workspace is not None:
        ws = Path(workspace).resolve()
        if (ws / "domain_pack.json").is_file():
            refs_to_try.append(ws / "domain_pack.json")
        wb_p = ws / "workbench.yaml"
        if yaml is not None and wb_p.is_file():
            try:
                wb = yaml.safe_load(wb_p.read_text(encoding="utf-8")) or {}
                if isinstance(wb, dict) and wb.get("domain_pack"):
                    refs_to_try.append(str(wb["domain_pack"]))
            except Exception:
                pass

    for candidate_ref in refs_to_try:
        resolved = _resolve_candidate_path(candidate_ref, workspace=workspace)
        if resolved is not None and resolved.is_file():
            doc = _read_json(resolved)
            return _merge_defaults(doc, base_dir=resolved.parent)

    default_doc = _read_json(DEFAULT_PACK_PATH)
    return _merge_defaults(default_doc, base_dir=ENGINE_ROOT)


def resolve_sound_palette(
    pack_ref: str | Path | dict[str, Any] | None = None,
    *,
    style_id: str = "papercut_theatre",
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Overlay `domain_pack.sound_palette` onto the base style `sound_palette.json`."""
    style_path = (
        ENGINE_ROOT
        / "runtime/workbench/templates/animation/styles"
        / style_id
        / "sound_palette.json"
    )
    base_palette = _read_json(style_path) if style_path.is_file() else {"style_id": style_id, "voice_recipe": {}}
    dp = load_domain_pack(pack_ref, workspace=workspace)
    sp_override = dp.get("sound_palette") or {}
    merged = copy.deepcopy(base_palette)
    if sp_override.get("preferred_voice_profile"):
        merged["preferred_voice_profile"] = sp_override["preferred_voice_profile"]
    vr = merged.setdefault("voice_recipe", {})
    for field in ("reference_audio", "cfg_value", "loudness_lufs", "gap_seconds"):
        if field in sp_override and sp_override[field] is not None:
            vr[field] = sp_override[field]
    return merged


def load_domain_taxonomy(pack_ref: str | Path | dict[str, Any] | None = None) -> dict[str, Any]:
    """Load optional domain asset/specialty taxonomy JSON referenced by `DomainPack`."""
    dp = load_domain_pack(pack_ref)
    alib = dp.get("asset_library") or {}
    resolved = alib.get("resolved_taxonomy_path") or alib.get("taxonomy_path") or ""
    if resolved and Path(resolved).is_file():
        return _read_json(Path(resolved))
    return {"categories": [], "medical_systems": [], "organ_bridge": []}
