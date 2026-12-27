import type { ShotContext } from './types';
import { landPose, phase, shotBreath, SPRING, springEase } from './motion.ts';

function _contactShadow(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  radiusX: number,
  radiusY: number,
  lift01: number,
  opacity = 1,
) {
  if (lift01 <= 0.02 || opacity <= 0.02) return;
  g.save();
  try {
    g.fillStyle = `rgba(38,32,20,${0.14 * lift01 * opacity})`;
    g.beginPath();
    g.ellipse(
      x,
      y,
      Math.max(4, radiusX * (0.72 + lift01 * 0.22)),
      Math.max(2, radiusY * (0.67 + lift01 * 0.33)),
      0,
      0,
      Math.PI * 2,
    );
    g.fill();
  } finally {
    g.restore();
  }
}

const _ink = '#0a1917';
const _teal = '#194d45';
const _clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const _lerp = (a: number, b: number, p: number) => a + (b - a) * p;

function text(c: ShotContext, v: string, x: number, y: number, w = 250, size = 27, color = _ink) {
  if (!c.clean) {
    const bh = Math.max(54, Math.ceil(size * 1.45));
    c.stage.label(v, { x: x - w / 2, y: y - bh / 2, w, h: bh }, {
      size,
      minSize: size,
      maxLines: 1,
      color,
      weight: 800,
      owner: '物件命名:' + v,
    });
  }
}

function stroke(c: ShotContext, pts: number[][], color = _ink, w = 4, p = 1) {
  const g = c.stage.g;
  g.save();
  g.shadowColor = 'transparent';
  g.strokeStyle = color;
  g.lineWidth = w;
  g.lineCap = 'round';
  g.lineJoin = 'round';
  g.beginPath();
  g.moveTo(pts[0][0], pts[0][1]);
  const n = (pts.length - 1) * _clamp01(p);
  const j = Math.floor(n);
  for (let i = 1; i <= j; i++) g.lineTo(pts[i][0], pts[i][1]);
  if (j < pts.length - 1) {
    const a = pts[j];
    const b = pts[j + 1];
    const u = n - j;
    g.lineTo(_lerp(a[0], b[0], u), _lerp(a[1], b[1], u));
  }
  g.stroke();
  g.restore();
}

function circle(c: ShotContext, x: number, y: number, r: number, color = _teal, outline = '') {
  const g = c.stage.g;
  g.save();
  g.fillStyle = color;
  g.shadowColor = 'rgba(49,38,20,.15)';
  g.shadowBlur = 3;
  g.shadowOffsetY = 2;
  g.beginPath();
  g.arc(x, y, r, 0, Math.PI * 2);
  g.fill();
  if (outline) {
    g.strokeStyle = outline;
    g.lineWidth = 2;
    g.stroke();
  }
  g.restore();
}

function tick(c: ShotContext, x: number, y: number, p = 1) {
  stroke(c, [[x - 13, y], [x - 2, y + 12], [x + 22, y - 18]], _teal, 5, p);
}

export function paperHash(n: number): number {
  const x = Math.sin(n * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

export function roundRectPath(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const rad = Math.min(r, w / 2, h / 2);
  g.beginPath();
  g.moveTo(x + rad, y);
  g.lineTo(x + w - rad, y);
  g.quadraticCurveTo(x + w, y, x + w, y + rad);
  g.lineTo(x + w, y + h - rad);
  g.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  g.lineTo(x + rad, y + h);
  g.quadraticCurveTo(x, y + h, x, y + h - rad);
  g.lineTo(x, y + rad);
  g.quadraticCurveTo(x, y, x + rad, y);
  g.closePath();
}

const _PCS_GRAIN_CACHE_MAX = 64;
const _pcsGrainCache = new Map<string, HTMLCanvasElement>();
const _PCS_BG_CACHE_MAX = 16;
const _pcsBgCache = new Map<string, HTMLCanvasElement>();
const _PCS_TAPE_CACHE_MAX = 32;
const _pcsTapeCache = new Map<string, HTMLCanvasElement>();
const _PCS_HEADING_CACHE_MAX = 32;
const _pcsHeadingCache = new Map<string, { canvas: HTMLCanvasElement; ox: number; oy: number; tw: number; bx: number; by: number; bh: number }>();
const _PCS_CARD_CACHE_MAX = 64;
const _pcsCardCache = new Map<string, HTMLCanvasElement>();

function _pcsCanBlit(g: CanvasRenderingContext2D): boolean {
  return typeof g.drawImage === 'function';
}

function _pcsMakeOffscreen(w: number, h: number): HTMLCanvasElement | null {
  try {
    if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
      const c = document.createElement('canvas');
      c.width = Math.max(1, Math.ceil(w));
      c.height = Math.max(1, Math.ceil(h));
      return c;
    }
    if (typeof OffscreenCanvas !== 'undefined') {
      return new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h))) as unknown as HTMLCanvasElement;
    }
  } catch {
    // Fallback to direct drawing when running under minimal canvas mocks.
  }
  return null;
}

function _pcsLruSet(map: Map<string, HTMLCanvasElement>, key: string, val: HTMLCanvasElement, max: number) {
  if (map.size >= max) {
    const oldest = map.keys().next().value;
    if (oldest !== undefined) map.delete(oldest);
  }
  map.set(key, val);
}

export function fillPaperGrain(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  seed: number,
  count: number,
  alpha = 0.075,
) {
  const cw = Math.max(1, Math.ceil(w) + 4);
  const ch = Math.max(1, Math.ceil(h) + 4);
  const key = `${cw}x${ch}:${seed}:${count}:${alpha}`;
  let tex = _pcsGrainCache.get(key);
  if (!tex) {
    const off = _pcsMakeOffscreen(cw, ch);
    const ox = off?.getContext('2d');
    if (off && ox) {
      for (let i = 0; i < count; i++) {
        const gx = paperHash(seed + i * 3.1) * w;
        const gy = paperHash(seed + i * 7.3) * h;
        const gw = 0.8 + paperHash(seed + i * 11.7) * 2.6;
        const gh = 0.6 + paperHash(seed + i * 5.9) * 0.8;
        ox.globalAlpha = alpha * (0.45 + paperHash(seed + i * 13.3) * 0.55);
        ox.fillStyle = i % 3 === 0 ? '#fffdf6' : '#7f694d';
        ox.fillRect(gx, gy, gw, gh);
      }
      ox.globalAlpha = 1;
      _pcsLruSet(_pcsGrainCache, key, off, _PCS_GRAIN_CACHE_MAX);
      tex = off;
    }
  } else {
    _pcsGrainCache.delete(key);
    _pcsGrainCache.set(key, tex);
  }
  if (tex) {
    g.drawImage(tex, x, y);
    return;
  }
  g.save();
  for (let i = 0; i < count; i++) {
    const gx = x + paperHash(seed + i * 3.1) * w;
    const gy = y + paperHash(seed + i * 7.3) * h;
    const gw = 0.8 + paperHash(seed + i * 11.7) * 2.6;
    const gh = 0.6 + paperHash(seed + i * 5.9) * 0.8;
    g.globalAlpha = alpha * (0.45 + paperHash(seed + i * 13.3) * 0.55);
    g.fillStyle = i % 3 === 0 ? '#fffdf6' : '#7f694d';
    g.fillRect(gx, gy, gw, gh);
  }
  g.restore();
}

export function drawWashiTape(
  c: ShotContext,
  x: number,
  y: number,
  w: number,
  h: number,
  rot: number,
  _seed: number,
  stripe = '#1f6356',
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const paintTape = (ctx: CanvasRenderingContext2D) => {
    ctx.shadowColor = 'rgba(44,32,18,0.20)';
    ctx.shadowBlur = 5;
    ctx.shadowOffsetX = 1;
    ctx.shadowOffsetY = 2;
    ctx.beginPath();
    const hw = w / 2;
    const hh = h / 2;
    const teeth = 5;
    ctx.moveTo(-hw, -hh);
    ctx.lineTo(hw, -hh);
    for (let i = 1; i <= teeth; i++) {
      const ty = -hh + (h * i) / teeth;
      const tx = hw + (i % 2 === 1 ? 3.2 : -1.4);
      ctx.lineTo(tx, ty);
    }
    ctx.lineTo(-hw, hh);
    for (let i = teeth - 1; i >= 0; i--) {
      const ty = -hh + (h * i) / teeth;
      const tx = -hw - (i % 2 === 1 ? 3.2 : -1.4);
      ctx.lineTo(tx, ty);
    }
    ctx.closePath();
    ctx.fillStyle = 'rgba(237,221,182,0.90)';
    ctx.fill();
    ctx.shadowColor = 'transparent';
    ctx.clip();
    ctx.strokeStyle = stripe;
    ctx.globalAlpha = 0.22;
    ctx.lineWidth = 2.4;
    for (let sx = -hw - 20; sx <= hw + 20; sx += 11) {
      ctx.beginPath();
      ctx.moveTo(sx, -hh - 4);
      ctx.lineTo(sx + 10, hh + 4);
      ctx.stroke();
    }
    ctx.globalAlpha = 0.35;
    ctx.strokeStyle = 'rgba(255,252,242,0.7)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(-hw + 2, -hh + 1.5);
    ctx.lineTo(hw - 2, -hh + 1.5);
    ctx.stroke();
  };

  g.save();
  g.translate(x, y);
  g.rotate(rot);
  if (_pcsCanBlit(g)) {
    const pad = 12;
    const cw = Math.ceil(w + pad * 2);
    const ch = Math.ceil(h + pad * 2);
    const key = `${Math.round(w)}x${Math.round(h)}:${stripe}`;
    let tex = _pcsTapeCache.get(key);
    if (!tex) {
      const off = _pcsMakeOffscreen(cw, ch);
      const ox = off?.getContext('2d');
      if (off && ox) {
        ox.save();
        ox.translate(cw / 2, ch / 2);
        paintTape(ox);
        ox.restore();
        _pcsLruSet(_pcsTapeCache, key, off, _PCS_TAPE_CACHE_MAX);
        tex = off;
      }
    } else {
      _pcsTapeCache.delete(key);
      _pcsTapeCache.set(key, tex);
    }
    if (tex) {
      g.drawImage(tex, -cw / 2, -ch / 2);
      g.restore();
      c.stage.tracking = prev;
      return;
    }
  }
  paintTape(g);
  g.restore();
  c.stage.tracking = prev;
}

/**
 * Execute a proscenium / HUD drawing block in un-zoomed screen coordinates (1280x720)
 * even when invoked from inside `s.camera(...) -> shot.render(c)`.
 */
export function withScreenSpace<T>(c: ShotContext, draw: () => T): T {
  const stageAny = c.stage as unknown as { screen?: (fn: () => void) => void; g: CanvasRenderingContext2D };
  if (typeof stageAny.screen === 'function') {
    let out!: T;
    stageAny.screen(() => {
      out = draw();
    });
    return out;
  }
  const g = c.stage.g;
  g.save();
  try {
    if (typeof g.setTransform === 'function') {
      g.setTransform(1, 0, 0, 1, 0, 0);
    }
    return draw();
  } finally {
    g.restore();
  }
}

/**
 * Shared top heading bar rendered in screen space, clamped at x = 158 >= 146
 * so it never collides with the top-left 示例主讲 badge (G11).
 */
