"""Thin ManimCE SDK (`OplMechanismScene`) for `manim_mechanism` v3.0.0."""
from __future__ import annotations
import json, pathlib as _v4_pl, sys
from typing import Any
import numpy as np
from manim import BOLD, DOWN, LEFT, NORMAL, RIGHT, UP, Axes, Dot, Line, Rectangle, RoundedRectangle, Scene, Text, VGroup, config

for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / "workbench" / "scripts", _a):
        if (_c / "workbench_core" / "native_exec.py").is_file() and str(_c) not in sys.path:
            sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get

DEFAULT_TOKENS: dict[str, Any] = {
    "preset_id": "papercut_warm",
    "palette": {"bg0": "#F1EFE4", "bg1": "#E6E0CE", "ink": "#22302B", "muted": "#4B5D55", "accent": "#C2593F", "accent2": "#0F766E", "alert": "#DC2626", "card": "#FFFDF7", "card_stroke": "#7A6852", "bevel": "#B28559", "bevel_stroke": "#7A5B3E", "apron0": "#63432B", "apron1": "#4C321E", "badge_bg": "#2B1E14", "badge_stroke": "#D4A359"},
    "typography": {"font_cjk": "PingFang SC", "font_latin": "Inter", "font_mono": "JetBrains Mono"},
    "layout": {"width": 1280, "height": 720, "stage_height": 556, "apron_height": 164, "padding_x": 42, "evidence_pill_y": 606, "subtitle_y": 666},
}


def load_manim_job() -> dict[str, Any]:
    raw = _v4_cfg_get("manim_job_json", "").strip()
    return json.loads(raw) if raw else {"width": 1280, "height": 720, "fps": 24, "duration": 6.0, "transparent": False, "chrome_mode": "external", "theme_tokens": DEFAULT_TOKENS, "engine_params": {}}


JOB_CTX = load_manim_job()
WIDTH, HEIGHT = int(JOB_CTX.get("width") or 1280), int(JOB_CTX.get("height") or 720)
FRAME_W, FRAME_H = 14.222, 14.222 * (HEIGHT / float(max(1, WIDTH)))
config.frame_width, config.frame_height = FRAME_W, FRAME_H


