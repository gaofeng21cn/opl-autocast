// Unified Stage Chrome transparent stream generator (`stage_chrome.mjs` v3.0.0).
// Decouples stage framing, Verbatim bilingual subtitles (`y=666`), and `Evidence Micro-Pill` (`y=606`)
// from individual animation content engines.
//
// Protocol:
// - Default: writes `[u32le frameIndex][RGBA bytes]` to stdout (`raw_rgba_stream` compatible).
// - `--raw-rgba` (or `cfg.raw_rgba === true`): writes pure raw `[RGBA bytes]` to stdout for direct
//   zero-disk FFmpeg `-f rawvideo -pix_fmt rgba -i pipe:0` streaming overlay.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveThemeTokens } from './theme_tokens.mjs';

const SHARED_DIR = path.dirname(fileURLToPath(import.meta.url));
export const STAGE_CHROME_SEMVER = '3.0.0';

function expandEnvVars(raw) {
  return String(raw || '').replace(/\$([A-Za-z_][A-Za-z0-9_]*)/g, (_, k) => process.env[k] || '');
}

export function parseSrtTimestamp(raw) {
  const m = String(raw || '').trim().match(/(\d+):(\d+):(\d+)[,.](\d+)/);
  if (!m) return 0;
  return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000;
}

export function parseSrtContent(rawContent) {
  const raw = String(rawContent || '').replace(/\r\n/g, '\n');
  const cues = [];
  for (const blk of raw.split(/\n{2,}/)) {
    const lines = blk.trim().split('\n').map((l) => l.trim()).filter(Boolean);
    if (lines.length < 2) continue;
    const arrowIdx = lines.findIndex((l) => l.includes('-->'));
    if (arrowIdx < 0) continue;
    const [a, b] = lines[arrowIdx].split('-->');
    const textLines = lines.slice(arrowIdx + 1);
    if (textLines.length === 0) continue;
    cues.push({
      start: parseSrtTimestamp(a),
      end: parseSrtTimestamp(b),
      primary: textLines[0] || '',
      secondary: textLines[1] || '',
      evidence_ref: '',
    });
  }
  return cues;
}

export function normalizeCueItem(item) {
  if (!item || typeof item !== 'object') return null;
  const start = Number(item.start ?? item.t_start ?? item.startSec ?? 0);
  const end = Number(item.end ?? item.t_end ?? item.endSec ?? (start + Number(item.duration ?? 2.5)));
  const primary = String(item.primary ?? item.text ?? item.zh ?? '').trim();
  const secondary = String(item.secondary ?? item.subtext ?? item.en ?? '').trim();
  const evidenceRef = String(item.evidence_ref ?? item.evidenceRef ?? item.citation ?? '').trim();
  if (!primary && !secondary && !evidenceRef) return null;
  return {
    start: Number.isFinite(start) ? start : 0,
    end: Number.isFinite(end) ? end : start + 2.5,
    primary,
    secondary,
    evidence_ref: evidenceRef,
  };
}

export function loadChromeCues(cfg) {
  // Priority: inline `cues` > `cues_path` > `subtitles_srt` (SSOT §4.3)
  if (Array.isArray(cfg.cues) && cfg.cues.length > 0) {
    return cfg.cues.map(normalizeCueItem).filter(Boolean);
  }
  const cuesPath = expandEnvVars(cfg.cues_path);
  if (cuesPath && fs.existsSync(cuesPath)) {
    const doc = JSON.parse(fs.readFileSync(cuesPath, 'utf8'));
    const arr = Array.isArray(doc)
      ? doc
      : (Array.isArray(doc.cues) ? doc.cues : (Array.isArray(doc.subtitles) ? doc.subtitles : (Array.isArray(doc.segments) ? doc.segments : [])));
    const parsed = arr.map(normalizeCueItem).filter(Boolean);
    if (parsed.length > 0) return parsed;
  }
  const srtPath = expandEnvVars(cfg.subtitles_srt);
  if (srtPath && fs.existsSync(srtPath)) {
    return parseSrtContent(fs.readFileSync(srtPath, 'utf8'));
  }
  return [];
}

function fitFontSize(ctx, text, basePx, minPx, weight, fontFamily, maxWidth) {
  if (!text) return basePx;
  let size = basePx;
  while (size > minPx) {
    ctx.font = `${weight} ${size}px ${fontFamily}`;
    if (ctx.measureText(text).width <= maxWidth) break;
    size -= 1;
  }
  return size;
}

