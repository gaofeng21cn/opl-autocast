#!/usr/bin/env python3
"""Declarative DomainPack loader & resolver for unified `opl-autocast` single-engine runtime.

Resolves `domain_pack.json` from:
1. Explicit path or dict passed to `load_domain_pack(pack_ref)`
2. `OPL_DOMAIN_PACK` or `OPL_DOMAIN_PACK_PATH` environment variables (file path, directory containing `domain_pack.json`, or pack/package ID)
3. `OPL_PACKAGE_ROOTS_JSON` dependency root map or `OPL_PACKAGE_ID` / `OPL_EXPECTED_PACKAGE_ID`
4. Workspace `workbench.yaml` (`domain_pack` field) or `domain_pack.json` inside workspace
5. Sibling or versioned store domain pack directories (e.g. `../med-autocast/domain_pack.json` or `../../med-autocast/<semver>/domain_pack.json`)
6. Fallback to `contracts/default_domain_pack.json` inside `opl-autocast`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import copy
import json
import os
from pathlib import Path
import re
from typing import Any

try:
    import yaml  # type: ignore[import-untyped]
except ModuleNotFoundError:
    yaml = None  # type: ignore[assignment]

try:
    from jsonschema import Draft202012Validator as _Draft202012Validator  # type: ignore[import-not-found]
    HAS_JSONSCHEMA = True
except Exception:
    _Draft202012Validator = None  # type: ignore[assignment]
    HAS_JSONSCHEMA = False

try:
    from packaging.version import InvalidVersion as _InvalidVer, Version as _PkgVer  # type: ignore[import-not-found]
    HAS_PACKAGING = True
except Exception:
    _InvalidVer = ValueError  # type: ignore[assignment,misc]
    _PkgVer = None  # type: ignore[assignment]
    HAS_PACKAGING = False

ENGINE_ROOT = Path(__file__).resolve().parents[3]
DOMAIN_PACK_SCHEMA_PATH = ENGINE_ROOT / "contracts/domain_pack.schema.json"


def validate_domain_pack_schema(doc: dict[str, Any]) -> list[str]:
    if not (HAS_JSONSCHEMA and _Draft202012Validator is not None and DOMAIN_PACK_SCHEMA_PATH.is_file()):
        return []
    schema = json.loads(DOMAIN_PACK_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = _Draft202012Validator(schema)
    return [f"{'.'.join(str(p) for p in e.absolute_path) or '$'}: {e.message}" for e in validator.iter_errors(doc)]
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


_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def _parse_semver_key(name: str) -> tuple[int, int, int, str]:
    if HAS_PACKAGING and _PkgVer is not None:
        try:
            rel = _PkgVer(name.lstrip("vV")).release
            return (int(rel[0]) if len(rel) > 0 else 0, int(rel[1]) if len(rel) > 1 else 0, int(rel[2]) if len(rel) > 2 else 0, name)
        except _InvalidVer:
            pass
    m = _SEMVER_RE.match(name)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), name)
    return (-1, -1, -1, name)


def _iter_versioned_package_dirs(base_pkg_dir: Path) -> list[Path]:
    out: list[Path] = []
    if base_pkg_dir.is_dir():
        out.append(base_pkg_dir)
        children = [c for c in base_pkg_dir.iterdir() if c.is_dir()]
        children.sort(key=lambda c: _parse_semver_key(c.name), reverse=True)
        out.extend(children)
    return out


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

    roots_raw = _v4_cfg_get('package_roots_json', "").strip()
    if roots_raw:
        try:
            roots_map = json.loads(roots_raw)
        except Exception:
            roots_map = None
        if isinstance(roots_map, dict):
            for name in alias_dirs:
                mapped = roots_map.get(name)
                if isinstance(mapped, str) and mapped.strip():
                    mp = Path(mapped.strip()).expanduser()
                    if (mp / "domain_pack.json").is_file():
                        return (mp / "domain_pack.json").resolve()

    for parent in ENGINE_ROOT.parents[:4]:
        for name in alias_dirs:
            for pkg_dir in _iter_versioned_package_dirs(parent / name):
                cand = (pkg_dir / "domain_pack.json").resolve()
                if cand.is_file():
                    return cand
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
    for env_key in ("OPL_DOMAIN_PACK", "OPL_DOMAIN_PACK_PATH"):
        env_ref = os.environ.get(env_key, "").strip()
        if env_ref:
            refs_to_try.append(env_ref)
    for pkg_key in ("OPL_PACKAGE_ID", "OPL_EXPECTED_PACKAGE_ID"):
        env_pkg = os.environ.get(pkg_key, "").strip()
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
