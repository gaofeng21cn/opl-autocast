#!/usr/bin/env python3
"""OPL AutoCast companion discovery and exact-revision staging for opl-autocast-assets."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ID = "opl-autocast-assets"
NOTE = "公开素材库提供经三底色零溢色质检的通用立体剪纸原件与无词配乐；作者专属形象由私有档案独立挂载。"


def _resolve_opl_bin() -> str | None:
    env_bin = os.environ.get("OPL_BIN", "").strip()
    if env_bin:
        return env_bin
    fw_root = os.environ.get("OPL_FRAMEWORK_ROOT", "").strip()
    if fw_root:
        cand = Path(fw_root) / "bin/opl"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("opl")


def valid(root: Path | None) -> bool:
    return bool(root and (root / "catalog.json").is_file() and (root / "tools/query_assets.py").is_file())


def locate_installed_companion(package_id: str = PACKAGE_ID) -> list[Path]:
    opl = _resolve_opl_bin()
    if not opl:
        return []
    try:
        cp = subprocess.run([opl, "pack", "inspect", package_id, "--json"], capture_output=True, text=True, timeout=20)
        if cp.returncode != 0:
            return []
        payload = json.loads(cp.stdout)
        inst = payload.get("installed") if isinstance(payload, dict) else None
        pkg_root = (inst.get("install_path") or inst.get("dir")) if isinstance(inst, dict) else payload.get("install_path")
        if isinstance(pkg_root, str) and pkg_root.strip():
            p = Path(pkg_root).expanduser()
            return [p] if p.is_dir() else []
    except Exception:
        return []
    return []


def locate(workspace: Path, explicit: Path | None = None) -> tuple[Path | None, str]:
    if explicit:
        return (workspace / explicit).resolve(), "explicit"
    cfg_p = workspace / "workbench.yaml"
    cfg = (yaml.safe_load(cfg_p.read_text(encoding="utf-8")) or {}) if cfg_p.is_file() else {}
    spec = cfg.get("asset_library") or {}
    if spec.get("enabled") is False:
        return None, "disabled"
    if spec.get("root"):
        pref = (workspace / Path(spec["root"]).expanduser()).resolve()
        if valid(pref):
            return pref, "workspace_config"
    candidates: list[Path] = []
    if os.environ.get("OPL_AUTOCAST_ASSETS_ROOT"):
        candidates.append(Path(os.environ["OPL_AUTOCAST_ASSETS_ROOT"]).expanduser())
    candidates.append(workspace.parent / "opl-autocast-assets")
    candidates.append(Path(__file__).resolve().parents[4] / "opl-autocast-assets")
    candidates.extend(locate_installed_companion(PACKAGE_ID))
    for cand in candidates:
        if valid(cand.resolve()):
            return cand.resolve(), "installed_companion"
    return (workspace.parent / "opl-autocast-assets").resolve(), "install_target"


def report(workspace: Path, explicit: Path | None = None) -> dict[str, Any]:
    root, source = locate(workspace, explicit)
    res: dict[str, Any] = {
        "schema": "opl_autocast_assets_status/v1",
        "package_id": PACKAGE_ID,
        "read_only": True,
        "status": "unavailable",
        "repo": str(root) if root else None,
        "discovery": source,
        "blocks_production": False,
        "note": NOTE,
    }
    if root is None:
        res["status"] = "disabled"
    elif valid(root):
        cat = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
        res.update(
            status="available",
            version=cat.get("version"),
            asset_count=len(cat.get("assets") or []),
            audio_count=len(cat.get("audio") or []),
            skill=str(root / "skills/opl-autocast-assets/SKILL.md"),
        )
    return res


def ensure(workspace: Path, explicit: Path | None = None, offline: bool = False) -> dict[str, Any]:
    st = report(workspace, explicit)
    st["read_only"] = False
    if st["status"] in {"available", "disabled"}:
        st["installation"] = "reused_existing" if st["status"] == "available" else "disabled"
        return st
    if offline:
        return {**st, "installation": "not_downloaded", "diagnostic": "offline_mode"}
    opl = _resolve_opl_bin()
    if opl:
        try:
            cp = subprocess.run([opl, "pack", "ensure", PACKAGE_ID, "--json"], capture_output=True, timeout=300)
            if cp.returncode == 0:
                refreshed = report(workspace, explicit)
                return {**refreshed, "read_only": False, "installation": "installed_via_framework"}
        except Exception:
            pass
    return {**st, "installation": "not_downloaded"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", nargs="?", default="status", choices=["status", "ensure", "query", "stage"])
    ap.add_argument("--workspace", type=Path, default=Path("."))
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--query", default="")
    ap.add_argument("--category", default="")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--asset-id", action="append", default=[])
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()

    ws = args.workspace.resolve()
    if args.action == "ensure":
        print(json.dumps(ensure(ws, args.root, offline=args.offline), ensure_ascii=False, indent=2))
        return 0
    st = report(ws, args.root)
    if args.action == "status" or st["status"] != "available":
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    qtool = Path(st["repo"]) / "tools/query_assets.py"
    cmd = [sys.executable, str(qtool)]
    if args.action == "query":
        if args.query:
            cmd.extend(["--query", args.query])
        if args.category:
            cmd.extend(["--category", args.category])
    elif args.action == "stage":
        if not args.project:
            raise SystemExit("--project is required for stage")
        cmd.extend(["--stage-to-project", str((ws / args.project).resolve())])
        for aid in args.asset_id:
            cmd.extend(["--asset-id", aid])
    cp = subprocess.run(cmd, capture_output=True, text=True, check=True)
    print(cp.stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
