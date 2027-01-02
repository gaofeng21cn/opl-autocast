import type { Point, ShotContext } from "./types";
import { clamp, mix, phase, springEase } from "./motion";
import { fillPaperGrain, roundRectPath } from "./papercutStage";
import { drawAnchoredObjectTag, placePhysicalCutout } from "./theatreDirector";

interface BespokeBaseOpts {
  cx?: number;
  cy?: number;
  primaryAsset?: string;
  secondaryAsset?: string;
  tagPrimary?: string;
  tagSecondary?: string;
  badgePrimary?: string;
  badgeSecondary?: string;
}

function smoothStep(c: ShotContext, at: number, dur = 1.0): number {
  const p = phase(c.t, at, at + Math.max(0.15, dur));
  return p * p * (3 - 2 * p);
}

function animTime(c: ShotContext): number {
  return Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));
}

function drawCardShell(
  c: ShotContext,
  cx: number,
  cy: number,
  w: number,
  h: number,
  fill: string,
  stroke: string,
  drawBody: (g: CanvasRenderingContext2D, u: number) => void,
  opts?: { r?: number; lw?: number; shadow?: boolean; clipPad?: number; grainSeed?: number; grainAlpha?: number },
): void {
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  const r = opts?.r ?? 18;
  g.save();
  g.translate(cx, cy);
  if (opts?.shadow) {
    g.shadowColor = "rgba(16,24,32,0.30)";
    g.shadowBlur = 16;
    g.shadowOffsetY = 6;
  }
  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, r);
  g.fillStyle = fill;
  g.fill();
  g.shadowColor = "transparent";
  if (opts?.grainSeed) fillPaperGrain(g, -w * 0.5 + 6, -h * 0.5 + 6, w - 12, h - 12, opts.grainSeed, 200, opts.grainAlpha ?? 0.07);
  if (opts?.clipPad) {
    g.save();
    roundRectPath(g, -w * 0.5 + opts.clipPad, -h * 0.5 + opts.clipPad, w - opts.clipPad * 2, h - opts.clipPad * 2, Math.max(8, r - 4));
    g.clip();
    drawBody(g, animTime(c));
    g.restore();
  } else {
    drawBody(g, animTime(c));
  }
  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, r);
  g.strokeStyle = stroke;
  g.lineWidth = opts?.lw ?? 2.6;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;
}

function drawTagPair(
  c: ShotContext,
  cx: number,
  a?: { text?: string; from: Point; toX: number; badge?: string; accent: string; at: number; maxW?: number },
  b?: { text?: string; from: Point; toX: number; badge?: string; accent: string; at: number; maxW?: number },
): void {
  for (const t of [a, b]) {
    if (t?.text) {
      drawAnchoredObjectTag(c, t.text, t.from, { x: cx + t.toX, y: 492 }, {
        badge: t.badge,
        accent: t.accent,
        at: t.at,
        maxWidth: t.maxW ?? 306,
      });
    }
  }
}

