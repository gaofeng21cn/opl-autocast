#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Story plate brief, comic triptych slicer, 3-layer 2.5D parallax decomposer & QA stager."""
from __future__ import annotations

import argparse, base64, hashlib, io, json, os, platform, shutil, signal, subprocess, sys, tempfile, urllib.request, uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage as ndi

from workbench_core.native_exec import PIPE_SENTINEL as _V4_PIPE, NativeTimeoutError as _v4_timeout_err
from workbench_core.node_config import get_setting as _v4_cfg_get

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path: sys.path.insert(0, str(SCRIPT_DIR))
import narrative_director

PUPPET_THEATRE_ENGINE_SEMVER = "3.0.1"
PLATE_VISUAL_LAYERS = frozenset({"story_plate", "comic_panel", "parallax_bg", "parallax_mid", "parallax_fg"})
_VISION_MULTI_MASK_SWIFT = r"""import Foundation; import Vision; import CoreImage; import AppKit
let a = CommandLine.arguments; guard a.count >= 3 else { exit(2) }
guard let ci = CIImage(contentsOf: URL(fileURLWithPath: a[1])) else { exit(1) }
let req = VNGenerateForegroundInstanceMaskRequest(); let h = VNImageRequestHandler(ciImage: ci, options: [:])
try h.perform([req]); guard let obs = req.results?.first, !obs.allInstances.isEmpty else { exit(3) }
let ctx = CIContext(); let ext = ci.extent
func wr(_ set: IndexSet, _ p: String) throws {
  let m = CIImage(cvPixelBuffer: try obs.generateScaledMaskForImage(forInstances: set, from: h))
  let sc = m.transformed(by: CGAffineTransform(scaleX: ext.width/max(1,m.extent.width), y: ext.height/max(1,m.extent.height)))
  guard let cg = ctx.createCGImage(sc, from: CGRect(origin:.zero, size:ext.size)), let d = NSBitmapImageRep(cgImage:cg).representation(using:.png, properties:[:]) else { throw NSError(domain:"m",code:1) }
  try d.write(to: URL(fileURLWithPath: p))
}
let allP = a[2] + "_all.png"; try wr(obs.allInstances, allP)
var saved: [String] = []
for i in Array(obs.allInstances).sorted().prefix(4) { let p = a[2] + "_inst_\(i).png"; try wr(IndexSet(integer:i), p); saved.append(p) }
print(String(data: try JSONSerialization.data(withJSONObject:["all":allP,"instances":saved]), encoding:.utf8)!)"""
_VISION_OCR_SWIFT = r"""import Foundation; import Vision; import AppKit
let a = CommandLine.arguments; guard a.count >= 2 else { exit(2) }
guard let cg = NSImage(contentsOf: URL(fileURLWithPath: a[1]))?.cgImage(forProposedRect:nil,context:nil,hints:nil) else { print("[]"); exit(0) }
let req = VNRecognizeTextRequest(); req.recognitionLevel = .fast; req.usesLanguageCorrection = false
try? VNImageRequestHandler(cgImage:cg,options:[:]).perform([req])
let out = (req.results ?? []).compactMap { $0.topCandidates(1).first.flatMap { $0.confidence >= 0.55 && $0.string.count >= 2 ? $0.string.trimmingCharacters(in:.whitespacesAndNewlines) : nil } }
print(String(data: try JSONSerialization.data(withJSONObject:out), encoding:.utf8) ?? "[]")"""


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh: fh.write(payload); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException: tmp.unlink(missing_ok=True); raise


