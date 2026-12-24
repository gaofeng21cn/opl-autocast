// Data-driven reusable editorial apparatus library for `motion_editorial` v3.0.0.
// Supports `theme_tokens/v1` injection, transparent overlay mode, external chrome decoupling,
// card-level `custom_module`, compliant zero-coastline schematic route diagrams,
// fail-closed official standard map plates (with GS approval watermark), and legacy SRT bar.
import fs from 'node:fs';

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
    bevel: '#B28559',
    bevelStroke: '#7A5B3E',
    subBg: 'rgba(20, 30, 50, 0.90)',
    subBorder: 'rgba(217, 178, 114, 0.55)',
    subZh: '#FFF8EB',
    subEn: '#CBD5E1',
  },
  clinical_slate: {
    id: 'clinical_slate',
    bg0: '#F3F6F9',
    bg1: '#E2E8F0',
    grid: 'rgba(15, 23, 42, 0.055)',
    ink: '#0F172A',
    muted: '#475569',
    card: '#FFFFFF',
    cardAlt: '#EFF6FF',
    cardStroke: '#94A3B8',
    shadow: 'rgba(15, 23, 42, 0.12)',
    rule: '#0284C7',
    accent: '#0284C7',
    land: '#E2E8F0',
    landStroke: '#64748B',
    sea: '#E0F2FE',
    routeLand: '#0284C7',
    routeSea: '#0D9488',
    gold: '#0369A1',
    hilite: 'rgba(56, 189, 248, 0.28)',
    bevel: '#64748B',
    bevelStroke: '#475569',
    subBg: 'rgba(15, 23, 42, 0.92)',
    subBorder: 'rgba(56, 189, 248, 0.50)',
    subZh: '#F8FAFC',
    subEn: '#BAE6FD',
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
    bevel: '#334155',
    bevelStroke: '#1E293B',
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
    bevel: '#B28559',
    bevelStroke: '#7A5B3E',
    subBg: 'rgba(18, 14, 10, 0.86)',
    subBorder: 'rgba(201, 168, 124, 0.55)',
    subZh: '#FFF7EA',
    subEn: '#E2D3BD',
  },
};

THEMES.papercut_warm = THEMES.papercut_inset;
THEMES.midnight_cosmos = THEMES.midnight_slate;

