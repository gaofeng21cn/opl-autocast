import type { ShotContext } from './types';
import { landPose, phase, shotBreath, SPRING, springEase } from './motion.ts';

const _ink = '#0a1917';
const _teal = '#194d45';
const _clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const _lerp = (a: number, b: number, p: number) => a + (b - a) * p;
export const PAPERCUT_FONT_STACK = '"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';

const _pcsGrainCache = new Map<string, HTMLCanvasElement>();
const _pcsBgCache = new Map<string, HTMLCanvasElement>();
const _pcsTapeCache = new Map<string, HTMLCanvasElement>();
const _pcsHeadingCache = new Map<string, { canvas: HTMLCanvasElement; ox: number; oy: number; tw: number; bx: number; by: number; bh: number }>();
const _pcsCardCache = new Map<string, HTMLCanvasElement>();

function _contactShadow(g: CanvasRenderingContext2D, x: number, y: number, rx: number, ry: number, lift01: number, opacity = 1) {
  if (lift01 <= 0.02 || opacity <= 0.02) return;
  g.save();
  try {
    g.fillStyle = `rgba(38,32,20,${0.14 * lift01 * opacity})`;
    g.beginPath(); g.ellipse(x, y, Math.max(4, rx * (0.72 + lift01 * 0.22)), Math.max(2, ry * (0.67 + lift01 * 0.33)), 0, 0, Math.PI * 2); g.fill();
  } finally { g.restore(); }
}

function text(c: ShotContext, v: string, x: number, y: number, w = 250, size = 27, color = _ink) {
  if (c.clean) return;
  const bh = Math.max(54, Math.ceil(size * 1.45));
  c.stage.label(v, { x: x - w / 2, y: y - bh / 2, w, h: bh }, { size, minSize: size, maxLines: 1, color, weight: 800, owner: '物件命名:' + v });
}

function stroke(c: ShotContext, pts: number[][], color = _ink, w = 4, p = 1) {
  const g = c.stage.g; g.save(); g.shadowColor = 'transparent'; g.strokeStyle = color; g.lineWidth = w; g.lineCap = 'round'; g.lineJoin = 'round';
  g.beginPath(); g.moveTo(pts[0][0], pts[0][1]);
  const n = (pts.length - 1) * _clamp01(p), j = Math.floor(n);
  for (let i = 1; i <= j; i++) g.lineTo(pts[i][0], pts[i][1]);
  if (j < pts.length - 1) g.lineTo(_lerp(pts[j][0], pts[j + 1][0], n - j), _lerp(pts[j][1], pts[j + 1][1], n - j));
  g.stroke(); g.restore();
}

function circle(c: ShotContext, x: number, y: number, r: number, color = _teal, outline = '') {
  const g = c.stage.g; g.save(); g.fillStyle = color; g.shadowColor = 'rgba(49,38,20,.15)'; g.shadowBlur = 3; g.shadowOffsetY = 2;
  g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill();
  if (outline) { g.strokeStyle = outline; g.lineWidth = 2; g.stroke(); }
  g.restore();
}

const tick = (c: ShotContext, x: number, y: number, p = 1) => stroke(c, [[x - 13, y], [x - 2, y + 12], [x + 22, y - 18]], _teal, 5, p);

export function paperHash(n: number): number {
  const x = Math.sin(n * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

export function roundRectPath(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const rad = Math.min(r, w / 2, h / 2);
  g.beginPath(); g.moveTo(x + rad, y); g.lineTo(x + w - rad, y); g.quadraticCurveTo(x + w, y, x + w, y + rad);
  g.lineTo(x + w, y + h - rad); g.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  g.lineTo(x + rad, y + h); g.quadraticCurveTo(x, y + h, x, y + h - rad);
  g.lineTo(x, y + rad); g.quadraticCurveTo(x, y, x + rad, y); g.closePath();
}

const _rrFill = (g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number, fill: string, strokeCol?: string, lw = 2) => {
  roundRectPath(g, x, y, w, h, r); g.fillStyle = fill; g.fill();
  if (strokeCol) { g.strokeStyle = strokeCol; g.lineWidth = lw; g.stroke(); }
};
const _setShadow = (g: CanvasRenderingContext2D, color: string, blur: number, ox = 0, oy = 0) => {
  g.shadowColor = color; g.shadowBlur = blur; g.shadowOffsetX = ox; g.shadowOffsetY = oy;
};
const _untracked = <T>(c: ShotContext, fn: () => T): T => {
  const prev = c.stage.tracking; c.stage.tracking = false;
  try { return fn(); } finally { c.stage.tracking = prev; }
};
const _pcsCanBlit = (g: CanvasRenderingContext2D): boolean => typeof g.drawImage === 'function';

function _pcsMakeOffscreen(w: number, h: number): HTMLCanvasElement | null {
  try {
    if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
      const cv = document.createElement('canvas'); cv.width = Math.max(1, Math.ceil(w)); cv.height = Math.max(1, Math.ceil(h)); return cv;
    }
    if (typeof OffscreenCanvas !== 'undefined') return new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h))) as unknown as HTMLCanvasElement;
  } catch { /* fallback */ }
  return null;
}
function _pcsLruSet<T>(map: Map<string, T>, key: string, val: T, max: number) {
  if (map.size >= max) { const oldest = map.keys().next().value; if (oldest !== undefined) map.delete(oldest); }
  map.set(key, val);
}
function _renderCachedLayer(g: CanvasRenderingContext2D, key: string, ox: number, oy: number, w: number, h: number, paint: (ctx: CanvasRenderingContext2D) => void) {
  let tex = _pcsBgCache.get(key);
  if (!tex) {
    const off = _pcsMakeOffscreen(w, h), ctx = off?.getContext('2d');
    if (off && ctx) { ctx.save(); ctx.translate(-ox, -oy); paint(ctx); ctx.restore(); _pcsLruSet(_pcsBgCache, key, off, 16); tex = off; }
  } else { _pcsBgCache.delete(key); _pcsBgCache.set(key, tex); }
  if (tex) g.drawImage(tex, ox, oy); else paint(g);
}

export function fillPaperGrain(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, seed: number, count: number, alpha = 0.075) {
  const cw = Math.max(1, Math.ceil(w) + 4), ch = Math.max(1, Math.ceil(h) + 4), key = `${cw}x${ch}:${seed}:${count}:${alpha}`;
  let tex = _pcsGrainCache.get(key);
  if (!tex) {
    const off = _pcsMakeOffscreen(cw, ch), ox = off?.getContext('2d');
    if (off && ox) {
      for (let i = 0; i < count; i++) {
        ox.globalAlpha = alpha * (0.45 + paperHash(seed + i * 13.3) * 0.55); ox.fillStyle = i % 3 === 0 ? '#fffdf6' : '#7f694d';
        ox.fillRect(paperHash(seed + i * 3.1) * w, paperHash(seed + i * 7.3) * h, 0.8 + paperHash(seed + i * 11.7) * 2.6, 0.6 + paperHash(seed + i * 5.9) * 0.8);
      }
      ox.globalAlpha = 1; _pcsLruSet(_pcsGrainCache, key, off, 64); tex = off;
    }
  } else { _pcsGrainCache.delete(key); _pcsGrainCache.set(key, tex); }
  if (tex) { g.drawImage(tex, x, y); return; }
  g.save();
  for (let i = 0; i < count; i++) {
    g.globalAlpha = alpha * (0.45 + paperHash(seed + i * 13.3) * 0.55); g.fillStyle = i % 3 === 0 ? '#fffdf6' : '#7f694d';
    g.fillRect(x + paperHash(seed + i * 3.1) * w, y + paperHash(seed + i * 7.3) * h, 0.8 + paperHash(seed + i * 11.7) * 2.6, 0.6 + paperHash(seed + i * 5.9) * 0.8);
  }
  g.restore();
}

