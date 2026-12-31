#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Perceptual embedding & clean theatrical video-frame extraction for Cover Engine v6.2.

Backends:
1. `apple_vision_fp768` (default on macOS): Apple Vision `VNGenerateImageFeaturePrintRequest`
   compiled once to `~/.cache/opl-autocast/vision_featureprint_cli` and invoked in batch mode.
2. `pillow_hog_lab_256` (cross-platform fallback): pure Pillow + NumPy spatial-pyramid
   color-moment + 8-bin gradient-orientation descriptor (4x4 cells x 16 = 256 dims).

All caches are strictly bounded (SE-R5), all subprocess calls carry explicit deadlines (SE-R1),
and all file writes use sibling temp + flush + fsync + os.replace.
"""
from __future__ import annotations
import pathlib as _v4_pl, sys as _v4_sys
for _a in _v4_pl.Path(__file__).resolve().parents:
    for _c in (_a / 'workbench' / 'scripts', _a):
        if (_c / 'workbench_core' / 'native_exec.py').is_file() and str(_c) not in _v4_sys.path:
            _v4_sys.path.insert(0, str(_c))
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any
import uuid

import numpy as np

try:
    from PIL import Image, ImageOps
except ModuleNotFoundError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]

CACHE_DIR = Path.home() / ".cache" / "opl-autocast"
VISION_CLI_BIN = CACHE_DIR / "vision_featureprint_cli"
DISK_CACHE_PATH = CACHE_DIR / "cover_embed_cache_v1.json"

_LRU_MAX = 2048
_DISK_CACHE_MAX = 4096
_MEM_CACHE: OrderedDict[str, list[float]] = OrderedDict()
_DISK_CACHE_LOADED = False
_DISK_CACHE: OrderedDict[str, list[float]] = OrderedDict()
_DISK_CACHE_DIRTY = False

_VISION_SWIFT_SRC = r"""import Foundation
import Vision