export function drawBespokeCelestialSupernovaAstrolabe(
  c: ShotContext,
  opts: BespokeBaseOpts & { primaryAsset: string },
): { starPt: Point; instrumentPt: Point } {
  const cx = opts.cx ?? 666, cy = opts.cy ?? 308;
  const openU = smoothStep(c, 0.05, 1.3), burstU = smoothStep(c, 0.45, 1.45);
  const pulse = 0.5 + 0.5 * Math.sin(Math.min(c.t, c.beat.end - c.beat.start - 1.4) * 3.1);
  const g = c.stage.g, prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.translate(cx, cy);
  g.shadowColor = "rgba(10,14,28,0.38)"; g.shadowBlur = 16; g.shadowOffsetY = 6;
  g.beginPath(); g.arc(0, 0, 152, 0, Math.PI * 2); g.fillStyle = "#16263d"; g.fill();
  g.shadowColor = "transparent";
  fillPaperGrain(g, -150, -150, 300, 300, 401, 180, 0.08);
  g.strokeStyle = "#d7a95c"; g.lineWidth = 3.8; g.beginPath(); g.arc(0, 0, 148, 0, Math.PI * 2); g.stroke();
  g.save(); g.rotate(-0.32 + openU * 0.62); g.strokeStyle = "rgba(236,197,122,0.68)"; g.lineWidth = 2.1;
  g.beginPath(); g.ellipse(0, 0, 138, 64, 0, 0, Math.PI * 2); g.stroke();
  for (let i = 0; i < 16; i++) {
    const a = (i / 16) * Math.PI * 2;
    g.beginPath(); g.moveTo(Math.cos(a) * 134, Math.sin(a) * 134); g.lineTo(Math.cos(a) * 145, Math.sin(a) * 145); g.stroke();
  }
  g.restore();
  const stars: Array<[number, number, number]> = [[-96, -52, 3.4], [-48, -78, 4.0], [16, -62, 3.6], [80, -40, 4.8], [102, 20, 3.2], [-74, 42, 3.4]];
  g.strokeStyle = "rgba(248,232,188,0.34)"; g.lineWidth = 1.5; g.beginPath();
  stars.forEach(([sx, sy], i) => (i === 0 ? g.moveTo(sx, sy) : g.lineTo(sx, sy))); g.stroke();
  for (const [sx, sy, sr] of stars) { g.fillStyle = "#fff5d6"; g.beginPath(); g.arc(sx, sy, sr, 0, Math.PI * 2); g.fill(); }
  for (let r = 0; r < 3; r++) {
    const rp = clamp(burstU * 1.25 - r * 0.22, 0, 1);
    if (rp > 0.02) { g.strokeStyle = `rgba(255,214,122,${(1 - rp * 0.72) * 0.78})`; g.lineWidth = 2.5 - r * 0.5; g.beginPath(); g.arc(66, -56, 10 + rp * (36 + r * 14), 0, Math.PI * 2); g.stroke(); }
  }
  g.save(); g.translate(66, -56); g.rotate(openU * 0.28); g.fillStyle = "#ffd97d"; g.beginPath();
  for (let i = 0; i < 16; i++) {
    const rad = i % 2 === 0 ? 19 + pulse * 3.5 : 6, ang = (i / 16) * Math.PI * 2;
    i === 0 ? g.moveTo(Math.cos(ang) * rad, Math.sin(ang) * rad) : g.lineTo(Math.cos(ang) * rad, Math.sin(ang) * rad);
  }
  g.closePath(); g.fill(); g.restore(); g.restore();
  c.stage.tracking = prev;
  const lx = opts.secondaryAsset ? cx - 210 : cx - 32;
  placePhysicalCutout(c, opts.primaryAsset, lx, cy + 16, 192, { maxH: 182, at: 0.15 });
  if (opts.secondaryAsset) placePhysicalCutout(c, opts.secondaryAsset, cx + 216, cy + 20, 182, { maxH: 174, at: 0.55, fromDx: 22 });
  drawTagPair(c, cx, { text: opts.tagPrimary, from: { x: cx + 66, y: cy - 42 }, toX: -165, badge: opts.badgePrimary, accent: "#c3934d", at: 0.72 }, { text: opts.tagSecondary, from: { x: cx + 188, y: cy + 56 }, toX: 185, badge: opts.badgeSecondary, accent: "#2c5364", at: 1.1, maxW: 302 });
  return { starPt: { x: cx + 66, y: cy - 56 }, instrumentPt: { x: lx, y: cy + 16 } };
}

