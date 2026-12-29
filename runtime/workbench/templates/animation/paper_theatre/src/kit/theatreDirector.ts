import type { Point, ShotContext } from "./types";
import { clamp, landPose, mix, phase, SPRING, springEase } from "./motion";
import { contactShadow, landGroup } from "./staging";
import {
  foldPanel,
  snapClip,
  tearSheet,
  turnPage,
  unfoldMap,
  unrollTape,
} from "./actions";
import {
  drawPuppetRig,
  type PuppetBeat,
  type PuppetGesture,
  type PuppetMood,
  type PuppetRigSpec,
} from "./puppetRig";
import {
  actStoryPuppetVignette,
  drawStoryPuppet,
  type StoryPuppetActorSpec,
} from "./storyPuppets";
import {
  getOverlayBoxes,
  makeOverlayBox,
  placeOverlayBox,
  registerOverlayBox,
  type OverlayBounds,
} from "./overlayLayout";
import {
  drawAdaptiveRevealOrCompare,
  drawCrossBadge,
  drawEaselStandee,
  drawPapercutCheckBadge,
  drawPapercutPointerLine,
  drawStackedCard,
  drawWarnBadge,
  drawWashiTape,
  fillPaperGrain,
  fitCanvasFontSize,
  roundRectPath,
  splitBalancedCardLines,
} from "./papercutStage";

export type ComicFxKind =
  | "exclamation"
  | "question"
  | "shock_bolts"
  | "sweat_drop"
  | "steam_puff"
  | "sparkle_eureka"
  | "stamp_seal";

export type StoryBackdropTheme =
  | "vienna_snow_street"
  | "hospital_twin_doors"
  | "anatomy_crossroad"
  | "laboratory_bench"
  | "victorian_salon"
  | "teahouse_parlor"
  | "evolution_blueprint"
  | "harbor_bazaar"
  | "stock_exchange_hall"
  | "european_palace_court"
  | "office_cubicle_floor"
  | "railway_terminal_platform"
  | "artisan_workshop_guild"
  | "generic_theatre";

export type ComicPanelSpec = {
  id: string;
  assetId?: string;
  actor?: StoryPuppetActorSpec;
  title?: string;
  stampText?: string;
  fxBadge?: ComicFxKind;
  accent?: string;
  bgColor?: string;
  backdropTheme?: StoryBackdropTheme;
  revealAt?: number;
  speechBubble?: string;
  panDir?: "left" | "right" | "zoom";
};

export type HostBlockingMode =
  | "offstage"
  | "left_walk_in"
  | "left_stand"
  | "right_walk_in"
  | "right_stand"
  | "center_left_inspect"
  | "desk_left"
  | "desk_right"
  | "storyteller_desk"
  | "storyteller_desk_closeup"
  | "standup_mic_left"
  | "standup_mic_closeup"
  | "standup_spotlight_center"
  | "duet_walk_in"
  | "duet_stand"
  | "duet_desk";

export type StagePuppetOptions = {
  blocking: HostBlockingMode;
  rig: PuppetRigSpec;
  speakerId?: string;
  gavelAt?: number;
  fanSnapAt?: number;
  dramaStyle?: "standard" | "storyteller" | "standup";
  punchAt?: number;
  moodPunch?: PuppetMood;
  gesturePunch?: PuppetGesture;
  fxBadge?: ComicFxKind;
  focusTarget?: Point;
  secondaryTarget?: Point;
  moodOpen?: PuppetMood;
  moodPeak?: PuppetMood;
  moodSettle?: PuppetMood;
  warnMode?: boolean;
  at?: number;
  seed?: number;
};

export type DualStagePuppetsOptions = {
  blocking?: "duet_walk_in" | "duet_stand" | "duet_desk";
  leftRig: PuppetRigSpec;
  rightRig: PuppetRigSpec;
  leftSpeakerId?: string;
  rightSpeakerId?: string;
  focusTarget?: Point;
  secondaryTarget?: Point;
  at?: number;
  seed?: number;
};

function smooth01(c: ShotContext, at: number, dur = 0.85): number {
  const p = phase(c.t, at, at + Math.max(0.12, dur));
  return p * p * (3 - 2 * p);
}

/**
 * Draw an asset cutout cleanly fitted inside `(maxW, maxH)` with contact shadow and parabolic landing,
 * WITHOUT repetitive idle sine-wobble.
 */
export function placePhysicalCutout(
  c: ShotContext,
  assetId: string,
  x: number,
  y: number,
  maxW: number,
  opts: {
    maxH?: number;
    at?: number;
    fromDx?: number;
    fromDy?: number;
    rotation?: number;
    lift?: number;
    shadow?: boolean;
  } = {},
): { w: number; h: number; x: number; y: number } | null {
  const at = opts.at ?? 0;
  if (at > 0 && c.t < at) return null;
  const im = c.stage.images[assetId];
  if (!im) return null;
  const maxH = opts.maxH ?? 248;
  const sc = Math.min(maxW / Math.max(1, im.width), maxH / Math.max(1, im.height));
  const effW = Math.round(im.width * sc);
  const effH = Math.round(im.height * sc);
  const safeY = Math.min(y, 502 - effH * 0.5);

  if (at <= 0.01) {
    if (opts.shadow !== false) {
      contactShadow(c.stage, x, Math.min(safeY + effH * 0.48, 514), effW * 0.34, 9, 0.34);
    }
    c.stage.image(assetId, {
      x,
      y: safeY,
      w: effW,
      rotation: opts.rotation ?? 0,
      lift: opts.lift ?? 3,
    });
    return { w: effW, h: effH, x, y: safeY };
  }

  landGroup(
    c.stage,
    c.t,
    at,
    { x: x + (opts.fromDx ?? -24), y: safeY + (opts.fromDy ?? -32), rotation: (opts.rotation ?? 0) - 0.04 },
    { x, y: safeY, rotation: opts.rotation ?? 0 },
    {
      lift: opts.lift ?? 14,
      shadowW: opts.shadow === false ? 0 : effW * 0.32,
      shadowY: Math.min(effH * 0.46, 136),
    },
    (lift) => {
      c.stage.image(assetId, {
        x: 0,
        y: 0,
        w: effW,
        rotation: 0,
        lift: 1 + lift * 0.4,
      });
    },
  );
  return { w: effW, h: effH, x, y: safeY };
}

/**
 * Compact object-anchored paper callout tag (`<= 340px`) with optional leader pointer line
 * directly touching `(anchor.x, anchor.y)`. Replaces bloated PPT right-column ChecklistCards.
 */
export type AnchoredObjectTagOpts = {
  anchor?: Point;
  badge?: string;
  accent?: string;
  fill?: string;
  fg?: string;
  at?: number;
  maxWidth?: number;
  tilt?: number;
  tape?: boolean;
};

type ScreenBox = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  cx: number;
  cy: number;
  w: number;
  h: number;
};

type FrameTagLayoutState = {
  key: string;
  registeredBlockings: Set<string>;
  puppetRects: ScreenBox[];
  pillRects: ScreenBox[];
};

function _getFrameTagLayoutState(c: ShotContext): FrameTagLayoutState {
  const stageAny = c.stage as unknown as { __tagLayoutState?: FrameTagLayoutState };
  const key = `${c.beat?.id ?? "shot"}:${c.t.toFixed(4)}`;
  if (!stageAny.__tagLayoutState || stageAny.__tagLayoutState.key !== key) {
    stageAny.__tagLayoutState = {
      key,
      registeredBlockings: new Set<string>(),
      puppetRects: [],
      pillRects: [],
    };
  }
  return stageAny.__tagLayoutState;
}

function _boxesOverlap(a: ScreenBox, b: ScreenBox, padX = 10, padY = 8): boolean {
  return !(
    a.x2 + padX <= b.x1 ||
    a.x1 - padX >= b.x2 ||
    a.y2 + padY <= b.y1 ||
    a.y1 - padY >= b.y2
  );
}

/**
 * Pre-register the host presenter puppet's occupied stage zone at the start of `render(c)`
 * (under the active shot camera) so object callout pills never overlap or sit behind the host.
 */
export function registerShotLayoutFrame(c: ShotContext, blocking: HostBlockingMode): void {
  const st = _getFrameTagLayoutState(c);
  if (blocking === "offstage" || st.registeredBlockings.has(blocking)) return;
  st.registeredBlockings.add(blocking);

  const pushWorldBox = (wx: number, wy: number, ww: number, wh: number) => {
    const sr = c.stage.worldRect({ x: wx - ww * 0.5, y: wy - wh * 0.5, w: ww, h: wh });
    st.puppetRects.push({
      x1: sr.x,
      y1: sr.y,
      x2: sr.x + sr.w,
      y2: sr.y + sr.h,
      cx: sr.x + sr.w * 0.5,
      cy: sr.y + sr.h * 0.5,
      w: sr.w,
      h: sr.h,
    });
    registerOverlayBox(
      c,
      {
        x1: wx - ww * 0.5,
        y1: wy - wh * 0.5,
        x2: wx + ww * 0.5,
        y2: wy + wh * 0.5,
      },
      "puppet",
      { id: `host:${blocking}:${Math.round(wx)}` },
    );
  };

  if (blocking === "duet_walk_in" || blocking === "duet_stand" || blocking === "duet_desk") {
    const duetW = blocking === "duet_desk" ? 210 : 182;
    pushWorldBox(176, 338, duetW, 298);
    pushWorldBox(1104, 338, duetW, 298);
    return;
  }

  let wx = 196;
  let wy = 334;
  let ww = 176;
  let wh = 296;
  switch (blocking) {
    case "left_walk_in":
    case "left_stand":
      wx = 192;
      wy = 334;
      ww = 186;
      wh = 298;
      break;
    case "standup_mic_left":
      wx = 204;
      wy = 334;
      ww = 204;
      wh = 300;
      break;
    case "standup_mic_closeup":
      wx = 280;
      wy = 330;
      ww = 260;
      wh = 320;
      break;
    case "standup_spotlight_center":
      wx = 640;
      wy = 328;
      ww = 260;
      wh = 324;
      break;
    case "desk_left":
    case "storyteller_desk":
      wx = 212;
      wy = 342;
      ww = 232;
      wh = 294;
      break;
    case "storyteller_desk_closeup":
      wx = 300;
      wy = 348;
      ww = 286;
      wh = 310;
      break;
    case "center_left_inspect":
      wx = 252;
      wy = 334;
      ww = 188;
      wh = 298;
      break;
    case "right_walk_in":
    case "right_stand":
      wx = 1086;
      wy = 334;
      ww = 186;
      wh = 298;
      break;
    case "desk_right":
      wx = 1066;
      wy = 342;
      ww = 224;
      wh = 292;
      break;
  }
  pushWorldBox(wx, wy, ww, wh);
}

export function drawAnchoredObjectTag(
  c: ShotContext,
  label: string,
  tagCenter: Point,
  opts?: AnchoredObjectTagOpts,
): void;
export function drawAnchoredObjectTag(
  c: ShotContext,
  label: string,
  anchor: Point,
  tagCenter: Point,
  opts?: AnchoredObjectTagOpts,
): void;
export function drawAnchoredObjectTag(
  c: ShotContext,
  label: string,
  pointA: Point,
  pointBOrOpts: Point | AnchoredObjectTagOpts = {},
  maybeOpts?: AnchoredObjectTagOpts,
): void {
  const hasTwoPoints =
    maybeOpts !== undefined ||
    (typeof (pointBOrOpts as Point).x === "number" && typeof (pointBOrOpts as Point).y === "number");
  const tagCenter: Point = hasTwoPoints ? (pointBOrOpts as Point) : pointA;
  const opts: AnchoredObjectTagOpts = hasTwoPoints ? (maybeOpts ?? {}) : (pointBOrOpts as AnchoredObjectTagOpts);
  const anchor: Point | undefined = hasTwoPoints ? pointA : opts.anchor;

  const at = opts.at ?? 0.25;
  const trimmedLabel = (label ?? "").trim();
  if (c.t < at || !trimmedLabel) return;
  const p = smooth01(c, at, 0.55);
  const accent = opts.accent ?? "#1f6356";

  // In clean/mute visual-storytelling audit mode, do not clutter stage with empty blank text boxes!
  if (c.clean) return;

  const maxW = opts.maxWidth ?? 332;
  const badge = (opts.badge ?? "").trim();
  const leftPad = badge ? 46 : 20;
  const rightPad = 20;
  const hPad = leftPad + rightPad;
  const maxAvailW = Math.max(88, maxW - hPad);

  const layout = splitBalancedCardLines(c.stage.g, trimmedLabel, maxAvailW, 19.5, 15, 760);
  const cardW = clamp(Math.ceil(layout.maxLineWidth + hPad), badge ? 132 : 104, maxW);
  const innerAvailW = Math.max(64, cardW - hPad);

  // Guarantee zero internal overflow even on unbreakable tokens
  let finalSize = layout.size;
  if (layout.maxLineWidth > innerAvailW + 0.5) {
    const fAll = layout.lines.map((ln) =>
      fitCanvasFontSize(c.stage.g, ln, finalSize, innerAvailW, { minSize: 10, weight: 760 }).size,
    );
    finalSize = Math.min(...fAll);
  }
  const cardH = layout.lines.length > 1 ? Math.max(58, Math.ceil(finalSize * 2.5 + 16)) : 46;

  // Camera-aware screen-space projection & obstacle/sibling collision resolution
  const m = c.stage.g.getTransform();
  const scaleX = Math.max(0.5, Math.hypot(m.a, m.b));
  const scaleY = Math.max(0.5, Math.hypot(m.c, m.d));
  const det = m.a * m.d - m.b * m.c;
  const toScreen = (wx: number, wy: number): Point => ({
    x: m.a * wx + m.c * wy + m.e,
    y: m.b * wx + m.d * wy + m.f,
  });
  const toWorld = (scx: number, scy: number): Point => {
    if (Math.abs(det) < 1e-5) return { x: scx, y: scy };
    const dx = scx - m.e;
    const dy = scy - m.f;
    return {
      x: (m.d * dx - m.c * dy) / det,
      y: (-m.b * dx + m.a * dy) / det,
    };
  };

  const sw = cardW * scaleX;
  const sh = cardH * scaleY;
  // Safe proscenium viewport: clear of 2.5D foreground wings (x < 84 / x > 1196),
  // top stage heading (y < 76), and bottom walnut caption apron (y > 554).
  const minScX = 86 + sw * 0.5;
  const maxScX = 1194 - sw * 0.5;
  const minScY = 108 + sh * 0.5;
  const maxScY = 538 - sh * 0.5;
  if (minScX > maxScX || minScY > maxScY) return;

  const initSc = toScreen(tagCenter.x, tagCenter.y);
  const clampScX = (v: number) => clamp(v, minScX, maxScX);
  const clampScY = (v: number) => clamp(v, minScY, maxScY);
  const makeBox = (cx: number, cy: number): ScreenBox => ({
    x1: cx - sw * 0.5,
    y1: cy - sh * 0.5,
    x2: cx + sw * 0.5,
    y2: cy + sh * 0.5,
    cx,
    cy,
    w: sw,
    h: sh,
  });

  const frameState = _getFrameTagLayoutState(c);
  const hitsObstacle = (box: ScreenBox): boolean => {
    for (const pr of frameState.puppetRects) {
      if (_boxesOverlap(box, pr, 10, 6)) return true;
    }
    for (const qr of frameState.pillRects) {
      if (_boxesOverlap(box, qr, 12, 8)) return true;
    }
    return false;
  };

  let baseX = clampScX(initSc.x);
  const baseY = clampScY(initSc.y);
  // Push clear of left/right presenter puppet first
  for (const pr of frameState.puppetRects) {
    const probe = makeBox(baseX, baseY);
    if (_boxesOverlap(probe, pr, 10, 6)) {
      if (pr.cx < 640) {
        baseX = clampScX(Math.max(baseX, pr.x2 + 12 + sw * 0.5));
      } else {
        baseX = clampScX(Math.min(baseX, pr.x1 - 12 - sw * 0.5));
      }
    }
  }

  const candidates: Array<[number, number]> = [[baseX, baseY]];
  for (const qr of frameState.pillRects) {
    const pushRight = clampScX(qr.x2 + 14 + sw * 0.5);
    const pushLeft = clampScX(qr.x1 - 14 - sw * 0.5);
    if (baseX >= qr.cx) {
      candidates.push([pushRight, baseY], [pushLeft, baseY]);
    } else {
      candidates.push([pushLeft, baseY], [pushRight, baseY]);
    }
    const pushUp = clampScY(qr.y1 - 10 - sh * 0.5);
    const pushDown = clampScY(qr.y2 + 10 + sh * 0.5);
    candidates.push([baseX, pushUp], [baseX, pushDown], [pushRight, pushUp], [pushLeft, pushUp]);
  }
  // Scan evenly across safe horizontal rail at baseY and elevated rail as final fallback
  for (const frac of [0.5, 0.32, 0.68, 0.2, 0.8]) {
    const scanX = mix(minScX, maxScX, frac);
    candidates.push([scanX, baseY], [scanX, clampScY(baseY - sh - 12)]);
  }

  let resolvedBox: ScreenBox | null = null;
  for (const [cx, cy] of candidates) {
    const bx = makeBox(cx, cy);
    if (!hitsObstacle(bx)) {
      resolvedBox = bx;
      break;
    }
  }
  if (!resolvedBox) {
    // If stage already has a primary callout pill and viewport cannot fit a second without collision, skip cleanly!
    if (frameState.pillRects.length > 0) return;
    resolvedBox = makeBox(baseX, baseY);
  }
  frameState.pillRects.push(resolvedBox);

  const worldResolved = toWorld(resolvedBox.cx, resolvedBox.cy);
  const sx = worldResolved.x;
  const sy = worldResolved.y;

  if (anchor) {
    drawPapercutPointerLine(
      c,
      [
        [anchor.x, anchor.y],
        [sx, sy],
      ],
      accent,
      p,
      3.6,
    );
  }

  const scaleP = 0.9 + 0.1 * springEase(Math.min(1, (c.t - at) * 2.4), 120, 17);
  const textCenterX = (leftPad - rightPad) * 0.5;
  const localRegion = {
    x: -cardW * 0.5 + 3,
    y: -cardH * 0.5 + 2,
    w: cardW - 6,
    h: cardH - 4,
    name: trimmedLabel,
  };

  contactShadow(c.stage, sx, sy + cardH * 0.52, cardW * 0.38, 7, 0.25 * p);
  c.stage.group({ x: sx, y: sy, rotation: opts.tilt ?? 0, scale: scaleP, opacity: p }, () => {
    c.stage.paper({
      x: 0,
      y: 0,
      w: cardW,
      h: cardH,
      color: opts.fill ?? "#fcf5e3",
      lift: 3,
      seed: Math.round(sx * 3 + sy),
      name: `tag:${trimmedLabel.slice(0, 12)}`,
    });
    if (opts.tape) {
      drawWashiTape(c, 0, -cardH * 0.5 + 1, 48, 13, -0.05, Math.round(sx), accent);
    }
    const g = c.stage.g;
    if (badge) {
      const bx = -cardW * 0.5 + 22;
      g.save();
      g.fillStyle = accent;
      g.beginPath();
      g.arc(bx, 0, 13, 0, Math.PI * 2);
      g.fill();
      g.strokeStyle = "#fff8e8";
      g.lineWidth = 1.6;
      g.stroke();
      g.restore();
      c.stage.text(badge.slice(0, 4), bx, 1, badge.length >= 3 ? 10.5 : 12.5, "#fff8ea", {
        weight: 800,
        owner: `${badge}:${trimmedLabel}`,
      });
    }
    if (layout.lines.length === 1) {
      c.stage.text(layout.lines[0], textCenterX, 1.5, finalSize, opts.fg ?? "#153b36", {
        weight: 760,
        owner: trimmedLabel,
        region: localRegion,
      });
    } else {
      const lineGap = Math.max(9, Math.round(finalSize * 0.64));
      c.stage.text(layout.lines[0], textCenterX, -lineGap + 1, finalSize, opts.fg ?? "#153b36", {
        weight: 760,
        owner: trimmedLabel,
        region: localRegion,
      });
      c.stage.text(layout.lines[1], textCenterX, lineGap + 1.5, finalSize, opts.fg ?? "#153b36", {
        weight: 760,
        owner: trimmedLabel,
        region: localRegion,
      });
    }
  });
}

/**
 * Expressive multi-zone puppet blocking director with target-aimed IK gaze, pointing,
 * stepping walk-ons, right/left stage variety, desk lectern mode, and true offstage support.
 */
