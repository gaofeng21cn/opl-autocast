#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DomainPack-parameterized 2.5D papercut 1440x1080 (4:3) episode cover composer & bundle verification primitives.

Implements AutoCast Submodule 6 (`Independent Cover & Bundle`) with zero hardcoded IPs, paths, or private personas:
- `compose_episode_cover(...)`: Native `1440x1080` (`4:3`, `2026-12-26-editorial-v6-museum-4x3`) museum-editorial &
  clinical-evidence poster composer with 6 framed orthogonal compositions, fail-closed cutout/slug/episode-number
  guards, lossless pixel-measured typography, and post-render bounding-box / quote-balance QA assertions.
- `stamp_locked_cover_into_bundle_doc(...)`: Cryptographically binds `cover_poster_sha256 === files["封面.jpg"]["sha256"]`.
- `has_verified_locked_cover(...)`, `read_image_dimensions_fast(...)`, `validate_srt_timing_aligned(...)`, `validate_score_doc_aligned(...)`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import sys
import time
import uuid
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import domain_pack as _dp  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ModuleNotFoundError:
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFilter = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

LEGACY_COVER_EDITION_V4 = "2026-12-22-editorial-v4-4x3"
# Poisoned v5 (`2026-12-25-editorial-v5-diverse-4x3`) is intentionally excluded from
# SUPPORTED_COVER_EDITIONS so no degraded/bypassed v5 cover can be reused by locked-cover gates.
DEPRECATED_COVER_EDITION_V5 = "2026-12-25-editorial-v5-diverse-4x3"
COVER_EDITION = "2026-12-26-editorial-v6-museum-4x3"
COVER_ENGINE_VERSION = "6.2"
SUPPORTED_COVER_EDITIONS: frozenset[str] = frozenset({LEGACY_COVER_EDITION_V4, COVER_EDITION})
COVER_WIDTH = 1440
COVER_HEIGHT = 1080
REQUIRED_COVER_DIMENSIONS: tuple[int, int] = (COVER_WIDTH, COVER_HEIGHT)

TEMPLATE_FAMILY_BY_LAYOUT: dict[int, str] = {
    0: "museum_framed",
    1: "museum_framed",
    2: "museum_framed",
    3: "museum_framed",
    4: "museum_framed",
    5: "museum_framed",
    6: "cinema_fullbleed",
    7: "duel_split",
    8: "editorial_bold",
}

EDITORIAL_PALETTES: list[tuple[str, str, str, str, str, str, str, bool]] = [
    ("#152842", "#1E385B", "#E8C170", "#FAF6EE", "#CBD8E8", "#E8C170", "#13233A", True),
    ("#F4EDE0", "#EAE0CE", "#94292B", "#1F2328", "#5A5247", "#94292B", "#FFF9F2", False),
    ("#7E3322", "#833624", "#F2D194", "#FFF8F0", "#F3D9C6", "#F2D194", "#592013", True),
    ("#173A31", "#204D42", "#DCB46E", "#F7F4EC", "#C5DDD5", "#DCB46E", "#132F27", True),
    ("#221E1F", "#2F292B", "#E59A3C", "#FAF6EE", "#D3C8C0", "#E59A3C", "#1D1819", True),
    ("#19404A", "#225360", "#F9B096", "#F6F6F2", "#C4DCE2", "#F9B096", "#15282E", True),
    ("#EFE3CA", "#E3D3B3", "#8B3912", "#241914", "#5C493C", "#241914", "#F6ECDA", False),
    ("#301F38", "#412B4C", "#E4C47E", "#FAF5EE", "#D8C7E0", "#E4C47E", "#26172D", True),
    ("#27323B", "#34424E", "#68BFA0", "#F5F8FA", "#C4D1DC", "#68BFA0", "#18232B", True),
    ("#691C1B", "#822524", "#EACA84", "#FFF8F0", "#EED1CC", "#EACA84", "#4E1211", True),
]

CLINICAL_PALETTES: list[tuple[str, str, str, str, str, str, str, bool]] = [
    ("#12393B", "#1A4D50", "#E8C374", "#F7FAF8", "#C3DFDE", "#E8C374", "#102E30", True),
    ("#F6F1E7", "#ECE3D3", "#1C5D5B", "#1B282A", "#4F5E5F", "#1C5D5B", "#F8FBF9", False),
    ("#172C46", "#213D5F", "#72C6B7", "#F5F8FC", "#C5D6E8", "#72C6B7", "#112438", True),
    ("#F7EFE8", "#EDE0D4", "#A63834", "#241C1B", "#5E4E4B", "#A63834", "#FFF8F6", False),
    ("#1E382E", "#284B3E", "#E6B86E", "#F6F8F4", "#C6DDD2", "#E6B86E", "#162B23", True),
    ("#2A223A", "#392E4F", "#E8BE7B", "#FAF7FC", "#D6CBE6", "#E8BE7B", "#211A2E", True),
    ("#EEF3F4", "#DFE9EC", "#1F4B6E", "#182430", "#4B5D6E", "#1F4B6E", "#F7FAFC", False),
    ("#5E2226", "#782C31", "#F0CF92", "#FFF8F5", "#EED2CE", "#F0CF92", "#47171A", True),
    ("#F4ECDC", "#E7DAC1", "#8C4A22", "#241B14", "#5B4A3C", "#241B14", "#F8F1E3", False),
    ("#1E2E38", "#293F4C", "#F49E80", "#F5F8FA", "#C4D3DC", "#F49E80", "#16232B", True),
]

_USER_FONTS_DIR = Path.home() / "Library/Fonts"
FONT_BOLD_CANDIDATES = [
    (str(_USER_FONTS_DIR / "NotoSansCJKsc-Bold.otf"), 0),
    (str(_USER_FONTS_DIR / "NotoSansCJKsc-Medium.otf"), 0),
    (str(_USER_FONTS_DIR / "NotoSansCJKsc-Regular.otf"), 0),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2),
    ("/System/Library/Fonts/PingFang.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
]
FONT_SERIF_CANDIDATES = [
    (str(_USER_FONTS_DIR / "NotoSerifCJKsc-Bold.otf"), 0),
    (str(_USER_FONTS_DIR / "NotoSerifCJKsc-SemiBold.otf"), 0),
    (str(_USER_FONTS_DIR / "NotoSerifCJKsc-Regular.otf"), 0),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 1),
    ("/System/Library/Fonts/PingFang.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", 0),
]
_CJK_FONT_CACHE: dict[tuple[int, bool, str], Any] = {}

NO_SPLIT_WORDS = (
    "为什么", "为何", "如何", "怎么", "背后", "真名", "底牌", "密码", "破案记", "图书馆",
    "超音速", "人类学", "中世纪", "博物馆", "地中海", "青铜器", "印欧语", "古印欧语", "黑匣子",
    "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经", "农业软食", "智齿阻生",
    "尼伯龙根", "罗兰之歌", "格萨尔", "勃艮第", "摩诃婆罗多", "镀金痰盂", "前后台", "戈夫曼",
    "菜市场", "活化石", "脱口秀", "说书场", "红毯上", "金痰盂", "魔鬼的", "餐桌上",
    "BI-RADS", "TI-RADS", "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松",
    "甘油三酯", "肿瘤标志物", "特应性皮炎", "玫瑰痤疮", "强直性脊柱炎", "红斑狼疮", "类风湿",
    "静脉曲张", "电子喉镜", "鼻内镜", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇",
    "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜",
    "脂肪肝", "转氨酶", "胆红素", "胆结石", "胰腺炎", "结直肠", "围绝经", "更年期",
    "颈椎病", "前列腺", "肾结石", "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼",
    "干眼症", "耳石症", "偏头痛", "鼻窦炎", "牙周炎", "种植牙", "胰岛素", "血常规",
    "螺内酯", "醛固酮", "肾上腺", "糖耐量", "甲减", "双相", "小剂量", "达标",
    "血脂", "血糖", "血压", "尿酸", "血钾", "肾素", "他汀", "痛风", "结节", "息肉",
    "骨龄", "英文", "科普", "同样", "达标线",
    "助眠药", "安眠药", "盲测", "双盲", "磁疗", "富兰克林", "拆穿", "跌倒", "防摔", "复核",
    "大脖子", "氟斑牙", "黄斑牙", "碘盐", "产房", "洗手", "药袋", "药盒", "剪散装",
    "定期随访", "造冰", "古冰窖",
)
BREAK_BEFORE_TOKENS = (
    "为什么", "为何", "如何", "怎么", "竟是", "竟然", "居然", "背后", "却是",
    "先看", "记住", "分清", "可能是", "可能", "加上", "先别", "千万", "不如", "对决",
)
BREAK_AFTER_CHARS = set("的与和及或：:，、？?！!｜|")
OPENING_PUNCT = set("“‘《（【([「『")
CLOSING_PUNCT = set("”’》）】)]」』，。、：:；;！!？?")
BRACKET_PAIRS: tuple[tuple[str, str], ...] = (
    ("“", "”"),
    ("‘", "’"),
    ("《", "》"),
    ("（", "）"),
    ("【", "】"),
    ("「", "」"),
    ("『", "』"),
    ("(", ")"),
    ("[", "]"),
)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_SNAKE_SLUG_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$", re.IGNORECASE)
_EP_PREFIX_RE = re.compile(r"^(\d{1,2})_")
_TRAILING_DANGLING_PUNCT = "，、：:；;,·- "
_SRT_TS_GUARD_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def read_image_dimensions_fast(path: Path | str) -> tuple[int, int] | None:
    """Dependency-free PNG/JPEG header parser returning `(width, height)`."""
    p = Path(path)
    try:
        with p.open("rb") as fh:
            head = fh.read(32)
            if len(head) < 10:
                return None
            if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
                w, h = struct.unpack(">II", head[16:24])
                return (int(w), int(h))
            if head[:2] == b"\xff\xd8":
                fh.seek(2)
                sof_markers = {
                    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                }
                while True:
                    b = fh.read(1)
                    if not b:
                        return None
                    if b != b"\xff":
                        continue
                    while b == b"\xff":
                        b = fh.read(1)
                    if not b:
                        return None
                    marker = b[0]
                    if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                        continue
                    len_bytes = fh.read(2)
                    if len(len_bytes) < 2:
                        return None
                    seg_len = struct.unpack(">H", len_bytes)[0]
                    if seg_len < 2:
                        return None
                    if marker in sof_markers:
                        sof = fh.read(5)
                        if len(sof) < 5:
                            return None
                        h, w = struct.unpack(">HH", sof[1:5])
                        return (int(w), int(h))
                    fh.seek(seg_len - 2, os.SEEK_CUR)
    except OSError:
        return None
    return None


def has_verified_locked_cover(doc: dict[str, Any] | None) -> bool:
    """Verify content-addressed 4:3 editorial cover binding in `bundle.json` metadata."""
    if not isinstance(doc, dict):
        return False
    if str(doc.get("cover_edition") or "").strip() not in SUPPORTED_COVER_EDITIONS:
        return False
    files_obj = doc.get("files") if isinstance(doc.get("files"), dict) else {}
    f_csha = str(((files_obj.get("封面.jpg") or {}).get("sha256")) or "").strip().lower()
    p_csha = str(doc.get("cover_poster_sha256") or "").strip().lower()
    if len(f_csha) != 64 or f_csha != p_csha:
        return False
    dims = doc.get("cover_dimensions")
    if not isinstance(dims, (list, tuple)) or len(dims) != 2:
        return False
    try:
        return (int(dims[0]), int(dims[1])) == REQUIRED_COVER_DIMENSIONS
    except (TypeError, ValueError):
        return False


def validate_score_doc_aligned(
    score_doc: dict[str, Any] | None,
    expected_duration_sec: float | None = None,
) -> tuple[bool, str]:
    """Fail-closed check rejecting bootstrap placeholder skeletons and drifted `score.json` timelines."""
    if not isinstance(score_doc, dict):
        return (False, "invalid_score_doc")
    cues = score_doc.get("cues") or []
    dur = float(score_doc.get("duration") or 0.0)
    if not cues or dur <= 5.0:
        return (False, f"empty_cues_or_short_score_dur(cues={len(cues)},dur={dur})")
    starts = [round(float(c.get("start") or 0.0), 2) for c in cues]
    ends = [round(float(c.get("end") or 0.0), 2) for c in cues]
    if len(cues) >= 4 and len(set(starts)) <= 2:
        return (False, f"collapsed_cue_timestamps(cues={len(cues)},uniq_starts={len(set(starts))})")
    spans = [round(e - s, 2) for s, e in list(zip(starts, ends))[:10]]
    if len(spans) >= 6 and len(set(spans)) == 1 and spans[0] in (2.0, 2.5, 3.0, 3.2):
        return (False, f"uniform_bootstrap_skeleton_cues({spans[0]}s)")
    last_end = max(ends)
    if dur > 25.0 and (last_end < dur * 0.72 or last_end > dur + 3.0):
        return (False, f"cue_span_vs_score_dur_mismatch(last_cue={last_end:.2f},score_dur={dur:.2f})")
    if expected_duration_sec is not None and expected_duration_sec > 25.0:
        if abs(dur - float(expected_duration_sec)) > 2.8:
            return (False, f"score_dur_vs_audio_dur_drift(score={dur:.2f},audio={expected_duration_sec:.2f})")
    return (True, "ok")


def validate_srt_timing_aligned(
    srt_path: Path | str,
    expected_duration_sec: float | None = None,
) -> tuple[bool, str]:
    """Fail-closed check rejecting collapsed, dummy-stepped, or drifted SRT files."""
    p = Path(srt_path)
    if not p.is_file():
        return (False, f"missing_srt:{p.name}")
    try:
        raw = p.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return (False, f"unreadable_srt:{exc.errno}")
    times: list[tuple[float, float]] = []
    for m in _SRT_TS_GUARD_RE.finditer(raw):
        t0 = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0
        t1 = int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000.0
        times.append((t0, t1))
    if not times:
        return (False, "empty_srt_timestamps")
    uniq_starts = len({round(t[0], 2) for t in times})
    if len(times) >= 4 and uniq_starts <= 2:
        return (False, f"collapsed_srt_timestamps(cues={len(times)},uniq={uniq_starts})")
    spans = [round(t[1] - t[0], 2) for t in times[:10]]
    if len(spans) >= 6 and len(set(spans)) == 1 and spans[0] in (2.0, 2.5, 3.0, 3.2):
        return (False, f"uniform_bootstrap_skeleton_srt({spans[0]}s)")
    last_t1 = max(t[1] for t in times)
    if expected_duration_sec is not None and expected_duration_sec > 25.0:
        if last_t1 > float(expected_duration_sec) + 2.8 or last_t1 < float(expected_duration_sec) - 14.5:
            return (False, f"srt_duration_drift(last_srt={last_t1:.2f}s,expected={expected_duration_sec:.2f}s)")
    return (True, "ok")


def load_cjk_font(size: int, *, serif: bool = False, weight: str = "medium") -> Any:
    """Resolve Simplified Chinese Noto Serif/Sans CJK SC fonts with safe system fallbacks (never Heiti TC first)."""
    if ImageFont is None:
        return None
    w = (weight or "medium").strip().lower()
    key = (int(size), bool(serif), w)
    cached = _CJK_FONT_CACHE.get(key)
    if cached is not None:
        return cached
    if serif:
        if w == "bold":
            names = ("NotoSerifCJKsc-Bold.otf", "NotoSerifCJKsc-SemiBold.otf", "NotoSerifCJKsc-Regular.otf")
        elif w == "semibold":
            names = ("NotoSerifCJKsc-SemiBold.otf", "NotoSerifCJKsc-Bold.otf", "NotoSerifCJKsc-Regular.otf")
        else:
            names = ("NotoSerifCJKsc-Medium.otf", "NotoSerifCJKsc-Regular.otf", "NotoSerifCJKsc-SemiBold.otf")
        cands = [(str(_USER_FONTS_DIR / n), 0) for n in names] + list(FONT_SERIF_CANDIDATES)
    else:
        if w == "bold":
            names = ("NotoSansCJKsc-Bold.otf", "NotoSansCJKsc-Medium.otf", "NotoSansCJKsc-Regular.otf")
        elif w == "regular":
            names = ("NotoSansCJKsc-Regular.otf", "NotoSansCJKsc-Medium.otf")
        else:
            names = ("NotoSansCJKsc-Medium.otf", "NotoSansCJKsc-Regular.otf", "NotoSansCJKsc-Bold.otf")
        cands = [(str(_USER_FONTS_DIR / n), 0) for n in names] + list(FONT_BOLD_CANDIDATES)
    for fp, idx in cands:
        if Path(fp).is_file():
            try:
                f = ImageFont.truetype(fp, size=key[0], index=idx)
                _CJK_FONT_CACHE[key] = f
                return f
            except Exception:
                try:
                    f = ImageFont.truetype(fp, size=key[0])
                    _CJK_FONT_CACHE[key] = f
                    return f
                except Exception:
                    pass
    try:
        f = ImageFont.load_default(size=key[0])
    except TypeError:
        f = ImageFont.load_default()
    _CJK_FONT_CACHE[key] = f
    return f


def _load_font(size: int, serif: bool = False, weight: str | None = None) -> Any:
    return load_cjk_font(size, serif=serif, weight=weight or ("bold" if serif else "medium"))


def _text_size(draw: Any, text: str, font: Any) -> tuple[int, int, tuple[int, int, int, int]]:
    bb = draw.textbbox((0, 0), text, font=font)
    return int(bb[2] - bb[0]), int(bb[3] - bb[1]), (int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3]))


