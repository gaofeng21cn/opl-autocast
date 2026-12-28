#!/usr/bin/env python3
"""Declarative phonetic-proxy registry and ordered orthography transliterator for constructed & classical languages.

Important invariant:
- `transliterate_conlang()` produces ONLY `spoken_proxy_text` for the native source TTS frontend (`Edge-TTS` / `MMS`).
- On-screen primary & secondary subtitles MUST always preserve the original constructed-language spelling.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any, Sequence
import unicodedata

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "workbench" / "data" / "conlang_proxies.json"

BUILTIN_CONLANG_PROXIES: dict[str, dict[str, Any]] = {
    "sjn": {
        "display_name": "Sindarin",
        "zh_name": "辛达语",
        "endonym": "辛达语 · Sindarin",
        "proxy_lang": "cy",
        "edge_female": "cy-GB-NiaNeural",
        "edge_male": "cy-GB-AledNeural",
        "mms_repo": "facebook/mms-tts-cym",
        "rate_pct": 0,
        "gap_seconds": 0.36,
        "rule_set_id": "sindarin_to_welsh_v1",
        "rules": [
            {"id": "01_dh_to_dd", "pattern": "dh", "replacement": "dd", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "02_lh_to_ll", "pattern": "lh", "replacement": "ll", "flags": ["IGNORECASE"], "preserve_case": True},
            {
                "id": "03_nonfinal_f_to_ff",
                "pattern": r"(?<![fF])f(?![fF])(?=\w)",
                "replacement": "ff",
                "flags": ["IGNORECASE"],
                "preserve_case": True,
            },
            {
                "id": "04_final_f_or_any_v_to_f",
                "pattern": r"(?:(?<![fF])f(?!\w)|v)",
                "replacement": "f",
                "flags": ["IGNORECASE"],
                "preserve_case": True,
            },
            {"id": "05_diphthong_au_to_aw", "pattern": "au", "replacement": "aw", "flags": ["IGNORECASE"], "preserve_case": True},
            {
                "id": "06_close_back_u_to_w",
                "pattern": "[uû]",
                "replacement": "w",
                "charmap": {"u": "w", "û": "ŵ"},
                "flags": ["IGNORECASE"],
                "preserve_case": True,
            },
        ],
    },
    "qya": {
        "display_name": "Quenya",
        "zh_name": "昆雅语",
        "endonym": "昆雅语 · Quenya",
        "proxy_lang": "fi",
        "edge_female": "fi-FI-NooraNeural",
        "edge_male": "fi-FI-HarriNeural",
        "mms_repo": "facebook/mms-tts-fin",
        "rate_pct": 0,
        "gap_seconds": 0.34,
        "rule_set_id": "quenya_to_finnish_v1",
        "rules": [
            {"id": "01_qu_to_kv", "pattern": "qu", "replacement": "kv", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "02_c_to_k", "pattern": "c", "replacement": "k", "flags": ["IGNORECASE"], "preserve_case": True},
        ],
    },
}

_FLAG_MAP: dict[str, int] = {
    "IGNORECASE": re.IGNORECASE,
    "I": re.IGNORECASE,
    "MULTILINE": re.MULTILINE,
    "M": re.MULTILINE,
    "UNICODE": re.UNICODE,
    "U": re.UNICODE,
}


def normalize_conlang_code(lang: str | None) -> str:
    raw = str(lang or "").strip().lower().replace("_", "-")
    if not raw:
        return ""
    if raw.startswith("art-x-"):
        return raw[6:]
    if raw.startswith("x-"):
        return raw[2:]
    return raw.split("-", 1)[0]


def _parse_proxies_file(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        return {}
    raw_proxies = doc.get("proxies") if isinstance(doc.get("proxies"), dict) else doc
    out: dict[str, dict[str, Any]] = {}
    for code, entry in raw_proxies.items():
        if code in ("schema_version", "notes", "extension_example") or not isinstance(entry, dict):
            continue
        norm_code = normalize_conlang_code(str(code))
        if norm_code and entry.get("proxy_lang"):
            out[norm_code] = deepcopy(entry)
    return out


def list_conlang_proxies(
    *,
    registry_path: str | Path | None = None,
    extra_registry_paths: Sequence[str | Path] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return merged declarative constructed-language proxy definitions (`code -> spec`)."""
    merged: dict[str, dict[str, Any]] = deepcopy(BUILTIN_CONLANG_PROXIES)
    primary = Path(registry_path) if registry_path is not None else DEFAULT_REGISTRY_PATH
    if primary.is_file():
        merged.update(_parse_proxies_file(primary))
    for extra in extra_registry_paths or ():
        ep = Path(extra)
        if ep.is_file():
            merged.update(_parse_proxies_file(ep))
    return merged