export function actStagePuppet(c: ShotContext, opts: StagePuppetOptions): void {
  if (opts.blocking === "offstage") return;
  registerShotLayoutFrame(c, opts.blocking);
  const at = opts.at ?? 0;
  if (c.t < at) return;
  const localT = Math.max(0, c.t - at);
  const span = Math.max(2.2, c.beat.end - c.beat.start - at);

  const focalA = opts.focusTarget ?? { x: 640, y: 304 };
  const focalB = opts.secondaryTarget ?? { x: focalA.x + 80, y: focalA.y + 24 };

  const beats: PuppetBeat[] = [
    {
      at: 0.0,
      mood: opts.moodOpen ?? (opts.warnMode ? "focus" : "warm"),
      gesture:
        opts.dramaStyle === "standup"
          ? "mic_lean"
          : opts.warnMode
            ? "remind"
            : "open_palm",
      farGesture: "open_assist",
      lookAt: focalA,
      stanceShift: 2,
      event: "puppet_enter_engage",
    },
    ...(opts.gavelAt !== undefined &&
    (opts.blocking === "storyteller_desk" || opts.blocking === "storyteller_desk_closeup")
      ? [
          {
            at: Math.max(0.08, opts.gavelAt - 0.08),
            mood: "focus" as PuppetMood,
            gesture: "gavel_strike" as PuppetGesture,
            farGesture: "counter_balance" as const,
            lookAt: focalA,
            stanceShift: 4,
            event: "puppet_gavel_strike",
          },
        ]
      : []),
    ...(opts.fanSnapAt !== undefined &&
    (opts.blocking === "storyteller_desk" || opts.blocking === "storyteller_desk_closeup")
      ? [
          {
            at: Math.max(0.18, opts.fanSnapAt),
            mood: opts.moodPeak ?? "smirk",
            gesture: "fan_point" as PuppetGesture,
            farGesture: "open_assist" as const,
            lookAt: focalA,
            pointAt: focalA,
            stanceShift: 4,
            blinkOnShift: true,
            event: "puppet_fan_point",
          },
        ]
      : []),
    {
      at: Math.min(1.35, span * 0.25),
      mood: opts.moodPeak ?? "focus",
      gesture: opts.dramaStyle === "standup" ? "shrug" : "point_card",
      farGesture: opts.dramaStyle === "standup" ? "open_assist" : "counter_balance",
      lookAt: focalA,
      ...(opts.dramaStyle === "standup" ? {} : { pointAt: focalA }),
      stanceShift: 5,
      blinkOnShift: true,
      event: "puppet_ik_point_primary",
    },
    ...(opts.punchAt !== undefined
      ? [
          {
            at: Math.max(0.12, opts.punchAt),
            mood: opts.moodPunch ?? (opts.dramaStyle === "standup" ? "deadpan" : "shock"),
            gesture:
              opts.gesturePunch ??
              (opts.dramaStyle === "standup" ? "shrug" : "fan_point"),
            farGesture: "open_assist" as const,
            lookAt: focalA,
            stanceShift: 6,
            blinkOnShift: true,
            event: "puppet_punch_reaction",
          },
        ]
      : []),
    {
      at: Math.min(3.6, span * 0.56),
      mood: opts.warnMode ? "focus" : "neutral",
      gesture: opts.secondaryTarget ? "point_card" : "read_down",
      farGesture: opts.secondaryTarget ? "open_assist" : "rest_down",
      lookAt: focalB,
      ...(opts.secondaryTarget ? { pointAt: focalB } : {}),
      stanceShift: 3,
      blinkOnShift: true,
      event: "puppet_shift_secondary",
    },
    {
      at: Math.min(5.6, span * 0.78),
      mood: opts.moodSettle ?? (opts.warnMode ? "neutral" : "warm"),
      gesture: "open_palm",
      farGesture: "rest_down",
      lookAt: focalA,
      stanceShift: 0,
      blinkOnShift: true,
      event: "puppet_settle_close",
    },
  ];

  const layerShadow = {
    blur: 3.5,
    dx: 1.5,
    dy: 2.5,
    color: "rgba(20, 14, 10, 0.22)",
  };

  if (
    opts.blocking === "desk_left" ||
    opts.blocking === "desk_right" ||
    opts.blocking === "storyteller_desk" ||
    opts.blocking === "storyteller_desk_closeup"
  ) {
    const isRight = opts.blocking === "desk_right";
    const isStoryCloseup = opts.blocking === "storyteller_desk_closeup";
    const isStoryteller = opts.blocking === "storyteller_desk" || isStoryCloseup;
    const px = isRight ? 1066 : isStoryCloseup ? 292 : isStoryteller ? 202 : 210;
    const podiumY = isStoryCloseup ? 452 : 428;
    const puppetW = isStoryCloseup ? 228 : 172;
    const puppetBaseY = isStoryCloseup ? podiumY + 138 : podiumY + 104;

    if (isStoryteller) {
      const gSpot = c.stage.g;
      const prevSpot = c.stage.tracking;
      c.stage.tracking = false;
      gSpot.save();
      const coneHalfW = isStoryCloseup ? 178 : 142;
      const coneGrad = gSpot.createLinearGradient(px, 24, px, podiumY + 40);
      coneGrad.addColorStop(0, "rgba(255, 224, 148, 0.22)");
      coneGrad.addColorStop(0.7, "rgba(255, 210, 125, 0.10)");
      coneGrad.addColorStop(1, "rgba(255, 210, 125, 0.0)");
      gSpot.fillStyle = coneGrad;
      gSpot.beginPath();
      gSpot.moveTo(px - 36, 0);
      gSpot.lineTo(px + 36, 0);
      gSpot.lineTo(px + coneHalfW, podiumY + 40);
      gSpot.lineTo(px - coneHalfW, podiumY + 40);
      gSpot.closePath();
      gSpot.fill();
      gSpot.restore();
      c.stage.tracking = prevSpot;
    }

    drawPuppetRig(c.stage, localT, {
      rig: opts.rig,
      beats,
      x: px,
      y: puppetBaseY,
      width: puppetW,
      spanOrBeat: c.beat,
      cues: c.score?.cues,
      speakerId: opts.speakerId,
      facing: isRight ? "left" : "right",
      clipBottomY: podiumY + 3,
      quantizeFps: 12,
      seed: opts.seed ?? 41,
      layerShadow,
      suppressInlineMoodFx: Boolean(opts.fxBadge),
      context: c,
    });

    const g = c.stage.g;
    const prev = c.stage.tracking;
    c.stage.tracking = false;
    const podiumW = isStoryCloseup ? 286 : isStoryteller ? 224 : 206;
    g.save();
    g.shadowColor = "rgba(28,18,10,0.28)";
    g.shadowBlur = 8;
    g.shadowOffsetY = 3;
    roundRectPath(g, px - podiumW / 2, podiumY, podiumW, 16, 4);
    g.fillStyle = isStoryteller ? "#9b5b36" : "#c08e5c";
    g.fill();
    g.fillStyle = isStoryteller ? "#5f341d" : "#7a5334";
    g.fillRect(px - podiumW / 2 + 12, podiumY + 16, podiumW - 24, 34);
    g.strokeStyle = "#f7e7c8";
    g.lineWidth = 1.8;
    roundRectPath(g, px - podiumW / 2, podiumY, podiumW, 16, 4);
    g.stroke();

    if (isStoryteller) {
      // Folding bamboo-and-paper storyteller fan (`折扇`) with 5 bamboo ribs & brass pivot
      const fanOpenU =
        opts.fanSnapAt !== undefined
          ? clamp((localT - opts.fanSnapAt) / 0.24, 0, 1)
          : 0;
      g.save();
      g.translate(px - (isStoryCloseup ? 74 : 56), podiumY - 3);
      if (fanOpenU > 0.05) {
        const spanAng = 0.16 + fanOpenU * 0.96;
        const rFan = isStoryCloseup ? 44 : 38;
        g.fillStyle = "#f4e6c7";
        g.strokeStyle = "#704a2b";
        g.lineWidth = 1.6;
        g.beginPath();
        g.moveTo(0, 2);
        g.arc(0, 2, rFan, -Math.PI * 0.5 - spanAng * 0.5, -Math.PI * 0.5 + spanAng * 0.5);
        g.closePath();
        g.fill();
        g.stroke();
        g.strokeStyle = "rgba(112, 74, 43, 0.55)";
        g.lineWidth = 1.1;
        for (let rib = -2; rib <= 2; rib++) {
          const rAng = -Math.PI * 0.5 + (rib / 4) * spanAng;
          g.beginPath();
          g.moveTo(0, 2);
          g.lineTo(Math.cos(rAng) * (rFan - 2), 2 + Math.sin(rAng) * (rFan - 2));
          g.stroke();
        }
        g.fillStyle = "#d9b066";
        g.beginPath();
        g.arc(0, 2, 2.8, 0, Math.PI * 2);
        g.fill();
      } else {
        g.rotate(-0.08);
        roundRectPath(g, -30, -5, 60, 8, 3);
        g.fillStyle = "#efe0be";
        g.fill();
        g.strokeStyle = "#704a2b";
        g.lineWidth = 1.3;
        g.stroke();
        g.fillStyle = "#d9b066";
        g.beginPath();
        g.arc(24, -1, 2.2, 0, Math.PI * 2);
        g.fill();
      }
      g.restore();

      // Celadon covered teacup (`盖碗青瓷茶杯`) with saucer, handle & two subtle curved steam wisps
      if (isStoryCloseup) {
        const tx = px + 100;
        const ty = podiumY - 10;
        g.save();
        g.fillStyle = "#d8e0d6";
        g.strokeStyle = "#6c7f72";
        g.lineWidth = 1.3;
        g.beginPath();
        g.ellipse(tx, ty + 10, 17, 4, 0, 0, Math.PI * 2);
        g.fill();
        g.stroke();
        g.strokeStyle = "#7c8f80";
        g.lineWidth = 1.8;
        g.beginPath();
        g.arc(tx + 12, ty + 1, 5, -Math.PI * 0.5, Math.PI * 0.5);
        g.stroke();
        roundRectPath(g, tx - 13, ty - 7, 26, 17, 5);
        g.fillStyle = "#e8eee5";
        g.fill();
        g.strokeStyle = "#6e8275";
        g.lineWidth = 1.4;
        g.stroke();
        g.fillStyle = "#c7d4c6";
        g.fillRect(tx - 11, ty - 6, 22, 3);
        const wisp = Math.sin(localT * 2.4) * 2.2;
        g.strokeStyle = "rgba(255, 248, 232, 0.34)";
        g.lineWidth = 1.5;
        g.lineCap = "round";
        g.beginPath();
        g.moveTo(tx - 4, ty - 11);
        g.bezierCurveTo(tx - 7 + wisp, ty - 16, tx - 1 - wisp, ty - 21, tx - 4 + wisp * 0.5, ty - 26);
        g.moveTo(tx + 4, ty - 11);
        g.bezierCurveTo(tx + 1 - wisp, ty - 16, tx + 7 + wisp, ty - 20, tx + 3, ty - 25);
        g.stroke();
        g.restore();
      }

      // Rosewood Storyteller Gavel (`醒木`) with bevel highlight & double acoustic ripple
      const gavelAt = opts.gavelAt ?? 0.35;
      const gDt = localT - gavelAt;
      let gavelLift = 0;
      if (gDt >= -0.22 && gDt < 0) {
        gavelLift = Math.sin(((gDt + 0.22) / 0.22) * Math.PI * 0.5) * 16;
      } else if (gDt >= 0 && gDt < 0.16) {
        gavelLift = (1 - gDt / 0.16) * -1.6;
      }
      const gx = px + (isStoryCloseup ? 44 : 52);
      const gy = podiumY - 8 - gavelLift;
      g.save();
      g.shadowColor = "rgba(24,12,6,0.32)";
      g.shadowBlur = 4 + gavelLift * 0.25;
      g.shadowOffsetY = 2 + gavelLift * 0.2;
      roundRectPath(g, gx - 24, gy - 7, 48, 14, 3);
      g.fillStyle = "#5c2018";
      g.fill();
      g.fillStyle = "#8a3a29";
      g.fillRect(gx - 21, gy - 5, 42, 4);
      g.strokeStyle = "#f3d39c";
      g.lineWidth = 1.4;
      roundRectPath(g, gx - 24, gy - 7, 48, 14, 3);
      g.stroke();
      g.restore();

      if (gDt >= 0 && gDt <= 0.72) {
        const ripU = clamp(gDt / 0.72, 0, 1);
        g.save();
        for (const [dr, alphaMul] of [[0, 0.72], [-10, 0.42]] as const) {
          const rad = 16 + ripU * 42 + dr;
          if (rad <= 4) continue;
          g.strokeStyle = `rgba(235, 194, 112, ${(1 - ripU) * alphaMul})`;
          g.lineWidth = 2.0 * (1 - ripU * 0.45);
          g.beginPath();
          g.arc(gx, podiumY - 8, rad, Math.PI * 1.12, Math.PI * 1.88);
          g.stroke();
        }
        g.restore();
      }
    }
    g.restore();
    c.stage.tracking = prev;

    if (opts.fxBadge) {
      drawComicFxBadge(c, {
        kind: opts.fxBadge,
        x: px + (isRight ? -puppetW * 0.48 : puppetW * 0.48),
        y: puppetBaseY - puppetW * 1.52,
        at: opts.punchAt ?? opts.gavelAt ?? 0.45,
        scale: isStoryCloseup ? 0.78 : 0.68,
      });
    }
    return;
  }

  const floorY =
    opts.blocking === "standup_mic_closeup"
      ? 514
      : opts.blocking === "standup_spotlight_center"
        ? 512
        : 466;
  let targetX = 198;
  let walkFromX: number | undefined;
  let facing: "left" | "right" = "right";
  let rigW = 148;

  switch (opts.blocking) {
    case "left_walk_in":
      targetX = 198;
      walkFromX = 76;
      facing = "right";
      break;
    case "left_stand":
      targetX = 196;
      facing = "right";
      break;
    case "standup_mic_left":
      targetX = 178;
      facing = "right";
      rigW = 142;
      break;
    case "standup_mic_closeup":
      targetX = 276;
      facing = "right";
      rigW = 214;
      break;
    case "standup_spotlight_center":
      targetX = 640;
      facing = "right";
      rigW = 208;
      break;
    case "right_walk_in":
      targetX = 1082;
      walkFromX = 1196;
      facing = "left";
      break;
    case "right_stand":
      targetX = 1084;
      facing = "left";
      break;
    case "center_left_inspect":
      targetX = 252;
      walkFromX = 152;
      facing = "right";
      rigW = 148;
      break;
  }

  const isStandupMode =
    opts.blocking === "standup_mic_left" ||
    opts.blocking === "standup_mic_closeup" ||
    opts.blocking === "standup_spotlight_center";

  // Warm overhead theatrical spotlight cone for stand-up mic framing
  if (isStandupMode) {
    const gSpot = c.stage.g;
    const prevSpot = c.stage.tracking;
    c.stage.tracking = false;
    gSpot.save();
    const coneHalfW = opts.blocking === "standup_spotlight_center" ? 210 : 148;
    const coneGrad = gSpot.createLinearGradient(targetX, 30, targetX, floorY + 12);
    coneGrad.addColorStop(0, "rgba(255, 226, 152, 0.28)");
    coneGrad.addColorStop(0.65, "rgba(255, 214, 130, 0.12)");
    coneGrad.addColorStop(1, "rgba(255, 214, 130, 0.0)");
    gSpot.fillStyle = coneGrad;
    gSpot.beginPath();
    gSpot.moveTo(targetX - 38, 0);
    gSpot.lineTo(targetX + 38, 0);
    gSpot.lineTo(targetX + coneHalfW, floorY + 14);
    gSpot.lineTo(targetX - coneHalfW, floorY + 14);
    gSpot.closePath();
    gSpot.fill();
    // Pool ring on stage floor
    gSpot.fillStyle = "rgba(255, 230, 168, 0.18)";
    gSpot.beginPath();
    gSpot.ellipse(targetX, floorY + 2, coneHalfW * 0.72, 20, 0, 0, Math.PI * 2);
    gSpot.fill();
    gSpot.restore();
    c.stage.tracking = prevSpot;
  }

  const walkU = walkFromX !== undefined ? clamp(localT / 1.05, 0, 1) : 1;
  const shadowX = walkFromX !== undefined ? mix(walkFromX, targetX, 0.5 - 0.5 * Math.cos(walkU * Math.PI)) : targetX;
  contactShadow(c.stage, shadowX + (facing === "right" ? 4 : -4), floorY, rigW * 0.37, 9, 0.35);

  const rigSolved = drawPuppetRig(c.stage, localT, {
    rig: opts.rig,
    beats,
    x: targetX,
    y: floorY,
    walkFromX,
    walkDuration: 1.05,
    width: rigW,
    spanOrBeat: c.beat,
    cues: c.score?.cues,
    speakerId: opts.speakerId,
    facing,
    quantizeFps: 12,
    seed: opts.seed ?? 37,
    layerShadow,
    suppressInlineMoodFx: Boolean(opts.fxBadge),
    context: c,
  });

  if (isStandupMode) {
    const g = c.stage.g;
    const prev = c.stage.tracking;
    c.stage.tracking = false;
    const mx =
      targetX +
      (opts.blocking === "standup_mic_closeup"
        ? 98
        : opts.blocking === "standup_spotlight_center"
          ? 84
          : 74);
    const myFoot = floorY + 2;
    const myTop = opts.blocking === "standup_mic_closeup" ? 306 : opts.blocking === "standup_spotlight_center" ? 318 : 334;
    contactShadow(c.stage, mx, myFoot, 22, 5, 0.38);
    g.save();
    roundRectPath(g, mx - 20, myFoot - 7, 40, 8, 4);
    g.fillStyle = "#3a3532";
    g.fill();
    g.strokeStyle = "#e8d5b0";
    g.lineWidth = 1.3;
    g.stroke();

    g.strokeStyle = "#c99b53";
    g.lineWidth = 4.2;
    g.beginPath();
    g.moveTo(mx, myFoot - 7);
    g.lineTo(mx, myTop + 14);
    g.stroke();

    g.translate(mx + 2, myTop + 4);
    g.rotate(-0.22);
    roundRectPath(g, -9, -15, 18, 26, 8);
    g.fillStyle = "#d9b066";
    g.fill();
    g.strokeStyle = "#fff5dd";
    g.lineWidth = 1.6;
    g.stroke();

    if (rigSolved.isSpeaking) {
      const waveU = (localT * 2.2) % 1;
      g.strokeStyle = `rgba(255, 232, 165, ${(1 - waveU) * 0.65})`;
      g.lineWidth = 2.0;
      g.beginPath();
      g.arc(0, -2, 16 + waveU * 22, -Math.PI * 0.45, Math.PI * 0.45);
      g.stroke();
    }
    g.restore();
    c.stage.tracking = prev;
  }

  if (opts.fxBadge) {
    drawComicFxBadge(c, {
      kind: opts.fxBadge,
      x: targetX + (facing === "right" ? rigW * 0.52 : -rigW * 0.52),
      y: floorY - rigW * 1.50,
      at: opts.punchAt ?? 0.42,
      scale: rigW > 200 ? 0.78 : 0.68,
    });
  }
}

/**
 * Dual-host crosstalk / stand-up / dialogue stage director (`actDualStagePuppets`):
 * - Isolates mouth visemes strictly by `leftSpeakerId` vs `rightSpeakerId`
 * - Drives turn-aware gestures toward the central apparatus (`focusTarget` / `secondaryTarget`)
 * - Keeps the listening partner alive with cross-stage `lookAt` gaze tracking and acknowledgment nods
 */
export function actDualStagePuppets(c: ShotContext, opts: DualStagePuppetsOptions): void {
  const mode = opts.blocking ?? "duet_stand";
  registerShotLayoutFrame(c, mode);
  const at = opts.at ?? 0;
  if (c.t < at) return;
  const localT = Math.max(0, c.t - at);

  const leftId = opts.leftSpeakerId ?? opts.leftRig.actorId;
  const rightId = opts.rightSpeakerId ?? opts.rightRig.actorId;
  const focalA = opts.focusTarget ?? { x: 640, y: 304 };
  const focalB = opts.secondaryTarget ?? { x: 640, y: 316 };
  const leftFacePt: Point = { x: 204, y: 286 };
  const rightFacePt: Point = { x: 1076, y: 286 };

  const shotStart = c.beat.start + at;
  const shotEnd = c.beat.end;
  const shotCues = (c.score?.cues ?? []).filter(
    (q) => q.end > shotStart + 0.05 && q.start < shotEnd - 0.05,
  );

  const leftBeats: PuppetBeat[] = [];
  const rightBeats: PuppetBeat[] = [];

  // Deduplicate consecutive cues from the same speaker into cohesive dialogue turns
  const turns: Array<{ speaker: string; relStart: number }> = [];
  for (const q of shotCues) {
    const spk = q.speaker ?? leftId;
    const rel = Math.max(0, q.start - shotStart);
    if (!turns.length || turns[turns.length - 1].speaker !== spk) {
      turns.push({ speaker: spk, relStart: rel });
    }
  }

  if (!turns.length) {
    leftBeats.push({
      at: 0,
      mood: "warm",
      gesture: "open_palm",
      farGesture: "open_assist",
      lookAt: focalA,
      stanceShift: 3,
      event: "duet_left_open",
    });
    rightBeats.push({
      at: 0,
      mood: "neutral",
      gesture: "rest",
      farGesture: "rest_down",
      lookAt: focalB,
      stanceShift: -2,
      event: "duet_right_listen",
    });
  } else {
    turns.forEach((turn, idx) => {
      const tAt = idx === 0 ? 0 : turn.relStart;
      const shiftBlink = idx > 0;
      if (turn.speaker === leftId) {
        const pointNow = idx % 2 === 0;
        leftBeats.push({
          at: tAt,
          mood: idx % 3 === 1 ? "focus" : "warm",
          gesture: pointNow ? "point_card" : "open_palm",
          farGesture: pointNow ? "counter_balance" : "open_assist",
          lookAt: idx % 3 === 2 ? rightFacePt : focalA,
          ...(pointNow ? { pointAt: focalA } : {}),
          stanceShift: 4,
          blinkOnShift: shiftBlink,
          event: `duet_left_turn_${idx}`,
        });
        rightBeats.push({
          at: tAt,
          mood: idx % 2 === 0 ? "neutral" : "focus",
          gesture: idx % 3 === 1 ? "read_down" : "rest",
          farGesture: "rest_down",
          lookAt: idx % 2 === 0 ? leftFacePt : focalA,
          stanceShift: -2,
          blinkOnShift: shiftBlink,
          event: `duet_right_listen_${idx}`,
        });
      } else {
        const remindNow = idx % 2 === 1;
        rightBeats.push({
          at: tAt,
          mood: remindNow ? "focus" : "warm",
          gesture: remindNow ? "remind" : "point_card",
          farGesture: remindNow ? "open_assist" : "counter_balance",
          lookAt: idx % 3 === 2 ? leftFacePt : focalB,
          pointAt: focalB,
          stanceShift: 4,
          blinkOnShift: shiftBlink,
          event: `duet_right_turn_${idx}`,
        });
        leftBeats.push({
          at: tAt,
          mood: idx % 2 === 0 ? "warm" : "neutral",
          gesture: idx % 3 === 2 ? "empathy" : "rest",
          farGesture: "rest_down",
          lookAt: idx % 2 === 0 ? rightFacePt : focalB,
          stanceShift: -2,
          blinkOnShift: shiftBlink,
          event: `duet_left_listen_${idx}`,
        });
      }
    });
  }

  const layerShadow = {
    blur: 3.5,
    dx: 1.5,
    dy: 2.5,
    color: "rgba(20, 14, 10, 0.22)",
  };
  const baseSeed = opts.seed ?? 53;

  if (mode === "duet_desk") {
    const leftX = 186;
    const rightX = 1094;
    const podiumY = 428;
    drawPuppetRig(c.stage, localT, {
      rig: opts.leftRig,
      beats: leftBeats,
      x: leftX,
      y: podiumY + 104,
      width: 168,
      spanOrBeat: c.beat,
      cues: c.score?.cues,
      speakerId: leftId,
      facing: "right",
      clipBottomY: podiumY + 3,
      quantizeFps: 12,
      seed: baseSeed,
      layerShadow,
      actorId: leftId,
      context: c,
    });
    drawPuppetRig(c.stage, localT, {
      rig: opts.rightRig,
      beats: rightBeats,
      x: rightX,
      y: podiumY + 104,
      width: 168,
      spanOrBeat: c.beat,
      cues: c.score?.cues,
      speakerId: rightId,
      facing: "left",
      clipBottomY: podiumY + 3,
      quantizeFps: 12,
      seed: baseSeed + 19,
      layerShadow,
      actorId: rightId,
      context: c,
    });

    const g = c.stage.g;
    const prev = c.stage.tracking;
    c.stage.tracking = false;
    for (const [px, topFill, bodyFill] of [
      [leftX, "#b88454", "#734c2f"],
      [rightX, "#8aa69b", "#46685d"],
    ] as const) {
      const pw = 194;
      g.save();
      g.shadowColor = "rgba(24,16,8,0.28)";
      g.shadowBlur = 8;
      g.shadowOffsetY = 3;
      roundRectPath(g, px - pw / 2, podiumY, pw, 14, 4);
      g.fillStyle = topFill;
      g.fill();
      g.fillStyle = bodyFill;
      g.fillRect(px - pw / 2 + 12, podiumY + 14, pw - 24, 28);
      g.strokeStyle = "#f7e7c8";
      g.lineWidth = 1.7;
      roundRectPath(g, px - pw / 2, podiumY, pw, 14, 4);
      g.stroke();
      g.restore();
    }
    c.stage.tracking = prev;
    return;
  }

  const floorY = 466;
  const leftTargetX = 172;
  const rightTargetX = 1108;
  const isWalkIn = mode === "duet_walk_in";
  const leftWalkFrom = isWalkIn ? 66 : undefined;
  const rightWalkFrom = isWalkIn ? 1214 : undefined;
  const rigW = 142;

  const walkU = isWalkIn ? clamp(localT / 1.05, 0, 1) : 1;
  const easeU = 0.5 - 0.5 * Math.cos(walkU * Math.PI);
  const lShadowX = leftWalkFrom !== undefined ? mix(leftWalkFrom, leftTargetX, easeU) : leftTargetX;
  const rShadowX = rightWalkFrom !== undefined ? mix(rightWalkFrom, rightTargetX, easeU) : rightTargetX;
  contactShadow(c.stage, lShadowX + 4, floorY, rigW * 0.36, 9, 0.35);
  contactShadow(c.stage, rShadowX - 4, floorY, rigW * 0.36, 9, 0.35);

  drawPuppetRig(c.stage, localT, {
    rig: opts.leftRig,
    beats: leftBeats,
    x: leftTargetX,
    y: floorY,
    walkFromX: leftWalkFrom,
    walkDuration: 1.05,
    width: rigW,
    spanOrBeat: c.beat,
    cues: c.score?.cues,
    speakerId: leftId,
    facing: "right",
    quantizeFps: 12,
    seed: baseSeed,
    layerShadow,
    actorId: leftId,
    context: c,
  });

  drawPuppetRig(c.stage, localT, {
    rig: opts.rightRig,
    beats: rightBeats,
    x: rightTargetX,
    y: floorY,
    walkFromX: rightWalkFrom,
    walkDuration: 1.05,
    width: rigW,
    spanOrBeat: c.beat,
    cues: c.score?.cues,
    speakerId: rightId,
    facing: "left",
    quantizeFps: 12,
    seed: baseSeed + 19,
    layerShadow,
    actorId: rightId,
    context: c,
  });
}

/**
 * 1. OPEN CHRONICLE CODEX / CLINICAL CASEBOOK (`turnPage` + wax/clinical seal + live ink underline)
 */
export function drawOpenChronicleCodex(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    leftAsset: string;
    rightAsset: string;
    turnAt?: number;
    leftTag?: string;
    rightTag?: string;
    badgeLeft?: string;
    badgeRight?: string;
    accent?: string;
    sealText?: string;
  },
): { leftFocus: Point; rightFocus: Point } {
  const cx = opts.cx ?? 664;
  const cy = opts.cy ?? 310;
  const w = opts.w ?? 740;
  const h = opts.h ?? 346;
  const turnAt = opts.turnAt ?? 0.65;
  const accent = opts.accent ?? "#aa453b";

  // Leather/cloth outer folio binding board
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.translate(cx, cy);
  g.shadowColor = "rgba(24,16,8,0.34)";
  g.shadowBlur = 16;
  g.shadowOffsetY = 7;
  roundRectPath(g, -w * 0.5 - 16, -h * 0.5 - 14, w + 32, h + 28, 16);
  g.fillStyle = "#5c3d28";
  g.fill();
  g.shadowColor = "transparent";
  g.strokeStyle = "#d9b37c";
  g.lineWidth = 2;
  g.stroke();
  // Spine rib shadow
  g.fillStyle = "#3e2718";
  g.fillRect(-10, -h * 0.5 - 14, 20, h + 28);
  g.restore();
  c.stage.tracking = prev;

  // Left open leaf
  c.stage.paper({
    x: cx - w * 0.25 - 3,
    y: cy,
    w: w * 0.49,
    h,
    color: "#faf2df",
    seed: 601,
    lift: 3,
    name: "codex-left-leaf",
  });

  // Animated page turn on right leaf (`actions.ts` turnPage)
  const tp = turnPage(c.stage, c.t, {
    start: turnAt,
    end: turnAt + 1.25,
    x: cx,
    y: cy,
    w,
    h,
    color: "#f6ebd2",
    seed: 607,
  });

  const leftPt = { x: cx - w * 0.25, y: cy - 16 };
  const rightPt = { x: cx + w * 0.25, y: cy - 16 };

  placePhysicalCutout(c, opts.leftAsset, leftPt.x, leftPt.y, w * 0.34, {
    maxH: h * 0.62,
    at: 0.1,
    shadow: true,
  });

  if (tp.progress > 0.42) {
    placePhysicalCutout(c, opts.rightAsset, rightPt.x, rightPt.y, w * 0.34, {
      maxH: h * 0.62,
      at: turnAt + 0.45,
      fromDx: 16,
      fromDy: -16,
      shadow: true,
    });
  }

  // Hand-drawn ink underline & wax/clinical stamp on right page after turn
  const inkP = smooth01(c, turnAt + 1.05, 0.75);
  if (inkP > 0.02) {
    const prevT = c.stage.tracking;
    c.stage.tracking = false;
    g.save();
    g.strokeStyle = accent;
    g.lineWidth = 3.2;
    g.lineCap = "round";
    const x0 = rightPt.x - w * 0.15;
    const x1 = x0 + w * 0.3 * inkP;
    g.beginPath();
    g.moveTo(x0, cy + h * 0.33);
    g.lineTo(x1, cy + h * 0.33);
    g.stroke();

    // Embossed wax / verification seal
    if (inkP > 0.55) {
      const sp = springEase(Math.min(1, (inkP - 0.55) * 2.4), 130, 15);
      const sx = cx + w * 0.41;
      const sy = cy - h * 0.35;
      g.translate(sx, sy);
      g.scale(sp, sp);
      g.fillStyle = accent;
      g.beginPath();
      g.arc(0, 0, 22, 0, Math.PI * 2);
      g.fill();
      g.strokeStyle = "#fff4dc";
      g.lineWidth = 2;
      g.beginPath();
      g.arc(0, 0, 17, 0, Math.PI * 2);
      g.stroke();
    }
    g.restore();
    c.stage.tracking = prevT;
  }

  if (opts.leftTag) {
    drawAnchoredObjectTag(c, opts.leftTag, { x: leftPt.x, y: leftPt.y + 72 }, { x: leftPt.x, y: cy + h * 0.36 }, {
      badge: opts.badgeLeft,
      accent: "#2c5364",
      at: 0.32,
      maxWidth: w * 0.44,
    });
  }
  if (opts.rightTag) {
    drawAnchoredObjectTag(c, opts.rightTag, { x: rightPt.x, y: rightPt.y + 72 }, { x: rightPt.x, y: cy + h * 0.36 }, {
      badge: opts.badgeRight,
      accent,
      at: turnAt + 0.95,
      maxWidth: w * 0.44,
    });
  }

  return { leftFocus: leftPt, rightFocus: rightPt };
}