_atomic_write_json = lambda target, payload: _atomic_write_bytes(target, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _save_webp(im: Image.Image, target: Path, *, quality: int = 92, lossless: bool = False) -> None:
    buf = io.BytesIO(); im.save(buf, format="WEBP", **({"lossless": True, "method": 4} if lossless else {"quality": quality, "method": 4}))
    _atomic_write_bytes(target, buf.getvalue())


def _run_swift(code: str, args: list[str], timeout_sec: float) -> str:
    if platform.system() != "Darwin" or shutil.which("swift") is None: return ""
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "s.swift"; sf.write_text(code, encoding="utf-8")
        proc = subprocess.Popen(["swift", str(sf), *args], stdout=_V4_PIPE, stderr=_V4_PIPE, text=True, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout_sec)
            return out.strip().splitlines()[-1] if (proc.returncode == 0 and out.strip()) else ""
        except _v4_timeout_err:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try: os.killpg(proc.pid, sig); proc.communicate(timeout=2.0); break
                except Exception: continue
            return ""


def _extract_vision_masks(img_path: Path, work_dir: Path) -> tuple[np.ndarray | None, list[np.ndarray]]:
    raw = _run_swift(_VISION_MULTI_MASK_SWIFT, [str(img_path), str(work_dir / "vmask")], 35.0)
    try:
        meta = json.loads(raw) if raw else {}
        if not (all_p := Path(meta.get("all") or "")).is_file(): return None, []
        all_a = np.asarray(Image.open(all_p).convert("L"), dtype=np.float32) / 255.0
        insts = [a for ip in (meta.get("instances") or []) if Path(ip).is_file() and float(((a := np.asarray(Image.open(ip).convert("L"), dtype=np.float32) / 255.0) > 0.35).mean()) >= 0.015]
        return all_a, insts
    except Exception: return None, []


def _ocr_detect_text(img_path: Path) -> list[str]:
    try: return [str(x) for x in json.loads(_run_swift(_VISION_OCR_SWIFT, [str(img_path)], 20.0) or "[]") if str(x).strip()]
    except Exception: return []


def slice_comic_triptych(input_path: Path, out_dir: Path, plate_id: str) -> list[Path]:
    im = Image.open(input_path).convert("RGB"); w, h = im.size
    gray = np.asarray(im, dtype=np.float32).mean(axis=2); col_std, col_mean = gray.std(axis=0), gray.mean(axis=0)
    score = col_std - 0.15 * np.abs(col_mean - 128.0)
    def _cut(lo_f: float, hi_f: float, fb: int) -> int:
        lo, hi = max(1, int(w * lo_f)), min(w - 2, int(w * hi_f))
        if hi <= lo: return fb
        bi = int(np.argmin(score[lo:hi]))
        return (lo + bi) if float(col_std[lo + bi]) < 42.0 else fb
    c1, c2 = _cut(0.28, 0.38, w // 3), _cut(0.62, 0.72, (2 * w) // 3)
    out_dir.mkdir(parents=True, exist_ok=True); outs = []
    for idx, (x0, x1) in enumerate(((0, c1), (c1, c2), (c2, w)), start=1):
        px, py = max(4, int((x1 - x0) * 0.025)), max(4, int(h * 0.025))
        dst = out_dir / f"{plate_id}_p{idx}.webp"
        _save_webp(im.crop((x0 + px, py, max(x0 + px + 16, x1 - px), max(py + 16, h - py))), dst, quality=92); outs.append(dst)
    return outs


def _inpaint_background_normconv(rgb: np.ndarray, hole_mask: np.ndarray) -> np.ndarray:
    valid, out, filled = (~hole_mask).astype(np.float32), rgb.astype(np.float32).copy(), np.zeros_like(rgb, dtype=np.float32)
    for sigma in (5.0, 14.0, 32.0, 68.0):
        wb = ndi.gaussian_filter(valid, sigma=sigma); safe = wb > 1e-4
        for c in range(3):
            est = np.where(safe, ndi.gaussian_filter(out[:, :, c] * valid, sigma=sigma) / np.maximum(wb, 1e-4), float(np.median(rgb[:, :, c])))
            filled[:, :, c] = np.where(hole_mask & (filled[:, :, c] == 0.0) & safe, est, filled[:, :, c])
    for c in range(3):
        med = float(np.median(rgb[:, :, c][~hole_mask])) if (~hole_mask).any() else float(np.median(rgb[:, :, c]))
        filled[:, :, c] = np.where(hole_mask & (filled[:, :, c] == 0.0), med, filled[:, :, c])
    soft = ndi.gaussian_filter(hole_mask.astype(np.float32), sigma=2.4)[:, :, None]
    return np.clip(out * (1.0 - soft) + filled * soft, 0, 255).astype(np.uint8)


def _apply_papercut_rgba(rgb_arr: np.ndarray, alpha_f: np.ndarray, *, rim_highlight: bool = True) -> Image.Image:
    a = np.clip(ndi.gaussian_filter(alpha_f.astype(np.float32), sigma=1.1), 0.0, 1.0); rgb = rgb_arr.astype(np.float32).copy()
    if rim_highlight:
        rim = (ndi.binary_dilation(a > 0.28, iterations=2) & ~ndi.binary_erosion(a > 0.55, iterations=1)).astype(np.float32)[:, :, None]
        rgb = rgb * (1.0 - rim * 0.35) + np.array([250., 240., 218.], np.float32)[None, None, :] * (rim * 0.35)
    return Image.fromarray(np.dstack([np.clip(rgb, 0, 255).astype(np.uint8), (a * 255.0).astype(np.uint8)]), mode="RGBA")


def _fallback_salience_masks(rgb_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h, w, _ = rgb_arr.shape; yy, xx = np.mgrid[0:h, 0:w].astype(np.float32); ny, nx = yy / max(1., h - 1.), xx / max(1., w - 1.)
    fg = np.clip((1.0 - np.sqrt(((nx - 0.50) / 0.24) ** 2 + ((ny - 0.62) / 0.28) ** 2)) * 2.2, 0.0, 1.0)
    return fg, np.clip((ny - 0.38) / 0.14, 0.0, 1.0) * (1.0 - np.clip((fg - 0.2) * 1.4, 0.0, 1.0))


def _extract_bg_diff_fg_mask(rgb_arr: np.ndarray, bg_arr: np.ndarray, *, noise_percentile: float = 65.0, max_seed_ratio: float = 0.62, max_kept_ratio: float = 0.72, noise_cap: float | None = None, close_iters: int = 0, max_hole_ratio: float | None = None) -> tuple[np.ndarray | None, np.ndarray | None]:
    h, w, _ = rgb_arr.shape
    ds = ndi.gaussian_filter(np.sqrt(np.mean((rgb_arr.astype(np.float32) - bg_arr.astype(np.float32)) ** 2, axis=2)), sigma=1.0)
    bn = min(float(np.percentile(ds, noise_percentile)), float(noise_cap)) if noise_cap is not None else float(np.percentile(ds, noise_percentile))
    hi, lo = max(18.0 if noise_percentile < 40.0 else 22.0, bn * 3.0 + 10.0), max(11.0 if noise_percentile < 40.0 else 13.0, bn * 2.1 + 5.5)
    seed = ds > hi
    if not (0.010 <= float(seed.mean()) <= max_seed_ratio): return None, None
    lab, num = ndi.label(ds > lo)
    if num <= 0: return None, None
    areas = np.bincount(lab.ravel(), minlength=num + 1); lut = np.zeros(num + 1, dtype=bool)
    lut[np.unique(lab[seed])] = True; lut &= areas >= max(60, int(0.00018 * h * w)); lut[0] = False; kept = lut[lab]
    if not (0.015 <= float(kept.mean()) <= max_kept_ratio): return None, None
    if close_iters > 0: kept = ndi.binary_closing(kept, iterations=int(close_iters))
    if max_hole_ratio is None: db = ndi.binary_fill_holes(kept)
    else:
        db = kept.copy(); hl, hn = ndi.label(~db)
        if hn > 0:
            fl = np.bincount(hl.ravel(), minlength=hn + 1) <= int(float(max_hole_ratio) * h * w)
            for bid in (set(np.unique(hl[0, :])) | set(np.unique(hl[-1, :])) | set(np.unique(hl[:, 0])) | set(np.unique(hl[:, -1])) | {0}): fl[bid] = False
            db |= fl[hl]
    soft = np.clip((ds - lo * 0.75) / max(8.0, hi - lo * 0.75), 0.0, 1.0)
    return np.where(ndi.binary_erosion(db, iterations=1), 1.0, np.where(ndi.binary_dilation(db, iterations=2), soft, 0.0)).astype(np.float32), db


def _align_image_to_reference(src_arr: np.ndarray, ref_arr: np.ndarray, *, max_shift: int = 12) -> tuple[np.ndarray, tuple[float, float]]:
    h, w = ref_arr.shape[:2]; g = lambda a: (0.299 * a[:, :, 0] + 0.587 * a[:, :, 1] + 0.114 * a[:, :, 2]).astype(np.float32)
    sg, rg, win = g(src_arr), g(ref_arr), np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    cr = np.fft.rfft2((rg - ndi.gaussian_filter(rg, 3.0)) * win) * np.conj(np.fft.rfft2((sg - ndi.gaussian_filter(sg, 3.0)) * win))
    cc = np.fft.irfft2(cr / np.maximum(np.abs(cr), 1e-6), s=(h, w)); iy, ix = np.unravel_index(int(np.argmax(cc)), cc.shape)
    dy, dx = float(iy if iy <= h // 2 else iy - h), float(ix if ix <= w // 2 else ix - w)
    if 0 < iy < h - 1 and abs(den := float(cc[iy - 1, ix] - 2 * cc[iy, ix] + cc[iy + 1, ix])) > 1e-6: dy += max(-0.5, min(0.5, 0.5 * float(cc[iy - 1, ix] - cc[iy + 1, ix]) / den))
    if 0 < ix < w - 1 and abs(den := float(cc[iy, ix - 1] - 2 * cc[iy, ix] + cc[iy, ix + 1])) > 1e-6: dx += max(-0.5, min(0.5, 0.5 * float(cc[iy, ix - 1] - cc[iy, ix + 1]) / den))
    if abs(dy) > max_shift or abs(dx) > max_shift or (abs(dy) < 0.08 and abs(dx) < 0.08): return src_arr, (0.0, 0.0)
    return np.clip(np.stack([ndi.shift(src_arr[:, :, c].astype(np.float32), (dy, dx), order=1, mode="nearest") for c in range(3)], axis=2), 0, 255).astype(np.uint8), (round(dy, 2), round(dx, 2))


def _estimate_depth_midground_mask(bg_arr: np.ndarray) -> np.ndarray:
    h, w, _ = bg_arr.shape; f = bg_arr.astype(np.float32) / 255.0; gray = 0.299 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.114 * f[:, :, 2]
    edge = ndi.gaussian_filter(np.hypot(ndi.sobel(gray, axis=1), ndi.sobel(gray, axis=0)), sigma=max(2.0, min(h, w) * 0.012))
    sig = max(4.0, min(h, w) * 0.025); lm = ndi.gaussian_filter(gray, sig)
    tex = np.sqrt(np.maximum(0.0, ndi.gaussian_filter(gray * gray, sig) - lm * lm)) * 1.4 + edge * 0.9
    tex_n = np.clip(tex / max(1e-4, float(np.percentile(tex, 95))), 0.0, 1.0)
    sat = np.max(f, axis=2) - np.min(f, axis=2); sat_n = np.clip(ndi.gaussian_filter(sat, 4.0) / max(0.08, float(np.percentile(sat, 95))), 0.0, 1.0)
    vp = np.broadcast_to(np.clip((np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None] - 0.14) / 0.86, 0.0, 1.0), (h, w))
    sc = ndi.gaussian_filter(0.46 * tex_n + 0.16 * sat_n + 0.12 * np.clip(1.0 - ndi.gaussian_filter(gray, 6.0), 0.0, 1.0) + 0.26 * vp, sigma=max(3.0, min(h, w) * 0.014))
    rb = ndi.binary_opening(ndi.binary_fill_holes(ndi.binary_closing(sc >= float(np.percentile(sc, 52)), iterations=3)), iterations=2)
    if float(rb.mean()) < 0.22: rb = ndi.binary_closing(sc >= float(np.percentile(sc, 62)), iterations=2)
    elif float(rb.mean()) > 0.68: rb = ndi.binary_opening(sc >= float(np.percentile(sc, 40)), iterations=2)
    return np.clip(ndi.gaussian_filter(rb.astype(np.float32), sigma=2.2), 0.0, 1.0)


def decompose_parallax_plate(input_path: Path, out_dir: Path, plate_id: str, *, bg_clean_path: Path | None = None, bg_far_path: Path | None = None, layered_dir: Path | None = None, method: str = "auto") -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True); bg_dst, mid_dst, fg_dst = out_dir / f"{plate_id}_bg.webp", out_dir / f"{plate_id}_mid.webp", out_dir / f"{plate_id}_fg.webp"
    if method in ("auto", "qwen_layered") and layered_dir is not None and all((layered_dir / f"{plate_id}_layer_{i}.png").is_file() for i in range(3)):
        im0 = Image.open(layered_dir / f"{plate_id}_layer_0.png").convert("RGB")
        _save_webp(im0, bg_dst, quality=92)
        for i, dst in ((1, mid_dst), (2, fg_dst)): _save_webp(Image.open(layered_dir / f"{plate_id}_layer_{i}.png").convert("RGBA").resize(im0.size, Image.Resampling.LANCZOS), dst, quality=92)
        return {"method": "qwen_layered", "bg": bg_dst, "mid": mid_dst, "fg": fg_dst}
    base_im = Image.open(input_path).convert("RGB"); w, h = base_im.size; rgb = np.asarray(base_im, dtype=np.uint8)
    fg_m = mid_m = all_m = None; used_v = has_mid_inst = False
    if method in ("auto", "native_layer_triple", "native_layer_pair", "native_layer_pair_depth", "vision_inpaint"):
        with tempfile.TemporaryDirectory() as td:
            all_m, insts = _extract_vision_masks(input_path, Path(td))
            if all_m is not None and float((all_m > 0.35).mean()) >= 0.025:
                used_v = True
                if len(insts) >= 2:
                    has_mid_inst = True; yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
                    scored = sorted(((float((m > 0.35).mean()) * (0.6 + float((m * yy).sum() / max(1e-4, m.sum()))), m) for m in insts), key=lambda it: it[0], reverse=True)
                    fg_m = scored[0][1]; rem = np.maximum.reduce([m for _, m in scored[1:]]); mid_m = np.clip(rem * (1.0 - np.clip(fg_m * 1.1, 0.0, 1.0)), 0.0, 1.0)
                else: fg_m = all_m; mid_m = _estimate_depth_midground_mask(rgb) * (1.0 - np.clip(fg_m * 1.15, 0.0, 1.0))
    if fg_m is None or mid_m is None: fg_m, mid_m = _fallback_salience_masks(rgb); all_m = np.maximum(fg_m, mid_m)
    if float((fg_m > 0.35).mean()) > 0.88:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        fg_m = fg_m * np.clip(np.clip(1.0 - np.sqrt(((xx / w - 0.5) / 0.38) ** 2 + ((yy / h - 0.58) / 0.38) ** 2), 0.0, 1.0) * 2.0, 0.0, 1.0)
    align_info: dict[str, tuple[float, float]] = {}
    _load_ref = lambda p: np.asarray(Image.open(p).convert("RGB").resize((w, h), Image.Resampling.LANCZOS), dtype=np.uint8)
    if bg_clean_path and bg_clean_path.is_file() and bg_far_path and bg_far_path.is_file() and method in ("auto", "native_layer_triple"):
        mid_bg, sm = _align_image_to_reference(_load_ref(bg_clean_path), rgb); bg_far, sf = _align_image_to_reference(_load_ref(bg_far_path), mid_bg)
        align_info, used_method = {"mid_shift": sm, "far_shift": sf}, "native_layer_triple"
        dfa, dfb = _extract_bg_diff_fg_mask(rgb, mid_bg)
        fg_m = (np.maximum(dfa, all_m * ndi.binary_dilation(dfb, iterations=6).astype(np.float32)) if (used_v and all_m is not None) else dfa) if (dfa is not None and dfb is not None) else ndi.binary_erosion(fg_m > 0.42, iterations=1).astype(np.float32) * fg_m
        dma, _ = _extract_bg_diff_fg_mask(mid_bg, bg_far, noise_percentile=18.0, max_seed_ratio=0.82, max_kept_ratio=0.88, close_iters=2, max_hole_ratio=0.006)
        mid_m = dma * (~ndi.binary_dilation(fg_m > 0.45, iterations=2)).astype(np.float32) if dma is not None else _estimate_depth_midground_mask(mid_bg)
        fg_im, mid_im, bg_im = _apply_papercut_rgba(rgb, fg_m, rim_highlight=False), _apply_papercut_rgba(mid_bg, mid_m, rim_highlight=False), Image.fromarray(bg_far, "RGB").filter(ImageFilter.GaussianBlur(1.3))
    elif bg_clean_path and bg_clean_path.is_file() and method in ("auto", "native_layer_pair", "native_layer_pair_depth"):
        bg_arr, sm = _align_image_to_reference(_load_ref(bg_clean_path), rgb); align_info, used_method = {"mid_shift": sm}, "native_layer_pair_depth"
        dfa, dfb = _extract_bg_diff_fg_mask(rgb, bg_arr)
        if dfa is not None and dfb is not None:
            fg_m = np.maximum(dfa, all_m * ndi.binary_dilation(dfb, iterations=6).astype(np.float32)) if (used_v and all_m is not None) else dfa
            mid_m = _estimate_depth_midground_mask(bg_arr); fg_im, mid_im = _apply_papercut_rgba(rgb, fg_m, rim_highlight=False), _apply_papercut_rgba(bg_arr, mid_m, rim_highlight=False)
        else:
            fg_im = _apply_papercut_rgba(rgb, ndi.binary_erosion(fg_m > 0.42, iterations=1).astype(np.float32) * fg_m, rim_highlight=False)
            if has_mid_inst: mid_im = _apply_papercut_rgba(rgb, mid_m * (~ndi.binary_dilation(fg_m > 0.35, iterations=4)).astype(np.float32), rim_highlight=False)
            else: mid_m = _estimate_depth_midground_mask(bg_arr); mid_im = _apply_papercut_rgba(bg_arr, mid_m, rim_highlight=False)
        hole = ndi.binary_erosion(mid_m > 0.65, iterations=4); bg_far = _inpaint_background_normconv(bg_arr, hole) if (0.02 < float(hole.mean()) < 0.72) else bg_arr
        bg_im = Image.fromarray(bg_far, "RGB").filter(ImageFilter.GaussianBlur(1.1))
        if float(np.asarray(bg_im, dtype=np.float32).std()) < 12.5 <= float(bg_arr.astype(np.float32).std()): bg_im = Image.fromarray(bg_arr, "RGB").filter(ImageFilter.GaussianBlur(0.5))
    else:
        hole = all_m > 0.30 if (used_v and all_m is not None and float((all_m > 0.30).mean()) <= 0.65) else fg_m > 0.30
        bg_im, used_method = Image.fromarray(_inpaint_background_normconv(rgb, ndi.binary_dilation(hole, iterations=10)), "RGB").filter(ImageFilter.GaussianBlur(1.0)), ("vision_inpaint" if used_v else "salience_fallback")
        fg_im, mid_im = _apply_papercut_rgba(rgb, fg_m, rim_highlight=True), _apply_papercut_rgba(rgb, mid_m, rim_highlight=False)
    _save_webp(bg_im, bg_dst, quality=92); _save_webp(mid_im, mid_dst, quality=90); _save_webp(fg_im, fg_dst, quality=92)
    return {"method": used_method, "bg": bg_dst, "mid": mid_dst, "fg": fg_dst, "fg_opaque_ratio": round(float((fg_m > 0.35).mean()), 4), "mid_opaque_ratio": round(float((mid_m > 0.35).mean()), 4), **({"align_shift": align_info} if align_info else {})}


def _qa_check_plate_image(path: Path, *, is_rgba_cutout: bool, strict_ocr: bool = False) -> dict[str, Any]:
    im = Image.open(path); w, h = im.size; issues: list[str] = []
    if w < 320 or h < 240: issues.append(f"too_small:{w}x{h}")
    if (std := float(np.asarray(im.convert("RGB"), dtype=np.float32).std())) < 12.0: issues.append(f"flat_or_blank_std:{std:.2f}")
    op = float((np.asarray(im.convert("RGBA"), dtype=np.uint8)[:, :, 3] > 32).mean()) if is_rgba_cutout else 1.0
    if is_rgba_cutout and not (0.02 <= op <= 0.90): issues.append(f"bad_alpha_ratio:{op:.4f}")
    hits = _ocr_detect_text(path) if (strict_ocr and not is_rgba_cutout) else []
    if len(hits) >= 2: issues.append(f"ocr_text_leak:{','.join(hits[:3])}")
    return {"ok": not issues, "width": w, "height": h, "rgb_std": round(std, 2), "opaque_ratio": round(op, 4), "ocr_hits": hits[:5], "issues": issues}


def cmd_brief(project_dir: Path) -> dict[str, Any]:
    shots = json.loads((project_dir / "score.json").read_text(encoding="utf-8")).get("shots") or [] if (project_dir / "score.json").is_file() else []
    if not (ddoc := narrative_director.load_and_validate_director_plan(project_dir, shots)): raise FileNotFoundError(f"Missing preproduction/narrative_director.json in {project_dir}")
    specs, out_p = narrative_director.suggest_story_plates_from_director(ddoc), project_dir / "preproduction/story_plates/plate_manifest.json"
    _atomic_write_json(out_p, {"schema": "opl.story_plate_manifest.v1", "backend_priority": ["gemini_nano_banana", "openai_gpt_image", "qwen_image_local"], "style_bible": ddoc["style_bible"], "plates": specs})
    (project_dir / "preproduction/story_plates/raw").mkdir(parents=True, exist_ok=True)
    return {"ok": True, "manifest": str(out_p), "plate_count": len(specs)}


def _call_gemini_nano_banana(prompt: str, out_path: Path, ref_paths: list[Path] | None = None) -> dict[str, Any]:
    if not (key := os.environ.get("GEMINI_API_KEY", "").strip()): return {"ok": False, "status": "skipped_unconfigured", "reason": "GEMINI_API_KEY missing"}
    model = _v4_cfg_get("gemini_image_model", "gemini-2.5-flash-image").strip()
    parts = [{"inline_data": {"mime_type": "image/png" if rp.suffix.lower() == ".png" else "image/jpeg", "data": base64.b64encode(rp.read_bytes()).decode("ascii")}} for rp in (ref_paths or []) if rp.is_file()] + [{"text": prompt}]
    req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}", data=json.dumps({"contents": [{"parts": parts}], "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]}}).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as resp: data = json.loads(resp.read().decode("utf-8"))
        for c in data.get("candidates") or []:
            for pt in ((c.get("content") or {}).get("parts") or []):
                if (inl := pt.get("inlineData") or pt.get("inline_data")) and inl.get("data"):
                    _atomic_write_bytes(out_path, base64.b64decode(inl["data"])); return {"ok": True, "backend": "gemini_nano_banana", "model": model, "path": str(out_path)}
        return {"ok": False, "status": "no_image_returned", "backend": "gemini_nano_banana"}
    except Exception as exc: return {"ok": False, "status": "request_error", "error": f"{type(exc).__name__}: {exc}"}


