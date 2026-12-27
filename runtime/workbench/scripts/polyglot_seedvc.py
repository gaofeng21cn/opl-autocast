#!/usr/bin/env python3
"""Unified zero-degradation 30+ language companion (`PolyglotSeedVC`) for Breeze TTS 2 (`voice_engine = 3.0.0`).

Architecture (verified on WS-4090 12-language A/B benchmark):
- Mandarin / English / Cantonese (`zh`, `cmn`, `en`, `yue`) stay on `Breeze TTS 2`.
- All other 30+ languages in `chinese_prosody_lexicon.LANGUAGE_BADGE_REGISTRY` route to `PolyglotSeedVC`:
  1. Source native prosody TTS:
     - P0: `Edge-TTS >= 7.4.3` native neural voice matched to host gender (`male` / `female`).
     - P1 offline fallback: local `Meta MMS-TTS` (`facebook/mms-tts-*`, LRU-cached max 4 models) on any Edge error or `OPL_POLYGLOT_FORCE_MMS=1`.
  2. Target timbre transfer:
     - Persistent warm local `Seed-VC DiT` worker (`DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth`, `~1.5 GiB` VRAM).
     - Caches per-anchor `(S_ori, mel2, style2, f0_med)` across clips in the shard.
     - Optional gentle source F0 pre-alignment (`±3.0 st` max when `|src_f0 - anc_f0| > 2.2 st`) so high-pitched native voices (e.g. Spanish) stay within 4D continuity bounds.
     - Polyphase-upsampled to `48 kHz PCM_16` to match Breeze TTS 2 seamlessly.
- Lazy-loaded subprocess sidecar running inside `.venv-polyglot` (auto-unloaded after idle timeout so Mandarin/English waves pay 0 extra VRAM).
- Never calls `Path.resolve()` on `.venv-polyglot/bin/python` symlinks (preserves `pyvenv.cfg`).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

OUTPUT_SAMPLE_RATE: int = 48000
ANNOTATION_RE = re.compile(r"<([^<>|]+)\|([^<>|]+)>")
_LEGACY_BRACES_RE = re.compile(r"\{\s*(?:[A-Z0-9 ]+|[a-züv]+[1-5])\s*\}")
_QUOTE_WRAP_RE = re.compile(r"[《》“”‘’「」『』]")
_FEMALE_HINT_RE = re.compile(r"(?:^|[^a-z])(female|woman|girl|lady|she|her|soprano|alto)(?:[^a-z]|$)|女", re.IGNORECASE)

# Full 30+ language voice registry covering EVERY non-zh/en/yue language in `LANGUAGE_BADGE_REGISTRY`.
POLYGLOT_VOICE_MAP: dict[str, dict[str, str | None]] = {
    "ar": {"edge_male": "ar-SA-HamedNeural", "edge_female": "ar-SA-ZariyahNeural", "mms_repo": "facebook/mms-tts-ara"},
    "da": {"edge_male": "da-DK-JeppeNeural", "edge_female": "da-DK-ChristelNeural", "mms_repo": "facebook/mms-tts-dan"},
    "de": {"edge_male": "de-DE-ConradNeural", "edge_female": "de-DE-KatjaNeural", "mms_repo": "facebook/mms-tts-deu"},
    "el": {"edge_male": "el-GR-NestorasNeural", "edge_female": "el-GR-AthinaNeural", "mms_repo": "facebook/mms-tts-ell"},
    "grc": {"edge_male": "el-GR-NestorasNeural", "edge_female": "el-GR-AthinaNeural", "mms_repo": "facebook/mms-tts-ell"},
    "es": {"edge_male": "es-MX-JorgeNeural", "edge_female": "es-ES-ElviraNeural", "mms_repo": "facebook/mms-tts-spa"},
    "fa": {"edge_male": "fa-IR-FaridNeural", "edge_female": "fa-IR-DilaraNeural", "mms_repo": "facebook/mms-tts-fas"},
    "fi": {"edge_male": "fi-FI-HarriNeural", "edge_female": "fi-FI-NooraNeural", "mms_repo": "facebook/mms-tts-fin"},
    "fr": {"edge_male": "fr-FR-HenriNeural", "edge_female": "fr-FR-DeniseNeural", "mms_repo": "facebook/mms-tts-fra"},
    "he": {"edge_male": "he-IL-AvriNeural", "edge_female": "he-IL-HilaNeural", "mms_repo": "facebook/mms-tts-heb"},
    "hi": {"edge_male": "hi-IN-MadhurNeural", "edge_female": "hi-IN-SwaraNeural", "mms_repo": "facebook/mms-tts-hin"},
    "id": {"edge_male": "id-ID-ArdiNeural", "edge_female": "id-ID-GadisNeural", "mms_repo": "facebook/mms-tts-ind"},
    "it": {"edge_male": "it-IT-DiegoNeural", "edge_female": "it-IT-ElsaNeural", "mms_repo": "facebook/mms-tts-ita"},
    "ja": {"edge_male": "ja-JP-KeitaNeural", "edge_female": "ja-JP-NanamiNeural", "mms_repo": None},
    "km": {"edge_male": "km-KH-PisethNeural", "edge_female": "km-KH-SreymomNeural", "mms_repo": "facebook/mms-tts-khm"},
    "ko": {"edge_male": "ko-KR-InJoonNeural", "edge_female": "ko-KR-SunHiNeural", "mms_repo": "facebook/mms-tts-kor"},
    "la": {"edge_male": "it-IT-DiegoNeural", "edge_female": "it-IT-ElsaNeural", "mms_repo": "facebook/mms-tts-lat"},
    "lo": {"edge_male": "lo-LA-ChanthavongNeural", "edge_female": "lo-LA-KeomanyNeural", "mms_repo": "facebook/mms-tts-lao"},
    "ms": {"edge_male": "ms-MY-OsmanNeural", "edge_female": "ms-MY-YasminNeural", "mms_repo": "facebook/mms-tts-zlm"},
    "my": {"edge_male": "my-MM-ThihaNeural", "edge_female": "my-MM-NilarNeural", "mms_repo": "facebook/mms-tts-mya"},
    "nl": {"edge_male": "nl-NL-MaartenNeural", "edge_female": "nl-NL-ColetteNeural", "mms_repo": "facebook/mms-tts-nld"},
    "no": {"edge_male": "nb-NO-FinnNeural", "edge_female": "nb-NO-PernilleNeural", "mms_repo": "facebook/mms-tts-nob"},
    "nb": {"edge_male": "nb-NO-FinnNeural", "edge_female": "nb-NO-PernilleNeural", "mms_repo": "facebook/mms-tts-nob"},
    "nn": {"edge_male": "nb-NO-FinnNeural", "edge_female": "nb-NO-PernilleNeural", "mms_repo": "facebook/mms-tts-nob"},
    "pl": {"edge_male": "pl-PL-MarekNeural", "edge_female": "pl-PL-ZofiaNeural", "mms_repo": "facebook/mms-tts-pol"},
    "pt": {"edge_male": "pt-BR-AntonioNeural", "edge_female": "pt-BR-FranciscaNeural", "mms_repo": "facebook/mms-tts-por"},
    "ru": {"edge_male": "ru-RU-DmitryNeural", "edge_female": "ru-RU-SvetlanaNeural", "mms_repo": "facebook/mms-tts-rus"},
    "sa": {"edge_male": "hi-IN-MadhurNeural", "edge_female": "hi-IN-SwaraNeural", "mms_repo": "facebook/mms-tts-san"},
    "sv": {"edge_male": "sv-SE-MattiasNeural", "edge_female": "sv-SE-SofieNeural", "mms_repo": "facebook/mms-tts-swe"},
    "sw": {"edge_male": "sw-KE-RafikiNeural", "edge_female": "sw-KE-ZuriNeural", "mms_repo": "facebook/mms-tts-swh"},
    "th": {"edge_male": "th-TH-NiwatNeural", "edge_female": "th-TH-PremwadeeNeural", "mms_repo": "facebook/mms-tts-tha"},
    "tl": {"edge_male": "fil-PH-AngeloNeural", "edge_female": "fil-PH-BlessicaNeural", "mms_repo": "facebook/mms-tts-tgl"},
    "fil": {"edge_male": "fil-PH-AngeloNeural", "edge_female": "fil-PH-BlessicaNeural", "mms_repo": "facebook/mms-tts-tgl"},
    "tr": {"edge_male": "tr-TR-AhmetNeural", "edge_female": "tr-TR-EmelNeural", "mms_repo": "facebook/mms-tts-tur"},
    "vi": {"edge_male": "vi-VN-NamMinhNeural", "edge_female": "vi-VN-HoaiMyNeural", "mms_repo": "facebook/mms-tts-vie"},
}

_BREEZE_NATIVE_PRIMS: frozenset[str] = frozenset({"zh", "cmn", "yue", "cantonese", "en"})
_MMS_CACHE: OrderedDict[str, tuple[Any, Any]] = OrderedDict()
_MMS_CACHE_MAX = 4


class PolyglotSeedVCUnavailableError(RuntimeError):
    """Raised when a polyglot foreign segment arrives on a node missing `.venv-polyglot` or `seed-vc`."""


def normalize_lang_key(lang: str | None) -> str:
    raw = str(lang or "zh").strip().lower().replace("_", "-")
    if not raw:
        return "zh"
    if raw == "zh-yue":
        return "yue"
    return raw.split("-", 1)[0]


def is_polyglot_seedvc_lang(lang: str | None) -> bool:
    """Return True when `lang` should route through `PolyglotSeedVC` instead of Breeze TTS 2 (`zh`/`en`/`yue`)."""
    raw = str(lang or "zh").strip().lower().replace("_", "-")
    if not raw or raw == "zh-yue":
        return False
    prim = raw.split("-", 1)[0]
    return prim not in _BREEZE_NATIVE_PRIMS


def get_polyglot_voice_entry(lang: str | None) -> dict[str, str | None]:
    raw = str(lang or "").strip().lower().replace("_", "-")
    prim = normalize_lang_key(raw)
    entry = POLYGLOT_VOICE_MAP.get(raw) or POLYGLOT_VOICE_MAP.get(prim)
    if entry is None:
        raise ValueError(f"Unsupported polyglot language code for PolyglotSeedVC: {lang!r}")
    return dict(entry)


def sanitize_foreign_text(text: str | None) -> str:
    """Strip legacy `<word|phones>` / `{...}` markup and quote wrappers WITHOUT Chinese punctuation rules."""
    out = str(text or "")
    if not out:
        return ""
    out = ANNOTATION_RE.sub(lambda m: m.group(1), out)
    out = _LEGACY_BRACES_RE.sub("", out)
    out = _QUOTE_WRAP_RE.sub("", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def infer_anchor_gender(
    ref_audio_path: str | None = "",
    speaker: str | None = "",
    anchor_f0_med: float | None = None,
) -> str:
    if _FEMALE_HINT_RE.search(str(ref_audio_path or "")) or _FEMALE_HINT_RE.search(str(speaker or "")):
        return "female"
    if anchor_f0_med is not None and float(anchor_f0_med) >= 165.0:
        return "female"
    return "male"


def resolve_polyglot_paths(runtime_root: Path | None = None) -> tuple[Path, Path]:
    """Resolve `.venv-polyglot/bin/python` (via `os.path.abspath`, never `.resolve()`) and `seed-vc` root."""
    rt = Path(os.path.abspath(str(runtime_root or (Path.home() / "ai/breeze-tts-prod"))))
    env_py = os.environ.get("OPL_POLYGLOT_PYTHON", "").strip()
    env_sv = os.environ.get("OPL_SEED_VC_ROOT", "").strip()
    venv_py = Path(os.path.abspath(env_py)) if env_py else Path(os.path.abspath(str(rt / ".venv-polyglot" / "bin" / "python")))
    seed_vc_root = Path(os.path.abspath(env_sv)) if env_sv else Path(os.path.abspath(str(rt / "seed-vc")))
    return venv_py, seed_vc_root


def is_polyglot_runtime_ready(runtime_root: Path | None = None) -> bool:
    venv_py, seed_vc_root = resolve_polyglot_paths(runtime_root)
    return venv_py.is_file() and os.access(str(venv_py), os.X_OK) and (seed_vc_root / "inference.py").is_file()


def _upsample_to_wav_sr(audio: Any, src_sr: int, dst_sr: int) -> Any:
    import numpy as np

    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if src_sr == dst_sr or arr.size == 0:
        return arr
    from math import gcd
    from scipy.signal import resample_poly

    g = gcd(int(dst_sr), int(src_sr))
    up, down = int(dst_sr) // g, int(src_sr) // g
    return resample_poly(arr, up, down).astype(np.float32)


def _resolve_ffmpeg() -> str:
    import shutil

    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg", str(Path.home() / ".local" / "bin" / "ffmpeg")):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return "ffmpeg"


def _decode_mp3_to_wav(mp3_path: Path, wav_path: Path, target_sr: int = 22050) -> None:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        _resolve_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(mp3_path),
        "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16",
        str(wav_path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
    if res.returncode != 0 or not wav_path.is_file():
        err = res.stderr.decode("utf-8", errors="replace")[-300:]
        raise RuntimeError(f"ffmpeg decode failed ({res.returncode}): {err}")


async def _edge_save_mp3_async(text: str, voice: str, out_mp3: Path, timeout_sec: float = 20.0) -> None:
    import edge_tts  # type: ignore

    comm = edge_tts.Communicate(text=text, voice=voice)
    await asyncio.wait_for(comm.save(str(out_mp3)), timeout=timeout_sec)


def _edge_synthesize_to_wav(text: str, voice: str, out_wav: Path, *, target_sr: int = 22050, timeout_sec: float = 20.0) -> None:
    last_exc: Exception | None = None
    for attempt in range(2):
        mp3_tmp = out_wav.with_suffix(f".edge_{attempt}_{os.getpid()}.mp3")
        try:
            asyncio.run(_edge_save_mp3_async(text, voice, mp3_tmp, timeout_sec=timeout_sec))
            if not mp3_tmp.is_file() or mp3_tmp.stat().st_size < 128:
                raise RuntimeError("edge_tts emitted empty audio")
            _decode_mp3_to_wav(mp3_tmp, out_wav, target_sr=target_sr)
            return
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.5 + random.uniform(0.0, 0.25))
        finally:
            try:
                mp3_tmp.unlink(missing_ok=True)
            except OSError:
                pass
    raise RuntimeError(f"edge_tts failed for voice={voice}: {last_exc!r}")


def _mms_synthesize_to_wav(text: str, mms_repo: str, out_wav: Path, *, target_sr: int = 22050) -> None:
    import numpy as np
    import soundfile as sf
    import torch
    from transformers import AutoTokenizer, VitsModel

    if mms_repo in _MMS_CACHE:
        _MMS_CACHE.move_to_end(mms_repo)
        tokenizer, model = _MMS_CACHE[mms_repo]
    else:
        tokenizer = AutoTokenizer.from_pretrained(mms_repo)
        model = VitsModel.from_pretrained(mms_repo)
        model.eval()
        _MMS_CACHE[mms_repo] = (tokenizer, model)
        while len(_MMS_CACHE) > _MMS_CACHE_MAX:
            _MMS_CACHE.popitem(last=False)

    inputs = tokenizer(text, return_tensors="pt")
    with torch.no_grad():
        waveform = model(**inputs).waveform[0].cpu().numpy().astype(np.float32)
    src_sr = int(getattr(model.config, "sampling_rate", 16000) or 16000)
    wav_rs = _upsample_to_wav_sr(waveform, src_sr, target_sr)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), np.clip(wav_rs, -1.0, 1.0), target_sr, subtype="PCM_16")


def synthesize_native_source_wav(
    text: str,
    lang: str,
    *,
    gender: str = "male",
    out_wav: Path,
    force_mms: bool | None = None,
    target_sr: int = 22050,
    edge_timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Synthesize native-pronunciation source WAV (`edge_tts` P0 -> `mms_tts` offline fallback)."""
    clean_text = sanitize_foreign_text(text)
    if not clean_text:
        raise ValueError("empty foreign text after sanitization")
    entry = get_polyglot_voice_entry(lang)
    voice_key = "edge_female" if str(gender).lower() == "female" else "edge_male"
    edge_voice = entry.get(voice_key) or entry.get("edge_male")
    mms_repo = entry.get("mms_repo")
    use_mms_only = (
        bool(force_mms)
        if force_mms is not None
        else (os.environ.get("OPL_POLYGLOT_FORCE_MMS", "0").strip().lower() in ("1", "true", "yes", "on"))
    )

    edge_err: str | None = None
    if not use_mms_only and edge_voice:
        try:
            _edge_synthesize_to_wav(clean_text, str(edge_voice), out_wav, target_sr=target_sr, timeout_sec=edge_timeout_sec)
            return {"wav_path": str(out_wav), "source_engine": "edge_tts", "voice": str(edge_voice)}
        except Exception as exc:
            edge_err = repr(exc)

    if mms_repo:
        _mms_synthesize_to_wav(clean_text, str(mms_repo), out_wav, target_sr=target_sr)
        out: dict[str, Any] = {"wav_path": str(out_wav), "source_engine": "mms_tts", "voice": str(mms_repo)}
        if edge_err:
            out["edge_fallback_reason"] = edge_err
        return out

    raise RuntimeError(
        f"Native source TTS failed for lang={lang!r} (no MMS fallback available); edge_error={edge_err}"
    )


