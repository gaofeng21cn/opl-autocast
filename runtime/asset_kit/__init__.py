"""Shared asset repository discovery, query, verification, staging, and packing kit (`runtime/asset_kit`)."""
from .core import (
    ANIMATION_REFERENCE_NOTE, AUDIO_CATEGORIES, AUDIO_KINDS, NOTE, VISUAL_STYLES,
    absolute, animation_reference, author_character_query, author_id, character_coverage,
    clinician_author_policy, clinician_pose_from_request, clinician_request, clinician_role,
    collections, config, confined, effective_asset_row, ensure, locate, locate_installed_companion,
    main, motion_registration_readback, precipitate, query, register_animation_reference, report,
    use, use_collection, valid,
)
from .tooling import (
    pack_papercut_core, query_assets_core, verify_catalog_core,
)

__all__ = [
    "ANIMATION_REFERENCE_NOTE", "AUDIO_CATEGORIES", "AUDIO_KINDS", "NOTE", "VISUAL_STYLES",
    "absolute", "animation_reference", "author_character_query", "author_id", "character_coverage",
    "clinician_author_policy", "clinician_pose_from_request", "clinician_request", "clinician_role",
    "collections", "config", "confined", "effective_asset_row", "ensure", "locate", "locate_installed_companion",
    "main", "motion_registration_readback", "pack_papercut_core", "precipitate", "query", "query_assets_core",
    "register_animation_reference", "report", "use", "use_collection", "valid", "verify_catalog_core",
]
