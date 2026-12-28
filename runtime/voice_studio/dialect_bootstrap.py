#!/usr/bin/env python3
"""Dual-Slot Warm Separation dialect primer bootstrap (`yue` & extensible dialects).

Slot 1 (`reference_audio`) remains permanently locked to the host's 1st-gen human storyteller
recording (`breeze_*_01_storyteller*.wav`); Slot 2 (`prompt_wav_path` + `.txt` sidecar) is
bootstrapped from multi-seed candidates gated by a warm mid-low chest-resonance window.
"""
from __future__ import annotations

import http.client
import inspect
import io
import json
import math
from pathlib import Path
import re
import tarfile
import tempfile
import time
from typing import Any, Callable
import urllib.parse

from .ingest import (
    TARGET_SAMPLE_RATE,
    _atomic_copy_file,
    _atomic_write_text,
    _read_wav_pcm_and_meta,
    is_forbidden_synthetic_anchor_name,
)
from .script_cards import _normalize_gender, _normalize_host_id

DEFAULT_DIALECT_PRIMER_TEXTS: dict[str, str] = {
    "yue": "其实好多看似复杂嘅现象，只要我哋静落嚟一步步拆开底层逻辑，就会发现每一环都有迹可循。",
}

_PUNCT_STRIP_RE = re.compile(r"[\s，。！？；：、“”‘’（）()\[\]《》,.!?;:'\"-]+")


def _estimate_f0_stats_hz(mono: Any, sr: int) -> tuple[float | None, float]:
    """Estimate `(median_f0_hz, p90_p10_span_semitones)` via first-strong-peak autocorrelation."""
    import numpy as np

    arr = np.asarray(mono, dtype=np.float64).reshape(-1)
    if arr.size < int(sr * 0.20):
        return None, 0.0
    win = max(128, int(round(0.040 * sr)))
    hop = max(32, int(round(0.010 * sr)))
    if arr.size < win:
        return None, 0.0

    min_lag = max(8, int(sr / 450.0))
    max_lag = min(win - 2, int(sr / 75.0))
    if max_lag <= min_lag + 4:
        return None, 0.0

    n_frames = (arr.size - win) // hop + 1
    rms_vals: list[float] = []
    frames: list[Any] = []
    for i in range(n_frames):
        seg = arr[i * hop : i * hop + win]
        rms_vals.append(float(np.sqrt(np.mean(seg * seg))))
        frames.append(seg)
    rms_arr = np.asarray(rms_vals, dtype=np.float64)
    if rms_arr.size == 0 or float(np.max(rms_arr)) < 1e-4:
        return None, 0.0
    active_thresh = max(0.006, float(np.percentile(rms_arr, 85)) * 0.22)

    n_fft = 1 << (2 * win - 1).bit_length()
    window = np.hanning(win)
    f0s: list[float] = []
    for r_val, seg in zip(rms_vals, frames):
        if r_val < active_thresh:
            continue
        centered = (seg - float(np.mean(seg))) * window
        spec = np.fft.rfft(centered, n=n_fft)
        ac = np.fft.irfft(spec * np.conj(spec), n=n_fft)[:win]
        ac0 = float(ac[0])
        if ac0 <= 1e-12:
            continue
        norm_ac = ac[min_lag : max_lag + 1] / ac0
        if norm_ac.size < 3:
            continue
        gmax = float(np.max(norm_ac))
        if gmax < 0.35:
            continue
        # First local peak >= 0.82 * global max prevents sub-harmonic octave halving
        peak_thresh = max(0.35, 0.82 * gmax)
        chosen_idx: int | None = None
        for k in range(1, norm_ac.size - 1):
            if norm_ac[k] >= peak_thresh and norm_ac[k] >= norm_ac[k - 1] and norm_ac[k] >= norm_ac[k + 1]:
                chosen_idx = k
                break
        if chosen_idx is None:
            chosen_idx = int(np.argmax(norm_ac))
        lag = float(min_lag + chosen_idx)
        f0 = float(sr) / max(1.0, lag)
        if 75.0 <= f0 <= 450.0:
            f0s.append(f0)

    if len(f0s) < 3:
        return None, 0.0
    f0_arr = np.asarray(f0s, dtype=np.float64)
    f0_med = float(np.median(f0_arr))
    p10 = float(np.percentile(f0_arr, 10))
    p90 = float(np.percentile(f0_arr, 90))
    span_st = 12.0 * math.log2(max(p90, 1.0) / max(p10, 1.0)) if p10 > 0 else 0.0
    return round(f0_med, 2), round(span_st, 3)


