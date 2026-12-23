#!/usr/bin/env python3
"""Orchestrate multi-engine `autocast_storyboard/v3` episodes via `opl-renderd` v0.6.0.

Supports 3 shot execution modes:
  1. Standard full-frame engine render (default)
  2. `engine_override: "source_passthrough"` — trim untouched span directly from `source_video`
  3. `composite_mode: "papercut_stage_inset"` — render plugin at `1280×inset_height` (default 556)
     and overlay seamlessly above the original video's oak bevel + walnut apron + verbatim subtitles!
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _expand(val: Any) -> Any:
    if isinstance(val, str) and "$" in val:
        return os.path.expandvars(val)
    return val


def probe_audio_duration(audio_path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path),
        ],
        text=True,
    ).strip()
    dur = float(out)
    if dur <= 0:
        raise ValueError(f"Invalid audio duration: {dur}")
    return dur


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


def post_render_local(renderd_url: str, payload: dict[str, Any], timeout_s: int = 480) -> dict[str, Any]:
    url = renderd_url.rstrip("/") + "/render-local"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"opl-renderd HTTP {exc.code}: {body[:1200]}") from exc


def make_silent_wav(path: Path, duration: float) -> None:
    subprocess.check_call(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{duration:.6f}", "-c:a", "pcm_s16le", str(path),
        ]
    )


def render_hybrid_episode(
    storyboard_path: Path,
    audio_path: Path,
    output_path: Path,
    renderd_url: str = "http://127.0.0.1:18930",
    project_root: Path | None = None,
    report_out: Path | None = None,
    subtitles_ass: Path | None = None,
    codec: str | None = None,
    clean: bool = True,
    source_video: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    sb = json.loads(storyboard_path.read_text(encoding="utf-8"))
    fps = int(sb.get("fps") or 24)
    width = int(sb.get("width") or 1280)
    height = int(sb.get("height") or 720)
    default_engine = str(sb.get("engine_id") or "papercut_theatre").strip()
    root_params = sb.get("engine_params") if isinstance(sb.get("engine_params"), dict) else {}

    src_vid_raw = str(source_video) if source_video else str(_expand(sb.get("source_video") or ""))
    src_vid_path = Path(src_vid_raw) if src_vid_raw and Path(src_vid_raw).is_file() else None

    duration = probe_audio_duration(audio_path)
    total_frames = max(1, round(duration * fps))
    spans = compute_shot_frame_spans(sb["shots"], total_frames, fps)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="opl_hybrid_"))
    shot_receipts: list[dict[str, Any]] = []
    clip_paths: list[Path] = []

    try:
        for sp in spans:
            shot = sp["shot"]
            eng_id = str(shot.get("engine_override") or default_engine).strip()
            comp_mode = str(shot.get("composite_mode") or "full_frame").strip()
            seg_mp4 = work_dir / f"seg_{sp['index']:02d}_{eng_id}.mp4"
            t_seg0 = time.monotonic()

            if eng_id in ("source_passthrough", "passthrough"):
                if not src_vid_path:
                    raise ValueError(f"Shot {shot.get('shot_id')} requests source_passthrough but no valid source_video was provided")
                subprocess.check_call([
                    "ffmpeg", "-v", "error", "-y",
                    "-ss", f"{sp['t_start']:.6f}",
                    "-i", str(src_vid_path),
                    "-frames:v", str(sp["frames"]),
                    "-an",
                    "-vf", f"scale={width}:{height},fps={fps},setsar=1",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
                    str(seg_mp4),
                ])
                shot_receipts.append({
                    "shot_id": shot.get("shot_id"),
                    "engine_id": "source_passthrough",
                    "engine_protocol": "passthrough",
                    "composite_mode": "source",
                    "frames": sp["frames"],
                    "t_start": round(sp["t_start"], 3),
                    "duration": round(sp["duration"], 3),
                    "elapsed_sec": round(time.monotonic() - t_seg0, 3),
                    "effective_fps": round(sp["frames"] / max(0.05, time.monotonic() - t_seg0), 2),
                })
                clip_paths.append(seg_mp4)
                continue

            merged_params = dict(root_params)
            if isinstance(shot.get("engine_params"), dict):
                merged_params.update(shot["engine_params"])
            for mk, mv in list(merged_params.items()):
                merged_params[mk] = _expand(mv)
            merged_params.setdefault("shot_id", shot.get("shot_id"))
            merged_params.setdefault("heading", shot.get("heading", ""))
            merged_params.setdefault("silent_read", shot.get("silent_read", ""))
            merged_params.setdefault("global_t_start", round(sp["t_start"], 4))
            merged_params.setdefault("global_duration", round(duration, 4))
            merged_params.setdefault("shot_duration", round(sp["duration"], 4))

            is_inset = comp_mode == "papercut_stage_inset"
            render_h = int(shot.get("inset_height") or 556) if is_inset else height
            if is_inset:
                merged_params["stage_inset"] = True

            seg_wav = work_dir / f"seg_{sp['index']:02d}.wav"
            raw_mp4 = work_dir / f"raw_{sp['index']:02d}_{eng_id}.mp4" if is_inset else seg_mp4
            make_silent_wav(seg_wav, sp["duration"])

            shot_proj = Path(shot.get("project_root") or project_root or storyboard_path.parent).resolve()
            score_dir = work_dir / f"proj_{sp['index']:02d}"
            score_dir.mkdir(parents=True, exist_ok=True)
            if not (shot_proj / "dist/film.js").is_file():
                (score_dir / "score.json").write_text(
                    json.dumps({
                        "duration": sp["duration"],
                        "fps": fps,
                        "shots": [{"id": str(shot.get("shot_id")), "start": 0.0, "end": sp["duration"]}],
                    }, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                eff_proj = score_dir
            else:
                eff_proj = shot_proj

            payload: dict[str, Any] = {
                "project_root": str(eff_proj),
                "audio": str(seg_wav),
                "output": str(raw_mp4),
                "fps": fps,
                "width": width,
                "height": render_h,
                "clean": clean,
                "engine_id": eng_id,
                "engine_params": merged_params,
            }
            if codec:
                payload["codec"] = codec
            rcp = post_render_local(renderd_url, payload)

            if is_inset:
                if not src_vid_path:
                    raise ValueError(f"Shot {shot.get('shot_id')} requests papercut_stage_inset but no valid source_video was provided")
                # Physically discard y=0..render_h from source video so zero stale papercut pixels can ever leak,
                # keeping only the oak bevel, walnut apron, and verbatim subtitles at y=render_h..height!
                apron_h = height - render_h
                if apron_h <= 0:
                    raise ValueError(f"papercut_stage_inset requires inset_height ({render_h}) < height ({height})")
                subprocess.check_call([
                    "ffmpeg", "-v", "error", "-y",
                    "-ss", f"{sp['t_start']:.6f}", "-t", f"{sp['duration']:.6f}", "-i", str(src_vid_path),
                    "-i", str(raw_mp4),
                    "-filter_complex",
                    f"[0:v]scale={width}:{height},fps={fps},crop={width}:{apron_h}:0:{render_h},setsar=1[apron];"
                    f"[1:v]scale={width}:{render_h},fps={fps},setsar=1[fg];"
                    f"[fg][apron]vstack=inputs=2[out]",
                    "-map", "[out]", "-frames:v", str(sp["frames"]), "-an",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
                    str(seg_mp4),
                ])

            shot_receipts.append({
                "shot_id": shot.get("shot_id"),
                "engine_id": rcp.get("engine_id", eng_id),
                "engine_protocol": rcp.get("engine_protocol"),
                "composite_mode": comp_mode,
                "frames": sp["frames"],
                "t_start": round(sp["t_start"], 3),
                "duration": round(sp["duration"], 3),
                "elapsed_sec": rcp.get("elapsed_sec"),
                "effective_fps": rcp.get("effective_fps"),
                "qa_inline": rcp.get("qa_inline"),
            })
            clip_paths.append(seg_mp4)

        concat_txt = work_dir / "concat.txt"
        concat_txt.write_text("".join(f"file '{p.as_posix()}'\n" for p in clip_paths), encoding="utf-8")
        temp_out = output_path.with_suffix(".hybrid.tmp.mp4")
        ff_cmd = [
            "ffmpeg", "-v", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-i", str(audio_path),
            "-map", "0:v:0", "-map", "1:a:0",
        ]
        if subtitles_ass and subtitles_ass.is_file():
            ff_cmd.extend(["-vf", f"ass={subtitles_ass.as_posix()}"])
        ff_cmd.extend([
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            "-t", f"{duration:.4f}", str(temp_out),
        ])
        subprocess.check_call(ff_cmd)
        temp_out.replace(output_path)

        elapsed = round(time.monotonic() - t0, 3)
        report = {
            "schema": "opl.autocast.hybrid_render_report.v2",
            "episode_id": sb.get("episode_id"),
            "title": sb.get("title"),
            "output": str(output_path),
            "duration": round(duration, 3),
            "fps": fps,
            "width": width,
            "height": height,
            "total_frames": total_frames,
            "elapsed_sec": elapsed,
            "effective_fps": round(total_frames / max(elapsed, 0.05), 2),
            "engines_used": sorted({r["engine_id"] for r in shot_receipts}),
            "shots": shot_receipts,
        }
        if report_out:
            report_out.parent.mkdir(parents=True, exist_ok=True)
            report_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a multi-engine storyboard/v3 episode via opl-renderd")
    parser.add_argument("--storyboard", type=Path, required=True)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--renderd-url", default="http://127.0.0.1:18930")
    parser.add_argument("--project-root", type=Path, default=None)
    parser.add_argument("--source-video", type=Path, default=None)
    parser.add_argument("--report-out", type=Path, default=None)
    parser.add_argument("--subtitles-ass", type=Path, default=None)
    parser.add_argument("--codec", default=None)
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
    )
    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
