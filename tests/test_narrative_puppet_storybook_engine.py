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
            s02_block = ts_s.split('"id": "S02"')[1].split('"id": "S03"')[0] if '"id": "S02"' in ts_s else ts_s.split('id: "S02"')[1].split('id: "S03"')[0]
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
            self.assertRegex(ts_u, r'"?cx"?:\s*816')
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


    def test_clean_short_phrase_and_scroll_subtitle_dedup(self) -> None:
        p1 = autocast_v2_rebuilder._extract_clean_short_phrase("开会咽口水呛到涕泪横流，差点交代遗言", 12, "第一幕")
        self.assertLessEqual(len(p1), 12)
        self.assertNotIn("涕", p1[-1])
        self.assertNotIn(p1[-1], autocast_v2_rebuilder._DANGLING_TAIL_CHARS)

        p2 = autocast_v2_rebuilder._extract_clean_short_phrase("风雪夜维也纳街头产妇跪求救命", 16, "第一回")
        self.assertEqual(p2, "风雪夜维也纳街头产妇跪求救命")

        sub_dedup = autocast_v2_rebuilder._pick_complete_scroll_subtitle(
            "维也纳医院惊天悬案，产妇死亡率飙升",
            "维也纳医院惊天悬案",
            exclude_text="维也纳医院惊天悬案",
        )
        self.assertNotEqual(sub_dedup, "维也纳医院惊天悬案")

        sub_fb = autocast_v2_rebuilder._pick_complete_scroll_subtitle("", "风雪夜维也纳街头产妇跪求救命", exclude_text="风雪夜维也纳街头产妇跪求救命")
        self.assertEqual(sub_fb, "")

    def test_brand_pronunciation_gate_split_and_dual_eval(self) -> None:
        import math
        import tempfile
        import wave
        import struct
        import brand_pronunciation_gate as bpg

        rules = [{
            "match_regex": r"(?i)\bDoctor[\s、，]*\{mie1\}",
            "split_brand_regex": r"(?i)^Dr\.?\s*咩",
            "languages": ["zh", "cmn"],
            "expected_asr_regex": r"(?i)(?:dr\.?|doctor|doc\.?)\s*[-·]?\s*(?:me+|mie|mia|咩|咪|米)",
            "brand_token_regex": r"(?i)^(?:me+|mie|mia|咩|咪|米)[，,。!！?？]*$",
            "max_doctor_dur_sec": 0.45,
            "min_delta_st": 0.0,
            "min_slope_st": -1.2,
        }]

        # Short greeting prefix (<4 chars) stays intact
        self.assertIsNone(bpg.split_clause_before_brand("各位好，我是Dr.咩，今天聊聊人体", "各位好，我是Dr.咩，今天聊聊人体", rules=rules))
        # Mid-sentence colon/comma prefix (>=4 chars) splits cleanly right before brand
        sp = bpg.split_clause_before_brand(
            "门诊里经常有老烟民纳闷：Dr.咩，我明明是嗓子哑了",
            "门诊里经常有老烟民纳闷：Dr.咩，我明明是嗓子哑了",
            rules=rules,
        )
        self.assertEqual(sp, [("门诊里经常有老烟民纳闷：", "门诊里经常有老烟民纳闷："), ("Dr.咩，我明明是嗓子哑了", "Dr.咩，我明明是嗓子哑了")])

        def _write_tone_wav(p: Path, syl_hz: float, base_hz: float = 200.0, sr: int = 16000) -> None:
            # 0.0-0.6s base_hz, 0.6-0.9s syl_hz, 0.9-1.6s base_hz
            samples = []
            for i in range(int(sr * 1.6)):
                t = i / sr
                hz = syl_hz if (0.60 <= t <= 0.90) else base_hz
                samples.append(int(12000 * math.sin(2.0 * math.pi * hz * t)))
            with wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))

        with tempfile.TemporaryDirectory() as td:
            good_wav = Path(td) / "good.wav"
            sunk_wav = Path(td) / "sunk.wav"
            _write_tone_wav(good_wav, 240.0, 200.0)
            _write_tone_wav(sunk_wav, 155.0, 200.0)

            good_asr = {
                "text": "我是Dr. Me，今天来聊聊。",
                "segments": [{"words": [
                    {"word": "我是", "start": 0.0, "end": 0.25},
                    {"word": "Dr.", "start": 0.26, "end": 0.54},
                    {"word": "Me", "start": 0.62, "end": 0.88},
                    {"word": "今天", "start": 1.0, "end": 1.4},
                ]}],
            }
            bad_asr = {
                "text": "我是Docum，今天来聊聊。",
                "segments": [{"words": [
                    {"word": "我是", "start": 0.0, "end": 0.25},
                    {"word": "Docum", "start": 0.26, "end": 0.85},
                ]}],
            }
            res_ok = bpg.evaluate_brand_take(good_wav, rules[0], transcribe_fn=lambda _: good_asr)
            self.assertTrue(res_ok["passed"], res_ok)
            self.assertGreater(res_ok["delta_st"], 2.0)

            res_sunk = bpg.evaluate_brand_take(sunk_wav, rules[0], transcribe_fn=lambda _: good_asr)
            self.assertFalse(res_sunk["passed"], res_sunk)
            self.assertIn("tone1_sunken", res_sunk["reason"])

            res_asr = bpg.evaluate_brand_take(good_wav, rules[0], transcribe_fn=lambda _: bad_asr)
            self.assertFalse(res_asr["passed"], res_asr)
            self.assertFalse(res_asr["asr_ok"])

            glued_asr = {
                "text": "各位好我是Dr.Me今天来聊聊。",
                "segments": [{"words": [
                    {"word": "各位好我是", "start": 0.0, "end": 0.25},
                    {"word": "Dr.Me", "start": 0.26, "end": 0.88},
                    {"word": "今天来聊聊", "start": 1.0, "end": 1.4},
                ]}],
            }
            res_glued = bpg.evaluate_brand_take(good_wav, rules[0], transcribe_fn=lambda _: glued_asr)
            self.assertTrue(res_glued["passed"], res_glued)
            self.assertIsNotNone(res_glued["brand_span"])

        import os, json
        # Verify Whisper Do+ctor sub-token duration & cross-speaker / style-anchor guards
        with tempfile.TemporaryDirectory() as td2:
            td2_p = Path(td2)
            fake_anchor = td2_p / "breeze_dr_mie_01_storyteller_brand.wav"
            _write_tone_wav(fake_anchor, 240.0, 200.0)
            do_ctor_asr = {
                "text": "我是Doctor咩，今天聊聊。",
                "segments": [{"words": [
                    {"word": "我是", "start": 0.0, "end": 0.25},
                    {"word": "Do", "start": 0.26, "end": 0.39},
                    {"word": "ctor", "start": 0.39, "end": 0.54},
                    {"word": "咩", "start": 0.60, "end": 0.88},
                ]}],
            }
            arp_rule = {
                "match_regex": r"Dr\.\s*咩",
                "speaker_ref_regex": r"dr_mie",
                "prompt_wav_rel": str(fake_anchor),
                "prompt_text": "话说我是Dr.咩，今天聊聊。",
                "languages": ["zh", "cmn"],
                "expected_asr_regex": r"(?i)(?:dr\.?|doctor|doc\.?)\s*[-·]?\s*(?:mie|咩)",
                "brand_token_regex": r"(?i)^(?:me+|mie|mia|咩)[，,。!！?？]*$",
                "max_doctor_dur_sec": 0.43,
                "min_delta_st": 0.0,
                "min_slope_st": -1.2,
                "whisper_initial_prompt": "Doctor咩，Dr.咩。",
            }
            res_dc = bpg.evaluate_brand_take(fake_anchor, arp_rule, transcribe_fn=lambda _: do_ctor_asr)
            self.assertTrue(res_dc["passed"], res_dc)
            self.assertAlmostEqual(res_dc["doctor_dur_s"], 0.28, places=2)

            prev_env = os.environ.get("OPL_BRAND_RULES_JSON")
            os.environ["OPL_BRAND_RULES_JSON"] = json.dumps({"brand_pronunciation_anchors": [arp_rule]}, ensure_ascii=False)
            try:
                # 1. Cross-IP guest speaker (guest_scholar): verify gate runs WITHOUT hijacking reference WAV
                m_guest = bpg.match_brand_anchor_rule(
                    "今天和Dr.咩一起拆解",
                    "zh",
                    td2_p,
                    reference_path="/assets/authors/guest_scholar/voice_ref.wav",
                    current_prompt_text="各位好，我是客座学者。",
                )
                self.assertIsNotNone(m_guest)
                self.assertFalse(m_guest["apply_anchor_override"])

                # 2. Same speaker (dr_mie) with style-specific Breeze prompt already anchored: preserve style prompt WAV
                m_standup = bpg.match_brand_anchor_rule(
                    "说真的，我是Dr.咩",
                    "zh",
                    td2_p,
                    reference_path="/assets/authors/dr_mie/breeze_dr_mie_02_explainer_clean.wav",
                    current_prompt_text="说真的，我是Dr.咩，咱们今天聊聊石器时代肉身！",
                )
                self.assertIsNotNone(m_standup)
                self.assertFalse(m_standup["apply_anchor_override"])

                # 3. Same speaker (dr_mie) without brand in current_prompt_text: apply fallback brand anchor override
                m_unanchored = bpg.match_brand_anchor_rule(
                    "我是Dr.咩",
                    "zh",
                    td2_p,
                    reference_path="/assets/authors/dr_mie/breeze_dr_mie_02_explainer_clean.wav",
                    current_prompt_text="一八四七年维也纳大产房里接连发生离奇迷案。",
                )
                self.assertIsNotNone(m_unanchored)
                self.assertTrue(m_unanchored["apply_anchor_override"])
            finally:
                if prev_env is None:
                    os.environ.pop("OPL_BRAND_RULES_JSON", None)
                else:
                    os.environ["OPL_BRAND_RULES_JSON"] = prev_env

        import tts_worker as tw
        self.assertAlmostEqual(tw.estimate_spoken_units("我是Dr.咩"), 4.0, places=1)

        rn_src = (WB_SCRIPTS / "render_narration.py").read_text(encoding="utf-8")
        self.assertRegex(rn_src, r'"key":\s*f"\{_?bjb\[\'key\'\]\}_bw\{_?w_idx\}_\{_?ci\}"')

    def test_humanities_narrative_modes_zero_medical_cast_and_dynamic_comic_titles(self) -> None:
        self.assertEqual(
            autocast_v2_rebuilder.resolve_format_mode({}, {}, "travelers_fraud_and_heist_chronicles_s01"),
            "solo_storyteller",
        )
        self.assertEqual(
            autocast_v2_rebuilder.resolve_format_mode({}, {}, "guild_espionage_chronicles_storyteller_s01"),
            "solo_storyteller",
        )
        self.assertEqual(
            autocast_v2_rebuilder.resolve_format_mode({}, {}, "polyglot_bazaar_storyteller_s01"),
            "solo_polyglot_storyteller",
        )
        self.assertEqual(
            autocast_v2_rebuilder.resolve_format_mode({}, {}, "fieldwork_flaneur_eurasian_cities_s01"),
            "solo_fieldwork_flaneur",
        )
        self.assertEqual(
            autocast_v2_rebuilder.resolve_format_mode({}, {}, "aristocratic_absurdities_standup_s01"),
            "solo_standup",
        )

        med_archetypes = {"organ_worker", "historical_doctor", "midwife_nurse", "cantonese_elder"}
        hum_archetypes = {
            "merchant_trader",
            "aristocrat_dandy",
            "craftsman_artisan",
            "office_worker",
            "customs_clerk",
            "traveler_explorer",
            "pompous_authority",
        }
        samples = [
            ("solo_standup", "写字楼上班加班打卡，中产面子税与钻戒营销故事", "office_cubicle_floor"),
            ("solo_standup", "凡尔赛宫廷贵族香水与松糕鞋荒诞晚宴", "european_palace_court"),
            ("solo_storyteller", "交易所国债泡沫破产与把埃菲尔铁塔卖两次的骗局", "stock_exchange_hall"),
            ("solo_polyglot_storyteller", "老码头集市海关走私与菜单酒馆千年行话词根", "harbor_bazaar"),
            ("solo_fieldwork_flaneur", "百年中央车站站台护照边境与城市街头走读", "railway_terminal_platform"),
            ("solo_storyteller", "穆拉诺玻璃岛贵族订单与窑炉工匠配方跨国偷师", "artisan_workshop_guild"),
        ]
        for fmt, blob, expected_theme in samples:
            theme, cast = autocast_v2_rebuilder._pick_narrative_backdrop_and_cast(blob, fmt, is_medical=False)
            self.assertEqual(theme, expected_theme, blob)
            for actor in cast:
                self.assertNotIn(actor["archetype"], med_archetypes, f"medical leak in {blob}: {actor}")
                self.assertIn(actor["archetype"], hum_archetypes)

        # End-to-end rebuild for non-medical general-science-video across 4 formats
        fake_fitness = type(
            "FakeFitness",
            (),
            {"plan_episode_bespoke_assets": staticmethod(lambda _cat, _nar: {"fitness_audit": {"qualified_assets": []}, "missing_gaps": []})},
        )
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cases = [
                (
                    "solo_standup",
                    "middle_class_status_tax_standup_s01",
                    "1947年钻戒营销与中产面子税",
                    [
                        "各位好，一百年前求婚根本不送钻戒，后来被写进了营销手册。",
                        "戴比尔斯在1947年甩出口号，硬把石头绑定成爱情刚需。",
                        "广告部算出两个月工资标准，让全球写字楼打工人集体买单。",
                        "二手钻戒回收瞬间缩水一半，面子税规则让所有人不好意思转手。",
                        "换个角度看奢侈品定价权，本质是制造社交尴尬和群体攀比。",
                        "下次刷卡之前先想三秒，你买的是心意还是百年广告剧本。",
                    ],
                ),
                (
                    "solo_storyteller",
                    "guild_espionage_chronicles_storyteller_s01",
                    "穆拉诺玻璃岛的黄金牢笼",
                    [
                        "醒木一拍，1291年威尼斯下令把全部玻璃窑炉迁往穆拉诺孤岛。",
                        "城邦给顶尖玻璃匠人颁发特权，却严禁任何人携配方跨海离境。",
                        "1665年法国财相柯尔贝尔暗夜派船，重金挖走二十名核心镜匠。",
                        "巴黎工坊水银蒸气弥漫，追兵密探甚至混入酒馆下毒警告。",
                        "最终金属台浇铸滚压法问世，彻底掀翻威尼斯三百年吹制垄断。",
                        "前专利时代的商业护城河，终究挡不住技术扩散与流程革新。",
                    ],
                ),
                (
                    "solo_polyglot_storyteller",
                    "polyglot_bazaar_storyteller_s01",
                    "一句集市行话活了三千年",
                    [
                        "欢迎来到四海行话评书场，王宫石碑短命而菜市场行话长青。",
                        "罗马运盐津贴拉丁语叫salarium，今天工资和老练词根都在里面。",
                        "老码头同桌掰面包叫companion，跨国商帮听见就知道是自家伙伴。",
                        "威尼斯港口通知价目表阿语叫tarif，绕地球一圈成了全球关税。",
                        "雅典集市与恒河早市的招呼声，隔着三千年依然能彼此听懂。",
                        "真正穿越王朝更替的档案，往往就藏在日常买卖的舌尖声音里。",
                    ],
                ),
                (
                    "solo_fieldwork_flaneur",
                    "fieldwork_flaneur_eurasian_cities_s01",
                    "中央车站与城市街头的五百年",
                    [
                        "走进欧洲百年火车站台，大圆钟和铸铁拱顶藏着时间统一史。",
                        "铁路提速之前每座城镇各有太阳时，站长天天对着电报校准钟表。",
                        "穿过边境护照大厅与免税长廊，空间设计正在悄悄引导旅人动线。",
                        "街角老酒店保留的铸铁栏杆与排水石槽，都是卫生转型的化石。",
                        "下一次赶车不妨放慢脚步，抬头看一眼站台铭牌与地砖接缝。",
                        "城市从来不是冷冰冰的水泥块，每一寸细节都在记录人的妥协。",
                    ],
                ),
            ]
            for fmt, sid, title, lines in cases:
                ep_dir = base / "general-science-video/productions" / sid / "01_pilot/v1"
                (ep_dir / "src").mkdir(parents=True)
                (ep_dir / "preproduction").mkdir(parents=True)
                (ep_dir / "assets").mkdir(parents=True)
                rig = _make_minimal_rig_json()
                rig["actorId"] = "demo_field_host"
                rig["imageId"] = "field_host_papercut_fullbody_v1"
                (ep_dir / "src/anthropologist-rig.json").write_text(json.dumps(rig), encoding="utf-8")
                (ep_dir / "src/main.ts").write_text('import { shots } from "./episodeshots"; console.log(shots.length);\n', encoding="utf-8")
                (ep_dir / "project.json").write_text(
                    json.dumps({"schema": "paper_project/v1", "series_id": sid, "episode_id": "01_pilot", "title": title, "format_mode": fmt, "style_id": "papercut_theatre"}, ensure_ascii=False),
                    encoding="utf-8",
                )
                (ep_dir / "asset_manifest.json").write_text(
                    json.dumps({"schema": "medical_animation_assets/v1", "assets": [], "shots": []}, ensure_ascii=False),
                    encoding="utf-8",
                )
                (ep_dir / "brand.json").write_text(json.dumps({"text": "田野说书人", "ink": "#213f4b", "accent": "#b55243", "paper": "#f5eddc"}, ensure_ascii=False), encoding="utf-8")
                (ep_dir / "index.html").write_text("<!doctype html><script src='dist/film.js'></script>", encoding="utf-8")
                shots, cues, beats = [], [], []
                cur = 0.0
                for i, text in enumerate(lines, start=1):
                    dur = 6.2
                    shots.append({"id": f"S{i:02d}", "title": text[:16], "start": round(cur, 3), "end": round(cur + dur, 3), "events": {}})
                    cue_obj = {"start": round(cur + 0.1, 3), "end": round(cur + dur - 0.2, 3), "text": text}
                    beat_obj = {"id": f"B{i:02d}", "title": text[:16], "text": text, "tts_text": text}
                    if fmt == "solo_polyglot_storyteller" and i == 2:
                        cue_obj["subtext"] = "salarium"
                        beat_obj["subtext"] = "salarium"
                        beat_obj["segments"] = [
                            {"lang": "zh", "text": "罗马运盐津贴拉丁语叫"},
                            {"lang": "la", "text": "salarium", "subtext": "salarium", "gloss_zh": "盐钱"},
                        ]
                    cues.append(cue_obj)
                    beats.append(beat_obj)
                    cur += dur
                (ep_dir / "score.json").write_text(json.dumps({"fps": 24, "duration": round(cur, 3), "style": {"styleId": "papercut_theatre", "renderer": "canvas2d"}, "shots": shots, "cues": cues, "sounds": []}, ensure_ascii=False), encoding="utf-8")
                (ep_dir / "preproduction/narration.json").write_text(json.dumps({"schema": "general_science_narration_script/v1", "series_id": sid, "episode_id": "01_pilot", "title": title, "language": "zh", "format_mode": fmt, "references": ["[1] Historical Archive Record"], "beats": beats}, ensure_ascii=False), encoding="utf-8")

                with (
                    patch.object(autocast_v2_rebuilder, "audit_episode_fitness", fake_fitness),
                    patch.object(autocast_v2_rebuilder, "get_opl_catalog_doc", return_value={"version": "1.4.0", "assets": []}),
                    patch.object(autocast_v2_rebuilder, "get_opl_morph_pairs", return_value=[]),
                    patch.object(autocast_v2_rebuilder, "get_opl_assets_catalog", return_value=[]),
                    patch.object(autocast_v2_rebuilder, "get_opl_asset_meta", return_value={}),
                ):
                    res = autocast_v2_rebuilder.rebuild_episode_v2(ep_dir, compile_bundle=False)

                self.assertTrue(res["ok"], f"{fmt} failed")
                self.assertFalse(res["is_medical"])
                ts_src = (ep_dir / "src/episodeshots.ts").read_text(encoding="utf-8")
                for bad_arch in med_archetypes:
                    self.assertNotIn(bad_arch, ts_src, f"{fmt} leaked {bad_arch}")
                self.assertNotIn("现场困境", ts_src, f"{fmt} still uses hardcoded comic title")
                self.assertNotIn("剧场实证推演", ts_src, f"{fmt} leaked placeholder heading")
                gap_doc = json.loads((ep_dir / "qa/asset_fitness_gap.json").read_text(encoding="utf-8"))
                self.assertEqual(gap_doc["asset_policy"], "narrative_strict_quarantine")
                val_rep = validate_paper_theatre_storyboard.validate(ep_dir / "preproduction/storyboard.json")
                self.assertEqual(val_rep["status"], "passed", val_rep)
                gate_rep = anti_ppt_gate.audit_project_anti_ppt(ep_dir)
                self.assertTrue(gate_rep["ok"], gate_rep["violations"])
                if fmt == "solo_polyglot_storyteller":
                    sc_after = json.loads((ep_dir / "score.json").read_text(encoding="utf-8"))
                    self.assertTrue(
                        any("salarium" in str(q.get("subtext") or "") or "salarium" in str(q.get("text") or "") for q in sc_after["cues"]),
                        sc_after["cues"],
                    )

    def test_enrich_bilingual_cue_lang_badges_and_complete_comic_clauses(self) -> None:
        # 1. Pure SRT-parsed bilingual cues missing langBadge get restored from narration + script fallback
        cues = [
            {"start": 0.0, "end": 3.0, "text": "西班牙语盐与薪水同根", "subtext": "Sin sal no hay salario justo en este mercado."},
            {"start": 3.0, "end": 6.0, "text": "英语靠谱伙伴", "subtext": "A dependable partner is worth his salt."},
            {"start": 6.0, "end": 9.0, "text": "希腊语问候", "subtext": "Ψωμί και αλάτι στο παζάρι."},
            {"start": 9.0, "end": 12.0, "text": "俄语面包与盐", "subtext": "Хлеб и соль на рынке."},
            {"start": 12.0, "end": 15.0, "text": "印地语早市", "subtext": "नमक और रोटी।"},
            {"start": 15.0, "end": 18.0, "text": "普通中文句子"},
        ]
        nar_doc = {
            "language": "zh",
            "beats": [
                {
                    "id": "B01",
                    "segments": [
                        {"lang": "zh", "text": "西班牙语盐与薪水同根"},
                        {"lang": "es", "text": "Sin sal no hay salario justo en este mercado.", "subtext": "Sin sal no hay salario justo en este mercado."},
                        {"lang": "el", "text": "Ψωμί και αλάτι στο παζάρι.", "subtext": "Ψωμί και αλάτι στο παζάρι."},
                    ],
                }
            ],
        }
        changed = autocast_v2_rebuilder.enrich_bilingual_cue_lang_badges(cues, nar_doc)
        self.assertTrue(changed)
        for idx in range(5):
            self.assertTrue(cues[idx].get("langBadge"), f"cue {idx} missing langBadge: {cues[idx]}")
            self.assertTrue(cues[idx].get("lang"), f"cue {idx} missing lang: {cues[idx]}")
        self.assertEqual(cues[0]["lang"], "es")
        self.assertEqual(cues[1]["lang"], "en")
        self.assertEqual(cues[2]["lang"], "el")
        self.assertEqual(cues[3]["lang"], "ru")
        self.assertEqual(cues[4]["lang"], "hi")
        self.assertNotIn("langBadge", cues[5])

        # Verify zero missing_cue_lang_badge under chinese_prosody_lexicon audit
        import chinese_prosody_lexicon as _cpl
        errs = _cpl.audit_subtitle_typography_v2(nar_doc, cues=cues)
        self.assertFalse(any(e.get("code") == "missing_cue_lang_badge" for e in errs), errs)

        # 2. Incomplete or overlong comic clause stems must never be emitted with allow_prefix_slice=False
        for bad_raw in (
            "发现这根本不是",
            "自己锁死在旧",
            "自己锁死在旧规矩里出不去",
            "这话写得那叫一个",
            "全写着同一条神圣",
            "威尼斯人为什么要",
            "海报大字张口就是",
            "还把古印欧语里",
        ):
            out = autocast_v2_rebuilder._extract_clean_short_phrase(bad_raw, 10, "", min_chars=3, allow_prefix_slice=False)
            self.assertEqual(out, "", f"incomplete/overlong clause should be skipped: {bad_raw} -> {out}")
        self.assertEqual(
            autocast_v2_rebuilder._extract_clean_short_phrase("这话写得那叫一个离谱", 10, "", min_chars=3, allow_prefix_slice=False),
            "这话写得那叫一个离谱",
        )
        self.assertEqual(
            autocast_v2_rebuilder._extract_clean_short_phrase("求婚钻戒预算", 10, "", min_chars=3, allow_prefix_slice=False),
            "求婚钻戒预算",
        )
        self.assertEqual(
            autocast_v2_rebuilder._extract_clean_short_phrase("自己锁死在旧规矩里", 10, "", min_chars=3, allow_prefix_slice=False),
            "自己锁死在旧规矩里",
        )

    def test_phase_abc_director_plan_plate_studio_and_quarantine_preservation(self) -> None:
        if importlib.util.find_spec("PIL") is None or importlib.util.find_spec("numpy") is None or importlib.util.find_spec("scipy") is None:
            self.skipTest("PIL/numpy/scipy unavailable in this python")
        import numpy as np
        from PIL import Image, ImageDraw
        import narrative_director
        import narrative_plate_studio

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            lines = [
                "开场醒木一拍，今晚讲一场十六世纪的工艺间谍战。",
                "月夜暗船悄悄离开玻璃岛，身后追兵逼近。",
                "一边是严刑峻法，一边是重金收买。",
                "密令写明拒不归国者全家受累。",
                "路线从水城翻越山口一路直奔都城。",
                "三格连环画看清这场密逃如何反转。",
                "镜厅落成后欧洲贵族争相疯抢。",
                "说书人拍案点破垄断终被打破。",
            ]
            ep_dir = _seed_narrative_episode(
                base,
                format_mode="solo_storyteller",
                series_id="demo_espionage_chronicles",
                title="玻璃工匠密逃奇案",
                lines=lines,
            )

            # Seed director plan exercising all Phase A/B/C roles
            director = {
                "schema": "opl.narrative_director.v1",
                "cast": {
                    "master": {"archetype": "craftsman_artisan", "label": "工匠", "hatOverride": "beret", "coatColor": "#7a4d2f"},
                    "agent": {"archetype": "customs_clerk", "label": "密探", "hatOverride": "hood", "cape": True},
                },
                "visual_plates": [
                    {"plate_id": "pl_hero", "kind": "story_plate", "prompt_en": "venetian glass furnace diorama"},
                    {"plate_id": "pl_map", "kind": "story_plate", "prompt_en": "vintage parchment route map diorama"},
                    {"plate_id": "pl_trip", "kind": "comic_triptych", "prompt_en": "three panel escape story"},
                    {"plate_id": "pl_dio", "kind": "parallax_diorama", "prompt_en": "moonlit lagoon escape boat diorama"},
                ],
                "shots": [
                    {"shot_id": "S01", "role": "opener", "heading": "十六世纪工艺谍战", "stamp_text": "开讲"},
                    {
                        "shot_id": "S02",
                        "role": "parallax_diorama",
                        "plate_id": "pl_dio",
                        "atmosphere": "mist",
                        "stamp_text": "夜逃",
                        "callouts": [{"xRatio": 0.48, "yRatio": 0.52, "label": "暗夜渡船"}],
                    },
                    {
                        "shot_id": "S03",
                        "role": "split_contrast",
                        "vs_badge": "对峙",
                        "left": {"header": "岛内禁令", "caption": "终生不得离岛", "badge": "死罪", "actor": {"cast_id": "agent"}},
                        "right": {"header": "王室挖角", "caption": "免税赏金", "badge": "重金", "actor": {"cast_id": "master"}},
                    },
                    {
                        "shot_id": "S04",
                        "role": "artifact_ledger",
                        "variant": "bounty",
                        "board_title": "委员会密令",
                        "rows": [{"label": "私自离境", "value": "追捕归案", "highlight": True, "strike": True}],
                        "stamp_text": "绝密",
                    },
                    {
                        "shot_id": "S05",
                        "role": "map_route",
                        "map_title": "密逃路线",
                        "map_asset_id": "pl_map",
                        "nodes": [
                            {"id": "n1", "label": "玻璃岛", "xRatio": 0.2, "yRatio": 0.62, "year": "1665"},
                            {"id": "n2", "label": "巴黎", "xRatio": 0.8, "yRatio": 0.42, "year": "1666"},
                        ],
                    },
                    {
                        "shot_id": "S06",
                        "role": "comic_strip",
                        "panels": [
                            {"id": "p1", "assetId": "pl_trip_p1", "title": "个暗夜登船", "speechBubble": "快走！"},
                            {"id": "p2", "assetId": "pl_trip_p2", "title": "大雾藏身"},
                            {"id": "p3", "assetId": "pl_trip_p3", "title": "抵达新都"},
                        ],
                    },
                    {
                        "shot_id": "S07",
                        "role": "illustrated_stage",
                        "plate_asset_id": "pl_hero",
                        "stamp_text": "名场面",
                        "callouts": [{"xRatio": 0.5, "yRatio": 0.45, "label": "水银镜面"}],
                    },
                    {
                        "shot_id": "S08",
                        "role": "puppet_skit",
                        "backdrop_theme": "european_palace_court",
                        "actors": [
                            {
                                "cast_id": "master",
                                "beats": [
                                    {"at": 0.0, "mood": "neutral", "action": "talk", "speechBubble": {"text": "成了！", "style": "shout"}},
                                    {"at": 2.0, "mood": "happy", "action": "hold_prop", "prop": "mirror_hand"},
                                ],
                            },
                            {"cast_id": "agent", "mood": "panicked", "action": "recoil"},
                        ],
                    },
                ],
            }
            (ep_dir / "preproduction/narrative_director.json").write_text(json.dumps(director, ensure_ascii=False), encoding="utf-8")

            # Verify brief + raw plate processing + native_layer_pair parallax + QA rejecting flat black image
            narrative_plate_studio.cmd_brief(ep_dir)
            raw_dir = ep_dir / "preproduction/story_plates/raw"
            # Story plate (textured)
            rng = np.random.default_rng(42)
            hero = Image.fromarray(rng.integers(30, 220, (480, 640, 3), dtype=np.uint8), mode="RGB")
            hero.save(raw_dir / "pl_hero.png")
            hero.save(raw_dir / "pl_map.png")
            # Triptych with crisp gutters (1260x420 -> each sliced panel > 380x390)
            trip = Image.new("RGB", (1260, 420), (255, 255, 255))
            d_t = ImageDraw.Draw(trip)
            for pi, col in enumerate(((60, 120, 160), (180, 90, 60), (80, 150, 95))):
                x0 = pi * 420 + 8
                d_t.rectangle([x0, 8, x0 + 404, 412], fill=col)
                d_t.ellipse([x0 + 100, 90, x0 + 300, 310], fill=(240, 220, 170))
            trip.save(raw_dir / "pl_trip.png")
            # Parallax diorama + clean background pair
            dio = Image.fromarray(rng.integers(25, 200, (480, 640, 3), dtype=np.uint8), mode="RGB")
            d_d = ImageDraw.Draw(dio)
            d_d.ellipse([200, 180, 440, 430], fill=(220, 120, 60))
            dio.save(raw_dir / "pl_dio.png")
            dio_bg = Image.fromarray(rng.integers(20, 130, (480, 640, 3), dtype=np.uint8), mode="RGB")
            dio_bg.save(raw_dir / "pl_dio_bg_clean.png")

            qa_rep = narrative_plate_studio.cmd_qa_and_stage(ep_dir)
            self.assertGreaterEqual(qa_rep["staged_count"], 5, qa_rep)
            # Flat black image rejected by QA
            bad_p = base / "flat_black.png"
            Image.new("RGB", (640, 480), (0, 0, 0)).save(bad_p)
            self.assertFalse(narrative_plate_studio._qa_check_plate_image(bad_p, is_rgba_cutout=False)["ok"])

            # Verify comic orphan classifier stripped & audio-decoupled subshot/beat inheritance works
            base_shots = json.loads((ep_dir / "score.json").read_text(encoding="utf-8"))["shots"]
            ddoc = narrative_director.load_and_validate_director_plan(ep_dir, base_shots, is_medical=False)
            self.assertEqual(ddoc["shots_by_id"]["S06"]["panels"][0]["title"], "暗夜登船")
            sub_shots = [{"id": "S05a", "beat_id": "B05"}, {"id": "S05b", "beat_id": "B05"}]
            ddoc_sub = narrative_director.load_and_validate_director_plan(ep_dir, sub_shots, is_medical=False)
            self.assertEqual(ddoc_sub["shots_by_id"]["S05a"]["role"], "map_route")
            self.assertEqual(ddoc_sub["shots_by_id"]["S05a"]["inherited_from"], "S05")
            self.assertEqual(ddoc_sub["shots_by_id"]["S05b"]["map_asset_id"], "pl_map")

            # Rebuild must preserve story_plate assets despite narrative_strict_quarantine & pass all gates
            has_esbuild = any(p.is_file() for p in autocast_v2_rebuilder.SHARED_ESBUILD_CANDIDATES)
            with patch.object(autocast_v2_rebuilder, "get_opl_assets_catalog", return_value=[]):
                res = autocast_v2_rebuilder.rebuild_episode_v2(ep_dir, compile_bundle=has_esbuild)
            self.assertTrue(res["ok"])
            ts_src = (ep_dir / "src/episodeshots.ts").read_text(encoding="utf-8")
            for sym in (
                "drawParallaxDioramaStage",
                "drawSplitContrastStage",
                "drawArtifactLedgerBoard",
                "drawStoryMapRoute",
                "drawComicPanelStrip",
                "drawIllustratedStoryStage",
                "drawStoryPuppetTheatreStage",
            ):
                self.assertIn(sym, ts_src, f"missing {sym} in generated TS")
            am_after = json.loads((ep_dir / "asset_manifest.json").read_text(encoding="utf-8"))
            ids_after = {a["asset_id"] for a in am_after["assets"]}
            self.assertIn("pl_hero", ids_after)
            self.assertIn("pl_map", ids_after)
            self.assertIn("pl_dio_bg", ids_after)
            self.assertIn("pl_trip_p1", ids_after)
            self.assertIn('"mapAssetId": "pl_map"', ts_src)

            sb_v = validate_paper_theatre_storyboard.validate(ep_dir / "preproduction/storyboard.json")
            self.assertEqual(sb_v.get("status"), "passed", sb_v)
            ap_v = anti_ppt_gate.audit_project_anti_ppt(ep_dir)
            self.assertTrue(ap_v["ok"], ap_v)

    def test_native_layer_pair_diff_preserves_multi_subject_and_props(self) -> None:
        if importlib.util.find_spec("PIL") is None or importlib.util.find_spec("numpy") is None or importlib.util.find_spec("scipy") is None:
            self.skipTest("PIL/numpy/scipy unavailable in this python")
        import numpy as np
        from PIL import Image, ImageDraw
        import narrative_plate_studio

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            rng = np.random.default_rng(7)
            bg_arr = np.full((360, 640, 3), (45, 72, 92), dtype=np.uint8)
            bg_noise = np.clip(bg_arr.astype(np.int16) + rng.integers(-3, 4, bg_arr.shape), 0, 255).astype(np.uint8)
            orig_arr = bg_arr.copy()
            orig_im = Image.fromarray(orig_arr, mode="RGB")
            d = ImageDraw.Draw(orig_im)
            # Two spatially separated removed elements: main character + secondary prop/companion
            d.rectangle([120, 110, 220, 310], fill=(215, 165, 95))
            d.rectangle([420, 170, 500, 300], fill=(195, 75, 65))
            orig_p = base / "scene.png"
            bg_p = base / "scene_bg_clean.png"
            orig_im.save(orig_p)
            Image.fromarray(bg_noise, mode="RGB").save(bg_p)

            out_dir = base / "out"
            with patch.object(narrative_plate_studio, "_extract_vision_masks", return_value=(None, [])):
                res = narrative_plate_studio.decompose_parallax_plate(
                    orig_p, out_dir, "scene", bg_clean_path=bg_p, method="native_layer_pair"
                )
            self.assertEqual(res["method"], "native_layer_pair_depth")
            fg = np.asarray(Image.open(res["fg"]).convert("RGBA"))
            self.assertGreater(int(fg[210, 170, 3]), 180, "main subject must remain opaque in _fg")
            self.assertGreater(int(fg[235, 460, 3]), 180, "secondary prop/companion must remain opaque in _fg")
            self.assertEqual(int(fg[15, 15, 3]), 0, "unchanged top-left background corner must be transparent")
            self.assertEqual(int(fg[15, 620, 3]), 0, "unchanged top-right background corner must be transparent")

            mid = np.asarray(Image.open(res["mid"]).convert("RGBA"))
            # At mid-band height inside removed prop box, mid must reflect clean bg color (blue-teal), not red prop
            mid_r, mid_g, mid_b = int(mid[260, 460, 0]), int(mid[260, 460, 1]), int(mid[260, 460, 2])
            self.assertLess(mid_r, 85, f"mid layer leaked red foreground pixel: {(mid_r, mid_g, mid_b)}")
            self.assertGreater(mid_b, mid_r, f"mid layer should match clean bg palette: {(mid_r, mid_g, mid_b)}")

    def test_rebuild_auto_activates_narrative_mode_from_director_plan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            lines = [
                "呢期茶楼讲古讲长辈安全用药。",
                "控释片记住唔好随便掰开食。",
                "浓茶同柚子都要留意间距。",
                "有疑问记低带去正规门诊问。",
            ]
            # 1) Cantonese Tier 2 style episode: no format_mode in narration.json, language="yue"
            ep_yue = _seed_narrative_episode(
                base,
                format_mode="standard",
                series_id="cantonese_elder_care_s02",
                title="长辈安全食药茶楼篇",
                lines=lines,
            )
            nar_p = ep_yue / "preproduction/narration.json"
            nar_doc = json.loads(nar_p.read_text(encoding="utf-8"))
            nar_doc.pop("format_mode", None)
            nar_doc["language"] = "yue"
            nar_p.write_text(json.dumps(nar_doc, ensure_ascii=False), encoding="utf-8")
            (ep_yue / "preproduction/narrative_director.json").write_text(
                json.dumps({
                    "schema": "opl.narrative_director.v1",
                    "shots": [
                        {"shot_id": "S01", "beat_id": "B01", "role": "opener", "heading": "茶楼开讲"},
                        {"shot_id": "S02", "beat_id": "B02", "role": "puppet_skit", "heading": "控释片勿掰"},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            has_esbuild = any(p.is_file() for p in autocast_v2_rebuilder.SHARED_ESBUILD_CANDIDATES)
            with patch.object(autocast_v2_rebuilder, "get_opl_assets_catalog", return_value=[]):
                res_yue = autocast_v2_rebuilder.rebuild_episode_v2(ep_yue, compile_bundle=has_esbuild)
            self.assertTrue(res_yue["ok"])
            sb_yue = json.loads((ep_yue / "preproduction/storyboard.json").read_text(encoding="utf-8"))
            self.assertEqual(sb_yue.get("format_mode"), "cantonese_storyteller")

            # 2) s107 narrative_chapter mode directly supported in NARRATIVE_STORYTELLER_MODES
            ep_ch = _seed_narrative_episode(
                base,
                format_mode="narrative_chapter",
                series_id="drmie_everyday_physiology_lab_v3_s107",
                title="温水浴与入睡节奏",
                lines=[
                    "睡前温水泡脚为何更易入睡。",
                    "核心体温下降会给出睡眠信号。",
                    "水温适中避免太烫引起清醒。",
                    "保持规律作息比熬夜补觉管用。",
                ],
            )
            (ep_ch / "preproduction/narrative_director.json").write_text(
                json.dumps({
                    "schema": "opl.narrative_director.v1",
                    "shots": [
                        {"shot_id": "S01", "beat_id": "B01", "role": "opener", "heading": "温浴与体温"},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            with patch.object(autocast_v2_rebuilder, "get_opl_assets_catalog", return_value=[]):
                res_ch = autocast_v2_rebuilder.rebuild_episode_v2(ep_ch, compile_bundle=has_esbuild)
            self.assertTrue(res_ch["ok"])
            sb_ch = json.loads((ep_ch / "preproduction/storyboard.json").read_text(encoding="utf-8"))
            self.assertEqual(sb_ch.get("format_mode"), "narrative_chapter")
            self.assertEqual(sb_ch.get("director_plan_ref"), "preproduction/narrative_director.json")

    def test_normalize_visual_shots_emits_subshot_indices_and_parent_id(self) -> None:
        score = {
            "duration": 23.0,
            "cues": [
                {"start": 0.0, "end": 7.5, "text": "第一句"},
                {"start": 7.5, "end": 15.0, "text": "第二句"},
                {"start": 15.0, "end": 23.0, "text": "第三句"},
            ],
            "shots": [
                {"id": "S03b", "beat_id": "B03", "start": 0.0, "end": 23.0, "events": {"s03b_reveal": 0.5}},
            ],
        }
        out, changed = autocast_v2_rebuilder.normalize_visual_shots(score, is_pure_en=False)
        self.assertTrue(changed)
        shots = out["shots"]
        self.assertGreaterEqual(len(shots), 2)
        self.assertEqual([s["subshot_index"] for s in shots], list(range(len(shots))))
        self.assertTrue(all(s["subshot_total"] == len(shots) for s in shots))
        self.assertTrue(all(s["parent_shot_id"] == "S03b" for s in shots))

    def test_v2_triple_parallax_depth_split_camera_transitions_and_pacing_gate(self) -> None:
        import numpy as np
        from PIL import Image
        import narrative_director as nd
        import narrative_plate_studio as nps

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            h, w = 240, 420
            rng = np.random.default_rng(7)
            # Synthetic scene: smooth blue sky top (far), textured terracotta building band bottom (mid), bright red subject (fg)
            bg_far = np.zeros((h, w, 3), dtype=np.uint8)
            bg_far[:, :, 0] = 170
            bg_far[:, :, 1] = 198
            bg_far[:, :, 2] = 224
            mid_bg = bg_far.copy()
            # Textured architectural blocks in lower-left and center-right (non-flat contour!)
            tex = rng.integers(0, 60, size=(120, 180, 3), dtype=np.uint8)
            mid_bg[100:220, 20:200] = np.clip(np.array([120, 74, 52]) + tex, 0, 255)
            mid_bg[60:220, 250:390] = np.clip(np.array([96, 82, 60]) + rng.integers(0, 65, size=(160, 140, 3)), 0, 255)
            full = mid_bg.copy()
            full[120:215, 165:255] = np.array([220, 42, 36], dtype=np.uint8)

            # Simulate 3px cloud edit drift on mid_bg and test sub-pixel FFT alignment
            mid_bg_shifted = np.roll(mid_bg, shift=(3, -2), axis=(0, 1))
            aligned, shift_vec = nps._align_image_to_reference(mid_bg_shifted, full, max_shift=12)
            self.assertAlmostEqual(shift_vec[0], -3.0, delta=1.0)
            self.assertAlmostEqual(shift_vec[1], 2.0, delta=1.0)

            p_full = root / "scene.png"
            p_mid = root / "scene_bg_clean.png"
            p_far = root / "scene_bg_far.png"
            Image.fromarray(full).save(p_full)
            Image.fromarray(mid_bg_shifted).save(p_mid)
            Image.fromarray(bg_far).save(p_far)

            out_triple = root / "out_triple"
            with patch.object(nps, "_extract_vision_masks", return_value=(None, [])):
                res3 = nps.decompose_parallax_plate(
                    p_full, out_triple, "s01_diorama", bg_clean_path=p_mid, bg_far_path=p_far,
                )
            self.assertEqual(res3["method"], "native_layer_triple")
            self.assertGreater(res3["fg_opaque_ratio"], 0.04)
            self.assertGreater(res3["mid_opaque_ratio"], 0.15)
            self.assertTrue(all(Path(res3[k]).is_file() for k in ("bg", "mid", "fg")))

            out_pair = root / "out_pair"
            with patch.object(nps, "_extract_vision_masks", return_value=(None, [])):
                res2 = nps.decompose_parallax_plate(
                    p_full, out_pair, "s01_pair", bg_clean_path=p_mid,
                )
            self.assertEqual(res2["method"], "native_layer_pair_depth")
            mid_im = np.asarray(Image.open(res2["mid"]).convert("RGBA"))
            # True structural depth mask keeps textured building silhouette active while smooth upper sky stays mostly transparent
            sky_alpha = float((mid_im[5:45, 20:220, 3] / 255.0).mean())
            bldg_alpha = float((mid_im[120:200, 40:180, 3] / 255.0).mean())
            self.assertGreater(bldg_alpha, sky_alpha + 0.35, f"expected building alpha ({bldg_alpha}) > sky alpha ({sky_alpha})")

            # Director camera/transition parsing + bg_far_prompt_en generation
            ep_dir = root / "ep_v2"
            (ep_dir / "preproduction").mkdir(parents=True)
            (ep_dir / "preproduction/narrative_director.json").write_text(
                json.dumps({
                    "schema": "opl.narrative_director.v1",
                    "visual_plates": [
                        {"plate_id": "p_dio", "kind": "parallax_diorama", "prompt_en": "Vienna ward"},
                    ],
                    "shots": [
                        {
                            "shot_id": "S01",
                            "role": "opener",
                            "camera": {"preset": "push_in", "zoom_to": 1.18, "focus_x_ratio": 0.4},
                            "transition_in": {"kind": "curtain_wipe", "duration": 0.38},
                        }
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            doc = nd.load_and_validate_director_plan(ep_dir, [{"id": "S01"}], is_medical=True)
            self.assertIsNotNone(doc)
            self.assertEqual(doc["warnings"], [])
            self.assertEqual(doc["shots_by_id"]["S01"]["camera"]["preset"], "push_in")
            self.assertEqual(doc["shots_by_id"]["S01"]["transition_in"]["kind"], "curtain_wipe")
            specs = nd.suggest_story_plates_from_director(doc)
            self.assertIn("bg_far_prompt_en", specs[0])
            self.assertTrue(specs[0]["bg_far_raw_path"].endswith("p_dio_bg_far.png"))

            # Verify rebuilder camera liberation + transitionIn wiring + subshot suppression
            mode_c, expr_c = autocast_v2_rebuilder._resolve_director_camera_expr(
                {"camera": {"preset": "comic_sweep", "zoom": 1.28}}, "default", "push_in",
            )
            self.assertEqual(mode_c, "comic_panel_sweep")
            self.assertIn("1.28", expr_c)
            self.assertIsNone(autocast_v2_rebuilder._resolve_narrative_transition_in(0, "opener", "A1", None, None, 0, None))
            self.assertIsNone(autocast_v2_rebuilder._resolve_narrative_transition_in(2, "parallax_diorama", "A1", "A1", "opener", 1, None))
            self.assertEqual(
                autocast_v2_rebuilder._resolve_narrative_transition_in(2, "chapter_interlude", "A2", "A1", "puppet_scene", 0, None)["kind"],
                "curtain_wipe",
            )
            self.assertEqual(
                autocast_v2_rebuilder._resolve_narrative_transition_in(2, "comic_strip", "A1", "A1", "puppet_scene", 0, None)["kind"],
                "page_turn",
            )
            self.assertEqual(
                autocast_v2_rebuilder._resolve_narrative_transition_in(3, "storyteller_commentary", "A1", "A1", "puppet_scene", 0, None)["kind"],
                "origami_cut",
            )

            # Verify anti_ppt_gate narrative_pacing catches >12s unsplit static shot and emits metrics
            ep_gate = _seed_narrative_episode(
                root,
                format_mode="solo_storyteller",
                series_id="drmie_clinical_detective_storyteller_s01",
                title="维也纳产房谜案",
                lines=["第1句医院死亡率高。", "第2句双门产房对比。", "第3句医生洗手反转。", "第4句统计数据落地。", "第5句后世循证铭记。"],
            )
            with patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=([], {}, [], {})):
                autocast_v2_rebuilder.rebuild_episode_v2(ep_gate, compile_bundle=False)
            # Simulate an unsplit 14.0s static narrative point card in score.json + storyboard.json
            sc_p = ep_gate / "score.json"
            sc_doc = json.loads(sc_p.read_text(encoding="utf-8"))
            sc_doc["duration"] = 120.0
            sc_doc["shots"][1]["start"] = 6.0
            sc_doc["shots"][1]["end"] = 20.0
            sc_doc["shots"][1].pop("subshot_index", None)
            sc_p.write_text(json.dumps(sc_doc, ensure_ascii=False), encoding="utf-8")
            sb_p = ep_gate / "preproduction/storyboard.json"
            sb_doc = json.loads(sb_p.read_text(encoding="utf-8"))
            sb_doc["shots"][1]["visual_mechanism"] = "drawNarrativePointCard"
            sb_p.write_text(json.dumps(sb_doc, ensure_ascii=False), encoding="utf-8")
            gate_rep = anti_ppt_gate.audit_project_anti_ppt(ep_gate)
            self.assertIn("narrative_pacing", gate_rep["metrics"])
            self.assertGreater(gate_rep["metrics"]["narrative_pacing"]["transition_count"], 0)
            self.assertTrue(any(v["code"] == "act1_visual_stagnation" for v in gate_rep["violations"]), gate_rep["violations"])

    def test_pacing_alignment_eliminates_12s_deadzone_and_overlong_scrolls(self) -> None:
        # 1. 12.4s shot (inside old [12.0s, 12.6s) dead zone) must split into two sub-shots each < 12.0s
        sc_deadzone = {
            "duration": 20.8,
            "cues": [
                {"start": 0.2, "end": 4.2, "text": "a"},
                {"start": 4.4, "end": 8.2, "text": "b"},
                {"start": 8.6, "end": 14.5, "text": "c"},
                {"start": 14.8, "end": 20.5, "text": "d"},
            ],
            "shots": [
                {"id": "S01", "start": 0.0, "end": 8.4, "title": "开场"},
                {"id": "S02", "start": 8.4, "end": 20.8, "title": "中段长镜"},
            ],
        }
        out_sc, changed = autocast_v2_rebuilder.normalize_visual_shots(sc_deadzone, False)
        self.assertTrue(changed)
        s01_parts = [s for s in out_sc["shots"] if s.get("parent_shot_id") == "S01"]
        s02_parts = [s for s in out_sc["shots"] if s.get("parent_shot_id") == "S02"]
        self.assertEqual(len(s01_parts), 2)
        self.assertLessEqual(s01_parts[0]["end"] - s01_parts[0]["start"], 6.6)
        self.assertEqual(len(s02_parts), 2)
        for sp in s02_parts:
            self.assertLess(sp["end"] - sp["start"], 12.0)
            self.assertIsNotNone(sp.get("subshot_index"))

        # 2. chapter_interlude with span == 8.5s must promote away from drawChapterScrollInterlude and pass gate
        with tempfile.TemporaryDirectory() as td:
            ep = _seed_narrative_episode(
                Path(td),
                format_mode="solo_storyteller",
                series_id="drmie_clinical_detective_storyteller_s01",
                title="维也纳产房谜案",
                lines=[f"第{i}句医院记录与双门产房对比证据。" for i in range(1, 10)],
            )
            sc_p = ep / "score.json"
            sc_d = json.loads(sc_p.read_text(encoding="utf-8"))
            sc_d["duration"] = 96.0
            t = 0.0
            for idx_s, sh in enumerate(sc_d["shots"]):
                dur_s = 8.5 if idx_s == 2 else 10.9
                sh["start"] = round(t, 3)
                sh["end"] = round(t + dur_s, 3)
                t += dur_s
            sc_p.write_text(json.dumps(sc_d, ensure_ascii=False), encoding="utf-8")
            dir_p = ep / "preproduction/narrative_director.json"
            dir_d = {
                "schema": "opl_narrative_director/v1",
                "episode_id": ep.name,
                "format_mode": "solo_storyteller",
                "shots": [
                    {"shot_id": sc_d["shots"][2]["id"], "role": "chapter_interlude", "heading": "第二回"},
                ],
            }
            dir_p.write_text(json.dumps(dir_d, ensure_ascii=False), encoding="utf-8")
            with patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=([], {}, [], {})):
                autocast_v2_rebuilder.rebuild_episode_v2(ep, compile_bundle=False)
            ts_src = (ep / "src/episodeshots.ts").read_text(encoding="utf-8")
            seg_id = sc_d["shots"][2]["id"]
            marker = f'"id": "{seg_id}"' if f'"id": "{seg_id}"' in ts_src else f'id: "{seg_id}"'
            pos = ts_src.find(marker)
            self.assertGreaterEqual(pos, 0)
            block = ts_src[pos : pos + 900]
            self.assertNotIn("drawChapterScrollInterlude", block)
            rep = anti_ppt_gate.audit_project_anti_ppt(ep)
            self.assertTrue(rep["ok"], rep["violations"])

    def test_extract_bg_diff_midground_handles_dense_architecture(self) -> None:
        if not _HAS_AUDIO_DEPS:
            self.skipTest("numpy/scipy unavailable")
        import numpy as np
        import narrative_plate_studio as nps

        h, w = 180, 320
        far = np.full((h, w, 3), (228, 214, 188), dtype=np.uint8)
        mid = far.copy()
        # Dense midground architecture occupying ~68% of the canvas with a thin bright slit (<0.6%)
        # AND a large enclosed window cutout (>1.5%) showing distant sky behind an arch/roof frame.
        mid[int(h * 0.30) :, int(w * 0.02) : int(w * 0.98)] = (92, 68, 52)
        mid[int(h * 0.55) : int(h * 0.56), int(w * 0.15) : int(w * 0.30)] = (228, 214, 188)
        mid[int(h * 0.38) : int(h * 0.58), int(w * 0.62) : int(w * 0.80)] = (228, 214, 188)

        # Default foreground p65 rejects/collapses dense architecture
        fg_default, _ = nps._extract_bg_diff_fg_mask(mid, far)
        self.assertIsNone(fg_default)

        # Midground parameters recover architecture, seal thin slits, and keep enclosed windows transparent
        mid_alpha, mid_bool = nps._extract_bg_diff_fg_mask(
            mid,
            far,
            noise_percentile=18.0,
            max_seed_ratio=0.82,
            max_kept_ratio=0.88,
            close_iters=2,
            max_hole_ratio=0.006,
        )
        self.assertIsNotNone(mid_alpha)
        self.assertIsNotNone(mid_bool)
        ratio = float(mid_bool.mean())
        self.assertGreater(ratio, 0.56)
        self.assertLess(ratio, 0.74)
        # Thin internal slit (<0.6%) sealed by binary_closing / small-hole fill
        self.assertGreater(float(mid_alpha[int(h * 0.555), int(w * 0.22)]), 0.95)
        # Large enclosed window cutout (>1.5%) stays transparent
        self.assertLess(float(mid_alpha[int(h * 0.48), int(w * 0.71)]), 0.05)

    def test_narrative_stage_copy_skips_visual_moderation_terms(self) -> None:
        prev = autocast_v2_rebuilder._ACTIVE_COMPLIANCE_PROFILE
        autocast_v2_rebuilder._ACTIVE_COMPLIANCE_PROFILE = "medical-science"
        try:
            picked = autocast_v2_rebuilder._extract_clean_short_phrase(
                "别盲目打吊瓶消炎，科学分诊看指标",
                10,
                "核心看点",
                min_chars=3,
                allow_prefix_slice=False,
            )
            self.assertEqual(picked, "科学分诊看指标")
            self.assertNotIn("吊瓶", picked)
            self.assertNotIn("打消炎", picked)

            sub = autocast_v2_rebuilder._pick_complete_scroll_subtitle(
                "像四根长注射器针头，一口直接穿透深部。",
                "默认回退标题",
            )
            self.assertEqual(sub, "一口直接穿透深部")
            self.assertNotIn("注射器", sub)

            heading, _, _ = autocast_v2_rebuilder.extract_narrative_stage_copy(
                "猫犬齿又细又尖像四根长注射器针头",
                "猫犬齿又细又尖，像四根长注射器针头，把细菌种进深部。",
                set(),
                fallback_title="默认标题",
            )
            self.assertNotIn("注射器", heading)
            self.assertEqual(heading, "猫犬齿又细又尖")
        finally:
            autocast_v2_rebuilder._ACTIVE_COMPLIANCE_PROFILE = prev

    def test_rebuild_storyteller_scrubs_visual_ocr_terms_while_keeping_verbatim_subs(self) -> None:
        import narration_text_guard

        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "med-science-video"
            base.mkdir(parents=True, exist_ok=True)
            lines = [
                "被猫咬一口发生严重化脓，感染概率高达五成到八十。",
                "而猫犬齿又细又尖，像四根长注射器针头，一口直接穿透深部，表面针眼一秒合上！",
                "别盲目打吊瓶消炎，科学分诊看指标。",
                "及时冲洗并到急诊规范评估伤口引流。",
            ]
            ep_dir = _seed_narrative_episode(
                base,
                format_mode="solo_storyteller",
                series_id="demo_bite_triage_s01",
                title="深咬伤口科学分诊与引流原则",
                lines=lines,
            )
            with patch.object(autocast_v2_rebuilder, "get_med_curated_catalog", return_value=([], {}, [], {})):
                with patch.object(autocast_v2_rebuilder, "get_med_assets_index", return_value={}):
                    res = autocast_v2_rebuilder.rebuild_episode_v2(ep_dir, compile_bundle=False)
            self.assertTrue(res["ok"])
            comp = narration_text_guard.audit_delivery_compliance(
                publish_dir=None,
                project_dir=ep_dir,
                compliance_profile="medical-science",
            )
            self.assertTrue(comp["ok"], comp["violations"])
            ts_src = (ep_dir / "src/episodeshots.ts").read_text(encoding="utf-8")
            sb_src = (ep_dir / "preproduction/storyboard.json").read_text(encoding="utf-8")
            for forbidden in ("注射器", "吊瓶"):
                self.assertNotIn(forbidden, ts_src)
                self.assertNotIn(forbidden, sb_src)
            score_doc = json.loads((ep_dir / "score.json").read_text(encoding="utf-8"))
            joined_cues = "".join(str(q.get("text") or "") for q in (score_doc.get("cues") or []))
            self.assertIn("注射器", joined_cues)
            self.assertIn("吊瓶", joined_cues)


if __name__ == "__main__":
    unittest.main()
