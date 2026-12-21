import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function dependency(name: string) {
  for (const directory of [
    root,
    process.env.MED_AUTOCAST_WORKSPACE_ROOT,
    process.env.MED_AUTOCAST_WORKSPACE_ROOT &&
      path.join(process.env.MED_AUTOCAST_WORKSPACE_ROOT, "templates/animation/paper_theatre"),
    ...[1, 2, 3, 4, 5, 6].map((n) => path.resolve(root, ...Array(n).fill(".."))),
  ]) {
    if (!directory) continue;
    try {
      return createRequire(path.join(directory, "package.json"))(name);
    } catch (e) {
      if ((e as any).code !== "MODULE_NOT_FOUND") throw e;
    }
  }
}

async function loadPuppetModule() {
  const esbuild = dependency("esbuild");
  if (!esbuild) return null;
  const bundle = await esbuild.build({
    entryPoints: [path.join(root, "src/kit/puppetRig.ts")],
    bundle: true,
    write: false,
    format: "cjs",
    platform: "neutral",
    mainFields: ["module", "main"],
    target: "es2022",
  });
  const mod = { exports: {} as Record<string, any> };
  const fn = new Function("exports", "module", bundle.outputFiles[0].text);
  fn(mod.exports, mod);
  return mod.exports;
}

function makeSampleRig() {
  const rect = (x: number, y: number, w = 100, h = 100) => ({
    x,
    y,
    w,
    h,
    pivotX: 0.5,
    pivotY: 0.5,
  });
  return {
    version: 1,
    actorId: "persona_example",
    imageId: "persona_example_desk_puppet_v1",
    logicalWidth: 400,
    logicalHeight: 500,
    origin: [200, 480],
    sourceFacesRight: false,
    contentBounds: [40, 20, 360, 480],
    parts: {
      torso: rect(0, 0, 220, 260),
      head_neutral: rect(240, 0, 180, 190),
      head_blink: rect(440, 0, 180, 190),
      head_focus: rect(640, 0, 180, 190),
      head_warm: rect(840, 0, 180, 190),
      arm_near_upper: rect(0, 280, 90, 150),
      arm_near_forearm_rest: rect(110, 280, 120, 150),
      arm_near_forearm_open: rect(250, 280, 140, 150),
      arm_near_forearm_remind: rect(410, 280, 140, 150),
      arm_far_upper: rect(570, 280, 90, 150),
      arm_far_forearm: rect(680, 280, 120, 150),
    },
    joints: {
      torso: { x: 200, y: 450, scale: 1 },
      head: { x: 200, y: 185, scale: 1 },
      armNearUpper: { x: 268, y: 215, scale: 1 },
      armNearForearm: { x: 280, y: 345, scale: 1 },
      armFarUpper: { x: 132, y: 215, scale: 1 },
      armFarForearm: { x: 120, y: 345, scale: 1 },
    },
    expressions: {
      neutral: "head_neutral",
      blink: "head_blink",
      focus: "head_focus",
      warm: "head_warm",
    },
    forearmNearVariants: {
      rest: "arm_near_forearm_rest",
      open_palm: "arm_near_forearm_open",
      remind: "arm_near_forearm_remind",
    },
    forearmFarVariants: {
      rest: "arm_far_forearm",
    },
  };
}