/**
 * 2. UNFOLDING EXPEDITION / ANATOMICAL ATLAS MAP (`unfoldMap` + compass rose + live route + waypoint pins)
 */
export function drawUnfoldingExpeditionMap(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    waypoints: Array<{
      assetId: string;
      pt: Point;
      tag?: string;
      badge?: string;
    }>;
    accent?: string;
  },
): { startPt: Point; endPt: Point } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 312;
  const w = opts.w ?? 960;
  const h = opts.h ?? 356;
  const accent = opts.accent ?? "#c3934d";

  unfoldMap(c.stage, c.t, {
    start: 0.05,
    end: 1.05,
    x: cx,
    y: cy,
    w,
    h,
    panels: 4,
    color: "#f3e6c8",
    seed: 709,
    label: (s, idx, open) => {
      if (open < 0.35) return;
      const g = s.g;
      const prev = s.tracking;
      s.tracking = false;
      g.save();
      g.strokeStyle = "rgba(122,96,60,0.16)";
      g.lineWidth = 1.1;
      const lw = w / 4;
      for (let gy = -h * 0.36; gy <= h * 0.36; gy += 56) {
        g.beginPath();
        g.moveTo(-lw * 0.44, gy);
        g.lineTo(lw * 0.44, gy);
        g.stroke();
      }
      if (idx === 3) {
        // Tactile paper compass rose on eastern panel
        g.translate(lw * 0.24, -h * 0.32);
        g.strokeStyle = "rgba(138,72,44,0.48)";
        g.lineWidth = 1.8;
        g.beginPath();
        g.arc(0, 0, 22, 0, Math.PI * 2);
        g.stroke();
        g.fillStyle = "rgba(170,69,59,0.65)";
        g.beginPath();
        g.moveTo(0, -26);
        g.lineTo(6, 0);
        g.lineTo(0, -6);
        g.lineTo(-6, 0);
        g.closePath();
        g.fill();
      }
      g.restore();
      s.tracking = prev;
    },
  });

  const pts = opts.waypoints.map((wp) => wp.pt);
  const routeP = smooth01(c, 0.85, 1.6);
  if (pts.length >= 2 && routeP > 0.01) {
    const g = c.stage.g;
    const prev = c.stage.tracking;
    c.stage.tracking = false;
    g.save();
    g.setLineDash([9, 7]);
    g.strokeStyle = "rgba(110,82,48,0.34)";
    g.lineWidth = 3.5;
    g.beginPath();
    pts.forEach((p, i) => (i ? g.lineTo(p.x, p.y) : g.moveTo(p.x, p.y)));
    g.stroke();
    g.setLineDash([]);

    // Live progressive expedition trail
    g.strokeStyle = accent;
    g.lineWidth = 5.5;
    g.lineCap = "round";
    g.lineJoin = "round";
    let rem = routeP * (pts.length - 1);
    let headX = pts[0].x;
    let headY = pts[0].y;
    g.beginPath();
    g.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < pts.length && rem > 0; i++) {
      const seg = Math.min(1, rem);
      headX = mix(pts[i - 1].x, pts[i].x, seg);
      headY = mix(pts[i - 1].y, pts[i].y, seg);
      g.lineTo(headX, headY);
      rem -= 1;
    }
    g.stroke();

    // Traveling brass expedition pin
    g.fillStyle = accent;
    g.beginPath();
    g.arc(headX, headY, 9.5, 0, Math.PI * 2);
    g.fill();
    g.strokeStyle = "#fff8e6";
    g.lineWidth = 2.4;
    g.stroke();
    g.restore();
    c.stage.tracking = prev;
  }

  opts.waypoints.forEach((wp, idx) => {
    const landAt = 0.7 + idx * 0.55;
    placePhysicalCutout(c, wp.assetId, wp.pt.x, wp.pt.y - 18, 186, {
      maxH: 174,
      at: landAt,
      fromDy: -28,
    });
    if (wp.tag) {
      const tagY = wp.pt.y > 312 ? wp.pt.y + 98 : wp.pt.y + 92;
      drawAnchoredObjectTag(c, wp.tag, { x: wp.pt.x, y: wp.pt.y + 42 }, { x: wp.pt.x, y: Math.min(484, tagY) }, {
        badge: wp.badge,
        accent,
        at: landAt + 0.25,
        maxWidth: 288,
      });
    }
  });

  return {
    startPt: pts[0] ?? { x: cx - 220, y: cy },
    endPt: pts[pts.length - 1] ?? { x: cx + 220, y: cy },
  };
}

/**
 * 3. ARTICULATED BALANCE SCALE PARADOX (Real fulcrum, spring-tilting beam, dual suspended pans & weights)
 */
export function drawArticulatedBalanceScale(
  c: ShotContext,
  opts: {
    cx?: number;
    baseY?: number;
    beamWidth?: number;
    leftAsset: string;
    rightAsset: string;
    leftTag?: string;
    rightTag?: string;
    badgeLeft?: string;
    badgeRight?: string;
    /** Negative tilts left heavy, positive tilts right heavy, 0 settles balanced */
    finalTilt?: number;
    accentLeft?: string;
    accentRight?: string;
  },
): { pivotPt: Point; heavyPt: Point } {
  const cx = opts.cx ?? 680;
  const baseY = opts.baseY ?? 442;
  const pillarH = 198;
  const pivotY = baseY - pillarH;
  const halfBeam = (opts.beamWidth ?? 432) * 0.5;

  const dropLeftP = springEase(clamp((c.t - 0.25) / 0.85, 0, 1), 118, 13);
  const dropRightP = springEase(clamp((c.t - 1.35) / 0.95, 0, 1), 112, 13);
  const finalTilt = opts.finalTilt ?? 0.16;
  const currentTilt = -0.15 * dropLeftP * (1 - dropRightP) + finalTilt * dropRightP;

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  // Base pedestal & turned brass/walnut pillar
  contactShadow(c.stage, cx, baseY + 5, 114, 10, 0.5);
  g.save();
  roundRectPath(g, cx - 92, baseY - 18, 184, 22, 8);
  g.fillStyle = "#6e492c";
  g.fill();
  g.strokeStyle = "#f2dec0";
  g.lineWidth = 1.8;
  g.stroke();

  roundRectPath(g, cx - 11, pivotY, 22, pillarH - 16, 6);
  g.fillStyle = "#c8964e";
  g.fill();
  g.strokeStyle = "#fff3d6";
  g.lineWidth = 1.6;
  g.stroke();
  g.restore();

  const cosT = Math.cos(currentTilt);
  const sinT = Math.sin(currentTilt);
  const leftTip = { x: cx - halfBeam * cosT, y: pivotY - halfBeam * sinT };
  const rightTip = { x: cx + halfBeam * cosT, y: pivotY + halfBeam * sinT };
  const hangH = 92;
  const leftPan = { x: leftTip.x, y: leftTip.y + hangH };
  const rightPan = { x: rightTip.x, y: rightTip.y + hangH };

  // Articulated cross-beam
  g.save();
  g.translate(cx, pivotY);
  g.rotate(currentTilt);
  g.shadowColor = "rgba(28,18,8,0.25)";
  g.shadowBlur = 7;
  g.shadowOffsetY = 3;
  roundRectPath(g, -halfBeam - 12, -8, halfBeam * 2 + 24, 16, 8);
  g.fillStyle = "#d9a657";
  g.fill();
  g.strokeStyle = "#fff6e0";
  g.lineWidth = 1.8;
  g.stroke();
  g.beginPath();
  g.arc(0, 0, 14, 0, Math.PI * 2);
  g.fillStyle = "#8a5a36";
  g.fill();
  g.stroke();
  g.restore();

  // Draw suspended cords & brass scale pans (always hanging vertically under gravity!)
  for (const [tip, pan] of [
    [leftTip, leftPan],
    [rightTip, rightPan],
  ] as const) {
    g.save();
    g.strokeStyle = "#8c6d46";
    g.lineWidth = 2.2;
    g.beginPath();
    g.moveTo(tip.x, tip.y);
    g.lineTo(pan.x - 64, pan.y);
    g.moveTo(tip.x, tip.y);
    g.lineTo(pan.x + 64, pan.y);
    g.stroke();

    g.fillStyle = "#cfa054";
    g.beginPath();
    g.arc(pan.x, pan.y - 4, 70, 0.06 * Math.PI, 0.94 * Math.PI);
    g.closePath();
    g.fill();
    g.strokeStyle = "#fff4db";
    g.lineWidth = 1.8;
    g.stroke();
    g.restore();
  }
  c.stage.tracking = prev;
  c.stage.bounds({ x: cx - halfBeam - 76, y: pivotY - 28, w: (halfBeam + 76) * 2, h: baseY - pivotY + 38, name: "动平衡天平机关" });

  placePhysicalCutout(c, opts.leftAsset, leftPan.x, leftPan.y - 58, 158, {
    maxH: 142,
    at: 0.2,
    shadow: false,
  });
  placePhysicalCutout(c, opts.rightAsset, rightPan.x, rightPan.y - 58, 158, {
    maxH: 142,
    at: 1.3,
    fromDx: 22,
    shadow: false,
  });

  if (opts.leftTag) {
    drawAnchoredObjectTag(c, opts.leftTag, { x: leftPan.x, y: leftPan.y + 8 }, { x: cx - 195, y: 492 }, {
      badge: opts.badgeLeft,
      accent: opts.accentLeft ?? "#aa453b",
      at: 0.55,
      maxWidth: 282,
    });
  }
  if (opts.rightTag) {
    drawAnchoredObjectTag(c, opts.rightTag, { x: rightPan.x, y: rightPan.y + 8 }, { x: cx + 195, y: 492 }, {
      badge: opts.badgeRight,
      accent: opts.accentRight ?? "#1f6356",
      at: 1.65,
      maxWidth: 282,
    });
  }

  return {
    pivotPt: { x: cx, y: pivotY + 40 },
    heavyPt: finalTilt >= 0 ? { x: rightPan.x, y: rightPan.y - 45 } : { x: leftPan.x, y: leftPan.y - 45 },
  };
}

/**
 * 4. PEELING STRATA / ANATOMICAL CUTAWAY (`foldPanel` + deep truth reveal underneath surface layer)
 */
export function drawPeelingStrataCutaway(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    surfaceAsset: string;
    deepAsset: string;
    peelAt?: number;
    surfaceTag?: string;
    deepTag?: string;
    badgeSurface?: string;
    badgeDeep?: string;
    accent?: string;
  },
): { centerPt: Point } {
  const cx = opts.cx ?? 684;
  const cy = opts.cy ?? 306;
  const w = opts.w ?? 640;
  const h = opts.h ?? 332;
  const peelAt = opts.peelAt ?? 0.9;
  const accent = opts.accent ?? "#1f6356";

  // Deep stratum / internal mechanism frame
  c.stage.group({ x: cx, y: cy }, () => {
    drawStackedCard(c, w + 24, h + 24, "深层剖面底座", {
      backColor: "#243b38",
      midColor: "#c8b38c",
      faceColor: "#1d3138",
      borderColor: "#d9b779",
      tape: true,
    });
  });

  // Fold-open cover layer (`actions.ts` foldPanel: `from: 1` shut -> `to: 0` cleanly peeled off to the left hinge!)
  const fp = foldPanel(c.stage, c.t, {
    start: peelAt,
    end: peelAt + 1.3,
    from: 1,
    to: 0,
    x: cx,
    y: cy,
    w,
    h,
    color: "#efe2c6",
    inner: "#8c7250",
    seed: 811,
    contents: () => {
      // Deep hidden artifact/organ revealed cleanly at center with zero overlapping flap strip!
      const im = c.stage.images[opts.deepAsset];
      if (im) {
        const sc = Math.min((w * 0.48) / im.width, (h * 0.72) / im.height);
        c.stage.image(opts.deepAsset, {
          x: 0,
          y: -8,
          w: im.width * sc,
          lift: 4,
        });
      }
    },
  });

  // Surface myth/symptom emblem rides physically with the peeling cover flap as it opens toward the left hinge
  if (fp.openness > 0.28) {
    const flapCenterX = cx - w * 0.5 * (1 - fp.openness);
    const flapAlpha = clamp((fp.openness - 0.28) / 0.42, 0, 1);
    c.stage.group({ x: flapCenterX, y: cy, opacity: flapAlpha }, () => {
      const g = c.stage.g;
      g.save();
      g.scale(fp.openness, 1);
      try {
        placePhysicalCutout(c, opts.surfaceAsset, 0, -10, 210, { maxH: 196, shadow: false });
      } finally {
        g.restore();
      }
    });
  }

  if (opts.surfaceTag && c.t < peelAt + 0.6) {
    drawAnchoredObjectTag(c, opts.surfaceTag, { x: cx, y: cy + 60 }, { x: cx, y: cy + h * 0.44 }, {
      badge: opts.badgeSurface,
      accent: "#aa453b",
      at: 0.18,
      maxWidth: 340,
    });
  }
  if (opts.deepTag) {
    drawAnchoredObjectTag(c, opts.deepTag, { x: cx + 44, y: cy + 46 }, { x: cx + 36, y: cy + h * 0.44 }, {
      badge: opts.badgeDeep,
      accent,
      at: peelAt + 0.85,
      maxWidth: 360,
    });
  }

  return { centerPt: { x: cx + 28, y: cy } };
}

/**
 * 5. MAGNIFYING LOUPE MICRO-INSPECTION (Sweeping brass loupe with real 1.48x circular clip zoom!)
 */
export function drawMagnifyingLoupeInspection(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    primaryAsset: string;
    contextAsset?: string;
    clueTag?: string;
    contextTag?: string;
    badgeClue?: string;
    badgeContext?: string;
    accent?: string;
  },
): { loupePt: Point } {
  const cx = opts.cx ?? 660;
  const cy = opts.cy ?? 302;
  const accent = opts.accent ?? "#c3934d";

  // Specimen examination mat
  c.stage.group({ x: cx, y: cy }, () => {
    drawStackedCard(c, 700, 344, "显微勘验台板", {
      faceColor: "#f9f1df",
      borderColor: "#cbb998",
      tape: true,
    });
  });

  const mainX = opts.contextAsset ? cx - 120 : cx - 24;
  const mainPlaced = placePhysicalCutout(c, opts.primaryAsset, mainX, cy - 8, 256, {
    maxH: 238,
    at: 0.05,
  });

  if (opts.contextAsset) {
    placePhysicalCutout(c, opts.contextAsset, cx + 178, cy - 4, 198, {
      maxH: 190,
      at: 0.35,
      fromDx: 24,
    });
  }

  // Sweeping brass-rimmed magnifying glass
  const sweepU = smooth01(c, 0.45, 1.35);
  const lx = mix(mainX - 108, mainX + 24, sweepU);
  const ly = mix(cy + 62, cy - 16, sweepU);
  const r = 94;

  const g = c.stage.g;
  const im = c.stage.images[opts.primaryAsset];
  if (im && mainPlaced) {
    c.stage.clip(
      () => {
        g.beginPath();
        g.arc(lx, ly, r, 0, Math.PI * 2);
      },
      { x: lx - r, y: ly - r, w: r * 2, h: r * 2 },
      () => {
        const prev = c.stage.tracking;
        c.stage.tracking = false;
        g.save();
        g.fillStyle = "#fffaf0";
        g.fillRect(lx - r, ly - r, r * 2, r * 2);
        const zoom = 1.48;
        const zw = mainPlaced.w * zoom;
        const zh = mainPlaced.h * zoom;
        const zx = lx - (lx - mainPlaced.x) * zoom;
        const zy = ly - (ly - mainPlaced.y) * zoom;
        g.drawImage(im, zx - zw * 0.5, zy - zh * 0.5, zw, zh);

        // Precision measurement reticle ticks inside lens
        g.strokeStyle = "rgba(170,69,59,0.42)";
        g.lineWidth = 1.4;
        g.beginPath();
        g.moveTo(lx - 18, ly);
        g.lineTo(lx + 18, ly);
        g.moveTo(lx, ly - 18);
        g.lineTo(lx, ly + 18);
        g.stroke();
        g.restore();
        c.stage.tracking = prev;
      },
    );
  }

  // Brass loupe bezel + walnut handle
  const prevT = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.translate(lx, ly);
  g.shadowColor = "rgba(24,16,8,0.30)";
  g.shadowBlur = 12;
  g.shadowOffsetY = 5;
  // Handle at 42 deg
  g.save();
  g.rotate(0.74);
  roundRectPath(g, r - 4, -10, 96, 20, 8);
  g.fillStyle = "#6e462a";
  g.fill();
  g.strokeStyle = "#f2dfc0";
  g.lineWidth = 1.6;
  g.stroke();
  g.restore();

  g.beginPath();
  g.arc(0, 0, r, 0, Math.PI * 2);
  g.strokeStyle = "#d4a152";
  g.lineWidth = 9;
  g.stroke();
  g.strokeStyle = "#fff6e2";
  g.lineWidth = 2;
  g.stroke();

  // Glass specular crescent
  g.shadowColor = "transparent";
  g.strokeStyle = "rgba(255,255,255,0.48)";
  g.lineWidth = 4;
  g.lineCap = "round";
  g.beginPath();
  g.arc(0, 0, r - 13, -2.35, -1.35);
  g.stroke();
  g.restore();
  c.stage.tracking = prevT;

  if (opts.clueTag) {
    drawAnchoredObjectTag(c, opts.clueTag, { x: lx, y: ly + r * 0.72 }, { x: mainX - 10, y: cy + 168 }, {
      badge: opts.badgeClue,
      accent,
      at: 0.95,
      maxWidth: 330,
      tape: true,
    });
  }
  if (opts.contextTag && opts.contextAsset) {
    drawAnchoredObjectTag(c, opts.contextTag, { x: cx + 178, y: cy + 68 }, { x: cx + 190, y: cy + 168 }, {
      badge: opts.badgeContext,
      accent: "#2c5364",
      at: 1.25,
      maxWidth: 310,
    });
  }

  return { loupePt: { x: lx, y: ly } };
}

/**
 * 6. UNROLLING CHRONOLOGY / CLINICAL TIMELINE SCROLL (`unrollTape` + `snapClip` milestone stations)
 */
export function drawUnrollingChronologyScroll(
  c: ShotContext,
  opts: {
    startX?: number;
    cy?: number;
    length?: number;
    stations: Array<{
      assetId: string;
      tag?: string;
      badge?: string;
    }>;
    accent?: string;
  },
): { firstPt: Point; lastPt: Point } {
  const startX = opts.startX ?? 200;
  const cy = opts.cy ?? 312;
  const length = opts.length ?? 880;
  const accent = opts.accent ?? "#1f6356";

  const up = unrollTape(c.stage, c.t, {
    start: 0.08,
    end: 1.35,
    x: startX,
    y: cy,
    length,
    h: 226,
    color: "#f5e8cc",
    seed: 913,
    ticks: (s, curLen) => {
      const g = s.g;
      const prev = s.tracking;
      s.tracking = false;
      g.save();
      g.strokeStyle = "rgba(116,88,52,0.36)";
      g.lineWidth = 2.6;
      g.beginPath();
      g.moveTo(24, 0);
      g.lineTo(Math.max(26, curLen - 22), 0);
      g.stroke();
      for (let tx = 60; tx < curLen - 24; tx += 76) {
        g.beginPath();
        g.moveTo(tx, -12);
        g.lineTo(tx, 12);
        g.stroke();
      }
      g.restore();
      s.tracking = prev;
    },
  });

  const n = Math.max(1, opts.stations.length);
  const pts: Point[] = [];
  opts.stations.forEach((st, idx) => {
    const frac = n === 1 ? 0.5 : 0.18 + (idx / (n - 1)) * 0.66;
    const sx = startX + length * frac;
    const sy = cy - 18;
    pts.push({ x: sx, y: sy });
    if (up.length >= length * frac - 15) {
      const arriveAt = 0.35 + frac * 1.1;
      placePhysicalCutout(c, st.assetId, sx, sy, 178, {
        maxH: 162,
        at: arriveAt,
      });
      snapClip(c.stage, c.t, {
        closeAt: arriveAt + 0.25,
        x: sx,
        y: cy - 112,
        angle: -0.06 + idx * 0.05,
        color: accent,
      });
      if (st.tag) {
        drawAnchoredObjectTag(c, st.tag, { x: sx, y: cy + 54 }, { x: sx, y: cy + 148 }, {
          badge: st.badge,
          accent,
          at: arriveAt + 0.35,
          maxWidth: 282,
        });
      }
    }
  });

  return {
    firstPt: pts[0] ?? { x: startX + 140, y: cy },
    lastPt: pts[pts.length - 1] ?? { x: startX + length - 140, y: cy },
  };
}

/**
 * 7. SPLIT-WORLD TORN PAPER CONTRAST (`tearSheet` physical deckle rift + counter-seals)
 */
export function drawSplitWorldTornCompare(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    leftAsset: string;
    rightAsset: string;
    leftTag?: string;
    rightTag?: string;
    badgeLeft?: string;
    badgeRight?: string;
    leftMode?: "warn" | "cross" | "neutral";
    rightMode?: "check" | "warn" | "neutral";
  },
): { leftPt: Point; rightPt: Point } {
  const cx = opts.cx ?? 664;
  const cy = opts.cy ?? 298;
  const w = opts.w ?? 820;
  const h = opts.h ?? 336;

  tearSheet(c.stage, c.t, {
    start: 0.2,
    end: 1.15,
    axis: "v",
    x: cx,
    y: cy,
    w,
    h,
    color: "#f4e6cb",
    seed: 1021,
    drawLeft: (s) => {
      const g = s.g;
      const prev = s.tracking;
      s.tracking = false;
      g.save();
      roundRectPath(g, -w * 0.46, -h * 0.44, w * 0.42, h * 0.88, 14);
      g.fillStyle = "rgba(170,69,59,0.10)";
      g.fill();
      g.restore();
      s.tracking = prev;
    },
    drawRight: (s) => {
      const g = s.g;
      const prev = s.tracking;
      s.tracking = false;
      g.save();
      roundRectPath(g, w * 0.04, -h * 0.44, w * 0.42, h * 0.88, 14);
      g.fillStyle = "rgba(31,99,86,0.11)";
      g.fill();
      g.restore();
      s.tracking = prev;
    },
  });

  const leftPt = { x: cx - w * 0.25 - 12, y: cy - 12 };
  const rightPt = { x: cx + w * 0.25 + 12, y: cy - 12 };

  placePhysicalCutout(c, opts.leftAsset, leftPt.x, leftPt.y, 204, { maxH: 196, at: 0.15 });
  placePhysicalCutout(c, opts.rightAsset, rightPt.x, rightPt.y, 204, { maxH: 196, at: 0.48, fromDx: 22 });

  if (c.t > 0.95) {
    if (opts.leftMode === "cross") drawCrossBadge(c, leftPt.x + 76, leftPt.y - 74, 17);
    else if (opts.leftMode === "warn") drawWarnBadge(c, leftPt.x + 76, leftPt.y - 74, 17);

    if (opts.rightMode === "check") {
      drawPapercutCheckBadge(c, rightPt.x + 76, rightPt.y - 74, smooth01(c, 0.95, 0.55));
    } else if (opts.rightMode === "warn") {
      drawWarnBadge(c, rightPt.x + 76, rightPt.y - 74, 17);
    }
  }

  if (opts.leftTag) {
    drawAnchoredObjectTag(c, opts.leftTag, { x: leftPt.x, y: leftPt.y + 72 }, { x: leftPt.x, y: cy + h * 0.44 }, {
      badge: opts.badgeLeft,
      accent: "#aa453b",
      at: 0.55,
      maxWidth: 320,
    });
  }
  if (opts.rightTag) {
    drawAnchoredObjectTag(c, opts.rightTag, { x: rightPt.x, y: rightPt.y + 72 }, { x: rightPt.x, y: cy + h * 0.44 }, {
      badge: opts.badgeRight,
      accent: "#1f6356",
      at: 0.95,
      maxWidth: 320,
    });
  }

  return { leftPt, rightPt };
}

/**
 * 8. CAUSAL DOMINO WORKBENCH (Staggered easel standees + animated physical impulse connectors)
 */
