import type { Camera, Point, Pose, Score, Sound } from "./types";

export const clamp = (v: number, a = 0, b = 1): number => a === b ? a : Math.min(Math.max(a, b), Math.max(Math.min(a, b), v));
export const mix = (a: number, b: number, p: number): number => a + (b - a) * p;
export const smooth = (v: number): number => { const p = clamp(v, 0, 1); return p * p * (3 - 2 * p); };
export const easeOut = (p: number): number => { const u = 1 - clamp(p, 0, 1); return 1 - u * u * u; };
export const progress = (t: number, start: number, end: number): number => end === start ? Number(t >= end) : clamp((t - start) / (end - start), 0, 1);
export const phase = (t: number, start: number, end: number): number => smooth(progress(t, start, end));
export const revealWindow = (t: number, at: number, duration = 0.28): number => t < at ? 0 : easeOut(progress(t, at, at + Math.max(1e-6, duration)));
export const hash = (n: number) => { const v = Math.sin(n * 127.13 + 41.17) * 43758.5453; return v - Math.floor(v); };

export type SpringPreset = { stiffness: number; damping: number; mass?: number };
export const SPRING = {
  snappy: { stiffness: 320, damping: 30 },
  smooth: { stiffness: 170, damping: 26 },
  heavy: { stiffness: 96, damping: 20 },
  paper: { stiffness: 220, damping: 22 },
} as const satisfies Record<string, SpringPreset>;

export function springEase(dt: number, stiffness = SPRING.smooth.stiffness, damping = SPRING.smooth.damping, mass = 1): number {
  if (dt <= 0) return 0;
  const m = Math.max(1e-6, mass), k = Math.max(1e-6, stiffness), c = Math.max(0, damping);
  const w0 = Math.sqrt(k / m), zeta = c / (2 * Math.sqrt(k * m));
  let x: number;
  if (zeta < 1 - 1e-7) {
    const wd = w0 * Math.sqrt(1 - zeta * zeta);
    x = 1 - Math.exp(-zeta * w0 * dt) * (Math.cos(wd * dt) + ((zeta * w0) / wd) * Math.sin(wd * dt));
  } else if (zeta <= 1 + 1e-7) {
    x = 1 - Math.exp(-w0 * dt) * (1 + w0 * dt);
  } else {
    const s = Math.sqrt(zeta * zeta - 1), r1 = -w0 * (zeta - s), r2 = -w0 * (zeta + s);
    x = 1 - (r2 * Math.exp(r1 * dt) - r1 * Math.exp(r2 * dt)) / (r2 - r1);
  }
  return Math.abs(1 - x) < 1e-5 && dt > 4 / Math.max(1e-3, zeta * w0) ? 1 : x;
}

export const springMove = (t: number, start: number, from: number, to: number, preset: SpringPreset = SPRING.paper): number =>
  mix(from, to, springEase(t - start, preset.stiffness, preset.damping, preset.mass ?? 1));

export function springTrack(t: number, keys: readonly (readonly [number, number])[], preset: SpringPreset = SPRING.smooth): number {
  if (!keys.length) throw Error("springTrack 需要至少一个关键点");
  const sorted = [...keys].sort((a, b) => a[0] - b[0]);
  let value = sorted[0][1];
  for (let i = 1; i < sorted.length; i++) value += (sorted[i][1] - sorted[i - 1][1]) * springEase(t - sorted[i][0], preset.stiffness, preset.damping, preset.mass ?? 1);
  return value;
}

export function demotePose(t: number, demoteAt: number, options: { duration?: number; scaleTo?: number; liftY?: number; opacityTo?: number } = {}): { scale: number; dy: number; opacity: number; dim: number; occupiesSlot: true } {
  const p = t < demoteAt ? 0 : smooth(progress(t, demoteAt, demoteAt + Math.max(1e-6, options.duration ?? 0.45)));
  return { scale: mix(1, options.scaleTo ?? 0.92, p), dy: mix(0, options.liftY ?? -10, p), opacity: mix(1, options.opacityTo ?? 0.36, p), dim: p, occupiesSlot: true };
}

