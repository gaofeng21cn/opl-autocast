import assert from "node:assert/strict";
import test from "node:test";
import { drawTopScholarlyNote, registerProtectedTerms, splitBalancedLines, wordBoundaries } from "../src/kit/overlays.ts";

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
