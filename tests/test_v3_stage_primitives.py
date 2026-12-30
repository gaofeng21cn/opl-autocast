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

    def test_v32_policy_digest_lineage_keeps_media_stage_digests_orthogonal(self) -> None:
        ep = self._sample_spec("现代麻醉安全与脉搏血氧监测")
        ep["xhs_title"] = "现代麻醉监测演进"
        d1 = v3p.compile_effective_digest(
            ep,
            policy_sha256="a" * 64,
            evaluated_files_sha256={"小红书文案.txt": "1" * 64, "subtitles.srt": "2" * 64},
        )
        d2 = v3p.compile_effective_digest(
            ep,
            policy_sha256="b" * 64,
            evaluated_files_sha256={"小红书文案.txt": "1" * 64, "subtitles.srt": "2" * 64},
        )
        self.assertTrue(d1["compliance_digest"].startswith("v3:comp:"))
        self.assertEqual(len(d1["compliance_digest"]), len("v3:comp:") + 32)
        self.assertNotEqual(d1["compliance_digest"], d2["compliance_digest"])
        # Policy pack upgrade must NEVER invalidate audio/srt/video/cover stage digests!
        self.assertEqual(d1["stage_digests"], d2["stage_digests"])

        bad_ep = self._sample_spec("早期集市吸笑气的危险示范")
        d_bad = v3p.compile_effective_digest(bad_ep)
        self.assertEqual(d_bad["compliance_ok"], 0)
        self.assertIn("笑气", d_bad["compliance_violations"])

    def test_v32b_rule195_pack_cache_and_precompiled_regex_hot_path(self) -> None:
        import json as _json
        import os as _os
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            pack_p = Path(td) / "xiaohongshu_rule195.json"
            pack_p.write_text(
                _json.dumps(
                    {
                        "version": "2026.12.24-rev1.7",
                        "prohibited_terms": ["测试禁词Alpha"],
                        "shared_rule195_rules": {
                            "inhalant_slang": {"pattern": "笑气", "flags": "g"},
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            v3p._reset_rule195_caches_for_tests()
            ep = self._sample_spec("严谨循证科普无违规")
            with mock.patch.dict(_os.environ, {"OPL_RULE195_PACK_PATH": str(pack_p)}, clear=False):
                d1 = v3p.compile_effective_digest(ep)
                self.assertEqual(d1["compliance_policy_rev"], "2026.12.24-rev1.7")
                self.assertEqual(d1["compliance_ok"], 1)
                with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected disk read_bytes")):
                    for _ in range(25):
                        dn = v3p.compile_effective_digest(ep)
                        self.assertEqual(dn["compliance_digest"], d1["compliance_digest"])
                pack_p.write_text(
                    _json.dumps(
                        {
                            "version": "2026.12.25-rev1.8",
                            "prohibited_terms": ["循证科普", "扩充字节避免同长"],
                            "shared_rule195_rules": {
                                "inhalant_slang": {"pattern": "笑气", "flags": "g"},
                            },
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                d2 = v3p.compile_effective_digest(ep)
                self.assertEqual(d2["compliance_policy_rev"], "2026.12.25-rev1.8")
                self.assertEqual(d2["compliance_ok"], 0)
            v3p._reset_rule195_caches_for_tests()

    def test_medical_science_profile_blocks_meta_and_all_surface_violations(self) -> None:
        import json as _json
        import os as _os
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            pack_p = Path(td) / "xiaohongshu_rule195.json"
            pack_p.write_text(
                _json.dumps(
                    {
                        "version": "2026.12.25-rev2.1",
                        "shared_rule195_rules": {"inhalant_slang": {"pattern": "笑气", "flags": "g"}},
                        "medical_science_rules": {
                            "non_subtitle_rules": [
                                {"code": "uncertified_doctor_persona_claim", "pattern": r"(?<![住出医])本院", "flags": "g"}
                            ],
                            "all_surface_rules": [
                                {"code": "medical_efficacy_or_drug_absolute", "pattern": r"铁律|救命", "flags": "g"}
                            ],
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            v3p._reset_rule195_caches_for_tests()
            with mock.patch.dict(_os.environ, {"OPL_RULE195_PACK_PATH": str(pack_p)}, clear=False):
                ep_benyuan = self._sample_spec("单中心队列分析")
                ep_benyuan["title"] = "本院内测AUC 0.95外部跌到0.66"
                ep_benyuan["compliance_profile"] = "medical-science"
                d_med_1 = v3p.compile_effective_digest(ep_benyuan)
                self.assertEqual(d_med_1["compliance_ok"], 0)
                self.assertIn("本院", d_med_1["compliance_violations"])

                ep_tielv = self._sample_spec("术后酮体监测")
                ep_tielv["title"] = "提前3-4天停药铁律"
                ep_tielv["compliance_profile"] = "medical-science"
                d_med_2 = v3p.compile_effective_digest(ep_tielv)
                self.assertEqual(d_med_2["compliance_ok"], 0)
                self.assertIn("铁律", d_med_2["compliance_violations"])

                ep_chcopy = self._sample_spec("免疫治疗随访")
                ep_chcopy["channels_copy"] = "不要停掉救命的抗肿瘤免疫药"
                ep_chcopy["compliance_profile"] = "medical-science"
                d_med_3 = v3p.compile_effective_digest(ep_chcopy)
                self.assertEqual(d_med_3["compliance_ok"], 0)
                self.assertIn("救命", d_med_3["compliance_violations"])

                # Same phrasing passes under general profile
                ep_gen = dict(ep_benyuan, compliance_profile="general")
                d_gen = v3p.compile_effective_digest(ep_gen)
                self.assertEqual(d_gen["compliance_ok"], 1)
            v3p._reset_rule195_caches_for_tests()

    def test_bundled_rule195_rev21_and_xhs_tags_gate(self) -> None:
        import json as _json

        import compliance_pack_loader as _cpl
        self.assertFalse((REPO_ROOT / "compliance_packs" / "xiaohongshu_rule195.json").exists())
        _, _, pack_ver, pack_doc = _cpl.load_rule195_pack_with_meta()
        self.assertEqual(pack_ver, "2026.12.30-rev2.2")
        self.assertEqual(pack_doc.get("version"), "2026.12.30-rev2.2")

        v3p._reset_rule195_caches_for_tests()
        for bad_tag in ("#司美格鲁肽", "#保命", "#夺命"):
            ep_med = self._sample_spec("肠促胰素代谢作用机制解读")
            ep_med["compliance_profile"] = "medical-science"
            ep_med["xhs_tags"] = ["#健康科普", bad_tag]
            d_med = v3p.compile_effective_digest(ep_med)
            self.assertEqual(d_med["compliance_ok"], 0, f"expected medical-science block on {bad_tag}")
            self.assertTrue(
                any(bad_tag.lstrip("#") in str(v) for v in d_med["compliance_violations"]),
                f"missing violation for {bad_tag}: {d_med['compliance_violations']}",
            )

            ep_gen = dict(ep_med, compliance_profile="general")
            d_gen = v3p.compile_effective_digest(ep_gen)
            self.assertEqual(d_gen["compliance_ok"], 1, f"general profile should not block {bad_tag}")

    def test_upstream_chapter_fingerprint_invalidates_video_only_without_affecting_standard_shots(self) -> None:
        base_ep = self._sample_spec("测试标准单集")
        std_shot = {"layout": "papercut_stage", "assets": ["a1"], "camera": "parallax_25d", "headline": "标题"}
        ep_std = {**base_ep, "shots": [std_shot]}
        d_std = v3p.compile_effective_digest(ep_std)["stage_digests"]
        expected_video_in = {
            "audio_digest": d_std["audio"],
            "srt_digest": d_std["srt"],
            "shots": [{"index": 0, "layout": "papercut_stage", "assets": ["a1"], "camera": "parallax_25d", "headline": "标题"}],
            "dimensions": "1920x1080",
            "edition_std": str(ep_std.get("edition_std") or "2.4"),
        }
        self.assertEqual(d_std["video"], "v3:video:" + v3p._canonical_sha256(expected_video_in)[:32])

        bili_shot_v1 = {
            "shot_index": 1,
            "composition_mode": "reauthored_omnibus",
            "source_kind": "vault_episode",
            "series_id": "demo_s01",
            "item_id": "01_ep",
            "trim_start_sec": 0.0,
            "transition_card": {"enabled": True, "duration_sec": 2.8, "title": "第一章", "subtitle": ""},
            "upstream_primary_sha256": "11111111111111111111111111111111",
            "upstream_voice_engine": "3.0.0",
            "upstream_stage_plugins": {"puppet_theatre": "3.0.0"},
        }
        bili_shot_v2 = {
            **bili_shot_v1,
            "upstream_primary_sha256": "22222222222222222222222222222222",
            "upstream_stage_plugins": {"puppet_theatre": "3.0.1"},
        }
        d_b1 = v3p.compile_effective_digest({**base_ep, "shots": [bili_shot_v1]})["stage_digests"]
        d_b2 = v3p.compile_effective_digest({**base_ep, "shots": [bili_shot_v2]})["stage_digests"]
        self.assertEqual(d_b1["audio"], d_b2["audio"])
        self.assertEqual(d_b1["srt"], d_b2["srt"])
        self.assertNotEqual(d_b1["video"], d_b2["video"])


if __name__ == "__main__":
    unittest.main()
