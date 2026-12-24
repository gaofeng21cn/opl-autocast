import assert from "node:assert/strict";
import test from "node:test";
import { brandMark, caption, drawTopScholarlyNote, registerProtectedTerms, splitBalancedLines, wordBoundaries } from "../src/kit/overlays.ts";

test("wordBoundaries protects compound Chinese medical terms and ASCII tokens", () => {
  const line = "回家每天坚持自主盆底肌训练才是真正省钱管用的一线主力";
  const bounds = wordBoundaries(line);
  // "才是" (index 13..15) must never allow split between 才 (13) and 是 (14)
  assert.equal(bounds.has(14), false, "must not break inside 才是");
  const lines = splitBalancedLines(line, (s) => s.length * 38, 720, 820);
  assert.equal(lines.length, 2);
  for (const part of lines) {
    assert.equal(part.endsWith("才"), false, `bad break in: ${JSON.stringify(lines)}`);
  }
});

test("splitBalancedLines keeps 骨盆, 骨盆韧带, 维生素D and 抗组胺药 intact", () => {
  const samples = [
    "怀孕时身体分泌松弛素让骨盆韧带微微变软为分娩开路",
    "就算抽血查出特异性免疫球蛋白E加号也不盲戒",
    "每天规律吃抗组胺药并补充维生素D三随餐服用",
  ];
  for (const raw of samples) {
    const lines = splitBalancedLines(raw, (s) => s.length * 38, 620, 800);
    assert.equal(lines.length, 2, `expected 2 lines for ${raw}`);
    const joined = lines.join("\n");
    for (const term of ["骨盆韧带", "骨盆", "免疫球蛋白", "抗组胺药", "维生素D"]) {
      if (raw.includes(term)) {
        assert.equal(joined.includes(term), true, `${term} was split across lines: ${joined}`);
      }
    }
  }
});

test("splitBalancedLines keeps guillemet titles and custom registered proper nouns intact", () => {
  registerProtectedTerms(["阿佩尔密封罐"]);
  const measure = (s: string) => Array.from(s).length * 36;
  const lines = splitBalancedLines("赫西俄德在《神谱》中记载了克诺索斯与阿佩尔密封罐的演变", measure, 360, 460);
  const joined = lines.join("\n");
  for (const term of ["《神谱》", "克诺索斯", "阿佩尔密封罐"]) {
    assert.equal(lines.some((l) => l.includes(term)), true, `${term} was split: ${joined}`);
  }
  const calls: string[] = [];
  const fakeStage: any = {
    clean: false,
    g: {
      save() {}, restore() {}, beginPath() {}, roundRect() {}, rect() {}, fill() {}, stroke() {},
      measureText: (t: string) => ({ width: t.length * 16 }),
      fillText: (t: string) => { calls.push(t); },
    },
  };
  drawTopScholarlyNote(fakeStage, "赫西俄德《神谱》第565行");
  assert.deepEqual(calls, ["赫西俄德《神谱》第565行"]);
  fakeStage.clean = true;
  drawTopScholarlyNote(fakeStage, "不应在clean模式绘制");
  assert.equal(calls.length, 1);
});

