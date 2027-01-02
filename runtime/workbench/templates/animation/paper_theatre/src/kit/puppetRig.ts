import type { Stage } from "./stage";
import type { Beat, Point, ShotContext } from "./types";
import {
  actorCadence,
  filterCuesForSpeaker,
  filterPartnerCues,
  recordActorState,
  resolveShotCues,
  type CueSpan,
} from "./cueHelpers";
import { clamp, mix } from "./motion";

export type PuppetMouthViseme = "closed" | "softOpen" | "midOpen";

export type PuppetPartRect = {
  x: number;
  y: number;
  w: number;
  h: number;
  pivotX: number;
  pivotY: number;
  baseRot?: number;
};

export type PuppetJointSpec = {
  x: number;
  y: number;
  scale?: number;
  restRot?: number;
};

export type PuppetMood =
  | "neutral"
  | "focus"
  | "warm"
  | "shock"
  | "deadpan"
  | "smirk"
  | "sigh";

export type PuppetGesture =
  | "rest"
  | "read_down"
  | "open_palm"
  | "point_card"
  | "remind"
  | "empathy"
  | "gavel_strike"
  | "fan_point"
  | "shrug"
  | "facepalm"
  | "mic_lean";

export type PuppetFarGesture =
  | "auto"
  | "rest_down"
  | "open_assist"
  | "present_both"
  | "counter_balance";

export type PuppetExpressionOverlaySpec = {
  /** Logical head-local coordinates relative to head part top-left (or normalized 0..1 when <= 1.5) */
  anchorX?: number;
  eyeY?: number;
  browY?: number;
  eyeSpan?: number;
  browWidth?: number;
  browMaskWidth?: number;
  browMaskHeight?: number;
  skinColor?: string;
  maskBrows?: boolean;
};

export type PuppetMouthOverlaySpec = {
  /** Logical head-local coordinates relative to head part top-left (or normalized 0..1 when <= 1.5) */
  anchorX: number;
  anchorY: number;
  radiusX?: number;
  radiusY?: number;
  maskRadiusX?: number;
  maskRadiusY?: number;
  maskOffsetY?: number;
  skinColor?: string;
  lipColor?: string;
  cavityColor?: string;
  tongueColor?: string;
};

export type PuppetRigSpec = {
  version: number;
  actorId: string;
  imageId: string;
  logicalWidth: number;
  logicalHeight: number;
  origin: readonly [number, number];
  sourceFacesRight?: boolean;
  contentBounds?: readonly [number, number, number, number];
  parts: Record<string, PuppetPartRect>;
  joints: {
    lowerBody?: PuppetJointSpec;
    torso: PuppetJointSpec;
    head: PuppetJointSpec;
    armNearUpper: PuppetJointSpec;
    armNearForearm: PuppetJointSpec;
    armFarUpper: PuppetJointSpec;
    armFarForearm?: PuppetJointSpec;
  };
  expressions: {
    neutral: string;
    blink: string;
    focus?: string;
    warm?: string;
    shock?: string;
    deadpan?: string;
    smirk?: string;
    sigh?: string;
  };
  mouthVisemes?: {
    closed: string;
    softOpen: string;
    midOpen: string;
  };
  mouthOverlay?: PuppetMouthOverlaySpec;
  expressionOverlay?: PuppetExpressionOverlaySpec;
  forearmNearVariants: {
    rest: string;
    open_palm?: string;
    remind?: string;
    point_card?: string;
    empathy?: string;
  };
  forearmFarVariants?: {
    rest: string;
  };
};

export type PuppetBeat = {
  at: number;
  mood?: PuppetMood;
  gesture: PuppetGesture;
  farGesture?: PuppetFarGesture;
  gaze?: number; // -1 (viewer-left) .. 0 .. +1 (viewer-right)
  /** Optional stage-space target `(x, y)` for head/eye gaze tracking */
  lookAt?: Point;
  /** Optional stage-space target `(x, y)` for inverse-kinematics pointing / presenting */
  pointAt?: Point;
  headTilt?: number; // extra radians
  lean?: number; // extra torso radians
  stanceShift?: number; // horizontal weight shift in logical rig units
  armNearUpperRot?: number;
  armNearForearmRot?: number;
  armFarUpperRot?: number;
  armFarForearmRot?: number;
  transition?: number; // seconds, default 0.55
  blinkOnShift?: boolean;
  speaking?: boolean;
  event?: string;
};

export type PuppetSolvedPose = {
  mood: PuppetMood;
  gesture: PuppetGesture;
  headPart: string;
  forearmNearPart: string;
  forearmFarPart: string;
  isBlinking: boolean;
  isSpeaking: boolean;
  isListening: boolean;
  viseme?: PuppetMouthViseme;
  drawOverlayViseme: boolean;
  expressionOverlayMood?: PuppetMood;
  lowerBodyX: number;
  lowerBodyY: number;
  lowerBodyRot: number;
  strideLift01: number;
  torsoX: number;
  torsoY: number;
  torsoRot: number;
  headRot: number;
  armNearUpperRot: number;
  armNearForearmRot: number;
  armFarUpperRot: number;
  armFarForearmRot: number;
  envelope: number;
  inTransition: boolean;
  transitionProgress: number;
  activeEvent: string;
};

type GestureTargets = {
  torsoRot: number;
  torsoDx: number;
  torsoDy: number;
  headRot: number;
  armNearUpperRot: number;
  armNearForearmRot: number;
  armFarUpperRot: number;
  armFarForearmRot: number;
  nearVariant: keyof PuppetRigSpec["forearmNearVariants"];
};

/**
 * Upgraded natural two-arm presets:
 * Notice `armFarUpperRot` now lowers naturally (`-0.28` -> `+0.28` in right-facing space) during `rest`/`read_down`
 * instead of sticking rigidly out at 0 rad like a mannequin, and opens expressively during `open_palm` / `point_card`.
 */
