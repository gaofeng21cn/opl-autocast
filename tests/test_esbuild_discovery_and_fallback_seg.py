from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import autocast_v2_rebuilder as av2  # noqa: E402
import chinese_prosody_lexicon as cpl  # noqa: E402


class TestEsbuildDiscoveryAndFallbackSeg(unittest.TestCase):
    def test_discover_shared_esbuild_bin_falls_back_to_studio_repo_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl-esbuild-fb-") as td:
            root = Path(td)
            fake_bin = (
                root
                / "studios"
                / "general-science-video"
                / ".cache"
                / "node-deps"
                / "9c3c9463ddcd2e87"
                / "node_modules"
                / ".bin"
                / "esbuild"
            )
            fake_bin.parent.mkdir(parents=True, exist_ok=True)
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with (
                mock.patch.object(av2, "SHARED_ESBUILD_CANDIDATES", []),
                mock.patch.object(av2, "SHARED_NODE_PATH_DIRS", []),
                mock.patch.object(av2, "GSV_ROOT", root / "missing_gsv"),
                mock.patch.object(av2, "MSV_ROOT", root / "missing_msv"),
                mock.patch.dict(os.environ, {"OPL_STUDIO_REPO_ROOT": str(root)}),
            ):
                found = av2._discover_shared_esbuild_bin()
                self.assertEqual(found, fake_bin)
                node_paths = av2._discover_shared_node_path_dirs()
                self.assertIn(str(fake_bin.parents[1]), node_paths)

    def test_fallback_segment_cjk_run_without_jieba(self) -> None:
        toks = cpl._fallback_segment_cjk_run("高血压患者吃阿司匹林", set())
        self.assertIsInstance(toks, list)
        self.assertEqual("".join(toks), "高血压患者吃阿司匹林")
        self.assertIn("高血压", toks)


if __name__ == "__main__":
    unittest.main()
