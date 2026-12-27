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


if __name__ == "__main__":
    unittest.main()