const GESTURE_PRESETS: Record<PuppetGesture, GestureTargets> = {
  rest: {
    torsoRot: 0,
    torsoDx: 0,
    torsoDy: 0,
    headRot: 0,
    armNearUpperRot: 0.05,
    armNearForearmRot: -0.08,
    armFarUpperRot: -0.26,
    armFarForearmRot: 0.06,
    nearVariant: "rest",
  },
  read_down: {
    torsoRot: -0.035,
    torsoDx: -3,
    torsoDy: 2.5,
    headRot: -0.15,
    armNearUpperRot: 0.14,
    armNearForearmRot: -0.14,
    armFarUpperRot: -0.22,
    armFarForearmRot: 0.05,
    nearVariant: "rest",
  },
  open_palm: {
    torsoRot: -0.032,
    torsoDx: -3.5,
    torsoDy: -1.2,
    headRot: -0.03,
    armNearUpperRot: 0.56,
    armNearForearmRot: -0.22,
    armFarUpperRot: 0.12,
    armFarForearmRot: 0.04,
    nearVariant: "open_palm",
  },
  point_card: {
    torsoRot: -0.045,
    torsoDx: -5.5,
    torsoDy: -1.5,
    headRot: -0.045,
    armNearUpperRot: 0.46,
    armNearForearmRot: -0.32,
    armFarUpperRot: -0.18,
    armFarForearmRot: 0.04,
    nearVariant: "point_card",
  },
  remind: {
    torsoRot: -0.035,
    torsoDx: -2.5,
    torsoDy: -2,
    headRot: -0.025,
    armNearUpperRot: 0.42,
    armNearForearmRot: -0.2,
    armFarUpperRot: -0.14,
    armFarForearmRot: 0.03,
    nearVariant: "remind",
  },
  empathy: {
    torsoRot: -0.025,
    torsoDx: -2.5,
    torsoDy: 1,
    headRot: 0.035,
    armNearUpperRot: 0.24,
    armNearForearmRot: -0.44,
    armFarUpperRot: 0.08,
    armFarForearmRot: -0.05,
    nearVariant: "empathy",
  },
  gavel_strike: {
    torsoRot: 0.055,
    torsoDx: 3.5,
    torsoDy: 4.5,
    headRot: 0.04,
    armNearUpperRot: 0.62,
    armNearForearmRot: 0.22,
    armFarUpperRot: -0.18,
    armFarForearmRot: 0.08,
    nearVariant: "remind",
  },
  fan_point: {
    torsoRot: -0.04,
    torsoDx: -4.0,
    torsoDy: -1.6,
    headRot: -0.035,
    armNearUpperRot: 0.52,
    armNearForearmRot: -0.14,
    armFarUpperRot: 0.10,
    armFarForearmRot: 0.06,
    nearVariant: "point_card",
  },
  shrug: {
    torsoRot: -0.012,
    torsoDx: 0,
    torsoDy: -3.2,
    headRot: 0.075,
    armNearUpperRot: 0.44,
    armNearForearmRot: -0.48,
    armFarUpperRot: 0.34,
    armFarForearmRot: -0.22,
    nearVariant: "open_palm",
  },
  facepalm: {
    torsoRot: 0.045,
    torsoDx: 2.0,
    torsoDy: 3.8,
    headRot: 0.14,
    armNearUpperRot: 0.86,
    armNearForearmRot: -0.96,
    armFarUpperRot: -0.22,
    armFarForearmRot: 0.08,
    nearVariant: "empathy",
  },
  mic_lean: {
    torsoRot: 0.068,
    torsoDx: 4.5,
    torsoDy: 2.2,
    headRot: -0.04,
    armNearUpperRot: 0.36,
    armNearForearmRot: -0.26,
    armFarUpperRot: -0.12,
    armFarForearmRot: 0.04,
    nearVariant: "remind",
  },
};

const FAR_GESTURE_ROT: Record<Exclude<PuppetFarGesture, "auto">, number> = {
  rest_down: -0.28,
  open_assist: 0.14,
  present_both: 0.28,
  counter_balance: -0.16,
};

function cosineEase(u: number): number {
  const c = clamp(u, 0, 1);
  return 0.5 - 0.5 * Math.cos(c * Math.PI);
}

function delayedEase(dt: number, dur: number, delay: number): number {
  if (dt <= delay) return 0;
  return cosineEase((dt - delay) / Math.max(0.08, dur));
}

function tailEnvelope(t: number, span: number, tailMargin?: number, fadeWindow = 0.65): number {
  const margin = Math.max(tailMargin ?? 1.65, span * 0.16);
  const settleBefore = Math.max(0, span - margin);
  if (t >= settleBefore) return 0;
  const fw = Math.max(0.05, fadeWindow);
  const fadeStart = settleBefore - fw;
  if (t > fadeStart) {
    const u = clamp((t - fadeStart) / fw, 0, 1);
    return 1 - u * u * (3 - 2 * u);
  }
  return 1;
}

const DRAMATIC_OVERLAY_MOODS: readonly PuppetMood[] = ["shock", "deadpan", "smirk", "sigh"];

function hasDedicatedMoodPart(rig: PuppetRigSpec, mood: PuppetMood): boolean {
  if (mood === "shock") return Boolean(rig.expressions.shock && rig.parts[rig.expressions.shock]);
  if (mood === "deadpan") return Boolean(rig.expressions.deadpan && rig.parts[rig.expressions.deadpan]);
  if (mood === "smirk") return Boolean(rig.expressions.smirk && rig.parts[rig.expressions.smirk]);
  if (mood === "sigh") return Boolean(rig.expressions.sigh && rig.parts[rig.expressions.sigh]);
  return true;
}

function resolveMoodPart(rig: PuppetRigSpec, mood: PuppetMood): string {
  if (mood === "shock") {
    if (rig.expressions.shock && rig.parts[rig.expressions.shock]) return rig.expressions.shock;
    if (rig.expressions.focus && rig.parts[rig.expressions.focus]) return rig.expressions.focus;
    return rig.expressions.neutral;
  }
  if (mood === "deadpan") {
    if (rig.expressions.deadpan && rig.parts[rig.expressions.deadpan]) return rig.expressions.deadpan;
    return rig.expressions.neutral;
  }
  if (mood === "smirk") {
    if (rig.expressions.smirk && rig.parts[rig.expressions.smirk]) return rig.expressions.smirk;
    if (rig.expressions.warm && rig.parts[rig.expressions.warm]) return rig.expressions.warm;
    return rig.expressions.neutral;
  }
  if (mood === "sigh") {
    if (rig.expressions.sigh && rig.parts[rig.expressions.sigh]) return rig.expressions.sigh;
    if (rig.expressions.focus && rig.parts[rig.expressions.focus]) return rig.expressions.focus;
    return rig.expressions.neutral;
  }
  if (mood === "focus" && rig.expressions.focus && rig.parts[rig.expressions.focus]) {
    return rig.expressions.focus;
  }
  if (mood === "warm" && rig.expressions.warm && rig.parts[rig.expressions.warm]) {
    return rig.expressions.warm;
  }
  return rig.expressions.neutral;
}

