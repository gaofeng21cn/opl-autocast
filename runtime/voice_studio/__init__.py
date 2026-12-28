#!/usr/bin/env python3
"""Low-coupling 0->1 Voice Cloning Studio, Dialect Primer Bootstrap, and Declarative Conlang Proxy package.

Architectural boundary:
- Strictly unidirectional: zero imports from any visual, stage, cover, storyboard, or rendering module.
- Zero heavy ML imports (`torch`, `soundfile`, `librosa`) at package import time so CLI & offline CI run fast.
"""
from __future__ import annotations

from .audition import AUDITION_SAMPLE_CORPUS, build_voice_audition_pack
from .conlang import (
    BUILTIN_CONLANG_PROXIES,
    apply_orthography_rules,
    get_conlang_proxy,
    is_conlang_lang,
    list_conlang_proxies,
    transliterate_conlang,
)
from .dialect_bootstrap import (
    DEFAULT_DIALECT_PRIMER_TEXTS,
    bootstrap_dialect_primer,
    score_dialect_primer_candidate,
)
from .ingest import (
    FORBIDDEN_SYNTHETIC_ANCHOR_TOKENS,
    audit_anchor_wav,
    denoise_with_deepfilternet3,
    ingest_host_recordings,
    is_forbidden_synthetic_anchor_name,
)
from .script_cards import generate_recording_script_card, render_script_card_markdown

VOICE_STUDIO_VERSION = "3.0.0"

__all__ = [
    "AUDITION_SAMPLE_CORPUS",
    "BUILTIN_CONLANG_PROXIES",
    "DEFAULT_DIALECT_PRIMER_TEXTS",
    "FORBIDDEN_SYNTHETIC_ANCHOR_TOKENS",
    "VOICE_STUDIO_VERSION",
    "apply_orthography_rules",
    "audit_anchor_wav",
    "bootstrap_dialect_primer",
    "build_voice_audition_pack",
    "denoise_with_deepfilternet3",
    "generate_recording_script_card",
    "get_conlang_proxy",
    "ingest_host_recordings",
    "is_conlang_lang",
    "is_forbidden_synthetic_anchor_name",
    "list_conlang_proxies",
    "render_script_card_markdown",
    "score_dialect_primer_candidate",
    "transliterate_conlang",
]
