#!/usr/bin/env python3
"""Regression tests for VoxCPM proxy fail-closed fallback blocking, macOS job lock, and MLX cache limits."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_router as fcr  # noqa: E402
import render_narration as rn  # noqa: E402
import tts_backends as tb  # noqa: E402
import voxcpm_worker as vw  # noqa: E402


class _FakeHTTPResp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body


class _FakeHTTPConn:
    """Stub HTTPConnection simulating `/healthz` OK and configurable `/synthesize-shard` response."""

    shard_status = 500
    shard_body = b'{"detail":"simulated remote 500"}'
    connect_exc: Exception | None = None

    def __init__(self, host: str, port: int, timeout: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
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
    """Invoke `rn.synthesize` up to the VoxCPM daemon/subprocess dispatch boundary using minimal fixtures."""
    sub_calls: list[list[str]] = []

    def _fake_sub_run(cmd, *args, **kwargs):
        sub_calls.append(list(map(str, cmd)))
        # Simulate worker producing the requested staging output so `synthesize` can proceed or raise cleanly.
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
        fake_author = {
            "voice": {
                "backend": "voxcpm_2",
                "reference_audio": str(ref_wav),
                "language": "zh",
                "direction": "自然",
            }
        }
        fake_backends = {
            "audio": {
                "voxcpm_2": {
                    "definition": "voxcpm_2",
                    "root": str(root),
                    "model_root": str(model_dir),
                    "python": sys.executable,
                    "runtime_profile": {"normalize": False},
                }
            }
        }
        clean_env = {
            "OPL_DISABLE_LOCAL_VOXCPM_DAEMON": "0",
            "OPL_LOCAL_VOXCPM_PORT": "18940",
            "OPL_BILI_DUAL_CUDA_PROXY_ACTIVE": "0",
            "OPL_FLEET_CUDA_PROXY_ACTIVE": "0",
            "OPL_VOXCPM_NO_SUBPROCESS_FALLBACK": "0",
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
            mock.patch.object(rn, "select_audio_backend", return_value="voxcpm_2"),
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


class TestVoxcpmFailClosedAndMpsGuard(unittest.TestCase):
    def test_proxy_port_http_500_blocks_local_subprocess_fallback(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        with self.assertRaises(RuntimeError) as ctx:
            _run_synthesize_fixture({"OPL_LOCAL_VOXCPM_PORT": "28941"}, _Conn500)
        self.assertIn("local subprocess fallback blocked", str(ctx.exception))
        self.assertIn("28941", str(ctx.exception))

    def test_proxy_port_connect_error_blocks_local_subprocess_fallback(self) -> None:
        class _ConnRefused(_FakeHTTPConn):
            connect_exc = ConnectionRefusedError("proxy down")

        with self.assertRaises(RuntimeError) as ctx:
            _run_synthesize_fixture({"OPL_LOCAL_VOXCPM_PORT": "28942"}, _ConnRefused)
        self.assertIn("local subprocess fallback blocked", str(ctx.exception))
        self.assertIn("ConnectionRefusedError", str(ctx.exception))

    def test_default_port_with_no_subprocess_fallback_env_fails_closed(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        with self.assertRaises(RuntimeError) as ctx:
            _run_synthesize_fixture(
                {"OPL_LOCAL_VOXCPM_PORT": "18940", "OPL_VOXCPM_NO_SUBPROCESS_FALLBACK": "1"},
                _Conn500,
            )
        self.assertIn("local subprocess fallback blocked", str(ctx.exception))

    def test_default_port_without_proxy_still_allows_subprocess_fallback(self) -> None:
        class _Conn500(_FakeHTTPConn):
            shard_status = 500
            connect_exc = None

        sub_calls = _run_synthesize_fixture({"OPL_LOCAL_VOXCPM_PORT": "18940"}, _Conn500)
        self.assertTrue(any("voxcpm_worker.py" in " ".join(c) for c in sub_calls), f"expected fallback call, got {sub_calls}")

    def test_local_darwin_voxcpm_job_lock_is_exclusive_and_non_truncating(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS-only flock guard")
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "mps.lock"
            lp.write_text("keep-me\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"OPL_LOCAL_VOXCPM_LOCK_DISABLED": "0"}, clear=False):
                with vw._local_darwin_voxcpm_job_lock(lp):
                    fd2 = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
                    try:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    finally:
                        os.close(fd2)
                # Released immediately after exiting context, file content preserved.
                fd3 = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd3, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fd3, fcntl.LOCK_UN)
                finally:
                    os.close(fd3)
            self.assertEqual(lp.read_text(encoding="utf-8"), "keep-me\n")

    def test_mlx_backend_sets_cache_limit_and_clears_cache_on_error(self) -> None:
        events: list[tuple[str, int | None]] = []

        class _FakeRandom:
            def seed(self, v: int) -> None:
                return None

        fake_mx = types.ModuleType("mlx.core")
        fake_mx.random = _FakeRandom()
        fake_mx.set_cache_limit = lambda n: events.append(("set_cache_limit", n))
        fake_mx.set_memory_limit = lambda n: events.append(("set_memory_limit", n))
        fake_mx.clear_cache = lambda: events.append(("clear_cache", None))

        fake_mlx = types.ModuleType("mlx")
        fake_mlx.core = fake_mx

        class _FailingModel:
            sample_rate = 48000

            def generate(self, **kwargs):
                raise RuntimeError("boom in mlx generate")

        fake_utils = types.ModuleType("mlx_audio.tts.utils")
        fake_utils.load_model = lambda path: _FailingModel()
        fake_tts = types.ModuleType("mlx_audio.tts")
        fake_tts.utils = fake_utils
        fake_mlx_audio = types.ModuleType("mlx_audio")
        fake_mlx_audio.tts = fake_tts

        stubs = {
            "mlx": fake_mlx,
            "mlx.core": fake_mx,
            "mlx_audio": fake_mlx_audio,
            "mlx_audio.tts": fake_tts,
            "mlx_audio.tts.utils": fake_utils,
        }
        with mock.patch.dict(sys.modules, stubs), mock.patch.dict(os.environ, {"OPL_MLX_CACHE_LIMIT_MB": "2048", "OPL_MLX_MEMORY_LIMIT_MB": ""}, clear=False):
            backend = tb.MlxAudioTTSBackend("/tmp/fake-model")
            self.assertIn(("set_cache_limit", 2048 * 1024 * 1024), events)
            with self.assertRaises(RuntimeError):
                backend.generate_candidates_batch(
                    target_text="hi",
                    prompt_cache={"reference_wav_path": None, "prompt_wav_path": None, "prompt_text": None},
                    candidate_seeds=[1],
                    candidate_cfgs=[2.0],
                    base_settings={"inference_timesteps": 10},
                )
            self.assertIn(("clear_cache", None), events)
            events.clear()
            backend.close()
            self.assertIn(("clear_cache", None), events)


if __name__ == "__main__":
    unittest.main()
