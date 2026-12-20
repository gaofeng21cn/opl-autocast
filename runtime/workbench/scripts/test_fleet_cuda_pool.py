#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for OPL Fleet Dynamic Multi-CUDA Pool Dispatcher (`fleet_cuda_pool.py`)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_cuda_pool as fcp


class FleetCudaPoolTests(unittest.TestCase):
    def test_cooling_gate_blocks_node_when_fancontrol_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "voxcpm_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")

            nodes_meta = {
                "cuda-wake-node-02": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "notes": [
                        {
                            "category": "cooling",
                            "summary": "Windows GPU fan control software must be running",
                        }
                    ],
                }
            }
            routes_map = {"cuda-wake-node-02": {"ssh": "cuda-wake-node-02", "lan_ssh": "cuda-wake-node-02-lan"}}
            select_payload = {
                "nodes": [
                    {"node_id": "cuda-wake-node-02", "score": 648},
                ]
            }
            stopped_inv = {
                "scheduling": {
                    "busy": False,
                    "interactive_busy": False,
                    "thermal_ok": True,
                    "storage_ok": True,
                },
                "specialized_software": [
                    {
                        "id": "gpu-fan-management",
                        "name": "Fan Control",
                        "version": "287",
                        "running": False,
                        "running_processes": [],
                    }
                ],
            }

            with (
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_run_fleet_json", return_value=(0, select_payload, "")),
                mock.patch.object(
                    fcp,
                    "_ssh_run",
                    return_value=mock.Mock(returncode=0, stdout=b"", stderr=b""),
                ),
                mock.patch.object(fcp, "_collect_live_remote_inventory", return_value=stopped_inv),
            ):
                with self.assertRaisesRegex(RuntimeError, "cooling_fancontrol_not_running"):
                    fcp.acquire_cuda_pool(
                        owner_prefix="test-cool",
                        local_worker_py=worker_py,
                        max_nodes=2,
                        allow_wake=False,
                        wait_if_busy=False,
                    )

    def test_acquires_dual_cuda_leases_and_balances_contiguous_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "voxcpm_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")
            dl_dir = Path(td) / "dl"

            node_4090 = fcp.LeasedCudaNode(
                node_id="cuda-workstation-01",
                ssh_alias="cuda-workstation-01-lan",
                gpu_name="NVIDIA GeForce RTX 4090",
                score=677,
                lease_id="lease-4090-aaaa",
                generation=1,
                nonce="n1",
                owner_task="owner-1",
                ttl_seconds=3600,
                max_shards=2,
                weight=1.45,
            )
            node_3090 = fcp.LeasedCudaNode(
                node_id="cuda-wake-node-02",
                ssh_alias="cuda-wake-node-02-lan",
                gpu_name="NVIDIA GeForce RTX 3090",
                score=648,
                lease_id="lease-3090-bbbb",
                generation=1,
                nonce="n2",
                owner_task="owner-2",
                ttl_seconds=3600,
                max_shards=1,
                weight=1.0,
            )
            pool = fcp.FleetCudaLeasePool([node_4090, node_3090])

            # 6 episodes, 10 beats each: contiguous beats within an episode must stay on the same node
            ep_groups = [
                (
                    "papercut_theatre",
                    {"language": "zh", "reference": "/tmp/ref.wav"},
                    [{"id": f"ep{ep}_b{b}", "key": f"k_ep{ep}_b{b}", "text": "测试"} for b in range(10)],
                )
                for ep in range(1, 7)
            ]

            executed_shards: list[tuple[str, list[str]]] = []

            def fake_scp(cmd: list[str], **kwargs: object) -> mock.Mock:
                src = Path(cmd[2])
                dest = cmd[3]
                host_alias = dest.split(":", 1)[0]
                import json as _json

                doc = _json.loads(src.read_text(encoding="utf-8"))
                executed_shards.append((host_alias, [b["key"] for b in doc["beats"]]))
                return mock.Mock(returncode=0)

            import io
            import tarfile

            def fake_tar_bytes() -> bytes:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tf:
                    data = b"RIFF" + (b"\x00" * 2048)
                    info = tarfile.TarInfo(name="dummy.wav")
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
                return buf.getvalue()

            tar_blob = fake_tar_bytes()

            def fake_ssh_run(alias: str, command: str, **kwargs: object) -> mock.Mock:
                if "tar -cf -" in command:
                    return mock.Mock(returncode=0, stdout=tar_blob, stderr=b"")
                return mock.Mock(returncode=0, stdout=b"", stderr=b"")

            with (
                mock.patch.object(fcp, "_ssh_run", side_effect=fake_ssh_run),
                mock.patch.object(fcp.subprocess, "run", side_effect=lambda cmd, **kw: fake_scp(cmd, **kw) if cmd[0] == "scp" else mock.Mock(returncode=0, stdout="", stderr="")),
            ):
                receipt = fcp.dispatch_episode_buckets_across_pool(
                    pool=pool,
                    wave_slug="test_wave",
                    episode_groups=ep_groups,
                    remote_wav_mapper=lambda p: f"{fcp.REMOTE_VOXCPM_ROOT}/voice_reference_prosody_v2.wav",
                    download_dir=dl_dir,
                )

            used_ids = {n["node_id"] for n in receipt["nodes_used"]}
            self.assertEqual(used_ids, {"cuda-workstation-01", "cuda-wake-node-02"})
            # Verify every single episode's 10 beats remained 100% contiguous inside a single shard!
            for ep in range(1, 7):
                expected_ep_keys = [f"k_ep{ep}_b{b}" for b in range(10)]
                matching = [
                    keys for _alias, keys in executed_shards if expected_ep_keys[0] in keys
                ]
                self.assertEqual(len(matching), 1)
                idx0 = matching[0].index(expected_ep_keys[0])
                self.assertEqual(matching[0][idx0 : idx0 + 10], expected_ep_keys)


if __name__ == "__main__":
    unittest.main()
