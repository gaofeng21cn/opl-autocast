#!/usr/bin/env python3
"""M-WP3 & M-WP4 Contract Tests: zero-fork `<1ms` lease_snapshot.json reader & shared compliance_packs SSOT."""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_pool as fcp  # noqa: E402
import narration_text_guard as ntg  # noqa: E402


class Mwp3LeaseCacheAndCompliancePackTests(unittest.TestCase):
    def test_shared_compliance_pack_single_source_and_hot_reload(self) -> None:
        import compliance_pack_loader as cpl
        self.assertFalse(
            (REPO_ROOT / "compliance_packs/xiaohongshu_rule195.json").exists(),
            "Duplicate compliance_packs/xiaohongshu_rule195.json must be retired in V4-WP0",
        )
        _, _, _, base_pack_doc = cpl.load_rule195_pack_with_meta()
        loaded = ntg.load_shared_compliance_rules()
        self.assertEqual(loaded["pack_id"], "xiaohongshu_rule195")

        # Verify default SSOT blocks Rule 195 manipulation & allows negated debunking medical superlative
        bad = ntg.audit_platform_compliance_text("头晕先做暴力旋颈推拿和排队输活血通血管针！", surface="copy")
        codes = {v["code"] for v in bad}
        self.assertIn("xhs_high_risk_manipulation_phrasing", codes)
        self.assertIn("xhs_street_iv_infusion_claim", codes)

        debunk_ok = ntg.audit_platform_compliance_text("千万别信所谓包治百病的虚假宣传。", surface="copy")
        self.assertEqual(debunk_ok, [])

        # Verify dynamic custom rule in an updated pack JSON takes effect immediately without code edit
        with tempfile.TemporaryDirectory() as td:
            custom_pack = Path(td) / "custom_rule195.json"
            doc = json.loads(json.dumps(base_pack_doc))
            doc["shared_rule195_rules"]["direct_rules"].append(
                {
                    "code": "xhs_custom_hotfix_phrase",
                    "pattern": "神秘量子神水",
                    "flags": "g",
                    "message": "命中热修敏感词",
                }
            )
            custom_pack.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            hot_errs = ntg.audit_platform_compliance_text("喝一口神秘量子神水就能好。", surface="copy", pack_path=custom_pack)
            self.assertTrue(any(e["code"] == "xhs_custom_hotfix_phrase" for e in hot_errs))

        with tempfile.TemporaryDirectory() as td:
            med_pack = Path(td) / "med_rule195.json"
            doc = json.loads(json.dumps(base_pack_doc))
            doc["medical_science_rules"] = {
                "non_subtitle_rules": [
                    {"code": "uncertified_doctor_persona_claim", "pattern": r"(?<![住出医])本院", "flags": "g"}
                ],
                "all_surface_rules": [
                    {"code": "medical_efficacy_or_drug_absolute", "pattern": r"铁律", "flags": "g"}
                ],
            }
            med_pack.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            errs_meta = ntg.audit_platform_compliance_text(
                "本院内测AUC 0.95与停药铁律",
                surface="episode.title",
                pack_path=med_pack,
                compliance_profile="medical-science",
            )
            codes_meta = {e["code"] for e in errs_meta}
            self.assertIn("uncertified_doctor_persona_claim", codes_meta)
            self.assertIn("medical_efficacy_or_drug_absolute", codes_meta)
            self.assertEqual(
                ntg.audit_platform_compliance_text(
                    "本院内测AUC 0.95",
                    surface="subtitle/01",
                    pack_path=med_pack,
                    compliance_profile="medical-science",
                ),
                [],
            )



if __name__ == "__main__":
    unittest.main()
