"""Comprehensive unit tests for Cover Engine v6.2 P0-P2 upgrades."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compose_episode_cover as cec  # noqa: E402
import cover_perceptual_embed as cpe  # noqa: E402
import cover_visual_critic as cvc  # noqa: E402


def _make_rgba_fixture(path: Path, fill: tuple[int, int, int, int], accent: tuple[int, int, int, int]) -> Path:
    im = cec.Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    d = cec.ImageDraw.Draw(im)
    d.ellipse((36, 36, 284, 284), fill=fill, outline=accent, width=10)
    d.rectangle((110, 96, 210, 224), fill=accent)
    im.save(path)
    return path


class TestCoverV6P0P2(unittest.TestCase):
    def test_all_20_palettes_pass_wcag_aa(self) -> None:
        for bank_name, bank in (("EDITORIAL", cec.EDITORIAL_PALETTES), ("CLINICAL", cec.CLINICAL_PALETTES)):
            for i, (bg, card, acc, fg, sub, pbg, pfg, _is_dark) in enumerate(bank):
                self.assertGreaterEqual(
                    min(cec.wcag_contrast_ratio(cec._hex_rgb(fg), cec._hex_rgb(bg)), cec.wcag_contrast_ratio(cec._hex_rgb(fg), cec._hex_rgb(card))),
                    7.0,
                    f"{bank_name}[{i}] headline contrast < 7.0",
                )
                self.assertGreaterEqual(
                    min(cec.wcag_contrast_ratio(cec._hex_rgb(sub), cec._hex_rgb(bg)), cec.wcag_contrast_ratio(cec._hex_rgb(sub), cec._hex_rgb(card))),
                    4.5,
                    f"{bank_name}[{i}] subtitle contrast < 4.5",
                )
                self.assertGreaterEqual(
                    cec.wcag_contrast_ratio(cec._hex_rgb(pfg), cec._hex_rgb(pbg)),
                    4.5,
                    f"{bank_name}[{i}] pill contrast < 4.5",
                )
                self.assertGreaterEqual(
                    min(cec.wcag_contrast_ratio(cec._hex_rgb(acc), cec._hex_rgb(bg)), cec.wcag_contrast_ratio(cec._hex_rgb(acc), cec._hex_rgb(card))),
                    4.5,
                    f"{bank_name}[{i}] accent contrast < 4.5",
                )

    def test_cutout_luminance_adaptive_mount_flip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Very bright ivory sticker on dark palette's default light mount (#F5EFE3) must flip to dark mount!
            ivory = _make_rgba_fixture(d / "ivory.png", (245, 240, 228, 255), (218, 212, 198, 255))
            # Very dark obsidian sticker on light palette's default dark mount (#1C2F39) must flip to light mount!
            obsidian = _make_rgba_fixture(d / "obsidian.png", (26, 30, 34, 255), (52, 58, 64, 255))

            res_ivory = cec.compose_episode_cover(
                series_id="demo_luma_s01",
                episode_id="01_ivory",
                series_title="骨骼健康指南",
                ep_num=1,
                xhs_title="骨密度低别乱补钙",
                full_title="骨密度低别乱补钙，先查维生素D",
                out_jpg=d / "ivory_lm2.jpg",
                domain_pack="medical_science",
                cutout_paths=[ivory],
                layout_override=2,
                palette_override=0,  # dark bg -> normally light mount
            )
            self.assertGreaterEqual(res_ivory["layout_qa"]["fg_bg_luma_delta"], 0.45)

            res_obs = cec.compose_episode_cover(
                series_id="demo_luma_s01",
                episode_id="02_obsidian",
                series_title="骨骼健康指南",
                ep_num=2,
                xhs_title="腰突三条红线必看",
                full_title="腰突保守治疗三条红线",
                out_jpg=d / "obs_lm2.jpg",
                domain_pack="medical_science",
                cutout_paths=[obsidian],
                layout_override=2,
                palette_override=1,  # light bg -> normally dark mount
            )
            self.assertGreaterEqual(res_obs["layout_qa"]["fg_bg_luma_delta"], 0.45)

    def test_heterogeneous_templates_lm6_lm7_lm8_and_video_frame(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            c1 = _make_rgba_fixture(d / "c1.png", (196, 134, 62, 255), (42, 92, 86, 255))
            c2 = _make_rgba_fixture(d / "c2.png", (152, 52, 48, 255), (242, 224, 184, 255))
            # Synthetic cinema stage frame image
            vf = d / "stage_frame.jpg"
            im = cec.Image.new("RGB", (1440, 1080), (42, 68, 86))
            dr = cec.ImageDraw.Draw(im)
            dr.ellipse((420, 160, 1020, 760), fill=(214, 164, 92))
            dr.rectangle((180, 280, 480, 660), fill=(120, 58, 48))
            im.save(vf, format="JPEG")

            configs = [
                ("cinema_fullbleed", 6, vf, [c1]),
                ("cinema_fullbleed", 6, None, [c1]),
                ("duel_split", 7, None, [c1, c2]),
                ("duel_split", 7, None, [c1]),
                ("editorial_bold", 8, None, [c1]),
            ]
            for idx, (fam, lm, vfp, cuts) in enumerate(configs):
                dst = d / f"het_{idx}.jpg"
                res = cec.compose_episode_cover(
                    series_id="demo_het_s01",
                    episode_id=f"0{idx+1}_test",
                    series_title="体检报告精读指南",
                    ep_num=idx + 1,
                    xhs_title="同样血脂3.1 mmol/L，为何建议相反？",
                    full_title="同样血脂3.1 mmol/L，两种风险人群的达标线真相",
                    out_jpg=dst,
                    domain_pack="medical_science",
                    cutout_paths=cuts,
                    template_family=fam,
                    video_frame_path=vfp,
                    mobile_hook_mode=True,
                )
                self.assertEqual(res["layout_mode"], lm)
                self.assertEqual(res["cover_template_family"], fam)
                self.assertTrue(res["layout_qa"]["ok"], f"{fam} failed: {res['layout_qa']}")
                self.assertGreaterEqual(res["layout_qa"]["wcag_min_ratio"], 3.5)
                self.assertTrue(res["cover_critic"]["ok"], f"{fam} critic failed: {res['cover_critic']}")
                self.assertGreaterEqual(res["cover_critic"]["overall_10"], 7.0)
                if vfp is not None:
                    self.assertTrue(res["used_video_frame"])

            # Verify additive bundle stamping keeps COVER_EDITION compatible!
            bdoc: dict = {"files": {}}
            cec.stamp_locked_cover_into_bundle_doc(bdoc, d / "het_4.jpg", res)
            self.assertEqual(bdoc["cover_edition"], cec.COVER_EDITION)
            self.assertEqual(bdoc["cover_engine_version"], cec.COVER_ENGINE_VERSION)
            self.assertTrue(cec.has_verified_locked_cover(bdoc))
            self.assertIn("cover_critic_score_10", bdoc)

    def test_perceptual_embed_backends_and_mmr_bandit_auto_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            c1 = _make_rgba_fixture(d / "c1.png", (196, 134, 62, 255), (42, 92, 86, 255))
            c2 = _make_rgba_fixture(d / "c2.png", (62, 128, 164, 255), (242, 212, 148, 255))

            # Fallback HOG-LAB backend must always be deterministic & normalized.
            bk, vecs = cpe.embed_images([c1, c1, c2], backend="pillow_hog_lab_256")
            self.assertEqual(bk, "pillow_hog_lab_256")
            self.assertEqual(len(vecs[0]), 256)
            self.assertAlmostEqual(cpe.embed_cosine_sim(vecs[0], vecs[1]), 1.0, places=4)
            self.assertLess(cpe.embed_cosine_sim(vecs[0], vecs[2]), 0.99)

            # Auto mode with CTR priors favoring editorial_bold should pick well-separated diverse covers.
            priors = {
                "buckets": {
                    "template_family": {
                        "editorial_bold": {"bonus": 0.22},
                        "museum_framed": {"bonus": -0.15},
                    },
                    "polarity": {"dark": {"bonus": 0.08}, "light": {"bonus": -0.05}},
                }
            }
            peers: list[Path] = []
            fams: list[str] = []
            for i in range(4):
                dst = d / f"auto_{i}.jpg"
                res = cec.compose_episode_cover(
                    series_id="demo_auto_s01",
                    episode_id=f"0{i+1}_ep",
                    series_title="铁轨与城市人类学",
                    ep_num=i + 1,
                    xhs_title=[
                        "标准轨距锁死千年城市",
                        "真假信号灯对比拆解",
                        "座椅40毫米的人体账",
                        "卧铺列车里的外交密室",
                    ][i],
                    out_jpg=dst,
                    domain_pack="general_science",
                    cutout_paths=[c1 if i % 2 == 0 else c2],
                    avoid_cover_paths=peers,
                    template_family="auto",
                    mobile_hook_mode=True,
                    ctr_priors=priors,
                )
                self.assertTrue(res["layout_qa"]["ok"])
                self.assertGreaterEqual(res["candidates_evaluated"], 1)
                if peers:
                    self.assertTrue(res["visual_dedup"]["ok"], res["visual_dedup"])
                fams.append(res["cover_template_family"])
                peers.append(dst)
            self.assertGreaterEqual(len(set(fams)), 2, f"Expected heterogeneous families, got {fams}")
            self.assertNotIn("cinema_fullbleed", fams, f"auto mode must exclude cinema_fullbleed (lm=6), got {fams}")

    def test_mobile_critic_flags_tiny_font_and_low_contrast(self) -> None:
        im = cec.Image.new("RGB", (1440, 1080), (140, 140, 140))
        bad = cvc.evaluate_cover_mobile_critic(
            im,
            head_font_size=28,
            fg_bg_luma_delta=0.05,
            wcag_min_ratio=2.1,
            semantic_match_score=0.2,
        )
        self.assertFalse(bad["ok"])
        self.assertLess(bad["overall_10"], 6.0)
        self.assertTrue(any("small_mobile_headline_font" in x for x in bad["issues"]))
        self.assertTrue(any("low_wcag_contrast" in x for x in bad["issues"]))

    def test_mobile_hook_distiller_and_highlight_extractor(self) -> None:
        hook, sub = cec.distill_mobile_cover_hook(
            "同样血脂3.1 mmol/L，为何建议完全相反？",
            "",
            max_units=15.0,
        )
        self.assertEqual(hook, "为何建议完全相反？")
        self.assertIn("同样血脂3.1 mmol/L", sub)
        terms = cec.extract_highlight_terms("腰突3条红线：急性期禁练小燕飞")
        self.assertIn("3条", terms)
        self.assertIn("红线", terms)
        ep_hook, ep_sub = cec.distill_mobile_cover_hook(
            "欧亚神话03：退入地下古冢的爱尔兰神族",
            "",
            max_units=15.0,
        )
        self.assertEqual(ep_hook, "退入地下古冢的爱尔兰神族")
        self.assertNotIn("欧亚神话03", ep_hook)
        self.assertEqual(ep_sub, "")
        ep_keep, _ = cec.distill_mobile_cover_hook(
            "腰突3条红线：急性期禁练小燕飞",
            "",
            max_units=15.0,
        )
        self.assertEqual(ep_keep, "腰突3条红线：急性期禁练小燕飞")
        prep_h, prep_s = cec._prepare_headline_and_subtitle(
            xhs_title="站台说书05：求救口令为何喊Mayday",
            full_title="求救口令为何喊Mayday：从巴黎到克罗伊登机场",
            subtitle_text="求救口令为何喊Mayday：从巴黎到克罗伊登机场",
            episode_id="05_mayday_radio",
        )
        self.assertEqual(prep_h, "求救口令为何喊Mayday")
        self.assertNotIn("站台说书05", prep_s)
        self.assertIn("克罗伊登机场", prep_s)
        slug_h, slug_s = cec._prepare_headline_and_subtitle(
            xhs_title="动态心电图室性早搏负荷怎么看",
            full_title="03_holter_24h_burden_and_ablation_boundary",
            subtitle_text="03_holter_24h_burden_and_ablation_boundary",
            episode_id="03_holter_24h_burden_and_ablation_boundary",
        )
        self.assertEqual(slug_h, "动态心电图室性早搏负荷怎么看")
        self.assertEqual(slug_s, "")

    def test_wrap_subtitle_lossless_eliminates_two_char_orphan_tail(self) -> None:
        im = cec.Image.new("RGBA", (1200, 200), (0, 0, 0, 0))
        dr = cec.ImageDraw.Draw(im)
        font = cec.load_cjk_font(38, serif=False, weight="medium")
        sub = "荷马从未见过迈锡尼，为何能写对早他五百年失传的野猪牙头盔"
        # Derive wrap width from actual glyph advance so the test triggers identically on macOS CJK & Linux CI fonts.
        single_w = cec._text_size(dr, sub, font)[0]
        target_max_w = max(80, int(single_w * 0.90))
        lines = cec.wrap_subtitle_lossless(dr, sub, font, target_max_w)
        self.assertEqual(len(lines), 2, lines)
        self.assertGreaterEqual(cec._display_units(lines[-1]), 6.0, lines)
        for ch in ("荷马", "迈锡尼", "五百年", "野猪牙", "头盔"):
            self.assertIn(ch, "".join(lines))

    def test_nosplit_followup_and_ice_duel_headlines(self) -> None:
        self.assertEqual(
            cec.split_chinese_two_lines_smart("沙漠夜空造冰对决古冰窖"),
            ["沙漠夜空造冰", "对决古冰窖"],
        )
        im = cec.Image.new("RGBA", (1200, 200), (0, 0, 0, 0))
        dr = cec.ImageDraw.Draw(im)
        font = cec.load_cjk_font(72, serif=True, weight="bold")
        w6 = cec._text_size(dr, "乳腺结节定期", font)[0]
        lines, ok = cec._wrap_text_lines_balanced(dr, "乳腺结节定期随访", font, w6 + 2, max_lines=2)
        self.assertTrue(ok, lines)
        self.assertEqual(lines, ["乳腺结节", "定期随访"])

    def test_horizontal_long_subtitle_wraps_two_lines_and_empty_sub_centers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            c1 = Path(td) / "c1.png"
            im = cec.Image.new("RGBA", (300, 300), (0, 0, 0, 0))
            cec.ImageDraw.Draw(im).ellipse((30, 30, 270, 270), fill=(190, 90, 60, 255))
            im.save(c1)
            out_long = Path(td) / "long.jpg"
            res_long = cec.compose_episode_cover(
                series_id="polyglot_terminal_s01",
                episode_id="05_mayday_radio",
                series_title="站台与航站楼语言史",
                ep_num=5,
                xhs_title="求救口令为何喊Mayday",
                full_title="飞机遇险求救口令为什么跟五月劳动节同名？1923伦敦克罗伊登机场报务员与一句法语谐音的百年护航",
                subtitle_text="飞机遇险求救口令为什么跟五月劳动节同名？1923伦敦克罗伊登机场报务员与一句法语谐音的百年护航",
                out_jpg=out_long,
                domain_pack="humanities",
                account_signature="旅行人类学家",
                cutout_paths=[c1],
                layout_override=3,
                palette_override=7,
            )
            self.assertTrue(res_long["layout_qa"]["ok"], res_long["layout_qa"])
            self.assertEqual(len(res_long["subtitle"]), 2, res_long["subtitle"])

            out_empty = Path(td) / "empty.jpg"
            res_empty = cec.compose_episode_cover(
                series_id="palpitations_s01",
                episode_id="03_holter_24h",
                series_title="心悸早搏与动态心电图",
                ep_num=3,
                xhs_title="查出几千次早搏就要吃药消融吗",
                full_title="03_holter_24h_burden_and_ablation_boundary",
                subtitle_text="03_holter_24h_burden_and_ablation_boundary",
                out_jpg=out_empty,
                domain_pack="medical",
                account_signature="Dr. Mie 灭灭医生",
                cutout_paths=[c1],
                layout_override=3,
                palette_override=7,
            )
            self.assertTrue(res_empty["layout_qa"]["ok"], res_empty["layout_qa"])
            self.assertEqual(res_empty["subtitle"], [])


if __name__ == "__main__":
    unittest.main()
