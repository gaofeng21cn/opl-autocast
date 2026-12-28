#!/usr/bin/env python3
"""Offline GPU-free unit tests for 0->1 Voice Studio onboarding (WP1, WP3, WP5)."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

try:
    import numpy as np  # type: ignore
    HAS_NUMPY = True
except ModuleNotFoundError:
    np = None  # type: ignore
    HAS_NUMPY = False

try:
    import yaml  # type: ignore
    HAS_YAML = True
except ModuleNotFoundError:
    yaml = None  # type: ignore
    HAS_YAML = False

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "runtime" / "workbench" / "scripts"
CTL_PATH = REPO_ROOT / "runtime" / "cli" / "opl_autocast_ctl.py"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from runtime.voice_studio import (  # noqa: E402
    audit_anchor_wav,
    bootstrap_dialect_primer,
    build_voice_audition_pack,
    denoise_with_deepfilternet3,
    generate_recording_script_card,
    ingest_host_recordings,
    score_dialect_primer_candidate,
)


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 48000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 32767.0 / 32768.0)
    pcm = np.round(clipped * 32768.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _synth_studio_dry_voice(
    duration_sec: float = 7.2,
    *,
    sr: int = 48000,
    f0_hz: float = 170.0,
    speech_amp: float = 0.34,
    floor_amp: float = 0.00012,
    high_sharp_boost: float = 0.0,
    sibilant_amp: float = 0.035,
) -> np.ndarray:
    """Create a realistic 48 kHz synthetic speech+pause waveform with controllable F0, SNR, and spectral bands."""
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    rng = np.random.default_rng(42)

    # Warm chest fundamental + 2nd harmonic (in 80-500 Hz) + gentle high sibilance (6-9 kHz)
    voiced = (
        0.72 * np.sin(2.0 * math.pi * f0_hz * t)
        + 0.24 * np.sin(2.0 * math.pi * (2.0 * f0_hz) * t)
        + high_sharp_boost * np.sin(2.0 * math.pi * 1250.0 * t)
        + sibilant_amp * np.sin(2.0 * math.pi * 7600.0 * t)
    )
    voiced = voiced / max(1e-6, float(np.max(np.abs(voiced)))) * speech_amp

    # Insert clean studio pauses at head, mid-sentence breath valleys, and tail (>= 20% pause frames)
    env = np.ones(n, dtype=np.float64)
    head = max(1, int(min(0.65, duration_sec * 0.10) * sr))
    tail = max(1, int(min(0.65, duration_sec * 0.10) * sr))
    env[:head] = 0.0
    env[-tail:] = 0.0
    mid_half = max(1, int(min(0.35, duration_sec * 0.05) * sr))
    mid0 = n // 2 - mid_half
    mid1 = n // 2 + mid_half
    if 0 < mid0 < mid1 < n:
        env[mid0:mid1] = 0.0

    noise = rng.normal(0.0, floor_amp, size=n)
    return (voiced * env + noise).astype(np.float32)


class TestVoiceStudioOnboarding(unittest.TestCase):
    def test_script_card_embeds_brand_and_stays_neutral(self) -> None:
        card = generate_recording_script_card(
            "host_a",
            "示例主播",
            brand_name="Dr. Lin",
            gender="female",
            include_dialects=True,
        )
        self.assertEqual(card["host_id"], "host_a")
        self.assertEqual(len(card["takes"]), 4)
        self.assertIn("Dr. Lin", card["takes"][0]["text"])
        self.assertNotIn("Dr. Lin", card["takes"][1]["text"])
        self.assertIn("Dr. Lin", card["takes"][2]["text"])
        self.assertIn("Dr. Lin", card["takes"][3]["text"])
        self.assertIn("无需额外录制", card["multilingual_note"])
        self.assertIn("breeze_host_a_01_storyteller_brand.wav", card["markdown"])

        fallback_card = generate_recording_script_card("host_b", "示例主播", brand_name=None, gender="male")
        self.assertIn("示例主播", fallback_card["takes"][0]["text"])
        self.assertEqual(fallback_card["gender"], "male")

    @unittest.skipUnless(HAS_NUMPY, "numpy required")
    def test_audit_anchor_wav_passes_healthy_and_intercepts_bad_anchors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)

            good_wav = td / "breeze_host_a_01_storyteller_brand.wav"
            raw_sig = _synth_studio_dry_voice(7.2, f0_hz=170.0, speech_amp=0.35, floor_amp=0.00010, sibilant_amp=0.04)
            _write_pcm16_wav(good_wav, raw_sig)
            rep_good = audit_anchor_wav(good_wav, raw_wav_path=good_wav)
            self.assertTrue(rep_good["passed"], f"Expected healthy WAV to pass: {rep_good}")
            self.assertGreaterEqual(rep_good["snr_db"], 38.0)
            self.assertEqual(rep_good["clipping_samples"], 0)
            self.assertGreaterEqual(rep_good["sibilance_retention_6_12k"], 95.0)

            noisy_wav = td / "breeze_host_a_noisy.wav"
            _write_pcm16_wav(noisy_wav, _synth_studio_dry_voice(7.0, speech_amp=0.18, floor_amp=0.015))
            rep_noisy = audit_anchor_wav(noisy_wav)
            self.assertFalse(rep_noisy["passed"])
            self.assertTrue(any("pause_floor_too_high" in f or "snr_too_low" in f for f in rep_noisy["failures"]))
            self.assertTrue(len(rep_noisy["suggestions"]) > 0)

            clipped_wav = td / "breeze_host_a_clipped.wav"
            clipped_sig = _synth_studio_dry_voice(7.0, speech_amp=1.25, floor_amp=0.0001)
            _write_pcm16_wav(clipped_wav, clipped_sig)
            rep_clip = audit_anchor_wav(clipped_wav)
            self.assertFalse(rep_clip["passed"])
            self.assertGreater(rep_clip["clipping_samples"], 0)
            self.assertTrue(any("clipping_or_hot_peak" in f for f in rep_clip["failures"]))

            short_wav = td / "breeze_host_a_short.wav"
            _write_pcm16_wav(short_wav, _synth_studio_dry_voice(2.4))
            rep_short = audit_anchor_wav(short_wav)
            self.assertFalse(rep_short["passed"])
            self.assertTrue(any("duration_out_of_range" in f for f in rep_short["failures"]))

            muffled_wav = td / "breeze_host_a_muffled.wav"
            _write_pcm16_wav(muffled_wav, _synth_studio_dry_voice(7.2, sibilant_amp=0.001))
            rep_muffled = audit_anchor_wav(muffled_wav, raw_wav_path=good_wav)
            self.assertFalse(rep_muffled["passed"])
            self.assertTrue(any("sibilance_over_suppressed" in f for f in rep_muffled["failures"]))

            # Unnormalized genuine iPhone dynamic range: p90 in [-28, -18), p10 in (-63, -60], SNR >= 38 dB -> pass with warnings
            iphone_wav = td / "breeze_host_a_iphone_raw.wav"
            _write_pcm16_wav(iphone_wav, _synth_studio_dry_voice(7.2, f0_hz=170.0, speech_amp=0.065, floor_amp=0.0005))
            rep_iphone = audit_anchor_wav(iphone_wav)
            self.assertTrue(rep_iphone["passed"], f"Expected unnormalized iPhone-range WAV to pass with warnings: {rep_iphone}")
            self.assertTrue(any("speech_level_slightly_low" in w for w in rep_iphone["warnings"]))

            too_quiet_wav = td / "breeze_host_a_too_quiet.wav"
            _write_pcm16_wav(too_quiet_wav, _synth_studio_dry_voice(7.2, f0_hz=170.0, speech_amp=0.025, floor_amp=0.00005))
            rep_quiet = audit_anchor_wav(too_quiet_wav)
            self.assertFalse(rep_quiet["passed"])
            self.assertTrue(any("speech_level_too_low" in f for f in rep_quiet["failures"]))

            high_floor_wav = td / "breeze_host_a_high_floor.wav"
            _write_pcm16_wav(high_floor_wav, _synth_studio_dry_voice(7.2, f0_hz=170.0, speech_amp=0.35, floor_amp=0.0015))
            rep_hf = audit_anchor_wav(high_floor_wav)
            self.assertFalse(rep_hf["passed"])
            self.assertTrue(any("pause_floor_too_high" in f for f in rep_hf["failures"]))

            for bad_name in (
                "voice_guide_01.wav",
                "yue_prosody_primer_host_a_warm_v1.wav",
                "voice_anchor_v1.wav",
                "cantonese_anchor_host_a.wav",
            ):
                bad_p = td / bad_name
                _write_pcm16_wav(bad_p, raw_sig)
                rep_syn = audit_anchor_wav(bad_p)
                self.assertFalse(rep_syn["passed"], f"Expected {bad_name} to fail anti-contamination gate")
                self.assertTrue(rep_syn["forbidden_synthetic_name"])
                self.assertIn("forbidden_synthetic_anchor_name", rep_syn["failures"])

    @unittest.skipUnless(HAS_NUMPY, "numpy required")
    def test_denoise_with_deepfilternet3_raises_helpful_error_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            in_wav = td / "raw.wav"
            _write_pcm16_wav(in_wav, _synth_studio_dry_voice(6.5))
            old_env = os.environ.pop("OPL_DEEPFILTER_BIN", None)
            try:
                with mock.patch("shutil.which", return_value=None), mock.patch(
                    "importlib.util.find_spec", return_value=None
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        denoise_with_deepfilternet3(in_wav, td / "out.wav")
                self.assertIn("--denoiser none", str(ctx.exception))
                self.assertIn("deepfilternet", str(ctx.exception).lower())
            finally:
                if old_env is not None:
                    os.environ["OPL_DEEPFILTER_BIN"] = old_env

    @unittest.skipUnless(HAS_NUMPY and HAS_YAML, "numpy and PyYAML required")
    def test_ingest_host_recordings_with_fake_ffmpeg_and_non_destructive_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            raw_dir = td / "raw_takes"
            out_dir = td / "anchors_out"
            author_yaml = td / "profiles" / "authors" / "host_a.yaml"
            author_yaml.parent.mkdir(parents=True, exist_ok=True)

            # Pre-populate author.yaml with custom unknown fields that MUST be preserved
            author_yaml.write_text(
                yaml.safe_dump(
                    {
                        "schema": "medical_video_author_profile/v1",
                        "profile_id": "host_a",
                        "display_name": "示例主播",
                        "custom_studio_field": {"keep_me": True, "revision": 7},
                        "persona": {"tone": ["warm", "rigorous"]},
                        "visual_identity": {"enabled": True, "character_reference": "assets/host_a_rig.png"},
                        "voice": {"mode": "edge", "custom_voice_note": "preserve_note"},
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

            for prefix in ("01_take", "02_take", "03_take", "04_take"):
                _write_pcm16_wav(raw_dir / f"{prefix}.wav", _synth_studio_dry_voice(7.0, f0_hz=172.0))

            # Create an offline fake ffmpeg stub that copies the 48k PCM16 input wav to the target output argument
            fake_ff = td / "fake_ffmpeg.sh"
            fake_ff.write_text(
                "#!/usr/bin/env bash\n"
                "set -e\n"
                "in_f=\"\"\n"
                "while [[ $# -gt 1 ]]; do\n"
                "  if [[ \"$1\" == \"-i\" ]]; then in_f=\"$2\"; shift 2; else shift; fi\n"
                "done\n"
                "cp \"$in_f\" \"$1\"\n",
                encoding="utf-8",
            )
            fake_ff.chmod(fake_ff.stat().st_mode | stat.S_IEXEC)

            res = ingest_host_recordings(
                raw_dir,
                out_dir,
                "host_a",
                "示例主播",
                "female",
                brand_name="Dr. Lin",
                denoiser="none",
                author_yaml_path=author_yaml,
                ffmpeg_bin=str(fake_ff),
            )
            self.assertTrue(res["ok"], f"Ingest failed: {res}")
            self.assertEqual(res["provenance"], "gen1_human_recording")
            self.assertEqual(res["denoiser"], "none")
            self.assertTrue((out_dir / "anchor_manifest.json").is_file())

            for slot_name in (
                "breeze_host_a_01_storyteller_brand.wav",
                "breeze_host_a_02_explainer_clean.wav",
                "breeze_host_a_03_standup_brand.wav",
                "breeze_host_a_04_dialogue_brand.wav",
            ):
                self.assertTrue((out_dir / slot_name).is_file())
                self.assertTrue((out_dir / slot_name).with_suffix(".txt").is_file())

            updated = yaml.safe_load(author_yaml.read_text(encoding="utf-8"))
            self.assertEqual(updated["custom_studio_field"], {"keep_me": True, "revision": 7})
            self.assertEqual(updated["visual_identity"]["character_reference"], "assets/host_a_rig.png")
            self.assertEqual(updated["voice"]["custom_voice_note"], "preserve_note")
            self.assertEqual(updated["voice"]["voice_engine"], "3.0.0")
            self.assertEqual(updated["voice"]["gender"], "female")
            self.assertTrue(updated["voice"]["reference_audio"].endswith("breeze_host_a_01_storyteller_brand.wav"))
            self.assertEqual(len(updated["voice"]["brand_anchor_pair"]), 2)

    @unittest.skipUnless(HAS_NUMPY, "numpy required")
    def test_dialect_primer_scoring_and_dual_slot_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            assets_dir = td / "anchors"
            slot1 = assets_dir / "breeze_host_a_01_storyteller_brand.wav"
            slot1_sig = _synth_studio_dry_voice(7.0, f0_hz=170.0)
            _write_pcm16_wav(slot1, slot1_sig)
            slot1_bytes_before = slot1.read_bytes()

            warm_cand = td / "warm.wav"
            _write_pcm16_wav(warm_cand, _synth_studio_dry_voice(6.5, f0_hz=168.0, high_sharp_boost=0.02))
            shrill_cand = td / "shrill.wav"
            _write_pcm16_wav(shrill_cand, _synth_studio_dry_voice(6.5, f0_hz=245.0, high_sharp_boost=0.85))

            s_warm = score_dialect_primer_candidate(warm_cand, target_gender="female")
            s_shrill = score_dialect_primer_candidate(shrill_cand, target_gender="female")
            self.assertTrue(s_warm["passed"], f"Expected warm candidate to pass: {s_warm}")
            self.assertFalse(s_shrill["passed"], f"Expected shrill candidate to fail: {s_shrill}")
            self.assertGreater(s_warm["score"], s_shrill["score"])

            def _fake_synth(*, text: str, out_wav: Path, seed: int, **kwargs) -> dict:
                # Make candidate index 2 (seed = 101 + 2*37 = 175) the warmest in-window voice
                if seed == 175:
                    sig = _synth_studio_dry_voice(6.8, f0_hz=170.0, high_sharp_boost=0.01)
                else:
                    sig = _synth_studio_dry_voice(6.8, f0_hz=240.0, high_sharp_boost=0.80)
                _write_pcm16_wav(out_wav, sig)
                return {"out_wav": str(out_wav)}

            def _fake_transcribe(_wav: Path) -> str:
                return "其实好多看似复杂嘅现象，只要我哋静落嚟一步步拆开底层逻辑，就会发现每一环都有迹可循。"

            boot = bootstrap_dialect_primer(
                "host_a",
                assets_dir,
                lang="yue",
                gender="female",
                candidates=4,
                synthesize_fn=_fake_synth,
                transcribe_fn=_fake_transcribe,
            )
            self.assertTrue(boot["ok"], f"Bootstrap failed: {boot}")
            self.assertEqual(boot["selected_candidate"]["seed"], 175)
            primer_wav = Path(boot["primer_wav_path"])
            primer_txt = Path(boot["primer_text_path"])
            self.assertEqual(primer_wav.name, "yue_prosody_primer_host_a_warm_v1.wav")
            self.assertTrue(primer_wav.is_file())
            self.assertTrue(primer_txt.is_file())
            # Slot 1 must remain byte-for-byte untouched
            self.assertEqual(slot1.read_bytes(), slot1_bytes_before)

            # Reject synthetic-only directory for Slot 1
            bad_assets = td / "bad_anchors"
            _write_pcm16_wav(bad_assets / "cantonese_anchor_v1.wav", slot1_sig)
            with self.assertRaises(ValueError):
                bootstrap_dialect_primer("host_a", bad_assets, synthesize_fn=_fake_synth)

    @unittest.skipUnless(HAS_NUMPY and HAS_YAML, "numpy and PyYAML required")
    def test_build_voice_audition_pack_and_configure_voice_guard(self) -> None:
        import configure_voice as cv

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            ws = td / "ws"
            (ws / "profiles" / "authors").mkdir(parents=True)
            (ws / "profiles" / "backends").mkdir(parents=True)
            (ws / "assets").mkdir(parents=True)

            clean_ref = ws / "assets" / "breeze_host_a_01_storyteller_brand.wav"
            _write_pcm16_wav(clean_ref, _synth_studio_dry_voice(6.8, f0_hz=170.0))

            author_file = ws / "profiles" / "authors" / "host_a.yaml"
            author_file.write_text(
                yaml.safe_dump(
                    {
                        "schema": "medical_video_author_profile/v1",
                        "profile_id": "host_a",
                        "display_name": "示例主播",
                        "voice": {
                            "mode": "reference",
                            "gender": "female",
                            "reference_audio": "assets/breeze_host_a_01_storyteller_brand.wav",
                        },
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

            aud_out = td / "audition_out"

            def _fake_aud_synth(*, lang: str, out_wav: Path, **kwargs) -> dict:
                _write_pcm16_wav(out_wav, _synth_studio_dry_voice(1.5, f0_hz=170.0))
                return {"out_wav": str(out_wav)}

            pack = build_voice_audition_pack(
                "host_a",
                author_file,
                aud_out,
                langs=("zh", "en", "yue", "ja", "sjn"),
                synthesize_fn=_fake_aud_synth,
            )
            self.assertTrue(pack["ok"])
            self.assertTrue(Path(pack["compare_wav_path"]).is_file())
            self.assertEqual(Path(pack["compare_wav_path"]).name, "00_audition_compare_host_a.wav")
            report_md = Path(pack["report_markdown_path"]).read_text(encoding="utf-8")
            self.assertIn("sjn", report_md)
            self.assertIn("cy-GB-NiaNeural", report_md)
            # 5 clips * 1.5s + 4 gaps * 0.6s = 9.9s
            self.assertAlmostEqual(pack["total_duration_sec"], 9.9, places=1)

            # Test configure_voice.py synthetic Slot-1 block
            self.assertTrue(cv.is_forbidden_synthetic_anchor_name("assets/yue_prosody_primer_host_a_warm_v1.wav"))
            self.assertTrue(cv.is_forbidden_synthetic_anchor_name("assets/voice_guide.wav"))
            self.assertTrue(cv.is_forbidden_synthetic_anchor_name("assets/cantonese_anchor.wav"))
            self.assertTrue(cv.is_forbidden_synthetic_anchor_name("assets/voice_anchor_v2.wav"))
            self.assertFalse(cv.is_forbidden_synthetic_anchor_name("assets/breeze_host_a_01_storyteller_brand.wav"))

            import shutil
            shutil.copyfile(
                REPO_ROOT / "runtime/workbench/templates/profiles/backend_profile.example.yaml",
                ws / "profiles" / "backends" / "default.yaml",
            )
            (ws / "workbench.yaml").write_text(
                yaml.safe_dump(
                    {
                        "schema": "medical_video_workbench/v2",
                        "active_profiles": {
                            "author": "profiles/authors/host_a.yaml",
                            "media_backends": "profiles/backends/default.yaml",
                        },
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            cfg_ok = cv.configure(ws, "reference")
            self.assertEqual(cfg_ok["voice_engine"], "3.0.0")

            bad_ref = ws / "assets" / "cantonese_anchor_bad.wav"
            _write_pcm16_wav(bad_ref, _synth_studio_dry_voice(6.0))
            bad_doc = yaml.safe_load(author_file.read_text(encoding="utf-8"))
            bad_doc["voice"]["reference_audio"] = "assets/cantonese_anchor_bad.wav"
            author_file.write_text(yaml.safe_dump(bad_doc, allow_unicode=True), encoding="utf-8")
            with self.assertRaises(ValueError):
                cv.configure(ws, "reference")

    def test_cli_voice_list_languages_and_script_card(self) -> None:
        cp_langs = subprocess.run(
            [os.path.abspath(sys.executable), str(CTL_PATH), "voice", "list-languages", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20.0,
            check=False,
        )
        self.assertEqual(cp_langs.returncode, 0, cp_langs.stderr)
        langs_doc = json.loads(cp_langs.stdout)
        native_codes = {item["lang"] for item in langs_doc["native_routes"]}
        self.assertTrue({"zh", "en", "yue"}.issubset(native_codes))
        self.assertGreaterEqual(len(langs_doc["polyglot_languages"]), 30)
        conlang_codes = {item["lang"] for item in langs_doc["conlang_proxies"]}
        self.assertTrue({"sjn", "qya"}.issubset(conlang_codes))

        cp_card = subprocess.run(
            [
                os.path.abspath(sys.executable),
                str(CTL_PATH),
                "voice",
                "script-card",
                "--host",
                "demo_host",
                "--name",
                "示例主播",
                "--brand",
                "Dr. Lin",
                "--gender",
                "female",
                "--json",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20.0,
            check=False,
        )
        self.assertEqual(cp_card.returncode, 0, cp_card.stderr)
        card_doc = json.loads(cp_card.stdout)
        self.assertEqual(card_doc["host_id"], "demo_host")
        self.assertEqual(len(card_doc["takes"]), 4)

    @unittest.skipUnless(HAS_NUMPY and HAS_YAML, "numpy and PyYAML required")
    def test_daemon_http_payload_contract_direction_and_yue_prompt_isolation(self) -> None:
        from runtime.voice_studio import audition as aud_mod
        from runtime.voice_studio import dialect_bootstrap as db_mod

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            ws = td / "ws"
            assets_dir = ws / "assets"
            assets_dir.mkdir(parents=True)
            slot1 = assets_dir / "breeze_host_a_01_storyteller_brand.wav"
            _write_pcm16_wav(slot1, _synth_studio_dry_voice(6.8, f0_hz=170.0))

            author_file = ws / "profiles" / "authors" / "host_a.yaml"
            author_file.parent.mkdir(parents=True)
            author_file.write_text(
                yaml.safe_dump(
                    {
                        "schema": "medical_video_author_profile/v1",
                        "profile_id": "host_a",
                        "display_name": "示例主播",
                        "voice": {
                            "mode": "reference",
                            "gender": "female",
                            "reference_audio": "assets/breeze_host_a_01_storyteller_brand.wav",
                            "prompt_text": "这是普通话锚点文本，严禁漏入无引子粤语请求。",
                        },
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

            # 1) dialect_bootstrap.py HTTP job must carry top-level direction + explicit empty prompt_text
            boot_jobs: list[dict] = []

            def _mock_boot_http(*, daemon_url: str, job_payload: dict, out_wav: Path, **kw) -> dict:
                boot_jobs.append(job_payload)
                _write_pcm16_wav(out_wav, _synth_studio_dry_voice(6.8, f0_hz=170.0, high_sharp_boost=0.01))
                return {"ok": True}

            with mock.patch.object(db_mod, "_synthesize_via_daemon_http", side_effect=_mock_boot_http):
                res_boot = bootstrap_dialect_primer("host_a", assets_dir, lang="yue", gender="female", candidates=1, dry_run=True)
            self.assertTrue(res_boot["ok"])
            self.assertEqual(len(boot_jobs), 1)
            self.assertTrue(str(boot_jobs[0].get("direction") or "").strip())
            self.assertEqual(boot_jobs[0].get("prompt_text"), "")

            # 2) audition.py without Slot-2 primer: yue MUST send empty prompt_text + non-empty top-level direction
            aud_jobs_no_primer: list[dict] = []

            def _mock_aud_http_no_primer(*, daemon_url: str, job_payload: dict, out_wav: Path, **kw) -> dict:
                aud_jobs_no_primer.append(job_payload)
                _write_pcm16_wav(out_wav, _synth_studio_dry_voice(1.5, f0_hz=170.0))
                return {"ok": True}

            with mock.patch.object(aud_mod, "_synthesize_via_daemon_http", side_effect=_mock_aud_http_no_primer):
                build_voice_audition_pack("host_a", author_file, td / "aud_no_primer", langs=("yue", "zh"))
            yue_no = next(j for j in aud_jobs_no_primer if j["language"] == "yue")
            zh_no = next(j for j in aud_jobs_no_primer if j["language"] == "zh")
            self.assertEqual(yue_no["prompt_text"], "")
            self.assertTrue(str(yue_no.get("direction") or "").strip())
            self.assertIn("普通话锚点文本", zh_no["prompt_text"])

            # 3) audition.py with Slot-2 primer: yue MUST send primer wav + primer text
            primer_wav = assets_dir / "yue_prosody_primer_host_a_warm_v1.wav"
            primer_txt = primer_wav.with_suffix(".txt")
            _write_pcm16_wav(primer_wav, _synth_studio_dry_voice(6.2, f0_hz=170.0))
            primer_txt.write_text("各位街坊今日一齐慢慢倾偈。", encoding="utf-8")

            aud_jobs_with_primer: list[dict] = []

            def _mock_aud_http_with_primer(*, daemon_url: str, job_payload: dict, out_wav: Path, **kw) -> dict:
                aud_jobs_with_primer.append(job_payload)
                _write_pcm16_wav(out_wav, _synth_studio_dry_voice(1.5, f0_hz=170.0))
                return {"ok": True}

            with mock.patch.object(aud_mod, "_synthesize_via_daemon_http", side_effect=_mock_aud_http_with_primer):
                build_voice_audition_pack("host_a", author_file, td / "aud_with_primer", langs=("yue",))
            self.assertEqual(len(aud_jobs_with_primer), 1)
            self.assertEqual(aud_jobs_with_primer[0]["prompt_text"], "各位街坊今日一齐慢慢倾偈。")
            self.assertEqual(Path(aud_jobs_with_primer[0]["prompt_wav_path"]).name, primer_wav.name)


if __name__ == "__main__":
    unittest.main()
