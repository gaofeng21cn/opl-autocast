// Hybrid Keyframe / FLF2V B-Roll + Deterministic Skia Vector HUD Engine Plugin (`raw_rgba_stream`):
// - Strict architectural separation: AI paints ONLY text-free organic atmosphere plates;
//   code overlays 100% sharp Chinese typography, circadian timeline, and scientific callouts.
// - Supports `broll_source: "keyframe_plates"` (offline deterministic crossfade + parallax + grain + bokeh)
//   and declares `optional_capabilities: ["comfyui_local"]` for future Wan 2.2 / MiniMax-H3 FLF2V swap-in.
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
const { Canvas, loadImage } = req('skia-canvas');

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const params = cfg.engine_params || {};
const mode = String(params.mode || 'full');
const plateStartPath = params.plate_start || '';
const plateEndPath = params.plate_end || '';
const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif';

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const lerp = (a, b, t) => a + (b - a) * t;
const smoothstep = (x) => {
  const t = clamp01(x);
  return t * t * (3 - 2 * t);
};

function drawCoverKenBurns(ctx, img, scale, ox, oy, alpha) {
  if (!img || alpha <= 0.005) return;
  const ir = img.width / img.height;
  const cr = W / H;
  let dw, dh;
  if (ir > cr) {
    dh = H * scale;
    dw = dh * ir;
  } else {
    dw = W * scale;
    dh = dw / ir;
  }
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.drawImage(img, (W - dw) / 2 + ox, (H - dh) / 2 + oy, dw, dh);
  ctx.restore();
}

function drawProceduralInkFallback(ctx, t, mix) {
  const g = ctx.createLinearGradient(0, 0, W, H);
  g.addColorStop(0, mix < 0.5 ? '#0C1732' : '#1A1F38');
  g.addColorStop(0.55, mix < 0.5 ? '#1B3568' : '#3C3245');
  g.addColorStop(1, mix < 0.5 ? '#081021' : '#704926');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, W, H);
  for (let i = 0; i < 6; i++) {
    const cx = W * (0.2 + i * 0.14) + Math.sin(t * 0.6 + i) * 60;
    const cy = H * (0.35 + (i % 2) * 0.25) + Math.cos(t * 0.5 + i) * 40;
    const rad = 180 + (i % 3) * 75;
    const rg = ctx.createRadialGradient(cx, cy, 10, cx, cy, rad);
    rg.addColorStop(0, mix < 0.5 ? 'rgba(96, 165, 250, 0.22)' : 'rgba(251, 191, 36, 0.24)');
    rg.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = rg;
    ctx.beginPath();
    ctx.arc(cx, cy, rad, 0, Math.PI * 2);
    ctx.fill();
  }
}