def get_conlang_proxy(
    lang: str | None,
    *,
    registry_path: str | Path | None = None,
    extra_registry_paths: Sequence[str | Path] | None = None,
) -> dict[str, Any] | None:
    raw = str(lang or "").strip().lower().replace("_", "-")
    if not raw:
        return None
    proxies = list_conlang_proxies(registry_path=registry_path, extra_registry_paths=extra_registry_paths)
    entry = proxies.get(raw) or proxies.get(normalize_conlang_code(raw))
    return deepcopy(entry) if entry is not None else None


def is_conlang_lang(
    lang: str | None,
    *,
    registry_path: str | Path | None = None,
    extra_registry_paths: Sequence[str | Path] | None = None,
) -> bool:
    return get_conlang_proxy(lang, registry_path=registry_path, extra_registry_paths=extra_registry_paths) is not None


def _compile_rule_flags(raw_flags: Any) -> int:
    if isinstance(raw_flags, int):
        return raw_flags
    if isinstance(raw_flags, str):
        tokens = [t.strip().upper() for t in raw_flags.replace("|", ",").split(",") if t.strip()]
    elif isinstance(raw_flags, (list, tuple, set)):
        tokens = [str(t).strip().upper() for t in raw_flags if str(t).strip()]
    else:
        tokens = []
    acc = 0
    for tok in tokens:
        acc |= _FLAG_MAP.get(tok, 0)
    return acc


def _preserve_match_case(m: re.Match[str], replacement: str) -> str:
    matched = m.group(0)
    if not matched or not replacement:
        return replacement
    if matched.islower():
        return replacement
    if len(matched) >= 2:
        if matched.isupper():
            return replacement.upper()
        if matched[0].isupper():
            return replacement[0].upper() + replacement[1:].lower()
        return replacement
    if matched.isupper():
        if len(replacement) == 1:
            return replacement.upper()
        src = m.string
        nxt = src[m.end()] if m.end() < len(src) else ""
        prv = src[m.start() - 1] if m.start() > 0 else ""
        all_caps_ctx = (nxt.isalpha() and nxt.isupper()) or (prv.isalpha() and prv.isupper())
        if all_caps_ctx:
            return replacement.upper()
        return replacement[0].upper() + replacement[1:].lower()
    return replacement


def apply_orthography_rules(text: str, rules: Sequence[dict[str, Any]]) -> str:
    """Apply ordered declarative orthography rules on NFC-normalized text without mutating caller input."""
    out = unicodedata.normalize("NFC", str(text or ""))
    if not out or not rules:
        return out
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        pattern = rule.get("pattern")
        if not pattern:
            continue
        replacement = str(rule.get("replacement", ""))
        charmap = rule.get("charmap") if isinstance(rule.get("charmap"), dict) else None
        preserve_case = bool(rule.get("preserve_case", False))
        flags = _compile_rule_flags(rule.get("flags"))
        rx = re.compile(str(pattern), flags)

        def _sub_fn(
            m: re.Match[str],
            _rep: str = replacement,
            _cmap: dict[str, Any] | None = charmap,
            _pcase: bool = preserve_case,
        ) -> str:
            raw_m = m.group(0)
            eff_rep = _rep
            if _cmap is not None and raw_m.lower() in _cmap:
                eff_rep = str(_cmap[raw_m.lower()])
            elif "\\" in _rep:
                eff_rep = m.expand(_rep)
            if _pcase:
                return _preserve_match_case(m, eff_rep)
            return eff_rep

        out = rx.sub(_sub_fn, out)
    return out


def transliterate_conlang(
    text: str | None,
    lang: str | None,
    *,
    registry_path: str | Path | None = None,
    extra_registry_paths: Sequence[str | Path] | None = None,
) -> str:
    """Transliterate constructed-language text into `spoken_proxy_text` for native source TTS."""
    src = str(text or "")
    if not src:
        return ""
    proxy = get_conlang_proxy(lang, registry_path=registry_path, extra_registry_paths=extra_registry_paths)
    if proxy is None:
        return src
    rules = proxy.get("rules") if isinstance(proxy.get("rules"), list) else []
    return apply_orthography_rules(src, rules)
