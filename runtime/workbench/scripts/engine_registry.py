#!/usr/bin/env python3
"""Isomorphic Python discovery & capability probe for pluggable animation engines.

Mirrors `runtime/opl-renderd/src/engines.rs`:
- Scans `<runtime>/engines/*/engine.manifest.json`
- Scans `<workbench>/engines/*/engine.manifest.json`
- Scans `OPL_ENGINE_PLUGIN_PATHS` (OS path-list separated)
- Tolerates unknown manifest fields for forward compatibility.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_ENGINE_ID = "papercut_theatre"
SKIP_DIRS = {"node_modules", "__pycache__", ".git", "target", ".cache", "dist"}


def _default_workbench_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _hash_path_recursive(base: Path, target: Path, agg: hashlib._Hash) -> None:
    if target.is_file():
        try:
            rel = target.relative_to(base).as_posix()
        except ValueError:
            rel = str(target)
        sh = _sha256_file(target)
        if sh:
            agg.update(f"{rel}:{sh}\n".encode("utf-8"))
        return
    if target.is_dir():
        for p in sorted(target.iterdir()):
            if p.name in SKIP_DIRS:
                continue
            _hash_path_recursive(base, p, agg)


def compute_plugin_digest(engine_dir: Path, manifest: dict[str, Any]) -> str:
    agg = hashlib.sha256()
    mf_sha = _sha256_file(engine_dir / "engine.manifest.json")
    if mf_sha:
        agg.update(f"engine.manifest.json:{mf_sha}\n".encode("utf-8"))
    qp = manifest.get("qa_profile")
    if isinstance(qp, str) and qp.strip():
        qp_sha = _sha256_file(engine_dir / qp.strip())
        if qp_sha:
            agg.update(f"qa_profile:{qp_sha}\n".encode("utf-8"))
    digest_paths = manifest.get("digest_paths")
    if isinstance(digest_paths, list) and digest_paths:
        for rel in digest_paths:
            p = engine_dir / str(rel)
            if p.exists():
                _hash_path_recursive(engine_dir, p, agg)
            else:
                agg.update(f"{rel}:MISSING\n".encode("utf-8"))
    else:
        _hash_path_recursive(engine_dir, engine_dir, agg)
    return agg.hexdigest()


def resolve_manim_python() -> str | None:
    env_p = os.environ.get("OPL_MANIM_PYTHON", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    home_cand = Path.home() / ".opl/venvs/manim/bin/python"
    if home_cand.is_file():
        return str(home_cand)
    if shutil.which("manim"):
        return shutil.which("python3")
    return None


def resolve_blender_bin() -> str | None:
    env_p = os.environ.get("OPL_BLENDER_BIN", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    mac_app = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    if mac_app.is_file():
        return str(mac_app)
    return shutil.which("blender")


def _node_pkg_exists(workbench_dir: Path, pkg: str) -> bool:
    if (workbench_dir / "node_modules" / pkg).exists():
        return True
    if (workbench_dir.parent / "engines/node_modules" / pkg).exists():
        return True
    return False


def check_capability(cap: str, workbench_dir: Path, probe_manim: bool = False) -> bool:
    if cap == "node":
        return shutil.which("node") is not None
    if cap in ("python3", "python"):
        return shutil.which("python3") is not None
    if cap == "ffmpeg":
        return shutil.which("ffmpeg") is not None
    if cap == "skia_canvas":
        return _node_pkg_exists(workbench_dir, "skia-canvas")
    if cap == "roughjs":
        return _node_pkg_exists(workbench_dir, "roughjs")
    if cap == "d3":
        return _node_pkg_exists(workbench_dir, "d3-shape") and _node_pkg_exists(workbench_dir, "d3-scale")
    if cap == "three":
        return _node_pkg_exists(workbench_dir, "three")
    if cap == "ws":
        return _node_pkg_exists(workbench_dir, "ws")
    if cap == "playwright_webgl":
        return _node_pkg_exists(workbench_dir, "playwright") and _node_pkg_exists(workbench_dir, "three")
    if cap == "python_manim":
        py = resolve_manim_python()
        if not py:
            return False
        if not probe_manim:
            return True
        try:
            r = subprocess.run([py, "-c", "import manim"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    if cap == "blender_bpy":
        return resolve_blender_bin() is not None
    if cap == "comfyui_local":
        return False
    return True


def _collect_manifests(root: Path, out: list[Path]) -> None:
    if not root.exists():
        return
    if root.is_file() and root.name == "engine.manifest.json":
        out.append(root)
        return
    direct = root / "engine.manifest.json"
    if direct.is_file():
        out.append(direct)
        return
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if child.is_dir():
                mf = child / "engine.manifest.json"
                if mf.is_file():
                    out.append(mf)


def discover_engines(
    workbench_dir: Path | None = None,
    extra_roots: list[Path] | None = None,
    probe_runtime: bool = False,
) -> dict[str, dict[str, Any]]:
    wb = (workbench_dir or _default_workbench_dir()).resolve()
    roots: list[Path] = [wb.parent / "engines", wb / "engines"]
    env_paths = os.environ.get("OPL_ENGINE_PLUGIN_PATHS", "").strip()
    if env_paths:
        for tok in env_paths.split(os.pathsep):
            if tok.strip():
                roots.append(Path(tok.strip()))
    if extra_roots:
        roots.extend(extra_roots)

    manifests: list[Path] = []
    for r in roots:
        _collect_manifests(r, manifests)

    engines: dict[str, dict[str, Any]] = {}
    for mf in manifests:
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        eid = str(data.get("engine_id") or "").strip()
        if not eid:
            continue
        req = [str(x) for x in (data.get("required_capabilities") or [])]
        opt = [str(x) for x in (data.get("optional_capabilities") or [])]
        missing = [c for c in req if not check_capability(c, wb, probe_manim=probe_runtime)]
        qa_profile_doc: dict[str, Any] | None = None
        qp_rel = data.get("qa_profile")
        if isinstance(qp_rel, str) and (mf.parent / qp_rel).is_file():
            try:
                qa_profile_doc = json.loads((mf.parent / qp_rel).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                qa_profile_doc = None
        engines[eid] = {
            "engine_id": eid,
            "semver": str(data.get("semver") or "0.1.0"),
            "display_name": str(data.get("display_name") or eid),
            "description": str(data.get("description") or ""),
            "protocol": str(data.get("protocol") or "raw_rgba_stream"),
            "uses_skia_warm_pool": bool(data.get("uses_skia_warm_pool", False)),
            "styles": [str(x) for x in (data.get("styles") or [])],
            "required_capabilities": req,
            "optional_capabilities": opt,
            "missing_capabilities": missing,
            "available": len(missing) == 0,
            "maturity": str(data.get("maturity") or "experimental"),
            "engine_dir": str(mf.parent),
            "manifest_path": str(mf),
            "manifest_sha256": compute_plugin_digest(mf.parent, data),
            "qa_profile_id": (qa_profile_doc or {}).get("profile_id") or eid,
            "qa_profile": qa_profile_doc,
        }
    return engines


def main() -> None:
    parser = argparse.ArgumentParser(description="OPL AutoCast pluggable animation engine registry CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list")
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--probe", action="store_true")
    p_ins = sub.add_parser("inspect")
    p_ins.add_argument("engine_id")
    p_ins.add_argument("--probe", action="store_true")
    sub.add_parser("probe")

    args = parser.parse_args()
    if args.cmd == "list":
        engines = discover_engines(probe_runtime=args.probe)
        if args.json:
            print(json.dumps(engines, ensure_ascii=False, indent=2))
        else:
            for eid, info in engines.items():
                mark = "READY" if info["available"] else f"MISSING:{','.join(info['missing_capabilities'])}"
                print(f"{eid:20s} v{info['semver']:6s} [{info['protocol']:15s}] {info['maturity']:12s} {mark}")
    elif args.cmd == "inspect":
        engines = discover_engines(probe_runtime=args.probe)
        if args.engine_id not in engines:
            print(json.dumps({"error": f"unknown_engine:{args.engine_id}"}, ensure_ascii=False), file=sys.stderr)
            raise SystemExit(1)
        print(json.dumps(engines[args.engine_id], ensure_ascii=False, indent=2))
    elif args.cmd == "probe":
        engines = discover_engines(probe_runtime=True)
        print(json.dumps({
            "manim_python": resolve_manim_python(),
            "blender_bin": resolve_blender_bin(),
            "engine_count": len(engines),
            "available_count": sum(1 for e in engines.values() if e["available"]),
            "engines": {k: {"available": v["available"], "missing": v["missing_capabilities"], "protocol": v["protocol"]} for k, v in engines.items()},
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
