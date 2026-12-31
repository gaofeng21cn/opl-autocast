#!/usr/bin/env python3
"""1st-gen studio-dry voice anchor ingestion, DeepFilterNet3 denoising, and hard acoustic gating.

All pure analysis functions (`audit_anchor_wav`, `is_forbidden_synthetic_anchor_name`) use only
stdlib `wave` + `numpy` (optional `soundfile` fallback) and never import `torch` at load time.
"""
from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import math
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any, Mapping
import uuid
import wave

from .script_cards import _normalize_gender, _normalize_host_id, generate_recording_script_card

TARGET_SAMPLE_RATE = 48000
FORBIDDEN_SYNTHETIC_ANCHOR_TOKENS: tuple[str, ...] = (
    "_guide",
    "primer",
    "anchor_v",
    "cantonese_anchor",
)

CANONICAL_SLOTS: tuple[tuple[str, str], ...] = (
    ("01", "01_storyteller_brand"),
    ("02", "02_explainer_clean"),
    ("03", "03_standup_brand"),
    ("04", "04_dialogue_brand"),
)
SUPPORTED_AUDIO_EXTS: frozenset[str] = frozenset({".m4a", ".wav", ".flac", ".mp3"})


def is_forbidden_synthetic_anchor_name(path_or_name: str | Path) -> bool:
    """Return True if filename matches synthetic/derived naming banned from Slot 1 (`reference_audio`)."""
    raw_name = Path(str(path_or_name or "")).name.strip().lower()
    if not raw_name:
        return False
    return any(tok in raw_name for tok in FORBIDDEN_SYNTHETIC_ANCHOR_TOKENS)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_write_text(target: Path, text: str) -> None:
    _atomic_write_bytes(target, text.encode("utf-8"))


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with src.open("rb") as sfh, tmp.open("wb") as dfh:
            shutil.copyfileobj(sfh, dfh, length=1024 * 1024)
            dfh.flush()
            os.fsync(dfh.fileno())
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_write_wav_pcm16(target: Path, samples: Any, sample_rate: int = TARGET_SAMPLE_RATE) -> None:
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    clipped = np.clip(arr, -1.0, 32767.0 / 32768.0)
    pcm = np.round(clipped * 32768.0).astype("<i2")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as raw_fh:
            with wave.open(raw_fh, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(int(sample_rate))
                wf.writeframes(pcm.tobytes())
            raw_fh.flush()
            os.fsync(raw_fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _read_wav_pcm_and_meta(wav_path: Path) -> tuple[Any, int, int, int, int, float]:
    """Read WAV returning `(mono_f32, sample_rate, channels, sample_width_bytes, clipping_samples, peak_abs)`."""
    import numpy as np

    try:
        with wave.open(str(wav_path), "rb") as wf:
            channels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
            sr = int(wf.getframerate())
            nframes = int(wf.getnframes())
            raw = wf.readframes(nframes)
        if sampwidth == 2:
            i16 = np.frombuffer(raw, dtype="<i2")
            clipping = int(np.count_nonzero((i16 >= 32767) | (i16 <= -32768)))
            f32 = i16.astype(np.float32) / 32768.0
        elif sampwidth == 1:
            u8 = np.frombuffer(raw, dtype=np.uint8)
            clipping = int(np.count_nonzero((u8 == 0) | (u8 == 255)))
            f32 = (u8.astype(np.float32) - 128.0) / 128.0
        elif sampwidth == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
            i32 = (
                b[:, 0].astype(np.int32)
                | (b[:, 1].astype(np.int32) << 8)
                | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
            )
            clipping = int(np.count_nonzero(np.abs(i32) >= 8388607))
            f32 = i32.astype(np.float32) / 8388608.0
        elif sampwidth == 4:
            i32 = np.frombuffer(raw, dtype="<i4")
            clipping = int(np.count_nonzero(np.abs(i32) >= 2147483647))
            f32 = i32.astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"Unsupported PCM sample width: {sampwidth}")

        peak_abs = float(np.max(np.abs(f32))) if f32.size > 0 else 0.0
        if channels > 1 and f32.size >= channels:
            trimmed = f32[: (f32.size // channels) * channels].reshape(-1, channels)
            mono = np.mean(trimmed, axis=1).astype(np.float32)
        else:
            mono = f32.astype(np.float32)
        return mono, sr, channels, sampwidth, clipping, peak_abs
    except wave.Error:
        import soundfile as sf  # optional fallback for IEEE float WAV containers

        info = sf.info(str(wav_path))
        data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        channels = int(data.shape[1])
        subtype = str(getattr(info, "subtype", "") or "").upper()
        sampwidth = 2 if "PCM_16" in subtype else (3 if "PCM_24" in subtype else (1 if "PCM_U8" in subtype else 4))
        peak_abs = float(np.max(np.abs(data))) if data.size > 0 else 0.0
        clipping = int(np.count_nonzero(np.abs(data) >= (32767.0 / 32768.0)))
        mono = np.mean(data, axis=1).astype(np.float32)
        return mono, int(sr), channels, sampwidth, clipping, peak_abs


def _compute_sibilance_retention_pct(proc_mono: Any, proc_sr: int, raw_mono: Any, raw_sr: int) -> float | None:
    """Compute 6-12 kHz sibilant energy retention (%) normalized by 200-4000 Hz speech band energy."""
    import numpy as np

    def _band_ratio(sig: Any, sr: int) -> float | None:
        arr = np.asarray(sig, dtype=np.float64).reshape(-1)
        if arr.size < max(512, int(sr * 0.1)) or sr < 24000:
            return None
        win = min(arr.size, max(1024, int(sr * 0.04)))
        hop = max(256, win // 2)
        n_frames = max(1, (arr.size - win) // hop + 1)
        window = np.hanning(win)
        freqs = np.fft.rfftfreq(win, d=1.0 / float(sr))
        core_mask = (freqs >= 200.0) & (freqs <= 4000.0)
        sib_mask = (freqs >= 6000.0) & (freqs <= 12000.0)
        if not np.any(core_mask) or not np.any(sib_mask):
            return None
        rms_list = []
        frames = []
        for i in range(n_frames):
            seg = arr[i * hop : i * hop + win]
            if seg.size < win:
                seg = np.pad(seg, (0, win - seg.size))
            rms_list.append(float(np.sqrt(np.mean(seg * seg))))
            frames.append(seg)
        rms_arr = np.asarray(rms_list)
        thresh = max(1e-5, float(np.percentile(rms_arr, 85)) * 0.25)
        core_sum = 0.0
        sib_sum = 0.0
        for r_val, seg in zip(rms_list, frames):
            if r_val < thresh:
                continue
            psd = np.abs(np.fft.rfft(seg * window)) ** 2
            core_sum += float(np.sum(psd[core_mask]))
            sib_sum += float(np.sum(psd[sib_mask]))
        if core_sum <= 1e-12:
            return None
        return sib_sum / core_sum

    r_raw = _band_ratio(raw_mono, raw_sr)
    r_proc = _band_ratio(proc_mono, proc_sr)
    if r_raw is None or r_proc is None:
        return None
    if r_raw <= 1e-9:
        return 100.0
    return round(float((r_proc / r_raw) * 100.0), 2)


def audit_anchor_wav(
    wav_path: str | Path,
    raw_wav_path: str | Path | None = None,
) -> dict[str, Any]:
    """Audit a candidate 1st-gen studio-dry voice anchor WAV against Section 2.2 hard acoustic gates."""
    import numpy as np

    wp = Path(wav_path)
    if not wp.is_file():
        raise FileNotFoundError(f"Anchor WAV not found: {wp}")

    forbidden_name = is_forbidden_synthetic_anchor_name(wp)
    mono, sr, channels, sampwidth, clipping_samples, peak_abs = _read_wav_pcm_and_meta(wp)
    duration_sec = round(float(mono.size) / float(sr), 3) if sr > 0 else 0.0

    frame_len = max(1, int(round(sr * 0.020)))
    if mono.size >= frame_len:
        n_frames = mono.size // frame_len
        framed = mono[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms = np.sqrt(np.mean(framed.astype(np.float64) ** 2, axis=1))
    elif mono.size > 0:
        rms = np.asarray([float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))], dtype=np.float64)
    else:
        rms = np.asarray([0.0], dtype=np.float64)

    frame_db = 20.0 * np.log10(np.maximum(rms, 1e-7))
    p10_floor_db = round(float(np.percentile(frame_db, 10)), 2)
    p90_speech_db = round(float(np.percentile(frame_db, 90)), 2)
    snr_db = round(float(p90_speech_db - p10_floor_db), 2)
    peak_dbfs = round(float(20.0 * math.log10(max(peak_abs, 1e-7))), 2)

    sibilance_retention: float | None = None
    if raw_wav_path is not None:
        rp = Path(raw_wav_path)
        if rp.is_file():
            raw_mono, raw_sr, *_ = _read_wav_pcm_and_meta(rp)
            sibilance_retention = _compute_sibilance_retention_pct(mono, sr, raw_mono, raw_sr)

    failures: list[str] = []
    warnings: list[str] = []
    suggestions: list[str] = []

    if forbidden_name:
        failures.append("forbidden_synthetic_anchor_name")
        suggestions.append(
            "文件名包含合成/引子标记（_guide / primer / anchor_v / cantonese_anchor）：严禁将合成音频放入 Slot 1 (reference_audio)，请使用第 1 代真人干声录音。"
        )

    if sr != TARGET_SAMPLE_RATE:
        failures.append(f"sample_rate_mismatch:{sr}!=48000")
        suggestions.append("采样率必须为 48000 Hz：请使用 ffmpeg -ar 48000 -ac 1 -sample_fmt s16 重采样转码。")
    if channels != 1:
        failures.append(f"channels_not_mono:{channels}")
        suggestions.append("声道数必须为单声道（mono）：请使用 ffmpeg -ac 1 转换。")
    if sampwidth != 2:
        failures.append(f"sample_width_not_pcm16:{sampwidth}")
        suggestions.append("位深必须为 16-bit PCM（PCM_16）：请使用 ffmpeg -sample_fmt s16 转换。")

    if not (5.0 <= duration_sec <= 12.0):
        failures.append(f"duration_out_of_range:{duration_sec}s")
        suggestions.append("单条锚点有效时长须在 5.0–12.0 秒之间（推荐 6–10 秒）：过短音色特征不足，过长易混入换气，请重录或在句间静音谷底裁切。")

    if p10_floor_db > -60.0:
        failures.append(f"pause_floor_too_high:{p10_floor_db}dBFS")
        suggestions.append("停顿底噪高于 -60.0 dBFS：请关闭空调/风扇/净化器，确认已执行 DeepFilterNet3 去噪，或更换更安静的软装小房间重录。")
    elif p10_floor_db > -63.0:
        warnings.append(f"pause_floor_borderline:{p10_floor_db}dBFS")
        suggestions.append("停顿底噪处于 -63.0～-60.0 dBFS 临界区（推荐 <= -63.0 dBFS）：若听感有轻微房间底噪，可换更安静房间重录。")

    if p90_speech_db < -28.0:
        failures.append(f"speech_level_too_low:{p90_speech_db}dBFS")
        suggestions.append("活跃人声电平低于 -28.0 dBFS：请将手机麦克风保持在距嘴约 15–20 cm 斜 45° 收音，避免声音过轻导致后期放大底噪。")
    elif p90_speech_db < -18.0:
        warnings.append(f"speech_level_slightly_low:{p90_speech_db}dBFS")
        suggestions.append("活跃人声电平处于 -28.0～-18.0 dBFS（未归一化手机原声常见范围，只要 SNR 达标可直接入库；重录时可适当靠近麦克风至 15–20 cm）。")

    if snr_db < 35.0:
        failures.append(f"snr_too_low:{snr_db}dB")
        suggestions.append("干声信噪比低于 35.0 dB：请检查房间混响与环境噪音，启用 DeepFilterNet3 去噪或在安静室内重录。")
    elif snr_db < 38.0:
        warnings.append(f"snr_warn_range:{snr_db}dB")
        suggestions.append("干声信噪比处于 35.0–38.0 dB 临界区（推荐 >= 38.0 dB）：若听感偏闷或有轻微残响建议重录。")

    if clipping_samples > 0 or peak_dbfs > -0.5:
        failures.append(f"clipping_or_hot_peak:clips={clipping_samples},peak={peak_dbfs}dBFS")
        suggestions.append("检测到削波失真或峰值超过 -0.5 dBFS：请拉远手机麦克风距离（15–20 cm 斜 45°）或调低输入增益后重录。")

    if sibilance_retention is not None:
        if sibilance_retention < 80.0:
            failures.append(f"sibilance_over_suppressed:{sibilance_retention}%")
            suggestions.append("6–12 kHz 齿音保留率过低（< 80%），存在过度降噪“闷罐音”：请检查手机是否开启了通话降噪，或改用安静环境配合 --denoiser none。")
        elif sibilance_retention < 90.0:
            warnings.append(f"sibilance_below_90pct:{sibilance_retention}%")
            suggestions.append("6–12 kHz 齿音保留率低于 90% 推荐线：建议试听齿音清晰度，防止高频发闷。")

    return {
        "path": str(wp),
        "sample_rate": sr,
        "channels": channels,
        "sample_width_bytes": sampwidth,
        "duration_sec": duration_sec,
        "p10_floor_db": p10_floor_db,
        "p90_speech_db": p90_speech_db,
        "snr_db": snr_db,
        "peak_dbfs": peak_dbfs,
        "clipping_samples": clipping_samples,
        "sibilance_retention_6_12k": sibilance_retention,
        "passed": len(failures) == 0,
        "warnings": warnings,
        "failures": failures,
        "suggestions": suggestions,
        "forbidden_synthetic_name": forbidden_name,
    }


def _resolve_ffmpeg_bin(ffmpeg_bin: str | None = None) -> str | None:
    if ffmpeg_bin:
        cand = str(ffmpeg_bin).strip()
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
        found_arg = shutil.which(cand)
        if found_arg:
            return found_arg
    env_ff = _v4_cfg_get('ffmpeg_bin', "").strip()
    if env_ff:
        if os.path.isfile(env_ff) and os.access(env_ff, os.X_OK):
            return env_ff
        found_env = shutil.which(env_ff)
        if found_env:
            return found_env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for std_p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if os.path.isfile(std_p) and os.access(std_p, os.X_OK):
            return std_p
    return None


def _numpy_highpass_80hz_48k(mono: Any, sr: int = TARGET_SAMPLE_RATE) -> Any:
    """Pure-numpy 80 Hz high-pass filter fallback when input is already 48 kHz WAV and ffmpeg is absent."""
    import numpy as np

    arr = np.asarray(mono, dtype=np.float64).reshape(-1)
    if arr.size == 0:
        return arr.astype(np.float32)
    freqs = np.fft.rfftfreq(arr.size, d=1.0 / float(sr))
    spec = np.fft.rfft(arr)
    ratio = np.where(freqs > 0, (freqs / 80.0) ** 2, 0.0)
    gain = ratio / np.sqrt(1.0 + ratio ** 2)
    filtered = np.fft.irfft(spec * gain, n=arr.size)
    return filtered.astype(np.float32)


def _transcode_to_48k_highpass_wav(
    input_media: Path,
    out_wav: Path,
    *,
    ffmpeg_bin: str | None = None,
    timeout_sec: float = 120.0,
) -> str:
    ff = _resolve_ffmpeg_bin(ffmpeg_bin)
    if ff is not None:
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_wav.with_name(f".{out_wav.name}.ff.{os.getpid()}.{uuid.uuid4().hex[:8]}.wav")
        cmd = [
            ff,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_media),
            "-af",
            "highpass=f=80",
            "-ac",
            "1",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-sample_fmt",
            "s16",
            str(tmp),
        ]
        try:
            cp = _v4_run_cmd(cmd, stdout=_V4_PIPE, stderr=_V4_PIPE, timeout=timeout_sec, check=False)
            if cp.returncode != 0 or not tmp.is_file():
                err = cp.stderr.decode("utf-8", errors="replace")[-400:]
                raise RuntimeError(f"ffmpeg 48kHz highpass transcode failed (rc={cp.returncode}): {err}")
            os.replace(tmp, out_wav)
            return ff
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    if input_media.suffix.lower() == ".wav":
        mono, sr, _ch, _sw, _clips, _pk = _read_wav_pcm_and_meta(input_media)
        if sr == TARGET_SAMPLE_RATE:
            filtered = _numpy_highpass_80hz_48k(mono, sr=TARGET_SAMPLE_RATE)
            _atomic_write_wav_pcm16(out_wav, filtered, sample_rate=TARGET_SAMPLE_RATE)
            return "numpy_wav_highpass_fallback"
    raise RuntimeError(
        "ffmpeg not found (needed to transcode non-48kHz or compressed recordings such as .m4a/.mp3/.flac). "
        "Install ffmpeg (`brew install ffmpeg` / `apt-get install ffmpeg`) or set OPL_FFMPEG_BIN."
    )


def _probe_deepfilternet3_backend(
    *,
    df_bin: str | None = None,
    df_python: str | None = None,
) -> tuple[str, str]:
    """Probe DeepFilterNet3 in SSOT priority order: df_bin -> OPL_DEEPFILTER_BIN -> which('deepFilter') -> df_python -> sys.executable."""
    for candidate in (df_bin, _v4_cfg_get('deepfilter_bin', "").strip(), shutil.which("deepFilter")):
        if not candidate:
            continue
        c_str = str(candidate).strip()
        resolved = c_str if (os.path.isfile(c_str) and os.access(c_str, os.X_OK)) else shutil.which(c_str)
        if resolved:
            return ("cli", resolved)

    if df_python:
        # Never call Path.resolve() on .venv/bin/python symlinks (preserves pyvenv.cfg)
        py_abs = os.path.abspath(str(df_python))
        if os.path.isfile(py_abs) and os.access(py_abs, os.X_OK):
            probe = _v4_run_cmd(
                [py_abs, "-c", "import df.enhance"],
                stdout=_V4_PIPE,
                stderr=_V4_PIPE,
                timeout=20.0,
                check=False,
            )
            if probe.returncode == 0:
                return ("python", py_abs)

    if importlib.util.find_spec("df") is not None:
        return ("inproc_python", os.path.abspath(sys.executable))

    raise RuntimeError(
        "DeepFilterNet3 runtime not found. Install DeepFilterNet3 in an isolated Python 3.11 venv "
        "(`uv venv --python 3.11 \"$HOME/ai/.venv-deepfilter\" && uv pip install --python \"$HOME/ai/.venv-deepfilter/bin/python\" "
        "\"deepfilternet==0.5.6\" \"torch==2.1.2\" \"torchaudio==2.1.2\" soundfile \"numpy<2\"` — "
        "avoid torchaudio>=2.2 which removed `torchaudio.backend.common.AudioMetaData`), then pass `--df-bin` / export "
        "`OPL_DEEPFILTER_BIN=$HOME/ai/.venv-deepfilter/bin/deepFilter`, or pass `--denoiser none` if your studio recording is already ultra-dry."
    )


def denoise_with_deepfilternet3(
    input_wav: str | Path,
    output_wav: str | Path,
    *,
    df_bin: str | None = None,
    df_python: str | None = None,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    """Transcode input recording to 48 kHz mono PCM_16 + 80 Hz highpass, run DeepFilterNet3, and atomically write `output_wav`."""
    in_p = Path(input_wav)
    out_p = Path(output_wav)
    if not in_p.is_file():
        raise FileNotFoundError(f"Input recording not found: {in_p}")

    mode, backend_exec = _probe_deepfilternet3_backend(df_bin=df_bin, df_python=df_python)
    with tempfile.TemporaryDirectory(prefix="opl-df3-") as tmp_dir:
        td = Path(tmp_dir)
        pre_wav = td / "pre_48k_hp80.wav"
        df_out_dir = td / "df_out"
        df_out_dir.mkdir(parents=True, exist_ok=True)
        ff_used = _transcode_to_48k_highpass_wav(in_p, pre_wav, ffmpeg_bin=ffmpeg_bin)

        if mode == "cli":
            cp = _v4_run_cmd(
                [backend_exec, str(pre_wav), "-o", str(df_out_dir)],
                stdout=_V4_PIPE,
                stderr=_V4_PIPE,
                timeout=180.0,
                check=False,
            )
            if cp.returncode != 0:
                err = cp.stderr.decode("utf-8", errors="replace")[-400:]
                raise RuntimeError(f"deepFilter CLI failed (rc={cp.returncode}): {err}")
            produced = sorted(df_out_dir.glob("*.wav"))
            if not produced:
                raise RuntimeError("deepFilter CLI exited 0 but emitted no output WAV")
            enhanced_tmp = produced[0]
        else:
            enhanced_tmp = df_out_dir / "enhanced.wav"
            py_code = (
                "import sys\n"
                "from df.enhance import enhance, init_df, load_audio, save_audio\n"
                "model, df_state, _ = init_df()\n"
                "audio, _ = load_audio(sys.argv[1], sr=df_state.sr())\n"
                "enh = enhance(model, df_state, audio)\n"
                "save_audio(sys.argv[2], enh, df_state.sr())\n"
            )
            cp = _v4_run_cmd(
                [backend_exec, "-c", py_code, str(pre_wav), str(enhanced_tmp)],
                stdout=_V4_PIPE,
                stderr=_V4_PIPE,
                timeout=180.0,
                check=False,
            )
            if cp.returncode != 0 or not enhanced_tmp.is_file():
                err = cp.stderr.decode("utf-8", errors="replace")[-400:]
                raise RuntimeError(f"DeepFilterNet3 Python API failed (rc={cp.returncode}): {err}")

        norm_wav = td / "final_48k_pcm16.wav"
        mono_enh, enh_sr, *_ = _read_wav_pcm_and_meta(enhanced_tmp)
        if enh_sr == TARGET_SAMPLE_RATE:
            _atomic_write_wav_pcm16(out_p, mono_enh, sample_rate=TARGET_SAMPLE_RATE)
        else:
            _transcode_to_48k_highpass_wav(enhanced_tmp, norm_wav, ffmpeg_bin=ffmpeg_bin)
            _atomic_copy_file(norm_wav, out_p)

        sibilance_pct = _compute_sibilance_retention_pct(
            *_read_wav_pcm_and_meta(out_p)[:2],
            *_read_wav_pcm_and_meta(pre_wav)[:2],
        )

    return {
        "ok": True,
        "input_path": str(in_p),
        "output_path": str(out_p),
        "denoiser": "deepfilternet3",
        "backend_mode": mode,
        "backend_executable": backend_exec,
        "ffmpeg": ff_used,
        "sibilance_retention_6_12k": sibilance_pct,
    }


def _select_slot_recordings(input_dir: Path) -> list[tuple[str, str, Path]]:
    candidates = sorted(
        p
        for p in input_dir.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SUPPORTED_AUDIO_EXTS
    )
    if not candidates:
        raise FileNotFoundError(f"No audio recordings (.m4a/.wav/.flac/.mp3) found in {input_dir}")
    for p in candidates:
        if is_forbidden_synthetic_anchor_name(p):
            raise ValueError(
                f"Forbidden synthetic filename {p.name!r} detected in input_dir; Slot 1..4 must be 1st-gen human recordings"
            )

    used: set[Path] = set()
    assigned: dict[str, Path] = {}
    for prefix, slot_id in CANONICAL_SLOTS:
        for p in candidates:
            if p in used:
                continue
            low = p.stem.lower()
            if low.startswith(f"{prefix}_") or low == prefix or slot_id in low:
                assigned[slot_id] = p
                used.add(p)
                break

    remaining = [p for p in candidates if p not in used]
    rem_idx = 0
    ordered: list[tuple[str, str, Path]] = []
    for prefix, slot_id in CANONICAL_SLOTS:
        if slot_id in assigned:
            ordered.append((prefix, slot_id, assigned[slot_id]))
        elif rem_idx < len(remaining):
            ordered.append((prefix, slot_id, remaining[rem_idx]))
            rem_idx += 1
    return ordered


def _update_author_yaml_non_destructive(
    author_yaml_path: Path,
    *,
    host_id: str,
    display_name: str,
    gender: str,
    slot_files: dict[str, Path],
    slot_texts: dict[str, str],
) -> dict[str, Any]:
    import yaml

    if author_yaml_path.is_file():
        loaded = yaml.safe_load(author_yaml_path.read_text(encoding="utf-8"))
        doc: dict[str, Any] = dict(loaded) if isinstance(loaded, dict) else {}
    else:
        doc = {
            "schema": "medical_video_author_profile/v1",
            "profile_id": host_id,
            "display_name": display_name,
            "language": "zh-CN",
        }

    doc.setdefault("profile_id", host_id)
    doc.setdefault("display_name", display_name)
    voice = doc.get("voice")
    if not isinstance(voice, dict):
        voice = {}
        doc["voice"] = voice

    slot01 = slot_files.get("01_storyteller_brand") or next(iter(slot_files.values()))
    if is_forbidden_synthetic_anchor_name(slot01):
        raise ValueError(f"Refusing to write forbidden synthetic filename to Slot 1 reference_audio: {slot01}")
    slot01_txt = slot_texts.get("01_storyteller_brand") or next(iter(slot_texts.values()), "")

    voice["mode"] = "reference"
    voice["voice_engine"] = "3.0.0"
    voice["preferred_backend_definition"] = "breeze_tts_2"
    voice["gender"] = gender
    voice["reference_audio"] = str(slot01)
    voice["prompt_wav_path"] = str(slot01)
    voice["prompt_text"] = slot01_txt

    if "03_standup_brand" in slot_files and "04_dialogue_brand" in slot_files:
        voice["brand_anchor_pair"] = [
            {"wav": str(slot_files["03_standup_brand"]), "text": slot_texts.get("03_standup_brand", "")},
            {"wav": str(slot_files["04_dialogue_brand"]), "text": slot_texts.get("04_dialogue_brand", "")},
        ]

    rendered = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    _atomic_write_text(author_yaml_path, rendered)
    return doc


def ingest_host_recordings(
    input_dir: str | Path,
    output_dir: str | Path,
    host_id: str,
    display_name: str,
    gender: str,
    *,
    brand_name: str | None = None,
    denoiser: str = "deepfilternet3",
    transcripts: Mapping[str, str] | None = None,
    author_yaml_path: str | Path | None = None,
    dry_run: bool = False,
    ffmpeg_bin: str | None = None,
    df_bin: str | None = None,
    df_python: str | None = None,
) -> dict[str, Any]:
    """Ingest 1st-gen host phone recordings, denoise/highpass, run hard acoustic gates, and emit 4 canonical anchors."""
    hid = _normalize_host_id(host_id)
    norm_gender = _normalize_gender(gender)
    den_mode = str(denoiser or "deepfilternet3").strip().lower()
    if den_mode not in ("deepfilternet3", "none"):
        raise ValueError(f"Unsupported denoiser {denoiser!r}; expected 'deepfilternet3' or 'none'")

    in_dir = Path(input_dir)
    out_dir = Path(output_dir)
    if not in_dir.is_dir():
        raise FileNotFoundError(f"input_dir does not exist: {in_dir}")

    card = generate_recording_script_card(hid, display_name, brand_name=brand_name, gender=norm_gender)
    default_texts = {t["slot_id"]: str(t["text"]) for t in card["takes"]}
    selected = _select_slot_recordings(in_dir)

    slot_reports: list[dict[str, Any]] = []
    written_files: dict[str, Path] = {}
    resolved_texts: dict[str, str] = {}

    with tempfile.TemporaryDirectory(prefix="opl-voice-ingest-") as tmp_dir:
        stage_root = Path(tmp_dir)
        staged_wavs: dict[str, Path] = {}
        for prefix, slot_id, src_file in selected:
            target_name = f"breeze_{hid}_{slot_id}.wav"
            if is_forbidden_synthetic_anchor_name(target_name):
                raise ValueError(f"Generated target anchor name hit synthetic ban: {target_name}")
            staged_out = stage_root / target_name
            raw_48k: Path | None = None
            if den_mode == "deepfilternet3":
                raw_48k = stage_root / f"raw48k_{slot_id}.wav"
                _transcode_to_48k_highpass_wav(src_file, raw_48k, ffmpeg_bin=ffmpeg_bin)
                denoise_with_deepfilternet3(
                    raw_48k,
                    staged_out,
                    df_bin=df_bin,
                    df_python=df_python,
                    ffmpeg_bin=ffmpeg_bin,
                )
            else:
                _transcode_to_48k_highpass_wav(src_file, staged_out, ffmpeg_bin=ffmpeg_bin)

            audit = audit_anchor_wav(staged_out, raw_wav_path=raw_48k)
            sidecar_in = src_file.with_suffix(".txt")
            txt_override = None
            if transcripts:
                txt_override = (
                    transcripts.get(slot_id)
                    or transcripts.get(prefix)
                    or transcripts.get(src_file.name)
                    or transcripts.get(src_file.stem)
                )
            if txt_override is not None and str(txt_override).strip():
                eff_txt = str(txt_override).strip()
            elif sidecar_in.is_file() and sidecar_in.read_text(encoding="utf-8").strip():
                eff_txt = sidecar_in.read_text(encoding="utf-8").strip()
            else:
                eff_txt = default_texts.get(slot_id, "")

            resolved_texts[slot_id] = eff_txt
            staged_wavs[slot_id] = staged_out
            slot_reports.append({
                "slot_id": slot_id,
                "source_file": str(src_file),
                "target_filename": target_name,
                "transcript": eff_txt,
                "denoiser": den_mode,
                "provenance": "gen1_human_recording",
                "sha256": _sha256_file(staged_out),
                "audit": audit,
            })

        all_passed = all(bool(item["audit"]["passed"]) for item in slot_reports)
        manifest_path: str | None = None
        author_updated = False

        if all_passed and not dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            for item in slot_reports:
                sid = item["slot_id"]
                dst_wav = out_dir / item["target_filename"]
                dst_txt = dst_wav.with_suffix(".txt")
                _atomic_copy_file(staged_wavs[sid], dst_wav)
                _atomic_write_text(dst_txt, resolved_texts[sid] + "\n")
                written_files[sid] = dst_wav
                item["output_wav"] = str(dst_wav)
                item["output_txt"] = str(dst_txt)
                item["audit"]["path"] = str(dst_wav)

            manifest_doc = {
                "schema_version": "opl.voice_anchor_manifest.v1",
                "host_id": hid,
                "display_name": display_name,
                "brand_name": brand_name,
                "gender": norm_gender,
                "voice_engine": "3.0.0",
                "provenance": "gen1_human_recording",
                "denoiser": den_mode,
                "passed": True,
                "slots": slot_reports,
            }
            m_path = out_dir / "anchor_manifest.json"
            _atomic_write_text(m_path, json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n")
            manifest_path = str(m_path)

            if author_yaml_path is not None:
                _update_author_yaml_non_destructive(
                    Path(author_yaml_path),
                    host_id=hid,
                    display_name=display_name,
                    gender=norm_gender,
                    slot_files=written_files,
                    slot_texts=resolved_texts,
                )
                author_updated = True

    return {
        "ok": all_passed,
        "passed": all_passed,
        "dry_run": bool(dry_run),
        "host_id": hid,
        "display_name": display_name,
        "gender": norm_gender,
        "denoiser": den_mode,
        "provenance": "gen1_human_recording",
        "output_dir": str(out_dir),
        "manifest_path": manifest_path,
        "author_yaml_updated": author_updated,
        "author_yaml_path": str(author_yaml_path) if author_yaml_path is not None else None,
        "slots": slot_reports,
    }
