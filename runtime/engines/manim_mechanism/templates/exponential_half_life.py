"""Built-in Manim template: `exponential_half_life` (migrated to `templates/` on `OplMechanismScene`)."""

from __future__ import annotations

from manim import (
    BOLD,
    Create,
    DOWN,
    DashedLine,
    DashedVMobject,
    Dot,
    FadeIn,
    GrowFromEdge,
    LEFT,
    RIGHT,
    Rectangle,
    RoundedRectangle,
    UP,
    VGroup,
    Write,
)
from opl_manim_sdk import OplMechanismScene


class ExponentialHalfLifeScene(OplMechanismScene):
    def construct(self) -> None:
        p = self.params
        c0 = float(p.get("c0", 200.0))
        hl = float(p.get("half_life_h", 7.0))
        hl_slow = float(p.get("slow_half_life_h", 10.0))
        loss_pct = float(p.get("sleep_loss_pct", 30.0))
        title_s = str(p.get("title") or "下午4点喝 200mg，半夜11点血里还剩一半")
        kicker_s = str(p.get("kicker") or "药代动力学图板 · 咖啡因半衰期")

        fg_ink = self.palette.get("ink", "#22302B")
        fg_muted = self.palette.get("muted", "#4B5D55")
        accent_col = self.palette.get("accent", "#C2593F")
        curve_col = self.palette.get("accent2", "#0369A1")
        slow_col = "#7C3AED"
        alert_col = self.palette.get("alert", "#DC2626")
        card_fill = self.palette.get("card", "#FFFDF7")
        card_stroke = self.palette.get("card_stroke", "#7A6852")

        is_compact = self.chrome_mode == "legacy_inset" or (
            self.chrome_mode == "external" and self.pixel_height >= 680
        )
        safe_y = self.stage_safe_center_y()

        header = self.make_header(kicker_s, title_s, kicker_color=accent_col, title_color=fg_ink)
        ax_h = 2.65 if (self.chrome_mode == "external" and self.pixel_height >= 680) else (3.05 if is_compact else 3.70)
        ax_w = 7.6 if is_compact else 8.4
        axes = self.make_axes([0, 10, 2], [0, c0 * 1.28, 50], x_length=ax_w, y_length=ax_h)
        axes.move_to(LEFT * 2.05 + UP * (safe_y - 0.36))

        hour_labels = [(0, "16:00"), (2, "18:00"), (4, "20:00"), (6, "22:00"), (8, "00:00"), (10, "02:00")]
        x_ticks = VGroup(
            *[
                self.cjk_text(lbl, font_size=13, color=fg_muted).next_to(
                    axes.c2p(xv, 0), DOWN, buff=0.14
                )
                for xv, lbl in hour_labels
            ]
        )
        y_ticks = VGroup(
            *[
                self.cjk_text(f"{yv}mg", font_size=12, color=fg_muted).next_to(axes.c2p(0, yv), LEFT, buff=0.18)
                for yv in [0, 100, 200]
            ]
        )

        fast_fn = lambda t: c0 * (0.5 ** (t / hl))
        slow_fn = lambda t: c0 * (0.5 ** (t / hl_slow))
        c_fast = axes.plot(fast_fn, x_range=[0, 9.7], color=curve_col, stroke_width=5.5)
        c_fast_area = axes.get_area(c_fast, x_range=[0, 9.7], color=curve_col, opacity=0.16)
        c_slow = axes.plot(slow_fn, x_range=[0, 9.7], color=slow_col, stroke_width=4)
        c_slow_dashed = DashedVMobject(c_slow, num_dashes=34)

        v_line = DashedLine(axes.c2p(7, 0), axes.c2p(7, fast_fn(7)), color=alert_col, stroke_width=3.5)
        mark_23 = DashedLine(axes.c2p(7, -10), axes.c2p(7, 10), color=alert_col, stroke_width=3.5)
        h_line = DashedLine(axes.c2p(0, fast_fn(7)), axes.c2p(7, fast_fn(7)), color=alert_col, stroke_width=2.5)
        dot_23 = Dot(axes.c2p(7, fast_fn(7)), radius=0.11, color=alert_col)
        lbl_23 = self.cjk_text(
            f"23:00 仍剩 {int(round(fast_fn(7)))}mg", font_size=14, weight=BOLD, color=alert_col
        ).move_to(axes.c2p(5.2, 62))
        dot_0 = Dot(axes.c2p(0, c0), radius=0.09, color="#B45309")
        lbl_0 = self.cjk_text(f"摄入 {int(c0)}mg", font_size=14, weight=BOLD, color="#B45309").next_to(
            dot_0, RIGHT, buff=0.20
        )
        eq_lbl = self.cjk_text(f"C(t) = {int(c0)} · 2^(−t / {int(hl)}h)", font_size=13, color=fg_muted).next_to(
            axes.c2p(3.8, c0 * 1.14), RIGHT, buff=0.10
        )
        slow_lbl = self.cjk_text(
            f"慢代谢 T½={int(hl_slow)}h ({int(round(slow_fn(7)))}mg)", font_size=12, weight=BOLD, color=slow_col
        ).next_to(axes.c2p(6.2, slow_fn(7) + 32), UP, buff=0.05)

        panel_x = 4.68
        panel_h = 3.25 if (self.chrome_mode == "external" and self.pixel_height >= 680) else (3.75 if is_compact else 4.10)
        bar_bg = RoundedRectangle(
            corner_radius=0.18,
            width=3.45,
            height=panel_h,
            stroke_color=card_stroke,
            stroke_width=2.5,
            fill_color=card_fill,
            fill_opacity=0.96,
        ).move_to(RIGHT * panel_x + UP * (safe_y - 0.30))
        bar_base_y = bar_bg.get_bottom()[1] + 0.56
        bar_max_h = max(1.45, panel_h - 1.55)
        b_title = self.cjk_text("深睡慢波对比", font_size=18, weight=BOLD, color=fg_ink).move_to(
            [panel_x, bar_bg.get_top()[1] - 0.38, 0]
        )
        b_norm = Rectangle(
            width=0.82, height=bar_max_h, fill_color="#0F766E", fill_opacity=0.88, stroke_width=0
        ).move_to([panel_x - 0.78, bar_base_y + bar_max_h / 2, 0])
        b_drop_h = bar_max_h * (1.0 - loss_pct / 100.0)
        b_caff = Rectangle(
            width=0.82, height=b_drop_h, fill_color=alert_col, fill_opacity=0.90, stroke_width=0
        ).move_to([panel_x + 0.78, bar_base_y + b_drop_h / 2, 0])
        b_l1 = self.cjk_text("无咖啡因", font_size=13, color=fg_muted).next_to(b_norm, DOWN, buff=0.12)
        b_l2 = self.cjk_text("下午摄入", font_size=13, color=alert_col).next_to(b_caff, DOWN, buff=0.12)
        b_p1 = self.cjk_text("100%", font_size=15, weight=BOLD, color="#0F766E").next_to(b_norm, UP, buff=0.10)
        b_p2 = self.cjk_text(f"-{int(loss_pct)}%", font_size=17, weight=BOLD, color=alert_col).next_to(
            b_caff, UP, buff=0.10
        )

        self.play(FadeIn(header[0]), Write(header[1]), Create(axes), FadeIn(x_ticks), FadeIn(y_ticks), run_time=0.8)
        self.play(FadeIn(dot_0), FadeIn(lbl_0), Create(c_fast), FadeIn(c_fast_area), FadeIn(eq_lbl), run_time=1.3)
        self.play(Create(v_line), Create(mark_23), Create(h_line), FadeIn(dot_23, scale=1.35), FadeIn(lbl_23), run_time=1.0)
        self.play(Create(c_slow_dashed), FadeIn(slow_lbl), run_time=1.0)
        self.play(FadeIn(bar_bg), FadeIn(b_title), GrowFromEdge(b_norm, DOWN), FadeIn(b_l1), FadeIn(b_p1), run_time=0.9)
        self.play(GrowFromEdge(b_caff, DOWN), FadeIn(b_l2), FadeIn(b_p2), run_time=0.9)
        self.pad_to_duration(5.9)
