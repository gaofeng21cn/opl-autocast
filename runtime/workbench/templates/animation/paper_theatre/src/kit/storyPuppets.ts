import type { Point, ShotContext } from "./types";
import { clamp, mix } from "./motion";
import { contactShadow } from "./staging";
import { makeOverlayBox, placeOverlayBox, type OverlayBounds } from "./overlayLayout";

export type StoryPuppetArchetype =
  | "historical_doctor" | "pompous_authority" | "citizen_patient" | "cantonese_elder"
  | "organ_worker" | "midwife_nurse" | "merchant_trader" | "aristocrat_dandy"
  | "craftsman_artisan" | "office_worker" | "customs_clerk" | "traveler_explorer";
export type StoryPuppetMood = "neutral" | "happy" | "shocked" | "smug" | "annoyed" | "panicked";
export type StoryPuppetAction = "idle" | "talk" | "argue" | "point" | "hold_prop" | "panic_wave" | "bow" | "work_lever" | "recoil";
export type StoryPuppetProp =
  | "none" | "clipboard" | "flask" | "loupe" | "soap_basin" | "wrench" | "signboard" | "paintbrush"
  | "teacup" | "fan" | "bell" | "magnet_wand" | "ledger_book" | "coin_pouch" | "suitcase" | "spyglass"
  | "coffee_cup" | "briefcase" | "quill_pen" | "map_scroll" | "scroll_edict" | "money_bag"
  | "mirror_hand" | "gavel_small" | "letter_sealed" | "lantern";
export type StoryPuppetHatOverride = "none" | "crown" | "top_hat" | "tricorn" | "beret" | "turban" | "scholar_cap" | "hood" | "laurel" | "bowler" | "cap";
export type StoryPuppetFacialHair = "none" | "mustache" | "goatee" | "full_beard" | "mutton_chops";
export type StoryPuppetEyewear = "none" | "round_glasses" | "monocle" | "sunglasses";
export type StoryPuppetSpeechStyle = "speech" | "shout" | "thought" | "whisper";
export type StoryPuppetSpeechBubble = { text: string; at?: number; duration?: number; style?: StoryPuppetSpeechStyle; side?: "left" | "right" | "top" };
export type StoryPuppetBeatSpec = {
  at: number; mood?: StoryPuppetMood; action?: StoryPuppetAction; prop?: StoryPuppetProp; facing?: "left" | "right";
  moveToX?: number; moveDuration?: number; speaking?: boolean; speechBubble?: Omit<StoryPuppetSpeechBubble, "at">;
};
export type StoryPuppetActorSpec = {
  id: string; archetype: StoryPuppetArchetype; variant?: "a" | "b"; x: number; y: number; walkFromX?: number;
  walkDuration?: number; scale?: number; facing: "left" | "right"; mood: StoryPuppetMood; action: StoryPuppetAction;
  prop?: StoryPuppetProp; lookAt?: Point; pointAt?: Point; speaking?: boolean; label?: string; accentColor?: string;
  enterAt?: number; coatColor?: string; hatOverride?: StoryPuppetHatOverride; facialHair?: StoryPuppetFacialHair;
  eyewear?: StoryPuppetEyewear; cape?: boolean; speechBubble?: StoryPuppetSpeechBubble; beats?: readonly StoryPuppetBeatSpec[];
};
export type StoryPuppetVignetteOpts = {
  cx?: number; cy?: number; floorY?: number;
  layout?: "confrontation" | "discovery" | "assembly_chaos" | "teahouse_chat" | "solo_mime";
  stageBounds?: OverlayBounds; actors: readonly StoryPuppetActorSpec[];
};
export type SolvedStoryPuppetBeatState = {
  mood: StoryPuppetMood; action: StoryPuppetAction; prop: StoryPuppetProp; facing: "left" | "right";
  speaking: boolean; curX: number; isMoving: boolean;
  activeSpeechBubble: (StoryPuppetSpeechBubble & { at: number; duration: number }) | null;
};
export type SolvedStoryPuppetPose = {
  visible: boolean; curX: number; footY: number; lowerBodyY: number; lowerBodyRot: number; torsoRot: number;
  torsoBobY: number; headRot: number; armNearUpper: number; armNearFore: number; armFarUpper: number;
  armFarFore: number; mouthOpen01: number; legNearRot: number; legFarRot: number; blinkClosed01: number;
  isWalking: boolean; walkProgress: number; resolvedMood: StoryPuppetMood; resolvedAction: StoryPuppetAction;
  resolvedProp: StoryPuppetProp; resolvedFacing: "left" | "right";
};

type ArchetypePalette = { coat: string; coatTrim: string; trousers: string; skin: string; hair: string; hatColor: string; badgeColor: string; cardBorder: string };
const pal = (coat: string, coatTrim: string, trousers: string, skin: string, hair: string, hatColor: string, badgeColor: string, cardBorder: string): ArchetypePalette =>
  ({ coat, coatTrim, trousers, skin, hair, hatColor, badgeColor, cardBorder });

const ARCHETYPE_PALETTES: Record<StoryPuppetArchetype, ArchetypePalette> = {
  historical_doctor: pal("#ece6d8", "#2b4d5c", "#263642", "#f2c69c", "#4a3324", "#24343f", "#c8974b", "#d2c4a8"),
  pompous_authority: pal("#5c272c", "#d9b066", "#2d1e21", "#ecc09d", "#e8e3d9", "#1f191b", "#e2b869", "#f8efda"),
  citizen_patient: pal("#5a7d78", "#e8dec8", "#35494b", "#f4caa3", "#3c2b21", "#b88f64", "#c76c52", "#f8efda"),
  cantonese_elder: pal("#7a5338", "#dfd0b2", "#3a2e28", "#e9be95", "#d9d4cc", "#5b412e", "#b4833e", "#f8efda"),
  organ_worker: pal("#cf694c", "#f5e3be", "#314c61", "#f7d4ae", "#4a3225", "#e4b342", "#2f6b5f", "#fff5df"),
  midwife_nurse: pal("#dce3e2", "#3d7a72", "#2f5756", "#f3c79f", "#4e3425", "#f3eee3", "#3d7a72", "#f8efda"),
  merchant_trader: pal("#263c59", "#d9b066", "#1f2b38", "#f1c59d", "#473123", "#1e2a3a", "#c8974b", "#f7eedb"),
  aristocrat_dandy: pal("#6e2a3c", "#f3e5c7", "#2d1f26", "#f5cfb0", "#e9e3d5", "#3f1c29", "#d9b066", "#fbf3e2"),
  craftsman_artisan: pal("#966039", "#e8dac0", "#3d332c", "#edc096", "#463022", "#5c4738", "#c87b3b", "#f8efdc"),
  office_worker: pal("#4e6d84", "#edf2f5", "#2f3d48", "#f4caa4", "#322620", "#2d3b47", "#d26249", "#f7f3ea"),
  customs_clerk: pal("#2f5348", "#d8b46a", "#213630", "#eec198", "#3d2c22", "#233f36", "#d8b46a", "#f6eedb"),
  traveler_explorer: pal("#9f8459", "#c85b42", "#473c30", "#f1c49a", "#442f22", "#755a3b", "#2b6b68", "#f9f1e0"),
};

