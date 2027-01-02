import type { Stage } from "./stage";
import type { Beat, Point, ShotContext } from "./types";
import { actorCadence, filterCuesForSpeaker, filterPartnerCues, recordActorState, resolveShotCues, type CueSpan } from "./cueHelpers";
import { clamp, mix } from "./motion";

export type PuppetMouthViseme = "closed" | "softOpen" | "midOpen";
export type PuppetPartRect = { x: number; y: number; w: number; h: number; pivotX: number; pivotY: number; baseRot?: number };
export type PuppetJointSpec = { x: number; y: number; scale?: number; restRot?: number };
export type PuppetMood = "neutral" | "focus" | "warm" | "shock" | "deadpan" | "smirk" | "sigh";
export type PuppetGesture = "rest" | "read_down" | "open_palm" | "point_card" | "remind" | "empathy" | "gavel_strike" | "fan_point" | "shrug" | "facepalm" | "mic_lean";
export type PuppetFarGesture = "auto" | "rest_down" | "open_assist" | "present_both" | "counter_balance";
export type PuppetExpressionOverlaySpec = {
  anchorX?: number; eyeY?: number; browY?: number; eyeSpan?: number;
  browWidth?: number; browMaskWidth?: number; browMaskHeight?: number; skinColor?: string; maskBrows?: boolean;
};
export type PuppetMouthOverlaySpec = {
  anchorX: number; anchorY: number; radiusX?: number; radiusY?: number; maskRadiusX?: number; maskRadiusY?: number;
  maskOffsetY?: number; skinColor?: string; lipColor?: string; cavityColor?: string; tongueColor?: string;
};
export type PuppetRigSpec = {
  version: number; actorId: string; imageId: string; logicalWidth: number; logicalHeight: number;
  origin: readonly [number, number]; sourceFacesRight?: boolean; contentBounds?: readonly [number, number, number, number];
  parts: Record<string, PuppetPartRect>;
  joints: {
    lowerBody?: PuppetJointSpec; torso: PuppetJointSpec; head: PuppetJointSpec;
    armNearUpper: PuppetJointSpec; armNearForearm: PuppetJointSpec; armFarUpper: PuppetJointSpec; armFarForearm?: PuppetJointSpec;
  };
  expressions: { neutral: string; blink: string; focus?: string; warm?: string; shock?: string; deadpan?: string; smirk?: string; sigh?: string };
  mouthVisemes?: { closed: string; softOpen: string; midOpen: string };
  mouthOverlay?: PuppetMouthOverlaySpec;
  expressionOverlay?: PuppetExpressionOverlaySpec;
  forearmNearVariants: { rest: string; open_palm?: string; remind?: string; point_card?: string; empathy?: string };
  forearmFarVariants?: { rest: string };
};
export type PuppetBeat = {
  at: number; mood?: PuppetMood; gesture: PuppetGesture; farGesture?: PuppetFarGesture; gaze?: number;
  lookAt?: Point; pointAt?: Point; headTilt?: number; lean?: number; stanceShift?: number;
  armNearUpperRot?: number; armNearForearmRot?: number; armFarUpperRot?: number; armFarForearmRot?: number;
  transition?: number; blinkOnShift?: boolean; speaking?: boolean; event?: string;
};
export type PuppetSolvedPose = {
  mood: PuppetMood; gesture: PuppetGesture; headPart: string; forearmNearPart: string; forearmFarPart: string;
  isBlinking: boolean; isSpeaking: boolean; isListening: boolean; viseme?: PuppetMouthViseme;
  drawOverlayViseme: boolean; expressionOverlayMood?: PuppetMood;
  lowerBodyX: number; lowerBodyY: number; lowerBodyRot: number; strideLift01: number;
  torsoX: number; torsoY: number; torsoRot: number; headRot: number;
  armNearUpperRot: number; armNearForearmRot: number; armFarUpperRot: number; armFarForearmRot: number;
  envelope: number; inTransition: boolean; transitionProgress: number; activeEvent: string;
};
export type PuppetLayerShadow = { blur: number; dx: number; dy: number; color: string };

type GestureTargets = {
  torsoRot: number; torsoDx: number; torsoDy: number; headRot: number;
  armNearUpperRot: number; armNearForearmRot: number; armFarUpperRot: number; armFarForearmRot: number;
  nearVariant: keyof PuppetRigSpec["forearmNearVariants"];
};