export function landPose(t: number, start: number, from: Pose, to: Pose, options: { lift?: number; entryTilt?: number; preset?: SpringPreset; settleWindow?: number } = {}): Pose & { lift01: number } {
  const preset = options.preset ?? SPRING.paper, dt = t - start;
  const p = dt <= 0 ? 0 : springEase(dt, preset.stiffness, preset.damping, preset.mass ?? 1);
  const arcP = dt <= 0 ? 0 : progress(t, start, start + Math.max(0.12, options.settleWindow ?? 0.55));
  const lift01 = dt <= 0 || arcP >= 1 ? 0 : Math.max(0, Math.sin(Math.PI * arcP));
  return {
    x: mix(from.x, to.x, p), y: mix(from.y, to.y, p) - (options.lift ?? 26) * lift01,
    rotation: mix(from.rotation ?? 0, to.rotation ?? 0, p) + (options.entryTilt ?? 0.045) * lift01,
    scale: mix(from.scale ?? 1, to.scale ?? 1, p),
    ...(from.opacity !== undefined || to.opacity !== undefined ? { opacity: mix(from.opacity ?? 1, to.opacity ?? 1, p) } : {}),
    lift01,
  };
}

export function aliveBreath(t: number, seed = 1, options: { ampY?: number; ampRot?: number; hz?: number; settleBefore?: number; fadeWindow?: number } = {}): { dx: number; dy: number; rotation: number } {
  let env = 1;
  if (options.settleBefore !== undefined) {
    if (t >= options.settleBefore) return { dx: 0, dy: 0, rotation: 0 };
    const win = Math.max(0.05, options.fadeWindow ?? 0.6), fadeStart = options.settleBefore - win;
    if (t > fadeStart) env = 1 - smooth(phase(t, fadeStart, options.settleBefore));
  }
  const w = t * Math.PI * 2 * (options.hz ?? 0.42) + hash(seed) * Math.PI * 2, ampY = (options.ampY ?? 2.2) * env;
  return { dx: Math.cos(w * 0.7) * (ampY * 0.35), dy: Math.sin(w) * ampY, rotation: Math.sin(w * 0.85 + 0.6) * (options.ampRot ?? 0.011) * env };
}

export const settledBreath = (t: number, span: number, seed = 1, options: { ampY?: number; ampRot?: number; hz?: number; tailMargin?: number; fadeWindow?: number } = {}) =>
  aliveBreath(t, seed, { ...options, settleBefore: Math.max(0, span - Math.max(0.2, options.tailMargin ?? 1.6)) });

export function shotBreath(t: number, spanOrBeat: number | { start: number; end: number }, seed = 1, options: { ampY?: number; ampRot?: number; hz?: number; tailMargin?: number; fadeWindow?: number } = {}) {
  const span = typeof spanOrBeat === "number" ? Math.max(0.5, spanOrBeat) : Math.max(0.5, spanOrBeat.end - spanOrBeat.start);
  return settledBreath(t, span, seed, { ...options, tailMargin: Math.max(options.tailMargin ?? 1.65, span * 0.17) });
}

export const phaseShiftStep = (progress01: number, steps: number, offset = 0.25): number => {
  const count = Math.max(1, Math.floor(steps));
  return Math.min(count - 1, Math.max(0, Math.floor(clamp(progress01) * count + offset)));
};

const ringDown = (t: number, contact: number, amp: number, decay: number, hz: number) =>
  t < contact ? 0 : amp * Math.exp(-decay * (t - contact)) * Math.sin((t - contact) * Math.PI * 2 * hz);

export const arc = (from: Point, to: Point, p: number, lift = 30): Point => ({ x: mix(from.x, to.x, p), y: mix(from.y, to.y, p) - Math.sin(Math.PI * p) * lift });
export const onTwos = (t: number, fps = 24) => (Math.floor((t * fps) / 2) * 2) / fps;
export const stow = (t: number, start: number, end: number, from: Pose, to: Pose): Pose => {
  const p = phase(t, start, end);
  return { ...arc(from, to, p, 34), rotation: mix(from.rotation || 0, to.rotation || 0, p), scale: mix(from.scale || 1, to.scale || 1, p) };
};
export function stampPose(t: number, contact: number, lift: number, target: Point): Pose & { height: number; printed: boolean } {
  const down = phase(t, contact - 0.78, contact), up = phase(t, lift, lift + 0.85), height = (1 - down) * 190 + up * 660;
  return { x: target.x + (1 - down) * 95 + up * 155, y: target.y - height, rotation: (1 - down) * 0.14 + up * 0.13, height, printed: t >= contact - 1e-9 };
}