export function drawCausalDominoWorkbench(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    steps: Array<{
      assetId: string;
      tag?: string;
      badge?: string;
      accent?: string;
    }>;
  },
): { firstPt: Point; lastPt: Point } {
  const cx = opts.cx ?? 664;
  const cy = opts.cy ?? 292;
  const steps = opts.steps.slice(0, 3);
  const count = Math.max(2, steps.length);
  const spanW = count === 2 ? 460 : 720;
  const startX = cx - spanW * 0.5;

  const centers: Point[] = [];
  steps.forEach((st, idx) => {
    const sx = startX + (spanW * idx) / Math.max(1, count - 1);
    const sy = cy;
    centers.push({ x: sx, y: sy });
    const at = 0.12 + idx * 0.68;
    if (c.t >= at) {
      const landed = landPose(
        c.t,
        at,
        { x: sx - 24, y: sy - 34, rotation: -0.05 },
        { x: sx, y: sy, rotation: (idx - 1) * 0.018 },
        { lift: 12, preset: SPRING.paper },
      );
      c.stage.group(landed, () => {
        drawEaselStandee(c, 224, 246, `因果立牌-${idx + 1}`, {
          baseColor: st.accent ?? "#8e623d",
          cardColor: "#fcf5e4",
          borderColor: "#d4c3a3",
          seed: 310 + idx * 23,
        });
      });
      placePhysicalCutout(c, st.assetId, sx, sy - 10, 168, {
        maxH: 162,
        at: at + 0.08,
        shadow: false,
      });
      if (st.tag) {
        drawAnchoredObjectTag(c, st.tag, { x: sx, y: sy + 94 }, { x: sx, y: sy + 168 }, {
          badge: st.badge,
          accent: st.accent ?? "#1f6356",
          at: at + 0.28,
          maxWidth: 268,
        });
      }
    }

    if (idx > 0) {
      const prevPt = centers[idx - 1];
      const arrowP = smooth01(c, 0.45 + (idx - 1) * 0.68, 0.55);
      if (arrowP > 0.02) {
        drawPapercutPointerLine(
          c,
          [
            [prevPt.x + 116, prevPt.y],
            [sx - 116, sy],
          ],
          st.accent ?? "#c3934d",
          arrowP,
          5,
        );
      }
    }
  });

  return {
    firstPt: centers[0] ?? { x: cx - 220, y: cy },
    lastPt: centers[centers.length - 1] ?? { x: cx + 220, y: cy },
  };
}

/**
 * 9. DETECTIVE / CLINICAL EVIDENCE PINBOARD (Cork-linen board, polaroid clue cards, clips & red/gold threads)
 */
export function drawDetectiveEvidenceBoard(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    centralAsset: string;
    clueAssets: string[];
    centralTag?: string;
    clueTag?: string;
    badgeCentral?: string;
    badgeClue?: string;
    accent?: string;
  },
): { centerPt: Point } {
  const cx = opts.cx ?? 684;
  const cy = opts.cy ?? 298;
  const accent = opts.accent ?? "#aa453b";

  // Framed cork-linen board
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.translate(cx, cy);
  g.shadowColor = "rgba(24,16,8,0.30)";
  g.shadowBlur = 14;
  g.shadowOffsetY = 6;
  roundRectPath(g, -400, -172, 800, 344, 16);
  g.fillStyle = "#7a5436";
  g.fill();
  g.shadowColor = "transparent";
  roundRectPath(g, -382, -154, 764, 308, 10);
  g.fillStyle = "#d9c5a0";
  g.fill();
  fillPaperGrain(g, -376, -148, 752, 296, 1117, 260, 0.08);
  g.restore();
  c.stage.tracking = prev;

  const clueOffsets: Array<[number, number, number]> = [
    [-242, -32, -0.05],
    [244, -28, 0.045],
  ];
  const clues = opts.clueAssets.slice(0, 2);

  clues.forEach((aid, idx) => {
    const [dx, dy, rot] = clueOffsets[idx];
    const px = cx + dx;
    const py = cy + dy;
    const at = 0.2 + idx * 0.45;
    if (c.t >= at) {
      c.stage.group({ x: px, y: py, rotation: rot }, () => {
        c.stage.paper({
          x: 0,
          y: 0,
          w: 196,
          h: 196,
          color: "#fdf6e7",
          lift: 4,
          seed: 1200 + idx,
          name: `evidence-card-${idx}`,
        });
      });
      placePhysicalCutout(c, aid, px, py, 152, { maxH: 146, at: at + 0.06, rotation: rot, shadow: false });
      snapClip(c.stage, c.t, { closeAt: at + 0.25, x: px, y: py - 94, color: "#8c4a32" });

      const threadP = smooth01(c, 0.9 + idx * 0.35, 0.55);
      drawPapercutPointerLine(
        c,
        [
          [px, py - 84],
          [cx, cy - 98],
        ],
        accent,
        threadP,
        3.5,
      );
    }
  });

  // Central key evidence specimen + reveal/focus
  c.stage.group({ x: cx, y: cy + 6 }, () => {
    c.stage.paper({
      x: 0,
      y: 0,
      w: 232,
      h: 232,
      color: "#fff8eb",
      lift: 6,
      seed: 1299,
      name: "central-evidence",
    });
    drawWashiTape(c, -72, -112, 56, 16, -0.2, 31, accent);
    drawWashiTape(c, 72, -112, 56, 16, 0.2, 47, "#1f6356");
  });
  placePhysicalCutout(c, opts.centralAsset, cx, cy + 8, 188, { maxH: 180, at: 0.65, shadow: false });

  if (opts.centralTag) {
    drawAnchoredObjectTag(c, opts.centralTag, { x: cx, y: cy + 106 }, { x: cx - 140, y: cy + 178 }, {
      badge: opts.badgeCentral,
      accent,
      at: 1.05,
      maxWidth: 330,
    });
  }
  if (opts.clueTag) {
    drawAnchoredObjectTag(c, opts.clueTag, { x: cx + 230, y: cy + 68 }, { x: cx + 200, y: cy + 178 }, {
      badge: opts.badgeClue,
      accent: "#1f6356",
      at: 1.35,
      maxWidth: 310,
    });
  }

  return { centerPt: { x: cx, y: cy } };
}

/**
 * 10. KINETIC PROCEDURAL DIAL / ASTROLABE / CLINICAL GAUGE + 1:1 REVEAL PEDESTAL
 * Gives AI scenes authentic continuous mechanical motion (precession rings, clockwork, BP/dose gauge)
 * paired with aspect-matched 1:1 papercut transformation!
 */
export function drawKineticDialAndRevealStage(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    assetA: string;
    assetB: string;
    revealAt?: number;
    tagA?: string;
    tagB?: string;
    badgeA?: string;
    badgeB?: string;
    accent?: string;
    dark?: boolean;
  },
): { centerPt: Point } {
  const cx = opts.cx ?? 668;
  const cy = opts.cy ?? 308;
  const revealAt = opts.revealAt ?? 0.75;
  const accent = opts.accent ?? "#c3934d";

  // Kinetic rotating brass/cardstock astrolabe / gauge ring behind the 1:1 transformation
  const spin = smooth01(c, 0.1, 2.4);
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  g.save();
  g.translate(cx, cy);
  g.beginPath();
  g.arc(0, 0, 146, 0, Math.PI * 2);
  g.fillStyle = opts.dark ? "rgba(255,244,218,0.07)" : "rgba(31,99,86,0.07)";
  g.fill();
  g.strokeStyle = opts.dark ? "rgba(235,194,112,0.42)" : "rgba(162,122,62,0.46)";
  g.lineWidth = 2.4;
  g.stroke();

  // Rotating tick ring
  g.save();
  g.rotate(spin * Math.PI * 0.42 - 0.2);
  for (let i = 0; i < 24; i++) {
    const ang = (i / 24) * Math.PI * 2;
    const r0 = i % 3 === 0 ? 126 : 134;
    g.beginPath();
    g.moveTo(Math.cos(ang) * r0, Math.sin(ang) * r0);
    g.lineTo(Math.cos(ang) * 142, Math.sin(ang) * 142);
    g.stroke();
  }
  // Sweeping indicator needle
  g.strokeStyle = accent;
  g.lineWidth = 3.6;
  g.beginPath();
  g.moveTo(0, 0);
  g.lineTo(130, 0);
  g.stroke();
  g.fillStyle = accent;
  g.beginPath();
  g.arc(130, 0, 6.2, 0, Math.PI * 2);
  g.fill();
  g.restore();
  g.restore();
  c.stage.tracking = prev;

  drawAdaptiveRevealOrCompare(c, opts.assetA, opts.assetB, cx, cy, 232, revealAt, {
    sec: 1.3,
    maxAspectDiff: 0.28,
  });

  if (opts.tagA) {
    drawAnchoredObjectTag(c, opts.tagA, { x: cx - 72, y: cy + 80 }, { x: cx - 180, y: 492 }, {
      badge: opts.badgeA,
      accent: "#2c5364",
      at: 0.35,
      maxWidth: 304,
    });
  }
  if (opts.tagB) {
    drawAnchoredObjectTag(c, opts.tagB, { x: cx + 72, y: cy + 80 }, { x: cx + 180, y: 492 }, {
      badge: opts.badgeB,
      accent,
      at: revealAt + 0.85,
      maxWidth: 304,
      tape: true,
    });
  }

  return { centerPt: { x: cx, y: cy } };
}

/**
 * Crisp cut-paper comic reaction badge (`exclamation`, `question`, `shock_bolts`,
 * `sweat_drop`, `steam_puff`, `sparkle_eureka`, `stamp_seal`) popping in with damped spring pop.
 */
export function drawComicFxBadge(
  c: ShotContext,
  opts: {
    kind: ComicFxKind;
    x: number;
    y: number;
    at?: number;
    scale?: number;
    accent?: string;
    stampText?: string;
  },
): void {
  const at = opts.at ?? 0.35;
  if (c.t < at) return;
  const dt = c.t - at;
  const pop = springEase(clamp(dt / 0.28, 0, 1), SPRING.card);
  const sc = (opts.scale ?? 1.0) * (0.35 + 0.65 * pop);
  const accent =
    opts.accent ??
    (opts.kind === "exclamation" || opts.kind === "shock_bolts" || opts.kind === "stamp_seal"
      ? "#c43f31"
      : opts.kind === "sweat_drop"
        ? "#4a8cb5"
        : "#c8933e");

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    g.save();
    g.translate(opts.x, opts.y);
    g.scale(sc, sc);
    g.shadowColor = "rgba(22, 12, 8, 0.28)";
    g.shadowBlur = 5;
    g.shadowOffsetY = 2;

    if (opts.kind === "exclamation") {
      // Refined 2.5D narrow papercut vermilion pennant slip (no chunky boxy sign)
      g.rotate(0.12);
      roundRectPath(g, -11, -24, 22, 46, 7);
      g.fillStyle = "#f7ebd1";
      g.fill();
      g.strokeStyle = accent;
      g.lineWidth = 2.0;
      g.stroke();
      g.fillStyle = accent;
      roundRectPath(g, -3.5, -16, 7, 20, 3.5);
      g.fill();
      g.beginPath();
      g.arc(0, 13, 3.6, 0, Math.PI * 2);
      g.fill();
    } else if (opts.kind === "question") {
      g.fillStyle = "#faf1de";
      g.strokeStyle = accent;
      g.lineWidth = 2.4;
      g.beginPath();
      g.arc(0, 0, 20, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      if (!c.clean) {
        c.stage.text("?", 0, 2, 24, accent, { weight: 800 });
      }
    } else if (opts.kind === "shock_bolts") {
      for (let i = 0; i < 3; i++) {
        const ang = -1.05 + i * 0.56;
        g.save();
        g.rotate(ang);
        g.fillStyle = "#ffe8a3";
        g.strokeStyle = accent;
        g.lineWidth = 1.6;
        g.beginPath();
        g.moveTo(0, -6);
        g.lineTo(-4.5, -22);
        g.lineTo(0, -18);
        g.lineTo(4.5, -26);
        g.closePath();
        g.fill();
        g.stroke();
        g.restore();
      }
    } else if (opts.kind === "sweat_drop") {
      const bob = Math.sin(dt * 4.5) * 2.0;
      g.translate(0, bob);
      g.rotate(0.22);
      g.fillStyle = "#f7f3ea";
      g.beginPath();
      g.moveTo(0, -20);
      g.quadraticCurveTo(11, 4, 0, 16);
      g.quadraticCurveTo(-11, 4, 0, -20);
      g.closePath();
      g.fill();
      g.fillStyle = accent;
      g.beginPath();
      g.moveTo(0, -14);
      g.quadraticCurveTo(7.5, 4, 0, 12);
      g.quadraticCurveTo(-7.5, 4, 0, -14);
      g.closePath();
      g.fill();
    } else if (opts.kind === "steam_puff") {
      const drift = Math.sin(dt * 5.2) * 3;
      g.fillStyle = "#f7efe0";
      g.strokeStyle = "#b85543";
      g.lineWidth = 2.4;
      g.beginPath();
      g.arc(-10, drift, 12, 0, Math.PI * 2);
      g.arc(6, -6 - drift * 0.5, 14, 0, Math.PI * 2);
      g.arc(16, 4, 10, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    } else if (opts.kind === "sparkle_eureka") {
      const pulse = 1 + Math.sin(dt * 6.0) * 0.08;
      g.scale(pulse, pulse);
      g.fillStyle = "#f5d375";
      g.strokeStyle = "#9c6d1b";
      g.lineWidth = 2;
      g.beginPath();
      for (let i = 0; i < 8; i++) {
        const ang = (i / 8) * Math.PI * 2;
        const r = i % 2 === 0 ? 24 : 9;
        if (i === 0) g.moveTo(Math.cos(ang) * r, Math.sin(ang) * r);
        else g.lineTo(Math.cos(ang) * r, Math.sin(ang) * r);
      }
      g.closePath();
      g.fill();
      g.stroke();
    } else if (opts.kind === "stamp_seal") {
      const label = (opts.stampText ?? "反转").trim().slice(0, 6);
      const sw = Math.max(82, label.length * 24 + 28);
      g.rotate(-0.14);
      roundRectPath(g, -sw * 0.5, -26, sw, 52, 6);
      g.fillStyle = "rgba(196, 63, 49, 0.94)";
      g.fill();
      g.strokeStyle = "#fff1dc";
      g.lineWidth = 2.6;
      g.stroke();
      roundRectPath(g, -sw * 0.5 + 5, -21, sw - 10, 42, 4);
      g.strokeStyle = "rgba(255, 241, 220, 0.7)";
      g.lineWidth = 1.4;
      g.stroke();
      if (!c.clean && label) {
        c.stage.text(label, 0, 2, 24, "#fff7e8", { weight: 820 });
      }
    }
    g.restore();
  } finally {
    c.stage.tracking = prev;
  }
}

function splitScrollTitleLines(title: string): string[] {
  const clean = title.trim();
  if (clean.includes("\n")) {
    return clean.split(/\n+/).map((s) => s.trim()).filter(Boolean).slice(0, 2);
  }
  if (clean.length <= 11) return [clean];
  const mid = Math.floor(clean.length / 2);
  let best = -1;
  for (let delta = 0; delta <= 4; delta++) {
    for (const pos of [mid - delta, mid + delta]) {
      if (pos > 3 && pos < clean.length - 3 && /[：:·，,、？?！!\s]/.test(clean[pos])) {
        best = pos;
        break;
      }
    }
    if (best > 0) break;
  }
  if (best > 0) {
    const a = clean.slice(0, best).trim();
    const b = clean.slice(best + 1).trim();
    if (a && b) return [a, b];
  }
  return [clean.slice(0, mid), clean.slice(mid)];
}

/**
 * 2.5D illustrated paper punchline / clue card displayed opposite close-up host commentary.
 * All text suppresses cleanly under `c.clean === true`.
 */
export function drawNarrativePointCard(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    stampText?: string;
    headline: string;
    subnote?: string;
    accent?: string;
    at?: number;
  },
): { centerPt: Point } {
  const cx = opts.cx ?? 816;
  const cy = opts.cy ?? 296;
  const w = opts.w ?? 468;
  const h = opts.h ?? 256;
  const accent = opts.accent ?? "#9b2f24";
  const at = opts.at ?? 0.14;
  const u = clamp((c.t - at) / 0.36, 0, 1);
  const ease = springEase(u, SPRING.card);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    g.save();
    g.translate(cx, cy + (1 - ease) * 20);
    g.scale(0.94 + 0.06 * ease, 0.94 + 0.06 * ease);
    g.shadowColor = "rgba(18, 10, 6, 0.32)";
    g.shadowBlur = 16;
    g.shadowOffsetY = 7;

    // Cream layered cardstock backing
    roundRectPath(g, -w * 0.5 + 8, -h * 0.5 + 8, w, h, 14);
    g.fillStyle = "#d9c293";
    g.fill();

    roundRectPath(g, -w * 0.5, -h * 0.5, w, h, 14);
    g.fillStyle = "#f7eed7";
    g.fill();
    g.strokeStyle = accent;
    g.lineWidth = 3;
    g.stroke();

    // Top colored ledger band
    roundRectPath(g, -w * 0.5 + 14, -h * 0.5 + 14, w - 28, 36, 8);
    g.fillStyle = accent;
    g.fill();

    // Inner ruled ornament line
    g.strokeStyle = "rgba(122, 74, 38, 0.35)";
    g.lineWidth = 1.4;
    g.beginPath();
    g.moveTo(-w * 0.5 + 36, h * 0.5 - 52);
    g.lineTo(w * 0.5 - 36, h * 0.5 - 52);
    g.stroke();

    if (!c.clean) {
      const topLabel = (opts.subnote ?? "本回看点").trim().slice(0, 28);
      const topFit = fitCanvasFontSize(g, topLabel, 18, w - 64, { minSize: 12, weight: 760 });
      c.stage.text(topLabel, 0, -h * 0.5 + 33, topFit.size, "#fff4dd", { weight: 760 });

      const lines = splitScrollTitleLines(opts.headline.slice(0, 24));
      if (lines.length === 1) {
        const f = fitCanvasFontSize(g, lines[0], 34, w - 68, { minSize: 24, weight: 820 });
        c.stage.text(lines[0], 0, 10, f.size, "#2a1f16", { weight: 820 });
      } else {
        const f0 = fitCanvasFontSize(g, lines[0], 30, w - 64, { minSize: 22, weight: 820 });
        const f1 = fitCanvasFontSize(g, lines[1], 30, w - 64, { minSize: 22, weight: 820 });
        const sz = Math.min(f0.size, f1.size);
        const y0 = opts.stampText ? 2 : -10;
        const y1 = opts.stampText ? 42 : 32;
        c.stage.text(lines[0], 0, y0, sz, "#2a1f16", { weight: 820 });
        c.stage.text(lines[1], 0, y1, sz, "#2a1f16", { weight: 820 });
      }

      if (opts.stampText) {
        const lbl = opts.stampText.trim().slice(0, 6);
        const lines = splitScrollTitleLines(opts.headline.slice(0, 24));
        const isTwoLine = lines.length > 1;
        const stampFont = isTwoLine ? 17 : 19;
        const sh = isTwoLine ? 32 : 36;
        const sw = Math.max(isTwoLine ? 68 : 76, lbl.length * (isTwoLine ? 19 : 22) + (isTwoLine ? 20 : 24));
        const stampLocalY = -h * 0.5 + (isTwoLine ? 70 : 78);
        const stampLocalX = -w * 0.5 + sw * 0.5 + 22;
        const stampRot = isTwoLine ? -0.08 : -0.12;
        g.save();
        // Place seal strictly on the cream card body below the colored header band (y > -h/2 + 50)
        g.translate(stampLocalX, stampLocalY);
        g.rotate(stampRot);
        roundRectPath(g, -sw * 0.5, -sh * 0.5, sw, sh, 6);
        g.fillStyle = "rgba(196, 63, 49, 0.94)";
        g.fill();
        g.strokeStyle = "#fff1dc";
        g.lineWidth = 2.2;
        g.stroke();
        c.stage.text(lbl, 0, 1, stampFont, "#fff7e8", { weight: 820 });
        g.restore();

        // Register rotated stamp & headline bounds for automated overlap checks
        const cosA = Math.abs(Math.cos(stampRot));
        const sinA = Math.abs(Math.sin(stampRot));
        const effSw = sw * cosA + sh * sinA;
        const effSh = sw * sinA + sh * cosA;
        registerOverlayBox(
          c,
          makeOverlayBox(cx + stampLocalX, cy + stampLocalY, effSw, effSh),
          "stamp",
          { id: "point_card:stamp", text: lbl },
        );
        if (isTwoLine) {
          const f0 = fitCanvasFontSize(g, lines[0], 30, w - 64, { minSize: 22, weight: 820 });
          const f1 = fitCanvasFontSize(g, lines[1], 30, w - 64, { minSize: 22, weight: 820 });
          const sz = Math.min(f0.size, f1.size);
          const hw = Math.max(f0.width, f1.width);
          registerOverlayBox(
            c,
            makeOverlayBox(cx, cy + 20, hw, sz * 2 + 16),
            "headline",
            { id: "point_card:headline", text: lines.join(" ") },
          );
        } else {
          const f = fitCanvasFontSize(g, lines[0], 34, w - 68, { minSize: 24, weight: 820 });
          registerOverlayBox(
            c,
            makeOverlayBox(cx, cy + 10, f.width, f.size + 6),
            "headline",
            { id: "point_card:headline", text: lines[0] },
          );
        }
      }
      c.stage.text("剧场笔记 · 核心悬念", 0, h * 0.5 - 28, 17, "#6b4d34", { weight: 650 });
    }
    g.restore();
  } finally {
    c.stage.tracking = prev;
  }
  return { centerPt: { x: cx, y: cy } };
}

/**
 * Illustrated storybook / pingshu chapter scroll interlude card with rosewood seal & gavel ripple.
 * All text suppresses cleanly under `c.clean === true`.
 */
