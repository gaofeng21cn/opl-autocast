#!/usr/bin/env python3
"""Regression tests for Breeze TTS 2 P0-P2 throughput optimizations."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import tts_backends as tb  # noqa: E402
import tts_daemon as td  # noqa: E402
import tts_worker as tw  # noqa: E402


class _FakeTensor:
    def __init__(self, arr: np.ndarray) -> None:
        self._arr = arr

    def detach(self) -> _FakeTensor:
        return self

    def float(self) -> _FakeTensor:
        return self

    def cpu(self) -> _FakeTensor:
        return self

    def numpy(self) -> np.ndarray:
        return self._arr


class TestBreezeP0P2ThroughputOpt(unittest.TestCase):
    def test_dynamic_max_new_tokens_scales_with_12_5hz_units(self) -> None:
        short_cap = tb.compute_dynamic_breeze_max_new_tokens(8.0, hard_cap=1100, mode="single_turn")
        mid_cap = tb.compute_dynamic_breeze_max_new_tokens(22.0, hard_cap=1100, mode="single_turn")
        long_cap = tb.compute_dynamic_breeze_max_new_tokens(200.0, hard_cap=1100, mode="single_turn")
        en_cap = tb.compute_dynamic_breeze_max_new_tokens(20.0, hard_cap=1100, mode="cross_lingual_edit")
        self.assertEqual(short_cap, 120)
        self.assertEqual(mid_cap, 184)
        self.assertEqual(long_cap, 1100)
        self.assertEqual(en_cap, 200)
        with mock.patch.dict(os.environ, {"OPL_BREEZE_DYNAMIC_TOKEN_CAP": "0"}):
            self.assertEqual(tb.compute_dynamic_breeze_max_new_tokens(5.0, hard_cap=1100), 1100)

    def test_generate_batch_requests_buckets_by_length_and_restores_order(self) -> None:
        backend = object.__new__(tb.BreezeTTS2Backend)
        backend.max_batch_size = 2
        backend.device = "cpu"
        backend._logits_proc = None
        backend.audio_tokenizer = object()
        import threading
        backend._lock = threading.RLock()
        seen_calls: list[tuple[list[str], int]] = []

        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: False),
            inference_mode=lambda: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: False),
        )
        backend._torch = fake_torch
        backend._update_gen_cfg = lambda _m, _cfg: None
        backend._set_all_seeds = lambda _s: None
        backend._prepare_batch_inputs = lambda chunk, _mode: {"ids": [c["id"] for c in chunk]}

        def _fake_generate(*, ids, max_new_tokens, **_kwargs):
            seen_calls.append((list(ids), int(max_new_tokens)))
            return [_FakeTensor(np.full(240, 0.1 * (float(i.replace("r", "")) + 1.0), dtype=np.float32)) for i in ids]

        backend.model = types.SimpleNamespace(generate=_fake_generate)
        reqs = [
            {"id": "r0", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "一二三四五六七八九十一二三四五六七八九十", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r1", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "你好", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r2", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "这是一个非常非常长长长长长长长长长长长长长长长长长长的句子", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r3", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "谢谢啊", "ref_audio_path": "a.wav", "ref_text": "ref"},
        ]
        outs = backend.generate_batch_requests(reqs, preset="mid", seed=42, max_new_tokens=1100)
        # Sorted order: r1 (short), r3 (short) in chunk 1; r0 (mid), r2 (long) in chunk 2
        self.assertEqual(seen_calls[0][0], ["r1", "r3"])
        self.assertEqual(seen_calls[1][0], ["r0", "r2"])
        self.assertLess(seen_calls[0][1], seen_calls[1][1])
        self.assertEqual(len(outs), 4)
        # Restored to original index order
        self.assertAlmostEqual(float(np.median(outs[0])), 0.1, places=2)
        self.assertAlmostEqual(float(np.median(outs[1])), 0.2, places=2)
        self.assertAlmostEqual(float(np.median(outs[2])), 0.3, places=2)
        self.assertAlmostEqual(float(np.median(outs[3])), 0.4, places=2)

    def test_worker_defaults_single_turn_n1_two_turn_n2_and_pre_rescue(self) -> None:
        sr = 48000
        t = np.linspace(0, 1.0, sr, endpoint=False, dtype=np.float32)
        clean_wav = (0.15 * np.sin(2 * np.pi * 150.0 * t)).astype(np.float32)
        high_wav = (0.15 * np.sin(2 * np.pi * 250.0 * t)).astype(np.float32)
        call_log: list[tuple[str, int, str]] = []

        class _FakeBackend:
            sample_rate = sr

            def generate_batch_requests(self, reqs, *, preset="mid", seed=42, max_new_tokens=1100):
                mode = reqs[0]["synthesis_mode"]
                call_log.append((mode, len(reqs), str(preset)))
                if mode == "single_turn" and str(preset) == "tight":
                    return [clean_wav for _ in reqs]
                if mode == "single_turn" and len(reqs) == 2:
                    # Wave-0: beat 0 good (150Hz), beat 1 high (250Hz) triggers rescue!
                    return [clean_wav, high_wav]
                if mode == "single_turn" and len(reqs) == 2:
                    return [high_wav, high_wav]
                return [clean_wav for _ in reqs]

        # Test explicit rescue + pre-rescue flow on single_turn (2 beats)
        call_counter = {"n": 0}

        class _SeqBackend:
            sample_rate = sr

            def generate_batch_requests(self, reqs, *, preset="mid", seed=42, max_new_tokens=1100):
                call_counter["n"] += 1
                mode = reqs[0]["synthesis_mode"]
                call_log.append((mode, len(reqs), str(preset)))
                if call_counter["n"] == 1:
                    return [clean_wav, high_wav]  # Wave-0 N=1
                if call_counter["n"] == 2:
                    return [high_wav, high_wav]   # Primary rescue N=2 still fails adj jump
                return [clean_wav, clean_wav]     # Tight pre-rescue N=2 fixes it!

        with tempfile.TemporaryDirectory() as td_s:
            td_p = Path(td_s)
            ref_wav = td_p / "ref.wav"
            import soundfile as sf
            sf.write(str(ref_wav), clean_wav, sr, subtype="PCM_16")
            job = {
                "seed": 42,
                "runtime_root": td_s,
                "prompt_wav_path": str(ref_wav),
                "prompt_text": "参考文本",
                "runtime_profile": {"f0_guard": True, "f0_max_adj_jump_semitones": 3.0},
                "beats": [
                    {"id": "B01", "key": "k1", "text": "你好世界测试", "output": str(td_p / "k1.wav")},
                    {"id": "B02", "key": "k2", "text": "第二句测试音高", "output": str(td_p / "k2.wav")},
                ],
            }
            with mock.patch.dict(os.environ, {"OPL_BREEZE_BEST_OF_N": "1", "OPL_BREEZE_TWO_TURN_BEST_OF_N": "2", "OPL_BREEZE_RESCUE_N": "2"}):
                rep = tw.synthesize_job_with_backend(_SeqBackend(), job, runtime_root=td_p)
            self.assertTrue(rep["ok"])
            self.assertEqual(call_log, [("single_turn", 2, "mid"), ("single_turn", 2, "mid"), ("single_turn", 2, "tight")])
            # After tight pre-rescue, beat 2 should have 0 penalty!
            self.assertEqual(rep["beats"][1]["penalty"], 0.0)

    def test_daemon_config_override_and_polyglot_slot_affinity(self) -> None:
        with tempfile.TemporaryDirectory() as td_s:
            rt = Path(td_s)
            (rt / "daemon_config.json").write_text(
                json.dumps({"max_workers": 2, "max_batch_size": 16, "best_of_n": 1, "unknown_future_key": "ok"}),
                encoding="utf-8",
            )
            ov = td._load_daemon_tuning_override(rt)
            self.assertEqual(ov["max_workers"], 2)
            self.assertEqual(ov["max_batch_size"], 16)
            self.assertEqual(ov["best_of_n"], 1)

            pool = td.BreezeWorkerPool(
                runtime_root=rt,
                model_root=rt,
                worker_py=Path(td_s) / "w.py",
                venv_py=Path(sys.executable),
                max_workers=2,
                max_batch_size=16,
                idle_unload_sec=60,
                max_temp_c=82,
                soft_throttle_temp_c=79,
                soft_resume_temp_c=74,
                runs_ttl_hours=1,
                runs_max_gib=1,
                device="mps",
                worker_env_overrides={"OPL_BREEZE_BEST_OF_N": "1"},
                polyglot_slot_id=0,
            )
            try:
                fake_proc0 = mock.MagicMock()
                fake_proc0.poll.return_value = None
                fake_proc0.pid = 1001
                fake_proc1 = mock.MagicMock()
                fake_proc1.poll.return_value = None
                fake_proc1.pid = 1002
                s0 = td.WorkerSlot(0, fake_proc0, td._compute_runtime_manifest(rt)[2])
                s1 = td.WorkerSlot(1, fake_proc1, td._compute_runtime_manifest(rt)[2])
                s1.inflight = 0
                s0.inflight = 0
                pool._slots = [s1, s0]
                # Even though s1 is listed first, prefer_slot_id=0 MUST return s0!
                chosen, spawned = pool.acquire_slot(wait_timeout=0.5, prefer_slot_id=0)
                self.assertFalse(spawned)
                self.assertEqual(chosen.slot_id, 0)
                pool.release_slot(chosen)
            finally:
                pool._stop.set()

    def test_needs_rescue_decouples_ranking_from_hard_trigger(self) -> None:
        anchor_med = 127.0
        anchor_stats = {"f0_med": 127.0, "intra_f0_span_st": 6.6, "spectral_tilt_db": -14.0}
        prev_stats = {"f0_med": 125.0, "tail_f0_med": 100.0, "spectral_tilt_db": -13.5}
        limits = tw.resolve_f0_guard_limits(anchor_med, {"f0_max_retries": 3})

        # 1. Expressive clean beat: flags score_f0_guard (>0), MUST NOT trigger hard Rescue
        clean_expressive = {
            "f0_med": 145.3,  # +2.60st vs prev (125Hz), +2.33st vs anchor (127Hz)
            "f0_p98": 260.0,  # > 198.4Hz ranking cap
            "pct_gt300": 2.0,
            "head_f0_med": 129.7,  # seam_jump ~4.5st vs prev tail 100Hz
            "tail_f0_med": 118.0,
            "intra_f0_span_st": 5.8,  # > 4.5st ranking cap, well below anchor-aware 6.80st
            "spectral_tilt_db": -18.8,  # 4.8dB tilt delta vs anchor
            "peak_abs": 0.85,
            "active_rms_db": -18.0,
            "p80_pause_db": -62.0,
        }
        pen, rank_reasons = tw.score_f0_guard(clean_expressive, anchor_med, limits, prev_stats=prev_stats, anchor_stats=anchor_stats)
        self.assertGreater(pen, 0.0)
        self.assertTrue(rank_reasons)
        do_rescue, hard_reasons = tw.needs_rescue_from_guard(clean_expressive, anchor_med, limits, prev_stats=prev_stats, anchor_stats=anchor_stats)
        self.assertFalse(do_rescue, f"Unexpected hard rescue: {hard_reasons}")

        # 2. strict_repair=True honors score_f0_guard strictly
        strict_rescue, strict_reasons = tw.needs_rescue_from_guard(
            clean_expressive, anchor_med, limits, prev_stats=prev_stats, anchor_stats=anchor_stats, strict_repair=True
        )
        self.assertTrue(strict_rescue)
        self.assertEqual(strict_reasons, rank_reasons)

        # 3. Genuine faults MUST trigger Rescue
        base_ok = dict(clean_expressive, f0_med=128.0, f0_p98=190.0, pct_gt300=0.0, intra_f0_span_st=3.2, spectral_tilt_db=-14.0)
        fault_cases = [
            ("oob_high", {**base_ok, "f0_med": 170.0}, anchor_stats),
            ("adj_jump", {**base_ok, "f0_med": 155.0}, anchor_stats),  # +3.72st vs prev 125Hz
            ("intra_vs_66_anchor", {**base_ok, "intra_f0_span_st": 7.2}, anchor_stats),
            ("intra_vs_36_anchor", {**base_ok, "intra_f0_span_st": 5.0}, {"f0_med": 127.0, "intra_f0_span_st": 3.6, "spectral_tilt_db": -14.0}),
            ("pause_hiss", {**base_ok, "p80_pause_db": -35.0}, anchor_stats),
            ("clipping", {**base_ok, "peak_abs": 1.0}, anchor_stats),
            ("male_falsetto", {**base_ok, "pct_gt300": 15.0}, anchor_stats),
        ]
        for label, bad_stats, anc_s in fault_cases:
            triggered, rsn = tw.needs_rescue_from_guard(bad_stats, anchor_med, limits, prev_stats=prev_stats, anchor_stats=anc_s)
            self.assertTrue(triggered, f"Expected hard rescue for {label}, got False (reasons={rsn})")


if __name__ == "__main__":
    unittest.main()
