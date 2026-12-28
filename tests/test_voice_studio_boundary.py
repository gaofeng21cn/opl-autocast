#!/usr/bin/env python3
"""AST static architectural boundary guard for `runtime/voice_studio/`."""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
VOICE_STUDIO_DIR = REPO_ROOT / "runtime" / "voice_studio"

FORBIDDEN_VISUAL_MODULES: frozenset[str] = frozenset({
    "paper_theatre",
    "opl_renderd",
    "compose_episode_cover",
    "anti_ppt_gate",
    "storyboard",
    "render_hybrid_episode",
    "render_bili_editorial_stage",
    "narrative_plate_studio",
})

FORBIDDEN_TOPLEVEL_HEAVY_IMPORTS: frozenset[str] = frozenset({
    "torch",
    "torchaudio",
    "librosa",
    "soundfile",
})


class TestVoiceStudioBoundary(unittest.TestCase):
    def test_voice_studio_package_exists(self) -> None:
        self.assertTrue(VOICE_STUDIO_DIR.is_dir(), f"Missing {VOICE_STUDIO_DIR}")
        expected = {
            "__init__.py",
            "script_cards.py",
            "ingest.py",
            "dialect_bootstrap.py",
            "audition.py",
            "conlang.py",
        }
        present = {p.name for p in VOICE_STUDIO_DIR.glob("*.py")}
        self.assertTrue(expected.issubset(present), f"Missing modules: {expected - present}")

    def test_zero_reverse_dependencies_on_visual_or_stage_modules(self) -> None:
        violations: list[str] = []
        for py_file in sorted(VOICE_STUDIO_DIR.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                imported_targets: list[str] = []
                if isinstance(node, ast.Import):
                    imported_targets.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        imported_targets.append(node.module)
                    imported_targets.extend(alias.name for alias in node.names)
                for target in imported_targets:
                    parts = {seg.strip().lower() for seg in target.replace("-", "_").split(".") if seg.strip()}
                    for banned in FORBIDDEN_VISUAL_MODULES:
                        if banned in parts or banned in target.lower().replace("-", "_"):
                            violations.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno} imports {target!r}")
        self.assertEqual(violations, [], f"Architectural boundary violations:\n" + "\n".join(violations))

    def test_zero_heavy_ml_imports_at_module_top_level(self) -> None:
        violations: list[str] = []
        for py_file in sorted(VOICE_STUDIO_DIR.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for stmt in tree.body:
                targets: list[str] = []
                if isinstance(stmt, ast.Import):
                    targets.extend(alias.name.split(".", 1)[0] for alias in stmt.names)
                elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                    targets.append(stmt.module.split(".", 1)[0])
                for root_mod in targets:
                    if root_mod in FORBIDDEN_TOPLEVEL_HEAVY_IMPORTS:
                        violations.append(f"{py_file.relative_to(REPO_ROOT)}:{stmt.lineno} top-level imports {root_mod!r}")
        self.assertEqual(violations, [], f"Heavy top-level imports detected:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