function resolveNearVariantPart(
  rig: PuppetRigSpec,
  variant: keyof PuppetRigSpec["forearmNearVariants"],
): string {
  const direct = rig.forearmNearVariants[variant];
  if (direct && rig.parts[direct]) return direct;
  if (variant === "point_card") {
    const remind = rig.forearmNearVariants.remind;
    if (remind && rig.parts[remind]) return remind;
  }
  if (variant === "empathy") {
    const open = rig.forearmNearVariants.open_palm;
    if (open && rig.parts[open]) return open;
  }
  return rig.forearmNearVariants.rest;
}

type StagePlacementContext = {
  actorX: number;
  actorY: number;
  width: number;
  facing: "left" | "right";
};

/**
 * Solve 2D stage-space target IK for head gaze and pointing/presenting arm angles.
 */
function solveIkOffsets(
  beat: PuppetBeat,
  rig: PuppetRigSpec,
  placement?: StagePlacementContext,
): { headAim: number; upperAim?: number; foreAim?: number; leanAim: number; shiftAim: number } {
  if (!placement) return { headAim: 0, leanAim: 0, shiftAim: 0 };
  const dir = rig.sourceFacesRight ? -1 : 1;
  const facingSign = placement.facing === "right" ? 1 : -1;
  const scale = placement.width / Math.max(1, rig.logicalWidth);
  const [ox, oy] = rig.origin;

  const headWorldX = placement.actorX + (rig.joints.head.x - ox) * scale * (rig.sourceFacesRight ? facingSign : -facingSign);
  const headWorldY = placement.actorY + (rig.joints.head.y - oy) * scale;
  const shoulderWorldX =
    placement.actorX +
    (rig.joints.armNearUpper.x - ox) * scale * (rig.sourceFacesRight ? facingSign : -facingSign);
  const shoulderWorldY = placement.actorY + (rig.joints.armNearUpper.y - oy) * scale;

  let headAim = 0;
  let leanAim = 0;
  let shiftAim = 0;
  const gazeTarget = beat.lookAt ?? beat.pointAt;
  if (gazeTarget) {
    const dx = (gazeTarget.x - headWorldX) * facingSign;
    const dy = gazeTarget.y - headWorldY;
    if (dx > 20 || Math.abs(dy) > 15) {
      const pitch = Math.atan2(dy, Math.max(90, Math.abs(dx)));
      // Positive pitch = looking down, negative pitch = looking up.
      // In local rig space: `dir * (-pitch)` pitches chin toward target.
      headAim = clamp(-pitch * 0.52, -0.22, 0.24) * dir;
      leanAim = clamp(-0.025 - pitch * 0.04, -0.07, 0.04) * dir;
      shiftAim = clamp((dx / 420) * -6, -9, 4) * dir;
    }
  }

  let upperAim: number | undefined;
  let foreAim: number | undefined;
  if (beat.pointAt) {
    const dx = (beat.pointAt.x - shoulderWorldX) * facingSign;
    const dy = beat.pointAt.y - shoulderWorldY;
    const pitch = Math.atan2(dy, Math.max(85, Math.abs(dx)));
    // Base `point_card` aims slightly above horizontal (~ -10 deg). Adjust smoothly toward target elevation:
    const liftAdjust = clamp(0.48 - pitch * 0.62, 0.16, 0.88);
    const elbowBend = clamp(-0.32 - pitch * 0.24, -0.62, -0.06);
    upperAim = liftAdjust * dir;
    foreAim = elbowBend * dir;
  }

  return { headAim, upperAim, foreAim, leanAim, shiftAim };
}

function resolveTargets(
  beat: PuppetBeat,
  rig: PuppetRigSpec,
  placement?: StagePlacementContext,
): GestureTargets & { gazeAngle: number; headTilt: number; lean: number; stanceShift: number } {
  const base = GESTURE_PRESETS[beat.gesture] ?? GESTURE_PRESETS.rest;
  const dir = rig.sourceFacesRight ? -1 : 1;
  const ik = solveIkOffsets(beat, rig, placement);
  const farRotRaw =
    beat.farGesture && beat.farGesture !== "auto"
      ? FAR_GESTURE_ROT[beat.farGesture]
      : base.armFarUpperRot;

  return {
    ...base,
    torsoRot: base.torsoRot * dir + ik.leanAim,
    torsoDx: base.torsoDx * dir + ik.shiftAim,
    torsoDy: base.torsoDy,
    headRot: base.headRot * dir + ik.headAim,
    armNearUpperRot: beat.armNearUpperRot ?? ik.upperAim ?? base.armNearUpperRot * dir,
    armNearForearmRot: beat.armNearForearmRot ?? ik.foreAim ?? base.armNearForearmRot * dir,
    armFarUpperRot: beat.armFarUpperRot ?? farRotRaw * dir,
    armFarForearmRot: beat.armFarForearmRot ?? base.armFarForearmRot * dir,
    gazeAngle: clamp(beat.gaze ?? 0, -1, 1) * 0.08 * (-dir),
    headTilt: beat.headTilt ?? 0,
    lean: beat.lean ?? 0,
    stanceShift: (beat.stanceShift ?? 0) * (-dir),
  };
}

/**
 * Deterministic 2D layered cutout puppet pose solver v2:
 * - Target-aimed gaze & pointing IK (`lookAt` / `pointAt`)
 * - Coordinated two-arm acting (`armNear` + `armFar` overlapping follow-through)
 * - Stop-motion walking gait & lower-body weight shifts (`walkProgress`)
 * - Mood-preserving speech visemes (supports both atlas talk heads and cut-paper mouth overlays)
 */
