#!/usr/bin/env python3
"""Unit tests for acoustic silence-valley trim snapping, zero-bleed tail gate & seam continuity."""
from __future__ import annotations

import array
import math
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audio_baseline as ab  # noqa: E402


def _write_segments_wav(
    path: Path,
    segments: list[tuple[float, float]],
    *,
    sample_rate: int = 24000,
    freq_hz: float = 220.0,
) -> None:
    """Write mono PCM16 WAV from `(duration_sec, amplitude_0_to_1)` segments."""
    samples = array.array("h")
    phase = 0.0
    step = 2.0 * math.pi * freq_hz / float(sample_rate)
    for dur_s, amp in segments:
        count = max(1, int(round(dur_s * sample_rate)))
        for _ in range(count):
            val = int(max(-32767, min(32767, round(math.sin(phase) * amp * 32767.0))))
            samples.append(val)
            phase += step
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())


class TestAudioSeamAndValleyTrim(unittest.TestCase):
    def test_verify_audio_seam_continuity_gate(self) -> None:
        rep = ab.verify_audio_seam_continuity(
            [("intro_to_ch01", -15.8, -15.1), ("last_ch_to_outro", -16.2, -16.9)],
            max_delta_lufs=1.2,
        )
        self.assertEqual(len(rep), 2)
        self.assertTrue(all(item["ok"] for item in rep))
        self.assertAlmostEqual(rep[0]["delta_lufs"], 0.7, places=2)

        with self.assertRaises(ValueError) as ctx:
            ab.verify_audio_seam_continuity([("bad_seam", -18.0, -14.0)], max_delta_lufs=1.2)
        self.assertIn("bad_seam", str(ctx.exception))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
    def test_snap_trim_end_to_silence_valley_avoids_late_onset_bleed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "lagging_srt.wav"
            # Tone 0.0-1.55s, silence valley 1.55-2.05s, next clause tone 2.05-3.8s
            _write_segments_wav(wav_p, [(1.55, 0.25), (0.50, 0.0), (1.75, 0.25)])
            snapped, meta = ab.snap_trim_end_to_silence_valley(wav_p, 2.25)
            self.assertTrue(meta["snapped"], f"Expected snap inside valley, got {meta}")
            self.assertTrue(meta["flanked_by_speech"], f"Expected speech-flanked valley, got {meta}")
            self.assertGreaterEqual(snapped, 1.55)
            self.assertLessEqual(snapped, 2.05)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
    def test_verify_trim_tail_no_speech_bleed_pass_and_fail_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            clean_p = tdir / "clean.wav"
            _write_segments_wav(clean_p, [(0.80, 0.25), (0.70, 0.0)])
            res = ab.verify_trim_tail_no_speech_bleed(clean_p)
            self.assertTrue(res["ok"])
            self.assertFalse(res["bleed_detected"])

            abrupt_p = tdir / "abrupt.wav"
            _write_segments_wav(abrupt_p, [(1.20, 0.25)])
            with self.assertRaises(ValueError) as ctx_abrupt:
                ab.verify_trim_tail_no_speech_bleed(abrupt_p)
            self.assertIn("abrupt mid-syllable cut", str(ctx_abrupt.exception))

            bleed_p = tdir / "bleed.wav"
            _write_segments_wav(bleed_p, [(0.60, 0.25), (0.30, 0.0), (0.15, 0.25), (0.25, 0.0)])
            with self.assertRaises(ValueError) as ctx_bleed:
                ab.verify_trim_tail_no_speech_bleed(bleed_p)
            self.assertIn("leaked syllable", str(ctx_bleed.exception))


if __name__ == "__main__":
    unittest.main()
