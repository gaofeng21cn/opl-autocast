#!/usr/bin/env python3
"""Unit tests for Breeze TTS 2 P0 (CFG fast depth), P1 (EN sentence split), and P2 (EN guard calibration)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "runtime/workbench/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import breeze_fast_depth as bfd  # noqa: E402
import fleet_cuda_pool as fcp  # noqa: E402
import render_narration as rn  # noqa: E402
import tts_daemon as td  # noqa: E402
import tts_worker as tw  # noqa: E402


def _make_fake_breeze_cfg_model(*, dtype_name: str = "bfloat16"):
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from transformers import DynamicCache

    dtype = getattr(torch, dtype_name)
    num_codebooks = 5
    vocab_size = 32
    codec_size = 24
    hidden_size = 16
    backbone_hidden_size = 24
    num_heads = 2
    num_kv_heads = 1
    head_dim = hidden_size // num_heads

    class _Cfg:
        def __init__(self) -> None:
            self.hidden_size = hidden_size
            self.backbone_hidden_size = backbone_hidden_size
            self.num_codebooks = num_codebooks
            self.vocab_size = vocab_size
            self.num_attention_heads = num_heads
            self.num_key_value_heads = num_kv_heads
            self.head_dim = head_dim
            self.num_hidden_layers = 2
            self.max_position_embeddings = num_codebooks + 2
            self.is_causal = True
            self.sliding_window = None
            self.attention_dropout = 0.0
            self._attn_implementation = "eager"
            self.layer_types = ["full_attention", "full_attention"]

        def get_text_config(self, decoder: bool = False):
            _ = decoder
            return self

    class _Layer(nn.Module):
        def __init__(self, idx: int) -> None:
            super().__init__()
            self.idx = idx
            self.q_proj = nn.Linear(hidden_size, num_heads * head_dim, bias=False)
            self.k_proj = nn.Linear(hidden_size, num_kv_heads * head_dim, bias=False)
            self.v_proj = nn.Linear(hidden_size, num_kv_heads * head_dim, bias=False)
            self.o_proj = nn.Linear(hidden_size, hidden_size, bias=False)
            self.norm = nn.LayerNorm(hidden_size)

        def forward(
            self,
            hidden_states,
            attention_mask=None,
            position_ids=None,
            past_key_values=None,
            use_cache=False,
            cache_position=None,
            position_embeddings=None,
        ):
            _ = (attention_mask, position_ids, position_embeddings)
            b, s, _ = hidden_states.shape
            x = self.norm(hidden_states)
            q = self.q_proj(x).view(b, s, num_heads, head_dim).transpose(1, 2)
            k = self.k_proj(x).view(b, s, num_kv_heads, head_dim).transpose(1, 2)
            v = self.v_proj(x).view(b, s, num_kv_heads, head_dim).transpose(1, 2)
            if use_cache and past_key_values is not None:
                k, v = past_key_values.update(k, v, self.idx, {"cache_position": cache_position})
            k_rep = k.repeat_interleave(num_heads // num_kv_heads, dim=1)
            v_rep = v.repeat_interleave(num_heads // num_kv_heads, dim=1)
            scores = torch.matmul(q, k_rep.transpose(-1, -2)) / (head_dim ** 0.5)
            kv_len = k_rep.shape[2]
            if attention_mask is not None:
                if attention_mask.dtype == torch.bool:
                    scores = scores.masked_fill(~attention_mask[..., :kv_len], float("-inf"))
                else:
                    scores = scores + attention_mask[..., :kv_len].to(scores.dtype)
            elif s > 1:
                cm = torch.triu(torch.ones(s, kv_len, dtype=torch.bool, device=x.device), diagonal=1)
                scores = scores.masked_fill(cm.unsqueeze(0).unsqueeze(0), float("-inf"))
            attn = F.softmax(scores.float(), dim=-1).to(v_rep.dtype)
            out = torch.matmul(attn, v_rep).transpose(1, 2).contiguous().view(b, s, hidden_size)
            return hidden_states + self.o_proj(out)

    class _Rotary(nn.Module):
        def forward(self, x, position_ids):
            _ = position_ids
            return (x, x)

    class _CodebooksHead(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.weight = nn.Parameter(torch.randn(num_codebooks - 1, hidden_size, vocab_size) * 0.1)

        def forward(self, hidden_states, cache_position=None):
            if cache_position is None:
                seq_len = hidden_states.shape[1]
                w = self.weight[torch.arange(seq_len, device=hidden_states.device)]
            else:
                w = self.weight[cache_position - 1]
            outs = [F.linear(hidden_states[:, i, :], w[i].T) for i in range(w.shape[0])]
            return torch.stack(outs, dim=1)

    class _DepthModel(nn.Module):
        def __init__(self, cfg: _Cfg) -> None:
            super().__init__()
            self.config = cfg
            self.embed_tokens = nn.Embedding(num_codebooks * vocab_size, backbone_hidden_size)
            self.inputs_embeds_projector = nn.Linear(backbone_hidden_size, hidden_size, bias=False)
            self.backbone_hidden_state_projector = None
            self.layers = nn.ModuleList([_Layer(0), _Layer(1)])
            self.norm = nn.LayerNorm(hidden_size)
            self.rotary_emb = _Rotary()

        def forward(self, input_ids, backbone_last_hidden_state=None, use_cache=False, **_kwargs):
            s = input_ids.shape[1]
            cache_pos = torch.arange(s, device=input_ids.device)
            offset = torch.clamp(cache_pos - 1, min=0) * vocab_size
            emb = self.embed_tokens(input_ids + offset)
            if backbone_last_hidden_state is not None:
                emb = emb.clone()
                emb[:, 0] = backbone_last_hidden_state
            h = self.inputs_embeds_projector(emb)
            pkv = DynamicCache() if use_cache else None
            for layer in self.layers:
                h = layer(h, past_key_values=pkv, use_cache=use_cache, cache_position=cache_pos)
            h = self.norm(h)
            return types.SimpleNamespace(last_hidden_state=h)

    class _DepthDecoder(nn.Module):
        def __init__(self, cfg: _Cfg) -> None:
            super().__init__()
            self.model = _DepthModel(cfg)
            self.codebooks_head = _CodebooksHead()
            self.generation_config = types.SimpleNamespace(do_sample=False, temperature=1.0, top_k=0, top_p=1.0)

        def forward(self, input_ids, backbone_last_hidden_state=None, use_cache=False, return_dict=True):
            _ = return_dict
            hs = self.model(input_ids=input_ids, backbone_last_hidden_state=backbone_last_hidden_state, use_cache=use_cache).last_hidden_state
            logits = self.codebooks_head(hs[:, 1:, :], cache_position=None)
            return types.SimpleNamespace(logits=logits)

        def generate(self, **kwargs):
            return kwargs["input_ids"]

    class _TopModel(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            d_cfg = _Cfg()
            self.device = torch.device("cpu")
            self.config = types.SimpleNamespace(
                num_codebooks=num_codebooks,
                depth_decoder_config=d_cfg,
                codec_config=types.SimpleNamespace(codebook_size=codec_size),
            )
            self.depth_decoder = _DepthDecoder(d_cfg)

        def _depth_decoder_generate_with_cfg(
            self,
            depth_decoder_input_ids,
            cond_backbone_hidden_state,
            uncond_backbone_hidden_state,
            cfg_scale,
        ):
            sequences = depth_decoder_input_ids
            for _step in range(self.config.num_codebooks - 1):
                c_out = self.depth_decoder(
                    input_ids=sequences,
                    backbone_last_hidden_state=cond_backbone_hidden_state,
                    use_cache=False,
                    return_dict=True,
                )
                u_out = self.depth_decoder(
                    input_ids=sequences,
                    backbone_last_hidden_state=uncond_backbone_hidden_state,
                    use_cache=False,
                    return_dict=True,
                )
                cl = c_out.logits[:, -1, :].float()
                ul = u_out.logits[:, -1, :].float()
                nxt = ul + cfg_scale * (cl - ul)
                nxt[..., codec_size:vocab_size] = float("-inf")
                tok = torch.argmax(nxt, dim=-1, keepdim=True)
                sequences = torch.cat([sequences, tok], dim=-1)
            return sequences

    torch.manual_seed(7)
    model = _TopModel().to(dtype=dtype)
    model.eval()
    return model, num_codebooks, codec_size, backbone_hidden_size


class TestBreezeCfgFastDepthAndEnOpt(unittest.TestCase):
    def test_sync_manifests_include_breeze_fast_depth_in_parity(self) -> None:
        self.assertIn("breeze_fast_depth.py", fcp.RUNTIME_SYNC_MODULES)
        self.assertIn("breeze_fast_depth.py", td._SYNC_FILES)
        self.assertEqual(tuple(fcp.RUNTIME_SYNC_MODULES), td._SYNC_FILES)

    def test_cfg_fast_depth_greedy_parity_hooks_and_bf16_integrity(self) -> None:
        try:
            import torch
        except ModuleNotFoundError:
            self.skipTest("torch not available")

        model, num_codebooks, codec_size, bb_h = _make_fake_breeze_cfg_model(dtype_name="bfloat16")
        orig_gen = model.depth_decoder.generate
        orig_cfg = model._depth_decoder_generate_with_cfg
        ref_outputs: dict[int, torch.Tensor] = {}
        inputs: dict[int, tuple[torch.Tensor, torch.Tensor, torch.Tensor]] = {}
        torch.manual_seed(19)
        for bsz in (1, 3, 5):
            inp = torch.stack([torch.zeros(bsz, dtype=torch.long), torch.randint(0, codec_size, (bsz,))], dim=-1)
            ch = torch.randn(bsz, bb_h, dtype=torch.bfloat16)
            uh = torch.randn(bsz, bb_h, dtype=torch.bfloat16)
            inputs[bsz] = (inp, ch, uh)
            with torch.inference_mode():
                ref_outputs[bsz] = orig_cfg(inp, ch, uh, cfg_scale=4.0)

        accel = bfd.PureBf16FastDepthDecoder(model, mode="static_loop", max_bucket_batch_size=8, torch_mod=torch)
        accel.install()
        try:
            self.assertIsNot(model.depth_decoder.generate, orig_gen)
            self.assertIsNot(model._depth_decoder_generate_with_cfg, orig_cfg)
            for bsz in (1, 3, 5):
                inp, ch, uh = inputs[bsz]
                with torch.inference_mode():
                    fast_out = model._depth_decoder_generate_with_cfg(
                        depth_decoder_input_ids=inp,
                        cond_backbone_hidden_state=ch,
                        uncond_backbone_hidden_state=uh,
                        cfg_scale=4.0,
                    )
                self.assertEqual(tuple(fast_out.shape), (bsz, num_codebooks + 1))
                self.assertTrue(
                    torch.equal(ref_outputs[bsz], fast_out),
                    f"CFG mismatch for B={bsz}:\nref={ref_outputs[bsz]}\nfast={fast_out}",
                )
            self.assertEqual(model.depth_decoder.codebooks_head.weight.dtype, torch.bfloat16)
            self.assertEqual(accel.stats["cfg_calls"], 3)
            self.assertEqual(accel.stats["cfg_static_runs"], 3)
            self.assertEqual(accel.stats["cfg_graph_fallbacks"], 0)
        finally:
            accel.uninstall()
        self.assertEqual(model.depth_decoder.generate, orig_gen)
        self.assertEqual(model._depth_decoder_generate_with_cfg, orig_cfg)

    def test_split_en_natural_sentences_and_gap_classification(self) -> None:
        beat = (
            "Why does your home blood pressure jump twenty points higher than five minutes ago? "
            "Nine times out of ten, the hidden culprit is not a broken artery — it is a wrist gadget, "
            "a full bladder, crossed legs, or a tight rolled-up sweater sleeve!"
        )
        pairs = rn.split_en_natural_sentences(beat, beat)
        self.assertIsNotNone(pairs)
        assert pairs is not None
        self.assertGreaterEqual(len(pairs), 2)
        self.assertEqual(pairs[0][0], "Why does your home blood pressure jump twenty points higher than five minutes ago?")

        # Short beat must NOT split
        short_en = "Normal blood pressure is below one twenty over eighty at home."
        self.assertIsNone(rn.split_en_natural_sentences(short_en, short_en))

        # Abbreviations & decimals must NOT split internally
        abbr_en = (
            "Dr. Mie checked U.S. guidelines vs. clinic logs, e.g. a reading of 185.5 over 98.2 at 8.5 a.m. in room 3. "
            "Wait five quiet minutes before repeating the cuff measurement on the exact same arm."
        )
        abbr_pairs = rn.split_en_natural_sentences(abbr_en, abbr_en)
        self.assertIsNotNone(abbr_pairs)
        assert abbr_pairs is not None
        self.assertEqual(len(abbr_pairs), 2)
        self.assertIn("Dr. Mie", abbr_pairs[0][0])
        self.assertIn("185.5", abbr_pairs[0][0])
        self.assertIn("e.g.", abbr_pairs[0][0])

        # Overlong single sentence (>= 32 words) splits on em-dash near midpoint
        em_en = (
            "Many patients swear their home cooking tastes bland and remarkably light every single evening at dinner time "
            "— yet twenty-four-hour urine sodium tests consistently reveal ten grams of hidden daily salt from sauces and soups."
        )
        em_pairs = rn.split_en_natural_sentences(em_en, em_en)
        self.assertIsNotNone(em_pairs)
        assert em_pairs is not None
        self.assertEqual(len(em_pairs), 2)

        # Kill switch disables splitting
        with mock.patch.dict(os.environ, {"OPL_EN_SENTENCE_SPLIT": "0"}):
            self.assertIsNone(rn.split_en_natural_sentences(beat, beat))

        # English vs Mandarin boundary gaps
        self.assertEqual(rn.classify_sub_boundary_gap_ms("End of sentence.", "breeze_tts_2", lang="en"), ("sentence_stop", 360))
        self.assertEqual(rn.classify_sub_boundary_gap_ms("Dr.", "breeze_tts_2", lang="en"), ("comma", 240))
        self.assertEqual(rn.classify_sub_boundary_gap_ms("句末停顿。", "breeze_tts_2", lang="zh"), ("sentence_stop", 480))

    def test_render_narration_splits_long_pure_en_beat_and_keeps_prompt_text(self) -> None:
        captured: list[dict] = []

        class _CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def do_GET(self) -> None:
                raw = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length") or "0")
                captured.append(json.loads(self.rfile.read(clen).decode("utf-8")))
                raw = b'{"ok":false,"detail":"sentinel_stop_after_capture"}'
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _CaptureHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td_s:
                root = Path(td_s)
                anc = root / "anchor.wav"
                anc.write_bytes(b"RIFFfake")
                nar_p = root / "narration.json"
                nar_p.write_text(
                    json.dumps(
                        {
                            "language": "en",
                            "style_id": "papercut_theatre_en",
                            "beats": [
                                {
                                    "id": "B01",
                                    "text": (
                                        "Why does your home blood pressure jump twenty points higher than five minutes ago? "
                                        "Nine times out of ten, the hidden culprit is not a broken artery — it is a wrist gadget, "
                                        "a full bladder, crossed legs, or a tight rolled-up sweater sleeve!"
                                    ),
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                fake_author = {
                    "voice": {
                        "preferred_backend_definition": "breeze_tts_2",
                        "reference_audio": str(anc),
                        "prompt_wav_path": str(anc),
                        "prompt_text": "中文锚点参考文本",
                        "language": "zh",
                        "direction": "Warm female narrator",
                    }
                }
                fake_backends = {
                    "audio": {
                        "breeze_tts_2": {
                            "definition": "breeze_tts_2",
                            "root": str(root),
                            "model_root": str(root),
                            "runtime_profile": {},
                        }
                    }
                }
                env_patch = {
                    "OPL_LOCAL_TTS_PORT": str(port),
                    "OPL_DISABLE_LOCAL_TTS_DAEMON": "0",
                    "OPL_TTS_NO_SUBPROCESS_FALLBACK": "1",
                }
                with (
                    mock.patch.object(rn, "load_author_profile", return_value=({}, fake_author)),
                    mock.patch.object(rn, "load_backend_profile", return_value=({}, fake_backends)),
                    mock.patch.object(rn, "select_audio_backend", return_value="breeze_tts_2"),
                    mock.patch.dict(os.environ, env_patch, clear=False),
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        rn.synthesize(root, nar_p, root / "out", skip_text_guard=True)
                    self.assertIn("sentinel_stop_after_capture", str(ctx.exception))

            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0].get("prompt_text"), "中文锚点参考文本")
            self.assertGreaterEqual(len(captured[0]["beats"]), 2)
            self.assertTrue(all(str(b.get("lang")).startswith("en") for b in captured[0]["beats"]))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_en_cross_lingual_guard_avoids_false_rescue_and_keeps_real_faults(self) -> None:
        anchor_med = 177.7
        anchor_stats = {"f0_med": 177.7, "intra_f0_span_st": 2.12, "spectral_tilt_db": -25.77, "timbre_vec": [0.0] * 16}
        prev_stats = {"f0_med": 177.9, "tail_f0_med": 140.0, "spectral_tilt_db": -30.20, "timbre_vec": [0.06] * 16}
        # Exact measured clean Dr. Mie EN beat acoustics from ws-4090
        measured_en = {
            "f0_med": 181.6,
            "f0_p98": 284.9,
            "pct_gt300": 1.0,
            "head_f0_med": 171.0,
            "tail_f0_med": 135.0,
            "intra_f0_span_st": 4.262,
            "spectral_tilt_db": -32.35,
            "timbre_vec": [0.081] * 16,  # dist ~0.324 vs anchor zeros
            "peak_abs": 0.72,
            "active_rms_db": -19.0,
            "p80_pause_db": -62.0,
        }
        en_lim = tw.resolve_f0_guard_limits(anchor_med, {}, synthesis_mode="cross_lingual_edit")
        self.assertEqual(en_lim["cross_lingual"], 1)
        self.assertEqual(en_lim["pace_guard"], 0)
        do_r, rsn = tw.needs_rescue_from_guard(measured_en, anchor_med, en_lim, prev_stats=prev_stats, anchor_stats=anchor_stats)
        self.assertFalse(do_r, f"Unexpected EN hard rescue: {rsn}")
        do_sr, sr_rsn = tw.needs_rescue_from_guard(
            measured_en, anchor_med, en_lim, prev_stats=prev_stats, anchor_stats=anchor_stats, strict_repair=True
        )
        self.assertFalse(do_sr, f"Unexpected EN strict_repair rescue: {sr_rsn}")

        # Genuine faults MUST still trigger rescue on EN
        for label, patch in [
            ("f0_oob", {"f0_med": 250.0}),
            ("adj_jump", {"f0_med": 225.0}),
            ("adj_tilt", {"spectral_tilt_db": -38.0}),
            ("clipping", {"peak_abs": 1.0}),
            ("pause_hiss", {"p80_pause_db": -34.0}),
        ]:
            triggered, _ = tw.needs_rescue_from_guard(
                {**measured_en, **patch}, anchor_med, en_lim, prev_stats=prev_stats, anchor_stats=anchor_stats
            )
            self.assertTrue(triggered, f"Expected EN rescue on genuine fault {label}")

        # Default Mandarin mode remains strict on anc_tilt/timbre
        zh_lim = tw.resolve_f0_guard_limits(anchor_med, {}, synthesis_mode="single_turn")
        self.assertEqual(zh_lim["cross_lingual"], 0)
        zh_sr, _ = tw.needs_rescue_from_guard(
            measured_en, anchor_med, zh_lim, prev_stats=prev_stats, anchor_stats=anchor_stats, strict_repair=True
        )
        self.assertTrue(zh_sr)

    def test_audit_episode_voice_consistency_uses_5_8_intra_cap_for_en_only(self) -> None:
        sr = 48000
        t = np.linspace(0, 1.5, int(sr * 1.5), endpoint=False, dtype=np.float32)
        wav = (0.15 * np.sin(2 * np.pi * 175.0 * t)).astype(np.float32)
        with tempfile.TemporaryDirectory() as td_s:
            import soundfile as sf

            td_p = Path(td_s)
            wav_p = td_p / "u.wav"
            sf.write(str(wav_p), wav, sr, subtype="PCM_16")
            fake_ac = {"f0_med": 175.0, "voiced_frames": 40, "voiced_duration_s": 1.4, "intra_f0_span_st": 5.3, "timbre_vec": [0.1] * 16}
            records_en = [{"id": f"B0{i}", "lang": "en", "text": "test", "audio": str(wav_p)} for i in (1, 2, 3)]
            records_zh = [{"id": f"B0{i}", "lang": "zh", "text": "测试", "audio": str(wav_p)} for i in (1, 2, 3)]
            with mock.patch.object(tw, "measure_waveform_acoustics", return_value=fake_ac):
                aud_en = rn.audit_episode_voice_consistency_v30(records_en, {}, {"language": "en", "runtime_profile": {}})
                aud_zh = rn.audit_episode_voice_consistency_v30(records_zh, {}, {"language": "zh", "runtime_profile": {}})
            self.assertTrue(aud_en["passed"])
            self.assertEqual(aud_en["tracks"]["default:en"]["caps"]["max_intra_span_st"], 5.8)
            self.assertFalse(aud_zh["passed"])
            self.assertLess(aud_zh["tracks"]["default:zh"]["caps"]["max_intra_span_st"], 5.3)


if __name__ == "__main__":
    unittest.main()
