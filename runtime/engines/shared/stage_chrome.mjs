// Unified Stage Chrome transparent stream generator (`stage_chrome.mjs` v3.0.0).
// Default: `[u32le frameIndex][RGBA]`; `--raw-rgba` / `cfg.raw_rgba === true`: raw `[RGBA]`.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveThemeTokens } from './theme_tokens.mjs';

const SHARED_DIR = path.dirname(fileURLToPath(import.meta.url));
export const STAGE_CHROME_SEMVER = '3.0.0';
const expandEnv = (raw) => String(raw || '').replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');

export function parseSrtTimestamp(raw) {
  const m = String(raw || '').trim().match(/(\d+):(\d+):(\d+)[,.](\d+)/);
  return m ? Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000 : 0;
}

export function parseSrtContent(rawContent) {
  const cues = [];
  for (const blk of String(rawContent || '').replace(/\r\n/g, '\n').split(/\n{2,}/)) {
    const lines = blk.trim().split('\n').map((l) => l.trim()).filter(Boolean);
    const arrowIdx = lines.findIndex((l) => l.includes('-->'));
    if (lines.length < 2 || arrowIdx < 0) continue;
    const textLines = lines.slice(arrowIdx + 1);
    if (!textLines.length) continue;
    const [a, b] = lines[arrowIdx].split('-->');
    cues.push({ start: parseSrtTimestamp(a), end: parseSrtTimestamp(b), primary: textLines[0] || '', secondary: textLines[1] || '', evidence_ref: '' });
  }
  return cues;
}

export function normalizeCueItem(item) {
  if (!item || typeof item !== 'object') return null;
  const start = Number(item.start ?? item.t_start ?? item.startSec ?? 0);
  const end = Number(item.end ?? item.t_end ?? item.endSec ?? (start + Number(item.duration ?? 2.5)));
  const primary = String(item.primary ?? item.text ?? item.zh ?? '').trim();
  const secondary = String(item.secondary ?? item.subtext ?? item.en ?? '').trim();
  const evidence_ref = String(item.evidence_ref ?? item.evidenceRef ?? item.citation ?? '').trim();
  if (!primary && !secondary && !evidence_ref) return null;
  return { start: Number.isFinite(start) ? start : 0, end: Number.isFinite(end) ? end : start + 2.5, primary, secondary, evidence_ref };
}

export function loadChromeCues(cfg) {
  if (Array.isArray(cfg.cues) && cfg.cues.length > 0) return cfg.cues.map(normalizeCueItem).filter(Boolean);
  const cuesPath = expandEnv(cfg.cues_path);
  if (cuesPath && fs.existsSync(cuesPath)) {
    const doc = JSON.parse(fs.readFileSync(cuesPath, 'utf8'));
    const arr = Array.isArray(doc) ? doc : (doc.cues || doc.subtitles || doc.segments || []);
    const parsed = Array.isArray(arr) ? arr.map(normalizeCueItem).filter(Boolean) : [];
    if (parsed.length > 0) return parsed;
  }
  const srtPath = expandEnv(cfg.subtitles_srt);
  return (srtPath && fs.existsSync(srtPath)) ? parseSrtContent(fs.readFileSync(srtPath, 'utf8')) : [];
}

function fitFontSize(ctx, text, basePx, minPx, weight, fontFamily, maxWidth) {
  let size = basePx;
  while (text && size > minPx) { ctx.font = `${weight} ${size}px ${fontFamily}`; if (ctx.measureText(text).width <= maxWidth) break; size -= 1; }
  return size;
}