function drawAtmosphericMotes(ctx, t, warmMix) {
  ctx.save();
  for (let i = 0; i < 48; i++) {
    const s1 = Math.sin(i * 91.7) * 0.5 + 0.5;
    const s2 = Math.cos(i * 53.3) * 0.5 + 0.5;
    const x = ((s1 * W + t * (12 + (i % 5) * 4) * (i % 2 === 0 ? 1 : -1)) % W + W) % W;
    const y = ((s2 * H - t * (9 + (i % 4) * 3)) % H + H) % H;
    const r = 1.6 + (i % 4) * 1.4;
    const op = 0.22 + 0.42 * (0.5 + 0.5 * Math.sin(t * 2.3 + i));
    ctx.fillStyle = warmMix > 0.5
      ? `rgba(254, 226, 148, ${op * 0.72})`
      : `rgba(147, 197, 253, ${op * 0.65})`;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.restore();
}

function drawVectorHud(ctx, t, p, warmMix) {
  // Subtle dark editorial scrim on left & bottom for crisp readability over painterly art
  const scrim = ctx.createLinearGradient(0, 0, W * 0.62, 0);
  scrim.addColorStop(0, 'rgba(6, 10, 22, 0.72)');
  scrim.addColorStop(1, 'rgba(6, 10, 22, 0.0)');
  ctx.fillStyle = scrim;
  ctx.fillRect(0, 0, W, H);

  const botScrim = ctx.createLinearGradient(0, H - 200, 0, H);
  botScrim.addColorStop(0, 'rgba(6, 10, 22, 0.0)');
  botScrim.addColorStop(0.55, 'rgba(6, 10, 22, 0.56)');
  botScrim.addColorStop(1, 'rgba(6, 10, 22, 0.90)');
  ctx.fillStyle = botScrim;
  ctx.fillRect(0, H - 200, W, 200);

  ctx.save();
  ctx.font = `700 15px ${FONT}`;
  ctx.fillStyle = warmMix > 0.45 ? '#FCD34D' : '#93C5FD';
  ctx.fillText('HYBRID WATERCOLOR + VECTOR HUD  ·  AI 管氛围质感 · 代码矢量精准标注', 58, 60);

  ctx.font = `900 40px ${FONT}`;
  ctx.fillStyle = '#F8FAFC';
  const title = mode === 'outro_shot'
    ? '关灯前的 30 分钟，留给月光与暖灯'
    : (warmMix < 0.45 ? '冷蓝光晕漫入眼底，大脑误判正午' : '换成一盏柔和暖灯，睡意自然归位');
  ctx.fillText(title, 58, 114);

  // Delicate crisp translucent metric pill
  ctx.fillStyle = 'rgba(15, 23, 42, 0.56)';
  ctx.strokeStyle = warmMix > 0.45 ? 'rgba(252, 211, 77, 0.55)' : 'rgba(147, 197, 253, 0.55)';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.roundRect(58, 148, 360, 74, 14);
  ctx.fill();
  ctx.stroke();

  ctx.font = `600 16px ${FONT}`;
  ctx.fillStyle = '#CBD5E1';
  ctx.fillText(warmMix < 0.45 ? '主波段刺激 · 抑制褪黑素' : '色温回落 · 恢复自然分泌节律', 82, 178);
  ctx.font = `900 24px ${FONT}`;
  ctx.fillStyle = warmMix < 0.45 ? '#60A5FA' : '#FCD34D';
  ctx.fillText(warmMix < 0.45 ? '460–480 nm  |  延迟 +90 min' : '< 2700 K  |  缓冲 30 min', 82, 208);

  // Precision bottom circadian timeline bar
  const tx0 = 58, tx1 = W - 58, ty = H - 68;
  ctx.strokeStyle = 'rgba(226, 232, 240, 0.35)';
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(tx0, ty);
  ctx.lineTo(tx1, ty);
  ctx.stroke();

  const curX = lerp(tx0, tx1, p);
  const barG = ctx.createLinearGradient(tx0, 0, tx1, 0);
  barG.addColorStop(0, '#3B82F6');
  barG.addColorStop(0.55, '#818CF8');
  barG.addColorStop(1, '#FBBF24');
  ctx.strokeStyle = barG;
  ctx.lineWidth = 5;
  ctx.beginPath();
  ctx.moveTo(tx0, ty);
  ctx.lineTo(curX, ty);
  ctx.stroke();

  ctx.fillStyle = '#F8FAFC';
  ctx.beginPath();
  ctx.arc(curX, ty, 7, 0, Math.PI * 2);
  ctx.fill();

  const marks = [[0, '22:00 放下手机'], [0.42, '22:30 切换暖光'], [0.75, '23:00 褪黑素爬升'], [1.0, '23:30 深度入睡']];
  ctx.font = `700 15px ${FONT}`;
  marks.forEach(([u, lbl], i) => {
    const mx = lerp(tx0, tx1, u);
    ctx.textAlign = i === 0 ? 'left' : i === marks.length - 1 ? 'right' : 'center';
    ctx.fillStyle = p >= u - 0.02 ? '#FFFFFF' : 'rgba(226, 232, 240, 0.84)';
    ctx.fillText(lbl, mx, ty + 25);
  });

  ctx.textAlign = 'left';
  ctx.font = `600 13px ${FONT}`;
  ctx.fillStyle = 'rgba(226, 232, 240, 0.72)';
  ctx.fillText(`OPL AutoCast Plugin #7 · hybrid_flf_broll · t=${t.toFixed(2)}s / ${TOTAL_DUR.toFixed(2)}s`, 58, H - 18);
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
  let imgStart = null;
  let imgEnd = null;
  if (plateStartPath && fs.existsSync(plateStartPath)) {
    imgStart = await loadImage(fs.readFileSync(plateStartPath));
  }
  if (plateEndPath && fs.existsSync(plateEndPath)) {
    imgEnd = await loadImage(fs.readFileSync(plateEndPath));
  }
  const hasPlates = Boolean(imgStart || imgEnd);
  const canvas = new Canvas(W, H);
  const ctx = canvas.getContext('2d');
  const hdr = Buffer.alloc(4);

  console.error(JSON.stringify({ event: 'engine_ready', engine: 'hybrid_flf_broll', width: W, height: H, fps: FPS, frames: FRAMES, hasPlates, mode }));

  for (let f = 0; f < FRAMES; f++) {
    const t = f / FPS;
    const p = FRAMES > 1 ? f / (FRAMES - 1) : 0;
    const warmMix = mode === 'outro_shot' ? smoothstep(p * 1.15 + 0.15) : smoothstep((p - 0.34) / 0.34);

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, W, H);

    if (hasPlates) {
      // Smooth Ken Burns + cinematic dip-to-midnight transition (eliminates double-head alpha ghosting!)
      const cutU = mode === 'outro_shot' ? 0.08 : 0.48;
      const halfWin = mode === 'outro_shot' ? 0.08 : 0.14;
      const useEnd = p >= cutU;
      if (!useEnd && imgStart) {
        const p1 = clamp01(p / Math.max(0.01, cutU));
        drawCoverKenBurns(ctx, imgStart, 1.04 + p1 * 0.06, lerp(-14, 10, p1), lerp(6, -6, p1), 1.0);
      } else if (imgEnd) {
        const p2 = clamp01((p - cutU) / Math.max(0.01, 1 - cutU));
        drawCoverKenBurns(ctx, imgEnd, 1.09 - p2 * 0.05, lerp(12, -10, p2), lerp(-5, 6, p2), 1.0);
      } else if (imgStart) {
        drawCoverKenBurns(ctx, imgStart, 1.05 + p * 0.06, 0, 0, 1.0);
      }
      // Dip-to-midnight amber-indigo veil during transition window (zero ghosting!)
      if (imgStart && imgEnd && mode !== 'outro_shot') {
        const dist = Math.abs(p - cutU);
        if (dist < halfWin) {
          const veil = Math.pow(1 - dist / halfWin, 1.4);
          ctx.fillStyle = `rgba(9, 14, 29, ${0.96 * veil})`;
          ctx.fillRect(0, 0, W, H);
          const halo = ctx.createRadialGradient(W * 0.5, H * 0.5, 20, W * 0.5, H * 0.5, W * 0.55);
          halo.addColorStop(0, `rgba(245, 158, 11, ${0.18 * veil})`);
          halo.addColorStop(1, 'rgba(9, 14, 29, 0)');
          ctx.fillStyle = halo;
          ctx.fillRect(0, 0, W, H);
        }
      }
    } else {
      drawProceduralInkFallback(ctx, t, warmMix);
    }

    drawAtmosphericMotes(ctx, t, warmMix);
    drawVectorHud(ctx, t, p, warmMix);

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
