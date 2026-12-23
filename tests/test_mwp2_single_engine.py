#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for M-WP2 AutoCast single-engine unification (`test_mwp2_single_engine.py`):
- DomainPack schema validation & runtime loader (`domain_pack.py`)
- Pure-memory word-level safe `build_srt_from_alignment` (< 50ms/ep, zero CJK/ASCII word splits)
- Pluggable `TTSBackend` capability probing, graceful fallback, and intra-batch candidate waves
- Contract A CLI subcommands (`compile-digest`, `materialize-stage`, `verify-stage`, `run-season-manifest`)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
CLI_BIN = REPO_ROOT / "runtime" / "cli" / "opl_autocast_ctl.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compose_episode_cover as cec
import domain_pack as dp
import tts_backends as tb
import v3_stage_primitives as v3p

try:
    import voxcpm_worker as vw
except ModuleNotFoundError:
    vw = None  # type: ignore


class _FakeBatchBackend:
    backend_id = "nano_vllm"
    sample_rate = 24000
    optimized = True
    load_seconds = 0.01

    def __init__(self, penalties_by_seed_offset: list[float]) -> None:
        self.penalties = penalties_by_seed_offset
        self.batch_calls: list[list[int]] = []

    def build_prompt_cache(self, **kwargs):
        return {"mode": "reference", **kwargs}

    def merge_prompt_cache(self, base_cache, prompt_text, pred_feat_cpu):
        return None

    def generate_candidates_batch(self, *, target_text, prompt_cache, candidate_seeds, candidate_cfgs, base_settings):
        self.batch_calls.append(list(candidate_seeds))
        out = []
        for idx, s_val in enumerate(candidate_seeds):
            # Encode candidate index into synthetic non-zero waveform tuple/list or ndarray
            sample = [0.25, 0.35, float(idx + 1) * 0.1]
            if tb.np is not None:
                sample = tb.np.asarray(sample, dtype=tb.np.float32)
            out.append((sample, None))
        return out


