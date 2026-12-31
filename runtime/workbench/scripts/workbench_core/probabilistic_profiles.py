#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V4 Externalized Probabilistic Voice & Stage Constraint Loader (`I-8`).

Loads declarative acoustic thresholds (`config/voice_profiles.toml`) and stage/layout
constraints (`config/stage_constraints.toml`) via Python 3.11+ stdlib `tomllib` with
`(path, mtime_ns, size)` watermark caching (`SE-R5`), enabling zero-code-change tuning
across full repository layouts, immutable `code_root` releases, and flattened standalone
TTS daemon directories (`SE-R1`).
"""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import threading
import tomllib
from typing import Any

from .node_config import get_setting as _cfg_get

_HERE = Path(__file__).resolve()
_FLAT_ROOT = _HERE.parents[1]
_AUTOCAST_ROOT = _HERE.parents[4] if len(_HERE.parents) > 4 else _FLAT_ROOT
_DEFAULT_VOICE_TOML = _AUTOCAST_ROOT / "config" / "voice_profiles.toml"
_DEFAULT_STAGE_TOML = _AUTOCAST_ROOT / "config" / "stage_constraints.toml"

_FALLBACK_VOICE_PROFILES: dict[str, Any] = {
    "schema": "opl.autocast.voice_profiles.v4",
    "version": "4.0.0",
    "defaults": {
        "target_lufs": -16.5,
        "true_peak_ceiling_dbtp": -1.5,
        "room_tone_dbfs": -68.0,
        "anchor_max_pause_p12_dbfs": -58.0,
        "anchor_max_pause_mid_db": -64.0,
        "take_max_pause_mid_db": -62.0,
        "take_max_pause_hiss_db": -65.0,
        "sanitized_anchor_cache_max_files": 32,
        "target_voiced_cps": 4.55,
        "max_cps_drift_ratio": 0.22,
        "f0_min_median_hz": 85.0,
        "f0_max_median_hz": 340.0,
        "f0_max_p98_hz": 460.0,
        "f0_max_beat_jump_semitones": 5.5,
        "f0_max_adj_jump_semitones": 4.5,
        "f0_max_intra_span_semitones": 11.0,
        "episode_p10_90_span_semitones": 9.5,
        "episode_max_adj_jump_semitones": 6.0,
        "max_intra_timbre_dist": 0.34,
        "max_tilt_jump_db": 4.5,
        "max_timbre_dist": 0.32,
        "f0_max_retries": 2,
    },
    "profiles": {
        "breeze_zh_narration": {
            "tts_backend": "breeze_tts_2",
            "guidance_scale": 1.0,
            "target_voiced_cps": 4.55,
            "max_cps_drift_ratio": 0.22,
            "f0_guard": True,
            "pace_guard": True,
            "rolling_beat_continuation": True,
            "enforce_voice_consistency_gate": True,
        },
        "breeze_en_cross_lingual": {
            "tts_backend": "breeze_tts_2",
            "guidance_scale": 4.0,
            "target_voiced_cps": 14.5,
            "max_cps_drift_ratio": 0.25,
            "f0_guard": True,
            "pace_guard": True,
            "enforce_voice_consistency_gate": True,
        },
        "voxcpm2_cantonese": {
            "tts_backend": "voxcpm_2",
            "cfg_value": 1.82,
            "inference_timesteps": 25,
            "f0_guard": True,
            "pace_guard": True,
        },
    },
}

_FALLBACK_STAGE_CONSTRAINTS: dict[str, Any] = {
    "schema": "opl.autocast.stage_constraints.v4",
    "version": "4.0.0",
    "canvas": {
        "width": 1280,
        "height": 720,
        "safe_margin_x_px": 56,
        "safe_margin_top_px": 48,
        "safe_margin_bottom_px": 96,
        "card_max_right_x": 1198,
    },
    "typography": {
        "subtitle_max_chars": 30,
        "mono_visual_units_cap": 21.5,
        "bilingual_top_units_cap": 36.0,
        "bilingual_bottom_units_cap": 54.0,
        "min_font_px": 24,
        "heading_max_chars": 22,
        "bubble_max_chars": 26,
        "bubble_padding_px": 18,
        "min_contrast_ratio": 4.5,
    },
    "choreography": {
        "checklist_card_max_ratio": 0.20,
        "flat_depth_max_ratio": 0.25,
        "camera_choreography_min_ratio": 0.70,
        "offstage_full_bleed_min_ratio": 0.20,
        "min_qa50_score": 43.0,
        "min_intra_shot_motion_l1": 2.0,
    },
}

_CACHE_LOCK = threading.RLock()
_TOML_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _resolve_toml_path(explicit: Path | str | None, env_key: str, cfg_key: str, default_path: Path) -> tuple[Path, bool]:
    if explicit is not None and str(explicit).strip():
        return Path(os.path.abspath(str(Path(explicit).expanduser()))), True
    env_val = (os.environ.get(env_key) or "").strip()
    if env_val:
        return Path(os.path.abspath(str(Path(env_val).expanduser()))), True
    cfg_val = str(_cfg_get(cfg_key, "") or "").strip()
    if cfg_val:
        return Path(os.path.abspath(str(Path(cfg_val).expanduser()))), True

    fname = default_path.name
    candidates = [
        default_path,
        _FLAT_ROOT / "config" / fname,
    ]
    code_root = str(_cfg_get("code_root", "") or "").strip()
    if code_root:
        cr = Path(os.path.abspath(str(Path(code_root).expanduser())))
        candidates.append(cr / "autocast" / "config" / fname)
        candidates.append(cr / "config" / fname)
    for cand in candidates:
        if cand.is_file():
            return cand, False
    return default_path, False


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
    target, explicit_req = _resolve_toml_path(path, "OPL_VOICE_PROFILES_TOML", "voice_profiles_toml", _DEFAULT_VOICE_TOML)
    if not target.is_file() and not explicit_req:
        return deepcopy(_FALLBACK_VOICE_PROFILES)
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
    target, explicit_req = _resolve_toml_path(path, "OPL_STAGE_CONSTRAINTS_TOML", "stage_constraints_toml", _DEFAULT_STAGE_TOML)
    if not target.is_file() and not explicit_req:
        return deepcopy(_FALLBACK_STAGE_CONSTRAINTS)
    return _load_cached_toml(target, "opl.autocast.stage_constraints.v4")


def get_stage_section(section: str, path: Path | str | None = None) -> dict[str, Any]:
    doc = load_stage_constraints(path)
    sec = doc.get(section)
    return dict(sec) if isinstance(sec, dict) else {}
