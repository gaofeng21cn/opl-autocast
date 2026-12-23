// Soft Rig 2D Engine Plugin (`raw_rgba_stream`):
// Rive / Rev2D inspired articulated soft-body character animation with:
// - Closed-form underdamped second-order spring physics (pure function of time `t`)
// - Continuous Bezier spine bending (zero hard-cut joint seams)
// - Facial micro-expression state machine (natural blink cycle, brow tension, gaze tracking, speech lip oscillation)
// - Dual-temperature rim lighting (warm bedside lamp vs cold 460nm smartphone blue glow)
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

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const FONT = '"PingFang SC", "Hiragino Sans GB", "Heiti SC", sans-serif';
const mode = String((cfg.engine_params || {}).mode || 'full');

const clamp01 = (v) => Math.max(0, Math.min(1, v));
const lerp = (a, b, t) => a + (b - a) * t;
const easeInOut = (x) => {
  const t = clamp01(x);
  return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
};

// Closed-form underdamped spring response to impulse at t0 (100% stateless & deterministic!)
function springPulse(t, t0, amp = 1.0, zeta = 0.28, omega = 9.5) {
  if (t < t0) return 0;
  const dt = t - t0;
  const wd = omega * Math.sqrt(1 - zeta * zeta);
  return amp * Math.exp(-zeta * omega * dt) * Math.sin(wd * dt);
}

