#!/usr/bin/env python3
"""Unit tests for narration text/prosody guard, symmetric splice gaps, and expanded pronunciation audit."""

from __future__ import annotations

import array
import json
import math
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from narration_splice import (  # noqa: E402
    effective_gap_frames,
    join,
    leading_activity_frames,
    trailing_silence_frames,
)
from narration_text_guard import (  # noqa: E402
    audit_narration_acoustics,
    validate_narration_beats,
)
import audit_pronunciation  # noqa: E402


RATE = 24000


def _tone(seconds: float, freq: float = 240.0, amp: int = 8000) -> array.array:
    n = int(RATE * seconds)
    return array.array("h", [int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)])


def _silence(seconds: float) -> array.array:
    return array.array("h", [0] * int(RATE * seconds))


def _write_wav(path: Path, samples: array.array) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())


class NarrationTextGuardTests(unittest.TestCase):
    def test_blocks_double_punctuation_and_dangling_ordinal(self):
        beats = [
            {"id": "B01", "text": "反复发作就属常见尿感。。"},
            {"id": "B02", "text": "出现下面三个信号就别再拖了：第一。"},
        ]
        res = validate_narration_beats(beats, normalize=False)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("double_punctuation", codes)
        self.assertIn("dangling_ordinal_end", codes)

    def test_blocks_tts_text_mismatch_and_allows_rank_first(self):
        beats = [
            {"id": "B01", "text": "食补永远第一。", "tts_text": "食补永远第一。"},
            {"id": "B02", "text": "立刻打一二零。", "tts_text": "立刻打幺二零。"},
        ]
        res = validate_narration_beats(beats, normalize=False)
        codes = [e["code"] for e in res["errors"]]
        self.assertNotIn("dangling_ordinal_end", codes)
        self.assertEqual(codes, ["tts_text_mismatch"])

    def test_blocks_broken_mid_sentence_split(self):
        beats = [
            {"id": "B01", "text": "哪怕平时真是老肠易激。"},
            {"id": "B02", "text": "也要先排查红旗信号，或者尽快就医。"},
        ]
        res = validate_narration_beats(beats, normalize=False)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("broken_mid_sentence_split", codes)

    def test_blocks_unannotated_ascii_and_digits_when_normalize_false(self):
        beats_bad = [{"id": "B01", "text": "带上胸部CT去复查，指标超过35要关注。"}]
        res_bad = validate_narration_beats(beats_bad, normalize=False)
        self.assertEqual(res_bad["errors"][0]["code"], "unannotated_ascii_or_digit_no_norm")

        beats_ok = [
            {
                "id": "B01",
                "text": "带上胸部CT去复查，指标超过35要关注。",
                "tts_text": "带上胸部<CT|S IY1 T IY1>去复查，指标超过<35|SAN1 SHI2 WU3>要关注。",
            }
        ]
        res_ok = validate_narration_beats(beats_ok, normalize=False)
        self.assertEqual(res_ok["errors"], [])

    def test_pure_english_fixture_is_not_blocked_by_digit_rule(self):
        res = validate_narration_beats([{"id": "B01", "text": "Hello world test 123."}], normalize=False)
        self.assertEqual(res["errors"], [])

    def test_warns_on_overlong_clause_and_over_fragmentation(self):
        beats = [
            {"id": "B0" + str(i), "text": f"这是一个很短的第{i}段" if False else "简短片段一。"}
            for i in range(1, 9)
        ]
        beats[0]["text"] = "这是一个持续超过十天而且还伴随双相再烧反复发高热的急性鼻窦炎症状。"
        res = validate_narration_beats(beats, normalize=False)
        warn_codes = {w["code"] for w in res["warnings"]}
        self.assertIn("overlong_clause", warn_codes)
        self.assertIn("fragmented_short_beat", warn_codes)
        self.assertIn("over_fragmented_episode", warn_codes)

    def test_symmetric_splice_compensates_trailing_and_leading_silence_losslessly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t1 = root / "t1.wav"
            t2 = root / "t2.wav"
            s1 = _tone(0.8) + _silence(0.35)
            s2 = _silence(0.18) + _tone(0.8, freq=330.0)
            _write_wav(t1, s1)
            _write_wav(t2, s2)
            out = root / "joined.wav"
            reports = join([t1, t2], out, gap_ms=260, lead_ms=0, tail_ms=0)
            # Both trailing 0.35s and leading 0.18s exceed 0.26s, so inserted gap is 0
            # and EVERY source sample of both takes stays preserved.
            self.assertEqual(effective_gap_frames(round(0.26 * RATE), leading_activity_frames(s2, RATE), trailing_silence_frames(s1, RATE)), 0)
            self.assertEqual(reports[1]["effective_gap_before_frames"], 0)
            self.assertGreater(reports[0]["trailing_silence_seconds"], 0.30)
            self.assertGreater(reports[1]["audible_gap_before_seconds"], 0.48)

    def test_expanded_pronunciation_audit_catches_zai_and_jun(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            proj = ws / "productions/demo/01"
            (proj / "preproduction").mkdir(parents=True)
            (proj / "preproduction/narration.json").write_text(
                json.dumps({
                    "beats": [
                        {
                            "id": "B01",
                            "text": "非甾体抗炎药不能乱吃，盲吃还会筛出耐药菌。",
                        },
                        {
                            "id": "B02",
                            "text": "大肠埃希菌和幽门螺杆菌都要用铋剂规范方案。",
                            "tts_text": "大肠埃希<菌|JUN1>和幽门螺<杆菌|GAN3 JUN1>都要用<铋|BI4>剂规范方案。",
                        },
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (ws / "workbench.yaml").write_text(
                "series:\n  demo:\n    episodes:\n      ep01:\n        project: productions/demo/01\n",
                encoding="utf-8",
            )
            out_p = ws / "audit.json"
            subprocess.run(
                [sys.executable, str(ROOT / "audit_pronunciation.py"), "--workspace", str(ws), "--series", "demo", "--output", str(out_p)],
                check=True,
                capture_output=True,
                text=True,
            )
            report = json.loads(out_p.read_text(encoding="utf-8"))
            phrases = {t["phrase"] for t in report["targets"]}
            self.assertIn("非甾体", phrases)
            self.assertIn("耐药菌", phrases)
            self.assertIn("埃希菌", phrases)
            self.assertIn("幽门螺杆菌", phrases)
            self.assertIn("铋剂", phrases)
            self.assertIn("还", phrases)
            b02_targets = [t for t in report["targets"] if t["beat"] == "B02" and t["phrase"] in {"埃希菌", "幽门螺杆菌", "铋剂"}]
            self.assertEqual(len(b02_targets), 3)
            self.assertTrue(all(t["tts_control_present"] for t in b02_targets))
            b01_targets = [t for t in report["targets"] if t["beat"] == "B01"]
            self.assertEqual(report["summary"]["unannotated_targets"], len(b01_targets))

    def test_acoustic_audit_detects_tail_hallucination_and_rate_jump(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            audio_dir = proj / "audio/alignment"
            audio_dir.mkdir(parents=True)
            # Build 2 takes with long silence gap & rate jump
            s1 = _tone(1.2, freq=220) + _silence(0.5)
            s2 = _silence(0.2) + _tone(3.0, freq=260)
            t1 = proj / "audio/b1.wav"
            t2 = proj / "audio/b2.wav"
            _write_wav(t1, s1)
            _write_wav(t2, s2)
            full_wav = proj / "audio/narration-normalized.wav"
            join([t1, t2], full_wav, gap_ms=260, lead_ms=100, tail_ms=100)
            dur1 = len(s1) / RATE
            start2 = 0.1 + dur1
            dur2 = len(s2) / RATE
            rec_p = proj / "audio/narration_beats.json"
            rec_p.write_text(json.dumps({
                "audio": str(full_wav),
                "beats": [
                    {"id": "B01", "text": "第一段十个字差不多吧对不对啊", "start": 0.1, "end": 0.1 + dur1},
                    {"id": "B02", "text": "第二段只有八个字", "start": start2, "end": start2 + dur2},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            (audio_dir / "alignment.json").write_text(json.dumps({
                "beats": [{
                    "id": "B01",
                    "segments": [{"words": [
                        {"word": "测试", "start": 0.1, "end": 0.5},
                        {"word": "幻觉", "start": 1.4, "end": 1.6},
                    ]}],
                }]
            }, ensure_ascii=False), encoding="utf-8")
            rep = audit_narration_acoustics(rec_p)
            codes = {f["code"] for f in rep["flags"]}
            self.assertIn("tail_hallucination_gap", codes)
            self.assertIn("inter_beat_pause_outlier", codes)

    def test_blocks_bad_modifier_comma_wrong_pinyin_tone_and_extreme_clause(self):
        beats_bad = [
            {
                "id": "B01",
                "text": "那医院开的，盆底生物反馈神器？记住这句超长而且二十多字完全没有停顿的无标点长句测试一下吧。",
                "tts_text": "那医院开的，盆底生物反馈神器？记住这句超长而且二十多字完全没有停顿的无标点长句测试一下吧。",
            },
            {
                "id": "B02",
                "text": "平时抽血复查也要看骨盆结果。",
                "tts_text": "平时抽<血|XUE3>复查也要看<骨盆|GU1 PEN2>结果。",
            },
        ]
        res = validate_narration_beats(beats_bad, normalize=False)
        codes = {e["code"] for e in res["errors"]}
        self.assertIn("bad_modifier_comma", codes)
        self.assertIn("extreme_overlong_clause", codes)
        self.assertIn("wrong_pinyin_tone", codes)

        beats_ok = [
            {"id": "B01", "text": "答案是肯定的，因为病毒每年都在变。"},
            {"id": "B02", "text": "正发高烧或慢病急性发作的，等退烧稳定后再补种。"},
            {"id": "B03", "text": "黄绿痰多是病毒性的，不必急着吃抗菌药。"},
            {
                "id": "B04",
                "text": "平时抽血复查，也要看骨盆结果。",
                "tts_text": "平时<抽血|CHOU1 XUE4>复查，也要看<骨盆|GU3 PEN2>结果。",
            },
        ]
        res_ok = validate_narration_beats(beats_ok, normalize=False)
        self.assertEqual(res_ok["errors"], [])

    def test_acoustic_audit_detects_pitch_spike_and_beat_pitch_jump(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            s1 = _tone(1.2, freq=185.0)
            s2 = _tone(1.2, freq=340.0)
            t1 = proj / "audio/b1.wav"
            t2 = proj / "audio/b2.wav"
            _write_wav(t1, s1)
            _write_wav(t2, s2)
            full_wav = proj / "audio/narration-normalized.wav"
            join([t1, t2], full_wav, gap_ms=260, lead_ms=100, tail_ms=100)
            dur1 = len(s1) / RATE
            start2 = 0.1 + dur1 + 0.26
            rec_p = proj / "audio/narration_beats.json"
            rec_p.write_text(json.dumps({
                "audio": str(full_wav),
                "beats": [
                    {"id": "B01", "text": "第一句声音平稳。", "start": 0.1, "end": 0.1 + dur1},
                    {"id": "B02", "text": "第二句突然尖飙。", "start": start2, "end": start2 + 1.2},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            rep = audit_narration_acoustics(rec_p)
            codes = {f["code"] for f in rep["flags"]}
            self.assertIn("pitch_spike_outlier", codes)
            self.assertIn("beat_pitch_jump_outlier", codes)
            self.assertGreater(rep["summary"]["f0_p98_max_hz"], 310.0)
            self.assertGreater(rep["summary"]["f0_med_span_hz"], 100.0)

    def test_f0_guard_scoring_and_prompt_text_isolation(self):
        import voxcpm_worker as vw
        import numpy as np

        t = np.arange(24000) / 24000.0
        good = vw.measure_waveform_f0((0.2 * np.sin(2 * np.pi * 190.0 * t)).astype(np.float32), 24000)
        high = vw.measure_waveform_f0((0.2 * np.sin(2 * np.pi * 340.0 * t)).astype(np.float32), 24000)
        limits = vw.resolve_f0_guard_limits(182.0, {})
        self.assertEqual(vw.score_f0_guard(good, 186.0, limits)[0], 0.0)
        penalty, reasons = vw.score_f0_guard(high, 186.0, limits)
        self.assertGreater(penalty, 100.0)
        self.assertTrue(reasons)
        self.assertEqual(vw.build_target_text("正文", "cheerful", ""), "(cheerful)正文")
        self.assertEqual(vw.build_target_text("正文", "cheerful", "参考全文。"), "正文")

    def test_level_beat_and_protected_chinese_terms_in_timelines(self):
        import audio_baseline as ab
        from build_episode_timelines import split_units, wrap_caption

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "quiet.wav"
            dst = Path(tmp) / "leveled.wav"
            _write_wav(src, _tone(0.8, freq=200.0, amp=1600))
            info = ab.level_beat(src, dst, target_lufs=-16.0)
            self.assertTrue(info["leveled"])
            with wave.open(str(dst), "rb") as w:
                self.assertEqual(w.getnframes(), int(RATE * 0.8))

        wrapped = wrap_caption("回家每天坚持自主盆底肌训练才是真正省钱管用的一线主力")
        self.assertIn("\n", wrapped)
        self.assertFalse(wrapped.splitlines()[0].endswith("才"))
        wrapped2 = wrap_caption("怀孕时身体分泌松弛素让骨盆韧带微微变软为分娩开路")
        self.assertIn("骨盆韧带", wrapped2)

    def test_pronunciation_audit_flags_conflicting_xue3_and_missing_gu3pen2(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            proj = ws / "productions/demo/01"
            (proj / "preproduction").mkdir(parents=True)
            (proj / "preproduction/narration.json").write_text(
                json.dumps({
                    "beats": [{
                        "id": "B01",
                        "text": "抽血查清再看骨盆恢复。",
                        "tts_text": "抽<血|XUE3>查清再看骨盆恢复。",
                    }]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (ws / "workbench.yaml").write_text(
                "series:\n  demo:\n    episodes:\n      ep01:\n        project: productions/demo/01\n",
                encoding="utf-8",
            )
            out_p = ws / "audit.json"
            subprocess.run(
                [sys.executable, str(ROOT / "audit_pronunciation.py"), "--workspace", str(ws), "--series", "demo", "--output", str(out_p)],
                check=True,
                capture_output=True,
                text=True,
            )
            rep = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertTrue(any(d["code"] == "conflicting_pinyin_annotation" for d in rep["diagnostics"]))
            self.assertTrue(any(t["phrase"] == "骨盆" for t in rep["targets"]))

    def test_blocks_multi_specialty_wrong_tones_and_audits_new_clinical_terms(self):
        bad_beats = [
            {
                "id": "B01",
                "text": "做冠脉造影前练习屏气，预防术后粘连并把菠菜焯水。",
                "tts_text": "做<冠脉|GUAN4 MAI4>造影前练习<屏气|PING2 QI4>，预防术后<粘连|NIAN2 LIAN2>并把菠菜<焯水|ZHUO2 SHUI3>。",
            }
        ]
        res_bad = validate_narration_beats(bad_beats, normalize=False)
        wrong_tones = [e for e in res_bad["errors"] if e["code"] == "wrong_pinyin_tone"]
        self.assertEqual(len(wrong_tones), 4)

        ok_beats = [
            {
                "id": "B01",
                "text": "看着屏幕做冠脉造影前练习屏气，预防术后粘连并把菠菜焯水。",
                "tts_text": "看着<屏幕|PING2 MU4>做<冠脉|GUAN1 MAI4>造影前练习<屏气|BING3 QI4>，预防术后<粘连|ZHAN1 LIAN2>并把菠菜<焯水|CHAO1 SHUI3>。",
            }
        ]
        res_ok = validate_narration_beats(ok_beats, normalize=False)
        self.assertEqual(res_ok["errors"], [])

        for phrase in ("冠脉", "肺栓塞", "屏气", "踝泵", "腘窝", "尿潴留", "枸橼酸", "椎间盘", "蛛网膜", "腔隙", "转氨酶"):
            self.assertIn(phrase, audit_pronunciation.RISK_PATTERNS)
            self.assertIn(phrase, audit_pronunciation.TARGET_CHAR)


if __name__ == "__main__":
    unittest.main()
