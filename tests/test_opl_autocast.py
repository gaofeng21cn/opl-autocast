from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CTL = ROOT / "runtime/cli/opl_autocast_ctl.py"


class TestOplAutocast(unittest.TestCase):
    def test_contracts_and_package_manifest_verify(self) -> None:
        cp = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_contracts.py")],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(cp.stdout)
        self.assertEqual(res["status"], "passed")
        self.assertEqual(res["stages"], 8)
        self.assertEqual(res["professional_skills"], 8)

    def test_doctor_and_unconstrained_episode_audit(self) -> None:
        cp = subprocess.run([sys.executable, str(CTL), "doctor"], capture_output=True, text=True, check=True)
        doc = json.loads(cp.stdout)
        self.assertTrue(doc["ok"])
        self.assertTrue(doc["unconstrained_custom_duration"])
        self.assertTrue(doc["standalone_workbench_ready"])
        self.assertIn("narrative_chapter", doc["duration_profiles"])

        with tempfile.TemporaryDirectory() as td:
            ep_dir = Path(td)
            shots = [{"id": f"S{i + 1:02d}", "start": i * 10.0, "end": (i + 1) * 10.0} for i in range(15)]
            cues = [{"start": i * 10.0 + 0.4, "end": (i + 1) * 10.0 - 0.4, "text": f"叙事字幕 {i + 1}"} for i in range(15)]
            (ep_dir / "score.json").write_text(json.dumps({"duration": 150.0, "shots": shots, "cues": cues}), encoding="utf-8")
            strict_aud = subprocess.run(
                [sys.executable, str(CTL), "audit-episode", "--project", str(ep_dir), "--duration-profile", "narrative_chapter"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(strict_aud.returncode, 0)

            aud = subprocess.run(
                [
                    sys.executable,
                    str(CTL),
                    "audit-episode",
                    "--project",
                    str(ep_dir),
                    "--duration-profile",
                    "narrative_chapter",
                    "--allow-legacy-ppt",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            rep = json.loads(aud.stdout)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["exceeds_legacy_60s_cap"])
            self.assertEqual(rep["duration_seconds"], 150.0)

    def test_zero_split_guard_and_scaffold_and_vault_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            good_srt = tmp / "good.srt"
            good_srt.write_text(
                "1\n00:00:00,000 --> 00:00:04,000\n赫西俄德在《神谱》里记录了\n普罗米修斯盗火的古老传说\n\n"
                "2\n00:00:04,000 --> 00:00:08,000\n克诺索斯王宫出土了泥板铭文\n",
                encoding="utf-8",
            )
            ok_cp = subprocess.run(
                [sys.executable, str(CTL), "audit-zero-split", "--srt", str(good_srt), "--term", "《神谱》", "--term", "普罗米修斯", "--term", "克诺索斯"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(ok_cp.stdout)["ok"])

            bad_srt = tmp / "bad.srt"
            bad_srt.write_text("1\n00:00:00,000 --> 00:00:04,000\n赫西俄德在《神\n谱》里记录传说\n", encoding="utf-8")
            bad_cp = subprocess.run(
                [sys.executable, str(CTL), "audit-zero-split", "--srt", str(bad_srt), "--term", "《神谱》"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_cp.returncode, 0)

            scaf_dir = tmp / "scaffolded_ep"
            sc_cp = subprocess.run(
                [sys.executable, str(CTL), "scaffold-episode", "--output-dir", str(scaf_dir), "--title", "Prometheus Test"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(sc_cp.stdout)["ok"])
            self.assertTrue((scaf_dir / "src/kit/papercutStage.ts").is_file())
            self.assertTrue((scaf_dir / "src/kit/articulatedRig.ts").is_file())
            self.assertTrue((scaf_dir / "src/kit/overlays.ts").is_file())

            pub = tmp / "pub"
            vault = tmp / "vault"
            pub.mkdir()
            fake_mp4 = b"fake-mp4-payload"
            (pub / "video.mp4").write_bytes(fake_mp4)
            (pub / "封面.jpg").write_bytes(b"fake-jpg-cover")
            (pub / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n从混沌到盗火\n", encoding="utf-8")
            (pub / "小红书文案.txt").write_text("希腊神话01：盗火与潘多拉\n正文说明 #希腊神话\n", encoding="utf-8")
            (pub / "微信视频号文案.txt").write_text("希腊神话第一集\n", encoding="utf-8")
            (pub / "发布交付包.md").write_text("# 发布交付包\n", encoding="utf-8")
            (scaf_dir / "qa").mkdir(parents=True, exist_ok=True)
            (scaf_dir / "qa/visual_review_report.json").write_text(
                json.dumps(
                    {
                        "schema": "opl_visual_review_report/v2",
                        "layout_gate_version": "2026-12-20-v2.2-zero-leak-layout",
                        "video_sha256": hashlib.sha256(fake_mp4).hexdigest(),
                        "ok": True,
                        "anti_ppt_passed": True,
                        "total_score_50": 47.5,
                        "subscores_10": {
                            "motion": 9.5,
                            "mechanism": 9.5,
                            "layout": 9.5,
                            "typography": 9.5,
                            "craft": 9.5,
                        },
                        "measured_telemetry": {
                            "blank_strip_violations": 0,
                            "mean_intra_shot_motion_l1": 12.4,
                        },
                        "anti_ppt_audit": {
                            "metrics": {
                                "distinct_mechanism_count": 5,
                            }
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            em_cp = subprocess.run(
                [
                    sys.executable,
                    str(CTL),
                    "emit-vault-bundle",
                    "--publish-dir",
                    str(pub),
                    "--project",
                    str(scaf_dir),
                    "--vault-root",
                    str(vault),
                    "--account",
                    "demo-science-channel",
                    "--series-id",
                    "greek_mythology_s01",
                    "--series-display-name",
                    "希腊神话：诸神与人间的火种",
                    "--topic-id",
                    "greek_mythology_origins",
                    "--item-id",
                    "01_chaos_prometheus",
                    "--number",
                    "1",
                    "--item-folder",
                    "01_从混沌到盗火",
                    "--title",
                    "从混沌到普罗米修斯盗火",
                    "--duration-seconds",
                    "142.5",
                    "--shot-count",
                    "16",
                    "--qa-score-50",
                    "47.5",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            bundle = json.loads(em_cp.stdout)["bundle"]
            self.assertEqual(bundle["schema"], "opl.content_bundle.v1")
            self.assertEqual(bundle["duration_seconds"], 142.5)
            self.assertEqual(bundle["qa_score_50"], 47.5)


    def test_multilingual_bilingual_srt_and_cmu_retirement(self) -> None:
        sys.path.insert(0, str(ROOT / "runtime/workbench/scripts"))
        import render_narration as rn
        import zero_split_guard as zsg

        # Breeze TTS 2 rejects/strips legacy CMU braces and compiles Chinese pinyin annotations cleanly
        compiled_cmu = rn.prepare_model_text("<hello|HH AH0 L OW1>", "breeze_tts_2", lang="en")
        self.assertNotIn("{", compiled_cmu)
        self.assertNotIn("HH AH0", compiled_cmu)
        compiled_zh = rn.prepare_model_text("<茶|CHA2>", "breeze_tts_2", lang="zh")
        self.assertNotIn("{", compiled_zh)
        self.assertIn("茶", compiled_zh)

        bilingual_srt = (
            "1\n00:00:00,000 --> 00:00:04,200\n"
            "陆路丝绸之路把“茶”的发音传向欧亚大陆\n"
            "Overland Silk Road caravans carried the northern Mandarin word Cha across Eurasia.\n\n"
            "2\n00:00:04,200 --> 00:00:08,000\n"
            "在意大利餐厅点菜先分清三种馆子\n"
        )
        rep = zsg.audit_srt_zero_split(bilingual_srt, protected_terms=["丝绸之路", "意大利餐厅"])
        self.assertTrue(rep["ok"], f"Expected bilingual + selective single-line SRT to pass: {rep}")

    def test_first_person_polyglot_host_guard_blocks_external_recording_cliches(self) -> None:
        sys.path.insert(0, str(ROOT / "runtime/workbench/scripts"))
        import narration_text_guard as ntg

        bad_beats = [
            {
                "id": "B01",
                "segments": [
                    {
                        "id": "s1",
                        "lang": "zh",
                        "text": "这套设计极其精妙，先听现代韩语如何道出这一原理：",
                        "cues": ["听现代韩语原声如何读出这套仿生原理："],
                    },
                    {
                        "id": "s2",
                        "lang": "ko",
                        "text": "훈민정음은 발음 기관의 모양을 본떠 만든 과학적인 문자입니다.",
                    },
                ],
            }
        ]
        bad_rep = ntg.validate_narration_beats(bad_beats, language="zh-ko")
        codes = [e["code"] for e in bad_rep["errors"]]
        self.assertIn("external_recording_framing", codes)

        good_beats = [
            {
                "id": "B01",
                "segments": [
                    {
                        "id": "s1",
                        "lang": "zh",
                        "text": "这套设计极其精妙，用现代韩语读出来，一句话就道破了玄机：",
                        "cues": ["这套设计极其精妙", "用现代韩语读出来，一句话就道破了玄机："],
                    },
                    {
                        "id": "s2",
                        "lang": "ko",
                        "text": "훈민정음은 발음 기관의 모양을 본떠 만든 과학적인 문자입니다.",
                    },
                ],
            }
        ]
        good_rep = ntg.validate_narration_beats(good_beats, language="zh-ko")
        self.assertEqual(good_rep["errors"], [])

    def test_platform_moderation_and_video_ocr_compliance_gate(self) -> None:
        sys.path.insert(0, str(ROOT / "runtime/workbench/scripts"))
        import narration_text_guard as ntg

        # 1. Exact historical triggers from Medical Anthropology S01E06 v1 (recreational inhalants + superlative + gore)
        bad_beats = [
            {
                "id": "B01",
                "title": "终结清醒锯腿的救命神药",
                "text": "早在十九世纪初，一氧化二氮与乙醚在街头杂耍派对沦为娱乐玩具，吸一袋笑气就能忘却牙痛。",
                "tts_text": "早在十九世纪初，一氧化二氮与乙醚在街头杂耍派对沦为娱乐玩具，吸一袋笑气就能忘却牙痛。",
            }
        ]
        bad_rep = ntg.validate_narration_beats(bad_beats, language="zh")
        codes = {e["code"] for e in bad_rep["errors"]}
        self.assertIn("xhs_recreational_inhalant_term", codes)
        self.assertIn("xhs_controlled_substance_recreational_framing", codes)
        self.assertIn("xhs_medical_superlative_claim", codes)
        self.assertIn("xhs_graphic_gore_phrasing", codes)

        # 2. Compliant academic framing + legitimate clinical debunking pass with 0 errors
        compliant_beats = [
            {
                "id": "B01",
                "title": "一八四六年圆顶讲堂演示",
                "text": "早在十八世纪末，化学家戴维在皇家研究院发现，特定挥发气体可暂缓牙痛，也提醒患者切勿轻信所谓祖传秘方，或是包治百病的虚假宣传。",
                "tts_text": "早在十八世纪末，化学家戴维在皇家研究院发现，特定挥发气体可暂缓牙痛，也提醒患者切勿轻信所谓祖传秘方，或是包治百病的虚假宣传。",
            }
        ]
        ok_rep = ntg.validate_narration_beats(compliant_beats, language="zh")
        self.assertEqual(ok_rep["errors"], [], f"Expected compliant academic + debunking beats to pass: {ok_rep}")

        # 3. emit-vault-bundle fails closed when stage TypeScript OCR card contains banned phrasing
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pub = tmp / "pub"
            proj = tmp / "proj"
            vault = tmp / "vault"
            pub.mkdir()
            (proj / "src").mkdir(parents=True)
            (pub / "video.mp4").write_bytes(b"fake-mp4")
            (pub / "封面.jpg").write_bytes(b"fake-jpg")
            (pub / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:04,000\n波士顿麻省总医院圆顶讲堂\n", encoding="utf-8")
            (pub / "小红书文案.txt").write_text("医学史06：告别手术剧痛的破晓时刻\n严谨医学史科普\n", encoding="utf-8")
            (pub / "微信视频号文案.txt").write_text("视频号科普文案\n", encoding="utf-8")
            (pub / "发布交付包.md").write_text("# 发布交付包\n", encoding="utf-8")
            (proj / "src/episodeshots.ts").write_text(
                'export const S07 = { title: "沉睡四十年的救命神药：乡村乙醚狂欢夜", detail: "青年撞破小腿血流如注" };\n',
                encoding="utf-8",
            )

            blocked_cp = subprocess.run(
                [
                    sys.executable,
                    str(CTL),
                    "emit-vault-bundle",
                    "--publish-dir",
                    str(pub),
                    "--project",
                    str(proj),
                    "--vault-root",
                    str(vault),
                    "--account",
                    "demo-science-channel",
                    "--series-id",
                    "medical_history_s01",
                    "--series-display-name",
                    "医学史剧场",
                    "--topic-id",
                    "medical_history",
                    "--item-id",
                    "06_ether_dome",
                    "--number",
                    "6",
                    "--item-folder",
                    "06_波士顿圆顶讲堂",
                    "--title",
                    "从28秒极速手术到1846年波士顿圆顶讲堂",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(blocked_cp.returncode, 0)
            self.assertIn("Platform moderation & video-OCR compliance gate blocked", blocked_cp.stderr)

    def test_polish_narration_cli_and_lexical_zero_split_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            nar_p = tmp / "narration.json"
            nar_p.write_text(
                json.dumps(
                    {
                        "language": "zh",
                        "beats": [
                            {
                                "id": "B01",
                                "text": "工匠修建自，己的石屋，并在龟兹石窟留下拓片与契约。",
                                "cues": ["工匠修建自己的石屋", "并在龟兹石窟留下拓", "片与契约"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            # Before polish: strict audit fails closed on mid-word comma, cue word split, and unannotated polyphones
            pre_aud = subprocess.run(
                [sys.executable, str(CTL), "audit-narration", "--narration", str(nar_p), "--strict-warnings"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(pre_aud.returncode, 0)

            # Run polish-narration --in-place
            pol_cp = subprocess.run(
                [sys.executable, str(CTL), "polish-narration", "--narration", str(nar_p), "--in-place"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(pol_cp.stdout)["ok"])

            # After polish: strict audit passes with 0 errors and 0 warnings
            post_aud = subprocess.run(
                [sys.executable, str(CTL), "audit-narration", "--narration", str(nar_p), "--strict-warnings"],
                capture_output=True,
                text=True,
                check=True,
            )
            post_rep = json.loads(post_aud.stdout)
            self.assertEqual(post_rep["errors"], [])
            self.assertEqual(post_rep["warnings"], [])


if __name__ == "__main__":
    unittest.main()