function isDarkHex(hex) {
  const m = String(hex || '').trim().match(/^#?([0-9a-fA-F]{6})$/);
  if (!m) return false;
  const n = parseInt(m[1], 16);
  const r = (n >> 16) & 255;
  const g = (n >> 8) & 255;
  const b = n & 255;
  return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 88;
}

export function buildEditorialTheme(themeKey, themeTokens = null) {
  const resolvedKey =
    (themeTokens && typeof themeTokens.preset_id === 'string' && THEMES[themeTokens.preset_id] ? themeTokens.preset_id : null) ||
    (THEMES[themeKey] ? themeKey : (themeKey === 'dark' ? 'midnight_slate' : 'editorial_ivory'));
  const base = { ...(THEMES[resolvedKey] || THEMES.editorial_ivory) };
  if (!themeTokens || typeof themeTokens !== 'object') {
    base.font = FONT;
    base.paddingX = 52;
    return base;
  }
  const pal = themeTokens.palette && typeof themeTokens.palette === 'object' ? themeTokens.palette : {};
  const typo = themeTokens.typography && typeof themeTokens.typography === 'object' ? themeTokens.typography : {};
  const layout = themeTokens.layout && typeof themeTokens.layout === 'object' ? themeTokens.layout : {};

  if (pal.bg0) base.bg0 = pal.bg0;
  if (pal.bg1) base.bg1 = pal.bg1;
  if (pal.ink) base.ink = pal.ink;
  if (pal.muted) base.muted = pal.muted;
  if (pal.accent) {
    base.accent = pal.accent;
    base.routeLand = pal.accent;
  }
  if (pal.accent2) base.routeSea = pal.accent2;
  if (pal.alert) base.alert = pal.alert;
  if (pal.card) base.card = pal.card;
  if (pal.card_stroke) base.cardStroke = pal.card_stroke;
  if (pal.bevel) {
    base.bevel = pal.bevel;
    if (resolvedKey === 'papercut_inset' || resolvedKey === 'papercut_warm') base.rule = pal.bevel;
  }
  if (pal.bevel_stroke) base.bevelStroke = pal.bevel_stroke;
  if (pal.badge_stroke) base.subBorder = pal.badge_stroke;

  const dark = isDarkHex(base.bg0);
  if (dark) {
    base.id = 'midnight_slate';
    base.grid = 'rgba(148, 163, 184, 0.08)';
  }
  const cjk = typo.font_cjk ? `"${typo.font_cjk}"` : '"PingFang SC"';
  const latin = typo.font_latin ? `"${typo.font_latin}"` : '"Inter"';
  base.font = `${latin}, ${cjk}, "Hiragino Sans GB", "Heiti SC", sans-serif`;
  base.fontMono = typo.font_mono ? `"${typo.font_mono}", monospace` : '"JetBrains Mono", monospace';
  base.paddingX = Number.isFinite(Number(layout.padding_x)) ? Number(layout.padding_x) : 52;
  return base;
}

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

export function drawRoughArrow(ctx, rc, x1, y1, x2, y2, color, seed, p = 1, width = 3.5) {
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

export function drawHighlightSwipe(ctx, x, y, w, h, p, color) {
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

export function drawCard(ctx, rc, x, y, w, h, theme, seed, fill = null, stroke = null, strokeWidth = 2.2) {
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

export function drawPartialPolyline(ctx, pts, progress, color, width = 4.5, dash = []) {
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

export function drawTextBox(ctx, x, y, text, sub, color, bg, ink = '#FFFFFF', align = 'left', bounds = null, fontFamily = FONT) {
  ctx.save();
  ctx.font = `800 15px ${fontFamily}`;
  const w1 = ctx.measureText(text).width;
  ctx.font = `600 12px ${fontFamily}`;
  const w2 = sub ? ctx.measureText(sub).width : 0;
  const bw = Math.max(w1, w2) + 20;
  const bh = sub ? 44 : 30;
  let bx = align === 'right' ? x - bw : align === 'center' ? x - bw / 2 : x;
  let by = y - bh / 2;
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
  ctx.font = `800 15px ${fontFamily}`;
  ctx.fillText(text, bx + 10, by + 6);
  if (sub) {
    ctx.fillStyle = color;
    ctx.font = `700 12px ${fontFamily}`;
    ctx.fillText(sub, bx + 10, by + 25);
  }
  ctx.restore();
}

export function drawDeckBackground(ctx, W, H, theme, globalProgress, inset, opts = {}) {
  if (opts && opts.transparent) {
    return;
  }
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 48;
  const chromeMode = (opts && opts.chromeMode) || (inset ? 'legacy_inset' : 'standalone');
  const drawOakInset = Boolean(inset && chromeMode === 'legacy_inset');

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
  if (drawOakInset) {
    ctx.fillStyle = theme.bevel || '#B28559';
    ctx.fillRect(0, H - 12, W, 12);
    ctx.fillRect(0, 0, 12, H);
    ctx.fillRect(W - 12, 0, 12, H);
    ctx.fillRect(0, 0, W, 10);
    ctx.strokeStyle = theme.bevelStroke || '#7A5B3E';
    ctx.lineWidth = 2;
    ctx.strokeRect(12, 10, W - 24, H - 22);
    ctx.fillStyle = 'rgba(255, 253, 247, 0.94)';
    ctx.strokeStyle = theme.bevel || '#B28559';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.roundRect(W - 178, 28, 134, 34, 17);
    ctx.fill();
    ctx.stroke();
    ctx.font = `800 14px ${font}`;
    ctx.fillStyle = '#3B2C22';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(theme.badgeLabel || '科普图板', W - 111, 45);
    ctx.textAlign = 'left';
  }
  if (chromeMode !== 'external' && chromeMode !== 'none') {
    const ruleW = drawOakInset ? W - 240 : W - padX * 2;
    ctx.fillStyle = theme.rule;
    ctx.fillRect(padX, drawOakInset ? 20 : 26, ruleW, 3);
    ctx.fillStyle = theme.accent;
    ctx.fillRect(padX, drawOakInset ? 20 : 26, ruleW * clamp01(globalProgress), 3);
  }
  ctx.restore();
}

export function drawHeader(ctx, scene, theme, localT, inset) {
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52;
  const topY = inset ? 48 : 54;
  ctx.save();
  ctx.font = `800 15px ${font}`;
  ctx.fillStyle = theme.accent;
  ctx.fillText(scene.kicker || '', padX, topY);
  const hlW = Math.min(inset ? 920 : 1040, (scene.title || '').length * (inset ? 30 : 35) + 26);
  drawHighlightSwipe(ctx, padX - 4, topY + 12, hlW, 46, clamp01(localT / 0.65), theme.hilite);
  ctx.font = `900 ${inset ? 29 : 34}px ${font}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(scene.title || '', padX, topY + 46);
  ctx.restore();
}

// 1. editorial_title_hook
function renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  drawHeader(ctx, scene, theme, localT, inset);
  const cy = inset ? 300 : 335;
  const p = easeOutCubic(localT / 0.9);
  const left = scene.left_card || { big: 'CHA', sub: '陆路音' };
  const right = scene.right_card || { big: 'TEA', sub: '海路音' };
  const centerChar = scene.center_symbol || '茶';

  drawCard(ctx, rc, lerp(40, 120, p), cy - 110, 320, 220, theme, 11, theme.card, theme.routeLand, 3.5);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 72px ${font}`;
  ctx.fillStyle = theme.routeLand;
  ctx.fillText(left.big, lerp(40, 120, p) + 160, cy - 8);
  ctx.font = `800 22px ${font}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(left.sub, lerp(40, 120, p) + 160, cy + 44);
  ctx.font = `600 15px ${font}`;
  ctx.fillStyle = theme.muted;
  ctx.fillText(left.detail || '', lerp(40, 120, p) + 160, cy + 78);
  ctx.restore();

  const rx = lerp(W - 360, W - 440, p);
  drawCard(ctx, rc, rx, cy - 110, 320, 220, theme, 12, theme.card, theme.routeSea, 3.5);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 72px ${font}`;
  ctx.fillStyle = theme.routeSea;
  ctx.fillText(right.big, rx + 160, cy - 8);
  ctx.font = `800 22px ${font}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(right.sub, rx + 160, cy + 44);
  ctx.font = `600 15px ${font}`;
  ctx.fillStyle = theme.muted;
  ctx.fillText(right.detail || '', rx + 160, cy + 78);
  ctx.restore();

  drawRoughArrow(ctx, rc, 540, cy, 456, cy, theme.routeLand, 13, clamp01((localT - 0.5) / 0.7), 4);
  drawRoughArrow(ctx, rc, 740, cy, 824, cy, theme.routeSea, 16, clamp01((localT - 0.5) / 0.7), 4);
  rc.circle(W / 2, cy, 168, { seed: 19, stroke: theme.ink, strokeWidth: 3.5, fill: theme.accent, fillStyle: 'solid', roughness: 1.25 });
  ctx.save();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = `900 84px ${font}`;
  ctx.fillStyle = '#FFFDF8';
  ctx.fillText(centerChar, W / 2, cy + 4);
  ctx.restore();

  const chips = scene.chips || [];
  const chipY = inset ? 470 : 514;
  const totalW = chips.length * 168;
  chips.forEach((c, i) => {
    const cp = easeOutCubic((localT - 0.9 - i * 0.16) / 0.45);
    if (cp <= 0.02) return;
    const cx = W / 2 - totalW / 2 + i * 168 + 8;
    ctx.save();
    ctx.globalAlpha = cp;
    const chipStroke = /tea|thé|tee|teh|\bte\b/i.test(String(c)) ? theme.routeSea : theme.routeLand;
    drawCard(ctx, rc, cx, chipY + (1 - cp) * 18, 152, 42, theme, 30 + i, theme.cardAlt, chipStroke, 2);
    ctx.font = `700 16px ${font}`;
    ctx.fillStyle = theme.ink;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(c, cx + 76, chipY + 21 + (1 - cp) * 18);
    ctx.restore();
  });
}

// 2. rough_concept_flow
function renderConceptFlow(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  drawHeader(ctx, scene, theme, localT, inset);
  const cy = inset ? 286 : 326;
  const root = scene.root || { big: '荼', sub: '上古同源词根' };
  const branches = scene.branches || [];

  const rx = 92;
  drawCard(ctx, rc, rx, cy - 110, 240, 220, theme, 41, theme.card, theme.ink, 3);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.font = `900 84px ${font}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(root.big, rx + 120, cy - 4);
  ctx.font = `700 18px ${font}`;
  ctx.fillStyle = theme.accent;
  ctx.fillText(root.sub, rx + 120, cy + 58);
  if (root.note) {
    ctx.font = `600 14px ${font}`;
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
    ctx.font = `900 44px ${font}`;
    ctx.textAlign = 'left';
    ctx.fillText(b.sound || '', bx + 30 + (1 - bp) * 32, by + 60);
    ctx.fillStyle = theme.ink;
    ctx.font = `800 22px ${font}`;
    ctx.fillText(b.title || '', bx + 200 + (1 - bp) * 32, by + 48);
    ctx.fillStyle = theme.muted;
    ctx.font = `600 17px ${font}`;
    ctx.fillText(b.desc || '', bx + 200 + (1 - bp) * 32, by + 88);
    ctx.restore();
  });
}

// 3. schematic_route_map (Zero-coastline, zero-border Beck/transit-style corridor diagram)
function toneColor(theme, tone) {
  if (tone === 'sea') return theme.routeSea;
  if (tone === 'alert') return theme.alert || '#DC2626';
  if (tone === 'gold') return theme.gold;
  return theme.routeLand;
}

function drawRoundedPolyline(ctx, pts, radius = 22) {
  if (pts.length < 2) return;
  ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length - 1; i++) {
    const p0 = pts[i - 1];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const l1 = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
    const l2 = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
    const r = Math.min(radius, l1 * 0.42, l2 * 0.42);
    if (r < 2) {
      ctx.lineTo(p1[0], p1[1]);
    } else {
      ctx.arcTo(p1[0], p1[1], p2[0], p2[1], r);
    }
  }
  const last = pts[pts.length - 1];
  ctx.lineTo(last[0], last[1]);
}

function samplePolylineAt(pts, tNorm) {
  if (pts.length < 2) return pts[0] || [0, 0];
  const segLens = [];
  let total = 0;
  for (let i = 1; i < pts.length; i++) {
    const l = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    segLens.push(l);
    total += l;
  }
  const target = total * clamp01(tNorm);
  let acc = 0;
  for (let i = 0; i < segLens.length; i++) {
    if (acc + segLens[i] >= target || i === segLens.length - 1) {
      const f = segLens[i] > 0 ? clamp01((target - acc) / segLens[i]) : 0;
      return [lerp(pts[i][0], pts[i + 1][0], f), lerp(pts[i][1], pts[i + 1][1], f)];
    }
    acc += segLens[i];
  }
  return pts[pts.length - 1];
}

function normalizeLegacyGeoToSchematic(scene) {
  const routes = scene.routes || [];
  const labels = scene.labels || [];
  const allCoords = [];
  for (const rt of routes) for (const c of (rt.coords || [])) allCoords.push(c);
  for (const lb of labels) if (typeof lb.lon === 'number' && typeof lb.lat === 'number') allCoords.push([lb.lon, lb.lat]);
  let minLo = Infinity, maxLo = -Infinity, minLa = Infinity, maxLa = -Infinity;
  for (const [lo, la] of allCoords) {
    minLo = Math.min(minLo, lo); maxLo = Math.max(maxLo, lo);
    minLa = Math.min(minLa, la); maxLa = Math.max(maxLa, la);
  }
  const loSpan = Math.max(1, maxLo - minLo);
  const laSpan = Math.max(1, maxLa - minLa);
  const norm = (lo, la) => [
    0.10 + ((lo - minLo) / loSpan) * 0.80,
    0.16 + ((maxLa - la) / laSpan) * 0.68,
  ];
  return {
    corridors: routes.map((rt) => ({
      tone: rt.tone,
      start: rt.start,
      end: rt.end,
      width: rt.width,
      dashed: rt.dashed,
      points: (rt.coords || []).map(([lo, la]) => norm(lo, la)),
    })),
    nodes: labels.map((lb) => {
      const [nx, ny] = norm(lb.lon ?? 0, lb.lat ?? 0);
      return {
        x: nx,
        y: ny,
        title: lb.text || '',
        sub: lb.sub || '',
        tone: lb.tone,
        at: lb.at,
        dx: lb.dx,
        dy: lb.dy,
        align: lb.align,
      };
    }),
  };
}

function renderSchematicRouteMap(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52;
  drawHeader(ctx, scene, theme, localT, inset);
  const mx = padX;
  const my = inset ? 116 : 136;
  const mw = W - padX * 2;
  const mh = inset ? 404 : 436;
  const panelBg = theme.id === 'midnight_slate' ? '#101B30' : theme.card;
  const railGridCol = theme.id === 'midnight_slate' ? 'rgba(148,163,184,0.10)' : 'rgba(27,42,74,0.06)';
  const toXY = ([nx, ny]) => [mx + nx * mw, my + ny * mh];

  drawCard(ctx, rc, mx, my, mw, mh, theme, 80, panelBg, theme.cardStroke, 2.5);
  ctx.save();
  ctx.beginPath();
  ctx.rect(mx + 2, my + 2, mw - 4, mh - 4);
  ctx.clip();

  ctx.strokeStyle = railGridCol;
  ctx.lineWidth = 1;
  for (let gx = 1; gx < 12; gx++) {
    const px = mx + (mw * gx) / 12;
    ctx.beginPath(); ctx.moveTo(px, my); ctx.lineTo(px, my + mh); ctx.stroke();
  }
  for (let gy = 1; gy < 8; gy++) {
    const py = my + (mh * gy) / 8;
    ctx.beginPath(); ctx.moveTo(mx, py); ctx.lineTo(mx + mw, py); ctx.stroke();
  }

  const zones = scene.zones || [];
  for (let zi = 0; zi < zones.length; zi++) {
    const z = zones[zi];
    const zp = easeOutCubic((localT - Number(z.at ?? 0.1)) / 0.55);
    if (zp <= 0.02) continue;
    const zx = mx + Number(z.x ?? 0.05) * mw;
    const zy = my + Number(z.y ?? 0.08) * mh;
    const zw = Number(z.w ?? 0.30) * mw;
    const zh = Number(z.h ?? 0.30) * mh;
    const col = toneColor(theme, z.tone);
    ctx.save();
    ctx.globalAlpha = zp;
    ctx.fillStyle = z.fill || (z.tone === 'sea' ? 'rgba(3,105,161,0.08)' : z.tone === 'alert' ? 'rgba(220,38,38,0.08)' : 'rgba(194,65,12,0.08)');
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.6;
    ctx.setLineDash([7, 5]);
    ctx.beginPath();
    ctx.roundRect(zx, zy, zw, zh, 18);
    ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);
    if (z.label) {
      ctx.font = `800 13px ${font}`;
      ctx.fillStyle = col;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(z.label, zx + 14, zy + 10);
    }
    ctx.restore();
  }

  const compassLabels = scene.axis_labels || { w: '西 ←', e: '→ 东', n: '↑ 北', s: '↓ 南' };
  ctx.save();
  ctx.font = `700 12px ${font}`;
  ctx.fillStyle = theme.muted;
  ctx.globalAlpha = 0.72;
  ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
  ctx.fillText(compassLabels.w || '', mx + 14, my + mh / 2);
  ctx.textAlign = 'right';
  ctx.fillText(compassLabels.e || '', mx + mw - 14, my + mh / 2);
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  ctx.fillText(compassLabels.n || '', mx + mw / 2, my + 10);
  ctx.textBaseline = 'bottom';
  ctx.fillText(compassLabels.s || '', mx + mw / 2, my + mh - 10);
  ctx.restore();

  ctx.save();
  const badgeText = scene.diagram_badge || '抽象传播拓扑示意图（非地理疆界地图）';
  ctx.font = `700 11px ${font}`;
  const btw = ctx.measureText(badgeText).width + 18;
  ctx.fillStyle = theme.id === 'midnight_slate' ? 'rgba(15,23,42,0.82)' : 'rgba(255,253,247,0.90)';
  ctx.strokeStyle = theme.cardStroke;
  ctx.globalAlpha = 0.85;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect(mx + 14, my + mh - 32, btw, 22, 6);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = theme.muted;
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.fillText(badgeText, mx + 23, my + mh - 21);
  ctx.restore();

  const fallback = (!scene.corridors && !scene.nodes && (scene.routes || scene.labels))
    ? normalizeLegacyGeoToSchematic(scene)
    : null;
  const corridors = scene.corridors || (fallback ? fallback.corridors : []);
  const nodes = scene.nodes || (fallback ? fallback.nodes : []);

  for (const rt of corridors) {
    const pts = (rt.points || []).map(toXY);
    if (pts.length < 2) continue;
    ctx.save();
    ctx.strokeStyle = theme.id === 'midnight_slate' ? 'rgba(148,163,184,0.16)' : 'rgba(27,42,74,0.09)';
    ctx.lineWidth = (rt.width || 9) + 5;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    drawRoundedPolyline(ctx, pts, 24);
    ctx.stroke();
    ctx.restore();
  }

  for (let ri = 0; ri < corridors.length; ri++) {
    const rt = corridors[ri];
    const rStart = Number(rt.start ?? 0);
    const rEnd = Number(rt.end ?? Math.max(1.5, dur * 0.72));
    const prog = easeInOut(clamp01((localT - rStart) / Math.max(0.25, rEnd - rStart)));
    const pts = (rt.points || []).map(toXY);
    const col = toneColor(theme, rt.tone);
    const dash = rt.dashed ? [12, 8] : [];
    const lw = Number(rt.width || 9);

    if (prog > 0.01) {
      drawPartialPolyline(ctx, pts, prog, theme.id === 'midnight_slate' ? '#0D1526' : '#FFFDF8', lw + 4, []);
      const head = drawPartialPolyline(ctx, pts, prog, col, lw, dash);
      if (head && prog > 0.02 && prog < 0.99) {
        ctx.save();
        ctx.fillStyle = '#FFFFFF';
        ctx.strokeStyle = col;
        ctx.lineWidth = 3.5;
        ctx.beginPath();
        ctx.arc(head[0], head[1], 8.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        ctx.restore();
      }
      if (prog >= 0.99) {
        const cycle = ((localT - rEnd) * 0.28 + ri * 0.37) % 1;
        const pxy = samplePolylineAt(pts, cycle);
        ctx.save();
        ctx.fillStyle = col;
        ctx.globalAlpha = 0.26;
        ctx.beginPath();
        ctx.arc(pxy[0], pxy[1], 12, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 0.95;
        ctx.fillStyle = '#FFFFFF';
        ctx.beginPath();
        ctx.arc(pxy[0], pxy[1], 4.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }

    if (rt.label && prog > 0.52) {
      const lp = easeOutCubic((prog - 0.52) / 0.48);
      const mid = samplePolylineAt(pts, Number(rt.label_at ?? 0.5));
      ctx.save();
      ctx.globalAlpha = lp;
      ctx.font = `800 12px ${font}`;
      const tw = ctx.measureText(rt.label).width + 18;
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.roundRect(mid[0] - tw / 2, mid[1] - 12 + Number(rt.label_dy ?? -18), tw, 24, 12);
      ctx.fill();
      ctx.fillStyle = '#FFFFFF';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(rt.label, mid[0], mid[1] + Number(rt.label_dy ?? -18));
      ctx.restore();
    }
  }

  for (let ni = 0; ni < nodes.length; ni++) {
    const nd = nodes[ni];
    const lp = clamp01((localT - Number(nd.at ?? 0.3)) / 0.45);
    if (lp <= 0.02) continue;
    const [px, py] = toXY([nd.x, nd.y]);
    const col = toneColor(theme, nd.tone);
    const isHub = Boolean(nd.hub);
    const isHi = Boolean(nd.highlight);
    const r = isHub ? 13 : isHi ? 12 : 9;

    ctx.save();
    ctx.globalAlpha = easeOutCubic(lp);

    if (isHi || isHub) {
      const pulse = (Math.sin(localT * 3.8 + ni) + 1) * 0.5;
      ctx.save();
      ctx.strokeStyle = col;
      ctx.globalAlpha = easeOutCubic(lp) * (0.28 + pulse * 0.32);
      ctx.lineWidth = isHi ? 3.5 : 2.5;
      ctx.beginPath();
      ctx.arc(px, py, r + 6 + pulse * 9, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    const ox = Number(nd.dx ?? 18);
    const oy = Number(nd.dy ?? -34);
    ctx.strokeStyle = col;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.lineTo(px + ox, py + oy);
    ctx.stroke();

    ctx.fillStyle = isHi ? col : '#FFFFFF';
    ctx.strokeStyle = isHi ? '#FFFFFF' : col;
    ctx.lineWidth = isHub ? 4.5 : 3.5;
    ctx.beginPath();
    ctx.arc(px, py, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    if (isHub && !isHi) {
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.arc(px, py, 4.5, 0, Math.PI * 2);
      ctx.fill();
    }

    const boxBg = theme.id !== 'midnight_slate' ? 'rgba(255,253,247,0.97)' : 'rgba(15,23,42,0.94)';
    const titleStr = nd.title || nd.text || '';
    const subStr = nd.sub || '';
    drawTextBox(ctx, px + ox, py + oy, titleStr, subStr, col, boxBg, theme.ink, nd.align || 'left', { x: mx, y: my, w: mw, h: mh - 28 }, font);
    ctx.restore();
  }

  const legend = scene.legend || [];
  if (legend.length) {
    ctx.save();
    let lx = mx + mw - 18;
    const ly = my + 24;
    for (let i = legend.length - 1; i >= 0; i--) {
      const item = legend[i];
      const col = toneColor(theme, item.tone);
      ctx.font = `700 12px ${font}`;
      const tw = ctx.measureText(item.text || '').width;
      const pw = tw + 34;
      lx -= pw;
      ctx.fillStyle = theme.id === 'midnight_slate' ? 'rgba(15,23,42,0.88)' : 'rgba(255,253,247,0.92)';
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.roundRect(lx, ly - 12, pw, 24, 12);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.fillRect(lx + 9, ly - 2.5, 14, 5);
      ctx.fillStyle = theme.ink;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(item.text || '', lx + 28, ly);
      lx -= 10;
    }
    ctx.restore();
  }

  ctx.restore();

  if (scene.callout) {
    const c = scene.callout;
    const cp = easeOutCubic((localT - Number(c.at ?? 0.8)) / 0.5);
    if (cp > 0.02) {
      const cw = Number(c.w || 330);
      const ch = Number(c.h || 104);
      const cx = c.pos === 'left' ? mx + 20 : mx + mw - cw - 20;
      const cy = my + mh - ch - 20;
      const cCol = toneColor(theme, c.tone);
      ctx.save();
      ctx.globalAlpha = cp;
      drawCard(ctx, rc, cx, cy, cw, ch, theme, 99, theme.card, cCol, 2.5);
      ctx.font = `800 18px ${font}`;
      ctx.fillStyle = cCol;
      ctx.fillText(c.title || '', cx + 18, cy + 30);
      ctx.font = `600 15px ${font}`;
      ctx.fillStyle = theme.ink;
      const lines = String(c.body || '').split('\n');
      lines.forEach((ln, li) => ctx.fillText(ln, cx + 18, cy + 59 + li * 23));
      ctx.restore();
    }
  }
}

// 3b. official_standard_map (Fail-closed unmodified GS-approved base map plate)
export const GS_APPROVAL_RE = /^GS\(\d{4}\)\d+号$/;

function renderOfficialStandardMap(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52;
  const approval = String(scene.approval_number || '').trim();
  if (!GS_APPROVAL_RE.test(approval)) {
    throw new Error(`official_standard_map requires valid approval_number matching /^GS\\(\\d{4}\\)\\d+号$/, got ${JSON.stringify(approval)}`);
  }
  const mapImg = scene._loadedMapImg;
  if (!mapImg) {
    throw new Error(`official_standard_map requires a valid loaded standard_map_image file (got ${JSON.stringify(scene.standard_map_image || '')})`);
  }

  drawHeader(ctx, scene, theme, localT, inset);
  const mx = padX;
  const my = inset ? 116 : 136;
  const totalW = W - padX * 2;
  const mh = inset ? 404 : 436;
  const hasNotes = Array.isArray(scene.notes) && scene.notes.length > 0;
  const mapPaneW = hasNotes ? Math.round(totalW * 0.67) : totalW;

  drawCard(ctx, rc, mx, my, mapPaneW, mh, theme, 88, '#FFFFFF', theme.cardStroke, 2.5);
  const pad = 14;
  const innerW = mapPaneW - pad * 2;
  const innerH = mh - pad * 2 - 28;
  const scale = Math.min(innerW / mapImg.width, innerH / mapImg.height);
  const dw = mapImg.width * scale;
  const dh = mapImg.height * scale;
  const dx = mx + pad + (innerW - dw) / 2;
  const dy = my + pad + (innerH - dh) / 2;
  ctx.drawImage(mapImg, dx, dy, dw, dh);

  const attr = `官方标准底图（未裁切修改） · 审图号：${approval}`;
  ctx.save();
  ctx.font = `700 13px ${font}`;
  ctx.fillStyle = theme.cardAlt;
  ctx.fillRect(mx + 2, my + mh - 30, mapPaneW - 4, 28);
  ctx.fillStyle = theme.ink;
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  ctx.fillText(attr, mx + mapPaneW - 14, my + mh - 16);
  ctx.restore();

  if (hasNotes) {
    const nx = mx + mapPaneW + 22;
    const nw = totalW - mapPaneW - 22;
    drawCard(ctx, rc, nx, my, nw, mh, theme, 94, theme.card, theme.cardStroke, 2.2);
    ctx.save();
    ctx.font = `800 18px ${font}`;
    ctx.fillStyle = theme.accent;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    ctx.fillText(scene.notes_title || '图面导读', nx + 20, my + 20);
    let cy = my + 62;
    scene.notes.forEach((n, idx) => {
      const np = easeOutCubic((localT - idx * 0.45) / 0.45);
      if (np <= 0.02) return;
      ctx.save();
      ctx.globalAlpha = np;
      ctx.font = `800 16px ${font}`;
      ctx.fillStyle = theme.ink;
      ctx.fillText(String(n.title || n), nx + 20, cy, nw - 40);
      cy += 26;
      if (n.body) {
        ctx.font = `600 14px ${font}`;
        ctx.fillStyle = theme.muted;
        ctx.fillText(String(n.body), nx + 20, cy, nw - 40);
        cy += 26;
      }
      cy += 14;
      ctx.restore();
    });
    ctx.restore();
  }
}

// 4. d3_split_compare
function renderSplitCompare(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52;
  drawHeader(ctx, scene, theme, localT, inset);
  const topY = inset ? 124 : 148;
  const colH = inset ? 390 : 418;

  if (scene.checklist) {
    const items = scene.checklist;
    const cw = W - padX * 2;
    const rowH = Math.min(72, Math.floor((colH - 28) / Math.max(1, items.length)));
    drawCard(ctx, rc, padX, topY, cw, colH, theme, 120, theme.card, theme.cardStroke, 2.5);
    items.forEach((it, idx) => {
      const p = clamp01((localT - idx * 0.42) / 0.48);
      if (p <= 0.02) return;
      const iy = topY + 26 + idx * rowH;
      const ox = lerp(28, 0, easeOutCubic(p));
      const col = it.color || theme.accent;
      ctx.save();
      ctx.globalAlpha = easeOutCubic(p);
      rc.circle(padX + 50 + ox, iy + rowH / 2 - 4, 40, { seed: 130 + idx, stroke: col, strokeWidth: 3, fill: theme.cardAlt, fillStyle: 'solid', roughness: 1.05 });
      ctx.font = `800 18px ${font}`;
      ctx.fillStyle = col;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(it.num || `0${idx + 1}`), padX + 50 + ox, iy + rowH / 2 - 3);
      ctx.textAlign = 'left';
      ctx.font = `800 22px ${font}`;
      ctx.fillStyle = theme.ink;
      ctx.fillText(it.label || '', padX + 92 + ox, iy + rowH / 2 - 12);
      if (it.sub) {
        ctx.font = `600 17px ${font}`;
        ctx.fillStyle = theme.muted;
        ctx.fillText(it.sub, padX + 92 + ox, iy + rowH / 2 + 15);
      }
      if (it.example) {
        ctx.fillStyle = theme.cardAlt;
        ctx.strokeStyle = 'rgba(122,104,82,0.35)';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.roundRect(650 + ox, iy + rowH / 2 - 20, 320, 36, 8);
        ctx.fill();
        ctx.stroke();
        ctx.textAlign = 'left';
        ctx.font = `700 16px ${font}`;
        ctx.fillStyle = theme.ink;
        ctx.fillText(`记录示例：${it.example}`, 668 + ox, iy + rowH / 2 - 2);
      }
      if (it.tag) {
        ctx.textAlign = 'right';
        ctx.font = `800 17px ${font}`;
        ctx.fillStyle = col;
        ctx.fillText(it.tag, padX + cw - 34, iy + rowH / 2 - 2);
      }
      ctx.restore();
    });
    return;
  }

  const cols = [scene.left || {}, scene.right || {}];
  const gap = 36;
  const colW = (W - padX * 2 - gap) / 2;
  cols.forEach((colDoc, ci) => {
    const cx = padX + ci * (colW + gap);
    const toneCol = colDoc.tone === 'sea' ? theme.routeSea : theme.routeLand;
    const p = easeOutCubic((localT - ci * 0.35) / 0.65);
    ctx.save();
    ctx.globalAlpha = p;
    drawCard(ctx, rc, cx, topY + (1 - p) * 20, colW, colH, theme, 150 + ci, theme.card, toneCol, 3);
    ctx.fillStyle = toneCol;
    ctx.fillRect(cx + 2, topY + (1 - p) * 20 + 2, colW - 4, 58);
    ctx.font = `900 25px ${font}`;
    ctx.fillStyle = '#FFFFFF';
    ctx.textAlign = 'left';
    ctx.fillText(colDoc.title || '', cx + 24, topY + (1 - p) * 20 + 40);

    (colDoc.items || []).forEach((it, ii) => {
      const ip = easeOutCubic((localT - ci * 0.35 - 0.35 - ii * 0.25) / 0.4);
      const iy = topY + (1 - p) * 20 + 102 + ii * 74;
      ctx.save();
      ctx.globalAlpha = p * ip;
      const kStr = it.k || '•';
      ctx.fillStyle = toneCol;
      ctx.font = `900 18px ${font}`;
      const kw = ctx.measureText(kStr).width;
      ctx.fillText(kStr, cx + 22, iy);
      const labelX = cx + Math.max(176, Math.round(22 + kw + 24));
      ctx.fillStyle = theme.ink;
      ctx.font = `800 19px ${font}`;
      ctx.fillText(it.label || '', labelX, iy, cx + colW - labelX - 18);
      if (it.sub) {
        ctx.fillStyle = theme.muted;
        ctx.font = `600 15px ${font}`;
        ctx.fillText(it.sub, labelX, iy + 26, cx + colW - labelX - 18);
      }
      ctx.restore();
    });
    ctx.restore();
  });
}

// 5. editorial_quote_summary
function renderQuoteSummary(ctx, rc, scene, theme, W, H, localT, dur, inset) {
  const font = theme.font || FONT;
  drawHeader(ctx, scene, theme, localT, inset);
  const p = easeOutCubic(localT / 0.8);
  const cy = inset ? 304 : 344;
  drawCard(ctx, rc, 96, cy - 126, W - 192, 252, theme, 200, theme.card, theme.cardStroke, 3);
  ctx.save();
  ctx.fillStyle = theme.routeLand;
  ctx.fillRect(98, cy - 124, (W - 196) / 2, 7);
  ctx.fillStyle = theme.routeSea;
  ctx.fillRect(98 + (W - 196) / 2, cy - 124, (W - 196) / 2, 7);
  ctx.restore();
  ctx.save();
  ctx.globalAlpha = p;
  ctx.textAlign = 'center';
  ctx.font = `900 40px ${font}`;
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
      ctx.font = `800 19px ${font}`;
      ctx.fillStyle = col;
      ctx.fillText(b.text, bx + bw / 2, cy + 88);
    });
  }
  ctx.restore();
}

export function renderDeckScene(ctx, rc, scene, theme, W, H, localT, dur, inset, sdk = null) {
  const kind = scene.kind || 'editorial_title_hook';
  if (kind === 'custom_module') {
    const fn = scene._customModule && (scene._customModule.renderScene || scene._customModule.default);
    if (typeof fn !== 'function') {
      throw new Error(`custom_module scene "${scene.id || '?'}" did not load an exported renderScene(ctx, rc, scene, sdk, localT, dur) function`);
    }
    return fn(ctx, rc, scene, sdk, localT, dur);
  }
  if (kind === 'editorial_title_hook') return renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'rough_concept_flow') return renderConceptFlow(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'schematic_route_map' || kind === 'geo_route_map' || kind === 'magic_move_focus') return renderSchematicRouteMap(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'official_standard_map') return renderOfficialStandardMap(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'd3_split_compare') return renderSplitCompare(ctx, rc, scene, theme, W, H, localT, dur, inset);
  if (kind === 'editorial_quote_summary') return renderQuoteSummary(ctx, rc, scene, theme, W, H, localT, dur, inset);
  return renderTitleHook(ctx, rc, scene, theme, W, H, localT, dur, inset);
}

export function drawSubtitleBar(ctx, cues, t, theme, W, H) {
  if (!cues || cues.length === 0) return;
  const font = theme.font || FONT;
  const padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 48;
  const active = cues.find((c) => t >= c.start - 0.04 && t <= c.end + 0.08);
  if (!active) return;
  const barX = padX;
  const barW = W - padX * 2;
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
  ctx.font = `800 25px ${font}`;
  ctx.fillText(active.primary, W / 2, barY + (hasSub ? 32 : barH / 2), barW - 44);
  if (hasSub) {
    ctx.fillStyle = theme.subEn;
    ctx.font = `600 15px ${font}`;
    ctx.fillText(active.secondary, W / 2, barY + 67, barW - 48);
  }
  ctx.restore();
}