const smoothCos01 = (u: number) => 0.5 - 0.5 * Math.cos(clamp(u, 0, 1) * Math.PI);
function stableHash(str = ""): number {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) h = Math.imul(h ^ str.charCodeAt(i), 16777619);
  return Math.abs(h >>> 0);
}
function rr(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number, fill?: string, stroke?: string, lw = 1.6): void {
  const rad = Math.min(r, w * 0.5, h * 0.5);
  g.beginPath(); g.moveTo(x + rad, y); g.arcTo(x + w, y, x + w, y + h, rad); g.arcTo(x + w, y + h, x, y + h, rad); g.arcTo(x, y + h, x, y, rad); g.arcTo(x, y, x + w, y, rad); g.closePath();
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw; g.stroke(); }
}
function poly(g: CanvasRenderingContext2D, pts: readonly [number, number][], fill?: string, stroke?: string, lw = 1.6): void {
  g.beginPath(); pts.forEach(([x, y], i) => (i === 0 ? g.moveTo(x, y) : g.lineTo(x, y))); g.closePath();
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw; g.stroke(); }
}
function ell(g: CanvasRenderingContext2D, x: number, y: number, rx: number, ry: number, fill?: string, stroke?: string, lw = 1.6, rot = 0): void {
  g.beginPath(); g.ellipse(x, y, rx, ry, rot, 0, Math.PI * 2);
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw; g.stroke(); }
}
function circ(g: CanvasRenderingContext2D, x: number, y: number, r: number, fill?: string, stroke?: string, lw = 1.6, a0 = 0, a1 = Math.PI * 2, close = false): void {
  g.beginPath(); g.arc(x, y, r, a0, a1); if (close) g.closePath();
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw; g.stroke(); }
}
function brassPin(g: CanvasRenderingContext2D, x: number, y: number, r = 3.1): void {
  circ(g, x + 0.5, y + 0.7, r + 0.6, "#5c3e18");
  circ(g, x, y, r, "#e2bc6b");
  circ(g, x - r * 0.3, y - r * 0.3, r * 0.35, "#fff1cc");
}

/** Pure deterministic multi-beat state resolver for a story puppet actor. */
export function resolveStoryPuppetBeatState(t: number, spec: StoryPuppetActorSpec): SolvedStoryPuppetBeatState {
  const enterAt = spec.enterAt ?? 0, rawDt = Math.max(0, t - enterAt), walkDur = Math.max(0.35, spec.walkDuration ?? 0.95);
  const hasWalk = spec.walkFromX !== undefined && Math.abs(spec.walkFromX - spec.x) > 6;
  let curX = hasWalk ? mix(spec.walkFromX!, spec.x, smoothCos01(rawDt / walkDur)) : spec.x;
  let isMoving = hasWalk && rawDt < walkDur;
  let mood = spec.mood, action = spec.action, prop: StoryPuppetProp = spec.prop ?? "none", facing = spec.facing, speaking = Boolean(spec.speaking);
  let activeSpeechBubble: (StoryPuppetSpeechBubble & { at: number; duration: number }) | null = null;
  if (spec.beats?.length) {
    for (const b of [...spec.beats].sort((a, z) => a.at - z.at)) {
      if (b.at > t) break;
      if (b.mood !== undefined) mood = b.mood;
      if (b.action !== undefined) action = b.action;
      if (b.prop !== undefined) prop = b.prop;
      if (b.facing !== undefined) facing = b.facing;
      if (b.speaking !== undefined) speaking = b.speaking;
      if (b.moveToX !== undefined) {
        const dur = Math.max(0.25, b.moveDuration ?? 0.65), dtB = Math.max(0, t - b.at);
        curX = mix(curX, b.moveToX, smoothCos01(dtB / dur));
        if (dtB < dur && Math.abs(b.moveToX - curX) > 2) isMoving = true;
      }
      if (b.speechBubble?.text.trim()) {
        const bd = Math.max(0.6, b.speechBubble.duration ?? 2.6);
        if (t >= b.at && t <= b.at + bd) activeSpeechBubble = { ...b.speechBubble, at: b.at, duration: bd };
      }
    }
  }
  if (!activeSpeechBubble && spec.speechBubble?.text.trim()) {
    const ba = spec.speechBubble.at ?? enterAt + 0.25, bd = Math.max(0.6, spec.speechBubble.duration ?? 2.8);
    if (t >= ba && t <= ba + bd) activeSpeechBubble = { ...spec.speechBubble, at: ba, duration: bd };
  }
  return { mood, action, prop, facing, speaking, curX, isMoving, activeSpeechBubble };
}