def _hex_rgba(h: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = h.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _hex_rgb(h: str) -> tuple[int, int, int]:
    c = h.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def relative_luminance_rgb(rgb: tuple[int, int, int] | list[int]) -> float:
    """Standard WCAG 2.1 relative luminance for an 8-bit sRGB triplet."""
    vals: list[float] = []
    for ch in rgb[:3]:
        c = max(0.0, min(1.0, float(ch) / 255.0))
        vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def wcag_contrast_ratio(
    rgb1: tuple[int, int, int] | list[int],
    rgb2: tuple[int, int, int] | list[int],
) -> float:
    """WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance_rgb(rgb1)
    l2 = relative_luminance_rgb(rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def ensure_wcag_accent_color(
    acc_hex: str,
    bg_rgb: tuple[int, int, int],
    *,
    fallback_fg_hex: str,
    min_ratio: float = 4.5,
) -> tuple[int, int, int]:
    """Adjust accent color luminance toward white/black until WCAG contrast vs `bg_rgb` passes."""
    ar, ag, ab = _hex_rgb(acc_hex)
    if wcag_contrast_ratio((ar, ag, ab), bg_rgb) >= min_ratio:
        return (ar, ag, ab)
    bg_lum = relative_luminance_rgb(bg_rgb)
    target = (255, 250, 240) if bg_lum < 0.35 else (28, 22, 18)
    for step in range(1, 11):
        t = step / 10.0
        cand = (
            int(round(ar + (target[0] - ar) * t)),
            int(round(ag + (target[1] - ag) * t)),
            int(round(ab + (target[2] - ab) * t)),
        )
        if wcag_contrast_ratio(cand, bg_rgb) >= min_ratio:
            return cand
    return _hex_rgb(fallback_fg_hex)


@lru_cache(maxsize=512)
def measure_cutout_luminance(img_path_str: str) -> dict[str, float]:
    """Compute alpha-weighted foreground relative luminance stats for a cutout image."""
    p = Path(img_path_str)
    if Image is None or not p.is_file():
        return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}
    try:
        import numpy as np

        with Image.open(p) as raw:
            im = raw.convert("RGBA")
            im.thumbnail((160, 160), Image.Resampling.BILINEAR)
            arr = np.asarray(im, dtype=np.float32)
        mask = arr[..., 3] >= 40
        if not np.any(mask):
            return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}
        px = arr[mask, :3] / 255.0
        lin = np.where(px <= 0.03928, px / 12.92, ((px + 0.055) / 1.055) ** 2.4)
        lum = 0.2126 * lin[:, 0] + 0.7152 * lin[:, 1] + 0.0722 * lin[:, 2]
        cmax = px.max(axis=1)
        cmin = px.min(axis=1)
        sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
        return {
            "mean_luma": round(float(lum.mean()), 4),
            "median_luma": round(float(np.median(lum)), 4),
            "sat_mean": round(float(sat.mean()), 4),
        }
    except Exception:
        return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}


@lru_cache(maxsize=6)
def _get_paper_grain_overlay(w: int, h: int, alpha: int = 12) -> Any:
    """Deterministic fine tactile paper-grain RGBA overlay (zero external files)."""
    import numpy as np

    rng = np.random.default_rng(20261226)
    noise = rng.normal(loc=128.0, scale=42.0, size=(h // 2, w // 2)).clip(0, 255).astype(np.uint8)
    tile = Image.fromarray(noise, mode="L").resize((w, h), Image.Resampling.BILINEAR)
    # Warm-neutral subtle grain mask.
    g_arr = np.zeros((h, w, 4), dtype=np.uint8)
    n_u8 = np.asarray(tile)
    g_arr[..., 0] = np.clip(n_u8.astype(np.int16) + 8, 0, 255).astype(np.uint8)
    g_arr[..., 1] = n_u8
    g_arr[..., 2] = np.clip(n_u8.astype(np.int16) - 10, 0, 255).astype(np.uint8)
    g_arr[..., 3] = int(max(0, min(32, alpha)))
    return Image.fromarray(g_arr, mode="RGBA")


_CONTRAST_TOPIC_RE = re.compile(
    r"(?:vs|VS|对比|区别|真假|真相|误区|谣言|哪[个种条]|还是|别再|反常识|红黑榜|二选一|双面| opposite )",
    re.IGNORECASE,
)
_HIGHLIGHT_CUES = (
    "误区", "真相", "真案", "红线", "禁练", "别拖", "底牌", "反常识", "金标准",
    "信号", "密码", "禁忌", "死线", "凶手", "假货", "骗局", "关键", "核心", "自吸收",
    "别硬扛", "别硬抠", "别乱吃", "必看", "警惕", "先查",
)
_HIGHLIGHT_NUM_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:mmol/L|mg/dL|mmHg|μmol/L|mmol|厘米|毫米|分钟|小时|天|年|岁|倍|次|种|条|步|级|大|%)|[一二三四五六七八九十两]+\s*(?:条|个|种|步|级|大|年|月))"
)
_HIGHLIGHT_QUOTE_RE = re.compile(r"[“《「『]([^”》」』]{2,8})[”》」』]")


def distill_mobile_cover_hook(
    headline: str,
    subtitle: str,
    *,
    max_units: float = 15.0,
) -> tuple[str, str]:
    """Condense verbose >16-unit titles into a punchy mobile cover hook, preferring question/exclamation hooks."""
    hook = _normalize_cjk_spacing(headline)
    sub = _normalize_cjk_spacing(subtitle)
    orig_hook = hook
    # 0. Strip bare series-index prefix (e.g. "欧亚神话03：退入地下古冢的爱尔兰神族" / "医学史第05期：...")
    # so the cover headline keeps the informative content instead of a bare episode label.
    m_ep = re.match(
        r"^([\u4e00-\u9fffA-Za-z·]{2,10}\s*(?:第?\s*\d{1,3}\s*[集期话]?))\s*[：:｜|]\s*(.+)$",
        hook,
    )
    if m_ep:
        prefix_tag = m_ep.group(1).strip()
        rest_title = m_ep.group(2).strip(_TRAILING_DANGLING_PUNCT)
        if rest_title and _display_units(rest_title) >= 4.0:
            hook = rest_title
            if sub == orig_hook:
                sub = ""
            if _display_units(hook) <= max_units:
                return _close_unbalanced_brackets(hook), _close_unbalanced_brackets(sub)
    if _display_units(hook) <= max_units:
        return hook, sub
    # 1. If a comma/colon/pipe separates a neutral topic prefix from a punchy question/exclamation, promote the question!
    for m in re.finditer(r"[，,：:｜|]", hook):
        left = hook[: m.start()].strip(_TRAILING_DANGLING_PUNCT)
        right = hook[m.end() :].strip(_TRAILING_DANGLING_PUNCT)
        if left and right and right.endswith(("？", "?", "！", "!")) and 5.5 <= _display_units(right) <= max_units + 1.0:
            new_sub = sub if (sub and sub != hook and right not in sub) else left
            return _close_unbalanced_brackets(right), _close_unbalanced_brackets(new_sub)
    # 2. Otherwise prefer natural clause split (colon, pipe, question, exclamation, comma).
    best_left = ""
    best_right = ""
    for m in re.finditer(r"[？?！!：:｜|，,]", hook):
        left = hook[: m.start() + (1 if m.group(0) in "？?！!" else 0)].strip(_TRAILING_DANGLING_PUNCT)
        right = hook[m.end() :].strip(_TRAILING_DANGLING_PUNCT)
        lu = _display_units(left)
        ru = _display_units(right)
        if 5.5 <= lu <= max_units and right:
            best_left, best_right = left, right
            break
        if m.group(0) in "：:｜|" and 5.5 <= ru <= max_units:
            best_left, best_right = right, left
            break
    if best_left:
        new_sub = sub if (sub and sub != hook and best_left not in sub) else (best_right or sub)
        return _close_unbalanced_brackets(best_left), _close_unbalanced_brackets(new_sub)
    return hook, sub


def extract_highlight_terms(
    headline: str,
    *,
    explicit_terms: list[str] | None = None,
    max_terms: int = 2,
) -> list[str]:
    """Pick 1-2 salient tokens (numeric thresholds, quoted terms, punchy cues) for accent highlighting."""
    text = str(headline or "").strip()
    if not text:
        return []
    picks: list[str] = []
    if explicit_terms:
        for t in explicit_terms:
            ts = str(t or "").strip()
            if ts and ts in text and ts not in picks:
                picks.append(ts)
            if len(picks) >= max_terms:
                return picks
    for m in _HIGHLIGHT_NUM_RE.finditer(text):
        tok = m.group(0).strip()
        if len(tok) >= 2 and tok not in picks and tok != text:
            picks.append(tok)
        if len(picks) >= max_terms:
            return picks
    for m in _HIGHLIGHT_QUOTE_RE.finditer(text):
        tok = m.group(1).strip()
        if 2 <= len(tok) <= 6 and tok not in picks and tok != text:
            picks.append(tok)
        if len(picks) >= max_terms:
            return picks
    for cue in _HIGHLIGHT_CUES:
        if cue in text and cue not in picks and cue != text:
            picks.append(cue)
        if len(picks) >= max_terms:
            return picks
    return picks


def _split_line_highlight_spans(line: str, terms: list[str]) -> list[tuple[str, bool]]:
    """Split a rendered headline line into `(segment, is_highlighted)` spans without dropping chars."""
    if not line or not terms:
        return [(line, False)]
    marks = [False] * len(line)
    matched_any = False
    for term in terms:
        if not term or term == line:
            continue
        idx = line.find(term)
        if idx >= 0:
            for i in range(idx, min(len(line), idx + len(term))):
                marks[i] = True
            matched_any = True
    if not matched_any:
        return [(line, False)]
    spans: list[tuple[str, bool]] = []
    cur_flag = marks[0]
    start = 0
    for i in range(1, len(line)):
        if marks[i] != cur_flag:
            spans.append((line[start:i], cur_flag))
            start = i
            cur_flag = marks[i]
    spans.append((line[start:], cur_flag))
    return spans


def _draw_rich_headline_line(
    draw: Any,
    text_x: int,
    cur_y: int,
    line: str,
    font: Any,
    fg_rgba: tuple[int, int, int, int],
    acc_rgba: tuple[int, int, int, int],
    highlight_terms: list[str],
    *,
    is_dark: bool,
    shadow_alpha: int = 128,
    underline_highlight: bool = False,
) -> tuple[int, int, int, int]:
    """Render headline line with optional WCAG-checked inline keyword accent color & underline."""
    spans = _split_line_highlight_spans(line, highlight_terms)
    full_w, full_h, full_bb = _text_size(draw, line, font)
    if len(spans) == 1 and not spans[0][1]:
        if is_dark and shadow_alpha > 0:
            draw.text((text_x - full_bb[0] + 2, cur_y - full_bb[1] + 3), line, font=font, fill=(0, 0, 0, shadow_alpha))
        draw.text((text_x - full_bb[0], cur_y - full_bb[1]), line, font=font, fill=fg_rgba)
        return (text_x, cur_y, text_x + full_w, cur_y + full_h)

    # Compute baseline-aligned x-offsets using prefix advance width (preserves kerning cleanly).
    origin_x = text_x - full_bb[0]
    origin_y = cur_y - full_bb[1]
    prefix = ""
    for seg, is_hi in spans:
        if prefix:
            adv = int(round(draw.textlength(prefix, font=font)))
        else:
            adv = 0
        seg_x = origin_x + adv
        if is_dark and shadow_alpha > 0:
            draw.text((seg_x + 2, origin_y + 3), seg, font=font, fill=(0, 0, 0, shadow_alpha))
        draw.text((seg_x, origin_y), seg, font=font, fill=(acc_rgba if is_hi else fg_rgba))
        if is_hi and underline_highlight:
            seg_adv = int(round(draw.textlength(seg, font=font)))
            uy = cur_y + full_h + 4
            draw.rounded_rectangle((seg_x + full_bb[0], uy, seg_x + full_bb[0] + seg_adv, uy + 5), radius=2, fill=acc_rgba)
        prefix += seg
    return (text_x, cur_y, text_x + full_w, cur_y + full_h)


def _sample_region_median_rgb(canvas: Any, box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """Sample median RGB of a background canvas box (before text is drawn) for exact WCAG check."""
    w, h = canvas.size
    x0 = max(0, min(w - 1, int(box[0])))
    y0 = max(0, min(h - 1, int(box[1])))
    x1 = max(x0 + 1, min(w, int(box[2])))
    y1 = max(y0 + 1, min(h, int(box[3])))
    import numpy as np

    patch = np.asarray(canvas.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.float32)
    med = np.median(patch.reshape(-1, 3), axis=0)
    return (int(round(med[0])), int(round(med[1])), int(round(med[2])))


def score_candidate_with_priors(
    priors: dict[str, Any] | None,
    *,
    template_family: str,
    layout_mode: int,
    is_dark: bool,
    palette_index: int,
    headline_units: float,
) -> float:
    """Compute bounded [-0.25, +0.25] bandit reward bonus from offline CTR priors (zero external deps)."""
    if not isinstance(priors, dict) or not priors:
        return 0.0
    buckets = priors.get("buckets") if isinstance(priors.get("buckets"), dict) else {}
    if not buckets:
        return 0.0
    hl_bucket = "short_<=12" if headline_units <= 12.0 else ("mid_13_18" if headline_units <= 18.0 else "long_>18")
    pol_key = "dark" if is_dark else "light"
    total = 0.0
    parts: list[tuple[str, str, float]] = [
        ("template_family", template_family, 0.40),
        ("polarity", pol_key, 0.25),
        ("layout_mode", f"lm{layout_mode}", 0.15),
        ("palette_id", f"pal{palette_index}", 0.10),
        ("headline_len", hl_bucket, 0.10),
    ]
    for group_k, val_k, w in parts:
        grp = buckets.get(group_k)
        if not isinstance(grp, dict):
            continue
        row = grp.get(val_k)
        if isinstance(row, dict):
            total += w * float(row.get("bonus") or 0.0)
        elif grp.get("_unseen_ucb") is not None:
            total += w * float(grp["_unseen_ucb"])
    return max(-0.25, min(0.25, round(total, 4)))


def _display_units(s: str) -> float:
    return sum(0.54 if ch.isascii() else 1.0 for ch in s)


def _normalize_cjk_spacing(s: str) -> str:
    txt = re.sub(r"\s+", " ", str(s or "").strip())
    txt = re.sub(r"([\u4e00-\u9fff])\s+([《“「『（])", r"\1\2", txt)
    txt = re.sub(r"([》”」』）])\s+([\u4e00-\u9fff])", r"\1\2", txt)
    txt = re.sub(r"\s*([：:，、；;！？!?])\s*", r"\1", txt)
    return txt.strip()


def _unbalanced_brackets(text: str) -> list[tuple[str, str]]:
    unclosed: list[tuple[str, str]] = []
    for op, cl in BRACKET_PAIRS:
        if text.count(op) > text.count(cl):
            unclosed.append((op, cl))
    return unclosed


def _close_unbalanced_brackets(text: str) -> str:
    out = text
    # Close in reverse order of last appearance to preserve nesting.
    stack: list[str] = []
    open_to_close = dict(BRACKET_PAIRS)
    close_set = {cl for _op, cl in BRACKET_PAIRS}
    for ch in out:
        if ch in open_to_close:
            stack.append(open_to_close[ch])
        elif ch in close_set and stack and stack[-1] == ch:
            stack.pop()
    while stack:
        out += stack.pop()
    return out


@lru_cache(maxsize=512)
def _cjk_word_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Return multi-char lexical spans via jieba (HMM=False) so headlines never split words mid-compound."""
    if not text:
        return ()
    try:
        import jieba  # type: ignore[import-untyped]

        jieba.setLogLevel(30)
        return tuple(
            (int(start), int(end))
            for _w, start, end in jieba.tokenize(text, HMM=False)
            if (end - start) >= 2
        )
    except Exception:
        return ()


_PILL_NATURAL_SEPS = frozenset("与、及和，·— ")


def _truncate_series_on_boundary(text: str, max_units: float, *, min_units: float = 6.0) -> str:
    """Shorten a long series title at a natural separator or word boundary (never mid-word)."""
    if not text:
        return ""
    if _display_units(text) <= max_units:
        return text
    # 1. Prefer rightmost natural separator inside [min_units, max_units].
    best_sep = -1
    acc_u = 0.0
    for idx, ch in enumerate(text):
        if idx > 0 and ch in _PILL_NATURAL_SEPS and min_units <= acc_u <= max_units:
            best_sep = idx
        acc_u += _display_units(ch)
        if acc_u > max_units:
            break
    if best_sep > 0:
        cand = text[:best_sep].rstrip("与、及和的，·— ")
        if cand:
            return cand
    # 2. Otherwise step back from max_units to avoid splitting any lexical word or bracketed phrase.
    hi = 0
    acc_u = 0.0
    for ch in text:
        cu = _display_units(ch)
        if acc_u + cu > max_units - 0.5:
            break
        acc_u += cu
        hi += 1
    if hi <= 1:
        return text[:1]
    min_cut = max(1, int(hi * 0.5))
    for cut in range(hi, min_cut - 1, -1):
        if not _violates_word_or_quote_boundary(text, cut):
            cand = text[:cut].rstrip("与、及和的，·— ")
            if cand:
                return cand
    return text[:hi].rstrip("与、及和的，·— ") or text[:hi]


def clean_series_short(series_name: str) -> str:
    s = re.sub(r"（英文双语版）|（英文版）|\(English.*?\)", "", str(series_name or "")).strip()
    s = s.split("：")[0].split(":")[0].strip().strip("《》")
    s = re.sub(r"（.*?）|\(.*?\)", "", s).strip()
    s = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut|en_s0\d+|s0\d+)$", "", s)
    if _display_units(s) <= 16.5:
        return s
    return _truncate_series_on_boundary(s, 16.5, min_units=6.0)


def _violates_word_or_quote_boundary(text: str, cut_pos: int) -> bool:
    if cut_pos <= 0 or cut_pos >= len(text):
        return True
    if text[cut_pos - 1] in OPENING_PUNCT or text[cut_pos] in CLOSING_PUNCT:
        return True
    for m in re.finditer(r"[“《「『][^”》」』]{1,8}[”》」』]", text):
        if m.start() < cut_pos < m.end():
            return True
    for w in NO_SPLIT_WORDS:
        start = 0
        while True:
            idx = text.find(w, start)
            if idx < 0:
                break
            if idx < cut_pos < idx + len(w):
                return True
            start = idx + 1
    for ws, we in _cjk_word_spans(text):
        if ws < cut_pos < we:
            return True
    if (
        text[cut_pos - 1].isascii()
        and (text[cut_pos - 1].isalnum() or text[cut_pos - 1] in "-./")
        and text[cut_pos].isascii()
        and (text[cut_pos].isalnum() or text[cut_pos] in "-./")
    ):
        return True
    return False


def split_chinese_two_lines_smart(hook: str) -> list[str]:
    """Split a Chinese headline across two balanced lines without ever dropping characters."""
    text = _normalize_cjk_spacing(hook)
    if not text:
        return []
    if len(text) <= 8:
        return [text]
    n = len(text)
    mid = n / 2.0
    best_punc = None
    best_strong_punc = None
    min_side = max(3, int(n * 0.22))
    for idx, ch in enumerate(text):
        if ch in "？?！!" and max(3, int(n * 0.25)) <= idx <= n - 3:
            if best_strong_punc is None or abs(idx - mid) < abs(best_strong_punc - mid):
                best_strong_punc = idx
        elif ch in "，、：:｜| " and min_side <= idx <= n - min_side - 1:
            if best_punc is None or abs(idx - mid) < abs(best_punc - mid):
                best_punc = idx
    chosen_punc = best_strong_punc if best_strong_punc is not None else best_punc
    if chosen_punc is not None:
        keep_p = text[chosen_punc] in "？?！!"
        l1 = text[: chosen_punc + (1 if keep_p else 0)].strip("，、：:｜| ")
        l2 = text[chosen_punc + 1 :].strip("，、：:｜| ")
        if l1 and l2:
            return [l1, l2]

    best_cut = max(1, min(n - 1, int(round(mid))))
    best_score = -1e9
    lo = max(2, int(n * 0.28))
    hi = min(n - 2, int(n * 0.74) + 1)
    if lo >= hi:
        lo, hi = 1, n
    for cut in range(lo, hi):
        score = -abs(cut - mid) * 1.8
        if _violates_word_or_quote_boundary(text, cut):
            score -= 30.0
        for tok in BREAK_BEFORE_TOKENS:
            if text[cut:].startswith(tok):
                score += 9.0
        if text[cut - 1] in "与和及或":
            score -= 5.5
        elif text[cut - 1] in BREAK_AFTER_CHARS:
            score += 6.5
        if text[cut : cut + 1] in "与和及或" and len(text[cut:]) >= 3:
            score += 3.0
        if score > best_score:
            best_score = score
            best_cut = cut
    l1 = text[:best_cut].strip()
    l2 = text[best_cut:].strip()
    return [p for p in (l1, l2) if p]


