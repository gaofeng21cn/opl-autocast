#!/usr/bin/env python3
"""Install the current shared AutoCast v2 kit into episodes that still run an older kit.

Synchronizes all `.ts` modules in `templates/animation/paper_theatre/src/kit/` (including
`cameraDirector.ts`, `puppetRig.ts`, `papercutStage.ts`, `theatreDirector.ts`,
`bespokeCanvasScenes.ts`, `staging.ts`, `actions.ts`, etc.) into each episode's `src/kit/`.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import yaml


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--series", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    workspace = args.workspace.resolve()
    template_kit = workspace / "templates/animation/paper_theatre/src/kit"
    config = yaml.safe_load((workspace / "workbench.yaml").read_text(encoding="utf-8")) or {}
    kit_files = sorted(p.name for p in template_kit.glob("*.ts") if p.is_file())

    upgraded, skipped, missing = [], [], []
    for series_id, series in (config.get("series") or {}).items():
        if args.series and args.series != series_id:
            continue
        for episode_id, episode in (series.get("episodes") or {}).items():
            project = workspace / (episode.get("project") or "")
            kit = project / "src/kit"
            if not kit.is_dir():
                missing.append(f"{series_id}/{episode_id}")
                continue
            stale = [
                name
                for name in kit_files
                if not (kit / name).is_file() or (kit / name).read_bytes() != (template_kit / name).read_bytes()
            ]
            if not stale:
                skipped.append(f"{series_id}/{episode_id}")
                continue
            if args.dry_run:
                upgraded.append(f"{series_id}/{episode_id}")
                continue
            for name in kit_files:
                shutil.copy2(template_kit / name, kit / name)
            upgraded.append(f"{series_id}/{episode_id}")

    if args.limit:
        upgraded = upgraded[: args.limit]
    print(
        json.dumps(
            {
                "schema": "kit_upgrade/v2",
                "kit_module_count": len(kit_files),
                "upgraded": len(upgraded),
                "already_current": len(skipped),
                "missing_kit": len(missing),
                "dry_run": args.dry_run,
                "episodes": upgraded[:12],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
