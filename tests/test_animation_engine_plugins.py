#!/usr/bin/env python3
"""Unit tests for pluggable animation engine registry, storyboard/v3 validation, and hybrid framing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine_registry import discover_engines  # noqa: E402
from render_hybrid_episode import compute_shot_frame_spans  # noqa: E402
from validate_paper_theatre_storyboard import validate  # noqa: E402


class AnimationEnginePluginTests(unittest.TestCase):
    def test_discovers_all_seven_builtin_plugins(self) -> None:
        engines = discover_engines(probe_runtime=False)
        expected = {
            "papercut_theatre",
            "motion_editorial",
            "soft_rig_2d",
            "manim_mechanism",
            "three_npr_3d",
            "blender_gp3",
            "hybrid_flf_broll",
        }
        self.assertTrue(expected.issubset(set(engines.keys())), f"missing: {expected - set(engines.keys())}")
        self.assertEqual(engines["papercut_theatre"]["protocol"], "raw_rgba_stream")
        self.assertTrue(engines["papercut_theatre"]["uses_skia_warm_pool"])
        self.assertEqual(engines["manim_mechanism"]["protocol"], "clip_render")
        self.assertEqual(engines["blender_gp3"]["protocol"], "clip_render")

    def test_discovers_external_plugin_via_env_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext_dir = Path(tmp) / "custom_svg_ink"
            ext_dir.mkdir()
            (ext_dir / "engine.manifest.json").write_text(
                json.dumps({
                    "schema": "opl.autocast.animation_engine.v1",
                    "engine_id": "custom_svg_ink",
                    "semver": "0.2.0",
                    "protocol": "raw_rgba_stream",
                    "required_capabilities": ["node"],
                    "future_extension_key": {"enabled": True},
                }),
                encoding="utf-8",
            )
            prev = os.environ.get("OPL_ENGINE_PLUGIN_PATHS")
            os.environ["OPL_ENGINE_PLUGIN_PATHS"] = tmp
            try:
                engines = discover_engines(probe_runtime=False)
            finally:
                if prev is None:
                    os.environ.pop("OPL_ENGINE_PLUGIN_PATHS", None)
                else:
                    os.environ["OPL_ENGINE_PLUGIN_PATHS"] = prev
            self.assertIn("custom_svg_ink", engines)
            self.assertEqual(engines["custom_svg_ink"]["semver"], "0.2.0")

    def test_validate_storyboard_v3_and_v2_compat(self) -> None:
        demo_v3 = REPO_ROOT / "runtime/engines/demos/storyboard_hybrid_v3.json"
        res_v3 = validate(demo_v3)
        self.assertEqual(res_v3["status"], "passed", res_v3.get("errors"))
        self.assertEqual(res_v3["schema"], "autocast_storyboard/v3")
        self.assertEqual(len(res_v3["engines_used"]), 5)

        v2_sample = REPO_ROOT / "runtime/workbench/templates/animation/paper_theatre/preproduction/storyboard.json"
        if v2_sample.is_file():
            res_v2 = validate(v2_sample)
            self.assertEqual(res_v2["schema"], "autocast_storyboard/v2")
            self.assertEqual(res_v2["status"], "passed", res_v2.get("errors"))

    def test_compute_shot_frame_spans_zero_drift(self) -> None:
        shots = [
            {"shot_id": "a", "t_start": 0.0, "t_end": 4.4},
            {"shot_id": "b", "t_start": 4.4, "t_end": 9.4},
            {"shot_id": "c", "t_start": 9.4, "t_end": 14.6},
            {"shot_id": "d", "t_start": 14.6, "t_end": 19.6},
            {"shot_id": "e", "t_start": 19.6, "t_end": 23.3},
        ]
        total_frames = 559
        spans = compute_shot_frame_spans(shots, total_frames, 24)
        self.assertEqual(sum(s["frames"] for s in spans), total_frames)
        self.assertEqual(spans[0]["frame_start"], 0)
        self.assertEqual(spans[-1]["frame_end"], total_frames)

    def test_v2_pilot_configs_and_versions(self) -> None:
        engines = discover_engines(probe_runtime=False)
        self.assertEqual(engines["motion_editorial"]["semver"], "2.1.0")
        for eid in ("manim_mechanism", "three_npr_3d"):
            self.assertEqual(engines[eid]["semver"], "2.0.0")

        # Compliance: hand-drawn world polygons MUST stay deleted from motion_editorial
        self.assertFalse((REPO_ROOT / "runtime/engines/motion_editorial/world_geo.mjs").exists())
        for js_file in (REPO_ROOT / "runtime/engines/motion_editorial").glob("*.mjs"):
            src = js_file.read_text(encoding="utf-8")
            self.assertNotIn("LAND_POLYGONS", src, f"{js_file.name} leaked hand-drawn landmasses")
            self.assertNotIn("PORTUGAL_POLYGON", src, f"{js_file.name} leaked hand-drawn polygon")
        # Compliance: official_standard_map enforces GS(YYYY)NNN号 fail-closed check
        app_src = (REPO_ROOT / "runtime/engines/motion_editorial/apparatus.mjs").read_text(encoding="utf-8")
        self.assertIn("GS_APPROVAL_RE", app_src)
        self.assertIn("official_standard_map requires valid approval_number", app_src)

        # Hybrid inset compositor MUST use crop + vstack (physically zero leak), never alpha fade over [bg]
        hybrid_src = (REPO_ROOT / "runtime/workbench/scripts/render_hybrid_episode.py").read_text(encoding="utf-8")
        self.assertIn("vstack=inputs=2", hybrid_src)
        self.assertIn("crop={width}:{apron_h}:0:{render_h}", hybrid_src)
        self.assertNotIn("fade=t=out", hybrid_src)
        self.assertNotIn("overlay=0:0", hybrid_src)

        deck_path = REPO_ROOT / "runtime/engines/demos/track_a_cha_vs_tea_deck.json"
        deck = json.loads(deck_path.read_text(encoding="utf-8"))
        self.assertEqual(len(deck["scenes"]), 8)
        self.assertAlmostEqual(deck["scenes"][-1]["t_end"], 121.125, places=3)
        for s in deck["scenes"]:
            self.assertNotIn(s.get("kind"), ("geo_route_map", "magic_move_focus"))
        self.assertEqual(sum(1 for s in deck["scenes"] if s.get("kind") == "schematic_route_map"), 4)

        track_b = REPO_ROOT / "runtime/engines/demos/track_b_drmie_caffeine_hybrid_v3.json"
        res_b = validate(track_b)
        self.assertEqual(res_b["status"], "passed", res_b.get("errors"))
        self.assertEqual(res_b["schema"], "autocast_storyboard/v3")
        self.assertEqual(res_b["shots"], 6)

    def test_official_standard_map_fails_closed_without_gs_number(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.json"
            cfg.write_text(json.dumps({
                "width": 320, "height": 180, "fps": 24, "frames": 1,
                "workbench_dir": str(REPO_ROOT / "runtime/workbench"),
                "engine_params": {
                    "scene_deck": {
                        "scenes": [{
                            "id": "bad_map",
                            "kind": "official_standard_map",
                            "t_start": 0.0,
                            "t_end": 1.0,
                            "approval_number": "INVALID-123",
                        }]
                    }
                }
            }), encoding="utf-8")
            proc = subprocess.run(
                ["node", str(REPO_ROOT / "runtime/engines/motion_editorial/producer.mjs"), str(cfg)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("approval_number", proc.stderr)


if __name__ == "__main__":
    unittest.main()
