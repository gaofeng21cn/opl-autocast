#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic Longform Omnibus Media Engine: subtitle conservation, cue timing, trimming & robust concat."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json, os, re, sys, tempfile, unicodedata, uuid
from pathlib import Path
from typing import Any, Callable

from workbench_core.native_exec import run_compat as _v4_run_cmd

TARGET_W, TARGET_H, TARGET_FPS, TARGET_TIMESCALE, TARGET_SAMPLE_RATE = 1280, 720, 30, 15360, 48000
MAX_SEAM_LUFS_DELTA = 1.2


@lru_cache(maxsize=1)
def _select_h264_video_encoder() -> tuple[str, list[str]]:
    if sys.platform == "darwin":
        try:
            r = _v4_run_cmd(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15, check=False)
            if r.returncode == 0 and "h264_videotoolbox" in (r.stdout or ""):
                return "h264_videotoolbox", ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", "5500k"]
        except Exception: pass
    return "libx264", ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-b:v", "5500k"]


def _probe_media_duration_sec(media_path: Path) -> float:
    r = _v4_run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)], capture_output=True, text=True, timeout=30, check=False)
    if r.returncode != 0: raise RuntimeError(f"ffprobe duration failed for {media_path}: {r.stderr.strip()}")
    return float((r.stdout or "0").strip() or "0")


