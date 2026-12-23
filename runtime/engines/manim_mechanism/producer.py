#!/usr/bin/env python3
"""ManimCE v2.0.0 (`clip_render`) parameterized mechanism plugin (Pango CJK, zero dvisvgm).

Templates:
  - "circadian_phase_shift" (default): spectrum + melatonin shift/reset curve
  - "exponential_half_life": pharmacokinetic half-life decay + slow-metabolizer curve + deep-sleep drop bar
Supports `stage_inset: true` (1280x556 slot inside papercut stage window).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCENE_CODE = r'''
import json, math, os
from manim import *

JOB = json.loads(os.environ["OPL_MANIM_JOB_JSON"])
TEMPLATE = JOB.get("template", "circadian_phase_shift")
MODE = JOB.get("mode", "full")
TARGET_DUR = float(JOB.get("duration", 10.0))
CJK_FONT = JOB.get("font", "PingFang SC")
INSET = bool(JOB.get("stage_inset", False))
WIDTH = int(JOB.get("width", 1280))
HEIGHT = int(JOB.get("height", 720))

# Match Manim frame coordinate height tightly when rendering non-16:9 inset (`1280x556`)
FRAME_W = 14.222
FRAME_H = FRAME_W * (HEIGHT / float(WIDTH))
config.frame_width = FRAME_W
config.frame_height = FRAME_H


class MechanismScene(Scene):
    def construct(self):
        # Warm parchment sage background seamlessly matching Dr.咩 papercut theatre when `stage_inset=True`
        self.camera.background_color = "#F1EFE4" if INSET else "#080E1A"
        fg_ink = "#22302B" if INSET else WHITE
        fg_muted = "#4B5D55" if INSET else "#94A3B8"
        axis_col = "#5A6B62" if INSET else "#64748B"
        accent_col = "#C2593F" if INSET else "#60A5FA"
        curve_col = "#0369A1" if INSET else "#38BDF8"
        slow_col = "#7C3AED" if INSET else "#C084FC"
        alert_col = "#DC2626" if INSET else "#F87171"
        card_fill = "#FFFDF7" if INSET else "#132038"
        card_stroke = "#7A6852" if INSET else "#475569"

        if INSET:
            # Seamless oak bevel border matching Dr.咩 stage (`y=556`)
            oak_bot = Rectangle(width=FRAME_W, height=0.14, fill_color="#B28559", fill_opacity=1, stroke_width=0).move_to([0, -FRAME_H/2 + 0.07, 0])
            oak_top = Rectangle(width=FRAME_W, height=0.12, fill_color="#B28559", fill_opacity=1, stroke_width=0).move_to([0, FRAME_H/2 - 0.06, 0])
            oak_l = Rectangle(width=0.14, height=FRAME_H, fill_color="#B28559", fill_opacity=1, stroke_width=0).move_to([-FRAME_W/2 + 0.07, 0, 0])
            oak_r = Rectangle(width=0.14, height=FRAME_H, fill_color="#B28559", fill_opacity=1, stroke_width=0).move_to([FRAME_W/2 - 0.07, 0, 0])
            self.add(oak_bot, oak_top, oak_l, oak_r)

        if TEMPLATE == "exponential_half_life":
            c0 = float(JOB.get("c0", 200.0))
            hl = float(JOB.get("half_life_h", 7.0))
            hl_slow = float(JOB.get("slow_half_life_h", 10.0))
            loss_pct = float(JOB.get("sleep_loss_pct", 30.0))
            title_s = str(JOB.get("title") or "下午4点喝 200mg，半夜11点血里还剩一半在“蹦迪”")
            kicker_s = str(JOB.get("kicker") or "Dr.咩 药代动力学图板 · 咖啡因半衰期")

            kicker = Text(kicker_s, font=CJK_FONT, font_size=16, color=accent_col)
            kicker.to_edge(UP, buff=0.30).to_edge(LEFT, buff=0.60)
            title = Text(title_s, font=CJK_FONT, font_size=26 if INSET else 30, weight=BOLD, color=fg_ink)
            title.next_to(kicker, DOWN, buff=0.12, aligned_edge=LEFT)

            ax_h = 3.05 if INSET else 3.70
            ax_w = 7.8 if INSET else 8.4
            axes = Axes(
                x_range=[0, 10, 2],
                y_range=[0, c0 * 1.15, 50],
                x_length=ax_w,
                y_length=ax_h,
                axis_config={"color": axis_col, "include_tip": True},
            ).move_to(LEFT * 2.05 + DOWN * (0.62 if INSET else 0.52))

            hour_labels = [(0, "16:00"), (2, "18:00"), (4, "20:00"), (7, "23:00"), (8, "00:00"), (10, "02:00")]
            x_ticks = VGroup(*[
                Text(lbl, font=CJK_FONT, font_size=14, color=alert_col if xv == 7 else fg_muted).next_to(axes.c2p(xv, 0), DOWN, buff=0.15)
                for xv, lbl in hour_labels
            ])
            y_ticks = VGroup(*[
                Text(f"{yv}mg", font=CJK_FONT, font_size=13, color=fg_muted).next_to(axes.c2p(0, yv), LEFT, buff=0.20)
                for yv in [0, 100, 200]
            ])

            fast_fn = lambda t: c0 * (0.5 ** (t / hl))
            slow_fn = lambda t: c0 * (0.5 ** (t / hl_slow))
            c_fast = axes.plot(fast_fn, x_range=[0, 9.7], color=curve_col, stroke_width=5.5)
            c_fast_area = axes.get_area(c_fast, x_range=[0, 9.7], color=curve_col, opacity=0.16)
            c_slow = axes.plot(slow_fn, x_range=[0, 9.7], color=slow_col, stroke_width=4)
            c_slow_dashed = DashedVMobject(c_slow, num_dashes=34)

            v_line = DashedLine(axes.c2p(7, 0), axes.c2p(7, fast_fn(7)), color=alert_col, stroke_width=3.5)
            h_line = DashedLine(axes.c2p(0, fast_fn(7)), axes.c2p(7, fast_fn(7)), color=alert_col, stroke_width=2.5)
            dot_23 = Dot(axes.c2p(7, fast_fn(7)), radius=0.11, color=alert_col)
            # Clean pill-backed callouts shifted clearly away from dashed lines!
            lbl_23 = Text(f"23:00 仍剩 {int(round(fast_fn(7)))}mg", font=CJK_FONT, font_size=15, weight=BOLD, color=alert_col).move_to(axes.c2p(5.2, 62))
            dot_0 = Dot(axes.c2p(0, c0), radius=0.09, color="#B45309")
            lbl_0 = Text(f"摄入 {int(c0)}mg", font=CJK_FONT, font_size=15, weight=BOLD, color="#B45309").next_to(dot_0, RIGHT, buff=0.22)
            eq_lbl = Text(f"C(t) = {int(c0)} · 2^(−t / {int(hl)}h)", font=CJK_FONT, font_size=14, color=fg_muted).next_to(axes.c2p(3.8, 212), RIGHT, buff=0.12)
            slow_lbl = Text(f"慢代谢 T½={int(hl_slow)}h ({int(round(slow_fn(7)))}mg)", font=CJK_FONT, font_size=13, weight=BOLD, color=slow_col).next_to(axes.c2p(6.4, slow_fn(7) + 34), UP, buff=0.06)

            # Right panel: Deep sleep slow-wave bar comparison (both labels cleanly floating above bars!)
            panel_x = 4.68
            bar_base_y = -1.78 if INSET else -1.95
            bar_max_h = 2.18
            bar_bg = RoundedRectangle(corner_radius=0.18, width=3.45, height=3.80 if INSET else 4.10, stroke_color=card_stroke, stroke_width=2.5, fill_color=card_fill, fill_opacity=0.96).move_to(RIGHT * panel_x + DOWN * (0.48 if INSET else 0.42))
            b_title = Text("深睡慢波对比", font=CJK_FONT, font_size=19, weight=BOLD, color=fg_ink).move_to([panel_x, bar_bg.get_top()[1] - 0.42, 0])
            b_norm = Rectangle(width=0.82, height=bar_max_h, fill_color="#0F766E", fill_opacity=0.88, stroke_width=0).move_to([panel_x - 0.78, bar_base_y + bar_max_h / 2, 0])
            b_drop_h = bar_max_h * (1.0 - loss_pct / 100.0)
            b_caff = Rectangle(width=0.82, height=b_drop_h, fill_color=alert_col, fill_opacity=0.90, stroke_width=0).move_to([panel_x + 0.78, bar_base_y + b_drop_h / 2, 0])
            b_l1 = Text("无咖啡因", font=CJK_FONT, font_size=14, color=fg_muted).next_to(b_norm, DOWN, buff=0.14)
            b_l2 = Text("下午摄入", font=CJK_FONT, font_size=14, color=alert_col).next_to(b_caff, DOWN, buff=0.14)
            b_p1 = Text("100%", font=CJK_FONT, font_size=16, weight=BOLD, color="#0F766E").next_to(b_norm, UP, buff=0.12)
            b_p2 = Text(f"-{int(loss_pct)}%", font=CJK_FONT, font_size=18, weight=BOLD, color=alert_col).next_to(b_caff, UP, buff=0.12)

            self.play(FadeIn(kicker), Write(title), Create(axes), FadeIn(x_ticks), FadeIn(y_ticks), run_time=0.9)
            self.play(FadeIn(dot_0), FadeIn(lbl_0), Create(c_fast), FadeIn(c_fast_area), FadeIn(eq_lbl), run_time=1.8)
            self.play(Create(v_line), Create(h_line), FadeIn(dot_23, scale=1.4), FadeIn(lbl_23), run_time=1.3)
            self.play(Create(c_slow_dashed), FadeIn(slow_lbl), run_time=1.4)
            self.play(FadeIn(bar_bg), FadeIn(b_title), GrowFromEdge(b_norm, DOWN), FadeIn(b_l1), FadeIn(b_p1), run_time=1.1)
            self.play(GrowFromEdge(b_caff, DOWN), FadeIn(b_l2), FadeIn(b_p2), run_time=1.1)
            elapsed = 7.6
            if TARGET_DUR > elapsed:
                self.wait(TARGET_DUR - elapsed)
            return

        # === Default circadian_phase_shift template preserved ===
        def melatonin_base(x): return 0.08 + 0.86 * math.exp(-0.5 * ((x - 7.0) / 2.6) ** 2)
        def melatonin_suppressed(x): return 0.06 + 0.40 * math.exp(-0.5 * ((x - 8.6) / 2.9) ** 2)
        kicker = Text("MANIMCE 0.22 · PANGO CJK", font=CJK_FONT, font_size=17, color="#60A5FA").to_edge(UP, buff=0.35).to_edge(LEFT, buff=0.6)
        title = Text("褪黑素曲线压制与相位推迟 (+90 min)", font=CJK_FONT, font_size=30, weight=BOLD, color=WHITE).next_to(kicker, DOWN, buff=0.14, aligned_edge=LEFT)
        axes = Axes(x_range=[0, 11, 2], y_range=[0, 1.05, 0.5], x_length=10.2, y_length=3.4, axis_config={"color": "#64748B", "include_tip": True}).shift(DOWN * 0.55)
        bc = axes.plot(melatonin_base, x_range=[0, 10.6], color="#34D399", stroke_width=5)
        sc = axes.plot(melatonin_suppressed, x_range=[0, 10.6], color="#3B82F6", stroke_width=6)
        self.play(FadeIn(kicker), Write(title), Create(axes), run_time=0.9)
        self.play(Create(bc), run_time=0.9)
        self.play(TransformFromCopy(bc, sc), run_time=1.1)
        elapsed = 2.9
        if TARGET_DUR > elapsed:
            self.wait(TARGET_DUR - elapsed)
'''


def main() -> None:
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    width = int(cfg.get("width", 1280))
    height = int(cfg.get("height", 720))
    fps = int(cfg.get("fps", 24))
    duration = float(cfg.get("duration", 10.0))
    clip_out = Path(cfg["clip_out"]).resolve()
    params = cfg.get("engine_params") or {}
    job_payload = dict(params)
    job_payload.update({"width": width, "height": height, "fps": fps, "duration": duration})

    work = Path(tempfile.mkdtemp(prefix="opl_manim_"))
    try:
        scene_file = work / "scene.py"
        scene_file.write_text(SCENE_CODE, encoding="utf-8")
        media_dir = work / "media"
        env = dict(os.environ)
        env["OPL_MANIM_JOB_JSON"] = json.dumps(job_payload, ensure_ascii=False)
        cmd = [
            sys.executable, "-m", "manim", "render", "--disable_caching",
            "-r", f"{width},{height}", "--fps", str(fps),
            "--media_dir", str(media_dir), "-o", "manim_out.mp4",
            str(scene_file), "MechanismScene",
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