// Tuple format: [torsoRot, torsoDx, torsoDy, headRot, nearUp, nearFore, farUp, farFore, nearVariant]
const GESTURE_TABLE: Record<PuppetGesture, [number, number, number, number, number, number, number, number, GestureTargets["nearVariant"]]> = {
  rest: [0, 0, 0, 0, 0.05, -0.08, -0.26, 0.06, "rest"],
  read_down: [-0.035, -3, 2.5, -0.15, 0.14, -0.14, -0.22, 0.05, "rest"],
  open_palm: [-0.032, -3.5, -1.2, -0.03, 0.56, -0.22, 0.12, 0.04, "open_palm"],
  point_card: [-0.045, -5.5, -1.5, -0.045, 0.46, -0.32, -0.18, 0.04, "point_card"],
  remind: [-0.035, -2.5, -2, -0.025, 0.42, -0.2, -0.14, 0.03, "remind"],
  empathy: [-0.025, -2.5, 1, 0.035, 0.24, -0.44, 0.08, -0.05, "empathy"],
  gavel_strike: [0.055, 3.5, 4.5, 0.04, 0.62, 0.22, -0.18, 0.08, "remind"],
  fan_point: [-0.04, -4.0, -1.6, -0.035, 0.52, -0.14, 0.10, 0.06, "point_card"],
  shrug: [-0.012, 0, -3.2, 0.075, 0.44, -0.48, 0.34, -0.22, "open_palm"],
  facepalm: [0.045, 2.0, 3.8, 0.14, 0.86, -0.96, -0.22, 0.08, "empathy"],
  mic_lean: [0.068, 4.5, 2.2, -0.04, 0.36, -0.26, -0.12, 0.04, "remind"],
};
const FAR_GESTURE_ROT: Record<Exclude<PuppetFarGesture, "auto">, number> = {
  rest_down: -0.28, open_assist: 0.14, present_both: 0.28, counter_balance: -0.16,
};
const DRAMATIC_OVERLAY_MOODS: readonly PuppetMood[] = ["shock", "deadpan", "smirk", "sigh"];
const MOOD_FALLBACKS: Record<PuppetMood, readonly (keyof PuppetRigSpec["expressions"])[]> = {
  neutral: ["neutral"], focus: ["focus", "neutral"], warm: ["warm", "neutral"],
  shock: ["shock", "focus", "neutral"], deadpan: ["deadpan", "neutral"],
  smirk: ["smirk", "warm", "neutral"], sigh: ["sigh", "focus", "neutral"],
};
const cosineEase = (u: number) => 0.5 - 0.5 * Math.cos(clamp(u, 0, 1) * Math.PI);
const delayedEase = (dt: number, dur: number, delay: number) => dt <= delay ? 0 : cosineEase((dt - delay) / Math.max(0.08, dur));

function tailEnvelope(t: number, span: number, tailMargin?: number, fadeWindow = 0.65): number {
  const settleBefore = Math.max(0, span - Math.max(tailMargin ?? 1.65, span * 0.16));
  if (t >= settleBefore) return 0;
  const fw = Math.max(0.05, fadeWindow);
  if (t > settleBefore - fw) {
    const u = clamp((t - (settleBefore - fw)) / fw, 0, 1);
    return 1 - u * u * (3 - 2 * u);
  }
  return 1;
}

const hasDedicatedMoodPart = (rig: PuppetRigSpec, mood: PuppetMood) =>
  !DRAMATIC_OVERLAY_MOODS.includes(mood) || Boolean(rig.expressions[mood] && rig.parts[rig.expressions[mood]!]);

function resolveMoodPart(rig: PuppetRigSpec, mood: PuppetMood): string {
  for (const k of MOOD_FALLBACKS[mood]) {
    const p = rig.expressions[k];
    if (p && rig.parts[p]) return p;
  }
  return rig.expressions.neutral;
}

function resolveNearVariantPart(rig: PuppetRigSpec, variant: GestureTargets["nearVariant"]): string {
  const direct = rig.forearmNearVariants[variant];
  if (direct && rig.parts[direct]) return direct;
  const fb = variant === "point_card" ? rig.forearmNearVariants.remind : variant === "empathy" ? rig.forearmNearVariants.open_palm : undefined;
  return (fb && rig.parts[fb]) ? fb : rig.forearmNearVariants.rest;
}

type StagePlacementContext = { actorX: number; actorY: number; width: number; facing: "left" | "right" };

