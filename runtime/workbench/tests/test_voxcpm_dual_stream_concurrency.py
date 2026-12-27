#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive concurrency, singleflight LRU, out-of-order pipe demux, thermal hysteresis,
and zero-drop graceful drain unit tests for VoxCPM2 single-process weight-sharing dual-stream execution."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tts_backends as tb
import voxcpm_daemon as vd
import voxcpm_worker as vw


class _FakeAsyncServerPool:
    """Simulates `nanovllm_voxcpm` `AsyncVoxCPM2ServerPool` with true async concurrency overlap."""

    def __init__(self, **kwargs):
        self.init_kwargs = dict(kwargs)
        self.active_async_ops = 0
        self.peak_async_ops = 0
        self._lock = threading.Lock()

    async def encode_latents(self, wav_bytes: bytes, wav_format: str = "wav") -> np.ndarray:
        with self._lock:
            self.active_async_ops += 1
            self.peak_async_ops = max(self.peak_async_ops, self.active_async_ops)
        try:
            await asyncio.sleep(0.06)
            seed_val = (sum(wav_bytes[:64]) % 17) + 1
            return np.full((3, 8), float(seed_val), dtype=np.float32)
        finally:
            with self._lock:
                self.active_async_ops -= 1

    async def generate(
        self,
        *,
        target_text: str,
        prompt_latents: Any = None,
        prompt_text: str = "",
        max_generate_length: int = 2000,
        temperature: float = 1.0,
        cfg_value: float = 1.85,
        ref_audio_latents: Any = None,
        seed: int = 1601,
    ):
        with self._lock:
            self.active_async_ops += 1
            self.peak_async_ops = max(self.peak_async_ops, self.active_async_ops)
        try:
            src_lat = prompt_latents if prompt_latents is not None else ref_audio_latents
            base = float(np.mean(src_lat)) if src_lat is not None else 1.0
            scale = (len(target_text) % 11 + 1) * 0.02 + (cfg_value * 0.01) + (base * 0.005) + ((seed % 19) * 0.001)
            for idx in range(3):
                await asyncio.sleep(0.03)
                t = np.linspace(0.0, 1.0, 800, endpoint=False, dtype=np.float32)
                yield np.sin(2.0 * np.pi * (220.0 + idx * 15.0 + len(prompt_text)) * t) * scale
        finally:
            with self._lock:
                self.active_async_ops -= 1

    async def stop(self) -> None:
        await asyncio.sleep(0.005)


class _StrictNonReentrantSyncServerPool:
    """Mimics `nanovllm_voxcpm` `SyncVoxCPM2ServerPool`, raising if `loop.run_until_complete` is re-entered."""

    last_instance: "_StrictNonReentrantSyncServerPool | None" = None

    def __init__(self, **kwargs):
        self.kwargs = dict(kwargs)
        self.loop = asyncio.new_event_loop()
        self.server_pool = _FakeAsyncServerPool(**kwargs)
        self.sample_rate = 24000
        self._loop_busy = False
        self._guard = threading.Lock()
        _StrictNonReentrantSyncServerPool.last_instance = self

    @classmethod
    def from_pretrained(cls, **kwargs) -> "_StrictNonReentrantSyncServerPool":
        return cls(**kwargs)

    def get_model_info(self) -> dict[str, int]:
        return {"sample_rate": self.sample_rate}

    def _assert_not_running(self) -> None:
        with self._guard:
            if self._loop_busy or self.loop.is_running():
                raise RuntimeError("This event loop is already running")
            self._loop_busy = True

    def _clear_running(self) -> None:
        with self._guard:
            self._loop_busy = False

    def encode_latents(self, wav_bytes: bytes, wav_format: str = "wav"):
        self._assert_not_running()
        try:
            return self.loop.run_until_complete(self.server_pool.encode_latents(wav_bytes, wav_format))
        finally:
            self._clear_running()

    def stop(self) -> None:
        self._assert_not_running()
        try:
            self.loop.run_until_complete(self.server_pool.stop())
        finally:
            self._clear_running()
            self.loop.close()


