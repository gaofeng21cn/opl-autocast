#!/usr/bin/env python3
"""Declarative brand-name In-Context anchor & ASR+YIN dual-gate verification.

Zero creator/brand identities are hardcoded here. Projects opt in via
`brand_pronunciation_anchors` inside `OPL_BRAND_RULES_JSON`.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading
from pathlib import Path
from typing import Any, Callable

try:
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    import soundfile as sf  # type: ignore
except Exception:  # pragma: no cover
    sf = None  # type: ignore[assignment]

import brand_rules

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODELS: dict[str, Any] = {}
_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def _file_sha256_cached(path: Path) -> str:
    st = path.stat()
    ck = (str(path), int(st.st_mtime_ns), int(st.st_size))
    hit = _SHA_CACHE.get(ck)
    if hit:
        return hit
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    dg = h.hexdigest()
    _SHA_CACHE[ck] = dg
    return dg


def _lang_matches(rule: dict[str, Any], lang: str | None) -> bool:
    norm_l = str(lang or "zh").strip().lower()
    prim_l = norm_l.split("-")[0] if norm_l else "zh"
    langs = rule.get("languages")
    if isinstance(langs, list) and langs:
        allowed = {str(x).strip().lower() for x in langs if str(x).strip()}
        if norm_l not in allowed and prim_l not in allowed:
            return False
    excl = rule.get("exclude_languages")
    if isinstance(excl, list) and excl:
        blocked = {str(x).strip().lower() for x in excl if str(x).strip()}
        if norm_l in blocked or prim_l in blocked:
            return False
    return True


def get_brand_anchor_rules() -> tuple[dict[str, Any], ...]:
    raw = brand_rules.get_brand_rules().get("brand_pronunciation_anchors") or []
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return ()
    for item in raw:
        if isinstance(item, dict) and str(item.get("match_regex") or "").strip():
            out.append(dict(item))
    return tuple(out)


def match_brand_anchor_rule(
    model_text: str,
    lang: str | None,
    studio_root: Path | None,
    *,
    reference_path: str | Path | None = None,
    current_prompt_text: str | None = None,
) -> dict[str, Any] | None:
    """Return resolved brand-anchor rule if `model_text` matches.

    Guards against cross-speaker and cross-style prompt hijacking:
    - When `speaker_ref_regex` is set and `reference_path` does not match (e.g. a cross-IP
      guest speaker mentioning `Dr.咩`), returns the verification rule with
      `apply_anchor_override=False` so ASR + Tone-1 verification still runs without replacing
      the speaker's voice reference.
    - When the active style's `current_prompt_text` already contains the brand phoneme pattern
      (e.g. style-specific `v3` standup/dialogue/storyteller anchors), sets
      `apply_anchor_override=False` so each style keeps its own dedicated `v3` anchor WAV.
    """
    if not model_text:
        return None
    for rule in get_brand_anchor_rules():
        if not _lang_matches(rule, lang):
            continue
        pat = str(rule.get("match_regex") or "")
        try:
            if not re.search(pat, model_text):
                continue
        except re.error:
            continue
        spk_pat = str(rule.get("speaker_ref_regex") or "").strip()
        speaker_matches = True
        if spk_pat and reference_path is not None and str(reference_path).strip():
            try:
                speaker_matches = bool(re.search(spk_pat, str(reference_path)))
            except re.error:
                speaker_matches = True
        already_anchored = False
        if current_prompt_text and str(current_prompt_text).strip():
            try:
                already_anchored = bool(re.search(pat, str(current_prompt_text)))
            except re.error:
                already_anchored = False
        wav_rel = str(rule.get("prompt_wav_rel") or "").strip()
        wav_path: Path | None = None
        if wav_rel:
            cand_direct = Path(wav_rel).expanduser()
            if cand_direct.is_absolute() and cand_direct.is_file():
                wav_path = cand_direct
            elif studio_root is not None:
                cand = studio_root / wav_rel
                if cand.is_file():
                    wav_path = cand
                elif studio_root.parent.name == "studios":
                    for sib in sorted(studio_root.parent.glob("*")):
                        sc = sib / wav_rel
                        if sc.is_file():
                            wav_path = sc
                            break
        want_override = bool(speaker_matches and not already_anchored)
        if want_override and wav_path is None:
            continue
        resolved = dict(rule)
        resolved["apply_anchor_override"] = bool(want_override and wav_path is not None)
        if wav_path is not None:
            resolved["prompt_wav_path"] = str(wav_path)
            resolved["prompt_wav_sha256"] = _file_sha256_cached(wav_path)
        return resolved
    return None


def _build_split_brand_regexes(rules: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None) -> list[re.Pattern[str]]:
    pats: list[re.Pattern[str]] = []
    eff_rules = get_brand_anchor_rules() if rules is None else rules
    for r in eff_rules:
        raw_split = str(r.get("split_brand_regex") or "").strip()
        if raw_split:
            try:
                pats.append(re.compile(raw_split))
            except re.error:
                pass
    for p in brand_rules.get_brand_honorific_patterns():
        pats.append(p)
    return pats


def split_clause_before_brand(
    text: str,
    tts_text_str: str,
    *,
    lang: str | None = None,
    rules: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None,
    min_prefix_chars: int = 4,
) -> list[tuple[str, str]] | None:
    """Split a Chinese clause right before a mid-sentence brand mention preceded by `，` or `：`.

    This turns mid-sentence occurrences like `"门诊里经常有老烟民纳闷：Dr.咩，我明明..."`
    into `["门诊里经常有老烟民纳闷：", "Dr.咩，我明明..."]`, ensuring the brand starts
    at the head of a fresh short utterance tied directly to the In-Context brand anchor.
    Preserves exact 1:1 alignment between `text` and `tts_text_str`.
    """
    eff_rules = get_brand_anchor_rules() if rules is None else tuple(rules)
    if not eff_rules:
        return None
    if not any(_lang_matches(r, lang) for r in eff_rules):
        return None
    t_str = str(text or "")
    ts_str = str(tts_text_str or t_str)
    if not t_str or len(t_str) < min_prefix_chars + 2:
        return None
    brand_pats = _build_split_brand_regexes(eff_rules)
    if not brand_pats:
        return None

    # Only handle unannotated-equal or cleanly mappable boundaries between text and tts_text_str.
    # Find punctuation delimiters (`，`, `：`, `；`) followed by optional spaces and a brand token.
    punct_re = re.compile(r"[，：；,:;]\s*")
    split_pos_plain: int | None = None
    for pm in punct_re.finditer(t_str):
        after = pm.end()
        if after < min_prefix_chars:
            continue
        tail = t_str[after:]
        if any(bp.match(tail) for bp in brand_pats):
            # Avoid splitting if the prefix itself is just an exclamation/greeting < min_prefix_chars
            prefix_clean = re.sub(r"\s+", "", t_str[: pm.start()])
            if len(prefix_clean) >= min_prefix_chars:
                split_pos_plain = after
                break
    if split_pos_plain is None:
        return None

    left_plain = t_str[:split_pos_plain].strip()
    right_plain = t_str[split_pos_plain:].strip()
    if not left_plain or not right_plain:
        return None

    # Map `split_pos_plain` cleanly into `ts_str` (skipping `<word|PINYIN>` markup expansions).
    if ts_str == t_str:
        left_tts, right_tts = left_plain, right_plain
    else:
        ann_re = re.compile(r"<([^<>|]+)\|[^<>|]+>")
        p_idx = 0
        t_idx = 0
        mapped_pos: int | None = None
        while t_idx < len(ts_str) and p_idx < split_pos_plain:
            m = ann_re.match(ts_str, t_idx)
            if m:
                word = m.group(1)
                if t_str[p_idx : p_idx + len(word)] != word:
                    return None
                p_idx += len(word)
                t_idx = m.end()
            else:
                if ts_str[t_idx] != t_str[p_idx]:
                    return None
                p_idx += 1
                t_idx += 1
        if p_idx == split_pos_plain:
            mapped_pos = t_idx
        if mapped_pos is None:
            return None
        left_tts = ts_str[:mapped_pos].strip()
        right_tts = ts_str[mapped_pos:].strip()
        if not left_tts or not right_tts:
            return None

    # Recurse once on the right part in case a second brand mention exists later in the same beat.
    sub_right = split_clause_before_brand(
        right_plain,
        right_tts,
        lang=lang,
        rules=eff_rules,
        min_prefix_chars=min_prefix_chars,
    )
    if sub_right:
        return [(left_plain, left_tts), *sub_right]
    return [(left_plain, left_tts), (right_plain, right_tts)]


def yin_f0_track(arr: Any, sr: int) -> tuple[Any, Any]:
    """Lightweight YIN (CMNDF) F0 tracker downsampled to ~16 kHz to avoid octave halving."""
    if np is None or arr is None or int(sr) <= 0:
        return ([], [])
    vec = np.asarray(arr, dtype=np.float64)
    if vec.ndim > 1:
        vec = vec.mean(axis=-1)
    vec = vec.reshape(-1)
    try:
        import opl_audio_dsp_rs as _dsp_rs  # type: ignore[import-not-found]
        if hasattr(_dsp_rs, "yin_f0_track_rs"):
            return _dsp_rs.yin_f0_track_rs(vec.astype(np.float32, copy=False), int(sr))
    except Exception:
        pass
    step = max(1, int(sr) // 16000)
    a = vec[::step]
    srf = float(sr) / float(step)
    win = max(64, int(round(0.028 * srf)))
    hop = max(32, int(round(0.008 * srf)))
    min_lag = max(2, int(srf / 460.0))
    max_lag = min(win - 2, int(srf / 90.0))
    n = (a.size - win - max_lag) // hop + 1
    if n <= 4 or max_lag <= min_lag:
        return (np.zeros(0), np.zeros(0))
    times = (np.arange(n) * hop + win * 0.5) / srf
    rms = np.array([math.sqrt(float(np.mean(a[i * hop : i * hop + win] ** 2))) for i in range(n)])
    thr = max(0.008, float(np.percentile(rms, 85)) * 0.18)
    f0s = np.full(n, np.nan, dtype=np.float64)
    taus = np.arange(1, max_lag + 1)
    for i in range(n):
        if rms[i] < thr:
            continue
        s = i * hop
        x0 = a[s : s + win]
        df = np.empty(max_lag + 1, dtype=np.float64)
        df[0] = 0.0
        for tau in range(1, max_lag + 1):
            d = x0 - a[s + tau : s + tau + win]
            df[tau] = float(np.dot(d, d))
        csum = np.cumsum(df[1:])
        cmndf = np.ones(max_lag + 1, dtype=np.float64)
        safe = csum > 1e-12
        cmndf[1:][safe] = df[1:][safe] * taus[safe] / csum[safe]
        tau_hit = -1
        for tau in range(min_lag, max_lag):
            if cmndf[tau] < 0.20:
                while tau + 1 < max_lag and cmndf[tau + 1] < cmndf[tau]:
                    tau += 1
                tau_hit = tau
                break
        if tau_hit < 0:
            pk = int(np.argmin(cmndf[min_lag:max_lag])) + min_lag
            if cmndf[pk] < 0.35:
                tau_hit = pk
        if tau_hit > 0:
            lag = float(tau_hit)
            if 1 < tau_hit < max_lag:
                ym, y0, yp = cmndf[tau_hit - 1], cmndf[tau_hit], cmndf[tau_hit + 1]
                den = ym - 2.0 * y0 + yp
                if abs(den) > 1e-12:
                    lag += 0.5 * (ym - yp) / den
            f0 = srf / lag
            if 90.0 <= f0 <= 460.0:
                f0s[i] = f0
    return (times, f0s)


def _get_whisper_model(model_name: str = "small") -> Any | None:
    with _WHISPER_LOCK:
        if model_name in _WHISPER_MODELS:
            return _WHISPER_MODELS[model_name]
        try:
            import whisper  # type: ignore
        except Exception:
            return None
        mod = whisper.load_model(model_name)
        _WHISPER_MODELS[model_name] = mod
        return mod


def _default_transcribe(
    wav_path: Path,
    model_name: str = "small",
    *,
    initial_prompt: str | None = None,
) -> dict[str, Any] | None:
    mod = _get_whisper_model(model_name)
    if mod is None:
        return None
    kw: dict[str, Any] = {"language": "zh", "word_timestamps": True, "fp16": False}
    if initial_prompt:
        kw["initial_prompt"] = initial_prompt
    return mod.transcribe(str(wav_path), **kw)


def _locate_brand_word_spans(
    words: list[dict[str, Any]],
    rule: dict[str, Any],
) -> tuple[float | None, tuple[float, float] | None]:
    """Locate `(doctor_dur_sec, (brand_syl_start, brand_syl_end))` from Whisper word timestamps."""
    brand_tok_re = re.compile(
        str(rule.get("brand_token_regex") or r"(?i)^(?:me+|mie|mia|咩|咪|米)[，,。!！?？]*$")
    )
    doc_part_re = re.compile(r"(?i)^(?:dr\.?|doctor|doc\.?|do|ctor|d|oc|tor|ok|ter)$")

    cleaned = [
        {
            "word": str(w.get("word") or "").strip(),
            "start": float(w.get("start") or 0.0),
            "end": float(w.get("end") or 0.0),
        }
        for w in words
        if isinstance(w, dict) and str(w.get("word") or "").strip()
    ]
    if not cleaned:
        return (None, None)

    syl_idx: int | None = None
    syl_span: tuple[float, float] | None = None
    for idx, tok in enumerate(cleaned):
        wt = tok["word"]
        if brand_tok_re.match(wt):
            syl_idx = idx
            syl_span = (tok["start"], tok["end"])
            break
        # Handle Whisper splitting `Me` into `M` + `ee` / `mi` + `e`
        if idx + 1 < len(cleaned):
            pair = wt + cleaned[idx + 1]["word"]
            if brand_tok_re.match(pair):
                syl_idx = idx
                syl_span = (tok["start"], cleaned[idx + 1]["end"])
                break

    # Fallback: match `expected_asr_regex` against concatenated word stream so glued tokens
    # like `Dr.Me`, `Me咱`, or `M`+`e,` still resolve exact Whisper timestamps.
    if syl_idx is None:
        raw_exp = str(rule.get("expected_asr_regex") or r"(?i)(?:dr\.?|doctor|doc\.?)\s*[-·]?\s*(?:mie|咩|me(?![a-z]))")
        spans_char: list[tuple[int, int, int]] = []
        joined = ""
        for idx, tok in enumerate(cleaned):
            s0 = len(joined)
            joined += tok["word"]
            spans_char.append((s0, len(joined), idx))
        m_j = re.search(raw_exp, joined)
        if m_j:
            m_tail = re.search(r"(?i)(?:me+|mie|mia|咩|咪|米)", m_j.group(0))
            t_c0 = m_j.start() + (m_tail.start() if m_tail else 0)
            t_c1 = m_j.start() + (m_tail.end() if m_tail else len(m_j.group(0)))
            hit_idxs = [idx for s0, s1, idx in spans_char if s1 > t_c0 and s0 < t_c1]
            if hit_idxs:
                syl_idx = hit_idxs[0]
                syl_span = (cleaned[hit_idxs[0]]["start"], cleaned[hit_idxs[-1]]["end"])

    if syl_idx is None:
        return (None, None)

    # Walk backward from syl_idx (up to 4 sub-tokens) to bound the preceding `Dr./Doctor` span.
    doc_start: float | None = None
    doc_end: float | None = None
    for back in range(syl_idx - 1, max(-1, syl_idx - 5), -1):
        w_b = cleaned[back]["word"]
        if doc_part_re.match(w_b) or re.search(r"(?i)dr\.?|doc", w_b):
            doc_start = cleaned[back]["start"]
            if doc_end is None:
                doc_end = cleaned[back]["end"]
        elif doc_start is not None:
            break
    doc_dur = round(max(0.0, doc_end - doc_start), 3) if (doc_start is not None and doc_end is not None) else None
    return (doc_dur, syl_span)


def evaluate_brand_take(
    wav_path: Path,
    rule: dict[str, Any],
    *,
    transcribe_fn: Callable[[Path], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Verify a synthesized take containing a brand token via ASR purity + YIN Tone-1 pitch gates."""
    if not wav_path.is_file():
        return {"passed": False, "asr_ok": False, "score": -999.0, "reason": "missing_wav"}

    model_name = str(rule.get("whisper_model") or "small")
    init_prompt = str(rule.get("whisper_initial_prompt") or "").strip() or None
    wr = (
        transcribe_fn(wav_path)
        if transcribe_fn is not None
        else _default_transcribe(wav_path, model_name=model_name, initial_prompt=init_prompt)
    )
    if wr is None:
        return {
            "passed": True,
            "skipped": True,
            "asr_ok": True,
            "score": 0.0,
            "reason": "skipped_no_whisper",
        }

    asr_text = str(wr.get("text") or "").strip()
    segs = list(wr.get("segments") or [])
    words: list[dict[str, Any]] = []
    for seg in segs[:2]:
        if isinstance(seg, dict) and isinstance(seg.get("words"), list):
            words.extend(seg["words"])

    expected_re = re.compile(
        str(rule.get("expected_asr_regex") or r"(?i)(?:dr\.?|doctor|doc\.?)\s*[-·]?\s*(?:mie|咩|me(?![a-z]))")
    )
    max_doc_dur = float(rule.get("max_doctor_dur_sec", 0.45))
    min_delta_st = float(rule.get("min_delta_st", 0.0))
    min_slope_st = float(rule.get("min_slope_st", -1.2))

    asr_match = bool(expected_re.search(asr_text))
    doc_dur, syl_span = _locate_brand_word_spans(words, rule)
    dur_ok = (doc_dur is None) or (doc_dur <= max_doc_dur)
    asr_ok = asr_match and dur_ok

    sent_f0_hz: float | None = None
    syl_f0_hz: float | None = None
    delta_st: float | None = None
    slope_st: float | None = None
    pitch_ok = False
    reasons: list[str] = []
    if not asr_match:
        reasons.append(f"asr_mismatch:{asr_text[:28]}")
    if not dur_ok:
        reasons.append(f"doctor_dur={doc_dur}s>{max_doc_dur}s")
    if syl_span is None:
        reasons.append("brand_token_ts_missing")

    if np is not None and sf is not None and syl_span is not None:
        arr, sr = sf.read(str(wav_path), dtype="float64")
        if arr.ndim > 1:
            arr = arr.mean(axis=-1)
        times, f0s = yin_f0_track(arr, int(sr))
        valid = f0s[np.isfinite(f0s)]
        if valid.size >= 6:
            sent_f0_hz = round(float(np.median(valid)), 1)
            t0 = max(0.0, syl_span[0] - 0.02)
            t1 = syl_span[1] + 0.04
            mask = (times >= t0) & (times <= t1) & np.isfinite(f0s)
            vf = f0s[mask]
            if vf.size >= 3:
                syl_f0_hz = round(float(np.median(vf)), 1)
                delta_st = round(12.0 * math.log2(float(np.median(vf)) / float(np.median(valid))), 2)
                third = max(1, vf.size // 3)
                head_f0 = float(np.median(vf[:third]))
                tail_f0 = float(np.median(vf[-third:]))
                slope_st = round(12.0 * math.log2(tail_f0 / head_f0), 2) if (head_f0 > 0 and tail_f0 > 0) else 0.0
                pitch_ok = (delta_st >= min_delta_st) and (slope_st >= min_slope_st)
                if delta_st < min_delta_st:
                    reasons.append(f"tone1_sunken:{delta_st:+.2f}st<{min_delta_st:+.2f}st")
                if slope_st < min_slope_st:
                    reasons.append(f"tone1_falling:{slope_st:+.2f}st<{min_slope_st:+.2f}st")
            else:
                reasons.append("brand_syl_unvoiced")
        else:
            reasons.append("sentence_unvoiced")

    passed = asr_ok and pitch_ok
    if delta_st is not None and slope_st is not None:
        raw_score = float(delta_st) + 0.25 * min(float(slope_st), 2.0)
    else:
        raw_score = -20.0
    score = raw_score if passed else (raw_score - (30.0 if asr_ok else 80.0))
    return {
        "passed": passed,
        "asr_ok": asr_ok,
        "pitch_ok": pitch_ok,
        "asr_text": asr_text[:60],
        "doctor_dur_s": doc_dur,
        "brand_span": list(syl_span) if syl_span else None,
        "sent_f0_hz": sent_f0_hz,
        "mie_f0_hz": syl_f0_hz,
        "delta_st": delta_st,
        "slope_st": slope_st,
        "score": round(score, 3),
        "reason": "ok" if passed else ";".join(reasons) or "failed",
    }