function makeMockStage(images: Record<string, any> = {}) {
  const drawCalls: any[] = [];
  const boundsCalls: any[] = [];
  const clipRects: any[] = [];
  let state = { tx: 0, ty: 0, sx: 1, sy: 1, rot: 0, alpha: 1 };
  const stack: any[] = [];
  const g: any = {
    globalAlpha: 1,
    save: () => stack.push({ ...state, alpha: g.globalAlpha }),
    restore: () => {
      const prev = stack.pop();
      if (prev) {
        state = { tx: prev.tx, ty: prev.ty, sx: prev.sx, sy: prev.sy, rot: prev.rot };
        g.globalAlpha = prev.alpha;
      }
    },
    translate: (x: number, y: number) => {
      const c = Math.cos(state.rot);
      const s = Math.sin(state.rot);
      state.tx += (x * c - y * s) * state.sx;
      state.ty += (x * s + y * c) * state.sy;
    },
    rotate: (r: number) => {
      state.rot += r;
    },
    scale: (sx: number, sy: number) => {
      state.sx *= sx;
      state.sy *= sy;
    },
    beginPath: () => {},
    rect: (x: number, y: number, w: number, h: number) => clipRects.push({ x, y, w, h }),
    drawImage: (im: any, ...args: number[]) => {
      drawCalls.push({ im, args, transform: { ...state }, alpha: g.globalAlpha });
    },
  };
  const stage: any = {
    width: 1280,
    height: 720,
    tracking: true,
    g,
    assets: {},
    images,
    shadow: () => {},
    bounds: (rect: any) => {
      if (stage.tracking) boundsCalls.push({ ...rect, transform: { ...state } });
    },
    clip: (pathFn: () => void, _rect: any, draw: () => void) => {
      g.save();
      pathFn();
      try {
        draw();
      } finally {
        g.restore();
      }
    },
  };
  return { stage, drawCalls, boundsCalls, clipRects };
}

test("solvePuppetPose is deterministic under random seeks and settles cleanly before pose11", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  const beats = [
    { at: 0, mood: "focus", gesture: "read_down", gaze: -0.3 },
    { at: 1.0, mood: "neutral", gesture: "open_palm", gaze: -0.55, blinkOnShift: true, transition: 0.6 },
    { at: 3.2, mood: "warm", gesture: "rest", gaze: 0.0, blinkOnShift: true, transition: 0.65 },
  ];
  const span = 6.915;

  const pA = mod.solvePuppetPose(1.32, rig, beats, { spanOrBeat: span, seed: 42 });
  mod.solvePuppetPose(5.8, rig, beats, { spanOrBeat: span, seed: 42 });
  mod.solvePuppetPose(0.1, rig, beats, { spanOrBeat: span, seed: 42 });
  const pB = mod.solvePuppetPose(1.32, rig, beats, { spanOrBeat: span, seed: 42 });
  assert.deepEqual(pA, pB);

  // Near shot tail (>= span - 1.65), envelope and blink must be strictly zero/false
  for (const tailT of [5.4, 6.2, 6.8]) {
    const tail = mod.solvePuppetPose(tailT, rig, beats, { spanOrBeat: span, seed: 42 });
    assert.equal(tail.envelope, 0);
    assert.equal(tail.isBlinking, false);
    assert.equal(tail.headPart, "head_warm");
  }
});

test("solvePuppetPose enforces overlapping action delays (head leads forearm)", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  const beats = [
    { at: 0, mood: "focus", gesture: "read_down", gaze: -0.2 },
    { at: 1.0, mood: "neutral", gesture: "open_palm", gaze: -0.6, blinkOnShift: true, transition: 0.5 },
  ];

  // At dt=0.09s, head has started moving & shift-blinking while forearm delay (0.18s) has not started moving yet
  const early = mod.solvePuppetPose(1.09, rig, beats, { spanOrBeat: 8.0, seed: 7 });
  const baseline = mod.solvePuppetPose(1.0, rig, beats, { spanOrBeat: 8.0, seed: 7 });
  assert.ok(early.headRot > baseline.headRot, "head rotation should lead early in transition");
  assert.equal(early.isBlinking, true, "blinkOnShift should trigger natural eye blink on gaze turn");
  assert.equal(early.forearmNearPart, "arm_near_forearm_rest", "forearm swap waits for mid-motion");

  // Mid-motion (dt=0.45s), forearm swaps smoothly into open_palm
  const mid = mod.solvePuppetPose(1.45, rig, beats, { spanOrBeat: 8.0, seed: 7 });
  assert.equal(mid.forearmNearPart, "arm_near_forearm_open");
});