/** Pure deterministic 12fps stop-motion pose solver for modular 2D papercut story NPC puppets. */
export function solveStoryPuppetPose(t: number, spec: StoryPuppetActorSpec, span = 6.0, cueSpeakingOverride?: boolean): SolvedStoryPuppetPose {
  const enterAt = spec.enterAt ?? 0;
  if (t < enterAt) {
    return {
      visible: false, curX: spec.walkFromX ?? spec.x, footY: spec.y, lowerBodyY: 0, lowerBodyRot: 0, torsoRot: 0,
      torsoBobY: 0, headRot: 0, armNearUpper: 0.15, armNearFore: -0.2, armFarUpper: -0.18, armFarFore: -0.15,
      mouthOpen01: 0, legNearRot: 0, legFarRot: 0, blinkClosed01: 0, isWalking: false, walkProgress: 0,
      resolvedMood: spec.mood, resolvedAction: spec.action, resolvedProp: spec.prop ?? "none", resolvedFacing: spec.facing,
    };
  }
  const rawDt = Math.max(0, t - enterAt), qT = Math.floor(rawDt * 12) / 12;
  const bs = resolveStoryPuppetBeatState(qT + enterAt, spec), sp = (stableHash(spec.id) % 628) / 100;
  const walkDur = Math.max(0.35, spec.walkDuration ?? 0.95);
  const hasWalk = spec.walkFromX !== undefined && Math.abs(spec.walkFromX - spec.x) > 6;
  const walkU = hasWalk ? smoothCos01(qT / walkDur) : 1;
  const ph = qT * 9.6 + sp, damp = hasWalk && qT < walkDur ? Math.sin(walkU * Math.PI) : 0.72;
  const lowerBodyY = bs.isMoving ? -Math.abs(Math.sin(ph)) * 10 * damp : 0;
  const lowerBodyRot = bs.isMoving ? Math.sin(ph) * 0.08 * damp : 0;
  const walkSwing = bs.isMoving ? Math.sin(ph) * 0.44 * damp : 0;
  const breath = Math.sin(qT * 2.1 + sp);
  let torsoRot = 0.015 * breath, torsoBobY = breath * 1.4 - (bs.isMoving ? Math.abs(lowerBodyY) * 0.42 : 0);
  let headRot = 0.025 * Math.sin(qT * 1.65 + sp + 0.8);
  let armNearUpper = 0.16 + walkSwing, armNearFore = -0.22, armFarUpper = -0.18 - walkSwing * 0.8, armFarFore = -0.16;

  switch (bs.action) {
    case "talk": armNearUpper = -0.45 + Math.sin(qT * 5.2 + sp) * 0.18; armNearFore = -0.58 + Math.cos(qT * 5.2 + sp) * 0.16; armFarUpper = 0.12 + Math.sin(qT * 3.1 + sp) * 0.1; torsoRot += Math.sin(qT * 2.6 + sp) * 0.03; break;
    case "argue": torsoRot += 0.09 + Math.sin(qT * 7.4 + sp) * 0.045; headRot += -0.05 + Math.sin(qT * 8.2 + sp) * 0.06; armNearUpper = -1.08 + Math.sin(qT * 9 + sp) * 0.24; armNearFore = -0.28 + Math.cos(qT * 9 + sp) * 0.2; armFarUpper = -0.65 + Math.cos(qT * 6.5 + sp) * 0.18; break;
    case "point": torsoRot += 0.06; armNearUpper = -1.18 + Math.sin(qT * 2.5 + sp) * 0.05; armNearFore = -0.1; armFarUpper = -0.25; break;
    case "hold_prop": armNearUpper = -0.68 + Math.sin(qT * 2.2 + sp) * 0.06; armNearFore = -0.78 + Math.cos(qT * 2.2 + sp) * 0.05; armFarUpper = -0.22; break;
    case "panic_wave": torsoRot += Math.sin(qT * 10.5 + sp) * 0.07; torsoBobY -= Math.abs(Math.sin(qT * 8 + sp)) * 6.5; armNearUpper = -2.25 + Math.sin(qT * 14 + sp) * 0.42; armNearFore = -0.3 + Math.cos(qT * 14 + sp) * 0.25; armFarUpper = -2.1 + Math.cos(qT * 13 + sp) * 0.42; armFarFore = -0.32; break;
    case "bow": { const bu = Math.sin(clamp(qT / Math.max(1.2, span * 0.65), 0, 1) * Math.PI); torsoRot += bu * 0.36; headRot += bu * 0.16; armNearUpper = -0.1 + bu * 0.35; armNearFore = -0.4; break; }
    case "work_lever": { const pm = Math.sin(qT * 6.2 + sp); torsoRot += 0.12 + pm * 0.08; armNearUpper = -0.95 + pm * 0.42; armNearFore = -0.45 - pm * 0.24; armFarUpper = -0.75 - pm * 0.32; armFarFore = -0.4; break; }
    case "recoil": { const ru = smoothCos01(qT / 0.28); torsoRot += -0.22 * ru + Math.sin(qT * 12) * 0.025 * (1 - ru * 0.5); headRot += -0.14 * ru; armNearUpper = -1.42 * ru; armNearFore = -0.85 * ru; armFarUpper = -1.1 * ru; torsoBobY -= 5 * Math.sin(ru * Math.PI); break; }
  }
  const fSign = bs.facing === "right" ? 1 : -1, sc = spec.scale ?? 1;
  if (spec.lookAt) headRot += clamp(Math.atan2(spec.lookAt.y - (spec.y - 122 * sc), Math.max(60, Math.abs((spec.lookAt.x - bs.curX) * fSign))) * 0.42, -0.28, 0.28);
  if (spec.pointAt && (bs.action === "point" || bs.action === "hold_prop")) armNearUpper = clamp(Math.atan2(spec.pointAt.y - (spec.y - 96 * sc), Math.max(40, Math.abs((spec.pointAt.x - bs.curX) * fSign))) - 1.35, -2.25, -0.25);
  const rawSpeak = bs.speaking || bs.action === "talk" || bs.action === "argue" || Boolean(bs.activeSpeechBubble);
  const speakActive = cueSpeakingOverride === false && !bs.activeSpeechBubble ? false : rawSpeak;
  const mouthOpen01 = speakActive ? 0.2 + 0.8 * Math.abs(Math.sin(qT * 8.6 + sp)) : (bs.mood === "shocked" || bs.mood === "panicked" ? 0.85 : 0);
  const bp = 3.6 + (stableHash(spec.id) % 13) * 0.1;
  const blinkClosed01 = bs.mood === "shocked" || bs.mood === "panicked" ? 0 : (((qT + sp * 0.7) % bp) >= bp - 0.16 ? 1 : 0);
  return {
    visible: true, curX: bs.curX, footY: spec.y, lowerBodyY, lowerBodyRot, torsoRot, torsoBobY, headRot,
    armNearUpper, armNearFore, armFarUpper, armFarFore, mouthOpen01,
    legNearRot: bs.isMoving ? walkSwing * 0.78 : 0, legFarRot: bs.isMoving ? -walkSwing * 0.78 : 0,
    blinkClosed01, isWalking: bs.isMoving, walkProgress: walkU,
    resolvedMood: bs.mood, resolvedAction: bs.action, resolvedProp: bs.prop, resolvedFacing: bs.facing,
  };
}

