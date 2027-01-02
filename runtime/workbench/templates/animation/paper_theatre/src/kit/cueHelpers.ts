import type { Beat, ShotContext } from "./types";
import { clamp, hash, phase, shotBreath } from "./motion";

export type CueSpan = { start: number; end: number; speaker?: string };

export type ActorCadenceState = {
  dx: number;
  dy: number;
  rotation: number;
  nod: number;
  lean: number;
  blink01: number;
  env: number;
};

export function filterCuesForSpeaker(
  cues: readonly CueSpan[] | undefined,
  speakerId?: string,
): readonly CueSpan[] | undefined {
  if (!cues?.length || !speakerId) return cues;
  const hasSpeakerTags = cues.some((c) => Boolean(c.speaker));
  if (!hasSpeakerTags) return cues;
  return cues.filter((c) => !c.speaker || c.speaker === speakerId);
}

export function filterPartnerCues(
  cues: readonly CueSpan[] | undefined,
  speakerId?: string,
): readonly CueSpan[] {
  if (!cues?.length || !speakerId) return [];
  const hasSpeakerTags = cues.some((c) => Boolean(c.speaker));
  if (!hasSpeakerTags) return [];
  return cues.filter((c) => Boolean(c.speaker) && c.speaker !== speakerId);
}

export function resolveShotCues(
  cues: readonly CueSpan[] | undefined,
  beat: Pick<Beat, "start" | "end"> | number,
): CueSpan[] {
  if (!cues?.length) return [];
  if (typeof beat === "number") {
    return cues
      .filter((c) => c.end > 0 && c.start < beat)
      .map((c) => ({
        start: Math.max(0, c.start),
        end: Math.min(beat, c.end),
        ...(c.speaker ? { speaker: c.speaker } : {}),
      }));
  }
  const span = Math.max(0.5, beat.end - beat.start);
  const local: CueSpan[] = [];
  for (const c of cues) {
    if (c.end > beat.start + 0.04 && c.start < beat.end - 0.04) {
      local.push({
        start: Math.max(0, c.start - beat.start),
        end: Math.min(span, c.end - beat.start),
        ...(c.speaker ? { speaker: c.speaker } : {}),
      });
    }
  }
  return local;
}

function tailEnvelope(t: number, span: number, tailMargin?: number, fadeWindow = 0.65): number {
  const margin = Math.max(tailMargin ?? 1.65, span * 0.17);
  const settleBefore = Math.max(0, span - margin);
  if (t >= settleBefore) return 0;
  const fw = Math.max(0.05, fadeWindow);
  const fadeStart = settleBefore - fw;
  if (t > fadeStart) {
    return 1 - phase(t, fadeStart, settleBefore);
  }
  return 1;
}

/**
 * Deterministic phrase-synced micro-cadence for seated/standing medical explainers.
 * Produces gentle breathing, cue-aligned nods/leans, and periodic soft blinks while
 * clamping cleanly to exact zero before the 15/16 shot-tail frame (`pose11`).
 */
export function actorCadence(
  t: number,
  spanOrBeat: number | Pick<Beat, "start" | "end">,
  opts: {
    cues?: readonly CueSpan[];
    seed?: number;
    blinkInterval?: number;
    blinkDuration?: number;
    tailMargin?: number;
    fadeWindow?: number;
    ampY?: number;
    ampRot?: number;
    ampNod?: number;
  } = {},
): ActorCadenceState {
  const span =
    typeof spanOrBeat === "number"
      ? Math.max(0.5, spanOrBeat)
      : Math.max(0.5, spanOrBeat.end - spanOrBeat.start);
  const seed = opts.seed ?? 17;
  const env = tailEnvelope(t, span, opts.tailMargin, opts.fadeWindow ?? 0.65);
  if (env <= 0) {
    return { dx: 0, dy: 0, rotation: 0, nod: 0, lean: 0, blink01: 0, env: 0 };
  }

  const breath = shotBreath(t, spanOrBeat, seed, {
    ampY: opts.ampY ?? 0.9,
    ampRot: opts.ampRot ?? 0.0028,
    hz: 0.36,
    tailMargin: opts.tailMargin,
    fadeWindow: opts.fadeWindow,
  });

  const localCues = resolveShotCues(opts.cues, spanOrBeat);
  let nod = 0;
  let lean = 0;
  const ampNod = opts.ampNod ?? 1.4;

  for (let i = 0; i < localCues.length; i++) {
    const q = localCues[i];
    const qLen = q.end - q.start;
    if (qLen < 0.35) continue;
    const onsetDt = t - q.start;
    if (onsetDt >= 0 && onsetDt <= 0.42) {
      lean += Math.sin(Math.PI * clamp(onsetDt / 0.42)) * 0.012;
    }
    const nodAt = Math.max(q.start + 0.25, q.end - 0.34);
    const nodDt = t - nodAt;
    if (nodDt >= 0 && nodDt <= 0.36 && (i % 2 === 0 || qLen >= 2.1)) {
      nod += Math.sin(Math.PI * clamp(nodDt / 0.36)) * ampNod;
    }
  }

  const interval = Math.max(1.8, opts.blinkInterval ?? 3.6);
  const blinkDur = clamp(opts.blinkDuration ?? 0.13, 0.08, 0.24);
  const margin = Math.max(opts.tailMargin ?? 1.65, span * 0.17);
  const settleBefore = Math.max(0, span - margin);
  let blink01 = 0;
  if (t > 0.28 && t < settleBefore - 0.18 && env > 0.45) {
    const cycle = Math.floor(t / interval);
    const jitter = 0.55 + hash(seed * 31 + cycle * 19) * Math.max(0.4, interval - 1.2);
    const blinkStart = cycle * interval + Math.min(interval - blinkDur - 0.12, jitter);
    const u = (t - blinkStart) / blinkDur;
    if (u >= 0 && u <= 1) {
      blink01 = Math.sin(Math.PI * u);
    }
  }

  return {
    dx: breath.dx * env,
    dy: (breath.dy + nod * 0.45) * env,
    rotation: (breath.rotation + lean * 0.65) * env,
    nod: nod * env,
    lean: lean * env,
    blink01,
    env,
  };
}

export function recordActorState(
  context: Partial<ShotContext> | undefined,
  actorId: string,
  assetId: string,
  pose: string,
  eventName: string,
  t: number,
  transition: number,
): void {
  const perf = (context as { performanceStates?: unknown[] } | undefined)?.performanceStates;
  if (Array.isArray(perf)) {
    perf.push({
      actor_id: actorId,
      asset_id: assetId,
      pose,
      event: eventName,
      elapsed: t,
      transition,
    });
  }
}