export function drawPapercutHeading(c: ShotContext, title: string, owner = 'papercut_heading') {
  withScreenSpace(c, () => {
    const g = c.stage.g;
    if (_pcsCanBlit(g)) {
      let cached = _pcsHeadingCache.get(title);
      if (!cached) {
        const prev = c.stage.tracking;
        c.stage.tracking = false;
        g.save();
        g.font = '700 24px "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';
        const tw = g.measureText(title).width;
        g.restore();
        const bx = 158;
        const by = 20;
        const bw = Math.ceil(tw) + 70;
        const bh = 48;
        const pad = 20;
        const ox = bx - pad;
        const oy = by - pad;
        const cw = bw + pad * 2 + 8;
        const ch = bh + pad * 2 + 8;
        const off = _pcsMakeOffscreen(cw, ch);
        const ctx = off?.getContext('2d');
        if (off && ctx) {
          ctx.save();
          ctx.translate(-ox, -oy);
          ctx.shadowColor = 'rgba(36,26,16,0.22)';
          ctx.shadowBlur = 10;
          ctx.shadowOffsetX = 2;
          ctx.shadowOffsetY = 4;
          roundRectPath(ctx, bx + 6, by + 5, bw, bh, 12);
          ctx.fillStyle = '#d8b87a';
          ctx.fill();
          roundRectPath(ctx, bx, by, bw, bh, 12);
          ctx.fillStyle = '#185549';
          ctx.fill();
          ctx.shadowColor = 'transparent';
          ctx.strokeStyle = '#f5ebd4';
          ctx.lineWidth = 1.8;
          ctx.stroke();
          ctx.beginPath();
          ctx.arc(bx + 24, by + bh / 2, 5.5, 0, Math.PI * 2);
          ctx.fillStyle = '#ebc270';
          ctx.fill();
          ctx.strokeStyle = '#fff8e6';
          ctx.lineWidth = 1.2;
          ctx.stroke();
          ctx.font = '700 24px "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillStyle = '#fbf7ec';
          ctx.fillText(title, bx + 42, by + bh / 2 + 0.5);
          ctx.restore();
          if (_pcsHeadingCache.size >= _PCS_HEADING_CACHE_MAX) {
            const oldest = _pcsHeadingCache.keys().next().value;
            if (oldest !== undefined) _pcsHeadingCache.delete(oldest);
          }
          cached = { canvas: off, ox, oy, tw, bx, by, bh };
          _pcsHeadingCache.set(title, cached);
        }
        c.stage.tracking = prev;
      } else {
        _pcsHeadingCache.delete(title);
        _pcsHeadingCache.set(title, cached);
      }
      if (cached) {
        g.drawImage(cached.canvas, cached.ox, cached.oy);
        if (c.stage.tracking) {
          c.stage.bounds({ x: cached.bx + 42, y: cached.by + cached.bh / 2 - 12, w: cached.tw, h: 24, name: title }, 'text');
        }
        return;
      }
    }
    const prev = c.stage.tracking;
    c.stage.tracking = false;
    g.save();
    g.font = '700 24px "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';
    const tw = g.measureText(title).width;
    const bx = 158;
    const by = 20;
    const bw = Math.ceil(tw) + 70;
    const bh = 48;
    g.shadowColor = 'rgba(36,26,16,0.22)';
    g.shadowBlur = 10;
    g.shadowOffsetX = 2;
    g.shadowOffsetY = 4;
    roundRectPath(g, bx + 6, by + 5, bw, bh, 12);
    g.fillStyle = '#d8b87a';
    g.fill();
    roundRectPath(g, bx, by, bw, bh, 12);
    g.fillStyle = '#185549';
    g.fill();
    g.shadowColor = 'transparent';
    g.strokeStyle = '#f5ebd4';
    g.lineWidth = 1.8;
    g.stroke();
    g.beginPath();
    g.arc(bx + 24, by + bh / 2, 5.5, 0, Math.PI * 2);
    g.fillStyle = '#ebc270';
    g.fill();
    g.strokeStyle = '#fff8e6';
    g.lineWidth = 1.2;
    g.stroke();
    g.restore();
    c.stage.tracking = prev;
    c.stage.text(title, bx + 42, by + bh / 2 + 0.5, 24, '#fbf7ec', {
      align: 'left',
      weight: 700,
      placement: 'screen',
      owner,
    });
  });
}

/**
 * Stacked 3-layer hand-cut cardstock sheet with dashed inner stitch, paper fibre,
 * and optional washi tape corners. Registers stage.bounds for layout verification.
 */
export function drawStackedCard(
  c: ShotContext,
  w: number,
  h: number,
  name: string,
  opts: {
    backColor?: string;
    midColor?: string;
    faceColor?: string;
    borderColor?: string;
    radius?: number;
    seed?: number;
    tape?: boolean;
    tapeStripeLeft?: string;
    tapeStripeRight?: string;
    drawCenterFold?: boolean;
  } = {},
) {
  const g = c.stage.g;
  const prevTrack = c.stage.tracking;
  c.stage.tracking = false;
  const r = opts.radius ?? 18;
  const hw = w / 2;
  const hh = h / 2;
  const backColor = opts.backColor ?? '#c7dbd0';
  const midColor = opts.midColor ?? '#ecdab7';
  const faceColor = opts.faceColor ?? '#fcf7ea';
  const borderColor = opts.borderColor ?? '#d6c8ad';
  const cardSeed = opts.seed ?? 419;
  const hasFold = Boolean(opts.drawCenterFold);

  const paintCardBody = (ctx: CanvasRenderingContext2D) => {
    ctx.save();
    ctx.rotate(-0.020);
    ctx.shadowColor = 'rgba(40,30,18,0.16)';
    ctx.shadowBlur = 10;
    ctx.shadowOffsetX = 2;
    ctx.shadowOffsetY = 5;
    roundRectPath(ctx, -hw - 2, -hh - 2, w + 4, h + 4, r);
    ctx.fillStyle = backColor;
    ctx.fill();
    ctx.shadowColor = 'transparent';
    ctx.strokeStyle = '#f5efe0';
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.restore();

    ctx.save();
    ctx.rotate(0.012);
    ctx.shadowColor = 'rgba(40,30,18,0.14)';
    ctx.shadowBlur = 8;
    ctx.shadowOffsetX = 1;
    ctx.shadowOffsetY = 4;
    roundRectPath(ctx, -hw, -hh, w, h, r);
    ctx.fillStyle = midColor;
    ctx.fill();
    ctx.restore();

    ctx.save();
    ctx.shadowColor = 'rgba(36,26,14,0.24)';
    ctx.shadowBlur = 14;
    ctx.shadowOffsetX = 2;
    ctx.shadowOffsetY = 6;
    roundRectPath(ctx, -hw, -hh, w, h, r);
    ctx.fillStyle = faceColor;
    ctx.fill();
    ctx.shadowColor = 'transparent';
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 2.5;
    ctx.stroke();

    roundRectPath(ctx, -hw + 12, -hh + 12, w - 24, h - 24, Math.max(8, r - 5));
    ctx.setLineDash([7, 6]);
    ctx.strokeStyle = 'rgba(176,158,128,0.45)';
    ctx.lineWidth = 1.4;
    ctx.stroke();
    ctx.setLineDash([]);
    fillPaperGrain(ctx, -hw + 8, -hh + 8, w - 16, h - 16, cardSeed, 150, 0.05);

    if (hasFold) {
      const foldGrad = ctx.createLinearGradient(-16, 0, 16, 0);
      foldGrad.addColorStop(0, 'rgba(140,122,94,0)');
      foldGrad.addColorStop(0.5, 'rgba(120,100,72,0.15)');
      foldGrad.addColorStop(1, 'rgba(255,252,244,0.35)');
      ctx.fillStyle = foldGrad;
      ctx.fillRect(-16, -hh + 12, 32, h - 24);
    }
    ctx.restore();
  };

  let blitted = false;
  if (_pcsCanBlit(g) && w <= 1400 && h <= 800) {
    const pad = 28;
    const cw = Math.ceil(w + pad * 2);
    const ch = Math.ceil(h + pad * 2);
    const key = `${Math.round(w)}x${Math.round(h)}:${r}:${backColor}:${midColor}:${faceColor}:${borderColor}:${cardSeed}:${hasFold ? 1 : 0}`;
    let tex = _pcsCardCache.get(key);
    if (!tex) {
      const off = _pcsMakeOffscreen(cw, ch);
      const ctx = off?.getContext('2d');
      if (off && ctx) {
        ctx.save();
        ctx.translate(cw / 2, ch / 2);
        paintCardBody(ctx);
        ctx.restore();
        _pcsLruSet(_pcsCardCache, key, off, _PCS_CARD_CACHE_MAX);
        tex = off;
      }
    } else {
      _pcsCardCache.delete(key);
      _pcsCardCache.set(key, tex);
    }
    if (tex) {
      g.drawImage(tex, -cw / 2, -ch / 2);
      blitted = true;
    }
  }
  if (!blitted) {
    paintCardBody(g);
  }

  c.stage.tracking = prevTrack;
  c.stage.bounds({ x: -hw, y: -hh, w, h, name });

  if (opts.tape !== false) {
    const tx = Math.max(70, hw * 0.68);
    drawWashiTape(c, -tx, -hh + 2, 62, 19, -0.22, 17, opts.tapeStripeLeft ?? '#1f6356');
    drawWashiTape(c, tx, -hh + 4, 62, 19, 0.19, 29, opts.tapeStripeRight ?? '#b85035');
  }
}

/** Pin-free cardstock label pill (G12) with subtle layered paper backing. */
export function drawPaperTag(
  c: ShotContext,
  x: number,
  y: number,
  w: number,
  h: number,
  label: string,
  opts: {
    fill?: string;
    border?: string;
    textColor?: string;
    size?: number;
    name?: string;
  } = {},
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const hw = w / 2;
  const hh = h / 2;
  g.save();
  g.translate(x, y);
  g.shadowColor = 'rgba(36,26,14,0.20)';
  g.shadowBlur = 8;
  g.shadowOffsetX = 1.5;
  g.shadowOffsetY = 3.5;
  roundRectPath(g, -hw + 3, -hh + 3, w, h, 12);
  g.fillStyle = '#dec9a4';
  g.fill();
  roundRectPath(g, -hw, -hh, w, h, 12);
  g.fillStyle = opts.fill ?? '#fcf7ea';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = opts.border ?? '#cbbba0';
  g.lineWidth = 2;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
  c.stage.bounds({ x: x - hw, y: y - hh, w, h, name: opts.name ?? label });
  text(c, label, x, y, w - 28, opts.size ?? 30, opts.textColor ?? '#132a25');
}

export function drawPapercutCheckBadge(c: ShotContext, x: number, y: number, p: number) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.shadowColor = 'rgba(28,44,36,0.22)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 2;
  g.beginPath();
  g.arc(x, y, 15.5, 0, Math.PI * 2);
  g.fillStyle = '#bfe2d2';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#1f6a58';
  g.lineWidth = 2;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
  tick(c, x, y, p);
}

/** Crisp paper-backed pointer stroke with start dot (G07). */
export function drawPapercutPointerLine(
  c: ShotContext,
  pts: number[][],
  color: string,
  p: number,
  width = 5,
) {
  if (p <= 0.01) return;
  stroke(c, pts, 'rgba(252,247,234,0.88)', width + 4, p);
  stroke(c, pts, color, width, p);
  if (p > 0.15) {
    circle(c, pts[0][0], pts[0][1], 6, color, '#fcf7ea');
  }
}

