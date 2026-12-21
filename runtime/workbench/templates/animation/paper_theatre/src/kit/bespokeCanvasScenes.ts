import type { Point, ShotContext } from "./types";
import { clamp, mix, phase, springEase } from "./motion";
import { fillPaperGrain, roundRectPath } from "./papercutStage";
import { drawAnchoredObjectTag, placePhysicalCutout } from "./theatreDirector";

function smoothStep(c: ShotContext, at: number, dur = 1.0): number {
  const p = phase(c.t, at, at + Math.max(0.15, dur));
  return p * p * (3 - 2 * p);
}

/**
 * BESPOKE 1: CELESTIAL SUPERNOVA, PRECESSION & ARMILLARY ASTROLABE (`freeform_canvas:celestial_astrolabe`)
 * Handcrafted cut-paper indigo night dome, rotating brass meridian rings, constellation vectors,
 * pulsing guest-star / solar shockwave ripples, and grounded artifact specimen.
 */
export function drawBespokeCelestialSupernovaAstrolabe(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    primaryAsset: string;
    secondaryAsset?: string;
    tagPrimary?: string;
    tagSecondary?: string;
    badgePrimary?: string;
    badgeSecondary?: string;
  },
): { starPt: Point; instrumentPt: Point } {
  const cx = opts.cx ?? 666;
  const cy = opts.cy ?? 308;
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  const openU = smoothStep(c, 0.05, 1.3);
  const pulse = 0.5 + 0.5 * Math.sin(Math.min(c.t, c.beat.end - c.beat.start - 1.4) * 3.1);

  g.save();
  g.translate(cx, cy);
  // Deep indigo layered celestial paper disc (r=152 keeps world top at y=156, clear of top stage heading!)
  g.shadowColor = "rgba(10,14,28,0.38)";
  g.shadowBlur = 16;
  g.shadowOffsetY = 6;
  g.beginPath();
  g.arc(0, 0, 152, 0, Math.PI * 2);
  g.fillStyle = "#16263d";
  g.fill();
  g.shadowColor = "transparent";
  fillPaperGrain(g, -150, -150, 300, 300, 401, 180, 0.08);

  // Outer brass horizon ring + rotating ecliptic precession ring
  g.strokeStyle = "#d7a95c";
  g.lineWidth = 3.8;
  g.beginPath();
  g.arc(0, 0, 148, 0, Math.PI * 2);
  g.stroke();

  g.save();
  g.rotate(-0.32 + openU * 0.62);
  g.strokeStyle = "rgba(236,197,122,0.68)";
  g.lineWidth = 2.1;
  g.beginPath();
  g.ellipse(0, 0, 138, 64, 0, 0, Math.PI * 2);
  g.stroke();
  for (let i = 0; i < 16; i++) {
    const a = (i / 16) * Math.PI * 2;
    g.beginPath();
    g.moveTo(Math.cos(a) * 134, Math.sin(a) * 134);
    g.lineTo(Math.cos(a) * 145, Math.sin(a) * 145);
    g.stroke();
  }
  g.restore();

  // Constellation star links
  const stars: Array<[number, number, number]> = [
    [-96, -52, 3.4],
    [-48, -78, 4.0],
    [16, -62, 3.6],
    [80, -40, 4.8],
    [102, 20, 3.2],
    [-74, 42, 3.4],
  ];
  g.strokeStyle = "rgba(248,232,188,0.34)";
  g.lineWidth = 1.5;
  g.beginPath();
  stars.forEach(([sx, sy], idx) => (idx === 0 ? g.moveTo(sx, sy) : g.lineTo(sx, sy)));
  g.stroke();
  for (const [sx, sy, sr] of stars) {
    g.fillStyle = "#fff5d6";
    g.beginPath();
    g.arc(sx, sy, sr, 0, Math.PI * 2);
    g.fill();
  }

  // Expanding guest-star / celestial flare shockwave at (+66, -56)
  const burstU = smoothStep(c, 0.45, 1.45);
  const bx = 66;
  const by = -56;
  for (let ring = 0; ring < 3; ring++) {
    const rProg = clamp(burstU * 1.25 - ring * 0.22, 0, 1);
    if (rProg > 0.02) {
      g.strokeStyle = `rgba(255, 214, 122, ${(1 - rProg * 0.72) * 0.78})`;
      g.lineWidth = 2.5 - ring * 0.5;
      g.beginPath();
      g.arc(bx, by, 10 + rProg * (36 + ring * 14), 0, Math.PI * 2);
      g.stroke();
    }
  }
  // 8-point cut-paper starburst
  g.save();
  g.translate(bx, by);
  g.rotate(openU * 0.28);
  g.fillStyle = "#ffd97d";
  g.beginPath();
  for (let i = 0; i < 16; i++) {
    const rad = i % 2 === 0 ? 19 + pulse * 3.5 : 6;
    const ang = (i / 16) * Math.PI * 2;
    if (i === 0) g.moveTo(Math.cos(ang) * rad, Math.sin(ang) * rad);
    else g.lineTo(Math.cos(ang) * rad, Math.sin(ang) * rad);
  }
  g.closePath();
  g.fill();
  g.restore();
  g.restore();
  c.stage.tracking = prev;

  const leftSpecimenX = opts.secondaryAsset ? cx - 210 : cx - 32;
  placePhysicalCutout(c, opts.primaryAsset, leftSpecimenX, cy + 16, 192, { maxH: 182, at: 0.15 });
  if (opts.secondaryAsset) {
    placePhysicalCutout(c, opts.secondaryAsset, cx + 216, cy + 20, 182, { maxH: 174, at: 0.55, fromDx: 22 });
  }

  if (opts.tagPrimary) {
    drawAnchoredObjectTag(c, opts.tagPrimary, { x: cx + 66, y: cy - 42 }, { x: cx - 165, y: 492 }, {
      badge: opts.badgePrimary,
      accent: "#c3934d",
      at: 0.72,
      maxWidth: 306,
    });
  }
  if (opts.tagSecondary) {
    drawAnchoredObjectTag(c, opts.tagSecondary, { x: cx + 188, y: cy + 56 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeSecondary,
      accent: "#2c5364",
      at: 1.1,
      maxWidth: 302,
    });
  }

  return { starPt: { x: cx + 66, y: cy - 56 }, instrumentPt: { x: leftSpecimenX, y: cy + 16 } };
}

