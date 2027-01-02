#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic `paper_theatre` documentary stage renderer for Bilibili editorial segments.

Drives `templates/animation/paper_theatre/bili_editorial/index.html` inside headless Playwright
Chromium, streaming `window.__seek(t)` JPEG frames directly into `ffmpeg` stdin (zero temp PNG
sprawl, zero foreground focus steal), matching `1280x720`, `30fps`, `timescale=15360`,
`aac 192k 48kHz`. Also computes `mean_intra_shot_motion_l1` and `blank_strip_violations`
matching `anti_ppt_gate.py`.
"""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import argparse
import json
import mimetypes
import os
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
TEMPLATE_HTML = SCRIPT_DIR.parent / "templates" / "animation" / "paper_theatre" / "bili_editorial" / "index.html"
DEFAULT_FONT_DIR = Path.home() / "Library" / "Fonts"
FONT_SPECS = [
    ("Noto Serif CJK SC", 600, "NotoSerifCJKsc-SemiBold.otf"),
    ("Noto Serif CJK SC", 700, "NotoSerifCJKsc-Bold.otf"),
    ("Noto Sans CJK SC", 400, "NotoSansCJKsc-Regular.otf"),
    ("Noto Sans CJK SC", 500, "NotoSansCJKsc-Medium.otf"),
    ("Noto Sans CJK SC", 700, "NotoSansCJKsc-Bold.otf"),
]


_SKIA_STREAM_DRIVER = r"""
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
function loadSkiaCanvas() {
  const home = process.env.HOME || process.env.USERPROFILE || "";
  const cfgPre = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const cands = [
    process.env.OPL_SKIA_CANVAS_PATH || "",
    cfgPre.skia_canvas_path || "",
    home ? path.join(home, "workspace/opl-autocast/runtime/workbench/templates/animation/paper_theatre/node_modules/skia-canvas") : "",
    home ? path.join(home, "node_modules/skia-canvas") : "",
    "skia-canvas",
  ].filter(Boolean);
  for (const c of cands) {
    try { return require(c); } catch {}
  }
  return null;
}

const skia = loadSkiaCanvas();
if (!skia) {
  process.stderr.write("skia_canvas_unavailable\n");
  process.exit(42);
}

const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const fps = Number(cfg.fps || 30);
const dur = Math.max(0.5, Number(cfg.duration || 3.0));
const totalFrames = Math.max(1, Math.round(dur * fps));
const width = Number(cfg.width || 1280);
const height = Number(cfg.height || 720);

const { Canvas, FontLibrary, loadImage } = skia;
const canvas = new Canvas(width, height);
const html = fs.readFileSync(cfg.template_html, "utf8");
const mScript = html.match(/<script>([\s\S]*?)<\/script>/);
if (!mScript) throw new Error("bili_editorial script tag missing");

for (const fe of cfg.font_files_local || []) {
  FontLibrary.use(fe.family, fe.path);
}
const win = { __ready: false, __frameTime: 0, __total: dur, __cuts: [0, dur] };
const ctxMock = {
  window: win,
  document: {
    getElementById: () => canvas,
    createElement: (tag) => (tag === "canvas" ? new Canvas(320, 180) : {}),
    fonts: { add: () => {}, ready: Promise.resolve() },
  },
  FontFace: class {
    constructor(family, src, desc) { this.family = family; this.weight = (desc && desc.weight) || "400"; }
    async load() { return this; }
  },
  Image: class {
    set crossOrigin(_) {}
    set src(u) {
      loadImage(cfg.cutout_local_path || u).then((img) => {
        Object.assign(this, img);
        this.naturalWidth = img.width; this.naturalHeight = img.height;
        if (this.onload) this.onload();
      }).catch((e) => { if (this.onerror) this.onerror(e); });
    }
  },
  console, Math, Date, Promise, Object, Array, Number, String, Boolean, JSON,
};
vm.runInNewContext(mScript[1], ctxMock, { filename: "bili_editorial.js" });

const hwArgs = process.platform === "darwin"
  ? ["-c:v", "h264_videotoolbox", "-b:v", "6M", "-allow_sw", "1"]
  : ["-c:v", "libx264", "-profile:v", "high", "-level:v", "3.1", "-preset", "veryfast", "-crf", "20"];