export function liftPose(t: number, start: number, peak: number, end: number, from: Pose, to: Pose, lift = 26): Pose & { lift01: number } {
  const up = phase(t, start, peak), down = phase(t, peak, end), rise = up < 1 ? up : 1 - down, fall = easeOut(down), fe = easeOut(fall);
  return { x: mix(from.x, to.x, fall), y: mix(from.y, to.y, fall) - rise * lift, rotation: mix(from.rotation || 0, to.rotation || 0, fe), scale: mix(from.scale ?? 1, to.scale ?? 1, fe), opacity: mix(from.opacity ?? 1, to.opacity ?? 1, rise), lift01: rise };
}

export function tearPose(t: number, start: number, end: number, axis: "v" | "h" = "v"): { amount: number; left: Pose; right: Pose } {
  const p = easeOut(phase(t, start, end)), gap = p * 46;
  return axis === "v"
    ? { amount: p, left: { x: -gap, y: p * 2, rotation: -p * 0.045 }, right: { x: gap, y: -p * 1.5, rotation: p * 0.05 } }
    : { amount: p, left: { x: -p * 2, y: -gap, rotation: -p * 0.04 }, right: { x: p * 1.5, y: gap, rotation: p * 0.045 } };
}

export function foldPose(t: number, start: number, end: number, from = 1, to = 0): { openness: number; crease: number; squash: number } {
  const openness = mix(from, to, smooth(phase(t, start, end)));
  return { openness, crease: Math.sin((1 - openness) * Math.PI) * 0.9, squash: Math.cos((1 - openness) * Math.PI * 0.5) };
}

export function pageTurn(t: number, start: number, end: number): { progress: number; corner: number; bend: number; flip: number } {
  const p = smooth(phase(t, start, end));
  return { progress: p, corner: Math.sin(p * Math.PI), bend: Math.sin(p * Math.PI) * 0.34, flip: p < 0.5 ? -p * 2 : (p - 1) * 2 };
}

export function drawOut(t: number, start: number, end: number, distance: number, axis: "x" | "y" = "y"): { amount: number; pose: Pose; exposure: number } {
  const p = smooth(phase(t, start, end)), travel = p * distance;
  return { amount: p, pose: axis === "y" ? { x: 0, y: -travel, rotation: p * 0.05 } : { x: travel, y: 0, rotation: -p * 0.04 }, exposure: Math.sin(p * Math.PI * 0.5) };
}

export function unroll(t: number, start: number, end: number, length: number): { amount: number; length: number; curl: number } {
  const p = smooth(phase(t, start, end));
  return { amount: p, length: p * length, curl: (1 - p) * Math.min(1, length / 90) };
}

export function wrapBand(t: number, start: number, end: number, turns = 1): { wrap01: number; turns: number; tension: number } {
  const p = smooth(phase(t, start, end));
  return { wrap01: p, turns: p * turns, tension: Math.sin(p * Math.PI) };
}

export function cutAlong(t: number, start: number, severAt: number, end: number): { progress: number; severed: boolean; blade: number; spread: number } {
  const p = easeOut(phase(t, start, severAt));
  return { progress: p, severed: t >= severAt, blade: p, spread: smooth(phase(t, severAt, end)) };
}

export function strokeAlong(t: number, start: number, end: number, hold = 0): { fraction: number; drawing: boolean; penDown: boolean; speed: number } {
  const q = smooth(progress(t, start + hold, end));
  return { fraction: q, drawing: t >= start + hold && t < end, penDown: t >= start + hold, speed: t > start + hold && t <= end ? 6 * q * (1 - q) : 0 };
}