test("drawPuppetRig draws 6 hierarchical parts with clipping, facing flip, bounds, and telemetry", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  const mock = makeMockStage({ persona_example_desk_puppet_v1: { width: 1024, height: 1024 } });
  const perf: any[] = [];
  const res = mod.drawPuppetRig(mock.stage, 2.5, {
    rig,
    beats: [
      { at: 0, mood: "focus", gesture: "read_down" },
      { at: 1.2, mood: "neutral", gesture: "open_palm", transition: 0.5 },
    ],
    x: 988,
    y: 544,
    width: 396,
    spanOrBeat: 6.915,
    clipBottomY: 532,
    facing: "left",
    context: { performanceStates: perf },
  });

  assert.equal(res.forearmNearPart, "arm_near_forearm_open");
  assert.equal(mock.drawCalls.length, 6, "should draw farUpper, farForearm, torso, head, nearUpper, nearForearm");
  assert.equal(mock.clipRects.length, 1);
  assert.equal(mock.clipRects[0].h, 732);
  assert.equal(mock.boundsCalls.length, 1);
  assert.equal(mock.boundsCalls[0].name, "persona_example_desk_puppet_v1");
  assert.equal(perf.length, 1);
  assert.equal(perf[0].pose, "neutral:open_palm");
});

test("solvePuppetPose supports 12fps stop-motion quantization and strictly clamps pose11", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  const beats = [
    { at: 0, mood: "focus", gesture: "read_down" },
    { at: 1.0, mood: "neutral", gesture: "open_palm", transition: 0.6 },
  ];
  // t=1.255 and t=1.310 both quantize to floor(t*12)/12 = 15/12 = 1.25s -> identical output
  const q1 = mod.solvePuppetPose(1.255, rig, beats, { spanOrBeat: 6.915, quantizeFps: 12, seed: 42 });
  const q2 = mod.solvePuppetPose(1.31, rig, beats, { spanOrBeat: 6.915, quantizeFps: 12, seed: 42 });
  assert.deepEqual(q1, q2);

  // At shot tail (t=6.4s >= 6.915 - 1.65), tail envelope must remain strictly zero
  const tail = mod.solvePuppetPose(6.4, rig, beats, { spanOrBeat: 6.915, quantizeFps: 12, seed: 42 });
  assert.equal(tail.envelope, 0);
  assert.equal(tail.isBlinking, false);
});

test("drawPuppetRig supports one-piece arm_far_arm and tactile layerShadow", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  delete (rig.parts as any).arm_far_upper;
  delete (rig.parts as any).arm_far_forearm;
  delete (rig.joints as any).armFarForearm;
  (rig.parts as any).arm_far_arm = { x: 570, y: 280, w: 120, h: 190, pivotX: 0.5, pivotY: 0.2 };

  const mock = makeMockStage({ persona_example_desk_puppet_v1: { width: 1024, height: 1024 } });
  mod.drawPuppetRig(mock.stage, 2.0, {
    rig,
    beats: [{ at: 0, mood: "neutral", gesture: "open_palm" }],
    x: 980,
    y: 590,
    width: 340,
    spanOrBeat: 6.915,
    facing: "left",
    layerShadow: { blur: 4, dx: 2, dy: 3, color: "rgba(42,32,22,0.22)" },
  });
  assert.equal(mock.drawCalls.length, 5, "should draw 1-piece far arm + torso + head + 2 near arm parts");
  assert.equal(mock.stage.g.shadowColor, "rgba(42,32,22,0.22)");
});

test("solvePuppetPose supports per-beat arm angle overrides and suppresses redundant blink on warm mood", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig();
  const beats = [
    { at: 0, mood: "focus", gesture: "remind", armNearUpperRot: 0.96, armNearForearmRot: -1.08 },
    { at: 1.5, mood: "warm", gesture: "rest", blinkOnShift: false, transition: 0.4 },
  ];
  const remindPose = mod.solvePuppetPose(0.2, rig, beats, { spanOrBeat: 8.0, seed: 42 });
  assert.ok(remindPose.armNearUpperRot > 0.85 && Math.abs(remindPose.armNearUpperRot - 0.96) < 0.08);
  assert.ok(remindPose.armNearForearmRot < -0.95 && Math.abs(remindPose.armNearForearmRot - (-1.08)) < 0.08);

  // Across the calm warm window without blinkOnShift, crescent warm eyes should not oscillate with periodic blink
  for (let ts = 2.0; ts <= 5.5; ts += 0.1) {
    const p = mod.solvePuppetPose(ts, rig, beats, { spanOrBeat: 8.0, seed: 42 });
    assert.equal(p.isBlinking, false, `unexpected blink during warm mood at t=${ts.toFixed(1)}`);
  }
});