function drawEvidenceMicroPill(ctx, W, pillCenterY, evidenceText, tokens, fontFamily, scaleX, scaleY) {
  if (!evidenceText) return;
  const pal = tokens.palette || {};
  const maxW = W - Math.round(96 * scaleX);
  const fontSize = fitFontSize(ctx, evidenceText, Math.max(11, Math.round(13 * scaleY)), 10, 700, fontFamily, maxW - 36);
  ctx.save();
  ctx.font = `700 ${fontSize}px ${fontFamily}`;
  const textW = Math.min(maxW - 34, ctx.measureText(evidenceText).width);
  const pillW = Math.round(textW + 34 * scaleX);
  const pillH = Math.max(22, Math.round(26 * scaleY));
  const px = Math.round((W - pillW) / 2);
  const py = Math.round(pillCenterY - pillH / 2);

  ctx.fillStyle = pal.badge_bg || 'rgba(43, 30, 20, 0.94)';
  ctx.strokeStyle = pal.badge_stroke || '#D4A359';
  ctx.lineWidth = Math.max(1.2, 1.6 * scaleY);
  ctx.beginPath();
  ctx.roundRect(px, py, pillW, pillH, pillH / 2);
  ctx.fill();
  ctx.stroke();

  // Bronze-gold dot indicator
  const dotR = Math.max(3, 3.8 * scaleY);
  ctx.fillStyle = pal.badge_stroke || '#D4A359';
  ctx.beginPath();
  ctx.arc(px + Math.round(13 * scaleX), pillCenterY, dotR, 0, Math.PI * 2);
  ctx.fill();

  ctx.fillStyle = '#FFF7E6';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.fillText(evidenceText, px + Math.round(23 * scaleX), pillCenterY, maxW - 30);
  ctx.restore();
}

function drawVerbatimSubtitles(ctx, W, subtitleCenterY, cue, fontFamily, primaryColor, secondaryColor, maxTextWidth, scaleY) {
  if (!cue || (!cue.primary && !cue.secondary)) return;
  const hasPrimary = Boolean(cue.primary);
  const hasSecondary = Boolean(cue.secondary);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';

  if (hasPrimary && hasSecondary) {
    const pSize = fitFontSize(ctx, cue.primary, Math.max(15, Math.round(24 * scaleY)), 13, 800, fontFamily, maxTextWidth);
    ctx.font = `800 ${pSize}px ${fontFamily}`;
    ctx.fillStyle = primaryColor;
    ctx.fillText(cue.primary, W / 2, subtitleCenterY - Math.round(13 * scaleY), maxTextWidth);

    const sSize = fitFontSize(ctx, cue.secondary, Math.max(11, Math.round(15 * scaleY)), 10, 600, fontFamily, maxTextWidth);
    ctx.font = `600 ${sSize}px ${fontFamily}`;
    ctx.fillStyle = secondaryColor;
    ctx.fillText(cue.secondary, W / 2, subtitleCenterY + Math.round(18 * scaleY), maxTextWidth);
  } else if (hasPrimary) {
    const pSize = fitFontSize(ctx, cue.primary, Math.max(15, Math.round(25 * scaleY)), 13, 800, fontFamily, maxTextWidth);
    ctx.font = `800 ${pSize}px ${fontFamily}`;
    ctx.fillStyle = primaryColor;
    ctx.fillText(cue.primary, W / 2, subtitleCenterY, maxTextWidth);
  } else if (hasSecondary) {
    const sSize = fitFontSize(ctx, cue.secondary, Math.max(12, Math.round(18 * scaleY)), 11, 700, fontFamily, maxTextWidth);
    ctx.font = `700 ${sSize}px ${fontFamily}`;
    ctx.fillStyle = secondaryColor;
    ctx.fillText(cue.secondary, W / 2, subtitleCenterY, maxTextWidth);
  }
  ctx.restore();
}

