import type { Point, ShotContext } from "./types";
import { clamp, landPose, mix, phase, SPRING, springEase } from "./motion";
import { contactShadow, landGroup } from "./staging";
import { foldPanel, snapClip, tearSheet, turnPage, unfoldMap, unrollTape } from "./actions";
import { drawPuppetRig, type PuppetBeat, type PuppetGesture, type PuppetMood, type PuppetRigSpec } from "./puppetRig";
import { actStoryPuppetVignette, drawStoryPuppet, type StoryPuppetActorSpec } from "./storyPuppets";
import { getOverlayBoxes, makeOverlayBox, placeOverlayBox, registerOverlayBox, type OverlayBounds } from "./overlayLayout";
import {
  drawAdaptiveRevealOrCompare, drawCrossBadge, drawEaselStandee, drawPapercutCheckBadge,
  drawPapercutPointerLine, drawStackedCard, drawWarnBadge, drawWashiTape,
  fillPaperGrain, fitCanvasFontSize, roundRectPath, splitBalancedCardLines,
} from "./papercutStage";

export type ComicFxKind = "exclamation" | "question" | "shock_bolts" | "sweat_drop" | "steam_puff" | "sparkle_eureka" | "stamp_seal";
export type StoryBackdropTheme =
  | "vienna_snow_street" | "hospital_twin_doors" | "anatomy_crossroad" | "laboratory_bench"
  | "victorian_salon" | "teahouse_parlor" | "evolution_blueprint" | "harbor_bazaar"
  | "stock_exchange_hall" | "european_palace_court" | "office_cubicle_floor"
  | "railway_terminal_platform" | "artisan_workshop_guild" | "generic_theatre";
export type ComicPanelSpec = {
  id: string; assetId?: string; actor?: StoryPuppetActorSpec; title?: string; stampText?: string;
  fxBadge?: ComicFxKind; accent?: string; bgColor?: string; backdropTheme?: StoryBackdropTheme;
  revealAt?: number; speechBubble?: string; panDir?: "left" | "right" | "zoom";
};
export type HostBlockingMode =
  | "offstage" | "left_walk_in" | "left_stand" | "right_walk_in" | "right_stand"
  | "center_left_inspect" | "desk_left" | "desk_right" | "storyteller_desk"
  | "storyteller_desk_closeup" | "standup_mic_left" | "standup_mic_closeup"
  | "standup_spotlight_center" | "duet_walk_in" | "duet_stand" | "duet_desk";
export type StagePuppetOptions = {
  blocking: HostBlockingMode; rig: PuppetRigSpec; speakerId?: string; gavelAt?: number; fanSnapAt?: number;
  dramaStyle?: "standard" | "storyteller" | "standup"; punchAt?: number; moodPunch?: PuppetMood;
  gesturePunch?: PuppetGesture; fxBadge?: ComicFxKind; focusTarget?: Point; secondaryTarget?: Point;
  moodOpen?: PuppetMood; moodPeak?: PuppetMood; moodSettle?: PuppetMood; warnMode?: boolean; at?: number; seed?: number;
};
export type DualStagePuppetsOptions = {
  blocking?: "duet_walk_in" | "duet_stand" | "duet_desk"; leftRig: PuppetRigSpec; rightRig: PuppetRigSpec;
  leftSpeakerId?: string; rightSpeakerId?: string; focusTarget?: Point; secondaryTarget?: Point; at?: number; seed?: number;
};
export type AnchoredObjectTagOpts = { anchor?: Point; badge?: string; accent?: string; fill?: string; fg?: string; at?: number; maxWidth?: number; tilt?: number; tape?: boolean };
export type StoryMapRouteNode = { id: string; label: string; xRatio: number; yRatio: number; year?: string; accent?: string };
export type SplitContrastHalf = { header: string; caption?: string; badge?: string; accent?: string; backdropTheme?: StoryBackdropTheme; assetId?: string; actor?: StoryPuppetActorSpec };

type ScreenBox = { x1: number; y1: number; x2: number; y2: number; cx: number; cy: number; w: number; h: number };
type FrameTagLayoutState = { key: string; registeredBlockings: Set<string>; puppetRects: ScreenBox[]; pillRects: ScreenBox[] };

const smooth01 = (c: ShotContext, at: number, dur = 0.85) => { const p = phase(c.t, at, at + Math.max(0.12, dur)); return p * p * (3 - 2 * p); };
const _untracked = <T>(c: ShotContext, fn: () => T): T => { const prev = c.stage.tracking; c.stage.tracking = false; try { return fn(); } finally { c.stage.tracking = prev; } };
const _rr = (g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number, fill?: string, stroke?: string, lw = 2) => {
  roundRectPath(g, x, y, w, h, r); if (fill) { g.fillStyle = fill; g.fill(); } if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw; g.stroke(); }
};
const _boxOverlap = (a: ScreenBox, b: ScreenBox, px = 10, py = 8) => !(a.x2 + px <= b.x1 || a.x1 - px >= b.x2 || a.y2 + py <= b.y1 || a.y1 - py >= b.y2);

function _drawProsceniumBox(g: CanvasRenderingContext2D, bx: number, by: number, w: number, h: number, pad = 10, r = 16, fill = "#3f2419", stroke = "#e0bc78", lw = 3) {
  g.save(); g.shadowColor = "rgba(16,10,6,0.38)"; g.shadowBlur = 18; g.shadowOffsetY = 8;
  _rr(g, bx - pad, by - pad, w + pad * 2, h + pad * 2, r, fill, stroke, lw); g.restore();
}

function _getFrameTagLayoutState(c: ShotContext): FrameTagLayoutState {
  const sAny = c.stage as unknown as { __tagLayoutState?: FrameTagLayoutState }, key = `${c.beat?.id ?? "shot"}:${c.t.toFixed(4)}`;
  if (!sAny.__tagLayoutState || sAny.__tagLayoutState.key !== key) sAny.__tagLayoutState = { key, registeredBlockings: new Set(), puppetRects: [], pillRects: [] };
  return sAny.__tagLayoutState;
}

const HOST_BOX_TABLE: Record<Exclude<HostBlockingMode, "offstage" | "duet_walk_in" | "duet_stand" | "duet_desk">, [number, number, number, number]> = {
  left_walk_in: [192, 334, 186, 298], left_stand: [192, 334, 186, 298],
  standup_mic_left: [204, 334, 204, 300], standup_mic_closeup: [280, 330, 260, 320],
  standup_spotlight_center: [640, 328, 260, 324], desk_left: [212, 342, 232, 294],
  storyteller_desk: [212, 342, 232, 294], storyteller_desk_closeup: [300, 348, 286, 310],
  center_left_inspect: [252, 334, 188, 298], right_walk_in: [1086, 334, 186, 298],
  right_stand: [1086, 334, 186, 298], desk_right: [1066, 342, 224, 292],
};

export function placePhysicalCutout(
  c: ShotContext, assetId: string, x: number, y: number, maxW: number,
  opts: { maxH?: number; at?: number; fromDx?: number; fromDy?: number; rotation?: number; lift?: number; shadow?: boolean } = {},
) {
  const at = opts.at ?? 0; if (at > 0 && c.t < at) return null;
  const im = c.stage.images[assetId]; if (!im) return null;
  const sc = Math.min(maxW / Math.max(1, im.width), (opts.maxH ?? 248) / Math.max(1, im.height));
  const effW = Math.round(im.width * sc), effH = Math.round(im.height * sc), safeY = Math.min(y, 502 - effH * 0.5);
  if (at <= 0.01) {
    if (opts.shadow !== false) contactShadow(c.stage, x, Math.min(safeY + effH * 0.48, 514), effW * 0.34, 9, 0.34);
    c.stage.image(assetId, { x, y: safeY, w: effW, rotation: opts.rotation ?? 0, lift: opts.lift ?? 3 });
    return { w: effW, h: effH, x, y: safeY };
  }
  landGroup(c.stage, c.t, at, { x: x + (opts.fromDx ?? -24), y: safeY + (opts.fromDy ?? -32), rotation: (opts.rotation ?? 0) - 0.04 }, { x, y: safeY, rotation: opts.rotation ?? 0 },
    { lift: opts.lift ?? 14, shadowW: opts.shadow === false ? 0 : effW * 0.32, shadowY: Math.min(effH * 0.46, 136) },
    (lift) => c.stage.image(assetId, { x: 0, y: 0, w: effW, rotation: 0, lift: 1 + lift * 0.4 }));
  return { w: effW, h: effH, x, y: safeY };
}

export function registerShotLayoutFrame(c: ShotContext, blocking: HostBlockingMode): void {
  const st = _getFrameTagLayoutState(c);
  if (blocking === "offstage" || st.registeredBlockings.has(blocking)) return;
  st.registeredBlockings.add(blocking);
  const push = (wx: number, wy: number, ww: number, wh: number) => {
    const sr = c.stage.worldRect({ x: wx - ww * 0.5, y: wy - wh * 0.5, w: ww, h: wh });
    st.puppetRects.push({ x1: sr.x, y1: sr.y, x2: sr.x + sr.w, y2: sr.y + sr.h, cx: sr.x + sr.w * 0.5, cy: sr.y + sr.h * 0.5, w: sr.w, h: sr.h });
    registerOverlayBox(c, { x1: wx - ww * 0.5, y1: wy - wh * 0.5, x2: wx + ww * 0.5, y2: wy + wh * 0.5 }, "puppet", { id: `host:${blocking}:${Math.round(wx)}` });
  };
  if (blocking === "duet_walk_in" || blocking === "duet_stand" || blocking === "duet_desk") {
    const dw = blocking === "duet_desk" ? 210 : 182; push(176, 338, dw, 298); push(1104, 338, dw, 298); return;
  }
  push(...HOST_BOX_TABLE[blocking]);
}

export function drawAnchoredObjectTag(c: ShotContext, label: string, tagCenter: Point, opts?: AnchoredObjectTagOpts): void;
export function drawAnchoredObjectTag(c: ShotContext, label: string, anchor: Point, tagCenter: Point, opts?: AnchoredObjectTagOpts): void;
export function drawAnchoredObjectTag(c: ShotContext, label: string, pointA: Point, pointBOrOpts: Point | AnchoredObjectTagOpts = {}, maybeOpts?: AnchoredObjectTagOpts): void {
  const twoPts = maybeOpts !== undefined || (typeof (pointBOrOpts as Point).x === "number" && typeof (pointBOrOpts as Point).y === "number");
  const tagCenter: Point = twoPts ? (pointBOrOpts as Point) : pointA;
  const opts: AnchoredObjectTagOpts = twoPts ? (maybeOpts ?? {}) : (pointBOrOpts as AnchoredObjectTagOpts);
  const anchor: Point | undefined = twoPts ? pointA : opts.anchor;
  const at = opts.at ?? 0.25, trimmed = (label ?? "").trim();
  if (c.t < at || !trimmed || c.clean) return;
  const p = smooth01(c, at, 0.55), accent = opts.accent ?? "#1f6356", maxW = opts.maxWidth ?? 332, badge = (opts.badge ?? "").trim();
  const leftPad = badge ? 46 : 20, hPad = leftPad + 20;
  const layout = splitBalancedCardLines(c.stage.g, trimmed, Math.max(88, maxW - hPad), 19.5, 15, 760);
  const cardW = clamp(Math.ceil(layout.maxLineWidth + hPad), badge ? 132 : 104, maxW), innerW = Math.max(64, cardW - hPad);
  const finalSize = layout.maxLineWidth > innerW + 0.5 ? Math.min(...layout.lines.map((ln) => fitCanvasFontSize(c.stage.g, ln, layout.size, innerW, { minSize: 10, weight: 760 }).size)) : layout.size;
  const cardH = layout.lines.length > 1 ? Math.max(58, Math.ceil(finalSize * 2.5 + 16)) : 46;
  const m = c.stage.g.getTransform(), det = m.a * m.d - m.b * m.c;
  const sw = cardW * Math.max(0.5, Math.hypot(m.a, m.b)), sh = cardH * Math.max(0.5, Math.hypot(m.c, m.d));
  const minX = 86 + sw * 0.5, maxX = 1194 - sw * 0.5, minY = 108 + sh * 0.5, maxY = 538 - sh * 0.5;
  if (minX > maxX || minY > maxY) return;
  const makeB = (cx: number, cy: number): ScreenBox => ({ x1: cx - sw * 0.5, y1: cy - sh * 0.5, x2: cx + sw * 0.5, y2: cy + sh * 0.5, cx, cy, w: sw, h: sh });
  const fs = _getFrameTagLayoutState(c), hits = (b: ScreenBox) => fs.puppetRects.some((r) => _boxOverlap(b, r, 10, 6)) || fs.pillRects.some((r) => _boxOverlap(b, r, 12, 8));
  let bx0 = clamp(m.a * tagCenter.x + m.c * tagCenter.y + m.e, minX, maxX);
  const by0 = clamp(m.b * tagCenter.x + m.d * tagCenter.y + m.f, minY, maxY);
  for (const pr of fs.puppetRects) if (_boxOverlap(makeB(bx0, by0), pr, 10, 6)) bx0 = pr.cx < 640 ? clamp(Math.max(bx0, pr.x2 + 12 + sw * 0.5), minX, maxX) : clamp(Math.min(bx0, pr.x1 - 12 - sw * 0.5), minX, maxX);
  const cands: [number, number][] = [[bx0, by0]];
  for (const qr of fs.pillRects) {
    const pr = clamp(qr.x2 + 14 + sw * 0.5, minX, maxX), pl = clamp(qr.x1 - 14 - sw * 0.5, minX, maxX);
    const pu = clamp(qr.y1 - 10 - sh * 0.5, minY, maxY), pd = clamp(qr.y2 + 10 + sh * 0.5, minY, maxY);
    cands.push(...(bx0 >= qr.cx ? [[pr, by0], [pl, by0]] as [number, number][] : [[pl, by0], [pr, by0]] as [number, number][]), [bx0, pu], [bx0, pd], [pr, pu], [pl, pu]);
  }
  for (const f of [0.5, 0.32, 0.68, 0.2, 0.8]) { const sx = mix(minX, maxX, f); cands.push([sx, by0], [sx, clamp(by0 - sh - 12, minY, maxY)]); }
  let res = cands.map(([cx, cy]) => makeB(cx, cy)).find((b) => !hits(b)) ?? null;
  if (!res) { if (fs.pillRects.length) return; res = makeB(bx0, by0); }
  fs.pillRects.push(res);
  const wx = Math.abs(det) < 1e-5 ? res.cx : (m.d * (res.cx - m.e) - m.c * (res.cy - m.f)) / det;
  const wy = Math.abs(det) < 1e-5 ? res.cy : (-m.b * (res.cx - m.e) + m.a * (res.cy - m.f)) / det;
  if (anchor) drawPapercutPointerLine(c, [[anchor.x, anchor.y], [wx, wy]], accent, p, 3.6);
  const tx = (leftPad - 20) * 0.5, region = { x: -cardW * 0.5 + 3, y: -cardH * 0.5 + 2, w: cardW - 6, h: cardH - 4, name: trimmed };
  contactShadow(c.stage, wx, wy + cardH * 0.52, cardW * 0.38, 7, 0.25 * p);
  c.stage.group({ x: wx, y: wy, rotation: opts.tilt ?? 0, scale: 0.9 + 0.1 * springEase(Math.min(1, (c.t - at) * 2.4), 120, 17), opacity: p }, () => {
    c.stage.paper({ x: 0, y: 0, w: cardW, h: cardH, color: opts.fill ?? "#fcf5e3", lift: 3, seed: Math.round(wx * 3 + wy), name: `tag:${trimmed.slice(0, 12)}` });
    if (opts.tape) drawWashiTape(c, 0, -cardH * 0.5 + 1, 48, 13, -0.05, Math.round(wx), accent);
    if (badge) {
      const g = c.stage.g, bx = -cardW * 0.5 + 22;
      g.save(); g.fillStyle = accent; g.beginPath(); g.arc(bx, 0, 13, 0, Math.PI * 2); g.fill(); g.strokeStyle = "#fff8e8"; g.lineWidth = 1.6; g.stroke(); g.restore();
      c.stage.text(badge.slice(0, 4), bx, 1, badge.length >= 3 ? 10.5 : 12.5, "#fff8ea", { weight: 800, owner: `${badge}:${trimmed}` });
    }
    if (layout.lines.length === 1) c.stage.text(layout.lines[0], tx, 1.5, finalSize, opts.fg ?? "#153b36", { weight: 760, owner: trimmed, region });
    else { const lg = Math.max(9, Math.round(finalSize * 0.64)); c.stage.text(layout.lines[0], tx, -lg + 1, finalSize, opts.fg ?? "#153b36", { weight: 760, owner: trimmed, region }); c.stage.text(layout.lines[1], tx, lg + 1.5, finalSize, opts.fg ?? "#153b36", { weight: 760, owner: trimmed, region }); }
  });
}

function _drawSpotlightCone(c: ShotContext, x: number, floorY: number, halfW: number, alphaTop = 0.24, pool = false) {
  _untracked(c, () => {
    const g = c.stage.g; g.save();
    const cg = g.createLinearGradient(x, 24, x, floorY + 20);
    cg.addColorStop(0, `rgba(255,225,150,${alphaTop})`); cg.addColorStop(0.68, `rgba(255,212,128,${alphaTop * 0.45})`); cg.addColorStop(1, "rgba(255,212,128,0)");
    g.fillStyle = cg; g.beginPath(); g.moveTo(x - 38, 0); g.lineTo(x + 38, 0); g.lineTo(x + halfW, floorY + 20); g.lineTo(x - halfW, floorY + 20); g.closePath(); g.fill();
    if (pool) { g.fillStyle = "rgba(255,230,168,0.18)"; g.beginPath(); g.ellipse(x, floorY + 2, halfW * 0.72, 20, 0, 0, Math.PI * 2); g.fill(); }
    g.restore();
  });
}

const STAND_BLOCKINGS: Record<string, [number, number | undefined, "left" | "right", number, number]> = {
  left_walk_in: [198, 76, "right", 148, 466], left_stand: [196, undefined, "right", 148, 466],
  standup_mic_left: [178, undefined, "right", 142, 466], standup_mic_closeup: [276, undefined, "right", 214, 514],
  standup_spotlight_center: [640, undefined, "right", 208, 512], right_walk_in: [1082, 1196, "left", 148, 466],
  right_stand: [1084, undefined, "left", 148, 466], center_left_inspect: [252, 152, "right", 148, 466],
};