export function drawChapterScrollInterlude(
  c: ShotContext,
  opts: {
    chapterLabel: string;
    title: string;
    subtitle?: string;
    sealText?: string;
    gavelAt?: number;
    accent?: string;
    dark?: boolean;
  },
): { centerPt: Point; sealPt: Point } {
  // Dodge any registered host presenter puppet so storyteller desk / closeup never occludes the left scroll roller
  const puppets = getOverlayBoxes(c, ["puppet"]);
  let cx = 640;
  let w = 780;
  const cy = 296;
  const h = 290;
  const leftHost = puppets
    .filter((p) => (p.x1 + p.x2) * 0.5 < 640 && p.x2 > 240)
    .sort((a, b) => b.x2 - a.x2)[0];
  const rightHost = puppets
    .filter((p) => (p.x1 + p.x2) * 0.5 >= 640 && p.x1 < 1040)
    .sort((a, b) => a.x1 - b.x1)[0];
  if (leftHost && !rightHost) {
    const minLeft = Math.max(250, leftHost.x2 + 28);
    const maxRight = 1208;
    w = clamp(maxRight - minLeft, 520, 740);
    cx = (minLeft + maxRight) * 0.5;
  } else if (rightHost && !leftHost) {
    const minLeft = 72;
    const maxRight = Math.min(1030, rightHost.x1 - 28);
    w = clamp(maxRight - minLeft, 520, 740);
    cx = (minLeft + maxRight) * 0.5;
  } else if (leftHost && rightHost) {
    const minLeft = Math.max(250, leftHost.x2 + 24);
    const maxRight = Math.min(1030, rightHost.x1 - 24);
    w = clamp(maxRight - minLeft, 480, 740);
    cx = (minLeft + maxRight) * 0.5;
  }
  const accent = opts.accent ?? "#9b2f24";
  const gavelAt = opts.gavelAt ?? 0.32;
  const unfoldU = smooth01(c, 0.04, 0.65);
  const sealU = springEase(clamp((c.t - gavelAt) / 0.3, 0, 1), SPRING.card);
  const titleLinesProbe = splitScrollTitleLines(opts.title);
  const divYProbe = titleLinesProbe.length > 1 ? cy + 52 : cy + 36;
  const subMaxW = Math.max(220, w - 210);
  const sealPt: Point = {
    x: cx + w * 0.5 - 66,
    y: Math.max(divYProbe + 34, cy + h * 0.25),
  };

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    const curW = Math.max(120, w * (0.28 + 0.72 * unfoldU));
    g.save();
    g.shadowColor = "rgba(18, 10, 6, 0.34)";
    g.shadowBlur = 16;
    g.shadowOffsetY = 8;

    // Cream hand-cut scroll sheet
    roundRectPath(g, cx - curW * 0.5, cy - h * 0.5, curW, h, 8);
    g.fillStyle = "#f4e8cd";
    g.fill();
    g.strokeStyle = "#8a5a32";
    g.lineWidth = 3;
    g.stroke();

    // Inner double ink frame
    roundRectPath(g, cx - curW * 0.5 + 16, cy - h * 0.5 + 16, Math.max(40, curW - 32), h - 32, 4);
    g.strokeStyle = "rgba(122, 74, 38, 0.55)";
    g.lineWidth = 1.6;
    g.stroke();

    // Left & right carved wooden scroll rollers
    for (const sx of [cx - curW * 0.5 - 12, cx + curW * 0.5 - 12]) {
      roundRectPath(g, sx, cy - h * 0.5 - 14, 24, h + 28, 10);
      g.fillStyle = "#5c341d";
      g.fill();
      g.strokeStyle = "#d9b066";
      g.lineWidth = 1.8;
      g.stroke();
    }
    g.restore();

    if (!c.clean && unfoldU > 0.45) {
      const alpha = clamp((unfoldU - 0.45) / 0.4, 0, 1);
      g.save();
      g.globalAlpha *= alpha;
      // Chapter ribbon label (larger legible badge)
      const chapW = Math.max(176, opts.chapterLabel.length * 24 + 54);
      roundRectPath(g, cx - chapW * 0.5, cy - 114, chapW, 44, 22);
      g.fillStyle = accent;
      g.fill();
      c.stage.text(opts.chapterLabel.slice(0, 16), cx, cy - 91, 22, "#fff4dd", { weight: 820 });

      // Main chapter title (FIXED fitCanvasFontSize arg order + `.size` extraction + 2-line wrap)
      const titleLines = splitScrollTitleLines(opts.title);
      if (titleLines.length === 1) {
        const fitted = fitCanvasFontSize(g, titleLines[0], 44, w - 130, { minSize: 32, weight: 820 });
        c.stage.text(titleLines[0], cx, cy - 14, fitted.size, "#2a1f16", { weight: 820 });
      } else {
        const f0 = fitCanvasFontSize(g, titleLines[0], 40, w - 130, { minSize: 30, weight: 820 });
        const f1 = fitCanvasFontSize(g, titleLines[1], 40, w - 130, { minSize: 30, weight: 820 });
        const sz = Math.min(f0.size, f1.size);
        c.stage.text(titleLines[0], cx, cy - 36, sz, "#2a1f16", { weight: 820 });
        c.stage.text(titleLines[1], cx, cy + 12, sz, "#2a1f16", { weight: 820 });
      }

      // Antique-gold horizontal divider rule + diamond center ornament
      const divY = titleLines.length > 1 ? cy + 52 : cy + 36;
      g.strokeStyle = "rgba(138, 90, 50, 0.58)";
      g.lineWidth = 1.8;
      g.beginPath();
      g.moveTo(cx - 210, divY);
      g.lineTo(cx - 18, divY);
      g.moveTo(cx + 18, divY);
      g.lineTo(cx + 210, divY);
      g.stroke();
      g.fillStyle = accent;
      g.beginPath();
      g.moveTo(cx, divY - 6);
      g.lineTo(cx + 8, divY);
      g.lineTo(cx, divY + 6);
      g.lineTo(cx - 8, divY);
      g.closePath();
      g.fill();

      if (opts.subtitle) {
        const subClearW = Math.min(subMaxW, Math.max(160, (sealPt.x - 52 - (cx - w * 0.5 + 32)) * 2));
        const subFit = fitCanvasFontSize(g, opts.subtitle, 22, Math.max(160, Math.min(w - 180, subClearW)), { minSize: 15, weight: 650 });
        c.stage.text(opts.subtitle, cx - (subFit.width > subClearW - 12 ? 30 : 0), divY + 34, subFit.size, "#5e4633", { weight: 650 });
      }
      g.restore();
    }
    registerOverlayBox(
      c,
      makeOverlayBox(cx, cy, w + 24, h + 28),
      "headline",
      { id: "chapter_scroll:body", text: opts.title },
    );

    // Rosewood seal stamp (`篆印`) + acoustic gavel ring
    if (c.t >= gavelAt) {
      const gDt = c.t - gavelAt;
      if (gDt <= 0.72) {
        const ru = clamp(gDt / 0.72, 0, 1);
        g.save();
        g.strokeStyle = `rgba(196, 63, 49, ${(1 - ru) * 0.58})`;
        g.lineWidth = 3 * (1 - ru * 0.5);
        g.beginPath();
        g.arc(sealPt.x, sealPt.y, 26 + ru * 64, 0, Math.PI * 2);
        g.stroke();
        g.restore();
      }
      g.save();
      g.translate(sealPt.x, sealPt.y);
      g.scale(0.6 + 0.4 * sealU, 0.6 + 0.4 * sealU);
      g.rotate(-0.08);
      roundRectPath(g, -37, -37, 74, 74, 6);
      g.fillStyle = "#a83226";
      g.fill();
      g.strokeStyle = "#f9ebd0";
      g.lineWidth = 2.6;
      g.stroke();
      if (!c.clean) {
        c.stage.text((opts.sealText ?? "开讲").slice(0, 4), 0, 2, 24, "#fff5df", { weight: 820 });
      }
      g.restore();
    }
  } finally {
    c.stage.tracking = prev;
  }

  return { centerPt: { x: cx, y: cy }, sealPt };
}

/**
 * 2- or 3-panel illustrated comic strip board (`连环画分格递进板`).
 * Panels unfold sequentially left-to-right and host either staged cutout assets or procedural StoryPuppets.
 */
export function drawComicPanelStrip(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    panels: readonly ComicPanelSpec[];
    dark?: boolean;
    focusSweep?: boolean;
  },
): { firstPt: Point; lastPt: Point; panelPts: Point[] } {
  const panels = opts.panels.slice(0, 3);
  const count = Math.max(1, panels.length);
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 302;
  const totalW = opts.w ?? (count === 3 ? 1040 : 860);
  const panelH = opts.h ?? 316;
  const gap = 24;
  const pw = (totalW - gap * (count - 1)) / count;
  const startX = cx - totalW * 0.5;
  const panelPts: Point[] = [];
  const span = Math.max(2.0, c.beat.end - c.beat.start);
  const focusActiveDur = Math.max(0.8, span - 0.55);
  const focusSegDur = focusActiveDur / count;
  const activeFocusIdx =
    opts.focusSweep && count >= 2
      ? Math.min(count - 1, Math.floor(clamp((c.t - 0.2) / Math.max(0.1, focusActiveDur), 0, 0.9999) * count))
      : -1;
  const localFocusPhase =
    activeFocusIdx >= 0 ? clamp((c.t - 0.2 - activeFocusIdx * focusSegDur) / Math.max(0.1, focusSegDur), 0, 1) : 1;

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;

  try {
    panels.forEach((panel, idx) => {
      const px = startX + idx * (pw + gap);
      const py = cy - panelH * 0.5;
      const pCenter: Point = { x: px + pw * 0.5, y: py + panelH * 0.5 };
      panelPts.push(pCenter);

      const revealAt = panel.revealAt ?? idx * 0.62;
      const isRevealed = c.t >= revealAt;
      const u = isRevealed ? clamp((c.t - revealAt) / 0.36, 0, 1) : 0;
      const ease = isRevealed ? springEase(u, SPRING.card) : 1;
      const isFocused = opts.focusSweep && count >= 2 ? idx === activeFocusIdx : true;
      const focusWeight =
        !opts.focusSweep || count < 2
          ? 1
          : isFocused
            ? Math.min(1, 0.35 + localFocusPhase * 2.2)
            : 0;
      const dy = (isRevealed ? (1 - ease) * 14 : 0) - (opts.focusSweep && count >= 2 ? 3.5 * focusWeight : 0);
      const psc = isRevealed ? 0.96 + 0.04 * ease : 1;

      g.save();
      // Draw every panel 100% opaque first (eliminates X-ray joint bleed on unrevealed panels)
      g.translate(pCenter.x, pCenter.y + dy);
      g.scale(psc, psc);
      g.shadowColor = "rgba(18, 12, 8, 0.30)";
      g.shadowBlur = opts.focusSweep && isFocused ? 18 : 12;
      g.shadowOffsetY = opts.focusSweep && isFocused ? 8 : 6;
      roundRectPath(g, -pw * 0.5, -panelH * 0.5, pw, panelH, 10);
      g.fillStyle = "#f9f1de";
      g.fill();
      g.strokeStyle =
        isRevealed && opts.focusSweep && count >= 2 && isFocused
          ? "#e5be70"
          : isRevealed
            ? (panel.accent ?? "#3a2c22")
            : "#7a6e5c";
      g.lineWidth = isRevealed && opts.focusSweep && count >= 2 && isFocused ? 4.2 : isRevealed ? 3.2 : 2.2;
      g.stroke();

      // Inner tinted backdrop well
      roundRectPath(g, -pw * 0.5 + 12, -panelH * 0.5 + 12, pw - 24, panelH - 58, 6);
      g.fillStyle = panel.bgColor ?? (opts.dark ? "#203647" : "#e7dec7");
      g.fill();
      g.restore();

      // Clip interior & draw miniature backdrop scenery + asset or procedural StoryPuppet actor (opaque)
      g.save();
      roundRectPath(g, px + 14, py + 14 + dy, pw - 28, panelH - 60, 5);
      g.clip();
      if (panel.backdropTheme) {
        drawStoryBackdropScenery(g, panel.backdropTheme, px + 14, py + 14 + dy, pw - 28, panelH - 60, c.t);
      } else {
        g.fillStyle = "rgba(122, 80, 50, 0.55)";
        g.fillRect(px + 14, py + panelH - 64 + dy, pw - 28, 22);
      }
      const im = panel.assetId ? c.stage.images[panel.assetId] : undefined;
      const panelInnerBounds: OverlayBounds = {
        minX: px + 18,
        minY: py + 18 + dy,
        maxX: px + pw - 18,
        maxY: py + panelH - 52 + dy,
      };
      if (im) {
        const iw = im.naturalWidth || 1024;
        const ih = im.naturalHeight || 768;
        const innerX = px + 14;
        const innerY = py + 14 + dy;
        const innerW = pw - 28;
        const innerH = panelH - 60;
        const dur = Math.max(0.5, c.beat.end - c.beat.start);
        const kbU = isRevealed ? clamp((c.t - revealAt) / Math.max(1.0, dur - revealAt), 0, 1) : 0;
        const kbScale = 1.04 + kbU * 0.06;
        const panDir = panel.panDir ?? (idx % 3 === 0 ? "left" : idx % 3 === 1 ? "zoom" : "right");
        const panX = panDir === "left" ? mix(8, -8, kbU) : panDir === "right" ? mix(-8, 8, kbU) : 0;
        const panY = panDir === "zoom" ? mix(4, -5, kbU) : 0;
        const coverSc = Math.max(innerW / iw, innerH / ih) * kbScale;
        const dw = iw * coverSc;
        const dh = ih * coverSc;
        g.drawImage(
          im,
          innerX + (innerW - dw) * 0.5 + panX,
          innerY + (innerH - dh) * 0.5 + panY,
          dw,
          dh,
        );
        // Subtle inner-frame storybook vignette
        const vig = g.createRadialGradient(
          pCenter.x,
          innerY + innerH * 0.48,
          Math.min(innerW, innerH) * 0.28,
          pCenter.x,
          innerY + innerH * 0.5,
          Math.max(innerW, innerH) * 0.72,
        );
        vig.addColorStop(0, "rgba(0,0,0,0)");
        vig.addColorStop(1, "rgba(22, 14, 10, 0.24)");
        g.fillStyle = vig;
        g.fillRect(innerX, innerY, innerW, innerH);
      } else if (panel.actor) {
        c.stage.tracking = false;
        // Reserve top-left index badge and top-right fxBadge before actor bubble placement
        registerOverlayBox(c, { x1: px + 14, y1: py + 14 + dy, x2: px + 50, y2: py + 46 + dy }, "panel_badge", { id: `${panel.id}:idx` });
        if (panel.fxBadge && isRevealed) {
          registerOverlayBox(c, makeOverlayBox(px + pw - 38, py + 44 + dy, 36, 36), "fx_badge", { id: `${panel.id}:fx` });
        }
        drawStoryPuppet(
          c,
          {
            ...panel.actor,
            x: pCenter.x,
            y: py + panelH - 58 + dy,
            scale: Math.min(1.0, panel.actor.scale ?? 0.94),
            label: undefined,
            enterAt: 0,
          },
          {
            suppressBubble: Boolean(panel.speechBubble),
            stageBounds: panelInnerBounds,
          },
        );
      } else {
        g.fillStyle = panel.accent ?? "#c3934d";
        g.globalAlpha = 0.28;
        g.beginPath();
        g.arc(pCenter.x, py + panelH * 0.4 + dy, Math.min(pw, panelH) * 0.22, 0, Math.PI * 2);
        g.fill();
      }
      g.restore();

      if (panel.speechBubble && isRevealed && !c.clean) {
        const bTxt = panel.speechBubble.trim().slice(0, 9);
        if (bTxt) {
          const bFont = bTxt.length <= 5 ? 15 : 13;
          const bw = Math.min(pw - 44, Math.max(82, bTxt.length * (bFont + 1) + 22));
          const bh = 28;
          const useUpperBubble = Boolean(panel.actor && !im);
          const placedPB = placeOverlayBox(c, {
            w: bw,
            h: bh,
            candidates: useUpperBubble
              ? [
                  { x: pCenter.x, y: py + 58 + dy },
                  { x: pCenter.x - 16, y: py + 42 + dy },
                  { x: pCenter.x, y: py + 82 + dy },
                  { x: pCenter.x, y: py + panelH - 68 + dy },
                ]
              : [
                  { x: pCenter.x, y: py + panelH - 68 + dy },
                  { x: pCenter.x, y: py + 52 + dy },
                ],
            bounds: panelInnerBounds,
            kind: "bubble",
            avoidKinds: ["panel_badge", "fx_badge", "bubble"],
            padX: 4,
            padY: 4,
            id: `${panel.id}:bubble`,
            text: bTxt,
          });
          const bx = placedPB.cx;
          const by = placedPB.cy;
          g.save();
          g.shadowColor = "rgba(18, 12, 8, 0.34)";
          g.shadowBlur = 6;
          g.shadowOffsetY = 2;
          roundRectPath(g, bx - bw * 0.5, by - bh * 0.5, bw, bh, 9);
          g.fillStyle = "rgba(255, 248, 232, 0.96)";
          g.fill();
          g.strokeStyle = panel.accent ?? "#9b2f24";
          g.lineWidth = 2.0;
          g.stroke();
          g.restore();
          c.stage.text(bTxt, bx, by + 1, bFont, "#2a1f16", { weight: 800 });
        }
      }

      if (panel.fxBadge && isRevealed) {
        drawComicFxBadge(c, {
          kind: panel.fxBadge,
          x: px + pw - 38,
          y: py + 44 + dy,
          at: revealAt + 0.22,
          scale: 0.68,
          accent: panel.accent,
        });
      }

      if (!c.clean) {
        // Numbered comic index badge in top-left corner
        g.save();
        roundRectPath(g, px + 16, py + 16 + dy, 32, 28, 6);
        g.fillStyle = isRevealed ? (panel.accent ?? "#9b2f24") : "#6f6353";
        g.fill();
        c.stage.text(String(idx + 1), px + 32, py + 31.5 + dy, 16, "#fff5df", { weight: 800 });
        g.restore();

        const caption = (panel.title ?? panel.stampText ?? "").trim().slice(0, 10);
        if (caption) {
          const capFit = fitCanvasFontSize(g, caption, 20, pw - 28, { minSize: 15, weight: 780 });
          c.stage.text(caption, pCenter.x, py + panelH - 23 + dy, capFit.size, "#2a1f16", { weight: 780 });
        }
      }

      // Single uniform veil over unrevealed panels (no overlapping semi-transparent joints)
      if (!isRevealed) {
        g.save();
        roundRectPath(g, px, py, pw, panelH, 10);
        g.fillStyle = "rgba(16, 22, 32, 0.54)";
        g.fill();
        g.restore();
      } else if (opts.focusSweep && count >= 2 && focusWeight < 0.95) {
        g.save();
        roundRectPath(g, px, py + dy, pw, panelH, 10);
        g.fillStyle = `rgba(20, 14, 10, ${(0.26 * (1 - focusWeight)).toFixed(3)})`;
        g.fill();
        g.restore();
      }
    });
  } finally {
    c.stage.tracking = prev;
  }

  return {
    firstPt: panelPts[0] ?? { x: cx, y: cy },
    lastPt: panelPts[panelPts.length - 1] ?? { x: cx, y: cy },
    panelPts,
  };
}