/**
 * Procedural tabletop paper-theatre backdrops for S01..S03.
 * Bottom y=566..720 always renders dark walnut wood cardstock (luminance < 80)
 * so overlays.ts white 38px captions stay crisp and high-contrast.
 */
function _renderCachedLayer(
  g: CanvasRenderingContext2D,
  key: string,
  ox: number,
  oy: number,
  w: number,
  h: number,
  paint: (ctx: CanvasRenderingContext2D) => void,
) {
  let tex = _pcsBgCache.get(key);
  if (!tex) {
    const off = _pcsMakeOffscreen(w, h);
    const ctx = off?.getContext('2d');
    if (off && ctx) {
      ctx.save();
      ctx.translate(-ox, -oy);
      paint(ctx);
      ctx.restore();
      _pcsLruSet(_pcsBgCache, key, off, _PCS_BG_CACHE_MAX);
      tex = off;
    }
  } else {
    _pcsBgCache.delete(key);
    _pcsBgCache.set(key, tex);
  }
  if (tex) {
    g.drawImage(tex, ox, oy);
  } else {
    paint(g);
  }
}

export function drawPapercutTableStage(
  c: ShotContext,
  variant: 'warm_desk' | 'blueprint_mat' | 'compare_board',
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  _renderCachedLayer(g, `table-bg:${variant}`, -240, -180, 1760, 920, (ctx) => {
    ctx.save();
    const bgGrad = ctx.createLinearGradient(0, -40, 1280, 580);
    if (variant === 'warm_desk') {
      bgGrad.addColorStop(0, '#f6efe0');
      bgGrad.addColorStop(0.6, '#ece0c7');
      bgGrad.addColorStop(1, '#dfd0b3');
    } else if (variant === 'blueprint_mat') {
      bgGrad.addColorStop(0, '#f2ede0');
      bgGrad.addColorStop(0.55, '#e5e3d6');
      bgGrad.addColorStop(1, '#d8d7c6');
    } else {
      bgGrad.addColorStop(0, '#f5eee0');
      bgGrad.addColorStop(0.6, '#eae1cd');
      bgGrad.addColorStop(1, '#ddd0b7');
    }
    ctx.fillStyle = bgGrad;
    ctx.fillRect(-240, -180, 1760, 920);
    fillPaperGrain(ctx, -120, -80, 1520, 680, 130 + variant.length * 17, 460, 0.06);

    ctx.save();
    ctx.shadowColor = 'rgba(42,32,20,0.16)';
    ctx.shadowBlur = 12;
    ctx.shadowOffsetY = 4;
    if (variant === 'warm_desk') {
      roundRectPath(ctx, 56, 106, 1168, 442, 22);
      ctx.fillStyle = '#d3dfd4';
      ctx.fill();
      ctx.shadowColor = 'transparent';
      ctx.strokeStyle = '#faf4e6';
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.strokeStyle = 'rgba(31,99,86,0.16)';
      ctx.lineWidth = 2;
      ctx.strokeRect(76, 124, 1128, 404);
    } else if (variant === 'blueprint_mat') {
      roundRectPath(ctx, 52, 106, 1176, 444, 20);
      ctx.fillStyle = '#cbdbd2';
      ctx.fill();
      ctx.shadowColor = 'transparent';
      ctx.strokeStyle = '#f8f3e6';
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.strokeStyle = 'rgba(28,82,72,0.08)';
      ctx.lineWidth = 1.2;
      for (let gx = 100; gx <= 1180; gx += 64) {
        ctx.beginPath();
        ctx.moveTo(gx, 120);
        ctx.lineTo(gx, 536);
        ctx.stroke();
      }
      for (let gy = 148; gy <= 520; gy += 64) {
        ctx.beginPath();
        ctx.moveTo(72, gy);
        ctx.lineTo(1208, gy);
        ctx.stroke();
      }
    } else {
      roundRectPath(ctx, 48, 106, 1184, 444, 22);
      ctx.fillStyle = '#ddd4bf';
      ctx.fill();
      ctx.shadowColor = 'transparent';
      ctx.strokeStyle = '#fbf6ea';
      ctx.lineWidth = 2.5;
      ctx.stroke();
      roundRectPath(ctx, 66, 120, 1148, 416, 16);
      ctx.fillStyle = '#cfdcd4';
      ctx.fill();
    }
    ctx.restore();
    ctx.restore();
  });

  // Screen-pinned bottom dark walnut cardstock desk apron (y=558..720+) guaranteeing
  // crisp white captions and zero bottom blank strip under any shot camera.
  withScreenSpace(c, () => {
    (c.stage as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron = true;
    _renderCachedLayer(g, 'table-apron:walnut', -160, -80, 1600, 880, (ctx) => {
      ctx.save();
      ctx.save();
      ctx.shadowColor = 'rgba(26,16,8,0.28)';
      ctx.shadowBlur = 10;
      ctx.shadowOffsetY = -3;
      ctx.fillStyle = '#b48659';
      ctx.fillRect(-160, 558, 1600, 14);
      ctx.restore();
      ctx.fillStyle = '#f7e5c5';
      ctx.fillRect(-160, 558, 1600, 2);

      const apronGrad = ctx.createLinearGradient(0, 572, 0, 740);
      apronGrad.addColorStop(0, '#63432b');
      apronGrad.addColorStop(1, '#4c321e');
      ctx.fillStyle = apronGrad;
      ctx.fillRect(-160, 572, 1600, 220);
      ctx.fillStyle = 'rgba(22,12,6,0.34)';
      ctx.fillRect(-160, 572, 1600, 4);
      fillPaperGrain(ctx, -60, 576, 1400, 150, 389, 220, 0.04);

      const vig = ctx.createRadialGradient(640, 320, 320, 640, 340, 840);
      vig.addColorStop(0, 'rgba(62,48,28,0)');
      vig.addColorStop(1, 'rgba(62,48,28,0.10)');
      ctx.fillStyle = vig;
      ctx.fillRect(-120, -80, 1520, 880);
      ctx.restore();
    });
  });

  c.stage.tracking = prev;
}

/**
 * S04 close-up papercut clinic backdrop (retained from validated Pilot C).
 */
/**
 * Full-bleed radial cardstock theatre backdrop with screen-locked bottom dark walnut apron
 * (y=562..720) so single-line or bilingual captions always stay grounded with zero bottom gap.
 */
export function drawPapercutRadialBackdrop(
  c: ShotContext,
  edgeColor: string,
  centerColor: string,
  cx = 640,
  cy = 295,
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const rKey = `radial:${edgeColor}:${centerColor}:${Math.round(cx)}:${Math.round(cy)}`;
  _renderCachedLayer(g, rKey, -240, -180, 1760, 1080, (ctx) => {
    ctx.save();
    const wash = ctx.createRadialGradient(cx, cy, 70, cx, cy, 860);
    wash.addColorStop(0, centerColor);
    wash.addColorStop(1, edgeColor);
    ctx.fillStyle = wash;
    ctx.fillRect(-240, -180, 1760, 1080);
    fillPaperGrain(ctx, -60, -40, 1400, 620, 37, 520, 0.09);
    ctx.restore();
  });

  withScreenSpace(c, () => {
    (c.stage as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron = true;
    _renderCachedLayer(g, 'radial-apron:walnut', -160, 100, 1600, 690, (ctx) => {
      ctx.save();
      ctx.strokeStyle = 'rgba(255,243,216,0.16)';
      ctx.lineWidth = 2;
      ctx.strokeRect(44, 114, 1192, 428);

      ctx.fillStyle = '#b88b5a';
      ctx.fillRect(-160, 562, 1600, 8);
      ctx.fillStyle = 'rgba(255,244,218,0.45)';
      ctx.fillRect(-160, 562, 1600, 2);
      const apron = ctx.createLinearGradient(0, 570, 0, 720);
      apron.addColorStop(0, '#462f1f');
      apron.addColorStop(1, '#2f1e13');
      ctx.fillStyle = apron;
      ctx.fillRect(-160, 570, 1600, 220);
      fillPaperGrain(ctx, 0, 572, 1280, 146, 91, 180, 0.045);
      ctx.restore();
    });
  });

  c.stage.tracking = prev;
}

export function drawPapercutClinicBackdrop(c: ShotContext) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  _renderCachedLayer(g, 'clinic-backdrop:v1', -240, -180, 1760, 1080, (g) => {
  g.save();
  const wallGrad = g.createLinearGradient(-80, -40, 1360, 540);
  wallGrad.addColorStop(0, '#f7f1e3');
  wallGrad.addColorStop(0.55, '#f1e7d2');
  wallGrad.addColorStop(1, '#e7dac1');
  g.fillStyle = wallGrad;
  g.fillRect(-240, -180, 1760, 1080);
  fillPaperGrain(g, -60, -40, 1400, 560, 101, 420, 0.06);

  // Soft sage wainscoting paper sheet
  g.save();
  g.shadowColor = 'rgba(44,34,22,0.12)';
  g.shadowBlur = 8;
  g.shadowOffsetY = -2;
  g.fillStyle = '#d8e4dc';
  g.fillRect(-160, 342, 1600, 224);
  g.restore();
  g.save();
  g.strokeStyle = 'rgba(88,114,98,0.12)';
  g.lineWidth = 1.5;
  for (let wx = -40; wx <= 1320; wx += 76) {
    g.beginPath();
    g.moveTo(wx, 348);
    g.lineTo(wx, 558);
    g.stroke();
  }
  g.restore();
  fillPaperGrain(g, -60, 348, 1400, 206, 207, 220, 0.055);

  // Cream cardstock dado moulding strip
  g.save();
  g.shadowColor = 'rgba(42,32,20,0.20)';
  g.shadowBlur = 6;
  g.shadowOffsetY = 3;
  g.fillStyle = '#fbf6eb';
  g.fillRect(-160, 330, 1600, 15);
  g.restore();
  g.fillStyle = '#fffdf7';
  g.fillRect(-160, 330, 1600, 2);

  // Framed layered cardstock botanical relief on upper-right wall
  g.save();
  g.translate(1152, 206);
  g.shadowColor = 'rgba(42,32,20,0.22)';
  g.shadowBlur = 12;
  g.shadowOffsetX = 2;
  g.shadowOffsetY = 5;
  roundRectPath(g, -76, -88, 152, 176, 10);
  g.fillStyle = '#d7c29f';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#efe3cc';
  g.lineWidth = 2;
  g.stroke();
  roundRectPath(g, -64, -76, 128, 152, 6);
  g.fillStyle = '#f8f2e4';
  g.fill();
  roundRectPath(g, -52, -64, 104, 128, 4);
  g.fillStyle = '#dfede6';
  g.fill();
  g.save();
  g.clip();
  g.shadowColor = 'rgba(60,46,20,0.18)';
  g.shadowBlur = 4;
  g.shadowOffsetY = 2;
  g.beginPath();
  g.arc(24, -28, 18, 0, Math.PI * 2);
  g.fillStyle = '#e8be6c';
  g.fill();
  g.beginPath();
  g.moveTo(-60, 26);
  g.quadraticCurveTo(-8, -6, 58, 20);
  g.lineTo(58, 72);
  g.lineTo(-60, 72);
  g.closePath();
  g.fillStyle = '#9dbba9';
  g.fill();
  g.beginPath();
  g.moveTo(-60, 42);
  g.quadraticCurveTo(10, 16, 58, 38);
  g.lineTo(58, 72);
  g.lineTo(-60, 72);
  g.closePath();
  g.fillStyle = '#729985';
  g.fill();
  const leaves = [
    { x: -16, y: 16, rot: -0.35, sc: 1.0 },
    { x: 4, y: 6, rot: 0.05, sc: 1.12 },
    { x: 22, y: 20, rot: 0.42, sc: 0.92 },
  ];
  for (const lf of leaves) {
    g.save();
    g.translate(lf.x, lf.y);
    g.rotate(lf.rot);
    g.scale(lf.sc, lf.sc);
    g.beginPath();
    g.moveTo(0, 22);
    g.quadraticCurveTo(-13, 0, 0, -24);
    g.quadraticCurveTo(13, 0, 0, 22);
    g.closePath();
    g.fillStyle = '#3c6b5a';
    g.fill();
    g.strokeStyle = 'rgba(255,250,235,0.45)';
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(0, 20);
    g.lineTo(0, -14);
    g.stroke();
    g.restore();
  }
  g.restore();
  g.restore();

  // Default dark walnut bottom apron (y=562..780) so omitting drawPapercutDesk never leaves
  // pale cream wall under captions; drawPapercutDesk cleanly paints over this when called.
  g.fillStyle = '#b48659';
  g.fillRect(-160, 558, 1600, 14);
  g.fillStyle = '#f7e5c5';
  g.fillRect(-160, 558, 1600, 2);
  const apronGrad = g.createLinearGradient(0, 572, 0, 740);
  apronGrad.addColorStop(0, '#63432b');
  apronGrad.addColorStop(1, '#4c321e');
  g.fillStyle = apronGrad;
  g.fillRect(-160, 572, 1600, 220);

  const vig = g.createRadialGradient(640, 340, 290, 640, 360, 820);
  vig.addColorStop(0, 'rgba(72,54,32,0)');
  vig.addColorStop(1, 'rgba(72,54,32,0.10)');
  g.fillStyle = vig;
  g.fillRect(-240, -180, 1760, 1080);
  g.restore();
  });
  c.stage.tracking = prev;
}

export function drawPapercutDesk(c: ShotContext, topY: number) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.save();
  g.shadowColor = 'rgba(40,26,14,0.22)';
  g.shadowBlur = 12;
  g.shadowOffsetY = -3;
  const topGrad = g.createLinearGradient(0, topY, 0, topY + 28);
  topGrad.addColorStop(0, '#d4a575');
  topGrad.addColorStop(1, '#be8e5d');
  g.fillStyle = topGrad;
  g.fillRect(-120, topY, 1520, 28);
  g.restore();

  g.save();
  g.fillStyle = 'rgba(116,74,38,0.09)';
  g.fillRect(60, topY + 7, 390, 3);
  g.fillRect(540, topY + 14, 510, 3);
  g.fillRect(920, topY + 6, 290, 2.5);
  g.fillStyle = '#f8e7c7';
  g.fillRect(-120, topY, 1520, 2.5);
  g.restore();

  g.save();
  g.shadowColor = 'rgba(28,16,8,0.26)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 2;
  g.fillStyle = '#966a44';
  g.fillRect(-120, topY + 28, 1520, 18);
  g.restore();
  g.fillStyle = 'rgba(248,229,195,0.24)';
  g.fillRect(-120, topY + 28, 1520, 1.5);

  const panelGrad = g.createLinearGradient(0, topY + 46, 0, 765);
  panelGrad.addColorStop(0, '#67462d');
  panelGrad.addColorStop(1, '#523621');
  g.fillStyle = panelGrad;
  g.fillRect(-120, topY + 46, 1520, 765 - (topY + 46));
  g.fillStyle = 'rgba(24,14,7,0.34)';
  g.fillRect(-120, topY + 46, 1520, 4);
  g.fillStyle = 'rgba(150,104,68,0.28)';
  g.fillRect(42, topY + 64, 1196, 2);
  fillPaperGrain(g, -60, topY + 48, 1400, 200, 309, 280, 0.045);
  g.restore();
  c.stage.tracking = prev;
}

