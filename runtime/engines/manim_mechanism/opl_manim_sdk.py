"""Thin ManimCE SDK (`OplMechanismScene`) for `manim_mechanism` v3.0.0.

Reads `OPL_MANIM_JOB_JSON` environment payload, locks frame coordinates cleanly to target aspect ratio,
injects `opl.theme_tokens.v1` palette/typography/layout, supports RGBA transparent background (`transparent=True`),
and decouples stage chrome (`chrome_mode='external'`) while preserving `legacy_inset` compatibility.
"""

from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import json
import os
from typing import Any

import numpy as np
from manim import (
    BOLD,
    DOWN,
    LEFT,
    NORMAL,
    RIGHT,
    UP,
    Axes,
    Dot,
    Line,
    Rectangle,
    RoundedRectangle,
    Scene,
    Text,
    VGroup,
    config,
)

DEFAULT_TOKENS: dict[str, Any] = {
    "preset_id": "papercut_warm",
    "palette": {
        "bg0": "#F1EFE4",
        "bg1": "#E6E0CE",
        "ink": "#22302B",
        "muted": "#4B5D55",
        "accent": "#C2593F",
        "accent2": "#0F766E",
        "alert": "#DC2626",
        "card": "#FFFDF7",
        "card_stroke": "#7A6852",
        "bevel": "#B28559",
        "bevel_stroke": "#7A5B3E",
        "apron0": "#63432B",
        "apron1": "#4C321E",
        "badge_bg": "#2B1E14",
        "badge_stroke": "#D4A359",
    },
    "typography": {
        "font_cjk": "PingFang SC",
        "font_latin": "Inter",
        "font_mono": "JetBrains Mono",
    },
    "layout": {
        "width": 1280,
        "height": 720,
        "stage_height": 556,
        "apron_height": 164,
        "padding_x": 42,
        "evidence_pill_y": 606,
        "subtitle_y": 666,
    },
}


def load_manim_job() -> dict[str, Any]:
    raw = _v4_cfg_get('manim_job_json', "").strip()
    if not raw:
        return {
            "width": 1280,
            "height": 720,
            "fps": 24,
            "duration": 6.0,
            "transparent": False,
            "chrome_mode": "external",
            "theme_tokens": DEFAULT_TOKENS,
            "engine_params": {},
        }
    return json.loads(raw)


JOB_CTX = load_manim_job()
WIDTH = int(JOB_CTX.get("width") or 1280)
HEIGHT = int(JOB_CTX.get("height") or 720)
FRAME_W = 14.222
FRAME_H = FRAME_W * (HEIGHT / float(max(1, WIDTH)))
config.frame_width = FRAME_W
config.frame_height = FRAME_H


