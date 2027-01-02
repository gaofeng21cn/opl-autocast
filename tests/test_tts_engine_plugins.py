#!/usr/bin/env python3
"""Unit tests for the Unified Multi-Plugin TTS Scheduler and full-blooded VoxCPM2 / Chatterbox plugins."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("OPL_FORCE_STANDALONE_NATIVE_EXEC", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime/workbench/scripts"
_scripts_str = str(SCRIPTS_DIR)
_installed_opl_prefix = os.path.normpath(str(Path.home() / ".local" / "share" / "opl"))


def _is_shadowing_installed_opl_src(entry: str) -> bool:
    if not entry:
        return False
    norm = os.path.normpath(entry)
    if norm != _installed_opl_prefix and not norm.startswith(_installed_opl_prefix + os.sep):
        return False
    parts = set(Path(norm).parts)
    if "site-packages" in parts or "dist-packages" in parts:
        return False
    return "site_src" in parts or "autocast" in parts


sys.path[:] = [
    _scripts_str,
    *(p for p in sys.path if p != _scripts_str and not _is_shadowing_installed_opl_src(p)),
]

import tts_engine_plugins as plugins  # noqa: E402
import voxcpm_plugin_backends as vpb  # noqa: E402
import voxcpm_plugin_worker as vpw  # noqa: E402
if Path(vpw.__file__).resolve().parent != SCRIPTS_DIR.resolve():
    sys.modules.pop("voxcpm_plugin_worker", None)
    vpw = importlib.import_module("voxcpm_plugin_worker")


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

    def test_host_agnostic_unified_language_routing(self) -> None:
        import tts_engine_plugins as tep  # type: ignore

        with tempfile.TemporaryDirectory() as td:
            # 1) Dr. Mie (female) with warm primer sidecar
            dm_dir = Path(td) / "dr_mie"
            dm_dir.mkdir()
            dm_s1 = dm_dir / "breeze_dr_mie_01_storyteller_brand.wav"
            dm_s2 = dm_dir / "yue_prosody_primer_dr_mie_warm_v1.wav"
            dm_t2 = dm_dir / "yue_prosody_primer_dr_mie_warm_v1.txt"
            dm_s1.write_bytes(b"RIFF")
            dm_s2.write_bytes(b"RIFF")
            dm_t2.write_text("阿公阿婆饮汤食药", encoding="utf-8")
            dm_voice = {"reference_audio": str(dm_dir / "breeze_dr_mie_02_explainer_clean.wav"), "gender": "female"}

            self.assertEqual(tep.resolve_unified_language_route("zh", author_voice=dm_voice, author_assets_dir=dm_dir)["tts_backend"], "breeze_tts_2")
            en_r = tep.resolve_unified_language_route("en", author_voice=dm_voice, author_assets_dir=dm_dir)
            self.assertEqual(en_r["synthesis_mode"], "cross_lingual_edit")
            self.assertEqual(en_r["guidance_scale"], 4.0)
            self.assertEqual(en_r["gender"], "female")
            ja_r = tep.resolve_unified_language_route("ja", author_voice=dm_voice, author_assets_dir=dm_dir)
            self.assertEqual(ja_r["delegated_plugin"], "polyglot_seedvc")
            self.assertEqual(ja_r["gender"], "female")
            yue_r = tep.resolve_unified_language_route("yue", author_voice=dm_voice, author_assets_dir=dm_dir)
            self.assertEqual(yue_r["tts_backend"], "voxcpm_2")
            self.assertEqual(yue_r["reference_audio"], str(dm_s1))
            self.assertEqual(yue_r["prompt_wav_path"], str(dm_s2))
            self.assertEqual(yue_r["prompt_text"], "阿公阿婆饮汤食药")
            self.assertTrue(yue_r["disable_direction_prefix"])
            self.assertEqual(yue_r["cfg_value"], 1.82)

            # 2) Hypothetical 3rd male host with ZERO style_profiles & NO primer wav yet:
            # fail-closed by default, fallback only when OPL_ALLOW_YUE_REFONLY_FALLBACK=1.
            h3_dir = Path(td) / "host3"
            h3_dir.mkdir()
            h3_s1 = h3_dir / "breeze_h3_01_storyteller_clean.wav"
            h3_s1.write_bytes(b"RIFF")
            h3_voice = {"reference_audio": str(h3_s1), "gender": "male"}
            with self.assertRaises(FileNotFoundError):
                tep.resolve_unified_language_route("yue", author_voice=h3_voice, author_assets_dir=h3_dir)
            with patch.dict(os.environ, {"OPL_ALLOW_YUE_REFONLY_FALLBACK": "1"}, clear=False):
                h3_yue = tep.resolve_unified_language_route("yue", author_voice=h3_voice, author_assets_dir=h3_dir)
            self.assertEqual(h3_yue["tts_backend"], "voxcpm_2")
            self.assertEqual(h3_yue["reference_audio"], str(h3_s1))
            self.assertEqual(h3_yue["prompt_wav_path"], "")
            self.assertFalse(h3_yue["disable_direction_prefix"])
            self.assertEqual(h3_yue["gender"], "male")
            h3_fr = tep.resolve_unified_language_route("fr", author_voice=h3_voice, author_assets_dir=h3_dir)
            self.assertEqual(h3_fr["delegated_plugin"], "polyglot_seedvc")
            self.assertEqual(h3_fr["gender"], "male")

    def test_container_env_overrides_and_anchor_remap(self) -> None:
        import tts_daemon as td  # type: ignore

        with tempfile.TemporaryDirectory() as td_dir:
            root = Path(td_dir)
            rt = root / "runtime"
            anc = rt / "anchors"
            anc.mkdir(parents=True)
            wav = anc / "sample_host_anchor.wav"
            wav.write_bytes(b"RIFF")

            m_dir = root / "mounted/VoxCPM2"
            m_dir.mkdir(parents=True)
            venv_dir = root / "opt/venvs/nano/bin"
            venv_dir.mkdir(parents=True)
            real_py = root / "real_python"
            real_py.write_text("#!/bin/sh\n", encoding="utf-8")
            real_py.chmod(0o755)
            link_py = venv_dir / "python"
            os.symlink(real_py, link_py)

            with patch.dict(
                os.environ,
                {
                    "OPL_VOXCPM_MODEL_DIR": str(m_dir),
                    "OPL_VOXCPM_NANOVLLM_PYTHON": str(link_py),
                    "OPL_VOXCPM_DISABLE_NANOVLLM": "0",
                },
                clear=False,
            ):
                spec = plugins.resolve_plugin_runtime("voxcpm_2", runtime_root=rt, device="cuda")
                self.assertIsNotNone(spec)
                assert spec is not None
                self.assertEqual(spec.variant, "nano_vllm")
                self.assertEqual(spec.model_root, m_dir)
                # Preserve venv symlink path (never Path.resolve())
                self.assertEqual(spec.venv_py, Path(os.path.abspath(str(link_py))))

            remapped = td._remap_obj_anchor_fields(
                {
                    "reference": "/nonexistent/host/path/sample_host_anchor.wav",
                    "reference_audio": "/nonexistent/host/path/sample_host_anchor.wav",
                    "prompt_wav_path": str(wav),
                    "brand_anchor_pair": ["/nonexistent/sample_host_anchor.wav", "/nonexistent/missing.wav"],
                    "settings": {"reference": "/nonexistent/sample_host_anchor.wav"},
                },
                rt,
            )
            self.assertEqual(remapped["reference"], str(wav))
            self.assertEqual(remapped["reference_audio"], str(wav))
            self.assertEqual(remapped["prompt_wav_path"], str(wav))
            self.assertEqual(remapped["brand_anchor_pair"], [str(wav), "/nonexistent/missing.wav"])
            self.assertEqual(remapped["settings"]["reference"], str(wav))

            breeze_repo = root / "opt/breeze-tts"
            breeze_repo.mkdir(parents=True)
            import tts_backends as tb  # type: ignore
            src = Path(tb.__file__).read_text(encoding="utf-8")
            self.assertTrue("OPL_BREEZE_TTS_REPO" in src or "breeze_tts_repo" in src)

    def test_voxcpm_worker_cleans_temp_wavs_on_error(self) -> None:
        import numpy as np  # type: ignore
        import soundfile as sf  # type: ignore

        class FakeBackend:
            backend_id = "nano_vllm"
            sample_rate = 16000
            inference_timesteps = 10

            def build_prompt_cache(self, **_kwargs):
                return {"mode": "reference"}

            def generate_candidates_batch(self, *, candidate_seeds, **_kwargs):
                t = np.linspace(0.0, 0.1, 1600, dtype=np.float32)
                wav = 0.2 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
                return [(wav, None) for _ in candidate_seeds]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref_wav = root / "ref.wav"
            sf.write(str(ref_wav), np.zeros(1600, dtype=np.float32), 16000, format="WAV")
            out_dir = root / "out"

            out_shift = out_dir / "beat_shift.wav"
            job_shift = {
                "reference": str(ref_wav),
                "beats": [{"id": "b1", "text": "测试文本", "output": str(out_shift), "pitch_shift_ratio": 1.15}],
                "runtime_profile": {"f0_guard": False, "auto_lang_continuation": False},
            }
            with patch.object(vpw, "_v4_run_cmd", side_effect=RuntimeError("ffmpeg boom")):
                with self.assertRaisesRegex(RuntimeError, "ffmpeg boom"):
                    vpw.synthesize_job_with_model(FakeBackend(), job_shift, device="cpu")
            self.assertFalse(out_shift.exists())
            self.assertEqual(list(out_dir.glob("*.wav")), [])

            out_plain = out_dir / "beat_plain.wav"
            job_plain = {
                "reference": str(ref_wav),
                "beats": [{"id": "b2", "text": "测试文本", "output": str(out_plain), "pitch_shift_ratio": 1.0}],
                "runtime_profile": {"f0_guard": False, "auto_lang_continuation": False},
            }
            with patch.object(vpw.os, "replace", side_effect=OSError("replace boom")):
                with self.assertRaisesRegex(OSError, "replace boom"):
                    vpw.synthesize_job_with_model(FakeBackend(), job_plain, device="cpu")
            self.assertFalse(out_plain.exists())
            self.assertEqual(list(out_dir.glob("*.wav")), [])


if __name__ == "__main__":
    unittest.main()
