#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for zero-loss TTS perf optimizations (P0-1/2/3 + P1-5)."""

from __future__ import annotations

import http.client
import importlib.util
import json
import math
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import fleet_cuda_pool as fcp
import fleet_cuda_router as fcr
import tts_backends as tb
import voxcpm_worker as vw

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover
    np = None


class ZeroLossPerfTests(unittest.TestCase):
    def test_select_daemon_wire_format_lan_vs_tailscale(self) -> None:
        fmts = ("json", "tar", "tar-flac")
        with mock.patch.dict(os.environ, {"OPL_VOXCPM_LAN_RAW_TAR": "1"}, clear=False):
            lan_ip = ".".join(("192", "168", "1", "65"))
            cgnat_ip = ".".join(("100", "90", "1", "2"))
            self.assertEqual(fcp.select_daemon_wire_format(f"http://{lan_ip}:18940", fmts), "tar")
            self.assertEqual(fcp.select_daemon_wire_format("http://10.0.0.191:18940", fmts), "tar")
            self.assertEqual(fcp.select_daemon_wire_format("http://172.16.5.2:18940", fmts), "tar")
            self.assertEqual(fcp.select_daemon_wire_format("http://127.0.0.1:18940", fmts), "tar")
            self.assertEqual(fcp.select_daemon_wire_format("http://localhost:18940", fmts), "tar")
            # Tailscale CGNAT and public hosts keep compressed tar-flac
            self.assertEqual(fcp.select_daemon_wire_format(f"http://{cgnat_ip}:18940", fmts), "tar-flac")
            self.assertEqual(fcp.select_daemon_wire_format("https://gpu.example.com:18940", fmts), "tar-flac")
        with mock.patch.dict(os.environ, {"OPL_VOXCPM_LAN_RAW_TAR": "0"}, clear=False):
            self.assertEqual(fcp.select_daemon_wire_format(f"http://{lan_ip}:18940", fmts), "tar-flac")

    def test_adaptive_wave0_width_bit_exact_on_clean_first_candidate(self) -> None:
        if np is None:
            self.skipTest("numpy not installed")

        class _FakeBackend:
            backend_id = "nano_vllm"
            sample_rate = 24000
            inference_timesteps = 25

            def __init__(self) -> None:
                self.batch_sizes: list[int] = []

            def build_prompt_cache(self, **_kw):
                return {"mode": "reference", "ref_audio_latents": b"ref", "prompt_latents": None, "prompt_text": ""}

            def merge_prompt_cache(self, base, _pt, _feat):
                return base

            def generate_candidates_batch(self, *, candidate_seeds, candidate_cfgs, **_kw):
                self.batch_sizes.append(len(candidate_seeds))
                t = np.arange(24000, dtype=np.float32) / 24000.0
                out = []
                for s in candidate_seeds:
                    amp = 0.25 if s % 2 == 0 else 0.22
                    wav = (amp * np.sin(2.0 * math.pi * 180.0 * t)).astype(np.float32)
                    out.append((wav, {"_wav_f32": wav, "_sr": 24000}))
                return out

        def _synth(live_streams: int, seed_base: int, adaptive_env: str | None = "1"):
            with tempfile.TemporaryDirectory() as td:
                ref_p = Path(td) / "ref.wav"
                ref_p.write_bytes(b"RIFF")
                out_p = Path(td) / "b01.wav"
                fb = _FakeBackend()
                job = {
                    "reference": str(ref_p),
                    "prompt_text": "",
                    "seed": seed_base,
                    "runtime_profile": {"f0_guard": True, "f0_max_retries": 3},
                    "beats": [{"id": "B01", "text": "测试句子保持完全一致。", "output": str(out_p), "seed": seed_base}],
                }
                env_patch = {"OPL_NANOVLLM_WAVE0_WIDTH": ""}
                if adaptive_env is None:
                    env_patch["OPL_NANOVLLM_ADAPTIVE_WAVE0"] = ""
                else:
                    env_patch["OPL_NANOVLLM_ADAPTIVE_WAVE0"] = adaptive_env
                with (
                    mock.patch.dict(os.environ, env_patch, clear=False),
                    mock.patch.object(vw, "_lru_get_prompt_bundle", return_value=({"prompt_cache": {"mode": "reference"}, "ref_only_prompt_cache": {"mode": "reference"}, "ref_f0_med": 180.0, "prompt_anchor_stats": None}, True)),
                    mock.patch.object(vw, "measure_waveform_acoustics", return_value={"f0_med": 180.0, "voiced_frames": 40, "intra_f0_span_st": 0.0}),
                    mock.patch.object(vw, "score_f0_guard", return_value=(0.0, [])),
                ):
                    import types
                    fake_sf = types.SimpleNamespace(write=lambda p, _a, _sr, format="WAV": Path(p).write_bytes(b"wav"))
                    with mock.patch.dict("sys.modules", {"soundfile": fake_sf, "torch": None}):
                        res = vw.synthesize_job_with_model(
                            fb,
                            job,
                            device="cuda",
                            active_streams_fn=lambda: live_streams,
                        )
                return res, fb.batch_sizes

        # Default (unset OPL_NANOVLLM_ADAPTIVE_WAVE0) must keep safe wave0_width=2 even on multi-stream.
        r_default_multi, bs_default_multi = _synth(3, 100, adaptive_env=None)
        self.assertEqual(bs_default_multi, [2])
        self.assertEqual(r_default_multi["beats"][0]["wave0_width"], 2)

        # Explicit opt-in enables adaptive wave0_width=1 only when live_streams >= 2.
        r_single, bs_single = _synth(1, 100, adaptive_env="1")
        r_multi, bs_multi = _synth(3, 100, adaptive_env="1")
        self.assertEqual(bs_single, [2])
        self.assertEqual(bs_multi, [1])
        self.assertEqual(r_single["beats"][0]["wave0_width"], 2)
        self.assertEqual(r_multi["beats"][0]["wave0_width"], 1)
        self.assertEqual(r_single["beats"][0]["attempts"], 1)
        self.assertEqual(r_multi["beats"][0]["attempts"], 1)
        self.assertEqual(r_single["beats"][0]["f0_penalty"], r_multi["beats"][0]["f0_penalty"])

    def test_vectorized_f0_and_acoustics_match_naive_reference(self) -> None:
        if np is None:
            self.skipTest("numpy not installed")
        sr = 48000
        dur = 4.6
        t = np.arange(int(sr * dur), dtype=np.float64) / float(sr)
        # Multi-pitch voiced synthetic speech-like harmonic signal
        freq = np.where(t < 2.3, 145.0, 168.0)
        phase = 2.0 * math.pi * np.cumsum(freq) / float(sr)
        sig = 0.22 * np.sin(phase) + 0.08 * np.sin(2.0 * phase) + 0.04 * np.sin(3.0 * phase)

        # Compare vectorized median filter against naive Python loop
        rng = np.random.default_rng(7)
        raw = rng.uniform(100.0, 260.0, size=137)
        naive_med = np.empty_like(raw)
        for j in range(raw.size):
            naive_med[j] = np.median(raw[max(0, j - 2) : min(raw.size, j + 3)])
        np.testing.assert_allclose(vw._median_filter_5_vec(raw), naive_med, rtol=0.0, atol=0.0)

        ac = vw.measure_waveform_acoustics(sig.astype(np.float32), sr, spoken_units=18.0)
        # Validate sliding-window F0 matches direct per-window measure_waveform_f0 exactly
        sub_win_n = int(round(2.2 * sr))
        sub_hop_n = int(round(1.1 * sr))
        ref_f0s: list[float] = []
        pos = 0
        while pos + int(round(1.5 * sr)) <= sig.size:
            end_pos = min(sig.size, pos + sub_win_n)
            wf = vw.measure_waveform_f0(sig[pos:end_pos], sr)
            if wf.get("f0_med") is not None and int(wf.get("voiced_frames") or 0) >= 16:
                ref_f0s.append(float(wf["f0_med"]))
            if pos + sub_win_n >= sig.size:
                break
            pos += sub_hop_n
        self.assertGreaterEqual(len(ref_f0s), 2)
        self.assertAlmostEqual(float(ac["intra_f0_min"]), min(ref_f0s), places=1)
        self.assertAlmostEqual(float(ac["intra_f0_max"]), max(ref_f0s), places=1)
        expected_span = round(12.0 * math.log2(max(ref_f0s) / min(ref_f0s)), 3)
        self.assertAlmostEqual(float(ac["intra_f0_span_st"]), expected_span, places=3)

    def test_dual_cuda_router_fast_failover_and_all_busy_fallback(self) -> None:
        calls: list[tuple[str, str]] = []

        def _make_stub(name: str, always_busy: bool = False):
            class _H(BaseHTTPRequestHandler):
                def log_message(self, *_a):
                    return

                def do_POST(self):
                    calls.append((name, self.path))
                    if always_busy or (name == "nodeA" and "queue_wait_sec=" in self.path):
                        if name == "nodeA" and "queue_wait_sec=" in self.path:
                            raw = b'{"ok":false,"detail":"daemon_streams_busy"}'
                            self.send_response(503)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)
                            return
                        if always_busy and "queue_wait_sec=" in self.path:
                            raw = b'{"ok":false,"detail":"daemon_streams_busy"}'
                            self.send_response(503)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)
                            return
                    raw = json.dumps({"ok": True, "cuda_receipt": {"node_id": name}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            return srv

        s_a = _make_stub("nodeA", always_busy=False)
        s_b = _make_stub("nodeB", always_busy=False)
        px_a = type("_Px", (), {"short_id": "ws-4090", "port": s_a.server_address[1]})()
        px_b = type("_Px", (), {"short_id": "ws-3090", "port": s_b.server_address[1]})()
        router = fcr.DualCudaRoundRobinRouter([px_a, px_b])
        try:
            # Case 1: nodeA returns 503 daemon_streams_busy -> instantly fail over to nodeB
            with mock.patch.dict(os.environ, {"OPL_CUDA_ROUTER_QUEUE_WAIT_SEC": "5"}, clear=False):
                conn = http.client.HTTPConnection("127.0.0.1", router.port, timeout=10)
                conn.request("POST", "/synthesize-shard", body=b"{}", headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                doc = json.loads(resp.read().decode("utf-8"))
                conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(doc["cuda_receipt"]["node_id"], "nodeB")
            self.assertEqual([c[0] for c in calls], ["nodeA", "nodeB"])
            self.assertTrue(all("queue_wait_sec=5" in c[1] for c in calls))
        finally:
            router.close()
            s_a.shutdown(); s_a.server_close()
            s_b.shutdown(); s_b.server_close()

        # Case 2: both return 503 on short wait -> fallback request without queue_wait_sec succeeds
        calls.clear()
        s_c = _make_stub("nodeC", always_busy=True)
        s_d = _make_stub("nodeD", always_busy=True)
        px_c = type("_Px", (), {"short_id": "ws-4090", "port": s_c.server_address[1]})()
        px_d = type("_Px", (), {"short_id": "ws-3090", "port": s_d.server_address[1]})()
        router2 = fcr.DualCudaRoundRobinRouter([px_c, px_d])
        try:
            with mock.patch.dict(os.environ, {"OPL_CUDA_ROUTER_QUEUE_WAIT_SEC": "5"}, clear=False):
                conn = http.client.HTTPConnection("127.0.0.1", router2.port, timeout=10)
                conn.request("POST", "/synthesize-shard", body=b"{}", headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                doc = json.loads(resp.read().decode("utf-8"))
                conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(doc["cuda_receipt"]["node_id"], "nodeC")
            self.assertEqual(len(calls), 3)
            self.assertNotIn("queue_wait_sec=", calls[2][1])
        finally:
            router2.close()
            s_c.shutdown(); s_c.server_close()
            s_d.shutdown(); s_d.server_close()

    def test_daemon_auto_streams_4090_is_4_and_3090_is_3(self) -> None:
        if importlib.util.find_spec("fastapi") is None:
            self.skipTest("fastapi not installed")
        import voxcpm_daemon as vd

        self.assertEqual(
            vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=24564, gpu_name="NVIDIA GeForce RTX 4090"),
            4,
        )
        self.assertEqual(
            vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=24576, gpu_name="NVIDIA GeForce RTX 3090"),
            3,
        )
        self.assertEqual(
            vd._resolve_auto_streams_per_worker("cuda", "nano_vllm", total_vram_mib=16384, gpu_name="NVIDIA GeForce RTX 4080"),
            2,
        )


if __name__ == "__main__":
    unittest.main()
