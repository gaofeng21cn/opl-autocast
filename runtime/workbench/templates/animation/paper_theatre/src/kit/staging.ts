import type { Camera, Pose } from "./types";
import { Stage } from "./stage";
import { tornEllipse } from "./materials";
import { landPose, shotBreath, SPRING, type SpringPreset } from "./motion";

/**
 * Safe proscenium stage bottom Y (above the screen-pinned dark walnut caption apron y=558..720).
 * Keeping unified paper wash and foreground side-curtains strictly above y=558 guarantees
 * crisp white subtitle contrast and zero phantom layout bounding-box overlaps.
 */
const PROSCENIUM_TOP_Y = 56;
const PROSCENIUM_BOTTOM_Y = 558;

/**
 * Unify the stage window into one tactile paper medium without dimming bottom captions.
 */
const _PROSCENIUM_FIBER_CACHE = new Map<string, HTMLCanvasElement>();

function _getPaperWorldFiberLayer(w: number, h: number): HTMLCanvasElement | null {
  const key = `${w}x${h}`;
  const hit = _PROSCENIUM_FIBER_CACHE.get(key);
  if (hit) return hit;
  try {
    const off = typeof document !== "undefined" && typeof document.createElement === "function"
      ? document.createElement("canvas")
      : typeof OffscreenCanvas !== "undefined"
        ? (new OffscreenCanvas(w, h) as unknown as HTMLCanvasElement)
        : null;
    if (!off) return null;
    off.width = w;
    off.height = h;
    const ox = off.getContext("2d");
    if (!ox) return null;
    for (let i = 0; i < 190; i++) {
      const x = ((i * 97.13) % w + w) % w;
      const y = ((i * 61.77) % h + h) % h;
      const len = 18 + ((i * 37) % 44);
      const dy = ((i % 5) - 2) * 2.1;
      ox.strokeStyle = i % 3 ? "#8d7f61" : "#fff8e6";
      ox.lineWidth = 1;
      // Draw wrapped copies so shifting by (dx, dy) matches modulo wrapping seamlessly.
      for (const wx of x + len > w ? [x, x - w] : [x]) {
        for (const wy of y + dy > h ? [y, y - h] : y + dy < 0 ? [y, y + h] : [y]) {
          ox.beginPath();
          ox.moveTo(wx, wy);
          ox.lineTo(wx + len, wy + dy);
          ox.stroke();
        }
      }
    }
    if (_PROSCENIUM_FIBER_CACHE.size >= 8) {
      const oldest = _PROSCENIUM_FIBER_CACHE.keys().next().value;
      if (oldest !== undefined) _PROSCENIUM_FIBER_CACHE.delete(oldest);
    }
    _PROSCENIUM_FIBER_CACHE.set(key, off);
    return off;
  } catch {
    return null;
  }
}

export function paperWorld(stage: Stage, t: number, amount = 1) {
  if (amount <= 0.001) return;
  const w = stage.width;
  const h = Math.min(stage.height, PROSCENIUM_BOTTOM_Y);
  const g = stage.g;
  const prevTrack = stage.tracking;
  stage.tracking = false;
  g.save();
  try {
    g.beginPath();
    g.rect(0, 0, w, h);
    g.clip();

    g.globalAlpha = 0.11 * amount;
    g.globalCompositeOperation = "multiply";
    const wash = g.createLinearGradient(0, 0, w, h);
    wash.addColorStop(0, "#f6efdd");
    wash.addColorStop(0.55, "#e9dfc6");
    wash.addColorStop(1, "#d8ccae");
    g.fillStyle = wash;
    g.fillRect(0, 0, w, h);

    g.globalCompositeOperation = "overlay";
    g.globalAlpha = 0.085 * amount;
    const drift = Math.sin(t * 0.18) * 6;
    const fibers = _getPaperWorldFiberLayer(w, h);
    if (fibers) {
      const dx = (((drift * 3) % w) + w) % w;
      const dy = ((drift % h) + h) % h;
      g.drawImage(fibers, dx, dy);
      if (dx > 0) g.drawImage(fibers, dx - w, dy);
      if (dy > 0) g.drawImage(fibers, dx, dy - h);
      if (dx > 0 && dy > 0) g.drawImage(fibers, dx - w, dy - h);
    } else {
      for (let i = 0; i < 190; i++) {
        const x = (((i * 97.13 + drift * 3) % w) + w) % w;
        const y = (((i * 61.77 + drift) % h) + h) % h;
        const len = 18 + ((i * 37) % 44);
        g.strokeStyle = i % 3 ? "#8d7f61" : "#fff8e6";
        g.lineWidth = 1;
        g.beginPath();
        g.moveTo(x, y);
        g.lineTo(x + len, y + ((i % 5) - 2) * 2.1);
        g.stroke();
      }
    }

    g.globalCompositeOperation = "source-over";
    g.globalAlpha = 1;
    const vig = g.createRadialGradient(w / 2, h * 0.5, h * 0.34, w / 2, h * 0.52, w * 0.64);
    vig.addColorStop(0, "rgba(58,48,32,0)");
    vig.addColorStop(1, `rgba(58,48,32,${0.19 * amount})`);
    g.fillStyle = vig;
    g.fillRect(0, 0, w, h);
  } finally {
    g.restore();
    stage.tracking = prevTrack;
  }
}

