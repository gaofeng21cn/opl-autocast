// Data-driven reusable editorial apparatus library for `motion_editorial` v2.0.0.
// Supports 6 declarative scene types, 3 color themes, and Verbatim SRT bilingual subtitle bar.
import fs from 'node:fs';
import { LAND_POLYGONS, PORTUGAL_POLYGON, createProjector } from './world_geo.mjs';

export const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", "STHeiti", sans-serif';

export const THEMES = {
  editorial_ivory: {
    id: 'editorial_ivory',
    bg0: '#F6F1E5',
    bg1: '#EAE0CC',
    grid: 'rgba(27, 42, 74, 0.065)',
    ink: '#182642',
    muted: '#4B5B76',
    card: '#FFFDF7',
    cardAlt: '#F3EBDC',
    cardStroke: '#1B2A4A',
    shadow: 'rgba(24, 38, 66, 0.14)',
    rule: '#1B2A4A',
    accent: '#D9483B',
    land: '#E5DCC8',
    landStroke: '#8A7E66',
    sea: '#DCE7EE',
    routeLand: '#C2410C',
    routeSea: '#0369A1',
    gold: '#B45309',
    hilite: 'rgba(253, 224, 71, 0.65)',
    subBg: 'rgba(20, 30, 50, 0.90)',
    subBorder: 'rgba(217, 178, 114, 0.55)',
    subZh: '#FFF8EB',
    subEn: '#CBD5E1',
  },
  midnight_slate: {
    id: 'midnight_slate',
    bg0: '#0D1526',
    bg1: '#121E36',
    grid: 'rgba(148, 163, 184, 0.08)',
    ink: '#F1F5F9',
    muted: '#CBD5E1',
    card: '#16233B',
    cardAlt: '#1D2E4D',
    cardStroke: '#475569',
    shadow: 'rgba(0, 0, 0, 0.38)',
    rule: '#60A5FA',
    accent: '#F59E0B',
    land: '#223352',
    landStroke: '#4A6185',
    sea: '#0F1A2E',
    routeLand: '#FB923C',
    routeSea: '#38BDF8',
    gold: '#FCD34D',
    hilite: 'rgba(245, 158, 11, 0.28)',
    subBg: 'rgba(8, 13, 24, 0.90)',
    subBorder: 'rgba(96, 165, 250, 0.45)',
    subZh: '#F8FAFC',
    subEn: '#93C5FD',
  },
  papercut_inset: {
    id: 'papercut_inset',
    bg0: '#F1EFE4',
    bg1: '#E3E0CE',
    grid: 'rgba(62, 74, 62, 0.065)',
    ink: '#22302B',
    muted: '#4B5D55',
    card: '#FFFDF7',
    cardAlt: '#EFECE0',
    cardStroke: '#7A6852',
    shadow: 'rgba(42, 34, 24, 0.14)',
    rule: '#B28559',
    accent: '#C2593F',
    land: '#E5DCC8',
    landStroke: '#8A7E66',
    sea: '#DCE7EE',
    routeLand: '#C2410C',
    routeSea: '#0369A1',
    gold: '#B45309',
    hilite: 'rgba(234, 179, 8, 0.34)',
    subBg: 'rgba(18, 14, 10, 0.86)',
    subBorder: 'rgba(201, 168, 124, 0.55)',
    subZh: '#FFF7EA',
    subEn: '#E2D3BD',
  },
};

export const clamp01 = (v) => Math.max(0, Math.min(1, v));
export const lerp = (a, b, t) => a + (b - a) * t;
export const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
export const easeInOut = (x) => {
  const t = clamp01(x);
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
};

export function parseSrtTimestamp(raw) {
  const m = String(raw).trim().match(/(\d+):(\d+):(\d+)[,.](\d+)/);
  if (!m) return 0;
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000;
}

