#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for upstream voice anchor & mixed-program noise-floor guard."""
from __future__ import annotations

from collections import OrderedDict
import math
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_cuda_pool as fcp
import one_take_continuity as otc
import voice_noise_guard as vng
import voxcpm_daemon as vd
import voxcpm_worker as vw


def _synth_baritone_voice_with_pauses(sr: int = 24000, f0_hz: float = 120.0) -> np.ndarray:
    """Create a realistic 4.2s full-band baritone harmonic voice signal with two internal pauses."""
    n = int(round(4.2 * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    sig = np.zeros(n, dtype=np.float64)
    for harm in range(1, 68):
        freq = f0_hz * harm
        if freq >= 0.45 * sr:
            break
        amp = (1.0 / (harm ** 1.15)) * (1.35 if 450.0 <= freq <= 1200.0 else (1.15 if 2200.0 <= freq <= 3400.0 else 1.0))
        sig += amp * np.sin(2.0 * math.pi * freq * t + 0.17 * harm)
    sig /= max(1e-9, float(np.max(np.abs(sig))))
    sig *= 0.42

    # Three voiced islands separated by realistic 420ms internal punctuation pauses
    env = np.zeros(n, dtype=np.float64)
    islands = [(0.18, 1.25), (1.68, 2.75), (3.18, 3.98)]
    fade_n = int(round(0.020 * sr))
    for st_s, en_s in islands:
        i0 = int(round(st_s * sr))
        i1 = int(round(en_s * sr))
        seg = np.ones(i1 - i0, dtype=np.float64)
        seg[:fade_n] *= np.linspace(0.0, 1.0, fade_n)
        seg[-fade_n:] *= np.linspace(1.0, 0.0, fade_n)
        env[i0:i1] = seg
    return (sig * env).astype(np.float32)


class TestVoiceNoiseGuard(unittest.TestCase):
    def test_runtime_sync_manifests_include_voice_noise_guard(self) -> None:
        self.assertIn("voice_noise_guard.py", vd.WORKER_RUNTIME_FILES)
        self.assertIn("voice_noise_guard.py", fcp.RUNTIME_SYNC_MODULES)

    def test_cola_stft_istft_exact_sample_reconstruction(self) -> None:
        rng = np.random.default_rng(123)
        for length in (4801, 24000, 51327):
            x = rng.uniform(-0.5, 0.5, size=length).astype(np.float64)
            _freqs, Zxx, nperseg, hop, orig_len = vng._cola_stft(x, 24000)
            rec = vng._cola_istft(Zxx, nperseg, hop, orig_len)
            self.assertEqual(rec.shape, x.shape)
            self.assertLess(float(np.max(np.abs(rec - x))), 1e-12)

    def test_denoise_voice_waveform_preserves_baritone_f0_and_suppresses_pause_static(self) -> None:
        sr = 24000
        clean = _synth_baritone_voice_with_pauses(sr=sr, f0_hz=119.5)
        rng = np.random.default_rng(42)
        # Add -41 dBFS broadband room static + 1150 Hz fan line (reproducing contaminated TA anchor)
        t = np.arange(clean.size, dtype=np.float64) / float(sr)
        static = rng.normal(0.0, 10.0 ** (-41.5 / 20.0), size=clean.size) + (10.0 ** (-46.0 / 20.0)) * np.sin(2.0 * math.pi * 1150.0 * t)
        noisy = (clean.astype(np.float64) + static).astype(np.float32)

        m_before = vng.measure_pause_noise_floor(noisy, sr)
        self.assertTrue(m_before["is_noisy_anchor"])
        self.assertGreater(m_before["pause_p12_dbfs"], -46.0)

        cleaned = vng.denoise_voice_waveform(noisy, sr, floor_gain_db=-34.0, oversub=1.85)
        self.assertEqual(cleaned.shape, noisy.shape)
        m_after = vng.measure_pause_noise_floor(cleaned, sr)
        self.assertFalse(m_after["is_noisy_anchor"])
        self.assertLess(m_after["pause_p12_dbfs"], -68.0)

        ac_clean_ref = vw.measure_waveform_acoustics(clean, sr)
        ac_after = vw.measure_waveform_acoustics(cleaned, sr)
        self.assertIsNotNone(ac_after["f0_med"])
        self.assertAlmostEqual(float(ac_clean_ref["f0_med"]), float(ac_after["f0_med"]), delta=1.2)
        td = vw._timbre_distance(ac_clean_ref["timbre_vec"], ac_after["timbre_vec"])
        self.assertIsNotNone(td)
        self.assertLess(float(td), 0.08)

    def test_sanitize_anchor_wav_file_and_worker_lru_integration(self) -> None:
        sr = 24000
        clean = _synth_baritone_voice_with_pauses(sr=sr, f0_hz=121.0)
        rng = np.random.default_rng(7)
        noisy = (clean + rng.normal(0.0, 10.0 ** (-40.0 / 20.0), size=clean.size).astype(np.float32)).astype(np.float32)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clean_wav = base / "clean_ref.wav"
            noisy_wav = base / "noisy_ref.wav"
            cache_dir = base / "san_cache"
            sf.write(str(clean_wav), clean, sr, subtype="PCM_16")
            sf.write(str(noisy_wav), noisy, sr, subtype="PCM_16")

            p_clean, san_c, _ = vng.sanitize_anchor_wav_file(clean_wav, cache_dir=cache_dir)
            self.assertFalse(san_c)
            self.assertEqual(p_clean, str(clean_wav))

            p_noisy, san_n, meta_n = vng.sanitize_anchor_wav_file(noisy_wav, cache_dir=cache_dir)
            self.assertTrue(san_n)
            self.assertNotEqual(p_noisy, str(noisy_wav))
            self.assertTrue(Path(str(p_noisy)).is_file())
            self.assertLess(meta_n["after"]["pause_p12_dbfs"], -68.0)

            seen_paths: list[str] = []

            class _FakeBackend:
                def build_prompt_cache(self, *, reference_wav_path=None, prompt_text=None, prompt_wav_path=None):
                    if reference_wav_path:
                        seen_paths.append(str(reference_wav_path))
                    if prompt_wav_path:
                        seen_paths.append(str(prompt_wav_path))
                    return {"mode": "combined" if prompt_text else "reference"}

            lru: OrderedDict = OrderedDict()
            vw._lru_get_prompt_bundle(
                _FakeBackend(),
                lru,
                reference=str(noisy_wav),
                prompt_wav=str(noisy_wav),
                prompt_text="测试锚点净化。",
                sf_mod=sf,
            )
            self.assertTrue(seen_paths)
            for sp in seen_paths:
                self.assertNotEqual(sp, str(noisy_wav))
                y_chk, sr_chk = sf.read(sp, dtype="float32")
                self.assertFalse(vng.measure_pause_noise_floor(y_chk, sr_chk)["is_noisy_anchor"])

    def test_denoise_mixed_program_preserves_harmonic_bgm_and_exact_duration(self) -> None:
        sr = 48000
        # 14s stereo track with chunk_sec=6.0 to exercise overlap-add chunking + stereo conservation
        voice_24k = _synth_baritone_voice_with_pauses(sr=24000, f0_hz=120.0)
        voice_48k = np.repeat(voice_24k, 2)
        voice_full = np.tile(voice_48k, 4)[: int(14.0 * sr)].astype(np.float64)
        t = np.arange(voice_full.size, dtype=np.float64) / float(sr)

        # Warm BGM piano chord (220 Hz + 277.18 Hz + 329.63 Hz) continuously across pauses
        bgm = (
            0.032 * np.sin(2.0 * math.pi * 220.0 * t)
            + 0.024 * np.sin(2.0 * math.pi * 277.18 * t)
            + 0.020 * np.sin(2.0 * math.pi * 329.63 * t)
        )
        # Gate broadband static onto active beats (simulating noisy TTS beats spliced with 0x0000 gaps)
        rng = np.random.default_rng(99)
        beat_gate = np.ones_like(voice_full)
        beat_gate[int(4.0 * sr) : int(4.4 * sr)] = 0.0
        beat_gate[int(8.4 * sr) : int(8.8 * sr)] = 0.0
        gated_hiss = rng.normal(0.0, 10.0 ** (-44.0 / 20.0), size=voice_full.size) * beat_gate

        mix_l = (voice_full + bgm + gated_hiss).astype(np.float32)
        mix_r = (voice_full + 0.95 * bgm + gated_hiss).astype(np.float32)
        stereo = np.stack([mix_l, mix_r], axis=1)

        cleaned, rep = vng.denoise_mixed_program_waveform(stereo, sr, chunk_sec=6.0)
        self.assertEqual(cleaned.shape, stereo.shape)
        self.assertTrue(rep["denoised"])
        self.assertGreater(rep["pause_mid_reduction_db"], 10.0)

        # Verify 220 Hz BGM chord inside an intra-beat pause remains intact (> 65% amplitude retained)
        p0, p1 = int(1.32 * sr), int(1.62 * sr)
        spec_before = np.abs(np.fft.rfft(stereo[p0:p1, 0]))
        spec_after = np.abs(np.fft.rfft(cleaned[p0:p1, 0]))
        f_grid = np.fft.rfftfreq(p1 - p0, d=1.0 / float(sr))
        idx_220 = int(np.argmin(np.abs(f_grid - 220.0)))
        self.assertGreater(float(spec_after[idx_220]), float(spec_before[idx_220]) * 0.65)

    def test_room_tone_default_lowered_to_minus_68_dbfs(self) -> None:
        bed = otc.generate_pink_brown_room_tone(24000, sr=24000)
        rms_db = 20.0 * math.log10(float(np.sqrt(np.mean(bed * bed))) + 1e-12)
        self.assertAlmostEqual(rms_db, -68.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