function drawHeldProp(g: CanvasRenderingContext2D, prop: StoryPuppetProp, accent: string): void {
  if (prop === "none") return;
  g.save(); g.translate(0, 26); g.shadowColor = "rgba(20,14,10,0.22)"; g.shadowBlur = 4; g.shadowOffsetY = 2;
  const ln = (x1: number, y1: number, x2: number, y2: number, col: string, lw = 2) => { g.strokeStyle = col; g.lineWidth = lw; g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke(); };
  switch (prop) {
    case "clipboard": rr(g, -11, -18, 22, 28, 3, "#b07f4c", "#f8eed7"); g.fillStyle = "#faf3e3"; g.fillRect(-8, -12, 16, 19); g.fillStyle = "#6e5a49"; g.fillRect(-5, -8, 10, 2); g.fillRect(-5, -3, 10, 2); g.fillRect(-5, 2, 7, 2); break;
    case "flask":
      g.fillStyle = "#f8f4e8"; g.beginPath(); g.moveTo(-4, -18); g.lineTo(4, -18); g.lineTo(4, -6); g.lineTo(13, 10); g.arcTo(13, 14, 0, 14, 5); g.lineTo(-9, 14); g.arcTo(-13, 14, -13, 10, 5); g.lineTo(-4, -6); g.closePath(); g.fill();
      poly(g, [[-7, 2], [7, 2], [11, 11], [-11, 11]], accent, "#617c85", 1.4); break;
    case "loupe": ln(0, -2, 0, 16, "#8c6131", 4); circ(g, 0, -14, 12, "rgba(182,224,232,0.72)", "#d9b066", 3.2); break;
    case "soap_basin": rr(g, -20, -4, 40, 14, 6, "#d8e5e5", "#4b7b7c", 2); ell(g, 0, -2, 16, 4.5, "#89c2c9"); circ(g, -6, -6, 3.8, "#fff"); circ(g, 4, -7, 4.2, "#fff"); circ(g, 10, -4, 2.8, "#fff"); break;
    case "wrench": g.lineCap = "round"; ln(0, 16, 0, -14, "#8e99a0", 6); g.beginPath(); g.arc(0, -17, 9, Math.PI * 0.25, Math.PI * 1.75); g.lineTo(0, -17); g.closePath(); g.fillStyle = "#b8c2c7"; g.fill(); g.strokeStyle = "#f7f3e8"; g.lineWidth = 1.4; g.stroke(); break;
    case "signboard": g.fillStyle = "#6c4829"; g.fillRect(-2, -16, 4, 34); rr(g, -18, -28, 36, 18, 4, "#d9503b", "#fff1d6", 2); g.fillStyle = "#fff5df"; g.fillRect(-10, -21, 20, 4); break;
    case "paintbrush": g.fillStyle = "#9c6b3b"; g.fillRect(-2.5, -6, 5, 22); g.fillStyle = "#c9b394"; g.fillRect(-4, -10, 8, 5); poly(g, [[-6, -10], [6, -10], [4, -22], [-4, -22]], accent); break;
    case "teacup": rr(g, -10, -6, 20, 14, 5, "#f7efe0", "#7a5b3e"); ell(g, 0, -4, 7.5, 2.5, "#8a5a32"); break;
    case "fan": g.beginPath(); g.moveTo(0, 8); g.arc(0, 8, 22, -Math.PI * 0.85, -Math.PI * 0.15); g.closePath(); g.fillStyle = "#f1e3c4"; g.fill(); g.strokeStyle = "#8b5d33"; g.lineWidth = 1.5; g.stroke(); break;
    case "bell": g.beginPath(); g.arc(0, -4, 10, Math.PI, 0); g.lineTo(13, 10); g.lineTo(-13, 10); g.closePath(); g.fillStyle = "#d6ab56"; g.fill(); g.strokeStyle = "#fff3d0"; g.lineWidth = 1.5; g.stroke(); circ(g, 0, 12, 3.2, "#704d23"); break;
    case "magnet_wand": g.fillStyle = "#3f3834"; g.fillRect(-3, -6, 6, 22); circ(g, 0, -14, 9, undefined, "#c94336", 5, Math.PI, 0); g.fillStyle = "#dfe5e8"; g.fillRect(-11.5, -14, 5, 5); g.fillRect(6.5, -14, 5, 5); break;
    case "ledger_book": rr(g, -13, -17, 26, 30, 3, "#5c2c26", "#f2dfb8", 1.8); g.fillStyle = "#d9b066"; g.fillRect(-13, -17, 5, 30); g.fillStyle = "#faf3e3"; g.fillRect(-4, -10, 12, 3); g.fillRect(-4, -4, 10, 2); g.fillRect(-4, 2, 11, 2); break;
    case "coin_pouch":
    case "money_bag": {
      const w1 = prop === "money_bag" ? 19 : 15, w2 = prop === "money_bag" ? 13 : 11, yB = prop === "money_bag" ? 20 : 17;
      g.beginPath(); g.moveTo(-6, -12); g.lineTo(-11, -19); g.lineTo(11, -19); g.lineTo(6, -12); g.quadraticCurveTo(w1, 1, w2, 13); g.quadraticCurveTo(0, yB, -w2, 13); g.quadraticCurveTo(-w1, 1, -6, -12); g.closePath();
      g.fillStyle = prop === "money_bag" ? "#c99b49" : "#b88a44"; g.fill(); g.strokeStyle = "#f7ead0"; g.lineWidth = 1.6; g.stroke();
      g.fillStyle = prop === "money_bag" ? "#7a3b2a" : "#e6c46e"; g.fillRect(-7, -14, 14, 3.5);
      if (prop === "money_bag") circ(g, 0, 3, 5.5, undefined, "#5c3b16", 1.8);
      break;
    }
    case "suitcase":
    case "briefcase": {
      const isB = prop === "briefcase";
      rr(g, -16, isB ? -6 : -8, 32, isB ? 21 : 24, isB ? 3 : 4, isB ? "#383e45" : "#7a4d2f", isB ? "#eef0f2" : "#f5e6c8", 1.7);
      circ(g, 0, isB ? -6 : -8, 6, undefined, isB ? "#8a949e" : "#d9b066", 2.5, Math.PI, 0);
      g.fillStyle = "#d9b066"; if (isB) g.fillRect(-3, 2, 6, 4); else { g.fillRect(-11, -8, 3, 24); g.fillRect(8, -8, 3, 24); }
      break;
    }
    case "spyglass": g.save(); g.rotate(-0.45); rr(g, -4, -22, 8, 18, 2, "#c99a45"); rr(g, -5.5, -6, 11, 16, 2, "#784c28"); rr(g, -6.5, 8, 13, 8, 2, "#e0bc6f"); g.restore(); break;
    case "coffee_cup": rr(g, -9, -10, 18, 21, 4, "#f6efe0", "#7a5b3e"); g.fillStyle = "#b87a4b"; g.fillRect(-9, -2, 18, 7); g.fillStyle = "#3f2e24"; g.fillRect(-11, -13, 22, 4); break;
    case "quill_pen": g.save(); g.rotate(0.28); g.beginPath(); g.moveTo(0, 16); g.quadraticCurveTo(10, -4, 4, -26); g.quadraticCurveTo(-8, -10, -2, 8); g.closePath(); g.fillStyle = "#faf3e3"; g.fill(); g.strokeStyle = "#8a7961"; g.lineWidth = 1.4; g.stroke(); ln(0, 18, 2, -22, "#5c3e18", 2); g.restore(); break;
    case "map_scroll": rr(g, -14, -14, 28, 22, 4, "#f2e1bc", "#9c7444", 1.8); g.fillStyle = "#7a5230"; g.fillRect(-16, -15, 5, 24); g.fillRect(11, -15, 5, 24); g.strokeStyle = "#b54b3a"; g.lineWidth = 1.8; g.beginPath(); g.moveTo(-7, -3); g.quadraticCurveTo(0, -9, 7, 1); g.stroke(); break;
    case "scroll_edict": rr(g, -13, -18, 26, 30, 3, "#f4e4bd", "#b0843c", 1.8); g.fillStyle = "#8a5228"; g.fillRect(-15, -20, 30, 5); g.fillRect(-15, 9, 30, 5); circ(g, 0, 0, 5, "#b23328"); break;
    case "mirror_hand": g.fillStyle = "#8c6131"; g.fillRect(-2.5, 0, 5, 18); ell(g, 0, -12, 10, 14, "#c4dce3", "#d9b066", 3.2); poly(g, [[-5, -18], [3, -18], [-3, -6]], "rgba(255,255,255,0.65)"); break;
    case "gavel_small": g.fillStyle = "#754325"; g.fillRect(-2.5, -12, 5, 28); rr(g, -13, -19, 26, 11, 3, "#4d2718", "#d9b066"); break;
    case "letter_sealed": rr(g, -16, -11, 32, 22, 3, "#faf0da", "#8d7456"); g.strokeStyle = "#b59a74"; g.lineWidth = 1.3; g.beginPath(); g.moveTo(-15, -10); g.lineTo(0, 1); g.lineTo(15, -10); g.stroke(); circ(g, 0, 1, 4.6, "#b03227"); break;
    case "lantern": circ(g, 0, -14, 7, undefined, "#2b2520", 2, Math.PI, 0); rr(g, -9, -11, 18, 22, 4, "#f2c15a", "#3a2e25", 2.4); circ(g, 0, 0, 5.5, "#fff5d2"); g.fillStyle = "#3a2e25"; g.fillRect(-11, -13, 22, 4); g.fillRect(-11, 10, 22, 4); break;
  }
  g.restore();
}

