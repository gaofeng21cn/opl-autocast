// Original OPL template inspired by backlit archive light-table grammar (motion_editorial v3.0).
// Exports `renderScene(ctx, rc, params, sdk, t, dur)` for deterministic frame rendering.

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function drawRoundedRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
}

function drawArchiveCard(ctx, x, y, w, h, angle, item, pal, font, highlightP) {
  ctx.save();
  ctx.translate(x + w * 0.5, y + h * 0.5);
  ctx.rotate(angle);
  ctx.translate(-w * 0.5, -h * 0.5);

  // Backlit soft shadow + warm translucent paper sheet
  ctx.shadowColor = 'rgba(15, 23, 42, 0.22)';
  ctx.shadowBlur = 18;
  ctx.shadowOffsetY = 6;
  ctx.fillStyle = pal.card || '#FAFBFD';
  drawRoundedRect(ctx, 0, 0, w, h, 8);
  ctx.fill();
  ctx.shadowColor = 'transparent';

  ctx.strokeStyle = pal.card_stroke || '#94A3B8';
  ctx.lineWidth = 1.6;
  ctx.stroke();

  // Catalogue strip header
  ctx.fillStyle = '#E8EDF3';
  drawRoundedRect(ctx, 1, 1, w - 2, 34, [7, 7, 0, 0]);
  ctx.fill();
  ctx.fillStyle = pal.accent || '#C84B31';
  ctx.font = `800 12px ${font}`;
  ctx.fillText(String(item.code || 'DOC-01'), 14, 22);
  ctx.fillStyle = pal.muted || '#526071';
  ctx.font = `700 11px ${font}`;
  ctx.textAlign = 'right';
  ctx.fillText(String(item.meta || 'ARCHIVE'), w - 14, 22);
  ctx.textAlign = 'left';

  // Body lines + faux abstract mini-bars (zero clutter)
  ctx.fillStyle = pal.ink || '#1B2430';
  ctx.font = `900 18px ${font}`;
  ctx.fillText(String(item.title || '档案条目'), 16, 66, w - 32);

  const lines = Array.isArray(item.lines) ? item.lines : ['证据摘要待填', '关键指标记录'];
  for (let i = 0; i < lines.length; i++) {
    const ly = 96 + i * 28;
    if (i === Number(item.focusLine ?? 0) && highlightP > 0.02) {
      ctx.fillStyle = 'rgba(200, 75, 49, 0.16)';
      ctx.fillRect(14, ly - 17, (w - 28) * highlightP, 23);
      ctx.strokeStyle = pal.accent || '#C84B31';
      ctx.lineWidth = 2.0;
      ctx.beginPath();
      ctx.moveTo(14, ly + 6);
      ctx.lineTo(14 + (w - 28) * highlightP, ly + 6);
      ctx.stroke();
    }
    ctx.fillStyle = pal.ink || '#1B2430';
    ctx.font = `600 14px ${font}`;
    ctx.fillText(String(lines[i]), 16, ly, w - 32);
  }

  // Mini bar chart / specimen strip at bottom
  const stripY = h - 72;
  const bars = Array.isArray(item.bars) ? item.bars : [0.42, 0.68, 0.51, 0.84, 0.62];
  ctx.strokeStyle = '#CBD5E1';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(16, stripY + 46);
  ctx.lineTo(w - 16, stripY + 46);
  ctx.stroke();
  const bw = (w - 32 - (bars.length - 1) * 10) / bars.length;
  for (let i = 0; i < bars.length; i++) {
    const bh = 40 * clamp(Number(bars[i]) || 0.2, 0.08, 1.0);
    ctx.fillStyle = i === bars.length - 2 ? (pal.accent || '#C84B31') : (pal.accent2 || '#0F766E');
    ctx.fillRect(16 + i * (bw + 10), stripY + 46 - bh, bw, bh);
  }

  ctx.restore();
}

