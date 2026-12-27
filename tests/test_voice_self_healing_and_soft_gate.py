from __future__ import annotations

import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "runtime/workbench/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import render_narration as rn  # noqa: E402


def _make_harmonic(sr: int, segments: list[tuple[float, float]]):
    assert np is not None
    parts = []
    for f0, dur_s in segments:
        n = int(round(sr * dur_s))
        t = np.arange(n, dtype=np.float64) / float(sr)
        sig = 0.45 * np.sin(2.0 * np.pi * f0 * t) + 0.25 * np.sin(2.0 * np.pi * 2.0 * f0 * t)
        parts.append(sig.astype(np.float32))
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def _write_wav(path: Path, arr, sr: int = 24000) -> None:
    pcm = np.clip(arr * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestVoiceSelfHealingAndSoftGate(unittest.TestCase):
    def test_classify_voice_consistency_severity_tiers(self) -> None:
        self.assertEqual(
            rn._classify_voice_consistency_severity({"passed": True, "tracks": {}}),
            "pass",
        )
        # Marginal +0.065 st adjacent overrun (5.565 vs 5.5) -> soft_warn
        soft_audit = {
            "passed": False,
            "tracks": {
                "host_b:zh": {
                    "passed": False,
                    "oob_units": 0,
                    "max_adj_jump_st": 5.565,
                    "p10_90_span_st": 3.8,
                    "max_intra_span_st": 6.1,
                    "caps": {"max_adj_jump_st": 5.5, "p10_90_span_st": 4.4, "max_intra_span_st": 6.8},
                }
            },
        }
        self.assertEqual(rn._classify_voice_consistency_severity(soft_audit), "soft_warn")

        # Hard overrun on adjacent jump (> cap + 0.50) -> hard_fail
        hard_adj = json.loads(json.dumps(soft_audit))
        hard_adj["tracks"]["host_b:zh"]["max_adj_jump_st"] = 6.2
        self.assertEqual(rn._classify_voice_consistency_severity(hard_adj), "hard_fail")

        # OOB unit -> hard_fail
        hard_oob = json.loads(json.dumps(soft_audit))
        hard_oob["tracks"]["host_b:zh"]["oob_units"] = 1
        self.assertEqual(rn._classify_voice_consistency_severity(hard_oob), "hard_fail")

    @unittest.skipIf(np is None, "numpy required")
    def test_audit_populates_offending_beats_for_adjacent_jump(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1, p2, p3 = Path(td) / "b01.wav", Path(td) / "b02.wav", Path(td) / "b03.wav"
            _write_wav(p1, _make_harmonic(24000, [(130.0, 2.5)]))
            _write_wav(p2, _make_harmonic(24000, [(185.0, 2.5)]))
            _write_wav(p3, _make_harmonic(24000, [(132.0, 2.5)]))
            recs = [
                {"id": "B01", "audio": str(p1), "text": "稳定开头。", "lang": "zh", "speaker": "ta"},
                {"id": "B02", "audio": str(p2), "text": "突然拉高。", "lang": "zh", "speaker": "ta"},
                {"id": "B03", "audio": str(p3), "text": "回到稳态。", "lang": "zh", "speaker": "ta"},
            ]
            aud = rn.audit_episode_voice_consistency_v30(
                recs, {}, {"runtime_profile": {"episode_max_adj_jump_semitones": 4.5}}
            )
            self.assertFalse(aud["passed"])
            self.assertEqual(aud["severity"], "hard_fail")
            off = aud["tracks"]["ta:zh"].get("offending_beats") or []
            self.assertGreaterEqual(len(off), 1)
            self.assertEqual(off[0]["beat_id"], "B02")

    def test_unified_entry_single_speaker_delegates_with_auto_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            nar_p = Path(td) / "narration.json"
            nar_p.write_text(
                json.dumps({"beats": [{"id": "B01", "text": "你好世界。", "speaker": "default"}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            fake_res = {
                "duration": 2.5,
                "voice_engine": "3.0.0",
                "voice_consistency_v28": True,
                "generated": ["B01"],
                "reused": [],
                "voice_consistency_audit": {"passed": False, "severity": "soft_warn", "tracks": {}},
                "soft_accepted": True,
            }
            with mock.patch.object(rn, "synthesize", return_value=fake_res) as m_synth:
                out = rn.synthesize_episode_unified({
                    "studio_root": td,
                    "nar_p": str(nar_p),
                    "audio_out": str(Path(td) / "audio"),
                    "profile_path": str(Path(td) / "prof.yaml"),
                    "style_id": "explainer",
                    "force": True,
                })
            self.assertTrue(out["soft_accepted"])
            self.assertEqual(m_synth.call_args.kwargs["auto_repair_passes"], 2)
            self.assertTrue(m_synth.call_args.kwargs["rolling_continuation"])

    @unittest.skipIf(np is None, "numpy required")
    def test_unified_entry_multi_speaker_soft_warns_without_raising(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            nar_p = tp / "narration.json"
            nar_p.write_text(
                json.dumps({
                    "beats": [
                        {"id": "B01", "text": "主持甲提问。", "speaker": "host_a"},
                        {"id": "B02", "text": "主持乙回答。", "speaker": "host_b"},
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            wav_a = tp / "a.wav"
            wav_b = tp / "b.wav"
            _write_wav(wav_a, _make_harmonic(48000, [(140.0, 1.2)]), sr=48000)
            _write_wav(wav_b, _make_harmonic(48000, [(130.0, 1.2)]), sr=48000)

            def _fake_synth(s_root, sub_nar_p, out_dir, **kwargs):
                sub_beats = json.loads(Path(sub_nar_p).read_text(encoding="utf-8"))["beats"]
                spk = sub_beats[0]["speaker"]
                return {
                    "baseline": {"runtime_profile": {"enforce_voice_consistency_gate": True}},
                    "beats": [{**sub_beats[0], "audio": str(wav_a if spk == "host_a" else wav_b)}],
                }

            soft_aud = {
                "passed": False,
                "prompt_anchored": True,
                "severity": "soft_warn",
                "tracks": {
                    "host_b:zh": {
                        "passed": False,
                        "oob_units": 0,
                        "max_adj_jump_st": 5.56,
                        "p10_90_span_st": 3.9,
                        "max_intra_span_st": 6.0,
                        "caps": {"max_adj_jump_st": 5.5, "p10_90_span_st": 4.4, "max_intra_span_st": 6.8},
                    }
                },
            }
            fake_otc = {"wav_paths": [wav_a, wav_b], "telemetry": {"ok": True}}
            with mock.patch.object(rn, "synthesize", side_effect=_fake_synth), \
                 mock.patch.object(rn._otc, "equalize_episode_takes", return_value=fake_otc), \
                 mock.patch.object(rn._otc, "apply_shared_stage_acoustics", side_effect=lambda src, dst: _write_wav(Path(dst), _make_harmonic(48000, [(135.0, 2.4)]), sr=48000)), \
                 mock.patch.object(rn, "normalize", side_effect=lambda src, dst: Path(dst).write_bytes(Path(src).read_bytes())), \
                 mock.patch.object(rn, "audit_episode_voice_consistency_v30", return_value=soft_aud):
                res = rn.synthesize_episode_unified({
                    "primary_speaker": "host_b",
                    "speaker_profiles": {
                        "host_a": {"studio_root": td, "profile_path": str(tp / "a.yaml"), "style_id": "duet_dialogue"},
                        "host_b": {"studio_root": td, "profile_path": str(tp / "b.yaml"), "style_id": "duet_dialogue"},
                    },
                    "nar_p": str(nar_p),
                    "audio_out": str(tp / "audio_out"),
                    "profile_path": str(tp / "b.yaml"),
                    "force": False,
                })
            self.assertTrue(res.get("soft_accepted"))
            self.assertEqual(res.get("tone_consistency"), "soft_warn")
            self.assertEqual(res["voice_consistency_audit"]["severity"], "soft_warn")

    def test_split_zh_natural_sentences_coalesces_short_interior_and_trailing_exclamations(self) -> None:
        import re
        plain = "别急！咱们今天先聊餐桌上最常见却被骂了六百年的小道具，当年大家都怀疑到底靠什么？刀配手！后来才明白这里面的历史误会有多深。根儿就在这儿！"
        tts_s = "别急！咱们今天先聊餐桌上最常见却被骂了六百年的小道具，当年大家都怀疑到底靠什么？刀配手！后来才明白这里面的历史误会有多深。<根儿|GEN1 ER2>就在这儿！"
        pairs = rn.split_zh_natural_sentences(plain, tts_s)
        self.assertIsNotNone(pairs)
        assert pairs is not None
        self.assertGreaterEqual(len(pairs), 2)
        for ps, ts in pairs:
            cjk_n = len(re.findall(r"[\u4e00-\u9fff]", ps))
            self.assertGreaterEqual(cjk_n, 9, f"Short isolated fragment leaked: {ps!r}")
            ts_plain = re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", ts)
            self.assertEqual(re.sub(r"\s+", "", ts_plain), re.sub(r"\s+", "", ps))
        self.assertTrue(pairs[0][0].startswith("别急！"))
        self.assertIn("刀配手！", "".join(p for p, _ in pairs))
        self.assertTrue(pairs[-1][0].endswith("根儿就在这儿！"))
        self.assertNotEqual(pairs[-1][0], "根儿就在这儿！")

    @unittest.skipIf(np is None, "numpy required")
    def test_audit_skips_short_voiced_exclamation_fragments_for_adj_jump(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1, p2, p3, p4 = (Path(td) / f"b0{i}.wav" for i in range(1, 5))
            _write_wav(p1, _make_harmonic(24000, [(130.0, 2.5)]))
            # 0.65s voiced 200Hz exclamation + 0.30s silence -> voiced_duration_s < 1.20
            short_arr = np.concatenate([_make_harmonic(24000, [(200.0, 0.65)]), np.zeros(int(24000 * 0.30), dtype=np.float32)])
            _write_wav(p2, short_arr)
            _write_wav(p3, _make_harmonic(24000, [(132.0, 2.5)]))
            _write_wav(p4, _make_harmonic(24000, [(129.0, 2.5)]))
            recs_ok = [
                {"id": "B01", "audio": str(p1), "text": "稳定开场说明。", "lang": "zh", "speaker": "ta"},
                {"id": "B02", "audio": str(p2), "text": "刀配手！", "lang": "zh", "speaker": "ta"},
                {"id": "B03", "audio": str(p3), "text": "回到平稳叙述。", "lang": "zh", "speaker": "ta"},
                {"id": "B04", "audio": str(p4), "text": "平稳收尾语句。", "lang": "zh", "speaker": "ta"},
            ]
            aud_ok = rn.audit_episode_voice_consistency_v30(
                recs_ok, {}, {"runtime_profile": {"episode_max_adj_jump_semitones": 4.5}}
            )
            self.assertTrue(aud_ok["passed"], f"Short exclamation should be skipped: {aud_ok}")
            self.assertEqual(aud_ok["tracks"]["ta:zh"]["unit_count"], 3)

            # A sustained 2.5s jump to 185Hz must still hard_fail
            p_jump = Path(td) / "b_jump.wav"
            _write_wav(p_jump, _make_harmonic(24000, [(185.0, 2.5)]))
            recs_bad = [
                recs_ok[0],
                {"id": "B02", "audio": str(p_jump), "text": "持续拉高一整句的异常测试。", "lang": "zh", "speaker": "ta"},
                recs_ok[2],
            ]
            aud_bad = rn.audit_episode_voice_consistency_v30(
                recs_bad, {}, {"runtime_profile": {"episode_max_adj_jump_semitones": 4.5}}
            )
            self.assertFalse(aud_bad["passed"])
            self.assertEqual(aud_bad["severity"], "hard_fail")

    @unittest.skipIf(np is None, "numpy required")
    def test_unified_entry_multi_speaker_reuses_sub_sentence_audits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            nar_p = tp / "narration.json"
            nar_p.write_text(
                json.dumps({
                    "beats": [
                        {"id": "B01", "text": "主持甲提问。", "speaker": "host_a"},
                        {"id": "B02", "text": "主持乙回答。", "speaker": "host_b"},
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            wav_a = tp / "a.wav"
            wav_b = tp / "b.wav"
            _write_wav(wav_a, _make_harmonic(48000, [(140.0, 1.2)]), sr=48000)
            _write_wav(wav_b, _make_harmonic(48000, [(130.0, 1.2)]), sr=48000)

            def _fake_synth(s_root, sub_nar_p, out_dir, **kwargs):
                sub_beats = json.loads(Path(sub_nar_p).read_text(encoding="utf-8"))["beats"]
                spk = sub_beats[0]["speaker"]
                return {
                    "baseline": {"runtime_profile": {"enforce_voice_consistency_gate": True}},
                    "beats": [{**sub_beats[0], "audio": str(wav_a if spk == "host_a" else wav_b)}],
                    "voice_consistency_audit": {
                        "schema": "opl_voice_consistency_audit/v1",
                        "prompt_anchored": True,
                        "passed": True,
                        "severity": "pass",
                        "tracks": {
                            f"{spk}:zh": {
                                "passed": True,
                                "oob_units": 0,
                                "max_adj_jump_st": 1.3,
                                "p10_90_span_st": 1.4,
                                "max_intra_span_st": 3.2,
                                "caps": {"max_adj_jump_st": 5.0, "p10_90_span_st": 3.65, "max_intra_span_st": 5.65},
                            }
                        },
                    },
                }

            fake_otc = {"wav_paths": [wav_a, wav_b], "telemetry": {"ok": True}}
            with mock.patch.object(rn, "synthesize", side_effect=_fake_synth), \
                 mock.patch.object(rn._otc, "equalize_episode_takes", return_value=fake_otc), \
                 mock.patch.object(rn._otc, "apply_shared_stage_acoustics", side_effect=lambda src, dst: _write_wav(Path(dst), _make_harmonic(48000, [(135.0, 2.4)]), sr=48000)), \
                 mock.patch.object(rn, "normalize", side_effect=lambda src, dst: Path(dst).write_bytes(Path(src).read_bytes())), \
                 mock.patch.object(rn, "audit_episode_voice_consistency_v30") as m_reaudit:
                res = rn.synthesize_episode_unified({
                    "primary_speaker": "host_b",
                    "speaker_profiles": {
                        "host_a": {"studio_root": td, "profile_path": str(tp / "a.yaml"), "style_id": "duet_dialogue"},
                        "host_b": {"studio_root": td, "profile_path": str(tp / "b.yaml"), "style_id": "duet_dialogue"},
                    },
                    "nar_p": str(nar_p),
                    "audio_out": str(tp / "audio_out"),
                    "profile_path": str(tp / "b.yaml"),
                    "force": False,
                })
            m_reaudit.assert_not_called()
            self.assertTrue(res["voice_consistency_audit"]["passed"])
            self.assertIn("host_a:zh", res["voice_consistency_audit"]["tracks"])
            self.assertIn("host_b:zh", res["voice_consistency_audit"]["tracks"])


if __name__ == "__main__":
    unittest.main()
