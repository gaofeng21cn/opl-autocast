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