export function solvePuppetPose(
  t: number,
  rig: PuppetRigSpec,
  beats: readonly PuppetBeat[],
  opts: {
    spanOrBeat: number | Pick<Beat, "start" | "end">;
    cues?: readonly CueSpan[];
    speakerId?: string;
    listenReaction?: boolean;
    seed?: number;
    tailMargin?: number;
    quantizeFps?: number;
    placement?: StagePlacementContext;
    walkProgress?: { active: boolean; u: number; distancePx: number };
  },
): PuppetSolvedPose {
  if (!beats.length) {
    throw Error("solvePuppetPose 需要至少一个 PuppetBeat");
  }
  const span =
    typeof opts.spanOrBeat === "number"
      ? Math.max(0.5, opts.spanOrBeat)
      : Math.max(0.5, opts.spanOrBeat.end - opts.spanOrBeat.start);
  const env = tailEnvelope(t, span, opts.tailMargin, 0.65);
  const sampleT =
    opts.quantizeFps && opts.quantizeFps > 0 && env > 0
      ? Math.floor(Math.max(0, t) * opts.quantizeFps) / opts.quantizeFps
      : t;
  const sorted = [...beats].sort((a, b) => a.at - b.at);

  let activeIdx = 0;
  for (let i = 0; i < sorted.length; i++) {
    if (sampleT >= sorted[i].at) activeIdx = i;
    else break;
  }
  const active = sorted[activeIdx];
  const prev = sorted[Math.max(0, activeIdx - 1)];

  const effSpeakerId = opts.speakerId ?? rig.actorId;
  const ownCues = filterCuesForSpeaker(opts.cues, effSpeakerId);
  const partnerCues =
    opts.listenReaction !== false ? filterPartnerCues(opts.cues, effSpeakerId) : [];

  const cad = actorCadence(sampleT, opts.spanOrBeat, {
    cues: ownCues,
    seed: opts.seed ?? 37,
    ampY: 0.9,
    ampRot: 0.0024,
    ampNod: 0.85,
    tailMargin: opts.tailMargin,
  });

  const localOwnCues = resolveShotCues(ownCues, opts.spanOrBeat);
  const localPartnerCues = resolveShotCues(partnerCues, opts.spanOrBeat);
  const inOwnCueSpeech = localOwnCues.some(
    (q) => sampleT >= q.start + 0.04 && sampleT <= q.end - 0.06,
  );
  const isSpeaking = active.speaking !== undefined ? active.speaking : inOwnCueSpeech;
  const isListening =
    !isSpeaking &&
    localPartnerCues.some((q) => sampleT >= q.start + 0.06 && sampleT <= q.end + 0.14);

  let listenHeadNod = 0;
  let listenTorsoDy = 0;
  if (isListening && env > 0.35) {
    const dir = rig.sourceFacesRight ? -1 : 1;
    for (let i = 0; i < localPartnerCues.length; i++) {
      const pq = localPartnerCues[i];
      if (pq.end - pq.start < 0.45) continue;
      const ackAt = Math.max(pq.start + 0.32, pq.end - 0.28);
      const ackDt = sampleT - ackAt;
      if (ackDt >= 0 && ackDt <= 0.34) {
        const pulse = Math.sin(Math.PI * clamp(ackDt / 0.34));
        listenHeadNod += pulse * 0.012 * (-dir) * env;
        listenTorsoDy += pulse * 0.65 * env;
      }
    }
  }

  const curT = resolveTargets(active, rig, opts.placement);
  const prevT = resolveTargets(prev, rig, opts.placement);

  const dur = Math.max(0.2, active.transition ?? 0.55);
  const dt = Math.max(0, sampleT - active.at);
  const hasPrevTransition = activeIdx > 0;

  // Overlapping action delays: head leads -> torso leans -> near upper arm -> near forearm & far arm settle
  const uHead = hasPrevTransition ? delayedEase(dt, dur, 0.0) : 1;
  const uTorso = hasPrevTransition ? delayedEase(dt, dur, 0.06) : 1;
  const uUpper = hasPrevTransition ? delayedEase(dt, dur, 0.11) : 1;
  const uFar = hasPrevTransition ? delayedEase(dt, dur, 0.15) : 1;
  const uFore = hasPrevTransition ? delayedEase(dt, dur, 0.18) : 1;
  const inTransition = hasPrevTransition && dt < dur + 0.2;

  // Stepping locomotion stride solver (tactile on-twos papercut gait)
  let lowerBodyX = mix(prevT.stanceShift * 0.35, curT.stanceShift * 0.35, uTorso);
  let lowerBodyY = 0;
  let lowerBodyRot = 0;
  let strideLift01 = 0;
  let walkArmSwing = 0;
  let walkTorsoBob = 0;
  if (opts.walkProgress?.active && opts.walkProgress.u < 0.995) {
    const wu = opts.walkProgress.u;
    const damp = Math.sin(wu * Math.PI);
    const steps = Math.max(2, Math.min(5, Math.round(Math.abs(opts.walkProgress.distancePx) / 48)));
    const phaseAngle = wu * steps * Math.PI;
    strideLift01 = Math.abs(Math.sin(phaseAngle)) * damp;
    lowerBodyY = -strideLift01 * 11.5;
    lowerBodyRot = Math.sin(phaseAngle) * 0.048 * damp;
    walkTorsoBob = -strideLift01 * 5.5;
    walkArmSwing = Math.sin(phaseAngle) * 0.16 * damp;
  }

  const torsoRot =
    mix(prevT.torsoRot + prevT.lean, curT.torsoRot + curT.lean, uTorso) +
    cad.rotation * 0.7 -
    lowerBodyRot * 0.45;
  const torsoX =
    mix(prevT.torsoDx + prevT.stanceShift, curT.torsoDx + curT.stanceShift, uTorso) + cad.dx * 0.6;
  const torsoY =
    mix(prevT.torsoDy, curT.torsoDy, uTorso) + cad.dy * 0.8 + walkTorsoBob + listenTorsoDy;

  const headRot =
    mix(
      prevT.headRot + prevT.gazeAngle + prevT.headTilt,
      curT.headRot + curT.gazeAngle + curT.headTilt,
      uHead,
    ) +
    cad.nod * 0.009 * env +
    listenHeadNod;

  const armNearUpperRot =
    mix(prevT.armNearUpperRot, curT.armNearUpperRot, uUpper) +
    cad.rotation * 0.85 +
    walkArmSwing;
  const armNearForearmRot =
    mix(prevT.armNearForearmRot, curT.armNearForearmRot, uFore) - cad.rotation * 0.6;

  const armFarUpperRot =
    mix(prevT.armFarUpperRot, curT.armFarUpperRot, uFar) -
    cad.rotation * 0.22 -
    walkArmSwing * 0.85;
  const armFarForearmRot =
    mix(prevT.armFarForearmRot, curT.armFarForearmRot, uFore) + cad.rotation * 0.16;

  const nearVariant = uFore >= 0.35 ? curT.nearVariant : prevT.nearVariant;
  const forearmNearPart = resolveNearVariantPart(rig, nearVariant);
  const forearmFarPart = rig.forearmFarVariants?.rest ?? "arm_far_forearm";

  let shiftBlink = false;
  if (env > 0.35 && activeIdx > 0 && active.blinkOnShift) {
    if (dt >= 0.02 && dt <= 0.145) {
      shiftBlink = true;
    }
  }
  const mood: PuppetMood = uHead >= 0.35 ? (active.mood ?? "neutral") : (prev.mood ?? "neutral");
  const isBlinking = env > 0.35 && (shiftBlink || (mood !== "warm" && mood !== "shock" && mood !== "deadpan" && cad.blink01 > 0.55));
  const moodPart = resolveMoodPart(rig, mood);
  const expressionOverlayMood =
    DRAMATIC_OVERLAY_MOODS.includes(mood) && !hasDedicatedMoodPart(rig, mood)
      ? mood
      : undefined;
  let headPart = isBlinking ? rig.expressions.blink : moodPart;
  const supportsOverlayMouth = Boolean(
    rig.mouthOverlay ||
      (!rig.mouthVisemes && rig.imageId.includes("papercut_fullbody")),
  );
  const supportsVisemes = Boolean(rig.mouthVisemes || supportsOverlayMouth);
  let viseme: PuppetMouthViseme | undefined = supportsVisemes ? "closed" : undefined;
  let drawOverlayViseme = false;

  if (supportsVisemes) {
    if (!isBlinking && env > 0.35 && isSpeaking) {
      const cycle: readonly PuppetMouthViseme[] = [
        "softOpen",
        "midOpen",
        "midOpen",
        "softOpen",
        "closed",
        "softOpen",
        "midOpen",
      ];
      const seedOffset = Math.abs(Math.trunc(opts.seed ?? 37)) % cycle.length;
      const step = Math.floor(Math.max(0, sampleT) * 4.6) + seedOffset;
      viseme = cycle[((step % cycle.length) + cycle.length) % cycle.length];

      if (viseme !== "closed") {
        const candidate = !rig.mouthOverlay ? rig.mouthVisemes?.[viseme] : undefined;
        if (candidate && rig.parts[candidate]) {
          headPart = candidate;
        } else if (supportsOverlayMouth) {
          drawOverlayViseme = true;
        }
      }
    }
  }

  return {
    mood,
    gesture: active.gesture,
    headPart,
    forearmNearPart,
    forearmFarPart,
    isBlinking,
    isSpeaking,
    isListening,
    viseme,
    drawOverlayViseme,
    ...(expressionOverlayMood ? { expressionOverlayMood } : {}),
    lowerBodyX,
    lowerBodyY,
    lowerBodyRot,
    strideLift01,
    torsoX,
    torsoY,
    torsoRot,
    headRot,
    armNearUpperRot,
    armNearForearmRot,
    armFarUpperRot,
    armFarForearmRot,
    envelope: env,
    inTransition,
    transitionProgress: uFore,
    activeEvent: active.event ?? `puppet_${active.gesture}`,
  };
}

