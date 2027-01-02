#!/usr/bin/env python3
"""Single-episode narration synthesis, exact segment selection, and unified voice consistency gate."""
from __future__ import annotations

import argparse, concurrent.futures as _cf, hashlib, http.client as _hclient, io as _io, json, math, os, re, shutil, subprocess, tarfile as _tarfile, tempfile, urllib.parse as _uparse, wave
from pathlib import Path
from typing import Any

import _opl_audio_codec as _audio_codec
import one_take_continuity as _otc
import polyglot_seedvc as _polyglot_seedvc
from _opl_file_hash import sha256_file
from audio_baseline import is_audio_container, level_beat, normalize
from narration_splice import join
from narration_text_guard import validate_narration_beats
from workbench_config import load_author_profile, load_backend_profile, select_audio_backend
from workbench_core.native_exec import run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get
from workbench_core.probabilistic_profiles import get_voice_defaults as _v4_voice_defaults
from media_backend import expand

BREEZE_RUNTIME_PROFILE_KEYS = (
    "synthesis_mode", "two_turn_anchor_pair", "brand_anchor_pair", "brand_mode", "sampling_preset", "brand_sampling_preset",
    "guidance_scale", "instruction", "forbid_instruction_cfg", "best_of_n", "max_new_tokens", "prompt_only_continuation",
    "auto_lang_continuation", "rolling_beat_continuation", "enforce_voice_consistency_gate", "pace_guard", "target_voiced_cps",
    "max_cps_drift_ratio", "f0_guard", "f0_min_median_hz", "f0_max_median_hz", "f0_max_p98_hz", "f0_max_beat_jump_semitones",
    "f0_max_adj_jump_semitones", "f0_max_intra_span_semitones", "episode_p10_90_span_semitones", "episode_max_adj_jump_semitones",
    "max_intra_timbre_dist", "max_tilt_jump_db", "max_timbre_dist", "f0_max_retries", "trim_preroll_breath", "tts_backend",
    "delivery_style", "inference_timesteps", "cfg_value", "disable_direction_prefix", "retry_badcase", "max_len",
)
_FLOAT_RT_KEYS = ("guidance_scale", "target_voiced_cps", "max_cps_drift_ratio", "f0_min_median_hz", "f0_max_median_hz", "f0_max_p98_hz", "f0_max_beat_jump_semitones", "f0_max_adj_jump_semitones", "f0_max_intra_span_semitones", "episode_p10_90_span_semitones", "episode_max_adj_jump_semitones", "max_intra_timbre_dist", "max_tilt_jump_db", "max_timbre_dist", "cfg_value")
_INT_RT_KEYS = ("best_of_n", "max_new_tokens", "f0_max_retries", "inference_timesteps", "max_len")
_BOOL_RT_KEYS = ("forbid_instruction_cfg", "prompt_only_continuation", "auto_lang_continuation", "rolling_beat_continuation", "enforce_voice_consistency_gate", "pace_guard", "f0_guard", "trim_preroll_breath", "disable_direction_prefix", "retry_badcase")
ANNOTATION = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
_OPEN_Q, _CLOSE_Q = set("“‘「『《（(<"), set("”’」』》）)>")
_EN_ABBREV_TAILS = ("dr.", "mr.", "mrs.", "ms.", "prof.", "st.", "jr.", "sr.", "vs.", "etc.", "fig.", "no.", "approx.", "min.", "max.", "mg.", "ml.", "mmhg.", "e.g.", "i.e.", "a.m.", "p.m.", "u.s.", "u.k.")
_FP_KEYS = ("f0_med", "voiced_frames", "voiced_duration_s", "intra_f0_span_st", "timbre_vec", "spectral_tilt_db", "voiced_cps", "snr_db", "pause_hiss_p80_db", "active_rms_db")


def _merge_breeze_runtime_profile(base_profile, *layers):
    merged = {**{k: v for k, v in _v4_voice_defaults().items() if k in BREEZE_RUNTIME_PROFILE_KEYS}, **dict(base_profile or {})}
    for layer in layers:
        if not isinstance(layer, dict): continue
        for src in (layer.get("runtime_profile"), layer):
            if isinstance(src, dict):
                merged.update({k: src[k] for k in BREEZE_RUNTIME_PROFILE_KEYS if k in src and src[k] is not None})
    for keys, cast in ((_FLOAT_RT_KEYS, float), (_INT_RT_KEYS, int), (_BOOL_RT_KEYS, bool)):
        for k in keys:
            if k in merged and merged[k] is not None: merged[k] = cast(merged[k])
    return merged


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def save(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def validate_annotations(value: str) -> None:
    if re.search(r"<[^<>]*\||\|[^<>]*>", ANNOTATION.sub("", value)):
        raise ValueError("配音注音标记缺失文字、读音或闭合符号")


def tts_text(beat: dict[str, Any]) -> str:
    val = beat.get("tts_text", beat["text"])
    if not isinstance(val, str) or not val.strip(): raise ValueError(f"声段 {beat['id']} 的配音专用文本为空")
    validate_annotations(val)
    if ANNOTATION.sub(lambda m: m[1], val) != beat["text"]:
        raise ValueError(f"声段 {beat['id']} 的注音还原后与正文不同；请保留同一正文")
    return val


def narration_signature(beats):
    return [(b["id"], b["text"], tts_text(b)) for b in beats]


def audio_rejected(meta: dict[str, Any]) -> bool:
    return any((r.get("status") if isinstance(r := meta.get(f), dict) else r) in ("rejected", "failed") for f in ("pronunciation_review", "full_listening", "tone_consistency"))


def pronunciation_controls(value: str) -> list[dict[str, str]]:
    return [{"text": m.group(1), "pronunciation": m.group(2)} for m in ANNOTATION.finditer(value)]


def prepare_model_text(value: str, definition: str, model_root=None, *, lang=None) -> str:
    _ = model_root
    if definition != "breeze_tts_2":
        raise ValueError(f"已停用旧配音后端 {definition!r}；当前唯一生产后端为 breeze_tts_2 (voice_engine=3.0.0)")
    validate_annotations(value)
    from brand_rules import apply_tts_brand_pronunciations
    import breeze_homophone_compiler as _bhc
    return _bhc.compile_for_breeze(apply_tts_brand_pronunciations(value, lang=lang), lang=str(lang or "zh"), use_homophones=True, heal_commas=True, sanitize_punct=True)["tts_text"]


def resolve_voice_style_profile(author, style_id=None, format_mode=None):
    voice, merged = (author.get("voice", {}) if isinstance(author, dict) else {}), {}
    for bucket, key in (("style_profiles", style_id), ("track_profiles", format_mode)):
        node = voice.get(bucket, {})
        if key and isinstance(node, dict) and isinstance(node.get(key), dict): merged.update(node[key])
    return merged or None


def _is_yue_lang_tag(lang_raw: str) -> bool:
    lr = str(lang_raw or "").strip().lower()
    return lr in ("yue", "zh-yue", "cantonese") or lr.startswith("yue-")


def prompt_matches_language(prompt_text_val, target_lang, profile_lang="zh") -> bool:
    pt = str(prompt_text_val or "").strip()
    if not pt: return False
    tp, pp = str(target_lang or "zh").strip().lower().split("-")[0], str(profile_lang or "zh").strip().lower().split("-")[0]
    ty, py = _is_yue_lang_tag(target_lang), _is_yue_lang_tag(profile_lang)
    if ty or py: return ty and py and bool(re.search(r"[\u3400-\u9fff]", pt))
    if re.search(r"[\u3400-\u9fff]", pt): return tp in ("zh", "cmn")
    return ("en" if pp in ("zh", "cmn") else pp) == tp


def split_zh_natural_sentences(text, tts_text_val, min_total_cjk=34, *, colon_split_cjk=46, comma_split_cjk=52):
    plain, tts_s = (text or "").strip(), (tts_text_val or text or "").strip()
    _cjk = lambda s: len(re.findall(r"[\u4e00-\u9fff]", ANNOTATION.sub(r"\1", s)))
    if _cjk(plain) < min_total_cjk: return None

    def _stops(src: str) -> list[str]:
        out, buf, d = [], [], 0
        for i, ch in enumerate(src):
            buf.append(ch)
            if ch in _OPEN_Q: d += 1
            elif ch in _CLOSE_Q and d > 0:
                d -= 1
                if d == 0 and len(buf) >= 2 and buf[-2] in "。！？；":
                    if p := "".join(buf).strip(): out.append(p)
                    buf = []
            elif ch in "。！？；" and d == 0 and not (i + 1 < len(src) and src[i + 1] in _CLOSE_Q):
                if p := "".join(buf).strip(): out.append(p)
                buf = []
        if tail := "".join(buf).strip():
            if out and _cjk(tail) < 6: out[-1] += tail
            else: out.append(tail)
        return out

    def _pos(src: str, ch_t: str) -> list[int]:
        ps, d = [], 0
        for i, ch in enumerate(src):
            if ch in _OPEN_Q: d += 1
            elif ch in _CLOSE_Q and d > 0: d -= 1
            elif ch == ch_t and d == 0: ps.append(i)
        return ps

    def _sub(ps: str, ts: str) -> list[tuple[str, str]]:
        n = _cjk(ps)
        if n >= colon_split_cjk:
            pc, tc = _pos(ps, "："), _pos(ts, "：")
            if pc and len(pc) == len(tc):
                for a, b in zip(pc, tc):
                    lp, rp = ps[:a + 1].strip(), ps[a + 1:].strip()
                    if _cjk(lp) >= 12 and _cjk(rp) >= 12: return _sub(lp, ts[:b + 1].strip()) + _sub(rp, ts[b + 1:].strip())
        if n >= comma_split_cjk:
            pc, tc = _pos(ps, "，"), _pos(ts, "，")
            if pc and len(pc) == len(tc):
                half, mh = n / 2.0, (6 if int(comma_split_cjk) <= 24 else (10 if int(comma_split_cjk) <= 34 else 16))
                heads = ("看", "而", "可", "但", "却", "结果", "于是", "最终", "恰恰", "甚至", "同时", "便", "当", "一位", "几百年后", "从此")
                best, bs = None, -1e9
                for a, b in zip(pc, tc):
                    lp, rp = ps[:a + 1].strip(), ps[a + 1:].strip(); lc, rc = _cjk(lp), _cjk(rp)
                    if lc < mh or rc < mh: continue
                    sc = -abs(lc - half) * 1.2 + (8.0 if any(rp.startswith(h) for h in heads) else 0.0) + (18.0 if lc <= 48 and rc <= 48 else 0.0)
                    if sc > bs: bs, best = sc, (lp, rp, ts[:b + 1].strip(), ts[b + 1:].strip())
                if best: return _sub(best[0], best[2]) + _sub(best[1], best[3])
        return [(ps, ts)]

    p_s, t_s = _stops(plain), _stops(tts_s)
    if len(p_s) != len(t_s): return None
    exp: list[tuple[str, str]] = []
    for ps, ts in zip(p_s, t_s):
        if re.sub(r"\s+", "", ANNOTATION.sub(r"\1", ts)) != re.sub(r"\s+", "", ps): return None
        exp.extend(_sub(ps, ts))
    min_c, work, merged, i = (min(6, int(comma_split_cjk)) if int(comma_split_cjk) <= 24 else 9), list(exp), [], 0
    while i < len(work):
        ps_c, ts_c = work[i]; cn = _cjk(ps_c)
        if cn < min_c:
            if merged and _cjk(merged[-1][0]) + cn <= 48: merged[-1] = (merged[-1][0] + ps_c, merged[-1][1] + ts_c)
            elif i + 1 < len(work): work[i + 1] = (ps_c + work[i + 1][0], ts_c + work[i + 1][1])
            elif merged: merged[-1] = (merged[-1][0] + ps_c, merged[-1][1] + ts_c)
            else: merged.append((ps_c, ts_c))
        else: merged.append((ps_c, ts_c))
        i += 1
    if len(merged) < 2 or any(re.sub(r"\s+", "", ANNOTATION.sub(r"\1", ts)) != re.sub(r"\s+", "", ps) for ps, ts in merged): return None
    return merged


def _en_word_n(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text or ""))


def _is_en_abbrev_ending(chunk: str) -> bool:
    s = (chunk or "").rstrip().rstrip("\"'”’)]")
    if not s or not s.endswith("."): return False
    low = s.lower()
    return s.endswith("...") or any(low.endswith(ab) and (len(low) == len(ab) or not low[-(len(ab) + 1)].isalpha()) for ab in _EN_ABBREV_TAILS) or bool(re.search(r"(?:^|[\s(\"'“‘])[A-Za-z]\.$|(?:[A-Za-z]\.){2,}$", s))