def _wrap_text_lines_balanced(
    draw: Any,
    text: str,
    font: Any,
    max_w: int,
    *,
    max_lines: int = 2,
    prefer_single: bool = False,
) -> tuple[list[str], bool]:
    """Losslessly wrap text into 1..max_lines respecting word/quote boundaries and exact pixel width."""
    clean = _normalize_cjk_spacing(text)
    if not clean:
        return [], True
    w0, _h0, _b0 = _text_size(draw, clean, font)
    if prefer_single and w0 <= max_w:
        return [clean], True
    if max_lines == 1:
        return [clean], w0 <= max_w
    if w0 <= max_w and len(clean) <= 10:
        return [clean], True

    # Try balanced 2-line split first (preserves visual hierarchy on 2-line cover titles).
    two = split_chinese_two_lines_smart(clean)
    if len(two) == 2 and all(_text_size(draw, ln, font)[0] <= max_w for ln in two):
        return two, True
    if w0 <= max_w:
        return [clean], True

    # Greedy boundary-aware wrapping up to `max_lines`.
    lines: list[str] = []
    remaining = clean
    while remaining:
        rw, _rh, _rb = _text_size(draw, remaining, font)
        if rw <= max_w:
            lines.append(remaining)
            break
        if len(lines) + 1 >= max_lines:
            lines.append(remaining)
            return lines, False
        # Find widest fitting prefix.
        hi = 0
        for idx in range(1, len(remaining) + 1):
            if _text_size(draw, remaining[:idx], font)[0] <= max_w:
                hi = idx
            else:
                break
        if hi <= 1:
            return [remaining], False
        # Prefer clean boundary near `hi`.
        best_cut = hi
        best_score = -1e9
        min_cut = max(2, int(hi * 0.52))
        for cut in range(hi, min_cut - 1, -1):
            score = -(hi - cut) * 1.15
            if _violates_word_or_quote_boundary(remaining, cut):
                score -= 28.0
            if remaining[cut - 1] in "，、：:；;！？!?｜| ":
                score += 10.0
            elif remaining[cut - 1] in "与和及或":
                score -= 5.5
            elif remaining[cut - 1] in BREAK_AFTER_CHARS:
                score += 4.5
            for tok in BREAK_BEFORE_TOKENS:
                if remaining[cut:].startswith(tok):
                    score += 7.0
            if score > best_score:
                best_score = score
                best_cut = cut
        chunk = remaining[:best_cut].rstrip()
        rest = remaining[best_cut:].lstrip()
        if not chunk:
            chunk = remaining[:hi]
            rest = remaining[hi:]
        lines.append(chunk)
        remaining = rest
    ok = len(lines) <= max_lines and all(_text_size(draw, ln, font)[0] <= max_w for ln in lines)
    return lines, ok


def wrap_subtitle_lossless(draw: Any, sub_raw: str, font: Any, max_w: int) -> list[str]:
    """Wrap cover subtitle cleanly across lines without dropping characters or leaving short orphan tails."""
    text = _normalize_cjk_spacing(sub_raw)
    if not text:
        return []
    if _text_size(draw, text, font)[0] <= max_w:
        return [text]

    # 1. Word-boundary balanced 2-line wrap (100% character conservation incl. commas).
    bal_lines, bal_ok = _wrap_text_lines_balanced(draw, text, font, max_w, max_lines=2)
    if bal_ok and len(bal_lines) == 2 and _display_units(bal_lines[-1]) >= 4.0:
        return bal_lines

    # 2. Smart semantic 2-line split (tolerate stripped soft break punctuation in conservation check).
    lines = [ln.strip() for ln in split_chinese_two_lines_smart(text) if ln.strip()]
    soft_norm = lambda s: re.sub(r"[，、：:｜|\s]+", "", s)
    if (
        len(lines) == 2
        and soft_norm("".join(lines)) == soft_norm(text)
        and _display_units(lines[-1]) >= 4.0
        and all(_text_size(draw, ln, font)[0] <= max_w for ln in lines)
    ):
        return lines

    # 3. jieba(HMM=False) word-boundary-aware multi-line wrap fallback with orphan-tail rebalancer.
    out: list[str] = []
    remaining = text
    while remaining:
        if _text_size(draw, remaining, font)[0] <= max_w:
            out.append(remaining.strip())
            break
        hi = 0
        for idx in range(1, len(remaining) + 1):
            if _text_size(draw, remaining[:idx], font)[0] <= max_w:
                hi = idx
            else:
                break
        if hi <= 1:
            out.append(remaining[:1])
            remaining = remaining[1:].lstrip()
            continue
        if hi < len(remaining) and remaining[hi] in CLOSING_PUNCT and _text_size(draw, remaining[: hi + 1], font)[0] <= max_w + 8:
            hi += 1
        best_cut = hi
        min_cut = max(2, int(hi * 0.55))
        for cut in range(hi, min_cut - 1, -1):
            if not _violates_word_or_quote_boundary(remaining, cut):
                best_cut = cut
                break
        chunk = remaining[:best_cut].rstrip()
        rest = remaining[best_cut:].lstrip()
        if not chunk:
            chunk = remaining[:hi].rstrip()
            rest = remaining[hi:].lstrip()
        out.append(chunk)
        remaining = rest
    out = [ln for ln in out if ln]
    if len(out) >= 2 and _display_units(out[-1]) <= 3.5 and len(out[-2]) >= 8:
        prev_ln = out[-2]
        tail_ln = out[-1]
        best_shift = 0
        for shift in (4, 3, 5, 2, 6):
            cut = len(prev_ln) - shift
            if cut < 4:
                continue
            if _violates_word_or_quote_boundary(prev_ln, cut):
                continue
            cand_tail = prev_ln[cut:] + tail_ln
            if _text_size(draw, cand_tail, font)[0] <= max_w:
                best_shift = shift
                break
        if best_shift > 0:
            out[-2] = prev_ln[: len(prev_ln) - best_shift].rstrip()
            out[-1] = prev_ln[len(prev_ln) - best_shift :] + tail_ln
    return out


_ELLIPSIS_STRIP_RE = re.compile(r"(?:…+|\.{2,})+")
_SEMANTIC_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;｜|：:，,、]")


def distill_subtitle_semantic_clauses(
    draw: Any,
    text: str,
    font: Any,
    max_w: int,
    max_lines: int,
    *,
    avoid_text: str = "",
) -> list[str]:
    """Condense an overlong subtitle along complete semantic clauses with jieba(HMM=False) word-boundary
    protection and ZERO ellipsis ('…' / '...') truncation."""
    clean = _normalize_cjk_spacing(_ELLIPSIS_STRIP_RE.sub("", str(text or ""))).strip(_TRAILING_DANGLING_PUNCT)
    if not clean:
        return []
    avoid_norm = _normalize_cjk_spacing(avoid_text)

    # 0. Try full cleaned text first.
    full_lines, full_ok = _wrap_text_lines_balanced(
        draw,
        clean,
        font,
        max_w,
        max_lines=max_lines,
        prefer_single=(max_lines == 1),
    )
    if full_ok and full_lines and not any("…" in ln or "..." in ln for ln in full_lines):
        return full_lines

    # 1. Build candidate complete semantic clauses: longest multi-clause prefixes first, then individual clauses
    #    (prioritizing clauses carrying quoted core concepts or question/exclamation hooks, then leading clauses).
    clause_breaks = [m.start() for m in re.finditer(r"[：:；;｜|。！？!?，,、]", clean)]
    candidates: list[str] = []
    for pos in reversed(clause_breaks):
        keep_end = 1 if clean[pos] in "！？!?" else 0
        prefix = _close_unbalanced_brackets(clean[: pos + keep_end].strip(_TRAILING_DANGLING_PUNCT))
        if prefix and _display_units(prefix) >= 4.5 and prefix != avoid_norm and prefix not in candidates:
            candidates.append(prefix)

    raw_clauses = [
        _close_unbalanced_brackets(seg.strip(_TRAILING_DANGLING_PUNCT))
        for seg in _SEMANTIC_CLAUSE_SPLIT_RE.split(clean)
    ]
    valid_clauses = [
        c for c in raw_clauses
        if c and _display_units(c) >= 4.5 and c != avoid_norm and not _unbalanced_brackets(c)
    ]
    quoted_clauses = [c for c in valid_clauses if any(q in c for q in ("“", "《", "「", "『"))]
    for c in quoted_clauses + valid_clauses:
        if c not in candidates:
            candidates.append(c)

    # 2. If a single long unpunctuated clause still exceeds width, trim cleanly at a lexical word boundary
    #    before auxiliary/trailing particles without appending any ellipsis.
    if not candidates:
        for pos in range(len(clean) - 1, 4, -1):
            if _violates_word_or_quote_boundary(clean, pos):
                continue
            if clean[pos - 1] in "的与和及或在于对把被让给向从":
                continue
            cand = _close_unbalanced_brackets(clean[:pos].strip(_TRAILING_DANGLING_PUNCT))
            if cand and _display_units(cand) >= 4.5 and cand != avoid_norm:
                candidates.append(cand)

    for cand in candidates:
        if "…" in cand or "..." in cand:
            continue
        lines, ok = _wrap_text_lines_balanced(
            draw,
            cand,
            font,
            max_w,
            max_lines=max_lines,
            prefer_single=(max_lines == 1),
        )
        if ok and lines and not any("…" in ln or "..." in ln for ln in lines):
            return lines
    return []


def _graceful_clause_ellipsis(draw: Any, text: str, font: Any, max_w: int, max_lines: int) -> list[str]:
    """Backward-compatible alias routing to ellipsis-free semantic clause distillation."""
    return distill_subtitle_semantic_clauses(draw, text, font, max_w, max_lines)


def _prepare_headline_and_subtitle(
    *,
    xhs_title: str,
    full_title: str,
    subtitle_text: str,
    episode_id: str,
) -> tuple[str, str]:
    """Resolve non-truncated headline & complementary subtitle without dangling colons or duplicates."""
    raw_xhs = _normalize_cjk_spacing(re.sub(r"^\d{1,2}[_\-\s·：:]+", "", str(xhs_title or "")))
    raw_full = _normalize_cjk_spacing(re.sub(r"^\d{1,2}[_\-\s·：:]+", "", str(full_title or "")))
    raw_sub = _normalize_cjk_spacing(str(subtitle_text or ""))

    hook = (raw_xhs or raw_full or episode_id or "核心拆解").strip("。.,，；;：:！! ")
    if not hook:
        hook = "核心拆解"

    sub = raw_sub
    if not sub and raw_full and raw_full != hook:
        sub = raw_full

    # If the headline itself is long and contains a colon separator, split cleanly into main + subtitle
    # instead of slicing mid-phrase. Never promote a bare series-index prefix (e.g. `欧亚神话03`, `差旅脱口秀04`)
    # into the main headline!
    m_colon = re.search(r"[：:]", hook)
    if m_colon is not None:
        left = hook[: m_colon.start()].strip(_TRAILING_DANGLING_PUNCT)
        right = hook[m_colon.end() :].strip(_TRAILING_DANGLING_PUNCT)
        is_series_prefix = bool(
            left
            and right
            and len(right) >= 4
            and re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{2,10}\s*(?:第?\s*\d{1,3}\s*[集期话]?)", left)
        )
        if is_series_prefix:
            hook = right
            if sub == raw_xhs:
                sub = ""
        elif len(hook) > 18 and left and right and len(left) >= 6:
            hook = left
            if not sub or sub == raw_xhs or sub == raw_full:
                sub = right

    # Strip any upstream ellipsis truncation & trailing dangling punctuation.
    hook = _ELLIPSIS_STRIP_RE.sub("", hook).rstrip("，、：:；;,·- ").strip()
    if not hook:
        hook = "核心拆解"

    # Deduplicate subtitle if identical to headline or repeating the exact headline prefix.
    sub_norm = _ELLIPSIS_STRIP_RE.sub("", sub).rstrip("，、：:；;,·- 。").strip()
    if not sub_norm or sub_norm == hook:
        if raw_full and raw_full != hook:
            sub_norm = raw_full.rstrip("，、：:；;,·- 。").strip()
        else:
            sub_norm = ""
    if sub_norm.startswith(hook):
        tail = sub_norm[len(hook) :].lstrip("，、：:；;,·- ｜|").strip()
        sub_norm = tail if len(tail) >= 4 else ""
    elif "：" in sub_norm and sub_norm.split("：", 1)[0].strip() in hook:
        tail = sub_norm.split("：", 1)[1].strip()
        if len(tail) >= 4:
            sub_norm = tail
    if sub_norm == hook:
        sub_norm = ""
    if sub_norm and _SNAKE_SLUG_RE.fullmatch(re.sub(r"^\d{1,2}_", "", sub_norm)):
        sub_norm = ""
    # Drop unbalanced quotes only if somehow corrupted upstream by closing cleanly.
    if _unbalanced_brackets(hook):
        hook = _close_unbalanced_brackets(hook)
    if sub_norm and _unbalanced_brackets(sub_norm):
        sub_norm = _close_unbalanced_brackets(sub_norm)
    return hook, sub_norm


def prepare_diecut_sticker(img_path: Path, max_box: int) -> Any:
    assert Image is not None and ImageFilter is not None
    im = Image.open(img_path).convert("RGBA")
    bbox = im.getchannel("A").getbbox()
    if bbox:
        im = im.crop(bbox)
    w, h = im.size
    scale = min(max_box / max(w, 1), max_box / max(h, 1))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)

    pad = 52
    cw, ch = nw + pad * 2, nh + pad * 2
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    alpha = im.getchannel("A")

    shadow_src = Image.new("L", (cw, ch), 0)
    shadow_src.paste(alpha, (pad + 7, pad + 13))
    shadow_mask = (
        shadow_src.filter(ImageFilter.MaxFilter(7))
        .filter(ImageFilter.GaussianBlur(11))
        .point(lambda a: (a * 142) // 255)
    )
    shadow = Image.new("RGBA", (cw, ch), (12, 14, 18, 255))
    shadow.putalpha(shadow_mask)
    canvas.alpha_composite(shadow, (0, 0))

    rim_src = Image.new("L", (cw, ch), 0)
    rim_src.paste(alpha, (pad, pad))
    rim_mask = (
        rim_src.filter(ImageFilter.MaxFilter(9))
        .filter(ImageFilter.GaussianBlur(1.2))
        .point(lambda a: (a * 248) // 255)
    )
    rim = Image.new("RGBA", (cw, ch), (250, 244, 232, 255))
    rim.putalpha(rim_mask)
    canvas.alpha_composite(rim, (0, 0))
    canvas.alpha_composite(im, (pad, pad))
    return canvas


def compute_cover_dhash(img_or_path: Any) -> int:
    """Compute 64-bit grayscale difference hash (9x8) using Pillow only."""
    if Image is None:
        raise RuntimeError("Pillow is required for compute_cover_dhash")
    if isinstance(img_or_path, (str, Path)):
        with Image.open(img_or_path) as im:
            gray = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            px = list(gray.tobytes())
    else:
        gray = img_or_path.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
        px = list(gray.tobytes())
    bits = 0
    for y in range(8):
        row = y * 9
        for x in range(8):
            bits = (bits << 1) | (1 if px[row + x + 1] > px[row + x] else 0)
    return bits


def dhash_hamming(a: int, b: int) -> int:
    return (int(a) ^ int(b)).bit_count()


def compute_cover_rgb_vec(img_or_path: Any) -> list[float]:
    """Compute normalized 32x24 RGB vector for cosine similarity checks."""
    if Image is None:
        raise RuntimeError("Pillow is required for compute_cover_rgb_vec")
    if isinstance(img_or_path, (str, Path)):
        with Image.open(img_or_path) as im:
            rgb = im.convert("RGB").resize((32, 24), Image.Resampling.BILINEAR)
            raw = rgb.tobytes()
    else:
        rgb = img_or_path.convert("RGB").resize((32, 24), Image.Resampling.BILINEAR)
        raw = rgb.tobytes()
    norm = sum(b * b for b in raw) ** 0.5
    if norm <= 1e-9:
        return [0.0] * len(raw)
    return [b / norm for b in raw]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    return float(sum(x * y for x, y in zip(a, b)))


def audit_cover_visual_uniqueness(
    cover_path: Path | str,
    peer_cover_paths: list[Path | str],
    *,
    min_dhash_dist: int = 16,
    max_cos_sim: float = 0.90,
) -> dict[str, Any]:
    """Measure perceptual dHash distance and RGB cosine similarity against peer covers."""
    cp = Path(cover_path)
    dh = compute_cover_dhash(cp)
    vec = compute_cover_rgb_vec(cp)
    min_dist = 64
    max_cos = 0.0
    closest_peer = ""
    peer_count = 0
    for pp_raw in peer_cover_paths:
        pp = Path(pp_raw)
        try:
            if not pp.is_file() or pp.resolve() == cp.resolve():
                continue
        except OSError:
            continue
        peer_count += 1
        pdh = compute_cover_dhash(pp)
        pvec = compute_cover_rgb_vec(pp)
        dist = dhash_hamming(dh, pdh)
        cos = cosine_similarity(vec, pvec)
        if dist < min_dist:
            min_dist = dist
            closest_peer = str(pp)
        if cos > max_cos:
            max_cos = cos
    ok = peer_count == 0 or (min_dist >= min_dhash_dist and max_cos < max_cos_sim)
    return {
        "ok": ok,
        "peer_count": peer_count,
        "min_dhash_dist": min_dist if peer_count > 0 else 64,
        "max_cos_sim": round(max_cos, 4) if peer_count > 0 else 0.0,
        "closest_peer": closest_peer,
    }


def _draw_archival_grid(
    draw: Any,
    box: tuple[int, int, int, int],
    line_rgba: tuple[int, int, int, int],
    *,
    step: int = 48,
    margin: int = 24,
) -> None:
    x0, y0, x1, y1 = box
    gx0, gy0, gx1, gy1 = x0 + margin, y0 + margin, x1 - margin, y1 - margin
    for x in range(x0 + step, x1, step):
        if gx0 <= x <= gx1:
            draw.line([(x, gy0), (x, gy1)], fill=line_rgba, width=1)
    for y in range(y0 + step, y1, step):
        if gy0 <= y <= gy1:
            draw.line([(gx0, y), (gx1, y)], fill=line_rgba, width=1)


def _draw_corner_brackets(
    draw: Any,
    box: tuple[int, int, int, int],
    color_rgba: tuple[int, int, int, int],
    *,
    arm: int = 26,
    width: int = 3,
) -> None:
    x0, y0, x1, y1 = box
    for cx, cy, dx, dy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        draw.line([(cx, cy), (cx + dx * arm, cy)], fill=color_rgba, width=width)
        draw.line([(cx, cy), (cx, cy + dy * arm)], fill=color_rgba, width=width)


def _box_intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int = 0) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _fit_sticker_to_zone(st: Any, zone_w: int, zone_h: int) -> Any:
    """Scale diecut sticker down if its full canvas exceeds the display zone bounds."""
    if st.width <= zone_w and st.height <= zone_h:
        return st
    ratio = min(zone_w / max(st.width, 1), zone_h / max(st.height, 1))
    nw = max(1, int(st.width * ratio))
    nh = max(1, int(st.height * ratio))
    return st.resize((nw, nh), Image.Resampling.LANCZOS)


def _visible_sticker_bbox_on_canvas(st: Any, x: int, y: int) -> tuple[int, int, int, int]:
    """Compute alpha-tight bbox on the full cover canvas (excluding transparent 52px shadow padding)."""
    ab = st.getchannel("A").point(lambda a: 255 if a > 24 else 0).getbbox()
    if not ab:
        return (x, y, x + st.width, y + st.height)
    return (x + ab[0], y + ab[1], x + ab[2], y + ab[3])


def _verify_layout_bounds(
    *,
    text_safe_zone: tuple[int, int, int, int],
    pill_box: tuple[int, int, int, int],
    head_boxes: list[tuple[int, int, int, int]],
    sub_boxes: list[tuple[int, int, int, int]],
    sig_box: tuple[int, int, int, int],
    sticker_boxes: list[tuple[int, int, int, int]],
    divider_coord: tuple[str, int] | None,
    rendered_lines: list[str],
    is_horizontal: bool,
    bg_snapshot: Any = None,
    text_fg_colors: dict[str, tuple[int, int, int]] | None = None,
    head_font_size: int = 64,
    fg_bg_luma_delta: float | None = None,
    enforce_wcag: bool = True,
) -> dict[str, Any]:
    issues: list[str] = []
    sx0, sy0, sx1, sy1 = text_safe_zone

    named_boxes: list[tuple[str, tuple[int, int, int, int]]] = [
        ("pill", pill_box),
        *[("head", b) for b in head_boxes],
        *[("sub", b) for b in sub_boxes],
        ("sig", sig_box),
    ]
    for name, b in named_boxes:
        if b[0] < sx0 - 2 or b[1] < sy0 - 2 or b[2] > sx1 + 2 or b[3] > sy1 + 2:
            issues.append(f"{name}_out_of_safe_zone:{b}_vs_{text_safe_zone}")
        if divider_coord is not None:
            axis, pos = divider_coord
            if axis == "x":
                # Keep at least 14px clearance from vertical divider.
                if (b[2] <= pos + 14 and b[2] > pos - 14) or (b[0] >= pos - 14 and b[0] < pos + 14) or (b[0] < pos < b[2]):
                    issues.append(f"{name}_too_close_to_vdivider:{b}_x={pos}")
            elif axis == "y":
                if (b[3] <= pos + 14 and b[3] > pos - 14) or (b[1] >= pos - 14 and b[1] < pos + 14) or (b[1] < pos < b[3]):
                    issues.append(f"{name}_too_close_to_hdivider:{b}_y={pos}")

    # Pairwise text overlap checks (pill vs head, head vs sub, sub vs sig, pill vs sig).
    if _box_intersects(pill_box, sig_box, pad=12 if is_horizontal else 6):
        issues.append(f"pill_overlaps_sig:{pill_box}_vs_{sig_box}")
    for hb in head_boxes:
        if _box_intersects(pill_box, hb, pad=4):
            issues.append(f"pill_overlaps_head:{pill_box}_vs_{hb}")
        if _box_intersects(hb, sig_box, pad=6):
            issues.append(f"head_overlaps_sig:{hb}_vs_{sig_box}")
    for sb in sub_boxes:
        if _box_intersects(sb, sig_box, pad=6):
            issues.append(f"sub_overlaps_sig:{sb}_vs_{sig_box}")
        for hb in head_boxes:
            if _box_intersects(hb, sb, pad=2):
                issues.append(f"head_overlaps_sub:{hb}_vs_{sb}")

    # Text must never collide with sticker visible opaque regions.
    for st_b in sticker_boxes:
        for name, tb in named_boxes:
            if _box_intersects(tb, st_b, pad=4):
                issues.append(f"{name}_overlaps_sticker:{tb}_vs_{st_b}")

    # Quote balance and dangling punctuation check across rendered text.
    pill_text = rendered_lines[0] if rendered_lines else ""
    head_lines = rendered_lines[1 : 1 + len(head_boxes)]
    sub_lines = rendered_lines[1 + len(head_boxes) : 1 + len(head_boxes) + len(sub_boxes)]
    terminal_candidates = [
        pill_text,
        head_lines[-1] if head_lines else "",
        sub_lines[-1] if sub_lines else "",
    ]
    for ln in terminal_candidates:
        clean_ln = ln.strip()
        if not clean_ln:
            continue
        if clean_ln.endswith(("：", ":", "，", ",")):
            issues.append(f"dangling_punct:{clean_ln}")
    joined_head = "".join(head_lines)
    joined_sub = "".join(sub_lines)
    if "…" in joined_head or "..." in joined_head:
        issues.append(f"headline_ellipsis_truncated:{joined_head}")
    if "…" in joined_sub or "..." in joined_sub:
        issues.append(f"subtitle_ellipsis_truncated:{joined_sub}")
    if _unbalanced_brackets(joined_head):
        issues.append(f"unbalanced_head_brackets:{joined_head}")
    if _unbalanced_brackets(joined_sub):
        issues.append(f"unbalanced_sub_brackets:{joined_sub}")

    # WCAG 2.1 contrast measurements against pre-text canvas background snapshot.
    wcag_details: dict[str, float] = {}
    wcag_min_ratio: float | None = None
    if bg_snapshot is not None and isinstance(text_fg_colors, dict):
        if "pill_fg" in text_fg_colors and "pill_bg" in text_fg_colors:
            wcag_details["pill"] = round(wcag_contrast_ratio(text_fg_colors["pill_fg"], text_fg_colors["pill_bg"]), 2)
        if head_boxes and "head_fg" in text_fg_colors:
            ratios = [
                wcag_contrast_ratio(text_fg_colors["head_fg"], _sample_region_median_rgb(bg_snapshot, hb))
                for hb in head_boxes
            ]
            wcag_details["head"] = round(min(ratios), 2)
        if sub_boxes and "sub_fg" in text_fg_colors:
            ratios = [
                wcag_contrast_ratio(text_fg_colors["sub_fg"], _sample_region_median_rgb(bg_snapshot, sb))
                for sb in sub_boxes
            ]
            wcag_details["sub"] = round(min(ratios), 2)
        if "sig_fg" in text_fg_colors:
            wcag_details["sig"] = round(
                wcag_contrast_ratio(text_fg_colors["sig_fg"], _sample_region_median_rgb(bg_snapshot, sig_box)), 2
            )
        if wcag_details:
            wcag_min_ratio = min(wcag_details.values())
            if enforce_wcag:
                head_min_req = 3.5 if head_font_size >= 64 else 4.5
                if wcag_details.get("head", 21.0) < head_min_req:
                    issues.append(f"wcag_head_low:{wcag_details['head']}<{head_min_req}")
                if wcag_details.get("pill", 21.0) < 4.0:
                    issues.append(f"wcag_pill_low:{wcag_details['pill']}<4.0")
                if wcag_details.get("sub", 21.0) < 4.0:
                    issues.append(f"wcag_sub_low:{wcag_details['sub']}<4.0")

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "text_safe_zone": list(text_safe_zone),
        "pill_box": list(pill_box),
        "head_boxes": [list(b) for b in head_boxes],
        "sub_boxes": [list(b) for b in sub_boxes],
        "sig_box": list(sig_box),
        "sticker_boxes": [list(b) for b in sticker_boxes],
        "head_font_size": int(head_font_size),
        "wcag_min_ratio": wcag_min_ratio,
        "wcag_details": wcag_details,
        "fg_bg_luma_delta": round(fg_bg_luma_delta, 4) if fg_bg_luma_delta is not None else None,
    }


