#!/usr/bin/env python3
"""Unit tests for the Unified Multi-Plugin TTS Scheduler and full-blooded VoxCPM2 / Chatterbox plugins."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tts_engine_plugins as plugins  # noqa: E402
import voxcpm_plugin_backends as vpb  # noqa: E402
import voxcpm_plugin_worker as vpw  # noqa: E402


class TestTtsEnginePlugins(unittest.TestCase):
    def test_canonicalize_plugin_ids(self) -> None:
        self.assertEqual(plugins.canonicalize_plugin_id(None), "breeze_tts_2")
        self.assertEqual(plugins.canonicalize_plugin_id("auto"), "breeze_tts_2")
        self.assertEqual(plugins.canonicalize_plugin_id("voxcpm2"), "voxcpm_2")
        self.assertEqual(plugins.canonicalize_plugin_id("voxcpm_2"), "voxcpm_2")
        self.assertEqual(plugins.canonicalize_plugin_id("chatterbox_mtl"), "chatterbox")
        self.assertEqual(plugins.canonicalize_plugin_id("chatterbox"), "chatterbox")

    def test_voxcpm_plugin_prefers_nanovllm_and_falls_back_to_pytorch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rt = root / "breeze-tts-prod"
            vox = root / "voxcpm-root"
            (rt / "anchors").mkdir(parents=True)
            (vox / "models/VoxCPM2").mkdir(parents=True)
            (vox / ".venv-nanovllm/bin").mkdir(parents=True)
            (vox / ".venv/bin").mkdir(parents=True)
            nano_py = vox / ".venv-nanovllm/bin/python"
            pt_py = vox / ".venv/bin/python"
            nano_py.write_text("#!/bin/sh\n", encoding="utf-8")
            pt_py.write_text("#!/bin/sh\n", encoding="utf-8")
            nano_py.chmod(0o755)
            pt_py.chmod(0o755)

            with patch.dict(os.environ, {"OPL_VOXCPM_ROOT": str(vox), "OPL_VOXCPM_DISABLE_NANOVLLM": "0"}, clear=False):
                spec = plugins.resolve_plugin_runtime("voxcpm_2", runtime_root=rt, device="cuda")
                self.assertIsNotNone(spec)
                assert spec is not None
                self.assertEqual(spec.variant, "nano_vllm")
                self.assertEqual(spec.venv_py, Path(os.path.abspath(str(nano_py))))
                self.assertFalse(spec.supports_multi_worker)
                self.assertIn("nano_vllm", spec.extra_args)
                self.assertIn("25", spec.extra_args)
                self.assertEqual(spec.worker_py.name, "voxcpm_plugin_worker.py")

            with patch.dict(os.environ, {"OPL_VOXCPM_ROOT": str(vox), "OPL_VOXCPM_DISABLE_NANOVLLM": "1"}, clear=False):
                spec_pt = plugins.resolve_plugin_runtime("voxcpm_2", runtime_root=rt, device="cuda")
                self.assertIsNotNone(spec_pt)
                assert spec_pt is not None
                self.assertEqual(spec_pt.variant, "pytorch_legacy")
                self.assertEqual(spec_pt.venv_py, Path(os.path.abspath(str(pt_py))))
                self.assertIn("pytorch_legacy", spec_pt.extra_args)

    def test_chatterbox_plugin_requires_offline_snapshot_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rt = root / "breeze-tts-prod"
            rt.mkdir()
            cb_venv = root / ".venv-chatterbox/bin"
            cb_venv.mkdir(parents=True)
            cb_py = cb_venv / "python"
            cb_py.write_text("#!/bin/sh\n", encoding="utf-8")
            cb_py.chmod(0o755)
            cb_cache = root / "models--ResembleAI--chatterbox"
            cb_cache.mkdir(parents=True)

            with patch.dict(os.environ, {"OPL_CHATTERBOX_VENV": str(cb_venv.parent), "OPL_CHATTERBOX_CACHE": str(cb_cache)}, clear=False):
                self.assertIsNone(plugins.resolve_plugin_runtime("chatterbox", runtime_root=rt, device="cuda"))
                (cb_cache / "snapshots").mkdir()
                spec = plugins.resolve_plugin_runtime("chatterbox", runtime_root=rt, device="cuda")
                self.assertIsNotNone(spec)
                assert spec is not None
                self.assertEqual(spec.variant, "chatterbox_mtl")
                self.assertEqual(spec.env_overrides.get("HF_HUB_OFFLINE"), "1")
                self.assertEqual(spec.env_overrides.get("TRANSFORMERS_OFFLINE"), "1")
                self.assertFalse(spec.supports_multi_worker)

    def test_full_blooded_voxcpm_capabilities_physically_present(self) -> None:
        src = (SCRIPTS_DIR / "voxcpm_plugin_worker.py").read_text(encoding="utf-8")
        for sym in (
            "auto_lang_continuation",
            "rolling_beat_continuation",
            "prompt_only_continuation",
            "def score_f0_guard",
            "def _run_hard_gate_rescue_wave",
            "def _split_clause_for_intra_rescue",
            "def _count_brace_phoneme_units",
            "def build_target_text",
        ):
            self.assertIn(sym, src, f"Missing full-blooded VoxCPM2 capability: {sym}")
        self.assertTrue(hasattr(vpb, "NanoVllmTTSBackend"))
        self.assertTrue(hasattr(vpb, "PyTorchLegacyTTSBackend"))
        self.assertFalse((SCRIPTS_DIR / "voxcpm_sidecar.py").exists())

    def test_voxcpm_plugin_anchor_remapping_and_direction_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td)
            (rt / "anchors").mkdir()
            target = rt / "anchors/breeze_dr_mie_02_explainer_clean.wav"
            target.write_bytes(b"RIFF")
            resolved = vpw._resolve_plugin_anchor_path(
                "/nonexistent/host/assets/dr_mie/breeze_dr_mie_02_explainer_clean.wav",
                rt,
            )
            self.assertEqual(resolved, str(target))

        self.assertEqual(vpw.build_target_text("你好", "广东话", "阿公阿婆"), "你好")
        self.assertEqual(vpw.build_target_text("你好", "广东话", ""), "(广东话)你好")
        self.assertEqual(vpw.build_target_text("你好", "广东话", "", disable_direction_prefix=True), "你好")

    def test_mandarin_prompt_text_never_leaks_into_cantonese_profile(self) -> None:
        import render_narration as rn  # type: ignore
        self.assertFalse(rn.prompt_matches_language("拿到检查报告时别急着担心。", "yue", "zh"))
        self.assertTrue(rn.prompt_matches_language("阿公阿婆饮茶汤水", "yue", "yue"))
        self.assertTrue(rn.prompt_matches_language("拿到检查报告时", "zh", "zh"))

    def test_polyglot_unlocked_and_vng_do_no_harm_guard(self) -> None:
        import numpy as np  # type: ignore
        import soundfile as sf  # type: ignore
        import tts_engine_plugins as tep  # type: ignore
        import voice_noise_guard as vng  # type: ignore

        with tempfile.TemporaryDirectory() as td:
            rt = Path(td)
            plugs = tep.probe_plugins_readiness(rt, polyglot_ready=True)
            self.assertFalse(plugs["polyglot_seedvc"]["audition_only"])
            self.assertTrue(plugs["chatterbox"]["experimental"])

            # Synthesize a tight-padded continuous voiced clip where pause_p12 looks falsely high
            sr = 48000
            t = np.arange(sr * 2, dtype=np.float32) / sr
            sig = (0.18 * np.sin(2 * np.pi * 180 * t) + 0.06 * np.sin(2 * np.pi * 360 * t)) * (
                0.75 + 0.25 * np.sin(2 * np.pi * 2.5 * t)
            )
            wp = rt / "tight_clean.wav"
            sf.write(str(wp), sig.astype(np.float32), sr, subtype="PCM_16")
            eff, was_san, meta = vng.sanitize_anchor_wav_file(wp, cache_dir=rt / "cache")
            self.assertFalse(was_san, f"Expected Do-No-Harm guard to skip regression: {meta}")
            self.assertEqual(eff, str(wp))


if __name__ == "__main__":
    unittest.main()
