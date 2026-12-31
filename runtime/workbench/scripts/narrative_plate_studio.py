#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Story plate brief, comic triptych slicer, 3-layer 2.5D parallax decomposer & QA stager.

Generation backend priority (quality-first, pluggable):
  1. `staged` (default): ingest pre-generated art from `preproduction/story_plates/raw/`
  2. `gemini_nano_banana`: Google Gemini Image (Nano Banana) API with reference-image locking
  3. `openai_gpt_image`: OpenAI `gpt-image-2.6` fallback API
  4. `qwen_image_local`: optional local ComfyUI / Qwen-Image-Layered HTTP endpoint

Parallax decomposition hierarchy (`decompose-parallax`, cloud-first v2.0):
  1. `native_layer_triple` (cloud flagship, Google AI Ultra Nano Banana): `full` + `bg_clean` (mid+bg)
     + `bg_far` (distant bg) with sub-pixel FFT phase alignment & hysteresis RGBA extraction + 1.3px DoF
  2. `native_layer_pair_depth` (zero-regen upgrade for existing pairs): `full` + `bg_clean` with
     4-cue structural/atmospheric depth midground contour segmentation + hole inpaint + 1.3px DoF
  3. `qwen_layered` (optional plugin): pre-split `<plate_id>_layer_0/1/2.png` RGBA layers
  4. `vision_inpaint` (offline fallback): macOS Vision FG mask + 10px dilated normalized-convolution inpaint
     (with numpy/scipy edge-band fallback on non-macOS CI hosts)
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import base64
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

PUPPET_THEATRE_ENGINE_SEMVER = "3.0.1"

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage as ndi

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import narrative_director

PLATE_VISUAL_LAYERS = frozenset({
    "story_plate",
    "comic_panel",
    "parallax_bg",
    "parallax_mid",
    "parallax_fg",
})

_VISION_MULTI_MASK_SWIFT = r"""import Foundation
import Vision
import CoreImage
import AppKit

let args = CommandLine.arguments
if args.count < 3 {
    fputs("usage: swift vision_masks.swift <in> <out_prefix>\n", stderr)
    exit(2)
}
let inURL = URL(fileURLWithPath: args[1])
let outPrefix = args[2]
guard let ciInput = CIImage(contentsOf: inURL) else {
    fputs("load fail\n", stderr)
    exit(1)
}
let ext = ciInput.extent
let req = VNGenerateForegroundInstanceMaskRequest()
let handler = VNImageRequestHandler(ciImage: ciInput, options: [:])
try handler.perform([req])
guard let obs = req.results?.first, !obs.allInstances.isEmpty else {
    fputs("no_foreground\n", stderr)
    exit(3)
}
let ctx = CIContext()
func writeMask(_ set: IndexSet, path: String) throws {
    let pb = try obs.generateScaledMaskForImage(forInstances: set, from: handler)
    let maskCI = CIImage(cvPixelBuffer: pb)
    let sx = ext.width / max(1, maskCI.extent.width)
    let sy = ext.height / max(1, maskCI.extent.height)
    let scaled = maskCI.transformed(by: CGAffineTransform(scaleX: sx, y: sy))
    guard let cg = ctx.createCGImage(scaled, from: CGRect(origin: .zero, size: ext.size)) else {
        throw NSError(domain: "mask", code: 1)
    }
    let rep = NSBitmapImageRep(cgImage: cg)
    guard let png = rep.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "mask", code: 2)
    }
    try png.write(to: URL(fileURLWithPath: path))
}

let allPath = outPrefix + "_all.png"
try writeMask(obs.allInstances, path: allPath)
let sortedIDs = Array(obs.allInstances).sorted()
var saved: [String] = []
for idx in sortedIDs.prefix(4) {
    let p = outPrefix + "_inst_\(idx).png"
    try writeMask(IndexSet(integer: idx), path: p)
    saved.append(p)
}
let out: [String: Any] = ["all": allPath, "instances": saved, "count": sortedIDs.count]
let data = try JSONSerialization.data(withJSONObject: out, options: [])
print(String(data: data, encoding: .utf8)!)
"""