function drawHatOverride(g: CanvasRenderingContext2D, hat: StoryPuppetHatOverride, p: ArchetypePalette): boolean {
  if (hat === "none") return true;
  circ(g, -3, -10, 22, p.hair, undefined, 0, Math.PI * 0.85, Math.PI * 2.08);
  if (hat === "crown") { poly(g, [[-18, -16], [-20, -34], [-8, -24], [0, -38], [8, -24], [20, -34], [18, -16]], "#e0b34c", "#8a5a18"); circ(g, 0, -21, 3.2, "#b93327"); }
  else if (hat === "top_hat") { g.fillStyle = "#1f191b"; g.fillRect(-29, -21, 58, 6); rr(g, -18, -54, 36, 35, 3, "#1f191b"); g.fillStyle = "#d9b066"; g.fillRect(-18, -27, 36, 4.5); }
  else if (hat === "tricorn") { g.beginPath(); g.moveTo(-30, -17); g.lineTo(0, -38); g.lineTo(30, -17); g.quadraticCurveTo(0, -12, -30, -17); g.closePath(); g.fillStyle = "#262328"; g.fill(); g.strokeStyle = "#d9b066"; g.lineWidth = 1.6; g.stroke(); }
  else if (hat === "beret") { ell(g, -3, -24, 24, 11, "#7a2c30", undefined, 0, -0.18); g.fillStyle = "#4d1a1d"; g.fillRect(-2, -36, 4, 6); }
  else if (hat === "turban") { ell(g, 0, -22, 24, 14, "#f2e5c9", "#b59663", 1.5); circ(g, 8, -22, 4.5, "#c0392b"); }
  else if (hat === "scholar_cap") { g.fillStyle = "#25303d"; g.fillRect(-16, -24, 32, 9); poly(g, [[-30, -26], [0, -35], [30, -26], [0, -18]], "#25303d"); g.strokeStyle = "#d9b066"; g.lineWidth = 2; g.beginPath(); g.moveTo(22, -25); g.lineTo(24, -8); g.stroke(); }
  else if (hat === "hood") { g.beginPath(); g.arc(0, -3, 23, Math.PI * 0.68, Math.PI * 1.98); g.lineTo(14, -15); g.quadraticCurveTo(-5, -24, -22, -2); g.closePath(); g.fillStyle = "#2d323b"; g.fill(); g.strokeStyle = "#6c7682"; g.lineWidth = 1.6; g.stroke(); }
  else if (hat === "laurel") circ(g, 0, -8, 22, undefined, "#4d8252", 4, Math.PI * 1.15, Math.PI * 1.85);
  else if (hat === "bowler") { g.fillStyle = "#2e2724"; g.fillRect(-26, -20, 52, 5.5); circ(g, 0, -20, 17, "#2e2724", undefined, 0, Math.PI, 0, true); }
  else if (hat === "cap") { rr(g, -22, -27, 44, 12, 5, "#3f586e"); g.fillRect(6, -19, 20, 4.5); }
  return true;
}

function drawPuppetHeadAccessories(g: CanvasRenderingContext2D, spec: StoryPuppetActorSpec, p: ArchetypePalette): void {
  const b = spec.variant === "b";
  switch (spec.archetype) {
    case "historical_doctor":
      circ(g, -4, -10, 22, p.hair, undefined, 0, Math.PI * 0.85, Math.PI * 2.1);
      if (!b) circ(g, 7, -2, 6, undefined, "#c3934d", 1.8);
      else { g.fillStyle = p.hatColor; g.fillRect(-26, -24, 52, 6); rr(g, -16, -42, 32, 20, 5, p.hatColor); }
      break;
    case "pompous_authority":
      g.fillStyle = p.hatColor; g.fillRect(-29, -22, 58, 6); rr(g, -18, -56, 36, 36, 3, p.hatColor);
      g.fillStyle = "#d9b066"; g.fillRect(-18, -28, 36, 5);
      circ(g, -4, 14, 12, p.hair, undefined, 0, 0, Math.PI); circ(g, 10, 14, 11, p.hair, undefined, 0, 0, Math.PI);
      break;
    case "cantonese_elder":
      circ(g, -2, -12, 21, p.hair, undefined, 0, Math.PI * 0.9, Math.PI * 2.08);
      if (b) circ(g, -20, -10, 8, p.hair);
      else { rr(g, -22, -26, 44, 10, 5, p.hatColor); g.fillRect(10, -20, 16, 4); }
      break;
    case "organ_worker":
      circ(g, 0, -12, 23, p.hatColor, undefined, 0, Math.PI, 0, true);
      rr(g, -26, -15, 54, 7, 3, p.hatColor, "#fff5df"); g.fillStyle = b ? "#2f6b5f" : "#d9503b"; g.fillRect(-6, -29, 12, 12);
      break;
    case "midwife_nurse":
      circ(g, -2, -11, 21, p.hair, undefined, 0, Math.PI * 0.92, Math.PI * 2.05);
      poly(g, [[-20, -18], [20, -18], [14, -36], [-14, -36]], p.hatColor, "#3d7a72");
      break;
    case "merchant_trader":
      circ(g, -3, -11, 22, p.hair, undefined, 0, Math.PI * 0.86, Math.PI * 2.1);
      g.fillStyle = p.hatColor;
      if (!b) { g.fillRect(-27, -21, 54, 6); circ(g, 0, -21, 18, p.hatColor, undefined, 0, Math.PI, 0, true); g.fillStyle = "#d9b066"; g.fillRect(-18, -25, 36, 4); }
      else { rr(g, -22, -29, 44, 12, 4, p.hatColor); g.fillStyle = "#d9b066"; g.fillRect(-16, -21, 32, 3.5); g.fillStyle = "#161d24"; g.fillRect(6, -18, 19, 4.5); }
      break;
    case "aristocrat_dandy":
      circ(g, -6, -6, 23, p.hair, undefined, 0, Math.PI * 0.72, Math.PI * 2.08); circ(g, -18, 4, 8, p.hair); circ(g, -16, -6, 8, p.hair);
      if (b) { ell(g, 0, -22, 24, 9, p.hatColor, undefined, 0, -0.1); ell(g, -10, -34, 11, 16, "#f7ead0", undefined, 0, -0.35); }
      else { poly(g, [[-28, -18], [0, -34], [28, -18]], p.hatColor); g.fillStyle = "#d9b066"; g.fillRect(-20, -20, 40, 3.5); }
      break;
    case "craftsman_artisan":
      circ(g, -2, -10, 22, p.hair, undefined, 0, Math.PI * 0.88, Math.PI * 2.08); rr(g, -23, -27, 46, 11, 5, p.hatColor); g.fillRect(8, -20, 17, 4.5);
      if (!b) { circ(g, 6, -24, 5.5, "#d9b066"); circ(g, 6, -24, 3.2, "#b8dfe6"); }
      break;
    case "office_worker":
      if (b) { circ(g, -3, -7, 23.5, "#3a2922", undefined, 0, Math.PI * 0.72, Math.PI * 2.06); g.fillRect(-24, -4, 13, 24); }
      else { circ(g, -2, -11, 22.5, p.hair, undefined, 0, Math.PI * 0.86, Math.PI * 2.1); g.fillRect(10, -24, 10, 6); }
      circ(g, 7, -2, 6, undefined, "#2d3b47", 1.9);
      break;
    case "customs_clerk":
      circ(g, -2, -10, 21.5, p.hair, undefined, 0, Math.PI * 0.9, Math.PI * 2.08); rr(g, -22, -31, 44, 14, 4, p.hatColor);
      g.fillStyle = "#182421"; g.fillRect(2, -19, 24, 5); circ(g, 6, -25, 4.2, "#e2bc6b");
      break;
    case "traveler_explorer":
      if (b) { circ(g, -20, -4, 8.5, "#4d3428"); circ(g, -2, -10, 22.5, "#4d3428", undefined, 0, Math.PI * 0.82, Math.PI * 2.04); }
      else circ(g, -2, -10, 22, p.hair, undefined, 0, Math.PI * 0.88, Math.PI * 2.08);
      g.fillStyle = p.hatColor; g.fillRect(-30, -21, 60, 6); rr(g, -17, -37, 34, 18, 6, p.hatColor); g.fillStyle = "#c85b42"; g.fillRect(-17, -25, 34, 4.5);
      break;
    default:
      if (b) {
        circ(g, -20, -4, 9, "#4d3428"); circ(g, -1, -9, 23, "#4d3428", undefined, 0, Math.PI * 0.82, Math.PI * 2.02);
        g.beginPath(); g.arc(-2, -11, 22.5, Math.PI * 0.92, Math.PI * 1.94); g.lineTo(14, -18); g.quadraticCurveTo(-2, -25, -20, -14); g.closePath();
        g.fillStyle = "#b56962"; g.fill(); g.strokeStyle = "#f7ead3"; g.lineWidth = 1.4; g.stroke();
      } else circ(g, -2, -10, 22, p.hair, undefined, 0, Math.PI * 0.88, Math.PI * 2.08);
  }
}