def _estimate_median_f0_hz(wav: Any, sr: int) -> float | None:
    import numpy as np

    arr = np.asarray(wav, dtype=np.float64).reshape(-1)
    if arr.size < int(sr * 0.25):
        return None
    win = max(64, int(round(0.040 * sr)))
    hop = max(16, int(round(0.010 * sr)))
    if arr.size < win * 2:
        return None
    min_lag = max(8, int(sr / 480.0))
    max_lag = min(win - 2, int(sr / 75.0))
    if max_lag <= min_lag + 2:
        return None
    n_frames = (arr.size - win) // hop + 1
    frames = np.lib.stride_tricks.as_strided(arr, shape=(n_frames, win), strides=(arr.strides[0] * hop, arr.strides[0]))
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if rms.size == 0 or float(np.max(rms)) < 1e-4:
        return None
    active = frames[rms >= max(0.010, float(np.percentile(rms, 85)) * 0.22)]
    if active.shape[0] < 5:
        return None
    centered = active - np.mean(active, axis=1, keepdims=True)
    n_fft = 1 << (2 * win - 1).bit_length()
    spec = np.fft.rfft(centered, n=n_fft, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=n_fft, axis=1)[:, :win]
    ac0 = ac[:, 0]
    ok = ac0 > 1e-9
    if not np.any(ok):
        return None
    sub = ac[ok, min_lag : max_lag + 1] / ac0[ok][:, None]
    pk_i = np.argmax(sub, axis=1)
    pk_v = sub[np.arange(sub.shape[0]), pk_i]
    good = pk_v >= 0.45
    if not np.any(good):
        return None
    f0s = float(sr) / np.maximum(1.0, (min_lag + pk_i[good]).astype(np.float64))
    f0s = f0s[(f0s >= 75.0) & (f0s <= 480.0)]
    if f0s.size < 5:
        return None
    return float(np.median(f0s))


