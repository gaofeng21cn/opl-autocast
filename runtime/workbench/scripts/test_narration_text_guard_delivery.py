#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for structured narration compliance auditing."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import narration_text_guard as ntg


class NarrationDeliveryComplianceTest(unittest.TestCase):
    def _write_project(self, root: Path, nar_doc: dict) -> Path:
        pre = root / "preproduction"
        pre.mkdir(parents=True, exist_ok=True)
        (pre / "narration.json").write_text(json.dumps(nar_doc, ensure_ascii=False), encoding="utf-8")
        return root

    def test_director_metadata_excluded_from_compliance_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = self._write_project(
                Path(td),
                {
                    "title": "认识惊恐发作与胸闷急诊排查流程",
                    "direction": "B站医学破案悬疑叙事调：沉稳冷峻又具临床同理心，亮出循证铁证与救命红线时字字清晰有力",
                    "voice_direction": "提到救命红线时放慢语速",
                    "beats": [
                        {
                            "id": "B01",
                            "title": "beat_01",
                            "text": "突然心慌胸闷时，第一步先去急诊排查心梗与肺栓塞。",
                            "tts_text": "突然心慌胸闷时，第一步先去急诊排查心梗与肺栓塞。",
                        }
                    ],
                },
            )
            rep = ntg.audit_delivery_compliance(project_dir=pdir, compliance_profile="medical-science")
            self.assertTrue(rep["ok"], rep["violations"])

    def test_audience_facing_fields_still_blocked(self) -> None:
        for field_path, bad_val in (
            ("title", "这个救命红线必须牢记"),
            ("beat.text", "这个偏方包治百病，救命神药立刻见效"),
            ("beat.tts_text", "按这个方法绝对安全零风险，救命有效"),
            ("beat.title", "救命绝招"),
        ):
            with tempfile.TemporaryDirectory() as td:
                doc: dict = {
                    "title": "正常科普标题",
                    "beats": [
                        {
                            "id": "B01",
                            "title": "beat_01",
                            "text": "正规就医检查更稳妥。",
                            "tts_text": "正规就医检查更稳妥。",
                        }
                    ],
                }
                if field_path == "title":
                    doc["title"] = bad_val
                else:
                    _, sub = field_path.split(".", 1)
                    doc["beats"][0][sub] = bad_val
                pdir = self._write_project(Path(td), doc)
                rep = ntg.audit_delivery_compliance(project_dir=pdir, compliance_profile="medical-science")
                self.assertFalse(rep["ok"], f"expected block for {field_path}={bad_val}")

    def test_external_recording_cliche_allows_medical_advice_phrases(self) -> None:
        for lang in ("yue", "zh"):
            for text in ("请听从眼科医生安排。", "请听医生建议。", "请听清医嘱。"):
                rep = ntg.validate_narration_beats(
                    [{"id": "B01", "text": text, "tts_text": text}],
                    language=lang,
                )
                codes = [e.get("code") for e in rep.get("errors") or []]
                self.assertNotIn("external_recording_framing", codes, f"{lang}:{text}:{rep}")

    def test_external_recording_cliche_still_blocks_recording_prompts(self) -> None:
        for text in ("请听原声。", "请听这段录音。", "先听听法语原声。"):
            rep = ntg.validate_narration_beats(
                [{"id": "B01", "text": text, "tts_text": text}],
                language="zh",
            )
            codes = [e.get("code") for e in rep.get("errors") or []]
            self.assertIn("external_recording_framing", codes, f"{text}:{rep}")


if __name__ == "__main__":
    unittest.main()