function drawStoryPuppetFace(g: CanvasRenderingContext2D, mood: StoryPuppetMood, mouthOpen01: number, blinkClosed01 = 0): void {
  const ink = "#2e2017";
  if (mood === "happy") circ(g, 7, -2, 4.5, undefined, ink, 2.6, Math.PI * 1.1, Math.PI * 1.9);
  else if (blinkClosed01 > 0.5 && mood !== "shocked" && mood !== "panicked") circ(g, 7, -1, 4.0, undefined, ink, 2.4, Math.PI * 0.12, Math.PI * 0.88);
  else if (mood === "shocked" || mood === "panicked") { circ(g, 7, -2, 5.8, "#fffaf0", ink, 1.8); circ(g, 8.2, -2, 2.2, ink); }
  else circ(g, 7, -2, 3.0, ink);
  g.strokeStyle = ink; g.lineWidth = 2.8; g.lineCap = "round"; g.beginPath();
  if (mood === "annoyed") { g.moveTo(0, -13); g.lineTo(14, -7); }
  else if (mood === "smug") { g.moveTo(1, -11); g.quadraticCurveTo(8, -16, 15, -11); }
  else if (mood === "shocked" || mood === "panicked") { g.moveTo(1, -14); g.quadraticCurveTo(8, -21, 15, -13); }
  else { g.moveTo(2, -10); g.lineTo(13, -10); }
  g.stroke();
  if (mouthOpen01 > 0.15) ell(g, 8.5, 10.5, 5.0, 2.6 + mouthOpen01 * 3.6, "#7c3027");
  else {
    g.strokeStyle = "#8a4236"; g.lineWidth = 2.2; g.beginPath();
    if (mood === "happy" || mood === "smug") { g.moveTo(3, 10); g.quadraticCurveTo(9, 14, 15, 9); }
    else if (mood === "annoyed") { g.moveTo(3, 12); g.quadraticCurveTo(9, 8, 15, 12); }
    else { g.moveTo(3, 10); g.lineTo(13, 10); }
    g.stroke();
  }
  ell(g, -1, 5, 4.8, 2.8, "rgba(214,108,92,0.28)");
}

function drawPuppetSpeechBubble(
  c: ShotContext, headPt: Point, bubble: StoryPuppetSpeechBubble & { at: number; duration: number }, accent: string,
  opts?: { stageBounds?: OverlayBounds; peerHeadXs?: readonly number[]; actorId?: string; peerHeadBoxes?: ReadonlyArray<{ x1: number; y1: number; x2: number; y2: number }> },
): void {
  if (c.clean) return;
  const txt = bubble.text.trim().slice(0, 12), dt = c.t - bubble.at, rem = bubble.at + bubble.duration - c.t;
  if (!txt || dt < 0 || rem < 0) return;
  const popU = clamp(dt / 0.22, 0, 1), sc = popU < 1 ? 0.65 + 0.35 * (1 - Math.pow(1 - popU, 3)) : 1;
  const style = bubble.style ?? "speech", g = c.stage.g;
  const bounds: OverlayBounds = opts?.stageBounds ?? { minX: 112, minY: 98, maxX: 1168, maxY: 310 };
  const availW = Math.max(88, bounds.maxX - bounds.minX - 12);
  let fontSize = txt.length <= 5 ? 18 : txt.length <= 8 ? 16 : 14, textW = txt.length * fontSize * 1.05;
  const weight = style === "shout" ? 860 : 780;
  for (const sz of [fontSize, Math.min(fontSize, 16), Math.min(fontSize, 14), 12]) {
    fontSize = sz; g.save(); g.font = `${weight} ${sz}px "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif`;
    textW = typeof g.measureText === "function" ? g.measureText(txt).width : txt.length * sz; g.restore();
    if (textW + 34 <= Math.min(248, availW)) break;
  }
  const bw = clamp(Math.ceil(textW) + 34, 88, Math.min(248, availW)), bh = 44;
  const colW = style === "shout" ? bw * 1.12 : bw, colH = (style === "shout" ? bh * 1.44 : bh) + 12;
  const peerXs = (opts?.peerHeadXs ?? []).filter((px) => Math.abs(px - headPt.x) > 12);
  const meanPx = peerXs.length ? peerXs.reduce((a, b) => a + b, 0) / peerXs.length : headPt.x;
  const infSide: "left" | "right" | "top" = peerXs.length ? (meanPx > headPt.x + 28 ? "left" : meanPx < headPt.x - 28 ? "right" : "top") : "top";
  const side = bubble.side ?? infSide;
  const sx = (s: "left" | "right" | "top") => s === "top" ? headPt.x : headPt.x + (s === "right" ? 1 : -1) * (colW * 0.48 + 18);
  const cands = [
    { x: sx(side), y: headPt.y - (side === "top" ? 68 : 58) }, { x: sx(infSide), y: headPt.y - (infSide === "top" ? 68 : 58) },
    { x: headPt.x, y: headPt.y - 68 }, { x: sx(side === "right" ? "left" : "right"), y: headPt.y - 58 },
    { x: headPt.x, y: headPt.y - 118 }, { x: headPt.x - colW * 0.55 - 22, y: headPt.y - 114 }, { x: headPt.x + colW * 0.55 + 22, y: headPt.y - 114 },
  ];
  for (const ry of [Math.max(bounds.minY + colH * 0.5 + 2, headPt.y - 58), Math.max(bounds.minY + colH * 0.5 + 2, headPt.y - 116), bounds.minY + colH * 0.5 + 2]) {
    for (const f of [0.18, 0.35, 0.5, 0.65, 0.82]) cands.push({ x: mix(bounds.minX + colW * 0.5, bounds.maxX - colW * 0.5, f), y: ry });
  }
  const placed = placeOverlayBox(c, {
    w: colW, h: colH, candidates: cands, bounds, kind: "bubble",
    avoidKinds: ["bubble", "metric", "stamp", "callout", "fx_badge", "panel_badge", "puppet"],
    extraObstacles: opts?.peerHeadBoxes, padX: 10, padY: 8, id: opts?.actorId ? `bubble:${opts.actorId}` : undefined, text: txt,
  });
  const bx = placed.cx, by = placed.cy, tailReach = clamp(headPt.y - (by + bh * 0.5), 11, 28);
  g.save(); g.globalAlpha = rem < 0.18 ? clamp(rem / 0.18, 0, 1) : 1; g.translate(bx, by); g.scale(sc, sc);
  g.shadowColor = "rgba(18,12,8,0.28)"; g.shadowBlur = 10; g.shadowOffsetY = 4;
  if (style === "shout") {
    g.beginPath();
    for (let i = 0; i < 24; i++) {
      const ang = (i / 24) * Math.PI * 2, px = Math.cos(ang) * (i % 2 === 0 ? bw * 0.56 : bw * 0.46), py = Math.sin(ang) * (i % 2 === 0 ? bh * 0.72 : bh * 0.52);
      if (i === 0) g.moveTo(px, py); else g.lineTo(px, py);
    }
    g.closePath(); g.fillStyle = "#fff3d6"; g.fill(); g.strokeStyle = "#b53126"; g.lineWidth = 2.8; g.stroke();
    const txS = clamp((headPt.x - bx) * 0.52, -bw * 0.34, bw * 0.34);
    poly(g, [[txS - 6, bh * 0.48], [clamp((headPt.x - bx) * 0.68, -bw * 0.42, bw * 0.42), bh * 0.48 + Math.max(12, tailReach * 0.65)], [txS + 7, bh * 0.48]], "#fff3d6", "#b53126", 2.8);
  } else if (style === "thought") {
    rr(g, -bw * 0.5, -bh * 0.5, bw, bh, 22, "#f9f5eb", "#486073", 2.2);
    const dd = headPt.x < bx ? -1 : 1;
    circ(g, dd * bw * 0.25, bh * 0.5 + 8, 5, "#f9f5eb", "#486073", 2);
    circ(g, dd * bw * 0.31, bh * 0.5 + 18, 3.2, "#f9f5eb", "#486073", 2);
  } else {
    const fill = style === "whisper" ? "#f4efe4" : "#fff8e8", st = style === "whisper" ? "#7a6f61" : accent, lw = style === "whisper" ? 1.8 : 2.4;
    if (style === "whisper") g.setLineDash([5, 4]);
    rr(g, -bw * 0.5, -bh * 0.5, bw, bh, 12, fill, st, lw);
    g.setLineDash([]);
    const tx = clamp((headPt.x - bx) * 0.52, -bw * 0.34, bw * 0.34);
    poly(g, [[tx - 8, bh * 0.5 - 2], [clamp((headPt.x - bx) * 0.68, -bw * 0.44, bw * 0.44), bh * 0.5 + tailReach], [tx + 9, bh * 0.5 - 2]], fill, st, lw);
  }
  g.shadowColor = "transparent";
  c.stage.text(txt, 0, 1, fontSize, style === "shout" ? "#91231b" : "#2a1f16", { weight });
  g.restore();
}

