#!/usr/bin/env python3
"""Unified 30+ language & declarative conlang companion (`PolyglotSeedVC`, `voice_engine = 3.0.0`)."""
from __future__ import annotations

import argparse, asyncio, hashlib, json, math, os, random, re, shutil, signal, subprocess, sys, tempfile, threading, time, unicodedata, uuid
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    from workbench_core.native_exec import PIPE_SENTINEL as _V4_PIPE, run_compat as _v4_run_cmd
    from workbench_core.node_config import get_setting as _v4_cfg_get
except ImportError:
    _V4_PIPE, _v4_run_cmd = subprocess.PIPE, subprocess.run
    def _v4_cfg_get(k: str, d: Any = None) -> Any:
        key = k if str(k).startswith("OPL_") else f"OPL_{str(k).upper()}"
        return os.environ.get(key, d)

OUTPUT_SAMPLE_RATE = 48000
ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
_LEGACY_BRACES_RE = re.compile(r"\{\s*(?:[A-Z0-9 ]+|[a-züv]+[1-5])\s*\}")
_QUOTE_WRAP_RE = re.compile(r"[《》“”‘’「」『』]")
_FEMALE_HINT_RE = re.compile(r"(?:^|[^a-z])(female|woman|girl|lady|she|her|soprano|alto)(?:[^a-z]|$)|女", re.IGNORECASE)

_V = lambda em, ef, mr: {"edge_male": em, "edge_female": ef, "mms_repo": mr}
POLYGLOT_VOICE_MAP: dict[str, dict[str, str | None]] = {
    "ar": _V("ar-SA-HamedNeural", "ar-SA-ZariyahNeural", "facebook/mms-tts-ara"),
    "cy": _V("cy-GB-AledNeural", "cy-GB-NiaNeural", "facebook/mms-tts-cym"),
    "da": _V("da-DK-JeppeNeural", "da-DK-ChristelNeural", "facebook/mms-tts-dan"),
    "de": _V("de-DE-ConradNeural", "de-DE-KatjaNeural", "facebook/mms-tts-deu"),
    "el": _V("el-GR-NestorasNeural", "el-GR-AthinaNeural", "facebook/mms-tts-ell"),
    "grc": _V("el-GR-NestorasNeural", "el-GR-AthinaNeural", "facebook/mms-tts-ell"),
    "es": _V("es-MX-JorgeNeural", "es-ES-ElviraNeural", "facebook/mms-tts-spa"),
    "fa": _V("fa-IR-FaridNeural", "fa-IR-DilaraNeural", "facebook/mms-tts-fas"),
    "fi": _V("fi-FI-HarriNeural", "fi-FI-NooraNeural", "facebook/mms-tts-fin"),
    "fr": _V("fr-FR-HenriNeural", "fr-FR-DeniseNeural", "facebook/mms-tts-fra"),
    "he": _V("he-IL-AvriNeural", "he-IL-HilaNeural", "facebook/mms-tts-heb"),
    "hi": _V("hi-IN-MadhurNeural", "hi-IN-SwaraNeural", "facebook/mms-tts-hin"),
    "id": _V("id-ID-ArdiNeural", "id-ID-GadisNeural", "facebook/mms-tts-ind"),
    "it": _V("it-IT-DiegoNeural", "it-IT-ElsaNeural", "facebook/mms-tts-ita"),
    "ja": _V("ja-JP-KeitaNeural", "ja-JP-NanamiNeural", None),
    "km": _V("km-KH-PisethNeural", "km-KH-SreymomNeural", "facebook/mms-tts-khm"),
    "ko": _V("ko-KR-InJoonNeural", "ko-KR-SunHiNeural", "facebook/mms-tts-kor"),
    "la": _V("it-IT-DiegoNeural", "it-IT-ElsaNeural", "facebook/mms-tts-lat"),
    "lo": _V("lo-LA-ChanthavongNeural", "lo-LA-KeomanyNeural", "facebook/mms-tts-lao"),
    "ms": _V("ms-MY-OsmanNeural", "ms-MY-YasminNeural", "facebook/mms-tts-zlm"),
    "my": _V("my-MM-ThihaNeural", "my-MM-NilarNeural", "facebook/mms-tts-mya"),
    "nl": _V("nl-NL-MaartenNeural", "nl-NL-ColetteNeural", "facebook/mms-tts-nld"),
    "no": _V("nb-NO-FinnNeural", "nb-NO-PernilleNeural", "facebook/mms-tts-nob"),
    "nb": _V("nb-NO-FinnNeural", "nb-NO-PernilleNeural", "facebook/mms-tts-nob"),
    "nn": _V("nb-NO-FinnNeural", "nb-NO-PernilleNeural", "facebook/mms-tts-nob"),
    "pl": _V("pl-PL-MarekNeural", "pl-PL-ZofiaNeural", "facebook/mms-tts-pol"),
    "pt": _V("pt-BR-AntonioNeural", "pt-BR-FranciscaNeural", "facebook/mms-tts-por"),
    "ru": _V("ru-RU-DmitryNeural", "ru-RU-SvetlanaNeural", "facebook/mms-tts-rus"),
    "sa": _V("hi-IN-MadhurNeural", "hi-IN-SwaraNeural", "facebook/mms-tts-san"),
    "sv": _V("sv-SE-MattiasNeural", "sv-SE-SofieNeural", "facebook/mms-tts-swe"),
    "sw": _V("sw-KE-RafikiNeural", "sw-KE-ZuriNeural", "facebook/mms-tts-swh"),
    "th": _V("th-TH-NiwatNeural", "th-TH-PremwadeeNeural", "facebook/mms-tts-tha"),
    "tl": _V("fil-PH-AngeloNeural", "fil-PH-BlessicaNeural", "facebook/mms-tts-tgl"),
    "fil": _V("fil-PH-AngeloNeural", "fil-PH-BlessicaNeural", "facebook/mms-tts-tgl"),
    "tr": _V("tr-TR-AhmetNeural", "tr-TR-EmelNeural", "facebook/mms-tts-tur"),
    "vi": _V("vi-VN-NamMinhNeural", "vi-VN-HoaiMyNeural", "facebook/mms-tts-vie"),
}