function solveIkOffsets(beat: PuppetBeat, rig: PuppetRigSpec, pl?: StagePlacementContext) {
  if (!pl) return { headAim: 0, upperAim: undefined as number | undefined, foreAim: undefined as number | undefined, leanAim: 0, shiftAim: 0 };
  const dir = rig.sourceFacesRight ? -1 : 1;
  const fs = pl.facing === "right" ? 1 : -1;
  const scale = pl.width / Math.max(1, rig.logicalWidth);
  const [ox, oy] = rig.origin;
  const xSign = rig.sourceFacesRight ? fs : -fs;
  const hwx = pl.actorX + (rig.joints.head.x - ox) * scale * xSign;
  const hwy = pl.actorY + (rig.joints.head.y - oy) * scale;
  const swx = pl.actorX + (rig.joints.armNearUpper.x - ox) * scale * xSign;
  const swy = pl.actorY + (rig.joints.armNearUpper.y - oy) * scale;
  let headAim = 0, leanAim = 0, shiftAim = 0, upperAim: number | undefined, foreAim: number | undefined;
  const gz = beat.lookAt ?? beat.pointAt;
  if (gz) {
    const dx = (gz.x - hwx) * fs, dy = gz.y - hwy;
    if (dx > 20 || Math.abs(dy) > 15) {
      const pitch = Math.atan2(dy, Math.max(90, Math.abs(dx)));
      headAim = clamp(-pitch * 0.52, -0.22, 0.24) * dir;
      leanAim = clamp(-0.025 - pitch * 0.04, -0.07, 0.04) * dir;
      shiftAim = clamp((dx / 420) * -6, -9, 4) * dir;
    }
  }
  if (beat.pointAt) {
    const pitch = Math.atan2(beat.pointAt.y - swy, Math.max(85, Math.abs((beat.pointAt.x - swx) * fs)));
    upperAim = clamp(0.48 - pitch * 0.62, 0.16, 0.88) * dir;
    foreAim = clamp(-0.32 - pitch * 0.24, -0.62, -0.06) * dir;
  }
  return { headAim, upperAim, foreAim, leanAim, shiftAim };
}

function resolveTargets(beat: PuppetBeat, rig: PuppetRigSpec, pl?: StagePlacementContext) {
  const [tr, tdx, tdy, hr, nu, nf, fu, ff, nv] = GESTURE_TABLE[beat.gesture] ?? GESTURE_TABLE.rest;
  const dir = rig.sourceFacesRight ? -1 : 1;
  const ik = solveIkOffsets(beat, rig, pl);
  const farRaw = beat.farGesture && beat.farGesture !== "auto" ? FAR_GESTURE_ROT[beat.farGesture] : fu;
  return {
    torsoRot: tr * dir + ik.leanAim, torsoDx: tdx * dir + ik.shiftAim, torsoDy: tdy, headRot: hr * dir + ik.headAim,
    armNearUpperRot: beat.armNearUpperRot ?? ik.upperAim ?? nu * dir,
    armNearForearmRot: beat.armNearForearmRot ?? ik.foreAim ?? nf * dir,
    armFarUpperRot: beat.armFarUpperRot ?? farRaw * dir,
    armFarForearmRot: beat.armFarForearmRot ?? ff * dir,
    nearVariant: nv, gazeAngle: clamp(beat.gaze ?? 0, -1, 1) * 0.08 * (-dir),
    headTilt: beat.headTilt ?? 0, lean: beat.lean ?? 0, stanceShift: (beat.stanceShift ?? 0) * (-dir),
  };
}

