#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for BT.709 limited-range editorial output and zero-reencode / selective omnibus concat."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import longform_omnibus_engine as loe  # noqa: E402
import render_bili_editorial_stage as rbes  # noqa: E402


def _has_videotoolbox() -> bool:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=15, check=False)
    return "h264_videotoolbox" in (r.stdout or "")


def _has_cjk_fonts() -> bool:
    return all((rbes.DEFAULT_FONT_DIR / fn).is_file() for _fam, _wt, fn in rbes.FONT_SPECS)


def _make_clip(path: Path, *, width: int = 1280, height: int = 720, fps: int = 24, dur: float = 1.5, color: str = "navy", ab: str = "192k", bf: int | None = None) -> None:
    preset = "veryfast"
    bf_args = ["-bf", str(bf)] if bf is not None else []
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}:r={fps}:d={dur}",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", str(dur),
            "-c:v", "libx264", "-profile:v", "high", "-level:v", "3.1", "-preset", preset, *bf_args,
            "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-video_track_timescale", "12288",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", ab,
            str(path),
        ],
        check=True,
        timeout=30,
    )


class TestBiliEditorialBt709AndFastConcat(unittest.TestCase):
    def test_editorial_driver_declares_limited_bt709_conversion(self) -> None:
        src = rbes._NODE_STREAM_DRIVER
        self.assertIn("scale=in_range=full:out_range=limited:out_color_matrix=bt709,format=yuv420p", src)
        self.assertIn('"-color_range", "tv"', src)
        self.assertIn('"-colorspace", "bt709"', src)
        self.assertIn('"-level:v", "3.1"', src)

    def test_uniform_bt709_clips_with_mixed_aac_hit_video_copy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t_bt709_cp_") as td:
            tdir = Path(td)
            c1 = tdir / "c1.mp4"
            c2 = tdir / "c2.mp4"
            _make_clip(c1, width=1280, height=720, fps=24, dur=1.2, color="navy", ab="192k")
            _make_clip(c2, width=1280, height=720, fps=24, dur=1.5, color="darkgreen", ab="128k")
            master = tdir / "master.mp4"
            mode = loe.concat_segments_robust(
                [c1, c2], master, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertIn(mode, ("lossless_copy", "video_copy_audio_normalized"))

    def test_is_video_copy_stderr_acceptable_policy(self) -> None:
        self.assertEqual(loe._is_video_copy_stderr_acceptable("", 10), (True, 0))
        seam_msg = (
            "[vost#0:0/copy] Non-monotonic DTS; previous: 100, current: 99; changing to 101. "
            "This may result in incorrect timestamps in the output file.\n"
        )
        self.assertEqual(loe._is_video_copy_stderr_acceptable(seam_msg * 5, 14), (True, 5))
        self.assertEqual(loe._is_video_copy_stderr_acceptable(seam_msg * 100, 14), (False, 100))
        self.assertEqual(loe._is_video_copy_stderr_acceptable("corrupt bitstream detected\n", 14)[0], False)
        self.assertEqual(loe._is_video_copy_stderr_acceptable("incorrect timestamps in stream\n", 14)[0], False)

    def test_mixed_bframes_clips_hit_video_copy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t_bf_mix_") as td:
            tdir = Path(td)
            c1 = tdir / "c1.mp4"
            c2 = tdir / "c2.mp4"
            c3 = tdir / "c3.mp4"
            _make_clip(c1, width=1280, height=720, fps=24, dur=1.2, color="navy", ab="192k", bf=2)
            _make_clip(c2, width=1280, height=720, fps=24, dur=1.2, color="darkgreen", ab="192k", bf=0)
            _make_clip(c3, width=1280, height=720, fps=24, dur=1.2, color="maroon", ab="192k", bf=2)
            master = tdir / "master.mp4"
            mode = loe.concat_segments_robust(
                [c1, c2, c3], master, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertIn(mode, ("lossless_copy", "video_copy_audio_normalized"))
            self.assertNotIn("videotoolbox", mode)
            dur = loe._probe_media_duration_sec(master)
            self.assertTrue(loe.verify_mp4_3point_decode(master, dur))

    @unittest.skipUnless(_has_cjk_fonts(), "Local CJK fonts required for headless Chromium render")
    def test_render_segment_emits_limited_bt709_yuv420p(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t_bt709_") as td:
            tdir = Path(td)
            wav = tdir / "a.wav"
            out_mp4 = tdir / "card.mp4"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-t", "1.2", "-i", "anullsrc=r=48000:cl=stereo", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(wav)],
                check=True,
                timeout=30,
            )
            rbes.render_bili_editorial_segment(
                {
                    "theme": "chapter",
                    "duration": 1.2,
                    "fps": 24,
                    "timescale": 12288,
                    "kicker": "第 01 章",
                    "title": "BT709 测试",
                    "subtitle": "零重编码",
                    "cues": [],
                    "cutout_path": "",
                    "audio_wav": str(wav),
                    "output_mp4": str(out_mp4),
                    "verify_qa": False,
                }
            )
            pr = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=pix_fmt,color_range,color_space,r_frame_rate,time_base",
                    "-of", "json", str(out_mp4),
                ],
                capture_output=True, text=True, check=True, timeout=30,
            )
            st = json.loads(pr.stdout)["streams"][0]
            self.assertEqual(st["pix_fmt"], "yuv420p")
            self.assertEqual(st["color_range"], "tv")
            self.assertEqual(st["color_space"], "bt709")
            self.assertEqual(st["r_frame_rate"], "24/1")

            ch = tdir / "ch.mp4"
            _make_clip(ch, width=1280, height=720, fps=24, dur=1.5, color="darkgreen", ab="128k")
            master = tdir / "master.mp4"
            mode = loe.concat_segments_robust(
                [out_mp4, ch], master, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertIn(mode, ("lossless_copy", "video_copy_audio_normalized"))

    @unittest.skipUnless(_has_videotoolbox(), "h264_videotoolbox encoder only available on macOS")
    def test_selective_heterogeneous_fallback_skips_conformant_clips(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t_sel_") as td:
            tdir = Path(td)
            ok_clip = tdir / "ok.mp4"
            bad_clip = tdir / "bad.mp4"
            _make_clip(ok_clip, width=1280, height=720, fps=24, dur=1.2)
            _make_clip(bad_clip, width=640, height=360, fps=30, dur=1.2, color="maroon")
            master = tdir / "master.mp4"
            mode = loe.concat_segments_robust(
                [ok_clip, bad_clip], master, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertEqual(mode, "h264_videotoolbox_selective_audio_normalized")
            self.assertTrue(master.is_file())

    def test_selective_keep_conformant_requires_profile_color_and_timescale(self) -> None:
        base_sig = {
            "video": ("h264", 1280, 720, "yuv420p", "24/1"),
            "audio": ("aac", 48000, 2),
            "video_meta": {
                "profile": "High",
                "color_range": "tv",
                "color_space": "bt709",
                "time_base": "1/12288",
            },
        }
        self.assertTrue(loe._is_selective_keep_conformant(base_sig, target_w=1280, target_h=720, target_fps=24, target_timescale=12288))
        for key, bad_val in (
            ("profile", "Constrained Baseline"),
            ("color_range", "pc"),
            ("color_space", ""),
            ("time_base", "1/15360"),
        ):
            mut = {**base_sig, "video_meta": {**base_sig["video_meta"], key: bad_val}}
            self.assertFalse(loe._is_selective_keep_conformant(mut, target_w=1280, target_h=720, target_fps=24, target_timescale=12288))

    @unittest.skipUnless(_has_videotoolbox(), "h264_videotoolbox encoder only available on macOS")
    def test_three_clip_selective_and_baseline_heterogeneous_concat(self) -> None:
        with tempfile.TemporaryDirectory(prefix="t_sel3_") as td:
            tdir = Path(td)
            ok1 = tdir / "ok1.mp4"
            bad = tdir / "bad.mp4"
            ok2 = tdir / "ok2.mp4"
            _make_clip(ok1, width=1280, height=720, fps=24, dur=1.5, color="navy")
            _make_clip(bad, width=640, height=360, fps=30, dur=1.5, color="maroon")
            _make_clip(ok2, width=1280, height=720, fps=24, dur=1.5, color="darkgreen")
            out_sel = tdir / "sel3.mp4"
            mode_sel = loe.concat_segments_robust(
                [ok1, bad, ok2], out_sel, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertEqual(mode_sel, "h264_videotoolbox_selective_audio_normalized")
            chk_sel = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out_sel), "-f", "null", "-"], capture_output=True, text=True, timeout=30)
            self.assertEqual(chk_sel.returncode, 0, chk_sel.stderr)
            self.assertEqual((chk_sel.stderr or "").strip(), "")

            b0 = tdir / "b0.mp4"
            b1 = tdir / "b1.mp4"
            b2 = tdir / "b2.mp4"
            for cp, size, sr, layout in ((b0, "1280x720", 48000, "stereo"), (b1, "640x360", 24000, "mono"), (b2, "1280x720", 48000, "stereo")):
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"color=c=0x223344:s={size}:r=24:d=1.5",
                        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={sr}:duration=1.5",
                        "-af", f"volume=-16dB,aformat=channel_layouts={layout}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", "24",
                        "-c:a", "aac", "-ar", str(sr), "-b:a", "128k",
                        str(cp),
                    ],
                    check=True,
                    timeout=30,
                )
            out_bl = tdir / "bl3.mp4"
            mode_bl = loe.concat_segments_robust(
                [b0, b1, b2], out_bl, tdir, target_w=1280, target_h=720, target_fps=24, target_sample_rate=48000,
            )
            self.assertEqual(mode_bl, "h264_videotoolbox_audio_normalized")
            chk_bl = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out_bl), "-f", "null", "-"], capture_output=True, text=True, timeout=30)
            self.assertEqual(chk_bl.returncode, 0, chk_bl.stderr)
            self.assertEqual((chk_bl.stderr or "").strip(), "")


if __name__ == "__main__":
    unittest.main()