def _parse_srt_ts_ms(ts: str) -> int:
    if not (m := re.match(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", ts.strip())): raise ValueError(f"Invalid SRT timestamp: {ts!r}")
    hh, mm, ss, ms = (int(m.group(i)) for i in range(1, 5))
    return ((hh * 60 + mm) * 60 + ss) * 1000 + ms


def _format_srt_ts(ms: int) -> str:
    hh, rem = divmod(max(0, int(ms)), 3_600_000); mm, rem = divmod(rem, 60_000); ss, mmm = divmod(rem, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{mmm:03d}"


def _parse_srt_cues(srt_text: str) -> list[tuple[int, int, list[str]]]:
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", str(srt_text or "").strip()):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        ti = 1 if (len(lines) >= 2 and "-->" in lines[1]) else (0 if (lines and "-->" in lines[0]) else -1)
        if ti < 0 or len(parts := lines[ti].split("-->")) != 2: continue
        s_ms, e_ms, body = _parse_srt_ts_ms(parts[0]), _parse_srt_ts_ms(parts[1]), lines[ti + 1 :]
        if e_ms > s_ms and body: out.append((s_ms, e_ms, body))
    return out


def assert_verbatim_subtitle_conservation(spoken_lines: list[str], cues: list[str]) -> None:
    import chinese_prosody_lexicon as cpl  # type: ignore[import-not-found]
    js = "".join(str(x or "") for x in spoken_lines)
    if not cpl.is_zh_cues_verbatim(js, list(cues)):
        exp, act = cpl.fold_zh_verbatim_key(js), cpl.fold_zh_verbatim_key("".join(str(x or "") for x in cues))
        pos = next((i for i, (a, b) in enumerate(zip(exp, act)) if a != b), min(len(exp), len(act)))
        raise ValueError(f"Subtitle verbatim conservation failed at char {pos}: expected_len={len(exp)} actual_len={len(act)} expected_ctx={exp[max(0,pos-6):pos+18]!r} actual_ctx={act[max(0,pos-6):pos+18]!r}")


def split_documentary_subtitle_cues(sentence: str, max_chars: int = 22) -> list[str]:
    clean = re.sub(r"\s+", " ", str(sentence or "").strip())
    if not clean: return []
    import chinese_prosody_lexicon as cpl  # type: ignore[import-not-found]
    cues = [s for c in cpl.split_zh_cues_word_safe(clean, max_units=float(max(10, int(max_chars)))) if (s := str(c).strip().rstrip("，、；。"))]
    assert_verbatim_subtitle_conservation([clean], cues); return cues


def allocate_cue_timings(cues: list[str], total_dur_sec: float) -> list[tuple[float, float, str]]:
    clean, dur = [str(c) for c in cues if str(c).strip()], float(total_dur_sec)
    if not clean: return []
    if len(clean) == 1: return [(0.0, dur, clean[0])]
    weights = [max(1.0, sum(1.6 if ch in "，、；：—…" else (0.0 if (ch.isspace() or unicodedata.category(ch)[0] in ("P", "Z")) else (0.65 if ord(ch) < 128 else 1.0)) for ch in c)) for c in clean]
    min_d, durs = (0.75 if dur >= 0.75 * len(clean) else dur / len(clean)), [dur * (w / sum(weights)) for w in weights]
    for _ in range(len(durs)):
        deficit, free = 0.0, []
        for i, d in enumerate(durs):
            if d < min_d: deficit += min_d - d; durs[i] = min_d
            else: free.append(i)
        if deficit <= 1e-9 or not free or (sur := sum(durs[i] - min_d for i in free)) <= 1e-9: break
        for i in free: durs[i] -= deficit * ((durs[i] - min_d) / sur)
    out, cur = [], 0.0
    for i, (c, d) in enumerate(zip(clean, durs)):
        end = dur if i == len(clean) - 1 else (cur + d); out.append((cur, end, c)); cur = end
    return out


def probe_clip_stream_sig(clip_path: Path) -> dict[str, Any]:
    r = _v4_run_cmd(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,profile,width,height,pix_fmt,color_range,color_space,r_frame_rate,time_base,sample_rate,channels", "-of", "json", str(clip_path)], capture_output=True, text=True, timeout=30, check=False)
    v_sig = a_sig = None; v_meta: dict[str, str] = {}
    if r.returncode == 0:
        try:
            for st in (json.loads(r.stdout or "{}").get("streams") or []):
                if st.get("codec_type") == "video" and v_sig is None:
                    v_sig = (str(st.get("codec_name") or ""), int(st.get("width") or 0), int(st.get("height") or 0), str(st.get("pix_fmt") or ""), str(st.get("r_frame_rate") or ""))
                    v_meta = {k: str(st.get(k) or "") for k in ("profile", "color_range", "color_space", "time_base")}
                elif st.get("codec_type") == "audio" and a_sig is None:
                    a_sig = (str(st.get("codec_name") or ""), int(st.get("sample_rate") or 0), int(st.get("channels") or 0))
        except Exception: pass
    return {"video": v_sig, "audio": a_sig, "video_meta": v_meta}


def _is_selective_keep_conformant(sig: dict[str, Any], *, target_w: int, target_h: int, target_fps: int, target_timescale: int) -> bool:
    m = sig.get("video_meta") if isinstance(sig.get("video_meta"), dict) else {}
    return sig.get("video") == ("h264", int(target_w), int(target_h), "yuv420p", f"{int(target_fps)}/1") and m.get("profile") == "High" and m.get("color_range") == "tv" and m.get("color_space") == "bt709" and m.get("time_base") == f"1/{int(target_timescale)}"


def verify_mp4_3point_decode(mp4_path: Path, duration_sec: float) -> bool:
    if not mp4_path.is_file() or duration_sec <= 0.0: return False
    return all((r := _v4_run_cmd(["ffmpeg", "-v", "error", "-ss", f"{ss:.3f}", "-t", "2", "-i", str(mp4_path), "-f", "null", "-"], capture_output=True, text=True, timeout=45, check=False)).returncode == 0 and not (r.stderr or "").strip() for ss in (0.0, max(0.0, duration_sec * 0.5), max(0.0, duration_sec - 3.0)))


def _is_video_copy_stderr_acceptable(stderr: str, clip_count: int) -> tuple[bool, int]:
    non_mono = 0
    for ln in (stderr or "").splitlines():
        low = ln.strip().lower()
        if not low: continue
        if any(t in low for t in ("reserved bit", "channel element", "corrupt", "invalid data", "error")): return False, non_mono
        if "non-monotonic dts" in low: non_mono += 1; continue
        if "incorrect timestamps" in low: return False, non_mono
    return non_mono <= max(6, 3 * max(1, int(clip_count))), non_mono


def trim_video_and_srt(
    src_mp4: Path, src_srt_text: str, trim_start: float, trim_end: float | None, dst_mp4: Path, *,
    target_fps: int = TARGET_FPS, target_timescale: int = TARGET_TIMESCALE, target_sample_rate: int = TARGET_SAMPLE_RATE,
    probe_duration_fn: Callable[[Path], float] | None = None, parse_srt_fn: Callable[[str], list[tuple[int, int, list[str]]]] | None = None,
    format_ts_fn: Callable[[int], str] | None = None, snap_end_fn: Callable[[Path, float], tuple[float, dict[str, Any]]] | None = None,
    verify_tail_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> tuple[Path, str, float, dict[str, Any]]:
    import audio_baseline  # type: ignore[import-not-found]
    probe_dur, parse_srt, fmt_ts = probe_duration_fn or _probe_media_duration_sec, parse_srt_fn or _parse_srt_cues, format_ts_fn or _format_srt_ts
    raw_dur = probe_dur(src_mp4); ts = max(0.0, float(trim_start or 0.0))
    te = min(raw_dur, float(trim_end) if (trim_end is not None and trim_end > 0) else raw_dur)
    if te <= ts + 1.0: raise ValueError(f"Invalid trim window [{ts}, {te}] for {src_mp4} (dur={raw_dur})")
    if ts <= 0.01 and te >= raw_dur - 0.05: return src_mp4, src_srt_text, raw_dur, {"trimmed": False, "raw_dur": round(raw_dur, 3)}
    snap_audit: dict[str, Any] = {"trimmed": True, "requested_end_sec": round(te, 3), "snapped_end_sec": round(te, 3)}
    if te < raw_dur - 0.10:
        te, sm = (snap_end_fn or (lambda p, x: audio_baseline.snap_trim_end_to_silence_valley(p, x, media_duration_sec=probe_dur(p))))(src_mp4, te); snap_audit.update(sm)
    cd = te - ts
    vf = (["fade=t=in:st=0:d=0.25"] if ts > 0.05 else []) + ([f"fade=t=out:st={max(0.05, cd - 0.25):.3f}:d=0.25", "tpad=stop_mode=clone:stop_duration=0.18"] if te < raw_dur - 0.05 else [])
    af = (["afade=t=in:st=0:d=0.20"] if ts > 0.05 else []) + ([f"afade=t=out:st={max(0.05, cd - 0.14):.3f}:d=0.14", "apad=pad_dur=0.18"] if te < raw_dur - 0.05 else [])
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.3f}", "-to", f"{te:.3f}", "-i", str(src_mp4), *(["-vf", ",".join(vf)] if vf else []), *(["-af", ",".join(af)] if af else []), "-c:v", "libx264", "-profile:v", "high", "-level:v", "3.1", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-r", str(target_fps), "-video_track_timescale", str(target_timescale), "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k", "-movflags", "+faststart", str(dst_mp4)]
    _v4_run_cmd(cmd, check=True, timeout=300)
    if te < raw_dur - 0.05: snap_audit["tail_gate"] = (verify_tail_fn or (lambda p: audio_baseline.verify_trim_tail_no_speech_bleed(p, tail_window_sec=0.75, media_duration_sec=probe_dur(p))))(dst_mp4)
    ts_ms, te_ms, blocks = int(round(ts * 1000)), int(round(te * 1000)), []
    for s_ms, e_ms, body in parse_srt(src_srt_text):
        if e_ms > ts_ms and s_ms < te_ms and (ne := min(te_ms - ts_ms, e_ms - ts_ms)) > (ns := max(0, s_ms - ts_ms)):
            blocks.append(f"{len(blocks)+1}\n{fmt_ts(ns)} --> {fmt_ts(ne)}\n" + "\n".join(body))
    return dst_mp4, ("\n\n".join(blocks) + ("\n" if blocks else "")), probe_dur(dst_mp4), snap_audit


_esc_ff = lambda p: str(p.resolve()).replace("'", "'\\''")


def concat_segments_robust(clip_paths: list[Path], out_mp4: Path, work_dir: Path, *, target_w: int = TARGET_W, target_h: int = TARGET_H, target_fps: int = TARGET_FPS, target_timescale: int | None = None, target_sample_rate: int = TARGET_SAMPLE_RATE, probe_duration_fn: Callable[[Path], float] | None = None) -> str:
    re_ts = int(target_timescale) if (target_timescale and int(target_timescale) > 0) else (512 * int(target_fps))
    probe_dur = probe_duration_fn or _probe_media_duration_sec
    list_p = work_dir / "master_concat.txt"; list_p.write_text("\n".join(f"file '{_esc_ff(p)}'" for p in clip_paths) + "\n", encoding="utf-8")
    exp_dur, sigs = sum(probe_dur(p) for p in clip_paths), [probe_clip_stream_sig(p) for p in clip_paths]
    vs, as_ = [s["video"] for s in sigs], [s["audio"] for s in sigs]
    all_v, all_a48 = bool(vs and vs[0] and all(v == vs[0] for v in vs)), bool(as_ and as_[0] and all(a == as_[0] for a in as_) and int(as_[0][1]) == int(target_sample_rate) and int(as_[0][2]) == 2)
    tmp_mp4 = out_mp4.with_name(f".{out_mp4.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}.mp4")
    a_list, vn_list, ma_p, mv_p = work_dir / "audio_concat.txt", work_dir / "video_norm_concat.txt", work_dir / "master_audio.m4a", work_dir / "master_video.mp4"
    cleanup = [a_list, vn_list, ma_p, mv_p]
    try:
        if all_v and all_a48:
            r = _v4_run_cmd(["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(list_p), "-c", "copy", "-movflags", "+faststart", str(tmp_mp4)], capture_output=True, text=True, timeout=300)
            ad = probe_dur(tmp_mp4) if (r.returncode == 0 and tmp_mp4.is_file()) else 0.0
            if r.returncode == 0 and not any(t in (r.stderr or "") for t in ("Non-monotonic DTS", "incorrect timestamps", "Reserved bit", "channel element")) and abs(ad - exp_dur) <= 1.2 and verify_mp4_3point_decode(tmp_mp4, ad):
                with tmp_mp4.open("rb+") as fh: os.fsync(fh.fileno())
                os.replace(tmp_mp4, out_mp4); return "lossless_copy"
            tmp_mp4.unlink(missing_ok=True)
        def _ex_wav(pair: tuple[int, Path]) -> tuple[int, Path]:
            w = work_dir / f"seg_a_{pair[0]:03d}.wav"; _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(pair[1]), "-vn", "-ar", str(target_sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(w)], check=True, timeout=180); return pair[0], w
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(clip_paths)))) as ex: wavs = dict(ex.map(_ex_wav, enumerate(clip_paths)))
        cleanup.extend(wavs.values()); a_list.write_text("\n".join(f"file '{_esc_ff(wavs[i])}'" for i in range(len(clip_paths))) + "\n", encoding="utf-8")
        _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(a_list), "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k", str(ma_p)], check=True, timeout=600)
        mode, v_ok = "video_copy_audio_normalized", False
        if all_v:
            rv = _v4_run_cmd(["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(list_p), "-an", "-c:v", "copy", str(mv_p)], capture_output=True, text=True, timeout=300)
            vd = probe_dur(mv_p) if (rv.returncode == 0 and mv_p.is_file()) else 0.0
            ok_e, nm = _is_video_copy_stderr_acceptable(rv.stderr or "", len(clip_paths))
            v_ok = rv.returncode == 0 and ok_e and abs(vd - exp_dur) <= 1.2 and (nm == 0 or verify_mp4_3point_decode(mv_p, vd))
        if not v_ok:
            mv_p.unlink(missing_ok=True); enc_name, enc_args = _select_h264_video_encoder()
            def _re_v(pair: tuple[int, Path]) -> tuple[int, Path]:
                sv = work_dir / f"seg_v_{pair[0]:03d}.mp4"
                _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(pair[1]), "-an", "-vf", f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,scale=out_range=limited:out_color_matrix=bt709,format=yuv420p", *enc_args, "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-r", str(target_fps), "-video_track_timescale", str(re_ts), str(sv)], check=True, timeout=300)
                return pair[0], sv
            todo = list(enumerate(clip_paths)) if all_v else [(i, p) for i, p in enumerate(clip_paths) if not _is_selective_keep_conformant(sigs[i], target_w=target_w, target_h=target_h, target_fps=target_fps, target_timescale=re_ts)]
            re_map: dict[int, Path] = {}
            if todo:
                with ThreadPoolExecutor(max_workers=min(3, max(1, len(todo)))) as ex: re_map.update(ex.map(_re_v, todo))
                cleanup.extend(re_map.values())
            vn_list.write_text("\n".join(f"file '{_esc_ff(re_map.get(i) or cp)}'" for i, cp in enumerate(clip_paths)) + "\n", encoding="utf-8")
            sel = (not all_v) and len(re_map) < len(clip_paths)
            rv_s = _v4_run_cmd(["ffmpeg", "-y", "-v", "warning", "-f", "concat", "-safe", "0", "-i", str(vn_list), "-an", "-c:v", "copy", str(mv_p)], capture_output=True, text=True, timeout=300)
            vsd = probe_dur(mv_p) if (rv_s.returncode == 0 and mv_p.is_file()) else 0.0
            if sel and rv_s.returncode == 0 and _is_video_copy_stderr_acceptable(rv_s.stderr or "", len(clip_paths))[0] and abs(vsd - exp_dur) <= 1.2 and verify_mp4_3point_decode(mv_p, vsd): mode = f"{enc_name}_selective_audio_normalized"
            else:
                if sel:
                    mv_p.unlink(missing_ok=True); rem = [(i, p) for i, p in enumerate(clip_paths) if i not in re_map]
                    if rem:
                        with ThreadPoolExecutor(max_workers=min(3, max(1, len(rem)))) as ex: re_map.update(ex.map(_re_v, rem))
                        cleanup.extend(re_map.values())
                    vn_list.write_text("\n".join(f"file '{_esc_ff(re_map[i])}'" for i in range(len(clip_paths))) + "\n", encoding="utf-8")
                    _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(vn_list), "-an", "-c:v", "copy", str(mv_p)], check=True, timeout=300)
                elif rv_s.returncode != 0: raise RuntimeError(f"video concat failed: {rv_s.stderr}")
                mode = f"{enc_name}_audio_normalized"
        _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(mv_p), "-i", str(ma_p), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy", "-movflags", "+faststart", str(tmp_mp4)], check=True, timeout=300)
        ad = probe_dur(tmp_mp4)
        if abs(ad - exp_dur) > 1.5: raise RuntimeError(f"concat_duration_mismatch: expected={exp_dur:.2f}s actual={ad:.2f}s mode={mode}")
        if not verify_mp4_3point_decode(tmp_mp4, ad): raise RuntimeError(f"concat_3point_decode_failed: mode={mode}")
        with tmp_mp4.open("rb+") as fh: os.fsync(fh.fileno())
        os.replace(tmp_mp4, out_mp4); return mode
    finally:
        tmp_mp4.unlink(missing_ok=True)
        for p in cleanup: p.unlink(missing_ok=True)