export function clipSnap(t: number, closeAt: number, openWidth = 1): { gap: number; shut: boolean; recoil: number } {
  const recoil = t >= closeAt ? ringDown(t, closeAt, 0.22, 9, 4) : 0;
  return { gap: mix(openWidth, 0, easeOut(phase(t, closeAt - 0.28, closeAt))) + recoil, shut: t >= closeAt, recoil };
}

export function dropSettle(t: number, release: number, impact: number, from: Point, to: Point): Pose & { height: number; landed: boolean } {
  const fall = easeOut(phase(t, release, impact)), ring = t >= impact ? ringDown(t, impact, 1, 7, 3.4) : 0;
  return { x: mix(from.x, to.x, fall) + ring * 2.4, y: mix(from.y, to.y, fall) - Math.sin(Math.PI * fall) * 42, rotation: ring * 0.05, scale: 1 - Math.abs(ring) * 0.035, height: Math.sin(Math.PI * clamp(fall)), landed: t >= impact };
}

export function unfoldPanels(t: number, start: number, end: number, panels: number): { open: number[]; total: number } {
  const total = smooth(phase(t, start, end));
  return { open: Array.from({ length: panels }, (_, i) => smooth(clamp((total - i * (0.55 / panels)) * (panels / 0.55)))), total };
}

export const handmade = (t: number, seed: number, amplitude = 0.004) => ({
  dx: (hash(seed + Math.floor(t * 3)) - 0.5) * amplitude * 2,
  dy: (hash(seed + 61 + Math.floor(t * 3)) - 0.5) * amplitude,
  drot: (hash(seed + 97 + Math.floor(t * 3)) - 0.5) * amplitude,
});

const STAGE_CAMERA_ANCHOR: Point = { x: 640, y: 302.4 };
export function pushIn(t: number, start: number, end: number, from = 1, to = 1.22, target: Point = STAGE_CAMERA_ANCHOR): Camera {
  const p = smooth(phase(t, start, end));
  return { x: mix(STAGE_CAMERA_ANCHOR.x, target.x, p), y: mix(STAGE_CAMERA_ANCHOR.y, target.y, p), zoom: mix(from, to, p) };
}
export function panWith(t: number, start: number, end: number, from: Point, to: Point, zoom = 1): Camera {
  const p = smooth(phase(t, start, end));
  return { x: mix(from.x, to.x, p), y: mix(from.y, to.y, p), zoom };
}
export const pullOut = (t: number, start: number, end: number, from = 1.24, to = 1, target: Point = STAGE_CAMERA_ANCHOR): Camera => pushIn(t, start, end, from, to, target);
export function tiltDrift(t: number, start: number, end: number, degrees = 2.4): Camera {
  const p = smooth(phase(t, start, end));
  return { x: STAGE_CAMERA_ANCHOR.x + Math.sin(p * Math.PI) * 9, y: STAGE_CAMERA_ANCHOR.y + Math.sin(p * Math.PI * 0.7) * 5, zoom: 1.045 + p * 0.012, rotation: (degrees * Math.PI / 180) * Math.sin(p * Math.PI) };
}
export function focusOn(t: number, start: number, end: number, from: Camera, worldTarget: Point, zoomTo: number, screenOffset: Point = { x: 0, y: 0 }): Camera {
  const p = smooth(phase(t, start, end)), z = Math.max(1e-3, zoomTo);
  return { x: mix(from.x, worldTarget.x - screenOffset.x / z, p), y: mix(from.y, worldTarget.y - screenOffset.y / z, p), zoom: mix(from.zoom, z, p), rotation: mix(from.rotation || 0, 0, p) };
}
export const gentleDrift = (t: number, start: number, end: number, fromZoom = 1, toZoom = 1.045, target: Point = STAGE_CAMERA_ANCHOR): Camera =>
  ({ x: target.x, y: target.y, zoom: mix(fromZoom, toZoom, progress(t, start, end)) });

export function soundTime(score: Score, event: Sound): number {
  const shot = score.shots.find((s) => s.id === event.shot);
  if (!shot || shot.events[event.event] === undefined) throw Error(`声音引用未知事件 ${event.shot}.${event.event}`);
  return shot.start + shot.events[event.event] + (event.offset || 0);
}