/**
 * 2.5D Shadowbox Foreground Paper Wing Plane.
 *
 * Drawn *outside* the shot camera and coupled inversely to `camera.x` and `camera.zoom`
 * so camera pans and pushes sweep the torn cardstock wing at a differential parallax rate.
 * Clipped strictly to `y = 56..558` with `stage.tracking = false` so it never collides
 * with top brand/scholarly badges or the bottom walnut caption apron.
 */
export function foreground(
  stage: Stage,
  t: number,
  camera: Camera,
  opts: {
    amount?: number;
    /** which edge the paper curls in from: 0 left, 1 right */
    side?: number;
    seed?: number;
    /** extra sweep on top of the camera-derived offset */
    drift?: number;
  } = {},
) {
  const amount = opts.amount ?? 1;
  if (amount <= 0.001) return;
  const side = opts.side ?? 0;
  const seed = opts.seed ?? 61;
  const drift = opts.drift ?? 14;
  const w = stage.width;
  const bandTop = PROSCENIUM_TOP_Y;
  const bandBottom = Math.min(stage.height, PROSCENIUM_BOTTOM_Y);
  const bandH = Math.max(120, bandBottom - bandTop);

  const camPanDelta = (w * 0.5 - (Number.isFinite(camera.x) ? camera.x : w * 0.5)) * 0.16;
  const zoomLead = Math.max(0, (Number.isFinite(camera.zoom) ? camera.zoom : 1) - 1) * 76 + drift;
  const sweep = Math.sin(t * 0.34 + seed) * 5.5 + (side ? -camPanDelta : camPanDelta);
  const inward = Math.max(8, Math.min(zoomLead * 0.5 + Math.abs(camPanDelta) * 0.45, 76));

  const g = stage.g;
  const prevTrack = stage.tracking;
  stage.tracking = false;
  g.save();
  try {
    g.beginPath();
    g.rect(0, bandTop, w, bandH);
    g.clip();

    stage.group(
      {
        x: side ? w + 148 - inward + sweep * 0.35 : -148 + inward + sweep * 0.35,
        y: bandTop + bandH * 0.52,
        rotation: (side ? -1 : 1) * 0.014 + Math.sin(t * 0.22 + seed) * 0.005,
        opacity: Math.min(0.92, amount),
      },
      () => {
        for (let i = 0; i < 2; i++) {
          const lw = i ? 116 : 154;
          const g2 = stage.g;
          g2.save();
          try {
            g2.scale(side ? -1 : 1, 1);
            const poly = tornEllipse(lw * 0.6, bandH * 0.64, seed + i * 17, 2.2);
            stage.clip(
              () => {
                g2.beginPath();
                poly.forEach((pt, k) =>
                  k ? g2.lineTo(pt.x - lw * 0.5, pt.y) : g2.moveTo(pt.x - lw * 0.5, pt.y),
                );
                g2.closePath();
              },
              { x: -lw, y: -bandH * 0.55, w: lw * 2, h: bandH * 1.1 },
              () => {
                stage.paper({
                  x: 0,
                  y: i ? 20 : 0,
                  w: lw,
                  h: bandH * 1.08,
                  color: i ? "#e6dcc4" : "#d7ccb0",
                  seed: seed + i * 31,
                  lift: 8 + i * 4,
                  name: `foreground-leaf-${i}`,
                });
              },
            );
          } finally {
            g2.restore();
          }
        }
      },
    );

    g.globalAlpha = 0.09 * amount;
    const grad = g.createLinearGradient(side ? w : 0, 0, side ? w - 96 : 96, 0);
    grad.addColorStop(0, "#2b2418");
    grad.addColorStop(1, "rgba(43,36,24,0)");
    g.fillStyle = grad;
    g.fillRect(side ? w - 110 : 0, bandTop, 110, bandH);
  } finally {
    g.restore();
    stage.tracking = prevTrack;
  }
}

/**
 * Backdrop as a pasted paper sheet.
 */
