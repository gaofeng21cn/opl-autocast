import type { Point, ShotContext } from "./types";
import { clamp, mix } from "./motion";
import { contactShadow } from "./staging";
import {
  makeOverlayBox,
  placeOverlayBox,
  registerOverlayBox,
  type OverlayBounds,
} from "./overlayLayout";

export type StoryPuppetArchetype =
  | "historical_doctor"
  | "pompous_authority"
  | "citizen_patient"
  | "cantonese_elder"
  | "organ_worker"
  | "midwife_nurse"
  | "merchant_trader"
  | "aristocrat_dandy"
  | "craftsman_artisan"
  | "office_worker"
  | "customs_clerk"
  | "traveler_explorer";

export type StoryPuppetMood =
  | "neutral"
  | "happy"
  | "shocked"
  | "smug"
  | "annoyed"
  | "panicked";

export type StoryPuppetAction =
  | "idle"
  | "talk"
  | "argue"
  | "point"
  | "hold_prop"
  | "panic_wave"
  | "bow"
  | "work_lever"
  | "recoil";

export type StoryPuppetProp =
  | "none"
  | "clipboard"
  | "flask"
  | "loupe"
  | "soap_basin"
  | "wrench"
  | "signboard"
  | "paintbrush"
  | "teacup"
  | "fan"
  | "bell"
  | "magnet_wand"
  | "ledger_book"
  | "coin_pouch"
  | "suitcase"
  | "spyglass"
  | "coffee_cup"
  | "briefcase"
  | "quill_pen"
  | "map_scroll"
  | "scroll_edict"
  | "money_bag"
  | "mirror_hand"
  | "gavel_small"
  | "letter_sealed"
  | "lantern";

export type StoryPuppetHatOverride =
  | "none"
  | "crown"
  | "top_hat"
  | "tricorn"
  | "beret"
  | "turban"
  | "scholar_cap"
  | "hood"
  | "laurel"
  | "bowler"
  | "cap";

export type StoryPuppetFacialHair =
  | "none"
  | "mustache"
  | "goatee"
  | "full_beard"
  | "mutton_chops";

export type StoryPuppetEyewear =
  | "none"
  | "round_glasses"
  | "monocle"
  | "sunglasses";

export type StoryPuppetSpeechStyle = "speech" | "shout" | "thought" | "whisper";

export type StoryPuppetSpeechBubble = {
  text: string;
  at?: number;
  duration?: number;
  style?: StoryPuppetSpeechStyle;
  side?: "left" | "right" | "top";
};

export type StoryPuppetBeatSpec = {
  at: number;
  mood?: StoryPuppetMood;
  action?: StoryPuppetAction;
  prop?: StoryPuppetProp;
  facing?: "left" | "right";
  moveToX?: number;
  moveDuration?: number;
  speaking?: boolean;
  speechBubble?: Omit<StoryPuppetSpeechBubble, "at">;
};

export type StoryPuppetActorSpec = {
  id: string;
  archetype: StoryPuppetArchetype;
  variant?: "a" | "b";
  x: number;
  y: number;
  walkFromX?: number;
  walkDuration?: number;
  scale?: number;
  facing: "left" | "right";
  mood: StoryPuppetMood;
  action: StoryPuppetAction;
  prop?: StoryPuppetProp;
  lookAt?: Point;
  pointAt?: Point;
  speaking?: boolean;
  label?: string;
  accentColor?: string;
  enterAt?: number;
  coatColor?: string;
  hatOverride?: StoryPuppetHatOverride;
  facialHair?: StoryPuppetFacialHair;
  eyewear?: StoryPuppetEyewear;
  cape?: boolean;
  speechBubble?: StoryPuppetSpeechBubble;
  beats?: readonly StoryPuppetBeatSpec[];
};

export type StoryPuppetVignetteOpts = {
  cx?: number;
  cy?: number;
  floorY?: number;
  layout?: "confrontation" | "discovery" | "assembly_chaos" | "teahouse_chat" | "solo_mime";
  stageBounds?: OverlayBounds;
  actors: readonly StoryPuppetActorSpec[];
};

export type SolvedStoryPuppetBeatState = {
  mood: StoryPuppetMood;
  action: StoryPuppetAction;
  prop: StoryPuppetProp;
  facing: "left" | "right";
  speaking: boolean;
  curX: number;
  isMoving: boolean;
  activeSpeechBubble: (StoryPuppetSpeechBubble & { at: number; duration: number }) | null;
};

export type SolvedStoryPuppetPose = {
  visible: boolean;
  curX: number;
  footY: number;
  lowerBodyY: number;
  lowerBodyRot: number;
  torsoRot: number;
  torsoBobY: number;
  headRot: number;
  armNearUpper: number;
  armNearFore: number;
  armFarUpper: number;
  armFarFore: number;
  mouthOpen01: number;
  legNearRot: number;
  legFarRot: number;
  blinkClosed01: number;
  isWalking: boolean;
  walkProgress: number;
  resolvedMood: StoryPuppetMood;
  resolvedAction: StoryPuppetAction;
  resolvedProp: StoryPuppetProp;
  resolvedFacing: "left" | "right";
};

type ArchetypePalette = {
  coat: string;
  coatTrim: string;
  trousers: string;
  skin: string;
  hair: string;
  hatColor: string;
  badgeColor: string;
  cardBorder: string;
};

const ARCHETYPE_PALETTES: Record<StoryPuppetArchetype, ArchetypePalette> = {
  historical_doctor: {
    coat: "#ece6d8",
    coatTrim: "#2b4d5c",
    trousers: "#263642",
    skin: "#f2c69c",
    hair: "#4a3324",
    hatColor: "#24343f",
    badgeColor: "#c8974b",
    cardBorder: "#d2c4a8",
  },
  pompous_authority: {
    coat: "#5c272c",
    coatTrim: "#d9b066",
    trousers: "#2d1e21",
    skin: "#ecc09d",
    hair: "#e8e3d9",
    hatColor: "#1f191b",
    badgeColor: "#e2b869",
    cardBorder: "#f8efda",
  },
  citizen_patient: {
    coat: "#5a7d78",
    coatTrim: "#e8dec8",
    trousers: "#35494b",
    skin: "#f4caa3",
    hair: "#3c2b21",
    hatColor: "#b88f64",
    badgeColor: "#c76c52",
    cardBorder: "#f8efda",
  },
  cantonese_elder: {
    coat: "#7a5338",
    coatTrim: "#dfd0b2",
    trousers: "#3a2e28",
    skin: "#e9be95",
    hair: "#d9d4cc",
    hatColor: "#5b412e",
    badgeColor: "#b4833e",
    cardBorder: "#f8efda",
  },
  organ_worker: {
    coat: "#cf694c",
    coatTrim: "#f5e3be",
    trousers: "#314c61",
    skin: "#f7d4ae",
    hair: "#4a3225",
    hatColor: "#e4b342",
    badgeColor: "#2f6b5f",
    cardBorder: "#fff5df",
  },
  midwife_nurse: {
    coat: "#dce3e2",
    coatTrim: "#3d7a72",
    trousers: "#2f5756",
    skin: "#f3c79f",
    hair: "#4e3425",
    hatColor: "#f3eee3",
    badgeColor: "#3d7a72",
    cardBorder: "#f8efda",
  },
  merchant_trader: {
    coat: "#263c59",
    coatTrim: "#d9b066",
    trousers: "#1f2b38",
    skin: "#f1c59d",
    hair: "#473123",
    hatColor: "#1e2a3a",
    badgeColor: "#c8974b",
    cardBorder: "#f7eedb",
  },
  aristocrat_dandy: {
    coat: "#6e2a3c",
    coatTrim: "#f3e5c7",
    trousers: "#2d1f26",
    skin: "#f5cfb0",
    hair: "#e9e3d5",
    hatColor: "#3f1c29",
    badgeColor: "#d9b066",
    cardBorder: "#fbf3e2",
  },
  craftsman_artisan: {
    coat: "#966039",
    coatTrim: "#e8dac0",
    trousers: "#3d332c",
    skin: "#edc096",
    hair: "#463022",
    hatColor: "#5c4738",
    badgeColor: "#c87b3b",
    cardBorder: "#f8efdc",
  },
  office_worker: {
    coat: "#4e6d84",
    coatTrim: "#edf2f5",
    trousers: "#2f3d48",
    skin: "#f4caa4",
    hair: "#322620",
    hatColor: "#2d3b47",
    badgeColor: "#d26249",
    cardBorder: "#f7f3ea",
  },
  customs_clerk: {
    coat: "#2f5348",
    coatTrim: "#d8b46a",
    trousers: "#213630",
    skin: "#eec198",
    hair: "#3d2c22",
    hatColor: "#233f36",
    badgeColor: "#d8b46a",
    cardBorder: "#f6eedb",
  },
  traveler_explorer: {
    coat: "#9f8459",
    coatTrim: "#c85b42",
    trousers: "#473c30",
    skin: "#f1c49a",
    hair: "#442f22",
    hatColor: "#755a3b",
    badgeColor: "#2b6b68",
    cardBorder: "#f9f1e0",
  },
};

function smoothCos01(u: number): number {
  const c = clamp(u, 0, 1);
  return 0.5 - 0.5 * Math.cos(c * Math.PI);
}

function stableHash(str = ""): number {
  let h = 2166136261;
  const s = String(str ?? "");
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h >>> 0);
}

function roundedRect(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  const rr = Math.min(r, w * 0.5, h * 0.5);
  g.beginPath();
  g.moveTo(x + rr, y);
  g.arcTo(x + w, y, x + w, y + h, rr);
  g.arcTo(x + w, y + h, x, y + h, rr);
  g.arcTo(x, y + h, x, y, rr);
  g.arcTo(x, y, x + w, y, rr);
  g.closePath();
}

function brassPin(g: CanvasRenderingContext2D, x: number, y: number, r = 3.1): void {
  g.fillStyle = "#5c3e18";
  g.beginPath();
  g.arc(x + 0.5, y + 0.7, r + 0.6, 0, Math.PI * 2);
  g.fill();
  g.fillStyle = "#e2bc6b";
  g.beginPath();
  g.arc(x, y, r, 0, Math.PI * 2);
  g.fill();
  g.fillStyle = "#fff1cc";
  g.beginPath();
  g.arc(x - r * 0.3, y - r * 0.3, r * 0.35, 0, Math.PI * 2);
  g.fill();
}