/** Deterministic 2D layered cutout puppet pose solver v2 (IK, overlapping follow-through, gait, visemes). */
export function solvePuppetPose(
  t: number, rig: PuppetRigSpec, beats: readonly PuppetBeat[],
  opts: {
    spanOrBeat: number | Pick<Beat, "start" | "end">; cues?: readonly CueSpan[]; speakerId?: string;
    listenReaction?: boolean; seed?: number; tailMargin?: number; quantizeFps?: number;
    placement?: StagePlacementContext; walkProgress?: { active: boolean; u: number; distancePx: number };
  },
): PuppetSolvedPose {
  if (!beats.length) throw Error("solvePuppetPose 需要至少一个 PuppetBeat");
  const span = typeof opts.spanOrBeat === "number" ? Math.max(0.5, opts.spanOrBeat) : Math.max(0.5, opts.spanOrBeat.end - opts.spanOrBeat.start);
  const env = tailEnvelope(t, span, opts.tailMargin, 0.65);
  const sampleT = opts.quantizeFps && opts.quantizeFps > 0 && env > 0 ? Math.floor(Math.max(0, t) * opts.quantizeFps) / opts.quantizeFps : t;
  const sorted = [...beats].sort((a, b) => a.at - b.at);
  let activeIdx = 0;
  for (let i = 0; i < sorted.length; i++) if (sampleT >= sorted[i].at) activeIdx = i; else break;
  const active = sorted[activeIdx], prev = sorted[Math.max(0, activeIdx - 1)];
  const effSpeakerId = opts.speakerId ?? rig.actorId;
  const ownCues = filterCuesForSpeaker(opts.cues, effSpeakerId);
  const partnerCues = opts.listenReaction !== false ? filterPartnerCues(opts.cues, effSpeakerId) : [];
  const cad = actorCadence(sampleT, opts.spanOrBeat, { cues: ownCues, seed: opts.seed ?? 37, ampY: 0.9, ampRot: 0.0024, ampNod: 0.85, tailMargin: opts.tailMargin });
  const localOwn = resolveShotCues(ownCues, opts.spanOrBeat);
  const localPartner = resolveShotCues(partnerCues, opts.spanOrBeat);
  const isSpeaking = active.speaking !== undefined ? active.speaking : localOwn.some((q) => sampleT >= q.start + 0.04 && sampleT <= q.end - 0.06);
  const isListening = !isSpeaking && localPartner.some((q) => sampleT >= q.start + 0.06 && sampleT <= q.end + 0.14);

  let listenHeadNod = 0, listenTorsoDy = 0;
  if (isListening && env > 0.35) {
    const dir = rig.sourceFacesRight ? -1 : 1;
    for (const pq of localPartner) {
      if (pq.end - pq.start < 0.45) continue;
      const dt = sampleT - Math.max(pq.start + 0.32, pq.end - 0.28);
      if (dt >= 0 && dt <= 0.34) {
        const pulse = Math.sin(Math.PI * clamp(dt / 0.34));
        listenHeadNod += pulse * 0.012 * (-dir) * env;
        listenTorsoDy += pulse * 0.65 * env;
      }
    }
  }

  const curT = resolveTargets(active, rig, opts.placement), prevT = resolveTargets(prev, rig, opts.placement);
  const dur = Math.max(0.2, active.transition ?? 0.55), dt = Math.max(0, sampleT - active.at), hasPrev = activeIdx > 0;
  const uHead = hasPrev ? delayedEase(dt, dur, 0.0) : 1, uTorso = hasPrev ? delayedEase(dt, dur, 0.06) : 1;
  const uUpper = hasPrev ? delayedEase(dt, dur, 0.11) : 1, uFar = hasPrev ? delayedEase(dt, dur, 0.15) : 1, uFore = hasPrev ? delayedEase(dt, dur, 0.18) : 1;

  let lowerBodyY = 0, lowerBodyRot = 0, strideLift01 = 0, walkArmSwing = 0, walkTorsoBob = 0;
  if (opts.walkProgress?.active && opts.walkProgress.u < 0.995) {
    const wu = opts.walkProgress.u, damp = Math.sin(wu * Math.PI);
    const ang = wu * Math.max(2, Math.min(5, Math.round(Math.abs(opts.walkProgress.distancePx) / 48))) * Math.PI;
    strideLift01 = Math.abs(Math.sin(ang)) * damp;
    lowerBodyY = -strideLift01 * 11.5; lowerBodyRot = Math.sin(ang) * 0.048 * damp;
    walkTorsoBob = -strideLift01 * 5.5; walkArmSwing = Math.sin(ang) * 0.16 * damp;
  }

  const mood: PuppetMood = uHead >= 0.35 ? (active.mood ?? "neutral") : (prev.mood ?? "neutral");
  const isBlinking = env > 0.35 && ((hasPrev && Boolean(active.blinkOnShift) && dt >= 0.02 && dt <= 0.145) || (mood !== "warm" && mood !== "shock" && mood !== "deadpan" && cad.blink01 > 0.55));
  const expressionOverlayMood = DRAMATIC_OVERLAY_MOODS.includes(mood) && !hasDedicatedMoodPart(rig, mood) ? mood : undefined;
  let headPart = isBlinking ? rig.expressions.blink : resolveMoodPart(rig, mood);
  const supportsOverlayMouth = Boolean(rig.mouthOverlay || (!rig.mouthVisemes && rig.imageId.includes("papercut_fullbody")));
  const supportsVisemes = Boolean(rig.mouthVisemes || supportsOverlayMouth);
  let viseme: PuppetMouthViseme | undefined = supportsVisemes ? "closed" : undefined;
  let drawOverlayViseme = false;
  if (supportsVisemes && !isBlinking && env > 0.35 && isSpeaking) {
    const cycle: readonly PuppetMouthViseme[] = ["softOpen", "midOpen", "midOpen", "softOpen", "closed", "softOpen", "midOpen"];
    const step = Math.floor(Math.max(0, sampleT) * 4.6) + (Math.abs(Math.trunc(opts.seed ?? 37)) % cycle.length);
    viseme = cycle[((step % cycle.length) + cycle.length) % cycle.length];
    if (viseme !== "closed") {
      const cand = !rig.mouthOverlay ? rig.mouthVisemes?.[viseme] : undefined;
      if (cand && rig.parts[cand]) headPart = cand; else if (supportsOverlayMouth) drawOverlayViseme = true;
    }
  }

  return {
    mood, gesture: active.gesture, headPart,
    forearmNearPart: resolveNearVariantPart(rig, uFore >= 0.35 ? curT.nearVariant : prevT.nearVariant),
    forearmFarPart: rig.forearmFarVariants?.rest ?? "arm_far_forearm",
    isBlinking, isSpeaking, isListening, viseme, drawOverlayViseme,
    ...(expressionOverlayMood ? { expressionOverlayMood } : {}),
    lowerBodyX: mix(prevT.stanceShift * 0.35, curT.stanceShift * 0.35, uTorso), lowerBodyY, lowerBodyRot, strideLift01,
    torsoX: mix(prevT.torsoDx + prevT.stanceShift, curT.torsoDx + curT.stanceShift, uTorso) + cad.dx * 0.6,
    torsoY: mix(prevT.torsoDy, curT.torsoDy, uTorso) + cad.dy * 0.8 + walkTorsoBob + listenTorsoDy,
    torsoRot: mix(prevT.torsoRot + prevT.lean, curT.torsoRot + curT.lean, uTorso) + cad.rotation * 0.7 - lowerBodyRot * 0.45,
    headRot: mix(prevT.headRot + prevT.gazeAngle + prevT.headTilt, curT.headRot + curT.gazeAngle + curT.headTilt, uHead) + cad.nod * 0.009 * env + listenHeadNod,
    armNearUpperRot: mix(prevT.armNearUpperRot, curT.armNearUpperRot, uUpper) + cad.rotation * 0.85 + walkArmSwing,
    armNearForearmRot: mix(prevT.armNearForearmRot, curT.armNearForearmRot, uFore) - cad.rotation * 0.6,
    armFarUpperRot: mix(prevT.armFarUpperRot, curT.armFarUpperRot, uFar) - cad.rotation * 0.22 - walkArmSwing * 0.85,
    armFarForearmRot: mix(prevT.armFarForearmRot, curT.armFarForearmRot, uFore) + cad.rotation * 0.16,
    envelope: env, inTransition: hasPrev && dt < dur + 0.2, transitionProgress: uFore, activeEvent: active.event ?? `puppet_${active.gesture}`,
  };
}

