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

    def test_priority_sibling_dedup_under_cross_series_noise(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            noise_covers: list[Path] = []
            for idx in range(12):
                dst = out_dir / f"noise_{idx:02d}.jpg"
                cec.compose_episode_cover(
                    series_id=f"noise_s{idx:02d}",
                    episode_id=f"01_noise_{idx}",
                    series_title=f"杂项系列{idx}",
                    ep_num=1,
                    xhs_title=f"跨系列背景噪声标题{idx}",
                    full_title=f"跨系列背景噪声标题{idx}",
                    out_jpg=dst,
                    domain_pack="general_science",
                )
                noise_covers.append(dst)

            same_series: list[Path] = []
            titles = [
                "标准轨距如何锁死千年城市",
                "私铁百货怎样造出东京郊区",
                "四十毫米座椅间距的人体账",
                "卧铺列车里的移动外交密室",
                "新干线闭塞信号零亡命事故",
                "伦敦地铁拓扑图的认知革命",
            ]
            for i, title in enumerate(titles, start=1):
                dst = out_dir / f"rail_{i:02d}.jpg"
                res = cec.compose_episode_cover(
                    series_id="rail_transit_and_city_building_anthropology_s01",
                    episode_id=f"0{i}_rail",
                    series_title="铁轨与城市人类学",
                    ep_num=i,
                    xhs_title=title,
                    full_title=title,
                    out_jpg=dst,
                    domain_pack="general_science",
                    priority_avoid_cover_paths=same_series,
                    avoid_cover_paths=noise_covers,
                    min_dhash_dist=16,
                    max_cos_sim=0.90,
                )
                if same_series:
                    vd = res["visual_dedup"]
                    self.assertTrue(vd["priority_ok"], f"ep{i} priority dedup failed: {vd}")
                    self.assertEqual(vd["priority_peer_count"], len(same_series))
                    self.assertGreaterEqual(vd["priority_min_dhash_dist"], 16)
                    self.assertLess(vd["priority_max_cos_sim"], 0.90)
                same_series.append(dst)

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

    def test_prepare_diecut_sticker_padded_shadow_has_no_hard_edge_or_opaque_black(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "square.png"
            cec.Image.new("RGBA", (220, 220), (190, 120, 60, 255)).save(src)
            st = cec.prepare_diecut_sticker(src, 260)
            a = st.getchannel("A")
            w, h = st.size
            # Outer edges must be completely transparent so rotation never reveals a clipped rectangle.
            border_max = max(
                max(a.getpixel((x, 0)) for x in range(w)),
                max(a.getpixel((x, h - 1)) for x in range(w)),
                max(a.getpixel((0, y)) for y in range(h)),
                max(a.getpixel((w - 1, y)) for y in range(h)),
            )
            self.assertEqual(border_max, 0)

            pad = 52
            nw = w - pad * 2
            nh = h - pad * 2
            mid_y = pad + nh // 2
            # Shadow tail outside the right edge of the sticker (and past the white rim) must stay soft & <= 150 alpha.
            shadow_start_x = pad + nw + 10
            shadow_vals = [a.getpixel((x, mid_y)) for x in range(shadow_start_x, w)]
            self.assertGreater(max(shadow_vals), 0)
            self.assertLessEqual(max(shadow_vals), 150)
            max_step = max(abs(shadow_vals[i + 1] - shadow_vals[i]) for i in range(len(shadow_vals) - 1))
            self.assertLessEqual(max_step, 30)


if __name__ == "__main__":
    unittest.main()
