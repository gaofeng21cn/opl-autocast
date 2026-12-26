#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DomainPack-parameterized 2.5D papercut 1440x1080 (4:3) episode cover composer & bundle verification primitives.

Implements AutoCast Submodule 6 (`Independent Cover & Bundle`) with zero hardcoded IPs, paths, or private personas:
- `compose_episode_cover(...)`: Native `1440x1080` (`4:3`, `2026-12-22-editorial-v4-4x3`) editorial & clinical poster composer.
- `stamp_locked_cover_into_bundle_doc(...)`: Cryptographically binds `cover_poster_sha256 === files["封面.jpg"]["sha256"]`.
- `has_verified_locked_cover(...)`, `read_image_dimensions_fast(...)`, `validate_srt_timing_aligned(...)`, `validate_score_doc_aligned(...)`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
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
COVER_EDITION = "2026-12-25-editorial-v5-diverse-4x3"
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
    "超音速", "人类学", "中世纪", "博物馆", "地中海", "青铜器", "印欧语", "黑匣子",
    "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经", "农业软食", "智齿阻生",
    "BI-RADS", "TI-RADS", "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松",
    "甘油三酯", "肿瘤标志物", "特应性皮炎", "玫瑰痤疮", "强直性脊柱炎", "红斑狼疮", "类风湿",
    "静脉曲张", "电子喉镜", "鼻内镜", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇",
    "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜",
    "脂肪肝", "转氨酶", "胆红素", "胆结石", "胰腺炎", "结直肠", "围绝经", "更年期",
    "颈椎病", "前列腺", "肾结石", "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼",
    "干眼症", "耳石症", "偏头痛", "鼻窦炎", "牙周炎", "种植牙", "胰岛素", "血常规",
)
BREAK_BEFORE_TOKENS = (
    "为什么", "为何", "如何", "怎么", "竟是", "竟然", "居然", "背后", "却是",
    "先看", "记住", "分清", "可能是", "可能", "加上", "先别", "千万", "不如",
)
BREAK_AFTER_CHARS = set("的与和及或：:，、？?！!")
OPENING_PUNCT = set("“‘《（【([「『")
CLOSING_PUNCT = set("”’》）】)]」』，。、：:；;！!？?")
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


def _load_font(size: int, serif: bool = False) -> Any:
    return load_cjk_font(size, serif=serif, weight="bold" if serif else "medium")


def wrap_subtitle_lossless(draw: Any, sub_raw: str, font: Any, max_w: int) -> list[str]:
    """Wrap cover subtitle cleanly across lines without ever truncating or dropping characters."""
    text = re.sub(r"\s+", " ", (sub_raw or "").strip())
    if not text:
        return []
    bbox = draw.textbbox((0, 0), text, font=font)
    if (bbox[2] - bbox[0]) <= max_w:
        return [text]
    lines = [ln.strip() for ln in split_chinese_two_lines_smart(text) if ln.strip()]
    conserved = "".join(lines[:2]).replace(" ", "") == text.replace(" ", "")
    if lines and conserved and all((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) <= max_w for ln in lines[:2]):
        return lines[:2]
    out: list[str] = []
    cur = ""
    for ch in text:
        cand = cur + ch
        bw = draw.textbbox((0, 0), cand, font=font)
        if cur and (bw[2] - bw[0]) > max_w:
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


def _hex_rgba(h: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = h.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _display_units(s: str) -> float:
    return sum(0.54 if ch.isascii() else 1.0 for ch in s)


def clean_series_short(series_name: str) -> str:
    s = re.sub(r"（英文双语版）|（英文版）|\(English.*?\)", "", str(series_name or "")).strip()
    s = s.split("：")[0].split(":")[0].strip().strip("《》")
    s = re.sub(r"（.*?）|\(.*?\)", "", s).strip()
    s = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut|en_s0\d+|s0\d+)$", "", s)
    if _display_units(s) <= 14.2:
        return s
    acc = ""
    for ch in s:
        if _display_units(acc + ch) > 13.8:
            break
        acc += ch
    return acc.rstrip("与、及和的 ") or acc