function drawPart(stage: Stage, image: HTMLImageElement, part: PuppetPartRect | undefined, extraScale = 1) {
  if (!part) return;
  const g = stage.g;
  g.save();
  if (part.baseRot) g.rotate(part.baseRot);
  if (extraScale !== 1) g.scale(extraScale, extraScale);
  g.drawImage(image, part.x, part.y, part.w, part.h, -part.w * part.pivotX, -part.h * part.pivotY, part.w, part.h);
  g.restore();
}

function resolveMouthOverlay(rig: PuppetRigSpec, hp: PuppetPartRect): Required<PuppetMouthOverlaySpec> {
  const c = rig.mouthOverlay, wide = hp.w >= 410;
  const nx = c?.anchorX !== undefined ? (c.anchorX <= 1.5 ? c.anchorX : c.anchorX / hp.w) : (wide ? 0.661 : 0.606);
  const ny = c?.anchorY !== undefined ? (c.anchorY <= 1.5 ? c.anchorY : c.anchorY / hp.h) : (wide ? 0.731 : 0.742);
  return {
    anchorX: (nx - hp.pivotX) * hp.w, anchorY: (ny - hp.pivotY) * hp.h,
    radiusX: c?.radiusX ?? (wide ? 17.5 : 15.5), radiusY: c?.radiusY ?? (wide ? 11.5 : 10.5),
    maskRadiusX: c?.maskRadiusX ?? (wide ? 43.5 : 38.0), maskRadiusY: c?.maskRadiusY ?? (wide ? 16.5 : 15.0),
    maskOffsetY: c?.maskOffsetY ?? -1.5, skinColor: c?.skinColor ?? (wide ? "#fcbd87" : "#f4be93"),
    lipColor: c?.lipColor ?? "#cc6b58", cavityColor: c?.cavityColor ?? "#7c3027", tongueColor: c?.tongueColor ?? "#e48774",
  };
}

function drawLayeredPaperViseme(stage: Stage, rig: PuppetRigSpec, hp: PuppetPartRect | undefined, viseme: PuppetMouthViseme, headScale: number) {
  if (!hp || viseme === "closed") return;
  const s = resolveMouthOverlay(rig, hp), g = stage.g;
  const rx = s.radiusX * (viseme === "midOpen" ? 1.02 : 0.86);
  const ry = Math.max(4.6, s.radiusY * (viseme === "midOpen" ? 1.0 : 0.66));
  g.save();
  if (headScale !== 1) g.scale(headScale, headScale);
  g.translate(s.anchorX, s.anchorY); g.shadowColor = "transparent";
  const ell = (x: number, y: number, a: number, b: number, fill: string) => { g.fillStyle = fill; g.beginPath(); g.ellipse(x, y, a, b, -0.02, 0, Math.PI * 2); g.fill(); };
  ell(0, s.maskOffsetY, Math.max(s.maskRadiusX, rx * 1.45), Math.max(s.maskRadiusY, ry * 1.2), s.skinColor);
  ell(0, 0.8, rx + 2.4, ry + 2.1, s.lipColor);
  ell(0, 1.1, rx, ry, s.cavityColor);
  g.save(); g.beginPath(); g.ellipse(0, 1.1, rx, ry, -0.02, 0, Math.PI * 2); g.clip();
  ell(1.2, 1.1 + ry * 0.68, rx * 0.78, ry * 0.64, s.tongueColor);
  g.restore(); g.restore();
}

