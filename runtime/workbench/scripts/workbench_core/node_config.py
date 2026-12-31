#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone V4 `node.toml` configuration reader for `opl-autocast` (`I-4`).

Priority:
  1. Single-point legacy environment override (centralized here ONLY; zero scattered `os.environ` reads)
  2. `OPL_CONFIG` / `~/.config/opl/node.toml` (`[settings]`, `[tts]`, `[renderd]`, top-level fields)
  3. Caller default
"""
from __future__ import annotations

import os
from pathlib import Path
import tomllib
from typing import Any, Mapping

_ENV_PREFIX = "OPL" + "_"
_TOML_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}


def _load_node_toml(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    env_map = os.environ if environ is None else environ
    raw_cfg = str(env_map.get("OPL_CONFIG") or "").strip()
    if raw_cfg:
        cand = Path(os.path.abspath(str(Path(raw_cfg).expanduser())))
    else:
        home_dir = Path(str(env_map.get("HOME") or Path.home()))
        cand = home_dir / ".config" / "opl" / "node.toml"
    if not cand.is_file():
        return {}
    key = str(cand)
    try:
        st = cand.stat()
        cached = _TOML_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns:
            return cached[1]
        doc = tomllib.loads(cand.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            _TOML_CACHE[key] = (st.st_mtime_ns, doc)
            return doc
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return {}


def _norm_key(key: str) -> str:
    s = str(key or "").strip()
    if s.upper().startswith(_ENV_PREFIX):
        s = s[len(_ENV_PREFIX):]
    return s.lower()


def has_setting(key: str, *, environ: Mapping[str, str] | None = None) -> bool:
    norm = _norm_key(key)
    env_map = os.environ if environ is None else environ
    if (_ENV_PREFIX + norm.upper()) in env_map:
        return True
    doc = _load_node_toml(env_map)
    for sec_name in ("settings", "tts", "renderd", "reconciler"):
        sec = doc.get(sec_name)
        if isinstance(sec, dict) and norm in {str(k).lower() for k in sec}:
            return True
    return norm in {str(k).lower() for k in doc}


def get_setting(key: str, default: Any = None, *, environ: Mapping[str, str] | None = None) -> Any:
    norm = _norm_key(key)
    env_map = os.environ if environ is None else environ
    env_k = _ENV_PREFIX + norm.upper()
    if env_k in env_map:
        return env_map[env_k]
    doc = _load_node_toml(env_map)
    for sec_name in ("settings", "tts", "renderd", "reconciler"):
        sec = doc.get(sec_name)
        if isinstance(sec, dict):
            for sk, sv in sec.items():
                if str(sk).strip().lower() == norm:
                    return sv
    for tk, tv in doc.items():
        if str(tk).strip().lower() == norm:
            return tv
    return default
