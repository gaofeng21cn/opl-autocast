#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified AutoCast Cover Engine (`opl_cover_engine` v6.2): 4:3 + 16:9 + semantic selection + perceptual QA."""
from __future__ import annotations

from .cutout_selector import (
    GENERIC_TEMPLATE_ASSET_SUFFIXES, GRAPHIC_PATHOLOGY_COVER_TOKENS, MEDICAL_HAZARD_ASSET_TOKENS,
    ONTOLOGY_CLUSTERS, STOPWORDS, SemanticCutoutRanker, anatomical_domain_conflict,
    audit_cover_batch_quality, cutout_dhash, dedup_cutout_paths, expand_ontology_tokens,
    hamming_dist, has_cover_hazard_tokens, inspect_cutout_alpha_and_border,
    is_record_cover_eligible, is_visually_duplicate_cutout, select_cutouts_from_records,
    tokenize_semantic,
)
from .perceptual_embed import embed_cosine_sim, embed_images, extract_best_video_highlight_frame
from .poster_16x9 import (
    BILI_COVER_EDITION, BILI_COVER_HEIGHT, BILI_COVER_WIDTH, BILI_DURATION_PILL_SAFE_ZONE,
    CINEMATIC_MUSEUM_PALETTES, CONTRAST_MUSEUM_PALETTES, boxes_intersect,
    compose_cover_16x9, extract_cover_headline_and_sub,
)
from .poster_4x3 import (
    CLINICAL_PALETTES, COVER_EDITION, COVER_ENGINE_VERSION, COVER_HEIGHT, COVER_WIDTH,
    DEPRECATED_COVER_EDITION_V5, EDITORIAL_PALETTES, LEGACY_COVER_EDITION_V4,
    REQUIRED_COVER_DIMENSIONS, SUPPORTED_COVER_EDITIONS, TEMPLATE_FAMILY_BY_LAYOUT,
    clean_series_short, compose_episode_cover, compute_cover_dhash, compute_cover_rgb_vec,
    cosine_similarity, dhash_hamming, distill_mobile_cover_hook,
    distill_subtitle_semantic_clauses, has_verified_locked_cover, load_cjk_font,
    prepare_diecut_sticker, read_image_dimensions_fast, score_candidate_with_priors,
    split_chinese_two_lines_smart, stamp_locked_cover_into_bundle_doc,
    validate_score_doc_aligned, validate_srt_timing_aligned, wcag_contrast_ratio,
    wrap_subtitle_lossless,
)
from .visual_critic import (
    build_mobile_feed_preview_sheet, evaluate_cover_mobile_critic, evaluate_cover_with_vlm,
)

__all__ = [
    "BILI_COVER_EDITION", "BILI_COVER_HEIGHT", "BILI_COVER_WIDTH", "BILI_DURATION_PILL_SAFE_ZONE",
    "CINEMATIC_MUSEUM_PALETTES", "CLINICAL_PALETTES", "CONTRAST_MUSEUM_PALETTES",
    "COVER_EDITION", "COVER_ENGINE_VERSION", "COVER_HEIGHT", "COVER_WIDTH",
    "DEPRECATED_COVER_EDITION_V5", "EDITORIAL_PALETTES", "GENERIC_TEMPLATE_ASSET_SUFFIXES",
    "GRAPHIC_PATHOLOGY_COVER_TOKENS", "LEGACY_COVER_EDITION_V4", "MEDICAL_HAZARD_ASSET_TOKENS",
    "ONTOLOGY_CLUSTERS", "REQUIRED_COVER_DIMENSIONS", "STOPWORDS", "SUPPORTED_COVER_EDITIONS",
    "SemanticCutoutRanker", "TEMPLATE_FAMILY_BY_LAYOUT", "anatomical_domain_conflict",
    "audit_cover_batch_quality", "boxes_intersect", "build_mobile_feed_preview_sheet",
    "clean_series_short", "compose_cover_16x9", "compose_episode_cover", "compute_cover_dhash",
    "compute_cover_rgb_vec", "cosine_similarity", "cutout_dhash", "dedup_cutout_paths",
    "dhash_hamming", "distill_mobile_cover_hook", "distill_subtitle_semantic_clauses",
    "embed_cosine_sim", "embed_images", "evaluate_cover_mobile_critic", "evaluate_cover_with_vlm",
    "expand_ontology_tokens", "extract_best_video_highlight_frame", "extract_cover_headline_and_sub",
    "hamming_dist", "has_cover_hazard_tokens", "has_verified_locked_cover",
    "inspect_cutout_alpha_and_border", "is_record_cover_eligible", "is_visually_duplicate_cutout",
    "load_cjk_font", "prepare_diecut_sticker", "read_image_dimensions_fast",
    "score_candidate_with_priors", "select_cutouts_from_records", "split_chinese_two_lines_smart",
    "stamp_locked_cover_into_bundle_doc", "tokenize_semantic", "validate_score_doc_aligned",
    "validate_srt_timing_aligned", "wcag_contrast_ratio", "wrap_subtitle_lossless",
]
