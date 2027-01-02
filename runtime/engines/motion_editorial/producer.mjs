// Motion Editorial Engine Plugin v3.0.0 (`raw_rgba_stream`). Pure function of `t = time_offset_sec + frame / fps`.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { THEMES, GS_APPROVAL_RE, FONT, buildEditorialTheme, clamp01, lerp, easeOutCubic, easeInOut, loadSrtCues, drawDeckBackground, drawHeader, drawCard, drawRoughArrow, drawHighlightSwipe, drawPartialPolyline, drawTextBox, renderDeckScene, drawSubtitleBar } from './apparatus.mjs';
import { resolveThemeTokens, resolveSandboxedScriptPath } from '../shared/theme_tokens.mjs';

const ENGINE_DIR = path.dirname(fileURLToPath(import.meta.url));
const expandEnv = (s) => String(s || '').replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');
const easeInOutCubic = (x) => { const t = clamp01(x); return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; };

const cfgPath = process.argv[2];
if (!cfgPath) { console.error('Usage: node producer.mjs <stream_cfg.json>'); process.exit(1); }
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(ENGINE_DIR, '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json'));
const W = Number(cfg.width || 1280), H = Number(cfg.height || 720), FPS = Number(cfg.fps || 24), FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS), TIME_OFFSET = Number(cfg.time_offset_sec || cfg.engine_params?.time_offset_sec || 0);
const params = cfg.engine_params || {}, mode = String(params.mode || 'full');
const projectRoot = path.resolve(String(cfg.project_root || cfg.project_dir || params.project_root || process.cwd()));

let deck = (params.scene_deck && typeof params.scene_deck === 'object') ? params.scene_deck : null;
if (!deck && typeof params.deck_path === 'string' && params.deck_path.trim()) {
  const expanded = expandEnv(params.deck_path);
  if (fs.existsSync(expanded)) deck = JSON.parse(fs.readFileSync(expanded, 'utf8'));
}
const hasWholeShotScript = typeof params.scene_script === 'string' && params.scene_script.trim().length > 0;
const isDeckMode = Boolean(deck && Array.isArray(deck.scenes) && deck.scenes.length > 0);
const legacyInsetFlag = Boolean(params.stage_inset || deck?.stage_inset);
const transparent = Boolean(cfg.alpha || params.transparent || deck?.transparent);
const chromeMode = String(params.chrome_mode || deck?.chrome_mode || '').trim() || (legacyInsetFlag ? 'legacy_inset' : (transparent ? 'external' : 'standalone'));
const inset = Boolean(legacyInsetFlag && chromeMode === 'legacy_inset');

const themeKey = String(params.theme || deck?.theme || cfg.theme_tokens?.preset_id || params.theme_tokens?.preset_id || (inset ? 'papercut_inset' : (mode === 'dark' ? 'midnight_slate' : 'editorial_ivory')));
const basePreset = (THEMES[themeKey] && themeKey !== 'papercut_inset' && themeKey !== 'midnight_slate') ? themeKey : ((themeKey === 'midnight_slate' || themeKey === 'dark') ? 'midnight_cosmos' : (themeKey === 'papercut_inset' ? 'papercut_warm' : 'editorial_ivory'));
const resolvedTokens = resolveThemeTokens(basePreset, cfg.theme_tokens || null, params.theme_tokens || null);
const theme = buildEditorialTheme(themeKey, (cfg.theme_tokens || params.theme_tokens) ? resolvedTokens : null);

// Fail-closed validation before loading native modules
const resolvedWholeScriptPath = hasWholeShotScript ? resolveSandboxedScriptPath(params.scene_script, projectRoot, ENGINE_DIR, { mustExist: true, allowedExtensions: ['.mjs', '.js'] }) : null;
if (isDeckMode) {
  for (const s of deck.scenes) {
    if (s.kind === 'official_standard_map') {
      const approval = String(s.approval_number || '').trim();
      if (!GS_APPROVAL_RE.test(approval)) throw new Error(`official_standard_map scene "${s.id || '?'}" requires valid approval_number matching /^GS\\(\\d{4}\\)\\d+号$/, got ${JSON.stringify(approval)}`);
      const rawImg = expandEnv(s.standard_map_image);
      if (!rawImg || !fs.existsSync(rawImg)) throw new Error(`official_standard_map scene "${s.id || '?'}" missing standard_map_image file: ${rawImg || '(empty)'}`);
      s._resolvedMapPath = rawImg;
    } else if (s.kind === 'custom_module') {
      const modRaw = String(s.module_path || '').trim();
      if (!modRaw) throw new Error(`custom_module scene "${s.id || '?'}" requires a relative module_path`);
      s._resolvedModulePath = resolveSandboxedScriptPath(modRaw, projectRoot, ENGINE_DIR, { mustExist: true, allowedExtensions: ['.mjs', '.js'] });
    }
  }
}

