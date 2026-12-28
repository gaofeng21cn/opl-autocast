#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for sole production voice backend `Breeze TTS 2` (`voice_engine = 3.0.0`)."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys
import unittest

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import breeze_homophone_compiler as bhc  # noqa: E402
import render_narration as rn  # noqa: E402
import tts_backends as tb  # noqa: E402
import tts_worker as tw  # noqa: E402


class TestBreezeTtsBackend(unittest.TestCase):
    def test_sampling_presets_and_sole_backend_resolution(self) -> None:
        tight = tb.resolve_sampling_preset("tight")
        mid = tb.resolve_sampling_preset("mid")
        self.assertIsInstance(tight, dict)
        self.assertIsInstance(mid, dict)
        self.assertIn("temperature", tight)
        self.assertIn("max_new_tokens", mid)
        self.assertLessEqual(float(tight["temperature"]), float(mid["temperature"]))

        eff_id, eff_ver, warn = tb.resolve_effective_tts_backend(None, device="cuda")
        self.assertEqual(eff_id, "breeze_tts_2")
        self.assertTrue(eff_ver)
        self.assertIsNone(warn)
        vox_id, vox_ver, vox_warn = tb.resolve_effective_tts_backend("voxcpm_2", device="cuda")
        self.assertEqual(vox_id, "voxcpm_2")
        self.assertEqual(vox_ver, "voxcpm_2")
        self.assertIsNone(vox_warn)
        cb_id, cb_ver, cb_warn = tb.resolve_effective_tts_backend("chatterbox_mtl", device="cuda")
        self.assertEqual(cb_id, "chatterbox")
        self.assertEqual(cb_ver, "chatterbox")
        self.assertIsNone(cb_warn)
        with self.assertRaises(ValueError):
            tb.resolve_effective_tts_backend("legacy_unknown_engine", device="cuda")

    def test_three_synthesis_modes_and_cantonese_cfg_hard_reject(self) -> None:
        self.assertEqual(
            tb.validate_breeze_request_mode({"synthesis_mode": "single_turn", "language": "zh", "guidance_scale": 1.0}),
            "single_turn",
        )
        self.assertEqual(
            tb.validate_breeze_request_mode({
                "synthesis_mode": "two_turn",
                "language": "yue",
                "guidance_scale": 1.0,
                "two_turn_anchor_pair": [{"wav": "a.wav", "text": "甲"}, {"wav": "b.wav", "text": "乙"}],
            }),
            "two_turn",
        )
        self.assertEqual(
            tb.validate_breeze_request_mode({
                "synthesis_mode": "cross_lingual_edit",
                "language": "en",
                "guidance_scale": 4.0,
                "instruction": "Warm male documentary host",
            }),
            "cross_lingual_edit",
        )
        # Cantonese + cfg > 1.0 MUST be hard-rejected
        with self.assertRaises(ValueError):
            tb.validate_breeze_request_mode({
                "synthesis_mode": "two_turn",
                "language": "yue",
                "guidance_scale": 4.0,
                "instruction": "Speak Cantonese",
                "two_turn_anchor_pair": [{"wav": "a.wav", "text": "甲"}, {"wav": "b.wav", "text": "乙"}],
            })

    def test_upsample_24k_to_48k_exact_length_ratio(self) -> None:
        t = np.arange(24000, dtype=np.float32) / 24000.0
        wav24 = 0.25 * np.sin(2.0 * math.pi * 440.0 * t)
        wav48 = tb.upsample_24k_to_48k(wav24, 24000, 48000)
        self.assertEqual(len(wav48), 48000)
        self.assertFalse(np.isnan(wav48).any())

    def test_6d_sanity_guards_catch_clipping_silence_and_hiss(self) -> None:
        limits = tw.resolve_f0_guard_limits(180.0, {"f0_guard": True})
        clean = {
            "f0_med": 180.0,
            "f0_p98": 210.0,
            "voiced_frames": 40,
            "intra_f0_span_st": 1.2,
            "peak_abs": 0.65,
            "active_rms_db": -19.5,
            "p80_pause_db": -48.0,
        }
        p_clean, _ = tw.score_f0_guard(clean, 180.0, limits)
        clip = {**clean, "peak_abs": 0.9995}
        silent = {**clean, "active_rms_db": -45.0}
        hiss = {**clean, "p80_pause_db": -36.0}
        for bad in (clip, silent, hiss):
            p_bad, reasons = tw.score_f0_guard(bad, 180.0, limits)
            self.assertGreater(p_bad, p_clean)
            self.assertTrue(reasons)

    def test_dr_mie_verbatim_and_homophone_compiler_no_braces(self) -> None:
        out_zh = rn.prepare_model_text("大家好，我是Dr.咩，聊聊<粘连|ZHAN1 LIAN2>和发酵。", "breeze_tts_2", lang="zh")
        self.assertIn("Dr.咩", out_zh)
        self.assertNotIn("{", out_zh)
        self.assertNotIn("刀客特", out_zh)
        self.assertNotIn("D AA1 K T ER0", out_zh)
        out_yue = rn.prepare_model_text("各位街坊，我系Dr.咩。", "breeze_tts_2", lang="yue")
        self.assertIn("咩医生", out_yue)
        self.assertNotIn("Dr.咩", out_yue)
        # Ensure legacy two-turn anchor pair helper preserves brand pair without single-anchor override
        rn_src = Path(rn.__file__).read_text(encoding="utf-8")
        self.assertIn("brand_anchor_pair", rn_src)
        self.assertIn("two_turn_anchor_pair", rn_src)
        self.assertFalse(hasattr(rn, "voxcpm_text"))

    def test_worker_sub_engines_and_zero_legacy_files(self) -> None:
        se_path = SCRIPTS_DIR.parent / "worker_sub_engines.json"
        se_doc = json.loads(se_path.read_text(encoding="utf-8"))
        self.assertEqual(se_doc["sub_engines"]["voice_engine"], "3.0.0")
        self.assertFalse((SCRIPTS_DIR / "voxcpm_worker.py").exists())
        self.assertFalse((SCRIPTS_DIR / "voxcpm_daemon.py").exists())
        self.assertFalse((SCRIPTS_DIR.parent / "backends/voxcpm").exists())

    def test_normalize_breeze_device(self) -> None:
        from types import SimpleNamespace

        fake_cuda = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: True),
            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
        )
        fake_mps = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: False),
            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
        )
        self.assertEqual(tb.normalize_breeze_device("cuda", fake_cuda), "cuda:0")
        self.assertEqual(tb.normalize_breeze_device("auto", fake_cuda), "cuda:0")
        self.assertEqual(tb.normalize_breeze_device("auto", fake_mps), "mps")
        self.assertEqual(tb.normalize_breeze_device("cuda:1", fake_cuda), "cuda:1")
        self.assertEqual(tb.normalize_breeze_device("mps", fake_mps), "mps")

    def test_voxcpm_plugin_worker_build_target_text_never_leaks_direction_in_continuation(self) -> None:
        import voxcpm_plugin_worker as vw

        self.assertEqual(
            vw.build_target_text("各位街坊", "广东话，广州女医生", "阿公阿婆平时饮汤"),
            "各位街坊",
        )
        self.assertEqual(
            vw.build_target_text("各位街坊", "广东话", ""),
            "(广东话)各位街坊",
        )
        self.assertEqual(
            vw.build_target_text("各位街坊", "广东话", "", disable_direction_prefix=True),
            "各位街坊",
        )
        self.assertEqual(vw.normalize_continuation_prompt_text("Hello world"), "Hello world ")
        self.assertEqual(vw.normalize_continuation_prompt_text("阿公阿婆"), "阿公阿婆")


if __name__ == "__main__":
    unittest.main()