def _violates_word_or_quote_boundary(text: str, cut_pos: int) -> bool:
    if cut_pos <= 0 or cut_pos >= len(text):
        return True
    if text[cut_pos - 1] in OPENING_PUNCT or text[cut_pos] in CLOSING_PUNCT:
        return True
    for m in re.finditer(r"[“《「『][^”》」』]{1,7}[”》」』]", text):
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
    if (
        text[cut_pos - 1].isascii()
        and (text[cut_pos - 1].isalnum() or text[cut_pos - 1] == "-")
        and text[cut_pos].isascii()
        and (text[cut_pos].isalnum() or text[cut_pos] == "-")
    ):
        return True
    return False


def split_chinese_two_lines_smart(hook: str) -> list[str]:
    if len(hook) <= 8:
        return [hook]
    trimmed = hook[:20]
    n = len(trimmed)
    mid = n / 2.0
    best_punc = None
    for idx, ch in enumerate(trimmed):
        if ch in "，、？?！!：:｜| " and 3 <= idx <= n - 4:
            if best_punc is None or abs(idx - mid) < abs(best_punc - mid):
                best_punc = idx
    if best_punc is not None:
        keep_p = trimmed[best_punc] in "？?！!"
        l1 = trimmed[: best_punc + (1 if keep_p else 0)].strip("，、：:｜| ")
        l2 = trimmed[best_punc + 1 :].strip("，、：:｜| ")
        if l1 and l2:
            return [l1, l2]

    best_cut = int(round(mid))
    best_score = -1e9
    for cut in range(3, n - 2):
        if cut > 11 or (n - cut) > 11:
            continue
        score = -abs(cut - mid) * 1.8
        if _violates_word_or_quote_boundary(trimmed, cut):
            score -= 30.0
        for tok in BREAK_BEFORE_TOKENS:
            if trimmed[cut:].startswith(tok):
                score += 9.0
        if trimmed[cut - 1] in BREAK_AFTER_CHARS:
            score += 6.5
        if score > best_score:
            best_score = score
            best_cut = cut
    return [trimmed[:best_cut].strip(), trimmed[best_cut:].strip()]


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
) -> tuple[Any, list[str], list[str], str]:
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

    # Six structurally orthogonal compositions to prevent template-hash clustering
    use_corner_brackets = lm in (0, 1)
    pill_y = 196
    sig_xy = (112, H - 132)
    head_max_lines = 2
    ill_scale = 486
    sec_scale = 268
    is_horizontal_split = lm in (3, 5)

    if lm == 0:
        draw.rounded_rectangle((52, 52, W - 52, H - 52), radius=34, fill=_hex_rgba(card_hex, 152), outline=_hex_rgba(acc_hex, 100), width=2)
        draw.ellipse((800, 212, 1344, 756), fill=_hex_rgba(bg_hex, 218), outline=_hex_rgba(acc_hex, 150), width=3)
        draw.ellipse((830, 242, 1314, 726), outline=_hex_rgba(acc_hex, 70), width=2)
        text_x, max_text_w, hero_cx, hero_cy = 112, 640, 1072, 496
        ill_min_x, ill_max_x = 790, W - 64
        sig_xy = (112, H - 132)
    elif lm == 1:
        draw.rounded_rectangle((52, 52, W - 52, H - 52), radius=34, fill=_hex_rgba(card_hex, 156), outline=_hex_rgba(acc_hex, 100), width=2)
        draw.rounded_rectangle((92, 148, 612, 932), radius=240, fill=_hex_rgba(bg_hex, 226), outline=_hex_rgba(acc_hex, 158), width=3)
        text_x, max_text_w, hero_cx, hero_cy = 672, 656, 352, 540
        ill_min_x, ill_max_x = 76, 628
        sig_xy = (672, H - 132)
    elif lm == 2:
        # Full-bleed 50/50 vertical dual-tone split (no outer rounded border, no corner L-brackets)
        draw.rectangle((0, 0, 740, H), fill=_hex_rgba(pill_bg_hex if not is_dark else card_hex, 255))
        draw.rectangle((740, 0, W, H), fill=_hex_rgba(bg_hex if not is_dark else "#F4EFE4", 255))
        draw.rectangle((734, 0, 746, H), fill=_hex_rgba(acc_hex, 255))
        text_x, max_text_w, hero_cx, hero_cy = 84, 592, 1090, 540
        ill_min_x, ill_max_x = 770, W - 40
        pill_y = 164
        sig_xy = (84, H - 110)
        if not is_dark:
            fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = "#FFFDF8", "#E6D9CE", "#FFF6E6", "#1C2A2B", True
    elif lm == 3:
        # Top headline header band + bottom large centered hero illustration on contrasting deck
        draw.rectangle((0, 0, W, 446), fill=_hex_rgba(bg_hex, 255))
        draw.rectangle((0, 446, W, H), fill=_hex_rgba("#F5EFE2" if is_dark else "#1C2D36", 255))
        draw.rectangle((0, 440, W, 454), fill=_hex_rgba(acc_hex, 255))
        text_x, max_text_w, hero_cx, hero_cy = 104, W - 208, W // 2, 748
        ill_min_x, ill_max_x = 180, W - 180
        pill_y = 68
        ill_scale = 450
        sec_scale = 250
        sig_xy = (W - 430, 82)
    elif lm == 4:
        # Editorial magazine card: bold left vertical stripe + asymmetric right-bleed hero
        draw.rectangle((0, 0, W, H), fill=_hex_rgba(card_hex, 255))
        draw.rectangle((0, 0, 44, H), fill=_hex_rgba(acc_hex, 255))
        draw.polygon([(830, 0), (W, 0), (W, H), (690, H)], fill=_hex_rgba(pill_bg_hex if not is_dark else bg_hex, 255))
        draw.line([(830, 0), (690, H)], fill=_hex_rgba(acc_hex, 210), width=6)
        text_x, max_text_w, hero_cx, hero_cy = 98, 598, 1082, 540
        ill_min_x, ill_max_x = 740, W - 28
        pill_y = 148
        sig_xy = (98, H - 104)
    else:
        # Top full-width visual showcase + bottom high-contrast title footer bar
        draw.rectangle((0, 0, W, 628), fill=_hex_rgba("#F6F0E4" if is_dark else "#1A2E38", 255))
        draw.rectangle((0, 628, W, H), fill=_hex_rgba(bg_hex, 255))
        draw.rectangle((0, 622, W, 636), fill=_hex_rgba(acc_hex, 255))
        text_x, max_text_w, hero_cx, hero_cy = 104, W - 208, W // 2, 326
        ill_min_x, ill_max_x = 200, W - 200
        pill_y = 668
        ill_scale = 440
        sec_scale = 250
        sig_xy = (W - 430, H - 82)

    if use_corner_brackets:
        for cx, cy, dx, dy in ((82, 82, 1, 1), (W - 82, 82, -1, 1), (82, H - 82, 1, -1), (W - 82, H - 82, -1, -1)):
            draw.line([(cx, cy), (cx + dx * 28, cy)], fill=_hex_rgba(acc_hex, 155), width=3)
            draw.line([(cx, cy), (cx, cy + dy * 28)], fill=_hex_rgba(acc_hex, 155), width=3)

    if valid_cutouts:
        if len(valid_cutouts) >= 2:
            sec = _get_sticker(valid_cutouts[1], sec_scale).rotate(8 if lm % 2 == 0 else -8, expand=True, resample=Image.Resampling.BICUBIC)
            if is_horizontal_split:
                sx = max(ill_min_x, min(ill_max_x - sec.width, hero_cx + 250 - sec.width // 2))
                sy = max(48 if lm == 5 else 470, min(H - sec.height - 32, hero_cy - 36 - sec.height // 2))
            else:
                sx = max(ill_min_x, min(ill_max_x - sec.width, hero_cx + (126 if lm != 1 else -122) - sec.width // 2))
                sy = max(72, hero_cy - 176 - sec.height // 2)
            base.alpha_composite(sec, (sx, sy))
        main_st = _get_sticker(valid_cutouts[0], ill_scale)
        mx = max(ill_min_x, min(ill_max_x - main_st.width, hero_cx - main_st.width // 2))
        if lm == 3:
            my = max(468, min(H - main_st.height - 30, hero_cy - main_st.height // 2))
        elif lm == 5:
            my = max(36, min(604 - main_st.height, hero_cy - main_st.height // 2))
        else:
            my = max(72, min(H - main_st.height - 72, hero_cy - main_st.height // 2 + 8))
        base.alpha_composite(main_st, (mx, my))
    else:
        if lm == 2:
            draw.polygon([(hero_cx, hero_cy - 180), (hero_cx + 170, hero_cy + 140), (hero_cx - 170, hero_cy + 140)], fill=_hex_rgba(acc_hex, 210), outline=_hex_rgba(fg_hex, 180), width=4)
        elif lm == 3:
            draw.rounded_rectangle((hero_cx - 260, hero_cy - 140, hero_cx + 260, hero_cy + 140), radius=36, fill=_hex_rgba(acc_hex, 224))
            draw.ellipse((hero_cx - 110, hero_cy - 110, hero_cx + 110, hero_cy + 110), fill=_hex_rgba(bg_hex, 240))
        elif lm == 4:
            draw.rectangle((hero_cx - 140, hero_cy - 180, hero_cx + 140, hero_cy + 180), fill=_hex_rgba(acc_hex, 220), outline=_hex_rgba(card_hex, 220), width=6)
        elif lm == 5:
            draw.ellipse((hero_cx - 190, hero_cy - 190, hero_cx + 190, hero_cy + 190), fill=_hex_rgba(pill_bg_hex, 232))
            draw.rounded_rectangle((hero_cx - 280, hero_cy - 60, hero_cx + 280, hero_cy + 60), radius=24, fill=_hex_rgba(acc_hex, 228))
        else:
            draw.ellipse((hero_cx - 170, hero_cy - 170, hero_cx + 170, hero_cy + 170), fill=_hex_rgba(acc_hex, 44), outline=_hex_rgba(acc_hex, 196), width=4)
            draw.rounded_rectangle((hero_cx - 112, hero_cy - 132, hero_cx + 112, hero_cy + 132), radius=24, fill=_hex_rgba(pill_bg_hex, 232), outline=(250, 244, 232, 245), width=5)

    draw = ImageDraw.Draw(base, "RGBA")
    pill_text = f"{s_short} · {ep_badge}"
    f_pill = _load_font(28 if is_horizontal_split else 30, serif=False)
    pb = draw.textbbox((0, 0), pill_text, font=f_pill)
    pw, ph = pb[2] - pb[0] + 44, pb[3] - pb[1] + 20
    draw.rounded_rectangle((text_x, pill_y, text_x + pw, pill_y + ph), radius=14, fill=_hex_rgba(pill_bg_hex, 255))
    draw.text((text_x + 22, pill_y + 10 - pb[1]), pill_text, font=f_pill, fill=_hex_rgba(pill_fg_hex, 255))

    h_lines = [hook_raw] if is_horizontal_split and len(hook_raw) <= 18 else split_chinese_two_lines_smart(hook_raw)
    if len(h_lines) > head_max_lines:
        h_lines = h_lines[:head_max_lines]

    h_font_size = 70 if is_horizontal_split else 78
    f_head = _load_font(h_font_size, serif=lm in (0, 2, 4))
    while h_font_size > 42:
        f_head = _load_font(h_font_size, serif=lm in (0, 2, 4))
        widest = max((draw.textbbox((0, 0), ln, font=f_head)[2] - draw.textbbox((0, 0), ln, font=f_head)[0]) for ln in h_lines)
        if widest <= max_text_w:
            break
        h_font_size -= 3

    cur_y = pill_y + ph + (28 if is_horizontal_split else 44)
    for ln in h_lines:
        if is_dark:
            draw.text((text_x + 2, cur_y + 3), ln, font=f_head, fill=(0, 0, 0, 130))
        draw.text((text_x, cur_y), ln, font=f_head, fill=_hex_rgba(fg_hex, 255))
        cur_y += int(h_font_size * (1.24 if is_horizontal_split else 1.34))

    if not is_horizontal_split:
        cur_y += 20
        draw.rounded_rectangle((text_x, cur_y, text_x + 116, cur_y + 6), radius=3, fill=_hex_rgba(acc_hex, 238))
        cur_y += 32

    if sub_clean and sub_clean != hook_raw:
        sub_sz = 29 if is_horizontal_split else 33
        f_sub = _load_font(sub_sz, serif=False)
        sub_lines = wrap_subtitle_lossless(draw, sub_clean, f_sub, max_text_w)
        max_sub_lines = 2 if is_horizontal_split else 3
        while len(sub_lines) > max_sub_lines and sub_sz > 22:
            sub_sz = max(22, sub_sz - 3)
            f_sub = _load_font(sub_sz, serif=False)
            sub_lines = wrap_subtitle_lossless(draw, sub_clean, f_sub, max_text_w)
        for sln in sub_lines[:max_sub_lines]:
            draw.text((text_x, cur_y + (8 if is_horizontal_split else 0)), sln, font=f_sub, fill=_hex_rgba(sub_hex, 246))
            cur_y += 40 if is_horizontal_split else 44
    else:
        sub_lines = []

    f_sig = _load_font(24 if is_horizontal_split else 26, serif=False)
    sig_fill = _hex_rgba(acc_hex if is_dark else sub_hex, 224)
    if is_horizontal_split:
        sb = draw.textbbox((0, 0), sig, font=f_sig)
        draw.text((W - 104 - (sb[2] - sb[0]), sig_xy[1]), sig, font=f_sig, fill=sig_fill)
    else:
        draw.text(sig_xy, sig, font=f_sig, fill=sig_fill)

    return base, h_lines, sub_lines, pill_text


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
) -> dict[str, Any]:
    """Render native `1440x1080` (`4:3`) editorial cover poster with 6 orthogonal layouts, lossless wrapping & zero craft-jargon gate."""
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
    s_short = clean_series_short(sanitize_viewer_cover_text(series_title) or series_id) or "精选特集"
    ep_badge = f"EN 第 {ep_num:02d} 集" if is_en else f"第 {ep_num:02d} 集"
    hook_raw = sanitize_viewer_cover_text(xhs_title or full_title or episode_id or "核心拆解") or "核心拆解"
    hook_raw = re.sub(r"^\d{1,2}[_\-\s·：:]+", "", hook_raw).strip("。.,，；;！!")
    sub_clean = sanitize_viewer_cover_text(subtitle_text or full_title or "")
    jargon_hits = audit_cover_craft_jargon(sig, s_short, hook_raw, sub_clean)
    if jargon_hits:
        raise ValueError(f"Viewer cover zero-craft-jargon gate failed ({series_id}/{episode_id}): {jargon_hits}")
    valid_cutouts = [Path(p) for p in (cutout_paths or []) if Path(p).is_file()]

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
        # Explore all 6 orthogonal layouts x full palette bank (60 combos), alternating dark/light contrasts first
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
    best_tuple: tuple[tuple[int, ...], Any, list[str], list[str], str, int, int, int, float, str, int, float, bool] | None = None
    for lm, pi in candidates:
        base, h_lines, sub_lines, pill_text = _render_cover_canvas(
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
            best_tuple = ((1, 1, 1, 1, 64, 0, 64, 0), base, h_lines, sub_lines, pill_text, lm, pi, 64, 0.0, "", 64, 0.0, True)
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
            )
        if all_passed:
            break

    assert best_tuple is not None
    _score, base, h_lines, sub_lines, pill_text, layout_mode, pal_idx, min_d, max_c, closest, pri_min_d, pri_max_c, pri_ok = best_tuple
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
    return {
        "domain_pack_id": pack.get("id"),
        "cover_edition": COVER_EDITION,
        "cover_dimensions": [W, H],
        "palette_index": pal_idx,
        "layout_mode": layout_mode,
        "pill_text": pill_text,
        "headline": h_lines,
        "subtitle": sub_lines,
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
    return bdoc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compose 1440x1080 (4:3) 2.5D papercut episode cover poster")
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
    )
    print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