const ffArgs = [
  "-y", "-v", "error",
  "-f", "rawvideo", "-pix_fmt", "rgba", "-s", `${width}x${height}`, "-framerate", String(fps), "-i", "-",
  "-i", cfg.audio_wav,
  "-t", dur.toFixed(3),
  "-vf", "scale=in_range=full:out_range=limited:out_color_matrix=bt709,format=yuv420p",
  ...hwArgs,
  "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
  "-r", String(fps),
  "-video_track_timescale", String(cfg.timescale || 15360),
  "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
  "-shortest", "-movflags", "+faststart",
  cfg.output_mp4,
];
const ff = spawn("ffmpeg", ffArgs, { stdio: ["pipe", "inherit", "pipe"] });
let ffErr = "";
ff.stderr.on("data", (d) => { ffErr += d.toString(); });
const ffExit = new Promise((resolve, reject) => {
  ff.on("error", reject);
  ff.on("close", (code) => {
    if (code === 0) resolve();
    else reject(new Error(`ffmpeg exit ${code}: ${ffErr.slice(-600)}`));
  });
});
const writeChunk = (buf) => new Promise((resolve, reject) => {
  if (ff.stdin.write(buf)) resolve();
  else ff.stdin.once("drain", resolve);
  ff.stdin.once("error", reject);
});

const t0 = Date.now();
const initInfo = await win.__initBiliStage(Object.assign({}, cfg.stage_spec, {
  cutout_url: cfg.cutout_local_path ? cfg.cutout_local_path : "",
}));
for (let i = 0; i < totalFrames; i++) {
  win.__seek(i / fps);
  await writeChunk(canvas.toBufferSync("raw"));
}
ff.stdin.end();
await ffExit;
process.stdout.write(JSON.stringify({
  ok: true,
  backend: "skia_canvas_raw",
  total_frames: totalFrames,
  elapsed_sec: Number(((Date.now() - t0) / 1000).toFixed(2)),
  init_info: initInfo,
}) + "\n");
"""

_NODE_STREAM_DRIVER = r"""
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
function loadPlaywright() {
  const home = process.env.HOME || process.env.USERPROFILE || "";
  const cfgPre = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const cands = [
    process.env.OPL_PLAYWRIGHT_PATH || "",
    cfgPre.workbench_playwright_path || "",
    process.env.OPL_AUTOCAST_PLAYWRIGHT_ROOT ? path.join(process.env.OPL_AUTOCAST_PLAYWRIGHT_ROOT, "node_modules/playwright") : "",
    home ? path.join(home, "workspace/opl-autocast/runtime/workbench/node_modules/playwright") : "",
    home ? path.join(home, "node_modules/playwright") : "",
    path.resolve(process.cwd(), "node_modules/playwright"),
    "playwright",
  ].filter(Boolean);
  const errs = [];
  for (const c of cands) {
    try { return require(c); } catch (e) { errs.push(`${c}: ${e.message}`); }
  }
  throw new Error(`Unable to load Playwright:\n${errs.join("\n")}`);
}

const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const fps = Number(cfg.fps || 30);
const dur = Math.max(0.5, Number(cfg.duration || 3.0));
const totalFrames = Math.max(1, Math.round(dur * fps));
const width = Number(cfg.width || 1280);
const height = Number(cfg.height || 720);
const jpegQ = Number(cfg.jpeg_quality || 0.92);

const ffArgs = [
  "-y", "-v", "error",
  "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", String(fps), "-i", "-",
  "-i", cfg.audio_wav,
  "-t", dur.toFixed(3),
  "-vf", "scale=in_range=full:out_range=limited:out_color_matrix=bt709,format=yuv420p",
  "-c:v", "libx264", "-profile:v", "high", "-level:v", "3.1", "-preset", "fast", "-crf", "20",
  "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
  "-r", String(fps),
  "-video_track_timescale", String(cfg.timescale || 15360),
  "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
  "-shortest", "-movflags", "+faststart",
  cfg.output_mp4,
];

const ff = spawn("ffmpeg", ffArgs, { stdio: ["pipe", "inherit", "pipe"] });
let ffErr = "";
ff.stderr.on("data", (d) => { ffErr += d.toString(); });
const ffExit = new Promise((resolve, reject) => {
  ff.on("error", reject);
  ff.on("close", (code) => {
    if (code === 0) resolve();
    else reject(new Error(`ffmpeg exit ${code}: ${ffErr.slice(-600)}`));
  });
});

