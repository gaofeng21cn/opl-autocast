#!/usr/bin/env python3
"""Regression tests for Breeze TTS 2 proxy fail-closed fallback blocking and backend mode guards."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_router as fcr  # noqa: E402
import render_narration as rn  # noqa: E402
import tts_backends as tb  # noqa: E402


class _FakeHTTPResp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body


class _FakeHTTPConn:
    shard_status = 500
    shard_body = b'{"detail":"simulated remote 500"}'
    connect_exc: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float = 3.0) -> None:
        self._last_path = ""

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None) -> None:
        if self.connect_exc is not None:
            raise self.connect_exc
        self._last_path = path

    def getresponse(self) -> _FakeHTTPResp:
        if self._last_path.startswith("/healthz"):
            return _FakeHTTPResp(200, b'{"ok":true,"runtime_root":"/tmp"}')
        return _FakeHTTPResp(self.shard_status, self.shard_body)

    def close(self) -> None:
        return None


def _run_synthesize_fixture(env_overrides: dict[str, str], fake_conn_cls: type[_FakeHTTPConn]) -> list[list[str]]:
    sub_calls: list[list[str]] = []

    def _fake_sub_run(cmd, *args, **kwargs):
        sub_calls.append(list(map(str, cmd)))
        if "--job" in cmd:
            job_p = Path(cmd[cmd.index("--job") + 1])
            job = json.loads(job_p.read_text(encoding="utf-8"))
            for jb in job.get("beats") or []:
                out_p = Path(jb["output"])
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        return subprocess.CompletedProcess(cmd, 0)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        model_dir = root / "model"
        model_dir.mkdir()
        (model_dir / "config.json").write_text("{}", encoding="utf-8")
        ref_wav = root / "ref.wav"
        ref_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        nar_p = root / "narration.json"
        nar_p.write_text(json.dumps({"beats": [{"id": "b1", "text": "测试一句话。", "tts_text": "测试一句话。"}]}), encoding="utf-8")
        out_dir = root / "audio"
        out_dir.mkdir()
        fake_author = {"voice": {"backend": "breeze_tts_2", "reference_audio": str(ref_wav), "language": "zh", "direction": "自然"}}
        fake_backends = {
            "audio": {
                "breeze_tts_2": {
                    "definition": "breeze_tts_2",
                    "root": str(root),
                    "model_root": str(model_dir),
                    "python": sys.executable,
                    "runtime_profile": {},
                }
            }
        }
        clean_env = {
            "OPL_DISABLE_LOCAL_TTS_DAEMON": "0",
            "OPL_LOCAL_TTS_PORT": "18940",
            "OPL_BILI_DUAL_CUDA_PROXY_ACTIVE": "0",
            "OPL_FLEET_CUDA_PROXY_ACTIVE": "0",
            "OPL_TTS_NO_SUBPROCESS_FALLBACK": "0",
            "OPL_AUTO_FLEET_CUDA": "0",
        }
        clean_env.update(env_overrides)
        import http.client
        with (
            mock.patch.dict(os.environ, clean_env, clear=False),
            mock.patch.object(fcr, "auto_fleet_cuda_proxy_scope", return_value=contextlib.nullcontext(None)),
            mock.patch.object(http.client, "HTTPConnection", fake_conn_cls),
            mock.patch.object(rn.subprocess, "run", side_effect=_fake_sub_run),
            mock.patch.object(rn, "load_author_profile", return_value=(None, fake_author)),
            mock.patch.object(rn, "load_backend_profile", return_value=(None, fake_backends)),
            mock.patch.object(rn, "select_audio_backend", return_value="breeze_tts_2"),
            mock.patch.object(rn, "expand", side_effect=lambda x: dict(x)),
            mock.patch.object(rn, "resolve_voice_style_profile", return_value=None),
            mock.patch.object(rn, "validate_narration_beats", return_value={"errors": [], "warnings": []}),
        ):
            try:
                rn.synthesize(root, nar_p, out_dir, force=True, rolling_continuation=False)
            except Exception as exc:
                if "local subprocess fallback blocked" in str(exc):
                    raise
                if not sub_calls:
                    raise
    return sub_calls


class TestTtsFailClosedAndBackendGuard(unittest.TestCase):
    def test_proxy_port_http_500_blocks_local_subprocess_fallback(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        with self.assertRaises(RuntimeError) as ctx:
            _run_synthesize_fixture({"OPL_LOCAL_TTS_PORT": "28941"}, _Conn500)
        self.assertIn("local subprocess fallback blocked", str(ctx.exception))

    def test_default_port_with_no_subprocess_fallback_env_fails_closed(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        with self.assertRaises(RuntimeError) as ctx:
            _run_synthesize_fixture({"OPL_LOCAL_TTS_PORT": "18940", "OPL_TTS_NO_SUBPROCESS_FALLBACK": "1"}, _Conn500)
        self.assertIn("local subprocess fallback blocked", str(ctx.exception))

    def test_default_port_without_proxy_allows_tts_worker_fallback(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        sub_calls = _run_synthesize_fixture({"OPL_LOCAL_TTS_PORT": "18940"}, _Conn500)
        self.assertTrue(any("tts_worker.py" in " ".join(c) for c in sub_calls), f"expected fallback call, got {sub_calls}")

    def test_cantonese_instruction_cfg_hard_rejected(self) -> None:
        with self.assertRaises(ValueError):
            tb.validate_breeze_request_mode({
                "synthesis_mode": "two_turn",
                "language": "yue",
                "guidance_scale": 4.0,
                "instruction": "Speak Cantonese",
                "two_turn_anchor_pair": [{"wav": "a.wav", "text": "甲"}, {"wav": "b.wav", "text": "乙"}],
            })


if __name__ == "__main__":
    unittest.main()
