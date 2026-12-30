from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import narration_text_guard as ntg  # noqa: E402
from opl_cover_engine import cutout_selector as cs  # noqa: E402
import autocast_v2_rebuilder as avr  # noqa: E402


class TestPenPropAndComplianceProfile(unittest.TestCase):
    def test_cutout_selector_and_rebuilder_block_glp1_pen_props(self) -> None:
        self.assertIn("glp1_pen", cs.MEDICAL_HAZARD_ASSET_TOKENS)
        self.assertIn("注射笔", cs.MEDICAL_HAZARD_ASSET_TOKENS)
        self.assertTrue(avr._XHS_RESTRICTED_MEDICAL_PROP_RE.search("glp1_pen_delayed_gastric_retention_symbol_papercut_v1"))
        self.assertTrue(avr._XHS_HAZARD_PROP_RE.search("glp1_pen_delayed_gastric_retention_symbol_papercut_v1"))

    def test_moderation_scrub_forwards_medical_science_profile(self) -> None:
        scrubbed = avr._moderation_scrub(
            "司美格鲁肽幽门缓流胃潴留",
            compliance_profile="medical-science",
        )
        self.assertNotIn("司美格鲁肽", scrubbed)
        scrubbed_pen = avr._moderation_scrub(
            "打减重针术前饱胃风险图",
            compliance_profile="medical-science",
        )
        self.assertNotIn("减重针", scrubbed_pen)

    def test_audit_delivery_compliance_infers_medical_profile_and_checks_stage_title_and_srt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "ep"
            (proj / "preproduction").mkdir(parents=True)
            (proj / "src").mkdir(parents=True)
            nar = {
                "account_id": "clinician-pro",
                "channel_id": "guideline-and-consult",
                "title": "围术期肠促胰素管理",
                "beats": [
                    {
                        "id": "B01",
                        "title": "一问病史正在打司美格鲁肽或替尔泊肽",
                        "goal": "说明风险",
                        "text": "欢迎来到围术期专题，正在使用替尔泊肽的患者需提前评估。",
                    }
                ],
            }
            (proj / "preproduction/narration.json").write_text(json.dumps(nar, ensure_ascii=False), encoding="utf-8")
            (proj / "src/shots.ts").write_text(
                "export const asset = 'glp1_pen_delayed_gastric_retention_symbol_papercut_v1';\n",
                encoding="utf-8",
            )
            rep = ntg.audit_delivery_compliance(publish_dir=None, project_dir=proj)
            self.assertFalse(rep["ok"])
            codes = {v["code"] for v in rep["violations"]}
            self.assertIn("rule30_high_risk_injectable_rx_all_surface", codes)
            self.assertIn("xhs_stage_iv_or_injection_visual", codes)


if __name__ == "__main__":
    unittest.main()
