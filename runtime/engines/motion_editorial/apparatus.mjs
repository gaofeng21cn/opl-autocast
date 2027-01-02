// Data-driven editorial apparatus library for `motion_editorial` v3.0.0.
import fs from 'node:fs';

export const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", "STHeiti", sans-serif';
export const GS_APPROVAL_RE = /^GS\(\d{4}\)\d+号$/;

const _mkTheme = (id, o) => ({ id, bg0: '#F6F1E5', bg1: '#EAE0CC', grid: 'rgba(27,42,74,0.065)', ink: '#182642', muted: '#4B5B76', card: '#FFFDF7', cardAlt: '#F3EBDC', cardStroke: '#1B2A4A', shadow: 'rgba(24,38,66,0.14)', rule: '#1B2A4A', accent: '#D9483B', land: '#E5DCC8', landStroke: '#8A7E66', sea: '#DCE7EE', routeLand: '#C2410C', routeSea: '#0369A1', gold: '#B45309', hilite: 'rgba(253,224,71,0.65)', bevel: '#B28559', bevelStroke: '#7A5B3E', subBg: 'rgba(20,30,50,0.90)', subBorder: 'rgba(217,178,114,0.55)', subZh: '#FFF8EB', subEn: '#CBD5E1', ...o });
export const THEMES = {
  editorial_ivory: _mkTheme('editorial_ivory', {}),
  clinical_slate: _mkTheme('clinical_slate', { bg0: '#F3F6F9', bg1: '#E2E8F0', grid: 'rgba(15,23,42,0.055)', ink: '#0F172A', muted: '#475569', card: '#FFFFFF', cardAlt: '#EFF6FF', cardStroke: '#94A3B8', shadow: 'rgba(15,23,42,0.12)', rule: '#0284C7', accent: '#0284C7', land: '#E2E8F0', landStroke: '#64748B', sea: '#E0F2FE', routeLand: '#0284C7', routeSea: '#0D9488', gold: '#0369A1', hilite: 'rgba(56,189,248,0.28)', bevel: '#64748B', bevelStroke: '#475569', subBg: 'rgba(15,23,42,0.92)', subBorder: 'rgba(56,189,248,0.50)', subZh: '#F8FAFC', subEn: '#BAE6FD' }),
  midnight_slate: _mkTheme('midnight_slate', { bg0: '#0D1526', bg1: '#121E36', grid: 'rgba(148,163,184,0.08)', ink: '#F1F5F9', muted: '#CBD5E1', card: '#16233B', cardAlt: '#1D2E4D', cardStroke: '#475569', shadow: 'rgba(0,0,0,0.38)', rule: '#60A5FA', accent: '#F59E0B', land: '#223352', landStroke: '#4A6185', sea: '#0F1A2E', routeLand: '#FB923C', routeSea: '#38BDF8', gold: '#FCD34D', hilite: 'rgba(245,158,11,0.28)', bevel: '#334155', bevelStroke: '#1E293B', subBg: 'rgba(8,13,24,0.90)', subBorder: 'rgba(96,165,250,0.45)', subZh: '#F8FAFC', subEn: '#93C5FD' }),
  papercut_inset: _mkTheme('papercut_inset', { bg0: '#F1EFE4', bg1: '#E3E0CE', grid: 'rgba(62,74,62,0.065)', ink: '#22302B', muted: '#4B5D55', cardAlt: '#EFECE0', cardStroke: '#7A6852', shadow: 'rgba(42,34,24,0.14)', rule: '#B28559', accent: '#C2593F', hilite: 'rgba(234,179,8,0.34)', subBg: 'rgba(18,14,10,0.86)', subBorder: 'rgba(201,168,124,0.55)', subZh: '#FFF7EA', subEn: '#E2D3BD' }),
};
THEMES.papercut_warm = THEMES.papercut_inset; THEMES.midnight_cosmos = THEMES.midnight_slate;

