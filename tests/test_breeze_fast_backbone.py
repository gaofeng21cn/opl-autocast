#!/usr/bin/env python3
"""Unit tests for Wave 3 `breeze_fast_backbone` & async resample overlap."""
from __future__ import annotations

import os
import sys
import threading
import time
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


class _FakeBackbone:
    def __init__(self) -> None:
        self.seen_flags: list[bool | None] = []
        self.weight = np.array([1.0, 2.0], dtype=np.float32)

    def forward(self, *args, **kwargs):
        del args
        self.seen_flags.append(kwargs.get("output_hidden_states"))
        return {"hidden_states": None if not kwargs.get("output_hidden_states") else ("all",)}


class _FakeModel:
    def __init__(self, *, output_hidden_states: bool = False, device: str = "cpu") -> None:
        self.backbone_model = _FakeBackbone()
        self.generation_config = types.SimpleNamespace(output_hidden_states=output_hidden_states)
        self.device = device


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


class TestBreezeFastBackbone(unittest.TestCase):
    def test_hook_only_strips_when_gen_cfg_false_preserves_when_true_and_uninstalls(self) -> None:
        model = _FakeModel(output_hidden_states=False)
        orig_w = model.backbone_model.weight.copy()
        orig_fwd = model.backbone_model.forward

        with mock.patch.dict(os.environ, {"OPL_BREEZE_FAST_BACKBONE": "hook_only"}):
            accel = bfb.install_fast_backbone(model)
        self.assertIsNotNone(accel)
        assert accel is not None
        self.assertEqual(accel.active_mode, "hook_only")

        out = model.backbone_model.forward(output_hidden_states=True)
        self.assertIsNone(out["hidden_states"])
        self.assertEqual(model.backbone_model.seen_flags, [False])
        self.assertEqual(accel.stats["stripped_hidden_states_calls"], 1)
        np.testing.assert_array_equal(model.backbone_model.weight, orig_w)

        # Explicitly requested output_hidden_states on generation_config stays preserved
        model.generation_config.output_hidden_states = True
        out2 = model.backbone_model.forward(output_hidden_states=True)
        self.assertEqual(out2["hidden_states"], ("all",))
        self.assertEqual(model.backbone_model.seen_flags[-1], True)
        self.assertEqual(accel.stats["preserved_hidden_states_calls"], 1)

        accel.uninstall()
        self.assertEqual(model.backbone_model.forward, orig_fwd)
        self.assertNotIn("forward", model.backbone_model.__dict__)
        out3 = model.backbone_model.forward(output_hidden_states=True)
        self.assertEqual(out3["hidden_states"], ("all",))

    def test_off_mode_returns_none(self) -> None:
        model = _FakeModel()
        with mock.patch.dict(os.environ, {"OPL_BREEZE_FAST_BACKBONE": "off"}):
            self.assertIsNone(bfb.install_fast_backbone(model))

    def test_auto_mode_promotes_compile_on_cuda_and_hook_only_on_non_cuda(self) -> None:
        with mock.patch.dict(os.environ, {"OPL_BREEZE_FAST_BACKBONE": "auto"}):
            self.assertEqual(bfb.resolve_fast_backbone_mode(is_cuda=True), "compile")
            self.assertEqual(bfb.resolve_fast_backbone_mode(is_cuda=False), "hook_only")

    def test_compile_mode_fail_open_to_hook_only_on_error(self) -> None:
        model = _FakeModel(device="cuda:0")
        fake_torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: True),
            compile=mock.Mock(side_effect=RuntimeError("inductor_boom")),
        )
        accel = bfb.install_fast_backbone(model, mode="compile", torch_mod=fake_torch)
        self.assertIsNotNone(accel)
        assert accel is not None
        self.assertEqual(accel.active_mode, "compile")

        fake_inp = types.SimpleNamespace(shape=(1, 1, 16))
        out = model.backbone_model.forward(
            inputs_embeds=fake_inp,
            past_key_values=object(),
            output_hidden_states=True,
        )
        self.assertIsNone(out["hidden_states"])
        self.assertEqual(accel.stats["compile_fallbacks"], 1)
        self.assertIn("inductor_boom", str(accel._compile_disabled_reason))
        accel.uninstall()

    def test_async_resample_overlap_preserves_order_and_propagates_errors(self) -> None:
        backend = object.__new__(tb.BreezeTTS2Backend)
        backend.max_batch_size = 2
        backend.device = "cpu"
        backend._logits_proc = None
        backend.audio_tokenizer = object()
        backend._lock = threading.RLock()
        backend._torch = types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: False),
            inference_mode=lambda: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: False),
        )
        backend._update_gen_cfg = lambda _m, _cfg: None
        backend._set_all_seeds = lambda _s: None
        backend._prepare_batch_inputs = lambda chunk, _mode: {"ids": [c["id"] for c in chunk]}

        events: list[str] = []

        def _fake_generate(*, ids, **_kwargs):
            events.append(f"gen_start:{','.join(ids)}")
            time.sleep(0.03)
            events.append(f"gen_end:{','.join(ids)}")
            return [_FakeTensor(np.full(120, float(i.replace("r", "")) + 1.0, dtype=np.float32)) for i in ids]

        def _fake_resample(w24_list):
            tag = int(round(float(w24_list[0][0])))
            events.append(f"res_start:{tag}")
            time.sleep(0.06)
            events.append(f"res_end:{tag}")
            return [np.full(240, float(w[0]) * 10.0, dtype=np.float32) for w in w24_list]

        backend.model = types.SimpleNamespace(generate=_fake_generate)
        backend._resample_w24_list_to_48k = _fake_resample

        reqs = [
            {"id": "r0", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "一二三四五六七八九十", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r1", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "你好", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r2", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "一二三四五六七八九十一二三四", "ref_audio_path": "a.wav", "ref_text": "ref"},
            {"id": "r3", "lang": "zh", "synthesis_mode": "single_turn", "tts_text": "谢谢", "ref_audio_path": "a.wav", "ref_text": "ref"},
        ]
        outs = backend.generate_batch_requests(reqs, preset="mid", seed=42, max_new_tokens=1100)
        self.assertEqual([float(o[0]) for o in outs], [10.0, 20.0, 30.0, 40.0])
        # Second GPU chunk must start before first CPU resample completes
        gen2_idx = next(i for i, e in enumerate(events) if e == "gen_start:r0,r2")
        res1_end_idx = next(i for i, e in enumerate(events) if e.startswith("res_end:"))
        self.assertLess(gen2_idx, res1_end_idx, f"Expected GPU/CPU overlap, got events={events}")

        def _boom_resample(_w24_list):
            raise RuntimeError("resample_boom")

        backend._resample_w24_list_to_48k = _boom_resample
        with self.assertRaisesRegex(RuntimeError, "resample_boom"):
            backend.generate_batch_requests(reqs, preset="mid", seed=42, max_new_tokens=1100)


if __name__ == "__main__":
    unittest.main()
