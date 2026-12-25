#!/usr/bin/env python3
"""Regression tests for lemo-opuscar P0 styles, `ws` dep fix, and instrument_sampler."""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SHARED_DIR = REPO_ROOT / "runtime/engines/shared"
STYLES_DIR = REPO_ROOT / "runtime/workbench/templates/animation/styles"
PT_SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/templates/animation/paper_theatre/scripts"

sys.path.insert(0, str(SHARED_DIR))
sys.path.insert(0, str(PT_SCRIPTS_DIR))

import theme_tokens as tt  # noqa: E402

P0_PRESETS = (
    "archive_light_table",
    "transit_schematic",
    "microscope_darkfield",
    "thermal_radiometric",
)
P0_STYLES = (
    ("archive_light_table", "runtime/engines/motion_editorial/templates/archive_light_table.mjs"),
    ("transit_schematic", "runtime/engines/motion_editorial/templates/transit_schematic.mjs"),
    ("microscope_darkfield", "runtime/engines/three_npr_3d/templates/microscope_darkfield.mjs"),
    ("thermal_xray_cutaway", "runtime/engines/three_npr_3d/templates/thermal_xray_cutaway.mjs"),
)
UPSTREAM_PIN_SHA = "439b98af08b04400f8fd8a8dd19cd773c0c96532"


class LemoP0StylesAndSamplerTest(unittest.TestCase):
    def test_01_workbench_package_declares_ws(self) -> None:
        pkg = json.loads((REPO_ROOT / "runtime/workbench/package.json").read_text(encoding="utf-8"))
        deps = pkg.get("dependencies") or {}
        self.assertIn("ws", deps, "three_npr_3d requires explicit ws dependency in package.json")

    def test_02_theme_tokens_include_p0_presets_and_merge(self) -> None:
        reg = tt.load_theme_tokens_registry()
        presets = reg["presets"]
        for pid in P0_PRESETS:
            self.assertIn(pid, presets)
            merged = tt.resolve_theme_tokens(pid, {"palette": {"accent": "#112233"}})
            self.assertEqual(merged["preset_id"], pid)
            self.assertEqual(merged["palette"]["accent"], "#112233")
            self.assertIn("stage_height", merged["layout"])

    def test_03_styles_docs_index_source_and_sandboxed_templates(self) -> None:
        idx = json.loads((STYLES_DIR / "index.json").read_text(encoding="utf-8"))
        by_id = {p["style_id"]: p for p in idx["profiles"]}
        source_md = (STYLES_DIR / "SOURCE.md").read_text(encoding="utf-8")
        self.assertIn(UPSTREAM_PIN_SHA, source_md)

        for style_id, tpl_rel in P0_STYLES:
            self.assertIn(style_id, by_id)
            style_md = STYLES_DIR / style_id / "STYLE.md"
            self.assertTrue(style_md.is_file(), f"Missing {style_md}")
            tpl_abs = REPO_ROOT / tpl_rel
            self.assertTrue(tpl_abs.is_file(), f"Missing template {tpl_abs}")
            engine_dir = tpl_abs.parent.parent
            with tempfile.TemporaryDirectory() as td:
                resolved = tt.resolve_sandboxed_script_path(
                    tpl_abs.name,
                    Path(td),
                    engine_dir=engine_dir,
                    must_exist=True,
                    allowed_suffixes=(".mjs", ".js"),
                )
                self.assertEqual(resolved, tpl_abs.resolve())

    def test_04_instrument_sampler_physical_modeling_and_mock_cc0(self) -> None:
        try:
            import numpy as np
            import soundfile as sf
            import instrument_sampler as ismp
        except ModuleNotFoundError as exc:
            self.skipTest(f"Optional audio DSP dependency missing: {exc}")

        events = [
            (0.0, "cellos", "D3", 1.8, 0.5, -0.2),
            (0.2, "marimba", "A4", 0.7, 0.65, 0.15),
            (0.55, "harp", "F#4", 1.2, 0.55, -0.35),
            (0.9, "woodblock", "high", 0.1, 0.45, 0.3),
        ]
        # Fallback physical-modeling mode (non-existent sample dir)
        with tempfile.TemporaryDirectory() as empty_dir:
            stereo = ismp.render_score(events, 2.2, rate=24000, sample_root=empty_dir)
            self.assertEqual(stereo.shape, (round(2.2 * 24000), 2))
            self.assertEqual(stereo.dtype, np.float32)
            peak = float(np.max(np.abs(stereo)))
            self.assertGreater(peak, 0.05)
            self.assertLessEqual(peak, 1.0)
            self.assertTrue(np.isfinite(stereo).all())

        # Mock CC0 sample library mode
        with tempfile.TemporaryDirectory() as lib_dir:
            root = Path(lib_dir)
            sr = 24000
            t = np.arange(sr // 2, dtype=np.float32) / sr
            tone = 0.6 * np.sin(math.tau * 440.0 * t) * np.exp(-t * 3.0)
            sf.write(str(root / "marimba_a4.wav"), tone, sr)
            (root / "index.json").write_text(
                json.dumps(
                    {
                        "instruments": {
                            "marimba": [
                                {"file": "marimba_a4.wav", "midi": 69, "vel": 0.6, "onset_sec": 0.0, "gain": 1.0}
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            out_wav = root / "score.wav"
            rep = ismp.write_score_wav([(0.0, "marimba", "C5", 0.6, 0.7, 0.0)], 1.0, out_wav, rate=sr, sample_root=root)
            self.assertEqual(rep["mode"], "cc0_sample_library")
            self.assertTrue(out_wav.is_file())
            self.assertGreater(rep["peak"], 0.05)
            self.assertLessEqual(rep["peak"], 1.0)


if __name__ == "__main__":
    unittest.main()