export function actStagePuppet(c: ShotContext, opts: StagePuppetOptions): void {
  if (opts.blocking === "offstage") return;
  registerShotLayoutFrame(c, opts.blocking);
  const at = opts.at ?? 0; if (c.t < at) return;
  const localT = Math.max(0, c.t - at), span = Math.max(2.2, c.beat.end - c.beat.start - at);
  const focalA = opts.focusTarget ?? { x: 640, y: 304 }, focalB = opts.secondaryTarget ?? { x: focalA.x + 80, y: focalA.y + 24 };
  const isDeskStory = opts.blocking === "storyteller_desk" || opts.blocking === "storyteller_desk_closeup";
  const beats: PuppetBeat[] = [
    { at: 0, mood: opts.moodOpen ?? (opts.warnMode ? "focus" : "warm"), gesture: opts.dramaStyle === "standup" ? "mic_lean" : opts.warnMode ? "remind" : "open_palm", farGesture: "open_assist", lookAt: focalA, stanceShift: 2, event: "puppet_enter_engage" },
    ...(opts.gavelAt !== undefined && isDeskStory ? [{ at: Math.max(0.08, opts.gavelAt - 0.08), mood: "focus" as PuppetMood, gesture: "gavel_strike" as PuppetGesture, farGesture: "counter_balance" as const, lookAt: focalA, stanceShift: 4, event: "puppet_gavel_strike" }] : []),
    ...(opts.fanSnapAt !== undefined && isDeskStory ? [{ at: Math.max(0.18, opts.fanSnapAt), mood: opts.moodPeak ?? "smirk", gesture: "fan_point" as PuppetGesture, farGesture: "open_assist" as const, lookAt: focalA, pointAt: focalA, stanceShift: 4, blinkOnShift: true, event: "puppet_fan_point" }] : []),
    { at: Math.min(1.35, span * 0.25), mood: opts.moodPeak ?? "focus", gesture: opts.dramaStyle === "standup" ? "shrug" : "point_card", farGesture: opts.dramaStyle === "standup" ? "open_assist" : "counter_balance", lookAt: focalA, ...(opts.dramaStyle === "standup" ? {} : { pointAt: focalA }), stanceShift: 5, blinkOnShift: true, event: "puppet_ik_point_primary" },
    ...(opts.punchAt !== undefined ? [{ at: Math.max(0.12, opts.punchAt), mood: opts.moodPunch ?? (opts.dramaStyle === "standup" ? "deadpan" : "shock"), gesture: opts.gesturePunch ?? (opts.dramaStyle === "standup" ? "shrug" : "fan_point"), farGesture: "open_assist" as const, lookAt: focalA, stanceShift: 6, blinkOnShift: true, event: "puppet_punch_reaction" }] : []),
    { at: Math.min(3.6, span * 0.56), mood: opts.warnMode ? "focus" : "neutral", gesture: opts.secondaryTarget ? "point_card" : "read_down", farGesture: opts.secondaryTarget ? "open_assist" : "rest_down", lookAt: focalB, ...(opts.secondaryTarget ? { pointAt: focalB } : {}), stanceShift: 3, blinkOnShift: true, event: "puppet_shift_secondary" },
    { at: Math.min(5.6, span * 0.78), mood: opts.moodSettle ?? (opts.warnMode ? "neutral" : "warm"), gesture: "open_palm", farGesture: "rest_down", lookAt: focalA, stanceShift: 0, blinkOnShift: true, event: "puppet_settle_close" },
  ];
  const layerShadow = { blur: 3.5, dx: 1.5, dy: 2.5, color: "rgba(20,14,10,0.22)" };

  if (opts.blocking === "desk_left" || opts.blocking === "desk_right" || isDeskStory) {
    const isR = opts.blocking === "desk_right", isCU = opts.blocking === "storyteller_desk_closeup";
    const px = isR ? 1066 : isCU ? 292 : isDeskStory ? 202 : 210, pY = isCU ? 452 : 428, pw = isCU ? 228 : 172, pby = pY + (isCU ? 138 : 104);
    if (isDeskStory) _drawSpotlightCone(c, px, pY + 20, isCU ? 178 : 142, 0.22);
    drawPuppetRig(c.stage, localT, { rig: opts.rig, beats, x: px, y: pby, width: pw, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: opts.speakerId, facing: isR ? "left" : "right", clipBottomY: pY + 3, quantizeFps: 12, seed: opts.seed ?? 41, layerShadow, suppressInlineMoodFx: Boolean(opts.fxBadge), context: c });
    _untracked(c, () => {
      const g = c.stage.g, deskW = isCU ? 286 : isDeskStory ? 224 : 206;
      g.save(); g.shadowColor = "rgba(28,18,10,0.28)"; g.shadowBlur = 8; g.shadowOffsetY = 3;
      _rr(g, px - deskW / 2, pY, deskW, 16, 4, isDeskStory ? "#9b5b36" : "#c08e5c");
      g.fillStyle = isDeskStory ? "#5f341d" : "#7a5334"; g.fillRect(px - deskW / 2 + 12, pY + 16, deskW - 24, 34);
      _rr(g, px - deskW / 2, pY, deskW, 16, 4, undefined, "#f7e7c8", 1.8);
      if (isDeskStory) {
        const fanU = opts.fanSnapAt !== undefined ? clamp((localT - opts.fanSnapAt) / 0.24, 0, 1) : 0;
        g.save(); g.translate(px - (isCU ? 74 : 56), pY - 3);
        if (fanU > 0.05) {
          const sa = 0.16 + fanU * 0.96, rf = isCU ? 44 : 38;
          g.fillStyle = "#f4e6c7"; g.strokeStyle = "#704a2b"; g.lineWidth = 1.6;
          g.beginPath(); g.moveTo(0, 2); g.arc(0, 2, rf, -Math.PI * 0.5 - sa * 0.5, -Math.PI * 0.5 + sa * 0.5); g.closePath(); g.fill(); g.stroke();
          g.strokeStyle = "rgba(112,74,43,0.55)"; g.lineWidth = 1.1;
          for (let rib = -2; rib <= 2; rib++) { const ra = -Math.PI * 0.5 + (rib / 4) * sa; g.beginPath(); g.moveTo(0, 2); g.lineTo(Math.cos(ra) * (rf - 2), 2 + Math.sin(ra) * (rf - 2)); g.stroke(); }
          g.fillStyle = "#d9b066"; g.beginPath(); g.arc(0, 2, 2.8, 0, Math.PI * 2); g.fill();
        } else { g.rotate(-0.08); _rr(g, -30, -5, 60, 8, 3, "#efe0be", "#704a2b", 1.3); g.fillStyle = "#d9b066"; g.beginPath(); g.arc(24, -1, 2.2, 0, Math.PI * 2); g.fill(); }
        g.restore();
        if (isCU) {
          const tx = px + 100, ty = pY - 10, wisp = Math.sin(localT * 2.4) * 2.2;
          g.fillStyle = "#d8e0d6"; g.strokeStyle = "#6c7f72"; g.lineWidth = 1.3; g.beginPath(); g.ellipse(tx, ty + 10, 17, 4, 0, 0, Math.PI * 2); g.fill(); g.stroke();
          _rr(g, tx - 13, ty - 7, 26, 17, 5, "#e8eee5", "#6e8275", 1.4); g.fillStyle = "#c7d4c6"; g.fillRect(tx - 11, ty - 6, 22, 3);
          g.strokeStyle = "rgba(255,248,232,0.34)"; g.lineWidth = 1.5; g.lineCap = "round";
          g.beginPath(); g.moveTo(tx - 4, ty - 11); g.bezierCurveTo(tx - 7 + wisp, ty - 16, tx - 1 - wisp, ty - 21, tx - 4 + wisp * 0.5, ty - 26);
          g.moveTo(tx + 4, ty - 11); g.bezierCurveTo(tx + 1 - wisp, ty - 16, tx + 7 + wisp, ty - 20, tx + 3, ty - 25); g.stroke();
        }
        const gDt = localT - (opts.gavelAt ?? 0.35), lift = gDt >= -0.22 && gDt < 0 ? Math.sin(((gDt + 0.22) / 0.22) * Math.PI * 0.5) * 16 : gDt >= 0 && gDt < 0.16 ? (1 - gDt / 0.16) * -1.6 : 0;
        const gx = px + (isCU ? 44 : 52), gy = pY - 8 - lift;
        g.save(); g.shadowColor = "rgba(24,12,6,0.32)"; g.shadowBlur = 4 + lift * 0.25; g.shadowOffsetY = 2 + lift * 0.2;
        _rr(g, gx - 24, gy - 7, 48, 14, 3, "#5c2018"); g.fillStyle = "#8a3a29"; g.fillRect(gx - 21, gy - 5, 42, 4);
        _rr(g, gx - 24, gy - 7, 48, 14, 3, undefined, "#f3d39c", 1.4); g.restore();
        if (gDt >= 0 && gDt <= 0.72) {
          const ru = clamp(gDt / 0.72, 0, 1);
          for (const [dr, am] of [[0, 0.72], [-10, 0.42]] as const) {
            if (16 + ru * 42 + dr > 4) { g.strokeStyle = `rgba(235,194,112,${(1 - ru) * am})`; g.lineWidth = 2 * (1 - ru * 0.45); g.beginPath(); g.arc(gx, pY - 8, 16 + ru * 42 + dr, Math.PI * 1.12, Math.PI * 1.88); g.stroke(); }
          }
        }
      }
      g.restore();
    });
    if (opts.fxBadge) drawComicFxBadge(c, { kind: opts.fxBadge, x: px + (isR ? -pw * 0.48 : pw * 0.48), y: pby - pw * 1.52, at: opts.punchAt ?? opts.gavelAt ?? 0.45, scale: isCU ? 0.78 : 0.68 });
    return;
  }

  const [targetX, walkFromX, facing, rigW, floorY] = STAND_BLOCKINGS[opts.blocking] ?? [198, undefined, "right", 148, 466];
  const isStandup = opts.blocking.startsWith("standup_");
  if (isStandup) _drawSpotlightCone(c, targetX, floorY, opts.blocking === "standup_spotlight_center" ? 210 : 148, 0.28, true);
  const shX = walkFromX !== undefined ? mix(walkFromX, targetX, 0.5 - 0.5 * Math.cos(clamp(localT / 1.05, 0, 1) * Math.PI)) : targetX;
  contactShadow(c.stage, shX + (facing === "right" ? 4 : -4), floorY, rigW * 0.37, 9, 0.35);
  const solved = drawPuppetRig(c.stage, localT, { rig: opts.rig, beats, x: targetX, y: floorY, walkFromX, walkDuration: 1.05, width: rigW, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: opts.speakerId, facing, quantizeFps: 12, seed: opts.seed ?? 37, layerShadow, suppressInlineMoodFx: Boolean(opts.fxBadge), context: c });
  if (isStandup) _untracked(c, () => {
    const g = c.stage.g, mx = targetX + (opts.blocking === "standup_mic_closeup" ? 98 : opts.blocking === "standup_spotlight_center" ? 84 : 74);
    const myFoot = floorY + 2, myTop = opts.blocking === "standup_mic_closeup" ? 306 : opts.blocking === "standup_spotlight_center" ? 318 : 334;
    contactShadow(c.stage, mx, myFoot, 22, 5, 0.38);
    g.save(); _rr(g, mx - 20, myFoot - 7, 40, 8, 4, "#3a3532", "#e8d5b0", 1.3);
    g.strokeStyle = "#c99b53"; g.lineWidth = 4.2; g.beginPath(); g.moveTo(mx, myFoot - 7); g.lineTo(mx, myTop + 14); g.stroke();
    g.translate(mx + 2, myTop + 4); g.rotate(-0.22); _rr(g, -9, -15, 18, 26, 8, "#d9b066", "#fff5dd", 1.6);
    if (solved.isSpeaking) { const wu = (localT * 2.2) % 1; g.strokeStyle = `rgba(255,232,165,${(1 - wu) * 0.65})`; g.lineWidth = 2; g.beginPath(); g.arc(0, -2, 16 + wu * 22, -Math.PI * 0.45, Math.PI * 0.45); g.stroke(); }
    g.restore();
  });
  if (opts.fxBadge) drawComicFxBadge(c, { kind: opts.fxBadge, x: targetX + (facing === "right" ? rigW * 0.52 : -rigW * 0.52), y: floorY - rigW * 1.5, at: opts.punchAt ?? 0.42, scale: rigW > 200 ? 0.78 : 0.68 });
}

export function actDualStagePuppets(c: ShotContext, opts: DualStagePuppetsOptions): void {
  const mode = opts.blocking ?? "duet_stand"; registerShotLayoutFrame(c, mode);
  const at = opts.at ?? 0; if (c.t < at) return;
  const localT = Math.max(0, c.t - at), leftId = opts.leftSpeakerId ?? opts.leftRig.actorId, rightId = opts.rightSpeakerId ?? opts.rightRig.actorId;
  const focalA = opts.focusTarget ?? { x: 640, y: 304 }, focalB = opts.secondaryTarget ?? { x: 640, y: 316 };
  const shotStart = c.beat.start + at, turns: { speaker: string; relStart: number }[] = [];
  for (const q of (c.score?.cues ?? []).filter((q) => q.end > shotStart + 0.05 && q.start < c.beat.end - 0.05)) {
    const spk = q.speaker ?? leftId;
    if (!turns.length || turns[turns.length - 1].speaker !== spk) turns.push({ speaker: spk, relStart: Math.max(0, q.start - shotStart) });
  }
  const lBeats: PuppetBeat[] = [], rBeats: PuppetBeat[] = [];
  if (!turns.length) {
    lBeats.push({ at: 0, mood: "warm", gesture: "open_palm", farGesture: "open_assist", lookAt: focalA, stanceShift: 3, event: "duet_left_open" });
    rBeats.push({ at: 0, mood: "neutral", gesture: "rest", farGesture: "rest_down", lookAt: focalB, stanceShift: -2, event: "duet_right_listen" });
  } else turns.forEach((turn, idx) => {
    const tAt = idx === 0 ? 0 : turn.relStart, sb = idx > 0;
    if (turn.speaker === leftId) {
      lBeats.push({ at: tAt, mood: idx % 3 === 1 ? "focus" : "warm", gesture: idx % 2 === 0 ? "point_card" : "open_palm", farGesture: idx % 2 === 0 ? "counter_balance" : "open_assist", lookAt: idx % 3 === 2 ? { x: 1076, y: 286 } : focalA, ...(idx % 2 === 0 ? { pointAt: focalA } : {}), stanceShift: 4, blinkOnShift: sb, event: `duet_left_turn_${idx}` });
      rBeats.push({ at: tAt, mood: idx % 2 === 0 ? "neutral" : "focus", gesture: idx % 3 === 1 ? "read_down" : "rest", farGesture: "rest_down", lookAt: idx % 2 === 0 ? { x: 204, y: 286 } : focalA, stanceShift: -2, blinkOnShift: sb, event: `duet_right_listen_${idx}` });
    } else {
      rBeats.push({ at: tAt, mood: idx % 2 === 1 ? "focus" : "warm", gesture: idx % 2 === 1 ? "remind" : "point_card", farGesture: idx % 2 === 1 ? "open_assist" : "counter_balance", lookAt: idx % 3 === 2 ? { x: 204, y: 286 } : focalB, pointAt: focalB, stanceShift: 4, blinkOnShift: sb, event: `duet_right_turn_${idx}` });
      lBeats.push({ at: tAt, mood: idx % 2 === 0 ? "warm" : "neutral", gesture: idx % 3 === 2 ? "empathy" : "rest", farGesture: "rest_down", lookAt: idx % 2 === 0 ? { x: 1076, y: 286 } : focalB, stanceShift: -2, blinkOnShift: sb, event: `duet_left_listen_${idx}` });
    }
  });
  const layerShadow = { blur: 3.5, dx: 1.5, dy: 2.5, color: "rgba(20,14,10,0.22)" }, bs = opts.seed ?? 53;
  if (mode === "duet_desk") {
    const py = 428;
    drawPuppetRig(c.stage, localT, { rig: opts.leftRig, beats: lBeats, x: 186, y: py + 104, width: 168, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: leftId, facing: "right", clipBottomY: py + 3, quantizeFps: 12, seed: bs, layerShadow, actorId: leftId, context: c });
    drawPuppetRig(c.stage, localT, { rig: opts.rightRig, beats: rBeats, x: 1094, y: py + 104, width: 168, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: rightId, facing: "left", clipBottomY: py + 3, quantizeFps: 12, seed: bs + 19, layerShadow, actorId: rightId, context: c });
    _untracked(c, () => {
      const g = c.stage.g;
      for (const [px, tf, bf] of [[186, "#b88454", "#734c2f"], [1094, "#8aa69b", "#46685d"]] as const) {
        g.save(); g.shadowColor = "rgba(24,16,8,0.28)"; g.shadowBlur = 8; g.shadowOffsetY = 3;
        _rr(g, px - 97, py, 194, 14, 4, tf); g.fillStyle = bf; g.fillRect(px - 85, py + 14, 170, 28);
        _rr(g, px - 97, py, 194, 14, 4, undefined, "#f7e7c8", 1.7); g.restore();
      }
    });
    return;
  }
  const walk = mode === "duet_walk_in", eu = walk ? 0.5 - 0.5 * Math.cos(clamp(localT / 1.05, 0, 1) * Math.PI) : 1;
  contactShadow(c.stage, (walk ? mix(66, 172, eu) : 172) + 4, 466, 51, 9, 0.35);
  contactShadow(c.stage, (walk ? mix(1214, 1108, eu) : 1108) - 4, 466, 51, 9, 0.35);
  drawPuppetRig(c.stage, localT, { rig: opts.leftRig, beats: lBeats, x: 172, y: 466, walkFromX: walk ? 66 : undefined, walkDuration: 1.05, width: 142, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: leftId, facing: "right", quantizeFps: 12, seed: bs, layerShadow, actorId: leftId, context: c });
  drawPuppetRig(c.stage, localT, { rig: opts.rightRig, beats: rBeats, x: 1108, y: 466, walkFromX: walk ? 1214 : undefined, walkDuration: 1.05, width: 142, spanOrBeat: c.beat, cues: c.score?.cues, speakerId: rightId, facing: "left", quantizeFps: 12, seed: bs + 19, layerShadow, actorId: rightId, context: c });
}

export function drawOpenChronicleCodex(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; leftAsset: string; rightAsset: string; turnAt?: number; leftTag?: string; rightTag?: string; badgeLeft?: string; badgeRight?: string; accent?: string; sealText?: string }) {
  const cx = opts.cx ?? 664, cy = opts.cy ?? 310, w = opts.w ?? 740, h = opts.h ?? 346, turnAt = opts.turnAt ?? 0.65, accent = opts.accent ?? "#aa453b";
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(cx, cy); g.shadowColor = "rgba(24,16,8,0.34)"; g.shadowBlur = 16; g.shadowOffsetY = 7;
    _rr(g, -w * 0.5 - 16, -h * 0.5 - 14, w + 32, h + 28, 16, "#5c3d28", "#d9b37c", 2);
    g.shadowColor = "transparent"; g.fillStyle = "#3e2718"; g.fillRect(-10, -h * 0.5 - 14, 20, h + 28); g.restore();
  });
  c.stage.paper({ x: cx - w * 0.25 - 3, y: cy, w: w * 0.49, h, color: "#faf2df", seed: 601, lift: 3, name: "codex-left-leaf" });
  const tp = turnPage(c.stage, c.t, { start: turnAt, end: turnAt + 1.25, x: cx, y: cy, w, h, color: "#f6ebd2", seed: 607 });
  const lp = { x: cx - w * 0.25, y: cy - 16 }, rp = { x: cx + w * 0.25, y: cy - 16 };
  placePhysicalCutout(c, opts.leftAsset, lp.x, lp.y, w * 0.34, { maxH: h * 0.62, at: 0.1 });
  if (tp.progress > 0.42) placePhysicalCutout(c, opts.rightAsset, rp.x, rp.y, w * 0.34, { maxH: h * 0.62, at: turnAt + 0.45, fromDx: 16, fromDy: -16 });
  const inkP = smooth01(c, turnAt + 1.05, 0.75);
  if (inkP > 0.02) _untracked(c, () => {
    const g = c.stage.g; g.save(); g.strokeStyle = accent; g.lineWidth = 3.2; g.lineCap = "round";
    g.beginPath(); g.moveTo(rp.x - w * 0.15, cy + h * 0.33); g.lineTo(rp.x - w * 0.15 + w * 0.3 * inkP, cy + h * 0.33); g.stroke();
    if (inkP > 0.55) { const sp = springEase(Math.min(1, (inkP - 0.55) * 2.4), 130, 15); g.translate(cx + w * 0.41, cy - h * 0.35); g.scale(sp, sp); g.fillStyle = accent; g.beginPath(); g.arc(0, 0, 22, 0, Math.PI * 2); g.fill(); g.strokeStyle = "#fff4dc"; g.lineWidth = 2; g.beginPath(); g.arc(0, 0, 17, 0, Math.PI * 2); g.stroke(); }
    g.restore();
  });
  if (opts.leftTag) drawAnchoredObjectTag(c, opts.leftTag, { x: lp.x, y: lp.y + 72 }, { x: lp.x, y: cy + h * 0.36 }, { badge: opts.badgeLeft, accent: "#2c5364", at: 0.32, maxWidth: w * 0.44 });
  if (opts.rightTag) drawAnchoredObjectTag(c, opts.rightTag, { x: rp.x, y: rp.y + 72 }, { x: rp.x, y: cy + h * 0.36 }, { badge: opts.badgeRight, accent, at: turnAt + 0.95, maxWidth: w * 0.44 });
  return { leftFocus: lp, rightFocus: rp };
}

