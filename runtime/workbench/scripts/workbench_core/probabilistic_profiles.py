#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V4 Externalized Probabilistic Voice & Stage Constraint Loader (`I-8`).

Loads declarative acoustic thresholds (`config/voice_profiles.toml`) and stage/layout
constraints (`config/stage_constraints.toml`) via Python 3.11+ stdlib `tomllib` with
`(path, mtime_ns, size)` watermark caching (`SE-R5`), enabling zero-code-change tuning.
"""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import threading
import tomllib
from typing import Any

from .node_config import get_setting as _cfg_get

_AUTOCAST_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_VOICE_TOML = _AUTOCAST_ROOT / "config" / "voice_profiles.toml"
_DEFAULT_STAGE_TOML = _AUTOCAST_ROOT / "config" / "stage_constraints.toml"

_CACHE_LOCK = threading.RLock()
_TOML_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _resolve_toml_path(explicit: Path | str | None, env_key: str, cfg_key: str, default_path: Path) -> Path:
    if explicit is not None and str(explicit).strip():
        return Path(os.path.abspath(str(Path(explicit).expanduser())))
    env_val = (os.environ.get(env_key) or "").strip()
    if env_val:
        return Path(os.path.abspath(str(Path(env_val).expanduser())))
    cfg_val = str(_cfg_get(cfg_key, "") or "").strip()
    if cfg_val:
        return Path(os.path.abspath(str(Path(cfg_val).expanduser())))
    return default_path


def _load_cached_toml(path: Path, expected_schema: str) -> dict[str, Any]:
    key = str(path)
    st = path.stat()
    sig = (int(st.st_mtime_ns), int(st.st_size))
    with _CACHE_LOCK:
        hit = _TOML_CACHE.get(key)
        if hit is not None and hit[0] == sig:
            return deepcopy(hit[1])
    with path.open("rb") as fh:
        doc = tomllib.load(fh)
    if not isinstance(doc, dict) or doc.get("schema") != expected_schema:
        raise ValueError(f"invalid_profile_schema:{path}:{doc.get('schema')!r} != {expected_schema!r}")
    with _CACHE_LOCK:
        if len(_TOML_CACHE) >= 32:
            _TOML_CACHE.clear()
        _TOML_CACHE[key] = (sig, doc)
    return deepcopy(doc)


def load_voice_profiles(path: Path | str | None = None) -> dict[str, Any]:
    target = _resolve_toml_path(path, "OPL_VOICE_PROFILES_TOML", "voice_profiles_toml", _DEFAULT_VOICE_TOML)
    return _load_cached_toml(target, "opl.autocast.voice_profiles.v4")


def get_voice_defaults(path: Path | str | None = None) -> dict[str, Any]:
    doc = load_voice_profiles(path)
    defaults = doc.get("defaults")
    return dict(defaults) if isinstance(defaults, dict) else {}


def get_named_voice_profile(profile_id: str, path: Path | str | None = None) -> dict[str, Any]:
    doc = load_voice_profiles(path)
    merged = dict(doc.get("defaults") or {})
    profiles = doc.get("profiles")
    if isinstance(profiles, dict) and isinstance(profiles.get(profile_id), dict):
        merged.update(profiles[profile_id])
    return merged


def load_stage_constraints(path: Path | str | None = None) -> dict[str, Any]:
    target = _resolve_toml_path(path, "OPL_STAGE_CONSTRAINTS_TOML", "stage_constraints_toml", _DEFAULT_STAGE_TOML)
    return _load_cached_toml(target, "opl.autocast.stage_constraints.v4")


def get_stage_section(section: str, path: Path | str | None = None) -> dict[str, Any]:
    doc = load_stage_constraints(path)
    sec = doc.get(section)
    return dict(sec) if isinstance(sec, dict) else {}
