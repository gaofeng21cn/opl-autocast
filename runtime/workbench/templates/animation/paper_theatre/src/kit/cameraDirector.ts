import type { Camera, Point, ShotContext } from "./types";
import { clamp, mix } from "./motion";
import { CAMERA_ANCHOR_Y_RATIO } from "./stage";

const DEFAULT_X = 640;
const DEFAULT_Y = 720 * CAMERA_ANCHOR_Y_RATIO; // 302.4

function smoothCosine(u: number): number {
  const c = clamp(u, 0, 1);
  return 0.5 - 0.5 * Math.cos(c * Math.PI);
}

function shotSpan(c: ShotContext): number {
  return Math.max(2.0, c.beat.end - c.beat.start);
}

export type CameraMoveOptions = {
  startAt?: number;
  at?: number;
  duration?: number;
  fromZoom?: number;
  toZoom?: number;
  zoom?: number;
  tiltFrom?: number;
  tiltTo?: number;
  holdTail?: number;
};

/**
 * Push camera smoothly from wide/medium framing onto a focal stage subject `(targetX, targetY)` or `Point`.
 */
export function cameraPushIn(
  target: Point,
  toZoom?: number,
  opts?: CameraMoveOptions,
): (c: ShotContext) => Camera;
export function cameraPushIn(
  targetX: number,
  targetY?: number,
  fromZoom?: number,
  toZoom?: number,
  opts?: CameraMoveOptions,
): (c: ShotContext) => Camera;
export function cameraPushIn(
  targetOrX: Point | number,
  arg2?: number,
  arg3?: number | CameraMoveOptions,
  arg4?: number,
  arg5?: CameraMoveOptions,
): (c: ShotContext) => Camera {
  const isPt = typeof targetOrX === "object" && targetOrX !== null;
  const targetX = isPt ? targetOrX.x : targetOrX;
  const targetY = isPt ? targetOrX.y : (arg2 ?? DEFAULT_Y);
  const opts: CameraMoveOptions = isPt
    ? ((typeof arg3 === "object" ? arg3 : undefined) ?? {})
    : (arg5 ?? {});
  const fromZoom = isPt ? (opts.fromZoom ?? 1.01) : ((typeof arg3 === "number" ? arg3 : undefined) ?? 1.01);
  const toZoom = isPt ? (arg2 ?? opts.toZoom ?? 1.15) : (arg4 ?? 1.18);

  return (c: ShotContext): Camera => {
    const span = shotSpan(c);
    const start = opts.startAt ?? opts.at ?? 0.15;
    const dur = opts.duration ?? Math.max(1.8, span - start - (opts.holdTail ?? 1.1));
    const u = smoothCosine((c.t - start) / Math.max(0.4, dur));
    const rot = mix(opts.tiltFrom ?? 0, opts.tiltTo ?? 0, u);
    return {
      x: mix(DEFAULT_X, clamp(targetX, 260, 1020), u),
      y: mix(DEFAULT_Y, clamp(targetY, 210, 410), u),
      zoom: mix(fromZoom, toZoom, u),
      ...(Math.abs(rot) > 1e-5 ? { rotation: rot } : {}),
    };
  };
}

/**
 * Start tight on a clue, artifact, or symptom `(fromX, fromY)` / `Point` and pull back to reveal wider context.
 */
export function cameraPullBack(
  from: Point,
  fromZoom?: number,
  opts?: CameraMoveOptions,
): (c: ShotContext) => Camera;
export function cameraPullBack(
  fromX: number,
  fromY?: number,
  fromZoom?: number,
  toZoom?: number,
  opts?: CameraMoveOptions,
): (c: ShotContext) => Camera;
export function cameraPullBack(
  fromOrX: Point | number,
  arg2?: number,
  arg3?: number | CameraMoveOptions,
  arg4?: number,
  arg5?: CameraMoveOptions,
): (c: ShotContext) => Camera {
  const isPt = typeof fromOrX === "object" && fromOrX !== null;
  const fromX = isPt ? fromOrX.x : fromOrX;
  const fromY = isPt ? fromOrX.y : (arg2 ?? DEFAULT_Y);
  const opts: CameraMoveOptions = isPt
    ? ((typeof arg3 === "object" ? arg3 : undefined) ?? {})
    : (arg5 ?? {});
  const fromZoom = isPt ? (arg2 ?? opts.fromZoom ?? 1.18) : ((typeof arg3 === "number" ? arg3 : undefined) ?? 1.2);
  const toZoom = isPt ? (opts.toZoom ?? 1.01) : (arg4 ?? 1.01);

  return (c: ShotContext): Camera => {
    const span = shotSpan(c);
    const start = opts.startAt ?? opts.at ?? 0.25;
    const dur = opts.duration ?? Math.max(1.8, span * 0.62);
    const u = smoothCosine((c.t - start) / Math.max(0.4, dur));
    const rot = mix(opts.tiltFrom ?? 0, opts.tiltTo ?? 0, u);
    return {
      x: mix(clamp(fromX, 260, 1020), DEFAULT_X, u),
      y: mix(clamp(fromY, 210, 410), DEFAULT_Y, u),
      zoom: mix(fromZoom, toZoom, u),
      ...(Math.abs(rot) > 1e-5 ? { rotation: rot } : {}),
    };
  };
}

