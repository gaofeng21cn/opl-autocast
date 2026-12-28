#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit & regression tests for `anti_ppt_gate.py` and `paper_project.py` fail-closed Anti-PPT enforcement."""
from __future__ import annotations

import concurrent.futures
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import anti_ppt_gate


class AntiPptGateTests(unittest.TestCase):
    def _make_base_score(self, n_shots: int = 6) -> dict:
        return {
            "fps": 24,
            "duration": float(n_shots * 7),
            "style": {"styleId": "papercut_theatre", "renderer": "canvas2d"},
            "shots": [
                {"id": f"S{i:02d}", "title": f"Shot {i}", "start": float((i - 1) * 7), "end": float(i * 7)}
                for i in range(1, n_shots + 1)
            ],
            "cues": [
                {"start": float((i - 1) * 7 + 0.2), "end": float(i * 7 - 0.3), "text": f"Cue {i}"}
                for i in range(1, n_shots + 1)
            ],
        }

    def test_legacy_ppt_slideshow_fails_closed_across_all_defects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "score.json").write_text(json.dumps(self._make_base_score(6)), encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                """
                const AUTO_SUBSHOTS = true;
                export const shots = [
                  { id: "S01", depth: "flat", render(c) { drawFittedChecklistCard(c, "A", "Duplicate Slide Bullet Copy Here", 900, 250, 460); } },
                  { id: "S02", depth: "flat", render(c) { drawFittedChecklistCard(c, "A", "Duplicate Slide Bullet Copy Here", 900, 250, 460); } },
                  { id: "S03", depth: "flat", render(c) { drawFittedChecklistCard(c, "B", "Another Checklist Bullet Text", 900, 250, 460); } },
                  { id: "S04", depth: "flat", render(c) { drawFittedChecklistCard(c, "C", "Fourth Checklist Card In A Row", 900, 250, 460); } },
                  { id: "S05", depth: "flat", render(c) { shots.find((s) => s.id === "S04")!.render(c); } },
                  { id: "S06", depth: "flat", render(c) {} },
                ];
                """,
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertFalse(rep["ok"])
            codes = {v["code"] for v in rep["violations"]}
            self.assertIn("missing_storyboard_v2", codes)
            self.assertIn("fake_cloned_subshots_banned", codes)
            self.assertIn("excessive_flat_depth", codes)
            self.assertIn("insufficient_camera_choreography", codes)
            self.assertIn("ppt_checklist_overload", codes)
            self.assertIn("consecutive_checklist_cards", codes)
            self.assertIn("duplicate_card_text_across_shots", codes)
            self.assertIn("low_physical_mechanism_diversity", codes)

    def test_v2_theatrical_apparatus_episode_passes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "preproduction").mkdir(parents=True)
            (p / "score.json").write_text(json.dumps(self._make_base_score(5)), encoding="utf-8")
            sb = {
                "schema": "autocast_storyboard/v2",
                "shots": [
                    {
                        "shot_id": "S01",
                        "visual_mechanism": "drawOpenChronicleCodex",
                        "camera_mode": "push_in",
                        "host_blocking": "left_walk_in",
                        "silent_read": "Leather chronicle folio flips open and red wax seal stamps onto leaf.",
                    },
                    {
                        "shot_id": "S02",
                        "visual_mechanism": "drawUnfoldingExpeditionMap",
                        "camera_mode": "pan_follow",
                        "host_blocking": "offstage",
                        "silent_read": "Four-panel paper sea chart unfolds as brass pin traces route across islands.",
                    },
                    {
                        "shot_id": "S03",
                        "visual_mechanism": "drawArticulatedBalanceScale",
                        "camera_mode": "two_point_rack",
                        "host_blocking": "right_walk_in",
                        "silent_read": "Brass balance beam tilts heavily right when second specimen drops onto pan.",
                    },
                    {
                        "shot_id": "S04",
                        "visual_mechanism": "drawPeelingStrataCutaway",
                        "camera_mode": "push_in",
                        "host_blocking": "desk_left",
                        "silent_read": "Surface paper stratum folds open revealing deep archaeological artifact below.",
                    },
                    {
                        "shot_id": "S05",
                        "visual_mechanism": "drawMagnifyingLoupeInspection",
                        "camera_mode": "pull_back",
                        "host_blocking": "left_stand",
                        "silent_read": "Brass magnifying loupe sweeps across inscription magnifying strokes 1.48x.",
                    },
                ],
            }
            (p / "preproduction/storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
            (p / "src/host-rig.json").write_text('{"version": 1, "actorId": "host"}', encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                """
                export const shots = [
                  { id: "S01", depth: "theatre", camera: cameraPushIn(680, 300), render(c) { drawOpenChronicleCodex(c, { leftAsset: "a", rightAsset: "b" }); actStagePuppet(c, {}); } },
                  { id: "S02", depth: "theatre", camera: cameraPanFollow({x:360,y:300}, {x:920,y:300}), render(c) { drawUnfoldingExpeditionMap(c, { waypoints: [] }); } },
                  { id: "S03", depth: "theatre", camera: cameraTwoPointRack({x:420,y:300}, {x:880,y:300}), render(c) { drawArticulatedBalanceScale(c, { leftAsset: "a", rightAsset: "b" }); } },
                  { id: "S04", depth: "theatre", camera: cameraPushIn(700, 302), render(c) { drawPeelingStrataCutaway(c, { surfaceAsset: "a", deepAsset: "b" }); } },
                  { id: "S05", depth: "theatre", camera: cameraPullBack(660, 298), render(c) { drawMagnifyingLoupeInspection(c, { primaryAsset: "a" }); } },
                ];
                """,
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertTrue(rep["ok"], msg=json.dumps(rep, ensure_ascii=False))
            self.assertGreaterEqual(rep["metrics"]["distinct_mechanism_count"], 5)

    def test_unbounded_freeform_custom_canvas_scenes_pass_with_zero_archetype_ceiling(self) -> None:
        """Guarantees AI retains 100% creative freedom to invent brand-new procedural Canvas2D scenes."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "preproduction").mkdir(parents=True)
            (p / "score.json").write_text(json.dumps(self._make_base_score(4)), encoding="utf-8")
            sb = {
                "schema": "autocast_storyboard/v2",
                "shots": [
                    {
                        "shot_id": "S01",
                        "visual_mechanism": "freeform_canvas:supernova_1054_daylight_burst",
                        "camera_mode": "push_in",
                        "host_blocking": "left_walk_in",
                        "silent_read": "Daylight guest star flares beside crescent moon and casts expanding paper shockwave.",
                    },
                    {
                        "shot_id": "S02",
                        "visual_mechanism": "freeform_canvas:chaco_canyon_overhang_handprint",
                        "camera_mode": "pan_follow",
                        "host_blocking": "offstage",
                        "silent_read": "Sandstone cliff overhang reveals ochre star-crescent-handprint rock art.",
                    },
                    {
                        "shot_id": "S03",
                        "visual_mechanism": "freeform_canvas:pulsar_magnetic_lighthouse_beam",
                        "camera_mode": "tabletop_drift",
                        "host_blocking": "right_walk_in",
                        "silent_read": "Rapidly spinning neutron star sweeps twin paper lighthouse beams at 30 Hz.",
                    },
                    {
                        "shot_id": "S04",
                        "visual_mechanism": "freeform_canvas:kaifeng_observatory_armillary_sighting",
                        "camera_mode": "pull_back",
                        "host_blocking": "desk_right",
                        "silent_read": "Song dynasty bronze sighting tube locks onto Taurus horizon coordinates.",
                    },
                ],
            }
            (p / "preproduction/storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
            (p / "src/host-rig.json").write_text('{"version": 1, "actorId": "host"}', encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                """
                export const shots = [
                  { id: "S01", depth: "theatre", camera: cameraPushIn(640, 280), render(c) { const g = c.stage.g; g.arc(640, 260, 40 + c.t * 18, 0, 6.28); actStagePuppet(c, {}); } },
                  { id: "S02", depth: "theatre", camera: cameraPanFollow({x:380,y:295},{x:900,y:295}), render(c) { drawBespokeChacoPetroglyphWall(c); } },
                  { id: "S03", depth: "theatre", camera: cameraTabletopDrift(660, 300), render(c) { const g = c.stage.g; g.bezierCurveTo(10, 20, 40, 60, 90, 100); } },
                  { id: "S04", depth: "theatre", camera: cameraPullBack(640, 302), render(c) { drawCustomArmillarySighting(c); } },
                ];
                """,
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertTrue(rep["ok"], msg=json.dumps(rep, ensure_ascii=False))
            self.assertGreaterEqual(rep["metrics"]["distinct_mechanism_count"], 4)

    def test_concurrent_atomic_write_json_integrity(self) -> None:
        """SM-R4 concurrent persistence stress check: zero partial/corrupt JSON reads."""
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "visual_review_report.json"

            def writer(i: int) -> None:
                anti_ppt_gate.atomic_write_json(target, {"seq": i, "ok": True, "score": 46.5 + (i % 3) * 0.2})

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(writer, idx) for idx in range(24)]
                for f in futs:
                    f.result()
            parsed = json.loads(target.read_text(encoding="utf-8"))
            self.assertTrue(parsed["ok"])
            self.assertIn("seq", parsed)


    def test_catches_degenerate_heading_and_pure_en_cjk_leak(self) -> None:
        """Catches stripped punctuation-only headings ('，，') and CJK stage leaks on papercut_theatre_en."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "preproduction").mkdir(parents=True)
            sc = self._make_base_score(4)
            sc["style"] = {"styleId": "papercut_theatre_en", "renderer": "canvas2d"}
            (p / "score.json").write_text(json.dumps(sc), encoding="utf-8")
            sb = {
                "schema": "autocast_storyboard/v2",
                "language_mode": "pure_en",
                "shots": [
                    {"shot_id": "S01", "visual_mechanism": "drawOpenChronicleCodex", "camera_mode": "push_in", "host_blocking": "left_walk_in", "silent_read": "Folio opens cleanly to reveal specimen."},
                    {"shot_id": "S02", "visual_mechanism": "drawUnfoldingExpeditionMap", "camera_mode": "pan_follow", "host_blocking": "offstage", "silent_read": "Four-panel map unfolds with route pin."},
                    {"shot_id": "S03", "visual_mechanism": "drawArticulatedBalanceScale", "camera_mode": "two_point_rack", "host_blocking": "right_walk_in", "silent_read": "Brass scale tilts right under load."},
                    {"shot_id": "S04", "visual_mechanism": "drawMagnifyingLoupeInspection", "camera_mode": "pull_back", "host_blocking": "desk_left", "silent_read": "Magnifying glass zooms 1.48x over detail."},
                ],
            }
            (p / "preproduction/storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                '''
                export const shots = [
                  { id: "S01", depth: "theatre", camera: cameraPushIn(680, 300), render(c) { drawFittedStageHeading(c, "，，"); drawOpenChronicleCodex(c, { leftAsset: "a", rightAsset: "b" }); } },
                  { id: "S02", depth: "theatre", camera: cameraPanFollow({x:360,y:300},{x:920,y:300}), render(c) { drawFittedStageHeading(c, "中文泄漏标题"); drawUnfoldingExpeditionMap(c, { waypoints: [] }); } },
                  { id: "S03", depth: "theatre", camera: cameraTwoPointRack({x:420,y:300},{x:880,y:300}), render(c) { drawFittedStageHeading(c, "Clean English Heading"); drawArticulatedBalanceScale(c, { leftAsset: "a", rightAsset: "b" }); } },
                  { id: "S04", depth: "theatre", camera: cameraPullBack(660, 298), render(c) { drawFittedStageHeading(c, "Another English Heading"); drawMagnifyingLoupeInspection(c, { primaryAsset: "a" }); } },
                ];
                ''',
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertFalse(rep["ok"])
            codes = {v["code"] for v in rep["violations"]}
            self.assertIn("degenerate_stage_heading_or_tag", codes)
            self.assertIn("pure_en_stage_cjk_leak", codes)

    def test_first_draft_preflight_blocks_ppt_regression_before_build(self) -> None:
        """Verifies first_draft_preflight.py blocks papercut_theatre drafts failing anti_ppt_gate."""
        import first_draft_preflight
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "score.json").write_text(json.dumps(self._make_base_score(4)), encoding="utf-8")
            (p / "asset_manifest.json").write_text(json.dumps({"schema": "medical_animation_assets/v1", "assets": [], "shots": [{"shot_id": f"S0{i}", "asset_ids": []} for i in range(1, 5)]}), encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                'export const shots = [{ id: "S01", depth: "flat", render(c) {} }, { id: "S02", depth: "flat", render(c) {} }, { id: "S03", depth: "flat", render(c) {} }, { id: "S04", depth: "flat", render(c) {} }];',
                encoding="utf-8",
            )
            pf = first_draft_preflight.preflight(p, scan_interactions=False)
            self.assertEqual(pf["status"], "blocked")
            self.assertIn("anti_ppt_storyboard_v2_blocked", pf["quality_debt"])


    def test_blocks_opaque_keyframe_or_qa_plate_staged_as_prop(self) -> None:
        """Blocks opaque 16:9 keyframes (alpha_bounds == [0,0,w,h]) or *-dark QA renders staged as 2.5D props."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "preproduction").mkdir(parents=True)
            (p / "score.json").write_text(json.dumps(self._make_base_score(4)), encoding="utf-8")
            (p / "asset_manifest.json").write_text(
                json.dumps({
                    "schema": "medical_animation_assets/v1",
                    "assets": [
                        {
                            "id": "dm_12_keyframe_board",
                            "asset_id": "dm_12_keyframe_board",
                            "path": "assets/dm_12_keyframe_board.png",
                            "width": 1672,
                            "height": 941,
                            "alpha_bounds": [0, 0, 1672, 941],
                            "source": "studios/med-science-video/assets/keyframes/dm_12.png",
                            "visual_layer": "prop",
                        }
                    ],
                }),
                encoding="utf-8",
            )
            sb = {
                "schema": "autocast_storyboard/v2",
                "shots": [
                    {"shot_id": "S01", "visual_mechanism": "drawOpenChronicleCodex", "camera_mode": "push_in", "host_blocking": "left_walk_in", "silent_read": "Folio opens cleanly to reveal specimen."},
                    {"shot_id": "S02", "visual_mechanism": "drawUnfoldingExpeditionMap", "camera_mode": "pan_follow", "host_blocking": "offstage", "silent_read": "Four-panel map unfolds with route pin."},
                    {"shot_id": "S03", "visual_mechanism": "drawArticulatedBalanceScale", "camera_mode": "two_point_rack", "host_blocking": "right_walk_in", "silent_read": "Brass scale tilts right under load."},
                    {"shot_id": "S04", "visual_mechanism": "drawMagnifyingLoupeInspection", "camera_mode": "pull_back", "host_blocking": "desk_left", "silent_read": "Magnifying glass zooms 1.48x over detail."},
                ],
            }
            (p / "preproduction/storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
            (p / "src/host-rig.json").write_text('{"version": 1, "actorId": "host"}', encoding="utf-8")
            (p / "src/episodeshots.ts").write_text(
                """
                export const shots = [
                  { id: "S01", depth: "theatre", camera: cameraPushIn(680, 300), render(c) { drawOpenChronicleCodex(c, { leftAsset: "a", rightAsset: "b" }); actStagePuppet(c, {}); } },
                  { id: "S02", depth: "theatre", camera: cameraPanFollow({x:360,y:300},{x:920,y:300}), render(c) { drawUnfoldingExpeditionMap(c, { waypoints: [] }); } },
                  { id: "S03", depth: "theatre", camera: cameraTwoPointRack({x:420,y:300},{x:880,y:300}), render(c) { drawArticulatedBalanceScale(c, { leftAsset: "a", rightAsset: "b" }); } },
                  { id: "S04", depth: "theatre", camera: cameraPullBack(660, 298), render(c) { drawMagnifyingLoupeInspection(c, { primaryAsset: "a" }); } },
                ];
                """,
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertFalse(rep["ok"])
            self.assertIn("non_cutout_or_opaque_prop", {v["code"] for v in rep["violations"]})


if __name__ == "__main__":
    unittest.main()