test("drawPuppetRig supports static grounded lowerBody and sourceFacesRight sign inversion", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig() as any;
  rig.sourceFacesRight = true;
  rig.parts.lower_body = { x: 0, y: 500, w: 180, h: 240, pivotX: 0.5, pivotY: 0.98 };
  rig.joints.lowerBody = { x: 205, y: 480, scale: 1 };
  rig.forearmNearVariants.point_card = "arm_near_forearm_open";

  const mock = makeMockStage({ persona_example_desk_puppet_v1: { width: 1024, height: 1024 } });
  const res = mod.drawPuppetRig(mock.stage, 1.5, {
    rig,
    beats: [
      { at: 0, mood: "neutral", gesture: "rest" },
      { at: 0.6, mood: "warm", gesture: "point_card", armNearUpperRot: -1.2, armNearForearmRot: 0.56 },
    ],
    x: 272,
    y: 566,
    width: 212,
    spanOrBeat: 4.5,
    facing: "right",
  });

  // lowerBody + farUpper + farForearm + torso + head + nearUpper + nearForearm = 7 draws
  assert.equal(mock.drawCalls.length, 7);
  assert.ok(Math.abs(res.armNearUpperRot - -1.2) < 0.08);
  assert.ok(Math.abs(res.armNearForearmRot - 0.56) < 0.08);

  // Preset torsoRot flips sign when sourceFacesRight=true (-0.035 * -1 = +0.035)
  assert.ok(res.torsoRot > 0);
});

test("solvePuppetPose supports per-beat armFarUpperRot and armFarForearmRot overrides", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig() as any;
  rig.sourceFacesRight = true;
  const beats = [
    { at: 0, mood: "neutral", gesture: "rest", armFarUpperRot: 0.44, armFarForearmRot: -0.18 },
    { at: 1.5, mood: "warm", gesture: "point_card", armNearUpperRot: -1.35, armNearForearmRot: 0.75, armFarUpperRot: 0.44, armFarForearmRot: 0.08, transition: 0.4 },
  ];
  const p0 = mod.solvePuppetPose(0.2, rig, beats, { spanOrBeat: 8.0, seed: 81 });
  assert.ok(Math.abs(p0.armFarUpperRot - 0.44) < 0.05, `expected armFarUpperRot ~0.44, got ${p0.armFarUpperRot}`);
  assert.ok(Math.abs(p0.armFarForearmRot - (-0.18)) < 0.05, `expected armFarForearmRot ~-0.18, got ${p0.armFarForearmRot}`);

  const p1 = mod.solvePuppetPose(2.5, rig, beats, { spanOrBeat: 8.0, seed: 81 });
  assert.ok(Math.abs(p1.armFarUpperRot - 0.44) < 0.05);
  assert.ok(Math.abs(p1.armFarForearmRot - 0.08) < 0.05);
});

