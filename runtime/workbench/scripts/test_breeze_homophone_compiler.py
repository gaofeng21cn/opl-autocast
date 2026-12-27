#!/usr/bin/env python3
"""Unit tests for Breeze TTS 2 deterministic homophone, brand & legacy-annotation compiler."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import breeze_homophone_compiler as bhc


class TestBreezeHomophoneCompiler(unittest.TestCase):
    def test_lexicon_exact_mandarin_tones(self) -> None:
        mismatches = bhc.verify_homophone_lexicon_tones()
        self.assertEqual(mismatches, [], f"Tone mismatches found: {mismatches}")

    def test_medical_and_humanities_compilation_no_braces(self) -> None:
        cases = [
            ("患者术后出现粘连与便秘，甚至咯血和尿潴留。", ["沾连", "变闭", "卡血", "尿珠留"]),
            ("检查颈椎和椎间盘，避免非甾体药物加重脑萎缩。", ["景追", "追间盘", "非灾体", "脑伟缩"]),
            ("龟兹、吐蕃、大宛、会稽、番禺与高句丽。", ["秋词", "土波", "大渊", "快机", "潘鱼", "高勾离"]),
            ("面对黏着语，不能忽略朝鲜古籍中的秘色瓷与传拓。", ["面对，年灼语", "朝显", "必色瓷", "船踏"]),
        ]
        for src, expected_subs in cases:
            res = bhc.compile_for_breeze(src, lang="zh")
            self.assertEqual(res["display_text"], src)
            self.assertNotIn("{", res["tts_text"])
            self.assertNotIn("}", res["tts_text"])
            self.assertNotIn("<", res["tts_text"])
            for sub in expected_subs:
                self.assertIn(sub, res["tts_text"])

    def test_legacy_voxcpm_annotation_unwrapping(self) -> None:
        legacy = "大家好，我是<Dr.|D AA1 K T ER0> <咩|MIE1>，聊聊<粘连|ZHAN1 LIAN2>和{D AA1 K T ER0} {mie1}。"
        res = bhc.compile_for_breeze(legacy, lang="zh")
        self.assertIn("Dr.咩", res["tts_text"])
        self.assertIn("沾连", res["tts_text"])
        self.assertNotIn("{", res["tts_text"])
        self.assertNotIn("}", res["tts_text"])
        self.assertNotIn("<", res["tts_text"])
        self.assertTrue(res["has_brand_dr_mie"])

    def test_cantonese_brand_rule(self) -> None:
        res = bhc.compile_for_breeze("大家好，我是Dr.咩，今日讲饮早茶。", lang="yue")
        self.assertIn("咩医生", res["tts_text"])
        self.assertNotIn("Dr.咩", res["tts_text"])
        self.assertFalse(res["has_brand_dr_mie"])

    def test_split_clause_before_brand(self) -> None:
        parts = bhc.split_clause_before_brand("今天请：Dr.咩讲讲。")
        self.assertEqual(parts, ["今天请。", "Dr.咩讲讲。"])

    def test_taiwan_divergence_and_manual_annotation_fallback(self) -> None:
        cases = [
            ("酵母发酵后角色与主角都变了，补给和给予也很关键。", ["发叫", "决色", "主决", "补几", "几予"]),
            ("甲壳、星宿、血泊、契丹与殷红的记载。", ["甲窍", "星秀", "血坡", "气丹", "烟红", "记宰"]),
            ("幽门螺杆菌和乳酸杆菌的潜在症结。", ["幽门螺敢军", "乳酸敢军", "争结"]),
        ]
        for src, expected in cases:
            res = bhc.compile_for_breeze(src, lang="zh")
            for sub in expected:
                self.assertIn(sub, res["tts_text"], f"{src} -> {res['tts_text']}")
        # Manual out-of-lexicon `<word|PINYIN>` fallback must NOT silently drop the human tone fix!
        dyn = bhc.compile_for_breeze("他去<单|SHAN4>县出差。", lang="zh")
        self.assertIn("善县", dyn["tts_text"])
        self.assertNotIn("<", dyn["tts_text"])

    def test_english_punctuation_preserved(self) -> None:
        res = bhc.compile_for_breeze("Welcome back — it’s Dr. Mie’s lab.", lang="en")
        self.assertEqual(res["tts_text"], "Welcome back, it's Dr. Mie's lab.")


if __name__ == "__main__":
    unittest.main()