def split_en_natural_sentences(text: str, tts_text_val: str | None = None, *, min_total_words: int = 24, max_sentence_words: int = 24, min_coalesce_words: int = 6):
    if _v4_cfg_get("en_sentence_split", "1").strip().lower() in ("0", "false", "no", "off"): return None
    plain, tts_s = (text or "").strip(), (tts_text_val if tts_text_val is not None else text or "").strip() or (text or "").strip()
    if _en_word_n(plain) < int(min_total_words): return None

    def _expand(src: str) -> list[str]:
        raw_p, start, n = [], 0, len(src)
        for m in re.finditer(r"([.!?]+[\"'”’)\]]*)(\s+)", src):
            pstr, cand, np_ = m.group(1), src[start:m.end(1)].strip(), m.end(2)
            if (pstr.startswith(".") and ".." in pstr) or not cand or _is_en_abbrev_ending(cand) or (np_ < n and src[np_].isdigit() and pstr == "." and re.search(r"\d\.$", cand)): continue
            raw_p.append(cand); start = np_
        if t := src[start:].strip(): raw_p.append(t)

        def _sub(s: str) -> list[str]:
            wc = _en_word_n(s)
            if wc < 32: return [s]
            for pat in (r"\s+[—–]\s+", r";\s+", r":\s+", *((r",\s+",) if wc >= 36 else ())):
                bp, bd = None, 1e9
                for m in re.finditer(pat, s):
                    l = s[:m.start()].strip() if ("—" in m.group(0) or "–" in m.group(0)) else s[:m.end()].strip(); r = s[m.end():].strip()
                    lw, rw = _en_word_n(l), _en_word_n(r)
                    if lw >= 10 and rw >= 10 and abs(lw - wc / 2.0) < bd: bd, bp = abs(lw - wc / 2.0), (l, r)
                if bp: return _sub(bp[0]) + _sub(bp[1])
            return [s]

        work, merged, cap, i = [x for p in raw_p for x in _sub(p)], [], int(max_sentence_words) + 6, 0
        while i < len(work):
            cur, cw = work[i], _en_word_n(work[i])
            if cw < int(min_coalesce_words):
                if merged and _en_word_n(merged[-1]) + cw <= cap: merged[-1] += f" {cur}"
                elif i + 1 < len(work) and _en_word_n(work[i + 1]) + cw <= cap: work[i + 1] = f"{cur} {work[i + 1]}"
                elif merged: merged[-1] += f" {cur}"
                else: merged.append(cur)
            else: merged.append(cur)
            i += 1
        return merged

    ps = _expand(plain)
    if len(ps) < 2: return None
    if tts_s == plain: return [(s, s) for s in ps]
    ts = _expand(tts_s)
    return list(zip(ps, ts)) if len(ts) == len(ps) else None


def classify_sub_boundary_gap_ms(prev_text: str, backend_def: str = "breeze_tts_2", *, lang: str = "zh") -> tuple[str, int]:
    tail = (prev_text or "").rstrip().rstrip("”’」』》）)> ")
    ch, is_b = (tail[-1] if tail else ""), str(backend_def or "breeze_tts_2").strip().lower() == "breeze_tts_2"
    if str(lang or "zh").strip().lower().split("-")[0] == "en":
        if ch in ".!?" and not _is_en_abbrev_ending(tail): return "sentence_stop", (360 if is_b else 280)
        return ("colon_semicolon", 300 if is_b else 220) if ch in ":;" else ("comma", 240 if is_b else 160)
    if ch in "。！？!?": return "sentence_stop", (480 if is_b else 320)
    return ("colon_semicolon", 420 if is_b else 260) if ch in "：；:" else ("comma", 280 if is_b else 180)


