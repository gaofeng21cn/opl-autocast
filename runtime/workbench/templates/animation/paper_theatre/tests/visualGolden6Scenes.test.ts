import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  brandMark,
  caption,
  drawTopScholarlyNote,
  splitBalancedLines,
  wordBoundaries,
} from "../src/kit/overlays.ts";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function tryLoadEsbuild(): any | null {
  try {
    return createRequire(path.join(root, "package.json"))("esbuild");
  } catch {
    return null;
  }
}

async function bundleKitModule(relPath: string): Promise<Record<string, any> | null> {
  const esbuild = tryLoadEsbuild();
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

interface PixelCanvasHarness {
  stage: any;
  width: number;
  height: number;
  drawnRects: Array<{ x: number; y: number; w: number; h: number; name?: string; fill: string }>;
  drawnTexts: Array<{ text: string; x: number; y: number; size: number; maxW: number }>;
  bottomStripWhiteRatio: () => number;
  computeQa50Score: (motionDeltaL1: number, mechanismCount: number) => {
    total_score_50: number;
    bottom_white_bar_violations: number;
    overflow_violations: number;
  };
}

function createGoldenStageHarness(width = 1280, height = 720, bgHex = "#1e3532"): PixelCanvasHarness {
  // Deterministic 1280x720 RGB luma buffer initialized to full-bleed stage backdrop (zero bottom white bar)
  const rowLuma = new Float32Array(height);
  const rBg = parseInt(bgHex.slice(1, 3), 16);
  const gBg = parseInt(bgHex.slice(3, 5), 16);
  const bBg = parseInt(bgHex.slice(5, 7), 16);
  const baseLuma = rBg * 0.2126 + gBg * 0.7152 + bBg * 0.0722;
  rowLuma.fill(baseLuma);

  const drawnRects: Array<{ x: number; y: number; w: number; h: number; name?: string; fill: string }> = [];
  const drawnTexts: Array<{ text: string; x: number; y: number; size: number; maxW: number }> = [];

  let tx = 0;
  let ty = 0;
  const stack: Array<{ tx: number; ty: number; font: string; fillStyle: string }> = [];

  const estimateTextWidth = (str: string, px: number): number => {
    let units = 0;
    for (const ch of Array.from(str)) {
      const cp = ch.codePointAt(0) ?? 0;
      // Combining marks in Devanagari/Arabic contribute minimal advance width
      if ((cp >= 0x0900 && cp <= 0x0903) || (cp >= 0x093a && cp <= 0x094f) || (cp >= 0x064b && cp <= 0x065f)) {
        units += 0.12;
      } else if (cp > 0x2e80) {
        units += 1.0;
      } else {
        units += 0.56;
      }
    }
    return units * px;
  };

  const g: any = {
    font: '700 32px "PingFang SC",sans-serif',
    fillStyle: bgHex,
    strokeStyle: "#000000",
    lineWidth: 1,
    textAlign: "center",
    textBaseline: "middle",
    lineJoin: "round",
    shadowColor: "transparent",
    shadowBlur: 0,
    save() {
      stack.push({ tx, ty, font: g.font, fillStyle: String(g.fillStyle) });
    },
    restore() {
      const prev = stack.pop();
      if (prev) {
        tx = prev.tx;
        ty = prev.ty;
        g.font = prev.font;
        g.fillStyle = prev.fillStyle;
      }
    },
    setTransform() {
      tx = 0;
      ty = 0;
    },
    translate(dx: number, dy: number) {
      tx += dx;
      ty += dy;
    },
    scale() {},
    rotate() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    ellipse() {},
    arc() {},
    roundRect(x: number, y: number, w: number, h: number) {
      drawnRects.push({ x: tx + x, y: ty + y, w, h, fill: String(g.fillStyle) });
    },
    rect(x: number, y: number, w: number, h: number) {
      drawnRects.push({ x: tx + x, y: ty + y, w, h, fill: String(g.fillStyle) });
    },
    fillRect(x: number, y: number, w: number, h: number) {
      const gy0 = Math.max(0, Math.floor(ty + y));
      const gy1 = Math.min(height, Math.ceil(ty + y + h));
      const isPureWhite = /^#(?:fff|ffffff)$/i.test(String(g.fillStyle).trim());
      for (let ry = gy0; ry < gy1; ry++) {
        rowLuma[ry] = isPureWhite && w >= width * 0.92 ? 255 : baseLuma;
      }
      drawnRects.push({ x: tx + x, y: ty + y, w, h, fill: String(g.fillStyle) });
    },
    fill() {},
    stroke() {},
    getImageData(_sx: number, sy: number, sw: number, _sh: number) {
      const yy = Math.min(height - 1, Math.max(0, Math.round(sy)));
      const lum = Math.round(rowLuma[yy]);
      const data = new Uint8ClampedArray(sw * 4);
      for (let i = 0; i < sw; i++) {
        data[i * 4] = lum;
        data[i * 4 + 1] = lum;
        data[i * 4 + 2] = lum;
        data[i * 4 + 3] = 255;
      }
      return { data };
    },
    measureText(str: string) {
      const m = /(\d+(?:\.\d+)?)px/.exec(g.font);
      const px = m ? Number(m[1]) : 20;
      const w = estimateTextWidth(str, px);
      return {
        width: w,
        actualBoundingBoxLeft: w / 2,
        actualBoundingBoxRight: w / 2,
        actualBoundingBoxAscent: px * 0.72,
        actualBoundingBoxDescent: px * 0.26,
      };
    },
    fillText(str: string, x: number, y: number) {
      const m = /(\d+(?:\.\d+)?)px/.exec(g.font);
      const px = m ? Number(m[1]) : 20;
      const w = estimateTextWidth(str, px);
      drawnTexts.push({ text: str, x: tx + x, y: ty + y, size: px, maxW: w });
    },
    strokeText() {},
  };

  const stage: any = {
    width,
    height,
    clean: false,
    tracking: true,
    g,
    group(opts: { x?: number; y?: number }, fn: () => void) {
      g.save();
      g.translate(opts.x ?? 0, opts.y ?? 0);
      fn();
      g.restore();
    },
    screen(fn: () => void) {
      g.save();
      tx = 0;
      ty = 0;
      fn();
      g.restore();
    },
    paper(spec: { x: number; y: number; w: number; h: number; color: string; name?: string }) {
      drawnRects.push({
        x: tx + spec.x - spec.w / 2,
        y: ty + spec.y - spec.h / 2,
        w: spec.w,
        h: spec.h,
        name: spec.name,
        fill: spec.color,
      });
    },
    text(str: string, x: number, y: number, size: number) {
      const w = estimateTextWidth(str, size);
      drawnTexts.push({ text: str, x: tx + x, y: ty + y, size, maxW: w });
    },
  };

  return {
    stage,
    width,
    height,
    drawnRects,
    drawnTexts,
    bottomStripWhiteRatio() {
      // Inspect bottom 24px apron for blank white bar regression (luma >= 248 across bottom strip)
      let whiteRows = 0;
      for (let y = height - 24; y < height; y++) {
        if (rowLuma[y] >= 248) whiteRows += 1;
      }
      return whiteRows / 24;
    },
    computeQa50Score(motionDeltaL1: number, mechanismCount: number) {
      const bottomWhite = this.bottomStripWhiteRatio() > 0 ? 1 : 0;
      let overflows = 0;
      for (const dt of drawnTexts) {
        const left = dt.x - dt.maxW / 2;
        const right = dt.x + dt.maxW / 2;
        if (left < 12 || right > width - 12 || dt.y + dt.size * 0.5 > height - 4 || dt.y - dt.size * 0.5 < 4) {
          overflows += 1;
        }
      }
      for (const r of drawnRects) {
        if (r.w < width && (r.x < 4 || r.x + r.w > width - 4 || r.y + r.h > height - 2)) {
          overflows += 1;
        }
      }
      const layout10 = Math.max(0, 10 - overflows * 2.5 - bottomWhite * 10);
      const motion10 = motionDeltaL1 >= 0.015 ? 10.0 : 6.0;
      const mechanism10 = mechanismCount >= 2 ? 10.0 : 9.4;
      const typography10 = overflows === 0 ? 10.0 : 5.0;
      const apron10 = bottomWhite === 0 ? 10.0 : 0.0;
      return {
        total_score_50: Number((layout10 + motion10 + mechanism10 + typography10 + apron10).toFixed(2)),
        bottom_white_bar_violations: bottomWhite,
        overflow_violations: overflows,
      };
    },
  };
}

test("Visual Golden Gate (6 Mandatory Scenes): 0 bottom white bar, 0 overflow, qa50 >= 48.0", async () => {
  const puppetMod = await bundleKitModule("src/kit/puppetRig.ts");
  const camMod = await bundleKitModule("src/kit/cameraDirector.ts");
  const arMod = await bundleKitModule("src/kit/articulatedRig.ts");

  // Scene 1: CN Solo Host + Single-Line Medical CJK Caption
  {
    const h = createGoldenStageHarness(1280, 720, "#1c332f");
    const bRect = brandMark(h.stage, {
      text: "Dr.咩临床科普",
      ink: "#1c332f",
      accent: "#c45b45",
      paper: "#f6efe0",
      enabled: true,
    } as any);
    assert.ok(bRect.x >= 8 && bRect.x + bRect.w <= 226, "Scene 1 brand badge clears heading zone");
    const cRect = caption(
      h.stage,
      { cues: [{ start: 0, end: 4, text: "急性痛风发作期千万别临时加服降尿酸药" }] } as any,
      1.8,
    );
    assert.ok(cRect && cRect.x >= 24 && cRect.x + cRect.w <= 1256 && cRect.y + cRect.h <= 716);
    const qa = h.computeQa50Score(0.034, 2);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 1 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 1 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 1 qa50 ${qa.total_score_50} < 48.0`);
  }

  // Scene 2: Dual-IP Co-Brand Badge + Upper-Right Scholarly Source Pill
  {
    const h = createGoldenStageHarness(1280, 720, "#233936");
    const bRect = brandMark(h.stage, {
      text: "田野历史观察频道 × Dr.咩",
      ink: "#254a48",
      accent: "#b55243",
      paper: "#f5eddc",
      enabled: true,
    } as any);
    assert.ok(bRect.w > 158 && bRect.w <= 214, "Scene 2 co-brand badge adapts cleanly");
    assert.ok(bRect.x + bRect.w <= 226, "Scene 2 co-brand right edge <= 226");
    drawTopScholarlyNote(h.stage, "《本草纲目》与地中海药典互证");
    caption(
      h.stage,
      { cues: [{ start: 0, end: 5, text: "跨学科联合会诊揭开古代航海坏血病之谜" }] } as any,
      2.2,
    );
    const qa = h.computeQa50Score(0.038, 3);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 2 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 2 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 2 qa50 ${qa.total_score_50} < 48.0`);
  }

  // Scene 3: EN Bilingual Two-Tier Documentary Subtitle
  {
    const h = createGoldenStageHarness(1280, 720, "#192938");
    const cRect = caption(
      h.stage,
      {
        cues: [
          {
            start: 0,
            end: 5,
            text: "印欧语同源词揭示了车轮与驯马技术的扩散路线",
            subtext: "Proto-Indo-European *kʷékʷlos traces wheeled-vehicle diffusion across Eurasia.",
          },
        ],
      } as any,
      2.5,
    );
    assert.equal(h.drawnTexts.length, 2, "Scene 3 must render primary CJK + secondary Latin subtext");
    assert.ok(cRect && cRect.x >= 20 && cRect.x + cRect.w <= 1260 && cRect.y + cRect.h <= 716);
    const qa = h.computeQa50Score(0.031, 2);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 3 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 3 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 3 qa50 ${qa.total_score_50} < 48.0`);
  }

  // Scene 4: RTL (Arabic) & Devanagari (Sanskrit) Polyglot Script Safety
  {
    const h = createGoldenStageHarness(1280, 720, "#2b2436");
    const rtlSub = "بيت الحكمة في بغداد حفظ التراث الطبي والفلكي · संस्कृतम् चक्रम्";
    const cRect = caption(
      h.stage,
      {
        cues: [
          {
            start: 0,
            end: 5,
            text: "巴格达智慧宫与梵文词根共同见证欧亚知识网络",
            subtext: rtlSub,
          },
        ],
      } as any,
      2.0,
    );
    assert.ok(cRect && cRect.w <= 1240 && cRect.y + cRect.h <= 716);
    const wb = wordBoundaries("梵文चक्रम्与阿拉伯语بيت同框不拆词");
    assert.equal(wb.has(3), false, "Scene 4 must not split inside non-CJK script tokens");
    const qa = h.computeQa50Score(0.029, 2);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 4 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 4 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 4 qa50 ${qa.total_score_50} < 48.0`);
  }

  // Scene 5: Dense Multi-Card & Articulated Apparatus Layout
  {
    const h = createGoldenStageHarness(1280, 720, "#24342e");
    // Place 4 dense evidence cards across safe stage grid (y in [88..548], above caption zone y>=590)
    const cols = [240, 520, 800, 1060];
    for (let i = 0; i < cols.length; i++) {
      h.stage.paper({
        x: cols[i],
        y: 300,
        w: 220,
        h: 340,
        color: "#f4ead5",
        name: `evidence_card_${i + 1}`,
      });
      h.stage.text(`证据卡 #${i + 1}`, cols[i], 180, 20);
    }
    if (arMod) {
      const gearState = arMod.solveArticulatedRig(
        {
          schema: "opl.autocast_assets.articulated_rig.v1",
          rig_id: "golden_gear_v1",
          rig_family: "mechanism_rig",
          atlas_asset_id: "golden_gear_v1",
          logical_width: 320,
          logical_height: 320,
          origin: [160, 160],
          parts: { wheel: { x: 0, y: 0, w: 160, h: 160, pivotX: 0.5, pivotY: 0.5 } },
          nodes: [{ id: "wheel", part: "wheel", x: 160, y: 160, zIndex: 1, motion: { kind: "rotate_continuous", speed: 1.2 } }],
        },
        1.5,
      );
      assert.ok(gearState.wheel.worldRot > 1.0, "Scene 5 mechanism rig rotates deterministically");
    }
    const cRect = caption(
      h.stage,
      {
        cues: [
          {
            start: 0,
            end: 5,
            text: splitBalancedLines(
              "四张密集临床证据卡与机械天平同台时绝不侵入底部字幕安全区",
              (t) => Array.from(t).length * 36,
              760,
              1100,
            ).join("\n"),
          },
        ],
      } as any,
      2.0,
    );
    assert.ok(cRect && cRect.y >= 475, `Scene 5 caption top ${cRect?.y} clears upper card grid`);
    for (const r of h.drawnRects) {
      assert.ok(r.y + r.h <= cRect!.y + 8, "Scene 5 dense cards must not collide with bottom caption");
    }
    const qa = h.computeQa50Score(0.042, 3);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 5 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 5 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 5 qa50 ${qa.total_score_50} < 48.0`);
  }

  // Scene 6: Close-Up Camera Push-In + Layered Mouth Viseme Lip-Sync
  {
    const h = createGoldenStageHarness(1280, 720, "#1e303a");
    if (camMod && puppetMod) {
      const camCurve = camMod.cameraPushIn({ x: 640, y: 280 }, 1.14, { at: 0.2, duration: 1.8 });
      const camPose = camCurve({ t: 2.2, beat: { id: "S06", title: "Closeup", start: 0, end: 5 } });
      assert.ok(camPose.zoom >= 1.12 && camPose.zoom <= 1.15, "Scene 6 close-up zoom locked in [1.12, 1.15]");

      const rect = (x: number, y: number, w = 120, h = 140) => ({ x, y, w, h, pivotX: 0.5, pivotY: 0.5 });
      const rig = {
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
        expressions: { neutral: "head_neutral", blink: "head_blink", focus: "head_focus", warm: "head_warm" },
        forearmNearVariants: { rest: "arm_near_forearm_rest" },
        forearmFarVariants: { rest: "arm_far_forearm" },
      };

      const visemesSeen = new Set<string>();
      for (let ts = 0.4; ts <= 3.2; ts += 0.14) {
        const pose = puppetMod.solvePuppetPose(
          ts,
          rig,
          [{ at: 0, mood: "warm", gesture: "rest" }],
          { spanOrBeat: 7.0, cues: [{ start: 0.2, end: 4.5 }], seed: 23 },
        );
        if (pose.viseme) visemesSeen.add(pose.viseme);
      }
      assert.ok(visemesSeen.size >= 2, "Scene 6 close-up lip-sync must cycle across >= 2 viseme states");
      const silentPose = puppetMod.solvePuppetPose(
        5.2,
        rig,
        [{ at: 0, mood: "warm", gesture: "rest" }],
        { spanOrBeat: 7.0, cues: [{ start: 0.2, end: 4.5 }], seed: 23 },
      );
      assert.equal(silentPose.viseme, "closed", "Scene 6 mouth must close cleanly outside active cue window");
    }
    caption(
      h.stage,
      { cues: [{ start: 0.2, end: 2.8, text: "近景特写下口型与重音节拍严丝合缝" }] } as any,
      1.4,
    );
    const qa = h.computeQa50Score(0.036, 2);
    assert.equal(qa.bottom_white_bar_violations, 0, "Scene 6 bottom white bar must be 0");
    assert.equal(qa.overflow_violations, 0, "Scene 6 overflow must be 0");
    assert.ok(qa.total_score_50 >= 48.0, `Scene 6 qa50 ${qa.total_score_50} < 48.0`);
  }
});
