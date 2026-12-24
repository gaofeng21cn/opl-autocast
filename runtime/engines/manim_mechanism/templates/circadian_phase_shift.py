"""Built-in Manim template: `circadian_phase_shift` (migrated to `templates/` on `OplMechanismScene`)."""

from __future__ import annotations

import math

from manim import Create, DOWN, FadeIn, TransformFromCopy, Write
from opl_manim_sdk import OplMechanismScene


class CircadianPhaseShiftScene(OplMechanismScene):
    def construct(self) -> None:
        def melatonin_base(x: float) -> float:
            return 0.08 + 0.86 * math.exp(-0.5 * ((x - 7.0) / 2.6) ** 2)

        def melatonin_suppressed(x: float) -> float:
            return 0.06 + 0.40 * math.exp(-0.5 * ((x - 8.6) / 2.9) ** 2)

        kicker_s = str(self.params.get("kicker") or "MANIMCE 3.0 · PANGO CJK")
        title_s = str(self.params.get("title") or "褪黑素曲线压制与相位推迟 (+90 min)")
        header = self.make_header(kicker_s, title_s)

        y_len = 2.85 if (self.chrome_mode == "external" and self.pixel_height >= 680) else 3.35
        axes = self.make_axes([0, 11, 2], [0, 1.05, 0.5], x_length=10.0, y_length=y_len)
        if self.chrome_mode != "external":
            axes.shift(DOWN * 0.18)

        bc = axes.plot(melatonin_base, x_range=[0, 10.6], color=self.palette.get("accent2", "#0F766E"), stroke_width=5)
        sc = axes.plot(melatonin_suppressed, x_range=[0, 10.6], color=self.palette.get("accent", "#3B82F6"), stroke_width=6)
        call = self.make_callout(
            axes.c2p(8.6, melatonin_suppressed(8.6)),
            str(self.params.get("callout") or "峰值推迟 +90 min"),
            color=self.palette.get("alert", "#DC2626"),
        )

        self.play(FadeIn(header[0]), Write(header[1]), Create(axes), run_time=0.9)
        self.play(Create(bc), run_time=0.9)
        self.play(TransformFromCopy(bc, sc), FadeIn(call), run_time=1.1)
        self.pad_to_duration(2.9)
