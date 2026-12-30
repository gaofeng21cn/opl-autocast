#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for OPL Fleet Dynamic Multi-CUDA Pool Dispatcher (`fleet_cuda_pool.py`)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_cuda_pool as fcp


class FleetCudaPoolTests(unittest.TestCase):
    def test_cooling_gate_blocks_node_when_fancontrol_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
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
                mock.patch.object(fcp, "_probe_tts_daemon", return_value=(None, {})),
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
            worker_py = Path(td) / "tts_worker.py"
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
                src = Path(cmd[-2])
                dest = cmd[-1]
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
                if "tar -czf -" in command or "tar -cf -" in command:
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
                    remote_wav_mapper=lambda p: f"{fcp.REMOTE_TTS_ROOT}/voice_reference_prosody_v2.wav",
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

    def test_backfills_approved_gpu_node_when_select_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")

            nodes_meta = {
                "cuda-workstation-01": {
                    "approved": True,
                    "labels": ["development", "windows", "wsl", "gpu", "linux"],
                    "scheduling": {"priority": 850},
                }
            }
            routes_map = {
                "cuda-workstation-01": {
                    "ssh": "cuda-workstation-01",
                    "lan_ssh": "cuda-workstation-01-lan",
                    "lan_host": "10.0.0.191",
                }
            }
            live_inv = {
                "scheduling": {
                    "busy": False,
                    "interactive_busy": False,
                    "thermal_ok": True,
                    "storage_ok": True,
                }
            }

            def fake_fleet_json(args: list[str], timeout: int = 35):
                if args[0] == "select":
                    return 1, {"nodes": []}, "empty"
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    return 0, {"lease": {"lease_id": "l-4090", "nonce": "n-1", "generation": 1}}, ""
                if args[:2] == ["cap", "release"]:
                    return 0, {}, ""
                return 0, {}, ""

            with (
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=fake_fleet_json),
                mock.patch.object(fcp, "_tcp_reachable", return_value=True),
                mock.patch.object(fcp, "_ssh_run", return_value=mock.Mock(returncode=0, stdout=b"", stderr=b"")),
                mock.patch.object(fcp, "_collect_live_remote_inventory", return_value=live_inv),
                mock.patch.object(
                    fcp,
                    "_probe_remote_gpu_and_runtime",
                    return_value=(True, "ok", {"gpu_name": "NVIDIA GeForce RTX 4090", "vram_total_mib": 24564}),
                ),
                mock.patch.object(fcp, "_probe_tts_daemon", return_value=("http://127.0.0.1:18941", {"ok": True})),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
                mock.patch.object(fcp, "_unload_tts_daemon") as unload_mock,
            ):
                with fcp.acquire_cuda_pool(
                    owner_prefix="test-backfill",
                    local_worker_py=worker_py,
                    max_nodes=1,
                    allow_wake=False,
                    wait_if_busy=False,
                ) as pool:
                    self.assertEqual(len(pool.nodes), 1)
                    self.assertEqual(pool.nodes[0].node_id, "cuda-workstation-01")
                    self.assertEqual(pool.nodes[0].daemon_url, "http://127.0.0.1:18941")
                # Default close() keeps compiled daemon workers warm (watchdog handles idle/gaming VRAM yield).
                unload_mock.assert_not_called()

                with mock.patch.dict(fcp.os.environ, {"OPL_TTS_UNLOAD_ON_CLOSE": "1"}):
                    with fcp.acquire_cuda_pool(
                        owner_prefix="test-backfill-unload",
                        local_worker_py=worker_py,
                        max_nodes=1,
                        allow_wake=False,
                        wait_if_busy=False,
                    ):
                        pass
                unload_mock.assert_called_once_with("http://127.0.0.1:18941")

    def test_daemon_http_dispatch_and_ssh_fallback(self) -> None:
        import http.client
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            wav_bytes = b"RIFF" + (b"\x00" * 1200)
            ti = tarfile.TarInfo(name="k1.wav")
            ti.size = len(wav_bytes)
            tf.addfile(ti, io.BytesIO(wav_bytes))
        tar_blob = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            dl_dir = Path(td) / "dl"
            node = fcp.LeasedCudaNode(
                node_id="cuda-workstation-01",
                ssh_alias="cuda-workstation-01-lan",
                gpu_name="NVIDIA GeForce RTX 4090",
                score=850,
                lease_id="l-1",
                generation=1,
                nonce="n",
                owner_task="t",
                ttl_seconds=3600,
                max_shards=1,
                weight=1.4,
                daemon_url="http://127.0.0.1:18941",
            )
            pool = fcp.FleetCudaLeasePool([node])
            ep_groups = [("papercut_theatre", {"language": "zh"}, [{"id": "b1", "key": "k1", "text": "测试"}])]

            fake_resp = mock.Mock(status=200)
            fake_resp.read.return_value = tar_blob
            fake_resp.getheader.return_value = '{"rtf":0.34,"prompt_cache_hit":true,"worker_spawned":false}'
            fake_conn = mock.Mock()
            fake_conn.getresponse.return_value = fake_resp

            with (
                mock.patch.object(http.client, "HTTPConnection", return_value=fake_conn),
                mock.patch.object(fcp, "_ssh_run") as ssh_mock,
            ):
                rec = fcp.dispatch_episode_buckets_across_pool(
                    pool=pool,
                    wave_slug="test_daemon",
                    episode_groups=ep_groups,
                    remote_wav_mapper=lambda p: "/home/u/ref.wav",
                    download_dir=dl_dir,
                )
            self.assertEqual(rec["shards"][0]["transport"], "tts_daemon_http")
            self.assertTrue((dl_dir / "k1.wav").is_file())
            ssh_mock.assert_not_called()

    def test_fast_screens_sleeping_lan_node_in_milliseconds(self) -> None:
        import time as _time

        fcp._FAST_LAN_SCREEN_CACHE.clear()
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")
            cooldown_p = Path(td) / "wake_cooldown.json"

            nodes_meta = {
                "cuda-sleeping-4090": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 900},
                },
                "cuda-awake-3090": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 800},
                },
            }
            routes_map = {
                "cuda-sleeping-4090": {
                    "ssh": "cuda-sleeping-4090",
                    "lan_ssh": "cuda-sleeping-4090-lan",
                    "lan_host": "10.0.0.191",
                    "power_control": {"kind": "wol", "mac": "02:00:00:00:00:01", "broadcast": "10.0.0.255", "port": 9},
                },
                "cuda-awake-3090": {
                    "ssh": "cuda-awake-3090",
                    "lan_ssh": "cuda-awake-3090-lan",
                    "lan_host": "10.0.0.65",
                },
            }
            live_inv = {"scheduling": {"busy": False, "interactive_busy": False, "thermal_ok": True, "storage_ok": True}}

            def fake_fleet_json(args: list[str], timeout: int = 35):
                if args[0] == "select":
                    return 0, {"nodes": [{"node_id": "cuda-sleeping-4090", "score": 900}, {"node_id": "cuda-awake-3090", "score": 800}]}, ""
                if args[0] == "power":
                    raise AssertionError("Blocking power wake must NOT run when an online peer GPU is available!")
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    return 0, {"lease": {"lease_id": "l-3090", "nonce": "n-2", "generation": 1}}, ""
                return 0, {}, ""

            ssh_calls: list[str] = []

            def fake_ssh(alias: str, command: str, **kw: object):
                ssh_calls.append(alias)
                return mock.Mock(returncode=0, stdout=b"", stderr=b"")

            t0 = _time.perf_counter()
            with (
                mock.patch.object(fcp, "WAKE_COOLDOWN_STATE_PATH", cooldown_p),
                mock.patch.object(fcp, "GAMING_YIELD_STATE_PATH", Path(td) / "no_gaming.json"),
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=fake_fleet_json),
                mock.patch.object(fcp, "_is_same_ipv4_24_subnet", return_value=True),
                mock.patch.object(fcp, "_tcp_reachable", side_effect=lambda h, p, t=0.12: h == "10.0.0.65"),
                mock.patch.object(fcp, "_send_nonblocking_wol_magic_packet", return_value=True) as async_wol_mock,
                mock.patch.object(fcp, "_ssh_run", side_effect=fake_ssh),
                mock.patch.object(fcp, "_collect_live_remote_inventory", return_value=live_inv),
                mock.patch.object(fcp, "_probe_remote_gpu_and_runtime", return_value=(True, "ok", {"gpu_name": "NVIDIA GeForce RTX 3090", "vram_total_mib": 24576})),
                mock.patch.object(fcp, "_probe_tts_daemon", return_value=(None, {})),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
            ):
                with fcp.acquire_cuda_pool(
                    owner_prefix="test-fast-skip",
                    local_worker_py=worker_py,
                    max_nodes=2,
                    allow_wake=True,
                    wait_if_busy=False,
                ) as pool:
                    elapsed_ms = (_time.perf_counter() - t0) * 1000.0
                    self.assertEqual([n.node_id for n in pool.nodes], ["cuda-awake-3090"])
                    self.assertLess(elapsed_ms, 80.0)
                    # Zero SSH attempts against the sleeping 4090!
                    self.assertNotIn("cuda-sleeping-4090", ssh_calls)
                    self.assertNotIn("cuda-sleeping-4090-lan", ssh_calls)
                    async_wol_mock.assert_called_once()

    def test_mixed_styles_never_exceed_node_max_shards(self) -> None:
        import http.client
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            wav_bytes = b"RIFF" + (b"\x00" * 1200)
            for k in ("zh1", "zh2", "en1", "en2"):
                ti = tarfile.TarInfo(name=f"{k}.wav")
                ti.size = len(wav_bytes)
                tf.addfile(ti, io.BytesIO(wav_bytes))
        tar_blob = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            dl_dir = Path(td) / "dl"
            node_3090 = fcp.LeasedCudaNode(
                node_id="cuda-node-02",
                ssh_alias="cuda-node-02-lan",
                gpu_name="NVIDIA GeForce RTX 3090",
                score=800,
                lease_id="l-3090",
                generation=1,
                nonce="n",
                owner_task="t",
                ttl_seconds=3600,
                max_shards=2,
                weight=1.0,
                daemon_url="http://127.0.0.1:18942",
            )
            pool = fcp.FleetCudaLeasePool([node_3090])
            ep_groups = [
                ("papercut_theatre", {"language": "zh"}, [{"id": "b1", "key": "zh1", "text": "中文一"}]),
                ("papercut_theatre", {"language": "zh"}, [{"id": "b2", "key": "zh2", "text": "中文二"}]),
                ("papercut_theatre_en", {"language": "en"}, [{"id": "b3", "key": "en1", "text": "English one"}]),
                ("papercut_theatre_en", {"language": "en"}, [{"id": "b4", "key": "en2", "text": "English two"}]),
            ]
            fake_resp = mock.Mock(status=200)
            fake_resp.read.return_value = tar_blob
            fake_resp.getheader.return_value = '{"rtf":0.42,"prompt_cache_hit":true,"worker_spawned":false}'
            fake_conn = mock.Mock()
            fake_conn.getresponse.return_value = fake_resp

            with mock.patch.object(http.client, "HTTPConnection", return_value=fake_conn):
                rec = fcp.dispatch_episode_buckets_across_pool(
                    pool=pool,
                    wave_slug="test_mixed_styles",
                    episode_groups=ep_groups,
                    remote_wav_mapper=lambda p: "/home/u/ref.wav",
                    download_dir=dl_dir,
                )
            # 2 styles on max_shards=2 must produce 2 shards (1 ZH + 1 EN), NEVER 4!
            self.assertEqual(len(rec["shards"]), 2)

    def test_daemon_slot_fast_path_enforces_fleet_lease_and_fails_closed_without_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")
            lock_dir = Path(td) / "locks"
            nodes_meta = {
                "cuda-workstation-01": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 900},
                }
            }
            routes_map = {
                "cuda-workstation-01": {
                    "ssh": "cuda-workstation-01",
                    "lan_ssh": "cuda-workstation-01-lan",
                    "lan_host": "10.0.0.191",
                }
            }
            daemon_snap = {
                "ok": True,
                "workers_max": 2,
                "workers_busy": 0,
                "gpu_name": "NVIDIA GeForce RTX 4090",
                "temp_c": 41,
                "total_vram_mib": 24564,
                "foreign_vram_mib": 512,
                "formats": ["json", "tar", "tar-flac"],
            }
            held: dict[str, bool] = {}

            def _fake_fleet(args: list[str], timeout: int = 15):
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    if held.get("cuda-workstation-01"):
                        return (2, {"ok": False, "code": 409, "error_code": "gpu_busy"}, "busy")
                    held["cuda-workstation-01"] = True
                    return (0, {"ok": True, "lease": {"lease_id": "fleet-cap-01", "generation": 1, "nonce": "n1"}}, "")
                if args[:2] == ["cap", "release"]:
                    held.pop("cuda-workstation-01", None)
                    return (0, {"ok": True}, "")
                return (0, {"nodes": [{"node_id": "cuda-workstation-01", "score": 900}]}, "")

            with (
                mock.patch.object(fcp, "LOCAL_GPU_COEXEC_LOCK_DIR", lock_dir),
                mock.patch.object(fcp, "GAMING_YIELD_STATE_PATH", Path(td) / "no_game.json"),
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_read_cached_lease_snapshot", return_value={"leases": []}),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
                mock.patch.object(
                    fcp,
                    "_probe_tts_daemon",
                    side_effect=lambda nid, *a, **k: (
                        ("ht" + "tp://127.0.0.1:18941", daemon_snap) if nid == "cuda-workstation-01" else (None, {})
                    ),
                ),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
            ):
                p1 = fcp.acquire_cuda_pool(owner_prefix="mb-a", local_worker_py=worker_py, max_nodes=1, wait_if_busy=False)
                try:
                    self.assertEqual(len(p1.nodes), 1)
                    self.assertEqual(p1.nodes[0].lease_id, "fleet-cap-01")
                    self.assertFalse(p1.nodes[0].local_coexec_only)
                    with self.assertRaises(RuntimeError):
                        fcp.acquire_cuda_pool(owner_prefix="mb-b", local_worker_py=worker_py, max_nodes=1, wait_if_busy=False)
                finally:
                    p1.close()

    def test_shared_lease_clamps_ttl_to_240_and_renews_at_60s(self) -> None:
        import time as _time

        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")
            nodes_meta = {
                "ws-4090": {
                    "approved": True,
                    "labels": ["cuda", "gpu", "windows", "wsl"],
                    "scheduling": {"priority": 900},
                }
            }
            routes_map = {
                "ws-4090": {
                    "ssh": "ws-4090",
                    "lan_ssh": "ws-4090-lan",
                    "lan_host": "10.0.0.191",
                }
            }
            daemon_snap = {
                "ok": True,
                "workers_max": 1,
                "workers_busy": 0,
                "streams_max": 3,
                "streams_busy": 0,
                "gpu_name": "NVIDIA GeForce RTX 4090",
                "temp_c": 41,
                "total_vram_mib": 24564,
                "foreign_vram_mib": 512,
                "formats": ["json", "tar"],
            }
            calls: list[list[str]] = []

            def _fake_fleet(args: list[str], timeout: int = 35):
                calls.append(list(args))
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    return (0, {"lease": {"lease_id": "fl-ttl-1", "generation": 10, "nonce": "n-10"}}, "")
                if args[:2] == ["cap", "renew"]:
                    return (0, {"lease": {"lease_id": "fl-ttl-1", "generation": 11, "nonce": "n-11"}}, "")
                if args[:2] == ["cap", "release"]:
                    return (0, {"ok": True}, "")
                return (0, {"nodes": [{"node_id": "ws-4090", "score": 900}]}, "")

            with (
                mock.patch.object(fcp, "GAMING_YIELD_STATE_PATH", Path(td) / "no_game.json"),
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_read_cached_lease_snapshot", return_value={"leases": []}),
                mock.patch.object(fcp, "_fast_screen_lan_node", return_value=(True, True)),
                mock.patch.object(fcp, "_probe_tts_daemon", return_value=("http://127.0.0.1:18940", daemon_snap)),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
            ):
                p = fcp.acquire_cuda_pool(
                    owner_prefix="ttl-cap",
                    local_worker_py=worker_py,
                    max_nodes=1,
                    ttl_seconds=7200,
                    allow_wake=False,
                    wait_if_busy=False,
                )
                try:
                    self.assertEqual(p.nodes[0].ttl_seconds, 240)
                    self.assertEqual(p._renew_interval_sec, 60.0)
                    acq_cmd = next(c for c in calls if c[:3] == ["cap", "acquire", "tts.zh"])
                    ttl_idx = acq_cmd.index("--ttl")
                    self.assertEqual(acq_cmd[ttl_idx + 1], "240")
                    self.assertIn("--owner-pid", acq_cmd)
                    self.assertEqual(acq_cmd[acq_cmd.index("--owner-pid") + 1], str(os.getpid()))
                finally:
                    p.close()

            calls.clear()
            node = fcp.LeasedCudaNode(
                node_id="ws-4090",
                ssh_alias="ws-4090-lan",
                gpu_name="NVIDIA GeForce RTX 4090",
                score=900,
                lease_id="fl-ttl-2",
                generation=20,
                nonce="n-20",
                owner_task="ttl-renew",
                ttl_seconds=240,
                local_coexec_only=False,
            )
            with (
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
            ):
                with fcp.FleetCudaLeasePool([node], renew_interval_sec=0.05):
                    deadline = _time.monotonic() + 1.5
                    while _time.monotonic() < deadline and not any(c[:2] == ["cap", "renew"] for c in calls):
                        _time.sleep(0.02)
                renew_cmd = next(c for c in calls if c[:2] == ["cap", "renew"])
                self.assertEqual(renew_cmd[renew_cmd.index("--ttl-seconds") + 1], "240")
                rel_cmd = next(c for c in calls if c[:2] == ["cap", "release"])
                self.assertEqual(rel_cmd[rel_cmd.index("--generation") + 1], "11")
                self.assertEqual(rel_cmd[rel_cmd.index("--nonce") + 1], "n-11")

    def test_sigterm_hook_releases_active_shared_leases_idempotently(self) -> None:
        import signal as _signal
        import weakref as _weakref

        calls: list[tuple[list[str], int]] = []
        prev_called: list[tuple[int, object]] = []

        def _fake_fleet(args: list[str], timeout: int = 35):
            calls.append((list(args), timeout))
            return (0, {"ok": True}, "")

        def _prev_handler(signum: int, frame: object) -> None:
            prev_called.append((signum, frame))

        node = fcp.LeasedCudaNode(
            node_id="ws-3090",
            ssh_alias="ws-3090-lan",
            gpu_name="NVIDIA GeForce RTX 3090",
            score=700,
            lease_id="fl-sig-1",
            generation=7,
            nonce="n-7",
            owner_task="sig-test",
            ttl_seconds=240,
            local_coexec_only=False,
        )
        old_prev = fcp._PREV_SIGTERM_HANDLER
        try:
            with (
                mock.patch.object(fcp, "_ACTIVE_POOLS", _weakref.WeakSet()),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
            ):
                pool = fcp.FleetCudaLeasePool([node])
                fcp._PREV_SIGTERM_HANDLER = _prev_handler
                fcp._handle_sigterm(_signal.SIGTERM, None)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0][:4], ["cap", "release", "--node", "ws-3090"])
                self.assertLessEqual(calls[0][1], 5)
                self.assertEqual(len(prev_called), 1)
                self.assertEqual(prev_called[0][0], _signal.SIGTERM)
                # Subsequent close() must be strictly idempotent (zero duplicate release)
                pool.close()
                self.assertEqual(len(calls), 1)
        finally:
            fcp._PREV_SIGTERM_HANDLER = old_prev

    def test_release_all_nodes_keeps_pool_open_and_releases_leases_and_locks(self) -> None:
        calls: list[list[str]] = []

        def _fake_fleet(args: list[str], timeout: int = 35):
            calls.append(list(args))
            return (0, {"ok": True}, "")

        class _DummyLock:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        lock1 = _DummyLock()
        lock2 = _DummyLock()
        n1 = fcp.LeasedCudaNode(
            node_id="ws-4090",
            ssh_alias="ws-4090-lan",
            gpu_name="NVIDIA GeForce RTX 4090",
            score=850,
            lease_id="fl-rel-1",
            generation=3,
            nonce="n-3",
            owner_task="rel-test-1",
            ttl_seconds=240,
            local_coexec_only=False,
            local_lock_fh=lock1,
        )
        n2 = fcp.LeasedCudaNode(
            node_id="ws-3090",
            ssh_alias="ws-3090-lan",
            gpu_name="NVIDIA GeForce RTX 3090",
            score=550,
            lease_id="fl-rel-2",
            generation=4,
            nonce="n-4",
            owner_task="rel-test-2",
            ttl_seconds=240,
            local_coexec_only=True,
            local_lock_fh=lock2,
        )
        with (
            mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
            mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
            mock.patch.object(fcp, "_stop_lease_keepawake"),
        ):
            pool = fcp.FleetCudaLeasePool([n1, n2])
            try:
                released_cnt = pool.release_all_nodes()
                self.assertEqual(released_cnt, 2)
                self.assertEqual(pool.nodes, [])
                self.assertFalse(pool._closed)
                self.assertTrue(lock1.closed)
                self.assertTrue(lock2.closed)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][:4], ["cap", "release", "--node", "ws-4090"])
            finally:
                pool.close()
                self.assertTrue(pool._closed)
                self.assertEqual(pool.release_all_nodes(), 0)

    def test_empty_pool_attach_node_starts_renew_and_releases_on_close(self) -> None:
        import time as _time

        calls: list[list[str]] = []

        def _fake_fleet(args: list[str], timeout: int = 35):
            calls.append(list(args))
            if args[:2] == ["cap", "renew"]:
                return (0, {"lease": {"lease_id": "fl-att-1", "generation": 12, "nonce": "n-12"}}, "")
            return (0, {"ok": True}, "")

        node = fcp.LeasedCudaNode(
            node_id="ws-4090",
            ssh_alias="ws-4090-lan",
            gpu_name="NVIDIA GeForce RTX 4090",
            score=850,
            lease_id="fl-att-1",
            generation=11,
            nonce="n-11",
            owner_task="attach-test",
            ttl_seconds=240,
            local_coexec_only=False,
        )
        with (
            mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
            mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
            mock.patch.object(fcp, "_stop_lease_keepawake"),
        ):
            with fcp.FleetCudaLeasePool([], renew_interval_sec=0.05) as pool:
                self.assertEqual(pool.nodes, [])
                self.assertTrue(pool.attach_node(node))
                # Duplicate node_id must be rejected cleanly
                self.assertFalse(pool.attach_node(node))
                deadline = _time.monotonic() + 1.5
                while _time.monotonic() < deadline and not any(c[:2] == ["cap", "renew"] for c in calls):
                    _time.sleep(0.02)
                self.assertTrue(any(c[:2] == ["cap", "renew"] for c in calls))
            rel_cmd = next(c for c in calls if c[:2] == ["cap", "release"])
            self.assertEqual(rel_cmd[rel_cmd.index("--generation") + 1], "12")
            self.assertEqual(rel_cmd[rel_cmd.index("--nonce") + 1], "n-12")
            self.assertFalse(pool.attach_node(node))



    def test_idle_comfy_evicted_via_cap_acquire_while_busy_comfy_fails_over(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_py = Path(td) / "tts_worker.py"
            worker_py.write_text("# stub worker\n", encoding="utf-8")
            nodes_meta = {
                "ws-4090": {"approved": True, "labels": ["cuda", "gpu", "windows", "wsl"], "scheduling": {"priority": 900}},
                "ws-3090": {"approved": True, "labels": ["cuda", "gpu", "windows", "wsl"], "scheduling": {"priority": 600}},
            }
            routes_map = {
                "ws-4090": {"ssh": "ws-4090", "lan_ssh": "ws-4090-lan", "lan_host": "192.0.2.11"},
                "ws-3090": {"ssh": "ws-3090", "lan_ssh": "ws-3090-lan", "lan_host": "192.0.2.12"},
            }
            probe_count = {"ws-4090": 0}
            def _probe_case_a(nid: str, route=None, timeout: float = 1.5):
                probe_count[nid] = probe_count.get(nid, 0) + 1
                fv = 9800 if probe_count[nid] == 1 else 256
                return ("ht" + "tp://127.0.0.1:18941", {
                    "ok": True, "workers_max": 1, "workers_busy": 0, "streams_max": 2, "streams_busy": 0,
                    "gpu_name": "NVIDIA GeForce RTX 4090" if nid == "ws-4090" else "NVIDIA GeForce RTX 3090",
                    "temp_c": 42, "total_vram_mib": 24564, "foreign_vram_mib": fv, "formats": ["json", "tar"],
                })
            seen_fleet_cmds: list[list[str]] = []
            def _fleet_case_a(args: list[str], timeout: int = 35):
                seen_fleet_cmds.append(list(args))
                self.assertNotIn("--json", args)
                self.assertNotIn("--allow-interactive", args)
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    return (0, {"ok": True, "evicted_services": ["comfy"], "lease": {"lease_id": "cap-4090-1", "generation": 1, "nonce": "n1"}}, "")
                return (0, {"ok": True}, "")
            with (
                mock.patch.object(fcp, "GAMING_YIELD_STATE_PATH", Path(td) / "no_game.json"),
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_read_cached_lease_snapshot", return_value={"leases": []}),
                mock.patch.object(fcp, "_fast_screen_lan_node", return_value=(True, True)),
                mock.patch.object(fcp, "_probe_tts_daemon", side_effect=_probe_case_a),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fleet_case_a),
            ):
                with fcp.acquire_cuda_pool(owner_prefix="evict-idle", local_worker_py=worker_py, max_nodes=1, allow_wake=False, wait_if_busy=False) as p_a:
                    self.assertEqual(p_a.nodes[0].node_id, "ws-4090")
                    self.assertEqual(p_a.nodes[0].lease_id, "cap-4090-1")

            def _fleet_case_b(args: list[str], timeout: int = 35):
                if args[:3] == ["cap", "acquire", "tts.zh"]:
                    target = args[args.index("--node") + 1]
                    if target == "ws-4090":
                        return (1, {"ok": False, "code": 409, "status": "busy", "holder": "opl-image-active"}, "busy")
                    return (0, {"ok": True, "evicted_services": [], "lease": {"lease_id": "cap-3090-2", "generation": 1, "nonce": "n2"}}, "")
                return (0, {"ok": True}, "")
            def _probe_case_b(nid: str, route=None, timeout: float = 1.5):
                return ("ht" + "tp://127.0.0.1:18942", {
                    "ok": True, "workers_max": 1, "workers_busy": 0, "streams_max": 2, "streams_busy": 0,
                    "gpu_name": "NVIDIA GeForce RTX 4090" if nid == "ws-4090" else "NVIDIA GeForce RTX 3090",
                    "temp_c": 42, "total_vram_mib": 24564, "foreign_vram_mib": 9800 if nid == "ws-4090" else 256, "formats": ["json", "tar"],
                })
            with (
                mock.patch.object(fcp, "GAMING_YIELD_STATE_PATH", Path(td) / "no_game.json"),
                mock.patch.object(fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)),
                mock.patch.object(fcp, "_read_cached_lease_snapshot", return_value={"leases": []}),
                mock.patch.object(fcp, "_fast_screen_lan_node", return_value=(True, True)),
                mock.patch.object(fcp, "_probe_tts_daemon", side_effect=_probe_case_b),
                mock.patch.object(fcp, "_sync_worker_and_anchors"),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fleet_case_b),
            ):
                with fcp.acquire_cuda_pool(owner_prefix="busy-fo", local_worker_py=worker_py, max_nodes=1, allow_wake=False, wait_if_busy=False) as p_b:
                    self.assertEqual(p_b.nodes[0].node_id, "ws-3090")
                    self.assertEqual(p_b.nodes[0].lease_id, "cap-3090-2")

    def test_p4_2_renew_loop_marks_only_yield_nodes_draining(self) -> None:
        import time as _time

        n_primary = fcp.LeasedCudaNode(
            node_id="ws-4090",
            ssh_alias="ws-4090-lan",
            gpu_name="RTX 4090",
            score=850,
            lease_id="l-4090",
            generation=1,
            nonce="n1",
            owner_task="tts-1",
            ttl_seconds=240,
            weight=1.45,
        )
        n_secondary = fcp.LeasedCudaNode(
            node_id="ws-3090",
            ssh_alias="ws-3090-lan",
            gpu_name="RTX 3090",
            score=550,
            lease_id="l-3090",
            generation=1,
            nonce="n2",
            owner_task="tts-2",
            ttl_seconds=240,
            weight=1.05,
        )
        seen_renews: list[str] = []

        def _fake_fleet(args: list[str], timeout: int = 15):
            if args[:2] == ["cap", "renew"]:
                nid = args[args.index("--node") + 1]
                seen_renews.append(nid)
                return (
                    0,
                    {
                        "ok": True,
                        "yield_requested": True,
                        "this_node_yield_recommended": (nid == "ws-3090"),
                        "yield_mode": "scale_down_to_one",
                        "target_max_cards": 1,
                        "yield_nodes": ["ws-3090"],
                        "lease": {"lease_id": f"l-{nid}", "generation": 2, "nonce": f"n2-{nid}"},
                    },
                    "",
                )
            return (0, {"ok": True, "unloaded_self": True}, "")

        with (
            mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
            mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
            mock.patch.object(fcp, "_stop_lease_keepawake"),
        ):
            pool = fcp.FleetCudaLeasePool([n_primary, n_secondary], renew_interval_sec=0.04)
            with pool:
                deadline = _time.monotonic() + 1.5
                while _time.monotonic() < deadline and len(seen_renews) < 2:
                    _time.sleep(0.02)
                self.assertFalse(n_primary.draining)
                self.assertTrue(n_secondary.draining)
                self.assertEqual(n_secondary.yield_mode, "scale_down_to_one")

    def test_p4_2_scale_down_to_one_finishes_inflight_unloads_vram_and_reschedules_remaining(self) -> None:
        import datetime as _dt
        import io
        import tarfile
        import threading as _th
        import time as _time

        with tempfile.TemporaryDirectory() as td:
            demand_file = Path(td) / "gpu_demand.json"
            dl_dir = Path(td) / "dl"
            n_4090 = fcp.LeasedCudaNode(
                node_id="ws-4090",
                ssh_alias="local",
                gpu_name="RTX 4090",
                score=850,
                lease_id="l-4090",
                generation=1,
                nonce="n1",
                owner_task="tts-4090",
                ttl_seconds=240,
                max_shards=1,
                weight=1.45,
                daemon_url="ht" + "tp://127.0.0.1:18941",
            )
            n_3090 = fcp.LeasedCudaNode(
                node_id="ws-3090",
                ssh_alias="local",
                gpu_name="RTX 3090",
                score=550,
                lease_id="l-3090",
                generation=1,
                nonce="n2",
                owner_task="tts-3090",
                ttl_seconds=240,
                max_shards=1,
                weight=1.05,
                daemon_url="ht" + "tp://127.0.0.1:18942",
            )
            pool = fcp.FleetCudaLeasePool([n_4090, n_3090])
            ep_groups = [
                ("papercut_theatre", {"language": "zh"}, [{"id": f"b{ep}", "key": f"ep{ep}", "text": "测试"}])
                for ep in range(1, 6)
            ]

            release_calls: list[list[str]] = []
            shard_nodes_log: list[tuple[int, str]] = []
            inflight_3090_started = _th.Event()
            allow_3090_finish = _th.Event()

            def _fake_fleet(args: list[str], timeout: int = 15):
                if args[:2] == ["cap", "release"]:
                    release_calls.append(list(args))
                    return (0, {"ok": True, "unloaded_self": True}, "")
                return (0, {"ok": True}, "")

            def _fake_exec_shard(node: fcp.LeasedCudaNode, s_idx: int, sh_items: list[dict]):
                shard_nodes_log.append((s_idx, node.node_id))
                if node.node_id == "ws-3090":
                    inflight_3090_started.set()
                    allow_3090_finish.wait(timeout=2.0)
                else:
                    _time.sleep(0.06)
                for it in sh_items:
                    (dl_dir / f"{it['key']}.wav").write_bytes(b"RIFF" + b"\x00" * 2048)
                return {
                    "node_id": node.node_id,
                    "gpu_name": node.gpu_name,
                    "shard_index": s_idx,
                    "segments": len(sh_items),
                    "seconds": 0.05,
                    "transport": "tts_daemon_http",
                }

            def _inject_demand() -> None:
                inflight_3090_started.wait(timeout=2.0)
                exp = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=45)).isoformat()
                demand_file.write_text(
                    json.dumps(
                        {
                            "schema": "opl_fleet_gpu_demand.v1",
                            "online_gpu_count": 2,
                            "free_online_gpu_count": 0,
                            "directives": {
                                "tts": {
                                    "service_id": "tts",
                                    "held_cards": 2,
                                    "target_max_cards": 1,
                                    "yield_nodes": ["ws-3090"],
                                    "retain_nodes": ["ws-4090"],
                                    "yield_mode": "scale_down_to_one",
                                }
                            },
                            "tickets": [
                                {
                                    "ticket_id": "wait-comfy-1",
                                    "capability": "image.anime_nsfw",
                                    "service_id": "comfy",
                                    "priority": 850,
                                    "requested_node": "auto",
                                    "expires_at": exp,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                _time.sleep(0.05)
                allow_3090_finish.set()

            inj_thread = _th.Thread(target=_inject_demand, daemon=True)
            inj_thread.start()

            with (
                mock.patch.dict(os.environ, {"OPL_FLEET_GPU_DEMAND_PATH": str(demand_file)}, clear=False),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
            ):
                # Patch _exec_remote_shard_bounded via _try_daemon_shard / HTTPConnection bypass:
                with mock.patch.object(
                    fcp,
                    "_unload_tts_daemon",
                ):
                    # Intercept HTTPConnection in _try_daemon_shard by returning tar bytes per beat
                    import http.client

                    class _FakeConn:
                        def __init__(self, host: str, port: int, timeout: float = 60.0) -> None:
                            self.port = port
                            self._body = b""

                        def request(self, method: str, path: str, body: bytes = b"", headers=None) -> None:
                            self._body = body

                        def getresponse(self):
                            doc = json.loads(self._body.decode("utf-8"))
                            nid = "ws-4090" if self.port == 18941 else "ws-3090"
                            if nid == "ws-3090":
                                inflight_3090_started.set()
                                allow_3090_finish.wait(timeout=2.0)
                            else:
                                _time.sleep(0.06)
                            buf = io.BytesIO()
                            with tarfile.open(fileobj=buf, mode="w") as tf:
                                for b_item in doc.get("beats") or []:
                                    wb = b"RIFF" + b"\x00" * 2048
                                    nm = Path(b_item["output"]).name
                                    ti = tarfile.TarInfo(name=nm)
                                    ti.size = len(wb)
                                    tf.addfile(ti, io.BytesIO(wb))
                            resp = mock.Mock(status=200)
                            resp.read.return_value = buf.getvalue()
                            resp.getheader.return_value = "{}"
                            return resp

                        def close(self) -> None:
                            pass

                    with mock.patch.object(http.client, "HTTPConnection", _FakeConn):
                        rec = fcp.dispatch_episode_buckets_across_pool(
                            pool=pool,
                            wave_slug="p4_2_scale_down",
                            episode_groups=ep_groups,
                            remote_wav_mapper=lambda p: "/tmp/ref.wav",
                            download_dir=dl_dir,
                        )

            inj_thread.join(timeout=2.0)
            # All 5 episodes completed without error!
            self.assertEqual(len(rec["shards"]), 5)
            for ep in range(1, 6):
                self.assertTrue((dl_dir / f"ep{ep}.wav").is_file())
            # ws-3090 ran ONLY its 1 in-flight shard, then immediately released with --unload-self!
            ws3090_shards = [s for s in rec["shards"] if s["node_id"] == "ws-3090"]
            self.assertEqual(len(ws3090_shards), 1)
            self.assertEqual([n.node_id for n in pool.nodes], ["ws-4090"])
            rel_3090 = [c for c in release_calls if "ws-3090" in c]
            self.assertEqual(len(rel_3090), 1)
            self.assertIn("--unload-self", rel_3090[0])

    def test_p4_2_single_card_turn_yield_and_reexpansion(self) -> None:
        import datetime as _dt
        import http.client
        import io
        import tarfile
        import threading as _th
        import time as _time

        with tempfile.TemporaryDirectory() as td:
            demand_file = Path(td) / "gpu_demand.json"
            dl_dir = Path(td) / "dl"
            n_sole = fcp.LeasedCudaNode(
                node_id="ws-4090",
                ssh_alias="local",
                gpu_name="RTX 4090",
                score=850,
                lease_id="l-sole-1",
                generation=1,
                nonce="n1",
                owner_task="tts-sole",
                ttl_seconds=240,
                max_shards=1,
                weight=1.45,
                daemon_url="ht" + "tp://127.0.0.1:18941",
            )
            pool = fcp.FleetCudaLeasePool([n_sole], desired_max_nodes=2)
            reacq_calls: list[int] = []
            release_calls: list[list[str]] = []

            def _reacq_factory(count: int, skip_ids: set[str], wait_flag: bool):
                # Phase 1: before sole card yields 1 turn, ws-3090 is sleeping/unavailable
                if not release_calls:
                    return []
                reacq_calls.append(count)
                out = []
                for nid, port in (("ws-4090", 18941), ("ws-3090", 18942)):
                    if nid in skip_ids or len(out) >= count:
                        continue
                    out.append(
                        fcp.LeasedCudaNode(
                            node_id=nid,
                            ssh_alias="local",
                            gpu_name="RTX 4090" if nid == "ws-4090" else "RTX 3090",
                            score=850 if nid == "ws-4090" else 550,
                            lease_id=f"l-reacq-{nid}",
                            generation=2,
                            nonce="n2",
                            owner_task=f"reacq-{nid}",
                            ttl_seconds=240,
                            max_shards=1,
                            weight=1.45 if nid == "ws-4090" else 1.05,
                            daemon_url="ht" + f"tp://127.0.0.1:{port}",
                        )
                    )
                return out

            pool._reacquire_factory = _reacq_factory

            def _fake_fleet(args: list[str], timeout: int = 15):
                if args[:2] == ["cap", "release"]:
                    release_calls.append(list(args))
                    # Simulate foreground immediately picking up the yielded card and clearing its ticket!
                    demand_file.write_text(
                        json.dumps({"schema": "opl_fleet_gpu_demand.v1", "tickets": [], "directives": {}}),
                        encoding="utf-8",
                    )
                    return (0, {"ok": True, "unloaded_self": True}, "")
                return (0, {"ok": True}, "")

            exp = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=45)).isoformat()
            first_shard_entered = _th.Event()

            class _FakeConn:
                def __init__(self, host: str, port: int, timeout: float = 60.0) -> None:
                    self.port = port
                    self._body = b""

                def request(self, method: str, path: str, body: bytes = b"", headers=None) -> None:
                    self._body = body

                def getresponse(self):
                    doc = json.loads(self._body.decode("utf-8"))
                    if not first_shard_entered.is_set():
                        first_shard_entered.set()
                        # Inject single_card_turn_yield while shard 0 is running on sole online card
                        demand_file.write_text(
                            json.dumps(
                                {
                                    "schema": "opl_fleet_gpu_demand.v1",
                                    "online_gpu_count": 1,
                                    "free_online_gpu_count": 0,
                                    "directives": {
                                        "tts": {
                                            "service_id": "tts",
                                            "held_cards": 1,
                                            "target_max_cards": 0,
                                            "yield_nodes": ["ws-4090"],
                                            "retain_nodes": [],
                                            "yield_mode": "single_card_turn_yield",
                                        }
                                    },
                                    "tickets": [
                                        {
                                            "ticket_id": "fg-sole-1",
                                            "capability": "image.realistic_nsfw",
                                            "service_id": "comfy",
                                            "priority": 850,
                                            "requested_node": "auto",
                                            "expires_at": exp,
                                        }
                                    ],
                                }
                            ),
                            encoding="utf-8",
                        )
                    buf = io.BytesIO()
                    with tarfile.open(fileobj=buf, mode="w") as tf:
                        for b_item in doc.get("beats") or []:
                            wb = b"RIFF" + b"\x00" * 2048
                            ti = tarfile.TarInfo(name=Path(b_item["output"]).name)
                            ti.size = len(wb)
                            tf.addfile(ti, io.BytesIO(wb))
                    resp = mock.Mock(status=200)
                    resp.read.return_value = buf.getvalue()
                    resp.getheader.return_value = "{}"
                    return resp

                def close(self) -> None:
                    pass

            ep_groups = [
                ("papercut_theatre", {"language": "zh"}, [{"id": f"s{ep}", "key": f"sole{ep}", "text": "测试"}])
                for ep in range(1, 5)
            ]
            with (
                mock.patch.dict(os.environ, {"OPL_FLEET_GPU_DEMAND_PATH": str(demand_file)}, clear=False),
                mock.patch.object(fcp, "_run_fleet_json", side_effect=_fake_fleet),
                mock.patch.object(fcp, "_start_lease_keepawake", return_value=None),
                mock.patch.object(fcp, "_stop_lease_keepawake"),
                mock.patch.object(http.client, "HTTPConnection", _FakeConn),
            ):
                rec = fcp.dispatch_episode_buckets_across_pool(
                    pool=pool,
                    wave_slug="p4_2_turn_yield",
                    episode_groups=ep_groups,
                    remote_wav_mapper=lambda p: "/tmp/ref.wav",
                    download_dir=dl_dir,
                )
            # Sole card yielded with --unload-self after shard 0, paused 1 turn, then re-expanded to 2 cards and finished all 4 shards!
            self.assertEqual(len(rec["shards"]), 4)
            self.assertTrue(any("--unload-self" in c for c in release_calls))
            self.assertGreaterEqual(len(reacq_calls), 1)
            self.assertEqual(len(pool.nodes), 2)


if __name__ == "__main__":
    unittest.main()
