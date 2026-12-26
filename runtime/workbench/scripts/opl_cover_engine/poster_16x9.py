#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure 1920x1080 (16:9) widescreen editorial cover renderer (account-agnostic)."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
from typing import Any, Callable
import uuid

try:
    from PIL import Image, ImageDraw, ImageOps
except ImportError:  # pragma: no cover
    Image = ImageDraw = ImageOps = None  # type: ignore[assignment]

from . import poster_4x3 as _p43

BILI_COVER_EDITION = "2026-12-22-editorial-v1-bilibili-16x9"
BILI_COVER_WIDTH = 1920
BILI_COVER_HEIGHT = 1080
BILI_DURATION_PILL_SAFE_ZONE: tuple[int, int, int, int] = (1640, 948, 1920, 1080)

CINEMATIC_MUSEUM_PALETTES: tuple[dict[str, Any], ...] = (
    {
        "name": "slate_teal_brass",
        "base": (16, 32, 44, 255),
        "spot": (42, 86, 108),
        "vig_l": (8, 16, 24),
        "vig_b": (6, 12, 18),
        "accent": (218, 174, 96),
        "pill_bg": (206, 154, 72, 245),
        "pill_fg": (22, 26, 32, 255),
        "bar": (224, 166, 78, 255),
        "sub": (231, 213, 180, 252),
        "sig": (218, 198, 162, 232),
    },
    {
        "name": "prussian_indigo_champagne",
        "base": (18, 26, 52, 255),
        "spot": (48, 68, 124),
        "vig_l": (9, 13, 28),
        "vig_b": (6, 9, 20),
        "accent": (226, 196, 128),
        "pill_bg": (214, 178, 106, 245),
        "pill_fg": (20, 24, 38, 255),
        "bar": (226, 192, 118, 255),
        "sub": (232, 222, 198, 252),
        "sig": (210, 204, 182, 232),
    },
    {
        "name": "burgundy_walnut_gold",
        "base": (46, 22, 28, 255),
        "spot": (102, 48, 56),
        "vig_l": (26, 10, 14),
        "vig_b": (18, 8, 10),
        "accent": (228, 182, 108),
        "pill_bg": (214, 158, 84, 245),
        "pill_fg": (30, 18, 18, 255),
        "bar": (228, 176, 98, 255),
        "sub": (240, 220, 188, 252),
        "sig": (222, 196, 164, 232),
    },
    {
        "name": "forest_emerald_amber",
        "base": (16, 38, 30, 255),
        "spot": (38, 92, 72),
        "vig_l": (8, 20, 16),
        "vig_b": (6, 14, 10),
        "accent": (220, 178, 100),
        "pill_bg": (208, 162, 82, 245),
        "pill_fg": (18, 28, 22, 255),
        "bar": (220, 174, 92, 255),
        "sub": (230, 222, 192, 252),
        "sig": (206, 208, 176, 232),
    },
    {
        "name": "charcoal_bronze_copper",
        "base": (32, 28, 24, 255),
        "spot": (78, 64, 52),
        "vig_l": (16, 14, 12),
        "vig_b": (12, 10, 8),
        "accent": (222, 156, 102),
        "pill_bg": (212, 144, 86, 245),
        "pill_fg": (28, 22, 18, 255),
        "bar": (224, 156, 96, 255),
        "sub": (236, 218, 192, 252),
        "sig": (216, 196, 170, 232),
    },
    {
        "name": "cobalt_jade_sage",
        "base": (16, 38, 48, 255),
        "spot": (34, 96, 102),
        "vig_l": (8, 20, 28),
        "vig_b": (6, 14, 20),
        "accent": (196, 208, 168),
        "pill_bg": (184, 198, 148, 245),
        "pill_fg": (18, 28, 32, 255),
        "bar": (198, 210, 156, 255),
        "sub": (224, 232, 212, 252),
        "sig": (202, 214, 196, 232),
    },
)

CONTRAST_MUSEUM_PALETTES: tuple[dict[str, Any], ...] = (
    {
        "name": "contrast_navy_terracotta",
        "left": (18, 30, 45, 255),
        "right": (109, 43, 31, 255),
        "accent": (228, 186, 108),
    },
    {
        "name": "contrast_emerald_ochre",
        "left": (15, 36, 31, 255),
        "right": (118, 78, 30, 255),
        "accent": (232, 204, 134),
    },
    {
        "name": "contrast_indigo_amber",
        "left": (20, 24, 52, 255),
        "right": (98, 48, 62, 255),
        "accent": (230, 194, 118),
    },
    {
        "name": "contrast_charcoal_teal",
        "left": (28, 27, 29, 255),
        "right": (28, 78, 86, 255),
        "accent": (224, 182, 104),
    },
)


def boxes_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _atomic_write_bytes(target: Path, payload: bytes) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    expected_sha = hashlib.sha256(payload).hexdigest()
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    if actual_sha != expected_sha:
        raise RuntimeError(f"Readback SHA-256 mismatch on {target}: {actual_sha} != {expected_sha}")
    return actual_sha