export function drawUnfoldingExpeditionMap(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; waypoints: Array<{ assetId: string; pt: Point; tag?: string; badge?: string }>; accent?: string }) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 312, w = opts.w ?? 960, h = opts.h ?? 356, accent = opts.accent ?? "#c3934d";
  unfoldMap(c.stage, c.t, {
    start: 0.05, end: 1.05, x: cx, y: cy, w, h, panels: 4, color: "#f3e6c8", seed: 709,
    label: (s, idx, open) => {
      if (open < 0.35) return;
      _untracked(c, () => {
        const g = s.g, lw = w / 4; g.save(); g.strokeStyle = "rgba(122,96,60,0.16)"; g.lineWidth = 1.1;
        for (let gy = -h * 0.36; gy <= h * 0.36; gy += 56) { g.beginPath(); g.moveTo(-lw * 0.44, gy); g.lineTo(lw * 0.44, gy); g.stroke(); }
        if (idx === 3) {
          g.translate(lw * 0.24, -h * 0.32); g.strokeStyle = "rgba(138,72,44,0.48)"; g.lineWidth = 1.8; g.beginPath(); g.arc(0, 0, 22, 0, Math.PI * 2); g.stroke();
          g.fillStyle = "rgba(170,69,59,0.65)"; g.beginPath(); g.moveTo(0, -26); g.lineTo(6, 0); g.lineTo(0, -6); g.lineTo(-6, 0); g.closePath(); g.fill();
        }
        g.restore();
      });
    },
  });
  const pts = opts.waypoints.map((wp) => wp.pt), rp = smooth01(c, 0.85, 1.6);
  if (pts.length >= 2 && rp > 0.01) _untracked(c, () => {
    const g = c.stage.g; g.save(); g.setLineDash([9, 7]); g.strokeStyle = "rgba(110,82,48,0.34)"; g.lineWidth = 3.5;
    g.beginPath(); pts.forEach((p, i) => (i ? g.lineTo(p.x, p.y) : g.moveTo(p.x, p.y))); g.stroke(); g.setLineDash([]);
    g.strokeStyle = accent; g.lineWidth = 5.5; g.lineCap = "round"; g.lineJoin = "round";
    let rem = rp * (pts.length - 1), hx = pts[0].x, hy = pts[0].y;
    g.beginPath(); g.moveTo(hx, hy);
    for (let i = 1; i < pts.length && rem > 0; i++) { const seg = Math.min(1, rem); hx = mix(pts[i - 1].x, pts[i].x, seg); hy = mix(pts[i - 1].y, pts[i].y, seg); g.lineTo(hx, hy); rem -= 1; }
    g.stroke(); g.fillStyle = accent; g.beginPath(); g.arc(hx, hy, 9.5, 0, Math.PI * 2); g.fill(); g.strokeStyle = "#fff8e6"; g.lineWidth = 2.4; g.stroke(); g.restore();
  });
  opts.waypoints.forEach((wp, i) => {
    const at = 0.7 + i * 0.55; placePhysicalCutout(c, wp.assetId, wp.pt.x, wp.pt.y - 18, 186, { maxH: 174, at, fromDy: -28 });
    if (wp.tag) drawAnchoredObjectTag(c, wp.tag, { x: wp.pt.x, y: wp.pt.y + 42 }, { x: wp.pt.x, y: Math.min(484, wp.pt.y + (wp.pt.y > 312 ? 98 : 92)) }, { badge: wp.badge, accent, at: at + 0.25, maxWidth: 288 });
  });
  return { startPt: pts[0] ?? { x: cx - 220, y: cy }, endPt: pts[pts.length - 1] ?? { x: cx + 220, y: cy } };
}

export function drawArticulatedBalanceScale(c: ShotContext, opts: { cx?: number; baseY?: number; beamWidth?: number; leftAsset: string; rightAsset: string; leftTag?: string; rightTag?: string; badgeLeft?: string; badgeRight?: string; finalTilt?: number; accentLeft?: string; accentRight?: string }) {
  const cx = opts.cx ?? 680, baseY = opts.baseY ?? 442, pillarH = 198, pivotY = baseY - pillarH, hb = (opts.beamWidth ?? 432) * 0.5;
  const dL = springEase(clamp((c.t - 0.25) / 0.85, 0, 1), 118, 13), dR = springEase(clamp((c.t - 1.35) / 0.95, 0, 1), 112, 13);
  const fTilt = opts.finalTilt ?? 0.16, tilt = -0.15 * dL * (1 - dR) + fTilt * dR;
  const lTip = { x: cx - hb * Math.cos(tilt), y: pivotY - hb * Math.sin(tilt) }, rTip = { x: cx + hb * Math.cos(tilt), y: pivotY + hb * Math.sin(tilt) };
  const lPan = { x: lTip.x, y: lTip.y + 92 }, rPan = { x: rTip.x, y: rTip.y + 92 };
  _untracked(c, () => {
    const g = c.stage.g; contactShadow(c.stage, cx, baseY + 5, 114, 10, 0.5);
    _rr(g, cx - 92, baseY - 18, 184, 22, 8, "#6e492c", "#f2dec0", 1.8); _rr(g, cx - 11, pivotY, 22, pillarH - 16, 6, "#c8964e", "#fff3d6", 1.6);
    g.save(); g.translate(cx, pivotY); g.rotate(tilt); g.shadowColor = "rgba(28,18,8,0.25)"; g.shadowBlur = 7; g.shadowOffsetY = 3;
    _rr(g, -hb - 12, -8, hb * 2 + 24, 16, 8, "#d9a657", "#fff6e0", 1.8); g.fillStyle = "#8a5a36"; g.beginPath(); g.arc(0, 0, 14, 0, Math.PI * 2); g.fill(); g.stroke(); g.restore();
    for (const [tip, pan] of [[lTip, lPan], [rTip, rPan]] as const) {
      g.strokeStyle = "#8c6d46"; g.lineWidth = 2.2; g.beginPath(); g.moveTo(tip.x, tip.y); g.lineTo(pan.x - 64, pan.y); g.moveTo(tip.x, tip.y); g.lineTo(pan.x + 64, pan.y); g.stroke();
      g.fillStyle = "#cfa054"; g.beginPath(); g.arc(pan.x, pan.y - 4, 70, 0.06 * Math.PI, 0.94 * Math.PI); g.closePath(); g.fill(); g.strokeStyle = "#fff4db"; g.lineWidth = 1.8; g.stroke();
    }
  });
  c.stage.bounds({ x: cx - hb - 76, y: pivotY - 28, w: (hb + 76) * 2, h: baseY - pivotY + 38, name: "动平衡天平机关" });
  placePhysicalCutout(c, opts.leftAsset, lPan.x, lPan.y - 58, 158, { maxH: 142, at: 0.2, shadow: false });
  placePhysicalCutout(c, opts.rightAsset, rPan.x, rPan.y - 58, 158, { maxH: 142, at: 1.3, fromDx: 22, shadow: false });
  if (opts.leftTag) drawAnchoredObjectTag(c, opts.leftTag, { x: lPan.x, y: lPan.y + 8 }, { x: cx - 195, y: 492 }, { badge: opts.badgeLeft, accent: opts.accentLeft ?? "#aa453b", at: 0.55, maxWidth: 282 });
  if (opts.rightTag) drawAnchoredObjectTag(c, opts.rightTag, { x: rPan.x, y: rPan.y + 8 }, { x: cx + 195, y: 492 }, { badge: opts.badgeRight, accent: opts.accentRight ?? "#1f6356", at: 1.65, maxWidth: 282 });
  return { pivotPt: { x: cx, y: pivotY + 40 }, heavyPt: fTilt >= 0 ? { x: rPan.x, y: rPan.y - 45 } : { x: lPan.x, y: lPan.y - 45 } };
}

export function drawPeelingStrataCutaway(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; surfaceAsset: string; deepAsset: string; peelAt?: number; surfaceTag?: string; deepTag?: string; badgeSurface?: string; badgeDeep?: string; accent?: string }) {
  const cx = opts.cx ?? 684, cy = opts.cy ?? 306, w = opts.w ?? 640, h = opts.h ?? 332, peelAt = opts.peelAt ?? 0.9;
  c.stage.group({ x: cx, y: cy }, () => drawStackedCard(c, w + 24, h + 24, "深层剖面底座", { backColor: "#243b38", midColor: "#c8b38c", faceColor: "#1d3138", borderColor: "#d9b779", tape: true }));
  const fp = foldPanel(c.stage, c.t, {
    start: peelAt, end: peelAt + 1.3, from: 1, to: 0, x: cx, y: cy, w, h, color: "#efe2c6", inner: "#8c7250", seed: 811,
    contents: () => { const im = c.stage.images[opts.deepAsset]; if (im) c.stage.image(opts.deepAsset, { x: 0, y: -8, w: im.width * Math.min((w * 0.48) / im.width, (h * 0.72) / im.height), lift: 4 }); },
  });
  if (fp.openness > 0.28) c.stage.group({ x: cx - w * 0.5 * (1 - fp.openness), y: cy, opacity: clamp((fp.openness - 0.28) / 0.42, 0, 1) }, () => {
    const g = c.stage.g; g.save(); g.scale(fp.openness, 1); try { placePhysicalCutout(c, opts.surfaceAsset, 0, -10, 210, { maxH: 196, shadow: false }); } finally { g.restore(); }
  });
  if (opts.surfaceTag && c.t < peelAt + 0.6) drawAnchoredObjectTag(c, opts.surfaceTag, { x: cx, y: cy + 60 }, { x: cx, y: cy + h * 0.44 }, { badge: opts.badgeSurface, accent: "#aa453b", at: 0.18, maxWidth: 340 });
  if (opts.deepTag) drawAnchoredObjectTag(c, opts.deepTag, { x: cx + 44, y: cy + 46 }, { x: cx + 36, y: cy + h * 0.44 }, { badge: opts.badgeDeep, accent: opts.accent ?? "#1f6356", at: peelAt + 0.85, maxWidth: 360 });
  return { centerPt: { x: cx + 28, y: cy } };
}

export function drawMagnifyingLoupeInspection(c: ShotContext, opts: { cx?: number; cy?: number; primaryAsset: string; contextAsset?: string; clueTag?: string; contextTag?: string; badgeClue?: string; badgeContext?: string; accent?: string }) {
  const cx = opts.cx ?? 660, cy = opts.cy ?? 302, mainX = opts.contextAsset ? cx - 120 : cx - 24;
  c.stage.group({ x: cx, y: cy }, () => drawStackedCard(c, 700, 344, "显微勘验台板", { faceColor: "#f9f1df", borderColor: "#cbb998", tape: true }));
  const placed = placePhysicalCutout(c, opts.primaryAsset, mainX, cy - 8, 256, { maxH: 238, at: 0.05 });
  if (opts.contextAsset) placePhysicalCutout(c, opts.contextAsset, cx + 178, cy - 4, 198, { maxH: 190, at: 0.35, fromDx: 24 });
  const su = smooth01(c, 0.45, 1.35), lx = mix(mainX - 108, mainX + 24, su), ly = mix(cy + 62, cy - 16, su), r = 94, g = c.stage.g, im = c.stage.images[opts.primaryAsset];
  if (im && placed) c.stage.clip(() => { g.beginPath(); g.arc(lx, ly, r, 0, Math.PI * 2); }, { x: lx - r, y: ly - r, w: r * 2, h: r * 2 }, () => _untracked(c, () => {
    g.fillStyle = "#fffaf0"; g.fillRect(lx - r, ly - r, r * 2, r * 2);
    const zw = placed.w * 1.48, zh = placed.h * 1.48; g.drawImage(im, lx - (lx - placed.x) * 1.48 - zw * 0.5, ly - (ly - placed.y) * 1.48 - zh * 0.5, zw, zh);
    g.strokeStyle = "rgba(170,69,59,0.42)"; g.lineWidth = 1.4; g.beginPath(); g.moveTo(lx - 18, ly); g.lineTo(lx + 18, ly); g.moveTo(lx, ly - 18); g.lineTo(lx, ly + 18); g.stroke();
  }));
  _untracked(c, () => {
    g.save(); g.translate(lx, ly); g.shadowColor = "rgba(24,16,8,0.30)"; g.shadowBlur = 12; g.shadowOffsetY = 5;
    g.save(); g.rotate(0.74); _rr(g, r - 4, -10, 96, 20, 8, "#6e462a", "#f2dfc0", 1.6); g.restore();
    g.beginPath(); g.arc(0, 0, r, 0, Math.PI * 2); g.strokeStyle = "#d4a152"; g.lineWidth = 9; g.stroke(); g.strokeStyle = "#fff6e2"; g.lineWidth = 2; g.stroke();
    g.shadowColor = "transparent"; g.strokeStyle = "rgba(255,255,255,0.48)"; g.lineWidth = 4; g.lineCap = "round"; g.beginPath(); g.arc(0, 0, r - 13, -2.35, -1.35); g.stroke(); g.restore();
  });
  if (opts.clueTag) drawAnchoredObjectTag(c, opts.clueTag, { x: lx, y: ly + r * 0.72 }, { x: mainX - 10, y: cy + 168 }, { badge: opts.badgeClue, accent: opts.accent ?? "#c3934d", at: 0.95, maxWidth: 330, tape: true });
  if (opts.contextTag && opts.contextAsset) drawAnchoredObjectTag(c, opts.contextTag, { x: cx + 178, y: cy + 68 }, { x: cx + 190, y: cy + 168 }, { badge: opts.badgeContext, accent: "#2c5364", at: 1.25, maxWidth: 310 });
  return { loupePt: { x: lx, y: ly } };
}

export function drawUnrollingChronologyScroll(c: ShotContext, opts: { startX?: number; cy?: number; length?: number; stations: Array<{ assetId: string; tag?: string; badge?: string }>; accent?: string }) {
  const startX = opts.startX ?? 200, cy = opts.cy ?? 312, len = opts.length ?? 880, accent = opts.accent ?? "#1f6356";
  const up = unrollTape(c.stage, c.t, {
    start: 0.08, end: 1.35, x: startX, y: cy, length: len, h: 226, color: "#f5e8cc", seed: 913,
    ticks: (s, cl) => _untracked(c, () => {
      const g = s.g; g.save(); g.strokeStyle = "rgba(116,88,52,0.36)"; g.lineWidth = 2.6;
      g.beginPath(); g.moveTo(24, 0); g.lineTo(Math.max(26, cl - 22), 0);
      for (let tx = 60; tx < cl - 24; tx += 76) { g.moveTo(tx, -12); g.lineTo(tx, 12); }
      g.stroke(); g.restore();
    }),
  });
  const n = Math.max(1, opts.stations.length), pts: Point[] = [];
  opts.stations.forEach((st, idx) => {
    const frac = n === 1 ? 0.5 : 0.18 + (idx / (n - 1)) * 0.66, sx = startX + len * frac, sy = cy - 18;
    pts.push({ x: sx, y: sy });
    if (up.length >= len * frac - 15) {
      const arr = 0.35 + frac * 1.1; placePhysicalCutout(c, st.assetId, sx, sy, 178, { maxH: 162, at: arr });
      snapClip(c.stage, c.t, { closeAt: arr + 0.25, x: sx, y: cy - 112, angle: -0.06 + idx * 0.05, color: accent });
      if (st.tag) drawAnchoredObjectTag(c, st.tag, { x: sx, y: cy + 54 }, { x: sx, y: cy + 148 }, { badge: st.badge, accent, at: arr + 0.35, maxWidth: 282 });
    }
  });
  return { firstPt: pts[0] ?? { x: startX + 140, y: cy }, lastPt: pts[pts.length - 1] ?? { x: startX + len - 140, y: cy } };
}

export function drawSplitWorldTornCompare(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; leftAsset: string; rightAsset: string; leftTag?: string; rightTag?: string; badgeLeft?: string; badgeRight?: string; leftMode?: "warn" | "cross" | "neutral"; rightMode?: "check" | "warn" | "neutral" }) {
  const cx = opts.cx ?? 664, cy = opts.cy ?? 298, w = opts.w ?? 820, h = opts.h ?? 336;
  tearSheet(c.stage, c.t, {
    start: 0.2, end: 1.15, axis: "v", x: cx, y: cy, w, h, color: "#f4e6cb", seed: 1021,
    drawLeft: (s) => _untracked(c, () => _rr(s.g, -w * 0.46, -h * 0.44, w * 0.42, h * 0.88, 14, "rgba(170,69,59,0.10)")),
    drawRight: (s) => _untracked(c, () => _rr(s.g, w * 0.04, -h * 0.44, w * 0.42, h * 0.88, 14, "rgba(31,99,86,0.11)")),
  });
  const lp = { x: cx - w * 0.25 - 12, y: cy - 12 }, rp = { x: cx + w * 0.25 + 12, y: cy - 12 };
  placePhysicalCutout(c, opts.leftAsset, lp.x, lp.y, 204, { maxH: 196, at: 0.15 });
  placePhysicalCutout(c, opts.rightAsset, rp.x, rp.y, 204, { maxH: 196, at: 0.48, fromDx: 22 });
  if (c.t > 0.95) {
    if (opts.leftMode === "cross") drawCrossBadge(c, lp.x + 76, lp.y - 74, 17); else if (opts.leftMode === "warn") drawWarnBadge(c, lp.x + 76, lp.y - 74, 17);
    if (opts.rightMode === "check") drawPapercutCheckBadge(c, rp.x + 76, rp.y - 74, smooth01(c, 0.95, 0.55)); else if (opts.rightMode === "warn") drawWarnBadge(c, rp.x + 76, rp.y - 74, 17);
  }
  if (opts.leftTag) drawAnchoredObjectTag(c, opts.leftTag, { x: lp.x, y: lp.y + 72 }, { x: lp.x, y: cy + h * 0.44 }, { badge: opts.badgeLeft, accent: "#aa453b", at: 0.55, maxWidth: 320 });
  if (opts.rightTag) drawAnchoredObjectTag(c, opts.rightTag, { x: rp.x, y: rp.y + 72 }, { x: rp.x, y: cy + h * 0.44 }, { badge: opts.badgeRight, accent: "#1f6356", at: 0.95, maxWidth: 320 });
  return { leftPt: lp, rightPt: rp };
}

