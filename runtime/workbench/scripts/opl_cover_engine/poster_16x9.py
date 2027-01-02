#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified 1920x1080 (16:9) widescreen editorial cover renderer reusing `poster_4x3` layout helpers."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any, Callable

try:
    from PIL import Image, ImageDraw, ImageOps
except ImportError:  # pragma: no cover
    Image = ImageDraw = ImageOps = None  # type: ignore[assignment]

from . import poster_4x3 as _p43

BILI_COVER_EDITION = "2026-12-22-editorial-v1-bilibili-16x9"
BILI_COVER_WIDTH, BILI_COVER_HEIGHT = 1920, 1080
BILI_DURATION_PILL_SAFE_ZONE: tuple[int, int, int, int] = (1640, 948, 1920, 1080)

CINEMATIC_MUSEUM_PALETTES: tuple[dict[str, Any], ...] = (
    {"name": "slate_teal_brass", "base": (16, 32, 44, 255), "spot": (42, 86, 108), "vig_l": (8, 16, 24), "vig_b": (6, 12, 18), "accent": (218, 174, 96), "pill_bg": (206, 154, 72, 245), "pill_fg": (22, 26, 32, 255), "bar": (224, 166, 78, 255), "sub": (231, 213, 180, 252), "sig": (218, 198, 162, 232)},
    {"name": "prussian_indigo_champagne", "base": (18, 26, 52, 255), "spot": (48, 68, 124), "vig_l": (9, 13, 28), "vig_b": (6, 9, 20), "accent": (226, 196, 128), "pill_bg": (214, 178, 106, 245), "pill_fg": (20, 24, 38, 255), "bar": (226, 192, 118, 255), "sub": (232, 222, 198, 252), "sig": (210, 204, 182, 232)},
    {"name": "burgundy_walnut_gold", "base": (46, 22, 28, 255), "spot": (102, 48, 56), "vig_l": (26, 10, 14), "vig_b": (18, 8, 10), "accent": (228, 182, 108), "pill_bg": (214, 158, 84, 245), "pill_fg": (30, 18, 18, 255), "bar": (228, 176, 98, 255), "sub": (240, 220, 188, 252), "sig": (222, 196, 164, 232)},
    {"name": "forest_emerald_amber", "base": (16, 38, 30, 255), "spot": (38, 92, 72), "vig_l": (8, 20, 16), "vig_b": (6, 14, 10), "accent": (220, 178, 100), "pill_bg": (208, 162, 82, 245), "pill_fg": (18, 28, 22, 255), "bar": (220, 174, 92, 255), "sub": (230, 222, 192, 252), "sig": (206, 208, 176, 232)},
    {"name": "charcoal_bronze_copper", "base": (32, 28, 24, 255), "spot": (78, 64, 52), "vig_l": (16, 14, 12), "vig_b": (12, 10, 8), "accent": (222, 156, 102), "pill_bg": (212, 144, 86, 245), "pill_fg": (28, 22, 18, 255), "bar": (224, 156, 96, 255), "sub": (236, 218, 192, 252), "sig": (216, 196, 170, 232)},
    {"name": "cobalt_jade_sage", "base": (16, 38, 48, 255), "spot": (34, 96, 102), "vig_l": (8, 20, 28), "vig_b": (6, 14, 20), "accent": (196, 208, 168), "pill_bg": (184, 198, 148, 245), "pill_fg": (18, 28, 32, 255), "bar": (198, 210, 156, 255), "sub": (224, 232, 212, 252), "sig": (202, 214, 196, 232)},
)
CONTRAST_MUSEUM_PALETTES: tuple[dict[str, Any], ...] = (
    {"name": "contrast_navy_terracotta", "left": (18, 30, 45, 255), "right": (109, 43, 31, 255), "accent": (228, 186, 108)},
    {"name": "contrast_emerald_ochre", "left": (15, 36, 31, 255), "right": (118, 78, 30, 255), "accent": (232, 204, 134)},
    {"name": "contrast_indigo_amber", "left": (20, 24, 52, 255), "right": (98, 48, 62, 255), "accent": (230, 194, 118)},
    {"name": "contrast_charcoal_teal", "left": (28, 27, 29, 255), "right": (28, 78, 86, 255), "accent": (224, 182, 104)},
)