def _compute_spectral_band_ratios(mono: Any, sr: int) -> tuple[float, float, float, float]:
    """Return `(band_80_500_ratio, band_500_2000_ratio, band_4000_8000_ratio, p10_floor_db)`."""
    import numpy as np

    arr = np.asarray(mono, dtype=np.float64).reshape(-1)
    if arr.size == 0 or sr <= 0:
        return 0.0, 1.0, 0.0, 0.0

    frame20 = max(1, int(round(sr * 0.020)))
    if arr.size >= frame20:
        nf = arr.size // frame20
        fr = arr[: nf * frame20].reshape(nf, frame20)
        rms20 = np.sqrt(np.mean(fr * fr, axis=1))
    else:
        rms20 = np.asarray([float(np.sqrt(np.mean(arr * arr)))], dtype=np.float64)
    p10_floor_db = round(float(np.percentile(20.0 * np.log10(np.maximum(rms20, 1e-7)), 10)), 2)

    win = min(arr.size, max(512, int(round(sr * 0.040))))
    hop = max(128, win // 2)
    n_frames = max(1, (arr.size - win) // hop + 1)
    window = np.hanning(win)
    freqs = np.fft.rfftfreq(win, d=1.0 / float(sr))

    tot_mask = (freqs >= 80.0) & (freqs <= min(12000.0, sr * 0.49))
    b_low_mask = (freqs >= 80.0) & (freqs < 500.0)
    b_mid_mask = (freqs >= 500.0) & (freqs < 2000.0)
    b_sib_mask = (freqs >= 4000.0) & (freqs <= min(8000.0, sr * 0.49))

    seg_list = []
    seg_rms = []
    for i in range(n_frames):
        seg = arr[i * hop : i * hop + win]
        if seg.size < win:
            seg = np.pad(seg, (0, win - seg.size))
        seg_list.append(seg)
        seg_rms.append(float(np.sqrt(np.mean(seg * seg))))
    thresh = max(1e-5, float(np.percentile(np.asarray(seg_rms), 85)) * 0.25)

    e_tot = 0.0
    e_low = 0.0
    e_mid = 0.0
    e_sib = 0.0
    for rv, seg in zip(seg_rms, seg_list):
        if rv < thresh:
            continue
        psd = np.abs(np.fft.rfft(seg * window)) ** 2
        e_tot += float(np.sum(psd[tot_mask]))
        e_low += float(np.sum(psd[b_low_mask]))
        e_mid += float(np.sum(psd[b_mid_mask]))
        if np.any(b_sib_mask):
            e_sib += float(np.sum(psd[b_sib_mask]))

    if e_tot <= 1e-12:
        return 0.0, 0.0, 0.0, p10_floor_db
    return (
        round(e_low / e_tot, 4),
        round(e_mid / e_tot, 4),
        round(e_sib / e_tot, 4),
        p10_floor_db,
    )


def _compute_char_overlap_score(expected: str, actual: str) -> float:
    exp_clean = _PUNCT_STRIP_RE.sub("", str(expected or "")).lower()
    act_clean = _PUNCT_STRIP_RE.sub("", str(actual or "")).lower()
    if not exp_clean:
        return 1.0
    if not act_clean:
        return 0.0
    from collections import Counter

    c_exp = Counter(exp_clean)
    c_act = Counter(act_clean)
    common = sum(min(cnt, c_act[ch]) for ch, cnt in c_exp.items())
    return round(float(common) / float(max(len(exp_clean), len(act_clean))), 4)


def score_dialect_primer_candidate(
    wav_path: str | Path,
    *,
    expected_text: str = "",
    target_gender: str = "female",
    ref_anchor_path: str | Path | None = None,
    transcribe_fn: Callable[[str | Path], str] | None = None,
    f0_window_hz: tuple[float, float] | None = None,
    max_mid_sharp_ratio: float | None = None,
) -> dict[str, Any]:
    """Score a dialect Slot-2 primer candidate against warm chest-resonance & F0 hard windows."""
    wp = Path(wav_path)
    if not wp.is_file():
        raise FileNotFoundError(f"Candidate WAV not found: {wp}")
    norm_gender = _normalize_gender(target_gender)

    if f0_window_hz is not None:
        f0_lo, f0_hi = float(f0_window_hz[0]), float(f0_window_hz[1])
    elif norm_gender == "female":
        f0_lo, f0_hi = 155.0, 185.0
    else:
        f0_lo, f0_hi = 95.0, 140.0

    sharp_cap = (
        float(max_mid_sharp_ratio)
        if max_mid_sharp_ratio is not None
        else (0.23 if norm_gender == "female" else 0.26)
    )

    mono, sr, _ch, _sw, _clips, _pk = _read_wav_pcm_and_meta(wp)
    f0_med_hz, f0_span_st = _estimate_f0_stats_hz(mono, sr)
    band_low, band_mid, band_sib, p10_floor_db = _compute_spectral_band_ratios(mono, sr)

    ref_f0_hz: float | None = None
    if ref_anchor_path is not None and Path(ref_anchor_path).is_file():
        ref_mono, ref_sr, *_ = _read_wav_pcm_and_meta(Path(ref_anchor_path))
        ref_f0_hz, _ = _estimate_f0_stats_hz(ref_mono, ref_sr)

    transcript: str | None = None
    transcript_score: float | None = None
    if transcribe_fn is not None:
        transcript = str(transcribe_fn(wp) or "")
        transcript_score = _compute_char_overlap_score(expected_text, transcript)

    reasons: list[str] = []
    if f0_med_hz is None:
        reasons.append("f0_unmeasurable")
    elif not (f0_lo <= f0_med_hz <= f0_hi):
        reasons.append(f"f0_outside_warm_window:{f0_med_hz}Hz_not_in_[{f0_lo},{f0_hi}]")

    if band_mid > sharp_cap:
        reasons.append(f"mid_sharp_band_too_high:{band_mid}>{sharp_cap}")

    if p10_floor_db > -40.0:
        reasons.append(f"pause_floor_noisy:{p10_floor_db}dBFS>-40.0")

    if transcript_score is not None and expected_text.strip() and transcript_score < 0.75:
        reasons.append(f"transcript_overlap_too_low:{transcript_score}<0.75")

    f0_center = 0.5 * (f0_lo + f0_hi)
    f0_half = max(1.0, 0.5 * (f0_hi - f0_lo))
    f0_term = 0.0 if f0_med_hz is None else max(0.0, 1.0 - abs(f0_med_hz - f0_center) / (f0_half * 2.0))
    warm_term = min(1.0, band_low / 0.55)
    anti_sharp_term = max(0.0, 1.0 - (band_mid / max(0.05, sharp_cap * 1.5)))
    sib_term = min(1.0, band_sib / 0.06) if band_sib > 0 else 0.4
    txt_term = transcript_score if transcript_score is not None else 1.0
    ref_penalty = 0.0
    if ref_f0_hz and f0_med_hz:
        drift_st = abs(12.0 * math.log2(f0_med_hz / ref_f0_hz))
        ref_penalty = min(12.0, max(0.0, drift_st - 1.5) * 3.0)

    raw_score = (
        35.0 * f0_term
        + 25.0 * warm_term
        + 20.0 * anti_sharp_term
        + 8.0 * sib_term
        + 12.0 * txt_term
        - ref_penalty
    )
    passed = len(reasons) == 0
    if not passed:
        raw_score -= 25.0

    metrics = {
        "f0_med_hz": f0_med_hz,
        "f0_span_st": f0_span_st,
        "f0_window_hz": [f0_lo, f0_hi],
        "ref_f0_hz": ref_f0_hz,
        "band_80_500_ratio": band_low,
        "band_500_2000_ratio": band_mid,
        "band_4000_8000_ratio": band_sib,
        "max_mid_sharp_ratio": sharp_cap,
        "p10_floor_db": p10_floor_db,
        "transcript": transcript,
        "transcript_score": transcript_score,
    }
    return {
        "passed": passed,
        "score": round(float(raw_score), 4),
        "metrics": metrics,
        "reasons": reasons,
    }


def _resolve_slot1_storyteller_anchor(author_assets_dir: Path) -> Path:
    if not author_assets_dir.is_dir():
        raise FileNotFoundError(f"author_assets_dir does not exist: {author_assets_dir}")

    all_wavs = sorted(p for p in author_assets_dir.glob("*.wav") if p.is_file())
    if not all_wavs:
        raise FileNotFoundError(f"No anchor WAVs found in {author_assets_dir}")

    story_all = sorted(p for p in author_assets_dir.glob("breeze_*_01_storyteller*.wav") if p.is_file())
    story_clean = [p for p in story_all if not is_forbidden_synthetic_anchor_name(p)]
    if story_clean:
        return story_clean[0]
    if story_all:
        raise ValueError(
            f"Forbidden synthetic filename {story_all[0].name!r} rejected for Slot 1 (`reference_audio`)"
        )

    other_clean = [p for p in all_wavs if not is_forbidden_synthetic_anchor_name(p)]
    if other_clean:
        return other_clean[0]
    raise ValueError(
        f"All WAVs in {author_assets_dir} carry forbidden synthetic markers ({[p.name for p in all_wavs]}); "
        "Slot 1 (`reference_audio`) strictly requires a 1st-gen human recording."
    )


def _invoke_injected_synthesizer(
    synthesize_fn: Callable[..., Any],
    *,
    text: str,
    out_wav: Path,
    slot1_wav: Path,
    seed: int,
    lang: str,
    gender: str,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "text": text,
        "out_wav": out_wav,
        "slot1_wav": slot1_wav,
        "reference_audio": str(slot1_wav),
        "seed": seed,
        "lang": lang,
        "gender": gender,
    }
    sig = inspect.signature(synthesize_fn)
    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if has_varkw:
        res = synthesize_fn(**kwargs)
    else:
        accepted = {k: v for k, v in kwargs.items() if k in sig.parameters}
        if accepted:
            res = synthesize_fn(**accepted)
        else:
            res = synthesize_fn(text, out_wav, seed)
    return res if isinstance(res, dict) else {"out_wav": str(out_wav)}


def _synthesize_via_daemon_http(
    *,
    daemon_url: str,
    job_payload: dict[str, Any],
    out_wav: Path,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(daemon_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 18940)
    body = json.dumps(job_payload, ensure_ascii=False).encode("utf-8")
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout_sec)
    t0 = time.perf_counter()
    try:
        conn.request(
            "POST",
            "/synthesize-shard?format=tar",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200 or not raw:
            detail = raw[:300].decode("utf-8", errors="replace") if raw else ""
            raise RuntimeError(f"TTS daemon {daemon_url} returned HTTP {resp.status}: {detail}")
        receipt_hdr = resp.getheader("X-Opl-Tts-Receipt") or ""
        receipt = json.loads(urllib.parse.unquote(receipt_hdr)) if receipt_hdr else {}
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
            wav_members = [m for m in tf.getmembers() if m.isfile() and m.name.lower().endswith(".wav")]
            if not wav_members:
                raise RuntimeError("TTS daemon tar archive contained no WAV output")
            extracted = tf.extractfile(wav_members[0])
            if extracted is None:
                raise RuntimeError("Failed to read WAV stream from TTS daemon tar response")
            out_wav.parent.mkdir(parents=True, exist_ok=True)
            out_wav.write_bytes(extracted.read())
        receipt["elapsed_sec"] = round(time.perf_counter() - t0, 3)
        return receipt
    finally:
        conn.close()


def bootstrap_dialect_primer(
    host_id: str,
    author_assets_dir: str | Path,
    *,
    lang: str = "yue",
    gender: str = "female",
    daemon_url: str = "http://127.0.0.1:18940",
    candidates: int = 6,
    primer_text: str | None = None,
    synthesize_fn: Callable[..., Any] | None = None,
    transcribe_fn: Callable[[str | Path], str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Bootstrap and acoustically select a warm Slot-2 dialect prosody primer without touching Slot 1."""
    hid = _normalize_host_id(host_id)
    norm_gender = _normalize_gender(gender)
    norm_lang = str(lang or "yue").strip().lower().replace("_", "-")
    if norm_lang in ("zh-yue", "cantonese"):
        norm_lang = "yue"
    n_cands = max(1, int(candidates))
    assets_dir = Path(author_assets_dir)
    slot1_wav = _resolve_slot1_storyteller_anchor(assets_dir)
    if is_forbidden_synthetic_anchor_name(slot1_wav):
        raise ValueError(f"Slot 1 reference_audio hit forbidden synthetic check: {slot1_wav}")

    eff_text = str(primer_text or DEFAULT_DIALECT_PRIMER_TEXTS.get(norm_lang) or DEFAULT_DIALECT_PRIMER_TEXTS["yue"]).strip()
    fallback_dir = (
        "沉稳温润的中低音广州女讲者，地道广州白话，温和笃定慢声细语，胸腔共鸣厚实，自然口语交流"
        if norm_gender == "female"
        else "沉稳温厚的广州男声讲地道粤语，低沉有磁性的纪录片说书男中音，胸腔共鸣厚实，语速平缓自然"
    )

    cand_records: list[dict[str, Any]] = []
    target_wav = assets_dir / f"{norm_lang}_prosody_primer_{hid}_warm_v1.wav"
    target_txt = target_wav.with_suffix(".txt")

    with tempfile.TemporaryDirectory(prefix="opl-dialect-primer-") as tmp_dir:
        td = Path(tmp_dir)
        staged_by_idx: dict[int, Path] = {}
        for idx in range(n_cands):
            seed = 101 + idx * 37
            cand_wav = td / f"cand_{idx:02d}_seed{seed}.wav"
            if synthesize_fn is not None:
                _invoke_injected_synthesizer(
                    synthesize_fn,
                    text=eff_text,
                    out_wav=cand_wav,
                    slot1_wav=slot1_wav,
                    seed=seed,
                    lang=norm_lang,
                    gender=norm_gender,
                )
            else:
                job = {
                    "tts_backend": "voxcpm_2",
                    "language": norm_lang,
                    "seed": seed,
                    "reference": str(slot1_wav),
                    "prompt_text": "",
                    "direction": fallback_dir,
                    "runtime_profile": {
                        "tts_backend": "voxcpm_2",
                        "gender": norm_gender,
                        "inference_timesteps": 25,
                        "cfg_value": 1.82,
                        "disable_direction_prefix": False,
                        "direction": fallback_dir,
                    },
                    "beats": [{"id": f"primer_c{idx:02d}", "lang": norm_lang, "text": eff_text}],
                }
                _synthesize_via_daemon_http(daemon_url=daemon_url, job_payload=job, out_wav=cand_wav)

            ev = score_dialect_primer_candidate(
                cand_wav,
                expected_text=eff_text,
                target_gender=norm_gender,
                ref_anchor_path=slot1_wav,
                transcribe_fn=transcribe_fn,
            )
            staged_by_idx[idx] = cand_wav
            cand_records.append({
                "candidate_index": idx,
                "seed": seed,
                "passed": ev["passed"],
                "score": ev["score"],
                "metrics": ev["metrics"],
                "reasons": ev["reasons"],
            })

        passing = [c for c in cand_records if c["passed"]]
        best_any = max(cand_records, key=lambda c: float(c["score"]))
        if not passing:
            return {
                "ok": False,
                "passed": False,
                "dry_run": bool(dry_run),
                "host_id": hid,
                "lang": norm_lang,
                "gender": norm_gender,
                "slot1_reference_audio": str(slot1_wav),
                "primer_text": eff_text,
                "primer_wav_path": None,
                "primer_text_path": None,
                "selected_candidate": None,
                "best_failed_candidate": best_any,
                "candidates": cand_records,
            }

        winner = max(passing, key=lambda c: float(c["score"]))
        win_wav = staged_by_idx[int(winner["candidate_index"])]
        if not dry_run:
            if target_wav.resolve() == slot1_wav.resolve():
                raise ValueError("Internal safety check failed: Slot-2 target collided with Slot-1 anchor")
            _atomic_copy_file(win_wav, target_wav)
            _atomic_write_text(target_txt, eff_text + "\n")

    return {
        "ok": True,
        "passed": True,
        "dry_run": bool(dry_run),
        "host_id": hid,
        "lang": norm_lang,
        "gender": norm_gender,
        "slot1_reference_audio": str(slot1_wav),
        "primer_text": eff_text,
        "primer_wav_path": str(target_wav) if not dry_run else None,
        "primer_text_path": str(target_txt) if not dry_run else None,
        "selected_candidate": winner,
        "candidates": cand_records,
    }