_FALLBACK_CONLANG_PROXIES: dict[str, dict[str, Any]] = {
    "sjn": {
        "display_name": "Sindarin", "zh_name": "辛达语", "endonym": "辛达语 · Sindarin",
        "proxy_lang": "cy", "edge_female": "cy-GB-NiaNeural", "edge_male": "cy-GB-AledNeural",
        "mms_repo": "facebook/mms-tts-cym", "rate_pct": 0, "gap_seconds": 0.36, "rule_set_id": "sindarin_to_welsh_v1",
        "rules": [
            {"id": "01_dh_to_dd", "pattern": "dh", "replacement": "dd", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "02_lh_to_ll", "pattern": "lh", "replacement": "ll", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "03_nonfinal_f_to_ff", "pattern": r"(?<![fF])f(?![fF])(?=\w)", "replacement": "ff", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "04_final_f_or_any_v_to_f", "pattern": r"(?:(?<![fF])f(?!\w)|v)", "replacement": "f", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "05_diphthong_au_to_aw", "pattern": "au", "replacement": "aw", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "06_close_back_u_to_w", "pattern": "[uû]", "replacement": "w", "charmap": {"u": "w", "û": "ŵ"}, "flags": ["IGNORECASE"], "preserve_case": True},
        ],
    },
    "qya": {
        "display_name": "Quenya", "zh_name": "昆雅语", "endonym": "昆雅语 · Quenya",
        "proxy_lang": "fi", "edge_female": "fi-FI-NooraNeural", "edge_male": "fi-FI-HarriNeural",
        "mms_repo": "facebook/mms-tts-fin", "rate_pct": 0, "gap_seconds": 0.34, "rule_set_id": "quenya_to_finnish_v1",
        "rules": [
            {"id": "01_qu_to_kv", "pattern": "qu", "replacement": "kv", "flags": ["IGNORECASE"], "preserve_case": True},
            {"id": "02_c_to_k", "pattern": "c", "replacement": "k", "flags": ["IGNORECASE"], "preserve_case": True},
        ],
    },
}

_BREEZE_NATIVE_PRIMS = frozenset({"zh", "cmn", "yue", "cantonese", "en"})
_MMS_CACHE: OrderedDict[str, tuple[Any, Any]] = OrderedDict()
_MMS_CACHE_MAX, _CONLANG_MOD_CACHE = 4, False


class PolyglotSeedVCUnavailableError(RuntimeError):
    """Raised when a polyglot foreign segment arrives on a node missing `.venv-polyglot` or `seed-vc`."""


def _load_conlang_module() -> Any | None:
    global _CONLANG_MOD_CACHE
    if _CONLANG_MOD_CACHE is not False: return _CONLANG_MOD_CACHE
    here = Path(__file__).resolve()
    if len(here.parents) >= 4 and (here.parents[3] / "runtime/voice_studio/conlang.py").is_file():
        sys.path.insert(0, str(here.parents[3])) if str(here.parents[3]) not in sys.path else None
    try:
        from runtime.voice_studio import conlang as _cmod  # type: ignore
        _CONLANG_MOD_CACHE = _cmod
    except Exception:
        _CONLANG_MOD_CACHE = None
    return _CONLANG_MOD_CACHE


def _candidate_flat_conlang_json_paths(runtime_root: Path | None = None) -> list[Path]:
    here = Path(__file__).resolve().parent
    cands = [here / "conlang_proxies.json", here.parent / "data/conlang_proxies.json", *([Path(runtime_root) / "conlang_proxies.json"] if runtime_root else [])]
    return list(dict.fromkeys(p for p in cands if p.is_file()))


def _fallback_preserve_case(m: re.Match[str], rep: str) -> str:
    s = m.group(0)
    if not s or not rep or s.islower(): return rep
    if len(s) >= 2: return rep.upper() if s.isupper() else (rep[0].upper() + rep[1:].lower() if s[0].isupper() else rep)
    if s.isupper():
        if len(rep) == 1: return rep.upper()
        nxt, prv = (m.string[m.end()] if m.end() < len(m.string) else ""), (m.string[m.start() - 1] if m.start() > 0 else "")
        return rep.upper() if ((nxt.isalpha() and nxt.isupper()) or (prv.isalpha() and prv.isupper())) else rep[0].upper() + rep[1:].lower()
    return rep


def _fallback_apply_rules(text: str, rules: list[dict[str, Any]]) -> str:
    out = unicodedata.normalize("NFC", str(text or ""))
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("pattern"): continue
        rep, cmap, pcase = str(rule.get("replacement", "")), rule.get("charmap") if isinstance(rule.get("charmap"), dict) else None, bool(rule.get("preserve_case", False))
        flags = re.IGNORECASE if any(str(f).upper() in ("IGNORECASE", "I") for f in (rule.get("flags") or ())) else 0
        out = re.compile(str(rule["pattern"]), flags).sub(lambda m, _r=rep, _c=cmap, _p=pcase: (_fallback_preserve_case(m, e) if _p else e) if (e := str(_c[m.group(0).lower()]) if (_c and m.group(0).lower() in _c) else _r) is not None else _r, out)
    return out