/**
 * Pan smoothly across an unfolding expedition map, unrolling timeline scroll, or domino causal chain.
 */
export function cameraPanFollow(
  fromPt: Point,
  toPt: Point,
  zoomOrOpts: number | CameraMoveOptions = 1.13,
  maybeOpts: CameraMoveOptions = {},
): (c: ShotContext) => Camera {
  const opts = typeof zoomOrOpts === "object" ? zoomOrOpts : maybeOpts;
  const zoom = typeof zoomOrOpts === "number" ? zoomOrOpts : (opts.zoom ?? 1.13);
  return (c: ShotContext): Camera => {
    const span = shotSpan(c);
    const start = opts.startAt ?? opts.at ?? 0.2;
    const dur = opts.duration ?? Math.max(2.0, span - start - (opts.holdTail ?? 1.0));
    const u = smoothCosine((c.t - start) / Math.max(0.4, dur));
    return {
      x: mix(clamp(fromPt.x, 240, 1040), clamp(toPt.x, 240, 1040), u),
      y: mix(clamp(fromPt.y, 215, 405), clamp(toPt.y, 215, 405), u),
      zoom,
    };
  };
}

/**
 * Hold on Subject A, then rack camera across the stage to Subject B at `switchRatio * span` (or explicit `switchAt` / `rackAt`).
 */
export function cameraTwoPointRack(
  ptA: Point,
  ptB: Point,
  opts: {
    zoom?: number;
    zoomA?: number;
    zoomB?: number;
    switchAt?: number;
    rackAt?: number;
    switchRatio?: number;
    rackDuration?: number;
  } = {},
): (c: ShotContext) => Camera {
  return (c: ShotContext): Camera => {
    const span = shotSpan(c);
    const enterU = smoothCosine(c.t / 0.9);
    const sw = opts.switchAt ?? opts.rackAt ?? span * (opts.switchRatio ?? 0.44);
    const rDur = opts.rackDuration ?? 1.15;
    const rackU = smoothCosine((c.t - sw) / Math.max(0.35, rDur));
    const zA = mix(1.01, opts.zoomA ?? opts.zoom ?? 1.13, enterU);
    const zB = opts.zoomB ?? opts.zoom ?? 1.15;
    const ax = mix(DEFAULT_X, clamp(ptA.x, 250, 1030), enterU);
    const ay = mix(DEFAULT_Y, clamp(ptA.y, 215, 405), enterU);
    return {
      x: mix(ax, clamp(ptB.x, 250, 1030), rackU),
      y: mix(ay, clamp(ptB.y, 215, 405), rackU),
      zoom: mix(zA, zB, rackU),
    };
  };
}

/**
 * Tactile tabletop camera drift that activates 2.5D shadowbox foreground parallax without disorienting motion.
 */
export function cameraTabletopDrift(
  focusX = 640,
  focusY = DEFAULT_Y,
  baseZoom = 1.07,
  sweepPx = 46,
): (c: ShotContext) => Camera {
  return (c: ShotContext): Camera => {
    const span = shotSpan(c);
    const u = smoothCosine(c.t / Math.max(1.5, span - 0.6));
    return {
      x: clamp(focusX - sweepPx * 0.5 + sweepPx * u, 260, 1020),
      y: clamp(focusY + (u - 0.5) * 14, 220, 395),
      zoom: baseZoom + 0.03 * Math.sin(u * Math.PI),
    };
  };
}

/**
 * Crisp comic punch-in for stand-up punchlines, deadpan reaction cuts, and dramatic reveals.
 * Pure & deterministic: random-seeking to any `t` yields identical camera coordinates.
 */
export function cameraPunchIn(
  target: Point,
  opts: {
    punchAt?: number;
    fromZoom?: number;
    toZoom?: number;
    attackSec?: number;
    holdSec?: number;
    releaseSec?: number;
    shakePx?: number;
  } = {},
): (c: ShotContext) => Camera {
  const punchAt = opts.punchAt ?? 0.35;
  const fromZoom = clamp(opts.fromZoom ?? 1.02, 1.0, 1.48);
  const toZoom = clamp(opts.toZoom ?? 1.32, 1.0, 1.48);
  const attack = Math.max(0.08, opts.attackSec ?? 0.22);
  const hold = Math.max(0.2, opts.holdSec ?? 2.4);
  const release = Math.max(0.18, opts.releaseSec ?? 0.65);
  const shakePx = Math.max(0, opts.shakePx ?? 0);

  return (c: ShotContext): Camera => {
    const dt = c.t - punchAt;
    let u = 0;
    if (dt >= 0 && dt < attack) {
      const k = dt / attack;
      u = 1 - Math.pow(1 - k, 3);
    } else if (dt >= attack && dt < attack + hold) {
      u = 1;
    } else if (dt >= attack + hold && dt < attack + hold + release) {
      u = 1 - smoothCosine((dt - attack - hold) / release);
    }

    let dx = 0;
    let dy = 0;
    if (shakePx > 0 && dt >= 0 && dt < 0.26) {
      const env = Math.exp(-dt * 14.0);
      dx = Math.sin(dt * 42.0) * shakePx * env;
      dy = Math.cos(dt * 37.0) * shakePx * 0.55 * env;
    }

    return {
      x: clamp(mix(DEFAULT_X, target.x, u) + dx, 210, 1070),
      y: clamp(mix(DEFAULT_Y, target.y, u) + dy, 190, 420),
      zoom: clamp(mix(fromZoom, toZoom, u), 1.0, 1.48),
    };
  };
}