export function renderChromeFrame(ctx, opts) {
  const {
    width: W,
    height: H,
    chromePreset,
    tokens,
    activeCue,
    progress,
  } = opts;

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, W, H);
  if (chromePreset === 'none') {
    return;
  }

  const pal = tokens.palette || {};
  const typo = tokens.typography || {};
  const layout = tokens.layout || {};
  const refW = Number(layout.width || 1280);
  const refH = Number(layout.height || 720);
  const scaleX = W / refW;
  const scaleY = H / refH;

  const padX = Math.round(Number(layout.padding_x ?? 42) * scaleX);
  const stageH = Math.round(Number(layout.stage_height ?? 556) * scaleY);
  const pillY = Math.round(Number(layout.evidence_pill_y ?? 606) * scaleY);
  const subY = Math.round(Number(layout.subtitle_y ?? 666) * scaleY);
  const fontCjk = typo.font_cjk || 'PingFang SC';
  const fontLatin = typo.font_latin || 'Inter';
  const fontFamily = `"${fontLatin}", "${fontCjk}", "Hiragino Sans GB", "Heiti SC", sans-serif`;
  const maxTextWidth = Math.max(120, W - padX * 2 - Math.round(24 * scaleX));

  if (chromePreset === 'papercut_walnut') {
    // Central viewport x=[sideW..W-sideW], y=[topH..stageH] stays 100% transparent (alpha = 0).
    const sideW = Math.max(4, Math.round(12 * scaleX));
    const topH = Math.max(3, Math.round(10 * scaleY));
    const sillH = Math.max(4, Math.round(14 * scaleY));
    const apronTop = stageH + sillH;

    // 1. Oak inner bevel rails around stage viewport
    ctx.save();
    ctx.fillStyle = pal.bevel || '#B28559';
    ctx.fillRect(0, 0, W, topH);
    ctx.fillRect(0, topH, sideW, stageH - topH);
    ctx.fillRect(W - sideW, topH, sideW, stageH - topH);
    ctx.fillRect(0, stageH, W, sillH);

    ctx.strokeStyle = pal.bevel_stroke || '#7A5B3E';
    ctx.lineWidth = Math.max(1, 2 * scaleY);
    ctx.strokeRect(sideW, topH, W - sideW * 2, stageH - topH);

    // 2. Opaque deep walnut bottom apron (y = stageH+sillH .. H)
    const grad = ctx.createLinearGradient(0, apronTop, 0, H);
    grad.addColorStop(0, pal.apron0 || '#63432B');
    grad.addColorStop(1, pal.apron1 || '#4C321E');
    ctx.fillStyle = grad;
    ctx.fillRect(0, apronTop, W, H - apronTop);

    // Subtle warm specular lip at top of walnut apron
    ctx.fillStyle = 'rgba(255, 236, 209, 0.16)';
    ctx.fillRect(0, apronTop, W, Math.max(1, Math.round(2 * scaleY)));
    ctx.restore();

    if (activeCue && activeCue.evidence_ref) {
      drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    }
    if (activeCue) {
      drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#FFF8EE', '#E7D7C1', maxTextWidth, scaleY);
    }
    return;
  }

  if (chromePreset === 'editorial_clean') {
    // Top thin magazine progress hairline
    const barH = Math.max(2, Math.round(4 * scaleY));
    ctx.save();
    ctx.fillStyle = 'rgba(24, 38, 66, 0.16)';
    ctx.fillRect(0, 0, W, barH);
    ctx.fillStyle = pal.accent || '#D9483B';
    ctx.fillRect(0, 0, Math.round(W * Math.max(0, Math.min(1, progress))), barH);
    ctx.restore();

    if (activeCue && activeCue.evidence_ref) {
      drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    }
    if (activeCue && (activeCue.primary || activeCue.secondary)) {
      const hasBoth = Boolean(activeCue.primary && activeCue.secondary);
      const bandH = Math.round((hasBoth ? 78 : 58) * scaleY);
      const bandY = Math.round(subY - bandH / 2);
      const bandX = padX;
      const bandW = W - padX * 2;
      ctx.save();
      ctx.fillStyle = 'rgba(20, 30, 50, 0.88)';
      ctx.strokeStyle = pal.badge_stroke || 'rgba(212, 163, 89, 0.52)';
      ctx.lineWidth = Math.max(1, 1.6 * scaleY);
      ctx.beginPath();
      ctx.roundRect(bandX, bandY, bandW, bandH, Math.round(12 * scaleY));
      ctx.fill();
      ctx.stroke();
      ctx.restore();
      drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#FFFDF9', '#CBD5E1', maxTextWidth - Math.round(24 * scaleX), scaleY);
    }
    return;
  }

  if (chromePreset === 'clinical_minimal') {
    const barTop = Math.round(624 * scaleY);
    ctx.save();
    const grad = ctx.createLinearGradient(0, barTop, 0, H);
    grad.addColorStop(0, 'rgba(15, 23, 42, 0.93)');
    grad.addColorStop(1, 'rgba(23, 37, 64, 0.96)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, barTop, W, H - barTop);

    // Crisp clinical divider + progress accent
    const lineH = Math.max(2, Math.round(2.5 * scaleY));
    ctx.fillStyle = 'rgba(148, 163, 184, 0.32)';
    ctx.fillRect(0, barTop, W, lineH);
    ctx.fillStyle = pal.accent || '#0284C7';
    ctx.fillRect(0, barTop, Math.round(W * Math.max(0, Math.min(1, progress))), lineH);
    ctx.restore();

    if (activeCue && activeCue.evidence_ref) {
      drawEvidenceMicroPill(ctx, W, pillY, activeCue.evidence_ref, tokens, fontFamily, scaleX, scaleY);
    }
    if (activeCue) {
      drawVerbatimSubtitles(ctx, W, subY, activeCue, fontFamily, '#F8FAFC', '#BAE6FD', maxTextWidth, scaleY);
    }
  }
}

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => {
    const onDrain = () => {
      process.stdout.off('error', onErr);
      resolve();
    };
    const onErr = (err) => {
      process.stdout.off('drain', onDrain);
      reject(err);
    };
    process.stdout.once('drain', onDrain);
    process.stdout.once('error', onErr);
  });
}

