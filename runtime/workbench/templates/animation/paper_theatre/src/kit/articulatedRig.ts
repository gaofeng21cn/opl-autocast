import type { Stage } from "./stage";
import type { Point, ShotContext } from "./types";
import { clamp } from "./motion";

/**
 * Universal Multi-Part Articulated Skeletal & Composable Papercut Rig Engine (`opl.autocast_assets.articulated_rig.v1`).
 *
 * Extends `puppetRig.ts` (human host presenters) to ANY multi-part 2.5D papercut subject:
 * - Ancient mechanisms & scientific instruments (`mechanism_rig`: interlocking gears, pendulums, levers, dials, looms)
 * - Creatures & animals (`creature_rig`: waving Kraken tentacles, flapping wings, swimming fins, articulated tails)
 * - Vehicles & ships (`vehicle_rig`: hull + billowing sails + rowing oars + rolling wheels)
 * - Modular anchor-to-socket prop assemblies (`ComposableAssemblySpec`: snapping atomic cutouts together without Franken-platters)
 */

export type ArticulatedPartRect = {
  x: number;
  y: number;
  w: number;
  h: number;
  pivotX: number;
  pivotY: number;
  baseRot?: number;
};

export type ArticulatedMotionKind =
  | "static"
  | "rotate_continuous"
  | "oscillate"
  | "pendulum_damped"
  | "hinge_open"
  | "wave_tentacle"
  | "flap_wing"
  | "slide"
  | "oscillate_slide"
  | "pulse_scale";

export type ArticulatedMotionSpec = {
  kind: ArticulatedMotionKind;
  speed?: number;
  amplitude?: number;
  phase?: number;
  startAt?: number;
  duration?: number;
  dx?: number;
  dy?: number;
};

export type ArticulatedNodeSpec = {
  id: string;
  part: string;
  parentId?: string | null;
  x: number;
  y: number;
  scale?: number;
  restRot?: number;
  zIndex: number;
  motion?: ArticulatedMotionSpec;
};

export type ArticulatedRigSpec = {
  schema: "opl.autocast_assets.articulated_rig.v1" | string;
  rig_id: string;
  rig_family:
    | "mechanism_rig"
    | "creature_rig"
    | "vehicle_rig"
    | "character_rig"
    | "diorama_strata_rig"
    | "organ_physiology_rig"
    | "clinical_instrument_rig"
    | string;
  atlas_asset_id: string;
  logical_width: number;
  logical_height: number;
  origin: readonly [number, number];
  parts: Record<string, ArticulatedPartRect>;
  nodes: readonly ArticulatedNodeSpec[];
};

export type SolvedNodeTransform = {
  worldX: number;
  worldY: number;
  worldRot: number;
  worldScale: number;
};

function smoothCosine01(u: number): number {
  const c = clamp(u, 0, 1);
  return 0.5 - 0.5 * Math.cos(c * Math.PI);
}

