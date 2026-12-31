#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"


class TestV4ProbabilisticProfiles(unittest.TestCase):
    def test_default_voice_and_stage_toml_profiles_load_and_override(self) -> None:
        if str(WB_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(WB_SCRIPTS))
        from workbench_core import probabilistic_profiles as pp

        v_doc = pp.load_voice_profiles()
        self.assertEqual(v_doc["schema"], "opl.autocast.voice_profiles.v4")
        v_def = pp.get_voice_defaults()
        self.assertAlmostEqual(v_def["target_lufs"], -16.5)
        self.assertAlmostEqual(v_def["anchor_max_pause_p12_dbfs"], -58.0)
        zh_prof = pp.get_named_voice_profile("breeze_zh_narration")
        self.assertEqual(zh_prof["tts_backend"], "breeze_tts_2")
        self.assertAlmostEqual(zh_prof["guidance_scale"], 1.0)

        s_doc = pp.load_stage_constraints()
        self.assertEqual(s_doc["schema"], "opl.autocast.stage_constraints.v4")
        self.assertEqual(pp.get_stage_section("canvas")["width"], 1280)
        self.assertEqual(pp.get_stage_section("typography")["subtitle_max_chars"], 30)

        with tempfile.TemporaryDirectory() as td:
            custom_stage = Path(td) / "custom_stage.toml"
            custom_stage.write_text(
                'schema = "opl.autocast.stage_constraints.v4"\nversion = "4.0.1"\n[typography]\nsubtitle_max_chars = 24\n',
                encoding="utf-8",
            )
            old_env = os.environ.get("OPL_STAGE_CONSTRAINTS_TOML")
            os.environ["OPL_STAGE_CONSTRAINTS_TOML"] = str(custom_stage)
            try:
                self.assertEqual(pp.get_stage_section("typography")["subtitle_max_chars"], 24)
            finally:
                if old_env is None:
                    os.environ.pop("OPL_STAGE_CONSTRAINTS_TOML", None)
                else:
                    os.environ["OPL_STAGE_CONSTRAINTS_TOML"] = old_env

    def test_v3_stage_primitives_imports_without_external_pythonpath(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        cp = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import importlib.util; spec = importlib.util.spec_from_file_location('v3sp', {str(WB_SCRIPTS / 'v3_stage_primitives.py')!r}); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); assert mod.VALID_STAGES == ('audio', 'srt', 'video', 'cover')",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)


    def test_flattened_standalone_tts_layout_resolves_profiles_and_fallback(self) -> None:
        import shutil
        with tempfile.TemporaryDirectory() as td:
            flat_dir = Path(td) / "standalone_tts_runtime"
            flat_wb = flat_dir / "workbench_core"
            flat_wb.mkdir(parents=True)
            for fname in ("__init__.py", "node_config.py", "probabilistic_profiles.py"):
                shutil.copy2(WB_SCRIPTS / "workbench_core" / fname, flat_wb / fname)
            shutil.copy2(WB_SCRIPTS / "voice_noise_guard.py", flat_dir / "voice_noise_guard.py")
            shutil.copy2(WB_SCRIPTS / "native_exec.py" if (WB_SCRIPTS / "native_exec.py").is_file() else WB_SCRIPTS / "workbench_core" / "native_exec.py", flat_wb / "native_exec.py")

            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "OPL_VOICE_PROFILES_TOML", "OPL_NODE_CONFIG")}
            env["OPL_NODE_CONFIG"] = str(Path(td) / "nonexistent_node.toml")
            cp_fb = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import voice_noise_guard as vng; assert vng.ANCHOR_MAX_PAUSE_P12_DBFS == -58.0",
                    str(flat_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_fb.returncode, 0, cp_fb.stderr)

            cfg_dir = flat_dir / "config"
            cfg_dir.mkdir()
            (cfg_dir / "voice_profiles.toml").write_text(
                'schema = "opl.autocast.voice_profiles.v4"\nversion = "4.0.0"\n[defaults]\nanchor_max_pause_p12_dbfs = -61.5\n',
                encoding="utf-8",
            )
            cp_cfg = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import voice_noise_guard as vng; assert vng.ANCHOR_MAX_PAUSE_P12_DBFS == -61.5",
                    str(flat_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_cfg.returncode, 0, cp_cfg.stderr)


    def test_flattened_standalone_tts_layout_resolves_profiles_and_fallback(self) -> None:
        import shutil
        with tempfile.TemporaryDirectory() as td:
            flat_dir = Path(td) / "standalone_tts_runtime"
            flat_wb = flat_dir / "workbench_core"
            flat_wb.mkdir(parents=True)
            for fname in ("__init__.py", "node_config.py", "probabilistic_profiles.py"):
                shutil.copy2(WB_SCRIPTS / "workbench_core" / fname, flat_wb / fname)
            shutil.copy2(WB_SCRIPTS / "voice_noise_guard.py", flat_dir / "voice_noise_guard.py")
            shutil.copy2(WB_SCRIPTS / "native_exec.py" if (WB_SCRIPTS / "native_exec.py").is_file() else WB_SCRIPTS / "workbench_core" / "native_exec.py", flat_wb / "native_exec.py")

            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "OPL_VOICE_PROFILES_TOML", "OPL_NODE_CONFIG")}
            env["OPL_NODE_CONFIG"] = str(Path(td) / "nonexistent_node.toml")
            cp_fb = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import voice_noise_guard as vng; assert vng.ANCHOR_MAX_PAUSE_P12_DBFS == -58.0",
                    str(flat_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_fb.returncode, 0, cp_fb.stderr)

            cfg_dir = flat_dir / "config"
            cfg_dir.mkdir()
            (cfg_dir / "voice_profiles.toml").write_text(
                'schema = "opl.autocast.voice_profiles.v4"\nversion = "4.0.0"\n[defaults]\nanchor_max_pause_p12_dbfs = -61.5\n',
                encoding="utf-8",
            )
            cp_cfg = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import voice_noise_guard as vng; assert vng.ANCHOR_MAX_PAUSE_P12_DBFS == -61.5",
                    str(flat_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cp_cfg.returncode, 0, cp_cfg.stderr)


if __name__ == "__main__":
    unittest.main()
