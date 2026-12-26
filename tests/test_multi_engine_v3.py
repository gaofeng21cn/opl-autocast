#!/usr/bin/env python3
"""End-to-end automated unit & integration tests for Multi-Engine Animation Platform v3.0."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
WB_SCRIPTS = REPO_ROOT / "runtime" / "workbench" / "scripts"
SHARED_DIR = REPO_ROOT / "runtime" / "engines" / "shared"
for _p in (WB_SCRIPTS, SHARED_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from engine_registry import check_capability, discover_engines  # noqa: E402
import render_hybrid_episode as rhe  # noqa: E402
import renderd_cluster_client as rcc  # noqa: E402
import theme_tokens as tt  # noqa: E402
import validate_paper_theatre_storyboard as vpts  # noqa: E402


def _find_node_bin() -> str:
    hb = Path("/opt/homebrew/bin/node")
    if hb.is_file():
        return str(hb)
    return "node"


def _read_framed_rgba_stream(raw: bytes, width: int, height: int) -> list[tuple[int, bytes]]:
    frame_bytes = width * height * 4
    stride = 4 + frame_bytes
    if len(raw) % stride != 0:
        raise AssertionError(f"Invalid raw_rgba_stream length {len(raw)} for stride {stride}")
    out: list[tuple[int, bytes]] = []
    for off in range(0, len(raw), stride):
        fid = struct.unpack_from("<I", raw, off)[0]
        out.append((fid, raw[off + 4 : off + stride]))
    return out


class _DummySlotHandle:
    def close(self) -> None:
        pass


class MultiEngineV3Tests(unittest.TestCase):
    def test_01_path_sandbox_blocks_traversal_symlink_and_absolute_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_v3_sbx_") as td:
            outside_file = Path(td) / "outside_secret.py"
            outside_file.write_text("SECRET = 1\n", encoding="utf-8")

            proj = Path(td) / "episode_proj"
            (proj / "preproduction" / "scenes").mkdir(parents=True)
            valid_py = proj / "preproduction" / "scenes" / "valid_mech.py"
            valid_py.write_text("class S: pass\n", encoding="utf-8")
            esc_link = proj / "preproduction" / "scenes" / "escape_link.py"
            os.symlink(outside_file, esc_link)

            manim_dir = REPO_ROOT / "runtime" / "engines" / "manim_mechanism"
            resolved_ok = tt.resolve_sandboxed_script_path(
                "preproduction/scenes/valid_mech.py",
                proj,
                manim_dir,
                allowed_suffixes=(".py",),
            )
            self.assertEqual(resolved_ok, valid_py.resolve())

            resolved_tpl = tt.resolve_sandboxed_script_path(
                "circadian_phase_shift.py",
                proj,
                manim_dir,
                allowed_suffixes=(".py",),
            )
            self.assertEqual(resolved_tpl, (manim_dir / "templates" / "circadian_phase_shift.py").resolve())

            for bad_ref in (
                "../outside_secret.py",
                "preproduction/../../outside_secret.py",
                "/etc/passwd",
                "~/leak.py",
                "C:\\Windows\\System32\\cmd.exe",
                "preproduction/scenes/escape_link.py",
            ):
                with self.assertRaises(tt.SandboxPathError, msg=f"Failed to block {bad_ref}"):
                    tt.resolve_sandboxed_script_path(bad_ref, proj, manim_dir)

            # Verify Node ESM sandbox parity
            node_bin = _find_node_bin()
            esm_url = (SHARED_DIR / "theme_tokens.mjs").as_uri()
            cp = subprocess.run(
                [
                    node_bin,
                    "--input-type=module",
                    "-e",
                    f"import {{ resolveSandboxedScriptPath }} from {json.dumps(esm_url)};"
                    f"const ok = resolveSandboxedScriptPath('preproduction/scenes/valid_mech.py', {json.dumps(str(proj))});"
                    f"let blocked = 0;"
                    f"for (const b of ['../outside_secret.py', '/etc/passwd', 'preproduction/scenes/escape_link.py']) {{"
                    f"  try {{ resolveSandboxedScriptPath(b, {json.dumps(str(proj))}); }} catch {{ blocked++; }}"
                    f"}}"
                    f"if (blocked !== 3) process.exit(2);",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)

            # Storyboard validator must also fail-closed on path escapes, unknown overlay engine, and transition > 0.5s
            bad_sb = proj / "preproduction" / "storyboard.json"
            bad_sb.write_text(
                json.dumps({
                    "schema": "autocast_storyboard/v3",
                    "episode_id": "ep_bad",
                    "title": "Bad Escape Test",
                    "shots": [
                        {
                            "shot_id": "S01",
                            "silent_read": "Testing fail-closed path escape guard",
                            "visual_kind": "math_dynamics",
                            "scene_script": "../outside_secret.py",
                            "transition_in": {"type": "fade", "duration": 0.85},
                            "overlays": [{"engine_id": "nonexistent_engine", "scene_script": "/etc/hosts"}],
                        }
                    ],
                }),
                encoding="utf-8",
            )
            vres = vpts.validate(bad_sb)
            self.assertEqual(vres["status"], "blocked")
            joined_errs = "\n".join(vres["errors"])
            self.assertIn("scene_script", joined_errs)
            self.assertIn("nonexistent_engine", joined_errs)
            self.assertIn("0.85", joined_errs)

    def test_02_theme_tokens_three_layer_merge_and_unknown_field_passthrough(self) -> None:
        reg = tt.load_theme_tokens_registry()
        self.assertEqual(reg["schema"], "opl.theme_tokens.v1")
        for pid in ("papercut_warm", "editorial_ivory", "clinical_slate", "midnight_cosmos"):
            self.assertIn(pid, reg["presets"])

        merged = tt.resolve_theme_tokens(
            "editorial_ivory",
            {"palette": {"accent": "#112233", "bg0": "#FAF8F2"}, "custom_story_flag": "story_level"},
            {"palette": {"accent": "#AABBCC"}, "layout": {"padding_x": 64}, "custom_shot_flag": 42},
        )
        self.assertEqual(merged["preset_id"], "editorial_ivory")
        self.assertEqual(merged["palette"]["bg0"], "#FAF8F2")  # storyboard overrode preset
        self.assertEqual(merged["palette"]["accent"], "#AABBCC")  # shot overrode storyboard
        self.assertEqual(merged["palette"]["ink"], "#182642")  # preserved from editorial_ivory preset
        self.assertEqual(merged["layout"]["padding_x"], 64)
        self.assertEqual(merged["custom_story_flag"], "story_level")
        self.assertEqual(merged["custom_shot_flag"], 42)

        # Verify ESM merge parity
        node_bin = _find_node_bin()
        esm_url = (SHARED_DIR / "theme_tokens.mjs").as_uri()
        cp = subprocess.run(
            [
                node_bin,
                "--input-type=module",
                "-e",
                f"import {{ resolveThemeTokens }} from {json.dumps(esm_url)};"
                "const m = resolveThemeTokens('clinical_slate', { palette: { accent: '#123456' }, futureKey: true }, { palette: { accent: '#654321' } });"
                "console.log(JSON.stringify(m));",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        node_doc = json.loads(cp.stdout.strip())
        self.assertEqual(node_doc["palette"]["accent"], "#654321")
        self.assertEqual(node_doc["palette"]["ink"], "#0F1E36")
        self.assertTrue(node_doc["futureKey"])

    def test_03_director_routing_precedence_and_availability_fallback(self) -> None:
        routes = tt.load_director_routing()
        self.assertIn("3d_cutaway", routes)
        self.assertIn("math_dynamics", routes)

        avail_all = {
            "three_npr_3d": {"available": True},
            "manim_mechanism": {"available": True},
            "motion_editorial": {"available": True},
            "papercut_theatre": {"available": True},
        }
        avail_fallback = {
            "three_npr_3d": {"available": False},
            "manim_mechanism": {"available": False},
            "motion_editorial": {"available": True},
            "papercut_theatre": {"available": True},
        }
        # 1. Explicit engine_override wins over visual_kind
        self.assertEqual(
            tt.resolve_shot_engine(
                {"visual_kind": "3d_cutaway", "engine_override": "manim_mechanism"},
                root_engine_id="papercut_theatre",
                engines_availability=avail_all,
                routes=routes,
            ),
            "manim_mechanism",
        )
        # 2. Primary visual_kind candidate selected when available
        self.assertEqual(
            tt.resolve_shot_engine(
                {"visual_kind": "3d_cutaway"},
                root_engine_id="papercut_theatre",
                engines_availability=avail_all,
                routes=routes,
            ),
            "three_npr_3d",
        )
        # 3. Automatic fallback to second candidate when primary engine is unavailable
        self.assertEqual(
            tt.resolve_shot_engine(
                {"visual_kind": "3d_cutaway"},
                root_engine_id="papercut_theatre",
                engines_availability=avail_fallback,
                routes=routes,
            ),
            "motion_editorial",
        )
        # 4. Fallback to root.engine_id -> default papercut_theatre
        self.assertEqual(
            tt.resolve_shot_engine({}, root_engine_id="motion_editorial", engines_availability=avail_all, routes=routes),
            "motion_editorial",
        )
        self.assertEqual(
            tt.resolve_shot_engine({}, root_engine_id=None, engines_availability=avail_all, routes=routes),
            "papercut_theatre",
        )

    def test_04_three_upgraded_engines_custom_scripts_and_alpha_transparency(self) -> None:
        node_bin = _find_node_bin()
        is_ci_fast = os.environ.get("GITHUB_ACTIONS") == "true"
        for mjs_rel in (
            "runtime/engines/shared/theme_tokens.mjs",
            "runtime/engines/shared/stage_chrome.mjs",
            "runtime/engines/motion_editorial/apparatus.mjs",
            "runtime/engines/motion_editorial/producer.mjs",
            "runtime/engines/three_npr_3d/sdk.mjs",
            "runtime/engines/three_npr_3d/producer.mjs",
            "runtime/engines/three_npr_3d/warm_pool.mjs",
        ):
            subprocess.run([node_bin, "--check", str(REPO_ROOT / mjs_rel)], capture_output=True, text=True, timeout=15, check=True)

        engines = discover_engines(probe_runtime=True)

        with tempfile.TemporaryDirectory(prefix="opl_v3_engines_") as td:
            proj = Path(td)
            scenes_dir = proj / "preproduction" / "scenes"
            scenes_dir.mkdir(parents=True)

            # Unconditional fail-closed check before native skia-canvas import
            bad_me_cfg = proj / "bad_me_cfg.json"
            bad_me_cfg.write_text(
                json.dumps({
                    "project_root": str(proj),
                    "workbench_dir": str(REPO_ROOT / "runtime" / "workbench"),
                    "width": 320, "height": 180, "fps": 12, "frames": 1,
                    "engine_params": {
                        "scene_deck": {"scenes": [{"id": "esc", "kind": "custom_module", "module_path": "../escape.mjs"}]}
                    },
                }),
                encoding="utf-8",
            )
            bad_cp = subprocess.run(
                [node_bin, str(REPO_ROOT / "runtime" / "engines" / "motion_editorial" / "producer.mjs"), str(bad_me_cfg)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(bad_cp.returncode, 0)
            self.assertIn("SandboxPathError", bad_cp.stderr)

            # A. motion_editorial v3.0.0: card-level `custom_module` + transparent overlay mode
            if engines["motion_editorial"]["available"] or not is_ci_fast:
                self.assertTrue(engines["motion_editorial"]["available"], f"motion_editorial unavailable: {engines['motion_editorial']}")
                me_mod = scenes_dir / "editorial_overlay.mjs"
                me_mod.write_text(
                    "export function renderScene(ctx, rc, scene, sdk, localT, dur) {\n"
                    "  sdk.drawCard(ctx, rc, 80, 50, 160, 80, 7, '#DC2626', '#182642', 3);\n"
                    "}\n",
                    encoding="utf-8",
                )
                me_cfg = proj / "me_cfg.json"
                me_cfg.write_text(
                    json.dumps({
                        "project_root": str(proj),
                        "workbench_dir": str(REPO_ROOT / "runtime" / "workbench"),
                        "width": 320,
                        "height": 180,
                        "fps": 12,
                        "frames": 2,
                        "duration": 2 / 12.0,
                        "alpha": True,
                        "theme_tokens": tt.resolve_theme_tokens("editorial_ivory"),
                        "engine_params": {
                            "transparent": True,
                            "chrome_mode": "external",
                            "scene_deck": {
                                "scenes": [
                                    {
                                        "id": "ov_card",
                                        "kind": "custom_module",
                                        "module_path": "preproduction/scenes/editorial_overlay.mjs",
                                        "t_start": 0.0,
                                        "t_end": 1.0,
                                    }
                                ]
                            },
                        },
                    }),
                    encoding="utf-8",
                )
                me_cp = subprocess.run(
                    [node_bin, str(REPO_ROOT / "runtime" / "engines" / "motion_editorial" / "producer.mjs"), str(me_cfg)],
                    capture_output=True,
                    timeout=30,
                    check=True,
                )
                me_frames = _read_framed_rgba_stream(me_cp.stdout, 320, 180)
                self.assertEqual(len(me_frames), 2)
                f0 = me_frames[0][1]
                self.assertEqual(f0[3], 0, "motion_editorial transparent corner must have alpha=0")
                center_off = (90 * 320 + 160) * 4
                self.assertEqual(f0[center_off + 3], 255, "motion_editorial drawn card must have alpha=255")

            # B. three_npr_3d v3.0.0: custom `/custom_scene.mjs` importing `/sdk.mjs` + WebGL RGBA alpha
            if engines["three_npr_3d"]["available"] or not is_ci_fast:
                self.assertTrue(engines["three_npr_3d"]["available"], f"three_npr_3d unavailable: {engines['three_npr_3d']}")
                three_script = scenes_dir / "custom_toon.mjs"
                three_script.write_text(
                    "import { THREE, makeToon, projectToScreen, drawCallout } from '/sdk.mjs';\n"
                    "export function createScene(studio, params) {\n"
                    "  const toon = makeToon(new THREE.SphereGeometry(2.0, 24, 18), '#0284C7', { outlineScale: 1.05 });\n"
                    "  studio.scene.add(toon.group);\n"
                    "  studio.camera.position.set(0, 0, 6.0);\n"
                    "  studio.camera.lookAt(0, 0, 0);\n"
                    "  return {\n"
                    "    update(t, duration) {\n"
                    "      toon.group.rotation.y = t * 1.5;\n"
                    "      studio.render();\n"
                    "      const pos = projectToScreen(new THREE.Vector3(0, 0.9, 0), studio.camera, studio.width, studio.height);\n"
                    "      studio.clearHud();\n"
                    "      drawCallout(studio.hctx, pos, '3D TOON', 'alpha ok', '#0284C7');\n"
                    "    }\n"
                    "  };\n"
                    "}\n",
                    encoding="utf-8",
                )
                three_cfg = proj / "three_cfg.json"
                three_cfg.write_text(
                    json.dumps({
                        "project_root": str(proj),
                        "workbench_dir": str(REPO_ROOT / "runtime" / "workbench"),
                        "width": 320,
                        "height": 180,
                        "fps": 12,
                        "frames": 2,
                        "duration": 2 / 12.0,
                        "alpha": True,
                        "theme_tokens": tt.resolve_theme_tokens("clinical_slate"),
                        "engine_params": {
                            "transparent": True,
                            "chrome_mode": "external",
                            "scene_script": "preproduction/scenes/custom_toon.mjs",
                        },
                    }),
                    encoding="utf-8",
                )
                three_cp = subprocess.run(
                    [node_bin, str(REPO_ROOT / "runtime" / "engines" / "three_npr_3d" / "producer.mjs"), str(three_cfg)],
                    capture_output=True,
                    timeout=60,
                    check=True,
                )
                three_frames = _read_framed_rgba_stream(three_cp.stdout, 320, 180)
                self.assertEqual(len(three_frames), 2)
                tf0 = three_frames[0][1]
                self.assertEqual(tf0[3], 0, "three_npr_3d transparent corner must preserve alpha=0")
                t_center = (90 * 320 + 160) * 4
                self.assertGreater(tf0[t_center + 3], 200, "three_npr_3d central sphere must render opaque toon pixels")

            # C. manim_mechanism v3.0.0: custom `.py` scene using `OplMechanismScene` + `-t --format=mov`
            if engines["manim_mechanism"]["available"] or not is_ci_fast:
                self.assertTrue(engines["manim_mechanism"]["available"], f"manim_mechanism unavailable: {engines['manim_mechanism']}")
                manim_py_bin = str(Path.home() / ".opl" / "venvs" / "manim" / "bin" / "python")
                if not Path(manim_py_bin).is_file():
                    manim_py_bin = sys.executable
                manim_script = scenes_dir / "custom_curve.py"
                manim_script.write_text(
                    "from manim import Circle, Create\n"
                    "from opl_manim_sdk import OplMechanismScene\n\n"
                    "class CustomAlphaScene(OplMechanismScene):\n"
                    "    def construct(self):\n"
                    "        c = Circle(radius=1.6, color='#0284C7', fill_opacity=0.92).set_fill('#0284C7', opacity=0.92)\n"
                    "        lbl = self.cjk_text('动力学验证', font_size=26)\n"
                    "        self.add(c, lbl)\n"
                    "        self.pad_to_duration(0.0)\n",
                    encoding="utf-8",
                )
                clip_mov = proj / "manim_alpha.mov"
                manim_cfg = proj / "manim_cfg.json"
                manim_cfg.write_text(
                    json.dumps({
                        "project_root": str(proj),
                        "clip_out": str(clip_mov),
                        "width": 320,
                        "height": 180,
                        "fps": 12,
                        "frames": 4,
                        "duration": 4 / 12.0,
                        "alpha": True,
                        "theme_tokens": tt.resolve_theme_tokens("clinical_slate"),
                        "engine_params": {
                            "transparent": True,
                            "chrome_mode": "external",
                            "scene_script": "preproduction/scenes/custom_curve.py",
                        },
                    }),
                    encoding="utf-8",
                )
                subprocess.run(
                    [manim_py_bin, str(REPO_ROOT / "runtime" / "engines" / "manim_mechanism" / "producer.py"), str(manim_cfg)],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=True,
                )
                self.assertTrue(clip_mov.is_file() and clip_mov.stat().st_size > 1024)
                dec = subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-i", str(clip_mov),
                        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1",
                    ],
                    capture_output=True,
                    timeout=20,
                    check=True,
                )
                self.assertEqual(len(dec.stdout), 320 * 180 * 4)
                self.assertEqual(dec.stdout[3], 0, "manim_mechanism -t .mov top-left background must have alpha=0")
                m_center = (90 * 320 + 160) * 4
                self.assertGreater(dec.stdout[m_center + 3], 200, "manim_mechanism center disk must have opaque alpha")

    def test_05_stage_chrome_four_presets_and_evidence_micro_pill(self) -> None:
        node_bin = _find_node_bin()
        chrome_mjs = SHARED_DIR / "stage_chrome.mjs"
        subprocess.run([node_bin, "--check", str(chrome_mjs)], capture_output=True, text=True, timeout=15, check=True)
        skia_ok = check_capability("skia_canvas", REPO_ROOT / "runtime" / "workbench")
        if not skia_ok and os.environ.get("GITHUB_ACTIONS") == "true":
            return
        self.assertTrue(skia_ok, "skia-canvas required locally")
        W, H = 640, 360  # half-scale of 1280x720 (stage_height->278, pill_y->303, subtitle_y->333)
        with tempfile.TemporaryDirectory(prefix="opl_v3_chrome_") as td:
            cues = [
                {
                    "start": 0.0,
                    "end": 2.0,
                    "primary": "多引擎分层合成双语字幕原样直出",
                    "secondary": "Verbatim bilingual subtitle & Evidence Micro-Pill check",
                    "evidence_ref": "NEJM 2026;394:112-120",
                }
            ]
            for preset in ("none", "papercut_walnut", "editorial_clean", "clinical_minimal"):
                cfg_p = Path(td) / f"chrome_{preset}.json"
                cfg_p.write_text(
                    json.dumps({
                        "width": W,
                        "height": H,
                        "fps": 12,
                        "frames": 2,
                        "duration": 2 / 12.0,
                        "chrome_preset": preset,
                        "cues": cues,
                        "workbench_dir": str(REPO_ROOT / "runtime" / "workbench"),
                    }),
                    encoding="utf-8",
                )
                cp = subprocess.run([node_bin, str(chrome_mjs), str(cfg_p)], capture_output=True, timeout=20, check=True)
                frames = _read_framed_rgba_stream(cp.stdout, W, H)
                self.assertEqual(len(frames), 2)
                rgba = frames[0][1]

                if preset == "none":
                    self.assertEqual(max(rgba[3::4]), 0, "none preset must be 100% transparent")
                    continue

                # Central content viewport (x=320, y=140) MUST stay 100% transparent across all chrome presets
                stage_center_alpha = rgba[(140 * W + 320) * 4 + 3]
                self.assertEqual(stage_center_alpha, 0, f"{preset} central content area must stay alpha=0")

                # Evidence Micro-Pill around y=303 (606 * 0.5) must render opaque pill pixels near horizontal center
                pill_alphas = [rgba[(303 * W + x) * 4 + 3] for x in range(260, 380)]
                self.assertGreater(max(pill_alphas), 200, f"{preset} must draw Evidence Micro-Pill at y=606 (scaled 303)")

                # Subtitle region around y=333 (666 * 0.5) must render opaque pixels
                sub_alphas = [rgba[(y * W + x) * 4 + 3] for y in range(320, 346) for x in range(200, 440, 4)]
                self.assertGreater(max(sub_alphas), 200, f"{preset} must draw Verbatim subtitles around y=666 (scaled 333)")

                if preset == "papercut_walnut":
                    # Bottom walnut apron (y=350) must be 100% opaque and dark walnut (zero blank white strip)
                    bot_idx = (350 * W + 320) * 4
                    self.assertEqual(rgba[bot_idx + 3], 255)
                    bot_luma = (rgba[bot_idx] + rgba[bot_idx + 1] + rgba[bot_idx + 2]) / 3.0
                    self.assertLess(bot_luma, 100.0)

    def test_06_papercut_theatre_time_offset_sec_slicing_byte_parity(self) -> None:
        node_bin = _find_node_bin()
        for s_rel in ("skia_raw_stream.mjs", "skia_frame_worker.mjs", "skia_persistent_pool.mjs"):
            subprocess.run([node_bin, "--check", str(WB_SCRIPTS / s_rel)], capture_output=True, text=True, timeout=15, check=True)
        skia_ok = check_capability("skia_canvas", REPO_ROOT / "runtime" / "workbench")
        if not skia_ok and os.environ.get("GITHUB_ACTIONS") == "true":
            return
        self.assertTrue(skia_ok, "skia-canvas required locally")
        with tempfile.TemporaryDirectory(prefix="opl_v3_slice_") as td:
            proj = Path(td)
            (proj / "dist").mkdir(parents=True)
            # Deterministic synthetic film bundle painting exact frame number derived from `t * 24`
            (proj / "dist" / "film.js").write_text(
                "const cv = document.querySelector('#film');\n"
                "const ctx = cv.getContext('2d');\n"
                "window.__total = 2.0;\n"
                "window.__cuts = [];\n"
                "window.__ready = Promise.resolve();\n"
                "window.__seek = function(t) {\n"
                "  const k = Math.round(t * 24);\n"
                "  ctx.fillStyle = `rgb(${(k * 17) % 256}, ${(k * 43 + 30) % 256}, ${(k * 71 + 90) % 256})`;\n"
                "  ctx.fillRect(0, 0, cv.width, cv.height);\n"
                "};\n",
                encoding="utf-8",
            )
            W, H, FPS = 64, 36, 24
            full_cfg = proj / "full.json"
            full_cfg.write_text(
                json.dumps({
                    "project_root": str(proj),
                    "width": W, "height": H, "fps": FPS, "frames": 12,
                    "clean": True, "skia_workers": 2, "time_offset_sec": 0.0,
                }),
                encoding="utf-8",
            )
            slice_cfg = proj / "slice.json"
            slice_cfg.write_text(
                json.dumps({
                    "project_root": str(proj),
                    "width": W, "height": H, "fps": FPS, "frames": 6,
                    "clean": True, "skia_workers": 2, "time_offset_sec": 6 / float(FPS),
                }),
                encoding="utf-8",
            )
            cp_full = subprocess.run(
                [node_bin, str(WB_SCRIPTS / "skia_raw_stream.mjs"), str(full_cfg)],
                capture_output=True, timeout=20, check=True,
            )
            cp_slice = subprocess.run(
                [node_bin, str(WB_SCRIPTS / "skia_raw_stream.mjs"), str(slice_cfg)],
                capture_output=True, timeout=20, check=True,
            )
            frames_full = _read_framed_rgba_stream(cp_full.stdout, W, H)
            frames_slice = _read_framed_rgba_stream(cp_slice.stdout, W, H)
            self.assertEqual(len(frames_full), 12)
            self.assertEqual(len(frames_slice), 6)
            for idx in range(6):
                self.assertEqual(
                    frames_slice[idx][1],
                    frames_full[idx + 6][1],
                    f"Sliced frame {idx} at time_offset_sec=0.25s must match full frame {idx + 6} byte-for-byte",
                )

            # Also verify skia_persistent_pool.mjs honors time_offset_sec identically
            sock_path = proj / "pool.sock"
            pool_proc = subprocess.Popen(
                [node_bin, str(WB_SCRIPTS / "skia_persistent_pool.mjs"), "--workers", "2", "--socket", str(sock_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                ready_line = pool_proc.stdout.readline().strip()
                ready_doc = json.loads(ready_line)
                self.assertEqual(ready_doc["event"], "skia_pool_listening")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                    cli.settimeout(10.0)
                    cli.connect(str(sock_path))
                    req_line = json.dumps({
                        "project_root": str(proj),
                        "width": W, "height": H, "fps": FPS, "frames": 6,
                        "clean": True, "skia_workers": 2, "time_offset_sec": 6 / float(FPS),
                    }) + "\n"
                    cli.sendall(req_line.encode("utf-8"))
                    chunks: list[bytes] = []
                    while True:
                        b = cli.recv(65536)
                        if not b:
                            break
                        chunks.append(b)
                pool_frames = _read_framed_rgba_stream(b"".join(chunks), W, H)
                self.assertEqual(len(pool_frames), 6)
                for idx in range(6):
                    self.assertEqual(pool_frames[idx][1], frames_full[idx + 6][1])
            finally:
                for pipe in (pool_proc.stdin, pool_proc.stdout, pool_proc.stderr):
                    if pipe:
                        pipe.close()
                pool_proc.terminate()
                pool_proc.wait(timeout=5)

    def test_07_cluster_client_engine_capability_selection_and_scenes_packing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_v3_rcc_") as td:
            pdir = Path(td) / "proj"
            (pdir / "scenes").mkdir(parents=True)
            (pdir / "preproduction" / "scenes").mkdir(parents=True)
            (pdir / "preproduction" / "scenes" / "__pycache__").mkdir(parents=True)
            (pdir / "score.json").write_text(json.dumps({"duration": 2.0, "shots": []}), encoding="utf-8")
            (pdir / "scenes" / "toon.mjs").write_text("export function createScene() {}\n", encoding="utf-8")
            (pdir / "scenes" / "toon.mjs.map").write_text("{}", encoding="utf-8")
            (pdir / "preproduction" / "scenes" / "mech.py").write_text("class S: pass\n", encoding="utf-8")
            (pdir / "preproduction" / "scenes" / "temp_cache.mp4").write_bytes(b"0000")
            (pdir / "preproduction" / "scenes" / "__pycache__" / "mech.cpython-312.pyc").write_bytes(b"0000")
            (pdir / "preproduction" / "storyboard.json").write_text(
                json.dumps({"schema": "autocast_storyboard/v3", "episode_id": "e1", "title": "t", "shots": []}),
                encoding="utf-8",
            )
            aud = Path(td) / "aud.wav"
            aud.write_bytes(b"RIFF" + b"\x00" * 64)

            tar_path, _codec = rcc._pack_render_bundle(
                pdir, aud, "audio.wav", Path(td) / "pack_test",
                include_assets=False, cas_blobs=[], use_zstd=False,
            )
            with tarfile.open(tar_path, "r:*") as tf:
                names = set(tf.getnames())
            self.assertIn("scenes/toon.mjs", names)
            self.assertIn("preproduction/scenes/mech.py", names)
            self.assertIn("preproduction/storyboard.json", names)
            self.assertNotIn("scenes/toon.mjs.map", names)
            self.assertNotIn("preproduction/scenes/temp_cache.mp4", names)
            self.assertFalse(any("__pycache__" in n for n in names))

            # Verify capability filtering skips node-a (missing manim_mechanism) WITHOUT tripping timed_out_nodes
            nodes = [
                {"node_id": "gpu-node-no-manim", "max_slots": 2, "endpoints": ["198.51.100.31:18930"], "is_apple_coretext": False, "_rank": 0},
                {"node_id": "gpu-node-full-v3", "max_slots": 2, "endpoints": ["198.51.100.32:18930"], "is_apple_coretext": False, "_rank": 1},
            ]
            posted_jobs: list[tuple[str, dict[str, object]]] = []

            def fake_probe(node: dict[str, object]):
                nid = str(node["node_id"])
                if nid == "gpu-node-no-manim":
                    caps = {
                        "cas": False,
                        "zstd": False,
                        "alpha_mov_output": True,
                        "time_offset_slicing": True,
                        "_engines": {
                            "papercut_theatre": {"available": True},
                            "manim_mechanism": {"available": False},
                        },
                    }
                else:
                    caps = {
                        "cas": False,
                        "zstd": False,
                        "alpha_mov_output": True,
                        "time_offset_slicing": True,
                        "_engines": {
                            "papercut_theatre": {"available": True},
                            "manim_mechanism": {"available": True},
                        },
                    }
                return True, f"http://{node['endpoints'][0]}", caps

            def fake_post(base_url, node_id, _tar, out_media, fps, _workers, _label, **kwargs):
                posted_jobs.append((node_id, kwargs))
                out_media.write_bytes(b"MOVDATA" * 400)
                if isinstance(kwargs.get("out_meta"), dict):
                    kwargs["out_meta"]["receipt"] = {"engine_id": kwargs.get("engine_id"), "video_encoder": "qtrle"}
                return True, [], node_id

            out_mov = Path(td) / "overlay.mov"
            with (
                mock.patch.object(rcc, "CLUSTER_NODES", nodes),
                mock.patch.object(rcc, "_probe_node_renderd", side_effect=fake_probe),
                mock.patch.object(rcc, "_try_acquire_node_slot", return_value=_DummySlotHandle()),
                mock.patch.object(rcc, "_post_renderd_job", side_effect=fake_post),
                mock.patch.object(rcc, "update_v3_remediation_lease_node"),
            ):
                rcp = rcc.render_shot_on_cluster(
                    pdir,
                    aud,
                    out_mov,
                    24,
                    "series_v3",
                    "shot_01_ov",
                    engine_id="manim_mechanism",
                    engine_params={"scene_script": "preproduction/scenes/mech.py", "transparent": True},
                    theme_tokens={"preset_id": "clinical_slate"},
                    alpha=True,
                    time_offset_sec=0.0,
                )

            self.assertEqual(len(posted_jobs), 1)
            self.assertEqual(posted_jobs[0][0], "gpu-node-full-v3")
            self.assertTrue(posted_jobs[0][1]["alpha"])
            self.assertEqual(posted_jobs[0][1]["engine_id"], "manim_mechanism")
            self.assertEqual(posted_jobs[0][1]["theme_tokens"], {"preset_id": "clinical_slate"})
            self.assertEqual(rcp["node_id"], "gpu-node-full-v3")
            self.assertEqual(rcp["capability_skipped_nodes"], ["gpu-node-no-manim"])
            self.assertEqual(rcp["timed_out_nodes"], [])

    def test_08_xfade_transition_overlap_compensation_zero_drift(self) -> None:
        shots = [
            {"shot_id": "S1", "t_start": 0.0, "t_end": 4.0},
            {"shot_id": "S2", "t_start": 4.0, "t_end": 8.0, "transition_in": {"type": "fade", "duration": 0.25}},
            {"shot_id": "S3", "t_start": 8.0, "t_end": 12.0, "transition_in": {"type": "wipeleft", "duration": 0.50}},
        ]
        total_frames = 288
        spans = rhe.compute_shot_frame_spans(shots, total_frames, 24)
        transitions = rhe.plan_timeline_transitions(spans, 24)
        rendered_sum = sum(sp["frames"] + sp["tail_overlap_frames"] for sp in spans)
        overlap_sum = sum(tr["overlap_frames"] for tr in transitions)
        self.assertEqual(rendered_sum - overlap_sum, total_frames)
        self.assertAlmostEqual(transitions[1]["offset_sec"], 4.0, places=5)
        self.assertAlmostEqual(transitions[2]["offset_sec"], 8.0, places=5)

    def test_09_cluster_engines_union_and_aligned_sdk_headers(self) -> None:
        import renderd_cluster_client as rcc
        from theme_tokens import resolve_shot_engine

        nodes = [
            {"node_id": "local-mac", "max_slots": 1, "endpoints": ["127.0.0.1:18931"], "is_apple_coretext": True, "_rank": 2},
            {"node_id": "remote-gpu", "max_slots": 2, "endpoints": ["10.0.0.8:18930"], "is_apple_coretext": False, "_rank": 1},
        ]

        def fake_probe(node):
            if node["node_id"] == "local-mac":
                return True, "http://127.0.0.1:18931", {"_engines": {"papercut_theatre": {"available": True}, "three_npr_3d": {"available": False}}}
            return True, "http://10.0.0.8:18930", {"_engines": {"papercut_theatre": {"available": True}, "three_npr_3d": {"available": True}}}

        with (
            mock.patch.object(rcc, "CLUSTER_NODES", nodes),
            mock.patch.object(rcc, "_probe_node_renderd", side_effect=fake_probe),
        ):
            union = rcc.probe_cluster_engines_union()

        self.assertTrue(union["three_npr_3d"]["available"])
        self.assertEqual(union["three_npr_3d"]["nodes"], ["remote-gpu"])
        picked = resolve_shot_engine(
            {"shot_id": "S3", "visual_kind": "3d_cutaway"},
            root_engine_id="papercut_theatre",
            engines_availability=union,
        )
        self.assertEqual(picked, "three_npr_3d")

        manim_sdk = (REPO_ROOT / "runtime/engines/manim_mechanism/opl_manim_sdk.py").read_text(encoding="utf-8")
        self.assertIn('0.38 if self.chrome_mode == "legacy_inset" else 0.52', manim_sdk)
        three_sdk = (REPO_ROOT / "runtime/engines/three_npr_3d/sdk.mjs").read_text(encoding="utf-8")
        self.assertIn("isLegacyInset ? 44 : 54", three_sdk)
        self.assertIn("isLegacyInset ? 82 : 98", three_sdk)
        self.assertIn("opts.chromeMode === 'legacy_inset' ? 124 : 132", three_sdk)

    def test_10_stage_plugins_semver_resolution_in_hybrid_report(self) -> None:
        fake_reg = {
            "papercut_theatre": {"semver": "2.7.0"},
            "motion_editorial": {"semver": "3.0.0"},
            "manim_mechanism": {"semver": "3.0.0"},
            "three_npr_3d": {"semver": "3.0.0"},
            "paper_theatre": {"semver": "2.2.0"},
        }
        pure_pc = rhe._resolve_stage_plugins_versions({"papercut_theatre"}, "legacy_inset", fake_reg)
        self.assertEqual(pure_pc, {"papercut_theatre": "2.7.0"})

        hybrid = rhe._resolve_stage_plugins_versions(
            {"papercut_theatre", "three_npr_3d", "manim_mechanism"},
            "papercut_walnut",
            fake_reg,
        )
        self.assertEqual(
            hybrid,
            {
                "manim_mechanism": "3.0.0",
                "papercut_theatre": "2.7.0",
                "three_npr_3d": "3.0.0",
                "stage_chrome": "3.0.0",
            },
        )

        pure_new = rhe._resolve_stage_plugins_versions({"motion_editorial", "three_npr_3d"}, "editorial_clean", fake_reg)
        self.assertEqual(
            pure_new,
            {
                "motion_editorial": "3.0.0",
                "three_npr_3d": "3.0.0",
                "stage_chrome": "3.0.0",
            },
        )

        no_chrome_fallback = rhe._resolve_stage_plugins_versions({"papercut_theatre", "paper_theatre", "custom_future"}, "none", {})
        self.assertEqual(
            no_chrome_fallback,
            {
                "custom_future": "3.0.0",
                "paper_theatre": "2.2.0",
                "papercut_theatre": "2.7.0",
            },
        )

        chrome_src = (REPO_ROOT / "runtime/engines/shared/stage_chrome.mjs").read_text(encoding="utf-8")
        self.assertIn(f"export const STAGE_CHROME_SEMVER = '{rhe.STAGE_CHROME_SEMVER}';", chrome_src)

    def test_11_fleet_alignment_gate_blocks_drifting_and_syncing_nodes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_fleet_gate_") as td:
            ctrl_dir = Path(td) / "controller"
            ctrl_dir.mkdir(parents=True)
            snap_p = ctrl_dir / "workload_alignment_snapshot.json"
            snap_p.write_text(
                json.dumps({
                    "schema": "opl_fleet_workload_alignment_snapshot.v1",
                    "nodes": {
                        "fleet-ok": {
                            "fleet_node_id": "fleet-ok",
                            "autocast_node_id": "ws-ok",
                            "alignment_status": "aligned",
                            "dispatch_eligible": True,
                        },
                        "fleet-lag": {
                            "fleet_node_id": "fleet-lag",
                            "autocast_node_id": "pub-03",
                            "alignment_status": "drifting",
                            "dispatch_eligible": False,
                            "drift_reasons": ["renderd_version:0.5.0<0.7.0"],
                        },
                        "fleet-sync": {
                            "fleet_node_id": "fleet-sync",
                            "autocast_node_id": "ws-sync",
                            "alignment_status": "syncing",
                            "dispatch_eligible": False,
                        },
                    },
                }),
                encoding="utf-8",
            )
            old_env = os.environ.get("OPL_FLEET_STATE_ROOT")
            old_auto = os.environ.get("OPL_FLEET_AUTO_SYNC_ON_DRIFT")
            try:
                os.environ["OPL_FLEET_STATE_ROOT"] = td
                os.environ["OPL_FLEET_AUTO_SYNC_ON_DRIFT"] = "0"
                with rcc._FLEET_ALIGN_LOCK:
                    rcc._FLEET_ALIGN_CACHE = (0.0, {})
                self.assertEqual(rcc.is_node_fleet_aligned("ws-ok"), (True, "aligned"))
                self.assertEqual(rcc.is_node_fleet_aligned("pub-03"), (False, "fleet_drifting"))
                self.assertEqual(rcc.is_node_fleet_aligned("ws-sync"), (False, "fleet_syncing"))
                self.assertFalse(
                    rcc.node_supports_engine_request("pub-03", {"_engines": {"papercut_theatre": {"available": True}}}, engine_id="papercut_theatre")
                )
                self.assertTrue(
                    rcc.node_supports_engine_request("ws-ok", {"_engines": {"papercut_theatre": {"available": True}}}, engine_id="papercut_theatre")
                )
                stale_ts = time.time() - 600.0
                os.utime(snap_p, (stale_ts, stale_ts))
                with rcc._FLEET_ALIGN_LOCK:
                    rcc._FLEET_ALIGN_CACHE = (0.0, {})
                self.assertEqual(rcc.is_node_fleet_aligned("pub-03"), (True, "aligned_untracked"))
            finally:
                if old_env is None:
                    os.environ.pop("OPL_FLEET_STATE_ROOT", None)
                else:
                    os.environ["OPL_FLEET_STATE_ROOT"] = old_env
                if old_auto is None:
                    os.environ.pop("OPL_FLEET_AUTO_SYNC_ON_DRIFT", None)
                else:
                    os.environ["OPL_FLEET_AUTO_SYNC_ON_DRIFT"] = old_auto
                with rcc._FLEET_ALIGN_LOCK:
                    rcc._FLEET_ALIGN_CACHE = (0.0, {})

    def test_12_playwright_webgl_probe_checks_chromium_binary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="opl_pw_py_") as td:
            root = Path(td)
            wb = root / "workbench"
            pw_core = wb / "node_modules" / "playwright-core"
            pw_core.mkdir(parents=True)
            (wb / "node_modules" / "playwright").mkdir(parents=True)
            (wb / "node_modules" / "three").mkdir(parents=True)
            (pw_core / "browsers.json").write_text(
                json.dumps({"browsers": [
                    {"name": "chromium", "revision": "1243"},
                    {"name": "chromium-headless-shell", "revision": "1243"},
                ]}),
                encoding="utf-8",
            )
            cache = root / "cache"
            cache.mkdir()
            clean_env = {"PLAYWRIGHT_BROWSERS_PATH": str(cache)}
            with mock.patch.dict(os.environ, clean_env, clear=False):
                os.environ.pop("OPL_THREE_CHROME_BIN", None)
                os.environ.pop("CHROME_PATH", None)
                self.assertFalse(check_capability("playwright_webgl", wb))

                old_exe = cache / "chromium_headless_shell-1217" / "chrome-headless-shell-linux64" / "chrome-headless-shell"
                old_exe.parent.mkdir(parents=True)
                old_exe.write_text("#!/bin/sh\n", encoding="utf-8")
                old_exe.chmod(0o755)
                self.assertFalse(check_capability("playwright_webgl", wb))

                full_exe = cache / "chromium-1243" / "chrome-linux64" / "chrome"
                full_exe.parent.mkdir(parents=True)
                full_exe.write_text("#!/bin/sh\n", encoding="utf-8")
                full_exe.chmod(0o755)
                self.assertFalse(check_capability("playwright_webgl", wb))

                ok_exe = cache / "chromium_headless_shell-1243" / "chrome-headless-shell-linux64" / "chrome-headless-shell"
                ok_exe.parent.mkdir(parents=True)
                ok_exe.write_text("noexec", encoding="utf-8")
                ok_exe.chmod(0o644)
                if os.name != "nt":
                    self.assertFalse(check_capability("playwright_webgl", wb))
                ok_exe.chmod(0o755)
                self.assertTrue(check_capability("playwright_webgl", wb))

            custom_bin = root / "custom-chrome"
            custom_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"PLAYWRIGHT_BROWSERS_PATH": str(cache / "missing"), "OPL_THREE_CHROME_BIN": str(custom_bin)},
                clear=False,
            ):
                self.assertTrue(check_capability("playwright_webgl", wb))

    def test_13_normalize_shot_clip_frame_count_pads_trims_and_fails_closed(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory(prefix="opl_norm_frames_") as td:
            root = Path(td)
            def _make_clip(name: str, n_frames: int) -> Path:
                out_p = root / name
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=navy:s=320x180:r=24",
                    "-frames:v", str(n_frames),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(out_p),
                ], check=True)
                return out_p

            short_p = _make_clip("short22.mp4", 22)
            rhe._normalize_shot_clip_frame_count(short_p, expected_frames=24, width=320, height=180, fps=24)
            f_short, _ = rhe.probe_video_frame_count_and_duration(short_p, 24)
            self.assertEqual(f_short, 24)

            long_p = _make_clip("long26.mp4", 26)
            rhe._normalize_shot_clip_frame_count(long_p, expected_frames=24, width=320, height=180, fps=24)
            f_long, _ = rhe.probe_video_frame_count_and_duration(long_p, 24)
            self.assertEqual(f_long, 24)

            tiny_p = _make_clip("tiny8.mp4", 8)
            with self.assertRaisesRegex(RuntimeError, "severely short"):
                rhe._normalize_shot_clip_frame_count(tiny_p, expected_frames=24, width=320, height=180, fps=24)

    def test_14_assemble_timeline_heterogeneous_timescales_zero_drift(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory(prefix="opl_het_concat_") as td:
            root = Path(td)
            clips = []
            for idx, (color, ts) in enumerate((("navy", 12288), ("teal", 15360), ("crimson", 24000))):
                out_p = root / f"clip_{idx}_{ts}.mp4"
                subprocess.run([
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24",
                    "-frames:v", "24",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-video_track_timescale", str(ts),
                    str(out_p),
                ], check=True)
                clips.append(out_p)
            transitions = [
                {"type": "cut", "overlap_frames": 0, "duration": 0.0, "offset_sec": 0.0}
                for _ in clips
            ]
            out_mp4, is_concat = rhe._assemble_timeline_video(
                clips, transitions, root, width=320, height=180, fps=24, total_frames=72,
            )
            self.assertFalse(is_concat)
            self.assertTrue(out_mp4.is_file())
            n_frames, _ = rhe.probe_video_frame_count_and_duration(out_mp4, 24)
            self.assertEqual(n_frames, 72)


if __name__ == "__main__":
    unittest.main()
