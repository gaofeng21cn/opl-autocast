import type { Asset, Camera, Layout, Point, Pose, Rect } from "./types.ts";
import { textBox, type CardTitleOptions } from "./labels.ts";
import { hash } from "./motion.ts";
import { humanImageWidth } from "./humanScale.ts";
export const CAMERA_ANCHOR_Y_RATIO = 0.42;

function _makeOffscreenCanvas(w: number, h: number): HTMLCanvasElement | null {
  try {
    if (typeof document !== "undefined" && typeof document.createElement === "function") {
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.ceil(w));
      c.height = Math.max(1, Math.ceil(h));
      return c;
    }
    if (typeof OffscreenCanvas !== "undefined") {
      return new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h))) as unknown as HTMLCanvasElement;
    }
  } catch {
    // Fallback to direct draw in minimal test mocks.
  }
  return null;
}

const _PAPER_GRAIN_CACHE_MAX = 64;
const _paperGrainCache = new Map<string, HTMLCanvasElement>();

export class Stage {
  readonly images: Record<string, HTMLImageElement> = {};
  readonly assets: Record<string, Asset> = {};
  private extents: Record<string, Rect> = {};
  private layoutData: Layout = { subjects: [], text: [] };
  private clips: Rect[] = [];
  private _bgCache: HTMLCanvasElement | null | undefined = undefined;
  readonly _lumaCache = new Map<string, boolean>();
  hasDarkWalnutApron = false;
  _currentShotId = "";
  readonly g: CanvasRenderingContext2D;
  readonly width: number;
  readonly height: number;
  tracking = true;
  constructor(
    g: CanvasRenderingContext2D,
    width = 1280,
    height = 720,
  ) {
    this.g = g;
    this.width = width;
    this.height = height;
  }
  defaultCamera(): Camera {
    return {
      x: this.width / 2,
      y: this.height * CAMERA_ANCHOR_Y_RATIO,
      zoom: 1,
    };
  }
  /**
   * Clamp camera frustum so the authored [0..width] x [0..height] stage always covers
   * all four viewport corners under translation, zoom, and tilt without exposing
   * raw #e9e4d8 background margins or shifting headings into the top-left brand badge.
   */
  clampCamera(c: Camera, opts?: { clamp?: boolean }): Camera {
    if (opts?.clamp === false) return c;
    const w = this.width;
    const h = this.height;
    const ax = w / 2;
    const ay = h * CAMERA_ANCHOR_Y_RATIO;
    const rot = Number.isFinite(c.rotation) ? (c.rotation as number) : 0;
    const cos = Math.cos(rot);
    const sin = Math.sin(rot);
    const corners: [number, number][] = [
      [-ax, -ay],
      [w - ax, -ay],
      [-ax, h - ay],
      [w - ax, h - ay],
    ];
    const rx = corners.map(([dx, dy]) => dx * cos + dy * sin);
    const ry = corners.map(([dx, dy]) => -dx * sin + dy * cos);
    const minRx = Math.min(...rx);
    const maxRx = Math.max(...rx);
    const minRy = Math.min(...ry);
    const maxRy = Math.max(...ry);
    const minZoom = Math.max(1, (maxRx - minRx) / Math.max(1, w), (maxRy - minRy) / Math.max(1, h));
    const rawZoom = Number.isFinite(c.zoom) ? c.zoom : 1;
    const safeZoom = Math.max(minZoom, rawZoom);
    const minX = -minRx / safeZoom;
    const maxX = w - maxRx / safeZoom;
    const minY = -minRy / safeZoom;
    const maxY = h - maxRy / safeZoom;
    const rawX = Number.isFinite(c.x) ? c.x : ax;
    const rawY = Number.isFinite(c.y) ? c.y : ay;
    const clampedX = minX <= maxX ? Math.min(maxX, Math.max(minX, rawX)) : (minX + maxX) / 2;
    const clampedY = minY <= maxY ? Math.min(maxY, Math.max(minY, rawY)) : (minY + maxY) / 2;
    return {
      ...c,
      x: clampedX,
      y: clampedY,
      zoom: safeZoom,
      ...(c.rotation !== undefined ? { rotation: rot } : {}),
    };
  }
  screen(draw: () => void) {
    const g = this.g;
    g.save();
    try {
      if (typeof g.setTransform === "function") {
        g.setTransform(1, 0, 0, 1, 0, 0);
      }
      draw();
    } finally {
      g.restore();
    }
  }
  async load(list: Asset[]) {
    const imageExtRe = /\.(png|jpe?g|webp|gif|svg|avif)(?:$|[?#])/i;
    await Promise.all(
      list.map(
        (a) =>
          new Promise<void>((resolve, reject) => {
            this.assets[a.asset_id] = a;
            if (!a.path || !imageExtRe.test(a.path)) {
              resolve();
              return;
            }
            const im = new Image();
            im.onload = () => {
              this.images[a.asset_id] = im;
              const c = document.createElement("canvas");
              c.width = 180;
              c.height = Math.max(1, Math.round((180 * im.height) / im.width));
              const x = c.getContext("2d", { willReadFrequently: true })!;
              x.drawImage(im, 0, 0, c.width, c.height);
              let ext = { x: 0, y: 0, w: 1, h: 1 };
              try {
                const data = x.getImageData(0, 0, c.width, c.height).data;
                let l = c.width,
                  r = 0,
                  t = c.height,
                  b = 0;
                for (let y = 0; y < c.height; y++)
                  for (let i = 0; i < c.width; i++)
                    if (data[(y * c.width + i) * 4 + 3] > 24) {
                      l = Math.min(l, i);
                      r = Math.max(r, i + 1);
                      t = Math.min(t, y);
                      b = Math.max(b, y + 1);
                    }
                if (r > l)
                  ext = {
                    x: l / c.width,
                    y: t / c.height,
                    w: (r - l) / c.width,
                    h: (b - t) / c.height,
                  };
              } catch (e) {
                if (
                  !(e instanceof DOMException) ||
                  e.name !== "SecurityError"
                ) {
                  reject(e);
                  return;
                }
              }
              this.extents[a.asset_id] = ext;
              resolve();
            };
            im.onerror = () => reject(Error(`素材无法加载 ${a.path}`));
            im.src = a.path;
          }),
      ),
    );
  }
  reset() {
    this.g.setTransform(1, 0, 0, 1, 0, 0);
    this.g.globalAlpha = 1;
    this.hasDarkWalnutApron = false;
    this.layoutData = { subjects: [], text: [] };
    this.clips = [];
    this.tracking = true;
  }
  layout() {
    return this.layoutData;
  }
  group(pose: Pose, draw: () => void) {
    const g = this.g;
    g.save();
    try {
      g.translate(pose.x, pose.y);
      g.rotate(pose.rotation || 0);
      g.scale(pose.scale ?? 1, pose.scale ?? 1);
      g.globalAlpha *= pose.opacity ?? 1;
      draw();
    } finally {
      g.restore();
    }
  }
  camera(c: Camera, draw: () => void, opts?: { clamp?: boolean }) {
    const safe = this.clampCamera(c, opts);
    const g = this.g;
    g.save();
    try {
      g.translate(this.width / 2, this.height * CAMERA_ANCHOR_Y_RATIO);
      if (safe.rotation) g.rotate(safe.rotation);
      g.scale(safe.zoom, safe.zoom);
      g.translate(-safe.x, -safe.y);
      draw();
    } finally {
      g.restore();
    }
  }
  worldRect(rect: Rect): Rect {
    const m = this.g.getTransform(),
      p = [
        [rect.x, rect.y],
        [rect.x + rect.w, rect.y],
        [rect.x, rect.y + rect.h],
        [rect.x + rect.w, rect.y + rect.h],
      ].map(([x, y]) => ({
        x: m.a * x + m.c * y + m.e,
        y: m.b * x + m.d * y + m.f,
      }));
    const xs = p.map((p) => p.x),
      ys = p.map((p) => p.y);
    return {
      x: Math.min(...xs),
      y: Math.min(...ys),
      w: Math.max(...xs) - Math.min(...xs),
      h: Math.max(...ys) - Math.min(...ys),
    };
  }
  bounds(rect: Rect, kind: "text" | "subjects" = "subjects") {
    if (!this.tracking || this.g.globalAlpha < 0.025) return;
    let r = this.worldRect(rect);
    for (const c of this.clips) {
      const x = Math.max(r.x, c.x),
        y = Math.max(r.y, c.y);
      r = {
        x,
        y,
        w: Math.max(0, Math.min(r.x + r.w, c.x + c.w) - x),
        h: Math.max(0, Math.min(r.y + r.h, c.y + c.h) - y),
      };
    }
    if (r.w && r.h) this.layoutData[kind].push({ ...r, name: rect.name });
  }
  clip(path: () => void, rect: Rect, draw: () => void) {
    const g = this.g;
    g.save();
    path();
    g.clip();
    this.clips.push(this.worldRect(rect));
    try {
      draw();
    } finally {
      this.clips.pop();
      g.restore();
    }
  }
  shadow(lift = 2) {
    const g = this.g;
    g.shadowColor = "rgba(38,35,28,.23)";
    g.shadowBlur = 3 + lift * 0.7;
    g.shadowOffsetX = 1 + lift * 0.15;
    g.shadowOffsetY = 2 + lift * 0.5;
  }
  image(id: string, p: Pose & { w: number; anchor?: Point; lift?: number }) {
    const im = this.images[id];
    if (!im) throw Error(`未登记素材 ${id}`);
    const h = (p.w * im.height) / im.width,
      a = p.anchor || this.assets[id].registration?.pivot || { x: 0.5, y: 0.5 };
    this.group(p, () => {
      this.shadow(p.lift ?? 3);
      this.g.drawImage(im, -p.w * a.x, -h * a.y, p.w, h);
      const e = this.extents[id];
      this.bounds({
        x: p.w * (e.x - a.x),
        y: h * (e.y - a.y),
        w: p.w * e.w,
        h: h * e.h,
        name: id,
      });
    });
  }
  humanImage(id: string, p: Pose & { pixelsPerCm: number; anchor?: Point; lift?: number }) {
    const im = this.images[id];
    if (!im) throw Error(`未登记素材 ${id}`);
    const w = humanImageWidth(this.assets[id], im.width, im.height, p.pixelsPerCm);
    const { pixelsPerCm: _pixelsPerCm, ...pose } = p;
    this.image(id, { ...pose, w });
  }
  anchor(id: string, w: number, name: string): Point {
    const a = this.assets[id].registration?.anchors?.[name];
    if (!a) throw Error(`缺少连接点 ${id}.${name}`);
    const pivot = this.assets[id].registration?.pivot || { x: 0.5, y: 0.5 },
      im = this.images[id];
    return {
      x: (a.x - pivot.x) * w,
      y: ((a.y - pivot.y) * w * im.height) / im.width,
    };
  }
  text(
    text: string,
    x: number,
    y: number,
    size = 26,
    color = "#254a48",
    options: {
      align?: CanvasTextAlign;
      weight?: number;
      font?: string;
      screen?: boolean;
      /**
       * Optional explicit local region. Low-level text remains available for
       * hand-drawn marks, but paper labels should use textBox/label so the
       * region is measured and reviewed as a contract.
       */
      region?: Rect;
      owner?: string;
      placement?: "on-paper" | "annotation" | "screen";
    } = {},
  ) {
    const g = this.g;
    g.save();
    g.shadowColor = "transparent";
    const fontStack = options.font || '"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';
    g.font = `${options.weight || 600} ${size}px ${fontStack}`;
    g.textAlign = options.align || "center";
    g.textBaseline = "middle";
    g.fillStyle = color;
    g.fillText(text, x, y);
    const m = g.measureText(text),
      w = m.width,
      fallbackLeft = g.textAlign === "center" ? w / 2 : g.textAlign === "right" ? w : 0,
      inkLeft = m.actualBoundingBoxLeft ?? fallbackLeft,
      inkRight = m.actualBoundingBoxRight ?? (w - fallbackLeft),
      ascent = m.actualBoundingBoxAscent ?? size * 0.62,
      descent = m.actualBoundingBoxDescent ?? size * 0.62,
      left = x - inkLeft;
    this.bounds(
      {
        x: left,
        y: y - ascent,
        w: inkLeft + inkRight,
        h: ascent + descent,
        name: text,
      },
      "text",
    );
    if (options.region && this.tracking && g.globalAlpha >= 0.025) {
      const local = options.region;
      const ink = { x: left, y: y - ascent, w: inkLeft + inkRight, h: ascent + descent };
      const region = this.worldRect(local);
      const drawn = this.worldRect(ink);
      const overflow = {
        left: Math.max(0, local.x - ink.x),
        right: Math.max(0, ink.x + ink.w - local.x - local.w),
        top: Math.max(0, local.y - ink.y),
        bottom: Math.max(0, ink.y + ink.h - local.y - local.h),
      };
      const layout = this.layout() as Layout & { textRegions?: unknown[] };
      (layout.textRegions ??= []).push({
        text,
        owner: options.owner,
        placement: options.placement ?? "on-paper",
        region: { ...region, name: local.name },
        ink: { ...drawn, name: text },
        local_region: local,
        local_ink: ink,
        fits: Object.values(overflow).every((v) => v < 0.01),
        size,
        lines: [text],
        overflow,
      });
    }
    g.restore();
  }
  /**
   * Named entry point for on-paper labels. It keeps raw `text()` available
   * for illustration and screen captions while making the safe region
   * explicit at the call site.
   */
  label(text: string, box: Rect, opts: CardTitleOptions = {}) {
    return textBox(this, box, text, opts);
  }
  edge(x: number, y: number, w: number, h: number, seed = 1, rough = 4) {
    const g = this.g,
      n = Math.max(7, Math.round(w / 28));
    g.beginPath();
    g.moveTo(x, y);
    for (let i = 1; i <= n; i++)
      g.lineTo(x + (w * i) / n, y + (hash(seed + i) - 0.5) * rough);
    for (let i = 1; i <= 7; i++)
      g.lineTo(x + w + (hash(seed + 50 + i) - 0.5) * rough, y + (h * i) / 7);
    for (let i = n - 1; i >= 0; i--)
      g.lineTo(x + (w * i) / n, y + h + (hash(seed + 100 + i) - 0.5) * rough);
    for (let i = 6; i >= 1; i--)
      g.lineTo(x + (hash(seed + 150 + i) - 0.5) * rough, y + (h * i) / 7);
    g.closePath();
  }
  paper(
    p: Pose & {
      w: number;
      h: number;
      color?: string;
      seed?: number;
      lift?: number;
      name?: string;
    },
  ) {
    this.group(p, () => {
      const g = this.g,
        seed = p.seed || 1;
      this.shadow(p.lift ?? 2);
      this.edge(-p.w / 2, -p.h / 2, p.w, p.h, seed);
      g.fillStyle = p.color || "#f4ead7";
      g.fill();
      g.shadowColor = "transparent";
      g.strokeStyle = "#fff9eb99";
      g.lineWidth = 1.3;
      g.stroke();
      this.bounds({
        x: -p.w / 2,
        y: -p.h / 2,
        w: p.w,
        h: p.h,
        name: p.name || "paper",
      });
      this.clip(
        () => this.edge(-p.w / 2, -p.h / 2, p.w, p.h, seed),
        { x: -p.w / 2, y: -p.h / 2, w: p.w, h: p.h },
        () => {
          const cw = Math.max(1, Math.ceil(p.w));
          const ch = Math.max(1, Math.ceil(p.h));
          const key = `${cw}x${ch}:${seed}`;
          let tex = _paperGrainCache.get(key);
          if (!tex) {
            const off = _makeOffscreenCanvas(cw, ch);
            const ox = off?.getContext("2d");
            if (off && ox) {
              for (let i = 0; i < (p.w * p.h) / 190; i++) {
                ox.fillStyle = i % 3 ? "#816e52" : "#fffdf5";
                ox.fillRect(
                  cw * 0.5 + (hash(seed + i * 3) - 0.5) * p.w,
                  ch * 0.5 + (hash(seed + i * 7) - 0.5) * p.h,
                  0.7 + hash(i) * 2,
                  0.5,
                );
              }
              if (_paperGrainCache.size >= _PAPER_GRAIN_CACHE_MAX) {
                const oldest = _paperGrainCache.keys().next().value;
                if (oldest !== undefined) _paperGrainCache.delete(oldest);
              }
              _paperGrainCache.set(key, off);
              tex = off;
            }
          } else {
            _paperGrainCache.delete(key);
            _paperGrainCache.set(key, tex);
          }
          g.globalAlpha *= 0.09;
          if (tex) {
            g.drawImage(tex, -cw * 0.5, -ch * 0.5);
          } else {
            for (let i = 0; i < (p.w * p.h) / 190; i++) {
              g.fillStyle = i % 3 ? "#816e52" : "#fffdf5";
              g.fillRect(
                (hash(seed + i * 3) - 0.5) * p.w,
                (hash(seed + i * 7) - 0.5) * p.h,
                0.7 + hash(i) * 2,
                0.5,
              );
            }
          }
        },
      );
    });
  }
  background() {
    const g = this.g;
    if (this._bgCache === undefined) {
      const off = _makeOffscreenCanvas(this.width, this.height);
      const ox = off?.getContext("2d");
      if (off && ox) {
        ox.fillStyle = "#e9e4d8";
        ox.fillRect(0, 0, this.width, this.height);
        for (let i = 0; i < 2200; i++) {
          ox.globalAlpha = 0.025 + hash(i) * 0.04;
          ox.fillStyle = i % 4 ? "#79745f" : "#ffffff";
          ox.fillRect(
            hash(i + 8) * this.width,
            hash(i + 14) * this.height,
            0.6 + hash(i + 9) * 3,
            0.8,
          );
        }
        ox.globalAlpha = 1;
        this._bgCache = off;
      } else {
        this._bgCache = null;
      }
    }
    if (this._bgCache) {
      g.drawImage(this._bgCache, 0, 0);
      return;
    }
    g.fillStyle = "#e9e4d8";
    g.fillRect(0, 0, this.width, this.height);
    g.save();
    for (let i = 0; i < 2200; i++) {
      g.globalAlpha = 0.025 + hash(i) * 0.04;
      g.fillStyle = i % 4 ? "#79745f" : "#ffffff";
      g.fillRect(
        hash(i + 8) * this.width,
        hash(i + 14) * this.height,
        0.6 + hash(i + 9) * 3,
        0.8,
      );
    }
    g.restore();
  }
}
