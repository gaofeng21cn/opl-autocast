#!/usr/bin/env python3
"""Unit tests for `polyglot_seedvc.py` and Breeze 3.0.0 30+ language routing."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chinese_prosody_lexicon as cpl  # noqa: E402
import fleet_cuda_pool as fcp  # noqa: E402
import polyglot_seedvc as psv  # noqa: E402
import tts_daemon as td  # noqa: E402
import tts_worker as tw  # noqa: E402


def _make_sine_wav(sr: int = 48000, freq_hz: float = 120.0, dur_s: float = 1.2) -> np.ndarray:
    t = np.arange(int(sr * dur_s), dtype=np.float32) / float(sr)
    env = np.minimum(1.0, np.minimum(t / 0.05, (dur_s - t) / 0.05))
    return (0.25 * env * np.sin(2.0 * math.pi * freq_hz * t)).astype(np.float32)


class TestPolyglotSeedVC(unittest.TestCase):
    def test_all_registry_languages_covered(self) -> None:
        native_breeze = {"zh", "cmn", "yue", "cantonese", "en"}
        missing: list[str] = []
        for code in sorted(cpl.LANGUAGE_BADGE_REGISTRY.keys()):
            if code == "zh-yue":
                self.assertFalse(psv.is_polyglot_seedvc_lang(code))
                continue
            prim = code.split("-", 1)[0]
            if prim in native_breeze:
                self.assertFalse(psv.is_polyglot_seedvc_lang(code), f"{code} should stay on Breeze")
            else:
                self.assertTrue(psv.is_polyglot_seedvc_lang(code), f"{code} should route to PolyglotSeedVC")
                try:
                    entry = psv.get_polyglot_voice_entry(code)
                except ValueError:
                    missing.append(code)
                    continue
                self.assertTrue(entry.get("edge_male"), f"{code} missing edge_male")
                self.assertTrue(entry.get("edge_female"), f"{code} missing edge_female")
        self.assertEqual(missing, [], f"Missing PolyglotSeedVC voice entries: {missing}")

    def test_breeze_native_langs_never_route_to_polyglot(self) -> None:
        for code in ("", "zh", "zh-CN", "zh-TW", "cmn", "yue", "zh-yue", "cantonese", "en", "en-US", "en-GB"):
            self.assertFalse(psv.is_polyglot_seedvc_lang(code), f"Unexpected polyglot route for {code!r}")

    def test_spanish_uses_lower_male_voice(self) -> None:
        self.assertEqual(psv.get_polyglot_voice_entry("es")["edge_male"], "es-MX-JorgeNeural")

    def test_infer_anchor_gender(self) -> None:
        self.assertEqual(psv.infer_anchor_gender("breeze_ta_01_storyteller_clean.wav", "host", 118.9), "male")
        self.assertEqual(psv.infer_anchor_gender("voice_female_clean.wav", "host", 118.9), "female")
        self.assertEqual(psv.infer_anchor_gender("host_a.wav", "女嘉宾", 120.0), "female")
        self.assertEqual(psv.infer_anchor_gender("host_b.wav", "host", 198.0), "female")

    def test_sanitize_foreign_text_skips_chinese_punct_rules(self) -> None:
        ja = "古い市場の路地裏——「香辛料」の物語：<テスト|te su to> {TE1}"
        cleaned = psv.sanitize_foreign_text(ja)
        # No Chinese comma replacement of em-dash, no legacy annotation/braces left
        self.assertIn("古い市場の路地裏——", cleaned)
        self.assertNotIn("，", cleaned)
        self.assertIn("テスト", cleaned)
        self.assertNotIn("<", cleaned)
        self.assertNotIn("{", cleaned)

    def test_mms_fallback_triggers_on_edge_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "th.wav"
            with (
                mock.patch.object(psv, "_edge_synthesize_to_wav", side_effect=RuntimeError("http 403")),
                mock.patch.object(psv, "_mms_synthesize_to_wav") as m_mms,
            ):
                res = psv.synthesize_native_source_wav(
                    "สวัสดี", "th", gender="male", out_wav=out_wav
                )
            self.assertEqual(res["source_engine"], "mms_tts")
            self.assertEqual(res["voice"], "facebook/mms-tts-tha")
            self.assertIn("http 403", res.get("edge_fallback_reason", ""))
            m_mms.assert_called_once()

    def test_mixed_job_routes_zh_en_to_breeze_and_foreign_to_polyglot(self) -> None:
        class _FakeBreeze:
            sample_rate = 48000

            def __init__(self) -> None:
                self.calls: list[list[dict]] = []

            def generate_batch_requests(self, reqs: list[dict], **kwargs) -> list[np.ndarray]:
                self.calls.append(reqs)
                return [_make_sine_wav(48000, 120.0, 1.0) for _ in reqs]

        class _FakePolyglot:
            def __init__(self) -> None:
                self.calls: list[list[dict]] = []

            def synthesize_batch(self, reqs: list[dict], **kwargs):
                self.calls.append(reqs)
                wavs = [_make_sine_wav(48000, 122.0, 1.1) for _ in reqs]
                metas = [{"source_engine": "edge_tts", "voice": "test"} for _ in reqs]
                return wavs, metas

            def close(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            td_p = Path(tmp)
            ref_wav = td_p / "breeze_ta_01_storyteller_clean.wav"
            import soundfile as sf

            sf.write(str(ref_wav), _make_sine_wav(48000, 120.0, 1.5), 48000, subtype="PCM_16")
            breeze = _FakeBreeze()
            poly = _FakePolyglot()
            job = {
                "language": "zh",
                "reference": str(ref_wav),
                "runtime_profile": {"best_of_n": 1},
                "beats": [
                    {"id": "b1", "lang": "zh", "text": "在古老的集市里，", "output": str(td_p / "b1.wav")},
                    {"id": "b2", "lang": "en", "text": "Every spice tells a story.", "output": str(td_p / "b2.wav")},
                    {"id": "b3", "lang": "fr", "text": "Au fond de la ruelle.", "output": str(td_p / "b3.wav")},
                    {"id": "b4", "lang": "ar", "text": "في سوق التوابل القديم", "output": str(td_p / "b4.wav")},
                    {"id": "b5", "lang": "th", "text": "ในตลาดเครื่องเทศเก่าแก่", "output": str(td_p / "b5.wav")},
                    {"id": "b6", "lang": "ja", "text": "古い市場の路地裏——香辛料", "output": str(td_p / "b6.wav")},
                ],
            }
            rec = tw.synthesize_job_with_backend(breeze, job, runtime_root=td_p, polyglot_client=poly)
            self.assertTrue(rec["ok"])
            self.assertEqual(rec["sample_rate"], 48000)
            by_key = {b["key"]: b for b in rec["beats"]}
            self.assertEqual(by_key["b1"]["synthesis_mode"], "single_turn")
            self.assertEqual(by_key["b2"]["synthesis_mode"], "cross_lingual_edit")
            for k in ("b3", "b4", "b5", "b6"):
                self.assertEqual(by_key[k]["synthesis_mode"], "polyglot_seedvc")
                self.assertEqual(by_key[k]["polyglot_source_engine"], "edge_tts")
                self.assertTrue(Path(by_key[k]["output"]).is_file())
            self.assertIn("——", by_key["b6"]["tts_text"])
            self.assertNotIn("，", by_key["b6"]["tts_text"])
            breeze_langs = {r["lang"] for grp in breeze.calls for r in grp}
            poly_langs = {r["lang"] for grp in poly.calls for r in grp}
            self.assertEqual(breeze_langs, {"zh", "en"})
            self.assertEqual(poly_langs, {"fr", "ar", "th", "ja"})

    def test_sync_files_include_polyglot_seedvc(self) -> None:
        self.assertIn("polyglot_seedvc.py", td._SYNC_FILES)
        self.assertIn("polyglot_seedvc.py", fcp.RUNTIME_SYNC_MODULES)
        self.assertEqual(tuple(fcp.RUNTIME_SYNC_MODULES), td._SYNC_FILES)

    def test_worker_runtime_root_preserves_symlinked_checkpoints_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t_p = Path(tmp)
            eval_ckpt = t_p / "breeze-tts-eval" / "checkpoints" / "Breeze-TTS-2"
            eval_ckpt.mkdir(parents=True)
            prod_root = t_p / "breeze-tts-prod"
            prod_root.mkdir()
            (prod_root / "checkpoints").symlink_to(t_p / "breeze-tts-eval" / "checkpoints")
            resolved = tw.resolve_worker_runtime_root(prod_root / "checkpoints" / "Breeze-TTS-2")
            self.assertEqual(str(resolved), str(prod_root))

    def test_polyglot_defaults_disable_prealign_and_use_25_steps(self) -> None:
        import inspect

        sig_conv = inspect.signature(psv._run_seed_vc_convert)
        self.assertFalse(sig_conv.parameters["prealign_f0"].default)
        self.assertEqual(sig_conv.parameters["diffusion_steps"].default, 25)
        sig_cli = inspect.signature(psv.PolyglotSeedVCClient.convert_to_wav)
        self.assertFalse(sig_cli.parameters["prealign_f0"].default)
        self.assertEqual(sig_cli.parameters["diffusion_steps"].default, 25)


if __name__ == "__main__":
    unittest.main()