export function drawBespokeMaritimeVoyageCurrents(
  c: ShotContext,
  opts: { cx?: number; cy?: number; vesselAsset: string; portAsset?: string; tagVessel?: string; tagPort?: string; badgeVessel?: string; badgePort?: string },
): { vesselPt: Point; portPt: Point } {
  const cx = opts.cx ?? 664, cy = opts.cy ?? 308, w = 780, h = 318, sailU = smoothStep(c, 0.1, 2.2), wt = animTime(c);
  drawCardShell(c, cx, cy, w, h, "#dce8e5", "#b89f74", (g) => {
    g.strokeStyle = "rgba(44,83,100,0.16)"; g.lineWidth = 1.2;
    for (let i = 0; i < 12; i++) { const a = (i / 12) * Math.PI * 2; g.beginPath(); g.moveTo(-250, -90); g.lineTo(-250 + Math.cos(a) * 860, -90 + Math.sin(a) * 860); g.stroke(); }
    ["#6e9aa4", "#3d6f7d", "#1e4b59"].forEach((col, l) => {
      const baseY = 30 + l * 40, shift = Math.sin(wt * (1.5 + l * 0.35) + l * 1.4) * (18 + l * 6);
      g.fillStyle = col; g.beginPath(); g.moveTo(-w * 0.55, h * 0.55);
      for (let x = -w * 0.55; x <= w * 0.55; x += 36) g.lineTo(x, baseY + Math.sin((x + shift) * 0.032 + l) * (10 + l * 3));
      g.lineTo(w * 0.55, h * 0.55); g.closePath(); g.fill();
      g.strokeStyle = "rgba(255,250,238,0.65)"; g.lineWidth = 2; g.stroke();
    });
    g.setLineDash([8, 6]); g.strokeStyle = "#d49a45"; g.lineWidth = 3.5;
    g.beginPath(); g.moveTo(-220, 12); g.quadraticCurveTo(0, -64, 218 * sailU - 220 * (1 - sailU), 4); g.stroke(); g.setLineDash([]);
  }, { lw: 3, shadow: true, clipPad: 8 });
  const vx = mix(cx - 222, cx - 100, sailU), vy = cy - 6 + Math.sin(wt * 2.1) * 5, px = cx + 205, py = cy - 12;
  placePhysicalCutout(c, opts.vesselAsset, vx, vy, 190, { maxH: 180, rotation: Math.sin(wt * 1.9) * 0.035, shadow: false });
  if (opts.portAsset) placePhysicalCutout(c, opts.portAsset, px, py, 186, { maxH: 178, at: 0.35, fromDx: 20 });
  drawTagPair(c, cx, { text: opts.tagVessel, from: { x: vx, y: vy + 62 }, toX: -175, badge: opts.badgeVessel, accent: "#2c5364", at: 0.5 }, { text: opts.tagPort, from: { x: px, y: py + 62 }, toX: 185, badge: opts.badgePort, accent: "#aa453b", at: 0.95 });
  return { vesselPt: { x: vx, y: vy }, portPt: { x: px, y: py } };
}

export function drawBespokeStratigraphyExcavationTrench(
  c: ShotContext,
  opts: { cx?: number; cy?: number; deepAsset: string; surfaceAsset?: string; tagDeep?: string; tagSurface?: string; badgeDeep?: string; badgeSurface?: string },
): { trenchPt: Point } {
  const cx = opts.cx ?? 672, cy = opts.cy ?? 306, w = 756, h = 320, digU = smoothStep(c, 0.25, 1.35);
  drawCardShell(c, cx, cy, w, h, "#2b211a", "#d4b483", (g) => {
    ([["#c9b18a", -154, 64], ["#9e7b56", -90, 72], ["#6d4e35", -18, 82], ["#463122", 64, 98]] as Array<[string, number, number]>).forEach(([col, y0, sh], idx) => {
      const gap = idx < 2 ? digU * (140 - idx * 22) : 0;
      g.fillStyle = col;
      if (gap > 2) { g.fillRect(-w * 0.5, y0, w * 0.5 - gap, sh); g.fillRect(gap, y0, w * 0.5 - gap, sh); } else g.fillRect(-w * 0.5, y0, w, sh);
      g.strokeStyle = "rgba(255,244,220,0.28)"; g.lineWidth = 1.6; g.beginPath(); g.moveTo(-w * 0.5, y0); g.lineTo(w * 0.5, y0); g.stroke();
    });
    const rx = -w * 0.5 + 32;
    g.fillStyle = "#faf0d8"; g.fillRect(rx, -134, 16, 268);
    for (let i = 0; i < 10; i++) { g.fillStyle = i % 2 === 0 ? "#aa453b" : "#faf0d8"; g.fillRect(rx, -134 + i * 26.8, 16, 13.4); }
  }, { r: 16, clipPad: 6 });
  placePhysicalCutout(c, opts.deepAsset, cx, cy + 14, 202, { maxH: 188, at: 0.45 });
  if (opts.surfaceAsset) placePhysicalCutout(c, opts.surfaceAsset, cx + 232, cy - 32, 160, { maxH: 152, at: 0.15 });
  drawTagPair(c, cx, { text: opts.tagDeep, from: { x: cx, y: cy + 78 }, toX: -165, badge: opts.badgeDeep, accent: "#c3934d", at: 0.85, maxW: 308 }, opts.surfaceAsset ? { text: opts.tagSurface, from: { x: cx + 232, y: cy + 30 }, toX: 185, badge: opts.badgeSurface, accent: "#1f6356", at: 1.15, maxW: 298 } : undefined);
  return { trenchPt: { x: cx, y: cy + 14 } };
}

