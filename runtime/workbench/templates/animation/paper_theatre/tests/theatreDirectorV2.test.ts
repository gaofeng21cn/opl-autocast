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
  const matrixCache = path.join(
    workspaceParent,
    "opl-ops-content-matrix/studios/general-science-video/.cache/node-deps",
  );
  try {
    for (const entry of fs.readdirSync(matrixCache)) {
      found.push(path.join(matrixCache, entry));
    }
  } catch {
    // optional sibling cache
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

test("cameraDirector provides 5 deterministic random-seek-safe choreography curves", async (t) => {
  const cam = await bundleKitEntry("src/kit/cameraDirector.ts");
  if (!cam) {
    t.skip("缺少 esbuild，跳过 cameraDirector 单测");
    return;
  }

  const fakeCtx = (ts: number) =>
    ({
      t: ts,
      beat: { id: "S01", title: "Test", start: 10, end: 18 },
    }) as any;

  const push = cam.cameraPushIn({ x: 720, y: 292 }, 1.12, { at: 0.4, duration: 2.2 });
  const c0 = push(fakeCtx(0.1));
  const cLate = push(fakeCtx(4.0));
  const cSeekBack = push(fakeCtx(0.1));
  assert.deepEqual(c0, cSeekBack, "cameraPushIn must be pure/random-seek deterministic");
  assert.ok(cLate.zoom > c0.zoom && cLate.zoom <= 1.15, "cameraPushIn zooms smoothly toward target");
  assert.ok(cLate.x > 640, "cameraPushIn pans toward target x=720");

  const rack = cam.cameraTwoPointRack({ x: 380, y: 290 }, { x: 890, y: 296 }, { rackAt: 2.0, zoom: 1.09 });
  assert.ok(rack(fakeCtx(0.5)).x < 500);
  assert.ok(rack(fakeCtx(4.2)).x > 800);

  const follow = cam.cameraPanFollow({ x: 360, y: 300 }, { x: 920, y: 300 }, { zoom: 1.07 });
  assert.ok(follow(fakeCtx(4.0)).x > follow(fakeCtx(0.5)).x);
});

test("puppetRig v2 supports Target IK pointing/gaze, stepping walk-on gait, and layered mouth visemes", async (t) => {
  const mod = await bundleKitEntry("src/kit/puppetRig.ts");
  if (!mod) {
    t.skip("缺少 esbuild，跳过 puppetRig v2 单测");
    return;
  }

  const rect = (x: number, y: number, w = 120, h = 140) => ({ x, y, w, h, pivotX: 0.5, pivotY: 0.5 });
  const hostRig = {
    version: 1,
    actorId: "host_papercut",
    imageId: "host_papercut_fullbody_v1",
    logicalWidth: 520,
    logicalHeight: 960,
    origin: [260, 920],
    sourceFacesRight: true,
    contentBounds: [40, 30, 480, 930],
    parts: {
      lower_body: { x: 0, y: 600, w: 200, h: 300, pivotX: 0.5, pivotY: 0.96 },
      torso: rect(0, 300, 220, 260),
      head_neutral: rect(240, 0, 200, 220),
      head_blink: rect(450, 0, 200, 220),
      head_focus: rect(660, 0, 200, 220),
      head_warm: rect(870, 0, 200, 220),
      arm_near_upper: rect(0, 0, 90, 150),
      arm_near_forearm_rest: rect(100, 0, 120, 150),
      arm_near_forearm_open: rect(100, 160, 130, 150),
      arm_near_forearm_point: rect(250, 240, 140, 150),
      arm_far_upper: rect(400, 240, 90, 150),
      arm_far_forearm: rect(510, 240, 120, 150),
    },
    joints: {
      lowerBody: { x: 260, y: 920, scale: 1 },
      torso: { x: 260, y: 620, scale: 1 },
      head: { x: 260, y: 360, scale: 1 },
      armNearUpper: { x: 210, y: 410, scale: 1 },
      armNearForearm: { x: 225, y: 520, scale: 1 },
      armFarUpper: { x: 315, y: 410, scale: 1 },
      armFarForearm: { x: 330, y: 520, scale: 1 },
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
      point_card: "arm_near_forearm_point",
    },
    forearmFarVariants: { rest: "arm_far_forearm" },
  };

  const highAim = mod.solvePuppetPose(
    1.2,
    hostRig,
    [{ at: 0, mood: "focus", gesture: "point_card", lookAt: { x: 760, y: 150 }, pointAt: { x: 760, y: 150 } }],
    {
      spanOrBeat: 7.0,
      placement: { actorX: 196, actorY: 466, width: 148, facing: "right" },
    },
  );
  const lowAim = mod.solvePuppetPose(
    1.2,
    hostRig,
    [{ at: 0, mood: "focus", gesture: "point_card", lookAt: { x: 760, y: 460 }, pointAt: { x: 760, y: 460 } }],
    {
      spanOrBeat: 7.0,
      placement: { actorX: 196, actorY: 466, width: 148, facing: "right" },
    },
  );
  assert.notEqual(
    Math.round(highAim.armNearUpperRot * 100),
    Math.round(lowAim.armNearUpperRot * 100),
    "IK pointing angle must adapt to stage target elevation",
  );
  assert.notEqual(
    Math.round(highAim.headRot * 100),
    Math.round(lowAim.headRot * 100),
    "IK gaze angle must track high vs low stage target",
  );

  const midWalk = mod.solvePuppetPose(
    0.45,
    hostRig,
    [{ at: 0, mood: "warm", gesture: "open_palm" }],
    {
      spanOrBeat: 7.0,
      walkProgress: { active: true, u: 0.45, distancePx: 120 },
    },
  );
  assert.ok(midWalk.strideLift01 > 0.15, "mid-stride walk should lift lower body");
  assert.ok(midWalk.lowerBodyY < -1.5, "lowerBodyY rises during step arc");

  let sawOverlayOpen = false;
  for (let ts = 0.5; ts <= 2.4; ts += 0.16) {
    const p = mod.solvePuppetPose(
      ts,
      hostRig,
      [{ at: 0, mood: "warm", gesture: "open_palm" }],
      { spanOrBeat: 7.0, cues: [{ start: 0.2, end: 4.5 }], seed: 23 },
    );
    if (p.viseme && p.viseme !== "closed") {
      sawOverlayOpen = sawOverlayOpen || p.drawOverlayViseme;
      assert.equal(p.headPart, "head_warm", "layered paper mouth viseme must preserve warm eye expression");
    }
  }
  assert.equal(sawOverlayOpen, true, "full-body host rig must emit active layered paper mouth visemes during speech cues");
});

test("articulatedRig solves multi-part counter-rotating gears, pendulums, and composable assemblies", async (t) => {
  const ar = await bundleKitEntry("src/kit/articulatedRig.ts");
  if (!ar) {
    t.skip("缺少 esbuild，跳过 articulatedRig 单测");
    return;
  }
  assert.equal(typeof ar.solveArticulatedRig, "function");
  assert.equal(typeof ar.drawArticulatedRig, "function");
  assert.equal(typeof ar.drawComposableAssembly, "function");

  const demoRig = {
    schema: "opl.autocast_assets.articulated_rig.v1",
    rig_id: "demo_gear_rig_v1",
    rig_family: "mechanism_rig",
    atlas_asset_id: "demo_gear_rig_v1",
    logical_width: 640,
    logical_height: 640,
    origin: [320, 320],
    parts: {
      frame: { x: 0, y: 0, w: 320, h: 320, pivotX: 0.5, pivotY: 0.5 },
      drive_gear: { x: 320, y: 0, w: 160, h: 160, pivotX: 0.5, pivotY: 0.5 },
      driven_gear: { x: 320, y: 160, w: 120, h: 120, pivotX: 0.5, pivotY: 0.5 },
    },
    nodes: [
      { id: "frame", part: "frame", x: 320, y: 320, zIndex: 0 },
      {
        id: "drive",
        parentId: "frame",
        part: "drive_gear",
        x: 260,
        y: 320,
        zIndex: 1,
        motion: { kind: "rotate_continuous", speed: 1.0 },
      },
      {
        id: "driven",
        parentId: "frame",
        part: "driven_gear",
        x: 380,
        y: 320,
        zIndex: 2,
        motion: { kind: "rotate_continuous", speed: -1.5 },
      },
    ],
  };

  const s0 = ar.solveArticulatedRig(demoRig, 0);
  const s2 = ar.solveArticulatedRig(demoRig, 2.0);
  const s0Repeat = ar.solveArticulatedRig(demoRig, 0);
  assert.deepEqual(s0, s0Repeat, "solveArticulatedRig must be pure/random-seek deterministic");
  assert.ok(s2.drive.worldRot > 1.5, "drive gear spins forward");
  assert.ok(s2.driven.worldRot < -2.5, "driven gear counter-rotates by exact negative speed ratio");
});

test("theatreDirector bundles cleanly with all 10 physical apparatuses and multi-zone blocking", async (t) => {
  const td = await bundleKitEntry("src/kit/theatreDirector.ts");
  if (!td) {
    t.skip("缺少 esbuild，跳过 theatreDirector 打包单测");
    return;
  }
  for (const fnName of [
    "actStagePuppet",
    "drawAnchoredObjectTag",
    "drawOpenChronicleCodex",
    "drawUnfoldingExpeditionMap",
    "drawArticulatedBalanceScale",
    "drawPeelingStrataCutaway",
    "drawMagnifyingLoupeInspection",
    "drawUnrollingChronologyScroll",
    "drawSplitWorldTornCompare",
    "drawCausalDominoWorkbench",
    "drawDetectiveEvidenceBoard",
    "drawKineticDialAndRevealStage",
  ]) {
    assert.equal(typeof td[fnName], "function", `missing exported apparatus: ${fnName}`);
  }
});
