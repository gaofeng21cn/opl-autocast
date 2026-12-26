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

SCRIPT_DIR = Path(__file__).resolve().parent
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
SUPPORTED_COVER_EDITIONS: frozenset[str] = frozenset({LEGACY_COVER_EDITION_V4, COVER_EDITION})
COVER_WIDTH = 1440
COVER_HEIGHT = 1080
REQUIRED_COVER_DIMENSIONS: tuple[int, int] = (COVER_WIDTH, COVER_HEIGHT)

EDITORIAL_PALETTES: list[tuple[str, str, str, str, str, str, str, bool]] = [
    ("#152842", "#1E385B", "#E8C170", "#FAF6EE", "#CBD8E8", "#E8C170", "#13233A", True),
    ("#F4EDE0", "#EAE0CE", "#94292B", "#1F2328", "#5A5247", "#94292B", "#FFF9F2", False),
    ("#7E3322", "#96402C", "#F2D194", "#FFF8F0", "#F3D9C6", "#F2D194", "#592013", True),
    ("#173A31", "#204D42", "#DCB46E", "#F7F4EC", "#C5DDD5", "#DCB46E", "#132F27", True),
    ("#221E1F", "#2F292B", "#E59A3C", "#FAF6EE", "#D3C8C0", "#E59A3C", "#1D1819", True),
    ("#19404A", "#225360", "#E47156", "#F6F6F2", "#C4DCE2", "#E47156", "#FFFFFF", True),
    ("#EFE3CA", "#E3D3B3", "#A4481B", "#241914", "#5C493C", "#241914", "#F6ECDA", False),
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
    ("#1E2E38", "#293F4C", "#DF7A5E", "#F5F8FA", "#C4D3DC", "#DF7A5E", "#FFFFFF", True),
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
)
BREAK_BEFORE_TOKENS = (
    "为什么", "为何", "如何", "怎么", "竟是", "竟然", "居然", "背后", "却是",
    "先看", "记住", "分清", "可能是", "可能", "加上", "先别", "千万", "不如",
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
        if text[cut - 1] in BREAK_AFTER_CHARS:
            score += 6.5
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
    """Wrap cover subtitle cleanly across lines without ever truncating or dropping characters."""
    text = _normalize_cjk_spacing(sub_raw)
    if not text:
        return []
    if _text_size(draw, text, font)[0] <= max_w:
        return [text]
    lines = [ln.strip() for ln in split_chinese_two_lines_smart(text) if ln.strip()]
    conserved = "".join(lines[:2]).replace(" ", "") == text.replace(" ", "")
    if lines and conserved and all(_text_size(draw, ln, font)[0] <= max_w for ln in lines[:2]):
        return lines[:2]
    out: list[str] = []
    cur = ""
    for ch in text:
        cand = cur + ch
        if cur and _text_size(draw, cand, font)[0] > max_w:
            if ch in CLOSING_PUNCT:
                out.append(cur + ch)
                cur = ""
            else:
                out.append(cur.rstrip())
                cur = ch.lstrip()
        else:
            cur = cand
    if cur.strip():
        out.append(cur.strip())
    return out


def _graceful_clause_ellipsis(draw: Any, text: str, font: Any, max_w: int, max_lines: int) -> list[str]:
    """Last-resort clause-boundary condensing with balanced closing brackets + ellipsis (never mid-word/unclosed)."""
    clean = _normalize_cjk_spacing(text)
    if not clean:
        return []
    # Prefer cutting at natural clause separators from longest to shortest.
    clause_breaks = [m.start() for m in re.finditer(r"[：:；;，,、。！？!?]", clean) if m.start() >= 4]
    candidates: list[str] = []
    for pos in reversed(clause_breaks):
        prefix = clean[:pos].rstrip(_TRAILING_DANGLING_PUNCT)
        if not prefix:
            continue
        cond = _close_unbalanced_brackets(prefix) + "…"
        candidates.append(cond)
    # Word-boundary fallback if no punctuation separator fits.
    if not candidates:
        for pos in range(len(clean) - 1, 3, -1):
            if not _violates_word_or_quote_boundary(clean, pos):
                prefix = clean[:pos].rstrip(_TRAILING_DANGLING_PUNCT)
                if prefix:
                    candidates.append(_close_unbalanced_brackets(prefix) + "…")
    for cand in candidates:
        lines, ok = _wrap_text_lines_balanced(
            draw,
            cand,
            font,
            max_w,
            max_lines=max_lines,
            prefer_single=(max_lines == 1),
        )
        if ok and lines:
            return lines
    # Absolute safety trim with guaranteed balanced quotes and fitting width.
    for pos in range(len(clean) - 1, 2, -1):
        cand = _close_unbalanced_brackets(clean[:pos].rstrip(_TRAILING_DANGLING_PUNCT)) + "…"
        if _text_size(draw, cand, font)[0] <= max_w:
            return [cand]
    return ["…"]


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
    # instead of slicing mid-phrase (preserves short series prefixes like `差旅脱口秀04：五星酒店曾摆金痰盂`).
    m_colon = re.search(r"[：:]", hook)
    if m_colon is not None and len(hook) > 18:
        left = hook[: m_colon.start()].strip(_TRAILING_DANGLING_PUNCT)
        right = hook[m_colon.end() :].strip(_TRAILING_DANGLING_PUNCT)
        if left and right and len(left) >= 6:
            hook = left
            if not sub or sub == raw_xhs or sub == raw_full:
                sub = right

    # Strip trailing dangling punctuation (never strip closing brackets/quotes/question/exclamation marks).
    hook = hook.rstrip("，、：:；;,·- ").strip()
    if not hook:
        hook = "核心拆解"

    # Deduplicate subtitle if identical to headline or repeating the exact headline prefix.
    sub_norm = sub.rstrip("，、：:；;,·- 。").strip()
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
    # Allow mid-wrap commas on non-final lines (e.g., "Same LDL 3.1 mmol/L," / "two different risks"),
    # while rejecting dangling colons/commas on the pill, final headline line, and final subtitle line.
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
    if _unbalanced_brackets(joined_head):
        issues.append(f"unbalanced_head_brackets:{joined_head}")
    if _unbalanced_brackets(joined_sub):
        issues.append(f"unbalanced_sub_brackets:{joined_sub}")

    return {
        "ok": len(issues) == 0,
        "issues": issues,
        "text_safe_zone": list(text_safe_zone),
        "pill_box": list(pill_box),
        "head_boxes": [list(b) for b in head_boxes],
        "sub_boxes": [list(b) for b in sub_boxes],
        "sig_box": list(sig_box),
        "sticker_boxes": [list(b) for b in sticker_boxes],
    }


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
) -> tuple[Any, list[str], list[str], str, dict[str, Any]]:
    W, H = COVER_WIDTH, COVER_HEIGHT
    bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = palette
    lm = layout_mode % 6
    base = Image.new("RGBA", (W, H), _hex_rgba(bg_hex))
    draw = ImageDraw.Draw(base, "RGBA")

    def _get_sticker(p: Path, max_box: int) -> Any:
        key = (str(p), max_box)
        if sticker_cache is not None and key in sticker_cache:
            return sticker_cache[key]
        st = prepare_diecut_sticker(p, max_box)
        if sticker_cache is not None:
            sticker_cache[key] = st
        return st

    # Contrasting museum showcase deck colors for framed exhibit plates (lm=2,3,4,5).
    showcase_bg_hex = "#F5EFE3" if is_dark else "#1C2F39"
    showcase_grid_rgba = (118, 98, 72, 26) if is_dark else (232, 210, 165, 24)
    showcase_halo_rgba = _hex_rgba(acc_hex, 54 if is_dark else 42)
    showcase_ring_rgba = _hex_rgba(acc_hex, 152)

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
            pill_text = f"{pill_s_short}… · {ep_badge}" if pill_s_short else ep_badge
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
        accent_gap = (22 if is_horizontal else 48) if has_sub else 0
        if not has_sub:
            if h_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, None, [], 0)
                break
            continue
        for s_sz in range(sub_start_sz, 21, -2):
            f_sub = _load_font(s_sz, serif=False, weight="medium")
            s_lines, s_ok = _wrap_text_lines_balanced(
                draw,
                sub_clean,
                f_sub,
                max_text_w,
                max_lines=max_sub_lines,
                prefer_single=is_horizontal,
            )
            if not s_ok:
                continue
            s_step = int(s_sz * 1.44)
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
            accent_gap = 20 if is_horizontal else 44
            s_sz = 23 if is_horizontal else 25
            f_sub = _load_font(s_sz, serif=False, weight="medium")
            s_lines = _graceful_clause_ellipsis(draw, sub_clean, f_sub, max_text_w, max_sub_lines) if has_sub else []
            s_step = int(s_sz * 1.42)
            s_total = len(s_lines) * s_step
            if h_total + (accent_gap if s_lines else 0) + s_total <= avail_h:
                best_layout = (f_head, h_lines, h_sz, f_sub if s_lines else None, s_lines, s_sz if s_lines else 0)
                break

    if best_layout is None:
        raise ValueError(f"cover_text_cannot_fit_zone:lm={lm}:hook={hook_raw!r}:sub={sub_clean!r}")

    f_head, h_lines, h_sz, f_sub, sub_lines, s_sz = best_layout
    cur_y = head_start_y
    h_step = int(h_sz * (1.26 if is_horizontal else 1.32))
    head_boxes: list[tuple[int, int, int, int]] = []
    for ln in h_lines:
        lw, lh, lb = _text_size(draw, ln, f_head)
        if is_dark:
            draw.text((text_x - lb[0] + 2, cur_y - lb[1] + 3), ln, font=f_head, fill=(0, 0, 0, 128))
        draw.text((text_x - lb[0], cur_y - lb[1]), ln, font=f_head, fill=_hex_rgba(fg_hex, 255))
        head_boxes.append((text_x, cur_y, text_x + lw, cur_y + lh))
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
) -> dict[str, Any]:
    """Render native `1440x1080` (`4:3`) museum-editorial cover with 6 framed layouts, fail-closed guards & zero craft-jargon gate."""
    if Image is None or ImageDraw is None:
        raise RuntimeError("Pillow is required for compose_episode_cover")

    out_p = Path(out_jpg)
    pack = _dp.load_domain_pack(domain_pack)
    cover_theme = pack.get("cover_theme") or {}
    is_clinical = str(cover_theme.get("palette_family") or "editorial") == "clinical"
    is_en = "_en_" in series_id or series_id.endswith("_en_s01") or episode_id.endswith("_en") or "英文" in series_title
    palette_bank = CLINICAL_PALETTES if is_clinical else EDITORIAL_PALETTES

    s_hash = int(hashlib.md5(f"{pack.get('id')}:{series_id}:{episode_id}".encode("utf-8")).hexdigest()[:6], 16)
    base_pal_idx = palette_override % len(palette_bank) if palette_override is not None else (s_hash + ep_num * 3) % len(palette_bank)
    base_layout = layout_override % 6 if layout_override is not None else (s_hash + ep_num) % 6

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

    valid_cutouts = [Path(p) for p in (cutout_paths or []) if Path(p).is_file()]
    if not valid_cutouts and not allow_missing_cutouts:
        raise ValueError(f"cover_missing_cutouts:series={series_id}:episode={episode_id}")

    ep_badge = f"EN 第 {ep_num:02d} 集" if is_en else f"第 {ep_num:02d} 集"
    hook_raw, sub_clean = _prepare_headline_and_subtitle(
        xhs_title=sanitize_viewer_cover_text(xhs_title),
        full_title=sanitize_viewer_cover_text(full_title),
        subtitle_text=sanitize_viewer_cover_text(subtitle_text),
        episode_id=episode_id,
    )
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
                loaded.append((str(pp), compute_cover_dhash(pp), compute_cover_rgb_vec(pp)))
            except OSError:
                continue
        return loaded

    seen_peer_paths: set[Path] = set()
    priority_hashes = _load_peer_hashes(priority_avoid_cover_paths, seen_peer_paths)
    secondary_hashes = _load_peer_hashes(avoid_cover_paths, seen_peer_paths)
    peer_hashes = priority_hashes + secondary_hashes

    candidates: list[tuple[int, int]] = []
    if layout_override is not None and palette_override is not None:
        candidates.append((base_layout, base_pal_idx))
    elif peer_hashes:
        seen_pairs: set[tuple[int, int]] = set()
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
    best_tuple: tuple[tuple[int, ...], Any, list[str], list[str], str, int, int, int, float, str, int, float, bool, dict[str, Any]] | None = None
    for lm, pi in candidates:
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
        )
        if not peer_hashes:
            best_tuple = ((1, 1, 1, 1, 64, 0, 64, 0), base, h_lines, sub_lines, pill_text, lm, pi, 64, 0.0, "", 64, 0.0, True, layout_qa)
            break
        dh = compute_cover_dhash(base)
        vec = compute_cover_rgb_vec(base)

        def _measure_group(group: list[tuple[str, int, list[float]]]) -> tuple[int, float, str]:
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

        if priority_hashes:
            pri_min_d, pri_max_c, _pri_closest = _measure_group(priority_hashes)
            pri_cos_ok = 1 if pri_max_c < max_cos_sim else 0
            pri_dh_ok = 1 if pri_min_d >= min_dhash_dist else 0
            pri_passed = 1 if (pri_dh_ok and pri_cos_ok) else 0
        else:
            pri_min_d, pri_max_c = 64, 0.0
            pri_cos_ok, pri_dh_ok, pri_passed = 1, 1, 1

        all_min_d, all_max_c, closest = _measure_group(peer_hashes)
        all_passed = 1 if (all_min_d >= min_dhash_dist and all_max_c < max_cos_sim) else 0
        score = (
            all_passed,
            pri_passed,
            pri_cos_ok,
            pri_dh_ok,
            pri_min_d,
            -pri_max_c,
            all_min_d,
            -all_max_c,
        )
        if best_tuple is None or score > best_tuple[0]:
            best_tuple = (
                score,
                base,
                h_lines,
                sub_lines,
                pill_text,
                lm,
                pi,
                all_min_d,
                all_max_c,
                closest,
                pri_min_d,
                pri_max_c,
                bool(pri_passed),
                layout_qa,
            )
        if all_passed:
            break

    assert best_tuple is not None
    _score, base, h_lines, sub_lines, pill_text, layout_mode, pal_idx, min_d, max_c, closest, pri_min_d, pri_max_c, pri_ok, layout_qa = best_tuple
    W, H = COVER_WIDTH, COVER_HEIGHT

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
        "cover_dimensions": [W, H],
        "palette_index": pal_idx,
        "layout_mode": layout_mode,
        "pill_text": pill_text,
        "headline": h_lines,
        "subtitle": sub_lines,
        "cutout_count": len(valid_cutouts),
        "cutout_ids": cutout_ids,
        "layout_qa": layout_qa,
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
    bdoc["cover_poster_sha256"] = actual_sha
    bdoc["cover_dimensions"] = [COVER_WIDTH, COVER_HEIGHT]
    bdoc["cover_updated_at"] = now_s
    if isinstance(cover_res, dict):
        if "layout_mode" in cover_res:
            bdoc["cover_layout_recipe"] = f"v6_museum_lm{cover_res['layout_mode']}"
        if "palette_index" in cover_res:
            bdoc["cover_palette_id"] = int(cover_res["palette_index"])
        if isinstance(cover_res.get("layout_qa"), dict):
            bdoc["cover_layout_qa"] = {
                "ok": bool(cover_res["layout_qa"].get("ok")),
                "cutout_count": int(cover_res.get("cutout_count") or 0),
                "cutout_ids": list(cover_res.get("cutout_ids") or []),
            }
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
