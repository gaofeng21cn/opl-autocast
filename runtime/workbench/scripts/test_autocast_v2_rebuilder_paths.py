#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for V4 isolated release companion asset-root discovery."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import autocast_v2_rebuilder as avr


class AutocastV2RebuilderPathsTest(unittest.TestCase):
    def test_isolated_release_resolves_workspace_from_content_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            release_autocast = root / "releases" / "rev_123" / "autocast"
            release_autocast.mkdir(parents=True)
            ws = root / "demo_ws"
            content = ws / "demo-content-matrix"
            assets_tools = ws / "opl-autocast-assets" / "tools"
            content.mkdir(parents=True)
            assets_tools.mkdir(parents=True)
            (assets_tools / "audit_episode_fitness.py").write_text("# stub\n", encoding="utf-8")

            env_map = {"content_root": str(content)}
            with mock.patch.object(avr, "_v4_cfg_get", side_effect=lambda k, d=None: env_map.get(k, d)):
                resolved = avr._resolve_workspace_root(release_autocast)
            self.assertEqual(resolved, ws)

    def test_sibling_layout_prefers_autocast_parent_when_assets_exist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            ac_root = ws / "opl-autocast"
            (ws / "opl-autocast-assets").mkdir(parents=True)
            ac_root.mkdir(parents=True)
            with mock.patch.object(avr, "_v4_cfg_get", side_effect=lambda k, d=None: d):
                resolved = avr._resolve_workspace_root(ac_root)
            self.assertEqual(resolved, ws)

    def test_explicit_workspace_root_wins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "explicit_ws"
            ac_root = Path(td) / "releases" / "rev_9" / "autocast"
            ac_root.mkdir(parents=True)
            with mock.patch.object(
                avr, "_v4_cfg_get", side_effect=lambda k, d=None: str(ws) if k == "workspace_root" else d
            ):
                resolved = avr._resolve_workspace_root(ac_root)
            self.assertEqual(resolved, ws)

    def test_module_reimport_discovers_content_root_sibling_tools(self) -> None:
        import importlib

        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            content = ws / "demo-content-matrix"
            assets_tools = ws / "opl-autocast-assets" / "tools"
            content.mkdir(parents=True)
            assets_tools.mkdir(parents=True)
            (assets_tools / "audit_episode_fitness.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"OPL_CONTENT_ROOT": str(content), "OPL_WORKSPACE_ROOT": ""},
                clear=False,
            ):
                importlib.reload(avr)
                self.assertEqual(avr.OPL_ASSETS_TOOLS_DIR, assets_tools)


if __name__ == "__main__":
    unittest.main()