let args = Array(CommandLine.arguments.dropFirst())
var out: [String: [Double]] = [:]
for path in args {
    let url = URL(fileURLWithPath: path)
    let req = VNGenerateImageFeaturePrintRequest()
    let handler = VNImageRequestHandler(url: url, options: [:])
    do {
        try handler.perform([req])
        if let obs = req.results?.first as? VNFeaturePrintObservation {
            let count = obs.elementCount
            if obs.elementType == .float {
                var floats = [Float](repeating: 0, count: count)
                _ = floats.withUnsafeMutableBytes { dst in
                    obs.data.copyBytes(to: dst)
                }
                var normSq: Double = 0
                for v in floats {
                    let dv = Double(v)
                    normSq += dv * dv
                }
                let inv = normSq > 1e-12 ? (1.0 / sqrt(normSq)) : 0.0
                out[path] = floats.map { Double($0) * inv }
            } else if obs.elementType == .double {
                var doubles = [Double](repeating: 0, count: count)
                _ = doubles.withUnsafeMutableBytes { dst in
                    obs.data.copyBytes(to: dst)
                }
                var normSq: Double = 0
                for v in doubles { normSq += v * v }
                let inv = normSq > 1e-12 ? (1.0 / sqrt(normSq)) : 0.0
                out[path] = doubles.map { $0 * inv }
            }
        }
    } catch {
        continue
    }
}
let data = try JSONSerialization.data(withJSONObject: out)
FileHandle.standardOutput.write(data)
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
        raw = json.loads(DISK_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            entries = raw.get("entries")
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
        payload = json.dumps(
            {"schema": "opl.cover_embed_cache.v1", "entries": dict(_DISK_CACHE)},
            separators=(",", ":"),
        ).encode("utf-8")
        _atomic_write_bytes(DISK_CACHE_PATH, payload)
        _DISK_CACHE_DIRTY = False
    except Exception:
        pass


def _cache_key_for_path(path: Path, backend: str) -> str | None:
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
    return None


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
            proc = _v4_run_cmd(
                ["swiftc", "-O", str(swift_p), "-o", str(tmp_bin)],
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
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


def _l2_normalize(vec: np.ndarray) -> list[float]:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-9:
        return [0.0] * int(arr.size)
    return [float(x) for x in (arr / norm)]


def _hog_lab_descriptor(img: Any) -> list[float]:
    """Pure Pillow + NumPy 256-dim spatial-pyramid color + edge-orientation descriptor."""
    rgb_im = img.convert("RGB").resize((128, 96), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb_im, dtype=np.float32) / 255.0
    # Approximate opponent/LAB-like perceptual channels without extra deps.
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    rg = r - g
    yb = 0.5 * (r + g) - b

    # Sobel-like gradients for 8-bin orientation histogram (0..pi unsigned).
    gx = np.zeros_like(luma)
    gy = np.zeros_like(luma)
    gx[:, 1:-1] = luma[:, 2:] - luma[:, :-2]
    gy[1:-1, :] = luma[2:, :] - luma[:-2, :]
    mag = np.sqrt(gx * gx + gy * gy)
    ang = (np.arctan2(gy, gx) + np.pi) % np.pi  # [0, pi)
    bin_idx = np.clip((ang / np.pi * 8.0).astype(np.int32), 0, 7)

    feats: list[float] = []
    ch, cw = 96 // 4, 128 // 4
    for gy_i in range(4):
        for gx_i in range(4):
            y0, y1 = gy_i * ch, (gy_i + 1) * ch
            x0, x1 = gx_i * cw, (gx_i + 1) * cw
            c_mag = mag[y0:y1, x0:x1]
            c_bin = bin_idx[y0:y1, x0:x1]
            hist = np.bincount(c_bin.ravel(), weights=c_mag.ravel(), minlength=8)[:8].astype(np.float32)
            h_sum = float(hist.sum())
            if h_sum > 1e-6:
                hist /= h_sum
            feats.extend(float(v) * 1.1 for v in hist)  # 8 dims
            c_l = luma[y0:y1, x0:x1]
            c_rg = rg[y0:y1, x0:x1]
            c_yb = yb[y0:y1, x0:x1]
            feats.extend([
                float(c_l.mean()),
                float(c_l.std()),
                float(c_rg.mean()),
                float(c_rg.std()),
                float(c_yb.mean()),
                float(c_yb.std()),
                float(c_mag.mean()) * 2.5,
                float(np.percentile(c_mag, 90)) * 1.5,
            ])  # 8 dims
    return _l2_normalize(np.asarray(feats, dtype=np.float32))


def embed_cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na <= 1e-9 or nb <= 1e-9:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _embed_batch_vision(paths: list[str], timeout_sec: float = 45.0) -> dict[str, list[float]]:
    cli = _ensure_vision_cli()
    if cli is None or not paths:
        return {}
    out: dict[str, list[float]] = {}
    chunk_size = 48
    for i in range(0, len(paths), chunk_size):
        chunk = paths[i : i + chunk_size]
        try:
            proc = _v4_run_cmd(
                [str(cli), *chunk],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                continue
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(v, list) and len(v) >= 64:
                        out[str(k)] = [float(x) for x in v]
        except Exception:
            continue
    return out


def embed_images(
    items: list[Path | str | Any],
    *,
    backend: str = "auto",
    timeout_sec: float = 45.0,
) -> tuple[str, list[list[float]]]:
    """Batch-embed image paths or PIL Images in a single Vision subprocess call when available.

    Returns `(actual_backend_name, list_of_l2_normalized_vectors)`.
    """
    if not items:
        return ("pillow_hog_lab_256", [])
    want_vision = backend in ("auto", "apple_vision_fp768")
    actual_backend = "apple_vision_fp768" if (want_vision and _ensure_vision_cli() is not None) else "pillow_hog_lab_256"

    results: list[list[float] | None] = [None] * len(items)
    pending_disk: list[tuple[int, str, str]] = []  # (idx, path_str, cache_key)
    pending_mem: list[tuple[int, Any]] = []  # (idx, PIL.Image)

    for idx, it in enumerate(items):
        if isinstance(it, (str, Path)):
            p = Path(it)
            if not p.is_file():
                results[idx] = []
                continue
            ck = _cache_key_for_path(p, actual_backend)
            if ck is not None:
                hit = _cache_get(ck)
                if hit is not None:
                    results[idx] = hit
                    continue
                pending_disk.append((idx, str(p.resolve()), ck))
            else:
                pending_disk.append((idx, str(p), ""))
        else:
            pending_mem.append((idx, it))

    if actual_backend == "apple_vision_fp768" and (pending_disk or pending_mem):
        with tempfile.TemporaryDirectory(prefix="opl_emb_batch_") as td:
            batch_paths: list[str] = []
            disk_map: dict[str, list[tuple[int, str]]] = {}
            for idx, p_str, ck in pending_disk:
                if p_str not in disk_map:
                    batch_paths.append(p_str)
                    disk_map[p_str] = []
                disk_map[p_str].append((idx, ck))
            mem_map: dict[str, int] = {}
            for idx, im in pending_mem:
                tmp_png = str(Path(td) / f"mem_{idx}.png")
                im.convert("RGB").resize((512, 384), Image.Resampling.BILINEAR).save(tmp_png, format="PNG")
                batch_paths.append(tmp_png)
                mem_map[tmp_png] = idx
            vecs = _embed_batch_vision(batch_paths, timeout_sec=timeout_sec)
            for p_str, targets in disk_map.items():
                vec = vecs.get(p_str)
                if vec:
                    for idx, ck in targets:
                        results[idx] = vec
                        if ck:
                            _cache_put(ck, vec, persist=True)
            for tmp_png, idx in mem_map.items():
                vec = vecs.get(tmp_png)
                if vec:
                    results[idx] = vec
        flush_disk_cache()

        # If Vision missed everything, degrade cleanly to HOG+LAB for the whole batch for comparable spaces.
        if any(v is None for v in results):
            if backend == "apple_vision_fp768":
                for idx, it in enumerate(items):
                    if results[idx] is None:
                        results[idx] = []
            else:
                actual_backend = "pillow_hog_lab_256"
                results = [None] * len(items)

    if actual_backend == "pillow_hog_lab_256":
        if Image is None:
            return (actual_backend, [[] for _ in items])
        for idx, it in enumerate(items):
            if results[idx] is not None:
                continue
            if isinstance(it, (str, Path)):
                p = Path(it)
                if not p.is_file():
                    results[idx] = []
                    continue
                ck = _cache_key_for_path(p, actual_backend)
                if ck is not None:
                    hit = _cache_get(ck)
                    if hit is not None:
                        results[idx] = hit
                        continue
                with Image.open(p) as im:
                    vec = _hog_lab_descriptor(im)
                results[idx] = vec
                if ck is not None:
                    _cache_put(ck, vec, persist=False)
            else:
                results[idx] = _hog_lab_descriptor(it)

    return (actual_backend, [v if v is not None else [] for v in results])


def embed_image_file(path: Path | str, *, backend: str = "auto") -> tuple[str, list[float]]:
    used_backend, vecs = embed_images([Path(path)], backend=backend)
    return (used_backend, vecs[0] if vecs else [])


def _probe_video_duration_sec(video_mp4: Path, timeout_sec: float = 10.0) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        proc = _v4_run_cmd(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode == 0:
            return max(0.0, float(proc.stdout.strip() or 0.0))
    except Exception:
        pass
    return 0.0


def _detect_subtitle_apron_cut_y(rgb_arr: np.ndarray) -> int:
    """Detect the horizontal seam above the dark walnut bottom subtitle apron.

    Falls back conservatively to 74% of frame height so zero subtitle pixels bleed into covers.
    """
    h, _w, _ = rgb_arr.shape
    fallback_y = int(h * 0.74)
    y_lo = int(h * 0.64)
    y_hi = int(h * 0.86)
    if y_hi <= y_lo + 4:
        return fallback_y
    # Mean luminance & horizontal gradient per row.
    row_luma = (
        0.2126 * rgb_arr[..., 0].mean(axis=1)
        + 0.7152 * rgb_arr[..., 1].mean(axis=1)
        + 0.0722 * rgb_arr[..., 2].mean(axis=1)
    )
    row_diff = np.abs(np.diff(row_luma[y_lo : y_hi + 1]))
    # Search for a sharp drop from brighter paper stage down into darker walnut apron.
    best_y = fallback_y
    best_drop = 0.0
    for off in range(len(row_diff)):
        y = y_lo + off
        above = float(row_luma[max(0, y - 6) : y + 1].mean())
        below = float(row_luma[y + 1 : min(h, y + 12)].mean())
        drop = above - below
        # Also verify bottom strip stays relatively dark (walnut / dark ink apron < 95).
        if drop > best_drop and drop >= 24.0 and below <= 105.0 and above >= 85.0:
            best_drop = drop
            best_y = max(y_lo, y - 6)
    # Clamp strictly to [0.64*h, 0.77*h] for safety against late/short aprons.
    return min(max(best_y, int(h * 0.64)), int(h * 0.77))


def _score_stage_frame(rgb_arr: np.ndarray) -> float:
    """Score stage artwork quality: rich mid-tone contrast + crisp edges - solid/text-wall extremes."""
    arr = rgb_arr.astype(np.float32) / 255.0
    h, w, _ = arr.shape
    luma = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
    mean_l = float(luma.mean())
    if mean_l < 0.08 or mean_l > 0.94:
        return -10.0
    std_l = float(luma.std())
    if std_l < 0.06:
        return -5.0

    # Central stage focus region avoids corner badges.
    cy0, cy1 = int(h * 0.14), int(h * 0.88)
    cx0, cx1 = int(w * 0.10), int(w * 0.90)
    cl = luma[cy0:cy1, cx0:cx1]
    gx = np.abs(cl[:, 2:] - cl[:, :-2])
    gy = np.abs(cl[2:, :] - cl[:-2, :])
    edge_mean = float(0.5 * (gx[:-2, :].mean() + gy[:, :-2].mean()))

    # Saturation variance rewards illustrated theatrical scenes over plain monochrome cards.
    cmax = arr[cy0:cy1, cx0:cx1].max(axis=2)
    cmin = arr[cy0:cy1, cx0:cx1].min(axis=2)
    sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
    sat_score = float(sat.mean()) * 1.4 + float(sat.std()) * 1.1

    # Penalize overly dense tiny-text walls (very high edge density everywhere).
    text_wall_penalty = max(0.0, (edge_mean - 0.13) * 18.0)
    # Mild preference for warm/balanced exposure around 0.35..0.78.
    exposure_bonus = 1.0 - min(1.0, abs(mean_l - 0.54) / 0.50)
    return (edge_mean * 18.0) + (sat_score * 3.2) + (std_l * 2.5) + exposure_bonus - text_wall_penalty


def extract_best_video_highlight_frame(
    video_mp4: Path | str,
    out_jpg: Path | str,
    *,
    target_size: tuple[int, int] = (1440, 1080),
    sample_count: int = 7,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Sample `video_mp4`, crop cleanly above bottom subtitle apron, and save best stage frame."""
    vp = Path(video_mp4)
    out_p = Path(out_jpg)
    if Image is None or ImageOps is None or not vp.is_file():
        return {"ok": False, "reason": "missing_video_or_pillow"}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"ok": False, "reason": "ffmpeg_missing"}
    dur = _probe_video_duration_sec(vp, timeout_sec=10.0)
    if dur <= 3.0:
        return {"ok": False, "reason": f"video_too_short:{dur:.2f}"}

    n_samples = max(3, min(11, int(sample_count)))
    t_start = dur * 0.16
    t_end = dur * 0.84
    if n_samples == 1:
        timestamps = [dur * 0.5]
    else:
        timestamps = [t_start + (t_end - t_start) * i / (n_samples - 1) for i in range(n_samples)]

    best: tuple[float, float, Any, list[int]] | None = None
    with tempfile.TemporaryDirectory(prefix="opl_vframe_") as td:
        for i, ts in enumerate(timestamps):
            tmp_png = Path(td) / f"f_{i}.png"
            try:
                proc = _v4_run_cmd(
                    [
                        ffmpeg,
                        "-y",
                        "-ss",
                        f"{ts:.2f}",
                        "-i",
                        str(vp),
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        str(tmp_png),
                    ],
                    capture_output=True,
                    timeout=timeout_sec,
                    check=False,
                )
                if proc.returncode != 0 or not tmp_png.is_file():
                    continue
                with Image.open(tmp_png) as raw:
                    rgb = raw.convert("RGB")
                arr = np.asarray(rgb)
                h, w, _ = arr.shape
                cut_y = _detect_subtitle_apron_cut_y(arr)
                # Crop cleanly BELOW AutoCast's top caption/bilingual-text band (0..17.5%)
                # and ABOVE the bottom walnut subtitle apron (76..100%).
                top_y = int(h * 0.175)
                if cut_y - top_y < int(h * 0.42):
                    top_y = int(h * 0.14)
                crop_box = (0, top_y, w, cut_y)
                stage = rgb.crop(crop_box)
                stage_arr = np.asarray(stage)
                score = _score_stage_frame(stage_arr)
                if best is None or score > best[0]:
                    best = (score, ts, stage.copy(), list(crop_box))
            except Exception:
                continue

    if best is None or best[0] <= -4.0:
        return {"ok": False, "reason": "no_clean_stage_frame_found"}

    best_score, best_ts, best_stage, best_crop = best
    fitted = ImageOps.fit(best_stage, target_size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
    import io

    buf = io.BytesIO()
    fitted.save(buf, format="JPEG", quality=92, optimize=True)
    _atomic_write_bytes(out_p, buf.getvalue())
    return {
        "ok": True,
        "frame_path": str(out_p),
        "timestamp_sec": round(best_ts, 2),
        "score": round(best_score, 3),
        "stage_crop_box": best_crop,
        "size": list(target_size),
    }


__all__ = [
    "embed_cosine_sim",
    "embed_image_file",
    "embed_images",
    "extract_best_video_highlight_frame",
    "flush_disk_cache",
]