def _maybe_prealign_source_f0(
    source_audio: Any,
    sr: int,
    anchor_f0_med: float | None,
    *,
    trigger_st: float = 2.2,
    max_shift_st: float = 3.0,
) -> tuple[Any, float]:
    """Gently pitch-shift source audio toward anchor median F0 when native speaker sits too far away."""
    import numpy as np

    arr = np.asarray(source_audio, dtype=np.float32).reshape(-1)
    if not anchor_f0_med or anchor_f0_med <= 0 or arr.size < int(sr * 0.25):
        return arr, 0.0
    src_f0 = _estimate_median_f0_hz(arr, sr)
    if not src_f0 or src_f0 <= 0:
        return arr, 0.0
    diff_st = 12.0 * math.log2(float(anchor_f0_med) / float(src_f0))
    if abs(diff_st) <= trigger_st:
        return arr, 0.0
    # Pull gently to within 0.5 st of anchor, clamped at ±max_shift_st to preserve natural formants
    target_shift = diff_st - math.copysign(0.5, diff_st)
    shift = max(-max_shift_st, min(max_shift_st, target_shift))
    if abs(shift) < 0.25:
        return arr, 0.0
    import librosa

    shifted = librosa.effects.pitch_shift(arr, sr=sr, n_steps=float(shift))
    return np.asarray(shifted, dtype=np.float32).reshape(-1), round(float(shift), 3)


