#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end tests for the 4-layer Narrative Puppet & Storybook Theatre Engine."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime/workbench/scripts"
PT_SCRIPTS = REPO_ROOT / "runtime/workbench/templates/animation/paper_theatre/scripts"
for p in (WB_SCRIPTS, PT_SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import anti_ppt_gate
import autocast_v2_rebuilder
import validate_paper_theatre_storyboard

_HAS_AUDIO_DEPS = all(importlib.util.find_spec(m) is not None for m in ("numpy", "scipy", "soundfile"))
if _HAS_AUDIO_DEPS:
    import mix_audio
    import sound_materials
else:
    mix_audio = None  # type: ignore[assignment]
    sound_materials = None  # type: ignore[assignment]


def _make_minimal_rig_json() -> dict:
    rect = {"x": 0, "y": 0, "w": 120, "h": 140, "pivotX": 0.5, "pivotY": 0.5}
    return {
        "version": 1,
        "actorId": "host_demo",
        "imageId": "host_papercut_fullbody_v1",
        "logicalWidth": 500,
        "logicalHeight": 900,
        "origin": [250, 880],
        "sourceFacesRight": True,
        "parts": {
            "head_neutral": rect,
            "head_blink": rect,
            "head_focus": rect,
            "head_warm": rect,
            "torso": rect,
            "lower_body": rect,
            "arm_near_upper": rect,
            "arm_near_forearm_rest": rect,
            "arm_near_forearm_open": rect,
            "arm_near_forearm_present": rect,
            "arm_far_arm": rect,
        },
        "joints": {
            "lowerBody": {"x": 250, "y": 880},
            "torso": {"x": 250, "y": 620},
            "head": {"x": 255, "y": 340},
            "armNearUpper": {"x": 195, "y": 390},
            "armNearForearm": {"x": 195, "y": 520},
            "armFarUpper": {"x": 310, "y": 400},
        },
        "expressions": {
            "neutral": "head_neutral",
            "blink": "head_blink",
            "focus": "head_focus",
            "warm": "head_warm",
        },
        "forearmNearVariants": {
            "rest": "arm_near_forearm_rest",
            "open_palm": "arm_near_forearm_open",
            "point_card": "arm_near_forearm_present",
            "remind": "arm_near_forearm_present",
        },
        "forearmFarVariants": {"rest": "arm_far_arm"},
    }


def _seed_narrative_episode(root_dir: Path, *, format_mode: str, series_id: str, title: str, lines: list[str]) -> Path:
    ep_dir = root_dir / "med-science-video/productions" / series_id / "01_pilot/v1"
    (ep_dir / "src").mkdir(parents=True)
    (ep_dir / "preproduction").mkdir(parents=True)
    (ep_dir / "assets").mkdir(parents=True)

    # Write a minimal dummy host rig JSON so rebuild doesn't scan external repos
    (ep_dir / "src/medical-host-rig.json").write_text(json.dumps(_make_minimal_rig_json()), encoding="utf-8")
    (ep_dir / "src/main.ts").write_text('import { shots } from "./episodeshots"; console.log(shots.length);\n', encoding="utf-8")
    (ep_dir / "project.json").write_text(
        json.dumps(
            {
                "schema": "paper_project/v1",
                "series_id": series_id,
                "episode_id": "01_pilot",
                "title": title,
                "format_mode": format_mode,
                "style_id": "papercut_theatre",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "asset_manifest.json").write_text(
        json.dumps({"schema": "medical_animation_assets/v1", "assets": [], "shots": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "brand.json").write_text(
        json.dumps({"text": "Demo", "ink": "#1a1a1a", "accent": "#9b2f24", "paper": "#f4e8cd"}),
        encoding="utf-8",
    )
    (ep_dir / "index.html").write_text("<!doctype html><script src='dist/film.js'></script>", encoding="utf-8")

    shots = []
    cues = []
    beats = []
    cursor = 0.0
    for i, text in enumerate(lines, start=1):
        dur = 6.2
        shots.append({"id": f"S{i:02d}", "title": text[:16], "start": round(cursor, 3), "end": round(cursor + dur, 3), "events": {}})
        cues.append({"start": round(cursor + 0.1, 3), "end": round(cursor + dur - 0.2, 3), "text": text})
        beats.append({"id": f"B{i:02d}", "title": text[:16], "text": text, "tts_text": text})
        cursor += dur

    (ep_dir / "score.json").write_text(
        json.dumps(
            {
                "fps": 24,
                "duration": round(cursor, 3),
                "style": {"styleId": "papercut_theatre", "renderer": "canvas2d"},
                "shots": shots,
                "cues": cues,
                "sounds": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ep_dir / "preproduction/narration.json").write_text(
        json.dumps(
            {
                "schema": "general_science_narration_script/v1",
                "series_id": series_id,
                "episode_id": "01_pilot",
                "title": title,
                "language": "zh",
                "format_mode": format_mode,
                "references": ["[1] Ignaz Semmelweis (1861) Vienna Maternity Clinic Records"],
                "beats": beats,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ep_dir


class NarrativePuppetStorybookEngineTests(unittest.TestCase):
    def test_sound_materials_adds_four_narrative_foley_kinds_without_breaking_legacy(self) -> None:
        if not _HAS_AUDIO_DEPS:
            self.skipTest("numpy/scipy/soundfile unavailable in this python")
        for kind in ("gavel", "fan_snap", "bell_cue", "rimshot", "whoosh_flip", "stamp_thud", "record_stop"):
            wav = sound_materials.material_sound(kind, 48000, 1701)
            self.assertIsNotNone(wav, f"missing sound_materials kind {kind}")
            self.assertGreater(len(wav), 2000)
            self.assertGreater(float(abs(wav).max()), 1e-4)

    def test_rebuild_storyteller_and_standup_wire_puppets_quarantine_assets_and_foley(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cases = [
                (
                    "solo_storyteller",
                    "demo_detective_storyteller_s01",
                    "1847年维也纳产房悬案",
                    [
                        "醒木一拍，时间拨回1847年维也纳大雪夜的医院铁门前。",
                        "一墙之隔的两间产房，第一产房死亡率高达18%，第二产房只有3%。",
                        "权威教授甩锅给瘴气，塞梅尔维斯逐项排查接生姿势与摇铃。",
                        "法医好友被解剖刀划破手指，病变竟与产妇一模一样。",
                        "漂白粉水盆立在门口强制刷洗双手，死亡率骤降至1%以下。",
                        "日常流动水皂液搓洗二十秒，就是穿越百年的防护智慧。",
                    ],
                ),
                (
                    "solo_standup",
                    "demo_body_bug_standup_s01",
                    "气管食道共用十字路口",
                    [
                        "各位好，有没有咽了一口自己的口水结果呛得涕泪横流的经历？",
                        "如果哪个市政设计师把燃气管和排污管修成十字路口早被吊销执照了。",
                        "四亿年前鱼类在食道肚皮底下临时违建出了肺，线从出厂就接拧巴了。",
                        "人类为了说话把喉头下沉拆掉立交桥，全靠会厌软骨单人值守扳道岔。",
                        "嚼东西时哈哈大笑等于强行掀开井盖，食物直接掉进气管。",
                        "老祖宗食不言其实是给草台班子十字路口打安全补丁。",
                    ],
                ),
            ]
            # Mock curated catalog to return unrelated clinical items with zero overlap
            fake_unrelated_rows = [
                {
                    "slug": "cornea_laser_subtraction_smile_lasik_papercut_v1",
                    "payload_path": base / "nonexistent.png",
                    "display_title": "全飞秒角膜激光",
                    "asset_kind": "atomic_cutout",
                    "search_tokens": {"cornea", "lasik", "smile", "全飞秒", "角膜"},
                    "series_norms": set(),
                },
                {
                    "slug": "cpr_sternal_compression_recoil_aed_rig_v1",
                    "payload_path": base / "nonexistent.png",
                    "display_title": "CPR除颤",
                    "asset_kind": "articulated_rig",
                    "search_tokens": {"cpr", "aed", "除颤"},
                    "series_norms": set(),
                    "rig_json_path": None,
                },
            ]
            for fmt, sid, title, lines in cases:
                ep_dir = _seed_narrative_episode(base, format_mode=fmt, series_id=sid, title=title, lines=lines)
                with (
                    patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=(fake_unrelated_rows, {}, [], {})),
                    patch.object(autocast_v2_rebuilder, "get_med_assets_index", return_value={}),
                ):
                    res = autocast_v2_rebuilder.rebuild_episode_v2(ep_dir, compile_bundle=False)

                self.assertTrue(res["ok"])
                self.assertEqual(res["curated_prop_count"], 0, f"{fmt} must not backfill zero-overlap clinical assets")
                self.assertEqual(res["articulated_rig_count"], 0)

                sb = json.loads((ep_dir / "preproduction/storyboard.json").read_text(encoding="utf-8"))
                self.assertEqual(sb["format_mode"], fmt)
                self.assertEqual(sb["asset_policy"], "narrative_strict_quarantine")
                self.assertGreaterEqual(len(sb["acts"]), 2)

                blks = [s["host_blocking"] for s in sb["shots"]]
                self.assertNotIn("right_stand", blks)
                self.assertNotIn("desk_right", blks)
                if fmt == "solo_storyteller":
                    self.assertTrue(any(b.startswith("storyteller_desk") for b in blks))
                else:
                    self.assertTrue(any(b.startswith(("standup_mic", "standup_spotlight")) for b in blks))

                val_rep = validate_paper_theatre_storyboard.validate(ep_dir / "preproduction/storyboard.json")
                self.assertEqual(val_rep["status"], "passed", val_rep)

                gate_rep = anti_ppt_gate.audit_project_anti_ppt(ep_dir)
                self.assertTrue(gate_rep["ok"], gate_rep["violations"])

                score_doc = json.loads((ep_dir / "score.json").read_text(encoding="utf-8"))
                self.assertGreater(len(score_doc["sounds"]), 0)
                if _HAS_AUDIO_DEPS:
                    resolved, unresolved = mix_audio.foley(
                        ep_dir,
                        score_doc,
                        ep_dir / "audio_foley.flac",
                        48000,
                        return_unresolved=True,
                    )
                    self.assertEqual(unresolved, [], f"Unresolved foley cues: {unresolved}")
                    self.assertGreater(len(resolved), 0)
                else:
                    for ev in score_doc["sounds"]:
                        sh = next(s for s in score_doc["shots"] if s["id"] == ev["shot"])
                        self.assertIn(ev["event"], sh.get("events", {}))

                ts_src = (ep_dir / "src/episodeshots.ts").read_text(encoding="utf-8")
                self.assertIn("drawStoryPuppetTheatreStage", ts_src)
                self.assertIn("drawComicPanelStrip", ts_src)
                self.assertNotIn("cornea_laser", ts_src)
                self.assertNotIn("cpr_sternal", ts_src)

                # Confirm real esbuild compilation succeeds when esbuild is available on host
                if autocast_v2_rebuilder._discover_shared_esbuild_bin() is not None:
                    bundle = autocast_v2_rebuilder.compile_project_film_bundle(ep_dir)
                    self.assertTrue(bundle.is_file())

    def test_anti_ppt_gate_flags_missing_narrative_anchor_and_filler_tag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "src").mkdir(parents=True)
            (p / "preproduction").mkdir(parents=True)
            (p / "score.json").write_text(
                json.dumps(
                    {
                        "fps": 24,
                        "duration": 24.0,
                        "shots": [{"id": f"S0{i}", "title": f"Shot {i}", "start": (i - 1) * 6.0, "end": i * 6.0} for i in range(1, 5)],
                        "cues": [],
                    }
                ),
                encoding="utf-8",
            )
            (p / "preproduction/storyboard.json").write_text(
                json.dumps(
                    {
                        "schema": "autocast_storyboard/v2",
                        "episode_id": "bad_nar",
                        "title": "Bad Narrative",
                        "format_mode": "solo_storyteller",
                        "shots": [
                            {"shot_id": "S01", "visual_mechanism": "drawChapterScrollInterlude", "camera_mode": "impact_shake", "host_blocking": "left_stand", "object_tags": ["醒木一拍"], "silent_read": "卷轴展开并触发声波圈与朱红印章落定。"},
                            {"shot_id": "S02", "visual_mechanism": "drawStoryPuppetTheatreStage", "camera_mode": "push_in", "host_blocking": "offstage", "object_tags": [], "silent_read": "纸剧场舞台上双偶对视走位演绎冲突。"},
                            {"shot_id": "S03", "visual_mechanism": "drawComicPanelStrip", "camera_mode": "comic_panel_sweep", "host_blocking": "offstage", "object_tags": [], "silent_read": "三格漫画依次弹入随镜头横向扫格推进。"},
                            {"shot_id": "S04", "visual_mechanism": "drawStoryPuppetTheatreStage", "camera_mode": "push_in", "host_blocking": "right_stand", "object_tags": [], "silent_read": "纸剧场舞台上双偶握手言和完成收束。"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (p / "src/episodeshots.ts").write_text(
                """
                export const shots = [
                  { id: "S01", depth: "theatre", camera: cameraImpactShake({x:640,y:300}), render(c) { drawChapterScrollInterlude(c, { chapterLabel: "第一回", title: "A" }); } },
                  { id: "S02", depth: "theatre", camera: cameraPushIn({x:640,y:300}), render(c) { drawStoryPuppetTheatreStage(c, { backdropTheme: "generic_theatre", actors: [] }); } },
                  { id: "S03", depth: "theatre", camera: cameraComicPanelSweep([{x:400,y:300}]), render(c) { drawComicPanelStrip(c, { panels: [] }); } },
                  { id: "S04", depth: "theatre", camera: cameraPushIn({x:640,y:300}), render(c) { drawStoryPuppetTheatreStage(c, { backdropTheme: "generic_theatre", actors: [] }); } },
                ];
                """,
                encoding="utf-8",
            )
            rep = anti_ppt_gate.audit_project_anti_ppt(p)
            self.assertFalse(rep["ok"])
            codes = {v["code"] for v in rep["violations"]}
            self.assertIn("missing_storyteller_anchor_blocking", codes)
            self.assertIn("conversational_filler_stage_tag", codes)

    def test_sync_sound_materials_and_strict_quarantine_and_storyteller_pacing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # Minimal valid transparent-corner RGBA PNG so anti_ppt_gate accepts it as a papercut cutout
            from PIL import Image
            dummy_png = base / "dummy.png"
            im_stub = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
            for _px in range(4, 12):
                for _py in range(4, 12):
                    im_stub.putpixel((_px, _py), (200, 80, 60, 255))
            im_stub.save(dummy_png)

            fake_catalog = [
                {
                    "slug": "lipids_risk_stratified_ldl_target_meter_papercut_v21",
                    "payload_path": dummy_png,
                    "display_title": "血脂LDL靶目标",
                    "asset_kind": "atomic_cutout",
                    "search_tokens": {"一个", "两个", "个人", "同一", "数字", "普通", "lipids", "ldl"},
                    "series_norms": set(),
                },
                {
                    "slug": "burn_cool_running_water_20min_no_toothpaste_papercut_v2",
                    "payload_path": dummy_png,
                    "display_title": "烫伤冲水不要涂牙膏",
                    "asset_kind": "atomic_cutout",
                    "search_tokens": {"干净", "水冲", "流动", "生物", "直接", "第一", "burn", "water"},
                    "series_norms": set(),
                },
                {
                    "slug": "contraception_tier1_iud_implant_vs_emergency_myth_papercut_v2",
                    "payload_path": dummy_png,
                    "display_title": "长效避孕科普",
                    "asset_kind": "atomic_cutout",
                    "search_tokens": {"也必", "只有", "哪怕", "安全", "必须", "病变", "contraception"},
                    "series_norms": set(),
                },
                {
                    "slug": "cpr_sternal_compression_recoil_aed_rig_v1",
                    "payload_path": dummy_png,
                    "display_title": "CPR除颤",
                    "asset_kind": "articulated_rig",
                    "search_tokens": {"cpr", "aed", "按压", "除颤", "急救", "气道", "呼吸"},
                    "series_norms": set(),
                    "rig_json_path": None,
                },
                {
                    "slug": "pharynx_sagittal_airway_patent_papercut_v1",
                    "payload_path": dummy_png,
                    "display_title": "咽喉矢状位通畅气道",
                    "asset_kind": "atomic_cutout",
                    "search_tokens": {"airway", "pharynx", "咽喉", "气道", "呼吸", "气流", "通道"},
                    "series_norms": set(),
                },
            ]

            story_lines = [
                f"第{i}句：维也纳第一产房产妇死亡率恐怖高热，普通医生两个数字直接接触，安全流动水冲干净。"
                for i in range(1, 16)
            ]
            ep_story = _seed_narrative_episode(
                base,
                format_mode="solo_storyteller",
                series_id="drmie_clinical_detective_storyteller_s01",
                title="维也纳总医院最恐怖的双门悬案：为什么名医云集的第一产房死亡率是三倍？",
                lines=story_lines,
            )
            # Pre-seed an unrelated orphan file in assets/ to verify cleanup
            (ep_story / "assets/lipids_risk_stratified_ldl_target_meter_papercut_v21.png").write_bytes(b"\x89PNG\r\n\x1a\n")

            with (
                patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=(fake_catalog, {}, [], {})),
                patch.object(autocast_v2_rebuilder, "get_med_assets_index", return_value={}),
            ):
                res_s = autocast_v2_rebuilder.rebuild_episode_v2(ep_story, compile_bundle=False)

            self.assertTrue(res_s["ok"])
            self.assertEqual(res_s["curated_prop_count"], 0)
            self.assertEqual(res_s["articulated_rig_count"], 0)
            self.assertEqual(list((ep_story / "assets").glob("*.png")), [])

            sm_dst = ep_story / "scripts/sound_materials.py"
            self.assertTrue(sm_dst.is_file())
            sm_txt = sm_dst.read_text(encoding="utf-8")
            for k in ("rimshot", "whoosh_flip", "stamp_thud", "record_stop"):
                self.assertIn(k, sm_txt)

            sb_s = json.loads((ep_story / "preproduction/storyboard.json").read_text(encoding="utf-8"))
            closeups = [s for s in sb_s["shots"] if s["host_blocking"] == "storyteller_desk_closeup"]
            self.assertGreaterEqual(len(closeups), 2)
            self.assertEqual(validate_paper_theatre_storyboard.validate(ep_story / "preproduction/storyboard.json")["status"], "passed")
            self.assertTrue(anti_ppt_gate.audit_project_anti_ppt(ep_story)["ok"])

            ts_s = (ep_story / "src/episodeshots.ts").read_text(encoding="utf-8")
            s02_block = ts_s.split('id: "S02"')[1].split('id: "S03"')[0]
            s02_l_part = s02_block.split('S02_l')[1].split('S02_r')[0]
            self.assertNotIn('"mood": "smug"', s02_l_part)
            self.assertNotIn('"mood": "happy"', s02_l_part)

            # Check heading strips leading conjunction
            h_clean, _, _ = autocast_v2_rebuilder.extract_narrative_stage_copy("也千万别把我送进第一产科", "也千万别把我送进第一产科。", set())
            self.assertFalse(h_clean.startswith("也"))

            # Stand-up episode: allows highly specific pharynx airway asset, blocks cpr/burn/contraception
            standup_lines = [
                f"第{i}句：咽喉食管共用十字路口，呼吸气道呛咳漏洞，安全急救按压除颤普通水冲干净。"
                for i in range(1, 10)
            ]
            ep_up = _seed_narrative_episode(
                base,
                format_mode="solo_standup",
                series_id="drmie_body_bug_standup_s01",
                title="哪个天才建筑师把咽喉气道airway和食管修成了共用十字路口？",
                lines=standup_lines,
            )
            with (
                patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=(fake_catalog, {}, [], {})),
                patch.object(autocast_v2_rebuilder, "get_med_assets_index", return_value={}),
            ):
                res_u = autocast_v2_rebuilder.rebuild_episode_v2(ep_up, compile_bundle=False)

            self.assertTrue(res_u["ok"])
            ts_u = (ep_up / "src/episodeshots.ts").read_text(encoding="utf-8")
            self.assertIn("pharynx_sagittal_airway_patent_papercut_v1", ts_u)
            for forbidden in ("cpr_sternal", "burn_cool_running_water", "contraception", "lipids_risk", "PART 1", "midwife_nurse"):
                self.assertNotIn(forbidden, ts_u)
            self.assertIn("drawNarrativePointCard", ts_u)
            self.assertIn("cx: 816", ts_u)
            self.assertIn("第一幕", ts_u)
            # Check semantic break helper & citation prefix stripping
            br_txt = autocast_v2_rebuilder._insert_balanced_zh_break("风雪夜维也纳街头产妇跪求别进第一产科")
            self.assertIn("\n", br_txt)
            self.assertNotIn("产\n妇", br_txt)
            self.assertEqual(
                autocast_v2_rebuilder._pick_complete_scroll_subtitle("更诡异的线索还在后头，那些因为路途遥远而拖延的人反而没事。", "默认"),
                "那些因为路途遥远而拖延的人反而没事",
            )
            if _HAS_AUDIO_DEPS:
                wf = sound_materials.material_sound("whoosh_flip", 48000, 1701)
                self.assertGreater(float(abs(wf).max()), 0.025)


if __name__ == "__main__":
    unittest.main()