export function paperPlate(
  stage: Stage,
  image: HTMLImageElement,
  opts: { strength?: number; seed?: number; torn?: boolean } = {},
) {
  const strength = opts.strength ?? 1;
  const seed = opts.seed ?? 17;
  const w = stage.width,
    h = stage.height;
  const g = stage.g;
  if (strength <= 0.001) {
    g.drawImage(image, 0, 0, w, h);
    return;
  }
  g.save();
  try {
    g.filter =
      `saturate(${(0.74 - 0.1 * strength).toFixed(3)}) ` +
      `contrast(${(0.95 - 0.06 * strength).toFixed(3)}) ` +
      `brightness(${(1.02 + 0.03 * strength).toFixed(3)}) ` +
      `sepia(${(0.1 * strength).toFixed(3)})`;
    g.drawImage(image, 0, 0, w, h);
    g.filter = "none";

    g.globalCompositeOperation = "multiply";
    g.globalAlpha = 0.1 * strength;
    const drift = Math.sin(seed) * 4;
    for (let i = 0; i < 260; i++) {
      const x = (((i * 97.13 + drift) % w) + w) % w;
      const y = (((i * 53.71 + drift * 2) % h) + h) % h;
      const len = 14 + ((i * 31) % 40);
      g.strokeStyle = i % 3 ? "#8b7c5c" : "#fff6e2";
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(x, y);
      g.lineTo(x + len, y + ((i % 5) - 2) * 2.4);
      g.stroke();
    }
    g.globalCompositeOperation = "source-over";
    g.globalAlpha = 1;
  } finally {
    g.restore();
  }

  if (opts.torn === false) return;

  const bite = 14;
  g.save();
  try {
    g.globalAlpha = 0.3 * strength;
    g.strokeStyle = "#4a3f2c";
    g.lineWidth = 3;
    g.beginPath();
    let x = 0;
    g.moveTo(0, 0);
    while (x < w) {
      x = Math.min(w, x + 60 + ((x * 13) % 47));
      g.lineTo(x, ((x * 7) % bite) - bite / 2);
    }
    g.lineTo(w, h);
    x = w;
    while (x > 0) {
      x = Math.max(0, x - 60 - ((x * 17) % 47));
      g.lineTo(x, h + (((x * 11) % bite) - bite / 2));
    }
    g.stroke();
    g.globalAlpha = 0.12 * strength;
    g.strokeStyle = "#fff8e8";
    g.lineWidth = 1.4;
    g.stroke();
  } finally {
    g.restore();
  }
}

/** Draw a height-responsive tabletop contact shadow underneath a lifted paper cutout. */
export function contactShadow(
  stage: Stage,
  x: number,
  y: number,
  radiusX: number,
  radiusY: number,
  lift01: number,
  opacity = 1,
) {
  if (lift01 <= 0.02 || opacity <= 0.02) return;
  const g = stage.g;
  g.save();
  try {
    g.fillStyle = `rgba(38,32,20,${0.14 * lift01 * opacity})`;
    g.beginPath();
    g.ellipse(
      x,
      y,
      Math.max(4, radiusX * (0.72 + lift01 * 0.22)),
      Math.max(2, radiusY * (0.67 + lift01 * 0.33)),
      0,
      0,
      Math.PI * 2,
    );
    g.fill();
  } finally {
    g.restore();
  }
}

/** Drop a paper piece onto the desk with parabolic arc, contact shadow, and optional settled breathing. */
export function landGroup(
  stage: Stage,
  t: number,
  start: number,
  from: Pose,
  to: Pose,
  opts: {
    lift?: number;
    entryTilt?: number;
    preset?: SpringPreset;
    settleWindow?: number;
    shadowW?: number;
    shadowY?: number;
    shadowRY?: number;
    breatheSeed?: number;
    shotSpan?: number;
    ampY?: number;
    ampRot?: number;
  },
  draw: (lift: number) => void,
) {
  const landed = landPose(t, start, from, to, {
    lift: opts.lift ?? 24,
    entryTilt: opts.entryTilt ?? 0.04,
    preset: opts.preset ?? SPRING.paper,
    settleWindow: opts.settleWindow ?? 0.55,
  });
  const breath =
    opts.breatheSeed !== undefined && opts.shotSpan !== undefined
      ? shotBreath(t, opts.shotSpan, opts.breatheSeed, {
          ampY: opts.ampY ?? 1.4,
          ampRot: opts.ampRot ?? 0.006,
        })
      : { dx: 0, dy: 0, rotation: 0 };
  contactShadow(
    stage,
    landed.x,
    to.y + (opts.shadowY ?? 18),
    opts.shadowW ?? 110,
    opts.shadowRY ?? 18,
    landed.lift01,
    landed.opacity ?? 1,
  );
  stage.group(
    {
      x: landed.x + breath.dx,
      y: landed.y + breath.dy,
      rotation: (landed.rotation ?? 0) + breath.rotation,
      scale: landed.scale,
      opacity: landed.opacity,
    },
    () => draw(2 + landed.lift01 * 11),
  );
}
