#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for V3 Early Cutoff Pure Stage Primitives (`test_v3_stage_primitives.py`)."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import v3_stage_primitives as v3p


class TestV3StagePrimitives(unittest.TestCase):
    def _sample_spec(self, text: str = "痛风发作时尿酸结晶沉积在关节滑膜") -> dict:
        return {
            "episode_key": "dr-mie:gout_s01:01_uric_acid",
            "title": "痛风与尿酸结晶真相",
            "series_display_name": "痛风立体剪纸剧场",
            "voice_profile": {"voice_id": "drmie_v24", "anchor_sha256": "abc123"},
            "segments": [
                {"spoken_text": text, "subtitle_text": text, "pause_ms": 200},
                {"spoken_text": "急性期不要盲目加降尿酸药", "subtitle_text": "急性期不要盲目加降尿酸药", "pause_ms": 200},
            ],
        }

    def test_early_cutoff_unmatched_lexicon_change_causes_zero_digest_drift(self) -> None:
        ep_a = self._sample_spec("痛风发作时尿酸结晶沉积在关节滑膜")
        ep_b = self._sample_spec("希腊神话普罗米修斯盗火与潘多拉之瓮")

        base_lexicon = {"滑膜": "滑膜(huá mó)", "潘多拉": "潘多拉(Pān duō lā)"}
        d_a1 = v3p.compile_effective_digest(ep_a, lexicon=base_lexicon)
        d_b1 = v3p.compile_effective_digest(ep_b, lexicon=base_lexicon)

        # Modify "滑膜" + add 50 unrelated lexicon entries: ONLY ep_a changes; ep_b has ZERO audio/srt/video/cover drift!
        updated_lexicon = dict(base_lexicon)
        updated_lexicon["滑膜"] = "滑膜(huá-mó-v2)"
        for i in range(50):
            updated_lexicon[f"无关词条{i}"] = f"读音{i}"

        d_a2 = v3p.compile_effective_digest(ep_a, lexicon=updated_lexicon)
        d_b2 = v3p.compile_effective_digest(ep_b, lexicon=updated_lexicon)

        self.assertNotEqual(d_a1["stage_digests"]["audio"], d_a2["stage_digests"]["audio"])
        # Cover is orthogonal to audio even on ep_a!
        self.assertEqual(d_a1["stage_digests"]["cover"], d_a2["stage_digests"]["cover"])
        # ep_b does not contain "滑膜", so ALL 4 stage digests remain 100% identical!
        self.assertEqual(d_b1["stage_digests"], d_b2["stage_digests"])

    def test_subtitle_homophone_fix_keeps_audio_and_cover_digests_unchanged(self) -> None:
        ep = self._sample_spec("再接再励守护关节健康")
        d1 = v3p.compile_effective_digest(ep, typo_map={})
        d2 = v3p.compile_effective_digest(ep, typo_map={"再接再励": "再接再厉"})

        self.assertEqual(d1["stage_digests"]["audio"], d2["stage_digests"]["audio"])
        self.assertEqual(d1["stage_digests"]["cover"], d2["stage_digests"]["cover"])
        self.assertNotEqual(d1["stage_digests"]["srt"], d2["stage_digests"]["srt"])
        self.assertNotEqual(d1["stage_digests"]["video"], d2["stage_digests"]["video"])

    def test_materialize_all_four_stages_and_verify_invariants(self) -> None:
        ep = self._sample_spec()
        with tempfile.TemporaryDirectory() as td:
            wdir = Path(td)
            r_aud = v3p.materialize_stage("audio", ep, wdir / "s_audio")
            r_srt = v3p.materialize_stage(
                "srt", ep, wdir / "s_srt", upstream_artifacts={"audio": r_aud["output_path"]}
            )
            r_vid = v3p.materialize_stage(
                "video",
                ep,
                wdir / "s_video",
                upstream_artifacts={"audio": r_aud["output_path"], "srt": r_srt["output_path"]},
            )
            r_cov = v3p.materialize_stage("cover", ep, wdir / "s_cover")

            self.assertGreater(r_aud["duration_ms"], 1000)
            self.assertEqual(r_vid["dimensions"], "1920x1080")
            self.assertEqual(r_cov["dimensions"], "1440x1080")
            self.assertFalse(r_vid["audit_provenance"]["recompute_trigger"])

            # Bad cover aspect (e.g. 1080x1440 portrait) must fail closed
            bad_cov = wdir / "bad_cover.jpg"
            bad_cov.write_bytes(v3p._synthesize_deterministic_std24_jpeg(1080, 1440, "bad"))
            with self.assertRaises(v3p.StageInvariantError):
                v3p.verify_stage_invariants("cover", bad_cov)


if __name__ == "__main__":
    unittest.main()