export function drawBespokeArchitecturalVaultAndGrid(
  c: ShotContext,
  opts: BespokeBaseOpts & { primaryAsset: string },
): { centerPt: Point } {
  const cx = opts.cx ?? 670, cy = opts.cy ?? 304, buildU = springEase(clamp((c.t - 0.1) / 1.2, 0, 1), 118, 15);
  drawCardShell(c, cx, cy, 764, 320, "#1c3848", "#e2c48d", (g, st) => {
    g.strokeStyle = "rgba(224,242,250,0.13)"; g.lineWidth = 1;
    for (let gx = -340; gx <= 340; gx += 40) { g.beginPath(); g.moveTo(gx, -144); g.lineTo(gx, 144); g.stroke(); }
    for (let gy = -132; gy <= 132; gy += 40) { g.beginPath(); g.moveTo(-358, gy); g.lineTo(358, gy); g.stroke(); }
    const colH = 168 * buildU;
    g.fillStyle = "rgba(246,233,205,0.22)"; g.strokeStyle = "#f4e5c3"; g.lineWidth = 2.4;
    for (const colX of [-248, -124, 124, 248]) { g.fillRect(colX - 14, 126 - colH, 28, colH); g.strokeRect(colX - 14, 126 - colH, 28, colH); }
    g.beginPath(); g.arc(0, 126 - colH, 124, Math.PI, 0); g.stroke();
    g.save(); g.translate(0, -118); g.rotate(Math.sin(st * 2.6) * 0.08 * (1 - smoothStep(c, 1.8, 1.5) * 0.7));
    g.strokeStyle = "#e6b45c"; g.lineWidth = 2; g.beginPath(); g.moveTo(0, 0); g.lineTo(0, 70); g.stroke();
    g.fillStyle = "#e6b45c"; g.beginPath(); g.moveTo(0, 88); g.lineTo(-9, 70); g.lineTo(9, 70); g.closePath(); g.fill(); g.restore();
  }, { r: 16 });
  placePhysicalCutout(c, opts.primaryAsset, cx - (opts.secondaryAsset ? 94 : 0), cy + 14, 202, { maxH: 192, at: 0.2 });
  if (opts.secondaryAsset) placePhysicalCutout(c, opts.secondaryAsset, cx + 172, cy + 16, 178, { maxH: 170, at: 0.55, fromDx: 20 });
  drawTagPair(c, cx, { text: opts.tagPrimary, from: { x: cx - 80, y: cy + 84 }, toX: -170, badge: opts.badgePrimary, accent: "#c3934d", at: 0.7 }, { text: opts.tagSecondary, from: { x: cx + 172, y: cy + 80 }, toX: 180, badge: opts.badgeSecondary, accent: "#1f6356", at: 1.05, maxW: 300 });
  return { centerPt: { x: cx, y: cy + 12 } };
}

