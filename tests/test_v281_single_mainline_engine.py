#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for AutoCast voice_engine 2.8.1 & package_engine 2.5.1 single-mainline consolidation."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
import wave

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compose_episode_cover as cec  # noqa: E402
import fleet_cuda_pool as fcp  # noqa: E402
import fleet_cuda_router as fcr  # noqa: E402
import mix_looped_bgm as mlb  # noqa: E402
import one_take_continuity as otc  # noqa: E402


class TestV281SingleMainlineEngine(unittest.TestCase):
    def test_worker_sub_engines_and_sync_manifest(self) -> None:
        doc = json.loads((REPO_ROOT / "runtime/workbench/worker_sub_engines.json").read_text(encoding="utf-8"))
        subs = doc.get("sub_engines") or {}
        self.assertEqual(subs.get("voice_engine"), "2.8.1")
        self.assertEqual(subs.get("package_engine"), "2.5.1")
        self.assertIn("brand_rules.py", fcp.RUNTIME_SYNC_MODULES)
        self.assertNotIn("fleet_cuda_router.py", fcp.RUNTIME_SYNC_MODULES)
        self.assertIn("voice_noise_guard.py", fcp.RUNTIME_SYNC_MODULES)

    def test_default_domain_pack_and_cover_zero_craft_jargon(self) -> None:
        pack = json.loads((REPO_ROOT / "contracts/default_domain_pack.json").read_text(encoding="utf-8"))
        default_sig = str((pack.get("cover_theme") or {}).get("default_signature") or "")
        self.assertEqual(cec.audit_cover_craft_jargon(default_sig), [])

        cleaned_sig = cec.sanitize_viewer_cover_text("Dr.咩 · 立体剪纸评书剧场")
        self.assertNotIn("立体剪纸", cleaned_sig)
        self.assertEqual(cec.sanitize_viewer_cover_text("。立体剪纸评书剧场"), "")
        self.assertEqual(cec.audit_cover_craft_jargon(cleaned_sig), [])

        if cec.Image is not None:
            with tempfile.TemporaryDirectory() as td:
                out_jpg = Path(td) / "cover.jpg"
                long_sub = "从1847年维也纳产科病房洗手池到现代循证院感防控的百年医学破案全记录"
                res = cec.compose_episode_cover(
                    series_id="drmie_clinical_detective_storyteller_s01",
                    episode_id="01_semmelweis",
                    series_title="Dr.咩 临床福尔摩斯：立体剪纸评书剧场",
                    ep_num=1,
                    xhs_title="产房里的死亡双手迷案",
                    full_title="产房里的死亡双手迷案",
                    subtitle_text=long_sub,
                    account_signature="。立体剪纸评书剧场",
                    out_jpg=out_jpg,
                    allow_missing_cutouts=True,
                )
                self.assertTrue(out_jpg.is_file())
                self.assertEqual(res["cover_dimensions"], [1440, 1080])
                self.assertNotIn("立体剪纸", res["pill_text"])
                joined_sub = "".join(res["subtitle"])
                self.assertIn("循证院感防控", joined_sub)
                self.assertEqual(cec.audit_cover_craft_jargon(res["pill_text"], *res["headline"], *res["subtitle"]), [])

    def test_room_tone_floor_lowered_to_minus_82_dbfs(self) -> None:
        if otc.np is None:
            self.skipTest("numpy not installed")
        bed = otc.generate_pink_brown_room_tone(48000, sr=48000)
        rms = float(otc.np.sqrt(otc.np.mean(bed * bed)))
        dbfs = 20.0 * math.log10(max(1e-12, rms))
        self.assertLessEqual(dbfs, -80.5)

    def test_cuda_router_payload_enforces_25_steps_and_disjoint_anchors(self) -> None:
        req = {
            "reference": "/opt/studios/med-science-video/assets/authors/clinician_a/voice_anchor_en_v1.wav",
            "prompt_wav_path": "/opt/studios/med-science-video/assets/authors/clinician_a/storyteller_anchor_v2.wav",
            "runtime_profile": {"inference_timesteps": 10, "cfg_value": 1.9},
            "beats": [
                {
                    "key": "k1",
                    "output": "/tmp/local/k1.wav",
                    "runtime_profile": {"inference_timesteps": 10},
                }
            ],
        }
        payload, key_map, beats = fcr.build_cuda_daemon_shard_payload(
            req,
            is_local_daemon=False,
            run_tag="t1",
            min_cuda_timesteps=25,
        )
        self.assertEqual(payload["device"], "cuda")
        self.assertEqual(payload["runtime_profile"]["inference_timesteps"], 25)
        self.assertEqual(beats[0]["runtime_profile"]["inference_timesteps"], 25)
        self.assertTrue(payload["reference"].endswith("/clinician_a_voice_anchor_en_v1.wav"))
        self.assertTrue(payload["prompt_wav_path"].endswith("/storyteller_anchor_v2.wav"))
        self.assertEqual(key_map["k1"], Path("/tmp/local/k1.wav"))
        self.assertFalse(fcr.should_auto_route_fleet_cuda({"definition": "voxcpm_2", "model_root": "/nonexistent"}))

    def test_nanovllm_defaults_25_steps_daemon_health_and_router_heartbeat(self) -> None:
        import http.client as _hc
        import os
        import types
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        from unittest import mock
        import tts_backends as tb

        try:
            import voxcpm_daemon as vd
        except ModuleNotFoundError:
            fake_fastapi = types.ModuleType("fastapi")
            fake_fastapi.FastAPI = lambda *a, **kw: type("_App", (), {"get": lambda *x, **y: (lambda f: f), "post": lambda *x, **y: (lambda f: f)})()
            fake_fastapi.HTTPException = Exception
            fake_fastapi.Query = lambda default=None, **kw: default
            fake_fastapi.Request = object
            fake_resp = types.ModuleType("fastapi.responses")
            fake_resp.JSONResponse = lambda data, **kw: data
            fake_resp.Response = lambda content=b"", **kw: content
            fake_uvicorn = types.ModuleType("uvicorn")
            fake_uvicorn.run = lambda *a, **kw: None
            with mock.patch.dict(
                sys.modules,
                {"fastapi": fake_fastapi, "fastapi.responses": fake_resp, "uvicorn": fake_uvicorn},
            ):
                import voxcpm_daemon as vd

        captured_init: list[dict] = []

        class _FakeSrv:
            def __init__(self, kw):
                captured_init.append(kw)
                self.loop = None
                self.server_pool = None

            def get_model_info(self):
                return {"sample_rate": 48000}

            def stop(self):
                pass

        fake_mod = types.ModuleType("nanovllm_voxcpm")
        fake_mod.VoxCPM = type("_FV", (), {"from_pretrained": staticmethod(lambda **kw: _FakeSrv(kw))})
        with mock.patch.dict(sys.modules, {"nanovllm_voxcpm": fake_mod}):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OPL_NANOVLLM_INFERENCE_TIMESTEPS", None)
                be_def = tb.NanoVllmTTSBackend("/tmp/m", device="cuda:0")
                self.assertEqual(be_def.inference_timesteps, 25)
                self.assertEqual(captured_init[-1]["inference_timesteps"], 25)
                be_def.close()

                be_exp = tb.NanoVllmTTSBackend("/tmp/m", device="cuda:0", inference_timesteps=8)
                self.assertEqual(be_exp.inference_timesteps, 8)
                self.assertEqual(captured_init[-1]["inference_timesteps"], 8)
                be_exp.close()

            with mock.patch.dict(os.environ, {"OPL_NANOVLLM_INFERENCE_TIMESTEPS": "16"}, clear=False):
                be_env = tb.NanoVllmTTSBackend("/tmp/m", device="cuda:0")
                self.assertEqual(be_env.inference_timesteps, 16)
                self.assertEqual(captured_init[-1]["inference_timesteps"], 16)
                be_env.close()

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPL_NANOVLLM_INFERENCE_TIMESTEPS", None)
            self.assertEqual(vd._resolve_configured_inference_timesteps("cuda", "nano_vllm"), 25)
            self.assertEqual(vd._resolve_configured_inference_timesteps("mps", "mlx"), 10)
        with tempfile.TemporaryDirectory() as td:
            pool = vd.WorkerPool(
                runtime_root=Path(td),
                model_root=Path(td),
                device="cuda",
                requested_backend="nano_vllm",
                max_workers=1,
                optimize=False,
                idle_unload_sec=60,
                max_temp_c=82,
                yield_foreign_vram_mib=4096,
                reject_foreign_vram_mib=6144,
            )
            try:
                snap = pool.health_snapshot_nonblocking()
                self.assertEqual(snap["inference_timesteps"], 25)
                self.assertEqual(snap["inference_timesteps_source"], "daemon_config")
            finally:
                pool.shutdown()

        # Verify router heartbeat posts `worker_node` and prefers server receipt `inference_timesteps`.
        hb_seen: list[dict] = []

        class _HbHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                hb_seen.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
                out = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _HbHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            with mock.patch.dict(
                os.environ,
                {
                    "OPL_ACTIVE_V3_LEASE_ID": "lease_test_1",
                    "OPL_ACTIVE_V3_CLAIM_TOKEN": "ctok_test_1",
                    "OPL_STATE_API_URL": url,
                    "OPL_STATE_BEARER_TOKEN": "tok123",
                },
                clear=False,
            ):
                self.assertTrue(fcr._report_active_v3_lease_worker_node("ws-4090"))
            self.assertEqual(len(hb_seen), 1)
            self.assertEqual(hb_seen[0]["path"], "/v1/leases/heartbeat")
            self.assertEqual(hb_seen[0]["body"]["worker_node"], "ws-4090")
            self.assertEqual(hb_seen[0]["auth"], "Bearer tok123")
        finally:
            srv.shutdown()
            srv.server_close()

        # Verify proxy prefers truthful server receipt `inference_timesteps` (e.g. 10) over requested 25.
        import io as _io
        import tarfile as _tf
        import urllib.parse as _up

        class _TtsHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                raw = b'{"ok":true,"streams_max":1}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                cl = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(cl)
                buf = _io.BytesIO()
                payload_wav = b"RIFF" + b"\x00" * 600
                with _tf.open(fileobj=buf, mode="w") as tf:
                    ti = _tf.TarInfo(name="k1.wav")
                    ti.size = len(payload_wav)
                    tf.addfile(ti, _io.BytesIO(payload_wav))
                tb_bytes = buf.getvalue()
                hdr = _up.quote(json.dumps({"ok": True, "tts_backend": "nano_vllm", "inference_timesteps": 10, "rtf": 0.4}))
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("X-Opl-Voxcpm-Receipt", hdr)
                self.send_header("Content-Length", str(len(tb_bytes)))
                self.end_headers()
                self.wfile.write(tb_bytes)

        tsrv = ThreadingHTTPServer(("127.0.0.1", 0), _TtsHandler)
        tth = threading.Thread(target=tsrv.serve_forever, daemon=True)
        tth.start()
        try:
            fake_node = fcp.LeasedCudaNode(
                node_id="gaofeng-workstation",
                ssh_alias="gaofeng-workstation",
                gpu_name="RTX 4090",
                score=100,
                lease_id="l1",
                generation=1,
                nonce="n1",
                owner_task="t1",
                ttl_seconds=300,
                daemon_url=f"http://127.0.0.1:{tsrv.server_address[1]}",
                daemon_formats=("tar",),
                max_shards=1,
            )
            px = fcr.FleetCudaWholeEpisodeProxy(fake_node, min_cuda_timesteps=25)
            try:
                with tempfile.TemporaryDirectory() as td2:
                    out_wav = Path(td2) / "k1.wav"
                    body = json.dumps({"reference": "/tmp/ref.wav", "beats": [{"key": "k1", "output": str(out_wav)}], "runtime_profile": {}}).encode("utf-8")
                    conn = _hc.HTTPConnection("127.0.0.1", px.port, timeout=10)
                    conn.request("POST", "/synthesize-shard", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
                    resp = conn.getresponse()
                    rdoc = json.loads(resp.read().decode("utf-8"))
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(rdoc["cuda_receipt"]["inference_timesteps"], 10)
            finally:
                px.close()
        finally:
            tsrv.shutdown()
            tsrv.server_close()

    def test_mix_looped_bgm_harmonic_master_denoise_default_on(self) -> None:
        if otc.np is None:
            self.skipTest("numpy not installed")
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            sr = 48000
            n = sr * 3
            t = otc.np.arange(n, dtype=otc.np.float64) / float(sr)
            rng = otc.np.random.default_rng(123)
            # 1s speech burst + 2s noisy pause hiss (-48 dBFS broadband hiss)
            voice = rng.standard_normal(n) * (10.0 ** (-48.0 / 20.0))
            burst_mask = (t >= 0.4) & (t <= 1.4)
            voice[burst_mask] += 0.22 * otc.np.sin(2.0 * math.pi * 195.0 * t[burst_mask])
            bgm = 0.08 * otc.np.sin(2.0 * math.pi * 261.63 * t) + 0.05 * otc.np.sin(2.0 * math.pi * 329.63 * t)

            v_wav = tdir / "voice.wav"
            b_wav = tdir / "bgm.wav"
            out_wav = tdir / "mixed.wav"
            for p_i, arr_i in ((v_wav, voice), (b_wav, bgm)):
                pcm = otc.np.clip(otc.np.rint(arr_i * 32767.0), -32768.0, 32767.0).astype("<i2")
                with wave.open(str(p_i), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())

            rep = mlb.mix_looped_bgm(v_wav, b_wav, out_wav)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["master_denoise"]["enabled"])
            self.assertTrue(out_wav.is_file())

    def test_auto_fleet_cuda_proxy_scope_defaults_single_node_and_honors_env(self) -> None:
        import os
        from unittest import mock

        seen_max_nodes: list[int] = []

        class _DummyPool:
            def __init__(self, max_n: int) -> None:
                self.nodes = [
                    fcp.LeasedCudaNode(
                        node_id="ws-4090",
                        ssh_alias="ws-4090",
                        gpu_name="RTX 4090",
                        score=600,
                        lease_id="l1",
                        generation=1,
                        nonce="n1",
                        owner_task="t1",
                        ttl_seconds=300,
                        daemon_url="http://127.0.0.1:19999",
                        daemon_formats=("tar",),
                        max_shards=1,
                    )
                ]
                self.max_n = max_n

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_acquire(**kwargs):
            seen_max_nodes.append(int(kwargs["max_nodes"]))
            return _DummyPool(int(kwargs["max_nodes"]))

        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td) / "model"
            model_dir.mkdir()
            (model_dir / "model.safetensors").write_bytes(b"\x00" * (10 * 1024 * 1024 + 16))
            settings = {"definition": "voxcpm_2", "model_root": str(model_dir)}
            base_env = {
                "OPL_AUTO_FLEET_CUDA": "1",
                "OPL_DISABLE_LOCAL_VOXCPM_DAEMON": "0",
                "OPL_FORCE_AUTO_FLEET_CUDA_IN_TESTS": "1",
                "OPL_BILI_DUAL_CUDA_PROXY_ACTIVE": "0",
                "OPL_FLEET_CUDA_PROXY_ACTIVE": "0",
                "OPL_LOCAL_VOXCPM_PORT": "18940",
            }
            with mock.patch.object(fcp, "acquire_cuda_pool", side_effect=_fake_acquire), mock.patch.object(
                fcr, "_probe_daemon_streams_max", return_value=2
            ):
                with mock.patch.dict(os.environ, base_env, clear=False):
                    os.environ.pop("OPL_AUTO_FLEET_CUDA_MAX_NODES", None)
                    with fcr.auto_fleet_cuda_proxy_scope(Path(td), settings) as rtr:
                        self.assertIsNotNone(rtr)
                with mock.patch.dict(os.environ, {**base_env, "OPL_AUTO_FLEET_CUDA_MAX_NODES": "2"}, clear=False):
                    with fcr.auto_fleet_cuda_proxy_scope(Path(td), settings) as rtr:
                        self.assertIsNotNone(rtr)
        self.assertEqual(seen_max_nodes, [1, 2])

    def test_acquire_cuda_pool_spreads_least_busy_and_preserves_lock_pid(self) -> None:
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            lock_dir = Path(td) / "locks"
            worker_py = Path(td) / "voxcpm_worker.py"
            worker_py.write_text("# stub\n", encoding="utf-8")
            nodes_meta = {
                "ws-4090": {"approved": True, "labels": ["cuda", "wsl"], "scheduling": {"priority": 600}},
                "ws-3090": {"approved": True, "labels": ["cuda", "wsl"], "scheduling": {"priority": 500}},
            }
            routes_map = {
                "ws-4090": {"lan_ssh": "ws-4090", "voxcpm_daemon_url": "http://127.0.0.1:28941"},
                "ws-3090": {"lan_ssh": "ws-3090", "voxcpm_daemon_url": "http://127.0.0.1:28942"},
            }
            cands = [{"node_id": "ws-4090", "score": 600}, {"node_id": "ws-3090", "score": 500}]

            # 1. Local flock counting spreads 4 consecutive single-node acquires as 4090, 3090, 4090, 3090
            #    even when remote /healthz still reports streams_busy=0.
            def _probe_zero(node_id, route, timeout=1.5):
                return (
                    route["voxcpm_daemon_url"],
                    {
                        "total_vram_mib": 24576,
                        "foreign_vram_mib": 0,
                        "temp_c": 40,
                        "streams_max": 2,
                        "streams_busy": 0,
                        "workers_max": 1,
                        "gpu_name": "RTX 4090" if node_id == "ws-4090" else "RTX 3090",
                        "formats": ["tar"],
                        "sub_engines": {"voice_engine": "2.8.1"},
                    },
                )

            held_pools = []
            with mock.patch.dict(os.environ, {"OPL_CUDA_USE_FLEET_SHARED_SLOTS": "0"}, clear=False), mock.patch.object(
                fcp, "LOCAL_GPU_COEXEC_LOCK_DIR", lock_dir
            ), mock.patch.object(
                fcp, "_read_cached_lease_snapshot", return_value={"leases": []}
            ), mock.patch.object(
                fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)
            ), mock.patch.object(
                fcp, "_discover_cuda_candidates", return_value=(list(cands), "")
            ), mock.patch.object(fcp, "_fast_screen_lan_node", return_value=(True, True)), mock.patch.object(
                fcp, "_probe_voxcpm_daemon", side_effect=_probe_zero
            ), mock.patch.object(fcp, "_sync_worker_and_anchors", return_value=None):
                try:
                    for _ in range(4):
                        p = fcp.acquire_cuda_pool(
                            owner_prefix="lb-test",
                            local_worker_py=worker_py,
                            max_nodes=1,
                            wait_if_busy=False,
                            allow_wake=False,
                        )
                        p.__enter__()
                        held_pools.append(p)
                    picked = [p.nodes[0].node_id for p in held_pools]
                    self.assertEqual(picked, ["ws-4090", "ws-3090", "ws-4090", "ws-3090"])

                    # Lock-contention must NOT truncate the active holder PID.
                    lock_0 = lock_dir / "ws-4090_dslot_0.lock"
                    self.assertEqual(lock_0.read_text(encoding="utf-8").strip(), str(os.getpid()))
                    self.assertIsNone(fcp._try_acquire_daemon_slot_lock("ws-4090", slot_cap=2))
                    self.assertEqual(lock_0.read_text(encoding="utf-8").strip(), str(os.getpid()))
                finally:
                    for p in held_pools:
                        p.__exit__(None, None, None)

                # 2. Remote /healthz reporting streams_busy=1 on ws-4090 routes first request to idle ws-3090.
                def _probe_4090_busy(node_id, route, timeout=1.5):
                    url, snap = _probe_zero(node_id, route, timeout=timeout)
                    if node_id == "ws-4090":
                        snap["streams_busy"] = 1
                    return url, snap

                with mock.patch.object(fcp, "_probe_voxcpm_daemon", side_effect=_probe_4090_busy):
                    p_idle = fcp.acquire_cuda_pool(
                        owner_prefix="lb-test-remote-busy",
                        local_worker_py=worker_py,
                        max_nodes=1,
                        wait_if_busy=False,
                        allow_wake=False,
                    )
                    p_idle.__enter__()
                    try:
                        self.assertEqual(p_idle.nodes[0].node_id, "ws-3090")
                    finally:
                        p_idle.__exit__(None, None, None)

    def test_fleet_shared_slot_lease_semantics_and_fail_open(self) -> None:
        import os
        from unittest import mock

        leases = [
            {"node_id": "ws-4090", "state": "leased", "exclusive_node": False, "exclusive_tags": [], "slots": 1},
            {"node_id": "ws-3090", "state": "leased", "exclusive_node": True, "exclusive_tags": ["gpu-exclusive"], "slots": 1},
            {"node_id": "ws-legacy", "state": "leased", "slots": 1},
        ]
        self.assertFalse(fcp._lease_list_blocks_gpu_node(leases, "ws-4090"))
        self.assertTrue(fcp._lease_list_blocks_gpu_node(leases, "ws-3090"))
        self.assertTrue(fcp._lease_list_blocks_gpu_node(leases, "ws-legacy"))
        self.assertEqual(fcp._count_fleet_active_slots("ws-4090", {"leases": leases}), 1)
        self.assertEqual(fcp._count_fleet_active_slots("ws-missing", {"leases": leases}), 0)

        with tempfile.TemporaryDirectory() as td:
            lock_dir = Path(td) / "locks"
            worker_py = Path(td) / "voxcpm_worker.py"
            worker_py.write_text("# stub\n", encoding="utf-8")
            nodes_meta = {
                "ws-4090": {"approved": True, "labels": ["cuda", "wsl"], "scheduling": {"priority": 600}},
                "ws-3090": {"approved": True, "labels": ["cuda", "wsl"], "scheduling": {"priority": 500}},
            }
            routes_map = {
                "ws-4090": {"lan_ssh": "ws-4090", "voxcpm_daemon_url": "http://127.0.0.1:28941"},
                "ws-3090": {"lan_ssh": "ws-3090", "voxcpm_daemon_url": "http://127.0.0.1:28942"},
            }
            cands = [{"node_id": "ws-4090", "score": 600}, {"node_id": "ws-3090", "score": 500}]
            fleet_calls: list[list[str]] = []

            def _probe(node_id, route, timeout=1.5):
                return (
                    route["voxcpm_daemon_url"],
                    {
                        "total_vram_mib": 24576,
                        "foreign_vram_mib": 0,
                        "temp_c": 40,
                        "streams_max": 2,
                        "streams_busy": 0,
                        "workers_max": 1,
                        "gpu_name": "RTX 4090" if node_id == "ws-4090" else "RTX 3090",
                        "formats": ["tar"],
                        "sub_engines": {"voice_engine": "2.8.1"},
                    },
                )

            def _fake_fleet(args, timeout=35):
                fleet_calls.append(list(args))
                if args[:2] == ["lease", "acquire"]:
                    return (
                        0,
                        {"lease": {"lease_id": "fl-123", "generation": 7, "nonce": "sec-abc", "slots": 1, "exclusive_node": False}},
                        "",
                    )
                return (0, {"ok": True}, "")

            with mock.patch.dict(os.environ, {"OPL_CUDA_USE_FLEET_SHARED_SLOTS": "1"}, clear=False), mock.patch.object(
                fcp, "LOCAL_GPU_COEXEC_LOCK_DIR", lock_dir
            ), mock.patch.object(
                fcp, "_read_cached_lease_snapshot", return_value={"leases": [leases[0]]}
            ), mock.patch.object(
                fcp, "_load_fleet_registry_and_routes", return_value=(nodes_meta, routes_map)
            ), mock.patch.object(
                fcp, "_discover_cuda_candidates", return_value=(list(cands), "")
            ), mock.patch.object(fcp, "_fast_screen_lan_node", return_value=(True, True)), mock.patch.object(
                fcp, "_probe_voxcpm_daemon", side_effect=_probe
            ), mock.patch.object(fcp, "_sync_worker_and_anchors", return_value=None), mock.patch.object(
                fcp, "_run_fleet_json", side_effect=_fake_fleet
            ):
                # ws-4090 already has 1 active shared slot in lease_snapshot -> pick idle ws-3090 via native opl-fleet
                p = fcp.acquire_cuda_pool(
                    owner_prefix="fleet-shared",
                    local_worker_py=worker_py,
                    max_nodes=1,
                    wait_if_busy=False,
                    allow_wake=False,
                )
                p.__enter__()
                try:
                    self.assertEqual(p.nodes[0].node_id, "ws-3090")
                    self.assertFalse(p.nodes[0].local_coexec_only)
                    self.assertEqual(p.nodes[0].lease_id, "fl-123")
                finally:
                    p.__exit__(None, None, None)
                self.assertEqual(fleet_calls[0][:3], ["lease", "acquire", "ws-3090"])
                self.assertIn("--shared-node", fleet_calls[0])
                self.assertEqual(fleet_calls[1][:3], ["lease", "release", "ws-3090"])

                # Transient CLI error fails open to local flock cleanly
                fleet_calls.clear()
                with mock.patch.object(fcp, "_run_fleet_json", return_value=(1, {}, "timeout")):
                    p2 = fcp.acquire_cuda_pool(
                        owner_prefix="fleet-fallback",
                        local_worker_py=worker_py,
                        max_nodes=1,
                        wait_if_busy=False,
                        allow_wake=False,
                    )
                    p2.__enter__()
                    try:
                        self.assertEqual(p2.nodes[0].node_id, "ws-3090")
                        self.assertTrue(p2.nodes[0].local_coexec_only)
                    finally:
                        p2.__exit__(None, None, None)

                # Explicit capacity rejection MUST be respected (skip node, do not bypass via flock)
                with mock.patch.object(
                    fcp, "_run_fleet_json", return_value=(1, {"error_code": "slot_capacity_exceeded"}, "slot_capacity_exceeded")
                ):
                    with self.assertRaises(RuntimeError):
                        fcp.acquire_cuda_pool(
                            owner_prefix="fleet-reject",
                            local_worker_py=worker_py,
                            max_nodes=1,
                            wait_if_busy=False,
                            allow_wake=False,
                        )

    def test_one_take_continuity_parallel_order_preserved(self) -> None:
        if otc.np is None:
            self.skipTest("numpy not installed")
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            sr = 24000
            specs = []
            for idx, freq in enumerate((180.0, 200.0, 220.0)):
                wav_p = tdir / f"b{idx}.wav"
                t = otc.np.arange(int(sr * 1.2), dtype=otc.np.float64) / float(sr)
                sig = 0.25 * otc.np.sin(2.0 * math.pi * freq * t)
                pcm = otc.np.clip(otc.np.rint(sig * 32767.0), -32768.0, 32767.0).astype("<i2")
                with wave.open(str(wav_p), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())
                specs.append({"id": f"B0{idx + 1}", "speaker": "spk_a", "text": "测试语音并行连续性处理结果。", "wav_path": wav_p, "skip_pace": True})
            res = otc.equalize_episode_takes(specs, tdir / "otc")
            self.assertEqual([Path(p).name for p in res["wav_paths"]], ["otc_000_final.wav", "otc_001_final.wav", "otc_002_final.wav"])
            self.assertEqual([b["id"] for b in res["telemetry"]["beats"]], ["B01", "B02", "B03"])


if __name__ == "__main__":
    unittest.main()