const isDarkHex = (hex) => { const m = String(hex || '').trim().match(/^#?([0-9a-fA-F]{6})$/); if (!m) return false; const n = parseInt(m[1], 16); return (0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) < 88; };
export const clamp01 = (v) => Math.max(0, Math.min(1, v));
export const lerp = (a, b, t) => a + (b - a) * t;
export const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
export const easeInOut = (x) => { const t = clamp01(x); return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; };
const toneColor = (theme, tone) => (tone === 'sea' ? theme.routeSea : tone === 'alert' ? (theme.alert || '#DC2626') : tone === 'gold' ? theme.gold : theme.routeLand);

export function buildEditorialTheme(themeKey, tt = null) {
  const rk = (tt && THEMES[tt.preset_id] ? tt.preset_id : null) || (THEMES[themeKey] ? themeKey : (themeKey === 'dark' ? 'midnight_slate' : 'editorial_ivory'));
  const base = { ...(THEMES[rk] || THEMES.editorial_ivory), font: FONT, paddingX: 52 };
  if (!tt || typeof tt !== 'object') return base;
  const pal = tt.palette || {}, typ = tt.typography || {}, lay = tt.layout || {};
  for (const [pk, tk] of [['bg0', 'bg0'], ['bg1', 'bg1'], ['ink', 'ink'], ['muted', 'muted'], ['accent', 'accent'], ['accent2', 'routeSea'], ['alert', 'alert'], ['card', 'card'], ['card_stroke', 'cardStroke'], ['bevel', 'bevel'], ['bevel_stroke', 'bevelStroke'], ['badge_stroke', 'subBorder']]) if (pal[pk]) base[tk] = pal[pk];
  if (pal.accent) base.routeLand = pal.accent;
  if (pal.bevel && (rk === 'papercut_inset' || rk === 'papercut_warm')) base.rule = pal.bevel;
  if (isDarkHex(base.bg0)) { base.id = 'midnight_slate'; base.grid = 'rgba(148,163,184,0.08)'; }
  base.font = `${typ.font_latin ? `"${typ.font_latin}"` : '"Inter"'}, ${typ.font_cjk ? `"${typ.font_cjk}"` : '"PingFang SC"'}, "Hiragino Sans GB", "Heiti SC", sans-serif`;
  base.fontMono = typ.font_mono ? `"${typ.font_mono}", monospace` : '"JetBrains Mono", monospace';
  if (Number.isFinite(Number(lay.padding_x))) base.paddingX = Number(lay.padding_x);
  return base;
}

export function parseSrtTimestamp(raw) {
  const m = String(raw).trim().match(/(\d+):(\d+):(\d+)[,.](\d+)/);
  return m ? Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000 : 0;
}

export function loadSrtCues(srtPath) {
  if (!srtPath || !fs.existsSync(srtPath)) return [];
  const cues = [];
  for (const blk of fs.readFileSync(srtPath, 'utf8').replace(/\r\n/g, '\n').split(/\n{2,}/)) {
    const ls = blk.trim().split('\n').map((l) => l.trim()).filter(Boolean);
    const ai = ls.length >= 3 ? ls.findIndex((l) => l.includes('-->')) : -1;
    if (ai < 0) continue;
    const [a, b] = ls[ai].split('-->'); const tl = ls.slice(ai + 1);
    cues.push({ start: parseSrtTimestamp(a), end: parseSrtTimestamp(b), primary: tl[0] || '', secondary: tl[1] || '' });
  }
  return cues;
}

export function drawRoughArrow(ctx, rc, x1, y1, x2, y2, color, seed, p = 1, width = 3.5) {
  const t = easeOutCubic(p); if (t <= 0.03) return;
  const ex = lerp(x1, x2, t), ey = lerp(y1, y2, t);
  rc.line(x1, y1, ex, ey, { seed, stroke: color, strokeWidth: width, roughness: 1.15 });
  if (t > 0.72) {
    const ang = Math.atan2(y2 - y1, x2 - x1);
    for (const [off, s] of [[-0.5, 1], [0.5, 2]]) rc.line(ex, ey, ex - Math.cos(ang + off) * 13, ey - Math.sin(ang + off) * 13, { seed: seed + s, stroke: color, strokeWidth: width, roughness: 0.85 });
  }
}

export function drawHighlightSwipe(ctx, x, y, w, h, p, color) {
  const pw = w * easeOutCubic(p); if (pw <= 1) return;
  ctx.save(); ctx.fillStyle = color; ctx.beginPath(); ctx.moveTo(x, y + 3); ctx.lineTo(x + pw, y); ctx.lineTo(x + pw - 5, y + h); ctx.lineTo(x + 2, y + h - 2); ctx.closePath(); ctx.fill(); ctx.restore();
}

export function drawCard(ctx, rc, x, y, w, h, theme, seed, fill = null, stroke = null, strokeWidth = 2.2) {
  ctx.save(); ctx.fillStyle = theme.shadow; ctx.fillRect(x + 6, y + 6, w, h); ctx.restore();
  rc.rectangle(x, y, w, h, { seed, roughness: 0.9, stroke: stroke || theme.cardStroke, strokeWidth, fill: fill || theme.card, fillStyle: 'solid' });
}

export function drawPartialPolyline(ctx, pts, progress, color, width = 4.5, dash = []) {
  if (pts.length < 2 || progress <= 0.01) return null;
  const lens = pts.slice(1).map((p, i) => Math.hypot(p[0] - pts[i][0], p[1] - pts[i][1]));
  const target = lens.reduce((a, b) => a + b, 0) * clamp01(progress);
  ctx.save(); ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineCap = ctx.lineJoin = 'round';
  if (dash.length) ctx.setLineDash(dash);
  ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
  let acc = 0, head = pts[0];
  for (let i = 0; i < lens.length; i++) {
    if (acc + lens[i] <= target) { ctx.lineTo(pts[i + 1][0], pts[i + 1][1]); acc += lens[i]; head = pts[i + 1]; }
    else { const r = lens[i] > 0 ? (target - acc) / lens[i] : 0; head = [lerp(pts[i][0], pts[i + 1][0], r), lerp(pts[i][1], pts[i + 1][1], r)]; ctx.lineTo(head[0], head[1]); break; }
  }
  ctx.stroke(); ctx.restore(); return head;
}

export function drawTextBox(ctx, x, y, text, sub, color, bg, ink = '#FFFFFF', align = 'left', bounds = null, fontFamily = FONT) {
  ctx.save(); ctx.font = `800 15px ${fontFamily}`; const w1 = ctx.measureText(text).width;
  ctx.font = `600 12px ${fontFamily}`; const bw = Math.max(w1, sub ? ctx.measureText(sub).width : 0) + 20, bh = sub ? 44 : 30;
  let bx = align === 'right' ? x - bw : align === 'center' ? x - bw / 2 : x, by = y - bh / 2;
  if (bounds) { bx = Math.max(bounds.x + 12, Math.min(bounds.x + bounds.w - bw - 12, bx)); by = Math.max(bounds.y + 12, Math.min(bounds.y + bounds.h - bh - 12, by)); }
  ctx.fillStyle = bg; ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath(); ctx.roundRect(bx, by, bw, bh, 8); ctx.fill(); ctx.stroke();
  ctx.fillStyle = ink; ctx.textAlign = 'left'; ctx.textBaseline = 'top'; ctx.font = `800 15px ${fontFamily}`; ctx.fillText(text, bx + 10, by + 6);
  if (sub) { ctx.fillStyle = color; ctx.font = `700 12px ${fontFamily}`; ctx.fillText(sub, bx + 10, by + 25); }
  ctx.restore();
}

export function drawDeckBackground(ctx, W, H, theme, globalProgress, inset, opts = {}) {
  if (opts?.transparent) return;
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 48;
  const cm = opts?.chromeMode || (inset ? 'legacy_inset' : 'standalone'), oak = Boolean(inset && cm === 'legacy_inset');
  const g = ctx.createLinearGradient(0, 0, W, H); g.addColorStop(0, theme.bg0); g.addColorStop(1, theme.bg1); ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
  ctx.save(); ctx.strokeStyle = theme.grid; ctx.lineWidth = 1;
  for (let x = 0; x <= W; x += 40) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke(); }
  for (let y = 0; y <= H; y += 40) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); }
  if (oak) {
    ctx.fillStyle = theme.bevel || '#B28559'; ctx.fillRect(0, H - 12, W, 12); ctx.fillRect(0, 0, 12, H); ctx.fillRect(W - 12, 0, 12, H); ctx.fillRect(0, 0, W, 10);
    ctx.strokeStyle = theme.bevelStroke || '#7A5B3E'; ctx.lineWidth = 2; ctx.strokeRect(12, 10, W - 24, H - 22);
    ctx.fillStyle = 'rgba(255,253,247,0.94)'; ctx.strokeStyle = theme.bevel || '#B28559'; ctx.beginPath(); ctx.roundRect(W - 178, 28, 134, 34, 17); ctx.fill(); ctx.stroke();
    ctx.font = `800 14px ${font}`; ctx.fillStyle = '#3B2C22'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(theme.badgeLabel || '科普图板', W - 111, 45);
  }
  if (cm !== 'external' && cm !== 'none') {
    const rw = oak ? W - 240 : W - padX * 2, ry = oak ? 20 : 26;
    ctx.fillStyle = theme.rule; ctx.fillRect(padX, ry, rw, 3); ctx.fillStyle = theme.accent; ctx.fillRect(padX, ry, rw * clamp01(globalProgress), 3);
  }
  ctx.restore();
}

