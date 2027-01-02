#!/usr/bin/env python3
"""Shared design tokens (`opl.theme_tokens.v1`), semantic director routing, and path sandbox utilities."""
from __future__ import annotations
import copy, json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SHARED_DIR = Path(__file__).resolve().parent
THEME_TOKENS_PATH, DIRECTOR_ROUTING_PATH = SHARED_DIR / "theme_tokens.json", SHARED_DIR / "director_routing.json"
DEFAULT_THEME_PRESET, DEFAULT_ENGINE_ID = "papercut_warm", "papercut_theatre"


class SandboxPathError(ValueError):
    """Raised when a custom scene script or module path attempts to escape the project sandbox."""


def load_theme_tokens_registry(path: Path | None = None) -> dict[str, Any]:
    return json.loads((path or THEME_TOKENS_PATH).read_text(encoding="utf-8"))


def load_director_routing(path: Path | None = None) -> dict[str, list[str]]:
    doc = json.loads((path or DIRECTOR_ROUTING_PATH).read_text(encoding="utf-8"))
    routes = doc.get("routes") if isinstance(doc, dict) else {}
    return {str(k): [str(x) for x in v if str(x).strip()] for k, v in routes.items() if isinstance(v, list)} if isinstance(routes, dict) else {}


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if v is not None:
            out[k] = _deep_merge_dict(out[k], v) if (isinstance(v, dict) and isinstance(out.get(k), dict)) else copy.deepcopy(v)
    return out


def resolve_theme_tokens(preset_id: str | None = None, *override_layers: dict[str, Any] | None, registry_doc: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge tokens in strict precedence: preset defaults < override_layers[0] < override_layers[1] < ..."""
    reg = registry_doc or load_theme_tokens_registry()
    presets = reg.get("presets") if isinstance(reg.get("presets"), dict) else {}
    eff = str(preset_id or "").strip()
    for layer in override_layers:
        if isinstance(layer, dict) and isinstance(layer.get("preset_id"), str) and layer["preset_id"].strip():
            eff = layer["preset_id"].strip()
    eff = eff or str(reg.get("default_preset") or DEFAULT_THEME_PRESET)
    merged = {**copy.deepcopy(presets.get(eff) or presets.get(DEFAULT_THEME_PRESET) or {}), "preset_id": eff}
    for layer in override_layers:
        if isinstance(layer, dict) and layer:
            merged = _deep_merge_dict(merged, layer)
    merged["preset_id"] = str(merged.get("preset_id") or eff)
    return merged


def resolve_shot_engine(shot: dict[str, Any], *, root_engine_id: str | None = None, engines_availability: dict[str, dict[str, Any]] | None = None, routes: dict[str, list[str]] | None = None) -> str:
    """Precedence: shot.engine_override > first available routes[shot.visual_kind] > root_engine_id > 'papercut_theatre'."""
    if (override := str(shot.get("engine_override") or "").strip()):
        return override
    if (vkind := str(shot.get("visual_kind") or "").strip()):
        cands = (routes if routes is not None else load_director_routing()).get(vkind) or []
        if cands:
            if engines_availability is None:
                return cands[0]
            for c in cands:
                if isinstance(engines_availability.get(c), dict) and engines_availability[c].get("available") is True:
                    return c
            for c in cands:
                if c in engines_availability:
                    return c
    return str(root_engine_id or "").strip() or DEFAULT_ENGINE_ID


def is_safe_relative_script_ref(raw_path: str) -> bool:
    s = str(raw_path or "").strip()
    if not s or "\x00" in s or s.startswith(("/", "\\", "~")):
        return False
    win, posix = PureWindowsPath(s), PurePosixPath(s.replace("\\", "/"))
    return not (win.drive or win.is_absolute() or posix.is_absolute()) and all(p not in ("..", "") for p in posix.parts)


def resolve_sandboxed_script_path(raw_script: str, project_root: Path, engine_dir: Path | None = None, *, must_exist: bool = True, allowed_suffixes: tuple[str, ...] | None = None) -> Path:
    """Fail-closed sandbox validator ensuring resolved realpath stays inside project_root or engine_dir/templates."""
    raw = str(raw_script or "").strip()
    if not is_safe_relative_script_ref(raw):
        raise SandboxPathError(f"Rejected unsafe or escaping script path: {raw!r}")
    proj_real = project_root.resolve()
    allowed_roots, tpl_root = [proj_real], ((engine_dir / "templates").resolve() if engine_dir is not None and (engine_dir / "templates").exists() else None)
    if tpl_root is not None:
        allowed_roots.append(tpl_root)
    raw_target = project_root / raw
    if not raw_target.exists() and not raw_target.is_symlink() and tpl_root is not None and ((t := tpl_root / raw).exists() or t.is_symlink()):
        raw_target = t
    cand = raw_target.resolve()
    if not any(cand.is_relative_to(r) and cand != r for r in allowed_roots):
        raise SandboxPathError(f"Script path {raw!r} escaped project_root sandbox ({proj_real})")
    if allowed_suffixes and cand.suffix.lower() not in allowed_suffixes:
        raise SandboxPathError(f"Script path {raw!r} must have extension in {allowed_suffixes}, got {cand.suffix!r}")
    if must_exist and not cand.is_file():
        raise SandboxPathError(f"Sandboxed script file does not exist: {raw!r} -> {cand}")
    return cand
