#!/usr/bin/env python3
"""Parity, zero-copy contract, and fallback unit tests for Stage 3 `opl_audio_dsp_rs`."""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(WB_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WB_SCRIPTS))

import audio_baseline as ab  # noqa: E402
import mix_looped_bgm as mlb  # noqa: E402
import tts_backends as tb  # noqa: E402
import tts_worker as tw  # noqa: E402
import voice_noise_guard as vng  # noqa: E402

try:
    import opl_audio_dsp_rs as dsp_rs  # type: ignore[import-not-found]
except Exception:
    dsp_rs = None  # type: ignore[assignment]


def _synth_voice_clip(
    sr: int = 48000,
    dur_s: float = 4.6,
    f0_start: float = 152.0,
    f0_end: float = 168.0,
    seed: int = 7,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / float(sr)
    f0_t = f0_start + (f0_end - f0_start) * (0.5 - 0.5 * np.cos(math.pi * t / max(dur_s, 0.1)))
    phase = 2.0 * math.pi * np.cumsum(f0_t) / float(sr)
    sig = np.zeros(n, dtype=np.float64)
    for h in range(1, 28):
        if max(f0_start, f0_end) * h >= 0.44 * sr:
            break
        amp = (1.0 / (h ** 1.18)) * (1.3 if 400.0 <= f0_start * h <= 1400.0 else 1.0)
        sig += amp * np.sin(h * phase + 0.13 * h)
    sig /= max(1e-9, float(np.max(np.abs(sig))))
    sig *= 0.34

    env = np.zeros(n, dtype=np.float64)
    spans = [(0.22, 1.45), (1.82, 3.05), (3.38, dur_s - 0.24)]
    fade = int(round(0.018 * sr))
    for s0, s1 in spans:
        i0 = max(0, int(round(s0 * sr)))
        i1 = min(n, int(round(s1 * sr)))
        if i1 <= i0 + fade * 2:
            continue
        w = np.ones(i1 - i0, dtype=np.float64)
        w[:fade] *= np.linspace(0.0, 1.0, fade)
        w[-fade:] *= np.linspace(1.0, 0.0, fade)
        env[i0:i1] = w
    out = sig * env + rng.normal(0.0, 1e-4, size=n)
    return out.astype(np.float32)


class TestOplAudioDspParity(unittest.TestCase):
    def setUp(self) -> None:
        self._old_flag = os.environ.get("OPL_DISABLE_RUST_AUDIO_DSP")
        os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)

    def tearDown(self) -> None:
        if self._old_flag is None:
            os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
        else:
            os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = self._old_flag

    def test_six_ssot_exports_and_parity_within_tolerances(self) -> None:
        if dsp_rs is None:
            self.skipTest("opl_audio_dsp_rs wheel not installed in active interpreter")

        for fn_name in (
            "measure_waveform_f0_rs",
            "spectral_timbre_and_tilt_rs",
            "score_f0_guard_batch_rs",
            "resample_poly_48k_rs",
            "trim_breath_edges_and_valley_rs",
            "measure_lufs_and_level_rs",
        ):
            self.assertTrue(hasattr(dsp_rs, fn_name), f"Missing mandatory SSOT export: {fn_name}")

        for idx, (f_lo, f_hi) in enumerate([(122.0, 134.0), (162.0, 178.0), (205.0, 226.0), (144.0, 145.0)]):
            wav = _synth_voice_clip(sr=48000, dur_s=4.8, f0_start=f_lo, f0_end=f_hi, seed=10 + idx)

            os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
            ac_py = tw.measure_waveform_acoustics(wav, 48000, spoken_units=18.0)
            trim_py = tw.trim_waveform_breath_edges(wav, 48000)

            os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
            ac_rs = tw.measure_waveform_acoustics(wav, 48000, spoken_units=18.0)
            f0_direct = dsp_rs.measure_waveform_f0_rs(wav, 48000, 85.0, 520.0)
            sp_direct = dsp_rs.spectral_timbre_and_tilt_rs(wav, 48000, 16)
            trim_rs = tw.trim_waveform_breath_edges(wav, 48000)

            self.assertIn("voiced_ratio", f0_direct)
            self.assertIn("spectral_slope_db_per_oct", sp_direct)
            self.assertAlmostEqual(float(ac_py["f0_med"]), float(ac_rs["f0_med"]), delta=0.5)
            self.assertAlmostEqual(float(ac_py["intra_f0_span_st"]), float(ac_rs["intra_f0_span_st"]), delta=0.08)
            td = tw._timbre_distance(ac_py["timbre_vec"], ac_rs["timbre_vec"])
            self.assertIsNotNone(td)
            self.assertLessEqual(float(td), 0.01)
            self.assertEqual(trim_py.shape, trim_rs.shape)
            self.assertLess(float(np.max(np.abs(trim_py - trim_rs))), 1e-5)

    def test_batch_guard_scoring_and_escape_hatch_parity(self) -> None:
        if dsp_rs is None:
            self.skipTest("opl_audio_dsp_rs wheel not installed in active interpreter")

        anc_wav = _synth_voice_clip(sr=48000, dur_s=4.5, f0_start=160.0, f0_end=164.0, seed=1)
        c1 = _synth_voice_clip(sr=48000, dur_s=4.5, f0_start=161.0, f0_end=166.0, seed=2)
        c2 = _synth_voice_clip(sr=48000, dur_s=4.5, f0_start=215.0, f0_end=265.0, seed=3)

        anc_ac = tw.measure_waveform_acoustics(anc_wav, 48000, spoken_units=16.0)
        ac1 = tw.measure_waveform_acoustics(c1, 48000, spoken_units=16.0)
        ac2 = tw.measure_waveform_acoustics(c2, 48000, spoken_units=22.0)
        limits = tw.resolve_f0_guard_limits(anc_ac["f0_med"], {"target_voiced_cps": 4.8})

        os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
        py_s1 = tw.score_f0_guard(ac1, anc_ac["f0_med"], limits, prev_stats=anc_ac, anchor_stats=anc_ac)
        py_s2 = tw.score_f0_guard(ac2, anc_ac["f0_med"], limits, prev_stats=anc_ac, anchor_stats=anc_ac)

        os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
        rs_batch = tw.score_f0_guard_batch([ac1, ac2], anc_ac["f0_med"], limits, prev_stats=anc_ac, anchor_stats=anc_ac)
        self.assertEqual(len(rs_batch), 2)
        self.assertAlmostEqual(py_s1[0], rs_batch[0][0], delta=1e-3)
        self.assertEqual(py_s1[1], list(rs_batch[0][1]))
        self.assertAlmostEqual(py_s2[0], rs_batch[1][0], delta=1e-3)
        self.assertEqual(py_s2[1], list(rs_batch[1][1]))

    def test_resample_lufs_and_mix_looped_bgm_parity(self) -> None:
        if dsp_rs is None:
            self.skipTest("opl_audio_dsp_rs wheel not installed in active interpreter")

        wav24 = _synth_voice_clip(sr=24000, dur_s=5.2, f0_start=155.0, f0_end=162.0, seed=99)
        os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
        up_py = tb.upsample_24k_to_48k(wav24, 24000, 48000)
        os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
        up_rs = tb.upsample_24k_to_48k(wav24, 24000, 48000)
        self.assertEqual(up_py.shape, up_rs.shape)
        ac_up_py = tw.measure_waveform_acoustics(up_py, 48000)
        ac_up_rs = tw.measure_waveform_acoustics(up_rs, 48000)
        self.assertAlmostEqual(float(ac_up_py["f0_med"]), float(ac_up_rs["f0_med"]), delta=0.3)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            v_p = td / "voice.wav"
            b_p = td / "bgm.wav"
            lvl_rs_p = td / "lvl_rs.wav"
            mix_rs_p = td / "mix_rs.wav"
            sf.write(str(v_p), up_rs, 48000, subtype="PCM_16")

            t_bgm = np.arange(48000 * 3, dtype=np.float64) / 48000.0
            bgm = np.column_stack([
                0.22 * np.sin(2.0 * math.pi * 220.0 * t_bgm),
                0.22 * np.sin(2.0 * math.pi * 277.18 * t_bgm),
            ]).astype(np.float32)
            sf.write(str(b_p), bgm, 48000, subtype="PCM_16")

            os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
            m_py = ab.measure(v_p)
            os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
            m_rs = ab.measure(v_p)
            self.assertAlmostEqual(float(m_py["input_i"]), float(m_rs["input_i"]), delta=0.15)

            lvl_info = ab.level_beat(v_p, lvl_rs_p, target_lufs=-16.0)
            self.assertTrue(lvl_rs_p.is_file())
            self.assertIn("gain_db", lvl_info)

            mix_rep = mlb.mix_looped_bgm(v_p, b_p, mix_rs_p, target_lufs=-16.0, denoise_master=True)
            self.assertTrue(mix_rep["ok"])
            self.assertTrue(mix_rs_p.is_file())
            self.assertTrue(str(mix_rep.get("dsp_kernel", "")).startswith("opl_audio_dsp_rs/"))

    def test_wave2_continuity_parity_and_25_beat_benchmark(self) -> None:
        if dsp_rs is None or not hasattr(dsp_rs, "equalize_episode_takes_rs"):
            self.skipTest("opl_audio_dsp_rs continuity exports not installed in active interpreter")
        import time
        import one_take_continuity as otc

        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            specs = []
            # 6 diverse beats for Python vs Rust parity (including pace stretch & dual-speaker)
            for idx in range(6):
                dur_s = 3.2 + 0.35 * (idx % 3)
                f0 = 148.0 + 4.0 * idx
                wav = _synth_voice_clip(sr=sr, dur_s=dur_s, f0_start=f0, f0_end=f0 + 8.0, seed=200 + idx)
                wp = td / f"b{idx:02d}.wav"
                sf.write(str(wp), wav, sr, subtype="PCM_16")
                txt = "今天我们聊聊科学原理，保持稳定清晰的语速节奏和自然停顿。" if idx % 2 == 0 else "这一段稍微长一点点，用来验证语音停顿保护与响度一致。"
                specs.append({
                    "id": f"B{idx + 1:02d}",
                    "speaker": "spk_a" if idx < 4 else "spk_b",
                    "text": txt,
                    "wav_path": wp,
                })

            os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
            t_py0 = time.perf_counter()
            py_res = otc.equalize_episode_takes(specs, td / "py_otc", dual_speaker_harmonize=True)
            py_s = time.perf_counter() - t_py0

            os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
            t_rs0 = time.perf_counter()
            rs_res = otc.equalize_episode_takes(specs, td / "rs_otc", dual_speaker_harmonize=True)
            rs_s = time.perf_counter() - t_rs0

            self.assertTrue(str(rs_res["telemetry"].get("dsp_kernel", "")).startswith("opl_audio_dsp_rs/"))
            self.assertEqual([Path(p).name for p in rs_res["wav_paths"]], [f"otc_{i:03d}_final.wav" for i in range(6)])
            self.assertEqual([b["id"] for b in rs_res["telemetry"]["beats"]], [s["id"] for s in specs])

            for idx, (py_p, rs_p) in enumerate(zip(py_res["wav_paths"], rs_res["wav_paths"])):
                w_py, _ = sf.read(str(py_p), dtype="float32")
                w_rs, _ = sf.read(str(rs_p), dtype="float32")
                self.assertLess(float(np.max(np.abs(w_rs))), 0.996, f"peak clip on beat {idx}")
                ac_py = tw.measure_waveform_acoustics(w_py, sr)
                ac_rs = tw.measure_waveform_acoustics(w_rs, sr)
                self.assertAlmostEqual(float(ac_py["f0_med"]), float(ac_rs["f0_med"]), delta=1.0, msg=f"F0 drift beat {idx}")
                m_py = ab.measure(py_p)
                m_rs = ab.measure(rs_p)
                if math.isfinite(float(m_py["input_i"])) and math.isfinite(float(m_rs["input_i"])):
                    self.assertAlmostEqual(float(m_py["input_i"]), float(m_rs["input_i"]), delta=0.25, msg=f"LUFS drift beat {idx}")
                cps_py = float(otc.measure_beat_articulation(w_py, sr, specs[idx]["text"])["voiced_cps"])
                cps_rs = float(otc.measure_beat_articulation(w_rs, sr, specs[idx]["text"])["voiced_cps"])
                self.assertAlmostEqual(cps_py, cps_rs, delta=0.30, msg=f"voiced_cps drift beat {idx}")

            # Shared-stage acoustics parity & rollback
            src_stage = Path(rs_res["wav_paths"][0])
            os.environ["OPL_DISABLE_RUST_AUDIO_DSP"] = "1"
            otc.apply_shared_stage_acoustics(src_stage, td / "stage_py.wav", seed=42)
            os.environ.pop("OPL_DISABLE_RUST_AUDIO_DSP", None)
            rs_stage_meta = otc.apply_shared_stage_acoustics(src_stage, td / "stage_rs.wav", seed=42)
            self.assertTrue(str(rs_stage_meta.get("dsp_kernel", "")).startswith("opl_audio_dsp_rs/"))
            st_py, _ = sf.read(str(td / "stage_py.wav"), dtype="float32")
            st_rs, _ = sf.read(str(td / "stage_rs.wav"), dtype="float32")
            self.assertEqual(st_py.shape, st_rs.shape)
            self.assertLess(float(np.max(np.abs(st_rs))), 0.996)

            # 25-beat throughput benchmark (< 1.0s wall time in Rust)
            bench_specs = []
            for idx in range(25):
                wp = td / f"bench_{idx:02d}.wav"
                sf.write(str(wp), _synth_voice_clip(sr=sr, dur_s=3.4, f0_start=152.0 + (idx % 5) * 3.0, f0_end=164.0, seed=500 + idx), sr, subtype="PCM_16")
                bench_specs.append({"id": f"X{idx:02d}", "speaker": "host", "text": "这是一条用于测速的稳定节奏中文语音片段。", "wav_path": wp})
            t_b0 = time.perf_counter()
            bench_res = otc.equalize_episode_takes(bench_specs, td / "bench_rs")
            bench_s = time.perf_counter() - t_b0
            self.assertEqual(len(bench_res["wav_paths"]), 25)
            self.assertLess(bench_s, 1.0, f"25-beat Rust continuity too slow: {bench_s:.3f}s (6-beat py={py_s:.3f}s rs={rs_s:.3f}s)")


if __name__ == "__main__":
    unittest.main()
