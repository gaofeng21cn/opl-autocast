#!/usr/bin/env python3
"""Drift guard & single-core sync tool between `opl-autocast` (canonical core) and sibling `med-autocast`.

Domain-specific medical scripts listed in `DOMAIN_ALLOWLIST` are intentionally allowed to differ.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sys

DOMAIN_ALLOWLIST: frozenset[str] = frozenset({
    "media_asset_library.py",
    "pack_papercut_rig.py",
})


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_copy(src: pathlib.Path, dst: pathlib.Path) -> None:
    tmp = dst.with_name(f".{dst.name}.sync.{os.getpid()}")
    try:
        data = src.read_bytes()
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, src.stat().st_mode & 0o777)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def compare_core_scripts(source_root: pathlib.Path, target_root: pathlib.Path) -> dict:
    src_dir = source_root / "runtime" / "workbench" / "scripts"
    dst_dir = target_root / "runtime" / "workbench" / "scripts"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Source scripts dir missing: {src_dir}")
    if not dst_dir.is_dir():
        raise FileNotFoundError(f"Target scripts dir missing: {dst_dir}")

    src_files = {p.name: p for p in src_dir.iterdir() if p.is_file() and p.suffix in (".py", ".mjs")}
    dst_files = {p.name: p for p in dst_dir.iterdir() if p.is_file() and p.suffix in (".py", ".mjs")}
    shared = sorted(set(src_files) & set(dst_files))

    identical: list[str] = []
    allowlisted: list[str] = []
    drifted: list[str] = []
    for name in shared:
        if name in DOMAIN_ALLOWLIST:
            allowlisted.append(name)
            continue
        if _sha256(src_files[name]) == _sha256(dst_files[name]):
            identical.append(name)
        else:
            drifted.append(name)

    return {
        "schema": "opl.core_script_drift_report.v1",
        "source_scripts_dir": str(src_dir),
        "target_scripts_dir": str(dst_dir),
        "shared_total": len(shared),
        "identical_count": len(identical),
        "domain_allowlisted": allowlisted,
        "drifted": drifted,
        "drifted_count": len(drifted),
        "ok": len(drifted) == 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    ap.add_argument("--target", type=pathlib.Path, default=None, help="Sibling med-autocast repository root")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Exit 1 if any non-allowlisted shared script drifted")
    mode.add_argument("--apply", action="store_true", help="Sync drifted shared core scripts from source to target")
    args = ap.parse_args()

    source_root = args.source.resolve()
    target_root = (args.target or (source_root.parent / "med-autocast")).resolve()
    report = compare_core_scripts(source_root, target_root)

    if args.apply and report["drifted"]:
        src_dir = source_root / "runtime" / "workbench" / "scripts"
        dst_dir = target_root / "runtime" / "workbench" / "scripts"
        for name in report["drifted"]:
            _atomic_copy(src_dir / name, dst_dir / name)
        report = compare_core_scripts(source_root, target_root)
        report["applied"] = True

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