function drawMoodExpressionOverlay(stage: Stage, rig: PuppetRigSpec, hp: PuppetPartRect | undefined, mood: PuppetMood, headScale: number, suppressInlineFx = false) {
  if (!hp || !DRAMATIC_OVERLAY_MOODS.includes(mood)) return;
  const expr = rig.expressionOverlay, base = resolveMouthOverlay(rig, hp);
  const toLX = (v: number | undefined, fn: number) => ((v !== undefined ? (v <= 1.5 ? v : v / hp.w) : fn) - hp.pivotX) * hp.w;
  const toLY = (v: number | undefined, fn: number) => ((v !== undefined ? (v <= 1.5 ? v : v / hp.h) : fn) - hp.pivotY) * hp.h;
  const toSp = (v: number | undefined, fp: number) => v !== undefined ? (v <= 1.5 ? v * hp.w : v) : fp;
  const anchorX = expr?.anchorX !== undefined ? toLX(expr.anchorX, 0.5) : base.anchorX;
  const eyeY = expr?.eyeY !== undefined ? toLY(expr.eyeY, 0.56) : base.anchorY - hp.h * 0.145;
  const browY = expr?.browY !== undefined ? toLY(expr.browY, 0.48) : eyeY - hp.h * 0.068;
  const eyeSpan = expr ? toSp(expr.eyeSpan, hp.w * 0.115) : hp.w * 0.115;
  const browW = expr ? toSp(expr.browWidth, hp.w * 0.088) : hp.w * 0.088;
  const maskW = expr?.browMaskWidth !== undefined ? toSp(expr.browMaskWidth, browW * 1.65) : browW * 1.55;
  const maskH = expr?.browMaskHeight ?? 26, skin = expr?.skinColor ?? base.skinColor;
  const g = stage.g, ink = "#3a251a";
  g.save();
  if (headScale !== 1) g.scale(headScale, headScale);
  g.translate(anchorX, 0); g.shadowColor = "transparent"; g.lineCap = "round"; g.lineJoin = "round";
  if (expr && (expr.maskBrows ?? true)) {
    g.fillStyle = skin;
    for (const bx of [-eyeSpan, eyeSpan]) {
      const mx = bx - maskW * 0.5, my = browY - maskH * 0.5, rr = Math.min(7, maskH * 0.5);
      g.beginPath(); g.moveTo(mx + rr, my); g.arcTo(mx + maskW, my, mx + maskW, my + maskH, rr);
      g.arcTo(mx + maskW, my + maskH, mx, my + maskH, rr); g.arcTo(mx, my + maskH, mx, my, rr); g.arcTo(mx, my, mx + maskW, my, rr); g.closePath(); g.fill();
    }
  }
  const strokeBrow = (pts: [number, number, number, number, number?, number?]) => {
    g.beginPath(); g.moveTo(pts[0], pts[1]);
    if (pts[4] !== undefined) g.quadraticCurveTo(pts[2], pts[3], pts[4], pts[5]!); else g.lineTo(pts[2], pts[3]);
    g.stroke();
  };
  g.strokeStyle = ink;
  if (mood === "shock") {
    g.lineWidth = Math.max(4.5, hp.w * 0.017);
    strokeBrow([-eyeSpan - browW * 0.55, browY - 12, -eyeSpan, browY - 29, -eyeSpan + browW * 0.52, browY - 14]);
    strokeBrow([eyeSpan - browW * 0.52, browY - 14, eyeSpan, browY - 29, eyeSpan + browW * 0.55, browY - 12]);
    if (!suppressInlineFx) {
      const hx = eyeSpan + browW * 0.52, hy = browY - 12;
      for (let i = 0; i < 3; i++) {
        const ang = -0.68 + i * 0.4;
        for (const [col, lw, r2] of [["#f7ebd1", 5.5, 18], ["#c94635", 2.8, 17]] as const) {
          g.strokeStyle = col; g.lineWidth = lw;
          strokeBrow([hx + Math.cos(ang) * 7, hy + Math.sin(ang) * 7, hx + Math.cos(ang) * r2, hy + Math.sin(ang) * r2]);
        }
      }
    }
  } else if (mood === "deadpan") {
    g.fillStyle = skin; g.fillRect(-eyeSpan - browW * 0.65, eyeY - 13, browW * 1.3, 13); g.fillRect(eyeSpan - browW * 0.65, eyeY - 13, browW * 1.3, 13);
    g.lineWidth = Math.max(4.5, hp.w * 0.017);
    strokeBrow([-eyeSpan - browW * 0.58, eyeY, -eyeSpan + browW * 0.58, eyeY]);
    strokeBrow([eyeSpan - browW * 0.58, eyeY, eyeSpan + browW * 0.58, eyeY]);
    g.lineWidth = Math.max(4.2, hp.w * 0.015);
    strokeBrow([-eyeSpan - browW * 0.55, browY + 3, -eyeSpan + browW * 0.55, browY + 2]);
    strokeBrow([eyeSpan - browW * 0.55, browY + 2, eyeSpan + browW * 0.55, browY + 3]);
  } else if (mood === "smirk") {
    g.lineWidth = Math.max(4.2, hp.w * 0.016);
    strokeBrow([-eyeSpan - browW * 0.55, browY + 4, -eyeSpan + browW * 0.5, browY + 2]);
    strokeBrow([eyeSpan - browW * 0.5, browY - 4, eyeSpan, browY - 22, eyeSpan + browW * 0.56, browY - 8]);
  } else {
    g.lineWidth = Math.max(4.2, hp.w * 0.016);
    strokeBrow([-eyeSpan - browW * 0.55, browY + 5, -eyeSpan + browW * 0.52, browY - 6]);
    strokeBrow([eyeSpan - browW * 0.52, browY - 6, eyeSpan + browW * 0.55, browY + 5]);
    if (!suppressInlineFx) {
      g.save(); g.translate(eyeSpan + browW * 0.62, browY - 4); g.rotate(0.2); g.scale(0.72, 0.72);
      for (const [col, y0, cx, y1] of [["#f7f3ea", -16, 13, 16], ["#6ca8c7", -12, 9, 12]] as const) {
        g.fillStyle = col; g.beginPath(); g.moveTo(0, y0); g.quadraticCurveTo(cx, 4, 0, y1); g.quadraticCurveTo(-cx, 4, 0, y0); g.closePath(); g.fill();
      }
      g.restore();
    }
  }
  g.restore();
}

