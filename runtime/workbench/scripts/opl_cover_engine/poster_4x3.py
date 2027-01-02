#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified `LayoutSpec`-driven 2.5D papercut 1440x1080 (4:3) episode cover composer & bundle verifier."""
from __future__ import annotations

import argparse, datetime as dt, errno, hashlib, io, json, os, re, struct, sys, time, uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import domain_pack as _dp  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
except ModuleNotFoundError:  # pragma: no cover
    Image = ImageDraw = ImageFilter = ImageFont = ImageOps = None  # type: ignore[assignment]

LEGACY_COVER_EDITION_V4 = "2026-12-22-editorial-v4-4x3"
DEPRECATED_COVER_EDITION_V5 = "2026-12-25-editorial-v5-diverse-4x3"
COVER_EDITION = "2026-12-26-editorial-v6-museum-4x3"
COVER_ENGINE_VERSION = "6.2"
SUPPORTED_COVER_EDITIONS: frozenset[str] = frozenset({LEGACY_COVER_EDITION_V4, COVER_EDITION})
COVER_WIDTH, COVER_HEIGHT = 1440, 1080
REQUIRED_COVER_DIMENSIONS: tuple[int, int] = (COVER_WIDTH, COVER_HEIGHT)
TEMPLATE_FAMILY_BY_LAYOUT: dict[int, str] = {**{i: "museum_framed" for i in range(6)}, 6: "cinema_fullbleed", 7: "duel_split", 8: "editorial_bold"}

EDITORIAL_PALETTES = [
    ("#152842", "#1E385B", "#E8C170", "#FAF6EE", "#CBD8E8", "#E8C170", "#13233A", True), ("#F4EDE0", "#EAE0CE", "#94292B", "#1F2328", "#5A5247", "#94292B", "#FFF9F2", False),
    ("#7E3322", "#833624", "#F2D194", "#FFF8F0", "#F3D9C6", "#F2D194", "#592013", True), ("#173A31", "#204D42", "#DCB46E", "#F7F4EC", "#C5DDD5", "#DCB46E", "#132F27", True),
    ("#221E1F", "#2F292B", "#E59A3C", "#FAF6EE", "#D3C8C0", "#E59A3C", "#1D1819", True), ("#19404A", "#225360", "#F9B096", "#F6F6F2", "#C4DCE2", "#F9B096", "#15282E", True),
    ("#EFE3CA", "#E3D3B3", "#8B3912", "#241914", "#5C493C", "#241914", "#F6ECDA", False), ("#301F38", "#412B4C", "#E4C47E", "#FAF5EE", "#D8C7E0", "#E4C47E", "#26172D", True),
    ("#27323B", "#34424E", "#68BFA0", "#F5F8FA", "#C4D1DC", "#68BFA0", "#18232B", True), ("#691C1B", "#822524", "#EACA84", "#FFF8F0", "#EED1CC", "#EACA84", "#4E1211", True),
]
CLINICAL_PALETTES = [
    ("#12393B", "#1A4D50", "#E8C374", "#F7FAF8", "#C3DFDE", "#E8C374", "#102E30", True), ("#F6F1E7", "#ECE3D3", "#1C5D5B", "#1B282A", "#4F5E5F", "#1C5D5B", "#F8FBF9", False),
    ("#172C46", "#213D5F", "#72C6B7", "#F5F8FC", "#C5D6E8", "#72C6B7", "#112438", True), ("#F7EFE8", "#EDE0D4", "#A63834", "#241C1B", "#5E4E4B", "#A63834", "#FFF8F6", False),
    ("#1E382E", "#284B3E", "#E6B86E", "#F6F8F4", "#C6DDD2", "#E6B86E", "#162B23", True), ("#2A223A", "#392E4F", "#E8BE7B", "#FAF7FC", "#D6CBE6", "#E8BE7B", "#211A2E", True),
    ("#EEF3F4", "#DFE9EC", "#1F4B6E", "#182430", "#4B5D6E", "#1F4B6E", "#F7FAFC", False), ("#5E2226", "#782C31", "#F0CF92", "#FFF8F5", "#EED2CE", "#F0CF92", "#47171A", True),
    ("#F4ECDC", "#E7DAC1", "#8C4A22", "#241B14", "#5B4A3C", "#241B14", "#F8F1E3", False), ("#1E2E38", "#293F4C", "#F49E80", "#F5F8FA", "#C4D3DC", "#F49E80", "#16232B", True),
]

_USER_FONTS_DIR = Path.home() / "Library/Fonts"
FONT_BOLD_CANDIDATES = [(str(_USER_FONTS_DIR / "NotoSansCJKsc-Bold.otf"), 0), (str(_USER_FONTS_DIR / "NotoSansCJKsc-Medium.otf"), 0), (str(_USER_FONTS_DIR / "NotoSansCJKsc-Regular.otf"), 0), ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2), ("/System/Library/Fonts/PingFang.ttc", 2), ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0)]
FONT_SERIF_CANDIDATES = [(str(_USER_FONTS_DIR / "NotoSerifCJKsc-Bold.otf"), 0), (str(_USER_FONTS_DIR / "NotoSerifCJKsc-SemiBold.otf"), 0), (str(_USER_FONTS_DIR / "NotoSerifCJKsc-Regular.otf"), 0), ("/System/Library/Fonts/Supplemental/Songti.ttc", 1), ("/System/Library/Fonts/PingFang.ttc", 2), ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", 0)]
_CJK_FONT_CACHE: dict[tuple[int, bool, str], Any] = {}
_PEER_HASH_CACHE: dict[tuple[str, int, int], tuple[int, list[float]]] = {}

NO_SPLIT_WORDS = (
    "为什么", "为何", "如何", "怎么", "背后", "真名", "底牌", "密码", "破案记", "图书馆", "超音速", "人类学", "中世纪", "博物馆", "地中海", "青铜器", "印欧语", "古印欧语", "黑匣子", "罗塞塔", "美杜莎", "奥林匹斯", "格陵兰", "马王堆", "三星堆", "山海经", "农业软食", "智齿阻生", "尼伯龙根", "罗兰之歌", "格萨尔", "勃艮第", "摩诃婆罗多", "镀金痰盂", "前后台", "戈夫曼", "菜市场", "活化石", "脱口秀", "说书场", "红毯上", "金痰盂", "魔鬼的", "餐桌上",
    "BI-RADS", "TI-RADS", "幽门螺杆菌", "胃食管反流", "多囊卵巢", "腰椎间盘", "骨质疏松", "甘油三酯", "肿瘤标志物", "特应性皮炎", "玫瑰痤疮", "强直性脊柱炎", "红斑狼疮", "类风湿", "静脉曲张", "电子喉镜", "鼻内镜", "带状疱疹", "糖尿病", "高血压", "高血脂", "胆固醇", "冠心病", "心电图", "脑卒中", "甲状腺", "优甲乐", "乳腺结节", "肺结节", "胃肠镜", "脂肪肝", "转氨酶", "胆红素", "胆结石", "胰腺炎", "结直肠", "围绝经", "更年期", "颈椎病", "前列腺", "肾结石", "慢性肾病", "蛋白尿", "高尿酸", "白内障", "青光眼", "干眼症", "耳石症", "偏头痛", "鼻窦炎", "牙周炎", "种植牙", "胰岛素", "血常规", "螺内酯", "醛固酮", "肾上腺", "糖耐量", "甲减", "双相", "小剂量", "达标", "血脂", "血糖", "血压", "尿酸", "血钾", "肾素", "他汀", "痛风", "结节", "息肉", "骨龄", "英文", "科普", "同样", "达标线", "助眠药", "安眠药", "盲测", "双盲", "磁疗", "富兰克林", "拆穿", "跌倒", "防摔", "复核", "大脖子", "氟斑牙", "黄斑牙", "碘盐", "产房", "洗手", "药袋", "药盒", "剪散装", "定期随访", "造冰", "古冰窖",
)
BREAK_BEFORE_TOKENS = ("为什么", "为何", "如何", "怎么", "竟是", "竟然", "居然", "背后", "却是", "先看", "记住", "分清", "可能是", "可能", "加上", "先别", "千万", "不如", "对决")
BREAK_AFTER_CHARS, OPENING_PUNCT, CLOSING_PUNCT = set("的与和及或：:，、？?！!｜|"), set("“‘《（【([「『"), set("”’》）】)]」』，。、：:；;！!？?")
BRACKET_PAIRS: tuple[tuple[str, str], ...] = (("“", "”"), ("‘", "’"), ("《", "》"), ("（", "）"), ("【", "】"), ("「", "」"), ("『", "』"), ("(", ")"), ("[", "]"))
_CJK_CHAR_RE, _SNAKE_SLUG_RE, _EP_PREFIX_RE = re.compile(r"[\u4e00-\u9fff]"), re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$", re.I), re.compile(r"^(\d{1,2})_")
_TRAILING_DANGLING_PUNCT, _PILL_NATURAL_SEPS = "，、：:；;,·- ", frozenset("与、及和，·— ")
_SRT_TS_GUARD_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
_ELLIPSIS_STRIP_RE, _SEMANTIC_CLAUSE_SPLIT_RE = re.compile(r"(?:…+|\.{2,})+"), re.compile(r"[。！？!?；;｜|：:，,、]")
_CONTRAST_TOPIC_RE = re.compile(r"(?:vs|VS|对比|区别|真假|真相|误区|谣言|哪[个种条]|还是|别再|反常识|红黑榜|二选一|双面| opposite )", re.I)
_HIGHLIGHT_CUES = ("误区", "真相", "真案", "红线", "禁练", "别拖", "底牌", "反常识", "金标准", "信号", "密码", "禁忌", "死线", "凶手", "假货", "骗局", "关键", "核心", "自吸收", "别硬扛", "别硬抠", "别乱吃", "必看", "警惕", "先查")
_HIGHLIGHT_NUM_RE = re.compile(r"(?:\d+(?:\.\d+)?\s*(?:mmol/L|mg/dL|mmHg|μmol/L|mmol|厘米|毫米|分钟|小时|天|年|岁|倍|次|种|条|步|级|大|%)|[一二三四五六七八九十两]+\s*(?:条|个|种|步|级|大|年|月))")
_HIGHLIGHT_QUOTE_RE = re.compile(r"[“《「『]([^”》」』]{2,8})[”》」』]")
FORBIDDEN_COVER_CRAFT_JARGON_RE = re.compile(r"(?:2\.5\s*[dD]|立体剪纸(?:评书|脱口秀|茶楼讲古|科普|健康)?(?:剧场)?|剪纸(?:评书|科普)?剧场|手工剪纸|纸偶剧场|paper_theatre|papercut_theatre|重制版|净音重制)", re.I)


def _atomic_write_bytes(target: Path, payload: bytes, *, retries: int = 6) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    for att in range(retries):
        tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        try:
            with tmp.open("wb") as fh:
                fh.write(payload); fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, target); return hashlib.sha256(payload).hexdigest()
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            if att < retries - 1 and exc.errno in (errno.EBUSY, errno.EACCES, errno.EAGAIN):
                time.sleep(0.2 * (att + 1)); continue
            raise
    return hashlib.sha256(payload).hexdigest()


def read_image_dimensions_fast(path: Path | str) -> tuple[int, int] | None:
    """Dependency-free PNG/JPEG header parser returning `(width, height)`."""
    try:
        with Path(path).open("rb") as fh:
            head = fh.read(32)
            if len(head) >= 24 and head.startswith(b"\x89PNG\r\n\x1a\n"):
                w, h = struct.unpack(">II", head[16:24]); return (int(w), int(h))
            if len(head) >= 10 and head[:2] == b"\xff\xd8":
                fh.seek(2)
                sof_m = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
                while b := fh.read(1):
                    if b != b"\xff": continue
                    while b == b"\xff": b = fh.read(1)
                    if not b: return None
                    if (mk := b[0]) in (0xD8, 0xD9) or (0xD0 <= mk <= 0xD7): continue
                    lb = fh.read(2)
                    if len(lb) < 2 or (seg_len := struct.unpack(">H", lb)[0]) < 2: return None
                    if mk in sof_m:
                        sof = fh.read(5)
                        return None if len(sof) < 5 else (int(struct.unpack(">HH", sof[1:5])[1]), int(struct.unpack(">HH", sof[1:5])[0]))
                    fh.seek(seg_len - 2, os.SEEK_CUR)
    except OSError:
        return None
    return None


def has_verified_locked_cover(doc: dict[str, Any] | None) -> bool:
    if not isinstance(doc, dict) or str(doc.get("cover_edition") or "").strip() not in SUPPORTED_COVER_EDITIONS:
        return False
    f_csha = str((((doc.get("files") or {}).get("封面.jpg") or {}).get("sha256")) if isinstance(doc.get("files"), dict) else "").strip().lower()
    dims = doc.get("cover_dimensions")
    try:
        return len(f_csha) == 64 and f_csha == str(doc.get("cover_poster_sha256") or "").strip().lower() and isinstance(dims, (list, tuple)) and len(dims) == 2 and (int(dims[0]), int(dims[1])) == REQUIRED_COVER_DIMENSIONS
    except (TypeError, ValueError):
        return False


def _validate_timeline(times: list[tuple[float, float]], dur: float | None, kind: str, exp: float | None) -> tuple[bool, str]:
    if not times or (dur is not None and dur <= 5.0):
        return (False, f"empty_{kind}(n={len(times)},dur={dur})")
    if len(times) >= 4 and (uniq_s := len({round(t[0], 2) for t in times})) <= 2:
        return (False, f"collapsed_{kind}_timestamps(cues={len(times)},uniq={uniq_s})")
    if len(spans := [round(t[1] - t[0], 2) for t in times[:10]]) >= 6 and len(set(spans)) == 1 and spans[0] in (2.0, 2.5, 3.0, 3.2):
        return (False, f"uniform_bootstrap_skeleton_{kind}({spans[0]}s)")
    last_e = max(t[1] for t in times)
    if dur is not None and dur > 25.0 and (last_e < dur * 0.72 or last_e > dur + 3.0):
        return (False, f"cue_span_vs_score_dur_mismatch(last_cue={last_e:.2f},score_dur={dur:.2f})")
    if exp is not None and exp > 25.0:
        if kind == "score" and dur is not None and abs(dur - float(exp)) > 2.8:
            return (False, f"score_dur_vs_audio_dur_drift(score={dur:.2f},audio={exp:.2f})")
        if kind == "srt" and (last_e > float(exp) + 2.8 or last_e < float(exp) - 14.5):
            return (False, f"srt_duration_drift(last_srt={last_e:.2f}s,expected={exp:.2f}s)")
    return (True, "ok")


