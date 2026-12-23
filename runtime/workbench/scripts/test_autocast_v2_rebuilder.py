#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused unit tests for `autocast_v2_rebuilder.py` tag hygiene, badge polarity & prop semantics."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import autocast_v2_rebuilder as av2
import narration_text_guard as ntg


class TestAutocastV2Rebuilder(unittest.TestCase):
    def test_zh_lead_conjunction_preserves_word_boundaries(self) -> None:
        self.assertEqual(
            av2._validate_complete_zh_phrase("或者体检发现肌酐升高", 4, 13, strip_lead_conj=True, for_tag=True),
            "体检发现肌酐升高",
        )
        self.assertEqual(
            av2._validate_complete_zh_phrase("并发症风险升高", 4, 13, strip_lead_conj=True, for_tag=True),
            "并发症风险升高",
        )
        self.assertEqual(
            av2._validate_complete_zh_phrase("并非绝对如此", 4, 13, strip_lead_conj=True, for_tag=True),
            "并非绝对如此",
        )
        self.assertEqual(
            av2._validate_complete_zh_phrase("但是血压波动明显", 4, 13, strip_lead_conj=True, for_tag=True),
            "血压波动明显",
        )
        self.assertEqual(
            av2._validate_complete_zh_phrase("者体检发现肌酐升高", 4, 13, strip_lead_conj=True, for_tag=True),
            "",
        )

    def test_en_soft_wrapped_cue_not_leaked_and_no_substring_tag_duplication(self) -> None:
        self.assertEqual(av2._validate_complete_en_phrase("Sustained rapid", 8, 32), "")
        cues = [
            {
                "start": 0.0,
                "end": 3.0,
                "text": "什么时候才该果断出手？短期持续明显增大、穿刺提示高危不典型增生或恶性",
                "subtext": "Surgeons recommend excision when a clear trigger exists: sustained rapid",
            },
            {
                "start": 3.0,
                "end": 6.5,
                "text": "这时才考虑微创或手术切除",
                "subtext": "growth, biopsy showing atypical hyperplasia or malignancy.",
            },
        ]
        reconstructed = av2._reconstruct_shot_sentences(cues, 0.0, 6.5, is_pure_en=True, nar_clauses=[])
        self.assertFalse(any(r.strip().endswith("sustained rapid") for r in reconstructed))
        heading, tag_a, tag_b = av2.extract_shot_phrases(
            shot={"id": "S06", "start": 0.0, "end": 6.5},
            cues=cues,
            nar_clauses=[],
            beat_title="When to act on suspicious nodules",
            ep_title="Breast Nodules Guide",
            ep_slug="06_when_to_intervene_en",
            prop_a="breast_nodule_irregular_vertical_shadow_papercut_v21",
            prop_b="breast_birads_core_biopsy_pathology_ribbon_papercut_v21",
            is_pure_en=True,
            is_medical=True,
            used_headings=set(),
            used_tags=set(),
        )
        for t in (tag_a, tag_b):
            self.assertNotEqual(t.lower(), "sustained rapid")
            if t:
                self.assertFalse(av2._tags_substantially_overlap(t, heading, True), f"{t!r} overlaps heading {heading!r}")
        if tag_a and tag_b:
            self.assertFalse(av2._tags_substantially_overlap(tag_a, tag_b, True), f"{tag_a!r} overlaps {tag_b!r}")

    def test_split_world_torn_compare_badge_polarity(self) -> None:
        ts_hazard_en = av2._render_mechanism_ts(
            "drawSplitWorldTornCompare",
            ["breast_nodule_smooth_parallel_benign_capsule_papercut_v21", "breast_nodule_irregular_vertical_shadow_papercut_v21"],
            0,
            "Stable follow-up check",
            "Sustained rapid growth",
            False,
            "offstage",
        )
        self.assertIn('rightMode: "warn"', ts_hazard_en)
        self.assertNotIn('rightMode: "check"', ts_hazard_en)
        self.assertEqual(ntg.audit_platform_compliance_text(ts_hazard_en, surface="src/episodeshots.ts"), [])

        ts_hazard_zh = av2._render_mechanism_ts(
            "drawSplitWorldTornCompare",
            ["thyroid_followup_card_papercut_v2", "thyroid_biopsy_ribbon_papercut_v2"],
            0,
            "定期超声复查",
            "恶性增生高危信号",
            False,
            "left_walk_in",
        )
        self.assertIn('leftMode: "neutral"', ts_hazard_zh)
        self.assertIn('rightMode: "warn"', ts_hazard_zh)

        ts_contrast = av2._render_mechanism_ts(
            "drawSplitWorldTornCompare",
            ["hypertension_risk_card_papercut_v2", "hypertension_guide_card_papercut_v2"],
            0,
            "盲目停药风险",
            "规范随访达标",
            False,
            "left_walk_in",
        )
        self.assertIn('leftMode: "warn"', ts_contrast)
        self.assertIn('rightMode: "check"', ts_contrast)

        ts_neutral = av2._render_mechanism_ts(
            "drawSplitWorldTornCompare",
            ["ultrasound_shape_papercut_v2", "mammogram_calc_papercut_v2"],
            0,
            "超声形态特征",
            "钼靶钙化形态",
            False,
            "left_walk_in",
        )
        self.assertIn('leftMode: "neutral"', ts_neutral)
        self.assertIn('rightMode: "neutral"', ts_neutral)

        # Pure caution/warning keywords must NOT route to split-world torn compare
        mechs = av2.select_shot_mechanisms(
            [{"id": "S01", "start": 0.0, "end": 6.0, "title": "Warning caution 禁忌"}],
            [{"start": 0.0, "end": 6.0, "text": "肾病 hyperkalemia warning caution"}],
            True,
            "seed_test",
        )
        self.assertNotEqual(mechs[0], "drawSplitWorldTornCompare")

    def test_medical_series_aliases_and_stopword_filtering(self) -> None:
        expected_aliases = (
            "pro_thyroid_lab_traps_and_guidelines",
            "pro_pa_and_adrenal_macs_guidelines",
            "pro_perioperative_glp1_sglt2i",
            "pro_incretin_ckm_mash_rcts",
            "pro_crc_dmmr_neoadjuvant",
            "pro_ctdna_mrd_adjuvant_trials",
            "pro_gi_oncology_perioperative_rcts",
            "pro_clinical_ai_validation_leakage",
            "resistant_hypertension_papercut_theatre",
            "cantonese_elder_care_s01",
        )
        for sid in expected_aliases:
            self.assertIn(av2.normalize_medical_series_stem(sid), av2._EN_SERIES_STEM_ALIASES.values())

        toks = av2._tokenize_keywords("临床 指南 patient clinical papercut TSH 多巴胺")
        for sw in ("临床", "指南", "patient", "clinical", "papercut"):
            self.assertNotIn(sw, toks)
        self.assertIn("tsh", toks)
        self.assertIn("多巴", toks)

        if av2.MED_ASSETS_ROOT.is_dir():
            rows, *_ = av2.get_med_curated_catalog()
            for sid in expected_aliases:
                norm = av2.normalize_medical_series_stem(sid)
                matches = [
                    r["slug"]
                    for r in rows
                    if norm in (r.get("series_norms") or set()) or r.get("canonical_series_norm") == norm
                ]
                self.assertGreater(len(matches), 0, f"Expected direct catalog matches for {sid} -> {norm}")

    def test_per_shot_semantic_prop_selection_avoids_diet_mismatch(self) -> None:
        prop_pool = [
            "levothyroxine_morning_breakfast_meal_papercut_v2",
            "thyroid_tsh_hormone_pituitary_axis_papercut_v2",
            "endocrine_lab_report_triage_papercut_v2",
        ]
        icu_picked = av2.select_shot_props(
            prop_pool,
            "更何况重症患者常常正在泵入多巴胺或使用大剂量糖皮质激素，压低垂体 TSH 分泌",
            is_medical=True,
            usage_counts={},
            count=3,
        )
        self.assertNotEqual(icu_picked[0], "levothyroxine_morning_breakfast_meal_papercut_v2")
        self.assertEqual(icu_picked[0], "thyroid_tsh_hormone_pituitary_axis_papercut_v2")

        breakfast_picked = av2.select_shot_props(
            prop_pool,
            "morning levothyroxine taken fasting before breakfast meal milk coffee",
            is_medical=True,
            usage_counts={},
            count=3,
        )
        self.assertEqual(breakfast_picked[0], "levothyroxine_morning_breakfast_meal_papercut_v2")


if __name__ == "__main__":
    unittest.main()
