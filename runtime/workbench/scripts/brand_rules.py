#!/usr/bin/env python3
"""Declarative brand-rule loader for opl-autocast (zero hardcoded personal identities).

Rules are supplied at runtime via `OPL_BRAND_RULES_JSON` (inline JSON string or
path to a JSON file) or via a DomainPack manifest's `brand_rules` section.
When unset, defaults are empty so the public engine stays 100% creator-agnostic.

Built-in Bilingual `Dr.<CJK>` Core Capability:
Whenever `brand_terms` declares a `Dr.<CJK>` persona (e.g. `Dr.云`), AutoCast natively:
1. Converts Cantonese (`yue` / `cantonese` / `zh-yue`) `Dr.<CJK>` -> `<CJK>医生`.
2. Converts Mandarin / mixed-Chinese `Dr.<CJK>` -> `<Dr.|D AA1 K T ER0> <CJK|PINYIN_TONE>`
   (native VoxCPM2 space-separated CMUDict ARPAbet + numbered Mandarin pinyin, zero 3-char CJK drag).
3. Auto-upgrades any legacy `刀客特` or raw `Doctor ` `tts_pronunciations` entries to `<Dr.|D AA1 K T ER0> `.
4. Blocks `刀客特<CJK>` regressions in editorial `text` / `tts_text` via `forbidden_cjk_dr_transliteration`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from pypinyin import Style as _PinyinStyle, pinyin as _pypinyin  # type: ignore
except Exception:  # pragma: no cover
    _PinyinStyle = None  # type: ignore
    _pypinyin = None  # type: ignore

# Deterministic tone overrides for common colloquial/onomatopoeic CJK brand characters
_BUILTIN_CHAR_PINYIN_OVERRIDES: dict[str, str] = {
    "咩": "MIE1",
}


def _cjk_stem_to_pinyin_annotation(stem: str) -> str | None:
    """Convert pure-CJK stem (e.g. `'云'` or `'小云'`) to `<云|YUN2>` using pypinyin TONE3."""
    if not stem or not all("\u3400" <= ch <= "\u9fff" for ch in stem):
        return None
    phones: list[str] = []
    for ch in stem:
        if ch in _BUILTIN_CHAR_PINYIN_OVERRIDES:
            phones.append(_BUILTIN_CHAR_PINYIN_OVERRIDES[ch])
            continue
        if _pypinyin is None or _PinyinStyle is None:
            return None
        res = _pypinyin(ch, style=_PinyinStyle.TONE3, neutral_tone_with_five=True, heteronym=False)
        raw_p = (res[0][0] if res and res[0] else "").strip().upper()
        if not raw_p or not re.fullmatch(r"[A-ZÜV]+[1-5]", raw_p):
            return None
        phones.append(raw_p)
    return f"<{stem}|{' '.join(phones)}>"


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


def _raw_brand_rules_env() -> str:
    return _v4_cfg_get('brand_rules_json', "")


def get_brand_rules() -> dict[str, Any]:
    return _cached_rules(_raw_brand_rules_env())


@lru_cache(maxsize=8)
def _cached_brand_terms(raw_env: str) -> tuple[str, ...]:
    rules = _cached_rules(raw_env)
    raw = rules.get("brand_terms") or []
    return tuple(str(x).strip() for x in raw if str(x).strip())


def get_brand_terms() -> tuple[str, ...]:
    return _cached_brand_terms(_raw_brand_rules_env())


@lru_cache(maxsize=8)
def _cached_dr_cjk_stems(raw_env: str) -> tuple[tuple[str, str], ...]:
    out_map: dict[str, tuple[str, str]] = {}
    for term in sorted(_cached_brand_terms(raw_env), key=len, reverse=True):
        clean_t = re.sub(r"[^\w.\u3400-\u9fff-]+", "", term).strip()
        m = re.match(r"(?i)^dr\.?\s*([\u3400-\u9fff]+)$", clean_t)
        if not m:
            continue
        stem = m.group(1)
        if stem not in out_map and len(out_map) < 256:
            out_map[stem] = (f"Dr.{stem}", stem)
    return tuple(out_map.values())


def _iter_dr_cjk_stems() -> tuple[tuple[str, str], ...]:
    """Yield `(canonical_term, pure_cjk_stem)` for configured `Dr.<CJK>` brand terms (excluding `*Pro` handles)."""
    return _cached_dr_cjk_stems(_raw_brand_rules_env())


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


@lru_cache(maxsize=8)
def _cached_honorific_patterns(raw_env: str) -> tuple[re.Pattern[str], ...]:
    pats: list[re.Pattern[str]] = []
    for term in sorted(_cached_brand_terms(raw_env), key=len, reverse=True):
        pats.append(re.compile(re.escape(term), re.IGNORECASE))
        tol = _compile_whitespace_tolerant_brand_pattern(term)
        if tol is not None and tol.pattern != re.escape(term):
            pats.append(tol)
    for p in _cached_rules(raw_env).get("honorific_patterns") or []:
        if isinstance(p, str) and p.strip():
            try:
                pats.append(re.compile(p))
            except re.error:
                pass
    return tuple(pats)


def get_brand_honorific_patterns() -> tuple[re.Pattern[str], ...]:
    return _cached_honorific_patterns(_raw_brand_rules_env())


@lru_cache(maxsize=8)
def _cached_forbidden_aliases(raw_env: str) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for row in _cached_rules(raw_env).get("forbidden_aliases") or []:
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
    # Built-in anti-regression gate: block 3-char CJK transliteration `刀客特<CJK>` in editorial text / tts_text
    for canonical, stem in _cached_dr_cjk_stems(raw_env):
        esc = re.escape(stem)
        pat = rf"刀客特\s*(?:{esc}|<{esc}\|[^<>|]+>|\{{[a-züv1-5 ]+\}})"
        try:
            out.append({
                "regex": re.compile(pat, re.IGNORECASE),
                "canonical": canonical,
                "code": "forbidden_cjk_dr_transliteration",
                "message": f"禁止使用三汉字“刀客特”拉长近似英文称谓，请统一书写“{canonical}”（Breeze TTS 2 保留原文并由两轮锚点锁定读音）",
            })
        except re.error:
            pass
    return tuple(out)


def get_forbidden_aliases() -> tuple[dict[str, Any], ...]:
    return _cached_forbidden_aliases(_raw_brand_rules_env())


def _build_dr_honorific_tts_patterns() -> tuple[re.Pattern[str], ...]:
    """Build annotation-tolerant `Dr.` normalization patterns for configured `Dr.*` brand terms."""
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


def _sanitize_tts_replacement(rep: str, *, is_yue: bool) -> str:
    """Keep Mandarin `Dr.<CJK>` verbatim for Breeze TTS 2 and upgrade legacy `刀客特` / `Doctor ` hacks."""
    if is_yue:
        return rep
    out = rep
    if "刀客特" in out:
        out = out.replace("刀客特", "Dr.")
    out = re.sub(r"(?i)^\s*<Dr\.\|D AA1 K T ER0>\s*", "Dr.", out)
    out = re.sub(r"(?i)^\s*doctor\s+(?=<|[\u3400-\u9fff])", "Dr.", out)
    out = re.sub(r"(?i)^\s*doctor\s*$", "Dr.", out)
    return out


def apply_tts_brand_pronunciations(text: str, *, lang: str | None = None) -> str:
    norm_l = str(lang or "zh").strip().lower()
    is_yue = norm_l in ("yue", "cantonese", "zh-yue") or norm_l.split("-")[0] in ("yue", "cantonese")
    out = text
    for row in get_brand_rules().get("tts_pronunciations") or []:
        if isinstance(row, dict) and row.get("pattern") and "replacement" in row:
            if not _rule_matches_lang(row, lang):
                continue
            rep = _sanitize_tts_replacement(str(row["replacement"]), is_yue=is_yue)
            try:
                out = re.sub(str(row["pattern"]), rep, out)
            except re.error:
                pass
    # Built-in zero-config `Dr.<CJK>` resolution for Breeze TTS 2 (`3.0.0`):
    # Mandarin keeps verbatim `Dr.<CJK>` (two-turn anchor handles cadence), Cantonese maps to `<CJK>医生`.
    for _, stem in _iter_dr_cjk_stems():
        esc = re.escape(stem)
        bare_pat = re.compile(rf"(?i)(?<![A-Za-z|<])Dr\.?\s*{esc}(?!\||\s*Pro(?![A-Za-z])|[A-Za-z])")
        ann_pat = re.compile(rf"(?i)(?<![A-Za-z|<])Dr\.?\s*<{esc}\|[^<>|]+>(?!\s*Pro(?![A-Za-z])|[A-Za-z])")
        if is_yue:
            out = ann_pat.sub(f"{stem}医生", out)
            out = bare_pat.sub(f"{stem}医生", out)
        else:
            out = ann_pat.sub(f"Dr.{stem}", out)
            out = bare_pat.sub(f"Dr.{stem}", out)
    if not is_yue:
        for dr_pat in _build_dr_honorific_tts_patterns():
            out = dr_pat.sub("Dr.", out)
        out = re.sub(r"(?i)<Dr\.\|D AA1 K T ER0>\s*", "Dr.", out)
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
    env_rig = _v4_cfg_get('medical_host_rig_file', "").strip()
    if env_rig:
        return env_rig
    rule_rig = str(get_brand_rules().get("host_rig_file") or "").strip()
    return rule_rig or default