const { Canvas, loadImage } = req('skia-canvas');
const rough = req('roughjs');
const { scaleLinear } = await import(path.join(wbDir, 'node_modules/d3-scale/dist/d3-scale.mjs'));
const { line, area, curveBasis } = await import(path.join(wbDir, 'node_modules/d3-shape/dist/d3-shape.mjs'));

let cues = [];
if (chromeMode !== 'external' && chromeMode !== 'none') {
  if (Array.isArray(params.subtitles)) cues = params.subtitles;
  else {
    const rawSrt = expandEnv(params.srt_path || deck?.srt_path);
    if (rawSrt && fs.existsSync(rawSrt)) cues = loadSrtCues(rawSrt);
  }
}

const sdk = {
  width: W, height: H, fps: FPS, frames: FRAMES, duration: TOTAL_DUR, timeOffsetSec: TIME_OFFSET, transparent, chromeMode, inset, theme, tokens: resolvedTokens, FONT: theme.font || FONT,
  d3: { scaleLinear, line, area, curveBasis }, clamp01, lerp, easeOutCubic, easeInOut, easeInOutCubic,
  drawDeckBackground: (ctx, progress = 0) => drawDeckBackground(ctx, W, H, theme, progress, inset, { transparent, chromeMode }),
  drawHeader: (ctx, sceneObj, localT = 0) => drawHeader(ctx, sceneObj, theme, localT, inset),
  drawCard: (ctx, rc, x, y, w, h, seed = 1, fill = null, stroke = null, strokeWidth = 2.2) => drawCard(ctx, rc, x, y, w, h, theme, seed, fill, stroke, strokeWidth),
  drawRoughArrow, drawHighlightSwipe, drawPartialPolyline,
  drawTextBox: (ctx, x, y, text, sub, color, bg, ink = theme.ink, align = 'left', bounds = null) => drawTextBox(ctx, x, y, text, sub, color, bg, ink, align, bounds, theme.font || FONT),
};

const gauss = (hr, a, b, mu, sig) => a + b * Math.exp(-0.5 * Math.pow((hr - mu) / sig, 2));
const drawBgIf = (ctx, t) => { if (!transparent && !params.skip_background) drawDeckBackground(ctx, W, H, theme, TOTAL_DUR > 0 ? t / TOTAL_DUR : 0, inset, { transparent, chromeMode }); };

function renderLegacyFrame(ctx, rc, f) {
  const t = f / FPS, p = FRAMES > 1 ? f / (FRAMES - 1) : 0, font = theme.font || FONT;
  drawDeckBackground(ctx, W, H, theme, p, inset, { transparent, chromeMode });
  ctx.save();
  ctx.font = `700 15px ${font}`; ctx.fillStyle = theme.accent; ctx.fillText('MOTION EDITORIAL  ·  ROUGH.JS + D3 + MAGIC MOVE', 54, 62);
  ctx.font = `900 36px ${font}`; ctx.fillStyle = theme.ink; ctx.fillText(mode === 'reset_shot' ? '睡前 30 分钟暗光复位方案' : '蓝光 460nm 如何在深夜欺骗大脑？', 56, 114);
  ctx.restore();
  const x = mode === 'reset_shot' ? 602 : 492, y = 168, w = mode === 'reset_shot' ? 624 : 734, h = 420;
  rc.rectangle(x, y, w, h, { seed: 201, roughness: 0.85, stroke: theme.cardStroke, strokeWidth: 2.5, fill: theme.card, fillStyle: 'solid' });
  const xs = scaleLinear().domain([20, 30]).range([x + 64, x + w - 34]), ys = scaleLinear().domain([0, 1.05]).range([y + h - 74, y + 54]);
  const showResetT = mode === 'reset_shot' ? clamp01((t - 0.7) / 2.6) : clamp01((t - 8.4) / 2.6);
  const morphT = mode === 'reset_shot' ? 1.0 : clamp01((t - 4.2) / 3.2);
  const pts = Array.from({ length: 51 }, (_, i) => {
    const hr = 20 + (10 * i) / 50, base = gauss(hr, 0.08, 0.88, 27.0, 2.9), supp = gauss(hr, 0.06, 0.42, 28.6, 3.1), rec = gauss(hr, 0.08, 0.82, 27.2, 2.85);
    return { hr, base, cur: showResetT > 0 ? lerp(supp, rec, easeInOutCubic(showResetT)) : lerp(base, supp, easeInOutCubic(morphT)) };
  });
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
  const shotT = f / FPS, firstStart = Number(deck.scenes[0]?.t_start ?? 0);
  const t = (TIME_OFFSET > 0 && firstStart >= TIME_OFFSET - 1e-3) ? (TIME_OFFSET + shotT) : shotT;
  const globalP = FRAMES > 1 ? f / (FRAMES - 1) : 0, scenes = deck.scenes;
  const active = scenes.find((s) => t >= Number(s.t_start ?? 0) && t < Number(s.t_end ?? TOTAL_DUR + TIME_OFFSET + 1)) || scenes[scenes.length - 1];
  const sStart = Number(active.t_start ?? 0), sDur = Math.max(0.2, Number(active.t_end ?? (sStart + TOTAL_DUR)) - sStart), localT = Math.max(0, t - sStart);
  drawDeckBackground(ctx, W, H, theme, globalP, inset, { transparent, chromeMode });
  renderDeckScene(ctx, rc, active, theme, W, H, localT, sDur, inset, sdk);
  if (!transparent && scenes.length > 1 && localT < 0.22 && sStart > 0.05) {
    ctx.save(); ctx.fillStyle = theme.bg0; ctx.globalAlpha = 0.65 * (1 - localT / 0.22); ctx.fillRect(0, 0, W, inset ? H : H - 118); ctx.restore();
  }
  if (!transparent && !inset && chromeMode !== 'external' && chromeMode !== 'none' && cues.length === 0) {
    ctx.save(); ctx.font = `600 13px ${theme.font || FONT}`; ctx.fillStyle = theme.muted; ctx.fillText(`OPL AutoCast · motion_editorial v3 · t=${t.toFixed(2)}s / ${TOTAL_DUR.toFixed(2)}s`, 52, H - 22); ctx.restore();
  }
  if (!inset && chromeMode !== 'external' && chromeMode !== 'none' && cues.length > 0) drawSubtitleBar(ctx, cues, TIME_OFFSET + shotT, theme, W, H);
}