def boxes_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _place_box_avoid_safe(base: Any, img: Any, x: int, y: int, safe_zone: tuple[int, int, int, int], name: str, boxes: list[tuple[str, tuple[int, int, int, int]]]) -> None:
    box = (x, y, x + img.width, y + img.height)
    if boxes_intersect(box, safe_zone):
        y = safe_zone[1] - img.height - 20
        box = (x, y, x + img.width, y + img.height)
    base.alpha_composite(img, (x, y))
    boxes.append((name, box))


def _draw_widescreen_text(
    base: Any, *, text_x: int, max_text_w: int, pill_text: str, pill_y: int, pill_sz: int, pill_pad: tuple[int, int],
    pill_rad: int, pill_bg: tuple[int, int, int, int], pill_fg: tuple[int, int, int, int], h_lines: list[str],
    h_start: int, h_min: int, h_fg: tuple[int, int, int, int], h_shadow: int, h_step_mul: float,
    bar_rgba: tuple[int, int, int, int] | None, sub_raw: str, sub_sz: int, sub_fg: tuple[int, int, int, int],
    sub_shadow: int, sub_step: int, sig_text: str, sig_sz: int, sig_y: int, sig_fg: tuple[int, int, int, int],
    sig_line_rgba: tuple[int, int, int, int] | None, boxes: list[tuple[str, tuple[int, int, int, int]]],
) -> list[str]:
    draw = ImageDraw.Draw(base, "RGBA")
    f_pill = _p43.load_cjk_font(pill_sz, serif=False, weight="bold")
    pb = draw.textbbox((0, 0), pill_text, font=f_pill)
    pw, ph = pb[2] - pb[0] + pill_pad[0] * 2, pb[3] - pb[1] + pill_pad[1] * 2
    draw.rounded_rectangle((text_x, pill_y, text_x + pw, pill_y + ph), radius=pill_rad, fill=pill_bg)
    draw.text((text_x + pill_pad[0], pill_y + pill_pad[1] - 1 - pb[1]), pill_text, font=f_pill, fill=pill_fg)
    boxes.append(("kicker_pill", (text_x, pill_y, text_x + pw, pill_y + ph)))

    h_sz = h_start
    while h_sz > h_min:
        f_head = _p43.load_cjk_font(h_sz, serif=True, weight="bold")
        if max((draw.textbbox((0, 0), ln, font=f_head)[2] - draw.textbbox((0, 0), ln, font=f_head)[0]) for ln in h_lines) <= max_text_w:
            break
        h_sz -= 4
    f_head = _p43.load_cjk_font(h_sz, serif=True, weight="bold")
    cur_y = pill_y + ph + 48
    for i, ln in enumerate(h_lines):
        if h_shadow > 0:
            draw.text((text_x + 3, cur_y + 4), ln, font=f_head, fill=(0, 0, 0, h_shadow))
        draw.text((text_x, cur_y), ln, font=f_head, fill=h_fg)
        tb = draw.textbbox((text_x, cur_y), ln, font=f_head)
        boxes.append((f"headline_{i + 1}", (int(tb[0]), int(tb[1]), int(tb[2]), int(tb[3]))))
        cur_y += int(h_sz * h_step_mul)
    cur_y += 24
    if bar_rgba is not None:
        draw.rounded_rectangle((text_x, cur_y, text_x + 140, cur_y + 6), radius=3, fill=bar_rgba)
        cur_y += 36
    f_sub = _p43.load_cjk_font(sub_sz, serif=False, weight="medium")
    s_lines = _p43.wrap_subtitle_lossless(draw, sub_raw, f_sub, max_text_w)
    for i, sln in enumerate(s_lines):
        if sub_shadow > 0:
            draw.text((text_x + 2, cur_y + 2), sln, font=f_sub, fill=(0, 0, 0, sub_shadow))
        draw.text((text_x, cur_y), sln, font=f_sub, fill=sub_fg)
        sb = draw.textbbox((text_x, cur_y), sln, font=f_sub)
        boxes.append((f"subtitle_{i + 1}", (int(sb[0]), int(sb[1]), int(sb[2]), int(sb[3]))))
        cur_y += sub_step
    f_sig = _p43.load_cjk_font(sig_sz, serif=False, weight="regular")
    if sig_line_rgba is not None:
        draw.line([(text_x, sig_y - 18), (text_x + 360, sig_y - 18)], fill=sig_line_rgba, width=2)
    draw.text((text_x, sig_y), sig_text, font=f_sig, fill=sig_fg)
    sb_g = draw.textbbox((text_x, sig_y), sig_text, font=f_sig)
    boxes.append(("signature", (int(sb_g[0]), int(sb_g[1]), int(sb_g[2]), int(sb_g[3]))))
    return s_lines


