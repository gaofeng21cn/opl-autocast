#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests verifying tts_daemon & fleet_cuda_pool worker_sub_engines version fencing and hot-reload."""
from __future__ import annotations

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
import tts_daemon as td_mod


class TestTtsFencingAndHotReload(unittest.TestCase):
    def test_semver_fencing_and_account_override_resolution(self) -> None:
        have = {"voice_engine": "3.0.0", "subtitle_engine": "2.6.0", "asset_engine:example-pack": "1.4.0"}
        self.assertEqual(td_mod.check_version_fencing(have, {"voice_engine": "3.0", "subtitle_engine": "2.6.0"}), [])
        lag = td_mod.check_version_fencing(have, {"voice_engine": "3.1.0"})
        self.assertEqual(len(lag), 1)
        self.assertEqual(lag[0]["engine"], "voice_engine")
        self.assertTrue(fcp.sub_engines_satisfy(have, {"voice_engine": "3.0.0"}))
        self.assertFalse(fcp.sub_engines_satisfy(have, {"voice_engine": "3.1.0"}))
        self.assertTrue(fcp.sub_engines_satisfy({}, None))

    def test_mtime_reactive_sub_engines_and_409_fencing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            se_path = rt / "worker_sub_engines.json"
            se_path.write_text(json.dumps({"sub_engines": {"voice_engine": "2.8.1"}}), encoding="utf-8")
            pool = td_mod.BreezeWorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=rt / "tts_worker.py",
                venv_py=Path(sys.executable),
                max_workers=1,
                max_batch_size=8,
                idle_unload_sec=600.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                runs_ttl_hours=24.0,
                runs_max_gib=4.0,
                device="mps",
            )
            td_mod.POOL = pool
            try:
                snap1 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap1["voice_engine"], "3.0.0")
                self.assertEqual(snap1["tts_backend"], "breeze_tts_2")
                self.assertEqual(snap1["device"], "mps")
                self.assertEqual(snap1["sub_engines"]["voice_engine"], "2.8.1")

                with self.assertRaises(HTTPException) as ctx:
                    td_mod._synthesize_shard_sync({"required_sub_engines": {"voice_engine": "3.0.0"}, "beats": []}, "json", 0.0)
                self.assertEqual(ctx.exception.status_code, 409)

                time.sleep(0.01)
                se_path.write_text(json.dumps({"sub_engines": {"voice_engine": "3.0.0"}}), encoding="utf-8")
                snap2 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap2["sub_engines"]["voice_engine"], "3.0.0")
            finally:
                pool.shutdown()
                td_mod.POOL = None

    def test_manifest_change_reaps_stale_subprocess_and_spawns_fresh_pid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            fake_worker = rt / "tts_worker.py"
            fake_worker.write_text(
                "import json, os, sys\n"
                "CODE_TAG = 'v1'\n"
                "print(json.dumps({'event': 'ready', 'pid': os.getpid(), 'tag': CODE_TAG}), flush=True)\n"
                "for line in sys.stdin:\n"
                "    req = json.loads(line)\n"
                "    if req.get('cmd') == 'shutdown':\n"
                "        break\n"
                "    print(json.dumps({'event': 'done', 'req_id': req.get('req_id'), 'receipt': {'ok': True, 'tag': CODE_TAG, 'outputs': []}}), flush=True)\n",
                encoding="utf-8",
            )
            pool = td_mod.BreezeWorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=fake_worker,
                venv_py=Path(sys.executable),
                max_workers=1,
                max_batch_size=8,
                idle_unload_sec=600.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                runs_ttl_hours=24.0,
                runs_max_gib=4.0,
                device="mps",
            )
            try:
                slot1, spawned1 = pool.acquire_slot(wait_timeout=10.0)
                self.assertTrue(spawned1)
                pid1 = slot1.pid
                r1 = slot1.send_and_recv({"cmd": "synthesize", "job": {}}, timeout=5.0)
                self.assertEqual(r1["receipt"]["tag"], "v1")
                pool.release_slot(slot1, failed=False)

                slot1b, spawned1b = pool.acquire_slot(wait_timeout=10.0)
                self.assertFalse(spawned1b)
                self.assertEqual(slot1b.pid, pid1)
                pool.release_slot(slot1b, failed=False)

                time.sleep(0.02)
                fake_worker.write_text(fake_worker.read_text(encoding="utf-8").replace("CODE_TAG = 'v1'", "CODE_TAG = 'v2_hot'"), encoding="utf-8")
                slot2, spawned2 = pool.acquire_slot(wait_timeout=10.0)
                self.assertTrue(spawned2)
                self.assertNotEqual(slot2.pid, pid1)
                r2 = slot2.send_and_recv({"cmd": "synthesize", "job": {}}, timeout=5.0)
                self.assertEqual(r2["receipt"]["tag"], "v2_hot")
                pool.release_slot(slot2, failed=False)
            finally:
                pool.shutdown()

    def test_local_sync_respects_daemon_health_runtime_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wb = base / "wb"
            scripts = wb / "scripts"
            scripts.mkdir(parents=True)
            worker_py = scripts / "tts_worker.py"
            worker_py.write_text("# worker\n", encoding="utf-8")
            (wb / "worker_sub_engines.json").write_text(json.dumps({"sub_engines": {"voice_engine": "3.0.0"}}), encoding="utf-8")
            custom_rt = base / "custom-local-rt"
            custom_rt.mkdir()
            (custom_rt / "worker_sub_engines.json").write_text(json.dumps({"sub_engines": {"voice_engine": "2.8.1"}}), encoding="utf-8")
            fcp._sync_worker_and_anchors("local", worker_py, {}, daemon_health={"runtime_root": str(custom_rt)}, daemon_url=None)
            synced = json.loads((custom_rt / "worker_sub_engines.json").read_text(encoding="utf-8"))
            self.assertEqual(synced["sub_engines"]["voice_engine"], "3.0.0")


if __name__ == "__main__":
    unittest.main()
