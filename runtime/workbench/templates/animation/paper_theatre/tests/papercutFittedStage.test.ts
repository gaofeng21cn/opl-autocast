import assert from 'node:assert/strict';
import test from 'node:test';
import {
  drawAdaptiveRevealOrCompare,
  drawAspectMatchedReveal,
  drawFittedChecklistCard,
  drawFittedPillTag,
  drawFittedStageHeading,
  drawFittedStageNote,
  fitCanvasFontSize,
} from '../src/kit/papercutStage.ts';
import type { ShotContext } from '../src/kit/types.ts';

function createMockContext(opts: { t?: number; clean?: boolean; images?: Record<string, { width: number; height: number }> } = {}) {
  let currentFont = '760 28px sans-serif';
  const texts: Array<{ text: string; x: number; y: number; size: number; color: string }> = [];
  const papers: Array<{ x: number; y: number; w: number; h: number }> = [];
  const bounds: Array<{ x: number; y: number; w: number; h: number; name?: string }> = [];
  const drawnImages: Array<{ img: unknown; w: number; h: number }> = [];

  const make2d = () => ({
    get font() {
      return currentFont;
    },
    set font(v: string) {
      currentFont = v;
    },
    fillStyle: '',
    strokeStyle: '',
    shadowColor: '',
    shadowBlur: 0,
    shadowOffsetX: 0,
    shadowOffsetY: 0,
    lineWidth: 1,
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    save() {},
    restore() {},
    translate(_x: number, _y: number) {},
    beginPath() {},
    arc() {},
    ellipse() {},
    fill() {},
    stroke() {},
    clearRect() {},
    drawImage(img: unknown, _x: number, _y: number, w = 0, h = 0) {
      drawnImages.push({ img, w, h });
    },
    measureText(s: string) {
      const m = /(\d+(?:\.\d+)?)px/.exec(currentFont);
      const px = m ? Number(m[1]) : 28;
      let units = 0;
      for (const ch of s) {
        units += ch.charCodeAt(0) > 127 ? 0.96 : 0.56;
      }
      return { width: units * px } as TextMetrics;
    },
  });

  const g = make2d() as unknown as CanvasRenderingContext2D;
  const stage = {
    g,
    width: 1280,
    height: 720,
    tracking: true,
    images: (opts.images ?? {}) as unknown as Record<string, HTMLImageElement>,
    text(text: string, x: number, y: number, size: number, color: string) {
      texts.push({ text, x, y, size, color });
    },
    paper(spec: { x: number; y: number; w: number; h: number }) {
      papers.push(spec);
    },
    shadow(_lift: number) {},
    bounds(rect: { x: number; y: number; w: number; h: number; name?: string }) {
      bounds.push(rect);
    },
  };

  const ctx = {
    stage,
    t: opts.t ?? 1.2,
    clean: opts.clean ?? false,
    beat: { id: 'S01', start: 0, end: 8, events: {} },
  } as unknown as ShotContext;

  return { ctx, g, texts, papers, bounds, drawnImages, make2d };
}

test('fitCanvasFontSize and drawFittedStageHeading keep full 28-char titles clear of top-left badge', () => {
  const { ctx, g, texts } = createMockContext();
  const longHeading = '未破裂脑动脉瘤不等于脑癌：多数小于五毫米终身不破稳随访';
  const direct = fitCanvasFontSize(g, longHeading, 41, 940, { minSize: 26, weight: 800 });
  assert.equal(direct.fits, true);
  assert.ok(direct.width <= 940, `expected <=940px, got ${direct.width}`);
  assert.ok(direct.size >= 26 && direct.size < 41);

  const hRes = drawFittedStageHeading(ctx, longHeading, { dark: true });
  assert.equal(texts.length, 1);
  assert.equal(texts[0].text, longHeading, 'must never chop heading mid-word');
  assert.equal(texts[0].color, '#fff3d8');
  const leftEdge = texts[0].x - hRes.width / 2;
  assert.ok(leftEdge >= 146, `heading left edge ${leftEdge} must clear top-left badge x<146`);
});

test('drawFittedStageNote switches to high-contrast warm cream on dark mats and clamps y<=520', () => {
  const { ctx, texts } = createMockContext();
  const darkRes = drawFittedStageNote(ctx, '突发雷击样剧痛伴呕吐硬脖子立刻打120', 640, 560, { darkMat: true });
  const lightRes = drawFittedStageNote(ctx, '带着旧片按期复查最稳妥', 640, 490, { darkMat: false });
  assert.equal(darkRes.safeY, 520);
  assert.equal(darkRes.color, '#fff3d8');
  assert.equal(lightRes.color, '#163f3a');
  assert.equal(texts[0].color, '#fff3d8');
  assert.equal(texts[1].color, '#163f3a');
});