def _load_seed_vc_bundle(seed_vc_root: Path, device_str: str) -> dict[str, Any]:
    sv_abs = os.path.abspath(str(seed_vc_root))
    os.environ["HF_HUB_CACHE"] = os.path.join(sv_abs, "checkpoints", "hf_cache")
    if sv_abs not in sys.path:
        sys.path.insert(0, sv_abs)
    prev_cwd = os.getcwd()
    try:
        os.chdir(sv_abs)
        import torch
        import inference as sv_inf  # type: ignore

        dev = torch.device(device_str)
        sv_inf.device = dev
        use_fp16 = dev.type == "cuda"
        ns = argparse.Namespace(
            f0_condition=False,
            checkpoint=None,
            config=None,
            fp16=use_fp16,
        )
        model, semantic_fn, _f0_fn, vocoder_fn, campplus_model, to_mel, mel_fn_args = sv_inf.load_models(ns)
        return {
            "sv_inf": sv_inf,
            "model": model,
            "semantic_fn": semantic_fn,
            "vocoder_fn": vocoder_fn,
            "campplus_model": campplus_model,
            "to_mel": to_mel,
            "mel_fn_args": mel_fn_args,
            "sr": int(mel_fn_args["sampling_rate"]),
            "device": dev,
            "fp16": use_fp16,
            "ref_cache": {},
        }
    finally:
        os.chdir(prev_cwd)


def _extract_semantic_long(waves_16k: Any, semantic_fn: Any) -> Any:
    import torch

    if waves_16k.size(-1) <= 16000 * 30:
        return semantic_fn(waves_16k)
    overlapping_time = 5
    s_list = []
    buffer = None
    traversed = 0
    while traversed < waves_16k.size(-1):
        if buffer is None:
            chunk = waves_16k[:, traversed : traversed + 16000 * 30]
        else:
            chunk = torch.cat(
                [buffer, waves_16k[:, traversed : traversed + 16000 * (30 - overlapping_time)]],
                dim=-1,
            )
        s_chunk = semantic_fn(chunk)
        s_list.append(s_chunk if traversed == 0 else s_chunk[:, 50 * overlapping_time :])
        buffer = chunk[:, -16000 * overlapping_time :]
        traversed += 30 * 16000 if traversed == 0 else chunk.size(-1) - 16000 * overlapping_time
    return torch.cat(s_list, dim=1)