export function drawHeader(ctx, scene, theme, localT, inset) {
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52, ty = inset ? 48 : 54;
  ctx.save(); ctx.font = `800 15px ${font}`; ctx.fillStyle = theme.accent; ctx.fillText(scene.kicker || '', padX, ty);
  drawHighlightSwipe(ctx, padX - 4, ty + 12, Math.min(inset ? 920 : 1040, (scene.title || '').length * (inset ? 30 : 35) + 26), 46, clamp01(localT / 0.65), theme.hilite);
  ctx.font = `900 ${inset ? 29 : 34}px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(scene.title || '', padX, ty + 46); ctx.restore();
}

function renderTitleHook(ctx, rc, scene, theme, W, H, localT, _dur, inset) {
  const font = theme.font || FONT, cy = inset ? 300 : 335, p = easeOutCubic(localT / 0.9);
  drawHeader(ctx, scene, theme, localT, inset);
  const sides = [[lerp(40, 120, p), scene.left_card || { big: 'CHA', sub: '陆路音' }, theme.routeLand, 11], [lerp(W - 360, W - 440, p), scene.right_card || { big: 'TEA', sub: '海路音' }, theme.routeSea, 12]];
  for (const [x, card, col, sd] of sides) {
    drawCard(ctx, rc, x, cy - 110, 320, 220, theme, sd, theme.card, col, 3.5);
    ctx.save(); ctx.textAlign = 'center'; ctx.font = `900 72px ${font}`; ctx.fillStyle = col; ctx.fillText(card.big, x + 160, cy - 8);
    ctx.font = `800 22px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(card.sub, x + 160, cy + 44);
    ctx.font = `600 15px ${font}`; ctx.fillStyle = theme.muted; ctx.fillText(card.detail || '', x + 160, cy + 78); ctx.restore();
  }
  drawRoughArrow(ctx, rc, 540, cy, 456, cy, theme.routeLand, 13, clamp01((localT - 0.5) / 0.7), 4);
  drawRoughArrow(ctx, rc, 740, cy, 824, cy, theme.routeSea, 16, clamp01((localT - 0.5) / 0.7), 4);
  rc.circle(W / 2, cy, 168, { seed: 19, stroke: theme.ink, strokeWidth: 3.5, fill: theme.accent, fillStyle: 'solid', roughness: 1.25 });
  ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.font = `900 84px ${font}`; ctx.fillStyle = '#FFFDF8'; ctx.fillText(scene.center_symbol || '茶', W / 2, cy + 4); ctx.restore();
  const chips = scene.chips || [], chipY = inset ? 470 : 514, tw = chips.length * 168;
  chips.forEach((c, i) => {
    const cp = easeOutCubic((localT - 0.9 - i * 0.16) / 0.45); if (cp <= 0.02) return;
    const cx = W / 2 - tw / 2 + i * 168 + 8, dy = (1 - cp) * 18;
    ctx.save(); ctx.globalAlpha = cp; drawCard(ctx, rc, cx, chipY + dy, 152, 42, theme, 30 + i, theme.cardAlt, /tea|thé|tee|teh|\bte\b/i.test(String(c)) ? theme.routeSea : theme.routeLand, 2);
    ctx.font = `700 16px ${font}`; ctx.fillStyle = theme.ink; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(c, cx + 76, chipY + 21 + dy); ctx.restore();
  });
}