def _list_effective_conlang_proxies(runtime_root: Path | None = None) -> dict[str, dict[str, Any]]:
    extra = _candidate_flat_conlang_json_paths(runtime_root)
    if (cmod := _load_conlang_module()) is not None: return cmod.list_conlang_proxies(extra_registry_paths=extra)
    merged = deepcopy(_FALLBACK_CONLANG_PROXIES)
    for jp in extra:
        try:
            doc = json.loads(jp.read_text(encoding="utf-8"))
            raw = doc.get("proxies") if isinstance(doc, dict) and isinstance(doc.get("proxies"), dict) else doc
            if isinstance(raw, dict):
                merged.update({str(k).strip().lower(): deepcopy(v) for k, v in raw.items() if isinstance(v, dict) and v.get("proxy_lang")})
        except Exception: continue
    return merged


list_registered_conlang_codes = lambda runtime_root=None: sorted(_list_effective_conlang_proxies(runtime_root).keys())


def normalize_lang_key(lang: str | None) -> str:
    raw = str(lang or "zh").strip().lower().replace("_", "-")
    if not raw: return "zh"
    if raw == "zh-yue": return "yue"
    return raw[6:] if raw.startswith("art-x-") else (raw[2:] if raw.startswith("x-") else raw.split("-", 1)[0])


def _lookup_conlang_proxy(lang: str | None) -> dict[str, Any] | None:
    raw = str(lang or "").strip().lower().replace("_", "-")
    if not raw: return None
    proxies = _list_effective_conlang_proxies()
    entry = proxies.get(raw) or proxies.get(normalize_lang_key(raw))
    return deepcopy(entry) if entry is not None else None


def _transliterate_conlang_text(text: str, lang: str) -> str:
    if (cmod := _load_conlang_module()) is not None: return cmod.transliterate_conlang(text, lang, extra_registry_paths=_candidate_flat_conlang_json_paths())
    return text if (spec := _lookup_conlang_proxy(lang)) is None else _fallback_apply_rules(text, spec.get("rules") if isinstance(spec.get("rules"), list) else [])


def is_polyglot_seedvc_lang(lang: str | None) -> bool:
    raw = str(lang or "zh").strip().lower().replace("_", "-")
    return bool(raw) and raw != "zh-yue" and normalize_lang_key(raw) not in _BREEZE_NATIVE_PRIMS


def get_polyglot_voice_entry(lang: str | None) -> dict[str, Any]:
    raw, prim = str(lang or "").strip().lower().replace("_", "-"), normalize_lang_key(lang)
    if (cs := _lookup_conlang_proxy(raw)) is not None:
        pl = normalize_lang_key(str(cs.get("proxy_lang") or "")); base = POLYGLOT_VOICE_MAP.get(pl) or {}
        return {"edge_male": cs.get("edge_male") or base.get("edge_male"), "edge_female": cs.get("edge_female") or base.get("edge_female"), "mms_repo": cs.get("mms_repo") if "mms_repo" in cs else base.get("mms_repo"), "conlang_proxy": True, "proxy_lang": pl, "display_name": cs.get("display_name", prim), "endonym": cs.get("endonym", prim), "rule_set_id": cs.get("rule_set_id", ""), "rate_pct": int(cs.get("rate_pct", 0) or 0), "gap_seconds": float(cs.get("gap_seconds", 0.34) or 0.34)}
    if (entry := POLYGLOT_VOICE_MAP.get(raw) or POLYGLOT_VOICE_MAP.get(prim)) is None:
        raise ValueError(f"Unsupported polyglot language code for PolyglotSeedVC: {lang!r}")
    return dict(entry)


def sanitize_foreign_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", _QUOTE_WRAP_RE.sub("", _LEGACY_BRACES_RE.sub("", ANNOTATION_RE.sub(lambda m: m.group(1), str(text or ""))))).strip()


def infer_anchor_gender(ref_audio_path: str | None = "", speaker: str | None = "", anchor_f0_med: float | None = None) -> str:
    if _FEMALE_HINT_RE.search(str(ref_audio_path or "")) or _FEMALE_HINT_RE.search(str(speaker or "")): return "female"
    return "female" if (anchor_f0_med is not None and float(anchor_f0_med) >= 165.0) else "male"


def resolve_polyglot_paths(runtime_root: Path | None = None) -> tuple[Path, Path]:
    rt = Path(os.path.abspath(str(runtime_root or (Path.home() / "ai/breeze-tts-prod"))))
    ep, es = _v4_cfg_get("polyglot_python", "").strip(), _v4_cfg_get("seed_vc_root", "").strip()
    return Path(os.path.abspath(ep or str(rt / ".venv-polyglot/bin/python"))), Path(os.path.abspath(es or str(rt / "seed-vc")))


def is_polyglot_runtime_ready(runtime_root: Path | None = None) -> bool:
    vp, sv = resolve_polyglot_paths(runtime_root)
    return vp.is_file() and os.access(str(vp), os.X_OK) and (sv / "inference.py").is_file()


