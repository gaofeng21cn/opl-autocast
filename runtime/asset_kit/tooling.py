#!/usr/bin/env python3
"""Shared papercut packing, dual-layout catalog verification, and query/review helpers."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib, io, json, math, os, re, shutil, subprocess, tempfile, time
from pathlib import Path
from typing import Any, Callable

try: import numpy as np  # type: ignore[import-not-found]
except ImportError: np = None  # type: ignore[assignment]
try: from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]
except ImportError: Image = ImageDraw = ImageFont = None  # type: ignore[assignment]
try: from jsonschema import Draft202012Validator  # type: ignore[import-not-found]
except ImportError: Draft202012Validator = None  # type: ignore[assignment]

THREE_BG_MAX_BYTES = 305 * 1024
WITHDRAWN_STATUSES = frozenset({"needs_rebuild", "superseded"})
VALID_ASSET_KINDS = frozenset({"atomic_cutout", "articulated_rig", "morph_pair_member", "modular_part", "composite_platter"})
VALID_REUSE_POLICIES = frozenset({"universal_atomic", "composable_rig", "paired_morph", "modular_kit_part", "exact_source_episode_only"})
KIND_ALIASES = {"environment": {"environment", "environment_plate"}, "environment_plate": {"environment", "environment_plate"}, "code_component": {"code_component", "component"}, "component": {"code_component", "component"}}
IGNORED_SCAN_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", ".ruff_cache", ".staging", ".staging_raw"})
IGNORED_SCAN_SUFFIXES = frozenset({".webp", ".png", ".jpg", ".jpeg", ".wav", ".flac", ".pyc"})
_PREFLIGHT_VERIFY_CACHE: dict[str, bool] = {}

_seq = lambda v: v if isinstance(v, list) else ([] if v is None else [v])
_load_json = lambda p, d=None: (v if (d is None or isinstance(v, type(d))) else d) if p.is_file() and (v := _safe_json(p)) is not None else d
_read_jsonl = lambda p: [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _safe_json(path: Path) -> Any:
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8")); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally: tmp.unlink(missing_ok=True)


def atomic_write_json(target: Path, payload: Any) -> None:
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _resolve_confined(root: Path, rel_path: str, label: str = "path") -> Path:
    raw = str(rel_path or "").strip()
    if not raw: raise ValueError(f"empty_{label}")
    if raw.startswith(("/", "\\", "~")) or ".." in Path(raw).parts: raise ValueError(f"unsafe_{label}:{raw}")
    canon = root.resolve()
    res = (canon / raw).resolve()
    if not res.is_relative_to(canon): raise ValueError(f"escape_{label}:{raw}")
    return res


def detect_catalog_layout(root: Path) -> str:
    return "jsonl" if (root / "catalog/assets.jsonl").is_file() else ("flat_json" if (root / "catalog.json").is_file() else "unknown")


def load_font(size: int) -> Any:
    if ImageFont is None: return None
    for cand in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/PingFang.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(cand).is_file():
            try: return ImageFont.truetype(cand, size=size)
            except OSError: pass
    return ImageFont.load_default()


def detect_background_mode(arr: Any) -> str:
    h, w = arr.shape[:2]; b = max(4, min(h, w) // 40)
    border = np.concatenate([arr[:b, :, :3].reshape(-1, 3), arr[-b:, :, :3].reshape(-1, 3), arr[:, :b, :3].reshape(-1, 3), arr[:, -b:, :3].reshape(-1, 3)], axis=0).astype(np.float32)
    r, g, bl = border[:, 0], border[:, 1], border[:, 2]
    if float(np.mean((r > 180) & (bl > 180) & (g < 110))) > 0.35: return "magenta"
    if float(np.mean((g > 165) & (r < 120) & (bl < 120))) > 0.35: return "green"
    return "white" if float(np.mean((r > 230) & (g > 230) & (bl > 230))) > 0.45 else "border_median"


def _border_seed_propagation(seed: Any, mask: Any) -> Any:
    h, w = mask.shape; vis = seed & mask; q: deque[tuple[int, int]] = deque(zip(*np.nonzero(vis)))
    while q:
        y, x = q.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not vis[ny, nx]:
                vis[ny, nx] = True; q.append((ny, nx))
    return vis


def _manhattan_distance_capped(bg: Any, max_dist: int = 4) -> Any:
    dist = np.where(bg, 0, max_dist + 1).astype(np.int16)
    for _ in range(max_dist):
        nbr = dist.copy()
        nbr[1:, :] = np.minimum(nbr[1:, :], dist[:-1, :] + 1); nbr[:-1, :] = np.minimum(nbr[:-1, :], dist[1:, :] + 1)
        nbr[:, 1:] = np.minimum(nbr[:, 1:], dist[:, :-1] + 1); nbr[:, :-1] = np.minimum(nbr[:, :-1], dist[:, 1:] + 1)
        dist = nbr
    return dist


def defringe_cutout_edge(im: Any, trim_px: int = 1) -> Any:
    rgba = np.array(im.convert("RGBA"), dtype=np.uint8); alpha = rgba[:, :, 3]
    for _ in range(max(0, trim_px)):
        e = alpha.copy(); e[0, :] = e[-1, :] = e[:, 0] = e[:, -1] = 0
        e[1:-1, 1:-1] = np.minimum.reduce([alpha[1:-1, 1:-1], alpha[:-2, 1:-1], alpha[2:, 1:-1], alpha[1:-1, :-2], alpha[1:-1, 2:]])
        alpha = e
    edge = (alpha > 0) & (_manhattan_distance_capped(alpha < 16, max_dist=3) <= 2)
    r, g, b = rgba[:, :, 0].astype(np.float32), rgba[:, :, 1].astype(np.float32), rgba[:, :, 2].astype(np.float32)
    mag, grn = edge & (r > g * 1.15) & (b > g * 1.15), edge & (g > r * 1.15) & (g > b * 1.15)
    if np.any(mag):
        cap = np.minimum(np.maximum(g * 1.08, 0), 255.0)
        rgba[:, :, 0] = np.where(mag, np.minimum(r, cap), r).astype(np.uint8); rgba[:, :, 2] = np.where(mag, np.minimum(b, cap), b).astype(np.uint8)
    if np.any(grn):
        rgba[:, :, 1] = np.where(grn, np.minimum(g, np.maximum(rgba[:, :, 0], rgba[:, :, 2]).astype(np.float32)), g).astype(np.uint8)
    rgba[:, :, 3] = np.where(alpha < 14, 0, alpha).astype(np.uint8)
    return Image.fromarray(rgba, mode="RGBA")


def extract_foreground_rgba(im_or_path: Any, *, clear_interior_chroma: bool = True, trim_px: int = 1, flood_start_thresh: float = 0.26, flood_step_thresh: float = 0.20) -> Any:
    im = (Image.open(im_or_path) if isinstance(im_or_path, (str, Path)) else im_or_path).convert("RGBA")
    arr = np.array(im, dtype=np.uint8)
    if float(np.mean(arr[:, :, 3] < 24)) > 0.08: return defringe_cutout_edge(im, trim_px=trim_px)
    mode, rgb = detect_background_mode(arr), arr[:, :, :3].astype(np.float32)
    h, w = rgb.shape[:2]
    if mode == "magenta": bg_ref, chroma = np.array([255., 0., 255.], np.float32), (rgb[:, :, 0] > 165) & (rgb[:, :, 2] > 165) & (rgb[:, :, 1] < 120)
    elif mode == "green": bg_ref, chroma = np.array([0., 255., 0.], np.float32), (rgb[:, :, 1] > 155) & (rgb[:, :, 0] < 125) & (rgb[:, :, 2] < 125)
    elif mode == "white": bg_ref, chroma = np.array([255., 255., 255.], np.float32), (rgb[:, :, 0] > 235) & (rgb[:, :, 1] > 235) & (rgb[:, :, 2] > 235)
    else: bg_ref, chroma = np.median(np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]], axis=0), axis=0), np.zeros((h, w), dtype=bool)
    dist = np.linalg.norm(rgb - bg_ref[None, None, :], axis=-1) / 441.67
    seed = np.zeros((h, w), dtype=bool); seed[0, :] = seed[-1, :] = seed[:, 0] = seed[:, -1] = True; seed &= (dist < flood_start_thresh) | chroma
    bg = _border_seed_propagation(seed, (dist < flood_step_thresh) | chroma)
    if clear_interior_chroma and mode in ("magenta", "green"): bg |= chroma
    out = arr.copy(); out[:, :, 3] = np.where(bg, 0, out[:, :, 3])
    return defringe_cutout_edge(Image.fromarray(out, mode="RGBA"), trim_px=trim_px)


def find_alpha_components(im_or_mask: Any, min_area: int = 800) -> list[dict[str, Any]]:
    mask = (np.array(im_or_mask.convert("RGBA"))[:, :, 3] > 24) if (Image is not None and hasattr(im_or_mask, "convert")) else np.asarray(im_or_mask, dtype=bool)
    try:
        from scipy import ndimage  # type: ignore[import-not-found]
        labeled, _ = ndimage.label(mask); comps = []
        for idx, sl in enumerate(ndimage.find_objects(labeled), start=1):
            if sl and (area := int(np.count_nonzero(labeled[sl] == idx))) >= min_area:
                comps.append({"id": idx, "area": area, "bbox": [int(sl[1].start), int(sl[0].start), int(sl[1].stop), int(sl[0].stop)]})
        return sorted(comps, key=lambda c: -c["area"])
    except ImportError:
        h, w = mask.shape; seen = np.zeros((h, w), dtype=bool); comps = []
        for y in range(h):
            for x in range(w):
                if not mask[y, x] or seen[y, x]: continue
                q: deque[tuple[int, int]] = deque([(y, x)]); seen[y, x] = True; x0 = x1 = x; y0 = y1 = y; area = 0
                while q:
                    cy, cx = q.popleft(); area += 1; x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]: seen[ny, nx] = True; q.append((ny, nx))
                if area >= min_area: comps.append({"id": len(comps) + 1, "area": area, "bbox": [x0, y0, x1 + 1, y1 + 1]})
        return sorted(comps, key=lambda c: -c["area"])


def normalize_cutout_canvas(rgba: Any, *, canvas_size: int = 794, pad: int = 26, keep_secondary_ratio: float = 0.06, keep_all_components: bool = False) -> Any:
    im = rgba.convert("RGBA"); arr = np.array(im, dtype=np.uint8)
    comps = find_alpha_components(arr[:, :, 3] > 24, min_area=max(200, int(arr.shape[0] * arr.shape[1] * 0.0005)))
    if not comps: return Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    keep = comps if (keep_all_components or len(comps) == 1) else [c for c in comps if c["area"] >= comps[0]["area"] * keep_secondary_ratio]
    crop = im.crop((min(c["bbox"][0] for c in keep), min(c["bbox"][1] for c in keep), max(c["bbox"][2] for c in keep), max(c["bbox"][3] for c in keep)))
    avail = max(16, canvas_size - 2 * pad); scale = min(avail / max(1, crop.width), avail / max(1, crop.height))
    nw, nh = max(1, int(round(crop.width * scale))), max(1, int(round(crop.height * scale)))
    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0)); rs = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(rs, ((canvas_size - nw) // 2, (canvas_size - nh) // 2), rs)
    return canvas


def measure_alpha(im_or_path: Any) -> dict[str, Any]:
    im = (Image.open(im_or_path) if isinstance(im_or_path, (str, Path)) else im_or_path).convert("RGBA")
    alpha = np.array(im, dtype=np.uint8)[:, :, 3]; h, w = alpha.shape; total = max(1, int(alpha.size))
    corners = [int(alpha[0, 0]), int(alpha[0, w - 1]), int(alpha[h - 1, 0]), int(alpha[h - 1, w - 1])]
    bbox = im.getbbox()
    return {"image_size": [w, h], "alpha_bounds": list(bbox) if bbox else None, "transparent_ratio": round(float(np.count_nonzero(alpha < 16)) / total, 4), "opaque_ratio": round(float(np.count_nonzero(alpha >= 220)) / total, 4), "corner_alpha_max": max(corners), "usable_alpha": all(c < 24 for c in corners) and bool(np.any(alpha < 16)) and bool(np.any(alpha >= 220))}


def encode_lossless_webp(im_or_path: Any, out_webp: Path) -> dict[str, Any]:
    im = (Image.open(im_or_path) if isinstance(im_or_path, (str, Path)) else im_or_path).convert("RGBA")
    out_webp.parent.mkdir(parents=True, exist_ok=True); im.save(out_webp, format="WEBP", lossless=True, method=6)
    return {"path": str(out_webp), "sha256": sha256_file(out_webp), "bytes": out_webp.stat().st_size, "size": list(im.size)}


def _save_jpeg_under_limit(canvas: Any, out_jpg: Path, max_bytes: int = THREE_BG_MAX_BYTES) -> None:
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    for q in (88, 82, 74, 66, 58):
        buf = io.BytesIO(); canvas.save(buf, format="JPEG", quality=q, optimize=True)
        if buf.tell() <= max_bytes or q == 58: out_jpg.write_bytes(buf.getvalue()); return


def render_tri_background_qa_board(label_or_images: str | list[tuple[str, Any]], im_or_out: Any, digest_or_none: str | Path = "", out_jpg: Path | None = None, *, title: str = "", max_bytes: int = THREE_BG_MAX_BYTES) -> Path:
    bgs = ((248, 246, 240), (30, 34, 42), (222, 198, 160))
    items, target, hdr = (label_or_images, Path(im_or_out), title) if isinstance(label_or_images, list) else ([(str(label_or_images), im_or_out)], Path(out_jpg) if out_jpg is not None else Path(digest_or_none), title or f"{label_or_images}  sha256={str(digest_or_none)[:12]}")
    tw, th, pad, top_h = 280, 280, 12, 32
    board = Image.new("RGB", (pad + 3 * (tw + pad), top_h + len(items) * (th + pad) + pad), (24, 26, 30))
    if hdr: ImageDraw.Draw(board).text((pad, 8), hdr[:96], fill=(238, 240, 244), font=load_font(14))
    for ri, (_lbl, im) in enumerate(items):
        rgba = im.convert("RGBA"); sc = min((tw - 16) / max(1, rgba.width), (th - 16) / max(1, rgba.height))
        rs = rgba.resize((max(1, int(rgba.width * sc)), max(1, int(rgba.height * sc))), Image.Resampling.LANCZOS)
        for ci, color in enumerate(bgs):
            tile = Image.new("RGB", (tw, th), color); tile.paste(rs, ((tw - rs.width) // 2, (th - rs.height) // 2), rs)
            board.paste(tile, (pad + ci * (tw + pad), top_h + pad + ri * (th + pad)))
    _save_jpeg_under_limit(board, target, max_bytes=max_bytes)
    return target


def pack_sprite_atlas(parts: dict[str, Any], max_width: int = 1480, padding: int = 16) -> tuple[Any, dict[str, tuple[int, int, int, int]]]:
    if not parts: return Image.new("RGBA", (1, 1), (0, 0, 0, 0)), {}
    ordered = sorted(parts.items(), key=lambda kv: (-kv[1].height, -kv[1].width, kv[0]))
    rects: dict[str, tuple[int, int, int, int]] = {}; atlas_w = atlas_h = 0
    try:
        import rectpack  # type: ignore[import-not-found]
        packer = rectpack.newPacker(rotation=False)
        for name, im in ordered: packer.add_rect(im.width + padding, im.height + padding, rid=name)
        packer.add_bin(max(max_width, max(im.width + padding for _, im in ordered)), max(sum(im.height + padding for _, im in ordered), 64)); packer.pack()
        for _b, x, y, w, h, rid in packer.rect_list():
            im = parts[rid]; rects[str(rid)] = (x + padding // 2, y + padding // 2, im.width, im.height)
            atlas_w, atlas_h = max(atlas_w, x + w), max(atlas_h, y + h)
        if len(rects) != len(parts): raise RuntimeError("rectpack_incomplete")
    except Exception:
        rects.clear(); cx = cy = sh = padding; atlas_w = padding
        for name, im in ordered:
            if cx + im.width + padding > max_width and cx > padding: cx = padding; cy += sh + padding; sh = 0
            rects[name] = (cx, cy, im.width, im.height); cx += im.width + padding; sh = max(sh, im.height); atlas_w = max(atlas_w, cx)
        atlas_h = cy + sh + padding
    atlas = Image.new("RGBA", (max(1, atlas_w), max(1, atlas_h)), (0, 0, 0, 0))
    for name, (x, y, _w, _h) in rects.items(): atlas.paste(parts[name].convert("RGBA"), (x, y))
    return atlas, rects


def evaluate_rig_pose(rig_doc: dict[str, Any], t_sec: float) -> dict[str, tuple[float, float, float, float]]:
    nodes = {str(n["id"]): n for n in (rig_doc.get("nodes") or [])}; out: dict[str, tuple[float, float, float, float]] = {}
    def _ev(nid: str) -> tuple[float, float, float, float]:
        if nid in out: return out[nid]
        n = nodes[nid]; lp = n.get("localPivot") or [0.0, 0.0]; lx, ly = float(lp[0]), float(lp[1])
        la = float(n.get("restAngleRad") or 0.0) + float(n.get("swayAmpRad") or 0.0) * math.sin(2 * math.pi * float(n.get("swayHz") or 0.5) * t_sec + float(n.get("swayPhase") or 0.0))
        ls = float(n.get("scale") or 1.0); pid = n.get("parentId")
        if pid and str(pid) in nodes:
            px, py, pa, ps = _ev(str(pid)); ca, sa = math.cos(pa), math.sin(pa)
            out[nid] = (px + (lx * ca - ly * sa) * ps, py + (lx * sa + ly * ca) * ps, pa + la, ps * ls)
        else: out[nid] = (lx, ly, la, ls)
        return out[nid]
    for nid in nodes: _ev(nid)
    return out


def render_rig_pose_sheet(atlas: Any, rig_doc: dict[str, Any], out_jpg: Path) -> Path:
    times, tw, th, pad = (0.0, 0.4, 0.8, 1.2), 260, 260, 10
    sheet = Image.new("RGB", (pad + 4 * (tw + pad), th + 2 * pad + 24), (242, 238, 230)); draw = ImageDraw.Draw(sheet); font = load_font(12)
    parts, nodes = rig_doc.get("parts") or {}, sorted(rig_doc.get("nodes") or [], key=lambda n: int(n.get("z") or 0))
    sc = min((tw - 20) / max(1.0, float(rig_doc.get("logicalWidth") or 400.0)), (th - 20) / max(1.0, float(rig_doc.get("logicalHeight") or 400.0)))
    for i, t_s in enumerate(times):
        x0, tile, poses = pad + i * (tw + pad), Image.new("RGBA", (tw, th), (242, 238, 230, 255)), evaluate_rig_pose(rig_doc, t_s)
        for n in nodes:
            p = parts.get(n.get("part"))
            if not p or "rect" not in p: continue
            rx, ry, rw, rh = (int(v) for v in p["rect"]); wx, wy, wa, ws = poses[str(n["id"])]
            rot = atlas.crop((rx, ry, rx + rw, ry + rh)).convert("RGBA").resize((max(1, int(round(rw * sc * ws))), max(1, int(round(rh * sc * ws)))), Image.Resampling.LANCZOS).rotate(-math.degrees(wa), expand=True, resample=Image.Resampling.BICUBIC)
            tile.alpha_composite(rot, (max(0, min(tw - 1, int(round(tw / 2 + wx * sc - rot.width / 2)))), max(0, min(th - 1, int(round(th / 2 + wy * sc - rot.height / 2))))))
        sheet.paste(tile.convert("RGB"), (x0, pad + 20)); draw.text((x0 + 6, 4), f"t={t_s:.1f}s", fill=(40, 42, 48), font=font)
    _save_jpeg_under_limit(sheet, out_jpg)
    return out_jpg


def pack_papercut_core(spec_or_path: dict[str, Any] | Path | str, base_dir: Path | None = None, *, out_root: Path | None = None, hooks: dict[str, Callable[..., Any]] | None = None) -> list[dict[str, Any]]:
    if isinstance(spec_or_path, (str, Path)):
        sp = Path(spec_or_path).resolve(); spec = json.loads(sp.read_text(encoding="utf-8")); base = base_dir.resolve() if base_dir else sp.parent
    else: spec, base = dict(spec_or_path), (base_dir or Path.cwd()).resolve()
    root, hooks, results = (out_root or base).resolve(), (hooks or {}), []
    for item in spec.get("assets") or spec.get("items") or []:
        aid = str(item.get("asset_id") or item.get("id") or "")
        if not aid: raise ValueError("pack_item_missing_asset_id")
        rig_doc: dict[str, Any] = {}
        if isinstance(item.get("parts"), dict):
            part_imgs = {k: extract_foreground_rgba(base / str(v)) for k, v in item["parts"].items()}
            out_im, rects = pack_sprite_atlas(part_imgs, max_width=int(item.get("max_width") or 1480), padding=int(item.get("padding") or 16))
            rig_doc = dict(item.get("rig") or {})
            for pname, rect in (rects.items() if rig_doc else ()): rig_doc.setdefault("parts", {}).setdefault(pname, {})["rect"] = list(rect)
        else:
            fg = extract_foreground_rgba(base / str(item["source"]), clear_interior_chroma=bool(item.get("clear_interior_chroma", True)), trim_px=int(item.get("trim_px", 1)))
            out_im = normalize_cutout_canvas(fg, canvas_size=int(item.get("canvas_size", 794)), pad=int(item.get("pad", 26)), keep_all_components=bool(item.get("keep_all_components", False)))
        rel_w, rel_q = str(item.get("payload_path") or f"payloads/{aid}.webp"), str(item.get("qa_board_path") or f"qa/{aid}_qa.jpg")
        enc, am = encode_lossless_webp(out_im, _resolve_confined(root, rel_w, "payload_path")), measure_alpha(out_im)
        render_tri_background_qa_board(aid, out_im, enc["sha256"], _resolve_confined(root, rel_q, "qa_board_path"))
        pose_rel = str(item.get("pose_board_path") or f"qa/{aid}_poses.jpg") if rig_doc else None
        if rig_doc and pose_rel: render_rig_pose_sheet(out_im, rig_doc, _resolve_confined(root, pose_rel, "pose_board_path"))
        rec: dict[str, Any] = {"asset_id": aid, "revision": str(item.get("revision") or enc["sha256"][:20]), "category": str(item.get("category") or "props"), "asset_kind": str(item.get("asset_kind") or ("articulated_rig" if rig_doc else "atomic_cutout")), "reuse_policy": str(item.get("reuse_policy") or ("composable_rig" if rig_doc else "universal_atomic")), "style_id": str(item.get("style_id") or "papercut_theatre"), "payload_path": rel_w, "qa_board_path": rel_q, "sha256": enc["sha256"], "size_bytes": enc["bytes"], "width": out_im.width, "height": out_im.height, "alpha_bounds": am["alpha_bounds"], "alpha_measurement": am, "title": item.get("title") or {"zh": aid, "en": aid}, "tags": list(item.get("tags") or []), "visual_meaning": str(item.get("visual_meaning") or ""), "must_not_imply": str(item.get("must_not_imply") or "")}
        if item.get("registration") or pose_rel: rec["registration"] = {**(item.get("registration") or {}), **({"pose_board_path": pose_rel} if pose_rel else {})}
        if (vf := hooks.get("validate_record")) is not None: vf(rec)
        if (uf := hooks.get("upsert_record")) is not None: uf(root, rec, rig_doc=rig_doc or None)
        results.append(rec)
    return results


def _probe_opl_preflight(explicit: str | Path | None = None) -> str | None:
    if explicit is not None:
        s = str(explicit)
        return s if s and Path(s).is_file() and os.access(s, os.X_OK) and _PREFLIGHT_VERIFY_CACHE.get(s) is not False else None
    return next((c for c in (os.environ.get("OPL_PREFLIGHT_BIN"), str(Path.home() / ".local/share/opl/current/bin/opl-preflight"), shutil.which("opl-preflight")) if c and Path(c).is_file() and os.access(c, os.X_OK) and _PREFLIGHT_VERIFY_CACHE.get(c) is not False), None)


def _try_rust_verify_catalog(catalog_json: Path, *, preflight_bin: str | Path | None = None) -> dict[str, Any] | None:
    bin_p = _probe_opl_preflight(preflight_bin)
    if not bin_p: return None
    try: cp = subprocess.run([bin_p, "--verify-catalog", str(catalog_json)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError): _PREFLIGHT_VERIFY_CACHE[bin_p] = False; return None
    if cp.returncode not in (0, 2):
        if "unexpected argument" in (cp.stderr or ""): _PREFLIGHT_VERIFY_CACHE[bin_p] = False
        return None
    data = json.loads(cp.stdout) if (cp.stdout or "").strip().startswith("{") else None
    if not isinstance(data, dict) or not isinstance(data.get("errors"), list): _PREFLIGHT_VERIFY_CACHE[bin_p] = False; return None
    _PREFLIGHT_VERIFY_CACHE[bin_p] = True; return data


def _load_validator(schema_path: Path) -> Any:
    if Draft202012Validator is None or not schema_path.is_file(): return None
    doc = _load_json(schema_path, {}); Draft202012Validator.check_schema(doc); return Draft202012Validator(doc)


def _check_digest_task(task: tuple[str, Path, str | None, int | None]) -> tuple[str | None, str | None]:
    label, path, exp_sha, exp_bytes = task
    if not path.is_file(): return f"missing:{label}", None
    if exp_bytes is not None and path.stat().st_size != int(exp_bytes): return None, f"bytes:{label}"
    return (None, f"sha256:{label}") if (exp_sha and sha256_file(path) != exp_sha) else (None, None)


def _run_parallel_digests(tasks: list[tuple[str, Path, str | None, int | None]], max_workers: int) -> tuple[list[str], list[str]]:
    if not tasks: return [], []
    w = max(1, min(int(max_workers), len(tasks)))
    res = [_check_digest_task(t) for t in tasks] if w == 1 else list(ThreadPoolExecutor(max_workers=w).map(_check_digest_task, tasks))
    return [e for e, _ in res if e], [d for _, d in res if d]


def _verify_flat_json_catalog(root: Path, *, preflight_bin: str | Path | None, max_workers: int, forbidden_patterns: list[re.Pattern[str]] | None) -> dict[str, Any]:
    t0, cat_p, errors, drifted = time.perf_counter(), root / "catalog.json", [], []
    cat = _load_json(cat_p, {})
    if (pkg_p := root / "opl-package.json").is_file() and _load_json(pkg_p, {}).get("schema_version") != "opl.package.v2": errors.append("invalid_package_schema_version")
    assets, audios = list(cat.get("assets") or []), list(cat.get("audio") or [])
    valid_cats = {c["id"] for c in (_load_json(root / "collections/taxonomy.json", {}).get("categories") or []) if isinstance(c, dict) and c.get("id")} if (root / "collections/taxonomy.json").is_file() else None
    asset_val, rig_val, asm_val = _load_validator(root / "schemas/asset-record.schema.json"), _load_validator(root / "schemas/articulated-rig.schema.json"), _load_validator(root / "schemas/assembly.schema.json")
    rust_res = _try_rust_verify_catalog(cat_p, preflight_bin=preflight_bin)
    tasks, seen_ids, by_kind, verified_rigs = [], set(), {}, 0
    for it in assets:
        aid = str(it.get("asset_id") or "")
        if not aid or aid in seen_ids: errors.append(f"duplicate_or_missing_asset_id:{aid}"); continue
        seen_ids.add(aid)
        if asset_val: errors.extend(f"schema:{aid}:{ve.message}" for ve in asset_val.iter_errors(it))
        if valid_cats is not None and it.get("category") not in valid_cats: errors.append(f"unknown_category:{aid}:{it.get('category')}")
        ak, rp = str(it.get("asset_kind") or "atomic_cutout"), str(it.get("reuse_policy") or "universal_atomic")
        if ak not in VALID_ASSET_KINDS: errors.append(f"invalid_asset_kind:{aid}:{ak}")
        if rp not in VALID_REUSE_POLICIES: errors.append(f"invalid_reuse_policy:{aid}:{rp}")
        by_kind[ak] = by_kind.get(ak, 0) + 1
        if rust_res is None:
            try: tasks.append((f"asset:{aid}", _resolve_confined(root, str(it.get("payload_path") or ""), f"payload:{aid}"), it.get("sha256"), it.get("size_bytes") or it.get("bytes")))
            except ValueError as e: errors.append(str(e))
            if qb := it.get("qa_board_path"):
                try:
                    if not _resolve_confined(root, str(qb), f"qa:{aid}").is_file(): errors.append(f"missing_qa_board:{aid}:{qb}")
                except ValueError as e: errors.append(str(e))
        if it.get("revision") and (root / "entries").is_dir() and not (root / "entries" / aid / str(it["revision"]) / "record.json").is_file(): errors.append(f"missing_record:{aid}:{it['revision']}")
        if ak == "articulated_rig":
            if not (rig_rel := (it.get("registration") or {}).get("rig_path")): errors.append(f"missing_rig_path:{aid}")
            else:
                try:
                    rp_f = _resolve_confined(root, str(rig_rel), f"rig:{aid}")
                    if not rp_f.is_file(): errors.append(f"missing_rig_file:{aid}:{rig_rel}")
                    else:
                        if rig_val: errors.extend(f"rig_schema:{aid}:{ve.message}" for ve in rig_val.iter_errors(_load_json(rp_f, {})))
                        verified_rigs += 1
                except ValueError as e: errors.append(str(e))
    if rust_res is None:
        for aud in audios:
            aud_id = str(aud.get("audio_id") or "")
            try: tasks.append((f"audio:{aud_id}", _resolve_confined(root, str(aud.get("payload_path") or ""), f"audio:{aud_id}"), aud.get("sha256"), aud.get("size_bytes") or aud.get("bytes")))
            except ValueError as e: errors.append(str(e))
        pe, pd = _run_parallel_digests(tasks, max_workers); errors.extend(pe); drifted.extend(pd)
    else: errors.extend(str(e) for e in (rust_res.get("errors") or []))
    for pair in (_load_json(root / "collections/morph-pairs.json", {}).get("pairs") or []):
        errors.extend(f"morph_pair_missing_asset:{fk}:{pair.get(fk)}" for fk in ("from_asset_id", "to_asset_id") if pair.get(fk) not in seen_ids)
    for asm in (_load_json(root / "collections/assemblies.json", {}).get("assemblies") or []):
        if asm_val: errors.extend(f"assembly_schema:{asm.get('assembly_id')}:{ve.message}" for ve in asm_val.iter_errors(asm))
        errors.extend(f"assembly_missing_slot_asset:{asm.get('assembly_id')}:{sl['asset_id']}" for sl in (asm.get("slots") or []) if sl.get("asset_id") and sl["asset_id"] not in seen_ids)
    if forbidden_patterns:
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in IGNORED_SCAN_DIRS]
            for f in fn:
                p = Path(dp) / f
                if f != ".DS_Store" and p.suffix.lower() not in IGNORED_SCAN_SUFFIXES:
                    txt = p.read_text(encoding="utf-8", errors="ignore")
                    errors.extend(f"forbidden_pattern:{p.relative_to(root)}:{m.group(0)}" for rx in forbidden_patterns if (m := rx.search(txt)))
    ok = not errors and not drifted
    return {"ok": ok, "status": "passed" if ok else "diagnostic", "schema": "opl.autocast_assets.verify.v2", "layout": "flat_json", "accelerator": "opl-preflight" if rust_res is not None else "threadpool", "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "verified_assets": len(assets), "verified_rigs": verified_rigs, "verified_audio": len(audios), "payload_files": len(assets) + len(audios), "remote_payloads_not_verified": 0, "by_asset_kind": by_kind, "errors": errors, "drifted_files": drifted}


def _verify_jsonl_catalog(root: Path, *, metadata_only: bool, max_workers: int) -> dict[str, Any]:
    t0, errors = time.perf_counter(), []
    if (pkg_p := root / "opl-package.json").is_file():
        pkg = _load_json(pkg_p, {})
        if pkg.get("schema_version") != "opl.package.v2" or not (pkg.get("identity") or {}).get("id"): errors.append("v2_package_manifest_invalid")
    rows, series_d = _read_jsonl(root / "catalog/assets.jsonl"), _load_json(root / "collections/series.json", {})
    series_ids = set((series_d.get("series") or {}).keys()) | set((series_d.get("aliases") or {}).keys())
    valid_cats = {c["id"] for c in (_load_json(root / "collections/taxonomy.json", {}).get("categories") or []) if isinstance(c, dict) and c.get("id")} if (root / "collections/taxonomy.json").is_file() else None
    bundled, curation = set(_load_json(root / "catalog/media-storage.json", {}).get("bundled_source_ids") or []), _load_json(root / "collections/curation.json", {}).get("assets") or {}
    ids, src_revs, payloads, remote, tasks = set(), {}, 0, 0, []
    for row in rows:
        rid = str(row.get("id") or "")
        if not rid or rid in ids: errors.append(f"duplicate_or_missing_id:{rid}"); continue
        ids.add(rid)
        if row.get("kind") == "brand" or (row.get("reuse_scope") or {}).get("kind") == "author": errors.append(f"private_author_asset:{rid}")
        if row.get("source_id") and row.get("revision"): src_revs.setdefault(str(row["source_id"]), set()).add(str(row["revision"]))
        eff_cur = curation.get(rid, row.get("curation") or {})
        is_avail = eff_cur.get("status") not in WITHDRAWN_STATUSES and (row.get("review_boundary") or {}).get("admission") != "reference_only"
        if valid_cats is not None and is_avail and (row.get("discovery") or {}).get("category") not in valid_cats: errors.append(f"invalid_or_missing_category:{rid}:{(row.get('discovery') or {}).get('category')}")
        if rec_rel := row.get("portable_record"):
            try:
                rec_p = _resolve_confined(root, str(rec_rel), f"record:{rid}")
                if not rec_p.is_file(): errors.append(f"missing_record:{rid}:{rec_rel}")
                else:
                    rec = _load_json(rec_p, {})
                    if rec.get("id") != row.get("source_id") or rec.get("revision") != row.get("revision"): errors.append(f"record_identity:{rid}")
                    if row.get("portable_record_sha256"): tasks.append((f"record:{rid}", rec_p, str(row["portable_record_sha256"]), None))
            except ValueError as e: errors.append(str(e))
        for item in row.get("payload") or []:
            payloads += 1; rel = str(item.get("path") or "")
            try: p = _resolve_confined(root, rel, f"payload:{rid}")
            except ValueError: errors.append(f"payload_outside_root:{rid}"); continue
            if not p.is_file():
                if metadata_only and row.get("source_id") not in bundled: remote += 1
                else: errors.append(f"missing:{rel}")
                continue
            tasks.append((rel, p, item.get("sha256"), item.get("bytes")))
        if series_ids: errors.extend(f"unknown_series:{sid}:{rid}" for sid in (row.get("series_ids") or []) if sid not in series_ids)
    pe, drifted = _run_parallel_digests(tasks, max_workers); errors.extend(pe)
    return {"ok": not errors, "status": "passed" if not errors else "diagnostic", "schema": "medical_video_asset_verify/v1", "layout": "jsonl", "accelerator": "threadpool", "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "assets": len(rows), "verified_assets": len(rows), "asset_identities": len(src_revs), "payload_files": payloads, "remote_payloads_not_verified": remote, "verification_scope": "metadata_and_local_payloads" if metadata_only else "all_payloads", "errors": errors, "drifted_files": drifted}


def verify_catalog_core(root: Path | str, *, metadata_only: bool = False, preflight_bin: str | Path | None = None, max_workers: int = 8, forbidden_patterns: list[re.Pattern[str]] | None = None) -> dict[str, Any]:
    r = Path(root).resolve(); layout = detect_catalog_layout(r)
    if layout == "jsonl": return _verify_jsonl_catalog(r, metadata_only=metadata_only, max_workers=max_workers)
    if layout == "flat_json": return _verify_flat_json_catalog(r, preflight_bin=preflight_bin, max_workers=max_workers, forbidden_patterns=forbidden_patterns)
    return {"ok": False, "status": "diagnostic", "layout": "unknown", "errors": [f"no_catalog_found:{r}"], "drifted_files": []}


def _load_persona_overlay(overlay_dir: Path | None) -> list[dict[str, Any]]:
    ov = overlay_dir or (Path(d).expanduser() if (d := os.environ.get("OPL_AUTOCAST_PERSONA_ASSETS_DIR", "").strip()) else None)
    if not ov or not ov.is_dir(): return []
    extra = []
    for rp in sorted(ov.glob("*.record.json")):
        rec = _safe_json(rp)
        if not isinstance(rec, dict): continue
        aid = str(rec.get("asset_id") or rp.stem.replace(".record", ""))
        if not (wp := ov / f"{aid}.webp").is_file(): continue
        it = {**rec, "asset_id": aid, "_overlay_root": str(ov.resolve()), "payload_path": wp.name, "sha256": rec.get("sha256") or sha256_file(wp)}
        if (ov / f"{aid}_qa.jpg").is_file(): it["qa_board_path"] = f"{aid}_qa.jpg"
        extra.append(it)
    return extra


def _query_flat_json(root: Path, *, query: str, category: str, style: str, tag: str, kind: str, reuse_safe_only: bool, limit: int, overlay_dir: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    base = _load_json(root / "catalog.json", {"schema": "opl.autocast_assets.catalog.v2", "assets": [], "audio": []})
    if extras := _load_persona_overlay(overlay_dir):
        known = {str(a.get("asset_id")) for a in (base.get("assets") or [])}
        base = {**base, "assets": list(base.get("assets") or []) + [e for e in extras if e["asset_id"] not in known]}
    q, cat, sty, tg, kd = query.strip().lower(), category.strip().lower(), style.strip().lower(), tag.strip().lower(), kind.strip().lower()
    hits = []
    for it in base.get("assets") or []:
        tags = [str(t).lower() for t in (it.get("tags") or [])]
        if (cat and str(it.get("category") or "").lower() != cat) or (sty and str(it.get("style_id") or "").lower() != sty) or (kd and str(it.get("asset_kind") or "atomic_cutout").lower() != kd) or (reuse_safe_only and str(it.get("reuse_policy") or "") == "exact_source_episode_only") or (tg and tg not in tags): continue
        if q and q not in " ".join((str(it.get("asset_id") or ""), json.dumps(it.get("title") or {}, ensure_ascii=False), str(it.get("visual_meaning") or ""), " ".join(tags))).lower(): continue
        hits.append(it)
        if limit > 0 and len(hits) >= limit: break
    return base, hits


def _query_jsonl(root: Path, *, query: str, category: str, style: str, kind: str, series: str, asset_id: str, include_withdrawn: bool, include_author_assets: bool, author_id: str, limit: int) -> list[dict[str, Any]]:
    curation, discovery = _load_json(root / "collections/curation.json", {}).get("assets") or {}, _load_json(root / "collections/discovery.json", {}).get("assets") or {}
    terms, out = query.strip().casefold().split(), []
    for raw in _read_jsonl(root / "catalog/assets.jsonl"):
        row = dict(raw); dec = curation.get(row.get("id"), row.get("curation") or {})
        row["curation"], row["review_boundary"] = dec, {**(row.get("review_boundary") or {}), **(dec.get("review_boundary") or {})}
        avail = dec.get("status") not in WITHDRAWN_STATUSES and row["review_boundary"].get("admission") != "reference_only"
        reuse = row.get("reuse_scope") or {}
        if (not avail and not include_withdrawn) or (reuse.get("kind") == "author" and not include_author_assets and reuse.get("id") != author_id) or (asset_id and row.get("id") != asset_id and row.get("source_id") != asset_id) or (kind and row.get("kind") not in KIND_ALIASES.get(kind, {kind})) or (series and series not in set(row.get("series_ids") or [])): continue
        fields = dict(discovery.get(row.get("source_id"), row.get("discovery") or {}))
        if (category and fields.get("category") != category) or (style and style not in (_seq(fields.get("style")) or (["shared_audio"] if row.get("kind") in {"audio", "music_score"} else ["paper_collage"]))): continue
        primary = "\n".join(map(str, [row.get("title", ""), row.get("source_id", ""), fields.get("display_title", "")] + _seq(fields.get("aliases")))).casefold()
        secondary = "\n".join(map(str, _seq(row.get("tags")) + _seq(fields.get("objects")) + _seq(fields.get("topics")) + _seq(fields.get("actions")))).casefold()
        score, ok = 0, True
        for tok in terms:
            if tok in primary: score += 10
            elif tok in secondary: score += 3
            else: ok = False; break
        if not ok: continue
        row.update(discovery=fields, display_title=fields.get("display_title", row.get("title", "")), available_for_use=avail, search_match={"score": score}); out.append(row)
    out.sort(key=lambda r: (-r["search_match"]["score"], r.get("display_title", "")) if terms else (0, r.get("display_title", "")))
    return out[:limit] if limit > 0 else out


def _build_app_review(root: Path, layout: str, req: dict[str, Any], *, overlay_dir: Path | None) -> dict[str, Any]:
    if layout == "flat_json":
        cat, _ = _query_flat_json(root, query="", category="", style="", tag="", kind="", reuse_safe_only=False, limit=0, overlay_dir=overlay_dir)
        assets, aid, rev = cat.get("assets") or [], str(req.get("asset_id") or "").strip(), str(req.get("revision") or "").strip()
        if not aid:
            return {"ok": True, "schema": "opl.autocast.media.v1#review", "total_assets": len(assets), "total_audio": len(cat.get("audio") or []), "items": [{"asset_id": a.get("asset_id"), "revision": a.get("revision"), "category": a.get("category"), "asset_kind": a.get("asset_kind", "atomic_cutout"), "sha256": a.get("sha256")} for a in assets]}
        match = next((a for a in assets if str(a.get("asset_id")) == aid and (not rev or str(a.get("revision")) == rev)), None)
        if not match: return {"ok": False, "error": "asset_not_found", "asset_id": aid, "revision": rev}
        pp = (Path(match["_overlay_root"]) if match.get("_overlay_root") else root) / match["payload_path"]
        return {"ok": True, "schema": "opl.autocast.media.v1#review", "asset_id": match["asset_id"], "revision": match.get("revision"), "sha256": match.get("sha256"), "integrity_verified": pp.is_file() and sha256_file(pp) == match.get("sha256"), "category": match.get("category"), "asset_kind": match.get("asset_kind", "atomic_cutout"), "reuse_policy": match.get("reuse_policy", "universal_atomic"), "payload_path": match.get("payload_path"), "title": match.get("title"), "registration": match.get("registration")}
    inner = req.get("input") if isinstance(req.get("input"), dict) else req
    pkg_id = str(req.get("package_id") or (_load_json(root / "opl-package.json", {}).get("identity") or {}).get("id") or "mac-media-assets")
    aid = str(inner.get("asset_id") or "").strip()
    if not aid:
        rows = _query_jsonl(root, query="", category="", style="", kind="", series="", asset_id="", include_withdrawn=False, include_author_assets=False, author_id="", limit=0)
        res: dict[str, Any] = {"state": "ready", "data": {"items": [{"asset_id": r["id"], "revision": r.get("revision"), "title": r.get("display_title")} for r in rows], "domain_quality_approved": False}}
    else:
        rows = _query_jsonl(root, query="", category="", style="", kind="", series="", asset_id=aid, include_withdrawn=True, include_author_assets=True, author_id="", limit=0)
        row = next((r for r in rows if r.get("id") == aid), None)
        if not row: res = {"state": "unavailable", "reason": "asset_not_found"}
        elif inner.get("revision") and inner.get("revision") != row.get("revision"): res = {"state": "unavailable", "reason": "revision_mismatch"}
        else:
            rec_p = _resolve_confined(root, str(row["portable_record"]), "record") if row.get("portable_record") else None
            res = {"state": "ready", "data": {"items": [{"asset_id": row["id"], "revision": row.get("revision"), "title": row.get("display_title"), "status": "available" if row["available_for_use"] else "withdrawn", "record": _load_json(rec_p, {}) if rec_p else {}, "review_boundary": row.get("review_boundary", {})}], "domain_quality_approved": False}}
    return {"schema_version": "opl-package-app-contribution-response.v1", "package_id": pkg_id, "operation": req.get("operation", "read"), "ref": req.get("ref", "mac.media.v1#review"), "ok": True, "result": res}


def query_assets_core(root: Path | str, *, query: str = "", category: str = "", style: str = "", tag: str = "", kind: str = "", series: str = "", asset_id: str = "", reuse_safe_only: bool = False, include_withdrawn: bool = False, include_author_assets: bool = False, author_id: str = "", limit: int = 0, overlay_dir: Path | None = None, verify: bool = False, metadata_only: bool = False, app_review: bool = False, request: dict[str, Any] | None = None) -> dict[str, Any]:
    r = Path(root).resolve(); layout = detect_catalog_layout(r)
    if verify: return verify_catalog_core(r, metadata_only=metadata_only)
    if app_review: return _build_app_review(r, layout, request if isinstance(request, dict) else {}, overlay_dir=overlay_dir)
    if layout == "flat_json":
        cat, items = _query_flat_json(r, query=query, category=category, style=style, tag=tag, kind=kind, reuse_safe_only=reuse_safe_only, limit=limit, overlay_dir=overlay_dir)
        return {"ok": True, "layout": "flat_json", "count": len(items), "assets": items, "audio": cat.get("audio") or []}
    if layout == "jsonl":
        items = _query_jsonl(r, query=query, category=category, style=style, kind=kind, series=series, asset_id=asset_id, include_withdrawn=include_withdrawn, include_author_assets=include_author_assets, author_id=author_id, limit=limit)
        return {"ok": True, "layout": "jsonl", "count": len(items), "assets": items}
    return {"ok": False, "layout": "unknown", "count": 0, "assets": [], "error": f"no_catalog_found:{r}"}


ASSET_KIT_TOOLING_CONTRACT_VERSION = "1.0"

__all__ = [
    "ASSET_KIT_TOOLING_CONTRACT_VERSION",
    "IGNORED_SCAN_DIRS", "IGNORED_SCAN_SUFFIXES", "KIND_ALIASES",
    "THREE_BG_MAX_BYTES", "VALID_ASSET_KINDS", "VALID_REUSE_POLICIES", "WITHDRAWN_STATUSES",
    "atomic_write_json", "atomic_write_text", "defringe_cutout_edge", "detect_background_mode",
    "detect_catalog_layout", "encode_lossless_webp", "evaluate_rig_pose", "extract_foreground_rgba",
    "find_alpha_components", "load_font", "measure_alpha", "normalize_cutout_canvas",
    "pack_papercut_core", "pack_sprite_atlas", "query_assets_core",
    "render_rig_pose_sheet", "render_tri_background_qa_board", "sha256_file", "verify_catalog_core",
]
