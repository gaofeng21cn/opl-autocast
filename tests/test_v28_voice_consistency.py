from __future__ import annotations

from collections import OrderedDict
from contextlib import nullcontext
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only CI runner
    np = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "runtime/workbench/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import chinese_prosody_lexicon as cpl  # noqa: E402
import render_narration as rn  # noqa: E402
import voxcpm_worker as vw  # noqa: E402


def _make_harmonic_voice(sr: int, segments: list[tuple[float, float]]):
    """Synthesize a realistic harmonic voiced signal `[(f0_hz, dur_s), ...]`."""
    assert np is not None
    parts = []
    for f0, dur_s in segments:
        n = int(round(sr * dur_s))
        t = np.arange(n, dtype=np.float64) / float(sr)
        sig = (
            0.45 * np.sin(2.0 * np.pi * f0 * t)
            + 0.25 * np.sin(2.0 * np.pi * 2.0 * f0 * t)
            + 0.14 * np.sin(2.0 * np.pi * 3.0 * f0 * t)
            + 0.08 * np.sin(2.0 * np.pi * 8.0 * f0 * t)
            + 0.04 * np.sin(2.0 * np.pi * 20.0 * f0 * t)
        )
        parts.append(sig.astype(np.float32))
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


class TestV28VoiceConsistency(unittest.TestCase):
    def test_baritone_f0_guard_limits_do_not_clamp_to_female_232hz(self) -> None:
        baritone_limits = vw.resolve_f0_guard_limits(119.0, {})
        self.assertLessEqual(baritone_limits["max_median_hz"], 150.0)
        self.assertGreaterEqual(baritone_limits["min_median_hz"], 92.0)
        self.assertLessEqual(baritone_limits["max_p98_hz"], 192.0)

        soprano_limits = vw.resolve_f0_guard_limits(185.0, {})
        self.assertGreaterEqual(soprano_limits["max_median_hz"], 224.0)

    def test_score_f0_guard_penalizes_intra_span_and_seam_jump_without_numpy(self) -> None:
        limits = vw.resolve_f0_guard_limits(120.0, {})
        steady_metrics = {
            "f0_med": 120.5,
            "f0_p98": 136.0,
            "voiced_ratio": 0.72,
            "intra_f0_span_st": 0.8,
            "intra_f0_min": 117.0,
            "intra_f0_max": 123.0,
            "head_f0_med": 120.0,
            "tail_f0_med": 119.5,
            "intra_timbre_max_dist": 0.08,
        }
        pen_ok, reas_ok = vw.score_f0_guard(
            steady_metrics,
            120.0,
            limits,
            prev_stats={"f0_med": 120.2, "tail_f0_med": 120.2},
        )
        self.assertEqual(pen_ok, 0.0, f"Steady metrics should have 0 penalty: {reas_ok}")

        collapsed_metrics = {
            **steady_metrics,
            "intra_f0_span_st": 5.9,
            "intra_f0_min": 106.0,
            "intra_f0_max": 168.0,
            "head_f0_med": 152.0,
            "intra_timbre_max_dist": 0.36,
        }
        pen_bad, reas_bad = vw.score_f0_guard(
            collapsed_metrics,
            120.0,
            limits,
            prev_stats={"f0_med": 118.0, "tail_f0_med": 118.0},
        )
        self.assertGreater(pen_bad, 35.0)
        self.assertTrue(any("intra_span=" in r for r in reas_bad))
        self.assertTrue(any("seam_jump=" in r for r in reas_bad))

    @unittest.skipIf(np is None, "numpy not installed in stdlib-only CI runner")
    def test_sliding_window_catches_mid_beat_f0_collapse(self) -> None:
        sr = 24000
        steady = _make_harmonic_voice(sr, [(120.0, 6.0)])
        ac_steady = vw.measure_waveform_acoustics(steady, sr, spoken_units=26.0)
        self.assertLess(ac_steady["intra_f0_span_st"], 0.5)
        limits = vw.resolve_f0_guard_limits(120.0, {})
        pen_ok, reas_ok = vw.score_f0_guard(ac_steady, 120.0, limits)
        self.assertEqual(pen_ok, 0.0, f"Steady baritone should have 0 penalty: {reas_ok}")

        jumping = _make_harmonic_voice(sr, [(120.0, 2.3), (168.0, 2.3), (118.0, 2.3)])
        ac_jump = vw.measure_waveform_acoustics(jumping, sr, spoken_units=30.0)
        self.assertGreater(ac_jump["intra_f0_span_st"], 4.5)
        pen_bad, reas_bad = vw.score_f0_guard(ac_jump, 120.0, limits)
        self.assertGreater(pen_bad, 35.0)
        self.assertTrue(any("intra_span=" in r for r in reas_bad), f"Expected intra_span reason: {reas_bad}")

    def test_combined_prompt_bundle_always_builds_ref_only_cache_for_rolling(self) -> None:
        sr = 24000
        wav = _make_harmonic_voice(sr, [(120.0, 2.5)]) if np is not None else [0.0] * 24000

        class _FakeSF:
            @staticmethod
            def read(_path: str, dtype: str = "float32"):
                return (wav.astype(dtype) if np is not None else wav), sr

        class _FakeModel:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            def build_prompt_cache(self, **kwargs):
                self.calls.append(kwargs)
                mode = "combined" if ("prompt_text" in kwargs and "reference_wav_path" in kwargs) else "reference"
                return {"mode": mode, **kwargs}

        fake_acoustics = {
            "f0_med": 120.0,
            "f0_p98": 136.0,
            "voiced_ratio": 0.72,
            "spectral_tilt_db": -12.0,
            "timbre_vec": [0.1] * 16,
        }
        ctx = mock.patch.object(vw, "measure_waveform_acoustics", return_value=fake_acoustics) if np is None else nullcontext()
        with tempfile.TemporaryDirectory() as td, ctx:
            ref_p = Path(td) / "ref.wav"
            anc_p = Path(td) / "anc.wav"
            ref_p.write_bytes(b"fake-ref")
            anc_p.write_bytes(b"fake-anc")
            fake_m = _FakeModel()
            lru: OrderedDict = OrderedDict()
            bundle, hit = vw._lru_get_prompt_bundle(
                fake_m,
                lru,
                reference=str(ref_p),
                prompt_wav=str(anc_p),
                prompt_text="话说当年威尼斯泻湖上有一座神秘孤岛。",
                sf_mod=_FakeSF,
                prompt_only_continuation=False,
            )
            self.assertFalse(hit)
            self.assertEqual(bundle["prompt_cache"]["mode"], "combined")
            self.assertIsNotNone(bundle["ref_only_prompt_cache"])
            self.assertEqual(bundle["ref_only_prompt_cache"]["mode"], "reference")

    def test_split_zh_natural_sentences_handles_semicolons_colons_and_long_clauses(self) -> None:
        b07 = "在早期维京传统里，洛基是和主神奥丁割破手腕结拜的血盟兄弟，连雷神之锤都是他帮众神弄到手的；可在两百年后的中世纪手稿里，他却被一步步推上了率领地狱大军毁灭世界的终极反派宝座。"
        pairs_07 = rn.split_zh_natural_sentences(b07, b07)
        self.assertIsNotNone(pairs_07)
        self.assertEqual(len(pairs_07), 2)

        b08_plain = "下一集我们飞往冰岛火山雪原，翻开十三世纪政治家斯诺里留下的《散文埃达》，看他如何在抢救维京古老神话的同时，为诡计之神洛基披上了一件中世纪神学反派大衣！"
        b08_tts = "下一集我们飞往冰岛火山雪原，翻开十三世纪政治家斯诺里留下的《散文埃达》，看他如何在抢救维京古老神话的同时，为诡计之神洛基披上了一件中世纪神学反派<大衣|DA4 YI1>！"
        pairs_08 = rn.split_zh_natural_sentences(b08_plain, b08_tts)
        self.assertIsNotNone(pairs_08)
        self.assertGreaterEqual(len(pairs_08), 2)
        for ps, ts in pairs_08:
            cjk_len = len(re.findall(r"[\u4e00-\u9fff]", ps))
            self.assertLessEqual(cjk_len, 48)
            self.assertEqual(re.sub(r"<([^<>|]+)\|[^<>|]+>", r"\1", ts), ps)

    def test_clitic_unsuppressed_and_cue_join_comma_healing(self) -> None:
        cases = [
            ("这套制度根本不存，在任何捷径。", "这套制度根本不存在任何捷径。"),
            ("罗盘用来确定方，向在航海中至关重要。", "罗盘用来确定方向在航海中至关重要。"),
            ("地球表面百分之，七十一被海洋覆盖。", "地球表面百分之七十一被海洋覆盖。"),
            ("甚至连恶鬼头长牛角穿虎皮，裤、桃太郎专挑小狗当帮手。", "甚至连恶鬼头长牛角穿虎皮裤、桃太郎专挑小狗当帮手。"),
            ("老人却越来越迷，糊、说胡话甚至嗜睡。", "老人却越来越迷糊、说胡话甚至嗜睡。"),
            ("土蜘蛛是一头吐白丝偷袭，名将源赖光的八足巨型蜘蛛精。", "土蜘蛛是一头吐白丝偷袭名将源赖光的八足巨型蜘蛛精。"),
            ("日本列岛早期先民普遍，居住在半地下的竖穴式茅屋里。", "日本列岛早期先民普遍居住在半地下的竖穴式茅屋里。"),
            ("拒绝编户纳粮的原住，氏族蔑称为土蜘蛛。", "拒绝编户纳粮的原住氏族蔑称为土蜘蛛。"),
            ("日本冶金民俗学家若尾，五雄踏勘全国鬼传说遗址。", "日本冶金民俗学家若尾五雄踏勘全国鬼传说遗址。"),
            ("当冰岛在公元一千年改，信基督教整整两百年后，一位受过修道院教育的冰岛，政治家提笔整理神话。", "当冰岛在公元一千年改信基督教整整两百年后，一位受过修道院教育的冰岛政治家提笔整理神话。"),
            ("他却被一步步推上了，率领地狱大军毁灭世界的终极反派宝座。", "他却被一步步推上了率领地狱大军毁灭世界的终极反派宝座。"),
            ("为诡计之神洛基披上了，一件中世纪神学反派大衣！", "为诡计之神洛基披上了一件中世纪神学反派大衣！"),
            ("那日本国民童话桃太郎，讨伐的红脸恶鬼又是谁？", "那日本国民童话桃太郎讨伐的红脸恶鬼又是谁？"),
        ]
        for broken, expected in cases:
            self.assertTrue(
                bool(cpl.detect_mid_word_punctuation_splits(broken)),
                f"Expected detect_mid_word_punctuation_splits to flag: {broken}",
            )
            self.assertEqual(cpl.heal_zh_spoken_text(broken), expected)

        legit_cases = [
            "第一，肉、蛋、奶要彻底煮熟。",
            "不同癌种有不同证据和方法，肺、结直肠和乳腺筛查各有年龄起点。",
        ]
        for ok_txt in legit_cases:
            self.assertEqual(cpl.detect_mid_word_punctuation_splits(ok_txt), [])
            self.assertEqual(cpl.heal_zh_spoken_text(ok_txt), ok_txt)

    def test_split_clause_for_intra_rescue_preserves_pinyin_tags(self) -> None:
        txt = "普通旅客误车顶多骂两句铁路局，弗莱明却在冷风里掏出笔记本画了一整夜<草图|CAO3 TU2>：既然地球二十四小时自转三百六十度，为什么不切成二十四个标准时区？"
        parts = vw._split_clause_for_intra_rescue(txt)
        self.assertIsNotNone(parts)
        left, right = parts  # type: ignore[misc]
        self.assertEqual(f"{left}{right}", txt)
        self.assertNotIn("<草图|", left.split(">")[-1])
        self.assertIn("<草图|CAO3 TU2>", txt)
        self.assertTrue(len(re.findall(r"[\u4e00-\u9fff]", left)) >= 6)
        self.assertTrue(len(re.findall(r"[\u4e00-\u9fff]", right)) >= 6)
        self.assertIsNone(vw._split_clause_for_intra_rescue("短句，无须切。"))

    @unittest.skipIf(np is None, "numpy not installed in stdlib-only CI runner")
    def test_audit_episode_voice_consistency_v28_reports_offending_beats(self) -> None:
        import wave

        sr = 24000
        steady = _make_harmonic_voice(sr, [(119.0, 4.0)])
        swinging = _make_harmonic_voice(sr, [(112.0, 2.2), (168.0, 2.2), (110.0, 2.2)])

        def _write_wav(p: Path, arr) -> None:
            pcm = np.clip(arr * 32767.0, -32768, 32767).astype(np.int16)
            with wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

        with tempfile.TemporaryDirectory() as td:
            p1, p2, p3 = Path(td) / "b01.wav", Path(td) / "b02.wav", Path(td) / "b03.wav"
            _write_wav(p1, steady)
            _write_wav(p2, swinging)
            _write_wav(p3, steady)
            records = [
                {"id": "B01", "audio": str(p1), "text": "稳定开场语句测试。", "lang": "zh", "speaker": "default"},
                {"id": "B02", "audio": str(p2), "text": "剧烈跳频的异常长句测试，用于定位。", "lang": "zh", "speaker": "default"},
                {"id": "B03", "audio": str(p3), "text": "稳定收尾语句测试。", "lang": "zh", "speaker": "default"},
            ]
            aud = rn.audit_episode_voice_consistency_v28(records, {}, {"reference_f0_med_hz": 119.0, "runtime_profile": {}})
            self.assertFalse(aud["passed"])
            trk = aud["tracks"]["default:zh"]
            self.assertGreater(trk["max_intra_span_st"], 4.35)
            off = trk.get("offending_beats") or []
            self.assertGreaterEqual(len(off), 1)
            self.assertEqual(off[0]["beat_id"], "B02")

    @unittest.skipIf(np is None, "numpy not installed in stdlib-only CI runner")
    def test_hard_gate_rescue_wave_recovers_with_studio_anchor_and_orthogonal_seed(self) -> None:
        sr = 24000
        bad_wav = _make_harmonic_voice(sr, [(118.0, 2.3), (168.0, 2.3), (118.0, 2.3)])
        good_wav = _make_harmonic_voice(sr, [(119.0, 4.2)])
        limits = vw.resolve_f0_guard_limits(119.0, {})
        bad_ac = vw.measure_waveform_acoustics(bad_wav, sr, spoken_units=22.0)
        bad_pen, bad_reas = vw.score_f0_guard(bad_ac, 119.0, limits)
        self.assertGreater(bad_ac["intra_f0_span_st"], 4.20)

        seen_calls: list[dict] = []

        class _FakeBackend:
            backend_id = "nano_vllm"

            def generate_candidates_batch(self, *, target_text, prompt_cache, candidate_seeds, candidate_cfgs, base_settings):
                seen_calls.append({"text": target_text, "cache": prompt_cache, "seeds": list(candidate_seeds), "cfgs": list(candidate_cfgs)})
                return [(good_wav, {"feat": "ok"}) for _ in candidate_seeds]

        def _eval_fn(arr):
            ac = vw.measure_waveform_acoustics(arr, sr, spoken_units=22.0)
            p, r = vw.score_f0_guard(ac, 119.0, limits)
            return p, ac, r

        pen, _aud, ac, _reas, att, _feat, waves, rescued = vw._run_hard_gate_rescue_wave(
            backend=_FakeBackend(),
            target_text="普通长句测试，用于触发硬门禁救援波。",
            studio_prompt_cache={"kind": "studio_anchor"},
            base_seed=42,
            base_cfg=2.0,
            cand_batch_width=2,
            call_base_settings={},
            eval_fn=_eval_fn,
            best_tuple=(bad_pen, bad_wav, bad_ac, bad_reas, 4, None, 2),
            beat_f0_limits={**limits, "anchor_med": 119.0},
            sample_rate=sr,
            spoken_units=22.0,
        )
        self.assertTrue(rescued)
        self.assertEqual(seen_calls[0]["cache"], {"kind": "studio_anchor"})
        self.assertEqual(seen_calls[0]["seeds"][0], 42 + 10007)
        self.assertLess(ac["intra_f0_span_st"], 1.0)
        self.assertEqual(pen, 0.0)
        self.assertGreater(att, 4)
        self.assertGreater(waves, 2)

    @unittest.skipIf(np is None, "numpy not installed in stdlib-only CI runner")
    def test_hard_gate_rescue_wave_stage2_eval_half_returns_3_tuple_and_splices(self) -> None:
        sr = 24000
        bad_wav = _make_harmonic_voice(sr, [(118.0, 2.3), (168.0, 2.3), (118.0, 2.3)])
        good_wav = _make_harmonic_voice(sr, [(119.0, 2.4)])
        limits = vw.resolve_f0_guard_limits(119.0, {})
        bad_ac = vw.measure_waveform_acoustics(bad_wav, sr, spoken_units=24.0)
        bad_pen, bad_reas = vw.score_f0_guard(bad_ac, 119.0, limits)
        self.assertGreater(bad_ac["intra_f0_span_st"], 4.20)

        seen_texts: list[str] = []

        class _Stage2Backend:
            backend_id = "nano_vllm"

            def generate_candidates_batch(self, *, target_text, prompt_cache, candidate_seeds, candidate_cfgs, base_settings):
                seen_texts.append(target_text)
                # Stage 1 (full clause) still returns swinging audio so Stage 2 MUST run.
                if target_text == "前半句长度足够触发拆分，后半句继续保持清晰连贯。":
                    return [(bad_wav, {"feat": "bad"}) for _ in candidate_seeds]
                return [(good_wav, {"feat": "ok"}) for _ in candidate_seeds]

        def _eval_fn(arr):
            ac = vw.measure_waveform_acoustics(arr, sr, spoken_units=24.0)
            p, r = vw.score_f0_guard(ac, 119.0, limits)
            return p, ac, r

        _pen, spliced_aud, ac, _reas, att, _feat, waves, rescued = vw._run_hard_gate_rescue_wave(
            backend=_Stage2Backend(),
            target_text="前半句长度足够触发拆分，后半句继续保持清晰连贯。",
            studio_prompt_cache={"kind": "studio_anchor"},
            base_seed=7,
            base_cfg=2.0,
            cand_batch_width=2,
            call_base_settings={},
            eval_fn=_eval_fn,
            best_tuple=(bad_pen, bad_wav, bad_ac, bad_reas, 4, None, 2),
            beat_f0_limits={**limits, "anchor_med": 119.0},
            sample_rate=sr,
            spoken_units=24.0,
        )
        self.assertTrue(rescued)
        self.assertGreaterEqual(len(seen_texts), 3)
        self.assertIn("前半句长度足够触发拆分，", seen_texts)
        self.assertIn("后半句继续保持清晰连贯。", seen_texts)
        self.assertLess(ac["intra_f0_span_st"], 1.5)
        self.assertGreater(spliced_aud.size, good_wav.size * 2)
        self.assertGreater(att, 4)
        self.assertGreater(waves, 2)

    def test_fleet_cuda_router_fast_fails_deterministic_500_without_retries(self) -> None:
        import http.client
        import json
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path
        import sys as _sys

        scripts_dir = str(Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts")
        if scripts_dir not in _sys.path:
            _sys.path.insert(0, scripts_dir)
        import fleet_cuda_pool as fcp
        import fleet_cuda_router as fcr

        hits = 0
        hits_lock = threading.Lock()

        class _ErrHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                raw = json.dumps({"ok": True, "streams_max": 1}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                nonlocal hits
                clen = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(clen)
                with hits_lock:
                    hits += 1
                raw = json.dumps(
                    {"detail": "ValueError('not enough values to unpack (expected 3, got 2)')"}
                ).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), _ErrHandler)
        u_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        u_thread.start()
        u_url = f"http://127.0.0.1:{upstream.server_address[1]}"
        node_a = fcp.LeasedCudaNode(
            node_id="ws-4090-test",
            ssh_alias="127.0.0.1",
            gpu_name="Mock 4090",
            score=100,
            lease_id="l_a",
            generation=1,
            nonce="n_a",
            owner_task="unit-test",
            ttl_seconds=60,
            max_shards=1,
            daemon_url=u_url,
            daemon_formats=("json",),
        )
        node_b = fcp.LeasedCudaNode(
            node_id="ws-3090-test",
            ssh_alias="127.0.0.1",
            gpu_name="Mock 3090",
            score=90,
            lease_id="l_b",
            generation=1,
            nonce="n_b",
            owner_task="unit-test",
            ttl_seconds=60,
            max_shards=1,
            daemon_url=u_url,
            daemon_formats=("json",),
        )
        px_a = fcr.FleetCudaWholeEpisodeProxy(node_a)
        px_b = fcr.FleetCudaWholeEpisodeProxy(node_b)
        router = fcr.DualCudaRoundRobinRouter([px_a, px_b])
        try:
            with tempfile.TemporaryDirectory() as td:
                payload = json.dumps({
                    "reference": str(Path(td) / "ref.wav"),
                    "runtime_profile": {"inference_timesteps": 25},
                    "beats": [{"key": "k1", "text": "测试", "output": str(Path(td) / "k1.wav")}],
                }).encode("utf-8")
                conn = http.client.HTTPConnection("127.0.0.1", router.port, timeout=10)
                conn.request(
                    "POST",
                    "/synthesize-shard?format=json",
                    body=payload,
                    headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
                )
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                conn.close()
                self.assertEqual(resp.status, 502)
                self.assertIn("ValueError", body)
                self.assertIn("expected 3, got 2", body)
                self.assertEqual(hits, 1, f"Expected exactly 1 upstream call (no blind retry), got {hits}")
        finally:
            router.close()
            px_a.close()
            px_b.close()
            upstream.shutdown()
            upstream.server_close()

    def test_cuda_runtime_sync_modules_matches_daemon_worker_runtime_files(self) -> None:
        import ast
        from pathlib import Path
        import sys as _sys

        scripts_dir = Path(__file__).resolve().parents[1] / "runtime" / "workbench" / "scripts"
        if str(scripts_dir) not in _sys.path:
            _sys.path.insert(0, str(scripts_dir))
        import fleet_cuda_pool as fcp

        daemon_ast = ast.parse((scripts_dir / "voxcpm_daemon.py").read_text(encoding="utf-8"))
        worker_files: tuple[str, ...] | None = None
        for node in daemon_ast.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "WORKER_RUNTIME_FILES":
                worker_files = tuple(ast.literal_eval(node.value))
                break
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "WORKER_RUNTIME_FILES" for t in node.targets):
                worker_files = tuple(ast.literal_eval(node.value))
                break
        self.assertIsNotNone(worker_files)
        self.assertEqual(tuple(fcp.RUNTIME_SYNC_MODULES), worker_files)


if __name__ == "__main__":
    unittest.main()
