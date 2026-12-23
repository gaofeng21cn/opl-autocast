// Motion Editorial Engine Plugin (`raw_rgba_stream`):
// Vox-inspired magazine grid + Rough.js pinned-seed hand-drawn sketches + D3 dynamic curves + Magic Move transitions.
// Pure function of `t = frame / fps` (100% deterministic, zero per-frame jitter).
// Strictly writes binary `[u32le frameIndex][RGBA bytes]` to stdout; logs go to stderr only.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const cfgPath = process.argv[2];
if (!cfgPath) {
  console.error('Usage: node producer.mjs <stream_cfg.json>');
  process.exit(1);
}
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(path.dirname(new URL(import.meta.url).pathname), '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json'));

const { Canvas } = req('skia-canvas');
const rough = req('roughjs');
const { scaleLinear } = await import(path.join(wbDir, 'node_modules/d3-scale/dist/d3-scale.mjs'));
const { line, area, curveBasis } = await import(path.join(wbDir, 'node_modules/d3-shape/dist/d3-shape.mjs'));

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const params = cfg.engine_params || {};
const mode = String(params.mode || 'full'); // 'full' | 'reset_shot'
const theme = String(params.theme || 'light'); // 'light' | 'dark'
const isDark = theme === 'dark';
const PAL = isDark ? {
  bg0: '#0D1526', bg1: '#111C33', grid: 'rgba(148, 163, 184, 0.08)',
  ink: '#F1F5F9', muted: '#CBD5E1', card: '#141F36', cardStroke: '#475569',
  shadow: 'rgba(0, 0, 0, 0.35)', rule: '#60A5FA', accent: '#F59E0B',
  hilite: 'rgba(245, 158, 11, 0.28)',
} : {
  bg0: '#F6F1E5', bg1: '#EDE5D2', grid: 'rgba(42, 54, 74, 0.065)',
  ink: '#1B2A4A', muted: '#53627A', card: '#FFFDF8', cardStroke: '#1B2A4A',
  shadow: 'rgba(27, 42, 74, 0.12)', rule: '#1B2A4A', accent: '#E04F3E',
  hilite: 'rgba(255, 214, 70, 0.7)',
};

const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", "STHeiti", sans-serif';

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
const easeInOutCubic = (x) => {
  const t = clamp01(x);
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
};
const lerp = (a, b, t) => a + (b - a) * t;

function drawEditorialGrid(ctx, w, h, progress) {
  // Warm editorial ivory paper with subtle halftone dots and ruled margins
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, PAL.bg0);
  bg.addColorStop(1, PAL.bg1);
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  // Subtle graph paper grid lines
  ctx.save();
  ctx.strokeStyle = PAL.grid;
  ctx.lineWidth = 1;
  const step = 40;
  for (let x = 0; x <= w; x += step) {
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.stroke();
  }
  for (let y = 0; y <= h; y += step) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }
  // Top thin editorial rule
  ctx.fillStyle = PAL.rule;
  ctx.fillRect(48, 34, w - 96, 3);
  ctx.fillStyle = PAL.accent;
  ctx.fillRect(48, 34, (w - 96) * clamp01(progress), 3);
  ctx.restore();
}

function drawBadge(ctx, rc, x, y, w, h, text, fill, ink = '#1B2A4A', seed = 10) {
  rc.rectangle(x, y, w, h, {
    seed,
    roughness: 1.15,
    stroke: ink,
    strokeWidth: 2,
    fill,
    fillStyle: 'solid',
  });
  ctx.save();
  ctx.font = `700 20px ${FONT}`;
  ctx.fillStyle = ink;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, x + w / 2, y + h / 2 + 1);
  ctx.restore();
}

