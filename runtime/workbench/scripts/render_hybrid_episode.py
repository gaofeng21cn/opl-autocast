#!/usr/bin/env python3
"""Unified Layered Multi-Engine Compositor (`render_hybrid_episode.py` v3.0).

Implements the 4-step `autocast_storyboard/v3` layered composition pipeline via `opl-renderd` v0.7.0:
  - Step A: Parallel Shot Base + Lossless Alpha Overlays (`qtrle` `.mov`, ordered by `z_index` & `t_offset`,
            supporting `papercut_theatre` `time_offset_sec` slicing with ZERO `source_video` pre-render)
  - Step B: Timeline Concat or Frame-Compensated `xfade` Transitions (`total_frames` drift `<= 1` frame)
  - Step C: Unified Stage Chrome (`stage_chrome.mjs` streaming raw RGBA pipe -> single-pass FFmpeg overlay
            + AAC audio muxing -> atomic file replace; preserves `legacy_inset` `crop + vstack=inputs=2`)
  - Step D: `opl.autocast.hybrid_render_report.v3` + optional 50-Pt Visual/Motion QA (`anti_ppt_gate`)
"""

from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SHARED_ENGINES_DIR = SCRIPT_DIR.parents[1] / "engines" / "shared"
for _p in (SCRIPT_DIR, SHARED_ENGINES_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from engine_registry import DEFAULT_ENGINE_ID, discover_engines
from theme_tokens import (
    DEFAULT_THEME_PRESET,
    load_director_routing,
    resolve_sandboxed_script_path,
    resolve_shot_engine,
    resolve_theme_tokens,
)

STAGE_CHROME_MJS = SHARED_ENGINES_DIR / "stage_chrome.mjs"
STAGE_CHROME_SEMVER = "3.0.0"
WORKBENCH_DIR = SCRIPT_DIR.parent
ALLOWED_XFADE_TYPES = {"fade", "wipeleft", "slideleft", "smoothleft"}


def _resolve_stage_plugins_versions(
    all_engines_used: set[str],
    chrome_preset: str,
    local_registry: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Resolve independent SemVer map for every stage plugin used in a render."""
    out: dict[str, str] = {}
    for eng_id in sorted(all_engines_used):
        eid = str(eng_id or "").strip()
        if not eid:
            continue
        reg_entry = local_registry.get(eid) if isinstance(local_registry, dict) else None
        raw_ver = str((reg_entry or {}).get("semver") or "").strip()
        if not raw_ver:
            if eid == DEFAULT_ENGINE_ID:
                raw_ver = "2.7.0"
            elif eid == "paper_theatre":
                raw_ver = "2.2.0"
            else:
                raw_ver = "3.0.0"
        out[eid] = raw_ver
    if chrome_preset in ("papercut_walnut", "editorial_clean", "clinical_minimal"):
        out["stage_chrome"] = STAGE_CHROME_SEMVER
    return out


def _expand(val: Any) -> Any:
    if isinstance(val, str) and "$" in val:
        return os.path.expandvars(val)
    if isinstance(val, dict):
        return {k: _expand(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_expand(x) for x in val]
    return val


def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _terminate_pgid(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(timeout=2.0)
    except Exception:
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass


def _run_checked_pgid(cmd: list[str], *, timeout_sec: float = 480.0, env: dict[str, str] | None = None) -> None:
    proc = subprocess.Popen(
        cmd,
        stdin=_V4_DEVNULL,
        stdout=_V4_PIPE,
        stderr=_V4_PIPE,
        text=True,
        env=env,
        start_new_session=(os.name == "posix"),
    )
    try:
        _out, err = proc.communicate(timeout=timeout_sec)
    except _v4_timeout_err as exc:
        _terminate_pgid(proc)
        raise RuntimeError(f"Subprocess timed out after {timeout_sec}s: {cmd[0]}") from exc
    except BaseException:
        _terminate_pgid(proc)
        raise
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd[:6])} | stderr={err.strip()[:1200]}")


def probe_audio_duration(audio_path: Path) -> float:
    out = _v4_chk_out(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path),
        ],
        text=True,
        timeout=30,
    ).strip()
    dur = float(out)
    if dur <= 0:
        raise ValueError(f"Invalid audio duration: {dur}")
    return dur


def probe_video_frame_count_and_duration(video_path: Path, fps: int) -> tuple[int, float]:
    out = _v4_chk_out(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-count_frames", "-show_entries", "stream=nb_read_frames,duration:format=duration",
            "-of", "json", str(video_path),
        ],
        text=True,
        timeout=30,
    )
    doc = json.loads(out)
    streams = doc.get("streams") or [{}]
    st0 = streams[0] if streams else {}
    dur_raw = st0.get("duration") or (doc.get("format") or {}).get("duration") or 0.0
    dur = float(dur_raw)
    nb_raw = st0.get("nb_read_frames")
    frames = int(nb_raw) if nb_raw is not None and str(nb_raw).isdigit() else max(1, round(dur * fps))
    return frames, dur


def compute_shot_frame_spans(shots: list[dict[str, Any]], total_frames: int, fps: int) -> list[dict[str, Any]]:
    """Convert shot timings into contiguous integer frame spans summing exactly to `total_frames`."""
    if not shots:
        raise ValueError("storyboard has no shots")
    spans: list[dict[str, Any]] = []
    has_explicit_times = all("t_start" in s and "t_end" in s for s in shots)
    if has_explicit_times:
        raw_end = float(shots[-1]["t_end"])
        target_dur = total_frames / float(fps)
        scale = (target_dur / raw_end) if raw_end > 0 else 1.0
        cur_f = 0
        for i, shot in enumerate(shots):
            if i == len(shots) - 1:
                end_f = total_frames
            else:
                end_f = max(cur_f + 1, min(total_frames - (len(shots) - 1 - i), round(float(shot["t_end"]) * scale * fps)))
            frames = max(1, end_f - cur_f)
            spans.append({
                "index": i,
                "shot": shot,
                "frame_start": cur_f,
                "frame_end": end_f,
                "frames": frames,
                "t_start": cur_f / float(fps),
                "duration": frames / float(fps),
            })
            cur_f = end_f
    else:
        cur_f = 0
        for i, shot in enumerate(shots):
            end_f = total_frames if i == len(shots) - 1 else round((i + 1) * total_frames / len(shots))
            frames = max(1, end_f - cur_f)
            spans.append({
                "index": i,
                "shot": shot,
                "frame_start": cur_f,
                "frame_end": cur_f + frames,
                "frames": frames,
                "t_start": cur_f / float(fps),
                "duration": frames / float(fps),
            })
            cur_f += frames
    assert sum(s["frames"] for s in spans) == total_frames
    return spans


def plan_timeline_transitions(spans: list[dict[str, Any]], fps: int) -> list[dict[str, Any]]:
    """Compute clamped `xfade` durations and exact overlap frame extensions on preceding shots.

    Extending shot `i - 1` by `overlap_frames` ensures `xfade` at `offset = spans[i]['t_start']`
    yields zero cumulative frame drift (`<= 1` frame across the entire episode).
    """
    transitions: list[dict[str, Any]] = []
    for sp in spans:
        sp["tail_overlap_frames"] = 0

    for i, sp in enumerate(spans):
        if i == 0:
            transitions.append({"shot_index": 0, "type": "cut", "duration": 0.0, "overlap_frames": 0, "offset_sec": 0.0})
            continue
        raw_tr = sp["shot"].get("transition_in")
        if not isinstance(raw_tr, dict):
            transitions.append({"shot_index": i, "type": "cut", "duration": 0.0, "overlap_frames": 0, "offset_sec": sp["t_start"]})
            continue
        ttype = str(raw_tr.get("type") or "cut").strip()
        raw_dur = float(raw_tr.get("duration") if raw_tr.get("duration") is not None else 0.25)
        if ttype == "cut" or ttype not in ALLOWED_XFADE_TYPES or raw_dur <= 0.0:
            transitions.append({"shot_index": i, "type": "cut", "duration": 0.0, "overlap_frames": 0, "offset_sec": sp["t_start"]})
            continue

        prev_dur = float(spans[i - 1]["duration"])
        cur_dur = float(sp["duration"])
        upper_cap = min(0.50, max(0.0, 0.249 * min(prev_dur, cur_dur)))
        if upper_cap < (1.0 / float(fps)):
            transitions.append({"shot_index": i, "type": "cut", "duration": 0.0, "overlap_frames": 0, "offset_sec": sp["t_start"]})
            continue
        clamped = min(upper_cap, max(min(0.12, upper_cap), raw_dur))
        ov_frames = max(1, round(clamped * fps))
        eff_dur = ov_frames / float(fps)
        spans[i - 1]["tail_overlap_frames"] = ov_frames
        transitions.append({
            "shot_index": i,
            "type": ttype,
            "duration": round(eff_dur, 6),
            "overlap_frames": ov_frames,
            "offset_sec": round(float(sp["t_start"]), 6),
        })
    return transitions


def post_render_local(renderd_url: str, payload: dict[str, Any], timeout_s: int = 480) -> dict[str, Any]:
    url = renderd_url.rstrip("/") + "/render-local"
    headers = {"Content-Type": "application/json"}
    tok = _v4_cfg_get('renderd_token', "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"opl-renderd HTTP {exc.code}: {body[:1200]}") from exc


def probe_renderd_engines(renderd_url: str) -> dict[str, dict[str, Any]] | None:
    url = renderd_url.rstrip("/") + "/healthz"
    try:
        with urllib.request.urlopen(url, timeout=1.8) as resp:
            if resp.status == 200:
                doc = json.loads(resp.read().decode("utf-8"))
                if isinstance(doc.get("engines"), dict):
                    return {str(k): dict(v) for k, v in doc["engines"].items() if isinstance(v, dict)}
    except Exception:
        return None
    return None


def make_silent_wav(path: Path, duration: float) -> None:
    _run_checked_pgid(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{duration:.6f}", "-c:a", "pcm_s16le", str(path),
        ],
        timeout_sec=30.0,
    )


def _find_node_bin() -> str:
    env_node = _v4_cfg_get('node_bin', "").strip()
    if env_node and Path(env_node).is_file():
        return env_node
    hb = Path("/opt/homebrew/bin/node")
    if hb.is_file():
        return str(hb)
    return shutil.which("node") or "node"


def _validate_shot_sandbox_scripts(
    engine_id: str,
    params: dict[str, Any],
    project_root: Path,
    local_registry: dict[str, dict[str, Any]],
) -> None:
    eng_info = local_registry.get(engine_id)
    raw_edir = (eng_info.get("engine_dir") or eng_info.get("dir")) if isinstance(eng_info, dict) else None
    eng_dir = Path(str(raw_edir)) if raw_edir else None
    sc = params.get("scene_script")
    if isinstance(sc, str) and sc.strip():
        allowed = (".py",) if engine_id == "manim_mechanism" else (".mjs", ".js")
        resolve_sandboxed_script_path(sc, project_root, eng_dir, must_exist=True, allowed_suffixes=allowed)
    sdeck = params.get("scene_deck")
    if isinstance(sdeck, dict) and isinstance(sdeck.get("scenes"), list):
        for scene_obj in sdeck["scenes"]:
            if isinstance(scene_obj, dict) and scene_obj.get("kind") == "custom_module":
                mpath = str(scene_obj.get("module_path") or "").strip()
                resolve_sandboxed_script_path(
                    mpath,
                    project_root,
                    eng_dir,
                    must_exist=True,
                    allowed_suffixes=(".mjs", ".js"),
                )


def _resolve_chrome_subtitle_sources(
    sb: dict[str, Any],
    project_root: Path,
    cues_json_arg: Path | None,
    subtitles_srt_arg: Path | None,
) -> tuple[str | None, str | None]:
    cues_cand: Path | None = None
    if cues_json_arg and cues_json_arg.is_file():
        cues_cand = cues_json_arg
    elif sb.get("cues_path"):
        raw_c = Path(str(_expand(sb["cues_path"])))
        cand = raw_c if raw_c.is_absolute() else (project_root / raw_c)
        if cand.is_file():
            cues_cand = cand.resolve()
    else:
        for rel in ("score.json", "captions.json"):
            fp = project_root / rel
            if fp.is_file():
                try:
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(doc, dict) and any(isinstance(doc.get(k), list) and doc.get(k) for k in ("cues", "subtitles", "segments")):
                        cues_cand = fp.resolve()
                        break
                except Exception:
                    pass

    srt_cand: Path | None = None
    if subtitles_srt_arg and subtitles_srt_arg.is_file():
        srt_cand = subtitles_srt_arg
    elif sb.get("subtitles_srt"):
        raw_s = Path(str(_expand(sb["subtitles_srt"])))
        cand = raw_s if raw_s.is_absolute() else (project_root / raw_s)
        if cand.is_file():
            srt_cand = cand.resolve()
    else:
        for rel in ("subtitles.srt", "audio/subtitles.srt", "captions.srt"):
            fp = project_root / rel
            if fp.is_file():
                srt_cand = fp.resolve()
                break

    return (str(cues_cand) if cues_cand else None, str(srt_cand) if srt_cand else None)


def _composite_shot_overlays(
    base_mp4: Path,
    overlay_items: list[dict[str, Any]],
    out_mp4: Path,
    *,
    width: int,
    height: int,
    fps: int,
    frames: int,
) -> None:
    """Composite sorted transparent `.mov` overlays onto `base_mp4` by `z_index` and `t_offset`."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(base_mp4)]
    for item in overlay_items:
        cmd.extend(["-i", str(item["mov_path"])])

    fc_parts: list[str] = [f"[0:v]scale={width}:{height},fps={fps},setsar=1[base0]"]
    cur_label = "base0"
    for idx, item in enumerate(overlay_items):
        in_idx = idx + 1
        ov_lbl = f"ov{idx}"
        nxt_lbl = f"base{idx + 1}"
        t_off = max(0.0, float(item["t_offset"]))
        t_end = t_off + max(0.04, float(item["duration"]))
        fc_parts.append(f"[{in_idx}:v]format=rgba,scale={width}:{height},setpts=PTS-STARTPTS+{t_off:.6f}/TB[{ov_lbl}]")
        fc_parts.append(
            f"[{cur_label}][{ov_lbl}]overlay=x=0:y=0:eof_action=pass:format=auto:"
            f"enable='between(t,{t_off:.4f},{t_end:.4f})'[{nxt_lbl}]"
        )
        cur_label = nxt_lbl

    cmd.extend([
        "-filter_complex", ";".join(fc_parts),
        "-map", f"[{cur_label}]",
        "-frames:v", str(frames),
        "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ])
    _run_checked_pgid(cmd, timeout_sec=300.0)


def _normalize_shot_clip_frame_count(
    clip_path: Path,
    *,
    expected_frames: int,
    width: int,
    height: int,
    fps: int,
) -> None:
    """Guarantee a rendered shot clip contains exactly `expected_frames` before concat/xfade."""
    actual_frames, _ = probe_video_frame_count_and_duration(clip_path, fps)
    if actual_frames == expected_frames:
        return
    min_ok = max(1, int(expected_frames * 0.5))
    if actual_frames <= 0 or actual_frames < min_ok:
        raise RuntimeError(
            f"Shot clip {clip_path.name} severely short ({actual_frames} < 50% of {expected_frames} frames)"
        )
    pad_sec = max(0.25, (max(0, expected_frames - actual_frames) + 4) / float(fps))
    norm_out = clip_path.with_name(f".{clip_path.stem}.norm.{os.getpid()}.{uuid.uuid4().hex[:6]}.mp4")
    try:
        _run_checked_pgid([
            "ffmpeg", "-v", "error", "-y",
            "-i", str(clip_path),
            "-vf", f"scale={width}:{height},fps={fps},tpad=stop_mode=clone:stop_duration={pad_sec:.3f},setsar=1",
            "-frames:v", str(expected_frames),
            "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
            str(norm_out),
        ], timeout_sec=180.0)
        os.replace(norm_out, clip_path)
    finally:
        norm_out.unlink(missing_ok=True)


def _assemble_timeline_video(
    clip_paths: list[Path],
    transitions: list[dict[str, Any]],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    total_frames: int,
) -> tuple[Path, bool]:
    """Step B: Return `(timeline_input_path, is_concat_demuxer)`.

    If all transitions are `cut`, returns `(concat.txt, True)` so Step C consumes it directly with zero extra pass.
    If any `xfade` transition exists, renders the frame-compensated `xfade` timeline MP4 and returns `(xfade_mp4, False)`.
    """
    has_xfade = any(tr["type"] != "cut" and tr["overlap_frames"] > 0 for tr in transitions[1:])
    if not has_xfade:
        concat_mp4 = work_dir / "timeline_concat.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y"]
        for cp in clip_paths:
            cmd.extend(["-i", str(cp)])
        fc_parts: list[str] = []
        in_pads: list[str] = []
        for idx in range(len(clip_paths)):
            fc_parts.append(
                f"[{idx}:v]scale={width}:{height},fps={fps},format=yuv420p,setsar=1,settb=AVTB,setpts=PTS-STARTPTS[s{idx}]"
            )
            in_pads.append(f"[s{idx}]")
        fc_parts.append(
            f"{''.join(in_pads)}concat=n={len(clip_paths)}:v=1:a=0,"
            f"fps={fps},tpad=stop_mode=clone:stop_duration=0.25,setpts=PTS-STARTPTS[vout]"
        )
        cmd.extend([
            "-filter_complex", ";".join(fc_parts),
            "-map", "[vout]",
            "-frames:v", str(total_frames),
            "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-video_track_timescale", "12288",
            str(concat_mp4),
        ])
        _run_checked_pgid(cmd, timeout_sec=480.0)
        return concat_mp4, False

    xfade_mp4 = work_dir / "timeline_xfade.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y"]
    for cp in clip_paths:
        cmd.extend(["-i", str(cp)])

    fc_parts: list[str] = []
    for idx in range(len(clip_paths)):
        fc_parts.append(f"[{idx}:v]scale={width}:{height},fps={fps},format=yuv420p,setsar=1,settb=AVTB[s{idx}]")

    cur_lbl = "s0"
    for idx in range(1, len(clip_paths)):
        tr = transitions[idx]
        nxt_lbl = f"xf{idx}"
        if tr["type"] != "cut" and tr["overlap_frames"] > 0:
            fc_parts.append(
                f"[{cur_lbl}][s{idx}]xfade=transition={tr['type']}:"
                f"duration={tr['duration']:.6f}:offset={tr['offset_sec']:.6f}[{nxt_lbl}]"
            )
        else:
            fc_parts.append(f"[{cur_lbl}][s{idx}]concat=n=2:v=1:a=0[{nxt_lbl}]")
        cur_lbl = nxt_lbl

    cmd.extend([
        "-filter_complex", ";".join(fc_parts),
        "-map", f"[{cur_lbl}]",
        "-frames:v", str(total_frames),
        "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(xfade_mp4),
    ])
    _run_checked_pgid(cmd, timeout_sec=480.0)
    return xfade_mp4, False


def _mux_with_streaming_stage_chrome(
    timeline_input: Path,
    is_concat_demuxer: bool,
    audio_path: Path,
    output_path: Path,
    chrome_cfg_path: Path | None,
    *,
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    duration: float,
    subtitles_ass: Path | None,
) -> None:
    """Step C: Stream `stage_chrome.mjs --raw-rgba` directly into FFmpeg + single-pass AAC mux -> atomic replace."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = output_path.with_name(f".{output_path.name}.commit.lock")
    lock_fh = lock_path.open("a+", encoding="utf-8")
    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
    temp_out = output_path.with_name(f".{output_path.stem}.hybrid.{os.getpid()}.{uuid.uuid4().hex[:6]}.mp4")
    ff_cmd = ["ffmpeg", "-v", "error", "-y"]
    if is_concat_demuxer:
        ff_cmd.extend(["-f", "concat", "-safe", "0", "-i", str(timeline_input)])
    else:
        ff_cmd.extend(["-i", str(timeline_input)])

    chrome_proc: subprocess.Popen[bytes] | None = None
    ff_proc: subprocess.Popen[bytes] | None = None
    try:
        if chrome_cfg_path is not None:
            node_bin = _find_node_bin()
            chrome_proc = subprocess.Popen(
                [node_bin, str(STAGE_CHROME_MJS), str(chrome_cfg_path), "--raw-rgba"],
                stdin=_V4_DEVNULL,
                stdout=_V4_PIPE,
                stderr=_V4_PIPE,
                start_new_session=(os.name == "posix"),
            )
            ff_cmd.extend([
                "-f", "rawvideo", "-pix_fmt", "rgba",
                "-s", f"{width}x{height}", "-r", str(fps),
                "-i", "pipe:0",
                "-i", str(audio_path),
            ])
            ass_chain = f",ass={subtitles_ass.as_posix()}" if (subtitles_ass and subtitles_ass.is_file()) else ""
            ff_cmd.extend([
                "-filter_complex",
                f"[0:v]setpts=PTS-STARTPTS,scale={width}:{height},fps={fps},tpad=stop_mode=clone:stop_duration=0.25,setsar=1[bg];"
                f"[bg][1:v]overlay=x=0:y=0:eof_action=pass:format=auto{ass_chain}[vout]",
                "-map", "[vout]", "-map", "2:a:0",
            ])
        else:
            ff_cmd.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"])
            vf_parts = ["setpts=PTS-STARTPTS", f"fps={fps}", "tpad=stop_mode=clone:stop_duration=0.25"]
            if subtitles_ass and subtitles_ass.is_file():
                vf_parts.append(f"ass={subtitles_ass.as_posix()}")
            ff_cmd.extend(["-vf", ",".join(vf_parts)])

        safe_t = max(float(duration), total_frames / float(fps) + 0.05)
        ff_cmd.extend([
            "-frames:v", str(total_frames),
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            "-t", f"{safe_t:.6f}",
            str(temp_out),
        ])

        ff_proc = subprocess.Popen(
            ff_cmd,
            stdin=(chrome_proc.stdout if chrome_proc is not None else _V4_DEVNULL),
            stdout=_V4_DEVNULL,
            stderr=_V4_PIPE,
            start_new_session=(os.name == "posix"),
        )
        if chrome_proc is not None and chrome_proc.stdout is not None:
            # Close parent's copy of pipe read-end so SIGPIPE/EOF propagates cleanly between children.
            chrome_proc.stdout.close()

        chrome_err_chunks: list[bytes] = []

        def _drain_chrome_err() -> None:
            if chrome_proc is not None and chrome_proc.stderr is not None:
                chrome_err_chunks.append(chrome_proc.stderr.read())

        t_drain = threading.Thread(target=_drain_chrome_err, daemon=True)
        t_drain.start()

        _, ff_err_b = ff_proc.communicate(timeout=480.0)
        if chrome_proc is not None:
            chrome_proc.wait(timeout=30.0)
        t_drain.join(timeout=2.0)

        chrome_rc = chrome_proc.returncode if chrome_proc is not None else 0
        if chrome_rc != 0:
            c_err = b"".join(chrome_err_chunks).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"stage_chrome.mjs failed ({chrome_rc}): {c_err[:1000]}")
        if ff_proc.returncode != 0:
            f_err = (ff_err_b or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg stage chrome mux failed ({ff_proc.returncode}): {f_err[:1200]}")

        with temp_out.open("rb") as _tf:
            os.fsync(_tf.fileno())
        os.replace(temp_out, output_path)
    except BaseException:
        _terminate_pgid(chrome_proc)
        _terminate_pgid(ff_proc)
        temp_out.unlink(missing_ok=True)
        raise
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def _run_post_composite_qa50(
    sb: dict[str, Any],
    spans: list[dict[str, Any]],
    duration: float,
    fps: int,
    project_root: Path,
    audio_path: Path,
    video_mp4: Path,
    work_dir: Path,
    qa_report_out: Path | None,
    qa_grid_out: Path | None,
) -> dict[str, Any]:
    """Step D: Run 50-Pt visual & motion QA (`anti_ppt_gate.evaluate_rendered_video_50pt`)."""
    qa_proj = work_dir / "qa_eval_proj"
    (qa_proj / "preproduction").mkdir(parents=True, exist_ok=True)
    score_shots = [
        {
            "id": str(sp["shot"].get("shot_id") or f"S{sp['index'] + 1:02d}"),
            "start": round(float(sp["t_start"]), 4),
            "end": round(float(sp["t_start"] + sp["duration"]), 4),
        }
        for sp in spans
    ]
    _atomic_write_json(
        qa_proj / "score.json",
        {
            "duration": round(duration, 4),
            "fps": fps,
            "style": {"styleId": sb.get("style_id") or "multi_engine_v3"},
            "shots": score_shots,
        },
    )
    _atomic_write_json(qa_proj / "preproduction/storyboard.json", sb)
    if (project_root / "src").is_dir():
        shutil.copytree(project_root / "src", qa_proj / "src", dirs_exist_ok=True)
    try:
        os.symlink(audio_path, qa_proj / "audio.wav")
    except OSError:
        shutil.copy2(audio_path, qa_proj / "audio.wav")

    target_rep = qa_report_out or (work_dir / "visual_review_report.json")
    qa_py = _v4_cfg_get('qa_python_bin', "").strip()
    if not qa_py:
        try:
            import numpy as _np  # noqa: F401
            from PIL import Image as _im  # noqa: F401

            from anti_ppt_gate import evaluate_rendered_video_50pt

            return evaluate_rendered_video_50pt(
                qa_proj,
                video_mp4,
                out_report_json=target_rep,
                out_grid_jpg=qa_grid_out,
            )
        except ImportError:
            qa_py = sys.executable

    cmd = [
        qa_py,
        str(SCRIPT_DIR / "anti_ppt_gate.py"),
        "--project", str(qa_proj),
        "--video", str(video_mp4),
        "--report-out", str(target_rep),
    ]
    if qa_grid_out is not None:
        cmd.extend(["--grid-out", str(qa_grid_out)])
    proc = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=180, check=False)
    if not target_rep.is_file():
        raise RuntimeError(
            f"anti_ppt_gate 50pt evaluation failed ({proc.returncode}): stderr={proc.stderr.strip()[:1000]}"
        )
    return json.loads(target_rep.read_text(encoding="utf-8"))


def render_hybrid_episode(
    storyboard_path: Path,
    audio_path: Path,
    output_path: Path,
    renderd_url: str = "http://127.0.0.1:18930",
    project_root: Path | None = None,
    report_out: Path | None = None,
    subtitles_ass: Path | None = None,
    codec: str | None = None,
    clean: bool | None = None,
    source_video: Path | None = None,
    *,
    dispatch_mode: str = "local",
    max_parallel: int | None = None,
    theme_preset: str | None = None,
    theme_tokens_override: dict[str, Any] | None = None,
    chrome_preset: str | None = None,
    cues_json: Path | None = None,
    subtitles_srt: Path | None = None,
    qa_50pt: bool = False,
    qa_report_out: Path | None = None,
    qa_grid_out: Path | None = None,
    lease_id: str | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    if dispatch_mode not in ("local", "cluster"):
        raise ValueError(f"Unsupported dispatch_mode: {dispatch_mode!r}")

    eff_max_parallel = max(
        1,
        int(
            max_parallel
            if max_parallel is not None
            else (_v4_cfg_get('hybrid_max_parallel_shots', None) or "3")
        ),
    )

    sb = json.loads(storyboard_path.read_text(encoding="utf-8"))
    fps = int(sb.get("fps") or 24)
    width = int(sb.get("width") or 1280)
    height = int(sb.get("height") or 720)
    default_engine = str(sb.get("engine_id") or DEFAULT_ENGINE_ID).strip() or DEFAULT_ENGINE_ID
    root_params = sb.get("engine_params") if isinstance(sb.get("engine_params"), dict) else {}
    series_id = str(sb.get("series_id") or "hybrid_v3")
    episode_id = str(sb.get("episode_id") or storyboard_path.stem)

    eff_project_root = (
        project_root.resolve()
        if project_root is not None
        else (
            storyboard_path.parent.parent.resolve()
            if storyboard_path.parent.name == "preproduction"
            else storyboard_path.parent.resolve()
        )
    )

    src_vid_raw = str(source_video) if source_video else str(_expand(sb.get("source_video") or ""))
    src_vid_path = Path(src_vid_raw) if src_vid_raw and Path(src_vid_raw).is_file() else None

    local_registry = discover_engines(probe_runtime=True)
    if dispatch_mode == "local":
        avail_engines = probe_renderd_engines(renderd_url)
    else:
        import renderd_cluster_client as _rcc_probe

        avail_engines = _rcc_probe.probe_cluster_engines_union() or None
    if not avail_engines:
        avail_engines = local_registry
    routes = load_director_routing()

    eff_theme_preset = str(theme_preset or sb.get("theme_preset") or DEFAULT_THEME_PRESET).strip() or DEFAULT_THEME_PRESET
    root_tokens = resolve_theme_tokens(
        eff_theme_preset,
        sb.get("theme_tokens") if isinstance(sb.get("theme_tokens"), dict) else None,
        theme_tokens_override,
    )

    uses_legacy_source_modes = any(
        str(s.get("composite_mode") or "") == "papercut_stage_inset"
        or str(s.get("engine_override") or "") in ("source_passthrough", "passthrough")
        for s in (sb.get("shots") or [])
        if isinstance(s, dict)
    )
    if chrome_preset:
        eff_chrome_preset = str(chrome_preset).strip()
    elif sb.get("chrome_preset"):
        eff_chrome_preset = str(sb["chrome_preset"]).strip()
    elif src_vid_path is not None and uses_legacy_source_modes:
        eff_chrome_preset = "legacy_inset"
    else:
        resolved_first_engines = {
            resolve_shot_engine(s, root_engine_id=default_engine, engines_availability=avail_engines, routes=routes)
            for s in (sb.get("shots") or [])
            if isinstance(s, dict)
        }
        eff_chrome_preset = "papercut_walnut" if DEFAULT_ENGINE_ID in resolved_first_engines else "editorial_clean"

    duration = probe_audio_duration(audio_path)
    total_frames = max(1, round(duration * fps))
    spans = compute_shot_frame_spans(sb["shots"], total_frames, fps)
    transitions = plan_timeline_transitions(spans, fps)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="opl_hybrid_v3_"))

    try:
        import renderd_cluster_client as rcc

        # Prepare deterministic per-shot render plans & validate all sandboxed script paths Fail-Closed up front.
        shot_plans: list[dict[str, Any]] = []
        for sp in spans:
            idx = sp["index"]
            shot = sp["shot"]
            eng_id = resolve_shot_engine(
                shot,
                root_engine_id=default_engine,
                engines_availability=avail_engines,
                routes=routes,
            )
            comp_mode = str(shot.get("composite_mode") or "full_frame").strip()
            is_inset = comp_mode == "papercut_stage_inset"
            shot_chrome_mode = str(
                shot.get("chrome_mode")
                or ("legacy_inset" if (is_inset or eff_chrome_preset == "legacy_inset") else "external")
            ).strip()

            shot_tokens = resolve_theme_tokens(
                eff_theme_preset,
                sb.get("theme_tokens") if isinstance(sb.get("theme_tokens"), dict) else None,
                theme_tokens_override,
                shot.get("theme_tokens") if isinstance(shot.get("theme_tokens"), dict) else None,
            )

            merged_params = _expand(dict(root_params))
            if isinstance(shot.get("engine_params"), dict):
                merged_params.update(_expand(shot["engine_params"]))
            if shot.get("scene_script"):
                merged_params.setdefault("scene_script", _expand(shot["scene_script"]))
            merged_params.setdefault("shot_id", shot.get("shot_id"))
            merged_params.setdefault("heading", shot.get("heading", ""))
            merged_params.setdefault("silent_read", shot.get("silent_read", ""))
            merged_params.setdefault("global_t_start", round(sp["t_start"], 4))
            merged_params.setdefault("global_duration", round(duration, 4))
            merged_params.setdefault("shot_duration", round(sp["duration"], 4))
            merged_params.setdefault("chrome_mode", shot_chrome_mode)
            if is_inset:
                merged_params["stage_inset"] = True

            shot_proj = Path(_expand(shot.get("project_root")) or eff_project_root).resolve()
            if eng_id not in ("source_passthrough", "passthrough", DEFAULT_ENGINE_ID):
                _validate_shot_sandbox_scripts(eng_id, merged_params, shot_proj, local_registry)

            render_frames = int(sp["frames"]) + int(sp["tail_overlap_frames"])
            render_duration = render_frames / float(fps)

            raw_overlays = shot.get("overlays") if isinstance(shot.get("overlays"), list) else []
            sorted_overlays: list[dict[str, Any]] = []
            for ov_i, ov in enumerate(
                sorted(
                    [o for o in raw_overlays if isinstance(o, dict)],
                    key=lambda o: float(o.get("z_index") if o.get("z_index") is not None else 1.0),
                )
            ):
                ov_eng = str(ov.get("engine_id") or "").strip()
                if not ov_eng:
                    raise ValueError(f"Shot {shot.get('shot_id')} overlay #{ov_i} missing engine_id")
                ov_t_off = max(0.0, float(ov.get("t_offset") or 0.0))
                ov_dur = float(ov.get("duration") or max(0.2, render_duration - ov_t_off))
                ov_dur = max(1.0 / float(fps), min(render_duration, ov_dur))
                ov_params = _expand(dict(ov.get("engine_params") or {}))
                if ov.get("scene_script"):
                    ov_params.setdefault("scene_script", _expand(ov["scene_script"]))
                ov_params["transparent"] = True
                ov_params["chrome_mode"] = "external"
                _validate_shot_sandbox_scripts(ov_eng, ov_params, shot_proj, local_registry)
                sorted_overlays.append({
                    "ov_index": ov_i,
                    "engine_id": ov_eng,
                    "z_index": float(ov.get("z_index") if ov.get("z_index") is not None else 1.0),
                    "t_offset": ov_t_off,
                    "duration": ov_dur,
                    "engine_params": ov_params,
                    "mov_path": work_dir / f"ov_{idx:02d}_{ov_i:02d}_{ov_eng}.mov",
                })

            # For `papercut_theatre` under `papercut_walnut`, keep `clean=False` so stage headings/tags
            # render inside y=0..556 while `stage_chrome.mjs` covers y=556..720 cleanly.
            if clean is not None:
                shot_clean = bool(clean) and not (eng_id == DEFAULT_ENGINE_ID and eff_chrome_preset == "papercut_walnut")
            else:
                shot_clean = False if (eng_id == DEFAULT_ENGINE_ID and eff_chrome_preset == "papercut_walnut") else True

            time_offset_val = float(sp["t_start"]) if eng_id == DEFAULT_ENGINE_ID else 0.0

            shot_plans.append({
                "index": idx,
                "span": sp,
                "shot": shot,
                "engine_id": eng_id,
                "comp_mode": comp_mode,
                "is_inset": is_inset,
                "chrome_mode": shot_chrome_mode,
                "theme_tokens": shot_tokens,
                "engine_params": merged_params,
                "shot_proj": shot_proj,
                "render_frames": render_frames,
                "render_duration": render_duration,
                "render_h": int(shot.get("inset_height") or 556) if is_inset else height,
                "clean": shot_clean,
                "time_offset_sec": time_offset_val,
                "overlays": sorted_overlays,
                "raw_base_mp4": work_dir / f"raw_{idx:02d}_{eng_id}.mp4",
                "seg_mp4": work_dir / f"seg_{idx:02d}_{eng_id}.mp4",
            })

        def _dispatch_single_render(
            *,
            proj_dir: Path,
            wav_path: Path,
            out_media: Path,
            eng_id: str,
            eng_params: dict[str, Any],
            tok_doc: dict[str, Any],
            w: int,
            h: int,
            clean_flag: bool,
            alpha_flag: bool,
            t_offset: float,
            label: str,
        ) -> dict[str, Any]:
            if dispatch_mode == "cluster":
                return rcc.render_shot_on_cluster(
                    proj_dir,
                    wav_path,
                    out_media,
                    fps,
                    series_id,
                    label,
                    engine_id=eng_id,
                    engine_params=eng_params,
                    theme_tokens=tok_doc,
                    width=w,
                    height=h,
                    clean=clean_flag,
                    alpha=alpha_flag,
                    time_offset_sec=t_offset,
                    codec=codec,
                    lease_id=lease_id,
                    fallback_renderd_url=renderd_url,
                )
            payload: dict[str, Any] = {
                "project_root": str(proj_dir),
                "audio": str(wav_path),
                "output": str(out_media),
                "fps": fps,
                "width": w,
                "height": h,
                "clean": clean_flag,
                "alpha": alpha_flag,
                "time_offset_sec": t_offset,
                "theme_tokens": tok_doc,
                "engine_id": eng_id,
                "engine_params": eng_params,
            }
            if codec and not alpha_flag:
                payload["codec"] = codec
            rcp = post_render_local(renderd_url, payload)
            rcp.setdefault("node_id", "local")
            return rcp

        def _execute_base_plan(plan: dict[str, Any]) -> dict[str, Any]:
            idx = plan["index"]
            sp = plan["span"]
            shot = plan["shot"]
            eng_id = plan["engine_id"]
            t_seg0 = time.monotonic()

            if eng_id in ("source_passthrough", "passthrough"):
                if not src_vid_path:
                    raise ValueError(f"Shot {shot.get('shot_id')} requests source_passthrough but no valid source_video was provided")
                _run_checked_pgid([
                    "ffmpeg", "-v", "error", "-y",
                    "-ss", f"{sp['t_start']:.6f}",
                    "-i", str(src_vid_path),
                    "-frames:v", str(plan["render_frames"]),
                    "-an",
                    "-vf", f"scale={width}:{height},fps={fps},setsar=1",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
                    str(plan["raw_base_mp4"]),
                ])
                el = round(time.monotonic() - t_seg0, 3)
                return {
                    "engine_id": "source_passthrough",
                    "engine_protocol": "passthrough",
                    "node_id": "local",
                    "elapsed_sec": el,
                    "effective_fps": round(plan["render_frames"] / max(0.05, el), 2),
                }

            seg_wav = work_dir / f"seg_{idx:02d}.wav"
            make_silent_wav(seg_wav, plan["render_duration"])
            return _dispatch_single_render(
                proj_dir=plan["shot_proj"],
                wav_path=seg_wav,
                out_media=plan["raw_base_mp4"],
                eng_id=eng_id,
                eng_params=plan["engine_params"],
                tok_doc=plan["theme_tokens"],
                w=width,
                h=plan["render_h"],
                clean_flag=plan["clean"],
                alpha_flag=False,
                t_offset=plan["time_offset_sec"],
                label=f"{episode_id}:shot_{idx:02d}_{shot.get('shot_id')}",
            )

        def _execute_overlay_plan(plan: dict[str, Any], ov: dict[str, Any]) -> dict[str, Any]:
            idx = plan["index"]
            ov_idx = ov["ov_index"]
            ov_wav = work_dir / f"ov_{idx:02d}_{ov_idx:02d}.wav"
            make_silent_wav(ov_wav, ov["duration"])
            return _dispatch_single_render(
                proj_dir=plan["shot_proj"],
                wav_path=ov_wav,
                out_media=ov["mov_path"],
                eng_id=ov["engine_id"],
                eng_params=ov["engine_params"],
                tok_doc=plan["theme_tokens"],
                w=width,
                h=plan["render_h"],
                clean_flag=True,
                alpha_flag=True,
                t_offset=0.0,
                label=f"{episode_id}:shot_{idx:02d}_ov_{ov_idx:02d}_{ov['engine_id']}",
            )

        # Step A: Parallel execution of all shot base renders + alpha overlay renders
        base_futures: dict[int, Future[dict[str, Any]]] = {}
        ov_futures: dict[tuple[int, int], Future[dict[str, Any]]] = {}
        executor = ThreadPoolExecutor(max_workers=eff_max_parallel, thread_name_prefix="opl-hybrid")
        try:
            for plan in shot_plans:
                base_futures[plan["index"]] = executor.submit(_execute_base_plan, plan)
                for ov in plan["overlays"]:
                    ov_futures[(plan["index"], ov["ov_index"])] = executor.submit(_execute_overlay_plan, plan, ov)

            base_results: dict[int, dict[str, Any]] = {}
            ov_results: dict[tuple[int, int], dict[str, Any]] = {}
            for idx_k, fut in base_futures.items():
                base_results[idx_k] = fut.result()
            for ov_k, fut in ov_futures.items():
                ov_results[ov_k] = fut.result()
        except BaseException:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)

        # Deterministic in-order per-shot composition (legacy_inset or Alpha overlays)
        shot_receipts: list[dict[str, Any]] = []
        clip_paths: list[Path] = []
        for plan in shot_plans:
            idx = plan["index"]
            sp = plan["span"]
            shot = plan["shot"]
            rcp = base_results[idx]
            cur_base = plan["raw_base_mp4"]

            if plan["overlays"]:
                ov_comp_mp4 = work_dir / f"ovcomp_{idx:02d}.mp4"
                _composite_shot_overlays(
                    cur_base,
                    plan["overlays"],
                    ov_comp_mp4,
                    width=width,
                    height=plan["render_h"],
                    fps=fps,
                    frames=plan["render_frames"],
                )
                cur_base = ov_comp_mp4

            if plan["is_inset"]:
                if not src_vid_path:
                    raise ValueError(f"Shot {shot.get('shot_id')} requests papercut_stage_inset but no valid source_video was provided")
                render_h = plan["render_h"]
                apron_h = height - render_h
                if apron_h <= 0:
                    raise ValueError(f"papercut_stage_inset requires inset_height ({render_h}) < height ({height})")
                # Legacy inset compatibility: physically discard y=0..render_h via crop + vstack=inputs=2
                _run_checked_pgid([
                    "ffmpeg", "-v", "error", "-y",
                    "-ss", f"{sp['t_start']:.6f}", "-t", f"{plan['render_duration']:.6f}", "-i", str(src_vid_path),
                    "-i", str(cur_base),
                    "-filter_complex",
                    f"[0:v]scale={width}:{height},fps={fps},crop={width}:{apron_h}:0:{render_h},setsar=1[apron];"
                    f"[1:v]scale={width}:{render_h},fps={fps},setsar=1[fg];"
                    f"[fg][apron]vstack=inputs=2[out]",
                    "-map", "[out]", "-frames:v", str(plan["render_frames"]), "-an",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
                    str(plan["seg_mp4"]),
                ])
            else:
                if cur_base != plan["seg_mp4"]:
                    os.replace(cur_base, plan["seg_mp4"])

            ov_receipts = []
            for ov in plan["overlays"]:
                ov_rcp = ov_results[(idx, ov["ov_index"])]
                ov_receipts.append({
                    "engine_id": ov["engine_id"],
                    "z_index": ov["z_index"],
                    "t_offset": round(ov["t_offset"], 3),
                    "duration": round(ov["duration"], 3),
                    "node_id": ov_rcp.get("node_id", "local"),
                    "video_encoder": ov_rcp.get("video_encoder", "qtrle"),
                    "elapsed_sec": ov_rcp.get("elapsed_sec"),
                })

            tr_info = transitions[idx]
            shot_receipts.append({
                "shot_id": shot.get("shot_id"),
                "visual_kind": shot.get("visual_kind"),
                "engine_id": rcp.get("engine_id", plan["engine_id"]),
                "engine_protocol": rcp.get("engine_protocol"),
                "node_id": rcp.get("node_id", "local"),
                "composite_mode": plan["comp_mode"],
                "chrome_mode": plan["chrome_mode"],
                "frames": sp["frames"],
                "rendered_frames": plan["render_frames"],
                "t_start": round(sp["t_start"], 3),
                "duration": round(sp["duration"], 3),
                "time_offset_sec": round(plan["time_offset_sec"], 3),
                "transition_in": {"type": tr_info["type"], "duration": tr_info["duration"]},
                "overlays": ov_receipts,
                "elapsed_sec": rcp.get("elapsed_sec"),
                "effective_fps": rcp.get("effective_fps"),
                "qa_inline": rcp.get("qa_inline"),
            })
            _normalize_shot_clip_frame_count(
                plan["seg_mp4"],
                expected_frames=plan["render_frames"],
                width=width,
                height=plan["render_h"],
                fps=fps,
            )
            clip_paths.append(plan["seg_mp4"])

        # Step B: Timeline Concat or Frame-Compensated `xfade`
        timeline_in, is_concat = _assemble_timeline_video(
            clip_paths,
            transitions,
            work_dir,
            width=width,
            height=height,
            fps=fps,
            total_frames=total_frames,
        )

        # Step C: Unified Stage Chrome streaming overlay + single-pass audio muxing
        chrome_cfg_path: Path | None = None
        cues_path_str, srt_path_str = _resolve_chrome_subtitle_sources(
            sb, eff_project_root, cues_json, subtitles_srt
        )
        if eff_chrome_preset in ("papercut_walnut", "editorial_clean", "clinical_minimal"):
            chrome_cfg_path = work_dir / "stage_chrome_cfg.json"
            _atomic_write_json(
                chrome_cfg_path,
                {
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "frames": total_frames,
                    "duration": duration,
                    "chrome_preset": eff_chrome_preset,
                    "theme_preset": eff_theme_preset,
                    "theme_tokens": root_tokens,
                    "cues": sb.get("cues") if isinstance(sb.get("cues"), list) else None,
                    "cues_path": cues_path_str,
                    "subtitles_srt": srt_path_str,
                    "workbench_dir": str(WORKBENCH_DIR),
                    "raw_rgba": True,
                },
            )

        _mux_with_streaming_stage_chrome(
            timeline_in,
            is_concat,
            audio_path,
            output_path,
            chrome_cfg_path,
            width=width,
            height=height,
            fps=fps,
            total_frames=total_frames,
            duration=duration,
            subtitles_ass=subtitles_ass,
        )

        out_frames, out_dur = probe_video_frame_count_and_duration(output_path, fps)
        frame_drift = abs(out_frames - total_frames)
        if frame_drift > 1:
            raise RuntimeError(
                f"Output frame drift {frame_drift} exceeds <= 1 frame tolerance "
                f"(expected {total_frames}, actual {out_frames})"
            )

        # Step D: Report & optional Post-Composite 50-Pt Visual QA
        qa50_summary: dict[str, Any] | None = None
        if qa_50pt or qa_report_out is not None or qa_grid_out is not None:
            qa50_doc = _run_post_composite_qa50(
                sb,
                spans,
                duration,
                fps,
                eff_project_root,
                audio_path,
                output_path,
                work_dir,
                qa_report_out,
                qa_grid_out,
            )
            qa50_summary = {
                "ok": qa50_doc.get("ok"),
                "total_score_50": qa50_doc.get("total_score_50"),
                "blank_strip_violations": (qa50_doc.get("measured_telemetry") or {}).get("blank_strip_violations"),
                "mean_intra_shot_motion_l1": (qa50_doc.get("measured_telemetry") or {}).get("mean_intra_shot_motion_l1"),
                "subscores_10": qa50_doc.get("subscores_10"),
            }

        all_engines_used: set[str] = set()
        for r in shot_receipts:
            all_engines_used.add(str(r["engine_id"]))
            for ov_r in r.get("overlays") or []:
                all_engines_used.add(str(ov_r["engine_id"]))

        elapsed = round(time.monotonic() - t0, 3)
        report: dict[str, Any] = {
            "schema": "opl.autocast.hybrid_render_report.v3",
            "episode_id": sb.get("episode_id"),
            "title": sb.get("title"),
            "output": str(output_path),
            "duration": round(duration, 3),
            "actual_duration": round(out_dur, 3),
            "fps": fps,
            "width": width,
            "height": height,
            "total_frames": total_frames,
            "actual_frames": out_frames,
            "frame_drift": frame_drift,
            "elapsed_sec": elapsed,
            "effective_fps": round(total_frames / max(elapsed, 0.05), 2),
            "dispatch_mode": dispatch_mode,
            "max_parallel": eff_max_parallel,
            "chrome_preset": eff_chrome_preset,
            "theme_preset": eff_theme_preset,
            "engines_used": sorted(all_engines_used),
            "stage_plugins": _resolve_stage_plugins_versions(all_engines_used, eff_chrome_preset, local_registry),
            "transitions": transitions,
            "shots": shot_receipts,
        }
        if qa50_summary is not None:
            report["qa_50pt"] = qa50_summary
        if report_out:
            _atomic_write_json(report_out, report)
        return report
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a multi-engine storyboard/v3 episode via opl-renderd v0.7.0")
    parser.add_argument("--storyboard", type=Path, required=True)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--renderd-url", default="http://127.0.0.1:18930")
    parser.add_argument("--project-root", type=Path, default=None)
    parser.add_argument("--source-video", type=Path, default=None)
    parser.add_argument("--report-out", type=Path, default=None)
    parser.add_argument("--subtitles-ass", type=Path, default=None)
    parser.add_argument("--codec", default=None)
    parser.add_argument("--dispatch-mode", choices=("local", "cluster"), default="local")
    parser.add_argument("--max-parallel", type=int, default=None)
    parser.add_argument("--theme-preset", default=None)
    parser.add_argument("--chrome-preset", default=None)
    parser.add_argument("--cues-json", type=Path, default=None)
    parser.add_argument("--subtitles-srt", type=Path, default=None)
    parser.add_argument("--qa-50pt", action="store_true")
    parser.add_argument("--qa-report-out", type=Path, default=None)
    parser.add_argument("--qa-grid-out", type=Path, default=None)
    parser.add_argument("--lease-id", default=None)
    args = parser.parse_args()
    rep = render_hybrid_episode(
        args.storyboard.resolve(),
        args.audio.resolve(),
        args.output.resolve(),
        renderd_url=args.renderd_url,
        project_root=args.project_root.resolve() if args.project_root else None,
        report_out=args.report_out.resolve() if args.report_out else None,
        subtitles_ass=args.subtitles_ass.resolve() if args.subtitles_ass else None,
        codec=args.codec,
        source_video=args.source_video.resolve() if args.source_video else None,
        dispatch_mode=args.dispatch_mode,
        max_parallel=args.max_parallel,
        theme_preset=args.theme_preset,
        chrome_preset=args.chrome_preset,
        cues_json=args.cues_json.resolve() if args.cues_json else None,
        subtitles_srt=args.subtitles_srt.resolve() if args.subtitles_srt else None,
        qa_50pt=args.qa_50pt,
        qa_report_out=args.qa_report_out.resolve() if args.qa_report_out else None,
        qa_grid_out=args.qa_grid_out.resolve() if args.qa_grid_out else None,
        lease_id=args.lease_id,
    )
    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
