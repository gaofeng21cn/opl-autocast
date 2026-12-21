#!/usr/bin/env python3
"""Unit tests for `scripts/sync_med_autocast_core.py`."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import sync_med_autocast_core as sync_mod  # noqa: E402


class TestSyncMedAutocastCore(unittest.TestCase):
    def test_detects_drift_and_respects_domain_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "opl-autocast"
            dst = pathlib.Path(td) / "med-autocast"
            s_dir = src / "runtime/workbench/scripts"
            d_dir = dst / "runtime/workbench/scripts"
            s_dir.mkdir(parents=True)
            d_dir.mkdir(parents=True)

            (s_dir / "shared.py").write_text("VALUE = 2\n", encoding="utf-8")
            (d_dir / "shared.py").write_text("VALUE = 1\n", encoding="utf-8")
            (s_dir / "media_asset_library.py").write_text("# core\n", encoding="utf-8")
            (d_dir / "media_asset_library.py").write_text("# medical\n", encoding="utf-8")

            rep = sync_mod.compare_core_scripts(src, dst)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["drifted"], ["shared.py"])
            self.assertEqual(rep["domain_allowlisted"], ["media_asset_library.py"])

            sync_mod._atomic_copy(s_dir / "shared.py", d_dir / "shared.py")
            rep2 = sync_mod.compare_core_scripts(src, dst)
            self.assertTrue(rep2["ok"])
            self.assertEqual(rep2["drifted_count"], 0)


if __name__ == "__main__":
    unittest.main()