test("solvePuppetPose drives mouthVisemes during active cues while keeping blink priority and legacy compatibility", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }

  const legacyRig = makeSampleRig();
  const legacyPose = mod.solvePuppetPose(1.0, legacyRig, [{ at: 0, mood: "neutral", gesture: "open_palm", speaking: true }], {
    spanOrBeat: 6.0,
    cues: [{ start: 0.2, end: 3.5 }],
    seed: 11,
  });
  assert.equal(legacyPose.viseme, undefined);

  const rig = makeSampleRig() as any;
  rig.parts.head_talk_soft = { x: 240, y: 195, w: 180, h: 190, pivotX: 0.5, pivotY: 0.5 };
  rig.parts.head_talk_open = { x: 440, y: 195, w: 180, h: 190, pivotX: 0.5, pivotY: 0.5 };
  rig.mouthVisemes = {
    closed: "head_neutral",
    softOpen: "head_talk_soft",
    midOpen: "head_talk_open",
  };

  const cues = [{ start: 0.4, end: 3.6 }];
  const seenVisemes = new Set<string>();
  const seenHeads = new Set<string>();
  for (let ts = 0.5; ts <= 2.2; ts += 0.16) {
    const p = mod.solvePuppetPose(ts, rig, [{ at: 0, mood: "warm", gesture: "open_palm" }], {
      spanOrBeat: 6.0,
      cues,
      quantizeFps: 12,
      seed: 19,
    });
    assert.ok(p.viseme);
    seenVisemes.add(p.viseme);
    seenHeads.add(p.headPart);
  }
  assert.ok(seenVisemes.has("softOpen") && seenVisemes.has("midOpen"));
  assert.ok(seenHeads.has("head_talk_soft") && seenHeads.has("head_talk_open"));

  // Outside cues, explicit speaking:false, and shot tail must settle to closed + mood expression
  const outsideCue = mod.solvePuppetPose(0.1, rig, [{ at: 0, mood: "warm", gesture: "open_palm" }], {
    spanOrBeat: 6.0,
    cues,
    seed: 19,
  });
  assert.equal(outsideCue.viseme, "closed");
  assert.equal(outsideCue.headPart, "head_warm");

  const muted = mod.solvePuppetPose(1.2, rig, [{ at: 0, mood: "warm", gesture: "open_palm", speaking: false }], {
    spanOrBeat: 6.0,
    cues,
    seed: 19,
  });
  assert.equal(muted.viseme, "closed");
  assert.equal(muted.headPart, "head_warm");

  const tail = mod.solvePuppetPose(5.5, rig, [{ at: 0, mood: "warm", gesture: "open_palm" }], {
    spanOrBeat: 6.0,
    cues,
    seed: 19,
  });
  assert.equal(tail.envelope, 0);
  assert.equal(tail.viseme, "closed");
  assert.equal(tail.headPart, "head_warm");

  // Blink takes strict priority over mouth viseme inside an active speech cue
  const blinkBeats = [
    { at: 0, mood: "focus", gesture: "read_down" },
    { at: 1.0, mood: "neutral", gesture: "open_palm", blinkOnShift: true, transition: 0.5 },
  ];
  const blinkPose = mod.solvePuppetPose(1.09, rig, blinkBeats, {
    spanOrBeat: 6.0,
    cues,
    seed: 7,
  });
  assert.equal(blinkPose.isBlinking, true);
  assert.equal(blinkPose.viseme, "closed");
  assert.equal(blinkPose.headPart, "head_blink");
});

test("solvePuppetPose strictly isolates visemes by speakerId and activates partner listening nods", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }

  const rigA = makeSampleRig() as any;
  rigA.actorId = "speaker_a";
  rigA.parts.head_talk_soft = { x: 240, y: 195, w: 180, h: 190, pivotX: 0.5, pivotY: 0.5 };
  rigA.parts.head_talk_open = { x: 440, y: 195, w: 180, h: 190, pivotX: 0.5, pivotY: 0.5 };
  rigA.mouthVisemes = {
    closed: "head_neutral",
    softOpen: "head_talk_soft",
    midOpen: "head_talk_open",
  };

  const rigB = makeSampleRig() as any;
  rigB.actorId = "speaker_b";
  rigB.imageId = "speaker_b_papercut_fullbody_v1";

  const duetCues = [
    { start: 0.3, end: 2.4, speaker: "speaker_a" },
    { start: 2.5, end: 4.8, speaker: "speaker_b" },
  ];

  // During speaker_a's turn (t=0.8..2.0), speaker_a articulates visemes while speaker_b stays strictly closed & listening
  let aOpened = false;
  for (let ts = 0.7; ts <= 2.1; ts += 0.16) {
    const poseA = mod.solvePuppetPose(ts, rigA, [{ at: 0, mood: "warm", gesture: "point_card" }], {
      spanOrBeat: 8.0,
      cues: duetCues,
      speakerId: "speaker_a",
      seed: 19,
    });
    const poseB = mod.solvePuppetPose(ts, rigB, [{ at: 0, mood: "focus", gesture: "rest" }], {
      spanOrBeat: 8.0,
      cues: duetCues,
      speakerId: "speaker_b",
      seed: 29,
    });
    if (poseA.viseme !== "closed") aOpened = true;
    assert.equal(poseA.isSpeaking, true);
    assert.equal(poseA.isListening, false);
    assert.equal(poseB.isSpeaking, false);
    assert.equal(poseB.isListening, true);
    assert.equal(poseB.viseme, "closed");
    assert.equal(poseB.drawOverlayViseme, false);
  }
  assert.equal(aOpened, true, "speaker_a should open mouth during own turn");

  // During speaker_b's turn (t=2.8..4.4), speaker_b draws overlay visemes while speaker_a closes mouth & listens
  let bOpened = false;
  for (let ts = 2.8; ts <= 4.3; ts += 0.16) {
    const poseA = mod.solvePuppetPose(ts, rigA, [{ at: 0, mood: "warm", gesture: "rest" }], {
      spanOrBeat: 8.0,
      cues: duetCues,
      speakerId: "speaker_a",
      seed: 19,
    });
    const poseB = mod.solvePuppetPose(ts, rigB, [{ at: 0, mood: "warm", gesture: "remind" }], {
      spanOrBeat: 8.0,
      cues: duetCues,
      speakerId: "speaker_b",
      seed: 29,
    });
    if (poseB.drawOverlayViseme) bOpened = true;
    assert.equal(poseA.isSpeaking, false);
    assert.equal(poseA.isListening, true);
    assert.equal(poseA.viseme, "closed");
    assert.equal(poseA.headPart, "head_warm");
    assert.equal(poseB.isSpeaking, true);
  }
  assert.equal(bOpened, true, "speaker_b fullbody rig should trigger overlay viseme during own turn");
});

