#!/usr/bin/env python3
"""Regression tests for declarative series fallback, annotated brand honorifics, and >42-CJK clause auto-healing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chinese_prosody_lexicon as cpl  # noqa: E402
import narration_text_guard as ntg  # noqa: E402
import render_narration as rn  # noqa: E402
import workbench_config as wcfg  # noqa: E402


class TestDeclarativeSeriesAndBrandGuard(unittest.TestCase):
    def test_declarative_series_fallback_in_workbench_config(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_wcfg_test_") as td:
            root = Path(td)
            (root / "profiles" / "authors").mkdir(parents=True)
            author_p = root / "profiles" / "authors" / "default_host.yaml"
            author_p.write_text(
                "schema: medical_video_author_profile/v1\n"
                "profile_id: default_host\n"
                "display_name: Host\n",
                encoding="utf-8",
            )
            (root / "workbench.yaml").write_text(
                "schema: medical_video_workbench/v2\n"
                "active_profiles:\n"
                "  author: profiles/authors/default_host.yaml\n"
                "series:\n"
                "  registered_s01:\n"
                "    production_root: productions/registered_s01\n",
                encoding="utf-8",
            )
            paths = wcfg.series_paths("declarative_unlisted_s02", root=root)
            self.assertEqual(paths["production_root"], root / "productions" / "declarative_unlisted_s02")
            self.assertEqual(paths["content_root"], root / "content" / "declarative_unlisted_s02")

            prof_path, prof_doc = wcfg.load_author_profile(series_id="declarative_unlisted_s02", root=root)
            self.assertEqual(prof_path, author_p)
            self.assertEqual(prof_doc["profile_id"], "default_host")

    def test_annotated_mixed_cjk_ascii_brand_term_passes_text_guard_and_prepare_model_text(self) -> None:
        prev = os.environ.get("OPL_BRAND_RULES_JSON")
        os.environ["OPL_BRAND_RULES_JSON"] = json.dumps(
            {"brand_terms": ["Dr.云Pro", "Dr.云"]},
            ensure_ascii=False,
        )
        try:
            beats = [
                {
                    "id": "B01",
                    "text": "大家好，我是Dr.云Pro，今天结合指南拆解围术期管理。",
                    "tts_text": "大家好，我是Dr.<云|YUN2>Pro，今天结合指南拆解围术期管理。",
                },
                {
                    "id": "B02",
                    "text": "如果在家自测遇到波动，记住Dr.云讲过的两条安全红线。",
                    "tts_text": "如果在家自测遇到波动，记住Dr.<云|YUN2>讲过的两条安全红线。",
                },
            ]
            rep = ntg.validate_narration_beats(beats, normalize=False, language="zh")
            self.assertEqual(rep["errors"], [], f"Unexpected guard errors: {rep['errors']}")

            model_txt = rn.prepare_model_text(beats[0]["tts_text"], "breeze_tts_2", lang="zh")
            self.assertIn("Dr.云Pro", model_txt)

            # True unannotated foreign ASCII outside brand terms must still be caught fail-closed
            bad_beats = [
                {
                    "id": "B03",
                    "text": "大家好，我是Dr.云Pro，先查一下CRP指标。",
                    "tts_text": "大家好，我是Dr.<云|YUN2>Pro，先查一下CRP指标。",
                }
            ]
            bad_rep = ntg.validate_narration_beats(bad_beats, normalize=False, language="zh")
            codes = [e["code"] for e in bad_rep["errors"]]
            self.assertIn("unannotated_ascii_or_digit_no_norm", codes)
            ascii_flagged = bad_rep["errors"][0].get("ascii") or []
            self.assertEqual(ascii_flagged, ["CRP"])
        finally:
            if prev is None:
                os.environ.pop("OPL_BRAND_RULES_JSON", None)
            else:
                os.environ["OPL_BRAND_RULES_JSON"] = prev

    def test_overlong_42_cjk_dunhao_enumeration_auto_splits_without_chopping_normal_prose(self) -> None:
        # Normal <=42 CJK sentence stays completely untouched when insert_commas=False
        normal_36 = "在临床门诊评估里很多患者一看到化验单上出现轻微箭头就会立刻担心是不是器官出了严重问题。"
        self.assertLessEqual(cpl.cjk_count(normal_36), 42)
        self.assertEqual(cpl.heal_zh_spoken_text(normal_36, insert_commas=False), normal_36)

        # >42 CJK enumeration with `、` pause marks auto-splits cleanly below the 42-char hard ceiling
        overlong_50 = (
            "围术期评估需要依次核对空腹血糖、糖化血红蛋白、电解质平衡、肝肾功能储备、凝血酶原时间以及心肺耐受指标才能安全推进手术。"
        )
        self.assertGreater(cpl.cjk_count(overlong_50), 42)
        doc = {
            "language": "zh",
            "beats": [{"id": "B01", "text": overlong_50, "tts_text": overlong_50}],
        }
        polished, stats = cpl.polish_narration_doc(doc)
        self.assertGreaterEqual(stats["healed_text_units"], 1)
        rep = ntg.validate_narration_beats(polished["beats"], normalize=False, language="zh")
        err_codes = [e["code"] for e in rep["errors"]]
        self.assertNotIn("extreme_overlong_clause", err_codes, f"Guard report: {rep['errors']}")
        self.assertNotIn("mid_word_comma_split", err_codes, f"Guard report: {rep['errors']}")

    def test_forbidden_account_handle_blocked_across_single_and_multisegment_narration(self) -> None:
        import brand_rules as br

        prev = os.environ.get("OPL_BRAND_RULES_JSON")
        os.environ["OPL_BRAND_RULES_JSON"] = json.dumps(
            {
                "brand_terms": ["Dr.云"],
                "forbidden_aliases": [
                    {
                        "pattern": r"(?i)(?:Dr\.?|Doctor|刀客特)\s*(?:云|<云\|[^<>|]+>)\s*Pro(?![A-Za-z])",
                        "canonical": "Dr.云",
                        "code": "forbidden_account_handle_in_narration",
                        "message": "Dr.云Pro 为账号名称，口播与字幕人设统一使用“Dr.云”",
                    }
                ],
                "tts_pronunciations": [
                    {
                        "pattern": r"(?i)(?<![A-Za-z])Dr\.\s*云(?!\||\s*Pro(?![A-Za-z]))",
                        "replacement": "云医生",
                        "languages": ["yue", "cantonese", "zh-yue"],
                    },
                    {
                        "pattern": r"(?i)(?<![A-Za-z])Dr\.\s*云(?!\||\s*Pro(?![A-Za-z]))",
                        "replacement": "<Dr.|D AA1 K T ER0> <云|YUN2>",
                        "exclude_languages": ["yue", "cantonese", "zh-yue"],
                    },
                ],
            },
            ensure_ascii=False,
        )
        try:
            good_beats = [
                {
                    "id": "B01",
                    "text": "大家好，我是Dr.云，今天结合最新循证指南拆解围术期管理。",
                    "tts_text": "大家好，我是Dr.云，今天结合最新循证指南拆解围术期管理。",
                }
            ]
            ok_rep = ntg.validate_narration_beats(good_beats, normalize=False, language="zh")
            self.assertEqual(ok_rep["errors"], [])
            self.assertEqual(rn.prepare_model_text("我是Dr.云，你好", "breeze_tts_2", lang="zh"), "我是Dr.云，你好")
            self.assertIn("云医生", rn.prepare_model_text("我是Dr.云", "breeze_tts_2", lang="yue"))

            self.assertEqual(br.apply_tts_brand_pronunciations("我是Dr.云Pro", lang="zh"), "我是Dr.云Pro")

            single_bad = ntg.validate_narration_beats(
                [{"id": "B01", "text": "欢迎来到Dr.云Pro临床笔记。", "tts_text": "欢迎来到Dr.云Pro临床笔记。"}],
                normalize=False,
                language="zh",
            )
            self.assertIn("forbidden_account_handle_in_narration", [e["code"] for e in single_bad["errors"]])

            multiseg_bad = ntg.validate_narration_beats(
                [
                    {
                        "id": "B02",
                        "segments": [
                            {
                                "id": "s1",
                                "lang": "en",
                                "text": "Welcome to Dr.云Pro clinical review.",
                                "tts_text": "Welcome to Dr.云Pro clinical review.",
                                "bilingual_cues": [
                                    {"text": "欢迎来到Dr.云Pro临床笔记", "subtext": "Welcome to Dr.云Pro clinical review."}
                                ],
                            }
                        ],
                    }
                ],
                normalize=False,
                language="zh-en",
            )
            self.assertIn("forbidden_account_handle_in_narration", [e["code"] for e in multiseg_bad["errors"]])
        finally:
            if prev is None:
                os.environ.pop("OPL_BRAND_RULES_JSON", None)
            else:
                os.environ["OPL_BRAND_RULES_JSON"] = prev



    def test_zero_config_builtin_dr_cjk_arpabet_yue_and_daokete_anti_regression(self) -> None:
        import brand_rules as br
        prev = os.environ.get("OPL_BRAND_RULES_JSON")
        os.environ["OPL_BRAND_RULES_JSON"] = json.dumps({"brand_terms": ["Dr.云"]}, ensure_ascii=False)
        try:
            br._cached_rules.cache_clear()
            # 1. Zero-config Mandarin: Dr.云 stays verbatim for Breeze TTS 2 two-turn anchor
            self.assertEqual(rn.prepare_model_text("大家好，我是Dr.云，你好", "breeze_tts_2", lang="zh"), "大家好，我是Dr.云，你好")
            # 2. Zero-config Cantonese: Dr.云 -> 云医生
            self.assertEqual(rn.prepare_model_text("大家好，我系Dr.云", "breeze_tts_2", lang="yue"), "大家好，我系云医生")
            # 3. Account handle Dr.云Pro stays untouched by Dr.云 rule
            self.assertEqual(br.apply_tts_brand_pronunciations("欢迎来到Dr.云Pro", lang="zh"), "欢迎来到Dr.云Pro")
            # 4. Built-in anti-regression blocks 刀客特云 in editorial text or tts_text
            bad_rep = ntg.validate_narration_beats(
                [{"id": "B01", "text": "大家好，我是刀客特云。", "tts_text": "大家好，我是刀客特<云|YUN2>。"}],
                normalize=False,
                language="zh",
            )
            self.assertIn("forbidden_cjk_dr_transliteration", [e["code"] for e in bad_rep["errors"]])
        finally:
            br._cached_rules.cache_clear()
            if prev is None:
                os.environ.pop("OPL_BRAND_RULES_JSON", None)
            else:
                os.environ["OPL_BRAND_RULES_JSON"] = prev


if __name__ == "__main__":
    unittest.main()
