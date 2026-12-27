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
