import type { Stage } from "./stage";
import type { Beat, ShotContext } from "./types";
import { actorCadence, recordActorState, resolveShotCues, type CueSpan } from "./actor";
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

export type PuppetMood = "neutral" | "focus" | "warm";

export type PuppetGesture =
  | "rest"
  | "read_down"
  | "open_palm"
  | "point_card"
  | "remind"
  | "empathy";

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
  };
  mouthVisemes?: {
    closed: string;
    softOpen: string;
    midOpen: string;
  };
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
  gaze?: number; // -1 (viewer-left) .. 0 .. +1 (viewer-right)
  headTilt?: number; // extra radians
  lean?: number; // extra torso radians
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
  viseme?: PuppetMouthViseme;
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

const GESTURE_PRESETS: Record<PuppetGesture, GestureTargets> = {
  rest: {
    torsoRot: 0,
    torsoDx: 0,
    torsoDy: 0,
    headRot: 0,
    armNearUpperRot: 0.04,
    armNearForearmRot: -0.06,
    armFarUpperRot: -0.02,
    armFarForearmRot: 0.04,
    nearVariant: "rest",
  },
  read_down: {
    torsoRot: -0.02,
    torsoDx: -2,
    torsoDy: 2,
    headRot: -0.13,
    armNearUpperRot: -0.04,
    armNearForearmRot: -0.05,
    armFarUpperRot: 0.02,
    armFarForearmRot: 0.04,
    nearVariant: "rest",
  },
  open_palm: {
    torsoRot: -0.03,
    torsoDx: -3,
    torsoDy: -1,
    headRot: -0.03,
    armNearUpperRot: 0.58,
    armNearForearmRot: -0.22,
    armFarUpperRot: -0.02,
    armFarForearmRot: 0.04,
    nearVariant: "open_palm",
  },
  point_card: {
    torsoRot: -0.035,
    torsoDx: -4,
    torsoDy: -1,
    headRot: -0.04,
    armNearUpperRot: 0.42,
    armNearForearmRot: -0.34,
    armFarUpperRot: -0.02,
    armFarForearmRot: 0.04,
    nearVariant: "point_card",
  },
  remind: {
    torsoRot: -0.03,
    torsoDx: -2,
    torsoDy: -2,
    headRot: -0.02,
    armNearUpperRot: 0.38,
    armNearForearmRot: -0.18,
    armFarUpperRot: -0.01,
    armFarForearmRot: 0.03,
    nearVariant: "remind",
  },
  empathy: {
    torsoRot: -0.02,
    torsoDx: -2,
    torsoDy: 1,
    headRot: 0.03,
    armNearUpperRot: 0.22,
    armNearForearmRot: -0.42,
    armFarUpperRot: 0.04,
    armFarForearmRot: -0.05,
    nearVariant: "empathy",
  },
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
  const margin = Math.max(tailMargin ?? 1.65, span * 0.17);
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

function resolveMoodPart(rig: PuppetRigSpec, mood: PuppetMood): string {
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

function resolveTargets(
  beat: PuppetBeat,
  rig: PuppetRigSpec,
): GestureTargets & { gazeAngle: number; headTilt: number; lean: number } {
  const base = GESTURE_PRESETS[beat.gesture] ?? GESTURE_PRESETS.rest;
  const dir = rig.sourceFacesRight ? -1 : 1;
  return {
    ...base,
    torsoRot: base.torsoRot * dir,
    torsoDx: base.torsoDx * dir,
    headRot: base.headRot * dir,
    armNearUpperRot: beat.armNearUpperRot ?? base.armNearUpperRot * dir,
    armNearForearmRot: beat.armNearForearmRot ?? base.armNearForearmRot * dir,
    armFarUpperRot: beat.armFarUpperRot ?? base.armFarUpperRot * dir,
    armFarForearmRot: beat.armFarForearmRot ?? base.armFarForearmRot * dir,
    gazeAngle: clamp(beat.gaze ?? 0, -1, 1) * 0.08,
    headTilt: beat.headTilt ?? 0,
    lean: beat.lean ?? 0,
  };
}

/**
 * Deterministic 2D layered cutout puppet pose solver.
 * Produces smooth cosine easing with cinematic overlapping action (head -> torso -> upper arm -> forearm),
 * natural blinks on gaze shifts, and strict settling to exact zero before pose11.
 */
export function solvePuppetPose(
  t: number,
  rig: PuppetRigSpec,
  beats: readonly PuppetBeat[],
  opts: {
    spanOrBeat: number | Pick<Beat, "start" | "end">;
    cues?: readonly CueSpan[];
    seed?: number;
    tailMargin?: number;
    quantizeFps?: number;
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
  // Quantize animation sample time for tactile stop-motion on-twos feel while keeping pose11 tail strictly clamped by real `t`.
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

  const cad = actorCadence(sampleT, opts.spanOrBeat, {
    cues: opts.cues,
    seed: opts.seed ?? 37,
    ampY: 0.85,
    ampRot: 0.0022,
    ampNod: 0.8,
    tailMargin: opts.tailMargin,
  });

  const curT = resolveTargets(active, rig);
  const prevT = resolveTargets(prev, rig);

  const dur = Math.max(0.2, active.transition ?? 0.55);
  const dt = Math.max(0, sampleT - active.at);
  const hasPrevTransition = activeIdx > 0;

  // Overlapping action delays: head leads, torso follows, upper arm lifts, forearm lands last.
  const uHead = hasPrevTransition ? delayedEase(dt, dur, 0.0) : 1;
  const uTorso = hasPrevTransition ? delayedEase(dt, dur, 0.06) : 1;
  const uUpper = hasPrevTransition ? delayedEase(dt, dur, 0.12) : 1;
  const uFore = hasPrevTransition ? delayedEase(dt, dur, 0.18) : 1;
  const inTransition = hasPrevTransition && dt < dur + 0.2;

  const torsoRot =
    mix(prevT.torsoRot + prevT.lean, curT.torsoRot + curT.lean, uTorso) + cad.rotation * 0.7;
  const torsoX = mix(prevT.torsoDx, curT.torsoDx, uTorso) + cad.dx * 0.6;
  const torsoY = mix(prevT.torsoDy, curT.torsoDy, uTorso) + cad.dy * 0.8;

  const headRot =
    mix(
      prevT.headRot + prevT.gazeAngle + prevT.headTilt,
      curT.headRot + curT.gazeAngle + curT.headTilt,
      uHead,
    ) +
    cad.nod * 0.008 * env;

  const armNearUpperRot =
    mix(prevT.armNearUpperRot, curT.armNearUpperRot, uUpper) + cad.rotation * 0.85;
  const armNearForearmRot =
    mix(prevT.armNearForearmRot, curT.armNearForearmRot, uFore) - cad.rotation * 0.6;

  // Subtle counter-balance on far arm during speaking/gesturing (kept steady to prevent jitter)
  const armFarUpperRot =
    mix(prevT.armFarUpperRot, curT.armFarUpperRot, uUpper) - cad.rotation * 0.16;
  const armFarForearmRot =
    mix(prevT.armFarForearmRot, curT.armFarForearmRot, uFore) + cad.rotation * 0.14;

  // Swap forearm shape mid-motion (uUpper >= 0.42) so silhouette swap rides motion blurlessly.
  const nearVariant = uUpper >= 0.42 ? curT.nearVariant : prevT.nearVariant;
  const forearmNearPart = resolveNearVariantPart(rig, nearVariant);
  const forearmFarPart = rig.forearmFarVariants?.rest ?? "arm_far_forearm";

  // Natural shift blink right as head initiates a gaze turn, plus periodic calm blinks; clamped off at tail.
  let shiftBlink = false;
  if (env > 0.35 && activeIdx > 0 && active.blinkOnShift) {
    if (dt >= 0.02 && dt <= 0.145) {
      shiftBlink = true;
    }
  }
  const mood: PuppetMood = uHead >= 0.35 ? (active.mood ?? "neutral") : (prev.mood ?? "neutral");
  const isBlinking = env > 0.35 && (shiftBlink || (mood !== "warm" && cad.blink01 > 0.55));
  const moodPart = resolveMoodPart(rig, mood);
  let headPart = isBlinking ? rig.expressions.blink : moodPart;
  let viseme: PuppetMouthViseme | undefined;

  if (rig.mouthVisemes) {
    viseme = "closed";
    const localCues = resolveShotCues(opts.cues, opts.spanOrBeat);
    const inCueSpeech = localCues.some(
      (q) => sampleT >= q.start + 0.04 && sampleT <= q.end - 0.06,
    );
    const isSpeaking = active.speaking !== undefined ? active.speaking : inCueSpeech;
    if (!isBlinking && env > 0.35 && isSpeaking) {
      const cycle: readonly PuppetMouthViseme[] = [
        "softOpen",
        "midOpen",
        "softOpen",
        "midOpen",
        "closed",
        "softOpen",
        "midOpen",
      ];
      const seedOffset = Math.abs(Math.trunc(opts.seed ?? 37)) % cycle.length;
      const step = Math.floor(Math.max(0, sampleT) * 6) + seedOffset;
      const picked = cycle[((step % cycle.length) + cycle.length) % cycle.length];
      const candidate = rig.mouthVisemes[picked];
      if (candidate && rig.parts[candidate]) {
        viseme = picked;
        if (picked !== "closed") {
          headPart = candidate;
        } else if (mood === "neutral") {
          headPart = candidate;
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
    ...(viseme !== undefined ? { viseme } : {}),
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
 * Draw a 2D hierarchically rigged cutout character onto the Canvas 2D stage.
 * Zero internal shadow seams, strict constant character volume, optional desk clipBottomY,
 * and automatic `recordActorState` telemetry for motion audit.
 */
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
    width: number;
    spanOrBeat: number | Pick<Beat, "start" | "end">;
    cues?: readonly CueSpan[];
    seed?: number;
    facing?: "left" | "right";
    clipBottomY?: number;
    opacity?: number;
    lift?: number;
    tailMargin?: number;
    quantizeFps?: number;
    layerShadow?: PuppetLayerShadow;
    actorId?: string;
    context?: Partial<ShotContext>;
  },
): PuppetSolvedPose & { x: number; y: number } {
  const solved = solvePuppetPose(t, opts.rig, opts.beats, {
    spanOrBeat: opts.spanOrBeat,
    cues: opts.cues,
    seed: opts.seed,
    tailMargin: opts.tailMargin,
    quantizeFps: opts.quantizeFps,
  });

  const opacity = opts.opacity ?? 1;
  if (opacity <= 0.02) {
    return { ...solved, x: opts.x, y: opts.y };
  }

  const im = stage.images[opts.rig.imageId];
  if (!im) throw Error(`缺少 2D 纸偶图集 ${opts.rig.imageId}`);

  const scale = opts.width / Math.max(1, opts.rig.logicalWidth);
  const sourceFacesRight = opts.rig.sourceFacesRight ?? false;
  const facing = opts.facing ?? (opts.x < stage.width * 0.5 ? "right" : "left");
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
    g.translate(opts.x, opts.y);
    g.scale(flipX * scale, scale);
    g.globalAlpha *= opacity;

    applyLayerShadow(g);

    // Move into logical rig space centered on rig.origin
    g.translate(-ox, -oy);

    // Optional static grounded lower body (legs/feet locked to floor, overlapped by torso hem)
    if (j.lowerBody && opts.rig.parts.lower_body) {
      g.save();
      g.translate(j.lowerBody.x, j.lowerBody.y);
      if (j.lowerBody.restRot) g.rotate(j.lowerBody.restRot);
      drawPart(stage, im, opts.rig.parts.lower_body, j.lowerBody.scale ?? 1);
      g.restore();
    }

    // Torso group (parent of head + both arms)
    g.save();
    g.translate(j.torso.x + solved.torsoX, j.torso.y + solved.torsoY);
    g.rotate((j.torso.restRot ?? 0) + solved.torsoRot);

    // 1. Far arm hierarchy (behind torso; supports either 1-piece `arm_far_arm` or 2-piece upper+forearm)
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

    // 3. Head hierarchy (child of torso)
    g.save();
    g.translate(j.head.x - j.torso.x, j.head.y - j.torso.y);
    g.rotate((j.head.restRot ?? 0) + solved.headRot);
    drawPart(
      stage,
      im,
      opts.rig.parts[solved.headPart] ?? opts.rig.parts[opts.rig.expressions.neutral],
      j.head.scale ?? 1,
    );
    g.restore();

    // 4. Near arm hierarchy (in front of torso)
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

  return { ...solved, x: opts.x, y: opts.y };
}
