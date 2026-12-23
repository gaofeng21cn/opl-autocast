// Motion Editorial Engine Plugin v2.1.0 (`raw_rgba_stream`):
// Supports:
//   1. Declarative `scene_deck` mode (data-driven JSON scenes via `apparatus.mjs` + compliant schematic routes / GS standard map plates + SRT bar)
//   2. Legacy `mode: "full" | "reset_shot"` (backward-compatible circadian demo)
// Pure function of `t = frame / fps`. Strictly writes `[u32le frameIndex][RGBA]` to stdout.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { THEMES, GS_APPROVAL_RE, loadSrtCues, drawDeckBackground, renderDeckScene, drawSubtitleBar, FONT } from './apparatus.mjs';

const cfgPath = process.argv[2];
if (!cfgPath) {
  console.error('Usage: node producer.mjs <stream_cfg.json>');
  process.exit(1);
}
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(path.dirname(new URL(import.meta.url).pathname), '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json'));

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const params = cfg.engine_params || {};
const mode = String(params.mode || 'full');

// Load scene deck from inline `params.scene_deck` or `params.deck_path`
let deck = null;
if (params.scene_deck && typeof params.scene_deck === 'object') {
  deck = params.scene_deck;
} else if (typeof params.deck_path === 'string' && params.deck_path.trim()) {
  const expanded = params.deck_path.replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');
  if (fs.existsSync(expanded)) {
    deck = JSON.parse(fs.readFileSync(expanded, 'utf8'));
  }
}

const isDeckMode = Boolean(deck && Array.isArray(deck.scenes) && deck.scenes.length > 0);
const inset = Boolean(params.stage_inset || (deck && deck.stage_inset));
const themeKey = String(params.theme || (deck && deck.theme) || (inset ? 'papercut_inset' : (mode === 'dark' ? 'midnight_slate' : 'editorial_ivory')));
const theme = THEMES[themeKey] || (themeKey === 'dark' ? THEMES.midnight_slate : THEMES.editorial_ivory);

// Validate fail-closed map compliance before loading heavy native modules (zero-dependency guard).
const GS_APPROVAL_RE_EARLY = /^GS\(\d{4}\)\d+号$/;
if (isDeckMode) {
  for (const s of deck.scenes) {
    if (s.kind === 'official_standard_map') {
      const approval = String(s.approval_number || '').trim();
      if (!GS_APPROVAL_RE_EARLY.test(approval)) {
        throw new Error(`official_standard_map scene "${s.id || '?'}" requires valid approval_number matching /^GS\\(\\d{4}\\)\\d+号$/, got ${JSON.stringify(approval)}`);
      }
      const rawImg = String(s.standard_map_image || '').replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');
      if (!rawImg || !fs.existsSync(rawImg)) {
        throw new Error(`official_standard_map scene "${s.id || '?'}" missing standard_map_image file: ${rawImg || '(empty)'}`);
      }
      s._resolvedMapPath = rawImg;
    }
  }
}

const { Canvas, loadImage } = req('skia-canvas');
const rough = req('roughjs');
const { scaleLinear } = await import(path.join(wbDir, 'node_modules/d3-scale/dist/d3-scale.mjs'));
const { line, area, curveBasis } = await import(path.join(wbDir, 'node_modules/d3-shape/dist/d3-shape.mjs'));

// Optional Verbatim SRT cues
let cues = [];
if (Array.isArray(params.subtitles)) {
  cues = params.subtitles;
} else {
  const rawSrt = String(params.srt_path || (deck && deck.srt_path) || '').replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');
  if (rawSrt && fs.existsSync(rawSrt)) {
    cues = loadSrtCues(rawSrt);
  }
}

// Legacy fallback helpers (kept for backward-compatibility with `mode: full | reset_shot`)
const clamp01 = (v) => Math.max(0, Math.min(1, v));
const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
const easeInOutCubic = (x) => {
  const t = clamp01(x);
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
};
const lerp = (a, b, t) => a + (b - a) * t;
const melatoninBaseline = (hr) => 0.08 + 0.88 * Math.exp(-0.5 * Math.pow((hr - 27.0) / 2.9, 2));
const melatoninSuppressed = (hr) => 0.06 + 0.42 * Math.exp(-0.5 * Math.pow((hr - 28.6) / 3.1, 2));
const melatoninRecovered = (hr) => 0.08 + 0.82 * Math.exp(-0.5 * Math.pow((hr - 27.2) / 2.85, 2));