/**
 * BESPOKE 2: MARITIME VOYAGE, OCEAN CURRENTS & QUARANTINE LAGOON (`freeform_canvas:maritime_currents`)
 * Scissored multi-layer 2.5D paper waves sliding in counter-phase, compass rhumb lines,
 * harbor island quarantine barrier, and rocking ship/artifact cutouts.
 */
export function drawBespokeMaritimeVoyageCurrents(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    vesselAsset: string;
    portAsset?: string;
    tagVessel?: string;
    tagPort?: string;
    badgeVessel?: string;
    badgePort?: string;
  },
): { vesselPt: Point; portPt: Point } {
  const cx = opts.cx ?? 664;
  const cy = opts.cy ?? 308;
  const w = 780;
  const h = 318;
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  const sailU = smoothStep(c, 0.1, 2.2);
  const waveT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));

  g.save();
  g.translate(cx, cy);
  g.shadowColor = "rgba(16,24,32,0.30)";
  g.shadowBlur = 16;
  g.shadowOffsetY = 6;
  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 18);
  g.fillStyle = "#dce8e5";
  g.fill();
  g.shadowColor = "transparent";

  // Clip inside maritime shadowbox frame
  g.save();
  roundRectPath(g, -w * 0.5 + 8, -h * 0.5 + 8, w - 16, h - 16, 14);
  g.clip();

  // Portolan compass rhumb lines radiating from top-left navigation rose
  g.strokeStyle = "rgba(44,83,100,0.16)";
  g.lineWidth = 1.2;
  for (let i = 0; i < 12; i++) {
    const a = (i / 12) * Math.PI * 2;
    g.beginPath();
    g.moveTo(-250, -90);
    g.lineTo(-250 + Math.cos(a) * 860, -90 + Math.sin(a) * 860);
    g.stroke();
  }

  // Three layered scissored paper wave bands with counter-parallax
  const waveColors = ["#6e9aa4", "#3d6f7d", "#1e4b59"];
  waveColors.forEach((col, layer) => {
    const baseY = 30 + layer * 40;
    const shift = Math.sin(waveT * (1.5 + layer * 0.35) + layer * 1.4) * (18 + layer * 6);
    g.fillStyle = col;
    g.beginPath();
    g.moveTo(-w * 0.55, h * 0.55);
    for (let x = -w * 0.55; x <= w * 0.55; x += 36) {
      const crest = Math.sin((x + shift) * 0.032 + layer) * (10 + layer * 3);
      g.lineTo(x, baseY + crest);
    }
    g.lineTo(w * 0.55, h * 0.55);
    g.closePath();
    g.fill();
    g.strokeStyle = "rgba(255,250,238,0.65)";
    g.lineWidth = 2;
    g.stroke();
  });

  // Dashed sea-lane route arc from vessel to port/island
  g.setLineDash([8, 6]);
  g.strokeStyle = "#d49a45";
  g.lineWidth = 3.5;
  g.beginPath();
  g.moveTo(-220, 12);
  g.quadraticCurveTo(0, -64, 218 * sailU - 220 * (1 - sailU), 4);
  g.stroke();
  g.setLineDash([]);
  g.restore();

  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 18);
  g.strokeStyle = "#b89f74";
  g.lineWidth = 3;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;

  const vx = mix(cx - 222, cx - 100, sailU);
  const vy = cy - 6 + Math.sin(waveT * 2.1) * 5;
  const px = cx + 205;
  const py = cy - 12;

  placePhysicalCutout(c, opts.vesselAsset, vx, vy, 190, {
    maxH: 180,
    rotation: Math.sin(waveT * 1.9) * 0.035,
    shadow: false,
  });
  if (opts.portAsset) {
    placePhysicalCutout(c, opts.portAsset, px, py, 186, { maxH: 178, at: 0.35, fromDx: 20 });
  }

  if (opts.tagVessel) {
    drawAnchoredObjectTag(c, opts.tagVessel, { x: vx, y: vy + 62 }, { x: cx - 175, y: 492 }, {
      badge: opts.badgeVessel,
      accent: "#2c5364",
      at: 0.5,
      maxWidth: 306,
    });
  }
  if (opts.tagPort) {
    drawAnchoredObjectTag(c, opts.tagPort, { x: px, y: py + 62 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgePort,
      accent: "#aa453b",
      at: 0.95,
      maxWidth: 306,
    });
  }

  return { vesselPt: { x: vx, y: vy }, portPt: { x: px, y: py } };
}

