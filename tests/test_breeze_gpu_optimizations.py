#!/usr/bin/env python3
"""CPU/mock numerical equivalence & gate tests for Task A Breeze-TTS-2 GPU squeezing optimizations."""
from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import breeze_fast_backbone as bfb  # noqa: E402
import tts_backends as tb  # noqa: E402


class TestBreezeGpuOptimizations(unittest.TestCase):
    def test_reference_prefix_kv_cache_reuse_lru_and_isolation(self) -> None:
        cache = bfb.ReferencePrefixKVCache(max_entries=2)
        calls = 0

        def _compute():
            nonlocal calls
            calls += 1
            return (np.array([1.0, 2.0, 3.0], dtype=np.float32),)

        k1 = bfb.make_prefix_cache_key("sha_a", mtime_ns=100, speaker_tag="S0")
        k2 = bfb.make_prefix_cache_key("sha_b", mtime_ns=200, speaker_tag="S0")
        k3 = bfb.make_prefix_cache_key("sha_c", mtime_ns=300, speaker_tag="S1")

        v1, hit1 = cache.get_or_compute(k1, _compute)
        self.assertFalse(hit1)
        # Mutate returned array -> cached copy must remain untouched
        v1[0][0] = 99.0
        v1b, hit1b = cache.get_or_compute(k1, _compute)
        self.assertTrue(hit1b)
        self.assertEqual(calls, 1)
        np.testing.assert_allclose(v1b[0], np.array([1.0, 2.0, 3.0], dtype=np.float32))

        cache.get_or_compute(k2, _compute)
        # Touch k1 so k2 is evicted when k3 enters
        cache.get(k1)
        cache.get_or_compute(k3, _compute)
        self.assertIsNotNone(cache.get(k1))
        self.assertIsNone(cache.get(k2))
        self.assertEqual(cache.hits, 3)

    def test_backbone_cudagraph_switch_and_fail_open_on_error(self) -> None:
        with mock.patch.dict(os.environ, {"OPL_BREEZE_BACKBONE_CUDAGRAPH": "1"}):
            self.assertTrue(bfb.resolve_backbone_cudagraph_enabled(is_cuda=True))
            self.assertFalse(bfb.resolve_backbone_cudagraph_enabled(is_cuda=False))
        with mock.patch.dict(os.environ, {"OPL_BREEZE_BACKBONE_CUDAGRAPH": "0"}):
            self.assertFalse(bfb.resolve_backbone_cudagraph_enabled(is_cuda=True))

        calls = 0

        class _BB:
            def forward(self, **kwargs):
                nonlocal calls
                calls += 1
                return kwargs["inputs_embeds"]

        model = types.SimpleNamespace(
            backbone_model=_BB(),
            generation_config=types.SimpleNamespace(output_hidden_states=False),
            device="cuda:0",
        )

        # Simulate CUDA Graph capture failure -> safe fallback to eager forward
        fake_cuda = types.SimpleNamespace(
            is_available=lambda: True,
            synchronize=lambda device=None: None,
            CUDAGraph=mock.Mock(side_effect=RuntimeError("cg_capture_unsupported")),
        )
        fake_torch = types.SimpleNamespace(cuda=fake_cuda)
        accel = bfb.install_fast_backbone(model, mode="hook_only", torch_mod=fake_torch, cudagraph=True)
        assert accel is not None
        x = np.ones((1, 1, 8), dtype=np.float32)

        class _Inp:
            shape = (1, 1, 8)
            dtype = "float32"

            def clone(self):
                return self

        inp = _Inp()
        out1 = model.backbone_model.forward(inputs_embeds=inp, past_key_values=object(), cache_position=None)
        self.assertIs(out1, inp)
        self.assertEqual(accel.stats["cudagraph_fallbacks"], 1)
        # Subsequent call goes straight to eager without re-attempting broken graph capture
        out2 = model.backbone_model.forward(inputs_embeds=inp, past_key_values=object(), cache_position=None)
        self.assertIs(out2, inp)
        self.assertEqual(accel.stats["cudagraph_fallbacks"], 1)
        self.assertEqual(calls, 3)  # 1 warmup + 2 eager fallbacks
        accel.uninstall()

    def test_length_bucketed_mimi_decode_order_trim_and_fallback(self) -> None:
        batch_shapes: list[tuple[int, ...]] = []

        class _Tok:
            def decode_batch(self, batch_arr):
                batch_shapes.append(batch_arr.shape)
                return [arr.astype(np.float32).reshape(-1).repeat(4) for arr in batch_arr]

            def decode(self, seq):
                return np.asarray(seq, dtype=np.float32).reshape(-1).repeat(4)

        seqs = [
            np.array([[1, 2, 3, 4, 5, 6]], dtype=np.int64),
            np.array([[7, 8]], dtype=np.int64),
            np.array([[9, 10, 11]], dtype=np.int64),
            np.array([[12, 13, 14, 15, 16]], dtype=np.int64),
        ]
        outs = tb.decode_codec_tokens_bucketed(_Tok(), seqs, bucket_size=2, max_batch_size=8, samples_per_token=4)
        # Sorted buckets: [2, 3] (max 3) and [5, 6] (max 6) — minimal padding waste!
        self.assertEqual(batch_shapes, [(2, 1, 3), (2, 1, 6)])
        # Exact original order and trimmed unpadded lengths
        for i, seq in enumerate(seqs):
            np.testing.assert_allclose(outs[i], seq.astype(np.float32).reshape(-1).repeat(4))

        # Fail-open to per-item decode if batched decode fails
        class _BadTok:
            def decode_batch(self, _batch_arr):
                raise RuntimeError("oom_batch_decode")

            def decode(self, seq):
                return np.asarray(seq, dtype=np.float32).reshape(-1) * 2.0

        fb_outs = tb.decode_codec_tokens_bucketed(_BadTok(), seqs, bucket_size=2, max_batch_size=4)
        for i, seq in enumerate(seqs):
            np.testing.assert_allclose(fb_outs[i], seq.astype(np.float32).reshape(-1) * 2.0)

    def test_weight_only_quant_int8_fp8_pass_and_rollback_gate(self) -> None:
        try:
            import torch
            import torch.nn as nn
        except ImportError:
            self.skipTest("torch not installed")

        torch.manual_seed(0)
        lin = nn.Linear(16, 16, bias=False)
        orig_w = lin.weight.detach().clone()
        t = np.linspace(0, 0.2, 4800, endpoint=False, dtype=np.float32)
        clean_wave = 0.25 * np.sin(2 * np.pi * 220.0 * t)
        # Silence tail to verify p80 pause floor metric
        clean_wave[-1600:] = 0.0

        # 1) INT8 passes gate when distortion stays well above 37 dB SNR & quiet floor
        def _good_audio(m):
            err = float((m.weight.detach() - orig_w).abs().mean().item())
            return (clean_wave + err * 0.002 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)

        rep_ok = bfb.apply_weight_only_quant_with_gate(lin, mode="int8", verify_audio_fn=_good_audio, torch_mod=torch)
        self.assertTrue(rep_ok["ok"], rep_ok)
        self.assertEqual(rep_ok["active_mode"], "int8")
        self.assertFalse(rep_ok["rolled_back"])
        self.assertGreaterEqual(rep_ok["metrics"]["snr_db"], 37.0)
        self.assertLessEqual(rep_ok["metrics"]["p80_db"], -45.0)
        self.assertEqual(rep_ok["metrics"]["nans"], 0)

        # 2) FP8 rolls back verbatim when SNR < 37 dB or NaN occurs
        with torch.no_grad():
            lin.weight.copy_(orig_w)
        call_n = 0

        def _bad_audio(_m):
            nonlocal call_n
            call_n += 1
            if call_n == 1:
                return clean_wave
            noisy = clean_wave.copy()
            noisy[10] = float("nan")
            return noisy

        rep_rb = bfb.apply_weight_only_quant_with_gate(lin, mode="fp8", verify_audio_fn=_bad_audio, torch_mod=torch)
        self.assertFalse(rep_rb["ok"])
        self.assertTrue(rep_rb["rolled_back"])
        self.assertEqual(rep_rb["active_mode"], "none")
        self.assertTrue(torch.equal(lin.weight.detach(), orig_w))

        # 3) Low SNR (< 37 dB) also rolls back
        call_n = 0

        def _noisy_audio(_m):
            nonlocal call_n
            call_n += 1
            return clean_wave if call_n == 1 else (clean_wave + 0.1 * np.ones_like(clean_wave))

        rep_snr = bfb.apply_weight_only_quant_with_gate(lin, mode="int8", verify_audio_fn=_noisy_audio, torch_mod=torch)
        self.assertFalse(rep_snr["ok"])
        self.assertTrue(rep_snr["rolled_back"])
        self.assertTrue(torch.equal(lin.weight.detach(), orig_w))


if __name__ == "__main__":
    unittest.main()