async function loadActionsModule() {
  const esbuild = dependency("esbuild");
  if (!esbuild) return null;
  const bundle = await esbuild.build({
    entryPoints: [path.join(root, "src/kit/actions.ts")],
    bundle: true,
    write: false,
    format: "cjs",
    platform: "neutral",
    mainFields: ["module", "main"],
    target: "es2022",
  });
  const mod = { exports: {} as Record<string, any> };
  const fn = new Function("exports", "module", bundle.outputFiles[0].text);
  fn(mod.exports, mod);
  return mod.exports;
}

test("wide-head papercut mouth overlay masks full painted smile arc without off-corner black dot", async (t) => {
  const mod = await loadPuppetModule();
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 打包单测");
    return;
  }
  const rig = makeSampleRig() as any;
  rig.actorId = "dr_mie";
  rig.imageId = "dr_mie_papercut_fullbody_v1";
  rig.sourceFacesRight = true;
  rig.parts.head_warm = { x: 12, y: 493, w: 419, h: 469, pivotX: 0.51, pivotY: 0.87 };
  rig.joints.torso = { x: 280, y: 743, scale: 1 };
  rig.joints.head = { x: 291.5, y: 382.7, scale: 1 };

  const ellipses: Array<{ tx: number; ty: number; x: number; y: number; rx: number; ry: number; fill: string }> = [];
  const mock = makeMockStage({ dr_mie_papercut_fullbody_v1: { width: 1380, height: 1237 } });
  mock.stage.g.fillStyle = "#000";
  mock.stage.g.fill = () => {};
  mock.stage.g.clip = () => {};
  mock.stage.g.ellipse = (x: number, y: number, rx: number, ry: number) => {
    // Capture ellipse calls inside head-pivot space
    ellipses.push({ tx: x, ty: y, x, y, rx, ry, fill: String(mock.stage.g.fillStyle) });
  };

  // Draw at logical width 560 (scale = 1) facing right at origin so head local offsets are 1:1 pixels
  mod.drawPuppetRig(mock.stage, 0.9, {
    rig,
    beats: [{ at: 0, mood: "warm", gesture: "rest", speaking: true }],
    x: 200,
    y: 1045,
    width: 560,
    spanOrBeat: 8.0,
    cues: [{ start: 0.2, end: 3.5, speaker: "dr_mie" }],
    speakerId: "dr_mie",
    facing: "right",
    seed: 1,
  });

  assert.ok(ellipses.length >= 4, "should draw skin mask + lip rim + cavity + tongue crescent");
  const skinMask = ellipses[0];
  assert.equal(skinMask.fill.toLowerCase(), "#fcbd87");
  // Dr. Mie painted smile spans 78px wide (half-width 39px) and 23px tall (half-height 11.5px)
  assert.ok(skinMask.rx >= 42, `skin mask rx=${skinMask.rx} must cover >= 39px half-width of smile`);
  assert.ok(skinMask.ry >= 15, `skin mask ry=${skinMask.ry} must cover >= 11.5px half-height of smile`);
});