/**
 * S05 full-body eye-level clinic diorama room (G15: procedural warm wall + dado +
 * papercut sunlit window + dark-transition oak floor at floorY=562 for crisp captions).
 */
export function drawPapercutClinicFullRoom(c: ShotContext, floorY: number = 562) {
  floorY = typeof floorY === "number" && Number.isFinite(floorY) ? floorY : 562;
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();

  // Warm cream upper wall
  const wallGrad = g.createLinearGradient(0, -40, 1280, floorY);
  wallGrad.addColorStop(0, '#f7f1e3');
  wallGrad.addColorStop(0.55, '#f0e5cf');
  wallGrad.addColorStop(1, '#e6d8be');
  g.fillStyle = wallGrad;
  g.fillRect(-100, -60, 1480, floorY + 80);
  fillPaperGrain(g, -60, -40, 1400, floorY, 501, 380, 0.055);

  // Soft sage wainscoting
  const wainscotTop = 344;
  g.save();
  g.shadowColor = 'rgba(44,34,22,0.10)';
  g.shadowBlur = 7;
  g.shadowOffsetY = -2;
  g.fillStyle = '#d7e3db';
  g.fillRect(-100, wainscotTop, 1480, floorY - wainscotTop);
  g.restore();
  g.strokeStyle = 'rgba(88,114,98,0.12)';
  g.lineWidth = 1.5;
  for (let wx = -40; wx <= 1320; wx += 74) {
    g.beginPath();
    g.moveTo(wx, wainscotTop + 8);
    g.lineTo(wx, floorY - 14);
    g.stroke();
  }
  fillPaperGrain(g, -60, wainscotTop, 1400, floorY - wainscotTop, 511, 200, 0.045);

  // Cream dado rail + baseboard
  g.save();
  g.shadowColor = 'rgba(42,32,20,0.18)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 2;
  g.fillStyle = '#fbf6eb';
  g.fillRect(-100, wainscotTop - 12, 1480, 14);
  g.fillStyle = '#eee4cf';
  g.fillRect(-100, floorY - 18, 1480, 18);
  g.restore();

  // Sunlit papercut window on left wall (well behind 示例主讲, never near head or heading)
  g.save();
  g.translate(154, 210);
  g.shadowColor = 'rgba(42,32,20,0.18)';
  g.shadowBlur = 10;
  g.shadowOffsetX = 2;
  g.shadowOffsetY = 4;
  roundRectPath(g, -82, -88, 164, 176, 12);
  g.fillStyle = '#d4bd97';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#f6ecd8';
  g.lineWidth = 2;
  g.stroke();
  roundRectPath(g, -70, -76, 140, 152, 7);
  g.fillStyle = '#dcece8';
  g.fill();
  g.save();
  g.clip();
  // Cut-paper sun + soft rolling hills
  g.beginPath();
  g.arc(32, -32, 20, 0, Math.PI * 2);
  g.fillStyle = '#f0cb78';
  g.fill();
  g.beginPath();
  g.moveTo(-76, 30);
  g.quadraticCurveTo(-10, -4, 76, 26);
  g.lineTo(76, 82);
  g.lineTo(-76, 82);
  g.closePath();
  g.fillStyle = '#9bbba9';
  g.fill();
  g.beginPath();
  g.moveTo(-76, 48);
  g.quadraticCurveTo(16, 22, 76, 46);
  g.lineTo(76, 82);
  g.lineTo(-76, 82);
  g.closePath();
  g.fillStyle = '#739b87';
  g.fill();
  g.restore();
  // Window mullions
  g.fillStyle = '#f6efe0';
  g.fillRect(-4, -76, 8, 152);
  g.fillRect(-70, -3, 140, 7);
  // Sill shelf + tiny cut-paper plant
  g.shadowColor = 'rgba(42,32,20,0.20)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 3;
  roundRectPath(g, -92, 82, 184, 14, 4);
  g.fillStyle = '#f8f0df';
  g.fill();
  g.shadowColor = 'transparent';
  // Mini terracotta pot + 2 leaves
  g.fillStyle = '#c86f4d';
  g.beginPath();
  g.moveTo(-54, 82);
  g.lineTo(-34, 82);
  g.lineTo(-38, 64);
  g.lineTo(-50, 64);
  g.closePath();
  g.fill();
  g.fillStyle = '#477a66';
  g.beginPath();
  g.ellipse(-49, 55, 6, 12, -0.35, 0, Math.PI * 2);
  g.ellipse(-39, 55, 6, 12, 0.35, 0, Math.PI * 2);
  g.fill();
  g.restore();

  // Layered cardstock floor from floorY=562 down to 740, darkening smoothly below y=585
  // for crisp white 38px captions (G10)
  const floorGrad = g.createLinearGradient(0, floorY, 0, 725);
  floorGrad.addColorStop(0, '#c39769');
  floorGrad.addColorStop(0.16, '#8c633f');
  floorGrad.addColorStop(0.32, '#5a3c25');
  floorGrad.addColorStop(1, '#462e1c');
  g.fillStyle = floorGrad;
  g.fillRect(-120, floorY, 1520, 780 - floorY);
  // Crisp highlight along wall-floor edge
  g.fillStyle = '#ead7b5';
  g.fillRect(-120, floorY, 1520, 2.5);
  // Subtle wood plank seams
  g.strokeStyle = 'rgba(34,20,10,0.24)';
  g.lineWidth = 1.6;
  for (const py of [floorY + 26, floorY + 62]) {
    g.beginPath();
    g.moveTo(-100, py);
    g.lineTo(1380, py);
    g.stroke();
  }
  fillPaperGrain(g, -60, floorY + 4, 1400, 160, 521, 220, 0.04);

  const vig = g.createRadialGradient(640, 320, 310, 640, 340, 840);
  vig.addColorStop(0, 'rgba(56,42,24,0)');
  vig.addColorStop(1, 'rgba(56,42,24,0.11)');
  g.fillStyle = vig;
  g.fillRect(-100, -60, 1480, 820);

  g.restore();
  c.stage.tracking = prev;
}

/**
 * Procedural standing papercut consultation table grounded cleanly on floorY=562 for S05.
 */
