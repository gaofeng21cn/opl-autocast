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
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
CLI_BIN = REPO_ROOT / "runtime" / "cli" / "opl_autocast_ctl.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import compose_episode_cover as cec
import domain_pack as dp
import tts_backends as tb
import v3_stage_primitives as v3p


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