test("foldPanel stays within [-w/2, +w/2] when closed, disappears at openness=0, and turnPage crosses spine", async (t) => {
  const act = await loadActionsModule();
  if (!act) {
    t.skip("缺少 esbuild，跳过 actions 打包单测");
    return;
  }

  const recordPapers = (run: (stage: any) => void) => {
    const papers: Array<{ name: string; worldLeft: number; worldRight: number }> = [];
    let tx = 0;
    let sx = 1;
    const stack: Array<{ tx: number; sx: number }> = [];
    const g: any = {
      globalAlpha: 1,
      save: () => stack.push({ tx, sx }),
      restore: () => {
        const p = stack.pop();
        if (p) {
          tx = p.tx;
          sx = p.sx;
        }
      },
      translate: (dx: number) => {
        tx += dx * sx;
      },
      scale: ( kx: number) => {
        sx *= kx;
      },
      beginPath: () => {},
      moveTo: () => {},
      lineTo: () => {},
      quadraticCurveTo: () => {},
      closePath: () => {},
      stroke: () => {},
      fill: () => {},
      createLinearGradient: () => ({ addColorStop: () => {} }),
    };
    const stage: any = {
      g,
      group: (pose: any, fn: () => void) => {
        g.save();
        if (pose.x) g.translate(pose.x, pose.y ?? 0);
        if (pose.scale !== undefined) g.scale(pose.scale, pose.scale);
        try {
          fn();
        } finally {
          g.restore();
        }
      },
      paper: (p: any) => {
        const cx = tx + (p.x ?? 0) * sx;
        const hw = Math.abs((p.w * sx) / 2);
        papers.push({ name: p.name, worldLeft: cx - hw, worldRight: cx + hw });
      },
    };
    run(stage);
    return papers;
  };

  // 1. Before peeling (t = 0.2 < start = 0.85), fold-flap must match fold-base [330, 950], NEVER overhanging to 1260!
  const closedPapers = recordPapers((st) =>
    act.foldPanel(st, 0.2, { start: 0.85, end: 2.15, from: 1, to: 0, x: 640, y: 306, w: 620, h: 320 }),
  );
  const closedFlap = closedPapers.find((p) => p.name === "fold-flap")!;
  assert.ok(closedFlap, "fold-flap should exist when closed");
  assert.ok(Math.abs(closedFlap.worldLeft - 330) < 1e-3, `expected left=330, got ${closedFlap.worldLeft}`);
  assert.ok(Math.abs(closedFlap.worldRight - 950) < 1e-3, `expected right=950, got ${closedFlap.worldRight}`);

  // 2. After peeling open to 0 (t = 2.5 > end = 2.15), fold-flap must disappear cleanly (zero leftover vertical strip!)
  const openedPapers = recordPapers((st) =>
    act.foldPanel(st, 2.5, { start: 0.85, end: 2.15, from: 1, to: 0, x: 640, y: 306, w: 620, h: 320 }),
  );
  assert.equal(openedPapers.find((p) => p.name === "fold-flap"), undefined);

  // 3. turnPage must start on right leaf [640, 940] and end flipped onto left leaf [340, 640]
  const preTurn = recordPapers((st) =>
    act.turnPage(st, 0.2, { start: 0.6, end: 1.85, x: 640, y: 308, w: 600, h: 320 }),
  ).find((p) => p.name === "page-turn")!;
  const postTurn = recordPapers((st) =>
    act.turnPage(st, 2.2, { start: 0.6, end: 1.85, x: 640, y: 308, w: 600, h: 320 }),
  ).find((p) => p.name === "page-turn")!;
  assert.ok(Math.abs(preTurn.worldLeft - 640) < 1e-3 && Math.abs(preTurn.worldRight - 940) < 1e-3);
  assert.ok(Math.abs(postTurn.worldLeft - 340) < 1e-3 && Math.abs(postTurn.worldRight - 640) < 1e-3);
});