function renderConceptFlow(ctx, rc, scene, theme, _W, _H, localT, _dur, inset) {
  const font = theme.font || FONT, cy = inset ? 286 : 326, root = scene.root || { big: '荼', sub: '上古同源词根' };
  drawHeader(ctx, scene, theme, localT, inset);
  drawCard(ctx, rc, 92, cy - 110, 240, 220, theme, 41, theme.card, theme.ink, 3);
  ctx.save(); ctx.textAlign = 'center'; ctx.font = `900 84px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(root.big, 212, cy - 4);
  ctx.font = `700 18px ${font}`; ctx.fillStyle = theme.accent; ctx.fillText(root.sub, 212, cy + 58);
  if (root.note) { ctx.font = `600 14px ${font}`; ctx.fillStyle = theme.muted; ctx.fillText(root.note, 212, cy + 86); } ctx.restore();
  (scene.branches || []).forEach((b, i) => {
    const bp = easeOutCubic((localT - 0.5 - i * 0.55) / 0.7); if (bp <= 0.02) return;
    const col = b.tone === 'sea' ? theme.routeSea : theme.routeLand, by = cy - 140 + i * 168, dx = (1 - bp) * 32;
    drawRoughArrow(ctx, rc, 340, cy + (i === 0 ? -38 : 38), 456, by + 64, col, 50 + i * 5, bp, 4);
    ctx.save(); ctx.globalAlpha = bp; drawCard(ctx, rc, 468 + dx, by, 720, 128, theme, 60 + i, theme.card, col, 3);
    ctx.fillStyle = col; ctx.font = `900 44px ${font}`; ctx.textAlign = 'left'; ctx.fillText(b.sound || '', 498 + dx, by + 60);
    ctx.fillStyle = theme.ink; ctx.font = `800 22px ${font}`; ctx.fillText(b.title || '', 668 + dx, by + 48);
    ctx.fillStyle = theme.muted; ctx.font = `600 17px ${font}`; ctx.fillText(b.desc || '', 668 + dx, by + 88); ctx.restore();
  });
}

function drawRoundedPolyline(ctx, pts, radius = 22) {
  if (pts.length < 2) return; ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length - 1; i++) {
    const [p0, p1, p2] = [pts[i - 1], pts[i], pts[i + 1]];
    const r = Math.min(radius, Math.hypot(p1[0] - p0[0], p1[1] - p0[1]) * 0.42, Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) * 0.42);
    r < 2 ? ctx.lineTo(p1[0], p1[1]) : ctx.arcTo(p1[0], p1[1], p2[0], p2[1], r);
  }
  ctx.lineTo(pts.at(-1)[0], pts.at(-1)[1]);
}

function samplePolylineAt(pts, tNorm) {
  if (pts.length < 2) return pts[0] || [0, 0];
  const lens = pts.slice(1).map((p, i) => Math.hypot(p[0] - pts[i][0], p[1] - pts[i][1]));
  const target = lens.reduce((a, b) => a + b, 0) * clamp01(tNorm); let acc = 0;
  for (let i = 0; i < lens.length; i++) {
    if (acc + lens[i] >= target || i === lens.length - 1) { const f = lens[i] > 0 ? clamp01((target - acc) / lens[i]) : 0; return [lerp(pts[i][0], pts[i + 1][0], f), lerp(pts[i][1], pts[i + 1][1], f)]; }
    acc += lens[i];
  }
  return pts.at(-1);
}

function normalizeLegacyGeo(scene) {
  const routes = scene.routes || [], labels = scene.labels || [];
  const all = [...routes.flatMap((r) => r.coords || []), ...labels.filter((l) => typeof l.lon === 'number' && typeof l.lat === 'number').map((l) => [l.lon, l.lat])];
  const lons = all.map((c) => c[0]), lats = all.map((c) => c[1]);
  const [minLo, loS] = [Math.min(...lons), Math.max(1, Math.max(...lons) - Math.min(...lons))], [maxLa, laS] = [Math.max(...lats), Math.max(1, Math.max(...lats) - Math.min(...lats))];
  const norm = (lo, la) => [0.10 + ((lo - minLo) / loS) * 0.80, 0.16 + ((maxLa - la) / laS) * 0.68];
  return { corridors: routes.map((r) => ({ tone: r.tone, start: r.start, end: r.end, width: r.width, dashed: r.dashed, points: (r.coords || []).map(([lo, la]) => norm(lo, la)) })), nodes: labels.map((l) => { const [x, y] = norm(l.lon ?? 0, l.lat ?? 0); return { x, y, title: l.text || '', sub: l.sub || '', tone: l.tone, at: l.at, dx: l.dx, dy: l.dy, align: l.align }; }) };
}

function renderSchematicRouteMap(ctx, rc, scene, theme, W, _H, localT, dur, inset) {
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52, mx = padX, my = inset ? 116 : 136, mw = W - padX * 2, mh = inset ? 404 : 436;
  const dark = theme.id === 'midnight_slate', toXY = ([nx, ny]) => [mx + nx * mw, my + ny * mh];
  drawHeader(ctx, scene, theme, localT, inset);
  drawCard(ctx, rc, mx, my, mw, mh, theme, 80, dark ? '#101B30' : theme.card, theme.cardStroke, 2.5);
  ctx.save(); ctx.beginPath(); ctx.rect(mx + 2, my + 2, mw - 4, mh - 4); ctx.clip();
  ctx.strokeStyle = dark ? 'rgba(148,163,184,0.10)' : 'rgba(27,42,74,0.06)'; ctx.lineWidth = 1;
  for (let gx = 1; gx < 12; gx++) { ctx.beginPath(); ctx.moveTo(mx + (mw * gx) / 12, my); ctx.lineTo(mx + (mw * gx) / 12, my + mh); ctx.stroke(); }
  for (let gy = 1; gy < 8; gy++) { ctx.beginPath(); ctx.moveTo(mx, my + (mh * gy) / 8); ctx.lineTo(mx + mw, my + (mh * gy) / 8); ctx.stroke(); }
  for (const z of scene.zones || []) {
    const zp = easeOutCubic((localT - Number(z.at ?? 0.1)) / 0.55); if (zp <= 0.02) continue;
    const [zx, zy, zw, zh, col] = [mx + (z.x ?? 0.05) * mw, my + (z.y ?? 0.08) * mh, (z.w ?? 0.30) * mw, (z.h ?? 0.30) * mh, toneColor(theme, z.tone)];
    ctx.save(); ctx.globalAlpha = zp; ctx.fillStyle = z.fill || (z.tone === 'sea' ? 'rgba(3,105,161,0.08)' : z.tone === 'alert' ? 'rgba(220,38,38,0.08)' : 'rgba(194,65,12,0.08)');
    ctx.strokeStyle = col; ctx.lineWidth = 1.6; ctx.setLineDash([7, 5]); ctx.beginPath(); ctx.roundRect(zx, zy, zw, zh, 18); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    if (z.label) { ctx.font = `800 13px ${font}`; ctx.fillStyle = col; ctx.textAlign = 'left'; ctx.textBaseline = 'top'; ctx.fillText(z.label, zx + 14, zy + 10); }
    ctx.restore();
  }
  const ax = scene.axis_labels || { w: '西 ←', e: '→ 东', n: '↑ 北', s: '↓ 南' };
  ctx.save(); ctx.font = `700 12px ${font}`; ctx.fillStyle = theme.muted; ctx.globalAlpha = 0.72;
  ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillText(ax.w || '', mx + 14, my + mh / 2); ctx.textAlign = 'right'; ctx.fillText(ax.e || '', mx + mw - 14, my + mh / 2);
  ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.fillText(ax.n || '', mx + mw / 2, my + 10); ctx.textBaseline = 'bottom'; ctx.fillText(ax.s || '', mx + mw / 2, my + mh - 10); ctx.restore();
  const bt = scene.diagram_badge || '抽象传播拓扑示意图（非地理疆界地图）';
  ctx.save(); ctx.font = `700 11px ${font}`; const btw = ctx.measureText(bt).width + 18;
  ctx.fillStyle = dark ? 'rgba(15,23,42,0.82)' : 'rgba(255,253,247,0.90)'; ctx.strokeStyle = theme.cardStroke; ctx.globalAlpha = 0.85; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.roundRect(mx + 14, my + mh - 32, btw, 22, 6); ctx.fill(); ctx.stroke(); ctx.fillStyle = theme.muted; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillText(bt, mx + 23, my + mh - 21); ctx.restore();
  const fb = (!scene.corridors && !scene.nodes && (scene.routes || scene.labels)) ? normalizeLegacyGeo(scene) : null;
  const corridors = scene.corridors || fb?.corridors || [], nodes = scene.nodes || fb?.nodes || [];
  for (const rt of corridors) { const pts = (rt.points || []).map(toXY); if (pts.length < 2) continue; ctx.save(); ctx.strokeStyle = dark ? 'rgba(148,163,184,0.16)' : 'rgba(27,42,74,0.09)'; ctx.lineWidth = (rt.width || 9) + 5; ctx.lineCap = ctx.lineJoin = 'round'; ctx.beginPath(); drawRoundedPolyline(ctx, pts, 24); ctx.stroke(); ctx.restore(); }
  corridors.forEach((rt, ri) => {
    const rs = Number(rt.start ?? 0), re = Number(rt.end ?? Math.max(1.5, dur * 0.72)), prog = easeInOut(clamp01((localT - rs) / Math.max(0.25, re - rs)));
    const pts = (rt.points || []).map(toXY), col = toneColor(theme, rt.tone), lw = Number(rt.width || 9);
    if (prog > 0.01) {
      drawPartialPolyline(ctx, pts, prog, dark ? '#0D1526' : '#FFFDF8', lw + 4, []);
      const head = drawPartialPolyline(ctx, pts, prog, col, lw, rt.dashed ? [12, 8] : []);
      if (head && prog > 0.02 && prog < 0.99) { ctx.save(); ctx.fillStyle = '#FFFFFF'; ctx.strokeStyle = col; ctx.lineWidth = 3.5; ctx.beginPath(); ctx.arc(head[0], head[1], 8.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); ctx.restore(); }
      if (prog >= 0.99) { const [px, py] = samplePolylineAt(pts, ((localT - re) * 0.28 + ri * 0.37) % 1); ctx.save(); ctx.fillStyle = col; ctx.globalAlpha = 0.26; ctx.beginPath(); ctx.arc(px, py, 12, 0, Math.PI * 2); ctx.fill(); ctx.globalAlpha = 0.95; ctx.fillStyle = '#FFFFFF'; ctx.beginPath(); ctx.arc(px, py, 4.5, 0, Math.PI * 2); ctx.fill(); ctx.restore(); }
    }
    if (rt.label && prog > 0.52) {
      const mid = samplePolylineAt(pts, Number(rt.label_at ?? 0.5)), ldy = Number(rt.label_dy ?? -18);
      ctx.save(); ctx.globalAlpha = easeOutCubic((prog - 0.52) / 0.48); ctx.font = `800 12px ${font}`; const tw = ctx.measureText(rt.label).width + 18;
      ctx.fillStyle = col; ctx.beginPath(); ctx.roundRect(mid[0] - tw / 2, mid[1] - 12 + ldy, tw, 24, 12); ctx.fill();
      ctx.fillStyle = '#FFFFFF'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(rt.label, mid[0], mid[1] + ldy); ctx.restore();
    }
  });
  nodes.forEach((nd, ni) => {
    const lp = clamp01((localT - Number(nd.at ?? 0.3)) / 0.45); if (lp <= 0.02) return;
    const [px, py] = toXY([nd.x, nd.y]), col = toneColor(theme, nd.tone), r = nd.hub ? 13 : nd.highlight ? 12 : 9, ox = Number(nd.dx ?? 18), oy = Number(nd.dy ?? -34);
    ctx.save(); ctx.globalAlpha = easeOutCubic(lp);
    if (nd.highlight || nd.hub) { const pu = (Math.sin(localT * 3.8 + ni) + 1) * 0.5; ctx.save(); ctx.strokeStyle = col; ctx.globalAlpha *= 0.28 + pu * 0.32; ctx.lineWidth = nd.highlight ? 3.5 : 2.5; ctx.beginPath(); ctx.arc(px, py, r + 6 + pu * 9, 0, Math.PI * 2); ctx.stroke(); ctx.restore(); }
    ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(px + ox, py + oy); ctx.stroke();
    ctx.fillStyle = nd.highlight ? col : '#FFFFFF'; ctx.strokeStyle = nd.highlight ? '#FFFFFF' : col; ctx.lineWidth = nd.hub ? 4.5 : 3.5; ctx.beginPath(); ctx.arc(px, py, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    if (nd.hub && !nd.highlight) { ctx.fillStyle = col; ctx.beginPath(); ctx.arc(px, py, 4.5, 0, Math.PI * 2); ctx.fill(); }
    drawTextBox(ctx, px + ox, py + oy, nd.title || nd.text || '', nd.sub || '', col, dark ? 'rgba(15,23,42,0.94)' : 'rgba(255,253,247,0.97)', theme.ink, nd.align || 'left', { x: mx, y: my, w: mw, h: mh - 28 }, font);
    ctx.restore();
  });
  let lx = mx + mw - 18;
  for (let i = (scene.legend || []).length - 1; i >= 0; i--) {
    const it = scene.legend[i], col = toneColor(theme, it.tone);
    ctx.save(); ctx.font = `700 12px ${font}`; const pw = ctx.measureText(it.text || '').width + 34; lx -= pw;
    ctx.fillStyle = dark ? 'rgba(15,23,42,0.88)' : 'rgba(255,253,247,0.92)'; ctx.strokeStyle = col; ctx.lineWidth = 1.6;
    ctx.beginPath(); ctx.roundRect(lx, my + 12, pw, 24, 12); ctx.fill(); ctx.stroke(); ctx.fillStyle = col; ctx.fillRect(lx + 9, my + 21.5, 14, 5);
    ctx.fillStyle = theme.ink; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillText(it.text || '', lx + 28, my + 24); ctx.restore(); lx -= 10;
  }
  ctx.restore();
  if (scene.callout) {
    const c = scene.callout, cp = easeOutCubic((localT - Number(c.at ?? 0.8)) / 0.5);
    if (cp > 0.02) {
      const cw = Number(c.w || 330), ch = Number(c.h || 104), cx = c.pos === 'left' ? mx + 20 : mx + mw - cw - 20, cy = my + mh - ch - 20, cc = toneColor(theme, c.tone);
      ctx.save(); ctx.globalAlpha = cp; drawCard(ctx, rc, cx, cy, cw, ch, theme, 99, theme.card, cc, 2.5);
      ctx.font = `800 18px ${font}`; ctx.fillStyle = cc; ctx.fillText(c.title || '', cx + 18, cy + 30);
      ctx.font = `600 15px ${font}`; ctx.fillStyle = theme.ink; String(c.body || '').split('\n').forEach((ln, li) => ctx.fillText(ln, cx + 18, cy + 59 + li * 23)); ctx.restore();
    }
  }
}

function renderOfficialStandardMap(ctx, rc, scene, theme, W, _H, localT, _dur, inset) {
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52, approval = String(scene.approval_number || '').trim();
  if (!GS_APPROVAL_RE.test(approval)) throw new Error(`official_standard_map requires valid approval_number matching /^GS\\(\\d{4}\\)\\d+号$/, got ${JSON.stringify(approval)}`);
  if (!scene._loadedMapImg) throw new Error(`official_standard_map requires a valid loaded standard_map_image file`);
  drawHeader(ctx, scene, theme, localT, inset);
  const mx = padX, my = inset ? 116 : 136, totW = W - padX * 2, mh = inset ? 404 : 436, hasN = Array.isArray(scene.notes) && scene.notes.length > 0, mpW = hasN ? Math.round(totW * 0.67) : totW;
  drawCard(ctx, rc, mx, my, mpW, mh, theme, 88, '#FFFFFF', theme.cardStroke, 2.5);
  const img = scene._loadedMapImg, sc = Math.min((mpW - 28) / img.width, (mh - 56) / img.height), dw = img.width * sc, dh = img.height * sc;
  ctx.drawImage(img, mx + 14 + (mpW - 28 - dw) / 2, my + 14 + (mh - 56 - dh) / 2, dw, dh);
  ctx.save(); ctx.fillStyle = theme.cardAlt; ctx.fillRect(mx + 2, my + mh - 30, mpW - 4, 28); ctx.font = `700 13px ${font}`; ctx.fillStyle = theme.ink; ctx.textAlign = 'right'; ctx.textBaseline = 'middle'; ctx.fillText(`官方标准底图（未裁切修改） · 审图号：${approval}`, mx + mpW - 14, my + mh - 16); ctx.restore();
  if (hasN) {
    const nx = mx + mpW + 22, nw = totW - mpW - 22; drawCard(ctx, rc, nx, my, nw, mh, theme, 94, theme.card, theme.cardStroke, 2.2);
    ctx.save(); ctx.font = `800 18px ${font}`; ctx.fillStyle = theme.accent; ctx.textAlign = 'left'; ctx.textBaseline = 'top'; ctx.fillText(scene.notes_title || '图面导读', nx + 20, my + 20);
    let cy = my + 62;
    scene.notes.forEach((n, i) => { const np = easeOutCubic((localT - i * 0.45) / 0.45); if (np <= 0.02) return; ctx.save(); ctx.globalAlpha = np; ctx.font = `800 16px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(String(n.title || n), nx + 20, cy, nw - 40); cy += 26; if (n.body) { ctx.font = `600 14px ${font}`; ctx.fillStyle = theme.muted; ctx.fillText(String(n.body), nx + 20, cy, nw - 40); cy += 26; } cy += 14; ctx.restore(); });
    ctx.restore();
  }
}