export function drawPapercutStandingDesk(
  c: ShotContext,
  cx: number,
  topY: number,
  w: number,
  floorY = 562,
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const hw = w / 2;
  const x0 = cx - hw;
  const legW = 24;
  const legInset = 44;

  g.save();
  // Floor contact shadows under legs
  g.fillStyle = 'rgba(30,20,10,0.34)';
  g.beginPath();
  g.ellipse(x0 + legInset + legW / 2, floorY + 2, 26, 7, 0, 0, Math.PI * 2);
  g.ellipse(cx + hw - legInset - legW / 2, floorY + 2, 26, 7, 0, 0, Math.PI * 2);
  g.fill();

  // Rear inner legs
  g.fillStyle = '#755033';
  roundRectPath(g, x0 + legInset + 22, topY + 22, 16, floorY - (topY + 24), 4);
  g.fill();
  roundRectPath(g, cx + hw - legInset - 38, topY + 22, 16, floorY - (topY + 24), 4);
  g.fill();

  // Front cardstock legs
  g.shadowColor = 'rgba(32,20,10,0.24)';
  g.shadowBlur = 7;
  g.shadowOffsetX = 2;
  g.shadowOffsetY = 3;
  g.fillStyle = '#9c6f47';
  roundRectPath(g, x0 + legInset, topY + 18, legW, floorY - (topY + 18), 5);
  g.fill();
  roundRectPath(g, cx + hw - legInset - legW, topY + 18, legW, floorY - (topY + 18), 5);
  g.fill();
  g.shadowColor = 'transparent';

  // Apron beam
  g.fillStyle = '#8e623d';
  roundRectPath(g, x0 + 22, topY + 18, w - 44, 24, 5);
  g.fill();

  // Main wooden cardstock tabletop
  g.shadowColor = 'rgba(32,20,10,0.25)';
  g.shadowBlur = 10;
  g.shadowOffsetY = 5;
  const topGrad = g.createLinearGradient(0, topY, 0, topY + 22);
  topGrad.addColorStop(0, '#d7a879');
  topGrad.addColorStop(1, '#bc8b5a');
  roundRectPath(g, x0, topY, w, 22, 7);
  g.fillStyle = topGrad;
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#f6e4c1';
  g.lineWidth = 2;
  g.stroke();
  g.restore();

  c.stage.tracking = prev;
  c.stage.bounds({ x: x0, y: topY, w, h: floorY - topY, name: '立体剪纸问诊桌' });
}

export function drawSimpleLine(
  c: ShotContext,
  pts: number[][],
  color: string,
  w: number,
  p: number,
) {
  stroke(c, pts, color, w, phase(p, 0, 1));
}

/**
 * Procedural multi-layer cardstock controller inhaler (warm coral-terracotta + cream)
 * + folded tabletop plan sheet for S05, giving tangible "controller vs reliever" contrast.
 */
export function drawPapercutCoralInhaler(
  c: ShotContext,
  x: number,
  deskTopY: number,
  scale = 1,
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  // Solid tabletop contact shadow directly under base
  g.save();
  g.fillStyle = 'rgba(34,20,10,0.36)';
  g.beginPath();
  g.ellipse(x + 2 * scale, deskTopY - 1, 34 * scale, 7 * scale, 0, 0, Math.PI * 2);
  g.fill();

  g.translate(x, deskTopY);
  g.scale(scale, scale);

  // Canister top (champagne-gold & warm grey metallic cap cardstock)
  g.save();
  g.shadowColor = 'rgba(32,20,10,0.20)';
  g.shadowBlur = 4;
  g.shadowOffsetX = 1;
  g.shadowOffsetY = 2;
  roundRectPath(g, -4, -90, 22, 24, 5);
  g.fillStyle = '#e7c47a';
  g.fill();
  g.fillStyle = '#f3ebd8';
  g.fillRect(-4, -90, 22, 6);
  g.restore();

  // Main upright L-shaped coral-brick cardstock body
  g.save();
  g.shadowColor = 'rgba(32,20,10,0.24)';
  g.shadowBlur = 6;
  g.shadowOffsetX = 1.5;
  g.shadowOffsetY = 3;
  g.beginPath();
  g.moveTo(-8, -68);
  g.lineTo(22, -68);
  g.quadraticCurveTo(28, -68, 28, -60);
  g.lineTo(28, -6);
  g.quadraticCurveTo(28, 0, 20, 0);
  g.lineTo(-28, 0);
  g.quadraticCurveTo(-34, 0, -34, -6);
  g.lineTo(-34, -22);
  g.quadraticCurveTo(-34, -28, -26, -28);
  g.lineTo(-10, -28);
  g.lineTo(-10, -62);
  g.quadraticCurveTo(-10, -68, -8, -68);
  g.closePath();
  g.fillStyle = '#c8513c';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#f9eee2';
  g.lineWidth = 1.6;
  g.stroke();

  // Lighter coral-peach front highlight cardstock strip
  roundRectPath(g, -5, -62, 16, 48, 4);
  g.fillStyle = '#de6d56';
  g.fill();

  // Cream white mouthpiece cuff on left
  roundRectPath(g, -35, -26, 15, 22, 4);
  g.fillStyle = '#f5eee0';
  g.fill();
  g.strokeStyle = '#dfd1b6';
  g.lineWidth = 1.2;
  g.stroke();
  g.restore();

  g.restore();
  c.stage.tracking = prev;
  c.stage.bounds({
    x: x - 35 * scale,
    y: deskTopY - 90 * scale,
    w: 64 * scale,
    h: 90 * scale,
    name: '珊瑚红控制型吸入器',
  });
}

/**
 * Perspective-flattened folded plan sheet resting cleanly on the tabletop surface.
 */
export function drawDeskPlanSheet(c: ShotContext, x: number, deskTopY: number) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(x, deskTopY - 6);
  g.scale(1, 0.44);
  g.rotate(-0.08);
  g.shadowColor = 'rgba(34,20,10,0.34)';
  g.shadowBlur = 8;
  g.shadowOffsetX = 2;
  g.shadowOffsetY = 6;
  roundRectPath(g, -74, -36, 148, 72, 6);
  g.fillStyle = '#f8f2e2';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#d3c2a4';
  g.lineWidth = 2.4;
  g.stroke();
  g.fillStyle = 'rgba(130,112,84,0.16)';
  g.fillRect(-1, -34, 2, 68);
  roundRectPath(g, -58, -18, 44, 10, 3);
  g.fillStyle = '#1c6356';
  g.fill();
  roundRectPath(g, -58, 4, 44, 10, 3);
  g.fillStyle = '#c8513c';
  g.fill();
  g.fillStyle = '#b4a58a';
  g.fillRect(14, -18, 44, 6);
  g.fillRect(14, -4, 38, 6);
  g.fillRect(14, 10, 42, 6);
  g.restore();

  c.stage.tracking = prev;
}

/** Deep-red circular warning badge (`!`) obeying G02/G03. */
export function drawWarnBadge(c: ShotContext, x: number, y: number, r = 16) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.shadowColor = 'rgba(72,20,12,0.24)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 2;
  g.beginPath();
  g.arc(x, y, r, 0, Math.PI * 2);
  g.fillStyle = '#a93624';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#fdf4ee';
  g.lineWidth = 2;
  g.stroke();
  g.strokeStyle = '#fffcf7';
  g.lineWidth = 3.4;
  g.lineCap = 'round';
  g.beginPath();
  g.moveTo(x, y - r * 0.48);
  g.lineTo(x, y + r * 0.14);
  g.stroke();
  g.fillStyle = '#fffcf7';
  g.beginPath();
  g.arc(x, y + r * 0.45, 2.2, 0, Math.PI * 2);
  g.fill();
  g.restore();
  c.stage.tracking = prev;
}

/** Deep-red circular cross badge (`×`) for bad-practice counterexamples only (G02). */
export function drawCrossBadge(c: ShotContext, x: number, y: number, r = 16) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.shadowColor = 'rgba(72,20,12,0.24)';
  g.shadowBlur = 5;
  g.shadowOffsetY = 2;
  g.beginPath();
  g.arc(x, y, r, 0, Math.PI * 2);
  g.fillStyle = '#a93624';
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#fdf4ee';
  g.lineWidth = 2;
  g.stroke();
  const d = r * 0.38;
  g.strokeStyle = '#fffcf7';
  g.lineWidth = 3.2;
  g.lineCap = 'round';
  g.beginPath();
  g.moveTo(x - d, y - d);
  g.lineTo(x + d, y + d);
  g.moveTo(x + d, y - d);
  g.lineTo(x - d, y + d);
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
}

/** Contrasting circular paper coaster pad under props/diagrams. */
export function drawMintPad(c: ShotContext, x: number, y: number, r: number, fill = '#dcece2') {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.shadowColor = 'rgba(36,28,18,0.18)';
  g.shadowBlur = 9;
  g.shadowOffsetY = 3;
  g.beginPath();
  g.arc(x, y, r, 0, Math.PI * 2);
  g.fillStyle = fill;
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = '#386258';
  g.lineWidth = 2.2;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
}

/** Subtle cardstock strip container inside a card (tracking=false). */
export function drawSoftBanner(
  c: ShotContext,
  x: number,
  y: number,
  w: number,
  h: number,
  fill: string,
  border: string,
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  roundRectPath(g, x - w / 2, y - h / 2, w, h, 12);
  g.fillStyle = fill;
  g.fill();
  g.strokeStyle = border;
  g.lineWidth = 2;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
}

/** Hand-cut cardstock display pedestal standee with easel base breaking flat box grids (G05). */
export function drawEaselStandee(
  c: ShotContext,
  w: number,
  h: number,
  name: string,
  opts: { baseColor: string; cardColor: string; borderColor: string; tilt?: number; seed?: number },
) {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const hw = w / 2;
  const hh = h / 2;
  g.save();
  if (opts.tilt) g.rotate(opts.tilt);
  g.shadowColor = 'rgba(28,20,10,0.28)';
  g.shadowBlur = 10;
  g.shadowOffsetY = 5;
  roundRectPath(g, -hw + 22, hh - 10, w - 44, 24, 8);
  g.fillStyle = opts.baseColor;
  g.fill();
  roundRectPath(g, -hw - 6, -hh + 6, w + 12, h, 20);
  g.fillStyle = opts.baseColor;
  g.fill();
  g.shadowColor = 'rgba(32,24,14,0.24)';
  g.shadowBlur = 14;
  g.shadowOffsetX = 2;
  g.shadowOffsetY = 6;
  roundRectPath(g, -hw, -hh, w, h, 20);
  g.fillStyle = opts.cardColor;
  g.fill();
  g.shadowColor = 'transparent';
  g.strokeStyle = opts.borderColor;
  g.lineWidth = 2.6;
  g.stroke();
  fillPaperGrain(g, -hw + 10, -hh + 10, w - 20, h - 20, opts.seed ?? 317, 130, 0.055);
  g.restore();
  c.stage.tracking = prev;
  c.stage.bounds({ x: -hw, y: -hh, w, h, name });
}

/** Grounded A-frame tabletop tent standee with trapezoidal pedestal + rear folded easel prop (G15). */
export function drawAFrameStandee(
  c: ShotContext,
  label: string,
  opts: { fill?: string; border?: string; textColor?: string; baseColor?: string; name?: string } = {},
) {
  const tg = c.stage.g;
  const tPrev = c.stage.tracking;
  c.stage.tracking = false;
  tg.save();
  tg.fillStyle = 'rgba(30,16,8,0.38)';
  tg.beginPath();
  tg.ellipse(8, 43, 118, 8.5, 0, 0, Math.PI * 2);
  tg.fill();
  tg.fillStyle = opts.baseColor ?? '#a8422f';
  tg.beginPath();
  tg.moveTo(118, -22);
  tg.lineTo(138, 40);
  tg.lineTo(104, 40);
  tg.closePath();
  tg.fill();
  tg.strokeStyle = '#7c2d1e';
  tg.lineWidth = 1.8;
  tg.stroke();
  tg.beginPath();
  tg.moveTo(-108, 24);
  tg.lineTo(108, 24);
  tg.lineTo(122, 41);
  tg.lineTo(-122, 41);
  tg.closePath();
  tg.fillStyle = opts.baseColor ?? '#8f3b2a';
  tg.fill();
  tg.fillStyle = '#d97c66';
  tg.fillRect(-108, 24, 216, 2.5);
  tg.fillStyle = '#582014';
  tg.fillRect(-122, 39.5, 244, 2);
  tg.restore();
  c.stage.tracking = tPrev;
  drawPaperTag(c, 0, 0, 252, 52, label, {
    fill: opts.fill ?? '#fdf3f0',
    border: opts.border ?? '#a93624',
    textColor: opts.textColor ?? '#9b2b1a',
    size: 26,
    name: opts.name ?? label,
  });
}

