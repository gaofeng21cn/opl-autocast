from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "runtime/workbench/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import anti_ppt_gate as apg  # noqa: E402
import autocast_v2_rebuilder as av2  # noqa: E402


class TestRebuilderBalancedHeading(unittest.TestCase):
    def test_extract_clean_short_phrase_preserves_parentheses(self) -> None:
        raw = "波兰语“Niemcy（德国）”源于古斯拉夫语“niemy（哑的、说不清话的）”"
        res = av2._extract_clean_short_phrase(raw, 16, "")
        self.assertFalse(apg._has_unbalanced_quotes(res), f"unbalanced result: {res!r}")
        self.assertNotEqual(res, "说不清话的）")

    def test_extract_clean_short_phrase_rejects_unbalanced_input(self) -> None:
        res = av2._extract_clean_short_phrase("说不清话的）", 16, "核心看点")
        self.assertEqual(res, "核心看点")

    def test_extract_narrative_stage_copy_drops_unbalanced_heading(self) -> None:
        raw = "波兰语“Niemcy（德国）”源于古斯拉夫语“niemy（哑的、说不清话的）”"
        heading, _mv, _ml = av2.extract_narrative_stage_copy(
            "说不清话的）",
            raw,
            set(),
            fallback_title="邻国外号人类学",
        )
        self.assertFalse(apg._has_unbalanced_quotes(heading), f"unbalanced heading: {heading!r}")
        self.assertNotEqual(heading, "说不清话的）")

    def test_jieba_prefix_slice_does_not_leave_dangling_open_paren(self) -> None:
        long_clause = "古斯拉夫边境商旅称呼邻国居民（哑的、说不清话的外邦人）"
        res = av2._extract_clean_short_phrase(long_clause, 16, "核心看点")
        self.assertFalse(apg._has_unbalanced_quotes(res), f"unbalanced sliced heading: {res!r}")

    def test_pick_complete_scroll_subtitle_rejects_unbalanced_candidate(self) -> None:
        res = av2._pick_complete_scroll_subtitle("说不清话的）。邻国居民的古称由来。", "邻国居民的古称由来")
        self.assertFalse(apg._has_unbalanced_quotes(res), f"unbalanced scroll subtitle: {res!r}")
        self.assertNotEqual(res, "说不清话的）")

    def test_extract_heading_from_sources_rejects_unbalanced_prop_fallback(self) -> None:
        res = av2._extract_heading_from_sources(
            title_sources=[],
            cue_sources=[],
            prop_fallbacks=["说不清话的）", "古斯拉夫词源对照碑"],
            ep_title="邻国外号人类学",
            ep_slug="02_niemcy",
            is_pure_en=False,
            used_headings=set(),
        )
        self.assertFalse(apg._has_unbalanced_quotes(res), f"unbalanced extracted heading: {res!r}")
        self.assertEqual(res, "古斯拉夫词源对照碑")

    def test_extract_heading_from_sources_rejects_unbalanced_comma_split(self) -> None:
        res = av2._extract_heading_from_sources(
            title_sources=["前缀说明（未闭合"],
            cue_sources=[],
            prop_fallbacks=["完整标题兜底方案"],
            ep_title="完整标题兜底方案",
            ep_slug="02_niemcy",
            is_pure_en=False,
            used_headings=set(),
        )
        self.assertFalse(apg._has_unbalanced_quotes(res), f"unbalanced extracted heading: {res!r}")
        self.assertEqual(res, "完整标题兜底方案")

    def test_strip_unbalanced_delimiters_preserves_paired_and_apostrophes(self) -> None:
        self.assertEqual(av2._strip_unbalanced_delimiters("说不清话的）"), "说不清话的")
        self.assertEqual(av2._strip_unbalanced_delimiters("（未闭合的词源（德国）"), "未闭合的词源（德国）")
        self.assertEqual(av2._strip_unbalanced_delimiters("don't break (paired)"), "don't break (paired)")
        self.assertFalse(apg._has_unbalanced_quotes(av2._strip_unbalanced_delimiters('“半边引号(说明')))


if __name__ == "__main__":
    unittest.main()