def validate_score_doc_aligned(score_doc: dict[str, Any] | None, expected_duration_sec: float | None = None) -> tuple[bool, str]:
    if not isinstance(score_doc, dict):
        return (False, "invalid_score_doc")
    return _validate_timeline([(round(float(c.get("start") or 0.0), 2), round(float(c.get("end") or 0.0), 2)) for c in (score_doc.get("cues") or [])], float(score_doc.get("duration") or 0.0), "score", expected_duration_sec)


def validate_srt_timing_aligned(srt_path: Path | str, expected_duration_sec: float | None = None) -> tuple[bool, str]:
    if not (p := Path(srt_path)).is_file():
        return (False, f"missing_srt:{p.name}")
    try:
        raw = p.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return (False, f"unreadable_srt:{exc.errno}")
    return _validate_timeline([(int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + int(m[4]) / 1000.0, int(m[5]) * 3600 + int(m[6]) * 60 + int(m[7]) + int(m[8]) / 1000.0) for m in _SRT_TS_GUARD_RE.finditer(raw)], None, "srt", expected_duration_sec)


def load_cjk_font(size: int, *, serif: bool = False, weight: str = "medium") -> Any:
    if ImageFont is None:
        return None
    key = (int(size), bool(serif), w := (weight or "medium").strip().lower())
    if key in _CJK_FONT_CACHE:
        return _CJK_FONT_CACHE[key]
    if serif:
        names, base_c = {"bold": ("NotoSerifCJKsc-Bold.otf", "NotoSerifCJKsc-SemiBold.otf", "NotoSerifCJKsc-Regular.otf"), "semibold": ("NotoSerifCJKsc-SemiBold.otf", "NotoSerifCJKsc-Bold.otf", "NotoSerifCJKsc-Regular.otf")}.get(w, ("NotoSerifCJKsc-Medium.otf", "NotoSerifCJKsc-Regular.otf", "NotoSerifCJKsc-SemiBold.otf")), FONT_SERIF_CANDIDATES
    else:
        names, base_c = {"bold": ("NotoSansCJKsc-Bold.otf", "NotoSansCJKsc-Medium.otf", "NotoSansCJKsc-Regular.otf"), "regular": ("NotoSansCJKsc-Regular.otf", "NotoSansCJKsc-Medium.otf")}.get(w, ("NotoSansCJKsc-Medium.otf", "NotoSansCJKsc-Regular.otf", "NotoSansCJKsc-Bold.otf")), FONT_BOLD_CANDIDATES
    for fp, idx in [(str(_USER_FONTS_DIR / n), 0) for n in names] + base_c:
        if Path(fp).is_file():
            for kw in ({"size": key[0], "index": idx}, {"size": key[0]}):
                try:
                    return _CJK_FONT_CACHE.setdefault(key, ImageFont.truetype(fp, **kw))
                except Exception:
                    continue
    try:
        return _CJK_FONT_CACHE.setdefault(key, ImageFont.load_default(size=key[0]))
    except TypeError:
        return _CJK_FONT_CACHE.setdefault(key, ImageFont.load_default())