/**
 * Pure deterministic multi-beat state resolver for a story puppet actor.
 * Evaluates cumulative beats in ascending `at` order with smooth cosine X interpolation
 * and returns the currently active comic speech bubble, if any.
 */
export function resolveStoryPuppetBeatState(
  t: number,
  spec: StoryPuppetActorSpec,
): SolvedStoryPuppetBeatState {
  const enterAt = spec.enterAt ?? 0;
  const rawDt = Math.max(0, t - enterAt);
  const walkDur = Math.max(0.35, spec.walkDuration ?? 0.95);
  const hasWalk = spec.walkFromX !== undefined && Math.abs(spec.walkFromX - spec.x) > 6;
  const walkU = hasWalk ? smoothCos01(rawDt / walkDur) : 1;
  let curX = hasWalk ? mix(spec.walkFromX!, spec.x, walkU) : spec.x;
  let isMoving = hasWalk && rawDt < walkDur;

  let mood: StoryPuppetMood = spec.mood;
  let action: StoryPuppetAction = spec.action;
  let prop: StoryPuppetProp = spec.prop ?? "none";
  let facing: "left" | "right" = spec.facing;
  let speaking = Boolean(spec.speaking);
  let activeSpeechBubble: (StoryPuppetSpeechBubble & { at: number; duration: number }) | null = null;

  if (spec.beats && spec.beats.length > 0) {
    const ordered = [...spec.beats].sort((a, b) => a.at - b.at);
    for (const beat of ordered) {
      if (beat.at > t) break;
      if (beat.mood !== undefined) mood = beat.mood;
      if (beat.action !== undefined) action = beat.action;
      if (beat.prop !== undefined) prop = beat.prop;
      if (beat.facing !== undefined) facing = beat.facing;
      if (beat.speaking !== undefined) speaking = beat.speaking;
      if (beat.moveToX !== undefined) {
        const dur = Math.max(0.25, beat.moveDuration ?? 0.65);
        const dtB = Math.max(0, t - beat.at);
        const uB = smoothCos01(dtB / dur);
        curX = mix(curX, beat.moveToX, uB);
        if (dtB < dur && Math.abs(beat.moveToX - curX) > 2) {
          isMoving = true;
        }
      }
      if (beat.speechBubble && beat.speechBubble.text.trim()) {
        const bDur = Math.max(0.6, beat.speechBubble.duration ?? 2.6);
        if (t >= beat.at && t <= beat.at + bDur) {
          activeSpeechBubble = { ...beat.speechBubble, at: beat.at, duration: bDur };
        }
      }
    }
  }

  if (!activeSpeechBubble && spec.speechBubble && spec.speechBubble.text.trim()) {
    const bAt = spec.speechBubble.at ?? enterAt + 0.25;
    const bDur = Math.max(0.6, spec.speechBubble.duration ?? 2.8);
    if (t >= bAt && t <= bAt + bDur) {
      activeSpeechBubble = { ...spec.speechBubble, at: bAt, duration: bDur };
    }
  }

  return {
    mood,
    action,
    prop,
    facing,
    speaking,
    curX,
    isMoving,
    activeSpeechBubble,
  };
}

/**
 * Pure deterministic pose solver for modular 2D papercut story NPC puppets.
 * Uses 12fps stop-motion quantization and spring-like easing so every frame is random-seek-safe.
 */
export function solveStoryPuppetPose(
  t: number,
  spec: StoryPuppetActorSpec,
  span = 6.0,
  cueSpeakingOverride?: boolean,
): SolvedStoryPuppetPose {
  const enterAt = spec.enterAt ?? 0;
  if (t < enterAt) {
    return {
      visible: false,
      curX: spec.walkFromX ?? spec.x,
      footY: spec.y,
      lowerBodyY: 0,
      lowerBodyRot: 0,
      torsoRot: 0,
      torsoBobY: 0,
      headRot: 0,
      armNearUpper: 0.15,
      armNearFore: -0.2,
      armFarUpper: -0.18,
      armFarFore: -0.15,
      mouthOpen01: 0,
      legNearRot: 0,
      legFarRot: 0,
      blinkClosed01: 0,
      isWalking: false,
      walkProgress: 0,
      resolvedMood: spec.mood,
      resolvedAction: spec.action,
      resolvedProp: spec.prop ?? "none",
      resolvedFacing: spec.facing,
    };
  }

  const rawDt = Math.max(0, t - enterAt);
  const qT = Math.floor(rawDt * 12) / 12;
  const beatState = resolveStoryPuppetBeatState(qT + enterAt, spec);
  const seedPhase = (stableHash(spec.id) % 628) / 100;
  const walkDur = Math.max(0.35, spec.walkDuration ?? 0.95);
  const hasWalk = spec.walkFromX !== undefined && Math.abs(spec.walkFromX - spec.x) > 6;
  const walkU = hasWalk ? smoothCos01(qT / walkDur) : 1;
  const isWalking = beatState.isMoving;
  const curX = beatState.curX;

  let lowerBodyY = 0;
  let lowerBodyRot = 0;
  let walkSwing = 0;
  if (isWalking) {
    const ph = qT * 9.6 + seedPhase;
    const damp = hasWalk && qT < walkDur ? Math.sin(walkU * Math.PI) : 0.72;
    lowerBodyY = -Math.abs(Math.sin(ph)) * 10 * damp;
    lowerBodyRot = Math.sin(ph) * 0.08 * damp;
    walkSwing = Math.sin(ph) * 0.44 * damp;
  }

  const breath = Math.sin(qT * 2.1 + seedPhase);
  let torsoRot = 0.015 * breath;
  let torsoBobY = breath * 1.4 - (isWalking ? Math.abs(lowerBodyY) * 0.42 : 0);
  let headRot = 0.025 * Math.sin(qT * 1.65 + seedPhase + 0.8);
  let armNearUpper = 0.16 + walkSwing;
  let armNearFore = -0.22;
  let armFarUpper = -0.18 - walkSwing * 0.8;
  let armFarFore = -0.16;

  switch (beatState.action) {
    case "talk":
      armNearUpper = -0.45 + Math.sin(qT * 5.2 + seedPhase) * 0.18;
      armNearFore = -0.58 + Math.cos(qT * 5.2 + seedPhase) * 0.16;
      armFarUpper = 0.12 + Math.sin(qT * 3.1 + seedPhase) * 0.1;
      torsoRot += Math.sin(qT * 2.6 + seedPhase) * 0.03;
      break;
    case "argue":
      torsoRot += 0.09 + Math.sin(qT * 7.4 + seedPhase) * 0.045;
      headRot += -0.05 + Math.sin(qT * 8.2 + seedPhase) * 0.06;
      armNearUpper = -1.08 + Math.sin(qT * 9.0 + seedPhase) * 0.24;
      armNearFore = -0.28 + Math.cos(qT * 9.0 + seedPhase) * 0.2;
      armFarUpper = -0.65 + Math.cos(qT * 6.5 + seedPhase) * 0.18;
      break;
    case "point":
      torsoRot += 0.06;
      armNearUpper = -1.18 + Math.sin(qT * 2.5 + seedPhase) * 0.05;
      armNearFore = -0.1;
      armFarUpper = -0.25;
      break;
    case "hold_prop":
      armNearUpper = -0.68 + Math.sin(qT * 2.2 + seedPhase) * 0.06;
      armNearFore = -0.78 + Math.cos(qT * 2.2 + seedPhase) * 0.05;
      armFarUpper = -0.22;
      break;
    case "panic_wave":
      torsoRot += Math.sin(qT * 10.5 + seedPhase) * 0.07;
      torsoBobY += -Math.abs(Math.sin(qT * 8.0 + seedPhase)) * 6.5;
      armNearUpper = -2.25 + Math.sin(qT * 14.0 + seedPhase) * 0.42;
      armNearFore = -0.3 + Math.cos(qT * 14.0 + seedPhase) * 0.25;
      armFarUpper = -2.1 + Math.cos(qT * 13.0 + seedPhase) * 0.42;
      armFarFore = -0.32;
      break;
    case "bow": {
      const bowU = Math.sin(clamp(qT / Math.max(1.2, span * 0.65), 0, 1) * Math.PI);
      torsoRot += bowU * 0.36;
      headRot += bowU * 0.16;
      armNearUpper = -0.1 + bowU * 0.35;
      armNearFore = -0.4;
      break;
    }
    case "work_lever": {
      const pump = Math.sin(qT * 6.2 + seedPhase);
      torsoRot += 0.12 + pump * 0.08;
      armNearUpper = -0.95 + pump * 0.42;
      armNearFore = -0.45 - pump * 0.24;
      armFarUpper = -0.75 - pump * 0.32;
      armFarFore = -0.4;
      break;
    }
    case "recoil": {
      const recU = smoothCos01(qT / 0.28);
      torsoRot += -0.22 * recU + Math.sin(qT * 12) * 0.025 * (1 - recU * 0.5);
      headRot += -0.14 * recU;
      armNearUpper = -1.42 * recU;
      armNearFore = -0.85 * recU;
      armFarUpper = -1.1 * recU;
      torsoBobY += -5 * Math.sin(recU * Math.PI);
      break;
    }
    case "idle":
    default:
      break;
  }

  const facingSign = beatState.facing === "right" ? 1 : -1;
  const sc = spec.scale ?? 1;
  if (spec.lookAt) {
    const dx = (spec.lookAt.x - curX) * facingSign;
    const dy = spec.lookAt.y - (spec.y - 122 * sc);
    const pitch = Math.atan2(dy, Math.max(60, Math.abs(dx)));
    headRot += clamp(pitch * 0.42, -0.28, 0.28);
  }
  if (spec.pointAt && (beatState.action === "point" || beatState.action === "hold_prop")) {
    const dx = (spec.pointAt.x - curX) * facingSign;
    const dy = spec.pointAt.y - (spec.y - 96 * sc);
    const angle = Math.atan2(dy, Math.max(40, Math.abs(dx)));
    armNearUpper = clamp(angle - 1.35, -2.25, -0.25);
  }

  const rawSpeakActive =
    beatState.speaking ||
    beatState.action === "talk" ||
    beatState.action === "argue" ||
    Boolean(beatState.activeSpeechBubble);
  const speakActive =
    cueSpeakingOverride === false && !beatState.activeSpeechBubble
      ? false
      : rawSpeakActive;
  const mouthOpen01 = speakActive
    ? 0.2 + 0.8 * Math.abs(Math.sin(qT * 8.6 + seedPhase))
    : beatState.mood === "shocked" || beatState.mood === "panicked"
      ? 0.85
      : 0;
  const legNearRot = isWalking ? walkSwing * 0.78 : 0;
  const legFarRot = isWalking ? -walkSwing * 0.78 : 0;
  const blinkPeriod = 3.6 + (stableHash(spec.id) % 13) * 0.1;
  const blinkPhase = (qT + seedPhase * 0.7) % blinkPeriod;
  const blinkClosed01 =
    beatState.mood === "shocked" || beatState.mood === "panicked"
      ? 0
      : blinkPhase >= blinkPeriod - 0.16
        ? 1
        : 0;

  return {
    visible: true,
    curX,
    footY: spec.y,
    lowerBodyY,
    lowerBodyRot,
    torsoRot,
    torsoBobY,
    headRot,
    armNearUpper,
    armNearFore,
    armFarUpper,
    armFarFore,
    mouthOpen01,
    legNearRot,
    legFarRot,
    blinkClosed01,
    isWalking,
    walkProgress: walkU,
    resolvedMood: beatState.mood,
    resolvedAction: beatState.action,
    resolvedProp: beatState.prop,
    resolvedFacing: beatState.facing,
  };
}