def _seam_windows(work: dict[str, Any], manifest: dict[str, Any], total_dur: float) -> list[tuple[str, float, float, float, float, float]]:
    st = work.get("structure") if isinstance(work.get("structure"), dict) else {}
    ic, oc, sc, mc = st.get("intro") or {}, st.get("outro") or {}, list(st.get("chapters") or []), [c for c in (manifest.get("chapters") or []) if isinstance(c, dict)]
    has_i, has_o, out = bool(ic.get("enabled") and ic.get("narration_lines")), bool(oc.get("enabled") and oc.get("narration_lines")), []
    if has_i and len(mc) >= 2 and sc:
        ie = float(mc[1].get("start_sec") or 0.0); tc = sc[0].get("transition_card") if isinstance(sc[0].get("transition_card"), dict) else {}
        cd = float(tc.get("duration_sec") or 2.8) if tc.get("enabled", True) else 0.0
        if ie >= 2.0 and (total_dur - (ie + cd)) >= 4.0:
            c1s = ie + cd + 0.3; out.append(("intro", ie, max(0.0, ie - 11.0), min(10.5, ie), c1s, min(11.0, max(2.0, total_dur - c1s - 0.5))))
    if has_o and len(mc) >= (3 if has_i else 2):
        os_ = float(mc[-1].get("start_sec") or 0.0)
        if os_ >= 4.0 and (total_dur - os_) >= 2.0: out.append(("outro", os_, max(0.0, os_ - 11.0), min(10.5, os_), os_ + 0.3, min(11.0, max(1.8, total_dur - os_ - 0.6))))
    return out