export function solveArticulatedRig(
  rig: ArticulatedRigSpec,
  t: number,
  overrides?: Record<string, Partial<{ rotOffset: number; dx: number; dy: number; scaleMul: number }>>,
): Record<string, SolvedNodeTransform> {
  const byId = new Map<string, ArticulatedNodeSpec>();
  for (const n of rig.nodes) {
    byId.set(n.id, n);
  }
  const solved: Record<string, SolvedNodeTransform> = {};

  const solveOne = (nid: string): SolvedNodeTransform => {
    if (solved[nid]) return solved[nid];
    const node = byId.get(nid);
    if (!node) {
      return { worldX: 0, worldY: 0, worldRot: 0, worldScale: 1 };
    }
    const m = node.motion ?? { kind: "static" };
    const spd = m.speed ?? 1.0;
    const amp = m.amplitude ?? 0.18;
    const ph = m.phase ?? 0.0;

    let dRot = 0;
    let dx = 0;
    let dy = 0;
    let pulseScale = 1.0;

    switch (m.kind) {
      case "rotate_continuous":
        dRot = t * spd + ph;
        break;
      case "oscillate":
      case "wave_tentacle":
      case "flap_wing":
        dRot = Math.sin(t * spd * Math.PI * 2 + ph) * amp;
        break;
      case "pendulum_damped":
        dRot = Math.exp(-0.32 * Math.max(0, t)) * Math.cos(t * spd * Math.PI * 2 + ph) * amp;
        break;
      case "hinge_open": {
        const t0 = m.startAt ?? 0.2;
        const dur = Math.max(0.08, m.duration ?? 0.9);
        dRot = smoothCosine01((t - t0) / dur) * amp;
        break;
      }
      case "slide": {
        const t0 = m.startAt ?? 0.0;
        const u = smoothCosine01(Math.max(0, t - t0) * spd);
        dx = (m.dx ?? 0) * u;
        dy = (m.dy ?? 0) * u;
        break;
      }
      case "oscillate_slide": {
        const wave = Math.sin(t * spd * Math.PI * 2 + ph);
        dx = (m.dx ?? 0) * wave;
        dy = (m.dy ?? 0) * wave;
        if (m.amplitude) {
          dRot = wave * m.amplitude;
        }
        break;
      }
      case "pulse_scale": {
        pulseScale = Math.max(0.5, 1 + Math.sin(t * spd * Math.PI * 2 + ph) * amp);
        if (m.dx || m.dy) {
          const wave = Math.sin(t * spd * Math.PI * 2 + ph);
          dx = (m.dx ?? 0) * wave;
          dy = (m.dy ?? 0) * wave;
        }
        break;
      }
      default:
        break;
    }

    const ov = overrides?.[nid];
    const localX = node.x + dx + (ov?.dx ?? 0);
    const localY = node.y + dy + (ov?.dy ?? 0);
    const localRot = (node.restRot ?? 0) + dRot + (ov?.rotOffset ?? 0);
    const localScale = (node.scale ?? 1) * pulseScale * (ov?.scaleMul ?? 1);

    if (node.parentId && byId.has(node.parentId)) {
      const parentPose = solveOne(node.parentId);
      const parentSpec = byId.get(node.parentId)!;
      const relX = (localX - parentSpec.x) * parentPose.worldScale;
      const relY = (localY - parentSpec.y) * parentPose.worldScale;
      const cr = Math.cos(parentPose.worldRot);
      const sr = Math.sin(parentPose.worldRot);
      const res: SolvedNodeTransform = {
        worldX: parentPose.worldX + relX * cr - relY * sr,
        worldY: parentPose.worldY + relX * sr + relY * cr,
        worldRot: parentPose.worldRot + localRot,
        worldScale: parentPose.worldScale * localScale,
      };
      solved[nid] = res;
      return res;
    }

    const res: SolvedNodeTransform = {
      worldX: localX,
      worldY: localY,
      worldRot: localRot,
      worldScale: localScale,
    };
    solved[nid] = res;
    return res;
  };

  for (const n of rig.nodes) {
    solveOne(n.id);
  }
  return solved;
}

