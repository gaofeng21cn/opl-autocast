#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Perceptual embedding & clean theatrical video-frame extraction for Cover Engine v6.2.

Supports `apple_vision_fp768` (macOS Vision batch CLI) and `pillow_hog_lab_256` fallback.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import io
import json
import os
import pathlib as _v4_pl
import shutil
import sys as _v4_sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import numpy as np

for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / "workbench" / "scripts", _a):
        if (_c / "workbench_core" / "native_exec.py").is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.native_exec import run_compat as _v4_run_cmd

try:
    from PIL import Image, ImageOps
except ModuleNotFoundError:  # pragma: no cover
    Image = ImageOps = None  # type: ignore[assignment]

CACHE_DIR = Path.home() / ".cache" / "opl-autocast"
VISION_CLI_BIN = CACHE_DIR / "vision_featureprint_cli"
DISK_CACHE_PATH = CACHE_DIR / "cover_embed_cache_v1.json"
_LRU_MAX, _DISK_CACHE_MAX = 2048, 4096
_MEM_CACHE: OrderedDict[str, list[float]] = OrderedDict()
_DISK_CACHE: OrderedDict[str, list[float]] = OrderedDict()
_DISK_CACHE_LOADED = False
_DISK_CACHE_DIRTY = False

_VISION_SWIFT_SRC = r"""import Foundation
import Vision
var out: [String: [Double]] = [:]
for path in Array(CommandLine.arguments.dropFirst()) {
    let req = VNGenerateImageFeaturePrintRequest()
    let handler = VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:])
    if let _ = try? handler.perform([req]), let obs = req.results?.first as? VNFeaturePrintObservation {
        let n = obs.elementCount
        var vals = [Double](repeating: 0, count: n)
        if obs.elementType == .float {
            var fs = [Float](repeating: 0, count: n)
            _ = fs.withUnsafeMutableBytes { obs.data.copyBytes(to: $0) }
            vals = fs.map { Double($0) }
        } else if obs.elementType == .double {
            _ = vals.withUnsafeMutableBytes { obs.data.copyBytes(to: $0) }
        } else { continue }
        let sq = vals.reduce(0.0) { $0 + $1 * $1 }
        let inv = sq > 1e-12 ? (1.0 / sqrt(sq)) : 0.0
        out[path] = vals.map { $0 * inv }
    }
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: out))
"""