def _call_openai_gpt_image(prompt: str, out_path: Path) -> dict[str, Any]:
    if not (key := os.environ.get("OPENAI_API_KEY", "").strip()): return {"ok": False, "status": "skipped_unconfigured", "reason": "OPENAI_API_KEY missing"}
    model = _v4_cfg_get("openai_image_model", "gpt-image-2.6").strip()
    req = urllib.request.Request(os.environ.get("OPENAI_IMAGE_URL", "https://api.openai.com/v1/images/generations").strip(), data=json.dumps({"model": model, "prompt": prompt, "size": "1536x1024", "n": 1}).encode(), headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp: data = json.loads(resp.read().decode("utf-8"))
        if (b64 := ((data.get("data") or [{}])[0]).get("b64_json")): _atomic_write_bytes(out_path, base64.b64decode(b64)); return {"ok": True, "backend": "openai_gpt_image", "model": model, "path": str(out_path)}
        return {"ok": False, "status": "no_image_returned", "backend": "openai_gpt_image"}
    except Exception as exc: return {"ok": False, "status": "request_error", "error": f"{type(exc).__name__}: {exc}"}


def cmd_generate(project_dir: Path, backend: str) -> dict[str, Any]:
    mp = project_dir / "preproduction/story_plates/plate_manifest.json"
    if not mp.is_file(): cmd_brief(project_dir)
    if backend == "staged": return {"ok": True, "backend": "staged", "note": "Using pre-staged images under preproduction/story_plates/raw/"}
    if backend == "qwen_image_local": return {"ok": False, "status": "skipped_unconfigured", "reason": "Local Qwen-Image workflow template not bound yet" if (_v4_cfg_get("qwen_image_url", None) or os.environ.get("COMFYUI_URL")) else "OPL_QWEN_IMAGE_URL / COMFYUI_URL missing"}
    gen = lambda pr, dst, refs=None: _call_gemini_nano_banana(pr, dst, refs) if backend == "gemini_nano_banana" else _call_openai_gpt_image(pr, dst)
    results = []
    for pl in json.loads(mp.read_text(encoding="utf-8")).get("plates") or []:
        if pl["kind"] == "comic_panel_set":
            refs: list[Path] = []
            for pi, (pr, rel) in enumerate(zip(pl.get("panel_prompts_en") or [], pl.get("raw_paths") or [])):
                dst = project_dir / rel
                if dst.is_file(): refs.append(dst); continue
                r = gen(pr, dst, refs[:1]); refs.append(dst) if r.get("ok") else None; results.append({"plate_id": f"{pl['plate_id']}_p{pi+1}", **r})
        else:
            dst = project_dir / pl["raw_path"]
            if not dst.is_file(): results.append({"plate_id": pl["plate_id"], **gen(pl["prompt_en"], dst)})
            if pl["kind"] == "parallax_diorama" and dst.is_file() and pl.get("bg_clean_raw_path"):
                bg_d = project_dir / pl["bg_clean_raw_path"]
                if not bg_d.is_file(): results.append({"plate_id": f"{pl['plate_id']}_bg_clean", **gen(pl["bg_clean_prompt_en"], bg_d, [dst])})
                if bg_d.is_file() and pl.get("bg_far_raw_path") and pl.get("bg_far_prompt_en") and not (fd := project_dir / pl["bg_far_raw_path"]).is_file():
                    results.append({"plate_id": f"{pl['plate_id']}_bg_far", **gen(pl["bg_far_prompt_en"], fd, [bg_d])})
    return {"ok": True, "backend": backend, "results": results}


_find_raw_image = lambda raw_dir, stem: next((raw_dir / f"{stem}{e}" for e in (".png", ".jpg", ".jpeg", ".webp") if (raw_dir / f"{stem}{e}").is_file()), None)


def cmd_qa_and_stage(project_dir: Path, *, strict_ocr: bool = False) -> dict[str, Any]:
    mp = project_dir / "preproduction/story_plates/plate_manifest.json"
    if not mp.is_file(): cmd_brief(project_dir)
    raw_dir, out_dir = project_dir / "preproduction/story_plates/raw", project_dir / "assets/story_plates"
    out_dir.mkdir(parents=True, exist_ok=True); entries, items, ids = [], [], []
    def _reg(aid: str, wp: Path, vl: str, qa: dict[str, Any]) -> None:
        rel, sha, rrel = wp.relative_to(project_dir).as_posix(), hashlib.sha256(wp.read_bytes()).hexdigest(), f"qa/asset-reviews/{aid}.json"
        _atomic_write_json(project_dir / rrel, {"schema": "medical_asset_visual_review/v1", "asset_id": aid, "asset_ref": rel, "sha256": sha, "status": "passed", "visual_review": "passed", "reviewer": "narrative_plate_studio_qa", "notes": f"Automated QA passed for story plate {aid} ({vl})."})
        entries.append({"asset_id": aid, "path": rel, "sha256": sha, "source_type": "imagegen", "prompt_ref": "preproduction/story_plates/plate_manifest.json", "generation_receipt": rrel, "medical": False, "visual_meaning": f"无字立体剪纸绘本故事图板 {aid}（{vl}）", "must_not_imply": "仅作叙事与历史场景剪纸插画示意，不含文字或临床诊疗指引。", "status": "approved_direct_use", "visual_layer": vl, "source": "narrative_plate_studio", "width": qa["width"], "height": qa["height"], "visual_review": {"status": "passed", "evidence_ref": rrel}})
        ids.append(aid)
    for pl in json.loads(mp.read_text(encoding="utf-8")).get("plates") or []:
        pid, kind = pl["plate_id"], pl["kind"]
        if kind == "comic_triptych":
            if not (rp := _find_raw_image(raw_dir, pid)): items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"}); continue
            for i, pw in enumerate(slice_comic_triptych(rp, out_dir, pid), 1):
                qa = _qa_check_plate_image(pw, is_rgba_cutout=False, strict_ocr=strict_ocr); items.append({"plate_id": f"{pid}_p{i}", "kind": "comic_panel", **qa})
                _reg(f"{pid}_p{i}", pw, "comic_panel", qa) if qa["ok"] else pw.unlink(missing_ok=True)
        elif kind == "comic_panel_set":
            for i in range(1, 4):
                if not (rp := _find_raw_image(raw_dir, f"{pid}_p{i}")): continue
                dst = out_dir / f"{pid}_p{i}.webp"; _save_webp(Image.open(rp).convert("RGB"), dst, quality=92)
                qa = _qa_check_plate_image(dst, is_rgba_cutout=False, strict_ocr=strict_ocr); items.append({"plate_id": f"{pid}_p{i}", "kind": "comic_panel", **qa})
                _reg(f"{pid}_p{i}", dst, "comic_panel", qa) if qa["ok"] else dst.unlink(missing_ok=True)
        elif kind == "parallax_diorama":
            if not (rp := _find_raw_image(raw_dir, pid)): items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"}); continue
            dec = decompose_parallax_plate(rp, out_dir, pid, bg_clean_path=_find_raw_image(raw_dir, f"{pid}_bg_clean"), bg_far_path=_find_raw_image(raw_dir, f"{pid}_bg_far"), layered_dir=raw_dir)
            bq, mq, fq = _qa_check_plate_image(dec["bg"], is_rgba_cutout=False, strict_ocr=strict_ocr), _qa_check_plate_image(dec["mid"], is_rgba_cutout=True), _qa_check_plate_image(dec["fg"], is_rgba_cutout=True)
            items.append({"plate_id": pid, "kind": kind, "decompose_method": dec["method"], "bg": bq, "mid": mq, "fg": fq})
            if bq["ok"]:
                _reg(f"{pid}_bg", dec["bg"], "parallax_bg", bq)
                if mq["ok"]: _reg(f"{pid}_mid", dec["mid"], "parallax_mid", mq)
                if fq["ok"]: _reg(f"{pid}_fg", dec["fg"], "parallax_fg", fq)
            else:
                for k in ("bg", "mid", "fg"): Path(dec[k]).unlink(missing_ok=True)
        else:
            if not (rp := _find_raw_image(raw_dir, pid)): items.append({"plate_id": pid, "kind": kind, "status": "missing_raw"}); continue
            dst = out_dir / f"{pid}.webp"; _save_webp(Image.open(rp).convert("RGB"), dst, quality=92)
            qa = _qa_check_plate_image(dst, is_rgba_cutout=False, strict_ocr=strict_ocr); items.append({"plate_id": pid, "kind": kind, **qa})
            _reg(pid, dst, "story_plate", qa) if qa["ok"] else dst.unlink(missing_ok=True)
    am_p = project_dir / "asset_manifest.json"; am = json.loads(am_p.read_text(encoding="utf-8")) if am_p.is_file() else {"schema": "medical_animation_assets/v1", "assets": [], "shots": []}
    am["assets"] = [a for a in (am.get("assets") or []) if str(a.get("source") or "") != "narrative_plate_studio" and str(a.get("visual_layer") or "") not in PLATE_VISUAL_LAYERS and str(a.get("asset_id") or "") not in set(ids)] + entries
    _atomic_write_json(am_p, am); _atomic_write_json(project_dir / "preproduction/story_plates/staged_assets.json", {"staged_asset_ids": ids, "entries": entries})
    rep = {"ok": True, "staged_count": len(ids), "staged_asset_ids": ids, "items": items}; _atomic_write_json(project_dir / "qa/story_plates_report.json", rep)
    return rep


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__); sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("brief").add_argument("--project", type=Path, required=True)
    ps = sub.add_parser("slice-triptych")
    for fl, kw in (("--input", dict(type=Path, required=True)), ("--out-dir", dict(type=Path, required=True)), ("--plate-id", dict(required=True))): ps.add_argument(fl, **kw)
    pd = sub.add_parser("decompose-parallax")
    for fl, kw in (("--input", dict(type=Path, required=True)), ("--out-dir", dict(type=Path, required=True)), ("--plate-id", dict(required=True)), ("--bg-clean", dict(type=Path, default=None)), ("--layered-dir", dict(type=Path, default=None)), ("--method", dict(choices=("auto", "native_layer_pair", "qwen_layered", "vision_inpaint"), default="auto"))): pd.add_argument(fl, **kw)
    pg = sub.add_parser("generate"); pg.add_argument("--project", type=Path, required=True); pg.add_argument("--backend", choices=("staged", "gemini_nano_banana", "openai_gpt_image", "qwen_image_local"), default="staged")
    pq = sub.add_parser("qa-and-stage"); pq.add_argument("--project", type=Path, required=True); pq.add_argument("--strict-ocr", action="store_true")
    a = ap.parse_args()
    out = cmd_brief(a.project) if a.cmd == "brief" else ({"ok": True, "panels": [str(p) for p in slice_comic_triptych(a.input, a.out_dir, a.plate_id)]} if a.cmd == "slice-triptych" else ({"ok": True, **{k: str(v) if isinstance(v, Path) else v for k, v in decompose_parallax_plate(a.input, a.out_dir, a.plate_id, bg_clean_path=a.bg_clean, layered_dir=a.layered_dir, method=a.method).items()}} if a.cmd == "decompose-parallax" else (cmd_generate(a.project, a.backend) if a.cmd == "generate" else cmd_qa_and_stage(a.project, strict_ocr=a.strict_ocr))))
    print(json.dumps(out, ensure_ascii=False, indent=2)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
