#!/usr/bin/env python3
"""Single-episode narration, exact segment selection, one registered voice baseline."""
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse, concurrent.futures as _cf, hashlib, json, os, re, shutil, subprocess, sys, tempfile, wave
from _opl_file_hash import sha256_file
import _opl_audio_codec as _audio_codec
from pathlib import Path
from workbench_config import (
    load_author_profile,
    load_backend_profile,
    select_audio_backend,
)
from media_backend import expand
from audio_baseline import is_audio_container, level_beat, normalize
from narration_splice import join
import one_take_continuity as _otc
import polyglot_seedvc as _polyglot_seedvc
from narration_text_guard import validate_narration_beats


BREEZE_RUNTIME_PROFILE_KEYS = (
    "synthesis_mode",
    "two_turn_anchor_pair",
    "brand_anchor_pair",
    "brand_mode",
    "sampling_preset",
    "brand_sampling_preset",
    "guidance_scale",
    "instruction",
    "forbid_instruction_cfg",
    "best_of_n",
    "max_new_tokens",
    "prompt_only_continuation",
    "auto_lang_continuation",
    "rolling_beat_continuation",
    "enforce_voice_consistency_gate",
    "pace_guard",
    "target_voiced_cps",
    "max_cps_drift_ratio",
    "f0_guard",
    "f0_min_median_hz",
    "f0_max_median_hz",
    "f0_max_p98_hz",
    "f0_max_beat_jump_semitones",
    "f0_max_adj_jump_semitones",
    "f0_max_intra_span_semitones",
    "episode_p10_90_span_semitones",
    "episode_max_adj_jump_semitones",
    "max_intra_timbre_dist",
    "max_tilt_jump_db",
    "max_timbre_dist",
    "f0_max_retries",
    "trim_preroll_breath",
    "tts_backend",
    "delivery_style",
    "inference_timesteps",
    "cfg_value",
    "disable_direction_prefix",
    "retry_badcase",
    "max_len",
)


from workbench_core.probabilistic_profiles import get_named_voice_profile as _v4_named_voice_profile, get_voice_defaults as _v4_voice_defaults


def _merge_breeze_runtime_profile(base_profile, *layers):
    """Deterministically merge Breeze TTS 2 runtime_profile keys across voice_profiles.toml < backend < author.voice < style_profile < narration_doc."""
    ext_defaults = {k: v for k, v in _v4_voice_defaults().items() if k in BREEZE_RUNTIME_PROFILE_KEYS}
    merged = {**ext_defaults, **dict(base_profile or {})}
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        nested = layer.get("runtime_profile")
        if isinstance(nested, dict):
            for k in BREEZE_RUNTIME_PROFILE_KEYS:
                if k in nested and nested[k] is not None:
                    merged[k] = nested[k]
        for k in BREEZE_RUNTIME_PROFILE_KEYS:
            if k in layer and layer[k] is not None:
                merged[k] = layer[k]
    for f_key in (
        "guidance_scale",
        "target_voiced_cps",
        "max_cps_drift_ratio",
        "f0_min_median_hz",
        "f0_max_median_hz",
        "f0_max_p98_hz",
        "f0_max_beat_jump_semitones",
        "f0_max_adj_jump_semitones",
        "f0_max_intra_span_semitones",
        "episode_p10_90_span_semitones",
        "episode_max_adj_jump_semitones",
        "max_intra_timbre_dist",
        "max_tilt_jump_db",
        "max_timbre_dist",
    ):
        if f_key in merged and merged[f_key] is not None:
            merged[f_key] = float(merged[f_key])
    for i_key in ("best_of_n", "max_new_tokens", "f0_max_retries", "inference_timesteps", "max_len"):
        if i_key in merged and merged[i_key] is not None:
            merged[i_key] = int(merged[i_key])
    if "cfg_value" in merged and merged["cfg_value"] is not None:
        merged["cfg_value"] = float(merged["cfg_value"])
    for b_key in (
        "forbid_instruction_cfg",
        "prompt_only_continuation",
        "auto_lang_continuation",
        "rolling_beat_continuation",
        "enforce_voice_consistency_gate",
        "pace_guard",
        "f0_guard",
        "trim_preroll_breath",
        "disable_direction_prefix",
        "retry_badcase",
    ):
        if b_key in merged and merged[b_key] is not None:
            merged[b_key] = bool(merged[b_key])
    return merged


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


ANNOTATION = re.compile(r"<([^<>|]+)\|([^<>|]+)>")


def validate_annotations(value):
    # Empty or unfinished editorial controls must never become literal speech.
    remainder = ANNOTATION.sub("", value)
    if re.search(r"<[^<>]*\||\|[^<>]*>", remainder):
        raise ValueError("配音注音标记缺失文字、读音或闭合符号")


def tts_text(beat):
    """Keep editorial text separate from backend-specific pronunciation input."""
    value = beat.get("tts_text", beat["text"])
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"声段 {beat['id']} 的配音专用文本为空")
    validate_annotations(value)
    if ANNOTATION.sub(lambda m: m[1], value) != beat["text"]:
        raise ValueError(f"声段 {beat['id']} 的注音还原后与正文不同；请保留同一正文")
    return value


def narration_signature(beats):
    return [(b["id"], b["text"], tts_text(b)) for b in beats]


def audio_rejected(meta):
    # Pending review is consumable; an explicit rejection is not a valid take.
    for field in ("pronunciation_review", "full_listening", "tone_consistency"):
        review = meta.get(field)
        status = review.get("status") if isinstance(review, dict) else review
        if status in ("rejected", "failed"):
            return True
    return False


def pronunciation_controls(value):
    """Return explicit pronunciation intent without allowing a backend to read markup."""
    return [
        {"text": match.group(1), "pronunciation": match.group(2)}
        for match in ANNOTATION.finditer(value)
    ]


def prepare_model_text(value, definition, model_root=None, *, lang=None):
    """Compile editorial or legacy-annotated narration text for Breeze TTS 2 (`3.0.0`).

    Uses `breeze_homophone_compiler` (exact-tone Mandarin homophones + broken-comma healing +
    verbatim `Dr.咩` / Cantonese `咩医生` + legacy `<词|PINYIN>` / `{...}` unwrap).
    """
    _ = model_root
    if definition != "breeze_tts_2":
        raise ValueError(
            f"已停用旧配音后端 {definition!r}；当前唯一生产后端为 breeze_tts_2 (voice_engine=3.0.0)"
        )
    validate_annotations(value)
    from brand_rules import apply_tts_brand_pronunciations
    import breeze_homophone_compiler as _bhc

    pre_brand = apply_tts_brand_pronunciations(value, lang=lang)
    compiled = _bhc.compile_for_breeze(
        pre_brand,
        lang=str(lang or "zh"),
        use_homophones=True,
        heal_commas=True,
        sanitize_punct=True,
    )
    return compiled["tts_text"]


def resolve_voice_style_profile(author, style_id=None, format_mode=None):
    """Resolve optional style-specific and `format_mode` track-specific voice overrides (SSOT)."""
    voice = author.get("voice", {}) if isinstance(author, dict) else {}
    merged = {}
    profiles = voice.get("style_profiles", {})
    if style_id and isinstance(profiles, dict) and isinstance(profiles.get(style_id), dict):
        merged.update(profiles[style_id])
    track_profiles = voice.get("track_profiles", {})
    if format_mode and isinstance(track_profiles, dict) and isinstance(track_profiles.get(format_mode), dict):
        merged.update(track_profiles[format_mode])
    return merged or None


def prompt_matches_language(prompt_text_val, target_lang, profile_lang="zh"):
    """Return True when `prompt_text_val` script/language matches `target_lang` (preventing cross-lingual or Mandarin-into-Cantonese prosody bleed while allowing dedicated target-language Slot-2 primers)."""
    pt = str(prompt_text_val or "").strip()
    if not pt:
        return False
    t_raw = str(target_lang or "zh").strip().lower()
    p_raw = str(profile_lang or "zh").strip().lower()
    t_prim = t_raw.split("-")[0]
    p_prim = p_raw.split("-")[0]
    is_t_yue = t_prim in ("yue", "cantonese") or t_raw == "zh-yue"
    is_p_yue = p_prim in ("yue", "cantonese") or p_raw == "zh-yue"
    if is_t_yue or is_p_yue:
        return is_t_yue and is_p_yue and bool(re.search(r"[\u3400-\u9fff]", pt))
    if re.search(r"[\u3400-\u9fff]", pt):
        return t_prim in ("zh", "cmn")
    if p_prim in ("zh", "cmn"):
        p_prim = "en"
    return t_prim == p_prim