export function drawBespokeMetallurgyCrucibleForge(
  c: ShotContext,
  opts: { cx?: number; cy?: number; oreAsset: string; castAsset: string; tagOre?: string; tagCast?: string; badgeOre?: string; badgeCast?: string },
): { forgePt: Point; castPt: Point } {
  const cx = opts.cx ?? 668, cy = opts.cy ?? 306, pourU = smoothStep(c, 0.35, 1.4);
  drawCardShell(c, cx, cy, 752, 316, "#2b1b17", "#d19854", (g, ft) => {
    ([["#b8402e", 88, 122], ["#e07a34", 62, 92], ["#f6c45c", 38, 64]] as Array<[string, number, number]>).forEach(([col, rw, rh], idx) => {
      const sway = Math.sin(ft * (3.2 + idx) + idx) * (7 - idx * 1.5);
      g.fillStyle = col; g.beginPath(); g.moveTo(-rw * 0.6, 118); g.quadraticCurveTo(-rw * 0.4, 118 - rh * 0.6, sway, 118 - rh); g.quadraticCurveTo(rw * 0.4, 118 - rh * 0.6, rw * 0.6, 118); g.closePath(); g.fill();
    });
    if (pourU > 0.03) {
      g.strokeStyle = "#ffbe4f"; g.lineWidth = 8; g.lineCap = "round"; g.beginPath();
      g.moveTo(-136, -22); g.quadraticCurveTo(0, -82, mix(-136, 160, pourU), mix(-22, 16, pourU)); g.stroke();
    }
  }, { lw: 2.8 });
  const leftPt = { x: cx - 202, y: cy - 4 }, rightPt = { x: cx + 202, y: cy + 4 };
  placePhysicalCutout(c, opts.oreAsset, leftPt.x, leftPt.y, 184, { maxH: 176, at: 0.1 });
  placePhysicalCutout(c, opts.castAsset, rightPt.x, rightPt.y, 194, { maxH: 184, at: 0.75, fromDy: 22 });
  drawTagPair(c, cx, { text: opts.tagOre, from: { x: leftPt.x, y: leftPt.y + 70 }, toX: -185, badge: opts.badgeOre, accent: "#c3934d", at: 0.45, maxW: 300 }, { text: opts.tagCast, from: { x: rightPt.x, y: rightPt.y + 70 }, toX: 185, badge: opts.badgeCast, accent: "#aa453b", at: 1.1, maxW: 300 });
  return { forgePt: leftPt, castPt: rightPt };
}

export function drawBespokePhoneticWaveAndScriptStone(
  c: ShotContext,
  opts: { cx?: number; cy?: number; scriptAsset: string; cognateAsset?: string; tagScript?: string; tagCognate?: string; badgeScript?: string; badgeCognate?: string },
): { wavePt: Point; scriptPt: Point } {
  const cx = opts.cx ?? 666, cy = opts.cy ?? 304, flowU = smoothStep(c, 0.1, 1.6);
  drawCardShell(c, cx, cy, 760, 316, "#f7eed8", "#c9b38c", (g, wt) => {
    ([["#1f6356", -36, 24], ["#c3934d", 4, 32], ["#aa453b", 44, 20]] as Array<[string, number, number]>).forEach(([col, yOff, amp], idx) => {
      g.strokeStyle = col; g.lineWidth = 4.5; g.lineCap = "round"; g.beginPath();
      for (let dx = 0; dx <= 610 * flowU; dx += 18) {
        const y = yOff + Math.sin(dx * 0.028 - wt * 2.4 + idx * 1.3) * amp * Math.sin((dx / 610) * Math.PI);
        dx === 0 ? g.moveTo(-305 + dx, y) : g.lineTo(-305 + dx, y);
      }
      g.stroke();
    });
  }, { grainSeed: 619 });
  const leftX = opts.cognateAsset ? cx - 190 : cx - 20;
  placePhysicalCutout(c, opts.scriptAsset, leftX, cy - 6, 198, { maxH: 188, at: 0.18 });
  if (opts.cognateAsset) placePhysicalCutout(c, opts.cognateAsset, cx + 198, cy - 4, 190, { maxH: 182, at: 0.58, fromDx: 22 });
  drawTagPair(c, cx, { text: opts.tagScript, from: { x: leftX, y: cy + 68 }, toX: -175, badge: opts.badgeScript, accent: "#1f6356", at: 0.65 }, { text: opts.tagCognate, from: { x: cx + 198, y: cy + 68 }, toX: 185, badge: opts.badgeCognate, accent: "#aa453b", at: 1.05, maxW: 302 });
  return { wavePt: { x: cx, y: cy }, scriptPt: { x: leftX, y: cy - 6 } };
}