export function drawCausalDominoWorkbench(c: ShotContext, opts: { cx?: number; cy?: number; steps: Array<{ assetId: string; tag?: string; badge?: string; accent?: string }> }) {
  const cx = opts.cx ?? 664, cy = opts.cy ?? 292, steps = opts.steps.slice(0, 3), count = Math.max(2, steps.length), spanW = count === 2 ? 460 : 720, centers: Point[] = [];
  steps.forEach((st, idx) => {
    const sx = cx - spanW * 0.5 + (spanW * idx) / Math.max(1, count - 1), at = 0.12 + idx * 0.68; centers.push({ x: sx, y: cy });
    if (c.t >= at) {
      c.stage.group(landPose(c.t, at, { x: sx - 24, y: cy - 34, rotation: -0.05 }, { x: sx, y: cy, rotation: (idx - 1) * 0.018 }, { lift: 12, preset: SPRING.paper }),
        () => drawEaselStandee(c, 224, 246, `因果立牌-${idx + 1}`, { baseColor: st.accent ?? "#8e623d", cardColor: "#fcf5e4", borderColor: "#d4c3a3", seed: 310 + idx * 23 }));
      placePhysicalCutout(c, st.assetId, sx, cy - 10, 168, { maxH: 162, at: at + 0.08, shadow: false });
      if (st.tag) drawAnchoredObjectTag(c, st.tag, { x: sx, y: cy + 94 }, { x: sx, y: cy + 168 }, { badge: st.badge, accent: st.accent ?? "#1f6356", at: at + 0.28, maxWidth: 268 });
    }
    if (idx > 0 && smooth01(c, 0.45 + (idx - 1) * 0.68, 0.55) > 0.02) drawPapercutPointerLine(c, [[centers[idx - 1].x + 116, cy], [sx - 116, cy]], st.accent ?? "#c3934d", smooth01(c, 0.45 + (idx - 1) * 0.68, 0.55), 5);
  });
  return { firstPt: centers[0] ?? { x: cx - 220, y: cy }, lastPt: centers[centers.length - 1] ?? { x: cx + 220, y: cy } };
}

export function drawDetectiveEvidenceBoard(c: ShotContext, opts: { cx?: number; cy?: number; centralAsset: string; clueAssets: string[]; centralTag?: string; clueTag?: string; badgeCentral?: string; badgeClue?: string; accent?: string }) {
  const cx = opts.cx ?? 684, cy = opts.cy ?? 298, accent = opts.accent ?? "#aa453b";
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(cx, cy); g.shadowColor = "rgba(24,16,8,0.30)"; g.shadowBlur = 14; g.shadowOffsetY = 6;
    _rr(g, -400, -172, 800, 344, 16, "#7a5436"); g.shadowColor = "transparent"; _rr(g, -382, -154, 764, 308, 10, "#d9c5a0");
    fillPaperGrain(g, -376, -148, 752, 296, 1117, 260, 0.08); g.restore();
  });
  const offs: [number, number, number][] = [[-242, -32, -0.05], [244, -28, 0.045]];
  opts.clueAssets.slice(0, 2).forEach((aid, idx) => {
    const [dx, dy, rot] = offs[idx], px = cx + dx, py = cy + dy, at = 0.2 + idx * 0.45;
    if (c.t >= at) {
      c.stage.group({ x: px, y: py, rotation: rot }, () => c.stage.paper({ x: 0, y: 0, w: 196, h: 196, color: "#fdf6e7", lift: 4, seed: 1200 + idx, name: `evidence-card-${idx}` }));
      placePhysicalCutout(c, aid, px, py, 152, { maxH: 146, at: at + 0.06, rotation: rot, shadow: false });
      snapClip(c.stage, c.t, { closeAt: at + 0.25, x: px, y: py - 94, color: "#8c4a32" });
      drawPapercutPointerLine(c, [[px, py - 84], [cx, cy - 98]], accent, smooth01(c, 0.9 + idx * 0.35, 0.55), 3.5);
    }
  });
  c.stage.group({ x: cx, y: cy + 6 }, () => {
    c.stage.paper({ x: 0, y: 0, w: 232, h: 232, color: "#fff8eb", lift: 6, seed: 1299, name: "central-evidence" });
    drawWashiTape(c, -72, -112, 56, 16, -0.2, 31, accent); drawWashiTape(c, 72, -112, 56, 16, 0.2, 47, "#1f6356");
  });
  placePhysicalCutout(c, opts.centralAsset, cx, cy + 8, 188, { maxH: 180, at: 0.65, shadow: false });
  if (opts.centralTag) drawAnchoredObjectTag(c, opts.centralTag, { x: cx, y: cy + 106 }, { x: cx - 140, y: cy + 178 }, { badge: opts.badgeCentral, accent, at: 1.05, maxWidth: 330 });
  if (opts.clueTag) drawAnchoredObjectTag(c, opts.clueTag, { x: cx + 230, y: cy + 68 }, { x: cx + 200, y: cy + 178 }, { badge: opts.badgeClue, accent: "#1f6356", at: 1.35, maxWidth: 310 });
  return { centerPt: { x: cx, y: cy } };
}

export function drawKineticDialAndRevealStage(c: ShotContext, opts: { cx?: number; cy?: number; assetA: string; assetB: string; revealAt?: number; tagA?: string; tagB?: string; badgeA?: string; badgeB?: string; accent?: string; dark?: boolean }) {
  const cx = opts.cx ?? 668, cy = opts.cy ?? 308, revealAt = opts.revealAt ?? 0.75, accent = opts.accent ?? "#c3934d", spin = smooth01(c, 0.1, 2.4);
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(cx, cy);
    g.beginPath(); g.arc(0, 0, 146, 0, Math.PI * 2); g.fillStyle = opts.dark ? "rgba(255,244,218,0.07)" : "rgba(31,99,86,0.07)"; g.fill();
    g.strokeStyle = opts.dark ? "rgba(235,194,112,0.42)" : "rgba(162,122,62,0.46)"; g.lineWidth = 2.4; g.stroke();
    g.rotate(spin * Math.PI * 0.42 - 0.2);
    for (let i = 0; i < 24; i++) { const a = (i / 24) * Math.PI * 2, r0 = i % 3 === 0 ? 126 : 134; g.beginPath(); g.moveTo(Math.cos(a) * r0, Math.sin(a) * r0); g.lineTo(Math.cos(a) * 142, Math.sin(a) * 142); g.stroke(); }
    g.strokeStyle = accent; g.lineWidth = 3.6; g.beginPath(); g.moveTo(0, 0); g.lineTo(130, 0); g.stroke();
    g.fillStyle = accent; g.beginPath(); g.arc(130, 0, 6.2, 0, Math.PI * 2); g.fill(); g.restore();
  });
  drawAdaptiveRevealOrCompare(c, opts.assetA, opts.assetB, cx, cy, 232, revealAt, { sec: 1.3, maxAspectDiff: 0.28 });
  if (opts.tagA) drawAnchoredObjectTag(c, opts.tagA, { x: cx - 72, y: cy + 80 }, { x: cx - 180, y: 492 }, { badge: opts.badgeA, accent: "#2c5364", at: 0.35, maxWidth: 304 });
  if (opts.tagB) drawAnchoredObjectTag(c, opts.tagB, { x: cx + 72, y: cy + 80 }, { x: cx + 180, y: 492 }, { badge: opts.badgeB, accent, at: revealAt + 0.85, maxWidth: 304, tape: true });
  return { centerPt: { x: cx, y: cy } };
}

export function drawComicFxBadge(c: ShotContext, opts: { kind: ComicFxKind; x: number; y: number; at?: number; scale?: number; accent?: string; stampText?: string }): void {
  const at = opts.at ?? 0.35; if (c.t < at) return;
  const dt = c.t - at, sc = (opts.scale ?? 1) * (0.35 + 0.65 * springEase(clamp(dt / 0.28, 0, 1), SPRING.card));
  const accent = opts.accent ?? (opts.kind === "exclamation" || opts.kind === "shock_bolts" || opts.kind === "stamp_seal" ? "#c43f31" : opts.kind === "sweat_drop" ? "#4a8cb5" : "#c8933e");
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(opts.x, opts.y); g.scale(sc, sc); g.shadowColor = "rgba(22,12,8,0.28)"; g.shadowBlur = 5; g.shadowOffsetY = 2;
    if (opts.kind === "exclamation") {
      g.rotate(0.12); _rr(g, -11, -24, 22, 46, 7, "#f7ebd1", accent, 2); _rr(g, -3.5, -16, 7, 20, 3.5, accent);
      g.beginPath(); g.arc(0, 13, 3.6, 0, Math.PI * 2); g.fill();
    } else if (opts.kind === "question") {
      g.fillStyle = "#faf1de"; g.strokeStyle = accent; g.lineWidth = 2.4; g.beginPath(); g.arc(0, 0, 20, 0, Math.PI * 2); g.fill(); g.stroke();
      if (!c.clean) c.stage.text("?", 0, 2, 24, accent, { weight: 800 });
    } else if (opts.kind === "shock_bolts") {
      for (let i = 0; i < 3; i++) { g.save(); g.rotate(-1.05 + i * 0.56); g.fillStyle = "#ffe8a3"; g.strokeStyle = accent; g.lineWidth = 1.6; g.beginPath(); g.moveTo(0, -6); g.lineTo(-4.5, -22); g.lineTo(0, -18); g.lineTo(4.5, -26); g.closePath(); g.fill(); g.stroke(); g.restore(); }
    } else if (opts.kind === "sweat_drop") {
      g.translate(0, Math.sin(dt * 4.5) * 2); g.rotate(0.22);
      for (const [col, y0, cx0, y1] of [["#f7f3ea", -20, 11, 16], [accent, -14, 7.5, 12]] as const) { g.fillStyle = col; g.beginPath(); g.moveTo(0, y0); g.quadraticCurveTo(cx0, 4, 0, y1); g.quadraticCurveTo(-cx0, 4, 0, y0); g.closePath(); g.fill(); }
    } else if (opts.kind === "steam_puff") {
      const dr = Math.sin(dt * 5.2) * 3; g.fillStyle = "#f7efe0"; g.strokeStyle = "#b85543"; g.lineWidth = 2.4; g.beginPath(); g.arc(-10, dr, 12, 0, Math.PI * 2); g.arc(6, -6 - dr * 0.5, 14, 0, Math.PI * 2); g.arc(16, 4, 10, 0, Math.PI * 2); g.fill(); g.stroke();
    } else if (opts.kind === "sparkle_eureka") {
      const ps = 1 + Math.sin(dt * 6) * 0.08; g.scale(ps, ps); g.fillStyle = "#f5d375"; g.strokeStyle = "#9c6d1b"; g.lineWidth = 2; g.beginPath();
      for (let i = 0; i < 8; i++) { const a = (i / 8) * Math.PI * 2, r = i % 2 === 0 ? 24 : 9; if (i === 0) g.moveTo(Math.cos(a) * r, Math.sin(a) * r); else g.lineTo(Math.cos(a) * r, Math.sin(a) * r); }
      g.closePath(); g.fill(); g.stroke();
    } else {
      const lbl = (opts.stampText ?? "反转").trim().slice(0, 6), sw = Math.max(82, lbl.length * 24 + 28); g.rotate(-0.14);
      _rr(g, -sw * 0.5, -26, sw, 52, 6, "rgba(196,63,49,0.94)", "#fff1dc", 2.6); _rr(g, -sw * 0.5 + 5, -21, sw - 10, 42, 4, undefined, "rgba(255,241,220,0.7)", 1.4);
      if (!c.clean && lbl) c.stage.text(lbl, 0, 2, 24, "#fff7e8", { weight: 820 });
    }
    g.restore();
  });
}

function splitScrollTitleLines(title: string): string[] {
  const clean = title.trim();
  if (clean.includes("\n")) return clean.split(/\n+/).map((s) => s.trim()).filter(Boolean).slice(0, 2);
  if (clean.length <= 11) return [clean];
  const mid = Math.floor(clean.length / 2);
  for (let d = 0; d <= 4; d++) for (const pos of [mid - d, mid + d]) if (pos > 3 && pos < clean.length - 3 && /[：:·，,、？?！!\s]/.test(clean[pos])) {
    const a = clean.slice(0, pos).trim(), b = clean.slice(pos + 1).trim(); if (a && b) return [a, b];
  }
  return [clean.slice(0, mid), clean.slice(mid)];
}

export function drawNarrativePointCard(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; stampText?: string; headline: string; subnote?: string; accent?: string; at?: number }) {
  const cx = opts.cx ?? 816, cy = opts.cy ?? 296, w = opts.w ?? 468, h = opts.h ?? 256, accent = opts.accent ?? "#9b2f24";
  const ease = springEase(clamp((c.t - (opts.at ?? 0.14)) / 0.36, 0, 1), SPRING.card);
  _untracked(c, () => {
    const g = c.stage.g; g.save(); g.translate(cx, cy + (1 - ease) * 20); g.scale(0.94 + 0.06 * ease, 0.94 + 0.06 * ease);
    g.shadowColor = "rgba(18,10,6,0.32)"; g.shadowBlur = 16; g.shadowOffsetY = 7;
    _rr(g, -w * 0.5 + 8, -h * 0.5 + 8, w, h, 14, "#d9c293"); _rr(g, -w * 0.5, -h * 0.5, w, h, 14, "#f7eed7", accent, 3);
    _rr(g, -w * 0.5 + 14, -h * 0.5 + 14, w - 28, 36, 8, accent);
    g.strokeStyle = "rgba(122,74,38,0.35)"; g.lineWidth = 1.4; g.beginPath(); g.moveTo(-w * 0.5 + 36, h * 0.5 - 52); g.lineTo(w * 0.5 - 36, h * 0.5 - 52); g.stroke();
    if (!c.clean) {
      const topLbl = (opts.subnote ?? "本回看点").trim().slice(0, 28);
      c.stage.text(topLbl, 0, -h * 0.5 + 33, fitCanvasFontSize(g, topLbl, 18, w - 64, { minSize: 12, weight: 760 }).size, "#fff4dd", { weight: 760 });
      const lines = splitScrollTitleLines(opts.headline.slice(0, 24)), two = lines.length > 1;
      const f0 = fitCanvasFontSize(g, lines[0], two ? 30 : 34, w - (two ? 64 : 68), { minSize: two ? 22 : 24, weight: 820 });
      const sz = two ? Math.min(f0.size, fitCanvasFontSize(g, lines[1], 30, w - 64, { minSize: 22, weight: 820 }).size) : f0.size;
      if (!two) c.stage.text(lines[0], 0, 10, sz, "#2a1f16", { weight: 820 });
      else { c.stage.text(lines[0], 0, opts.stampText ? 2 : -10, sz, "#2a1f16", { weight: 820 }); c.stage.text(lines[1], 0, opts.stampText ? 42 : 32, sz, "#2a1f16", { weight: 820 }); }
      if (opts.stampText) {
        const lbl = opts.stampText.trim().slice(0, 6), sf = two ? 17 : 19, sh = two ? 32 : 36, sw = Math.max(two ? 68 : 76, lbl.length * (two ? 19 : 22) + (two ? 20 : 24));
        const sy = -h * 0.5 + (two ? 70 : 78), sx = -w * 0.5 + sw * 0.5 + 22, rot = two ? -0.08 : -0.12;
        g.save(); g.translate(sx, sy); g.rotate(rot); _rr(g, -sw * 0.5, -sh * 0.5, sw, sh, 6, "rgba(196,63,49,0.94)", "#fff1dc", 2.2); c.stage.text(lbl, 0, 1, sf, "#fff7e8", { weight: 820 }); g.restore();
        registerOverlayBox(c, makeOverlayBox(cx + sx, cy + sy, sw * Math.abs(Math.cos(rot)) + sh * Math.abs(Math.sin(rot)), sw * Math.abs(Math.sin(rot)) + sh * Math.abs(Math.cos(rot))), "stamp", { id: "point_card:stamp", text: lbl });
        registerOverlayBox(c, makeOverlayBox(cx, cy + (two ? 20 : 10), two ? Math.max(f0.width, fitCanvasFontSize(g, lines[1], 30, w - 64, { minSize: 22, weight: 820 }).width) : f0.width, two ? sz * 2 + 16 : sz + 6), "headline", { id: "point_card:headline", text: lines.join(" ") });
      }
      c.stage.text("剧场笔记 · 核心悬念", 0, h * 0.5 - 28, 17, "#6b4d34", { weight: 650 });
    }
    g.restore();
  });
  return { centerPt: { x: cx, y: cy } };
}