export function drawWashiTape(c: ShotContext, x: number, y: number, w: number, h: number, rot: number, _seed: number, stripe = '#1f6356') {
  _untracked(c, () => {
    const g = c.stage.g, hw = w / 2, hh = h / 2;
    const paint = (ctx: CanvasRenderingContext2D) => {
      _setShadow(ctx, 'rgba(44,32,18,0.20)', 5, 1, 2);
      ctx.beginPath(); ctx.moveTo(-hw, -hh); ctx.lineTo(hw, -hh);
      for (let i = 1; i <= 5; i++) ctx.lineTo(hw + (i % 2 ? 3.2 : -1.4), -hh + (h * i) / 5);
      ctx.lineTo(-hw, hh);
      for (let i = 4; i >= 0; i--) ctx.lineTo(-hw - (i % 2 ? 3.2 : -1.4), -hh + (h * i) / 5);
      ctx.closePath(); ctx.fillStyle = 'rgba(237,221,182,0.90)'; ctx.fill();
      ctx.shadowColor = 'transparent'; ctx.clip(); ctx.strokeStyle = stripe; ctx.globalAlpha = 0.22; ctx.lineWidth = 2.4;
      for (let sx = -hw - 20; sx <= hw + 20; sx += 11) { ctx.beginPath(); ctx.moveTo(sx, -hh - 4); ctx.lineTo(sx + 10, hh + 4); ctx.stroke(); }
      ctx.globalAlpha = 0.35; ctx.strokeStyle = 'rgba(255,252,242,0.7)'; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(-hw + 2, -hh + 1.5); ctx.lineTo(hw - 2, -hh + 1.5); ctx.stroke();
    };
    g.save(); g.translate(x, y); g.rotate(rot);
    if (_pcsCanBlit(g)) {
      const cw = Math.ceil(w + 24), ch = Math.ceil(h + 24), key = `${Math.round(w)}x${Math.round(h)}:${stripe}`;
      let tex = _pcsTapeCache.get(key);
      if (!tex) {
        const off = _pcsMakeOffscreen(cw, ch), ox = off?.getContext('2d');
        if (off && ox) { ox.save(); ox.translate(cw / 2, ch / 2); paint(ox); ox.restore(); _pcsLruSet(_pcsTapeCache, key, off, 32); tex = off; }
      } else { _pcsTapeCache.delete(key); _pcsTapeCache.set(key, tex); }
      if (tex) { g.drawImage(tex, -cw / 2, -ch / 2); g.restore(); return; }
    }
    paint(g); g.restore();
  });
}

export function withScreenSpace<T>(c: ShotContext, draw: () => T): T {
  const stageAny = c.stage as unknown as { screen?: (fn: () => void) => void; g: CanvasRenderingContext2D };
  if (typeof stageAny.screen === 'function') { let out!: T; stageAny.screen(() => { out = draw(); }); return out; }
  const g = c.stage.g; g.save();
  try { if (typeof g.setTransform === 'function') g.setTransform(1, 0, 0, 1, 0, 0); return draw(); } finally { g.restore(); }
}

export function drawPapercutHeading(c: ShotContext, title: string, owner = 'papercut_heading') {
  withScreenSpace(c, () => {
    const g = c.stage.g, bx = 158, by = 20, bh = 48;
    const paint = (ctx: CanvasRenderingContext2D, bw: number) => {
      _setShadow(ctx, 'rgba(36,26,16,0.22)', 10, 2, 4);
      _rrFill(ctx, bx + 6, by + 5, bw, bh, 12, '#d8b87a');
      _rrFill(ctx, bx, by, bw, bh, 12, '#185549');
      ctx.shadowColor = 'transparent'; ctx.strokeStyle = '#f5ebd4'; ctx.lineWidth = 1.8; ctx.stroke();
      ctx.beginPath(); ctx.arc(bx + 24, by + bh / 2, 5.5, 0, Math.PI * 2); ctx.fillStyle = '#ebc270'; ctx.fill();
      ctx.strokeStyle = '#fff8e6'; ctx.lineWidth = 1.2; ctx.stroke();
    };
    if (_pcsCanBlit(g)) {
      let cached = _pcsHeadingCache.get(title);
      if (!cached) {
        g.save(); g.font = `700 24px ${PAPERCUT_FONT_STACK}`; const tw = g.measureText(title).width; g.restore();
        const bw = Math.ceil(tw) + 70, ox = bx - 20, oy = by - 20, off = _pcsMakeOffscreen(bw + 48, bh + 48), ctx = off?.getContext('2d');
        if (off && ctx) {
          ctx.save(); ctx.translate(-ox, -oy); paint(ctx, bw);
          ctx.font = `700 24px ${PAPERCUT_FONT_STACK}`; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillStyle = '#fbf7ec';
          ctx.fillText(title, bx + 42, by + bh / 2 + 0.5); ctx.restore();
          cached = { canvas: off, ox, oy, tw, bx, by, bh }; _pcsLruSet(_pcsHeadingCache, title, cached, 32);
        }
      } else { _pcsHeadingCache.delete(title); _pcsHeadingCache.set(title, cached); }
      if (cached) {
        g.drawImage(cached.canvas, cached.ox, cached.oy);
        if (c.stage.tracking) c.stage.bounds({ x: bx + 42, y: by + bh / 2 - 12, w: cached.tw, h: 24, name: title }, 'text');
        return;
      }
    }
    _untracked(c, () => { g.save(); g.font = `700 24px ${PAPERCUT_FONT_STACK}`; const bw = Math.ceil(g.measureText(title).width) + 70; paint(g, bw); g.restore(); });
    c.stage.text(title, bx + 42, by + bh / 2 + 0.5, 24, '#fbf7ec', { align: 'left', weight: 700, placement: 'screen', owner });
  });
}

export function drawStackedCard(
  c: ShotContext, w: number, h: number, name: string,
  opts: { backColor?: string; midColor?: string; faceColor?: string; borderColor?: string; radius?: number; seed?: number; tape?: boolean; tapeStripeLeft?: string; tapeStripeRight?: string; drawCenterFold?: boolean } = {},
) {
  const r = opts.radius ?? 18, hw = w / 2, hh = h / 2, seed = opts.seed ?? 419;
  const back = opts.backColor ?? '#c7dbd0', mid = opts.midColor ?? '#ecdab7', face = opts.faceColor ?? '#fcf7ea', border = opts.borderColor ?? '#d6c8ad', fold = Boolean(opts.drawCenterFold);
  const paint = (ctx: CanvasRenderingContext2D) => {
    ctx.save(); ctx.rotate(-0.020); _setShadow(ctx, 'rgba(40,30,18,0.16)', 10, 2, 5); _rrFill(ctx, -hw - 2, -hh - 2, w + 4, h + 4, r, back); ctx.shadowColor = 'transparent'; ctx.strokeStyle = '#f5efe0'; ctx.lineWidth = 2; ctx.stroke(); ctx.restore();
    ctx.save(); ctx.rotate(0.012); _setShadow(ctx, 'rgba(40,30,18,0.14)', 8, 1, 4); _rrFill(ctx, -hw, -hh, w, h, r, mid); ctx.restore();
    ctx.save(); _setShadow(ctx, 'rgba(36,26,14,0.24)', 14, 2, 6); _rrFill(ctx, -hw, -hh, w, h, r, face); ctx.shadowColor = 'transparent'; ctx.strokeStyle = border; ctx.lineWidth = 2.5; ctx.stroke();
    roundRectPath(ctx, -hw + 12, -hh + 12, w - 24, h - 24, Math.max(8, r - 5)); ctx.setLineDash([7, 6]); ctx.strokeStyle = 'rgba(176,158,128,0.45)'; ctx.lineWidth = 1.4; ctx.stroke(); ctx.setLineDash([]);
    fillPaperGrain(ctx, -hw + 8, -hh + 8, w - 16, h - 16, seed, 150, 0.05);
    if (fold) {
      const fg = ctx.createLinearGradient(-16, 0, 16, 0); fg.addColorStop(0, 'rgba(140,122,94,0)'); fg.addColorStop(0.5, 'rgba(120,100,72,0.15)'); fg.addColorStop(1, 'rgba(255,252,244,0.35)');
      ctx.fillStyle = fg; ctx.fillRect(-16, -hh + 12, 32, h - 24);
    }
    ctx.restore();
  };
  _untracked(c, () => {
    const g = c.stage.g;
    if (_pcsCanBlit(g) && w <= 1400 && h <= 800) {
      const cw = Math.ceil(w + 56), ch = Math.ceil(h + 56), key = `${Math.round(w)}x${Math.round(h)}:${r}:${back}:${mid}:${face}:${border}:${seed}:${fold ? 1 : 0}`;
      let tex = _pcsCardCache.get(key);
      if (!tex) {
        const off = _pcsMakeOffscreen(cw, ch), ctx = off?.getContext('2d');
        if (off && ctx) { ctx.save(); ctx.translate(cw / 2, ch / 2); paint(ctx); ctx.restore(); _pcsLruSet(_pcsCardCache, key, off, 64); tex = off; }
      } else { _pcsCardCache.delete(key); _pcsCardCache.set(key, tex); }
      if (tex) { g.drawImage(tex, -cw / 2, -ch / 2); return; }
    }
    paint(g);
  });
  c.stage.bounds({ x: -hw, y: -hh, w, h, name });
  if (opts.tape !== false) {
    const tx = Math.max(70, hw * 0.68);
    drawWashiTape(c, -tx, -hh + 2, 62, 19, -0.22, 17, opts.tapeStripeLeft ?? '#1f6356');
    drawWashiTape(c, tx, -hh + 4, 62, 19, 0.19, 29, opts.tapeStripeRight ?? '#b85035');
  }
}