def _run_seed_vc_convert(
    bundle: dict[str, Any],
    *,
    source_wav: Path,
    ref_wav: Path,
    out_wav: Path,
    seed: int = 42,
    diffusion_steps: int = 25,
    inference_cfg_rate: float = 0.7,
    length_adjust: float = 1.0,
    prealign_f0: bool = False,
) -> dict[str, Any]:
    import librosa
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    dev = bundle["device"]
    sr = bundle["sr"]
    model = bundle["model"]
    semantic_fn = bundle["semantic_fn"]
    vocoder_fn = bundle["vocoder_fn"]
    campplus_model = bundle["campplus_model"]
    mel_fn = bundle["to_mel"]
    crossfade = bundle["sv_inf"].crossfade
    hop_length = 256
    max_context_window = sr // hop_length * 30
    overlap_frame_len = 16
    overlap_wave_len = overlap_frame_len * hop_length

    ref_key = os.path.abspath(str(ref_wav))
    ref_cache = bundle["ref_cache"]
    if ref_key not in ref_cache:
        ref_np, _ = librosa.load(ref_key, sr=sr)
        ref_f0 = _estimate_median_f0_hz(ref_np, sr)
        ref_t = torch.tensor(ref_np[: sr * 25]).unsqueeze(0).float().to(dev)
        ori_16k = torchaudio.functional.resample(ref_t, sr, 16000)
        s_ori = semantic_fn(ori_16k)
        mel2 = mel_fn(ref_t)
        target2_lengths = torch.LongTensor([mel2.size(2)]).to(dev)
        feat2 = torchaudio.compliance.kaldi.fbank(ori_16k, num_mel_bins=80, dither=0, sample_frequency=16000)
        feat2 = feat2 - feat2.mean(dim=0, keepdim=True)
        style2 = campplus_model(feat2.unsqueeze(0))
        prompt_cond, _, _, _, _ = model.length_regulator(s_ori, ylens=target2_lengths, n_quantizers=3, f0=None)
        ref_cache[ref_key] = {
            "mel2": mel2,
            "style2": style2,
            "prompt_cond": prompt_cond,
            "f0_med": ref_f0,
        }
    ref_feat = ref_cache[ref_key]
    mel2 = ref_feat["mel2"]
    style2 = ref_feat["style2"]
    prompt_cond = ref_feat["prompt_cond"]

    src_np, _ = librosa.load(str(source_wav), sr=sr)
    pitch_shift_st = 0.0
    if prealign_f0:
        src_np, pitch_shift_st = _maybe_prealign_source_f0(src_np, sr, ref_feat["f0_med"])

    torch.manual_seed(int(seed))
    if dev.type == "cuda":
        torch.cuda.manual_seed_all(int(seed))

    source_t = torch.tensor(src_np).unsqueeze(0).float().to(dev)
    conv_16k = torchaudio.functional.resample(source_t, sr, 16000)
    with torch.no_grad():
        s_alt = _extract_semantic_long(conv_16k, semantic_fn)
        mel = mel_fn(source_t)
        target_lengths = torch.LongTensor([int(mel.size(2) * float(length_adjust))]).to(dev)
        cond, _, _, _, _ = model.length_regulator(s_alt, ylens=target_lengths, n_quantizers=3, f0=None)

        max_source_window = max_context_window - mel2.size(2)
        processed = 0
        chunks: list[np.ndarray] = []
        prev_chunk = None
        while processed < cond.size(1):
            chunk_cond = cond[:, processed : processed + max_source_window]
            is_last = processed + max_source_window >= cond.size(1)
            cat_cond = torch.cat([prompt_cond, chunk_cond], dim=1)
            ac_dtype = torch.float16 if bundle["fp16"] else torch.float32
            with torch.autocast(device_type=dev.type, dtype=ac_dtype, enabled=bundle["fp16"]):
                vc_target = model.cfm.inference(
                    cat_cond,
                    torch.LongTensor([cat_cond.size(1)]).to(dev),
                    mel2,
                    style2,
                    None,
                    int(diffusion_steps),
                    inference_cfg_rate=float(inference_cfg_rate),
                )
                vc_target = vc_target[:, :, mel2.size(-1) :]
            vc_wave = vocoder_fn(vc_target.float()).squeeze()[None, :]
            if processed == 0:
                if is_last:
                    chunks.append(vc_wave[0].cpu().numpy())
                    break
                chunks.append(vc_wave[0, :-overlap_wave_len].cpu().numpy())
                prev_chunk = vc_wave[0, -overlap_wave_len:]
                processed += vc_target.size(2) - overlap_frame_len
            elif is_last:
                assert prev_chunk is not None
                chunks.append(crossfade(prev_chunk.cpu().numpy(), vc_wave[0].cpu().numpy(), overlap_wave_len))
                break
            else:
                assert prev_chunk is not None
                chunks.append(crossfade(prev_chunk.cpu().numpy(), vc_wave[0, :-overlap_wave_len].cpu().numpy(), overlap_wave_len))
                prev_chunk = vc_wave[0, -overlap_wave_len:]
                processed += vc_target.size(2) - overlap_frame_len

    out_sr_native = np.concatenate(chunks).astype(np.float32)
    out_48k = _upsample_to_wav_sr(out_sr_native, sr, OUTPUT_SAMPLE_RATE)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), np.clip(out_48k, -1.0, 1.0), OUTPUT_SAMPLE_RATE, subtype="PCM_16")
    return {
        "out_wav": str(out_wav),
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "duration_seconds": round(float(out_48k.size) / float(OUTPUT_SAMPLE_RATE), 3),
        "pitch_shift_st": pitch_shift_st,
        "anchor_f0_hz": round(float(ref_feat["f0_med"]), 1) if ref_feat["f0_med"] else None,
    }


