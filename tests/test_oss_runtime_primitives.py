from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
NATIVE_HELPERS = REPO_ROOT / "runtime" / "native_helpers"
for p in (str(WB_SCRIPTS), str(NATIVE_HELPERS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import audio_baseline  # noqa: E402
import chinese_prosody_lexicon  # noqa: E402
import narration_text_guard  # noqa: E402
import tts_daemon  # noqa: E402


class TestWave1ToWave3Primitives(unittest.TestCase):
    def test_retired_stacks_and_registries_physically_absent(self) -> None:
        retired_paths = [
            "contracts/animation_style_registry.json",
            "runtime/workbench/contracts/animation_style_registry.json",
            "runtime/workbench/templates/animation/animation_style_registry.json",
            "runtime/workbench/backends/h3",
            "runtime/workbench/scripts/remotion_runtime.mjs",
            "runtime/workbench/templates/animation/remotion_seek_host",
            "runtime/workbench/templates/animation/paper_theatre/src/remotion",
            "runtime/workbench/scripts/align_narration.py",
            "runtime/workbench/scripts/generate_edge_tts_narration.py",
            "runtime/opl-renderd/src/vello_bench.rs",
            "scripts/sync_med_autocast_core.py",
        ]
        for rel in retired_paths:
            self.assertFalse((REPO_ROOT / rel).exists(), f"Retired artifact still exists: {rel}")

        pkg = json.loads((REPO_ROOT / "runtime/workbench/package.json").read_text(encoding="utf-8"))
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        self.assertIn("playwright", deps)
        for banned in ("remotion", "@remotion/bundler", "@remotion/renderer", "react", "react-dom"):
            self.assertNotIn(banned, deps)

        motion_ts = (
            REPO_ROOT / "runtime/workbench/templates/animation/paper_theatre/src/kit/motion.ts"
        ).read_text(encoding="utf-8")
        self.assertNotIn('from "remotion"', motion_ts)

    def test_rule195_v2_clean_pack_and_unified_env_vars(self) -> None:
        import compliance_pack_loader as cpl
        self.assertFalse((REPO_ROOT / "compliance_packs/xiaohongshu_rule195.json").exists())
        _, _, _, data = cpl.load_rule195_pack_with_meta()
        raw = json.dumps(data, ensure_ascii=False)
        self.assertEqual(data["version"], "2026.12.30-rev2.2")
        self.assertNotIn("replacement_py", raw)
        self.assertLess(len(raw.encode("utf-8")), 20_000)

        tmp_dir_obj = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir_obj.cleanup)
        pack_path = Path(tmp_dir_obj.name) / "xiaohongshu_rule195.json"
        pack_path.write_text(raw, encoding="utf-8")

        old_r = os.environ.pop("OPL_RULE195_PACK_PATH", None)
        old_c = os.environ.pop("OPL_COMPLIANCE_PACK_PATH", None)
        try:
            os.environ["OPL_RULE195_PACK_PATH"] = str(pack_path)
            resolved_r = narration_text_guard.resolve_shared_compliance_pack_path()
            self.assertEqual(resolved_r, pack_path.resolve())
            loaded = narration_text_guard.load_shared_compliance_rules()
            self.assertEqual(loaded["version"], "2026.12.30-rev2.2")

            os.environ.pop("OPL_RULE195_PACK_PATH", None)
            os.environ["OPL_COMPLIANCE_PACK_PATH"] = str(pack_path)
            resolved_c = narration_text_guard.resolve_shared_compliance_pack_path()
            self.assertEqual(resolved_c, pack_path.resolve())
        finally:
            os.environ.pop("OPL_RULE195_PACK_PATH", None)
            os.environ.pop("OPL_COMPLIANCE_PACK_PATH", None)
            if old_r is not None:
                os.environ["OPL_RULE195_PACK_PATH"] = old_r
            if old_c is not None:
                os.environ["OPL_COMPLIANCE_PACK_PATH"] = old_c

        automaton = narration_text_guard.build_literal_automaton(["包治百病", "根治糖尿病"])
        self.assertIsNotNone(automaton)

    def test_chinese_prosody_cross_platform_lexicon_and_srt(self) -> None:
        src = (WB_SCRIPTS / "chinese_prosody_lexicon.py").read_text(encoding="utf-8")
        self.assertNotIn("CoreFoundation", src)
        self.assertNotIn("CFStringTokenizer", src)

        broken_commas_path = REPO_ROOT / "runtime/workbench/data/chinese_prosody_broken_commas.json"
        self.assertTrue(broken_commas_path.is_file())
        doc = json.loads(broken_commas_path.read_text(encoding="utf-8"))
        bmap = doc.get("mid_word_broken_comma_map", {})
        self.assertGreaterEqual(len(bmap), 966)
        loaded_map = chinese_prosody_lexicon.load_broken_comma_lexicon()
        self.assertEqual(len(loaded_map), len(bmap))
        self.assertEqual(chinese_prosody_lexicon.heal_tts_broken_commas("清晨高，血压需要复，查"), "清晨高血压需要复查")

        tokens = chinese_prosody_lexicon._segment_cjk_run("为什么血压会在清晨突然升高", set())
        self.assertTrue(isinstance(tokens, list) and len(tokens) >= 3)
        pinyin_str = chinese_prosody_lexicon.infer_numbered_pinyin("血压")
        self.assertTrue(isinstance(pinyin_str, str) and "XUE" in pinyin_str)

        srt_sample = "1\n00:00:00,000 --> 00:00:02,100\n清晨血压波动\n\n2\n00:00:02,200 --> 00:00:04,500\n需要连续监测\n"
        blocks = chinese_prosody_lexicon._parse_srt_blocks_for_audit(srt_sample)
        self.assertEqual(len(blocks), 2)
        self.assertIn("清晨血压波动", str(blocks[0]['text']))
        self.assertIn("需要连续监测", str(blocks[1]['text']))

    def test_audio_baseline_short_vs_long_loudness_and_seam_helpers(self) -> None:
        sr = 24000
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # 1) Short segment (< 4.2s): active-RMS -19.5 dBFS branch via level_beat()
            t_short = np.linspace(0, 1.8, int(sr * 1.8), endpoint=False)
            sig_short = (0.12 * np.sin(2 * np.pi * 220.0 * t_short) * 32767.0).astype(np.int16)
            short_wav = td_path / "short.wav"
            short_out = td_path / "short_norm.wav"
            with wave.open(str(short_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(sig_short.tobytes())

            res_short = audio_baseline.level_beat(short_wav, short_out)
            self.assertTrue(short_out.is_file())
            self.assertIsInstance(res_short, dict)

            # 2) Long segment (>= 4.2s): EBU R128 / pyloudnorm + pedalboard branch via level_beat() & normalize()
            t_long = np.linspace(0, 5.0, int(sr * 5.0), endpoint=False)
            sig_long = (0.15 * np.sin(2 * np.pi * 260.0 * t_long) * 32767.0).astype(np.int16)
            long_wav = td_path / "long.wav"
            long_out = td_path / "long_norm.wav"
            with wave.open(str(long_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(sig_long.tobytes())

            res_long = audio_baseline.level_beat(long_wav, long_out)
            self.assertTrue(long_out.is_file())
            self.assertIsInstance(res_long, dict)

        # Verify PR #52 valley/bleed/seam exports remain intact
        for fn_name in (
            "snap_trim_end_to_silence_valley",
            "verify_trim_tail_no_speech_bleed",
            "verify_audio_seam_continuity",
        ):
            self.assertTrue(hasattr(audio_baseline, fn_name), fn_name)

    def test_tts_daemon_gpu_telemetry_helper(self) -> None:
        info = tts_daemon._query_gpu_telemetry(set(), device="mps")
        self.assertIsInstance(info, dict)
        self.assertIn("cpu_load1", info)


if __name__ == "__main__":
    unittest.main()