function drawEvidenceMicroPill(ctx, W, pillCenterY, evidenceText, tokens, fontFamily, scaleX, scaleY) {
  if (!evidenceText) return;
  const pal = tokens.palette || {}, maxW = W - Math.round(96 * scaleX);
  const fontSize = fitFontSize(ctx, evidenceText, Math.max(11, Math.round(13 * scaleY)), 10, 700, fontFamily, maxW - 36);
  ctx.save(); ctx.font = `700 ${fontSize}px ${fontFamily}`;
  const pillW = Math.round(Math.min(maxW - 34, ctx.measureText(evidenceText).width) + 34 * scaleX);
  const pillH = Math.max(22, Math.round(26 * scaleY)), px = Math.round((W - pillW) / 2), py = Math.round(pillCenterY - pillH / 2);
  ctx.fillStyle = pal.badge_bg || 'rgba(43, 30, 20, 0.94)'; ctx.strokeStyle = pal.badge_stroke || '#D4A359'; ctx.lineWidth = Math.max(1.2, 1.6 * scaleY);
  ctx.beginPath(); ctx.roundRect(px, py, pillW, pillH, pillH / 2); ctx.fill(); ctx.stroke();
  ctx.fillStyle = pal.badge_stroke || '#D4A359'; ctx.beginPath(); ctx.arc(px + Math.round(13 * scaleX), pillCenterY, Math.max(3, 3.8 * scaleY), 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = '#FFF7E6'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.fillText(evidenceText, px + Math.round(23 * scaleX), pillCenterY, maxW - 30);
  ctx.restore();
}

function drawVerbatimSubtitles(ctx, W, subY, cue, fontFamily, pCol, sCol, maxW, scaleY) {
  if (!cue || (!cue.primary && !cue.secondary)) return;
  ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  const drawLine = (txt, base, min, wt, col, dy) => {
    const sz = fitFontSize(ctx, txt, Math.max(min + 2, Math.round(base * scaleY)), min, wt, fontFamily, maxW);
    ctx.font = `${wt} ${sz}px ${fontFamily}`; ctx.fillStyle = col; ctx.fillText(txt, W / 2, subY + dy, maxW);
  };
  if (cue.primary && cue.secondary) { drawLine(cue.primary, 24, 13, 800, pCol, -Math.round(13 * scaleY)); drawLine(cue.secondary, 15, 10, 600, sCol, Math.round(18 * scaleY)); }
  else if (cue.primary) drawLine(cue.primary, 25, 13, 800, pCol, 0);
  else drawLine(cue.secondary, 18, 11, 700, sCol, 0);
  ctx.restore();
}

export function renderChromeFrame(ctx, { width: W, height: H, chromePreset, tokens, activeCue, progress }) {
  ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, W, H);
  if (chromePreset === 'none') return;
  const pal = tokens.palette || {}, typo = tokens.typography || {}, layout = tokens.layout || {};
  const scaleX = W / Number(layout.width || 1280), scaleY = H / Number(layout.height || 720);
  const padX = Math.round(Number(layout.padding_x ?? 42) * scaleX), stageH = Math.round(Number(layout.stage_height ?? 556) * scaleY);
  const pillY = Math.round(Number(layout.evidence_pill_y ?? 606) * scaleY), subY = Math.round(Number(layout.subtitle_y ?? 666) * scaleY);
  const fontFamily = `"${typo.font_latin || 'Inter'}", "${typo.font_cjk || 'PingFang SC'}", "Hiragino Sans GB", "Heiti SC", sans-serif`;
  const maxW = Math.max(120, W - padX * 2 - Math.round(24 * scaleX));
  const clampedP = Math.max(0, Math.min(1, progress));

  if (chromePreset === 'papercut_walnut') {
    const sideW = Math.max(4, Math.round(12 * scaleX)), topH = Math.max(3, Math.round(10 * scaleY)), sillH = Math.max(4, Math.round(14 * scaleY)), apronTop = stageH + sillH;
    ctx.save();
    ctx.fillStyle = pal.bevel || '#B28559';
    ctx.fillRect(0, 0, W, topH); ctx.fillRect(0, topH, sideW, stageH - topH); ctx.fillRect(W - sideW, topH, sideW, stageH - topH); ctx.fillRect(0, stageH, W, sillH);
    ctx.strokeStyle = pal.bevel_stroke || '#7A5B3E'; ctx.lineWidth = Math.max(1, 2 * scaleY); ctx.strokeRect(sideW, topH, W - sideW * 2, stageH - topH);
    const grad = ctx.createLinearGradient(0, apronTop, 0, H); grad.addColorStop(0, pal.apron0 || '#63432B'); grad.addColorStop(1, pal.apron1 || '#4C321E');
    ctx.fillStyle = grad; ctx.fillRect(0, apronTop, W, H - apronTop);
    ctx.fillStyle = 'rgba(255, 236, 209, 0.16)'; ctx.fillRect(0, apronTop, W, Math.max(1, Math.round(2 * scaleY)));
    ctx.restore();
    if (activeCue?.evidence_ref) drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    if (activeCue) drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#FFF8EE', '#E7D7C1', maxW, scaleY);
    return;
  }
  if (chromePreset === 'editorial_clean') {
    const barH = Math.max(2, Math.round(4 * scaleY));
    ctx.save(); ctx.fillStyle = 'rgba(24, 38, 66, 0.16)'; ctx.fillRect(0, 0, W, barH); ctx.fillStyle = pal.accent || '#D9483B'; ctx.fillRect(0, 0, Math.round(W * clampedP), barH); ctx.restore();
    if (activeCue?.evidence_ref) drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    if (activeCue && (activeCue.primary || activeCue.secondary)) {
      const bandH = Math.round(((activeCue.primary && activeCue.secondary) ? 78 : 58) * scaleY);
      ctx.save(); ctx.fillStyle = 'rgba(20, 30, 50, 0.88)'; ctx.strokeStyle = pal.badge_stroke || 'rgba(212, 163, 89, 0.52)'; ctx.lineWidth = Math.max(1, 1.6 * scaleY);
      ctx.beginPath(); ctx.roundRect(padX, Math.round(subY - bandH / 2), W - padX * 2, bandH, Math.round(12 * scaleY)); ctx.fill(); ctx.stroke(); ctx.restore();
      drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#FFFDF9', '#CBD5E1', maxW - Math.round(24 * scaleX), scaleY);
    }
    return;
  }
  if (chromePreset === 'clinical_minimal') {
    const barTop = Math.round(624 * scaleY), lineH = Math.max(2, Math.round(2.5 * scaleY));
    ctx.save();
    const grad = ctx.createLinearGradient(0, barTop, 0, H); grad.addColorStop(0, 'rgba(15, 23, 42, 0.93)'); grad.addColorStop(1, 'rgba(23, 37, 64, 0.96)');
    ctx.fillStyle = grad; ctx.fillRect(0, barTop, W, H - barTop);
    ctx.fillStyle = 'rgba(148, 163, 184, 0.32)'; ctx.fillRect(0, barTop, W, lineH);
    ctx.fillStyle = pal.accent || '#0284C7'; ctx.fillRect(0, barTop, Math.round(W * clampedP), lineH);
    ctx.restore();
    if (activeCue?.evidence_ref) drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    if (activeCue) drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#F8FAFC', '#BAE6FD', maxW, scaleY);
  }
}