def _upsample_to_wav_sr(audio: Any, src_sr: int, dst_sr: int) -> Any:
    import numpy as np
    arr = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or arr.size == 0 or int(src_sr) <= 0 or int(dst_sr) <= 0: return arr
    if _v4_cfg_get("disable_rust_audio_dsp", "").strip().lower() not in ("1", "true", "yes", "on"):
        try:
            import opl_audio_dsp_rs as _dsp  # type: ignore[import-not-found]
            return _dsp.resample_poly_48k_rs(arr, int(src_sr), int(dst_sr))
        except Exception: pass
    from scipy.signal import resample_poly
    g = math.gcd(int(dst_sr), int(src_sr))
    return resample_poly(arr, int(dst_sr) // g, int(src_sr) // g).astype(np.float32)


def _decode_mp3_to_wav(mp3_path: Path, wav_path: Path, target_sr: int = 22050) -> None:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    ff = shutil.which("ffmpeg") or next((c for c in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", str(Path.home() / ".local/bin/ffmpeg")) if os.path.isfile(c) and os.access(c, os.X_OK)), "ffmpeg")
    res = _v4_run_cmd([ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3_path), "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16", str(wav_path)], stdout=_V4_PIPE, stderr=_V4_PIPE, timeout=30, check=False)
    if res.returncode != 0 or not wav_path.is_file():
        raise RuntimeError(f"ffmpeg decode failed ({res.returncode}): {res.stderr.decode('utf-8', 'replace')[-300:]}")


async def _edge_save_mp3_async(text: str, voice: str, out_mp3: Path, timeout_sec: float = 20.0, rate_pct: int = 0) -> None:
    import edge_tts  # type: ignore
    kw: dict[str, Any] = {"text": text, "voice": voice, **({"rate": f"{int(rate_pct):+d}%"} if int(rate_pct or 0) != 0 else {})}
    await asyncio.wait_for(edge_tts.Communicate(**kw).save(str(out_mp3)), timeout=timeout_sec)


def _edge_synthesize_to_wav(text: str, voice: str, out_wav: Path, *, target_sr: int = 22050, timeout_sec: float = 20.0, rate_pct: int = 0) -> None:
    last_exc: Exception | None = None
    for attempt in range(2):
        mp3_tmp = out_wav.with_suffix(f".edge_{attempt}_{os.getpid()}.mp3")
        try:
            asyncio.run(_edge_save_mp3_async(text, voice, mp3_tmp, timeout_sec=timeout_sec, rate_pct=int(rate_pct)))
            if not mp3_tmp.is_file() or mp3_tmp.stat().st_size < 128: raise RuntimeError("edge_tts emitted empty audio")
            _decode_mp3_to_wav(mp3_tmp, out_wav, target_sr=target_sr); return
        except Exception as exc:
            last_exc = exc
            if attempt == 0: time.sleep(0.5 + random.uniform(0.0, 0.25))
        finally:
            try: mp3_tmp.unlink(missing_ok=True)
            except OSError: pass
    raise RuntimeError(f"edge_tts failed for voice={voice}: {last_exc!r}")


def _mms_synthesize_to_wav(text: str, mms_repo: str, out_wav: Path, *, target_sr: int = 22050) -> None:
    import numpy as np, soundfile as sf, torch
    from transformers import AutoTokenizer, VitsModel
    if mms_repo in _MMS_CACHE: _MMS_CACHE.move_to_end(mms_repo); tok, model = _MMS_CACHE[mms_repo]
    else:
        tok, model = AutoTokenizer.from_pretrained(mms_repo), VitsModel.from_pretrained(mms_repo); model.eval()
        _MMS_CACHE[mms_repo] = (tok, model)
        while len(_MMS_CACHE) > _MMS_CACHE_MAX: _MMS_CACHE.popitem(last=False)
    with torch.no_grad(): wf = model(**tok(text, return_tensors="pt")).waveform[0].cpu().numpy().astype(np.float32)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), np.clip(_upsample_to_wav_sr(wf, int(getattr(model.config, "sampling_rate", 16000) or 16000), target_sr), -1.0, 1.0), target_sr, subtype="PCM_16")


def synthesize_native_source_wav(text: str, lang: str, *, gender: str = "male", out_wav: Path, force_mms: bool | None = None, target_sr: int = 22050, edge_timeout_sec: float = 20.0) -> dict[str, Any]:
    clean = sanitize_foreign_text(text)
    if not clean: raise ValueError("empty foreign text after sanitization")
    entry = get_polyglot_voice_entry(lang); is_con = bool(entry.get("conlang_proxy"))
    spoken = _transliterate_conlang_text(clean, lang) if is_con else clean
    meta = {"conlang_proxy_applied": True, "proxy_lang": entry.get("proxy_lang"), "original_text": clean, "spoken_proxy_text": spoken} if is_con else {}
    edge_voice, mms_repo = entry.get("edge_female" if str(gender).lower() == "female" else "edge_male") or entry.get("edge_male"), entry.get("mms_repo")
    use_mms = bool(force_mms) if force_mms is not None else (_v4_cfg_get("polyglot_force_mms", "0").strip().lower() in ("1", "true", "yes", "on"))
    edge_err = None
    if not use_mms and edge_voice:
        try:
            _edge_synthesize_to_wav(spoken, str(edge_voice), out_wav, target_sr=target_sr, timeout_sec=edge_timeout_sec, rate_pct=int(entry.get("rate_pct") or 0))
            return {"wav_path": str(out_wav), "source_engine": "edge_tts", "voice": str(edge_voice), **meta}
        except Exception as exc: edge_err = repr(exc)
    if mms_repo:
        _mms_synthesize_to_wav(spoken, str(mms_repo), out_wav, target_sr=target_sr)
        return {"wav_path": str(out_wav), "source_engine": "mms_tts", "voice": str(mms_repo), **meta, **({"edge_fallback_reason": edge_err} if edge_err else {})}
    raise RuntimeError(f"Native source TTS failed for lang={lang!r} (no MMS fallback available); edge_error={edge_err}")