export function drawPuppetRig(
  stage: Stage, t: number,
  opts: {
    rig: PuppetRigSpec; beats: readonly PuppetBeat[]; x: number; y: number; walkFromX?: number; walkDuration?: number;
    width: number; spanOrBeat: number | Pick<Beat, "start" | "end">; cues?: readonly CueSpan[]; speakerId?: string;
    listenReaction?: boolean; seed?: number; facing?: "left" | "right"; clipBottomY?: number; opacity?: number;
    lift?: number; tailMargin?: number; quantizeFps?: number; layerShadow?: PuppetLayerShadow;
    actorId?: string; suppressInlineMoodFx?: boolean; context?: Partial<ShotContext>;
  },
): PuppetSolvedPose & { x: number; y: number } {
  const walkDur = Math.max(0.35, opts.walkDuration ?? 1.05);
  const hasWalk = opts.walkFromX !== undefined && Math.abs(opts.walkFromX - opts.x) > 8;
  const walkU = hasWalk ? cosineEase(t / walkDur) : 1;
  const curX = hasWalk ? mix(opts.walkFromX!, opts.x, walkU) : opts.x;
  const facing = opts.facing ?? (hasWalk && walkU < 0.85 ? (opts.x >= opts.walkFromX! ? "right" : "left") : (curX <= stage.width * 0.54 ? "right" : "left"));
  const solved = solvePuppetPose(t, opts.rig, opts.beats, {
    spanOrBeat: opts.spanOrBeat, cues: opts.cues, speakerId: opts.speakerId ?? opts.actorId ?? opts.rig.actorId,
    listenReaction: opts.listenReaction, seed: opts.seed, tailMargin: opts.tailMargin, quantizeFps: opts.quantizeFps,
    placement: { actorX: curX, actorY: opts.y, width: opts.width, facing },
    walkProgress: hasWalk ? { active: t < walkDur, u: walkU, distancePx: opts.x - opts.walkFromX! } : undefined,
  });
  const opacity = opts.opacity ?? 1;
  if (opacity <= 0.02) return { ...solved, x: curX, y: opts.y };
  const im = stage.images[opts.rig.imageId];
  if (!im) throw Error(`缺少 2D 纸偶图集 ${opts.rig.imageId}`);
  const scale = opts.width / Math.max(1, opts.rig.logicalWidth);
  const flipX = (opts.rig.sourceFacesRight ?? false) !== (facing === "right") ? -1 : 1;
  const j = opts.rig.joints, [ox, oy] = opts.rig.origin;
  const cb = opts.rig.contentBounds ?? [0, 0, opts.rig.logicalWidth, opts.rig.logicalHeight];

  const paintHierarchy = () => {
    const g = stage.g;
    g.save(); g.translate(curX, opts.y); g.scale(flipX * scale, scale); g.globalAlpha *= opacity;
    if (opts.layerShadow) {
      g.shadowColor = opts.layerShadow.color; g.shadowBlur = opts.layerShadow.blur;
      g.shadowOffsetX = opts.layerShadow.dx * flipX; g.shadowOffsetY = opts.layerShadow.dy;
    } else stage.shadow(0);
    g.translate(-ox, -oy);
    if (j.lowerBody && opts.rig.parts.lower_body) {
      g.save(); g.translate(j.lowerBody.x + solved.lowerBodyX, j.lowerBody.y + solved.lowerBodyY);
      g.rotate((j.lowerBody.restRot ?? 0) + solved.lowerBodyRot);
      drawPart(stage, im, opts.rig.parts.lower_body, j.lowerBody.scale ?? 1); g.restore();
    }
    g.save(); g.translate(j.torso.x + solved.torsoX, j.torso.y + solved.torsoY); g.rotate((j.torso.restRot ?? 0) + solved.torsoRot);
    // Far arm
    g.save(); g.translate(j.armFarUpper.x - j.torso.x, j.armFarUpper.y - j.torso.y); g.rotate((j.armFarUpper.restRot ?? 0) + solved.armFarUpperRot);
    if (opts.rig.parts.arm_far_arm && (!j.armFarForearm || !opts.rig.parts[solved.forearmFarPart])) {
      drawPart(stage, im, opts.rig.parts.arm_far_arm, j.armFarUpper.scale ?? 1);
    } else {
      drawPart(stage, im, opts.rig.parts.arm_far_upper, j.armFarUpper.scale ?? 1);
      if (j.armFarForearm && opts.rig.parts[solved.forearmFarPart]) {
        g.save(); g.translate(j.armFarForearm.x - j.armFarUpper.x, j.armFarForearm.y - j.armFarUpper.y);
        g.rotate((j.armFarForearm.restRot ?? 0) + solved.armFarForearmRot);
        drawPart(stage, im, opts.rig.parts[solved.forearmFarPart], j.armFarForearm.scale ?? 1); g.restore();
      }
    }
    g.restore();
    drawPart(stage, im, opts.rig.parts.torso, j.torso.scale ?? 1);
    const chosenHead = opts.rig.parts[solved.headPart] ?? opts.rig.parts[opts.rig.expressions.neutral];
    g.save(); g.translate(j.head.x - j.torso.x, j.head.y - j.torso.y); g.rotate((j.head.restRot ?? 0) + solved.headRot);
    drawPart(stage, im, chosenHead, j.head.scale ?? 1);
    if (solved.expressionOverlayMood && !solved.isBlinking) drawMoodExpressionOverlay(stage, opts.rig, chosenHead, solved.expressionOverlayMood, j.head.scale ?? 1, Boolean(opts.suppressInlineMoodFx));
    if (solved.drawOverlayViseme && solved.viseme) drawLayeredPaperViseme(stage, opts.rig, chosenHead, solved.viseme, j.head.scale ?? 1);
    g.restore();
    // Near arm
    g.save(); g.translate(j.armNearUpper.x - j.torso.x, j.armNearUpper.y - j.torso.y); g.rotate((j.armNearUpper.restRot ?? 0) + solved.armNearUpperRot);
    drawPart(stage, im, opts.rig.parts.arm_near_upper, j.armNearUpper.scale ?? 1);
    g.save(); g.translate(j.armNearForearm.x - j.armNearUpper.x, j.armNearForearm.y - j.armNearUpper.y); g.rotate((j.armNearForearm.restRot ?? 0) + solved.armNearForearmRot);
    drawPart(stage, im, opts.rig.parts[solved.forearmNearPart], j.armNearForearm.scale ?? 1); g.restore(); g.restore();
    g.restore();
    stage.bounds({ x: cb[0], y: cb[1], w: Math.max(1, cb[2] - cb[0]), h: Math.max(1, cb[3] - cb[1]), name: opts.rig.imageId });
    g.restore();
  };

  if (opts.clipBottomY !== undefined) {
    const clipRect = { x: 0, y: -200, w: stage.width, h: Math.max(1, opts.clipBottomY + 200) };
    stage.clip(() => { stage.g.beginPath(); stage.g.rect(clipRect.x, clipRect.y, clipRect.w, clipRect.h); }, clipRect, paintHierarchy);
  } else paintHierarchy();
  recordActorState(opts.context, opts.actorId ?? opts.rig.actorId, opts.rig.imageId, `${solved.mood}:${solved.gesture}`, solved.activeEvent, t, solved.inTransition ? solved.transitionProgress : 1);
  return { ...solved, x: curX, y: opts.y };
}