test("brandMark adapts width for Latin titles and captions render selective two-tier subtext", () => {
  const papers: Array<{ x: number; y: number; w: number; h: number }> = [];
  const texts: Array<{ text: string; size: number; color: string }> = [];
  const fakeStage: any = {
    clean: false,
    width: 1280,
    height: 720,
    tracking: true,
    g: {
      font: "760 17px sans-serif",
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      save() {}, restore() {}, beginPath() {}, roundRect() {}, rect() {}, fill() {}, stroke() {}, moveTo() {}, lineTo() {},
      measureText: (t: string) => ({ width: t.length * 9.5, actualBoundingBoxLeft: t.length * 4.75, actualBoundingBoxRight: t.length * 4.75, actualBoundingBoxAscent: 12, actualBoundingBoxDescent: 4 }),
      fillText: (t: string) => {
        const m = /(\d+(?:\.\d+)?)px/.exec(fakeStage.g.font);
        texts.push({ text: t, size: m ? Number(m[1]) : 0, color: String(fakeStage.g.fillStyle) });
      },
      strokeText() {},
    },
    group(_opts: any, fn: () => void) { fn(); },
    paper(spec: { x: number; y: number; w: number; h: number }) { papers.push(spec); },
    text(t: string, _x: number, _y: number, size: number, color: string) { texts.push({ text: t, size, color }); },
  };
  const rectLatin = brandMark(fakeStage, { text: "Traveling Anthropologist", ink: "#254a48", accent: "#b55243", paper: "#f5eddc", enabled: true } as any);
  assert.ok(papers[0].w > 118 && papers[0].w <= 212, `Latin brandMark width ${papers[0].w} must adapt within (118, 212]`);
  assert.ok(rectLatin.x + rectLatin.w <= 226, `Latin brandMark right edge ${rectLatin.x + rectLatin.w} must clear stage heading zone (<=226)`);

  papers.length = 0;
  const rectTa = brandMark(fakeStage, { text: "田野历史观察频道", ink: "#254a48", accent: "#b55243", paper: "#f5eddc", enabled: true } as any);
  assert.ok(papers[0].w <= 158, `Full account brandMark width ${papers[0].w} must stay <=158`);
  assert.ok(rectTa.x + rectTa.w <= 226, `Full account brandMark right edge ${rectTa.x + rectTa.w} must clear stage heading`);

  papers.length = 0;
  const rectDual = brandMark(fakeStage, { text: "田野历史观察频道 × Dr.星", ink: "#254a48", accent: "#b55243", paper: "#f5eddc", enabled: true } as any);
  assert.ok(papers[0].w > 158 && papers[0].w <= 214, `Co-brand width ${papers[0].w} must adapt cleanly within (158, 214]`);
  assert.ok(rectDual.x + rectDual.w <= 226, `Co-brand right edge ${rectDual.x + rectDual.w} must clear stage heading zone (<=226)`);

  registerProtectedTerms(["Dr.星"]);
  const mieBounds = wordBoundaries("今天特邀Dr.星和田野历史观察频道一起联合会诊");
  assert.equal(mieBounds.has(6), false, "Dr.星 must never break after Dr.");
  assert.equal(mieBounds.has(7), false, "Dr.星 must never break before 星");

  texts.length = 0;
  const cues = [
    { start: 0, end: 3, text: "在意大利餐厅点菜先分清三种馆子" },
    { start: 3, end: 7, text: "最正式的是正餐厅，而家常小馆最地道", subtext: "Il ristorante, la trattoria, e l'osteria." },
  ];
  caption(fakeStage, { cues } as any, 1.5);
  assert.equal(texts.length, 1, "Mandarin-only cue without subtext must render crisp single-line Chinese");
  assert.equal(texts[0].text, "在意大利餐厅点菜先分清三种馆子");

  texts.length = 0;
  caption(fakeStage, { cues } as any, 4.5);
  assert.equal(texts.length, 2, "Foreign segment with subtext must render two-tier bilingual caption");
  assert.equal(texts[0].text, "最正式的是正餐厅，而家常小馆最地道");
  assert.equal(texts[1].text, "Il ristorante, la trattoria, e l'osteria.");

  texts.length = 0;
  const badgedCues = [
    {
      start: 7,
      end: 11,
      lang: "pt",
      langBadge: "葡萄牙语 · Português",
      text: "船长（capitão）乘帆船带着面包（pão）与肥皂（sabão）远渡重洋",
      subtext: "O capitão levou pão e sabão nas caravelas pelos oceanos.",
    },
  ];
  const badgedRect = caption(fakeStage, { cues: badgedCues } as any, 8.5);
  assert.equal(texts.length, 3, "Code-switched cue with langBadge must render micro-badge + two-tier bilingual lines");
  assert.equal(texts[0].text, "葡萄牙语 · Português");
  assert.equal(texts[1].text, "船长（capitão）乘帆船带着面包（pão）与肥皂（sabão）远渡重洋");
  assert.equal(texts[2].text, "O capitão levou pão e sabão nas caravelas pelos oceanos.");
  assert.ok(badgedRect && badgedRect.y >= 570 && badgedRect.y + badgedRect.h <= 718, `Badged caption rect ${JSON.stringify(badgedRect)} must fit strictly inside walnut apron (570..720)`);

  texts.length = 0;
  const evCues = [
    {
      start: 0,
      end: 4,
      text: "治疗决策树的第一道分水岭已前移到错配修复状态",
      evidenceRef: "[1] NCCN Colon & Rectal v2025 · [2] CSCO 2024",
    },
  ];
  const evRect = caption(fakeStage, { cues: evCues } as any, 2.0);
  assert.equal(texts.length, 2, "Single-line cue with evidenceRef must render synchronized lower-third evidence micro-pill + primary line");
  assert.equal(texts[0].text, "循证出处 · [1] NCCN Colon & Rectal v2025 · [2] CSCO 2024");
  assert.equal(texts[1].text, "治疗决策树的第一道分水岭已前移到错配修复状态");
  assert.ok(evRect && evRect.y >= 575 && evRect.y + evRect.h <= 718, `Evidence pill caption rect ${JSON.stringify(evRect)} must fit inside walnut apron`);
});