def _write_test_wav(path: Path, freq_hz: float = 240.0, dur_s: float = 0.25) -> None:
    sr = 24000
    n = int(sr * dur_s)
    t = np.linspace(0.0, dur_s, n, endpoint=False, dtype=np.float32)
    pcm = np.clip(np.sin(2.0 * np.pi * freq_hz * t) * 12000.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class _FakeSoundFileMod:
    @staticmethod
    def read(path_str: str, dtype: str = "float32"):
        with wave.open(str(path_str), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        return arr, sr

    @staticmethod
    def write(file_obj, data: np.ndarray, samplerate: int, format: str = "WAV") -> None:
        pcm = np.clip(np.asarray(data, dtype=np.float32).reshape(-1) * 32767.0, -32767, 32767).astype(np.int16)
        with wave.open(file_obj, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(int(samplerate))
            wf.writeframes(pcm.tobytes())


class TestVoxCpmDualStreamConcurrency(unittest.TestCase):
    def test_nanovllm_backend_background_loop_thread_safe_dual_stream_and_auto_scaling(self) -> None:
        from collections import OrderedDict

        fake_mod = mock.MagicMock()
        fake_mod.VoxCPM = _StrictNonReentrantSyncServerPool
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                sys.modules,
                {
                    "nanovllm_voxcpm": fake_mod,
                    "soundfile": _FakeSoundFileMod,
                },
            ),
            mock.patch.dict(
                os.environ,
                {
                    "OPL_NANOVLLM_MAX_NUM_SEQS": "8",
                    "OPL_NANOVLLM_MAX_BATCHED_TOKENS": "8192",
                },
                clear=False,
            ),
        ):
            os.environ.pop("OPL_NANOVLLM_GPU_MEM_UTIL", None)
            _StrictNonReentrantSyncServerPool.last_instance = None
            ref_a = Path(tmp) / "ref_a.wav"
            ref_b = Path(tmp) / "ref_b.wav"
            _write_test_wav(ref_a, freq_hz=210.0)
            _write_test_wav(ref_b, freq_hz=310.0)

            backend = tb.NanoVllmTTSBackend(
                model_root=str(tmp),
                device="cuda",
                max_streams=2,
            )
            try:
                inst = _StrictNonReentrantSyncServerPool.last_instance
                assert inst is not None
                self.assertTrue(backend.supports_concurrent_streams)
                self.assertEqual(inst.kwargs["max_num_seqs"], 16)
                self.assertEqual(inst.kwargs["max_num_batched_tokens"], 16384)
                self.assertAlmostEqual(inst.kwargs["gpu_memory_utilization"], 0.68, places=3)

                barrier = threading.Barrier(2)

                def _run_stream(ref_p: Path, label: str):
                    barrier.wait(timeout=5.0)
                    bundle = backend.build_prompt_cache(reference_wav_path=str(ref_p))
                    cands = backend.generate_candidates_batch(
                        target_text=f"科普双流并发验证-{label}",
                        prompt_cache=bundle,
                        candidate_seeds=[101, 202],
                        candidate_cfgs=[1.85, 1.75],
                        base_settings={"max_len": 2000},
                    )
                    merged = backend.merge_prompt_cache(bundle, f"prev-{label}", cands[0][1])
                    assert merged is not None
                    multi = backend.generate_multi_beat_candidates_batch(
                        [
                            {
                                "target_text": f"第一拍-{label}",
                                "prompt_cache": merged,
                                "candidate_seeds": [303],
                                "candidate_cfgs": [1.85],
                                "base_settings": {"max_len": 2000},
                            },
                            {
                                "target_text": f"第二拍-{label}",
                                "prompt_cache": merged,
                                "candidate_seeds": [404],
                                "candidate_cfgs": [1.85],
                                "base_settings": {"max_len": 2000},
                            },
                        ]
                    )
                    return cands, multi

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                    fa = ex.submit(_run_stream, ref_a, "streamA")
                    fb = ex.submit(_run_stream, ref_b, "streamB")
                    (cands_a, multi_a) = fa.result(timeout=10.0)
                    (cands_b, multi_b) = fb.result(timeout=10.0)

                self.assertEqual(len(cands_a), 2)
                self.assertEqual(len(cands_b), 2)
                self.assertEqual(len(multi_a), 2)
                self.assertEqual(len(multi_b), 2)
                # Confirm true async overlap inside the single background event loop!
                self.assertGreaterEqual(inst.server_pool.peak_async_ops, 2)
            finally:
                backend.close()

    def test_prompt_lru_singleflight_prevents_duplicate_cold_anchor_encode(self) -> None:
        from collections import OrderedDict

        with tempfile.TemporaryDirectory() as tmp:
            wav_p = Path(tmp) / "cold_anchor.wav"
            _write_test_wav(wav_p, freq_hz=260.0)

            shared_lru: OrderedDict = OrderedDict()
            with vw._PROMPT_LRU_GLOBAL_LOCK:
                vw._PROMPT_LRU_INFLIGHT.clear()

            encode_calls = 0
            encode_lock = threading.Lock()

            class _SlowBackend:
                def build_prompt_cache(
                    self,
                    *,
                    reference_wav_path: str | None = None,
                    prompt_text: str | None = None,
                    prompt_wav_path: str | None = None,
                ):
                    nonlocal encode_calls
                    with encode_lock:
                        encode_calls += 1
                    time.sleep(0.12)
                    return {"wav": reference_wav_path, "txt": prompt_text, "latents": "shared_anchor_v1"}

            slow_backend = _SlowBackend()
            barrier = threading.Barrier(4)

            def _worker():
                barrier.wait(timeout=5.0)
                return vw._lru_get_prompt_bundle(
                    slow_backend,
                    shared_lru,
                    reference=str(wav_p),
                    prompt_wav=None,
                    prompt_text="",
                    sf_mod=_FakeSoundFileMod,
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                results = [f.result(timeout=5.0) for f in [ex.submit(_worker) for _ in range(4)]]

            self.assertEqual(encode_calls, 1)
            hits = [hit for _b, hit in results]
            self.assertEqual(hits.count(False), 1)
            self.assertEqual(hits.count(True), 3)
            for bundle, _hit in results:
                self.assertEqual(bundle["prompt_cache"]["latents"], "shared_anchor_v1")

    def test_worker_pool_single_pid_dual_stream_out_of_order_completion_and_healthz(self) -> None:
        fake_probe = {
            "default_backend": "nano_vllm",
            "available_backends": ["nano_vllm", "pytorch_legacy"],
            "capabilities": {"nano_vllm": {"available": True}, "pytorch_legacy": {"available": True}},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(vd._tts_backends, "probe_tts_backends", return_value=fake_probe),
            mock.patch.object(
                vd,
                "_query_gpu_telemetry",
                return_value={
                    "gpu_name": "NVIDIA GeForce RTX 4090",
                    "temp_c": 46,
                    "gpu_util_pct": 88,
                    "total_vram_mib": 24564,
                    "used_vram_mib": 16400,
                    "worker_vram_mib": 15800,
                    "foreign_vram_mib": 0,
                },
            ),
        ):
            rt = Path(tmp)
            fake_worker = rt / "voxcpm_worker.py"
            fake_worker.write_text(
                "import concurrent.futures, json, os, sys, threading, time\n"
                "wlock = threading.Lock()\n"
                "def emit(obj):\n"
                "    with wlock:\n"
                "        sys.stdout.write(json.dumps(obj) + '\\n')\n"
                "        sys.stdout.flush()\n"
                "emit({'event': 'ready', 'pid': os.getpid(), 'max_streams': 2, 'supports_concurrent_streams': True})\n"
                "ex = concurrent.futures.ThreadPoolExecutor(max_workers=2)\n"
                "def handle(req):\n"
                "    job = req.get('job') or {}\n"
                "    time.sleep(float(job.get('sleep_sec') or 0.0))\n"
                "    emit({'req_id': req.get('req_id'), 'receipt': {'ok': True, 'tag': job.get('tag'), 'pid': os.getpid(), 'outputs': []}})\n"
                "for line in sys.stdin:\n"
                "    doc = json.loads(line)\n"
                "    if doc.get('cmd') == 'shutdown':\n"
                "        break\n"
                "    ex.submit(handle, doc)\n"
                "ex.shutdown(wait=True)\n",
                encoding="utf-8",
            )
            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=fake_worker,
                venv_py=Path(sys.executable),
                device="cuda",
                requested_backend="nano_vllm",
                max_workers=1,
                streams_per_worker=2,
                optimize=True,
                idle_unload_sec=180.0,
                max_temp_c=82,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=0.5,
            )
            try:
                snap0 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap0["workers_max"], 1)
                self.assertEqual(snap0["streams_per_worker"], 2)
                self.assertEqual(snap0["streams_max"], 2)
                self.assertEqual(snap0["streams_busy"], 0)

                completion_order: list[str] = []
                order_lock = threading.Lock()
                both_acquired = threading.Barrier(2)

                def _exec_stream(tag: str, sleep_sec: float):
                    slot, _spawned = pool.acquire_slot(wait_timeout=10.0)
                    try:
                        both_acquired.wait(timeout=5.0)
                        if tag == "fast_B":
                            live_snap = pool.health_snapshot_nonblocking()
                            self.assertEqual(live_snap["workers_loaded"], 1)
                            self.assertEqual(live_snap["workers_busy"], 1)
                            self.assertEqual(live_snap["streams_busy"], 2)
                            self.assertEqual(live_snap["streams_max"], 2)
                        resp = slot.send_and_recv(
                            {"cmd": "synthesize", "job": {"tag": tag, "sleep_sec": sleep_sec}},
                            timeout=10.0,
                        )
                        with order_lock:
                            completion_order.append(tag)
                        return slot.pid, resp["receipt"]
                    finally:
                        pool.release_slot(slot, failed=False)

                t0 = time.perf_counter()
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                    f_slow = ex.submit(_exec_stream, "slow_A", 0.36)
                    time.sleep(0.03)
                    f_fast = ex.submit(_exec_stream, "fast_B", 0.06)
                    pid_b, rec_b = f_fast.result(timeout=10.0)
                    pid_a, rec_a = f_slow.result(timeout=10.0)
                elapsed = time.perf_counter() - t0

                # Single worker process shared across both streams, out-of-order completion without HOL blocking!
                self.assertEqual(pid_a, pid_b)
                self.assertEqual(rec_a["tag"], "slow_A")
                self.assertEqual(rec_b["tag"], "fast_B")
                self.assertEqual(completion_order, ["fast_B", "slow_A"])
                self.assertLess(elapsed, 0.65)
            finally:
                pool.shutdown()

    def test_thermal_soft_throttle_hysteresis_79c_to_74c(self) -> None:
        fake_probe = {
            "default_backend": "nano_vllm",
            "available_backends": ["nano_vllm"],
            "capabilities": {"nano_vllm": {"available": True}},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(vd._tts_backends, "probe_tts_backends", return_value=fake_probe),
            mock.patch.object(
                vd,
                "_query_gpu_telemetry",
                return_value={
                    "gpu_name": "NVIDIA GeForce RTX 3090",
                    "temp_c": 68,
                    "gpu_util_pct": 85,
                    "total_vram_mib": 24576,
                    "used_vram_mib": 16200,
                    "worker_vram_mib": 15600,
                    "foreign_vram_mib": 0,
                },
            ),
        ):
            rt = Path(tmp)
            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                device="cuda",
                requested_backend="nano_vllm",
                max_workers=1,
                streams_per_worker=2,
                optimize=True,
                idle_unload_sec=180.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=5.0,
            )
            try:
                self.assertFalse(pool.update_thermal_throttle(78))
                self.assertEqual(pool.health_snapshot_nonblocking()["streams_max"], 2)
                self.assertFalse(pool.health_snapshot_nonblocking()["thermal_throttled"])

                # Cross >= 79C -> soft-throttle down to 1 stream
                self.assertTrue(pool.update_thermal_throttle(79))
                snap_hot = pool.health_snapshot_nonblocking()
                self.assertTrue(snap_hot["thermal_throttled"])
                self.assertEqual(snap_hot["effective_streams_per_worker"], 1)
                self.assertEqual(snap_hot["streams_max"], 1)

                # Hysteresis band (75C > 74C) -> stays throttled at 1 stream
                self.assertTrue(pool.update_thermal_throttle(75))
                self.assertEqual(pool.health_snapshot_nonblocking()["streams_max"], 1)

                # Cool to <= 74C -> automatically resumes 2-stream concurrency
                self.assertFalse(pool.update_thermal_throttle(74))
                snap_cool = pool.health_snapshot_nonblocking()
                self.assertFalse(snap_cool["thermal_throttled"])
                self.assertEqual(snap_cool["effective_streams_per_worker"], 2)
                self.assertEqual(snap_cool["streams_max"], 2)
            finally:
                pool.shutdown()

    def test_manifest_hot_reload_gracefully_drains_inflight_stream_without_dropping(self) -> None:
        fake_probe = {
            "default_backend": "nano_vllm",
            "available_backends": ["nano_vllm"],
            "capabilities": {"nano_vllm": {"available": True}},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(vd._tts_backends, "probe_tts_backends", return_value=fake_probe),
            mock.patch.object(
                vd,
                "_query_gpu_telemetry",
                return_value={"gpu_name": "RTX 4090", "temp_c": 45, "total_vram_mib": 24564, "used_vram_mib": 15000, "worker_vram_mib": 14500, "foreign_vram_mib": 0},
            ),
        ):
            rt = Path(tmp)
            fake_worker = rt / "voxcpm_worker.py"
            worker_src = (
                "import concurrent.futures, json, os, sys, threading, time\n"
                "VER = 'v1'\n"
                "wlock = threading.Lock()\n"
                "def emit(obj):\n"
                "    with wlock:\n"
                "        sys.stdout.write(json.dumps(obj) + '\\n')\n"
                "        sys.stdout.flush()\n"
                "emit({'event': 'ready', 'pid': os.getpid(), 'max_streams': 2})\n"
                "ex = concurrent.futures.ThreadPoolExecutor(max_workers=2)\n"
                "def handle(req):\n"
                "    job = req.get('job') or {}\n"
                "    time.sleep(float(job.get('sleep_sec') or 0.0))\n"
                "    emit({'req_id': req.get('req_id'), 'receipt': {'ok': True, 'ver': VER, 'pid': os.getpid(), 'outputs': []}})\n"
                "for line in sys.stdin:\n"
                "    doc = json.loads(line)\n"
                "    if doc.get('cmd') == 'shutdown':\n"
                "        break\n"
                "    ex.submit(handle, doc)\n"
                "ex.shutdown(wait=True)\n"
            )
            fake_worker.write_text(worker_src, encoding="utf-8")

            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=fake_worker,
                venv_py=Path(sys.executable),
                device="cuda",
                requested_backend="nano_vllm",
                max_workers=1,
                streams_per_worker=2,
                optimize=True,
                idle_unload_sec=180.0,
                max_temp_c=82,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=5.0,
            )
            try:
                started_a = threading.Event()

                def _stream_a():
                    slot, _ = pool.acquire_slot(wait_timeout=10.0)
                    started_a.set()
                    try:
                        resp = slot.send_and_recv({"cmd": "synthesize", "job": {"sleep_sec": 0.30}}, timeout=5.0)
                        return slot.pid, resp["receipt"]["ver"]
                    finally:
                        pool.release_slot(slot, failed=False)

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                    fa = ex.submit(_stream_a)
                    self.assertTrue(started_a.wait(timeout=5.0))
                    time.sleep(0.03)
                    # Hot-update worker script while Stream A is mid-synthesis!
                    fake_worker.write_text(worker_src.replace("VER = 'v1'", "VER = 'v2_drained'"), encoding="utf-8")
                    # Stream B arrives after manifest update: must wait for Stream A to drain, then run on fresh v2 PID!
                    fb = ex.submit(
                        lambda: (
                            lambda sl: (
                                sl[0].pid,
                                sl[0].send_and_recv({"cmd": "synthesize", "job": {"sleep_sec": 0.02}}, timeout=5.0)["receipt"]["ver"],
                                pool.release_slot(sl[0], failed=False),
                            )[:2]
                        )(pool.acquire_slot(wait_timeout=10.0))
                    )
                    pid_a, ver_a = fa.result(timeout=10.0)
                    pid_b, ver_b = fb.result(timeout=10.0)

                self.assertEqual(ver_a, "v1")
                self.assertEqual(ver_b, "v2_drained")
                self.assertNotEqual(pid_a, pid_b)
                self.assertGreaterEqual(pool.health_snapshot_nonblocking()["hot_reloads"], 1)
            finally:
                pool.shutdown()

    def test_auto_streams_scales_to_3_on_24gb_cuda_and_caps_warmup_batched_tokens(self) -> None:
        self.assertEqual(vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=24564), 3)
        self.assertEqual(vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=24576), 3)
        self.assertEqual(vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=16384), 2)
        self.assertEqual(vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=0), 2)
        self.assertEqual(vd._resolve_auto_streams_per_worker("mps", "nano_vllm", total_vram_mib=65536), 1)
        self.assertEqual(vd._resolve_auto_streams_per_worker("cuda", "pytorch_legacy", total_vram_mib=24564), 1)

        fake_mod = mock.MagicMock()
        fake_mod.VoxCPM = _StrictNonReentrantSyncServerPool
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(sys.modules, {"nanovllm_voxcpm": fake_mod}),
            mock.patch.dict(
                os.environ,
                {
                    "OPL_NANOVLLM_MAX_NUM_SEQS": "8",
                    "OPL_NANOVLLM_MAX_BATCHED_TOKENS": "8192",
                },
                clear=False,
            ),
        ):
            _StrictNonReentrantSyncServerPool.last_instance = None
            backend = tb.NanoVllmTTSBackend(model_root=str(tmp), device="cuda", max_streams=3)
            try:
                inst = _StrictNonReentrantSyncServerPool.last_instance
                assert inst is not None
                self.assertEqual(inst.kwargs["max_num_seqs"], 24)
                self.assertEqual(inst.kwargs["max_num_batched_tokens"], 16384)
            finally:
                backend.close()

        fake_probe = {
            "default_backend": "nano_vllm",
            "available_backends": ["nano_vllm"],
            "capabilities": {"nano_vllm": {"available": True}},
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(vd._tts_backends, "probe_tts_backends", return_value=fake_probe),
            mock.patch.object(
                vd,
                "_query_gpu_telemetry",
                return_value={
                    "gpu_name": "NVIDIA GeForce RTX 4090",
                    "temp_c": 42,
                    "gpu_util_pct": 0,
                    "total_vram_mib": 24564,
                    "used_vram_mib": 1000,
                    "worker_vram_mib": 0,
                    "foreign_vram_mib": 0,
                },
            ),
        ):
            rt = Path(tmp)
            pool = vd.WorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                device="cuda",
                requested_backend="nano_vllm",
                max_workers=1,
                streams_per_worker=0,
                optimize=True,
                idle_unload_sec=180.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
                healthz_refresh_sec=5.0,
            )
            try:
                snap0 = pool.health_snapshot_nonblocking()
                self.assertEqual(snap0["streams_per_worker"], 4)
                self.assertEqual(snap0["streams_max"], 4)
                self.assertTrue(pool.update_thermal_throttle(79))
                self.assertEqual(pool.health_snapshot_nonblocking()["streams_max"], 1)
                self.assertFalse(pool.update_thermal_throttle(74))
                self.assertEqual(pool.health_snapshot_nonblocking()["streams_max"], 4)
            finally:
                pool.shutdown()


if __name__ == "__main__":
    unittest.main()
