#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for immutable CUDA TTS container hardening & Bearer auth (2026-12-29)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_pool as pool_mod  # noqa: E402
import tts_daemon as daemon_mod  # noqa: E402
import tts_engine_plugins as plugins_mod  # noqa: E402


class TtsContainerHardeningTests(unittest.TestCase):
    def test_immutable_code_mode_prefers_image_scripts_over_stale_runtime_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stale_rt = Path(tmp) / "runtime"
            (stale_rt / "anchors").mkdir(parents=True)
            (stale_rt / "tts_worker.py").write_text("# stale leftover host script\n", encoding="utf-8")
            (stale_rt / "voxcpm_plugin_worker.py").write_text("# stale voxcpm worker\n", encoding="utf-8")
            (stale_rt / "worker_sub_engines.json").write_text(
                json.dumps({"sub_engines": {"voice_engine": "1.0.0"}}),
                encoding="utf-8",
            )
            anchor_wav = stale_rt / "anchors" / "demo_anchor.wav"
            anchor_wav.write_bytes(b"RIFFdemoWAVE")

            with (
                mock.patch.dict(os.environ, {"OPL_TTS_CONTAINERIZED": "1", "OPL_TTS_IMMUTABLE_CODE": "1"}),
                mock.patch.object(daemon_mod, "CONTAINERIZED", True),
                mock.patch.object(daemon_mod, "IMMUTABLE_CODE", True),
            ):
                daemon_mod._MANIFEST_CACHE.update({"sig": None, "files": {}, "anchors": {}, "digest": ""})
                found = plugins_mod._find_script(stale_rt, "voxcpm_plugin_worker.py")
                self.assertEqual(found, SCRIPTS_DIR / "voxcpm_plugin_worker.py")
                py_path = plugins_mod._build_plugin_pythonpath(stale_rt)
                self.assertEqual(py_path.split(os.pathsep)[0], str(SCRIPTS_DIR))

                se = daemon_mod._load_worker_sub_engines(stale_rt)
                self.assertNotEqual(se.get("voice_engine"), "1.0.0")

                files_sha, anchors_sha, _digest = daemon_mod._compute_runtime_manifest(stale_rt)
                expected_worker_sha = hashlib.sha256((SCRIPTS_DIR / "tts_worker.py").read_bytes()).hexdigest()
                self.assertEqual(files_sha["tts_worker.py"], expected_worker_sha)
                self.assertEqual(anchors_sha["demo_anchor.wav"], hashlib.sha256(b"RIFFdemoWAVE").hexdigest())

    def test_asgi_bearer_guard_allows_lan_healthz_and_protects_post_routes(self) -> None:
        class _DummyPool:
            def health_snapshot_nonblocking(self) -> dict:
                return {"ok": True, "auth_enabled": True}

            def unload(self, force: bool = False) -> dict:
                return {"unloaded": 1, "force": force}

        async def _call_asgi(method: str, path: str, headers: list[tuple[bytes, bytes]] | None = None) -> tuple[int, dict]:
            sent: list[dict] = []

            async def _recv() -> dict:
                return {"type": "http.request", "body": b"", "more_body": False}

            async def _send(msg: dict) -> None:
                sent.append(msg)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": headers or [],
                "client": ("127.0.0.1", 54321),
                "server": ("127.0.0.1", 18940),
            }
            await daemon_mod.ASGI_APP(scope, _recv, _send)
            status = next(m["status"] for m in sent if m["type"] == "http.response.start")
            body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
            return status, json.loads(body.decode("utf-8"))

        with (
            mock.patch.dict(os.environ, {"OPL_TTS_BEARER_TOKEN": "secret-tts-lan-token"}),
            mock.patch.object(daemon_mod, "LAN_ONLY", True),
            mock.patch.object(daemon_mod, "POOL", _DummyPool()),
        ):
            st_h, doc_h = asyncio.run(_call_asgi("GET", "/healthz"))
            self.assertEqual(st_h, 200)
            self.assertTrue(doc_h["ok"])

            st_u1, doc_u1 = asyncio.run(_call_asgi("POST", "/unload"))
            self.assertEqual(st_u1, 401)
            self.assertEqual(doc_u1["error"], "unauthorized")

            st_u2, _ = asyncio.run(_call_asgi("POST", "/unload", [(b"authorization", b"Bearer wrong-tok")]))
            self.assertEqual(st_u2, 401)

            st_u3, doc_u3 = asyncio.run(_call_asgi("POST", "/unload", [(b"authorization", b"Bearer secret-tts-lan-token")]))
            self.assertEqual(st_u3, 200)
            self.assertTrue(doc_u3["ok"])

    def test_fleet_cuda_pool_skips_py_scp_for_immutable_container_and_syncs_only_missing_anchors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            worker_py = SCRIPTS_DIR / "tts_worker.py"
            a_present = tmp_path / "present.wav"
            a_present.write_bytes(b"present-wav-bytes")
            a_missing = tmp_path / "new_anchor.wav"
            a_missing.write_bytes(b"new-anchor-bytes")

            pool_mod._ANCHOR_SYNC_CACHE.clear()
            daemon_health = {
                "runtime_root": "/data/runtime",
                "host_runtime_root": "/home/opsuser/ai/breeze-tts-prod",
                "containerized": True,
                "immutable_code": True,
                "runtime_files_sha256": {"tts_worker.py": "intentionally_different_image_sha"},
                "anchors_sha256": {
                    "present.wav": hashlib.sha256(b"present-wav-bytes").hexdigest(),
                },
            }
            scp_calls: list[list[str]] = []

            def _fake_run(cmd, *args, **kwargs):
                scp_calls.append(list(cmd))
                return mock.MagicMock(returncode=0)

            with (
                mock.patch.object(pool_mod, "_ssh_run", return_value=mock.MagicMock(returncode=0)) as ssh_mock,
                mock.patch.object(pool_mod.subprocess, "run", side_effect=_fake_run),
            ):
                pool_mod._sync_worker_and_anchors(
                    "gpu-worker-ssh",
                    worker_py,
                    {
                        "/ignored/old/path/present.wav": a_present,
                        "/ignored/old/path/new_anchor.wav": a_missing,
                    },
                    daemon_health=daemon_health,
                    daemon_url="http://127.0.0.1:18940",
                )

            self.assertEqual(len(scp_calls), 1)
            self.assertEqual(scp_calls[0][-2], str(a_missing))
            self.assertEqual(scp_calls[0][-1], "gpu-worker-ssh:/home/opsuser/ai/breeze-tts-prod/anchors/new_anchor.wav")
            self.assertEqual(ssh_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