/**
 * BESPOKE 3: ARCHAEOLOGICAL STRATIGRAPHY EXCAVATION TRENCH (`freeform_canvas:stratigraphy_trench`)
 * Multi-layer geological/cultural earth strata sliding apart to expose buried material evidence with depth gauge.
 */
export function drawBespokeStratigraphyExcavationTrench(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    deepAsset: string;
    surfaceAsset?: string;
    tagDeep?: string;
    tagSurface?: string;
    badgeDeep?: string;
    badgeSurface?: string;
  },
): { trenchPt: Point } {
  const cx = opts.cx ?? 672;
  const cy = opts.cy ?? 306;
  const w = 756;
  const h = 320;
  const digU = smoothStep(c, 0.25, 1.35);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 16);
  g.fillStyle = "#2b211a";
  g.fill();

  g.save();
  roundRectPath(g, -w * 0.5 + 6, -h * 0.5 + 6, w - 12, h - 12, 12);
  g.clip();

  const strata: Array<[string, number, number]> = [
    ["#c9b18a", -154, 64],
    ["#9e7b56", -90, 72],
    ["#6d4e35", -18, 82],
    ["#463122", 64, 98],
  ];
  strata.forEach(([col, y0, sh], idx) => {
    const partGap = idx < 2 ? digU * (140 - idx * 22) : 0;
    g.fillStyle = col;
    if (partGap > 2) {
      g.fillRect(-w * 0.5, y0, w * 0.5 - partGap, sh);
      g.fillRect(partGap, y0, w * 0.5 - partGap, sh);
    } else {
      g.fillRect(-w * 0.5, y0, w, sh);
    }
    g.strokeStyle = "rgba(255,244,220,0.28)";
    g.lineWidth = 1.6;
    g.beginPath();
    g.moveTo(-w * 0.5, y0);
    g.lineTo(w * 0.5, y0);
    g.stroke();
  });

  // Archaeologist stadia depth ruler on left trench wall
  const rx = -w * 0.5 + 32;
  g.fillStyle = "#faf0d8";
  g.fillRect(rx, -134, 16, 268);
  for (let i = 0; i < 10; i++) {
    g.fillStyle = i % 2 === 0 ? "#aa453b" : "#faf0d8";
    g.fillRect(rx, -134 + i * 26.8, 16, 13.4);
  }
  g.restore();

  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 16);
  g.strokeStyle = "#d4b483";
  g.lineWidth = 2.6;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;

  placePhysicalCutout(c, opts.deepAsset, cx, cy + 14, 202, { maxH: 188, at: 0.45 });
  if (opts.surfaceAsset) {
    placePhysicalCutout(c, opts.surfaceAsset, cx + 232, cy - 32, 160, { maxH: 152, at: 0.15 });
  }

  if (opts.tagDeep) {
    drawAnchoredObjectTag(c, opts.tagDeep, { x: cx, y: cy + 78 }, { x: cx - 165, y: 492 }, {
      badge: opts.badgeDeep,
      accent: "#c3934d",
      at: 0.85,
      maxWidth: 308,
    });
  }
  if (opts.tagSurface && opts.surfaceAsset) {
    drawAnchoredObjectTag(c, opts.tagSurface, { x: cx + 232, y: cy + 30 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeSurface,
      accent: "#1f6356",
      at: 1.15,
      maxWidth: 298,
    });
  }

  return { trenchPt: { x: cx, y: cy + 14 } };
}

