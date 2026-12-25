import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function dependency(name: string) {
  for (const directory of [
    root,
    (process.env.OPL_AUTOCAST_ROOT || process.env.MED_AUTOCAST_WORKSPACE_ROOT),
    (process.env.OPL_AUTOCAST_ROOT || process.env.MED_AUTOCAST_WORKSPACE_ROOT) &&
      path.join((process.env.OPL_AUTOCAST_ROOT || process.env.MED_AUTOCAST_WORKSPACE_ROOT), "templates/animation/paper_theatre"),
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

async function loadStagingModule() {
  const esbuild = dependency("esbuild");
  if (!esbuild) return null;
  const bundle = await esbuild.build({
    entryPoints: [path.join(root, "src/kit/staging.ts")],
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

function makeFakeStage() {
  const ellipses: any[] = [];
  const groups: any[] = [];
  let saveDepth = 0;
  const g: any = {
    fillStyle: "",
    save: () => {
      saveDepth++;
    },
    restore: () => {
      saveDepth--;
    },
    beginPath: () => {},
    ellipse: (x: number, y: number, rx: number, ry: number) => {
      ellipses.push({ x, y, rx, ry, fillStyle: g.fillStyle });
    },
    fill: () => {},
  };
  const stage: any = {
    width: 1280,
    height: 720,
    g,
    group: (pose: any, draw: () => void) => {
      groups.push(pose);
      draw();
    },
  };
  return { stage, ellipses, groups, getSaveDepth: () => saveDepth };
}

test("contactShadow skips zero lift/opacity and preserves canvas save/restore stack", async (t) => {
  const staging = await loadStagingModule();
  if (!staging) {
    t.skip("缺少 esbuild，跳过 staging 打包单测");
    return;
  }
  const { stage, ellipses, getSaveDepth } = makeFakeStage();
  staging.contactShadow(stage, 400, 300, 100, 18, 0.01, 1);
  staging.contactShadow(stage, 400, 300, 100, 18, 0.8, 0.01);
  assert.equal(ellipses.length, 0);

  staging.contactShadow(stage, 400, 300, 100, 18, 0.5, 0.9);
  assert.equal(ellipses.length, 1);
  assert.equal(getSaveDepth(), 0);
  assert.ok(ellipses[0].rx > 72 && ellipses[0].rx < 100);
});

test("landGroup renders dynamic lift/shadow, stays deterministic across reverse seeks, and settles at pose11", async (t) => {
  const staging = await loadStagingModule();
  if (!staging) {
    t.skip("缺少 esbuild，跳过 staging 打包单测");
    return;
  }
  const from = { x: 200, y: 280, rotation: -0.06, scale: 0.9, opacity: 0.2 };
  const to = { x: 420, y: 260, rotation: 0, scale: 1, opacity: 1 };
  const sample = (time: number) => {
    const state = makeFakeStage();
    const lifts: number[] = [];
    staging.landGroup(
      state.stage,
      time,
      1.0,
      from,
      to,
      { lift: 28, settleWindow: 0.55, breatheSeed: 9, shotSpan: 8.0, shadowW: 120 },
      (lift: number) => lifts.push(lift),
    );
    return { ...state, lifts };
  };

  const mid1 = sample(1.275);
  sample(7.5);
  sample(0.2);
  const mid2 = sample(1.275);
  assert.deepEqual(mid1.groups, mid2.groups);
  assert.deepEqual(mid1.ellipses, mid2.ellipses);
  assert.ok(mid1.ellipses.length === 1, "mid-flight must cast a tabletop contact shadow");
  assert.ok(mid1.lifts[0] > 10, "mid-flight must lift drawn elevation");

  // Tail at 15/16 of 8.0s = 7.5s must settle completely with zero residual breath or lift
  const tail = sample((8.0 * 15) / 16);
  assert.equal(tail.ellipses.length, 0);
  assert.ok(Math.abs(tail.groups[0].x - to.x) < 1e-4);
  assert.ok(Math.abs(tail.groups[0].y - to.y) < 1e-4);
  assert.ok(Math.abs(tail.groups[0].rotation - to.rotation) < 1e-6);
  assert.equal(tail.lifts[0], 2);
});