function drawStoryBackdropScenery(
  g: CanvasRenderingContext2D,
  theme: StoryBackdropTheme,
  x: number,
  y: number,
  w: number,
  h: number,
  t: number,
): void {
  const floorY = y + h - 42;
  g.save();
  roundRectPath(g, x, y, w, h, 14);
  g.clip();

  // Sky / wall base layer
  const wallColor: Record<StoryBackdropTheme, [string, string]> = {
    vienna_snow_street: ["#1d3247", "#365675"],
    hospital_twin_doors: ["#293d45", "#4c666e"],
    anatomy_crossroad: ["#243342", "#3a566b"],
    laboratory_bench: ["#2c3a32", "#476054"],
    victorian_salon: ["#3c2226", "#64343a"],
    teahouse_parlor: ["#4a3222", "#755033"],
    evolution_blueprint: ["#153048", "#224e73"],
    harbor_bazaar: ["#18364d", "#2c6178"],
    stock_exchange_hall: ["#1b362d", "#335c4b"],
    european_palace_court: ["#3b1d26", "#6b3140"],
    office_cubicle_floor: ["#2a3945", "#486073"],
    railway_terminal_platform: ["#1f2e3a", "#3c5468"],
    artisan_workshop_guild: ["#38261b", "#64442e"],
    generic_theatre: ["#282329", "#473b40"],
  };
  const [cTop, cBot] = wallColor[theme];
  const grad = g.createLinearGradient(0, y, 0, floorY);
  grad.addColorStop(0, cTop);
  grad.addColorStop(1, cBot);
  g.fillStyle = grad;
  g.fillRect(x, y, w, h);

  if (theme === "vienna_snow_street") {
    // Cut-paper European roof silhouettes + hospital stone arch & wrought-iron gate + glowing lamp
    const sideW = Math.min(188, w * 0.20);
    g.fillStyle = "#142231";
    g.fillRect(x, floorY - Math.min(125, h * 0.42), sideW, Math.min(125, h * 0.42));
    g.fillRect(x + w - sideW, floorY - Math.min(138, h * 0.46), sideW, Math.min(138, h * 0.46));
    g.fillStyle = "#d9c9a8";
    if (w > 460) {
      g.fillRect(x + 42, floorY - 88, 24, 34);
      g.fillRect(x + 88, floorY - 88, 24, 34);
      g.fillRect(x + w - 120, floorY - 94, 26, 38);
      // Midground hospital stone archway + iron vertical bars meeting arch curve cleanly
      const ax = x + w * 0.5;
      const aw = Math.min(260, w * 0.34);
      const archR = aw * 0.48;
      const ah = Math.min(148, h * 0.48);
      const archCy = floorY - ah + archR * 0.72;
      g.fillStyle = "#1c2d3f";
      g.beginPath();
      g.arc(ax, archCy, archR, Math.PI, 0);
      g.lineTo(ax + archR, floorY);
      g.lineTo(ax - archR, floorY);
      g.closePath();
      g.fill();
      g.strokeStyle = "#9aa9b8";
      g.lineWidth = 6;
      g.stroke();
      g.strokeStyle = "#2b3d4f";
      g.lineWidth = 1.6;
      g.stroke();
      g.strokeStyle = "#0e1722";
      g.lineWidth = 2.6;
      for (let bx = ax - archR + 14; bx <= ax + archR - 14; bx += 22) {
        const dx = bx - ax;
        const topY = archCy - Math.sqrt(Math.max(0, archR * archR - dx * dx)) + 2;
        g.beginPath();
        g.moveTo(bx, floorY);
        g.lineTo(bx, topY);
        g.stroke();
      }
      g.fillStyle = "#0e1722";
      g.fillRect(ax - archR + 2, archCy + 14, archR * 2 - 4, 5);
    }
    // Warm radial-glow European wrought-iron streetlamp (shift left in narrow comic panels so pole clears centered actor head)
    const lx = w < 460 ? x + w * 0.18 : x + w * 0.5;
    const ly = y + Math.min(92, h * 0.28);
    const halo = g.createRadialGradient(lx, ly, 4, lx, ly, 78);
    halo.addColorStop(0, "rgba(255, 242, 186, 0.72)");
    halo.addColorStop(0.35, "rgba(255, 214, 128, 0.28)");
    halo.addColorStop(1, "rgba(255, 214, 128, 0.0)");
    g.fillStyle = halo;
    g.beginPath();
    g.arc(lx, ly, 78, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "#161d24";
    g.fillRect(lx - 3, ly + 12, 6, floorY - (ly + 12));
    // Lantern glass housing & iron cap
    g.fillStyle = "#fff8dc";
    g.strokeStyle = "#2b2520";
    g.lineWidth = 2.2;
    g.beginPath();
    g.moveTo(lx - 11, ly + 12);
    g.lineTo(lx - 14, ly - 8);
    g.lineTo(lx + 14, ly - 8);
    g.lineTo(lx + 11, ly + 12);
    g.closePath();
    g.fill();
    g.stroke();
    g.fillStyle = "#1c2229";
    g.beginPath();
    g.moveTo(lx - 18, ly - 7);
    g.lineTo(lx, ly - 22);
    g.lineTo(lx + 18, ly - 7);
    g.closePath();
    g.fill();
    // Soft restrained snowfall (14 flakes)
    g.fillStyle = "rgba(255, 250, 240, 0.54)";
    for (let i = 0; i < 14; i++) {
      const fx = x + ((i * 113 + t * (14 + (i % 4) * 5)) % w);
      const fy = y + ((i * 67 + t * (22 + (i % 3) * 7)) % (h - 28));
      g.beginPath();
      g.arc(fx, fy, 1.6 + (i % 3) * 0.7, 0, Math.PI * 2);
      g.fill();
    }
  } else if (theme === "hospital_twin_doors") {
    // Twin symmetrical ward arches (Left Ward I crimson tint vs Right Ward II sage tint)
    for (const [dx, tint] of [
      [x + w * 0.28, "#8c3b32"],
      [x + w * 0.72, "#2f6b5f"],
    ] as const) {
      g.fillStyle = tint;
      g.strokeStyle = "#f2e5cb";
      g.lineWidth = 4;
      g.beginPath();
      g.arc(dx, floorY - 120, 74, Math.PI, 0);
      g.lineTo(dx + 74, floorY);
      g.lineTo(dx - 74, floorY);
      g.closePath();
      g.fill();
      g.stroke();
    }
  } else if (theme === "anatomy_crossroad" || theme === "evolution_blueprint") {
    // Architectural blueprint grid + glowing crossed pipes motif
    g.strokeStyle = "rgba(235, 224, 196, 0.14)";
    g.lineWidth = 1.2;
    for (let gx = x; gx < x + w; gx += 44) {
      g.beginPath();
      g.moveTo(gx, y);
      g.lineTo(gx, floorY);
      g.stroke();
    }
    for (let gy = y; gy < floorY; gy += 44) {
      g.beginPath();
      g.moveTo(x, gy);
      g.lineTo(x + w, gy);
      g.stroke();
    }
    if (theme === "anatomy_crossroad") {
      // Crossed air & food hazard conduits with dashed warning center
      g.strokeStyle = "rgba(224, 152, 78, 0.45)";
      g.lineWidth = 34;
      g.beginPath();
      g.moveTo(x + 90, y + 65);
      g.lineTo(x + w - 90, floorY - 55);
      g.stroke();
      g.strokeStyle = "rgba(104, 186, 206, 0.45)";
      g.beginPath();
      g.moveTo(x + w - 90, y + 65);
      g.lineTo(x + 90, floorY - 55);
      g.stroke();
    }
  } else if (theme === "teahouse_parlor") {
    // Lingnan window lattice + warm hanging lanterns swaying softly
    g.strokeStyle = "rgba(236, 198, 130, 0.25)";
    g.lineWidth = 2;
    g.strokeRect(x + 60, y + 40, w - 120, 145);
    const sway = Math.sin(t * 1.9) * 0.06;
    for (const lx of [x + 120, x + w - 120]) {
      g.save();
      g.translate(lx, y);
      g.rotate(sway);
      g.strokeStyle = "#d9b066";
      g.lineWidth = 2;
      g.beginPath();
      g.moveTo(0, 0);
      g.lineTo(0, 42);
      g.stroke();
      g.fillStyle = "#c44536";
      g.beginPath();
      g.ellipse(0, 62, 22, 26, 0, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#e6b86a";
      g.fillRect(-10, 36, 20, 6);
      g.fillRect(-10, 86, 20, 6);
      g.restore();
    }
  } else if (theme === "laboratory_bench") {
    // Shelved glass silhouette + brass gauge wheel
    g.fillStyle = "#1f2b25";
    g.fillRect(x + 40, floorY - 120, w - 80, 10);
    g.fillStyle = "rgba(182, 224, 212, 0.34)";
    for (let i = 0; i < 4; i++) {
      roundRectPath(g, x + 90 + i * 165, floorY - 165, 32, 45, 8);
      g.fill();
    }
  } else if (theme === "harbor_bazaar") {
    // Night port sea shimmer + sailboat mast silhouettes + striped market awning arches
    const seaY = floorY - Math.min(72, h * 0.24);
    g.fillStyle = "#143044";
    g.fillRect(x, seaY, w, floorY - seaY);
    g.strokeStyle = "rgba(244, 220, 165, 0.22)";
    g.lineWidth = 2;
    for (let i = 0; i < 7; i++) {
      const rx = x + ((i * 140 + Math.sin(t * 1.4 + i) * 16) % w);
      g.beginPath();
      g.moveTo(rx, seaY + 12 + (i % 3) * 15);
      g.lineTo(rx + 46, seaY + 12 + (i % 3) * 15);
      g.stroke();
    }
    // Sailboat masts & triangular sails
    for (const mx of [x + w * 0.22, x + w * 0.74]) {
      g.fillStyle = "#18242e";
      g.fillRect(mx - 2, seaY - 115, 4, 118);
      g.fillStyle = "rgba(245, 232, 200, 0.26)";
      g.beginPath();
      g.moveTo(mx + 2, seaY - 108);
      g.lineTo(mx + 44, seaY - 36);
      g.lineTo(mx + 2, seaY - 22);
      g.closePath();
      g.fill();
    }
    // Striped bazaar canopy at top edge
    const awH = Math.min(34, h * 0.14);
    const segW = Math.max(28, w / 16);
    for (let i = 0; i < 16; i++) {
      g.fillStyle = i % 2 === 0 ? "rgba(186, 78, 56, 0.72)" : "rgba(245, 229, 194, 0.68)";
      g.fillRect(x + i * segW, y, segW + 1, awH);
    }
  } else if (theme === "stock_exchange_hall") {
    // Tall arched ledger windows + wooden quotation chalkboard grid + classical columns
    g.fillStyle = "rgba(22, 42, 34, 0.72)";
    const bx0 = x + w * 0.18;
    const bw0 = w * 0.64;
    const bh0 = Math.min(156, h * 0.50);
    roundRectPath(g, bx0, y + 32, bw0, bh0, 8);
    g.fill();
    g.strokeStyle = "#d9b066";
    g.lineWidth = 3;
    g.stroke();
    g.strokeStyle = "rgba(235, 214, 165, 0.18)";
    g.lineWidth = 1.4;
    for (let row = 1; row <= 4; row++) {
      const ry = y + 32 + (bh0 / 5) * row;
      g.beginPath();
      g.moveTo(bx0 + 18, ry);
      g.lineTo(bx0 + bw0 - 18, ry);
      g.stroke();
    }
    // Subtle ticker bars gently drifting
    const cols = Math.max(4, Math.floor(bw0 / 90));
    for (let i = 0; i < cols; i++) {
      const pulse = 0.5 + 0.5 * Math.sin(t * 1.8 + i * 1.1);
      g.fillStyle = i % 2 === 0 ? "rgba(214, 96, 74, 0.58)" : "rgba(116, 196, 152, 0.58)";
      const barH = 18 + pulse * 44;
      g.fillRect(bx0 + 36 + i * ((bw0 - 72) / cols), y + 32 + bh0 - 18 - barH, 16, barH);
    }
    // Side classical columns
    g.fillStyle = "#243d32";
    g.fillRect(x + 28, y, 36, floorY - y);
    g.fillRect(x + w - 64, y, 36, floorY - y);
  } else if (theme === "european_palace_court") {
    // Crimson/gold wainscoting + arched hall mirrors + gently swaying chandelier
    g.strokeStyle = "rgba(224, 188, 120, 0.34)";
    g.lineWidth = 2.4;
    for (const mx of [x + w * 0.24, x + w * 0.5, x + w * 0.76]) {
      const mw = Math.min(92, w * 0.14);
      const mh = Math.min(165, h * 0.54);
      g.fillStyle = "rgba(242, 224, 184, 0.12)";
      g.beginPath();
      g.arc(mx, floorY - mh + mw * 0.5, mw * 0.5, Math.PI, 0);
      g.lineTo(mx + mw * 0.5, floorY - 22);
      g.lineTo(mx - mw * 0.5, floorY - 22);
      g.closePath();
      g.fill();
      g.stroke();
    }
    // Chandelier swaying gently at top center
    const sway = Math.sin(t * 1.4) * 0.04;
    g.save();
    g.translate(x + w * 0.5, y);
    g.rotate(sway);
    g.strokeStyle = "#e2bc6b";
    g.lineWidth = 2.2;
    g.beginPath();
    g.moveTo(0, 0);
    g.lineTo(0, 38);
    g.stroke();
    g.beginPath();
    g.moveTo(-48, 44);
    g.quadraticCurveTo(0, 62, 48, 44);
    g.stroke();
    g.fillStyle = "rgba(255, 240, 186, 0.85)";
    for (const lx of [-42, -16, 16, 42]) {
      g.beginPath();
      g.arc(lx, 42, 5, 0, Math.PI * 2);
      g.fill();
    }
    g.restore();
  } else if (theme === "office_cubicle_floor") {
    // Cool slate office blinds + modular cubicle divider silhouettes + ceiling strip lights
    g.fillStyle = "rgba(182, 212, 230, 0.14)";
    g.fillRect(x + 48, y + 26, w - 96, Math.min(130, h * 0.42));
    g.strokeStyle = "rgba(232, 240, 246, 0.18)";
    g.lineWidth = 1.6;
    const winH = Math.min(130, h * 0.42);
    for (let by = y + 36; by < y + 26 + winH; by += 16) {
      g.beginPath();
      g.moveTo(x + 48, by);
      g.lineTo(x + w - 48, by);
      g.stroke();
    }
    // Overhead fluorescent strips
    g.fillStyle = "rgba(236, 246, 255, 0.48)";
    for (const fx of [x + w * 0.28, x + w * 0.72]) {
      roundRectPath(g, fx - 64, y + 10, 128, 7, 3);
      g.fill();
    }
    // Cubicle partition walls
    g.fillStyle = "#364957";
    g.fillRect(x + 28, floorY - 82, Math.min(190, w * 0.24), 82);
    g.fillRect(x + w - Math.min(218, w * 0.24 + 28), floorY - 82, Math.min(190, w * 0.24), 82);
    g.fillStyle = "#6c8496";
    g.fillRect(x + 28, floorY - 82, Math.min(190, w * 0.24), 5);
    g.fillRect(x + w - Math.min(218, w * 0.24 + 28), floorY - 82, Math.min(190, w * 0.24), 5);
  } else if (theme === "railway_terminal_platform") {
    // Cast-iron vaulted station arch + big station clock + drifting steam puffs
    g.strokeStyle = "rgba(182, 200, 214, 0.28)";
    g.lineWidth = 5;
    g.beginPath();
    g.arc(x + w * 0.5, floorY - 40, Math.min(w * 0.46, h * 0.85), Math.PI, 0);
    g.stroke();
    g.lineWidth = 2;
    g.beginPath();
    g.arc(x + w * 0.5, floorY - 40, Math.min(w * 0.34, h * 0.65), Math.PI, 0);
    g.stroke();
    // Hanging station clock
    const clX = x + w * 0.5;
    const clY = y + Math.min(72, h * 0.26);
    g.fillStyle = "#f4ebd5";
    g.strokeStyle = "#d9b066";
    g.lineWidth = 4;
    g.beginPath();
    g.arc(clX, clY, 26, 0, Math.PI * 2);
    g.fill();
    g.stroke();
    g.strokeStyle = "#2b2420";
    g.lineWidth = 2.4;
    g.beginPath();
    g.moveTo(clX, clY);
    g.lineTo(clX, clY - 16);
    g.moveTo(clX, clY);
    g.lineTo(clX + Math.cos(t * 0.35) * 14, clY + Math.sin(t * 0.35) * 14);
    g.stroke();
    // Soft steam wisps rising from platform edge
    g.fillStyle = "rgba(235, 240, 245, 0.14)";
    for (let i = 0; i < 6; i++) {
      const sx = x + ((i * 155 + t * 18) % w);
      const sy = floorY - 22 - ((t * 14 + i * 23) % 72);
      g.beginPath();
      g.arc(sx, sy, 22 + (i % 3) * 10, 0, Math.PI * 2);
      g.fill();
    }
  } else if (theme === "artisan_workshop_guild") {
    // Stone masonry shelves + warm kiln glow + silhouette gear wheel
    const glowX = x + w * 0.5;
    const glowY = floorY - 62;
    const kGrad = g.createRadialGradient(glowX, glowY, 12, glowX, glowY, 145);
    kGrad.addColorStop(0, "rgba(244, 152, 68, 0.48)");
    kGrad.addColorStop(0.55, "rgba(196, 86, 42, 0.18)");
    kGrad.addColorStop(1, "rgba(196, 86, 42, 0)");
    g.fillStyle = kGrad;
    g.beginPath();
    g.arc(glowX, glowY, 145, 0, Math.PI * 2);
    g.fill();
    // Background kiln arch
    g.fillStyle = "#2b1c14";
    g.strokeStyle = "#b88a54";
    g.lineWidth = 3;
    g.beginPath();
    g.arc(glowX, floorY - 52, 56, Math.PI, 0);
    g.lineTo(glowX + 56, floorY);
    g.lineTo(glowX - 56, floorY);
    g.closePath();
    g.fill();
    g.stroke();
    // Glass vessels & shelves
    g.fillStyle = "#3c271c";
    g.fillRect(x + 42, floorY - 122, Math.min(180, w * 0.24), 8);
    g.fillRect(x + w - Math.min(222, w * 0.24 + 42), floorY - 122, Math.min(180, w * 0.24), 8);
    g.fillStyle = "rgba(232, 206, 152, 0.34)";
    for (let i = 0; i < 3; i++) {
      roundRectPath(g, x + 64 + i * 44, floorY - 154, 20, 32, 6);
      g.fill();
    }
  } else {
    // Classic theatre pleated drape arcs
    g.fillStyle = "rgba(217, 176, 102, 0.09)";
    for (let cx = x + 60; cx < x + w; cx += 110) {
      g.beginPath();
      g.arc(cx, y, 70, 0, Math.PI);
      g.fill();
    }
  }

  // Ground wooden stage plank floor
  g.fillStyle = "#7a5032";
  g.fillRect(x, floorY, w, h - (floorY - y));
  g.fillStyle = "#b58352";
  g.fillRect(x, floorY, w, 6);
  g.restore();
}

/**
 * Inner-arch 2.5D papercut theatre box stage combining layered scenery, parallax atmosphere,
 * articulated procedural `StoryPuppet` actors, optional cutout prop, and clean metric placard.
 */
export function drawStoryPuppetTheatreStage(
  c: ShotContext,
  opts: {
    backdropTheme: StoryBackdropTheme;
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    actors: readonly StoryPuppetActorSpec[];
    propAssetId?: string;
    evidenceMetric?: string;
    metricLabel?: string;
    fxBadges?: readonly {
      kind: ComicFxKind;
      x?: number;
      y?: number;
      anchorActorId?: string;
      at?: number;
      stampText?: string;
    }[];
    dark?: boolean;
  },
): { leftPt: Point; centerPt: Point; rightPt: Point; actorHeadPts: Record<string, Point> } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 304;
  const boxW = opts.w ?? 940;
  const boxH = opts.h ?? 382;
  const bx = cx - boxW * 0.5;
  const by = Math.max(92, cy - boxH * 0.5);
  const floorY = by + boxH - 42;

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    // Outer thick cardstock proscenium arch shadow
    g.save();
    g.shadowColor = "rgba(16, 10, 6, 0.36)";
    g.shadowBlur = 18;
    g.shadowOffsetY = 8;
    roundRectPath(g, bx - 10, by - 10, boxW + 20, boxH + 20, 18);
    g.fillStyle = "#3f2419";
    g.fill();
    g.strokeStyle = "#e0bc78";
    g.lineWidth = 3;
    g.stroke();
    g.restore();

    drawStoryBackdropScenery(g, opts.backdropTheme, bx, by, boxW, boxH, c.t);

    if (opts.propAssetId && c.stage.images[opts.propAssetId]) {
      placePhysicalCutout(c, opts.propAssetId, cx, by + 168, 220, 190, { at: 0.12 });
    }
  } finally {
    c.stage.tracking = prev;
  }

  // Pre-register top-right metric placard BEFORE laying out actors/bubbles/fxBadges so nothing collides with it
  const innerBounds: OverlayBounds = {
    minX: bx + 12,
    minY: by + 12,
    maxX: bx + boxW - 12,
    maxY: by + boxH - 12,
  };
  let metricLayout: { mw: number; mh: number; mx: number; my: number; metricTxt: string; labelTxt: string } | null = null;
  if (!c.clean && opts.evidenceMetric) {
    const metricTxt = opts.evidenceMetric.trim().slice(0, 14);
    const labelTxt = (opts.metricLabel ?? "").trim().slice(0, 10);
    const mw = Math.max(158, metricTxt.length * 18 + 46);
    const mh = labelTxt ? 72 : 52;
    const mx = bx + boxW - mw - 22;
    const my = by + 20;
    metricLayout = { mw, mh, mx, my, metricTxt, labelTxt };
    registerOverlayBox(
      c,
      { x1: mx, y1: my, x2: mx + mw, y2: my + mh },
      "metric",
      { id: "theatre_stage:metric", text: metricTxt },
    );
  }

  // Coordinate live articulated StoryPuppets on the inner stage planks (bubbles dodge metric & peers)
  const remappedActors = opts.actors.map((act) => ({
    ...act,
    y: Math.min(floorY + 2, act.y || floorY + 2),
  }));
  const vig = actStoryPuppetVignette(c, {
    cx,
    floorY: floorY + 2,
    stageBounds: innerBounds,
    actors: remappedActors,
  });

  if (opts.fxBadges) {
    opts.fxBadges.forEach((fx, fxIdx) => {
      const anchor = fx.anchorActorId ? vig.actorHeadPts[fx.anchorActorId] : undefined;
      const prefX = fx.x ?? (anchor ? anchor.x + 42 : cx);
      const prefY = fx.y ?? (anchor ? anchor.y - 26 : by + 96);
      const fxSize = 44;
      const placedFx = placeOverlayBox(c, {
        w: fxSize,
        h: fxSize,
        candidates: [
          { x: prefX, y: prefY },
          ...(anchor
            ? [
                { x: anchor.x - 44, y: anchor.y - 26 },
                { x: anchor.x + 44, y: anchor.y + 8 },
                { x: anchor.x - 44, y: anchor.y + 8 },
                { x: anchor.x, y: anchor.y - 54 },
                { x: anchor.x + 62, y: anchor.y - 54 },
                { x: anchor.x - 62, y: anchor.y - 54 },
              ]
            : []),
        ],
        bounds: innerBounds,
        kind: "fx_badge",
        avoidKinds: ["bubble", "metric", "fx_badge", "stamp"],
        padX: 6,
        padY: 4,
        id: `fx:${fxIdx}`,
        text: fx.kind,
      });
      drawComicFxBadge(c, {
        kind: fx.kind,
        x: placedFx.cx,
        y: placedFx.cy,
        at: fx.at,
        stampText: fx.stampText,
        scale: 0.72,
      });
    });
  }

  // Optional clean factual metric placard (hidden on `?clean=1`)
  if (metricLayout) {
    const { mw, mh, mx, my, metricTxt, labelTxt } = metricLayout;
    const prevM = c.stage.tracking;
    c.stage.tracking = false;
    try {
      g.save();
      g.shadowColor = "rgba(18, 10, 6, 0.28)";
      g.shadowBlur = 8;
      g.shadowOffsetY = 3;
      roundRectPath(g, mx, my, mw, mh, 8);
      g.fillStyle = "#faf1de";
      g.fill();
      g.strokeStyle = "#9b2f24";
      g.lineWidth = 2.6;
      g.stroke();
      g.restore();
      if (labelTxt) {
        c.stage.text(labelTxt, mx + mw * 0.5, my + 22, 15, "#6b4d34", { weight: 740 });
        c.stage.text(metricTxt, mx + mw * 0.5, my + 50, 24, "#9b2f24", { weight: 820 });
      } else {
        c.stage.text(metricTxt, mx + mw * 0.5, my + 28, 24, "#9b2f24", { weight: 820 });
      }
    } finally {
      c.stage.tracking = prevM;
    }
  }

  return vig;
}

// ===========================================================================
// Phase A/B/C Expanded Narrative Storybook Primitives
// ===========================================================================

function drawImageCoverRect(
  g: CanvasRenderingContext2D,
  im: HTMLImageElement,
  rx: number,
  ry: number,
  rw: number,
  rh: number,
  scale = 1.0,
  panX = 0,
  panY = 0,
): void {
  const iw = im.naturalWidth || rw;
  const ih = im.naturalHeight || rh;
  const sc = Math.max(rw / iw, rh / ih) * scale;
  const dw = iw * sc;
  const dh = ih * sc;
  g.drawImage(im, rx + (rw - dw) * 0.5 + panX, ry + (rh - dh) * 0.5 + panY, dw, dh);
}

function drawStageAtmosphereOverlay(
  g: CanvasRenderingContext2D,
  kind: "dust" | "snow" | "mist" | "sparks" | "none",
  bx: number,
  by: number,
  bw: number,
  bh: number,
  t: number,
): void {
  if (kind === "none") return;
  g.save();
  if (kind === "mist") {
    const mg = g.createLinearGradient(bx, by + bh * 0.35, bx, by + bh);
    mg.addColorStop(0, "rgba(220, 232, 240, 0)");
    mg.addColorStop(1, "rgba(225, 233, 240, 0.24)");
    g.fillStyle = mg;
    g.fillRect(bx, by + bh * 0.35, bw, bh * 0.65);
  }
  const count = kind === "snow" ? 30 : 22;
  for (let i = 0; i < count; i++) {
    const s1 = Math.sin(i * 127.1 + 1.3) * 0.5 + 0.5;
    const s2 = Math.cos(i * 83.7 + 0.7) * 0.5 + 0.5;
    const speedX = kind === "snow" ? 10 : kind === "sparks" ? 14 : 6;
    const speedY = kind === "snow" ? 26 : kind === "sparks" ? -28 : -8;
    const px = bx + (((s1 * bw + t * speedX * (i % 2 === 0 ? 1 : -0.6)) % bw) + bw) % bw;
    const py = by + (((s2 * bh + t * speedY) % bh) + bh) % bh;
    const rad = kind === "snow" ? 1.8 + (i % 3) * 1.1 : kind === "sparks" ? 1.5 + (i % 2) * 1.2 : 1.6 + (i % 3) * 1.0;
    const alpha = 0.26 + 0.36 * (0.5 + 0.5 * Math.sin(t * 2.1 + i));
    g.fillStyle =
      kind === "sparks"
        ? `rgba(255, 198, 102, ${alpha})`
        : kind === "snow"
          ? `rgba(246, 250, 255, ${alpha})`
          : `rgba(252, 234, 184, ${alpha * 0.72})`;
    g.beginPath();
    g.arc(px, py, rad, 0, Math.PI * 2);
    g.fill();
  }
  g.restore();
}

function drawVectorCalloutPins(
  c: ShotContext,
  bx: number,
  by: number,
  bw: number,
  bh: number,
  callouts: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[],
): void {
  if (c.clean || !callouts || callouts.length === 0) return;
  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    const calloutBounds: OverlayBounds = {
      minX: bx + 12,
      minY: by + 12,
      maxX: bx + bw - 12,
      maxY: by + bh - 14,
    };

    // Pass 1: Compute pin positions (de-overlap near-identical target pins) and register all pins first
    type ResolvedPin = {
      idx: number;
      px: number;
      py: number;
      at: number;
      ease: number;
      acc: string;
      lbl: string;
      active: boolean;
    };
    const pins: ResolvedPin[] = [];
    callouts.forEach((co, idx) => {
      const at = co.at ?? 0.45 + idx * 0.75;
      const active = c.t >= at;
      const u = active ? clamp((c.t - at) / 0.34, 0, 1) : 0;
      const ease = active ? springEase(u, SPRING.card) : 0;
      let px = bx + clamp(co.xRatio, 0.08, 0.92) * bw;
      let py = by + clamp(co.yRatio, 0.14, 0.86) * bh;
      // Nudge coincident pins apart slightly so target rings never stack identically
      for (const prevPin of pins) {
        const dx = px - prevPin.px;
        const dy = py - prevPin.py;
        const dist = Math.hypot(dx, dy);
        if (dist < 32) {
          const ang = dist > 1e-2 ? Math.atan2(dy, dx) : (idx % 2 === 0 ? 0.35 : -2.79);
          const push = 34 - dist;
          px = clamp(px + Math.cos(ang) * push, calloutBounds.minX + 18, calloutBounds.maxX - 18);
          py = clamp(py + Math.sin(ang) * push, calloutBounds.minY + 18, calloutBounds.maxY - 18);
        }
      }
      const acc = co.accent ?? "#b8362a";
      const lbl = co.label.trim().slice(0, 12);
      pins.push({ idx, px, py, at, ease, acc, lbl, active });
      if (active) {
        registerOverlayBox(c, makeOverlayBox(px, py, 32, 32), "pin", { id: `callout_pin:${idx}`, text: lbl });
      }
    });

    // Pass 2: Place labels outward away from peer pins & avoid pins/stamps/metrics/bubbles/other callouts
    const activePins = pins.filter((p) => p.active);
    for (const p of activePins) {
      const { idx, px, py, ease, acc, lbl } = p;
      const pulse = 1 + Math.sin(c.t * 4.5 + idx) * 0.14;

      let labelPlacement: { lx: number; ly: number; lw: number; lh: number; fontSize: number } | null = null;
      if (lbl) {
        const fitProbe = fitCanvasFontSize(g, lbl, 16, 196, { minSize: 13, weight: 800 });
        const lw = clamp(Math.ceil(fitProbe.width) + 24, 86, 224);
        const lh = 30;
        const peers = activePins.filter((o) => o.idx !== idx);
        const sideRight =
          peers.length > 0
            ? px >= peers.reduce((sum, o) => sum + o.px, 0) / peers.length
            : px < bx + bw * 0.56;
        const dir = sideRight ? 1 : -1;
        const rCx = px + dir * (28 + lw * 0.5);
        const oCx = px - dir * (28 + lw * 0.5);
        const candidates: Array<{ x: number; y: number }> = [
          // Preferred outward side (above, level, below)
          { x: rCx, y: py - 28 },
          { x: rCx, y: py },
          { x: rCx, y: py + 32 },
          // Directly above / below pin
          { x: px, y: py - 46 },
          { x: px, y: py + 48 },
          // Opposite side (above, level, below)
          { x: oCx, y: py - 28 },
          { x: oCx, y: py },
          { x: oCx, y: py + 32 },
          // Further vertical escape rows
          { x: rCx, y: py - 74 },
          { x: oCx, y: py - 74 },
          { x: px, y: py - 84 },
          { x: px, y: py + 84 },
          // Safe outer side rails near top/mid/bottom
          { x: bx + 20 + lw * 0.5, y: py - 28 },
          { x: bx + bw - 20 - lw * 0.5, y: py - 28 },
          { x: bx + 20 + lw * 0.5, y: by + 40 },
          { x: bx + bw - 20 - lw * 0.5, y: by + 40 },
          { x: bx + bw * 0.5, y: by + bh - 44 },
          { x: bx + bw * 0.5, y: by + 40 },
        ];
        const placed = placeOverlayBox(c, {
          w: lw,
          h: lh,
          candidates,
          bounds: calloutBounds,
          kind: "callout",
          avoidKinds: ["callout", "pin", "stamp", "metric", "bubble", "puppet"],
          padX: 10,
          padY: 8,
          id: `callout_box:${idx}`,
          text: lbl,
        });
        labelPlacement = {
          lx: placed.cx - lw * 0.5,
          ly: placed.cy - lh * 0.5,
          lw,
          lh,
          fontSize: fitCanvasFontSize(g, lbl, 16, lw - 16, { minSize: 13, weight: 800 }).size,
        };
      }

      g.save();
      g.globalAlpha = ease;

      // Connector line attaches to the nearest edge midpoint of the label box (never crossing label text)
      if (labelPlacement) {
        const { lx, ly, lw, lh } = labelPlacement;
        const edgePts: Array<[number, number]> = [
          [lx, ly + lh * 0.5],
          [lx + lw, ly + lh * 0.5],
          [lx + lw * 0.5, ly],
          [lx + lw * 0.5, ly + lh],
        ];
        let ax = edgePts[0][0];
        let ay = edgePts[0][1];
        let bestD = Number.POSITIVE_INFINITY;
        for (const [ex, ey] of edgePts) {
          const d = Math.hypot(ex - px, ey - py);
          if (d < bestD) {
            bestD = d;
            ax = ex;
            ay = ey;
          }
        }
        const ang = Math.atan2(ay - py, ax - px);
        g.strokeStyle = acc;
        g.lineWidth = 2;
        g.beginPath();
        g.moveTo(px + Math.cos(ang) * 14, py + Math.sin(ang) * 14);
        g.lineTo(ax, ay);
        g.stroke();
      }

      // Pulsing outer vector target ring
      g.strokeStyle = acc;
      g.lineWidth = 2.4;
      g.beginPath();
      g.arc(px, py, 14 * pulse, 0, Math.PI * 2);
      g.stroke();
      g.fillStyle = "#fff5df";
      g.beginPath();
      g.arc(px, py, 5.5, 0, Math.PI * 2);
      g.fill();
      g.stroke();

      if (labelPlacement) {
        const { lx, ly, lw, lh, fontSize } = labelPlacement;
        g.shadowColor = "rgba(18, 12, 8, 0.30)";
        g.shadowBlur = 7;
        g.shadowOffsetY = 3;
        roundRectPath(g, lx, ly, lw, lh, 7);
        g.fillStyle = "#faf1de";
        g.fill();
        g.strokeStyle = acc;
        g.lineWidth = 2.2;
        g.stroke();
        g.shadowColor = "transparent";
        c.stage.text(lbl, lx + lw * 0.5, ly + lh * 0.5 + 1, fontSize, "#2a1f16", { weight: 800 });
      }
      g.restore();
    }
  } finally {
    c.stage.tracking = prev;
  }
}

function drawTiltedWaxSeal(
  c: ShotContext,
  sx: number,
  sy: number,
  text: string,
  at: number,
  accent = "#a32e24",
): void {
  if (c.clean || !text.trim() || c.t < at) return;
  const g = c.stage.g;
  const u = clamp((c.t - at) / 0.25, 0, 1);
  const sc = u < 1 ? mix(1.45, 1.0, springEase(u, SPRING.card)) : 1.0;
  const stamp = text.trim().slice(0, 6);
  const sw = Math.max(78, stamp.length * 19 + 24);
  const sh = 38;
  g.save();
  g.globalAlpha = clamp(u * 1.4, 0, 0.94);
  g.translate(sx, sy);
  g.rotate(-0.12);
  g.scale(sc, sc);
  roundRectPath(g, -sw * 0.5, -sh * 0.5, sw, sh, 6);
  g.fillStyle = "rgba(250, 240, 222, 0.92)";
  g.fill();
  g.strokeStyle = accent;
  g.lineWidth = 3.2;
  g.stroke();
  roundRectPath(g, -sw * 0.5 + 4, -sh * 0.5 + 4, sw - 8, sh - 8, 4);
  g.lineWidth = 1.3;
  g.stroke();
  const fit = fitCanvasFontSize(g, stamp, 18, sw - 16, { minSize: 13, weight: 860 });
  c.stage.text(stamp, 0, 1, fit.size, accent, { weight: 860 });
  g.restore();
}

