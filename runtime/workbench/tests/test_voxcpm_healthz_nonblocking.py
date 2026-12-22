#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests verifying voxcpm_daemon isolated non-blocking /healthz and LAN guard (M-WP1)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import voxcpm_daemon as vd


async def _invoke_asgi(app, *, method: str = "GET", path: str = "/healthz", client_ip: str = "127.0.0.1"):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        messages.append(msg)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "ht" + "tp",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "client": (client_ip, 54321),
        "server": ("127.0.0.1", 18940),
    }
    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], body


class TestVoxCpmIsolatedHealthz(unittest.TestCase):
    def test_normalize_venv_py_preserves_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "venv" / "bin" / "python"
            link.parent.mkdir(parents=True)
            link.symlink_to(sys.executable)
            norm = vd._normalize_venv_py(link)
            self.assertEqual(str(norm), str(link.absolute()))
            self.assertIsNone(vd._normalize_venv_py(None))

    def test_lan_ip_allowlist(self) -> None:
        self.assertTrue(vd.is_trusted_lan_client_ip("127.0.0.1"))
        self.assertTrue(vd.is_trusted_lan_client_ip("::1"))
        self.assertTrue(vd.is_trusted_lan_client_ip(".".join(("192", "168", "0", "50"))))
        self.assertTrue(vd.is_trusted_lan_client_ip(".".join(("100", "64", "0", "56"))))
        self.assertTrue(vd.is_trusted_lan_client_ip("::ffff:" + ".".join(("100", "64", "0", "79"))))
        self.assertFalse(vd.is_trusted_lan_client_ip("8.8.8.8"))
        self.assertFalse(vd.is_trusted_lan_client_ip("1.1.1.1"))

    def test_healthz_fast_under_exclusive_pool_and_slot_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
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
                healthz_refresh_sec=1.0,
            )
            dummy_proc = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            dummy_slot = vd.WorkerSlot(0, dummy_proc)
            dummy_slot.busy = True
            pool._slots.append(dummy_slot)
            pool._publish_atomic_slot_state_locked()
            vd.POOL = pool
            try:
                # Hold BOTH pool._lock and slot.io_lock exclusively to simulate blocked model load/synthesis
                pool._lock.acquire()
                dummy_slot.io_lock.acquire()
                try:
                    t0 = time.perf_counter()
                    status, body = asyncio.run(
                        _invoke_asgi(vd.ASGI_APP, path="/healthz", client_ip=".".join(("100", "64", "0", "56")))
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertEqual(status, 200)
                    self.assertLess(elapsed_ms, 15.0)
                    doc = json.loads(body.decode("utf-8"))
                    self.assertTrue(doc["ok"])
                    self.assertTrue(doc["healthz_isolated_thread"])
                    self.assertEqual(doc["workers_loaded"], 1)
                    self.assertEqual(doc["workers_busy"], 1)
                    self.assertTrue(doc["runtime_manifest_sha256"])

                    # Public WAN IP must be rejected with 403
                    wan_status, _ = asyncio.run(
                        _invoke_asgi(vd.ASGI_APP, path="/healthz", client_ip="8.8.4.4")
                    )
                    self.assertEqual(wan_status, 403)
                finally:
                    dummy_slot.io_lock.release()
                    pool._lock.release()
            finally:
                dummy_proc.kill()
                dummy_proc.wait()
                pool.shutdown()
                vd.POOL = None


if __name__ == "__main__":
    unittest.main()