export function drawPaperTag(c: ShotContext, x: number, y: number, w: number, h: number, label: string, opts: { fill?: string; border?: string; textColor?: string; size?: number; name?: string } = {}) {
  const hw = w / 2, hh = h / 2;
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(x, y); _setShadow(g, 'rgba(36,26,14,0.20)', 8, 1.5, 3.5);
    _rrFill(g, -hw + 3, -hh + 3, w, h, 12, '#dec9a4'); _rrFill(g, -hw, -hh, w, h, 12, opts.fill ?? '#fcf7ea');
    g.shadowColor = 'transparent'; g.strokeStyle = opts.border ?? '#cbbba0'; g.lineWidth = 2; g.stroke(); g.restore();
  });
  c.stage.bounds({ x: x - hw, y: y - hh, w, h, name: opts.name ?? label });
  text(c, label, x, y, w - 28, opts.size ?? 30, opts.textColor ?? '#132a25');
}

export function drawPapercutCheckBadge(c: ShotContext, x: number, y: number, p: number) {
  _untracked(c, () => {
    const g = c.stage.g; g.save(); _setShadow(g, 'rgba(28,44,36,0.22)', 5, 0, 2);
    g.beginPath(); g.arc(x, y, 15.5, 0, Math.PI * 2); g.fillStyle = '#bfe2d2'; g.fill();
    g.shadowColor = 'transparent'; g.strokeStyle = '#1f6a58'; g.lineWidth = 2; g.stroke(); g.restore();
  });
  tick(c, x, y, p);
}

export function drawPapercutPointerLine(c: ShotContext, pts: number[][], color: string, p: number, width = 5) {
  if (p <= 0.01) return;
  stroke(c, pts, 'rgba(252,247,234,0.88)', width + 4, p);
  stroke(c, pts, color, width, p);
  if (p > 0.15) circle(c, pts[0][0], pts[0][1], 6, color, '#fcf7ea');
}

const _TABLE_GRAD: Record<'warm_desk' | 'blueprint_mat' | 'compare_board', [string, string, string]> = {
  warm_desk: ['#f6efe0', '#ece0c7', '#dfd0b3'],
  blueprint_mat: ['#f2ede0', '#e5e3d6', '#d8d7c6'],
  compare_board: ['#f5eee0', '#eae1cd', '#ddd0b7'],
};
function _paintWalnutApron(ctx: CanvasRenderingContext2D, topY: number, grad0: string, grad1: string, grainSeed: number) {
  ctx.fillStyle = '#b48659'; ctx.fillRect(-160, topY, 1600, 14);
  ctx.fillStyle = '#f7e5c5'; ctx.fillRect(-160, topY, 1600, 2);
  const g = ctx.createLinearGradient(0, topY + 14, 0, 740); g.addColorStop(0, grad0); g.addColorStop(1, grad1);
  ctx.fillStyle = g; ctx.fillRect(-160, topY + 14, 1600, 220);
  fillPaperGrain(ctx, -60, topY + 18, 1400, 150, grainSeed, 200, 0.04);
}

export function drawPapercutTableStage(c: ShotContext, variant: 'warm_desk' | 'blueprint_mat' | 'compare_board') {
  _untracked(c, () => {
    const g = c.stage.g;
    _renderCachedLayer(g, `table-bg:${variant}`, -240, -180, 1760, 920, (ctx) => {
      ctx.save();
      const [c0, c1, c2] = _TABLE_GRAD[variant], bg = ctx.createLinearGradient(0, -40, 1280, 580);
      bg.addColorStop(0, c0); bg.addColorStop(variant === 'blueprint_mat' ? 0.55 : 0.6, c1); bg.addColorStop(1, c2);
      ctx.fillStyle = bg; ctx.fillRect(-240, -180, 1760, 920);
      fillPaperGrain(ctx, -120, -80, 1520, 680, 130 + variant.length * 17, 460, 0.06);
      _setShadow(ctx, 'rgba(42,32,20,0.16)', 12, 0, 4);
      if (variant === 'warm_desk') {
        _rrFill(ctx, 56, 106, 1168, 442, 22, '#d3dfd4'); ctx.shadowColor = 'transparent'; ctx.strokeStyle = '#faf4e6'; ctx.lineWidth = 2.5; ctx.stroke();
        ctx.strokeStyle = 'rgba(31,99,86,0.16)'; ctx.lineWidth = 2; ctx.strokeRect(76, 124, 1128, 404);
      } else if (variant === 'blueprint_mat') {
        _rrFill(ctx, 52, 106, 1176, 444, 20, '#cbdbd2'); ctx.shadowColor = 'transparent'; ctx.strokeStyle = '#f8f3e6'; ctx.lineWidth = 2.5; ctx.stroke();
        ctx.strokeStyle = 'rgba(28,82,72,0.08)'; ctx.lineWidth = 1.2;
        for (let gx = 100; gx <= 1180; gx += 64) { ctx.beginPath(); ctx.moveTo(gx, 120); ctx.lineTo(gx, 536); ctx.stroke(); }
        for (let gy = 148; gy <= 520; gy += 64) { ctx.beginPath(); ctx.moveTo(72, gy); ctx.lineTo(1208, gy); ctx.stroke(); }
      } else {
        _rrFill(ctx, 48, 106, 1184, 444, 22, '#ddd4bf'); ctx.shadowColor = 'transparent'; ctx.strokeStyle = '#fbf6ea'; ctx.lineWidth = 2.5; ctx.stroke();
        _rrFill(ctx, 66, 120, 1148, 416, 16, '#cfdcd4');
      }
      ctx.restore();
    });
    withScreenSpace(c, () => {
      (c.stage as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron = true;
      _renderCachedLayer(g, 'table-apron:walnut', -160, -80, 1600, 880, (ctx) => {
        ctx.save(); _setShadow(ctx, 'rgba(26,16,8,0.28)', 10, 0, -3); _paintWalnutApron(ctx, 558, '#63432b', '#4c321e', 389);
        ctx.fillStyle = 'rgba(22,12,6,0.34)'; ctx.fillRect(-160, 572, 1600, 4);
        const vig = ctx.createRadialGradient(640, 320, 320, 640, 340, 840); vig.addColorStop(0, 'rgba(62,48,28,0)'); vig.addColorStop(1, 'rgba(62,48,28,0.10)');
        ctx.fillStyle = vig; ctx.fillRect(-120, -80, 1520, 880); ctx.restore();
      });
    });
  });
}

export function drawPapercutRadialBackdrop(c: ShotContext, edgeColor: string, centerColor: string, cx = 640, cy = 295) {
  _untracked(c, () => {
    const g = c.stage.g;
    _renderCachedLayer(g, `radial:${edgeColor}:${centerColor}:${Math.round(cx)}:${Math.round(cy)}`, -240, -180, 1760, 1080, (ctx) => {
      const wash = ctx.createRadialGradient(cx, cy, 70, cx, cy, 860); wash.addColorStop(0, centerColor); wash.addColorStop(1, edgeColor);
      ctx.fillStyle = wash; ctx.fillRect(-240, -180, 1760, 1080); fillPaperGrain(ctx, -60, -40, 1400, 620, 37, 520, 0.09);
    });
    withScreenSpace(c, () => {
      (c.stage as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron = true;
      _renderCachedLayer(g, 'radial-apron:walnut', -160, 100, 1600, 690, (ctx) => {
        ctx.strokeStyle = 'rgba(255,243,216,0.16)'; ctx.lineWidth = 2; ctx.strokeRect(44, 114, 1192, 428);
        ctx.fillStyle = '#b88b5a'; ctx.fillRect(-160, 562, 1600, 8); ctx.fillStyle = 'rgba(255,244,218,0.45)'; ctx.fillRect(-160, 562, 1600, 2);
        const apron = ctx.createLinearGradient(0, 570, 0, 720); apron.addColorStop(0, '#462f1f'); apron.addColorStop(1, '#2f1e13');
        ctx.fillStyle = apron; ctx.fillRect(-160, 570, 1600, 220); fillPaperGrain(ctx, 0, 572, 1280, 146, 91, 180, 0.045);
      });
    });
  });
}

function _drawClinicWallAndWainscot(ctx: CanvasRenderingContext2D, floorY: number, dadoY: number, seedWall: number, seedWain: number) {
  const wg = ctx.createLinearGradient(-80, -40, 1360, floorY); wg.addColorStop(0, '#f7f1e3'); wg.addColorStop(0.55, '#f1e7d2'); wg.addColorStop(1, '#e7dac1');
  ctx.fillStyle = wg; ctx.fillRect(-240, -180, 1760, floorY + 260); fillPaperGrain(ctx, -60, -40, 1400, floorY, seedWall, 380, 0.058);
  ctx.save(); _setShadow(ctx, 'rgba(44,34,22,0.11)', 7, 0, -2); ctx.fillStyle = '#d8e4dc'; ctx.fillRect(-160, dadoY, 1600, floorY - dadoY); ctx.restore();
  ctx.strokeStyle = 'rgba(88,114,98,0.12)'; ctx.lineWidth = 1.5;
  for (let wx = -40; wx <= 1320; wx += 75) { ctx.beginPath(); ctx.moveTo(wx, dadoY + 6); ctx.lineTo(wx, floorY - 6); ctx.stroke(); }
  fillPaperGrain(ctx, -60, dadoY, 1400, floorY - dadoY, seedWain, 200, 0.05);
  ctx.save(); _setShadow(ctx, 'rgba(42,32,20,0.19)', 6, 0, 2.5); ctx.fillStyle = '#fbf6eb'; ctx.fillRect(-160, dadoY - 12, 1600, 15); ctx.restore();
  ctx.fillStyle = '#fffdf7'; ctx.fillRect(-160, dadoY - 12, 1600, 2);
}

export function drawPapercutClinicBackdrop(c: ShotContext) {
  _untracked(c, () => {
    _renderCachedLayer(c.stage.g, 'clinic-backdrop:v1', -240, -180, 1760, 1080, (g) => {
      g.save(); _drawClinicWallAndWainscot(g, 566, 342, 101, 207);
      // Framed botanical relief
      g.save(); g.translate(1152, 206); _setShadow(g, 'rgba(42,32,20,0.22)', 12, 2, 5);
      _rrFill(g, -76, -88, 152, 176, 10, '#d7c29f'); g.shadowColor = 'transparent'; g.strokeStyle = '#efe3cc'; g.lineWidth = 2; g.stroke();
      _rrFill(g, -64, -76, 128, 152, 6, '#f8f2e4'); _rrFill(g, -52, -64, 104, 128, 4, '#dfede6');
      g.save(); g.clip(); _setShadow(g, 'rgba(60,46,20,0.18)', 4, 0, 2);
      g.beginPath(); g.arc(24, -28, 18, 0, Math.PI * 2); g.fillStyle = '#e8be6c'; g.fill();
      for (const [cy0, cy1, col] of [[26, 20, '#9dbba9'], [42, 38, '#729985']] as const) {
        g.beginPath(); g.moveTo(-60, cy0); g.quadraticCurveTo(0, cy0 - 30, 58, cy1); g.lineTo(58, 72); g.lineTo(-60, 72); g.closePath(); g.fillStyle = col; g.fill();
      }
      for (const [x, y, rot, sc] of [[-16, 16, -0.35, 1], [4, 6, 0.05, 1.12], [22, 20, 0.42, 0.92]] as const) {
        g.save(); g.translate(x, y); g.rotate(rot); g.scale(sc, sc);
        g.beginPath(); g.moveTo(0, 22); g.quadraticCurveTo(-13, 0, 0, -24); g.quadraticCurveTo(13, 0, 0, 22); g.closePath(); g.fillStyle = '#3c6b5a'; g.fill();
        g.strokeStyle = 'rgba(255,250,235,0.45)'; g.lineWidth = 1; g.beginPath(); g.moveTo(0, 20); g.lineTo(0, -14); g.stroke(); g.restore();
      }
      g.restore(); g.restore();
      _paintWalnutApron(g, 558, '#63432b', '#4c321e', 309);
      const vig = g.createRadialGradient(640, 340, 290, 640, 360, 820); vig.addColorStop(0, 'rgba(72,54,32,0)'); vig.addColorStop(1, 'rgba(72,54,32,0.10)');
      g.fillStyle = vig; g.fillRect(-240, -180, 1760, 1080); g.restore();
    });
  });
}

export function drawPapercutDesk(c: ShotContext, topY: number) {
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    g.save(); _setShadow(g, 'rgba(40,26,14,0.22)', 12, 0, -3);
    const tg = g.createLinearGradient(0, topY, 0, topY + 28); tg.addColorStop(0, '#d4a575'); tg.addColorStop(1, '#be8e5d');
    g.fillStyle = tg; g.fillRect(-120, topY, 1520, 28); g.restore();
    g.fillStyle = 'rgba(116,74,38,0.09)'; g.fillRect(60, topY + 7, 390, 3); g.fillRect(540, topY + 14, 510, 3); g.fillRect(920, topY + 6, 290, 2.5);
    g.fillStyle = '#f8e7c7'; g.fillRect(-120, topY, 1520, 2.5);
    g.save(); _setShadow(g, 'rgba(28,16,8,0.26)', 5, 0, 2); g.fillStyle = '#966a44'; g.fillRect(-120, topY + 28, 1520, 18); g.restore();
    g.fillStyle = 'rgba(248,229,195,0.24)'; g.fillRect(-120, topY + 28, 1520, 1.5);
    const pg = g.createLinearGradient(0, topY + 46, 0, 765); pg.addColorStop(0, '#67462d'); pg.addColorStop(1, '#523621');
    g.fillStyle = pg; g.fillRect(-120, topY + 46, 1520, 765 - (topY + 46));
    g.fillStyle = 'rgba(24,14,7,0.34)'; g.fillRect(-120, topY + 46, 1520, 4); g.fillStyle = 'rgba(150,104,68,0.28)'; g.fillRect(42, topY + 64, 1196, 2);
    fillPaperGrain(g, -60, topY + 48, 1400, 200, 309, 280, 0.045); g.restore();
  });
}