export type StoryMapRouteNode = {
  id: string;
  label: string;
  xRatio: number;
  yRatio: number;
  year?: string;
  accent?: string;
};

/**
 * Vintage parchment expedition / migration / timeline route map (`复古羊皮纸路线演化图`).
 * Progressively draws dashed trade/escape paths between nodes with wax pins and a traveling token.
 */
export function drawStoryMapRoute(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    title?: string;
    subtitle?: string;
    mapAssetId?: string;
    nodes: readonly StoryMapRouteNode[];
    travelerKind?: "ship" | "carriage" | "courier" | "compass";
    dark?: boolean;
  },
): { centerPt: Point; nodePts: Point[] } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 304;
  const w = opts.w ?? 960;
  const h = opts.h ?? 382;
  const bx = cx - w * 0.5;
  const by = Math.max(92, cy - h * 0.5);
  const dur = Math.max(2.0, c.beat.end - c.beat.start);
  const nodes = opts.nodes.slice(0, 6);
  const nodePts: Point[] = nodes.map((nd) => ({
    x: bx + clamp(nd.xRatio, 0.1, 0.9) * w,
    y: by + clamp(nd.yRatio, 0.2, 0.82) * h,
  }));
  const progress = clamp(c.t / Math.max(1.8, dur * 0.56), 0, 1);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    // Outer walnut frame
    g.save();
    g.shadowColor = "rgba(16, 10, 6, 0.36)";
    g.shadowBlur = 18;
    g.shadowOffsetY = 8;
    roundRectPath(g, bx - 10, by - 10, w + 20, h + 20, 16);
    g.fillStyle = "#3f2419";
    g.fill();
    g.strokeStyle = "#e0bc78";
    g.lineWidth = 3;
    g.stroke();
    g.restore();

    // Parchment sea & land base (uses curated text-free illustrated map plate when staged, Fail-Open procedural fallback)
    g.save();
    roundRectPath(g, bx, by, w, h, 12);
    g.clip();
    const mapIm = opts.mapAssetId ? c.stage.images[opts.mapAssetId] : undefined;
    if (mapIm) {
      drawImageCoverRect(g, mapIm, bx, by, w, h, 1.03 + progress * 0.04, mix(-8, 8, progress), 0);
      // Soft warm vignette keeps dashed routes, wax pins & labels high-contrast over vintage parchment art
      const mv = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.25, cx, cy, Math.max(w, h) * 0.72);
      mv.addColorStop(0, "rgba(28, 18, 10, 0.06)");
      mv.addColorStop(1, "rgba(28, 18, 10, 0.22)");
      g.fillStyle = mv;
      g.fillRect(bx, by, w, h);
    } else {
      const bg = g.createLinearGradient(bx, by, bx, by + h);
      bg.addColorStop(0, "#eadab7");
      bg.addColorStop(1, "#d8c195");
      g.fillStyle = bg;
      g.fillRect(bx, by, w, h);

      // Decorative layered parchment landmasses + subtle ridge silhouettes
      g.fillStyle = "rgba(130, 108, 72, 0.22)";
      g.strokeStyle = "rgba(104, 82, 50, 0.36)";
      g.lineWidth = 2;
      g.beginPath();
      g.moveTo(bx + 20, by + h * 0.42);
      g.quadraticCurveTo(bx + w * 0.16, by + h * 0.24, bx + w * 0.34, by + h * 0.36);
      g.quadraticCurveTo(bx + w * 0.42, by + h * 0.52, bx + w * 0.38, by + h * 0.78);
      g.quadraticCurveTo(bx + w * 0.20, by + h * 0.90, bx + 20, by + h * 0.80);
      g.closePath();
      g.fill();
      g.stroke();
      g.beginPath();
      g.moveTo(bx + w * 0.54, by + h * 0.18);
      g.quadraticCurveTo(bx + w * 0.78, by + h * 0.10, bx + w - 26, by + h * 0.34);
      g.quadraticCurveTo(bx + w - 20, by + h * 0.70, bx + w * 0.74, by + h * 0.78);
      g.quadraticCurveTo(bx + w * 0.50, by + h * 0.62, bx + w * 0.54, by + h * 0.18);
      g.closePath();
      g.fill();
      g.stroke();
      // Stylized mountain ridge triangles near center crossing
      g.fillStyle = "rgba(110, 88, 56, 0.28)";
      for (const [mx, my, mh] of [[0.46, 0.36, 26], [0.51, 0.31, 34], [0.56, 0.37, 24]]) {
        const pxm = bx + w * mx;
        const pym = by + h * my;
        g.beginPath();
        g.moveTo(pxm - 18, pym + mh * 0.5);
        g.lineTo(pxm, pym - mh * 0.5);
        g.lineTo(pxm + 18, pym + mh * 0.5);
        g.closePath();
        g.fill();
      }

      // Latitude / longitude dashed lines
      g.strokeStyle = "rgba(112, 84, 52, 0.22)";
      g.lineWidth = 1.2;
      g.setLineDash([6, 8]);
      for (let i = 1; i <= 4; i++) {
        const gx = bx + (w * i) / 5;
        g.beginPath();
        g.moveTo(gx, by);
        g.lineTo(gx, by + h);
        g.stroke();
      }
      for (let j = 1; j <= 2; j++) {
        const gy = by + (h * j) / 3;
        g.beginPath();
        g.moveTo(bx, gy);
        g.lineTo(bx + w, gy);
        g.stroke();
      }
      g.setLineDash([]);
    }

    // Corner compass rose (register as chrome so node tags dodge it)
    const rx = bx + w - 58;
    const ry = by + h - 54;
    registerOverlayBox(
      c,
      { x1: rx - 28, y1: ry - 28, x2: rx + 28, y2: ry + 28 },
      "map_chrome",
      { id: "map:compass" },
    );
    g.strokeStyle = "#7a5330";
    g.lineWidth = 1.8;
    g.beginPath();
    g.arc(rx, ry, 24, 0, Math.PI * 2);
    g.stroke();
    g.fillStyle = "#9b2f24";
    g.beginPath();
    g.moveTo(rx, ry - 20);
    g.lineTo(rx + 6, ry);
    g.lineTo(rx, ry + 6);
    g.lineTo(rx - 6, ry);
    g.closePath();
    g.fill();
    g.fillStyle = "#3f2419";
    g.beginPath();
    g.moveTo(rx, ry + 20);
    g.lineTo(rx + 6, ry);
    g.lineTo(rx, ry - 4);
    g.lineTo(rx - 6, ry);
    g.closePath();
    g.fill();

    // Progressive route arcs
    const segCount = Math.max(0, nodePts.length - 1);
    let travelerPos: Point = nodePts[0] ?? { x: cx, y: cy };
    if (segCount > 0) {
      const exactSeg = progress * segCount;
      for (let i = 0; i < segCount; i++) {
        const segU = clamp(exactSeg - i, 0, 1);
        if (segU <= 0) break;
        const p0 = nodePts[i];
        const p1 = nodePts[i + 1];
        const midX = (p0.x + p1.x) * 0.5;
        const midY = (p0.y + p1.y) * 0.5 - 38;
        g.strokeStyle = i % 2 === 0 ? "#a32e24" : "#244d63";
        g.lineWidth = 4.2;
        g.setLineDash([12, 7]);
        g.beginPath();
        g.moveTo(p0.x, p0.y);
        const steps = 20;
        const maxS = Math.max(1, Math.round(steps * segU));
        let lx = p0.x;
        let ly = p0.y;
        for (let s = 1; s <= maxS; s++) {
          const tt = s / steps;
          const inv = 1 - tt;
          lx = inv * inv * p0.x + 2 * inv * tt * midX + tt * tt * p1.x;
          ly = inv * inv * p0.y + 2 * inv * tt * midY + tt * tt * p1.y;
          g.lineTo(lx, ly);
        }
        g.stroke();
        g.setLineDash([]);
        travelerPos = { x: lx, y: ly };
      }
    }

    // Header band inside parchment
    if (!c.clean && opts.title) {
      const titleTxt = opts.title.trim().slice(0, 20);
      const ttw = clamp(titleTxt.length * 22 + 44, 180, w - 40);
      roundRectPath(g, bx + 18, by + 16, ttw, 40, 8);
      g.fillStyle = "rgba(63, 36, 25, 0.88)";
      g.fill();
      c.stage.text(titleTxt, bx + 18 + ttw * 0.5, by + 37, 19, "#faf0dc", { weight: 800 });
      registerOverlayBox(
        c,
        { x1: bx + 18, y1: by + 16, x2: bx + 18 + ttw, y2: by + 56 },
        "map_chrome",
        { id: "map:title", text: titleTxt },
      );
    }

    // Pre-register bottom subtitle bar before placing node tags so tags never overlap subtitle
    let subBar: { sw: number; text: string } | null = null;
    if (!c.clean && opts.subtitle) {
      const sub = opts.subtitle.trim().slice(0, 24);
      const sw = clamp(sub.length * 16 + 28, 120, w - 56);
      subBar = { sw, text: sub };
      registerOverlayBox(
        c,
        { x1: bx + (w - sw) * 0.5, y1: by + h - 42, x2: bx + (w + sw) * 0.5, y2: by + h - 16 },
        "map_chrome",
        { id: "map:subtitle", text: sub },
      );
    }

    // Pass 1: Register all wax pins & draw route dots first so labels avoid neighboring pins too
    const reachedFlags: boolean[] = nodes.map((_nd, idx) => {
      const threshold = segCount > 0 ? idx / segCount : 0;
      return progress + 0.02 >= threshold;
    });
    nodes.forEach((nd, idx) => {
      const pt = nodePts[idx];
      if (!reachedFlags[idx]) {
        g.fillStyle = "rgba(104, 82, 50, 0.35)";
        g.beginPath();
        g.arc(pt.x, pt.y, 7, 0, Math.PI * 2);
        g.fill();
        return;
      }
      const acc = nd.accent ?? (idx === nodes.length - 1 ? "#a32e24" : "#244d63");
      registerOverlayBox(c, makeOverlayBox(pt.x, pt.y, 28, 28), "pin", { id: `map_pin:${idx}`, text: nd.label });
      g.fillStyle = acc;
      g.strokeStyle = "#fff5df";
      g.lineWidth = 2.6;
      g.beginPath();
      g.arc(pt.x, pt.y, 11, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    });

    // Pass 2: Place node tags with 12-direction collision avoidance against tags, pins & chrome
    if (!c.clean) {
      const mapTagBounds: OverlayBounds = {
        minX: bx + 12,
        minY: by + (opts.title ? 62 : 14),
        maxX: bx + w - 12,
        maxY: by + h - (subBar ? 48 : 14),
      };
      nodes.forEach((nd, idx) => {
        if (!reachedFlags[idx]) return;
        const pt = nodePts[idx];
        const acc = nd.accent ?? (idx === nodes.length - 1 ? "#a32e24" : "#244d63");
        const lbl = nd.label.trim().slice(0, 10);
        const fitL = fitCanvasFontSize(g, lbl, 15, 168, { minSize: 12, weight: 800 });
        const lw = clamp(Math.ceil(fitL.width) + 24, 80, 188);
        const lh = nd.year ? 42 : 28;
        const prefDirY = idx % 2 === 0 ? 1 : -1;
        const yOff = lh * 0.5 + 18;
        const xOff = lw * 0.5 + 18;
        const candidates: Array<{ x: number; y: number }> = [
          { x: pt.x, y: pt.y + prefDirY * yOff },
          { x: pt.x, y: pt.y - prefDirY * yOff },
          { x: pt.x + xOff, y: pt.y },
          { x: pt.x - xOff, y: pt.y },
          { x: pt.x + xOff * 0.72, y: pt.y + prefDirY * yOff },
          { x: pt.x - xOff * 0.72, y: pt.y + prefDirY * yOff },
          { x: pt.x + xOff * 0.72, y: pt.y - prefDirY * yOff },
          { x: pt.x - xOff * 0.72, y: pt.y - prefDirY * yOff },
          { x: pt.x, y: pt.y + prefDirY * (yOff + lh + 10) },
          { x: pt.x, y: pt.y - prefDirY * (yOff + lh + 10) },
          { x: pt.x + xOff + 26, y: pt.y + prefDirY * (yOff * 0.5) },
          { x: pt.x - xOff - 26, y: pt.y - prefDirY * (yOff * 0.5) },
          { x: bx + w * 0.25, y: mapTagBounds.minY + lh * 0.5 + 4 },
          { x: bx + w * 0.5, y: mapTagBounds.minY + lh * 0.5 + 4 },
          { x: bx + w * 0.75, y: mapTagBounds.minY + lh * 0.5 + 4 },
        ];
        const placed = placeOverlayBox(c, {
          w: lw,
          h: lh,
          candidates,
          bounds: mapTagBounds,
          kind: "map_tag",
          avoidKinds: ["map_tag", "pin", "map_chrome"],
          padX: 8,
          padY: 6,
          id: `map_tag:${idx}`,
          text: lbl,
        });
        const dist = Math.hypot(placed.cx - pt.x, placed.cy - pt.y);
        if (dist > 34) {
          const ang = Math.atan2(placed.cy - pt.y, placed.cx - pt.x);
          g.save();
          g.strokeStyle = acc;
          g.lineWidth = 1.6;
          g.setLineDash([4, 3]);
          g.beginPath();
          g.moveTo(pt.x + Math.cos(ang) * 12, pt.y + Math.sin(ang) * 12);
          g.lineTo(placed.cx, placed.cy);
          g.stroke();
          g.setLineDash([]);
          g.restore();
        }
        roundRectPath(g, placed.cx - lw * 0.5, placed.cy - lh * 0.5, lw, lh, 6);
        g.fillStyle = "#faf3e4";
        g.fill();
        g.strokeStyle = acc;
        g.lineWidth = 1.9;
        g.stroke();
        if (nd.year) {
          c.stage.text(lbl, placed.cx, placed.cy - 8, fitL.size, "#2a1f16", { weight: 800 });
          c.stage.text(nd.year.slice(0, 10), placed.cx, placed.cy + 11, 12, acc, { weight: 760 });
        } else {
          c.stage.text(lbl, placed.cx, placed.cy + 1, fitL.size, "#2a1f16", { weight: 800 });
        }
      });
    }

    // Traveling papercut marker (parks cleanly offset above-right at arrival so final wax pin stays 100% visible)
    const tk = opts.travelerKind ?? "ship";
    const arrivedOffX = progress >= 0.98 ? 18 : 0;
    const arrivedOffY = progress >= 0.98 ? -22 : -10;
    g.save();
    g.translate(travelerPos.x + arrivedOffX, travelerPos.y + arrivedOffY + Math.sin(c.t * 6) * 2.5);
    g.fillStyle = "#3f2419";
    g.strokeStyle = "#f9edd4";
    g.lineWidth = 2;
    if (tk === "ship") {
      g.beginPath();
      g.moveTo(-14, 2);
      g.lineTo(14, 2);
      g.lineTo(9, 10);
      g.lineTo(-9, 10);
      g.closePath();
      g.fill();
      g.stroke();
      g.fillStyle = "#faf0dc";
      g.beginPath();
      g.moveTo(-2, -12);
      g.lineTo(10, 0);
      g.lineTo(-2, 0);
      g.closePath();
      g.fill();
    } else if (tk === "carriage") {
      roundRectPath(g, -13, -7, 26, 14, 4);
      g.fill();
      g.stroke();
      g.fillStyle = "#e0bc78";
      g.beginPath();
      g.arc(-7, 9, 4.2, 0, Math.PI * 2);
      g.arc(7, 9, 4.2, 0, Math.PI * 2);
      g.fill();
    } else {
      g.beginPath();
      g.arc(0, 0, 9, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      g.fillStyle = "#e0bc78";
      g.beginPath();
      g.arc(0, 0, 3.5, 0, Math.PI * 2);
      g.fill();
    }
    g.restore();

    if (subBar) {
      roundRectPath(g, bx + (w - subBar.sw) * 0.5, by + h - 42, subBar.sw, 26, 6);
      g.fillStyle = "rgba(250, 243, 228, 0.88)";
      g.fill();
      c.stage.text(subBar.text, bx + w * 0.5, by + h - 28, 15, "#4e3927", { weight: 760 });
    }
    g.restore();
  } finally {
    c.stage.tracking = prev;
  }
  return { centerPt: { x: cx, y: cy }, nodePts };
}

export type SplitContrastHalf = {
  header: string;
  caption?: string;
  badge?: string;
  accent?: string;
  backdropTheme?: StoryBackdropTheme;
  assetId?: string;
  actor?: StoryPuppetActorSpec;
};

/**
 * Split-screen expectation-vs-reality / rival-faction contrast stage (`左右分屏打脸对照台`).
 * Left half opens first; right half springs in at `revealRightAt` with a torn paper seam & VS emblem.
 */
export function drawSplitContrastStage(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    left: SplitContrastHalf;
    right: SplitContrastHalf;
    vsBadge?: string;
    revealRightAt?: number;
    dark?: boolean;
  },
): { leftPt: Point; rightPt: Point; centerPt: Point } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 304;
  const w = opts.w ?? 960;
  const h = opts.h ?? 382;
  const bx = cx - w * 0.5;
  const by = Math.max(92, cy - h * 0.5);
  const hw = w * 0.5;
  const dur = Math.max(2.0, c.beat.end - c.beat.start);
  const revealAt = opts.revealRightAt ?? Math.min(1.4, dur * 0.28);
  const rightU = c.t >= revealAt ? springEase(clamp((c.t - revealAt) / 0.36, 0, 1), SPRING.card) : 0;

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    // Outer frame
    g.save();
    g.shadowColor = "rgba(16, 10, 6, 0.36)";
    g.shadowBlur = 18;
    g.shadowOffsetY = 8;
    roundRectPath(g, bx - 10, by - 10, w + 20, h + 20, 16);
    g.fillStyle = "#3f2419";
    g.fill();
    g.strokeStyle = "#e0bc78";
    g.lineWidth = 3;
    g.stroke();
    g.restore();

    const drawHalf = (side: "left" | "right", spec: SplitContrastHalf, slideOffset: number) => {
      const sx = (side === "left" ? bx : bx + hw) + slideOffset;
      const acc = spec.accent ?? (side === "left" ? "#2e5f5a" : "#b53628");
      g.save();
      roundRectPath(g, side === "left" ? bx : bx + hw, by, hw, h, 10);
      g.clip();
      const im = spec.assetId ? c.stage.images[spec.assetId] : undefined;
      if (im) {
        drawImageCoverRect(g, im, sx, by, hw, h, 1.04 + clamp(c.t / dur, 0, 1) * 0.05);
      } else {
        drawStoryBackdropScenery(g, spec.backdropTheme ?? "generic_theatre", sx, by, hw, h, c.t);
      }
      if (!c.clean) {
        registerOverlayBox(c, { x1: sx, y1: by, x2: sx + hw, y2: by + 52 }, "map_chrome", { id: `split:${side}:header` });
        if (spec.caption) {
          registerOverlayBox(c, { x1: sx + 22, y1: by + h - 46, x2: sx + hw - 22, y2: by + h - 12 }, "map_chrome", { id: `split:${side}:caption` });
        }
        if (spec.badge) {
          const stTxt = spec.badge.trim().slice(0, 6);
          const sw = Math.max(78, stTxt.length * 19 + 24);
          const bSx = sx + (side === "left" ? 68 : hw - 68);
          registerOverlayBox(c, makeOverlayBox(bSx, by + 84, sw + 10, 46), "stamp", { id: `split:${side}:badge`, text: stTxt });
        }
        // Central VS medallion reservation
        registerOverlayBox(c, makeOverlayBox(cx, cy, 72, 72), "panel_badge", { id: "split:vs" });
      }
      if (spec.actor) {
        c.stage.tracking = false;
        const halfBounds: OverlayBounds = {
          minX: sx + 10,
          minY: by + 56,
          maxX: sx + hw - 10,
          maxY: by + h - (spec.caption && !c.clean ? 52 : 14),
        };
        drawStoryPuppet(
          c,
          {
            ...spec.actor,
            x: sx + hw * 0.5,
            y: by + h - (spec.caption && !c.clean ? 56 : 42),
            scale: Math.min(0.95, spec.actor.scale ?? 0.92),
            label: undefined,
          },
          { stageBounds: halfBounds },
        );
      }
      // Top & bottom contrast bars
      if (!c.clean) {
        g.fillStyle = "rgba(22, 16, 12, 0.72)";
        g.fillRect(sx, by, hw, 48);
        const hdr = spec.header.trim().slice(0, 12);
        const hdrFit = fitCanvasFontSize(g, hdr, 20, hw - 36, { minSize: 15, weight: 820 });
        c.stage.text(hdr, sx + hw * 0.5, by + 25, hdrFit.size, "#fff4dc", { weight: 820 });
        g.fillStyle = acc;
        g.fillRect(sx, by + 48, hw, 4);

        if (spec.caption) {
          g.fillStyle = "rgba(248, 239, 218, 0.94)";
          roundRectPath(g, sx + 22, by + h - 46, hw - 44, 34, 8);
          g.fill();
          g.strokeStyle = acc;
          g.lineWidth = 2;
          g.stroke();
          const cap = spec.caption.trim().slice(0, 14);
          const capFit = fitCanvasFontSize(g, cap, 16, hw - 64, { minSize: 13, weight: 800 });
          c.stage.text(cap, sx + hw * 0.5, by + h - 28, capFit.size, "#2a1f16", { weight: 800 });
        }
        if (spec.badge) {
          drawTiltedWaxSeal(c, sx + (side === "left" ? 68 : hw - 68), by + 84, spec.badge, side === "left" ? 0.3 : revealAt + 0.25, acc);
        }
      }
      g.restore();
    };

    drawHalf("left", opts.left, 0);
    if (rightU > 0.01) {
      drawHalf("right", opts.right, (1 - rightU) * 70);
    } else {
      g.save();
      g.fillStyle = "rgba(26, 22, 20, 0.85)";
      g.fillRect(bx + hw, by, hw, h);
      if (!c.clean) {
        c.stage.text("?", bx + hw * 1.5, cy, 72, "rgba(224, 188, 120, 0.45)", { weight: 860 });
      }
      g.restore();
    }

    // Hand-torn paper seam along center
    g.save();
    g.fillStyle = "#f4e9d2";
    g.beginPath();
    g.moveTo(cx - 5, by);
    for (let yy = by; yy <= by + h; yy += 24) {
      g.lineTo(cx + ((Math.floor(yy / 24) % 2 === 0 ? -7 : -3)), yy);
    }
    for (let yy = by + h; yy >= by; yy -= 24) {
      g.lineTo(cx + ((Math.floor(yy / 24) % 2 === 0 ? 7 : 3)), yy);
    }
    g.closePath();
    g.fill();
    g.restore();

    // VS medallion badge
    if (!c.clean) {
      const vsTxt = (opts.vsBadge ?? "VS").trim().slice(0, 4);
      const vsSc = rightU > 0.01 ? 0.85 + 0.15 * rightU : 0.92;
      g.save();
      g.translate(cx, cy);
      g.scale(vsSc, vsSc);
      g.shadowColor = "rgba(18, 10, 6, 0.40)";
      g.shadowBlur = 10;
      g.beginPath();
      g.arc(0, 0, 32, 0, Math.PI * 2);
      g.fillStyle = "#9b2f24";
      g.fill();
      g.strokeStyle = "#f7ead0";
      g.lineWidth = 3.5;
      g.stroke();
      g.shadowColor = "transparent";
      const vsFit = fitCanvasFontSize(g, vsTxt, 21, 52, { minSize: 14, weight: 900 });
      c.stage.text(vsTxt, 0, 1, vsFit.size, "#fff5df", { weight: 900 });
      g.restore();
    }
  } finally {
    c.stage.tracking = prev;
  }
  return {
    leftPt: { x: bx + hw * 0.5, y: cy },
    rightPt: { x: bx + hw * 1.5, y: cy },
    centerPt: { x: cx, y: cy },
  };
}

/**
 * Historical ledger / bounty poster / royal decree / price receipt artifact board (`账本/悬赏令/小票物证板`).
 */
