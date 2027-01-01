#!/usr/bin/env python3
"""Unit tests for pure-bf16 fast depth decoder, explicit strict_repair gating, and wave_timings."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import breeze_fast_depth as bfd  # noqa: E402
import tts_backends as tb  # noqa: E402
import tts_worker as tw  # noqa: E402


class TestBreezeFastDepthAndRescueGate(unittest.TestCase):
    def test_fast_depth_mode_resolution_and_buckets(self) -> None:
        self.assertEqual(bfd.resolve_fast_depth_mode("auto", is_cuda=True), "cudagraph")
        self.assertEqual(bfd.resolve_fast_depth_mode("auto", is_cuda=False), "static_loop")
        self.assertEqual(bfd.resolve_fast_depth_mode("off", is_cuda=True), "off")
        self.assertEqual(bfd.resolve_fast_depth_mode("static_loop", is_cuda=True), "static_loop")
        self.assertEqual(bfd.resolve_fast_depth_mode("cudagraph", is_cuda=False), "static_loop")

        self.assertEqual(bfd.next_power_of_two_bucket(1), 1)
        self.assertEqual(bfd.next_power_of_two_bucket(3), 4)
        self.assertEqual(bfd.next_power_of_two_bucket(16), 16)
        self.assertEqual(bfd.next_power_of_two_bucket(17), 32)
        self.assertIsNone(bfd.next_power_of_two_bucket(33, max_bucket=32))

    def test_dynamic_token_cap_tightened_with_env_override(self) -> None:
        # 65-char Mandarin sentence should cap at ~408 tokens (~32.6s), not 628 tokens (~50.2s)
        cap65 = tb.compute_dynamic_breeze_max_new_tokens(65.0, hard_cap=1100, mode="single_turn")
        self.assertEqual(cap65, 408)
        with mock.patch.dict(os.environ, {"OPL_BREEZE_TOKEN_CAP_SLOPE": "6.0", "OPL_BREEZE_TOKEN_CAP_BIAS": "50"}):
            self.assertEqual(tb.compute_dynamic_breeze_max_new_tokens(20.0, hard_cap=1100, mode="single_turn"), 170)

    def test_tight_preset_wave0_does_not_force_strict_repair(self) -> None:
        """Wave-0 tracks with `sampling_preset='tight'` MUST use hard-gate rescue, not zero-tolerance."""
        sr = 48000
        t = np.linspace(0, 1.0, sr, endpoint=False, dtype=np.float32)
        # 150 Hz anchor; 169 Hz beat (~2.06 st above anchor -> exceeds tight soft penalty, below hard jump gate)
        ref_wav = (0.15 * np.sin(2 * np.pi * 150.0 * t)).astype(np.float32)
        mild_wav = (0.15 * np.sin(2 * np.pi * 169.0 * t)).astype(np.float32)

        def _make_backend(calls: list[str]):
            class _B:
                sample_rate = sr
                fast_depth_mode = "cudagraph"

                def generate_batch_requests(self, reqs, *, preset="mid", seed=42, max_new_tokens=1100):
                    calls.append(f"{preset}:{len(reqs)}")
                    return [mild_wav for _ in reqs]

            return _B()

        with tempfile.TemporaryDirectory() as td_s:
            td_p = Path(td_s)
            import soundfile as sf

            ref_p = td_p / "ref.wav"
            sf.write(str(ref_p), ref_wav, sr, subtype="PCM_16")

            # 1) Normal Wave-0 with preset=tight & f0_max_retries=4: MUST NOT trigger Rescue for mild 2.06 st shift
            calls_w0: list[str] = []
            job_w0 = {
                "seed": 42,
                "runtime_root": td_s,
                "reference": str(ref_p),
                "prompt_text": "参考",
                "runtime_profile": {
                    "sampling_preset": "tight",
                    "f0_guard": True,
                    "f0_max_beat_jump_semitones": 1.5,
                    "f0_max_retries": 4,
                },
                "beats": [{"id": "B01", "key": "k1", "text": "正常语气起伏测试", "output": str(td_p / "k1.wav")}],
            }
            with mock.patch.dict(os.environ, {"OPL_BREEZE_BEST_OF_N": "1", "OPL_BREEZE_RESCUE_N": "2"}):
                rep_w0 = tw.synthesize_job_with_backend(_make_backend(calls_w0), job_w0, runtime_root=td_p)
            self.assertEqual(calls_w0, ["tight:1"])
            self.assertEqual(rep_w0["rescued_beats"], 0)
            self.assertIn("wave_timings", rep_w0)
            self.assertEqual(rep_w0["wave_timings"]["fast_depth_mode"], "cudagraph")
            self.assertEqual(rep_w0["wave_timings"]["rescue_beats_n"], 0)

            # 2) Explicit strict_repair=True (AUTO_REPAIR): MUST trigger zero-tolerance Rescue
            calls_sr: list[str] = []
            job_sr = {
                **job_w0,
                "runtime_profile": {**job_w0["runtime_profile"], "strict_repair": True},
                "beats": [{"id": "B01", "key": "k2", "text": "正常语气起伏测试", "output": str(td_p / "k2.wav")}],
            }
            with mock.patch.dict(os.environ, {"OPL_BREEZE_BEST_OF_N": "1", "OPL_BREEZE_RESCUE_N": "2"}):
                rep_sr = tw.synthesize_job_with_backend(_make_backend(calls_sr), job_sr, runtime_root=td_p)
            self.assertGreaterEqual(len(calls_sr), 2)
            self.assertEqual(rep_sr["rescued_beats"], 1)

    def test_cantonese_skips_mandarin_jieba_comma_fp_but_guards_cues_spec(self) -> None:
        import narration_text_guard as ntg

        good = [{
            "id": "B01",
            "lang": "yue",
            "text": "后生女你唔识嘢啦，呢招叫撞散背脊，其实乜化学嘢都无加，点会有毒啊！",
            "tts_text": "后生女你唔识嘢啦，呢招叫撞散背脊，其实乜化学嘢都无加，点会有毒啊！",
            "cues_spec": [{"text": "小姑娘你不懂啦，"}, {"text": "这招其实没加化学东西。"}],
            "allow_non_verbatim_cues": True,
        }]
        res_good = ntg.validate_narration_beats(good, normalize=False, language="yue")
        self.assertEqual(res_good["errors"], [])

        bad = [{
            **good[0],
            "cues_spec": [{"text": "呢招其实唔加化学嘢。"}],
        }]
        res_bad = ntg.validate_narration_beats(bad, normalize=False, language="yue")
        self.assertTrue(any(e["code"] == "yue_colloquial_in_mandarin_cues" for e in res_bad["errors"]))

    def test_yue_wenbai_title_and_spoken_mandarin_warning_and_build_cues(self) -> None:
        import narration_text_guard as ntg
        import build_episode_timelines as bet

        bad_title = [{
            "id": "B01",
            "lang": "yue",
            "title": "顺气唔喘一盅两件",
            "goal": "提醒老友街坊靓汤风险",
            "text": "我们平时吃饭要注意控制油盐糖摄入量，每天坚持适量运动。",
            "tts_text": "我们平时吃饭要注意控制油盐糖摄入量，每天坚持适量运动。",
            "cues_spec": [{"text": "咩医生提醒阿公阿婆不要喝汤。"}],
            "allow_non_verbatim_cues": True,
        }]
        res = ntg.validate_narration_beats(bad_title, normalize=False, language="yue")
        self.assertEqual(sum(1 for e in res["errors"] if e["code"] == "yue_colloquial_in_onscreen_title"), 2)
        self.assertTrue(any(e["code"] == "yue_colloquial_in_mandarin_cues" for e in res["errors"]))
        self.assertTrue(any(w["code"] == "yue_spoken_too_mandarin" for w in res["warnings"]))

        ok_title = [{
            "id": "B01",
            "lang": "yue",
            "title": "控制汤水摄入",
            "goal": "提醒老年朋友与家属",
            "text": "阿公阿婆饮汤要睇清，唔好乱食。",
            "tts_text": "阿公阿婆饮汤要睇清，唔好乱食。",
            "cues_spec": [{"text": "Dr.咩提醒您控制喝汤量。"}],
            "allow_non_verbatim_cues": True,
        }]
        res_ok = ntg.validate_narration_beats(ok_title, normalize=False, language="yue")
        self.assertEqual(res_ok["errors"], [])

        manifest = {
            "beats": [{
                "id": "B01",
                "text": "阿公阿婆饮汤要睇清，唔好乱食。",
                "cues_spec": [{"text": "爷爷奶奶喝汤要看清"}, {"text": "不要乱喝。"}],
                "start": 0.0,
                "end": 4.0,
            }]
        }
        cues = bet.build_cues(manifest)
        self.assertEqual([c["text"] for c in cues], ["爷爷奶奶喝汤要看清", "不要乱喝"])
        self.assertTrue(all(c["timing_source"] == "cues_spec_ratio" for c in cues))


if __name__ == "__main__":
    unittest.main()