def _render_heterogeneous_canvas(
    *,
    lm: int,
    palette: tuple[str, str, str, str, str, str, str, bool],
    sig: str,
    s_short: str,
    ep_badge: str,
    hook_raw: str,
    sub_clean: str,
    valid_cutouts: list[Path],
    sticker_cache: dict[tuple[str, int], Any] | None,
    video_frame_path: Path | None,
    highlight_terms: list[str],
    cutout_luma: float | None,
    paper_grain: bool,
) -> tuple[Any, list[str], list[str], str, dict[str, Any]]:
    """Render P1 heterogeneous unframed templates: lm=6 cinema_fullbleed, lm=7 duel_split, lm=8 editorial_bold."""
    from PIL import ImageOps

    W, H = COVER_WIDTH, COVER_HEIGHT
    bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = palette

    def _get_sticker(p: Path, max_box: int) -> Any:
        key = (str(p), max_box)
        if sticker_cache is not None and key in sticker_cache:
            return sticker_cache[key]
        st = prepare_diecut_sticker(p, max_box)
        if sticker_cache is not None:
            sticker_cache[key] = st
        return st

    def _adaptive_mount_hex(default_hex: str, alt_hex: str) -> str:
        if cutout_luma is None:
            return default_hex
        dl = abs(cutout_luma - relative_luminance_rgb(_hex_rgb(default_hex)))
        al = abs(cutout_luma - relative_luminance_rgb(_hex_rgb(alt_hex)))
        return alt_hex if (dl < 0.24 and al >= dl + 0.14) else default_hex

    sticker_boxes: list[tuple[int, int, int, int]] = []
    fg_bg_luma_delta: float | None = None
    divider_coord: tuple[str, int] | None = None
    has_sub = bool(sub_clean and sub_clean != hook_raw)
    pill_text = f"{s_short} · {ep_badge}"
    eff_head_fg = _hex_rgb(fg_hex)
    eff_sub_fg = _hex_rgb(sub_hex)
    eff_sig_fg = _hex_rgb(acc_hex if is_dark else sub_hex)
    eff_pill_bg = _hex_rgb(pill_bg_hex)
    eff_pill_fg = _hex_rgb(pill_fg_hex)
    eff_is_dark = is_dark
    underline_hi = True

    if lm == 6:
        # 6: Cinema Full-Bleed (real video stage frame OR dramatic radial-lit gallery hero, ZERO museum frame)
        has_vframe = video_frame_path is not None and Path(video_frame_path).is_file()
        eff_is_dark = True
        eff_head_fg = (255, 252, 245)
        eff_sub_fg = (224, 230, 236)
        eff_sig_fg = (232, 200, 130)
        eff_pill_bg = (232, 193, 112)
        eff_pill_fg = (18, 22, 28)

        if has_vframe:
            with Image.open(Path(video_frame_path)) as vraw:
                base = ImageOps.fit(vraw.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS).convert("RGBA")
            # Directional cinema scrim: rich dark ramp reaching >=82% opacity by headline zone (y>=550)
            # so even bright parchment stage frames guarantee WCAG >= 8:1 while top stage stays vivid.
            scrim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            sd = ImageDraw.Draw(scrim, "RGBA")
            ramp_start = int(H * 0.34)
            ramp_solid = int(H * 0.52)
            for y in range(ramp_start, H, 2):
                if y <= ramp_solid:
                    t = max(0.0, (y - ramp_start) / float(max(1, ramp_solid - ramp_start)))
                    alp = int(min(218, (t ** 0.85) * 218))
                else:
                    t2 = max(0.0, (y - ramp_solid) / float(max(1, H - ramp_solid)))
                    alp = int(min(248, 218 + t2 * 30))
                sd.line([(0, y), (W, y)], fill=(12, 16, 24, alp), width=2)
            for y in range(0, 175, 2):
                t_top = max(0.0, 1.0 - y / 175.0)
                alp = int(178 * (t_top ** 1.15))
                sd.line([(0, y), (W, y)], fill=(10, 14, 22, alp), width=2)
            base = Image.alpha_composite(base, scrim)
            fg_bg_luma_delta = 0.42
            text_safe_zone = (72, 520, W - 72, H - 52)
            text_x, max_text_w = 82, W - 164
            pill_y = 66
            sig_xy = (W - 82, H - 96)
            head_start_y_fixed = 576
            max_head_lines = 2
            max_sub_lines = 1
            head_start_sz = 90
            sub_start_sz = 34
            head_serif = True
            is_horizontal = True
            acc_bar_col = ensure_wcag_accent_color(acc_hex, (14, 18, 26), fallback_fg_hex="#F2D194", min_ratio=4.8)
            pill_is_minimal = True
        else:
            # Radial-lit full-bleed dark gallery poster (zero rounded frame / zero corner brackets).
            dark_bg = bg_hex if is_dark else "#162632"
            dark_rgb = _hex_rgb(dark_bg)
            base = Image.new("RGBA", (W, H), (*dark_rgb, 255))
            if paper_grain:
                base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, alpha=11))
            glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow, "RGBA")
            gr, gg, gb = _hex_rgb(acc_hex if is_dark else "#E8C170")
            hero_cx, hero_cy = 1096, 510
            for r_step in range(470, 60, -18):
                frac = 1.0 - r_step / 470.0
                gd.ellipse(
                    (hero_cx - r_step, hero_cy - r_step, hero_cx + r_step, hero_cy + r_step),
                    fill=(gr, gg, gb, int(10 + 38 * frac)),
                )
            base = Image.alpha_composite(base, glow)
            # Subtle sweeping diagonal dark wash on left for clean text legibility.
            wash = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            wd = ImageDraw.Draw(wash, "RGBA")
            for x in range(0, 880, 4):
                alp = int(96 * (1.0 - x / 880.0) ** 1.3)
                wd.line([(x, 0), (x, H)], fill=(8, 12, 18, alp), width=4)
            base = Image.alpha_composite(base, wash)
            if valid_cutouts:
                main_st = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], 560), 580, 820)
                mx = max(800, min(W - 44 - main_st.width, hero_cx - main_st.width // 2))
                my = max(72, min(H - 72 - main_st.height, hero_cy - main_st.height // 2))
                base.alpha_composite(main_st, (mx, my))
                sticker_boxes.append(_visible_sticker_bbox_on_canvas(main_st, mx, my))
                if cutout_luma is not None:
                    fg_bg_luma_delta = abs(cutout_luma - relative_luminance_rgb(dark_rgb))
            text_safe_zone = (72, 68, 774, H - 68)
            text_x, max_text_w = 82, 676
            pill_y = 148
            sig_xy = (82, H - 108)
            head_start_y_fixed = None
            max_head_lines = 3 if _display_units(hook_raw) > 15.0 else 2
            max_sub_lines = 2
            head_start_sz = 84
            sub_start_sz = 32
            head_serif = True
            is_horizontal = False
            acc_bar_col = ensure_wcag_accent_color(acc_hex, dark_rgb, fallback_fg_hex="#F2D194", min_ratio=4.8)
            pill_is_minimal = True
            divider_coord = ("x", 786)

    elif lm == 7:
        # 7: Full-Bleed Contrast Duel Split (54% editorial panel + 46% contrasting showcase field; honors light/dark!)
        split_x = 768
        left_hex = bg_hex
        right_default = "#F4ECE0" if is_dark else "#1A2E38"
        right_alt = "#1C2F39" if relative_luminance_rgb(_hex_rgb(right_default)) > 0.45 else "#F4ECE0"
        right_hex = _adaptive_mount_hex(right_default, right_alt)
        left_rgb = _hex_rgb(left_hex)
        right_rgb = _hex_rgb(right_hex)
        eff_is_dark = is_dark
        eff_head_fg = (255, 252, 245) if is_dark else (24, 28, 34)
        eff_sub_fg = (218, 228, 232) if is_dark else (68, 74, 80)
        eff_sig_fg = ensure_wcag_accent_color(acc_hex, left_rgb, fallback_fg_hex="#E8C170" if is_dark else "#6B2A1E", min_ratio=4.6)
        eff_pill_bg = _hex_rgb(acc_hex)
        eff_pill_fg = (20, 24, 30) if relative_luminance_rgb(eff_pill_bg) > 0.30 else (255, 250, 242)

        base = Image.new("RGBA", (W, H), (*left_rgb, 255))
        draw_bg = ImageDraw.Draw(base, "RGBA")
        draw_bg.rectangle((split_x, 0, W, H), fill=(*right_rgb, 255))
        if paper_grain:
            base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, alpha=11))
        draw_bg = ImageDraw.Draw(base, "RGBA")
        right_is_light = relative_luminance_rgb(right_rgb) > 0.45
        grid_col = (118, 98, 72, 24) if right_is_light else (232, 210, 165, 22)
        _draw_archival_grid(draw_bg, (split_x + 12, 16, W - 16, H - 16), grid_col, step=56, margin=20)
        # Subtle contrasting circle halo behind hero cutout(s).
        acc_bar_col = ensure_wcag_accent_color(acc_hex, left_rgb, fallback_fg_hex="#E8C170", min_ratio=4.8)
        draw_bg.rectangle((split_x - 3, 0, split_x + 3, H), fill=(*acc_bar_col, 245))
        if cutout_luma is not None:
            fg_bg_luma_delta = abs(cutout_luma - relative_luminance_rgb(right_rgb))

        if valid_cutouts:
            if len(valid_cutouts) >= 2:
                # Dual stacked exhibit comparison on right field.
                st1 = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], 390), W - split_x - 96, 405)
                st2 = _fit_sticker_to_zone(_get_sticker(valid_cutouts[1], 360), W - split_x - 96, 395)
                cx = split_x + (W - split_x) // 2
                mx1 = max(split_x + 32, min(W - 32 - st1.width, cx - st1.width // 2))
                my1 = max(56, 286 - st1.height // 2)
                mx2 = max(split_x + 32, min(W - 32 - st2.width, cx - st2.width // 2))
                my2 = min(H - 56 - st2.height, 772 - st2.height // 2)
                # Subtle horizontal separator with small VS badge.
                mid_div_y = 532
                div_line_col = (120, 96, 72, 120) if right_is_light else (232, 200, 130, 120)
                draw_bg.line([(split_x + 56, mid_div_y), (W - 56, mid_div_y)], fill=div_line_col, width=2)
                base.alpha_composite(st1, (mx1, my1))
                sticker_boxes.append(_visible_sticker_bbox_on_canvas(st1, mx1, my1))
                base.alpha_composite(st2, (mx2, my2))
                sticker_boxes.append(_visible_sticker_bbox_on_canvas(st2, mx2, my2))
                badge_d = ImageDraw.Draw(base, "RGBA")
                vs_lbl = "对比"
                f_vs = _load_font(22, serif=False, weight="bold")
                vw, vh, vb = _text_size(badge_d, vs_lbl, f_vs)
                badge_d.rounded_rectangle((cx - vw // 2 - 18, mid_div_y - 19, cx + vw // 2 + 18, mid_div_y + 19), radius=19, fill=(*left_rgb, 248), outline=(*acc_bar_col, 230), width=2)
                badge_d.text((cx - vw // 2 - vb[0], mid_div_y - vh // 2 - vb[1]), vs_lbl, font=f_vs, fill=(255, 250, 240, 255))
            else:
                cx, cy = split_x + (W - split_x) // 2, H // 2
                halo_col = (*acc_bar_col, 42) if right_is_light else (244, 236, 220, 32)
                draw_bg.ellipse((cx - 244, cy - 244, cx + 244, cy + 244), fill=halo_col, outline=(*acc_bar_col, 140), width=2)
                st1 = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], 500), W - split_x - 84, H - 140)
                mx = max(split_x + 32, min(W - 32 - st1.width, cx - st1.width // 2))
                my = max(64, min(H - 64 - st1.height, cy - st1.height // 2))
                base.alpha_composite(st1, (mx, my))
                sticker_boxes.append(_visible_sticker_bbox_on_canvas(st1, mx, my))

        text_safe_zone = (68, 72, split_x - 36, H - 72)
        text_x, max_text_w = 78, split_x - 128
        pill_y = 148
        sig_xy = (78, H - 110)
        head_start_y_fixed = None
        max_head_lines = 3 if _display_units(hook_raw) > 15.0 else 2
        max_sub_lines = 2
        head_start_sz = 82
        sub_start_sz = 31
        head_serif = False
        is_horizontal = False
        pill_is_minimal = False
        divider_coord = ("x", split_x)

    else:
        # 8: Unframed Editorial Bold (Monocle/Economist-inspired giant typography poster for 360px feed)
        default_bg = bg_hex
        alt_bg = "#F5EFE3" if is_dark else "#182834"
        if cutout_luma is not None:
            dl = abs(cutout_luma - relative_luminance_rgb(_hex_rgb(default_bg)))
            al = abs(cutout_luma - relative_luminance_rgb(_hex_rgb(alt_bg)))
            if dl < 0.24 and al >= dl + 0.14:
                eff_bg_hex = alt_bg
                eff_is_dark = not is_dark
            else:
                eff_bg_hex = default_bg
                eff_is_dark = is_dark
        else:
            eff_bg_hex = default_bg
            eff_is_dark = is_dark

        bg_rgb = _hex_rgb(eff_bg_hex)
        eff_head_fg = (250, 246, 238) if eff_is_dark else (24, 28, 34)
        eff_sub_fg = (206, 218, 226) if eff_is_dark else (68, 74, 80)
        acc_bar_col = ensure_wcag_accent_color(acc_hex, bg_rgb, fallback_fg_hex="#E8C170" if eff_is_dark else "#8B2F1B", min_ratio=4.6)
        eff_sig_fg = acc_bar_col if eff_is_dark else eff_sub_fg
        eff_pill_bg = bg_rgb
        eff_pill_fg = eff_head_fg

        base = Image.new("RGBA", (W, H), (*bg_rgb, 255))
        if paper_grain:
            base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, alpha=13))
        draw_bg = ImageDraw.Draw(base, "RGBA")
        # Crisp masthead rule (zero rounded frame, zero corner brackets!).
        draw_bg.rectangle((0, 0, W, 14), fill=(*acc_bar_col, 255))
        draw_bg.line([(76, 128), (W - 76, 128)], fill=(*acc_bar_col, 190), width=2)
        draw_bg.line([(76, H - 120), (W - 76, H - 120)], fill=(*eff_head_fg, 44), width=1)

        # Unboxed large hero cutout resting cleanly in bottom-right zone with subtle ambient disc.
        if valid_cutouts:
            disc_cx, disc_cy = 1096, 650
            disc_col = (*acc_bar_col, 32 if eff_is_dark else 26)
            draw_bg.ellipse((disc_cx - 250, disc_cy - 250, disc_cx + 250, disc_cy + 250), fill=disc_col)
            st1 = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], 500), 540, 560)
            mx = max(810, min(W - 64 - st1.width, disc_cx - st1.width // 2))
            my = max(210, min(H - 134 - st1.height, disc_cy - st1.height // 2))
            base.alpha_composite(st1, (mx, my))
            sticker_boxes.append(_visible_sticker_bbox_on_canvas(st1, mx, my))
            if cutout_luma is not None:
                fg_bg_luma_delta = abs(cutout_luma - relative_luminance_rgb(bg_rgb))

        text_safe_zone = (64, 48, 796, H - 48)
        text_x, max_text_w = 78, 706
        pill_y = 64
        sig_xy = (78, H - 96)
        head_start_y_fixed = 198
        max_head_lines = 3 if _display_units(hook_raw) > 14.0 else 2
        max_sub_lines = 2
        head_start_sz = 92
        sub_start_sz = 33
        head_serif = True
        is_horizontal = False
        pill_is_minimal = True
        divider_coord = None

    # Take pre-text background snapshot for exact WCAG verification!
    bg_snapshot = base.convert("RGB")
    draw = ImageDraw.Draw(base, "RGBA")

    # 1. Signature
    sig_sz = 25
    f_sig = _load_font(sig_sz, serif=False, weight="medium")
    sig_w, sig_h, sig_bb = _text_size(draw, sig, f_sig)
    while sig_sz > 18 and sig_w > 540:
        sig_sz -= 2
        f_sig = _load_font(sig_sz, serif=False, weight="medium")
        sig_w, sig_h, sig_bb = _text_size(draw, sig, f_sig)
    sig_x = (sig_xy[0] - sig_w) if (lm == 6 and is_horizontal) else sig_xy[0]
    sig_y = sig_xy[1]
    draw.text((sig_x - sig_bb[0], sig_y - sig_bb[1]), sig, font=f_sig, fill=(*eff_sig_fg, 240))
    sig_box = (sig_x, sig_y, sig_x + sig_w, sig_y + sig_h)

    # 2. Top masthead badge / editorial pill
    if lm == 8:
        # Unboxed Monocle masthead: series_short on left, EP badge on right (below masthead bar).
        pill_sz = 30
        f_pill = _load_font(pill_sz, serif=False, weight="bold")
        pw_txt, ph_txt, pb = _text_size(draw, s_short, f_pill)
        while pw_txt > 520 and pill_sz > 22:
            pill_sz -= 2
            f_pill = _load_font(pill_sz, serif=False, weight="bold")
            pw_txt, ph_txt, pb = _text_size(draw, s_short, f_pill)
        draw.text((text_x - pb[0], pill_y - pb[1]), s_short, font=f_pill, fill=(*acc_bar_col, 255))
        pill_box = (text_x, pill_y, text_x + pw_txt, pill_y + ph_txt)
        # Right-side episode stamp outside text_safe_zone? Draw cleanly inside top-right masthead margin.
        f_ep = _load_font(28, serif=False, weight="bold")
        ew, eh, eb = _text_size(draw, ep_badge, f_ep)
        draw.text((W - 78 - ew - eb[0], pill_y + 2 - eb[1]), ep_badge, font=f_ep, fill=(*eff_head_fg, 232))
        pill_text = f"{s_short} · {ep_badge}"
    elif pill_is_minimal:
        pill_sz = 28
        f_pill = _load_font(pill_sz, serif=False, weight="bold")
        pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
        while (pw_txt + 36) > max_text_w and pill_sz > 20:
            pill_sz -= 2
            f_pill = _load_font(pill_sz, serif=False, weight="bold")
            pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
        if lm == 6 and is_horizontal:
            # Translucent dark backing plate over video frames so minimal badge always stays razor-sharp.
            pill_box = (text_x, pill_y, text_x + pw_txt + 36, pill_y + ph_txt + 16)
            draw.rounded_rectangle(pill_box, radius=10, fill=(10, 14, 22, 198))
            draw.rounded_rectangle((text_x + 10, pill_y + 8, text_x + 16, pill_y + ph_txt + 8), radius=3, fill=(*acc_bar_col, 255))
            draw.text((text_x + 26 - pb[0], pill_y + 8 - pb[1]), pill_text, font=f_pill, fill=(255, 252, 245, 255))
            eff_pill_fg = (255, 252, 245)
            eff_pill_bg = (14, 18, 26)
        else:
            draw.rounded_rectangle((text_x, pill_y + 2, text_x + 8, pill_y + ph_txt + 2), radius=3, fill=(*acc_bar_col, 255))
            draw.text((text_x + 20 - pb[0], pill_y - pb[1]), pill_text, font=f_pill, fill=(*eff_head_fg, 245))
            pill_box = (text_x, pill_y, text_x + 20 + pw_txt, pill_y + ph_txt + 4)
            eff_pill_fg = eff_head_fg
            eff_pill_bg = _sample_region_median_rgb(bg_snapshot, pill_box)
    else:
        pill_sz = 28
        f_pill = _load_font(pill_sz, serif=False, weight="bold")
        pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
        pad_x, pad_y = 22, 10
        while (pw_txt + pad_x * 2) > max_text_w and pill_sz > 20:
            pill_sz -= 2
            f_pill = _load_font(pill_sz, serif=False, weight="bold")
            pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
        pw, ph = pw_txt + pad_x * 2, ph_txt + pad_y * 2
        pill_box = (text_x, pill_y, text_x + pw, pill_y + ph)
        draw.rounded_rectangle(pill_box, radius=10, fill=(*eff_pill_bg, 255))
        draw.text((text_x + pad_x - pb[0], pill_y + pad_y - pb[1]), pill_text, font=f_pill, fill=(*eff_pill_fg, 255))

    # 3. Headline + subtitle fit (preferring >=48px readable mobile headline floor!)
    head_start_y = head_start_y_fixed if head_start_y_fixed is not None else (pill_box[3] + 44)
    bottom_limit_y = (H - 86) if (lm == 6 and is_horizontal) else (sig_y - 34)
    if lm == 8:
        bottom_limit_y = H - 150
    avail_h = max(140, bottom_limit_y - head_start_y)

    best_layout: tuple[Any, list[str], int, Any, list[str], int] | None = None
    # On lm=6 cinema fullbleed with video frame, keep 1 concise subtitle line max and big headline.
    for allow_drop_sub in (False, True):
        use_sub = has_sub and (not allow_drop_sub)
        for h_sz in range(head_start_sz, 39, -3):
            f_head = _load_font(h_sz, serif=head_serif, weight="bold")
            h_lines, h_ok = _wrap_text_lines_balanced(
                draw,
                hook_raw,
                f_head,
                max_text_w,
                max_lines=max_head_lines,
                prefer_single=(lm == 6 and is_horizontal and _display_units(hook_raw) <= 16.0),
            )
            if not h_ok:
                continue
            h_step = int(h_sz * (1.24 if is_horizontal else 1.28))
            h_total = len(h_lines) * h_step
            if not use_sub:
                if h_total <= avail_h:
                    best_layout = (f_head, h_lines, h_sz, None, [], 0)
                    break
                continue
            accent_gap = 28 if is_horizontal else 40
            for s_sz in range(sub_start_sz, 23, -2):
                f_sub = _load_font(s_sz, serif=False, weight="medium")
                s_lines, s_ok = _wrap_text_lines_balanced(
                    draw,
                    sub_clean,
                    f_sub,
                    (max_text_w - 580) if (lm == 6 and is_horizontal) else max_text_w,
                    max_lines=max_sub_lines,
                    prefer_single=is_horizontal,
                )
                if not s_ok:
                    continue
                s_step = int(s_sz * 1.42)
                if h_total + accent_gap + len(s_lines) * s_step <= avail_h:
                    best_layout = (f_head, h_lines, h_sz, f_sub, s_lines, s_sz)
                    break
            if best_layout is not None:
                break
        if best_layout is not None:
            break

    if best_layout is None:
        # Final fallback with graceful clause ellipsis on subtitle.
        for h_sz in range(60, 31, -3):
            f_head = _load_font(h_sz, serif=head_serif, weight="bold")
            h_lines, h_ok = _wrap_text_lines_balanced(draw, hook_raw, f_head, max_text_w, max_lines=max_head_lines)
            if not h_ok:
                continue
            h_step = int(h_sz * 1.26)
            h_total = len(h_lines) * h_step
            sub_w_lim = (max_text_w - 580) if (lm == 6 and is_horizontal) else max_text_w
            f_sub = _load_font(25, serif=False, weight="medium")
            s_lines = (
                distill_subtitle_semantic_clauses(draw, sub_clean, f_sub, sub_w_lim, max_sub_lines, avoid_text=hook_raw)
                if has_sub
                else []
            )
            s_total = len(s_lines) * 36
            if h_total + (28 if s_lines else 0) + s_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, f_sub if s_lines else None, s_lines, 25 if s_lines else 0)
                break
    if best_layout is None:
        raise ValueError(f"cover_text_cannot_fit_zone:lm={lm}:hook={hook_raw!r}:sub={sub_clean!r}")

    f_head, h_lines, h_sz, f_sub, sub_lines, s_sz = best_layout
    cur_y = head_start_y
    h_step = int(h_sz * (1.24 if is_horizontal else 1.28))
    head_boxes: list[tuple[int, int, int, int]] = []
    # Re-ensure accent contrast directly against sampled headline background.
    head_sample_bg = _sample_region_median_rgb(bg_snapshot, (text_x, head_start_y, text_x + min(420, max_text_w), min(H - 20, head_start_y + h_step)))
    hi_rgb = ensure_wcag_accent_color(acc_hex, head_sample_bg, fallback_fg_hex="#F2D194" if eff_is_dark else "#8B2F1B", min_ratio=4.6)

    for ln in h_lines:
        hb = _draw_rich_headline_line(
            draw,
            text_x,
            cur_y,
            ln,
            f_head,
            (*eff_head_fg, 255),
            (*hi_rgb, 255),
            highlight_terms,
            is_dark=eff_is_dark,
            shadow_alpha=155 if lm == 6 else 112,
            underline_highlight=underline_hi,
        )
        head_boxes.append(hb)
        cur_y += h_step

    sub_boxes: list[tuple[int, int, int, int]] = []
    if sub_lines and f_sub is not None:
        cur_y += 14 if is_horizontal else 18
        draw.rounded_rectangle((text_x, cur_y, text_x + 92, cur_y + 5), radius=2, fill=(*hi_rgb, 240))
        cur_y += 18 if is_horizontal else 22
        s_step = int(s_sz * 1.42)
        for sln in sub_lines:
            sw, sh, sb = _text_size(draw, sln, f_sub)
            if eff_is_dark:
                draw.text((text_x - sb[0] + 1, cur_y - sb[1] + 2), sln, font=f_sub, fill=(0, 0, 0, 120))
            draw.text((text_x - sb[0], cur_y - sb[1]), sln, font=f_sub, fill=(*eff_sub_fg, 248))
            sub_boxes.append((text_x, cur_y, text_x + sw, cur_y + sh))
            cur_y += s_step

    # On lm=6 with video_frame_path, pill is at top-left while headline/sub/sig are in lower strip — validate cleanly.
    verify_safe_zone = (72, 48, W - 72, H - 48) if (lm == 6 and is_horizontal) else text_safe_zone
    layout_qa = _verify_layout_bounds(
        text_safe_zone=verify_safe_zone,
        pill_box=pill_box,
        head_boxes=head_boxes,
        sub_boxes=sub_boxes,
        sig_box=sig_box,
        sticker_boxes=sticker_boxes,
        divider_coord=divider_coord,
        rendered_lines=[pill_text, *h_lines, *sub_lines],
        is_horizontal=is_horizontal,
        bg_snapshot=bg_snapshot,
        text_fg_colors={
            "pill_fg": eff_pill_fg,
            "pill_bg": eff_pill_bg,
            "head_fg": eff_head_fg,
            "sub_fg": eff_sub_fg,
            "sig_fg": eff_sig_fg,
        },
        head_font_size=h_sz,
        fg_bg_luma_delta=fg_bg_luma_delta,
        enforce_wcag=True,
    )
    if not layout_qa["ok"]:
        raise ValueError(f"cover_layout_qa_failed:lm={lm}:{layout_qa['issues']}")
    return base, h_lines, sub_lines, pill_text, layout_qa


def _render_cover_canvas(
    *,
    layout_mode: int,
    palette: tuple[str, str, str, str, str, str, str, bool],
    sig: str,
    s_short: str,
    ep_badge: str,
    hook_raw: str,
    sub_clean: str,
    valid_cutouts: list[Path],
    sticker_cache: dict[tuple[str, int], Any] | None = None,
    video_frame_path: Path | None = None,
    highlight_terms: list[str] | None = None,
    paper_grain: bool = True,
) -> tuple[Any, list[str], list[str], str, dict[str, Any]]:
    W, H = COVER_WIDTH, COVER_HEIGHT
    bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = palette
    lm = int(layout_mode) % 9 if int(layout_mode) >= 6 else int(layout_mode) % 6
    cutout_luma = measure_cutout_luminance(str(valid_cutouts[0]))["mean_luma"] if valid_cutouts else None
    eff_hi_terms = extract_highlight_terms(hook_raw, explicit_terms=highlight_terms)

    if lm in (6, 7, 8):
        return _render_heterogeneous_canvas(
            lm=lm,
            palette=palette,
            sig=sig,
            s_short=s_short,
            ep_badge=ep_badge,
            hook_raw=hook_raw,
            sub_clean=sub_clean,
            valid_cutouts=valid_cutouts,
            sticker_cache=sticker_cache,
            video_frame_path=video_frame_path,
            highlight_terms=eff_hi_terms,
            cutout_luma=cutout_luma,
            paper_grain=paper_grain,
        )

    base = Image.new("RGBA", (W, H), _hex_rgba(bg_hex))
    if paper_grain:
        base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, alpha=10))
    draw = ImageDraw.Draw(base, "RGBA")

    def _get_sticker(p: Path, max_box: int) -> Any:
        key = (str(p), max_box)
        if sticker_cache is not None and key in sticker_cache:
            return sticker_cache[key]
        st = prepare_diecut_sticker(p, max_box)
        if sticker_cache is not None:
            sticker_cache[key] = st
        return st

    # Adaptive museum showcase deck polarity (P0-2): maximize foreground cutout luminance separation!
    default_mount_is_light = is_dark
    mount_is_light = default_mount_is_light
    if cutout_luma is not None and lm in (2, 3, 4, 5):
        light_luma = relative_luminance_rgb(_hex_rgb("#F5EFE3"))
        dark_luma = relative_luminance_rgb(_hex_rgb("#1C2F39"))
        cur_delta = abs(cutout_luma - (light_luma if default_mount_is_light else dark_luma))
        alt_delta = abs(cutout_luma - (dark_luma if default_mount_is_light else light_luma))
        if cur_delta < 0.24 and alt_delta >= cur_delta + 0.14:
            mount_is_light = not default_mount_is_light

    showcase_bg_hex = "#F5EFE3" if mount_is_light else "#1C2F39"
    showcase_grid_rgba = (118, 98, 72, 26) if mount_is_light else (232, 210, 165, 24)
    showcase_halo_rgba = _hex_rgba(acc_hex, 54 if mount_is_light else 42)
    showcase_ring_rgba = _hex_rgba(acc_hex, 152)
    mount_luma = relative_luminance_rgb(_hex_rgb(showcase_bg_hex if lm in (2, 3, 4, 5) else bg_hex))
    fg_bg_luma_delta = abs(cutout_luma - mount_luma) if cutout_luma is not None else None

    is_horizontal = lm in (3, 5)
    divider_coord: tuple[str, int] | None = None

    if lm == 0:
        # 0: Classic Framed Museum Medallion (right circular ring + left editorial column)
        draw.rounded_rectangle((48, 48, W - 48, H - 48), radius=34, fill=_hex_rgba(card_hex, 168), outline=_hex_rgba(acc_hex, 128), width=2)
        draw.rounded_rectangle((62, 62, W - 62, H - 62), radius=26, outline=_hex_rgba(acc_hex, 54), width=1)
        _draw_corner_brackets(draw, (82, 82, W - 82, H - 82), _hex_rgba(acc_hex, 172))
        draw.ellipse((812, 218, 1344, 750), fill=_hex_rgba(bg_hex, 224), outline=_hex_rgba(acc_hex, 165), width=3)
        draw.ellipse((840, 246, 1316, 722), outline=_hex_rgba(acc_hex, 82), width=2)
        text_safe_zone = (100, 96, 760, H - 96)
        text_x, max_text_w = 112, 632
        pill_y = 186
        sig_xy = (112, H - 134)
        ill_box = (786, 98, W - 76, H - 98)
        hero_cx, hero_cy = 1078, 492
        ill_scale, sec_scale = 452, 240
        divider_coord = ("x", 780)
        head_serif = True
    elif lm == 1:
        # 1: Arched Alcove Showcase (left tall museum arch + right editorial column)
        draw.rounded_rectangle((48, 48, W - 48, H - 48), radius=34, fill=_hex_rgba(card_hex, 172), outline=_hex_rgba(acc_hex, 128), width=2)
        draw.rounded_rectangle((62, 62, W - 62, H - 62), radius=26, outline=_hex_rgba(acc_hex, 54), width=1)
        _draw_corner_brackets(draw, (82, 82, W - 82, H - 82), _hex_rgba(acc_hex, 172))
        draw.rounded_rectangle((96, 128, 608, 952), radius=248, fill=_hex_rgba(bg_hex, 232), outline=_hex_rgba(acc_hex, 165), width=3)
        draw.rounded_rectangle((114, 146, 590, 934), radius=232, outline=_hex_rgba(acc_hex, 76), width=1)
        text_safe_zone = (654, 96, W - 98, H - 96)
        text_x, max_text_w = 672, 652
        pill_y = 186
        sig_xy = (672, H - 134)
        ill_box = (82, 108, 626, H - 108)
        hero_cx, hero_cy = 352, 540
        ill_scale, sec_scale = 446, 238
        divider_coord = ("x", 640)
        head_serif = False
    elif lm == 2:
        # 2: Right Framed Archival Grid Cabinet (v4 high-craft grid plate, high-contrast split)
        draw.rounded_rectangle((48, 48, W - 48, H - 48), radius=32, fill=_hex_rgba(bg_hex, 255), outline=_hex_rgba(acc_hex, 148), width=2)
        cab = (792, 76, W - 76, H - 76)
        draw.rounded_rectangle(cab, radius=24, fill=_hex_rgba(showcase_bg_hex, 255), outline=_hex_rgba(acc_hex, 196), width=3)
        _draw_archival_grid(draw, cab, showcase_grid_rgba, step=48)
        draw.rounded_rectangle((cab[0] + 14, cab[1] + 14, cab[2] - 14, cab[3] - 14), radius=18, outline=showcase_ring_rgba, width=1)
        draw.ellipse((cab[0] + 64, 240, cab[2] - 64, 816), fill=showcase_halo_rgba, outline=_hex_rgba(acc_hex, 112), width=2)
        _draw_corner_brackets(draw, (78, 78, 762, H - 78), _hex_rgba(acc_hex, 168), arm=22, width=2)
        text_safe_zone = (98, 96, 762, H - 96)
        text_x, max_text_w = 110, 636
        pill_y = 186
        sig_xy = (110, H - 134)
        ill_box = (cab[0] + 14, cab[1] + 16, cab[2] - 14, cab[3] - 16)
        hero_cx, hero_cy = (cab[0] + cab[2]) // 2, H // 2
        ill_scale, sec_scale = 446, 236
        divider_coord = ("x", cab[0])
        head_serif = True
    elif lm == 3:
        # 3: Upper Curated Plaque + Lower Panoramic Museum Plinth (framed double-rule)
        draw.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, fill=_hex_rgba(bg_hex, 255), outline=_hex_rgba(acc_hex, 150), width=2)
        draw.rounded_rectangle((46, 464, W - 46, H - 46), radius=26, corners=(False, False, True, True), fill=_hex_rgba(showcase_bg_hex, 255))
        draw.rectangle((46, 456, W - 46, 468), fill=_hex_rgba(acc_hex, 240))
        draw.line([(68, 444), (W - 68, 444)], fill=_hex_rgba(acc_hex, 112), width=1)
        _draw_archival_grid(draw, (48, 470, W - 48, H - 48), showcase_grid_rgba, step=52)
        draw.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, outline=_hex_rgba(acc_hex, 165), width=3)
        draw.rounded_rectangle((62, 486, W - 62, H - 62), radius=20, outline=showcase_ring_rgba, width=1)
        draw.ellipse((W // 2 - 360, 500, W // 2 + 360, H - 76), fill=showcase_halo_rgba, outline=_hex_rgba(acc_hex, 108), width=2)
        _draw_corner_brackets(draw, (74, 72, W - 74, 424), _hex_rgba(acc_hex, 148), arm=20, width=2)
        text_safe_zone = (88, 66, W - 88, 440)
        text_x, max_text_w = 104, W - 208
        pill_y = 88
        sig_xy = (W - 104, 96)
        ill_box = (92, 492, W - 92, H - 68)
        hero_cx, hero_cy = W // 2, 742
        ill_scale, sec_scale = 392, 232
        divider_coord = ("y", 456)
        head_serif = True
    elif lm == 4:
        # 4: Left Framed Archival Grid Cabinet + Right典藏 Editorial Column (zero slanted polygon)
        draw.rounded_rectangle((48, 48, W - 48, H - 48), radius=32, fill=_hex_rgba(card_hex, 255), outline=_hex_rgba(acc_hex, 148), width=2)
        cab = (76, 76, 636, H - 76)
        draw.rounded_rectangle(cab, radius=24, fill=_hex_rgba(showcase_bg_hex, 255), outline=_hex_rgba(acc_hex, 198), width=3)
        _draw_archival_grid(draw, cab, showcase_grid_rgba, step=48)
        draw.rounded_rectangle((cab[0] + 14, cab[1] + 14, cab[2] - 14, cab[3] - 14), radius=18, outline=showcase_ring_rgba, width=1)
        draw.ellipse((cab[0] + 46, 260, cab[2] - 46, 796), fill=showcase_halo_rgba, outline=_hex_rgba(acc_hex, 118), width=2)
        draw.rectangle((650, 76, 658, H - 76), fill=_hex_rgba(acc_hex, 224))
        _draw_corner_brackets(draw, (682, 78, W - 78, H - 78), _hex_rgba(acc_hex, 168), arm=22, width=2)
        text_safe_zone = (684, 96, W - 96, H - 96)
        text_x, max_text_w = 702, W - 814
        pill_y = 186
        sig_xy = (702, H - 134)
        ill_box = (cab[0] + 14, cab[1] + 16, cab[2] - 14, cab[3] - 16)
        hero_cx, hero_cy = (cab[0] + cab[2]) // 2, H // 2
        ill_scale, sec_scale = 432, 226
        divider_coord = ("x", 658)
        head_serif = False
    else:
        # 5: Upper Panoramic Exhibit Vitrine + Lower Curated Plaque (framed double-rule)
        draw.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, fill=_hex_rgba(bg_hex, 255), outline=_hex_rgba(acc_hex, 150), width=2)
        draw.rounded_rectangle((46, 46, W - 46, 608), radius=26, corners=(True, True, False, False), fill=_hex_rgba(showcase_bg_hex, 255))
        _draw_archival_grid(draw, (48, 48, W - 48, 604), showcase_grid_rgba, step=52)
        draw.rectangle((46, 604, W - 46, 616), fill=_hex_rgba(acc_hex, 240))
        draw.line([(68, 628), (W - 68, 628)], fill=_hex_rgba(acc_hex, 112), width=1)
        draw.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, outline=_hex_rgba(acc_hex, 165), width=3)
        draw.rounded_rectangle((62, 62, W - 62, 586), radius=20, outline=showcase_ring_rgba, width=1)
        draw.ellipse((W // 2 - 360, 82, W // 2 + 360, 566), fill=showcase_halo_rgba, outline=_hex_rgba(acc_hex, 108), width=2)
        _draw_corner_brackets(draw, (74, 646, W - 74, H - 72), _hex_rgba(acc_hex, 148), arm=20, width=2)
        text_safe_zone = (88, 636, W - 88, H - 64)
        text_x, max_text_w = 104, W - 208
        pill_y = 668
        sig_xy = (W - 104, H - 114)
        ill_box = (92, 68, W - 92, 580)
        hero_cx, hero_cy = W // 2, 326
        ill_scale, sec_scale = 388, 228
        divider_coord = ("y", 616)
        head_serif = False

    # Place diecut stickers strictly inside `ill_box` (zero overlap with text zone or outer frame).
    # Place diecut stickers cleanly inside `ill_box`:
    # - Vertical layouts show ONE crisp centered hero cutout (zero 70-90% corner-peek occlusion).
    # - Wide horizontal panoramic plinths may showcase two cutouts side-by-side with clear horizontal separation.
    ix0, iy0, ix1, iy1 = ill_box
    zone_w = max(80, ix1 - ix0)
    zone_h = max(80, iy1 - iy0)
    sticker_boxes: list[tuple[int, int, int, int]] = []
    if valid_cutouts:
        if is_horizontal and len(valid_cutouts) >= 2:
            half_w = max(160, zone_w // 2 - 24)
            main_st = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], 372), half_w, zone_h)
            sec_raw = _get_sticker(valid_cutouts[1], 290).rotate(
                5 if lm % 2 == 0 else -5,
                expand=True,
                resample=Image.Resampling.BICUBIC,
            )
            sec = _fit_sticker_to_zone(sec_raw, half_w, zone_h)
            mx = max(ix0, min(hero_cx - 24 - main_st.width, hero_cx - 210 - main_st.width // 2))
            my = max(iy0, min(iy1 - main_st.height, hero_cy - main_st.height // 2))
            sx = max(hero_cx + 24, min(ix1 - sec.width, hero_cx + 225 - sec.width // 2))
            sy = max(iy0, min(iy1 - sec.height, hero_cy - sec.height // 2))
            base.alpha_composite(sec, (sx, sy))
            sticker_boxes.append(_visible_sticker_bbox_on_canvas(sec, sx, sy))
            base.alpha_composite(main_st, (mx, my))
            sticker_boxes.append(_visible_sticker_bbox_on_canvas(main_st, mx, my))
        else:
            hero_box = ill_scale if is_horizontal else max(ill_scale, 468)
            main_st = _fit_sticker_to_zone(_get_sticker(valid_cutouts[0], hero_box), zone_w, zone_h)
            mx = max(ix0, min(ix1 - main_st.width, hero_cx - main_st.width // 2))
            my = max(iy0, min(iy1 - main_st.height, hero_cy - main_st.height // 2))
            base.alpha_composite(main_st, (mx, my))
            sticker_boxes.append(_visible_sticker_bbox_on_canvas(main_st, mx, my))

    # Snapshot pre-text canvas background for exact WCAG contrast measurement.
    bg_snapshot = base.convert("RGB")
    draw = ImageDraw.Draw(base, "RGBA")
    sx0, sy0, sx1, sy1 = text_safe_zone

    # 1. Measure & render signature first so horizontal layouts can reserve pill width cleanly.
    f_sig_sz = 24 if is_horizontal else 26
    f_sig = _load_font(f_sig_sz, serif=False, weight="medium")
    sig_w, sig_h, sig_bb = _text_size(draw, sig, f_sig)
    while f_sig_sz > 18 and sig_w > (max_text_w if not is_horizontal else 520):
        f_sig_sz -= 2
        f_sig = _load_font(f_sig_sz, serif=False, weight="medium")
        sig_w, sig_h, sig_bb = _text_size(draw, sig, f_sig)
    sig_fill = _hex_rgba(acc_hex if is_dark else sub_hex, 234)
    if is_horizontal:
        sig_x = sig_xy[0] - sig_w
        sig_y = sig_xy[1]
    else:
        sig_x = sig_xy[0]
        sig_y = sig_xy[1]
    draw.text((sig_x - sig_bb[0], sig_y - sig_bb[1]), sig, font=f_sig, fill=sig_fill)
    sig_box = (sig_x, sig_y, sig_x + sig_w, sig_y + sig_h)

    # 2. Render top pill with guaranteed non-collision against signature & safe zone.
    pill_max_w = (sig_x - 36 - text_x) if (is_horizontal and lm == 3) else max_text_w
    pill_s_short = s_short
    pill_text = f"{pill_s_short} · {ep_badge}"
    pill_sz = 28 if is_horizontal else 29
    f_pill = _load_font(pill_sz, serif=False, weight="bold")
    pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
    pad_x, pad_y = 22, 10
    while (pw_txt + pad_x * 2) > pill_max_w and pill_sz > 20:
        pill_sz -= 2
        f_pill = _load_font(pill_sz, serif=False, weight="bold")
        pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
    if (pw_txt + pad_x * 2) > pill_max_w:
        while pill_s_short and (pw_txt + pad_x * 2) > pill_max_w:
            # Prefer retreating to a natural separator or word boundary instead of mid-word chopping.
            next_short = ""
            for idx in range(len(pill_s_short) - 1, 0, -1):
                if pill_s_short[idx] in _PILL_NATURAL_SEPS:
                    cand = pill_s_short[:idx].rstrip("与、及和的，·— ")
                    if cand and len(cand) < len(pill_s_short):
                        next_short = cand
                        break
            if not next_short:
                for idx in range(len(pill_s_short) - 1, 0, -1):
                    if not _violates_word_or_quote_boundary(pill_s_short, idx):
                        cand = pill_s_short[:idx].rstrip("与、及和的，·— ")
                        if cand and len(cand) < len(pill_s_short):
                            next_short = cand
                            break
            pill_s_short = next_short if next_short else pill_s_short[:-1].rstrip("与、及和的 ")
            pill_text = f"{pill_s_short} · {ep_badge}" if pill_s_short else ep_badge
            pw_txt, ph_txt, pb = _text_size(draw, pill_text, f_pill)
    pw, ph = pw_txt + pad_x * 2, ph_txt + pad_y * 2
    pill_box = (text_x, pill_y, text_x + pw, pill_y + ph)
    draw.rounded_rectangle(pill_box, radius=14, fill=_hex_rgba(pill_bg_hex, 255))
    draw.text((text_x + pad_x - pb[0], pill_y + pad_y - pb[1]), pill_text, font=f_pill, fill=_hex_rgba(pill_fg_hex, 255))

    # 3. Compute exact vertical budget between pill and bottom boundary (signature or plaque edge).
    head_start_y = pill_y + ph + (26 if is_horizontal else 38)
    bottom_limit_y = (sy1 - 14) if lm == 3 else (sig_y - 26)
    avail_h = max(140, bottom_limit_y - head_start_y)

    # 4. Fit headline + accent bar + subtitle inside `(max_text_w, avail_h)` with zero overflow/truncation.
    has_sub = bool(sub_clean and sub_clean != hook_raw)
    max_head_lines = 2 if is_horizontal else (3 if len(hook_raw) > 22 else 2)
    max_sub_lines = 1 if is_horizontal else 2

    best_layout: tuple[Any, list[str], int, Any, list[str], int] | None = None
    head_start_sz = 64 if is_horizontal else 74
    sub_start_sz = 28 if is_horizontal else 31

    for h_sz in range(head_start_sz, 31, -3):
        f_head = _load_font(h_sz, serif=head_serif, weight="bold")
        h_lines, h_ok = _wrap_text_lines_balanced(
            draw,
            hook_raw,
            f_head,
            max_text_w,
            max_lines=max_head_lines,
            prefer_single=(is_horizontal and len(hook_raw) <= 20),
        )
        if not h_ok:
            continue
        h_step = int(h_sz * (1.26 if is_horizontal else 1.32))
        h_total = len(h_lines) * h_step
        accent_gap = (18 if is_horizontal else 48) if has_sub else 0
        if not has_sub:
            if h_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, None, [], 0)
                break
            continue
        eff_max_sub_lines = 2 if (is_horizontal and len(h_lines) == 1) else max_sub_lines
        sub_min_sz = 25 if is_horizontal else 21
        prefer_single_sub = is_horizontal and _display_units(sub_clean) <= 26.0
        for s_sz in range(sub_start_sz, sub_min_sz, -2):
            f_sub = _load_font(s_sz, serif=False, weight="medium")
            s_lines, s_ok = _wrap_text_lines_balanced(
                draw,
                sub_clean,
                f_sub,
                max_text_w,
                max_lines=eff_max_sub_lines,
                prefer_single=prefer_single_sub,
            )
            if not s_ok:
                continue
            s_step = int(s_sz * (1.36 if (is_horizontal and len(s_lines) > 1) else 1.44))
            s_total = len(s_lines) * s_step
            if h_total + accent_gap + s_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, f_sub, s_lines, s_sz)
                break
        if best_layout is not None:
            break

    # If subtitle alone was extraordinarily long, shrink subtitle via natural clause condensing while keeping full headline.
    if best_layout is None:
        for h_sz in range(54 if is_horizontal else 60, 29, -3):
            f_head = _load_font(h_sz, serif=head_serif, weight="bold")
            h_lines, h_ok = _wrap_text_lines_balanced(
                draw,
                hook_raw,
                f_head,
                max_text_w,
                max_lines=max_head_lines if not is_horizontal else 2,
                prefer_single=(is_horizontal and len(hook_raw) <= 20),
            )
            if not h_ok:
                continue
            h_step = int(h_sz * (1.24 if is_horizontal else 1.30))
            h_total = len(h_lines) * h_step
            accent_gap = 18 if is_horizontal else 44
            eff_max_sub_lines = 2 if (is_horizontal and len(h_lines) == 1) else max_sub_lines
            s_sz = 24 if (is_horizontal and eff_max_sub_lines > 1) else (23 if is_horizontal else 25)
            f_sub = _load_font(s_sz, serif=False, weight="medium")
            s_lines = (
                distill_subtitle_semantic_clauses(draw, sub_clean, f_sub, max_text_w, eff_max_sub_lines, avoid_text=hook_raw)
                if has_sub
                else []
            )
            s_step = int(s_sz * (1.34 if (is_horizontal and len(s_lines) > 1) else 1.42))
            s_total = len(s_lines) * s_step
            if h_total + (accent_gap if s_lines else 0) + s_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, f_sub if s_lines else None, s_lines, s_sz if s_lines else 0)
                break

    if best_layout is None:
        raise ValueError(f"cover_text_cannot_fit_zone:lm={lm}:hook={hook_raw!r}:sub={sub_clean!r}")

    f_head, h_lines, h_sz, f_sub, sub_lines, s_sz = best_layout
    h_step = int(h_sz * (1.26 if is_horizontal else 1.32))
    h_total = len(h_lines) * h_step
    if is_horizontal and not sub_lines:
        extra_h = max(0, avail_h - h_total)
        cur_y = head_start_y + int(extra_h * 0.36)
    else:
        cur_y = head_start_y
    head_boxes: list[tuple[int, int, int, int]] = []
    head_sample_bg = _sample_region_median_rgb(
        bg_snapshot,
        (text_x, cur_y, text_x + min(420, max_text_w), min(H - 20, cur_y + h_step)),
    )
    hi_rgb = ensure_wcag_accent_color(
        acc_hex,
        head_sample_bg,
        fallback_fg_hex="#F2D194" if is_dark else "#8B2F1B",
        min_ratio=4.6,
    )
    for ln in h_lines:
        hb = _draw_rich_headline_line(
            draw,
            text_x,
            cur_y,
            ln,
            f_head,
            _hex_rgba(fg_hex, 255),
            (*hi_rgb, 255),
            eff_hi_terms,
            is_dark=is_dark,
            shadow_alpha=128 if is_dark else 0,
            underline_highlight=False,
        )
        head_boxes.append(hb)
        cur_y += h_step

    if sub_lines:
        if not is_horizontal:
            cur_y += 14
            draw.rounded_rectangle((text_x, cur_y, text_x + 116, cur_y + 6), radius=3, fill=_hex_rgba(acc_hex, 238))
            cur_y += 28
        else:
            cur_y += 14
    elif not is_horizontal:
        cur_y += 18
        draw.rounded_rectangle((text_x, cur_y, text_x + 116, cur_y + 6), radius=3, fill=_hex_rgba(acc_hex, 238))
    elif cur_y + 18 <= bottom_limit_y:
        draw.rounded_rectangle((text_x, cur_y + 10, text_x + 96, cur_y + 15), radius=2, fill=_hex_rgba(acc_hex, 238))

    sub_boxes: list[tuple[int, int, int, int]] = []
    if sub_lines and f_sub is not None:
        s_step = int(s_sz * 1.44)
        for sln in sub_lines:
            sw, sh, sb = _text_size(draw, sln, f_sub)
            draw.text((text_x - sb[0], cur_y - sb[1]), sln, font=f_sub, fill=_hex_rgba(sub_hex, 248))
            sub_boxes.append((text_x, cur_y, text_x + sw, cur_y + sh))
            cur_y += s_step

    layout_qa = _verify_layout_bounds(
        text_safe_zone=text_safe_zone,
        pill_box=pill_box,
        head_boxes=head_boxes,
        sub_boxes=sub_boxes,
        sig_box=sig_box,
        sticker_boxes=sticker_boxes,
        divider_coord=divider_coord,
        rendered_lines=[pill_text, *h_lines, *sub_lines],
        is_horizontal=is_horizontal,
        bg_snapshot=bg_snapshot,
        text_fg_colors={
            "pill_fg": _hex_rgb(pill_fg_hex),
            "pill_bg": _hex_rgb(pill_bg_hex),
            "head_fg": _hex_rgb(fg_hex),
            "sub_fg": _hex_rgb(sub_hex),
            "sig_fg": _hex_rgb(acc_hex if is_dark else sub_hex),
        },
        head_font_size=h_sz,
        fg_bg_luma_delta=fg_bg_luma_delta,
        enforce_wcag=True,
    )
    if not layout_qa["ok"]:
        raise ValueError(f"cover_layout_qa_failed:lm={lm}:{layout_qa['issues']}")

    return base, h_lines, sub_lines, pill_text, layout_qa


FORBIDDEN_COVER_CRAFT_JARGON_RE = re.compile(
    r"(?:2\.5\s*[dD]|立体剪纸(?:评书|脱口秀|茶楼讲古|科普|健康)?(?:剧场)?|剪纸(?:评书|科普)?剧场|手工剪纸|纸偶剧场|paper_theatre|papercut_theatre|重制版|净音重制)",
    re.IGNORECASE,
)


def sanitize_viewer_cover_text(raw_text: str) -> str:
    """Strip internal AutoCast production/craft jargon and orphan leading punctuation from viewer-facing cover text."""
    s = str(raw_text or "").strip()
    if not s:
        return ""
    s = FORBIDDEN_COVER_CRAFT_JARGON_RE.sub("", s)
    s = re.sub(r"\s*[·｜|—\-:：]+\s*[·｜|—\-:：]+", " · ", s)
    s = re.sub(r"^[。.,，、·｜|—\-:：;；!！?？\s]+", "", s)
    s = re.sub(r"[·｜|—\-:：\s]+$", "", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def audit_cover_craft_jargon(*texts: str) -> list[str]:
    """Return any internal craft jargon hits remaining in viewer-facing cover text fields."""
    hits: list[str] = []
    for t in texts:
        for m in FORBIDDEN_COVER_CRAFT_JARGON_RE.finditer(str(t or "")):
            tok = m.group(0)
            if tok not in hits:
                hits.append(tok)
    return hits


def _load_ctr_priors_obj(ctr_priors: dict[str, Any] | Path | str | None) -> dict[str, Any] | None:
    if isinstance(ctr_priors, dict):
        return ctr_priors
    if isinstance(ctr_priors, (str, Path)):
        p = Path(ctr_priors)
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                return doc if isinstance(doc, dict) else None
            except Exception:
                return None
    return None


def _style_balance_score(
    lm: int,
    pi: int,
    recent_style_history: list[dict[str, Any]] | None,
) -> float:
    if not recent_style_history:
        return 1.0
    fam = TEMPLATE_FAMILY_BY_LAYOUT.get(lm, "museum_framed")
    lm_hits = sum(1 for r in recent_style_history if r.get("layout_mode") == lm or r.get("layout_recipe") in (f"v6_museum_lm{lm}", f"v6_2_{fam}_lm{lm}"))
    fam_hits = sum(1 for r in recent_style_history if r.get("template_family") == fam)
    pal_hits = sum(1 for r in recent_style_history if r.get("palette_index") == pi or r.get("palette_id") == pi)
    n = max(1, len(recent_style_history))
    penalty = (0.45 * (lm_hits / n)) + (0.35 * (fam_hits / n)) + (0.20 * (pal_hits / n))
    return max(0.0, 1.0 - min(1.0, penalty * 1.8))


_PEER_HASH_CACHE: dict[tuple[str, int, int], tuple[int, list[float]]] = {}


def _render_cover_thumbnail_proxy(
    *,
    layout_mode: int,
    palette: tuple[str, str, str, str, str, str, str, bool],
    valid_cutouts: list[Path],
    thumb_cache: dict[tuple[str, int], Any],
    video_frame_path: Path | None = None,
    size: tuple[int, int] = (360, 270),
) -> Any:
    """Fast 1/4-scale (`360x270`, -94% pixels) layout+palette+cutout proxy for MMR dedup scoring."""
    tw, th = size
    bg_hex, card_hex, acc_hex, fg_hex, _sub_hex, pill_bg_hex, _pill_fg_hex, _is_dark = palette
    img = Image.new("RGBA", (tw, th), _hex_rgba(bg_hex))
    dr = ImageDraw.Draw(img, "RGBA")
    lm = int(layout_mode) % 9 if int(layout_mode) >= 6 else int(layout_mode) % 6
    if lm == 6 and video_frame_path is not None and video_frame_path.is_file():
        try:
            vf = Image.open(video_frame_path).convert("RGBA").resize((tw, th), Image.Resampling.BILINEAR)
            img = vf
            dr = ImageDraw.Draw(img, "RGBA")
            dr.rectangle((0, int(th * 0.56), tw, th), fill=(10, 14, 18, 190))
        except Exception:
            pass
    elif lm == 7:
        dr.rectangle((0, 0, tw // 2, th), fill=_hex_rgba(bg_hex))
        dr.rectangle((tw // 2, 0, tw, th), fill=_hex_rgba(acc_hex))
        dr.rectangle((tw // 2 - 2, 0, tw // 2 + 2, th), fill=_hex_rgba(card_hex))
    elif lm == 8:
        dr.rectangle((0, 0, tw, int(th * 0.22)), fill=_hex_rgba(acc_hex))
        dr.rectangle((18, int(th * 0.28), int(tw * 0.58), int(th * 0.78)), fill=_hex_rgba(fg_hex, 210))
    else:
        dr.rounded_rectangle((14, 14, tw - 14, th - 14), radius=10, fill=_hex_rgba(card_hex))
        if lm in (0, 2, 4):
            dr.rectangle((22, 22, int(tw * 0.56), int(th * 0.44)), fill=_hex_rgba(fg_hex, 220))
            dr.rectangle((22, int(th * 0.74), int(tw * 0.46), int(th * 0.86)), fill=_hex_rgba(pill_bg_hex))
        else:
            dr.rectangle((int(tw * 0.44), 22, tw - 22, int(th * 0.44)), fill=_hex_rgba(fg_hex, 220))
            dr.rectangle((int(tw * 0.54), int(th * 0.74), tw - 22, int(th * 0.86)), fill=_hex_rgba(acc_hex))
    if valid_cutouts:
        cp = valid_cutouts[0]
        ckey = (str(cp), th)
        st = thumb_cache.get(ckey)
        if st is None:
            try:
                raw = Image.open(cp).convert("RGBA")
                box = int(th * 0.62)
                raw.thumbnail((box, box), Image.Resampling.BILINEAR)
                st = raw
                thumb_cache[ckey] = st
            except Exception:
                st = False
                thumb_cache[ckey] = st
        if st is not False:
            px = int(tw * 0.60) if lm in (0, 2, 4, 8) else int(tw * 0.08)
            py = int(th * 0.24)
            img.alpha_composite(st, (max(0, min(tw - st.width, px)), max(0, min(th - st.height, py))))
    return img


def compose_episode_cover(
    *,
    series_id: str,
    episode_id: str = "",
    series_title: str = "",
    ep_num: int = 1,
    xhs_title: str = "",
    full_title: str = "",
    subtitle_text: str = "",
    out_jpg: Path | str,
    domain_pack: str | Path | dict[str, Any] | None = None,
    account_signature: str | None = None,
    cutout_paths: list[Path | str] | None = None,
    avoid_cover_paths: list[Path | str] | None = None,
    priority_avoid_cover_paths: list[Path | str] | None = None,
    layout_override: int | None = None,
    palette_override: int | None = None,
    min_dhash_dist: int = 16,
    max_cos_sim: float = 0.90,
    allow_missing_cutouts: bool = False,
    allow_slug_series_title: bool = False,
    allow_ep_num_mismatch: bool = False,
    template_family: str = "museum_framed",
    video_frame_path: Path | str | None = None,
    cover_hook: str | None = None,
    mobile_hook_mode: bool = False,
    highlight_terms: list[str] | None = None,
    ctr_priors: dict[str, Any] | Path | str | None = None,
    bandit_weight: float = 0.20,
    enable_perceptual_embed: bool = True,
    max_embed_sim: float = 0.90,
    recent_style_history: list[dict[str, Any]] | None = None,
    semantic_match_score: float | None = None,
    enable_vlm_critic: bool = False,
) -> dict[str, Any]:
    """Render native `1440x1080` (`4:3`) v6.2 editorial cover with WCAG gate, heterogeneous layouts & Top-K MMR dedup."""
    if Image is None or ImageDraw is None:
        raise RuntimeError("Pillow is required for compose_episode_cover")

    out_p = Path(out_jpg)
    pack = _dp.load_domain_pack(domain_pack)
    cover_theme = pack.get("cover_theme") or {}
    is_clinical = str(cover_theme.get("palette_family") or "editorial") == "clinical"
    is_en = "_en_" in series_id or series_id.endswith("_en_s01") or episode_id.endswith("_en") or "英文" in series_title
    palette_bank = CLINICAL_PALETTES if is_clinical else EDITORIAL_PALETTES
    priors_obj = _load_ctr_priors_obj(ctr_priors)
    vframe_p = Path(video_frame_path) if video_frame_path and Path(video_frame_path).is_file() else None

    s_hash = int(hashlib.md5(f"{pack.get('id')}:{series_id}:{episode_id}".encode("utf-8")).hexdigest()[:6], 16)
    base_pal_idx = palette_override % len(palette_bank) if palette_override is not None else (s_hash + ep_num * 3) % len(palette_bank)
    tfam = str(template_family or "museum_framed").strip().lower()
    if layout_override is not None:
        base_layout = int(layout_override) % 9 if int(layout_override) >= 6 else int(layout_override) % 6
    elif tfam == "cinema_fullbleed":
        base_layout = 6
    elif tfam == "duel_split":
        base_layout = 7
    elif tfam == "editorial_bold":
        base_layout = 8
    else:
        base_layout = (s_hash + ep_num) % 6

    raw_sig = account_signature or (
        str(cover_theme.get("bilingual_signature") or cover_theme.get("default_signature") or "OPL AutoCast")
        if is_en
        else str(cover_theme.get("default_signature") or "通识人文博物志")
    )
    sig = sanitize_viewer_cover_text(raw_sig) or ("Clinical & Humanities Archive" if is_en else "人文科普档案")
    raw_series_title = sanitize_viewer_cover_text(series_title) or str(series_id).strip()
    s_short = clean_series_short(raw_series_title) or "精选特集"
    has_cjk_context = bool(_CJK_CHAR_RE.search(f"{xhs_title} {full_title} {subtitle_text} {sig}"))
    if not allow_slug_series_title and has_cjk_context and (
        _SNAKE_SLUG_RE.fullmatch(s_short) or (s_short == series_id and "_" in s_short)
    ):
        raise ValueError(f"cover_raw_series_slug_rejected:{s_short}")

    if not allow_ep_num_mismatch and episode_id:
        m_ep = _EP_PREFIX_RE.match(episode_id.strip())
        if m_ep is not None:
            parsed_ep = int(m_ep.group(1))
            if parsed_ep >= 1 and int(ep_num) != parsed_ep:
                raise ValueError(f"cover_ep_num_mismatch:episode_id={episode_id}:ep_num={ep_num}:expected={parsed_ep}")

    from .cutout_selector import inspect_cutout_alpha_and_border as _inspect_cutout_border

    raw_cutouts = [Path(p) for p in (cutout_paths or []) if Path(p).is_file()]
    valid_cutouts: list[Path] = []
    rejected_cutout_reasons: list[str] = []
    for cp_cand in raw_cutouts:
        b_qa = _inspect_cutout_border(cp_cand)
        if b_qa.get("ok", False):
            valid_cutouts.append(cp_cand)
        else:
            rejected_cutout_reasons.append(f"{cp_cand.name}:{b_qa.get('reason')}")
    if raw_cutouts and not valid_cutouts and not allow_missing_cutouts and not (tfam == "cinema_fullbleed" and vframe_p is not None):
        raise ValueError(f"cover_ineligible_cutout_border:series={series_id}:episode={episode_id}:{rejected_cutout_reasons}")
    if not valid_cutouts and not allow_missing_cutouts and not (tfam == "cinema_fullbleed" and vframe_p is not None):
        raise ValueError(f"cover_missing_cutouts:series={series_id}:episode={episode_id}")

    ep_badge = f"EN 第 {ep_num:02d} 集" if is_en else f"第 {ep_num:02d} 集"
    eff_xhs_in = sanitize_viewer_cover_text(cover_hook) if cover_hook else sanitize_viewer_cover_text(xhs_title)
    hook_raw, sub_clean = _prepare_headline_and_subtitle(
        xhs_title=eff_xhs_in,
        full_title=sanitize_viewer_cover_text(full_title),
        subtitle_text=sanitize_viewer_cover_text(subtitle_text),
        episode_id=episode_id,
    )
    if (mobile_hook_mode or bool(cover_hook)) and layout_override is None:
        hook_raw, sub_clean = distill_mobile_cover_hook(hook_raw, sub_clean, max_units=15.0)
    jargon_hits = audit_cover_craft_jargon(sig, s_short, hook_raw, sub_clean)
    if jargon_hits:
        raise ValueError(f"Viewer cover zero-craft-jargon gate failed ({series_id}/{episode_id}): {jargon_hits}")

    out_resolved: Path | None = None
    try:
        if out_p.exists():
            out_resolved = out_p.resolve()
    except OSError:
        out_resolved = None

    def _load_peer_hashes(paths: list[Path | str] | None, seen_paths: set[Path]) -> list[tuple[str, int, list[float]]]:
        loaded: list[tuple[str, int, list[float]]] = []
        if not paths:
            return loaded
        for pp_raw in paths:
            pp = Path(pp_raw)
            try:
                if not pp.is_file():
                    continue
                pp_res = pp.resolve()
                if (out_resolved is not None and pp_res == out_resolved) or pp_res in seen_paths:
                    continue
                seen_paths.add(pp_res)
                st_sig = pp_res.stat()
                ckey = (str(pp_res), int(st_sig.st_mtime_ns), int(st_sig.st_size))
                cached = _PEER_HASH_CACHE.get(ckey)
                if cached is None:
                    cached = (compute_cover_dhash(pp), compute_cover_rgb_vec(pp))
                    if len(_PEER_HASH_CACHE) > 2048:
                        _PEER_HASH_CACHE.clear()
                    _PEER_HASH_CACHE[ckey] = cached
                loaded.append((str(pp), cached[0], cached[1]))
            except OSError:
                continue
        return loaded

    seen_peer_paths: set[Path] = set()
    priority_hashes = _load_peer_hashes(priority_avoid_cover_paths, seen_peer_paths)
    secondary_hashes = _load_peer_hashes(avoid_cover_paths, seen_peer_paths)
    peer_hashes = priority_hashes + secondary_hashes

    # Build candidate pool based on template_family.
    candidates: list[tuple[int, int]] = []
    if layout_override is not None and palette_override is not None:
        candidates.append((base_layout, base_pal_idx))
    elif layout_override is not None:
        for p_off in range(len(palette_bank)):
            candidates.append((base_layout, (base_pal_idx + p_off) % len(palette_bank)))
    elif tfam in ("cinema_fullbleed", "duel_split", "editorial_bold"):
        for p_off in range(len(palette_bank)):
            candidates.append((base_layout, (base_pal_idx + p_off) % len(palette_bank)))
    elif tfam == "auto":
        # Heterogeneous candidate mix (excludes lm=6 cinema_fullbleed because AutoCast video frames contain baked stage text).
        is_contrast = bool(_CONTRAST_TOPIC_RE.search(f"{hook_raw} {full_title}"))
        fam_order: list[int] = []
        if is_contrast:
            fam_order.append(7)
        fam_order.append(8)
        for lm_extra in (7, 8, 2, 4, 0, 1, 3, 5):
            if lm_extra not in fam_order:
                fam_order.append(lm_extra)
        # Rotate slightly by ep_num so consecutive non-contrast episodes also alternate families naturally.
        if not is_contrast and len(fam_order) >= 3:
            rot = (s_hash + ep_num) % 4
            lead = [7, 8, 2, 4]
            lead_rot = lead[rot:] + lead[:rot]
            fam_order = lead_rot + [x for x in fam_order if x not in lead_rot]
        seen_pairs: set[tuple[int, int]] = set()
        for round_i in range(len(palette_bank)):
            for idx_f, lm in enumerate(fam_order):
                pi = (base_pal_idx + idx_f * 3 + round_i) % len(palette_bank)
                if (lm, pi) not in seen_pairs:
                    seen_pairs.add((lm, pi))
                    candidates.append((lm, pi))
    elif peer_hashes:
        seen_pairs = set()
        for round_i in range(len(palette_bank)):
            for l_off in range(6):
                lm = (base_layout + l_off) % 6
                pi = (base_pal_idx + l_off * 3 + round_i) % len(palette_bank)
                if (lm, pi) not in seen_pairs:
                    seen_pairs.add((lm, pi))
                    candidates.append((lm, pi))
    else:
        candidates.append((base_layout, base_pal_idx))

    sticker_cache: dict[tuple[str, int], Any] = {}
    hook_units = _display_units(hook_raw)

    def _measure_group(dh: int, vec: list[float], group: list[tuple[str, int, list[float]]]) -> tuple[int, float, str]:
        g_min_d = 64
        g_max_c = 0.0
        g_closest = ""
        for p_str, p_dh, p_vec in group:
            d = dhash_hamming(dh, p_dh)
            c = cosine_similarity(vec, p_vec)
            if d < g_min_d:
                g_min_d = d
                g_closest = p_str
            if c > g_max_c:
                g_max_c = c
        return g_min_d, g_max_c, g_closest

    # Fast 1/4-scale (360x270, -94% pixels) Top-K MMR candidate evaluation:
    # avoids rasterizing up to 16 full 1440x1080 canvases when only Top-1 is emitted.
    eval_budget = 1 if len(candidates) == 1 else (16 if peer_hashes else min(6, len(candidates)))
    target_passing = 6 if peer_hashes else 1
    rendered_cands: list[dict[str, Any]] = []
    passing_count = 0
    thumb_cache: dict[tuple[str, int], Any] = {}
    use_thumb_proxy = len(candidates) > 1

    last_cand_err: str = ""
    for idx_c, (lm, pi) in enumerate(candidates):
        if idx_c >= eval_budget and (passing_count >= 1 or idx_c >= len(candidates)):
            break
        if use_thumb_proxy:
            base = _render_cover_thumbnail_proxy(
                layout_mode=lm,
                palette=palette_bank[pi],
                valid_cutouts=valid_cutouts,
                thumb_cache=thumb_cache,
                video_frame_path=vframe_p,
            )
            h_lines, sub_lines, pill_text, layout_qa = [], [], "", {"ok": True, "proxy": True}
        else:
            try:
                base, h_lines, sub_lines, pill_text, layout_qa = _render_cover_canvas(
                    layout_mode=lm,
                    palette=palette_bank[pi],
                    sig=sig,
                    s_short=s_short,
                    ep_badge=ep_badge,
                    hook_raw=hook_raw,
                    sub_clean=sub_clean,
                    valid_cutouts=valid_cutouts,
                    sticker_cache=sticker_cache,
                    video_frame_path=vframe_p,
                    highlight_terms=highlight_terms,
                    paper_grain=True,
                )
            except ValueError as exc:
                last_cand_err = str(exc)
                if len(candidates) == 1:
                    raise
                continue

        if not peer_hashes:
            rendered_cands.append({
                "base": base,
                "h_lines": h_lines,
                "sub_lines": sub_lines,
                "pill_text": pill_text,
                "lm": lm,
                "pi": pi,
                "layout_qa": layout_qa,
                "all_min_d": 64,
                "all_max_c": 0.0,
                "closest": "",
                "pri_min_d": 64,
                "pri_max_c": 0.0,
                "pri_ok": True,
                "pri_cos_ok": 1,
                "pri_dh_ok": 1,
                "all_passed": 1,
                "max_emb_sim": 0.0,
                "pri_max_emb_sim": 0.0,
            })
            if tfam != "auto" or priors_obj is None:
                break
            passing_count += 1
            if passing_count >= 4:
                break
            continue

        dh = compute_cover_dhash(base)
        vec = compute_cover_rgb_vec(base)
        if priority_hashes:
            pri_min_d, pri_max_c, _pri_closest = _measure_group(dh, vec, priority_hashes)
            pri_cos_ok = 1 if pri_max_c < max_cos_sim else 0
            pri_dh_ok = 1 if pri_min_d >= min_dhash_dist else 0
            pri_passed = 1 if (pri_dh_ok and pri_cos_ok) else 0
        else:
            pri_min_d, pri_max_c = 64, 0.0
            pri_cos_ok, pri_dh_ok, pri_passed = 1, 1, 1

        all_min_d, all_max_c, closest = _measure_group(dh, vec, peer_hashes)
        all_passed = 1 if (all_min_d >= min_dhash_dist and all_max_c < max_cos_sim) else 0
        rendered_cands.append({
            "base": base,
            "h_lines": h_lines,
            "sub_lines": sub_lines,
            "pill_text": pill_text,
            "lm": lm,
            "pi": pi,
            "layout_qa": layout_qa,
            "all_min_d": all_min_d,
            "all_max_c": all_max_c,
            "closest": closest,
            "pri_min_d": pri_min_d,
            "pri_max_c": pri_max_c,
            "pri_ok": bool(pri_passed),
            "pri_cos_ok": pri_cos_ok,
            "pri_dh_ok": pri_dh_ok,
            "all_passed": all_passed,
            "max_emb_sim": 0.0,
            "pri_max_emb_sim": 0.0,
        })
        if all_passed:
            passing_count += 1
            if passing_count >= target_passing:
                break

    if not rendered_cands:
        raise RuntimeError(f"cover_no_valid_candidate:{series_id}:{episode_id}:{last_cand_err}")

    # P2-1: Single-batch Apple Vision 768-d (or HOG-LAB-256 fallback) embedding over pool + peers.
    embed_backend = "disabled"
    if enable_perceptual_embed and peer_hashes and len(rendered_cands) >= 1:
        try:
            from . import perceptual_embed as cpe  # noqa: E402

            # Shortlist top 8 by fast dHash+RGB to keep embedding call tiny (~1s total).
            rendered_cands.sort(
                key=lambda c: (c["all_passed"], int(c["pri_ok"]), c["pri_cos_ok"], c["pri_dh_ok"], c["pri_min_d"], -c["pri_max_c"], c["all_min_d"], -c["all_max_c"]),
                reverse=True,
            )
            shortlist = rendered_cands[:8]
            peer_paths = [p_str for p_str, _d, _v in peer_hashes]
            pri_count = len(priority_hashes)
            batch_items: list[Any] = [c["base"] for c in shortlist] + peer_paths
            embed_backend, all_vecs = cpe.embed_images(batch_items, backend="auto")
            cand_vecs = all_vecs[: len(shortlist)]
            peer_vecs = all_vecs[len(shortlist) :]
            for c, cv in zip(shortlist, cand_vecs):
                if not cv:
                    continue
                mx_all = 0.0
                mx_pri = 0.0
                for j, pv in enumerate(peer_vecs):
                    if not pv:
                        continue
                    sim = cpe.embed_cosine_sim(cv, pv)
                    if sim > mx_all:
                        mx_all = sim
                    if j < pri_count and sim > mx_pri:
                        mx_pri = sim
                c["max_emb_sim"] = mx_all
                c["pri_max_emb_sim"] = mx_pri
            rendered_cands = shortlist
        except Exception as exc:
            embed_backend = f"unavailable:{type(exc).__name__}"

    # Final Top-K MMR composite scoring (diversity + foreground pop + style balance + CTR Bandit prior).
    best_item: dict[str, Any] | None = None
    best_key: tuple[float, ...] | None = None
    for c in rendered_cands:
        lm_c = int(c["lm"])
        pi_c = int(c["pi"])
        fam_c = TEMPLATE_FAMILY_BY_LAYOUT.get(lm_c, "museum_framed")
        is_dark_c = bool(palette_bank[pi_c][7]) if lm_c not in (6, 7) else True
        d_eff = min(int(c["pri_min_d"]), int(c["all_min_d"])) if peer_hashes else 64
        c_eff = max(float(c["pri_max_c"]), float(c["all_max_c"])) if peer_hashes else 0.0
        e_eff = max(float(c["pri_max_emb_sim"]), float(c["max_emb_sim"])) if peer_hashes else 0.0
        fg_delta = c["layout_qa"].get("fg_bg_luma_delta")
        fg_norm = min(1.0, float(fg_delta) / 0.45) if fg_delta is not None else 0.65
        bal_norm = _style_balance_score(lm_c, pi_c, recent_style_history)
        bandit_bonus = score_candidate_with_priors(
            priors_obj,
            template_family=fam_c,
            layout_mode=lm_c,
            is_dark=is_dark_c,
            palette_index=pi_c,
            headline_units=hook_units,
        )
        emb_ok = 1 if (not peer_hashes or e_eff < max_embed_sim or c["max_emb_sim"] == 0.0) else 0
        mmr_score = (
            0.30 * min(1.0, d_eff / 32.0)
            + 0.20 * max(0.0, 1.0 - c_eff)
            + 0.20 * max(0.0, 1.0 - e_eff)
            + 0.15 * fg_norm
            + 0.15 * bal_norm
            + float(bandit_weight) * bandit_bonus
        )
        c["mmr_score"] = round(mmr_score, 4)
        c["bandit_bonus"] = round(bandit_bonus, 4)
        c["template_family"] = fam_c
        key = (
            float(c["all_passed"]),
            float(int(c["pri_ok"])),
            float(emb_ok),
            float(c["pri_cos_ok"]),
            float(c["pri_dh_ok"]),
            mmr_score,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_item = c

    assert best_item is not None
    layout_mode = int(best_item["lm"])
    pal_idx = int(best_item["pi"])
    if best_item["layout_qa"].get("proxy"):
        # Render the winning candidate at full 1440x1080 with complete layout QA and exact dedup check;
        # continue down ranked candidates if a proxy winner collides at full resolution.
        ranked_final = [best_item] + [c for c in rendered_cands if c is not best_item]
        seen_pairs_final: set[tuple[int, int]] = {(int(c["lm"]), int(c["pi"])) for c in ranked_final}
        extended_queue: list[dict[str, Any]] = list(ranked_final)
        for cand_lm, cand_pi in candidates:
            if (cand_lm, cand_pi) not in seen_pairs_final:
                seen_pairs_final.add((cand_lm, cand_pi))
                extended_queue.append({
                    "lm": cand_lm, "pi": cand_pi, "all_min_d": 64, "all_max_c": 0.0,
                    "closest": "", "pri_min_d": 64, "pri_max_c": 0.0, "pri_ok": True,
                    "max_emb_sim": 0.0, "pri_max_emb_sim": 0.0,
                    "mmr_score": 0.0, "bandit_bonus": 0.0,
                    "template_family": TEMPLATE_FAMILY_BY_LAYOUT.get(cand_lm, "museum_framed"),
                })
        rendered_full = None
        fallback_full = None
        for cand in extended_queue:
            try:
                f_base, f_h, f_sub, f_pill, f_qa = _render_cover_canvas(
                    layout_mode=int(cand["lm"]),
                    palette=palette_bank[int(cand["pi"])],
                    sig=sig,
                    s_short=s_short,
                    ep_badge=ep_badge,
                    hook_raw=hook_raw,
                    sub_clean=sub_clean,
                    valid_cutouts=valid_cutouts,
                    sticker_cache=sticker_cache,
                    video_frame_path=vframe_p,
                    highlight_terms=highlight_terms,
                    paper_grain=True,
                )
            except ValueError as exc:
                last_cand_err = str(exc)
                continue
            if peer_hashes:
                f_dh = compute_cover_dhash(f_base)
                f_vec = compute_cover_rgb_vec(f_base)
                f_min_d, f_max_c, f_closest = _measure_group(f_dh, f_vec, peer_hashes)
                cand["all_min_d"], cand["all_max_c"], cand["closest"] = f_min_d, f_max_c, f_closest
                all_ok = bool(f_min_d >= min_dhash_dist and f_max_c < max_cos_sim)
                if priority_hashes:
                    pm_d, pm_c, _ = _measure_group(f_dh, f_vec, priority_hashes)
                    cand["pri_min_d"], cand["pri_max_c"] = pm_d, pm_c
                    cand["pri_ok"] = bool(pm_d >= min_dhash_dist and pm_c < max_cos_sim)
                else:
                    cand["pri_ok"] = True
                score_key = (int(all_ok), int(cand["pri_ok"]), f_min_d, -f_max_c)
                if fallback_full is None or score_key > fallback_full[0]:
                    fallback_full = (score_key, cand, (f_base, f_h, f_sub, f_pill, f_qa))
                if not (all_ok and cand["pri_ok"]):
                    continue
            best_item = cand
            layout_mode = int(cand["lm"])
            pal_idx = int(cand["pi"])
            rendered_full = (f_base, f_h, f_sub, f_pill, f_qa)
            break
        if rendered_full is None and fallback_full is not None:
            best_item = fallback_full[1]
            layout_mode = int(best_item["lm"])
            pal_idx = int(best_item["pi"])
            rendered_full = fallback_full[2]
        if rendered_full is None:
            raise RuntimeError(f"cover_no_valid_full_candidate:{series_id}:{episode_id}:{last_cand_err}")
        base, h_lines, sub_lines, pill_text, layout_qa = rendered_full
    else:
        base = best_item["base"]
        h_lines = best_item["h_lines"]
        sub_lines = best_item["sub_lines"]
        pill_text = best_item["pill_text"]
        layout_qa = best_item["layout_qa"]
    min_d = int(best_item["all_min_d"])
    max_c = float(best_item["all_max_c"])
    closest = str(best_item["closest"])
    pri_min_d = int(best_item["pri_min_d"])
    pri_max_c = float(best_item["pri_max_c"])
    pri_ok = bool(best_item["pri_ok"])
    max_emb_sim_v = float(best_item["max_emb_sim"])
    pri_max_emb_sim_v = float(best_item["pri_max_emb_sim"])
    win_family = str(best_item["template_family"])
    W, H = COVER_WIDTH, COVER_HEIGHT

    # P1: Run Tier A 360px Mobile Thumbnail Critic (+ optional Tier B VLM Critic).
    cover_critic: dict[str, Any] = {}
    try:
        from . import visual_critic as cvc  # noqa: E402

        cover_critic = cvc.evaluate_cover_mobile_critic(
            base,
            layout_qa=layout_qa,
            head_font_size=int(layout_qa.get("head_font_size") or 64),
            fg_bg_luma_delta=layout_qa.get("fg_bg_luma_delta"),
            wcag_min_ratio=layout_qa.get("wcag_min_ratio"),
            semantic_match_score=semantic_match_score,
            target_width=360,
        )
        if enable_vlm_critic:
            cover_critic["vlm"] = cvc.evaluate_cover_with_vlm(
                base,
                title=" ".join(h_lines),
                subtitle=" ".join(sub_lines),
                series_title=s_short,
                target_width=360,
            )
    except Exception as exc:
        cover_critic = {"ok": True, "skipped": f"critic_unavailable:{type(exc).__name__}"}

    out_p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    base.convert("RGB").save(buf, format="JPEG", quality=93, optimize=True)
    jpg_bytes = buf.getvalue()

    for _att in range(6):
        tmp = out_p.with_name(f".{out_p.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        try:
            with tmp.open("wb") as fh:
                fh.write(jpg_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, out_p)
            break
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            if _att < 5 and exc.errno in (errno.EBUSY, errno.EACCES, errno.EAGAIN):
                time.sleep(0.2 * (_att + 1))
                continue
            raise

    sha = hashlib.sha256(jpg_bytes).hexdigest()
    cutout_ids = [
        p.parent.parent.parent.name
        if p.name.startswith("payload.") and p.parent.name == "files" and p.parent.parent.parent.name
        else p.stem
        for p in valid_cutouts[:2]
    ]
    return {
        "domain_pack_id": pack.get("id"),
        "cover_edition": COVER_EDITION,
        "cover_engine_version": COVER_ENGINE_VERSION,
        "cover_template_family": win_family,
        "cover_dimensions": [W, H],
        "palette_index": pal_idx,
        "layout_mode": layout_mode,
        "pill_text": pill_text,
        "headline": h_lines,
        "subtitle": sub_lines,
        "cutout_count": len(valid_cutouts),
        "cutout_ids": cutout_ids,
        "used_video_frame": bool(win_family == "cinema_fullbleed" and vframe_p is not None),
        "layout_qa": layout_qa,
        "cover_critic": cover_critic,
        "cover_bandit_bonus": best_item["bandit_bonus"],
        "mmr_score": best_item["mmr_score"],
        "candidates_evaluated": len(rendered_cands),
        "cover_sha256": sha,
        "size_bytes": len(jpg_bytes),
        "visual_dedup": {
            "ok": bool(not peer_hashes or (min_d >= min_dhash_dist and max_c < max_cos_sim)),
            "peer_count": len(peer_hashes),
            "min_dhash_dist": min_d,
            "max_cos_sim": round(max_c, 4),
            "closest_peer": closest,
            "priority_peer_count": len(priority_hashes),
            "priority_min_dhash_dist": pri_min_d,
            "priority_max_cos_sim": round(pri_max_c, 4),
            "priority_ok": bool(pri_ok),
            "embed_backend": embed_backend,
            "max_embed_sim": round(max_emb_sim_v, 4),
            "priority_max_embed_sim": round(pri_max_emb_sim_v, 4),
        },
    }


def stamp_locked_cover_into_bundle_doc(
    bdoc: dict[str, Any],
    cover_jpg: Path | str,
    cover_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cryptographically bind `封面.jpg` SHA-256 and `[1440, 1080]` 4:3 dimensions into `bundle.json`."""
    cp = Path(cover_jpg)
    raw_bytes = cp.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if cover_res and cover_res.get("cover_sha256") and str(cover_res["cover_sha256"]) != actual_sha:
        raise RuntimeError(f"Cover readback SHA mismatch on {cp}: {actual_sha} != {cover_res['cover_sha256']}")
    dims = read_image_dimensions_fast(cp)
    if dims != REQUIRED_COVER_DIMENSIONS:
        raise RuntimeError(f"Cover dimensions {dims} != {REQUIRED_COVER_DIMENSIONS} on {cp}")

    now_s = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    files_obj = bdoc.setdefault("files", {})
    cov_meta = files_obj.setdefault("封面.jpg", {})
    cov_meta["sha256"] = actual_sha
    cov_meta["size_bytes"] = len(raw_bytes)
    bdoc["cover_edition"] = COVER_EDITION
    bdoc["cover_engine_version"] = COVER_ENGINE_VERSION
    bdoc["cover_poster_sha256"] = actual_sha
    bdoc["cover_dimensions"] = [COVER_WIDTH, COVER_HEIGHT]
    bdoc["cover_updated_at"] = now_s
    if isinstance(cover_res, dict):
        if "layout_mode" in cover_res:
            lm_v = int(cover_res["layout_mode"])
            fam_v = str(cover_res.get("cover_template_family") or TEMPLATE_FAMILY_BY_LAYOUT.get(lm_v, "museum_framed"))
            bdoc["cover_layout_recipe"] = f"v6_museum_lm{lm_v}" if lm_v < 6 else f"v6_2_{fam_v}_lm{lm_v}"
            bdoc["cover_template_family"] = fam_v
        if "palette_index" in cover_res:
            bdoc["cover_palette_id"] = int(cover_res["palette_index"])
        if "cutout_ids" in cover_res:
            bdoc["cover_cutout_ids"] = [str(x) for x in (cover_res.get("cutout_ids") or []) if str(x).strip()]
        if isinstance(cover_res.get("layout_qa"), dict):
            lq = cover_res["layout_qa"]
            c_ids = [str(x) for x in (cover_res.get("cutout_ids") or []) if str(x).strip()]
            if "cover_cutout_ids" not in bdoc:
                bdoc["cover_cutout_ids"] = list(c_ids)
            bdoc["cover_layout_qa"] = {
                "ok": bool(lq.get("ok")),
                "cutout_count": int(cover_res.get("cutout_count") or 0),
                "cutout_ids": c_ids,
            }
            if lq.get("wcag_min_ratio") is not None:
                bdoc["cover_wcag_min_ratio"] = float(lq["wcag_min_ratio"])
            if lq.get("fg_bg_luma_delta") is not None:
                bdoc["cover_fg_bg_luma_delta"] = float(lq["fg_bg_luma_delta"])
        if isinstance(cover_res.get("cover_critic"), dict) and cover_res["cover_critic"].get("overall_10") is not None:
            bdoc["cover_critic_score_10"] = float(cover_res["cover_critic"]["overall_10"])
        if cover_res.get("cover_bandit_bonus") is not None:
            bdoc["cover_bandit_bonus"] = float(cover_res["cover_bandit_bonus"])
    return bdoc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compose 1440x1080 (4:3) museum-editorial 2.5D papercut episode cover poster")
    ap.add_argument("--spec", type=Path, help="JSON episode spec file")
    ap.add_argument("--series-id", default="demo_series_s01")
    ap.add_argument("--episode-id", default="01_demo")
    ap.add_argument("--series-title", default="通识人文博物志")
    ap.add_argument("--ep-num", type=int, default=1)
    ap.add_argument("--xhs-title", default="")
    ap.add_argument("--full-title", default="")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--domain-pack", default="")
    ap.add_argument("--signature", default="")
    ap.add_argument("--cutout", action="append", default=[])
    ap.add_argument("--allow-missing-cutouts", action="store_true")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args(argv)

    spec_doc: dict[str, Any] = {}
    if args.spec and args.spec.is_file():
        spec_doc = json.loads(args.spec.read_text(encoding="utf-8"))

    res = compose_episode_cover(
        series_id=str(spec_doc.get("series_id") or args.series_id),
        episode_id=str(spec_doc.get("item_id") or spec_doc.get("episode_id") or args.episode_id),
        series_title=str(spec_doc.get("series_display_name") or args.series_title),
        ep_num=int(spec_doc.get("number") or args.ep_num or 1),
        xhs_title=str(spec_doc.get("xhs_title") or args.xhs_title),
        full_title=str(spec_doc.get("title") or args.full_title),
        subtitle_text=str(spec_doc.get("subtitle") or args.subtitle),
        out_jpg=args.output,
        domain_pack=args.domain_pack or spec_doc.get("domain_pack") or None,
        account_signature=args.signature or spec_doc.get("account_signature") or None,
        cutout_paths=args.cutout or spec_doc.get("cutout_paths") or [],
        allow_missing_cutouts=bool(args.allow_missing_cutouts),
    )
    print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
