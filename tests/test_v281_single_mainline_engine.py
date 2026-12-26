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
        self.assertIn("fleet_cuda_router.py", fcp.RUNTIME_SYNC_MODULES)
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
