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
import tts_worker as vw

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover
    np = None


class ZeroLossPerfTests(unittest.TestCase):
    def test_select_daemon_wire_format_lan_vs_tailscale(self) -> None:
        fmts = ("json", "tar", "tar-flac")
        with mock.patch.dict(os.environ, {"OPL_TTS_LAN_RAW_TAR": "1"}, clear=False):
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
        with mock.patch.dict(os.environ, {"OPL_TTS_LAN_RAW_TAR": "0"}, clear=False):
            self.assertEqual(fcp.select_daemon_wire_format(f"http://{lan_ip}:18940", fmts), "tar-flac")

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

    def test_daemon_locked_1w_bs24_defaults(self) -> None:
        if importlib.util.find_spec("fastapi") is None:
            self.skipTest("fastapi not installed")
        import tts_daemon as td_mod
        self.assertEqual(td_mod._resolve_daemon_device("cuda"), "cuda")
        self.assertEqual(td_mod._resolve_daemon_device("mps"), "mps")

    def test_dynamic_batch_coalescer_window_override_and_seed_propagation(self) -> None:
        if importlib.util.find_spec("fastapi") is None:
            self.skipTest("fastapi not installed")
        import time as _time
        import tts_daemon as td_mod

        coalescer = td_mod.DynamicBatchCoalescer(window_ms=5000.0, max_coalesce_wait_sec=10.0)
        seen_calls: list[dict] = []
        results: dict[str, dict] = {}
        errors: list[BaseException] = []

        def _fake_exec(merged_job: dict) -> dict:
            seen_calls.append(merged_job)
            beats = merged_job["beats"]
            return {
                "ok": True,
                "beats": [
                    {
                        "key": b["key"],
                        "_subjob_id": b["_subjob_id"],
                        "_orig_key": b["_orig_key"],
                        "seed": b.get("seed"),
                    }
                    for b in beats
                ],
                "outputs": [f"/tmp/{b['key']}.wav" for b in beats],
            }

        def _submit(sid: str, seed: int) -> None:
            try:
                results[sid] = coalescer.submit_and_wait(
                    compat_key=("breeze_tts_2", "zh", "mid", 1100, False, 1, 2, 2, "/ref.wav"),
                    subjob_id=sid,
                    beats=[{"key": "b0", "text": "hello"}],
                    base_job={"seed": seed},
                    max_batch_size=8,
                    execute_fn=_fake_exec,
                    is_worker_busy_fn=lambda: False,
                    window_sec_override=0.04,
                )
            except BaseException as exc:
                errors.append(exc)

        t0 = _time.monotonic()
        th1 = threading.Thread(target=_submit, args=("sj1", 101))
        th2 = threading.Thread(target=_submit, args=("sj2", 202))
        th1.start()
        _time.sleep(0.01)
        th2.start()
        th1.join(timeout=3.0)
        th2.join(timeout=3.0)
        elapsed = _time.monotonic() - t0

        self.assertEqual(errors, [])
        self.assertLess(elapsed, 0.8)
        self.assertEqual(len(seen_calls), 1)
        merged_seeds = sorted(int(b["seed"]) for b in seen_calls[0]["beats"])
        self.assertEqual(merged_seeds, [101, 202])
        self.assertEqual(results["sj1"]["coalesced_subjobs"], 2)
        self.assertEqual(results["sj2"]["coalesced_subjobs"], 2)
        self.assertEqual(results["sj1"]["beats"][0]["seed"], 101)
        self.assertEqual(results["sj2"]["beats"][0]["seed"], 202)

    def test_router_proxy_forwards_tts_bearer_auth_and_fast_fails_401(self) -> None:
        import io
        import tarfile
        import tempfile
        import fleet_cuda_pool as fcp
        import fleet_cuda_router as fcr

        seen_auth: list[str] = []
        hit_count = 0

        def _mk_tar() -> bytes:
            import wave
            wbuf = io.BytesIO()
            with wave.open(wbuf, "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000); wf.writeframes(b"\x00\x00" * 240)
            data = wbuf.getvalue()
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:") as tf:
                ti = tarfile.TarInfo("k1.wav")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            return buf.getvalue()

        class _AuthStub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                nonlocal hit_count
                hit_count += 1
                auth = self.headers.get("Authorization") or ""
                seen_auth.append(auth)
                ln = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(ln)
                if auth != "Bearer abc-tok":
                    raw = b'{"ok":false,"error":"unauthorized"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                tb = _mk_tar()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("Content-Length", str(len(tb)))
                self.send_header("x-opl-tts-receipt", json.dumps({"ok": True}))
                self.end_headers()
                self.wfile.write(tb)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _AuthStub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            import types
            node = types.SimpleNamespace(
                node_id="gaofeng-workstation",
                ssh_alias="gaofeng-workstation",
                gpu_name="RTX 4090",
                daemon_url=f"http://127.0.0.1:{srv.server_address[1]}",
                daemon_formats=("tar",),
                daemon_streams=1,
                remote_py="/usr/bin/python3",
            )
            px = fcr.FleetCudaWholeEpisodeProxy(node)
            try:
                with tempfile.TemporaryDirectory() as td:
                    body = json.dumps({"reference": "/tmp/ref.wav", "beats": [{"key": "k1", "output": str(Path(td) / "k1.wav")}]}).encode("utf-8")
                    with mock.patch.dict(os.environ, {"OPL_TTS_BEARER_TOKEN": "abc-tok"}):
                        c = http.client.HTTPConnection("127.0.0.1", px.port, timeout=10)
                        c.request("POST", "/synthesize-shard", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
                        r = c.getresponse()
                        self.assertEqual(r.status, 200)
                        r.read()
                        c.close()
                    self.assertEqual(seen_auth[-1], "Bearer abc-tok")
                    hit_count = 0
                    with mock.patch.dict(os.environ, {"OPL_TTS_BEARER_TOKEN": "wrong-tok"}):
                        c2 = http.client.HTTPConnection("127.0.0.1", px.port, timeout=10)
                        c2.request("POST", "/synthesize-shard", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
                        r2 = c2.getresponse()
                        self.assertEqual(r2.status, 502)
                        r2.read()
                        c2.close()
                    self.assertEqual(hit_count, 1)
            finally:
                px.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fleet_gateway_headers_router_bypass_and_render_route(self) -> None:
        import fleet_cuda_router as fcr
        import opl_tts_client as otc
        import renderd_cluster_client as rcc

        seen_route_bodies: list[dict] = []

        class _GwStub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                raw = b'{"ok":true}' if self.path == "/healthz" else b'{}'
                self.send_response(200 if self.path == "/healthz" else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                ln = int(self.headers.get("Content-Length") or "0")
                doc = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
                if self.path == "/v1/route":
                    seen_route_bodies.append(doc)
                    raw = json.dumps({
                        "ok": True,
                        "endpoints": [
                            {"node_id": "node-b", "logical_node_id": "gpu-b", "endpoint": "http://127.0.0.1:28931", "encoder": "h264_nvenc", "slots_total": 4, "slots_busy": 0, "coretext": False},
                            {"node_id": "node-a", "logical_node_id": "gpu-a", "endpoint": "http://127.0.0.1:28930", "encoder": "h264_videotoolbox", "slots_total": 3, "slots_busy": 1, "coretext": True},
                        ],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _GwStub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        gw_url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            otc._GW_REACH_CACHE.clear()
            with mock.patch.dict(os.environ, {"OPL_FLEET_GATEWAY_URL": gw_url, "OPL_TTS_TRACK": "realtime", "OPL_TTS_COHORT": "coh-alpha"}, clear=False):
                self.assertFalse(fcr.should_auto_route_fleet_cuda({"definition": "breeze_tts_2"}))
                h_zh = otc.build_gateway_tts_headers({"language": "zh", "definition": "breeze_tts_2"})
                self.assertEqual(h_zh["X-Opl-Capability"], "tts.zh")
                self.assertEqual(h_zh["X-Opl-Backend"], "breeze_tts_2")
                self.assertEqual(h_zh["X-Opl-Track"], "realtime")
                self.assertEqual(h_zh["X-Opl-Cohort"], "coh-alpha")
                h_en = otc.build_gateway_tts_headers({"language": "en", "definition": "breeze_tts_2"})
                self.assertEqual(h_en["X-Opl-Capability"], "tts.en")
                self.assertEqual(h_en["X-Opl-Backend"], "breeze_tts_2")
            with mock.patch.dict(os.environ, {"OPL_FLEET_GATEWAY_URL": gw_url, "OPL_TTS_PREFERRED_BACKEND": "voxcpm2"}, clear=False):
                h_yue = otc.build_gateway_tts_headers({"language": "yue"})
                self.assertEqual(h_yue["X-Opl-Capability"], "tts.yue")
                self.assertEqual(h_yue["X-Opl-Backend"], "voxcpm_2")
            with mock.patch.dict(os.environ, {"OPL_FLEET_GATEWAY_URL": gw_url}, clear=False):
                nodes = [
                    {"node_id": "node-a", "logical_node_id": "gpu-a", "endpoint": "http://127.0.0.1:28930"},
                    {"node_id": "node-b", "logical_node_id": "gpu-b", "endpoint": "http://127.0.0.1:28931"},
                ]
                res = rcc.select_ordered_render_candidates(nodes, require_coretext=False, seed_label="ep01")
                self.assertEqual([n["node_id"] for n in res["primary_ordered"]], ["node-b", "node-a"])
                self.assertEqual(seen_route_bodies[-1]["capability"], "render.video")
                self.assertEqual([n["node_id"] for n in res["bucket_idle_cuda"]], ["node-b"])
        finally:
            otc._GW_REACH_CACHE.clear()
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