/**
 * BESPOKE 4: ARCHITECTURAL TIMBER/VAULT BLUEPRINT & LOAD GRID (`freeform_canvas:architectural_vault`)
 * Indigo cyanotype architectural paper grid with rising structural columns, arch truss, and plumb-line pendulum.
 */
export function drawBespokeArchitecturalVaultAndGrid(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    primaryAsset: string;
    secondaryAsset?: string;
    tagPrimary?: string;
    tagSecondary?: string;
    badgePrimary?: string;
    badgeSecondary?: string;
  },
): { centerPt: Point } {
  const cx = opts.cx ?? 670;
  const cy = opts.cy ?? 304;
  const w = 764;
  const h = 320;
  const buildU = springEase(clamp((c.t - 0.1) / 1.2, 0, 1), 118, 15);
  const swingT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 16);
  g.fillStyle = "#1c3848";
  g.fill();

  // Architectural blueprint drafting grid
  g.strokeStyle = "rgba(224,242,250,0.13)";
  g.lineWidth = 1;
  for (let gx = -340; gx <= 340; gx += 40) {
    g.beginPath();
    g.moveTo(gx, -144);
    g.lineTo(gx, 144);
    g.stroke();
  }
  for (let gy = -132; gy <= 132; gy += 40) {
    g.beginPath();
    g.moveTo(-358, gy);
    g.lineTo(358, gy);
    g.stroke();
  }

  // Rising cut-paper colonnade + triangular seismic / vault truss
  const colH = 168 * buildU;
  g.fillStyle = "rgba(246,233,205,0.22)";
  g.strokeStyle = "#f4e5c3";
  g.lineWidth = 2.4;
  for (const colX of [-248, -124, 124, 248]) {
    g.fillRect(colX - 14, 126 - colH, 28, colH);
    g.strokeRect(colX - 14, 126 - colH, 28, colH);
  }
  g.beginPath();
  g.arc(0, 126 - colH, 124, Math.PI, 0);
  g.stroke();

  // Brass plumb-bob pendulum verifying structural equilibrium
  const pendAng = Math.sin(swingT * 2.6) * 0.08 * (1 - smoothStep(c, 1.8, 1.5) * 0.7);
  g.save();
  g.translate(0, -118);
  g.rotate(pendAng);
  g.strokeStyle = "#e6b45c";
  g.lineWidth = 2;
  g.beginPath();
  g.moveTo(0, 0);
  g.lineTo(0, 70);
  g.stroke();
  g.fillStyle = "#e6b45c";
  g.beginPath();
  g.moveTo(0, 88);
  g.lineTo(-9, 70);
  g.lineTo(9, 70);
  g.closePath();
  g.fill();
  g.restore();

  roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 16);
  g.strokeStyle = "#e2c48d";
  g.lineWidth = 2.6;
  g.stroke();
  g.restore();
  c.stage.tracking = prev;

  placePhysicalCutout(c, opts.primaryAsset, cx - (opts.secondaryAsset ? 94 : 0), cy + 14, 202, {
    maxH: 192,
    at: 0.2,
  });
  if (opts.secondaryAsset) {
    placePhysicalCutout(c, opts.secondaryAsset, cx + 172, cy + 16, 178, { maxH: 170, at: 0.55, fromDx: 20 });
  }

  if (opts.tagPrimary) {
    drawAnchoredObjectTag(c, opts.tagPrimary, { x: cx - 80, y: cy + 84 }, { x: cx - 170, y: 492 }, {
      badge: opts.badgePrimary,
      accent: "#c3934d",
      at: 0.7,
      maxWidth: 306,
    });
  }
  if (opts.tagSecondary) {
    drawAnchoredObjectTag(c, opts.tagSecondary, { x: cx + 172, y: cy + 80 }, { x: cx + 180, y: 492 }, {
      badge: opts.badgeSecondary,
      accent: "#1f6356",
      at: 1.05,
      maxWidth: 300,
    });
  }

  return { centerPt: { x: cx, y: cy + 12 } };
}

