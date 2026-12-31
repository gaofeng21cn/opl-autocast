#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mobile thumbnail visual critic (Tier A deterministic 360px + Tier B optional VLM)
and realistic Xiaohongshu-style 2-column mobile feed contact-sheet renderer.
"""
from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import base64
import io
import json
import os
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont
except ModuleNotFoundError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]


def _clamp(v: float, lo: float = 0.0, hi: float = 10.0) -> float:
    return max(lo, min(hi, float(v)))


def _load_preview_font(size: int, bold: bool = False) -> Any:
    if ImageFont is None:
        return None
    home = Path.home() / "Library/Fonts"
    names = (
        ("NotoSansCJKsc-Bold.otf", "NotoSansCJKsc-Medium.otf")
        if bold
        else ("NotoSansCJKsc-Regular.otf", "NotoSansCJKsc-Medium.otf")
    )
    cands = [str(home / n) for n in names] + [
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for fp in cands:
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _to_thumbnail_rgb(img_or_path: Any, target_width: int = 360) -> Any:
    if isinstance(img_or_path, (str, Path)):
        with Image.open(img_or_path) as raw:
            im = raw.convert("RGB")
    else:
        im = img_or_path.convert("RGB")
    w, h = im.size
    if w <= 0 or h <= 0:
        return im
    tw = max(120, int(target_width))
    th = max(90, int(round(h * (tw / float(w)))))
    return im.resize((tw, th), Image.Resampling.LANCZOS)


def evaluate_cover_mobile_critic(
    img_or_path: Any,
    *,
    layout_qa: dict[str, Any] | None = None,
    head_font_size: int = 64,
    fg_bg_luma_delta: float | None = None,
    wcag_min_ratio: float | None = None,
    semantic_match_score: float | None = None,
    target_width: int = 360,
) -> dict[str, Any]:
    """Tier A deterministic 360px mobile thumbnail critic scoring legibility, contrast, spacing & semantic fit."""
    if Image is None:
        return {"ok": False, "overall_10": 0.0, "reason": "pillow_missing"}

    thumb = _to_thumbnail_rgb(img_or_path, target_width=target_width)
    arr = np.asarray(thumb, dtype=np.float32) / 255.0
    luma = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
    h, w = luma.shape
    issues: list[str] = []

    # Edge energy at real mobile card size (proxy for stroke crispness & headline contrast).
    gx = np.abs(luma[:, 2:] - luma[:, :-2])
    gy = np.abs(luma[2:, :] - luma[:-2, :])
    edge = 0.5 * (gx[:-2, :] + gy[:, :-2])
    edge_p95 = float(np.percentile(edge, 95))
    edge_mean = float(edge.mean())

    # 1. Mobile legibility (font floor + WCAG + 360px edge crispness).
    if head_font_size >= 64:
        font_score = 10.0
    elif head_font_size >= 52:
        font_score = 8.8 + (head_font_size - 52) / 12.0 * 1.0
    elif head_font_size >= 44:
        font_score = 7.4 + (head_font_size - 44) / 8.0 * 1.4
    elif head_font_size >= 36:
        font_score = 5.8 + (head_font_size - 36) / 8.0 * 1.6
    else:
        font_score = max(2.5, 5.8 - (36 - head_font_size) * 0.25)
        issues.append(f"small_mobile_headline_font:{head_font_size}px")

    if wcag_min_ratio is None:
        wcag_score = 8.2
    elif wcag_min_ratio >= 7.0:
        wcag_score = 10.0
    elif wcag_min_ratio >= 4.5:
        wcag_score = 8.4 + (wcag_min_ratio - 4.5) / 2.5 * 1.4
    elif wcag_min_ratio >= 3.0:
        wcag_score = 6.2 + (wcag_min_ratio - 3.0) / 1.5 * 2.0
        issues.append(f"borderline_wcag_contrast:{wcag_min_ratio:.2f}")
    else:
        wcag_score = max(1.0, wcag_min_ratio / 3.0 * 5.0)
        issues.append(f"low_wcag_contrast:{wcag_min_ratio:.2f}")

    crisp_score = _clamp(4.0 + edge_p95 * 14.0, 2.0, 10.0)
    legibility_10 = _clamp(0.45 * font_score + 0.35 * wcag_score + 0.20 * crisp_score)

    # 2. Foreground-background separation.
    if fg_bg_luma_delta is not None:
        if fg_bg_luma_delta >= 0.30:
            sep_10 = 9.5 + min(0.5, (fg_bg_luma_delta - 0.30) * 1.6)
        elif fg_bg_luma_delta >= 0.20:
            sep_10 = 8.0 + (fg_bg_luma_delta - 0.20) / 0.10 * 1.5
        elif fg_bg_luma_delta >= 0.12:
            sep_10 = 6.0 + (fg_bg_luma_delta - 0.12) / 0.08 * 2.0
            issues.append(f"weak_fg_bg_separation:{fg_bg_luma_delta:.2f}")
        else:
            sep_10 = max(2.5, fg_bg_luma_delta / 0.12 * 5.8)
            issues.append(f"muddy_cutout_mount:{fg_bg_luma_delta:.2f}")
    else:
        # Fallback: measure global luminance dynamic range (p95 - p10) at 360px.
        dr = float(np.percentile(luma, 95) - np.percentile(luma, 10))
        sep_10 = _clamp(3.0 + dr * 8.2, 2.0, 9.8)

    # 3. Breathing room / clutter balance (avoid barren or overcrowded cards).
    border_px = np.concatenate([
        luma[:6, :].ravel(),
        luma[-6:, :].ravel(),
        luma[:, :6].ravel(),
        luma[:, -6:].ravel(),
    ])
    bg_med = float(np.median(border_px))
    active_frac = float((np.abs(luma - bg_med) > 0.11).mean())
    if 0.26 <= active_frac <= 0.72:
        breath_10 = 9.4 - abs(active_frac - 0.48) * 3.0
    elif active_frac < 0.26:
        breath_10 = max(4.5, 9.4 - (0.26 - active_frac) * 18.0)
        if active_frac < 0.14:
            issues.append(f"sparse_visual_mass:{active_frac:.2f}")
    else:
        breath_10 = max(4.8, 9.4 - (active_frac - 0.72) * 14.0)
    if edge_mean > 0.115:
        breath_10 -= min(2.2, (edge_mean - 0.115) * 30.0)
        issues.append(f"cluttered_360px_texture:{edge_mean:.3f}")
    breath_10 = _clamp(breath_10)

    # 4. Semantic fit (from SemanticCutoutRanker or curated override).
    if semantic_match_score is None:
        sem_10 = 8.2
    else:
        sv = float(semantic_match_score)
        if sv <= 1.0:
            sem_10 = _clamp(5.0 + sv * 5.0, 3.0, 10.0)
        else:
            sem_10 = _clamp(sv, 0.0, 10.0)
        if sem_10 < 6.0:
            issues.append(f"weak_semantic_cutout_fit:{sem_10:.1f}")

    # Apply hard layout QA penalty if bbox QA reported issues.
    if isinstance(layout_qa, dict) and layout_qa.get("ok") is False:
        issues.append("layout_qa_failed")
        legibility_10 = min(legibility_10, 4.0)

    overall_10 = _clamp(0.38 * legibility_10 + 0.24 * sep_10 + 0.20 * breath_10 + 0.18 * sem_10)
    ok = (
        overall_10 >= 7.0
        and legibility_10 >= 6.5
        and (wcag_min_ratio is None or wcag_min_ratio >= 3.0)
    )
    return {
        "ok": bool(ok),
        "tier": "tier_a_deterministic_360px",
        "target_size": [w, h],
        "overall_10": round(overall_10, 2),
        "mobile_legibility_10": round(legibility_10, 2),
        "fg_bg_separation_10": round(sep_10, 2),
        "breathing_room_10": round(breath_10, 2),
        "semantic_fit_10": round(sem_10, 2),
        "active_occupancy": round(active_frac, 3),
        "edge_mean_360": round(edge_mean, 4),
        "issues": issues,
    }


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    txt = str(raw_text or "").strip()
    if txt.startswith("```"):
        txt = txt.split("\n", 1)[-1]
        if txt.endswith("```"):
            txt = txt.rsplit("```", 1)[0]
    start = txt.find("{")
    end = txt.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(txt[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def evaluate_cover_with_vlm(
    img_or_path: Any,
    *,
    title: str,
    subtitle: str = "",
    series_title: str = "",
    target_width: int = 360,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Optional Tier B VLM Critic on the 360px downscaled mobile thumbnail (fail-open)."""
    if Image is None:
        return {"vlm_used": False, "skipped_reason": "pillow_missing"}

    base_url = _v4_cfg_get('cover_vlm_base_url', "").strip()
    api_key = _v4_cfg_get('cover_vlm_api_key', "").strip()
    model = _v4_cfg_get('cover_vlm_model', "").strip()
    provider = "openai_compat"
    if not (base_url and api_key and model):
        if os.environ.get("OPENAI_API_KEY", "").strip():
            base_url = "https://api.openai.com/v1"
            api_key = os.environ["OPENAI_API_KEY"].strip()
            model = model or "gpt-4o-mini"
        elif os.environ.get("GEMINI_API_KEY", "").strip():
            provider = "gemini"
            api_key = os.environ["GEMINI_API_KEY"].strip()
            model = model or "gemini-2.5-flash"
        else:
            return {"vlm_used": False, "skipped_reason": "no_vlm_endpoint_configured"}

    thumb = _to_thumbnail_rgb(img_or_path, target_width=target_width)
    buf = io.BytesIO()
    thumb.save(buf, format="PNG", optimize=True)
    b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
    prompt = (
        "你是资深新媒体封面总监。请以手机双列瀑布流 360px 缩略图视角评审这张封面。\n"
        f"系列名：{series_title}\n主标题：{title}\n副标题：{subtitle}\n"
        "请只返回严格 JSON："
        '{"semantic_fit_10": 0-10, "mobile_legibility_10": 0-10, "aesthetic_hierarchy_10": 0-10, '
        '"compliance_safe": true/false, "issues": [], "suggested_delta": "", "pass": true/false}'
    )

    try:
        if provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            body = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/png", "data": b64_png}},
                        ]
                    }
                ],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = (
                (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text")
                or ""
            )
        else:
            url = base_url.rstrip("/") + "/chat/completions"
            body = {
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                        ],
                    }
                ],
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        parsed = _parse_json_object(txt)
        if not parsed:
            return {"vlm_used": False, "skipped_reason": "unparseable_vlm_json"}
        return {"vlm_used": True, "provider": provider, "model": model, **parsed}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"vlm_used": False, "skipped_reason": f"vlm_error:{type(exc).__name__}"}


