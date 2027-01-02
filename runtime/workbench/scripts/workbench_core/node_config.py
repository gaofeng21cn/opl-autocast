#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Centralized V4 `node.toml` configuration reader for `opl-autocast` (`I-4`).

Priority:
  1. `opl_content_matrix.runtime_config` in-memory `runtime_override_scope` (when running in-process)
  2. Single-point centralized `OPL_*` environment override (container / test overrides centralized here ONLY)
  3. `OPL_CONFIG` / `~/.config/opl/node.toml` (`[settings]`, `[tts]`, `[renderd]`, `[reconciler]`, top-level fields)
  4. Caller default
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
import tomllib
from typing import Any, Mapping

_ENV_PREFIX = "OPL_"
_TOML_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}

_CANONICAL_FALLBACKS: dict[str, tuple[str, ...]] = {
    "artifact_root": ("vault_root",),
    "matrix_data_root": ("content_root",),
    "matrix_repo_root": ("content_root",),
    "studio_repo_root": ("content_root",),
    "autocast_repo_root": ("autocast_root", "code_root"),
    "autocast_repo": ("autocast_root", "code_root"),
    "autocast_scripts_dir": ("autocast_root", "code_root"),
    "autocast_workbench_dir": ("autocast_root", "code_root"),
    "rule195_pack_path": ("compliance_pack_path",),
}


def _try_matrix_rc():
    if "opl_content_matrix.runtime_config" in sys.modules:
        return sys.modules["opl_content_matrix.runtime_config"]
    if "runtime_config" in sys.modules:
        return sys.modules["runtime_config"]
    return None


def _load_node_toml(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    env_map = os.environ if environ is None else environ
    raw_cfg = str(env_map.get("OPL_CONFIG") or "").strip()
    if raw_cfg:
        cand = Path(os.path.abspath(str(Path(raw_cfg).expanduser())))
    elif "OPL_CONFIG" in env_map:
        return {}
    else:
        home_dir = Path(str(env_map.get("HOME") or Path.home()))
        cand = home_dir / ".config" / "opl" / "node.toml"
    key = str(cand)
    try:
        st = os.stat(cand)
        if not stat.S_ISREG(st.st_mode):
            return {}
        mtime_ns = int(st.st_mtime_ns)
        cached = _TOML_CACHE.get(key)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        doc = tomllib.loads(cand.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            return {}
        _TOML_CACHE[key] = (mtime_ns, doc)
        return doc
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _norm_key(key: str) -> str:
    s = str(key or "").strip()
    if s.upper().startswith(_ENV_PREFIX):
        s = s[len(_ENV_PREFIX):]
    return s.lower()


def has_setting(key: str, *, environ: Mapping[str, str] | None = None) -> bool:
    norm = _norm_key(key)
    if environ is None:
        rc = _try_matrix_rc()
        if rc is not None and norm in getattr(rc, "_RUNTIME_OVERRIDES", {}):
            return True
    env_map = os.environ if environ is None else environ
    if (_ENV_PREFIX + norm.upper()) in env_map:
        return True
    doc = _load_node_toml(env_map)
    for sec_name in ("settings", "tts", "renderd", "reconciler"):
        sec = doc.get(sec_name)
        if isinstance(sec, dict) and norm in {str(k).lower() for k in sec}:
            return True
    return norm in {str(k).lower() for k in doc}


def _lookup_single(norm: str, env_map: Mapping[str, str], doc: Mapping[str, Any], use_rc: bool) -> Any:
    if use_rc:
        rc = _try_matrix_rc()
        ov = getattr(rc, "_RUNTIME_OVERRIDES", None) if rc is not None else None
        if isinstance(ov, dict) and norm in ov:
            return ov[norm]
    env_k = _ENV_PREFIX + norm.upper()
    if env_k in env_map:
        return env_map[env_k]
    for sec_name in ("settings", "tts", "renderd", "reconciler"):
        sec = doc.get(sec_name)
        if isinstance(sec, dict):
            for sk, sv in sec.items():
                if str(sk).strip().lower() == norm:
                    return sv
    for tk, tv in doc.items():
        if str(tk).strip().lower() == norm:
            return tv
    return None


def get_setting(key: str, default: Any = None, *, environ: Mapping[str, str] | None = None) -> Any:
    norm = _norm_key(key)
    env_map = os.environ if environ is None else environ
    doc = _load_node_toml(env_map)
    use_rc = environ is None
    val = _lookup_single(norm, env_map, doc, use_rc)
    if val is not None:
        return val
    for fb in _CANONICAL_FALLBACKS.get(norm, ()):
        fb_val = _lookup_single(fb, env_map, doc, use_rc)
        if fb_val is not None:
            return fb_val
    return default


def get_str_setting(key: str, default: str = "", *, environ: Mapping[str, str] | None = None) -> str:
    val = get_setting(key, None, environ=environ)
    if val is None:
        return default
    return str(val)


def get_int_setting(key: str, default: int = 0, *, environ: Mapping[str, str] | None = None) -> int:
    val = get_setting(key, None, environ=environ)
    if val is None or str(val).strip() == "":
        return int(default)
    try:
        return int(val)
    except (TypeError, ValueError):
        return int(default)


def get_float_setting(key: str, default: float = 0.0, *, environ: Mapping[str, str] | None = None) -> float:
    val = get_setting(key, None, environ=environ)
    if val is None or str(val).strip() == "":
        return float(default)
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def get_bool_setting(key: str, default: bool = False, *, environ: Mapping[str, str] | None = None) -> bool:
    val = get_setting(key, None, environ=environ)
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default