export function drawChapterScrollInterlude(c: ShotContext, opts: { chapterLabel: string; title: string; subtitle?: string; sealText?: string; gavelAt?: number; accent?: string; dark?: boolean }) {
  const puppets = getOverlayBoxes(c, ["puppet"]);
  let cx = 640, w = 780;
  const cy = 296, h = 290, accent = opts.accent ?? "#9b2f24", gavelAt = opts.gavelAt ?? 0.32;
  const leftHost = puppets.filter((p) => (p.x1 + p.x2) * 0.5 < 640 && p.x2 > 240).sort((a, b) => b.x2 - a.x2)[0];
  const rightHost = puppets.filter((p) => (p.x1 + p.x2) * 0.5 >= 640 && p.x1 < 1040).sort((a, b) => a.x1 - b.x1)[0];
  if (leftHost && !rightHost) { const ml = Math.max(250, leftHost.x2 + 28); w = clamp(1208 - ml, 520, 740); cx = (ml + 1208) * 0.5; }
  else if (rightHost && !leftHost) { const mr = Math.min(1030, rightHost.x1 - 28); w = clamp(mr - 72, 520, 740); cx = (72 + mr) * 0.5; }
  else if (leftHost && rightHost) { const ml = Math.max(250, leftHost.x2 + 24), mr = Math.min(1030, rightHost.x1 - 24); w = clamp(mr - ml, 480, 740); cx = (ml + mr) * 0.5; }
  const unfoldU = smooth01(c, 0.04, 0.65), sealU = springEase(clamp((c.t - gavelAt) / 0.3, 0, 1), SPRING.card);
  const titleLines = splitScrollTitleLines(opts.title), divY = titleLines.length > 1 ? cy + 52 : cy + 36;
  const sealPt: Point = { x: cx + w * 0.5 - 66, y: Math.max(divY + 34, cy + h * 0.25) };
  _untracked(c, () => {
    const g = c.stage.g, curW = Math.max(120, w * (0.28 + 0.72 * unfoldU));
    g.save(); g.shadowColor = "rgba(18,10,6,0.34)"; g.shadowBlur = 16; g.shadowOffsetY = 8;
    _rr(g, cx - curW * 0.5, cy - h * 0.5, curW, h, 8, "#f4e8cd", "#8a5a32", 3);
    _rr(g, cx - curW * 0.5 + 16, cy - h * 0.5 + 16, Math.max(40, curW - 32), h - 32, 4, undefined, "rgba(122,74,38,0.55)", 1.6);
    for (const sx of [cx - curW * 0.5 - 12, cx + curW * 0.5 - 12]) _rr(g, sx, cy - h * 0.5 - 14, 24, h + 28, 10, "#5c341d", "#d9b066", 1.8);
    g.restore();
    if (!c.clean && unfoldU > 0.45) {
      g.save(); g.globalAlpha *= clamp((unfoldU - 0.45) / 0.4, 0, 1);
      const chapW = Math.max(176, opts.chapterLabel.length * 24 + 54);
      _rr(g, cx - chapW * 0.5, cy - 114, chapW, 44, 22, accent);
      c.stage.text(opts.chapterLabel.slice(0, 16), cx, cy - 91, 22, "#fff4dd", { weight: 820 });
      if (titleLines.length === 1) c.stage.text(titleLines[0], cx, cy - 14, fitCanvasFontSize(g, titleLines[0], 44, w - 130, { minSize: 32, weight: 820 }).size, "#2a1f16", { weight: 820 });
      else {
        const sz = Math.min(fitCanvasFontSize(g, titleLines[0], 40, w - 130, { minSize: 30, weight: 820 }).size, fitCanvasFontSize(g, titleLines[1], 40, w - 130, { minSize: 30, weight: 820 }).size);
        c.stage.text(titleLines[0], cx, cy - 36, sz, "#2a1f16", { weight: 820 }); c.stage.text(titleLines[1], cx, cy + 12, sz, "#2a1f16", { weight: 820 });
      }
      g.strokeStyle = "rgba(138,90,50,0.58)"; g.lineWidth = 1.8; g.beginPath(); g.moveTo(cx - 210, divY); g.lineTo(cx - 18, divY); g.moveTo(cx + 18, divY); g.lineTo(cx + 210, divY); g.stroke();
      g.fillStyle = accent; g.beginPath(); g.moveTo(cx, divY - 6); g.lineTo(cx + 8, divY); g.lineTo(cx, divY + 6); g.lineTo(cx - 8, divY); g.closePath(); g.fill();
      if (opts.subtitle) {
        const subClear = Math.min(Math.max(220, w - 210), Math.max(160, (sealPt.x - 52 - (cx - w * 0.5 + 32)) * 2));
        const sf = fitCanvasFontSize(g, opts.subtitle, 22, Math.max(160, Math.min(w - 180, subClear)), { minSize: 15, weight: 650 });
        c.stage.text(opts.subtitle, cx - (sf.width > subClear - 12 ? 30 : 0), divY + 34, sf.size, "#5e4633", { weight: 650 });
      }
      g.restore();
    }
    registerOverlayBox(c, makeOverlayBox(cx, cy, w + 24, h + 28), "headline", { id: "chapter_scroll:body", text: opts.title });
    if (c.t >= gavelAt) {
      const gDt = c.t - gavelAt;
      if (gDt <= 0.72) { const ru = clamp(gDt / 0.72, 0, 1); g.strokeStyle = `rgba(196,63,49,${(1 - ru) * 0.58})`; g.lineWidth = 3 * (1 - ru * 0.5); g.beginPath(); g.arc(sealPt.x, sealPt.y, 26 + ru * 64, 0, Math.PI * 2); g.stroke(); }
      g.save(); g.translate(sealPt.x, sealPt.y); g.scale(0.6 + 0.4 * sealU, 0.6 + 0.4 * sealU); g.rotate(-0.08);
      _rr(g, -37, -37, 74, 74, 6, "#a83226", "#f9ebd0", 2.6);
      if (!c.clean) c.stage.text((opts.sealText ?? "开讲").slice(0, 4), 0, 2, 24, "#fff5df", { weight: 820 });
      g.restore();
    }
  });
  return { centerPt: { x: cx, y: cy }, sealPt };
}

function drawImageCoverRect(g: CanvasRenderingContext2D, im: HTMLImageElement, rx: number, ry: number, rw: number, rh: number, scale = 1, panX = 0, panY = 0) {
  const iw = im.naturalWidth || rw, ih = im.naturalHeight || rh, sc = Math.max(rw / iw, rh / ih) * scale;
  g.drawImage(im, rx + (rw - iw * sc) * 0.5 + panX, ry + (rh - ih * sc) * 0.5 + panY, iw * sc, ih * sc);
}

const WALL_COLORS: Record<StoryBackdropTheme, [string, string]> = {
  vienna_snow_street: ["#1d3247", "#365675"], hospital_twin_doors: ["#293d45", "#4c666e"], anatomy_crossroad: ["#243342", "#3a566b"],
  laboratory_bench: ["#2c3a32", "#476054"], victorian_salon: ["#3c2226", "#64343a"], teahouse_parlor: ["#4a3222", "#755033"],
  evolution_blueprint: ["#153048", "#224e73"], harbor_bazaar: ["#18364d", "#2c6178"], stock_exchange_hall: ["#1b362d", "#335c4b"],
  european_palace_court: ["#3b1d26", "#6b3140"], office_cubicle_floor: ["#2a3945", "#486073"], railway_terminal_platform: ["#1f2e3a", "#3c5468"],
  artisan_workshop_guild: ["#38261b", "#64442e"], generic_theatre: ["#282329", "#473b40"],
};

function drawStoryBackdropScenery(g: CanvasRenderingContext2D, theme: StoryBackdropTheme, x: number, y: number, w: number, h: number, t: number): void {
  const floorY = y + h - 42, [cTop, cBot] = WALL_COLORS[theme];
  g.save(); roundRectPath(g, x, y, w, h, 14); g.clip();
  const grad = g.createLinearGradient(0, y, 0, floorY); grad.addColorStop(0, cTop); grad.addColorStop(1, cBot); g.fillStyle = grad; g.fillRect(x, y, w, h);
  if (theme === "vienna_snow_street") {
    const sw = Math.min(188, w * 0.2); g.fillStyle = "#142231"; g.fillRect(x, floorY - Math.min(125, h * 0.42), sw, Math.min(125, h * 0.42)); g.fillRect(x + w - sw, floorY - Math.min(138, h * 0.46), sw, Math.min(138, h * 0.46));
    if (w > 460) {
      g.fillStyle = "#d9c9a8"; g.fillRect(x + 42, floorY - 88, 24, 34); g.fillRect(x + 88, floorY - 88, 24, 34); g.fillRect(x + w - 120, floorY - 94, 26, 38);
      const ax = x + w * 0.5, archR = Math.min(260, w * 0.34) * 0.48, archCy = floorY - Math.min(148, h * 0.48) + archR * 0.72;
      g.fillStyle = "#1c2d3f"; g.beginPath(); g.arc(ax, archCy, archR, Math.PI, 0); g.lineTo(ax + archR, floorY); g.lineTo(ax - archR, floorY); g.closePath(); g.fill();
      g.strokeStyle = "#9aa9b8"; g.lineWidth = 6; g.stroke(); g.strokeStyle = "#0e1722"; g.lineWidth = 2.6;
      for (let bx = ax - archR + 14; bx <= ax + archR - 14; bx += 22) { g.beginPath(); g.moveTo(bx, floorY); g.lineTo(bx, archCy - Math.sqrt(Math.max(0, archR * archR - (bx - ax) ** 2)) + 2); g.stroke(); }
      g.fillStyle = "#0e1722"; g.fillRect(ax - archR + 2, archCy + 14, archR * 2 - 4, 5);
    }
    const lx = w < 460 ? x + w * 0.18 : x + w * 0.5, ly = y + Math.min(92, h * 0.28);
    const hl = g.createRadialGradient(lx, ly, 4, lx, ly, 78); hl.addColorStop(0, "rgba(255,242,186,0.72)"); hl.addColorStop(0.35, "rgba(255,214,128,0.28)"); hl.addColorStop(1, "rgba(255,214,128,0)");
    g.fillStyle = hl; g.beginPath(); g.arc(lx, ly, 78, 0, Math.PI * 2); g.fill();
    g.fillStyle = "#161d24"; g.fillRect(lx - 3, ly + 12, 6, floorY - ly - 12);
    g.fillStyle = "#fff8dc"; g.strokeStyle = "#2b2520"; g.lineWidth = 2.2; g.beginPath(); g.moveTo(lx - 11, ly + 12); g.lineTo(lx - 14, ly - 8); g.lineTo(lx + 14, ly - 8); g.lineTo(lx + 11, ly + 12); g.closePath(); g.fill(); g.stroke();
    g.fillStyle = "#1c2229"; g.beginPath(); g.moveTo(lx - 18, ly - 7); g.lineTo(lx, ly - 22); g.lineTo(lx + 18, ly - 7); g.closePath(); g.fill();
    g.fillStyle = "rgba(255,250,240,0.54)"; for (let i = 0; i < 14; i++) { g.beginPath(); g.arc(x + ((i * 113 + t * (14 + (i % 4) * 5)) % w), y + ((i * 67 + t * (22 + (i % 3) * 7)) % (h - 28)), 1.6 + (i % 3) * 0.7, 0, Math.PI * 2); g.fill(); }
  } else if (theme === "hospital_twin_doors") {
    for (const [dx, tint] of [[x + w * 0.28, "#8c3b32"], [x + w * 0.72, "#2f6b5f"]] as const) {
      g.fillStyle = tint; g.strokeStyle = "#f2e5cb"; g.lineWidth = 4; g.beginPath(); g.arc(dx, floorY - 120, 74, Math.PI, 0); g.lineTo(dx + 74, floorY); g.lineTo(dx - 74, floorY); g.closePath(); g.fill(); g.stroke();
    }
  } else if (theme === "anatomy_crossroad" || theme === "evolution_blueprint") {
    g.strokeStyle = "rgba(235,224,196,0.14)"; g.lineWidth = 1.2;
    for (let gx = x; gx < x + w; gx += 44) { g.beginPath(); g.moveTo(gx, y); g.lineTo(gx, floorY); g.stroke(); }
    for (let gy = y; gy < floorY; gy += 44) { g.beginPath(); g.moveTo(x, gy); g.lineTo(x + w, gy); g.stroke(); }
    if (theme === "anatomy_crossroad") {
      g.lineWidth = 34; g.strokeStyle = "rgba(224,152,78,0.45)"; g.beginPath(); g.moveTo(x + 90, y + 65); g.lineTo(x + w - 90, floorY - 55); g.stroke();
      g.strokeStyle = "rgba(104,186,206,0.45)"; g.beginPath(); g.moveTo(x + w - 90, y + 65); g.lineTo(x + 90, floorY - 55); g.stroke();
    }
  } else if (theme === "teahouse_parlor") {
    g.strokeStyle = "rgba(236,198,130,0.25)"; g.lineWidth = 2; g.strokeRect(x + 60, y + 40, w - 120, 145);
    for (const lx of [x + 120, x + w - 120]) {
      g.save(); g.translate(lx, y); g.rotate(Math.sin(t * 1.9) * 0.06);
      g.strokeStyle = "#d9b066"; g.lineWidth = 2; g.beginPath(); g.moveTo(0, 0); g.lineTo(0, 42); g.stroke();
      g.fillStyle = "#c44536"; g.beginPath(); g.ellipse(0, 62, 22, 26, 0, 0, Math.PI * 2); g.fill();
      g.fillStyle = "#e6b86a"; g.fillRect(-10, 36, 20, 6); g.fillRect(-10, 86, 20, 6); g.restore();
    }
  } else if (theme === "laboratory_bench") {
    g.fillStyle = "#1f2b25"; g.fillRect(x + 40, floorY - 120, w - 80, 10);
    for (let i = 0; i < 4; i++) _rr(g, x + 90 + i * 165, floorY - 165, 32, 45, 8, "rgba(182,224,212,0.34)");
  } else if (theme === "harbor_bazaar") {
    const seaY = floorY - Math.min(72, h * 0.24); g.fillStyle = "#143044"; g.fillRect(x, seaY, w, floorY - seaY);
    g.strokeStyle = "rgba(244,220,165,0.22)"; g.lineWidth = 2;
    for (let i = 0; i < 7; i++) { const rx = x + ((i * 140 + Math.sin(t * 1.4 + i) * 16) % w); g.beginPath(); g.moveTo(rx, seaY + 12 + (i % 3) * 15); g.lineTo(rx + 46, seaY + 12 + (i % 3) * 15); g.stroke(); }
    for (const mx of [x + w * 0.22, x + w * 0.74]) { g.fillStyle = "#18242e"; g.fillRect(mx - 2, seaY - 115, 4, 118); g.fillStyle = "rgba(245,232,200,0.26)"; g.beginPath(); g.moveTo(mx + 2, seaY - 108); g.lineTo(mx + 44, seaY - 36); g.lineTo(mx + 2, seaY - 22); g.closePath(); g.fill(); }
    const segW = Math.max(28, w / 16), awH = Math.min(34, h * 0.14);
    for (let i = 0; i < 16; i++) { g.fillStyle = i % 2 === 0 ? "rgba(186,78,56,0.72)" : "rgba(245,229,194,0.68)"; g.fillRect(x + i * segW, y, segW + 1, awH); }
  } else if (theme === "stock_exchange_hall") {
    const bx0 = x + w * 0.18, bw0 = w * 0.64, bh0 = Math.min(156, h * 0.5);
    _rr(g, bx0, y + 32, bw0, bh0, 8, "rgba(22,42,34,0.72)", "#d9b066", 3);
    g.strokeStyle = "rgba(235,214,165,0.18)"; g.lineWidth = 1.4;
    for (let r = 1; r <= 4; r++) { g.beginPath(); g.moveTo(bx0 + 18, y + 32 + (bh0 / 5) * r); g.lineTo(bx0 + bw0 - 18, y + 32 + (bh0 / 5) * r); g.stroke(); }
    const cols = Math.max(4, Math.floor(bw0 / 90));
    for (let i = 0; i < cols; i++) { const barH = 18 + (0.5 + 0.5 * Math.sin(t * 1.8 + i * 1.1)) * 44; g.fillStyle = i % 2 === 0 ? "rgba(214,96,74,0.58)" : "rgba(116,196,152,0.58)"; g.fillRect(bx0 + 36 + i * ((bw0 - 72) / cols), y + 32 + bh0 - 18 - barH, 16, barH); }
    g.fillStyle = "#243d32"; g.fillRect(x + 28, y, 36, floorY - y); g.fillRect(x + w - 64, y, 36, floorY - y);
  } else if (theme === "european_palace_court") {
    g.strokeStyle = "rgba(224,188,120,0.34)"; g.lineWidth = 2.4;
    for (const mx of [x + w * 0.24, x + w * 0.5, x + w * 0.76]) { const mw = Math.min(92, w * 0.14), mh = Math.min(165, h * 0.54); g.fillStyle = "rgba(242,224,184,0.12)"; g.beginPath(); g.arc(mx, floorY - mh + mw * 0.5, mw * 0.5, Math.PI, 0); g.lineTo(mx + mw * 0.5, floorY - 22); g.lineTo(mx - mw * 0.5, floorY - 22); g.closePath(); g.fill(); g.stroke(); }
    g.save(); g.translate(x + w * 0.5, y); g.rotate(Math.sin(t * 1.4) * 0.04);
    g.strokeStyle = "#e2bc6b"; g.lineWidth = 2.2; g.beginPath(); g.moveTo(0, 0); g.lineTo(0, 38); g.stroke(); g.beginPath(); g.moveTo(-48, 44); g.quadraticCurveTo(0, 62, 48, 44); g.stroke();
    g.fillStyle = "rgba(255,240,186,0.85)"; for (const lx of [-42, -16, 16, 42]) { g.beginPath(); g.arc(lx, 42, 5, 0, Math.PI * 2); g.fill(); } g.restore();
  } else if (theme === "office_cubicle_floor") {
    const winH = Math.min(130, h * 0.42); g.fillStyle = "rgba(182,212,230,0.14)"; g.fillRect(x + 48, y + 26, w - 96, winH);
    g.strokeStyle = "rgba(232,240,246,0.18)"; g.lineWidth = 1.6; for (let by = y + 36; by < y + 26 + winH; by += 16) { g.beginPath(); g.moveTo(x + 48, by); g.lineTo(x + w - 48, by); g.stroke(); }
    for (const fx of [x + w * 0.28, x + w * 0.72]) _rr(g, fx - 64, y + 10, 128, 7, 3, "rgba(236,246,255,0.48)");
    const cw = Math.min(190, w * 0.24); g.fillStyle = "#364957"; g.fillRect(x + 28, floorY - 82, cw, 82); g.fillRect(x + w - cw - 28, floorY - 82, cw, 82);
    g.fillStyle = "#6c8496"; g.fillRect(x + 28, floorY - 82, cw, 5); g.fillRect(x + w - cw - 28, floorY - 82, cw, 5);
  } else if (theme === "railway_terminal_platform") {
    g.strokeStyle = "rgba(182,200,214,0.28)"; g.lineWidth = 5; g.beginPath(); g.arc(x + w * 0.5, floorY - 40, Math.min(w * 0.46, h * 0.85), Math.PI, 0); g.stroke();
    g.lineWidth = 2; g.beginPath(); g.arc(x + w * 0.5, floorY - 40, Math.min(w * 0.34, h * 0.65), Math.PI, 0); g.stroke();
    const clX = x + w * 0.5, clY = y + Math.min(72, h * 0.26); g.fillStyle = "#f4ebd5"; g.strokeStyle = "#d9b066"; g.lineWidth = 4; g.beginPath(); g.arc(clX, clY, 26, 0, Math.PI * 2); g.fill(); g.stroke();
    g.strokeStyle = "#2b2420"; g.lineWidth = 2.4; g.beginPath(); g.moveTo(clX, clY); g.lineTo(clX, clY - 16); g.moveTo(clX, clY); g.lineTo(clX + Math.cos(t * 0.35) * 14, clY + Math.sin(t * 0.35) * 14); g.stroke();
    g.fillStyle = "rgba(235,240,245,0.14)"; for (let i = 0; i < 6; i++) { g.beginPath(); g.arc(x + ((i * 155 + t * 18) % w), floorY - 22 - ((t * 14 + i * 23) % 72), 22 + (i % 3) * 10, 0, Math.PI * 2); g.fill(); }
  } else if (theme === "artisan_workshop_guild") {
    const gx = x + w * 0.5, gy = floorY - 62, kg = g.createRadialGradient(gx, gy, 12, gx, gy, 145);
    kg.addColorStop(0, "rgba(244,152,68,0.48)"); kg.addColorStop(0.55, "rgba(196,86,42,0.18)"); kg.addColorStop(1, "rgba(196,86,42,0)");
    g.fillStyle = kg; g.beginPath(); g.arc(gx, gy, 145, 0, Math.PI * 2); g.fill();
    g.fillStyle = "#2b1c14"; g.strokeStyle = "#b88a54"; g.lineWidth = 3; g.beginPath(); g.arc(gx, floorY - 52, 56, Math.PI, 0); g.lineTo(gx + 56, floorY); g.lineTo(gx - 56, floorY); g.closePath(); g.fill(); g.stroke();
    g.fillStyle = "#3c271c"; g.fillRect(x + 42, floorY - 122, Math.min(180, w * 0.24), 8); g.fillRect(x + w - Math.min(222, w * 0.24 + 42), floorY - 122, Math.min(180, w * 0.24), 8);
    for (let i = 0; i < 3; i++) _rr(g, x + 64 + i * 44, floorY - 154, 20, 32, 6, "rgba(232,206,152,0.34)");
  } else {
    g.fillStyle = "rgba(217,176,102,0.09)"; for (let cx0 = x + 60; cx0 < x + w; cx0 += 110) { g.beginPath(); g.arc(cx0, y, 70, 0, Math.PI); g.fill(); }
  }
  g.fillStyle = "#7a5032"; g.fillRect(x, floorY, w, h - (floorY - y)); g.fillStyle = "#b58352"; g.fillRect(x, floorY, w, 6); g.restore();
}