export function drawArtifactLedgerBoard(
  c: ShotContext,
  opts: {
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    variant?: "ledger" | "bounty" | "decree" | "receipt";
    title: string;
    subtitle?: string;
    stampText?: string;
    rows: readonly { label: string; value: string; highlight?: boolean; strike?: boolean }[];
    footerNote?: string;
    sealAt?: number;
    accent?: string;
    sideActor?: StoryPuppetActorSpec;
    propAssetId?: string;
    dark?: boolean;
    subshotIndex?: number;
    subshotTotal?: number;
  },
): { centerPt: Point; sealPt: Point } {
  const variant = opts.variant ?? "ledger";
  const hasSide = Boolean(opts.sideActor || (opts.propAssetId && c.stage.images[opts.propAssetId]));
  const subIdx = opts.subshotIndex ?? 0;
  const cx = opts.cx ?? (hasSide ? 535 : 640);
  const cy = opts.cy ?? 304;
  const w = opts.w ?? (hasSide ? 640 : 780);
  const h = opts.h ?? 366;
  const bx = cx - w * 0.5;
  const by = Math.max(94, cy - h * 0.5);
  const acc = opts.accent ?? (variant === "decree" ? "#9c6c24" : variant === "bounty" ? "#9b2f24" : "#2e5f5a");
  const rows = opts.rows.slice(0, 6);
  const dur = Math.max(1.5, c.beat.end - c.beat.start);
  // Progressive active-row spotlight sweeping across the ledger so rows feel alive rather than static
  const focusRowIdx = rows.length > 0 ? Math.min(rows.length - 1, Math.floor(clamp((c.t + (subIdx > 0 ? dur * 0.35 : 0)) / Math.max(1.6, dur / Math.max(1, rows.length)), 0, rows.length - 0.01))) : -1;
  const rowPulse = 0.5 + 0.5 * Math.sin(c.t * 4.2);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    // Card paper base tailored by variant
    g.save();
    g.shadowColor = "rgba(18, 12, 8, 0.34)";
    g.shadowBlur = 16;
    g.shadowOffsetY = 8;
    roundRectPath(g, bx, by, w, h, variant === "receipt" ? 4 : 10);
    g.fillStyle = variant === "bounty" ? "#efe0be" : variant === "decree" ? "#f9eed2" : variant === "receipt" ? "#fcfaf4" : "#f7efdc";
    g.fill();
    g.strokeStyle = variant === "decree" ? "#c99b49" : variant === "bounty" ? "#6c4829" : acc;
    g.lineWidth = variant === "decree" ? 4.2 : 2.8;
    g.stroke();
    g.restore();

    // Variant ornaments
    if (variant === "ledger") {
      // Red double margin lines + center spine shadow
      g.strokeStyle = "rgba(181, 66, 52, 0.35)";
      g.lineWidth = 1.6;
      g.beginPath();
      g.moveTo(bx + 28, by + 10);
      g.lineTo(bx + 28, by + h - 10);
      g.stroke();
    } else if (variant === "bounty") {
      // Two brass nail heads
      for (const nx of [bx + 28, bx + w - 28]) {
        g.fillStyle = "#5c3d24";
        g.beginPath();
        g.arc(nx, by + 20, 6.5, 0, Math.PI * 2);
        g.fill();
      }
    } else if (variant === "receipt") {
      // Zigzag top/bottom edge illusion
      g.fillStyle = "#2b211a";
      for (let rx = bx; rx < bx + w; rx += 18) {
        g.beginPath();
        g.moveTo(rx, by + h);
        g.lineTo(rx + 9, by + h - 7);
        g.lineTo(rx + 18, by + h);
        g.closePath();
        g.fill();
      }
    }

    if (!c.clean) {
      // Header bar
      g.fillStyle = acc;
      g.fillRect(bx + 12, by + 12, w - 24, 46);
      const tTxt = opts.title.trim().slice(0, 18);
      const tFit = fitCanvasFontSize(g, tTxt, 22, w - 60, { minSize: 16, weight: 860 });
      c.stage.text(tTxt, cx, by + 36, tFit.size, "#fff6e3", { weight: 860 });
      registerOverlayBox(
        c,
        makeOverlayBox(cx, by + 36, tFit.width, tFit.size + 6),
        "headline",
        { id: "ledger:title", text: tTxt },
      );
      if (opts.subtitle) {
        const subTxt = opts.subtitle.trim().slice(0, 26);
        const subFit = fitCanvasFontSize(g, subTxt, 15, w - 60, { minSize: 12, weight: 740 });
        c.stage.text(subTxt, cx, by + 74, subFit.size, "#5c4a38", { weight: 740 });
        registerOverlayBox(
          c,
          makeOverlayBox(cx, by + 74, subFit.width, subFit.size + 6),
          "headline",
          { id: "ledger:subtitle", text: subTxt },
        );
      }

      // Rows reveal progressively (already revealed on continuation sub-shots so nothing vanishes and replays)
      const startY = by + (opts.subtitle ? 102 : 82);
      const bottomReserve = opts.footerNote ? 48 : 26;
      const rowStep = Math.min(44, (h - (startY - by) - bottomReserve) / Math.max(1, rows.length));
      const leftColMaxW = Math.floor((w - 104) * 0.54);
      const rightColMaxW = Math.floor((w - 104) * 0.40);
      rows.forEach((row, idx) => {
        const at = subIdx > 0 ? -1 : 0.25 + idx * 0.34;
        if (c.t < at) return;
        const u = subIdx > 0 ? 1 : clamp((c.t - at) / 0.26, 0, 1);
        const ry = startY + idx * rowStep;
        const isFocused = idx === focusRowIdx;
        g.save();
        g.globalAlpha = u;
        if (row.highlight || isFocused) {
          roundRectPath(g, bx + 24, ry - rowStep * 0.38, w - 48, rowStep * 0.8, 6);
          const hiAlpha = isFocused
            ? (row.highlight ? 0.16 + 0.08 * rowPulse : 0.09 + 0.05 * rowPulse)
            : 0.12;
          g.fillStyle = row.highlight
            ? `rgba(196, 63, 49, ${hiAlpha.toFixed(3)})`
            : `rgba(46, 95, 90, ${hiAlpha.toFixed(3)})`;
          g.fill();
          if (isFocused) {
            g.strokeStyle = row.highlight ? "rgba(181, 49, 38, 0.55)" : "rgba(46, 95, 90, 0.45)";
            g.lineWidth = 1.6;
            g.stroke();
          }
        }
        // Horizontal rule
        g.strokeStyle = variant === "receipt" ? "rgba(120,120,120,0.4)" : "rgba(120,96,68,0.28)";
        g.lineWidth = 1.2;
        if (variant === "receipt") g.setLineDash([4, 4]);
        g.beginPath();
        g.moveTo(bx + 36, ry + rowStep * 0.38);
        g.lineTo(bx + w - 30, ry + rowStep * 0.38);
        g.stroke();
        g.setLineDash([]);

        const lbl = row.label.trim().slice(0, 16);
        const val = row.value.trim().slice(0, 14);
        const leftX = bx + 44;
        const rightX = bx + w - 42;
        const lblWeight = row.highlight ? 840 : 740;
        const lblFit = fitCanvasFontSize(g, lbl, 18, leftColMaxW, { minSize: 12, weight: lblWeight });
        const valFit = fitCanvasFontSize(g, val, 19, rightColMaxW, { minSize: 12, weight: 860 });
        c.stage.text(lbl, leftX, ry, lblFit.size, "#2a1f16", { align: "left", weight: lblWeight });
        c.stage.text(val, rightX, ry, valFit.size, row.highlight ? "#9b2f24" : "#2f5756", { align: "right", weight: 860 });
        registerOverlayBox(
          c,
          { x1: leftX, y1: ry - lblFit.size * 0.6, x2: leftX + lblFit.width, y2: ry + lblFit.size * 0.6 },
          "headline",
          { id: `ledger:lbl:${idx}`, text: lbl },
        );
        registerOverlayBox(
          c,
          { x1: rightX - valFit.width, y1: ry - valFit.size * 0.6, x2: rightX, y2: ry + valFit.size * 0.6 },
          "headline",
          { id: `ledger:val:${idx}`, text: val },
        );

        if (row.strike && c.t >= at + 0.55) {
          const su = clamp((c.t - (at + 0.55)) / 0.28, 0, 1);
          const estValW = Math.max(44, valFit.width + 6);
          g.strokeStyle = "#b53126";
          g.lineWidth = 3;
          g.beginPath();
          g.moveTo(rightX - estValW, ry);
          g.lineTo(rightX - estValW + estValW * su, ry);
          g.stroke();
        }
        g.restore();
      });

      if (opts.footerNote) {
        const fnTxt = opts.footerNote.trim().slice(0, 26);
        const fnFit = fitCanvasFontSize(g, fnTxt, 14, w - 72, { minSize: 11, weight: 740 });
        c.stage.text(fnTxt, cx, by + h - 24, fnFit.size, "#6c5640", { weight: 740 });
        registerOverlayBox(
          c,
          makeOverlayBox(cx, by + h - 24, fnFit.width, fnFit.size + 6),
          "headline",
          { id: "ledger:footer", text: fnTxt },
        );
      }
      if (opts.stampText) {
        const stTxt = opts.stampText.trim().slice(0, 6);
        const sw = Math.max(78, stTxt.length * 19 + 24);
        const sh = 46;
        const ledgerBounds: OverlayBounds = {
          minX: bx + 8,
          minY: by - 26,
          maxX: bx + w + (opts.sideActor || opts.propAssetId ? 24 : 56),
          maxY: by + h + 16,
        };
        const placedSt = placeOverlayBox(c, {
          w: sw + 8,
          h: sh,
          candidates: [
            { x: bx + w - sw * 0.5 - 26, y: by + h - 54 },
            { x: bx + w - sw * 0.5 - 24, y: by + 76 },
            { x: bx + sw * 0.5 + 24, y: by + 76 },
            { x: bx + sw * 0.5 + 26, y: by + h - 54 },
            // Title-bar corners & upper frame lip fallback when body rows are dense
            { x: bx + w - sw * 0.5 - 14, y: by + 35 },
            { x: bx + sw * 0.5 + 14, y: by + 35 },
            { x: bx + w - sw * 0.5 - 14, y: by - 2 },
            { x: bx + sw * 0.5 + 14, y: by - 2 },
          ],
          bounds: ledgerBounds,
          kind: "stamp",
          avoidKinds: ["headline"],
          padX: 6,
          padY: 4,
          id: "ledger:stamp",
          text: stTxt,
        });
        drawTiltedWaxSeal(c, placedSt.cx, placedSt.cy, stTxt, subIdx > 0 ? 0.0 : (opts.sealAt ?? 1.2), "#a32e24");
      }
    }

    // Optional right-hand actor or cutout prop (keep speech bubbles strictly outside ledger board)
    if (opts.sideActor) {
      drawStoryPuppet(
        c,
        {
          ...opts.sideActor,
          x: Math.min(1090, bx + w + 128),
          y: by + h + 6,
          scale: opts.sideActor.scale ?? 1.0,
        },
        {
          stageBounds: {
            minX: bx + w + 12,
            minY: 94,
            maxX: 1218,
            maxY: 468,
          },
        },
      );
    } else if (opts.propAssetId && c.stage.images[opts.propAssetId]) {
      placePhysicalCutout(c, opts.propAssetId, Math.min(1070, bx + w + 132), cy + 12, 220, 220, { at: 0.22 });
    }
  } finally {
    c.stage.tracking = prev;
  }
  return { centerPt: { x: cx, y: cy }, sealPt: { x: bx + w - 88, y: by + h - 54 } };
}

/**
 * Phase B: Text-free consistent AI papercut story illustration stage with Ken Burns camera drift,
 * warm dust atmosphere, crisp deterministic vector callout pins, wax seal, and Fail-Open backdrop fallback.
 */
export function drawIllustratedStoryStage(
  c: ShotContext,
  opts: {
    assetId: string;
    fallbackTheme?: StoryBackdropTheme;
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    panFrom?: Point;
    panTo?: Point;
    zoomFrom?: number;
    zoomTo?: number;
    callouts?: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[];
    stampText?: string;
    stampAt?: number;
    evidenceMetric?: string;
    metricLabel?: string;
    actors?: readonly StoryPuppetActorSpec[];
    atmosphere?: "dust" | "snow" | "mist" | "sparks" | "none";
    dark?: boolean;
    subshotIndex?: number;
    subshotTotal?: number;
  },
): { centerPt: Point; leftPt: Point; rightPt: Point } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 304;
  const w = opts.w ?? 968;
  const h = opts.h ?? 388;
  const bx = cx - w * 0.5;
  const by = Math.max(90, cy - h * 0.5);
  const subIdx = Math.max(0, opts.subshotIndex ?? 0);
  const subTot = Math.max(1, opts.subshotTotal ?? 1);
  const dur = Math.max(1.5, c.beat.end - c.beat.start);
  const localU = clamp(c.t / dur, 0, 1);
  const u = (subIdx + localU) / subTot;
  const z0 = opts.zoomFrom ?? 1.03;
  const z1 = opts.zoomTo ?? (subTot > 1 ? 1.15 : 1.11);
  const sc = mix(z0, z1, u);
  const panX = mix(opts.panFrom?.x ?? -14, opts.panTo?.x ?? 14, u);
  const panY = mix(opts.panFrom?.y ?? 6, opts.panTo?.y ?? -6, u);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    g.save();
    g.shadowColor = "rgba(16, 10, 6, 0.38)";
    g.shadowBlur = 20;
    g.shadowOffsetY = 9;
    roundRectPath(g, bx - 10, by - 10, w + 20, h + 20, 18);
    g.fillStyle = "#3f2419";
    g.fill();
    g.strokeStyle = "#e0bc78";
    g.lineWidth = 3.2;
    g.stroke();
    g.restore();

    g.save();
    roundRectPath(g, bx, by, w, h, 13);
    g.clip();
    const im = opts.assetId ? c.stage.images[opts.assetId] : undefined;
    if (im) {
      drawImageCoverRect(g, im, bx, by, w, h, sc, panX, panY);
      const vig = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.32, cx, cy, Math.max(w, h) * 0.68);
      vig.addColorStop(0, "rgba(0,0,0,0)");
      vig.addColorStop(1, "rgba(18, 12, 8, 0.34)");
      g.fillStyle = vig;
      g.fillRect(bx, by, w, h);
    } else {
      drawStoryBackdropScenery(g, opts.fallbackTheme ?? "generic_theatre", bx, by, w, h, c.t);
    }
    drawStageAtmosphereOverlay(g, opts.atmosphere ?? "dust", bx, by, w, h, c.t);
    g.restore();

    // Pre-register fixed stamp seal & evidence metric BEFORE placing actors/bubbles/callout pins
    const stageBounds: OverlayBounds = {
      minX: bx + 12,
      minY: by + 12,
      maxX: bx + w - 12,
      maxY: by + h - 12,
    };
    const stampAtEff = subIdx > 0 ? 0.0 : (opts.stampAt ?? 0.65);
    if (!c.clean && opts.stampText && opts.stampText.trim() && c.t >= stampAtEff) {
      const stTxt = opts.stampText.trim().slice(0, 6);
      const sw = Math.max(78, stTxt.length * 19 + 24);
      registerOverlayBox(
        c,
        makeOverlayBox(bx + 84, by + 56, sw + 10, 48),
        "stamp",
        { id: "illustrated:stamp", text: stTxt },
      );
    }
    let metricBox: { mx: number; my: number; mw: number; mh: number; mTxt: string; lTxt: string } | null = null;
    if (!c.clean && opts.evidenceMetric) {
      const mTxt = opts.evidenceMetric.trim().slice(0, 14);
      const lTxt = (opts.metricLabel ?? "").trim().slice(0, 10);
      const mw = Math.max(158, mTxt.length * 18 + 46);
      const mh = lTxt ? 68 : 50;
      const mx = bx + w - mw - 20;
      const my = by + 20;
      metricBox = { mx, my, mw, mh, mTxt, lTxt };
      registerOverlayBox(
        c,
        { x1: mx, y1: my, x2: mx + mw, y2: my + mh },
        "metric",
        { id: "illustrated:metric", text: mTxt },
      );
    }

    if (opts.actors && opts.actors.length > 0) {
      actStoryPuppetVignette(c, {
        cx,
        floorY: by + h - 38,
        stageBounds,
        actors: opts.actors,
      });
    }
    if (opts.callouts && opts.callouts.length > 0) {
      const adjCallouts = subIdx > 0
        ? opts.callouts.map((co) => ({ ...co, at: 0.0 }))
        : opts.callouts;
      drawVectorCalloutPins(c, bx, by, w, h, adjCallouts);
    }
    if (opts.stampText) {
      drawTiltedWaxSeal(c, bx + 84, by + 56, opts.stampText, stampAtEff);
    }
    if (metricBox) {
      const { mx, my, mw, mh, mTxt, lTxt } = metricBox;
      roundRectPath(g, mx, my, mw, mh, 8);
      g.fillStyle = "rgba(250, 241, 222, 0.94)";
      g.fill();
      g.strokeStyle = "#9b2f24";
      g.lineWidth = 2.4;
      g.stroke();
      if (lTxt) {
        c.stage.text(lTxt, mx + mw * 0.5, my + 20, 14, "#6b4d34", { weight: 740 });
        c.stage.text(mTxt, mx + mw * 0.5, my + 47, 23, "#9b2f24", { weight: 840 });
      } else {
        c.stage.text(mTxt, mx + mw * 0.5, my + 26, 23, "#9b2f24", { weight: 840 });
      }
    }
  } finally {
    c.stage.tracking = prev;
  }
  return {
    centerPt: { x: cx, y: cy },
    leftPt: { x: bx + w * 0.25, y: cy },
    rightPt: { x: bx + w * 0.75, y: cy },
  };
}

/**
 * Phase C: 3-layer 2.5D papercut tunnel-book parallax diorama stage (`三层 2.5D 立体书视差舞台`).
 * Drives independent depth drift across clean background (`0.35x`), midground RGBA (`0.78x`),
 * and foreground RGBA (`1.28x`) with soft cardstock shadows and volumetric atmosphere.
 */
export function drawParallaxDioramaStage(
  c: ShotContext,
  opts: {
    bgAssetId: string;
    midAssetId?: string;
    fgAssetId?: string;
    fallbackTheme?: StoryBackdropTheme;
    cx?: number;
    cy?: number;
    w?: number;
    h?: number;
    driftX?: number;
    driftY?: number;
    zoomSpan?: number;
    atmosphere?: "dust" | "snow" | "mist" | "sparks" | "none";
    callouts?: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[];
    actors?: readonly StoryPuppetActorSpec[];
    stampText?: string;
    stampAt?: number;
    dark?: boolean;
    subshotIndex?: number;
    subshotTotal?: number;
    godRays?: boolean;
    prosceniumFrame?: boolean;
  },
): { centerPt: Point; leftPt: Point; rightPt: Point } {
  const cx = opts.cx ?? 640;
  const cy = opts.cy ?? 304;
  const w = opts.w ?? 968;
  const h = opts.h ?? 388;
  const bx = cx - w * 0.5;
  const by = Math.max(90, cy - h * 0.5);
  const subIdx = Math.max(0, opts.subshotIndex ?? 0);
  const subTot = Math.max(1, opts.subshotTotal ?? 1);
  const dur = Math.max(1.5, c.beat.end - c.beat.start);
  const localU = clamp(c.t / dur, 0, 1);
  const u = (subIdx + localU) / subTot;
  // Smooth ease-in-out sway combined with forward dolly zoom (continuous across sub-shots)
  const easeU = 0.5 - 0.5 * Math.cos(u * Math.PI);
  const driftX = opts.driftX ?? 40;
  const driftY = opts.driftY ?? 8;
  const zSpan = opts.zoomSpan ?? (subTot > 1 ? 0.14 : 0.10);
  const dxBase = mix(-driftX, driftX, easeU);
  const dyBase = mix(driftY, -driftY, easeU);

  const g = c.stage.g;
  const prev = c.stage.tracking;
  c.stage.tracking = false;
  try {
    // Double-layered embossed tunnel-book proscenium box
    g.save();
    g.shadowColor = "rgba(12, 8, 6, 0.44)";
    g.shadowBlur = 22;
    g.shadowOffsetY = 10;
    roundRectPath(g, bx - 14, by - 14, w + 28, h + 28, 20);
    g.fillStyle = "#2d1912";
    g.fill();
    g.strokeStyle = "#e0bc78";
    g.lineWidth = 3.2;
    g.stroke();
    roundRectPath(g, bx - 5, by - 5, w + 10, h + 10, 15);
    g.strokeStyle = "#7a5330";
    g.lineWidth = 2.4;
    g.stroke();
    g.restore();

    g.save();
    roundRectPath(g, bx, by, w, h, 12);
    g.clip();

    const bgIm = opts.bgAssetId ? c.stage.images[opts.bgAssetId] : undefined;
    const midIm = opts.midAssetId ? c.stage.images[opts.midAssetId] : undefined;
    const fgIm = opts.fgAssetId ? c.stage.images[opts.fgAssetId] : undefined;

    // Layer 1: Far background (0.28x drift, subtle zoom; optical DoF baked upstream when available)
    if (bgIm) {
      drawImageCoverRect(g, bgIm, bx, by, w, h, 1.09 + u * zSpan * 0.35, dxBase * 0.28, dyBase * 0.25);
    } else {
      drawStoryBackdropScenery(g, opts.fallbackTheme ?? "generic_theatre", bx, by, w, h, c.t);
    }

    // Aerial perspective band + gentle drifting volumetric god-rays between far background and midground
    const atm = opts.atmosphere ?? "mist";
    drawStageAtmosphereOverlay(g, atm, bx, by, w, h, c.t);
    if (opts.godRays !== false) {
      g.save();
      const rayTint = atm === "snow" ? "210, 232, 255" : "255, 232, 186";
      const rayShift = (easeU - 0.5) * 68;
      for (const [rxFrac, rw, alpha] of [
        [0.18, 96, 0.09],
        [0.48, 128, 0.07],
        [0.74, 84, 0.08],
      ] as const) {
        const rx = bx + w * rxFrac + rayShift;
        const rg = g.createLinearGradient(rx - 40, by, rx + 110, by + h);
        rg.addColorStop(0, `rgba(${rayTint}, ${alpha})`);
        rg.addColorStop(0.65, `rgba(${rayTint}, ${(alpha * 0.38).toFixed(3)})`);
        rg.addColorStop(1, `rgba(${rayTint}, 0)`);
        g.fillStyle = rg;
        g.beginPath();
        g.moveTo(rx - rw * 0.45, by - 10);
        g.lineTo(rx + rw * 0.55, by - 10);
        g.lineTo(rx + rw * 0.55 + 150, by + h + 10);
        g.lineTo(rx - rw * 0.45 + 150, by + h + 10);
        g.closePath();
        g.fill();
      }
      g.restore();
    }

    // Layer 2: Midground RGBA cutout (0.78x drift + cardstock drop shadow)
    if (midIm) {
      g.save();
      g.shadowColor = "rgba(10, 8, 6, 0.36)";
      g.shadowBlur = 12;
      g.shadowOffsetY = 6;
      drawImageCoverRect(g, midIm, bx, by, w, h, 1.10 + u * zSpan * 0.85, dxBase * 0.78, dyBase * 0.72);
      g.restore();
    }

    // Pre-register stamp seal before actors/bubbles/callouts in parallax diorama stage
    const parallaxBounds: OverlayBounds = {
      minX: bx + 12,
      minY: by + 12,
      maxX: bx + w - 12,
      maxY: by + h - 12,
    };
    const stampAtEff = subIdx > 0 ? 0.0 : (opts.stampAt ?? 0.7);
    if (!c.clean && opts.stampText && opts.stampText.trim() && c.t >= stampAtEff) {
      const stTxt = opts.stampText.trim().slice(0, 6);
      const sw = Math.max(78, stTxt.length * 19 + 24);
      registerOverlayBox(
        c,
        makeOverlayBox(bx + 86, by + 56, sw + 10, 48),
        "stamp",
        { id: "parallax:stamp", text: stTxt },
      );
    }

    // Optional puppet actors standing between midground and foreground lip
    if (opts.actors && opts.actors.length > 0) {
      actStoryPuppetVignette(c, {
        cx,
        floorY: by + h - 36,
        stageBounds: parallaxBounds,
        actors: opts.actors,
      });
    }

    // Layer 3: Foreground RGBA cutout (1.34x drift + deep diorama shadow)
    if (fgIm) {
      g.save();
      g.shadowColor = "rgba(8, 6, 4, 0.50)";
      g.shadowBlur = 18;
      g.shadowOffsetY = 9;
      drawImageCoverRect(g, fgIm, bx, by, w, h, 1.12 + u * zSpan * 1.4, dxBase * 1.34, dyBase * 1.18);
      g.restore();
    }

    // Layer 4: Extreme near-plane proscenium parallax silhouette corners (<= 28px rim, 1.52x drift)
    if (opts.prosceniumFrame !== false) {
      const fx = dxBase * 1.52 * 0.32;
      g.save();
      g.fillStyle = "rgba(24, 14, 10, 0.62)";
      // Left scalloped wing
      g.beginPath();
      g.moveTo(bx - 16, by - 12);
      g.lineTo(bx + 26 + fx, by - 12);
      g.quadraticCurveTo(bx + 8 + fx, by + h * 0.45, bx + 24 + fx, by + h + 12);
      g.lineTo(bx - 16, by + h + 12);
      g.closePath();
      g.fill();
      // Right scalloped wing
      g.beginPath();
      g.moveTo(bx + w + 16, by - 12);
      g.lineTo(bx + w - 26 + fx, by - 12);
      g.quadraticCurveTo(bx + w - 8 + fx, by + h * 0.45, bx + w - 24 + fx, by + h + 12);
      g.lineTo(bx + w + 16, by + h + 12);
      g.closePath();
      g.fill();
      g.restore();
    }

    // Crisp inner shadow vignette inside tunnel-box mouth
    const boxVig = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.34, cx, cy, Math.max(w, h) * 0.68);
    boxVig.addColorStop(0, "rgba(0,0,0,0)");
    boxVig.addColorStop(1, "rgba(12, 8, 6, 0.36)");
    g.fillStyle = boxVig;
    g.fillRect(bx, by, w, h);
    g.restore();

    if (opts.callouts && opts.callouts.length > 0) {
      const adjCallouts = subIdx > 0
        ? opts.callouts.map((co) => ({ ...co, at: 0.0 }))
        : opts.callouts;
      drawVectorCalloutPins(c, bx, by, w, h, adjCallouts);
    }
    if (opts.stampText) {
      drawTiltedWaxSeal(c, bx + 86, by + 56, opts.stampText, stampAtEff);
    }
  } finally {
    c.stage.tracking = prev;
  }
  return {
    centerPt: { x: cx, y: cy },
    leftPt: { x: bx + w * 0.25, y: cy },
    rightPt: { x: bx + w * 0.75, y: cy },
  };
}