def _estimate_median_f0_hz(wav: Any, sr: int) -> float | None:
    import numpy as np
    arr = np.asarray(wav, dtype=np.float64).reshape(-1)
    win, hop = max(64, int(round(0.040 * sr))), max(16, int(round(0.010 * sr)))
    lo, hi = max(8, int(sr / 480.0)), min(win - 2, int(sr / 75.0))
    if arr.size < max(int(sr * 0.25), win * 2) or hi <= lo + 2: return None
    frames = np.lib.stride_tricks.as_strided(arr, shape=((arr.size - win) // hop + 1, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    active = frames[rms >= max(0.010, float(np.percentile(rms, 85)) * 0.22)] if (rms.size and float(np.max(rms)) >= 1e-4) else np.empty((0, win))
    if active.shape[0] < 5: return None
    spec = np.fft.rfft(active - np.mean(active, axis=1, keepdims=True), n=1 << (2 * win - 1).bit_length(), axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=1 << (2 * win - 1).bit_length(), axis=1)[:, :win]
    ok = ac[:, 0] > 1e-9
    if not np.any(ok): return None
    sub = ac[ok, lo : hi + 1] / ac[ok, 0:1]; pk = np.argmax(sub, axis=1); good = sub[np.arange(sub.shape[0]), pk] >= 0.45
    if not np.any(good): return None
    f0s = float(sr) / np.maximum(1.0, (lo + pk[good]).astype(np.float64)); f0s = f0s[(f0s >= 75.0) & (f0s <= 480.0)]
    return float(np.median(f0s)) if f0s.size >= 5 else None


def _maybe_prealign_source_f0(source_audio: Any, sr: int, anchor_f0_med: float | None, *, trigger_st: float = 2.2, max_shift_st: float = 3.0) -> tuple[Any, float]:
    import numpy as np
    arr = np.asarray(source_audio, dtype=np.float32).reshape(-1)
    src_f0 = _estimate_median_f0_hz(arr, sr) if (anchor_f0_med and anchor_f0_med > 0 and arr.size >= int(sr * 0.25)) else None
    if not src_f0 or not anchor_f0_med: return arr, 0.0
    diff = 12.0 * math.log2(float(anchor_f0_med) / float(src_f0))
    shift = max(-max_shift_st, min(max_shift_st, diff - math.copysign(0.5, diff))) if abs(diff) > trigger_st else 0.0
    if abs(shift) < 0.25: return arr, 0.0
    import librosa
    return np.asarray(librosa.effects.pitch_shift(arr, sr=sr, n_steps=float(shift)), dtype=np.float32).reshape(-1), round(float(shift), 3)


def _load_seed_vc_bundle(seed_vc_root: Path, device_str: str) -> dict[str, Any]:
    sv_abs = os.path.abspath(str(seed_vc_root))
    os.environ["HF_HUB_CACHE"] = os.path.join(_v4_cfg_get("seed_vc_checkpoints_dir", "").strip() or os.path.join(sv_abs, "checkpoints"), "hf_cache")
    sys.path.insert(0, sv_abs) if sv_abs not in sys.path else None
    prev = os.getcwd()
    try:
        os.chdir(sv_abs)
        import torch, inference as sv_inf  # type: ignore
        dev = torch.device(device_str); sv_inf.device = dev; fp16 = dev.type == "cuda"
        model, sem_fn, _f0, voc_fn, camp, to_mel, mel_args = sv_inf.load_models(argparse.Namespace(f0_condition=False, checkpoint=None, config=None, fp16=fp16))
        return {"sv_inf": sv_inf, "model": model, "semantic_fn": sem_fn, "vocoder_fn": voc_fn, "campplus_model": camp, "to_mel": to_mel, "sr": int(mel_args["sampling_rate"]), "device": dev, "fp16": fp16, "ref_cache": {}}
    finally: os.chdir(prev)


def _extract_semantic_long(waves_16k: Any, semantic_fn: Any) -> Any:
    import torch
    if waves_16k.size(-1) <= 480000: return semantic_fn(waves_16k)
    ov, chunks, buf, pos = 5, [], None, 0
    while pos < waves_16k.size(-1):
        ch = waves_16k[:, pos : pos + 480000] if buf is None else torch.cat([buf, waves_16k[:, pos : pos + 16000 * (30 - ov)]], dim=-1)
        sc = semantic_fn(ch); chunks.append(sc if pos == 0 else sc[:, 50 * ov :]); buf = ch[:, -16000 * ov :]
        pos += 480000 if pos == 0 else ch.size(-1) - 16000 * ov
    return torch.cat(chunks, dim=1)


def _run_seed_vc_convert(bundle: dict[str, Any], *, source_wav: Path, ref_wav: Path, out_wav: Path, seed: int = 42, diffusion_steps: int = 25, inference_cfg_rate: float = 0.7, length_adjust: float = 1.0, prealign_f0: bool = False) -> dict[str, Any]:
    import librosa, numpy as np, soundfile as sf, torch, torchaudio
    dev, sr, model, sem_fn, voc_fn, camp, mel_fn, xfade = bundle["device"], bundle["sr"], bundle["model"], bundle["semantic_fn"], bundle["vocoder_fn"], bundle["campplus_model"], bundle["to_mel"], bundle["sv_inf"].crossfade
    hop, ov_f = 256, 16; max_ctx, ov_w = sr // hop * 30, ov_f * hop
    rk = os.path.abspath(str(ref_wav))
    if rk not in bundle["ref_cache"]:
        rn, _ = librosa.load(rk, sr=sr); rt = torch.tensor(rn[: sr * 25]).unsqueeze(0).float().to(dev); o16 = torchaudio.functional.resample(rt, sr, 16000)
        mel2 = mel_fn(rt); f2 = torchaudio.compliance.kaldi.fbank(o16, num_mel_bins=80, dither=0, sample_frequency=16000)
        pc, *_ = model.length_regulator(sem_fn(o16), ylens=torch.LongTensor([mel2.size(2)]).to(dev), n_quantizers=3, f0=None)
        bundle["ref_cache"][rk] = {"mel2": mel2, "style2": camp((f2 - f2.mean(dim=0, keepdim=True)).unsqueeze(0)), "prompt_cond": pc, "f0_med": _estimate_median_f0_hz(rn, sr)}
    rf = bundle["ref_cache"][rk]; mel2, style2, pcond = rf["mel2"], rf["style2"], rf["prompt_cond"]
    src_np, _ = librosa.load(str(source_wav), sr=sr)
    src_np, shift_st = _maybe_prealign_source_f0(src_np, sr, rf["f0_med"]) if prealign_f0 else (src_np, 0.0)
    torch.manual_seed(int(seed)); torch.cuda.manual_seed_all(int(seed)) if dev.type == "cuda" else None
    src_t = torch.tensor(src_np).unsqueeze(0).float().to(dev)
    with torch.no_grad():
        mel = mel_fn(src_t)
        cond, *_ = model.length_regulator(_extract_semantic_long(torchaudio.functional.resample(src_t, sr, 16000), sem_fn), ylens=torch.LongTensor([int(mel.size(2) * float(length_adjust))]).to(dev), n_quantizers=3, f0=None)
        max_sw, pos, chunks, prev = max_ctx - mel2.size(2), 0, [], None
        while pos < cond.size(1):
            is_last = pos + max_sw >= cond.size(1); cat_c = torch.cat([pcond, cond[:, pos : pos + max_sw]], dim=1)
            with torch.autocast(device_type=dev.type, dtype=torch.float16 if bundle["fp16"] else torch.float32, enabled=bundle["fp16"]):
                vt = model.cfm.inference(cat_c, torch.LongTensor([cat_c.size(1)]).to(dev), mel2, style2, None, int(diffusion_steps), inference_cfg_rate=float(inference_cfg_rate))[:, :, mel2.size(-1) :]
            vw = voc_fn(vt.float()).squeeze()[None, :]
            if pos == 0:
                chunks.append(vw[0].cpu().numpy() if is_last else vw[0, :-ov_w].cpu().numpy())
            elif is_last:
                chunks.append(xfade(prev.cpu().numpy(), vw[0].cpu().numpy(), ov_w)); break
            else:
                chunks.append(xfade(prev.cpu().numpy(), vw[0, :-ov_w].cpu().numpy(), ov_w))
            if is_last: break
            prev = vw[0, -ov_w:]; pos += vt.size(2) - ov_f
    out_48k = _upsample_to_wav_sr(np.concatenate(chunks).astype(np.float32), sr, OUTPUT_SAMPLE_RATE)
    out_wav.parent.mkdir(parents=True, exist_ok=True); sf.write(str(out_wav), np.clip(out_48k, -1.0, 1.0), OUTPUT_SAMPLE_RATE, subtype="PCM_16")
    return {"out_wav": str(out_wav), "sample_rate": OUTPUT_SAMPLE_RATE, "duration_seconds": round(float(out_48k.size) / OUTPUT_SAMPLE_RATE, 3), "pitch_shift_st": shift_st, "anchor_f0_hz": round(float(rf["f0_med"]), 1) if rf["f0_med"] else None}


def _run_worker_loop(seed_vc_root: Path, device_arg: str) -> None:
    send = lambda o: (sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n"), sys.stdout.flush())
    import torch
    d = str(device_arg or "auto").strip().lower()
    dev_str = ("cuda:0" if torch.cuda.is_available() else ("mps" if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available() else "cpu")) if d == "auto" else ("cuda:0" if d == "cuda" else d)
    t0 = time.perf_counter(); bundle = _load_seed_vc_bundle(seed_vc_root, dev_str)
    send({"event": "ready", "pid": os.getpid(), "device": dev_str, "sample_rate": OUTPUT_SAMPLE_RATE, "load_seconds": round(time.perf_counter() - t0, 2)})
    src_dir, src_cache = Path(tempfile.mkdtemp(prefix="opl-polyglot-src-")), {}
    try:
        for line in sys.stdin:
            if not (raw := line.strip()): continue
            try: req = json.loads(raw)
            except Exception as exc: send({"event": "error", "error": f"bad_json: {exc}"}); continue
            cmd, rid = req.get("cmd"), req.get("req_id")
            if cmd == "shutdown": send({"event": "bye", "req_id": rid}); break
            if cmd == "ping": send({"event": "pong", "req_id": rid, "pid": os.getpid(), "device": dev_str}); continue
            if cmd != "convert": send({"event": "error", "req_id": rid, "error": f"unknown_cmd: {cmd}"}); continue
            t1 = time.perf_counter()
            try:
                lang, text, ref_w = str(req["lang"]), sanitize_foreign_text(req["text"]), Path(str(req["ref_audio_path"]))
                gender, fm = str(req.get("gender") or infer_anchor_gender(str(ref_w), req.get("speaker"))), bool(req.get("force_mms", False))
                ck = (normalize_lang_key(lang), gender, text, fm)
                if (si := src_cache.get(ck)) is None or not Path(si["wav_path"]).is_file():
                    sw = src_dir / f"{normalize_lang_key(lang)}_{hashlib.sha1(repr(ck).encode()).hexdigest()[:12]}.wav"
                    src_cache[ck] = si = synthesize_native_source_wav(text, lang, gender=gender, out_wav=sw, force_mms=fm, target_sr=bundle["sr"])
                res = _run_seed_vc_convert(bundle, source_wav=Path(si["wav_path"]), ref_wav=ref_w, out_wav=Path(str(req["out_wav"])), seed=int(req.get("seed", 42)), diffusion_steps=int(req.get("diffusion_steps", 25)), inference_cfg_rate=float(req.get("inference_cfg_rate", 0.7)), length_adjust=float(req.get("length_adjust", 1.0)), prealign_f0=bool(req.get("prealign_f0", False)))
                send({"event": "done", "req_id": rid, "ok": True, "source_engine": si["source_engine"], "voice": si["voice"], "edge_fallback_reason": si.get("edge_fallback_reason"), "conlang_proxy_applied": bool(si.get("conlang_proxy_applied", False)), "proxy_lang": si.get("proxy_lang"), "spoken_proxy_text": si.get("spoken_proxy_text"), "wall_seconds": round(time.perf_counter() - t1, 3), **res})
            except Exception as exc:
                import traceback
                send({"event": "done", "req_id": rid, "ok": False, "error": repr(exc), "traceback": traceback.format_exc()[-1200:]})
    finally:
        shutil.rmtree(src_dir, ignore_errors=True)
        try: del bundle; torch.cuda.empty_cache() if torch.cuda.is_available() else None
        except Exception: pass


class PolyglotSeedVCClient:
    """Lazy persistent sidecar client for `PolyglotSeedVC` with idle GPU unload and process-group teardown."""

    def __init__(self, *, runtime_root: Path | None = None, device: str = "auto", idle_unload_sec: float | None = None, call_timeout_sec: float = 90.0) -> None:
        self.runtime_root = Path(os.path.abspath(str(runtime_root or (Path.home() / "ai/breeze-tts-prod"))))
        self.venv_py, self.seed_vc_root = resolve_polyglot_paths(self.runtime_root)
        self.device, self.call_timeout_sec = device, float(call_timeout_sec)
        self.idle_unload_sec = float(idle_unload_sec if idle_unload_sec is not None else (_v4_cfg_get("polyglot_idle_unload_sec", "180").strip() or 180.0))
        self._lock, self._wd_stop = threading.Lock(), threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._last_used, self._closed, self._wd = 0.0, False, None

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._closed: raise RuntimeError("PolyglotSeedVCClient is closed")
        if self._proc is not None and self._proc.poll() is None: return self._proc
        if not is_polyglot_runtime_ready(self.runtime_root): raise PolyglotSeedVCUnavailableError(f"PolyglotSeedVC runtime missing on node (venv_py={self.venv_py}, seed_vc_root={self.seed_vc_root})")
        proc = subprocess.Popen([os.path.abspath(str(self.venv_py)), "-u", os.path.abspath(__file__), "--worker", "--seed-vc-root", str(self.seed_vc_root), "--device", str(self.device)], stdin=_V4_PIPE, stdout=_V4_PIPE, stderr=sys.stderr, text=True, bufsize=1, start_new_session=True)
        dl, ready = time.monotonic() + 180.0, False
        assert proc.stdout is not None
        while time.monotonic() < dl:
            if proc.poll() is not None: raise RuntimeError(f"PolyglotSeedVC worker exited during load (rc={proc.returncode})")
            ln = proc.stdout.readline()
            if not ln: time.sleep(0.05); continue
            if ln.strip().startswith("{"):
                try:
                    if json.loads(ln.strip()).get("event") == "ready": ready = True; break
                except ValueError: pass
        if not ready: self._kill_proc(proc); raise TimeoutError("PolyglotSeedVC worker ready timeout")
        self._proc, self._last_used = proc, time.monotonic()
        if self._wd is None and self.idle_unload_sec > 0:
            def _wd() -> None:
                while not self._wd_stop.wait(timeout=min(15.0, max(1.0, self.idle_unload_sec / 4.0))):
                    with self._lock:
                        if self._proc and self._proc.poll() is None and (time.monotonic() - self._last_used) >= self.idle_unload_sec: self._terminate_locked()
            self._wd = threading.Thread(target=_wd, daemon=True, name="polyglot-seedvc-idle-wd"); self._wd.start()
        return proc

    @staticmethod
    def _kill_proc(proc: subprocess.Popen[str], grace_sec: float = 2.0) -> None:
        if proc.poll() is not None: return
        try:
            if proc.stdin and not proc.stdin.closed: proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n"); proc.stdin.flush()
            proc.wait(timeout=grace_sec); return
        except Exception: pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try: os.killpg(os.getpgid(proc.pid), sig); proc.wait(timeout=2.0); return
            except Exception: continue

    def _terminate_locked(self) -> None:
        if self._proc is not None: self._kill_proc(self._proc); self._proc = None

    def convert_to_wav(self, *, text: str, lang: str, ref_audio_path: str, out_wav: Path, gender: str = "male", seed: int = 42, diffusion_steps: int = 25, inference_cfg_rate: float = 0.7, prealign_f0: bool = False, force_mms: bool = False) -> dict[str, Any]:
        rid = uuid.uuid4().hex[:12]
        payload = {"cmd": "convert", "req_id": rid, "lang": lang, "text": text, "ref_audio_path": os.path.abspath(str(ref_audio_path)), "out_wav": os.path.abspath(str(out_wav)), "gender": gender, "seed": int(seed), "diffusion_steps": int(diffusion_steps), "inference_cfg_rate": float(inference_cfg_rate), "prealign_f0": bool(prealign_f0), "force_mms": bool(force_mms)}
        with self._lock:
            proc = self._ensure_started_locked(); assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n"); proc.stdin.flush()
            box: list[dict[str, Any] | BaseException] = []
            def _rd() -> None:
                try:
                    while True:
                        if not (ln := proc.stdout.readline()): box.append(RuntimeError("PolyglotSeedVC worker stdout closed")); return  # type: ignore[union-attr]
                        if ln.strip().startswith("{") and (msg := json.loads(ln.strip())).get("req_id") == rid: box.append(msg); return
                except BaseException as exc: box.append(exc)
            rt = threading.Thread(target=_rd, daemon=True); rt.start(); rt.join(timeout=self.call_timeout_sec)
            if not box: self._terminate_locked(); raise TimeoutError(f"PolyglotSeedVC convert timeout after {self.call_timeout_sec}s (lang={lang})")
            if isinstance((msg := box[0]), BaseException): self._terminate_locked(); raise msg
            self._last_used = time.monotonic()
            if not msg.get("ok"): raise RuntimeError(f"PolyglotSeedVC convert failed (lang={lang}): {msg.get('error')}")
            return msg

    def synthesize_batch(self, reqs: list[dict[str, Any]], *, seed: int = 42) -> tuple[list[Any], list[dict[str, Any]]]:
        import numpy as np, soundfile as sf
        wavs, metas = [], []
        with tempfile.TemporaryDirectory(prefix="opl-polyglot-out-") as td:
            for idx, r in enumerate(reqs):
                op = Path(td) / f"seg_{idx}.wav"
                metas.append(self.convert_to_wav(text=str(r["tts_text"]), lang=str(r["lang"]), ref_audio_path=str(r["ref_audio_path"]), out_wav=op, gender=str(r.get("gender") or infer_anchor_gender(r.get("ref_audio_path"), r.get("speaker"))), seed=int(seed) + idx * 17, inference_cfg_rate=float(r.get("guidance_scale", 0.7) or 0.7)))
                w, sr = sf.read(str(op), dtype="float32")
                wavs.append(np.asarray(_upsample_to_wav_sr(w, int(sr), OUTPUT_SAMPLE_RATE) if int(sr) != OUTPUT_SAMPLE_RATE else w, dtype=np.float32).reshape(-1))
        return wavs, metas

    def unload(self) -> None:
        with self._lock: self._terminate_locked()

    def close(self) -> None:
        self._wd_stop.set()
        with self._lock: self._closed = True; self._terminate_locked()


def _run_self_test(runtime_root: Path, ref_wav: Path, device: str) -> int:
    import soundfile as sf
    cases = [("es", "El mercado antiguo abre antes del amanecer."), ("fr", "Au fond de la ruelle, les épices racontent l'histoire."), ("ja", "古い市場の路地裏には香辛料の物語が残っている。")]
    ref_np, ref_sr = sf.read(str(ref_wav), dtype="float32"); ref_f0 = _estimate_median_f0_hz(ref_np, int(ref_sr)) or 118.9
    client, ok = PolyglotSeedVCClient(runtime_root=runtime_root, device=device, idle_unload_sec=60.0), True
    try:
        with tempfile.TemporaryDirectory(prefix="opl-polyglot-selftest-") as td:
            for lang, txt in cases:
                op = Path(td) / f"edge_{lang}.wav"
                res = client.convert_to_wav(text=txt, lang=lang, ref_audio_path=str(ref_wav), out_wav=op, gender=infer_anchor_gender(str(ref_wav), anchor_f0_med=ref_f0), seed=42)
                ok = ok and (sf.info(str(op)).samplerate == OUTPUT_SAMPLE_RATE and res["duration_seconds"] >= 0.8)
    finally: client.close()
    print(f"== Self-test result: {'PASS' if ok else 'FAIL'}"); return 0 if ok else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--worker", action="store_true"); ap.add_argument("--seed-vc-root", type=Path, default=None)
    ap.add_argument("--runtime-root", type=Path, default=Path.home() / "ai/breeze-tts-prod"); ap.add_argument("--device", default="auto")
    ap.add_argument("--self-test", action="store_true"); ap.add_argument("--ref-wav", type=Path, default=None)
    args = ap.parse_args()
    if args.worker: _run_worker_loop(args.seed_vc_root or resolve_polyglot_paths(args.runtime_root)[1], args.device); return
    if args.self_test: raise SystemExit(_run_self_test(args.runtime_root, args.ref_wav or (args.runtime_root / "anchors/breeze_host_a_01_storyteller_brand.wav"), args.device))
    raise SystemExit("Specify --worker or --self-test")


if __name__ == "__main__":
    main()
