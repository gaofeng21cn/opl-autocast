#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests verifying voxcpm_daemon & fleet_cuda_pool worker_sub_engines version fencing and manifest-fenced subprocess hot-reload."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from fastapi import HTTPException

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_pool as fcp
import voxcpm_daemon as vd


class TestVoxCpmFencingAndHotReload(unittest.TestCase):
    def test_semver_fencing_and_account_override_resolution(self) -> None:
        have = {
            "voice_engine": "2.5.0",
            "subtitle_engine": "2.6.0",
            "asset_engine": "2.1.0",
            "asset_engine:example-pack": "1.4.0",
        }
        self.assertEqual(
            vd.check_version_fencing(have, {"voice_engine": "2.5", "subtitle_engine": "2.6.0"}),
            [],
        )
        self.assertEqual(
            vd.check_version_fencing(have, {"asset_engine:example-pack": "1.4.0"}),
            [],
        )
        lag = vd.check_version_fencing(have, {"subtitle_engine": "2.7.0"})
        self.assertEqual(len(lag), 1)
        self.assertEqual(lag[0]["engine"], "subtitle_engine")
        self.assertTrue(fcp.sub_engines_satisfy(have, {"voice_engine": "2.5.0", "subtitle_engine": "2.6.0"}))
        self.assertFalse(fcp.sub_engines_satisfy(have, {"voice_engine": "2.6.0"}))
        self.assertFalse(fcp.sub_engines_satisfy({}, {"voice_engine": "2.5.0"}))
        self.assertTrue(fcp.sub_engines_satisfy({}, None))

    def test_mtime_reactive_sub_engines_and_409_synthesize_fencing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            se_path = rt / "worker_sub_engines.json"
            se_path.write_text(
                json.dumps({"sub_engines": {"voice_engine": "2.4.0", "subtitle_engine": "2.5.0"}}),
                encoding="utf-8",
            )
            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                device="mps",
                max_workers=1,
                optimize=False,
                idle_unload_sec=600.0,
                max_temp_c=82,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=0.5,
            )
            vd.POOL = pool
            try:
                snap1 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap1["runtime_root"], str(rt))
                self.assertEqual(snap1["sub_engines"]["voice_engine"], "2.4.0")
                self.assertEqual(snap1["owned_sub_engines"], {"voice_engine": "2.4.0"})
                self.assertTrue(snap1["subprocess_mode"])
                self.assertEqual(snap1["hot_reload_protocol"], "manifest_pgid_respawn_v1")

                with self.assertRaises(HTTPException) as ctx:
                    vd._synthesize_shard_sync(
                        {
                            "required_sub_engines": {"voice_engine": "2.5.0"},
                            "beats": [{"key": "b1", "text": "hello"}],
                        },
                        "json",
                    )
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertEqual(ctx.exception.detail["error"], "version_fenced")

                # Update worker_sub_engines.json on disk -> hot-reloaded immediately without daemon restart
                time.sleep(0.01)
                se_path.write_text(
                    json.dumps({"sub_engines": {"voice_engine": "2.5.0", "subtitle_engine": "2.6.0"}}),
                    encoding="utf-8",
                )
                snap2 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap2["sub_engines"]["voice_engine"], "2.5.0")
                self.assertEqual(snap2["owned_sub_engines"], {"voice_engine": "2.5.0"})
                self.assertEqual(snap2["sub_engines"]["subtitle_engine"], "2.6.0")
            finally:
                pool.shutdown()
                vd.POOL = None

    def test_manifest_change_reaps_stale_subprocess_and_spawns_fresh_pid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            fake_worker = rt / "voxcpm_worker.py"
            fake_worker.write_text(
                "import json, os, sys\n"
                "CODE_TAG = 'v1'\n"
                "print(json.dumps({'event': 'ready', 'pid': os.getpid(), 'tag': CODE_TAG}), flush=True)\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    if req.get('cmd') == 'shutdown':\n"
                "        break\n"
                "    print(json.dumps({'receipt': {'ok': True, 'tag': CODE_TAG, 'pid': os.getpid(), 'outputs': []}}), flush=True)\n",
                encoding="utf-8",
            )
            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=fake_worker,
                venv_py=Path(sys.executable),
                device="mps",
                max_workers=1,
                optimize=False,
                idle_unload_sec=600.0,
                max_temp_c=82,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=0.5,
            )
            try:
                slot1, spawned1 = pool.acquire_slot(wait_timeout=10.0)
                self.assertTrue(spawned1)
                pid1 = slot1.pid
                r1 = slot1.send_and_recv({"cmd": "synthesize", "job": {}}, timeout=5.0)
                self.assertEqual(r1["receipt"]["tag"], "v1")
                pool.release_slot(slot1, failed=False)

                # Same manifest -> reuses warm subprocess
                slot1b, spawned1b = pool.acquire_slot(wait_timeout=10.0)
                self.assertFalse(spawned1b)
                self.assertEqual(slot1b.pid, pid1)
                pool.release_slot(slot1b, failed=False)

                # Modify voxcpm_worker.py on disk -> next acquire_slot reaps old PID and spawns fresh PID with v2!
                time.sleep(0.02)
                fake_worker.write_text(
                    fake_worker.read_text(encoding="utf-8").replace("CODE_TAG = 'v1'", "CODE_TAG = 'v2_hot'"),
                    encoding="utf-8",
                )
                slot2, spawned2 = pool.acquire_slot(wait_timeout=10.0)
                self.assertTrue(spawned2)
                self.assertNotEqual(slot2.pid, pid1)
                r2 = slot2.send_and_recv({"cmd": "synthesize", "job": {}}, timeout=5.0)
                self.assertEqual(r2["receipt"]["tag"], "v2_hot")
                self.assertEqual(pool.health_snapshot_nonblocking()["hot_reloads"], 1)

                # Ephemeral release terminates slot2 immediately so next acquire spawns slot3
                pid2 = slot2.pid
                pool.release_slot(slot2, failed=False, ephemeral=True)
                self.assertEqual(pool.health_snapshot_nonblocking()["workers_loaded"], 0)
                slot3, spawned3 = pool.acquire_slot(wait_timeout=10.0)
                self.assertTrue(spawned3)
                self.assertNotEqual(slot3.pid, pid2)
                pool.release_slot(slot3, failed=False)
            finally:
                pool.shutdown()

    def test_local_sync_respects_daemon_health_runtime_root_and_writes_manifest_last(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wb = base / "wb"
            scripts = wb / "scripts"
            scripts.mkdir(parents=True)
            worker_py = scripts / "voxcpm_worker.py"
            worker_py.write_text("# worker\n", encoding="utf-8")
            (wb / "worker_sub_engines.json").write_text(
                json.dumps({"sub_engines": {"voice_engine": "2.7.0"}}),
                encoding="utf-8",
            )
            custom_rt = base / "custom-local-rt"
            custom_rt.mkdir()
            (custom_rt / "worker_sub_engines.json").write_text(
                json.dumps({"sub_engines": {"voice_engine": "2.5.0"}}),
                encoding="utf-8",
            )
            fcp._sync_worker_and_anchors(
                "local",
                worker_py,
                {},
                daemon_health={"runtime_root": str(custom_rt)},
                daemon_url=None,
            )
            synced = json.loads((custom_rt / "worker_sub_engines.json").read_text(encoding="utf-8"))
            self.assertEqual(synced["sub_engines"]["voice_engine"], "2.7.0")


if __name__ == "__main__":
    unittest.main()