/**
 * Underdamped spring impact shake for storyteller gavel strikes (`醒木`) and sudden plot twists.
 */
export function cameraImpactShake(
  base: Point | ((c: ShotContext) => Camera),
  opts: {
    impactAt?: number;
    zoom?: number;
    amplitudePx?: number;
    rotRad?: number;
    duration?: number;
    freqHz?: number;
  } = {},
): (c: ShotContext) => Camera {
  const impactAt = opts.impactAt ?? 0.32;
  const amp = opts.amplitudePx ?? 9.5;
  const rotRad = opts.rotRad ?? 0.008;
  const dur = Math.max(0.08, opts.duration ?? 0.28);
  const freqHz = Math.max(4, opts.freqHz ?? 14);
  const baseZoom = clamp(opts.zoom ?? 1.06, 1.0, 1.48);

  return (c: ShotContext): Camera => {
    const camBase: Camera =
      typeof base === "function"
        ? base(c)
        : { x: base.x, y: base.y, zoom: baseZoom };
    const dt = c.t - impactAt;
    if (dt < 0 || dt > dur) {
      return {
        ...camBase,
        x: clamp(camBase.x, 210, 1070),
        y: clamp(camBase.y, 190, 420),
        zoom: clamp(camBase.zoom, 1.0, 1.48),
      };
    }
    const u = clamp(dt / dur, 0, 1);
    const decay = Math.exp(-u * 4.5) * (1 - u);
    const osc = Math.sin(dt * Math.PI * 2 * freqHz);
    const oscY = Math.cos(dt * Math.PI * 2 * (freqHz * 0.87));
    const rot = (camBase.rotation ?? 0) + osc * rotRad * decay;
    return {
      x: clamp(camBase.x + osc * amp * decay, 210, 1070),
      y: clamp(camBase.y + oscY * amp * 0.7 * decay, 190, 420),
      zoom: clamp(camBase.zoom + 0.03 * decay, 1.0, 1.48),
      ...(Math.abs(rot) > 1e-5 ? { rotation: rot } : {}),
    };
  };
}

/**
 * Smooth comic-strip camera sweep across 2–4 sequential panel anchor points with brief dwell holds.
 */
export function cameraComicPanelSweep(
  panelPts: readonly Point[],
  opts: {
    zoom?: number;
    startAt?: number;
    dwellRatio?: number;
  } = {},
): (c: ShotContext) => Camera {
  const pts: readonly Point[] = panelPts.length
    ? panelPts
    : [{ x: DEFAULT_X, y: DEFAULT_Y }];
  const zoom = clamp(opts.zoom ?? 1.16, 1.0, 1.48);
  const startAt = Math.max(0, opts.startAt ?? 0.25);
  const dwellRatio = clamp(opts.dwellRatio ?? 0.58, 0.2, 0.85);

  return (c: ShotContext): Camera => {
    if (pts.length === 1) {
      return {
        x: clamp(pts[0].x, 210, 1070),
        y: clamp(pts[0].y, 190, 420),
        zoom,
      };
    }
    const span = shotSpan(c);
    const activeDur = Math.max(0.8, span - startAt - 0.35);
    const segDur = activeDur / pts.length;
    const rel = clamp((c.t - startAt) / Math.max(0.1, activeDur), 0, 0.9999);
    const idx = Math.min(pts.length - 1, Math.floor((rel * activeDur) / segDur));
    const localU = clamp(((c.t - startAt) - idx * segDur) / segDur, 0, 1);

    let px = pts[idx].x;
    let py = pts[idx].y;
    if (idx < pts.length - 1 && localU > dwellRatio) {
      const moveU = smoothCosine((localU - dwellRatio) / Math.max(0.05, 1 - dwellRatio));
      px = mix(pts[idx].x, pts[idx + 1].x, moveU);
      py = mix(pts[idx].y, pts[idx + 1].y, moveU);
    }

    return {
      x: clamp(px, 210, 1070),
      y: clamp(py, 190, 420),
      zoom,
    };
  };
}