export function drawComicPanelStrip(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; panels: readonly ComicPanelSpec[]; dark?: boolean; focusSweep?: boolean }) {
  const panels = opts.panels.slice(0, 3), count = Math.max(1, panels.length), cx = opts.cx ?? 640, cy = opts.cy ?? 302;
  const totalW = opts.w ?? (count === 3 ? 1040 : 860), panelH = opts.h ?? 316, pw = (totalW - 24 * (count - 1)) / count, startX = cx - totalW * 0.5;
  const panelPts: Point[] = [], span = Math.max(2, c.beat.end - c.beat.start), actDur = Math.max(0.8, span - 0.55);
  const actIdx = opts.focusSweep && count >= 2 ? Math.min(count - 1, Math.floor(clamp((c.t - 0.2) / actDur, 0, 0.9999) * count)) : -1;
  const locPh = actIdx >= 0 ? clamp((c.t - 0.2 - actIdx * (actDur / count)) / (actDur / count), 0, 1) : 1;
  _untracked(c, () => {
    const g = c.stage.g;
    panels.forEach((panel, idx) => {
      const px = startX + idx * (pw + 24), py = cy - panelH * 0.5, pc: Point = { x: px + pw * 0.5, y: py + panelH * 0.5 };
      panelPts.push(pc);
      const revAt = panel.revealAt ?? idx * 0.62, rev = c.t >= revAt, ease = rev ? springEase(clamp((c.t - revAt) / 0.36, 0, 1), SPRING.card) : 1;
      const focused = opts.focusSweep && count >= 2 ? idx === actIdx : true;
      const fw = !opts.focusSweep || count < 2 ? 1 : (focused ? Math.min(1, 0.35 + locPh * 2.2) : 0);
      const dy = (rev ? (1 - ease) * 14 : 0) - (opts.focusSweep && count >= 2 ? 3.5 * fw : 0), psc = rev ? 0.96 + 0.04 * ease : 1;
      g.save(); g.translate(pc.x, pc.y + dy); g.scale(psc, psc); g.shadowColor = "rgba(18,12,8,0.30)"; g.shadowBlur = opts.focusSweep && focused ? 18 : 12; g.shadowOffsetY = opts.focusSweep && focused ? 8 : 6;
      _rr(g, -pw * 0.5, -panelH * 0.5, pw, panelH, 10, "#f9f1de", rev && opts.focusSweep && count >= 2 && focused ? "#e5be70" : rev ? (panel.accent ?? "#3a2c22") : "#7a6e5c", rev && opts.focusSweep && count >= 2 && focused ? 4.2 : rev ? 3.2 : 2.2);
      g.shadowColor = "transparent"; _rr(g, -pw * 0.5 + 12, -panelH * 0.5 + 12, pw - 24, panelH - 58, 6, panel.bgColor ?? (opts.dark ? "#203647" : "#e7dec7")); g.restore();
      const ib: OverlayBounds = { minX: px + 18, minY: py + 18 + dy, maxX: px + pw - 18, maxY: py + panelH - 52 + dy };
      const im = panel.assetId ? c.stage.images[panel.assetId] : undefined;
      g.save(); roundRectPath(g, px + 14, py + 14 + dy, pw - 28, panelH - 60, 5); g.clip();
      if (panel.backdropTheme) drawStoryBackdropScenery(g, panel.backdropTheme, px + 14, py + 14 + dy, pw - 28, panelH - 60, c.t);
      else { g.fillStyle = "rgba(122,80,50,0.55)"; g.fillRect(px + 14, py + panelH - 64 + dy, pw - 28, 22); }
      if (im) {
        const kbU = rev ? clamp((c.t - revAt) / Math.max(1, span - revAt), 0, 1) : 0, pd = panel.panDir ?? (idx % 3 === 0 ? "left" : idx % 3 === 1 ? "zoom" : "right");
        drawImageCoverRect(g, im, px + 14, py + 14 + dy, pw - 28, panelH - 60, 1.04 + kbU * 0.06, pd === "left" ? mix(8, -8, kbU) : pd === "right" ? mix(-8, 8, kbU) : 0, pd === "zoom" ? mix(4, -5, kbU) : 0);
        const vig = g.createRadialGradient(pc.x, py + 14 + dy + (panelH - 60) * 0.48, Math.min(pw - 28, panelH - 60) * 0.28, pc.x, py + 14 + dy + (panelH - 60) * 0.5, Math.max(pw - 28, panelH - 60) * 0.72);
        vig.addColorStop(0, "rgba(0,0,0,0)"); vig.addColorStop(1, "rgba(22,14,10,0.24)"); g.fillStyle = vig; g.fillRect(px + 14, py + 14 + dy, pw - 28, panelH - 60);
      } else if (panel.actor) {
        registerOverlayBox(c, { x1: px + 14, y1: py + 14 + dy, x2: px + 50, y2: py + 46 + dy }, "panel_badge", { id: `${panel.id}:idx` });
        if (panel.fxBadge && rev) registerOverlayBox(c, makeOverlayBox(px + pw - 38, py + 44 + dy, 36, 36), "fx_badge", { id: `${panel.id}:fx` });
        drawStoryPuppet(c, { ...panel.actor, x: pc.x, y: py + panelH - 58 + dy, scale: Math.min(1, panel.actor.scale ?? 0.94), label: undefined, enterAt: 0 }, { suppressBubble: Boolean(panel.speechBubble), stageBounds: ib });
      } else { g.fillStyle = panel.accent ?? "#c3934d"; g.globalAlpha = 0.28; g.beginPath(); g.arc(pc.x, py + panelH * 0.4 + dy, Math.min(pw, panelH) * 0.22, 0, Math.PI * 2); g.fill(); }
      g.restore();
      if (panel.speechBubble && rev && !c.clean && panel.speechBubble.trim().slice(0, 9)) {
        const bTxt = panel.speechBubble.trim().slice(0, 9), bf = bTxt.length <= 5 ? 15 : 13, bw = Math.min(pw - 44, Math.max(82, bTxt.length * (bf + 1) + 22));
        const pb = placeOverlayBox(c, { w: bw, h: 28, candidates: (panel.actor && !im) ? [{ x: pc.x, y: py + 58 + dy }, { x: pc.x - 16, y: py + 42 + dy }, { x: pc.x, y: py + 82 + dy }, { x: pc.x, y: py + panelH - 68 + dy }] : [{ x: pc.x, y: py + panelH - 68 + dy }, { x: pc.x, y: py + 52 + dy }], bounds: ib, kind: "bubble", avoidKinds: ["panel_badge", "fx_badge", "bubble"], padX: 4, padY: 4, id: `${panel.id}:bubble`, text: bTxt });
        g.save(); g.shadowColor = "rgba(18,12,8,0.34)"; g.shadowBlur = 6; g.shadowOffsetY = 2; _rr(g, pb.cx - bw * 0.5, pb.cy - 14, bw, 28, 9, "rgba(255,248,232,0.96)", panel.accent ?? "#9b2f24", 2); g.restore();
        c.stage.text(bTxt, pb.cx, pb.cy + 1, bf, "#2a1f16", { weight: 800 });
      }
      if (panel.fxBadge && rev) drawComicFxBadge(c, { kind: panel.fxBadge, x: px + pw - 38, y: py + 44 + dy, at: revAt + 0.22, scale: 0.68, accent: panel.accent });
      if (!c.clean) {
        _rr(g, px + 16, py + 16 + dy, 32, 28, 6, rev ? (panel.accent ?? "#9b2f24") : "#6f6353");
        c.stage.text(String(idx + 1), px + 32, py + 31.5 + dy, 16, "#fff5df", { weight: 800 });
        const cap = (panel.title ?? panel.stampText ?? "").trim().slice(0, 10);
        if (cap) c.stage.text(cap, pc.x, py + panelH - 23 + dy, fitCanvasFontSize(g, cap, 20, pw - 28, { minSize: 15, weight: 780 }).size, "#2a1f16", { weight: 780 });
      }
      if (!rev) _rr(g, px, py, pw, panelH, 10, "rgba(16,22,32,0.54)");
      else if (opts.focusSweep && count >= 2 && fw < 0.95) _rr(g, px, py + dy, pw, panelH, 10, `rgba(20,14,10,${(0.26 * (1 - fw)).toFixed(3)})`);
    });
  });
  return { firstPt: panelPts[0] ?? { x: cx, y: cy }, lastPt: panelPts[panelPts.length - 1] ?? { x: cx, y: cy }, panelPts };
}

export function drawStoryPuppetTheatreStage(
  c: ShotContext,
  opts: { backdropTheme: StoryBackdropTheme; cx?: number; cy?: number; w?: number; h?: number; actors: readonly StoryPuppetActorSpec[]; propAssetId?: string; evidenceMetric?: string; metricLabel?: string; fxBadges?: readonly { kind: ComicFxKind; x?: number; y?: number; anchorActorId?: string; at?: number; stampText?: string }[]; dark?: boolean },
) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 304, bw = opts.w ?? 940, bh = opts.h ?? 382, bx = cx - bw * 0.5, by = Math.max(92, cy - bh * 0.5), floorY = by + bh - 42;
  const g = c.stage.g;
  _untracked(c, () => {
    _drawProsceniumBox(g, bx, by, bw, bh);
    drawStoryBackdropScenery(g, opts.backdropTheme, bx, by, bw, bh, c.t);
    if (opts.propAssetId && c.stage.images[opts.propAssetId]) placePhysicalCutout(c, opts.propAssetId, cx, by + 168, 220, { maxH: 190, at: 0.12 });
  });
  const ib: OverlayBounds = { minX: bx + 12, minY: by + 12, maxX: bx + bw - 12, maxY: by + bh - 12 };
  let metric: { mw: number; mh: number; mx: number; my: number; mt: string; lt: string } | null = null;
  if (!c.clean && opts.evidenceMetric) {
    const mt = opts.evidenceMetric.trim().slice(0, 14), lt = (opts.metricLabel ?? "").trim().slice(0, 10), mw = Math.max(158, mt.length * 18 + 46), mh = lt ? 72 : 52;
    metric = { mw, mh, mx: bx + bw - mw - 22, my: by + 20, mt, lt };
    registerOverlayBox(c, { x1: metric.mx, y1: metric.my, x2: metric.mx + mw, y2: metric.my + mh }, "metric", { id: "theatre_stage:metric", text: mt });
  }
  const vig = actStoryPuppetVignette(c, { cx, floorY: floorY + 2, stageBounds: ib, actors: opts.actors.map((a) => ({ ...a, y: Math.min(floorY + 2, a.y || floorY + 2) })) });
  (opts.fxBadges ?? []).forEach((fx, i) => {
    const an = fx.anchorActorId ? vig.actorHeadPts[fx.anchorActorId] : undefined;
    const pl = placeOverlayBox(c, { w: 44, h: 44, candidates: [{ x: fx.x ?? (an ? an.x + 42 : cx), y: fx.y ?? (an ? an.y - 26 : by + 96) }, ...(an ? [{ x: an.x - 44, y: an.y - 26 }, { x: an.x + 44, y: an.y + 8 }, { x: an.x - 44, y: an.y + 8 }, { x: an.x, y: an.y - 54 }] : [])], bounds: ib, kind: "fx_badge", avoidKinds: ["bubble", "metric", "fx_badge", "stamp"], padX: 6, padY: 4, id: `fx:${i}`, text: fx.kind });
    drawComicFxBadge(c, { kind: fx.kind, x: pl.cx, y: pl.cy, at: fx.at, stampText: fx.stampText, scale: 0.72 });
  });
  if (metric) _untracked(c, () => {
    g.save(); g.shadowColor = "rgba(18,10,6,0.28)"; g.shadowBlur = 8; g.shadowOffsetY = 3; _rr(g, metric!.mx, metric!.my, metric!.mw, metric!.mh, 8, "#faf1de", "#9b2f24", 2.6); g.restore();
    if (metric!.lt) { c.stage.text(metric!.lt, metric!.mx + metric!.mw * 0.5, metric!.my + 22, 15, "#6b4d34", { weight: 740 }); c.stage.text(metric!.mt, metric!.mx + metric!.mw * 0.5, metric!.my + 50, 24, "#9b2f24", { weight: 820 }); }
    else c.stage.text(metric!.mt, metric!.mx + metric!.mw * 0.5, metric!.my + 28, 24, "#9b2f24", { weight: 820 });
  });
  return vig;
}

function drawStageAtmosphereOverlay(g: CanvasRenderingContext2D, kind: "dust" | "snow" | "mist" | "sparks" | "none", bx: number, by: number, bw: number, bh: number, t: number) {
  if (kind === "none") return;
  g.save();
  if (kind === "mist") { const mg = g.createLinearGradient(bx, by + bh * 0.35, bx, by + bh); mg.addColorStop(0, "rgba(220,232,240,0)"); mg.addColorStop(1, "rgba(225,233,240,0.24)"); g.fillStyle = mg; g.fillRect(bx, by + bh * 0.35, bw, bh * 0.65); }
  const count = kind === "snow" ? 30 : 22, sx0 = kind === "snow" ? 10 : kind === "sparks" ? 14 : 6, sy0 = kind === "snow" ? 26 : kind === "sparks" ? -28 : -8;
  for (let i = 0; i < count; i++) {
    const px = bx + ((((Math.sin(i * 127.1 + 1.3) * 0.5 + 0.5) * bw + t * sx0 * (i % 2 === 0 ? 1 : -0.6)) % bw) + bw) % bw;
    const py = by + ((((Math.cos(i * 83.7 + 0.7) * 0.5 + 0.5) * bh + t * sy0) % bh) + bh) % bh;
    const a = 0.26 + 0.36 * (0.5 + 0.5 * Math.sin(t * 2.1 + i));
    g.fillStyle = kind === "sparks" ? `rgba(255,198,102,${a})` : kind === "snow" ? `rgba(246,250,255,${a})` : `rgba(252,234,184,${a * 0.72})`;
    g.beginPath(); g.arc(px, py, (kind === "snow" ? 1.8 : 1.5) + (i % 3) * 1.0, 0, Math.PI * 2); g.fill();
  }
  g.restore();
}

function drawTiltedWaxSeal(c: ShotContext, sx: number, sy: number, text: string, at: number, accent = "#a32e24") {
  if (c.clean || !text.trim() || c.t < at) return;
  const g = c.stage.g, u = clamp((c.t - at) / 0.25, 0, 1), sc = u < 1 ? mix(1.45, 1, springEase(u, SPRING.card)) : 1;
  const st = text.trim().slice(0, 6), sw = Math.max(78, st.length * 19 + 24);
  g.save(); g.globalAlpha = clamp(u * 1.4, 0, 0.94); g.translate(sx, sy); g.rotate(-0.12); g.scale(sc, sc);
  _rr(g, -sw * 0.5, -19, sw, 38, 6, "rgba(250,240,222,0.92)", accent, 3.2); _rr(g, -sw * 0.5 + 4, -15, sw - 8, 30, 4, undefined, accent, 1.3);
  c.stage.text(st, 0, 1, fitCanvasFontSize(g, st, 18, sw - 16, { minSize: 13, weight: 860 }).size, accent, { weight: 860 }); g.restore();
}

function drawVectorCalloutPins(c: ShotContext, bx: number, by: number, bw: number, bh: number, callouts: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[]) {
  if (c.clean || !callouts?.length) return;
  _untracked(c, () => {
    const g = c.stage.g, cb: OverlayBounds = { minX: bx + 12, minY: by + 12, maxX: bx + bw - 12, maxY: by + bh - 14 };
    const pins = callouts.map((co, idx) => {
      const at = co.at ?? 0.45 + idx * 0.75, active = c.t >= at, ease = active ? springEase(clamp((c.t - at) / 0.34, 0, 1), SPRING.card) : 0;
      return { idx, px: bx + clamp(co.xRatio, 0.08, 0.92) * bw, py: by + clamp(co.yRatio, 0.14, 0.86) * bh, ease, acc: co.accent ?? "#b8362a", lbl: co.label.trim().slice(0, 12), active };
    });
    pins.forEach((p, i) => {
      for (let j = 0; j < i; j++) {
        const dx = p.px - pins[j].px, dy = p.py - pins[j].py, d = Math.hypot(dx, dy);
        if (d < 32) { const a = d > 1e-2 ? Math.atan2(dy, dx) : (i % 2 === 0 ? 0.35 : -2.79); p.px = clamp(p.px + Math.cos(a) * (34 - d), cb.minX + 18, cb.maxX - 18); p.py = clamp(p.py + Math.sin(a) * (34 - d), cb.minY + 18, cb.maxY - 18); }
      }
      if (p.active) registerOverlayBox(c, makeOverlayBox(p.px, p.py, 32, 32), "pin", { id: `callout_pin:${i}`, text: p.lbl });
    });
    const act = pins.filter((p) => p.active);
    for (const p of act) {
      let lp: { lx: number; ly: number; lw: number; lh: number; fz: number } | null = null;
      if (p.lbl) {
        const lw = clamp(Math.ceil(fitCanvasFontSize(g, p.lbl, 16, 196, { minSize: 13, weight: 800 }).width) + 24, 86, 224), lh = 30;
        const peers = act.filter((o) => o.idx !== p.idx), dir = peers.length ? (p.px >= peers.reduce((s, o) => s + o.px, 0) / peers.length ? 1 : -1) : (p.px < bx + bw * 0.56 ? 1 : -1);
        const rCx = p.px + dir * (28 + lw * 0.5), oCx = p.px - dir * (28 + lw * 0.5);
        const pl = placeOverlayBox(c, { w: lw, h: lh, candidates: [{ x: rCx, y: p.py - 28 }, { x: rCx, y: p.py }, { x: rCx, y: p.py + 32 }, { x: p.px, y: p.py - 46 }, { x: p.px, y: p.py + 48 }, { x: oCx, y: p.py - 28 }, { x: oCx, y: p.py }, { x: oCx, y: p.py + 32 }, { x: rCx, y: p.py - 74 }, { x: oCx, y: p.py - 74 }, { x: bx + 20 + lw * 0.5, y: p.py - 28 }, { x: bx + bw - 20 - lw * 0.5, y: p.py - 28 }, { x: bx + bw * 0.5, y: by + bh - 44 }], bounds: cb, kind: "callout", avoidKinds: ["callout", "pin", "stamp", "metric", "bubble", "puppet"], padX: 10, padY: 8, id: `callout_box:${p.idx}`, text: p.lbl });
        lp = { lx: pl.cx - lw * 0.5, ly: pl.cy - lh * 0.5, lw, lh, fz: fitCanvasFontSize(g, p.lbl, 16, lw - 16, { minSize: 13, weight: 800 }).size };
      }
      g.save(); g.globalAlpha = p.ease;
      if (lp) {
        const edges: [number, number][] = [[lp.lx, lp.ly + lp.lh * 0.5], [lp.lx + lp.lw, lp.ly + lp.lh * 0.5], [lp.lx + lp.lw * 0.5, lp.ly], [lp.lx + lp.lw * 0.5, lp.ly + lp.lh]];
        const [ax, ay] = edges.sort((u, v) => Math.hypot(u[0] - p.px, u[1] - p.py) - Math.hypot(v[0] - p.px, v[1] - p.py))[0];
        const ang = Math.atan2(ay - p.py, ax - p.px); g.strokeStyle = p.acc; g.lineWidth = 2; g.beginPath(); g.moveTo(p.px + Math.cos(ang) * 14, p.py + Math.sin(ang) * 14); g.lineTo(ax, ay); g.stroke();
      }
      g.strokeStyle = p.acc; g.lineWidth = 2.4; g.beginPath(); g.arc(p.px, p.py, 14 * (1 + Math.sin(c.t * 4.5 + p.idx) * 0.14), 0, Math.PI * 2); g.stroke();
      g.fillStyle = "#fff5df"; g.beginPath(); g.arc(p.px, p.py, 5.5, 0, Math.PI * 2); g.fill(); g.stroke();
      if (lp) { g.shadowColor = "rgba(18,12,8,0.30)"; g.shadowBlur = 7; g.shadowOffsetY = 3; _rr(g, lp.lx, lp.ly, lp.lw, lp.lh, 7, "#faf1de", p.acc, 2.2); g.shadowColor = "transparent"; c.stage.text(p.lbl, lp.lx + lp.lw * 0.5, lp.ly + lp.lh * 0.5 + 1, lp.fz, "#2a1f16", { weight: 800 }); }
      g.restore();
    }
  });
}