function renderLegacyFrame(ctx, rc, f) {
  const t = f / FPS;
  const p = FRAMES > 1 ? f / (FRAMES - 1) : 0;
  drawDeckBackground(ctx, W, H, theme, p, inset);
  ctx.save();
  ctx.font = `700 15px ${FONT}`;
  ctx.fillStyle = theme.accent;
  ctx.fillText('MOTION EDITORIAL  ·  ROUGH.JS + D3 + MAGIC MOVE', 54, 62);
  ctx.font = `900 36px ${FONT}`;
  ctx.fillStyle = theme.ink;
  ctx.fillText(mode === 'reset_shot' ? '睡前 30 分钟暗光复位方案' : '蓝光 460nm 如何在深夜欺骗大脑？', 56, 114);
  ctx.restore();

  const x = mode === 'reset_shot' ? 602 : 492;
  const y = 168, w = mode === 'reset_shot' ? 624 : 734, h = 420;
  rc.rectangle(x, y, w, h, { seed: 201, roughness: 0.85, stroke: theme.cardStroke, strokeWidth: 2.5, fill: theme.card, fillStyle: 'solid' });
  const pad = { l: 64, r: 34, t: 54, b: 74 };
  const xs = scaleLinear().domain([20, 30]).range([x + pad.l, x + w - pad.r]);
  const ys = scaleLinear().domain([0, 1.05]).range([y + h - pad.b, y + pad.t]);
  const showResetT = mode === 'reset_shot' ? clamp01((t - 0.7) / 2.6) : clamp01((t - 8.4) / 2.6);
  const morphT = mode === 'reset_shot' ? 1.0 : clamp01((t - 4.2) / 3.2);
  const pts = [];
  for (let i = 0; i <= 50; i++) {
    const hr = 20 + (10 * i) / 50;
    const base = melatoninBaseline(hr);
    const supp = melatoninSuppressed(hr);
    const rec = melatoninRecovered(hr);
    pts.push({ hr, base, cur: showResetT > 0 ? lerp(supp, rec, easeInOutCubic(showResetT)) : lerp(base, supp, easeInOutCubic(morphT)) });
  }
  const lb = line().x((d) => xs(d.hr)).y((d) => ys(d.base)).curve(curveBasis);
  const lc = line().x((d) => xs(d.hr)).y((d) => ys(d.cur)).curve(curveBasis);
  const ac = area().x((d) => xs(d.hr)).y0(ys(0)).y1((d) => ys(d.cur)).curve(curveBasis);
  ctx.save();
  ctx.beginPath(); lb.context(ctx)(pts); ctx.strokeStyle = '#2A9D8F'; ctx.lineWidth = 3; ctx.setLineDash([8, 6]); ctx.stroke(); ctx.setLineDash([]);
  ctx.beginPath(); ac.context(ctx)(pts); ctx.fillStyle = showResetT > 0.3 ? 'rgba(245,158,11,0.28)' : 'rgba(59,130,246,0.28)'; ctx.fill();
  ctx.beginPath(); lc.context(ctx)(pts); ctx.strokeStyle = showResetT > 0.3 ? '#F59E0B' : '#3B82F6'; ctx.lineWidth = 4.5; ctx.stroke();
  ctx.restore();
}

function renderDeckFrame(ctx, rc, f) {
  const t = f / FPS;
  const globalP = FRAMES > 1 ? f / (FRAMES - 1) : 0;
  const scenes = deck.scenes;
  let active = scenes[scenes.length - 1];
  for (const s of scenes) {
    if (t >= Number(s.t_start ?? 0) && t < Number(s.t_end ?? TOTAL_DUR + 1)) {
      active = s;
      break;
    }
  }
  const sStart = Number(active.t_start ?? 0);
  const sEnd = Number(active.t_end ?? TOTAL_DUR);
  const sDur = Math.max(0.2, sEnd - sStart);
  const localT = Math.max(0, t - sStart);

  drawDeckBackground(ctx, W, H, theme, globalP, inset);
  renderDeckScene(ctx, rc, active, theme, W, H, localT, sDur, inset);

  // Subtle cross-dip fade at scene boundaries (keeps pacing magazine-smooth)
  if (scenes.length > 1) {
    if (localT < 0.22 && sStart > 0.05) {
      ctx.save();
      ctx.fillStyle = theme.bg0;
      ctx.globalAlpha = 0.65 * (1 - localT / 0.22);
      ctx.fillRect(0, 0, W, inset ? H : H - 118);
      ctx.restore();
    }
  }

  // Optional deck-level footer (only when full-frame and no SRT bar)
  if (!inset && cues.length === 0) {
    ctx.save();
    ctx.font = `600 13px ${FONT}`;
    ctx.fillStyle = theme.muted;
    ctx.fillText(`OPL AutoCast · motion_editorial v2 · t=${t.toFixed(2)}s / ${TOTAL_DUR.toFixed(2)}s`, 52, H - 22);
    ctx.restore();
  }

  // Unified Verbatim SRT bilingual subtitle bar (strictly skipped in stage_inset mode where host apron provides it!)
  if (!inset && cues.length > 0) {
    drawSubtitleBar(ctx, cues, t, theme, W, H);
  }
}

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => {
    process.stdout.once('drain', resolve);
    process.stdout.once('error', reject);
  });
}

async function main() {
  if (isDeckMode) {
    for (const s of deck.scenes) {
      if (s.kind === 'official_standard_map' && s._resolvedMapPath) {
        s._loadedMapImg = await loadImage(s._resolvedMapPath);
      }
    }
  }
  const canvas = new Canvas(W, H);
  const ctx = canvas.getContext('2d');
  const rc = rough.canvas(canvas);
  const hdr = Buffer.alloc(4);
  console.error(JSON.stringify({ event: 'engine_ready', engine: 'motion_editorial', version: '2.1.0', width: W, height: H, fps: FPS, frames: FRAMES, deck: isDeckMode, cues: cues.length, inset, theme: theme.id }));

  for (let f = 0; f < FRAMES; f++) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, W, H);
    if (isDeckMode) renderDeckFrame(ctx, rc, f);
    else renderLegacyFrame(ctx, rc, f);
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