class OplMechanismScene(Scene):
    """Base ManimCE scene binding `theme_tokens/v1`, transparent camera, and Pango CJK primitives."""

    def setup(self) -> None:
        super().setup()
        self.job: dict[str, Any] = load_manim_job()
        self.params: dict[str, Any] = dict(self.job.get("engine_params") or self.job)
        raw_tokens = self.job.get("theme_tokens") if isinstance(self.job.get("theme_tokens"), dict) else {}
        self.tokens: dict[str, Any] = {
            "preset_id": raw_tokens.get("preset_id") or DEFAULT_TOKENS["preset_id"],
            "palette": {**DEFAULT_TOKENS["palette"], **(raw_tokens.get("palette") or {})},
            "typography": {**DEFAULT_TOKENS["typography"], **(raw_tokens.get("typography") or {})},
            "layout": {**DEFAULT_TOKENS["layout"], **(raw_tokens.get("layout") or {})},
        }
        self.palette: dict[str, str] = self.tokens["palette"]
        self.typography: dict[str, str] = self.tokens["typography"]
        self.layout: dict[str, Any] = self.tokens["layout"]
        self.pixel_width: int = int(self.job.get("width") or 1280)
        self.pixel_height: int = int(self.job.get("height") or 720)
        self.fps: int = int(self.job.get("fps") or 24)
        self.target_duration: float = float(self.job.get("duration") or 6.0)
        self.frame_w: float = FRAME_W
        self.frame_h: float = FRAME_W * (self.pixel_height / float(max(1, self.pixel_width)))
        self.transparent: bool = bool(self.job.get("transparent", False))
        self.chrome_mode: str = str(self.job.get("chrome_mode") or "external")
        self.font_cjk: str = str(self.params.get("font") or self.typography.get("font_cjk") or "PingFang SC")

        if self.transparent:
            self.camera.background_opacity = 0.0
        else:
            self.camera.background_opacity = 1.0
            self.camera.background_color = self.palette.get("bg0", "#F1EFE4")

        if self.chrome_mode == "legacy_inset" and not self.transparent:
            bevel = self.palette.get("bevel", "#B28559")
            oak_bot = Rectangle(
                width=self.frame_w, height=0.14, fill_color=bevel, fill_opacity=1, stroke_width=0
            ).move_to([0, -self.frame_h / 2 + 0.07, 0])
            oak_top = Rectangle(
                width=self.frame_w, height=0.12, fill_color=bevel, fill_opacity=1, stroke_width=0
            ).move_to([0, self.frame_h / 2 - 0.06, 0])
            oak_l = Rectangle(
                width=0.14, height=self.frame_h, fill_color=bevel, fill_opacity=1, stroke_width=0
            ).move_to([-self.frame_w / 2 + 0.07, 0, 0])
            oak_r = Rectangle(
                width=0.14, height=self.frame_h, fill_color=bevel, fill_opacity=1, stroke_width=0
            ).move_to([self.frame_w / 2 - 0.07, 0, 0])
            self.add(oak_bot, oak_top, oak_l, oak_r)

    def stage_safe_center_y(self) -> float:
        """Compute vertical center offset keeping graphics above the bottom stage apron when `chrome_mode=='external'`."""
        if self.chrome_mode == "external" and self.pixel_height >= 680:
            stage_h = float(self.layout.get("stage_height") or 556)
            apron_frac = max(0.0, (self.pixel_height - stage_h) / float(self.pixel_height))
            return self.frame_h * apron_frac * 0.42
        return 0.0

    def cjk_text(
        self,
        text: str,
        font_size: int = 24,
        color: str | None = None,
        weight: str = NORMAL,
        **kwargs: Any,
    ) -> Text:
        return Text(
            str(text),
            font=self.font_cjk,
            font_size=font_size,
            color=color or self.palette.get("ink", "#22302B"),
            weight=weight,
            **kwargs,
        )

    def make_header(
        self,
        kicker: str,
        title: str,
        *,
        kicker_color: str | None = None,
        title_color: str | None = None,
        top_buff: float | None = None,
        left_buff: float = 0.62,
    ) -> VGroup:
        eff_top_buff = top_buff if top_buff is not None else (0.38 if self.chrome_mode == "legacy_inset" else 0.52)
        k_mob = self.cjk_text(
            kicker,
            font_size=16,
            color=kicker_color or self.palette.get("accent", "#C2593F"),
            weight=BOLD,
        )
        k_mob.to_edge(UP, buff=eff_top_buff).to_edge(LEFT, buff=left_buff)
        t_size = 27 if self.chrome_mode == "legacy_inset" else 29
        t_mob = self.cjk_text(
            title,
            font_size=t_size,
            color=title_color or self.palette.get("ink", "#22302B"),
            weight=BOLD,
        )
        t_mob.next_to(k_mob, DOWN, buff=0.12, aligned_edge=LEFT)
        return VGroup(k_mob, t_mob)

    def make_axes(
        self,
        x_range: list[float],
        y_range: list[float],
        x_length: float = 8.0,
        y_length: float = 3.2,
        **kwargs: Any,
    ) -> Axes:
        axis_cfg = {"color": self.palette.get("muted", "#4B5D55"), "include_tip": True}
        if isinstance(kwargs.get("axis_config"), dict):
            axis_cfg.update(kwargs.pop("axis_config"))
        ax = Axes(
            x_range=x_range,
            y_range=y_range,
            x_length=x_length,
            y_length=y_length,
            axis_config=axis_cfg,
            **kwargs,
        )
        cy = self.stage_safe_center_y()
        ax.move_to(np.array([0.0, cy - 0.36, 0.0]))
        return ax

    def make_callout(
        self,
        anchor_point: Any,
        text: str,
        *,
        color: str | None = None,
        offset: Any = None,
        font_size: int = 16,
    ) -> VGroup:
        col = color or self.palette.get("accent", "#C2593F")
        off = offset if offset is not None else (UP * 0.62 + RIGHT * 0.85)
        pt = np.array(anchor_point, dtype=float)
        box_center = pt + np.array(off, dtype=float)
        lbl = self.cjk_text(text, font_size=font_size, color=col, weight=BOLD)
        pad_x, pad_y = 0.24, 0.16
        pill = RoundedRectangle(
            corner_radius=0.12,
            width=max(1.2, lbl.width + pad_x * 2),
            height=max(0.42, lbl.height + pad_y * 2),
            fill_color=self.palette.get("card", "#FFFDF7"),
            fill_opacity=0.95,
            stroke_color=col,
            stroke_width=2.4,
        ).move_to(box_center)
        lbl.move_to(pill.get_center())
        dot = Dot(pt, radius=0.09, color=col)
        leader = Line(pt, pill.get_edge_center(LEFT if off[0] >= 0 else RIGHT), color=col, stroke_width=2.4)
        return VGroup(leader, dot, pill, lbl)

    def pad_to_duration(self, elapsed: float) -> None:
        rem = self.target_duration - float(elapsed)
        if rem > 0.02:
            self.wait(rem)