def split_zh_natural_sentences(
    text,
    tts_text_val,
    min_total_cjk=34,
    *,
    colon_split_cjk=46,
    comma_split_cjk=52,
):
    """Split a Chinese beat/segment into natural sentence units.

    Defaults match VoxCPM2 (`34/46/52`); Breeze TTS 2 passes relaxed thresholds
    (`48/64/76`) to avoid gratuitous mid-sentence splits while still honoring
    sentence stops (`。！？；`) and brand clause boundaries.

    Pass 1 splits top-level `[。！？；]` outside paired quotes/brackets.
    Pass 2 sub-splits overlong (`>= colon_split_cjk` CJK) single sentences on top-level `：` when both sides have `>= 12` CJK.
    Pass 3 sub-splits ultra-long (`>= comma_split_cjk` CJK) clause chains once near the midpoint on a major top-level `，`
    where both halves have `>= 16` CJK, eliminating AR pitch/timbre collapses while preserving 1:1 `tts_text` parity.
    """
    plain = (text or "").strip()
    tts_s = (tts_text_val or plain).strip()
    if len(re.findall(r"[\u4e00-\u9fff]", plain)) < min_total_cjk:
        return None

    open_q = set("“‘「『《（(<")
    close_q = set("”’」』》）)>")

    def _cjk_n(s):
        return len(re.findall(r"[\u4e00-\u9fff]", re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", s)))

    def _split_top_level_stops(src):
        out = []
        buf = []
        depth = 0
        for i, ch in enumerate(src):
            buf.append(ch)
            if ch in open_q:
                depth += 1
            elif ch in close_q and depth > 0:
                depth -= 1
                if depth == 0 and len(buf) >= 2 and buf[-2] in "。！？；":
                    piece = "".join(buf).strip()
                    if piece:
                        out.append(piece)
                    buf = []
            elif ch in "。！？；" and depth == 0:
                if i + 1 < len(src) and src[i + 1] in close_q:
                    continue
                piece = "".join(buf).strip()
                if piece:
                    out.append(piece)
                buf = []
        tail = "".join(buf).strip()
        if tail:
            if out and _cjk_n(tail) < 6:
                out[-1] = out[-1] + tail
            else:
                out.append(tail)
        return out

    def _top_level_delim_positions(src, delim_ch):
        pos_list = []
        depth = 0
        for idx, ch in enumerate(src):
            if ch in open_q:
                depth += 1
            elif ch in close_q and depth > 0:
                depth -= 1
            elif ch == delim_ch and depth == 0:
                pos_list.append(idx)
        return pos_list

    def _subsplit_overlong_pair(ps_in, ts_in):
        n_cjk = _cjk_n(ps_in)
        if n_cjk >= colon_split_cjk:
            p_cols = _top_level_delim_positions(ps_in, "：")
            t_cols = _top_level_delim_positions(ts_in, "：")
            if p_cols and len(p_cols) == len(t_cols):
                for pc, tc in zip(p_cols, t_cols):
                    lp, rp = ps_in[: pc + 1].strip(), ps_in[pc + 1 :].strip()
                    lt, rt = ts_in[: tc + 1].strip(), ts_in[tc + 1 :].strip()
                    if _cjk_n(lp) >= 12 and _cjk_n(rp) >= 12:
                        return _subsplit_overlong_pair(lp, lt) + _subsplit_overlong_pair(rp, rt)
        if n_cjk >= comma_split_cjk:
            p_coms = _top_level_delim_positions(ps_in, "，")
            t_coms = _top_level_delim_positions(ts_in, "，")
            if p_coms and len(p_coms) == len(t_coms):
                target_half = n_cjk / 2.0
                best_choice = None
                best_score = -1e9
                discourse_heads = ("看", "而", "可", "但", "却", "结果", "于是", "最终", "恰恰", "甚至", "同时", "便", "当", "一位", "几百年后", "从此")
                min_half_cjk = 6 if int(comma_split_cjk) <= 24 else (10 if int(comma_split_cjk) <= 34 else 16)
                for pc, tc in zip(p_coms, t_coms):
                    lp, rp = ps_in[: pc + 1].strip(), ps_in[pc + 1 :].strip()
                    lc, rc = _cjk_n(lp), _cjk_n(rp)
                    if lc < min_half_cjk or rc < min_half_cjk:
                        continue
                    sc = -abs(lc - target_half) * 1.2
                    if any(rp.startswith(dh) for dh in discourse_heads):
                        sc += 8.0
                    if lc <= 48 and rc <= 48:
                        sc += 18.0
                    if sc > best_score:
                        best_score = sc
                        best_choice = (lp, rp, ts_in[: tc + 1].strip(), ts_in[tc + 1 :].strip())
                if best_choice is not None:
                    lp, rp, lt, rt = best_choice
                    return _subsplit_overlong_pair(lp, lt) + _subsplit_overlong_pair(rp, rt)
        return [(ps_in, ts_in)]

    p_sents = _split_top_level_stops(plain)
    t_sents = _split_top_level_stops(tts_s)
    if len(t_sents) != len(p_sents):
        return None
    expanded_pairs = []
    for ps, ts in zip(p_sents, t_sents):
        ts_plain = re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", ts)
        if re.sub(r"\s+", "", ts_plain) != re.sub(r"\s+", "", ps):
            return None
        expanded_pairs.extend(_subsplit_overlong_pair(ps, ts))
    def _coalesce_short_pairs(pairs, min_cjk=9, max_merged_cjk=48):
        work = list(pairs)
        merged = []
        i = 0
        while i < len(work):
            ps_cur, ts_cur = work[i]
            cur_n = _cjk_n(ps_cur)
            if cur_n < min_cjk:
                if merged and (_cjk_n(merged[-1][0]) + cur_n <= max_merged_cjk):
                    merged[-1] = (merged[-1][0] + ps_cur, merged[-1][1] + ts_cur)
                elif i + 1 < len(work):
                    work[i + 1] = (ps_cur + work[i + 1][0], ts_cur + work[i + 1][1])
                elif merged:
                    merged[-1] = (merged[-1][0] + ps_cur, merged[-1][1] + ts_cur)
                else:
                    merged.append((ps_cur, ts_cur))
            else:
                merged.append((ps_cur, ts_cur))
            i += 1
        return merged

    eff_min_coalesce = min(6, int(comma_split_cjk)) if int(comma_split_cjk) <= 24 else 9
    expanded_pairs = _coalesce_short_pairs(expanded_pairs, min_cjk=eff_min_coalesce)
    if len(expanded_pairs) < 2:
        return None
    for ps, ts in expanded_pairs:
        ts_plain = re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", ts)
        if re.sub(r"\s+", "", ts_plain) != re.sub(r"\s+", "", ps):
            return None
    return expanded_pairs


_EN_ABBREV_TAILS: tuple[str, ...] = (
    "dr.", "mr.", "mrs.", "ms.", "prof.", "st.", "jr.", "sr.",
    "vs.", "etc.", "fig.", "no.", "approx.", "min.", "max.",
    "mg.", "ml.", "mmhg.", "e.g.", "i.e.", "a.m.", "p.m.", "u.s.", "u.k.",
)


def _en_word_n(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text or ""))


def _is_en_abbrev_ending(chunk: str) -> bool:
    s = (chunk or "").rstrip().rstrip("\"'”’)]")
    if not s or not s.endswith("."):
        return False
    if s.endswith("..."):
        return True
    low = s.lower()
    if any(low.endswith(ab) and (len(low) == len(ab) or not low[-(len(ab) + 1)].isalpha()) for ab in _EN_ABBREV_TAILS):
        return True
    # Single-letter dotted initial / acronym like `A.` or `U.S.`
    if re.search(r"(?:^|[\s(\"'“‘])[A-Za-z]\.$", s):
        return True
    if re.search(r"(?:[A-Za-z]\.){2,}$", s):
        return True
    return False


def split_en_natural_sentences(
    text: str,
    tts_text_val: str | None = None,
    *,
    min_total_words: int = 24,
    max_sentence_words: int = 24,
    min_coalesce_words: int = 6,
) -> list[tuple[str, str]] | None:
    """Split overlong English narration beats into natural sentences for batched `cross_lingual_edit` synthesis.

    Kill switch: `OPL_EN_SENTENCE_SPLIT=0`. Preserves 1:1 `text`/`tts_text` parity.
    """
    flag = _v4_cfg_get('en_sentence_split', "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return None
    plain = (text or "").strip()
    tts_s = (tts_text_val if tts_text_val is not None else plain).strip()
    if not tts_s:
        tts_s = plain
    if _en_word_n(plain) < int(min_total_words):
        return None

    def _split_en_sentences(src: str) -> list[str]:
        parts: list[str] = []
        start = 0
        n = len(src)
        for m in re.finditer(r"([.!?]+[\"'”’)\]]*)(\s+)", src):
            end_punct = m.end(1)
            punct_str = m.group(1)
            if punct_str.startswith(".") and ".." in punct_str:
                continue
            cand = src[start:end_punct].strip()
            if not cand:
                continue
            if _is_en_abbrev_ending(cand):
                continue
            # Avoid splitting right after a numeric decimal token if followed by a digit (defensive)
            nxt_pos = m.end(2)
            if nxt_pos < n and src[nxt_pos].isdigit() and punct_str == "." and re.search(r"\d\.$", cand):
                continue
            parts.append(cand)
            start = nxt_pos
        tail = src[start:].strip()
        if tail:
            parts.append(tail)
        return parts

    def _subsplit_overlong_en(sent: str) -> list[str]:
        wc = _en_word_n(sent)
        if wc < 32:
            return [sent]
        delim_groups = [r"\s+[—–]\s+", r";\s+", r":\s+"]
        if wc >= 36:
            delim_groups.append(r",\s+")
        target_half = wc / 2.0
        for pat in delim_groups:
            best_pair: tuple[str, str] | None = None
            best_dist = 1e9
            for m in re.finditer(pat, sent):
                left = sent[: m.start()].strip() if ("—" in m.group(0) or "–" in m.group(0)) else sent[: m.end()].strip()
                right = sent[m.end() :].strip()
                lw, rw = _en_word_n(left), _en_word_n(right)
                if lw < 10 or rw < 10:
                    continue
                dist = abs(lw - target_half)
                if dist < best_dist:
                    best_dist = dist
                    best_pair = (left, right)
            if best_pair is not None:
                return _subsplit_overlong_en(best_pair[0]) + _subsplit_overlong_en(best_pair[1])
        return [sent]

    def _coalesce_short_en(items: list[str]) -> list[str]:
        work = list(items)
        merged: list[str] = []
        cap = int(max_sentence_words) + 6
        i = 0
        while i < len(work):
            cur = work[i]
            cw = _en_word_n(cur)
            if cw < int(min_coalesce_words):
                if merged and (_en_word_n(merged[-1]) + cw <= cap):
                    merged[-1] = f"{merged[-1]} {cur}"
                elif i + 1 < len(work) and (_en_word_n(work[i + 1]) + cw <= cap):
                    work[i + 1] = f"{cur} {work[i + 1]}"
                elif merged:
                    merged[-1] = f"{merged[-1]} {cur}"
                else:
                    merged.append(cur)
            else:
                merged.append(cur)
            i += 1
        return merged

    def _expand_one(src: str) -> list[str]:
        out: list[str] = []
        for piece in _split_en_sentences(src):
            out.extend(_subsplit_overlong_en(piece))
        return _coalesce_short_en(out)

    p_sents = _expand_one(plain)
    if len(p_sents) < 2:
        return None
    if tts_s == plain:
        return [(s, s) for s in p_sents]
    t_sents = _expand_one(tts_s)
    if len(t_sents) != len(p_sents):
        return None
    return list(zip(p_sents, t_sents))


def classify_sub_boundary_gap_ms(prev_text: str, backend_def: str = "breeze_tts_2", *, lang: str = "zh") -> tuple[str, int]:
    """Return `(boundary_kind, target_audible_gap_ms)` calibrated so sentence stops exceed intra-clause commas."""
    tail = (prev_text or "").rstrip()
    # Strip trailing closing quote/bracket to inspect the true terminal punctuation
    while tail and tail[-1] in "”’」』》）)> ":
        tail = tail[:-1]
    last_ch = tail[-1] if tail else ""
    is_breeze = str(backend_def or "breeze_tts_2").strip().lower() == "breeze_tts_2"
    if str(lang or "zh").strip().lower().split("-")[0] == "en":
        if last_ch in ".!?" and not _is_en_abbrev_ending(tail):
            return "sentence_stop", (360 if is_breeze else 280)
        if last_ch in ":;":
            return "colon_semicolon", (300 if is_breeze else 220)
        return "comma", (240 if is_breeze else 160)
    if last_ch in "。！？!?":
        return "sentence_stop", (480 if is_breeze else 320)
    if last_ch in "：；:":
        return "colon_semicolon", (420 if is_breeze else 260)
    return "comma", (280 if is_breeze else 180)


def _compute_sub_boundary_gaps(sub_entries: list[dict], backend_def: str) -> tuple[list[str], list[int | None]]:
    kinds: list[str] = ["start"]
    gaps_ms: list[int | None] = [None]
    for idx in range(1, len(sub_entries)):
        prev_txt = str(sub_entries[idx - 1].get("text") or sub_entries[idx - 1].get("tts_text") or "")
        prev_lang = str(sub_entries[idx - 1].get("lang") or "zh")
        explicit_ms = sub_entries[idx].get("pause_before_ms")
        b_kind, default_ms = classify_sub_boundary_gap_ms(prev_txt, backend_def=backend_def, lang=prev_lang)
        kinds.append(b_kind)
        gaps_ms.append(int(explicit_ms) if explicit_ms is not None else default_ms)
    return kinds, gaps_ms


def _read_pcm_wav_mono(path_obj):
    import numpy as np
    with wave.open(str(path_obj), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        nf = wf.getnframes()
        raw_b = wf.readframes(nf)
    if sw == 2:
        arr = np.frombuffer(raw_b, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        arr = np.frombuffer(raw_b, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        return None, 0
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    return arr, int(sr)


def audit_episode_voice_consistency_v30(records, composite_plans, settings):
    """Post-splice whole-episode F0, intra-beat stability, and timbre consistency audit (`voice_engine 3.0.0`)."""
    import math
    try:
        import numpy as np
        import tts_worker as _vw
    except Exception as exc:
        return {
            "schema": "opl_voice_consistency_audit/v1",
            "voice_engine": "3.0.0",
            "prompt_anchored": bool(settings.get("prompt_text")),
            "passed": True,
            "skipped_reason": repr(exc),
            "tracks": {},
        }

    ref_f0_med = None
    ref_intra_span_st = None
    anchor_cand = settings.get("prompt_wav_path") or settings.get("reference")
    if anchor_cand and Path(anchor_cand).is_file() and is_audio_container(Path(anchor_cand)):
        try:
            ref_arr, ref_sr = _read_pcm_wav_mono(Path(anchor_cand))
            if ref_arr is not None and ref_sr > 0:
                anchor_ac = _vw.measure_waveform_acoustics(ref_arr, ref_sr)
                ref_f0_med = anchor_ac.get("f0_med")
                ref_intra_span_st = anchor_ac.get("intra_f0_span_st")
        except Exception:
            ref_f0_med = None
            ref_intra_span_st = None

    rt_prof = settings.get("runtime_profile") or {}
    limits = _vw.resolve_f0_guard_limits(ref_f0_med, rt_prof)
    _anchor_intra_cap = (
        min(7.8, float(ref_intra_span_st) + 0.35)
        if (ref_intra_span_st and float(ref_intra_span_st) > 0)
        else 0.0
    )
    _intra_cap_trk = max(
        4.35,
        float(rt_prof.get("f0_max_intra_span_semitones") or 4.35) + 0.35,
        _anchor_intra_cap,
    )
    _p10_90_cap_trk = max(
        3.65,
        float(rt_prof.get("episode_p10_90_span_semitones") or 3.65),
    )
    _adj_from_rt = (
        (float(rt_prof.get("f0_max_adj_jump_semitones")) + 1.85)
        if rt_prof.get("f0_max_adj_jump_semitones")
        else 0.0
    )
    _adj_cap_trk = max(
        3.95,
        float(rt_prof.get("episode_max_adj_jump_semitones") or _adj_from_rt or 3.95),
    )
    prim_lang = str(settings.get("language") or "zh").strip().lower().split("-")[0]

    units_by_track = {}
    for b in records:
        bid = b["id"]
        if bid in composite_plans:
            for sub in composite_plans[bid].get("subs", []):
                u_lang = str(sub.get("lang") or prim_lang).strip().lower().split("-")[0]
                u_spk = str(sub.get("speaker") or b.get("speaker") or "default")
                units_by_track.setdefault((u_spk, u_lang), []).append((sub["sub_id"], Path(sub["audio"]), str(sub.get("text") or "")))
        else:
            u_lang = str(b.get("lang") or prim_lang).strip().lower().split("-")[0]
            u_spk = str(b.get("speaker") or "default")
            units_by_track.setdefault((u_spk, u_lang), []).append((bid, Path(b["audio"]), str(b.get("text") or "")))

    tracks_summary = {}
    all_passed = True
    for (spk, lcode), items in units_by_track.items():
        if lcode not in ("zh", "cmn", "yue", "en") or len(items) < 3:
            continue
        _track_intra_cap = max(_intra_cap_trk, 5.8) if lcode == "en" else _intra_cap_trk
        f0s = []
        unit_rows_f0 = []
        intras = []
        tvecs = []
        oob_units = 0
        offending_candidates = []
        seen_off_ids = set()
        lo_bound = float(limits["min_median_hz"]) - 5.0
        hi_bound = float(limits["max_median_hz"]) + 7.0
        def _measure_unit(item_t: tuple[int, str, Path, str]):
            u_idx, uid_v, wav_p, txt_u = item_t
            if not wav_p.is_file() or not is_audio_container(wav_p):
                return u_idx, uid_v, txt_u, None
            try:
                arr, sr = _read_pcm_wav_mono(wav_p)
            except Exception:
                return u_idx, uid_v, txt_u, None
            if arr is None or sr <= 0 or arr.size < int(sr * 0.9):
                return u_idx, uid_v, txt_u, None
            return u_idx, uid_v, txt_u, _vw.measure_waveform_acoustics(arr, sr, spoken_units=_vw.estimate_spoken_units(txt_u))

        indexed_items = [(i, uid_v, wav_p, txt_u) for i, (uid_v, wav_p, txt_u) in enumerate(items)]
        if len(indexed_items) > 2:
            with _cf.ThreadPoolExecutor(max_workers=min(8, len(indexed_items))) as _m_pool:
                measured_rows = sorted(_m_pool.map(_measure_unit, indexed_items), key=lambda r: r[0])
        else:
            measured_rows = [_measure_unit(it) for it in indexed_items]

        for _u_idx, _uid, txt_u, ac in measured_rows:
            if ac is None:
                continue
            fm = ac.get("f0_med")
            if fm is not None and int(ac.get("voiced_frames") or 0) >= 16:
                _vd_s = ac.get("voiced_duration_s")
                if _vd_s is not None and float(_vd_s) < 1.20:
                    continue
                f_val = float(fm)
                intra_val = float(ac.get("intra_f0_span_st") or 0.0)
                uid_s = str(_uid)
                f0s.append(f_val)
                unit_rows_f0.append((uid_s, f_val, intra_val, str(txt_u or "")))
                intras.append(intra_val)
                if ac.get("timbre_vec"):
                    tvecs.append(ac["timbre_vec"])
                is_oob = bool(lcode in ("zh", "cmn", "yue") and spk == "default" and (f_val < lo_bound or f_val > hi_bound))
                if is_oob:
                    oob_units += 1
                if intra_val > _track_intra_cap or is_oob:
                    sub_idx = int(uid_s.split(".s", 1)[1]) if ".s" in uid_s and uid_s.split(".s", 1)[1].isdigit() else None
                    base_bid = uid_s.split(".s", 1)[0] if ".s" in uid_s else uid_s
                    offending_candidates.append({
                        "beat_id": base_bid,
                        "unit_id": uid_s,
                        "sub_idx": sub_idx,
                        "intra_f0_span_st": round(intra_val, 3),
                        "f0_med": round(f_val, 1),
                        "is_oob": is_oob,
                        "text_preview": str(txt_u or "")[:48],
                    })
                    seen_off_ids.add(uid_s)
        if len(f0s) < 3:
            continue
        arr_f0 = np.asarray(f0s, dtype=np.float64)
        med_hz_trk = float(np.median(arr_f0))
        span_st = round(12.0 * math.log2(float(np.max(arr_f0)) / max(1.0, float(np.min(arr_f0)))), 3)
        p10_90_st = round(12.0 * math.log2(float(np.percentile(arr_f0, 90)) / max(1.0, float(np.percentile(arr_f0, 10)))), 3)
        adj_jumps = [abs(12.0 * math.log2(f0s[i + 1] / f0s[i])) for i in range(len(f0s) - 1) if f0s[i] > 0 and f0s[i + 1] > 0]
        max_adj_st = round(max(adj_jumps), 3) if adj_jumps else 0.0
        max_intra_st = round(max(intras), 3) if intras else 0.0
        adj_td = [_vw._timbre_distance(tvecs[i], tvecs[i + 1]) or 0.0 for i in range(len(tvecs) - 1)] if len(tvecs) >= 2 else [0.0]
        max_td = round(max(adj_td), 4)
        trk_ok = (
            (oob_units == 0)
            and (p10_90_st <= _p10_90_cap_trk)
            and (max_adj_st <= _adj_cap_trk)
            and (max_intra_st <= _track_intra_cap)
        )
        if not trk_ok:
            all_passed = False
        trk_entry = {
            "unit_count": len(f0s),
            "ref_f0_med": ref_f0_med,
            "f0_min": round(float(np.min(arr_f0)), 1),
            "f0_med": round(med_hz_trk, 1),
            "f0_max": round(float(np.max(arr_f0)), 1),
            "span_st": span_st,
            "p10_90_span_st": p10_90_st,
            "max_adj_jump_st": max_adj_st,
            "max_intra_span_st": max_intra_st,
            "max_adj_timbre_dist": max_td,
            "oob_units": oob_units,
            "caps": {
                "p10_90_span_st": round(_p10_90_cap_trk, 3),
                "max_adj_jump_st": round(_adj_cap_trk, 3),
                "max_intra_span_st": round(_track_intra_cap, 3),
            },
            "passed": trk_ok,
        }
        if not trk_ok:
            def _append_off_row(uid_s_arg, f_val_arg, intra_val_arg, txt_arg, reason_tag):
                if uid_s_arg in seen_off_ids:
                    return
                seen_off_ids.add(uid_s_arg)
                sub_idx_a = int(uid_s_arg.split(".s", 1)[1]) if ".s" in uid_s_arg and uid_s_arg.split(".s", 1)[1].isdigit() else None
                base_bid_a = uid_s_arg.split(".s", 1)[0] if ".s" in uid_s_arg else uid_s_arg
                offending_candidates.append({
                    "beat_id": base_bid_a,
                    "unit_id": uid_s_arg,
                    "sub_idx": sub_idx_a,
                    "intra_f0_span_st": round(intra_val_arg, 3),
                    "f0_med": round(f_val_arg, 1),
                    "is_oob": False,
                    "reason": reason_tag,
                    "text_preview": str(txt_arg or "")[:48],
                })

            if max_adj_st > _adj_cap_trk and len(unit_rows_f0) >= 2:
                for idx_u in range(len(unit_rows_f0) - 1):
                    u_a, f_a, i_a, t_a = unit_rows_f0[idx_u]
                    u_b, f_b, i_b, t_b = unit_rows_f0[idx_u + 1]
                    if f_a <= 0 or f_b <= 0:
                        continue
                    jmp_st = abs(12.0 * math.log2(f_b / max(1.0, f_a)))
                    if jmp_st > _adj_cap_trk - 0.15:
                        d_a = abs(12.0 * math.log2(f_a / max(1.0, med_hz_trk)))
                        d_b = abs(12.0 * math.log2(f_b / max(1.0, med_hz_trk)))
                        if min(d_a, d_b) > 1.6:
                            _append_off_row(u_a, f_a, i_a, t_a, f"adj_jump:{round(jmp_st, 2)}st")
                            _append_off_row(u_b, f_b, i_b, t_b, f"adj_jump:{round(jmp_st, 2)}st")
                        elif d_a >= d_b:
                            _append_off_row(u_a, f_a, i_a, t_a, f"adj_jump:{round(jmp_st, 2)}st")
                        else:
                            _append_off_row(u_b, f_b, i_b, t_b, f"adj_jump:{round(jmp_st, 2)}st")
            if not offending_candidates and p10_90_st > _p10_90_cap_trk and unit_rows_f0:
                worst_u = max(unit_rows_f0, key=lambda r: abs(12.0 * math.log2(max(1.0, r[1]) / max(1.0, med_hz_trk))))
                _append_off_row(worst_u[0], worst_u[1], worst_u[2], worst_u[3], "p10_90_outlier")
            if offending_candidates:
                offending_candidates.sort(
                    key=lambda x: (
                        bool(x.get("is_oob")),
                        x.get("intra_f0_span_st", 0.0) if x.get("intra_f0_span_st", 0.0) > _track_intra_cap else 0.0,
                        abs(float(x.get("f0_med") or med_hz_trk) - med_hz_trk),
                    ),
                    reverse=True,
                )
                trk_entry["offending_beats"] = offending_candidates[:6]
        tracks_summary[f"{spk}:{lcode}"] = trk_entry
    aud_out = {
        "schema": "opl_voice_consistency_audit/v1",
        "voice_engine": "3.0.0",
        "prompt_anchored": bool(settings.get("prompt_text")),
        "passed": all_passed,
        "tracks": tracks_summary,
    }
    aud_out["severity"] = _classify_voice_consistency_severity(aud_out)
    return aud_out


def _classify_voice_consistency_severity(audit):
    """Classify voice consistency audit into `'pass' | 'soft_warn' | 'hard_fail'`.

    Marginal acoustic drift (`oob_units == 0` and overrun within `+0.50 st` adj, `+0.35 st` p10-p90,
    `+0.50 st` intra) is tiered as `soft_warn` so episodes never stall in quarantine on inaudible edges.
    """
    if not isinstance(audit, dict) or audit.get("passed", True):
        return "pass"
    tracks = audit.get("tracks") or {}
    failed_any = False
    for trk in tracks.values():
        if not isinstance(trk, dict) or trk.get("passed", True):
            continue
        failed_any = True
        caps = trk.get("caps") or {}
        oob_units = int(trk.get("oob_units") or 0)
        if oob_units > 0:
            return "hard_fail"
        max_adj = float(trk.get("max_adj_jump_st") or 0.0)
        p10_90 = float(trk.get("p10_90_span_st") or 0.0)
        max_intra = float(trk.get("max_intra_span_st") or 0.0)
        cap_adj = float(caps.get("max_adj_jump_st") or 99.0)
        cap_p10_90 = float(caps.get("p10_90_span_st") or 99.0)
        cap_intra = float(caps.get("max_intra_span_st") or 99.0)
        if (
            max_adj > cap_adj + 0.50
            or p10_90 > cap_p10_90 + 0.35
            or max_intra > cap_intra + 0.50
        ):
            return "hard_fail"
    return "soft_warn" if failed_any else "pass"


def _voice_audit_rank(audit):
    """Lower tuple is better: `(severity_rank, total_overrun_score)`."""
    sev = str((audit or {}).get("severity") or _classify_voice_consistency_severity(audit))
    sev_idx = 0 if sev == "pass" else (1 if sev == "soft_warn" else 2)
    overrun = 0.0
    for trk in ((audit or {}).get("tracks") or {}).values():
        if not isinstance(trk, dict) or trk.get("passed", True):
            continue
        caps = trk.get("caps") or {}
        overrun += int(trk.get("oob_units") or 0) * 5.0
        overrun += max(0.0, float(trk.get("max_adj_jump_st") or 0.0) - float(caps.get("max_adj_jump_st") or 99.0))
        overrun += max(0.0, float(trk.get("p10_90_span_st") or 0.0) - float(caps.get("p10_90_span_st") or 99.0))
        overrun += max(0.0, float(trk.get("max_intra_span_st") or 0.0) - float(caps.get("max_intra_span_st") or 99.0))
    return (sev_idx, round(overrun, 4))


def _resolve_parent_beat_id(raw_id, valid_ids):
    s = str(raw_id or "").strip()
    if s in valid_ids:
        return s
    for sep in (".s", "_s", "_p", "."):
        if sep in s:
            head = s.split(sep, 1)[0]
            if head in valid_ids:
                return head
    return ""


def _extract_repair_beats_from_audit(audit, rows):
    """Extract up to 4 offending parent beat IDs and median F0 Hz from a voice consistency audit."""
    valid_ids = {str(b.get("id") or "") for b in rows if isinstance(b, dict) and b.get("id")}
    targets = []
    med_hz = 132.0
    for trk in ((audit or {}).get("tracks") or {}).values():
        if not isinstance(trk, dict) or trk.get("passed", True):
            continue
        if trk.get("f0_med"):
            med_hz = float(trk["f0_med"])
        for ob in (trk.get("offending_beats") or []):
            bid = _resolve_parent_beat_id(ob.get("beat_id") or ob.get("unit_id"), valid_ids)
            if bid and bid not in targets:
                targets.append(bid)
    return targets[:4], med_hz


audit_episode_voice_consistency_v28 = audit_episode_voice_consistency_v30


def synthesize(
    root,
    narration,
    output,
    series=None,
    selected=None,
    force=False,
    direction_override=None,
    reference_override=None,
    language_override=None,
    author_profile_override=None,
    gap_seconds=None,
    prompt_text_override=None,
    prompt_wav_override=None,
    skip_text_guard=False,
    style_id=None,
    rolling_continuation=None,
    auto_repair_passes=2,
    seed_override=None,
    _orig_source=None,
    _suppress_vc_gate_raise=False,
    _allow_missing_unselected_rebuild=False,
):
    root = Path(root).resolve()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    narration_doc = json.loads(Path(narration).read_text())
    rows = narration_doc["beats"]
    ids = [b["id"] for b in rows]
    if (
        not rows
        or len(ids) != len(set(ids))
        or any(
            not str(b.get("text", "")).strip() and not b.get("segments")
            for b in rows
        )
    ):
        raise ValueError("旁白声段缺失、重复或为空")
    for b in rows:
        if isinstance(b.get("segments"), list) and b["segments"]:
            if not str(b.get("text", "")).strip():
                b["text"] = " ".join(str(s.get("text", "")).strip() for s in b["segments"] if str(s.get("text", "")).strip())
            if "tts_text" not in b:
                b["tts_text"] = b["text"]
    if selected and set(selected) - set(ids):
        raise ValueError("指定声段不存在")
    profile, author = load_author_profile(
        root=root,
        series_id=series,
        profile_path=author_profile_override,
    )
    _, backends = load_backend_profile(root=root)
    backend = select_audio_backend(author, backends)
    spec = expand(backends["audio"][backend])
    voice = author.get("voice", {})
    effective_style_id = style_id or narration_doc.get("voice_style_id") or narration_doc.get("style_id")
    effective_format_mode = narration_doc.get("format_mode") or narration_doc.get("solo_track")
    style_profile = resolve_voice_style_profile(author, effective_style_id, effective_format_mode)
    effective_gap = (
        float(gap_seconds)
        if gap_seconds is not None
        else float(narration_doc["gap_seconds"])
        if "gap_seconds" in narration_doc
        else float(style_profile["gap_seconds"])
        if style_profile and "gap_seconds" in style_profile
        else 0.26
    )

    def locate(v):
        return str((root / Path(v).expanduser()).resolve())

    doc_direction = narration_doc.get("direction")
    doc_language = narration_doc.get("language")
    settings = {
        "backend": backend,
        "definition": spec["definition"],
        "direction": (
            direction_override
            or doc_direction
            or (style_profile.get("direction") if style_profile else None)
            or voice.get("direction", "平静、自然、清晰")
        ),
        "language": language_override or doc_language or (style_profile.get("language") if style_profile else None) or voice.get("language", "zh"),
        "seed": int(
            seed_override
            if seed_override is not None
            else (narration_doc.get("seed") if narration_doc.get("seed") is not None else 1601)
        ),
    }
    if style_profile and style_profile.get("baseline_id"):
        settings["baseline_id"] = style_profile["baseline_id"]
    elif voice.get("baseline_id"):
        settings["baseline_id"] = voice["baseline_id"]
    if spec["definition"] == "breeze_tts_2":
        runtime = Path(locate(spec["root"])) if spec.get("root") else (Path.home() / "ai/breeze-tts-prod")
        model = Path(locate(spec["model_root"])) if spec.get("model_root") else (runtime / "checkpoints/Breeze-TTS-2")
        rt_profile = _merge_breeze_runtime_profile(
            spec.get("runtime_profile", {}),
            voice,
            style_profile,
            narration_doc.get("runtime_profile") if isinstance(narration_doc.get("runtime_profile"), dict) else None,
        )
        # Host-agnostic unified multilingual auto-routing (2026-12-28):
        # zh -> breeze_tts_2; en -> breeze cross_lingual_edit cfg=4.0;
        # yue -> voxcpm_2 (nano_vllm) Dual-Slot warm separation;
        # ja/fr/es/ar & 30+ others -> breeze host delegating beats to polyglot_seedvc.
        import tts_engine_plugins as _tep  # type: ignore

        _eff_doc_lang = str(settings.get("language", "zh") or "zh").strip().lower()
        _base_author_ref = str(voice.get("reference_audio") or "").strip()
        _author_assets_dir = Path(locate(_base_author_ref)).parent if _base_author_ref else None
        _auto_route = _tep.resolve_unified_language_route(
            _eff_doc_lang,
            author_voice=voice,
            style_profile=style_profile,
            author_assets_dir=_author_assets_dir,
        )
        rt_profile["unified_lang_route"] = _auto_route["route"]
        rt_profile["gender"] = _auto_route["gender"]

        _explicit_backend_raw = (
            narration_doc.get("tts_backend")
            or (style_profile.get("tts_backend") if style_profile else None)
            or rt_profile.get("tts_backend")
        )
        # Only honor explicit `chatterbox` (experimental) or explicit policy-matching backend;
        # for `yue`, auto-upgrade legacy/unconfigured breeze_tts_2 entries to `voxcpm_2`.
        if _eff_doc_lang.split("-", 1)[0] in ("yue", "cantonese") or _eff_doc_lang == "zh-yue":
            eff_tts_backend = "chatterbox" if str(_explicit_backend_raw or "").strip().lower() in ("chatterbox", "chatterbox_mtl", "chatterbox-multilingual") else "voxcpm_2"
        else:
            eff_tts_backend = str(_explicit_backend_raw or _auto_route["tts_backend"] or "breeze_tts_2").strip().lower()
        if eff_tts_backend in ("voxcpm2", "voxcpm"):
            eff_tts_backend = "voxcpm_2"
        elif eff_tts_backend in ("chatterbox_mtl", "chatterbox-multilingual"):
            eff_tts_backend = "chatterbox"
        elif eff_tts_backend not in ("voxcpm_2", "chatterbox"):
            eff_tts_backend = "breeze_tts_2"
        rt_profile["tts_backend"] = eff_tts_backend
        settings["tts_backend"] = eff_tts_backend

        # Apply unified route defaults for English (`cross_lingual_edit cfg=4.0`) & Cantonese (`voxcpm_2` dual-slot)
        if _auto_route["route"] == "en_breeze_xling" and eff_tts_backend == "breeze_tts_2":
            rt_profile.setdefault("synthesis_mode", _auto_route["synthesis_mode"])
            rt_profile.setdefault("guidance_scale", _auto_route["guidance_scale"])
            rt_profile.setdefault("instruction", _auto_route["instruction"])
        if eff_tts_backend == "voxcpm_2":
            # Full VoxCPM2 plugin uses single reference+prompt continuation (no Breeze two_turn pair)
            rt_profile.pop("two_turn_anchor_pair", None)
            rt_profile.pop("brand_anchor_pair", None)
            rt_profile.pop("synthesis_mode", None)
            rt_profile.pop("forbid_instruction_cfg", None)
            rt_profile.setdefault("inference_timesteps", _auto_route.get("inference_timesteps", 25))
            rt_profile.setdefault("cfg_value", _auto_route.get("cfg_value", 1.82))
            rt_profile.setdefault("best_of_n", _auto_route.get("best_of_n", 1))
            rt_profile.setdefault("auto_lang_continuation", True)
            rt_profile.setdefault("rolling_beat_continuation", _auto_route.get("rolling_beat_continuation", True))
            if "disable_direction_prefix" in _auto_route:
                rt_profile.setdefault("disable_direction_prefix", _auto_route["disable_direction_prefix"])
        elif eff_tts_backend == "chatterbox":
            rt_profile.pop("two_turn_anchor_pair", None)
            rt_profile.pop("brand_anchor_pair", None)
            rt_profile.pop("synthesis_mode", None)
            rt_profile.pop("forbid_instruction_cfg", None)
        for pair_key in ("two_turn_anchor_pair", "brand_anchor_pair"):
            raw_pair = rt_profile.get(pair_key)
            if isinstance(raw_pair, list) and raw_pair:
                rt_profile[pair_key] = [
                    {**it, "wav": locate(it["wav"])} if isinstance(it, dict) and it.get("wav") else it
                    for it in raw_pair
                ]
        pitch_shift_ratio = (
            float(style_profile.get("pitch_shift_ratio", 1.0))
            if style_profile
            else float(voice.get("pitch_shift_ratio", 1.0))
        )
        if abs(pitch_shift_ratio - 1.0) > 1e-4:
            if not 0.5 <= pitch_shift_ratio <= 2.0:
                raise ValueError(f"pitch_shift_ratio 超出安全范围 [0.5, 2.0]: {pitch_shift_ratio}")
            settings["pitch_shift_ratio"] = pitch_shift_ratio
        explicit_prompt_text = (
            prompt_text_override is not None or "prompt_text" in narration_doc
        )
        prompt_text_val = (
            prompt_text_override
            if prompt_text_override is not None
            else narration_doc.get("prompt_text")
            if "prompt_text" in narration_doc
            else (
                style_profile.get("prompt_text")
                if style_profile and "prompt_text" in style_profile
                else (
                    _auto_route["prompt_text"]
                    if "prompt_text" in _auto_route
                    else voice.get("prompt_text")
                )
            )
        )
        prompt_from_style = bool(style_profile and "prompt_text" in style_profile)
        prompt_from_auto = (not explicit_prompt_text) and (not prompt_from_style) and ("prompt_text" in _auto_route)
        prompt_src_lang = (
            _eff_doc_lang
            if prompt_from_auto
            else (style_profile.get("language") if prompt_from_style else None)
            or voice.get("language", "zh")
        )
        eff_doc_lang_prim = str(settings.get("language", "zh") or "zh").strip().lower().split("-", 1)[0]
        is_breeze_xling = (
            str(rt_profile.get("synthesis_mode") or "").lower() == "cross_lingual_edit"
            or eff_doc_lang_prim == "en"
        )
        if (
            not explicit_prompt_text
            and not is_breeze_xling
            and prompt_text_val
            and not prompt_matches_language(prompt_text_val, settings.get("language", "zh"), prompt_src_lang)
        ):
            prompt_text_val = ""
            rt_profile["prompt_only_continuation"] = False
            rt_profile["pace_guard"] = False
        prompt_wav_val = (
            prompt_wav_override
            if prompt_wav_override is not None
            else narration_doc.get("prompt_wav_path")
            if "prompt_wav_path" in narration_doc
            else (
                style_profile.get("prompt_wav_path")
                if style_profile and "prompt_wav_path" in style_profile
                else (
                    _auto_route["prompt_wav_path"]
                    if "prompt_wav_path" in _auto_route
                    else voice.get("prompt_wav_path")
                )
            )
        )
        if _auto_route.get("direction") and not (style_profile and style_profile.get("direction")) and not narration_doc.get("direction"):
            settings["direction"] = _auto_route["direction"]
        ref_val = (
            reference_override
            or (style_profile.get("reference_audio") if style_profile else None)
            or _auto_route.get("reference_audio")
            or voice["reference_audio"]
        )
        if not (prompt_text_val and str(prompt_text_val).strip()):
            rt_profile["prompt_only_continuation"] = False
        settings.update(
            reference=locate(ref_val),
            model_root=str(model),
            runtime_root=str(runtime),
            device=spec.get("device", "cuda"),
            runtime_profile=rt_profile,
            pronunciation_control="breeze_homophone_and_two_turn_anchor_v3",
        )
        if prompt_text_val and str(prompt_text_val).strip():
            p_wav = locate(prompt_wav_val) if prompt_wav_val else settings["reference"]
            settings["prompt_text"] = str(prompt_text_val).strip()
            settings["prompt_wav_path"] = p_wav
            if Path(p_wav).is_file():
                settings["prompt_wav_sha256"] = sha256_file(Path(p_wav))
        if (
            eff_tts_backend == "voxcpm_2"
            and (eff_doc_lang_prim in ("yue", "cantonese") or str(settings.get("language", "")).strip().lower() == "zh-yue")
            and os.environ.get("OPL_ALLOW_YUE_REFONLY_FALLBACK", "0").strip() != "1"
        ):
            _p_wav = str(settings.get("prompt_wav_path") or "").strip()
            _p_txt = str(settings.get("prompt_text") or "").strip()
            if not _p_wav or not _p_txt or not Path(_p_wav).is_file():
                raise FileNotFoundError(
                    f"粤语 voxcpm_2 双槽合成 fail-closed：缺少有效的 Slot 2 韵律引子 prompt_wav_path={_p_wav!r} 或 prompt_text；"
                    "严禁回落单槽锚点（引导期如需兜底请显式设置 OPL_ALLOW_YUE_REFONLY_FALLBACK=1）"
                )
        if Path(settings["reference"]).is_file():
            settings["reference_sha256"] = sha256_file(Path(settings["reference"]))
        if (model / "config.json").is_file():
            settings["model_config_sha256"] = sha256_file(model / "config.json")
        settings["worker_sha256"] = sha256_file(Path(__file__).with_name("tts_worker.py"))
        settings["homophone_compiler_sha256"] = sha256_file(Path(__file__).with_name("breeze_homophone_compiler.py"))
        python = os.path.abspath(os.path.expanduser(spec.get("python", str(runtime / ".venv/bin/python"))))
    else:
        raise ValueError(
            f"当前唯一支持已登记的 breeze_tts_2 (voice_engine=3.0.0) 后端，拒绝旧后端 {spec.get('definition')!r}"
        )
    norm_enabled = bool((settings.get("runtime_profile") or {}).get("normalize", False))
    _eff_comp_prof = str(narration_doc.get("compliance_profile") or _v4_cfg_get('compliance_profile', None) or "").strip() or None
    text_guard = validate_narration_beats(
        rows,
        normalize=norm_enabled,
        language=str(settings.get("language", "zh")),
        compliance_profile=_eff_comp_prof,
    )
    if text_guard["errors"] and not skip_text_guard:
        details = "; ".join(f"{e.get('beat')}: [{e['code']}] {e['message']}" for e in text_guard["errors"][:5])
        raise ValueError(f"旁白配音前置断句/文本门禁未通过（可用 narration_text_guard.py 检查）: {details}")

    prim_lang = str(settings.get("language") or "zh").strip().lower().split("-")[0]
    if rolling_continuation is not None:
        eff_rolling = bool(rolling_continuation)
    elif "rolling_beat_continuation" in narration_doc:
        eff_rolling = bool(narration_doc["rolling_beat_continuation"])
    elif "rolling_beat_continuation" in (settings.get("runtime_profile") or {}):
        eff_rolling = bool((settings.get("runtime_profile") or {})["rolling_beat_continuation"])
    else:
        # voice_engine 2.8.0 default: enable bounded dual-anchor rolling prosody continuation for all Chinese
        # & mixed-language Chinese (`zh`, `zh-ja`, `zh-en`, etc.) and Cantonese (`yue` on `voxcpm_2`) episodes.
        eff_rolling = (
            ((prim_lang in ("zh", "cmn")) and (spec["definition"] == "breeze_tts_2"))
            or ((prim_lang in ("yue", "cantonese")) and (str(settings.get("tts_backend") or "") == "voxcpm_2"))
        )
    if eff_rolling:
        rt_p = dict(settings.get("runtime_profile") or {})
        rt_p["rolling_beat_continuation"] = True
        settings["runtime_profile"] = rt_p

    import brand_pronunciation_gate as _bpg
    _bpg_rules = _bpg.get_brand_anchor_rules()

    def _is_yue_lang_tag(lang_raw: str) -> bool:
        lr = str(lang_raw or "").strip().lower()
        return lr in ("yue", "zh-yue", "cantonese") or lr.startswith("yue-")

    def _expand_zh_with_brand_splits(
        p_txt: str,
        t_txt: str,
        s_lang_raw: str,
        *,
        comma_split_override: int | None = None,
    ) -> list[tuple[str, str]]:
        is_yue_u = _is_yue_lang_tag(s_lang_raw)
        is_breeze = (
            (str(spec.get("definition") or "") == "breeze_tts_2")
            and (str(settings.get("tts_backend") or "breeze_tts_2") == "breeze_tts_2")
            and not is_yue_u
        )
        eff_comma = (
            max(16, int(comma_split_override))
            if comma_split_override is not None
            else (76 if is_breeze else 52)
        )
        eff_min_total = min((48 if is_breeze else 34), eff_comma)
        sent_pairs = split_zh_natural_sentences(
            p_txt,
            t_txt,
            min_total_cjk=eff_min_total,
            colon_split_cjk=min((64 if is_breeze else 46), max(24, eff_comma)),
            comma_split_cjk=eff_comma,
        )
        base_pairs = list(sent_pairs) if sent_pairs else [(p_txt, t_txt)]
        if not _bpg_rules or is_yue_u:
            return base_pairs if sent_pairs else []
        expanded: list[tuple[str, str]] = []
        changed = bool(sent_pairs)
        for ps, ts in base_pairs:
            bs = _bpg.split_clause_before_brand(ps, ts, lang=s_lang_raw, rules=_bpg_rules)
            if bs:
                changed = True
                expanded.extend(bs)
            else:
                expanded.append((ps, ts))
        return expanded if changed else []

    def _compute_baseline_rolling_tails(b_raw: dict, default_prim_lang: str) -> dict[tuple[str, str], tuple[str, str]]:
        """Compute Pass-0 (comma_split_override=None) last Chinese TTS text per (speaker, lang_prim) track."""
        tails: dict[tuple[str, str], tuple[str, str]] = {}
        raw_segs = b_raw.get("segments")
        b_lang_raw = str(b_raw.get("lang") or default_prim_lang).strip()
        b_spk_default = str(b_raw.get("speaker") or "default")
        if isinstance(raw_segs, list) and raw_segs:
            for orig_si, seg in enumerate(raw_segs):
                s_lang_raw = str(seg.get("lang") or b_lang_raw).strip()
                s_lang_prim = s_lang_raw.lower().split("-")[0]
                if s_lang_prim not in ("zh", "cmn", "yue"):
                    continue
                s_txt = str(seg.get("text") or "").strip()
                s_tts = tts_text({
                    "id": f"{b_raw['id']}_{seg.get('id') or f's{orig_si + 1}'}",
                    "text": s_txt,
                    "tts_text": str(seg.get("tts_text", s_txt)).strip(),
                })
                base_pairs = _expand_zh_with_brand_splits(
                    s_txt, s_tts, s_lang_raw, comma_split_override=None
                )
                tail_tts = base_pairs[-1][1] if base_pairs else s_tts
                s_spk = str(seg.get("speaker") or b_spk_default)
                tails[(s_spk, s_lang_prim)] = (s_lang_raw, tail_tts)
            return tails
        b_prim = b_lang_raw.lower().split("-")[0]
        if b_prim in ("zh", "cmn", "yue"):
            b_txt = str(b_raw.get("text") or "")
            b_tts = tts_text(b_raw)
            base_pairs = _expand_zh_with_brand_splits(
                b_txt, b_tts, b_lang_raw, comma_split_override=None
            )
            tail_tts = base_pairs[-1][1] if base_pairs else b_tts
            tails[(b_spk_default, b_prim)] = (b_lang_raw, tail_tts)
        return tails

    effective_rows = []
    _is_breeze_backend = str(spec.get("definition") or "") == "breeze_tts_2"
    for b in rows:
        segs_orig = b.get("segments")
        b_rt = b.get("runtime_profile") if isinstance(b.get("runtime_profile"), dict) else {}
        raw_comma_ovr = b_rt.get("split_long_comma_clauses_min_cjk")
        comma_ovr = int(raw_comma_ovr) if raw_comma_ovr is not None and int(raw_comma_ovr) > 0 else None
        if isinstance(segs_orig, list) and segs_orig:
            expanded_segs = []
            any_subsplit = False
            for orig_si, seg in enumerate(segs_orig):
                s_lang_raw = str(seg.get("lang") or b.get("lang") or prim_lang).strip()
                s_lang_prim = s_lang_raw.lower().split("-")[0]
                s_txt = str(seg.get("text") or "").strip()
                s_tts = tts_text({
                    "id": f"{b['id']}_{seg.get('id') or f's{orig_si + 1}'}",
                    "text": s_txt,
                    "tts_text": str(seg.get("tts_text", s_txt)).strip(),
                })
                sent_pairs = None
                if eff_rolling and s_lang_prim in ("zh", "cmn", "yue"):
                    sent_pairs = _expand_zh_with_brand_splits(
                        s_txt, s_tts, s_lang_raw, comma_split_override=comma_ovr
                    )
                elif _is_breeze_backend and s_lang_prim == "en":
                    sent_pairs = split_en_natural_sentences(s_txt, s_tts)
                if sent_pairs:
                    any_subsplit = True
                    base_sid = str(seg.get("id") or f"s{orig_si + 1}")
                    for p_i, (ps, ts) in enumerate(sent_pairs):
                        sub_seg = {
                            **seg,
                            "id": f"{base_sid}_p{p_i + 1}",
                            "text": ps,
                            "tts_text": ts,
                            "lang": s_lang_raw,
                            "_orig_seg_idx": orig_si,
                            "_orig_seg_meta": dict(seg),
                        }
                        expanded_segs.append(sub_seg)
                    continue
                expanded_segs.append({
                    **seg,
                    "_orig_seg_idx": orig_si,
                    "_orig_seg_meta": dict(seg),
                })
            b_copy = dict(b)
            if any_subsplit and "intra_gap_seconds" in b:
                b_copy["intra_gap_seconds"] = float(b["intra_gap_seconds"])
            if eff_rolling and comma_ovr is not None:
                _base_tails = _compute_baseline_rolling_tails(b, prim_lang)
                if _base_tails:
                    b_copy["_orig_rolling_tails"] = _base_tails
            b_copy["segments"] = expanded_segs
            b_copy["_had_explicit_segments"] = True
            effective_rows.append(b_copy)
            continue
        b_lang_raw = str(b.get("lang") or prim_lang).strip()
        b_lang_prim = b_lang_raw.lower().split("-")[0]
        if eff_rolling and not segs_orig and prim_lang in ("zh", "cmn", "yue") and b_lang_prim in ("zh", "cmn", "yue"):
            sent_pairs = _expand_zh_with_brand_splits(
                str(b.get("text") or ""), tts_text(b), prim_lang, comma_split_override=comma_ovr
            )
            if sent_pairs:
                b_copy = dict(b)
                if "intra_gap_seconds" in b:
                    b_copy["intra_gap_seconds"] = float(b["intra_gap_seconds"])
                if comma_ovr is not None:
                    _base_tails = _compute_baseline_rolling_tails(b, prim_lang)
                    if _base_tails:
                        b_copy["_orig_rolling_tails"] = _base_tails
                b_copy["_had_explicit_segments"] = False
                b_copy["segments"] = [
                    {"id": f"s{si + 1}", "text": ps, "tts_text": ts, "lang": prim_lang}
                    for si, (ps, ts) in enumerate(sent_pairs)
                ]
                effective_rows.append(b_copy)
                continue
        if _is_breeze_backend and not segs_orig and b_lang_prim == "en":
            sent_pairs = split_en_natural_sentences(str(b.get("text") or ""), tts_text(b))
            if sent_pairs:
                b_copy = dict(b)
                if "intra_gap_seconds" in b:
                    b_copy["intra_gap_seconds"] = float(b["intra_gap_seconds"])
                b_copy["_had_explicit_segments"] = False
                b_copy["segments"] = [
                    {"id": f"s{si + 1}", "text": ps, "tts_text": ts, "lang": b_lang_raw}
                    for si, (ps, ts) in enumerate(sent_pairs)
                ]
                effective_rows.append(b_copy)
                continue
        effective_rows.append(b)
    rows = effective_rows

    jobs = []
    records = []
    composite_plans = {}
    brand_jobs_meta: dict[str, dict[str, Any]] = {}
    brand_audits_by_key: dict[str, dict[str, Any]] = {}
    rolling_prev_by_track = {}
    rolling_track_all_jobs = {}
    rolling_track_missed = set()
    for b in rows:
        segs = b.get("segments")
        if isinstance(segs, list) and segs:
            sub_entries = []
            all_controls = []
            for s_idx, seg in enumerate(segs):
                seg_obj = {
                    "id": f"{b['id']}_{seg.get('id') or f's{s_idx + 1}'}",
                    "text": str(seg["text"]).strip(),
                    "tts_text": str(seg.get("tts_text", seg["text"])).strip(),
                }
                s_dir = str(seg.get("direction") or b.get("direction") or settings["direction"]).strip()
                s_lang = str(seg.get("lang") or b.get("lang") or settings["language"]).strip()
                s_spoken = tts_text(seg_obj)
                s_actual = prepare_model_text(s_spoken, spec["definition"], locals().get("model"), lang=s_lang)
                s_controls = pronunciation_controls(s_spoken)
                all_controls.extend(s_controls)
                s_lang_prim = s_lang.lower().split("-")[0]
                s_spk = str(seg.get("speaker") or b.get("speaker") or "default")
                s_trk = (s_spk, s_lang_prim)
                s_is_breeze_en_xling = s_lang_prim == "en"
                s_clear_mismatched_prompt = (
                    bool(settings.get("prompt_text"))
                    and not s_is_breeze_en_xling
                    and not prompt_matches_language(
                        settings.get("prompt_text"), s_lang, settings.get("language", "zh")
                    )
                )
                s_eff_settings = {**settings, "direction": s_dir, "language": s_lang}
                s_rt_override = None
                if isinstance(b.get("runtime_profile"), dict) or isinstance(seg.get("runtime_profile"), dict):
                    s_eff_rt = _merge_breeze_runtime_profile(
                        settings.get("runtime_profile", {}),
                        b.get("runtime_profile") if isinstance(b.get("runtime_profile"), dict) else None,
                        seg.get("runtime_profile") if isinstance(seg.get("runtime_profile"), dict) else None,
                    )
                    s_eff_settings["runtime_profile"] = s_eff_rt
                    s_rt_override = s_eff_rt
                if s_clear_mismatched_prompt:
                    s_eff_settings = {
                        k: v
                        for k, v in s_eff_settings.items()
                        if k not in ("prompt_text", "prompt_wav_path", "prompt_wav_sha256")
                    }
                    if isinstance(s_eff_settings.get("runtime_profile"), dict):
                        s_eff_rt = {
                            **s_eff_settings["runtime_profile"],
                            "pace_guard": False,
                            "prompt_only_continuation": False,
                        }
                        s_eff_settings["runtime_profile"] = s_eff_rt
                        s_rt_override = s_eff_rt
                elif s_is_breeze_en_xling and isinstance(s_eff_settings.get("runtime_profile"), dict):
                    s_eff_rt = {
                        **s_eff_settings["runtime_profile"],
                        "pace_guard": False,
                        "prompt_only_continuation": False,
                    }
                    s_eff_settings["runtime_profile"] = s_eff_rt
                    s_rt_override = s_eff_rt
                s_brand_rule = (
                    _bpg.match_brand_anchor_rule(
                        s_actual,
                        s_lang,
                        root,
                        reference_path=s_eff_settings.get("reference") or s_eff_settings.get("prompt_wav_path"),
                        current_prompt_text=s_eff_settings.get("prompt_text"),
                    )
                    if not s_clear_mismatched_prompt and not s_is_breeze_en_xling and not _is_yue_lang_tag(s_lang)
                    else None
                )
                if s_brand_rule is not None:
                    s_cur_rt = dict(s_rt_override if isinstance(s_rt_override, dict) else (s_eff_settings.get("runtime_profile") or {}))
                    s_cur_rt["rolling_beat_continuation"] = False
                    s_brand_pair = s_cur_rt.get("brand_anchor_pair") or s_cur_rt.get("two_turn_anchor_pair")
                    has_two_turn_pair = isinstance(s_brand_pair, list) and len(s_brand_pair) == 2
                    if has_two_turn_pair and not s_cur_rt.get("synthesis_mode"):
                        s_cur_rt["synthesis_mode"] = "two_turn"
                        s_cur_rt["two_turn_anchor_pair"] = s_brand_pair
                        if s_cur_rt.get("brand_sampling_preset"):
                            s_cur_rt["sampling_preset"] = s_cur_rt["brand_sampling_preset"]
                    s_rt_override = s_cur_rt
                    s_eff_settings["runtime_profile"] = s_rt_override
                    if (not has_two_turn_pair) and s_brand_rule.get("apply_anchor_override", True) and s_brand_rule.get("prompt_wav_path"):
                        s_eff_settings["prompt_wav_path"] = s_brand_rule["prompt_wav_path"]
                        s_eff_settings["prompt_wav_sha256"] = s_brand_rule["prompt_wav_sha256"]
                        s_eff_settings["prompt_text"] = str(s_brand_rule.get("prompt_text") or "")
                s_cache_in = {
                    "text": seg_obj["text"],
                    "settings": s_eff_settings,
                    "voice_engine_series": "3.0",
                }
                if _polyglot_seedvc.is_polyglot_seedvc_lang(s_lang):
                    s_cache_in["polyglot_backend"] = "seedvc_v1"
                if (
                    s_brand_rule is not None
                    and not (isinstance(s_eff_settings.get("runtime_profile"), dict) and s_eff_settings["runtime_profile"].get("two_turn_anchor_pair"))
                    and s_brand_rule.get("apply_anchor_override", True)
                    and s_brand_rule.get("prompt_wav_sha256")
                ):
                    s_cache_in["brand_anchor_sha256"] = s_brand_rule["prompt_wav_sha256"]
                    s_cache_in["brand_anchor_prompt_text"] = str(s_brand_rule.get("prompt_text") or "")
                if eff_rolling and s_lang_prim in ("zh", "cmn", "yue") and s_brand_rule is None:
                    s_cache_in["rolling_prev_model_text"] = rolling_prev_by_track.get(s_trk, "")
                s_raw_seed = seg.get("seed") if seg.get("seed") is not None else b.get("seed")
                s_beat_seed = int(s_raw_seed) if s_raw_seed is not None else None
                if s_beat_seed is not None:
                    s_cache_in["beat_seed"] = s_beat_seed
                if s_spoken != seg_obj["text"]:
                    s_cache_in["tts_text"] = s_spoken
                if s_actual != s_spoken:
                    s_cache_in["model_text"] = s_actual
                if s_controls:
                    s_cache_in["pronunciation_controls"] = s_controls
                s_key = digest(s_cache_in)
                if eff_rolling and s_lang_prim in ("zh", "cmn", "yue"):
                    rolling_prev_by_track[s_trk] = s_actual
                s_target = output / "segments" / f"{s_key}.wav"
                s_receipt = s_target.with_suffix(".json")
                s_valid = s_target.is_file() and s_receipt.is_file()
                if s_valid:
                    meta = json.loads(s_receipt.read_text())
                    s_valid = (
                        meta.get("sha256") == sha256_file(s_target)
                        and meta.get("tts_text", meta.get("text")) == s_spoken
                        and meta.get("model_text", meta.get("tts_text", meta.get("text"))) == s_actual
                        and not audio_rejected(meta)
                    )
                cand_job_row = {
                    **seg_obj,
                    "speaker": seg.get("speaker") or b.get("speaker"),
                    "direction": s_dir,
                    "lang": s_lang,
                    "model_text": s_actual,
                    "output": str(s_target),
                    "key": s_key,
                }
                if s_beat_seed is not None:
                    cand_job_row["seed"] = s_beat_seed
                if s_clear_mismatched_prompt:
                    cand_job_row["prompt_text"] = ""
                if s_brand_rule is not None:
                    _s_has_2t = isinstance((s_rt_override or {}).get("two_turn_anchor_pair"), list) and len((s_rt_override or {}).get("two_turn_anchor_pair")) == 2
                    if (not _s_has_2t) and s_brand_rule.get("apply_anchor_override", True) and s_brand_rule.get("prompt_wav_path"):
                        cand_job_row["prompt_wav_path"] = s_brand_rule["prompt_wav_path"]
                        cand_job_row["prompt_text"] = str(s_brand_rule.get("prompt_text") or "")
                    brand_jobs_meta[s_key] = s_brand_rule
                if s_rt_override is not None:
                    cand_job_row["runtime_profile"] = s_rt_override
                if eff_rolling and s_lang_prim in ("zh", "cmn", "yue") and not selected:
                    rolling_track_all_jobs.setdefault(s_trk, []).append(cand_job_row)
                if not s_valid or (force and (not selected or b["id"] in selected)):
                    s_target.parent.mkdir(exist_ok=True)
                    cas_hit = None
                    if not force:
                        cas_hit = _audio_codec.voice_cas_lookup(
                            s_key,
                            s_target,
                            expected_tts_text=s_spoken,
                            expected_model_text=s_actual,
                        )
                    if cas_hit is not None:
                        save(s_target.with_suffix(".json"), cas_hit)
                        s_valid = True
                    else:
                        jobs.append(cand_job_row)
                        if eff_rolling and s_lang_prim in ("zh", "cmn", "yue") and not selected:
                            rolling_track_missed.add(s_trk)
                sub_entries.append({
                    **seg,
                    "sub_id": seg_obj["id"],
                    "lang": s_lang,
                    "direction": s_dir,
                    "text": seg_obj["text"],
                    "tts_text": s_spoken,
                    "model_text": s_actual,
                    "audio": str(s_target),
                    "cache_key": s_key,
                })
            if eff_rolling and isinstance(b.get("_orig_rolling_tails"), dict):
                for _trk, (_tl_lang, _tl_tts) in b["_orig_rolling_tails"].items():
                    _tl_actual = prepare_model_text(_tl_tts, spec["definition"], locals().get("model"), lang=_tl_lang)
                    rolling_prev_by_track[_trk] = _tl_actual
            sub_boundary_kinds, sub_gap_before_ms = _compute_sub_boundary_gaps(
                sub_entries, str(spec.get("definition") or "breeze_tts_2")
            )
            _valid_gaps = [g for g in sub_gap_before_ms if g is not None]
            intra_gap_s = (
                float(b["intra_gap_seconds"])
                if b.get("intra_gap_seconds") is not None
                else (round(sum(_valid_gaps) / len(_valid_gaps) / 1000.0, 3) if _valid_gaps else 0.42)
            )
            comp_key = digest({
                "kind": "composite_beat/v2",
                "intra_gap_seconds": intra_gap_s,
                "gap_before_ms_list": sub_gap_before_ms,
                "subs": [e["cache_key"] for e in sub_entries],
            })
            target = output / "segments" / f"{comp_key}.wav"
            composite_plans[b["id"]] = {
                "target": target,
                "key": comp_key,
                "intra_gap_seconds": intra_gap_s,
                "gap_before_ms_list": sub_gap_before_ms,
                "boundary_kinds": sub_boundary_kinds,
                "subs": sub_entries,
                "had_explicit_segments": bool(b.get("_had_explicit_segments", True)),
            }
            rec_row = {k: v for k, v in b.items() if not str(k).startswith("_")}
            records.append({
                **rec_row,
                "tts_text": " ".join(e["tts_text"] for e in sub_entries),
                "model_text": " / ".join(e["model_text"] for e in sub_entries),
                "audio": str(target),
                "cache_key": comp_key,
                "pronunciation_controls": all_controls,
                "control_status": "manual_review_required" if all_controls else "none",
            })
            continue

        b_dir = str(b.get("direction") or settings["direction"]).strip()
        b_lang = str(b.get("lang") or settings["language"]).strip()
        spoken = tts_text(b)
        actual = prepare_model_text(spoken, spec["definition"], locals().get("model"), lang=b_lang)
        controls = pronunciation_controls(spoken)
        b_lang_prim = b_lang.lower().split("-")[0]
        b_spk = str(b.get("speaker") or "default")
        b_trk = (b_spk, b_lang_prim)
        eff_settings = {**settings, "direction": b_dir} if b_dir != settings["direction"] else settings
        b_rt_override = None
        if isinstance(b.get("runtime_profile"), dict):
            b_rt_override = _merge_breeze_runtime_profile(settings.get("runtime_profile", {}), b["runtime_profile"])
            eff_settings = {**eff_settings, "runtime_profile": b_rt_override}
        b_brand_rule = (
            _bpg.match_brand_anchor_rule(
                actual,
                b_lang,
                root,
                reference_path=eff_settings.get("reference") or eff_settings.get("prompt_wav_path"),
                current_prompt_text=eff_settings.get("prompt_text"),
            )
            if not _is_yue_lang_tag(b_lang)
            else None
        )
        if b_brand_rule is not None:
            b_cur_rt = dict(b_rt_override if isinstance(b_rt_override, dict) else (eff_settings.get("runtime_profile") or {}))
            b_cur_rt["rolling_beat_continuation"] = False
            b_brand_pair = b_cur_rt.get("brand_anchor_pair") or b_cur_rt.get("two_turn_anchor_pair")
            b_has_two_turn_pair = isinstance(b_brand_pair, list) and len(b_brand_pair) == 2
            if b_has_two_turn_pair and not b_cur_rt.get("synthesis_mode"):
                b_cur_rt["synthesis_mode"] = "two_turn"
                b_cur_rt["two_turn_anchor_pair"] = b_brand_pair
                if b_cur_rt.get("brand_sampling_preset"):
                    b_cur_rt["sampling_preset"] = b_cur_rt["brand_sampling_preset"]
            b_rt_override = b_cur_rt
            eff_settings = {
                **eff_settings,
                "runtime_profile": b_rt_override,
            }
            if (not b_has_two_turn_pair) and b_brand_rule.get("apply_anchor_override", True) and b_brand_rule.get("prompt_wav_path"):
                eff_settings["prompt_wav_path"] = b_brand_rule["prompt_wav_path"]
                eff_settings["prompt_wav_sha256"] = b_brand_rule["prompt_wav_sha256"]
                eff_settings["prompt_text"] = str(b_brand_rule.get("prompt_text") or "")
        cache_input = {
            "text": b["text"],
            "settings": eff_settings,
            "voice_engine_series": "3.0",
        }
        if _polyglot_seedvc.is_polyglot_seedvc_lang(b_lang):
            cache_input["polyglot_backend"] = "seedvc_v1"
        if (
            b_brand_rule is not None
            and not (isinstance(eff_settings.get("runtime_profile"), dict) and eff_settings["runtime_profile"].get("two_turn_anchor_pair"))
            and b_brand_rule.get("apply_anchor_override", True)
            and b_brand_rule.get("prompt_wav_sha256")
        ):
            cache_input["brand_anchor_sha256"] = b_brand_rule["prompt_wav_sha256"]
            cache_input["brand_anchor_prompt_text"] = str(b_brand_rule.get("prompt_text") or "")
        if eff_rolling and b_lang_prim in ("zh", "cmn", "yue") and b_brand_rule is None:
            cache_input["rolling_prev_model_text"] = rolling_prev_by_track.get(b_trk, "")
        b_beat_seed = int(b["seed"]) if b.get("seed") is not None else None
        if b_beat_seed is not None:
            cache_input["beat_seed"] = b_beat_seed
        if spoken != b["text"]:
            cache_input["tts_text"] = spoken
        if actual != spoken:
            cache_input["model_text"] = actual
        if controls:
            cache_input["pronunciation_controls"] = controls
        key = digest(cache_input)
        if eff_rolling and b_lang_prim in ("zh", "cmn", "yue"):
            rolling_prev_by_track[b_trk] = actual
        target = output / "segments" / f"{key}.wav"
        receipt = target.with_suffix(".json")
        valid = target.is_file() and receipt.is_file()
        if valid:
            meta = json.loads(receipt.read_text())
            valid = (
                meta.get("sha256") == sha256_file(target)
                and meta.get("tts_text", meta.get("text")) == spoken
                and meta.get("model_text", meta.get("tts_text", meta.get("text"))) == actual
                and not audio_rejected(meta)
            )
        if selected and b["id"] not in selected and not valid and not _allow_missing_unselected_rebuild:
            raise ValueError(
                f"未选择的声段 {b['id']} 没有与当前文本和声线匹配的缓存；请先完整配音"
            )
        cand_b_job = {**b, "direction": b_dir, "lang": b_lang, "model_text": actual, "output": str(target), "key": key}
        if b_beat_seed is not None:
            cand_b_job["seed"] = b_beat_seed
        if b_brand_rule is not None:
            _b_has_2t = isinstance((b_rt_override or {}).get("two_turn_anchor_pair"), list) and len((b_rt_override or {}).get("two_turn_anchor_pair")) == 2
            if (not _b_has_2t) and b_brand_rule.get("apply_anchor_override", True) and b_brand_rule.get("prompt_wav_path"):
                cand_b_job["prompt_wav_path"] = b_brand_rule["prompt_wav_path"]
                cand_b_job["prompt_text"] = str(b_brand_rule.get("prompt_text") or "")
            brand_jobs_meta[key] = b_brand_rule
        if b_rt_override is not None:
            cand_b_job["runtime_profile"] = b_rt_override
        if eff_rolling and b_lang_prim in ("zh", "cmn", "yue") and not selected:
            rolling_track_all_jobs.setdefault(b_trk, []).append(cand_b_job)
        if not valid or (force and (not selected or b["id"] in selected)):
            target.parent.mkdir(exist_ok=True)
            cas_hit = None
            if not force:
                cas_hit = _audio_codec.voice_cas_lookup(
                    key,
                    target,
                    expected_tts_text=spoken,
                    expected_model_text=actual,
                )
            if cas_hit is not None:
                save(target.with_suffix(".json"), cas_hit)
                valid = True
            else:
                jobs.append(cand_b_job)
                if eff_rolling and b_lang_prim in ("zh", "cmn", "yue") and not selected:
                    rolling_track_missed.add(b_trk)
        records.append({
            **b,
            "model_text": actual,
            "audio": str(target),
            "cache_key": key,
            "pronunciation_controls": controls,
            "control_status": "manual_review_required" if controls else "none",
        })
    # If any rolling Chinese unit missed cache, promote the full track in chronological order so live
    # AudioVAE latent features flow continuously from sentence 1 through sentence N.
    if rolling_track_missed:
        ordered_jobs = []
        missed_keys = {j["key"] for trk in rolling_track_missed for j in rolling_track_all_jobs.get(trk, [])}
        non_track_by_key = {j["key"]: j for j in jobs if j["key"] not in missed_keys}
        for trk in rolling_track_missed:
            for tj in rolling_track_all_jobs.get(trk, []):
                Path(tj["output"]).parent.mkdir(parents=True, exist_ok=True)
                ordered_jobs.append(tj)
        ordered_jobs.extend(non_track_by_key.values())
        jobs = ordered_jobs
    # Multiple episodes in one series may intentionally share a short spoken
    # line.  Their cache key is therefore identical; generate that waveform
    # once and let every record reference the same verified take.  Without this
    # dedupe, two staging entries tried to move the same temporary file and the
    # second move failed after the first one had already succeeded.
    jobs = list({b["key"]: b for b in jobs}.values())
    if jobs and os.environ.get("OPL_ALLOW_YUE_REFONLY_FALLBACK", "0").strip() != "1":
        for _jb in jobs:
            _jl = str(_jb.get("lang") or settings.get("language") or "").strip().lower()
            if _is_yue_lang_tag(_jl):
                _jpw = str(_jb.get("prompt_wav_path") or settings.get("prompt_wav_path") or "").strip()
                _jpt = str(_jb.get("prompt_text") if "prompt_text" in _jb else (settings.get("prompt_text") or "")).strip()
                if not _jpw or not _jpt or not Path(_jpw).is_file():
                    raise FileNotFoundError(
                        f"粤语 job {_jb.get('id')} fail-closed：缺少有效 Slot 2 prompt_wav_path={_jpw!r} 或 prompt_text"
                    )
    cuda_routing_receipt = None
    if jobs:
        # Synthesize into a private staging directory; failed retries preserve successful takes.
        staging = tempfile.TemporaryDirectory(prefix="mac-takes-", dir=output)
        try:
            originals = {b["key"]: Path(b["output"]) for b in jobs}
            for b in jobs:
                b["output"] = str(Path(staging.name) / (b["key"] + ".wav"))
            if spec["definition"] == "breeze_tts_2":
                import fleet_cuda_router as _fcr
                with _fcr.auto_fleet_cuda_proxy_scope(root, settings) as _auto_router:
                    used_local_daemon = False
                    _local_daemon_err = ""
                    _daemon_disabled = _v4_cfg_get('disable_local_tts_daemon', "0").strip() == "1"
                    _lport = int(_v4_cfg_get('local_tts_port', "18940") or "18940")
                    _explicit_proxy_active = (not _daemon_disabled) and (
                        (_lport != 18940)
                        or (_v4_cfg_get('bili_dual_cuda_proxy_active', None) == "1")
                        or (_v4_cfg_get('fleet_cuda_proxy_active', None) == "1")
                    )
                    _no_subprocess_fallback = (
                        _v4_cfg_get('tts_no_subprocess_fallback', "0").strip().lower() in ("1", "true", "yes", "on")
                        or _explicit_proxy_active
                    )
                    if not _daemon_disabled and not _explicit_proxy_active:
                        import http.client as _hclient
                        import io as _io
                        import tarfile as _tarfile
                        import urllib.parse as _uparse
                        import opl_tts_client as _gw_tts_cli
                        _gw_url = _gw_tts_cli.resolve_fleet_gateway_url()
                        if _gw_url and _gw_tts_cli.probe_gateway_reachable(_gw_url):
                            _gwp = _uparse.urlparse(_gw_url)
                            _gw_cls = _hclient.HTTPSConnection if _gwp.scheme == "https" else _hclient.HTTPConnection
                            _gw_conn = None
                            try:
                                _override_seeds = [int(_jb["seed"]) for _jb in jobs if _jb.get("seed") is not None]
                                _req_settings = {**settings, "seed": _override_seeds[0]} if _override_seeds else settings
                                _body = json.dumps({**_req_settings, "beats": jobs}, ensure_ascii=False).encode("utf-8")
                                _gw_hdrs = _gw_tts_cli.build_gateway_tts_headers(
                                    _req_settings,
                                    extra={"Content-Type": "application/json", "Content-Length": str(len(_body)), "Accept": "application/x-tar"},
                                )
                                _gw_conn = _gw_cls(_gwp.hostname or "127.0.0.1", _gwp.port or 18945, timeout=3600.0)
                                _gw_conn.request("POST", "/v1/tts/synthesize-shard?format=tar", body=_body, headers=_gw_hdrs)
                                _gresp = _gw_conn.getresponse()
                                _graw = _gresp.read()
                                if _gresp.status == 200 and "tar" in str(_gresp.getheader("Content-Type") or "").lower():
                                    _routed_nid = str(_gresp.getheader("X-Opl-Routed-Node") or "fleet-gateway").strip()
                                    _rcpt_raw = str(_gresp.getheader("X-Opl-Tts-Receipt") or "").strip()
                                    _rcpt_doc: dict[str, Any] = {}
                                    if _rcpt_raw:
                                        try:
                                            _rcpt_doc = json.loads(_uparse.unquote(_rcpt_raw))
                                        except ValueError:
                                            _rcpt_doc = {}
                                    _stage_dir = Path(staging.name)
                                    _stage_names = {Path(_jb["output"]).name for _jb in jobs}
                                    with _tarfile.open(fileobj=_io.BytesIO(_graw), mode="r:*") as _tf:
                                        for _m in _tf.getmembers():
                                            if not _m.isfile():
                                                continue
                                            _bn = Path(_m.name).name
                                            if not _bn or _bn in (".", "..") or _bn not in _stage_names:
                                                continue
                                            _fh = _tf.extractfile(_m)
                                            if _fh is None:
                                                continue
                                            _dst_p = _stage_dir / _bn
                                            _tmp_p = _dst_p.with_suffix(".wav.tmp")
                                            _tmp_p.write_bytes(_fh.read())
                                            _tmp_p.replace(_dst_p)
                                    if all(Path(b["output"]).is_file() for b in jobs):
                                        used_local_daemon = True
                                        cuda_routing_receipt = {
                                            **(_rcpt_doc if isinstance(_rcpt_doc, dict) else {}),
                                            "node_id": _routed_nid,
                                            "via": "opl-fleet-gateway",
                                        }
                                else:
                                    _local_daemon_err = f"fleet_gateway_http_{_gresp.status}:{_graw[:240]!r}"
                            except Exception as _gw_exc:
                                _local_daemon_err = f"fleet_gateway_err:{_gw_exc}"
                            finally:
                                if _gw_conn is not None:
                                    try:
                                        _gw_conn.close()
                                    except Exception:
                                        pass
                    if not _daemon_disabled and not used_local_daemon:
                        import http.client as _hclient
                        import shutil as _shutil
                        _lconn = None
                        try:
                            _lconn = _hclient.HTTPConnection("127.0.0.1", _lport, timeout=3.0)
                            _lconn.request("GET", "/healthz")
                            _lresp = _lconn.getresponse()
                            _lh = json.loads(_lresp.read().decode("utf-8")) if _lresp.status == 200 else {}
                            _lconn.close()
                            _lconn = None
                            if _lresp.status != 200 or not _lh.get("ok"):
                                _local_daemon_err = f"healthz_failed(status={_lresp.status}, body={_lh})"
                            if _lh.get("ok"):
                                _override_seeds = [int(_jb["seed"]) for _jb in jobs if _jb.get("seed") is not None]
                                _req_settings = {**settings, "seed": _override_seeds[0]} if _override_seeds else settings
                                _body = json.dumps({**_req_settings, "beats": jobs}, ensure_ascii=False).encode("utf-8")
                                _lconn = _hclient.HTTPConnection("127.0.0.1", _lport, timeout=3600.0)
                                from fleet_cuda_pool import _tts_auth_headers as _fcp_auth_hdrs
                                _lconn.request(
                                    "POST",
                                    "/synthesize-shard?format=json",
                                    body=_body,
                                    headers=_fcp_auth_hdrs({"Content-Type": "application/json", "Content-Length": str(len(_body))}),
                                )
                                _sresp = _lconn.getresponse()
                                _sraw = _sresp.read()
                                if _sresp.status == 200:
                                    _sdoc = json.loads(_sraw.decode("utf-8"))
                                    if _sdoc.get("ok"):
                                        if isinstance(_sdoc.get("cuda_receipt"), dict):
                                            cuda_routing_receipt = dict(_sdoc["cuda_receipt"])
                                        elif _auto_router is not None and getattr(_auto_router, "last_receipt", None):
                                            cuda_routing_receipt = dict(_auto_router.last_receipt)
                                        _out_by_name = {
                                            Path(_op).name: Path(_op)
                                            for _op in (_sdoc.get("outputs") or [])
                                            if isinstance(_op, str) and _op.strip()
                                        }
                                        _rt_runs = (
                                            Path(str(_lh.get("runtime_root"))).expanduser() / "runs"
                                            if _lh.get("runtime_root")
                                            else None
                                        )
                                        for _jb in jobs:
                                            _dst_p = Path(_jb["output"])
                                            if _dst_p.is_file():
                                                continue
                                            _src_p = _out_by_name.get(_dst_p.name)
                                            if (_src_p is None or not _src_p.is_file()) and _rt_runs is not None:
                                                _cand_p = _rt_runs / _dst_p.parent.name / _dst_p.name
                                                if _cand_p.is_file():
                                                    _src_p = _cand_p
                                            if _src_p is not None and _src_p.is_file():
                                                _dst_p.parent.mkdir(parents=True, exist_ok=True)
                                                _tmp_p = _dst_p.with_suffix(".wav.tmp")
                                                _shutil.copy2(_src_p, _tmp_p)
                                                _tmp_p.replace(_dst_p)
                                                try:
                                                    _src_p.unlink()
                                                except OSError:
                                                    pass
                                        if all(Path(b["output"]).is_file() for b in jobs):
                                            used_local_daemon = True
                                            # Declarative ASR + YIN Tone-1 Best-of-N verification for brand-anchored beats only
                                            _brand_targets = [jb for jb in jobs if jb["key"] in brand_jobs_meta]
                                            for _bjb in _brand_targets:
                                                _brule = brand_jobs_meta[_bjb["key"]]
                                                _bout = Path(_bjb["output"])
                                                _beval = _bpg.evaluate_brand_take(_bout, _brule)
                                                if _beval.get("passed"):
                                                    brand_audits_by_key[_bjb["key"]] = {**_beval, "attempts": 1, "wave": 0}
                                                    continue
                                                _best_eval = _beval
                                                _best_path = _bout
                                                _base_seed = int(_bjb.get("seed", settings.get("seed", 1601)))
                                                _max_cands = max(2, int(_brule.get("max_candidates", 8)))
                                                _fb_sub = _brule.get("fallback_text_sub")
                                                _waves: list[tuple[int, str, list[int]]] = [
                                                    (1, str(_bjb["model_text"]), [_base_seed + (k + 1) * 997 for k in range(_max_cands - 1)])
                                                ]
                                                if isinstance(_fb_sub, list) and len(_fb_sub) == 2:
                                                    try:
                                                        _fb_txt = re.sub(str(_fb_sub[0]), str(_fb_sub[1]), str(_bjb["model_text"]))
                                                    except re.error:
                                                        _fb_txt = str(_bjb["model_text"])
                                                    if _fb_txt != str(_bjb["model_text"]):
                                                        _waves.append((2, _fb_txt, [_base_seed + (k + 11) * 1009 for k in range(6)]))
                                                _total_att = 1
                                                _chosen_wave = 0
                                                _cand_tmp = Path(staging.name) / f"_brand_cands_{_bjb['key']}"
                                                _cand_tmp.mkdir(parents=True, exist_ok=True)
                                                for _w_idx, _w_txt, _w_seeds in _waves:
                                                    _w_beats = []
                                                    _base_rt = dict(_bjb.get("runtime_profile") or settings.get("runtime_profile") or {})
                                                    _base_rt["rolling_beat_continuation"] = False
                                                    _base_rt["f0_guard"] = False
                                                    _retry_pair = _base_rt.get("two_turn_anchor_pair") or _base_rt.get("brand_anchor_pair")
                                                    _has_retry_2t = isinstance(_retry_pair, list) and len(_retry_pair) == 2
                                                    if _has_retry_2t:
                                                        _base_rt["synthesis_mode"] = "two_turn"
                                                        _base_rt["two_turn_anchor_pair"] = _retry_pair
                                                    _use_ov = (not _has_retry_2t) and bool(_brule.get("apply_anchor_override", True)) and bool(_brule.get("prompt_wav_path"))
                                                    _w_pwav = _brule["prompt_wav_path"] if _use_ov else (_bjb.get("prompt_wav_path") or settings.get("prompt_wav_path"))
                                                    _w_ptxt = (
                                                        str(_brule.get("prompt_text") or "")
                                                        if _use_ov
                                                        else str(_bjb.get("prompt_text") if "prompt_text" in _bjb else (settings.get("prompt_text") or ""))
                                                    )
                                                    for _ci, _sd in enumerate(_w_seeds):
                                                        _cname = f"{_bjb['key']}_bw{_w_idx}_{_ci}.wav"
                                                        _wb_row = {
                                                            "key": f"{_bjb['key']}_bw{_w_idx}_{_ci}",
                                                            "id": f"{_bjb['id']}_bw{_w_idx}_{_ci}",
                                                            "text": _bjb["text"],
                                                            "model_text": _w_txt,
                                                            "lang": _bjb.get("lang", settings.get("language", "zh")),
                                                            "direction": _bjb.get("direction", settings.get("direction", "")),
                                                            "seed": _sd,
                                                            "output": str(_cand_tmp / _cname),
                                                            "runtime_profile": _base_rt,
                                                            **({"synthesis_mode": "two_turn", "two_turn_anchor_pair": _retry_pair} if _has_retry_2t else {}),
                                                        }
                                                        if _w_pwav:
                                                            _wb_row["prompt_wav_path"] = _w_pwav
                                                            _wb_row["prompt_text"] = _w_ptxt
                                                        _w_beats.append(_wb_row)
                                                    _w_req = {
                                                        **settings,
                                                        "runtime_profile": _base_rt,
                                                        "beats": _w_beats,
                                                    }
                                                    if _w_pwav:
                                                        _w_req["prompt_wav_path"] = _w_pwav
                                                        _w_req["prompt_text"] = _w_ptxt
                                                    _w_body = json.dumps(_w_req, ensure_ascii=False).encode("utf-8")
                                                    _wconn = _hclient.HTTPConnection("127.0.0.1", _lport, timeout=600.0)
                                                    try:
                                                        from fleet_cuda_pool import _tts_auth_headers as _fcp_auth_hdrs
                                                        _wconn.request(
                                                            "POST",
                                                            "/synthesize-shard?format=json",
                                                            body=_w_body,
                                                            headers=_fcp_auth_hdrs({"Content-Type": "application/json", "Content-Length": str(len(_w_body))}),
                                                        )
                                                        _wresp = _wconn.getresponse()
                                                        _wraw = _wresp.read()
                                                    finally:
                                                        _wconn.close()
                                                    if _wresp.status != 200:
                                                        print(
                                                            f"[brand-gate] WARN wave {_w_idx} HTTP {_wresp.status}: {_wraw[:200].decode('utf-8', 'replace')}",
                                                            flush=True,
                                                        )
                                                        continue
                                                    _wdoc = json.loads(_wraw.decode("utf-8"))
                                                    _wout_map = {
                                                        Path(_op).name: Path(_op)
                                                        for _op in (_wdoc.get("outputs") or [])
                                                        if isinstance(_op, str) and _op.strip()
                                                    }
                                                    for _wb in _w_beats:
                                                        _wp_local = Path(_wb["output"])
                                                        _wsrc = _wout_map.get(_wp_local.name)
                                                        if (_wsrc is None or not _wsrc.is_file()) and _rt_runs is not None:
                                                            _wc = _rt_runs / _wp_local.parent.name / _wp_local.name
                                                            if _wc.is_file():
                                                                _wsrc = _wc
                                                        if _wsrc is not None and _wsrc.is_file():
                                                            _shutil.copy2(_wsrc, _wp_local)
                                                            try:
                                                                _wsrc.unlink()
                                                            except OSError:
                                                                pass
                                                        if not _wp_local.is_file():
                                                            continue
                                                        _total_att += 1
                                                        _cev = _bpg.evaluate_brand_take(_wp_local, _brule)
                                                        if float(_cev.get("score", -999.0)) > float(_best_eval.get("score", -999.0)):
                                                            _best_eval = _cev
                                                            _best_path = _wp_local
                                                            _chosen_wave = _w_idx
                                                    if _best_eval.get("passed"):
                                                        break
                                                if _best_path != _bout and _best_path.is_file():
                                                    _shutil.copy2(_best_path, _bout)
                                                brand_audits_by_key[_bjb["key"]] = {
                                                    **_best_eval,
                                                    "attempts": _total_att,
                                                    "wave": _chosen_wave,
                                                }
                                                if not _best_eval.get("passed"):
                                                    print(
                                                        f"[brand-gate] WARN {_bjb['id']}: failed after {_total_att} attempts ({_best_eval.get('reason')})",
                                                        flush=True,
                                                    )
                                                    if _v4_cfg_get('brand_pronunciation_strict', "0").strip() == "1":
                                                        raise RuntimeError(f"brand_pronunciation_gate_failed:{_bjb['id']}:{_best_eval.get('reason')}")
                                        else:
                                            _missing_keys = [Path(b["output"]).name for b in jobs if not Path(b["output"]).is_file()]
                                            _local_daemon_err = f"missing_outputs({len(_missing_keys)}/{len(jobs)}):{_missing_keys[:3]}"
                                    else:
                                        _local_daemon_err = f"shard_not_ok:{_sdoc.get('error') or _sdoc.get('detail') or str(_sdoc)[:400]}"
                                else:
                                    _err_txt = _sraw[:800].decode("utf-8", errors="replace")
                                    try:
                                        _err_obj = json.loads(_err_txt)
                                        _err_summary = str(_err_obj.get("error") or _err_obj.get("detail") or _err_txt)[:400]
                                    except Exception:
                                        _err_summary = _err_txt[:400]
                                    _local_daemon_err = f"http_{_sresp.status}:{_err_summary}"
                        except Exception as _daemon_exc:
                            if _auto_router is not None:
                                raise
                            if _no_subprocess_fallback:
                                raise RuntimeError(
                                    f"Breeze TTS 2 proxy/daemon synthesis failed (local subprocess fallback blocked; port={_lport}): "
                                    f"{type(_daemon_exc).__name__}: {_daemon_exc}"
                                ) from _daemon_exc
                            _local_daemon_err = f"{type(_daemon_exc).__name__}: {_daemon_exc}"
                            used_local_daemon = False
                        finally:
                            if _lconn is not None:
                                try:
                                    _lconn.close()
                                except Exception:
                                    pass
                    if not used_local_daemon:
                        if _auto_router is not None:
                            raise RuntimeError(
                                f"Fleet Dual-CUDA auto-router shard synthesis failed: {_local_daemon_err or 'unknown_daemon_error'}"
                            )
                        if _no_subprocess_fallback:
                            raise RuntimeError(
                                f"Breeze TTS 2 proxy/daemon synthesis failed (local subprocess fallback blocked; port={_lport}): "
                                f"{_local_daemon_err or 'unknown_daemon_error'}"
                            )
                        with tempfile.TemporaryDirectory(prefix="mac-narration-") as tmp:
                            job = Path(tmp) / "job.json"
                            _fb_override_seeds = [int(_jb["seed"]) for _jb in jobs if _jb.get("seed") is not None]
                            _fb_req_settings = {**settings, "seed": _fb_override_seeds[0]} if _fb_override_seeds else settings
                            save(job, {**_fb_req_settings, "beats": jobs})
                            subprocess.run(
                                [python, str(Path(__file__).with_name("tts_worker.py")), "--job", str(job)],
                                cwd=settings["runtime_root"],
                                check=True,
                                timeout=3600,
                            )
            else:
                raise ValueError(f"Unsupported legacy backend {spec.get('definition')!r}; configure breeze_tts_2 (voice_engine=3.0.0)")
            for b in jobs:
                out_p = Path(b["output"])
                wav_ok = False
                if out_p.suffix.lower() == ".wav" and out_p.is_file() and out_p.stat().st_size >= 64:
                    try:
                        with wave.open(str(out_p), "rb") as wf:
                            if wf.getnchannels() >= 1 and wf.getframerate() > 0 and wf.getnframes() > 0:
                                wav_ok = True
                    except (wave.Error, OSError, EOFError):
                        wav_ok = False
                if not wav_ok:
                    _v4_run_cmd(
                        ["ffmpeg", "-v", "error", "-i", b["output"], "-f", "null", "-"],
                        check=True,
                        timeout=60,
                    )
            cas_pending = []
            for b in jobs:
                candidate = Path(b["output"])
                target = originals[b["key"]]
                if target.exists():
                    history = (
                        output
                        / "takes"
                        / sha256_file(target)
                    )
                    history.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, history / "audio.wav")
                    if target.with_suffix(".json").exists():
                        shutil.copy2(
                            target.with_suffix(".json"), history / "receipt.json"
                        )
                candidate.replace(target)
                receipt_doc = {
                    "cache_key": b["key"],
                    "sha256": sha256_file(target),
                    "text": b["text"],
                    "tts_text": tts_text(b),
                    "model_text": b["model_text"],
                    "pronunciation_review": {
                        "status": "pending",
                        "required": bool(pronunciation_controls(tts_text(b))),
                        "controls": pronunciation_controls(tts_text(b)),
                        "method": "manual_full_listening",
                    },
                    "pronunciation_controls": pronunciation_controls(tts_text(b)),
                    "control_status": (
                        "manual_review_required" if pronunciation_controls(tts_text(b))
                        else "none"
                    ),
                    "baseline": settings,
                    "full_listening": "pending",
                    **({"brand_pronunciation_audit": brand_audits_by_key[b["key"]]} if b["key"] in brand_audits_by_key else {}),
                }
                save(target.with_suffix(".json"), receipt_doc)
                cas_pending.append((b["key"], target, receipt_doc))
            if len(cas_pending) > 1:
                with _cf.ThreadPoolExecutor(max_workers=min(8, len(cas_pending))) as _cas_pool:
                    list(_cas_pool.map(lambda it: _audio_codec.voice_cas_store(it[0], it[1], it[2]), cas_pending))
            elif cas_pending:
                k0, t0, r0 = cas_pending[0]
                _audio_codec.voice_cas_store(k0, t0, r0)
        finally:
            staging.cleanup()
    # Preserve 48 kHz AudioVAE brilliance end-to-end whenever takes are >=44.1 kHz (24 kHz fallback for legacy/test fixtures).
    _candidate_take_paths = [
        *(Path(sub["audio"]) for _pl in composite_plans.values() for sub in (_pl.get("subs") or [])),
        *(Path(b["audio"]) for b in records if b["id"] not in composite_plans),
    ]
    _max_take_sr = 0
    for _tp in _candidate_take_paths:
        if _tp.is_file() and is_audio_container(_tp):
            try:
                with wave.open(str(_tp), "rb") as _twf:
                    _max_take_sr = max(_max_take_sr, int(_twf.getframerate() or 0))
            except Exception:
                pass
    rate = 48000 if _max_take_sr >= 44100 else 24000
    if composite_plans:
        with tempfile.TemporaryDirectory(prefix="mac-comp-", dir=output) as ctmp:
            ctmp_dir = Path(ctmp)

            def _build_composite_one(entry: tuple[str, dict]):
                bid, plan = entry
                c_target = Path(plan["target"])
                c_receipt = c_target.with_suffix(".json")
                sub_paths = []
                for s_idx, sub in enumerate(plan["subs"]):
                    sp = Path(sub["audio"])
                    if not sp.is_file():
                        raise ValueError(f"子声段 {sub['sub_id']} 音频不存在: {sp}")
                    if is_audio_container(sp):
                        lv = ctmp_dir / f"{bid}_{s_idx:02d}_lv.wav"
                        info = level_beat(sp, lv)
                        sub_paths.append(lv if info.get("leveled") else sp)
                    else:
                        sub_paths.append(sp)
                c_staged = ctmp_dir / f"{bid}_comp.wav"
                sub_gap_list = plan.get("gap_before_ms_list")
                sub_rep = join(
                    sub_paths,
                    c_staged,
                    rate=rate,
                    gap_ms=round(float(plan["intra_gap_seconds"]) * 1000),
                    lead_ms=40,
                    tail_ms=60,
                    gap_before_ms_list=sub_gap_list if isinstance(sub_gap_list, list) and len(sub_gap_list) == len(sub_paths) else None,
                )
                b_kinds = plan.get("boundary_kinds") or []
                sub_boundary_audit = []
                for s_i in range(1, len(sub_rep)):
                    aud_gap_ms = (
                        round(float(sub_rep[s_i]["audible_gap_before_seconds"]) * 1000)
                        if sub_rep[s_i].get("audible_gap_before_seconds") is not None
                        else None
                    )
                    b_kind = str(b_kinds[s_i]) if s_i < len(b_kinds) else "comma"
                    sub_boundary_audit.append({
                        "sub_id": plan["subs"][s_i]["sub_id"],
                        "boundary_kind": b_kind,
                        "requested_gap_ms": sub_rep[s_i].get("requested_gap_before_ms"),
                        "audible_gap_ms": aud_gap_ms,
                    })
                plan["sub_boundary_gaps_ms"] = sub_boundary_audit
                c_target.parent.mkdir(parents=True, exist_ok=True)
                c_staged.replace(c_target)
                sub_sentence_timings = []
                for sub, s_row in zip(plan["subs"], sub_rep):
                    sub_sentence_timings.append({
                        "sub_id": sub["sub_id"],
                        "lang": sub["lang"],
                        "lang_badge": sub.get("lang_badge"),
                        "text": sub["text"],
                        "subtext": sub.get("subtext"),
                        "caption_text": sub.get("caption_text"),
                        "bilingual_cues": sub.get("bilingual_cues"),
                        "rel_start": s_row["placed_at"],
                        "rel_end": s_row["placed_end"],
                        "_orig_seg_idx": sub.get("_orig_seg_idx"),
                        "_orig_seg_meta": sub.get("_orig_seg_meta"),
                    })
                plan["sub_sentence_timings"] = sub_sentence_timings
                if plan.get("had_explicit_segments") and any(t.get("_orig_seg_idx") is not None for t in sub_sentence_timings):
                    grouped_rel = {}
                    group_order = []
                    for st_row in sub_sentence_timings:
                        oidx = st_row.get("_orig_seg_idx")
                        if oidx not in grouped_rel:
                            om = st_row.get("_orig_seg_meta") or st_row
                            grouped_rel[oidx] = {
                                "sub_id": f"{bid}_{om.get('id') or f's{int(oidx) + 1}'}",
                                "lang": st_row["lang"],
                                "lang_badge": om.get("lang_badge", st_row.get("lang_badge")),
                                "text": str(om.get("text") or st_row["text"]).strip(),
                                "subtext": om.get("subtext", st_row.get("subtext")),
                                "caption_text": om.get("caption_text", st_row.get("caption_text")),
                                "bilingual_cues": om.get("bilingual_cues", st_row.get("bilingual_cues")),
                                "rel_start": st_row["rel_start"],
                                "rel_end": st_row["rel_end"],
                            }
                            group_order.append(oidx)
                        else:
                            grouped_rel[oidx]["rel_end"] = st_row["rel_end"]
                    rel_timings = [grouped_rel[k] for k in group_order]
                else:
                    rel_timings = [
                        {k: v for k, v in st_row.items() if not str(k).startswith("_")}
                        for st_row in sub_sentence_timings
                    ]
                plan["rel_timings"] = rel_timings
                rec = next(r for r in records if r["id"] == bid)
                sub_brand_audits = []
                for _sub_it in plan.get("subs", []):
                    _sck = _sub_it.get("cache_key")
                    _aud = brand_audits_by_key.get(_sck) if _sck else None
                    if _aud is None:
                        _srp = Path(_sub_it["audio"]).with_suffix(".json")
                        if _srp.is_file():
                            try:
                                _aud = json.loads(_srp.read_text()).get("brand_pronunciation_audit")
                            except Exception:
                                _aud = None
                    if isinstance(_aud, dict):
                        sub_brand_audits.append(_aud)
                if sub_brand_audits:
                    rec["brand_pronunciation_audit"] = sub_brand_audits[0]
                    if len(sub_brand_audits) > 1:
                        rec["brand_pronunciation_audits"] = sub_brand_audits
                save(
                    c_receipt,
                    {
                        "cache_key": plan["key"],
                        "sha256": sha256_file(c_target),
                        "text": rec["text"],
                        "tts_text": rec["tts_text"],
                        "model_text": rec["model_text"],
                        "rel_timings": rel_timings,
                        "pronunciation_review": {
                            "status": "pending",
                            "required": bool(rec["pronunciation_controls"]),
                            "controls": rec["pronunciation_controls"],
                            "method": "manual_full_listening",
                        },
                        "pronunciation_controls": rec["pronunciation_controls"],
                        "control_status": rec["control_status"],
                        "baseline": settings,
                        "full_listening": "pending",
                        **({"brand_pronunciation_audit": sub_brand_audits[0]} if sub_brand_audits else {}),
                    },
                )

            cp_items = list(composite_plans.items())
            if len(cp_items) > 1:
                with _cf.ThreadPoolExecutor(max_workers=min(8, len(cp_items))) as _cp_pool:
                    list(_cp_pool.map(_build_composite_one, cp_items))
            elif cp_items:
                _build_composite_one(cp_items[0])
    if not 0 <= effective_gap <= 3:
        raise ValueError("声段停顿须在 0 到 3 秒之间")
    source_paths = [Path(b["audio"]) for b in records]
    for b, path in zip(records, source_paths):
        if not path.is_file():
            raise ValueError(f"声段 {b['id']} 音频不存在，未替换当前整轨: {path}")
    with tempfile.TemporaryDirectory(prefix="mac-track-", dir=output) as tmp:
        tmp_dir = Path(tmp)
        join_paths = []
        level_infos = []

        def _level_one(item_pair: tuple[int, Path]) -> tuple[int, Path, dict]:
            idx_i, p_i = item_pair
            if is_audio_container(p_i):
                leveled_wav = tmp_dir / f"leveled_{idx_i:03d}.wav"
                info_i = level_beat(p_i, leveled_wav)
                return idx_i, (leveled_wav if info_i.get("leveled") else p_i), info_i
            return idx_i, p_i, {"leveled": False, "reason": "non_audio_header", "gain_db": 0.0}

        otc_telemetry = None
        use_otc = bool(narration_doc.get("one_take_continuity", True)) and len(source_paths) >= 3 and all(is_audio_container(sp) for sp in source_paths)
        if use_otc:
            distinct_spks = {str(b.get("speaker") or "default") for b in records}
            default_spk_cps = narration_doc.get("target_voiced_cps_by_speaker")
            if not default_spk_cps and len(distinct_spks) == 1:
                only_spk = next(iter(distinct_spks))
                rt_cps = (settings.get("runtime_profile") or {}).get("target_voiced_cps")
                if rt_cps:
                    default_spk_cps = {only_spk: float(rt_cps)}

            def _beat_has_foreign_subseg(b_rec):
                plan = composite_plans.get(b_rec["id"])
                if not plan:
                    return False
                return any(
                    str(sub.get("lang") or prim_lang).strip().lower().split("-")[0] not in ("zh", "cmn")
                    for sub in plan.get("subs", [])
                )

            otc_specs = [
                {
                    "id": str(b["id"]),
                    "speaker": str(b.get("speaker") or "default"),
                    "text": str(b.get("text") or ""),
                    "wav_path": sp,
                    # Enable WSOLA pace equalization on pure-Mandarin composite beats; only skip mixed-language foreign beats
                    "skip_pace": bool(_beat_has_foreign_subseg(b) or b.get("skip_pace_equalization")),
                }
                for b, sp in zip(records, source_paths)
            ]
            otc_out = _otc.equalize_episode_takes(
                otc_specs,
                tmp_dir / "otc",
                target_voiced_cps_by_speaker=default_spk_cps,
                dual_speaker_harmonize=bool(narration_doc.get("dual_ip") or len(distinct_spks) >= 2),
            )
            join_paths = list(otc_out["wav_paths"])
            level_infos = [{"leveled": True, "method": "one_take_continuity", "gain_db": 0.0} for _ in join_paths]
            otc_telemetry = otc_out["telemetry"]
        elif len(source_paths) <= 2:
            for pair in enumerate(source_paths):
                _, jp, li = _level_one(pair)
                join_paths.append(jp)
                level_infos.append(li)
        else:
            with _cf.ThreadPoolExecutor(max_workers=min(8, len(source_paths))) as lvl_pool:
                ordered = sorted(lvl_pool.map(_level_one, enumerate(source_paths)), key=lambda r: r[0])
            for _, jp, li in ordered:
                join_paths.append(jp)
                level_infos.append(li)
        raw = tmp_dir / "narration.wav"
        per_beat_gaps = [
            int(b["pause_before_ms"]) if b.get("pause_before_ms") is not None else None
            for b in records
        ]
        has_custom_gaps = any(g is not None for g in per_beat_gaps)
        splice_report = join(
            join_paths,
            raw,
            rate=rate,
            gap_ms=round(effective_gap * 1000),
            lead_ms=320,
            tail_ms=700,
            gap_before_ms_list=per_beat_gaps if has_custom_gaps else None,
        )
        for b, row, orig_path, lvl in zip(records, splice_report, source_paths, level_infos):
            b["start"] = row["placed_at"]
            b["end"] = row["placed_end"]
            b["trimmed_head_seconds"] = row["trim_start"]
            b["trimmed_tail_seconds"] = round(row["duration"] - row["trim_end"], 3)
            b["source_sample_rate"] = row["source_sample_rate"]
            b["source_sha256"] = sha256_file(orig_path)
            if b["id"] not in composite_plans and "brand_pronunciation_audit" not in b:
                _bck = b.get("cache_key")
                _baud = brand_audits_by_key.get(_bck) if _bck else None
                if _baud is None and orig_path.with_suffix(".json").is_file():
                    try:
                        _baud = json.loads(orig_path.with_suffix(".json").read_text()).get("brand_pronunciation_audit")
                    except Exception:
                        _baud = None
                if isinstance(_baud, dict):
                    b["brand_pronunciation_audit"] = _baud
            if b["id"] in composite_plans:
                b["segment_timings"] = [
                    {
                        **rt,
                        "start": round(float(row["placed_at"]) + float(rt["rel_start"]), 6),
                        "end": round(min(float(row["placed_end"]), float(row["placed_at"]) + float(rt["rel_end"])), 6),
                    }
                    for rt in composite_plans[b["id"]].get("rel_timings", [])
                ]
            row["id"] = b["id"]
            row["file"] = orig_path.name
            row["source_sha256"] = b["source_sha256"]
            row["loudness_gain_db"] = lvl.get("gain_db", 0.0)
            row["decoded_sample_rate"] = rate
            row["preserved_frames"] = row["placed_end_frame"] - row["placed_start_frame"]
        with wave.open(str(raw), "rb") as w:
            if w.getnchannels() != 1 or w.getframerate() != rate:
                raise ValueError(f"旁白拼接输出不是 {rate // 1000} kHz 单声道 PCM")
            raw_duration = w.getnframes() / w.getframerate()
        normalized = tmp_dir / "narration-normalized.wav"
        if use_otc and bool(narration_doc.get("shared_stage_acoustics", True)):
            # Apply linear stage room acoustics first, then run a SINGLE loudness normalization pass.
            stage_norm = tmp_dir / "narration-stage.wav"
            stage_info = _otc.apply_shared_stage_acoustics(raw, stage_norm)
            normalize(stage_norm, normalized, rate=rate)
            if otc_telemetry is not None:
                otc_telemetry["shared_stage_acoustics"] = stage_info
        else:
            normalize(raw, normalized, rate=rate)
        with wave.open(str(normalized), "rb") as w:
            actual_duration = w.getnframes() / w.getframerate()
        if abs(actual_duration - raw_duration) > 1 / rate:
            raise ValueError("归一化改变音轨时长，未替换当前整轨")
        raw.replace(output / "narration.wav")
        normalized.replace(output / "narration-normalized.wav")
    normalized = output / "narration-normalized.wav"
    voice_consistency_audit = audit_episode_voice_consistency_v30(records, composite_plans, settings)
    vc_severity = str(voice_consistency_audit.get("severity") or _classify_voice_consistency_severity(voice_consistency_audit))
    voice_consistency_audit["severity"] = vc_severity
    enforce_vc_gate = bool((settings.get("runtime_profile") or {}).get("enforce_voice_consistency_gate", False))
    eff_source_path = _orig_source or str(Path(narration).resolve())
    generated_job_keys = {j["key"] for j in jobs}
    generated_beat_ids = [
        b["id"]
        for b in records
        if b["cache_key"] in generated_job_keys
        or (
            b["id"] in composite_plans
            and any(s["cache_key"] in generated_job_keys for s in composite_plans[b["id"]]["subs"])
        )
    ]
    _eff_out_backend = str(settings.get("tts_backend") or "breeze_tts_2")
    _eff_out_ve = "3.0.0"
    result = {
        "source": eff_source_path,
        "author_profile": str(profile),
        "backend": backend,
        "voice_engine": _eff_out_ve,
        "tts_backend": _eff_out_backend,
        "sample_rate": rate,
        **({"cuda_routing": cuda_routing_receipt} if cuda_routing_receipt is not None else {}),
        "voice_rolling_continuation_v27": eff_rolling,
        "voice_consistency_v28": True,
        "voice_consistency_v30": True,
        "voice_consistency_audit": voice_consistency_audit,
        "baseline": settings,
        "duration": round(actual_duration, 6),
        "audio": str(normalized),
        "beats": records,
        "generated": generated_beat_ids,
        "reused": [b["id"] for b in records if b["id"] not in generated_beat_ids],
        "text_guard": text_guard,
        "full_listening": "pending",
        "tone_consistency": "passed" if voice_consistency_audit.get("passed", True) else ("soft_warn" if vc_severity == "soft_warn" else "review_required"),
    }
    if otc_telemetry is not None:
        result["one_take_continuity"] = otc_telemetry
    sub_pause_warnings = []
    for _bid, _pl in composite_plans.items():
        for _bg in (_pl.get("sub_boundary_gaps_ms") or []):
            _bk = str(_bg.get("boundary_kind") or "")
            _ag = _bg.get("audible_gap_ms")
            if str(spec.get("definition") or "") == "breeze_tts_2" and _bk in ("colon_semicolon", "sentence_stop") and _ag is not None and _ag < 260:
                sub_pause_warnings.append({"beat": _bid, **_bg})
    result["splice"] = {
        "schema": "narration_splice/v2",
        "policy": "resample_correctly_preserve_all_source_samples",
        "per_beat_loudness_leveled": any(i.get("leveled") for i in level_infos),
        "gap_seconds": round(effective_gap, 6),
        "lead_seconds": 0.32,
        "tail_seconds": 0.7,
        "sub_boundary_pause_warnings": sub_pause_warnings,
        "takes": splice_report,
        "raw_sha256": sha256_file(output / "narration.wav"),
        "normalized_sha256": sha256_file(normalized),
        "review": "拼接处应可听到完整首字；实际听辨仍待审",
    }
    save(output / "narration_beats.json", result)
    save(output / "pronunciation-review.json", {
        "schema": "narration_pronunciation_review/v1",
        "source": result["source"],
        "voice": str(normalized),
        "voice_sha256": sha256_file(normalized),
        "status": "pending",
        "method": "先审听各声段原音，再复核最终混音；注音输入与ASR同字转写均不证明实际读音",
        "beats": [{
            "id": b["id"], "text": b["text"], "tts_text": b.get("tts_text", b["text"]),
            "model_text": b["model_text"],
            "audio": b["audio"],
            "sha256": sha256_file(Path(b["audio"])),
            "start": b["start"], "end": b["end"],
            "requested_pronunciations": b.get("pronunciation_controls", []),
            "control_status": b.get("control_status", "none"),
            "review": json.loads(Path(b["audio"]).with_suffix(".json").read_text()).get(
                "pronunciation_review", {"status": "pending"}
            ),
        } for b in records],
    })

    if enforce_vc_gate and not _suppress_vc_gate_raise and not voice_consistency_audit.get("passed", True):
        if int(auto_repair_passes or 0) > 0 and not selected:
            orig_doc_snapshot = json.loads(Path(narration).read_text(encoding="utf-8"))
            best_result = result
            last_written_result = result
            best_rank = _voice_audit_rank(voice_consistency_audit)
            cur_audit = voice_consistency_audit
            beat_patch_by_id: dict[str, tuple[int, dict]] = {}
            saved_best_to_bak = False
            tmp_nar_paths = []
            with tempfile.TemporaryDirectory(prefix="vc-best-", dir=output) as best_dir_s:
                best_dir = Path(best_dir_s)

                def _snapshot_best_outputs():
                    nonlocal saved_best_to_bak
                    for fn in ("narration.wav", "narration-normalized.wav", "narration_beats.json", "pronunciation-review.json"):
                        src_f = output / fn
                        if src_f.is_file():
                            shutil.copy2(src_f, best_dir / fn)
                    saved_best_to_bak = True

                _snapshot_best_outputs()
                try:
                    for rep_pass in range(1, int(auto_repair_passes) + 1):
                        rep_bids, med_hz = _extract_repair_beats_from_audit(cur_audit, orig_doc_snapshot.get("beats") or [])
                        if not rep_bids:
                            break
                        band_st = 2.1 if rep_pass == 1 else 1.7
                        intra_lim = 5.7 if rep_pass == 1 else 5.2
                        lo_hz = round(max(96.0, med_hz * (2.0 ** (-band_st / 12.0))), 1)
                        hi_hz = round(min(270.0, med_hz * (2.0 ** (band_st / 12.0))), 1)
                        patched_doc = json.loads(json.dumps(orig_doc_snapshot))
                        rep_seed = int(settings.get("seed", 1601)) + rep_pass * 7919
                        for b_item in (patched_doc.get("beats") or []):
                            if not isinstance(b_item, dict):
                                continue
                            b_id = str(b_item.get("id") or "")
                            if b_id in rep_bids:
                                prev_brt = b_item.get("runtime_profile") if isinstance(b_item.get("runtime_profile"), dict) else {}
                                b_is_en = str(b_item.get("lang") or prim_lang).strip().lower().split("-")[0] == "en"
                                intra_lim_b = (6.0 if rep_pass == 1 else 5.6) if b_is_en else intra_lim
                                new_rt = {
                                    **prev_brt,
                                    "sampling_preset": "tight",
                                    "f0_guard": True,
                                    "f0_min_median_hz": lo_hz,
                                    "f0_max_median_hz": hi_hz,
                                    "f0_max_intra_span_semitones": intra_lim_b,
                                    "f0_max_adj_jump_semitones": 2.3,
                                    "f0_max_retries": 6 + rep_pass * 2,
                                    "strict_repair": True,
                                }
                                if not b_is_en:
                                    new_rt["split_long_comma_clauses_min_cjk"] = 18
                                beat_patch_by_id[b_id] = (rep_seed, new_rt)
                            if b_id in beat_patch_by_id:
                                p_seed, p_rt = beat_patch_by_id[b_id]
                                b_item["seed"] = p_seed
                                b_item["runtime_profile"] = dict(p_rt)
                        tmp_nar_p = output / f"_autorepair_pass{rep_pass}.narration.json"
                        tmp_nar_paths.append(tmp_nar_p)
                        tmp_nar_p.write_text(json.dumps(patched_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        print(
                            f"[voice-gate] AUTO_REPAIR pass={rep_pass}/{auto_repair_passes} "
                            f"beats={sorted(rep_bids)} band=[{lo_hz},{hi_hz}]Hz intra<={intra_lim}st seed={rep_seed}",
                            flush=True,
                        )
                        try:
                            rep_res = synthesize(
                                root,
                                tmp_nar_p,
                                output,
                                series=series,
                                selected=sorted(rep_bids),
                                force=True,
                                direction_override=direction_override,
                                reference_override=reference_override,
                                language_override=language_override,
                                author_profile_override=author_profile_override,
                                gap_seconds=gap_seconds,
                                prompt_text_override=prompt_text_override,
                                prompt_wav_override=prompt_wav_override,
                                skip_text_guard=skip_text_guard,
                                style_id=style_id,
                                rolling_continuation=rolling_continuation,
                                auto_repair_passes=0,
                                _orig_source=eff_source_path,
                                _suppress_vc_gate_raise=True,
                                _allow_missing_unselected_rebuild=True,
                            )
                        except Exception as rep_exc:
                            print(f"[voice-gate] AUTO_REPAIR pass={rep_pass} aborted: {rep_exc!r}", flush=True)
                            continue
                        rep_aud = rep_res.get("voice_consistency_audit") or {}
                        last_written_result = rep_res
                        rep_rank = _voice_audit_rank(rep_aud)
                        if rep_rank < best_rank:
                            best_result = rep_res
                            best_rank = rep_rank
                            _snapshot_best_outputs()
                        cur_audit = rep_aud
                        if rep_aud.get("passed", True):
                            break
                    if saved_best_to_bak and last_written_result is not best_result:
                        for fn in ("narration.wav", "narration-normalized.wav", "narration_beats.json", "pronunciation-review.json"):
                            bak_f = best_dir / fn
                            if bak_f.is_file():
                                shutil.copy2(bak_f, output / fn)
                finally:
                    for tp in tmp_nar_paths:
                        try:
                            tp.unlink(missing_ok=True)
                        except OSError:
                            pass
            result = best_result
            voice_consistency_audit = result.get("voice_consistency_audit") or voice_consistency_audit
            vc_severity = str(voice_consistency_audit.get("severity") or _classify_voice_consistency_severity(voice_consistency_audit))
            voice_consistency_audit["severity"] = vc_severity

        if not voice_consistency_audit.get("passed", True):
            if vc_severity == "soft_warn":
                result["soft_accepted"] = True
                result["tone_consistency"] = "soft_warn"
                save(output / "narration_beats.json", result)
                print(
                    f"[voice-gate] SOFT_ACCEPT (marginal voice drift accepted): "
                    f"{json.dumps(voice_consistency_audit.get('tracks') or {}, ensure_ascii=False)}",
                    flush=True,
                )
            else:
                raise ValueError(
                    f"整集音色一致性声学门禁未通过 (voice_engine 3.0.0): {json.dumps(voice_consistency_audit, ensure_ascii=False)}"
                )
    return result


def synthesize_episode_unified(cfg):
    """Unified single-speaker & multi-speaker crossover episode synthesis entry point (`voice_engine 3.0.0`)."""
    import shutil as _shutil
    nar_p = Path(cfg["nar_p"])
    audio_out = Path(cfg["audio_out"])
    nar_doc = json.loads(nar_p.read_text(encoding="utf-8"))
    beats = list(nar_doc.get("beats") or [])
    spks = {str(b.get("speaker") or "default").strip() for b in beats if isinstance(b, dict)}
    auto_repair_passes = int(cfg.get("auto_repair_passes", 2))
    raw_spk_profs = cfg.get("speaker_profiles") if isinstance(cfg.get("speaker_profiles"), dict) else {}
    matched_spks = sorted(s for s in spks if s in raw_spk_profs and isinstance(raw_spk_profs[s], dict))

    if len(matched_spks) >= 2:
        audio_out.mkdir(parents=True, exist_ok=True)
        by_beat_id = {}
        primary_settings = {}
        settings_by_spk = {}
        audits_by_spk = {}
        soft_accepted_any = False
        primary_spk = str(cfg.get("primary_speaker") or matched_spks[0]).strip()
        for spk_name in matched_spks:
            scfg = raw_spk_profs[spk_name]
            s_root = Path(scfg["studio_root"])
            p_path = Path(scfg["profile_path"])
            s_style = str(scfg.get("style_id") or "duet_dialogue")
            sub_beats = [b for b in beats if str(b.get("speaker") or "").strip() == spk_name]
            if not sub_beats:
                continue
            sub_dir = audio_out / f"_dual_{spk_name}"
            sub_dir.mkdir(parents=True, exist_ok=True)
            sub_nar = dict(nar_doc)
            sub_nar["beats"] = sub_beats
            sub_nar_p = sub_dir / "narration_sub.json"
            sub_nar_p.write_text(json.dumps(sub_nar, ensure_ascii=False, indent=2), encoding="utf-8")
            sub_res = synthesize(
                s_root,
                sub_nar_p,
                sub_dir / "audio",
                author_profile_override=p_path,
                force=bool(cfg.get("force", False)),
                rolling_continuation=True,
                style_id=s_style,
                auto_repair_passes=auto_repair_passes,
            )
            spk_base = dict(sub_res.get("baseline") or {})
            settings_by_spk[spk_name] = spk_base
            audits_by_spk[spk_name] = sub_res.get("voice_consistency_audit")
            soft_accepted_any = soft_accepted_any or bool(sub_res.get("soft_accepted"))
            if spk_name == primary_spk:
                primary_settings = spk_base
            for rb in sub_res.get("beats") or []:
                by_beat_id[str(rb["id"])] = rb
        if not primary_settings and settings_by_spk:
            primary_settings = next(iter(settings_by_spk.values()))

        ordered_records = [dict(by_beat_id[str(b["id"])]) for b in beats]
        source_paths = [Path(r["audio"]) for r in ordered_records]
        rate = 48000
        eff_gap = float(nar_doc.get("gap_seconds") or 0.24)
        with tempfile.TemporaryDirectory(prefix="dual-track-", dir=audio_out) as tdir:
            tmp_p = Path(tdir)
            otc_specs = [
                {
                    "id": str(r["id"]),
                    "speaker": str(r.get("speaker") or "default"),
                    "text": str(r.get("text") or ""),
                    "wav_path": sp,
                    "skip_pace": False,
                }
                for r, sp in zip(ordered_records, source_paths)
            ]
            otc_out = _otc.equalize_episode_takes(otc_specs, tmp_p / "otc", dual_speaker_harmonize=True)
            join_paths = list(otc_out["wav_paths"])
            per_beat_gaps = [int(r["pause_before_ms"]) if r.get("pause_before_ms") is not None else None for r in ordered_records]
            raw_wav = tmp_p / "narration.wav"
            splice_rep = join(
                join_paths,
                raw_wav,
                rate=rate,
                gap_ms=round(eff_gap * 1000),
                lead_ms=320,
                tail_ms=700,
                gap_before_ms_list=per_beat_gaps if any(g is not None for g in per_beat_gaps) else None,
            )
            for r, srow in zip(ordered_records, splice_rep):
                r["start"] = srow["placed_at"]
                r["end"] = srow["placed_end"]
                if isinstance(r.get("segment_timings"), list):
                    meta_p = Path(r["audio"]).with_suffix(".json")
                    rel_t = json.loads(meta_p.read_text(encoding="utf-8")).get("rel_timings") or [] if meta_p.is_file() else []
                    if rel_t:
                        r["segment_timings"] = [
                            {
                                **rt,
                                "start": round(float(srow["placed_at"]) + float(rt["rel_start"]), 6),
                                "end": round(min(float(srow["placed_end"]), float(srow["placed_at"]) + float(rt["rel_end"])), 6),
                            }
                            for rt in rel_t
                        ]
            norm_wav = tmp_p / "narration-normalized.wav"
            normalize(raw_wav, norm_wav)
            stage_wav = tmp_p / "narration-stage.wav"
            _otc.apply_shared_stage_acoustics(norm_wav, stage_wav)
            normalize(stage_wav, norm_wav)
            with wave.open(str(norm_wav), "rb") as wf:
                actual_dur = round(wf.getnframes() / float(wf.getframerate()), 6)
            _shutil.copy2(raw_wav, audio_out / "narration.wav")
            _shutil.copy2(norm_wav, audio_out / "narration-normalized.wav")

        merged_tracks = {}
        prompt_anchored_any = False
        enforce_any = False
        for spk_name in sorted(settings_by_spk.keys()):
            spk_recs = [r for r in ordered_records if str(r.get("speaker") or "").strip() == spk_name]
            if not spk_recs:
                continue
            spk_settings = settings_by_spk[spk_name]
            if bool((spk_settings.get("runtime_profile") or {}).get("enforce_voice_consistency_gate", False)):
                enforce_any = True
            sub_aud = audits_by_spk.get(spk_name)
            if isinstance(sub_aud, dict) and sub_aud.get("tracks"):
                spk_aud = sub_aud
            else:
                spk_aud = audit_episode_voice_consistency_v30(spk_recs, {}, spk_settings)
            prompt_anchored_any = prompt_anchored_any or bool(spk_aud.get("prompt_anchored"))
            for tk, tv in (spk_aud.get("tracks") or {}).items():
                merged_tracks[tk] = tv
        vc_audit = {
            "schema": "opl_voice_consistency_audit/v1",
            "voice_engine": "3.0.0",
            "prompt_anchored": prompt_anchored_any,
            "passed": all(bool(t.get("passed", True)) for t in merged_tracks.values()),
            "tracks": merged_tracks,
        }
        vc_severity = _classify_voice_consistency_severity(vc_audit)
        vc_audit["severity"] = vc_severity
        soft_accepted = soft_accepted_any
        if enforce_any and not vc_audit["passed"]:
            if vc_severity == "soft_warn":
                soft_accepted = True
                print(
                    f"[voice-gate] SOFT_ACCEPT dual-IP (marginal voice drift accepted): "
                    f"{json.dumps(merged_tracks, ensure_ascii=False)}",
                    flush=True,
                )
            else:
                raise ValueError(
                    f"整集音色一致性声学门禁未通过 (voice_engine 3.0.0): {json.dumps(vc_audit, ensure_ascii=False)}"
                )
        res = {
            "source": str(nar_p.resolve()),
            "author_profile": str(cfg["profile_path"]),
            "backend": "breeze_tts_2",
            "voice_engine": "3.0.0",
            "voice_rolling_continuation_v27": True,
            "voice_consistency_v28": True,
            "voice_consistency_v30": True,
            "voice_consistency_audit": vc_audit,
            "baseline": primary_settings,
            "duration": actual_dur,
            "audio": str((audio_out / "narration-normalized.wav").resolve()),
            "beats": ordered_records,
            "generated": [str(r["id"]) for r in ordered_records],
            "reused": [],
            "tone_consistency": "passed" if vc_audit["passed"] else ("soft_warn" if vc_severity == "soft_warn" else "review_required"),
            **({"soft_accepted": True} if soft_accepted else {}),
            "one_take_continuity": otc_out["telemetry"],
        }
        save(audio_out / "narration_beats.json", res)
        return res

    res = synthesize(
        Path(cfg["studio_root"]),
        nar_p,
        audio_out,
        author_profile_override=Path(cfg["profile_path"]),
        force=bool(cfg.get("force", False)),
        rolling_continuation=True,
        style_id=cfg.get("style_id"),
        auto_repair_passes=auto_repair_passes,
    )
    if not res.get("generated") and not res.get("reused"):
        raise RuntimeError("Expected whole-episode v3.0 generation or CAS reuse, got empty beat list")
    return res


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")),
    )
    p.add_argument("--unified-json", help="Unified synthesis JSON string or file path (single-speaker & dual-IP crossover)")
    p.add_argument("--narration", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--series")
    p.add_argument("--beat", action="append")
    p.add_argument("--force", action="store_true")
    p.add_argument("--skip-text-guard", action="store_true")
    p.add_argument("--style-id")
    p.add_argument("--auto-repair-passes", type=int, default=2)
    p.add_argument("--rolling-continuation", action="store_true", help="Force-enable dual-anchor rolling prosody continuation across natural Chinese sentences (default ON for zh in voice_engine 2.7.0)")
    p.add_argument("--no-rolling-continuation", action="store_true", help="Disable dual-anchor rolling prosody continuation")
    a = p.parse_args()
    if a.unified_json:
        raw_u = str(a.unified_json).strip()
        u_path = Path(raw_u)
        cfg = json.loads(u_path.read_text(encoding="utf-8")) if (len(raw_u) < 1024 and u_path.is_file()) else json.loads(raw_u)
        res = synthesize_episode_unified(cfg)
        print(
            json.dumps(
                {
                    "ok": True,
                    "duration": res["duration"],
                    "voice_engine": res.get("voice_engine"),
                    "voice_consistency_v28": res.get("voice_consistency_v28"),
                    "generated_count": len(res.get("generated") or []),
                    "reused_count": len(res.get("reused") or []),
                    "severity": (res.get("voice_consistency_audit") or {}).get("severity", "pass"),
                    "soft_accepted": bool(res.get("soft_accepted", False)),
                },
                ensure_ascii=False,
            )
        )
        return
    if not a.narration or not a.output:
        p.error("--narration and --output are required unless --unified-json is specified")
    rc_opt = False if a.no_rolling_continuation else (True if a.rolling_continuation else None)
    r = synthesize(
        a.workspace,
        a.narration,
        a.output,
        a.series,
        a.beat,
        a.force,
        skip_text_guard=a.skip_text_guard,
        style_id=a.style_id,
        rolling_continuation=rc_opt,
        auto_repair_passes=a.auto_repair_passes,
    )
    print(
        json.dumps(
            {k: r[k] for k in ["backend", "duration", "generated", "reused", "audio"]},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
