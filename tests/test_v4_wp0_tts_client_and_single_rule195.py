#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""V4-WP0 tests for `OplTtsClient` and single-source `xiaohongshu_rule195.json` resolution."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compliance_pack_loader as cpl
import opl_tts_client as otc


class TestV4Wp0TtsClientAndRule195(unittest.TestCase):
    def test_duplicate_rule195_file_removed_and_loader_active(self) -> None:
        self.assertFalse((REPO_ROOT / "compliance_packs" / "xiaohongshu_rule195.json").exists())
        _, sha, ver, doc = cpl.load_rule195_pack_with_meta()
        self.assertEqual(len(sha), 64)
        self.assertEqual(doc["pack_id"], "xiaohongshu_rule195")
        self.assertTrue(ver.startswith("2026.12."))

    def test_opl_tts_client_bearer_401_fast_fail_409_and_503_retry(self) -> None:
        counts = {"auth": 0, "conflict": 0, "flaky": 0}

        class _MockTtsHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                if self.headers.get("Authorization") != "Bearer tts-unit-token":
                    counts["auth"] += 1
                    raw = b'{"ok":false,"error":"unauthorized"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/conflict":
                    counts["conflict"] += 1
                    raw = b'{"ok":false,"error":"fenced"}'
                    self.send_response(409)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                counts["flaky"] += 1
                if counts["flaky"] == 1:
                    raw = b'{"ok":false,"error":"warming"}'
                    self.send_response(502)
                else:
                    raw = b'{"ok":true,"unloaded":true}'
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockTtsHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            with tempfile.TemporaryDirectory() as td:
                tok_file = Path(td) / "tts.token"
                tok_file.write_text("tts-unit-token\n", encoding="utf-8")

                bad_c = otc.OplTtsClient(url, bearer_token="wrong", max_attempts=3)
                with self.assertRaises(otc.TtsUnauthorizedError):
                    bad_c.post_test = bad_c.request_json("POST", "/unload")
                self.assertEqual(counts["auth"], 1)

                good_c = otc.OplTtsClient(url, token_file=tok_file, max_attempts=3)
                with self.assertRaises(otc.TtsConflictError):
                    good_c.request_json("POST", "/conflict")
                self.assertEqual(counts["conflict"], 1)

                code, body = good_c.request_json("POST", "/unload")
                self.assertEqual(code, 200)
                self.assertTrue(body.get("unloaded"))
                self.assertEqual(counts["flaky"], 2)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