def _atomic_write_bytes(dst: Path, payload: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _load_disk_cache() -> None:
    global _DISK_CACHE_LOADED
    if _DISK_CACHE_LOADED:
        return
    _DISK_CACHE_LOADED = True
    if not DISK_CACHE_PATH.is_file():
        return
    try:
        entries = (json.loads(DISK_CACHE_PATH.read_text(encoding="utf-8")) or {}).get("entries")
        if isinstance(entries, dict):
            for k, v in list(entries.items())[-_DISK_CACHE_MAX:]:
                if isinstance(k, str) and isinstance(v, list) and v:
                    _DISK_CACHE[k] = [float(x) for x in v]
    except Exception:
        pass


def flush_disk_cache() -> None:
    global _DISK_CACHE_DIRTY
    if not _DISK_CACHE_DIRTY:
        return
    try:
        while len(_DISK_CACHE) > _DISK_CACHE_MAX:
            _DISK_CACHE.popitem(last=False)
        _atomic_write_bytes(DISK_CACHE_PATH, json.dumps({"schema": "opl.cover_embed_cache.v1", "entries": dict(_DISK_CACHE)}, separators=(",", ":")).encode("utf-8"))
        _DISK_CACHE_DIRTY = False
    except Exception:
        pass


def _cache_key(path: Path, backend: str) -> str | None:
    try:
        rp = os.path.realpath(str(path))
        st = os.stat(rp)
        return f"{backend}:{rp}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return None


def _cache_get(key: str) -> list[float] | None:
    v = _MEM_CACHE.get(key)
    if v is not None:
        _MEM_CACHE.move_to_end(key)
        return v
    _load_disk_cache()
    dv = _DISK_CACHE.get(key)
    if dv is not None:
        _DISK_CACHE.move_to_end(key)
        _MEM_CACHE[key] = dv
        while len(_MEM_CACHE) > _LRU_MAX:
            _MEM_CACHE.popitem(last=False)
    return dv


def _cache_put(key: str, vec: list[float], *, persist: bool = True) -> None:
    global _DISK_CACHE_DIRTY
    _MEM_CACHE[key] = vec
    _MEM_CACHE.move_to_end(key)
    while len(_MEM_CACHE) > _LRU_MAX:
        _MEM_CACHE.popitem(last=False)
    if persist:
        _load_disk_cache()
        _DISK_CACHE[key] = vec
        _DISK_CACHE.move_to_end(key)
        while len(_DISK_CACHE) > _DISK_CACHE_MAX:
            _DISK_CACHE.popitem(last=False)
        _DISK_CACHE_DIRTY = True


def _ensure_vision_cli() -> Path | None:
    if os.uname().sysname != "Darwin":
        return None
    src_hash = hashlib.sha256(_VISION_SWIFT_SRC.encode("utf-8")).hexdigest()[:12]
    hash_file = VISION_CLI_BIN.with_suffix(".sha12")
    if VISION_CLI_BIN.is_file() and os.access(VISION_CLI_BIN, os.X_OK):
        try:
            if hash_file.is_file() and hash_file.read_text(encoding="utf-8").strip() == src_hash:
                return VISION_CLI_BIN
        except OSError:
            pass
    if not shutil.which("swiftc"):
        return None
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="opl_fp_build_") as td:
        swift_p = Path(td) / "vision_fp.swift"
        tmp_bin = CACHE_DIR / f".{VISION_CLI_BIN.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}"
        swift_p.write_text(_VISION_SWIFT_SRC, encoding="utf-8")
        try:
            proc = _v4_run_cmd(["swiftc", "-O", str(swift_p), "-o", str(tmp_bin)], capture_output=True, text=True, timeout=45, check=False)
            if proc.returncode != 0 or not tmp_bin.is_file():
                tmp_bin.unlink(missing_ok=True)
                return None
            os.chmod(tmp_bin, 0o755)
            os.replace(tmp_bin, VISION_CLI_BIN)
            _atomic_write_bytes(hash_file, src_hash.encode("utf-8"))
            return VISION_CLI_BIN
        except Exception:
            tmp_bin.unlink(missing_ok=True)
            return None


