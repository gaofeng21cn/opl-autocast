#!/usr/bin/env python3
"""Multi-language & constructed-language voice audition pack builder (`00_audition_compare_<host>.wav` + `AUDITION_REPORT.md`)."""
from __future__ import annotations

import math
import inspect
from pathlib import Path
import sys
import time
from typing import Any, Callable, Sequence

from .conlang import get_conlang_proxy, is_conlang_lang, transliterate_conlang
from .dialect_bootstrap import _estimate_f0_stats_hz, _synthesize_via_daemon_http
from .ingest import (
    TARGET_SAMPLE_RATE,
    _atomic_write_text,
    _atomic_write_wav_pcm16,
    _read_wav_pcm_and_meta,
    is_forbidden_synthetic_anchor_name,
)
from .script_cards import _normalize_gender, _normalize_host_id

AUDITION_SAMPLE_CORPUS: dict[str, dict[str, str]] = {
    "zh": {
        "label": "普通话 · Mandarin",
        "text": "当我们把散落在不同年代的线索拼合在一起，原本模糊的机制脉络就会立刻变得清晰立体。",
    },
    "en": {
        "label": "英语 · English",
        "text": "When we trace primary records side by side, small structural clues reveal how the entire system evolved.",
    },
    "yue": {
        "label": "粤语 · 粵語",
        "text": "只要将唔同年代留低嘅细节摆埋一齐对照，成件事背后嘅逻辑脉络即刻清清楚楚。",
    },
    "ja": {
        "label": "日语 · 日本語",
        "text": "古い記録を丁寧に読み解くと、時代を超えた仕組みのつながりが鮮やかに浮かび上がります。",
    },
    "fr": {
        "label": "法语 · Français",
        "text": "En reliant les archives anciennes pas à pas, la logique profonde de cette découverte apparaît clairement.",
    },
    "es": {
        "label": "西班牙语 · Español",
        "text": "Al comparar las fuentes originales con calma, cada detalle revela cómo funcionaba aquel sistema antiguo.",
    },
    "ar": {
        "label": "阿拉伯语 · العربية",
        "text": "عندما نجمع الأدلة التاريخية معاً تتضح لنا الصورة الكاملة خطوة بعد خطوة.",
    },
    "sjn": {
        "label": "辛达语 · Sindarin",
        "text": "Mae govannen! Elen síla erin daur, a galvorn dadh nuin lhûg.",
    },
    "qya": {
        "label": "昆雅语 · Quenya",
        "text": "Elen síla lúmenn' omentielvo, Quenya cala ná mára.",
    },
}


def _load_route_resolver() -> Callable[..., dict[str, Any]]:
    scripts_dir = Path(__file__).resolve().parents[1] / "workbench" / "scripts"
    if scripts_dir.is_dir() and str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        import tts_engine_plugins as _tep  # type: ignore

        return _tep.resolve_unified_language_route
    except Exception:
        def _fallback_resolver(
            target_lang: str | None,
            *,
            author_voice: dict[str, Any],
            style_profile: dict[str, Any] | None = None,
            author_assets_dir: Path | None = None,
            allow_refonly_fallback: bool = False,
        ) -> dict[str, Any]:
            raw = str(target_lang or "zh").strip().lower().replace("_", "-")
            prim = "zh" if raw in ("", "cmn") else ("yue" if raw in ("yue", "zh-yue", "cantonese") else raw.split("-", 1)[0])
            gender = _normalize_gender(str(author_voice.get("gender") or "female"))
            if prim == "zh":
                return {"route": "zh_mandarin_breeze", "tts_backend": "breeze_tts_2", "gender": gender}
            if prim == "en":
                return {
                    "route": "en_breeze_xling",
                    "tts_backend": "breeze_tts_2",
                    "synthesis_mode": "cross_lingual_edit",
                    "guidance_scale": 4.0,
                    "gender": gender,
                }
            if prim == "yue":
                return {"route": "yue_voxcpm2_refonly_warm_fallback", "tts_backend": "voxcpm_2", "gender": gender}
            return {
                "route": "polyglot_seedvc_48k",
                "tts_backend": "breeze_tts_2",
                "delegated_plugin": "polyglot_seedvc",
                "gender": gender,
            }

        return _fallback_resolver


