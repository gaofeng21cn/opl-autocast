#!/usr/bin/env python3
"""Tests verifying the unified `opl_cover_engine` subpackage and backward-compatible shims."""
from __future__ import annotations

import importlib.util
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
import cover_perceptual_embed as cpe  # noqa: E402
import cover_visual_critic as cvc  # noqa: E402


def _make_cutout(path: Path, color: tuple[int, int, int, int], *, variant: int = 0) -> Path:
    im = cec.Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    d = cec.ImageDraw.Draw(im)
    if variant == 0:
        d.ellipse((40, 40, 260, 260), fill=color)
        d.rectangle((100, 100, 200, 200), fill=(245, 240, 225, 255))
    else:
        d.polygon([(150, 24), (272, 254), (28, 254)], fill=color)
    im.save(path)
    return path


class OplCoverEnginePackageTests(unittest.TestCase):
    def test_shim_parity_and_spec_from_file_location(self) -> None:
        self.assertIs(cec.compose_episode_cover, oce.compose_episode_cover)
        self.assertIs(cec.COVER_EDITION, oce.COVER_EDITION)
        self.assertIs(cec.COVER_ENGINE_VERSION, oce.COVER_ENGINE_VERSION)
        self.assertTrue(callable(getattr(cec, "_verify_layout_bounds", None)))
        self.assertTrue(callable(getattr(cec, "_hex_rgb", None)))
        self.assertIs(cpe.embed_images, oce.embed_images)
        self.assertIs(cvc.evaluate_cover_mobile_critic, oce.evaluate_cover_mobile_critic)

        # Simulate external callers like bilibili_adapter loading compose_episode_cover.py by file path.
        shim_path = SCRIPTS_DIR / "compose_episode_cover.py"
        spec = importlib.util.spec_from_file_location("ext_loaded_cec_test", shim_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(Path(mod.__file__).resolve(), shim_path.resolve())
        self.assertEqual(mod.COVER_EDITION, oce.COVER_EDITION)
        self.assertTrue(callable(mod.compose_episode_cover))

    def test_cutout_selector_semantic_ranking_and_anatomical_guard(self) -> None:
        self.assertTrue(oce.anatomical_domain_conflict("前列腺增生 bph", "uterus ovary endometrial"))
        self.assertFalse(oce.anatomical_domain_conflict("甲状腺结节", "thyroid butterfly nodule"))
        self.assertTrue(oce.anatomical_domain_conflict("乳腺结节定期随访", "thyroid nodule neck 甲状腺 结节"))
        self.assertTrue(oce.anatomical_domain_conflict("II期结肠癌术后ctDNA", "neck_post_thyroidectomy thyroid"))
        self.assertFalse(oce.anatomical_domain_conflict("甲状腺结节和乳腺结节一起查", "thyroid nodule"))
        with tempfile.TemporaryDirectory() as td:
            p1 = _make_cutout(Path(td) / "a.png", (180, 60, 60, 255), variant=0)
            p2 = _make_cutout(Path(td) / "b.png", (40, 120, 160, 255), variant=1)
            p3 = _make_cutout(Path(td) / "c.png", (90, 140, 60, 255), variant=0)
            records = [
                {"asset_id": "uterus_ovary_papercut_v1", "path": p1, "hay": "uterus ovary pelvic 子宫 卵巢", "is_generic_template": False},
                {"asset_id": "prostate_bladder_hero_v1", "path": p2, "hay": "prostate bladder urology 前列腺 膀胱", "is_generic_template": False},
                {"asset_id": "thyroid_nodule_papercut_v1", "path": p3, "hay": "thyroid nodule neck 甲状腺 结节", "is_generic_template": False},
            ]
            res = oce.select_cutouts_from_records(
                records,
                series_id="urology_s01",
                episode_id="01_bph",
                xhs_title="前列腺增生夜尿多？",
            )
            self.assertEqual(res["asset_ids"][0], "prostate_bladder_hero_v1")
            self.assertNotIn("uterus_ovary_papercut_v1", res["asset_ids"])
            self.assertGreater(res["semantic_fit_0_1"], 0.0)

    def test_exclusive_hero_excluded_from_auto_rank_but_allowed_when_curated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_ex = _make_cutout(Path(td) / "ex.png", (190, 120, 60, 255), variant=0)
            p_reg = _make_cutout(Path(td) / "reg.png", (60, 120, 170, 255), variant=1)
            records = [
                {"asset_id": "ta_hero_financial_bubble_tulip_v1", "path": p_ex, "hay": "tulip bubble tax 郁金香 泡沫 税", "is_generic_template": False, "is_exclusive_hero": True},
                {"asset_id": "window_brick_arch_atomic", "path": p_reg, "hay": "window brick tax london 窗户 税 砖墙", "is_generic_template": False, "is_exclusive_hero": False},
            ]
            auto_res = oce.select_cutouts_from_records(records, series_id="city_s01", episode_id="05_window_tax", xhs_title="英国窗户税")
            self.assertNotIn("ta_hero_financial_bubble_tulip_v1", auto_res["asset_ids"])
            self.assertEqual(auto_res["asset_ids"][0], "window_brick_arch_atomic")
            cur_res = oce.select_cutouts_from_records(records, series_id="bubble_s01", episode_id="01_south_sea", xhs_title="南海泡沫", curated_asset_ids=["ta_hero_financial_bubble_tulip_v1"])
            self.assertEqual(cur_res["asset_ids"][0], "ta_hero_financial_bubble_tulip_v1")

    def test_ontology_dental_goiter_sleep_and_quackery_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p_tooth = _make_cutout(td_p / "tooth.png", (235, 228, 210, 255), variant=0)
            p_plaque = _make_cutout(td_p / "plaque.png", (180, 52, 48, 255), variant=1)
            p_thyroid = _make_cutout(td_p / "thyroid.png", (180, 120, 80, 255), variant=0)
            p_humid = _make_cutout(td_p / "humid.png", (90, 150, 190, 255), variant=1)
            p_pill = _make_cutout(td_p / "pill.png", (210, 160, 70, 255), variant=0)
            p_tea = _make_cutout(td_p / "tea.png", (110, 82, 56, 255), variant=1)
            p_fraud = _make_cutout(td_p / "fraud.png", (62, 134, 96, 255), variant=0)
            records = [
                {"asset_id": "tooth_healthy_papercut_v1", "path": p_tooth, "hay": "tooth enamel healthy dental 牙釉质 牙龈", "is_generic_template": False},
                {"asset_id": "artery_plaque_papercut_v1", "path": p_plaque, "hay": "artery plaque lipid 血管 斑块", "is_generic_template": False},
                {"asset_id": "thyroid_nodule_papercut_v1", "path": p_thyroid, "hay": "thyroid nodule neck 甲状腺 结节", "is_generic_template": False},
                {"asset_id": "household_humidifier_papercut_v1", "path": p_humid, "hay": "humidifier droplet airway 加湿器 气道", "is_generic_template": False},
                {"asset_id": "blister_pack_pill_papercut_v1", "path": p_pill, "hay": "blister pack pill 药板 药片", "is_generic_template": False},
                {"asset_id": "drmie_hero_cantonese_teahouse_v1", "path": p_tea, "hay": "cantonese teahouse 粤语 茶楼 点心", "is_generic_template": False},
                {"asset_id": "nmpa_fraud_gadget_shield_papercut_v1", "path": p_fraud, "hay": "nmpa fraud gadget shield 伪科学 磁疗 验真", "is_generic_template": False},
            ]
            r_dental = oce.select_cutouts_from_records(records, series_id="clinical_s01", episode_id="06_fluoride_dose", xhs_title="满城黄斑牙竟一颗不蛀")
            self.assertEqual(r_dental["asset_ids"][0], "tooth_healthy_papercut_v1")
            r_goiter = oce.select_cutouts_from_records(records, series_id="clinical_s01", episode_id="04_alpine_goiter_iodized_salt", xhs_title="深山大脖子村破案始末")
            self.assertEqual(r_goiter["asset_ids"][0], "thyroid_nodule_papercut_v1")
            r_sleep = oce.select_cutouts_from_records(records, series_id="cantonese_elder_care_s02", episode_id="05_sleeping_med_night_fall", xhs_title="【粤语科普】乱食助眠药半夜起身点解易跌倒")
            self.assertEqual(r_sleep["asset_ids"][0], "blister_pack_pill_papercut_v1")
            self.assertNotIn("drmie_hero_cantonese_teahouse_v1", r_sleep["asset_ids"])
            r_quack = oce.select_cutouts_from_records(records, series_id="quackery_s01", episode_id="01_blind_test_mesmer", xhs_title="富兰克林盲测拆穿磁疗")
            self.assertEqual(r_quack["asset_ids"][0], "nmpa_fraud_gadget_shield_papercut_v1")

    def test_compose_cover_16x9_modes_safe_zone_and_audit_batch(self) -> None:
        if cec.Image is None:
            self.skipTest("Pillow unavailable")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            c1 = _make_cutout(td_p / "c1.png", (190, 90, 60, 255), variant=0)
            c2 = _make_cutout(td_p / "c2.png", (40, 110, 150, 255), variant=1)
            outs: list[Path] = []
            for idx, st in enumerate(("archival", "cinematic", "contrast")):
                out_jpg = td_p / f"cov_{idx}_{st}.jpg"
                res = oce.compose_cover_16x9(
                    seed_key=f"demo_series:0{idx + 1}",
                    pill_text=f"专题 · 第 0{idx + 1} 集",
                    headline=["荷马为何写对失传头盔", "迈锡尼考古证据"],
                    subtitle="五百年前的野猪牙头盔如何穿过口述史留存",
                    signature_text="测试档案",
                    out_jpg=out_jpg,
                    cutout_paths=[c1, c2],
                    cover_style=st,
                    avoid_cover_paths=outs,
                    ep_num=idx + 1,
                )
                self.assertEqual(res["cover_dimensions"], [1920, 1080])
                self.assertTrue(res["safe_zone_clear"])
                self.assertTrue(out_jpg.is_file())
                outs.append(out_jpg)
            rep = oce.audit_cover_batch_quality(outs, min_median_dhash=8, include_embeddings=False)
            self.assertEqual(rep["count"], 3)
            self.assertEqual(rep["zeros"], 0)
            self.assertTrue(rep["ok"], rep)

    def test_curated_asset_ids_filters_rigs_generic_clones_and_organ_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p_rig = _make_cutout(td_p / "rig.png", (180, 60, 60, 255), variant=0)
            p_gen = _make_cutout(td_p / "gen.png", (160, 120, 60, 255), variant=1)
            p_breast = _make_cutout(td_p / "breast.png", (200, 100, 130, 255), variant=0)
            p_colon1 = _make_cutout(td_p / "colon1.png", (50, 130, 160, 255), variant=1)
            p_colon2 = _make_cutout(td_p / "colon2.png", (60, 160, 90, 255), variant=0)
            records = [
                {"asset_id": "bone_marrow_lineage_rig_v1", "path": p_rig, "hay": "bone marrow rig 骨髓", "is_generic_template": False},
                {"asset_id": "colon_cancer_clinical_followup_instrument_papercut_v2", "path": p_gen, "hay": "colon follow up 随访", "is_generic_template": True},
                {"asset_id": "breast_axillary_lymphedema_papercut_v2", "path": p_breast, "hay": "breast axillary 乳腺 腋窝", "is_generic_template": False},
                {"asset_id": "colon_polyp_resected_papercut_v2", "path": p_colon1, "hay": "colon ctdna mrd 结肠 肠癌 息肉", "is_generic_template": False},
                {"asset_id": "colon_stage2_mrd_papercut_v2", "path": p_colon2, "hay": "colon stage2 mrd 结肠 复发 肠癌", "is_generic_template": False},
            ]
            # 1. All curated items invalid (rig / generic template / cross-organ conflict) -> falls back to semantic ranker!
            res = oce.select_cutouts_from_records(
                records,
                series_id="pro_ctdna_mrd_adjuvant_trials",
                episode_id="01_dynamic_stage2_colon_rct",
                xhs_title="结肠癌ctDNA检测怎么选",
                curated_asset_ids=[
                    "bone_marrow_lineage_rig_v1",
                    "colon_cancer_clinical_followup_instrument_papercut_v2",
                    "breast_axillary_lymphedema_papercut_v2",
                ],
                anat_conflict_fn=lambda q, h: ("colon" in q or "结肠" in q) and ("breast" in h or "乳腺" in h),
            )
            self.assertEqual(res["mode"], "semantic_bm25_ontology")
            self.assertIn(res["asset_ids"][0], {"colon_polyp_resected_papercut_v2", "colon_stage2_mrd_papercut_v2"})
            self.assertNotIn("bone_marrow_lineage_rig_v1", res["asset_ids"])
            self.assertNotIn("colon_cancer_clinical_followup_instrument_papercut_v2", res["asset_ids"])
            self.assertNotIn("breast_axillary_lymphedema_papercut_v2", res["asset_ids"])

            # 2. Sibling avoid_asset_ids prefers unused valid curated item first.
            res2 = oce.select_cutouts_from_records(
                records,
                series_id="pro_ctdna_mrd_adjuvant_trials",
                episode_id="02_stage2",
                xhs_title="结肠癌随访分期",
                curated_asset_ids=["colon_polyp_resected_papercut_v2", "colon_stage2_mrd_papercut_v2"],
                avoid_asset_ids={"colon_polyp_resected_papercut_v2"},
            )
            self.assertEqual(res2["mode"], "curated")
            self.assertEqual(res2["asset_ids"], ["colon_stage2_mrd_papercut_v2"])

            # 3. When ALL curated items are in avoid_asset_ids, semantic ranker picks a fresh non-sibling match (>=4.0).
            res3 = oce.select_cutouts_from_records(
                records,
                series_id="pro_ctdna_mrd_adjuvant_trials",
                episode_id="03_stage2_colon_mrd",
                xhs_title="结肠癌复发监测",
                curated_asset_ids=["colon_polyp_resected_papercut_v2"],
                avoid_asset_ids={"colon_polyp_resected_papercut_v2"},
            )
            self.assertEqual(res3["mode"], "semantic_bm25_ontology")
            self.assertEqual(res3["asset_ids"][0], "colon_stage2_mrd_papercut_v2")

    def test_split_chinese_two_lines_no_midword_splits(self) -> None:
        l_sleep = oce.poster_4x3.split_chinese_two_lines_smart("乱食助眠药半夜易跌倒")
        self.assertEqual(len(l_sleep), 2)
        self.assertTrue("助眠药" in l_sleep[0] or "助眠药" in l_sleep[1], l_sleep)
        l_blind = oce.poster_4x3.split_chinese_two_lines_smart("富兰克林盲测拆穿磁疗")
        self.assertEqual(len(l_blind), 2)
        self.assertTrue("盲测" in l_blind[0] or "盲测" in l_blind[1], l_blind)


if __name__ == "__main__":
    unittest.main()