const writeChunk = (buf) => process.stdout.write(buf) ? Promise.resolve() : new Promise((res, rej) => { process.stdout.once('drain', res); process.stdout.once('error', rej); });

async function main() {
  let wholeSceneRunner = null;
  if (resolvedWholeScriptPath) {
    const mod = await import(pathToFileURL(resolvedWholeScriptPath).href);
    if (typeof mod.createScene === 'function') {
      const inst = await mod.createScene(sdk, params);
      wholeSceneRunner = (ctx, rc, t) => { drawBgIf(ctx, t); return typeof inst?.render === 'function' ? inst.render(ctx, rc, t, TOTAL_DUR) : inst?.update?.(ctx, rc, t, TOTAL_DUR); };
    } else if (typeof (mod.renderScene || mod.default) === 'function') {
      const fn = mod.renderScene || mod.default;
      wholeSceneRunner = (ctx, rc, t) => { drawBgIf(ctx, t); return fn(ctx, rc, params, sdk, t, TOTAL_DUR); };
    } else throw new Error(`motion_editorial scene_script ${params.scene_script} must export renderScene(ctx, rc, params, sdk, t, dur) or createScene(sdk, params)`);
  }
  if (isDeckMode) {
    for (const s of deck.scenes) {
      if (s.kind === 'official_standard_map' && s._resolvedMapPath) s._loadedMapImg = await loadImage(s._resolvedMapPath);
      else if (s.kind === 'custom_module' && s._resolvedModulePath) {
        const mod = await import(pathToFileURL(s._resolvedModulePath).href);
        if (typeof (mod.renderScene || mod.default) !== 'function') throw new Error(`custom_module "${s.module_path}" must export renderScene(ctx, rc, scene, sdk, localT, dur)`);
        s._customModule = mod;
      }
    }
  }
  const canvas = new Canvas(W, H), ctx = canvas.getContext('2d'), rc = rough.canvas(canvas), hdr = Buffer.alloc(4);
  console.error(JSON.stringify({ event: 'engine_ready', engine: 'motion_editorial', version: '3.0.0', width: W, height: H, fps: FPS, frames: FRAMES, time_offset_sec: TIME_OFFSET, transparent, chrome_mode: chromeMode, whole_script: Boolean(wholeSceneRunner), deck: isDeckMode, cues: cues.length, inset, theme: theme.id, preset_id: resolvedTokens.preset_id }));
  for (let f = 0; f < FRAMES; f++) {
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, W, H);
    if (wholeSceneRunner) await wholeSceneRunner(ctx, rc, f / FPS);
    else if (isDeckMode) renderDeckFrame(ctx, rc, f);
    else renderLegacyFrame(ctx, rc, f);
    const img = ctx.getImageData(0, 0, W, H); hdr.writeUInt32LE(f, 0);
    await writeChunk(hdr); await writeChunk(Buffer.from(img.data.buffer, img.data.byteOffset, img.data.byteLength));
  }
  process.stdout.end();
}
main().catch((err) => { console.error(err?.stack || err); process.exit(1); });
