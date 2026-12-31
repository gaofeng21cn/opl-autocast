#!/usr/bin/env python3
"""ManimCE v3.0.0 (`clip_render`) programmable mechanism host & template runner.

Features:
  - Programmable host: executes per-episode `engine_params.scene_script` (+ optional `scene_class`)
    under fail-closed `project_root` path sandboxing, with `opl_manim_sdk.OplMechanismScene` on `PYTHONPATH`.
  - Built-in floor templates in `templates/`:
      * `circadian_phase_shift` (default)
      * `exponential_half_life`
  - Shared `opl.theme_tokens.v1` injection (`cfg.theme_tokens`).
  - Lossless RGBA transparent QuickTime output (`-t --format=mov`) when `cfg.alpha` or `engine_params.transparent`.
  - Stage chrome decoupling (`chrome_mode: "external"` default, `"legacy_inset"` backward-compatible).
"""

from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ENGINE_DIR = Path(__file__).resolve().parent
SHARED_DIR = ENGINE_DIR.parent / "shared"
for _p in (str(ENGINE_DIR), str(SHARED_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from theme_tokens import SandboxPathError, resolve_sandboxed_script_path, resolve_theme_tokens  # noqa: E402

BUILTIN_TEMPLATES: dict[str, tuple[str, str]] = {
    "circadian_phase_shift": ("circadian_phase_shift.py", "CircadianPhaseShiftScene"),
    "exponential_half_life": ("exponential_half_life.py", "ExponentialHalfLifeScene"),
}


def _discover_scene_class_from_ast(script_path: Path) -> str:
    src = script_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(script_path))
    preferred_opl: list[str] = []
    fallback_scene: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if node.name in ("OplMechanismScene", "Scene"):
            continue
        base_names: list[str] = []
        for b in node.bases:
            if isinstance(b, ast.Name):
                base_names.append(b.id)
            elif isinstance(b, ast.Attribute):
                base_names.append(b.attr)
        if "OplMechanismScene" in base_names:
            preferred_opl.append(node.name)
        elif any(n.endswith("Scene") for n in base_names) or node.name.endswith("Scene"):
            fallback_scene.append(node.name)
    if preferred_opl:
        return preferred_opl[0]
    if fallback_scene:
        return fallback_scene[0]
    raise ValueError(f"No Manim Scene subclass found in {script_path.name}; specify engine_params.scene_class")


def _run_manim_isolated(cmd: list[str], env: dict[str, str], timeout_sec: int) -> None:
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=_V4_DEVNULL,
        stdout=sys.stderr,
        stderr=sys.stderr,
        start_new_session=True,
    )
    try:
        rc = proc.wait(timeout=timeout_sec)
    except _v4_timeout_err as exc:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except _v4_timeout_err:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait(timeout=2.0)
        raise RuntimeError(f"manim_mechanism timed out after {timeout_sec}s") from exc
    if rc != 0:
        raise _v4_cmd_err(rc, cmd)


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: producer.py <stream_cfg.json>", file=sys.stderr)
        raise SystemExit(1)

    cfg: dict[str, Any] = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    width = int(cfg.get("width", 1280))
    height = int(cfg.get("height", 720))
    fps = int(cfg.get("fps", 24))
    duration = float(cfg.get("duration", 10.0))
    clip_out = Path(cfg["clip_out"]).resolve()
    project_root = Path(cfg.get("project_root") or cfg.get("project_dir") or clip_out.parent).resolve()
    params: dict[str, Any] = dict(cfg.get("engine_params") or {})

    transparent = bool(cfg.get("alpha") or params.get("transparent"))
    legacy_inset = bool(params.get("stage_inset"))
    raw_chrome_mode = str(params.get("chrome_mode") or "").strip()
    if raw_chrome_mode in ("external", "legacy_inset", "none"):
        chrome_mode = raw_chrome_mode
    elif legacy_inset:
        chrome_mode = "legacy_inset"
    else:
        chrome_mode = "external"

    default_preset = (
        str(params.get("theme_preset") or "").strip()
        or ("papercut_warm" if legacy_inset else "papercut_warm")
    )
    legacy_dark_override: dict[str, Any] | None = None
    if not cfg.get("theme_tokens") and not params.get("theme_tokens") and not params.get("theme_preset"):
        if not legacy_inset and raw_chrome_mode == "":
            # When invoked standalone without explicit theme_tokens or inset, use papercut_warm in external mode
            pass
    tokens = resolve_theme_tokens(
        default_preset,
        legacy_dark_override,
        cfg.get("theme_tokens") if isinstance(cfg.get("theme_tokens"), dict) else None,
        params.get("theme_tokens") if isinstance(params.get("theme_tokens"), dict) else None,
    )

    raw_scene_script = str(params.get("scene_script") or "").strip()
    if raw_scene_script:
        try:
            scene_file = resolve_sandboxed_script_path(
                raw_scene_script,
                project_root,
                ENGINE_DIR,
                must_exist=True,
                allowed_suffixes=(".py",),
            )
        except SandboxPathError as exc:
            print(f"MANIM_SANDBOX_ERROR: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
        scene_class = str(params.get("scene_class") or "").strip() or _discover_scene_class_from_ast(scene_file)
    else:
        tpl_key = str(params.get("template") or "circadian_phase_shift").strip()
        tpl_entry = BUILTIN_TEMPLATES.get(tpl_key) or BUILTIN_TEMPLATES["circadian_phase_shift"]
        scene_file = (ENGINE_DIR / "templates" / tpl_entry[0]).resolve()
        scene_class = str(params.get("scene_class") or tpl_entry[1]).strip()

    job_payload: dict[str, Any] = dict(params)
    job_payload.update(
        {
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
            "transparent": transparent,
            "chrome_mode": chrome_mode,
            "theme_tokens": tokens,
            "engine_params": params,
            "project_root": str(project_root),
        }
    )

    out_ext = "mov" if transparent else "mp4"
    out_name = f"manim_out.{out_ext}"
    timeout_sec = max(60, int(_v4_cfg_get('manim_timeout_sec', "240")))

    work = Path(tempfile.mkdtemp(prefix="opl_manim_v3_"))
    try:
        media_dir = work / "media"
        env = dict(os.environ)
        env["OPL_MANIM_JOB_JSON"] = json.dumps(job_payload, ensure_ascii=False)
        py_paths = [str(ENGINE_DIR), str(SHARED_DIR), str(scene_file.parent)]
        if env.get("PYTHONPATH"):
            py_paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(py_paths)

        cmd = [
            sys.executable,
            "-m",
            "manim",
            "render",
            "--disable_caching",
            "-r",
            f"{width},{height}",
            "--fps",
            str(fps),
            "--media_dir",
            str(media_dir),
        ]
        if transparent:
            cmd.extend(["-t", "--format=mov"])
        cmd.extend(["-o", out_name, str(scene_file), scene_class])

        _run_manim_isolated(cmd, env, timeout_sec)
        found = list(media_dir.rglob(out_name))
        if not found:
            raise RuntimeError(f"Manim did not produce {out_name} in {media_dir}")
        clip_out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(found[0], clip_out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
