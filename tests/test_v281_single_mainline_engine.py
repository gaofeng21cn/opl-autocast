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


if __name__ == "__main__":
    unittest.main()