async function runCli() {
  const argv = process.argv.slice(2);
  const rawRgbaFlag = argv.includes('--raw-rgba');
  const cfgPath = argv.find((a) => !a.startsWith('--'));
  if (!cfgPath) {
    console.error('Usage: node stage_chrome.mjs <chrome_cfg.json> [--raw-rgba]');
    process.exit(1);
  }
  const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  const wbDir = path.resolve(cfg.workbench_dir || path.join(SHARED_DIR, '../../workbench'));
  const req = createRequire(path.join(wbDir, 'package.json'));
  const { Canvas } = req('skia-canvas');

  const W = Number(cfg.width || 1280);
  const H = Number(cfg.height || 720);
  const FPS = Number(cfg.fps || 24);
  const FRAMES = Math.max(1, Number(cfg.frames || Math.ceil(Number(cfg.duration || 1) * FPS)));
  const chromePreset = String(cfg.chrome_preset || 'papercut_walnut').trim();
  const rawRgba = Boolean(rawRgbaFlag || cfg.raw_rgba);
  const presetFallback =
    chromePreset === 'editorial_clean'
      ? 'editorial_ivory'
      : chromePreset === 'clinical_minimal'
        ? 'clinical_slate'
        : 'papercut_warm';
  const tokens = resolveThemeTokens(cfg.theme_preset || presetFallback, cfg.theme_tokens || null);
  const cues = loadChromeCues(cfg);

  const canvas = new Canvas(W, H);
  const ctx = canvas.getContext('2d');
  const hdr = Buffer.allocUnsafe(4);

  let lastStateKey = null;
  let cachedFrameBytes = null;

  for (let f = 0; f < FRAMES; f++) {
    const t = f / FPS;
    const progress = FRAMES > 1 ? f / (FRAMES - 1) : 1;
    let activeIdx = -1;
    for (let i = 0; i < cues.length; i++) {
      if (t >= cues[i].start - 0.02 && t <= cues[i].end + 0.04) {
        activeIdx = i;
        break;
      }
    }
    const progPx = (chromePreset === 'editorial_clean' || chromePreset === 'clinical_minimal')
      ? Math.round(W * progress)
      : 0;
    const stateKey = `${chromePreset}:${activeIdx}:${progPx}`;
    if (stateKey !== lastStateKey || !cachedFrameBytes) {
      renderChromeFrame(ctx, {
        width: W,
        height: H,
        chromePreset,
        tokens,
        activeCue: activeIdx >= 0 ? cues[activeIdx] : null,
        progress,
      });
      const img = ctx.getImageData(0, 0, W, H);
      cachedFrameBytes = Buffer.from(img.data.buffer, img.data.byteOffset, img.data.byteLength);
      lastStateKey = stateKey;
    }
    if (!rawRgba) {
      hdr.writeUInt32LE(f, 0);
      await writeChunk(hdr);
    }
    await writeChunk(cachedFrameBytes);
  }
  process.stdout.end();
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  runCli().catch((err) => {
    console.error(err?.stack || err);
    process.exit(1);
  });
}
