#!/usr/bin/env python3
"""ManimCE (`clip_render`) plugin producer using Pango Text (native CJK, zero dvisvgm required)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCENE_CODE = r'''
import json, math, os
import numpy as np
from manim import *

JOB = json.loads(os.environ["OPL_MANIM_JOB_JSON"])
MODE = JOB.get("mode", "full")
TARGET_DUR = float(JOB.get("duration", 12.0))
CJK_FONT = JOB.get("font", "PingFang SC")


class CircadianMechanismScene(Scene):
    def construct(self):
        self.camera.background_color = "#080E1A"

        def melatonin_base(x):
            return 0.08 + 0.86 * math.exp(-0.5 * ((x - 7.0) / 2.6) ** 2)

        def melatonin_suppressed(x):
            return 0.06 + 0.40 * math.exp(-0.5 * ((x - 8.6) / 2.9) ** 2)

        def melatonin_reset(x):
            return 0.08 + 0.82 * math.exp(-0.5 * ((x - 7.2) / 2.6) ** 2)

        kicker = Text("MANIMCE 0.22 · PANGO CJK · PHASE-SHIFT DYNAMICS", font=CJK_FONT, font_size=18, color="#60A5FA")
        kicker.to_edge(UP, buff=0.35).to_edge(LEFT, buff=0.6)

        if MODE == "curve_shot":
            # Focused ~5s shot for flagship multi-engine hybrid episode
            title = Text("褪黑素曲线压制与相位推迟 (+90 min)", font=CJK_FONT, font_size=32, weight=BOLD, color=WHITE)
            title.next_to(kicker, DOWN, buff=0.16, aligned_edge=LEFT)
            axes = Axes(
                x_range=[0, 11, 2],
                y_range=[0, 1.05, 0.5],
                x_length=10.2,
                y_length=3.75,
                axis_config={"color": "#64748B", "include_tip": True},
            ).shift(DOWN * 0.42 + RIGHT * 0.25)
            x_labels = VGroup(*[
                Text(lbl, font=CJK_FONT, font_size=17, color="#94A3B8").next_to(axes.c2p(xv, 0), DOWN, buff=0.18)
                for xv, lbl in [(0, "20:00"), (2, "22:00"), (4, "00:00"), (6, "02:00"), (8, "04:00"), (10, "06:00")]
            ])
            y_labels = VGroup(*[
                Text(lbl, font=CJK_FONT, font_size=16, color="#94A3B8").next_to(axes.c2p(0, yv), LEFT, buff=0.18)
                for yv, lbl in [(0.0, "0%"), (0.5, "50%"), (1.0, "100%")]
            ])
            base_curve = axes.plot(melatonin_base, x_range=[0, 10.6], color="#34D399", stroke_width=5)
            supp_curve = axes.plot(melatonin_suppressed, x_range=[0, 10.6], color="#3B82F6", stroke_width=6)
            supp_area = axes.get_area(supp_curve, x_range=[0, 10.6], color="#3B82F6", opacity=0.28)
            shift_arrow = DoubleArrow(axes.c2p(7.0, 0.90), axes.c2p(8.6, 0.90), color="#F87171", buff=0, stroke_width=5)
            shift_txt = Text("Δφ = +90 min", font=CJK_FONT, font_size=22, weight=BOLD, color="#F87171").next_to(shift_arrow, UP, buff=0.10)
            base_lbl = Text("自然暗光峰值", font=CJK_FONT, font_size=18, color="#34D399").next_to(axes.c2p(4.6, 0.92), LEFT, buff=0.05)
            drop_txt = Text("蓝光压制 -54%", font=CJK_FONT, font_size=20, weight=BOLD, color="#60A5FA").next_to(axes.c2p(8.6, 0.44), DOWN, buff=0.16)
            footer = Text("OPL AutoCast Plugin #4 · manim_mechanism", font=CJK_FONT, font_size=14, color="#64748B").to_edge(DOWN, buff=0.2).to_edge(LEFT, buff=0.6)

            self.play(FadeIn(kicker), Write(title), FadeIn(footer), run_time=0.45)
            self.play(Create(axes), FadeIn(x_labels), FadeIn(y_labels), run_time=0.55)
            self.play(Create(base_curve), FadeIn(base_lbl), run_time=0.65)
            self.play(TransformFromCopy(base_curve, supp_curve), FadeIn(supp_area), run_time=0.75)
            self.play(GrowArrow(shift_arrow), FadeIn(shift_txt), FadeIn(drop_txt), run_time=0.60)
            elapsed = 3.0
            if TARGET_DUR > elapsed:
                self.wait(TARGET_DUR - elapsed)
            return

        # Full ~12-14s standalone explainer: Spectrum -> Phase Shift Transform -> Recovery
        title = Text("可见光谱中，460–480nm 蓝光最强压制褪黑素", font=CJK_FONT, font_size=31, weight=BOLD, color=WHITE)
        title.next_to(kicker, DOWN, buff=0.14, aligned_edge=LEFT)

        # Top spectrum bar (400nm - 700nm)
        spec_group = VGroup()
        colors = ["#6D28D9", "#4F46E5", "#2563EB", "#0EA5E9", "#10B981", "#84CC16", "#EAB308", "#F97316", "#EF4444"]
        bar_w = 10.0 / len(colors)
        for i, col in enumerate(colors):
            rect = Rectangle(width=bar_w, height=0.40, fill_color=col, fill_opacity=0.88, stroke_width=0)
            rect.move_to(LEFT * 5.0 + RIGHT * (i + 0.5) * bar_w + UP * 1.72)
            spec_group.add(rect)
        spec_lo = Text("400nm", font=CJK_FONT, font_size=15, color="#94A3B8").next_to(spec_group, LEFT, buff=0.16)
        spec_hi = Text("700nm", font=CJK_FONT, font_size=15, color="#94A3B8").next_to(spec_group, RIGHT, buff=0.16)
        blue_box = SurroundingRectangle(spec_group[2], color="#93C5FD", buff=0.05, stroke_width=4)
        blue_tag = Text("460–480nm 蓝光敏感带", font=CJK_FONT, font_size=18, weight=BOLD, color="#93C5FD").next_to(blue_box, DOWN, buff=0.10)

        axes = Axes(
            x_range=[0, 11, 2],
            y_range=[0, 1.05, 0.5],
            x_length=10.2,
            y_length=3.05,
            axis_config={"color": "#64748B", "include_tip": True},
        ).shift(DOWN * 1.15 + RIGHT * 0.25)
        x_labels = VGroup(*[
            Text(lbl, font=CJK_FONT, font_size=16, color="#94A3B8").next_to(axes.c2p(xv, 0), DOWN, buff=0.16)
            for xv, lbl in [(0, "20:00"), (2, "22:00"), (4, "00:00"), (6, "02:00"), (8, "04:00"), (10, "06:00")]
        ])
        y_labels = VGroup(*[
            Text(lbl, font=CJK_FONT, font_size=15, color="#94A3B8").next_to(axes.c2p(0, yv), LEFT, buff=0.16)
            for yv, lbl in [(0.0, "0%"), (0.5, "50%"), (1.0, "100%")]
        ])
        legend = VGroup(
            Text("— 自然暗光", font=CJK_FONT, font_size=15, color="#34D399"),
            Text("— 蓝光压制", font=CJK_FONT, font_size=15, color="#3B82F6"),
            Text("— 暖光复位", font=CJK_FONT, font_size=15, color="#F59E0B"),
        ).arrange(RIGHT, buff=0.45).to_edge(DOWN, buff=0.22).to_edge(LEFT, buff=0.6)
        footer = Text("OPL AutoCast Plugin #4 · manim_mechanism", font=CJK_FONT, font_size=14, color="#64748B").to_edge(DOWN, buff=0.22).to_edge(RIGHT, buff=0.6)

        self.play(FadeIn(kicker), Write(title), Create(axes), FadeIn(x_labels), FadeIn(y_labels), FadeIn(legend), FadeIn(footer), run_time=1.0)
        self.play(LaggedStart(*[FadeIn(r, shift=UP * 0.12) for r in spec_group], lag_ratio=0.05), FadeIn(spec_lo), FadeIn(spec_hi), run_time=0.9)
        self.play(Create(blue_box), FadeIn(blue_tag), run_time=0.6)

        base_curve = axes.plot(melatonin_base, x_range=[0, 10.6], color="#34D399", stroke_width=5)
        base_tag = Text("自然峰值", font=CJK_FONT, font_size=17, color="#34D399").next_to(axes.c2p(4.4, 0.88), LEFT, buff=0.05)
        eq_txt = Text("M(t) = A·exp(-(t - t₀ - Δφ)² / 2σ²)", font=CJK_FONT, font_size=17, color="#E2E8F0").move_to(axes.c2p(2.55, 0.72))
        self.play(Create(base_curve), FadeIn(base_tag), FadeIn(eq_txt), run_time=1.4)

        supp_curve = axes.plot(melatonin_suppressed, x_range=[0, 10.6], color="#3B82F6", stroke_width=6)
        supp_area = axes.get_area(supp_curve, x_range=[0, 10.6], color="#3B82F6", opacity=0.24)
        arrow_shift = DoubleArrow(axes.c2p(7.0, 0.90), axes.c2p(8.6, 0.90), color="#F87171", buff=0, stroke_width=4)
        shift_lbl = Text("Δφ = +90 min", font=CJK_FONT, font_size=19, weight=BOLD, color="#F87171").next_to(arrow_shift, UP, buff=0.08)
        self.play(
            TransformFromCopy(base_curve, supp_curve),
            FadeIn(supp_area),
            GrowArrow(arrow_shift),
            FadeIn(shift_lbl),
            run_time=2.2,
        )

        title2 = Text("睡前 30 分钟调暗暖光，曲线平滑复位", font=CJK_FONT, font_size=31, weight=BOLD, color="#FCD34D")
        title2.next_to(kicker, DOWN, buff=0.14, aligned_edge=LEFT)
        reset_curve = axes.plot(melatonin_reset, x_range=[0, 10.6], color="#F59E0B", stroke_width=6)
        reset_area = axes.get_area(reset_curve, x_range=[0, 10.6], color="#F59E0B", opacity=0.22)
        self.play(
            Transform(title, title2),
            Transform(supp_curve, reset_curve),
            Transform(supp_area, reset_area),
            FadeOut(arrow_shift),
            FadeOut(shift_lbl),
            run_time=2.4,
        )
        elapsed = 8.5
        if TARGET_DUR > elapsed:
            self.wait(TARGET_DUR - elapsed)
'''


def main() -> None:
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    width = int(cfg.get("width", 1280))
    height = int(cfg.get("height", 720))
    fps = int(cfg.get("fps", 24))
    duration = float(cfg.get("duration", 12.0))
    clip_out = Path(cfg["clip_out"]).resolve()
    params = cfg.get("engine_params") or {}
    mode = str(params.get("mode") or "full")
    font = str(params.get("font") or "PingFang SC")

    work = Path(tempfile.mkdtemp(prefix="opl_manim_"))
    try:
        scene_file = work / "scene.py"
        scene_file.write_text(SCENE_CODE, encoding="utf-8")
        media_dir = work / "media"
        env = dict(os.environ)
        env["OPL_MANIM_JOB_JSON"] = json.dumps({"mode": mode, "duration": duration, "font": font})

        cmd = [
            sys.executable,
            "-m",
            "manim",
            "render",
            "--disable_caching",
            "-r",
            f"{width},{height}",
            "--fps",
            str(fps),
            "--media_dir",
            str(media_dir),
            "-o",
            "manim_out.mp4",
            str(scene_file),
            "CircadianMechanismScene",
        ]
        subprocess.check_call(cmd, env=env, stdout=sys.stderr, stderr=sys.stderr)
        found = list(media_dir.rglob("manim_out.mp4"))
        if not found:
            raise RuntimeError(f"Manim did not produce manim_out.mp4 in {media_dir}")
        clip_out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(found[0], clip_out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
