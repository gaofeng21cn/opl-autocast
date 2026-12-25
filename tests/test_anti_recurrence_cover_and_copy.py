"""Unit tests for v5 6-layout visual cover dedup, opening diversity & release-package copy hygiene."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_release_packages as brp  # noqa: E402
import chinese_prosody_lexicon as cpl  # noqa: E402
import compose_episode_cover as cec  # noqa: E402


class TestAntiRecurrenceCoverAndCopy(unittest.TestCase):
    def test_six_layout_cover_dedup_meets_dhash_and_cosine_thresholds(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            created: list[Path] = []
            titles = [
                "椎间盘膨出突出脱出四级",
                "腰突免疫巨噬细胞自吸收",
                "光板硬木床卧床一月误区",
                "急性腰痛禁练小燕飞指南",
                "腰椎管狭窄购物车征识别",
                "腰突保守与微创三条红线",
            ]
            for i, title in enumerate(titles, start=1):
                dst = out_dir / f"ep{i:02d}.jpg"
                res = cec.compose_episode_cover(
                    series_id="demo_spine_s01",
                    episode_id=f"0{i}_demo",
                    series_title="脊柱健康科普",
                    ep_num=i,
                    xhs_title=title,
                    full_title=title,
                    out_jpg=dst,
                    domain_pack="medical_science",
                    avoid_cover_paths=created,
                    min_dhash_dist=16,
                    max_cos_sim=0.90,
                )
                self.assertEqual(res["cover_edition"], cec.COVER_EDITION)
                self.assertEqual(res["cover_dimensions"], [1440, 1080])
                if created:
                    self.assertTrue(
                        res["visual_dedup"]["ok"],
                        f"ep{i} failed visual dedup: {res['visual_dedup']}",
                    )
                    self.assertGreaterEqual(res["visual_dedup"]["min_dhash_dist"], 16)
                    self.assertLess(res["visual_dedup"]["max_cos_sim"], 0.90)
                created.append(dst)

            # Backward-compatible locked-cover check accepts v4 and v5
            bdoc_v4 = {
                "cover_edition": cec.LEGACY_COVER_EDITION_V4,
                "cover_poster_sha256": "a" * 64,
                "cover_dimensions": [1440, 1080],
                "files": {"封面.jpg": {"sha256": "a" * 64}},
            }
            self.assertTrue(cec.has_verified_locked_cover(bdoc_v4))

    def test_broken_commas_and_single_disclaimer_idempotency(self) -> None:
        raw = "这是中老年腰椎，管狭窄症和脊髓型，颈椎病的初，发症状，扶着，购物车走会轻松。拖久了，神经死掉。"
        healed = cpl.heal_tts_broken_commas(raw)
        self.assertIn("腰椎管狭窄症", healed)
        self.assertIn("脊髓型颈椎病", healed)
        self.assertIn("初发症状", healed)
        self.assertIn("扶着购物车", healed)
        self.assertIn("拖久了，神经死掉。", healed)

        ep = {
            "xiaohongshu_title": "户外防虫指南",
            "xiaohongshu_copy": (
                "喷好合规驱蚊成分或合规驱蚊成分驱避剂。\n"
                "注意观察腰椎，管狭窄症。\n\n"
                "医学科普仅供参考，具体诊疗请以正规医院面诊为准。"
            ),
            "xiaohongshu_tags": ["健康科普"],
            "channels_title": "户外防虫指南",
            "channels_copy": "喷好合规驱蚊成分驱避剂。",
            "channels_tags": ["健康科普"],
            "pinned_comment": "欢迎交流。",
        }
        xhs = brp.platform_text(ep, "xiaohongshu")
        self.assertNotIn("合规驱蚊成分或合规驱蚊成分", xhs)
        self.assertIn("合规驱蚊剂", xhs)
        self.assertIn("腰椎管狭窄症", xhs)
        self.assertIn("医学科普仅供参考", xhs)
        self.assertNotIn(brp.DISCLAIMER, xhs)
        ch = brp.platform_text(ep, "channels")
        self.assertIn(brp.DISCLAIMER, ch)


if __name__ == "__main__":
    unittest.main()