function drawPart(stage: Stage, image: HTMLImageElement, part: PuppetPartRect | undefined, extraScale = 1) {
  if (!part) return;
  const g = stage.g;
  g.save();
  if (part.baseRot) g.rotate(part.baseRot);
  if (extraScale !== 1) g.scale(extraScale, extraScale);
  g.drawImage(
    image,
    part.x,
    part.y,
    part.w,
    part.h,
    -part.w * part.pivotX,
    -part.h * part.pivotY,
    part.w,
    part.h,
  );
  g.restore();
}

/**
 * Resolve calibrated cut-paper mouth overlay anchor in head-part pixel coordinates
 * so full-body 2D papercut host rigs articulate crisp layered paper mouth visemes
 * even during `warm` and `focus` expressions.
 */
function resolveMouthOverlay(rig: PuppetRigSpec, headPartRect: PuppetPartRect): Required<PuppetMouthOverlaySpec> {
  const custom = rig.mouthOverlay;
  const widePortraitHead = headPartRect.w >= 410;
  // Pixel-calibrated against wide-head (419x469: painted smile x=[236..314], y=[330..353] -> center (277, 342))
  // and compact-head (393x430) full-body papercut host atlases so the skin-tone mask completely covers
  // the static painted closed smile without producing an off-corner flickering dot.
  const normX = custom?.anchorX !== undefined
    ? (custom.anchorX <= 1.5 ? custom.anchorX : custom.anchorX / headPartRect.w)
    : (widePortraitHead ? 0.661 : 0.606);
  const normY = custom?.anchorY !== undefined
    ? (custom.anchorY <= 1.5 ? custom.anchorY : custom.anchorY / headPartRect.h)
    : (widePortraitHead ? 0.731 : 0.742);
  return {
    anchorX: (normX - headPartRect.pivotX) * headPartRect.w,
    anchorY: (normY - headPartRect.pivotY) * headPartRect.h,
    radiusX: custom?.radiusX ?? (widePortraitHead ? 17.5 : 15.5),
    radiusY: custom?.radiusY ?? (widePortraitHead ? 11.5 : 10.5),
    maskRadiusX: custom?.maskRadiusX ?? (widePortraitHead ? 43.5 : 38.0),
    maskRadiusY: custom?.maskRadiusY ?? (widePortraitHead ? 16.5 : 15.0),
    maskOffsetY: custom?.maskOffsetY ?? -1.5,
    skinColor: custom?.skinColor ?? (widePortraitHead ? "#fcbd87" : "#f4be93"),
    lipColor: custom?.lipColor ?? "#cc6b58",
    cavityColor: custom?.cavityColor ?? "#7c3027",
    tongueColor: custom?.tongueColor ?? "#e48774",
  };
}

