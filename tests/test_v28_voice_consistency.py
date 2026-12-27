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
import tts_worker as vw  # noqa: E402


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
    def test_audit_episode_voice_consistency_respects_profile_and_anchor_caps(self) -> None:
        import wave

        sr = 24000
        # Expressive baritone anchor swinging 118 Hz <-> 176 Hz (~6.9 st intra-segment span)
        anchor_wav_arr = _make_harmonic_voice(sr, [(118.0, 2.0), (176.0, 2.0), (128.0, 2.0)])
        b1 = _make_harmonic_voice(sr, [(125.0, 2.0), (168.0, 2.0), (132.0, 2.0)])
        b2 = _make_harmonic_voice(sr, [(130.0, 2.0), (156.0, 2.0), (136.0, 2.0)])
        b3 = _make_harmonic_voice(sr, [(122.0, 2.0), (172.0, 2.0), (129.0, 2.0)])

        def _write_wav(p: Path, arr) -> None:
            pcm = np.clip(arr * 32767.0, -32768, 32767).astype(np.int16)
            with wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

        with tempfile.TemporaryDirectory() as td:
            anc = Path(td) / "anchor.wav"
            p1, p2, p3 = Path(td) / "b1.wav", Path(td) / "b2.wav", Path(td) / "b3.wav"
            _write_wav(anc, anchor_wav_arr)
            _write_wav(p1, b1)
            _write_wav(p2, b2)
            _write_wav(p3, b3)
            records = [
                {"id": "B01", "audio": str(p1), "text": "第一句高表现力测试。", "lang": "zh", "speaker": "demo_baritone"},
                {"id": "B02", "audio": str(p2), "text": "第二句衔接测试。", "lang": "zh", "speaker": "demo_baritone"},
                {"id": "B03", "audio": str(p3), "text": "第三句收尾测试。", "lang": "zh", "speaker": "demo_baritone"},
            ]
            # Default empty profile without anchor must still reject wide intra span
            aud_strict = rn.audit_episode_voice_consistency_v30(records, {}, {"runtime_profile": {}})
            self.assertFalse(aud_strict["passed"])
            # Explicit expressive profile + anchor must pass and report resolved caps
            rt_prof = {
                "f0_max_intra_span_semitones": 6.8,
                "episode_p10_90_span_semitones": 4.4,
                "episode_max_adj_jump_semitones": 5.5,
            }
            aud_ok = rn.audit_episode_voice_consistency_v30(
                records, {}, {"prompt_wav_path": str(anc), "runtime_profile": rt_prof}
            )
            self.assertTrue(aud_ok["passed"], f"Expected expressive profile pass: {aud_ok}")
            caps = aud_ok["tracks"]["demo_baritone:zh"]["caps"]
            self.assertGreaterEqual(caps["max_intra_span_st"], 7.15)
            self.assertAlmostEqual(caps["p10_90_span_st"], 4.4, places=3)
            self.assertAlmostEqual(caps["max_adj_jump_st"], 5.5, places=3)

    @unittest.skipIf(np is None, "numpy not installed in stdlib-only CI runner")
    def test_rescue_updates_and_propagates_prev_stats_per_speaker(self) -> None:
        sr = 24000
        steady_130 = _make_harmonic_voice(sr, [(130.0, 2.5)])
        bad_190 = _make_harmonic_voice(sr, [(190.0, 2.5)])
        steady_132 = _make_harmonic_voice(sr, [(132.0, 2.5)])
        seen_prev_f0s: list[float | None] = []
        orig_score = vw.score_f0_guard

        def _spy_score(stats, anchor_med, limits, **kwargs):
            ps = kwargs.get("prev_stats")
            seen_prev_f0s.append(ps.get("f0_med") if isinstance(ps, dict) else None)
            return orig_score(stats, anchor_med, limits, **kwargs)

        class _FakeBackend:
            sample_rate = sr

            def __init__(self) -> None:
                self.calls = 0

            def generate_batch_requests(self, reqs, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    # beat 0 fails (triggers rescue), beat 1 should still see beat 0's chosen stats (not None)
                    return [bad_190, steady_132]
                # rescue for beat 0 returns steady_130
                return [steady_130 for _ in reqs]

        with tempfile.TemporaryDirectory() as td:
            job = {
                "seed": 42,
                "runtime_profile": {
                    "best_of_n": 1,
                    "f0_max_retries": 2,
                    "trim_preroll_breath": False,
                    "f0_min_median_hz": 100.0,
                    "f0_max_median_hz": 155.0,
                    "f0_max_p98_hz": 195.0,
                },
                "beats": [
                    {"key": "k0", "speaker": "ta", "text": "第一句测试", "output": str(Path(td) / "k0.wav")},
                    {"key": "k1", "speaker": "ta", "text": "第二句测试", "output": str(Path(td) / "k1.wav")},
                ],
            }
            fake = _FakeBackend()
            with mock.patch.object(vw, "score_f0_guard", side_effect=_spy_score):
                rec = vw.synthesize_job_with_backend(fake, job)
            self.assertTrue(rec["ok"])
            # Both beat 0 (out-of-range 190Hz) and beat 1 (saw beat 0's 190Hz prev_stats -> adj_jump penalty) enter rescue
            self.assertEqual(rec["rescued_beats"], 2)
            # wave0 beat0 -> None; wave0 beat1 -> ~190.0 (not skipped!); rescue beat0 -> None; rescue beat1 -> ~130.0 (updated!)
            self.assertIsNone(seen_prev_f0s[0])
            self.assertIsNotNone(seen_prev_f0s[1])
            self.assertGreater(float(seen_prev_f0s[1]), 170.0)
            self.assertIsNone(seen_prev_f0s[2])
            self.assertAlmostEqual(float(seen_prev_f0s[-1]), 130.0, delta=3.0)
            self.assertAlmostEqual(float(rec["beats"][0]["f0_med"]), 130.0, delta=3.0)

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

        daemon_ast = ast.parse((scripts_dir / "tts_daemon.py").read_text(encoding="utf-8"))
        worker_files: tuple[str, ...] | None = None
        for node in daemon_ast.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "_SYNC_FILES":
                worker_files = tuple(ast.literal_eval(node.value))
                break
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_SYNC_FILES" for t in node.targets):
                worker_files = tuple(ast.literal_eval(node.value))
                break
        self.assertIsNotNone(worker_files)
        self.assertEqual(tuple(fcp.RUNTIME_SYNC_MODULES), worker_files)


if __name__ == "__main__":
    unittest.main()