export function drawBespokeArterialPulseHemodynamics(
  c: ShotContext,
  opts: BespokeBaseOpts & { highPressure?: boolean; primaryAsset: string },
): { vesselPt: Point; gaugePt: Point } {
  const cx = opts.cx ?? 666, cy = opts.cy ?? 304, isHigh = opts.highPressure ?? true, fillU = smoothStep(c, 0.2, 1.3);
  drawCardShell(c, cx, cy, 760, 316, isHigh ? "#2b191b" : "#f7f0de", isHigh ? "#cf6a5f" : "#9cb8ad", (g, pt) => {
    const bw = Math.pow(0.5 + 0.5 * Math.sin(pt * 4.2), 2), wo = 64 + bw * (isHigh ? 4 : 10), lh = (isHigh ? 24 : 42) + bw * 5;
    g.fillStyle = "#b5493e"; roundRectPath(g, -318, -wo, 454, wo * 2, 24); g.fill();
    g.fillStyle = "#6d1d1a"; roundRectPath(g, -310, -lh, 438, lh * 2, 16); g.fill();
    for (let i = 0; i < 6; i++) {
      g.fillStyle = "#eb6b5e"; g.beginPath();
      g.ellipse(-288 + (((i / 6) + pt * (isHigh ? 0.34 : 0.22)) % 1) * 396, Math.sin(i * 2.1 + pt * 2) * (lh * 0.42), 14, 9.5, 0.15, 0, Math.PI * 2); g.fill();
    }
    roundRectPath(g, 221, -122, 50, 244, 14); g.fillStyle = "#faf2df"; g.fill(); g.strokeStyle = "#7d684c"; g.lineWidth = 2.2; g.stroke();
    const colH = mix(68, isHigh ? 194 : 120, fillU) + bw * 10;
    roundRectPath(g, 233, 108 - colH, 26, colH, 8); g.fillStyle = isHigh ? "#c4453a" : "#2f8572"; g.fill();
    g.strokeStyle = "#b5493e"; g.lineWidth = 2.4; g.setLineDash([5, 4]); g.beginPath(); g.moveTo(210, -22); g.lineTo(282, -22); g.stroke(); g.setLineDash([]);
  });
  placePhysicalCutout(c, opts.primaryAsset, cx - 102, cy + 4, 180, { maxH: 172, at: 0.2 });
  if (opts.secondaryAsset) placePhysicalCutout(c, opts.secondaryAsset, cx + 92, cy + 6, 160, { maxH: 154, at: 0.55 });
  drawTagPair(c, cx, { text: opts.tagPrimary, from: { x: cx - 102, y: cy + 68 }, toX: -175, badge: opts.badgePrimary, accent: isHigh ? "#b5493e" : "#1f6356", at: 0.65, maxW: 310 }, { text: opts.tagSecondary, from: { x: cx + 246, y: cy + 80 }, toX: 185, badge: opts.badgeSecondary, accent: "#c3934d", at: 1.05, maxW: 304 });
  return { vesselPt: { x: cx - 96, y: cy }, gaugePt: { x: cx + 246, y: cy - 20 } };
}