function drawHeldProp(
  g: CanvasRenderingContext2D,
  prop: StoryPuppetProp,
  accent: string,
): void {
  if (prop === "none") return;
  g.save();
  g.translate(0, 26);
  g.shadowColor = "rgba(20,14,10,0.22)";
  g.shadowBlur = 4;
  g.shadowOffsetY = 2;

  switch (prop) {
    case "clipboard":
      roundedRect(g, -11, -18, 22, 28, 3);
      g.fillStyle = "#b07f4c";
      g.fill();
      g.strokeStyle = "#f8eed7";
      g.lineWidth = 1.6;
      g.stroke();
      g.fillStyle = "#faf3e3";
      g.fillRect(-8, -12, 16, 19);
      g.fillStyle = "#6e5a49";
      g.fillRect(-5, -8, 10, 2);
      g.fillRect(-5, -3, 10, 2);
      g.fillRect(-5, 2, 7, 2);
      break;
    case "flask":
      g.fillStyle = "#f8f4e8";
      g.beginPath();
      g.moveTo(-4, -18);
      g.lineTo(4, -18);
      g.lineTo(4, -6);
      g.lineTo(13, 10);
      g.arcTo(13, 14, 0, 14, 5);
      g.lineTo(-9, 14);
      g.arcTo(-13, 14, -13, 10, 5);
      g.lineTo(-4, -6);
      g.closePath();
      g.fill();
      g.fillStyle = accent;
      g.beginPath();
      g.moveTo(-7, 2);
      g.lineTo(7, 2);
      g.lineTo(11, 11);
      g.lineTo(-11, 11);
      g.closePath();
      g.fill();
      g.strokeStyle = "#617c85";
      g.lineWidth = 1.4;
      g.stroke();
      break;
    case "loupe":
      g.strokeStyle = "#8c6131";
      g.lineWidth = 4;
      g.beginPath();
      g.moveTo(0, -2);
      g.lineTo(0, 16);
      g.stroke();
      g.fillStyle = "rgba(182, 224, 232, 0.72)";
      g.strokeStyle = "#d9b066";
      g.lineWidth = 3.2;
      g.beginPath();
      g.arc(0, -14, 12, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      break;
    case "soap_basin":
      roundedRect(g, -20, -4, 40, 14, 6);
      g.fillStyle = "#d8e5e5";
      g.fill();
      g.strokeStyle = "#4b7b7c";
      g.lineWidth = 2;
      g.stroke();
      g.fillStyle = "#89c2c9";
      g.beginPath();
      g.ellipse(0, -2, 16, 4.5, 0, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#ffffff";
      g.beginPath();
      g.arc(-6, -6, 3.8, 0, Math.PI * 2);
      g.arc(4, -7, 4.2, 0, Math.PI * 2);
      g.arc(10, -4, 2.8, 0, Math.PI * 2);
      g.fill();
      break;
    case "wrench":
      g.strokeStyle = "#8e99a0";
      g.lineWidth = 6;
      g.lineCap = "round";
      g.beginPath();
      g.moveTo(0, 16);
      g.lineTo(0, -14);
      g.stroke();
      g.fillStyle = "#b8c2c7";
      g.strokeStyle = "#f7f3e8";
      g.lineWidth = 1.4;
      g.beginPath();
      g.arc(0, -17, 9, Math.PI * 0.25, Math.PI * 1.75);
      g.lineTo(0, -17);
      g.closePath();
      g.fill();
      g.stroke();
      break;
    case "signboard":
      g.fillStyle = "#6c4829";
      g.fillRect(-2, -16, 4, 34);
      roundedRect(g, -18, -28, 36, 18, 4);
      g.fillStyle = "#d9503b";
      g.fill();
      g.strokeStyle = "#fff1d6";
      g.lineWidth = 2;
      g.stroke();
      g.fillStyle = "#fff5df";
      g.fillRect(-10, -21, 20, 4);
      break;
    case "paintbrush":
      g.fillStyle = "#9c6b3b";
      g.fillRect(-2.5, -6, 5, 22);
      g.fillStyle = "#c9b394";
      g.fillRect(-4, -10, 8, 5);
      g.fillStyle = accent;
      g.beginPath();
      g.moveTo(-6, -10);
      g.lineTo(6, -10);
      g.lineTo(4, -22);
      g.lineTo(-4, -22);
      g.closePath();
      g.fill();
      break;
    case "teacup":
      roundedRect(g, -10, -6, 20, 14, 5);
      g.fillStyle = "#f7efe0";
      g.fill();
      g.strokeStyle = "#7a5b3e";
      g.lineWidth = 1.6;
      g.stroke();
      g.fillStyle = "#8a5a32";
      g.beginPath();
      g.ellipse(0, -4, 7.5, 2.5, 0, 0, Math.PI * 2);
      g.fill();
      break;
    case "fan":
      g.fillStyle = "#f1e3c4";
      g.strokeStyle = "#8b5d33";
      g.lineWidth = 1.5;
      g.beginPath();
      g.moveTo(0, 8);
      g.arc(0, 8, 22, -Math.PI * 0.85, -Math.PI * 0.15);
      g.closePath();
      g.fill();
      g.stroke();
      break;
    case "bell":
      g.fillStyle = "#d6ab56";
      g.strokeStyle = "#fff3d0";
      g.lineWidth = 1.5;
      g.beginPath();
      g.arc(0, -4, 10, Math.PI, 0);
      g.lineTo(13, 10);
      g.lineTo(-13, 10);
      g.closePath();
      g.fill();
      g.stroke();
      g.fillStyle = "#704d23";
      g.beginPath();
      g.arc(0, 12, 3.2, 0, Math.PI * 2);
      g.fill();
      break;
    case "magnet_wand":
      g.fillStyle = "#3f3834";
      g.fillRect(-3, -6, 6, 22);
      g.strokeStyle = "#c94336";
      g.lineWidth = 5;
      g.beginPath();
      g.arc(0, -14, 9, Math.PI, 0);
      g.stroke();
      g.fillStyle = "#dfe5e8";
      g.fillRect(-11.5, -14, 5, 5);
      g.fillRect(6.5, -14, 5, 5);
      break;
    case "ledger_book":
      roundedRect(g, -13, -17, 26, 30, 3);
      g.fillStyle = "#5c2c26";
      g.fill();
      g.strokeStyle = "#f2dfb8";
      g.lineWidth = 1.8;
      g.stroke();
      g.fillStyle = "#d9b066";
      g.fillRect(-13, -17, 5, 30);
      g.fillStyle = "#faf3e3";
      g.fillRect(-4, -10, 12, 3);
      g.fillRect(-4, -4, 10, 2);
      g.fillRect(-4, 2, 11, 2);
      break;
    case "coin_pouch":
      g.fillStyle = "#b88a44";
      g.strokeStyle = "#f7ead0";
      g.lineWidth = 1.6;
      g.beginPath();
      g.moveTo(-6, -12);
      g.lineTo(-10, -18);
      g.lineTo(10, -18);
      g.lineTo(6, -12);
      g.quadraticCurveTo(15, 0, 11, 12);
      g.quadraticCurveTo(0, 17, -11, 12);
      g.quadraticCurveTo(-15, 0, -6, -12);
      g.closePath();
      g.fill();
      g.stroke();
      g.fillStyle = "#e6c46e";
      g.fillRect(-6.5, -13, 13, 3.5);
      break;
    case "suitcase":
      roundedRect(g, -16, -8, 32, 24, 4);
      g.fillStyle = "#7a4d2f";
      g.fill();
      g.strokeStyle = "#f5e6c8";
      g.lineWidth = 1.8;
      g.stroke();
      g.strokeStyle = "#d9b066";
      g.lineWidth = 2.6;
      g.beginPath();
      g.arc(0, -8, 6, Math.PI, 0);
      g.stroke();
      g.fillStyle = "#d9b066";
      g.fillRect(-11, -8, 3, 24);
      g.fillRect(8, -8, 3, 24);
      break;
    case "spyglass":
      g.save();
      g.rotate(-0.45);
      roundedRect(g, -4, -22, 8, 18, 2);
      g.fillStyle = "#c99a45";
      g.fill();
      roundedRect(g, -5.5, -6, 11, 16, 2);
      g.fillStyle = "#784c28";
      g.fill();
      roundedRect(g, -6.5, 8, 13, 8, 2);
      g.fillStyle = "#e0bc6f";
      g.fill();
      g.restore();
      break;
    case "coffee_cup":
      roundedRect(g, -9, -10, 18, 21, 4);
      g.fillStyle = "#f6efe0";
      g.fill();
      g.strokeStyle = "#7a5b3e";
      g.lineWidth = 1.6;
      g.stroke();
      g.fillStyle = "#b87a4b";
      g.fillRect(-9, -2, 18, 7);
      g.fillStyle = "#3f2e24";
      g.fillRect(-11, -13, 22, 4);
      break;
    case "briefcase":
      roundedRect(g, -16, -6, 32, 21, 3);
      g.fillStyle = "#383e45";
      g.fill();
      g.strokeStyle = "#eef0f2";
      g.lineWidth = 1.6;
      g.stroke();
      g.strokeStyle = "#8a949e";
      g.lineWidth = 2.4;
      g.beginPath();
      g.arc(0, -6, 6, Math.PI, 0);
      g.stroke();
      g.fillStyle = "#d9b066";
      g.fillRect(-3, 2, 6, 4);
      break;
    case "quill_pen":
      g.save();
      g.rotate(0.28);
      g.fillStyle = "#faf3e3";
      g.strokeStyle = "#8a7961";
      g.lineWidth = 1.4;
      g.beginPath();
      g.moveTo(0, 16);
      g.quadraticCurveTo(10, -4, 4, -26);
      g.quadraticCurveTo(-8, -10, -2, 8);
      g.closePath();
      g.fill();
      g.stroke();
      g.strokeStyle = "#5c3e18";
      g.lineWidth = 2;
      g.beginPath();
      g.moveTo(0, 18);
      g.lineTo(2, -22);
      g.stroke();
      g.restore();
      break;
    case "map_scroll":
      roundedRect(g, -14, -14, 28, 22, 4);
      g.fillStyle = "#f2e1bc";
      g.fill();
      g.strokeStyle = "#9c7444";
      g.lineWidth = 1.8;
      g.stroke();
      g.fillStyle = "#7a5230";
      g.fillRect(-16, -15, 5, 24);
      g.fillRect(11, -15, 5, 24);
      g.strokeStyle = "#b54b3a";
      g.lineWidth = 1.8;
      g.beginPath();
      g.moveTo(-7, -3);
      g.quadraticCurveTo(0, -9, 7, 1);
      g.stroke();
      break;
    case "scroll_edict":
      roundedRect(g, -13, -18, 26, 30, 3);
      g.fillStyle = "#f4e4bd";
      g.fill();
      g.strokeStyle = "#b0843c";
      g.lineWidth = 1.8;
      g.stroke();
      g.fillStyle = "#8a5228";
      g.fillRect(-15, -20, 30, 5);
      g.fillRect(-15, 9, 30, 5);
      g.fillStyle = "#b23328";
      g.beginPath();
      g.arc(0, 0, 5, 0, Math.PI * 2);
      g.fill();
      break;
    case "money_bag":
      g.fillStyle = "#c99b49";
      g.strokeStyle = "#f7ead0";
      g.lineWidth = 1.7;
      g.beginPath();
      g.moveTo(-6, -13);
      g.lineTo(-11, -20);
      g.lineTo(11, -20);
      g.lineTo(6, -13);
      g.quadraticCurveTo(19, 2, 13, 14);
      g.quadraticCurveTo(0, 20, -13, 14);
      g.quadraticCurveTo(-19, 2, -6, -13);
      g.closePath();
      g.fill();
      g.stroke();
      g.fillStyle = "#7a3b2a";
      g.fillRect(-7, -14, 14, 3.5);
      g.fillStyle = "#5c3b16";
      g.beginPath();
      g.arc(0, 3, 5.5, 0, Math.PI * 2);
      g.stroke();
      break;
    case "mirror_hand":
      g.fillStyle = "#8c6131";
      g.fillRect(-2.5, 0, 5, 18);
      g.fillStyle = "#c4dce3";
      g.strokeStyle = "#d9b066";
      g.lineWidth = 3.2;
      g.beginPath();
      g.ellipse(0, -12, 10, 14, 0, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      g.fillStyle = "rgba(255,255,255,0.65)";
      g.beginPath();
      g.moveTo(-5, -18);
      g.lineTo(3, -18);
      g.lineTo(-3, -6);
      g.closePath();
      g.fill();
      break;
    case "gavel_small":
      g.fillStyle = "#754325";
      g.fillRect(-2.5, -12, 5, 28);
      roundedRect(g, -13, -19, 26, 11, 3);
      g.fillStyle = "#4d2718";
      g.fill();
      g.strokeStyle = "#d9b066";
      g.lineWidth = 1.6;
      g.stroke();
      break;
    case "letter_sealed":
      roundedRect(g, -16, -11, 32, 22, 3);
      g.fillStyle = "#faf0da";
      g.fill();
      g.strokeStyle = "#8d7456";
      g.lineWidth = 1.6;
      g.stroke();
      g.strokeStyle = "#b59a74";
      g.lineWidth = 1.3;
      g.beginPath();
      g.moveTo(-15, -10);
      g.lineTo(0, 1);
      g.lineTo(15, -10);
      g.stroke();
      g.fillStyle = "#b03227";
      g.beginPath();
      g.arc(0, 1, 4.6, 0, Math.PI * 2);
      g.fill();
      break;
    case "lantern":
      g.strokeStyle = "#2b2520";
      g.lineWidth = 2;
      g.beginPath();
      g.arc(0, -14, 7, Math.PI, 0);
      g.stroke();
      roundedRect(g, -9, -11, 18, 22, 4);
      g.fillStyle = "#f2c15a";
      g.fill();
      g.strokeStyle = "#3a2e25";
      g.lineWidth = 2.4;
      g.stroke();
      g.fillStyle = "#fff5d2";
      g.beginPath();
      g.arc(0, 0, 5.5, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#3a2e25";
      g.fillRect(-11, -13, 22, 4);
      g.fillRect(-11, 10, 22, 4);
      break;
  }
  g.restore();
}

function drawHatOverride(
  g: CanvasRenderingContext2D,
  hat: StoryPuppetHatOverride,
  pal: ArchetypePalette,
): boolean {
  if (hat === "none") return true;
  // Base side hair behind custom hat
  g.fillStyle = pal.hair;
  g.beginPath();
  g.arc(-3, -10, 22, Math.PI * 0.85, Math.PI * 2.08);
  g.fill();
  switch (hat) {
    case "crown":
      g.fillStyle = "#e0b34c";
      g.strokeStyle = "#8a5a18";
      g.lineWidth = 1.6;
      g.beginPath();
      g.moveTo(-18, -16);
      g.lineTo(-20, -34);
      g.lineTo(-8, -24);
      g.lineTo(0, -38);
      g.lineTo(8, -24);
      g.lineTo(20, -34);
      g.lineTo(18, -16);
      g.closePath();
      g.fill();
      g.stroke();
      g.fillStyle = "#b93327";
      g.beginPath();
      g.arc(0, -21, 3.2, 0, Math.PI * 2);
      g.fill();
      return true;
    case "top_hat":
      g.fillStyle = "#1f191b";
      g.fillRect(-29, -21, 58, 6);
      roundedRect(g, -18, -54, 36, 35, 3);
      g.fill();
      g.fillStyle = "#d9b066";
      g.fillRect(-18, -27, 36, 4.5);
      return true;
    case "tricorn":
      g.fillStyle = "#262328";
      g.strokeStyle = "#d9b066";
      g.lineWidth = 1.6;
      g.beginPath();
      g.moveTo(-30, -17);
      g.lineTo(0, -38);
      g.lineTo(30, -17);
      g.quadraticCurveTo(0, -12, -30, -17);
      g.closePath();
      g.fill();
      g.stroke();
      return true;
    case "beret":
      g.fillStyle = "#7a2c30";
      g.beginPath();
      g.ellipse(-3, -24, 24, 11, -0.18, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#4d1a1d";
      g.fillRect(-2, -36, 4, 6);
      return true;
    case "turban":
      g.fillStyle = "#f2e5c9";
      g.strokeStyle = "#b59663";
      g.lineWidth = 1.5;
      g.beginPath();
      g.ellipse(0, -22, 24, 14, 0, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      g.fillStyle = "#c0392b";
      g.beginPath();
      g.arc(8, -22, 4.5, 0, Math.PI * 2);
      g.fill();
      return true;
    case "scholar_cap":
      g.fillStyle = "#25303d";
      g.fillRect(-16, -24, 32, 9);
      g.beginPath();
      g.moveTo(-30, -26);
      g.lineTo(0, -35);
      g.lineTo(30, -26);
      g.lineTo(0, -18);
      g.closePath();
      g.fill();
      g.strokeStyle = "#d9b066";
      g.lineWidth = 2;
      g.beginPath();
      g.moveTo(22, -25);
      g.lineTo(24, -8);
      g.stroke();
      return true;
    case "hood":
      g.fillStyle = "#2d323b";
      g.strokeStyle = "#6c7682";
      g.lineWidth = 1.6;
      g.beginPath();
      g.arc(0, -3, 23, Math.PI * 0.68, Math.PI * 1.98);
      g.lineTo(14, -15);
      g.quadraticCurveTo(-5, -24, -22, -2);
      g.closePath();
      g.fill();
      g.stroke();
      return true;
    case "laurel":
      g.strokeStyle = "#4d8252";
      g.lineWidth = 4;
      g.beginPath();
      g.arc(0, -8, 22, Math.PI * 1.15, Math.PI * 1.85);
      g.stroke();
      return true;
    case "bowler":
      g.fillStyle = "#2e2724";
      g.fillRect(-26, -20, 52, 5.5);
      g.beginPath();
      g.arc(0, -20, 17, Math.PI, 0);
      g.closePath();
      g.fill();
      return true;
    case "cap":
      g.fillStyle = "#3f586e";
      roundedRect(g, -22, -27, 44, 12, 5);
      g.fill();
      g.fillRect(6, -19, 20, 4.5);
      return true;
  }
}

function drawFacialHairOverlay(g: CanvasRenderingContext2D, style: StoryPuppetFacialHair, color: string): void {
  if (style === "none") return;
  g.save();
  g.fillStyle = color;
  switch (style) {
    case "mustache":
      g.beginPath();
      g.ellipse(4, 6.5, 6.5, 2.8, -0.18, 0, Math.PI * 2);
      g.ellipse(13, 6.5, 6.5, 2.8, 0.18, 0, Math.PI * 2);
      g.fill();
      break;
    case "goatee":
      g.beginPath();
      g.moveTo(4, 14);
      g.lineTo(13, 14);
      g.lineTo(9, 24);
      g.closePath();
      g.fill();
      break;
    case "full_beard":
      g.beginPath();
      g.arc(6, 12, 13, 0, Math.PI);
      g.closePath();
      g.fill();
      break;
    case "mutton_chops":
      g.beginPath();
      g.ellipse(-6, 8, 6.5, 9, -0.2, 0, Math.PI * 2);
      g.fill();
      break;
  }
  g.restore();
}

function drawEyewearOverlay(g: CanvasRenderingContext2D, style: StoryPuppetEyewear): void {
  if (style === "none") return;
  g.save();
  if (style === "round_glasses") {
    g.strokeStyle = "#c99742";
    g.lineWidth = 2;
    g.beginPath();
    g.arc(7, -2, 6.5, 0, Math.PI * 2);
    g.stroke();
    g.beginPath();
    g.moveTo(-4, -2);
    g.lineTo(0.5, -2);
    g.stroke();
  } else if (style === "monocle") {
    g.strokeStyle = "#e2bc6b";
    g.lineWidth = 2.2;
    g.beginPath();
    g.arc(7, -2, 6.6, 0, Math.PI * 2);
    g.stroke();
    g.lineWidth = 1.2;
    g.beginPath();
    g.moveTo(13.5, -1);
    g.quadraticCurveTo(18, 9, 13, 19);
    g.stroke();
  } else if (style === "sunglasses") {
    g.fillStyle = "#1d2228";
    g.strokeStyle = "#d9b066";
    g.lineWidth = 1.5;
    roundedRect(g, 0, -7, 15, 9.5, 3);
    g.fill();
    g.stroke();
    g.beginPath();
    g.moveTo(-6, -3);
    g.lineTo(0, -3);
    g.stroke();
  }
  g.restore();
}

function drawPuppetSpeechBubble(
  c: ShotContext,
  headPt: Point,
  bubble: StoryPuppetSpeechBubble & { at: number; duration: number },
  accent: string,
  opts?: {
    stageBounds?: OverlayBounds;
    peerHeadXs?: readonly number[];
    actorId?: string;
    peerHeadBoxes?: ReadonlyArray<{ x1: number; y1: number; x2: number; y2: number }>;
  },
): void {
  if (c.clean) return;
  const txt = bubble.text.trim().slice(0, 12);
  if (!txt) return;
  const dt = c.t - bubble.at;
  const rem = bubble.at + bubble.duration - c.t;
  if (dt < 0 || rem < 0) return;

  const popU = clamp(dt / 0.22, 0, 1);
  const fadeOut = rem < 0.18 ? clamp(rem / 0.18, 0, 1) : 1;
  const sc = popU < 1 ? 0.65 + 0.35 * (1 - Math.pow(1 - popU, 3)) : 1;
  const style = bubble.style ?? "speech";
  const g = c.stage.g;

  const bounds: OverlayBounds = opts?.stageBounds ?? {
    minX: 112,
    minY: 98,
    maxX: 1168,
    maxY: 310,
  };
  const availW = Math.max(88, bounds.maxX - bounds.minX - 12);

  // Measure actual glyph width with adaptive font sizing so text never clips or misestimates collision size
  let fontSize = txt.length <= 5 ? 18 : txt.length <= 8 ? 16 : 14;
  let textW = txt.length * fontSize * 1.05;
  const fontFamily = '"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif';
  const weight = style === "shout" ? 860 : 780;
  for (const candSz of [fontSize, Math.min(fontSize, 16), Math.min(fontSize, 14), 12]) {
    fontSize = candSz;
    g.save();
    g.font = `${weight} ${fontSize}px ${fontFamily}`;
    const mw = typeof g.measureText === "function" ? g.measureText(txt).width : txt.length * fontSize;
    g.restore();
    textW = mw;
    if (textW + 34 <= Math.min(248, availW)) break;
  }
  const bw = clamp(Math.ceil(textW) + 34, 88, Math.min(248, availW));
  const bh = 44;
  const colW = style === "shout" ? bw * 1.12 : bw;
  const colH = (style === "shout" ? bh * 1.44 : bh) + 12;

  // Resolve preferred outward direction so facing puppets never collide bubbles in the center
  const peerXs = (opts?.peerHeadXs ?? []).filter((px) => Math.abs(px - headPt.x) > 12);
  let inferredSide: "left" | "right" | "top";
  if (peerXs.length > 0) {
    const meanPeerX = peerXs.reduce((acc, v) => acc + v, 0) / peerXs.length;
    if (meanPeerX > headPt.x + 28) inferredSide = "left";
    else if (meanPeerX < headPt.x - 28) inferredSide = "right";
    else inferredSide = "top";
  } else {
    inferredSide = "top";
  }
  const primarySide: "left" | "right" | "top" = bubble.side ?? inferredSide;

  const sideX = (s: "left" | "right" | "top"): number =>
    s === "top"
      ? headPt.x
      : s === "right"
        ? headPt.x + colW * 0.48 + 18
        : headPt.x - colW * 0.48 - 18;
  const oppSide = (s: "left" | "right" | "top"): "left" | "right" =>
    s === "right" ? "left" : "right";

  const yLow = headPt.y - 58;
  const yTop = headPt.y - 68;
  const yHigh = headPt.y - 118;
  const yMidHigh = headPt.y - 98;
  const candidates: Array<{ x: number; y: number }> = [
    { x: sideX(primarySide), y: primarySide === "top" ? yTop : yLow },
    { x: sideX(inferredSide), y: inferredSide === "top" ? yTop : yLow },
    { x: headPt.x, y: yTop },
    { x: sideX(oppSide(primarySide)), y: yLow },
    { x: headPt.x, y: yHigh },
    { x: headPt.x - colW * 0.55 - 22, y: yHigh + 4 },
    { x: headPt.x + colW * 0.55 + 22, y: yHigh + 4 },
    { x: sideX(inferredSide), y: yMidHigh },
    { x: headPt.x - colW * 0.42, y: yLow },
    { x: headPt.x + colW * 0.42, y: yLow },
  ];
  // Safe upper horizontal rails inside stageBounds as deterministic fallback
  const railYs = [
    Math.max(bounds.minY + colH * 0.5 + 2, headPt.y - 58),
    Math.max(bounds.minY + colH * 0.5 + 2, headPt.y - 116),
    bounds.minY + colH * 0.5 + 2,
  ];
  for (const ry of railYs) {
    for (const frac of [0.18, 0.35, 0.5, 0.65, 0.82]) {
      candidates.push({ x: mix(bounds.minX + colW * 0.5, bounds.maxX - colW * 0.5, frac), y: ry });
    }
  }

  const placed = placeOverlayBox(c, {
    w: colW,
    h: colH,
    candidates,
    bounds,
    kind: "bubble",
    avoidKinds: ["bubble", "metric", "stamp", "callout", "fx_badge", "panel_badge", "puppet"],
    extraObstacles: opts?.peerHeadBoxes,
    padX: 10,
    padY: 8,
    id: opts?.actorId ? `bubble:${opts.actorId}` : undefined,
    text: txt,
  });
  const bx = placed.cx;
  const by = placed.cy;

  // Dynamic pointer tail tracks the speaking puppet even when the bubble is nudged outward/upward
  const tailReach = clamp(headPt.y - (by + bh * 0.5), 11, 28);

  g.save();
  g.globalAlpha = fadeOut;
  g.translate(bx, by);
  g.scale(sc, sc);
  g.shadowColor = "rgba(18, 12, 8, 0.28)";
  g.shadowBlur = 10;
  g.shadowOffsetY = 4;

  if (style === "shout") {
    const spikes = 12;
    g.beginPath();
    for (let i = 0; i < spikes * 2; i++) {
      const ang = (i / (spikes * 2)) * Math.PI * 2;
      const rx = i % 2 === 0 ? bw * 0.56 : bw * 0.46;
      const ry = i % 2 === 0 ? bh * 0.72 : bh * 0.52;
      const px = Math.cos(ang) * rx;
      const py = Math.sin(ang) * ry;
      if (i === 0) g.moveTo(px, py);
      else g.lineTo(px, py);
    }
    g.closePath();
    g.fillStyle = "#fff3d6";
    g.fill();
    g.strokeStyle = "#b53126";
    g.lineWidth = 2.8;
    g.stroke();
    const txS = clamp((headPt.x - bx) * 0.52, -bw * 0.34, bw * 0.34);
    g.beginPath();
    g.moveTo(txS - 6, bh * 0.48);
    g.lineTo(clamp((headPt.x - bx) * 0.68, -bw * 0.42, bw * 0.42), bh * 0.48 + Math.max(12, tailReach * 0.65));
    g.lineTo(txS + 7, bh * 0.48);
    g.closePath();
    g.fillStyle = "#fff3d6";
    g.fill();
    g.stroke();
  } else if (style === "thought") {
    roundedRect(g, -bw * 0.5, -bh * 0.5, bw, bh, 22);
    g.fillStyle = "#f9f5eb";
    g.fill();
    g.strokeStyle = "#486073";
    g.lineWidth = 2.2;
    g.stroke();
    const dotDir = headPt.x < bx ? -1 : 1;
    g.fillStyle = "#f9f5eb";
    g.beginPath();
    g.arc(dotDir * (bw * 0.25), bh * 0.5 + 8, 5, 0, Math.PI * 2);
    g.arc(dotDir * (bw * 0.31), bh * 0.5 + 18, 3.2, 0, Math.PI * 2);
    g.fill();
    g.stroke();
  } else {
    roundedRect(g, -bw * 0.5, -bh * 0.5, bw, bh, 12);
    g.fillStyle = style === "whisper" ? "#f4efe4" : "#fff8e8";
    g.fill();
    g.strokeStyle = style === "whisper" ? "#7a6f61" : accent;
    g.lineWidth = style === "whisper" ? 1.8 : 2.4;
    if (style === "whisper") {
      g.setLineDash([5, 4]);
    }
    g.stroke();
    g.setLineDash([]);
    const tx = clamp((headPt.x - bx) * 0.52, -bw * 0.34, bw * 0.34);
    const tipX = clamp((headPt.x - bx) * 0.68, -bw * 0.44, bw * 0.44);
    g.beginPath();
    g.moveTo(tx - 8, bh * 0.5 - 2);
    g.lineTo(tipX, bh * 0.5 + tailReach);
    g.lineTo(tx + 9, bh * 0.5 - 2);
    g.closePath();
    g.fillStyle = style === "whisper" ? "#f4efe4" : "#fff8e8";
    g.fill();
    g.stroke();
  }

  g.shadowColor = "transparent";
  // Already translated to (bx, by): draw centered at local (0, 1) to avoid double-translation!
  c.stage.text(txt, 0, 1, fontSize, style === "shout" ? "#91231b" : "#2a1f16", {
    weight,
  });
  g.restore();
}

function drawPuppetHeadAccessories(
  g: CanvasRenderingContext2D,
  spec: StoryPuppetActorSpec,
  pal: ArchetypePalette,
): void {
  const isB = spec.variant === "b";
  if (spec.archetype === "historical_doctor") {
    // Classic side hair + small round spectacles
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-4, -10, 22, Math.PI * 0.85, Math.PI * 2.1);
    g.fill();
    if (!isB) {
      g.strokeStyle = "#c3934d";
      g.lineWidth = 1.8;
      g.beginPath();
      g.arc(7, -2, 6, 0, Math.PI * 2);
      g.stroke();
    } else {
      // Short scholarly brimmed hat
      g.fillStyle = pal.hatColor;
      g.fillRect(-26, -24, 52, 6);
      roundedRect(g, -16, -42, 32, 20, 5);
      g.fill();
    }
  } else if (spec.archetype === "pompous_authority") {
    // Tall Victorian top hat + fluffy white mutton beard
    g.fillStyle = pal.hatColor;
    g.fillRect(-29, -22, 58, 6);
    roundedRect(g, -18, -56, 36, 36, 3);
    g.fill();
    g.fillStyle = "#d9b066";
    g.fillRect(-18, -28, 36, 5);
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-4, 14, 12, 0, Math.PI);
    g.arc(10, 14, 11, 0, Math.PI);
    g.fill();
  } else if (spec.archetype === "cantonese_elder") {
    // Soft silver hair bun or flat cap
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-2, -12, 21, Math.PI * 0.9, Math.PI * 2.08);
    g.fill();
    if (isB) {
      g.beginPath();
      g.arc(-20, -10, 8, 0, Math.PI * 2);
      g.fill();
    } else {
      g.fillStyle = pal.hatColor;
      roundedRect(g, -22, -26, 44, 10, 5);
      g.fill();
      g.fillRect(10, -20, 16, 4);
    }
  } else if (spec.archetype === "organ_worker") {
    // Hardhat with safety ridge + tiny leaf/emblem on front
    g.fillStyle = pal.hatColor;
    g.beginPath();
    g.arc(0, -12, 23, Math.PI, 0);
    g.closePath();
    g.fill();
    roundedRect(g, -26, -15, 54, 7, 3);
    g.fill();
    g.strokeStyle = "#fff5df";
    g.lineWidth = 1.6;
    g.stroke();
    g.fillStyle = isB ? "#2f6b5f" : "#d9503b";
    g.fillRect(-6, -29, 12, 12);
  } else if (spec.archetype === "midwife_nurse") {
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-2, -11, 21, Math.PI * 0.92, Math.PI * 2.05);
    g.fill();
    g.fillStyle = pal.hatColor;
    g.strokeStyle = "#3d7a72";
    g.lineWidth = 1.6;
    g.beginPath();
    g.moveTo(-20, -18);
    g.lineTo(20, -18);
    g.lineTo(14, -36);
    g.lineTo(-14, -36);
    g.closePath();
    g.fill();
    g.stroke();
  } else if (spec.archetype === "merchant_trader") {
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-3, -11, 22, Math.PI * 0.86, Math.PI * 2.1);
    g.fill();
    if (!isB) {
      g.fillStyle = pal.hatColor;
      g.fillRect(-27, -21, 54, 6);
      g.beginPath();
      g.arc(0, -21, 18, Math.PI, 0);
      g.closePath();
      g.fill();
      g.fillStyle = "#d9b066";
      g.fillRect(-18, -25, 36, 4);
    } else {
      g.fillStyle = pal.hatColor;
      roundedRect(g, -22, -29, 44, 12, 4);
      g.fill();
      g.fillStyle = "#d9b066";
      g.fillRect(-16, -21, 32, 3.5);
      g.fillStyle = "#161d24";
      g.fillRect(6, -18, 19, 4.5);
    }
  } else if (spec.archetype === "aristocrat_dandy") {
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-6, -6, 23, Math.PI * 0.72, Math.PI * 2.08);
    g.fill();
    g.beginPath();
    g.arc(-18, 4, 8, 0, Math.PI * 2);
    g.arc(-16, -6, 8, 0, Math.PI * 2);
    g.fill();
    if (isB) {
      g.fillStyle = pal.hatColor;
      g.beginPath();
      g.ellipse(0, -22, 24, 9, -0.1, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#f7ead0";
      g.beginPath();
      g.ellipse(-10, -34, 11, 16, -0.35, 0, Math.PI * 2);
      g.fill();
    } else {
      g.fillStyle = pal.hatColor;
      g.beginPath();
      g.moveTo(-28, -18);
      g.lineTo(0, -34);
      g.lineTo(28, -18);
      g.closePath();
      g.fill();
      g.fillStyle = "#d9b066";
      g.fillRect(-20, -20, 40, 3.5);
    }
  } else if (spec.archetype === "craftsman_artisan") {
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-2, -10, 22, Math.PI * 0.88, Math.PI * 2.08);
    g.fill();
    g.fillStyle = pal.hatColor;
    roundedRect(g, -23, -27, 46, 11, 5);
    g.fill();
    g.fillRect(8, -20, 17, 4.5);
    if (!isB) {
      g.fillStyle = "#d9b066";
      g.beginPath();
      g.arc(6, -24, 5.5, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#b8dfe6";
      g.beginPath();
      g.arc(6, -24, 3.2, 0, Math.PI * 2);
      g.fill();
    }
  } else if (spec.archetype === "office_worker") {
    if (isB) {
      g.fillStyle = "#3a2922";
      g.beginPath();
      g.arc(-3, -7, 23.5, Math.PI * 0.72, Math.PI * 2.06);
      g.fill();
      g.fillRect(-24, -4, 13, 24);
    } else {
      g.fillStyle = pal.hair;
      g.beginPath();
      g.arc(-2, -11, 22.5, Math.PI * 0.86, Math.PI * 2.1);
      g.fill();
      g.fillRect(10, -24, 10, 6);
    }
    g.strokeStyle = "#2d3b47";
    g.lineWidth = 1.9;
    g.beginPath();
    g.arc(7, -2, 6, 0, Math.PI * 2);
    g.stroke();
  } else if (spec.archetype === "customs_clerk") {
    g.fillStyle = pal.hair;
    g.beginPath();
    g.arc(-2, -10, 21.5, Math.PI * 0.9, Math.PI * 2.08);
    g.fill();
    g.fillStyle = pal.hatColor;
    roundedRect(g, -22, -31, 44, 14, 4);
    g.fill();
    g.fillStyle = "#182421";
    g.fillRect(2, -19, 24, 5);
    g.fillStyle = "#e2bc6b";
    g.beginPath();
    g.arc(6, -25, 4.2, 0, Math.PI * 2);
    g.fill();
  } else if (spec.archetype === "traveler_explorer") {
    if (isB) {
      g.fillStyle = "#4d3428";
      g.beginPath();
      g.arc(-20, -4, 8.5, 0, Math.PI * 2);
      g.fill();
      g.beginPath();
      g.arc(-2, -10, 22.5, Math.PI * 0.82, Math.PI * 2.04);
      g.fill();
    } else {
      g.fillStyle = pal.hair;
      g.beginPath();
      g.arc(-2, -10, 22, Math.PI * 0.88, Math.PI * 2.08);
      g.fill();
    }
    g.fillStyle = pal.hatColor;
    g.fillRect(-30, -21, 60, 6);
    roundedRect(g, -17, -37, 34, 18, 6);
    g.fill();
    g.fillStyle = "#c85b42";
    g.fillRect(-17, -25, 34, 4.5);
  } else {
    // Citizen / patient: variant b renders female silhouette (soft side hair, low bun & vintage headscarf)
    if (isB) {
      g.fillStyle = "#4d3428";
      g.beginPath();
      g.arc(-20, -4, 9, 0, Math.PI * 2);
      g.fill();
      g.beginPath();
      g.arc(-1, -9, 23, Math.PI * 0.82, Math.PI * 2.02);
      g.fill();
      g.fillStyle = "#b56962";
      g.strokeStyle = "#f7ead3";
      g.lineWidth = 1.4;
      g.beginPath();
      g.arc(-2, -11, 22.5, Math.PI * 0.92, Math.PI * 1.94);
      g.lineTo(14, -18);
      g.quadraticCurveTo(-2, -25, -20, -14);
      g.closePath();
      g.fill();
      g.stroke();
    } else {
      g.fillStyle = pal.hair;
      g.beginPath();
      g.arc(-2, -10, 22, Math.PI * 0.88, Math.PI * 2.08);
      g.fill();
    }
  }
}

function drawStoryPuppetFace(
  g: CanvasRenderingContext2D,
  mood: StoryPuppetMood,
  mouthOpen01: number,
  blinkClosed01 = 0,
): void {
  const ink = "#2e2017";
  // Eyes (natural staggered blink suppresses wide-dot eyes briefly unless shocked/panicked)
  if (mood === "happy") {
    g.strokeStyle = ink;
    g.lineWidth = 2.6;
    g.beginPath();
    g.arc(7, -2, 4.5, Math.PI * 1.1, Math.PI * 1.9);
    g.stroke();
  } else if (blinkClosed01 > 0.5 && mood !== "shocked" && mood !== "panicked") {
    g.strokeStyle = ink;
    g.lineWidth = 2.4;
    g.beginPath();
    g.arc(7, -1, 4.0, Math.PI * 0.12, Math.PI * 0.88);
    g.stroke();
  } else if (mood === "shocked" || mood === "panicked") {
    g.fillStyle = "#fffaf0";
    g.strokeStyle = ink;
    g.lineWidth = 1.8;
    g.beginPath();
    g.arc(7, -2, 5.8, 0, Math.PI * 2);
    g.fill();
    g.stroke();
    g.fillStyle = ink;
    g.beginPath();
    g.arc(8.2, -2, 2.2, 0, Math.PI * 2);
    g.fill();
  } else {
    g.fillStyle = ink;
    g.beginPath();
    g.arc(7, -2, 3.0, 0, Math.PI * 2);
    g.fill();
  }

  // Expressive brows (OverSimplified-style emotional punch)
  g.strokeStyle = ink;
  g.lineWidth = 2.8;
  g.lineCap = "round";
  g.beginPath();
  if (mood === "annoyed") {
    g.moveTo(0, -13);
    g.lineTo(14, -7);
  } else if (mood === "smug") {
    g.moveTo(1, -11);
    g.quadraticCurveTo(8, -16, 15, -11);
  } else if (mood === "shocked" || mood === "panicked") {
    g.moveTo(1, -14);
    g.quadraticCurveTo(8, -21, 15, -13);
  } else {
    g.moveTo(2, -10);
    g.lineTo(13, -10);
  }
  g.stroke();

  // Mouth (moderate vertical range so speech stays expressive without cartoonish O-mouths)
  if (mouthOpen01 > 0.15) {
    const mh = 2.6 + mouthOpen01 * 3.6;
    g.fillStyle = "#7c3027";
    g.beginPath();
    g.ellipse(8.5, 10.5, 5.0, mh, 0, 0, Math.PI * 2);
    g.fill();
  } else {
    g.strokeStyle = "#8a4236";
    g.lineWidth = 2.2;
    g.beginPath();
    if (mood === "happy" || mood === "smug") {
      g.moveTo(3, 10);
      g.quadraticCurveTo(9, 14, 15, 9);
    } else if (mood === "annoyed") {
      g.moveTo(3, 12);
      g.quadraticCurveTo(9, 8, 15, 12);
    } else {
      g.moveTo(3, 10);
      g.lineTo(13, 10);
    }
    g.stroke();
  }

  // Cheek warmth
  g.fillStyle = "rgba(214, 108, 92, 0.28)";
  g.beginPath();
  g.ellipse(-1, 5, 4.8, 2.8, 0, 0, Math.PI * 2);
  g.fill();
}

/**
 * Draw a single articulated procedural 2D papercut story puppet with brass joint pins,
 * cream cardstock borders, contact shadow, and optional clean role badge (suppressed on `c.clean`).
 */
export function drawStoryPuppet(
  c: ShotContext,
  spec: StoryPuppetActorSpec,
  renderOpts?: {
    suppressBubble?: boolean;
    stageBounds?: OverlayBounds;
    peerHeadXs?: readonly number[];
  },
): { headPt: Point; handPt: Point; footPt: Point } {
  const span = Math.max(2.0, c.beat.end - c.beat.start);
  const beatState = resolveStoryPuppetBeatState(c.t, spec);
  const cues = c.score?.cues;
  const cueActive =
    cues && cues.length > 0
      ? cues.some((q) => c.globalTime >= q.start - 0.08 && c.globalTime <= q.end + 0.08)
      : undefined;
  const pose = solveStoryPuppetPose(c.t, spec, span, cueActive);
  const sc = spec.scale ?? 1;
  const footPt: Point = { x: pose.curX, y: pose.footY };
  const headPt: Point = { x: pose.curX, y: pose.footY - 122 * sc };
  const signX = pose.resolvedFacing === "right" ? 1 : -1;
  const handPt: Point = { x: pose.curX + signX * 36 * sc, y: pose.footY - 82 * sc };

  if (!pose.visible) {
    return { headPt, handPt, footPt };
  }

  const pal = ARCHETYPE_PALETTES[spec.archetype];
  const isFemale =
    spec.archetype === "midwife_nurse" ||
    (spec.archetype === "citizen_patient" && spec.variant === "b") ||
    (spec.archetype === "cantonese_elder" && spec.variant === "b") ||
    (spec.archetype === "aristocrat_dandy" && spec.variant === "b") ||
    (spec.archetype === "office_worker" && spec.variant === "b") ||
    (spec.archetype === "traveler_explorer" && spec.variant === "b");
  const isFemalePatient = spec.archetype === "citizen_patient" && spec.variant === "b";
  const coatFill =
    spec.coatColor ??
    (isFemalePatient
      ? "#9d6b66"
      : spec.archetype === "aristocrat_dandy" && spec.variant === "b"
        ? "#38577a"
        : pal.coat);
  const accent = spec.accentColor ?? pal.badgeColor;
  const g = c.stage.g;
  const prevTrack = c.stage.tracking;
  c.stage.tracking = false;

  try {
    contactShadow(c.stage, pose.curX, pose.footY, 32 * sc, 7.5 * sc, 0.34);

    g.save();
    g.translate(pose.curX, pose.footY);
    g.scale(signX * sc, sc);
    g.shadowColor = "rgba(22, 14, 10, 0.26)";
    g.shadowBlur = 7;
    g.shadowOffsetX = 2 * signX;
    g.shadowOffsetY = 4;

    // 1. Lower body: articulated alternating papercut legs (hip-pivoted for walk gait) or skirt + stepping shoes
    g.save();
    g.translate(0, pose.lowerBodyY);
    if (isFemale) {
      g.save();
      g.translate(-9, -46);
      g.rotate(pose.legFarRot * 0.55);
      roundedRect(g, -10, 36, 20, 9, 4);
      g.fillStyle = "#261d18";
      g.fill();
      g.restore();
      g.save();
      g.translate(9, -46);
      g.rotate(pose.legNearRot * 0.55);
      roundedRect(g, -8, 36, 22, 9, 4);
      g.fillStyle = "#261d18";
      g.fill();
      g.restore();

      g.rotate(pose.lowerBodyRot);
      g.beginPath();
      g.moveTo(-22, -48);
      g.lineTo(22, -48);
      g.lineTo(31, -8);
      g.lineTo(-31, -8);
      g.closePath();
      g.fillStyle = isFemalePatient ? "#7d5451" : pal.trousers;
      g.fill();
      g.strokeStyle = pal.cardBorder;
      g.lineWidth = 2.2;
      g.stroke();
      // Cream front apron panel
      g.beginPath();
      g.moveTo(-10, -48);
      g.lineTo(13, -48);
      g.lineTo(17, -10);
      g.lineTo(-12, -10);
      g.closePath();
      g.fillStyle = "rgba(247, 239, 224, 0.72)";
      g.fill();
    } else {
      // Far leg
      g.save();
      g.translate(-9, -46);
      g.rotate(pose.legFarRot);
      roundedRect(g, -7.5, -2, 15, 44, 5);
      g.fillStyle = pal.trousers;
      g.fill();
      g.strokeStyle = pal.cardBorder;
      g.lineWidth = 2.2;
      g.stroke();
      roundedRect(g, -9, 36, 20, 9, 4);
      g.fillStyle = "#261d18";
      g.fill();
      g.restore();
      // Near leg
      g.save();
      g.translate(9, -46);
      g.rotate(pose.legNearRot);
      roundedRect(g, -7.5, -2, 15, 44, 5);
      g.fillStyle = pal.trousers;
      g.fill();
      g.strokeStyle = pal.cardBorder;
      g.lineWidth = 2.2;
      g.stroke();
      roundedRect(g, -7, 36, 22, 9, 4);
      g.fillStyle = "#261d18";
      g.fill();
      brassPin(g, 0, 2, 2.2);
      g.restore();
    }
    g.restore();

    // 2. Torso group
    g.save();
    g.translate(0, -44 + pose.torsoBobY);
    g.rotate(pose.torsoRot);

    // Optional flowing papercut cape behind torso
    if (spec.cape) {
      g.save();
      const sway = Math.sin(c.t * 2.8 + stableHash(spec.id)) * 4;
      g.beginPath();
      g.moveTo(-18, -55);
      g.lineTo(14, -55);
      g.lineTo(-36 + sway, 18);
      g.lineTo(-42 + sway * 0.6, 6);
      g.closePath();
      g.fillStyle = accent;
      g.globalAlpha *= 0.92;
      g.fill();
      g.strokeStyle = pal.cardBorder;
      g.lineWidth = 2;
      g.stroke();
      g.restore();
    }

    // Far arm behind torso
    g.save();
    g.translate(10, -48);
    g.rotate(pose.armFarUpper);
    roundedRect(g, -6, -4, 12, 32, 5);
    g.fillStyle = coatFill;
    g.globalAlpha *= 0.88;
    g.fill();
    g.strokeStyle = pal.cardBorder;
    g.lineWidth = 1.8;
    g.stroke();
    g.translate(0, 26);
    g.rotate(pose.armFarFore);
    roundedRect(g, -5, -3, 10, 26, 4);
    g.fillStyle = coatFill;
    g.fill();
    g.stroke();
    g.fillStyle = pal.skin;
    g.beginPath();
    g.arc(0, 24, 6.2, 0, Math.PI * 2);
    g.fill();
    g.restore();

    // Torso cardstock coat
    g.beginPath();
    g.moveTo(-22, -56);
    g.lineTo(22, -56);
    g.lineTo(28, 6);
    g.lineTo(-28, 6);
    g.closePath();
    g.fillStyle = coatFill;
    g.fill();
    g.strokeStyle = pal.cardBorder;
    g.lineWidth = 2.6;
    g.stroke();

    // Coat collar / shawl / stethoscope differentiation
    if (isFemalePatient) {
      g.fillStyle = "#eedac0";
      g.beginPath();
      g.moveTo(-23, -55);
      g.lineTo(23, -55);
      g.lineTo(10, -28);
      g.lineTo(-12, -28);
      g.closePath();
      g.fill();
      g.strokeStyle = "#b56962";
      g.lineWidth = 1.4;
      g.stroke();
    } else if (spec.archetype === "historical_doctor") {
      // Crisp ivory lab coat V-lapel + dark navy shirt tie + bold brass stethoscope
      g.fillStyle = "#2b4d5c";
      g.beginPath();
      g.moveTo(-11, -56);
      g.lineTo(11, -56);
      g.lineTo(2, -14);
      g.lineTo(-4, -14);
      g.closePath();
      g.fill();
      g.strokeStyle = "#1d3540";
      g.lineWidth = 3.2;
      g.beginPath();
      g.arc(0, -48, 13.5, 0.15, Math.PI - 0.15);
      g.stroke();
      g.strokeStyle = "#1d3540";
      g.lineWidth = 2.2;
      g.beginPath();
      g.moveTo(10, -39);
      g.lineTo(12, -26);
      g.stroke();
      g.fillStyle = "#e2bc6b";
      g.strokeStyle = "#1d3540";
      g.lineWidth = 1.4;
      g.beginPath();
      g.arc(12, -25, 4.6, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    } else {
      g.fillStyle = pal.coatTrim;
      g.beginPath();
      g.moveTo(-10, -56);
      g.lineTo(10, -56);
      g.lineTo(2, -16);
      g.lineTo(-4, -16);
      g.closePath();
      g.fill();
    }
    brassPin(g, 0, -48, 2.8);

    // Head group
    g.save();
    g.translate(0, -76);
    g.rotate(pose.headRot);
    // Neck collar
    g.fillStyle = pal.skin;
    g.fillRect(-6, 12, 12, 12);
    // Head circle with cream cardstock border
    g.fillStyle = pal.skin;
    g.beginPath();
    g.arc(0, 0, 22, 0, Math.PI * 2);
    g.fill();
    g.strokeStyle = pal.cardBorder;
    g.lineWidth = 2.6;
    g.stroke();
    const hatApplied =
      spec.hatOverride !== undefined ? drawHatOverride(g, spec.hatOverride, pal) : false;
    if (!hatApplied) {
      drawPuppetHeadAccessories(g, spec, pal);
    }
    if (spec.facialHair && spec.facialHair !== "none") {
      drawFacialHairOverlay(g, spec.facialHair, pal.hair);
    }
    drawStoryPuppetFace(g, pose.resolvedMood, pose.mouthOpen01, pose.blinkClosed01);
    if (spec.eyewear && spec.eyewear !== "none") {
      drawEyewearOverlay(g, spec.eyewear);
    }
    g.restore();

    // Near arm (in front of torso) + held prop
    g.save();
    g.translate(-4, -46);
    g.rotate(pose.armNearUpper);
    roundedRect(g, -6.5, -5, 13, 33, 5);
    g.fillStyle = coatFill;
    g.fill();
    g.strokeStyle = pal.cardBorder;
    g.lineWidth = 2.2;
    g.stroke();
    brassPin(g, 0, 0, 3.0);

    g.translate(0, 26);
    g.rotate(pose.armNearFore);
    roundedRect(g, -5.5, -4, 11, 28, 4.5);
    g.fillStyle = coatFill;
    g.fill();
    g.stroke();
    brassPin(g, 0, 0, 2.6);

    g.fillStyle = pal.skin;
    g.beginPath();
    g.arc(0, 25, 6.8, 0, Math.PI * 2);
    g.fill();
    if (pose.resolvedProp && pose.resolvedProp !== "none") {
      g.save();
      if (pose.resolvedProp === "clipboard") {
        g.scale(1.25, 1.25);
        g.rotate(0.18);
      }
      drawHeldProp(g, pose.resolvedProp, accent);
      g.restore();
    }
    g.restore();

    g.restore(); // end torso
    g.restore(); // end actor

    // Optional comic speech bubble (suppressed in `?clean=1` verification renders or vignette pass 1)
    if (beatState.activeSpeechBubble && !c.clean && !renderOpts?.suppressBubble) {
      drawPuppetSpeechBubble(c, headPt, beatState.activeSpeechBubble, accent, {
        stageBounds: renderOpts?.stageBounds,
        peerHeadXs: renderOpts?.peerHeadXs,
        actorId: spec.id,
      });
    }

    // Optional clean role badge below feet (suppressed in `?clean=1` verification renders)
    if (spec.label && !c.clean) {
      const lbl = spec.label.trim().slice(0, 8);
      if (lbl) {
        const bw = Math.max(72, lbl.length * 17 + 26);
        const bh = 28;
        const lblBounds: OverlayBounds = renderOpts?.stageBounds
          ? {
              minX: renderOpts.stageBounds.minX,
              minY: Math.min(renderOpts.stageBounds.maxY - bh, Math.max(renderOpts.stageBounds.minY, pose.footY + 2)),
              maxX: renderOpts.stageBounds.maxX,
              maxY: Math.max(renderOpts.stageBounds.maxY, Math.min(542, pose.footY + 42)),
            }
          : { minX: 86, minY: 460, maxX: 1194, maxY: 542 };
        const baseY = Math.min(520, pose.footY + 22);
        const placedLbl = placeOverlayBox(c, {
          w: bw,
          h: bh,
          candidates: [
            { x: pose.curX, y: baseY },
            { x: pose.curX - bw * 0.55, y: baseY },
            { x: pose.curX + bw * 0.55, y: baseY },
            { x: pose.curX, y: baseY + bh + 6 },
          ],
          bounds: lblBounds,
          kind: "actor_label",
          avoidKinds: ["actor_label", "puppet"],
          padX: 6,
          padY: 4,
          id: `label:${spec.id}`,
          text: lbl,
        });
        const bx = placedLbl.cx - bw * 0.5;
        const by = placedLbl.cy - bh * 0.5;
        g.save();
        g.shadowColor = "rgba(18, 12, 8, 0.22)";
        g.shadowBlur = 4;
        g.shadowOffsetY = 2;
        roundedRect(g, bx, by, bw, bh, 6);
        g.fillStyle = "#faf2e2";
        g.fill();
        g.strokeStyle = accent;
        g.lineWidth = 2;
        g.stroke();
        g.restore();
        c.stage.text(lbl, placedLbl.cx, placedLbl.cy + 1.5, 15, "#2c2219", { weight: 780 });
      }
    }
  } finally {
    c.stage.tracking = prevTrack;
  }

  return { headPt, handPt, footPt };
}

/**
 * Coordinate 1–3 modular papercut story puppets in a clean theatrical vignette.
 * Uses two-pass rendering so all puppet bodies/heads render first and active speech bubbles
 * resolve outward directions & collision avoidance against every peer head and stage metric.
 */
export function actStoryPuppetVignette(
  c: ShotContext,
  opts: StoryPuppetVignetteOpts,
): { leftPt: Point; centerPt: Point; rightPt: Point; actorHeadPts: Record<string, Point> } {
  const cx = opts.cx ?? 640;
  const floorY = Math.min(488, opts.floorY ?? 458);
  const count = opts.actors.length;
  const actorHeadPts: Record<string, Point> = {};

  let leftPt: Point = { x: cx - 160, y: floorY - 120 };
  let rightPt: Point = { x: cx + 160, y: floorY - 120 };
  let centerPt: Point = { x: cx, y: floorY - 120 };

  type PendingBubble = {
    id: string;
    headPt: Point;
    bubble: StoryPuppetSpeechBubble & { at: number; duration: number };
    accent: string;
    scale: number;
  };
  const pendingBubbles: PendingBubble[] = [];
  const headBoxes: Array<{ id: string; x: number; box: { x1: number; y1: number; x2: number; y2: number } }> = [];

  // Pass 1: Draw all puppet bodies & collect active head points / speech bubbles
  opts.actors.forEach((rawSpec, idx) => {
    const rawDefaultX =
      count === 1
        ? cx
        : count === 2
          ? cx + (idx === 0 ? -155 : 155)
          : count === 3
            ? cx + (idx - 1) * 205
            : cx + (idx - 1.5) * 190;
    const defaultX = clamp(rawDefaultX, cx - 340, cx + 340);
    const spec: StoryPuppetActorSpec = {
      ...rawSpec,
      x: rawSpec.x || defaultX,
      y: rawSpec.y || floorY,
    };
    const out = drawStoryPuppet(c, spec, {
      suppressBubble: true,
      stageBounds: opts.stageBounds,
    });
    actorHeadPts[spec.id] = out.headPt;
    if (idx === 0) leftPt = out.headPt;
    if (idx === count - 1) rightPt = out.headPt;
    if (idx === Math.floor(count / 2)) centerPt = out.headPt;

    const beatState = resolveStoryPuppetBeatState(c.t, spec);
    const sc = spec.scale ?? 1;
    const span = Math.max(2.0, c.beat.end - c.beat.start);
    const enterAt = spec.enterAt ?? 0;
    if (c.t >= enterAt && span > 0) {
      headBoxes.push({
        id: spec.id,
        x: out.headPt.x,
        box: makeOverlayBox(out.headPt.x, out.headPt.y - 6 * sc, 64 * sc, 72 * sc),
      });
    }
    if (beatState.activeSpeechBubble && !c.clean) {
      const pal = ARCHETYPE_PALETTES[spec.archetype];
      pendingBubbles.push({
        id: spec.id,
        headPt: out.headPt,
        bubble: beatState.activeSpeechBubble,
        accent: spec.accentColor ?? pal.badgeColor,
        scale: sc,
      });
    }
  });

  // Pass 2: Draw active speech bubbles on top with full peer head awareness
  if (pendingBubbles.length > 0 && !c.clean) {
    const prevTrack = c.stage.tracking;
    c.stage.tracking = false;
    try {
      const allHeadXs = headBoxes.map((h) => h.x);
      for (const pb of pendingBubbles) {
        const peerHeadBoxes = headBoxes
          .filter((h) => h.id !== pb.id)
          .map((h) => h.box);
        const peerHeadXs = headBoxes
          .filter((h) => h.id !== pb.id)
          .map((h) => h.x);
        drawPuppetSpeechBubble(c, pb.headPt, pb.bubble, pb.accent, {
          stageBounds: opts.stageBounds,
          peerHeadXs: peerHeadXs.length > 0 ? peerHeadXs : allHeadXs,
          peerHeadBoxes,
          actorId: pb.id,
        });
      }
    } finally {
      c.stage.tracking = prevTrack;
    }
  }

  return { leftPt, centerPt, rightPt, actorHeadPts };
}
