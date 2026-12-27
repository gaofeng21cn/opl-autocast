#!/usr/bin/env python3
"""Unit tests for lossless FLAC codec helpers, centralized voice FLAC CAS, and voxcpm_daemon GC."""
from __future__ import annotations

import hashlib
import math
import os
import pathlib
import struct
import sys
import tempfile
import time
import unittest
import wave

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _opl_audio_codec as codec  # noqa: E402


def _write_sine_wav(path: pathlib.Path, *, sr: int = 24000, seconds: float = 0.6) -> bytes:
    n = int(sr * seconds)
    frames = bytearray()
    for i in range(n):
        sample = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / sr))
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))
    return bytes(frames)


class TestOplAudioCodecAndCas(unittest.TestCase):
    def test_wav_flac_roundtrip_bit_exact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "src.wav"
            dst = pathlib.Path(td) / "dst.wav"
            orig_pcm = _write_sine_wav(src)
            self.assertTrue(codec.is_valid_wav_fast(src))
            flac_bytes = codec.wav_file_to_flac_bytes(src)
            self.assertTrue(flac_bytes.startswith(b"fLaC"))
            self.assertLess(len(flac_bytes), src.stat().st_size)
            codec.flac_bytes_to_wav_file(flac_bytes, dst)
            with wave.open(str(dst), "rb") as wf:
                roundtrip_pcm = wf.readframes(wf.getnframes())
            self.assertEqual(orig_pcm, roundtrip_pcm)

    def test_voice_cas_store_dedup_and_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            cas_dir = root / "cas"
            src = root / "take.wav"
            dst = root / "hydrated.wav"
            _write_sine_wav(src)
            key = hashlib.sha256(b"sample-voice-key").hexdigest()
            rec = {"text": "你好世界", "tts_text": "你好世界", "model_text": "你好世界"}
            self.assertTrue(codec.voice_cas_store(key, src, rec, cas_dir=cas_dir))
            flac_p = cas_dir / key[:2] / f"{key}.flac"
            self.assertTrue(flac_p.is_file())
            mtime_first = flac_p.stat().st_mtime_ns
            # Second identical store must dedup-skip rewriting the file
            self.assertTrue(codec.voice_cas_store(key, src, rec, cas_dir=cas_dir))
            self.assertEqual(flac_p.stat().st_mtime_ns, mtime_first)

            # Text mismatch must miss
            miss = codec.voice_cas_lookup(key, dst, expected_tts_text="其他文本", cas_dir=cas_dir)
            self.assertIsNone(miss)
            self.assertFalse(dst.exists())

            # Matching lookup hydrates bit-exact WAV
            hit = codec.voice_cas_lookup(key, dst, expected_tts_text="你好世界", cas_dir=cas_dir)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit["sha256"], codec._sha256_file(dst))
            self.assertEqual(codec._pcm_sha256(dst), codec._pcm_sha256(src))
            self.assertEqual(dst.read_bytes(), src.read_bytes())

    def test_daemon_runs_gc_ttl_and_active_protection(self) -> None:
        try:
            import tts_daemon as td_mod  # type: ignore
        except Exception as exc:
            self.skipTest(f"fastapi/uvicorn unavailable in test env: {exc}")
        with tempfile.TemporaryDirectory() as td:
            rt = pathlib.Path(td)
            runs = rt / "runs"
            old_dir = runs / "old_wave"
            active_dir = runs / "active_wave"
            fresh_dir = runs / "fresh_wave"
            for d in (old_dir, active_dir, fresh_dir):
                d.mkdir(parents=True)
                (d / "seg.wav").write_bytes(b"\x00" * 10240)
            old_ts = time.time() - 48 * 3600
            os.utime(old_dir / "seg.wav", (old_ts, old_ts))
            os.utime(old_dir, (old_ts, old_ts))
            os.utime(active_dir / "seg.wav", (old_ts, old_ts))
            os.utime(active_dir, (old_ts, old_ts))

            pool = td_mod.BreezeWorkerPool(
                runtime_root=rt,
                model_root=rt / "models",
                worker_py=rt / "tts_worker.py",
                venv_py=pathlib.Path(sys.executable),
                max_workers=1,
                max_batch_size=24,
                idle_unload_sec=60.0,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                runs_ttl_hours=24.0,
                runs_max_gib=4.0,
            )
            try:
                pool._active_run_dirs[str(active_dir)] = 1
                rep = pool.gc_runs_dir(grace_sec=1800.0)
                self.assertEqual(rep["removed_dirs"], 1)
                self.assertFalse(old_dir.exists())
                self.assertTrue(active_dir.exists())
                self.assertTrue(fresh_dir.exists())
            finally:
                pool.shutdown()


if __name__ == "__main__":
    unittest.main()