/**
 * BESPOKE 5: METALLURGY CRUCIBLE, KILN FLAME & CRAFT TRANSFORMATION (`freeform_canvas:metallurgy_crucible`)
 * Layered terracotta/amber papercut flames, molten metal stream, and cast artifact emergence.
 */
export function drawBespokeMetallurgyCrucibleForge(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    oreAsset: string;
    castAsset: string;
    tagOre?: string;
    tagCast?: string;
    badgeOre?: string;
    badgeCast?: string;
  },
): { forgePt: Point; castPt: Point } {
  const cx = opts.cx ?? 668;
  const cy = opts.cy ?? 306;
  const pourU = smoothStep(c, 0.35, 1.4);
  const flickerT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -376, -158, 752, 316, 18);
  g.fillStyle = "#2b1b17";
  g.fill();
  roundRectPath(g, -376, -158, 752, 316, 18);
  g.strokeStyle = "#d19854";
  g.lineWidth = 2.8;
  g.stroke();

  // Layered cut-paper furnace tongues at center hearth
  const flamePalette: Array<[string, number, number]> = [
    ["#b8402e", 88, 122],
    ["#e07a34", 62, 92],
    ["#f6c45c", 38, 64],
  ];
  flamePalette.forEach(([col, rw, rh], idx) => {
    const sway = Math.sin(flickerT * (3.2 + idx) + idx) * (7 - idx * 1.5);
    g.fillStyle = col;
    g.beginPath();
    g.moveTo(-rw * 0.6, 118);
    g.quadraticCurveTo(-rw * 0.4, 118 - rh * 0.6, sway, 118 - rh);
    g.quadraticCurveTo(rw * 0.4, 118 - rh * 0.6, rw * 0.6, 118);
    g.closePath();
    g.fill();
  });

  // Glowing molten bronze pouring arc from left crucible to right mold
  if (pourU > 0.03) {
    g.strokeStyle = "#ffbe4f";
    g.lineWidth = 8;
    g.lineCap = "round";
    g.beginPath();
    g.moveTo(-136, -22);
    g.quadraticCurveTo(0, -82, mix(-136, 160, pourU), mix(-22, 16, pourU));
    g.stroke();
  }
  g.restore();
  c.stage.tracking = prev;

  const leftPt = { x: cx - 202, y: cy - 4 };
  const rightPt = { x: cx + 202, y: cy + 4 };
  placePhysicalCutout(c, opts.oreAsset, leftPt.x, leftPt.y, 184, { maxH: 176, at: 0.1 });
  placePhysicalCutout(c, opts.castAsset, rightPt.x, rightPt.y, 194, { maxH: 184, at: 0.75, fromDy: 22 });

  if (opts.tagOre) {
    drawAnchoredObjectTag(c, opts.tagOre, { x: leftPt.x, y: leftPt.y + 70 }, { x: cx - 185, y: 492 }, {
      badge: opts.badgeOre,
      accent: "#c3934d",
      at: 0.45,
      maxWidth: 300,
    });
  }
  if (opts.tagCast) {
    drawAnchoredObjectTag(c, opts.tagCast, { x: rightPt.x, y: rightPt.y + 70 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeCast,
      accent: "#aa453b",
      at: 1.1,
      maxWidth: 300,
    });
  }

  return { forgePt: leftPt, castPt: rightPt };
}

/**
 * BESPOKE 6: PHONETIC SOUND-WAVE RIBBONS & EPIGRAPHIC SCRIPT TABLET (`freeform_canvas:phonetic_wave_script`)
 * Acoustic pitch-contour paper ribbons flowing across linguistic strata into inscribed script specimens.
 */