class OplMechanismScene(Scene):
    """Base ManimCE scene binding `theme_tokens/v1`, transparent camera, and Pango CJK primitives."""

    def setup(self) -> None:
        super().setup()
        self.job = load_manim_job()
        self.params = dict(self.job.get("engine_params") or self.job)
        raw_t = self.job.get("theme_tokens") if isinstance(self.job.get("theme_tokens"), dict) else {}
        self.tokens = {"preset_id": raw_t.get("preset_id") or DEFAULT_TOKENS["preset_id"], **{k: {**DEFAULT_TOKENS[k], **(raw_t.get(k) or {})} for k in ("palette", "typography", "layout")}}
        self.palette, self.typography, self.layout = self.tokens["palette"], self.tokens["typography"], self.tokens["layout"]
        self.pixel_width, self.pixel_height = int(self.job.get("width") or 1280), int(self.job.get("height") or 720)
        self.fps, self.target_duration = int(self.job.get("fps") or 24), float(self.job.get("duration") or 6.0)
        self.frame_w, self.frame_h = FRAME_W, FRAME_W * (self.pixel_height / float(max(1, self.pixel_width)))
        self.transparent, self.chrome_mode = bool(self.job.get("transparent", False)), str(self.job.get("chrome_mode") or "external")
        self.font_cjk = str(self.params.get("font") or self.typography.get("font_cjk") or "PingFang SC")
        self.camera.background_opacity = 0.0 if self.transparent else 1.0
        if not self.transparent:
            self.camera.background_color = self.palette.get("bg0", "#F1EFE4")
        if self.chrome_mode == "legacy_inset" and not self.transparent:
            b, fw, fh = self.palette.get("bevel", "#B28559"), self.frame_w, self.frame_h
            self.add(
                Rectangle(width=fw, height=0.14, fill_color=b, fill_opacity=1, stroke_width=0).move_to([0, -fh / 2 + 0.07, 0]),
                Rectangle(width=fw, height=0.12, fill_color=b, fill_opacity=1, stroke_width=0).move_to([0, fh / 2 - 0.06, 0]),
                Rectangle(width=0.14, height=fh, fill_color=b, fill_opacity=1, stroke_width=0).move_to([-fw / 2 + 0.07, 0, 0]),
                Rectangle(width=0.14, height=fh, fill_color=b, fill_opacity=1, stroke_width=0).move_to([fw / 2 - 0.07, 0, 0]),
            )

    def stage_safe_center_y(self) -> float:
        if self.chrome_mode == "external" and self.pixel_height >= 680:
            return self.frame_h * max(0.0, (self.pixel_height - float(self.layout.get("stage_height") or 556)) / float(self.pixel_height)) * 0.42
        return 0.0

    def cjk_text(self, text: str, font_size: int = 24, color: str | None = None, weight: str = NORMAL, **kwargs: Any) -> Text:
        return Text(str(text), font=self.font_cjk, font_size=font_size, color=color or self.palette.get("ink", "#22302B"), weight=weight, **kwargs)

    def make_header(self, kicker: str, title: str, *, kicker_color: str | None = None, title_color: str | None = None, top_buff: float | None = None, left_buff: float = 0.62) -> VGroup:
        eff_top = top_buff if top_buff is not None else (0.38 if self.chrome_mode == "legacy_inset" else 0.52)
        k_mob = self.cjk_text(kicker, font_size=16, color=kicker_color or self.palette.get("accent", "#C2593F"), weight=BOLD).to_edge(UP, buff=eff_top).to_edge(LEFT, buff=left_buff)
        t_mob = self.cjk_text(title, font_size=27 if self.chrome_mode == "legacy_inset" else 29, color=title_color or self.palette.get("ink", "#22302B"), weight=BOLD).next_to(k_mob, DOWN, buff=0.12, aligned_edge=LEFT)
        return VGroup(k_mob, t_mob)

    def make_axes(self, x_range: list[float], y_range: list[float], x_length: float = 8.0, y_length: float = 3.2, **kwargs: Any) -> Axes:
        axis_cfg = {"color": self.palette.get("muted", "#4B5D55"), "include_tip": True, **(kwargs.pop("axis_config", None) or {})}
        return Axes(x_range=x_range, y_range=y_range, x_length=x_length, y_length=y_length, axis_config=axis_cfg, **kwargs).move_to(np.array([0.0, self.stage_safe_center_y() - 0.36, 0.0]))

    def make_callout(self, anchor_point: Any, text: str, *, color: str | None = None, offset: Any = None, font_size: int = 16) -> VGroup:
        col, off, pt = color or self.palette.get("accent", "#C2593F"), (offset if offset is not None else UP * 0.62 + RIGHT * 0.85), np.array(anchor_point, dtype=float)
        lbl = self.cjk_text(text, font_size=font_size, color=col, weight=BOLD)
        pill = RoundedRectangle(corner_radius=0.12, width=max(1.2, lbl.width + 0.48), height=max(0.42, lbl.height + 0.32), fill_color=self.palette.get("card", "#FFFDF7"), fill_opacity=0.95, stroke_color=col, stroke_width=2.4).move_to(pt + np.array(off, dtype=float))
        lbl.move_to(pill.get_center())
        return VGroup(Line(pt, pill.get_edge_center(LEFT if off[0] >= 0 else RIGHT), color=col, stroke_width=2.4), Dot(pt, radius=0.09, color=col), pill, lbl)

    def pad_to_duration(self, elapsed: float) -> None:
        if (rem := self.target_duration - float(elapsed)) > 0.02:
            self.wait(rem)
