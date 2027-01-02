#!/usr/bin/env python3
"""Regression tests for paper_project exception alias and atomic timeline writes."""
from __future__ import annotations

import builtins
import dis
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_episode_timelines as bet  # noqa: E402
import paper_project as pp  # noqa: E402
from workbench_core.native_exec import NativeCommandError  # noqa: E402


class TestPaperProjectAndTimelines(unittest.TestCase):
    def test_paper_project_has_no_undefined_globals(self) -> None:
        src = (SCRIPTS_DIR / "paper_project.py").read_text(encoding="utf-8")
        co_root = compile(src, str(SCRIPTS_DIR / "paper_project.py"), "exec")
        missing: list[tuple[str, int, str]] = []

        def _walk(co):
            for ins in dis.get_instructions(co):
                if ins.opname == "LOAD_GLOBAL":
                    nm = ins.argval
                    if nm not in vars(pp) and nm not in vars(builtins):
                        lineno = ins.positions.lineno if ins.positions and ins.positions.lineno else 0
                        missing.append((co.co_name, lineno, nm))
            for c in co.co_consts:
                if hasattr(c, "co_code"):
                    _walk(c)

        _walk(co_root)
        self.assertEqual(missing, [])

    def test_archive_mix_audio_catches_native_command_error_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            audio = base / "mix.wav"
            # Minimal valid RIFF header so the flac branch is entered.
            audio.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00" + b"\x00" * 28)
            history = base / "history"
            history.mkdir()
            with (
                mock.patch.object(shutil, "which", return_value="/usr/bin/flac"),
                mock.patch.object(pp, "_v4_run_cmd", side_effect=NativeCommandError(["flac"], 1)),
            ):
                name, meta = pp._archive_mix_audio(audio, history)
            self.assertEqual(name, "audio.wav")
            self.assertEqual((history / "audio.wav").read_bytes(), audio.read_bytes())
            self.assertEqual(meta["sha256"], pp.sha(audio))

    def test_atomic_write_text_and_write_srt_leave_no_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            plan = base / "production_plan.yaml"
            bet._atomic_write_text(plan, "schema: video_production_plan/v2\n")
            self.assertEqual(plan.read_text(encoding="utf-8"), "schema: video_production_plan/v2\n")
            srt = base / "audio/local_voice/narration.srt"
            bet.write_srt([{"start": 0.0, "end": 1.2, "text": "hello"}], srt)
            self.assertIn("hello", srt.read_text(encoding="utf-8"))
            self.assertEqual(list(base.rglob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
