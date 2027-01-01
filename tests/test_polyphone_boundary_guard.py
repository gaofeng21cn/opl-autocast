#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for cross-word-boundary polyphone annotation guards."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chinese_prosody_lexicon as cpl


class TestPolyphoneBoundaryGuard(unittest.TestCase):
    def test_cross_boundary_false_positives_are_never_annotated_or_flagged(self) -> None:
        cases = [
            "顺着重力哗啦就流出来了",
            "哈里森抬着重达三十二公斤的航海钟一号",
            "里面封存着重达一吨的死海周边特产",
            "扛着重物爬楼梯",
            "顶着重压前行",
            "背着重的箱子",
            "一手举着手机",
            "看着手机屏幕",
            "盯着手机曲线",
            "捧着手机平板",
            "推着手推车废纸钞",
            "顺着陆上丝绸之路",
            "必然是凌驾群星宿命之上",
            "在严重影响睡觉和出门",
            "让家人参与而不是替老人包办",
            "胆固醇降到普通人参考线",
        ]
        for text in cases:
            with self.subTest(text=text):
                out, count = cpl.annotate_unambiguous_polyphones(text)
                self.assertEqual(out, text)
                self.assertEqual(count, 0)
                hits = cpl.find_unannotated_high_risk_polyphones(text)
                self.assertEqual(hits, [])

    def test_strip_cleans_corrupted_tags_and_preserves_valid_tags(self) -> None:
        corrupted = [
            ("顺<着重|ZHUO2 ZHONG4>力哗啦", "顺着重力哗啦", 1),
            ("举<着手|ZHUO2 SHOU3>机看屏幕", "举着手机看屏幕", 1),
            ("顺<着陆|ZHUO2 LU4>上丝绸之路", "顺着陆上丝绸之路", 1),
            ("严<重影|CHONG2 YING3>响睡觉", "严重影响睡觉", 1),
            ("家<人参|REN2 SHEN1>与而不是替老人", "家人参与而不是替老人", 1),
            ("群<星宿|XING1 XIU4>命之上", "群星宿命之上", 1),
        ]
        for raw, expected, expected_n in corrupted:
            with self.subTest(raw=raw):
                cleaned, stripped = cpl.strip_boundary_corrupted_polyphone_annotations(raw)
                self.assertEqual(cleaned, expected)
                self.assertEqual(stripped, expected_n)

        valid = [
            "<着重|ZHUO2 ZHONG4>强调重点",
            "<大宛|DA4 YUAN1>良马后裔",
            "勾脚<踝泵|HUAI2 BENG4>防血栓",
            "有益<菌群|JUN1 QUN2>被炸平",
        ]
        for raw in valid:
            with self.subTest(raw=raw):
                cleaned, stripped = cpl.strip_boundary_corrupted_polyphone_annotations(raw)
                self.assertEqual(cleaned, raw)
                self.assertEqual(stripped, 0)

    def test_true_positive_polyphones_still_annotated(self) -> None:
        cases = [
            ("今天着重讲一下", "<着重|ZHUO2 ZHONG4>"),
            ("他着重强调了重点", "<着重|ZHUO2 ZHONG4>"),
            ("立刻着手处理", "<着手|ZHUO2 SHOU3>"),
            ("飞船平稳着陆", "<着陆|ZHUO2 LU4>"),
            ("二十八宿与星宿", "<星宿|XING1 XIU4>"),
            ("出现视物重影", "<重影|CHONG2 YING3>"),
            ("人参和海参", "<人参|REN2 SHEN1>"),
            ("大宛良马", "<大宛|DA4 YUAN1>"),
            ("勾脚踝泵", "<踝泵|HUAI2 BENG4>"),
            ("有益菌群", "<菌群|JUN1 QUN2>"),
            ("走进老作坊", "<作坊|ZUO1 FANG5>"),
            ("腹腔术后粘连", "<粘连|ZHAN1 LIAN2>"),
        ]
        for text, expected_tag in cases:
            with self.subTest(text=text):
                out, count = cpl.annotate_unambiguous_polyphones(text)
                self.assertGreaterEqual(count, 1)
                self.assertIn(expected_tag, out)

    def test_context_rules_annotated_and_guarded(self) -> None:
        self.assertIn(
            "<长没长|ZHANG3 MEI2 ZHANG3>",
            cpl.annotate_unambiguous_polyphones("想比这一年长没长")[0],
        )
        self.assertIn(
            "<干不干|GAN1 BU4 GAN1>",
            cpl.annotate_unambiguous_polyphones("不管干不干先挤一支")[0],
        )
        self.assertIn(
            "<结不结实|JIE1 BU4 JIE1 SHI2>",
            cpl.annotate_unambiguous_polyphones("检验木笼结不结实")[0],
        )
        # Non-fetch uses stay untouched
        self.assertEqual(cpl.annotate_unambiguous_polyphones("报告上的字越长越吓人")[0], "报告上的字越长越吓人")
        self.assertEqual(cpl.annotate_unambiguous_polyphones("调出好味道需要火候")[0], "调出好味道需要火候")


if __name__ == "__main__":
    unittest.main()
