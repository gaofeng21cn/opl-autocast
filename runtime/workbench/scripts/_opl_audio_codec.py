#!/usr/bin/env python3
"""Lossless FLAC<->WAV codec helpers and centralized Voice-Segment FLAC CAS.

Supports zero-dependency fallback chain: `soundfile` -> `flac` CLI -> `ffmpeg` CLI.
All CAS operations are fail-open and store zero hardcoded private paths.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import hashlib
import io
import json
import os
import pathlib
import shutil
import tempfile
import uuid
import wave
from typing import Any


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(dest: pathlib.Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_write_json(dest: pathlib.Path, doc: dict[str, Any]) -> None:
    payload = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(dest, payload)


def is_valid_wav_fast(wav_path: pathlib.Path) -> bool:
    """Fast header+frame check via stdlib `wave`, avoiding ffmpeg spawn on healthy PCM WAVs."""
    try:
        if not wav_path.is_file() or wav_path.stat().st_size < 64:
            return False
        with wave.open(str(wav_path), "rb") as wf:
            return wf.getnchannels() >= 1 and wf.getframerate() > 0 and wf.getnframes() > 0
    except (wave.Error, OSError, EOFError):
        return False


def wav_file_to_flac_bytes(wav_path: pathlib.Path) -> bytes:
    """Encode a PCM WAV file to lossless FLAC bytes (`soundfile` -> `flac` -> `ffmpeg`)."""
    try:
        import soundfile as sf  # type: ignore

        data, sr = sf.read(str(wav_path), dtype="int16")
        buf = io.BytesIO()
        sf.write(buf, data, sr, format="FLAC", subtype="PCM_16")
        return buf.getvalue()
    except Exception:
        pass

    flac_bin = shutil.which("flac")
    if flac_bin:
        cp = _v4_run_cmd(
            [flac_bin, "--silent", "-5", "-c", str(wav_path)],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if cp.returncode == 0 and cp.stdout:
            return cp.stdout

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        cp = _v4_run_cmd(
            [ffmpeg_bin, "-v", "error", "-i", str(wav_path), "-c:a", "flac", "-compression_level", "5", "-f", "flac", "-"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if cp.returncode == 0 and cp.stdout:
            return cp.stdout

    raise RuntimeError(f"Unable to encode FLAC from {wav_path}: no working backend (soundfile/flac/ffmpeg)")


def wav_file_to_flac_file(wav_path: pathlib.Path, flac_path: pathlib.Path) -> int:
    """Atomically write lossless FLAC representation of `wav_path` to `flac_path`. Returns byte count."""
    data = wav_file_to_flac_bytes(wav_path)
    _atomic_write_bytes(flac_path, data)
    return len(data)


def flac_bytes_to_wav_file(flac_bytes: bytes, wav_path: pathlib.Path) -> None:
    """Decode lossless FLAC bytes to PCM16 WAV atomically (`soundfile` -> `flac` -> `ffmpeg`)."""
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = wav_path.with_name(f".{wav_path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}.wav")
    try:
        try:
            import soundfile as sf  # type: ignore

            data, sr = sf.read(io.BytesIO(flac_bytes), dtype="int16")
            sf.write(str(tmp), data, sr, format="WAV", subtype="PCM_16")
            os.replace(tmp, wav_path)
            return
        except Exception:
            tmp.unlink(missing_ok=True)

        flac_bin = shutil.which("flac")
        if flac_bin:
            cp = _v4_run_cmd(
                [flac_bin, "--silent", "-d", "-f", "-o", str(tmp), "-"],
                input=flac_bytes,
                capture_output=True,
                timeout=60,
                check=False,
            )
            if cp.returncode == 0 and is_valid_wav_fast(tmp):
                os.replace(tmp, wav_path)
                return
            tmp.unlink(missing_ok=True)

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            cp = _v4_run_cmd(
                [ffmpeg_bin, "-y", "-v", "error", "-f", "flac", "-i", "pipe:0", "-c:a", "pcm_s16le", str(tmp)],
                input=flac_bytes,
                capture_output=True,
                timeout=60,
                check=False,
            )
            if cp.returncode == 0 and is_valid_wav_fast(tmp):
                os.replace(tmp, wav_path)
                return
            tmp.unlink(missing_ok=True)

        raise RuntimeError(f"Unable to decode FLAC to {wav_path}: no working backend (soundfile/flac/ffmpeg)")
    finally:
        tmp.unlink(missing_ok=True)


def flac_file_to_wav_file(flac_path: pathlib.Path, wav_path: pathlib.Path) -> None:
    """Decode lossless FLAC file to PCM16 WAV atomically."""
    flac_bytes_to_wav_file(flac_path.read_bytes(), wav_path)


def resolve_voice_cas_dir() -> pathlib.Path | None:
    """Resolve centralized Voice-Segment FLAC CAS root (fail-open -> None when unconfigured/unmounted)."""
    explicit = _v4_cfg_get('voice_cas_dir', "").strip()
    if explicit:
        p = pathlib.Path(explicit)
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p if p.is_dir() else None
        except OSError:
            return None
    vault_env = _v4_cfg_get("content_vault_root", "").strip()
    if vault_env:
        vr = pathlib.Path(vault_env)
        if (vr / "vault.manifest.json").is_file():
            cas_dir = vr / "cache" / "voice_segments_flac"
            try:
                cas_dir.mkdir(parents=True, exist_ok=True)
                return cas_dir if cas_dir.is_dir() else None
            except OSError:
                return None
    return None


def _is_valid_cas_key(key: str) -> bool:
    return bool(key) and len(key) >= 8 and all(ch in "0123456789abcdef" for ch in key.lower())


def _pcm_sha256(wav_path: pathlib.Path) -> str | None:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            h = hashlib.sha256()
            h.update(f"{wf.getnchannels()}:{wf.getsampwidth()}:{wf.getframerate()}:".encode("ascii"))
            while True:
                chunk = wf.readframes(65536)
                if not chunk:
                    break
                h.update(chunk)
            return h.hexdigest()
    except (wave.Error, OSError, EOFError):
        return None


def voice_cas_lookup(
    cache_key: str,
    dst_wav: pathlib.Path,
    *,
    expected_tts_text: str | None = None,
    expected_model_text: str | None = None,
    cas_dir: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """Hydrate `dst_wav` losslessly from centralized FLAC CAS on verified hit; return receipt or None."""
    try:
        key = cache_key.strip().lower()
        if not _is_valid_cas_key(key):
            return None
        root = cas_dir if cas_dir is not None else resolve_voice_cas_dir()
        if root is None:
            return None
        shard = root / key[:2]
        flac_p = shard / f"{key}.flac"
        rec_p = shard / f"{key}.json"
        if not (flac_p.is_file() and rec_p.is_file()):
            return None
        meta = json.loads(rec_p.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return None
        if expected_tts_text is not None:
            rec_tts = meta.get("tts_text", meta.get("text"))
            if rec_tts != expected_tts_text:
                return None
        if expected_model_text is not None:
            rec_model = meta.get("model_text", meta.get("tts_text", meta.get("text")))
            if rec_model != expected_model_text:
                return None
        if meta.get("rejected") or meta.get("status") == "rejected":
            return None
        flac_bytes = flac_p.read_bytes()
        exp_flac_sha = meta.get("flac_sha256")
        if exp_flac_sha and _sha256_bytes(flac_bytes) != exp_flac_sha:
            return None
        flac_bytes_to_wav_file(flac_bytes, dst_wav)
        if not is_valid_wav_fast(dst_wav):
            dst_wav.unlink(missing_ok=True)
            return None
        exp_pcm_sha = meta.get("pcm_sha256")
        if exp_pcm_sha:
            if _pcm_sha256(dst_wav) != exp_pcm_sha:
                dst_wav.unlink(missing_ok=True)
                return None
        elif meta.get("wav_sha256") or meta.get("sha256"):
            # Legacy receipts without pcm_sha256: fall back to container check only when FLAC hash absent
            if not exp_flac_sha:
                exp_wav_sha = meta.get("wav_sha256") or meta.get("sha256")
                if _sha256_file(dst_wav) != exp_wav_sha:
                    dst_wav.unlink(missing_ok=True)
                    return None
        actual_wav_sha = _sha256_file(dst_wav)
        out = dict(meta)
        out["sha256"] = actual_wav_sha
        return out
    except Exception:
        return None


def voice_cas_store(
    cache_key: str,
    src_wav: pathlib.Path,
    receipt: dict[str, Any],
    *,
    cas_dir: pathlib.Path | None = None,
) -> bool:
    """Store a verified PCM WAV segment losslessly in centralized FLAC CAS (dedup-skip if identical)."""
    try:
        key = cache_key.strip().lower()
        if not _is_valid_cas_key(key) or not is_valid_wav_fast(src_wav):
            return False
        root = cas_dir if cas_dir is not None else resolve_voice_cas_dir()
        if root is None:
            return False
        shard = root / key[:2]
        flac_p = shard / f"{key}.flac"
        rec_p = shard / f"{key}.json"
        wav_sha = _sha256_file(src_wav)
        if flac_p.is_file() and rec_p.is_file():
            try:
                old = json.loads(rec_p.read_text(encoding="utf-8"))
                if old.get("wav_sha256") == wav_sha:
                    return True
            except Exception:
                pass
        flac_bytes = wav_file_to_flac_bytes(src_wav)
        flac_sha = _sha256_bytes(flac_bytes)
        pcm_sha = _pcm_sha256(src_wav)
        _atomic_write_bytes(flac_p, flac_bytes)
        stored_meta = dict(receipt)
        stored_meta["cache_key"] = key
        stored_meta["sha256"] = wav_sha
        stored_meta["wav_sha256"] = wav_sha
        stored_meta["flac_sha256"] = flac_sha
        if pcm_sha:
            stored_meta["pcm_sha256"] = pcm_sha
        stored_meta["wav_bytes"] = src_wav.stat().st_size
        stored_meta["flac_bytes"] = len(flac_bytes)
        stored_meta["codec"] = "flac"
        _atomic_write_json(rec_p, stored_meta)
        return True
    except Exception:
        return False


def ensure_empty_tmp_dir(prefix: str = "opl_audio_") -> pathlib.Path:
    return pathlib.Path(tempfile.mkdtemp(prefix=prefix))