export function drawPapercutClinicFullRoom(c: ShotContext, floorY = 562) {
  floorY = typeof floorY === 'number' && Number.isFinite(floorY) ? floorY : 562;
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    _drawClinicWallAndWainscot(g, floorY, 344, 501, 511);
    g.fillStyle = '#eee4cf'; g.fillRect(-100, floorY - 18, 1480, 18);
    // Sunlit window + mini plant
    g.save(); g.translate(154, 210); _setShadow(g, 'rgba(42,32,20,0.18)', 10, 2, 4);
    _rrFill(g, -82, -88, 164, 176, 12, '#d4bd97'); g.shadowColor = 'transparent'; g.strokeStyle = '#f6ecd8'; g.lineWidth = 2; g.stroke();
    _rrFill(g, -70, -76, 140, 152, 7, '#dcece8'); g.save(); g.clip();
    g.beginPath(); g.arc(32, -32, 20, 0, Math.PI * 2); g.fillStyle = '#f0cb78'; g.fill();
    for (const [y0, y1, col] of [[30, 26, '#9bbba9'], [48, 46, '#739b87']] as const) {
      g.beginPath(); g.moveTo(-76, y0); g.quadraticCurveTo(0, y0 - 30, 76, y1); g.lineTo(76, 82); g.lineTo(-76, 82); g.closePath(); g.fillStyle = col; g.fill();
    }
    g.restore(); g.fillStyle = '#f6efe0'; g.fillRect(-4, -76, 8, 152); g.fillRect(-70, -3, 140, 7);
    _setShadow(g, 'rgba(42,32,20,0.20)', 5, 0, 3); _rrFill(g, -92, 82, 184, 14, 4, '#f8f0df'); g.shadowColor = 'transparent';
    g.fillStyle = '#c86f4d'; g.beginPath(); g.moveTo(-54, 82); g.lineTo(-34, 82); g.lineTo(-38, 64); g.lineTo(-50, 64); g.closePath(); g.fill();
    g.fillStyle = '#477a66'; g.beginPath(); g.ellipse(-49, 55, 6, 12, -0.35, 0, Math.PI * 2); g.ellipse(-39, 55, 6, 12, 0.35, 0, Math.PI * 2); g.fill(); g.restore();
    const fg = g.createLinearGradient(0, floorY, 0, 725); fg.addColorStop(0, '#c39769'); fg.addColorStop(0.16, '#8c633f'); fg.addColorStop(0.32, '#5a3c25'); fg.addColorStop(1, '#462e1c');
    g.fillStyle = fg; g.fillRect(-120, floorY, 1520, 780 - floorY); g.fillStyle = '#ead7b5'; g.fillRect(-120, floorY, 1520, 2.5);
    g.strokeStyle = 'rgba(34,20,10,0.24)'; g.lineWidth = 1.6;
    for (const py of [floorY + 26, floorY + 62]) { g.beginPath(); g.moveTo(-100, py); g.lineTo(1380, py); g.stroke(); }
    fillPaperGrain(g, -60, floorY + 4, 1400, 160, 521, 220, 0.04);
    const vig = g.createRadialGradient(640, 320, 310, 640, 340, 840); vig.addColorStop(0, 'rgba(56,42,24,0)'); vig.addColorStop(1, 'rgba(56,42,24,0.11)');
    g.fillStyle = vig; g.fillRect(-100, -60, 1480, 820); g.restore();
  });
}