_load_font = lambda size, serif=False, weight=None: load_cjk_font(size, serif=serif, weight=weight or ("bold" if serif else "medium"))
_text_size = lambda draw, text, font: (int((bb := draw.textbbox((0, 0), text, font=font))[2] - bb[0]), int(bb[3] - bb[1]), (int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3])))
_hex_rgb = lambda h: (int((c := h.lstrip("#"))[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
_hex_rgba = lambda h, alpha=255: (*_hex_rgb(h), alpha)
_display_units = lambda s: sum(0.54 if ch.isascii() else 1.0 for ch in s)
_unbalanced_brackets = lambda t: [(op, cl) for op, cl in BRACKET_PAIRS if t.count(op) > t.count(cl)]


def relative_luminance_rgb(rgb: tuple[int, int, int] | list[int]) -> float:
    vals = [(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4) for c in (max(0.0, min(1.0, float(ch) / 255.0)) for ch in rgb[:3])]
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def wcag_contrast_ratio(rgb1: tuple[int, int, int] | list[int], rgb2: tuple[int, int, int] | list[int]) -> float:
    l1, l2 = relative_luminance_rgb(rgb1), relative_luminance_rgb(rgb2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def ensure_wcag_accent_color(acc_hex: str, bg_rgb: tuple[int, int, int], *, fallback_fg_hex: str, min_ratio: float = 4.5) -> tuple[int, int, int]:
    if wcag_contrast_ratio(rgb := _hex_rgb(acc_hex), bg_rgb) >= min_ratio:
        return rgb
    target = (255, 250, 240) if relative_luminance_rgb(bg_rgb) < 0.35 else (28, 22, 18)
    for step in range(1, 11):
        cand = tuple(int(round(rgb[i] + (target[i] - rgb[i]) * (step / 10.0))) for i in range(3))
        if wcag_contrast_ratio(cand, bg_rgb) >= min_ratio:
            return cand  # type: ignore[return-value]
    return _hex_rgb(fallback_fg_hex)


@lru_cache(maxsize=512)
def measure_cutout_luminance(img_path_str: str) -> dict[str, float]:
    if Image is None or not (p := Path(img_path_str)).is_file():
        return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}
    try:
        import numpy as np
        with Image.open(p) as raw:
            im = raw.convert("RGBA"); im.thumbnail((160, 160), Image.Resampling.BILINEAR); arr = np.asarray(im, dtype=np.float32)
        if not np.any(mask := arr[..., 3] >= 40):
            return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}
        px = arr[mask, :3] / 255.0
        lin = np.where(px <= 0.03928, px / 12.92, ((px + 0.055) / 1.055) ** 2.4)
        lum, cmax, cmin = 0.2126 * lin[:, 0] + 0.7152 * lin[:, 1] + 0.0722 * lin[:, 2], px.max(axis=1), px.min(axis=1)
        return {"mean_luma": round(float(lum.mean()), 4), "median_luma": round(float(np.median(lum)), 4), "sat_mean": round(float(np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0).mean()), 4)}
    except Exception:
        return {"mean_luma": 0.5, "median_luma": 0.5, "sat_mean": 0.2}


@lru_cache(maxsize=6)
def _get_paper_grain_overlay(w: int, h: int, alpha: int = 12) -> Any:
    import numpy as np
    n_u8 = np.asarray(Image.fromarray(np.random.default_rng(20261226).normal(128.0, 42.0, (h // 2, w // 2)).clip(0, 255).astype(np.uint8), "L").resize((w, h), Image.Resampling.BILINEAR))
    g = np.zeros((h, w, 4), dtype=np.uint8)
    g[..., 0], g[..., 1], g[..., 2], g[..., 3] = np.clip(n_u8.astype(np.int16) + 8, 0, 255).astype(np.uint8), n_u8, np.clip(n_u8.astype(np.int16) - 10, 0, 255).astype(np.uint8), int(max(0, min(32, alpha)))
    return Image.fromarray(g, "RGBA")


def _normalize_cjk_spacing(s: str) -> str:
    txt = re.sub(r"\s+", " ", str(s or "").strip())
    return re.sub(r"\s*([：:，、；;！？!?])\s*", r"\1", re.sub(r"([》”」』）])\s+([\u4e00-\u9fff])", r"\1\2", re.sub(r"([\u4e00-\u9fff])\s+([《“「『（])", r"\1\2", txt))).strip()


def _close_unbalanced_brackets(text: str) -> str:
    stack, open_m, close_s = [], dict(BRACKET_PAIRS), {cl for _, cl in BRACKET_PAIRS}
    for ch in text:
        if ch in open_m: stack.append(open_m[ch])
        elif ch in close_s and stack and stack[-1] == ch: stack.pop()
    return text + "".join(reversed(stack))


@lru_cache(maxsize=512)
def _cjk_word_spans(text: str) -> tuple[tuple[int, int], ...]:
    if not text:
        return ()
    try:
        import jieba; jieba.setLogLevel(30)  # type: ignore[import-untyped]
        return tuple((int(s), int(e)) for _w, s, e in jieba.tokenize(text, HMM=False) if e - s >= 2)
    except Exception:
        return ()


def _violates_word_or_quote_boundary(text: str, cut: int) -> bool:
    if cut <= 0 or cut >= len(text) or text[cut - 1] in OPENING_PUNCT or text[cut] in CLOSING_PUNCT:
        return True
    if any(m.start() < cut < m.end() for m in re.finditer(r"[“《「『][^”》」』]{1,8}[”》」』]", text)) or any(ws < cut < we for ws, we in _cjk_word_spans(text)):
        return True
    if any(idx < cut < idx + len(w) for w in NO_SPLIT_WORDS for idx in (m.start() for m in re.finditer(re.escape(w), text))):
        return True
    a, b = text[cut - 1], text[cut]
    return a.isascii() and (a.isalnum() or a in "-./") and b.isascii() and (b.isalnum() or b in "-./")


def _truncate_series_on_boundary(text: str, max_units: float, *, min_units: float = 6.0) -> str:
    if not text or _display_units(text) <= max_units:
        return text
    best_sep, acc = -1, 0.0
    for idx, ch in enumerate(text):
        if idx > 0 and ch in _PILL_NATURAL_SEPS and min_units <= acc <= max_units: best_sep = idx
        if (acc := acc + _display_units(ch)) > max_units: break
    if best_sep > 0 and (cand := text[:best_sep].rstrip("与、及和的，·— ")):
        return cand
    hi, acc = 0, 0.0
    for ch in text:
        if acc + _display_units(ch) > max_units - 0.5: break
        acc += _display_units(ch); hi += 1
    if hi <= 1:
        return text[:1]
    return next((c for cut in range(hi, max(1, int(hi * 0.5)) - 1, -1) if not _violates_word_or_quote_boundary(text, cut) and (c := text[:cut].rstrip("与、及和的，·— "))), text[:hi].rstrip("与、及和的，·— ") or text[:hi])


def clean_series_short(series_name: str) -> str:
    s = re.sub(r"_(?:papercut_theatre|paper_theatre|papercut|en_s0\d+|s0\d+)$", "", re.sub(r"（.*?）|\(.*?\)", "", re.sub(r"（英文双语版）|（英文版）|\(English.*?\)", "", str(series_name or "")).strip().split("：")[0].split(":")[0].strip().strip("《》")).strip())
    return s if _display_units(s) <= 16.5 else _truncate_series_on_boundary(s, 16.5, min_units=6.0)


def distill_mobile_cover_hook(headline: str, subtitle: str, *, max_units: float = 15.0) -> tuple[str, str]:
    hook, sub = _normalize_cjk_spacing(headline), _normalize_cjk_spacing(subtitle)
    orig = hook
    if (m_ep := re.match(r"^([\u4e00-\u9fffA-Za-z·]{2,10}\s*(?:第?\s*\d{1,3}\s*[集期话]?))\s*[：:｜|]\s*(.+)$", hook)) and (rest := m_ep.group(2).strip(_TRAILING_DANGLING_PUNCT)) and _display_units(rest) >= 4.0:
        hook, sub = rest, ("" if sub == orig else sub)
        if _display_units(hook) <= max_units:
            return _close_unbalanced_brackets(hook), _close_unbalanced_brackets(sub)
    if _display_units(hook) <= max_units:
        return hook, sub
    for m in re.finditer(r"[，,：:｜|]", hook):
        left, right = hook[:m.start()].strip(_TRAILING_DANGLING_PUNCT), hook[m.end():].strip(_TRAILING_DANGLING_PUNCT)
        if left and right and right.endswith(("？", "?", "！", "!")) and 5.5 <= _display_units(right) <= max_units + 1.0:
            return _close_unbalanced_brackets(right), _close_unbalanced_brackets(sub if (sub and sub != hook and right not in sub) else left)
    for m in re.finditer(r"[？?！!：:｜|，,]", hook):
        left, right = hook[:m.start() + (1 if m.group(0) in "？?！!" else 0)].strip(_TRAILING_DANGLING_PUNCT), hook[m.end():].strip(_TRAILING_DANGLING_PUNCT)
        if 5.5 <= _display_units(left) <= max_units and right:
            return _close_unbalanced_brackets(left), _close_unbalanced_brackets(sub if (sub and sub != hook and left not in sub) else (right or sub))
        if m.group(0) in "：:｜|" and 5.5 <= _display_units(right) <= max_units:
            return _close_unbalanced_brackets(right), _close_unbalanced_brackets(sub if (sub and sub != hook and right not in sub) else (left or sub))
    return hook, sub


def extract_highlight_terms(headline: str, *, explicit_terms: list[str] | None = None, max_terms: int = 2) -> list[str]:
    text, picks = str(headline or "").strip(), []
    for it in ((str(t or "").strip() for t in (explicit_terms or ())), (m.group(0).strip() for m in _HIGHLIGHT_NUM_RE.finditer(text)), (m.group(1).strip() for m in _HIGHLIGHT_QUOTE_RE.finditer(text) if 2 <= len(m.group(1).strip()) <= 6), (c for c in _HIGHLIGHT_CUES if c in text)):
        for tok in it:
            if text and len(tok) >= (1 if explicit_terms else 2) and tok in text and tok != text and tok not in picks:
                picks.append(tok)
                if len(picks) >= max_terms: return picks
    return picks


def _draw_rich_headline_line(draw: Any, text_x: int, cur_y: int, line: str, font: Any, fg_rgba: tuple[int, int, int, int], acc_rgba: tuple[int, int, int, int], highlight_terms: list[str], *, is_dark: bool, shadow_alpha: int = 128, underline_highlight: bool = False) -> tuple[int, int, int, int]:
    marks = [False] * len(line)
    for term in highlight_terms:
        if term and term != line and (idx := line.find(term)) >= 0:
            for i in range(idx, min(len(line), idx + len(term))): marks[i] = True
    full_w, full_h, fb = _text_size(draw, line, font)
    ox, oy = text_x - fb[0], cur_y - fb[1]
    if not any(marks):
        if is_dark and shadow_alpha > 0: draw.text((ox + 2, oy + 3), line, font=font, fill=(0, 0, 0, shadow_alpha))
        draw.text((ox, oy), line, font=font, fill=fg_rgba); return (text_x, cur_y, text_x + full_w, cur_y + full_h)
    i, prefix = 0, ""
    while i < len(line):
        flag, j = marks[i], i + 1
        while j < len(line) and marks[j] == flag: j += 1
        seg, sx = line[i:j], ox + (int(round(draw.textlength(prefix, font=font))) if prefix else 0)
        if is_dark and shadow_alpha > 0: draw.text((sx + 2, oy + 3), seg, font=font, fill=(0, 0, 0, shadow_alpha))
        draw.text((sx, oy), seg, font=font, fill=(acc_rgba if flag else fg_rgba))
        if flag and underline_highlight:
            draw.rounded_rectangle((sx + fb[0], cur_y + full_h + 4, sx + fb[0] + int(round(draw.textlength(seg, font=font))), cur_y + full_h + 9), radius=2, fill=acc_rgba)
        prefix += seg; i = j
    return (text_x, cur_y, text_x + full_w, cur_y + full_h)


def _sample_region_median_rgb(canvas: Any, box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    import numpy as np
    w, h = canvas.size
    x0, y0 = max(0, min(w - 1, int(box[0]))), max(0, min(h - 1, int(box[1])))
    med = np.median(np.asarray(canvas.crop((x0, y0, max(x0 + 1, min(w, int(box[2]))), max(y0 + 1, min(h, int(box[3]))))).convert("RGB"), dtype=np.float32).reshape(-1, 3), axis=0)
    return (int(round(med[0])), int(round(med[1])), int(round(med[2])))


def score_candidate_with_priors(priors: dict[str, Any] | None, *, template_family: str, layout_mode: int, is_dark: bool, palette_index: int, headline_units: float) -> float:
    buckets = (priors.get("buckets") if isinstance(priors, dict) else None) or {}
    if not isinstance(buckets, dict) or not buckets:
        return 0.0
    hl_b, total = ("short_<=12" if headline_units <= 12.0 else ("mid_13_18" if headline_units <= 18.0 else "long_>18")), 0.0
    for gk, vk, w in (("template_family", template_family, 0.40), ("polarity", "dark" if is_dark else "light", 0.25), ("layout_mode", f"lm{layout_mode}", 0.15), ("palette_id", f"pal{palette_index}", 0.10), ("headline_len", hl_b, 0.10)):
        if isinstance(grp := buckets.get(gk), dict):
            total += w * float(grp[vk].get("bonus") or 0.0) if isinstance(grp.get(vk), dict) else (w * float(grp["_unseen_ucb"]) if grp.get("_unseen_ucb") is not None else 0.0)
    return max(-0.25, min(0.25, round(total, 4)))


def split_chinese_two_lines_smart(hook: str) -> list[str]:
    text = _normalize_cjk_spacing(hook)
    if not text or len(text) <= 8:
        return [text] if text else []
    n, mid, min_s = len(text), len(text) / 2.0, max(3, int(len(text) * 0.22))
    best_p = best_sp = None
    for idx, ch in enumerate(text):
        if ch in "？?！!" and max(3, int(n * 0.25)) <= idx <= n - 3 and (best_sp is None or abs(idx - mid) < abs(best_sp - mid)): best_sp = idx
        elif ch in "，、：:｜| " and min_s <= idx <= n - min_s - 1 and (best_p is None or abs(idx - mid) < abs(best_p - mid)): best_p = idx
    if (chosen := best_sp if best_sp is not None else best_p) is not None:
        l1, l2 = text[:chosen + (1 if text[chosen] in "？?！!" else 0)].strip("，、：:｜| "), text[chosen + 1:].strip("，、：:｜| ")
        if l1 and l2: return [l1, l2]
    lo, hi = max(2, int(n * 0.28)), min(n - 2, int(n * 0.74) + 1)
    best_cut = max(range(*((lo, hi) if lo < hi else (1, n))), key=lambda c: -abs(c - mid) * 1.8 - (30.0 if _violates_word_or_quote_boundary(text, c) else 0.0) + sum(9.0 for t in BREAK_BEFORE_TOKENS if text[c:].startswith(t)) + (-5.5 if text[c - 1] in "与和及或" else (6.5 if text[c - 1] in BREAK_AFTER_CHARS else 0.0)) + (3.0 if text[c:c + 1] in "与和及或" and len(text[c:]) >= 3 else 0.0))
    return [p for p in (text[:best_cut].strip(), text[best_cut:].strip()) if p]


def _wrap_text_lines_balanced(draw: Any, text: str, font: Any, max_w: int, *, max_lines: int = 2, prefer_single: bool = False) -> tuple[list[str], bool]:
    clean = _normalize_cjk_spacing(text)
    if not clean: return [], True
    w0 = _text_size(draw, clean, font)[0]
    if (prefer_single and w0 <= max_w) or max_lines == 1: return [clean], w0 <= max_w
    if w0 <= max_w and len(clean) <= 10: return [clean], True
    if len(two := split_chinese_two_lines_smart(clean)) == 2 and all(_text_size(draw, ln, font)[0] <= max_w for ln in two): return two, True
    if w0 <= max_w: return [clean], True
    lines, rem = [], clean
    while rem:
        if _text_size(draw, rem, font)[0] <= max_w: lines.append(rem); break
        if len(lines) + 1 >= max_lines: return [*lines, rem], False
        if (hi := max((i for i in range(1, len(rem) + 1) if _text_size(draw, rem[:i], font)[0] <= max_w), default=0)) <= 1: return [rem], False
        bc = max(range(hi, max(2, int(hi * 0.52)) - 1, -1), key=lambda c: -(hi - c) * 1.15 - (28.0 if _violates_word_or_quote_boundary(rem, c) else 0.0) + (10.0 if rem[c - 1] in "，、：:；;！？!?｜| " else (-5.5 if rem[c - 1] in "与和及或" else (4.5 if rem[c - 1] in BREAK_AFTER_CHARS else 0.0))) + sum(7.0 for t in BREAK_BEFORE_TOKENS if rem[c:].startswith(t)))
        lines.append(rem[:bc].rstrip() or rem[:hi]); rem = (rem[bc:] if rem[:bc].rstrip() else rem[hi:]).lstrip()
    return lines, len(lines) <= max_lines and all(_text_size(draw, ln, font)[0] <= max_w for ln in lines)


def wrap_subtitle_lossless(draw: Any, sub_raw: str, font: Any, max_w: int) -> list[str]:
    text = _normalize_cjk_spacing(sub_raw)
    if not text or _text_size(draw, text, font)[0] <= max_w: return [text] if text else []
    bal, ok = _wrap_text_lines_balanced(draw, text, font, max_w, max_lines=2)
    if ok and len(bal) == 2 and _display_units(bal[-1]) >= 4.0: return bal
    soft = lambda s: re.sub(r"[，、：:｜|\s]+", "", s)
    lines = [ln.strip() for ln in split_chinese_two_lines_smart(text) if ln.strip()]
    if len(lines) == 2 and soft("".join(lines)) == soft(text) and _display_units(lines[-1]) >= 4.0 and all(_text_size(draw, ln, font)[0] <= max_w for ln in lines): return lines
    out, rem = [], text
    while rem:
        if _text_size(draw, rem, font)[0] <= max_w: out.append(rem.strip()); break
        if (hi := max((i for i in range(1, len(rem) + 1) if _text_size(draw, rem[:i], font)[0] <= max_w), default=0)) <= 1:
            out.append(rem[:1]); rem = rem[1:].lstrip(); continue
        if hi < len(rem) and rem[hi] in CLOSING_PUNCT and _text_size(draw, rem[:hi + 1], font)[0] <= max_w + 8: hi += 1
        cut = next((c for c in range(hi, max(2, int(hi * 0.55)) - 1, -1) if not _violates_word_or_quote_boundary(rem, c)), hi)
        out.append(rem[:cut].rstrip() or rem[:hi].rstrip()); rem = (rem[cut:] if rem[:cut].rstrip() else rem[hi:]).lstrip()
    out = [ln for ln in out if ln]
    if len(out) >= 2 and _display_units(out[-1]) <= 3.5 and len(out[-2]) >= 8:
        for sh in (4, 3, 5, 2, 6):
            if (cut := len(out[-2]) - sh) >= 4 and not _violates_word_or_quote_boundary(out[-2], cut) and _text_size(draw, out[-2][cut:] + out[-1], font)[0] <= max_w:
                out[-2], out[-1] = out[-2][:cut].rstrip(), out[-2][cut:] + out[-1]; break
    return out


def distill_subtitle_semantic_clauses(draw: Any, text: str, font: Any, max_w: int, max_lines: int, *, avoid_text: str = "") -> list[str]:
    clean = _normalize_cjk_spacing(_ELLIPSIS_STRIP_RE.sub("", str(text or ""))).strip(_TRAILING_DANGLING_PUNCT)
    if not clean: return []
    avoid_norm = _normalize_cjk_spacing(avoid_text)
    fl, fok = _wrap_text_lines_balanced(draw, clean, font, max_w, max_lines=max_lines, prefer_single=(max_lines == 1))
    if fok and fl and not any("…" in ln or "..." in ln for ln in fl): return fl
    cands: list[str] = []
    for pos in reversed([m.start() for m in re.finditer(r"[：:；;｜|。！？!?，,、]", clean)]):
        if (p := _close_unbalanced_brackets(clean[:pos + (1 if clean[pos] in "！？!?" else 0)].strip(_TRAILING_DANGLING_PUNCT))) and _display_units(p) >= 4.5 and p != avoid_norm and p not in cands: cands.append(p)
    valid = [c for seg in _SEMANTIC_CLAUSE_SPLIT_RE.split(clean) if (c := _close_unbalanced_brackets(seg.strip(_TRAILING_DANGLING_PUNCT))) and _display_units(c) >= 4.5 and c != avoid_norm and not _unbalanced_brackets(c)]
    for c in [x for x in valid if any(q in x for q in ("“", "《", "「", "『"))] + valid:
        if c not in cands: cands.append(c)
    if not cands:
        for pos in range(len(clean) - 1, 4, -1):
            if not _violates_word_or_quote_boundary(clean, pos) and clean[pos - 1] not in "的与和及或在于对把被让给向从" and (c := _close_unbalanced_brackets(clean[:pos].strip(_TRAILING_DANGLING_PUNCT))) and _display_units(c) >= 4.5 and c != avoid_norm: cands.append(c)
    for cand in cands:
        if "…" not in cand and "..." not in cand:
            lines, ok = _wrap_text_lines_balanced(draw, cand, font, max_w, max_lines=max_lines, prefer_single=(max_lines == 1))
            if ok and lines and not any("…" in ln or "..." in ln for ln in lines): return lines
    return []


_graceful_clause_ellipsis = lambda draw, text, font, max_w, max_lines: distill_subtitle_semantic_clauses(draw, text, font, max_w, max_lines)


def _prepare_headline_and_subtitle(*, xhs_title: str, full_title: str, subtitle_text: str, episode_id: str) -> tuple[str, str]:
    rx, rf = _normalize_cjk_spacing(re.sub(r"^\d{1,2}[_\-\s·：:]+", "", str(xhs_title or ""))), _normalize_cjk_spacing(re.sub(r"^\d{1,2}[_\-\s·：:]+", "", str(full_title or "")))
    hook, sub = (rx or rf or episode_id or "核心拆解").strip("。.,，；;：:！! ") or "核心拆解", _normalize_cjk_spacing(str(subtitle_text or "")) or (rf if rf and rf != rx else "")
    if m_col := re.search(r"[：:]", hook):
        left, right = hook[:m_col.start()].strip(_TRAILING_DANGLING_PUNCT), hook[m_col.end():].strip(_TRAILING_DANGLING_PUNCT)
        if left and right and len(right) >= 4 and re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{2,10}\s*(?:第?\s*\d{1,3}\s*[集期话]?)", left): hook, sub = right, ("" if sub == rx else sub)
        elif len(hook) > 18 and left and right and len(left) >= 6: hook, sub = left, (right if not sub or sub in (rx, rf) else sub)
    hook = _ELLIPSIS_STRIP_RE.sub("", hook).rstrip("，、：:；;,·- ").strip() or "核心拆解"
    sub_n = _ELLIPSIS_STRIP_RE.sub("", sub).rstrip("，、：:；;,·- 。").strip()
    if not sub_n or sub_n == hook: sub_n = rf.rstrip("，、：:；;,·- 。").strip() if (rf and rf != hook) else ""
    if sub_n.startswith(hook): sub_n = tail if len(tail := sub_n[len(hook):].lstrip("，、：:；;,·- ｜|").strip()) >= 4 else ""
    elif "：" in sub_n and sub_n.split("：", 1)[0].strip() in hook and len(tail := sub_n.split("：", 1)[1].strip()) >= 4: sub_n = tail
    if sub_n == hook or (sub_n and _SNAKE_SLUG_RE.fullmatch(re.sub(r"^\d{1,2}_", "", sub_n))): sub_n = ""
    return (_close_unbalanced_brackets(hook) if _unbalanced_brackets(hook) else hook, _close_unbalanced_brackets(sub_n) if (sub_n and _unbalanced_brackets(sub_n)) else sub_n)


def prepare_diecut_sticker(img_path: Path, max_box: int) -> Any:
    im = Image.open(img_path).convert("RGBA")
    if bbox := im.getchannel("A").getbbox(): im = im.crop(bbox)
    sc = min(max_box / max(im.size[0], 1), max_box / max(im.size[1], 1))
    im = im.resize((max(1, int(round(im.size[0] * sc))), max(1, int(round(im.size[1] * sc)))), Image.Resampling.LANCZOS)
    pad, cw, ch = 52, im.size[0] + 104, im.size[1] + 104
    canvas, alpha, s_src, r_src = Image.new("RGBA", (cw, ch), (0, 0, 0, 0)), im.getchannel("A"), Image.new("L", (cw, ch), 0), Image.new("L", (cw, ch), 0)
    s_src.paste(alpha, (pad + 7, pad + 13)); r_src.paste(alpha, (pad, pad))
    sh = Image.new("RGBA", (cw, ch), (12, 14, 18, 255)); sh.putalpha(s_src.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(11)).point(lambda a: (a * 142) // 255))
    rim = Image.new("RGBA", (cw, ch), (250, 244, 232, 255)); rim.putalpha(r_src.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(1.2)).point(lambda a: (a * 248) // 255))
    canvas.alpha_composite(sh, (0, 0)); canvas.alpha_composite(rim, (0, 0)); canvas.alpha_composite(im, (pad, pad))
    return canvas


def compute_cover_dhash(img_or_path: Any) -> int:
    if Image is None: raise RuntimeError("Pillow is required for compute_cover_dhash")
    im = Image.open(img_or_path) if isinstance(img_or_path, (str, Path)) else img_or_path
    px = list(im.convert("L").resize((9, 8), Image.Resampling.BILINEAR).tobytes())
    if isinstance(img_or_path, (str, Path)): im.close()
    bits = 0
    for y in range(8):
        for x in range(8): bits = (bits << 1) | (1 if px[y * 9 + x + 1] > px[y * 9 + x] else 0)
    return bits


dhash_hamming = lambda a, b: (int(a) ^ int(b)).bit_count()
cosine_similarity = lambda a, b: float(sum(x * y for x, y in zip(a, b)))


def compute_cover_rgb_vec(img_or_path: Any) -> list[float]:
    if Image is None: raise RuntimeError("Pillow is required for compute_cover_rgb_vec")
    im = Image.open(img_or_path) if isinstance(img_or_path, (str, Path)) else img_or_path
    raw = im.convert("RGB").resize((32, 24), Image.Resampling.BILINEAR).tobytes()
    if isinstance(img_or_path, (str, Path)): im.close()
    norm = sum(b * b for b in raw) ** 0.5
    return [0.0] * len(raw) if norm <= 1e-9 else [b / norm for b in raw]


def _load_peer_hashes_cached(paths: list[Path | str] | None, seen: set[Path], out_res: Path | None) -> list[tuple[str, int, list[float]]]:
    loaded = []
    for pp in (Path(x) for x in paths or ()):
        try:
            if not pp.is_file() or (out_res is not None and (pr := pp.resolve()) == out_res) or (pr := pp.resolve()) in seen: continue
            seen.add(pr); st = pr.stat(); ck = (str(pr), int(st.st_mtime_ns), int(st.st_size))
            if ck not in _PEER_HASH_CACHE:
                if len(_PEER_HASH_CACHE) > 2048: _PEER_HASH_CACHE.clear()
                _PEER_HASH_CACHE[ck] = (compute_cover_dhash(pp), compute_cover_rgb_vec(pp))
            loaded.append((str(pp), *_PEER_HASH_CACHE[ck]))
        except OSError: continue
    return loaded


def audit_cover_visual_uniqueness(cover_path: Path | str, peer_cover_paths: list[Path | str], *, min_dhash_dist: int = 16, max_cos_sim: float = 0.90) -> dict[str, Any]:
    cp = Path(cover_path); dh, vec = compute_cover_dhash(cp), compute_cover_rgb_vec(cp)
    peers = _load_peer_hashes_cached(peer_cover_paths, set(), cp.resolve() if cp.exists() else None)
    min_d, max_c, closest = 64, 0.0, ""
    for ps, pdh, pv in peers:
        if (d := dhash_hamming(dh, pdh)) < min_d: min_d, closest = d, ps
        max_c = max(max_c, cosine_similarity(vec, pv))
    return {"ok": not peers or (min_d >= min_dhash_dist and max_c < max_cos_sim), "peer_count": len(peers), "min_dhash_dist": min_d if peers else 64, "max_cos_sim": round(max_c, 4) if peers else 0.0, "closest_peer": closest}


def _draw_archival_grid(draw: Any, box: tuple[int, int, int, int], line_rgba: tuple[int, int, int, int], *, step: int = 48, margin: int = 24) -> None:
    x0, y0, x1, y1 = box
    for x in range(x0 + step, x1, step):
        if x0 + margin <= x <= x1 - margin: draw.line([(x, y0 + margin), (x, y1 - margin)], fill=line_rgba, width=1)
    for y in range(y0 + step, y1, step):
        if y0 + margin <= y <= y1 - margin: draw.line([(x0 + margin, y), (x1 - margin, y)], fill=line_rgba, width=1)


def _draw_corner_brackets(draw: Any, box: tuple[int, int, int, int], color_rgba: tuple[int, int, int, int], *, arm: int = 26, width: int = 3) -> None:
    x0, y0, x1, y1 = box
    for cx, cy, dx, dy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        draw.line([(cx, cy), (cx + dx * arm, cy)], fill=color_rgba, width=width); draw.line([(cx, cy), (cx, cy + dy * arm)], fill=color_rgba, width=width)


_box_intersects = lambda a, b, pad=0: not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _fit_sticker_to_zone(st: Any, zw: int, zh: int) -> Any:
    if st.width <= zw and st.height <= zh: return st
    r = min(zw / max(st.width, 1), zh / max(st.height, 1))
    return st.resize((max(1, int(st.width * r)), max(1, int(st.height * r))), Image.Resampling.LANCZOS)


def _visible_sticker_bbox_on_canvas(st: Any, x: int, y: int) -> tuple[int, int, int, int]:
    return (x + ab[0], y + ab[1], x + ab[2], y + ab[3]) if (ab := st.getchannel("A").point(lambda a: 255 if a > 24 else 0).getbbox()) else (x, y, x + st.width, y + st.height)


def _verify_layout_bounds(*, text_safe_zone: tuple[int, int, int, int], pill_box: tuple[int, int, int, int], head_boxes: list[tuple[int, int, int, int]], sub_boxes: list[tuple[int, int, int, int]], sig_box: tuple[int, int, int, int], sticker_boxes: list[tuple[int, int, int, int]], divider_coord: tuple[str, int] | None, rendered_lines: list[str], is_horizontal: bool, bg_snapshot: Any = None, text_fg_colors: dict[str, tuple[int, int, int]] | None = None, head_font_size: int = 64, fg_bg_luma_delta: float | None = None, enforce_wcag: bool = True) -> dict[str, Any]:
    issues, (sx0, sy0, sx1, sy1) = [], text_safe_zone
    named = [("pill", pill_box), *(("head", b) for b in head_boxes), *(("sub", b) for b in sub_boxes), ("sig", sig_box)]
    for name, b in named:
        if b[0] < sx0 - 2 or b[1] < sy0 - 2 or b[2] > sx1 + 2 or b[3] > sy1 + 2: issues.append(f"{name}_out_of_safe_zone:{b}_vs_{text_safe_zone}")
        if divider_coord is not None:
            axis, pos = divider_coord; lo_e, hi_e = (b[0], b[2]) if axis == "x" else (b[1], b[3])
            if (pos - 14 < hi_e <= pos + 14) or (pos - 14 <= lo_e < pos + 14) or (lo_e < pos < hi_e): issues.append(f"{name}_too_close_to_{axis}divider:{b}_{axis}={pos}")
    if _box_intersects(pill_box, sig_box, 12 if is_horizontal else 6): issues.append(f"pill_overlaps_sig:{pill_box}_vs_{sig_box}")
    for hb in head_boxes:
        if _box_intersects(pill_box, hb, 4): issues.append(f"pill_overlaps_head:{pill_box}_vs_{hb}")
        if _box_intersects(hb, sig_box, 6): issues.append(f"head_overlaps_sig:{hb}_vs_{sig_box}")
    for sb in sub_boxes:
        if _box_intersects(sb, sig_box, 6): issues.append(f"sub_overlaps_sig:{sb}_vs_{sig_box}")
        issues.extend(f"head_overlaps_sub:{hb}_vs_{sb}" for hb in head_boxes if _box_intersects(hb, sb, 2))
    issues.extend(f"{name}_overlaps_sticker:{tb}_vs_{stb}" for stb in sticker_boxes for name, tb in named if _box_intersects(tb, stb, 4))
    hl, sl = rendered_lines[1:1 + len(head_boxes)], rendered_lines[1 + len(head_boxes):1 + len(head_boxes) + len(sub_boxes)]
    issues.extend(f"dangling_punct:{cl}" for ln in ((rendered_lines[0] if rendered_lines else ""), (hl[-1] if hl else ""), (sl[-1] if sl else "")) if (cl := ln.strip()) and cl.endswith(("：", ":", "，", ",")))
    jh, js = "".join(hl), "".join(sl)
    for cond, msg in (("…" in jh or "..." in jh, f"headline_ellipsis_truncated:{jh}"), ("…" in js or "..." in js, f"subtitle_ellipsis_truncated:{js}"), (_unbalanced_brackets(jh), f"unbalanced_head_brackets:{jh}"), (_unbalanced_brackets(js), f"unbalanced_sub_brackets:{js}")):
        if cond: issues.append(msg)
    wcag_d, wcag_min = {}, None
    if bg_snapshot is not None and isinstance(text_fg_colors, dict):
        if "pill_fg" in text_fg_colors and "pill_bg" in text_fg_colors: wcag_d["pill"] = round(wcag_contrast_ratio(text_fg_colors["pill_fg"], text_fg_colors["pill_bg"]), 2)
        for key, boxes in (("head", head_boxes), ("sub", sub_boxes), ("sig", [sig_box])):
            if boxes and f"{key}_fg" in text_fg_colors: wcag_d[key] = round(min(wcag_contrast_ratio(text_fg_colors[f"{key}_fg"], _sample_region_median_rgb(bg_snapshot, bx)) for bx in boxes), 2)
        if wcag_d:
            wcag_min = min(wcag_d.values())
            if enforce_wcag: issues.extend(f"wcag_{k}_low:{wcag_d[k]}<{req}" for k, req in (("head", 3.5 if head_font_size >= 64 else 4.5), ("pill", 4.0), ("sub", 4.0)) if wcag_d.get(k, 21.0) < req)
    return {"ok": not issues, "issues": issues, "text_safe_zone": list(text_safe_zone), "pill_box": list(pill_box), "head_boxes": [list(b) for b in head_boxes], "sub_boxes": [list(b) for b in sub_boxes], "sig_box": list(sig_box), "sticker_boxes": [list(b) for b in sticker_boxes], "head_font_size": int(head_font_size), "wcag_min_ratio": wcag_min, "wcag_details": wcag_d, "fg_bg_luma_delta": round(fg_bg_luma_delta, 4) if fg_bg_luma_delta is not None else None}


@dataclass(frozen=True)
class LayoutSpec:
    lm: int; text_safe_zone: tuple[int, int, int, int]; verify_safe_zone: tuple[int, int, int, int]; text_x: int; max_text_w: int; pill_y: int; sig_xy: tuple[int, int]
    ill_box: tuple[int, int, int, int] | None; hero_cx: int; hero_cy: int; ill_scale: int; divider_coord: tuple[str, int] | None; head_serif: bool
    is_horizontal: bool = False; pill_mode: str = "filled"; head_start_y: int | None = None; bottom_limit_y: int | None = None
    head_start_sz: int = 74; sub_start_sz: int = 31; max_head_lines: int = 2; max_sub_lines: int = 2; sub_w_trim: int = 0; underline_hi: bool = False


_FRAMED_SPECS = {
    0: LayoutSpec(0, (100, 96, 760, 984), (100, 96, 760, 984), 112, 632, 186, (112, 946), (786, 98, 1364, 982), 1078, 492, 468, ("x", 780), True),
    1: LayoutSpec(1, (654, 96, 1342, 984), (654, 96, 1342, 984), 672, 652, 186, (672, 946), (82, 108, 626, 972), 352, 540, 468, ("x", 640), False),
    2: LayoutSpec(2, (98, 96, 762, 984), (98, 96, 762, 984), 110, 636, 186, (110, 946), (806, 92, 1350, 988), 1078, 540, 468, ("x", 792), True),
    3: LayoutSpec(3, (88, 66, 1352, 440), (88, 66, 1352, 440), 104, 1232, 88, (1336, 96), (92, 492, 1348, 1012), 720, 742, 392, ("y", 456), True, True, head_start_sz=64, sub_start_sz=28, max_sub_lines=1, bottom_limit_y=426),
    4: LayoutSpec(4, (684, 96, 1344, 984), (684, 96, 1344, 984), 702, 626, 186, (702, 946), (90, 92, 622, 988), 356, 540, 468, ("x", 658), False),
    5: LayoutSpec(5, (88, 636, 1352, 1016), (88, 636, 1352, 1016), 104, 1232, 668, (1336, 966), (92, 68, 1348, 580), 720, 326, 388, ("y", 616), False, True, head_start_sz=64, sub_start_sz=28, max_sub_lines=1),
}


def _adaptive_mount(cutout_luma: float | None, default_hex: str, alt_hex: str) -> str:
    if cutout_luma is None: return default_hex
    dl, al = abs(cutout_luma - relative_luminance_rgb(_hex_rgb(default_hex))), abs(cutout_luma - relative_luminance_rgb(_hex_rgb(alt_hex)))
    return alt_hex if (dl < 0.24 and al >= dl + 0.14) else default_hex


def _fit_and_draw_cover_text(base: Any, spec: LayoutSpec, *, sig: str, s_short: str, ep_badge: str, hook_raw: str, sub_clean: str, eff_head_fg: tuple[int, int, int], eff_sub_fg: tuple[int, int, int], eff_sig_fg: tuple[int, int, int], eff_pill_bg: tuple[int, int, int], eff_pill_fg: tuple[int, int, int], acc_hex: str, acc_bar_col: tuple[int, int, int], eff_is_dark: bool, highlight_terms: list[str], sticker_boxes: list[tuple[int, int, int, int]], fg_bg_luma_delta: float | None) -> tuple[list[str], list[str], str, dict[str, Any]]:
    W, H, bg_snap, draw = COVER_WIDTH, COVER_HEIGHT, base.convert("RGB"), ImageDraw.Draw(base, "RGBA")
    is_h, is_het, (tx, mtw, py) = spec.is_horizontal, spec.lm in (6, 7, 8), (spec.text_x, spec.max_text_w, spec.pill_y)
    sig_sz = 25 if is_het else (24 if is_h else 26)
    sw, sh, sb = _text_size(draw, sig, f_sig := _load_font(sig_sz, False, "medium"))
    while sig_sz > 18 and sw > (540 if is_het else (520 if is_h else mtw)):
        sig_sz -= 2; sw, sh, sb = _text_size(draw, sig, f_sig := _load_font(sig_sz, False, "medium"))
    sx, sy = (spec.sig_xy[0] - sw if is_h else spec.sig_xy[0]), spec.sig_xy[1]
    draw.text((sx - sb[0], sy - sb[1]), sig, font=f_sig, fill=(*eff_sig_fg, 240 if is_het else 234))
    sig_box, ps_short, pill_text = (sx, sy, sx + sw, sy + sh), s_short, f"{s_short} · {ep_badge}"

    if spec.pill_mode == "masthead":
        psz = 30; pw, ph, pb = _text_size(draw, s_short, f_p := _load_font(psz, False, "bold"))
        while pw > 520 and psz > 22: psz -= 2; pw, ph, pb = _text_size(draw, s_short, f_p := _load_font(psz, False, "bold"))
        draw.text((tx - pb[0], py - pb[1]), s_short, font=f_p, fill=(*acc_bar_col, 255)); pill_box = (tx, py, tx + pw, py + ph)
        ew, _, eb = _text_size(draw, ep_badge, f_ep := _load_font(28, False, "bold"))
        draw.text((W - 78 - ew - eb[0], py + 2 - eb[1]), ep_badge, font=f_ep, fill=(*eff_head_fg, 232))
    elif spec.pill_mode in ("bar", "bar_scrim"):
        psz = 28; pw, ph, pb = _text_size(draw, pill_text, f_p := _load_font(psz, False, "bold"))
        while pw + 36 > mtw and psz > 20: psz -= 2; pw, ph, pb = _text_size(draw, pill_text, f_p := _load_font(psz, False, "bold"))
        if spec.pill_mode == "bar_scrim":
            pill_box = (tx, py, tx + pw + 36, py + ph + 16)
            draw.rounded_rectangle(pill_box, radius=10, fill=(10, 14, 22, 198)); draw.rounded_rectangle((tx + 10, py + 8, tx + 16, py + ph + 8), radius=3, fill=(*acc_bar_col, 255))
            draw.text((tx + 26 - pb[0], py + 8 - pb[1]), pill_text, font=f_p, fill=(255, 252, 245, 255)); eff_pill_fg, eff_pill_bg = (255, 252, 245), (14, 18, 26)
        else:
            draw.rounded_rectangle((tx, py + 2, tx + 8, py + ph + 2), radius=3, fill=(*acc_bar_col, 255)); draw.text((tx + 20 - pb[0], py - pb[1]), pill_text, font=f_p, fill=(*eff_head_fg, 245))
            pill_box = (tx, py, tx + 20 + pw, py + ph + 4); eff_pill_fg, eff_pill_bg = eff_head_fg, _sample_region_median_rgb(bg_snap, pill_box)
    else:
        pmax, psz, px, py_p = ((sx - 36 - tx) if spec.lm == 3 else mtw), (28 if (is_h or is_het) else 29), 22, 10
        pw, ph, pb = _text_size(draw, pill_text, f_p := _load_font(psz, False, "bold"))
        while pw + px * 2 > pmax and psz > 20: psz -= 2; pw, ph, pb = _text_size(draw, pill_text, f_p := _load_font(psz, False, "bold"))
        while ps_short and pw + px * 2 > pmax:
            nxt = next((ps_short[:i].rstrip("与、及和的，·— ") for i in range(len(ps_short) - 1, 0, -1) if ps_short[i] in _PILL_NATURAL_SEPS and ps_short[:i].rstrip("与、及和的，·— ")), "") or next((ps_short[:i].rstrip("与、及和的，·— ") for i in range(len(ps_short) - 1, 0, -1) if not _violates_word_or_quote_boundary(ps_short, i) and ps_short[:i].rstrip("与、及和的，·— ")), "")
            ps_short = nxt or ps_short[:-1].rstrip("与、及和的 "); pill_text = f"{ps_short} · {ep_badge}" if ps_short else ep_badge; pw, ph, pb = _text_size(draw, pill_text, f_p)
        pill_box = (tx, py, tx + pw + px * 2, py + ph + py_p * 2)
        draw.rounded_rectangle(pill_box, radius=10 if is_het else 14, fill=(*eff_pill_bg, 255)); draw.text((tx + px - pb[0], py + py_p - pb[1]), pill_text, font=f_p, fill=(*eff_pill_fg, 255))

    head_y0 = spec.head_start_y if spec.head_start_y is not None else (pill_box[3] + (44 if is_het else (26 if is_h else 38)))
    bot_lim = spec.bottom_limit_y if spec.bottom_limit_y is not None else (sy - (34 if is_het else 26))
    avail_h, has_sub, sub_wl = max(140, bot_lim - head_y0), bool(sub_clean and sub_clean != hook_raw), mtw - spec.sub_w_trim
    max_hl, best = (spec.max_head_lines if is_het else (2 if is_h else (3 if len(hook_raw) > 22 else 2))), None
    for allow_drop in ((False, True) if is_het else (False,)):
        for h_sz in range(spec.head_start_sz, (39 if is_het else 31), -3):
            hl, h_ok = _wrap_text_lines_balanced(draw, hook_raw, fh := _load_font(h_sz, spec.head_serif, "bold"), mtw, max_lines=max_hl, prefer_single=(is_h and (_display_units(hook_raw) <= 16.0 if is_het else len(hook_raw) <= 20)))
            if not h_ok: continue
            ht = len(hl) * int(h_sz * ((1.24 if is_h else 1.28) if is_het else (1.26 if is_h else 1.32)))
            if not (has_sub and not allow_drop):
                if ht <= avail_h: best = (fh, hl, h_sz, None, [], 0); break
                continue
            gap, eff_msl = ((28 if is_h else 40) if is_het else (18 if is_h else 48)), (spec.max_sub_lines if is_het else (2 if (is_h and len(hl) == 1) else spec.max_sub_lines))
            s_min, s_pref = (23, is_h) if is_het else ((25 if is_h else 21), is_h and _display_units(sub_clean) <= 26.0)
            for s_sz in range(spec.sub_start_sz, s_min, -2):
                sl, s_ok = _wrap_text_lines_balanced(draw, sub_clean, fs := _load_font(s_sz, False, "medium"), sub_wl, max_lines=eff_msl, prefer_single=s_pref)
                if s_ok and ht + gap + len(sl) * int(s_sz * (1.42 if is_het else (1.36 if (is_h and len(sl) > 1) else 1.44))) <= avail_h: best = (fh, hl, h_sz, fs, sl, s_sz); break
            if best is not None: break
        if best is not None: break
    if best is None:
        for h_sz in range(60 if (is_het or not is_h) else 54, (31 if is_het else 29), -3):
            hl, h_ok = _wrap_text_lines_balanced(draw, hook_raw, fh := _load_font(h_sz, spec.head_serif, "bold"), mtw, max_lines=max_hl if (is_het or not is_h) else 2, prefer_single=(not is_het and is_h and len(hook_raw) <= 20))
            if not h_ok: continue
            eff_msl = spec.max_sub_lines if is_het else (2 if (is_h and len(hl) == 1) else spec.max_sub_lines)
            s_sz = 25 if is_het else (24 if (is_h and eff_msl > 1) else (23 if is_h else 25))
            sl = distill_subtitle_semantic_clauses(draw, sub_clean, fs := _load_font(s_sz, False, "medium"), sub_wl, eff_msl, avoid_text=hook_raw) if has_sub else []
            if len(hl) * int(h_sz * (1.26 if is_het else (1.24 if is_h else 1.30))) + ((28 if is_het else (18 if is_h else 44)) if sl else 0) + len(sl) * (36 if is_het else int(s_sz * (1.34 if (is_h and len(sl) > 1) else 1.42))) <= avail_h:
                best = (fh, hl, h_sz, fs if sl else None, sl, s_sz if sl else 0); break
    if best is None: raise ValueError(f"cover_text_cannot_fit_zone:lm={spec.lm}:hook={hook_raw!r}:sub={sub_clean!r}")

    f_head, h_lines, h_sz, f_sub, sub_lines, s_sz = best
    h_step = int(h_sz * ((1.24 if is_h else 1.28) if is_het else (1.26 if is_h else 1.32)))
    cur_y = (head_y0 + int(max(0, avail_h - len(h_lines) * h_step) * 0.36)) if (not is_het and is_h and not sub_lines) else head_y0
    hi_rgb = ensure_wcag_accent_color(acc_hex, _sample_region_median_rgb(bg_snap, (tx, cur_y, tx + min(420, mtw), min(H - 20, cur_y + h_step))), fallback_fg_hex="#F2D194" if eff_is_dark else "#8B2F1B", min_ratio=4.6)
    head_boxes = [_draw_rich_headline_line(draw, tx, cur_y + i * h_step, ln, f_head, (*eff_head_fg, 255), (*hi_rgb, 255), highlight_terms, is_dark=eff_is_dark, shadow_alpha=(155 if spec.lm == 6 else 112) if is_het else (128 if eff_is_dark else 0), underline_highlight=spec.underline_hi) for i, ln in enumerate(h_lines)]
    cur_y += len(h_lines) * h_step; sub_boxes = []
    if sub_lines and f_sub is not None:
        if is_het: cur_y += 14 if is_h else 18; draw.rounded_rectangle((tx, cur_y, tx + 92, cur_y + 5), radius=2, fill=(*hi_rgb, 240)); cur_y += 18 if is_h else 22
        elif not is_h: cur_y += 14; draw.rounded_rectangle((tx, cur_y, tx + 116, cur_y + 6), radius=3, fill=_hex_rgba(acc_hex, 238)); cur_y += 28
        else: cur_y += 14
        for sln in sub_lines:
            ssw, ssh, ssb = _text_size(draw, sln, f_sub)
            if is_het and eff_is_dark: draw.text((tx - ssb[0] + 1, cur_y - ssb[1] + 2), sln, font=f_sub, fill=(0, 0, 0, 120))
            draw.text((tx - ssb[0], cur_y - ssb[1]), sln, font=f_sub, fill=(*eff_sub_fg, 248)); sub_boxes.append((tx, cur_y, tx + ssw, cur_y + ssh)); cur_y += int(s_sz * (1.42 if (is_het or is_h) else 1.44))
    elif not is_het:
        if not is_h: draw.rounded_rectangle((tx, cur_y + 18, tx + 116, cur_y + 24), radius=3, fill=_hex_rgba(acc_hex, 238))
        elif cur_y + 18 <= bot_lim: draw.rounded_rectangle((tx, cur_y + 10, tx + 96, cur_y + 15), radius=2, fill=_hex_rgba(acc_hex, 238))
    lqa = _verify_layout_bounds(text_safe_zone=spec.verify_safe_zone, pill_box=pill_box, head_boxes=head_boxes, sub_boxes=sub_boxes, sig_box=sig_box, sticker_boxes=sticker_boxes, divider_coord=spec.divider_coord, rendered_lines=[pill_text, *h_lines, *sub_lines], is_horizontal=is_h, bg_snapshot=bg_snap, text_fg_colors={"pill_fg": eff_pill_fg, "pill_bg": eff_pill_bg, "head_fg": eff_head_fg, "sub_fg": eff_sub_fg, "sig_fg": eff_sig_fg}, head_font_size=h_sz, fg_bg_luma_delta=fg_bg_luma_delta, enforce_wcag=True)
    if not lqa["ok"]: raise ValueError(f"cover_layout_qa_failed:lm={spec.lm}:{lqa['issues']}")
    return h_lines, sub_lines, pill_text, lqa


def _render_cover_canvas(*, layout_mode: int, palette: tuple[str, str, str, str, str, str, str, bool], sig: str, s_short: str, ep_badge: str, hook_raw: str, sub_clean: str, valid_cutouts: list[Path], sticker_cache: dict[tuple[str, int], Any] | None = None, video_frame_path: Path | None = None, highlight_terms: list[str] | None = None, paper_grain: bool = True) -> tuple[Any, list[str], list[str], str, dict[str, Any]]:
    W, H = COVER_WIDTH, COVER_HEIGHT
    bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = palette
    lm = int(layout_mode) % 9 if int(layout_mode) >= 6 else int(layout_mode) % 6
    c_luma = measure_cutout_luminance(str(valid_cutouts[0]))["mean_luma"] if valid_cutouts else None
    sticker_boxes: list[tuple[int, int, int, int]] = []
    fg_bg_delta: float | None = None

    def _get_st(p: Path, mb: int) -> Any:
        k = (str(p), mb)
        if sticker_cache is not None and k in sticker_cache: return sticker_cache[k]
        st = prepare_diecut_sticker(p, mb)
        if sticker_cache is not None: sticker_cache[k] = st
        return st

    def _place(img: Any, p: Path, mb: int, zone: tuple[int, int, int, int], cx: int, cy: int) -> None:
        st = _fit_sticker_to_zone(_get_st(p, mb), max(80, zone[2] - zone[0]), max(80, zone[3] - zone[1]))
        mx, my = max(zone[0], min(zone[2] - st.width, cx - st.width // 2)), max(zone[1], min(zone[3] - st.height, cy - st.height // 2))
        img.alpha_composite(st, (mx, my)); sticker_boxes.append(_visible_sticker_bbox_on_canvas(st, mx, my))

    eff_is_dark, eff_head_fg, eff_sub_fg, eff_sig_fg, eff_pill_bg, eff_pill_fg, acc_bar = is_dark, _hex_rgb(fg_hex), _hex_rgb(sub_hex), _hex_rgb(acc_hex if is_dark else sub_hex), _hex_rgb(pill_bg_hex), _hex_rgb(pill_fg_hex), _hex_rgb(acc_hex)
    if lm == 6:
        eff_is_dark, eff_head_fg, eff_sub_fg, eff_sig_fg, eff_pill_bg, eff_pill_fg = True, (255, 252, 245), (224, 230, 236), (232, 200, 130), (232, 193, 112), (18, 22, 28)
        if video_frame_path is not None and Path(video_frame_path).is_file():
            with Image.open(Path(video_frame_path)) as vraw: base = ImageOps.fit(vraw.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS).convert("RGBA")
            scrim = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd, rs, rsol = ImageDraw.Draw(scrim, "RGBA"), int(H * 0.34), int(H * 0.52)
            for y in range(rs, H, 2): sd.line([(0, y), (W, y)], fill=(12, 16, 24, int(min(218, ((y - rs) / float(max(1, rsol - rs))) ** 0.85 * 218)) if y <= rsol else int(min(248, 218 + ((y - rsol) / float(max(1, H - rsol))) * 30))), width=2)
            for y in range(0, 175, 2): sd.line([(0, y), (W, y)], fill=(10, 14, 22, int(178 * (1.0 - y / 175.0) ** 1.15)), width=2)
            base, fg_bg_delta, acc_bar = Image.alpha_composite(base, scrim), 0.42, ensure_wcag_accent_color(acc_hex, (14, 18, 26), fallback_fg_hex="#F2D194", min_ratio=4.8)
            spec = LayoutSpec(6, (72, 520, W - 72, H - 52), (72, 48, W - 72, H - 48), 82, W - 164, 66, (W - 82, H - 96), None, 0, 0, 0, None, True, True, "bar_scrim", 576, H - 86, 90, 34, 2, 1, 580, True)
        else:
            dark_rgb = _hex_rgb(bg_hex if is_dark else "#162632")
            base = Image.new("RGBA", (W, H), (*dark_rgb, 255))
            if paper_grain: base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, 11))
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); gd, (gr, gg, gb) = ImageDraw.Draw(ov, "RGBA"), _hex_rgb(acc_hex if is_dark else "#E8C170")
            for ri in range(470, 60, -18): gd.ellipse((1096 - ri, 510 - ri, 1096 + ri, 510 + ri), fill=(gr, gg, gb, int(10 + 38 * (1.0 - ri / 470.0))))
            for x in range(0, 880, 4): gd.line([(x, 0), (x, H)], fill=(8, 12, 18, int(96 * (1.0 - x / 880.0) ** 1.3)), width=4)
            base = Image.alpha_composite(base, ov)
            if valid_cutouts: _place(base, valid_cutouts[0], 560, (800, 72, W - 44, H - 72), 1096, 510); fg_bg_delta = abs(c_luma - relative_luminance_rgb(dark_rgb)) if c_luma is not None else None
            acc_bar = ensure_wcag_accent_color(acc_hex, dark_rgb, fallback_fg_hex="#F2D194", min_ratio=4.8)
            spec = LayoutSpec(6, (72, 68, 774, H - 68), (72, 68, 774, H - 68), 82, 676, 148, (82, H - 108), None, 1096, 510, 560, ("x", 786), True, False, "bar", None, H - 142, 84, 32, 3 if _display_units(hook_raw) > 15.0 else 2, 2, 0, True)
    elif lm == 7:
        split_x, lrgb, rdef = 768, _hex_rgb(bg_hex), ("#F4ECE0" if is_dark else "#1A2E38")
        rrgb = _hex_rgb(_adaptive_mount(c_luma, rdef, "#1C2F39" if relative_luminance_rgb(_hex_rgb(rdef)) > 0.45 else "#F4ECE0"))
        rl = relative_luminance_rgb(rrgb) > 0.45
        eff_head_fg, eff_sub_fg = ((255, 252, 245), (218, 228, 232)) if is_dark else ((24, 28, 34), (68, 74, 80))
        acc_bar = ensure_wcag_accent_color(acc_hex, lrgb, fallback_fg_hex="#E8C170" if is_dark else "#6B2A1E", min_ratio=4.8)
        eff_sig_fg, eff_pill_bg = acc_bar, _hex_rgb(acc_hex); eff_pill_fg = (20, 24, 30) if relative_luminance_rgb(eff_pill_bg) > 0.30 else (255, 250, 242)
        base = Image.new("RGBA", (W, H), (*lrgb, 255)); ImageDraw.Draw(base, "RGBA").rectangle((split_x, 0, W, H), fill=(*rrgb, 255))
        if paper_grain: base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, 11))
        dbg = ImageDraw.Draw(base, "RGBA"); _draw_archival_grid(dbg, (split_x + 12, 16, W - 16, H - 16), (118, 98, 72, 24) if rl else (232, 210, 165, 22), step=56, margin=20); dbg.rectangle((split_x - 3, 0, split_x + 3, H), fill=(*acc_bar, 245))
        fg_bg_delta = abs(c_luma - relative_luminance_rgb(rrgb)) if c_luma is not None else None; cx = split_x + (W - split_x) // 2
        if len(valid_cutouts) >= 2:
            dbg.line([(split_x + 56, 532), (W - 56, 532)], fill=(120, 96, 72, 120) if rl else (232, 200, 130, 120), width=2)
            _place(base, valid_cutouts[0], 390, (split_x + 32, 56, W - 32, 495), cx, 286); _place(base, valid_cutouts[1], 360, (split_x + 32, 569, W - 32, H - 56), cx, 772)
            bd, f_vs = ImageDraw.Draw(base, "RGBA"), _load_font(22, False, "bold"); vw, vh, vb = _text_size(bd, "对比", f_vs)
            bd.rounded_rectangle((cx - vw // 2 - 18, 513, cx + vw // 2 + 18, 551), radius=19, fill=(*lrgb, 248), outline=(*acc_bar, 230), width=2); bd.text((cx - vw // 2 - vb[0], 532 - vh // 2 - vb[1]), "对比", font=f_vs, fill=(255, 250, 240, 255))
        elif valid_cutouts:
            dbg.ellipse((cx - 244, H // 2 - 244, cx + 244, H // 2 + 244), fill=(*acc_bar, 42) if rl else (244, 236, 220, 32), outline=(*acc_bar, 140), width=2); _place(base, valid_cutouts[0], 500, (split_x + 32, 64, W - 32, H - 64), cx, H // 2)
        spec = LayoutSpec(7, (68, 72, split_x - 36, H - 72), (68, 72, split_x - 36, H - 72), 78, split_x - 128, 148, (78, H - 110), None, 1104, H // 2, 500, ("x", split_x), False, False, "filled", None, H - 144, 82, 31, 3 if _display_units(hook_raw) > 15.0 else 2, 2, 0, True)
    elif lm == 8:
        alt_bg = "#F5EFE3" if is_dark else "#182834"; eff_bg = _adaptive_mount(c_luma, bg_hex, alt_bg)
        eff_is_dark = (eff_bg == bg_hex and is_dark) or (eff_bg == alt_bg and not is_dark); bg_rgb = _hex_rgb(eff_bg)
        eff_head_fg, eff_sub_fg = ((250, 246, 238), (206, 218, 226)) if eff_is_dark else ((24, 28, 34), (68, 74, 80))
        acc_bar = ensure_wcag_accent_color(acc_hex, bg_rgb, fallback_fg_hex="#E8C170" if eff_is_dark else "#8B2F1B", min_ratio=4.6)
        eff_sig_fg, eff_pill_bg, eff_pill_fg = (acc_bar if eff_is_dark else eff_sub_fg), bg_rgb, eff_head_fg
        base = Image.new("RGBA", (W, H), (*bg_rgb, 255))
        if paper_grain: base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, 13))
        dbg = ImageDraw.Draw(base, "RGBA"); dbg.rectangle((0, 0, W, 14), fill=(*acc_bar, 255)); dbg.line([(76, 128), (W - 76, 128)], fill=(*acc_bar, 190), width=2); dbg.line([(76, H - 120), (W - 76, H - 120)], fill=(*eff_head_fg, 44), width=1)
        if valid_cutouts: dbg.ellipse((846, 400, 1346, 900), fill=(*acc_bar, 32 if eff_is_dark else 26)); _place(base, valid_cutouts[0], 500, (810, 210, W - 64, H - 134), 1096, 650); fg_bg_delta = abs(c_luma - relative_luminance_rgb(bg_rgb)) if c_luma is not None else None
        spec = LayoutSpec(8, (64, 48, 796, H - 48), (64, 48, 796, H - 48), 78, 706, 64, (78, H - 96), None, 1096, 650, 500, None, True, False, "masthead", 198, H - 150, 92, 33, 3 if _display_units(hook_raw) > 14.0 else 2, 2, 0, True)
    else:
        spec, base = _FRAMED_SPECS[lm], Image.new("RGBA", (W, H), _hex_rgba(bg_hex))
        if paper_grain: base = Image.alpha_composite(base, _get_paper_grain_overlay(W, H, 10))
        d = ImageDraw.Draw(base, "RGBA")
        m_light = (_adaptive_mount(c_luma, "#F5EFE3" if is_dark else "#1C2F39", "#1C2F39" if is_dark else "#F5EFE3") == "#F5EFE3") if lm >= 2 else is_dark
        sh_hex, sh_grid, sh_halo, sh_ring = ("#F5EFE3" if m_light else "#1C2F39"), ((118, 98, 72, 26) if m_light else (232, 210, 165, 24)), _hex_rgba(acc_hex, 54 if m_light else 42), _hex_rgba(acc_hex, 152)
        fg_bg_delta = abs(c_luma - relative_luminance_rgb(_hex_rgb(sh_hex if lm >= 2 else bg_hex))) if c_luma is not None else None
        if lm in (0, 1):
            d.rounded_rectangle((48, 48, W - 48, H - 48), radius=34, fill=_hex_rgba(card_hex, 168 if lm == 0 else 172), outline=_hex_rgba(acc_hex, 128), width=2); d.rounded_rectangle((62, 62, W - 62, H - 62), radius=26, outline=_hex_rgba(acc_hex, 54), width=1); _draw_corner_brackets(d, (82, 82, W - 82, H - 82), _hex_rgba(acc_hex, 172))
            if lm == 0: d.ellipse((812, 218, 1344, 750), fill=_hex_rgba(bg_hex, 224), outline=_hex_rgba(acc_hex, 165), width=3); d.ellipse((840, 246, 1316, 722), outline=_hex_rgba(acc_hex, 82), width=2)
            else: d.rounded_rectangle((96, 128, 608, 952), radius=248, fill=_hex_rgba(bg_hex, 232), outline=_hex_rgba(acc_hex, 165), width=3); d.rounded_rectangle((114, 146, 590, 934), radius=232, outline=_hex_rgba(acc_hex, 76), width=1)
        elif lm in (2, 4):
            cab, pe = ((792, 76, W - 76, H - 76), 64) if lm == 2 else ((76, 76, 636, H - 76), 46)
            d.rounded_rectangle((48, 48, W - 48, H - 48), radius=32, fill=_hex_rgba(bg_hex if lm == 2 else card_hex), outline=_hex_rgba(acc_hex, 148), width=2); d.rounded_rectangle(cab, radius=24, fill=_hex_rgba(sh_hex), outline=_hex_rgba(acc_hex, 198), width=3)
            _draw_archival_grid(d, cab, sh_grid, step=48); d.rounded_rectangle((cab[0] + 14, cab[1] + 14, cab[2] - 14, cab[3] - 14), radius=18, outline=sh_ring, width=1)
            d.ellipse((cab[0] + pe, 240 if lm == 2 else 260, cab[2] - pe, 816 if lm == 2 else 796), fill=sh_halo, outline=_hex_rgba(acc_hex, 118), width=2)
            if lm == 4: d.rectangle((650, 76, 658, H - 76), fill=_hex_rgba(acc_hex, 224))
            _draw_corner_brackets(d, (78, 78, 762, H - 78) if lm == 2 else (682, 78, W - 78, H - 78), _hex_rgba(acc_hex, 168), arm=22, width=2)
        else:
            d.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, fill=_hex_rgba(bg_hex), outline=_hex_rgba(acc_hex, 150), width=2)
            if lm == 3:
                d.rounded_rectangle((46, 464, W - 46, H - 46), radius=26, corners=(False, False, True, True), fill=_hex_rgba(sh_hex)); d.rectangle((46, 456, W - 46, 468), fill=_hex_rgba(acc_hex, 240)); d.line([(68, 444), (W - 68, 444)], fill=_hex_rgba(acc_hex, 112), width=1)
                _draw_archival_grid(d, (48, 470, W - 48, H - 48), sh_grid, step=52); d.rounded_rectangle((62, 486, W - 62, H - 62), radius=20, outline=sh_ring, width=1); d.ellipse((W // 2 - 360, 500, W // 2 + 360, H - 76), fill=sh_halo, outline=_hex_rgba(acc_hex, 108), width=2); _draw_corner_brackets(d, (74, 72, W - 74, 424), _hex_rgba(acc_hex, 148), arm=20, width=2)
            else:
                d.rounded_rectangle((46, 46, W - 46, 608), radius=26, corners=(True, True, False, False), fill=_hex_rgba(sh_hex)); _draw_archival_grid(d, (48, 48, W - 48, 604), sh_grid, step=52); d.rectangle((46, 604, W - 46, 616), fill=_hex_rgba(acc_hex, 240))
                d.line([(68, 628), (W - 68, 628)], fill=_hex_rgba(acc_hex, 112), width=1); d.rounded_rectangle((62, 62, W - 62, 586), radius=20, outline=sh_ring, width=1); d.ellipse((W // 2 - 360, 82, W // 2 + 360, 566), fill=sh_halo, outline=_hex_rgba(acc_hex, 108), width=2); _draw_corner_brackets(d, (74, 646, W - 74, H - 72), _hex_rgba(acc_hex, 148), arm=20, width=2)
            d.rounded_rectangle((44, 44, W - 44, H - 44), radius=28, outline=_hex_rgba(acc_hex, 165), width=3)
        if valid_cutouts and spec.ill_box is not None:
            ix0, iy0, ix1, iy1 = spec.ill_box
            if spec.is_horizontal and len(valid_cutouts) >= 2:
                hw, zh = max(160, (ix1 - ix0) // 2 - 24), max(80, iy1 - iy0)
                mst, sec = _fit_sticker_to_zone(_get_st(valid_cutouts[0], 372), hw, zh), _fit_sticker_to_zone(_get_st(valid_cutouts[1], 290).rotate(5 if lm % 2 == 0 else -5, expand=True, resample=Image.Resampling.BICUBIC), hw, zh)
                mx, my = max(ix0, min(spec.hero_cx - 24 - mst.width, spec.hero_cx - 210 - mst.width // 2)), max(iy0, min(iy1 - mst.height, spec.hero_cy - mst.height // 2))
                sx, sy = max(spec.hero_cx + 24, min(ix1 - sec.width, spec.hero_cx + 225 - sec.width // 2)), max(iy0, min(iy1 - sec.height, spec.hero_cy - sec.height // 2))
                base.alpha_composite(sec, (sx, sy)); sticker_boxes.append(_visible_sticker_bbox_on_canvas(sec, sx, sy)); base.alpha_composite(mst, (mx, my)); sticker_boxes.append(_visible_sticker_bbox_on_canvas(mst, mx, my))
            else: _place(base, valid_cutouts[0], spec.ill_scale, spec.ill_box, spec.hero_cx, spec.hero_cy)

    hl, sl, pill_t, lqa = _fit_and_draw_cover_text(base, spec, sig=sig, s_short=s_short, ep_badge=ep_badge, hook_raw=hook_raw, sub_clean=sub_clean, eff_head_fg=eff_head_fg, eff_sub_fg=eff_sub_fg, eff_sig_fg=eff_sig_fg, eff_pill_bg=eff_pill_bg, eff_pill_fg=eff_pill_fg, acc_hex=acc_hex, acc_bar_col=acc_bar, eff_is_dark=eff_is_dark, highlight_terms=extract_highlight_terms(hook_raw, explicit_terms=highlight_terms), sticker_boxes=sticker_boxes, fg_bg_luma_delta=fg_bg_delta)
    return base, hl, sl, pill_t, lqa


def sanitize_viewer_cover_text(raw_text: str) -> str:
    s = re.sub(r"\s*[·｜|—\-:：]+\s*[·｜|—\-:：]+", " · ", FORBIDDEN_COVER_CRAFT_JARGON_RE.sub("", str(raw_text or "").strip()))
    return re.sub(r"\s{2,}", " ", re.sub(r"[·｜|—\-:：\s]+$", "", re.sub(r"^[。.,，、·｜|—\-:：;；!！?？\s]+", "", s))).strip()


audit_cover_craft_jargon = lambda *texts: list(dict.fromkeys(m.group(0) for t in texts for m in FORBIDDEN_COVER_CRAFT_JARGON_RE.finditer(str(t or ""))))


def _style_balance_score(lm: int, pi: int, hist: list[dict[str, Any]] | None) -> float:
    if not hist: return 1.0
    fam, n = TEMPLATE_FAMILY_BY_LAYOUT.get(lm, "museum_framed"), max(1, len(hist))
    return max(0.0, 1.0 - min(1.0, (0.45 * sum(r.get("layout_mode") == lm or r.get("layout_recipe") in (f"v6_museum_lm{lm}", f"v6_2_{fam}_lm{lm}") for r in hist) / n + 0.35 * sum(r.get("template_family") == fam for r in hist) / n + 0.20 * sum(r.get("palette_index") == pi or r.get("palette_id") == pi for r in hist) / n) * 1.8))


def _render_cover_thumbnail_proxy(*, layout_mode: int, palette: tuple[str, str, str, str, str, str, str, bool], valid_cutouts: list[Path], thumb_cache: dict[tuple[str, int], Any], video_frame_path: Path | None = None, size: tuple[int, int] = (360, 270)) -> Any:
    """Fast 1/4-scale (`360x270`, -94% pixels) layout+palette+cutout proxy for MMR dedup scoring."""
    tw, th = size
    bg_hex, card_hex, acc_hex, fg_hex, _sub, pill_bg_hex, _pfg, _dark = palette
    img, lm = Image.new("RGBA", (tw, th), _hex_rgba(bg_hex)), (int(layout_mode) % 9 if int(layout_mode) >= 6 else int(layout_mode) % 6)
    dr = ImageDraw.Draw(img, "RGBA")
    if lm == 6 and video_frame_path is not None and video_frame_path.is_file():
        try: img = Image.open(video_frame_path).convert("RGBA").resize((tw, th), Image.Resampling.BILINEAR); ImageDraw.Draw(img, "RGBA").rectangle((0, int(th * 0.56), tw, th), fill=(10, 14, 18, 190))
        except Exception: pass
    elif lm == 7: dr.rectangle((0, 0, tw // 2, th), fill=_hex_rgba(bg_hex)); dr.rectangle((tw // 2, 0, tw, th), fill=_hex_rgba(acc_hex)); dr.rectangle((tw // 2 - 2, 0, tw // 2 + 2, th), fill=_hex_rgba(card_hex))
    elif lm == 8: dr.rectangle((0, 0, tw, int(th * 0.22)), fill=_hex_rgba(acc_hex)); dr.rectangle((18, int(th * 0.28), int(tw * 0.58), int(th * 0.78)), fill=_hex_rgba(fg_hex, 210))
    else:
        dr.rounded_rectangle((14, 14, tw - 14, th - 14), radius=10, fill=_hex_rgba(card_hex))
        if lm in (0, 2, 4): dr.rectangle((22, 22, int(tw * 0.56), int(th * 0.44)), fill=_hex_rgba(fg_hex, 220)); dr.rectangle((22, int(th * 0.74), int(tw * 0.46), int(th * 0.86)), fill=_hex_rgba(pill_bg_hex))
        else: dr.rectangle((int(tw * 0.44), 22, tw - 22, int(th * 0.44)), fill=_hex_rgba(fg_hex, 220)); dr.rectangle((int(tw * 0.54), int(th * 0.74), tw - 22, int(th * 0.86)), fill=_hex_rgba(acc_hex))
    if valid_cutouts:
        ckey = (str(valid_cutouts[0]), th)
        if ckey not in thumb_cache:
            try: raw = Image.open(valid_cutouts[0]).convert("RGBA"); raw.thumbnail((int(th * 0.62), int(th * 0.62)), Image.Resampling.BILINEAR); thumb_cache[ckey] = raw
            except Exception: thumb_cache[ckey] = False
        if (st := thumb_cache[ckey]) is not False: img.alpha_composite(st, (max(0, min(tw - st.width, int(tw * (0.60 if lm in (0, 2, 4, 8) else 0.08)))), max(0, min(th - st.height, int(th * 0.24)))))
    return img


def compose_episode_cover(*, series_id: str, episode_id: str = "", series_title: str = "", ep_num: int = 1, xhs_title: str = "", full_title: str = "", subtitle_text: str = "", out_jpg: Path | str, domain_pack: str | Path | dict[str, Any] | None = None, account_signature: str | None = None, cutout_paths: list[Path | str] | None = None, avoid_cover_paths: list[Path | str] | None = None, priority_avoid_cover_paths: list[Path | str] | None = None, layout_override: int | None = None, palette_override: int | None = None, min_dhash_dist: int = 16, max_cos_sim: float = 0.90, allow_missing_cutouts: bool = False, allow_slug_series_title: bool = False, allow_ep_num_mismatch: bool = False, template_family: str = "museum_framed", video_frame_path: Path | str | None = None, cover_hook: str | None = None, mobile_hook_mode: bool = False, highlight_terms: list[str] | None = None, ctr_priors: dict[str, Any] | Path | str | None = None, bandit_weight: float = 0.20, enable_perceptual_embed: bool = True, max_embed_sim: float = 0.90, recent_style_history: list[dict[str, Any]] | None = None, semantic_match_score: float | None = None, enable_vlm_critic: bool = False) -> dict[str, Any]:
    """Render native `1440x1080` (`4:3`) v6.2 editorial cover with WCAG gate & `360x270` MMR dedup."""
    if Image is None or ImageDraw is None: raise RuntimeError("Pillow is required for compose_episode_cover")
    out_p, pack = Path(out_jpg), _dp.load_domain_pack(domain_pack); cover_theme = pack.get("cover_theme") or {}
    is_en = "_en_" in series_id or series_id.endswith("_en_s01") or episode_id.endswith("_en") or "英文" in series_title
    palette_bank = CLINICAL_PALETTES if str(cover_theme.get("palette_family") or "editorial") == "clinical" else EDITORIAL_PALETTES
    priors_obj = ctr_priors if isinstance(ctr_priors, dict) else (json.loads(Path(ctr_priors).read_text(encoding="utf-8")) if isinstance(ctr_priors, (str, Path)) and Path(ctr_priors).is_file() else None)
    priors_obj = priors_obj if isinstance(priors_obj, dict) else None
    vframe_p = Path(video_frame_path) if video_frame_path and Path(video_frame_path).is_file() else None
    s_hash = int(hashlib.md5(f"{pack.get('id')}:{series_id}:{episode_id}".encode("utf-8")).hexdigest()[:6], 16)
    base_pal_idx = palette_override % len(palette_bank) if palette_override is not None else (s_hash + ep_num * 3) % len(palette_bank)
    tfam = str(template_family or "museum_framed").strip().lower()
    base_layout = (int(layout_override) % 9 if int(layout_override) >= 6 else int(layout_override) % 6) if layout_override is not None else {"cinema_fullbleed": 6, "duel_split": 7, "editorial_bold": 8}.get(tfam, (s_hash + ep_num) % 6)
    sig = sanitize_viewer_cover_text(account_signature or str((cover_theme.get("bilingual_signature") if is_en else None) or cover_theme.get("default_signature") or ("OPL AutoCast" if is_en else "通识人文博物志"))) or ("Clinical & Humanities Archive" if is_en else "人文科普档案")
    s_short = clean_series_short(sanitize_viewer_cover_text(series_title) or str(series_id).strip()) or "精选特集"
    if not allow_slug_series_title and _CJK_CHAR_RE.search(f"{xhs_title} {full_title} {subtitle_text} {sig}") and (_SNAKE_SLUG_RE.fullmatch(s_short) or (s_short == series_id and "_" in s_short)): raise ValueError(f"cover_raw_series_slug_rejected:{s_short}")
    if not allow_ep_num_mismatch and episode_id and (m_ep := _EP_PREFIX_RE.match(episode_id.strip())) and int(m_ep.group(1)) >= 1 and int(ep_num) != int(m_ep.group(1)): raise ValueError(f"cover_ep_num_mismatch:episode_id={episode_id}:ep_num={ep_num}:expected={int(m_ep.group(1))}")

    from .cutout_selector import inspect_cutout_alpha_and_border as _inspect_border
    valid_cutouts, rejected = [], []
    for cp in (Path(p) for p in (cutout_paths or []) if Path(p).is_file()):
        (valid_cutouts if (qa := _inspect_border(cp)).get("ok", False) else rejected).append(cp if qa.get("ok", False) else f"{cp.name}:{qa.get('reason')}")
    if not valid_cutouts and not allow_missing_cutouts and not (tfam == "cinema_fullbleed" and vframe_p is not None):
        raise ValueError(f"cover_ineligible_cutout_border:series={series_id}:episode={episode_id}:{rejected}" if rejected else f"cover_missing_cutouts:series={series_id}:episode={episode_id}")

    ep_badge = f"EN 第 {ep_num:02d} 集" if is_en else f"第 {ep_num:02d} 集"
    hook_raw, sub_clean = _prepare_headline_and_subtitle(xhs_title=sanitize_viewer_cover_text(cover_hook or xhs_title), full_title=sanitize_viewer_cover_text(full_title), subtitle_text=sanitize_viewer_cover_text(subtitle_text), episode_id=episode_id)
    if (mobile_hook_mode or bool(cover_hook)) and layout_override is None: hook_raw, sub_clean = distill_mobile_cover_hook(hook_raw, sub_clean, max_units=15.0)
    if jargon := audit_cover_craft_jargon(sig, s_short, hook_raw, sub_clean): raise ValueError(f"Viewer cover zero-craft-jargon gate failed ({series_id}/{episode_id}): {jargon}")

    out_res, seen_p = (out_p.resolve() if out_p.exists() else None), set()
    pri_hashes = _load_peer_hashes_cached(priority_avoid_cover_paths, seen_p, out_res)
    peer_hashes = pri_hashes + _load_peer_hashes_cached(avoid_cover_paths, seen_p, out_res)
    if layout_override is not None and palette_override is not None: candidates = [(base_layout, base_pal_idx)]
    elif layout_override is not None or tfam in ("cinema_fullbleed", "duel_split", "editorial_bold"): candidates = [(base_layout, (base_pal_idx + off) % len(palette_bank)) for off in range(len(palette_bank))]
    elif tfam == "auto":
        is_c = bool(_CONTRAST_TOPIC_RE.search(f"{hook_raw} {full_title}"))
        fam_order = ([7] if is_c else []) + [8] + [x for x in (7, 8, 2, 4, 0, 1, 3, 5) if x != 8 and not (is_c and x == 7)]
        if not is_c: rot = (s_hash + ep_num) % 4; lead = [7, 8, 2, 4]; fam_order = lead[rot:] + lead[:rot] + [x for x in fam_order if x not in lead]
        candidates = list(dict.fromkeys((lm, (base_pal_idx + i * 3 + r) % len(palette_bank)) for r in range(len(palette_bank)) for i, lm in enumerate(fam_order)))
    elif peer_hashes: candidates = list(dict.fromkeys(((base_layout + lo) % 6, (base_pal_idx + lo * 3 + r) % len(palette_bank)) for r in range(len(palette_bank)) for lo in range(6)))
    else: candidates = [(base_layout, base_pal_idx)]

    def _measure(dh: int, vec: list[float], grp: list[tuple[str, int, list[float]]]) -> tuple[int, float, str]:
        g_d, g_c, g_cl = 64, 0.0, ""
        for ps, pdh, pv in grp:
            if (d := dhash_hamming(dh, pdh)) < g_d: g_d, g_cl = d, ps
            g_c = max(g_c, cosine_similarity(vec, pv))
        return g_d, g_c, g_cl

    sticker_cache, thumb_cache, rendered_cands, passing = {}, {}, [], 0
    eval_budget, target_pass, use_proxy, last_err = (1 if len(candidates) == 1 else (16 if peer_hashes else min(6, len(candidates)))), (6 if peer_hashes else 1), len(candidates) > 1, ""
    for idx_c, (lm, pi) in enumerate(candidates):
        if idx_c >= eval_budget and passing >= 1: break
        if use_proxy:
            base, hl, sl, pill_t, lqa = _render_cover_thumbnail_proxy(layout_mode=lm, palette=palette_bank[pi], valid_cutouts=valid_cutouts, thumb_cache=thumb_cache, video_frame_path=vframe_p), [], [], "", {"ok": True, "proxy": True}
        else:
            try: base, hl, sl, pill_t, lqa = _render_cover_canvas(layout_mode=lm, palette=palette_bank[pi], sig=sig, s_short=s_short, ep_badge=ep_badge, hook_raw=hook_raw, sub_clean=sub_clean, valid_cutouts=valid_cutouts, sticker_cache=sticker_cache, video_frame_path=vframe_p, highlight_terms=highlight_terms)
            except ValueError as exc:
                last_err = str(exc)
                if len(candidates) == 1: raise
                continue
        if not peer_hashes:
            rendered_cands.append({"base": base, "h_lines": hl, "sub_lines": sl, "pill_text": pill_t, "lm": lm, "pi": pi, "layout_qa": lqa, "all_min_d": 64, "all_max_c": 0.0, "closest": "", "pri_min_d": 64, "pri_max_c": 0.0, "pri_ok": True, "pri_cos_ok": 1, "pri_dh_ok": 1, "all_passed": 1, "max_emb_sim": 0.0, "pri_max_emb_sim": 0.0}); passing += 1
            if tfam != "auto" or priors_obj is None or passing >= 4: break
            continue
        dh, vec = compute_cover_dhash(base), compute_cover_rgb_vec(base)
        pm_d, pm_c, _ = _measure(dh, vec, pri_hashes) if pri_hashes else (64, 0.0, "")
        am_d, am_c, closest = _measure(dh, vec, peer_hashes)
        all_ok, p_cok, p_dok = int(am_d >= min_dhash_dist and am_c < max_cos_sim), int(pm_c < max_cos_sim), int(pm_d >= min_dhash_dist)
        rendered_cands.append({"base": base, "h_lines": hl, "sub_lines": sl, "pill_text": pill_t, "lm": lm, "pi": pi, "layout_qa": lqa, "all_min_d": am_d, "all_max_c": am_c, "closest": closest, "pri_min_d": pm_d, "pri_max_c": pm_c, "pri_ok": bool(p_cok and p_dok), "pri_cos_ok": p_cok, "pri_dh_ok": p_dok, "all_passed": all_ok, "max_emb_sim": 0.0, "pri_max_emb_sim": 0.0})
        if all_ok:
            passing += 1
            if passing >= target_pass: break
    if not rendered_cands: raise RuntimeError(f"cover_no_valid_candidate:{series_id}:{episode_id}:{last_err}")

    embed_backend = "disabled"
    if enable_perceptual_embed and peer_hashes:
        try:
            from . import perceptual_embed as cpe
            rendered_cands.sort(key=lambda c: (c["all_passed"], int(c["pri_ok"]), c["pri_cos_ok"], c["pri_dh_ok"], c["pri_min_d"], -c["pri_max_c"], c["all_min_d"], -c["all_max_c"]), reverse=True)
            sl_cands = rendered_cands[:8]; embed_backend, all_vecs = cpe.embed_images([c["base"] for c in sl_cands] + [p[0] for p in peer_hashes], backend="auto"); p_vecs = all_vecs[len(sl_cands):]
            for c, cv in zip(sl_cands, all_vecs[:len(sl_cands)]):
                if cv: sims = [cpe.embed_cosine_sim(cv, pv) if pv else 0.0 for pv in p_vecs]; c["max_emb_sim"], c["pri_max_emb_sim"] = max(sims, default=0.0), max(sims[:len(pri_hashes)], default=0.0)
            rendered_cands = sl_cands
        except Exception as exc: embed_backend = f"unavailable:{type(exc).__name__}"

    hook_u, best_item, best_key = _display_units(hook_raw), None, None
    for c in rendered_cands:
        lm_c, pi_c = int(c["lm"]), int(c["pi"]); fam_c = TEMPLATE_FAMILY_BY_LAYOUT.get(lm_c, "museum_framed")
        d_eff, c_eff, e_eff = (min(int(c["pri_min_d"]), int(c["all_min_d"])), max(float(c["pri_max_c"]), float(c["all_max_c"])), max(float(c["pri_max_emb_sim"]), float(c["max_emb_sim"]))) if peer_hashes else (64, 0.0, 0.0)
        fg_d, bonus = c["layout_qa"].get("fg_bg_luma_delta"), score_candidate_with_priors(priors_obj, template_family=fam_c, layout_mode=lm_c, is_dark=bool(palette_bank[pi_c][7]) if lm_c not in (6, 7) else True, palette_index=pi_c, headline_units=hook_u)
        mmr = 0.30 * min(1.0, d_eff / 32.0) + 0.20 * max(0.0, 1.0 - c_eff) + 0.20 * max(0.0, 1.0 - e_eff) + 0.15 * (min(1.0, float(fg_d) / 0.45) if fg_d is not None else 0.65) + 0.15 * _style_balance_score(lm_c, pi_c, recent_style_history) + float(bandit_weight) * bonus
        c.update({"mmr_score": round(mmr, 4), "bandit_bonus": round(bonus, 4), "template_family": fam_c})
        key = (float(c["all_passed"]), float(int(c["pri_ok"])), float(not peer_hashes or e_eff < max_embed_sim or c["max_emb_sim"] == 0.0), float(c["pri_cos_ok"]), float(c["pri_dh_ok"]), mmr)
        if best_key is None or key > best_key: best_key, best_item = key, c

    assert best_item is not None
    if best_item["layout_qa"].get("proxy"):
        queue = [best_item] + [c for c in rendered_cands if c is not best_item]
        seen_lp = {(int(c["lm"]), int(c["pi"])) for c in queue}
        queue.extend({"lm": clm, "pi": cpi, "all_min_d": 64, "all_max_c": 0.0, "closest": "", "pri_min_d": 64, "pri_max_c": 0.0, "pri_ok": True, "max_emb_sim": 0.0, "pri_max_emb_sim": 0.0, "mmr_score": 0.0, "bandit_bonus": 0.0, "template_family": TEMPLATE_FAMILY_BY_LAYOUT.get(clm, "museum_framed")} for clm, cpi in candidates if (clm, cpi) not in seen_lp)
        full_pick = fallback_full = None
        for cand in queue:
            try: fb = _render_cover_canvas(layout_mode=int(cand["lm"]), palette=palette_bank[int(cand["pi"])], sig=sig, s_short=s_short, ep_badge=ep_badge, hook_raw=hook_raw, sub_clean=sub_clean, valid_cutouts=valid_cutouts, sticker_cache=sticker_cache, video_frame_path=vframe_p, highlight_terms=highlight_terms)
            except ValueError as exc: last_err = str(exc); continue
            if peer_hashes:
                fdh, fvec = compute_cover_dhash(fb[0]), compute_cover_rgb_vec(fb[0])
                fmd, fmc, fcl = _measure(fdh, fvec, peer_hashes); cand["all_min_d"], cand["all_max_c"], cand["closest"] = fmd, fmc, fcl
                all_ok = bool(fmd >= min_dhash_dist and fmc < max_cos_sim)
                if pri_hashes: pmd, pmc, _ = _measure(fdh, fvec, pri_hashes); cand["pri_min_d"], cand["pri_max_c"], cand["pri_ok"] = pmd, pmc, bool(pmd >= min_dhash_dist and pmc < max_cos_sim)
                else: cand["pri_ok"] = True
                skey = (int(all_ok), int(cand["pri_ok"]), fmd, -fmc)
                if fallback_full is None or skey > fallback_full[0]: fallback_full = (skey, cand, fb)
                if not (all_ok and cand["pri_ok"]): continue
            best_item, full_pick = cand, fb; break
        if full_pick is None and fallback_full is not None: best_item, full_pick = fallback_full[1], fallback_full[2]
        if full_pick is None: raise RuntimeError(f"cover_no_valid_full_candidate:{series_id}:{episode_id}:{last_err}")
        base, h_lines, sub_lines, pill_text, layout_qa = full_pick
    else:
        base, h_lines, sub_lines, pill_text, layout_qa = best_item["base"], best_item["h_lines"], best_item["sub_lines"], best_item["pill_text"], best_item["layout_qa"]

    layout_mode, pal_idx, win_family = int(best_item["lm"]), int(best_item["pi"]), str(best_item["template_family"])
    try:
        from . import visual_critic as cvc
        cover_critic = cvc.evaluate_cover_mobile_critic(base, layout_qa=layout_qa, head_font_size=int(layout_qa.get("head_font_size") or 64), fg_bg_luma_delta=layout_qa.get("fg_bg_luma_delta"), wcag_min_ratio=layout_qa.get("wcag_min_ratio"), semantic_match_score=semantic_match_score, target_width=360)
        if enable_vlm_critic: cover_critic["vlm"] = cvc.evaluate_cover_with_vlm(base, title=" ".join(h_lines), subtitle=" ".join(sub_lines), series_title=s_short, target_width=360)
    except Exception as exc: cover_critic = {"ok": True, "skipped": f"critic_unavailable:{type(exc).__name__}"}

    buf = io.BytesIO(); base.convert("RGB").save(buf, format="JPEG", quality=93, optimize=True); jpg_bytes = buf.getvalue()
    sha = _atomic_write_bytes(out_p, jpg_bytes)
    min_d, max_c, pri_d, pri_c = int(best_item["all_min_d"]), float(best_item["all_max_c"]), int(best_item["pri_min_d"]), float(best_item["pri_max_c"])
    return {
        "domain_pack_id": pack.get("id"), "cover_edition": COVER_EDITION, "cover_engine_version": COVER_ENGINE_VERSION, "cover_template_family": win_family,
        "cover_dimensions": [COVER_WIDTH, COVER_HEIGHT], "palette_index": pal_idx, "layout_mode": layout_mode, "pill_text": pill_text, "headline": h_lines, "subtitle": sub_lines,
        "cutout_count": len(valid_cutouts), "cutout_ids": [p.parent.parent.parent.name if p.name.startswith("payload.") and p.parent.name == "files" and p.parent.parent.parent.name else p.stem for p in valid_cutouts[:2]],
        "used_video_frame": bool(win_family == "cinema_fullbleed" and vframe_p is not None), "layout_qa": layout_qa, "cover_critic": cover_critic,
        "cover_bandit_bonus": best_item["bandit_bonus"], "mmr_score": best_item["mmr_score"], "candidates_evaluated": len(rendered_cands), "cover_sha256": sha, "size_bytes": len(jpg_bytes),
        "visual_dedup": {"ok": bool(not peer_hashes or (min_d >= min_dhash_dist and max_c < max_cos_sim)), "peer_count": len(peer_hashes), "min_dhash_dist": min_d, "max_cos_sim": round(max_c, 4), "closest_peer": str(best_item["closest"]), "priority_peer_count": len(pri_hashes), "priority_min_dhash_dist": pri_d, "priority_max_cos_sim": round(pri_c, 4), "priority_ok": bool(best_item["pri_ok"]), "embed_backend": embed_backend, "max_embed_sim": round(float(best_item["max_emb_sim"]), 4), "priority_max_embed_sim": round(float(best_item["pri_max_emb_sim"]), 4)},
    }


def stamp_locked_cover_into_bundle_doc(bdoc: dict[str, Any], cover_jpg: Path | str, cover_res: dict[str, Any] | None = None) -> dict[str, Any]:
    cp = Path(cover_jpg); raw_bytes = cp.read_bytes(); actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if cover_res and cover_res.get("cover_sha256") and str(cover_res["cover_sha256"]) != actual_sha: raise RuntimeError(f"Cover readback SHA mismatch on {cp}: {actual_sha} != {cover_res['cover_sha256']}")
    if (dims := read_image_dimensions_fast(cp)) != REQUIRED_COVER_DIMENSIONS: raise RuntimeError(f"Cover dimensions {dims} != {REQUIRED_COVER_DIMENSIONS} on {cp}")
    bdoc.setdefault("files", {}).setdefault("封面.jpg", {}).update({"sha256": actual_sha, "size_bytes": len(raw_bytes)})
    bdoc.update({"cover_edition": COVER_EDITION, "cover_engine_version": COVER_ENGINE_VERSION, "cover_poster_sha256": actual_sha, "cover_dimensions": [COVER_WIDTH, COVER_HEIGHT], "cover_updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")})
    if isinstance(cover_res, dict):
        if "layout_mode" in cover_res:
            lm_v = int(cover_res["layout_mode"]); fam_v = str(cover_res.get("cover_template_family") or TEMPLATE_FAMILY_BY_LAYOUT.get(lm_v, "museum_framed"))
            bdoc["cover_layout_recipe"], bdoc["cover_template_family"] = (f"v6_museum_lm{lm_v}" if lm_v < 6 else f"v6_2_{fam_v}_lm{lm_v}"), fam_v
        if "palette_index" in cover_res: bdoc["cover_palette_id"] = int(cover_res["palette_index"])
        c_ids = [str(x) for x in (cover_res.get("cutout_ids") or []) if str(x).strip()]
        if "cutout_ids" in cover_res: bdoc["cover_cutout_ids"] = c_ids
        if isinstance(lq := cover_res.get("layout_qa"), dict):
            bdoc.setdefault("cover_cutout_ids", list(c_ids)); bdoc["cover_layout_qa"] = {"ok": bool(lq.get("ok")), "cutout_count": int(cover_res.get("cutout_count") or 0), "cutout_ids": c_ids}
            if lq.get("wcag_min_ratio") is not None: bdoc["cover_wcag_min_ratio"] = float(lq["wcag_min_ratio"])
            if lq.get("fg_bg_luma_delta") is not None: bdoc["cover_fg_bg_luma_delta"] = float(lq["fg_bg_luma_delta"])
        if isinstance(cover_res.get("cover_critic"), dict) and cover_res["cover_critic"].get("overall_10") is not None: bdoc["cover_critic_score_10"] = float(cover_res["cover_critic"]["overall_10"])
        if cover_res.get("cover_bandit_bonus") is not None: bdoc["cover_bandit_bonus"] = float(cover_res["cover_bandit_bonus"])
    return bdoc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compose 1440x1080 (4:3) museum-editorial 2.5D papercut episode cover poster")
    for fl in ("--series-id", "--episode-id", "--series-title", "--xhs-title", "--full-title", "--subtitle", "--domain-pack", "--signature"): ap.add_argument(fl, default="")
    ap.add_argument("--spec", type=Path); ap.add_argument("--ep-num", type=int, default=1); ap.add_argument("--cutout", action="append", default=[])
    ap.add_argument("--allow-missing-cutouts", action="store_true"); ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args(argv); sd = json.loads(args.spec.read_text(encoding="utf-8")) if args.spec and args.spec.is_file() else {}
    res = compose_episode_cover(
        series_id=str(sd.get("series_id") or args.series_id or "demo_series_s01"), episode_id=str(sd.get("item_id") or sd.get("episode_id") or args.episode_id or "01_demo"),
        series_title=str(sd.get("series_display_name") or args.series_title or "通识人文博物志"), ep_num=int(sd.get("number") or args.ep_num or 1),
        xhs_title=str(sd.get("xhs_title") or args.xhs_title), full_title=str(sd.get("title") or args.full_title), subtitle_text=str(sd.get("subtitle") or args.subtitle),
        out_jpg=args.output, domain_pack=args.domain_pack or sd.get("domain_pack") or None, account_signature=args.signature or sd.get("account_signature") or None,
        cutout_paths=args.cutout or sd.get("cutout_paths") or [], allow_missing_cutouts=bool(args.allow_missing_cutouts),
    )
    print(json.dumps({"ok": True, **res}, ensure_ascii=False, indent=2)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
