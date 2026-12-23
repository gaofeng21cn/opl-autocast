#!/usr/bin/env python3
"""Unit tests for the zero-GPU OpenAI-compatible HTTP TTS backend."""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import struct
import sys
import threading
import unittest
from unittest import mock
import wave

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tts_backends as tb


def _make_sine_wav_bytes(sr: int = 24000, dur_sec: float = 0.25, freq: float = 440.0) -> bytes:
    n_samples = int(sr * dur_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n_samples):
            val = int(0.35 * 32767.0 * math.sin(2.0 * math.pi * freq * i / sr))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


class OpenAICompatTTSBackendTests(unittest.TestCase):
    def test_probe_and_auto_resolution_without_gpu(self) -> None:
        with mock.patch.dict(os.environ, {"OPL_TTS_API_URL": "https://tts.example.test/v1/audio/speech"}, clear=False):
            probe = {
                "available_backends": ["openai_compat"],
                "modules_detected": {},
                "capabilities": {"openai_compat": {"ready": True, "missing_wheels": []}},
            }
            req, eff, fb = tb.resolve_effective_tts_backend("auto", device="cpu", probe=probe)
            self.assertEqual((req, eff, fb), ("auto", "openai_compat", None))
            req2, eff2, fb2 = tb.resolve_effective_tts_backend("openai_compat", device="cpu", probe=probe)
            self.assertEqual((req2, eff2, fb2), ("openai_compat", "openai_compat", None))

    def test_generate_candidates_and_wave_selector(self) -> None:
        wav_bytes = _make_sine_wav_bytes()
        seen: list[dict[str, object]] = []

        class MockTTSHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:  # noqa: D401
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen.append({"auth": self.headers.get("Authorization"), "body": body})
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_bytes)))
                self.end_headers()
                self.wfile.write(wav_bytes)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockTTSHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            backend = tb.OpenAICompatTTSBackend(
                api_url=f"http://127.0.0.1:{port}/v1/audio/speech",
                api_key="test-key",
                model="tts-1",
                voice="nova",
            )
            cache = backend.build_prompt_cache(prompt_text="intro")
            self.assertEqual(cache["mode"], "cloud_api")

            best = tb.select_best_candidate_from_waves(
                backend=backend,
                target_text="Hello cloud world.",
                prompt_cache=cache,
                base_seed=42,
                base_cfg=2.0,
                max_attempts=2,
                batch_width=1,
                base_settings={},
                eval_fn=lambda wav: (0.0, {"len": len(wav)}, []),
            )
            penalty, audio, _stats, _reasons, attempts, _feat, waves = best
            self.assertEqual(penalty, 0.0)
            self.assertEqual(attempts, 1)
            self.assertEqual(waves, 1)
            self.assertEqual(backend.sample_rate, 24000)
            self.assertGreater(len(audio), 4000)
            self.assertEqual(seen[0]["auth"], "Bearer test-key")
            self.assertEqual(seen[0]["body"]["voice"], "nova")
            self.assertEqual(seen[0]["body"]["response_format"], "wav")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