def level_remastered_intro_outro_seams(cleaned_f32: Any, sr: int, clean_wav: Path, work: dict[str, Any], manifest: dict[str, Any], total_dur: float, vng: Any, *, measure_lufs_fn: Callable[[Path, float, float], float]) -> dict[str, float]:
    import numpy as np  # type: ignore[import-not-found]
    trims, n_tot, fn = {}, int(cleaned_f32.shape[0]), max(64, int(round(0.20 * sr)))
    for kind, bnd, s1, d1, s2, d2 in _seam_windows(work, manifest, total_dur):
        diff = measure_lufs_fn(clean_wav, s2, d2) - measure_lufs_fn(clean_wav, s1, d1)
        if kind == "outro": diff = -diff
        if abs(diff) <= 0.75: continue
        tdb = max(-4.0, min(4.0, float(diff))); g = float(10.0 ** (tdb / 20.0)); ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fn, dtype=np.float32)))
        if kind == "intro" and (ei := min(n_tot, int(round(bnd * sr)))) > fn:
            env = np.ones(ei, np.float32) * g; env[-fn:] = g + (1.0 - g) * ramp
            cleaned_f32[:ei] *= (env[:, None] if cleaned_f32.ndim == 2 else env); trims["intro_db"] = round(tdb, 3)
        elif kind == "outro" and (n_tot - (si := max(0, min(n_tot, int(round(bnd * sr)))))) > fn:
            env = np.ones(n_tot - si, np.float32) * g; env[:fn] = 1.0 + (g - 1.0) * ramp
            cleaned_f32[si:] *= (env[:, None] if cleaned_f32.ndim == 2 else env); trims["outro_db"] = round(tdb, 3)
    if trims: np.clip(cleaned_f32, -0.89125, 0.89125, out=cleaned_f32); vng._write_wav_pcm16_atomic(clean_wav, cleaned_f32, sr)
    return trims