function drawHighlightSwipe(ctx, x, y, w, h, progress, color = 'rgba(255, 214, 70, 0.62)') {
  const pw = w * easeOutCubic(progress);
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

function drawRoughArrow(ctx, rc, x1, y1, x2, y2, color, seed, p = 1) {
  const t = easeOutCubic(p);
  if (t <= 0.02) return;
  const ex = lerp(x1, x2, t);
  const ey = lerp(y1, y2, t);
  rc.line(x1, y1, ex, ey, { seed, stroke: color, strokeWidth: 3.5, roughness: 1.25 });
  if (t > 0.72) {
    const ang = Math.atan2(y2 - y1, x2 - x1);
    const len = 14;
    rc.line(ex, ey, ex - Math.cos(ang - 0.5) * len, ey - Math.sin(ang - 0.5) * len, {
      seed: seed + 1,
      stroke: color,
      strokeWidth: 3.5,
      roughness: 0.9,
    });
    rc.line(ex, ey, ex - Math.cos(ang + 0.5) * len, ey - Math.sin(ang + 0.5) * len, {
      seed: seed + 2,
      stroke: color,
      strokeWidth: 3.5,
      roughness: 0.9,
    });
  }
}

function melatoninBaseline(hour) {
  // Hour in [18..31], peak around 27.0 (03:00)
  const d = (hour - 27.0) / 2.9;
  return 0.08 + 0.88 * Math.exp(-0.5 * d * d);
}

function melatoninSuppressed(hour) {
  const d = (hour - 28.6) / 3.1;
  return 0.06 + 0.42 * Math.exp(-0.5 * d * d);
}

function melatoninRecovered(hour) {
  const d = (hour - 27.2) / 2.85;
  return 0.08 + 0.82 * Math.exp(-0.5 * d * d);
}

function drawMelatoninChart(ctx, rc, x, y, w, h, morphT, showResetT) {
  // Card frame with crisp drop shadow
  ctx.save();
  ctx.fillStyle = PAL.shadow;
  ctx.fillRect(x + 8, y + 8, w, h);
  ctx.restore();
  rc.rectangle(x, y, w, h, {
    seed: 201,
    roughness: 0.85,
    stroke: PAL.cardStroke,
    strokeWidth: 2.5,
    fill: PAL.card,
    fillStyle: 'solid',
  });

  const pad = { l: 64, r: 34, t: 54, b: 74 };
  const xScale = scaleLinear().domain([20, 30]).range([x + pad.l, x + w - pad.r]);
  const yScale = scaleLinear().domain([0, 1.05]).range([y + h - pad.b, y + pad.t]);

  // Title inside chart
  ctx.save();
  ctx.font = `800 22px ${FONT}`;
  ctx.fillStyle = PAL.ink;
  ctx.fillText('夜间褪黑素分泌曲线对比（D3 动态拟合）', x + 26, y + 34);
  ctx.restore();

  // Horizontal dashed grid + ticks
  const hours = [20, 22, 24, 26, 28, 30];
  const labels = ['20:00', '22:00', '00:00', '02:00', '04:00', '06:00'];
  ctx.save();
  ctx.font = `600 15px ${FONT}`;
  ctx.fillStyle = PAL.muted;
  ctx.textAlign = 'center';
  hours.forEach((hr, i) => {
    const px = xScale(hr);
    ctx.strokeStyle = 'rgba(27,42,74,0.08)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(px, y + pad.t);
    ctx.lineTo(px, y + h - pad.b);
    ctx.stroke();
    ctx.fillText(labels[i], px, y + h - pad.b + 24);
  });
  ctx.textAlign = 'right';
  [0, 0.5, 1.0].forEach((val) => {
    const py = yScale(val);
    ctx.strokeStyle = 'rgba(27,42,74,0.08)';
    ctx.beginPath();
    ctx.moveTo(x + pad.l, py);
    ctx.lineTo(x + w - pad.r, py);
    ctx.stroke();
    ctx.fillText(`${Math.round(val * 100)}%`, x + pad.l - 10, py + 5);
  });
  ctx.restore();

  // Axes (rough hand-drawn)
  rc.line(x + pad.l, y + h - pad.b, x + w - pad.r, y + h - pad.b, { seed: 210, stroke: PAL.cardStroke, strokeWidth: 2, roughness: 0.9 });
  rc.line(x + pad.l, y + h - pad.b, x + pad.l, y + pad.t, { seed: 211, stroke: PAL.cardStroke, strokeWidth: 2, roughness: 0.9 });

  const pts = [];
  for (let i = 0; i <= 60; i++) {
    const hr = 20 + (10 * i) / 60;
    const base = melatoninBaseline(hr);
    const supp = melatoninSuppressed(hr);
    const rec = melatoninRecovered(hr);
    const cur = showResetT > 0 ? lerp(supp, rec, easeInOutCubic(showResetT)) : lerp(base, supp, easeInOutCubic(morphT));
    pts.push({ hr, base, cur, supp });
  }

  const areaGen = area()
    .x((d) => xScale(d.hr))
    .y0(yScale(0))
    .y1((d) => yScale(d.base))
    .curve(curveBasis);

  const lineBase = line()
    .x((d) => xScale(d.hr))
    .y((d) => yScale(d.base))
    .curve(curveBasis);

  const lineCur = line()
    .x((d) => xScale(d.hr))
    .y((d) => yScale(d.cur))
    .curve(curveBasis);

  // Draw baseline area + dashed line
  ctx.save();
  ctx.beginPath();
  areaGen.context(ctx)(pts);
  ctx.fillStyle = 'rgba(42, 157, 143, 0.14)';
  ctx.fill();

  ctx.beginPath();
  lineBase.context(ctx)(pts);
  ctx.strokeStyle = '#2A9D8F';
  ctx.lineWidth = 3;
  ctx.setLineDash([8, 6]);
  ctx.stroke();
  ctx.setLineDash([]);

  // Draw active morphed curve
  const gradFill = ctx.createLinearGradient(0, y + pad.t, 0, y + h - pad.b);
  if (showResetT > 0.3) {
    gradFill.addColorStop(0, 'rgba(244, 162, 97, 0.35)');
    gradFill.addColorStop(1, 'rgba(244, 162, 97, 0.03)');
  } else {
    gradFill.addColorStop(0, 'rgba(37, 99, 235, 0.34)');
    gradFill.addColorStop(1, 'rgba(37, 99, 235, 0.02)');
  }
  const curArea = area()
    .x((d) => xScale(d.hr))
    .y0(yScale(0))
    .y1((d) => yScale(d.cur))
    .curve(curveBasis);
  ctx.beginPath();
  curArea.context(ctx)(pts);
  ctx.fillStyle = gradFill;
  ctx.fill();

  ctx.beginPath();
  lineCur.context(ctx)(pts);
  ctx.strokeStyle = showResetT > 0.3 ? '#D97706' : '#2563EB';
  ctx.lineWidth = 4.5;
  ctx.stroke();

  // Blue light exposure window band (22:30 - 00:00)
  const bx0 = xScale(22.5);
  const bx1 = xScale(24.0);
  ctx.fillStyle = showResetT > 0.3 ? 'rgba(245, 158, 11, 0.16)' : 'rgba(59, 130, 246, 0.16)';
  ctx.fillRect(bx0, y + pad.t, bx1 - bx0, h - pad.t - pad.b);
  ctx.font = `700 14px ${FONT}`;
  ctx.fillStyle = showResetT > 0.3 ? '#B45309' : '#1D4ED8';
  ctx.textAlign = 'center';
  ctx.fillText(showResetT > 0.3 ? '暗光缓冲' : '刷手机时段', (bx0 + bx1) / 2, y + pad.t + 18);

  // Peak marker & delta arrow
  const peakXBase = xScale(27.0);
  const peakXCur = showResetT > 0.3
    ? lerp(xScale(28.6), xScale(27.2), easeInOutCubic(showResetT))
    : lerp(xScale(27.0), xScale(28.6), easeInOutCubic(morphT));
  const peakYCur = showResetT > 0.3
    ? lerp(yScale(0.48), yScale(0.90), easeInOutCubic(showResetT))
    : lerp(yScale(0.96), yScale(0.48), easeInOutCubic(morphT));

  ctx.fillStyle = showResetT > 0.3 ? '#D97706' : '#E04F3E';
  ctx.beginPath();
  ctx.arc(peakXCur, peakYCur, 7.5, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = '#FFFDF8';
  ctx.lineWidth = 2.5;
  ctx.stroke();

  if (morphT > 0.55 && showResetT <= 0.1) {
    ctx.strokeStyle = '#E04F3E';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.moveTo(peakXBase, yScale(0.96) - 18);
    ctx.lineTo(peakXCur, yScale(0.96) - 18);
    ctx.stroke();
    ctx.fillStyle = '#E04F3E';
    ctx.font = `800 16px ${FONT}`;
    ctx.textAlign = 'center';
    ctx.fillText('峰值推迟 +90 分钟', (peakXBase + peakXCur) / 2, yScale(0.96) - 27);
  } else if (showResetT > 0.45) {
    ctx.fillStyle = isDark ? '#FCD34D' : '#B45309';
    ctx.font = `800 15px ${FONT}`;
    ctx.textAlign = 'left';
    ctx.fillText('节律复位 ↑', peakXCur + 14, peakYCur + 10);
  }

  // Legend (cleanly separated below X-axis ticks)
  ctx.textAlign = 'left';
  ctx.font = `700 14px ${FONT}`;
  ctx.fillStyle = '#2A9D8F';
  ctx.fillText('— — 自然暗光节律', x + 28, y + h - 14);
  ctx.fillStyle = showResetT > 0.3 ? '#D97706' : '#2563EB';
  ctx.fillText(showResetT > 0.3 ? '━━ 睡前30分暗光复位' : '━━ 蓝光压制后曲线', x + 196, y + h - 14);
  ctx.restore();
}

function drawPhoneToEyeSketch(ctx, rc, cx, cy, scale, t, magicMove) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(scale, scale);

  // Hand-drawn phone rectangle (Magic Move shifts it smoothly left)
  rc.rectangle(-160, -70, 74, 132, {
    seed: 31,
    roughness: 1.3,
    stroke: '#1B2A4A',
    strokeWidth: 3,
    fill: '#1E293B',
    fillStyle: 'solid',
  });
  rc.rectangle(-150, -56, 54, 100, {
    seed: 32,
    roughness: 0.9,
    stroke: '#3B82F6',
    strokeWidth: 2,
    fill: '#60A5FA',
    fillStyle: 'hachure',
    hachureGap: 5,
    hachureAngle: -40,
  });

  // Animated photon wave rays (pure function of time)
  for (let i = 0; i < 4; i++) {
    const oy = -36 + i * 24;
    const phase = (t * 2.2 + i * 0.25) % 1;
    const rx = lerp(-82, 56, phase);
    ctx.save();
    ctx.strokeStyle = 'rgba(37, 99, 235, 0.78)';
    ctx.lineWidth = 3;
    ctx.beginPath();
    for (let s = 0; s <= 18; s++) {
      const px = rx - 30 + s * 2.6;
      const py = oy + Math.sin(s * 0.9 + t * 9 + i) * 5;
      if (s === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.stroke();
    ctx.restore();
  }

  // Hand-drawn eye cross-section
  rc.circle(96, -2, 68, { seed: 40, roughness: 1.25, stroke: '#1B2A4A', strokeWidth: 3, fill: '#FFFFFF', fillStyle: 'solid' });
  rc.arc(96, -2, 46, 46, -0.7, 0.7, false, { seed: 41, roughness: 1.2, stroke: '#2563EB', strokeWidth: 4.5 });
  rc.ellipse(65, -2, 18, 34, { seed: 42, roughness: 1.0, stroke: '#1B2A4A', strokeWidth: 2.5, fill: '#BFDBFE', fillStyle: 'solid' });

  // Callout circle on retina (ipRGC)
  if (magicMove > 0.15) {
    rc.circle(124, -2, 22, { seed: 43, roughness: 1.5, stroke: '#E04F3E', strokeWidth: 2.5 });
  }
  ctx.font = `800 17px ${FONT}`;
  ctx.fillStyle = '#1B2A4A';
  ctx.textAlign = 'center';
  ctx.fillText('460–480nm 蓝光', -123, 86);
  ctx.fillText('视网膜 ipRGC 感光', 96, 86);
  ctx.restore();
}

function drawResetChecklist(ctx, rc, x, y, w, h, progress) {
  rc.rectangle(x, y, w, h, {
    seed: 501,
    roughness: 1.0,
    stroke: PAL.cardStroke,
    strokeWidth: 2.5,
    fill: PAL.card,
    fillStyle: 'solid',
  });
  ctx.save();
  ctx.font = `800 24px ${FONT}`;
  ctx.fillStyle = PAL.ink;
  ctx.fillText('睡前 30 分钟复位清单', x + 28, y + 48);
  const items = [
    ['01', '暖黄低色温灯（< 2700K）', '#F59E0B'],
    ['02', '手机切入夜览 / 放到臂长外', '#60A5FA'],
    ['03', '给大脑 30 min 暗光缓冲窗', '#34D399'],
  ];
  items.forEach(([num, label, col], idx) => {
    const p = clamp01((progress - idx * 0.18) / 0.35);
    const iy = y + 96 + idx * 82;
    const ox = lerp(28, 0, easeOutCubic(p));
    ctx.globalAlpha = easeOutCubic(p);
    rc.circle(x + 48 + ox, iy + 18, 36, { seed: 510 + idx, stroke: col, strokeWidth: 3, fill: isDark ? '#1E293B' : '#FEF3C7', fillStyle: 'solid', roughness: 1.1 });
    ctx.font = `800 18px ${FONT}`;
    ctx.fillStyle = PAL.ink;
    ctx.textAlign = 'center';
    ctx.fillText(num, x + 48 + ox, iy + 24);
    ctx.textAlign = 'left';
    ctx.font = `700 21px ${FONT}`;
    ctx.fillText(label, x + 82 + ox, iy + 25);
    // Animated rough checkmark underline
    if (p > 0.5) {
      rc.line(x + 82 + ox, iy + 36, x + 82 + ox + lerp(0, 260, (p - 0.5) * 2), iy + 36, {
        seed: 520 + idx,
        stroke: col,
        strokeWidth: 3,
        roughness: 1.0,
      });
    }
  });
  ctx.restore();
}

function renderFrame(canvas, ctx, rc, f) {
  const t = f / FPS;
  const p = FRAMES > 1 ? f / (FRAMES - 1) : 0;

  drawEditorialGrid(ctx, W, H, p);

  // Kicker + Kinetic Typography Headline
  ctx.save();
  ctx.font = `700 16px ${FONT}`;
  ctx.fillStyle = '#E04F3E';
  ctx.fillText('MOTION EDITORIAL  ·  ROUGH.JS + D3 + MAGIC MOVE', 54, 68);
  ctx.restore();

  if (mode === 'reset_shot') {
    // Dedicated shot mode for multi-engine hybrid episode
    drawHighlightSwipe(ctx, 52, 82, 510, 48, clamp01(t / 0.65), PAL.hilite);
    ctx.save();
    ctx.font = `900 38px ${FONT}`;
    ctx.fillStyle = PAL.ink;
    ctx.fillText('睡前 30 分钟暗光复位方案', 56, 118);
    ctx.restore();

    drawResetChecklist(ctx, rc, 56, 168, 456, 410, clamp01(t / 2.2));
    drawRoughArrow(ctx, rc, 524, 372, 588, 372, PAL.accent, 600, clamp01((t - 0.5) / 0.7));
    drawMelatoninChart(ctx, rc, 602, 168, 624, 410, 1.0, clamp01((t - 0.7) / 2.6));
  } else {
    // Full standalone 12-14s editorial explainer showcasing Magic Move + D3 morph + reset beat
    const phase1 = clamp01(t / 3.8);
    const magic = easeInOutCubic((t - 3.0) / 1.4);
    const chartMorph = clamp01((t - 4.2) / 3.2);
    const resetPhase = clamp01((t - 8.4) / 2.6);

    const headline = t < 3.6
      ? '蓝光 460nm 如何在深夜欺骗你的大脑？'
      : t < 8.4
        ? '褪黑素分泌遭压制，入睡窗口推迟 90 分钟'
        : '只需睡前 30 分钟暗光，节律即可回拨';

    drawHighlightSwipe(ctx, 52, 82, 760, 48, t < 3.6 ? phase1 * 2 : t < 8.4 ? (t - 3.6) * 2 : (t - 8.4) * 2,
      t < 8.4 ? 'rgba(147, 197, 253, 0.58)' : 'rgba(253, 224, 71, 0.68)');
    ctx.save();
    ctx.font = `900 36px ${FONT}`;
    ctx.fillStyle = '#1B2A4A';
    ctx.fillText(headline, 56, 118);
    ctx.restore();

    // Magic Move: Eye-Phone sketch smoothly scales down & docks top-left while D3 chart unfolds
    const skX = lerp(W * 0.48, 258, magic);
    const skY = lerp(360, 290, magic);
    const skS = lerp(1.22, 0.76, magic);
    drawPhoneToEyeSketch(ctx, rc, skX, skY, skS, t, phase1);

    // Causal pipeline badges below sketch once docked
    if (magic > 0.25) {
      ctx.save();
      ctx.globalAlpha = clamp01((magic - 0.25) / 0.6);
      drawBadge(ctx, rc, 80, 412, 165, 50, '蓝光 460–480nm', '#DBEAFE', '#1E3A8A', 91);
      drawRoughArrow(ctx, rc, 162, 468, 162, 504, '#1B2A4A', 92, magic);
      drawBadge(ctx, rc, 80, 510, 165, 50, 'SCN 昼夜中枢', '#FEE2E2', '#991B1B', 93);
      drawRoughArrow(ctx, rc, 252, 535, 300, 535, '#E04F3E', 94, magic);
      drawBadge(ctx, rc, 308, 510, 148, 50, '褪黑素 ↓↓↓', '#FEF3C7', '#92400E', 95);
      ctx.restore();
    }

    // D3 Dynamic Chart glides in during Magic Move
    if (magic > 0.05) {
      ctx.save();
      const slideX = lerp(120, 0, magic);
      ctx.globalAlpha = clamp01(magic * 1.15);
      ctx.translate(slideX, 0);
      drawMelatoninChart(ctx, rc, 492, 168, 734, 420, chartMorph, resetPhase);
      ctx.restore();
    }

    // Editorial KPI chips bottom-right appear in final beat
    if (resetPhase > 0.1) {
      ctx.save();
      ctx.globalAlpha = easeOutCubic(resetPhase);
      drawBadge(ctx, rc, 492, 608, 224, 46, '✓ 暖光 < 2700K', '#DCFCE7', '#166534', 701);
      drawBadge(ctx, rc, 734, 608, 232, 46, '✓ 睡前 30 分钟暗光', '#FEF3C7', '#92400E', 702);
      drawBadge(ctx, rc, 984, 608, 242, 46, '✓ 手机放置臂长外', '#E0E7FF', '#3730A3', 703);
      ctx.restore();
    }
  }

  // Footer source strip (editorial tone)
  ctx.save();
  ctx.fillStyle = isDark ? 'rgba(203,213,225,0.65)' : 'rgba(27,42,74,0.58)';
  ctx.font = `600 13px ${FONT}`;
  ctx.fillText(`OPL AutoCast Plugin #2 · motion_editorial · t=${t.toFixed(2)}s / ${TOTAL_DUR.toFixed(2)}s`, 56, H - 22);
  ctx.restore();
}

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => {
    process.stdout.once('drain', resolve);
    process.stdout.once('error', reject);
  });
}

async function main() {
  const canvas = new Canvas(W, H);
  const ctx = canvas.getContext('2d');
  const rc = rough.canvas(canvas);
  const hdr = Buffer.alloc(4);

  console.error(JSON.stringify({ event: 'engine_ready', engine: 'motion_editorial', width: W, height: H, fps: FPS, frames: FRAMES, mode }));

  for (let f = 0; f < FRAMES; f++) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, W, H);
    renderFrame(canvas, ctx, rc, f);
    const img = ctx.getImageData(0, 0, W, H);
    hdr.writeUInt32LE(f, 0);
    await writeChunk(hdr);
    await writeChunk(Buffer.from(img.data.buffer, img.data.byteOffset, img.data.byteLength));
  }
  process.stdout.end();
}

main().catch((err) => {
  console.error(err?.stack || err);
  process.exit(1);
});