export const PAPERCUT_FONT_STACK =
  '"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';

/**
 * Measure and auto-shrink single-line Canvas typography so clinical threshold strings
 * and full grammatical shot headings never overflow card bounds or get chopped mid-word.
 */
export function fitCanvasFontSize(
  g: Pick<CanvasRenderingContext2D, 'save' | 'restore' | 'font' | 'measureText'>,
  label: string,
  startSize: number,
  maxWidth: number,
  opts: { minSize?: number; weight?: number; fontStack?: string } = {},
): { size: number; width: number; fits: boolean } {
  const minSize = opts.minSize ?? 18;
  const weight = opts.weight ?? 760;
  const stack = opts.fontStack ?? PAPERCUT_FONT_STACK;
  const measure = (sz: number) => {
    g.save();
    g.font = `${weight} ${sz}px ${stack}`;
    const width = g.measureText(label).width;
    g.restore();
    return width;
  };
  let sz = startSize;
  let w = measure(sz);
  if (w > maxWidth && w > 0) {
    sz = Math.max(minSize, Math.floor((sz * maxWidth) / w));
    w = measure(sz);
    while (w > maxWidth && sz > minSize) {
      sz -= 1;
      w = measure(sz);
    }
  }
  return { size: sz, width: w, fits: w <= maxWidth + 0.5 };
}

export function splitBalancedCardLines(
  g: Pick<CanvasRenderingContext2D, 'save' | 'restore' | 'font' | 'measureText'>,
  label: string,
  availWidth: number,
  startSize: number,
  minSingleSize: number,
  weight: number,
): { lines: string[]; size: number; maxLineWidth: number } {
  const single = fitCanvasFontSize(g, label, startSize, availWidth, {
    minSize: minSingleSize,
    weight,
  });
  if (single.fits) {
    return { lines: [label], size: single.size, maxLineWidth: single.width };
  }

  const chars = Array.from(label.trim());
  const mid = chars.length / 2;
  const breakAfterRe = /^[ ·—\-/:：，、；,;)]$/;
  const hangingEnd = new Set(['的', '了', '和', '与', '或', '在', '把', '让', '是', '不', '更', '(']);
  const hangingStart = new Set(['的', '了', '着', '过', '。', '，', '、', '：', '；', '！', '？', '.', ',', ':', ';', ')', '”']);

  let bestIdx = -1;
  let bestScore = -Infinity;
  for (let i = 2; i < chars.length - 2; i++) {
    const prev = chars[i - 1];
    const next = chars[i];
    const isAsciiMidWord = /[A-Za-z0-9']/.test(prev) && /[A-Za-z0-9']/.test(next);
    if (isAsciiMidWord) continue;
    if (hangingStart.has(next)) continue;
    let score = -Math.abs(i - mid) * 3;
    if (prev === ' ') score += 45;
    else if (breakAfterRe.test(prev)) score += 38;
    if (hangingEnd.has(prev)) score -= 40;
    if (score > bestScore) {
      bestScore = score;
      bestIdx = i;
    }
  }
  if (bestIdx < 0) bestIdx = Math.max(1, Math.floor(mid));
  const line1 = chars.slice(0, bestIdx).join('').trim();
  const line2 = chars.slice(bestIdx).join('').trim();
  if (!line1 || !line2) {
    const shrunk = fitCanvasFontSize(g, label, minSingleSize, availWidth, { minSize: 10, weight });
    return { lines: [label], size: shrunk.size, maxLineWidth: shrunk.width };
  }

  const twoLineStart = Math.min(startSize, 19);
  const f1 = fitCanvasFontSize(g, line1, twoLineStart, availWidth, { minSize: 10.5, weight });
  const f2 = fitCanvasFontSize(g, line2, twoLineStart, availWidth, { minSize: 10.5, weight });
  const finalSize = Math.min(f1.size, f2.size);
  const m1 = fitCanvasFontSize(g, line1, finalSize, availWidth, { minSize: finalSize, weight });
  const m2 = fitCanvasFontSize(g, line2, finalSize, availWidth, { minSize: finalSize, weight });
  return {
    lines: [line1, line2],
    size: finalSize,
    maxLineWidth: Math.max(m1.width, m2.width),
  };
}

function _splitBalancedCardLines(
  g: Pick<CanvasRenderingContext2D, 'save' | 'restore' | 'font' | 'measureText'>,
  label: string,
  availWidth: number,
  startSize: number,
  minSingleSize: number,
  weight: number,
): { lines: string[]; size: number; maxLineWidth: number } {
  return splitBalancedCardLines(g, label, availWidth, startSize, minSingleSize, weight);
}

/**
 * Top stage heading pinned to screen coordinates at y=48, x=672 (maxWidth=852 -> x=246..1098),
 * guaranteed clear of both top-left brandMark (x <= 226) and stage props/mats (y >= 106).
 */
export function drawFittedStageHeading(
  c: ShotContext,
  headingText: string,
  opts: {
    dark?: boolean;
    x?: number;
    y?: number;
    maxWidth?: number;
    minSize?: number;
    lightColor?: string;
    darkColor?: string;
    owner?: string;
  } = {},
): { size: number; width: number; fits: boolean } {
  const baseSz =
    headingText.length > 44
      ? 26
      : headingText.length > 30
        ? 29
        : headingText.length > 20
          ? 31
          : 34;
  const fitted = fitCanvasFontSize(c.stage.g, headingText, baseSz, opts.maxWidth ?? 852, {
    minSize: opts.minSize ?? 17.5,
    weight: 800,
  });
  if (!c.clean) {
    const fg = opts.dark ? (opts.lightColor ?? '#fff3d8') : (opts.darkColor ?? '#163f3a');
    withScreenSpace(c, () => {
      c.stage.text(headingText, opts.x ?? 672, opts.y ?? 48, fitted.size, fg, {
        weight: 800,
        placement: 'screen',
        owner: opts.owner ?? 'heading',
      });
    });
  }
  return fitted;
}

/**
 * Screen-pinned subtitle-safe stage note (y <= 520) with automatic warm-cream contrast (#fff3d8)
 * when rendered over dark mats (G10).
 */
export function drawFittedStageNote(
  c: ShotContext,
  noteText: string,
  x: number,
  y: number,
  opts: {
    size?: number;
    color?: string;
    darkMat?: boolean;
    maxWidth?: number;
    minSize?: number;
    maxY?: number;
    weight?: number;
    owner?: string;
  } = {},
): { size: number; width: number; safeY: number; color: string } {
  const safeY = Math.min(y, opts.maxY ?? 520);
  const weight = opts.weight ?? 760;
  const resolvedColor = opts.color ?? (opts.darkMat ? '#fff3d8' : '#163f3a');
  const fitted = fitCanvasFontSize(c.stage.g, noteText, opts.size ?? 33, opts.maxWidth ?? 1080, {
    minSize: opts.minSize ?? 18,
    weight,
  });
  if (!c.clean) {
    withScreenSpace(c, () => {
      c.stage.text(noteText, x, safeY, fitted.size, resolvedColor, {
        weight,
        placement: 'screen',
        owner: opts.owner ?? noteText,
      });
    });
  }
  return { size: fitted.size, width: fitted.width, safeY, color: resolvedColor };
}

/**
 * Column-aware, measureText-fitted cardstock pill tag that never overflows its paper sheet
 * or collides with left cutouts / right-side presenter rig (G12).
 */