def verify_remastered_master_seams(master_mp4: Path, work: dict[str, Any], manifest: dict[str, Any], total_dur: float, *, measure_lufs_fn: Callable[[Path, float, float], float], max_delta_lufs: float = MAX_SEAM_LUFS_DELTA) -> list[dict[str, Any]]:
    import audio_baseline  # type: ignore[import-not-found]
    checks = [("intro_to_ch01" if k == "intro" else "last_ch_to_outro", measure_lufs_fn(master_mp4, s1, d1), measure_lufs_fn(master_mp4, s2, d2)) for k, _, s1, d1, s2, d2 in _seam_windows(work, manifest, total_dur)]
    return audio_baseline.verify_audio_seam_continuity(checks, max_delta_lufs=max_delta_lufs) if checks else list(manifest.get("audio_seam_report") or [])


def remaster_mp4_audio_lossless_video(master_mp4: Path, tmp_mp4: Path, work: dict[str, Any], manifest: dict[str, Any], *, target_sample_rate: int = TARGET_SAMPLE_RATE, measure_lufs_fn: Callable[[Path, float, float], float], probe_duration_fn: Callable[[Path], float] | None = None, max_delta_lufs: float = MAX_SEAM_LUFS_DELTA) -> tuple[float, list[dict[str, Any]], dict[str, Any]]:
    import voice_noise_guard as vng  # type: ignore[import-not-found]
    probe_dur = probe_duration_fn or _probe_media_duration_sec; old_dur = probe_dur(master_mp4)
    with tempfile.TemporaryDirectory(prefix="opl_omnibus_denoise_") as td:
        rw, cw = Path(td) / "raw_48k.wav", Path(td) / "clean_48k.wav"
        _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(master_mp4), "-vn", "-ar", str(target_sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(rw)], check=True, timeout=300)
        af32, sr = vng._read_wav_f32(rw); cl, rep = vng.denoise_mixed_program_waveform(af32, sr); vng._write_wav_pcm16_atomic(cw, cl, sr)
        if (tr := level_remastered_intro_outro_seams(cl, sr, cw, work, manifest, old_dur, vng, measure_lufs_fn=measure_lufs_fn)): rep = {**rep, "seam_level_trim_db": tr}
        _v4_run_cmd(["ffmpeg", "-y", "-v", "error", "-i", str(master_mp4), "-i", str(cw), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-ar", str(target_sample_rate), "-ac", "2", "-b:a", "192k", "-movflags", "+faststart", str(tmp_mp4)], check=True, timeout=300)
    if abs((nd := probe_dur(tmp_mp4)) - old_dur) > 0.08: raise RuntimeError(f"Duration conservation failed: old={old_dur:.3f}s new={nd:.3f}s")
    return nd, verify_remastered_master_seams(tmp_mp4, work, manifest, nd, measure_lufs_fn=measure_lufs_fn, max_delta_lufs=max_delta_lufs), rep