export function drawBespokePhoneticWaveAndScriptStone(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    scriptAsset: string;
    cognateAsset?: string;
    tagScript?: string;
    tagCognate?: string;
    badgeScript?: string;
    badgeCognate?: string;
  },
): { wavePt: Point; scriptPt: Point } {
  const cx = opts.cx ?? 666;
  const cy = opts.cy ?? 304;
  const flowU = smoothStep(c, 0.1, 1.6);
  const waveT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.fillStyle = "#f7eed8";
  g.fill();
  fillPaperGrain(g, -374, -152, 748, 304, 619, 220, 0.07);
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.strokeStyle = "#c9b38c";
  g.lineWidth = 2.6;
  g.stroke();

  // Acoustic formant / tone-contour paper ribbons across center-left
  const ribbons: Array<[string, number, number]> = [
    ["#1f6356", -36, 24],
    ["#c3934d", 4, 32],
    ["#aa453b", 44, 20],
  ];
  ribbons.forEach(([col, yOff, amp], idx) => {
    g.strokeStyle = col;
    g.lineWidth = 4.5;
    g.lineCap = "round";
    g.beginPath();
    const maxSpan = 610 * flowU;
    for (let dx = 0; dx <= maxSpan; dx += 18) {
      const x = -305 + dx;
      const env = Math.sin((dx / 610) * Math.PI);
      const y = yOff + Math.sin(dx * 0.028 - waveT * 2.4 + idx * 1.3) * amp * env;
      if (dx === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    }
    g.stroke();
  });
  g.restore();
  c.stage.tracking = prev;

  const leftX = opts.cognateAsset ? cx - 190 : cx - 20;
  placePhysicalCutout(c, opts.scriptAsset, leftX, cy - 6, 198, { maxH: 188, at: 0.18 });
  if (opts.cognateAsset) {
    placePhysicalCutout(c, opts.cognateAsset, cx + 198, cy - 4, 190, { maxH: 182, at: 0.58, fromDx: 22 });
  }

  if (opts.tagScript) {
    drawAnchoredObjectTag(c, opts.tagScript, { x: leftX, y: cy + 68 }, { x: cx - 175, y: 492 }, {
      badge: opts.badgeScript,
      accent: "#1f6356",
      at: 0.65,
      maxWidth: 306,
    });
  }
  if (opts.tagCognate) {
    drawAnchoredObjectTag(c, opts.tagCognate, { x: cx + 198, y: cy + 68 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeCognate,
      accent: "#aa453b",
      at: 1.05,
      maxWidth: 302,
    });
  }

  return { wavePt: { x: cx, y: cy }, scriptPt: { x: leftX, y: cy - 6 } };
}

/**
 * BESPOKE 7: CLINICAL ARTERIAL PULSE HEMODYNAMICS & MMHG COLUMN (`freeform_canvas:arterial_hemodynamics`)
 * Cut-paper blood vessel cross-section with live systolic pressure wave, lumen constriction vs relaxation,
 * and rising/falling mercury aneroid pressure gauge.
 */
export function drawBespokeArterialPulseHemodynamics(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    highPressure?: boolean;
    primaryAsset: string;
    secondaryAsset?: string;
    tagPrimary?: string;
    tagSecondary?: string;
    badgePrimary?: string;
    badgeSecondary?: string;
  },
): { vesselPt: Point; gaugePt: Point } {
  const cx = opts.cx ?? 666;
  const cy = opts.cy ?? 304;
  const isHigh = opts.highPressure ?? true;
  const pulseT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));
  const beatWave = Math.pow(0.5 + 0.5 * Math.sin(pulseT * 4.2), 2);
  const fillU = smoothStep(c, 0.2, 1.3);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.fillStyle = isHigh ? "#2b191b" : "#f7f0de";
  g.fill();
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.strokeStyle = isHigh ? "#cf6a5f" : "#9cb8ad";
  g.lineWidth = 2.6;
  g.stroke();

  // Layered cut-paper arterial conduit across center-left
  const wallOuter = 64 + beatWave * (isHigh ? 4 : 10);
  const lumenHalf = (isHigh ? 24 : 42) + beatWave * 5;
  g.fillStyle = "#b5493e";
  roundRectPath(g, -318, -wallOuter, 454, wallOuter * 2, 24);
  g.fill();
  g.fillStyle = "#6d1d1a";
  roundRectPath(g, -310, -lumenHalf, 438, lumenHalf * 2, 16);
  g.fill();

  for (let i = 0; i < 6; i++) {
    const prog = ((i / 6) + pulseT * (isHigh ? 0.34 : 0.22)) % 1;
    const rx = -288 + prog * 396;
    const ry = Math.sin(i * 2.1 + pulseT * 2) * (lumenHalf * 0.42);
    g.fillStyle = "#eb6b5e";
    g.beginPath();
    g.ellipse(rx, ry, 14, 9.5, 0.15, 0, Math.PI * 2);
    g.fill();
  }

  // Right-side vertical cut-paper mmHg clinical manometer column
  const gx = 246;
  roundRectPath(g, gx - 25, -122, 50, 244, 14);
  g.fillStyle = "#faf2df";
  g.fill();
  g.strokeStyle = "#7d684c";
  g.lineWidth = 2.2;
  g.stroke();

  const colH = mix(68, isHigh ? 194 : 120, fillU) + beatWave * 10;
  roundRectPath(g, gx - 13, 108 - colH, 26, colH, 8);
  g.fillStyle = isHigh ? "#c4453a" : "#2f8572";
  g.fill();

  g.strokeStyle = "#b5493e";
  g.lineWidth = 2.4;
  g.setLineDash([5, 4]);
  g.beginPath();
  g.moveTo(gx - 36, -22);
  g.lineTo(gx + 36, -22);
  g.stroke();
  g.setLineDash([]);
  g.restore();
  c.stage.tracking = prev;

  placePhysicalCutout(c, opts.primaryAsset, cx - 102, cy + 4, 180, { maxH: 172, at: 0.2 });
  if (opts.secondaryAsset) {
    placePhysicalCutout(c, opts.secondaryAsset, cx + 92, cy + 6, 160, { maxH: 154, at: 0.55 });
  }

  if (opts.tagPrimary) {
    drawAnchoredObjectTag(c, opts.tagPrimary, { x: cx - 102, y: cy + 68 }, { x: cx - 175, y: 492 }, {
      badge: opts.badgePrimary,
      accent: isHigh ? "#b5493e" : "#1f6356",
      at: 0.65,
      maxWidth: 310,
    });
  }
  if (opts.tagSecondary) {
    drawAnchoredObjectTag(c, opts.tagSecondary, { x: cx + 246, y: cy + 80 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeSecondary,
      accent: "#c3934d",
      at: 1.05,
      maxWidth: 304,
    });
  }

  return { vesselPt: { x: cx - 96, y: cy }, gaugePt: { x: cx + 246, y: cy - 20 } };
}

