"""Unit tests for v6 museum-editorial 6-layout visual cover dedup, fail-closed guards & zero-overflow typography."""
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


def _make_sample_cutouts(root: Path) -> list[Path]:
    """Create two distinct transparent RGBA sticker fixtures simulating real papercut assets."""
    p1 = root / "sticker_hero.png"
    im1 = cec.Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    d1 = cec.ImageDraw.Draw(im1)
    d1.ellipse((44, 44, 276, 276), fill=(196, 134, 62, 255), outline=(60, 34, 18, 255), width=8)
    d1.rectangle((112, 92, 208, 228), fill=(48, 108, 98, 255))
    im1.save(p1)

    p2 = root / "sticker_sub.png"
    im2 = cec.Image.new("RGBA", (260, 260), (0, 0, 0, 0))
    d2 = cec.ImageDraw.Draw(im2)
    d2.polygon([(130, 24), (236, 226), (24, 226)], fill=(156, 56, 48, 255), outline=(244, 232, 208, 255), width=6)
    im2.save(p2)
    return [p1, p2]


class TestAntiRecurrenceCoverAndCopy(unittest.TestCase):
    def test_six_layout_cover_dedup_meets_dhash_and_cosine_thresholds(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cutouts = _make_sample_cutouts(out_dir)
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
                    cutout_paths=cutouts,
                    avoid_cover_paths=created,
                    min_dhash_dist=16,
                    max_cos_sim=0.90,
                )
                self.assertEqual(res["cover_edition"], cec.COVER_EDITION)
                self.assertEqual(res["cover_dimensions"], [1440, 1080])
                self.assertTrue(res["layout_qa"]["ok"], res["layout_qa"])
                self.assertEqual(res["cutout_count"], 2)
                if created:
                    self.assertTrue(
                        res["visual_dedup"]["ok"],
                        f"ep{i} failed visual dedup: {res['visual_dedup']}",
                    )
                    self.assertGreaterEqual(res["visual_dedup"]["min_dhash_dist"], 16)
                    self.assertLess(res["visual_dedup"]["max_cos_sim"], 0.90)
                created.append(dst)

            # Backward-compatible locked-cover check accepts v4 and v6, and rejects poisoned v5.
            bdoc_v4 = {
                "cover_edition": cec.LEGACY_COVER_EDITION_V4,
                "cover_poster_sha256": "a" * 64,
                "cover_dimensions": [1440, 1080],
                "files": {"封面.jpg": {"sha256": "a" * 64}},
            }
            self.assertTrue(cec.has_verified_locked_cover(bdoc_v4))

            bdoc_v5_poisoned = {
                "cover_edition": cec.DEPRECATED_COVER_EDITION_V5,
                "cover_poster_sha256": "b" * 64,
                "cover_dimensions": [1440, 1080],
                "files": {"封面.jpg": {"sha256": "b" * 64}},
            }
            self.assertFalse(cec.has_verified_locked_cover(bdoc_v5_poisoned))

    def test_fail_closed_guards_reject_missing_cutouts_slug_and_ep_mismatch(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cutouts = _make_sample_cutouts(out_dir)
            with self.assertRaisesRegex(ValueError, "cover_missing_cutouts"):
                cec.compose_episode_cover(
                    series_id="epic_battlefield_forensics_s01",
                    episode_id="03_nibelungenlied",
                    series_title="史诗的法医现场",
                    ep_num=3,
                    xhs_title="史诗破案03：尼伯龙根屠龙与灭国真相",
                    out_jpg=out_dir / "missing.jpg",
                    domain_pack="general_science",
                    cutout_paths=[],
                )
            with self.assertRaisesRegex(ValueError, "cover_raw_series_slug_rejected"):
                cec.compose_episode_cover(
                    series_id="epic_battlefield_forensics_s01",
                    episode_id="03_nibelungenlied",
                    series_title="epic_battlefield_forensics_s01",
                    ep_num=3,
                    xhs_title="史诗破案03：尼伯龙根屠龙与灭国真相",
                    out_jpg=out_dir / "slug.jpg",
                    domain_pack="general_science",
                    cutout_paths=cutouts,
                )
            with self.assertRaisesRegex(ValueError, "cover_ep_num_mismatch"):
                cec.compose_episode_cover(
                    series_id="epic_battlefield_forensics_s01",
                    episode_id="03_nibelungenlied",
                    series_title="史诗的法医现场",
                    ep_num=4,
                    xhs_title="史诗破案03：尼伯龙根屠龙与灭国真相",
                    out_jpg=out_dir / "mismatch.jpg",
                    domain_pack="general_science",
                    cutout_paths=cutouts,
                )

    def test_all_six_layouts_handle_long_titles_without_overflow_or_unclosed_quotes(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cutouts = _make_sample_cutouts(out_dir)
            long_title = "《尼伯龙根之歌》屠龙宝藏背后的灭国真案：匈人王阿提拉与勃艮第王国覆灭史"
            long_sub = "为什么在五星酒店早餐厅穿浴袍会引发邻桌微妙不适：戈夫曼“前后台戏剧理论”拆解"
            for lm in range(6):
                res = cec.compose_episode_cover(
                    series_id="epic_battlefield_forensics_s01",
                    episode_id="03_nibelungenlied_dragon_hoard",
                    series_title="史诗的法医现场：野猪牙头盔与英雄传说",
                    ep_num=3,
                    xhs_title=long_title,
                    full_title=long_title,
                    subtitle_text=long_sub,
                    out_jpg=out_dir / f"long_lm{lm}.jpg",
                    domain_pack="general_science",
                    account_signature="通识博物剧场 · 立体剪纸图谱",
                    cutout_paths=cutouts,
                    layout_override=lm,
                    palette_override=lm % len(cec.EDITORIAL_PALETTES),
                )
                self.assertTrue(res["layout_qa"]["ok"], f"lm={lm} failed: {res['layout_qa']}")
                self.assertEqual(res["layout_qa"]["issues"], [])
                self.assertTrue(res["subtitle"], f"lm={lm} dropped subtitle unexpectedly")
                joined_sub = "".join(res["subtitle"])
                self.assertEqual(joined_sub.count("“"), joined_sub.count("”"), joined_sub)
                for ln in res["headline"]:
                    self.assertFalse(ln.endswith(("：", ":", "，", ",")), ln)

    def test_mid_sentence_question_mark_splits_without_breaking_compound_word(self) -> None:
        lines = cec.split_chinese_two_lines_smart("原醛吃药只盯血压达标？肾素去抑制金标准")
        self.assertEqual(lines, ["原醛吃药只盯血压达标？", "肾素去抑制金标准"])

    def test_pill_series_short_and_word_boundary_no_split_on_dyslipidemia_en(self) -> None:
        self.assertEqual(
            cec.clean_series_short("血脂异常、他汀与家族性高胆固醇（英文双语版）"),
            "血脂异常、他汀与家族性高胆固醇",
        )
        self.assertEqual(
            cec.clean_series_short("原发性醛固酮增多症与肾上腺偶发瘤新共识"),
            "原发性醛固酮增多症",
        )
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cutouts = _make_sample_cutouts(out_dir)
            for lm in range(6):
                res = cec.compose_episode_cover(
                    series_id="dyslipidemia_and_fh_en_s01",
                    episode_id="03_one_number_two_people",
                    series_title="血脂异常、他汀与家族性高胆固醇（英文双语版）",
                    ep_num=3,
                    xhs_title="英文科普｜同样血脂为何达标线不同",
                    full_title="Same LDL 3.1 mmol/L, Opposite Advice! Find Your Personal LDL Target",
                    subtitle_text="Same LDL 3.1 mmol/L, Opposite Advice! Find Your Personal LDL Target",
                    out_jpg=out_dir / f"dys_lm{lm}.jpg",
                    domain_pack="medical_science",
                    account_signature="Dr. Mie · Evidence-Based",
                    cutout_paths=cutouts,
                    layout_override=lm,
                    palette_override=lm % len(cec.CLINICAL_PALETTES),
                )
                self.assertTrue(res["layout_qa"]["ok"], f"lm={lm} failed: {res['layout_qa']}")
                self.assertIn("血脂异常、他汀与家族性高胆固醇", res["pill_text"])
                for ln in res["headline"]:
                    self.assertFalse(ln.endswith("血"), f"lm={lm} split 血脂: {res['headline']}")
                    self.assertFalse(ln.startswith("脂"), f"lm={lm} split 血脂: {res['headline']}")

    def test_verify_layout_bounds_allows_nonfinal_comma_rejects_terminal_punct(self) -> None:
        base_kwargs = {
            "text_safe_zone": (0, 0, 1000, 800),
            "pill_box": (40, 40, 200, 80),
            "head_boxes": [(40, 120, 480, 180), (40, 200, 440, 260)],
            "sub_boxes": [(40, 320, 460, 360), (40, 380, 420, 420)],
            "sig_box": (40, 700, 300, 740),
            "sticker_boxes": [],
            "divider_coord": None,
            "is_horizontal": False,
        }
        ok_res = cec._verify_layout_bounds(
            rendered_lines=[
                "血脂指南 · 第03集",
                "Same LDL 3.1 mmol/L,",
                "two different risks",
                "ApoB explains residual risk,",
                "not LDL cholesterol alone",
            ],
            **base_kwargs,
        )
        self.assertTrue(ok_res["ok"], ok_res)

        bad_pill = cec._verify_layout_bounds(
            rendered_lines=["血脂指南：", "Same LDL 3.1 mmol/L,", "two different risks", "Line 1", "Line 2"],
            **base_kwargs,
        )
        self.assertFalse(bad_pill["ok"])
        self.assertIn("dangling_punct:血脂指南：", bad_pill["issues"])

        bad_head = cec._verify_layout_bounds(
            rendered_lines=["血脂指南 · 第03集", "Same LDL 3.1 mmol/L,", "two different risks,", "Line 1", "Line 2"],
            **base_kwargs,
        )
        self.assertFalse(bad_head["ok"])
        self.assertIn("dangling_punct:two different risks,", bad_head["issues"])

        bad_sub = cec._verify_layout_bounds(
            rendered_lines=["血脂指南 · 第03集", "Line 1", "Line 2", "Sub line 1,", "Sub line 2:"],
            **base_kwargs,
        )
        self.assertFalse(bad_sub["ok"])
        self.assertIn("dangling_punct:Sub line 2:", bad_sub["issues"])

    def test_priority_sibling_dedup_under_cross_series_noise(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow not available")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cutouts = _make_sample_cutouts(out_dir)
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
                    cutout_paths=cutouts,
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
                    cutout_paths=cutouts,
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
            shadow_start_x = pad + nw + 10
            shadow_vals = [a.getpixel((x, mid_y)) for x in range(shadow_start_x, w)]
            self.assertGreater(max(shadow_vals), 0)
            self.assertLessEqual(max(shadow_vals), 150)
            max_step = max(abs(shadow_vals[i + 1] - shadow_vals[i]) for i in range(len(shadow_vals) - 1))
            self.assertLessEqual(max_step, 30)


if __name__ == "__main__":
    unittest.main()