export function drawPapercutStandingDesk(c: ShotContext, cx: number, topY: number, w: number, floorY = 562) {
  const hw = w / 2, x0 = cx - hw, legW = 24, inset = 44;
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    g.fillStyle = 'rgba(30,20,10,0.34)'; g.beginPath();
    g.ellipse(x0 + inset + legW / 2, floorY + 2, 26, 7, 0, 0, Math.PI * 2); g.ellipse(cx + hw - inset - legW / 2, floorY + 2, 26, 7, 0, 0, Math.PI * 2); g.fill();
    _rrFill(g, x0 + inset + 22, topY + 22, 16, floorY - topY - 24, 4, '#755033'); _rrFill(g, cx + hw - inset - 38, topY + 22, 16, floorY - topY - 24, 4, '#755033');
    _setShadow(g, 'rgba(32,20,10,0.24)', 7, 2, 3);
    _rrFill(g, x0 + inset, topY + 18, legW, floorY - topY - 18, 5, '#9c6f47'); _rrFill(g, cx + hw - inset - legW, topY + 18, legW, floorY - topY - 18, 5, '#9c6f47');
    g.shadowColor = 'transparent'; _rrFill(g, x0 + 22, topY + 18, w - 44, 24, 5, '#8e623d');
    _setShadow(g, 'rgba(32,20,10,0.25)', 10, 0, 5);
    const tg = g.createLinearGradient(0, topY, 0, topY + 22); tg.addColorStop(0, '#d7a879'); tg.addColorStop(1, '#bc8b5a');
    _rrFill(g, x0, topY, w, 22, 7, tg as unknown as string, '#f6e4c1', 2); g.restore();
  });
  c.stage.bounds({ x: x0, y: topY, w, h: floorY - topY, name: '立体剪纸问诊桌' });
}

export const drawSimpleLine = (c: ShotContext, pts: number[][], color: string, w: number, p: number) => stroke(c, pts, color, w, phase(p, 0, 1));

export function drawPapercutCoralInhaler(c: ShotContext, x: number, deskTopY: number, scale = 1) {
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    g.fillStyle = 'rgba(34,20,10,0.36)'; g.beginPath(); g.ellipse(x + 2 * scale, deskTopY - 1, 34 * scale, 7 * scale, 0, 0, Math.PI * 2); g.fill();
    g.translate(x, deskTopY); g.scale(scale, scale);
    _setShadow(g, 'rgba(32,20,10,0.20)', 4, 1, 2); _rrFill(g, -4, -90, 22, 24, 5, '#e7c47a'); g.fillStyle = '#f3ebd8'; g.fillRect(-4, -90, 22, 6);
    _setShadow(g, 'rgba(32,20,10,0.24)', 6, 1.5, 3);
    g.beginPath(); g.moveTo(-8, -68); g.lineTo(22, -68); g.quadraticCurveTo(28, -68, 28, -60); g.lineTo(28, -6); g.quadraticCurveTo(28, 0, 20, 0);
    g.lineTo(-28, 0); g.quadraticCurveTo(-34, 0, -34, -6); g.lineTo(-34, -22); g.quadraticCurveTo(-34, -28, -26, -28); g.lineTo(-10, -28); g.lineTo(-10, -62); g.quadraticCurveTo(-10, -68, -8, -68); g.closePath();
    g.fillStyle = '#c8513c'; g.fill(); g.shadowColor = 'transparent'; g.strokeStyle = '#f9eee2'; g.lineWidth = 1.6; g.stroke();
    _rrFill(g, -5, -62, 16, 48, 4, '#de6d56'); _rrFill(g, -35, -26, 15, 22, 4, '#f5eee0', '#dfd1b6', 1.2); g.restore();
  });
  c.stage.bounds({ x: x - 35 * scale, y: deskTopY - 90 * scale, w: 64 * scale, h: 90 * scale, name: '珊瑚红控制型吸入器' });
}

export function drawDeskPlanSheet(c: ShotContext, x: number, deskTopY: number) {
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(x, deskTopY - 6); g.scale(1, 0.44); g.rotate(-0.08);
    _setShadow(g, 'rgba(34,20,10,0.34)', 8, 2, 6); _rrFill(g, -74, -36, 148, 72, 6, '#f8f2e2', '#d3c2a4', 2.4);
    g.fillStyle = 'rgba(130,112,84,0.16)'; g.fillRect(-1, -34, 2, 68);
    _rrFill(g, -58, -18, 44, 10, 3, '#1c6356'); _rrFill(g, -58, 4, 44, 10, 3, '#c8513c');
    g.fillStyle = '#b4a58a'; g.fillRect(14, -18, 44, 6); g.fillRect(14, -4, 38, 6); g.fillRect(14, 10, 42, 6); g.restore();
  });
}

function _drawAlertBadge(c: ShotContext, x: number, y: number, r: number, kind: 'warn' | 'cross') {
  _untracked(c, () => {
    const g = c.stage.g; g.save(); _setShadow(g, 'rgba(72,20,12,0.24)', 5, 0, 2);
    g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fillStyle = '#a93624'; g.fill();
    g.shadowColor = 'transparent'; g.strokeStyle = '#fdf4ee'; g.lineWidth = 2; g.stroke();
    g.strokeStyle = '#fffcf7'; g.lineCap = 'round';
    if (kind === 'warn') {
      g.lineWidth = 3.4; g.beginPath(); g.moveTo(x, y - r * 0.48); g.lineTo(x, y + r * 0.14); g.stroke();
      g.fillStyle = '#fffcf7'; g.beginPath(); g.arc(x, y + r * 0.45, 2.2, 0, Math.PI * 2); g.fill();
    } else {
      const d = r * 0.38; g.lineWidth = 3.2; g.beginPath(); g.moveTo(x - d, y - d); g.lineTo(x + d, y + d); g.moveTo(x + d, y - d); g.lineTo(x - d, y + d); g.stroke();
    }
    g.restore();
  });
}
export const drawWarnBadge = (c: ShotContext, x: number, y: number, r = 16) => _drawAlertBadge(c, x, y, r, 'warn');
export const drawCrossBadge = (c: ShotContext, x: number, y: number, r = 16) => _drawAlertBadge(c, x, y, r, 'cross');

export function drawMintPad(c: ShotContext, x: number, y: number, r: number, fill = '#dcece2') {
  _untracked(c, () => {
    const g = c.stage.g; g.save(); _setShadow(g, 'rgba(36,28,18,0.18)', 9, 0, 3);
    g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fillStyle = fill; g.fill();
    g.shadowColor = 'transparent'; g.strokeStyle = '#386258'; g.lineWidth = 2.2; g.stroke(); g.restore();
  });
}
export const drawSoftBanner = (c: ShotContext, x: number, y: number, w: number, h: number, fill: string, border: string) =>
  _untracked(c, () => { c.stage.g.save(); _rrFill(c.stage.g, x - w / 2, y - h / 2, w, h, 12, fill, border, 2); c.stage.g.restore(); });

export function drawEaselStandee(c: ShotContext, w: number, h: number, name: string, opts: { baseColor: string; cardColor: string; borderColor: string; tilt?: number; seed?: number }) {
  const hw = w / 2, hh = h / 2;
  _untracked(c, () => {
    const g = c.stage.g; g.save(); if (opts.tilt) g.rotate(opts.tilt);
    _setShadow(g, 'rgba(28,20,10,0.28)', 10, 0, 5);
    _rrFill(g, -hw + 22, hh - 10, w - 44, 24, 8, opts.baseColor); _rrFill(g, -hw - 6, -hh + 6, w + 12, h, 20, opts.baseColor);
    _setShadow(g, 'rgba(32,24,14,0.24)', 14, 2, 6);
    _rrFill(g, -hw, -hh, w, h, 20, opts.cardColor); g.shadowColor = 'transparent'; g.strokeStyle = opts.borderColor; g.lineWidth = 2.6; g.stroke();
    fillPaperGrain(g, -hw + 10, -hh + 10, w - 20, h - 20, opts.seed ?? 317, 130, 0.055); g.restore();
  });
  c.stage.bounds({ x: -hw, y: -hh, w, h, name });
}

export function drawAFrameStandee(c: ShotContext, label: string, opts: { fill?: string; border?: string; textColor?: string; baseColor?: string; name?: string } = {}) {
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    g.fillStyle = 'rgba(30,16,8,0.38)'; g.beginPath(); g.ellipse(8, 43, 118, 8.5, 0, 0, Math.PI * 2); g.fill();
    g.fillStyle = opts.baseColor ?? '#a8422f'; g.beginPath(); g.moveTo(118, -22); g.lineTo(138, 40); g.lineTo(104, 40); g.closePath(); g.fill();
    g.strokeStyle = '#7c2d1e'; g.lineWidth = 1.8; g.stroke();
    g.beginPath(); g.moveTo(-108, 24); g.lineTo(108, 24); g.lineTo(122, 41); g.lineTo(-122, 41); g.closePath(); g.fillStyle = opts.baseColor ?? '#8f3b2a'; g.fill();
    g.fillStyle = '#d97c66'; g.fillRect(-108, 24, 216, 2.5); g.fillStyle = '#582014'; g.fillRect(-122, 39.5, 244, 2); g.restore();
  });
  drawPaperTag(c, 0, 0, 252, 52, label, { fill: opts.fill ?? '#fdf3f0', border: opts.border ?? '#a93624', textColor: opts.textColor ?? '#9b2b1a', size: 26, name: opts.name ?? label });
}