def extract_cover_headline_and_sub(xhs_title: str, full_title: str, *, ep_folder: str = "", copy_body: str = "", nar_doc: dict[str, Any] | None = None) -> tuple[list[str], str]:
    raw_hook = re.sub(r"^\d{1,2}[_\-\s·：:]+", "", (xhs_title or full_title or ep_folder or "核心拆解").strip())
    if "：" in raw_hook and len(raw_hook.split("：", 1)[0]) <= 7 and re.search(r"\d{2}$", raw_hook.split("：", 1)[0]):
        raw_hook = raw_hook.split("：", 1)[1].strip()
    raw_hook = raw_hook.strip("。.,，；;！!")
    clean_ft = re.sub(r"^\d{1,2}[_\-\s·：:]+", "", (full_title or "").strip())
    sub_cand = clean_ft
    if "：" in clean_ft:
        p0, p1 = [x.strip() for x in clean_ft.split("：", 1)]
        sub_cand = p1 if (p0 in raw_hook or len(p1) >= len(p0)) else p0
    if (not sub_cand or sub_cand == raw_hook) and isinstance(nar_doc, dict) and (nar_doc.get("beats") or []):
        if isinstance(nar_doc["beats"][0], dict):
            sub_cand = str(nar_doc["beats"][0].get("title") or "").strip()
    if (not sub_cand or sub_cand == raw_hook) and copy_body:
        sub_cand = next((ln.strip() for ln in copy_body.splitlines() if ln.strip()), "")
    final_sub = (sub_cand or raw_hook).strip()
    if len(final_sub) > 34:
        cut = max((m.end() for m in re.finditer(r"[？?！!。；;]", final_sub[:37]) if m.end() >= 10), default=-1)
        if cut < 0:
            cut = max((m.start() for m in re.finditer(r"[，,：:、]", final_sub[:36]) if m.start() >= 10), default=-1)
        final_sub = final_sub[:cut].strip() if cut > 0 else final_sub[:34].rstrip("的了与和及或把在")
    return _p43.split_chinese_two_lines_smart(raw_hook), final_sub