export function drawStoryMapRoute(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; title?: string; subtitle?: string; mapAssetId?: string; nodes: readonly StoryMapRouteNode[]; travelerKind?: "ship" | "carriage" | "courier" | "compass"; dark?: boolean }) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 304, w = opts.w ?? 960, h = opts.h ?? 382, bx = cx - w * 0.5, by = Math.max(92, cy - h * 0.5);
  const dur = Math.max(2, c.beat.end - c.beat.start), nodes = opts.nodes.slice(0, 6), prog = clamp(c.t / Math.max(1.8, dur * 0.56), 0, 1);
  const nodePts = nodes.map((nd) => ({ x: bx + clamp(nd.xRatio, 0.1, 0.9) * w, y: by + clamp(nd.yRatio, 0.2, 0.82) * h }));
  _untracked(c, () => {
    const g = c.stage.g; _drawProsceniumBox(g, bx, by, w, h);
    g.save(); roundRectPath(g, bx, by, w, h, 12); g.clip();
    const mapIm = opts.mapAssetId ? c.stage.images[opts.mapAssetId] : undefined;
    if (mapIm) { drawImageCoverRect(g, mapIm, bx, by, w, h, 1.03 + prog * 0.04, mix(-8, 8, prog), 0); const mv = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.25, cx, cy, Math.max(w, h) * 0.72); mv.addColorStop(0, "rgba(28,18,10,0.06)"); mv.addColorStop(1, "rgba(28,18,10,0.22)"); g.fillStyle = mv; g.fillRect(bx, by, w, h); }
    else {
      const bg = g.createLinearGradient(bx, by, bx, by + h); bg.addColorStop(0, "#eadab7"); bg.addColorStop(1, "#d8c195"); g.fillStyle = bg; g.fillRect(bx, by, w, h);
      g.fillStyle = "rgba(130,108,72,0.22)"; g.strokeStyle = "rgba(104,82,50,0.36)"; g.lineWidth = 2;
      g.beginPath(); g.moveTo(bx + 20, by + h * 0.42); g.quadraticCurveTo(bx + w * 0.16, by + h * 0.24, bx + w * 0.34, by + h * 0.36); g.quadraticCurveTo(bx + w * 0.42, by + h * 0.52, bx + w * 0.38, by + h * 0.78); g.quadraticCurveTo(bx + w * 0.2, by + h * 0.9, bx + 20, by + h * 0.8); g.closePath(); g.fill(); g.stroke();
      g.beginPath(); g.moveTo(bx + w * 0.54, by + h * 0.18); g.quadraticCurveTo(bx + w * 0.78, by + h * 0.1, bx + w - 26, by + h * 0.34); g.quadraticCurveTo(bx + w - 20, by + h * 0.7, bx + w * 0.74, by + h * 0.78); g.quadraticCurveTo(bx + w * 0.5, by + h * 0.62, bx + w * 0.54, by + h * 0.18); g.closePath(); g.fill(); g.stroke();
      g.strokeStyle = "rgba(112,84,52,0.22)"; g.lineWidth = 1.2; g.setLineDash([6, 8]);
      for (let i = 1; i <= 4; i++) { g.beginPath(); g.moveTo(bx + (w * i) / 5, by); g.lineTo(bx + (w * i) / 5, by + h); g.stroke(); }
      for (let j = 1; j <= 2; j++) { g.beginPath(); g.moveTo(bx, by + (h * j) / 3); g.lineTo(bx + w, by + (h * j) / 3); g.stroke(); }
      g.setLineDash([]);
    }
    const rx = bx + w - 58, ry = by + h - 54; registerOverlayBox(c, { x1: rx - 28, y1: ry - 28, x2: rx + 28, y2: ry + 28 }, "map_chrome", { id: "map:compass" });
    g.strokeStyle = "#7a5330"; g.lineWidth = 1.8; g.beginPath(); g.arc(rx, ry, 24, 0, Math.PI * 2); g.stroke();
    g.fillStyle = "#9b2f24"; g.beginPath(); g.moveTo(rx, ry - 20); g.lineTo(rx + 6, ry); g.lineTo(rx, ry + 6); g.lineTo(rx - 6, ry); g.closePath(); g.fill();
    g.fillStyle = "#3f2419"; g.beginPath(); g.moveTo(rx, ry + 20); g.lineTo(rx + 6, ry); g.lineTo(rx, ry - 4); g.lineTo(rx - 6, ry); g.closePath(); g.fill();
    const segC = Math.max(0, nodePts.length - 1); let trav: Point = nodePts[0] ?? { x: cx, y: cy };
    for (let i = 0; i < segC; i++) {
      const segU = clamp(prog * segC - i, 0, 1); if (segU <= 0) break;
      const p0 = nodePts[i], p1 = nodePts[i + 1], mx = (p0.x + p1.x) * 0.5, my = (p0.y + p1.y) * 0.5 - 38;
      g.strokeStyle = i % 2 === 0 ? "#a32e24" : "#244d63"; g.lineWidth = 4.2; g.setLineDash([12, 7]); g.beginPath(); g.moveTo(p0.x, p0.y);
      let lx = p0.x, ly = p0.y; for (let s = 1; s <= Math.max(1, Math.round(20 * segU)); s++) { const tt = s / 20, iv = 1 - tt; lx = iv * iv * p0.x + 2 * iv * tt * mx + tt * tt * p1.x; ly = iv * iv * p0.y + 2 * iv * tt * my + tt * tt * p1.y; g.lineTo(lx, ly); }
      g.stroke(); g.setLineDash([]); trav = { x: lx, y: ly };
    }
    if (!c.clean && opts.title) {
      const tTxt = opts.title.trim().slice(0, 20), tw = clamp(tTxt.length * 22 + 44, 180, w - 40);
      _rr(g, bx + 18, by + 16, tw, 40, 8, "rgba(63,36,25,0.88)"); c.stage.text(tTxt, bx + 18 + tw * 0.5, by + 37, 19, "#faf0dc", { weight: 800 });
      registerOverlayBox(c, { x1: bx + 18, y1: by + 16, x2: bx + 18 + tw, y2: by + 56 }, "map_chrome", { id: "map:title", text: tTxt });
    }
    let subBar: { sw: number; text: string } | null = null;
    if (!c.clean && opts.subtitle) {
      const sub = opts.subtitle.trim().slice(0, 24), sw = clamp(sub.length * 16 + 28, 120, w - 56); subBar = { sw, text: sub };
      registerOverlayBox(c, { x1: bx + (w - sw) * 0.5, y1: by + h - 42, x2: bx + (w + sw) * 0.5, y2: by + h - 16 }, "map_chrome", { id: "map:subtitle", text: sub });
    }
    const reached = nodes.map((_nd, i) => prog + 0.02 >= (segC > 0 ? i / segC : 0));
    nodes.forEach((nd, i) => {
      const pt = nodePts[i];
      if (!reached[i]) { g.fillStyle = "rgba(104,82,50,0.35)"; g.beginPath(); g.arc(pt.x, pt.y, 7, 0, Math.PI * 2); g.fill(); return; }
      registerOverlayBox(c, makeOverlayBox(pt.x, pt.y, 28, 28), "pin", { id: `map_pin:${i}`, text: nd.label });
      g.fillStyle = nd.accent ?? (i === nodes.length - 1 ? "#a32e24" : "#244d63"); g.strokeStyle = "#fff5df"; g.lineWidth = 2.6; g.beginPath(); g.arc(pt.x, pt.y, 11, 0, Math.PI * 2); g.fill(); g.stroke();
    });
    if (!c.clean) {
      const mtb: OverlayBounds = { minX: bx + 12, minY: by + (opts.title ? 62 : 14), maxX: bx + w - 12, maxY: by + h - (subBar ? 48 : 14) };
      nodes.forEach((nd, i) => {
        if (!reached[i]) return;
        const pt = nodePts[i], acc = nd.accent ?? (i === nodes.length - 1 ? "#a32e24" : "#244d63"), lbl = nd.label.trim().slice(0, 10);
        const fitL = fitCanvasFontSize(g, lbl, 15, 168, { minSize: 12, weight: 800 }), lw = clamp(Math.ceil(fitL.width) + 24, 80, 188), lh = nd.year ? 42 : 28;
        const py = i % 2 === 0 ? 1 : -1, yo = lh * 0.5 + 18, xo = lw * 0.5 + 18;
        const pl = placeOverlayBox(c, { w: lw, h: lh, candidates: [{ x: pt.x, y: pt.y + py * yo }, { x: pt.x, y: pt.y - py * yo }, { x: pt.x + xo, y: pt.y }, { x: pt.x - xo, y: pt.y }, { x: pt.x + xo * 0.72, y: pt.y + py * yo }, { x: pt.x - xo * 0.72, y: pt.y + py * yo }, { x: pt.x, y: pt.y + py * (yo + lh + 10) }, { x: bx + w * 0.25, y: mtb.minY + lh * 0.5 + 4 }, { x: bx + w * 0.5, y: mtb.minY + lh * 0.5 + 4 }, { x: bx + w * 0.75, y: mtb.minY + lh * 0.5 + 4 }], bounds: mtb, kind: "map_tag", avoidKinds: ["map_tag", "pin", "map_chrome"], padX: 8, padY: 6, id: `map_tag:${i}`, text: lbl });
        if (Math.hypot(pl.cx - pt.x, pl.cy - pt.y) > 34) { const a = Math.atan2(pl.cy - pt.y, pl.cx - pt.x); g.save(); g.strokeStyle = acc; g.lineWidth = 1.6; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(pt.x + Math.cos(a) * 12, pt.y + Math.sin(a) * 12); g.lineTo(pl.cx, pl.cy); g.stroke(); g.setLineDash([]); g.restore(); }
        _rr(g, pl.cx - lw * 0.5, pl.cy - lh * 0.5, lw, lh, 6, "#faf3e4", acc, 1.9);
        if (nd.year) { c.stage.text(lbl, pl.cx, pl.cy - 8, fitL.size, "#2a1f16", { weight: 800 }); c.stage.text(nd.year.slice(0, 10), pl.cx, pl.cy + 11, 12, acc, { weight: 760 }); }
        else c.stage.text(lbl, pl.cx, pl.cy + 1, fitL.size, "#2a1f16", { weight: 800 });
      });
    }
    const tk = opts.travelerKind ?? "ship";
    g.save(); g.translate(trav.x + (prog >= 0.98 ? 18 : 0), trav.y + (prog >= 0.98 ? -22 : -10) + Math.sin(c.t * 6) * 2.5);
    g.fillStyle = "#3f2419"; g.strokeStyle = "#f9edd4"; g.lineWidth = 2;
    if (tk === "ship") { g.beginPath(); g.moveTo(-14, 2); g.lineTo(14, 2); g.lineTo(9, 10); g.lineTo(-9, 10); g.closePath(); g.fill(); g.stroke(); g.fillStyle = "#faf0dc"; g.beginPath(); g.moveTo(-2, -12); g.lineTo(10, 0); g.lineTo(-2, 0); g.closePath(); g.fill(); }
    else if (tk === "carriage") { _rr(g, -13, -7, 26, 14, 4, "#3f2419", "#f9edd4", 2); g.fillStyle = "#e0bc78"; g.beginPath(); g.arc(-7, 9, 4.2, 0, Math.PI * 2); g.arc(7, 9, 4.2, 0, Math.PI * 2); g.fill(); }
    else { g.beginPath(); g.arc(0, 0, 9, 0, Math.PI * 2); g.fill(); g.stroke(); g.fillStyle = "#e0bc78"; g.beginPath(); g.arc(0, 0, 3.5, 0, Math.PI * 2); g.fill(); }
    g.restore();
    if (subBar) { _rr(g, bx + (w - subBar.sw) * 0.5, by + h - 42, subBar.sw, 26, 6, "rgba(250,243,228,0.88)"); c.stage.text(subBar.text, bx + w * 0.5, by + h - 28, 15, "#4e3927", { weight: 760 }); }
    g.restore();
  });
  return { centerPt: { x: cx, y: cy }, nodePts };
}

export function drawSplitContrastStage(c: ShotContext, opts: { cx?: number; cy?: number; w?: number; h?: number; left: SplitContrastHalf; right: SplitContrastHalf; vsBadge?: string; revealRightAt?: number; dark?: boolean }) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 304, w = opts.w ?? 960, h = opts.h ?? 382, bx = cx - w * 0.5, by = Math.max(92, cy - h * 0.5), hw = w * 0.5;
  const dur = Math.max(2, c.beat.end - c.beat.start), revAt = opts.revealRightAt ?? Math.min(1.4, dur * 0.28), rU = c.t >= revAt ? springEase(clamp((c.t - revAt) / 0.36, 0, 1), SPRING.card) : 0;
  _untracked(c, () => {
    const g = c.stage.g; _drawProsceniumBox(g, bx, by, w, h);
    const drawHalf = (side: "left" | "right", spec: SplitContrastHalf, off: number) => {
      const sx = (side === "left" ? bx : bx + hw) + off, acc = spec.accent ?? (side === "left" ? "#2e5f5a" : "#b53628");
      g.save(); roundRectPath(g, side === "left" ? bx : bx + hw, by, hw, h, 10); g.clip();
      const im = spec.assetId ? c.stage.images[spec.assetId] : undefined;
      if (im) drawImageCoverRect(g, im, sx, by, hw, h, 1.04 + clamp(c.t / dur, 0, 1) * 0.05); else drawStoryBackdropScenery(g, spec.backdropTheme ?? "generic_theatre", sx, by, hw, h, c.t);
      if (!c.clean) {
        registerOverlayBox(c, { x1: sx, y1: by, x2: sx + hw, y2: by + 52 }, "map_chrome", { id: `split:${side}:header` });
        if (spec.caption) registerOverlayBox(c, { x1: sx + 22, y1: by + h - 46, x2: sx + hw - 22, y2: by + h - 12 }, "map_chrome", { id: `split:${side}:caption` });
        if (spec.badge) { const st = spec.badge.trim().slice(0, 6); registerOverlayBox(c, makeOverlayBox(sx + (side === "left" ? 68 : hw - 68), by + 84, Math.max(78, st.length * 19 + 24) + 10, 46), "stamp", { id: `split:${side}:badge`, text: st }); }
        registerOverlayBox(c, makeOverlayBox(cx, cy, 72, 72), "panel_badge", { id: "split:vs" });
      }
      if (spec.actor) drawStoryPuppet(c, { ...spec.actor, x: sx + hw * 0.5, y: by + h - (spec.caption && !c.clean ? 56 : 42), scale: Math.min(0.95, spec.actor.scale ?? 0.92), label: undefined }, { stageBounds: { minX: sx + 10, minY: by + 56, maxX: sx + hw - 10, maxY: by + h - (spec.caption && !c.clean ? 52 : 14) } });
      if (!c.clean) {
        g.fillStyle = "rgba(22,16,12,0.72)"; g.fillRect(sx, by, hw, 48);
        const hdr = spec.header.trim().slice(0, 12); c.stage.text(hdr, sx + hw * 0.5, by + 25, fitCanvasFontSize(g, hdr, 20, hw - 36, { minSize: 15, weight: 820 }).size, "#fff4dc", { weight: 820 });
        g.fillStyle = acc; g.fillRect(sx, by + 48, hw, 4);
        if (spec.caption) { _rr(g, sx + 22, by + h - 46, hw - 44, 34, 8, "rgba(248,239,218,0.94)", acc, 2); const cap = spec.caption.trim().slice(0, 14); c.stage.text(cap, sx + hw * 0.5, by + h - 28, fitCanvasFontSize(g, cap, 16, hw - 64, { minSize: 13, weight: 800 }).size, "#2a1f16", { weight: 800 }); }
        if (spec.badge) drawTiltedWaxSeal(c, sx + (side === "left" ? 68 : hw - 68), by + 84, spec.badge, side === "left" ? 0.3 : revAt + 0.25, acc);
      }
      g.restore();
    };
    drawHalf("left", opts.left, 0);
    if (rU > 0.01) drawHalf("right", opts.right, (1 - rU) * 70);
    else { g.fillStyle = "rgba(26,22,20,0.85)"; g.fillRect(bx + hw, by, hw, h); if (!c.clean) c.stage.text("?", bx + hw * 1.5, cy, 72, "rgba(224,188,120,0.45)", { weight: 860 }); }
    g.fillStyle = "#f4e9d2"; g.beginPath(); g.moveTo(cx - 5, by);
    for (let yy = by; yy <= by + h; yy += 24) g.lineTo(cx + (Math.floor(yy / 24) % 2 === 0 ? -7 : -3), yy);
    for (let yy = by + h; yy >= by; yy -= 24) g.lineTo(cx + (Math.floor(yy / 24) % 2 === 0 ? 7 : 3), yy);
    g.closePath(); g.fill();
    if (!c.clean) {
      const vt = (opts.vsBadge ?? "VS").trim().slice(0, 4);
      g.save(); g.translate(cx, cy); g.scale(rU > 0.01 ? 0.85 + 0.15 * rU : 0.92, rU > 0.01 ? 0.85 + 0.15 * rU : 0.92);
      g.shadowColor = "rgba(18,10,6,0.40)"; g.shadowBlur = 10; g.beginPath(); g.arc(0, 0, 32, 0, Math.PI * 2); g.fillStyle = "#9b2f24"; g.fill(); g.strokeStyle = "#f7ead0"; g.lineWidth = 3.5; g.stroke();
      g.shadowColor = "transparent"; c.stage.text(vt, 0, 1, fitCanvasFontSize(g, vt, 21, 52, { minSize: 14, weight: 900 }).size, "#fff5df", { weight: 900 }); g.restore();
    }
  });
  return { leftPt: { x: bx + hw * 0.5, y: cy }, rightPt: { x: bx + hw * 1.5, y: cy }, centerPt: { x: cx, y: cy } };
}