/**
 * BESPOKE 8: NEPHRON POTASSIUM-SODIUM ION EXCHANGE & METABOLIC GATE (`freeform_canvas:nephron_ion_gate`)
 * Cut-paper renal/cellular exchange membrane where beneficial ions/keys displace overload particles into clearance!
 */
export function drawBespokeNephronIonExchangePump(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    inflowAsset: string;
    organAsset?: string;
    tagInflow?: string;
    tagOrgan?: string;
    badgeInflow?: string;
    badgeOrgan?: string;
  },
): { pumpPt: Point; clearancePt: Point } {
  const cx = opts.cx ?? 668;
  const cy = opts.cy ?? 304;
  const exchU = smoothStep(c, 0.2, 1.65);
  const rotT = Math.min(c.t, Math.max(0.5, c.beat.end - c.beat.start - 1.5));

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.fillStyle = "#eef5f1";
  g.fill();
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.strokeStyle = "#8cb5a8";
  g.lineWidth = 2.6;
  g.stroke();

  g.fillStyle = "#d9c49e";
  roundRectPath(g, -22, -138, 44, 276, 14);
  g.fill();

  g.save();
  g.rotate(exchU * Math.PI * 1.25);
  g.fillStyle = "#1f6356";
  g.beginPath();
  g.arc(0, 0, 50, 0, Math.PI * 2);
  g.fill();
  g.strokeStyle = "#fff6e3";
  g.lineWidth = 3;
  g.stroke();
  for (let k = 0; k < 4; k++) {
    const a = (k / 4) * Math.PI * 2;
    g.beginPath();
    g.moveTo(0, 0);
    g.lineTo(Math.cos(a) * 46, Math.sin(a) * 46);
    g.stroke();
  }
  g.restore();

  for (let i = 0; i < 4; i++) {
    const u = clamp(exchU * 1.2 - i * 0.14, 0, 1);
    const inX = mix(-240, -66, u);
    const inY = -68 + i * 44;
    g.fillStyle = "#2f8572";
    g.beginPath();
    g.arc(inX, inY, 12.5, 0, Math.PI * 2);
    g.fill();

    const outX = mix(62, 264, u);
    const outY = -64 + i * 44 + Math.sin(rotT * 2 + i) * 4;
    g.fillStyle = "#c4453a";
    g.beginPath();
    g.rect(outX - 10.5, outY - 10.5, 21, 21);
    g.fill();
  }
  g.restore();
  c.stage.tracking = prev;

  placePhysicalCutout(c, opts.inflowAsset, cx - 214, cy + 6, 180, { maxH: 172, at: 0.15 });
  if (opts.organAsset) {
    placePhysicalCutout(c, opts.organAsset, cx + 214, cy + 6, 180, { maxH: 172, at: 0.45, fromDx: 18 });
  }

  if (opts.tagInflow) {
    drawAnchoredObjectTag(c, opts.tagInflow, { x: cx - 214, y: cy + 70 }, { x: cx - 180, y: 492 }, {
      badge: opts.badgeInflow,
      accent: "#1f6356",
      at: 0.65,
      maxWidth: 306,
    });
  }
  if (opts.tagOrgan) {
    drawAnchoredObjectTag(c, opts.tagOrgan, { x: cx + 214, y: cy + 70 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeOrgan,
      accent: "#b5493e",
      at: 1.05,
      maxWidth: 306,
    });
  }

  return { pumpPt: { x: cx, y: cy }, clearancePt: { x: cx + 214, y: cy } };
}