export function drawFittedPillTag(
  c: ShotContext,
  label: string,
  x: number,
  y: number,
  w: number,
  opts: {
    fill?: string;
    fg?: string;
    at?: number;
    padX?: number;
    minSize?: number;
    height?: number;
    maxWidth?: number;
  } = {},
): { width: number; safeX: number; safeY: number; fontSize: number; lines?: string[] } | null {
  const at = opts.at ?? 0;
  if (at > 0 && c.t < at) return null;
  const defaultMaxW = x >= 970 ? 396 : x > 700 ? 576 : x < 560 ? 670 : 840;
  const maxCardW = opts.maxWidth ?? defaultMaxW;
  const padX = opts.padX ?? 48;
  const minSingle = opts.minSize ?? 17;
  const baseSz = label.length > 22 ? 23 : label.length > 16 ? 25 : label.length > 13 ? 28 : 30;
  const probe = fitCanvasFontSize(c.stage.g, label, baseSz, maxCardW - padX, {
    minSize: minSingle,
    weight: 760,
  });
  const autoW = probe.fits
    ? Math.min(maxCardW, Math.max(w, Math.ceil(probe.width + padX)))
    : maxCardW;
  const availTextW = Math.max(120, autoW - padX);
  const layout = _splitBalancedCardLines(c.stage.g, label, availTextW, baseSz, minSingle, 760);
  const cardH = layout.lines.length > 1 ? Math.max(opts.height ?? 62, 78) : (opts.height ?? 62);
  const edgeMargin = 82;
  const safeX = Math.min(Math.max(x, autoW / 2 + edgeMargin), 1280 - autoW / 2 - edgeMargin);
  const safeY = Math.min(y, 494);
  const p = at > 0 ? springEase(Math.min(1, (c.t - at) * 2.2), 110, 18) : 1;
  _contactShadow(c.stage.g, safeX, safeY + cardH * 0.53, autoW * 0.42, 8, 0.24);
  c.stage.paper({
    x: safeX,
    y: safeY,
    w: autoW * (0.94 + 0.06 * p),
    h: cardH,
    rotation: 0,
    color: opts.fill ?? '#f7ebd2',
    lift: 4,
    seed: Math.round(safeX + safeY),
  });
  if (!c.clean) {
    if (layout.lines.length === 1) {
      c.stage.text(layout.lines[0], safeX, safeY + 2, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
    } else {
      const gap = Math.round(layout.size * 0.68);
      c.stage.text(layout.lines[0], safeX, safeY - gap + 1, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
      c.stage.text(layout.lines[1], safeX, safeY + gap + 2, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
    }
  }
  return { width: autoW, safeX, safeY, fontSize: layout.size, lines: layout.lines };
}

/**
 * Column-aware, measureText-fitted checklist card with circular badge and spring settle (G12).
 */
export function drawFittedChecklistCard(
  c: ShotContext,
  badge: string,
  label: string,
  x: number,
  y: number,
  w: number,
  opts: {
    accent?: string;
    fill?: string;
    fg?: string;
    at?: number;
    badgeReserve?: number;
    minSize?: number;
    maxWidth?: number;
  } = {},
): { width: number; x: number; y: number; fontSize: number; lines?: string[] } | null {
  const at = opts.at ?? 0;
  if (at > 0 && c.t < at) return null;
  const maxCardW = opts.maxWidth ?? (x > 700 ? 560 : 760);
  const badgeReserve = opts.badgeReserve ?? 90;
  const minSingle = opts.minSize ?? 17;
  const baseSz = label.length > 22 ? 22 : label.length > 16 ? 24 : label.length > 14 ? 26 : 28;
  const probe = fitCanvasFontSize(c.stage.g, label, baseSz, maxCardW - badgeReserve, {
    minSize: minSingle,
    weight: 760,
  });
  const autoW = probe.fits
    ? Math.min(maxCardW, Math.max(w, Math.ceil(probe.width + badgeReserve)))
    : maxCardW;
  const availTextW = Math.max(140, autoW - badgeReserve);
  const layout = _splitBalancedCardLines(c.stage.g, label, availTextW, baseSz, minSingle, 760);
  const cardH = layout.lines.length > 1 ? 80 : 66;
  const edgeMargin = 82;
  const safeX = Math.min(Math.max(x, autoW / 2 + edgeMargin), 1280 - autoW / 2 - edgeMargin);
  const safeY = Math.min(y, 492);
  const settled = landPose(
    c.t,
    at,
    { x: safeX - 20, y: safeY - 14 },
    { x: safeX, y: safeY },
    { lift: 6, preset: SPRING.snappy },
  );
  const breath = shotBreath(c.t, c.beat, autoW, { ampY: 1.4, ampRot: 0.002 });
  const cy = Math.min(settled.y + breath.dy, 494);
  _contactShadow(c.stage.g, settled.x, cy + cardH * 0.53, autoW * 0.44, 9, 0.27);
  c.stage.paper({
    x: settled.x,
    y: cy,
    w: autoW,
    h: cardH,
    rotation: breath.rotation,
    color: opts.fill ?? '#f8ebd3',
    lift: 4,
    seed: Math.round(settled.x + cy),
  });
  const badgeX = settled.x - autoW / 2 + 34;
  circle(c, badgeX, cy, 19, opts.accent ?? '#82b3a5', '#fff5de');
  if (!c.clean) {
    const badgeFontSz = badge.length >= 3 ? 13 : badge.length === 2 ? 15.5 : 19.5;
    c.stage.text(badge, badgeX, cy + 1.5, badgeFontSz, '#fff7e2', {
      weight: 800,
      owner: badge + label,
    });
    const textCenterX = settled.x + 23;
    if (layout.lines.length === 1) {
      c.stage.text(layout.lines[0], textCenterX, cy + 2, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
    } else {
      const gap = Math.round(layout.size * 0.68);
      c.stage.text(layout.lines[0], textCenterX, cy - gap + 1, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
      c.stage.text(layout.lines[1], textCenterX, cy + gap + 2, layout.size, opts.fg ?? '#163f3a', {
        weight: 760,
        owner: label,
      });
    }
  }
  return { width: autoW, x: settled.x, y: cy, fontSize: layout.size, lines: layout.lines };
}

type BlendLayer = { canvas: CanvasImageSource; ctx: CanvasRenderingContext2D };
const _revealSurfaces = new Map<string, BlendLayer>();

function _getRevealBlendSurface(
  w: number,
  h: number,
  factory?: (w: number, h: number) => BlendLayer,
): BlendLayer {
  if (factory) return factory(w, h);
  const key = `${w}:${h}`;
  let entry = _revealSurfaces.get(key);
  if (!entry) {
    if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      entry = { canvas, ctx: canvas.getContext('2d')! };
    } else if (typeof OffscreenCanvas !== 'undefined') {
      const canvas = new OffscreenCanvas(w, h);
      entry = {
        canvas: canvas as unknown as CanvasImageSource,
        ctx: canvas.getContext('2d') as unknown as CanvasRenderingContext2D,
      };
    } else {
      throw Error('缺少可用 2D 混合画布上下文');
    }
    _revealSurfaces.set(key, entry);
  }
  return entry;
}

/**
 * Aspect-ratio-matched 1:1 paired-pathology cross-dissolve supporting lossless WebP cutouts
 * of differing pixel dimensions (e.g. 768x768 normal vs 860x860 pathology, G23).
 * When `onMismatch: 'side_by_side'` (or `drawAdaptiveRevealOrCompare`) is used on pairs whose
 * aspect ratios genuinely differ (e.g. square anatomy cutout vs wide otoscopic view), falls back
 * cleanly to a balanced, aspect-preserving side-by-side comparison registering bounds for both.
 */
export type AspectRevealOptions = {
  sec?: number;
  maxH?: number;
  maxBottom?: number;
  maxAspectDiff?: number;
  onMismatch?: 'throw' | 'side_by_side';
  sideGap?: number;
  createSurface?: (w: number, h: number) => BlendLayer;
};

export type AspectRevealResult = {
  mode: 'reveal' | 'side_by_side';
  targetW: number;
  targetH: number;
  effW: number;
  h: number;
  q: number;
};

export function drawAspectMatchedReveal(
  c: ShotContext,
  a: string,
  b: string,
  x: number,
  y: number,
  w: number,
  at: number,
  opts: AspectRevealOptions = {},
): AspectRevealResult {
  const sec = opts.sec ?? 1.1;
  const p = phase(c.t, at, at + sec);
  const q = p * p * (3 - 2 * p);
  const s = c.stage;
  const im = s.images[a];
  const other = s.images[b];
  if (!im || !other) throw Error(`叠化素材缺失: ${a} vs ${b}`);
  const ratioA = im.width / im.height;
  const ratioB = other.width / other.height;
  if (Math.abs(ratioA - ratioB) > (opts.maxAspectDiff ?? 0.05)) {
    if ((opts.onMismatch ?? 'throw') !== 'side_by_side') {
      throw Error(`叠化外框宽高比不一致: ${a} vs ${b}`);
    }
    const slotW = Math.max(140, Math.min(w * 0.78, 250));
    const slotMaxH = Math.min(opts.maxH ?? 324, 248);
    const scaleA = Math.min(slotW / im.width, slotMaxH / im.height);
    const scaleB = Math.min(slotW / other.width, slotMaxH / other.height);
    const wA = im.width * scaleA;
    const hA = im.height * scaleA;
    const wB = other.width * scaleB;
    const hB = other.height * scaleB;
    const gap = opts.sideGap ?? 26;
    const totalW = wA + gap + wB;
    const maxPairH = Math.max(hA, hB);
    const safeCenterX = Math.min(Math.max(x, totalW / 2 + 36), 1280 - totalW / 2 - 36);
    const effY = Math.min(y, (opts.maxBottom ?? 454) - maxPairH / 2);
    const leftX = safeCenterX - totalW / 2 + wA / 2;
    const rightX = safeCenterX + totalW / 2 - wB / 2;
    const g = s.g;

    g.save();
    s.shadow(2);
    g.globalAlpha = 1;
    g.drawImage(im, leftX - wA / 2, effY - hA / 2, wA, hA);
    const qScale = 0.94 + 0.06 * q;
    g.globalAlpha = 0.35 + 0.65 * q;
    g.drawImage(
      other,
      rightX - (wB * qScale) / 2,
      effY - (hB * qScale) / 2,
      wB * qScale,
      hB * qScale,
    );
    g.restore();

    s.bounds({ x: leftX - wA / 2, y: effY - hA / 2, w: wA, h: hA, name: a });
    s.bounds({ x: rightX - wB / 2, y: effY - hB / 2, w: wB, h: hB, name: b });
    return {
      mode: 'side_by_side',
      targetW: Math.round(totalW),
      targetH: Math.round(maxPairH),
      effW: totalW,
      h: maxPairH,
      q,
    };
  }
  const targetW = Math.max(im.width, other.width);
  const targetH = Math.max(im.height, other.height);
  const maxH = opts.maxH ?? 324;
  const rawH = (w * targetH) / targetW;
  const effW = rawH > maxH ? (maxH * targetW) / targetH : w;
  const h = (effW * targetH) / targetW;
  const effY = Math.min(y, (opts.maxBottom ?? 454) - h / 2);
  const g = s.g;
  g.save();
  g.translate(x - effW / 2, effY - h / 2);
  const { canvas: layer, ctx: l } = _getRevealBlendSurface(targetW, targetH, opts.createSurface);
  l.clearRect(0, 0, targetW, targetH);
  l.globalCompositeOperation = 'source-over';
  l.globalAlpha = 1 - q;
  l.drawImage(im, 0, 0, targetW, targetH);
  l.globalCompositeOperation = 'lighter';
  l.globalAlpha = q;
  l.drawImage(other, 0, 0, targetW, targetH);
  s.shadow(2);
  g.drawImage(layer, 0, 0, effW, h);
  g.restore();
  s.bounds({ x: x - effW / 2, y: effY - h / 2, w: effW, h, name: q < 0.5 ? a : b });
  return { mode: 'reveal', targetW, targetH, effW, h, q };
}

/**
 * Adaptive paired-pathology stage primitive: cross-dissolves aspect-matched cutouts and
 * automatically switches to balanced side-by-side layout when asset aspect ratios differ.
 */
export function drawAdaptiveRevealOrCompare(
  c: ShotContext,
  a: string,
  b: string,
  x: number,
  y: number,
  w: number,
  at: number,
  opts: Omit<AspectRevealOptions, 'onMismatch'> = {},
): AspectRevealResult {
  return drawAspectMatchedReveal(c, a, b, x, y, w, at, {
    ...opts,
    onMismatch: 'side_by_side',
  });
}


export type EvidenceDossierItem = {
  idxLabel?: string;
  citation: string;
  detail?: string;
};

export type EvidenceDossierOptions = {
  cx: number;
  cy?: number;
  w?: number;
  h?: number;
  headerTitle?: string;
  sealLabel?: string;
  accentAsset?: string;
  items: EvidenceDossierItem[];
};

/**
 * 2.5D Tabletop Evidence Dossier Card (`片尾循证文献档案卡`) for professional clinical/guideline closing shots.
 * Lands with heavy cardstock spring physics, snaps an antique-brass clipboard clasp, reveals 1-3 numbered
 * reference strips with progressive brass underline rules, and stamps an embossed `循证核验` foil seal.
 */
export function drawEvidenceDossierCard(
  c: ShotContext,
  opts: EvidenceDossierOptions,
): { centerPt: { x: number; y: number }; sealPt: { x: number; y: number } } {
  const w = Math.min(820, Math.max(540, opts.w ?? 684));
  const h = Math.min(344, Math.max(268, opts.h ?? 316));
  const edgeMargin = 82;
  const safeCx = Math.min(Math.max(opts.cx, w / 2 + edgeMargin), 1280 - w / 2 - edgeMargin);
  const safeCy = Math.min(Math.max(opts.cy ?? 306, h / 2 + 114), 516 - h / 2);

  const settled = landPose(
    c.t,
    0.04,
    { x: safeCx, y: safeCy - 34 },
    { x: safeCx, y: safeCy },
    { lift: 9, preset: SPRING.heavy },
  );
  const breath = shotBreath(c.t, c.beat, w, { ampY: 1.6, ampRot: 0.0022 });
  const cx = settled.x;
  const cy = settled.y + breath.dy;
  const hw = w / 2;
  const hh = h / 2;

  _contactShadow(c.stage.g, cx + 4, cy + hh + 10, w * 0.46, 13, 0.34);

  const g = c.stage.g;
  const prevTrack = c.stage.tracking;

  g.save();
  g.translate(cx, cy);
  g.rotate(breath.rotation);

  drawStackedCard(c, w, h, "片尾循证文献档案卡", {
    backColor: "#1a5046",
    midColor: "#dfc48e",
    faceColor: "#fbf6e9",
    borderColor: "#c8b186",
    radius: 18,
    seed: 617,
    tape: false,
  });

  c.stage.tracking = false;

  if (opts.accentAsset && c.stage.images[opts.accentAsset]) {
    const im = c.stage.images[opts.accentAsset];
    const maxDim = 56;
    const sc = Math.min(maxDim / Math.max(1, im.width), maxDim / Math.max(1, im.height));
    const iw = im.width * sc;
    const ih = im.height * sc;
    g.save();
    g.globalAlpha = 0.92;
    g.shadowColor = "rgba(32,22,12,0.22)";
    g.shadowBlur = 6;
    g.shadowOffsetY = 2;
    g.drawImage(im, -hw + 22, -hh + 16, iw, ih);
    g.restore();
  }

  const claspP = springEase(_clamp01((c.t - 0.16) * 2.4), 130, 17);
  g.save();
  g.translate(0, -hh - 2 - (1 - claspP) * 12);
  g.shadowColor = "rgba(36,24,10,0.26)";
  g.shadowBlur = 7;
  g.shadowOffsetY = 3;
  roundRectPath(g, -76, -12, 152, 24, 8);
  const brassGrad = g.createLinearGradient(0, -12, 0, 12);
  brassGrad.addColorStop(0, "#ebd08e");
  brassGrad.addColorStop(0.55, "#c79b4b");
  brassGrad.addColorStop(1, "#9c742f");
  g.fillStyle = brassGrad;
  g.fill();
  g.shadowColor = "transparent";
  g.strokeStyle = "#fff4d6";
  g.lineWidth = 1.4;
  g.stroke();
  circle(c, -56, 0, 3.6, "#6c4e1d", "#f9e8bc");
  circle(c, 56, 0, 3.6, "#6c4e1d", "#f9e8bc");
  g.restore();

  const hdrY = -hh + 38;
  const hdrLeft = opts.accentAsset && c.stage.images[opts.accentAsset] ? -hw + 84 : -hw + 26;
  const hdrRight = hw - 118;
  const hdrW = Math.max(200, hdrRight - hdrLeft);
  g.save();
  roundRectPath(g, hdrLeft, hdrY - 17, hdrW, 34, 9);
  g.fillStyle = "#174b42";
  g.fill();
  g.strokeStyle = "#dec082";
  g.lineWidth = 1.5;
  g.stroke();
  if (!c.clean) {
    const hdrTitle = opts.headerTitle ?? "核心循证指南与原始文献档案";
    const hdrFit = fitCanvasFontSize(g, hdrTitle, 17, hdrW - 26, { minSize: 13, weight: 780 });
    g.font = `780 ${hdrFit.size}px ${PAPERCUT_FONT_STACK}`;
    g.fillStyle = "#fbf3df";
    g.textAlign = "left";
    g.textBaseline = "middle";
    g.fillText(hdrTitle, hdrLeft + 14, hdrY + 0.5);
  }
  g.restore();

  const items = (opts.items || []).slice(0, 3);
  const stripW = w - 52;
  const stripH = items.length <= 2 ? 78 : 66;
  const gapY = items.length <= 2 ? 14 : 10;
  const firstStripY = -hh + 96;

  items.forEach((item, idx) => {
    const enterAt = 0.24 + idx * 0.26;
    const rawP = _clamp01((c.t - enterAt) * 2.1);
    if (rawP <= 0.01) return;
    const p = springEase(rawP, 118, 18);
    const sy = firstStripY + idx * (stripH + gapY) + (1 - p) * 18;
    const sx = (1 - p) * -22;

    g.save();
    g.translate(sx, sy);
    g.globalAlpha = Math.min(1, rawP * 1.45);
    g.shadowColor = "rgba(36,26,14,0.14)";
    g.shadowBlur = 6;
    g.shadowOffsetY = 2.5;
    roundRectPath(g, -stripW / 2, -stripH / 2, stripW, stripH, 11);
    g.fillStyle = idx % 2 === 0 ? "#fffcf4" : "#f5eedc";
    g.fill();
    g.shadowColor = "transparent";
    g.strokeStyle = "#d8c7a4";
    g.lineWidth = 1.6;
    g.stroke();

    const medX = -stripW / 2 + 28;
    roundRectPath(g, medX - 18, -16, 36, 32, 8);
    g.fillStyle = "#185549";
    g.fill();
    g.strokeStyle = "#e5c57f";
    g.lineWidth = 1.3;
    g.stroke();

    if (!c.clean) {
      const citStack = `"Avenir Next",${PAPERCUT_FONT_STACK}`;
      const idxText = item.idxLabel || `[${idx + 1}]`;
      g.font = `800 15px ${citStack}`;
      g.fillStyle = "#f9e7bc";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillText(idxText, medX, 0.5);

      const textLeft = -stripW / 2 + 58;
      const availW = stripW - 84;
      const hasDetail = Boolean(item.detail && item.detail.trim());
      g.save();
      roundRectPath(g, -stripW / 2 + 2, -stripH / 2 + 2, stripW - 4, stripH - 4, 10);
      g.clip();
      g.fillStyle = "#122c27";
      g.textAlign = "left";
      g.textBaseline = "middle";

      const wrapIntoLines = (src: string, fontStr: string, maxW: number, maxLines: number): { lines: string[]; overflowed: boolean } => {
        g.font = fontStr;
        const isSpaceDelimited = src.includes(" ");
        const tokens = isSpaceDelimited ? src.split(/\s+/) : Array.from(src);
        const sep = isSpaceDelimited ? " " : "";
        const out: string[] = [];
        let cur = "";
        let overflowed = false;
        for (let ti = 0; ti < tokens.length; ti++) {
          const tk = tokens[ti];
          const cand = cur ? `${cur}${sep}${tk}` : tk;
          if (g.measureText(cand).width <= maxW || !cur) {
            cur = cand;
          } else {
            out.push(cur);
            cur = tk;
            if (out.length >= maxLines) {
              overflowed = true;
              cur = "";
              break;
            }
          }
        }
        if (cur) out.push(cur);
        if (overflowed || (out.length > 0 && g.measureText(out[out.length - 1]).width > maxW)) {
          let last = out[out.length - 1] || "";
          if (overflowed && last && !last.endsWith("…")) {
            last = `${last}…`;
          }
          while (last.length > 4 && g.measureText(last).width > maxW) {
            last = `${last.replace(/…$/, "").slice(0, -1).trimEnd()}…`;
          }
          out[out.length - 1] = last;
        }
        return { lines: out.slice(0, maxLines), overflowed };
      };

      if (!hasDetail) {
        const oneFit = fitCanvasFontSize(g, item.citation, 16.5, availW, { minSize: 13.5, weight: 760, fontStack: citStack });
        g.font = `760 ${oneFit.size}px ${citStack}`;
        const oneMeasuredW = g.measureText(item.citation).width;
        if (oneFit.fits && oneFit.size >= 14.5 && oneMeasuredW <= availW) {
          g.fillText(item.citation, textLeft, -1);
        } else {
          const maxLines = items.length <= 2 ? 3 : 2;
          let chosenSize = 12;
          let chosenLines: string[] = [];
          for (const sz of [14, 13.5, 13, 12.5, 12]) {
            const res = wrapIntoLines(item.citation, `740 ${sz}px ${citStack}`, availW, maxLines);
            chosenSize = sz;
            chosenLines = res.lines;
            if (!res.overflowed && res.lines.every((ln) => g.measureText(ln).width <= availW + 0.5)) {
              break;
            }
          }
          g.font = `740 ${chosenSize}px ${citStack}`;
          const lineStep = chosenSize + 4.5;
          const baseY = -1 - ((chosenLines.length - 1) * lineStep) / 2;
          chosenLines.forEach((ln, li) => {
            g.fillText(ln, textLeft, baseY + li * lineStep);
          });
        }
      } else {
        const citFit = fitCanvasFontSize(g, item.citation, 16.5, availW, { minSize: 11.5, weight: 760, fontStack: citStack });
        g.font = `760 ${citFit.size}px ${citStack}`;
        const citDrawn = g.measureText(item.citation).width <= availW
          ? item.citation
          : wrapIntoLines(item.citation, `760 ${citFit.size}px ${citStack}`, availW, 1).lines[0] || item.citation;
        g.fillText(citDrawn, textLeft, -10);
        const detStr = item.detail!.trim();
        const detFit = fitCanvasFontSize(g, detStr, 13.5, availW, { minSize: 10.5, weight: 620, fontStack: citStack });
        g.font = `620 ${detFit.size}px ${citStack}`;
        g.fillStyle = "#48615b";
        const detDrawn = g.measureText(detStr).width <= availW
          ? detStr
          : wrapIntoLines(detStr, `620 ${detFit.size}px ${citStack}`, availW, 1).lines[0] || detStr;
        g.fillText(detDrawn, textLeft, 12);
      }
      g.restore();
    }

    const ruleP = _clamp01((c.t - (enterAt + 0.32)) * 0.72);
    if (ruleP > 0.02) {
      const rx0 = -stripW / 2 + 58;
      const rx1 = rx0 + (stripW - 78) * ruleP;
      const ry = stripH / 2 - 6;
      g.strokeStyle = "rgba(198, 154, 75, 0.78)";
      g.lineWidth = 2.1;
      g.lineCap = "round";
      g.beginPath();
      g.moveTo(rx0, ry);
      g.lineTo(rx1, ry);
      g.stroke();
    }
    g.restore();
  });

  const sealP = springEase(_clamp01((c.t - 0.52) * 2.2), 140, 15);
  const sealX = hw - 60;
  const sealY = hdrY + 2;
  if (sealP > 0.02) {
    g.save();
    g.translate(sealX, sealY);
    const sc = 1.24 - 0.24 * sealP;
    g.scale(sc, sc);
    g.rotate(-0.11 + (1 - sealP) * 0.14);
    g.globalAlpha = Math.min(1, sealP * 1.3);
    g.shadowColor = "rgba(88,36,20,0.22)";
    g.shadowBlur = 6;
    g.shadowOffsetY = 2;
    g.beginPath();
    g.arc(0, 0, 31, 0, Math.PI * 2);
    g.fillStyle = "#a83e2c";
    g.fill();
    g.shadowColor = "transparent";
    g.strokeStyle = "#f7e2b4";
    g.lineWidth = 2;
    g.stroke();
    g.beginPath();
    g.arc(0, 0, 25.5, 0, Math.PI * 2);
    g.setLineDash([3.5, 2.5]);
    g.strokeStyle = "rgba(255,244,216,0.78)";
    g.lineWidth = 1.2;
    g.stroke();
    g.setLineDash([]);
    if (!c.clean) {
      const sLbl = opts.sealLabel ?? "循证核验";
      g.font = `800 11.5px ${PAPERCUT_FONT_STACK}`;
      g.fillStyle = "#fff6e3";
      g.textAlign = "center";
      g.textBaseline = "middle";
      if (sLbl.length === 4) {
        g.fillText(sLbl.slice(0, 2), 0, -6.5);
        g.fillText(sLbl.slice(2, 4), 0, 7);
      } else {
        g.fillText(sLbl, 0, 0.5);
      }
    }
    g.restore();
  }

  g.restore();
  c.stage.tracking = prevTrack;

  return {
    centerPt: { x: cx, y: cy },
    sealPt: { x: cx + sealX, y: cy + sealY },
  };
}