def _resolve_reference_audio_path(author_yaml: Path, raw_ref: str) -> Path:
    ref_p = Path(raw_ref).expanduser()
    if ref_p.is_file():
        return ref_p
    for base in (author_yaml.parent, author_yaml.parent.parent, author_yaml.parent.parent.parent):
        cand = base / ref_p
        if cand.is_file():
            return cand
    return ref_p


def _invoke_audition_synthesizer(
    synthesize_fn: Callable[..., Any],
    *,
    lang: str,
    text: str,
    spoken_proxy_text: str,
    route_info: dict[str, Any],
    reference_audio: str,
    out_wav: Path,
    gender: str,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "lang": lang,
        "text": text,
        "spoken_proxy_text": spoken_proxy_text,
        "route": route_info,
        "route_info": route_info,
        "reference_audio": reference_audio,
        "out_wav": out_wav,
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
            res = synthesize_fn(lang, text, out_wav)
    return res if isinstance(res, dict) else {"out_wav": str(out_wav)}


def _resample_linear_if_needed(mono: Any, src_sr: int, dst_sr: int = TARGET_SAMPLE_RATE) -> Any:
    import numpy as np

    arr = np.asarray(mono, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or arr.size == 0 or src_sr <= 0:
        return arr
    dst_len = max(1, int(round(arr.size * float(dst_sr) / float(src_sr))))
    x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def build_voice_audition_pack(
    host_id: str,
    author_yaml_path: str | Path,
    output_dir: str | Path,
    *,
    langs: Sequence[str] = ("zh", "en", "yue", "ja", "sjn"),
    daemon_url: str = "http://127.0.0.1:18940",
    synthesize_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Synthesize multi-language & conlang audition clips, stitch `00_audition_compare_<host>.wav`, and write `AUDITION_REPORT.md`."""
    import numpy as np
    import yaml

    hid = _normalize_host_id(host_id)
    ay_path = Path(author_yaml_path)
    if not ay_path.is_file():
        raise FileNotFoundError(f"author_yaml_path not found: {ay_path}")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    author_doc = yaml.safe_load(ay_path.read_text(encoding="utf-8")) or {}
    voice_cfg = dict(author_doc.get("voice") or {})
    raw_ref = str(voice_cfg.get("reference_audio") or "").strip()
    if raw_ref and is_forbidden_synthetic_anchor_name(raw_ref):
        raise ValueError(f"Author profile Slot 1 reference_audio contains forbidden synthetic name: {raw_ref!r}")

    ref_path = _resolve_reference_audio_path(ay_path, raw_ref) if raw_ref else None
    assets_dir = ref_path.parent if (ref_path and ref_path.parent.is_dir()) else ay_path.parent
    route_resolver = _load_route_resolver()

    lang_list = [str(l).strip().lower() for l in langs if str(l).strip()]
    if not lang_list:
        raise ValueError("langs must contain at least one language code")

    silence_pad = np.zeros(int(round(TARGET_SAMPLE_RATE * 0.60)), dtype=np.float32)
    stitched_segments: list[Any] = []
    entries: list[dict[str, Any]] = []

    for idx, lang_code in enumerate(lang_list, start=1):
        route_info = route_resolver(
            lang_code,
            author_voice=voice_cfg,
            author_assets_dir=assets_dir,
            allow_refonly_fallback=True,
        )
        gender = _normalize_gender(str(route_info.get("gender") or voice_cfg.get("gender") or "female"))
        corpus_item = AUDITION_SAMPLE_CORPUS.get(lang_code) or {
            "label": lang_code.upper(),
            "text": "Every detail in this historical archive connects naturally across languages.",
        }
        subtitle_text = corpus_item["text"]
        conlang_spec = get_conlang_proxy(lang_code) if is_conlang_lang(lang_code) else None
        spoken_proxy_text = transliterate_conlang(subtitle_text, lang_code) if conlang_spec else subtitle_text
        proxy_source_label = "-"
        if conlang_spec is not None:
            voice_key = "edge_female" if gender == "female" else "edge_male"
            proxy_source_label = f"{conlang_spec['proxy_lang']} ({conlang_spec.get(voice_key)})"
        elif route_info.get("delegated_plugin") == "polyglot_seedvc":
            proxy_source_label = f"native:{lang_code} (Edge-TTS/MMS -> Seed-VC)"

        clip_wav = out_dir / f"{idx:02d}_{lang_code}_{hid}.wav"
        eff_ref = str(route_info.get("reference_audio") or (ref_path if ref_path else raw_ref))
        t0 = time.perf_counter()
        if synthesize_fn is not None:
            _invoke_audition_synthesizer(
                synthesize_fn,
                lang=lang_code,
                text=subtitle_text,
                spoken_proxy_text=spoken_proxy_text,
                route_info=route_info,
                reference_audio=eff_ref,
                out_wav=clip_wav,
                gender=gender,
            )
        else:
            req_backend = str(route_info.get("tts_backend") or "breeze_tts_2")
            eff_prompt_text = (
                str(route_info["prompt_text"])
                if "prompt_text" in route_info
                else str(voice_cfg.get("prompt_text") or "")
            )
            job: dict[str, Any] = {
                "tts_backend": req_backend,
                "language": lang_code,
                "reference": eff_ref,
                "prompt_text": eff_prompt_text,
                "runtime_profile": dict(route_info),
                "beats": [{"id": f"aud_{idx:02d}_{lang_code}", "lang": lang_code, "text": subtitle_text}],
            }
            route_dir = str(route_info.get("direction") or "").strip()
            if route_dir:
                job["direction"] = route_dir
            if route_info.get("prompt_wav_path"):
                job["prompt_wav_path"] = str(route_info["prompt_wav_path"])
            _synthesize_via_daemon_http(daemon_url=daemon_url, job_payload=job, out_wav=clip_wav)
        elapsed_s = max(1e-4, time.perf_counter() - t0)

        mono, sr, _ch, _sw, clip_cnt, peak_abs = _read_wav_pcm_and_meta(clip_wav)
        mono_48k = _resample_linear_if_needed(mono, sr, TARGET_SAMPLE_RATE)
        if sr != TARGET_SAMPLE_RATE:
            _atomic_write_wav_pcm16(clip_wav, mono_48k, sample_rate=TARGET_SAMPLE_RATE)

        dur_s = round(float(mono_48k.size) / float(TARGET_SAMPLE_RATE), 3)
        rtf = round(elapsed_s / max(dur_s, 1e-3), 4)
        f0_med, _ = _estimate_f0_stats_hz(mono_48k, TARGET_SAMPLE_RATE)

        frame_len = max(1, int(TARGET_SAMPLE_RATE * 0.020))
        if mono_48k.size >= frame_len:
            nf = mono_48k.size // frame_len
            rms = np.sqrt(np.mean(mono_48k[: nf * frame_len].reshape(nf, frame_len).astype(np.float64) ** 2, axis=1))
        else:
            rms = np.asarray([float(np.sqrt(np.mean(mono_48k.astype(np.float64) ** 2)))], dtype=np.float64)
        db = 20.0 * np.log10(np.maximum(rms, 1e-7))
        p10_db = round(float(np.percentile(db, 10)), 2)
        p90_db = round(float(np.percentile(db, 90)), 2)
        snr_db = round(p90_db - p10_db, 2)
        peak_dbfs = round(float(20.0 * np.log10(max(peak_abs, 1e-7))), 2)
        healthy = bool(dur_s > 0.3 and clip_cnt == 0 and p90_db >= -32.0)

        if stitched_segments:
            stitched_segments.append(silence_pad)
        stitched_segments.append(mono_48k)

        entries.append({
            "index": idx,
            "lang": lang_code,
            "label": corpus_item["label"],
            "wav_path": str(clip_wav),
            "route": str(route_info.get("route") or ""),
            "tts_backend": str(route_info.get("tts_backend") or ""),
            "delegated_plugin": route_info.get("delegated_plugin"),
            "proxy_source": proxy_source_label,
            "subtitle_text": subtitle_text,
            "spoken_proxy_text": spoken_proxy_text,
            "conlang_proxy_applied": conlang_spec is not None,
            "duration_sec": dur_s,
            "elapsed_sec": round(elapsed_s, 4),
            "rtf": rtf,
            "f0_med_hz": f0_med,
            "snr_db": snr_db,
            "peak_dbfs": peak_dbfs,
            "clipping_samples": clip_cnt,
            "healthy": healthy,
        })

    compare_wav = out_dir / f"00_audition_compare_{hid}.wav"
    full_wave = np.concatenate(stitched_segments) if stitched_segments else np.zeros(0, dtype=np.float32)
    _atomic_write_wav_pcm16(compare_wav, full_wave, sample_rate=TARGET_SAMPLE_RATE)
    total_dur_s = round(float(full_wave.size) / float(TARGET_SAMPLE_RATE), 3)

    report_lines = [
        f"# 多语种与人造语盲听试听报告 · `{hid}`",
        "",
        f"- **拼接对比总音频**：`{compare_wav.name}`（`48 kHz PCM_16`，句间 `0.6s` 静音间隔，总长 `{total_dur_s}s`）",
        f"- **作者档案**：`{ay_path.name}`（`voice_engine = {voice_cfg.get('voice_engine') or '3.0.0'}`）",
        "",
        "## 各语种路由与声学指标",
        "",
        "| # | 语种 | 命中路由 / 插件 | 音系源代理 | 时长 (s) | RTF | 中位 F0 (Hz) | SNR (dB) | 健康度 |",
        "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for e in entries:
        plug_str = e["route"]
        if e.get("delegated_plugin"):
            plug_str = f"{plug_str} (`{e['delegated_plugin']}`)"
        else:
            plug_str = f"{plug_str} (`{e['tts_backend']}`)"
        f0_str = f"{e['f0_med_hz']:.1f}" if e["f0_med_hz"] is not None else "-"
        health_str = "PASS" if e["healthy"] else "WARN"
        report_lines.append(
            f"| {e['index']} | `{e['lang']}` ({e['label']}) | {plug_str} | `{e['proxy_source']}` | "
            f"{e['duration_sec']:.2f} | {e['rtf']:.3f} | {f0_str} | {e['snr_db']:.1f} | {health_str} |"
        )

    conlang_items = [e for e in entries if e["conlang_proxy_applied"]]
    if conlang_items:
        report_lines.extend(["", "## 人造语字幕原文 vs 发音转写双轨核验", ""])
        for e in conlang_items:
            report_lines.extend([
                f"- **`{e['lang']}` ({e['label']})**：",
                f"  - 屏幕字幕保留原文：`{e['subtitle_text']}`",
                f"  - 源 TTS 表音转写（`spoken_proxy_text`）：`{e['spoken_proxy_text']}`",
            ])

    report_md_path = out_dir / "AUDITION_REPORT.md"
    _atomic_write_text(report_md_path, "\n".join(report_lines).rstrip() + "\n")

    return {
        "ok": all(bool(e["healthy"]) for e in entries),
        "host_id": hid,
        "compare_wav_path": str(compare_wav),
        "report_markdown_path": str(report_md_path),
        "sample_rate": TARGET_SAMPLE_RATE,
        "total_duration_sec": total_dur_s,
        "entries": entries,
    }