export function loadSrtCues(srtPath) {
  if (!srtPath || !fs.existsSync(srtPath)) return [];
  const raw = fs.readFileSync(srtPath, 'utf8').replace(/\r\n/g, '\n');
  const cues = [];
  for (const blk of raw.split(/\n{2,}/)) {
    const lines = blk.trim().split('\n').map((l) => l.trim()).filter(Boolean);
    if (lines.length < 3) continue;
    const arrowIdx = lines.findIndex((l) => l.includes('-->'));
    if (arrowIdx < 0) continue;
    const [a, b] = lines[arrowIdx].split('-->');
    const textLines = lines.slice(arrowIdx + 1);
    cues.push({
      start: parseSrtTimestamp(a),
      end: parseSrtTimestamp(b),
      primary: textLines[0] || '',
      secondary: textLines[1] || '',
    });
  }
  return cues;
}

function drawRoughArrow(ctx, rc, x1, y1, x2, y2, color, seed, p = 1, width = 3.5) {
  const t = easeOutCubic(p);
  if (t <= 0.03) return;
  const ex = lerp(x1, x2, t);
  const ey = lerp(y1, y2, t);
  rc.line(x1, y1, ex, ey, { seed, stroke: color, strokeWidth: width, roughness: 1.15 });
  if (t > 0.72) {
    const ang = Math.atan2(y2 - y1, x2 - x1);
    const len = 13;
    rc.line(ex, ey, ex - Math.cos(ang - 0.5) * len, ey - Math.sin(ang - 0.5) * len, { seed: seed + 1, stroke: color, strokeWidth: width, roughness: 0.85 });
    rc.line(ex, ey, ex - Math.cos(ang + 0.5) * len, ey - Math.sin(ang + 0.5) * len, { seed: seed + 2, stroke: color, strokeWidth: width, roughness: 0.85 });
  }
}

