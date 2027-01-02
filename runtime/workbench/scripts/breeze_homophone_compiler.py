#!/usr/bin/env python3
"""Deterministic Breeze TTS 2 homophone, polyphone & brand pre-compiler.

Single canonical pronunciation-control frontend for `voice_engine = 3.0.0` (`breeze_tts_2`).
Loads its declarative lexicon, context rules, and verified single-reading pinyin fallback map
from `mandarin_pronunciation_ssot.json` (shared 1:1 with `chinese_prosody_lexicon.py` and Rust
`opl-preflight`).

Design principles:
- Editorial display `text` and `subtitles.srt` ALWAYS remain 100% verbatim.
- Only `tts_text` passed into Breeze TTS 2 is compiled:
  1. Safely resolves legacy `<word|PIN1 YIN2>` / `<Dr.|D AA1 K T ER0>` inline markup
     without emitting `{...}` braces. Any explicit annotation whose reading differs from
     `pypinyin` default and fails to compile is surfaced in `uncompiled_annotations`.
  2. Runs `chinese_prosody_lexicon.heal_tts_broken_commas()` to eliminate mid-word comma breaks.
  3. Compiles Mandarin `Dr.咩` cleanly as `Dr.咩` (never `刀客特` or `{D AA1 K T ER0}`),
     and Cantonese `Dr.咩` as `咩医生`.
  4. Applies ordered `context_rules` (e.g. `长没长 -> 掌没掌`, `干不干 -> 甘不甘`,
     `结不结实 -> 接不接实`, `调去年/旧片 -> 掉...`) and `HOMOPHONE_LEXICON` using
     `jieba(HMM=False)` span-level strict partial-overlap rejection (NEVER blind `str.replace`).
  5. Strips non-spoken wrapper punctuation (`《》“”‘’「」『』`) and cleans dash/colon pauses.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    from chinese_prosody_lexicon import heal_tts_broken_commas as _heal_broken_commas
except Exception:  # pragma: no cover
    _heal_broken_commas = None

try:
    from pypinyin import Style as _PinyinStyle, pinyin as _pypinyin  # type: ignore
except Exception:  # pragma: no cover
    _PinyinStyle = None
    _pypinyin = None

try:
    import jieba as _jieba  # type: ignore
except Exception:  # pragma: no cover
    _jieba = None

# Editorial inline annotation markup (legacy compatibility parser; output NEVER keeps `<|>` or `{}`)
ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
CJK_RE = re.compile(r"[\u3400-\u9fff]")

def _resolve_ssot_path() -> Path:
    local = Path(__file__).with_name("mandarin_pronunciation_ssot.json")
    canonical = (
        Path(__file__).resolve().parents[4]
        / "opl-content-matrix"
        / "crates"
        / "opl-preflight"
        / "data"
        / "mandarin_pronunciation_ssot.json"
    )
    return canonical if canonical.is_file() else local


_SSOT_PATH = _resolve_ssot_path()


def _load_ssot() -> dict[str, Any]:
    if not _SSOT_PATH.is_file():
        return {"lexicon": {}, "context_rules": [], "pinyin_to_homophone_char": {}}
    return json.loads(_SSOT_PATH.read_text(encoding="utf-8"))


_SSOT_DATA: dict[str, Any] = _load_ssot()

# Backward-compatible exported dicts derived from `mandarin_pronunciation_ssot.json`
HOMOPHONE_LEXICON: dict[str, tuple[str, str]] = {
    phrase: (str(entry["breeze_homophone"]), str(entry["pinyin"]).lower().replace("ü", "v"))
    for phrase, entry in (_SSOT_DATA.get("lexicon") or {}).items()
    if isinstance(entry, dict) and entry.get("breeze_homophone")
}

_BREEZE_NATIVE_OK_WORDS: frozenset[str] = frozenset(
    phrase
    for phrase, entry in (_SSOT_DATA.get("lexicon") or {}).items()
    if isinstance(entry, dict) and entry.get("breeze_native_ok") and not entry.get("breeze_homophone")
)

_LEXICON_BLOCK_GUARDS: dict[str, tuple[re.Pattern[str] | None, re.Pattern[str] | None]] = {
    phrase: (
        re.compile(str(entry["block_left_re"])) if entry.get("block_left_re") else None,
        re.compile(str(entry["block_right_re"])) if entry.get("block_right_re") else None,
    )
    for phrase, entry in (_SSOT_DATA.get("lexicon") or {}).items()
    if isinstance(entry, dict) and (entry.get("block_left_re") or entry.get("block_right_re"))
}

_CONTEXT_RULES: list[dict[str, Any]] = [
    {
        "id": str(r["id"]),
        "regex": re.compile(str(r["pattern"])),
        "replacement": str(r.get("replacement") or ""),
        "pinyin": str(r.get("pinyin") or "").lower().replace("ü", "v"),
        "note": str(r.get("note") or ""),
    }
    for r in (_SSOT_DATA.get("context_rules") or [])
    if isinstance(r, dict) and r.get("pattern") and r.get("replacement")
]

# Verified single-reading common Simplified Mandarin homophone fallback (350+..1017 syllables)
_PINYIN_TO_HOMOPHONE_CHAR: dict[str, str] = {
    str(k).lower().replace("ü", "v"): str(v)
    for k, v in (_SSOT_DATA.get("pinyin_to_homophone_char") or {}).items()
}

# Verified unambiguous spoken homophones where `pypinyin` isolation default picks a secondary reading
_PYPINYIN_CHAR_CONTEXT_OK: frozenset[str] = frozenset({
    "阿房宫",  # 鹅庞宫: 庞读 páng，阿(ē)无更优高频单音字时用鹅(é)近似
})

# Context guard fix for minor liaison artifact ("面对黏着语" -> "面对，年灼语" micro-break)
_SMOOTH_LIAISON_FIXES: tuple[tuple[str, str], ...] = (
    ("面对年灼语", "面对，年灼语"),
)

# Brand clause-head isolation & variant normalization
_BRAND_PATTERN = re.compile(r"(?i)(?:Dr\.\s*咩|Doctor\s*咩)(?!\s*Pro(?![A-Za-z]))")
_LEGACY_DR_PHONEME_RE = re.compile(
    r"(?:\{\s*D\s+AA1\s+K\s+T\s+ER0\s*\}\s*\{\s*mie1\s*\}|<Dr\.\|D AA1 K T ER0>\s*<咩\|MIE1>|<Dr\.\|D AA1 K T ER0>\s*咩)",
    re.IGNORECASE,
)

# Extra lexical words added to the boundary tokenizer so cross-boundary false matches are cleanly blocked
_BOUNDARY_COMMON_WORDS: tuple[str, ...] = (
    "重达", "重甲", "重荷", "重负", "重锤", "重拳", "重炮", "重装", "重罪", "重担", "重任", "重感冒",
    "手推车", "大宛", "良马", "体重", "头围", "提供", "神秘", "色彩", "强调", "手机", "手指",
    "重力", "陆上", "宿命", "看着", "盯着", "捧着", "顺着", "抬着", "顶着", "封存着",
    "户外", "野外", "城内", "行走", "行动", "下咽", "长没长", "长不长", "干不干", "结不结实",
    "有益菌群", "脚踝泵", "踝泵", "菌群",
)

_BOUNDARY_TOK = None


def _get_boundary_tokenizer():
    global _BOUNDARY_TOK
    if _jieba is None:
        return None
    if _BOUNDARY_TOK is None:
        tok = _jieba.Tokenizer()
        tok.initialize()
        if hasattr(tok, "del_word"):
            tok.del_word("宛良马")
        for w in _BOUNDARY_COMMON_WORDS:
            tok.add_word(w, freq=5000)
        _BOUNDARY_TOK = tok
    return _BOUNDARY_TOK


def _tokenize_boundaries(plain: str) -> list[tuple[str, int, int]]:
    tok = _get_boundary_tokenizer()
    if tok is None or not plain:
        return []
    return list(tok.tokenize(plain, HMM=False))


def _is_cross_boundary_span(
    plain: str,
    idx: int,
    end: int,
    phrase: str,
    toks: list[tuple[str, int, int]],
) -> bool:
    """Return True iff `[idx, end)` partially straddles a `jieba` token boundary or fails left/right block regexes.

    Allows containment (`s <= idx and end <= e`, e.g. `肺栓塞`/`腰椎间盘`/`脂肪肝`/`颈椎病`/`软着陆`/`国家档案馆`),
    rejects strict partial crossings (`s < idx < e < end` or `idx < s < end < e`, e.g. `看着手机`/`顺着重力`/`体重头围`/`提供给`).
    """
    guards = _LEXICON_BLOCK_GUARDS.get(phrase)
    if guards is not None:
        l_re, r_re = guards
        if l_re is not None and l_re.search(plain[:idx]):
            return True
        if r_re is not None and r_re.match(plain[end:]):
            return True
    for _t, s, e in toks:
        if (s < idx < e < end) or (idx < s < end < e):
            return True
    # Protect aspectual `着` glued to preceding verb against `着重`/`着手`/`着陆`
    if phrase in ("着重", "着手", "着陆") and idx > 0 and plain[idx - 1 : idx] in "抬顶举看盯捧顺推背扛抱拿握摸贴按沿踩踏伏趴靠":
        return True
    # Protect `供给` when glued after `提` (`提供给`)
    if phrase == "供给" and idx > 0 and plain[idx - 1 : idx] == "提":
        return True
    return False


def is_cantonese_lang(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower()
    prim = raw.split("-", 1)[0]
    return raw == "zh-yue" or prim in ("yue", "cantonese")


def is_mandarin_lang(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower()
    prim = raw.split("-", 1)[0]
    return prim in ("", "zh", "cmn") and not is_cantonese_lang(raw)


def _norm_py(tok: str) -> str:
    return tok.strip().lower().replace("ü", "v")


def normalize_legacy_annotations(
    text: str,
    *,
    lang: str | None = None,
) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """Strip legacy `<word|PIN1 YIN2>` / `{ARPABET}` `{pinyin}` markup safely without emitting braces.

    Returns `(clean_text, applied_rules, uncompiled_annotations)`.
    `uncompiled_annotations` records ONLY explicit annotations whose reading diverges from
    `pypinyin` default and is neither covered by `HOMOPHONE_LEXICON` nor `breeze_native_ok`
    nor convertible via `_PINYIN_TO_HOMOPHONE_CHAR`.
    """
    applied: list[dict[str, str]] = []
    uncompiled: list[dict[str, str]] = []
    out = str(text or "")
    if not out:
        return out, applied, uncompiled
    is_zh = is_mandarin_lang(lang)

    target_brand = "咩医生" if is_cantonese_lang(lang) else "Dr.咩"
    if _LEGACY_DR_PHONEME_RE.search(out):
        out = _LEGACY_DR_PHONEME_RE.sub(target_brand, out)
        applied.append({"rule": f"legacy_dr_phoneme->{target_brand}"})

    # Strip any stray `{D AA1 K T ER0}` or `{pin1}{yin2}` brace artifacts from legacy drafts
    if "{" in out and "}" in out:
        cleaned_b = re.sub(r"\{\s*[A-Z0-9 ]+\s*\}\s*", "", out)
        cleaned_b = re.sub(r"\{\s*[a-züv]+[1-5]\s*\}", "", cleaned_b)
        if cleaned_b != out:
            applied.append({"rule": "strip_legacy_braces"})
            out = cleaned_b

    if ANNOTATION_RE.search(out):
        _EXPLICIT_ANN_OVERRIDES: dict[tuple[str, str], str] = {
            ("长不长", "zhang3 bu4 chang2"): "掌不长",
            ("长不长", "zhang3 bu4 zhang3"): "掌不掌",
            ("长没长", "zhang3 mei2 zhang3"): "掌没掌",
        }

        def _resolve_ann(m: re.Match[str]) -> str:
            word, raw_phones = m.group(1), m.group(2)
            toks = [_norm_py(t) for t in raw_phones.split() if t.strip()]
            if is_zh:
                ov = _EXPLICIT_ANN_OVERRIDES.get((word, " ".join(toks)))
                if ov:
                    applied.append({"rule": f"annotation_override:{word}({raw_phones})->{ov}"})
                    return ov
            if is_zh and word in HOMOPHONE_LEXICON:
                rep_w, _ = HOMOPHONE_LEXICON[word]
                applied.append({"rule": f"annotation_lexicon:{word}->{rep_w}"})
                return rep_w
            if is_zh and word in _BREEZE_NATIVE_OK_WORDS:
                applied.append({"rule": f"annotation_native_ok:{word}"})
                return word
            if is_zh and _pypinyin is not None and _PinyinStyle is not None and len(toks) == len(word):
                chars_out: list[str] = []
                changed = False
                dropped_chars: list[str] = []
                word_def_pys = [
                    _norm_py(x[0])
                    for x in _pypinyin(word, style=_PinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)
                ]
                for ch, def_p, tok in zip(word, word_def_pys, toks):
                    if "\u3400" <= ch <= "\u9fff" and def_p != tok:
                        # Neutral-tone annotation difference (`de2<->de5`, `zi3<->zi5`) on the same syllable needs no homophone swap
                        if (tok.endswith("5") or def_p.endswith("5")) and def_p[:-1] == tok[:-1]:
                            chars_out.append(ch)
                            continue
                        rep_ch = _PINYIN_TO_HOMOPHONE_CHAR.get(tok)
                        if rep_ch:
                            chars_out.append(rep_ch)
                            changed = True
                            continue
                        dropped_chars.append(f"{ch}:{def_p}!={tok}")
                    chars_out.append(ch)
                if changed and not dropped_chars:
                    rep_dyn = "".join(chars_out)
                    applied.append({"rule": f"annotation_fallback:{word}({raw_phones})->{rep_dyn}"})
                    return rep_dyn
                if dropped_chars:
                    uncompiled.append({
                        "word": word,
                        "pinyin": raw_phones,
                        "reason": ",".join(dropped_chars),
                    })
                    if changed:
                        rep_dyn = "".join(chars_out)
                        applied.append({"rule": f"annotation_partial:{word}({raw_phones})->{rep_dyn}"})
                        return rep_dyn
                else:
                    applied.append({"rule": f"annotation_matches_default:{word}"})
                    return word
            applied.append({"rule": f"unwrap_annotation:{word}"})
            return word

        out = ANNOTATION_RE.sub(_resolve_ann, out)

    return out, applied, uncompiled


def _apply_span_safe_replacements(
    text: str,
) -> tuple[str, list[dict[str, str]]]:
    """Apply `context_rules` then `HOMOPHONE_LEXICON` over `text` without cross-boundary collisions or re-edits."""
    if not text or not CJK_RE.search(text):
        return text, []
    toks = _tokenize_boundaries(text)
    claimed = [False] * len(text)
    edits: list[tuple[int, int, str, dict[str, str]]] = []

    # 1. Context rules (highest specificity first)
    for rule in _CONTEXT_RULES:
        for m in rule["regex"].finditer(text):
            st, en = m.start(), m.end()
            if st == en or any(claimed[st:en]):
                continue
            rep = rule["replacement"]
            if rep == m.group(0):
                continue
            for k in range(st, en):
                claimed[k] = True
            edits.append((
                st,
                en,
                rep,
                {"rule": f"ctx:{rule['id']}:{m.group(0)}->{rep}", "pinyin": rule["pinyin"]},
            ))

    # 2. Lexicon entries (longest phrase first, span-level strict partial-overlap guard)
    for src in sorted(HOMOPHONE_LEXICON.keys(), key=len, reverse=True):
        if src not in text:
            continue
        rep, py_exp = HOMOPHONE_LEXICON[src]
        if rep == src:
            continue
        start = 0
        while True:
            idx = text.find(src, start)
            if idx < 0:
                break
            end = idx + len(src)
            if not any(claimed[idx:end]) and not _is_cross_boundary_span(text, idx, end, src, toks):
                for k in range(idx, end):
                    claimed[k] = True
                edits.append((
                    idx,
                    end,
                    rep,
                    {"rule": f"{src}->{rep}", "pinyin": py_exp},
                ))
                start = end
            else:
                start = idx + 1

    if not edits:
        return text, []
    edits.sort(key=lambda x: x[0])
    chunks: list[str] = []
    applied: list[dict[str, str]] = []
    cur = 0
    for st, en, rep, meta in edits:
        chunks.append(text[cur:st])
        chunks.append(rep)
        applied.append(meta)
        cur = en
    chunks.append(text[cur:])
    return "".join(chunks), applied


def split_clause_before_brand(text: str, *, brand_text: str = "Dr.咩") -> list[str]:
    """Isolate `Dr.咩` at the head of its own clause so preceding English/cadence never drags into `咩`."""
    raw = str(text or "")
    if not _BRAND_PATTERN.search(raw):
        return [raw] if raw.strip() else []
    norm = _BRAND_PATTERN.sub(brand_text, raw)
    parts = re.split(r"(?<=[：:，,；;。！？!?])\s*(?=" + re.escape(brand_text) + r")", norm)
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p.endswith(("：", ":")):
            p = p[:-1] + "。"
        out.append(p)
    return out


def sanitize_punctuation_for_breeze(text: str, *, is_cjk: bool) -> str:
    """Clean non-spoken quote/book-title wrappers and normalize punctuation pauses."""
    out = re.sub(r"(?<=[A-Za-zÀ-ÖØ-öø-ÿ])[’‘](?=[A-Za-zÀ-ÖØ-öø-ÿ])", "'", text)
    out = re.sub(r"[《》“”‘’「」『』]", "", out)
    if is_cjk:
        out = re.sub(r"—+\s*，\s*—+", "——", out)
        out = re.sub(r"([吗呢])；", r"\1？", out)
        out = re.sub(
            r"，\s*(?=的(?!(?:确|士|卢))|[了着](?!(?:解|不起|结|断|然|却|手|陆|重|想|迷|急|落|眼|力|实))|[吗呢吧啊呀嘛])",
            "",
            out,
        )
        out = re.sub(r"—+|：", "，", out)
        out = re.sub(r"，{2,}", "，", out)
        out = re.sub(r"，([。！？；])", r"\1", out)
    else:
        out = re.sub(r"\s*—+\s*", ", ", out)
        out = re.sub(r",\s*,+", ", ", out)
    return out.strip()


def compile_for_breeze(
    text: str,
    *,
    lang: str = "zh",
    use_homophones: bool = True,
    heal_commas: bool = True,
    sanitize_punct: bool = True,
) -> dict[str, Any]:
    """Compile plain or legacy-annotated narration text into Breeze-ready `tts_text` with rule audit."""
    raw = str(text or "")
    is_yue = is_cantonese_lang(lang)
    is_zh = is_mandarin_lang(lang)
    out, applied, uncompiled = normalize_legacy_annotations(raw, lang=lang)

    # Cantonese brand rule: `Dr.咩` -> `咩医生`
    if is_yue and _BRAND_PATTERN.search(out):
        out = _BRAND_PATTERN.sub("咩医生", out)
        applied.append({"rule": "yue_brand->咩医生"})
    elif not is_yue and _BRAND_PATTERN.search(out):
        out = _BRAND_PATTERN.sub("Dr.咩", out)

    if is_zh and heal_commas and _heal_broken_commas is not None:
        healed = _heal_broken_commas(out)
        if healed != out:
            applied.append({"rule": "heal_tts_broken_commas", "before": out, "after": healed})
            out = healed

    if is_zh and use_homophones:
        out, span_rules = _apply_span_safe_replacements(out)
        applied.extend(span_rules)
        for src_l, rep_l in _SMOOTH_LIAISON_FIXES:
            if src_l in out:
                out = out.replace(src_l, rep_l)
                applied.append({"rule": f"liaison:{src_l}->{rep_l}"})

    if sanitize_punct:
        has_cjk = bool(CJK_RE.search(out))
        out = sanitize_punctuation_for_breeze(out, is_cjk=has_cjk)

    return {
        "display_text": raw,
        "tts_text": out,
        "applied_rules": applied,
        "uncompiled_annotations": uncompiled,
        "has_brand_dr_mie": bool(re.search(r"Dr\.咩", out)) if not is_yue else False,
    }


def verify_homophone_lexicon_tones() -> list[tuple[str, str, str, str]]:
    """Return list of `(src, rep, expected_py, got_py)` tone mismatches in `HOMOPHONE_LEXICON`."""
    if _pypinyin is None or _PinyinStyle is None:
        raise RuntimeError("pypinyin is required to verify HOMOPHONE_LEXICON tones")
    mismatches: list[tuple[str, str, str, str]] = []
    for src, (rep, exp_py) in HOMOPHONE_LEXICON.items():
        got = " ".join(
            _norm_py(x[0])
            for x in _pypinyin(rep, style=_PinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)
        )
        if got != exp_py and src not in _PYPINYIN_CHAR_CONTEXT_OK:
            mismatches.append((src, rep, exp_py, got))
    return mismatches


def verify_pinyin_fallback_map() -> list[tuple[str, str, str]]:
    """Verify every entry in `_PINYIN_TO_HOMOPHONE_CHAR` matches `pypinyin` Style.TONE3."""
    if _pypinyin is None or _PinyinStyle is None:
        raise RuntimeError("pypinyin is required to verify _PINYIN_TO_HOMOPHONE_CHAR")
    mismatches: list[tuple[str, str, str]] = []
    for py, ch in sorted(_PINYIN_TO_HOMOPHONE_CHAR.items()):
        got = _norm_py(
            _pypinyin(ch, style=_PinyinStyle.TONE3, heteronym=False, neutral_tone_with_five=True)[0][0]
        )
        if got != py:
            mismatches.append((py, ch, got))
    return mismatches


def contains_brand_dr_mie(text: str) -> bool:
    return bool(_BRAND_PATTERN.search(str(text or "")))