export function fitCanvasFontSize(
  g: Pick<CanvasRenderingContext2D, 'save' | 'restore' | 'font' | 'measureText'>,
  label: string, startSize: number, maxWidth: number,
  opts: { minSize?: number; weight?: number; fontStack?: string } = {},
): { size: number; width: number; fits: boolean } {
  const minSize = opts.minSize ?? 18, weight = opts.weight ?? 760, stack = opts.fontStack ?? PAPERCUT_FONT_STACK;
  const measure = (sz: number) => { g.save(); g.font = `${weight} ${sz}px ${stack}`; const width = g.measureText(label).width; g.restore(); return width; };
  let sz = startSize, w = measure(sz);
  if (w > maxWidth && w > 0) {
    sz = Math.max(minSize, Math.floor((sz * maxWidth) / w)); w = measure(sz);
    while (w > maxWidth && sz > minSize) { sz -= 1; w = measure(sz); }
  }
  return { size: sz, width: w, fits: w <= maxWidth + 0.5 };
}

export function splitBalancedCardLines(
  g: Pick<CanvasRenderingContext2D, 'save' | 'restore' | 'font' | 'measureText'>,
  label: string, availWidth: number, startSize: number, minSingleSize: number, weight: number,
): { lines: string[]; size: number; maxLineWidth: number } {
  const single = fitCanvasFontSize(g, label, startSize, availWidth, { minSize: minSingleSize, weight });
  if (single.fits) return { lines: [label], size: single.size, maxLineWidth: single.width };
  const chars = Array.from(label.trim()), mid = chars.length / 2;
  const breakAfter = /^[ ·—\-/:：，、；,;)]$/;
  const hangEnd = new Set(['的', '了', '和', '与', '或', '在', '把', '让', '是', '不', '更', '(']);
  const hangStart = new Set(['的', '了', '着', '过', '。', '，', '、', '：', '；', '！', '？', '.', ',', ':', ';', ')', '”']);
  let bestIdx = -1, bestScore = -Infinity;
  for (let i = 2; i < chars.length - 2; i++) {
    const prev = chars[i - 1], next = chars[i];
    if ((/[A-Za-z0-9']/.test(prev) && /[A-Za-z0-9']/.test(next)) || hangStart.has(next)) continue;
    const sc = -Math.abs(i - mid) * 3 + (prev === ' ' ? 45 : breakAfter.test(prev) ? 38 : 0) - (hangEnd.has(prev) ? 40 : 0);
    if (sc > bestScore) { bestScore = sc; bestIdx = i; }
  }
  if (bestIdx < 0) bestIdx = Math.max(1, Math.floor(mid));
  const l1 = chars.slice(0, bestIdx).join('').trim(), l2 = chars.slice(bestIdx).join('').trim();
  if (!l1 || !l2) { const sh = fitCanvasFontSize(g, label, minSingleSize, availWidth, { minSize: 10, weight }); return { lines: [label], size: sh.size, maxLineWidth: sh.width }; }
  const start2 = Math.min(startSize, 19);
  const sz = Math.min(fitCanvasFontSize(g, l1, start2, availWidth, { minSize: 10.5, weight }).size, fitCanvasFontSize(g, l2, start2, availWidth, { minSize: 10.5, weight }).size);
  return { lines: [l1, l2], size: sz, maxLineWidth: Math.max(fitCanvasFontSize(g, l1, sz, availWidth, { minSize: sz, weight }).width, fitCanvasFontSize(g, l2, sz, availWidth, { minSize: sz, weight }).width) };
}

export function drawFittedStageHeading(
  c: ShotContext, headingText: string,
  opts: { dark?: boolean; x?: number; y?: number; maxWidth?: number; minSize?: number; lightColor?: string; darkColor?: string; owner?: string } = {},
) {
  const baseSz = headingText.length > 44 ? 26 : headingText.length > 30 ? 29 : headingText.length > 20 ? 31 : 34;
  const fitted = fitCanvasFontSize(c.stage.g, headingText, baseSz, opts.maxWidth ?? 852, { minSize: opts.minSize ?? 17.5, weight: 800 });
  if (!c.clean) withScreenSpace(c, () => c.stage.text(headingText, opts.x ?? 672, opts.y ?? 48, fitted.size, opts.dark ? (opts.lightColor ?? '#fff3d8') : (opts.darkColor ?? '#163f3a'), { weight: 800, placement: 'screen', owner: opts.owner ?? 'heading' }));
  return fitted;
}

export function drawFittedStageNote(
  c: ShotContext, noteText: string, x: number, y: number,
  opts: { size?: number; color?: string; darkMat?: boolean; maxWidth?: number; minSize?: number; maxY?: number; weight?: number; owner?: string } = {},
) {
  const safeY = Math.min(y, opts.maxY ?? 520), weight = opts.weight ?? 760, color = opts.color ?? (opts.darkMat ? '#fff3d8' : '#163f3a');
  const fitted = fitCanvasFontSize(c.stage.g, noteText, opts.size ?? 33, opts.maxWidth ?? 1080, { minSize: opts.minSize ?? 18, weight });
  if (!c.clean) withScreenSpace(c, () => c.stage.text(noteText, x, safeY, fitted.size, color, { weight, placement: 'screen', owner: opts.owner ?? noteText }));
  return { size: fitted.size, width: fitted.width, safeY, color };
}

function _drawCardLines(c: ShotContext, lines: string[], cx: number, cy: number, sz: number, fg: string, owner: string) {
  if (lines.length === 1) c.stage.text(lines[0], cx, cy + 2, sz, fg, { weight: 760, owner });
  else { const gap = Math.round(sz * 0.68); c.stage.text(lines[0], cx, cy - gap + 1, sz, fg, { weight: 760, owner }); c.stage.text(lines[1], cx, cy + gap + 2, sz, fg, { weight: 760, owner }); }
}

export function drawFittedPillTag(
  c: ShotContext, label: string, x: number, y: number, w: number,
  opts: { fill?: string; fg?: string; at?: number; padX?: number; minSize?: number; height?: number; maxWidth?: number } = {},
) {
  const at = opts.at ?? 0; if (at > 0 && c.t < at) return null;
  const maxCardW = opts.maxWidth ?? (x >= 970 ? 396 : x > 700 ? 576 : x < 560 ? 670 : 840), padX = opts.padX ?? 48, minSingle = opts.minSize ?? 17;
  const baseSz = label.length > 22 ? 23 : label.length > 16 ? 25 : label.length > 13 ? 28 : 30;
  const probe = fitCanvasFontSize(c.stage.g, label, baseSz, maxCardW - padX, { minSize: minSingle, weight: 760 });
  const autoW = probe.fits ? Math.min(maxCardW, Math.max(w, Math.ceil(probe.width + padX))) : maxCardW;
  const layout = splitBalancedCardLines(c.stage.g, label, Math.max(120, autoW - padX), baseSz, minSingle, 760);
  const cardH = layout.lines.length > 1 ? Math.max(opts.height ?? 62, 78) : (opts.height ?? 62);
  const safeX = Math.min(Math.max(x, autoW / 2 + 82), 1198 - autoW / 2), safeY = Math.min(y, 494);
  const p = at > 0 ? springEase(Math.min(1, (c.t - at) * 2.2), 110, 18) : 1;
  _contactShadow(c.stage.g, safeX, safeY + cardH * 0.53, autoW * 0.42, 8, 0.24);
  c.stage.paper({ x: safeX, y: safeY, w: autoW * (0.94 + 0.06 * p), h: cardH, rotation: 0, color: opts.fill ?? '#f7ebd2', lift: 4, seed: Math.round(safeX + safeY) });
  if (!c.clean) _drawCardLines(c, layout.lines, safeX, safeY, layout.size, opts.fg ?? '#163f3a', label);
  return { width: autoW, safeX, safeY, fontSize: layout.size, lines: layout.lines };
}