/**
 * BESPOKE 9: MUCOSAL / EPITHELIAL BARRIER SHIELD & CIRCADIAN / CLINICAL DOSE DIAL (`freeform_canvas:clinical_barrier_shield`)
 * Layered brick-wall cellular barrier + sweeping protective shield arc deflecting external triggers.
 */
export function drawBespokeMucosalBarrierAndImmuneShield(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    shieldAsset: string;
    triggerAsset?: string;
    intact?: boolean;
    tagShield?: string;
    tagTrigger?: string;
    badgeShield?: string;
    badgeTrigger?: string;
  },
): { shieldPt: Point; triggerPt: Point } {
  const cx = opts.cx ?? 668;
  const cy = opts.cy ?? 304;
  const intact = opts.intact ?? true;
  const sweepU = smoothStep(c, 0.15, 1.35);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  g.save();
  g.translate(cx, cy);
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.fillStyle = intact ? "#f5efe0" : "#2c1b1d";
  g.fill();
  roundRectPath(g, -380, -158, 760, 316, 18);
  g.strokeStyle = intact ? "#8eb5a6" : "#c76257";
  g.lineWidth = 2.6;
  g.stroke();

  for (let i = -5; i <= 5; i++) {
    const gap = !intact && (i === 0 || i === 1) ? 20 * sweepU : 2;
    const bx = i * 62 + (i > 0 ? gap : -gap);
    roundRectPath(g, bx - 28, 54, 56, 62, 12);
    g.fillStyle = intact ? "#d9a982" : "#9c5e54";
    g.fill();
    g.strokeStyle = "#fff4e2";
    g.lineWidth = 1.6;
    g.stroke();
  }

  if (intact) {
    g.strokeStyle = "#2b7d6b";
    g.lineWidth = 6.8;
    g.lineCap = "round";
    g.beginPath();
    g.arc(0, 52, 158, Math.PI, Math.PI + Math.PI * sweepU);
    g.stroke();
  }
  g.restore();
  c.stage.tracking = prev;

  const leftX = opts.triggerAsset ? cx - 180 : cx;
  placePhysicalCutout(c, opts.shieldAsset, leftX, cy - 16, 188, { maxH: 178, at: 0.18 });
  if (opts.triggerAsset) {
    placePhysicalCutout(c, opts.triggerAsset, cx + 188, cy - 18, 180, { maxH: 172, at: 0.52, fromDy: -22 });
  }

  if (opts.tagShield) {
    drawAnchoredObjectTag(c, opts.tagShield, { x: leftX, y: cy + 60 }, { x: cx - 175, y: 492 }, {
      badge: opts.badgeShield,
      accent: intact ? "#1f6356" : "#b5493e",
      at: 0.65,
      maxWidth: 306,
    });
  }
  if (opts.tagTrigger && opts.triggerAsset) {
    drawAnchoredObjectTag(c, opts.tagTrigger, { x: cx + 188, y: cy + 60 }, { x: cx + 185, y: 492 }, {
      badge: opts.badgeTrigger,
      accent: "#b5493e",
      at: 1.05,
      maxWidth: 302,
    });
  }

  return { shieldPt: { x: leftX, y: cy - 16 }, triggerPt: { x: cx + 188, y: cy - 18 } };
}