export function drawArticulatedRig(
  ctx: ShotContext,
  rig: ArticulatedRigSpec,
  opts: {
    x: number;
    y: number;
    width: number;
    timeOffset?: number;
    flipX?: boolean;
    opacity?: number;
    shadow?: boolean;
    nodeOverrides?: Record<string, Partial<{ rotOffset: number; dx: number; dy: number; scaleMul: number }>>;
  },
): { centerPt: Point; nodeStagePoints: Record<string, Point> } {
  const stage: Stage = ctx.stage;
  const atlas = stage.images[rig.atlas_asset_id];
  const localT = Math.max(0, ctx.t + (opts.timeOffset ?? 0));
  const scale = opts.width / Math.max(1, rig.logical_width);
  const signX = opts.flipX ? -1 : 1;
  const [ox, oy] = rig.origin;
  const solved = solveArticulatedRig(rig, localT, opts.nodeOverrides);

  const nodeStagePoints: Record<string, Point> = {};
  for (const [nid, pose] of Object.entries(solved)) {
    nodeStagePoints[nid] = {
      x: opts.x + (pose.worldX - ox) * scale * signX,
      y: opts.y + (pose.worldY - oy) * scale,
    };
  }

  if (!atlas || (opts.opacity ?? 1) <= 0.01) {
    return { centerPt: { x: opts.x, y: opts.y }, nodeStagePoints };
  }

  const ordered = [...rig.nodes].sort((a, b) => a.zIndex - b.zIndex);
  const g = stage.g;
  g.save();
  g.translate(opts.x, opts.y);
  g.scale(signX * scale, scale);
  g.globalAlpha *= opts.opacity ?? 1;

  if (opts.shadow !== false) {
    g.shadowColor = "rgba(20, 16, 12, 0.24)";
    g.shadowBlur = 10;
    g.shadowOffsetX = 3 * signX;
    g.shadowOffsetY = 5;
  }

  g.translate(-ox, -oy);
  for (const node of ordered) {
    const part = rig.parts[node.part];
    const pose = solved[node.id];
    if (!part || !pose) continue;
    g.save();
    g.translate(pose.worldX, pose.worldY);
    g.rotate(pose.worldRot + (part.baseRot ?? 0));
    if (pose.worldScale !== 1) {
      g.scale(pose.worldScale, pose.worldScale);
    }
    g.drawImage(
      atlas,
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

  stage.bounds({
    x: opts.x - opts.width * 0.48,
    y: opts.y - rig.logical_height * scale * 0.5,
    w: opts.width * 0.96,
    h: rig.logical_height * scale,
    name: rig.rig_id,
  });
  g.restore();

  return { centerPt: { x: opts.x, y: opts.y }, nodeStagePoints };
}

export type ComposableSlotItem = {
  slotId: string;
  assetId: string;
  /** Normalized offset `[-1..1]` or stage pixel offset relative to assembly center `(cx, cy)` */
  offsetX: number;
  offsetY: number;
  width: number;
  zIndex?: number;
  enterAt?: number;
  motion?: ArticulatedMotionSpec;
};

/**
 * Snap multiple clean single-subject `atomic_cutout` assets together on stage into a cohesive
 * multi-layer 2.5D papercut diorama/mechanism with per-part entrance and subtle kinetic life,
 * eliminating the need for baked 3-in-1 Franken-platters!
 */
export function drawComposableAssembly(
  ctx: ShotContext,
  opts: {
    cx: number;
    cy: number;
    items: readonly ComposableSlotItem[];
  },
): Record<string, Point> {
  const g = ctx.stage.g;
  const ordered = [...opts.items].sort((a, b) => (a.zIndex ?? 0) - (b.zIndex ?? 0));
  const slotPoints: Record<string, Point> = {};

  for (const item of ordered) {
    const enterT = item.enterAt ?? 0;
    const uEnter = smoothCosine01((ctx.t - enterT) / 0.48);
    if (uEnter <= 0.01) continue;

    const m = item.motion;
    let dx = 0;
    let dy = (1 - uEnter) * -16;
    let rot = 0;
    let scaleMul = 1;
    if (m) {
      const spd = m.speed ?? 0.8;
      const amp = m.amplitude ?? 0.06;
      const ph = m.phase ?? 0;
      if (m.kind === "oscillate" || m.kind === "wave_tentacle" || m.kind === "flap_wing") {
        rot = Math.sin(ctx.t * spd * Math.PI * 2 + ph) * amp;
      } else if (m.kind === "rotate_continuous") {
        rot = ctx.t * spd + ph;
      } else if (m.kind === "slide") {
        const us = smoothCosine01(Math.max(0, ctx.t - enterT) * spd);
        dx += (m.dx ?? 0) * us;
        dy += (m.dy ?? 0) * us;
      } else if (m.kind === "oscillate_slide") {
        const wv = Math.sin(ctx.t * spd * Math.PI * 2 + ph);
        dx += (m.dx ?? 0) * wv;
        dy += (m.dy ?? 0) * wv;
      } else if (m.kind === "pulse_scale") {
        scaleMul = Math.max(0.6, 1 + Math.sin(ctx.t * spd * Math.PI * 2 + ph) * amp);
      }
    }

    const px = opts.cx + item.offsetX + dx;
    const py = opts.cy + item.offsetY + dy;
    slotPoints[item.slotId] = { x: px, y: py };

    const im = ctx.stage.images[item.assetId];
    if (!im) continue;
    const aspect = Math.max(1, im.naturalHeight || im.height) / Math.max(1, im.naturalWidth || im.width);
    const w = item.width * scaleMul;
    const h = w * aspect;

    g.save();
    g.globalAlpha *= uEnter;
    g.translate(px, py);
    if (rot !== 0) g.rotate(rot);
    g.shadowColor = "rgba(22, 16, 12, 0.25)";
    g.shadowBlur = 11;
    g.shadowOffsetX = 3;
    g.shadowOffsetY = 6;
    g.drawImage(im, -w * 0.5, -h * 0.5, w, h);
    g.restore();

    ctx.stage.bounds({
      x: px - w * 0.48,
      y: py - h * 0.48,
      w: w * 0.96,
      h: h * 0.96,
      name: `${item.slotId}:${item.assetId}`,
    });
  }
  return slotPoints;
}