function drawHighlightSwipe(ctx, x, y, w, h, p, color) {
  const pw = w * easeOutCubic(p);
  if (pw <= 1) return;
  ctx.save();
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.moveTo(x, y + 3);
  ctx.lineTo(x + pw, y);
  ctx.lineTo(x + pw - 5, y + h);
  ctx.lineTo(x + 2, y + h - 2);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function drawCard(ctx, rc, x, y, w, h, theme, seed, fill = null, stroke = null, strokeWidth = 2.2) {
  ctx.save();
  ctx.fillStyle = theme.shadow;
  ctx.fillRect(x + 6, y + 6, w, h);
  ctx.restore();
  rc.rectangle(x, y, w, h, {
    seed,
    roughness: 0.9,
    stroke: stroke || theme.cardStroke,
    strokeWidth,
    fill: fill || theme.card,
    fillStyle: 'solid',
  });
}

function drawPartialPolyline(ctx, pts, progress, color, width = 4.5, dash = []) {
  if (pts.length < 2 || progress <= 0.01) return null;
  const segLens = [];
  let total = 0;
  for (let i = 1; i < pts.length; i++) {
    const l = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    segLens.push(l);
    total += l;
  }
  const target = total * clamp01(progress);
  ctx.save();
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  if (dash.length) ctx.setLineDash(dash);
  ctx.beginPath();
  ctx.moveTo(pts[0][0], pts[0][1]);
  let acc = 0;
  let head = pts[0];
  for (let i = 0; i < segLens.length; i++) {
    if (acc + segLens[i] <= target) {
      ctx.lineTo(pts[i + 1][0], pts[i + 1][1]);
      acc += segLens[i];
      head = pts[i + 1];
    } else {
      const rem = segLens[i] > 0 ? (target - acc) / segLens[i] : 0;
      const hx = lerp(pts[i][0], pts[i + 1][0], rem);
      const hy = lerp(pts[i][1], pts[i + 1][1], rem);
      ctx.lineTo(hx, hy);
      head = [hx, hy];
      break;
    }
  }
  ctx.stroke();
  ctx.restore();
  return head;
}

function drawTextBox(ctx, x, y, text, sub, color, bg, ink = '#FFFFFF', align = 'left', bounds = null) {
  ctx.save();
  ctx.font = `800 15px ${FONT}`;
  const w1 = ctx.measureText(text).width;
  ctx.font = `600 12px ${FONT}`;
  const w2 = sub ? ctx.measureText(sub).width : 0;
  const bw = Math.max(w1, w2) + 20;
  const bh = sub ? 44 : 30;
  let bx = align === 'right' ? x - bw : align === 'center' ? x - bw / 2 : x;
  let by = y - bh / 2;
  // Auto-clamp strictly inside map viewport bounds so NO label ever clips at edges!
  if (bounds) {
    bx = Math.max(bounds.x + 12, Math.min(bounds.x + bounds.w - bw - 12, bx));
    by = Math.max(bounds.y + 12, Math.min(bounds.y + bounds.h - bh - 12, by));
  }
  ctx.fillStyle = bg;
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.roundRect(bx, by, bw, bh, 8);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = ink;
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  ctx.font = `800 15px ${FONT}`;
  ctx.fillText(text, bx + 10, by + 6);
  if (sub) {
    ctx.fillStyle = color;
    ctx.font = `700 12px ${FONT}`;
    ctx.fillText(sub, bx + 10, by + 25);
  }
  ctx.restore();
}

export function drawDeckBackground(ctx, W, H, theme, globalProgress, inset) {
  const g = ctx.createLinearGradient(0, 0, W, H);
  g.addColorStop(0, theme.bg0);
  g.addColorStop(1, theme.bg1);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, W, H);

  ctx.save();
  ctx.strokeStyle = theme.grid;
  ctx.lineWidth = 1;
  const step = 40;
  for (let x = 0; x <= W; x += step) {
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke();
  }
  for (let y = 0; y <= H; y += step) {
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
  }
  if (inset) {
    // Seamless oak bevel frame matching papercut stage (`rgb(178,133,89)` at y=556)
    ctx.fillStyle = '#B28559';
    ctx.fillRect(0, H - 12, W, 12);
    ctx.fillRect(0, 0, 12, H);
    ctx.fillRect(W - 12, 0, 12, H);
    ctx.fillRect(0, 0, W, 10);
    // Subtle corner inner trim
    ctx.strokeStyle = '#7A5B3E';
    ctx.lineWidth = 2;
    ctx.strokeRect(12, 10, W - 24, H - 22);
    // Persistent compact badge top-right for visual continuity (parameterizable via theme.badgeLabel)
    ctx.fillStyle = 'rgba(255, 253, 247, 0.94)';
    ctx.strokeStyle = '#B28559';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.roundRect(W - 178, 28, 134, 34, 17);
    ctx.fill();
    ctx.stroke();
    ctx.font = `800 14px ${FONT}`;
    ctx.fillStyle = '#3B2C22';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(theme.badgeLabel || '科普图板', W - 111, 45);
    ctx.textAlign = 'left';
  }
  ctx.fillStyle = theme.rule;
  ctx.fillRect(48, inset ? 20 : 26, inset ? W - 240 : W - 96, 3);
  ctx.fillStyle = theme.accent;
  ctx.fillRect(48, inset ? 20 : 26, (inset ? W - 240 : W - 96) * clamp01(globalProgress), 3);
  ctx.restore();
}

