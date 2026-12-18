#!/usr/bin/env python3
"""Bounded multi-thread post-synthesis runner: Whisper align -> retime -> cue micro-overlap clamp -> captions -> mix.

Decouples CPU-bound Whisper alignment and FFmpeg loudness mixing from GPU batch narration synthesis
(e.g. RTX 4090 CUDA or Apple Silicon MPS), executing up to 4 concurrent episode pipelines with:
- Canonical project-path deduplication (single writer per episode)
- SHA-256 receipt-verified idempotent skip on resume
- Atomic sibling-temp + fsync + os.replace progress checkpointing
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _opl_file_hash import sha256_file  # noqa: E402
from paper_project import clamp_cue_micro_overlaps  # noqa: E402

SCHEMA = "medical_batch_align_mix_receipt/v1"
DEFAULT_WORKERS = 4
DEFAULT_MAX_OVERLAP_SEC = 0.15
DEFAULT_STEP_TIMEOUT_SEC = 300


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def clamp_cues_file(cues_path: Path, max_overlap: float = DEFAULT_MAX_OVERLAP_SEC) -> int:
    doc = json.loads(cues_path.read_text(encoding="utf-8"))
    if isinstance(doc, dict):
        cues_list = [dict(row) for row in (doc.get("cues") or [])]
        clamped = clamp_cue_micro_overlaps(cues_list, max_overlap=max_overlap)
        if clamped:
            write_json_atomic(cues_path, {**doc, "cues": cues_list})
        return clamped
    if isinstance(doc, list):
        cues_list = [dict(row) for row in doc]
        clamped = clamp_cue_micro_overlaps(cues_list, max_overlap=max_overlap)
        if clamped:
            write_json_atomic(cues_path, cues_list)  # type: ignore[arg-type]
        return clamped
    return 0


def is_episode_align_mix_current(project: Path) -> bool:
    """Verify SHA-256 receipt chain before skipping an already-aligned-and-mixed episode."""
    try:
        cfg = json.loads((project / "project.json").read_text(encoding="utf-8"))
        voice_p = project / cfg.get("voice", "audio/narration-normalized.wav")
        score_p = project / cfg.get("score", "score.json")
        audio_p = project / cfg.get("audio", "audio.wav")
        mix_p = project / "audio/mix-receipt.json"
        timing_p = project / "audio/timing-receipt.json"
        captions_p = project / "captions.json"
        if not all(p.is_file() for p in (voice_p, score_p, audio_p, mix_p, timing_p, captions_p)):
            return False
        score = json.loads(score_p.read_text(encoding="utf-8"))
        if not score.get("cues"):
            return False
        mix_rec = json.loads(mix_p.read_text(encoding="utf-8"))
        timing_rec = json.loads(timing_p.read_text(encoding="utf-8"))
        v_sha = sha256_file(voice_p)
        s_sha = sha256_file(score_p)
        a_sha = sha256_file(audio_p)
        return (
            mix_rec.get("voice_sha256") == v_sha
            and mix_rec.get("score_sha256") == s_sha
            and mix_rec.get("audio_sha256") == a_sha
            and timing_rec.get("voice_sha256") == v_sha
            and timing_rec.get("score_sha256") == s_sha
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _default_cli_runner(
    workspace: Path,
    project: Path,
    subcmd: list[str],
    timeout_sec: int,
) -> dict:
    cmd = [
        sys.executable,
        str(SCRIPT_DIR / "paper_project.py"),
        "--workspace",
        str(workspace),
        "--project",
        str(project),
        *subcmd,
    ]
    env = dict(os.environ, MED_AUTOCAST_WORKSPACE_ROOT=str(workspace), PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        cmd,
        cwd=str(workspace),
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=env,
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1]) if lines else {}


def run_batch_align_mix(
    workspace: Path,
    projects: list[Path],
    *,
    whisper_python: str = sys.executable,
    model: str = "small",
    device: str = "cpu",
    workers: int = DEFAULT_WORKERS,
    max_overlap_sec: float = DEFAULT_MAX_OVERLAP_SEC,
    force: bool = False,
    step_timeout_sec: int = DEFAULT_STEP_TIMEOUT_SEC,
    summary_output: Path | None = None,
    cli_runner: Callable[[Path, Path, list[str], int], dict] | None = None,
) -> dict:
    """Run parallel align + retime + cue micro-overlap clamp + captions + mix across deduplicated projects."""
    workspace = workspace.resolve()
    if workers < 1 or workers > 16:
        raise ValueError("workers must be between 1 and 16")
    runner = cli_runner or _default_cli_runner
    unique_projects = list(dict.fromkeys(
        (p.resolve() if p.is_absolute() else (workspace / p).resolve())
        for p in projects
    ))

    lock = threading.Lock()
    rows: list[dict] = []
    errors: list[dict] = []

    def _checkpoint(complete: bool) -> dict:
        ordered = sorted(rows, key=lambda r: r["project"])
        payload = {
            "schema": SCHEMA,
            "status": "failed" if errors else ("complete" if complete else "in_progress"),
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "workspace": str(workspace),
            "workers": workers,
            "total_count": len(unique_projects),
            "completed_count": sum(1 for r in ordered if r["status"] == "aligned_and_mixed"),
            "skipped_count": sum(1 for r in ordered if r["status"] == "skipped_up_to_date"),
            "failed_count": len(errors),
            "clamped_cues_total": sum(int(r.get("clamped_micro_overlaps", 0)) for r in ordered),
            "episodes": ordered,
            "errors": list(errors),
        }
        if summary_output is not None:
            write_json_atomic(summary_output, payload)
        return payload

    active: list[Path] = []
    for proj in unique_projects:
        rel = str(proj.relative_to(workspace)) if proj.is_relative_to(workspace) else str(proj)
        if not force and is_episode_align_mix_current(proj):
            rows.append({
                "project": rel,
                "status": "skipped_up_to_date",
                "clamped_micro_overlaps": 0,
            })
        else:
            active.append(proj)
    _checkpoint(complete=not active)

    def _process_one(proj: Path) -> None:
        rel = str(proj.relative_to(workspace)) if proj.is_relative_to(workspace) else str(proj)
        try:
            runner(workspace, proj, ["align", "--python", whisper_python, "--model", model, "--device", device], step_timeout_sec)
            runner(workspace, proj, ["retime"], step_timeout_sec)
            cues_path = proj / "audio/alignment/cues.proposed.json"
            clamped = clamp_cues_file(cues_path, max_overlap=max_overlap_sec) if cues_path.is_file() else 0
            cap_res = runner(
                workspace,
                proj,
                [
                    "captions",
                    "--cues",
                    str(cues_path),
                    "--clamp-micro-overlap",
                    str(max_overlap_sec),
                    "--sync-captions-json",
                ],
                step_timeout_sec,
            )
            clamped += int(cap_res.get("clamped_micro_overlaps", 0) or 0)
            mix_res = runner(workspace, proj, ["mix"], step_timeout_sec)
            row = {
                "project": rel,
                "status": "aligned_and_mixed",
                "cues": cap_res.get("cues", 0),
                "clamped_micro_overlaps": clamped,
                "audio": mix_res.get("audio"),
            }
            with lock:
                rows.append(row)
                _checkpoint(complete=False)
        except Exception as exc:
            with lock:
                errors.append({"project": rel, "error": str(exc)})
                _checkpoint(complete=False)

    if active:
        eff_workers = min(workers, len(active))
        if eff_workers > 1:
            with cf.ThreadPoolExecutor(max_workers=eff_workers) as pool:
                list(pool.map(_process_one, active))
        else:
            for proj in active:
                _process_one(proj)

    return _checkpoint(complete=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", type=Path, default=Path(os.environ.get("MED_AUTOCAST_WORKSPACE_ROOT", ".")))
    ap.add_argument("--project", type=Path, action="append", default=[], help="Target episode project directory (repeatable)")
    ap.add_argument("--projects-glob", help="Workspace-relative glob pattern (e.g. 'productions/*/*/newstandard_*')")
    ap.add_argument("--python", default=sys.executable, help="Python interpreter with Whisper installed")
    ap.add_argument("--model", default="small")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--max-overlap-sec", type=float, default=DEFAULT_MAX_OVERLAP_SEC)
    ap.add_argument("--step-timeout-sec", type=int, default=DEFAULT_STEP_TIMEOUT_SEC)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()

    ws = args.workspace.resolve()
    targets: list[Path] = list(args.project)
    if args.projects_glob:
        targets.extend(sorted(p for p in ws.glob(args.projects_glob) if p.is_dir() and (p / "project.json").is_file()))
    if not targets:
        ap.error("Provide at least one --project or matching --projects-glob")

    res = run_batch_align_mix(
        ws,
        targets,
        whisper_python=args.python,
        model=args.model,
        device=args.device,
        workers=args.workers,
        max_overlap_sec=args.max_overlap_sec,
        force=args.force,
        step_timeout_sec=args.step_timeout_sec,
        summary_output=args.output.resolve() if args.output else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["failed_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
