#!/usr/bin/env python3
"""
Pack 2.5-head stylized layered cardstock papercut presenter puppets (DomainPack-parameterized):
  - `--mode desk` (default): close-up waist-up desk presenter (`papercut-atlas.png`, `papercut-rig.json`, optional `inhaler_papercut.png`)
  - `--mode fullbody`: full-body standing presenter (`papercut-fullbody-atlas.png`, `papercut-fullbody-rig.json`)

Reads presenter `actorId` and `imageId` from `--actor-id` / `--image-id` or `DomainPack` (`--domain-pack` / `OPL_DOMAIN_PACK`).
Also exports shared `defringe_cutout_edge` utility used across papercut packing scripts.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import domain_pack as _dp  # noqa: E402
import pack_puppet_rig as ppr  # noqa: E402


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Pack 2.5-Head Layered Papercut Presenter Rig")
    p.add_argument("--mode", choices=["desk", "fullbody"], default="desk")
    p.add_argument("--parts-sheet", required=True)
    p.add_argument("--heads-sheet", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--inspect-only", action="store_true")
    p.add_argument("--config", default="")
    p.add_argument("--domain-pack", default="")
    p.add_argument("--actor-id", default="")
    p.add_argument("--image-id", default="")
    return p.parse_args()


def _resolve_presenter_ids(args: argparse.Namespace, mode: str) -> tuple[str, str]:
    pack = _dp.load_domain_pack(args.domain_pack or None)
    pres = pack.get("presenter") or {}
    actor_id = str(args.actor_id or pres.get("actor_id") or "persona_example").strip()
    default_img = (
        pres.get("fullbody_image_id") or f"{actor_id}_papercut_fullbody_v1"
        if mode == "fullbody"
        else pres.get("desk_image_id") or f"{actor_id}_papercut_v1"
    )
    image_id = str(args.image_id or default_img).strip()
    return actor_id, image_id


def defringe_cutout_edge(im: Image.Image, trim_px: int = 1, brighten_coat: bool = False) -> Image.Image:
    """Remove 1-2px outer magenta/blue-purple compression fringe from scissor-cut paper edges."""
    arr = np.array(im).astype(np.float32)
    a = arr[..., 3]
    h, w = a.shape
    opaque = a >= 220

    rgb = arr[..., :3].copy()
    cur_valid = opaque.copy()
    for _ in range(3):
        next_valid = cur_valid.copy()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            sy0, sy1 = max(0, -dy), min(h, h - dy)
            sx0, sx1 = max(0, -dx), min(w, w - dx)
            dy0, dx0 = max(0, dy), max(0, dx)
            src_v = cur_valid[sy0:sy1, sx0:sx1]
            dst_need = ~next_valid[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)]
            upd = src_v & dst_need
            if np.any(upd):
                dst_sl = rgb[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)]
                src_sl = rgb[sy0:sy1, sx0:sx1]
                dst_sl[upd] = src_sl[upd]
                next_valid[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] |= upd
        cur_valid = next_valid

    if trim_px > 0:
        inner = a >= 80
        for _ in range(trim_px):
            eroded = inner.copy()
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                sy0, sy1 = max(0, -dy), min(h, h - dy)
                sx0, sx1 = max(0, -dx), min(w, w - dx)
                dy0, dx0 = max(0, dy), max(0, dx)
                eroded[dy0 : dy0 + (sy1 - sy0), dx0 : dx0 + (sx1 - sx0)] &= inner[sy0:sy1, sx0:sx1]
            outside = ~eroded
            a = np.where(outside, a * 0.25, a)
            a = np.where(a < 28, 0.0, a)
            inner = eroded

    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    bd = (a > 0) & (~opaque)
    mag = np.maximum(0.0, np.minimum(r, b) - g)
    spill = bd & (mag > 12.0)
    rgb[spill, 0] = np.clip(rgb[spill, 0] - mag[spill] * 1.1, 0, 255)
    rgb[spill, 2] = np.clip(rgb[spill, 2] - mag[spill] * 1.1, 0, 255)

    if brighten_coat:
        lum = (rgb[..., 0] + rgb[..., 1] + rgb[..., 2]) / 3.0
        is_skin = (rgb[..., 0] - rgb[..., 1] > 12.0) & (rgb[..., 1] - rgb[..., 2] > 4.0)
        coat = (a > 20) & (~is_skin) & (lum > 120.0)
        rgb[coat, 0] = np.clip(rgb[coat, 0] * 1.07 + 12, 0, 246)
        rgb[coat, 1] = np.clip(rgb[coat, 1] * 1.06 + 10, 0, 246)
        rgb[coat, 2] = np.clip(rgb[coat, 2] * 1.01 + 4, 0, 244)

    out = np.zeros_like(arr)
    out[..., :3] = rgb
    out[..., 3] = np.clip(a, 0, 255)
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def trim_remind_forearm(im: Image.Image) -> tuple[Image.Image, float, float]:
    w, h = im.size
    arr = np.array(im)
    px_old, py_old = 0.545 * w, 0.855 * h
    poly_pts = [
        (0.490 * w, 0.0),
        (0.490 * w, 0.56 * h),
        (0.585 * w, 0.70 * h),
        (0.625 * w, 0.83 * h),
        (0.585 * w, 0.92 * h),
        (0.550 * w, float(h)),
        (float(w), float(h)),
        (float(w), 0.0),
    ]
    erase_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(erase_mask).polygon(poly_pts, fill=255)
    erase_mask = erase_mask.filter(ImageFilter.GaussianBlur(radius=0.8))
    em = np.array(erase_mask).astype(np.float32) / 255.0
    arr[..., 3] = np.clip(arr[..., 3].astype(np.float32) * (1.0 - em), 0, 255).astype(np.uint8)
    ys, xs = np.where(arr[..., 3] > 10)
    x0, y0 = max(0, int(xs.min()) - 2), max(0, int(ys.min()) - 2)
    x1, y1 = min(w, int(xs.max()) + 3), min(h, int(ys.max()) + 3)
    cropped = Image.fromarray(arr[y0:y1, x0:x1], "RGBA")
    return cropped, round((px_old - x0) / max(1, cropped.width), 4), round((py_old - y0) / max(1, cropped.height), 4)


def trim_forearm_with_elbow_cap(
    im: Image.Image,
    elbow_x: float,
    elbow_y: float,
    cap_radius: float,
    erase_poly_norm: list[tuple[float, float]],
) -> tuple[Image.Image, float, float]:
    w, h = im.size
    arr = np.array(im).astype(np.float32)
    erase_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(erase_mask).polygon([(px * w, py * h) for px, py in erase_poly_norm], fill=255)
    cap_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(cap_mask).ellipse(
        [elbow_x - cap_radius, elbow_y - cap_radius, elbow_x + cap_radius, elbow_y + cap_radius],
        fill=255,
    )
    em = (np.array(erase_mask).astype(np.float32) / 255.0) * (1.0 - np.array(cap_mask).astype(np.float32) / 255.0)
    em_img = Image.fromarray(np.clip(em * 255, 0, 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(radius=0.7))
    arr[..., 3] = np.clip(arr[..., 3] * (1.0 - np.array(em_img).astype(np.float32) / 255.0), 0, 255)
    arr_u8 = arr.astype(np.uint8)
    ys, xs = np.where(arr_u8[..., 3] > 12)
    x0, y0 = max(0, int(xs.min()) - 2), max(0, int(ys.min()) - 2)
    x1, y1 = min(w, int(xs.max()) + 3), min(h, int(ys.max()) + 3)
    cropped = Image.fromarray(arr_u8[y0:y1, x0:x1], "RGBA")
    return cropped, round((elbow_x - x0) / max(1, cropped.width), 4), round((elbow_y - y0) / max(1, cropped.height), 4)


def clean_open_palm_finger_purple(im: Image.Image) -> Image.Image:
    arr = np.array(im)
    h, w, _ = arr.shape
    yy, xx = np.mgrid[0:h, 0:w]
    roi = (xx < w * 0.30) & (yy > h * 0.65)
    r, g, b, a = arr[..., 0].astype(int), arr[..., 1].astype(int), arr[..., 2].astype(int), arr[..., 3]
    is_skin = (r - g > 12) & (g > b + 4) & (r > 130)
    arr[roi & (a > 0) & (~is_skin) & (b > g + 6)] = 0
    return Image.fromarray(arr, "RGBA")


def _extract_locked_heads(heads_raw: np.ndarray, heads_rgba: np.ndarray, heads_fg: np.ndarray, *, mirror: bool, lower_warm: bool) -> dict[str, Image.Image]:
    head_comps = ppr.connected_components(heads_fg, min_area=2000)
    if len(head_comps) != 4:
        raise SystemExit(f"Expected 4 isolated expression heads, found {len(head_comps)}")
    eh_mid, ew_mid = heads_raw.shape[0] * 0.5, heads_raw.shape[1] * 0.5
    heads: dict[str, Image.Image] = {}
    for comp in head_comps:
        if comp["cy"] < eh_mid and comp["cx"] < ew_mid:
            hname = "head_neutral"
        elif comp["cy"] < eh_mid and comp["cx"] >= ew_mid:
            hname = "head_blink"
        elif comp["cy"] >= eh_mid and comp["cx"] < ew_mid:
            hname = "head_focus"
        else:
            hname = "head_warm"
        heads[hname] = ppr.crop_component(heads_rgba, comp)
    neutral = heads["head_neutral"]
    for hname in ("head_blink", "head_focus", "head_warm"):
        heads[hname] = ppr.lock_head_to_neutral(neutral, heads[hname], lower_face_only=(lower_warm and hname == "head_warm"))
    if mirror:
        heads = {k: ImageOps.mirror(v) for k, v in heads.items()}
    return heads


def _joint_end(sx: float, sy: float, w_px: float, h_px: float, sc: float, p0: list[float], p1: list[float], rot: float) -> tuple[float, float]:
    dx0, dy0 = (p1[0] - p0[0]) * w_px * sc, (p1[1] - p0[1]) * h_px * sc
    cr, sr = math.cos(rot), math.sin(rot)
    return sx + (dx0 * cr - dy0 * sr), sy + (dx0 * sr + dy0 * cr)


def pack_desk(args: argparse.Namespace, out_dir: Path, parts_raw: np.ndarray, parts_rgba: np.ndarray, parts_fg: np.ndarray, heads_raw: np.ndarray, heads_rgba: np.ndarray, heads_fg: np.ndarray) -> None:
    actor_id, image_id = _resolve_presenter_ids(args, "desk")
    part_comps = ppr.connected_components(parts_fg, min_area=1500)
    if args.inspect_only:
        print(f"Desk parts: {len(part_comps)}")
        return
    if len(part_comps) != 7:
        raise SystemExit(f"Expected 7 desk parts, found {len(part_comps)}")
    ph_mid = parts_raw.shape[0] * 0.50
    top_row = sorted([c for c in part_comps if c["cy"] < ph_mid], key=lambda c: c["cx"])
    bot_row = sorted([c for c in part_comps if c["cy"] >= ph_mid], key=lambda c: c["cx"])
    if len(top_row) != 4 or len(bot_row) != 3:
        raise SystemExit(f"Unexpected 2-row split: top={len(top_row)} bot={len(bot_row)}")

    names = ["torso", "arm_near_upper", "arm_near_forearm_rest", "arm_near_forearm_open", "arm_near_forearm_remind", "arm_far_arm", "inhaler_papercut"]
    extracted: dict[str, Image.Image] = {}
    for name, comp in zip(names, top_row + bot_row):
        im = ppr.crop_component(parts_rgba, comp)
        extracted[name] = im if name == "inhaler_papercut" else ppr.despill_labcoat_purple(im)

    extracted["arm_near_forearm_open"] = defringe_cutout_edge(clean_open_palm_finger_purple(extracted["arm_near_forearm_open"]), trim_px=1)
    remind_clean, remind_px, remind_py = trim_remind_forearm(extracted["arm_near_forearm_remind"])
    extracted["arm_near_forearm_remind"] = defringe_cutout_edge(remind_clean, trim_px=1)
    extracted["arm_near_forearm_rest"] = defringe_cutout_edge(extracted["arm_near_forearm_rest"], trim_px=1)
    extracted["arm_near_upper"] = defringe_cutout_edge(extracted["arm_near_upper"], trim_px=1)
    extracted["torso"] = defringe_cutout_edge(extracted["torso"], trim_px=1)
    extracted["arm_far_arm"] = defringe_cutout_edge(ImageOps.mirror(extracted["arm_far_arm"]), trim_px=1, brighten_coat=True)

    inhaler_im = defringe_cutout_edge(extracted.pop("inhaler_papercut"), trim_px=2)
    inhaler_im.save(out_dir / "inhaler_papercut.png", optimize=True)

    cfg: dict[str, Any] = json.loads(Path(args.config).read_text(encoding="utf-8")) if args.config and Path(args.config).is_file() else {}
    extracted.update(_extract_locked_heads(heads_raw, heads_rgba, heads_fg, mirror=False, lower_warm=bool(cfg.get("lowerFaceWarm", False))))

    atlas, placements = ppr.pack_atlas(extracted, max_width=1280, padding=12)
    atlas.save(out_dir / "papercut-atlas.png", optimize=True)

    tw, th = extracted["torso"].size
    hw, hh = extracted["head_neutral"].size
    head_scale = cfg.get("headScale", round((tw * 1.06) / max(1, hw), 3))
    near_upper_scale = cfg.get("nearUpperScale", 0.78)
    near_forearm_scale = cfg.get("nearForearmScale", 0.88)
    far_arm_scale = cfg.get("farArmScale", 0.68)
    logical_w = max(500, int(round(max(tw, hw * head_scale) * 1.65)))
    logical_h = int(round(th + hh * head_scale * 0.88 + 36))
    cx, torso_y = logical_w * 0.5, logical_h - 14

    pivots = {
        "torso": [0.50, 0.96], "head_neutral": [0.49, 0.87], "head_blink": [0.49, 0.87],
        "head_focus": [0.49, 0.87], "head_warm": [0.49, 0.87], "arm_near_upper": [0.495, 0.175],
        "arm_near_forearm_rest": [0.880, 0.155], "arm_near_forearm_open": [0.865, 0.225],
        "arm_near_forearm_remind": [remind_px, remind_py], "arm_far_arm": [0.475, 0.120],
    }
    pivots.update(cfg.get("pivots", {}))
    base_rots = {"arm_near_forearm_rest": 0.68, "arm_near_forearm_open": 0.46, "arm_near_forearm_remind": -0.44, "arm_far_arm": 0.12}
    base_rots.update(cfg.get("baseRots", {}))

    parts_spec = {
        name: {"x": px, "y": py, "w": pw, "h": ph, "pivotX": pivots.get(name, [0.5, 0.5])[0], "pivotY": pivots.get(name, [0.5, 0.5])[1],
               **({"baseRot": base_rots[name]} if name in base_rots and abs(base_rots[name]) > 1e-6 else {})}
        for name, (px, py, pw, ph) in placements.items()
    }
    nu_w, nu_h = extracted["arm_near_upper"].size
    nu_x, nu_y, nu_rot = cx + tw * 0.32, torso_y - th * 0.72, cfg.get("nearUpperRestRot", -0.04)
    nf_x, nf_y = _joint_end(nu_x, nu_y, nu_w, nu_h, near_upper_scale, pivots["arm_near_upper"], cfg.get("nearUpperElbowRatio", [0.510, 0.825]), nu_rot)
    rig = {
        "version": 1, "actorId": actor_id, "imageId": image_id,
        "logicalWidth": logical_w, "logicalHeight": logical_h, "origin": [round(cx, 1), round(torso_y + 4, 1)],
        "sourceFacesRight": False, "contentBounds": [round(cx - tw * 0.75), 18, round(cx + tw * 0.75), round(torso_y + 4)],
        "parts": parts_spec,
        "joints": {
            "torso": {"x": round(cx, 1), "y": round(torso_y, 1), "scale": 1.0},
            "head": {"x": round(cx - tw * 0.02, 1), "y": round(torso_y - th * 0.85, 1), "scale": head_scale},
            "armNearUpper": {"x": round(nu_x, 1), "y": round(nu_y, 1), "scale": near_upper_scale, "restRot": nu_rot},
            "armNearForearm": {"x": round(nf_x, 1), "y": round(nf_y, 1), "scale": near_forearm_scale, "restRot": 0.0},
            "armFarUpper": {"x": round(cx - tw * 0.21, 1), "y": round(torso_y - th * 0.65, 1), "scale": far_arm_scale, "restRot": 0.0},
        },
        "expressions": {"neutral": "head_neutral", "blink": "head_blink", "focus": "head_focus", "warm": "head_warm"},
        "forearmNearVariants": {"rest": "arm_near_forearm_rest", "open_palm": "arm_near_forearm_open", "remind": "arm_near_forearm_remind"},
        "forearmFarVariants": {"rest": "arm_far_arm"},
    }
    (out_dir / "papercut-rig.json").write_text(json.dumps(rig, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote desk papercut atlas {atlas.size}, rig JSON ({actor_id}) & inhaler to {out_dir}")


def pack_fullbody(args: argparse.Namespace, out_dir: Path, parts_raw: np.ndarray, parts_rgba: np.ndarray, parts_fg: np.ndarray, heads_raw: np.ndarray, heads_rgba: np.ndarray, heads_fg: np.ndarray) -> None:
    actor_id, image_id = _resolve_presenter_ids(args, "fullbody")
    part_comps = ppr.connected_components(parts_fg, min_area=1200)
    if args.inspect_only:
        print(f"Fullbody parts: {len(part_comps)}")
        return
    if len(part_comps) != 7:
        raise SystemExit(f"Expected 7 standing parts, found {len(part_comps)}")
    ph_mid = parts_raw.shape[0] * 0.48
    top_row = sorted([c for c in part_comps if c["cy"] < ph_mid], key=lambda c: c["cx"])
    bot_row = sorted([c for c in part_comps if c["cy"] >= ph_mid], key=lambda c: c["cx"])
    if len(top_row) != 3 or len(bot_row) != 4:
        raise SystemExit(f"Unexpected split: top={len(top_row)} bot={len(bot_row)}")

    names = ["torso", "lower_body", "arm_far_arm", "arm_near_upper", "arm_near_forearm_rest", "arm_near_forearm_open", "arm_near_forearm_present"]
    extracted: dict[str, Image.Image] = {}
    for name, comp in zip(names, top_row + bot_row):
        im = ppr.crop_component(parts_rgba, comp, pad=2)
        extracted[name] = im if name == "lower_body" else ppr.despill_labcoat_purple(im)

    rest_clean, rest_px, rest_py = trim_forearm_with_elbow_cap(extracted["arm_near_forearm_rest"], 79.0, 170.0, 44.0, [(0.0, 0.0), (0.62, 0.0), (0.55, 0.38), (0.42, 0.50), (0.0, 0.54)])
    open_clean, open_px, open_py = trim_forearm_with_elbow_cap(extracted["arm_near_forearm_open"], 98.5, 155.0, 44.5, [(0.0, 0.0), (0.56, 0.0), (0.50, 0.45), (0.40, 0.56), (0.0, 0.62)])
    pres_clean, pres_px, pres_py = trim_forearm_with_elbow_cap(extracted["arm_near_forearm_present"], 156.0, 45.5, 45.0, [(0.0, 0.0), (0.42, 0.0), (0.42, 1.0), (0.0, 1.0)])
    for k, clean_im in (("arm_near_forearm_rest", rest_clean), ("arm_near_forearm_open", open_clean), ("arm_near_forearm_present", pres_clean)):
        extracted[k] = defringe_cutout_edge(clean_im, trim_px=1)
    for k in ("arm_near_upper", "torso", "lower_body", "arm_far_arm"):
        extracted[k] = defringe_cutout_edge(extracted[k], trim_px=1)

    extracted.update(_extract_locked_heads(heads_raw, heads_rgba, heads_fg, mirror=True, lower_warm=False))
    atlas, placements = ppr.pack_atlas(extracted, max_width=1400, padding=12)
    atlas.save(out_dir / "papercut-fullbody-atlas.png", optimize=True)

    tw, th = extracted["torso"].size
    lw, lh = extracted["lower_body"].size
    hw, hh = extracted["head_neutral"].size
    head_scale, near_upper_scale, near_forearm_scale, far_arm_scale = round(435.0 / max(1, hh), 3), 0.88, 0.94, 0.75
    logical_w, foot_bottom_y = 560, 1045.0
    cx, torso_y = logical_w * 0.5, foot_bottom_y - lh + 62.0

    pivots = {
        "torso": [0.50, 0.96], "lower_body": [0.49, 0.985],
        "head_neutral": [0.51, 0.87], "head_blink": [0.51, 0.87], "head_focus": [0.51, 0.87], "head_warm": [0.51, 0.87],
        "arm_near_upper": [0.50, 0.15], "arm_near_forearm_rest": [rest_px, rest_py],
        "arm_near_forearm_open": [open_px, open_py], "arm_near_forearm_present": [pres_px, pres_py],
        "arm_far_arm": [0.15, 0.22],
    }
    base_rots = {"arm_near_forearm_rest": -0.62, "arm_near_forearm_open": -0.32, "arm_near_forearm_present": 0.06, "arm_far_arm": 0.02}
    parts_spec = {
        name: {"x": px, "y": py, "w": pw, "h": ph, "pivotX": pivots[name][0], "pivotY": pivots[name][1],
               **({"baseRot": base_rots[name]} if name in base_rots else {})}
        for name, (px, py, pw, ph) in placements.items()
    }
    nu_w, nu_h = extracted["arm_near_upper"].size
    nu_x, nu_y, nu_rot = cx - tw * 0.28 + 10.5, torso_y - th * 0.72 - 4.5, 0.04
    elbow_dist = (0.805 - 0.15) * nu_h * near_upper_scale
    joints = {
        "lowerBody": {"x": round(cx + 5.0, 1), "y": round(foot_bottom_y, 1), "scale": 1.0},
        "torso": {"x": round(cx, 1), "y": round(torso_y, 1), "scale": 1.0},
        "head": {"x": round(cx + tw * 0.04, 1), "y": round(torso_y - th * 0.87 + 2.5, 1), "scale": head_scale},
        "armNearUpper": {"x": round(nu_x, 1), "y": round(nu_y, 1), "scale": near_upper_scale, "restRot": nu_rot},
        "armNearForearm": {"x": round(nu_x - elbow_dist * math.sin(nu_rot), 1), "y": round(nu_y + elbow_dist * math.cos(nu_rot), 1), "scale": near_forearm_scale, "restRot": 0.0},
        "armFarUpper": {"x": round(cx + tw * 0.27 - 4.0, 1), "y": round(torso_y - th * 0.69 + 3.0, 1), "scale": far_arm_scale, "restRot": 0.34},
    }
    head_top = joints["head"]["y"] - hh * head_scale * 0.87
    rig = {
        "version": 1, "actorId": actor_id, "imageId": image_id,
        "logicalWidth": logical_w, "logicalHeight": int(round(foot_bottom_y + 12)),
        "origin": [round(cx, 1), round(foot_bottom_y, 1)], "sourceFacesRight": True,
        "contentBounds": [round(cx - tw * 0.85), max(12, int(round(head_top))), round(cx + tw * 1.12), round(foot_bottom_y)],
        "parts": parts_spec, "joints": joints,
        "expressions": {"neutral": "head_neutral", "blink": "head_blink", "focus": "head_focus", "warm": "head_warm"},
        "forearmNearVariants": {"rest": "arm_near_forearm_rest", "open_palm": "arm_near_forearm_open", "point_card": "arm_near_forearm_present", "remind": "arm_near_forearm_present"},
        "forearmFarVariants": {"rest": "arm_far_arm"},
    }
    (out_dir / "papercut-fullbody-rig.json").write_text(json.dumps(rig, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote fullbody papercut atlas {atlas.size} & rig JSON ({actor_id}) to {out_dir}")


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    parts_raw = np.array(Image.open(args.parts_sheet).convert("RGBA"))
    heads_raw = np.array(Image.open(args.heads_sheet).convert("RGBA"))
    parts_rgba, parts_fg = ppr.extract_foreground_mask_and_clean(parts_raw, clear_interior_magenta=False, flood_start_thresh=0.45, flood_step_thresh=0.40)
    heads_rgba, heads_fg = ppr.extract_foreground_mask_and_clean(heads_raw, clear_interior_magenta=False, flood_start_thresh=0.45, flood_step_thresh=0.40)
    if args.mode == "desk":
        pack_desk(args, out_dir, parts_raw, parts_rgba, parts_fg, heads_raw, heads_rgba, heads_fg)
    else:
        pack_fullbody(args, out_dir, parts_raw, parts_rgba, parts_fg, heads_raw, heads_rgba, heads_fg)


if __name__ == "__main__":
    main()