def extract_cover_headline_and_sub(
    xhs_title: str,
    full_title: str,
    *,
    ep_folder: str = "",
    copy_body: str = "",
    nar_doc: dict[str, Any] | None = None,
) -> tuple[list[str], str]:
    raw_hook = (xhs_title or full_title or ep_folder or "核心拆解").strip()
    raw_hook = re.sub(r"^\d{1,2}[_\-\s·：:]+", "", raw_hook)
    if "：" in raw_hook and len(raw_hook.split("：", 1)[0]) <= 7 and re.search(r"\d{2}$", raw_hook.split("：", 1)[0]):
        raw_hook = raw_hook.split("：", 1)[1].strip()
    raw_hook = raw_hook.strip("。.,，；;！!")
    h_lines = _p43.split_chinese_two_lines_smart(raw_hook)

    clean_ft = re.sub(r"^\d{1,2}[_\-\s·：:]+", "", (full_title or "").strip())
    sub_cand = clean_ft
    if "：" in clean_ft:
        p0, p1 = [x.strip() for x in clean_ft.split("：", 1)]
        sub_cand = p1 if (p0 in raw_hook or len(p1) >= len(p0)) else p0
    if (not sub_cand or sub_cand == raw_hook) and isinstance(nar_doc, dict):
        beats = nar_doc.get("beats") or []
        if beats and isinstance(beats[0], dict):
            sub_cand = str(beats[0].get("title") or "").strip()
    if (not sub_cand or sub_cand == raw_hook) and copy_body:
        first_ln = next((ln.strip() for ln in copy_body.splitlines() if ln.strip()), "")
        sub_cand = first_ln
    final_sub = (sub_cand or raw_hook).strip()
    if len(final_sub) > 34:
        best_cut = -1
        for m_p in re.finditer(r"[？?！!。；;]", final_sub[:37]):
            if m_p.end() >= 10:
                best_cut = m_p.end()
        if best_cut < 0:
            for m_c in re.finditer(r"[，,：:、]", final_sub[:36]):
                if m_c.start() >= 10:
                    best_cut = m_c.start()
        final_sub = final_sub[:best_cut].strip() if best_cut > 0 else final_sub[:34].rstrip("的了与和及或把在")
    return h_lines, final_sub