function renderSplitCompare(ctx, rc, scene, theme, W, _H, localT, _dur, inset) {
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 52, topY = inset ? 124 : 148, colH = inset ? 390 : 418;
  drawHeader(ctx, scene, theme, localT, inset);
  if (scene.checklist) {
    const cw = W - padX * 2, rowH = Math.min(72, Math.floor((colH - 28) / Math.max(1, scene.checklist.length)));
    drawCard(ctx, rc, padX, topY, cw, colH, theme, 120, theme.card, theme.cardStroke, 2.5);
    scene.checklist.forEach((it, idx) => {
      const p = clamp01((localT - idx * 0.42) / 0.48); if (p <= 0.02) return;
      const iy = topY + 26 + idx * rowH, ox = lerp(28, 0, easeOutCubic(p)), col = it.color || theme.accent;
      ctx.save(); ctx.globalAlpha = easeOutCubic(p); rc.circle(padX + 50 + ox, iy + rowH / 2 - 4, 40, { seed: 130 + idx, stroke: col, strokeWidth: 3, fill: theme.cardAlt, fillStyle: 'solid', roughness: 1.05 });
      ctx.font = `800 18px ${font}`; ctx.fillStyle = col; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText(String(it.num || `0${idx + 1}`), padX + 50 + ox, iy + rowH / 2 - 3);
      ctx.textAlign = 'left'; ctx.font = `800 22px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(it.label || '', padX + 92 + ox, iy + rowH / 2 - 12);
      if (it.sub) { ctx.font = `600 17px ${font}`; ctx.fillStyle = theme.muted; ctx.fillText(it.sub, padX + 92 + ox, iy + rowH / 2 + 15); }
      if (it.example) { ctx.fillStyle = theme.cardAlt; ctx.strokeStyle = 'rgba(122,104,82,0.35)'; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.roundRect(650 + ox, iy + rowH / 2 - 20, 320, 36, 8); ctx.fill(); ctx.stroke(); ctx.font = `700 16px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(`记录示例：${it.example}`, 668 + ox, iy + rowH / 2 - 2); }
      if (it.tag) { ctx.textAlign = 'right'; ctx.font = `800 17px ${font}`; ctx.fillStyle = col; ctx.fillText(it.tag, padX + cw - 34, iy + rowH / 2 - 2); }
      ctx.restore();
    }); return;
  }
  const colW = (W - padX * 2 - 36) / 2;
  [scene.left || {}, scene.right || {}].forEach((cd, ci) => {
    const cx = padX + ci * (colW + 36), tc = cd.tone === 'sea' ? theme.routeSea : theme.routeLand, p = easeOutCubic((localT - ci * 0.35) / 0.65), oy = topY + (1 - p) * 20;
    ctx.save(); ctx.globalAlpha = p; drawCard(ctx, rc, cx, oy, colW, colH, theme, 150 + ci, theme.card, tc, 3);
    ctx.fillStyle = tc; ctx.fillRect(cx + 2, oy + 2, colW - 4, 58); ctx.font = `900 25px ${font}`; ctx.fillStyle = '#FFFFFF'; ctx.textAlign = 'left'; ctx.fillText(cd.title || '', cx + 24, oy + 40);
    (cd.items || []).forEach((it, ii) => {
      const iy = oy + 102 + ii * 74, kStr = it.k || '•';
      ctx.save(); ctx.globalAlpha = p * easeOutCubic((localT - ci * 0.35 - 0.35 - ii * 0.25) / 0.4);
      ctx.fillStyle = tc; ctx.font = `900 18px ${font}`; const lx = cx + Math.max(176, Math.round(46 + ctx.measureText(kStr).width)); ctx.fillText(kStr, cx + 22, iy);
      ctx.fillStyle = theme.ink; ctx.font = `800 19px ${font}`; ctx.fillText(it.label || '', lx, iy, cx + colW - lx - 18);
      if (it.sub) { ctx.fillStyle = theme.muted; ctx.font = `600 15px ${font}`; ctx.fillText(it.sub, lx, iy + 26, cx + colW - lx - 18); }
      ctx.restore();
    }); ctx.restore();
  });
}

