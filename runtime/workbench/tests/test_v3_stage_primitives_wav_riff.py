#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for RIFF WAV chunk walking in `v3_stage_primitives._parse_wav_duration_ms`."""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import v3_stage_primitives as v3p


def _build_riff_wav(*, duration_ms: int, list_payload: bytes | None = None) -> bytes:
    sr, ch, bps = 24000, 1, 16
    byte_rate = sr * ch * (bps // 8)
    block_align = ch * (bps // 8)
    n_samples = max(240, int(round(duration_ms * sr / 1000.0)))
    fmt_body = struct.pack("<HHIIHH", 1, ch, sr, byte_rate, block_align, bps)
    fmt_chunk = b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body
    extra_chunks = b""
    if list_payload is not None:
        pad = b"\x00" if (len(list_payload) & 1) else b""
        extra_chunks = b"LIST" + struct.pack("<I", len(list_payload)) + list_payload + pad
    declared_data_bytes = n_samples * block_align
    actual_body = b"\x00\x00" * min(n_samples, 2048)
    data_chunk = b"data" + struct.pack("<I", declared_data_bytes) + actual_body
    riff_size = 4 + len(fmt_chunk) + len(extra_chunks) + 8 + len(actual_body)
    return b"RIFF" + struct.pack("<I", riff_size) + b"WAVE" + fmt_chunk + extra_chunks + data_chunk


class TestV3StagePrimitivesWavRiff(unittest.TestCase):
    def test_standard_44_byte_header_wav_duration(self) -> None:
        raw = _build_riff_wav(duration_ms=168444, list_payload=None)
        self.assertEqual(v3p._parse_wav_duration_ms(raw), 168444)

    def test_ffmpeg_list_info_chunk_before_data_even_and_odd_padding(self) -> None:
        # Even-length 26-byte ffmpeg Lavf LIST/INFO chunk (used to report 1ms when reading offset 40!)
        lavf_even = b"INFOISFT\x0e\x00\x00\x00Lavf60.16.100\x00"
        self.assertEqual(len(lavf_even), 26)
        raw_even = _build_riff_wav(duration_ms=168444, list_payload=lavf_even)
        self.assertEqual(v3p._parse_wav_duration_ms(raw_even), 168444)

        # Odd-length 25-byte LIST chunk with 1 RIFF word-alignment pad byte
        lavf_odd = b"INFOISFT\x0d\x00\x00\x00Lavf60.16.10\x00"
        self.assertEqual(len(lavf_odd), 25)
        raw_odd = _build_riff_wav(duration_ms=182849, list_payload=lavf_odd)
        self.assertEqual(v3p._parse_wav_duration_ms(raw_odd), 182849)

    def test_verify_stage_invariants_srt_accepts_ffmpeg_list_wav_upstream(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            wav_p = base / "audio.wav"
            srt_p = base / "subtitles.srt"
            wav_p.write_bytes(
                _build_riff_wav(duration_ms=170000, list_payload=b"INFOISFT\x0e\x00\x00\x00Lavf60.16.100\x00")
            )
            srt_p.write_text(
                "1\n00:00:00,320 --> 00:02:48,444\n日本私铁造城模式\n",
                encoding="utf-8",
            )
            aud_inv = v3p.verify_stage_invariants("audio", wav_p)
            self.assertEqual(aud_inv["duration_ms"], 170000)
            srt_inv = v3p.verify_stage_invariants("srt", srt_p, expected_duration_ms=aud_inv["duration_ms"])
            self.assertTrue(srt_inv["ok"])


if __name__ == "__main__":
    unittest.main()
