#!/usr/bin/env python3
"""Declarative brand-rule loader for opl-autocast (zero hardcoded personal identities).

Rules are supplied at runtime via `OPL_BRAND_RULES_JSON` (inline JSON string or
path to a JSON file) or via a DomainPack manifest's `brand_rules` section.
When unset, defaults are empty so the public engine stays 100% creator-agnostic.

Expected JSON shape:
{
  "brand_terms": ["BrandName", "BrandNamePro"],
  "forbidden_aliases": [
    {"pattern": "OldAlias", "canonical": "BrandName", "code": "forbidden_brand_alias"}
  ],
  "tts_pronunciations": [
    {"pattern": "(?i)(?<![A-Za-z])Brand\\.Name(?![A-Za-z])", "replacement": "brandname"}
  ],
  "vocative_head_patterns": [
    "(?i)^(?P<prefix>...)(?:Brand)"
  ],
  "host_rig_file": "medical-host-rig.json"
}
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any


def _load_raw_rules(raw_env: str) -> dict[str, Any]:
    val = (raw_env or "").strip()
    if not val:
        return {}
    if val.startswith("{"):
        try:
            doc = json.loads(val)
            return doc if isinstance(doc, dict) else {}
        except Exception:
            return {}
    p = Path(val).expanduser()
    if p.is_file():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            return doc if isinstance(doc, dict) else {}
        except Exception:
            return {}
    return {}


@lru_cache(maxsize=8)
def _cached_rules(raw_env: str) -> dict[str, Any]:
    return _load_raw_rules(raw_env)


def get_brand_rules() -> dict[str, Any]:
    return _cached_rules(os.environ.get("OPL_BRAND_RULES_JSON", ""))


def get_brand_terms() -> tuple[str, ...]:
    rules = get_brand_rules()
    raw = rules.get("brand_terms") or []
    return tuple(str(x).strip() for x in raw if str(x).strip())


def _compile_whitespace_tolerant_brand_pattern(term: str) -> re.Pattern[str] | None:
    """Allow optional spaces after `.` and across ASCII/non-ASCII boundaries in configured brand terms."""
    stripped = term.strip()
    if not stripped:
        return None
    parts: list[str] = []
    prev_ch: str | None = None
    for ch in stripped:
        if ch.isspace():
            if not parts or parts[-1] != r"\s*":
                parts.append(r"\s*")
            prev_ch = ch
            continue
        if prev_ch is not None and not prev_ch.isspace():
            prev_ascii = prev_ch.isascii() and prev_ch.isalnum()
            cur_ascii = ch.isascii() and ch.isalnum()
            if prev_ch == "." or (prev_ascii != cur_ascii and ch != "."):
                parts.append(r"\s*")
        parts.append(re.escape(ch))
        prev_ch = ch
    try:
        return re.compile("".join(parts), re.IGNORECASE)
    except re.error:
        return None


def get_brand_honorific_patterns() -> tuple[re.Pattern[str], ...]:
    pats: list[re.Pattern[str]] = []
    for term in sorted(get_brand_terms(), key=len, reverse=True):
        pats.append(re.compile(re.escape(term), re.IGNORECASE))
        tol = _compile_whitespace_tolerant_brand_pattern(term)
        if tol is not None and tol.pattern != re.escape(term):
            pats.append(tol)
    for p in get_brand_rules().get("honorific_patterns") or []:
        if isinstance(p, str) and p.strip():
            try:
                pats.append(re.compile(p))
            except re.error:
                pass
    return tuple(pats)


def get_forbidden_aliases() -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for row in get_brand_rules().get("forbidden_aliases") or []:
        if isinstance(row, dict) and row.get("pattern"):
            try:
                out.append({
                    "regex": re.compile(str(row["pattern"])),
                    "canonical": str(row.get("canonical") or ""),
                    "code": str(row.get("code") or "forbidden_brand_alias"),
                    "message": str(row.get("message") or ""),
                })
            except re.error:
                pass
    return tuple(out)


def _build_dr_honorific_tts_patterns() -> tuple[re.Pattern[str], ...]:
    """Build annotation-tolerant `Dr.` -> `doctor` expansion patterns for configured `Dr.*` brand terms."""
    pats: list[re.Pattern[str]] = []
    for term in sorted(get_brand_terms(), key=len, reverse=True):
        m = re.match(r"(?i)^dr\.?\s*(.+)$", term.strip())
        if not m:
            continue
        stem = m.group(1).strip()
        if not stem:
            continue
        parts: list[str] = []
        for ch in stem:
            if "\u3400" <= ch <= "\u9fff":
                esc = re.escape(ch)
                parts.append(rf"(?:{esc}|<{esc}\|[^<>|]+>)")
            elif ch.isspace():
                parts.append(r"\s*")
            else:
                parts.append(re.escape(ch))
        tail_guard = (
            r"(?![A-Za-z])"
            if (stem[-1].isascii() and stem[-1].isalpha())
            else r"(?!(?:\s*Pro(?![A-Za-z])|[A-Za-z]))"
        )
        try:
            pats.append(re.compile(rf"(?i)(?<![A-Za-z])Dr\.?\s*(?=\s*{''.join(parts)}{tail_guard})"))
        except re.error:
            pass
    return tuple(pats)


def _rule_matches_lang(row: dict[str, Any], lang: str | None) -> bool:
    norm_l = str(lang or "zh").strip().lower()
    prim_l = norm_l.split("-")[0] if norm_l else "zh"
    langs = row.get("languages")
    if isinstance(langs, list) and langs:
        allowed = {str(x).strip().lower() for x in langs if str(x).strip()}
        if norm_l not in allowed and prim_l not in allowed:
            return False
    excl = row.get("exclude_languages")
    if isinstance(excl, list) and excl:
        blocked = {str(x).strip().lower() for x in excl if str(x).strip()}
        if norm_l in blocked or prim_l in blocked:
            return False
    return True


def apply_tts_brand_pronunciations(text: str, *, lang: str | None = None) -> str:
    out = text
    for row in get_brand_rules().get("tts_pronunciations") or []:
        if isinstance(row, dict) and row.get("pattern") and "replacement" in row:
            if not _rule_matches_lang(row, lang):
                continue
            try:
                out = re.sub(str(row["pattern"]), str(row["replacement"]), out)
            except re.error:
                pass
    norm_l = str(lang or "zh").strip().lower()
    is_yue = norm_l in ("yue", "cantonese", "zh-yue") or norm_l.split("-")[0] in ("yue", "cantonese")
    if not is_yue:
        for dr_pat in _build_dr_honorific_tts_patterns():
            out = dr_pat.sub("<Dr.|D AA1 K T ER0> ", out)
    return out


def get_vocative_head_patterns() -> tuple[re.Pattern[str], ...]:
    out: list[re.Pattern[str]] = []
    for p in get_brand_rules().get("vocative_head_patterns") or []:
        if isinstance(p, str) and p.strip():
            try:
                out.append(re.compile(p))
            except re.error:
                pass
    return tuple(out)


def get_host_rig_file(default: str = "medical-host-rig.json") -> str:
    env_rig = os.environ.get("OPL_MEDICAL_HOST_RIG_FILE", "").strip()
    if env_rig:
        return env_rig
    rule_rig = str(get_brand_rules().get("host_rig_file") or "").strip()
    return rule_rig or default