function renderQuoteSummary(ctx, rc, scene, theme, W, _H, localT, _dur, inset) {
  const font = theme.font || FONT, cy = inset ? 304 : 344, badges = scene.badges || [];
  drawHeader(ctx, scene, theme, localT, inset);
  drawCard(ctx, rc, 96, cy - 126, W - 192, 252, theme, 200, theme.card, theme.cardStroke, 3);
  ctx.fillStyle = theme.routeLand; ctx.fillRect(98, cy - 124, (W - 196) / 2, 7); ctx.fillStyle = theme.routeSea; ctx.fillRect(98 + (W - 196) / 2, cy - 124, (W - 196) / 2, 7);
  ctx.save(); ctx.globalAlpha = easeOutCubic(localT / 0.8); ctx.textAlign = 'center'; ctx.font = `900 40px ${font}`; ctx.fillStyle = theme.ink;
  String(scene.quote || '').split('\n').forEach((ln, i) => ctx.fillText(ln, W / 2, cy - 36 + i * 54));
  const tot = badges.length * 276 + Math.max(0, badges.length - 1) * 24;
  badges.forEach((b, i) => { const bx = W / 2 - tot / 2 + i * 300, col = b.tone === 'sea' ? theme.routeSea : theme.routeLand; drawCard(ctx, rc, bx, cy + 56, 276, 50, theme, 210 + i, theme.cardAlt, col, 2.5); ctx.font = `800 19px ${font}`; ctx.fillStyle = col; ctx.fillText(b.text, bx + 138, cy + 88); });
  ctx.restore();
}

