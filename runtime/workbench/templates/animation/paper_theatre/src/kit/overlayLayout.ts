import type { ShotContext } from "./types";
import { clamp } from "./motion";

export type OverlayBox = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
};

export type OverlayKind =
  | "puppet"
  | "bubble"
  | "callout"
  | "pin"
  | "stamp"
  | "metric"
  | "map_tag"
  | "map_chrome"
  | "fx_badge"
  | "actor_label"
  | "headline"
  | "panel_badge";

export type OverlayBounds = {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
};

export type OverlayEntry = OverlayBox & {
  kind: OverlayKind;
  id?: string;
  text?: string;
};

type NarrativeOverlayLayoutState = {
  key: string;
  entries: OverlayEntry[];
};

const TEXT_OVERLAY_KINDS = new Set<OverlayKind>([
  "bubble",
  "callout",
  "stamp",
  "metric",
  "map_tag",
  "map_chrome",
  "fx_badge",
  "actor_label",
  "headline",
  "panel_badge",
]);

export function makeOverlayBox(cx: number, cy: number, w: number, h: number): OverlayBox {
  const hw = Math.max(0, w) * 0.5;
  const hh = Math.max(0, h) * 0.5;
  return { x1: cx - hw, y1: cy - hh, x2: cx + hw, y2: cy + hh };
}

export function getNarrativeLayoutState(c: ShotContext): NarrativeOverlayLayoutState {
  const stageAny = c.stage as unknown as { __narrativeOverlayLayout?: NarrativeOverlayLayoutState };
  const key = `${c.beat?.id ?? "shot"}:${c.t.toFixed(4)}`;
  if (!stageAny.__narrativeOverlayLayout || stageAny.__narrativeOverlayLayout.key !== key) {
    stageAny.__narrativeOverlayLayout = {
      key,
      entries: [],
    };
  }
  return stageAny.__narrativeOverlayLayout;
}

export function registerOverlayBox(
  c: ShotContext,
  box: OverlayBox,
  kind: OverlayKind,
  meta?: { id?: string; text?: string },
): OverlayEntry {
  const st = getNarrativeLayoutState(c);
  if (meta?.id) {
    const existing = st.entries.find((e) => e.kind === kind && e.id === meta.id);
    if (existing) {
      existing.x1 = box.x1;
      existing.y1 = box.y1;
      existing.x2 = box.x2;
      existing.y2 = box.y2;
      if (meta.text !== undefined) existing.text = meta.text;
      return existing;
    }
  }
  const entry: OverlayEntry = {
    x1: box.x1,
    y1: box.y1,
    x2: box.x2,
    y2: box.y2,
    kind,
    ...(meta?.id !== undefined ? { id: meta.id } : {}),
    ...(meta?.text !== undefined ? { text: meta.text } : {}),
  };
  st.entries.push(entry);
  return entry;
}

export function getOverlayBoxes(
  c: ShotContext,
  kinds?: readonly OverlayKind[],
  opts?: { excludeId?: string },
): OverlayEntry[] {
  const st = getNarrativeLayoutState(c);
  const kindSet = kinds && kinds.length > 0 ? new Set(kinds) : null;
  return st.entries.filter((e) => {
    if (kindSet && !kindSet.has(e.kind)) return false;
    if (opts?.excludeId && e.id === opts.excludeId) return false;
    return true;
  });
}

export function overlapArea(a: OverlayBox, b: OverlayBox, padX = 0, padY = 0): number {
  const x1 = Math.max(a.x1 - padX, b.x1);
  const y1 = Math.max(a.y1 - padY, b.y1);
  const x2 = Math.min(a.x2 + padX, b.x2);
  const y2 = Math.min(a.y2 + padY, b.y2);
  if (x2 <= x1 || y2 <= y1) return 0;
  return (x2 - x1) * (y2 - y1);
}

export function boxesOverlap(a: OverlayBox, b: OverlayBox, padX = 0, padY = 0): boolean {
  return overlapArea(a, b, padX, padY) > 0;
}