function drawHeader(ctx, scene, theme, localT, inset) {
  const topY = inset ? 48 : 54;
  ctx.save();
  ctx.font = `800 15px ${FONT}`;
  ctx.fillStyle = theme.accent;
  ctx.fillText(scene.kicker || '', 52, topY);
  const hlW = Math.min(inset ? 920 : 1040, (scene.title || '').length * (inset ? 30 : 35) + 26);
  drawHighlightSwipe(ctx, 48, topY + 12, hlW, 46, clamp01(localT / 0.65), theme.hilite);
  ctx.font = `900 ${inset ? 29 : 34}px ${FONT}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(scene.title || '', 52, topY + 46);
  ctx.restore();
}

// 1. editorial_title_hook
function renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  drawHeader(ctx, scene, theme, localT, inset);
  const cy = inset ? 300 : 335;
  const p = easeOutCubic(localT / 0.9);
  const left = scene.left_card || { big: 'CHA', sub: '陆路音' };
  const right = scene.right_card || { big: 'TEA', sub: '海路音' };
  const centerChar = scene.center_symbol || '茶';

  // Left card
  drawCard(ctx, rc, lerp(40, 120, p), cy - 110, 320, 220, theme, 11, theme.card, theme.routeLand, 3.5);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 72px ${FONT}`;
  ctx.fillStyle = theme.routeLand;
  ctx.fillText(left.big, lerp(40, 120, p) + 160, cy - 8);
  ctx.font = `800 22px ${FONT}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(left.sub, lerp(40, 120, p) + 160, cy + 44);
  ctx.font = `600 15px ${FONT}`;
  ctx.fillStyle = theme.muted;
  ctx.fillText(left.detail || '', lerp(40, 120, p) + 160, cy + 78);
  ctx.restore();

  // Right card
  const rx = lerp(W - 360, W - 440, p);
  drawCard(ctx, rc, rx, cy - 110, 320, 220, theme, 12, theme.card, theme.routeSea, 3.5);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 72px ${FONT}`;
  ctx.fillStyle = theme.routeSea;
  ctx.fillText(right.big, rx + 160, cy - 8);
  ctx.font = `800 22px ${FONT}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(right.sub, rx + 160, cy + 44);
  ctx.font = `600 15px ${FONT}`;
  ctx.fillStyle = theme.muted;
  ctx.fillText(right.detail || '', rx + 160, cy + 78);
  ctx.restore();

  // Center seal + arrows
  drawRoughArrow(ctx, rc, 540, cy, 456, cy, theme.routeLand, 13, clamp01((localT - 0.5) / 0.7), 4);
  drawRoughArrow(ctx, rc, 740, cy, 824, cy, theme.routeSea, 16, clamp01((localT - 0.5) / 0.7), 4);
  rc.circle(W / 2, cy, 168, { seed: 19, stroke: theme.ink, strokeWidth: 3.5, fill: theme.accent, fillStyle: 'solid', roughness: 1.25 });
  ctx.save();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = `900 84px ${FONT}`;
  ctx.fillStyle = '#FFFDF8';
  ctx.fillText(centerChar, W / 2, cy + 4);
  ctx.restore();

  // City chips along bottom above subtitle bar
  const chips = scene.chips || [];
  const chipY = inset ? 470 : 514;
  const totalW = chips.length * 168;
  chips.forEach((c, i) => {
    const cp = easeOutCubic((localT - 0.9 - i * 0.16) / 0.45);
    if (cp <= 0.02) return;
    const cx = W / 2 - totalW / 2 + i * 168 + 8;
    ctx.save();
    ctx.globalAlpha = cp;
    drawCard(ctx, rc, cx, chipY + (1 - cp) * 18, 152, 42, theme, 30 + i, theme.cardAlt, i % 2 === 0 ? theme.routeLand : theme.routeSea, 2);
    ctx.font = `700 16px ${FONT}`;
    ctx.fillStyle = theme.ink;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(c, cx + 76, chipY + 21 + (1 - cp) * 18);
    ctx.restore();
  });
}

// 2. rough_concept_flow
function renderConceptFlow(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  drawHeader(ctx, scene, theme, localT, inset);
  const cy = inset ? 286 : 326;
  const root = scene.root || { big: '荼', sub: '上古同源词根' };
  const branches = scene.branches || [];

  // Root node left
  const rx = 92;
  drawCard(ctx, rc, rx, cy - 110, 240, 220, theme, 41, theme.card, theme.ink, 3);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 84px ${FONT}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(root.big, rx + 120, cy - 4);
  ctx.font = `700 18px ${FONT}`;
  ctx.fillStyle = theme.accent;
  ctx.fillText(root.sub, rx + 120, cy + 58);
  if (root.note) {
    ctx.font = `600 14px ${FONT}`;
    ctx.fillStyle = theme.muted;
    ctx.fillText(root.note, rx + 120, cy + 86);
  }
  ctx.restore();

  branches.forEach((b, i) => {
    const bp = easeOutCubic((localT - 0.5 - i * 0.55) / 0.7);
    if (bp <= 0.02) return;
    const col = b.tone === 'sea' ? theme.routeSea : theme.routeLand;
    const by = cy - 140 + i * 168;
    const bx = 468;
    drawRoughArrow(ctx, rc, rx + 248, cy + (i === 0 ? -38 : 38), bx - 12, by + 64, col, 50 + i * 5, bp, 4);
    ctx.save();
    ctx.globalAlpha = bp;
    drawCard(ctx, rc, bx + (1 - bp) * 32, by, 720, 128, theme, 60 + i, theme.card, col, 3);
    ctx.fillStyle = col;
    ctx.font = `900 44px ${FONT}`;
    ctx.textAlign = 'left';
    ctx.fillText(b.sound || '', bx + 30 + (1 - bp) * 32, by + 60);
    ctx.fillStyle = theme.ink;
    ctx.font = `800 22px ${FONT}`;
    ctx.fillText(b.title || '', bx + 200 + (1 - bp) * 32, by + 48);
    ctx.fillStyle = theme.muted;
    ctx.font = `600 17px ${FONT}`;
    ctx.fillText(b.desc || '', bx + 200 + (1 - bp) * 32, by + 88);
    ctx.restore();
  });
}

// 3. geo_route_map
function renderGeoRouteMap(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  drawHeader(ctx, scene, theme, localT, inset);
  const mx = 52;
  const my = inset ? 116 : 138;
  const mw = W - 104;
  const mh = inset ? 404 : 434;
  const view = scene.view || 'eurasia';
  const proj = createProjector(view, mx, my, mw, mh);

  // Map sea panel
  drawCard(ctx, rc, mx, my, mw, mh, theme, 80, theme.sea, theme.cardStroke, 2.5);
  ctx.save();
  ctx.beginPath();
  ctx.rect(mx + 2, my + 2, mw - 4, mh - 4);
  ctx.clip();

  // Subtle lat/lon graticule
  ctx.strokeStyle = theme.id === 'editorial_ivory' ? 'rgba(27,42,74,0.08)' : 'rgba(148,163,184,0.08)';
  ctx.lineWidth = 1;
  for (let gx = 1; gx < 8; gx++) {
    const px = mx + (mw * gx) / 8;
    ctx.beginPath(); ctx.moveTo(px, my); ctx.lineTo(px, my + mh); ctx.stroke();
  }
  for (let gy = 1; gy < 5; gy++) {
    const py = my + (mh * gy) / 5;
    ctx.beginPath(); ctx.moveTo(mx, py); ctx.lineTo(mx + mw, py); ctx.stroke();
  }

  // Draw landmasses
  ctx.fillStyle = theme.land;
  ctx.strokeStyle = theme.landStroke;
  ctx.lineWidth = 1.6;
  for (const poly of LAND_POLYGONS) {
    ctx.beginPath();
    poly.forEach(([lo, la], idx) => {
      const [px, py] = proj(lo, la);
      if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
  }

  // Highlight Portugal when requested (clean delicate outline polygon with soft crimson tint)
  if (scene.highlight_portugal) {
    ctx.save();
    ctx.fillStyle = 'rgba(220, 38, 38, 0.72)';
    ctx.strokeStyle = '#FFFDF8';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    PORTUGAL_POLYGON.forEach(([lo, la], idx) => {
      const [px, py] = proj(lo, la);
      if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }

  // Animated routes
  const routes = scene.routes || [];
  for (const rt of routes) {
    const rStart = Number(rt.start ?? 0);
    const rEnd = Number(rt.end ?? Math.max(1.5, dur * 0.72));
    const prog = clamp01((localT - rStart) / Math.max(0.2, rEnd - rStart));
    const pts = (rt.coords || []).map(([lo, la]) => proj(lo, la));
    const col = rt.tone === 'sea' ? theme.routeSea : rt.tone === 'alert' ? '#DC2626' : theme.routeLand;
    const dash = rt.dashed ? [10, 7] : [];
    const head = drawPartialPolyline(ctx, pts, prog, col, rt.width || 5, dash);
    if (head && prog > 0.02 && prog < 0.99) {
      ctx.save();
      ctx.fillStyle = '#FFFFFF';
      ctx.strokeStyle = col;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(head[0], head[1], 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
  }

  // Timed city/word labels
  const labels = scene.labels || [];
  for (const lb of labels) {
    const lp = clamp01((localT - Number(lb.at ?? 0.3)) / 0.45);
    if (lp <= 0.02) continue;
    const [px, py] = proj(lb.lon, lb.lat);
    const col = lb.tone === 'sea' ? theme.routeSea : lb.tone === 'alert' ? '#DC2626' : theme.routeLand;
    ctx.save();
    ctx.globalAlpha = easeOutCubic(lp);
    ctx.fillStyle = col;
    ctx.beginPath();
    ctx.arc(px, py, 6, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = '#FFFFFF';
    ctx.lineWidth = 2;
    ctx.stroke();
    const ox = Number(lb.dx ?? 12);
    const oy = Number(lb.dy ?? -24);
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.lineTo(px + ox, py + oy);
    ctx.stroke();
    const boxBg = theme.id === 'editorial_ivory' || theme.id === 'papercut_inset' ? 'rgba(255,253,247,0.96)' : 'rgba(15,23,42,0.92)';
    drawTextBox(ctx, px + ox, py + oy, lb.text, lb.sub || '', col, boxBg, theme.ink, lb.align || 'left', { x: mx, y: my, w: mw, h: mh });
    ctx.restore();
  }
  ctx.restore();

  // Floating evidence callout card (if provided)
  if (scene.callout) {
    const c = scene.callout;
    const cp = easeOutCubic((localT - Number(c.at ?? 0.8)) / 0.5);
    if (cp > 0.02) {
      const cw = Number(c.w || 320);
      const ch = Number(c.h || 108);
      const cx = c.pos === 'left' ? mx + 20 : mx + mw - cw - 20;
      const cy = my + mh - ch - 20;
      ctx.save();
      ctx.globalAlpha = cp;
      drawCard(ctx, rc, cx, cy, cw, ch, theme, 99, theme.card, c.tone === 'alert' ? '#DC2626' : c.tone === 'sea' ? theme.routeSea : theme.routeLand, 2.5);
      ctx.font = `800 18px ${FONT}`;
      ctx.fillStyle = c.tone === 'alert' ? '#DC2626' : c.tone === 'sea' ? theme.routeSea : theme.routeLand;
      ctx.fillText(c.title || '', cx + 18, cy + 32);
      ctx.font = `600 15px ${FONT}`;
      ctx.fillStyle = theme.ink;
      const lines = String(c.body || '').split('\n');
      lines.forEach((ln, li) => ctx.fillText(ln, cx + 18, cy + 62 + li * 23));
      ctx.restore();
    }
  }
}

// 4. d3_split_compare (handles both 2-column compare and numbered checklist deck)
function renderSplitCompare(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  drawHeader(ctx, scene, theme, localT, inset);
  const topY = inset ? 124 : 148;
  const colH = inset ? 390 : 418;

  if (scene.checklist) {
    const items = scene.checklist;
    const cw = W - 104;
    const rowH = Math.min(72, Math.floor((colH - 28) / Math.max(1, items.length)));
    drawCard(ctx, rc, 52, topY, cw, colH, theme, 120, theme.card, theme.cardStroke, 2.5);
    items.forEach((it, idx) => {
      const p = clamp01((localT - idx * 0.42) / 0.48);
      if (p <= 0.02) return;
      const iy = topY + 26 + idx * rowH;
      const ox = lerp(28, 0, easeOutCubic(p));
      const col = it.color || theme.accent;
      ctx.save();
      ctx.globalAlpha = easeOutCubic(p);
      rc.circle(102 + ox, iy + rowH / 2 - 4, 40, { seed: 130 + idx, stroke: col, strokeWidth: 3, fill: theme.cardAlt, fillStyle: 'solid', roughness: 1.05 });
      ctx.font = `800 18px ${FONT}`;
      ctx.fillStyle = col;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(it.num || `0${idx + 1}`), 102 + ox, iy + rowH / 2 - 3);
      ctx.textAlign = 'left';
      ctx.font = `800 22px ${FONT}`;
      ctx.fillStyle = theme.ink;
      ctx.fillText(it.label || '', 144 + ox, iy + rowH / 2 - 12);
      if (it.sub) {
        ctx.font = `600 17px ${FONT}`;
        ctx.fillStyle = theme.muted;
        ctx.fillText(it.sub, 144 + ox, iy + rowH / 2 + 15);
      }
      if (it.example) {
        // Middle-right filled example pill eliminating empty center whitespace!
        ctx.fillStyle = theme.cardAlt;
        ctx.strokeStyle = 'rgba(122,104,82,0.35)';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.roundRect(650 + ox, iy + rowH / 2 - 20, 320, 36, 8);
        ctx.fill();
        ctx.stroke();
        ctx.textAlign = 'left';
        ctx.font = `700 16px ${FONT}`;
        ctx.fillStyle = theme.ink;
        ctx.fillText(`记录示例：${it.example}`, 668 + ox, iy + rowH / 2 - 2);
      }
      if (it.tag) {
        ctx.textAlign = 'right';
        ctx.font = `800 17px ${FONT}`;
        ctx.fillStyle = col;
        ctx.fillText(it.tag, 52 + cw - 34, iy + rowH / 2 - 2);
      }
      ctx.restore();
    });
    return;
  }

  const cols = [scene.left || {}, scene.right || {}];
  const gap = 36;
  const colW = (W - 104 - gap) / 2;
  cols.forEach((colDoc, ci) => {
    const cx = 52 + ci * (colW + gap);
    const toneCol = colDoc.tone === 'sea' ? theme.routeSea : theme.routeLand;
    const p = easeOutCubic((localT - ci * 0.35) / 0.65);
    ctx.save();
    ctx.globalAlpha = p;
    drawCard(ctx, rc, cx, topY + (1 - p) * 20, colW, colH, theme, 150 + ci, theme.card, toneCol, 3);
    ctx.fillStyle = toneCol;
    ctx.fillRect(cx + 2, topY + (1 - p) * 20 + 2, colW - 4, 58);
    ctx.font = `900 25px ${FONT}`;
    ctx.fillStyle = '#FFFFFF';
    ctx.textAlign = 'left';
    ctx.fillText(colDoc.title || '', cx + 24, topY + (1 - p) * 20 + 40);

    (colDoc.items || []).forEach((it, ii) => {
      const ip = easeOutCubic((localT - ci * 0.35 - 0.35 - ii * 0.25) / 0.4);
      const iy = topY + (1 - p) * 20 + 102 + ii * 74;
      ctx.save();
      ctx.globalAlpha = p * ip;
      ctx.fillStyle = toneCol;
      ctx.font = `900 19px ${FONT}`;
      ctx.fillText(it.k || '•', cx + 22, iy);
      ctx.fillStyle = theme.ink;
      ctx.font = `800 19px ${FONT}`;
      ctx.fillText(it.label || '', cx + 166, iy);
      if (it.sub) {
        ctx.fillStyle = theme.muted;
        ctx.font = `600 15px ${FONT}`;
        ctx.fillText(it.sub, cx + 166, iy + 26);
      }
      ctx.restore();
    });
    ctx.restore();
  });
}

// 5. editorial_quote_summary
function renderQuoteSummary(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  drawHeader(ctx, scene, theme, localT, inset);
  const p = easeOutCubic(localT / 0.8);
  const cy = inset ? 304 : 344;
  drawCard(ctx, rc, 96, cy - 126, W - 192, 252, theme, 200, theme.card, theme.cardStroke, 3);
  // Subtle dual-tone top accent stripe matching both land Cha and sea Tea
  ctx.save();
  ctx.fillStyle = theme.routeLand;
  ctx.fillRect(98, cy - 124, (W - 196) / 2, 7);
  ctx.fillStyle = theme.routeSea;
  ctx.fillRect(98 + (W - 196) / 2, cy - 124, (W - 196) / 2, 7);
  ctx.restore();
  ctx.save();
  ctx.globalAlpha = p;
  ctx.textAlign = 'center';
  ctx.font = `900 40px ${FONT}`;
  ctx.fillStyle = theme.ink;
  const qLines = String(scene.quote || '').split('\n');
  qLines.forEach((ln, idx) => ctx.fillText(ln, W / 2, cy - 36 + idx * 54));

  const badges = scene.badges || [];
  if (badges.length) {
    const bw = 276;
    const total = badges.length * bw + (badges.length - 1) * 24;
    badges.forEach((b, i) => {
      const bx = W / 2 - total / 2 + i * (bw + 24);
      const col = b.tone === 'sea' ? theme.routeSea : theme.routeLand;
      drawCard(ctx, rc, bx, cy + 56, bw, 50, theme, 210 + i, theme.cardAlt, col, 2.5);
      ctx.font = `800 19px ${FONT}`;
      ctx.fillStyle = col;
      ctx.fillText(b.text, bx + bw / 2, cy + 88);
    });
  }
  ctx.restore();
}

export function renderDeckScene(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const kind = scene.kind || 'editorial_title_hook';
  if (kind === 'editorial_title_hook') return renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'rough_concept_flow') return renderConceptFlow(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'geo_route_map' || kind === 'magic_move_focus') return renderGeoRouteMap(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'd3_split_compare') return renderSplitCompare(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'editorial_quote_summary') return renderQuoteSummary(ctx, rc, scene, theme, W, H, localT, dur, inset);
  return renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset);
}

export function drawSubtitleBar(ctx, cues, t, theme, W, H) {
  if (!cues || cues.length === 0) return;
  const active = cues.find((c) => t >= c.start - 0.04 && t <= c.end + 0.08);
  if (!active) return;
  const barX = 48;
  const barW = W - 96;
  const hasSub = Boolean(active.secondary);
  const barH = hasSub ? 92 : 66;
  const barY = H - barH - 22;

  ctx.save();
  ctx.fillStyle = theme.subBg;
  ctx.strokeStyle = theme.subBorder;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.roundRect(barX, barY, barW, barH, 12);
  ctx.fill();
  ctx.stroke();

  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillStyle = theme.subZh;
  ctx.font = `800 25px ${FONT}`;
  ctx.fillText(active.primary, W / 2, barY + (hasSub ? 32 : barH / 2), barW - 44);
  if (hasSub) {
    ctx.fillStyle = theme.subEn;
    ctx.font = `600 15px ${FONT}`;
    ctx.fillText(active.secondary, W / 2, barY + 67, barW - 48);
  }
  ctx.restore();
}