def compose_cover_16x9(
    *,
    seed_key: str,
    pill_text: str,
    headline: list[str],
    subtitle: str,
    signature_text: str,
    out_jpg: Path,
    cutout_paths: list[Path] | None = None,
    cover_style: str = "archival",
    custom_cover_path: Path | None = None,
    avoid_cover_paths: list[Path | str] | None = None,
    priority_avoid_cover_paths: list[Path | str] | None = None,
    video_frame_path: Path | str | None = None,
    safe_zone: tuple[int, int, int, int] = BILI_DURATION_PILL_SAFE_ZONE,
    width: int = BILI_COVER_WIDTH,
    height: int = BILI_COVER_HEIGHT,
    min_dhash_dist: int = 14,
    max_cos_sim: float = 0.90,
    is_season_omnibus: bool = False,
    ep_num: int = 1,
    jargon_check_fn: Callable[[str], list[str]] | None = None,
    account_id: str = "",
) -> dict[str, Any]:
    """Render native `1920x1080` (`16:9`) editorial cover with safe-zone & cross-episode MMR dedup."""
    if Image is None or ImageDraw is None or ImageOps is None:
        raise RuntimeError("Pillow is required for compose_cover_16x9")
    W, H = int(width), int(height)
    style = (cover_style or "archival").strip().lower()
    if style == "custom":
        if custom_cover_path is None or not Path(custom_cover_path).is_file():
            raise FileNotFoundError(f"Custom cover file not found: {custom_cover_path}")
        with Image.open(custom_cover_path) as cim:
            fitted = ImageOps.fit(cim.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        fitted.save(buf, format="JPEG", quality=93, optimize=True)
        jpg_bytes = buf.getvalue()
        sha = _atomic_write_bytes(out_jpg, jpg_bytes)
        with Image.open(out_jpg) as verify_im:
            if verify_im.size != (W, H):
                raise RuntimeError(f"16:9 custom cover readback size {verify_im.size} != {(W, H)}")
        return {
            "account_id": account_id,
            "cover_edition": BILI_COVER_EDITION,
            "cover_style": "custom",
            "cover_dimensions": [W, H],
            "duration_pill_safe_zone_px": list(safe_zone),
            "safe_zone_clear": True,
            "cover_sha256": sha,
            "size_bytes": len(jpg_bytes),
        }

    h_lines = [str(x).strip() for x in headline if str(x).strip()][:2] or ["核心拆解"]
    sub_raw = str(subtitle or "").strip()
    if jargon_check_fn is not None:
        jargon_hits = jargon_check_fn(" ".join([pill_text, *h_lines, sub_raw, signature_text]))
        if jargon_hits:
            raise ValueError(f"Forbidden internal craft jargon in 16:9 cover text: {jargon_hits}")

    cutouts = [Path(p) for p in (cutout_paths or []) if Path(p).is_file()]
    vframe_p = Path(video_frame_path) if video_frame_path and Path(video_frame_path).is_file() else None
    s_hash = int(hashlib.md5(f"16x9:{seed_key}".encode("utf-8")).hexdigest()[:6], 16)
    palette_bank = _p43.EDITORIAL_PALETTES
    base_pal_idx = (s_hash + (0 if is_season_omnibus else ep_num * 3)) % len(palette_bank)
    base_arch_lm = (s_hash + ep_num) % 2
    cin_h = int(hashlib.md5(f"16x9:cin:{seed_key}:{''.join(h_lines)[:16]}".encode("utf-8")).hexdigest()[:8], 16)
    base_cin_pal = cin_h % len(CINEMATIC_MUSEUM_PALETTES)
    base_cin_var = (cin_h // 6) % 3
    base_con_pal = cin_h % len(CONTRAST_MUSEUM_PALETTES)

    out_res: Path | None = None
    try:
        if out_jpg.exists():
            out_res = out_jpg.resolve()
    except OSError:
        out_res = None

    def _load_peers(raw_list: list[Path | str] | None, seen: set[Path]) -> list[tuple[str, int, list[float]]]:
        loaded: list[tuple[str, int, list[float]]] = []
        for pp_r in raw_list or []:
            pp = Path(pp_r)
            try:
                if not pp.is_file():
                    continue
                pr = pp.resolve()
                if (out_res is not None and pr == out_res) or pr in seen:
                    continue
                seen.add(pr)
                loaded.append((str(pp), _p43.compute_cover_dhash(pp), _p43.compute_cover_rgb_vec(pp)))
            except OSError:
                continue
        return loaded

    seen_peers: set[Path] = set()
    all_peers = _load_peers(priority_avoid_cover_paths, seen_peers) + _load_peers(avoid_cover_paths, seen_peers)

    def _render_variant(pal_i: int, var_i: int) -> tuple[Any, list[str], list[tuple[str, tuple[int, int, int, int]]], str]:
        placed_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        if style == "cinematic":
            cin_pal = CINEMATIC_MUSEUM_PALETTES[pal_i % len(CINEMATIC_MUSEUM_PALETTES)]
            layout_variant = var_i % 3
            ar, ag, ab = cin_pal["accent"]
            vlr, vlg, vlb = cin_pal["vig_l"]
            vbr, vbg, vbb = cin_pal["vig_b"]
            if vframe_p is not None and layout_variant == 0:
                with Image.open(vframe_p) as vraw:
                    base = ImageOps.fit(vraw.convert("RGB"), (W, H), method=Image.Resampling.LANCZOS).convert("RGBA")
                scrim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                sd = ImageDraw.Draw(scrim, "RGBA")
                for x in range(0, 1180, 4):
                    a = int(218 * (1.0 - x / 1180.0) ** 1.15)
                    sd.line([(x, 0), (x, H)], fill=(vlr, vlg, vlb, a), width=4)
                for y in range(620, H, 2):
                    a = int(196 * ((y - 620) / (H - 620)) ** 1.25)
                    sd.line([(0, y), (W, y)], fill=(vbr, vbg, vbb, a), width=2)
                base = Image.alpha_composite(base, scrim)
                text_x, max_text_w = 104, 1020
                draw = ImageDraw.Draw(base, "RGBA")
                acc_used = f"cinematic_vframe_{cin_pal['name']}"
            else:
                base = Image.new("RGBA", (W, H), cin_pal["base"])
                spot = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                sd = ImageDraw.Draw(spot, "RGBA")
                hero_cx, hero_cy = (1445, 480) if layout_variant == 0 else ((1455, 485) if layout_variant == 1 else (1440, 472))
                sr, sg, sb = cin_pal["spot"]
                for r_step in range(560, 40, -18):
                    frac = 1.0 - r_step / 560.0
                    sd.ellipse((hero_cx - r_step, hero_cy - r_step, hero_cx + r_step, hero_cy + r_step), fill=(sr, sg, sb, int(24 + 54 * frac)))
                base = Image.alpha_composite(base, spot)
                vig = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                vd = ImageDraw.Draw(vig, "RGBA")
                for x in range(0, 960, 4):
                    a = int(112 * (1.0 - x / 960.0) ** 1.4)
                    vd.line([(x, 0), (x, H)], fill=(vlr, vlg, vlb, a), width=4)
                for y in range(740, H, 2):
                    a = int(126 * ((y - 740) / (H - 740)) ** 1.4)
                    vd.line([(0, y), (W, y)], fill=(vbr, vbg, vbb, a), width=2)
                base = Image.alpha_composite(base, vig)
                draw = ImageDraw.Draw(base, "RGBA")
                if layout_variant == 0:
                    for rad, alp, lw in ((300, 118, 2), (348, 62, 1), (402, 34, 1)):
                        draw.ellipse((hero_cx - rad, hero_cy - rad, hero_cx + rad, hero_cy + rad), outline=(ar, ag, ab, alp), width=lw)
                    for gx in range(120, W, 160):
                        draw.line([(gx, 0), (gx, H)], fill=(ar, ag, ab, 12), width=1)
                    for gy in range(120, H, 160):
                        draw.line([(0, gy), (W, gy)], fill=(ar, ag, ab, 12), width=1)
                    text_x, max_text_w = 104, 960
                elif layout_variant == 1:
                    draw.rounded_rectangle((1104, 72, 1812, 892), radius=260, fill=(244, 236, 220, 228), outline=(ar, ag, ab, 185), width=4)
                    draw.rounded_rectangle((1126, 94, 1790, 870), radius=240, outline=(ar, ag, ab, 96), width=2)
                    for gy in range(140, H, 110):
                        draw.line([(0, gy), (1080, gy)], fill=(ar, ag, ab, 16), width=1)
                    text_x, max_text_w = 104, 890
                else:
                    hero_cx, hero_cy = 468, 505
                    draw.polygon([(890, 0), (W, 0), (W, H), (810, H)], fill=(vlr, vlg, vlb, 150))
                    draw.line([(890, 0), (810, H)], fill=(ar, ag, ab, 155), width=4)
                    draw.ellipse((hero_cx - 332, hero_cy - 332, hero_cx + 332, hero_cy + 332), fill=(240, 232, 214, 212), outline=(ar, ag, ab, 168), width=3)
                    draw.ellipse((hero_cx - 294, hero_cy - 294, hero_cx + 294, hero_cy + 294), outline=(ar, ag, ab, 72), width=2)
                    text_x, max_text_w = 948, 868

                if cutouts:
                    if layout_variant == 2:
                        main_sticker = _p43.prepare_diecut_sticker(cutouts[0], 560)
                        mx = max(78, min(800 - main_sticker.width, hero_cx - main_sticker.width // 2))
                        my = max(92, min(920 - main_sticker.height, hero_cy - main_sticker.height // 2))
                        base.alpha_composite(main_sticker, (mx, my))
                        placed_boxes.append(("primary_cutout", (mx, my, mx + main_sticker.width, my + main_sticker.height)))
                    elif len(cutouts) == 1:
                        main_sticker = _p43.prepare_diecut_sticker(cutouts[0], 610)
                        mx = max(1020, min(W - 110 - main_sticker.width, hero_cx - main_sticker.width // 2))
                        my = max(72, min(910 - main_sticker.height, hero_cy - main_sticker.height // 2))
                        main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                        if boxes_intersect(main_box, safe_zone):
                            my = safe_zone[1] - main_sticker.height - 20
                            main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                        base.alpha_composite(main_sticker, (mx, my))
                        placed_boxes.append(("primary_cutout", main_box))
                    else:
                        sec_sticker = _p43.prepare_diecut_sticker(cutouts[1], 240)
                        sec_rot = sec_sticker.rotate(10, expand=True, resample=Image.Resampling.BICUBIC)
                        sx = max(1080, min(W - 84 - sec_rot.width, 1685 - sec_rot.width // 2))
                        sy = max(64, min(880 - sec_rot.height, 225 - sec_rot.height // 2))
                        sec_box = (sx, sy, sx + sec_rot.width, sy + sec_rot.height)
                        if boxes_intersect(sec_box, safe_zone):
                            sy = safe_zone[1] - sec_rot.height - 20
                            sec_box = (sx, sy, sx + sec_rot.width, sy + sec_rot.height)
                        base.alpha_composite(sec_rot, (sx, sy))
                        placed_boxes.append(("secondary_cutout", sec_box))

                        main_sticker = _p43.prepare_diecut_sticker(cutouts[0], 540)
                        mx = max(1010, min(W - 120 - main_sticker.width, 1390 - main_sticker.width // 2))
                        my = max(84, min(915 - main_sticker.height, 510 - main_sticker.height // 2))
                        main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                        if boxes_intersect(main_box, safe_zone):
                            my = safe_zone[1] - main_sticker.height - 20
                            main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                        base.alpha_composite(main_sticker, (mx, my))
                        placed_boxes.append(("primary_cutout", main_box))
                acc_used = f"cinematic_{cin_pal['name']}_v{layout_variant}"

            draw = ImageDraw.Draw(base, "RGBA")
            f_pill = _p43.load_cjk_font(30, serif=False, weight="bold")
            pb = draw.textbbox((0, 0), pill_text, font=f_pill)
            pw, ph = pb[2] - pb[0] + 44, pb[3] - pb[1] + 22
            pill_y = 160
            draw.rounded_rectangle((text_x, pill_y, text_x + pw, pill_y + ph), radius=12, fill=cin_pal["pill_bg"])
            draw.text((text_x + 22, pill_y + 10 - pb[1]), pill_text, font=f_pill, fill=cin_pal["pill_fg"])
            placed_boxes.append(("kicker_pill", (text_x, pill_y, text_x + pw, pill_y + ph)))

            h_font_size = 114
            while h_font_size > 60:
                f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
                widest = max((draw.textbbox((0, 0), ln, font=f_head)[2] - draw.textbbox((0, 0), ln, font=f_head)[0]) for ln in h_lines)
                if widest <= max_text_w:
                    break
                h_font_size -= 4
            f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
            cur_y = pill_y + ph + 48
            for idx_ln, ln in enumerate(h_lines):
                draw.text((text_x + 4, cur_y + 5), ln, font=f_head, fill=(0, 0, 0, 175))
                draw.text((text_x, cur_y), ln, font=f_head, fill=(255, 253, 247, 255))
                tb = draw.textbbox((text_x, cur_y), ln, font=f_head)
                placed_boxes.append((f"headline_{idx_ln + 1}", (int(tb[0]), int(tb[1]), int(tb[2]), int(tb[3]))))
                cur_y += int(h_font_size * 1.28)
            cur_y += 24
            draw.rounded_rectangle((text_x, cur_y, text_x + 146, cur_y + 7), radius=3, fill=cin_pal["bar"])
            cur_y += 38
            f_sub = _p43.load_cjk_font(38, serif=False, weight="medium")
            s_lines = _p43.wrap_subtitle_lossless(draw, sub_raw, f_sub, max_text_w)
            for idx_s, sln in enumerate(s_lines):
                draw.text((text_x + 2, cur_y + 2), sln, font=f_sub, fill=(0, 0, 0, 130))
                draw.text((text_x, cur_y), sln, font=f_sub, fill=cin_pal["sub"])
                sb = draw.textbbox((text_x, cur_y), sln, font=f_sub)
                placed_boxes.append((f"subtitle_{idx_s + 1}", (int(sb[0]), int(sb[1]), int(sb[2]), int(sb[3]))))
                cur_y += 54
            f_sig = _p43.load_cjk_font(26, serif=False, weight="regular")
            sig_y = 960
            draw.line([(text_x, sig_y - 18), (text_x + 360, sig_y - 18)], fill=(ar, ag, ab, 110), width=2)
            draw.text((text_x, sig_y), signature_text, font=f_sig, fill=cin_pal["sig"])
            sig_b = draw.textbbox((text_x, sig_y), signature_text, font=f_sig)
            placed_boxes.append(("signature", (int(sig_b[0]), int(sig_b[1]), int(sig_b[2]), int(sig_b[3]))))
            return base, s_lines, placed_boxes, acc_used

        if style == "contrast":
            con_pal = CONTRAST_MUSEUM_PALETTES[pal_i % len(CONTRAST_MUSEUM_PALETTES)]
            car, cag, cab = con_pal["accent"]
            flipped = (var_i % 2 == 1)
            base = Image.new("RGBA", (W, H), con_pal["right"] if flipped else con_pal["left"])
            draw = ImageDraw.Draw(base, "RGBA")
            if flipped:
                draw.polygon([(0, 0), (880, 0), (760, H), (0, H)], fill=con_pal["left"])
                draw.line([(880, 0), (760, H)], fill=(car, cag, cab, 230), width=5)
                hero_cx, hero_cy = 420, 495
                text_x, max_text_w = 948, 860
            else:
                draw.polygon([(1110, 0), (W, 0), (W, H), (970, H)], fill=con_pal["right"])
                draw.line([(1110, 0), (970, H)], fill=(car, cag, cab, 230), width=5)
                hero_cx, hero_cy = 1460, 490
                text_x, max_text_w = 100, 860
            if cutouts:
                if len(cutouts) == 1:
                    main_sticker = _p43.prepare_diecut_sticker(cutouts[0], 560)
                    min_x = 80 if flipped else 1080
                    max_x = 760 if flipped else (W - 100)
                    mx = max(min_x, min(max_x - main_sticker.width, hero_cx - main_sticker.width // 2))
                    my = max(72, min(900 - main_sticker.height, hero_cy - main_sticker.height // 2))
                    main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                    if boxes_intersect(main_box, safe_zone):
                        my = safe_zone[1] - main_sticker.height - 20
                        main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
                    base.alpha_composite(main_sticker, (mx, my))
                    placed_boxes.append(("primary_cutout", main_box))
                else:
                    left_sticker = _p43.prepare_diecut_sticker(cutouts[0], 410)
                    right_sticker = _p43.prepare_diecut_sticker(cutouts[1], 350)
                    if flipped:
                        lx = max(56, min(420 - left_sticker.width, 250 - left_sticker.width // 2))
                        ly = max(120, min(880 - left_sticker.height, 495 - left_sticker.height // 2))
                        rx = max(390, min(760 - right_sticker.width, 575 - right_sticker.width // 2))
                        ry = max(110, min(880 - right_sticker.height, 470 - right_sticker.height // 2))
                    else:
                        lx = max(1065, min(1455 - left_sticker.width, 1275 - left_sticker.width // 2))
                        ly = max(120, min(880 - left_sticker.height, 495 - left_sticker.height // 2))
                        rx = max(1455, min(W - 118 - right_sticker.width, 1625 - right_sticker.width // 2))
                        ry = max(100, min(880 - right_sticker.height, 470 - right_sticker.height // 2))
                    base.alpha_composite(left_sticker, (lx, ly))
                    placed_boxes.append(("primary_cutout", (lx, ly, lx + left_sticker.width, ly + left_sticker.height)))
                    right_box = (rx, ry, rx + right_sticker.width, ry + right_sticker.height)
                    if boxes_intersect(right_box, safe_zone):
                        ry = safe_zone[1] - right_sticker.height - 20
                        right_box = (rx, ry, rx + right_sticker.width, ry + right_sticker.height)
                    base.alpha_composite(right_sticker, (rx, ry))
                    placed_boxes.append(("secondary_cutout", right_box))
            draw = ImageDraw.Draw(base, "RGBA")
            f_pill = _p43.load_cjk_font(30, serif=False, weight="bold")
            pb = draw.textbbox((0, 0), pill_text, font=f_pill)
            pw, ph = pb[2] - pb[0] + 44, pb[3] - pb[1] + 22
            pill_y = 164
            draw.rounded_rectangle((text_x, pill_y, text_x + pw, pill_y + ph), radius=12, fill=(228, 186, 108, 255))
            draw.text((text_x + 22, pill_y + 10 - pb[1]), pill_text, font=f_pill, fill=(22, 24, 28, 255))
            placed_boxes.append(("kicker_pill", (text_x, pill_y, text_x + pw, pill_y + ph)))
            h_font_size = 108
            while h_font_size > 58:
                f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
                widest = max((draw.textbbox((0, 0), ln, font=f_head)[2] - draw.textbbox((0, 0), ln, font=f_head)[0]) for ln in h_lines)
                if widest <= max_text_w:
                    break
                h_font_size -= 4
            f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
            cur_y = pill_y + ph + 48
            for idx_ln, ln in enumerate(h_lines):
                draw.text((text_x + 3, cur_y + 4), ln, font=f_head, fill=(0, 0, 0, 165))
                draw.text((text_x, cur_y), ln, font=f_head, fill=(255, 252, 244, 255))
                tb = draw.textbbox((text_x, cur_y), ln, font=f_head)
                placed_boxes.append((f"headline_{idx_ln + 1}", (int(tb[0]), int(tb[1]), int(tb[2]), int(tb[3]))))
                cur_y += int(h_font_size * 1.28)
            cur_y += 28
            f_sub = _p43.load_cjk_font(36, serif=False, weight="medium")
            s_lines = _p43.wrap_subtitle_lossless(draw, sub_raw, f_sub, max_text_w)
            for idx_s, sln in enumerate(s_lines):
                draw.text((text_x, cur_y), sln, font=f_sub, fill=(238, 218, 184, 248))
                sb = draw.textbbox((text_x, cur_y), sln, font=f_sub)
                placed_boxes.append((f"subtitle_{idx_s + 1}", (int(sb[0]), int(sb[1]), int(sb[2]), int(sb[3]))))
                cur_y += 52
            f_sig = _p43.load_cjk_font(26, serif=False, weight="regular")
            sig_y = 960
            draw.text((text_x, sig_y), signature_text, font=f_sig, fill=(218, 198, 162, 232))
            sig_b = draw.textbbox((text_x, sig_y), signature_text, font=f_sig)
            placed_boxes.append(("signature", (int(sig_b[0]), int(sig_b[1]), int(sig_b[2]), int(sig_b[3]))))
            return base, s_lines, placed_boxes, f"{con_pal['name']}_v{int(flipped)}"

        bg_hex, card_hex, acc_hex, fg_hex, sub_hex, pill_bg_hex, pill_fg_hex, is_dark = palette_bank[pal_i % len(palette_bank)]
        lm_a = var_i % 2
        base = Image.new("RGBA", (W, H), _p43._hex_rgba(bg_hex))
        draw = ImageDraw.Draw(base, "RGBA")
        draw.rounded_rectangle((56, 52, W - 56, H - 52), radius=36, fill=_p43._hex_rgba(card_hex if lm_a == 0 else bg_hex, 162 if lm_a == 0 else 255), outline=_p43._hex_rgba(acc_hex, 108), width=2)
        if lm_a == 0:
            draw.ellipse((1146, 178, 1766, 798), fill=_p43._hex_rgba(bg_hex, 224), outline=_p43._hex_rgba(acc_hex, 156), width=3)
            draw.ellipse((1178, 210, 1734, 766), outline=_p43._hex_rgba(acc_hex, 72), width=2)
            text_x, max_text_w = 124, 920
            hero_cx, hero_cy = 1456, 488
            ill_min_x, ill_max_x, ill_max_y = 1120, W - 84, 916
        else:
            draw.rounded_rectangle((1136, 128, W - 104, 916), radius=28, fill=_p43._hex_rgba(card_hex, 255), outline=_p43._hex_rgba(acc_hex, 144), width=2)
            for gx in range(1188, W - 120, 68):
                draw.line([(gx, 150), (gx, 896)], fill=_p43._hex_rgba(acc_hex, 30), width=1)
            for gy in range(168, 896, 68):
                draw.line([(1158, gy), (W - 126, gy)], fill=_p43._hex_rgba(acc_hex, 30), width=1)
            text_x, max_text_w = 124, 932
            hero_cx, hero_cy = 1474, 522
            ill_min_x, ill_max_x, ill_max_y = 1144, W - 112, 908
        for cx, cy, dx, dy in ((88, 84, 1, 1), (W - 88, 84, -1, 1), (88, H - 84, 1, -1)):
            draw.line([(cx, cy), (cx + dx * 32, cy)], fill=_p43._hex_rgba(acc_hex, 160), width=3)
            draw.line([(cx, cy), (cx, cy + dy * 32)], fill=_p43._hex_rgba(acc_hex, 160), width=3)
        if cutouts:
            main_sticker = _p43.prepare_diecut_sticker(cutouts[0], 560)
            min_my = 132 if lm_a == 1 else 92
            mx = max(ill_min_x, min(ill_max_x - main_sticker.width, hero_cx - main_sticker.width // 2))
            my = max(min_my, min(ill_max_y - main_sticker.height, hero_cy - main_sticker.height // 2))
            main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
            if boxes_intersect(main_box, safe_zone):
                my = safe_zone[1] - main_sticker.height - 16
                main_box = (mx, my, mx + main_sticker.width, my + main_sticker.height)
            base.alpha_composite(main_sticker, (mx, my))
            placed_boxes.append(("primary_cutout", main_box))
        draw = ImageDraw.Draw(base, "RGBA")
        f_pill = _p43.load_cjk_font(32, serif=False, weight="bold")
        pb = draw.textbbox((0, 0), pill_text, font=f_pill)
        pw, ph = pb[2] - pb[0] + 48, pb[3] - pb[1] + 24
        pill_y = 178
        draw.rounded_rectangle((text_x, pill_y, text_x + pw, pill_y + ph), radius=15, fill=_p43._hex_rgba(pill_bg_hex, 255))
        draw.text((text_x + 24, pill_y + 11 - pb[1]), pill_text, font=f_pill, fill=_p43._hex_rgba(pill_fg_hex, 255))
        placed_boxes.append(("series_pill", (text_x, pill_y, text_x + pw, pill_y + ph)))
        h_font_size = 92
        while h_font_size > 52:
            f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
            widest = max((draw.textbbox((0, 0), ln, font=f_head)[2] - draw.textbbox((0, 0), ln, font=f_head)[0]) for ln in h_lines)
            if widest <= max_text_w:
                break
            h_font_size -= 4
        f_head = _p43.load_cjk_font(h_font_size, serif=True, weight="bold")
        cur_y = pill_y + ph + 48
        for idx_ln, ln in enumerate(h_lines):
            if is_dark:
                draw.text((text_x + 2, cur_y + 3), ln, font=f_head, fill=(0, 0, 0, 136))
            draw.text((text_x, cur_y), ln, font=f_head, fill=_p43._hex_rgba(fg_hex, 255))
            tb = draw.textbbox((text_x, cur_y), ln, font=f_head)
            placed_boxes.append((f"headline_{idx_ln + 1}", (int(tb[0]), int(tb[1]), int(tb[2]), int(tb[3]))))
            cur_y += int(h_font_size * 1.32)
        cur_y += 22
        draw.rounded_rectangle((text_x, cur_y, text_x + 136, cur_y + 6), radius=3, fill=_p43._hex_rgba(acc_hex, 240))
        cur_y += 36
        f_sub = _p43.load_cjk_font(36, serif=False, weight="medium")
        s_lines = _p43.wrap_subtitle_lossless(draw, sub_raw, f_sub, max_text_w)
        for idx_s, sln in enumerate(s_lines):
            draw.text((text_x, cur_y), sln, font=f_sub, fill=_p43._hex_rgba(sub_hex, 246))
            sb = draw.textbbox((text_x, cur_y), sln, font=f_sub)
            placed_boxes.append((f"subtitle_{idx_s + 1}", (int(sb[0]), int(sb[1]), int(sb[2]), int(sb[3]))))
            cur_y += 52
        f_sig = _p43.load_cjk_font(28, serif=False, weight="regular")
        sig_y = H - 126
        draw.text((text_x, sig_y), signature_text, font=f_sig, fill=_p43._hex_rgba(acc_hex if is_dark else sub_hex, 224))
        sig_b = draw.textbbox((text_x, sig_y), signature_text, font=f_sig)
        placed_boxes.append(("signature", (int(sig_b[0]), int(sig_b[1]), int(sig_b[2]), int(sig_b[3]))))
        return base, s_lines, placed_boxes, f"archival_pal_{pal_i % len(palette_bank)}_lm{lm_a}"

    if style == "cinematic":
        if vframe_p is not None:
            bili_cands = [((base_cin_pal + off) % len(CINEMATIC_MUSEUM_PALETTES), 0) for off in range(len(CINEMATIC_MUSEUM_PALETTES))]
        else:
            bili_cands = [((base_cin_pal + off) % len(CINEMATIC_MUSEUM_PALETTES), (base_cin_var + v_off) % 3) for off in range(len(CINEMATIC_MUSEUM_PALETTES)) for v_off in range(3)]
    elif style == "contrast":
        bili_cands = [((base_con_pal + off) % len(CONTRAST_MUSEUM_PALETTES), v_off) for v_off in (0, 1) for off in range(len(CONTRAST_MUSEUM_PALETTES))]
    else:
        bili_cands = [((base_pal_idx + off) % len(palette_bank), (base_arch_lm + v_off) % 2) for off in range(len(palette_bank)) for v_off in range(2)]

    bili_cands = bili_cands[:1] if not all_peers else bili_cands[:8]

    best_bili: tuple[Any, ...] | None = None
    best_payload: dict[str, Any] = {}
    for pal_i, var_i in bili_cands:
        base, s_lines, placed_boxes, acc_used = _render_variant(pal_i, var_i)
        violations = [name for name, box in placed_boxes if boxes_intersect(box, safe_zone)]
        if violations:
            if len(bili_cands) == 1:
                raise RuntimeError(f"16:9 safe-zone violation in {out_jpg}: {violations}")
            continue
        if not all_peers:
            best_bili = (1, 64, 0.0)
            best_payload = {"base": base, "sub_lines": s_lines, "pal_idx": pal_i, "layout_mode": var_i, "style_used": acc_used, "min_d": 64, "max_c": 0.0, "ok": True}
            break
        dh = _p43.compute_cover_dhash(base)
        vec = _p43.compute_cover_rgb_vec(base)
        min_d = min(_p43.dhash_hamming(dh, pdh) for _ps, pdh, _pv in all_peers)
        max_c = max(_p43.cosine_similarity(vec, pv) for _ps, _pdh, pv in all_peers)
        passed = 1 if (min_d >= min_dhash_dist and max_c < max_cos_sim) else 0
        key = (passed, min_d, -max_c)
        if best_bili is None or key > best_bili:
            best_bili = key
            best_payload = {"base": base, "sub_lines": s_lines, "pal_idx": pal_i, "layout_mode": var_i, "style_used": acc_used, "min_d": min_d, "max_c": round(max_c, 4), "ok": bool(passed)}

    if not best_payload:
        raise RuntimeError(f"16:9 cover failed all safe-zone candidates for {out_jpg}")
    base = best_payload["base"]
    sub_lines = best_payload["sub_lines"]
    pal_idx = int(best_payload["pal_idx"])
    layout_mode = int(best_payload["layout_mode"])
    buf = io.BytesIO()
    base.convert("RGB").save(buf, format="JPEG", quality=93, optimize=True)
    jpg_bytes = buf.getvalue()
    sha = _atomic_write_bytes(out_jpg, jpg_bytes)
    with Image.open(out_jpg) as verify_im:
        if verify_im.size != (W, H):
            raise RuntimeError(f"16:9 cover readback size {verify_im.size} != {(W, H)}")

    return {
        "account_id": account_id,
        "cover_edition": BILI_COVER_EDITION,
        "cover_style": style,
        "style_used": best_payload["style_used"],
        "cover_dimensions": [W, H],
        "duration_pill_safe_zone_px": list(safe_zone),
        "safe_zone_clear": True,
        "palette_index": pal_idx,
        "layout_mode": layout_mode,
        "used_video_frame": bool(style == "cinematic" and vframe_p is not None and layout_mode == 0),
        "pill_text": pill_text,
        "headline": h_lines,
        "subtitle": sub_lines,
        "cutouts": [p.parent.parent.parent.name if p.name in ("payload.webp", "payload.png") else p.stem for p in cutouts],
        "visual_dedup": {
            "ok": bool(best_payload["ok"]),
            "peer_count": len(all_peers),
            "min_dhash_dist": int(best_payload["min_d"]),
            "max_cos_sim": float(best_payload["max_c"]),
        },
        "cover_sha256": sha,
        "size_bytes": len(jpg_bytes),
    }
