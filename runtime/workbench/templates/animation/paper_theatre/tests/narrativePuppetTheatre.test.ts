import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function discoverSiblingNodeDepsDirs(): string[] {
  const found: string[] = [];
  const workspaceParent = path.resolve(root, "../../../../../..");
  const candidates = [
    path.join(workspaceParent, "content-matrix/studios/general-science-video/.cache/node-deps"),
    path.join(workspaceParent, "opl-ops-content-matrix/studios/general-science-video/.cache/node-deps"),
    path.join(workspaceParent, "opl-ops-content-matrix/studios/med-science-video/.cache/node-deps"),
  ];
  for (const base of candidates) {
    try {
      for (const entry of fs.readdirSync(base)) {
        found.push(path.join(base, entry));
      }
    } catch {
      // optional sibling cache
    }
  }
  return found;
}

function dependency(name: string) {
  for (const directory of [
    root,
    process.env.OPL_AUTOCAST_NODE_DEPS_DIR,
    process.env.MED_AUTOCAST_WORKSPACE_ROOT,
    process.env.MED_AUTOCAST_WORKSPACE_ROOT &&
      path.join(process.env.MED_AUTOCAST_WORKSPACE_ROOT, "templates/animation/paper_theatre"),
    ...discoverSiblingNodeDepsDirs(),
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

async function bundleKitEntry(relPath: string) {
  const esbuild = dependency("esbuild");
  if (!esbuild) return null;
  const bundle = await esbuild.build({
    entryPoints: [path.join(root, relPath)],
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

function makeMockCtx() {
  const calls: string[] = [];
  const texts: string[] = [];
  const gradStub = { addColorStop() {} };
  const g: any = new Proxy(
    {
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      lineCap: "butt",
      lineJoin: "miter",
      globalAlpha: 1,
      shadowColor: "",
      shadowBlur: 0,
      shadowOffsetX: 0,
      shadowOffsetY: 0,
      font: "16px sans-serif",
      measureText: (s: string) => ({ width: s.length * 14 }),
      createLinearGradient: () => gradStub,
      createRadialGradient: () => gradStub,
    },
    {
      get(target, prop) {
        if (prop in target) return target[prop];
        return (..._args: unknown[]) => {
          calls.push(String(prop));
        };
      },
    },
  );
  const stage: any = {
    g,
    width: 1280,
    height: 720,
    tracking: true,
    images: {
      host_sheet: { naturalWidth: 1400, naturalHeight: 1300 },
    },
    text(str: string) {
      texts.push(str);
    },
    shadow() {},
    bounds() {},
    worldRect(x: number, y: number, w: number, h: number) {
      return { x, y, w, h };
    },
    clip(_p: unknown, _r: unknown, fn: () => void) {
      fn();
    },
  };
  return { calls, texts, stage };
}

function makeSampleHostRig() {
  const rect = (x: number, y: number, w = 140, h = 160) => ({ x, y, w, h, pivotX: 0.5, pivotY: 0.5 });
  return {
    version: 1,
    actorId: "host_demo",
    imageId: "host_sheet",
    logicalWidth: 500,
    logicalHeight: 900,
    origin: [250, 880],
    sourceFacesRight: true,
    parts: {
      head_neutral: rect(0, 0, 419, 469),
      head_blink: rect(420, 0, 419, 469),
      head_focus: rect(0, 470, 419, 469),
      head_warm: rect(420, 470, 419, 469),
      torso: rect(0, 0, 260, 380),
      lower_body: rect(0, 0, 240, 320),
      arm_near_upper: rect(0, 0, 80, 200),
      arm_near_forearm_rest: rect(0, 0, 200, 140),
      arm_near_forearm_open: rect(0, 0, 220, 120),
      arm_near_forearm_present: rect(0, 0, 220, 100),
      arm_far_arm: rect(0, 0, 220, 180),
    },
    joints: {
      lowerBody: { x: 250, y: 880 },
      torso: { x: 250, y: 620 },
      head: { x: 255, y: 340, scale: 0.92 },
      armNearUpper: { x: 195, y: 390 },
      armNearForearm: { x: 195, y: 520 },
      armFarUpper: { x: 310, y: 400 },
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
      point_card: "arm_near_forearm_present",
      remind: "arm_near_forearm_present",
    },
    forearmFarVariants: { rest: "arm_far_arm" },
  };
}

test("puppetRig supports comedic moods (shock/deadpan/smirk/sigh) with fallback overlays and 5 new gestures", async (t) => {
  const mod = await bundleKitEntry("src/kit/puppetRig.ts");
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig 喜剧表情单测");
    return;
  }
  const rig = makeSampleHostRig();
  for (const [mood, gesture] of [
    ["shock", "gavel_strike"],
    ["deadpan", "shrug"],
    ["smirk", "fan_point"],
    ["sigh", "facepalm"],
    ["neutral", "mic_lean"],
  ] as const) {
    const p1 = mod.solvePuppetPose(0.5, rig, [{ at: 0, mood, gesture }], { spanOrBeat: 6.0 });
    const p2 = mod.solvePuppetPose(0.5, rig, [{ at: 0, mood, gesture }], { spanOrBeat: 6.0 });
    assert.deepEqual(p1, p2, `pose must be deterministic for ${mood}/${gesture}`);
    assert.ok(Number.isFinite(p1.torsoRot) && Number.isFinite(p1.armNearUpperRot));
    if (mood !== "neutral") {
      assert.equal(p1.expressionOverlayMood, mood, `overlay activates when rig lacks PNG for ${mood}`);
    }
  }
});

test("storyPuppets renders all 6 archetypes deterministically and suppresses labels on clean=true", async (t) => {
  const mod = await bundleKitEntry("src/kit/storyPuppets.ts");
  if (!mod) {
    t.skip("缺少 esbuild，跳过 storyPuppets 单测");
    return;
  }
  const archetypes = [
    "historical_doctor",
    "pompous_authority",
    "citizen_patient",
    "cantonese_elder",
    "organ_worker",
    "midwife_nurse",
  ] as const;
  const props = ["clipboard", "flask", "loupe", "soap_basin", "wrench", "teacup"] as const;

  const mock = makeMockCtx();
  const c: any = {
    stage: mock.stage,
    t: 0.75,
    globalTime: 1.75,
    beat: { id: "S01", title: "Test", start: 0, end: 8, events: {} },
    performanceStates: [],
    actingProfiles: {},
    clean: false,
  };
  const actors = archetypes.map((archetype, idx) => ({
    id: `npc_${idx}`,
    archetype,
    x: 260 + idx * 140,
    y: 460,
    walkFromX: 200 + idx * 140,
    facing: idx % 2 === 0 ? "right" : "left",
    mood: idx % 2 === 0 ? "shocked" : "smug",
    action: idx % 2 === 0 ? "argue" : "hold_prop",
    prop: props[idx],
    label: `角色${idx}`,
  }));
  const res = mod.actStoryPuppetVignette(c, { cx: 640, floorY: 460, actors });
  assert.equal(Object.keys(res.actorHeadPts).length, 6);
  assert.ok(mock.texts.some((x) => x.startsWith("角色")), "labels render when clean=false");
  assert.equal(mock.stage.tracking, true, "tracking restored after procedural puppet draw");

  const cleanMock = makeMockCtx();
  mod.actStoryPuppetVignette({ ...c, stage: cleanMock.stage, clean: true }, { cx: 640, floorY: 460, actors });
  assert.equal(cleanMock.texts.length, 0, "clean=true must suppress all role labels");
});

test("cameraDirector punch-in, impact shake, and comic panel sweep clamp safely and seek purely", async (t) => {
  const cam = await bundleKitEntry("src/kit/cameraDirector.ts");
  if (!cam) {
    t.skip("缺少 esbuild，跳过 cameraDirector 新运镜单测");
    return;
  }
  const fakeCtx = (ts: number) => ({ t: ts, beat: { id: "S01", title: "T", start: 0, end: 8 } }) as any;

  const punch = cam.cameraPunchIn({ x: 300, y: 260 }, { punchAt: 1.0, toZoom: 1.38, shakePx: 5 });
  const before = punch(fakeCtx(0.2));
  const peak = punch(fakeCtx(1.5));
  const repeat = punch(fakeCtx(1.5));
  assert.deepEqual(peak, repeat);
  assert.ok(peak.zoom > before.zoom && peak.zoom <= 1.48);

  const shake = cam.cameraImpactShake({ x: 640, y: 302 }, { impactAt: 0.3, amplitudePx: 12, zoom: 1.08 });
  const sh1 = shake(fakeCtx(0.35));
  const shRest = shake(fakeCtx(1.5));
  assert.ok(sh1.x !== 640 || sh1.y !== 302, "shake displaces camera near impactAt");
  assert.equal(shRest.x, 640, "shake settles cleanly after duration");

  const sweep = cam.cameraComicPanelSweep(
    [{ x: 320, y: 300 }, { x: 640, y: 300 }, { x: 960, y: 300 }],
    { zoom: 1.15, startAt: 0.2 },
  );
  assert.ok(sweep(fakeCtx(0.5)).x < 400);
  assert.ok(sweep(fakeCtx(7.5)).x > 880);
});

test("theatreDirector narrative primitives and closeup anchor blockings render cleanly and honor clean=true", async (t) => {
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (!td) {
    t.skip("缺少 esbuild，跳过 theatreDirector 叙事原语单测");
    return;
  }
  const rig = makeSampleHostRig();
  const mock = makeMockCtx();
  const c: any = {
    stage: mock.stage,
    t: 1.4,
    globalTime: 1.4,
    beat: { id: "S01", title: "Test", start: 0, end: 8, events: {} },
    score: { fps: 24, duration: 8, shots: [], cues: [{ start: 0, end: 4, text: "test" }], sounds: [] },
    performanceStates: [],
    actingProfiles: {},
    clean: false,
  };

  td.actStagePuppet(c, {
    blocking: "storyteller_desk_closeup",
    rig,
    dramaStyle: "storyteller",
    gavelAt: 0.32,
    fanSnapAt: 0.5,
    fxBadge: "exclamation",
  });
  td.actStagePuppet(c, {
    blocking: "standup_mic_closeup",
    rig,
    dramaStyle: "standup",
    punchAt: 0.6,
    moodPunch: "deadpan",
    gesturePunch: "shrug",
    fxBadge: "sweat_drop",
  });
  td.actStagePuppet(c, {
    blocking: "standup_spotlight_center",
    rig,
    dramaStyle: "standup",
    punchAt: 0.8,
  });
  td.drawChapterScrollInterlude(c, {
    chapterLabel: "第一回",
    title: "维也纳产房悬案为什么第一产房死亡率三倍",
    subtitle: "一墙之隔的两间免费产房",
    sealText: "开讲",
    gavelAt: 0.3,
  });
  td.drawNarrativePointCard(c, {
    headline: "两间产房竟差三倍死亡率",
    subnote: "第一回 · 线索笔记",
    stampText: "蹊跷",
  });
  const strip = td.drawComicPanelStrip(c, {
    panels: [
      { id: "p1", backdropTheme: "vienna_snow_street", title: "现场困境", actor: { id: "a1", archetype: "historical_doctor", x: 0, y: 0, facing: "right", mood: "neutral", action: "talk" } },
      { id: "p2", backdropTheme: "vienna_snow_street", title: "反差冲突", fxBadge: "shock_bolts", revealAt: 2.4, actor: { id: "a2", archetype: "pompous_authority", x: 0, y: 0, facing: "left", mood: "shocked", action: "argue" } },
    ],
  });
  assert.equal(strip.panelPts.length, 2);
  assert.ok(mock.texts.includes("反差冲突"), "unrevealed comic panels must still render preview frame caption");
  td.drawStoryPuppetTheatreStage(c, {
    backdropTheme: "vienna_snow_street",
    w: 716,
    actors: [
      { id: "x1", archetype: "citizen_patient", variant: "b", x: 460, y: 460, facing: "right", mood: "panicked", action: "panic_wave" },
    ],
    evidenceMetric: "18% vs 3%",
    metricLabel: "死亡率",
    fxBadges: [{ kind: "stamp_seal", anchorActorId: "x1", at: 0.4, stampText: "反转" }],
  });
  assert.ok(mock.texts.includes("第一回"));
  assert.ok(mock.texts.includes("18% vs 3%"));
  assert.equal(mock.stage.tracking, true);

  const cleanMock = makeMockCtx();
  const cClean = { ...c, stage: cleanMock.stage, clean: true };
  td.drawChapterScrollInterlude(cClean, { chapterLabel: "第一回", title: "秘密标题", sealText: "开讲", gavelAt: 0.3 });
  td.drawNarrativePointCard(cClean, { headline: "秘密金句", subnote: "隐藏", stampText: "隐藏" });
  td.drawStoryPuppetTheatreStage(cClean, {
    backdropTheme: "teahouse_parlor",
    actors: [{ id: "x2", archetype: "cantonese_elder", x: 640, y: 460, facing: "right", mood: "happy", action: "talk", label: "阿公" }],
    evidenceMetric: "65℃",
    metricLabel: "烫伤线",
    fxBadges: [{ kind: "stamp_seal", x: 640, y: 210, at: 0.2, stampText: "警告" }],
  });
  assert.equal(cleanMock.texts.length, 0, "clean=true must suppress all narrative text, stamps, and metrics");
});

test("puppetRig expressionOverlay keeps mouthVisemes active while calibrating dramatic mood overlays", async (t) => {
  const mod = await bundleKitEntry("src/kit/puppetRig.ts");
  if (!mod) {
    t.skip("缺少 esbuild，跳过 expressionOverlay 单测");
    return;
  }
  const rig: any = {
    ...makeSampleHostRig(),
    parts: {
      ...makeSampleHostRig().parts,
      head_talk_soft: { x: 0, y: 0, w: 393, h: 430, pivotX: 0.48, pivotY: 0.88 },
      head_talk_open: { x: 0, y: 0, w: 393, h: 430, pivotX: 0.48, pivotY: 0.88 },
    },
    mouthVisemes: {
      closed: "head_neutral",
      softOpen: "head_talk_soft",
      midOpen: "head_talk_open",
    },
    expressionOverlay: {
      anchorX: 243.4,
      eyeY: 239.0,
      browY: 204.0,
      eyeSpan: 68.0,
      browWidth: 42.0,
      skinColor: "#fcbf89",
    },
  };
  const pose = mod.solvePuppetPose(0.5, rig, [{ at: 0, mood: "deadpan", gesture: "shrug", speaking: true }], {
    spanOrBeat: 6.0,
    cues: [{ start: 0, end: 4, text: "test speaking" }],
  });
  assert.equal(pose.expressionOverlayMood, "deadpan");
  assert.equal(pose.drawOverlayViseme, false, "mouthVisemes must remain active when only expressionOverlay is set");
  assert.ok(
    pose.headPart === "head_talk_soft" || pose.headPart === "head_talk_open" || pose.headPart === "head_neutral",
    `expected painted viseme head part, got ${pose.headPart}`,
  );
  const mock = makeMockCtx();
  mod.drawPuppetRig(mock.stage, 0.5, {
    rig: { ...rig, expressionOverlay: { ...rig.expressionOverlay, maskBrows: true, browMaskWidth: 96, browMaskHeight: 26 } },
    beats: [{ at: 0, mood: "shock", gesture: "gavel_strike" }],
    x: 300,
    y: 520,
    width: 240,
    spanOrBeat: 6.0,
    suppressInlineMoodFx: true,
  });
  assert.ok(mock.calls.length > 0);
  // Ensure drawNarrativePointCard preserves >16-char subnotes and places seal below header band
  const tdMod = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (tdMod) {
    const cardMock = makeMockCtx();
    tdMod.drawNarrativePointCard(
      {
        stage: cardMock.stage,
        t: 1.0,
        globalTime: 1.0,
        beat: { id: "S01", title: "T", start: 0, end: 8, events: {} },
        score: { fps: 24, duration: 8, shots: [], cues: [], sounds: [] },
        performanceStates: [],
        actingProfiles: {},
        clean: false,
      },
      { headline: "完整标题测试", subnote: "第一回 · 威尼斯泻湖上没有围墙的孤岛", stampText: "蹊跷" },
    );
    assert.ok(cardMock.texts.some((s) => s.includes("威尼斯泻湖上没有围墙的孤岛")), cardMock.texts.join("|"));
    assert.ok(cardMock.texts.includes("蹊跷"));
  }
});

test("storyPuppets and theatreDirector render all 6 humanities archetypes, 8 new props, and 6 new backdrops", async (t) => {
  const sp = await bundleKitEntry("src/kit/storyPuppets.ts");
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (!sp || !td) {
    t.skip("缺少 esbuild，跳过人文原型与底板单测");
    return;
  }
  const humArchetypes = [
    "merchant_trader",
    "aristocrat_dandy",
    "craftsman_artisan",
    "office_worker",
    "customs_clerk",
    "traveler_explorer",
  ] as const;
  const humProps = [
    "ledger_book",
    "coin_pouch",
    "suitcase",
    "spyglass",
    "coffee_cup",
    "briefcase",
    "quill_pen",
    "map_scroll",
  ] as const;
  const humBackdrops = [
    "harbor_bazaar",
    "stock_exchange_hall",
    "european_palace_court",
    "office_cubicle_floor",
    "railway_terminal_platform",
    "artisan_workshop_guild",
  ] as const;

  const mock = makeMockCtx();
  const c: any = {
    stage: mock.stage,
    t: 0.9,
    globalTime: 0.9,
    beat: { id: "S01", title: "Humanities", start: 0, end: 8, events: {} },
    score: { fps: 24, duration: 8, shots: [], cues: [{ start: 0, end: 4, text: "test" }], sounds: [] },
    performanceStates: [],
    actingProfiles: {},
    clean: false,
  };
  for (let i = 0; i < humBackdrops.length; i++) {
    td.drawStoryPuppetTheatreStage(c, {
      backdropTheme: humBackdrops[i],
      actors: [
        {
          id: `hum_${i}_a`,
          archetype: humArchetypes[i],
          variant: "a",
          x: 480,
          y: 460,
          facing: "right",
          mood: "neutral",
          action: "hold_prop",
          prop: humProps[i],
        },
        {
          id: `hum_${i}_b`,
          archetype: humArchetypes[i],
          variant: "b",
          x: 780,
          y: 460,
          facing: "left",
          mood: "smug",
          action: "talk",
          prop: humProps[(i + 6) % humProps.length],
        },
      ],
    });
  }
  assert.ok(mock.calls.length > 50);
  assert.equal(mock.stage.tracking, true);
});

test("storyPuppets supports deterministic multi-beat acting, accessories, and clean-gated speech bubbles", async () => {
  const sp = await bundleKitEntry("src/kit/storyPuppets.ts");
  if (!sp) return;
  const actor = {
    id: "artisan_01",
    archetype: "craftsman_artisan",
    x: 460,
    y: 462,
    facing: "right" as const,
    mood: "neutral" as const,
    action: "idle" as const,
    prop: "lantern" as const,
    coatColor: "#5c2e2e",
    hatOverride: "beret" as const,
    facialHair: "mustache" as const,
    eyewear: "monocle" as const,
    cape: true,
    beats: [
      { at: 0.0, mood: "neutral" as const, action: "talk" as const, speechBubble: { text: "先看账本", style: "speech" as const, duration: 1.5 } },
      { at: 2.0, mood: "shocked" as const, action: "panic_wave" as const, prop: "letter_sealed" as const, moveToX: 620, moveDuration: 0.5, facing: "left" as const, speechBubble: { text: "叛国重罪！", style: "shout" as const, duration: 2.0 } },
    ],
  };

  const s0 = sp.resolveStoryPuppetBeatState(0.5, actor);
  assert.equal(s0.mood, "neutral");
  assert.equal(s0.action, "talk");
  assert.equal(s0.activeSpeechBubble?.text, "先看账本");

  const s2 = sp.resolveStoryPuppetBeatState(2.8, actor);
  assert.equal(s2.mood, "shocked");
  assert.equal(s2.action, "panic_wave");
  assert.equal(s2.prop, "letter_sealed");
  assert.equal(s2.facing, "left");
  assert.ok(s2.curX > 580, `expected smooth moveToX near 620, got ${s2.curX}`);
  assert.equal(s2.activeSpeechBubble?.style, "shout");

  // Determinism on random seek
  const pA = sp.solveStoryPuppetPose(2.8, actor, 6.0);
  const pB = sp.solveStoryPuppetPose(2.8, actor, 6.0);
  assert.deepEqual(pA, pB);

  // Speech bubble suppressed when clean=true
  const mockLive = makeMockCtx();
  sp.drawStoryPuppet({ stage: mockLive.stage, t: 2.3, globalTime: 2.3, beat: { id: "S01", title: "t", start: 0, end: 6, events: {} }, score: { fps: 24, duration: 6, shots: [], cues: [], sounds: [] }, performanceStates: [], actingProfiles: {}, clean: false }, actor);
  assert.ok(mockLive.texts.includes("叛国重罪！"), `expected bubble text, got ${mockLive.texts}`);

  const mockClean = makeMockCtx();
  sp.drawStoryPuppet({ stage: mockClean.stage, t: 2.3, globalTime: 2.3, beat: { id: "S01", title: "t", start: 0, end: 6, events: {} }, score: { fps: 24, duration: 6, shots: [], cues: [], sounds: [] }, performanceStates: [], actingProfiles: {}, clean: true }, actor);
  assert.equal(mockClean.texts.length, 0);
});

test("theatreDirector Phase A/B/C narrative primitives render cleanly with cover-fit & Fail-Open fallback", async () => {
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (!td) return;

  const mock = makeMockCtx();
  mock.stage.images.plate_demo = { naturalWidth: 1280, naturalHeight: 720 };
  mock.stage.images.dio_bg = { naturalWidth: 1280, naturalHeight: 720 };
  mock.stage.images.dio_mid = { naturalWidth: 1280, naturalHeight: 720 };
  mock.stage.images.dio_fg = { naturalWidth: 1280, naturalHeight: 720 };

  const c: any = {
    stage: mock.stage,
    t: 2.2,
    globalTime: 2.2,
    beat: { id: "S02", title: "Story", start: 0, end: 8, events: {} },
    score: { fps: 24, duration: 8, shots: [], cues: [{ start: 0, end: 4, text: "test" }], sounds: [] },
    performanceStates: [],
    actingProfiles: {},
    clean: false,
  };

  const mapOut = td.drawStoryMapRoute(c, {
    title: "玻璃匠逃亡路线",
    mapAssetId: "plate_demo",
    nodes: [
      { id: "m1", label: "穆拉诺", xRatio: 0.2, yRatio: 0.6, year: "1665" },
      { id: "m2", label: "阿尔卑斯", xRatio: 0.5, yRatio: 0.35 },
      { id: "m3", label: "巴黎", xRatio: 0.8, yRatio: 0.5, year: "1666" },
    ],
    travelerKind: "ship",
  });
  assert.equal(mapOut.nodePts.length, 3);
  // Fail-Open when map plate is missing
  td.drawStoryMapRoute(c, {
    title: "无底图降级",
    mapAssetId: "missing_map_plate",
    nodes: [
      { id: "a", label: "起点", xRatio: 0.2, yRatio: 0.5 },
      { id: "b", label: "终点", xRatio: 0.8, yRatio: 0.5 },
    ],
  });

  td.drawSplitContrastStage(c, {
    left: { header: "官方话术", caption: "祖传手工", badge: "包装", backdropTheme: "european_palace_court", assetId: "plate_demo" },
    right: { header: "真实成本", caption: "工业流水线", badge: "打脸", backdropTheme: "office_cubicle_floor" },
    vsBadge: "真相",
    revealRightAt: 1.0,
  });

  td.drawArtifactLedgerBoard(c, {
    variant: "bounty",
    title: "十人委员会密令",
    rows: [
      { label: "私自出境", value: "抄没家产", strike: true },
      { label: "拒不归国", value: "派人追杀", highlight: true },
    ],
    stampText: "绝密",
    sealAt: 0.8,
  });

  td.drawIllustratedStoryStage(c, {
    assetId: "plate_demo",
    callouts: [{ xRatio: 0.42, yRatio: 0.48, label: "锡汞玻璃炉", at: 0.5 }],
    stampText: "史料",
    evidenceMetric: "1665",
    metricLabel: "密逃年份",
  });

  // Fail-Open when illustration asset is missing
  td.drawIllustratedStoryStage(c, { assetId: "missing_plate", fallbackTheme: "harbor_bazaar" });

  // Phase C 3-layer parallax diorama (with and without missing mid/fg)
  td.drawParallaxDioramaStage(c, {
    bgAssetId: "dio_bg",
    midAssetId: "dio_mid",
    fgAssetId: "dio_fg",
    atmosphere: "mist",
    callouts: [{ xRatio: 0.5, yRatio: 0.55, label: "暗夜渡船", at: 0.4 }],
    stampText: "奇案",
  });
  td.drawParallaxDioramaStage(c, { bgAssetId: "missing_bg", fallbackTheme: "vienna_snow_street" });

  // Cover-fit comic panel with bubble
  td.drawComicPanelStrip(c, {
    panels: [
      { id: "cp1", assetId: "plate_demo", title: "秘密登船", speechBubble: "快走！", revealAt: 0.0 },
      { id: "cp2", assetId: "missing_panel", backdropTheme: "harbor_bazaar", title: "海上雾夜", revealAt: 0.4 },
      { id: "cp3", assetId: "plate_demo", title: "抵达巴黎", revealAt: 0.8 },
    ],
  });

  assert.ok(mock.calls.includes("drawImage"), "expected cover-fit drawImage calls");
  assert.ok(mock.texts.includes("穆拉诺"));
  assert.ok(mock.texts.includes("快走！"));
  assert.ok(mock.texts.includes("锡汞玻璃炉"));
  assert.equal(mock.stage.tracking, true);
});

test("drawEvidenceDossierCard matches fontStack during measure & wrap so wide Latin citations never overflow", async (t) => {
  const mod = await bundleKitEntry("src/kit/papercutStage.ts");
  if (!mod) {
    t.skip("缺少 esbuild，跳过 drawEvidenceDossierCard 溢出回归单测");
    return;
  }
  const drawn: { text: string; width: number; font: string }[] = [];
  const gradStub = { addColorStop() {} };
  const measureWidth = (s: string, font: string) => {
    const m = font.match(/(\d+(?:\.\d+)?)px/);
    const px = m ? Number(m[1]) : 16;
    const isAvenir = font.includes("Avenir Next");
    // Simulate Avenir Next bold Latin glyphs being 1.28x wider than PingFang SC fallback
    let units = 0;
    for (const ch of s) {
      units += ch.charCodeAt(0) < 128 ? (isAvenir ? 0.68 : 0.50) : 1.0;
    }
    return units * px;
  };
  const g: any = new Proxy(
    {
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      lineCap: "butt",
      lineJoin: "miter",
      globalAlpha: 1,
      shadowColor: "",
      shadowBlur: 0,
      shadowOffsetX: 0,
      shadowOffsetY: 0,
      textAlign: "left",
      textBaseline: "middle",
      font: "16px sans-serif",
      measureText(s: string) {
        return { width: measureWidth(s, this.font) };
      },
      fillText(s: string) {
        drawn.push({ text: s, width: measureWidth(s, this.font), font: this.font });
      },
      createLinearGradient: () => gradStub,
      createRadialGradient: () => gradStub,
    },
    {
      get(target, prop) {
        if (prop in target) return target[prop];
        return () => {};
      },
    },
  );
  const stage: any = {
    g,
    width: 1280,
    height: 720,
    tracking: true,
    images: {},
    text() {},
    shadow() {},
    bounds() {},
  };
  const c: any = { t: 2.0, beat: { start: 0, end: 10 }, stage, clean: false };
  const w = 710;
  const availW = (w - 52) - 84;
  mod.drawEvidenceDossierCard(c, {
    cx: 738,
    cy: 306,
    w,
    h: 314,
    items: [
      { idxLabel: "[1]", citation: "Ignaz Semmelweis, Die Ätiologie, der Begriff und die Prophylaxis des Kindbettfiebers (1861)" },
      { idxLabel: "[2]", citation: "Vienna General Hospital First & Second Maternity Clinic Mortality Ledgers (1841-1849)" },
    ],
  });
  const citLines = drawn.filter((d) => !["[1]", "[2]", "核心循证指南与原始文献档案", "循证", "核验"].includes(d.text));
  assert.ok(citLines.length >= 4, `expected both long citations to wrap onto >=2 lines, got ${JSON.stringify(citLines)}`);
  for (const row of citLines) {
    assert.ok(row.width <= availW + 0.5, `overflow: "${row.text}" width=${row.width.toFixed(1)} > availW=${availW} (${row.font})`);
  }
});

test("v2.0 resolveTransitionProgress, comic focusSweep, 4-layer diorama optics, and puppet lifelines", async (t) => {
  const player = await bundleKitEntry("src/kit/player.ts");
  if (!player) {
    t.skip("缺少 esbuild，跳过 player 转场单测");
    return;
  }
  assert.equal(player.resolveTransitionProgress(0.1, 6.0, undefined).active, false);
  assert.equal(player.resolveTransitionProgress(0.1, 6.0, { kind: "none" }).active, false);
  const trMid = player.resolveTransitionProgress(0.18, 6.0, { kind: "page_turn", duration: 0.36, direction: "left" });
  assert.equal(trMid.active, true);
  assert.equal(trMid.kind, "page_turn");
  assert.equal(trMid.dir, 1);
  assert.ok(Math.abs(trMid.u - 0.5) < 0.01, `expected smooth midpoint u~0.5, got ${trMid.u}`);
  // Random seek determinism
  assert.deepEqual(
    player.resolveTransitionProgress(0.12, 6.0, { kind: "curtain_wipe", duration: 0.38 }),
    player.resolveTransitionProgress(0.12, 6.0, { kind: "curtain_wipe", duration: 0.38 }),
  );
  assert.equal(player.resolveTransitionProgress(0.55, 6.0, { kind: "origami_cut", duration: 0.30 }).active, false);

  const sp = await bundleKitEntry("src/kit/storyPuppets.ts");
  const walkSpec = { id: "walker_1", archetype: "traveler_explorer", x: 640, y: 460, walkFromX: 400, facing: "right", mood: "neutral", action: "talk" };
  const pWalk = sp.solveStoryPuppetPose(0.35, walkSpec, 6.0);
  assert.equal(pWalk.isWalking, true);
  assert.ok(Math.abs(pWalk.legNearRot) > 0.02, "walking puppet must swing near leg");
  assert.ok(Math.abs(pWalk.legNearRot + pWalk.legFarRot) < 1e-6, "legs must counter-swing");

  const pIdle = sp.solveStoryPuppetPose(2.5, { ...walkSpec, walkFromX: undefined, action: "idle" }, 6.0);
  assert.equal(pIdle.legNearRot, 0);
  assert.equal(pIdle.legFarRot, 0);

  // Cue-silence mouth suppression
  const pMuted = sp.solveStoryPuppetPose(1.0, { ...walkSpec, walkFromX: undefined }, 6.0, false);
  assert.equal(pMuted.mouthOpen01, 0, "silent cue gap must close puppet mouth");

  // Natural deterministic blink hits within 5.5s window while shocked suppresses blink
  let sawBlink = false;
  for (let tt = 0; tt < 5.5; tt += 1 / 12) {
    if (sp.solveStoryPuppetPose(tt, { ...walkSpec, action: "idle", mood: "neutral" }, 6.0).blinkClosed01 === 1) {
      sawBlink = true;
      break;
    }
  }
  assert.equal(sawBlink, true, "neutral puppet must blink at least once in 5.5s");
  let sawShockBlink = false;
  for (let tt = 0; tt < 5.5; tt += 1 / 12) {
    if (sp.solveStoryPuppetPose(tt, { ...walkSpec, action: "idle", mood: "shocked" }, 6.0).blinkClosed01 === 1) {
      sawShockBlink = true;
    }
  }
  assert.equal(sawShockBlink, false, "shocked puppet must suppress blinking");

  // 4-layer diorama + focusSweep comic strip execute cleanly without errors
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  const mock = makeMockCtx();
  const c: any = {
    stage: mock.stage,
    t: 2.2,
    globalTime: 2.2,
    beat: { id: "S04", title: "Diorama", start: 0, end: 8, events: {} },
    score: { fps: 24, duration: 8, shots: [], cues: [], sounds: [] },
    performanceStates: [],
    actingProfiles: {},
    clean: false,
  };
  td.drawComicPanelStrip(c, {
    focusSweep: true,
    panels: [
      { id: "p1", title: "一格", backdropTheme: "harbor_bazaar", revealAt: 0 },
      { id: "p2", title: "二格", backdropTheme: "harbor_bazaar", revealAt: 0.4 },
      { id: "p3", title: "三格", backdropTheme: "harbor_bazaar", revealAt: 0.8 },
    ],
  });
  td.drawParallaxDioramaStage(c, {
    bgAssetId: "missing_bg",
    fallbackTheme: "vienna_snow_street",
    godRays: true,
    prosceniumFrame: true,
    atmosphere: "snow",
  });
  assert.equal(mock.stage.tracking, true);
});

test("overlayLayout guarantees zero pairwise overlaps across bubbles, callouts, map tags, scroll, point card, ledger, and split stage", async () => {
  const ol = await bundleKitEntry("src/kit/overlayLayout.ts");
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (!ol || !td) return;

  const makeShotCtx = (id: string, t = 2.0, end = 8.0) => {
    const mock = makeMockCtx();
    mock.stage.g.getTransform = () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 });
    mock.stage.worldRect = (r: any) =>
      typeof r === "object" ? { x: r.x, y: r.y, w: r.w, h: r.h } : { x: r, y: 0, w: 0, h: 0 };
    const c: any = {
      stage: mock.stage,
      t,
      globalTime: t,
      beat: { id, title: id, start: 0, end, events: {} },
      score: { fps: 24, duration: end, shots: [], cues: [], sounds: [] },
      performanceStates: [],
      actingProfiles: {},
      clean: false,
    };
    return { mock, c };
  };

  const assertNoPairOverlap = (c: any, label: string, skipPairs: Array<[string, string]> = []) => {
    const boxes = ol.getFrameNarrativeOverlayBoxes(c);
    const shouldSkip = (a: any, b: any) =>
      skipPairs.some(([p1, p2]) => (a.kind === p1 && b.kind === p2) || (a.kind === p2 && b.kind === p1));
    for (let i = 0; i < boxes.length; i++) {
      for (let j = i + 1; j < boxes.length; j++) {
        const a = boxes[i];
        const b = boxes[j];
        if (shouldSkip(a, b)) continue;
        const area = ol.overlapArea(a, b);
        assert.equal(
          area,
          0,
          `${label}: unexpected overlap (${area.toFixed(1)}px²) between ${a.kind}:${a.id ?? a.text} [${a.x1.toFixed(1)},${a.y1.toFixed(1)},${a.x2.toFixed(1)},${a.y2.toFixed(1)}] and ${b.kind}:${b.id ?? b.text} [${b.x1.toFixed(1)},${b.y1.toFixed(1)},${b.x2.toFixed(1)},${b.y2.toFixed(1)}]`,
        );
      }
    }
  };

  // 1. Two & three puppets speaking simultaneously with colliding explicit sides + metric placard + fxBadges
  {
    const { c } = makeShotCtx("S_bubbles_2", 1.2);
    td.drawStoryPuppetTheatreStage(c, {
      backdropTheme: "european_palace_court",
      evidenceMetric: "1789年",
      metricLabel: "关键节点",
      actors: [
        {
          id: "a0",
          archetype: "aristocrat_dandy",
          x: 470,
          y: 462,
          facing: "right",
          mood: "smug",
          action: "talk",
          speechBubble: { text: "再浇半瓶浓麝香！", side: "right", style: "shout", at: 0.2, duration: 4 },
          label: "凡尔赛贵族",
        },
        {
          id: "a1",
          archetype: "traveler_explorer",
          x: 810,
          y: 462,
          facing: "left",
          mood: "shocked",
          action: "argue",
          speechBubble: { text: "鼻子快要工伤了！", side: "left", style: "speech", at: 0.2, duration: 4 },
          label: "现代穿越客",
        },
      ],
      fxBadges: [{ kind: "shock_bolts", anchorActorId: "a1", at: 0.3 }],
    });
    assertNoPairOverlap(c, "dual_puppet_bubbles");
    const bubbles = ol.getOverlayBoxes(c, ["bubble"]);
    assert.equal(bubbles.length, 2);
    for (const b of bubbles) {
      assert.ok(b.x1 >= 160 && b.x2 <= 1120 && b.y1 >= 113 && b.y2 <= 495, `bubble out of theatre bounds: ${JSON.stringify(b)}`);
    }
  }
  {
    const { c } = makeShotCtx("S_bubbles_3", 1.2);
    td.drawStoryPuppetTheatreStage(c, {
      backdropTheme: "harbor_bazaar",
      evidenceMetric: "300%",
      actors: [
        { id: "p0", archetype: "merchant_trader", x: 400, y: 462, facing: "right", mood: "smug", action: "talk", speechBubble: { text: "这批丝绸全涨价", side: "right", at: 0.1, duration: 4 } },
        { id: "p1", archetype: "customs_clerk", x: 640, y: 462, facing: "left", mood: "annoyed", action: "argue", speechBubble: { text: "关税先交清再走", at: 0.1, duration: 4 } },
        { id: "p2", archetype: "traveler_explorer", x: 880, y: 462, facing: "left", mood: "shocked", action: "panic_wave", speechBubble: { text: "钱包当场阵亡了", side: "left", at: 0.1, duration: 4 } },
      ],
    });
    assertNoPairOverlap(c, "triple_puppet_bubbles");
  }

  // 2. Dense vector callout pins (facing inward, near-coincident, stamp + metric)
  {
    const { c } = makeShotCtx("S_callouts", 2.5);
    td.drawIllustratedStoryStage(c, {
      assetId: "missing_plate",
      fallbackTheme: "artisan_workshop_guild",
      stampText: "绝密配方",
      evidenceMetric: "3000-5000米",
      metricLabel: "对流层风暴带",
      callouts: [
        { xRatio: 0.35, yRatio: 0.50, label: "假发手套全浸浓麝香", at: 0.1 },
        { xRatio: 0.62, yRatio: 0.50, label: "侍从提桶泼洒橙花水", at: 0.2 },
        { xRatio: 0.50, yRatio: 0.51, label: "第三处密集批注点", at: 0.3 },
      ],
    });
    assertNoPairOverlap(c, "dense_callouts");
    assert.equal(ol.getOverlayBoxes(c, ["callout"]).length, 3);
  }

  // 3. Dense 5-node map route with year labels, title, subtitle & bottom-right compass
  {
    const { c } = makeShotCtx("S_map_dense", 7.0, 8.0);
    td.drawStoryMapRoute(c, {
      title: "跨洋卫生技术接力图谱",
      subtitle: "格拉斯皮革作坊 → 鲜花萃取工坊 → 凡尔赛王宫",
      nodes: [
        { id: "n0", label: "苏格兰", xRatio: 0.24, yRatio: 0.42, year: "1775年" },
        { id: "n1", label: "曼彻斯特", xRatio: 0.29, yRatio: 0.48, year: "1842年" },
        { id: "n2", label: "伦敦莎翁剧场", xRatio: 0.46, yRatio: 0.72, year: "1858年" },
        { id: "n3", label: "凡尔赛红底鞋", xRatio: 0.58, yRatio: 0.70, year: "1870年" },
        { id: "n4", label: "终点站", xRatio: 0.88, yRatio: 0.78, year: "1908年" },
      ],
    });
    assertNoPairOverlap(c, "dense_map_route");
    assert.equal(ol.getOverlayBoxes(c, ["map_tag"]).length, 5);
  }

  // 4. Chapter scroll interlude dodges storyteller_desk_closeup host puppet completely
  {
    const { c } = makeShotCtx("S_scroll_dodge", 1.5);
    td.registerShotLayoutFrame(c, "storyteller_desk_closeup");
    td.drawChapterScrollInterlude(c, {
      chapterLabel: "第一回",
      title: "风雪夜医院铁门悬案",
      subtitle: "维也纳产房里的死亡双手迷案",
      sealText: "开讲",
    });
    const hostBoxes = ol.getOverlayBoxes(c, ["puppet"]);
    const scrollBoxes = ol.getOverlayBoxes(c, ["headline"]);
    assert.equal(hostBoxes.length, 1);
    assert.equal(scrollBoxes.length, 1);
    assert.ok(
      scrollBoxes[0].x1 >= hostBoxes[0].x2 + 8,
      `scroll left roller (${scrollBoxes[0].x1}) must clear host right edge (${hostBoxes[0].x2})`,
    );
  }

  // 5. Narrative point card: 6-char stamp + 2-line long headline
  {
    const { c } = makeShotCtx("S_point_card", 1.5);
    td.drawNarrativePointCard(c, {
      stampText: "致命第二步",
      headline: "凡勃伦点破第二重密码：穿沾灰就废的白裙才叫阔",
      subnote: "本回看点",
    });
    assertNoPairOverlap(c, "narrative_point_card_stamp_vs_headline");
  }

  // 6. Artifact ledger board: 6 long rows + stamp + footer + speaking side actor
  {
    const { c } = makeShotCtx("S_ledger", 4.0);
    td.drawArtifactLedgerBoard(c, {
      variant: "ledger",
      title: "皇家特许税率与亏空总账",
      subtitle: "1719–1720 真实档案",
      stampText: "彻底崩盘",
      footerNote: "注：全部数据摘自历史档案馆原始台账记录",
      rows: [
        { label: "第一笔皇家特许海外专卖权估值", value: "九千五百万银币", highlight: true },
        { label: "第二笔普通市民排队认购凭证", value: "八千两百万里弗尔" },
        { label: "第三笔皇室金库储备实际库存", value: "不足三百万里弗尔" },
        { label: "第四笔海外港口运输损耗摊销", value: "一千四百万里弗尔" },
        { label: "第五笔纸币超发印刷与发行成本", value: "三亿两千万里弗尔", strike: true },
        { label: "第六笔最终清算兑付比率惨状", value: "不足千分之三", highlight: true },
      ],
      sideActor: {
        id: "ledger_clerk",
        archetype: "customs_clerk",
        x: 0,
        y: 0,
        facing: "left",
        mood: "panicked",
        action: "panic_wave",
        speechBubble: { text: "账本彻底对不上！", side: "left", at: 0.2, duration: 5 },
      },
    });
    assertNoPairOverlap(c, "artifact_ledger_full");
  }

  // 7. Split contrast stage: speaking actors on both halves + badges + VS medallion
  {
    const { c } = makeShotCtx("S_split", 2.5);
    td.drawSplitContrastStage(c, {
      vsBadge: "换代",
      revealRightAt: 0.5,
      left: {
        header: "路易十四旧风尚",
        caption: "滴水不沾靠浓重麝香硬压",
        badge: "老古董",
        actor: {
          id: "split_l",
          archetype: "aristocrat_dandy",
          x: 0,
          y: 0,
          facing: "right",
          mood: "smug",
          action: "talk",
          speechBubble: { text: "洗澡会打开毛孔！", side: "right", at: 0.1, duration: 5 },
        },
      },
      right: {
        header: "拿破仑新派潮流",
        caption: "天天热水浴缸配柑橘古龙水",
        badge: "清爽体面",
        actor: {
          id: "split_r",
          archetype: "traveler_explorer",
          x: 0,
          y: 0,
          facing: "left",
          mood: "happy",
          action: "point",
          speechBubble: { text: "每天澡堂真舒坦！", side: "left", at: 0.1, duration: 5 },
        },
      },
    });
    assertNoPairOverlap(c, "split_contrast_stage");
    const bubbles = ol.getOverlayBoxes(c, ["bubble"]);
    assert.equal(bubbles.length, 2);
    const leftB = bubbles.find((b: any) => b.id === "bubble:split_l");
    const rightB = bubbles.find((b: any) => b.id === "bubble:split_r");
    assert.ok(leftB && leftB.x1 >= 168 && leftB.x2 <= 632, `left split bubble crossed seam: ${JSON.stringify(leftB)}`);
    assert.ok(rightB && rightB.x1 >= 648 && rightB.x2 <= 1112, `right split bubble crossed seam: ${JSON.stringify(rightB)}`);
  }
});