export function drawStoryPuppet(
  c: ShotContext, spec: StoryPuppetActorSpec,
  renderOpts?: { suppressBubble?: boolean; stageBounds?: OverlayBounds; peerHeadXs?: readonly number[] },
): { headPt: Point; handPt: Point; footPt: Point } {
  const span = Math.max(2.0, c.beat.end - c.beat.start), bs = resolveStoryPuppetBeatState(c.t, spec);
  const cues = c.score?.cues, cueActive = cues?.length ? cues.some((q) => c.globalTime >= q.start - 0.08 && c.globalTime <= q.end + 0.08) : undefined;
  const pose = solveStoryPuppetPose(c.t, spec, span, cueActive), sc = spec.scale ?? 1;
  const footPt: Point = { x: pose.curX, y: pose.footY }, headPt: Point = { x: pose.curX, y: pose.footY - 122 * sc };
  const signX = pose.resolvedFacing === "right" ? 1 : -1, handPt: Point = { x: pose.curX + signX * 36 * sc, y: pose.footY - 82 * sc };
  if (!pose.visible) return { headPt, handPt, footPt };
  const p = ARCHETYPE_PALETTES[spec.archetype];
  const isFemale = spec.archetype === "midwife_nurse" || (spec.variant === "b" && ["citizen_patient", "cantonese_elder", "aristocrat_dandy", "office_worker", "traveler_explorer"].includes(spec.archetype));
  const isFP = spec.archetype === "citizen_patient" && spec.variant === "b";
  const coatFill = spec.coatColor ?? (isFP ? "#9d6b66" : (spec.archetype === "aristocrat_dandy" && spec.variant === "b" ? "#38577a" : p.coat));
  const accent = spec.accentColor ?? p.badgeColor, g = c.stage.g, prevTrack = c.stage.tracking;
  c.stage.tracking = false;
  try {
    contactShadow(c.stage, pose.curX, pose.footY, 32 * sc, 7.5 * sc, 0.34);
    g.save(); g.translate(pose.curX, pose.footY); g.scale(signX * sc, sc);
    g.shadowColor = "rgba(22,14,10,0.26)"; g.shadowBlur = 7; g.shadowOffsetX = 2 * signX; g.shadowOffsetY = 4;
    // Lower body
    g.save(); g.translate(0, pose.lowerBodyY);
    if (isFemale) {
      for (const [lx, rot, w] of [[-9, pose.legFarRot * 0.55, 20], [9, pose.legNearRot * 0.55, 22]] as const) {
        g.save(); g.translate(lx, -46); g.rotate(rot); rr(g, lx < 0 ? -10 : -8, 36, w, 9, 4, "#261d18"); g.restore();
      }
      g.rotate(pose.lowerBodyRot);
      poly(g, [[-22, -48], [22, -48], [31, -8], [-31, -8]], isFP ? "#7d5451" : p.trousers, p.cardBorder, 2.2);
      poly(g, [[-10, -48], [13, -48], [17, -10], [-12, -10]], "rgba(247,239,224,0.72)");
    } else {
      for (const [lx, rot, sw, pin] of [[-9, pose.legFarRot, 20, false], [9, pose.legNearRot, 22, true]] as const) {
        g.save(); g.translate(lx, -46); g.rotate(rot);
        rr(g, -7.5, -2, 15, 44, 5, p.trousers, p.cardBorder, 2.2); rr(g, lx < 0 ? -9 : -7, 36, sw, 9, 4, "#261d18");
        if (pin) brassPin(g, 0, 2, 2.2);
        g.restore();
      }
    }
    g.restore();
    // Torso
    g.save(); g.translate(0, -44 + pose.torsoBobY); g.rotate(pose.torsoRot);
    if (spec.cape) {
      g.save(); const sw = Math.sin(c.t * 2.8 + stableHash(spec.id)) * 4; g.globalAlpha *= 0.92;
      poly(g, [[-18, -55], [14, -55], [-36 + sw, 18], [-42 + sw * 0.6, 6]], accent, p.cardBorder, 2); g.restore();
    }
    // Far arm
    g.save(); g.translate(10, -48); g.rotate(pose.armFarUpper); g.globalAlpha *= 0.88;
    rr(g, -6, -4, 12, 32, 5, coatFill, p.cardBorder, 1.8); g.translate(0, 26); g.rotate(pose.armFarFore);
    rr(g, -5, -3, 10, 26, 4, coatFill, p.cardBorder, 1.8); circ(g, 0, 24, 6.2, p.skin); g.restore();
    poly(g, [[-22, -56], [22, -56], [28, 6], [-28, 6]], coatFill, p.cardBorder, 2.6);
    if (isFP) poly(g, [[-23, -55], [23, -55], [10, -28], [-12, -28]], "#eedac0", "#b56962", 1.4);
    else if (spec.archetype === "historical_doctor") {
      poly(g, [[-11, -56], [11, -56], [2, -14], [-4, -14]], "#2b4d5c");
      circ(g, 0, -48, 13.5, undefined, "#1d3540", 3.2, 0.15, Math.PI - 0.15);
      g.strokeStyle = "#1d3540"; g.lineWidth = 2.2; g.beginPath(); g.moveTo(10, -39); g.lineTo(12, -26); g.stroke();
      circ(g, 12, -25, 4.6, "#e2bc6b", "#1d3540", 1.4);
    } else poly(g, [[-10, -56], [10, -56], [2, -16], [-4, -16]], p.coatTrim);
    brassPin(g, 0, -48, 2.8);
    // Head
    g.save(); g.translate(0, -76); g.rotate(pose.headRot);
    g.fillStyle = p.skin; g.fillRect(-6, 12, 12, 12); circ(g, 0, 0, 22, p.skin, p.cardBorder, 2.6);
    if (!(spec.hatOverride !== undefined && drawHatOverride(g, spec.hatOverride, p))) drawPuppetHeadAccessories(g, spec, p);
    if (spec.facialHair && spec.facialHair !== "none") {
      g.fillStyle = p.hair;
      if (spec.facialHair === "mustache") { ell(g, 4, 6.5, 6.5, 2.8, p.hair, undefined, 0, -0.18); ell(g, 13, 6.5, 6.5, 2.8, p.hair, undefined, 0, 0.18); }
      else if (spec.facialHair === "goatee") poly(g, [[4, 14], [13, 14], [9, 24]], p.hair);
      else if (spec.facialHair === "full_beard") circ(g, 6, 12, 13, p.hair, undefined, 0, 0, Math.PI, true);
      else ell(g, -6, 8, 6.5, 9, p.hair, undefined, 0, -0.2);
    }
    drawStoryPuppetFace(g, pose.resolvedMood, pose.mouthOpen01, pose.blinkClosed01);
    if (spec.eyewear === "round_glasses") { circ(g, 7, -2, 6.5, undefined, "#c99742", 2); g.strokeStyle = "#c99742"; g.beginPath(); g.moveTo(-4, -2); g.lineTo(0.5, -2); g.stroke(); }
    else if (spec.eyewear === "monocle") { circ(g, 7, -2, 6.6, undefined, "#e2bc6b", 2.2); g.lineWidth = 1.2; g.beginPath(); g.moveTo(13.5, -1); g.quadraticCurveTo(18, 9, 13, 19); g.stroke(); }
    else if (spec.eyewear === "sunglasses") { rr(g, 0, -7, 15, 9.5, 3, "#1d2228", "#d9b066", 1.5); g.beginPath(); g.moveTo(-6, -3); g.lineTo(0, -3); g.stroke(); }
    g.restore();
    // Near arm + prop
    g.save(); g.translate(-4, -46); g.rotate(pose.armNearUpper); rr(g, -6.5, -5, 13, 33, 5, coatFill, p.cardBorder, 2.2); brassPin(g, 0, 0, 3);
    g.translate(0, 26); g.rotate(pose.armNearFore); rr(g, -5.5, -4, 11, 28, 4.5, coatFill, p.cardBorder, 2.2); brassPin(g, 0, 0, 2.6);
    circ(g, 0, 25, 6.8, p.skin);
    if (pose.resolvedProp && pose.resolvedProp !== "none") {
      g.save(); if (pose.resolvedProp === "clipboard") { g.scale(1.25, 1.25); g.rotate(0.18); }
      drawHeldProp(g, pose.resolvedProp, accent); g.restore();
    }
    g.restore(); g.restore(); g.restore();

    if (bs.activeSpeechBubble && !c.clean && !renderOpts?.suppressBubble) {
      drawPuppetSpeechBubble(c, headPt, bs.activeSpeechBubble, accent, { stageBounds: renderOpts?.stageBounds, peerHeadXs: renderOpts?.peerHeadXs, actorId: spec.id });
    }
    if (spec.label && !c.clean && spec.label.trim().slice(0, 8)) {
      const lbl = spec.label.trim().slice(0, 8), bw = Math.max(72, lbl.length * 17 + 26), bh = 28;
      const lb: OverlayBounds = renderOpts?.stageBounds
        ? { minX: renderOpts.stageBounds.minX, minY: Math.min(renderOpts.stageBounds.maxY - bh, Math.max(renderOpts.stageBounds.minY, pose.footY + 2)), maxX: renderOpts.stageBounds.maxX, maxY: Math.max(renderOpts.stageBounds.maxY, Math.min(542, pose.footY + 42)) }
        : { minX: 86, minY: 460, maxX: 1194, maxY: 542 };
      const by0 = Math.min(520, pose.footY + 22);
      const pl = placeOverlayBox(c, { w: bw, h: bh, candidates: [{ x: pose.curX, y: by0 }, { x: pose.curX - bw * 0.55, y: by0 }, { x: pose.curX + bw * 0.55, y: by0 }, { x: pose.curX, y: by0 + bh + 6 }], bounds: lb, kind: "actor_label", avoidKinds: ["actor_label", "puppet"], padX: 6, padY: 4, id: `label:${spec.id}`, text: lbl });
      g.save(); g.shadowColor = "rgba(18,12,8,0.22)"; g.shadowBlur = 4; g.shadowOffsetY = 2; rr(g, pl.cx - bw * 0.5, pl.cy - bh * 0.5, bw, bh, 6, "#faf2e2", accent, 2); g.restore();
      c.stage.text(lbl, pl.cx, pl.cy + 1.5, 15, "#2c2219", { weight: 780 });
    }
  } finally { c.stage.tracking = prevTrack; }
  return { headPt, handPt, footPt };
}