def _hog_lab_descriptor(img: Any) -> list[float]:
    """Pure Pillow + NumPy 256-dim spatial-pyramid color + edge-orientation descriptor."""
    arr = np.asarray(img.convert("RGB").resize((128, 96), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    rg, yb = r - g, 0.5 * (r + g) - b
    gx, gy = np.zeros_like(luma), np.zeros_like(luma)
    gx[:, 1:-1] = luma[:, 2:] - luma[:, :-2]
    gy[1:-1, :] = luma[2:, :] - luma[:-2, :]
    mag = np.sqrt(gx * gx + gy * gy)
    bin_idx = np.clip((((np.arctan2(gy, gx) + np.pi) % np.pi) / np.pi * 8.0).astype(np.int32), 0, 7)
    feats: list[float] = []
    for yi in range(4):
        for xi in range(4):
            sl = (slice(yi * 24, (yi + 1) * 24), slice(xi * 32, (xi + 1) * 32))
            cm, cl, crg, cyb = mag[sl], luma[sl], rg[sl], yb[sl]
            hist = np.bincount(bin_idx[sl].ravel(), weights=cm.ravel(), minlength=8)[:8].astype(np.float32)
            if float(hist.sum()) > 1e-6:
                hist /= float(hist.sum())
            feats.extend(float(v) * 1.1 for v in hist)
            feats.extend([float(cl.mean()), float(cl.std()), float(crg.mean()), float(crg.std()), float(cyb.mean()), float(cyb.std()), float(cm.mean()) * 2.5, float(np.percentile(cm, 90)) * 1.5])
    vec = np.asarray(feats, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return [0.0] * int(vec.size) if norm <= 1e-9 else [float(x) for x in (vec / norm)]


def embed_cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    va, vb = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    na, nb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
    return 0.0 if (na <= 1e-9 or nb <= 1e-9) else float(np.dot(va, vb) / (na * nb))


def _embed_batch_vision(paths: list[str], timeout_sec: float = 45.0) -> dict[str, list[float]]:
    cli = _ensure_vision_cli()
    if cli is None or not paths:
        return {}
    out: dict[str, list[float]] = {}
    for i in range(0, len(paths), 48):
        try:
            proc = _v4_run_cmd([str(cli), *paths[i : i + 48]], capture_output=True, text=True, timeout=timeout_sec, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if isinstance(v, list) and len(v) >= 64:
                            out[str(k)] = [float(x) for x in v]
        except Exception:
            continue
    return out


def embed_images(items: list[Path | str | Any], *, backend: str = "auto", timeout_sec: float = 45.0) -> tuple[str, list[list[float]]]:
    """Batch-embed image paths or PIL Images; returns `(actual_backend, normalized_vecs)`."""
    if not items:
        return ("pillow_hog_lab_256", [])
    actual = "apple_vision_fp768" if (backend in ("auto", "apple_vision_fp768") and _ensure_vision_cli() is not None) else "pillow_hog_lab_256"
    results: list[list[float] | None] = [None] * len(items)
    pending_disk: list[tuple[int, str, str]] = []
    pending_mem: list[tuple[int, Any]] = []
    for idx, it in enumerate(items):
        if isinstance(it, (str, Path)):
            p = Path(it)
            if not p.is_file():
                results[idx] = []
                continue
            ck = _cache_key(p, actual)
            hit = _cache_get(ck) if ck else None
            if hit is not None:
                results[idx] = hit
            else:
                pending_disk.append((idx, str(p.resolve()) if ck else str(p), ck or ""))
        else:
            pending_mem.append((idx, it))

    if actual == "apple_vision_fp768" and (pending_disk or pending_mem):
        with tempfile.TemporaryDirectory(prefix="opl_emb_batch_") as td:
            batch_paths: list[str] = []
            disk_map: dict[str, list[tuple[int, str]]] = {}
            for idx, ps, ck in pending_disk:
                if ps not in disk_map:
                    batch_paths.append(ps)
                    disk_map[ps] = []
                disk_map[ps].append((idx, ck))
            mem_map: dict[str, int] = {}
            for idx, im in pending_mem:
                tp = str(Path(td) / f"mem_{idx}.png")
                im.convert("RGB").resize((512, 384), Image.Resampling.BILINEAR).save(tp, format="PNG")
                batch_paths.append(tp)
                mem_map[tp] = idx
            vecs = _embed_batch_vision(batch_paths, timeout_sec=timeout_sec)
            for ps, tgts in disk_map.items():
                if ps in vecs:
                    for idx, ck in tgts:
                        results[idx] = vecs[ps]
                        if ck:
                            _cache_put(ck, vecs[ps], persist=True)
            for tp, idx in mem_map.items():
                if tp in vecs:
                    results[idx] = vecs[tp]
        flush_disk_cache()
        if any(v is None for v in results):
            if backend == "apple_vision_fp768":
                return (actual, [v if v is not None else [] for v in results])
            actual, results = "pillow_hog_lab_256", [None] * len(items)

    if actual == "pillow_hog_lab_256":
        if Image is None:
            return (actual, [[] for _ in items])
        for idx, it in enumerate(items):
            if results[idx] is not None:
                continue
            if isinstance(it, (str, Path)):
                p = Path(it)
                if not p.is_file():
                    results[idx] = []
                    continue
                ck = _cache_key(p, actual)
                hit = _cache_get(ck) if ck else None
                if hit is not None:
                    results[idx] = hit
                    continue
                with Image.open(p) as im:
                    vec = _hog_lab_descriptor(im)
                results[idx] = vec
                if ck:
                    _cache_put(ck, vec, persist=False)
            else:
                results[idx] = _hog_lab_descriptor(it)
    return (actual, [v if v is not None else [] for v in results])


def embed_image_file(path: Path | str, *, backend: str = "auto") -> tuple[str, list[float]]:
    b, vs = embed_images([Path(path)], backend=backend)
    return (b, vs[0] if vs else [])


def _detect_subtitle_apron_cut_y(rgb_arr: np.ndarray) -> int:
    h = rgb_arr.shape[0]
    fb, y_lo, y_hi = int(h * 0.74), int(h * 0.64), int(h * 0.86)
    if y_hi <= y_lo + 4:
        return fb
    rl = 0.2126 * rgb_arr[..., 0].mean(axis=1) + 0.7152 * rgb_arr[..., 1].mean(axis=1) + 0.0722 * rgb_arr[..., 2].mean(axis=1)
    best_y, best_drop = fb, 0.0
    for y in range(y_lo, y_hi):
        above, below = float(rl[max(0, y - 6) : y + 1].mean()), float(rl[y + 1 : min(h, y + 12)].mean())
        if above - below > best_drop and above - below >= 24.0 and below <= 105.0 and above >= 85.0:
            best_drop, best_y = above - below, max(y_lo, y - 6)
    return min(max(best_y, int(h * 0.64)), int(h * 0.77))


def _score_stage_frame(rgb_arr: np.ndarray) -> float:
    arr = rgb_arr.astype(np.float32) / 255.0
    h, w, _ = arr.shape
    luma = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
    ml, sl = float(luma.mean()), float(luma.std())
    if ml < 0.08 or ml > 0.94:
        return -10.0
    if sl < 0.06:
        return -5.0
    cy0, cy1, cx0, cx1 = int(h * 0.14), int(h * 0.88), int(w * 0.10), int(w * 0.90)
    cl = luma[cy0:cy1, cx0:cx1]
    edge = float(0.5 * (np.abs(cl[:, 2:] - cl[:, :-2])[:-2, :].mean() + np.abs(cl[2:, :] - cl[:-2, :])[:, :-2].mean()))
    roi = arr[cy0:cy1, cx0:cx1]
    cmax, cmin = roi.max(axis=2), roi.min(axis=2)
    sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
    return (edge * 18.0) + ((float(sat.mean()) * 1.4 + float(sat.std()) * 1.1) * 3.2) + (sl * 2.5) + (1.0 - min(1.0, abs(ml - 0.54) / 0.50)) - max(0.0, (edge - 0.13) * 18.0)


def extract_best_video_highlight_frame(
    video_mp4: Path | str, out_jpg: Path | str, *, target_size: tuple[int, int] = (1440, 1080),
    sample_count: int = 7, timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Sample `video_mp4`, crop cleanly above bottom subtitle apron, and save best stage frame."""
    vp, out_p = Path(video_mp4), Path(out_jpg)
    if Image is None or ImageOps is None or not vp.is_file():
        return {"ok": False, "reason": "missing_video_or_pillow"}
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg:
        return {"ok": False, "reason": "ffmpeg_missing"}
    dur = 0.0
    if ffprobe:
        try:
            pr = _v4_run_cmd([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(vp)], capture_output=True, text=True, timeout=10.0, check=False)
            if pr.returncode == 0:
                dur = max(0.0, float(pr.stdout.strip() or 0.0))
        except Exception:
            pass
    if dur <= 3.0:
        return {"ok": False, "reason": f"video_too_short:{dur:.2f}"}
    n = max(3, min(11, int(sample_count)))
    timestamps = [dur * 0.16 + (dur * 0.68) * i / (n - 1) for i in range(n)]
    best: tuple[float, float, Any, list[int]] | None = None
    with tempfile.TemporaryDirectory(prefix="opl_vframe_") as td:
        for i, ts in enumerate(timestamps):
            tmp_png = Path(td) / f"f_{i}.png"
            try:
                if _v4_run_cmd([ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", str(vp), "-frames:v", "1", "-q:v", "2", str(tmp_png)], capture_output=True, timeout=timeout_sec, check=False).returncode != 0 or not tmp_png.is_file():
                    continue
                with Image.open(tmp_png) as raw:
                    rgb = raw.convert("RGB")
                arr = np.asarray(rgb)
                h, w, _ = arr.shape
                cut_y = _detect_subtitle_apron_cut_y(arr)
                top_y = int(h * 0.14) if (cut_y - int(h * 0.175)) < int(h * 0.42) else int(h * 0.175)
                stage = rgb.crop((0, top_y, w, cut_y))
                sc = _score_stage_frame(np.asarray(stage))
                if best is None or sc > best[0]:
                    best = (sc, ts, stage.copy(), [0, top_y, w, cut_y])
            except Exception:
                continue
    if best is None or best[0] <= -4.0:
        return {"ok": False, "reason": "no_clean_stage_frame_found"}
    buf = io.BytesIO()
    ImageOps.fit(best[2], target_size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.45)).save(buf, format="JPEG", quality=92, optimize=True)
    _atomic_write_bytes(out_p, buf.getvalue())
    return {"ok": True, "frame_path": str(out_p), "timestamp_sec": round(best[1], 2), "score": round(best[0], 3), "stage_crop_box": best[3], "size": list(target_size)}


__all__ = ["embed_cosine_sim", "embed_image_file", "embed_images", "extract_best_video_highlight_frame", "flush_disk_cache"]