export function drawFittedChecklistCard(
  c: ShotContext, badge: string, label: string, x: number, y: number, w: number,
  opts: { accent?: string; fill?: string; fg?: string; at?: number; badgeReserve?: number; minSize?: number; maxWidth?: number } = {},
) {
  const at = opts.at ?? 0; if (at > 0 && c.t < at) return null;
  const maxCardW = opts.maxWidth ?? (x > 700 ? 560 : 760), reserve = opts.badgeReserve ?? 90, minSingle = opts.minSize ?? 17;
  const baseSz = label.length > 22 ? 22 : label.length > 16 ? 24 : label.length > 14 ? 26 : 28;
  const probe = fitCanvasFontSize(c.stage.g, label, baseSz, maxCardW - reserve, { minSize: minSingle, weight: 760 });
  const autoW = probe.fits ? Math.min(maxCardW, Math.max(w, Math.ceil(probe.width + reserve))) : maxCardW;
  const layout = splitBalancedCardLines(c.stage.g, label, Math.max(140, autoW - reserve), baseSz, minSingle, 760);
  const cardH = layout.lines.length > 1 ? 80 : 66;
  const safeX = Math.min(Math.max(x, autoW / 2 + 82), 1198 - autoW / 2), safeY = Math.min(y, 492);
  const settled = landPose(c.t, at, { x: safeX - 20, y: safeY - 14 }, { x: safeX, y: safeY }, { lift: 6, preset: SPRING.snappy });
  const breath = shotBreath(c.t, c.beat, autoW, { ampY: 1.4, ampRot: 0.002 }), cy = Math.min(settled.y + breath.dy, 494);
  _contactShadow(c.stage.g, settled.x, cy + cardH * 0.53, autoW * 0.44, 9, 0.27);
  c.stage.paper({ x: settled.x, y: cy, w: autoW, h: cardH, rotation: breath.rotation, color: opts.fill ?? '#f8ebd3', lift: 4, seed: Math.round(settled.x + cy) });
  const bx = settled.x - autoW / 2 + 34; circle(c, bx, cy, 19, opts.accent ?? '#82b3a5', '#fff5de');
  if (!c.clean) {
    c.stage.text(badge, bx, cy + 1.5, badge.length >= 3 ? 13 : badge.length === 2 ? 15.5 : 19.5, '#fff7e2', { weight: 800, owner: badge + label });
    _drawCardLines(c, layout.lines, settled.x + 23, cy, layout.size, opts.fg ?? '#163f3a', label);
  }
  return { width: autoW, x: settled.x, y: cy, fontSize: layout.size, lines: layout.lines };
}

type BlendLayer = { canvas: CanvasImageSource; ctx: CanvasRenderingContext2D };
const _revealSurfaces = new Map<string, BlendLayer>();
function _getRevealBlendSurface(w: number, h: number, factory?: (w: number, h: number) => BlendLayer): BlendLayer {
  if (factory) return factory(w, h);
  const key = `${w}:${h}`; let entry = _revealSurfaces.get(key);
  if (!entry) {
    if (typeof document !== 'undefined' && typeof document.createElement === 'function') { const cv = document.createElement('canvas'); cv.width = w; cv.height = h; entry = { canvas: cv, ctx: cv.getContext('2d')! }; }
    else if (typeof OffscreenCanvas !== 'undefined') { const cv = new OffscreenCanvas(w, h); entry = { canvas: cv as unknown as CanvasImageSource, ctx: cv.getContext('2d') as unknown as CanvasRenderingContext2D }; }
    else throw Error('缺少可用 2D 混合画布上下文');
    _revealSurfaces.set(key, entry);
  }
  return entry;
}

export type AspectRevealOptions = { sec?: number; maxH?: number; maxBottom?: number; maxAspectDiff?: number; onMismatch?: 'throw' | 'side_by_side'; sideGap?: number; createSurface?: (w: number, h: number) => BlendLayer };
export type AspectRevealResult = { mode: 'reveal' | 'side_by_side'; targetW: number; targetH: number; effW: number; h: number; q: number };

export function drawAspectMatchedReveal(c: ShotContext, a: string, b: string, x: number, y: number, w: number, at: number, opts: AspectRevealOptions = {}): AspectRevealResult {
  const p = phase(c.t, at, at + (opts.sec ?? 1.1)), q = p * p * (3 - 2 * p), s = c.stage, im = s.images[a], other = s.images[b];
  if (!im || !other) throw Error(`叠化素材缺失: ${a} vs ${b}`);
  if (Math.abs(im.width / im.height - other.width / other.height) > (opts.maxAspectDiff ?? 0.05)) {
    if ((opts.onMismatch ?? 'throw') !== 'side_by_side') throw Error(`叠化外框宽高比不一致: ${a} vs ${b}`);
    const slotW = Math.max(140, Math.min(w * 0.78, 250)), slotMaxH = Math.min(opts.maxH ?? 324, 248);
    const scA = Math.min(slotW / im.width, slotMaxH / im.height), scB = Math.min(slotW / other.width, slotMaxH / other.height);
    const wA = im.width * scA, hA = im.height * scA, wB = other.width * scB, hB = other.height * scB, totalW = wA + (opts.sideGap ?? 26) + wB, maxH = Math.max(hA, hB);
    const scx = Math.min(Math.max(x, totalW / 2 + 36), 1244 - totalW / 2), effY = Math.min(y, (opts.maxBottom ?? 454) - maxH / 2);
    const lx = scx - totalW / 2 + wA / 2, rx = scx + totalW / 2 - wB / 2, qSc = 0.94 + 0.06 * q;
    s.g.save(); s.shadow(2); s.g.globalAlpha = 1; s.g.drawImage(im, lx - wA / 2, effY - hA / 2, wA, hA);
    s.g.globalAlpha = 0.35 + 0.65 * q; s.g.drawImage(other, rx - (wB * qSc) / 2, effY - (hB * qSc) / 2, wB * qSc, hB * qSc); s.g.restore();
    s.bounds({ x: lx - wA / 2, y: effY - hA / 2, w: wA, h: hA, name: a }); s.bounds({ x: rx - wB / 2, y: effY - hB / 2, w: wB, h: hB, name: b });
    return { mode: 'side_by_side', targetW: Math.round(totalW), targetH: Math.round(maxH), effW: totalW, h: maxH, q };
  }
  const tW = Math.max(im.width, other.width), tH = Math.max(im.height, other.height), maxH = opts.maxH ?? 324;
  const effW = (w * tH) / tW > maxH ? (maxH * tW) / tH : w, h = (effW * tH) / tW, effY = Math.min(y, (opts.maxBottom ?? 454) - h / 2);
  const { canvas: layer, ctx: l } = _getRevealBlendSurface(tW, tH, opts.createSurface);
  l.clearRect(0, 0, tW, tH); l.globalCompositeOperation = 'source-over'; l.globalAlpha = 1 - q; l.drawImage(im, 0, 0, tW, tH);
  l.globalCompositeOperation = 'lighter'; l.globalAlpha = q; l.drawImage(other, 0, 0, tW, tH);
  s.g.save(); s.g.translate(x - effW / 2, effY - h / 2); s.shadow(2); s.g.drawImage(layer, 0, 0, effW, h); s.g.restore();
  s.bounds({ x: x - effW / 2, y: effY - h / 2, w: effW, h, name: q < 0.5 ? a : b });
  return { mode: 'reveal', targetW: tW, targetH: tH, effW, h, q };
}

export const drawAdaptiveRevealOrCompare = (c: ShotContext, a: string, b: string, x: number, y: number, w: number, at: number, opts: Omit<AspectRevealOptions, 'onMismatch'> = {}) =>
  drawAspectMatchedReveal(c, a, b, x, y, w, at, { ...opts, onMismatch: 'side_by_side' });

export type EvidenceDossierItem = { idxLabel?: string; citation: string; detail?: string };
export type EvidenceDossierOptions = { cx: number; cy?: number; w?: number; h?: number; headerTitle?: string; sealLabel?: string; accentAsset?: string; items: EvidenceDossierItem[] };

