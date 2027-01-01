#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression test suite for the 100% Verbatim Same-Language Subtitle Contract (`test_verbatim_subtitle_contract.py`)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chinese_prosody_lexicon as cpl
import narration_text_guard as ntg
import v3_stage_primitives as v3p
import zero_split_guard as zsg


class TestVerbatimSubtitleContract(unittest.TestCase):
    def test_mandarin_paraphrased_cues_blocked_and_healed_verbatim(self) -> None:
        doc = {
            "language": "zh",
            "beats": [
                {
                    "id": "B01",
                    "text": "无论你说日语还是法语，每秒传递的信息量其实都高度收敛在三十九比特左右。",
                    "tts_text": "无论你说日语还是法语，每秒传递的信息量其实都高度收敛在三十九比特左右。",
                    "cues": ["无论日语还是法语", "每秒信息量都在三十九比特"],
                }
            ],
        }
        rep = ntg.validate_narration_beats(doc["beats"], language="zh")
        codes = {e["code"] for e in rep["errors"]}
        self.assertIn("cues_not_verbatim_with_text", codes)

        healed, stats = cpl.polish_narration_doc(doc, preserve_spoken_text=True, enforce_verbatim=True)
        self.assertGreaterEqual(stats["healed_cue_lists"], 1)
        self.assertEqual(healed["beats"][0]["text"], doc["beats"][0]["text"])
        self.assertTrue(cpl.is_zh_cues_verbatim(healed["beats"][0]["text"], healed["beats"][0]["cues"]))
        rep2 = ntg.validate_narration_beats(healed["beats"], language="zh")
        self.assertEqual(rep2["errors"], [])

    def test_pure_en_and_polyglot_subtext_blocked_and_healed_word_for_word(self) -> None:
        spoken_en = (
            "Across seventeen languages studied by Coupé and colleagues, fast syllables carry less bits per syllable, "
            "while dense syllables slow down, converging near thirty-nine bits per second."
        )
        doc = {
            "language": "en",
            "beats": [
                {
                    "id": "B01",
                    "text": spoken_en,
                    "tts_text": spoken_en,
                    "segments": [
                        {
                            "id": "s1",
                            "lang": "en",
                            "text": spoken_en,
                            "tts_text": spoken_en,
                            "bilingual_cues": [
                                {"text": "在十七种语言里，快音节单音节信息少", "subtext": "Across 17 languages, fast syllables carry less info"},
                                {"text": "高密度音节放慢，最终收敛在每秒三十九比特", "subtext": "while dense ones slow down to 39 bps."},
                            ],
                        }
                    ],
                }
            ],
        }
        rep = ntg.validate_narration_beats(doc["beats"], language="en")
        codes = {e["code"] for e in rep["errors"]}
        self.assertIn("subtext_not_verbatim_with_text", codes)

        healed, _ = cpl.polish_narration_doc(doc, preserve_spoken_text=True, enforce_verbatim=True)
        bcs = healed["beats"][0]["segments"][0]["bilingual_cues"]
        self.assertTrue(cpl.is_latin_subtext_verbatim(spoken_en, [x["subtext"] for x in bcs]))
        for bc in bcs:
            self.assertLessEqual(cpl.display_char_units(bc["text"]), 36.0)
            self.assertLessEqual(cpl.display_char_units(bc["subtext"]), 54.0)
        rep2 = ntg.validate_narration_beats(healed["beats"], language="en")
        self.assertEqual(rep2["errors"], [])

    def test_compiled_delivery_compliance_blocks_non_verbatim_and_projection_preserves_timing(self) -> None:
        spoken_zh = "在克里特岛戈尔廷法典的石墙上，工匠像耕牛犁地一样往返刻写希腊字母。"
        spoken_el = "Ο νόμος της Γόρτυνας προστατεύει την ελευθερία και την περιουσία των πολιτών."
        nar_doc = {
            "language": "zh-el",
            "beats": [
                {
                    "id": "B01",
                    "text": f"{spoken_zh} {spoken_el}",
                    "tts_text": f"{spoken_zh} {spoken_el}",
                    "segments": [
                        {
                            "id": "s1",
                            "lang": "zh",
                            "text": spoken_zh,
                            "tts_text": spoken_zh,
                            "cues": ["戈尔廷法典石墙上", "工匠像耕牛一样刻字"],
                        },
                        {
                            "id": "s2",
                            "lang": "el",
                            "text": spoken_el,
                            "tts_text": spoken_el,
                            "caption_text": "戈尔廷法典保护公民的自由与财产",
                            "subtext": "Ο νόμος της Γόρτυνας προστατεύει τους πολίτες.",
                        },
                    ],
                }
            ],
        }
        nb_doc = {
            "duration": 14.25,
            "beats": [
                {
                    "id": "B01",
                    "start": 0.0,
                    "end": 14.25,
                    "segment_timings": [
                        {"sub_id": "s1", "lang": "zh", "start": 0.0, "end": 8.40},
                        {"sub_id": "s2", "lang": "el", "start": 8.54, "end": 14.25},
                    ],
                }
            ],
        }
        bad_cues = [
            {"start": 0.0, "end": 4.2, "text": "戈尔廷法典石墙上", "beat_id": "B01"},
            {"start": 4.2, "end": 8.4, "text": "工匠像耕牛一样刻字", "beat_id": "B01"},
            {
                "start": 8.54,
                "end": 14.25,
                "text": "戈尔廷法典保护公民的自由与财产",
                "subtext": "Ο νόμος της Γόρτυνας προστατεύει τους πολίτες.",
                "beat_id": "B01",
            },
        ]

        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "project"
            pub = Path(td) / "publish"
            (pdir / "preproduction").mkdir(parents=True)
            pub.mkdir(parents=True)
            (pdir / "preproduction/narration.json").write_text(json.dumps(nar_doc, ensure_ascii=False), encoding="utf-8")
            (pdir / "score.json").write_text(json.dumps({"duration": 14.25, "cues": bad_cues}, ensure_ascii=False), encoding="utf-8")
            (pub / "subtitles.srt").write_text(cpl.format_bilingual_srt(bad_cues), encoding="utf-8")

            comp_bad = ntg.audit_delivery_compliance(publish_dir=pub, project_dir=pdir)
            self.assertFalse(comp_bad["ok"])
            bad_codes = {v["code"] for v in comp_bad["violations"]}
            self.assertIn("compiled_zh_cues_not_verbatim", bad_codes)
            self.assertIn("compiled_foreign_subtext_not_verbatim", bad_codes)

            healed_nar, proj_cues = cpl.project_verbatim_cues_onto_timings(
                nar_doc, existing_cues=bad_cues, narration_beats_doc=nb_doc, total_duration=14.25
            )
            self.assertAlmostEqual(proj_cues[0]["start"], 0.0, places=3)
            self.assertAlmostEqual(proj_cues[-1]["end"], 14.25, places=3)
            srt_good = cpl.format_bilingual_srt(proj_cues)
            (pdir / "preproduction/narration.json").write_text(json.dumps(healed_nar, ensure_ascii=False), encoding="utf-8")
            (pdir / "score.json").write_text(json.dumps({"duration": 14.25, "cues": proj_cues}, ensure_ascii=False), encoding="utf-8")
            (pub / "subtitles.srt").write_text(srt_good, encoding="utf-8")

            comp_good = ntg.audit_delivery_compliance(publish_dir=pub, project_dir=pdir)
            self.assertTrue(comp_good["ok"], msg=str(comp_good["violations"]))
            z_rep = zsg.audit_srt_zero_split(srt_good, protected_terms=[])
            self.assertTrue(z_rep["ok"], msg=str(z_rep))

    def test_cantonese_and_compliance_exemptions_and_v3_normalize_segments(self) -> None:
        yue_doc = {
            "language": "yue",
            "beats": [
                {
                    "id": "B01",
                    "text": "阿婆朝早起身唔好急住落床，坐定半分钟先。",
                    "tts_text": "阿婆朝早起身唔好急住落床，坐定半分钟先。",
                    "cues": ["长者早晨起床不要急着下床", "先在床边坐稳半分钟"],
                }
            ],
        }
        self.assertEqual(ntg.validate_narration_beats(yue_doc["beats"], language="yue")["errors"], [])
        self.assertEqual(
            cpl.audit_timed_cues_and_srt_verbatim(
                yue_doc,
                cues=[{"start": 0.0, "end": 3.0, "text": "长者早晨起床不要急着下床，先在床边坐稳半分钟"}],
            ),
            [],
        )

        # V3 primitives must override condensed same-language subtitle_text with verbatim spoken_text
        segs = v3p._normalize_segments(
            {
                "language": "zh",
                "segments": [
                    {
                        "spoken_text": "痛风急性发作期千万不要盲目加用降尿酸药物",
                        "subtitle_text": "急性期别乱加降尿酸药",
                    }
                ],
            }
        )
        self.assertEqual(segs[0]["subtitle_text"], "痛风急性发作期千万不要盲目加用降尿酸药物")

    def test_editorial_language_micro_badge_v2_orphan_heal_and_diacritics(self) -> None:
        # 1. Closed-whitelist prefix stripping preserves ordinary words ending in 语/文 and internal quotes
        self.assertEqual(
            cpl.strip_inline_language_prefix("阿拉伯语：“海上统帅（amīr al-baḥr）率领舰队驶过海洋商路。”"),
            "海上统帅（amīr al-baḥr）率领舰队驶过海洋商路",
        )
        self.assertEqual(cpl.strip_inline_language_prefix("收官寄语：三十门语言同台交响"), "收官寄语：三十门语言同台交响")
        self.assertEqual(cpl.strip_inline_language_prefix("馆藏译文：泥板契约原件"), "馆藏译文：泥板契约原件")
        self.assertEqual(cpl.strip_inline_language_prefix("“茶”（chá）与“丝”（sī）"), "“茶”（chá）与“丝”（sī）")

        # 2. Pure-EN episodes suppress redundant badge on EN cues, while mixed episodes emit Museum Endonym Badge
        self.assertEqual(cpl.resolve_language_badge("en", "en"), "")
        self.assertEqual(cpl.resolve_language_badge("zh", "zh-ms"), "")
        self.assertEqual(cpl.resolve_language_badge("pt", "zh-ms"), "葡萄牙语 · Português")
        self.assertEqual(cpl.resolve_language_badge("ar", "zh-ar"), "阿拉伯语 · العربية")
        self.assertEqual(cpl.resolve_language_badge("my", "zh-ms"), "缅甸语 · မြန်မာ")

        # 3. Orphan 1-word language cue healing + authentic diacritic restoration + Hindi Romanization preservation
        mixed_doc = {
            "language": "zh-ms",
            "beats": [
                {
                    "id": "B04",
                    "text": "我连切葡萄牙语与印地语印证： O capitão levou pão e sabão nas caravelas pelos oceanos. समुद्री व्यापार से साबुन और तौलिया भारतीय बंदरगाहों तक पहुँचे।",
                    "tts_text": "我连切葡萄牙语与印地语印证： O capitão levou pão e sabão nas caravelas pelos oceanos. समुद्री व्यापार से साबुन और तौलिया भारतीय बंदरगाहों तक पहुँचे।",
                    "segments": [
                        {
                            "id": "s1",
                            "lang": "zh",
                            "text": "我连切葡萄牙语与印地语印证：",
                            "tts_text": "我连切葡萄牙语与印地语印证：",
                            "cues": ["我连切葡萄牙语与印地语印证"],
                        },
                        {
                            "id": "s2",
                            "lang": "pt",
                            "text": "O capitão levou pão e sabão nas caravelas pelos oceanos.",
                            "tts_text": "O capitão levou pão e sabão nas caravelas pelos oceanos.",
                            "caption_text": "葡萄牙语：“船长（capitão）乘帆船带着面包（pão）与肥皂（sabão）远渡重洋。”",
                            "subtext": "O capitao levou pao e sabao nas caravelas pelos oceanos.",
                            "bilingual_cues": [
                                {"text": "葡萄牙语", "subtext": "O capitao levou pao e sabao"},
                                {
                                    "text": "“船长（capitão）乘帆船带着面包（pão）与肥皂（sabão）远渡重洋。”",
                                    "subtext": "nas caravelas pelos oceanos.",
                                },
                            ],
                        },
                        {
                            "id": "s3",
                            "lang": "hi",
                            "text": "समुद्री व्यापार से साबुन और तौलिया भारतीय बंदरगाहों तक पहुँचे।",
                            "tts_text": "समुद्री व्यापार से साबुन और तौलिया भारतीय बंदरगाहों तक पहुँचे।",
                            "caption_text": "印地语：“海上贸易把肥皂（sābun）与毛巾（tauliyā）带到了印度诸港。”",
                            "subtext": "Samudri vyapar se sabun aur tauliya Bharatiya bandargahon tak pahunche.",
                            "bilingual_cues": [
                                {"text": "印地语", "subtext": "Samudri vyapar se sabun aur tauliya"},
                                {
                                    "text": "“海上贸易把肥皂（sābun）与毛巾（tauliyā）带到了印度诸港。”",
                                    "subtext": "Bharatiya bandargahon tak pahunche.",
                                },
                            ],
                        },
                    ],
                }
            ],
        }
        pre_guard = ntg.validate_narration_beats(mixed_doc["beats"], language="zh-ms")
        warn_codes = {w["code"] for w in pre_guard["warnings"]}
        self.assertIn("inline_language_prefix_in_caption", warn_codes)

        healed_doc, proj_cues = cpl.project_verbatim_cues_onto_timings(mixed_doc, total_duration=15.0)
        pt_seg = healed_doc["beats"][0]["segments"][1]
        hi_seg = healed_doc["beats"][0]["segments"][2]
        self.assertEqual(pt_seg["lang_badge"], "葡萄牙语 · Português")
        self.assertFalse(pt_seg["caption_text"].startswith("葡萄牙语"))
        self.assertFalse(pt_seg["caption_text"].startswith("“"))
        self.assertTrue(all(bc["text"] != "葡萄牙语" for bc in pt_seg["bilingual_cues"]))
        self.assertIn("capitão", " ".join(bc["subtext"] for bc in pt_seg["bilingual_cues"]))
        self.assertIn("pão", " ".join(bc["subtext"] for bc in pt_seg["bilingual_cues"]))

        self.assertEqual(hi_seg["lang_badge"], "印地语 · हिन्दी")
        self.assertTrue(all(bc["text"] != "印地语" for bc in hi_seg["bilingual_cues"]))
        self.assertIn("Samudri vyapar", " ".join(bc["subtext"] for bc in hi_seg["bilingual_cues"]))

        post_guard = ntg.validate_narration_beats(healed_doc["beats"], language="zh-ms")
        self.assertNotIn("inline_language_prefix_in_caption", {w["code"] for w in post_guard["warnings"]})

        zh_cues = [c for c in proj_cues if not c.get("subtext")]
        pt_cues = [c for c in proj_cues if c.get("lang") == "pt"]
        hi_cues = [c for c in proj_cues if c.get("lang") == "hi"]
        self.assertTrue(all("langBadge" not in c for c in zh_cues))
        self.assertTrue(all(c.get("langBadge") == "葡萄牙语 · Português" for c in pt_cues))
        self.assertTrue(all(c.get("langBadge") == "印地语 · हिन्दी" for c in hi_cues))

    def test_flattened_polyglot_narration_accepts_exact_bilingual_srt_and_blocks_drift(self) -> None:
        nar_doc = {
            "language": "zh",
            "beats": [
                {
                    "id": "B01",
                    "text": (
                        "他在门楣挂出俏皮招牌吆喝道："
                        " Bouillon restaurant, venez restaurer votre estomac. "
                        "这碗热汤就叫恢复汤。"
                    ),
                }
            ],
        }
        exact_srt = (
            "1\n00:00:00,000 --> 00:00:02,000\n他在门楣挂出俏皮招牌吆喝道\n\n"
            "2\n00:00:02,000 --> 00:00:05,000\n滋补元气清汤，快来修复您的脾胃。\n"
            "Bouillon restaurant, venez restaurer votre estomac.\n\n"
            "3\n00:00:05,000 --> 00:00:07,000\n这碗热汤就叫恢复汤\n"
        )
        self.assertEqual(cpl.audit_timed_cues_and_srt_verbatim(nar_doc, cues=None, srt_text=exact_srt), [])

        dropped_zh_srt = exact_srt.replace("他在门楣挂出俏皮招牌吆喝道", "他在门楣挂出招牌吆喝道")
        errs_zh = cpl.audit_timed_cues_and_srt_verbatim(nar_doc, cues=None, srt_text=dropped_zh_srt)
        self.assertEqual({e["code"] for e in errs_zh}, {"compiled_zh_cues_not_verbatim"})

        dropped_fr_srt = exact_srt.replace("venez restaurer votre estomac.", "venez restaurer.")
        errs_fr = cpl.audit_timed_cues_and_srt_verbatim(nar_doc, cues=None, srt_text=dropped_fr_srt)
        self.assertEqual({e["code"] for e in errs_fr}, {"compiled_zh_cues_not_verbatim"})

    def test_overlong_parenthetical_splits_verbatim_while_short_paren_stays_intact(self) -> None:
        b12 = (
            "偏偏骨化醇阳光维生素在日常天然食物里少得可怜，除了深海肥鱼、蛋黄和日晒干香菇里有一点点，"
            "普通蔬菜肉类几乎不含它；要是身体里缺了骨化醇阳光维生素这位搬运队长，你喝再多牛奶、吃再多豆腐，"
            "肠道吸收钙的效率都高不起来（顺便再念叨一句，白花花的浓猪骨头汤里飘的全是脂肪和嘌呤，游离钙还没自来水多呢）！"
        )
        cues = cpl.split_zh_cues_word_safe(b12, max_units=20.8)
        self.assertTrue(cues)
        self.assertLessEqual(max(cpl.display_char_units(c) for c in cues), 20.8)
        self.assertTrue(cpl.is_zh_cues_verbatim(b12, cues))
        self.assertEqual(cpl.detect_cross_cue_word_splits(cues), [])
        self.assertFalse(any(c in ("！", "。", "？") for c in cues))

        standalone = "（顺便再念叨一句，白花花的浓猪骨头汤里飘的全是脂肪和嘌呤，游离钙还没自来水多呢）"
        s_cues = cpl.split_zh_cues_word_safe(standalone, max_units=20.8)
        self.assertGreaterEqual(len(s_cues), 2)
        self.assertLessEqual(max(cpl.display_char_units(c) for c in s_cues), 20.8)
        self.assertTrue(cpl.is_zh_cues_verbatim(standalone, s_cues))

        short_line = "公元前（约两百年前）的记载很短"
        self.assertEqual(cpl.split_zh_cues_word_safe(short_line, max_units=20.8), [short_line])

    def test_split_avoids_orphan_language_name_cue(self) -> None:
        line = "西班牙语依然原汁原味保留着开头那个鼻音字母"
        cues = cpl.split_zh_cues_word_safe(line, max_units=20.4)
        self.assertGreaterEqual(len(cues), 2)
        self.assertFalse(any(c.rstrip("：:") in cpl.KNOWN_INLINE_LANG_ORPHAN_SET for c in cues), msg=str(cues))
        nar_doc = {"language": "zh-mul", "beats": [{"id": "B01", "text": line, "tts_text": line}]}
        errs = cpl.audit_subtitle_typography_v2(nar_doc, cues=[{"text": c, "subtext": ""} for c in cues])
        self.assertEqual(errs, [], msg=str(errs))

    def test_yue_clause_index_excludes_spoken_cantonese_and_colloquial_leaks(self) -> None:
        import autocast_v2_rebuilder as av2

        nar_doc = {
            "language": "yue",
            "beats": [
                {
                    "id": "B03",
                    "title": "控释片靠外膜激光微孔匀速放药，掰开瞬间倾泻",
                    "text": "咁点解控释片更加唔掰得呢？因为佢外层包住一层特殊保护膜，咩医生提过千祈唔好掰。",
                    "tts_text": "咁点解控释片更加唔掰得呢？因为佢外层包住一层特殊保护膜，咩医生提过千祈唔好掰。",
                    "cues_spec": [
                        {"text": "那控释片为何不能掰？"},
                        {"text": "它外层有特殊半透膜"},
                        {"text": "很多长辈都会问咩医生骨头摔断后"},
                    ],
                }
            ],
        }
        clauses = av2._build_narration_clause_index(nar_doc, is_pure_en=False)
        joined = " ".join(sent for sent, _nk in clauses)
        self.assertIn("那控释片为何不能掰", joined)
        self.assertIn("它外层有特殊半透膜", joined)
        self.assertNotIn("佢", joined)
        self.assertNotIn("咩医生", joined)
        for sent, _nk in clauses:
            self.assertFalse(ntg.YUE_WRITTEN_BAN_RE.search(sent), msg=f"colloquial leak: {sent}")


if __name__ == "__main__":
    unittest.main()