export function drawArtifactLedgerBoard(
  c: ShotContext,
  opts: { cx?: number; cy?: number; w?: number; h?: number; variant?: "ledger" | "bounty" | "decree" | "receipt"; title: string; subtitle?: string; stampText?: string; rows: readonly { label: string; value: string; highlight?: boolean; strike?: boolean }[]; footerNote?: string; sealAt?: number; accent?: string; sideActor?: StoryPuppetActorSpec; propAssetId?: string; dark?: boolean; subshotIndex?: number; subshotTotal?: number },
) {
  const variant = opts.variant ?? "ledger", hasSide = Boolean(opts.sideActor || (opts.propAssetId && c.stage.images[opts.propAssetId]));
  const subIdx = opts.subshotIndex ?? 0, cx = opts.cx ?? (hasSide ? 535 : 640), cy = opts.cy ?? 304, w = opts.w ?? (hasSide ? 640 : 780), h = opts.h ?? 366;
  const bx = cx - w * 0.5, by = Math.max(94, cy - h * 0.5), acc = opts.accent ?? (variant === "decree" ? "#9c6c24" : variant === "bounty" ? "#9b2f24" : "#2e5f5a");
  const rows = opts.rows.slice(0, 6), dur = Math.max(1.5, c.beat.end - c.beat.start);
  const focusRow = rows.length ? Math.min(rows.length - 1, Math.floor(clamp((c.t + (subIdx > 0 ? dur * 0.35 : 0)) / Math.max(1.6, dur / rows.length), 0, rows.length - 0.01))) : -1;
  _untracked(c, () => {
    const g = c.stage.g;
    g.save(); g.shadowColor = "rgba(18,12,8,0.34)"; g.shadowBlur = 16; g.shadowOffsetY = 8;
    _rr(g, bx, by, w, h, variant === "receipt" ? 4 : 10, variant === "bounty" ? "#efe0be" : variant === "decree" ? "#f9eed2" : variant === "receipt" ? "#fcfaf4" : "#f7efdc", variant === "decree" ? "#c99b49" : variant === "bounty" ? "#6c4829" : acc, variant === "decree" ? 4.2 : 2.8);
    g.restore();
    if (variant === "ledger") { g.strokeStyle = "rgba(181,66,52,0.35)"; g.lineWidth = 1.6; g.beginPath(); g.moveTo(bx + 28, by + 10); g.lineTo(bx + 28, by + h - 10); g.stroke(); }
    else if (variant === "bounty") for (const nx of [bx + 28, bx + w - 28]) { g.fillStyle = "#5c3d24"; g.beginPath(); g.arc(nx, by + 20, 6.5, 0, Math.PI * 2); g.fill(); }
    else if (variant === "receipt") { g.fillStyle = "#2b211a"; for (let rx = bx; rx < bx + w; rx += 18) { g.beginPath(); g.moveTo(rx, by + h); g.lineTo(rx + 9, by + h - 7); g.lineTo(rx + 18, by + h); g.closePath(); g.fill(); } }
    if (!c.clean) {
      g.fillStyle = acc; g.fillRect(bx + 12, by + 12, w - 24, 46);
      const tTxt = opts.title.trim().slice(0, 18), tFit = fitCanvasFontSize(g, tTxt, 22, w - 60, { minSize: 16, weight: 860 });
      c.stage.text(tTxt, cx, by + 36, tFit.size, "#fff6e3", { weight: 860 }); registerOverlayBox(c, makeOverlayBox(cx, by + 36, tFit.width, tFit.size + 6), "headline", { id: "ledger:title", text: tTxt });
      if (opts.subtitle) { const st = opts.subtitle.trim().slice(0, 26), sf = fitCanvasFontSize(g, st, 15, w - 60, { minSize: 12, weight: 740 }); c.stage.text(st, cx, by + 74, sf.size, "#5c4a38", { weight: 740 }); registerOverlayBox(c, makeOverlayBox(cx, by + 74, sf.width, sf.size + 6), "headline", { id: "ledger:subtitle", text: st }); }
      const startY = by + (opts.subtitle ? 102 : 82), rowStep = Math.min(44, (h - (startY - by) - (opts.footerNote ? 48 : 26)) / Math.max(1, rows.length)), pulse = 0.5 + 0.5 * Math.sin(c.t * 4.2);
      rows.forEach((row, i) => {
        const at = subIdx > 0 ? -1 : 0.25 + i * 0.34; if (c.t < at) return;
        const ry = startY + i * rowStep, foc = i === focusRow;
        g.save(); g.globalAlpha = subIdx > 0 ? 1 : clamp((c.t - at) / 0.26, 0, 1);
        if (row.highlight || foc) {
          _rr(g, bx + 24, ry - rowStep * 0.38, w - 48, rowStep * 0.8, 6, row.highlight ? `rgba(196,63,49,${(foc ? 0.16 + 0.08 * pulse : 0.12).toFixed(3)})` : `rgba(46,95,90,${(0.09 + 0.05 * pulse).toFixed(3)})`, foc ? (row.highlight ? "rgba(181,49,38,0.55)" : "rgba(46,95,90,0.45)") : undefined, 1.6);
        }
        g.strokeStyle = variant === "receipt" ? "rgba(120,120,120,0.4)" : "rgba(120,96,68,0.28)"; g.lineWidth = 1.2; if (variant === "receipt") g.setLineDash([4, 4]);
        g.beginPath(); g.moveTo(bx + 36, ry + rowStep * 0.38); g.lineTo(bx + w - 30, ry + rowStep * 0.38); g.stroke(); g.setLineDash([]);
        const lbl = row.label.trim().slice(0, 16), val = row.value.trim().slice(0, 14), lx = bx + 44, rx = bx + w - 42;
        const lf = fitCanvasFontSize(g, lbl, 18, Math.floor((w - 104) * 0.54), { minSize: 12, weight: row.highlight ? 840 : 740 });
        const vf = fitCanvasFontSize(g, val, 19, Math.floor((w - 104) * 0.4), { minSize: 12, weight: 860 });
        c.stage.text(lbl, lx, ry, lf.size, "#2a1f16", { align: "left", weight: row.highlight ? 840 : 740 }); c.stage.text(val, rx, ry, vf.size, row.highlight ? "#9b2f24" : "#2f5756", { align: "right", weight: 860 });
        registerOverlayBox(c, { x1: lx, y1: ry - lf.size * 0.6, x2: lx + lf.width, y2: ry + lf.size * 0.6 }, "headline", { id: `ledger:lbl:${i}`, text: lbl });
        registerOverlayBox(c, { x1: rx - vf.width, y1: ry - vf.size * 0.6, x2: rx, y2: ry + vf.size * 0.6 }, "headline", { id: `ledger:val:${i}`, text: val });
        if (row.strike && c.t >= at + 0.55) { const ew = Math.max(44, vf.width + 6); g.strokeStyle = "#b53126"; g.lineWidth = 3; g.beginPath(); g.moveTo(rx - ew, ry); g.lineTo(rx - ew + ew * clamp((c.t - at - 0.55) / 0.28, 0, 1), ry); g.stroke(); }
        g.restore();
      });
      if (opts.footerNote) { const fn = opts.footerNote.trim().slice(0, 26), ff = fitCanvasFontSize(g, fn, 14, w - 72, { minSize: 11, weight: 740 }); c.stage.text(fn, cx, by + h - 24, ff.size, "#6c5640", { weight: 740 }); registerOverlayBox(c, makeOverlayBox(cx, by + h - 24, ff.width, ff.size + 6), "headline", { id: "ledger:footer", text: fn }); }
      if (opts.stampText) {
        const st = opts.stampText.trim().slice(0, 6), sw = Math.max(78, st.length * 19 + 24);
        const pl = placeOverlayBox(c, { w: sw + 8, h: 46, candidates: [{ x: bx + w - sw * 0.5 - 26, y: by + h - 54 }, { x: bx + w - sw * 0.5 - 24, y: by + 76 }, { x: bx + sw * 0.5 + 24, y: by + 76 }, { x: bx + w - sw * 0.5 - 14, y: by + 35 }, { x: bx + w - sw * 0.5 - 14, y: by - 2 }], bounds: { minX: bx + 8, minY: by - 26, maxX: bx + w + (hasSide ? 24 : 56), maxY: by + h + 16 }, kind: "stamp", avoidKinds: ["headline"], padX: 6, padY: 4, id: "ledger:stamp", text: st });
        drawTiltedWaxSeal(c, pl.cx, pl.cy, st, subIdx > 0 ? 0 : (opts.sealAt ?? 1.2), "#a32e24");
      }
    }
    if (opts.sideActor) drawStoryPuppet(c, { ...opts.sideActor, x: Math.min(1090, bx + w + 128), y: by + h + 6, scale: opts.sideActor.scale ?? 1 }, { stageBounds: { minX: bx + w + 12, minY: 94, maxX: 1218, maxY: 468 } });
    else if (opts.propAssetId && c.stage.images[opts.propAssetId]) placePhysicalCutout(c, opts.propAssetId, Math.min(1070, bx + w + 132), cy + 12, 220, { maxH: 220, at: 0.22 });
  });
  return { centerPt: { x: cx, y: cy }, sealPt: { x: bx + w - 88, y: by + h - 54 } };
}

export function drawIllustratedStoryStage(
  c: ShotContext,
  opts: { assetId: string; fallbackTheme?: StoryBackdropTheme; cx?: number; cy?: number; w?: number; h?: number; panFrom?: Point; panTo?: Point; zoomFrom?: number; zoomTo?: number; callouts?: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[]; stampText?: string; stampAt?: number; evidenceMetric?: string; metricLabel?: string; actors?: readonly StoryPuppetActorSpec[]; atmosphere?: "dust" | "snow" | "mist" | "sparks" | "none"; dark?: boolean; subshotIndex?: number; subshotTotal?: number },
) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 304, w = opts.w ?? 968, h = opts.h ?? 388, bx = cx - w * 0.5, by = Math.max(90, cy - h * 0.5);
  const subIdx = Math.max(0, opts.subshotIndex ?? 0), subTot = Math.max(1, opts.subshotTotal ?? 1), u = (subIdx + clamp(c.t / Math.max(1.5, c.beat.end - c.beat.start), 0, 1)) / subTot;
  const sc = mix(opts.zoomFrom ?? 1.03, opts.zoomTo ?? (subTot > 1 ? 1.15 : 1.11), u), g = c.stage.g;
  _untracked(c, () => {
    _drawProsceniumBox(g, bx, by, w, h, 10, 18, "#3f2419", "#e0bc78", 3.2);
    g.save(); roundRectPath(g, bx, by, w, h, 13); g.clip();
    const im = opts.assetId ? c.stage.images[opts.assetId] : undefined;
    if (im) {
      drawImageCoverRect(g, im, bx, by, w, h, sc, mix(opts.panFrom?.x ?? -14, opts.panTo?.x ?? 14, u), mix(opts.panFrom?.y ?? 6, opts.panTo?.y ?? -6, u));
      const vig = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.32, cx, cy, Math.max(w, h) * 0.68); vig.addColorStop(0, "rgba(0,0,0,0)"); vig.addColorStop(1, "rgba(18,12,8,0.34)"); g.fillStyle = vig; g.fillRect(bx, by, w, h);
    } else drawStoryBackdropScenery(g, opts.fallbackTheme ?? "generic_theatre", bx, by, w, h, c.t);
    drawStageAtmosphereOverlay(g, opts.atmosphere ?? "dust", bx, by, w, h, c.t); g.restore();
    const stAt = subIdx > 0 ? 0 : (opts.stampAt ?? 0.65);
    if (!c.clean && opts.stampText?.trim() && c.t >= stAt) registerOverlayBox(c, makeOverlayBox(bx + 84, by + 56, Math.max(78, opts.stampText.trim().slice(0, 6).length * 19 + 24) + 10, 48), "stamp", { id: "illustrated:stamp", text: opts.stampText.trim().slice(0, 6) });
    let mb: { mx: number; my: number; mw: number; mh: number; mt: string; lt: string } | null = null;
    if (!c.clean && opts.evidenceMetric) {
      const mt = opts.evidenceMetric.trim().slice(0, 14), lt = (opts.metricLabel ?? "").trim().slice(0, 10), mw = Math.max(158, mt.length * 18 + 46), mh = lt ? 68 : 50;
      mb = { mx: bx + w - mw - 20, my: by + 20, mw, mh, mt, lt }; registerOverlayBox(c, { x1: mb.mx, y1: mb.my, x2: mb.mx + mw, y2: mb.my + mh }, "metric", { id: "illustrated:metric", text: mt });
    }
    if (opts.actors?.length) actStoryPuppetVignette(c, { cx, floorY: by + h - 38, stageBounds: { minX: bx + 12, minY: by + 12, maxX: bx + w - 12, maxY: by + h - 12 }, actors: opts.actors });
    if (opts.callouts?.length) drawVectorCalloutPins(c, bx, by, w, h, subIdx > 0 ? opts.callouts.map((co) => ({ ...co, at: 0 })) : opts.callouts);
    if (opts.stampText) drawTiltedWaxSeal(c, bx + 84, by + 56, opts.stampText, stAt);
    if (mb) {
      _rr(g, mb.mx, mb.my, mb.mw, mb.mh, 8, "rgba(250,241,222,0.94)", "#9b2f24", 2.4);
      if (mb.lt) { c.stage.text(mb.lt, mb.mx + mb.mw * 0.5, mb.my + 20, 14, "#6b4d34", { weight: 740 }); c.stage.text(mb.mt, mb.mx + mb.mw * 0.5, mb.my + 47, 23, "#9b2f24", { weight: 840 }); }
      else c.stage.text(mb.mt, mb.mx + mb.mw * 0.5, mb.my + 26, 23, "#9b2f24", { weight: 840 });
    }
  });
  return { centerPt: { x: cx, y: cy }, leftPt: { x: bx + w * 0.25, y: cy }, rightPt: { x: bx + w * 0.75, y: cy } };
}

export function drawParallaxDioramaStage(
  c: ShotContext,
  opts: { bgAssetId: string; midAssetId?: string; fgAssetId?: string; fallbackTheme?: StoryBackdropTheme; cx?: number; cy?: number; w?: number; h?: number; driftX?: number; driftY?: number; zoomSpan?: number; atmosphere?: "dust" | "snow" | "mist" | "sparks" | "none"; callouts?: readonly { xRatio: number; yRatio: number; label: string; at?: number; accent?: string }[]; actors?: readonly StoryPuppetActorSpec[]; stampText?: string; stampAt?: number; dark?: boolean; subshotIndex?: number; subshotTotal?: number; godRays?: boolean; prosceniumFrame?: boolean },
) {
  const cx = opts.cx ?? 640, cy = opts.cy ?? 304, w = opts.w ?? 968, h = opts.h ?? 388, bx = cx - w * 0.5, by = Math.max(90, cy - h * 0.5);
  const subIdx = Math.max(0, opts.subshotIndex ?? 0), subTot = Math.max(1, opts.subshotTotal ?? 1), u = (subIdx + clamp(c.t / Math.max(1.5, c.beat.end - c.beat.start), 0, 1)) / subTot;
  const easeU = 0.5 - 0.5 * Math.cos(u * Math.PI), dxBase = mix(-(opts.driftX ?? 40), opts.driftX ?? 40, easeU), dyBase = mix(opts.driftY ?? 8, -(opts.driftY ?? 8), easeU), zSpan = opts.zoomSpan ?? (subTot > 1 ? 0.14 : 0.1), g = c.stage.g;
  _untracked(c, () => {
    _drawProsceniumBox(g, bx, by, w, h, 14, 20, "#2d1912", "#e0bc78", 3.2);
    _rr(g, bx - 5, by - 5, w + 10, h + 10, 15, undefined, "#7a5330", 2.4);
    g.save(); roundRectPath(g, bx, by, w, h, 12); g.clip();
    const bgIm = opts.bgAssetId ? c.stage.images[opts.bgAssetId] : undefined, midIm = opts.midAssetId ? c.stage.images[opts.midAssetId] : undefined, fgIm = opts.fgAssetId ? c.stage.images[opts.fgAssetId] : undefined;
    if (bgIm) drawImageCoverRect(g, bgIm, bx, by, w, h, 1.09 + u * zSpan * 0.35, dxBase * 0.28, dyBase * 0.25); else drawStoryBackdropScenery(g, opts.fallbackTheme ?? "generic_theatre", bx, by, w, h, c.t);
    const atm = opts.atmosphere ?? "mist"; drawStageAtmosphereOverlay(g, atm, bx, by, w, h, c.t);
    if (opts.godRays !== false) {
      const tint = atm === "snow" ? "210,232,255" : "255,232,186", shift = (easeU - 0.5) * 68;
      for (const [rf, rw, al] of [[0.18, 96, 0.09], [0.48, 128, 0.07], [0.74, 84, 0.08]] as const) {
        const rx = bx + w * rf + shift, rg = g.createLinearGradient(rx - 40, by, rx + 110, by + h);
        rg.addColorStop(0, `rgba(${tint},${al})`); rg.addColorStop(0.65, `rgba(${tint},${(al * 0.38).toFixed(3)})`); rg.addColorStop(1, `rgba(${tint},0)`);
        g.fillStyle = rg; g.beginPath(); g.moveTo(rx - rw * 0.45, by - 10); g.lineTo(rx + rw * 0.55, by - 10); g.lineTo(rx + rw * 0.55 + 150, by + h + 10); g.lineTo(rx - rw * 0.45 + 150, by + h + 10); g.closePath(); g.fill();
      }
    }
    if (midIm) { g.save(); g.shadowColor = "rgba(10,8,6,0.36)"; g.shadowBlur = 12; g.shadowOffsetY = 6; drawImageCoverRect(g, midIm, bx, by, w, h, 1.1 + u * zSpan * 0.85, dxBase * 0.78, dyBase * 0.72); g.restore(); }
    const stAt = subIdx > 0 ? 0 : (opts.stampAt ?? 0.7);
    if (!c.clean && opts.stampText?.trim() && c.t >= stAt) registerOverlayBox(c, makeOverlayBox(bx + 86, by + 56, Math.max(78, opts.stampText.trim().slice(0, 6).length * 19 + 24) + 10, 48), "stamp", { id: "parallax:stamp", text: opts.stampText.trim().slice(0, 6) });
    if (opts.actors?.length) actStoryPuppetVignette(c, { cx, floorY: by + h - 36, stageBounds: { minX: bx + 12, minY: by + 12, maxX: bx + w - 12, maxY: by + h - 12 }, actors: opts.actors });
    if (fgIm) { g.save(); g.shadowColor = "rgba(8,6,4,0.50)"; g.shadowBlur = 18; g.shadowOffsetY = 9; drawImageCoverRect(g, fgIm, bx, by, w, h, 1.12 + u * zSpan * 1.4, dxBase * 1.34, dyBase * 1.18); g.restore(); }
    if (opts.prosceniumFrame !== false) {
      const fx = dxBase * 1.52 * 0.32; g.fillStyle = "rgba(24,14,10,0.62)";
      g.beginPath(); g.moveTo(bx - 16, by - 12); g.lineTo(bx + 26 + fx, by - 12); g.quadraticCurveTo(bx + 8 + fx, by + h * 0.45, bx + 24 + fx, by + h + 12); g.lineTo(bx - 16, by + h + 12); g.closePath(); g.fill();
      g.beginPath(); g.moveTo(bx + w + 16, by - 12); g.lineTo(bx + w - 26 + fx, by - 12); g.quadraticCurveTo(bx + w - 8 + fx, by + h * 0.45, bx + w - 24 + fx, by + h + 12); g.lineTo(bx + w + 16, by + h + 12); g.closePath(); g.fill();
    }
    const bv = g.createRadialGradient(cx, cy, Math.min(w, h) * 0.34, cx, cy, Math.max(w, h) * 0.68); bv.addColorStop(0, "rgba(0,0,0,0)"); bv.addColorStop(1, "rgba(12,8,6,0.36)"); g.fillStyle = bv; g.fillRect(bx, by, w, h); g.restore();
    if (opts.callouts?.length) drawVectorCalloutPins(c, bx, by, w, h, subIdx > 0 ? opts.callouts.map((co) => ({ ...co, at: 0 })) : opts.callouts);
    if (opts.stampText) drawTiltedWaxSeal(c, bx + 86, by + 56, opts.stampText, stAt);
  });
  return { centerPt: { x: cx, y: cy }, leftPt: { x: bx + w * 0.25, y: cy }, rightPt: { x: bx + w * 0.75, y: cy } };
}
