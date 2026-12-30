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

    def test_zero_fork_lease_snapshot_eliminates_subprocess_and_handles_sm_r4_adversarial_states(self) -> None:
        """SM-R4(a/b/c): Concurrent contention/CAS, interrupted expired lease recovery, and post-terminal release."""
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "lease_snapshot.json"
            nodes_meta = {
                "ws-4090": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 900},
                    "compute_workload": {"capabilities": ["cuda_tts", "nvenc"], "offline_state": "sleeping"},
                },
                "ws-3090": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 800},
                    "compute_workload": {"capabilities": ["cuda_tts", "nvenc"], "offline_state": "offline"},
                },
            }

            def write_snap_atomic(payload: dict) -> None:
                tmp = snap_path.with_name(f".snap.{time.time_ns()}.tmp")
                tmp.write_text(json.dumps(payload), encoding="utf-8")
                os.replace(tmp, snap_path)

            # 1. SM-R4(a) Concurrent CAS snapshot writes + concurrent zero-fork reads never corrupt or spawn subprocesses
            write_snap_atomic(
                {
                    "generation": 1,
                    "leases": [
                        {
                            "node_id": "ws-4090",
                            "state": "leased",
                            "exclusive_node": False,
                            "exclusive_tags": ["gpu-exclusive"],
                        }
                    ],
                }
            )

            with (
                mock.patch.dict(os.environ, {"OPL_FLEET_LEASE_SNAPSHOT": str(snap_path), "OPL_TTS_ENABLE_MPS_SPILLOVER": "0"}),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=AssertionError("Zero subprocess forks allowed on fresh lease_snapshot!")) as fork_mock,
            ):
                t0 = time.perf_counter()

                def worker_probe(idx: int) -> tuple[bool, bool]:
                    if idx % 3 == 0:
                        write_snap_atomic(
                            {
                                "generation": idx + 2,
                                "leases": [
                                    {
                                        "node_id": "ws-4090",
                                        "state": "leased",
                                        "exclusive_node": False,
                                        "exclusive_tags": ["gpu-exclusive"],
                                    }
                                ],
                            }
                        )
                    return (
                        fcp._node_confirmed_unleased_gpu("ws-4090"),
                        fcp._node_confirmed_unleased_gpu("ws-3090"),
                    )

                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    outcomes = list(pool.map(worker_probe, range(18)))
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(elapsed_ms, 80.0)
                self.assertTrue(all(o == (False, True) for o in outcomes))

                # Candidate discovery excludes leased ws-4090 without any subprocess fork
                cands, err = fcp._discover_cuda_candidates(nodes_meta, allow_wake=True)
                self.assertEqual(err, "")
                self.assertEqual([c["node_id"] for c in cands], ["ws-3090"])
                fork_mock.assert_not_called()

                # 2. SM-R4(b) Interrupted / crashed worker lease transitions to `expired`: node immediately recovers
                write_snap_atomic(
                    {
                        "generation": 50,
                        "leases": [
                            {
                                "node_id": "ws-4090",
                                "state": "expired",
                                "exclusive_node": True,
                                "exclusive_tags": ["gpu-exclusive"],
                            }
                        ],
                    }
                )
                self.assertTrue(fcp._node_confirmed_unleased_gpu("ws-4090"))
                cands_after_reap, _ = fcp._discover_cuda_candidates(nodes_meta, allow_wake=True)
                self.assertEqual([c["node_id"] for c in cands_after_reap], ["ws-4090", "ws-3090"])

                # 3. SM-R4(c) Post-terminal empty/late snapshot + stale TTL fallback semantics
                write_snap_atomic({"generation": 51, "leases": []})
                self.assertTrue(fcp._node_confirmed_unleased_gpu("ws-4090"))

            # Stale snapshot (>15s old) falls back cleanly to CLI `lease show`
            old_ts = time.time() - 120.0
            os.utime(snap_path, (old_ts, old_ts))
            with (
                mock.patch.dict(os.environ, {"OPL_FLEET_LEASE_SNAPSHOT": str(snap_path)}),
                mock.patch.object(fcp, "_run_fleet_json", return_value=(0, {"leases": []}, "")) as fallback_mock,
            ):
                self.assertTrue(fcp._node_confirmed_unleased_gpu("ws-4090"))
                fallback_mock.assert_called_once_with(["lease", "show", "ws-4090"], timeout=10)


if __name__ == "__main__":
    unittest.main()