const writeChunk = (buf) => process.stdout.write(buf) ? Promise.resolve() : new Promise((resolve, reject) => {
  const onDrain = () => { process.stdout.off('error', onErr); resolve(); };
  const onErr = (err) => { process.stdout.off('drain', onDrain); reject(err); };
  process.stdout.once('drain', onDrain); process.stdout.once('error', onErr);
});

async function runCli() {
  const argv = process.argv.slice(2), rawRgbaFlag = argv.includes('--raw-rgba'), cfgPath = argv.find((a) => !a.startsWith('--'));
  if (!cfgPath) { console.error('Usage: node stage_chrome.mjs <chrome_cfg.json> [--raw-rgba]'); process.exit(1); }
  const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  const wbDir = path.resolve(cfg.workbench_dir || path.join(SHARED_DIR, '../../workbench'));
  const { Canvas } = createRequire(path.join(wbDir, 'package.json'))('skia-canvas');
  const W = Number(cfg.width || 1280), H = Number(cfg.height || 720), FPS = Number(cfg.fps || 24);
  const FRAMES = Math.max(1, Number(cfg.frames || Math.ceil(Number(cfg.duration || 1) * FPS)));
  const chromePreset = String(cfg.chrome_preset || 'papercut_walnut').trim(), rawRgba = Boolean(rawRgbaFlag || cfg.raw_rgba);
  const fallback = chromePreset === 'editorial_clean' ? 'editorial_ivory' : (chromePreset === 'clinical_minimal' ? 'clinical_slate' : 'papercut_warm');
  const tokens = resolveThemeTokens(cfg.theme_preset || fallback, cfg.theme_tokens || null), cues = loadChromeCues(cfg);
  const canvas = new Canvas(W, H), ctx = canvas.getContext('2d'), hdr = Buffer.allocUnsafe(4);
  let lastKey = null, cached = null;
  for (let f = 0; f < FRAMES; f++) {
    const t = f / FPS, progress = FRAMES > 1 ? f / (FRAMES - 1) : 1;
    const activeIdx = cues.findIndex((c) => t >= c.start - 0.02 && t <= c.end + 0.04);
    const progPx = (chromePreset === 'editorial_clean' || chromePreset === 'clinical_minimal') ? Math.round(W * progress) : 0;
    const key = `${chromePreset}:${activeIdx}:${progPx}`;
    if (key !== lastKey || !cached) {
      renderChromeFrame(ctx, { width: W, height: H, chromePreset, tokens, activeCue: activeIdx >= 0 ? cues[activeIdx] : null, progress });
      const img = ctx.getImageData(0, 0, W, H);
      cached = Buffer.from(img.data.buffer, img.data.byteOffset, img.data.byteLength); lastKey = key;
    }
    if (!rawRgba) { hdr.writeUInt32LE(f, 0); await writeChunk(hdr); }
    await writeChunk(cached);
  }
  process.stdout.end();
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runCli().catch((err) => { console.error(err?.stack || err); process.exit(1); });
}
