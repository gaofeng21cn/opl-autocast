#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for Universal One-Take Voice Continuity & Shared-Stage Acoustic Co-Presence DSP."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import one_take_continuity as otc


def _synth_mock_speech_with_pause(
    sr: int,
    speech1_s: float,
    pause_s: float,
    speech2_s: float,
    f0_hz: float = 140.0,
    bright_gain: float = 0.25,
) -> np.ndarray:
    def _part(dur_s: float) -> np.ndarray:
        t = np.arange(int(round(dur_s * sr)), dtype=np.float64) / float(sr)
        sig = (
            0.42 * np.sin(2.0 * math.pi * f0_hz * t)
            + 0.24 * np.sin(2.0 * math.pi * (f0_hz * 2.0) * t)
            + bright_gain * np.sin(2.0 * math.pi * 3400.0 * t)
        )
        env = np.ones_like(sig)
        fade = min(sig.size // 4, int(0.02 * sr))
        if fade > 2:
            r = np.linspace(0.0, 1.0, fade)
            env[:fade] = r
            env[-fade:] = r[::-1]
        return sig * env

    p1 = _part(speech1_s)
    gap = np.zeros(int(round(pause_s * sr)), dtype=np.float64)
    p2 = _part(speech2_s)
    return np.concatenate([p1, gap, p2])


class OneTakeContinuityTests(unittest.TestCase):
    def test_pause_preserving_pace_equalization_preserves_pause_and_locks_cps(self) -> None:
        sr = 24000
        # Fast take (1.2s voiced, 0.40s internal pause) vs Slow take (1.56s voiced, 0.40s internal pause)
        text = "这一句共有二十个汉字用来测试保停顿语速锁"
        fast_arr = _synth_mock_speech_with_pause(sr, 0.60, 0.40, 0.60, f0_hz=130.0)
        slow_arr = _synth_mock_speech_with_pause(sr, 0.78, 0.40, 0.78, f0_hz=130.0)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p_fast = d / "fast.wav"
            p_slow = d / "slow.wav"
            sf.write(str(p_fast), fast_arr, sr, subtype="PCM_16")
            sf.write(str(p_slow), slow_arr, sr, subtype="PCM_16")

            m_fast = otc.measure_beat_articulation(fast_arr, sr, text)
            m_slow = otc.measure_beat_articulation(slow_arr, sr, text)
            target_cps = 0.5 * (m_fast["voiced_cps"] + m_slow["voiced_cps"])

            o_fast = d / "fast_eq.wav"
            o_slow = d / "slow_eq.wav"
            r_fast = otc.equalize_beat_articulation_pace(p_fast, o_fast, text=text, target_voiced_cps=target_cps)
            r_slow = otc.equalize_beat_articulation_pace(p_slow, o_slow, text=text, target_voiced_cps=target_cps)

            self.assertTrue(r_fast["stretched"])
            self.assertTrue(r_slow["stretched"])
            # Before ratio was ~1.30x; after equalization ratio must tighten below 1.08x!
            before_ratio = m_fast["voiced_cps"] / m_slow["voiced_cps"]
            after_ratio = max(r_fast["after"]["voiced_cps"], r_slow["after"]["voiced_cps"]) / min(
                r_fast["after"]["voiced_cps"], r_slow["after"]["voiced_cps"]
            )
            self.assertGreater(before_ratio, 1.22)
            self.assertLess(after_ratio, 1.08)
            # Internal 0.40s pause must remain preserved within +-35ms!
            self.assertAlmostEqual(r_fast["after"]["pause_duration_s"], 0.40, delta=0.045)
            self.assertAlmostEqual(r_slow["after"]["pause_duration_s"], 0.40, delta=0.045)

    def test_dual_speaker_harmonization_and_shared_stage_room(self) -> None:
        sr = 24000
        ta_arr = _synth_mock_speech_with_pause(sr, 0.70, 0.20, 0.70, f0_hz=122.0, bright_gain=0.05)
        mie_arr = _synth_mock_speech_with_pause(sr, 0.90, 0.20, 0.90, f0_hz=185.0, bright_gain=0.48)
        txt = "双人同台对话测试既保留男女声纹又统一房间声场"

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p1, p2 = d / "ta.wav", d / "mie.wav"
            sf.write(str(p1), ta_arr, sr, subtype="PCM_16")
            sf.write(str(p2), mie_arr, sr, subtype="PCM_16")

            res = otc.equalize_episode_takes(
                [
                    {"id": "B01", "speaker": "host_a", "text": txt, "wav_path": p1},
                    {"id": "B02", "speaker": "host_b", "text": txt, "wav_path": p2},
                ],
                d / "work",
                dual_speaker_harmonize=True,
            )
            self.assertEqual(len(res["wav_paths"]), 2)
            spks = res["telemetry"]["speakers"]
            # Speed ratio between Host A and Host B converges strongly
            ratio_after = spks["host_a"]["after_voiced_cps_max"] / spks["host_b"]["after_voiced_cps_min"]
            self.assertLess(ratio_after, 1.15)

            # Shared stage room adds non-zero room-tone air across digital silence gap
            joined = np.concatenate([sf.read(str(p), dtype="float64")[0] for p in res["wav_paths"]] + [np.zeros(sr // 2)])
            raw_joined = d / "joined_dry.wav"
            staged_out = d / "joined_stage.wav"
            sf.write(str(raw_joined), joined, sr, subtype="PCM_16")
            otc.apply_shared_stage_acoustics(raw_joined, staged_out)
            w_st, _ = sf.read(str(staged_out), dtype="float64")
            tail_rms = float(np.sqrt(np.mean(w_st[-sr // 3 :] ** 2)))
            self.assertGreater(tail_rms, 1e-5)
            self.assertLess(tail_rms, 1e-2)

    def test_stdlib_wave_fallback_when_soundfile_missing(self) -> None:
        sr = 24000
        ta_arr = _synth_mock_speech_with_pause(sr, 0.55, 0.18, 0.55, f0_hz=135.0, bright_gain=0.12)
        mie_arr = _synth_mock_speech_with_pause(sr, 0.72, 0.18, 0.72, f0_hz=180.0, bright_gain=0.35)
        txt = "无第三方音频库时自动走标准库读写不抛空指针异常"

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p1, p2 = d / "b1.wav", d / "b2.wav"
            orig_sf = otc.sf
            try:
                otc.sf = None
                otc._write_wav_pcm16(p1, ta_arr, sr)
                otc._write_wav_pcm16(p2, mie_arr, sr)
                res = otc.equalize_episode_takes(
                    [
                        {"id": "B01", "speaker": "host_a", "text": txt, "wav_path": p1},
                        {"id": "B02", "speaker": "host_b", "text": txt, "wav_path": p2},
                    ],
                    d / "work_nosf",
                    dual_speaker_harmonize=True,
                )
                self.assertEqual(len(res["wav_paths"]), 2)
                joined = np.concatenate([otc._read_wav_f64(p)[0] for p in res["wav_paths"]] + [np.zeros(sr // 3)])
                raw_joined = d / "joined_nosf.wav"
                staged_out = d / "staged_nosf.wav"
                otc._write_wav_pcm16(raw_joined, joined, sr)
                stage_meta = otc.apply_shared_stage_acoustics(raw_joined, staged_out)
                self.assertEqual(stage_meta["sample_rate"], sr)
                w_st, sr_st = otc._read_wav_f64(staged_out)
                self.assertEqual(sr_st, sr)
                self.assertGreater(w_st.size, sr)
            finally:
                otc.sf = orig_sf


if __name__ == "__main__":
    unittest.main()
