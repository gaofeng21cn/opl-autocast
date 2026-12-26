from __future__ import annotations

from pathlib import Path
import sys
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import longform_omnibus_engine as loe  # noqa: E402


class LongformOmnibusEngineTests(unittest.TestCase):
    def test_split_and_verbatim_conservation(self) -> None:
        sentence = "在古老的丝绸之路上，每一块被风沙打磨过的陶片，都藏着跨文明交流的线索。"
        cues = loe.split_documentary_subtitle_cues(sentence, max_chars=18)
        self.assertGreaterEqual(len(cues), 2)
        loe.assert_verbatim_subtitle_conservation([sentence], cues)
        with self.assertRaises(ValueError):
            loe.assert_verbatim_subtitle_conservation([sentence], ["完全不同的错句子"])

    def test_allocate_cue_timings_sums_exactly_and_enforces_floor(self) -> None:
        cues = ["开篇", "这是一句明显更长的纪录片旁白解说句", "收尾"]
        timings = loe.allocate_cue_timings(cues, 10.0)
        self.assertEqual(len(timings), 3)
        self.assertAlmostEqual(timings[0][0], 0.0, places=6)
        self.assertAlmostEqual(timings[-1][1], 10.0, places=6)
        for idx, (s, e, _) in enumerate(timings):
            self.assertGreaterEqual(e - s, 0.74)
            if idx > 0:
                self.assertAlmostEqual(s, timings[idx - 1][1], places=6)

    def test_verify_remastered_master_seams_delegates_cleanly(self) -> None:
        work = {
            "structure": {
                "intro": {"enabled": True, "narration_lines": ["序幕"]},
                "outro": {"enabled": True, "narration_lines": ["尾声"]},
                "chapters": [{"transition_card": {"enabled": True, "duration_sec": 2.8}}],
            }
        }
        manifest = {"chapters": [{"start_sec": 0.0}, {"start_sec": 12.0}, {"start_sec": 60.0}]}
        report = loe.verify_remastered_master_seams(
            Path("dummy.mp4"),
            work,
            manifest,
            75.0,
            measure_lufs_fn=lambda _p, _s, _d: -14.0,
        )
        self.assertEqual(len(report), 2)
        self.assertTrue(all(r.get("ok") for r in report))


if __name__ == "__main__":
    unittest.main()
