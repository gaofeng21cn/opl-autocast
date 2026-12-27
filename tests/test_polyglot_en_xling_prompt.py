from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "runtime/workbench/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import render_narration as rn  # noqa: E402
import tts_worker as vw  # noqa: E402


class TestPolyglotEnXlingPrompt(unittest.TestCase):
    def test_tts_worker_empty_beat_prompt_text_falls_back_to_job_prompt_text(self) -> None:
        job = {
            "language": "zh-mul",
            "reference": "/tmp/anchor_zh.wav",
            "prompt_text": "中文锚点参考文本",
            "runtime_profile": {},
        }
        beat = {
            "id": "B02_s1",
            "lang": "en",
            "text": "One vertical spit united four continents.",
            "prompt_text": "",
        }
        req = vw._resolve_beat_request(beat, job, runtime_root=Path("/tmp"))
        self.assertEqual(req["synthesis_mode"], "cross_lingual_edit")
        self.assertEqual(req["ref_text"], "中文锚点参考文本")
        self.assertTrue(req["ref_audio_path"].endswith("anchor_zh.wav"))

    def test_render_narration_preserves_prompt_text_for_en_segment_in_polyglot_beat(self) -> None:
        captured: list[dict] = []

        class _CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/healthz"):
                    raw = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_error(404)

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(clen)
                captured.append(json.loads(body.decode("utf-8")))
                raw = b'{"ok":false,"detail":"sentinel_stop_after_capture"}'
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _CaptureHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                anc = root / "anchor.wav"
                anc.write_bytes(b"RIFFfake")
                nar_p = root / "narration.json"
                nar_p.write_text(
                    json.dumps(
                        {
                            "language": "zh-mul",
                            "style_id": "papercut_theatre",
                            "beats": [
                                {
                                    "id": "B01",
                                    "segments": [
                                        {"id": "s1", "lang": "zh", "text": "先听一句中文开场。"},
                                        {"id": "s2", "lang": "en", "text": "Hello from Istanbul street slang."},
                                        {"id": "s3", "lang": "ja", "text": "これは日本語のテストです。"},
                                    ],
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                fake_author = {
                    "voice": {
                        "preferred_backend_definition": "breeze_tts_2",
                        "reference_audio": str(anc),
                        "prompt_wav_path": str(anc),
                        "prompt_text": "中文锚点参考文本",
                        "language": "zh",
                        "direction": "Warm male narrator",
                    }
                }
                fake_backends = {
                    "audio": {
                        "breeze_tts_2": {
                            "definition": "breeze_tts_2",
                            "root": str(root),
                            "model_root": str(root),
                            "runtime_profile": {"pace_guard": True, "prompt_only_continuation": True},
                        }
                    }
                }
                env_patch = {
                    "OPL_LOCAL_TTS_PORT": str(port),
                    "OPL_DISABLE_LOCAL_TTS_DAEMON": "0",
                    "OPL_TTS_NO_SUBPROCESS_FALLBACK": "1",
                }
                with (
                    mock.patch.object(rn, "load_author_profile", return_value=({}, fake_author)),
                    mock.patch.object(rn, "load_backend_profile", return_value=({}, fake_backends)),
                    mock.patch.object(rn, "select_audio_backend", return_value="breeze_tts_2"),
                    mock.patch.dict(os.environ, env_patch, clear=False),
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        rn.synthesize(root, nar_p, root / "out", skip_text_guard=True)
                    self.assertIn("sentinel_stop_after_capture", str(ctx.exception))

            self.assertEqual(len(captured), 1)
            payload = captured[0]
            self.assertEqual(payload.get("prompt_text"), "中文锚点参考文本")
            by_lang = {b["lang"]: b for b in payload["beats"]}
            # English segment must NOT have prompt_text cleared to ""
            self.assertNotIn("prompt_text", by_lang["en"])
            en_rt = by_lang["en"].get("runtime_profile") or {}
            self.assertFalse(en_rt.get("pace_guard"))
            self.assertFalse(en_rt.get("prompt_only_continuation"))
            # Japanese polyglot segment retains existing clear behavior
            self.assertEqual(by_lang["ja"].get("prompt_text"), "")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_render_narration_preserves_prompt_text_for_pure_en_episode(self) -> None:
        captured: list[dict] = []

        class _CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                raw = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length") or "0")
                captured.append(json.loads(self.rfile.read(clen).decode("utf-8")))
                raw = b'{"ok":false,"detail":"sentinel_stop_after_capture"}'
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _CaptureHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                anc = root / "anchor.wav"
                anc.write_bytes(b"RIFFfake")
                nar_p = root / "narration.json"
                nar_p.write_text(
                    json.dumps(
                        {
                            "language": "en",
                            "style_id": "papercut_theatre_en",
                            "beats": [{"id": "B01", "text": "Pure English episode check."}],
                        }
                    ),
                    encoding="utf-8",
                )
                fake_author = {
                    "voice": {
                        "preferred_backend_definition": "breeze_tts_2",
                        "reference_audio": str(anc),
                        "prompt_wav_path": str(anc),
                        "prompt_text": "中文锚点参考文本",
                        "language": "zh",
                        "direction": "Warm male narrator",
                    }
                }
                fake_backends = {
                    "audio": {
                        "breeze_tts_2": {
                            "definition": "breeze_tts_2",
                            "root": str(root),
                            "model_root": str(root),
                            "runtime_profile": {},
                        }
                    }
                }
                env_patch = {
                    "OPL_LOCAL_TTS_PORT": str(port),
                    "OPL_DISABLE_LOCAL_TTS_DAEMON": "0",
                    "OPL_TTS_NO_SUBPROCESS_FALLBACK": "1",
                }
                with (
                    mock.patch.object(rn, "load_author_profile", return_value=({}, fake_author)),
                    mock.patch.object(rn, "load_backend_profile", return_value=({}, fake_backends)),
                    mock.patch.object(rn, "select_audio_backend", return_value="breeze_tts_2"),
                    mock.patch.dict(os.environ, env_patch, clear=False),
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        rn.synthesize(root, nar_p, root / "out", skip_text_guard=True)
                    self.assertIn("sentinel_stop_after_capture", str(ctx.exception))

            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0].get("prompt_text"), "中文锚点参考文本")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