export function drawBespokeNephronIonExchangePump(
  c: ShotContext,
  opts: { cx?: number; cy?: number; inflowAsset: string; organAsset?: string; tagInflow?: string; tagOrgan?: string; badgeInflow?: string; badgeOrgan?: string },
): { pumpPt: Point; clearancePt: Point } {
  const cx = opts.cx ?? 668, cy = opts.cy ?? 304, exchU = smoothStep(c, 0.2, 1.65);
  drawCardShell(c, cx, cy, 760, 316, "#eef5f1", "#8cb5a8", (g, rt) => {
    g.fillStyle = "#d9c49e"; roundRectPath(g, -22, -138, 44, 276, 14); g.fill();
    g.save(); g.rotate(exchU * Math.PI * 1.25); g.fillStyle = "#1f6356"; g.beginPath(); g.arc(0, 0, 50, 0, Math.PI * 2); g.fill();
    g.strokeStyle = "#fff6e3"; g.lineWidth = 3; g.stroke();
    for (let k = 0; k < 4; k++) { const a = (k / 4) * Math.PI * 2; g.beginPath(); g.moveTo(0, 0); g.lineTo(Math.cos(a) * 46, Math.sin(a) * 46); g.stroke(); }
    g.restore();
    for (let i = 0; i < 4; i++) {
      const u = clamp(exchU * 1.2 - i * 0.14, 0, 1);
      g.fillStyle = "#2f8572"; g.beginPath(); g.arc(mix(-240, -66, u), -68 + i * 44, 12.5, 0, Math.PI * 2); g.fill();
      g.fillStyle = "#c4453a"; g.beginPath(); g.rect(mix(62, 264, u) - 10.5, -64 + i * 44 + Math.sin(rt * 2 + i) * 4 - 10.5, 21, 21); g.fill();
    }
  });
  placePhysicalCutout(c, opts.inflowAsset, cx - 214, cy + 6, 180, { maxH: 172, at: 0.15 });
  if (opts.organAsset) placePhysicalCutout(c, opts.organAsset, cx + 214, cy + 6, 180, { maxH: 172, at: 0.45, fromDx: 18 });
  drawTagPair(c, cx, { text: opts.tagInflow, from: { x: cx - 214, y: cy + 70 }, toX: -180, badge: opts.badgeInflow, accent: "#1f6356", at: 0.65 }, { text: opts.tagOrgan, from: { x: cx + 214, y: cy + 70 }, toX: 185, badge: opts.badgeOrgan, accent: "#b5493e", at: 1.05 });
  return { pumpPt: { x: cx, y: cy }, clearancePt: { x: cx + 214, y: cy } };
}

export function drawBespokeMucosalBarrierAndImmuneShield(
  c: ShotContext,
  opts: { cx?: number; cy?: number; shieldAsset: string; triggerAsset?: string; intact?: boolean; tagShield?: string; tagTrigger?: string; badgeShield?: string; badgeTrigger?: string },
): { shieldPt: Point; triggerPt: Point } {
  const cx = opts.cx ?? 668, cy = opts.cy ?? 304, intact = opts.intact ?? true, sweepU = smoothStep(c, 0.15, 1.35);
  drawCardShell(c, cx, cy, 760, 316, intact ? "#f5efe0" : "#2c1b1d", intact ? "#8eb5a6" : "#c76257", (g) => {
    for (let i = -5; i <= 5; i++) {
      const gap = !intact && (i === 0 || i === 1) ? 20 * sweepU : 2;
      roundRectPath(g, i * 62 + (i > 0 ? gap : -gap) - 28, 54, 56, 62, 12);
      g.fillStyle = intact ? "#d9a982" : "#9c5e54"; g.fill(); g.strokeStyle = "#fff4e2"; g.lineWidth = 1.6; g.stroke();
    }
    if (intact) {
      g.strokeStyle = "#2b7d6b"; g.lineWidth = 6.8; g.lineCap = "round"; g.beginPath(); g.arc(0, 52, 158, Math.PI, Math.PI + Math.PI * sweepU); g.stroke();
    }
  });
  const leftX = opts.triggerAsset ? cx - 180 : cx;
  placePhysicalCutout(c, opts.shieldAsset, leftX, cy - 16, 188, { maxH: 178, at: 0.18 });
  if (opts.triggerAsset) placePhysicalCutout(c, opts.triggerAsset, cx + 188, cy - 18, 180, { maxH: 172, at: 0.52, fromDy: -22 });
  drawTagPair(c, cx, { text: opts.tagShield, from: { x: leftX, y: cy + 60 }, toX: -175, badge: opts.badgeShield, accent: intact ? "#1f6356" : "#b5493e", at: 0.65 }, opts.triggerAsset ? { text: opts.tagTrigger, from: { x: cx + 188, y: cy + 60 }, toX: 185, badge: opts.badgeTrigger, accent: "#b5493e", at: 1.05, maxW: 302 } : undefined);
  return { shieldPt: { x: leftX, y: cy - 16 }, triggerPt: { x: cx + 188, y: cy - 18 } };
}