test('drawFittedPillTag and drawFittedChecklistCard shrink long 30-char rules strictly inside card width', () => {
  const { ctx, papers, texts } = createMockContext();
  const ruleText = '把24小时家庭血压稳压在130/80以下并彻底戒烟避开用力屏气';
  const pill = drawFittedPillTag(ctx, ruleText, 920, 260, 420);
  assert.ok(pill);
  assert.ok(pill.width <= 576, `right-column pill width ${pill.width} must stay <=576`);
  assert.ok(pill.fontSize < 25 && pill.fontSize >= 17);
  assert.ok(papers[0].w <= 576);

  const card = drawFittedChecklistCard(ctx, '1', ruleText, 930, 360, 440);
  assert.ok(card);
  assert.ok(card.width <= 568, `right-column checklist width ${card.width} must stay <=568`);
  assert.equal(texts[texts.length - 1].text, ruleText);
});

test('drawAspectMatchedReveal blends 768x768 and 860x860 1:1 WebPs while rejecting incompatible aspect ratios', () => {
  const { ctx, bounds, drawnImages, make2d } = createMockContext({
    t: 1.5,
    images: {
      brain_normal: { width: 768, height: 768 },
      brain_aneurysm: { width: 860, height: 860 },
      wide_banner: { width: 1200, height: 600 },
    },
  });
  const createSurface = (_w: number, _h: number) => ({
    canvas: { width: _w, height: _h } as unknown as CanvasImageSource,
    ctx: make2d() as unknown as CanvasRenderingContext2D,
  });

  const res = drawAspectMatchedReveal(ctx, 'brain_normal', 'brain_aneurysm', 390, 300, 310, 0.8, {
    createSurface,
  });
  assert.equal(res.mode, 'reveal');
  assert.equal(res.targetW, 860);
  assert.equal(res.targetH, 860);
  assert.equal(bounds.length, 1);
  assert.ok(drawnImages.some((d) => d.w === 860 && d.h === 860));

  assert.throws(
    () =>
      drawAspectMatchedReveal(ctx, 'brain_normal', 'wide_banner', 390, 300, 310, 0.8, {
        createSurface,
      }),
    /叠化外框宽高比不一致/,
  );
});

test('drawAdaptiveRevealOrCompare lays out mismatched aspect-ratio pairs side by side without stretching', () => {
  const { ctx, bounds, drawnImages } = createMockContext({
    t: 1.4,
    images: {
      ear_clear: { width: 768, height: 768 },
      eardrum_perf: { width: 1200, height: 800 },
    },
  });

  const res = drawAdaptiveRevealOrCompare(ctx, 'ear_clear', 'eardrum_perf', 490, 340, 300, 0.5);
  assert.equal(res.mode, 'side_by_side');
  assert.equal(bounds.length, 2, 'must register stage bounds for both side-by-side assets');
  assert.equal(bounds[0].name, 'ear_clear');
  assert.equal(bounds[1].name, 'eardrum_perf');
  assert.ok(Math.abs(bounds[0].w / bounds[0].h - 1.0) < 1e-6, 'ear_clear aspect preserved');
  assert.ok(Math.abs(bounds[1].w / bounds[1].h - 1.5) < 1e-6, 'eardrum_perf aspect preserved');
  assert.ok(bounds[0].x + bounds[0].w < bounds[1].x, 'side-by-side assets must not overlap');
  assert.ok(bounds[0].y + bounds[0].h <= 454.5 && bounds[1].y + bounds[1].h <= 454.5);
  assert.equal(drawnImages.length, 2);
});

test('drawFittedChecklistCard and drawFittedPillTag wrap long English cards into 2 balanced word-boundary lines and clamp x<=1198', () => {
  const { ctx, papers, texts } = createMockContext();
  const longEnglish = 'Early non-contrast head CT misses over 50% of posterior fossa strokes in acute vertigo';
  const card = drawFittedChecklistCard(ctx, '01', longEnglish, 980, 320, 430);
  assert.ok(card);
  const paperRect = papers[papers.length - 1];
  const rightEdge = paperRect.x + paperRect.w / 2;
  assert.ok(rightEdge <= 1198.5, `card right edge ${rightEdge} must clamp inside x<=1198`);
  assert.ok(paperRect.h >= 76, `2-line wrapped card height ${paperRect.h} must expand >=76`);
  assert.ok(texts.length >= 3, 'badge + 2 wrapped text lines expected');

  const rightColPill = drawFittedPillTag(ctx, 'Osteria: Casual Wine & Simple Daily Plates', 1030, 430, 460);
  assert.ok(rightColPill);
  const pillRect = papers[papers.length - 1];
  assert.ok(pillRect.w <= 396, `3-column right pill width ${pillRect.w} at x>=970 must cap <=396`);
  assert.ok(pillRect.x + pillRect.w / 2 <= 1198.5, 'right pill must never overflow inner mat border');
});