/** Coordinate 1–3 modular papercut story puppets with two-pass collision-aware speech bubbles. */
export function actStoryPuppetVignette(
  c: ShotContext, opts: StoryPuppetVignetteOpts,
): { leftPt: Point; centerPt: Point; rightPt: Point; actorHeadPts: Record<string, Point> } {
  const cx = opts.cx ?? 640, floorY = Math.min(488, opts.floorY ?? 458), count = opts.actors.length;
  const actorHeadPts: Record<string, Point> = {};
  let leftPt: Point = { x: cx - 160, y: floorY - 120 }, rightPt: Point = { x: cx + 160, y: floorY - 120 }, centerPt: Point = { x: cx, y: floorY - 120 };
  const pending: Array<{ id: string; headPt: Point; bubble: StoryPuppetSpeechBubble & { at: number; duration: number }; accent: string }> = [];
  const headBoxes: Array<{ id: string; x: number; box: { x1: number; y1: number; x2: number; y2: number } }> = [];
  opts.actors.forEach((raw, idx) => {
    const defX = clamp(count === 1 ? cx : count === 2 ? cx + (idx === 0 ? -155 : 155) : count === 3 ? cx + (idx - 1) * 205 : cx + (idx - 1.5) * 190, cx - 340, cx + 340);
    const spec: StoryPuppetActorSpec = { ...raw, x: raw.x || defX, y: raw.y || floorY };
    const out = drawStoryPuppet(c, spec, { suppressBubble: true, stageBounds: opts.stageBounds });
    actorHeadPts[spec.id] = out.headPt;
    if (idx === 0) leftPt = out.headPt;
    if (idx === count - 1) rightPt = out.headPt;
    if (idx === Math.floor(count / 2)) centerPt = out.headPt;
    const bs = resolveStoryPuppetBeatState(c.t, spec), sc = spec.scale ?? 1;
    if (c.t >= (spec.enterAt ?? 0)) headBoxes.push({ id: spec.id, x: out.headPt.x, box: makeOverlayBox(out.headPt.x, out.headPt.y - 6 * sc, 64 * sc, 72 * sc) });
    if (bs.activeSpeechBubble && !c.clean) pending.push({ id: spec.id, headPt: out.headPt, bubble: bs.activeSpeechBubble, accent: spec.accentColor ?? ARCHETYPE_PALETTES[spec.archetype].badgeColor });
  });
  if (pending.length && !c.clean) {
    const prevTrack = c.stage.tracking; c.stage.tracking = false;
    try {
      const allXs = headBoxes.map((h) => h.x);
      for (const pb of pending) {
        const peers = headBoxes.filter((h) => h.id !== pb.id);
        drawPuppetSpeechBubble(c, pb.headPt, pb.bubble, pb.accent, { stageBounds: opts.stageBounds, peerHeadXs: peers.length ? peers.map((p) => p.x) : allXs, peerHeadBoxes: peers.map((p) => p.box), actorId: pb.id });
      }
    } finally { c.stage.tracking = prevTrack; }
  }
  return { leftPt, centerPt, rightPt, actorHeadPts };
}