function drawLayeredPaperViseme(
  stage: Stage,
  rig: PuppetRigSpec,
  headPartRect: PuppetPartRect | undefined,
  viseme: PuppetMouthViseme,
  headScale: number,
) {
  if (!headPartRect || viseme === "closed") return;
  const spec = resolveMouthOverlay(rig, headPartRect);
  const openScale = viseme === "midOpen" ? 1.0 : 0.66;
  const rx = spec.radiusX * (viseme === "midOpen" ? 1.02 : 0.86);
  const ry = Math.max(4.6, spec.radiusY * openScale);

  const g = stage.g;
  g.save();
  if (headScale !== 1) g.scale(headScale, headScale);
  g.translate(spec.anchorX, spec.anchorY);
  g.shadowColor = "transparent";

  // Full-width skin-tone paper patch cleanly masking the entire painted closed smile arc underneath
  g.fillStyle = spec.skinColor;
  g.beginPath();
  g.ellipse(
    0,
    spec.maskOffsetY,
    Math.max(spec.maskRadiusX, rx * 1.45),
    Math.max(spec.maskRadiusY, ry * 1.2),
    -0.02,
    0,
    Math.PI * 2,
  );
  g.fill();

  // Outer warm terracotta cut-paper lip rim
  g.fillStyle = spec.lipColor;
  g.beginPath();
  g.ellipse(0, 0.8, rx + 2.4, ry + 2.1, -0.02, 0, Math.PI * 2);
  g.fill();

  // Inner warm-terracotta cardstock mouth cavity
  g.fillStyle = spec.cavityColor;
  g.beginPath();
  g.ellipse(0, 1.1, rx, ry, -0.02, 0, Math.PI * 2);
  g.fill();

  // Lower warm coral tongue paper crescent (visible on both softOpen & midOpen so cavity never reads as a black dot)
  g.save();
  g.beginPath();
  g.ellipse(0, 1.1, rx, ry, -0.02, 0, Math.PI * 2);
  g.clip();
  g.fillStyle = spec.tongueColor;
  g.beginPath();
  g.ellipse(1.2, 1.1 + ry * 0.68, rx * 0.78, ry * 0.64, 0, 0, Math.PI * 2);
  g.fill();
  g.restore();
  g.restore();
}

/**
 * Deterministic cut-paper comedic/dramatic mood overlay (brows + comic sweat/accent lines)
 * used ONLY when a puppet rig lacks a dedicated PNG atlas frame for `shock`, `deadpan`,
 * `smirk`, or `sigh`.
 */
function drawMoodExpressionOverlay(
  stage: Stage,
  rig: PuppetRigSpec,
  headPartRect: PuppetPartRect | undefined,
  mood: PuppetMood,
  headScale: number,
  suppressInlineFx = false,
) {
  if (!headPartRect || !DRAMATIC_OVERLAY_MOODS.includes(mood)) return;
  const expr = rig.expressionOverlay;
  let anchorX: number;
  let eyeY: number;
  let browY: number;
  let eyeSpan: number;
  let browW: number;
  let browMaskW: number;
  let browMaskH: number;
  let skinColor: string;
  if (expr) {
    const toLocalX = (v: number | undefined, fallbackNorm: number) => {
      const n = v !== undefined ? (v <= 1.5 ? v : v / headPartRect.w) : fallbackNorm;
      return (n - headPartRect.pivotX) * headPartRect.w;
    };
    const toLocalY = (v: number | undefined, fallbackNorm: number) => {
      const n = v !== undefined ? (v <= 1.5 ? v : v / headPartRect.h) : fallbackNorm;
      return (n - headPartRect.pivotY) * headPartRect.h;
    };
    const toSpan = (v: number | undefined, fallbackPx: number) =>
      v !== undefined ? (v <= 1.5 ? v * headPartRect.w : v) : fallbackPx;
    const baseSpec = resolveMouthOverlay(rig, headPartRect);
    anchorX = expr.anchorX !== undefined ? toLocalX(expr.anchorX, 0.5) : baseSpec.anchorX;
    eyeY = expr.eyeY !== undefined ? toLocalY(expr.eyeY, 0.56) : baseSpec.anchorY - headPartRect.h * 0.145;
    browY = expr.browY !== undefined ? toLocalY(expr.browY, 0.48) : eyeY - headPartRect.h * 0.068;
    eyeSpan = toSpan(expr.eyeSpan, headPartRect.w * 0.115);
    browW = toSpan(expr.browWidth, headPartRect.w * 0.088);
    browMaskW = expr.browMaskWidth !== undefined ? toSpan(expr.browMaskWidth, browW * 1.65) : browW * 1.55;
    browMaskH = expr.browMaskHeight ?? 26;
    skinColor = expr.skinColor ?? baseSpec.skinColor;
  } else {
    const spec = resolveMouthOverlay(rig, headPartRect);
    anchorX = spec.anchorX;
    eyeY = spec.anchorY - headPartRect.h * 0.145;
    browY = eyeY - headPartRect.h * 0.068;
    eyeSpan = headPartRect.w * 0.115;
    browW = headPartRect.w * 0.088;
    browMaskW = browW * 1.55;
    browMaskH = 26;
    skinColor = spec.skinColor;
  }
  const ink = "#3a251a";
  const g = stage.g;

  g.save();
  if (headScale !== 1) g.scale(headScale, headScale);
  g.translate(anchorX, 0);
  g.shadowColor = "transparent";
  g.lineCap = "round";
  g.lineJoin = "round";

  if (expr && (expr.maskBrows ?? true)) {
    const maskW = browMaskW;
    const maskH = browMaskH;
    g.fillStyle = skinColor;
    for (const bx of [-eyeSpan, eyeSpan]) {
      const mx = bx - maskW * 0.5;
      const my = browY - maskH * 0.5;
      const rr = Math.min(7, maskH * 0.5);
      g.beginPath();
      g.moveTo(mx + rr, my);
      g.arcTo(mx + maskW, my, mx + maskW, my + maskH, rr);
      g.arcTo(mx + maskW, my + maskH, mx, my + maskH, rr);
      g.arcTo(mx, my + maskH, mx, my, rr);
      g.arcTo(mx, my, mx + maskW, my, rr);
      g.closePath();
      g.fill();
    }
  }

  if (mood === "shock") {
    // Raised startled papercut eyebrows + optional vermilion shock rays beside brow
    g.strokeStyle = ink;
    g.lineWidth = Math.max(4.5, headPartRect.w * 0.017);
    g.beginPath();
    g.moveTo(-eyeSpan - browW * 0.55, browY - 12);
    g.quadraticCurveTo(-eyeSpan, browY - 29, -eyeSpan + browW * 0.52, browY - 14);
    g.stroke();
    g.beginPath();
    g.moveTo(eyeSpan - browW * 0.52, browY - 14);
    g.quadraticCurveTo(eyeSpan, browY - 29, eyeSpan + browW * 0.55, browY - 12);
    g.stroke();

    if (!suppressInlineFx) {
      // Cream backing halo ticks tucked cleanly near temple edge
      const haloX = eyeSpan + browW * 0.52;
      const haloY = browY - 12;
      for (let i = 0; i < 3; i++) {
        const ang = -0.68 + i * 0.4;
        g.strokeStyle = "#f7ebd1";
        g.lineWidth = 5.5;
        g.beginPath();
        g.moveTo(haloX + Math.cos(ang) * 7, haloY + Math.sin(ang) * 7);
        g.lineTo(haloX + Math.cos(ang) * 18, haloY + Math.sin(ang) * 18);
        g.stroke();
        g.strokeStyle = "#c94635";
        g.lineWidth = 2.8;
        g.beginPath();
        g.moveTo(haloX + Math.cos(ang) * 7, haloY + Math.sin(ang) * 7);
        g.lineTo(haloX + Math.cos(ang) * 17, haloY + Math.sin(ang) * 17);
        g.stroke();
      }
    }
  } else if (mood === "deadpan") {
    // Heavy flat deadpan half-lid cardstock bars + level brows (classic dry stand-up eye roll)
    g.fillStyle = skinColor;
    g.beginPath();
    g.rect(-eyeSpan - browW * 0.65, eyeY - 13, browW * 1.3, 13);
    g.rect(eyeSpan - browW * 0.65, eyeY - 13, browW * 1.3, 13);
    g.fill();

    g.strokeStyle = ink;
    g.lineWidth = Math.max(4.5, headPartRect.w * 0.017);
    g.beginPath();
    g.moveTo(-eyeSpan - browW * 0.58, eyeY);
    g.lineTo(-eyeSpan + browW * 0.58, eyeY);
    g.moveTo(eyeSpan - browW * 0.58, eyeY);
    g.lineTo(eyeSpan + browW * 0.58, eyeY);
    g.stroke();

    g.lineWidth = Math.max(4.2, headPartRect.w * 0.015);
    g.beginPath();
    g.moveTo(-eyeSpan - browW * 0.55, browY + 3);
    g.lineTo(-eyeSpan + browW * 0.55, browY + 2);
    g.moveTo(eyeSpan - browW * 0.55, browY + 2);
    g.lineTo(eyeSpan + browW * 0.55, browY + 3);
    g.stroke();
  } else if (mood === "smirk") {
    // Asymmetric cocked eyebrow + subtle knowing lip tilt
    g.strokeStyle = ink;
    g.lineWidth = Math.max(4.2, headPartRect.w * 0.016);
    g.beginPath();
    g.moveTo(-eyeSpan - browW * 0.55, browY + 4);
    g.lineTo(-eyeSpan + browW * 0.5, browY + 2);
    g.stroke();
    g.beginPath();
    g.moveTo(eyeSpan - browW * 0.5, browY - 4);
    g.quadraticCurveTo(eyeSpan, browY - 22, eyeSpan + browW * 0.56, browY - 8);
    g.stroke();
  } else if (mood === "sigh") {
    // Sloped exasperated brows + crisp pale-blue cut-paper sweat drop on temple
    g.strokeStyle = ink;
    g.lineWidth = Math.max(4.2, headPartRect.w * 0.016);
    g.beginPath();
    g.moveTo(-eyeSpan - browW * 0.55, browY + 5);
    g.lineTo(-eyeSpan + browW * 0.52, browY - 6);
    g.moveTo(eyeSpan - browW * 0.52, browY - 6);
    g.lineTo(eyeSpan + browW * 0.55, browY + 5);
    g.stroke();

    if (!suppressInlineFx) {
      const sx = eyeSpan + browW * 0.62;
      const sy = browY - 4;
      g.save();
      g.translate(sx, sy);
      g.rotate(0.2);
      g.scale(0.72, 0.72);
      g.fillStyle = "#f7f3ea";
      g.beginPath();
      g.moveTo(0, -16);
      g.quadraticCurveTo(13, 4, 0, 16);
      g.quadraticCurveTo(-13, 4, 0, -16);
      g.closePath();
      g.fill();
      g.fillStyle = "#6ca8c7";
      g.beginPath();
      g.moveTo(0, -12);
      g.quadraticCurveTo(9, 4, 0, 12);
      g.quadraticCurveTo(-9, 4, 0, -12);
      g.closePath();
      g.fill();
      g.restore();
    }
  }

  g.restore();
}

