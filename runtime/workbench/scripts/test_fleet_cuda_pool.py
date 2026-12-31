#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for V4-WP1 Thin Node Execution Proxy (`fleet_cuda_pool.py`)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest
from unittest import mock

import fleet_cuda_pool as fcp


class V4ThinCudaExecutionProxyTests(unittest.TestCase):
    def test_module_stays_under_500_loc_with_zero_cooperative_file_locks(self) -> None:
        src_path = Path(fcp.__file__).resolve()
        text = src_path.read_text(encoding="utf-8")
        self.assertLess(len(text.splitlines()), 500)
        for banned in ("LOCAL_GPU_COEXEC_LOCK_DIR", "_dslot_", "opl_local_voxcpm_mps.lock", "compute-pool.lock"):
            self.assertNotIn(banned, text)

    def test_resolve_node_from_grant_routes_directly_to_granted_node_id(self) -> None:
        grant = {
            "grant_id": "grant-001",
            "lease_id": "lease-001",
            "episode_key": "demo-acct:s01:01_ep",
            "node_id": "gpu-node-a",
            "resource_class": "cuda_tts",
            "slot_index": 1,
            "fencing_epoch": 3,
        }
        fake_health = {
            "ok": True,
            "device_name": "NVIDIA RTX",
            "formats": ["json", "tar", "tar-flac"],
            "sub_engines": {"voice_engine": "3.0.0"},
        }
        with mock.patch.object(fcp, "_probe_tts_daemon", return_value=("http://10.0.0.50:18940", fake_health)):
            node = fcp.resolve_node_from_grant(
                grant,
                routes={"gpu-node-a": {"ssh_alias": "gpu-a-lan", "lan_host": "10.0.0.50"}},
                required_sub_engines={"voice_engine": "3.0.0"},
            )
        self.assertEqual(node.node_id, "gpu-node-a")
        self.assertEqual(node.ssh_alias, "gpu-a-lan")
        self.assertEqual(node.daemon_url, "http://10.0.0.50:18940")
        self.assertEqual(node.slot_index, 1)
        self.assertEqual(node.fencing_epoch, 3)
        self.assertFalse(node.local_coexec_only)

    def test_acquire_cuda_pool_reads_resource_grant_env_and_closes_cleanly(self) -> None:
        grant = {
            "grant_id": "grant-mps",
            "lease_id": "lease-mps",
            "episode_key": "demo-acct:s01:02_ep",
            "node_id": "local-mps",
            "resource_class": "mps_tts",
            "slot_index": 0,
            "fencing_epoch": 2,
        }
        with (
            mock.patch.dict(os.environ, {"OPL_RESOURCE_GRANT_JSON": json.dumps(grant)}),
            mock.patch.object(fcp, "_probe_tts_daemon", return_value=("http://127.0.0.1:18940", {"ok": True})),
        ):
            with fcp.acquire_cuda_pool() as pool:
                self.assertEqual(len(pool.active_cuda_nodes()), 1)
                n0 = pool.nodes[0]
                self.assertEqual(n0.node_id, "local-mps")
                self.assertEqual(n0.resource_class, "mps_tts")
                self.assertTrue(n0.local_coexec_only)
            self.assertEqual(pool.active_cuda_nodes(), [])

    def test_sub_engines_fencing_rejects_stale_remote_daemon(self) -> None:
        with mock.patch.object(
            fcp,
            "_probe_tts_daemon",
            return_value=("http://10.0.0.50:18940", {"ok": True, "sub_engines": {"voice_engine": "2.9.0"}}),
        ):
            with self.assertRaises(RuntimeError):
                fcp.resolve_node_from_grant(
                    {"node_id": "gpu-node-a"},
                    routes={"gpu-node-a": {}},
                    required_sub_engines={"voice_engine": "3.0.0"},
                )

    def test_unreachable_remote_daemon_fails_fast_without_scp(self) -> None:
        with (
            mock.patch.object(fcp, "_probe_tts_daemon", return_value=(None, {})),
            mock.patch.object(fcp, "_sync_worker_and_anchors") as m_sync,
        ):
            with self.assertRaisesRegex(RuntimeError, "fleet_cuda_daemon_failed:unreachable:gpu-node-a"):
                fcp.resolve_node_from_grant(
                    {"node_id": "gpu-node-a"},
                    routes={"gpu-node-a": {"ssh_alias": "gpu-a-lan"}},
                    local_worker_py=Path(__file__),
                )
            m_sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()
