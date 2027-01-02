#!/usr/bin/env python3
"""Unified layered multi-engine compositor (`autocast_storyboard/v3`) via `opl-renderd`."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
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
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from workbench_core.native_exec import DEVNULL_SENTINEL as _V4_DEVNULL, PIPE_SENTINEL as _V4_PIPE, NativeTimeoutError as _v4_timeout_err, check_output_compat as _v4_chk_out, run_compat as _v4_run_cmd
from workbench_core.node_config import get_setting as _v4_cfg_get

SCRIPT_DIR = Path(__file__).resolve().parent
SHARED_ENGINES_DIR = SCRIPT_DIR.parents[1] / "engines" / "shared"
for _p in (SCRIPT_DIR, SHARED_ENGINES_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from engine_registry import DEFAULT_ENGINE_ID, discover_engines  # noqa: E402
from theme_tokens import DEFAULT_THEME_PRESET, load_director_routing, resolve_sandboxed_script_path, resolve_shot_engine, resolve_theme_tokens  # noqa: E402

STAGE_CHROME_MJS = SHARED_ENGINES_DIR / "stage_chrome.mjs"
STAGE_CHROME_SEMVER = "3.0.0"
WORKBENCH_DIR = SCRIPT_DIR.parent
ALLOWED_XFADE_TYPES = {"fade", "wipeleft", "slideleft", "smoothleft"}
_ENC_CLIP = ("-an", "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p")


def _resolve_stage_plugins_versions(all_engines_used: set[str], chrome_preset: str, local_registry: dict[str, dict[str, Any]]) -> dict[str, str]:
    out = {eid: str((local_registry.get(eid) or {}).get("semver") or ("2.7.0" if eid == DEFAULT_ENGINE_ID else ("2.2.0" if eid == "paper_theatre" else "3.0.0"))).strip() for eid in sorted(all_engines_used) if eid and str(eid).strip()}
    if chrome_preset in ("papercut_walnut", "editorial_clean", "clinical_minimal"):
        out["stage_chrome"] = STAGE_CHROME_SEMVER
    return out


def _expand(val: Any) -> Any:
    if isinstance(val, str) and "$" in val:
        return os.path.expandvars(val)
    if isinstance(val, dict):
        return {k: _expand(v) for k, v in val.items()}
    return [_expand(x) for x in val] if isinstance(val, list) else val


def _atomic_write_json(target: Path, payload: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _terminate_pgid(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    for sig, wait_s in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(os.getpgid(proc.pid), sig) if os.name == "posix" else (proc.terminate() if sig == signal.SIGTERM else proc.kill())
            proc.wait(timeout=wait_s)
            return
        except Exception:
            pass


def _run_checked_pgid(cmd: list[str], *, timeout_sec: float = 480.0, env: dict[str, str] | None = None) -> None:
    proc = subprocess.Popen(cmd, stdin=_V4_DEVNULL, stdout=_V4_PIPE, stderr=_V4_PIPE, text=True, env=env, start_new_session=(os.name == "posix"))
    try:
        _, err = proc.communicate(timeout=timeout_sec)
    except _v4_timeout_err as exc:
        _terminate_pgid(proc); raise RuntimeError(f"Subprocess timed out after {timeout_sec}s: {cmd[0]}") from exc
    except BaseException:
        _terminate_pgid(proc); raise
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd[:6])} | stderr={err.strip()[:1200]}")


def probe_audio_duration(audio_path: Path) -> float:
    dur = float(_v4_chk_out(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)], text=True, timeout=30).strip())
    if dur <= 0:
        raise ValueError(f"Invalid audio duration: {dur}")
    return dur


def probe_video_frame_count_and_duration(video_path: Path, fps: int) -> tuple[int, float]:
    doc = json.loads(_v4_chk_out(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries", "stream=nb_read_frames,duration:format=duration", "-of", "json", str(video_path)], text=True, timeout=30))
    st0 = (doc.get("streams") or [{}])[0]
    dur = float(st0.get("duration") or (doc.get("format") or {}).get("duration") or 0.0)
    nb = st0.get("nb_read_frames")
    return (int(nb) if nb is not None and str(nb).isdigit() else max(1, round(dur * fps))), dur


def compute_shot_frame_spans(shots: list[dict[str, Any]], total_frames: int, fps: int) -> list[dict[str, Any]]:
    if not shots:
        raise ValueError("storyboard has no shots")
    spans, has_t, cur_f = [], all("t_start" in s and "t_end" in s for s in shots), 0
    scale = (total_frames / float(fps) / float(shots[-1]["t_end"])) if (has_t and float(shots[-1]["t_end"]) > 0) else 1.0
    for i, shot in enumerate(shots):
        if i == len(shots) - 1:
            end_f = total_frames
        elif has_t:
            end_f = max(cur_f + 1, min(total_frames - (len(shots) - 1 - i), round(float(shot["t_end"]) * scale * fps)))
        else:
            end_f = round((i + 1) * total_frames / len(shots))
        frames = max(1, end_f - cur_f)
        spans.append({"index": i, "shot": shot, "frame_start": cur_f, "frame_end": cur_f + frames, "frames": frames, "t_start": cur_f / float(fps), "duration": frames / float(fps)})
        cur_f += frames
    assert sum(s["frames"] for s in spans) == total_frames
    return spans


def plan_timeline_transitions(spans: list[dict[str, Any]], fps: int) -> list[dict[str, Any]]:
    transitions = []
    for sp in spans:
        sp["tail_overlap_frames"] = 0
    for i, sp in enumerate(spans):
        raw_tr = sp["shot"].get("transition_in") if i > 0 else None
        ttype = str(raw_tr.get("type") or "cut").strip() if isinstance(raw_tr, dict) else "cut"
        raw_dur = float(raw_tr.get("duration") if isinstance(raw_tr, dict) and raw_tr.get("duration") is not None else 0.25)
        cap = min(0.50, max(0.0, 0.249 * min(float(spans[i - 1]["duration"]), float(sp["duration"])))) if i > 0 else 0.0
        if i == 0 or ttype == "cut" or ttype not in ALLOWED_XFADE_TYPES or raw_dur <= 0.0 or cap < 1.0 / float(fps):
            transitions.append({"shot_index": i, "type": "cut", "duration": 0.0, "overlap_frames": 0, "offset_sec": 0.0 if i == 0 else sp["t_start"]})
            continue
        ov = max(1, round(min(cap, max(min(0.12, cap), raw_dur)) * fps))
        spans[i - 1]["tail_overlap_frames"] = ov
        transitions.append({"shot_index": i, "type": ttype, "duration": round(ov / float(fps), 6), "overlap_frames": ov, "offset_sec": round(float(sp["t_start"]), 6)})
    return transitions


def post_render_local(renderd_url: str, payload: dict[str, Any], timeout_s: int = 480) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {tok}"} if (tok := _v4_cfg_get("renderd_token", "").strip()) else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(renderd_url.rstrip("/") + "/render-local", data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"), timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"opl-renderd HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:1200]}") from exc


def probe_renderd_engines(renderd_url: str) -> dict[str, dict[str, Any]] | None:
    try:
        with urllib.request.urlopen(renderd_url.rstrip("/") + "/healthz", timeout=1.8) as resp:
            if resp.status == 200 and isinstance(engs := json.loads(resp.read().decode("utf-8")).get("engines"), dict):
                return {str(k): dict(v) for k, v in engs.items() if isinstance(v, dict)}
    except Exception:
        pass
    return None


def make_silent_wav(path: Path, duration: float) -> None:
    _run_checked_pgid(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", f"{duration:.6f}", "-c:a", "pcm_s16le", str(path)], timeout_sec=30.0)


def _find_node_bin() -> str:
    env_n = _v4_cfg_get("node_bin", "").strip()
    if env_n and Path(env_n).is_file():
        return env_n
    return "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").is_file() else (shutil.which("node") or "node")


def _validate_shot_sandbox_scripts(engine_id: str, params: dict[str, Any], project_root: Path, local_registry: dict[str, dict[str, Any]]) -> None:
    info = local_registry.get(engine_id)
    raw_dir = (info.get("engine_dir") or info.get("dir")) if isinstance(info, dict) else None
    eng_dir = Path(str(raw_dir)) if raw_dir else None
    if isinstance(sc := params.get("scene_script"), str) and sc.strip():
        resolve_sandboxed_script_path(sc, project_root, eng_dir, must_exist=True, allowed_suffixes=(".py",) if engine_id == "manim_mechanism" else (".mjs", ".js"))
    if isinstance(sdeck := params.get("scene_deck"), dict) and isinstance(sdeck.get("scenes"), list):
        for s in sdeck["scenes"]:
            if isinstance(s, dict) and s.get("kind") == "custom_module":
                resolve_sandboxed_script_path(str(s.get("module_path") or "").strip(), project_root, eng_dir, must_exist=True, allowed_suffixes=(".mjs", ".js"))


def _resolve_chrome_subtitle_sources(sb: dict[str, Any], project_root: Path, cues_arg: Path | None, srt_arg: Path | None) -> tuple[str | None, str | None]:
    def _pick(arg: Path | None, key: str, fallbacks: tuple[str, ...], check_json: bool = False) -> str | None:
        if arg and arg.is_file():
            return str(arg)
        if sb.get(key):
            raw = Path(str(_expand(sb[key])))
            cand = raw if raw.is_absolute() else (project_root / raw)
            return str(cand.resolve()) if cand.is_file() else None
        for rel in fallbacks:
            if (fp := project_root / rel).is_file():
                if not check_json:
                    return str(fp.resolve())
                try:
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(doc, dict) and any(isinstance(doc.get(k), list) and doc.get(k) for k in ("cues", "subtitles", "segments")):
                        return str(fp.resolve())
                except Exception:
                    pass
        return None
    return _pick(cues_arg, "cues_path", ("score.json", "captions.json"), True), _pick(srt_arg, "subtitles_srt", ("subtitles.srt", "audio/subtitles.srt", "captions.srt"))


def _composite_shot_overlays(base_mp4: Path, overlays: list[dict[str, Any]], out_mp4: Path, *, width: int, height: int, fps: int, frames: int) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(base_mp4), *(x for ov in overlays for x in ("-i", str(ov["mov_path"])))]
    fc, cur = [f"[0:v]scale={width}:{height},fps={fps},setsar=1[base0]"], "base0"
    for idx, ov in enumerate(overlays):
        t0, t1 = max(0.0, float(ov["t_offset"])), max(0.0, float(ov["t_offset"])) + max(0.04, float(ov["duration"]))
        fc.append(f"[{idx + 1}:v]format=rgba,scale={width}:{height},setpts=PTS-STARTPTS+{t0:.6f}/TB[ov{idx}]")
        fc.append(f"[{cur}][ov{idx}]overlay=x=0:y=0:eof_action=pass:format=auto:enable='between(t,{t0:.4f},{t1:.4f})'[base{idx + 1}]")
        cur = f"base{idx + 1}"
    _run_checked_pgid([*cmd, "-filter_complex", ";".join(fc), "-map", f"[{cur}]", "-frames:v", str(frames), *_ENC_CLIP, str(out_mp4)], timeout_sec=300.0)


def _normalize_shot_clip_frame_count(clip_path: Path, *, expected_frames: int, width: int, height: int, fps: int) -> None:
    actual, _ = probe_video_frame_count_and_duration(clip_path, fps)
    if actual == expected_frames:
        return
    if actual <= 0 or actual < max(1, int(expected_frames * 0.5)):
        raise RuntimeError(f"Shot clip {clip_path.name} severely short ({actual} < 50% of {expected_frames} frames)")
    norm = clip_path.with_name(f".{clip_path.stem}.norm.{os.getpid()}.{uuid.uuid4().hex[:6]}.mp4")
    try:
        pad_s = max(0.25, (max(0, expected_frames - actual) + 4) / float(fps))
        _run_checked_pgid(["ffmpeg", "-v", "error", "-y", "-i", str(clip_path), "-vf", f"scale={width}:{height},fps={fps},tpad=stop_mode=clone:stop_duration={pad_s:.3f},setsar=1", "-frames:v", str(expected_frames), *_ENC_CLIP, str(norm)], timeout_sec=180.0)
        os.replace(norm, clip_path)
    finally:
        norm.unlink(missing_ok=True)


def _assemble_timeline_video(clip_paths: list[Path], transitions: list[dict[str, Any]], work_dir: Path, *, width: int, height: int, fps: int, total_frames: int) -> tuple[Path, bool]:
    has_xf = any(tr["type"] != "cut" and tr["overlap_frames"] > 0 for tr in transitions[1:])
    out_mp4 = work_dir / ("timeline_xfade.mp4" if has_xf else "timeline_concat.mp4")
    fc = [f"[{i}:v]scale={width}:{height},fps={fps},format=yuv420p,setsar=1,settb=AVTB{'' if has_xf else ',setpts=PTS-STARTPTS'}[s{i}]" for i in range(len(clip_paths))]
    if has_xf:
        cur = "s0"
        for i in range(1, len(clip_paths)):
            tr = transitions[i]
            nxt = f"xf{i}"
            fc.append(f"[{cur}][s{i}]" + (f"xfade=transition={tr['type']}:duration={tr['duration']:.6f}:offset={tr['offset_sec']:.6f}" if tr["type"] != "cut" and tr["overlap_frames"] > 0 else "concat=n=2:v=1:a=0") + f"[{nxt}]")
            cur = nxt
        tail = ["-map", f"[{cur}]"]
    else:
        fc.append(f"{''.join(f'[s{i}]' for i in range(len(clip_paths)))}concat=n={len(clip_paths)}:v=1:a=0,fps={fps},tpad=stop_mode=clone:stop_duration=0.25,setpts=PTS-STARTPTS[vout]")
        tail = ["-map", "[vout]", "-video_track_timescale", "12288"]
    _run_checked_pgid(["ffmpeg", "-v", "error", "-y", *(x for cp in clip_paths for x in ("-i", str(cp))), "-filter_complex", ";".join(fc), tail[0], tail[1], "-frames:v", str(total_frames), *_ENC_CLIP, *tail[2:], str(out_mp4)], timeout_sec=480.0)
    return out_mp4, False


def _mux_with_streaming_stage_chrome(timeline_input: Path, is_concat_demuxer: bool, audio_path: Path, output_path: Path, chrome_cfg_path: Path | None, *, width: int, height: int, fps: int, total_frames: int, duration: float, subtitles_ass: Path | None) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = output_path.with_name(f".{output_path.name}.commit.lock").open("a+", encoding="utf-8")
    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
    tmp_out = output_path.with_name(f".{output_path.stem}.hybrid.{os.getpid()}.{uuid.uuid4().hex[:6]}.mp4")
    ff_cmd = ["ffmpeg", "-v", "error", "-y", *(["-f", "concat", "-safe", "0"] if is_concat_demuxer else []), "-i", str(timeline_input)]
    chrome_proc = ff_proc = None
    try:
        if chrome_cfg_path is not None:
            chrome_proc = subprocess.Popen([_find_node_bin(), str(STAGE_CHROME_MJS), str(chrome_cfg_path), "--raw-rgba"], stdin=_V4_DEVNULL, stdout=_V4_PIPE, stderr=_V4_PIPE, start_new_session=(os.name == "posix"))
            ass_f = f",ass={subtitles_ass.as_posix()}" if (subtitles_ass and subtitles_ass.is_file()) else ""
            ff_cmd += ["-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0", "-i", str(audio_path), "-filter_complex", f"[0:v]setpts=PTS-STARTPTS,scale={width}:{height},fps={fps},tpad=stop_mode=clone:stop_duration=0.25,setsar=1[bg];[bg][1:v]overlay=x=0:y=0:eof_action=pass:format=auto{ass_f}[vout]", "-map", "[vout]", "-map", "2:a:0"]
        else:
            vf = ["setpts=PTS-STARTPTS", f"fps={fps}", "tpad=stop_mode=clone:stop_duration=0.25", *([f"ass={subtitles_ass.as_posix()}"] if subtitles_ass and subtitles_ass.is_file() else [])]
            ff_cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0", "-vf", ",".join(vf)]
        ff_cmd += ["-frames:v", str(total_frames), "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{max(float(duration), total_frames / float(fps) + 0.05):.6f}", str(tmp_out)]
        ff_proc = subprocess.Popen(ff_cmd, stdin=(chrome_proc.stdout if chrome_proc else _V4_DEVNULL), stdout=_V4_DEVNULL, stderr=_V4_PIPE, start_new_session=(os.name == "posix"))
        if chrome_proc and chrome_proc.stdout:
            chrome_proc.stdout.close()
        err_chunks: list[bytes] = []
        t_drain = threading.Thread(target=lambda: err_chunks.append(chrome_proc.stderr.read()) if chrome_proc and chrome_proc.stderr else None, daemon=True)
        t_drain.start()
        _, ff_err = ff_proc.communicate(timeout=480.0)
        if chrome_proc:
            chrome_proc.wait(timeout=30.0)
        t_drain.join(timeout=2.0)
        if chrome_proc and chrome_proc.returncode != 0:
            raise RuntimeError(f"stage_chrome.mjs failed ({chrome_proc.returncode}): {b''.join(err_chunks).decode('utf-8', errors='replace').strip()[:1000]}")
        if ff_proc.returncode != 0:
            raise RuntimeError(f"FFmpeg stage chrome mux failed ({ff_proc.returncode}): {(ff_err or b'').decode('utf-8', errors='replace').strip()[:1200]}")
        with tmp_out.open("rb") as tf:
            os.fsync(tf.fileno())
        os.replace(tmp_out, output_path)
    except BaseException:
        _terminate_pgid(chrome_proc); _terminate_pgid(ff_proc); tmp_out.unlink(missing_ok=True); raise
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        finally:
            lock_fh.close()


def _run_post_composite_qa50(sb: dict[str, Any], spans: list[dict[str, Any]], duration: float, fps: int, project_root: Path, audio_path: Path, video_mp4: Path, work_dir: Path, qa_report_out: Path | None, qa_grid_out: Path | None) -> dict[str, Any]:
    qa_proj = work_dir / "qa_eval_proj"
    (qa_proj / "preproduction").mkdir(parents=True, exist_ok=True)
    _atomic_write_json(qa_proj / "score.json", {"duration": round(duration, 4), "fps": fps, "style": {"styleId": sb.get("style_id") or "multi_engine_v3"}, "shots": [{"id": str(sp["shot"].get("shot_id") or f"S{sp['index'] + 1:02d}"), "start": round(float(sp["t_start"]), 4), "end": round(float(sp["t_start"] + sp["duration"]), 4)} for sp in spans]})
    _atomic_write_json(qa_proj / "preproduction/storyboard.json", sb)
    if (project_root / "src").is_dir():
        shutil.copytree(project_root / "src", qa_proj / "src", dirs_exist_ok=True)
    try:
        os.symlink(audio_path, qa_proj / "audio.wav")
    except OSError:
        shutil.copy2(audio_path, qa_proj / "audio.wav")
    target_rep = qa_report_out or (work_dir / "visual_review_report.json")
    qa_py = _v4_cfg_get("qa_python_bin", "").strip()
    if not qa_py:
        try:
            import numpy as _np  # noqa: F401
            from PIL import Image as _im  # noqa: F401
            from anti_ppt_gate import evaluate_rendered_video_50pt
            return evaluate_rendered_video_50pt(qa_proj, video_mp4, out_report_json=target_rep, out_grid_jpg=qa_grid_out)
        except ImportError:
            qa_py = sys.executable
    cmd = [qa_py, str(SCRIPT_DIR / "anti_ppt_gate.py"), "--project", str(qa_proj), "--video", str(video_mp4), "--report-out", str(target_rep), *(["--grid-out", str(qa_grid_out)] if qa_grid_out else [])]
    proc = _v4_run_cmd(cmd, capture_output=True, text=True, timeout=180, check=False)
    if not target_rep.is_file():
        raise RuntimeError(f"anti_ppt_gate 50pt evaluation failed ({proc.returncode}): stderr={proc.stderr.strip()[:1000]}")
    return json.loads(target_rep.read_text(encoding="utf-8"))


def render_hybrid_episode(
    storyboard_path: Path, audio_path: Path, output_path: Path, renderd_url: str = "http://127.0.0.1:18930",
    project_root: Path | None = None, report_out: Path | None = None, subtitles_ass: Path | None = None,
    codec: str | None = None, clean: bool | None = None, source_video: Path | None = None, *,
    dispatch_mode: str = "local", max_parallel: int | None = None, theme_preset: str | None = None,
    theme_tokens_override: dict[str, Any] | None = None, chrome_preset: str | None = None,
    cues_json: Path | None = None, subtitles_srt: Path | None = None, qa_50pt: bool = False,
    qa_report_out: Path | None = None, qa_grid_out: Path | None = None, lease_id: str | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    if dispatch_mode not in ("local", "cluster"):
        raise ValueError(f"Unsupported dispatch_mode: {dispatch_mode!r}")
    eff_max_par = max(1, int(max_parallel if max_parallel is not None else (_v4_cfg_get("hybrid_max_parallel_shots", None) or "3")))
    sb = json.loads(storyboard_path.read_text(encoding="utf-8"))
    fps, width, height = int(sb.get("fps") or 24), int(sb.get("width") or 1280), int(sb.get("height") or 720)
    def_eng = str(sb.get("engine_id") or DEFAULT_ENGINE_ID).strip() or DEFAULT_ENGINE_ID
    root_params = sb.get("engine_params") if isinstance(sb.get("engine_params"), dict) else {}
    series_id, episode_id = str(sb.get("series_id") or "hybrid_v3"), str(sb.get("episode_id") or storyboard_path.stem)
    eff_root = project_root.resolve() if project_root else (storyboard_path.parent.parent.resolve() if storyboard_path.parent.name == "preproduction" else storyboard_path.parent.resolve())
    src_raw = str(source_video) if source_video else str(_expand(sb.get("source_video") or ""))
    src_vid = Path(src_raw) if src_raw and Path(src_raw).is_file() else None

    local_reg = discover_engines(probe_runtime=True)
    import renderd_cluster_client as rcc
    avail = (probe_renderd_engines(renderd_url) if dispatch_mode == "local" else (rcc.probe_cluster_engines_union() or None)) or local_reg
    routes = load_director_routing()
    eff_theme = str(theme_preset or sb.get("theme_preset") or DEFAULT_THEME_PRESET).strip() or DEFAULT_THEME_PRESET
    root_tokens = resolve_theme_tokens(eff_theme, sb.get("theme_tokens") if isinstance(sb.get("theme_tokens"), dict) else None, theme_tokens_override)
    uses_legacy = any(isinstance(s, dict) and (str(s.get("composite_mode") or "") == "papercut_stage_inset" or str(s.get("engine_override") or "") in ("source_passthrough", "passthrough")) for s in (sb.get("shots") or []))
    eff_chrome = str(chrome_preset or sb.get("chrome_preset") or ("legacy_inset" if (src_vid and uses_legacy) else ("papercut_walnut" if DEFAULT_ENGINE_ID in {resolve_shot_engine(s, root_engine_id=def_eng, engines_availability=avail, routes=routes) for s in (sb.get("shots") or []) if isinstance(s, dict)} else "editorial_clean"))).strip()

    duration = probe_audio_duration(audio_path)
    total_frames = max(1, round(duration * fps))
    spans = compute_shot_frame_spans(sb["shots"], total_frames, fps)
    transitions = plan_timeline_transitions(spans, fps)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="opl_hybrid_v3_"))
    try:
        shot_plans: list[dict[str, Any]] = []
        for sp in spans:
            idx, shot = sp["index"], sp["shot"]
            eng_id = resolve_shot_engine(shot, root_engine_id=def_eng, engines_availability=avail, routes=routes)
            comp_mode = str(shot.get("composite_mode") or "full_frame").strip()
            is_inset = comp_mode == "papercut_stage_inset"
            shot_chrome = str(shot.get("chrome_mode") or ("legacy_inset" if (is_inset or eff_chrome == "legacy_inset") else "external")).strip()
            merged = _expand(dict(root_params))
            if isinstance(shot.get("engine_params"), dict):
                merged.update(_expand(shot["engine_params"]))
            if shot.get("scene_script"):
                merged.setdefault("scene_script", _expand(shot["scene_script"]))
            for k, v in (("shot_id", shot.get("shot_id")), ("heading", shot.get("heading", "")), ("silent_read", shot.get("silent_read", "")), ("global_t_start", round(sp["t_start"], 4)), ("global_duration", round(duration, 4)), ("shot_duration", round(sp["duration"], 4)), ("chrome_mode", shot_chrome)):
                merged.setdefault(k, v)
            if is_inset:
                merged["stage_inset"] = True
            shot_proj = Path(_expand(shot.get("project_root")) or eff_root).resolve()
            if eng_id not in ("source_passthrough", "passthrough", DEFAULT_ENGINE_ID):
                _validate_shot_sandbox_scripts(eng_id, merged, shot_proj, local_reg)
            r_frames = int(sp["frames"]) + int(sp["tail_overlap_frames"])
            r_dur = r_frames / float(fps)
            ovs = []
            for oi, ov in enumerate(sorted((o for o in (shot.get("overlays") or []) if isinstance(o, dict)), key=lambda o: float(o["z_index"]) if o.get("z_index") is not None else 1.0)):
                if not (ov_eng := str(ov.get("engine_id") or "").strip()):
                    raise ValueError(f"Shot {shot.get('shot_id')} overlay #{oi} missing engine_id")
                t_off = max(0.0, float(ov.get("t_offset") or 0.0))
                ov_p = {**_expand(dict(ov.get("engine_params") or {})), "transparent": True, "chrome_mode": "external"}
                if ov.get("scene_script"):
                    ov_p.setdefault("scene_script", _expand(ov["scene_script"]))
                _validate_shot_sandbox_scripts(ov_eng, ov_p, shot_proj, local_reg)
                ovs.append({"ov_index": oi, "engine_id": ov_eng, "z_index": float(ov["z_index"]) if ov.get("z_index") is not None else 1.0, "t_offset": t_off, "duration": max(1.0 / float(fps), min(r_dur, float(ov.get("duration") or max(0.2, r_dur - t_off)))), "engine_params": ov_p, "mov_path": work_dir / f"ov_{idx:02d}_{oi:02d}_{ov_eng}.mov"})
            is_pw = eng_id == DEFAULT_ENGINE_ID and eff_chrome == "papercut_walnut"
            shot_clean = (bool(clean) and not is_pw) if clean is not None else (not is_pw)
            shot_plans.append({
                "index": idx, "span": sp, "shot": shot, "engine_id": eng_id, "comp_mode": comp_mode, "is_inset": is_inset,
                "chrome_mode": shot_chrome, "theme_tokens": resolve_theme_tokens(eff_theme, sb.get("theme_tokens") if isinstance(sb.get("theme_tokens"), dict) else None, theme_tokens_override, shot.get("theme_tokens") if isinstance(shot.get("theme_tokens"), dict) else None),
                "engine_params": merged, "shot_proj": shot_proj, "render_frames": r_frames, "render_duration": r_dur,
                "render_h": int(shot.get("inset_height") or 556) if is_inset else height, "clean": shot_clean,
                "time_offset_sec": float(sp["t_start"]) if eng_id == DEFAULT_ENGINE_ID else 0.0, "overlays": ovs,
                "raw_base_mp4": work_dir / f"raw_{idx:02d}_{eng_id}.mp4", "seg_mp4": work_dir / f"seg_{idx:02d}_{eng_id}.mp4",
            })

        def _dispatch(*, proj_dir: Path, wav_path: Path, out_media: Path, eng_id: str, eng_params: dict[str, Any], tok_doc: dict[str, Any], h: int, clean_flag: bool, alpha_flag: bool, t_off: float, label: str) -> dict[str, Any]:
            if dispatch_mode == "cluster":
                return rcc.render_shot_on_cluster(proj_dir, wav_path, out_media, fps, series_id, label, engine_id=eng_id, engine_params=eng_params, theme_tokens=tok_doc, width=width, height=h, clean=clean_flag, alpha=alpha_flag, time_offset_sec=t_off, codec=codec, lease_id=lease_id, fallback_renderd_url=renderd_url)
            payload = {"project_root": str(proj_dir), "audio": str(wav_path), "output": str(out_media), "fps": fps, "width": width, "height": h, "clean": clean_flag, "alpha": alpha_flag, "time_offset_sec": t_off, "theme_tokens": tok_doc, "engine_id": eng_id, "engine_params": eng_params, **({"codec": codec} if codec and not alpha_flag else {})}
            rcp = post_render_local(renderd_url, payload); rcp.setdefault("node_id", "local"); return rcp

        def _exec_base(pl: dict[str, Any]) -> dict[str, Any]:
            idx, sp, shot, eng_id, ts0 = pl["index"], pl["span"], pl["shot"], pl["engine_id"], time.monotonic()
            if eng_id in ("source_passthrough", "passthrough"):
                if not src_vid:
                    raise ValueError(f"Shot {shot.get('shot_id')} requests source_passthrough but no valid source_video was provided")
                _run_checked_pgid(["ffmpeg", "-v", "error", "-y", "-ss", f"{sp['t_start']:.6f}", "-i", str(src_vid), "-frames:v", str(pl["render_frames"]), "-vf", f"scale={width}:{height},fps={fps},setsar=1", *_ENC_CLIP, str(pl["raw_base_mp4"])])
                el = round(time.monotonic() - ts0, 3)
                return {"engine_id": "source_passthrough", "engine_protocol": "passthrough", "node_id": "local", "elapsed_sec": el, "effective_fps": round(pl["render_frames"] / max(0.05, el), 2)}
            swav = work_dir / f"seg_{idx:02d}.wav"; make_silent_wav(swav, pl["render_duration"])
            return _dispatch(proj_dir=pl["shot_proj"], wav_path=swav, out_media=pl["raw_base_mp4"], eng_id=eng_id, eng_params=pl["engine_params"], tok_doc=pl["theme_tokens"], h=pl["render_h"], clean_flag=pl["clean"], alpha_flag=False, t_off=pl["time_offset_sec"], label=f"{episode_id}:shot_{idx:02d}_{shot.get('shot_id')}")

        def _exec_ov(pl: dict[str, Any], ov: dict[str, Any]) -> dict[str, Any]:
            owav = work_dir / f"ov_{pl['index']:02d}_{ov['ov_index']:02d}.wav"; make_silent_wav(owav, ov["duration"])
            return _dispatch(proj_dir=pl["shot_proj"], wav_path=owav, out_media=ov["mov_path"], eng_id=ov["engine_id"], eng_params=ov["engine_params"], tok_doc=pl["theme_tokens"], h=pl["render_h"], clean_flag=True, alpha_flag=True, t_off=0.0, label=f"{episode_id}:shot_{pl['index']:02d}_ov_{ov['ov_index']:02d}_{ov['engine_id']}")

        executor = ThreadPoolExecutor(max_workers=eff_max_par, thread_name_prefix="opl-hybrid")
        try:
            bfuts: dict[int, Future[dict[str, Any]]] = {pl["index"]: executor.submit(_exec_base, pl) for pl in shot_plans}
            ofuts: dict[tuple[int, int], Future[dict[str, Any]]] = {(pl["index"], ov["ov_index"]): executor.submit(_exec_ov, pl, ov) for pl in shot_plans for ov in pl["overlays"]}
            bres = {k: f.result() for k, f in bfuts.items()}
            ores = {k: f.result() for k, f in ofuts.items()}
        except BaseException:
            executor.shutdown(wait=False, cancel_futures=True); raise
        else:
            executor.shutdown(wait=True)

        shot_receipts, clip_paths = [], []
        for pl in shot_plans:
            idx, sp, shot, rcp, cur = pl["index"], pl["span"], pl["shot"], bres[pl["index"]], pl["raw_base_mp4"]
            if pl["overlays"]:
                comp = work_dir / f"ovcomp_{idx:02d}.mp4"
                _composite_shot_overlays(cur, pl["overlays"], comp, width=width, height=pl["render_h"], fps=fps, frames=pl["render_frames"])
                cur = comp
            if pl["is_inset"]:
                if not src_vid or (apron_h := height - pl["render_h"]) <= 0:
                    raise ValueError(f"Shot {shot.get('shot_id')} invalid papercut_stage_inset configuration")
                render_h = pl["render_h"]
                _run_checked_pgid(["ffmpeg", "-v", "error", "-y", "-ss", f"{sp['t_start']:.6f}", "-t", f"{pl['render_duration']:.6f}", "-i", str(src_vid), "-i", str(cur), "-filter_complex", f"[0:v]scale={width}:{height},fps={fps},crop={width}:{apron_h}:0:{render_h},setsar=1[apron];[1:v]scale={width}:{render_h},fps={fps},setsar=1[fg];[fg][apron]vstack=inputs=2[out]", "-map", "[out]", "-frames:v", str(pl["render_frames"]), *_ENC_CLIP, str(pl["seg_mp4"])])
            elif cur != pl["seg_mp4"]:
                os.replace(cur, pl["seg_mp4"])
            tr = transitions[idx]
            shot_receipts.append({
                "shot_id": shot.get("shot_id"), "visual_kind": shot.get("visual_kind"), "engine_id": rcp.get("engine_id", pl["engine_id"]),
                "engine_protocol": rcp.get("engine_protocol"), "node_id": rcp.get("node_id", "local"), "composite_mode": pl["comp_mode"],
                "chrome_mode": pl["chrome_mode"], "frames": sp["frames"], "rendered_frames": pl["render_frames"],
                "t_start": round(sp["t_start"], 3), "duration": round(sp["duration"], 3), "time_offset_sec": round(pl["time_offset_sec"], 3),
                "transition_in": {"type": tr["type"], "duration": tr["duration"]},
                "overlays": [{"engine_id": ov["engine_id"], "z_index": ov["z_index"], "t_offset": round(ov["t_offset"], 3), "duration": round(ov["duration"], 3), "node_id": ores[(idx, ov["ov_index"])].get("node_id", "local"), "video_encoder": ores[(idx, ov["ov_index"])].get("video_encoder", "qtrle"), "elapsed_sec": ores[(idx, ov["ov_index"])].get("elapsed_sec")} for ov in pl["overlays"]],
                "elapsed_sec": rcp.get("elapsed_sec"), "effective_fps": rcp.get("effective_fps"), "qa_inline": rcp.get("qa_inline"),
            })
            _normalize_shot_clip_frame_count(pl["seg_mp4"], expected_frames=pl["render_frames"], width=width, height=pl["render_h"], fps=fps)
            clip_paths.append(pl["seg_mp4"])

        timeline_in, is_concat = _assemble_timeline_video(clip_paths, transitions, work_dir, width=width, height=height, fps=fps, total_frames=total_frames)
        chrome_cfg = None
        if eff_chrome in ("papercut_walnut", "editorial_clean", "clinical_minimal"):
            cp, sp_s = _resolve_chrome_subtitle_sources(sb, eff_root, cues_json, subtitles_srt)
            chrome_cfg = work_dir / "stage_chrome_cfg.json"
            _atomic_write_json(chrome_cfg, {"width": width, "height": height, "fps": fps, "frames": total_frames, "duration": duration, "chrome_preset": eff_chrome, "theme_preset": eff_theme, "theme_tokens": root_tokens, "cues": sb.get("cues") if isinstance(sb.get("cues"), list) else None, "cues_path": cp, "subtitles_srt": sp_s, "workbench_dir": str(WORKBENCH_DIR), "raw_rgba": True})
        _mux_with_streaming_stage_chrome(timeline_in, is_concat, audio_path, output_path, chrome_cfg, width=width, height=height, fps=fps, total_frames=total_frames, duration=duration, subtitles_ass=subtitles_ass)
        out_frames, out_dur = probe_video_frame_count_and_duration(output_path, fps)
        if (drift := abs(out_frames - total_frames)) > 1:
            raise RuntimeError(f"Output frame drift {drift} exceeds <= 1 frame tolerance (expected {total_frames}, actual {out_frames})")
        qa50_sum = None
        if qa_50pt or qa_report_out is not None or qa_grid_out is not None:
            qd = _run_post_composite_qa50(sb, spans, duration, fps, eff_root, audio_path, output_path, work_dir, qa_report_out, qa_grid_out)
            qa50_sum = {"ok": qd.get("ok"), "total_score_50": qd.get("total_score_50"), "blank_strip_violations": (qd.get("measured_telemetry") or {}).get("blank_strip_violations"), "mean_intra_shot_motion_l1": (qd.get("measured_telemetry") or {}).get("mean_intra_shot_motion_l1"), "subscores_10": qd.get("subscores_10")}
        all_engs = {str(r["engine_id"]) for r in shot_receipts} | {str(o["engine_id"]) for r in shot_receipts for o in (r.get("overlays") or [])}
        elapsed = round(time.monotonic() - t0, 3)
        report = {
            "schema": "opl.autocast.hybrid_render_report.v3", "episode_id": sb.get("episode_id"), "title": sb.get("title"), "output": str(output_path),
            "duration": round(duration, 3), "actual_duration": round(out_dur, 3), "fps": fps, "width": width, "height": height,
            "total_frames": total_frames, "actual_frames": out_frames, "frame_drift": drift, "elapsed_sec": elapsed,
            "effective_fps": round(total_frames / max(elapsed, 0.05), 2), "dispatch_mode": dispatch_mode, "max_parallel": eff_max_par,
            "chrome_preset": eff_chrome, "theme_preset": eff_theme, "engines_used": sorted(all_engs),
            "stage_plugins": _resolve_stage_plugins_versions(all_engs, eff_chrome, local_reg), "transitions": transitions, "shots": shot_receipts,
            **({"qa_50pt": qa50_sum} if qa50_sum is not None else {}),
        }
        if report_out:
            _atomic_write_json(report_out, report)
        return report
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> None:
    p = argparse.ArgumentParser(description="Render a multi-engine storyboard/v3 episode via opl-renderd")
    for name, kw in (("storyboard", {"type": Path, "required": True}), ("audio", {"type": Path, "required": True}), ("output", {"type": Path, "required": True}), ("renderd-url", {"default": "http://127.0.0.1:18930"}), ("project-root", {"type": Path}), ("source-video", {"type": Path}), ("report-out", {"type": Path}), ("subtitles-ass", {"type": Path}), ("codec", {}), ("dispatch-mode", {"choices": ("local", "cluster"), "default": "local"}), ("max-parallel", {"type": int}), ("theme-preset", {}), ("chrome-preset", {}), ("cues-json", {"type": Path}), ("subtitles-srt", {"type": Path}), ("qa-50pt", {"action": "store_true"}), ("qa-report-out", {"type": Path}), ("qa-grid-out", {"type": Path}), ("lease-id", {})):
        p.add_argument(f"--{name}", **kw)
    a = p.parse_args()
    res = render_hybrid_episode(a.storyboard.resolve(), a.audio.resolve(), a.output.resolve(), renderd_url=a.renderd_url, project_root=a.project_root.resolve() if a.project_root else None, report_out=a.report_out.resolve() if a.report_out else None, subtitles_ass=a.subtitles_ass.resolve() if a.subtitles_ass else None, codec=a.codec, source_video=a.source_video.resolve() if a.source_video else None, dispatch_mode=a.dispatch_mode, max_parallel=a.max_parallel, theme_preset=a.theme_preset, chrome_preset=a.chrome_preset, cues_json=a.cues_json.resolve() if a.cues_json else None, subtitles_srt=a.subtitles_srt.resolve() if a.subtitles_srt else None, qa_50pt=a.qa_50pt, qa_report_out=a.qa_report_out.resolve() if a.qa_report_out else None, qa_grid_out=a.qa_grid_out.resolve() if a.qa_grid_out else None, lease_id=a.lease_id)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