export function renderScene(ctx, _rc, params = {}, sdk = {}, t = 0, dur = 4) {
  const W = Number(sdk.width || 1280);
  const H = Number(sdk.height || 720);
  const stageH = sdk.chromeMode === 'external' ? Number(sdk.tokens?.layout?.stage_height || 556) : H;
  const pal = sdk.tokens?.palette || {};
  const font = sdk.FONT || '"PingFang SC", "Hiragino Sans GB", sans-serif';
  const safeDur = Math.max(0.5, Number(dur) || 4);
  const p = sdk.clamp01 ? sdk.clamp01(t / safeDur) : clamp(t / safeDur, 0, 1);
  const easeIO = sdk.easeInOutCubic || ((x) => x * x * (3 - 2 * x));
  const easeOut = sdk.easeOutCubic || ((x) => 1 - Math.pow(1 - x, 3));

  const accent = pal.accent || '#C84B31';
  const ink = pal.ink || '#1B2430';
  const muted = pal.muted || '#526071';

  // Light-table illuminated surface & subtle aluminium bevel (skipped in transparent overlay mode)
  if (!sdk.transparent) {
    const glow = ctx.createRadialGradient(W * 0.48, stageH * 0.48, 40, W * 0.5, stageH * 0.5, W * 0.68);
    glow.addColorStop(0, '#FFFFFF');
    glow.addColorStop(0.55, pal.bg0 || '#F3F5F7');
    glow.addColorStop(1, pal.bg1 || '#D8E0E9');
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, W, stageH);

    // Subtle diffuser grid lines
    ctx.strokeStyle = 'rgba(27, 36, 48, 0.055)';
    ctx.lineWidth = 1;
    for (let gx = 40; gx < W; gx += 48) {
      ctx.beginPath(); ctx.moveTo(gx, 0); ctx.lineTo(gx, stageH); ctx.stroke();
    }
    for (let gy = 40; gy < stageH; gy += 48) {
      ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(W, gy); ctx.stroke();
    }

    // Light-table aluminium top rail
    ctx.fillStyle = pal.bevel || '#C5CDD6';
    ctx.fillRect(0, 0, W, 8);
  }

  // Header band
  const kicker = String(params.kicker || 'ARCHIVE LIGHT TABLE  ·  文献档案看片台');
  const title = String(params.title || '关键证据原页与定量对照');
  ctx.save();
  ctx.fillStyle = accent;
  ctx.font = `800 14px ${font}`;
  ctx.fillText(kicker, 48, 44);
  ctx.fillStyle = ink;
  ctx.font = `900 30px ${font}`;
  ctx.fillText(title, 48, 82, W - 300);

  // Right index badge
  const badgeText = String(params.badge || 'REF · VERIFIED');
  ctx.fillStyle = pal.badge_bg || '#1B2430';
  drawRoundedRect(ctx, W - 248, 30, 200, 44, 8);
  ctx.fill();
  ctx.strokeStyle = accent;
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.fillStyle = '#F8FAFC';
  ctx.font = `800 15px ${font}`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(badgeText, W - 148, 52, 180);
  ctx.restore();

  // Three backlit archive sheets laid on the table
  const cards = Array.isArray(params.cards) && params.cards.length >= 2
    ? params.cards
    : [
        { code: 'FIG-01', meta: 'BASELINE · 2024', title: '对照组基线记录', lines: ['样本分层与基线齐平', '终点随访窗口完整'], bars: [0.35, 0.42, 0.39, 0.44, 0.40], focusLine: 0 },
        { code: 'FIG-02', meta: 'PRIMARY · ENDPOINT', title: '主终点证据摘要', lines: ['曲线早期分叉显著', '敏感性分析方向一致', '证据等级：可复核'], bars: [0.40, 0.56, 0.72, 0.88, 0.79], focusLine: 0 },
        { code: 'FIG-03', meta: 'NOTE · APPENDIX', title: '边界与外推提示', lines: ['适用人群需结合基线', '避免脱离语境简化结论'], bars: [0.58, 0.48, 0.61, 0.52, 0.45], focusLine: 1 },
      ];

  const driftX = Math.sin(p * Math.PI * 2) * 8;
  const enter = easeOut(clamp(p / 0.25, 0, 1));
  const hilite = easeOut(clamp((p - 0.18) / 0.45, 0, 1));

  drawArchiveCard(ctx, 56 + driftX * 0.4, 152 + (1 - enter) * 28, 326, 290, -0.032 + p * 0.015, cards[0], pal, font, hilite * 0.6);
  drawArchiveCard(ctx, 430 + driftX * 0.2, 126 + (1 - enter) * 22, 412, 336, 0.010 - p * 0.012, cards[1], pal, font, hilite);
  if (cards[2]) {
    drawArchiveCard(ctx, 886 - driftX * 0.3, 158 + (1 - enter) * 34, 334, 286, 0.035 - p * 0.018, cards[2], pal, font, hilite * 0.7);
  }

  // Optical loupe sweeping cleanly across the lower chart strip of FIG-02 (avoids body text lines)
  const loupeP = easeIO(clamp((p - 0.05) / 0.90, 0, 1));
  const lx = 540 + 235 * loupeP + Math.sin(t * 2.2) * 6;
  const ly = 384 + 18 * Math.sin(loupeP * Math.PI);
  const lr = 64;

  ctx.save();
  // Loupe shadow
  ctx.shadowColor = 'rgba(15, 23, 42, 0.28)';
  ctx.shadowBlur = 22;
  ctx.shadowOffsetY = 8;
  ctx.beginPath();
  ctx.arc(lx, ly, lr, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(255, 255, 255, 0.22)';
  ctx.fill();
  ctx.shadowColor = 'transparent';

  // Magnified lens interior readout
  ctx.save();
  ctx.beginPath();
  ctx.arc(lx, ly, lr - 4, 0, Math.PI * 2);
  ctx.clip();
  ctx.fillStyle = 'rgba(255, 255, 255, 0.88)';
  ctx.fillRect(lx - lr, ly - lr, lr * 2, lr * 2);
  ctx.strokeStyle = 'rgba(200, 75, 49, 0.28)';
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ctx.moveTo(lx - lr, ly); ctx.lineTo(lx + lr, ly);
  ctx.moveTo(lx, ly - lr); ctx.lineTo(lx, ly + lr);
  ctx.stroke();

  ctx.fillStyle = accent;
  ctx.font = `900 12px ${font}`;
  ctx.textAlign = 'center';
  ctx.fillText(String(params.loupeLabel || 'ZOOM ×1.8'), lx, ly - 20);
  ctx.fillStyle = ink;
  ctx.font = `900 19px ${font}`;
  ctx.fillText(String(params.loupeValue || '核心证据'), lx, ly + 6);
  ctx.fillStyle = muted;
  ctx.font = `700 11px ${font}`;
  ctx.fillText(String(params.loupeSub || '原页放大核验'), lx, ly + 26);

  // Glass specular arc
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
  ctx.lineWidth = 5;
  ctx.beginPath();
  ctx.arc(lx, ly, lr - 12, -Math.PI * 0.78, -Math.PI * 0.42);
  ctx.stroke();
  ctx.restore();

  // Aluminium lens rim & red indicator ring
  ctx.strokeStyle = '#334155';
  ctx.lineWidth = 6;
  ctx.beginPath();
  ctx.arc(lx, ly, lr, 0, Math.PI * 2);
  ctx.stroke();

  ctx.strokeStyle = accent;
  ctx.lineWidth = 2.5;
  ctx.beginPath();
  ctx.arc(lx, ly, lr + 6, p * Math.PI * 2, p * Math.PI * 2 + Math.PI * 0.75);
  ctx.stroke();

  // Handle shaft (compact so tip stays well above y=556 apron)
  ctx.strokeStyle = '#1E293B';
  ctx.lineWidth = 12;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(lx + lr * 0.72, ly + lr * 0.72);
  ctx.lineTo(lx + lr * 0.72 + 36, ly + lr * 0.72 + 36);
  ctx.stroke();
  ctx.restore();

  // Bottom-left compact source tag strictly above apron (y <= 526)
  ctx.save();
  ctx.fillStyle = 'rgba(27, 36, 48, 0.08)';
  drawRoundedRect(ctx, 48, Math.min(stageH - 54, 496), 440, 34, 6);
  ctx.fill();
  ctx.fillStyle = muted;
  ctx.font = `700 13px ${font}`;
  ctx.fillText(String(params.footnote || '档案示意图 · 数值以原研究与指南为准'), 62, Math.min(stageH - 32, 518), 412);
  ctx.restore();
}