def build_mobile_feed_preview_sheet(
    items: list[dict[str, Any]],
    out_png: Path | str,
    *,
    cols: int = 2,
    header_title: str = "小红书手机双列瀑布流 360px 拟真预览",
) -> Path:
    """Render a realistic light-mode mobile 2-column feed preview with telemetry pills."""
    out_p = Path(out_png)
    cols = max(1, int(cols))
    n = len(items)
    rows = (n + cols - 1) // cols
    card_w, img_h = 360, 270
    card_h = img_h + 108
    gap = 18
    pad_x, pad_top, pad_bot = 24, 68, 24
    canvas_w = pad_x * 2 + cols * card_w + (cols - 1) * gap
    canvas_h = pad_top + rows * card_h + (rows - 1) * gap + pad_bot

    sheet = Image.new("RGB", (canvas_w, canvas_h), (244, 245, 247))
    dr = ImageDraw.Draw(sheet)
    f_hdr = _load_preview_font(22, bold=True)
    f_ttl = _load_preview_font(16, bold=True)
    f_meta = _load_preview_font(13, bold=False)

    dr.rectangle((0, 0, canvas_w, 50), fill=(255, 255, 255))
    dr.line([(0, 50), (canvas_w, 50)], fill=(228, 231, 235), width=1)
    dr.text((pad_x, 12), header_title, font=f_hdr, fill=(24, 28, 34))

    for idx, it in enumerate(items):
        r, c = divmod(idx, cols)
        x = pad_x + c * (card_w + gap)
        y = pad_top + r * (card_h + gap)
        # Card background with soft border.
        dr.rounded_rectangle((x, y, x + card_w, y + card_h), radius=14, fill=(255, 255, 255), outline=(228, 231, 235), width=1)

        img_p = Path(it["image_path"])
        with Image.open(img_p) as raw:
            thumb = raw.convert("RGB").resize((card_w, img_h), Image.Resampling.LANCZOS)
        # Mask top rounded corners.
        mask = Image.new("L", (card_w, img_h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, card_w, img_h), radius=14, corners=(True, True, False, False), fill=255)
        sheet.paste(thumb, (x, y), mask)

        title = str(it.get("feed_title") or it.get("title") or "")
        # Simple 2-line wrap fitting card_w - 24.
        lines: list[str] = []
        cur = ""
        for ch in title:
            cand = cur + ch
            bw = dr.textbbox((0, 0), cand, font=f_ttl)[2]
            if cur and bw > card_w - 24:
                lines.append(cur)
                cur = ch
                if len(lines) >= 2:
                    break
            else:
                cur = cand
        if cur and len(lines) < 2:
            lines.append(cur)
        ty = y + img_h + 10
        for ln in lines[:2]:
            dr.text((x + 12, ty), ln, font=f_ttl, fill=(28, 32, 38))
            ty += 22

        meta_1 = str(it.get("meta_line_1") or "")
        meta_2 = str(it.get("meta_line_2") or "")
        if meta_1:
            dr.text((x + 12, y + img_h + 58), meta_1, font=f_meta, fill=(26, 92, 86))
        if meta_2:
            dr.text((x + 12, y + img_h + 79), meta_2, font=f_meta, fill=(96, 102, 112))

    out_p.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_p, format="PNG", optimize=True)
    return out_p


__all__ = [
    "build_mobile_feed_preview_sheet",
    "evaluate_cover_mobile_critic",
    "evaluate_cover_with_vlm",
]