export function drawEvidenceDossierCard(c: ShotContext, opts: EvidenceDossierOptions) {
  const w = Math.min(820, Math.max(540, opts.w ?? 684)), h = Math.min(344, Math.max(268, opts.h ?? 316));
  const safeCx = Math.min(Math.max(opts.cx, w / 2 + 82), 1198 - w / 2), safeCy = Math.min(Math.max(opts.cy ?? 306, h / 2 + 114), 516 - h / 2);
  const settled = landPose(c.t, 0.04, { x: safeCx, y: safeCy - 34 }, { x: safeCx, y: safeCy }, { lift: 9, preset: SPRING.heavy });
  const breath = shotBreath(c.t, c.beat, w, { ampY: 1.6, ampRot: 0.0022 }), cx = settled.x, cy = settled.y + breath.dy, hw = w / 2, hh = h / 2;
  _contactShadow(c.stage.g, cx + 4, cy + hh + 10, w * 0.46, 13, 0.34);
  const g = c.stage.g, sealX = hw - 60, hdrY = -hh + 38, sealY = hdrY + 2;
  g.save(); g.translate(cx, cy); g.rotate(breath.rotation);
  drawStackedCard(c, w, h, '片尾循证文献档案卡', { backColor: '#1a5046', midColor: '#dfc48e', faceColor: '#fbf6e9', borderColor: '#c8b186', radius: 18, seed: 617, tape: false });
  _untracked(c, () => {
    const accIm = opts.accentAsset ? c.stage.images[opts.accentAsset] : undefined;
    if (accIm) {
      const sc = Math.min(56 / Math.max(1, accIm.width), 56 / Math.max(1, accIm.height));
      g.save(); g.globalAlpha = 0.92; _setShadow(g, 'rgba(32,22,12,0.22)', 6, 0, 2); g.drawImage(accIm, -hw + 22, -hh + 16, accIm.width * sc, accIm.height * sc); g.restore();
    }
    const claspP = springEase(_clamp01((c.t - 0.16) * 2.4), 130, 17);
    g.save(); g.translate(0, -hh - 2 - (1 - claspP) * 12); _setShadow(g, 'rgba(36,24,10,0.26)', 7, 0, 3);
    const bg = g.createLinearGradient(0, -12, 0, 12); bg.addColorStop(0, '#ebd08e'); bg.addColorStop(0.55, '#c79b4b'); bg.addColorStop(1, '#9c742f');
    _rrFill(g, -76, -12, 152, 24, 8, bg as unknown as string); g.shadowColor = 'transparent'; g.strokeStyle = '#fff4d6'; g.lineWidth = 1.4; g.stroke();
    circle(c, -56, 0, 3.6, '#6c4e1d', '#f9e8bc'); circle(c, 56, 0, 3.6, '#6c4e1d', '#f9e8bc'); g.restore();

    const hdrLeft = accIm ? -hw + 84 : -hw + 26, hdrW = Math.max(200, hw - 118 - hdrLeft);
    _rrFill(g, hdrLeft, hdrY - 17, hdrW, 34, 9, '#174b42', '#dec082', 1.5);
    if (!c.clean) {
      const ht = opts.headerTitle ?? '核心循证指南与原始文献档案', hf = fitCanvasFontSize(g, ht, 17, hdrW - 26, { minSize: 13, weight: 780 });
      g.font = `780 ${hf.size}px ${PAPERCUT_FONT_STACK}`; g.fillStyle = '#fbf3df'; g.textAlign = 'left'; g.textBaseline = 'middle'; g.fillText(ht, hdrLeft + 14, hdrY + 0.5);
    }

    const items = (opts.items || []).slice(0, 3), stripW = w - 52, stripH = items.length <= 2 ? 78 : 66, gapY = items.length <= 2 ? 14 : 10, citStack = `"Avenir Next",${PAPERCUT_FONT_STACK}`;
    const wrapLines = (src: string, fontStr: string, maxW: number, maxLines: number) => {
      g.font = fontStr; const sp = src.includes(' '), toks = sp ? src.split(/\s+/) : Array.from(src), sep = sp ? ' ' : '', out: string[] = [];
      let cur = '', overflowed = false;
      for (const tk of toks) {
        const cand = cur ? `${cur}${sep}${tk}` : tk;
        if (g.measureText(cand).width <= maxW || !cur) cur = cand;
        else { out.push(cur); cur = tk; if (out.length >= maxLines) { overflowed = true; cur = ''; break; } }
      }
      if (cur) out.push(cur);
      if (overflowed || (out.length && g.measureText(out[out.length - 1]).width > maxW)) {
        let last = out[out.length - 1] || ''; if (overflowed && last && !last.endsWith('…')) last += '…';
        while (last.length > 4 && g.measureText(last).width > maxW) last = `${last.replace(/…$/, '').slice(0, -1).trimEnd()}…`;
        out[out.length - 1] = last;
      }
      return { lines: out.slice(0, maxLines), overflowed };
    };
    items.forEach((item, idx) => {
      const enterAt = 0.24 + idx * 0.26, rawP = _clamp01((c.t - enterAt) * 2.1); if (rawP <= 0.01) return;
      const p = springEase(rawP, 118, 18), sy = -hh + 96 + idx * (stripH + gapY) + (1 - p) * 18;
      g.save(); g.translate((1 - p) * -22, sy); g.globalAlpha = Math.min(1, rawP * 1.45);
      _setShadow(g, 'rgba(36,26,14,0.14)', 6, 0, 2.5); _rrFill(g, -stripW / 2, -stripH / 2, stripW, stripH, 11, idx % 2 === 0 ? '#fffcf4' : '#f5eedc');
      g.shadowColor = 'transparent'; g.strokeStyle = '#d8c7a4'; g.lineWidth = 1.6; g.stroke();
      const medX = -stripW / 2 + 28; _rrFill(g, medX - 18, -16, 36, 32, 8, '#185549', '#e5c57f', 1.3);
      if (!c.clean) {
        g.font = `800 15px ${citStack}`; g.fillStyle = '#f9e7bc'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(item.idxLabel || `[${idx + 1}]`, medX, 0.5);
        const tl = -stripW / 2 + 58, availW = stripW - 84;
        g.save(); roundRectPath(g, -stripW / 2 + 2, -stripH / 2 + 2, stripW - 4, stripH - 4, 10); g.clip();
        g.fillStyle = '#122c27'; g.textAlign = 'left'; g.textBaseline = 'middle';
        if (!item.detail?.trim()) {
          const one = fitCanvasFontSize(g, item.citation, 16.5, availW, { minSize: 13.5, weight: 760, fontStack: citStack });
          g.font = `760 ${one.size}px ${citStack}`;
          if (one.fits && one.size >= 14.5 && g.measureText(item.citation).width <= availW) g.fillText(item.citation, tl, -1);
          else {
            const maxL = items.length <= 2 ? 3 : 2; let cSz = 12, cLines: string[] = [];
            for (const sz of [14, 13.5, 13, 12.5, 12]) { const res = wrapLines(item.citation, `740 ${sz}px ${citStack}`, availW, maxL); cSz = sz; cLines = res.lines; if (!res.overflowed && res.lines.every((ln) => g.measureText(ln).width <= availW + 0.5)) break; }
            g.font = `740 ${cSz}px ${citStack}`; const step = cSz + 4.5, by0 = -1 - ((cLines.length - 1) * step) / 2;
            cLines.forEach((ln, li) => g.fillText(ln, tl, by0 + li * step));
          }
        } else {
          const cf = fitCanvasFontSize(g, item.citation, 16.5, availW, { minSize: 11.5, weight: 760, fontStack: citStack });
          g.font = `760 ${cf.size}px ${citStack}`; g.fillText(g.measureText(item.citation).width <= availW ? item.citation : wrapLines(item.citation, `760 ${cf.size}px ${citStack}`, availW, 1).lines[0] || item.citation, tl, -10);
          const ds = item.detail.trim(), df = fitCanvasFontSize(g, ds, 13.5, availW, { minSize: 10.5, weight: 620, fontStack: citStack });
          g.font = `620 ${df.size}px ${citStack}`; g.fillStyle = '#48615b'; g.fillText(g.measureText(ds).width <= availW ? ds : wrapLines(ds, `620 ${df.size}px ${citStack}`, availW, 1).lines[0] || ds, tl, 12);
        }
        g.restore();
      }
      const ruleP = _clamp01((c.t - (enterAt + 0.32)) * 0.72);
      if (ruleP > 0.02) {
        g.strokeStyle = 'rgba(198,154,75,0.78)'; g.lineWidth = 2.1; g.lineCap = 'round';
        g.beginPath(); g.moveTo(-stripW / 2 + 58, stripH / 2 - 6); g.lineTo(-stripW / 2 + 58 + (stripW - 78) * ruleP, stripH / 2 - 6); g.stroke();
      }
      g.restore();
    });

    const sealP = springEase(_clamp01((c.t - 0.52) * 2.2), 140, 15);
    if (sealP > 0.02) {
      g.save(); g.translate(sealX, sealY); const sc = 1.24 - 0.24 * sealP; g.scale(sc, sc); g.rotate(-0.11 + (1 - sealP) * 0.14); g.globalAlpha = Math.min(1, sealP * 1.3);
      _setShadow(g, 'rgba(88,36,20,0.22)', 6, 0, 2); g.beginPath(); g.arc(0, 0, 31, 0, Math.PI * 2); g.fillStyle = '#a83e2c'; g.fill();
      g.shadowColor = 'transparent'; g.strokeStyle = '#f7e2b4'; g.lineWidth = 2; g.stroke();
      g.beginPath(); g.arc(0, 0, 25.5, 0, Math.PI * 2); g.setLineDash([3.5, 2.5]); g.strokeStyle = 'rgba(255,244,216,0.78)'; g.lineWidth = 1.2; g.stroke(); g.setLineDash([]);
      if (!c.clean) {
        const sLbl = opts.sealLabel ?? '循证核验'; g.font = `800 11.5px ${PAPERCUT_FONT_STACK}`; g.fillStyle = '#fff6e3'; g.textAlign = 'center'; g.textBaseline = 'middle';
        if (sLbl.length === 4) { g.fillText(sLbl.slice(0, 2), 0, -6.5); g.fillText(sLbl.slice(2, 4), 0, 7); } else g.fillText(sLbl, 0, 0.5);
      }
      g.restore();
    }
  });
  g.restore();
  return { centerPt: { x: cx, y: cy }, sealPt: { x: cx + sealX, y: cy + sealY } };
}
