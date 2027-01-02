#!/usr/bin/env python3
"""ManimCE v3.0.0 (`clip_render`) programmable mechanism host & template runner."""
from __future__ import annotations
import ast, json, os, pathlib as _v4_pl, shutil, signal, subprocess, sys, tempfile
from pathlib import Path
from typing import Any

for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / "workbench" / "scripts", _a):
        if (_c / "workbench_core" / "native_exec.py").is_file() and str(_c) not in sys.path:
            sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get
from workbench_core.native_exec import NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, DEVNULL_SENTINEL as _V4_DEVNULL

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
    preferred, fallback = [], []
    for node in ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path)).body:
        if not isinstance(node, ast.ClassDef) or node.name in ("OplMechanismScene", "Scene"):
            continue
        bases = [b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "") for b in node.bases]
        if "OplMechanismScene" in bases:
            preferred.append(node.name)
        elif any(n.endswith("Scene") for n in bases) or node.name.endswith("Scene"):
            fallback.append(node.name)
    if preferred or fallback:
        return (preferred or fallback)[0]
    raise ValueError(f"No Manim Scene subclass found in {script_path.name}; specify engine_params.scene_class")


def _run_manim_isolated(cmd: list[str], env: dict[str, str], timeout_sec: int) -> None:
    proc = subprocess.Popen(cmd, env=env, stdin=_V4_DEVNULL, stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
    try:
        rc = proc.wait(timeout=timeout_sec)
    except _v4_timeout_err as exc:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try: os.killpg(proc.pid, sig)
            except OSError:
                if sig == signal.SIGKILL: proc.kill()
            try: proc.wait(timeout=2.0); break
            except _v4_timeout_err: continue
        raise RuntimeError(f"manim_mechanism timed out after {timeout_sec}s") from exc
    if rc != 0:
        raise _v4_cmd_err(rc, cmd)


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: producer.py <stream_cfg.json>", file=sys.stderr)
        raise SystemExit(1)
    cfg: dict[str, Any] = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    w, h, fps, dur = int(cfg.get("width", 1280)), int(cfg.get("height", 720)), int(cfg.get("fps", 24)), float(cfg.get("duration", 10.0))
    clip_out = Path(cfg["clip_out"]).resolve()
    project_root = Path(cfg.get("project_root") or cfg.get("project_dir") or clip_out.parent).resolve()
    params = dict(cfg.get("engine_params") or {})
    transparent = bool(cfg.get("alpha") or params.get("transparent"))
    raw_mode = str(params.get("chrome_mode") or "").strip()
    chrome_mode = raw_mode if raw_mode in ("external", "legacy_inset", "none") else ("legacy_inset" if params.get("stage_inset") else "external")
    tokens = resolve_theme_tokens(
        str(params.get("theme_preset") or "").strip() or "papercut_warm",
        None,
        cfg.get("theme_tokens") if isinstance(cfg.get("theme_tokens"), dict) else None,
        params.get("theme_tokens") if isinstance(params.get("theme_tokens"), dict) else None,
    )
    if (raw_scene := str(params.get("scene_script") or "").strip()):
        try:
            scene_file = resolve_sandboxed_script_path(raw_scene, project_root, ENGINE_DIR, must_exist=True, allowed_suffixes=(".py",))
        except SandboxPathError as exc:
            print(f"MANIM_SANDBOX_ERROR: {exc}", file=sys.stderr); raise SystemExit(2) from exc
        scene_class = str(params.get("scene_class") or "").strip() or _discover_scene_class_from_ast(scene_file)
    else:
        tpl_file, tpl_cls = BUILTIN_TEMPLATES.get(str(params.get("template") or "circadian_phase_shift").strip()) or BUILTIN_TEMPLATES["circadian_phase_shift"]
        scene_file, scene_class = (ENGINE_DIR / "templates" / tpl_file).resolve(), str(params.get("scene_class") or tpl_cls).strip()

    job_payload = {**params, "width": w, "height": h, "fps": fps, "duration": dur, "transparent": transparent, "chrome_mode": chrome_mode, "theme_tokens": tokens, "engine_params": params, "project_root": str(project_root)}
    out_name = f"manim_out.{'mov' if transparent else 'mp4'}"
    timeout_sec = max(60, int(_v4_cfg_get("manim_timeout_sec", "240")))
    work = Path(tempfile.mkdtemp(prefix="opl_manim_v3_"))
    try:
        media_dir = work / "media"
        env = {**os.environ, "OPL_MANIM_JOB_JSON": json.dumps(job_payload, ensure_ascii=False)}
        py_paths = [str(ENGINE_DIR), str(SHARED_DIR), str(scene_file.parent)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
        env["PYTHONPATH"] = os.pathsep.join(py_paths)
        cmd = [sys.executable, "-m", "manim", "render", "--disable_caching", "-r", f"{w},{h}", "--fps", str(fps), "--media_dir", str(media_dir)] + (["-t", "--format=mov"] if transparent else []) + ["-o", out_name, str(scene_file), scene_class]
        _run_manim_isolated(cmd, env, timeout_sec)
        if not (found := list(media_dir.rglob(out_name))):
            raise RuntimeError(f"Manim did not produce {out_name} in {media_dir}")
        clip_out.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(found[0], clip_out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
