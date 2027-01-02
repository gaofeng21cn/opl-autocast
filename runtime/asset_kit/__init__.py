"""Shared asset repository discovery, query, verification, staging, and packing kit (`runtime/asset_kit`)."""
from __future__ import annotations

from importlib import import_module
from typing import Any

from .tooling import (
    pack_papercut_core,
    query_assets_core,
    verify_catalog_core,
)

_CORE_EXPORTS = (
    "ANIMATION_REFERENCE_NOTE", "AUDIO_CATEGORIES", "AUDIO_KINDS", "NOTE", "VISUAL_STYLES",
    "absolute", "animation_reference", "author_character_query", "author_id", "character_coverage",
    "clinician_author_policy", "clinician_pose_from_request", "clinician_request", "clinician_role",
    "collections", "config", "confined", "effective_asset_row", "ensure", "locate", "locate_installed_companion",
    "main", "motion_registration_readback", "precipitate", "query",
    "register_animation_reference", "report", "use", "use_collection", "valid",
)

try:
    from .core import (
        ANIMATION_REFERENCE_NOTE, AUDIO_CATEGORIES, AUDIO_KINDS, NOTE, VISUAL_STYLES,
        absolute, animation_reference, author_character_query, author_id, character_coverage,
        clinician_author_policy, clinician_pose_from_request, clinician_request, clinician_role,
        collections, config, confined, effective_asset_row, ensure, locate, locate_installed_companion,
        main, motion_registration_readback, precipitate, query, register_animation_reference, report,
        use, use_collection, valid,
    )
except ModuleNotFoundError as _exc:
    if _exc.name != "yaml":
        raise


def __getattr__(name: str) -> Any:
    if name in _CORE_EXPORTS:
        core_mod = import_module(".core", __name__)
        return getattr(core_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ANIMATION_REFERENCE_NOTE", "AUDIO_CATEGORIES", "AUDIO_KINDS", "NOTE", "VISUAL_STYLES",
    "absolute", "animation_reference", "author_character_query", "author_id", "character_coverage",
    "clinician_author_policy", "clinician_pose_from_request", "clinician_request", "clinician_role",
    "collections", "config", "confined", "effective_asset_row", "ensure", "locate", "locate_installed_companion",
    "main", "motion_registration_readback", "pack_papercut_core", "precipitate", "query", "query_assets_core",
    "register_animation_reference", "report", "use", "use_collection", "valid", "verify_catalog_core",
]