function drawBedroomBackdrop(ctx, t, phoneMix, lampMix) {
  const sky = ctx.createLinearGradient(0, 0, 0, H);
  sky.addColorStop(0, '#0C1428');
  sky.addColorStop(0.58, '#13203C');
  sky.addColorStop(1, '#1B243B');
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, W, H);

  // Bedroom window with soft moonlight and distant city bokeh
  ctx.save();
  ctx.fillStyle = '#0A1224';
  ctx.strokeStyle = '#2A395B';
  ctx.lineWidth = 8;
  ctx.fillRect(880, 96, 300, 320);
  ctx.strokeRect(880, 96, 300, 320);

  // Moon glow
  const mg = ctx.createRadialGradient(1080, 170, 6, 1080, 170, 130);
  mg.addColorStop(0, 'rgba(255, 245, 210, 0.95)');
  mg.addColorStop(0.25, 'rgba(186, 210, 255, 0.35)');
  mg.addColorStop(1, 'rgba(186, 210, 255, 0)');
  ctx.fillStyle = mg;
  ctx.beginPath();
  ctx.arc(1080, 170, 130, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = '#FEF3C7';
  ctx.beginPath();
  ctx.arc(1080, 170, 26, 0, Math.PI * 2);
  ctx.fill();

  // Drifting star twinkles
  for (let i = 0; i < 18; i++) {
    const sx = 900 + ((i * 73) % 260);
    const sy = 114 + ((i * 59) % 230);
    const tw = 0.35 + 0.65 * Math.sin(t * 2.1 + i * 1.7);
    ctx.fillStyle = `rgba(226, 238, 255, ${tw * 0.7})`;
    ctx.beginPath();
    ctx.arc(sx, sy, 1.5 + (i % 2), 0, Math.PI * 2);
    ctx.fill();
  }

  // Mullion bars
  ctx.fillStyle = '#2A395B';
  ctx.fillRect(1026, 96, 8, 320);
  ctx.fillRect(880, 252, 300, 8);
  ctx.restore();

  // Floating bedside wall clock showing late hour (00:48 -> 01:30)
  ctx.save();
  const clockX = 240;
  const clockY = 186;
  ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
  ctx.beginPath();
  ctx.arc(clockX, clockY, 64, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.45)';
  ctx.lineWidth = 4;
  ctx.stroke();
  for (let i = 0; i < 12; i++) {
    const a = (i * Math.PI) / 6;
    ctx.strokeStyle = 'rgba(226, 232, 240, 0.55)';
    ctx.lineWidth = i % 3 === 0 ? 3 : 1.5;
    ctx.beginPath();
    ctx.moveTo(clockX + Math.cos(a) * 48, clockY + Math.sin(a) * 48);
    ctx.lineTo(clockX + Math.cos(a) * 56, clockY + Math.sin(a) * 56);
    ctx.stroke();
  }
  // Clock hands strictly synced with displayed digital time (`00:48` or `22:30`)
  const isLate = phoneMix > 0.2;
  const dispH = isLate ? 0 : 22;
  const dispM = isLate ? 48 : 30;
  const minAng = -Math.PI / 2 + (dispM / 60) * Math.PI * 2;
  const hrAng = -Math.PI / 2 + (((dispH % 12) + dispM / 60) / 12) * Math.PI * 2;
  ctx.strokeStyle = '#93C5FD';
  ctx.lineWidth = 4.5;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(clockX, clockY);
  ctx.lineTo(clockX + Math.cos(hrAng) * 30, clockY + Math.sin(hrAng) * 30);
  ctx.stroke();
  ctx.strokeStyle = '#F8FAFC';
  ctx.lineWidth = 2.5;
  ctx.beginPath();
  ctx.moveTo(clockX, clockY);
  ctx.lineTo(clockX + Math.cos(minAng) * 44, clockY + Math.sin(minAng) * 44);
  ctx.stroke();
  ctx.fillStyle = '#F8FAFC';
  ctx.beginPath();
  ctx.arc(clockX, clockY, 3.5, 0, Math.PI * 2);
  ctx.fill();
  ctx.font = `700 18px ${FONT}`;
  ctx.fillStyle = isLate ? '#60A5FA' : '#FCD34D';
  ctx.textAlign = 'center';
  ctx.fillText(isLate ? '00:48' : '对比：22:30 暗光', clockX, clockY + 92);
  ctx.restore();

  // Ambient warm bedside lamp halo (right side)
  if (lampMix > 0.01) {
    const lg = ctx.createRadialGradient(990, 460, 12, 990, 460, 420);
    lg.addColorStop(0, `rgba(255, 198, 105, ${0.42 * lampMix})`);
    lg.addColorStop(0.45, `rgba(245, 158, 11, ${0.14 * lampMix})`);
    lg.addColorStop(1, 'rgba(245, 158, 11, 0)');
    ctx.fillStyle = lg;
    ctx.fillRect(0, 0, W, H);
  }

  // Soft bed headboard + pillows
  ctx.save();
  ctx.fillStyle = '#25314D';
  ctx.beginPath();
  ctx.roundRect(140, 470, 960, 250, 28);
  ctx.fill();
  ctx.fillStyle = '#314063';
  ctx.beginPath();
  ctx.roundRect(220, 496, 360, 120, 36);
  ctx.fill();
  ctx.restore();

  // Bedside lamp silhouette
  ctx.save();
  ctx.fillStyle = '#334155';
  ctx.fillRect(982, 505, 16, 110);
  ctx.beginPath();
  ctx.roundRect(944, 608, 92, 16, 8);
  ctx.fill();
  ctx.fillStyle = lampMix > 0.2 ? '#FCD34D' : '#475569';
  ctx.beginPath();
  ctx.moveTo(936, 444);
  ctx.lineTo(1044, 444);
  ctx.lineTo(1062, 508);
  ctx.lineTo(918, 508);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function drawSoftCharacter(ctx, t, phoneMix, lampMix) {
  // Continuous breathing & posture shift
  const breath = Math.sin(t * 1.9);
  const nod = springPulse(t, 1.8, 0.08, 0.25, 8.0) + springPulse(t, 5.2, 0.12, 0.22, 9.0) + Math.sin(t * 1.1) * 0.04;
  const hairSpring = springPulse(t, 1.8, 16, 0.2, 7.2) + springPulse(t, 5.2, -20, 0.18, 8.0) + Math.sin(t * 1.9 - 0.9) * 5;
  const collarSpring = springPulse(t, 5.2, 8, 0.25, 11.0) + breath * 2.5;
  const phoneBob = Math.sin(t * 2.6) * 6 + springPulse(t, 4.0, -14, 0.3, 10.0);

  const rootX = 590;
  const rootY = 665;
  const spineBend = -0.10 + Math.sin(t * 0.9) * 0.04 + (phoneMix - 0.5) * 0.12;

  ctx.save();
  ctx.translate(rootX, rootY);

  // Soft ground/duvet shadow
  ctx.fillStyle = 'rgba(2, 6, 23, 0.45)';
  ctx.beginPath();
  ctx.ellipse(0, -12, 190, 42, 0, 0, Math.PI * 2);
  ctx.fill();

  // Soft curved shoulders in cozy slate-blue sleepwear (continuous Bezier spine — NO lab coat / no hard cut seams!)
  const topX = Math.sin(spineBend) * 205;
  const topY = -205 - breath * 6;
  ctx.save();
  const coatGrad = ctx.createLinearGradient(topX - 110, topY, topX + 120, 0);
  coatGrad.addColorStop(0, phoneMix > 0.3 ? '#3B6CB8' : '#3E5678');
  coatGrad.addColorStop(0.35, '#2E4566');
  coatGrad.addColorStop(0.75, '#263954');
  coatGrad.addColorStop(1, lampMix > 0.3 ? '#8C6C42' : '#1E2D45');
  ctx.fillStyle = coatGrad;
  ctx.beginPath();
  ctx.moveTo(-136, 30);
  ctx.bezierCurveTo(-142, -92, topX - 116, topY + 62, topX - 80, topY + 8);
  ctx.quadraticCurveTo(topX, topY - 12, topX + 82, topY + 8);
  ctx.bezierCurveTo(topX + 118, topY + 62, 146, -88, 140, 30);
  ctx.closePath();
  ctx.fill();

  // Cozy round pajama collar
  ctx.fillStyle = '#476287';
  ctx.beginPath();
  ctx.ellipse(topX, topY + 6, 42, 16 + collarSpring * 0.4, 0, 0, Math.PI * 2);
  ctx.fill();

  // Neck
  ctx.fillStyle = '#F2C9A5';
  ctx.beginPath();
  ctx.roundRect(topX - 22, topY - 46, 44, 58, 18);
  ctx.fill();

  // HEAD with rotation & secondary spring hair
  ctx.translate(topX, topY - 112);
  ctx.rotate(nod + spineBend * 0.55);

  // Back flowing hair (spring-delayed!)
  ctx.fillStyle = '#1E293B';
  ctx.beginPath();
  ctx.moveTo(-78, -20);
  ctx.bezierCurveTo(-110, 32, -104 + hairSpring, 94, -68 + hairSpring * 1.15, 112);
  ctx.quadraticCurveTo(0, 126, 78 + hairSpring * 0.7, 94);
  ctx.bezierCurveTo(106, 40, 102, -32, 74, -64);
  ctx.quadraticCurveTo(0, -118, -78, -20);
  ctx.closePath();
  ctx.fill();

  // Face oval with dual-temperature lighting (blue left rim from phone, warm right rim from lamp)
  const faceGrad = ctx.createLinearGradient(-74, 0, 74, 0);
  faceGrad.addColorStop(0, phoneMix > 0.25 ? '#B8D8FF' : '#F3CFAF');
  faceGrad.addColorStop(0.32, '#F7D8BD');
  faceGrad.addColorStop(0.75, '#EDC29D');
  faceGrad.addColorStop(1, lampMix > 0.25 ? '#FFDCA0' : '#D9A882');
  ctx.fillStyle = faceGrad;
  ctx.beginPath();
  ctx.ellipse(0, 0, 74, 86, 0, 0, Math.PI * 2);
  ctx.fill();

  // Soft cheek blush
  ctx.fillStyle = 'rgba(244, 114, 114, 0.22)';
  ctx.beginPath();
  ctx.ellipse(-40, 22, 16, 10, 0, 0, Math.PI * 2);
  ctx.ellipse(40, 22, 16, 10, 0, 0, Math.PI * 2);
  ctx.fill();

  // Expressive Blink + Relaxed Sleepy Eyelids when melatonin rises!
  const bPhase = (t + 0.8) % 3.4;
  const blinkOpen = bPhase < 0.14 ? Math.abs(Math.cos((bPhase / 0.14) * Math.PI)) : 1;
  const sleepyCalm = phoneMix < 0.25 ? 0.32 : 1.0;
  const eyeScaleY = Math.max(0.10, blinkOpen * sleepyCalm * (phoneMix > 0.25 ? 0.86 : 1.0));
  const gazeX = lerp(0, -14, phoneMix);
  const gazeY = lerp(6, 10, phoneMix);

  [-28, 28].forEach((ex) => {
    ctx.save();
    ctx.translate(ex, -4);
    if (sleepyCalm < 0.5) {
      // Calm smiling crescent closed/relaxed eyes in warm dim light
      ctx.strokeStyle = '#1E293B';
      ctx.lineWidth = 4.5;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.arc(0, 2, 13, 0.18 * Math.PI, 0.82 * Math.PI);
      ctx.stroke();
    } else {
      ctx.scale(1, eyeScaleY);
      ctx.fillStyle = '#FFFFFF';
      ctx.beginPath();
      ctx.ellipse(0, 0, 15, 13, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = '#1E293B';
      ctx.beginPath();
      ctx.arc(gazeX * 0.35, gazeY * 0.25, 7.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = '#93C5FD';
      ctx.beginPath();
      ctx.arc(gazeX * 0.35 - 2.5, gazeY * 0.25 - 2.5, 2.8, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  });

  // Eyebrows (concerned/tired tilt when staring at blue phone)
  const browTilt = lerp(0, 6, phoneMix);
  ctx.strokeStyle = '#1E293B';
  ctx.lineWidth = 5;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(-44, -24 + browTilt);
  ctx.quadraticCurveTo(-28, -32 - browTilt * 0.4, -12, -24 - browTilt * 0.4);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(12, -24 - browTilt * 0.4);
  ctx.quadraticCurveTo(28, -32 - browTilt * 0.4, 44, -24 + browTilt);
  ctx.stroke();

  // Gentle speech lip-sync / sigh mouth
  const talk = mode === 'hook_shot' ? (0.3 + 0.5 * Math.abs(Math.sin(t * 7.8))) : (0.15 + 0.55 * Math.abs(Math.sin(t * 6.5)));
  const mouthSmile = lerp(10, -5, phoneMix);
  ctx.fillStyle = '#C86D6D';
  ctx.beginPath();
  ctx.ellipse(-2, 42 + mouthSmile * 0.1, 13, 3.5 + talk * 6.5, 0, 0, Math.PI * 2);
  ctx.fill();

  // Top bangs with spring sway
  ctx.fillStyle = '#1E293B';
  ctx.beginPath();
  ctx.moveTo(-78, -28);
  ctx.quadraticCurveTo(-60, -102, 0, -104);
  ctx.quadraticCurveTo(64, -102, 80, -24);
  ctx.quadraticCurveTo(38 + hairSpring * 0.25, -48, 8 + hairSpring * 0.2, -32);
  ctx.quadraticCurveTo(-28 + hairSpring * 0.3, -58, -78, -28);
  ctx.closePath();
  ctx.fill();

  // Rim highlight stroke (blue left edge from phone)
  ctx.strokeStyle = `rgba(96, 165, 250, ${0.85 * phoneMix})`;
  ctx.lineWidth = 4;
  ctx.beginPath();
  ctx.arc(0, 0, 74, Math.PI * 0.65, Math.PI * 1.28);
  ctx.stroke();

  ctx.restore(); // end torso/head

  // Soft forearm holding glowing smartphone (sleepwear sleeve)
  const phoneX = -176 + lerp(48, 0, phoneMix);
  const phoneY = -280 + phoneBob + lerp(110, 0, phoneMix);
  ctx.save();
  ctx.strokeStyle = '#2E4566';
  ctx.lineWidth = 34;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(topX - 72, topY + 26);
  ctx.quadraticCurveTo(-182, -138, phoneX + 20, phoneY + 34);
  ctx.stroke();

  // Feathered radial volumetric blue glow (no hard polygon edge slicing the face!)
  if (phoneMix > 0.05) {
    const cg = ctx.createRadialGradient(phoneX + 28, phoneY - 10, 8, phoneX + 115, phoneY - 62, 310);
    cg.addColorStop(0, `rgba(96, 165, 250, ${0.46 * phoneMix})`);
    cg.addColorStop(0.38, `rgba(59, 130, 246, ${0.18 * phoneMix})`);
    cg.addColorStop(0.75, `rgba(59, 130, 246, ${0.05 * phoneMix})`);
    cg.addColorStop(1, 'rgba(59, 130, 246, 0)');
    ctx.fillStyle = cg;
    ctx.beginPath();
    ctx.arc(phoneX + 115, phoneY - 62, 310, 0, Math.PI * 2);
    ctx.fill();
  }

  // Phone device
  ctx.translate(phoneX, phoneY);
  ctx.rotate(-0.22 + phoneBob * 0.004);
  ctx.fillStyle = '#0F172A';
  ctx.beginPath();
  ctx.roundRect(-24, -44, 48, 88, 10);
  ctx.fill();
  ctx.fillStyle = phoneMix > 0.25 ? '#93C5FD' : '#334155';
  ctx.beginPath();
  ctx.roundRect(-18, -36, 36, 72, 6);
  ctx.fill();
  ctx.restore();

  // Wide cozy quilted duvet across waist (natural layered overlap)
  ctx.fillStyle = '#1B2842';
  ctx.beginPath();
  ctx.moveTo(-470, 58);
  ctx.quadraticCurveTo(-80, -78 + breath * 5, 470, 42);
  ctx.lineTo(520, 90);
  ctx.lineTo(-520, 90);
  ctx.closePath();
  ctx.fill();
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.20)';
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(-440, 38);
  ctx.quadraticCurveTo(-80, -74 + breath * 5, 440, 26);
  ctx.stroke();
  ctx.restore();
}

function drawCallouts(ctx, t, phoneMix) {
  ctx.save();
  ctx.font = `700 15px ${FONT}`;
  ctx.fillStyle = phoneMix > 0.3 ? '#93C5FD' : '#FCD34D';
  ctx.fillText('SOFT RIG 2D  ·  SPRING PHYSICS + MICRO-EXPRESSION + DUAL LIGHTING', 56, 56);

  ctx.font = `900 38px ${FONT}`;
  ctx.fillStyle = '#F8FAFC';
  const title = phoneMix > 0.3
    ? '关灯刷手机的每一分钟，大脑都以为还在正午'
    : '暗光回归后，松果体才重新启动入睡信号';
  ctx.fillText(title, 56, 106);

  // Subtle floating melatonin status pill positioned cleanly on LEFT (never occludes bedside lamp!)
  const level = Math.round(lerp(92, 34, phoneMix));
  ctx.fillStyle = 'rgba(15, 23, 42, 0.78)';
  ctx.strokeStyle = phoneMix > 0.3 ? 'rgba(96, 165, 250, 0.65)' : 'rgba(252, 211, 77, 0.72)';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.roundRect(56, 488, 344, 108, 18);
  ctx.fill();
  ctx.stroke();
  ctx.font = `700 16px ${FONT}`;
  ctx.fillStyle = '#CBD5E1';
  ctx.fillText('实时褪黑素分泌活性（模拟）', 80, 520);
  ctx.font = `900 34px ${FONT}`;
  ctx.fillStyle = phoneMix > 0.3 ? '#60A5FA' : '#FBBF24';
  ctx.fillText(`${level}%`, 80, 568);

  // Meter bar
  ctx.fillStyle = 'rgba(148, 163, 184, 0.25)';
  ctx.beginPath();
  ctx.roundRect(184, 548, 192, 16, 8);
  ctx.fill();
  ctx.fillStyle = phoneMix > 0.3 ? '#3B82F6' : '#F59E0B';
  ctx.beginPath();
  ctx.roundRect(184, 548, 192 * (level / 100), 16, 8);
  ctx.fill();

  ctx.font = `600 13px ${FONT}`;
  ctx.fillStyle = 'rgba(203, 213, 225, 0.65)';
  ctx.fillText(`OPL AutoCast Plugin #3 · soft_rig_2d · t=${t.toFixed(2)}s / ${TOTAL_DUR.toFixed(2)}s`, 56, H - 22);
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
  const hdr = Buffer.alloc(4);
  console.error(JSON.stringify({ event: 'engine_ready', engine: 'soft_rig_2d', width: W, height: H, fps: FPS, frames: FRAMES, mode }));

  for (let f = 0; f < FRAMES; f++) {
    const t = f / FPS;
    // In full demo: phone blue light dominates 0..8.5s, then dims and warm bedside lamp rises
    const phoneMix = mode === 'hook_shot'
      ? clamp01(0.65 + 0.35 * Math.sin(t * 0.9))
      : (t < 8.5 ? 1.0 : 1.0 - easeInOut((t - 8.5) / 1.8));
    const lampMix = 1.0 - phoneMix * 0.72;

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, W, H);
    drawBedroomBackdrop(ctx, t, phoneMix, lampMix);
    drawSoftCharacter(ctx, t, phoneMix, lampMix);
    drawCallouts(ctx, t, phoneMix);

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