def _run_worker_loop(seed_vc_root: Path, device_arg: str) -> None:
    def send(obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    import torch

    dev_str = str(device_arg or "auto").strip().lower()
    if dev_str == "auto":
        if torch.cuda.is_available():
            dev_str = "cuda:0"
        elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            dev_str = "mps"
        else:
            dev_str = "cpu"
    elif dev_str == "cuda":
        dev_str = "cuda:0"

    t0 = time.perf_counter()
    bundle = _load_seed_vc_bundle(seed_vc_root, dev_str)
    send({
        "event": "ready",
        "pid": os.getpid(),
        "device": dev_str,
        "sample_rate": OUTPUT_SAMPLE_RATE,
        "load_seconds": round(time.perf_counter() - t0, 2),
    })

    src_cache_dir = Path(tempfile.mkdtemp(prefix="opl-polyglot-src-"))
    src_cache: dict[tuple[str, str, str, bool], dict[str, Any]] = {}
    try:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except Exception as exc:
                send({"event": "error", "error": f"bad_json: {exc}"})
                continue
            cmd = req.get("cmd")
            req_id = req.get("req_id")
            if cmd == "shutdown":
                send({"event": "bye", "req_id": req_id})
                break
            if cmd == "ping":
                send({"event": "pong", "req_id": req_id, "pid": os.getpid(), "device": dev_str})
                continue
            if cmd == "convert":
                t1 = time.perf_counter()
                try:
                    lang = str(req["lang"])
                    text = sanitize_foreign_text(req["text"])
                    ref_wav = Path(str(req["ref_audio_path"]))
                    out_wav = Path(str(req["out_wav"]))
                    gender = str(req.get("gender") or infer_anchor_gender(str(ref_wav), req.get("speaker")))
                    force_mms = bool(req.get("force_mms", False))
                    ckey = (normalize_lang_key(lang), gender, text, force_mms)
                    src_info = src_cache.get(ckey)
                    if src_info is None or not Path(src_info["wav_path"]).is_file():
                        h = hashlib.sha1(repr(ckey).encode("utf-8")).hexdigest()[:12]
                        src_wav = src_cache_dir / f"{normalize_lang_key(lang)}_{h}.wav"
                        src_info = synthesize_native_source_wav(
                            text,
                            lang,
                            gender=gender,
                            out_wav=src_wav,
                            force_mms=force_mms,
                            target_sr=bundle["sr"],
                        )
                        src_cache[ckey] = src_info
                    res = _run_seed_vc_convert(
                        bundle,
                        source_wav=Path(src_info["wav_path"]),
                        ref_wav=ref_wav,
                        out_wav=out_wav,
                        seed=int(req.get("seed", 42)),
                        diffusion_steps=int(req.get("diffusion_steps", 25)),
                        inference_cfg_rate=float(req.get("inference_cfg_rate", 0.7)),
                        length_adjust=float(req.get("length_adjust", 1.0)),
                        prealign_f0=bool(req.get("prealign_f0", False)),
                    )
                    send({
                        "event": "done",
                        "req_id": req_id,
                        "ok": True,
                        "source_engine": src_info["source_engine"],
                        "voice": src_info["voice"],
                        "edge_fallback_reason": src_info.get("edge_fallback_reason"),
                        "wall_seconds": round(time.perf_counter() - t1, 3),
                        **res,
                    })
                except Exception as exc:
                    import traceback

                    send({
                        "event": "done",
                        "req_id": req_id,
                        "ok": False,
                        "error": repr(exc),
                        "traceback": traceback.format_exc()[-1200:],
                    })
            else:
                send({"event": "error", "req_id": req_id, "error": f"unknown_cmd: {cmd}"})
    finally:
        import shutil

        shutil.rmtree(src_cache_dir, ignore_errors=True)
        try:
            del bundle
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


class PolyglotSeedVCClient:
    """Lazy persistent sidecar client for `PolyglotSeedVC` with idle GPU unload and process-group teardown."""

    def __init__(
        self,
        *,
        runtime_root: Path | None = None,
        device: str = "auto",
        idle_unload_sec: float | None = None,
        call_timeout_sec: float = 90.0,
    ) -> None:
        self.runtime_root = Path(os.path.abspath(str(runtime_root or (Path.home() / "ai/breeze-tts-prod"))))
        self.venv_py, self.seed_vc_root = resolve_polyglot_paths(self.runtime_root)
        self.device = device
        env_idle = os.environ.get("OPL_POLYGLOT_IDLE_UNLOAD_SEC", "180").strip()
        self.idle_unload_sec = float(idle_unload_sec if idle_unload_sec is not None else (env_idle or 180.0))
        self.call_timeout_sec = float(call_timeout_sec)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._last_used = 0.0
        self._closed = False
        self._wd_stop = threading.Event()
        self._wd: threading.Thread | None = None

    def _start_watchdog_locked(self) -> None:
        if self._wd is not None or self.idle_unload_sec <= 0:
            return

        def _loop() -> None:
            while not self._wd_stop.wait(timeout=min(15.0, max(1.0, self.idle_unload_sec / 4.0))):
                with self._lock:
                    if self._proc is None or self._proc.poll() is not None:
                        continue
                    if (time.monotonic() - self._last_used) >= self.idle_unload_sec:
                        self._terminate_locked()

        self._wd = threading.Thread(target=_loop, daemon=True, name="polyglot-seedvc-idle-wd")
        self._wd.start()

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._closed:
            raise RuntimeError("PolyglotSeedVCClient is closed")
        if os.environ.get("OPL_POLYGLOT_AUDITION_MODE", "0").strip().lower() not in ("1", "true", "yes", "on"):
            raise RuntimeError(
                "PolyglotSeedVC (Edge-TTS + Seed-VC) production rollout is paused pending human-ear "
                "multilingual A/B audition. Set OPL_POLYGLOT_AUDITION_MODE=1 for controlled audition runs."
            )
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if not is_polyglot_runtime_ready(self.runtime_root):
            raise PolyglotSeedVCUnavailableError(
                f"PolyglotSeedVC runtime missing on node (venv_py={self.venv_py}, seed_vc_root={self.seed_vc_root})"
            )
        script_path = os.path.abspath(__file__)
        cmd = [
            os.path.abspath(str(self.venv_py)),
            "-u",
            script_path,
            "--worker",
            "--seed-vc-root", str(self.seed_vc_root),
            "--device", str(self.device),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        deadline = time.monotonic() + 180.0
        assert proc.stdout is not None
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"PolyglotSeedVC worker exited during load (rc={proc.returncode})")
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.05)
                continue
            raw = line.strip()
            if not raw.startswith("{"):
                continue
            try:
                evt = json.loads(raw)
            except ValueError:
                continue
            if evt.get("event") == "ready":
                ready = True
                break
        if not ready:
            self._kill_proc(proc)
            raise TimeoutError("PolyglotSeedVC worker ready timeout")
        self._proc = proc
        self._last_used = time.monotonic()
        self._start_watchdog_locked()
        return proc

    @staticmethod
    def _kill_proc(proc: subprocess.Popen[str], grace_sec: float = 2.0) -> None:
        if proc.poll() is not None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                proc.stdin.flush()
            proc.wait(timeout=grace_sec)
            return
        except Exception:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(proc.pid), sig)
                proc.wait(timeout=2.0)
                return
            except Exception:
                continue

    def _terminate_locked(self) -> None:
        if self._proc is not None:
            self._kill_proc(self._proc)
            self._proc = None

    def convert_to_wav(
        self,
        *,
        text: str,
        lang: str,
        ref_audio_path: str,
        out_wav: Path,
        gender: str = "male",
        seed: int = 42,
        diffusion_steps: int = 25,
        inference_cfg_rate: float = 0.7,
        prealign_f0: bool = False,
        force_mms: bool = False,
    ) -> dict[str, Any]:
        req_id = uuid.uuid4().hex[:12]
        payload = {
            "cmd": "convert",
            "req_id": req_id,
            "lang": lang,
            "text": text,
            "ref_audio_path": os.path.abspath(str(ref_audio_path)),
            "out_wav": os.path.abspath(str(out_wav)),
            "gender": gender,
            "seed": int(seed),
            "diffusion_steps": int(diffusion_steps),
            "inference_cfg_rate": float(inference_cfg_rate),
            "prealign_f0": bool(prealign_f0),
            "force_mms": bool(force_mms),
        }
        with self._lock:
            proc = self._ensure_started_locked()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            # Read with wall-clock deadline via thread so stdout blocking cannot hang past SE-R1 deadline
            result_box: list[dict[str, Any] | BaseException] = []

            def _reader() -> None:
                try:
                    while True:
                        ln = proc.stdout.readline()  # type: ignore[union-attr]
                        if not ln:
                            result_box.append(RuntimeError("PolyglotSeedVC worker stdout closed"))
                            return
                        s = ln.strip()
                        if not s.startswith("{"):
                            continue
                        msg = json.loads(s)
                        if msg.get("req_id") == req_id:
                            result_box.append(msg)
                            return
                except BaseException as exc:
                    result_box.append(exc)

            rt = threading.Thread(target=_reader, daemon=True)
            rt.start()
            rt.join(timeout=self.call_timeout_sec)
            if not result_box:
                self._terminate_locked()
                raise TimeoutError(f"PolyglotSeedVC convert timeout after {self.call_timeout_sec}s (lang={lang})")
            msg = result_box[0]
            if isinstance(msg, BaseException):
                self._terminate_locked()
                raise msg
            self._last_used = time.monotonic()
            if not msg.get("ok"):
                raise RuntimeError(f"PolyglotSeedVC convert failed (lang={lang}): {msg.get('error')}")
            return msg

    def synthesize_batch(
        self,
        reqs: list[dict[str, Any]],
        *,
        seed: int = 42,
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        """Generate 48 kHz float32 waveforms matching `tts_worker.py` batch interface."""
        import numpy as np
        import soundfile as sf

        wavs: list[np.ndarray] = []
        metas: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="opl-polyglot-out-") as td:
            for idx, r in enumerate(reqs):
                out_p = Path(td) / f"seg_{idx}.wav"
                meta = self.convert_to_wav(
                    text=str(r["tts_text"]),
                    lang=str(r["lang"]),
                    ref_audio_path=str(r["ref_audio_path"]),
                    out_wav=out_p,
                    gender=str(r.get("gender") or infer_anchor_gender(r.get("ref_audio_path"), r.get("speaker"))),
                    seed=int(seed) + idx * 17,
                    inference_cfg_rate=float(r.get("guidance_scale", 0.7) or 0.7),
                )
                wav, sr = sf.read(str(out_p), dtype="float32")
                if int(sr) != OUTPUT_SAMPLE_RATE:
                    wav = _upsample_to_wav_sr(wav, int(sr), OUTPUT_SAMPLE_RATE)
                wavs.append(np.asarray(wav, dtype=np.float32).reshape(-1))
                metas.append(meta)
        return wavs, metas

    def unload(self) -> None:
        with self._lock:
            self._terminate_locked()

    def close(self) -> None:
        self._wd_stop.set()
        with self._lock:
            self._closed = True
            self._terminate_locked()


