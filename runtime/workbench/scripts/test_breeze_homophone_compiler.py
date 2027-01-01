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

    def test_pinyin_fallback_map_verified(self) -> None:
        self.assertEqual(bhc.verify_pinyin_fallback_map(), [])

    def test_ssot_auto_polyphones_compile_without_silent_drop(self) -> None:
        import chinese_prosody_lexicon as cpl

        for phrase, (py_up, _tc, auto_flag, _note) in cpl.POLYPHONE_LEXICON.items():
            if not auto_flag:
                continue
            res = bhc.compile_for_breeze(f"请检查<{phrase}|{py_up}>是否正常。", lang="zh")
            self.assertEqual(
                res["uncompiled_annotations"],
                [],
                f"Silent drop for <{phrase}|{py_up}>: {res}",
            )
            self.assertNotIn("<", res["tts_text"])

    def test_cross_boundary_zero_false_positives(self) -> None:
        cases = [
            "看着手机屏幕越怕睡",
            "整天盯着手机曲线",
            "捧着手机刷短视频",
            "顺着手指腱鞘蹿成",
            "血液会顺着重力哗啦",
            "抬着重达三十二公斤",
            "封存着重达一吨的",
            "顶着重感冒上班",
            "顺着陆上丝绸之路",
            "凌驾群星宿命之上",
            "提供给患者清晰的方案",
            "身高体重头围同屏看",
            "按体重算毫升",
            "强调药物安全性",
            "带有神秘色彩的传说",
            "适合户外行走锻炼",
        ]
        for s in cases:
            res = bhc.compile_for_breeze(s, lang="zh")
            self.assertEqual(res["tts_text"], s, f"Unexpected rewrite: {s} -> {res['tts_text']}")

    def test_context_rules_and_verified_overrides(self) -> None:
        cases = [
            ("胸外科想比这一年长没长，实心成分", "掌没掌"),
            ("超声点名看它长没长大就很稳妥", "掌没掌大"),
            ("黑硬发逼成了长不长的细软汗毛", "掌不长"),
            ("半年后复查肺结节到底长不长", "掌不掌"),
            ("没有阻挡越长越长往下掉", "越掌越长"),
            ("报告上的字越长越吓人", "越长越吓人"),
            ("确认没长东西后调稳方案", "没掌东西"),
            ("每天不管干不干先挤一支", "甘不甘"),
            ("重点看头皮底色干不干净", "甘不甘净"),
            ("检验木笼到底结不结实", "接不接实"),
            ("系统并排调去年薄层原片", "掉去年薄层原片"),
            ("高烧伴随寒颤和房颤要警惕", "寒站和房颤"),
            ("使用蒙脱石散止泻", "蒙脱石伞"),
            ("哮喘患者换季注意保暖", "哮喘患者"),
            ("各地检测水平参差不齐", "参差不齐"),
            ("调出好味道需要火候", "调出好味道"),
        ]
        for src, expected_sub in cases:
            res = bhc.compile_for_breeze(src, lang="zh")
            self.assertIn(expected_sub, res["tts_text"], f"{src} -> {res['tts_text']}")

    def test_english_punctuation_preserved(self) -> None:
        res = bhc.compile_for_breeze("Welcome back — it’s Dr. Mie’s lab.", lang="en")
        self.assertEqual(res["tts_text"], "Welcome back, it's Dr. Mie's lab.")

    def test_bidirectional_neutral_tone_and_explicit_overrides(self) -> None:
        cases = [
            ("很多人<觉得|JUE2 DE2>没事", "很多人觉得没事"),
            ("确诊<子宫腺肌症|ZI3 GONG1 XIAN4 JI1 ZHENG4>后", "确诊子宫腺肌症后"),
            ("细软汗毛<长不长|ZHANG3 BU4 CHANG2>", "细软汗毛掌不长"),
            ("注射<低分子肝素|DI1 FEN1 ZI3 GAN1 SU4>抗凝", "注射低分子肝素抗凝"),
        ]
        for src, expected in cases:
            res = bhc.compile_for_breeze(src, lang="zh")
            self.assertEqual(res["tts_text"], expected, f"{src} -> {res['tts_text']}")
            self.assertEqual(res["uncompiled_annotations"], [])


if __name__ == "__main__":
    unittest.main()