function clampCenterToBounds(
  cx: number,
  cy: number,
  w: number,
  h: number,
  bounds: OverlayBounds,
): { cx: number; cy: number } {
  const minCx = bounds.minX + w * 0.5;
  const maxCx = bounds.maxX - w * 0.5;
  const minCy = bounds.minY + h * 0.5;
  const maxCy = bounds.maxY - h * 0.5;
  return {
    cx: minCx <= maxCx ? clamp(cx, minCx, maxCx) : (bounds.minX + bounds.maxX) * 0.5,
    cy: minCy <= maxCy ? clamp(cy, minCy, maxCy) : (bounds.minY + bounds.maxY) * 0.5,
  };
}

export function placeOverlayBox(
  c: ShotContext,
  opts: {
    w: number;
    h: number;
    candidates: ReadonlyArray<{ x: number; y: number }>;
    bounds: OverlayBounds;
    kind: OverlayKind;
    avoidKinds: readonly OverlayKind[];
    padX?: number;
    padY?: number;
    id?: string;
    text?: string;
    excludeId?: string;
    extraObstacles?: ReadonlyArray<OverlayBox>;
    register?: boolean;
  },
): { cx: number; cy: number; box: OverlayBox; hadCollision: boolean } {
  const padX = opts.padX ?? 0;
  const padY = opts.padY ?? 0;
  const obstacles: OverlayBox[] = [
    ...getOverlayBoxes(c, opts.avoidKinds, opts.excludeId ? { excludeId: opts.excludeId } : undefined),
    ...(opts.extraObstacles ?? []),
  ];

  const rawFirst = opts.candidates[0] ?? {
    x: (opts.bounds.minX + opts.bounds.maxX) * 0.5,
    y: (opts.bounds.minY + opts.bounds.maxY) * 0.5,
  };
  const firstClamped = clampCenterToBounds(rawFirst.x, rawFirst.y, opts.w, opts.h, opts.bounds);

  let bestCx = firstClamped.cx;
  let bestCy = firstClamped.cy;
  let bestBox = makeOverlayBox(bestCx, bestCy, opts.w, opts.h);
  let bestPenalty = Number.POSITIVE_INFINITY;
  let bestDist2 = Number.POSITIVE_INFINITY;

  const evalList = opts.candidates.length > 0 ? opts.candidates : [firstClamped];
  const seen = new Set<string>();
  for (const cand of evalList) {
    const cl = clampCenterToBounds(cand.x, cand.y, opts.w, opts.h, opts.bounds);
    const sig = `${Math.round(cl.cx * 2)}:${Math.round(cl.cy * 2)}`;
    if (seen.has(sig)) continue;
    seen.add(sig);

    const box = makeOverlayBox(cl.cx, cl.cy, opts.w, opts.h);
    let penalty = 0;
    for (const obs of obstacles) {
      const a = overlapArea(box, obs, padX, padY);
      if (a > 0) penalty += a;
    }
    const dx = cl.cx - firstClamped.cx;
    const dy = cl.cy - firstClamped.cy;
    const dist2 = dx * dx + dy * dy;

    if (penalty === 0) {
      bestCx = cl.cx;
      bestCy = cl.cy;
      bestBox = box;
      bestPenalty = 0;
      break;
    }
    if (penalty < bestPenalty - 0.5 || (Math.abs(penalty - bestPenalty) <= 0.5 && dist2 < bestDist2)) {
      bestPenalty = penalty;
      bestDist2 = dist2;
      bestCx = cl.cx;
      bestCy = cl.cy;
      bestBox = box;
    }
  }

  if (opts.register !== false) {
    registerOverlayBox(c, bestBox, opts.kind, {
      ...(opts.id !== undefined ? { id: opts.id } : {}),
      ...(opts.text !== undefined ? { text: opts.text } : {}),
    });
  }

  return { cx: bestCx, cy: bestCy, box: bestBox, hadCollision: bestPenalty > 0 };
}

export function getFrameNarrativeOverlayBoxes(c: ShotContext): OverlayEntry[] {
  return getOverlayBoxes(c).filter((e) => TEXT_OVERLAY_KINDS.has(e.kind));
}