def _run_self_test(runtime_root: Path, ref_wav: Path, device: str) -> int:
    import numpy as np
    import soundfile as sf

    cases = [
        ("es", "El mercado antiguo abre antes del amanecer y huele a pan recién horneado."),
        ("fr", "Au fond de la ruelle, les épices racontent trois siècles de voyages maritimes."),
        ("de", "Auf dem alten Marktplatz mischen sich Gewürze, Dialekte und Geschichte."),
        ("ar", "في سوق التوابل القديم، تحكي كل رائحة قصة رحلة بحرية طويلة."),
        ("th", "ในตลาดเครื่องเทศเก่าแก่ ทุกกลิ่นล้วนเล่าเรื่องราวการเดินทางข้ามทะเล"),
        ("ja", "古い市場の路地裏には、何世紀もの海を渡った香辛料の物語が残っている。"),
    ]
    mms_cases = [
        ("th", "ในตลาดเครื่องเทศเก่าแก่ ทุกกลิ่นล้วนเล่าเรื่องราวการเดินทางข้ามทะเล"),
        ("id", "Di pasar rempah kuno, setiap aroma menyimpan kisah pelayaran panjang."),
    ]
    ref_np, ref_sr = sf.read(str(ref_wav), dtype="float32")
    ref_f0 = _estimate_median_f0_hz(ref_np, int(ref_sr)) or 118.9
    print(f"== Self-test ref={ref_wav.name} sr={ref_sr} f0_med={ref_f0:.1f}Hz")

    client = PolyglotSeedVCClient(runtime_root=runtime_root, device=device, idle_unload_sec=60.0)
    ok_all = True
    try:
        with tempfile.TemporaryDirectory(prefix="opl-polyglot-selftest-") as td:
            # First call warms up the persistent worker
            for lang, txt in cases:
                out_p = Path(td) / f"edge_{lang}.wav"
                res = client.convert_to_wav(
                    text=txt,
                    lang=lang,
                    ref_audio_path=str(ref_wav),
                    out_wav=out_p,
                    gender=infer_anchor_gender(str(ref_wav), anchor_f0_med=ref_f0),
                    seed=42,
                )
                wav, sr = sf.read(str(out_p), dtype="float32")
                f0 = _estimate_median_f0_hz(wav, int(sr))
                diff_st = (12.0 * math.log2(f0 / ref_f0)) if (f0 and ref_f0) else None
                rms_db = 20.0 * math.log10(max(1e-6, float(np.sqrt(np.mean(wav * wav)))))
                print(
                    f"  [EDGE] lang={lang} engine={res['source_engine']} sr={sr} dur={res['duration_seconds']}s "
                    f"wall={res['wall_seconds']}s shift={res['pitch_shift_st']:+.2f}st "
                    f"f0={f0:.1f}Hz diff={diff_st:+.2f}st rms={rms_db:.1f}dB"
                    if f0 is not None and diff_st is not None
                    else f"  [EDGE] lang={lang} sr={sr} dur={res['duration_seconds']}s wall={res['wall_seconds']}s f0=None"
                )
                if sr != OUTPUT_SAMPLE_RATE or res["duration_seconds"] < 0.8:
                    ok_all = False

            for lang, txt in mms_cases:
                out_p = Path(td) / f"mms_{lang}.wav"
                res = client.convert_to_wav(
                    text=txt,
                    lang=lang,
                    ref_audio_path=str(ref_wav),
                    out_wav=out_p,
                    gender=infer_anchor_gender(str(ref_wav), anchor_f0_med=ref_f0),
                    seed=42,
                    force_mms=True,
                )
                wav, sr = sf.read(str(out_p), dtype="float32")
                f0 = _estimate_median_f0_hz(wav, int(sr))
                diff_st = (12.0 * math.log2(f0 / ref_f0)) if (f0 and ref_f0) else 0.0
                print(
                    f"  [MMS ] lang={lang} engine={res['source_engine']} sr={sr} dur={res['duration_seconds']}s "
                    f"wall={res['wall_seconds']}s shift={res['pitch_shift_st']:+.2f}st "
                    f"f0={f0 or 0:.1f}Hz diff={diff_st:+.2f}st"
                )
                if sr != OUTPUT_SAMPLE_RATE or res["source_engine"] != "mms_tts":
                    ok_all = False
    finally:
        client.close()
    print(f"== Self-test result: {'PASS' if ok_all else 'FAIL'}")
    return 0 if ok_all else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--worker", action="store_true", help="Run persistent Seed-VC JSONL worker loop")
    ap.add_argument("--seed-vc-root", type=Path, default=None)
    ap.add_argument("--runtime-root", type=Path, default=Path.home() / "ai/breeze-tts-prod")
    ap.add_argument("--device", type=str, default="auto")
    ap.add_argument("--self-test", action="store_true", help="Run warm 6-lang Edge + 2-lang MMS self-test")
    ap.add_argument("--ref-wav", type=Path, default=None)
    args = ap.parse_args()

    if args.worker:
        sv_root = args.seed_vc_root or resolve_polyglot_paths(args.runtime_root)[1]
        _run_worker_loop(sv_root, args.device)
        return
    if args.self_test:
        ref_p = args.ref_wav or (args.runtime_root / "anchors" / "breeze_ta_01_storyteller_clean.wav")
        raise SystemExit(_run_self_test(args.runtime_root, ref_p, args.device))
    raise SystemExit("Specify --worker or --self-test")


if __name__ == "__main__":
    main()
