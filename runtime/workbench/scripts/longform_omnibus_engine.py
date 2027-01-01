#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic Longform Omnibus Media Engine (`longform_omnibus_engine.py`).

Reusable, account-agnostic subtitle conservation, cue timing allocation,
silence-valley-snapped chapter trimming, heterogeneous-safe FFmpeg concat,
and Intro/Outro loudness-seam leveling primitives.

Reuses existing workbench primitives (`chinese_prosody_lexicon`, `audio_baseline`,
`voice_noise_guard`) with zero duplicate DSP implementations and zero private paths.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable
import uuid

TARGET_W = 1280
TARGET_H = 720
TARGET_FPS = 30
TARGET_TIMESCALE = 15360
TARGET_SAMPLE_RATE = 48000
MAX_SEAM_LUFS_DELTA = 1.2


@lru_cache(maxsize=1)
def _select_h264_video_encoder() -> tuple[str, list[str]]:
    """Prefer h264_videotoolbox on macOS when available; fall back to libx264 elsewhere."""
    if sys.platform == "darwin":
        try:
            r = _v4_run_cmd(
                ["ffmpeg", "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            if r.returncode == 0 and "h264_videotoolbox" in (r.stdout or ""):
                return "h264_videotoolbox", ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", "5500k"]
        except Exception:
            pass
    return "libx264", ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-b:v", "5500k"]


def _probe_media_duration_sec(media_path: Path) -> float:
    r = _v4_run_cmd(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe duration failed for {media_path}: {r.stderr.strip()}")
    return float((r.stdout or "0").strip() or "0")


def _parse_srt_ts_ms(ts: str) -> int:
    m = re.match(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", ts.strip())
    if not m:
        raise ValueError(f"Invalid SRT timestamp: {ts!r}")
    hh, mm, ss, ms = (int(m.group(i)) for i in range(1, 5))
    return ((hh * 60 + mm) * 60 + ss) * 1000 + ms


def _format_srt_ts(ms: int) -> str:
    ms_clamped = max(0, int(ms))
    hh, rem = divmod(ms_clamped, 3_600_000)
    mm, rem = divmod(rem, 60_000)
    ss, mmm = divmod(rem, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{mmm:03d}"


def _parse_srt_cues(srt_text: str) -> list[tuple[int, int, list[str]]]:
    out: list[tuple[int, int, list[str]]] = []
    for block in re.split(r"\r?\n\s*\r?\n", str(srt_text or "").strip()):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
        if ts_idx < 0:
            continue
        parts = lines[ts_idx].split("-->")
        if len(parts) != 2:
            continue
        s_ms = _parse_srt_ts_ms(parts[0])
        e_ms = _parse_srt_ts_ms(parts[1])
        body = lines[ts_idx + 1 :]
        if e_ms > s_ms and body:
            out.append((s_ms, e_ms, body))
    return out


def assert_verbatim_subtitle_conservation(spoken_lines: list[str], cues: list[str]) -> None:
    """Verify cues preserve spoken Chinese characters verbatim via `chinese_prosody_lexicon`."""
    import chinese_prosody_lexicon as cpl  # type: ignore[import-not-found]

    joined_spoken = "".join(str(x or "") for x in spoken_lines)
    if not cpl.is_zh_cues_verbatim(joined_spoken, list(cues)):
        expected = cpl.fold_zh_verbatim_key(joined_spoken)
        actual = cpl.fold_zh_verbatim_key("".join(str(x or "") for x in cues))
        diff_pos = 0
        for a, b in zip(expected, actual):
            if a != b:
                break
            diff_pos += 1
        raise ValueError(
            f"Subtitle verbatim conservation failed at char {diff_pos}: "
            f"expected_len={len(expected)} actual_len={len(actual)} "
            f"expected_ctx={expected[max(0, diff_pos - 6):diff_pos + 18]!r} "
            f"actual_ctx={actual[max(0, diff_pos - 6):diff_pos + 18]!r}"
        )


def split_documentary_subtitle_cues(sentence: str, max_chars: int = 22) -> list[str]:
    """Split a Chinese sentence into word-safe single-line cues and assert verbatim conservation."""
    clean = re.sub(r"\s+", " ", str(sentence or "").strip())
    if not clean:
        return []
    import chinese_prosody_lexicon as cpl  # type: ignore[import-not-found]

    raw_cues = cpl.split_zh_cues_word_safe(clean, max_units=float(max(10, int(max_chars))))
    cues = [str(c).strip().rstrip("，、；。") for c in raw_cues if str(c).strip().rstrip("，、；。")]
    assert_verbatim_subtitle_conservation([clean], cues)
    return cues


def allocate_cue_timings(cues: list[str], total_dur_sec: float) -> list[tuple[float, float, str]]:
    """Allocate contiguous timed intervals summing strictly to `total_dur_sec` weighted by reading load."""
    import unicodedata

    clean_cues = [str(c) for c in cues if str(c).strip()]
    dur = float(total_dur_sec)
    if not clean_cues:
        return []
    if len(clean_cues) == 1:
        return [(0.0, dur, clean_cues[0])]

    weights: list[float] = []
    for c in clean_cues:
        w = 0.0
        for ch in c:
            if ch in "，、；：—…":
                w += 1.6
            elif ch.isspace() or unicodedata.category(ch)[0] in ("P", "Z"):
                continue
            else:
                w += 0.65 if ord(ch) < 128 else 1.0
        weights.append(max(1.0, w))

    min_dur = 0.75 if dur >= 0.75 * len(clean_cues) else (dur / len(clean_cues))
    w_sum = sum(weights)
    durs = [dur * (w / w_sum) for w in weights]

    for _ in range(len(durs)):
        deficit = 0.0
        free_indices: list[int] = []
        for idx, d in enumerate(durs):
            if d < min_dur:
                deficit += min_dur - d
                durs[idx] = min_dur
            else:
                free_indices.append(idx)
        if deficit <= 1e-9 or not free_indices:
            break
        free_surplus = sum(durs[idx] - min_dur for idx in free_indices)
        if free_surplus <= 1e-9:
            break
        for idx in free_indices:
            share = (durs[idx] - min_dur) / free_surplus
            durs[idx] -= deficit * share

    out: list[tuple[float, float, str]] = []
    cursor = 0.0
    for idx, (c, d) in enumerate(zip(clean_cues, durs)):
        end = dur if idx == len(clean_cues) - 1 else (cursor + d)
        out.append((cursor, end, c))
        cursor = end
    return out


def probe_clip_stream_sig(clip_path: Path) -> dict[str, Any]:
    """Probe primary video and audio stream signatures via ffprobe."""
    r = _v4_run_cmd(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,codec_name,profile,width,height,pix_fmt,color_range,color_space,r_frame_rate,time_base,sample_rate,channels",
            "-of", "json", str(clip_path),
        ],
        capture_output=True, text=True, timeout=30, check=False,
    )
    v_sig: tuple[Any, ...] | None = None
    a_sig: tuple[Any, ...] | None = None
    v_meta: dict[str, str] = {}
    if r.returncode == 0:
        try:
            doc = json.loads(r.stdout or "{}")
            for st in doc.get("streams") or []:
                ct = str(st.get("codec_type") or "")
                if ct == "video" and v_sig is None:
                    v_sig = (
                        str(st.get("codec_name") or ""),
                        int(st.get("width") or 0),
                        int(st.get("height") or 0),
                        str(st.get("pix_fmt") or ""),
                        str(st.get("r_frame_rate") or ""),
                    )
                    v_meta = {
                        "profile": str(st.get("profile") or ""),
                        "color_range": str(st.get("color_range") or ""),
                        "color_space": str(st.get("color_space") or ""),
                        "time_base": str(st.get("time_base") or ""),
                    }
                elif ct == "audio" and a_sig is None:
                    a_sig = (
                        str(st.get("codec_name") or ""),
                        int(st.get("sample_rate") or 0),
                        int(st.get("channels") or 0),
                    )
        except Exception:
            pass
    return {"video": v_sig, "audio": a_sig, "video_meta": v_meta}


def _is_selective_keep_conformant(
    sig: dict[str, Any],
    *,
    target_w: int,
    target_h: int,
    target_fps: int,
    target_timescale: int,
) -> bool:
    """Return True only when a clip can be stream-copied alongside h264_videotoolbox High/BT.709 encodes."""
    target_v_sig = ("h264", int(target_w), int(target_h), "yuv420p", f"{int(target_fps)}/1")
    if sig.get("video") != target_v_sig:
        return False
    meta = sig.get("video_meta") if isinstance(sig.get("video_meta"), dict) else {}
    return (
        str(meta.get("profile") or "") == "High"
        and str(meta.get("color_range") or "") == "tv"
        and str(meta.get("color_space") or "") == "bt709"
        and str(meta.get("time_base") or "") == f"1/{int(target_timescale)}"
    )


def verify_mp4_3point_decode(mp4_path: Path, duration_sec: float) -> bool:
    """Verify clean decoding with zero ffmpeg stderr errors at start, midpoint, and tail."""
    if not mp4_path.is_file() or duration_sec <= 0.0:
        return False
    for ss in (0.0, max(0.0, duration_sec * 0.5), max(0.0, duration_sec - 3.0)):
        r = _v4_run_cmd(
            ["ffmpeg", "-v", "error", "-ss", f"{ss:.3f}", "-t", "2", "-i", str(mp4_path), "-f", "null", "-"],
            capture_output=True, text=True, timeout=45, check=False,
        )
        if r.returncode != 0 or (r.stderr or "").strip():
            return False
    return True


def _is_video_copy_stderr_acceptable(stderr: str, clip_count: int) -> tuple[bool, int]:
    """Allow bounded seam-only ffmpeg Non-monotonic DTS adjustments from mixed B-frame depth."""
    fatal_tokens = ("reserved bit", "channel element", "corrupt", "invalid data", "error")
    non_mono_count = 0
    for raw_line in (stderr or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if any(tok in low for tok in fatal_tokens):
            return False, non_mono_count
        if "non-monotonic dts" in low:
            non_mono_count += 1
            continue
        if "incorrect timestamps" in low:
            return False, non_mono_count
    max_allowed = max(6, 3 * max(1, int(clip_count)))
    return non_mono_count <= max_allowed, non_mono_count


def trim_video_and_srt(
    src_mp4: Path,
    src_srt_text: str,
    trim_start: float,
    trim_end: float | None,
    dst_mp4: Path,
    *,
    target_fps: int = TARGET_FPS,
    target_timescale: int = TARGET_TIMESCALE,
    target_sample_rate: int = TARGET_SAMPLE_RATE,
    probe_duration_fn: Callable[[Path], float] | None = None,
    parse_srt_fn: Callable[[str], list[tuple[int, int, list[str]]]] | None = None,
    format_ts_fn: Callable[[int], str] | None = None,
    snap_end_fn: Callable[[Path, float], tuple[float, dict[str, Any]]] | None = None,
    verify_tail_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> tuple[Path, str, float, dict[str, Any]]:
    """Trim video + SRT cleanly with silence-valley tail snapping and fade cushions."""
    import audio_baseline  # type: ignore[import-not-found]

    probe_dur = probe_duration_fn or _probe_media_duration_sec
    parse_srt = parse_srt_fn or _parse_srt_cues
    fmt_ts = format_ts_fn or _format_srt_ts
    snap_fn = snap_end_fn or (
        lambda p, te: audio_baseline.snap_trim_end_to_silence_valley(
            p, te, media_duration_sec=probe_dur(p)
        )
    )
    tail_fn = verify_tail_fn or (
        lambda p: audio_baseline.verify_trim_tail_no_speech_bleed(
            p, tail_window_sec=0.75, media_duration_sec=probe_dur(p)
        )
    )

    raw_dur = probe_dur(src_mp4)
    ts = max(0.0, float(trim_start or 0.0))
    requested_te = float(trim_end) if (trim_end is not None and trim_end > 0) else raw_dur
    te = min(raw_dur, requested_te)
    if te <= ts + 1.0:
        raise ValueError(f"Invalid trim window [{ts}, {te}] for {src_mp4} (dur={raw_dur})")

    if ts <= 0.01 and te >= raw_dur - 0.05:
        return src_mp4, src_srt_text, raw_dur, {"trimmed": False, "raw_dur": round(raw_dur, 3)}

    snap_audit: dict[str, Any] = {
        "trimmed": True,
        "requested_end_sec": round(te, 3),
        "snapped_end_sec": round(te, 3),
    }
    if te < raw_dur - 0.10:
        te, snap_meta = snap_fn(src_mp4, te)
        snap_audit.update(snap_meta)

    clip_dur = te - ts
    vf_parts: list[str] = []
    af_parts: list[str] = []
    if ts > 0.05:
        vf_parts.append("fade=t=in:st=0:d=0.25")
        af_parts.append("afade=t=in:st=0:d=0.20")
    if te < raw_dur - 0.05:
        vf_parts.append(f"fade=t=out:st={max(0.05, clip_dur - 0.25):.3f}:d=0.25")
        vf_parts.append("tpad=stop_mode=clone:stop_duration=0.18")
        af_parts.append(f"afade=t=out:st={max(0.05, clip_dur - 0.14):.3f}:d=0.14")
        af_parts.append("apad=pad_dur=0.18")

    ff_cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.3f}", "-to", f"{te:.3f}", "-i", str(src_mp4)]
    if vf_parts:
        ff_cmd += ["-vf", ",".join(vf_parts)]
    if af_parts:
        ff_cmd += ["-af", ",".join(af_parts)]
    ff_cmd += [
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "3.1", "-preset", "fast", "-crf", "19",
        "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-r", str(target_fps),
        "-video_track_timescale", str(target_timescale),
        "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k",
        "-movflags", "+faststart",
        str(dst_mp4),
    ]
    _v4_run_cmd(ff_cmd, check=True, timeout=300)
    if te < raw_dur - 0.05:
        snap_audit["tail_gate"] = tail_fn(dst_mp4)
    new_dur = probe_dur(dst_mp4)
    ts_ms, te_ms = int(round(ts * 1000)), int(round(te * 1000))
    out_blocks: list[str] = []
    idx = 1
    for s_ms, e_ms, body in parse_srt(src_srt_text):
        if e_ms <= ts_ms or s_ms >= te_ms:
            continue
        ns = max(0, s_ms - ts_ms)
        ne = min(te_ms - ts_ms, e_ms - ts_ms)
        if ne > ns:
            out_blocks.append(f"{idx}\n{fmt_ts(ns)} --> {fmt_ts(ne)}\n" + "\n".join(body))
            idx += 1
    return dst_mp4, ("\n\n".join(out_blocks) + ("\n" if out_blocks else "")), new_dur, snap_audit


def concat_segments_robust(
    clip_paths: list[Path],
    out_mp4: Path,
    work_dir: Path,
    *,
    target_w: int = TARGET_W,
    target_h: int = TARGET_H,
    target_fps: int = TARGET_FPS,
    target_timescale: int | None = None,
    target_sample_rate: int = TARGET_SAMPLE_RATE,
    probe_duration_fn: Callable[[Path], float] | None = None,
) -> str:
    """Concat segments safely without mixing heterogeneous AAC streams in one concat demuxer."""
    reencode_timescale = (
        int(target_timescale)
        if (target_timescale is not None and int(target_timescale) > 0)
        else (512 * int(target_fps))
    )
    probe_dur = probe_duration_fn or _probe_media_duration_sec
    list_p = work_dir / "master_concat.txt"
    lines = [f"file '{str(cp.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for cp in clip_paths]
    list_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    expected_dur = sum(probe_dur(p) for p in clip_paths)
    sigs = [probe_clip_stream_sig(p) for p in clip_paths]
    v_sigs = [s["video"] for s in sigs]
    a_sigs = [s["audio"] for s in sigs]
    all_v_uniform = bool(v_sigs) and v_sigs[0] is not None and all(v == v_sigs[0] for v in v_sigs)
    all_a_uniform_48k_stereo = (
        bool(a_sigs)
        and a_sigs[0] is not None
        and all(a == a_sigs[0] for a in a_sigs)
        and int(a_sigs[0][1]) == int(target_sample_rate)
        and int(a_sigs[0][2]) == 2
    )
    bad_warn_tokens = ("Non-monotonic DTS", "incorrect timestamps", "Reserved bit", "channel element")

    tmp_mp4 = out_mp4.with_name(f".{out_mp4.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}.mp4")
    cleanup_paths: list[Path] = [
        work_dir / "audio_concat.txt",
        work_dir / "video_norm_concat.txt",
        work_dir / "master_audio.m4a",
        work_dir / "master_video.mp4",
    ]
    audio_list_p, video_norm_list_p, master_audio_p, master_video_p = cleanup_paths
    try:
        if all_v_uniform and all_a_uniform_48k_stereo:
            r = _v4_run_cmd(
                ["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(list_p),
                 "-c", "copy", "-movflags", "+faststart", str(tmp_mp4)],
                capture_output=True, text=True, timeout=300,
            )
            actual_dur = probe_dur(tmp_mp4) if (r.returncode == 0 and tmp_mp4.is_file()) else 0.0
            if (
                r.returncode == 0
                and not any(tok in (r.stderr or "") for tok in bad_warn_tokens)
                and abs(actual_dur - expected_dur) <= 1.2
                and verify_mp4_3point_decode(tmp_mp4, actual_dur)
            ):
                with tmp_mp4.open("rb+") as fh:
                    os.fsync(fh.fileno())
                os.replace(tmp_mp4, out_mp4)
                return "lossless_copy"
            tmp_mp4.unlink(missing_ok=True)

        def _extract_wav(pair: tuple[int, Path]) -> tuple[int, Path]:
            idx, cp = pair
            seg_wav = work_dir / f"seg_a_{idx:03d}.wav"
            _v4_run_cmd(
                ["ffmpeg", "-y", "-v", "error", "-i", str(cp),
                 "-vn", "-ar", str(target_sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(seg_wav)],
                check=True, timeout=180,
            )
            return idx, seg_wav

        extracted_wavs: dict[int, Path] = {}
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(clip_paths)))) as ex:
            for idx, seg_wav in ex.map(_extract_wav, enumerate(clip_paths)):
                extracted_wavs[idx] = seg_wav
                cleanup_paths.append(seg_wav)
        wav_lines = [
            f"file '{str(extracted_wavs[idx].resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
            for idx in range(len(clip_paths))
        ]
        audio_list_p.write_text("\n".join(wav_lines) + "\n", encoding="utf-8")
        _v4_run_cmd(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(audio_list_p),
             "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k", str(master_audio_p)],
            check=True, timeout=600,
        )

        mode = "video_copy_audio_normalized"
        v_ok = False
        if all_v_uniform:
            rv = _v4_run_cmd(
                ["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(list_p),
                 "-an", "-c:v", "copy", str(master_video_p)],
                capture_output=True, text=True, timeout=300,
            )
            v_dur = probe_dur(master_video_p) if (rv.returncode == 0 and master_video_p.is_file()) else 0.0
            ok_stderr, non_mono_cnt = _is_video_copy_stderr_acceptable(rv.stderr or "", len(clip_paths))
            if (
                rv.returncode == 0
                and ok_stderr
                and abs(v_dur - expected_dur) <= 1.2
                and (non_mono_cnt == 0 or verify_mp4_3point_decode(master_video_p, v_dur))
            ):
                v_ok = True

        if not v_ok:
            master_video_p.unlink(missing_ok=True)
            if not all_v_uniform:
                to_reencode = [
                    (idx, cp)
                    for idx, cp in enumerate(clip_paths)
                    if not _is_selective_keep_conformant(
                        sigs[idx],
                        target_w=target_w,
                        target_h=target_h,
                        target_fps=target_fps,
                        target_timescale=reencode_timescale,
                    )
                ]
            else:
                to_reencode = list(enumerate(clip_paths))

            enc_name, enc_args = _select_h264_video_encoder()

            def _reencode_video(pair: tuple[int, Path]) -> tuple[int, Path]:
                idx, cp = pair
                seg_v = work_dir / f"seg_v_{idx:03d}.mp4"
                _v4_run_cmd(
                    [
                        "ffmpeg", "-y", "-v", "error", "-i", str(cp), "-an",
                        "-vf", f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,scale=out_range=limited:out_color_matrix=bt709,format=yuv420p",
                        *enc_args, "-pix_fmt", "yuv420p",
                        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                        "-r", str(target_fps), "-video_track_timescale", str(reencode_timescale),
                        str(seg_v),
                    ],
                    check=True, timeout=300,
                )
                return idx, seg_v

            reencoded_map: dict[int, Path] = {}
            if to_reencode:
                with ThreadPoolExecutor(max_workers=min(3, max(1, len(to_reencode)))) as ex:
                    for idx, seg_v in ex.map(_reencode_video, to_reencode):
                        reencoded_map[idx] = seg_v
                        cleanup_paths.append(seg_v)
            v_lines = [
                f"file '{str((reencoded_map.get(idx) or cp).resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
                for idx, cp in enumerate(clip_paths)
            ]
            video_norm_list_p.write_text("\n".join(v_lines) + "\n", encoding="utf-8")
            is_selective = (not all_v_uniform) and len(reencoded_map) < len(clip_paths)
            if is_selective:
                rv_sel = _v4_run_cmd(
                    ["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(video_norm_list_p),
                     "-an", "-c:v", "copy", str(master_video_p)],
                    capture_output=True, text=True, timeout=300,
                )
                v_sel_dur = probe_dur(master_video_p) if (rv_sel.returncode == 0 and master_video_p.is_file()) else 0.0
                ok_sel_stderr, _ = _is_video_copy_stderr_acceptable(rv_sel.stderr or "", len(clip_paths))
                sel_ok = (
                    rv_sel.returncode == 0
                    and ok_sel_stderr
                    and abs(v_sel_dur - expected_dur) <= 1.2
                    and verify_mp4_3point_decode(master_video_p, v_sel_dur)
                )
                if sel_ok:
                    mode = f"{enc_name}_selective_audio_normalized"
                else:
                    master_video_p.unlink(missing_ok=True)
                    remaining = [(idx, cp) for idx, cp in enumerate(clip_paths) if idx not in reencoded_map]
                    if remaining:
                        with ThreadPoolExecutor(max_workers=min(3, max(1, len(remaining)))) as ex:
                            for idx, seg_v in ex.map(_reencode_video, remaining):
                                reencoded_map[idx] = seg_v
                                cleanup_paths.append(seg_v)
                    v_lines = [
                        f"file '{str(reencoded_map[idx].resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
                        for idx in range(len(clip_paths))
                    ]
                    video_norm_list_p.write_text("\n".join(v_lines) + "\n", encoding="utf-8")
                    _v4_run_cmd(
                        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(video_norm_list_p),
                         "-an", "-c:v", "copy", str(master_video_p)],
                        check=True, timeout=300,
                    )
                    mode = f"{enc_name}_audio_normalized"
            else:
                _v4_run_cmd(
                    ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(video_norm_list_p),
                     "-an", "-c:v", "copy", str(master_video_p)],
                    check=True, timeout=300,
                )
                mode = f"{enc_name}_audio_normalized"

        _v4_run_cmd(
            ["ffmpeg", "-y", "-v", "error", "-i", str(master_video_p), "-i", str(master_audio_p),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy",
             "-movflags", "+faststart", str(tmp_mp4)],
            check=True, timeout=300,
        )
        actual_dur = probe_dur(tmp_mp4)
        if abs(actual_dur - expected_dur) > 1.5:
            raise RuntimeError(
                f"concat_duration_mismatch: expected={expected_dur:.2f}s actual={actual_dur:.2f}s mode={mode}"
            )
        if not verify_mp4_3point_decode(tmp_mp4, actual_dur):
            raise RuntimeError(f"concat_3point_decode_failed: mode={mode}")
        with tmp_mp4.open("rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_mp4, out_mp4)
        return mode
    finally:
        tmp_mp4.unlink(missing_ok=True)
        for p in cleanup_paths:
            p.unlink(missing_ok=True)


def level_remastered_intro_outro_seams(
    cleaned_f32: Any,
    sr: int,
    clean_wav: Path,
    work: dict[str, Any],
    manifest: dict[str, Any],
    total_dur: float,
    vng: Any,
    *,
    measure_lufs_fn: Callable[[Path, float, float], float],
) -> dict[str, float]:
    """Apply duration-preserving cosine-ramped Intro/Outro gain trims when post-denoise seam |ΔLUFS| > 0.75 dB."""
    import numpy as np  # type: ignore[import-not-found]

    struct = work.get("structure") if isinstance(work.get("structure"), dict) else {}
    intro_cfg = struct.get("intro") if isinstance(struct.get("intro"), dict) else {}
    outro_cfg = struct.get("outro") if isinstance(struct.get("outro"), dict) else {}
    struct_chs = list(struct.get("chapters") or [])
    man_chs = [c for c in (manifest.get("chapters") or []) if isinstance(c, dict)]

    has_intro = bool(intro_cfg.get("enabled") and intro_cfg.get("narration_lines"))
    has_outro = bool(outro_cfg.get("enabled") and outro_cfg.get("narration_lines"))
    trims_db: dict[str, float] = {}
    n_total = int(cleaned_f32.shape[0])
    fade_n = max(64, int(round(0.20 * sr)))

    if has_intro and len(man_chs) >= 2 and struct_chs:
        intro_end = float(man_chs[1].get("start_sec") or 0.0)
        t_card = struct_chs[0].get("transition_card") if isinstance(struct_chs[0].get("transition_card"), dict) else {}
        card_dur = float(t_card.get("duration_sec") or 2.8) if t_card.get("enabled", True) else 0.0
        c1_body_start = intro_end + card_dur
        if intro_end >= 2.0 and (total_dur - c1_body_start) >= 4.0:
            i_ss = max(0.0, intro_end - 11.0)
            i_du = min(10.5, intro_end)
            c1_ss = c1_body_start + 0.3
            c1_du = min(11.0, max(2.0, total_dur - c1_ss - 0.5))
            diff_i = measure_lufs_fn(clean_wav, c1_ss, c1_du) - measure_lufs_fn(clean_wav, i_ss, i_du)
            if abs(diff_i) > 0.75:
                trim_i = max(-4.0, min(4.0, float(diff_i)))
                g_i = float(10.0 ** (trim_i / 20.0))
                end_idx = min(n_total, int(round(intro_end * sr)))
                if end_idx > fade_n:
                    env = np.ones(end_idx, dtype=np.float32) * g_i
                    t_ramp = np.linspace(0.0, np.pi, fade_n, dtype=np.float32)
                    env[-fade_n:] = g_i + (1.0 - g_i) * (0.5 * (1.0 - np.cos(t_ramp)))
                    if cleaned_f32.ndim == 2:
                        cleaned_f32[:end_idx, :] *= env[:, None]
                    else:
                        cleaned_f32[:end_idx] *= env
                    trims_db["intro_db"] = round(trim_i, 3)

    if has_outro and len(man_chs) >= (3 if has_intro else 2):
        outro_start = float(man_chs[-1].get("start_sec") or 0.0)
        if outro_start >= 4.0 and (total_dur - outro_start) >= 2.0:
            cl_ss = max(0.0, outro_start - 11.0)
            cl_du = min(10.5, outro_start)
            o_ss = outro_start + 0.3
            o_du = min(11.0, max(1.8, total_dur - o_ss - 0.3))
            diff_o = measure_lufs_fn(clean_wav, cl_ss, cl_du) - measure_lufs_fn(clean_wav, o_ss, o_du)
            if abs(diff_o) > 0.75:
                trim_o = max(-4.0, min(4.0, float(diff_o)))
                g_o = float(10.0 ** (trim_o / 20.0))
                st_idx = max(0, min(n_total, int(round(outro_start * sr))))
                seg_n = n_total - st_idx
                if seg_n > fade_n:
                    env_o = np.ones(seg_n, dtype=np.float32) * g_o
                    t_ramp = np.linspace(0.0, np.pi, fade_n, dtype=np.float32)
                    env_o[:fade_n] = 1.0 + (g_o - 1.0) * (0.5 * (1.0 - np.cos(t_ramp)))
                    if cleaned_f32.ndim == 2:
                        cleaned_f32[st_idx:, :] *= env_o[:, None]
                    else:
                        cleaned_f32[st_idx:] *= env_o
                    trims_db["outro_db"] = round(trim_o, 3)

    if trims_db:
        np.clip(cleaned_f32, -0.89125, 0.89125, out=cleaned_f32)
        vng._write_wav_pcm16_atomic(clean_wav, cleaned_f32, sr)
    return trims_db


def verify_remastered_master_seams(
    master_mp4: Path,
    work: dict[str, Any],
    manifest: dict[str, Any],
    total_dur: float,
    *,
    measure_lufs_fn: Callable[[Path, float, float], float],
    max_delta_lufs: float = MAX_SEAM_LUFS_DELTA,
) -> list[dict[str, Any]]:
    """Re-verify Intro->Ch01 and LastCh->Outro loudness continuity on a lossless-video remastered MP4."""
    import audio_baseline  # type: ignore[import-not-found]

    struct = work.get("structure") if isinstance(work.get("structure"), dict) else {}
    intro_cfg = struct.get("intro") if isinstance(struct.get("intro"), dict) else {}
    outro_cfg = struct.get("outro") if isinstance(struct.get("outro"), dict) else {}
    struct_chs = list(struct.get("chapters") or [])
    man_chs = [c for c in (manifest.get("chapters") or []) if isinstance(c, dict)]
    seam_checks: list[tuple[str, float, float]] = []

    has_intro = bool(intro_cfg.get("enabled") and intro_cfg.get("narration_lines"))
    has_outro = bool(outro_cfg.get("enabled") and outro_cfg.get("narration_lines"))
    if has_intro and len(man_chs) >= 2 and struct_chs:
        intro_end = float(man_chs[1].get("start_sec") or 0.0)
        t_card = struct_chs[0].get("transition_card") if isinstance(struct_chs[0].get("transition_card"), dict) else {}
        card_dur = float(t_card.get("duration_sec") or 2.8) if t_card.get("enabled", True) else 0.0
        c1_body_start = intro_end + card_dur
        if intro_end >= 2.0 and (total_dur - c1_body_start) >= 4.0:
            i_ss = max(0.0, intro_end - 11.0)
            i_du = min(10.5, intro_end)
            c1_ss = c1_body_start + 0.3
            c1_du = min(11.0, max(2.0, total_dur - c1_ss - 0.5))
            seam_checks.append(
                (
                    "intro_to_ch01",
                    measure_lufs_fn(master_mp4, i_ss, i_du),
                    measure_lufs_fn(master_mp4, c1_ss, c1_du),
                )
            )
    if has_outro and len(man_chs) >= (3 if has_intro else 2):
        outro_start = float(man_chs[-1].get("start_sec") or 0.0)
        if outro_start >= 4.0 and (total_dur - outro_start) >= 2.0:
            cl_ss = max(0.0, outro_start - 11.0)
            cl_du = min(10.5, outro_start)
            o_ss = outro_start + 0.3
            o_du = min(11.0, max(1.8, total_dur - o_ss - 0.3))
            seam_checks.append(
                (
                    "last_ch_to_outro",
                    measure_lufs_fn(master_mp4, cl_ss, cl_du),
                    measure_lufs_fn(master_mp4, o_ss, o_du),
                )
            )
    if not seam_checks:
        return list(manifest.get("audio_seam_report") or [])
    return audio_baseline.verify_audio_seam_continuity(seam_checks, max_delta_lufs=max_delta_lufs)


def remaster_mp4_audio_lossless_video(
    master_mp4: Path,
    tmp_mp4: Path,
    work: dict[str, Any],
    manifest: dict[str, Any],
    *,
    target_sample_rate: int = TARGET_SAMPLE_RATE,
    measure_lufs_fn: Callable[[Path, float, float], float],
    probe_duration_fn: Callable[[Path], float] | None = None,
    max_delta_lufs: float = MAX_SEAM_LUFS_DELTA,
) -> tuple[float, list[dict[str, Any]], dict[str, Any]]:
    """Denoise, level Intro/Outro seams, and remux AAC 192k onto `-c:v copy` video into `tmp_mp4`."""
    import voice_noise_guard as vng  # type: ignore[import-not-found]

    probe_dur = probe_duration_fn or _probe_media_duration_sec
    old_dur = probe_dur(master_mp4)
    with tempfile.TemporaryDirectory(prefix="opl_omnibus_denoise_") as td:
        tdir = Path(td)
        raw_wav = tdir / "raw_48k.wav"
        clean_wav = tdir / "clean_48k.wav"
        _v4_run_cmd(
            ["ffmpeg", "-y", "-v", "error", "-i", str(master_mp4),
             "-vn", "-ar", str(target_sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(raw_wav)],
            check=True, timeout=300,
        )
        audio_f32, sr = vng._read_wav_f32(raw_wav)
        cleaned_f32, dsp_rep = vng.denoise_mixed_program_waveform(audio_f32, sr)
        vng._write_wav_pcm16_atomic(clean_wav, cleaned_f32, sr)
        seam_trims = level_remastered_intro_outro_seams(
            cleaned_f32, sr, clean_wav, work, manifest, old_dur, vng,
            measure_lufs_fn=measure_lufs_fn,
        )
        if seam_trims:
            dsp_rep = {**dsp_rep, "seam_level_trim_db": seam_trims}
        _v4_run_cmd(
            ["ffmpeg", "-y", "-v", "error", "-i", str(master_mp4), "-i", str(clean_wav),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
             "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k",
             "-movflags", "+faststart", str(tmp_mp4)],
            check=True, timeout=300,
        )
    new_dur = probe_dur(tmp_mp4)
    if abs(new_dur - old_dur) > 0.08:
        raise RuntimeError(
            f"Duration conservation failed: old={old_dur:.3f}s new={new_dur:.3f}s (|Δ|={abs(new_dur - old_dur):.3f}s > 0.08s)"
        )
    seam_report = verify_remastered_master_seams(
        tmp_mp4, work, manifest, new_dur,
        measure_lufs_fn=measure_lufs_fn,
        max_delta_lufs=max_delta_lufs,
    )
    return new_dur, seam_report, dsp_rep
