#!/usr/bin/env python3
"""Unit tests for narration text/prosody guard, symmetric splice gaps, and expanded pronunciation audit."""

from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import array
import json
import math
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
                "text": "指标超过35要关注，配药5mg即可。",
                "tts_text": "指标超过<35|SAN1 SHI2 WU3>要关注，配药<5mg|WU3 HAO2 KE4>即可。",
            }
        ]
        res_ok = validate_narration_beats(beats_ok, normalize=False)
        self.assertEqual(res_ok["errors"], [])

    def test_blocks_legacy_cmu_phoneme_annotations(self):
        zh_cmu = [
            {
                "id": "B01",
                "text": "带上胸部CT去复查。",
                "tts_text": "带上胸部<CT|S IY1 T IY1>去复查。",
            }
        ]
        res_zh = validate_narration_beats(zh_cmu, normalize=False, language="zh")
        self.assertIn("non_pinyin_phoneme_annotation", {e["code"] for e in res_zh["errors"]})

        en_cmu = [
            {
                "id": "B01",
                "text": "Please check your CT scan soon.",
                "tts_text": "Please check your <CT|S IY1 T IY1> scan soon.",
            }
        ]
        res_en = validate_narration_beats(en_cmu, normalize=False, language="en")
        self.assertIn("non_pinyin_phoneme_annotation", {e["code"] for e in res_en["errors"]})

        valid_pinyin = [
            {
                "id": "B01",
                "text": "一杯热茶，配5mg绿叶粉。",
                "tts_text": "一杯热<茶|CHA2>，配<5mg|WU3 HAO2 KE4><绿|LV4>叶粉。",
            }
        ]
        res_ok = validate_narration_beats(valid_pinyin, normalize=False, language="zh")
        self.assertEqual(res_ok["errors"], [])

    def test_brand_honorific_whitespace_tolerance(self):
        import os
        import brand_rules

        old = _v4_cfg_get('brand_rules_json', None)
        try:
            os.environ["OPL_BRAND_RULES_JSON"] = json.dumps({"brand_terms": ["Dr.测试Pro"]}, ensure_ascii=False)
            brand_rules._cached_rules.cache_clear()
            for txt in ("大家好，我是Dr.测试Pro。", "大家好，我是Dr. 测试 Pro。", "大家好，我是Dr.测试 Pro。"):
                res = validate_narration_beats([{"id": "B01", "text": txt}], normalize=False, language="zh")
                codes = {e["code"] for e in res["errors"]}
                self.assertNotIn("unannotated_ascii_or_digit_no_norm", codes, msg=f"unexpected error for {txt}: {res['errors']}")
        finally:
            if old is None:
                os.environ.pop("OPL_BRAND_RULES_JSON", None)
            else:
                os.environ["OPL_BRAND_RULES_JSON"] = old
            brand_rules._cached_rules.cache_clear()

    def test_pure_english_fixture_is_not_blocked_by_digit_rule(self):
        res = validate_narration_beats([{"id": "B01", "text": "Hello world test 123."}], normalize=False)
        self.assertEqual(res["errors"], [])

    def test_warns_on_overlong_clause_and_over_fragmentation(self):
        beats = [
            {"id": "B0" + str(i), "text": f"这是一个很短的第{i}段" if False else "简短片段一。"}
            for i in range(1, 9)
        ]
        beats[0]["text"] = "这是一个持续超过十天而且还伴随双相再烧反复发高热并明显头痛乏力的急性鼻窦炎症状。"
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
            _v4_run_cmd(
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
                "text": "那医院开的，盆底生物反馈神器？记住这句超长而且整整四十多字完全没有任何自然停顿也没有标点符号切分的超长测试句用来验证硬阻断。",
                "tts_text": "那医院开的，盆底生物反馈神器？记住这句超长而且整整四十多字完全没有任何自然停顿也没有标点符号切分的超长测试句用来验证硬阻断。",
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
        import tts_worker as vw
        import numpy as np

        t = np.arange(24000) / 24000.0
        good = vw.measure_waveform_f0((0.2 * np.sin(2 * np.pi * 190.0 * t)).astype(np.float32), 24000)
        high = vw.measure_waveform_f0((0.2 * np.sin(2 * np.pi * 340.0 * t)).astype(np.float32), 24000)
        limits = vw.resolve_f0_guard_limits(182.0, {})
        self.assertEqual(vw.score_f0_guard(good, 186.0, limits)[0], 0.0)
        penalty, reasons = vw.score_f0_guard(high, 186.0, limits)
        self.assertGreater(penalty, 100.0)
        self.assertTrue(reasons)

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
            _v4_run_cmd(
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

    def test_chinese_prosody_lexicon_blocks_and_heals_word_splits_and_polyphones(self):
        import chinese_prosody_lexicon as cpl
        import zero_split_guard as zsg

        # 1. Zero false positives on cross-clause bigrams (`铜唱片，刻满`, `惊动山灵/动土之前`)
        self.assertEqual(cpl.detect_mid_word_punctuation_splits("那张镀金铜唱片，刻满了地球生命的声音。"), [])
        self.assertEqual(cpl.detect_cross_cue_word_splits(["惊动山灵", "动土之前先献祭"]), [])

        # 2. Hard-blocks mid-word commas, cross-cue word splits, and wrong humanities polyphone tones
        bad_doc = {
            "language": "zh",
            "beats": [
                {
                    "id": "B01",
                    "text": "工匠修建自，己的石屋，并在龟兹石窟留下拓片与契约。",
                    "tts_text": "工匠修建自，己的石屋，并在龟兹石窟留下<拓片|TUO4 PIAN4>与契约。",
                    "cues": ["十九世纪欧洲精英发", "明出冲水公", "厕并普及全城"],
                }
            ],
        }
        bad_res = validate_narration_beats(bad_doc["beats"], normalize=False)
        err_codes = {e["code"] for e in bad_res["errors"]}
        warn_codes = {w["code"] for w in bad_res["warnings"]}
        self.assertIn("mid_word_comma_split", err_codes)
        self.assertIn("cross_cue_word_split", err_codes)
        self.assertIn("wrong_pinyin_tone", err_codes)
        self.assertIn("unannotated_high_risk_polyphone", warn_codes)

        # 3. `polish_narration_doc` heals mid-word commas, repairs cue splits, and injects Tier-1 `<词|PINYIN>`
        raw_draft = {
            "language": "zh",
            "beats": [
                {
                    "id": "B01",
                    "text": "工匠修建自，己的石屋，并在龟兹石窟留下拓片与契约。",
                    "cues": ["工匠修建自己的石屋", "并在龟兹石窟留下拓", "片与契约"],
                }
            ],
        }
        polished, stats = cpl.polish_narration_doc(raw_draft)
        self.assertGreaterEqual(stats["healed_text_units"], 1)
        self.assertGreaterEqual(stats["healed_cue_lists"], 1)
        self.assertEqual(stats["polyphones_injected"], 3)
        b01 = polished["beats"][0]
        self.assertNotIn("自，己", b01["text"])
        self.assertIn("<龟兹|QIU1 CI2>", b01["tts_text"])
        self.assertIn("<拓片|TA4 PIAN4>", b01["tts_text"])
        self.assertIn("<契约|QI4 YUE1>", b01["tts_text"])
        clean_res = validate_narration_beats(polished["beats"], normalize=False)
        self.assertEqual(clean_res["errors"], [])
        self.assertEqual(
            [w for w in clean_res["warnings"] if w["code"] == "unannotated_high_risk_polyphone"], []
        )

        # 4. `zero_split_guard` Layer-4 lexical guard blocks general Chinese word splits in SRT without manual terms
        split_srt = (
            "1\n00:00:00,000 --> 00:00:03,000\n十九世纪欧洲精英发\n\n"
            "2\n00:00:03,000 --> 00:00:06,000\n明出冲水公厕\n"
        )
        zs_bad = zsg.audit_srt_zero_split(split_srt, protected_terms=[])
        self.assertFalse(zs_bad["ok"])
        self.assertTrue(any(v["term"] == "发明" for v in zs_bad["split_violations"]))

    def test_4d_acoustic_continuity_guard_and_target_language_anchor_preservation(self):
        import tts_worker as vw
        import render_narration as rn

        # Smart language matching preserves English anchor on `en` while clearing CJK prompt on `en`
        self.assertTrue(
            rn.prompt_matches_language("Across human history, words travel.", "en", "en")
        )
        self.assertFalse(
            rn.prompt_matches_language("我们真正需要关注的是检查报告。", "en", "zh")
        )
        self.assertFalse(
            rn.prompt_matches_language("Across human history, words travel.", "fr", "en")
        )

        # 3. Adjacent pitch & spectral-tilt continuity guard rejects consecutive sentence swings
        limits = vw.resolve_f0_guard_limits(115.0, {"f0_min_median_hz": 85.0, "f0_max_median_hz": 158.0})
        prev_s = {"f0_med": 103.0, "f0_p98": 135.0, "spectral_tilt_db": -15.0, "timbre_vec": [0.25] * 16}
        jump_s = {"f0_med": 127.0, "f0_p98": 162.0, "spectral_tilt_db": -21.5, "timbre_vec": [0.25] * 16}
        # Both 103 Hz (-1.91st) and 127 Hz (+1.72st) sit within ±2.4st of 115 Hz global anchor,
        # yet jump 3.63st and 6.5dB tilt across consecutive sentences!
        pen_no_prev, _ = vw.score_f0_guard(jump_s, 115.0, limits)
        self.assertEqual(pen_no_prev, 0.0)
        pen_adj, reasons_adj = vw.score_f0_guard(jump_s, 115.0, limits, prev_stats=prev_s)
        self.assertGreater(pen_adj, 40.0)
        self.assertTrue(any("adj_jump=" in r for r in reasons_adj))
        self.assertTrue(any("adj_tilt=" in r for r in reasons_adj))


    def test_xhs_rule195_blocks_manipulation_iv_drips_and_hazard_check_endorsement(self):
        from narration_text_guard import audit_delivery_compliance, audit_platform_compliance_text

        copy_errs = audit_platform_compliance_text(
            "更危险的是，在头晕原因未查明前做高速暴力旋颈推拿（High-velocity neck manipulation），可能引发椎动脉夹层！",
            surface="publish/小红书文案.txt",
        )
        self.assertTrue(any(e["code"] == "xhs_high_risk_manipulation_phrasing" for e in copy_errs))

        bad_beats = [
            {
                "id": "B04",
                "text": "Trap one is forceful high-velocity neck manipulation.",
                "cues_spec": [
                    {
                        "text": "第一条红线是严禁暴力扳脖子！把脖子掰得咔哒响可能撕裂血管内膜",
                        "subtext": "Trap 1: Never allow forceful neck cracking!",
                    }
                ],
            },
            {
                "id": "B06",
                "text": "Trap two is seasonal vessel-flushing IV drips.",
                "cues_spec": [
                    {
                        "text": "第二个坑是换季排队输活血通血管针",
                        "subtext": "Trap 2: Seasonal vessel-flushing IV drips",
                    }
                ],
            },
        ]
        beat_rep = validate_narration_beats(bad_beats, normalize=False, language="en")
        beat_codes = {e["code"] for e in beat_rep["errors"]}
        self.assertIn("xhs_high_risk_manipulation_phrasing", beat_codes)
        self.assertIn("xhs_street_iv_infusion_claim", beat_codes)

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "project"
            pub = Path(tmp) / "publish"
            (proj / "src").mkdir(parents=True)
            (proj / "preproduction").mkdir(parents=True)
            pub.mkdir(parents=True)
            (proj / "src/episodeshots.ts").write_text(
                'drawFittedStageHeading(c, "Iv Hydration Thiamine Bag", { dark: true });\n'
                'const focus = drawSplitWorldTornCompare(c, { cx: 640, cy: 304, w: 750, h: 318, '
                'leftAsset: "cervical_vertebral_artery_dissection_warning_papercut_v1", '
                "rightAsset: \"iv_hydration_thiamine_bag_papercut_v1\", leftMode: 'warn', rightMode: 'check' });\n",
                encoding="utf-8",
            )
            (proj / "asset_manifest.json").write_text(
                json.dumps({"assets": [{"asset_id": "iv_hydration_thiamine_bag_papercut_v1"}]}),
                encoding="utf-8",
            )
            deliv_bad = audit_delivery_compliance(publish_dir=pub, project_dir=proj)
            self.assertFalse(deliv_bad["ok"])
            deliv_codes = {v["code"] for v in deliv_bad["violations"]}
            self.assertIn("xhs_stage_iv_or_injection_visual", deliv_codes)
            self.assertIn("xhs_split_compare_endorsement_on_hazard", deliv_codes)

        clean_beats = [
            {
                "id": "B01",
                "text": "Eight out of ten dizzy patients blame cervical spondylosis or poor brain blood flow, and many rush for blind neck massage before checking their inner ears.",
                "cues_spec": [
                    {
                        "text": "十个头晕的人里有八个误以为是颈椎退变或所谓脑供血不足",
                        "subtext": "Eight out of ten dizzy patients blame cervical spondylosis or poor brain blood flow,",
                    },
                    {
                        "text": "拍片见颈椎生理曲度变直，没查内耳就急着去做颈部按压复位",
                        "subtext": "and many rush for blind neck massage before checking their inner ears.",
                    },
                ],
            },
            {
                "id": "B06",
                "text": "Trap two is routine seasonal preventive infusions. Clinical guidelines confirm routine fluid drips cannot clear plaques or prevent stroke.",
                "cues_spec": [
                    {
                        "text": "第二个误区是换季盲目挂预防性点滴，临床指南早已明确提醒",
                        "subtext": "Trap two is routine seasonal preventive infusions. Clinical guidelines confirm",
                    },
                    {
                        "text": "常规挂水既清不掉斑块也防不了卒中",
                        "subtext": "routine fluid drips cannot clear plaques or prevent stroke.",
                    },
                ],
            },
        ]
        clean_rep = validate_narration_beats(clean_beats, normalize=False, language="en")
        self.assertEqual(clean_rep["errors"], [])

    def test_declarative_brand_rules_pronunciation_and_forbidden_aliases(self):
        import os
        import brand_rules as br
        import chinese_prosody_lexicon as cpl
        import one_take_continuity as otc
        import render_narration as rn
        import numpy as np

        sample_rules = {
            "brand_terms": ["Dr.星Pro", "Dr.星"],
            "forbidden_aliases": [
                {"pattern": "星医生", "canonical": "Dr.星", "code": "forbidden_brand_alias"}
            ],
            "tts_pronunciations": [
                {"pattern": r"(?i)(?<![A-Za-z])Dr\.?\s*星\s*Pro(?![A-Za-z])", "replacement": "Dr.星Pro"},
                {"pattern": r"(?i)(?<![A-Za-z])Dr\.?\s*星", "replacement": "Dr.星"},
            ],
            "vocative_head_patterns": [
                r"(?i)^(?P<prefix>[诶哎喂嗨噢哦呀嗯哈嘿，,、\s]{0,6}|(?:大家好[，,、\s]*)?(?:我是|欢迎来到|今天|但|这里是)\s*)(?:Dr\.?|Doctor)\s*星(?:\s*Pro)?"
            ],
        }
        prev_env = _v4_cfg_get('brand_rules_json', None)
        os.environ["OPL_BRAND_RULES_JSON"] = json.dumps(sample_rules, ensure_ascii=False)
        br._cached_rules.cache_clear()
        try:
            ok_beats = [
                {
                    "id": "B01",
                    "text": "今天特邀Dr.星和田野中的人类学家一起联合会诊。",
                    "cues": ["今天特邀Dr.星", "和田野中的人类学家一起联合会诊"],
                }
            ]
            rep_ok = validate_narration_beats(ok_beats, normalize=False)
            self.assertEqual(rep_ok["errors"], [])

            self.assertEqual(
                rn.prepare_model_text("今天特邀Dr.星和Dr.星Pro、田野中的人类学家一起<会诊|HUI4 ZHEN3>。", "breeze_tts_2", lang="zh"),
                "今天特邀Dr.星和Dr.星Pro、田野中的人类学家一起会诊。",
            )

            t1 = np.sin(2 * np.pi * 180.0 * (np.arange(int(0.35 * 24000)) / 24000.0)).astype(np.float32) * 0.25
            gap = np.zeros(int(0.14 * 24000), dtype=np.float32)
            t2 = np.sin(2 * np.pi * 210.0 * (np.arange(int(0.22 * 24000)) / 24000.0)).astype(np.float32) * 0.25
            post_comma = np.zeros(int(0.22 * 24000), dtype=np.float32)
            body = np.sin(2 * np.pi * 165.0 * (np.arange(int(0.80 * 24000)) / 24000.0)).astype(np.float32) * 0.25
            synth_wav = np.concatenate([t1, gap, t2, post_comma, body])
            coalesced, did_fix = otc.coalesce_vocative_honorific_pause(
                synth_wav, 24000, "Dr.星，每到阴冷潮湿的秋冬，法国就会整村整镇地爆发一种怪症。"
            )
            self.assertTrue(did_fix["coalesced"])
            self.assertLess(len(coalesced), len(synth_wav) - int(0.08 * 24000))

            bad_split = cpl.detect_cross_cue_word_splits(["今天特邀Dr.", "星一起来拆解"])
            self.assertTrue(any("Dr.星" in v["word"] for v in bad_split))
            bad_ta_split = cpl.detect_cross_cue_word_splits(["跟着田野中的", "人类学家看田野"])
            self.assertTrue(any("田野中的人类学家" in v["word"] for v in bad_ta_split))
            healed_co06 = cpl.heal_zh_spoken_text(
                "Dr.星，每到阴冷潮湿的秋冬，法国和莱茵河谷就会整，村整镇地爆发一种怪症！很多人还信奉“眼不见为净，开水煮煮就杀菌了”。"
            )
            self.assertIn("整村整镇地爆发一种怪症", healed_co06)
            self.assertIn("“眼不见为净，开水煮煮就杀菌了”", healed_co06)
            healed_parallel = cpl.heal_zh_spoken_text("当年有敷草药膏的，有泡温泉水的，偏偏全，是无用功。")
            self.assertIn("有敷草药膏的，有泡温泉水的", healed_parallel)
            self.assertIn("偏偏全是无用功", healed_parallel)

            typo_rep = validate_narration_beats(
                [{"id": "B01", "text": "这份调查问卷的份量极重，直接刷新了抗震设计阀值。"}],
                normalize=False,
            )
            self.assertTrue(any(e["code"] == "common_typo_detected" for e in typo_rep["errors"]))
            polished_typo, t_stats = cpl.polish_narration_doc(
                {"language": "zh", "beats": [{"id": "B01", "text": "这份调查问卷的份量极重，刷新了抗震阀值。"}]}
            )
            self.assertEqual(t_stats["typos_fixed"], 2)
            self.assertIn("分量", polished_typo["beats"][0]["text"])
            self.assertIn("阈值", polished_typo["beats"][0]["text"])

            bad_alias = validate_narration_beats(
                [{"id": "B01", "text": "大家好我是星医生，今天聊聊血铅。"}],
                normalize=False,
            )
            self.assertTrue(any(e["code"] == "forbidden_brand_alias" for e in bad_alias["errors"]))
        finally:
            if prev_env is None:
                os.environ.pop("OPL_BRAND_RULES_JSON", None)
            else:
                os.environ["OPL_BRAND_RULES_JSON"] = prev_env
            br._cached_rules.cache_clear()

    def test_mid_phrase_comma_healing_no_artificial_split_and_rolling_continuation(self):
        import chinese_prosody_lexicon as cpl
        import render_narration as rn
        import tts_worker as vw
        import numpy as np
        import tempfile

        # 1. Exact 06_caffeine + historical bad mid-phrase commas are detected & healed
        caffeine_doc = {
            "language": "zh",
            "beats": [
                {"id": "B01", "text": "只是下午三四点点，杯鲜奶茶或柠檬绿茶，为啥半夜脑子像放电影？"},
                {"id": "B02", "text": "半夜十一点血里，还剩一百毫克在蹦迪，深睡波直接被砍掉三成。"},
                {"id": "B04", "text": "睡前九十分钟洗，四十度温水澡或泡脚，出浴散热带动核心，体温微降触发睡意。"},
                {"id": "B05", "text": "舞阳贾湖挖开，一座距今九千年的遗址，短短三分钟就能，直接改写认知，不用，一颗铁钉。"},
            ],
        }
        polished, stats = cpl.polish_narration_doc(caffeine_doc)
        self.assertEqual(stats["healed_text_units"], 4)
        self.assertIn("点杯鲜奶茶", polished["beats"][0]["text"])
        self.assertIn("血里还剩一百毫克", polished["beats"][1]["text"])
        self.assertIn("洗四十度温水澡", polished["beats"][2]["text"])
        self.assertIn("带动核心体温微降", polished["beats"][2]["text"])
        self.assertIn("挖开一座", polished["beats"][3]["text"])
        self.assertIn("就能直接改写", polished["beats"][3]["text"])
        self.assertIn("不用一颗铁钉", polished["beats"][3]["text"])

        # 2. Genuine natural discourse pauses MUST remain untouched (zero false positives)
        natural_samples = [
            "全留给自己吃，只把剔干净的骨头留给别人。",
            "局长将玛丽释放，条件是她发誓不再进厨房。",
            "把世界政区图扫一眼，你会立刻发现笔直边界。",
            "他拿小孩的名字去买，把国库亏得底朝天。",
            "从人类学坐标看，每一次信息载体换代都如此。",
            "蒸汽邮轮爆发，每天成千上万人渡海。",
            "把番茄熬进酱里，加糖加醋定型。",
            "从数字三，一直到动词变位。",
            "生成的铝托贝莫来石，像交叉生长的微晶。",
            "白色钢铁巨翼，飞回太平洋西岸。",
            "在两米高的铁桅杆上，吊起两米多宽的风球。",
            "且指标平稳后，以后每半年到一年复查。",
        ]
        for s in natural_samples:
            self.assertEqual(cpl.detect_mid_word_punctuation_splits(s), [], f"false positive on: {s}")
            self.assertEqual(cpl.heal_zh_spoken_text(s), s)

        # 3. 29-char natural clause is NOT chopped with artificial commas and passes guard cleanly (0 err, 0 warn)
        long_clause = "把下午两点后喝进肚子里的那杯浓茶底鲜奶茶彻底换成温白水。"
        self.assertEqual(cpl.heal_zh_spoken_text(long_clause), long_clause)
        g_res = validate_narration_beats([{"id": "B01", "text": long_clause}], normalize=False)
        self.assertEqual(g_res["errors"], [])
        self.assertEqual(g_res["warnings"], [])

        # 4. Natural sentence splitter splits strictly on `。！？`, never commas or inside quotes
        sents = rn.split_zh_natural_sentences(
            "他笑着说“别急！先听我说完。”接着把咖啡杯放回桌上，再翻开第二周睡眠日记看一眼。",
            "他笑着说“别急！先听我说完。”接着把<咖啡|KA1 FEI1>杯放回桌上，再翻开第二周睡眠日记看一眼。",
            min_total_cjk=20,
        )
        self.assertIsNotNone(sents)
        self.assertEqual(len(sents), 2)
        self.assertIn("“别急！先听我说完。”", sents[0][0])
        self.assertIn("<咖啡|KA1 FEI1>", sents[1][1])

        # 5. Breeze TTS 2 batch synthesis entry point exists (no rolling VoxCPM continuation)
        self.assertTrue(callable(vw.synthesize_job_with_backend))

    def test_function_word_and_adverb_comma_guard_round2(self):
        import chinese_prosody_lexicon as cpl

        must_heal = [
            ("百万玛雅人全，靠溶洞坍塌。", "百万玛雅人全靠溶洞坍塌。"),
            ("墨卡托地图都，不得不偷偷调整。", "墨卡托地图都不得不偷偷调整。"),
            ("为什么都，要发明游戏。", "为什么都要发明游戏。"),
            ("库斯托起初都不，信她。", "库斯托起初都不信她。"),
            ("那场没，赌完的金币。", "那场没赌完的金币。"),
            ("那里曾，打过激烈海战。", "那里曾打过激烈海战。"),
            ("间距也按，完全相同倍数。", "间距也按完全相同倍数。"),
            ("被地摊书按，广岛报道篡改。", "被地摊书按广岛报道篡改。"),
            ("所以甲其实已经，把四分之三攥住。", "所以甲其实已经把四分之三攥住。"),
            ("巴比伦人连续，几百年攒下泥板。", "巴比伦人连续几百年攒下泥板。"),
            ("修一道永远，不许越界的墙。", "修一道永远不许越界的墙。"),
            ("阿提拉恰恰，在迎娶新娘。", "阿提拉恰恰在迎娶新娘。"),
            ("头顶五百米轻轻，呼吸摆动。", "头顶五百米轻轻呼吸摆动。"),
            ("疫苗全，都是预防性疫苗。", "疫苗全都是预防性疫苗。"),
            ("每个人几乎，都有二十颗痣。", "每个人几乎都有二十颗痣。"),
        ]
        for broken, expected in must_heal:
            self.assertTrue(
                cpl.detect_mid_word_punctuation_splits(broken),
                f"expected hit on: {broken}",
            )
            self.assertEqual(cpl.heal_zh_spoken_text(broken), expected)

        must_keep = [
            "回到日常，慢慢调整作息。",
            "世事无常，早点准备方案。",
            "不久便在风浪中沉没，迅速被埋住。",
            "黎把地往下按，史称绝地天通。",
            "先抓紧车把，再慢慢刹车。",
            "湿疹遵医嘱短涂安全，别乱用偏方。",
            "帝国首都，尼尼微出土了泥板。",
            "出现多频繁，以及有没有药物。",
            "跑道起降时刻已经，饱和未来。",
            "显著升高仍持续，也要尽快联系医疗人员。",
            "红底须药师指导且肾功能不全，促排酸药不合适。",
        ]
        for s in must_keep:
            self.assertEqual(
                cpl.detect_mid_word_punctuation_splits(s),
                [],
                f"false positive on: {s}",
            )
            self.assertEqual(cpl.heal_zh_spoken_text(s), s)

    def test_duplicate_stutter_and_silent_drop_guard(self):
        import chinese_prosody_lexicon as cpl

        bad = [
            {"id": "B01", "text": "健康人全身全身正电子断层扫描。"},
            {"id": "B02", "text": "抽血查甲胎蛋白甲胎蛋白。"},
            {"id": "B03", "text": "不用吃所谓所谓护瓣丸。"},
            {"id": "B04", "text": "检查发现结石结石反复发作。"},
            {"id": "B05", "text": "他去某某地办私事。", "tts_text": "他去<某|XYZ9>某地办私事。"},
        ]
        res = validate_narration_beats(bad, normalize=False)
        by_b = {(e["beat"], e["code"]) for e in res["errors"]}
        self.assertIn(("B01", "duplicate_word_stutter"), by_b)
        self.assertIn(("B02", "duplicate_word_stutter"), by_b)
        self.assertIn(("B03", "duplicate_word_stutter"), by_b)
        self.assertIn(("B04", "duplicate_word_stutter"), by_b)
        self.assertIn(("B05", "non_pinyin_phoneme_annotation"), by_b)

        # Legitimate conversational reduplications & numeral ranges MUST pass with zero duplicate_word_stutter errors
        ok = [
            {"id": "B01", "text": "走着走着就偏了，吃着吃着变成天天疼。"},
            {"id": "B02", "text": "胃不难受了，是不是不用复查？"},
            {"id": "B03", "text": "爱要不要不要拉倒，查腿动脉通不通不用上来就扎针。"},
            {"id": "B04", "text": "落地二十二十二十护眼法，咕噜咕噜漱口，脚尖啪嗒啪嗒拖地，尿量达到两升到两升半以上。"},
            {"id": "B05", "text": "让老张回家该干嘛干嘛，看一看一九八三年，笑一笑一边嘴角往下掉。"},
            {"id": "B06", "text": "我们参观了卡拉卡拉浴场遗址。"},
            {"id": "B07", "text": "婴儿呼哧呼哧用鼻子喘气，工人吭哧吭哧往里搬，咕咚咕咚喝水，壶里咕嘟咕嘟响。"},
            {"id": "B08", "text": "墙壁里掺的是死沉死沉的玄武岩碎石，赢了整箱整箱的金币，大把大把漂浮，成批成批倒下，脸色惨白惨白，在家里走动走动。"},
            {"id": "B09", "text": "二零二零年全球航班大幅减少。"},
        ]
        ok_res = validate_narration_beats(ok, normalize=False)
        ok_codes = {e["code"] for e in ok_res["errors"]}
        self.assertNotIn("duplicate_word_stutter", ok_codes, f"False positive stutter: {ok_res['errors']}")

        healed, n = cpl.heal_duplicate_word_stutters("全身全身扫描与甲胎蛋白甲胎蛋白")
        self.assertEqual(healed, "全身扫描与甲胎蛋白")
        self.assertEqual(n, 2)

    def test_compound_conjunction_and_mid_phrase_false_positives_vs_real_splits(self):
        import chinese_prosody_lexicon as cpl

        ok_commas = [
            "卷烟还没普及，室内抽雪茄怕熏着人。",
            "与全欧洲普及，小铜币早就进了市集。",
            "态度非常温和，说话也有条理。",
            "多方积极参与，方案终于定下来。",
            "算出这笔总和，账本才能对齐。",
            "离子选择电极，上机前先按默认参数校准。",
            "竖轴怎么变向，地窖底下的水轮决定转速。",
            "试验贪多求全，把检验水准拆散了。",
            "两到四周复查，只要血肌酐升幅不超标就继续观察。",
            "每隔半年复测，只有异常再升级检查。",
        ]
        for s in ok_commas:
            self.assertEqual(
                cpl.detect_mid_word_punctuation_splits(s),
                [],
                f"unexpected false positive on: {s}",
            )

        bad_commas = [
            "的佛罗伦萨与，锡耶纳还没修好城墙。",
            "百条古希腊和，古罗马游客留下的刻字。",
            "行只要原地站，定不动歇一两分钟。",
            "心电图叠在一，起比对究竟是不是同一条波形。",
            "已经出现脂肪性，肝炎甚至明显纤维化。",
            "街角咖啡店买，杯自己拎走的美式。",
        ]
        for s in bad_commas:
            self.assertTrue(
                cpl.detect_mid_word_punctuation_splits(s),
                f"missed genuine split on: {s}",
            )

    def test_de_noun_and_complete_clause_not_flagged_as_broken_split(self):
        ok_endings = [
            "于是葡萄牙独自在欧洲留住了一枚陆路读音的海上飞地。",
            "高度任意的符号系统则替成年人打开了无限抽象推理的天地。",
            "当地牧羊人是在大脑左半球语言中枢里把口哨当作真句子解码的。",
            "古希腊语的古老熊名，正是英语“北极”一词的来源——大熊星座正下方的土地。",
            "文献学家早已证实这封假信其实是西方教士照着亚历山大传奇东拼西凑出来的。",
            "诸神的脚步不仅一路向东，也沿着草原与内河反向奔向北欧极地。",
        ]
        for s in ok_endings:
            res = validate_narration_beats(
                [
                    {"id": "B01", "text": s},
                    {"id": "B02", "text": "同样锋利的方言指纹，也把东亚与东南亚切得清清楚楚。"},
                ],
                normalize=False,
            )
            codes = {e["code"] for e in res["errors"]}
            self.assertNotIn("broken_mid_sentence_split", codes, f"false positive on: {s} -> {res['errors']}")

        for bad_s in ("慢慢地。", "最容易被忽视的。"):
            res_bad = validate_narration_beats(
                [
                    {"id": "B01", "text": bad_s},
                    {"id": "B02", "text": "还要继续观察后续变化。"},
                ],
                normalize=False,
            )
            codes = {e["code"] for e in res_bad["errors"]}
            self.assertIn("broken_mid_sentence_split", codes, f"missed genuine fragment: {bad_s} -> {res_bad['errors']}")

    def test_audit_delivery_compliance_respects_target_platform(self):
        from narration_text_guard import audit_delivery_compliance

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "med-science-video/ep01"
            pdir.mkdir(parents=True)
            (pdir / "score.json").write_text(
                json.dumps({"cues": [{"text": "撞上阿司匹林或不明偏方"}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            xhs_rep = audit_delivery_compliance(
                publish_dir=None,
                project_dir=pdir,
                compliance_profile="medical-science",
                target_platform="xiaohongshu",
            )
            xhs_codes = {v["code"] for v in xhs_rep["violations"]}
            self.assertIn("rule30_specific_rx_or_device_name", xhs_codes)
            self.assertIn("medical_efficacy_or_drug_absolute", xhs_codes)

            bili_rep = audit_delivery_compliance(
                publish_dir=None,
                project_dir=pdir,
                compliance_profile="medical-science",
                target_platform="bilibili",
            )
            bili_codes = {v["code"] for v in bili_rep["violations"]}
            self.assertNotIn("rule30_specific_rx_or_device_name", bili_codes)
            self.assertIn("medical_efficacy_or_drug_absolute", bili_codes)

    def test_copy_comma_guard_leaks_false_merges_latex_and_safe_heal(self):
        import chinese_prosody_lexicon as cpl

        must_heal = [
            ("这会，把风险放大很多。", "这会把风险放大很多。"),
            ("吃完药消，失血块就会减少。", "吃完药消失血块就会减少。"),
            ("出现胸痛必须直奔，急诊。", "出现胸痛必须直奔急诊。"),
            ("医生说可，待因不能乱用。", "医生说可待因不能乱用。"),
            ("止咳糖浆含有可，待因，不能随便喝。", "止咳糖浆含有可待因，不能随便喝。"),
            ("这会，导致病情加重。", "这会导致病情加重。"),
            ("直接直奔，医院急诊室。", "直接直奔医院急诊室。"),
            ("消，失血块", "消失血块"),
        ]
        for broken, expected in must_heal:
            self.assertTrue(cpl.detect_mid_word_punctuation_splits(broken), f"missed split: {broken}")
            self.assertEqual(cpl.heal_zh_spoken_text(broken), expected)
            self.assertEqual(cpl.heal_copy_text_safe(broken), expected)
            self.assertTrue(cpl.audit_copy_text_defects(broken), f"missed copy defect: {broken}")

        must_keep = [
            "这项指标正常，人就安心了。",
            "血压升高，下面说说怎么测。",
            "水压大流速快，快见底时要关阀。",
            "挂在树枝上，将下巴套进去。",
            "电解质水，边喝边走动。",
            "影像提示肝脏占位，需要进一步增强扫描。",
            "抓紧机会，把检查做了。",
            "深入体会，把方法记牢。",
            "待会，把药吃了。",
            "整个社会，把健康放在第一位。",
            "一场误会，把关系弄僵了。",
            "详情见 https://example.com/a,b?x=1&y=2 即可。",
        ]
        for ok_s in must_keep:
            self.assertEqual(cpl.detect_mid_word_punctuation_splits(ok_s), [], f"false positive on: {ok_s}")
            self.assertEqual(cpl.heal_zh_spoken_text(ok_s), ok_s)
            self.assertEqual(cpl.heal_copy_text_safe(ok_s), ok_s)
            self.assertEqual(cpl.audit_copy_text_defects(ok_s), [], f"copy false positive on: {ok_s}")

        # `heal_copy_text_safe` NEVER inserts new commas even for >42-char single clauses,
        # normalizes LaTeX exponents, and collapses double/colliding punctuation.
        long_no_comma = "这是一句非常长非常长没有任何逗号停顿但完全通顺的自然语言科普说明用来确保安全修复函数绝不会强行插入新的人工逗号。"
        self.assertGreater(cpl.cjk_count(long_no_comma), 42)
        self.assertEqual(cpl.heal_copy_text_safe(long_no_comma), long_no_comma)
        self.assertEqual(cpl.heal_copy_text_safe(long_no_comma).count("，"), 0)

        latex_in = "合法棋局总数约有10^{170}种，另一写法是$3\\times 10^{170}$以及$10^{-5}$。。"
        latex_out = cpl.heal_copy_text_safe(latex_in)
        self.assertEqual(latex_out, "合法棋局总数约有10的170次方种，另一写法是3×10的170次方以及10的负5次方。")
        defect_kinds = {d["kind"] for d in cpl.audit_copy_text_defects(latex_in)}
        self.assertIn("latex_exponent", defect_kinds)
        self.assertIn("double_punctuation", defect_kinds)

        self.assertEqual(cpl.heal_copy_text_safe("先停下来，，再观察。，别慌！！\n#健康科普"), "先停下来，再观察。别慌！\n#健康科普")
        self.assertEqual(cpl.heal_copy_text_safe("真的吗？。太好了！。行了。？"), "真的吗？太好了！行了？")
        self.assertEqual(cpl.heal_copy_text_safe("真的吗？！。"), "真的吗？！")
        self.assertEqual({d["kind"] for d in cpl.audit_copy_text_defects("真的吗？。")}, {"double_punctuation"})
        self.assertEqual({d["kind"] for d in cpl.audit_copy_text_defects("太好了！。")}, {"double_punctuation"})
        self.assertEqual(cpl.heal_copy_text_safe("真的吗……这是重点——别急！？"), "真的吗……这是重点——别急！？")
        self.assertEqual(cpl.audit_copy_text_defects("真的吗……这是重点——别急！？"), [])

        # Round-3 real-corpus regression guards (annotations, false merges, leaks, stutters, `\times`).
        self.assertEqual(cpl.heal_copy_text_safe("含<抗菌|KANG4 JUN1>药"), "含<抗菌|KANG4 JUN1>药")
        self.assertEqual(cpl.heal_copy_text_safe("这会，把<抗菌|KANG4 JUN1>药吃错"), "这会把<抗菌|KANG4 JUN1>药吃错")
        self.assertEqual(cpl.heal_copy_text_safe("棋盘是$19\\times 19$，约有$10^{170}$种。"), "棋盘是19×19，约有10的170次方种。")
        self.assertTrue(cpl.audit_copy_text_defects("棋盘是$19\\times 19$"))
        for leak, fixed in (
            ("像撒了，把黑胡椒", "像撒了把黑胡椒"),
            ("拿着，钱想摘镜", "拿着钱想摘镜"),
            ("心慌、大，汗配血压", "心慌、大汗配血压"),
            ("能，把药吃对", "能把药吃对"),
            ("破口漏出的气体会，把整叶好肺压扁。", "破口漏出的气体会把整叶好肺压扁。"),
            ("张力性气胸还，会挤歪大血管。", "张力性气胸还会挤歪大血管。"),
        ):
            self.assertEqual(cpl.heal_copy_text_safe(leak), fixed, leak)
            self.assertTrue(cpl.audit_copy_text_defects(leak), f"missed leak: {leak}")
        for keep_r3 in (
            "债务一直不还，会被起诉。",
            "钱还没还，会出问题。",
            "用上护肾新药后，头两个月",
            "地板上，十年后",
            "大降两成六，万人三期",
            "养肌、简药、改家，帮长辈",
            "别人帮抬，肩痛差在哪",
            "两点至四点，两条路径",
            "倒掉母乳吗，看",
            "AVS排查，一次讲清",
            "肝功化验单解读，一次打通",
            "热量散不出去，过十分钟",
            "越干净，得过敏性鼻炎",
            "白血栓，得靠阿司匹林",
            "可及，但尚未",
            "而在古埃及，当百姓",
            "很灵，过一两年",
            "没怎么咳，过两天",
            "椅，过道配好",
            "压达标，过劳肥",
            "续打盹，过了五",
            "倒在地，过了十",
            "可补一粒，一日两次",
            "第二，半夜醒来",
            "莫冲冷，温水慢饮",
            "同一个病名，为什么",
            "靶点大不同，不可混吃",
            "神经炎怎么分，为什么",
            "上刮宫手术吗，先",
            "个月出血日历，看",
            "一次血糖高，下一步",
            "再推起来，起飞台重量",
            "头对头对比",
            "手把手把你教会",
            "防晒防晒黑",
            "食道在后下，两条生死主干",
            "喉头位置很高，能一边喝水一边呼吸",
            "刚堵住膨胀时，报信的是定位",
            "化验通报证实，呢类一食落肚就伤肾",
            "吹水嘅阿公，呢两年坐系茶楼",
            "南亚爪哇岛上，一种神秘的病",
            "标准的洁净水源，自制绿叶菜泥",
            "在轻轻收缩时，会打开细胞表面",
            "分钟就刚刚好，吃得太饱或有伤",
            "平时加班太累，倒贴钱请你度假",
            "行李架硬塞大箱子，过站上下客速度",
            "的士兵很少得，唯独远洋水手容易患病",
            "船上水果吃光时，分到橙子柠檬",
            "计量员偷了个懒，定下一条简便规则",
            "拽出了半尺远，非得松手往后退",
            "走读第01站，在雅典街巷读懂建筑",
            "化合物拼写，在大院这个义项下",
            "刘易斯《我们，领航者》。",
            "武装大帆船队成吨成吨把银子运回",
            "住普通酒店时，点杯鸡尾酒要签单",
            "埃德蒙·哈雷，全天下都知道彗星",
            "茶馆老板不赌船，只雇跑腿小童",
            "与万千百十两，把汇款日期写清",
            "海外高清视频，信号是不是飞在天上",
        ):
            self.assertEqual(cpl.audit_copy_text_defects(keep_r3), [], f"false positive r3: {keep_r3}")
            self.assertEqual(cpl.heal_copy_text_safe(keep_r3), keep_r3, f"corrupted r3: {keep_r3}")


if __name__ == "__main__":
    unittest.main()