class TestMwp2SingleEngine(unittest.TestCase):
    def test_default_domain_pack_loads_and_validates(self) -> None:
        pack = dp.load_domain_pack(REPO_ROOT / "contracts" / "default_domain_pack.json")
        self.assertEqual(pack["schema"], "opl.autocast.domain_pack.v1")
        self.assertIn("cover_theme", pack)
        self.assertIn("sound_palette", pack)
        palette = dp.resolve_sound_palette(pack)
        self.assertEqual(palette["style_id"], "papercut_theatre")
        self.assertEqual(palette["voice_recipe"]["loudness_lufs"], -16.0)

    def test_domain_pack_env_alias_roots_map_and_versioned_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            v_old = root / "packages/med-autocast/0.9.0"
            v_new = root / "packages/med-autocast/0.14.0"
            eng_ver = root / "packages/opl-autocast/0.6.0"
            for d in (v_old, v_new, eng_ver):
                d.mkdir(parents=True)
            (v_old / "domain_pack.json").write_text(
                json.dumps({"schema": "opl.autocast.domain_pack.v1", "id": "medical-old", "package_id": "med-autocast"}),
                encoding="utf-8",
            )
            (v_new / "domain_pack.json").write_text(
                json.dumps({"schema": "opl.autocast.domain_pack.v1", "id": "medical", "package_id": "med-autocast"}),
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"OPL_DOMAIN_PACK_PATH": str(v_new / "domain_pack.json")}, clear=False):
                os.environ.pop("OPL_DOMAIN_PACK", None)
                self.assertEqual(dp.load_domain_pack()["id"], "medical")

            with mock.patch.dict(
                os.environ,
                {"OPL_PACKAGE_ROOTS_JSON": json.dumps({"med-autocast": str(v_new)})},
                clear=False,
            ):
                os.environ.pop("OPL_DOMAIN_PACK", None)
                os.environ.pop("OPL_DOMAIN_PACK_PATH", None)
                self.assertEqual(dp.load_domain_pack("med-autocast")["id"], "medical")
                self.assertEqual(dp.load_domain_pack("medical")["id"], "medical")

            with mock.patch.object(dp, "ENGINE_ROOT", eng_ver), mock.patch.dict(os.environ, {}, clear=False):
                for k in ("OPL_DOMAIN_PACK", "OPL_DOMAIN_PACK_PATH", "OPL_PACKAGE_ROOTS_JSON"):
                    os.environ.pop(k, None)
                loaded = dp.load_domain_pack("med-autocast")
                self.assertEqual(loaded["id"], "medical")
                self.assertEqual(loaded["_pack_dir"], str(v_new.resolve()))

    def test_pure_memory_build_srt_from_alignment_speed_and_no_split(self) -> None:
        segs = [
            {
                "index": 0,
                "spoken_text": "为什么幽门螺杆菌和胃食管反流常常同时困扰上班族，今天Dr.咩用立体剪纸讲明白。",
                "subtitle_text": "为什么幽门螺杆菌和胃食管反流常常同时困扰上班族，今天Dr.咩用立体剪纸讲明白。",
                "pause_ms": 180,
                "duration_ms": None,
            },
            {
                "index": 1,
                "spoken_text": "《神谱》记载普罗米修斯在奥林匹斯盗火，Proto-Indo-European词根跨越欧亚大陆。",
                "subtitle_text": "《神谱》记载普罗米修斯在奥林匹斯盗火，Proto-Indo-European词根跨越欧亚大陆。",
                "pause_ms": 180,
                "duration_ms": None,
            },
        ]
        align_doc = v3p.emit_audio_alignment_doc(segs, 14500, audio_sha256="deadbeef")
        t0 = time.perf_counter()
        srt_bytes = v3p.build_srt_from_alignment(align_doc, max_cjk_cols=21.5)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 200.0, f"Pure-memory build_srt took {elapsed_ms:.2f}ms")

        srt_txt = srt_bytes.decode("utf-8")
        for term in ("幽门螺杆菌", "胃食管反流", "Dr.咩", "《神谱》", "普罗米修斯", "奥林匹斯"):
            self.assertIn(term, srt_txt, f"Compound term {term} was split across cues: {srt_txt}")

        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "video.srt"
            sp.write_bytes(srt_bytes)
            inv = v3p.verify_stage_invariants("srt", sp, expected_duration_ms=14500)
            self.assertTrue(inv["ok"])
            self.assertGreaterEqual(inv["cue_count"], 3)

    def test_tts_backend_graceful_degradation_and_parallel_waves(self) -> None:
        fake_probe = {
            "available_backends": ["pytorch_legacy"],
            "capabilities": {
                "pytorch_legacy": {"ready": True, "triton": True},
                "nano_vllm": {"ready": False, "missing_wheels": ["nano_vllm_voxcpm", "flash_attn"]},
                "mlx": {"ready": False, "missing_wheels": ["mlx", "mlx_audio"]},
            },
        }
        req, eff, reason = tb.resolve_effective_tts_backend("nano_vllm", device="cuda", probe=fake_probe)
        self.assertEqual(req, "nano_vllm")
        self.assertEqual(eff, "pytorch_legacy")
        self.assertIn("degraded_to_pytorch_legacy", str(reason))

        # Continuous batching backend evaluates all 4 candidates in 1 parallel wave!
        penalties = [18.5, 9.2, 0.0, 4.1]
        idx_box = {"i": 0}

        def _eval_fn(_audio):
            i = idx_box["i"]
            idx_box["i"] += 1
            p = penalties[i]
            return p, {"f0_med": 182.0}, ([] if p == 0.0 else ["f0_jump"])

        fake_be = _FakeBatchBackend(penalties)
        best_pen, _aud, _ac, _reas, attempts, _feat, waves = tb.select_best_candidate_from_waves(
            backend=fake_be,
            target_text="测试连续批处理候选重采样",
            prompt_cache={"mode": "reference"},
            base_seed=1601,
            base_cfg=2.0,
            max_attempts=4,
            batch_width=4,
            base_settings={"inference_timesteps": 10},
            eval_fn=_eval_fn,
        )
        self.assertEqual(best_pen, 0.0)
        self.assertEqual(waves, 1, "Continuous batching backend must evaluate wave in 1 batched call")
        self.assertEqual(attempts, 3)
        self.assertEqual(len(fake_be.batch_calls[0]), 4)

    def test_auto_backend_canary_default_and_accelerate_flag(self) -> None:
        both_probe = {
            "available_backends": ["pytorch_legacy", "nano_vllm", "mlx"],
            "capabilities": {
                "pytorch_legacy": {"ready": True},
                "nano_vllm": {"ready": True, "missing_wheels": []},
                "mlx": {"ready": True, "missing_wheels": []},
            },
        }
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPL_TTS_AUTO_ACCELERATE", None)
            self.assertEqual(tb.resolve_effective_tts_backend("auto", device="cuda", probe=both_probe), ("auto", "pytorch_legacy", None))
            self.assertEqual(tb.resolve_effective_tts_backend("auto", device="mps", probe=both_probe), ("auto", "pytorch_legacy", None))
            self.assertEqual(tb.resolve_effective_tts_backend("nano_vllm", device="cuda", probe=both_probe), ("nano_vllm", "nano_vllm", None))
            self.assertEqual(tb.resolve_effective_tts_backend("mlx", device="mps", probe=both_probe), ("mlx", "mlx", None))
        with mock.patch.dict(os.environ, {"OPL_TTS_AUTO_ACCELERATE": "1"}, clear=False):
            self.assertEqual(tb.resolve_effective_tts_backend("auto", device="cuda", probe=both_probe), ("auto", "nano_vllm", None))
            self.assertEqual(tb.resolve_effective_tts_backend("auto", device="mps", probe=both_probe), ("auto", "mlx", None))

    def test_nanovllm_backend_real_api_batching_and_close(self) -> None:
        import asyncio

        stopped = {"count": 0}
        seen_calls: list[dict] = []

        class _FakePool:
            async def generate(self, **kwargs):
                seen_calls.append(kwargs)
                yield [0.1, 0.2]
                yield [0.3, 0.4]

        class _FakeServer:
            def __init__(self, init_kwargs):
                self.init_kwargs = init_kwargs
                self.loop = asyncio.new_event_loop()
                self.server_pool = _FakePool()

            def get_model_info(self):
                return {"sample_rate": 48000, "output_sample_rate": 48000}

            def encode_latents(self, raw_bytes, wav_format):
                assert wav_format == "wav"
                return b"lat:" + raw_bytes[:4]

            def stop(self):
                stopped["count"] += 1
                self.loop.close()

        class _FakeVoxCPM:
            @staticmethod
            def from_pretrained(**kwargs):
                return _FakeServer(kwargs)

        fake_mod = types.ModuleType("nanovllm_voxcpm")
        fake_mod.VoxCPM = _FakeVoxCPM

        with tempfile.TemporaryDirectory() as td:
            ref_wav = Path(td) / "ref.wav"
            ref_wav.write_bytes(b"RIFF1234")
            with mock.patch.dict(sys.modules, {"nanovllm_voxcpm": fake_mod}):
                be = tb.NanoVllmTTSBackend("/tmp/m", device="cuda:1", inference_timesteps=8)
                self.assertEqual(be.sample_rate, 48000)
                self.assertEqual(be._server.init_kwargs["devices"], [1])
                # Unpaired prompt_text without prompt_wav must clear prompt_text
                pc = be.build_prompt_cache(reference_wav_path=str(ref_wav), prompt_text="孤立文本")
                self.assertEqual(pc["mode"], "reference")
                self.assertEqual(pc["prompt_text"], "")
                self.assertIsNone(pc["prompt_latents"])
                out = be.generate_candidates_batch(
                    target_text="测试文本",
                    prompt_cache=pc,
                    candidate_seeds=[11, 22],
                    candidate_cfgs=[2.0, 1.9],
                    base_settings={"max_len": 4096},
                )
                self.assertEqual(len(out), 2)
                self.assertEqual(len(seen_calls), 2)
                self.assertEqual(seen_calls[0]["max_generate_length"], 2000)
                self.assertEqual(len(out[0][0]), 4)
                fake_sf = types.ModuleType("soundfile")
                fake_sf.write = lambda dst, _data, _sr, format="WAV": dst.write(b"WAV1") if hasattr(dst, "write") else Path(dst).write_bytes(b"WAV1")
                with mock.patch.dict(sys.modules, {"soundfile": fake_sf}):
                    merged = be.merge_prompt_cache(pc, "续接锚点文本", out[0][1])
                self.assertIsNotNone(merged)
                self.assertEqual(merged["mode"], "combined")
                self.assertEqual(merged["prompt_text"], "续接锚点文本")
                self.assertEqual(merged["prompt_latents"], b"lat:WAV1")
                be.close()
                be.close()
                self.assertEqual(stopped["count"], 1)

    def test_mlx_backend_real_api_modes_and_generator_unpack(self) -> None:
        calls: list[dict] = []
        compiled = {"count": 0}
        cleared = {"count": 0}

        class _GenRes:
            def __init__(self, arr):
                self.audio = arr

        class _FakeMlxModel:
            sample_rate = 48000

            def compile_model(self):
                compiled["count"] += 1

            def generate(self, **kwargs):
                calls.append(kwargs)
                yield _GenRes([0.2, -0.2, 0.4])

        fake_mlx_core = types.ModuleType("mlx.core")
        fake_mlx_core.random = types.SimpleNamespace(seed=lambda _s: None)
        fake_mlx_core.clear_cache = lambda: cleared.__setitem__("count", cleared["count"] + 1)
        fake_mlx_pkg = types.ModuleType("mlx")
        fake_mlx_pkg.core = fake_mlx_core
        fake_utils = types.ModuleType("mlx_audio.tts.utils")
        fake_utils.load_model = lambda _p: _FakeMlxModel()
        fake_tts = types.ModuleType("mlx_audio.tts")
        fake_tts.utils = fake_utils
        fake_pkg = types.ModuleType("mlx_audio")
        fake_pkg.tts = fake_tts

        with mock.patch.dict(
            sys.modules,
            {
                "mlx": fake_mlx_pkg,
                "mlx.core": fake_mlx_core,
                "mlx_audio": fake_pkg,
                "mlx_audio.tts": fake_tts,
                "mlx_audio.tts.utils": fake_utils,
            },
        ), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPL_MLX_COMPILE", None)
            be_default = tb.MlxAudioTTSBackend("/tmp/voxcpm2")
            self.assertEqual(compiled["count"], 0)
            be_default.close()

        with mock.patch.dict(
            sys.modules,
            {
                "mlx": fake_mlx_pkg,
                "mlx.core": fake_mlx_core,
                "mlx_audio": fake_pkg,
                "mlx_audio.tts": fake_tts,
                "mlx_audio.tts.utils": fake_utils,
            },
        ), mock.patch.dict(os.environ, {"OPL_MLX_COMPILE": "1"}, clear=False):
            be = tb.MlxAudioTTSBackend("/tmp/voxcpm2")
            self.assertEqual(be.sample_rate, 48000)
            self.assertEqual(compiled["count"], 1)
            pc_ref = be.build_prompt_cache(reference_wav_path="/a/ref.wav", prompt_text="缺音频")
            self.assertEqual(pc_ref["mode"], "reference")
            self.assertIsNone(pc_ref["prompt_wav_path"])
            be.generate_candidates_batch(
                target_text="你好世界",
                prompt_cache=pc_ref,
                candidate_seeds=[1],
                candidate_cfgs=[2.0],
                base_settings={"inference_timesteps": 12, "max_len": 4096},
            )
            self.assertEqual(calls[-1]["ref_audio"], "/a/ref.wav")
            self.assertIsNone(calls[-1]["prompt_audio"])
            self.assertIsNone(calls[-1]["prompt_text"])
            self.assertEqual(calls[-1]["inference_timesteps"], 12)
            self.assertEqual(calls[-1]["max_tokens"], 2000)
            pc_comb = be.build_prompt_cache(reference_wav_path="/a/ref.wav", prompt_wav_path="/a/p.wav", prompt_text="锚点 ")
            self.assertEqual(pc_comb["mode"], "combined")
            out = be.generate_candidates_batch(
                target_text="第二句",
                prompt_cache=pc_comb,
                candidate_seeds=[2],
                candidate_cfgs=[2.0],
                base_settings={"inference_timesteps": 10},
            )
            self.assertEqual(calls[-1]["prompt_audio"], "/a/p.wav")
            self.assertEqual(calls[-1]["prompt_text"], "锚点")
            self.assertEqual(len(out[0][0]), 3)
            self.assertGreaterEqual(cleared["count"], 2)
            fake_sf = types.ModuleType("soundfile")
            fake_sf.write = lambda dst, _data, _sr, format="WAV": Path(dst).write_bytes(b"WAV2")
            with mock.patch.dict(sys.modules, {"soundfile": fake_sf}):
                merged = be.merge_prompt_cache(pc_ref, "MLX锚点", out[0][1])
            self.assertIsNotNone(merged)
            self.assertEqual(merged["mode"], "combined")
            self.assertTrue(Path(merged["prompt_wav_path"]).is_file())
            tmp_anchor = Path(merged["prompt_wav_path"])
            be.close()
            self.assertFalse(tmp_anchor.exists())

            # Sequential MLX backend probes candidate 0 first so penalty == 0.0 exits in 1 call
            seq_be = _FakeBatchBackend([0.0, 5.0, 5.0])
            seq_be.backend_id = "mlx"
            best_pen, _aud, _ac, _reas, attempts, _feat, waves = tb.select_best_candidate_from_waves(
                backend=seq_be,
                target_text="MLX单候选早停测试",
                prompt_cache={"mode": "reference"},
                base_seed=1601,
                base_cfg=2.0,
                max_attempts=4,
                batch_width=3,
                base_settings={"inference_timesteps": 10},
                eval_fn=lambda _a: (0.0, {"f0_med": 182.0}, []),
            )
            self.assertEqual(best_pen, 0.0)
            self.assertEqual(attempts, 1)
            self.assertEqual(waves, 1)
            self.assertEqual(len(seq_be.batch_calls[0]), 1)

    def test_probe_tts_backends_distinguishes_symlinked_venv_python(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_venv_py = Path(td) / "python"
            os.symlink(sys.executable, fake_venv_py)
            fake_out = json.dumps({m: (m in ("nanovllm_voxcpm", "flash_attn")) for m in tb._PROBE_MODULES})
            fake_cp = subprocess.CompletedProcess(args=[str(fake_venv_py)], returncode=0, stdout=fake_out, stderr="")
            with mock.patch.object(subprocess, "run", return_value=fake_cp) as m_run:
                res = tb.probe_tts_backends(fake_venv_py)
            self.assertEqual(m_run.call_count, 1)
            self.assertEqual(res["available_backends"], ["nano_vllm"])
            self.assertTrue(res["capabilities"]["nano_vllm"]["ready"])
        # Verify torch=None safety in voxcpm_worker._sync_device when optional numpy/runtime deps are installed
        if vw is not None:
            vw._sync_device(None, "mps")

    def test_nanovllm_wave0_width_and_multibeat_microbatch_strict_order(self) -> None:
        # 1. Wave-0 width=2 early-stops on penalty==0.0 without wasting 4-way compute
        fake_be = _FakeBatchBackend([5.0, 0.0, 9.0, 9.0])
        idx_box = {"i": 0}

        def _eval_w0(_a):
            p = fake_be.penalties[idx_box["i"]]
            idx_box["i"] += 1
            return p, {"f0_med": 182.0}, ([] if p == 0.0 else ["f0_jump"])

        pen, _a, _ac, _r, attempts, _f, waves = tb.select_best_candidate_from_waves(
            backend=fake_be,
            target_text="波次收紧测试",
            prompt_cache={"mode": "reference"},
            base_seed=1601,
            base_cfg=2.0,
            max_attempts=5,
            batch_width=4,
            base_settings={"inference_timesteps": 10, "wave0_width": 2},
            eval_fn=_eval_w0,
        )
        self.assertEqual(pen, 0.0)
        self.assertEqual(waves, 1)
        self.assertEqual(attempts, 2)
        self.assertEqual(len(fake_be.batch_calls[0]), 2)

        # 2. Precomputed Wave-0 retries cleanly when neither candidate hits 0.0
        fake_be2 = _FakeBatchBackend([12.0, 8.0, 0.0])
        idx_box2 = {"i": 0}

        def _eval_retry(_a):
            p = fake_be2.penalties[idx_box2["i"]]
            idx_box2["i"] += 1
            return p, {"f0_med": 182.0}, ([] if p == 0.0 else ["f0_jump"])

        pre_w0 = [([0.1, 0.2], None), ([0.3, 0.4], None)]
        if tb.np is not None:
            pre_w0 = [(tb.np.asarray(x, dtype=tb.np.float32), None) for x, _ in pre_w0]
        pen2, _a2, _ac2, _r2, attempts2, _f2, waves2 = tb.select_best_candidate_from_waves(
            backend=fake_be2,
            target_text="微批定向重试测试",
            prompt_cache={"mode": "reference"},
            base_seed=1601,
            base_cfg=2.0,
            max_attempts=5,
            batch_width=4,
            base_settings={"inference_timesteps": 10, "wave0_width": 2},
            eval_fn=_eval_retry,
            precomputed_wave0=pre_w0,
        )
        self.assertEqual(pen2, 0.0)
        self.assertEqual(waves2, 2)
        self.assertEqual(attempts2, 3)
        self.assertEqual(len(fake_be2.batch_calls), 1)
        self.assertEqual(len(fake_be2.batch_calls[0]), 3)

        # 3. NanoVllmTTSBackend.generate_multi_beat_candidates_batch packs K beats into ONE gather
        import asyncio

        seen_reqs: list[dict] = []

        class _MultiPool:
            async def generate(self, **kwargs):
                seen_reqs.append(kwargs)
                yield [0.2, 0.3]

        class _MultiServer:
            def __init__(self):
                self.loop = asyncio.new_event_loop()
                self.server_pool = _MultiPool()

            def get_model_info(self):
                return {"sample_rate": 48000}

            def stop(self):
                self.loop.close()

        class _MultiVox:
            @staticmethod
            def from_pretrained(**_kw):
                return _MultiServer()

        fake_mod = types.ModuleType("nanovllm_voxcpm")
        fake_mod.VoxCPM = _MultiVox
        with mock.patch.dict(sys.modules, {"nanovllm_voxcpm": fake_mod}):
            be = tb.NanoVllmTTSBackend("/tmp/m", device="cuda:0")
            try:
                pc = {"mode": "combined", "ref_audio_latents": b"ref", "prompt_latents": b"p", "prompt_text": "hi "}
                grouped = be.generate_multi_beat_candidates_batch([
                    {"target_text": "句1", "prompt_cache": pc, "candidate_seeds": [1, 2], "candidate_cfgs": [2.0, 1.9], "base_settings": {}},
                    {"target_text": "句2", "prompt_cache": pc, "candidate_seeds": [3, 4], "candidate_cfgs": [2.0, 1.9], "base_settings": {}},
                ])
                self.assertEqual(len(grouped), 2)
                self.assertEqual(len(grouped[0]), 2)
                self.assertEqual(len(grouped[1]), 2)
                self.assertEqual(len(seen_reqs), 4)
            finally:
                be.close()

    def test_contract_a_cli_season_manifest_execution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            manifest = {
                "schema": "opl.season_manifest.v1",
                "series_id": "gout_s01",
                "series_display_name": "痛风科普第一季",
                "owner_account_id": "dr-mie",
                "episodes": [
                    {
                        "item_id": "01_uric_acid",
                        "number": 1,
                        "title": "尿酸结晶如何引发关节滑膜炎",
                        "xhs_title": "尿酸结晶与滑膜炎",
                        "segments": [
                            {"spoken_text": "痛风急性发作时关节红肿热痛。", "subtitle_text": "痛风急性发作时关节红肿热痛。"}
                        ],
                    }
                ],
            }
            mp = tdir / "season.json"
            mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            cp = subprocess.run(
                [sys.executable, str(CLI_BIN), "run-season-manifest", "--manifest", str(mp), "--work-root", str(tdir / "out")],
                capture_output=True,
                text=True,
                check=True,
            )
            doc = json.loads(cp.stdout)
            self.assertTrue(doc["ok"])
            self.assertEqual(doc["episode_count"], 1)
            cov_p = Path(doc["episodes"][0]["cover"])
            self.assertEqual(cec.read_image_dimensions_fast(cov_p), (1440, 1080))


if __name__ == "__main__":
    unittest.main()