def compose_cover_16x9(
    *, seed_key: str, pill_text: str, headline: list[str], subtitle: str, signature_text: str, out_jpg: Path,
    cutout_paths: list[Path] | None = None, cover_style: str = "archival", custom_cover_path: Path | None = None,
    avoid_cover_paths: list[Path | str] | None = None, priority_avoid_cover_paths: list[Path | str] | None = None,
    video_frame_path: Path | str | None = None, safe_zone: tuple[int, int, int, int] = BILI_DURATION_PILL_SAFE_ZONE,
    width: int = BILI_COVER_WIDTH, height: int = BILI_COVER_HEIGHT, min_dhash_dist: int = 14, max_cos_sim: float = 0.90,
    is_season_omnibus: bool = False, ep_num: int = 1, jargon_check_fn: Callable[[str], list[str]] | None = None, account_id: str = "",
) -> dict[str, Any]:
    """Render native `1920x1080` (`16:9`) editorial cover with safe-zone & cached MMR dedup."""
    if Image is None or ImageDraw is None or ImageOps is None:
        raise RuntimeError("Pillow is required for compose_cover_16x9")
    W, H, style = int(width), int(height), (cover_style or "archival").strip().lower()
    if style == "custom":
        if custom_cover_path is None or not Path(custom_cover_path).is_file():
            raise FileNotFoundError(f"Custom cover file not found: {custom_cover_path}")
        buf = io.BytesIO()
        with Image.open(custom_cover_path) as cim:
            ImageOps.fit(cim.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS).save(buf, format="JPEG", quality=93, optimize=True)
        sha = _p43._atomic_write_bytes(out_jpg, buf.getvalue())
        if _p43.read_image_dimensions_fast(out_jpg) != (W, H):
            raise RuntimeError(f"16:9 custom cover readback size mismatch on {out_jpg}")
        return {"account_id": account_id, "cover_edition": BILI_COVER_EDITION, "cover_style": "custom", "cover_dimensions": [W, H], "duration_pill_safe_zone_px": list(safe_zone), "safe_zone_clear": True, "cover_sha256": sha, "size_bytes": len(buf.getvalue())}

    h_lines = [str(x).strip() for x in headline if str(x).strip()][:2] or ["核心拆解"]
    sub_raw = str(subtitle or "").strip()
    if jargon_check_fn and (hits := jargon_check_fn(" ".join([pill_text, *h_lines, sub_raw, signature_text]))):
        raise ValueError(f"Forbidden internal craft jargon in 16:9 cover text: {hits}")
    cutouts = [Path(p) for p in (cutout_paths or []) if Path(p).is_file()]
    vframe_p = Path(video_frame_path) if video_frame_path and Path(video_frame_path).is_file() else None
    s_hash = int(hashlib.md5(f"16x9:{seed_key}".encode("utf-8")).hexdigest()[:6], 16)
    cin_h = int(hashlib.md5(f"16x9:cin:{seed_key}:{''.join(h_lines)[:16]}".encode("utf-8")).hexdigest()[:8], 16)
    seen_p: set[Path] = set()
    out_res = out_jpg.resolve() if out_jpg.exists() else None
    all_peers = _p43._load_peer_hashes_cached(priority_avoid_cover_paths, seen_p, out_res) + _p43._load_peer_hashes_cached(avoid_cover_paths, seen_p, out_res)

    def _render_variant(pal_i: int, var_i: int) -> tuple[Any, list[str], list[tuple[str, tuple[int, int, int, int]]], str]:
        boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        if style == "cinematic":
            cp = CINEMATIC_MUSEUM_PALETTES[pal_i % len(CINEMATIC_MUSEUM_PALETTES)]
            lv, acc, vl, vb = var_i % 3, cp["accent"], cp["vig_l"], cp["vig_b"]
            if vframe_p is not None and lv == 0:
                with Image.open(vframe_p) as vr:
                    base = ImageOps.fit(vr.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS).convert("RGBA")
                ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd = ImageDraw.Draw(ov, "RGBA")
                for x in range(0, 1180, 4):
                    sd.line([(x, 0), (x, H)], fill=(*vl, int(218 * (1.0 - x / 1180.0) ** 1.15)), width=4)
                for y in range(620, H, 2):
                    sd.line([(0, y), (W, y)], fill=(*vb, int(196 * ((y - 620) / (H - 620)) ** 1.25)), width=2)
                base, tx, mw, acc_used = Image.alpha_composite(base, ov), 104, 1020, f"cinematic_vframe_{cp['name']}"
            else:
                base = Image.new("RGBA", (W, H), cp["base"])
                ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd = ImageDraw.Draw(ov, "RGBA")
                hcx, hcy = (1445, 480) if lv == 0 else ((1455, 485) if lv == 1 else (1440, 472))
                for rs in range(560, 40, -18):
                    sd.ellipse((hcx - rs, hcy - rs, hcx + rs, hcy + rs), fill=(*cp["spot"], int(24 + 54 * (1.0 - rs / 560.0))))
                for x in range(0, 960, 4):
                    sd.line([(x, 0), (x, H)], fill=(*vl, int(112 * (1.0 - x / 960.0) ** 1.4)), width=4)
                for y in range(740, H, 2):
                    sd.line([(0, y), (W, y)], fill=(*vb, int(126 * ((y - 740) / (H - 740)) ** 1.4)), width=2)
                base = Image.alpha_composite(base, ov)
                d = ImageDraw.Draw(base, "RGBA")
                if lv == 0:
                    for rad, alp, lw in ((300, 118, 2), (348, 62, 1), (402, 34, 1)):
                        d.ellipse((hcx - rad, hcy - rad, hcx + rad, hcy + rad), outline=(*acc, alp), width=lw)
                    _p43._draw_archival_grid(d, (0, 0, W, H), (*acc, 12), step=160, margin=0)
                    tx, mw = 104, 960
                elif lv == 1:
                    d.rounded_rectangle((1104, 72, 1812, 892), radius=260, fill=(244, 236, 220, 228), outline=(*acc, 185), width=4)
                    d.rounded_rectangle((1126, 94, 1790, 870), radius=240, outline=(*acc, 96), width=2)
                    for gy in range(140, H, 110):
                        d.line([(0, gy), (1080, gy)], fill=(*acc, 16), width=1)
                    tx, mw = 104, 890
                else:
                    hcx, hcy, tx, mw = 468, 505, 948, 868
                    d.polygon([(890, 0), (W, 0), (W, H), (810, H)], fill=(*vl, 150))
                    d.line([(890, 0), (810, H)], fill=(*acc, 155), width=4)
                    d.ellipse((hcx - 332, hcy - 332, hcx + 332, hcy + 332), fill=(240, 232, 214, 212), outline=(*acc, 168), width=3)
                if cutouts:
                    if lv == 2:
                        st = _p43.prepare_diecut_sticker(cutouts[0], 560)
                        _place_box_avoid_safe(base, st, max(78, min(800 - st.width, hcx - st.width // 2)), max(92, min(920 - st.height, hcy - st.height // 2)), safe_zone, "primary_cutout", boxes)
                    elif len(cutouts) == 1:
                        st = _p43.prepare_diecut_sticker(cutouts[0], 610)
                        _place_box_avoid_safe(base, st, max(1020, min(W - 110 - st.width, hcx - st.width // 2)), max(72, min(910 - st.height, hcy - st.height // 2)), safe_zone, "primary_cutout", boxes)
                    else:
                        s2 = _p43.prepare_diecut_sticker(cutouts[1], 240).rotate(10, expand=True, resample=Image.Resampling.BICUBIC)
                        _place_box_avoid_safe(base, s2, max(1080, min(W - 84 - s2.width, 1685 - s2.width // 2)), max(64, min(880 - s2.height, 225 - s2.height // 2)), safe_zone, "secondary_cutout", boxes)
                        s1 = _p43.prepare_diecut_sticker(cutouts[0], 540)
                        _place_box_avoid_safe(base, s1, max(1010, min(W - 120 - s1.width, 1390 - s1.width // 2)), max(84, min(915 - s1.height, 510 - s1.height // 2)), safe_zone, "primary_cutout", boxes)
                acc_used = f"cinematic_{cp['name']}_v{lv}"
            sl = _draw_widescreen_text(base, text_x=tx, max_text_w=mw, pill_text=pill_text, pill_y=160, pill_sz=30, pill_pad=(22, 11), pill_rad=12, pill_bg=cp["pill_bg"], pill_fg=cp["pill_fg"], h_lines=h_lines, h_start=114, h_min=60, h_fg=(255, 253, 247, 255), h_shadow=175, h_step_mul=1.28, bar_rgba=cp["bar"], sub_raw=sub_raw, sub_sz=38, sub_fg=cp["sub"], sub_shadow=130, sub_step=54, sig_text=signature_text, sig_sz=26, sig_y=960, sig_fg=cp["sig"], sig_line_rgba=(*acc, 110), boxes=boxes)
            return base, sl, boxes, acc_used

        if style == "contrast":
            cp, flip = CONTRAST_MUSEUM_PALETTES[pal_i % len(CONTRAST_MUSEUM_PALETTES)], bool(var_i % 2)
            base = Image.new("RGBA", (W, H), cp["right"] if flip else cp["left"])
            d = ImageDraw.Draw(base, "RGBA")
            if flip:
                d.polygon([(0, 0), (880, 0), (760, H), (0, H)], fill=cp["left"]); d.line([(880, 0), (760, H)], fill=(*cp["accent"], 230), width=5)
                hcx, hcy, tx, mw = 420, 495, 948, 860
            else:
                d.polygon([(1110, 0), (W, 0), (W, H), (970, H)], fill=cp["right"]); d.line([(1110, 0), (970, H)], fill=(*cp["accent"], 230), width=5)
                hcx, hcy, tx, mw = 1460, 490, 100, 860
            if len(cutouts) == 1:
                st = _p43.prepare_diecut_sticker(cutouts[0], 560)
                _place_box_avoid_safe(base, st, max(80 if flip else 1080, min((760 if flip else W - 100) - st.width, hcx - st.width // 2)), max(72, min(900 - st.height, hcy - st.height // 2)), safe_zone, "primary_cutout", boxes)
            elif len(cutouts) >= 2:
                s1, s2 = _p43.prepare_diecut_sticker(cutouts[0], 410), _p43.prepare_diecut_sticker(cutouts[1], 350)
                lx0, lx1, lcx, rx0, rx1, rcx = (56, 420, 250, 390, 760, 575) if flip else (1065, 1455, 1275, 1455, W - 118, 1625)
                _place_box_avoid_safe(base, s1, max(lx0, min(lx1 - s1.width, lcx - s1.width // 2)), max(120, min(880 - s1.height, 495 - s1.height // 2)), safe_zone, "primary_cutout", boxes)
                _place_box_avoid_safe(base, s2, max(rx0, min(rx1 - s2.width, rcx - s2.width // 2)), max(100, min(880 - s2.height, 470 - s2.height // 2)), safe_zone, "secondary_cutout", boxes)
            sl = _draw_widescreen_text(base, text_x=tx, max_text_w=mw, pill_text=pill_text, pill_y=164, pill_sz=30, pill_pad=(22, 11), pill_rad=12, pill_bg=(228, 186, 108, 255), pill_fg=(22, 24, 28, 255), h_lines=h_lines, h_start=108, h_min=58, h_fg=(255, 252, 244, 255), h_shadow=165, h_step_mul=1.28, bar_rgba=None, sub_raw=sub_raw, sub_sz=36, sub_fg=(238, 218, 184, 248), sub_shadow=0, sub_step=52, sig_text=signature_text, sig_sz=26, sig_y=960, sig_fg=(218, 198, 162, 232), sig_line_rgba=None, boxes=boxes)
            return base, sl, boxes, f"{cp['name']}_v{int(flip)}"

        bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pbg_hex, pfg_hex, is_dark = _p43.EDITORIAL_PALETTES[pal_i % len(_p43.EDITORIAL_PALETTES)]
        lm_a = var_i % 2
        base = Image.new("RGBA", (W, H), _p43._hex_rgba(bg_hex))
        d = ImageDraw.Draw(base, "RGBA")
        d.rounded_rectangle((56, 52, W - 56, H - 52), radius=36, fill=_p43._hex_rgba(card_hex if lm_a == 0 else bg_hex, 162 if lm_a == 0 else 255), outline=_p43._hex_rgba(acc_hex, 108), width=2)
        if lm_a == 0:
            d.ellipse((1146, 178, 1766, 798), fill=_p43._hex_rgba(bg_hex, 224), outline=_p43._hex_rgba(acc_hex, 156), width=3)
            d.ellipse((1178, 210, 1734, 766), outline=_p43._hex_rgba(acc_hex, 72), width=2)
            mw, hcx, hcy, ix0, ix1, iy0, iy1 = 920, 1456, 488, 1120, W - 84, 92, 916
        else:
            d.rounded_rectangle((1136, 128, W - 104, 916), radius=28, fill=_p43._hex_rgba(card_hex, 255), outline=_p43._hex_rgba(acc_hex, 144), width=2)
            _p43._draw_archival_grid(d, (1136, 128, W - 104, 916), _p43._hex_rgba(acc_hex, 30), step=68, margin=22)
            mw, hcx, hcy, ix0, ix1, iy0, iy1 = 932, 1474, 522, 1144, W - 112, 132, 908
        for cx, cy, dx, dy in ((88, 84, 1, 1), (W - 88, 84, -1, 1), (88, H - 84, 1, -1)):
            d.line([(cx, cy), (cx + dx * 32, cy)], fill=_p43._hex_rgba(acc_hex, 160), width=3)
            d.line([(cx, cy), (cx, cy + dy * 32)], fill=_p43._hex_rgba(acc_hex, 160), width=3)
        if cutouts:
            st = _p43.prepare_diecut_sticker(cutouts[0], 560)
            _place_box_avoid_safe(base, st, max(ix0, min(ix1 - st.width, hcx - st.width // 2)), max(iy0, min(iy1 - st.height, hcy - st.height // 2)), safe_zone, "primary_cutout", boxes)
        sl = _draw_widescreen_text(base, text_x=124, max_text_w=mw, pill_text=pill_text, pill_y=178, pill_sz=32, pill_pad=(24, 12), pill_rad=15, pill_bg=_p43._hex_rgba(pbg_hex, 255), pill_fg=_p43._hex_rgba(pfg_hex, 255), h_lines=h_lines, h_start=92, h_min=52, h_fg=_p43._hex_rgba(fg_hex, 255), h_shadow=136 if is_dark else 0, h_step_mul=1.32, bar_rgba=_p43._hex_rgba(acc_hex, 240), sub_raw=sub_raw, sub_sz=36, sub_fg=_p43._hex_rgba(sub_hex, 246), sub_shadow=0, sub_step=52, sig_text=signature_text, sig_sz=28, sig_y=H - 126, sig_fg=_p43._hex_rgba(acc_hex if is_dark else sub_hex, 224), sig_line_rgba=None, boxes=boxes)
        return base, sl, boxes, f"archival_pal_{pal_i % len(_p43.EDITORIAL_PALETTES)}_lm{lm_a}"

    if style == "cinematic":
        bp = cin_h % len(CINEMATIC_MUSEUM_PALETTES)
        cands = [((bp + o) % len(CINEMATIC_MUSEUM_PALETTES), 0) for o in range(len(CINEMATIC_MUSEUM_PALETTES))] if vframe_p is not None else [((bp + o) % len(CINEMATIC_MUSEUM_PALETTES), ((cin_h // 6) + v) % 3) for o in range(len(CINEMATIC_MUSEUM_PALETTES)) for v in range(3)]
    elif style == "contrast":
        bp = cin_h % len(CONTRAST_MUSEUM_PALETTES)
        cands = [((bp + o) % len(CONTRAST_MUSEUM_PALETTES), v) for v in (0, 1) for o in range(len(CONTRAST_MUSEUM_PALETTES))]
    else:
        bp = (s_hash + (0 if is_season_omnibus else ep_num * 3)) % len(_p43.EDITORIAL_PALETTES)
        cands = [((bp + o) % len(_p43.EDITORIAL_PALETTES), (s_hash + ep_num + v) % 2) for o in range(len(_p43.EDITORIAL_PALETTES)) for v in range(2)]
    cands = cands[:1] if not all_peers else cands[:8]

    best_key, best = None, {}
    for pal_i, var_i in cands:
        base, s_lines, placed, acc_used = _render_variant(pal_i, var_i)
        if viol := [n for n, b in placed if boxes_intersect(b, safe_zone)]:
            if len(cands) == 1:
                raise RuntimeError(f"16:9 safe-zone violation in {out_jpg}: {viol}")
            continue
        if not all_peers:
            best = {"base": base, "sub_lines": s_lines, "pal_idx": pal_i, "layout_mode": var_i, "style_used": acc_used, "min_d": 64, "max_c": 0.0, "ok": True}
            break
        dh, vec = _p43.compute_cover_dhash(base), _p43.compute_cover_rgb_vec(base)
        min_d, max_c = min(_p43.dhash_hamming(dh, p[1]) for p in all_peers), max(_p43.cosine_similarity(vec, p[2]) for p in all_peers)
        ok = int(min_d >= min_dhash_dist and max_c < max_cos_sim)
        key = (ok, min_d, -max_c)
        if best_key is None or key > best_key:
            best_key, best = key, {"base": base, "sub_lines": s_lines, "pal_idx": pal_i, "layout_mode": var_i, "style_used": acc_used, "min_d": min_d, "max_c": round(max_c, 4), "ok": bool(ok)}
    if not best:
        raise RuntimeError(f"16:9 cover failed all safe-zone candidates for {out_jpg}")
    buf = io.BytesIO()
    best["base"].convert("RGB").save(buf, format="JPEG", quality=93, optimize=True)
    jpg_bytes = buf.getvalue()
    sha = _p43._atomic_write_bytes(out_jpg, jpg_bytes)
    if _p43.read_image_dimensions_fast(out_jpg) != (W, H):
        raise RuntimeError(f"16:9 cover readback size mismatch on {out_jpg}")
    return {
        "account_id": account_id, "cover_edition": BILI_COVER_EDITION, "cover_style": style,
        "style_used": best["style_used"], "cover_dimensions": [W, H], "duration_pill_safe_zone_px": list(safe_zone),
        "safe_zone_clear": True, "palette_index": int(best["pal_idx"]), "layout_mode": int(best["layout_mode"]),
        "used_video_frame": bool(style == "cinematic" and vframe_p is not None and int(best["layout_mode"]) == 0),
        "pill_text": pill_text, "headline": h_lines, "subtitle": best["sub_lines"],
        "cutouts": [p.parent.parent.parent.name if p.name in ("payload.webp", "payload.png") else p.stem for p in cutouts],
        "visual_dedup": {"ok": bool(best["ok"]), "peer_count": len(all_peers), "min_dhash_dist": int(best["min_d"]), "max_cos_sim": float(best["max_c"])},
        "cover_sha256": sha, "size_bytes": len(jpg_bytes),
    }
