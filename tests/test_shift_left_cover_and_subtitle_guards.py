#!/usr/bin/env python3
"""Regression tests for Shift-Left Cover & Subtitle Hardening (`cutout_selector`, `poster_4x3`, `v3_stage_primitives`)."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import opl_cover_engine as oce  # noqa: E402
import compose_episode_cover as cec  # noqa: E402
import v3_stage_primitives as v3p  # noqa: E402


def _make_clean_diecut(path: Path, fill: tuple[int, int, int, int] = (62, 134, 152, 255)) -> Path:
    im = cec.Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    d = cec.ImageDraw.Draw(im)
    d.ellipse((44, 44, 276, 276), fill=fill, outline=(244, 236, 216, 255), width=8)
    im.save(path)
    return path


def _make_padded_dark_box(path: Path, pad: int = 12) -> Path:
    """Simulate a legacy unmatted dark-bordered card wrapped in transparent padding (corners=[0,0,0,0] but inner bbox is solid dark box)."""
    im = cec.Image.new("RGBA", (360, 280), (0, 0, 0, 0))
    d = cec.ImageDraw.Draw(im)
    d.rectangle((pad, pad, 360 - pad - 1, 280 - pad - 1), fill=(18, 22, 28, 255))
    d.ellipse((90, 60, 270, 220), fill=(196, 142, 74, 255))
    im.save(path)
    return path


def _make_opaque_corner_image(path: Path) -> Path:
    im = cec.Image.new("RGBA", (300, 300), (242, 236, 224, 255))
    d = cec.ImageDraw.Draw(im)
    d.ellipse((50, 50, 250, 250), fill=(52, 118, 142, 255))
    im.save(path)
    return path


class TestShiftLeftCoverAndSubtitleGuards(unittest.TestCase):
    def test_cutout_selector_blocks_graphic_pathology_cover_eligible_false_and_dark_boxes(self) -> None:
        self.assertTrue(oce.has_cover_hazard_tokens("antithrombotic_melena_tarry_stool_papercut_v2"))
        self.assertTrue(oce.has_cover_hazard_tokens("diabetic_plantar_ulcer_v1"))
        self.assertTrue(oce.has_cover_hazard_tokens("clean_id_v1", "严重足底溃疡流脓坏疽"))
        self.assertFalse(oce.has_cover_hazard_tokens("pcos_amh_follicle_guide_hero_v1", "多囊卵巢抗缪勒管激素指南"))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p_clean = _make_clean_diecut(td_p / "clean_hero.png")
            p_dark_box = _make_padded_dark_box(td_p / "padded_dark_box.png", pad=12)
            p_opaque = _make_opaque_corner_image(td_p / "opaque_corners.png")

            qa_clean = oce.inspect_cutout_alpha_and_border(p_clean)
            self.assertTrue(qa_clean["ok"], qa_clean)

            qa_dark = oce.inspect_cutout_alpha_and_border(p_dark_box)
            self.assertFalse(qa_dark["ok"], qa_dark)
            self.assertEqual(qa_dark["reason"], "opaque_dark_box_frame")

            qa_opaque = oce.inspect_cutout_alpha_and_border(p_opaque)
            self.assertFalse(qa_opaque["ok"], qa_opaque)
            self.assertEqual(qa_opaque["reason"], "opaque_image_corners")

            records = [
                {
                    "asset_id": "urea_memory_dark_card_v1",
                    "path": p_dark_box,
                    "hay": "pcos ovary hormone 多囊 卵巢 激素",
                    "is_generic_template": False,
                },
                {
                    "asset_id": "legacy_ineligible_ovary_v1",
                    "path": p_clean,
                    "hay": "pcos ovary hormone 多囊 卵巢 激素",
                    "cover_eligible": False,
                    "is_generic_template": False,
                },
                {
                    "asset_id": "melena_tarry_stool_v2",
                    "path": p_clean,
                    "hay": "pcos ovary柏油样黑便",
                    "is_generic_template": False,
                },
                {
                    "asset_id": "pcos_amh_follicle_guide_hero_v1",
                    "path": p_clean,
                    "hay": "pcos amh ovary hormone 多囊 卵巢 指南",
                    "cover_eligible": True,
                    "is_generic_template": False,
                },
            ]
            # Even when explicitly curated, dark-box, cover_eligible=False, and graphic pathology IDs are blocked!
            sel = oce.select_cutouts_from_records(
                records,
                series_id="pro_pcos_s01",
                episode_id="01_pcos_amh",
                xhs_title="多囊国际新指南AMH",
                curated_asset_ids=[
                    "urea_memory_dark_card_v1",
                    "legacy_ineligible_ovary_v1",
                    "melena_tarry_stool_v2",
                    "pcos_amh_follicle_guide_hero_v1",
                ],
            )
            self.assertEqual(sel["asset_ids"], ["pcos_amh_follicle_guide_hero_v1"])

            # Direct compose_episode_cover also rejects padded dark-box cutouts fail-closed.
            with self.assertRaisesRegex(ValueError, "cover_ineligible_cutout_border"):
                cec.compose_episode_cover(
                    series_id="pro_pcos_s01",
                    episode_id="01_pcos_amh",
                    series_title="多囊与生殖内分泌指南",
                    ep_num=1,
                    xhs_title="多囊国际新指南解读",
                    out_jpg=td_p / "bad_cover.jpg",
                    domain_pack="medical_science",
                    cutout_paths=[p_dark_box],
                )

    def test_jieba_subtitle_word_protection_semantic_distillation_and_ellipsis_block(self) -> None:
        im = cec.Image.new("RGBA", (1440, 1080), (0, 0, 0, 0))
        dr = cec.ImageDraw.Draw(im)
        font = cec.load_cjk_font(30, serif=False, weight="medium")

        # 1. Multi-line wrap_subtitle_lossless respects jieba(HMM=False) lexical compounds.
        sub_compound = "超声显微镜检查胰岛素抵抗与甲状腺功能异常的完整门诊复查路径拆解"
        w_line = cec._text_size(dr, "超声显微镜检查胰岛素抵", font)[0]
        wrapped = cec.wrap_subtitle_lossless(dr, sub_compound, font, w_line)
        self.assertGreaterEqual(len(wrapped), 2, wrapped)
        for compound in ("显微镜", "胰岛素", "甲状腺"):
            self.assertTrue(any(compound in ln for ln in wrapped), f"{compound} split across {wrapped}")

        # 2. Overlong subtitle distills to complete semantic clauses with ZERO ellipsis across all layouts,
        #    and stamp_locked_cover_into_bundle_doc writes top-level cover_cutout_ids!
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            hero = _make_clean_diecut(td_p / "pcos_amh_follicle_guide_hero_v1.png")
            very_long_sub = (
                "2023国际多囊卵巢新指南重磅更新：成人抗缪勒管激素首次获批替代经阴道超声计数，"
                "但青春期初潮八年内严禁凭超声多囊样改变贸然贴标签，避免过度焦虑与误诊干预"
            )
            for lm in (0, 2, 3, 5, 7, 8):
                out_jpg = td_p / f"cov_lm{lm}.jpg"
                res = cec.compose_episode_cover(
                    series_id="pro_pcos_s01",
                    episode_id="01_pcos_amh",
                    series_title="多囊与生殖代谢新变",
                    ep_num=1,
                    xhs_title="多囊新指南：AMH能替超声但青春期禁用",
                    full_title="多囊新指南：AMH能替超声但青春期禁用",
                    subtitle_text=very_long_sub,
                    out_jpg=out_jpg,
                    domain_pack="medical_science",
                    cutout_paths=[hero],
                    layout_override=lm,
                    palette_override=0,
                )
                self.assertTrue(res["layout_qa"]["ok"], res["layout_qa"])
                joined_sub = "".join(res["subtitle"])
                self.assertNotIn("…", joined_sub, f"lm={lm} had ellipsis: {res['subtitle']}")
                self.assertNotIn("...", joined_sub, f"lm={lm} had ascii ellipsis: {res['subtitle']}")

            bdoc: dict = {"files": {}}
            cec.stamp_locked_cover_into_bundle_doc(bdoc, td_p / "cov_lm8.jpg", res)
            self.assertEqual(bdoc["cover_cutout_ids"], ["pcos_amh_follicle_guide_hero_v1"])
            self.assertEqual(bdoc["cover_layout_qa"]["cutout_ids"], ["pcos_amh_follicle_guide_hero_v1"])

        # 3. layout_qa explicitly blocks any rendered headline or subtitle containing ellipsis.
        qa_fail = cec._verify_layout_bounds(
            text_safe_zone=(0, 0, 1000, 800),
            pill_box=(40, 40, 240, 80),
            head_boxes=[(40, 120, 500, 180)],
            sub_boxes=[(40, 240, 520, 280)],
            sig_box=(40, 700, 260, 740),
            sticker_boxes=[],
            divider_coord=None,
            rendered_lines=["多囊指南 · 第 01 集", "多囊新指南解读", "成人抗缪勒管激素首次获批替代超声…"],
            is_horizontal=False,
        )
        self.assertFalse(qa_fail["ok"])
        self.assertTrue(any(i.startswith("subtitle_ellipsis_truncated:") for i in qa_fail["issues"]), qa_fail["issues"])

    def test_v3_stage_primitives_compile_effective_digest_blocks_visual_pen_props(self) -> None:
        dig = v3p.compile_effective_digest(
            {
                "title": "围术期肠促胰素洗脱时间窗",
                "xhs_title": "备孕停药洗脱时间窗怎么算",
                "compliance_profile": "medical-science",
                "curated_asset_ids": ["glp1_pen_delayed_gastric_retention_symbol_papercut_v1"],
                "segments": [{"spoken_text": "今天讲备孕洗脱期。", "subtitle_text": "今天讲备孕洗脱期。"}],
            }
        )
        self.assertEqual(dig["compliance_ok"], 0)
        self.assertTrue(dig["compliance_violations"], dig)

        dig_melena = v3p.compile_effective_digest(
            {
                "title": "绝经激素二十年复盘",
                "xhs_title": "绝经激素二十年复盘：时间窗与经皮优势",
                "compliance_profile": "medical-science",
                "curated_asset_ids": ["antithrombotic_melena_tarry_stool_peri_dental_papercut_v2"],
                "segments": [{"spoken_text": "今天复盘经皮给药。", "subtitle_text": "今天复盘经皮给药。"}],
            }
        )
        self.assertEqual(dig_melena["compliance_ok"], 0)
        self.assertTrue(dig_melena["compliance_violations"], dig_melena)

    def test_rebuilder_blocks_graphic_melena_and_opaque_dark_box_stage_props(self) -> None:
        import json
        import autocast_v2_rebuilder as avr

        self.assertIsNotNone(
            avr._XHS_RESTRICTED_MEDICAL_PROP_RE.search("antithrombotic_melena_tarry_stool_peri_dental_papercut_v2")
        )
        with tempfile.TemporaryDirectory() as td:
            med_root = Path(td)
            (med_root / "catalog").mkdir(parents=True)
            (med_root / "collections").mkdir(parents=True)
            rev = "abcdef01"
            for slug in (
                "urea_breath_test_active_vs_antibody_memory_card_papercut_v1",
                "rx_named_followup_instrument_papercut_v2",
                "uterus_ovary_normal_papercut_v1",
            ):
                pdir = med_root / "payloads" / "paper-theatre" / slug / rev / "files"
                pdir.mkdir(parents=True)
                _make_clean_diecut(pdir / "payload.webp")

            assets_rows = [
                {
                    "id": f"paper:urea_breath_test_active_vs_antibody_memory_card_papercut_v1@{rev}",
                    "revision": rev,
                    "content_bounds": [20, 20, 300, 300],
                    "discovery": {"category": "prop", "tags": ["card"]},
                },
                {
                    "id": f"paper:rx_named_followup_instrument_papercut_v2@{rev}",
                    "revision": rev,
                    "content_bounds": [20, 20, 300, 300],
                    "discovery": {
                        "category": "prop",
                        "display_title": "阿司匹林与优甲乐复查量表",
                        "tags": ["followup"],
                    },
                },
                {
                    "id": f"paper:uterus_ovary_normal_papercut_v1@{rev}",
                    "revision": rev,
                    "content_bounds": [20, 20, 300, 300],
                    "discovery": {"category": "anatomy", "tags": ["uterus", "ovary"]},
                },
            ]
            (med_root / "catalog" / "assets.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in assets_rows) + "\n",
                encoding="utf-8",
            )
            (med_root / "collections" / "discovery.json").write_text(
                json.dumps(
                    {
                        "schema": "mac_asset_discovery/v1",
                        "assets": {
                            "urea_breath_test_active_vs_antibody_memory_card_papercut_v1": {
                                "cover_eligible": False,
                                "cover_ineligible_reason": "opaque_dark_box_frame",
                            },
                            "rx_named_followup_instrument_papercut_v2": {
                                "cover_eligible": True,
                            },
                            "uterus_ovary_normal_papercut_v1": {
                                "cover_eligible": True,
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            orig_root = avr.MED_ASSETS_ROOT
            try:
                avr.MED_ASSETS_ROOT = med_root
                avr._MED_CATALOG_MTIME_NS = -1
                avr._MED_CURATED_CATALOG_CACHE = None
                avr._MED_ASSET_INDEX_CACHE = None
                _, by_slug, _, _ = avr.get_med_curated_catalog()
                rejected = avr.get_med_rejected_stage_slugs()
                idx = avr.get_med_assets_index()
                self.assertIn("urea_breath_test_active_vs_antibody_memory_card_papercut_v1", rejected)
                self.assertIn("rx_named_followup_instrument_papercut_v2", rejected)
                self.assertNotIn("urea_breath_test_active_vs_antibody_memory_card_papercut_v1", by_slug)
                self.assertNotIn("rx_named_followup_instrument_papercut_v2", by_slug)
                self.assertNotIn("urea_breath_test_active_vs_antibody_memory_card_papercut_v1", idx)
                self.assertNotIn("rx_named_followup_instrument_papercut_v2", idx)
                self.assertIn("uterus_ovary_normal_papercut_v1", by_slug)
                self.assertIn("uterus_ovary_normal_papercut_v1", idx)
            finally:
                avr.MED_ASSETS_ROOT = orig_root
                avr._MED_CATALOG_MTIME_NS = -1
                avr._MED_CURATED_CATALOG_CACHE = None
                avr._MED_ASSET_INDEX_CACHE = None


if __name__ == "__main__":
    unittest.main()