export type PuppetLayerShadow = {
  blur: number;
  dx: number;
  dy: number;
  color: string;
};

export function drawPuppetRig(
  stage: Stage,
  t: number,
  opts: {
    rig: PuppetRigSpec;
    beats: readonly PuppetBeat[];
    x: number;
    y: number;
    /** Optional starting X for physical stepping walk-on locomotion */
    walkFromX?: number;
    walkDuration?: number;
    width: number;
    spanOrBeat: number | Pick<Beat, "start" | "end">;
    cues?: readonly CueSpan[];
    speakerId?: string;
    listenReaction?: boolean;
    seed?: number;
    facing?: "left" | "right";
    clipBottomY?: number;
    opacity?: number;
    lift?: number;
    tailMargin?: number;
    quantizeFps?: number;
    layerShadow?: PuppetLayerShadow;
    actorId?: string;
    suppressInlineMoodFx?: boolean;
    context?: Partial<ShotContext>;
  },
): PuppetSolvedPose & { x: number; y: number } {
  const walkDur = Math.max(0.35, opts.walkDuration ?? 1.05);
  const hasWalk = opts.walkFromX !== undefined && Math.abs(opts.walkFromX - opts.x) > 8;
  const walkU = hasWalk ? cosineEase(t / walkDur) : 1;
  const curX = hasWalk ? mix(opts.walkFromX!, opts.x, walkU) : opts.x;
  const facing =
    opts.facing ??
    (hasWalk && walkU < 0.85
      ? opts.x >= opts.walkFromX!
        ? "right"
        : "left"
      : curX <= stage.width * 0.54
        ? "right"
        : "left");

  const solved = solvePuppetPose(t, opts.rig, opts.beats, {
    spanOrBeat: opts.spanOrBeat,
    cues: opts.cues,
    speakerId: opts.speakerId ?? opts.actorId ?? opts.rig.actorId,
    listenReaction: opts.listenReaction,
    seed: opts.seed,
    tailMargin: opts.tailMargin,
    quantizeFps: opts.quantizeFps,
    placement: {
      actorX: curX,
      actorY: opts.y,
      width: opts.width,
      facing,
    },
    walkProgress: hasWalk
      ? { active: t < walkDur, u: walkU, distancePx: opts.x - opts.walkFromX! }
      : undefined,
  });

  const opacity = opts.opacity ?? 1;
  if (opacity <= 0.02) {
    return { ...solved, x: curX, y: opts.y };
  }

  const im = stage.images[opts.rig.imageId];
  if (!im) throw Error(`缺少 2D 纸偶图集 ${opts.rig.imageId}`);

  const scale = opts.width / Math.max(1, opts.rig.logicalWidth);
  const sourceFacesRight = opts.rig.sourceFacesRight ?? false;
  const flipX = sourceFacesRight !== (facing === "right") ? -1 : 1;

  const j = opts.rig.joints;
  const [ox, oy] = opts.rig.origin;
  const cb = opts.rig.contentBounds ?? [0, 0, opts.rig.logicalWidth, opts.rig.logicalHeight];

  const applyLayerShadow = (g: CanvasRenderingContext2D) => {
    if (opts.layerShadow) {
      g.shadowColor = opts.layerShadow.color;
      g.shadowBlur = opts.layerShadow.blur;
      g.shadowOffsetX = opts.layerShadow.dx * flipX;
      g.shadowOffsetY = opts.layerShadow.dy;
    } else {
      stage.shadow(0);
    }
  };

  const paintHierarchy = () => {
    const g = stage.g;
    g.save();
    g.translate(curX, opts.y);
    g.scale(flipX * scale, scale);
    g.globalAlpha *= opacity;

    applyLayerShadow(g);
    g.translate(-ox, -oy);

    // Grounded lower body with stepping stride & weight shift
    if (j.lowerBody && opts.rig.parts.lower_body) {
      g.save();
      g.translate(
        j.lowerBody.x + solved.lowerBodyX,
        j.lowerBody.y + solved.lowerBodyY,
      );
      g.rotate((j.lowerBody.restRot ?? 0) + solved.lowerBodyRot);
      drawPart(stage, im, opts.rig.parts.lower_body, j.lowerBody.scale ?? 1);
      g.restore();
    }

    // Torso group (parent of head + both arms)
    g.save();
    g.translate(j.torso.x + solved.torsoX, j.torso.y + solved.torsoY);
    g.rotate((j.torso.restRot ?? 0) + solved.torsoRot);

    // 1. Far arm hierarchy (behind torso; active secondary acting & counter-swing)
    g.save();
    g.translate(j.armFarUpper.x - j.torso.x, j.armFarUpper.y - j.torso.y);
    g.rotate((j.armFarUpper.restRot ?? 0) + solved.armFarUpperRot);
    if (opts.rig.parts.arm_far_arm && (!j.armFarForearm || !opts.rig.parts[solved.forearmFarPart])) {
      drawPart(stage, im, opts.rig.parts.arm_far_arm, j.armFarUpper.scale ?? 1);
    } else {
      drawPart(stage, im, opts.rig.parts.arm_far_upper, j.armFarUpper.scale ?? 1);
      if (j.armFarForearm && opts.rig.parts[solved.forearmFarPart]) {
        g.save();
        g.translate(j.armFarForearm.x - j.armFarUpper.x, j.armFarForearm.y - j.armFarUpper.y);
        g.rotate((j.armFarForearm.restRot ?? 0) + solved.armFarForearmRot);
        drawPart(stage, im, opts.rig.parts[solved.forearmFarPart], j.armFarForearm.scale ?? 1);
        g.restore();
      }
    }
    g.restore();

    // 2. Torso core
    drawPart(stage, im, opts.rig.parts.torso, j.torso.scale ?? 1);

    // 3. Head hierarchy (child of torso) + expressive layered mouth viseme
    const chosenHeadRect =
      opts.rig.parts[solved.headPart] ?? opts.rig.parts[opts.rig.expressions.neutral];
    g.save();
    g.translate(j.head.x - j.torso.x, j.head.y - j.torso.y);
    g.rotate((j.head.restRot ?? 0) + solved.headRot);
    drawPart(stage, im, chosenHeadRect, j.head.scale ?? 1);
    if (solved.expressionOverlayMood && !solved.isBlinking) {
      drawMoodExpressionOverlay(
        stage,
        opts.rig,
        chosenHeadRect,
        solved.expressionOverlayMood,
        j.head.scale ?? 1,
        Boolean(opts.suppressInlineMoodFx),
      );
    }
    if (solved.drawOverlayViseme && solved.viseme) {
      drawLayeredPaperViseme(stage, opts.rig, chosenHeadRect, solved.viseme, j.head.scale ?? 1);
    }
    g.restore();

    // 4. Near arm hierarchy (in front of torso; IK-aimed pointing / open palm)
    g.save();
    g.translate(j.armNearUpper.x - j.torso.x, j.armNearUpper.y - j.torso.y);
    g.rotate((j.armNearUpper.restRot ?? 0) + solved.armNearUpperRot);
    drawPart(stage, im, opts.rig.parts.arm_near_upper, j.armNearUpper.scale ?? 1);
    g.save();
    g.translate(j.armNearForearm.x - j.armNearUpper.x, j.armNearForearm.y - j.armNearUpper.y);
    g.rotate((j.armNearForearm.restRot ?? 0) + solved.armNearForearmRot);
    drawPart(stage, im, opts.rig.parts[solved.forearmNearPart], j.armNearForearm.scale ?? 1);
    g.restore();
    g.restore();

    g.restore(); // end torso

    stage.bounds({
      x: cb[0],
      y: cb[1],
      w: Math.max(1, cb[2] - cb[0]),
      h: Math.max(1, cb[3] - cb[1]),
      name: opts.rig.imageId,
    });
    g.restore();
  };

  if (opts.clipBottomY !== undefined) {
    const clipTop = -200;
    const clipRect = {
      x: 0,
      y: clipTop,
      w: stage.width,
      h: Math.max(1, opts.clipBottomY - clipTop),
    };
    stage.clip(
      () => {
        stage.g.beginPath();
        stage.g.rect(clipRect.x, clipRect.y, clipRect.w, clipRect.h);
      },
      clipRect,
      paintHierarchy,
    );
  } else {
    paintHierarchy();
  }

  recordActorState(
    opts.context,
    opts.actorId ?? opts.rig.actorId,
    opts.rig.imageId,
    `${solved.mood}:${solved.gesture}`,
    solved.activeEvent,
    t,
    solved.inTransition ? solved.transitionProgress : 1,
  );

  return { ...solved, x: curX, y: opts.y };
}
