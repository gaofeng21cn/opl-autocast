// Zero-coastline octilinear transit schematic template (motion_editorial v3.0; 0°/45°/90° abstract topology only).
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function drawPartialOctilinear(ctx, pts, progress, color, width) {
  if (!Array.isArray(pts) || pts.length < 2 || progress <= 0.001) return null;
  let total = 0;
  for (let i = 1; i < pts.length; i++) total += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  const targetLen = total * clamp(progress, 0, 1);
  let acc = 0, tip = pts[0];
  ctx.save();
  ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineCap = 'round'; ctx.lineJoin = 'round';
  ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], seg = Math.hypot(x1 - x0, y1 - y0);
    if (acc + seg <= targetLen) { ctx.lineTo(x1, y1); acc += seg; tip = [x1, y1]; }
    else { const r = seg > 0 ? (targetLen - acc) / seg : 0; tip = [x0 + (x1 - x0) * r, y0 + (y1 - y0) * r]; ctx.lineTo(tip[0], tip[1]); break; }
  }
  ctx.stroke(); ctx.restore();
  return tip;
}

export function renderScene(ctx, _rc, params = {}, sdk = {}, t = 0, dur = 4) {
  const W = Number(sdk.width || 1280), H = Number(sdk.height || 720);
  const stageH = sdk.chromeMode === 'external' ? Number(sdk.tokens?.layout?.stage_height || 556) : H;
  const pal = sdk.tokens?.palette || {}, font = sdk.FONT || '"PingFang SC", "Hiragino Sans GB", sans-serif';
  const p = (sdk.clamp01 || ((x) => clamp(x, 0, 1)))(t / Math.max(0.5, Number(dur) || 4));
  const easeOut = sdk.easeOutCubic || ((x) => 1 - Math.pow(1 - x, 3));
  const ink = pal.ink || '#15202B', muted = pal.muted || '#4B5563';
  const lineA = pal.accent || '#0E7490', lineB = pal.accent2 || '#C2410C', lineC = '#4F46E5';

  if (!sdk.transparent) {
    const bg = ctx.createLinearGradient(0, 0, 0, stageH);
    bg.addColorStop(0, pal.bg0 || '#F5F2EA'); bg.addColorStop(1, pal.bg1 || '#EAE4D6');
    ctx.fillStyle = bg; ctx.fillRect(0, 0, W, stageH);
    ctx.strokeStyle = 'rgba(21, 32, 43, 0.055)'; ctx.lineWidth = 1;
    for (let x = 40; x < W; x += 40) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, stageH); ctx.stroke(); }
    for (let y = 40; y < stageH; y += 40) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); }
    ctx.strokeStyle = 'rgba(21, 32, 43, 0.22)'; ctx.lineWidth = 2; ctx.strokeRect(24, 18, W - 48, stageH - 34);
  }

  ctx.save();
  ctx.fillStyle = lineB; ctx.font = `800 14px ${font}`; ctx.fillText(String(params.kicker || 'TRANSIT SCHEMATIC  ·  抽象拓扑传播图（零海岸线）'), 50, 52);
  ctx.fillStyle = ink; ctx.font = `900 30px ${font}`; ctx.fillText(String(params.title || '双通道拓扑扩散与枢纽换乘'), 50, 90, W - 360);
  const activeStep = Math.min(100, Math.round(easeOut(clamp(p / 0.85, 0, 1)) * 100));
  ctx.fillStyle = pal.badge_bg || '#15202B'; ctx.beginPath(); ctx.roundRect(W - 266, 36, 214, 52, 8); ctx.fill();
  ctx.fillStyle = '#94A3B8'; ctx.font = `700 11px ${font}`; ctx.fillText('拓扑进度 / TOPOLOGY', W - 248, 56);
  ctx.fillStyle = '#F8FAFC'; ctx.font = `900 22px ${font}`; ctx.fillText(`${String(activeStep).padStart(3, '0')}%  ·  3 干线`, W - 248, 79);
  ctx.restore();

  const corridorA = params.corridorA || [[120, 240], [320, 240], [400, 320], [720, 320], [800, 240], [1080, 240]];
  const corridorB = params.corridorB || [[120, 400], [400, 400], [480, 320], [720, 320], [800, 400], [1120, 400]];
  const corridorC = params.corridorC || [[600, 160], [600, 320], [600, 460]];
  ctx.save(); ctx.strokeStyle = 'rgba(21, 32, 43, 0.10)'; ctx.lineWidth = 4; ctx.setLineDash([8, 8]);
  for (const pts of [corridorA, corridorB, corridorC]) { ctx.beginPath(); pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.stroke(); }
  ctx.setLineDash([]); ctx.restore();

  const tips = [
    [drawPartialOctilinear(ctx, corridorA, easeOut(clamp(p / 0.62, 0, 1)), lineA, 11), lineA],
    [drawPartialOctilinear(ctx, corridorB, easeOut(clamp((p - 0.12) / 0.68, 0, 1)), lineB, 11), lineB],
    [drawPartialOctilinear(ctx, corridorC, easeOut(clamp((p - 0.25) / 0.55, 0, 1)), lineC, 7), lineC],
  ];
  for (const [tip, col] of tips) {
    if (!tip) continue;
    ctx.save();
    ctx.fillStyle = col; ctx.globalAlpha = 0.24; ctx.beginPath(); ctx.arc(tip[0], tip[1], 17 + 5 * Math.sin(t * 7.5), 0, Math.PI * 2); ctx.fill();
    ctx.globalAlpha = 1; ctx.fillStyle = '#FFFFFF'; ctx.strokeStyle = col; ctx.lineWidth = 3.5;
    ctx.beginPath(); ctx.arc(tip[0], tip[1], 7, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    ctx.restore();
  }

  const stops = (Array.isArray(params.stops) && params.stops.length > 0) ? params.stops : [
    { x: 120, y: 240, label: '起点 A', color: lineA, at: 0.02, dy: -22 }, { x: 320, y: 240, label: '陆路中继', color: lineA, at: 0.20, dy: -22 },
    { x: 1080, y: 240, label: '终端 北线', color: lineA, at: 0.60, dy: -22 }, { x: 120, y: 400, label: '起点 B', color: lineB, at: 0.14, dy: 28 },
    { x: 400, y: 400, label: '港站 支线', color: lineB, at: 0.34, dy: 28 }, { x: 1120, y: 400, label: '终端 南线', color: lineB, at: 0.72, dy: 28 },
    { x: 600, y: 160, label: '上游节点', color: lineC, at: 0.26, dy: -20 }, { x: 600, y: 460, label: '汇总输出', color: lineC, at: 0.74, dy: 26 },
  ];
  for (const s of stops) {
    const vis = clamp((p - (s.at || 0)) / 0.12, 0, 1);
    if (vis <= 0.02) continue;
    ctx.save(); ctx.globalAlpha = vis; ctx.fillStyle = '#FFFFFF'; ctx.strokeStyle = s.color || ink; ctx.lineWidth = 4;
    ctx.beginPath(); ctx.arc(s.x, s.y, 9, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    ctx.fillStyle = ink; ctx.font = `800 15px ${font}`; ctx.textAlign = 'center'; ctx.fillText(String(s.label), s.x, s.y + (s.dy ?? -20));
    ctx.restore();
  }

  const capVis = clamp((p - 0.32) / 0.16, 0, 1);
  if (capVis > 0.02) {
    ctx.save(); ctx.globalAlpha = capVis; ctx.fillStyle = '#FFFFFF'; ctx.strokeStyle = ink; ctx.lineWidth = 4;
    ctx.beginPath(); ctx.roundRect(560, 304, 80, 32, 16); ctx.fill(); ctx.stroke();
    ctx.fillStyle = ink; ctx.font = `900 14px ${font}`; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(String(params.hubLabel || '核心枢纽'), 600, 320); ctx.restore();
  }

  const legY = Math.min(stageH - 36, 514);
  ctx.save(); ctx.font = `700 13px ${font}`;
  [[lineA, params.legendA || 'A 线 · 主通路'], [lineB, params.legendB || 'B 线 · 对照支线'], [lineC, params.legendC || 'C 线 · 枢纽纵贯']].forEach(([col, txt], i) => {
    const lx = 52 + i * 188;
    ctx.fillStyle = col; ctx.fillRect(lx, legY - 9, 26, 6);
    ctx.fillStyle = muted; ctx.fillText(String(txt), lx + 34, legY - 2);
  });
  ctx.textAlign = 'right'; ctx.fillStyle = muted; ctx.fillText('零海岸线抽象拓扑示意', W - 52, legY - 2);
  ctx.restore();
}
