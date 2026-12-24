#!/usr/bin/env python3
"""Shared design tokens (`opl.theme_tokens.v1`), semantic director routing, and path sandbox utilities."""

from __future__ import annotations

import copy
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SHARED_DIR = Path(__file__).resolve().parent
THEME_TOKENS_PATH = SHARED_DIR / "theme_tokens.json"
DIRECTOR_ROUTING_PATH = SHARED_DIR / "director_routing.json"
DEFAULT_THEME_PRESET = "papercut_warm"
DEFAULT_ENGINE_ID = "papercut_theatre"


class SandboxPathError(ValueError):
    """Raised when a custom scene script or module path attempts to escape the project sandbox."""


def load_theme_tokens_registry(path: Path | None = None) -> dict[str, Any]:
    target = path or THEME_TOKENS_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def load_director_routing(path: Path | None = None) -> dict[str, list[str]]:
    target = path or DIRECTOR_ROUTING_PATH
    doc = json.loads(target.read_text(encoding="utf-8"))
    routes = doc.get("routes") if isinstance(doc, dict) else {}
    if not isinstance(routes, dict):
        return {}
    return {str(k): [str(x) for x in v if str(x).strip()] for k, v in routes.items() if isinstance(v, list)}


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolve_theme_tokens(
    preset_id: str | None = None,
    *override_layers: dict[str, Any] | None,
    registry_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge theme tokens strictly in precedence order:
    `preset defaults < override_layers[0] < override_layers[1] < ...`
    (e.g. `preset < storyboard.theme_tokens < shot.theme_tokens` or
    `preset < account < season < storyboard < shot`).
    Unknown fields are preserved forward-compatibly.
    """
    reg = registry_doc or load_theme_tokens_registry()
    presets = reg.get("presets") if isinstance(reg.get("presets"), dict) else {}
    eff_preset = str(preset_id or "").strip()
    for layer in override_layers:
        if isinstance(layer, dict) and isinstance(layer.get("preset_id"), str) and layer["preset_id"].strip():
            eff_preset = layer["preset_id"].strip()
    if not eff_preset:
        eff_preset = str(reg.get("default_preset") or DEFAULT_THEME_PRESET)

    base = copy.deepcopy(presets.get(eff_preset) or presets.get(DEFAULT_THEME_PRESET) or {})
    base["preset_id"] = eff_preset
    merged = base
    for layer in override_layers:
        if isinstance(layer, dict) and layer:
            merged = _deep_merge_dict(merged, layer)
    merged["preset_id"] = str(merged.get("preset_id") or eff_preset)
    return merged


def resolve_shot_engine(
    shot: dict[str, Any],
    *,
    root_engine_id: str | None = None,
    engines_availability: dict[str, dict[str, Any]] | None = None,
    routes: dict[str, list[str]] | None = None,
) -> str:
    """Resolve effective engine for a v3 shot in strict precedence:
    `shot.engine_override` > first `available == True` candidate in `routes[shot.visual_kind]`
    > `root.engine_id` > `'papercut_theatre'`.
    """
    override = str(shot.get("engine_override") or "").strip()
    if override:
        return override

    vkind = str(shot.get("visual_kind") or "").strip()
    if vkind:
        routing_map = routes if routes is not None else load_director_routing()
        candidates = routing_map.get(vkind) or []
        if candidates:
            if engines_availability is None:
                return candidates[0]
            for cand in candidates:
                info = engines_availability.get(cand)
                if isinstance(info, dict) and info.get("available") is True:
                    return cand
            for cand in candidates:
                if cand in engines_availability:
                    return cand

    root_eid = str(root_engine_id or "").strip()
    if root_eid:
        return root_eid
    return DEFAULT_ENGINE_ID


def is_safe_relative_script_ref(raw_path: str) -> bool:
    """Static syntax check rejecting empty strings, absolute paths, drive prefixes, and `..` segments."""
    s = str(raw_path or "").strip()
    if not s or "\x00" in s:
        return False
    if s.startswith(("/", "\\", "~")):
        return False
    win = PureWindowsPath(s)
    if win.drive or win.is_absolute():
        return False
    posix = PurePosixPath(s.replace("\\", "/"))
    if posix.is_absolute():
        return False
    for part in posix.parts:
        if part in ("..", ""):
            return False
    return True


def resolve_sandboxed_script_path(
    raw_script: str,
    project_root: Path,
    engine_dir: Path | None = None,
    *,
    must_exist: bool = True,
    allowed_suffixes: tuple[str, ...] | None = None,
) -> Path:
    """Fail-closed path sandbox validator for `scene_script` and `module_path`.

    Ensures the resolved realpath lies strictly inside `project_root.resolve()`
    or `(engine_dir / 'templates').resolve()`, blocking `..` traversal, symlink escapes,
    and out-of-sandbox absolute paths.
    """
    raw = str(raw_script or "").strip()
    if not is_safe_relative_script_ref(raw):
        raise SandboxPathError(f"Rejected unsafe or escaping script path: {raw!r}")

    proj_real = project_root.resolve()
    allowed_roots: list[Path] = [proj_real]
    tpl_root: Path | None = None
    if engine_dir is not None:
        tpl_dir = engine_dir / "templates"
        if tpl_dir.exists():
            tpl_root = tpl_dir.resolve()
            allowed_roots.append(tpl_root)

    raw_target = project_root / raw
    if not raw_target.exists() and not raw_target.is_symlink() and tpl_root is not None:
        tpl_target = tpl_root / raw
        if tpl_target.exists() or tpl_target.is_symlink():
            raw_target = tpl_target

    candidate = raw_target.resolve()
    in_sandbox = False
    for root in allowed_roots:
        try:
            rel = candidate.relative_to(root)
            if str(rel) != ".":
                in_sandbox = True
                break
        except ValueError:
            continue

    if not in_sandbox:
        raise SandboxPathError(f"Script path {raw!r} escaped project_root sandbox ({proj_real})")

    if allowed_suffixes and candidate.suffix.lower() not in allowed_suffixes:
        raise SandboxPathError(
            f"Script path {raw!r} must have extension in {allowed_suffixes}, got {candidate.suffix!r}"
        )

    if must_exist and not candidate.is_file():
        raise SandboxPathError(f"Sandboxed script file does not exist: {raw!r} -> {candidate}")

    return candidate