const _RENDERERS = { editorial_title_hook: renderTitleHook, rough_concept_flow: renderConceptFlow, schematic_route_map: renderSchematicRouteMap, geo_route_map: renderSchematicRouteMap, magic_move_focus: renderSchematicRouteMap, official_standard_map: renderOfficialStandardMap, d3_split_compare: renderSplitCompare, editorial_quote_summary: renderQuoteSummary };
export function renderDeckScene(ctx, rc, scene, theme, W, H, localT, dur, inset, sdk = null) {
  if (scene.kind === 'custom_module') {
    const fn = scene._customModule && (scene._customModule.renderScene || scene._customModule.default);
    if (typeof fn !== 'function') throw new Error(`custom_module scene "${scene.id || '?'}" missing renderScene()`);
    return fn(ctx, rc, scene, sdk, localT, dur);
  }
  return (_RENDERERS[scene.kind] || renderTitleHook)(ctx, rc, scene, theme, W, H, localT, dur, inset);
}

export function drawSubtitleBar(ctx, cues, t, theme, W, H) {
  const active = cues?.find((c) => t >= c.start - 0.04 && t <= c.end + 0.08); if (!active) return;
  const font = theme.font || FONT, padX = Number.isFinite(theme.paddingX) ? theme.paddingX : 48, barW = W - padX * 2, hasSub = Boolean(active.secondary), barH = hasSub ? 92 : 66, barY = H - barH - 22;
  ctx.save(); ctx.fillStyle = theme.subBg; ctx.strokeStyle = theme.subBorder; ctx.lineWidth = 2; ctx.beginPath(); ctx.roundRect(padX, barY, barW, barH, 12); ctx.fill(); ctx.stroke();
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillStyle = theme.subZh; ctx.font = `800 25px ${font}`; ctx.fillText(active.primary, W / 2, barY + (hasSub ? 32 : barH / 2), barW - 44);
  if (hasSub) { ctx.fillStyle = theme.subEn; ctx.font = `600 15px ${font}`; ctx.fillText(active.secondary, W / 2, barY + 67, barW - 48); }
  ctx.restore();
}
