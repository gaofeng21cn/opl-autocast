from __future__ import annotations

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
        self.assertEqual(res["stages"], 7)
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
            aud = subprocess.run(
                [sys.executable, str(CTL), "audit-episode", "--project", str(ep_dir), "--duration-profile", "narrative_chapter"],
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
            self.assertTrue((scaf_dir / "src/kit/overlays.ts").is_file())

            pub = tmp / "pub"
            vault = tmp / "vault"
            pub.mkdir()
            (pub / "video.mp4").write_bytes(b"fake-mp4-payload")
            (pub / "封面.jpg").write_bytes(b"fake-jpg-cover")
            (pub / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n从混沌到盗火\n", encoding="utf-8")
            (pub / "小红书文案.txt").write_text("希腊神话01：盗火与潘多拉\n正文说明 #希腊神话\n", encoding="utf-8")
            (pub / "微信视频号文案.txt").write_text("希腊神话第一集\n", encoding="utf-8")
            (pub / "发布交付包.md").write_text("# 发布交付包\n", encoding="utf-8")

            em_cp = subprocess.run(
                [
                    sys.executable,
                    str(CTL),
                    "emit-vault-bundle",
                    "--publish-dir",
                    str(pub),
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


    def test_multilingual_bilingual_srt_and_cmu_retirement(self) -> None:
        sys.path.insert(0, str(ROOT / "runtime/workbench/scripts"))
        import render_narration as rn
        import zero_split_guard as zsg

        with self.assertRaisesRegex(ValueError, "不支持英文 CMU 音素"):
            rn.voxcpm_text("<hello|HH AH0 L OW1>")
        self.assertEqual(rn.voxcpm_text("<茶|CHA2>"), "{cha2}")

        bilingual_srt = (
            "1\n00:00:00,000 --> 00:00:04,200\n"
            "陆路丝绸之路把“茶”的发音传向欧亚大陆\n"
            "Overland Silk Road caravans carried the northern Mandarin word Cha across Eurasia.\n\n"
            "2\n00:00:04,200 --> 00:00:08,000\n"
            "在意大利餐厅点菜先分清三种馆子\n"
        )
        rep = zsg.audit_srt_zero_split(bilingual_srt, protected_terms=["丝绸之路", "意大利餐厅"])
        self.assertTrue(rep["ok"], f"Expected bilingual + selective single-line SRT to pass: {rep}")


if __name__ == "__main__":
    unittest.main()