function writeChunk(buf) {
  return new Promise((resolve, reject) => {
    if (ff.stdin.write(buf)) resolve();
    else ff.stdin.once("drain", resolve);
    ff.stdin.once("error", reject);
  });
}

const t0 = Date.now();
const { chromium } = loadPlaywright();
const browser = await chromium.launch({ headless: true });
let initInfo = null;
try {
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(cfg.stage_url, { waitUntil: "load" });
  initInfo = await page.evaluate(async (spec) => await window.__initBiliStage(spec), cfg.stage_spec);

  for (let i = 0; i < totalFrames; i++) {
    const t = i / fps;
    const b64 = await page.evaluate(({ tv, q }) => {
      window.__seek(tv);
      return window.__getFrameJpegBase64(q);
    }, { tv: t, q: jpegQ });
    await writeChunk(Buffer.from(b64, "base64"));
  }
  ff.stdin.end();
  await ffExit;
} finally {
  await browser.close();
}
const elapsedSec = (Date.now() - t0) / 1000;
process.stdout.write(JSON.stringify({
  ok: true,
  total_frames: totalFrames,
  elapsed_sec: Number(elapsedSec.toFixed(2)),
  init_info: initInfo,
}) + "\n");
"""


def _make_asset_handler(file_map: dict[str, Path]):
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            key = self.path.split("?", 1)[0]
            p = file_map.get(key)
            if p is None or not p.is_file():
                self.send_response(404)
                self.end_headers()
                return
            ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            if p.suffix.lower() == ".otf":
                ctype = "font/otf"
            elif p.suffix.lower() == ".webp":
                ctype = "image/webp"
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return Handler


def measure_stage_motion_and_apron(video_mp4: Path, duration_sec: float) -> dict[str, Any]:
    """Reuse `anti_ppt_gate` metric definition over `[96:540, 68:1212]` and bottom apron strip."""
    import numpy as np
    from PIL import Image

    t_e = max(0.20, min(duration_sec * 0.22, duration_sec - 0.50))
    t_l = max(t_e + 0.35, min(duration_sec * 0.78, duration_sec - 0.25))
    with tempfile.TemporaryDirectory(prefix="bili_qa_") as td:
        p_e = Path(td) / "e.png"
        p_l = Path(td) / "l.png"
        for tv, dst in ((t_e, p_e), (t_l, p_l)):
            _v4_run_cmd(
                ["ffmpeg", "-y", "-v", "error", "-ss", f"{tv:.3f}", "-i", str(video_mp4), "-frames:v", "1", str(dst)],
                check=True,
                timeout=30,
            )
        arr_e = np.asarray(Image.open(p_e).convert("RGB"), dtype=np.float32)
        arr_l = np.asarray(Image.open(p_l).convert("RGB"), dtype=np.float32)
    motion_l1 = float(np.mean(np.abs(arr_l[96:540, 68:1212, :] - arr_e[96:540, 68:1212, :])))
    bot_lum = float(arr_l[704:720, :, :].mean())
    apron_lum = float(arr_l[580:645, :, :].mean())
    blank_strip = 1 if (bot_lum > 165.0 and (bot_lum - apron_lum) > 75.0) else 0
    return {
        "mean_intra_shot_motion_l1": round(motion_l1, 3),
        "blank_strip_violations": blank_strip,
        "t_early": round(t_e, 2),
        "t_late": round(t_l, 2),
    }


def render_bili_editorial_segment(spec: dict[str, Any], *, node_bin: str = "/opt/homebrew/bin/node") -> dict[str, Any]:
    if not TEMPLATE_HTML.is_file():
        raise FileNotFoundError(f"Missing paper_theatre editorial template: {TEMPLATE_HTML}")
    font_dir = Path(str(spec.get("font_dir") or DEFAULT_FONT_DIR))
    file_map: dict[str, Path] = {"/index.html": TEMPLATE_HTML}
    font_entries: list[dict[str, Any]] = []
    for fam, wt, fn in FONT_SPECS:
        fp = font_dir / fn
        if not fp.is_file():
            raise FileNotFoundError(f"Required Simplified Chinese font missing: {fp}")
        route = f"/fonts/{fn}"
        file_map[route] = fp
        font_entries.append({"family": fam, "weight": wt, "route": route})

    cutout_route = ""
    raw_cutout = str(spec.get("cutout_path") or "").strip()
    if raw_cutout and Path(raw_cutout).is_file():
        cp = Path(raw_cutout)
        cutout_route = f"/assets/cutout{cp.suffix.lower()}"
        file_map[cutout_route] = cp

    out_mp4 = Path(spec["output_mp4"]).resolve()
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.5, float(spec["duration"]))
    fps = int(spec.get("fps") or 30)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_asset_handler(file_map))
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        stage_spec = {
            "theme": str(spec.get("theme") or "intro"),
            "duration": dur,
            "fps": fps,
            "kicker": str(spec.get("kicker") or ""),
            "title": str(spec.get("title") or ""),
            "subtitle": str(spec.get("subtitle") or ""),
            "cues": list(spec.get("cues") or []),
            "cutout_url": f"{base_url}{cutout_route}" if cutout_route else "",
            "font_files": [
                {"family": f["family"], "weight": f["weight"], "url": f"{base_url}{f['route']}"}
                for f in font_entries
            ],
        }
        with tempfile.TemporaryDirectory(prefix="bili_stage_") as td:
            driver_mjs = Path(td) / "driver.mjs"
            skia_mjs = Path(td) / "skia_driver.mjs"
            cfg_json = Path(td) / "cfg.json"
            driver_mjs.write_text(_NODE_STREAM_DRIVER, encoding="utf-8")
            skia_mjs.write_text(_SKIA_STREAM_DRIVER, encoding="utf-8")
            font_files_local = [
                {"family": f["family"], "weight": f["weight"], "path": str(file_map[f["route"]])}
                for f in font_entries
            ]
            cfg_json.write_text(
                json.dumps(
                    {
                        "stage_url": f"{base_url}/index.html",
                        "template_html": str(TEMPLATE_HTML),
                        "cutout_local_path": str(file_map[cutout_route]) if cutout_route else "",
                        "font_files_local": font_files_local,
                        "stage_spec": stage_spec,
                        "audio_wav": str(Path(spec["audio_wav"]).resolve()),
                        "output_mp4": str(out_mp4),
                        "duration": dur,
                        "fps": fps,
                        "width": 1280,
                        "height": 720,
                        "timescale": int(spec.get("timescale") or 15360),
                        "jpeg_quality": float(spec.get("jpeg_quality") or 0.92),
                        "workbench_playwright_path": str((SCRIPT_DIR.parent / "node_modules" / "playwright").resolve()),
                        "skia_canvas_path": str((SCRIPT_DIR.parent / "templates" / "animation" / "paper_theatre" / "node_modules" / "skia-canvas").resolve()),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            t0 = time.monotonic()
            # Prefer zero-Chromium skia-canvas raw RGBA + HW encoder (~8x-20x faster); fallback to Playwright if unavailable.
            proc = _v4_run_cmd(
                [node_bin, str(skia_mjs), str(cfg_json)],
                capture_output=True,
                text=True,
                timeout=max(120, int(dur * 6) + 90),
                check=False,
            )
            if proc.returncode == 42:
                proc = _v4_run_cmd(
                    [node_bin, str(driver_mjs), str(cfg_json)],
                    capture_output=True,
                    text=True,
                    timeout=max(120, int(dur * 6) + 90),
                    check=False,
                )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"render_bili_editorial_stage failed (rc={proc.returncode}): "
                    f"{(proc.stderr or proc.stdout).strip()[-800:]}"
                )
            lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip().startswith("{")]
            res = json.loads(lines[-1]) if lines else {"ok": True}
            res["wall_sec"] = round(time.monotonic() - t0, 2)
    finally:
        server.shutdown()
        server.server_close()

    if spec.get("verify_qa", True):
        qa = measure_stage_motion_and_apron(out_mp4, dur)
        res["qa"] = qa
        if qa["blank_strip_violations"] != 0:
            raise RuntimeError(f"Blank-strip violation detected on {out_mp4}: {qa}")
        if qa["mean_intra_shot_motion_l1"] < float(spec.get("min_motion_l1", 2.0)):
            raise RuntimeError(f"Motion L1 below threshold ({qa['mean_intra_shot_motion_l1']} < 2.0) on {out_mp4}")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="Render dynamic paper_theatre editorial segment for Bilibili")
    ap.add_argument("--spec", required=True, help="JSON spec path")
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    out = render_bili_editorial_segment(spec)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