def _read_pcm_wav_mono(path_obj: Path):
    import numpy as np
    with wave.open(str(path_obj), "rb") as wf:
        sr, nch, sw, raw_b = wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.readframes(wf.getnframes())
    if sw == 2: arr = np.frombuffer(raw_b, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4: arr = np.frombuffer(raw_b, dtype=np.int32).astype(np.float32) / 2147483648.0
    else: return None, 0
    return (arr.reshape(-1, nch).mean(axis=1) if nch > 1 else arr), int(sr)


def _extract_fp_from_meta(src: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(src, dict): return None
    for cand in (src, src.get("acoustic_fingerprint"), src.get("acoustics")):
        if isinstance(cand, dict) and cand.get("f0_med") is not None and cand.get("voiced_frames") is not None and cand.get("intra_f0_span_st") is not None:
            return {k: cand[k] for k in _FP_KEYS if k in cand and cand[k] is not None}
    return None


def _pack_fingerprint(evt: dict[str, Any]) -> dict[str, Any] | None:
    return _extract_fp_from_meta(evt)


def audit_episode_voice_consistency_v30(records, composite_plans, settings, *, acoustic_events: dict[str, dict[str, Any]] | None = None):
    """Post-splice whole-episode F0 & timbre consistency audit; reuses `beat_events`/receipt acoustic fingerprints when present."""
    try:
        import numpy as np, tts_worker as _vw
    except Exception as exc:
        return {"schema": "opl_voice_consistency_audit/v1", "voice_engine": "3.0.0", "prompt_anchored": bool(settings.get("prompt_text")), "passed": True, "skipped_reason": repr(exc), "tracks": {}}

    ev_by_key: dict[str, dict[str, Any]] = {}
    for src in (settings.get("beat_events"), acoustic_events):
        if isinstance(src, dict):
            for k, v in src.items():
                if fp := _extract_fp_from_meta(v): ev_by_key[str(k)] = fp
        elif isinstance(src, list):
            for v in src:
                if isinstance(v, dict) and (k := v.get("key") or v.get("cache_key")) and (fp := _extract_fp_from_meta(v)): ev_by_key[str(k)] = fp

    ref_f0_med, ref_intra_st = None, None
    anc = settings.get("prompt_wav_path") or settings.get("reference")
    if anc and Path(anc).is_file() and is_audio_container(Path(anc)):
        try:
            ra, rsr = _read_pcm_wav_mono(Path(anc))
            if ra is not None and rsr > 0:
                aac = _vw.measure_waveform_acoustics(ra, rsr)
                ref_f0_med, ref_intra_st = aac.get("f0_med"), aac.get("intra_f0_span_st")
        except Exception:
            pass

    rt_prof = settings.get("runtime_profile") or {}
    limits = _vw.resolve_f0_guard_limits(ref_f0_med, rt_prof)
    intra_cap = max(4.35, float(rt_prof.get("f0_max_intra_span_semitones") or 4.35) + 0.35, min(7.8, float(ref_intra_st) + 0.35) if ref_intra_st and float(ref_intra_st) > 0 else 0.0)
    p10_cap = max(3.65, float(rt_prof.get("episode_p10_90_span_semitones") or 3.65))
    adj_cap = max(3.95, float(rt_prof.get("episode_max_adj_jump_semitones") or ((float(rt_prof["f0_max_adj_jump_semitones"]) + 1.85) if rt_prof.get("f0_max_adj_jump_semitones") else 0.0) or 3.95))
    prim_lang = str(settings.get("language") or "zh").strip().lower().split("-")[0]

    tracks_in: dict[tuple[str, str], list[tuple[str, Path, str, dict[str, Any] | None]]] = {}
    for b in records:
        bid = b["id"]
        src_units = composite_plans[bid].get("subs", []) if bid in composite_plans else [b]
        for u in src_units:
            ul = str(u.get("lang") or prim_lang).strip().lower().split("-")[0]
            us = str(u.get("speaker") or b.get("speaker") or "default")
            uid = str(u.get("sub_id") or u.get("id") or bid)
            ck = str(u.get("cache_key") or "")
            fp = ev_by_key.get(ck) or _extract_fp_from_meta(u)
            if fp is None and (rp := Path(u["audio"]).with_suffix(".json")).is_file():
                try: fp = _extract_fp_from_meta(json.loads(rp.read_text()))
                except Exception: fp = None
            tracks_in.setdefault((us, ul), []).append((uid, Path(u["audio"]), str(u.get("text") or ""), fp))

    def _measure_if_missing(item_t):
        idx_u, uid_v, wp, txt_u, fp = item_t
        if fp is not None: return idx_u, uid_v, txt_u, fp
        if not wp.is_file() or not is_audio_container(wp): return idx_u, uid_v, txt_u, None
        try: arr, sr = _read_pcm_wav_mono(wp)
        except Exception: return idx_u, uid_v, txt_u, None
        if arr is None or sr <= 0 or arr.size < int(sr * 0.9): return idx_u, uid_v, txt_u, None
        return idx_u, uid_v, txt_u, _vw.measure_waveform_acoustics(arr, sr, spoken_units=_vw.estimate_spoken_units(txt_u))

    tracks_summary, all_ok = {}, True
    for (spk, lcode), items in tracks_in.items():
        if lcode not in ("zh", "cmn", "yue", "en") or len(items) < 3: continue
        t_intra_cap = max(intra_cap, 5.8) if lcode == "en" else intra_cap
        lo_b, hi_b = float(limits["min_median_hz"]) - 5.0, float(limits["max_median_hz"]) + 7.0
        indexed = [(i, *it) for i, it in enumerate(items)]
        need_io = sum(1 for it in indexed if it[4] is None)
        if need_io > 2:
            with _cf.ThreadPoolExecutor(max_workers=min(8, need_io)) as pool:
                rows_m = sorted(pool.map(_measure_if_missing, indexed), key=lambda r: r[0])
        else:
            rows_m = [_measure_if_missing(it) for it in indexed]
        f0s, u_rows, intras, tvecs, oob_n, off, seen_off = [], [], [], [], 0, [], set()
        for _, uid_s, txt_u, ac in rows_m:
            if not ac or ac.get("f0_med") is None or int(ac.get("voiced_frames") or 0) < 16: continue
            if ac.get("voiced_duration_s") is not None and float(ac["voiced_duration_s"]) < 1.20: continue
            fv, iv = float(ac["f0_med"]), float(ac.get("intra_f0_span_st") or 0.0)
            f0s.append(fv); u_rows.append((uid_s, fv, iv, txt_u)); intras.append(iv)
            if ac.get("timbre_vec"): tvecs.append(ac["timbre_vec"])
            is_oob = bool(lcode in ("zh", "cmn", "yue") and spk == "default" and (fv < lo_b or fv > hi_b))
            if is_oob: oob_n += 1
            if iv > t_intra_cap or is_oob:
                off.append({"beat_id": uid_s.split(".s", 1)[0], "unit_id": uid_s, "sub_idx": int(uid_s.split(".s", 1)[1]) if ".s" in uid_s and uid_s.split(".s", 1)[1].isdigit() else None, "intra_f0_span_st": round(iv, 3), "f0_med": round(fv, 1), "is_oob": is_oob, "text_preview": txt_u[:48]})
                seen_off.add(uid_s)
        if len(f0s) < 3: continue
        af0 = np.asarray(f0s, dtype=np.float64); med_hz = float(np.median(af0))
        p10_90 = round(12.0 * math.log2(float(np.percentile(af0, 90)) / max(1.0, float(np.percentile(af0, 10)))), 3)
        max_adj = round(max((abs(12.0 * math.log2(f0s[i + 1] / f0s[i])) for i in range(len(f0s) - 1) if f0s[i] > 0 and f0s[i + 1] > 0), default=0.0), 3)
        max_intra = round(max(intras, default=0.0), 3)
        max_td = round(max((_vw._timbre_distance(tvecs[i], tvecs[i + 1]) or 0.0 for i in range(len(tvecs) - 1)), default=0.0), 4)
        ok = (oob_n == 0) and (p10_90 <= p10_cap) and (max_adj <= adj_cap) and (max_intra <= t_intra_cap)
        all_ok = all_ok and ok
        ent: dict[str, Any] = {
            "unit_count": len(f0s), "ref_f0_med": ref_f0_med, "f0_min": round(float(np.min(af0)), 1), "f0_med": round(med_hz, 1), "f0_max": round(float(np.max(af0)), 1),
            "span_st": round(12.0 * math.log2(float(np.max(af0)) / max(1.0, float(np.min(af0)))), 3), "p10_90_span_st": p10_90, "max_adj_jump_st": max_adj, "max_intra_span_st": max_intra, "max_adj_timbre_dist": max_td, "oob_units": oob_n,
            "caps": {"p10_90_span_st": round(p10_cap, 3), "max_adj_jump_st": round(adj_cap, 3), "max_intra_span_st": round(t_intra_cap, 3)}, "passed": ok,
        }
        if not ok:
            def _push(us_a, fv_a, iv_a, tx_a, rsn):
                if us_a in seen_off: return
                seen_off.add(us_a)
                off.append({"beat_id": us_a.split(".s", 1)[0], "unit_id": us_a, "sub_idx": int(us_a.split(".s", 1)[1]) if ".s" in us_a and us_a.split(".s", 1)[1].isdigit() else None, "intra_f0_span_st": round(iv_a, 3), "f0_med": round(fv_a, 1), "is_oob": False, "reason": rsn, "text_preview": tx_a[:48]})
            if max_adj > adj_cap and len(u_rows) >= 2:
                for i in range(len(u_rows) - 1):
                    ua, fa, ia, ta = u_rows[i]; ub, fb, ib, tb = u_rows[i + 1]
                    if fa > 0 and fb > 0 and (j := abs(12.0 * math.log2(fb / fa))) > adj_cap - 0.15:
                        da, db = abs(12.0 * math.log2(fa / max(1.0, med_hz))), abs(12.0 * math.log2(fb / max(1.0, med_hz)))
                        for target_r in (((ua, fa, ia, ta), (ub, fb, ib, tb)) if min(da, db) > 1.6 else ((ua, fa, ia, ta) if da >= db else (ub, fb, ib, tb),)):
                            _push(*target_r, f"adj_jump:{round(j, 2)}st")
            if not off and p10_90 > p10_cap and u_rows:
                _push(*max(u_rows, key=lambda r: abs(12.0 * math.log2(max(1.0, r[1]) / max(1.0, med_hz)))), "p10_90_outlier")
            if off:
                off.sort(key=lambda x: (bool(x.get("is_oob")), x.get("intra_f0_span_st", 0.0) if x.get("intra_f0_span_st", 0.0) > t_intra_cap else 0.0, abs(float(x.get("f0_med") or med_hz) - med_hz)), reverse=True)
                ent["offending_beats"] = off[:6]
        tracks_summary[f"{spk}:{lcode}"] = ent
    out = {"schema": "opl_voice_consistency_audit/v1", "voice_engine": "3.0.0", "prompt_anchored": bool(settings.get("prompt_text")), "passed": all_ok, "tracks": tracks_summary}
    out["severity"] = _classify_voice_consistency_severity(out)
    return out


def _classify_voice_consistency_severity(audit) -> str:
    if not isinstance(audit, dict) or audit.get("passed", True): return "pass"
    failed = False
    for trk in (audit.get("tracks") or {}).values():
        if not isinstance(trk, dict) or trk.get("passed", True): continue
        failed = True; caps = trk.get("caps") or {}
        if int(trk.get("oob_units") or 0) > 0 or float(trk.get("max_adj_jump_st") or 0.0) > float(caps.get("max_adj_jump_st") or 99.0) + 0.50 or float(trk.get("p10_90_span_st") or 0.0) > float(caps.get("p10_90_span_st") or 99.0) + 0.35 or float(trk.get("max_intra_span_st") or 0.0) > float(caps.get("max_intra_span_st") or 99.0) + 0.50:
            return "hard_fail"
    return "soft_warn" if failed else "pass"


def _voice_audit_rank(audit):
    sev = str((audit or {}).get("severity") or _classify_voice_consistency_severity(audit))
    ov = sum(int(t.get("oob_units") or 0) * 5.0 + max(0.0, float(t.get("max_adj_jump_st") or 0.0) - float((t.get("caps") or {}).get("max_adj_jump_st") or 99.0)) + max(0.0, float(t.get("p10_90_span_st") or 0.0) - float((t.get("caps") or {}).get("p10_90_span_st") or 99.0)) + max(0.0, float(t.get("max_intra_span_st") or 0.0) - float((t.get("caps") or {}).get("max_intra_span_st") or 99.0)) for t in ((audit or {}).get("tracks") or {}).values() if isinstance(t, dict) and not t.get("passed", True))
    return (0 if sev == "pass" else (1 if sev == "soft_warn" else 2), round(ov, 4))


def _resolve_parent_beat_id(raw_id, valid_ids) -> str:
    s = str(raw_id or "").strip()
    if s in valid_ids: return s
    return next((s.split(sep, 1)[0] for sep in (".s", "_s", "_p", ".") if sep in s and s.split(sep, 1)[0] in valid_ids), "")


def _extract_repair_beats_from_audit(audit, rows):
    valid, targets, med_hz = {str(b.get("id") or "") for b in rows if isinstance(b, dict) and b.get("id")}, [], 132.0
    for trk in ((audit or {}).get("tracks") or {}).values():
        if not isinstance(trk, dict) or trk.get("passed", True): continue
        if trk.get("f0_med"): med_hz = float(trk["f0_med"])
        for ob in (trk.get("offending_beats") or []):
            if (bid := _resolve_parent_beat_id(ob.get("beat_id") or ob.get("unit_id"), valid)) and bid not in targets: targets.append(bid)
    return targets[:4], med_hz


audit_episode_voice_consistency_v28 = audit_episode_voice_consistency_v30


def _collect_acoustic_events(raw_beats: Any, out_map: dict[str, dict[str, Any]]) -> None:
    if isinstance(raw_beats, list):
        for ev in raw_beats:
            if isinstance(ev, dict) and (k := ev.get("key") or ev.get("cache_key")) and (fp := _pack_fingerprint(ev)):
                out_map[str(k)] = fp


def _verify_brand_takes(jobs, brand_jobs_meta, brand_audits_by_key, settings, staging_dir: Path, lport: int, rt_runs: Path | None, _bpg) -> None:
    from fleet_cuda_pool import _tts_auth_headers as _fcp_auth_hdrs
    for bjb in (j for j in jobs if j["key"] in brand_jobs_meta):
        brule, bout = brand_jobs_meta[bjb["key"]], Path(bjb["output"])
        beval = _bpg.evaluate_brand_take(bout, brule)
        if beval.get("passed"):
            brand_audits_by_key[bjb["key"]] = {**beval, "attempts": 1, "wave": 0}; continue
        best_eval, best_path, base_seed, total_att, chosen_wave = beval, bout, int(bjb.get("seed", settings.get("seed", 1601))), 1, 0
        waves = [(1, str(bjb["model_text"]), [base_seed + (k + 1) * 997 for k in range(max(2, int(brule.get("max_candidates", 8))) - 1)])]
        if isinstance(fb := brule.get("fallback_text_sub"), list) and len(fb) == 2:
            try: fb_txt = re.sub(str(fb[0]), str(fb[1]), str(bjb["model_text"]))
            except re.error: fb_txt = str(bjb["model_text"])
            if fb_txt != str(bjb["model_text"]): waves.append((2, fb_txt, [base_seed + (k + 11) * 1009 for k in range(6)]))
        cand_tmp = staging_dir / f"_brand_cands_{bjb['key']}"; cand_tmp.mkdir(parents=True, exist_ok=True)
        for w_idx, w_txt, w_seeds in waves:
            brt = {**(bjb.get("runtime_profile") or settings.get("runtime_profile") or {}), "rolling_beat_continuation": False, "f0_guard": False}
            pair = brt.get("two_turn_anchor_pair") or brt.get("brand_anchor_pair")
            has_2t = isinstance(pair, list) and len(pair) == 2
            if has_2t: brt.update(synthesis_mode="two_turn", two_turn_anchor_pair=pair)
            use_ov = (not has_2t) and bool(brule.get("apply_anchor_override", True)) and bool(brule.get("prompt_wav_path"))
            pwav = brule["prompt_wav_path"] if use_ov else (bjb.get("prompt_wav_path") or settings.get("prompt_wav_path"))
            ptxt = str(brule.get("prompt_text") or "") if use_ov else str(bjb.get("prompt_text") if "prompt_text" in bjb else (settings.get("prompt_text") or ""))
            w_beats = [{"key": f"{bjb['key']}_bw{w_idx}_{ci}", "id": f"{bjb['id']}_bw{w_idx}_{ci}", "text": bjb["text"], "model_text": w_txt, "lang": bjb.get("lang", settings.get("language", "zh")), "direction": bjb.get("direction", settings.get("direction", "")), "seed": sd, "output": str(cand_tmp / f"{bjb['key']}_bw{w_idx}_{ci}.wav"), "runtime_profile": brt, **({"synthesis_mode": "two_turn", "two_turn_anchor_pair": pair} if has_2t else {}), **({"prompt_wav_path": pwav, "prompt_text": ptxt} if pwav else {})} for ci, sd in enumerate(w_seeds)]
            w_body = json.dumps({**settings, "runtime_profile": brt, "beats": w_beats, **({"prompt_wav_path": pwav, "prompt_text": ptxt} if pwav else {})}, ensure_ascii=False).encode("utf-8")
            wc = _hclient.HTTPConnection("127.0.0.1", lport, timeout=600.0)
            try:
                wc.request("POST", "/synthesize-shard?format=json", body=w_body, headers=_fcp_auth_hdrs({"Content-Type": "application/json", "Content-Length": str(len(w_body))}))
                wr, wraw = wc.getresponse(), None
                wraw = wr.read()
            finally: wc.close()
            if wr.status != 200: continue
            wdoc = json.loads(wraw.decode("utf-8"))
            wmap = {Path(op).name: Path(op) for op in (wdoc.get("outputs") or []) if isinstance(op, str) and op.strip()}
            for wb in w_beats:
                lp = Path(wb["output"]); src = wmap.get(lp.name) or (rt_runs / lp.parent.name / lp.name if rt_runs else None)
                if src is not None and src.is_file():
                    shutil.copy2(src, lp)
                    try: src.unlink()
                    except OSError: pass
                if not lp.is_file(): continue
                total_att += 1; cev = _bpg.evaluate_brand_take(lp, brule)
                if float(cev.get("score", -999.0)) > float(best_eval.get("score", -999.0)): best_eval, best_path, chosen_wave = cev, lp, w_idx
            if best_eval.get("passed"): break
        if best_path != bout and best_path.is_file(): shutil.copy2(best_path, bout)
        brand_audits_by_key[bjb["key"]] = {**best_eval, "attempts": total_att, "wave": chosen_wave}
        if not best_eval.get("passed") and _v4_cfg_get("brand_pronunciation_strict", "0").strip() == "1":
            raise RuntimeError(f"brand_pronunciation_gate_failed:{bjb['id']}:{best_eval.get('reason')}")


def _dispatch_breeze_jobs(root: Path, jobs: list[dict[str, Any]], settings: dict[str, Any], staging_dir: Path, python_bin: str, brand_jobs_meta, brand_audits_by_key, acoustic_events: dict[str, dict[str, Any]], _bpg):
    import fleet_cuda_router as _fcr
    cuda_receipt = None
    with _fcr.auto_fleet_cuda_proxy_scope(root, settings) as auto_router:
        used, err = False, ""
        disabled = _v4_cfg_get("disable_local_tts_daemon", "0").strip() == "1"
        lport = int(_v4_cfg_get("local_tts_port", "18940") or "18940")
        proxy_active = (not disabled) and (lport != 18940 or _v4_cfg_get("bili_dual_cuda_proxy_active", None) == "1" or _v4_cfg_get("fleet_cuda_proxy_active", None) == "1")
        no_fb = _v4_cfg_get("tts_no_subprocess_fallback", "0").strip().lower() in ("1", "true", "yes", "on") or proxy_active
        ov_seeds = [int(jb["seed"]) for jb in jobs if jb.get("seed") is not None]
        req_settings = {**settings, "seed": ov_seeds[0]} if ov_seeds else settings
        body = json.dumps({**req_settings, "beats": jobs}, ensure_ascii=False).encode("utf-8")

        if not disabled and not proxy_active:
            import opl_tts_client as _gw_cli
            gw_url = _gw_cli.resolve_fleet_gateway_url()
            if gw_url and _gw_cli.probe_gateway_reachable(gw_url):
                gwp = _uparse.urlparse(gw_url); conn = None
                try:
                    hdrs = _gw_cli.build_gateway_tts_headers(req_settings, extra={"Content-Type": "application/json", "Content-Length": str(len(body)), "Accept": "application/x-tar"})
                    conn = (_hclient.HTTPSConnection if gwp.scheme == "https" else _hclient.HTTPConnection)(gwp.hostname or "127.0.0.1", gwp.port or 18945, timeout=3600.0)
                    conn.request("POST", "/v1/tts/synthesize-shard?format=tar", body=body, headers=hdrs)
                    resp = conn.getresponse(); graw = resp.read()
                    if resp.status == 200 and "tar" in str(resp.getheader("Content-Type") or "").lower():
                        rcpt_raw = str(resp.getheader("X-Opl-Tts-Receipt") or "").strip()
                        rcpt_doc = json.loads(_uparse.unquote(rcpt_raw)) if rcpt_raw else {}
                        _collect_acoustic_events(rcpt_doc.get("beats") if isinstance(rcpt_doc, dict) else None, acoustic_events)
                        stage_names = {Path(jb["output"]).name for jb in jobs}
                        with _tarfile.open(fileobj=_io.BytesIO(graw), mode="r:*") as tf:
                            for m in tf.getmembers():
                                bn = Path(m.name).name if m.isfile() else ""
                                if bn in stage_names and (fh := tf.extractfile(m)) is not None:
                                    dst = staging_dir / bn; tmp_p = dst.with_suffix(".wav.tmp"); tmp_p.write_bytes(fh.read()); tmp_p.replace(dst)
                        if all(Path(b["output"]).is_file() for b in jobs):
                            used, cuda_receipt = True, {**(rcpt_doc if isinstance(rcpt_doc, dict) else {}), "node_id": str(resp.getheader("X-Opl-Routed-Node") or "fleet-gateway").strip(), "via": "opl-fleet-gateway"}
                    else: err = f"fleet_gateway_http_{resp.status}:{graw[:240]!r}"
                except Exception as exc: err = f"fleet_gateway_err:{exc}"
                finally:
                    if conn:
                        try: conn.close()
                        except Exception: pass

        if not disabled and not used:
            from fleet_cuda_pool import _tts_auth_headers as _fcp_auth_hdrs
            conn = None
            try:
                conn = _hclient.HTTPConnection("127.0.0.1", lport, timeout=3.0); conn.request("GET", "/healthz")
                lr = conn.getresponse(); lh = json.loads(lr.read().decode("utf-8")) if lr.status == 200 else {}; conn.close(); conn = None
                if lr.status != 200 or not lh.get("ok"): err = f"healthz_failed(status={lr.status}, body={lh})"
                else:
                    conn = _hclient.HTTPConnection("127.0.0.1", lport, timeout=3600.0)
                    conn.request("POST", "/synthesize-shard?format=json", body=body, headers=_fcp_auth_hdrs({"Content-Type": "application/json", "Content-Length": str(len(body))}))
                    sr_ = conn.getresponse(); sraw = sr_.read()
                    if sr_.status == 200 and (sdoc := json.loads(sraw.decode("utf-8"))).get("ok"):
                        _collect_acoustic_events(sdoc.get("beats"), acoustic_events)
                        cuda_receipt = dict(sdoc["cuda_receipt"]) if isinstance(sdoc.get("cuda_receipt"), dict) else (dict(auto_router.last_receipt) if auto_router is not None and getattr(auto_router, "last_receipt", None) else None)
                        out_map = {Path(op).name: Path(op) for op in (sdoc.get("outputs") or []) if isinstance(op, str) and op.strip()}
                        rt_runs = Path(str(lh.get("runtime_root"))).expanduser() / "runs" if lh.get("runtime_root") else None
                        for jb in jobs:
                            dst = Path(jb["output"])
                            if dst.is_file(): continue
                            src = out_map.get(dst.name) or (rt_runs / dst.parent.name / dst.name if rt_runs else None)
                            if src is not None and src.is_file():
                                dst.parent.mkdir(parents=True, exist_ok=True); tp = dst.with_suffix(".wav.tmp"); shutil.copy2(src, tp); tp.replace(dst)
                                try: src.unlink()
                                except OSError: pass
                        if all(Path(b["output"]).is_file() for b in jobs):
                            used = True; _verify_brand_takes(jobs, brand_jobs_meta, brand_audits_by_key, settings, staging_dir, lport, rt_runs, _bpg)
                        else: err = f"missing_outputs({sum(not Path(b['output']).is_file() for b in jobs)}/{len(jobs)})"
                    else: err = f"http_{sr_.status}:{sraw[:320].decode('utf-8', 'replace')}"
            except Exception as exc:
                if auto_router is not None or no_fb: raise RuntimeError(f"Breeze TTS 2 proxy/daemon synthesis failed (port={lport}); local subprocess fallback blocked: {type(exc).__name__}: {exc}") from exc
                err = f"{type(exc).__name__}: {exc}"
            finally:
                if conn:
                    try: conn.close()
                    except Exception: pass

        if not used:
            if auto_router is not None or no_fb: raise RuntimeError(f"Fleet/daemon shard synthesis failed ({err or 'unknown_daemon_error'}); local subprocess fallback blocked")
            with tempfile.TemporaryDirectory(prefix="mac-narration-") as tmp:
                job_p = Path(tmp) / "job.json"; save(job_p, {**req_settings, "beats": jobs})
                subprocess.run([python_bin, str(Path(__file__).with_name("tts_worker.py")), "--job", str(job_p)], cwd=settings["runtime_root"], check=True, timeout=3600)
                if (res_p := job_p.with_suffix(".result.json")).is_file():
                    try: _collect_acoustic_events(json.loads(res_p.read_text()).get("beats"), acoustic_events)
                    except Exception: pass
    return cuda_receipt


def _plan_unit(
    unit_id: str, raw_text: str, raw_tts: str, u_dir: str, u_lang: str, u_spk: str, u_raw_seed: Any, u_rt_dict: Any, b_rt_dict: Any,
    *, settings: dict[str, Any], spec_def: str, model_obj: Any, root: Path, output: Path, eff_rolling: bool, force: bool, is_selected: bool,
    rolling_prev_by_track: dict, rolling_track_all_jobs: dict, rolling_track_missed: set, brand_jobs_meta: dict, jobs: list, _bpg,
    is_composite_sub: bool = False,
) -> dict[str, Any]:
    obj = {"id": unit_id, "text": raw_text, "tts_text": raw_tts}
    spoken = tts_text(obj); actual = prepare_model_text(spoken, spec_def, model_obj, lang=u_lang); controls = pronunciation_controls(spoken)
    u_prim = u_lang.lower().split("-")[0]; trk = (u_spk, u_prim)
    en_xling = is_composite_sub and u_prim == "en"
    clear_mismatch = is_composite_sub and bool(settings.get("prompt_text")) and not en_xling and not prompt_matches_language(settings.get("prompt_text"), u_lang, settings.get("language", "zh"))
    eff_s = {**settings, "direction": u_dir, **({"language": u_lang} if is_composite_sub else {})}
    rt_ovr = None
    if isinstance(b_rt_dict, dict) or isinstance(u_rt_dict, dict):
        rt_ovr = _merge_breeze_runtime_profile(settings.get("runtime_profile", {}), b_rt_dict, u_rt_dict)
        eff_s["runtime_profile"] = rt_ovr
    if clear_mismatch:
        eff_s = {k: v for k, v in eff_s.items() if k not in ("prompt_text", "prompt_wav_path", "prompt_wav_sha256")}
        if isinstance(eff_s.get("runtime_profile"), dict): rt_ovr = {**eff_s["runtime_profile"], "pace_guard": False, "prompt_only_continuation": False}; eff_s["runtime_profile"] = rt_ovr
    elif en_xling and isinstance(eff_s.get("runtime_profile"), dict):
        rt_ovr = {**eff_s["runtime_profile"], "pace_guard": False, "prompt_only_continuation": False}; eff_s["runtime_profile"] = rt_ovr
    b_rule = _bpg.match_brand_anchor_rule(actual, u_lang, root, reference_path=eff_s.get("reference") or eff_s.get("prompt_wav_path"), current_prompt_text=eff_s.get("prompt_text")) if (not clear_mismatch and not en_xling and not _is_yue_lang_tag(u_lang)) else None
    has_2t = False
    if b_rule is not None:
        crt = dict(rt_ovr if isinstance(rt_ovr, dict) else (eff_s.get("runtime_profile") or {})); crt["rolling_beat_continuation"] = False
        bp = crt.get("brand_anchor_pair") or crt.get("two_turn_anchor_pair"); has_2t = isinstance(bp, list) and len(bp) == 2
        if has_2t and not crt.get("synthesis_mode"):
            crt.update(synthesis_mode="two_turn", two_turn_anchor_pair=bp)
            if crt.get("brand_sampling_preset"): crt["sampling_preset"] = crt["brand_sampling_preset"]
        rt_ovr = crt; eff_s["runtime_profile"] = rt_ovr
        if (not has_2t) and b_rule.get("apply_anchor_override", True) and b_rule.get("prompt_wav_path"):
            eff_s.update(prompt_wav_path=b_rule["prompt_wav_path"], prompt_wav_sha256=b_rule["prompt_wav_sha256"], prompt_text=str(b_rule.get("prompt_text") or ""))
    c_in: dict[str, Any] = {"text": raw_text, "settings": eff_s, "voice_engine_series": "3.0"}
    if _polyglot_seedvc.is_polyglot_seedvc_lang(u_lang): c_in["polyglot_backend"] = "seedvc_v1"
    if b_rule is not None and not (isinstance(eff_s.get("runtime_profile"), dict) and eff_s["runtime_profile"].get("two_turn_anchor_pair")) and b_rule.get("apply_anchor_override", True) and b_rule.get("prompt_wav_sha256"):
        c_in.update(brand_anchor_sha256=b_rule["prompt_wav_sha256"], brand_anchor_prompt_text=str(b_rule.get("prompt_text") or ""))
    if eff_rolling and u_prim in ("zh", "cmn", "yue") and b_rule is None: c_in["rolling_prev_model_text"] = rolling_prev_by_track.get(trk, "")
    seed = int(u_raw_seed) if u_raw_seed is not None else None
    if seed is not None: c_in["beat_seed"] = seed
    if spoken != raw_text: c_in["tts_text"] = spoken
    if actual != spoken: c_in["model_text"] = actual
    if controls: c_in["pronunciation_controls"] = controls
    key = digest(c_in)
    if eff_rolling and u_prim in ("zh", "cmn", "yue"): rolling_prev_by_track[trk] = actual
    target = output / "segments" / f"{key}.wav"; rcpt = target.with_suffix(".json")
    valid = False
    if target.is_file() and rcpt.is_file():
        meta = json.loads(rcpt.read_text())
        valid = meta.get("sha256") == sha256_file(target) and meta.get("tts_text", meta.get("text")) == spoken and meta.get("model_text", meta.get("tts_text", meta.get("text"))) == actual and not audio_rejected(meta)
    cand = {**obj, "speaker": u_spk if u_spk != "default" else None, "direction": u_dir, "lang": u_lang, "model_text": actual, "output": str(target), "key": key, **({"seed": seed} if seed is not None else {}), **({"prompt_text": ""} if clear_mismatch else {}), **({"runtime_profile": rt_ovr} if rt_ovr is not None else {})}
    if b_rule is not None:
        if (not has_2t) and b_rule.get("apply_anchor_override", True) and b_rule.get("prompt_wav_path"):
            cand.update(prompt_wav_path=b_rule["prompt_wav_path"], prompt_text=str(b_rule.get("prompt_text") or ""))
        brand_jobs_meta[key] = b_rule
    if eff_rolling and u_prim in ("zh", "cmn", "yue") and is_selected is None: rolling_track_all_jobs.setdefault(trk, []).append(cand)
    if (not valid) or (force and (is_selected is None or is_selected)):
        target.parent.mkdir(exist_ok=True)
        cas_hit = None if force else _audio_codec.voice_cas_lookup(key, target, expected_tts_text=spoken, expected_model_text=actual)
        if cas_hit is not None: save(rcpt, cas_hit); valid = True
        else:
            jobs.append(cand)
            if eff_rolling and u_prim in ("zh", "cmn", "yue") and is_selected is None: rolling_track_missed.add(trk)
    return {"spoken": spoken, "actual": actual, "controls": controls, "key": key, "target": target, "valid": valid}


def synthesize(
    root, narration, output, series=None, selected=None, force=False, direction_override=None, reference_override=None,
    language_override=None, author_profile_override=None, gap_seconds=None, prompt_text_override=None, prompt_wav_override=None,
    skip_text_guard=False, style_id=None, rolling_continuation=None, auto_repair_passes=2, seed_override=None,
    _orig_source=None, _suppress_vc_gate_raise=False, _allow_missing_unselected_rebuild=False,
):
    root, output = Path(root).resolve(), Path(output).resolve(); output.mkdir(parents=True, exist_ok=True)
    nar_doc = json.loads(Path(narration).read_text()); rows = nar_doc["beats"]; ids = [b["id"] for b in rows]
    if not rows or len(ids) != len(set(ids)) or any(not str(b.get("text", "")).strip() and not b.get("segments") for b in rows):
        raise ValueError("旁白声段缺失、重复或为空")
    for b in rows:
        if isinstance(b.get("segments"), list) and b["segments"]:
            if not str(b.get("text", "")).strip(): b["text"] = " ".join(str(s.get("text", "")).strip() for s in b["segments"] if str(s.get("text", "")).strip())
            b.setdefault("tts_text", b["text"])
    if selected and set(selected) - set(ids): raise ValueError("指定声段不存在")
    profile, author = load_author_profile(root=root, series_id=series, profile_path=author_profile_override)
    _, backends = load_backend_profile(root=root); backend = select_audio_backend(author, backends); spec = expand(backends["audio"][backend])
    if spec["definition"] != "breeze_tts_2":
        raise ValueError(f"当前唯一支持已登记的 breeze_tts_2 (voice_engine=3.0.0) 后端，拒绝旧后端 {spec.get('definition')!r}")
    voice = author.get("voice", {})
    style_profile = resolve_voice_style_profile(author, style_id or nar_doc.get("voice_style_id") or nar_doc.get("style_id"), nar_doc.get("format_mode") or nar_doc.get("solo_track"))
    eff_gap = float(gap_seconds if gap_seconds is not None else nar_doc.get("gap_seconds", style_profile.get("gap_seconds", 0.26) if style_profile else 0.26))
    locate = lambda v: str((root / Path(v).expanduser()).resolve())
    settings: dict[str, Any] = {
        "backend": backend, "definition": spec["definition"],
        "direction": direction_override or nar_doc.get("direction") or (style_profile.get("direction") if style_profile else None) or voice.get("direction", "平静、自然、清晰"),
        "language": language_override or nar_doc.get("language") or (style_profile.get("language") if style_profile else None) or voice.get("language", "zh"),
        "seed": int(seed_override if seed_override is not None else (nar_doc.get("seed") if nar_doc.get("seed") is not None else 1601)),
    }
    if (bid_s := (style_profile.get("baseline_id") if style_profile else None) or voice.get("baseline_id")): settings["baseline_id"] = bid_s
    runtime = Path(locate(spec["root"])) if spec.get("root") else (Path.home() / "ai/breeze-tts-prod")
    model = Path(locate(spec["model_root"])) if spec.get("model_root") else (runtime / "checkpoints/Breeze-TTS-2")
    rt_profile = _merge_breeze_runtime_profile(spec.get("runtime_profile", {}), voice, style_profile, nar_doc.get("runtime_profile") if isinstance(nar_doc.get("runtime_profile"), dict) else None)
    import tts_engine_plugins as _tep
    eff_doc_lang = str(settings["language"] or "zh").strip().lower()
    base_ref = str(voice.get("reference_audio") or "").strip()
    auto_route = _tep.resolve_unified_language_route(eff_doc_lang, author_voice=voice, style_profile=style_profile, author_assets_dir=Path(locate(base_ref)).parent if base_ref else None)
    rt_profile.update(unified_lang_route=auto_route["route"], gender=auto_route["gender"])
    exp_raw = str(nar_doc.get("tts_backend") or (style_profile.get("tts_backend") if style_profile else None) or rt_profile.get("tts_backend") or "").strip().lower()
    eff_backend = ("chatterbox" if exp_raw in ("chatterbox", "chatterbox_mtl", "chatterbox-multilingual") else "voxcpm_2") if _is_yue_lang_tag(eff_doc_lang) else ({"voxcpm2": "voxcpm_2", "voxcpm": "voxcpm_2", "chatterbox_mtl": "chatterbox", "chatterbox-multilingual": "chatterbox"}.get(exp_raw or auto_route["tts_backend"] or "breeze_tts_2", exp_raw if exp_raw in ("voxcpm_2", "chatterbox") else "breeze_tts_2"))
    rt_profile["tts_backend"] = settings["tts_backend"] = eff_backend
    if auto_route["route"] == "en_breeze_xling" and eff_backend == "breeze_tts_2":
        for k in ("synthesis_mode", "guidance_scale", "instruction"): rt_profile.setdefault(k, auto_route[k])
    if eff_backend in ("voxcpm_2", "chatterbox"):
        for k in ("two_turn_anchor_pair", "brand_anchor_pair", "synthesis_mode", "forbid_instruction_cfg"): rt_profile.pop(k, None)
        if eff_backend == "voxcpm_2":
            for k, d in (("inference_timesteps", 25), ("cfg_value", 1.82), ("best_of_n", 1), ("auto_lang_continuation", True), ("rolling_beat_continuation", True)): rt_profile.setdefault(k, auto_route.get(k, d))
            if "disable_direction_prefix" in auto_route: rt_profile.setdefault("disable_direction_prefix", auto_route["disable_direction_prefix"])
    for pk in ("two_turn_anchor_pair", "brand_anchor_pair"):
        if isinstance(rp := rt_profile.get(pk), list) and rp: rt_profile[pk] = [{**it, "wav": locate(it["wav"])} if isinstance(it, dict) and it.get("wav") else it for it in rp]
    psr = float((style_profile or voice).get("pitch_shift_ratio", 1.0))
    if abs(psr - 1.0) > 1e-4:
        if not 0.5 <= psr <= 2.0: raise ValueError(f"pitch_shift_ratio 超出安全范围 [0.5, 2.0]: {psr}")
        settings["pitch_shift_ratio"] = psr
    exp_pt = prompt_text_override is not None or "prompt_text" in nar_doc
    pt_val = prompt_text_override if prompt_text_override is not None else (nar_doc["prompt_text"] if "prompt_text" in nar_doc else (style_profile["prompt_text"] if style_profile and "prompt_text" in style_profile else (_auto := auto_route.get("prompt_text", voice.get("prompt_text")))))
    p_src_lang = eff_doc_lang if (not exp_pt and not (style_profile and "prompt_text" in style_profile) and "prompt_text" in auto_route) else ((style_profile.get("language") if style_profile and "prompt_text" in style_profile else None) or voice.get("language", "zh"))
    prim_lang = eff_doc_lang.split("-")[0]
    if not exp_pt and not (str(rt_profile.get("synthesis_mode") or "").lower() == "cross_lingual_edit" or prim_lang == "en") and pt_val and not prompt_matches_language(pt_val, eff_doc_lang, p_src_lang):
        pt_val, rt_profile["prompt_only_continuation"], rt_profile["pace_guard"] = "", False, False
    pw_val = prompt_wav_override if prompt_wav_override is not None else (nar_doc["prompt_wav_path"] if "prompt_wav_path" in nar_doc else (style_profile["prompt_wav_path"] if style_profile and "prompt_wav_path" in style_profile else auto_route.get("prompt_wav_path", voice.get("prompt_wav_path"))))
    if auto_route.get("direction") and not (style_profile and style_profile.get("direction")) and not nar_doc.get("direction"): settings["direction"] = auto_route["direction"]
    ref_val = reference_override or (style_profile.get("reference_audio") if style_profile else None) or auto_route.get("reference_audio") or voice["reference_audio"]
    if not (pt_val and str(pt_val).strip()): rt_profile["prompt_only_continuation"] = False
    settings.update(reference=locate(ref_val), model_root=str(model), runtime_root=str(runtime), device=spec.get("device", "cuda"), runtime_profile=rt_profile, pronunciation_control="breeze_homophone_and_two_turn_anchor_v3")
    if pt_val and str(pt_val).strip():
        pw = locate(pw_val) if pw_val else settings["reference"]
        settings.update(prompt_text=str(pt_val).strip(), prompt_wav_path=pw, **({"prompt_wav_sha256": sha256_file(Path(pw))} if Path(pw).is_file() else {}))
    if eff_backend == "voxcpm_2" and _is_yue_lang_tag(eff_doc_lang) and os.environ.get("OPL_ALLOW_YUE_REFONLY_FALLBACK", "0").strip() != "1":
        pw_s, pt_s = str(settings.get("prompt_wav_path") or "").strip(), str(settings.get("prompt_text") or "").strip()
        if not pw_s or not pt_s or not Path(pw_s).is_file(): raise FileNotFoundError(f"粤语 voxcpm_2 双槽合成 fail-closed：缺少有效 Slot 2 prompt_wav_path={pw_s!r} 或 prompt_text")
    for k, p in (("reference_sha256", Path(settings["reference"])), ("model_config_sha256", model / "config.json"), ("worker_sha256", Path(__file__).with_name("tts_worker.py")), ("homophone_compiler_sha256", Path(__file__).with_name("breeze_homophone_compiler.py"))):
        if p.is_file(): settings[k] = sha256_file(p)
    py_bin = os.path.abspath(os.path.expanduser(spec.get("python", str(runtime / ".venv/bin/python"))))

    text_guard = validate_narration_beats(rows, normalize=bool(rt_profile.get("normalize", False)), language=eff_doc_lang, compliance_profile=str(nar_doc.get("compliance_profile") or _v4_cfg_get("compliance_profile", None) or "").strip() or None)
    if text_guard["errors"] and not skip_text_guard:
        raise ValueError("旁白配音前置断句/文本门禁未通过: " + "; ".join(f"{e.get('beat')}: [{e['code']}] {e['message']}" for e in text_guard["errors"][:5]))
    eff_rolling = bool(rolling_continuation) if rolling_continuation is not None else (bool(nar_doc["rolling_beat_continuation"]) if "rolling_beat_continuation" in nar_doc else (bool(rt_profile["rolling_beat_continuation"]) if "rolling_beat_continuation" in rt_profile else (prim_lang in ("zh", "cmn") or (_is_yue_lang_tag(eff_doc_lang) and eff_backend == "voxcpm_2"))))
    if eff_rolling: settings["runtime_profile"] = {**rt_profile, "rolling_beat_continuation": True}

    import brand_pronunciation_gate as _bpg
    bpg_rules = _bpg.get_brand_anchor_rules()

    def _expand_zh(pt: str, tt: str, sl: str, covr: int | None):
        is_b = eff_backend == "breeze_tts_2" and not _is_yue_lang_tag(sl)
        ec = max(16, int(covr)) if covr is not None else (76 if is_b else 52)
        sp = split_zh_natural_sentences(pt, tt, min_total_cjk=min(48 if is_b else 34, ec), colon_split_cjk=min(64 if is_b else 46, max(24, ec)), comma_split_cjk=ec)
        base, changed, out_p = (list(sp) if sp else [(pt, tt)]), bool(sp), []
        if not bpg_rules or _is_yue_lang_tag(sl): return base if sp else []
        for ps, ts in base:
            if bs := _bpg.split_clause_before_brand(ps, ts, lang=sl, rules=bpg_rules): changed = True; out_p.extend(bs)
            else: out_p.append((ps, ts))
        return out_p if changed else []

    def _base_tails(b_raw: dict[str, Any]) -> dict[tuple[str, str], tuple[str, str]]:
        tails, b_l, b_sp = {}, str(b_raw.get("lang") or prim_lang).strip(), str(b_raw.get("speaker") or "default")
        items = [(s, str(s.get("lang") or b_l).strip(), str(s.get("speaker") or b_sp), f"{b_raw['id']}_{s.get('id') or f's{i + 1}'}") for i, s in enumerate(b_raw["segments"])] if isinstance(b_raw.get("segments"), list) and b_raw["segments"] else [(b_raw, b_l, b_sp, b_raw["id"])]
        for obj, lr, spk, uid in items:
            lp = lr.lower().split("-")[0]
            if lp not in ("zh", "cmn", "yue"): continue
            st = str(obj.get("text") or "").strip(); ts = tts_text({"id": uid, "text": st, "tts_text": str(obj.get("tts_text", st)).strip()})
            bp = _expand_zh(st, ts, lr, None); tails[(spk, lp)] = (lr, bp[-1][1] if bp else ts)
        return tails

    eff_rows = []
    for b in rows:
        segs_o = b.get("segments"); raw_co = (b.get("runtime_profile") or {}).get("split_long_comma_clauses_min_cjk") if isinstance(b.get("runtime_profile"), dict) else None
        covr = int(raw_co) if raw_co is not None and int(raw_co) > 0 else None
        if isinstance(segs_o, list) and segs_o:
            exp_s, any_sp = [], False
            for oi, s in enumerate(segs_o):
                slr = str(s.get("lang") or b.get("lang") or prim_lang).strip(); slp = slr.lower().split("-")[0]
                st, stt = str(s.get("text") or "").strip(), tts_text({"id": f"{b['id']}_{s.get('id') or f's{oi + 1}'}", "text": str(s.get("text") or "").strip(), "tts_text": str(s.get("tts_text", s.get("text") or "")).strip()})
                sp = _expand_zh(st, stt, slr, covr) if (eff_rolling and slp in ("zh", "cmn", "yue")) else (split_en_natural_sentences(st, stt) if slp == "en" else None)
                if sp:
                    any_sp = True; bsid = str(s.get("id") or f"s{oi + 1}")
                    exp_s.extend({**s, "id": f"{bsid}_p{pi + 1}", "text": ps, "tts_text": ts, "lang": slr, "_orig_seg_idx": oi, "_orig_seg_meta": dict(s)} for pi, (ps, ts) in enumerate(sp))
                else: exp_s.append({**s, "_orig_seg_idx": oi, "_orig_seg_meta": dict(s)})
            bc = {**b, "segments": exp_s, "_had_explicit_segments": True}
            if eff_rolling and covr is not None and (bt := _base_tails(b)): bc["_orig_rolling_tails"] = bt
            eff_rows.append(bc); continue
        blr = str(b.get("lang") or prim_lang).strip(); blp = blr.lower().split("-")[0]
        sp = _expand_zh(str(b.get("text") or ""), tts_text(b), prim_lang, covr) if (eff_rolling and prim_lang in ("zh", "cmn", "yue") and blp in ("zh", "cmn", "yue")) else (split_en_natural_sentences(str(b.get("text") or ""), tts_text(b)) if blp == "en" else None)
        if sp:
            bc = {**b, "_had_explicit_segments": False, "segments": [{"id": f"s{i + 1}", "text": ps, "tts_text": ts, "lang": prim_lang if blp in ("zh", "cmn", "yue") else blr} for i, (ps, ts) in enumerate(sp)]}
            if eff_rolling and covr is not None and blp in ("zh", "cmn", "yue") and (bt := _base_tails(b)): bc["_orig_rolling_tails"] = bt
            eff_rows.append(bc)
        else: eff_rows.append(b)
    rows = eff_rows

    jobs, records, composite_plans, brand_jobs_meta, brand_audits, acoustic_events = [], [], {}, {}, {}, {}
    r_prev, r_all, r_miss = {}, {}, set()
    for b in rows:
        segs = b.get("segments")
        is_sel = None if not selected else (b["id"] in selected)
        if isinstance(segs, list) and segs:
            subs, all_ctrl = [], []
            for si, seg in enumerate(segs):
                sid = f"{b['id']}_{seg.get('id') or f's{si + 1}'}"
                pl = _plan_unit(sid, str(seg["text"]).strip(), str(seg.get("tts_text", seg["text"])).strip(), str(seg.get("direction") or b.get("direction") or settings["direction"]).strip(), str(seg.get("lang") or b.get("lang") or settings["language"]).strip(), str(seg.get("speaker") or b.get("speaker") or "default"), seg.get("seed") if seg.get("seed") is not None else b.get("seed"), seg.get("runtime_profile"), b.get("runtime_profile"), settings=settings, spec_def=spec["definition"], model_obj=model, root=root, output=output, eff_rolling=eff_rolling, force=force, is_selected=is_sel, rolling_prev_by_track=r_prev, rolling_track_all_jobs=r_all, rolling_track_missed=r_miss, brand_jobs_meta=brand_jobs_meta, jobs=jobs, _bpg=_bpg, is_composite_sub=True)
                all_ctrl.extend(pl["controls"])
                subs.append({**seg, "sub_id": sid, "lang": str(seg.get("lang") or b.get("lang") or settings["language"]).strip(), "direction": str(seg.get("direction") or b.get("direction") or settings["direction"]).strip(), "text": str(seg["text"]).strip(), "tts_text": pl["spoken"], "model_text": pl["actual"], "audio": str(pl["target"]), "cache_key": pl["key"]})
            if eff_rolling and isinstance(b.get("_orig_rolling_tails"), dict):
                for trk, (tl, tt) in b["_orig_rolling_tails"].items(): r_prev[trk] = prepare_model_text(tt, spec["definition"], model, lang=tl)
            b_kinds, g_list = ["start"], [None]
            for i in range(1, len(subs)):
                bk, df = classify_sub_boundary_gap_ms(str(subs[i - 1].get("text") or ""), backend_def=spec["definition"], lang=str(subs[i - 1].get("lang") or "zh"))
                b_kinds.append(bk); g_list.append(int(subs[i]["pause_before_ms"]) if subs[i].get("pause_before_ms") is not None else df)
            vg = [g for g in g_list if g is not None]
            ig = float(b["intra_gap_seconds"]) if b.get("intra_gap_seconds") is not None else (round(sum(vg) / len(vg) / 1000.0, 3) if vg else 0.42)
            ck = digest({"kind": "composite_beat/v2", "intra_gap_seconds": ig, "gap_before_ms_list": g_list, "subs": [e["cache_key"] for e in subs]})
            tgt = output / "segments" / f"{ck}.wav"
            composite_plans[b["id"]] = {"target": tgt, "key": ck, "intra_gap_seconds": ig, "gap_before_ms_list": g_list, "boundary_kinds": b_kinds, "subs": subs, "had_explicit_segments": bool(b.get("_had_explicit_segments", True))}
            records.append({**{k: v for k, v in b.items() if not str(k).startswith("_")}, "tts_text": " ".join(e["tts_text"] for e in subs), "model_text": " / ".join(e["model_text"] for e in subs), "audio": str(tgt), "cache_key": ck, "pronunciation_controls": all_ctrl, "control_status": "manual_review_required" if all_ctrl else "none"})
        else:
            pl = _plan_unit(b["id"], b["text"], b.get("tts_text", b["text"]), str(b.get("direction") or settings["direction"]).strip(), str(b.get("lang") or settings["language"]).strip(), str(b.get("speaker") or "default"), b.get("seed"), None, b.get("runtime_profile"), settings=settings, spec_def=spec["definition"], model_obj=model, root=root, output=output, eff_rolling=eff_rolling, force=force, is_selected=is_sel, rolling_prev_by_track=r_prev, rolling_track_all_jobs=r_all, rolling_track_missed=r_miss, brand_jobs_meta=brand_jobs_meta, jobs=jobs, _bpg=_bpg)
            if selected and b["id"] not in selected and not pl["valid"] and not _allow_missing_unselected_rebuild:
                raise ValueError(f"未选择的声段 {b['id']} 没有与当前文本和声线匹配的缓存；请先完整配音")
            records.append({**b, "model_text": pl["actual"], "audio": str(pl["target"]), "cache_key": pl["key"], "pronunciation_controls": pl["controls"], "control_status": "manual_review_required" if pl["controls"] else "none"})

    if r_miss:
        mkeys = {j["key"] for t in r_miss for j in r_all.get(t, [])}
        jobs = [j for t in r_miss for j in r_all.get(t, [])] + [j for j in jobs if j["key"] not in mkeys]
        for j in jobs: Path(j["output"]).parent.mkdir(parents=True, exist_ok=True)
    jobs = list({b["key"]: b for b in jobs}.values())
    if jobs and os.environ.get("OPL_ALLOW_YUE_REFONLY_FALLBACK", "0").strip() != "1":
        for jb in jobs:
            if _is_yue_lang_tag(str(jb.get("lang") or settings["language"])):
                jpw, jpt = str(jb.get("prompt_wav_path") or settings.get("prompt_wav_path") or "").strip(), str(jb.get("prompt_text") if "prompt_text" in jb else (settings.get("prompt_text") or "")).strip()
                if not jpw or not jpt or not Path(jpw).is_file(): raise FileNotFoundError(f"粤语 job {jb.get('id')} fail-closed：缺少有效 Slot 2 prompt_wav_path/prompt_text")

    cuda_receipt = None
    if jobs:
        with tempfile.TemporaryDirectory(prefix="mac-takes-", dir=output) as st_dir:
            originals = {b["key"]: Path(b["output"]) for b in jobs}
            for b in jobs: b["output"] = str(Path(st_dir) / (b["key"] + ".wav"))
            cuda_receipt = _dispatch_breeze_jobs(root, jobs, settings, Path(st_dir), py_bin, brand_jobs_meta, brand_audits, acoustic_events, _bpg)
            for b in jobs:
                op = Path(b["output"]); ok_w = False
                if op.suffix.lower() == ".wav" and op.is_file() and op.stat().st_size >= 64:
                    try:
                        with wave.open(str(op), "rb") as wf: ok_w = wf.getnchannels() >= 1 and wf.getframerate() > 0 and wf.getnframes() > 0
                    except (wave.Error, OSError, EOFError): ok_w = False
                if not ok_w: _v4_run_cmd(["ffmpeg", "-v", "error", "-i", b["output"], "-f", "null", "-"], check=True, timeout=60)
            cas_pending = []
            for b in jobs:
                cand, tgt = Path(b["output"]), originals[b["key"]]
                if tgt.exists():
                    hist = output / "takes" / sha256_file(tgt); hist.mkdir(parents=True, exist_ok=True); shutil.copy2(tgt, hist / "audio.wav")
                    if tgt.with_suffix(".json").exists(): shutil.copy2(tgt.with_suffix(".json"), hist / "receipt.json")
                cand.replace(tgt); ctrls = pronunciation_controls(tts_text(b))
                rd = {"cache_key": b["key"], "sha256": sha256_file(tgt), "text": b["text"], "tts_text": tts_text(b), "model_text": b["model_text"], "pronunciation_review": {"status": "pending", "required": bool(ctrls), "controls": ctrls, "method": "manual_full_listening"}, "pronunciation_controls": ctrls, "control_status": "manual_review_required" if ctrls else "none", "baseline": settings, "full_listening": "pending", **({"brand_pronunciation_audit": brand_audits[b["key"]]} if b["key"] in brand_audits else {}), **({"acoustic_fingerprint": acoustic_events[b["key"]]} if b["key"] in acoustic_events else {})}
                save(tgt.with_suffix(".json"), rd); cas_pending.append((b["key"], tgt, rd))
            if len(cas_pending) > 1:
                with _cf.ThreadPoolExecutor(max_workers=min(8, len(cas_pending))) as cp: list(cp.map(lambda it: _audio_codec.voice_cas_store(*it), cas_pending))
            elif cas_pending: _audio_codec.voice_cas_store(*cas_pending[0])

    max_sr = 0
    for tp in (*(Path(s["audio"]) for pl in composite_plans.values() for s in pl.get("subs", [])), *(Path(b["audio"]) for b in records if b["id"] not in composite_plans)):
        if tp.is_file() and is_audio_container(tp):
            try:
                with wave.open(str(tp), "rb") as wf: max_sr = max(max_sr, int(wf.getframerate() or 0))
            except Exception: pass
    rate = 48000 if max_sr >= 44100 else 24000

    if composite_plans:
        with tempfile.TemporaryDirectory(prefix="mac-comp-", dir=output) as ctmp:
            cd = Path(ctmp)
            def _build_comp(pair):
                bid, plan = pair; ct = Path(plan["target"]); sps = []
                for si, sub in enumerate(plan["subs"]):
                    sp = Path(sub["audio"])
                    if not sp.is_file(): raise ValueError(f"子声段 {sub['sub_id']} 音频不存在: {sp}")
                    if is_audio_container(sp): lv = cd / f"{bid}_{si:02d}_lv.wav"; sps.append(lv if level_beat(sp, lv).get("leveled") else sp)
                    else: sps.append(sp)
                staged = cd / f"{bid}_comp.wav"; gl = plan.get("gap_before_ms_list")
                srep = join(sps, staged, rate=rate, gap_ms=round(float(plan["intra_gap_seconds"]) * 1000), lead_ms=40, tail_ms=60, gap_before_ms_list=gl if isinstance(gl, list) and len(gl) == len(sps) else None)
                bks = plan.get("boundary_kinds") or []
                plan["sub_boundary_gaps_ms"] = [{"sub_id": plan["subs"][i]["sub_id"], "boundary_kind": str(bks[i]) if i < len(bks) else "comma", "requested_gap_ms": srep[i].get("requested_gap_before_ms"), "audible_gap_ms": round(float(srep[i]["audible_gap_before_seconds"]) * 1000) if srep[i].get("audible_gap_before_seconds") is not None else None} for i in range(1, len(srep))]
                ct.parent.mkdir(parents=True, exist_ok=True); staged.replace(ct)
                sst = [{"sub_id": s["sub_id"], "lang": s["lang"], "lang_badge": s.get("lang_badge"), "text": s["text"], "subtext": s.get("subtext"), "caption_text": s.get("caption_text"), "bilingual_cues": s.get("bilingual_cues"), "rel_start": sr["placed_at"], "rel_end": sr["placed_end"], "_orig_seg_idx": s.get("_orig_seg_idx"), "_orig_seg_meta": s.get("_orig_seg_meta")} for s, sr in zip(plan["subs"], srep)]
                if plan.get("had_explicit_segments") and any(t.get("_orig_seg_idx") is not None for t in sst):
                    grp, order = {}, []
                    for r_ in sst:
                        oi = r_.get("_orig_seg_idx")
                        if oi not in grp:
                            om = r_.get("_orig_seg_meta") or r_
                            grp[oi] = {"sub_id": f"{bid}_{om.get('id') or f's{int(oi) + 1}'}", "lang": r_["lang"], "lang_badge": om.get("lang_badge", r_.get("lang_badge")), "text": str(om.get("text") or r_["text"]).strip(), "subtext": om.get("subtext", r_.get("subtext")), "caption_text": om.get("caption_text", r_.get("caption_text")), "bilingual_cues": om.get("bilingual_cues", r_.get("bilingual_cues")), "rel_start": r_["rel_start"], "rel_end": r_["rel_end"]}; order.append(oi)
                        else: grp[oi]["rel_end"] = r_["rel_end"]
                    rel_t = [grp[k] for k in order]
                else: rel_t = [{k: v for k, v in r_.items() if not str(k).startswith("_")} for r_ in sst]
                plan["rel_timings"] = rel_t; rec = next(r for r in records if r["id"] == bid)
                sba = [a for si in plan.get("subs", []) if isinstance(a := (brand_audits.get(si.get("cache_key")) or (json.loads(Path(si["audio"]).with_suffix(".json").read_text()).get("brand_pronunciation_audit") if Path(si["audio"]).with_suffix(".json").is_file() else None)), dict)]
                if sba:
                    rec["brand_pronunciation_audit"] = sba[0]
                    if len(sba) > 1: rec["brand_pronunciation_audits"] = sba
                save(ct.with_suffix(".json"), {"cache_key": plan["key"], "sha256": sha256_file(ct), "text": rec["text"], "tts_text": rec["tts_text"], "model_text": rec["model_text"], "rel_timings": rel_t, "pronunciation_review": {"status": "pending", "required": bool(rec["pronunciation_controls"]), "controls": rec["pronunciation_controls"], "method": "manual_full_listening"}, "pronunciation_controls": rec["pronunciation_controls"], "control_status": rec["control_status"], "baseline": settings, "full_listening": "pending", **({"brand_pronunciation_audit": sba[0]} if sba else {})})
            citems = list(composite_plans.items())
            if len(citems) > 1:
                with _cf.ThreadPoolExecutor(max_workers=min(8, len(citems))) as cpool: list(cpool.map(_build_comp, citems))
            else: _build_comp(citems[0])

    if not 0 <= eff_gap <= 3: raise ValueError("声段停顿须在 0 到 3 秒之间")
    src_paths = [Path(b["audio"]) for b in records]
    for b, p in zip(records, src_paths):
        if not p.is_file(): raise ValueError(f"声段 {b['id']} 音频不存在: {p}")
    with tempfile.TemporaryDirectory(prefix="mac-track-", dir=output) as tmp:
        td = Path(tmp); otc_tel = None
        use_otc = bool(nar_doc.get("one_take_continuity", True)) and len(src_paths) >= 3 and all(is_audio_container(sp) for sp in src_paths)
        if use_otc:
            spks = {str(b.get("speaker") or "default") for b in records}
            d_cps = nar_doc.get("target_voiced_cps_by_speaker") or ({next(iter(spks)): float(settings["runtime_profile"]["target_voiced_cps"])} if len(spks) == 1 and (settings.get("runtime_profile") or {}).get("target_voiced_cps") else None)
            specs = [{"id": str(b["id"]), "speaker": str(b.get("speaker") or "default"), "text": str(b.get("text") or ""), "wav_path": sp, "skip_pace": bool(b.get("skip_pace_equalization") or any(str(s.get("lang") or prim_lang).strip().lower().split("-")[0] not in ("zh", "cmn") for s in (composite_plans.get(b["id"]) or {}).get("subs", [])))} for b, sp in zip(records, src_paths)]
            otc_out = _otc.equalize_episode_takes(specs, td / "otc", target_voiced_cps_by_speaker=d_cps, dual_speaker_harmonize=bool(nar_doc.get("dual_ip") or len(spks) >= 2))
            join_paths, lvl_infos, otc_tel = list(otc_out["wav_paths"]), [{"leveled": True, "method": "one_take_continuity", "gain_db": 0.0}] * len(otc_out["wav_paths"]), otc_out["telemetry"]
        else:
            def _lvl(pair):
                i, p = pair
                if not is_audio_container(p): return i, p, {"leveled": False, "reason": "non_audio_header", "gain_db": 0.0}
                lv = td / f"leveled_{i:03d}.wav"; info = level_beat(p, lv); return i, (lv if info.get("leveled") else p), info
            if len(src_paths) <= 2: res_l = [_lvl(x) for x in enumerate(src_paths)]
            else:
                with _cf.ThreadPoolExecutor(max_workers=min(8, len(src_paths))) as lp: res_l = sorted(lp.map(_lvl, enumerate(src_paths)), key=lambda r: r[0])
            join_paths, lvl_infos = [r[1] for r in res_l], [r[2] for r in res_l]
        raw = td / "narration.wav"; pbg = [int(b["pause_before_ms"]) if b.get("pause_before_ms") is not None else None for b in records]
        srep = join(join_paths, raw, rate=rate, gap_ms=round(eff_gap * 1000), lead_ms=320, tail_ms=700, gap_before_ms_list=pbg if any(g is not None for g in pbg) else None)
        for b, row, op, lv in zip(records, srep, src_paths, lvl_infos):
            b.update(start=row["placed_at"], end=row["placed_end"], trimmed_head_seconds=row["trim_start"], trimmed_tail_seconds=round(row["duration"] - row["trim_end"], 3), source_sample_rate=row["source_sample_rate"], source_sha256=sha256_file(op))
            if b["id"] not in composite_plans and "brand_pronunciation_audit" not in b and isinstance(ba := (brand_audits.get(b.get("cache_key")) or (json.loads(op.with_suffix(".json").read_text()).get("brand_pronunciation_audit") if op.with_suffix(".json").is_file() else None)), dict): b["brand_pronunciation_audit"] = ba
            if b["id"] in composite_plans: b["segment_timings"] = [{**rt, "start": round(float(row["placed_at"]) + float(rt["rel_start"]), 6), "end": round(min(float(row["placed_end"]), float(row["placed_at"]) + float(rt["rel_end"])), 6)} for rt in composite_plans[b["id"]].get("rel_timings", [])]
            row.update(id=b["id"], file=op.name, source_sha256=b["source_sha256"], loudness_gain_db=lv.get("gain_db", 0.0), decoded_sample_rate=rate, preserved_frames=row["placed_end_frame"] - row["placed_start_frame"])
        with wave.open(str(raw), "rb") as w:
            if w.getnchannels() != 1 or w.getframerate() != rate: raise ValueError(f"旁白拼接输出不是 {rate // 1000} kHz 单声道 PCM")
            raw_dur = w.getnframes() / w.getframerate()
        norm_w = td / "narration-normalized.wav"
        if use_otc and bool(nar_doc.get("shared_stage_acoustics", True)):
            st_w = td / "narration-stage.wav"; st_info = _otc.apply_shared_stage_acoustics(raw, st_w); normalize(st_w, norm_w, rate=rate)
            if otc_tel is not None: otc_tel["shared_stage_acoustics"] = st_info
        else: normalize(raw, norm_w, rate=rate)
        with wave.open(str(norm_w), "rb") as w: actual_dur = w.getnframes() / w.getframerate()
        if abs(actual_dur - raw_dur) > 1 / rate: raise ValueError("归一化改变音轨时长，未替换当前整轨")
        raw.replace(output / "narration.wav"); norm_w.replace(output / "narration-normalized.wav")

    normalized = output / "narration-normalized.wav"
    vc_audit = audit_episode_voice_consistency_v30(records, composite_plans, settings, acoustic_events=acoustic_events)
    vc_sev = str(vc_audit.get("severity") or _classify_voice_consistency_severity(vc_audit)); vc_audit["severity"] = vc_sev
    eff_src, gen_keys = _orig_source or str(Path(narration).resolve()), {j["key"] for j in jobs}
    gen_ids = [b["id"] for b in records if b["cache_key"] in gen_keys or (b["id"] in composite_plans and any(s["cache_key"] in gen_keys for s in composite_plans[b["id"]]["subs"]))]
    sp_warn = [{"beat": bid, **bg} for bid, pl in composite_plans.items() for bg in (pl.get("sub_boundary_gaps_ms") or []) if bg.get("boundary_kind") in ("colon_semicolon", "sentence_stop") and bg.get("audible_gap_ms") is not None and bg["audible_gap_ms"] < 260]
    result = {
        "source": eff_src, "author_profile": str(profile), "backend": backend, "voice_engine": "3.0.0", "tts_backend": str(settings.get("tts_backend") or "breeze_tts_2"), "sample_rate": rate,
        **({"cuda_routing": cuda_receipt} if cuda_receipt is not None else {}), "voice_rolling_continuation_v27": eff_rolling, "voice_consistency_v28": True, "voice_consistency_v30": True, "voice_consistency_audit": vc_audit,
        "baseline": settings, "duration": round(actual_dur, 6), "audio": str(normalized), "beats": records, "generated": gen_ids, "reused": [b["id"] for b in records if b["id"] not in gen_ids],
        "text_guard": text_guard, "full_listening": "pending", "tone_consistency": "passed" if vc_audit.get("passed", True) else ("soft_warn" if vc_sev == "soft_warn" else "review_required"),
        **({"one_take_continuity": otc_tel} if otc_tel is not None else {}),
        "splice": {"schema": "narration_splice/v2", "policy": "resample_correctly_preserve_all_source_samples", "per_beat_loudness_leveled": any(i.get("leveled") for i in lvl_infos), "gap_seconds": round(eff_gap, 6), "lead_seconds": 0.32, "tail_seconds": 0.7, "sub_boundary_pause_warnings": sp_warn, "takes": srep, "raw_sha256": sha256_file(output / "narration.wav"), "normalized_sha256": sha256_file(normalized), "review": "拼接处应可听到完整首字；实际听辨仍待审"},
    }
    save(output / "narration_beats.json", result)
    save(output / "pronunciation-review.json", {"schema": "narration_pronunciation_review/v1", "source": eff_src, "voice": str(normalized), "voice_sha256": sha256_file(normalized), "status": "pending", "method": "先审听各声段原音，再复核最终混音", "beats": [{"id": b["id"], "text": b["text"], "tts_text": b.get("tts_text", b["text"]), "model_text": b["model_text"], "audio": b["audio"], "sha256": sha256_file(Path(b["audio"])), "start": b["start"], "end": b["end"], "requested_pronunciations": b.get("pronunciation_controls", []), "control_status": b.get("control_status", "none"), "review": json.loads(Path(b["audio"]).with_suffix(".json").read_text()).get("pronunciation_review", {"status": "pending"})} for b in records]})

    if bool((settings.get("runtime_profile") or {}).get("enforce_voice_consistency_gate", False)) and not _suppress_vc_gate_raise and not vc_audit.get("passed", True):
        if int(auto_repair_passes or 0) > 0 and not selected:
            orig_snap = json.loads(Path(narration).read_text(encoding="utf-8"))
            best_res, last_res, best_rk, cur_aud, patch_by_id, tmp_nars = result, result, _voice_audit_rank(vc_audit), vc_audit, {}, []
            with tempfile.TemporaryDirectory(prefix="vc-best-", dir=output) as bd:
                bdir = Path(bd); fns = ("narration.wav", "narration-normalized.wav", "narration_beats.json", "pronunciation-review.json")
                _snap = lambda: [shutil.copy2(output / f, bdir / f) for f in fns if (output / f).is_file()]
                _snap()
                try:
                    for rp in range(1, int(auto_repair_passes) + 1):
                        rbids, med_hz = _extract_repair_beats_from_audit(cur_aud, orig_snap.get("beats") or [])
                        if not rbids: break
                        bst, ilim = (2.1, 5.7) if rp == 1 else (1.7, 5.2); lo, hi = round(max(96.0, med_hz * 2 ** (-bst / 12.0)), 1), round(min(270.0, med_hz * 2 ** (bst / 12.0)), 1)
                        pdoc, rseed = json.loads(json.dumps(orig_snap)), int(settings.get("seed", 1601)) + rp * 7919
                        for bi in (pdoc.get("beats") or []):
                            if not isinstance(bi, dict): continue
                            bid = str(bi.get("id") or "")
                            if bid in rbids:
                                b_en = str(bi.get("lang") or prim_lang).strip().lower().split("-")[0] == "en"
                                nrt = {**(bi.get("runtime_profile") if isinstance(bi.get("runtime_profile"), dict) else {}), "sampling_preset": "tight", "f0_guard": True, "f0_min_median_hz": lo, "f0_max_median_hz": hi, "f0_max_intra_span_semitones": (6.0 if rp == 1 else 5.6) if b_en else ilim, "f0_max_adj_jump_semitones": 2.3, "f0_max_retries": 6 + rp * 2, "strict_repair": True, **({} if b_en else {"split_long_comma_clauses_min_cjk": 18})}
                                patch_by_id[bid] = (rseed, nrt)
                            if bid in patch_by_id: bi["seed"], bi["runtime_profile"] = patch_by_id[bid][0], dict(patch_by_id[bid][1])
                        tnp = output / f"_autorepair_pass{rp}.narration.json"; tmp_nars.append(tnp); tnp.write_text(json.dumps(pdoc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        try:
                            rres = synthesize(root, tnp, output, series=series, selected=sorted(rbids), force=True, direction_override=direction_override, reference_override=reference_override, language_override=language_override, author_profile_override=author_profile_override, gap_seconds=gap_seconds, prompt_text_override=prompt_text_override, prompt_wav_override=prompt_wav_override, skip_text_guard=skip_text_guard, style_id=style_id, rolling_continuation=rolling_continuation, auto_repair_passes=0, _orig_source=eff_src, _suppress_vc_gate_raise=True, _allow_missing_unselected_rebuild=True)
                        except Exception as rexc:
                            print(f"[voice-gate] AUTO_REPAIR pass={rp} aborted: {rexc!r}", flush=True); continue
                        raud = rres.get("voice_consistency_audit") or {}; last_res = rres; cur_aud = raud
                        if _voice_audit_rank(raud) < best_rk: best_res, best_rk = rres, _voice_audit_rank(raud); _snap()
                        if raud.get("passed", True): break
                    if last_res is not best_res:
                        for f in fns:
                            if (bdir / f).is_file(): shutil.copy2(bdir / f, output / f)
                finally:
                    for tp in tmp_nars: tp.unlink(missing_ok=True)
            result = best_res; vc_audit = result.get("voice_consistency_audit") or vc_audit
            vc_sev = str(vc_audit.get("severity") or _classify_voice_consistency_severity(vc_audit)); vc_audit["severity"] = vc_sev
        if not vc_audit.get("passed", True):
            if vc_sev == "soft_warn":
                result.update(soft_accepted=True, tone_consistency="soft_warn"); save(output / "narration_beats.json", result)
            else:
                raise ValueError(f"整集音色一致性声学门禁未通过 (voice_engine 3.0.0): {json.dumps(vc_audit, ensure_ascii=False)}")
    return result


def synthesize_episode_unified(cfg):
    """Unified single-speaker & multi-speaker crossover synthesis entry point (`voice_engine 3.0.0`)."""
    nar_p, audio_out = Path(cfg["nar_p"]), Path(cfg["audio_out"])
    nar_doc = json.loads(nar_p.read_text(encoding="utf-8")); beats = list(nar_doc.get("beats") or [])
    spks = {str(b.get("speaker") or "default").strip() for b in beats if isinstance(b, dict)}
    auto_rep, raw_profs = int(cfg.get("auto_repair_passes", 2)), (cfg.get("speaker_profiles") if isinstance(cfg.get("speaker_profiles"), dict) else {})
    matched = sorted(s for s in spks if s in raw_profs and isinstance(raw_profs[s], dict))
    if len(matched) < 2:
        res = synthesize(Path(cfg["studio_root"]), nar_p, audio_out, author_profile_override=Path(cfg["profile_path"]), force=bool(cfg.get("force", False)), rolling_continuation=True, style_id=cfg.get("style_id"), auto_repair_passes=auto_rep)
        if not res.get("generated") and not res.get("reused"): raise RuntimeError("Expected whole-episode v3.0 generation or CAS reuse, got empty beat list")
        return res
    audio_out.mkdir(parents=True, exist_ok=True); by_bid, s_by_spk, aud_by_spk, soft_any, prim_spk = {}, {}, {}, False, str(cfg.get("primary_speaker") or matched[0]).strip()
    for sn in matched:
        sc = raw_profs[sn]; sbs = [b for b in beats if str(b.get("speaker") or "").strip() == sn]
        if not sbs: continue
        sd = audio_out / f"_dual_{sn}"; sd.mkdir(parents=True, exist_ok=True); snp = sd / "narration_sub.json"
        snp.write_text(json.dumps({**nar_doc, "beats": sbs}, ensure_ascii=False, indent=2), encoding="utf-8")
        sr = synthesize(Path(sc["studio_root"]), snp, sd / "audio", author_profile_override=Path(sc["profile_path"]), force=bool(cfg.get("force", False)), rolling_continuation=True, style_id=str(sc.get("style_id") or "duet_dialogue"), auto_repair_passes=auto_rep)
        s_by_spk[sn], aud_by_spk[sn], soft_any = dict(sr.get("baseline") or {}), sr.get("voice_consistency_audit"), soft_any or bool(sr.get("soft_accepted"))
        by_bid.update({str(rb["id"]): rb for rb in (sr.get("beats") or [])})
    prim_settings = s_by_spk.get(prim_spk) or next(iter(s_by_spk.values()), {})
    ordered = [dict(by_bid[str(b["id"])]) for b in beats]
    with tempfile.TemporaryDirectory(prefix="dual-track-", dir=audio_out) as td:
        tp = Path(td); otc = _otc.equalize_episode_takes([{"id": str(r["id"]), "speaker": str(r.get("speaker") or "default"), "text": str(r.get("text") or ""), "wav_path": Path(r["audio"]), "skip_pace": False} for r in ordered], tp / "otc", dual_speaker_harmonize=True)
        pbg = [int(r["pause_before_ms"]) if r.get("pause_before_ms") is not None else None for r in ordered]
        raw_w, norm_w, st_w = tp / "narration.wav", tp / "narration-normalized.wav", tp / "narration-stage.wav"
        srep = join(list(otc["wav_paths"]), raw_w, rate=48000, gap_ms=round(float(nar_doc.get("gap_seconds") or 0.24) * 1000), lead_ms=320, tail_ms=700, gap_before_ms_list=pbg if any(g is not None for g in pbg) else None)
        for r, srow in zip(ordered, srep):
            r.update(start=srow["placed_at"], end=srow["placed_end"])
            if isinstance(r.get("segment_timings"), list) and (mp := Path(r["audio"]).with_suffix(".json")).is_file() and (rt := json.loads(mp.read_text()).get("rel_timings") or []):
                r["segment_timings"] = [{**x, "start": round(float(srow["placed_at"]) + float(x["rel_start"]), 6), "end": round(min(float(srow["placed_end"]), float(srow["placed_at"]) + float(x["rel_end"])), 6)} for x in rt]
        normalize(raw_w, norm_w); _otc.apply_shared_stage_acoustics(norm_w, st_w); normalize(st_w, norm_w)
        with wave.open(str(norm_w), "rb") as wf: actual_dur = round(wf.getnframes() / float(wf.getframerate()), 6)
        shutil.copy2(raw_w, audio_out / "narration.wav"); shutil.copy2(norm_w, audio_out / "narration-normalized.wav")
    merged_t, pa_any, enf_any = {}, False, False
    for sn in sorted(s_by_spk):
        sr_recs = [r for r in ordered if str(r.get("speaker") or "").strip() == sn]
        if not sr_recs: continue
        enf_any = enf_any or bool((s_by_spk[sn].get("runtime_profile") or {}).get("enforce_voice_consistency_gate", False))
        sa = aud_by_spk.get(sn) if (isinstance(aud_by_spk.get(sn), dict) and aud_by_spk[sn].get("tracks")) else audit_episode_voice_consistency_v30(sr_recs, {}, s_by_spk[sn])
        pa_any = pa_any or bool(sa.get("prompt_anchored")); merged_t.update(sa.get("tracks") or {})
    vc_aud = {"schema": "opl_voice_consistency_audit/v1", "voice_engine": "3.0.0", "prompt_anchored": pa_any, "passed": all(bool(t.get("passed", True)) for t in merged_t.values()), "tracks": merged_t}
    vc_sev = _classify_voice_consistency_severity(vc_aud); vc_aud["severity"] = vc_sev
    if enf_any and not vc_aud["passed"]:
        if vc_sev == "soft_warn": soft_any = True
        else: raise ValueError(f"整集音色一致性声学门禁未通过 (voice_engine 3.0.0): {json.dumps(vc_aud, ensure_ascii=False)}")
    res = {"source": str(nar_p.resolve()), "author_profile": str(cfg["profile_path"]), "backend": "breeze_tts_2", "voice_engine": "3.0.0", "voice_rolling_continuation_v27": True, "voice_consistency_v28": True, "voice_consistency_v30": True, "voice_consistency_audit": vc_aud, "baseline": prim_settings, "duration": actual_dur, "audio": str((audio_out / "narration-normalized.wav").resolve()), "beats": ordered, "generated": [str(r["id"]) for r in ordered], "reused": [], "tone_consistency": "passed" if vc_aud["passed"] else ("soft_warn" if vc_sev == "soft_warn" else "review_required"), **({"soft_accepted": True} if soft_any else {}), "one_take_continuity": otc["telemetry"]}
    save(audio_out / "narration_beats.json", res); return res


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", type=Path, default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")))
    p.add_argument("--unified-json"); p.add_argument("--narration", type=Path); p.add_argument("--output", type=Path); p.add_argument("--series")
    p.add_argument("--beat", action="append"); p.add_argument("--force", action="store_true"); p.add_argument("--skip-text-guard", action="store_true")
    p.add_argument("--style-id"); p.add_argument("--auto-repair-passes", type=int, default=2); p.add_argument("--rolling-continuation", action="store_true"); p.add_argument("--no-rolling-continuation", action="store_true")
    a = p.parse_args()
    if a.unified_json:
        ru = str(a.unified_json).strip(); up = Path(ru)
        res = synthesize_episode_unified(json.loads(up.read_text(encoding="utf-8")) if (len(ru) < 1024 and up.is_file()) else json.loads(ru))
        print(json.dumps({"ok": True, "duration": res["duration"], "voice_engine": res.get("voice_engine"), "voice_consistency_v28": res.get("voice_consistency_v28"), "generated_count": len(res.get("generated") or []), "reused_count": len(res.get("reused") or []), "severity": (res.get("voice_consistency_audit") or {}).get("severity", "pass"), "soft_accepted": bool(res.get("soft_accepted", False))}, ensure_ascii=False))
        return
    if not a.narration or not a.output: p.error("--narration and --output are required unless --unified-json is specified")
    r = synthesize(a.workspace, a.narration, a.output, a.series, a.beat, a.force, skip_text_guard=a.skip_text_guard, style_id=a.style_id, rolling_continuation=False if a.no_rolling_continuation else (True if a.rolling_continuation else None), auto_repair_passes=a.auto_repair_passes)
    print(json.dumps({k: r[k] for k in ["backend", "duration", "generated", "reused", "audio"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