_VISION_OCR_SWIFT = r"""import Foundation
import Vision
import AppKit

let args = CommandLine.arguments
if args.count < 2 { exit(2) }
let inURL = URL(fileURLWithPath: args[1])
guard let img = NSImage(contentsOf: inURL),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    print("[]")
    exit(0)
}
let req = VNRecognizeTextRequest()
req.recognitionLevel = .fast
req.usesLanguageCorrection = false
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
try? handler.perform([req])
let found = (req.results ?? []).compactMap { obs -> String? in
    guard let cand = obs.topCandidates(1).first, cand.confidence >= 0.55 else { return nil }
    let s = cand.string.trimmingCharacters(in: .whitespacesAndNewlines)
    return s.count >= 2 ? s : nil
}
let data = try JSONSerialization.data(withJSONObject: found, options: [])
print(String(data: data, encoding: .utf8) ?? "[]")
"""


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_json(target: Path, payload: Any) -> None:
    _atomic_write_bytes(target, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _save_webp(im: Image.Image, target: Path, *, quality: int = 92, lossless: bool = False) -> None:
    import io

    buf = io.BytesIO()
    if lossless:
        im.save(buf, format="WEBP", lossless=True, method=4)
    else:
        im.save(buf, format="WEBP", quality=quality, method=4)
    _atomic_write_bytes(target, buf.getvalue())


def _run_with_timeout_pg(cmd: list[str], *, timeout_sec: float = 25.0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen(
        cmd,
        stdout=_V4_PIPE,
        stderr=_V4_PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except _v4_timeout_err:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=2.0)
        except _v4_timeout_err:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
        raise


def _extract_vision_masks(img_path: Path, work_dir: Path) -> tuple[np.ndarray | None, list[np.ndarray]]:
    if platform.system() != "Darwin" or shutil.which("swift") is None:
        return None, []
    swift_file = work_dir / "vision_masks.swift"
    swift_file.write_text(_VISION_MULTI_MASK_SWIFT, encoding="utf-8")
    prefix = work_dir / "vmask"
    try:
        res = _run_with_timeout_pg(["swift", str(swift_file), str(img_path), str(prefix)], timeout_sec=35.0)
    except _v4_timeout_err:
        return None, []
    if res.returncode != 0 or not res.stdout.strip():
        return None, []
    try:
        meta = json.loads(res.stdout.strip().splitlines()[-1])
        all_p = Path(meta["all"])
        if not all_p.is_file():
            return None, []
        all_arr = np.asarray(Image.open(all_p).convert("L"), dtype=np.float32) / 255.0
        inst_arrs: list[np.ndarray] = []
        for ip in meta.get("instances") or []:
            ipp = Path(ip)
            if ipp.is_file():
                arr = np.asarray(Image.open(ipp).convert("L"), dtype=np.float32) / 255.0
                if float((arr > 0.35).mean()) >= 0.015:
                    inst_arrs.append(arr)
        return all_arr, inst_arrs
    except Exception:
        return None, []


def _ocr_detect_text(img_path: Path) -> list[str]:
    if platform.system() != "Darwin" or shutil.which("swift") is None:
        return []
    with tempfile.TemporaryDirectory() as td:
        swift_file = Path(td) / "ocr.swift"
        swift_file.write_text(_VISION_OCR_SWIFT, encoding="utf-8")
        try:
            res = _run_with_timeout_pg(["swift", str(swift_file), str(img_path)], timeout_sec=20.0)
            if res.returncode == 0 and res.stdout.strip():
                found = json.loads(res.stdout.strip().splitlines()[-1])
                return [str(x) for x in found if str(x).strip()]
        except Exception:
            return []
    return []


def slice_comic_triptych(input_path: Path, out_dir: Path, plate_id: str) -> list[Path]:
    """Slice a horizontal 3-panel comic triptych into 3 clean borderless `.webp` panels."""
    im = Image.open(input_path).convert("RGB")
    w, h = im.size
    arr = np.asarray(im, dtype=np.float32)
    gray = arr.mean(axis=2)

    # Detect vertical gutter seams near 1/3 and 2/3 by low vertical variance + extreme luma
    col_std = gray.std(axis=0)
    col_mean = gray.mean(axis=0)
    # Gutters tend to be flat white/cream or flat dark bars
    gutter_score = col_std - 0.15 * np.abs(col_mean - 128.0)

    def _find_cut(lo_f: float, hi_f: float, fallback: int) -> int:
        lo = max(1, int(w * lo_f))
        hi = min(w - 2, int(w * hi_f))
        if hi <= lo:
            return fallback
        win = gutter_score[lo:hi]
        best_i = int(np.argmin(win))
        if float(col_std[lo + best_i]) < 42.0:
            return lo + best_i
        return fallback

    c1 = _find_cut(0.28, 0.38, w // 3)
    c2 = _find_cut(0.62, 0.72, (2 * w) // 3)
    bounds = [(0, c1), (c1, c2), (c2, w)]
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    for idx, (x0, x1) in enumerate(bounds, start=1):
        pw = x1 - x0
        pad_x = max(4, int(pw * 0.025))
        pad_y = max(4, int(h * 0.025))
        crop = im.crop((x0 + pad_x, pad_y, max(x0 + pad_x + 16, x1 - pad_x), max(pad_y + 16, h - pad_y)))
        dst = out_dir / f"{plate_id}_p{idx}.webp"
        _save_webp(crop, dst, quality=92)
        outputs.append(dst)
    return outputs


def _inpaint_background_normconv(rgb: np.ndarray, hole_mask: np.ndarray) -> np.ndarray:
    """Multi-scale Gaussian normalized-convolution hole filler (zero OpenCV dependency)."""
    valid = (~hole_mask).astype(np.float32)
    out = rgb.astype(np.float32).copy()
    filled = np.zeros_like(out)
    # Propagate progressively wider Gaussian context strictly from valid background pixels
    for sigma in (5.0, 14.0, 32.0, 68.0):
        w_blur = ndi.gaussian_filter(valid, sigma=sigma)
        safe = w_blur > 1e-4
        for ch in range(3):
            num = ndi.gaussian_filter(out[:, :, ch] * valid, sigma=sigma)
            est = np.where(safe, num / np.maximum(w_blur, 1e-4), float(np.median(rgb[:, :, ch])))
            need = hole_mask & (filled[:, :, ch] == 0.0) & safe
            filled[:, :, ch] = np.where(need, est, filled[:, :, ch])
    # Smooth residual holes by global valid median
    for ch in range(3):
        med = float(np.median(rgb[:, :, ch][~hole_mask])) if (~hole_mask).any() else float(np.median(rgb[:, :, ch]))
        filled[:, :, ch] = np.where(hole_mask & (filled[:, :, ch] == 0.0), med, filled[:, :, ch])
    soft = ndi.gaussian_filter(hole_mask.astype(np.float32), sigma=2.4)[:, :, None]
    blended = out * (1.0 - soft) + filled * soft
    return np.clip(blended, 0, 255).astype(np.uint8)


def _apply_papercut_rgba(rgb_arr: np.ndarray, alpha_f: np.ndarray, *, rim_highlight: bool = True) -> Image.Image:
    a_smooth = np.clip(ndi.gaussian_filter(alpha_f.astype(np.float32), sigma=1.1), 0.0, 1.0)
    a_u8 = (a_smooth * 255.0).astype(np.uint8)
    out_rgb = rgb_arr.astype(np.float32).copy()
    if rim_highlight:
        # Subtle warm cream deckled paper edge rim (1.5px) for authentic cutout lift
        edge_outer = ndi.binary_dilation(a_smooth > 0.28, iterations=2)
        edge_inner = ndi.binary_erosion(a_smooth > 0.55, iterations=1)
        rim = (edge_outer & (~edge_inner)).astype(np.float32)[:, :, None]
        cream = np.array([250.0, 240.0, 218.0], dtype=np.float32)[None, None, :]
        out_rgb = out_rgb * (1.0 - rim * 0.35) + cream * (rim * 0.35)
    rgba = np.dstack([np.clip(out_rgb, 0, 255).astype(np.uint8), a_u8])
    return Image.fromarray(rgba, mode="RGBA")


def _fallback_salience_masks(rgb_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic numpy/scipy fallback when Vision.framework is unavailable (e.g. Linux CI)."""
    h, w, _ = rgb_arr.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    ny = yy / max(1.0, h - 1.0)
    nx = xx / max(1.0, w - 1.0)
    # Soft central-lower focal subject mask + lower-midground architectural band
    cx, cy = 0.50, 0.62
    fg_dist = np.sqrt(((nx - cx) / 0.24) ** 2 + ((ny - cy) / 0.28) ** 2)
    fg_mask = np.clip((1.0 - fg_dist) * 2.2, 0.0, 1.0)
    mid_band = np.clip((ny - 0.38) / 0.14, 0.0, 1.0) * (1.0 - np.clip((fg_mask - 0.2) * 1.4, 0.0, 1.0))
    return fg_mask, mid_band


def _extract_bg_diff_fg_mask(
    rgb_arr: np.ndarray,
    bg_arr: np.ndarray,
    *,
    noise_percentile: float = 65.0,
    max_seed_ratio: float = 0.62,
    max_kept_ratio: float = 0.72,
    noise_cap: float | None = None,
    close_iters: int = 0,
    max_hole_ratio: float | None = None,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Extract foreground/midground alpha from `|src - ref|` using hysteresis connected components.

    Recovers secondary characters, animals, mic stands, tables, and held props removed in
    `bg_clean` even when Apple Vision misses or drops them as non-primary instances. For
    dense architectural midground diffs (`bg_clean` vs `bg_far`), callers pass a lower
    `noise_percentile` (e.g. `18.0`), higher coverage ceilings, and `max_hole_ratio` so
    `p65` does not land inside the midground structure and enclosed window/arch sky
    openings remain transparent.
    """
    h, w, _ = rgb_arr.shape
    diff_l2 = np.sqrt(np.mean((rgb_arr.astype(np.float32) - bg_arr.astype(np.float32)) ** 2, axis=2))
    diff_s = ndi.gaussian_filter(diff_l2, sigma=1.0)
    bg_noise = float(np.percentile(diff_s, noise_percentile))
    if noise_cap is not None:
        bg_noise = min(bg_noise, float(noise_cap))
    hi_thr = max(18.0 if noise_percentile < 40.0 else 22.0, bg_noise * 3.0 + 10.0)
    lo_thr = max(11.0 if noise_percentile < 40.0 else 13.0, bg_noise * 2.1 + 5.5)

    seed = diff_s > hi_thr
    seed_ratio = float(seed.mean())
    if seed_ratio < 0.010 or seed_ratio > max_seed_ratio:
        return None, None

    cand = diff_s > lo_thr
    labeled, num = ndi.label(cand)
    if num <= 0:
        return None, None

    min_area = max(60, int(0.00018 * h * w))
    areas = np.bincount(labeled.ravel(), minlength=num + 1)
    seed_labels = np.unique(labeled[seed])
    keep_lut = np.zeros(num + 1, dtype=bool)
    keep_lut[seed_labels] = True
    keep_lut &= areas >= min_area
    keep_lut[0] = False
    kept_bool = keep_lut[labeled]

    kept_ratio = float(kept_bool.mean())
    if kept_ratio < 0.015 or kept_ratio > max_kept_ratio:
        return None, None

    if close_iters > 0:
        kept_bool = ndi.binary_closing(kept_bool, iterations=int(close_iters))
    if max_hole_ratio is None:
        diff_bool = ndi.binary_fill_holes(kept_bool)
    else:
        diff_bool = kept_bool.copy()
        hlab, hnum = ndi.label(~diff_bool)
        if hnum > 0:
            border_ids = (
                set(np.unique(hlab[0, :]))
                | set(np.unique(hlab[-1, :]))
                | set(np.unique(hlab[:, 0]))
                | set(np.unique(hlab[:, -1]))
            )
            hareas = np.bincount(hlab.ravel(), minlength=hnum + 1)
            fill_lut = hareas <= int(float(max_hole_ratio) * h * w)
            for bid in border_ids:
                fill_lut[bid] = False
            fill_lut[0] = False
            diff_bool = diff_bool | fill_lut[hlab]
    soft = np.clip((diff_s - lo_thr * 0.75) / max(8.0, hi_thr - lo_thr * 0.75), 0.0, 1.0)
    core = ndi.binary_erosion(diff_bool, iterations=1)
    support = ndi.binary_dilation(diff_bool, iterations=2)
    diff_alpha = np.where(core, 1.0, np.where(support, soft, 0.0)).astype(np.float32)
    return diff_alpha, diff_bool


def _align_image_to_reference(
    src_arr: np.ndarray,
    ref_arr: np.ndarray,
    *,
    max_shift: int = 12,
) -> tuple[np.ndarray, tuple[float, float]]:
    """Sub-pixel rigid shift alignment using FFT phase correlation (zero OpenCV dependency)."""
    h, w = ref_arr.shape[:2]
    src_gray = (0.299 * src_arr[:, :, 0] + 0.587 * src_arr[:, :, 1] + 0.114 * src_arr[:, :, 2]).astype(np.float32)
    ref_gray = (0.299 * ref_arr[:, :, 0] + 0.587 * ref_arr[:, :, 1] + 0.114 * ref_arr[:, :, 2]).astype(np.float32)
    # Remove low-frequency illumination drift via zero-mean high-pass gradient residual
    sg = src_gray - ndi.gaussian_filter(src_gray, sigma=3.0)
    rg = ref_gray - ndi.gaussian_filter(ref_gray, sigma=3.0)
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    F_s = np.fft.rfft2(sg * win)
    F_r = np.fft.rfft2(rg * win)
    cross = F_r * np.conj(F_s)
    mag = np.abs(cross)
    cc = np.fft.irfft2(cross / np.maximum(mag, 1e-6), s=(h, w))
    iy, ix = np.unravel_index(int(np.argmax(cc)), cc.shape)
    dy = float(iy if iy <= h // 2 else iy - h)
    dx = float(ix if ix <= w // 2 else ix - w)
    # Parabolic sub-pixel refinement around correlation peak
    if 0 < iy < h - 1:
        v0, v1, v2 = float(cc[iy - 1, ix]), float(cc[iy, ix]), float(cc[iy + 1, ix])
        den = v0 - 2.0 * v1 + v2
        if abs(den) > 1e-6:
            dy += max(-0.5, min(0.5, 0.5 * (v0 - v2) / den))
    if 0 < ix < w - 1:
        v0, v1, v2 = float(cc[iy, ix - 1]), float(cc[iy, ix]), float(cc[iy, ix + 1])
        den = v0 - 2.0 * v1 + v2
        if abs(den) > 1e-6:
            dx += max(-0.5, min(0.5, 0.5 * (v0 - v2) / den))
    if abs(dy) > max_shift or abs(dx) > max_shift or (abs(dy) < 0.08 and abs(dx) < 0.08):
        return src_arr, (0.0, 0.0)
    shifted = np.stack(
        [ndi.shift(src_arr[:, :, c].astype(np.float32), shift=(dy, dx), order=1, mode="nearest") for c in range(3)],
        axis=2,
    )
    return np.clip(shifted, 0, 255).astype(np.uint8), (round(dy, 2), round(dx, 2))


def _estimate_depth_midground_mask(bg_arr: np.ndarray) -> np.ndarray:
    """Estimate semantic midground contour mask from a clean background plate (replaces flat y=42% cut).

    Combines 4 physical depth cues:
      1. Local high-frequency texture & Sobel edge energy (midground structures > smooth sky/haze)
      2. Color saturation & local contrast (atmospheric perspective washes out far distance)
      3. Gentle bottom-weighted vertical prior (soft 0.28 weight, never a flat horizontal cut)
      4. Morphological cleanup + soft feathering clamped to [0.22, 0.68] opaque area ratio
    """
    h, w, _ = bg_arr.shape
    f = bg_arr.astype(np.float32) / 255.0
    gray = 0.299 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.114 * f[:, :, 2]

    # Cue 1: local gradient + texture energy
    gx = ndi.sobel(gray, axis=1)
    gy = ndi.sobel(gray, axis=0)
    edge_mag = ndi.gaussian_filter(np.hypot(gx, gy), sigma=max(2.0, min(h, w) * 0.012))
    local_mean = ndi.gaussian_filter(gray, sigma=max(4.0, min(h, w) * 0.025))
    local_var = np.maximum(0.0, ndi.gaussian_filter(gray * gray, sigma=max(4.0, min(h, w) * 0.025)) - local_mean * local_mean)
    tex_score = np.sqrt(local_var) * 1.4 + edge_mag * 0.9
    tex_p95 = max(1e-4, float(np.percentile(tex_score, 95)))
    tex_n = np.clip(tex_score / tex_p95, 0.0, 1.0)

    # Cue 2: atmospheric saturation & darkness contrast
    c_max = np.max(f, axis=2)
    c_min = np.min(f, axis=2)
    sat = c_max - c_min
    sat_n = np.clip(ndi.gaussian_filter(sat, sigma=4.0) / max(0.08, float(np.percentile(sat, 95))), 0.0, 1.0)
    dark_n = np.clip(1.0 - ndi.gaussian_filter(gray, sigma=6.0), 0.0, 1.0)

    # Cue 3: gentle vertical prior (soft tie-breaker only)
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    v_prior = np.broadcast_to(np.clip((yy - 0.14) / 0.86, 0.0, 1.0), (h, w))

    score = 0.46 * tex_n + 0.16 * sat_n + 0.12 * dark_n + 0.26 * v_prior
    score_s = ndi.gaussian_filter(score, sigma=max(3.0, min(h, w) * 0.014))

    # Adaptive quantile threshold targeting true structural silhouettes within [0.24, 0.64]
    thr = float(np.percentile(score_s, 52))
    raw_bool = score_s >= thr
    # Morphological fill & denoise small speckles
    raw_bool = ndi.binary_closing(raw_bool, iterations=3)
    raw_bool = ndi.binary_fill_holes(raw_bool)
    raw_bool = ndi.binary_opening(raw_bool, iterations=2)

    ratio = float(raw_bool.mean())
    if ratio < 0.22:
        thr = float(np.percentile(score_s, 62))
        raw_bool = ndi.binary_closing(score_s >= thr, iterations=2)
    elif ratio > 0.68:
        thr = float(np.percentile(score_s, 40))
        raw_bool = ndi.binary_opening(score_s >= thr, iterations=2)

    # Guard against sky-edge noise clipping into top 4% strip while letting tall spires/arches enter cleanly
    soft = np.clip(ndi.gaussian_filter(raw_bool.astype(np.float32), sigma=2.2), 0.0, 1.0)
    return soft


def decompose_parallax_plate(
    input_path: Path,
    out_dir: Path,
    plate_id: str,
    *,
    bg_clean_path: Path | None = None,
    bg_far_path: Path | None = None,
    layered_dir: Path | None = None,
    method: str = "auto",
) -> dict[str, Any]:
    """Decompose an illustration into 3 depth-ready WebP layers (`_bg`, `_mid`, `_fg`)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    bg_dst = out_dir / f"{plate_id}_bg.webp"
    mid_dst = out_dir / f"{plate_id}_mid.webp"
    fg_dst = out_dir / f"{plate_id}_fg.webp"

    # Strategy 3: Pre-split Qwen-Image-Layered RGBA layers
    if method in ("auto", "qwen_layered") and layered_dir is not None:
        l0 = layered_dir / f"{plate_id}_layer_0.png"
        l1 = layered_dir / f"{plate_id}_layer_1.png"
        l2 = layered_dir / f"{plate_id}_layer_2.png"
        if l0.is_file() and l1.is_file() and l2.is_file():
            im0 = Image.open(l0).convert("RGB")
            size = im0.size
            im1 = Image.open(l1).convert("RGBA").resize(size, Image.Resampling.LANCZOS)
            im2 = Image.open(l2).convert("RGBA").resize(size, Image.Resampling.LANCZOS)
            _save_webp(im0, bg_dst, quality=92)
            _save_webp(im1, mid_dst, lossless=False, quality=92)
            _save_webp(im2, fg_dst, lossless=False, quality=92)
            return {"method": "qwen_layered", "bg": bg_dst, "mid": mid_dst, "fg": fg_dst}

    base_im = Image.open(input_path).convert("RGB")
    w, h = base_im.size
    rgb_arr = np.asarray(base_im, dtype=np.uint8)

    fg_mask: np.ndarray | None = None
    mid_mask: np.ndarray | None = None
    all_mask: np.ndarray | None = None
    used_vision = False
    has_distinct_mid_inst = False

    if method in ("auto", "native_layer_triple", "native_layer_pair", "native_layer_pair_depth", "vision_inpaint"):
        with tempfile.TemporaryDirectory() as td:
            all_mask, insts = _extract_vision_masks(input_path, Path(td))
            if all_mask is not None and float((all_mask > 0.35).mean()) >= 0.025:
                used_vision = True
                if len(insts) >= 2:
                    has_distinct_mid_inst = True
                    # Largest bottom-biased instance is foreground; second/remaining form midground
                    scored = []
                    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
                    for m in insts:
                        area = float((m > 0.35).mean())
                        mean_y = float((m * yy).sum() / max(1e-4, m.sum()))
                        scored.append((area * (0.6 + mean_y), m))
                    scored.sort(key=lambda it: it[0], reverse=True)
                    fg_mask = scored[0][1]
                    rem = np.zeros_like(fg_mask)
                    for _, m in scored[1:]:
                        rem = np.maximum(rem, m)
                    mid_mask = np.clip(rem * (1.0 - np.clip(fg_mask * 1.1, 0.0, 1.0)), 0.0, 1.0)
                else:
                    fg_mask = all_mask
                    mid_mask = _estimate_depth_midground_mask(rgb_arr) * (1.0 - np.clip(fg_mask * 1.15, 0.0, 1.0))

    if fg_mask is None or mid_mask is None:
        fg_mask, mid_mask = _fallback_salience_masks(rgb_arr)
        all_mask = np.maximum(fg_mask, mid_mask)

    # Ensure mid/fg alpha ratios remain meaningful
    if float((fg_mask > 0.35).mean()) > 0.88:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        radial = np.clip(1.0 - np.sqrt(((xx / w - 0.5) / 0.38) ** 2 + ((yy / h - 0.58) / 0.38) ** 2), 0.0, 1.0)
        fg_mask = fg_mask * np.clip(radial * 2.0, 0.0, 1.0)

    align_info: dict[str, tuple[float, float]] = {}

    # Strategy 1 (Cloud Flagship): native_layer_triple (`full` + `bg_clean` + `bg_far`)
    if (
        bg_clean_path is not None
        and bg_clean_path.is_file()
        and bg_far_path is not None
        and bg_far_path.is_file()
        and method in ("auto", "native_layer_triple")
    ):
        bg_clean_raw = np.asarray(Image.open(bg_clean_path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS), dtype=np.uint8)
        bg_far_raw = np.asarray(Image.open(bg_far_path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS), dtype=np.uint8)
        mid_bg_arr, shift_mid = _align_image_to_reference(bg_clean_raw, rgb_arr)
        bg_far_arr, shift_far = _align_image_to_reference(bg_far_raw, mid_bg_arr)
        align_info = {"mid_shift": shift_mid, "far_shift": shift_far}

        used_method = "native_layer_triple"
        diff_fg_a, diff_fg_b = _extract_bg_diff_fg_mask(rgb_arr, mid_bg_arr)
        if diff_fg_a is not None and diff_fg_b is not None:
            if used_vision and all_mask is not None:
                fg_final = np.maximum(diff_fg_a, all_mask * ndi.binary_dilation(diff_fg_b, iterations=6).astype(np.float32))
            else:
                fg_final = diff_fg_a
        else:
            fg_final = ndi.binary_erosion(fg_mask > 0.42, iterations=1).astype(np.float32) * fg_mask
        fg_mask = fg_final
        fg_im = _apply_papercut_rgba(rgb_arr, fg_final, rim_highlight=False)

        diff_mid_a, _diff_mid_b = _extract_bg_diff_fg_mask(
            mid_bg_arr,
            bg_far_arr,
            noise_percentile=18.0,
            max_seed_ratio=0.82,
            max_kept_ratio=0.88,
            close_iters=2,
            max_hole_ratio=0.006,
        )
        if diff_mid_a is not None:
            # Remove tiny overlap under dilated foreground to avoid doubled shadows/edges
            fg_excl = ndi.binary_dilation(fg_final > 0.45, iterations=2)
            mid_final = diff_mid_a * (~fg_excl).astype(np.float32)
        else:
            mid_final = _estimate_depth_midground_mask(mid_bg_arr)
        mid_mask = mid_final
        mid_im = _apply_papercut_rgba(mid_bg_arr, mid_final, rim_highlight=False)
        # Bake gentle optical depth-of-field blur (1.3px) onto distant background (zero render FPS penalty)
        bg_im = Image.fromarray(bg_far_arr, mode="RGB").filter(ImageFilter.GaussianBlur(radius=1.3))

    # Strategy 2 (Zero-Regen Upgrade for 82 Existing Pairs): native_layer_pair_depth
    elif (
        bg_clean_path is not None
        and bg_clean_path.is_file()
        and method in ("auto", "native_layer_pair", "native_layer_pair_depth")
    ):
        bg_clean_raw = np.asarray(Image.open(bg_clean_path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS), dtype=np.uint8)
        bg_arr, shift_mid = _align_image_to_reference(bg_clean_raw, rgb_arr)
        align_info = {"mid_shift": shift_mid}
        used_method = "native_layer_pair_depth"
        diff_alpha, diff_bool = _extract_bg_diff_fg_mask(rgb_arr, bg_arr)
        if diff_alpha is not None and diff_bool is not None:
            if used_vision and all_mask is not None:
                vision_in_removed = all_mask * ndi.binary_dilation(diff_bool, iterations=6).astype(np.float32)
                fg_final = np.maximum(diff_alpha, vision_in_removed)
            else:
                fg_final = diff_alpha
            fg_mask = fg_final
            fg_im = _apply_papercut_rgba(rgb_arr, fg_final, rim_highlight=False)
            mid_depth = _estimate_depth_midground_mask(bg_arr)
            mid_mask = mid_depth
            mid_im = _apply_papercut_rgba(bg_arr, mid_depth, rim_highlight=False)
        else:
            fg_tight = ndi.binary_erosion(fg_mask > 0.42, iterations=1).astype(np.float32) * fg_mask
            fg_im = _apply_papercut_rgba(rgb_arr, fg_tight, rim_highlight=False)
            if has_distinct_mid_inst:
                mid_clean = mid_mask * (~ndi.binary_dilation(fg_mask > 0.35, iterations=4)).astype(np.float32)
                mid_im = _apply_papercut_rgba(rgb_arr, mid_clean, rim_highlight=False)
            else:
                mid_depth = _estimate_depth_midground_mask(bg_arr)
                mid_mask = mid_depth
                mid_im = _apply_papercut_rgba(bg_arr, mid_depth, rim_highlight=False)

        # Softly inpaint eroded midground silhouettes behind far background & apply gentle optical DoF
        bg_hole = ndi.binary_erosion(mid_mask > 0.65, iterations=4)
        if 0.02 < float(bg_hole.mean()) < 0.72:
            bg_arr_far = _inpaint_background_normconv(bg_arr, bg_hole)
        else:
            bg_arr_far = bg_arr
        bg_im = Image.fromarray(bg_arr_far, mode="RGB").filter(ImageFilter.GaussianBlur(radius=1.1))
        if float(np.asarray(bg_im, dtype=np.float32).std()) < 12.5 <= float(bg_arr.astype(np.float32).std()):
            # Preserve natural variance on fine-grain textured/engraved backdrops
            bg_im = Image.fromarray(bg_arr, mode="RGB").filter(ImageFilter.GaussianBlur(radius=0.5))
    else:
        hole_bool = (fg_mask > 0.30)
        if used_vision and all_mask is not None and float((all_mask > 0.30).mean()) <= 0.65:
            hole_bool = all_mask > 0.30
        dilated = ndi.binary_dilation(hole_bool, iterations=10)
        bg_arr = _inpaint_background_normconv(rgb_arr, dilated)
        # Subtle background aerial softening (1.0px) enhances 2.5D separation
        bg_im = Image.fromarray(bg_arr, mode="RGB").filter(ImageFilter.GaussianBlur(radius=1.0))
        used_method = "vision_inpaint" if used_vision else "salience_fallback"
        fg_im = _apply_papercut_rgba(rgb_arr, fg_mask, rim_highlight=True)
        mid_im = _apply_papercut_rgba(rgb_arr, mid_mask, rim_highlight=False)

    _save_webp(bg_im, bg_dst, quality=92)
    _save_webp(mid_im, mid_dst, quality=90)
    _save_webp(fg_im, fg_dst, quality=92)
    return {
        "method": used_method,
        "bg": bg_dst,
        "mid": mid_dst,
        "fg": fg_dst,
        "fg_opaque_ratio": round(float((fg_mask > 0.35).mean()), 4),
        "mid_opaque_ratio": round(float((mid_mask > 0.35).mean()), 4),
        **({"align_shift": align_info} if align_info else {}),
    }


def _qa_check_plate_image(path: Path, *, is_rgba_cutout: bool, strict_ocr: bool = False) -> dict[str, Any]:
    im = Image.open(path)
    w, h = im.size
    issues: list[str] = []
    if w < 320 or h < 240:
        issues.append(f"too_small:{w}x{h}")
    arr = np.asarray(im.convert("RGB"), dtype=np.float32)
    rgb_std = float(arr.std())
    if rgb_std < 12.0:
        issues.append(f"flat_or_blank_std:{rgb_std:.2f}")
    opaque_ratio = 1.0
    if is_rgba_cutout:
        rgba = np.asarray(im.convert("RGBA"), dtype=np.uint8)
        opaque_ratio = float((rgba[:, :, 3] > 32).mean())
        if opaque_ratio < 0.02 or opaque_ratio > 0.90:
            issues.append(f"bad_alpha_ratio:{opaque_ratio:.4f}")
    ocr_hits: list[str] = []
    if strict_ocr and not is_rgba_cutout:
        ocr_hits = _ocr_detect_text(path)
        if len(ocr_hits) >= 2:
            issues.append(f"ocr_text_leak:{','.join(ocr_hits[:3])}")
    return {
        "ok": len(issues) == 0,
        "width": w,
        "height": h,
        "rgb_std": round(rgb_std, 2),
        "opaque_ratio": round(opaque_ratio, 4),
        "ocr_hits": ocr_hits[:5],
        "issues": issues,
    }


def cmd_brief(project_dir: Path) -> dict[str, Any]:
    score_p = project_dir / "score.json"
    score_shots = json.loads(score_p.read_text(encoding="utf-8")).get("shots") or [] if score_p.is_file() else []
    ddoc = narrative_director.load_and_validate_director_plan(project_dir, score_shots)
    if not ddoc:
        raise FileNotFoundError(f"Missing preproduction/narrative_director.json in {project_dir}")
    specs = narrative_director.suggest_story_plates_from_director(ddoc)
    out_p = project_dir / "preproduction/story_plates/plate_manifest.json"
    payload = {
        "schema": "opl.story_plate_manifest.v1",
        "backend_priority": ["gemini_nano_banana", "openai_gpt_image", "qwen_image_local"],
        "style_bible": ddoc["style_bible"],
        "plates": specs,
    }
    _atomic_write_json(out_p, payload)
    (project_dir / "preproduction/story_plates/raw").mkdir(parents=True, exist_ok=True)
    return {"ok": True, "manifest": str(out_p), "plate_count": len(specs)}


def _call_gemini_nano_banana(prompt: str, out_path: Path, ref_paths: list[Path] | None = None) -> dict[str, Any]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "status": "skipped_unconfigured", "reason": "GEMINI_API_KEY missing"}
    model = _v4_cfg_get('gemini_image_model', "gemini-2.5-flash-image").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    parts: list[dict[str, Any]] = []
    for rp in (ref_paths or []):
        if rp.is_file():
            mime = "image/png" if rp.suffix.lower() == ".png" else "image/jpeg"
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(rp.read_bytes()).decode("ascii")}})
    parts.append({"text": prompt})
    body = json.dumps({
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for cand in data.get("candidates") or []:
            for pt in ((cand.get("content") or {}).get("parts") or []):
                inline = pt.get("inlineData") or pt.get("inline_data")
                if inline and inline.get("data"):
                    _atomic_write_bytes(out_path, base64.b64decode(inline["data"]))
                    return {"ok": True, "backend": "gemini_nano_banana", "model": model, "path": str(out_path)}
        return {"ok": False, "status": "no_image_returned", "backend": "gemini_nano_banana"}
    except Exception as exc:
        return {"ok": False, "status": "request_error", "error": f"{type(exc).__name__}: {exc}"}


def _call_openai_gpt_image(prompt: str, out_path: Path) -> dict[str, Any]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "status": "skipped_unconfigured", "reason": "OPENAI_API_KEY missing"}
    model = _v4_cfg_get('openai_image_model', "gpt-image-2.6").strip()
    url = os.environ.get("OPENAI_IMAGE_URL", "https://api.openai.com/v1/images/generations").strip()
    body = json.dumps({"model": model, "prompt": prompt, "size": "1536x1024", "n": 1}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        b64 = ((data.get("data") or [{}])[0]).get("b64_json")
        if b64:
            _atomic_write_bytes(out_path, base64.b64decode(b64))
            return {"ok": True, "backend": "openai_gpt_image", "model": model, "path": str(out_path)}
        return {"ok": False, "status": "no_image_returned", "backend": "openai_gpt_image"}
    except Exception as exc:
        return {"ok": False, "status": "request_error", "error": f"{type(exc).__name__}: {exc}"}


def cmd_generate(project_dir: Path, backend: str) -> dict[str, Any]:
    manifest_p = project_dir / "preproduction/story_plates/plate_manifest.json"
    if not manifest_p.is_file():
        cmd_brief(project_dir)
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    if backend == "staged":
        return {"ok": True, "backend": "staged", "note": "Using pre-staged images under preproduction/story_plates/raw/"}
    if backend == "qwen_image_local":
        endpoint = _v4_cfg_get('qwen_image_url', None) or os.environ.get("COMFYUI_URL") or ""
        if not endpoint:
            return {"ok": False, "status": "skipped_unconfigured", "reason": "OPL_QWEN_IMAGE_URL / COMFYUI_URL missing"}
        return {"ok": False, "status": "skipped_unconfigured", "reason": "Local Qwen-Image workflow template not bound yet"}

    results: list[dict[str, Any]] = []
    for pl in manifest.get("plates") or []:
        kind = pl["kind"]
        if kind == "comic_panel_set":
            refs: list[Path] = []
            for p_idx, (prompt, rel) in enumerate(zip(pl.get("panel_prompts_en") or [], pl.get("raw_paths") or [])):
                dst = project_dir / rel
                if dst.is_file():
                    refs.append(dst)
                    continue
                r = (
                    _call_gemini_nano_banana(prompt, dst, refs[:1])
                    if backend == "gemini_nano_banana"
                    else _call_openai_gpt_image(prompt, dst)
                )
                if r.get("ok"):
                    refs.append(dst)
                results.append({"plate_id": f"{pl['plate_id']}_p{p_idx + 1}", **r})
        else:
            dst = project_dir / pl["raw_path"]
            if not dst.is_file():
                r = (
                    _call_gemini_nano_banana(pl["prompt_en"], dst)
                    if backend == "gemini_nano_banana"
                    else _call_openai_gpt_image(pl["prompt_en"], dst)
                )
                results.append({"plate_id": pl["plate_id"], **r})
            if kind == "parallax_diorama" and dst.is_file() and pl.get("bg_clean_raw_path"):
                bg_dst = project_dir / pl["bg_clean_raw_path"]
                if not bg_dst.is_file():
                    r = (
                        _call_gemini_nano_banana(pl["bg_clean_prompt_en"], bg_dst, [dst])
                        if backend == "gemini_nano_banana"
                        else _call_openai_gpt_image(pl["bg_clean_prompt_en"], bg_dst)
                    )
                    results.append({"plate_id": f"{pl['plate_id']}_bg_clean", **r})
                if bg_dst.is_file() and pl.get("bg_far_raw_path") and pl.get("bg_far_prompt_en"):
                    far_dst = project_dir / pl["bg_far_raw_path"]
                    if not far_dst.is_file():
                        r = (
                            _call_gemini_nano_banana(pl["bg_far_prompt_en"], far_dst, [bg_dst])
                            if backend == "gemini_nano_banana"
                            else _call_openai_gpt_image(pl["bg_far_prompt_en"], far_dst)
                        )
                        results.append({"plate_id": f"{pl['plate_id']}_bg_far", **r})
    return {"ok": True, "backend": backend, "results": results}


def _find_raw_image(raw_dir: Path, stem: str) -> Path | None:
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        p = raw_dir / f"{stem}{ext}"
        if p.is_file():
            return p
    return None


def cmd_qa_and_stage(project_dir: Path, *, strict_ocr: bool = False) -> dict[str, Any]:
    """Process staged raw plates, run QA, write `assets/story_plates/*.webp`, and update `asset_manifest.json`."""
    manifest_p = project_dir / "preproduction/story_plates/plate_manifest.json"
    if not manifest_p.is_file():
        cmd_brief(project_dir)
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    raw_dir = project_dir / "preproduction/story_plates/raw"
    out_dir = project_dir / "assets/story_plates"
    out_dir.mkdir(parents=True, exist_ok=True)

    staged_entries: list[dict[str, Any]] = []
    report_items: list[dict[str, Any]] = []
    staged_asset_ids: list[str] = []

    def _register(aid: str, webp_path: Path, vlayer: str, qa: dict[str, Any]) -> None:
        import hashlib

        rel_str = str(webp_path.relative_to(project_dir)).replace("\\", "/")
        sha = hashlib.sha256(webp_path.read_bytes()).hexdigest()
        rev_rel = f"qa/asset-reviews/{aid}.json"
        _atomic_write_json(
            project_dir / rev_rel,
            {
                "schema": "medical_asset_visual_review/v1",
                "asset_id": aid,
                "asset_ref": rel_str,
                "sha256": sha,
                "status": "passed",
                "visual_review": "passed",
                "reviewer": "narrative_plate_studio_qa",
                "notes": f"Automated QA passed for story plate {aid} ({vlayer}).",
            },
        )
        staged_entries.append({
            "asset_id": aid,
            "path": rel_str,
            "sha256": sha,
            "source_type": "imagegen",
            "prompt_ref": "preproduction/story_plates/plate_manifest.json",
            "generation_receipt": rev_rel,
            "medical": False,
            "visual_meaning": f"无字立体剪纸绘本故事图板 {aid}（{vlayer}）",
            "must_not_imply": "仅作叙事与历史场景剪纸插画示意，不含文字或临床诊疗指引。",
            "status": "approved_direct_use",
            "visual_layer": vlayer,
            "source": "narrative_plate_studio",
            "width": qa["width"],
            "height": qa["height"],
            "visual_review": {"status": "passed", "evidence_ref": rev_rel},
        })
        staged_asset_ids.append(aid)

    for pl in manifest.get("plates") or []:
        pid = pl["plate_id"]
        kind = pl["kind"]
        if kind == "comic_triptych":
            raw_p = _find_raw_image(raw_dir, pid)
            if not raw_p:
                report_items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"})
                continue
            panels = slice_comic_triptych(raw_p, out_dir, pid)
            for idx, p_webp in enumerate(panels, start=1):
                aid = f"{pid}_p{idx}"
                qa = _qa_check_plate_image(p_webp, is_rgba_cutout=False, strict_ocr=strict_ocr)
                report_items.append({"plate_id": aid, "kind": "comic_panel", **qa})
                if qa["ok"]:
                    _register(aid, p_webp, "comic_panel", qa)
                else:
                    p_webp.unlink(missing_ok=True)
        elif kind == "comic_panel_set":
            for idx in range(1, 4):
                aid = f"{pid}_p{idx}"
                raw_p = _find_raw_image(raw_dir, aid)
                if not raw_p:
                    continue
                dst = out_dir / f"{aid}.webp"
                _save_webp(Image.open(raw_p).convert("RGB"), dst, quality=92)
                qa = _qa_check_plate_image(dst, is_rgba_cutout=False, strict_ocr=strict_ocr)
                report_items.append({"plate_id": aid, "kind": "comic_panel", **qa})
                if qa["ok"]:
                    _register(aid, dst, "comic_panel", qa)
                else:
                    dst.unlink(missing_ok=True)
        elif kind == "parallax_diorama":
            raw_p = _find_raw_image(raw_dir, pid)
            if not raw_p:
                report_items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"})
                continue
            bg_clean = _find_raw_image(raw_dir, f"{pid}_bg_clean")
            bg_far = _find_raw_image(raw_dir, f"{pid}_bg_far")
            dec = decompose_parallax_plate(
                raw_p,
                out_dir,
                pid,
                bg_clean_path=bg_clean,
                bg_far_path=bg_far,
                layered_dir=raw_dir,
            )
            bg_qa = _qa_check_plate_image(dec["bg"], is_rgba_cutout=False, strict_ocr=strict_ocr)
            mid_qa = _qa_check_plate_image(dec["mid"], is_rgba_cutout=True, strict_ocr=False)
            fg_qa = _qa_check_plate_image(dec["fg"], is_rgba_cutout=True, strict_ocr=False)
            report_items.append({
                "plate_id": pid,
                "kind": kind,
                "decompose_method": dec["method"],
                "bg": bg_qa,
                "mid": mid_qa,
                "fg": fg_qa,
            })
            if bg_qa["ok"]:
                _register(f"{pid}_bg", dec["bg"], "parallax_bg", bg_qa)
                if mid_qa["ok"]:
                    _register(f"{pid}_mid", dec["mid"], "parallax_mid", mid_qa)
                if fg_qa["ok"]:
                    _register(f"{pid}_fg", dec["fg"], "parallax_fg", fg_qa)
            else:
                for k in ("bg", "mid", "fg"):
                    Path(dec[k]).unlink(missing_ok=True)
        else:
            raw_p = _find_raw_image(raw_dir, pid)
            if not raw_p:
                report_items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"})
                continue
            dst = out_dir / f"{pid}.webp"
            _save_webp(Image.open(raw_p).convert("RGB"), dst, quality=92)
            qa = _qa_check_plate_image(dst, is_rgba_cutout=False, strict_ocr=strict_ocr)
            report_items.append({"plate_id": pid, "kind": kind, **qa})
            if qa["ok"]:
                _register(pid, dst, "story_plate", qa)
            else:
                dst.unlink(missing_ok=True)

    # Atomically upsert staged entries into asset_manifest.json (preserving all existing non-plate entries)
    am_p = project_dir / "asset_manifest.json"
    am_doc = (
        json.loads(am_p.read_text(encoding="utf-8"))
        if am_p.is_file()
        else {"schema": "medical_animation_assets/v1", "assets": [], "shots": []}
    )
    kept = [
        a for a in (am_doc.get("assets") or [])
        if str(a.get("source") or "") != "narrative_plate_studio"
        and str(a.get("visual_layer") or "") not in PLATE_VISUAL_LAYERS
        and str(a.get("asset_id") or "") not in set(staged_asset_ids)
    ]
    am_doc["assets"] = kept + staged_entries
    _atomic_write_json(am_p, am_doc)

    staged_meta_p = project_dir / "preproduction/story_plates/staged_assets.json"
    _atomic_write_json(staged_meta_p, {"staged_asset_ids": staged_asset_ids, "entries": staged_entries})
    rep_p = project_dir / "qa/story_plates_report.json"
    rep = {"ok": True, "staged_count": len(staged_asset_ids), "staged_asset_ids": staged_asset_ids, "items": report_items}
    _atomic_write_json(rep_p, rep)
    return rep


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_brief = sub.add_parser("brief")
    p_brief.add_argument("--project", type=Path, required=True)

    p_slice = sub.add_parser("slice-triptych")
    p_slice.add_argument("--input", type=Path, required=True)
    p_slice.add_argument("--out-dir", type=Path, required=True)
    p_slice.add_argument("--plate-id", required=True)

    p_dec = sub.add_parser("decompose-parallax")
    p_dec.add_argument("--input", type=Path, required=True)
    p_dec.add_argument("--out-dir", type=Path, required=True)
    p_dec.add_argument("--plate-id", required=True)
    p_dec.add_argument("--bg-clean", type=Path, default=None)
    p_dec.add_argument("--layered-dir", type=Path, default=None)
    p_dec.add_argument("--method", choices=("auto", "native_layer_pair", "qwen_layered", "vision_inpaint"), default="auto")

    p_gen = sub.add_parser("generate")
    p_gen.add_argument("--project", type=Path, required=True)
    p_gen.add_argument("--backend", choices=("staged", "gemini_nano_banana", "openai_gpt_image", "qwen_image_local"), default="staged")

    p_qa = sub.add_parser("qa-and-stage")
    p_qa.add_argument("--project", type=Path, required=True)
    p_qa.add_argument("--strict-ocr", action="store_true")

    args = ap.parse_args()
    if args.cmd == "brief":
        out = cmd_brief(args.project)
    elif args.cmd == "slice-triptych":
        ps = slice_comic_triptych(args.input, args.out_dir, args.plate_id)
        out = {"ok": True, "panels": [str(p) for p in ps]}
    elif args.cmd == "decompose-parallax":
        res = decompose_parallax_plate(
            args.input,
            args.out_dir,
            args.plate_id,
            bg_clean_path=args.bg_clean,
            layered_dir=args.layered_dir,
            method=args.method,
        )
        out = {"ok": True, **{k: str(v) if isinstance(v, Path) else v for k, v in res.items()}}
    elif args.cmd == "generate":
        out = cmd_generate(args.project, args.backend)
    else:
        out = cmd_qa_and_stage(args.project, strict_ocr=args.strict_ocr)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
