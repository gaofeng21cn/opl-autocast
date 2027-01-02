import type { Stage } from "./stage";
import type { Brand, Rect, Score } from "./types";

const _OVERLAY_CACHE_MAX = 24, _WRAP_CACHE_MAX = 256;
const _captionLayerCache = new Map<string, { canvas: HTMLCanvasElement; rect: Rect; yOffset: number }>();
const _scholarlyPillCache = new Map<string, { canvas: HTMLCanvasElement; ox: number; oy: number }>();
const _brandMarkCache = new Map<string, { canvas: HTMLCanvasElement; rect: Rect }>();
const _wrapCaptionCache = new Map<string, string[]>();
const _fitCaptionFontCache = new Map<string, number>();

const _makeOverlayOffscreen = (w: number, h: number): HTMLCanvasElement | null => {
  try {
    if (typeof document !== "undefined" && typeof document.createElement === "function") {
      const c = document.createElement("canvas"); c.width = Math.max(1, Math.ceil(w)); c.height = Math.max(1, Math.ceil(h)); return c;
    }
    if (typeof OffscreenCanvas !== "undefined") return new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h))) as unknown as HTMLCanvasElement;
  } catch {}
  return null;
};
const _canBlit = (g: CanvasRenderingContext2D) => typeof g.drawImage === "function";
const _setBounded = <K, V>(map: Map<K, V>, key: K, val: V, max: number) => {
  if (map.size >= max) { const old = map.keys().next().value; if (old !== undefined) map.delete(old); }
  map.set(key, val);
};
const b_roundRect = (g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) => {
  g.beginPath(); if (typeof g.roundRect === "function") g.roundRect(x, y, w, h, r); else g.rect(x, y, w, h);
};

export function brandMark(s: Stage, brand: Brand): Rect {
  if (brand.text) {
    const base = brand.text.replace(/\s*Pro$/i, "").trim();
    registerProtectedTerms(base && base !== brand.text ? [brand.text, base] : [brand.text]);
  }
  const g = s.g, bKey = `${brand.text}|${brand.paper}|${brand.ink}|${brand.accent}`;
  if (_canBlit(g) && !s.tracking) {
    const hit = _brandMarkCache.get(bKey);
    if (hit) { _brandMarkCache.delete(bKey); _brandMarkCache.set(bKey, hit); g.drawImage(hit.canvas, 0, 0); return hit.rect; }
  }
  const isLatin = /[A-Za-z]/.test(brand.text) && !/[\u4e00-\u9fff]/.test(brand.text);
  const isWide = brand.text.length >= 11 && !isLatin, maxW = isWide ? 214 : (isLatin ? 212 : 158), padX = isWide ? 18 : (isLatin ? 22 : 20);
  let fontSize = isLatin ? (brand.text.length >= 18 ? 13 : 15) : (isWide ? 14.5 : (brand.text.length >= 7 ? 15 : 18));
  g.save(); g.font = `700 ${fontSize}px "PingFang SC","Noto Sans CJK SC",sans-serif`;
  let mainW = g.measureText(brand.text).width;
  while (mainW + padX > maxW && fontSize > 11) { fontSize -= 0.5; g.font = `700 ${fontSize}px "PingFang SC","Noto Sans CJK SC",sans-serif`; mainW = g.measureText(brand.text).width; }
  g.restore();

  const w = Math.min(maxW, Math.max(97, Math.ceil(mainW + padX))), h = isLatin ? 38 : 40;
  const cx = Math.round(brand.text.length >= 7 ? 12 + w / 2 : 69), cy = isLatin ? 38 : (brand.text.length >= 7 ? 42 : 44);
  const rect = { x: cx - w / 2, y: cy - h / 2, w, h, name: "brand" };
  const drawOn = (st: Stage) => st.group({ x: cx, y: cy, rotation: -0.025 }, () => {
    st.paper({ x: 0, y: 0, w, h, color: brand.paper, seed: 99, name: "brand" });
    st.text(brand.text, 0, -2, fontSize, brand.ink);
    const sg = st.g; sg.strokeStyle = brand.accent; sg.lineWidth = 2; sg.beginPath(); sg.moveTo(-w * 0.36, 11.5); sg.lineTo(w * 0.36, 10.5); sg.stroke();
  });
  if (_canBlit(g) && !s.tracking && typeof (s as unknown as { constructor?: any }).constructor === "function") {
    const off = _makeOverlayOffscreen(Math.ceil(cx + w / 2 + 28), Math.ceil(cy + h / 2 + 28)), ox = off?.getContext("2d");
    if (off && ox) {
      const Ctor = (s as unknown as { constructor: new (ctx: CanvasRenderingContext2D, cw: number, ch: number) => Stage }).constructor;
      const offStage = new Ctor(ox, off.width, off.height); offStage.tracking = false; drawOn(offStage);
      _setBounded(_brandMarkCache, bKey, { canvas: off, rect }, 16); g.drawImage(off, 0, 0); return rect;
    }
  }
  drawOn(s);
  return rect;
}

export function imprint(s: Stage, brand: Brand, x: number, y: number) {
  const rx = Math.max(47, Math.min(118, Math.ceil(brand.text.length * 8.2 + 16)));
  s.group({ x, y, rotation: -0.08 }, () => {
    s.g.strokeStyle = brand.paper; s.g.lineWidth = 2.2; s.g.beginPath(); s.g.ellipse(0, 0, rx, 26, 0, 0, Math.PI * 2); s.g.stroke();
    s.text(brand.text, 0, -1, brand.text.length >= 11 ? 13.5 : (brand.text.length > 5 ? 15 : 20), brand.paper);
  });
}

const HANGING_END = new Set(["的", "了", "和", "与", "或", "在", "把", "让", "是", "并", "仍", "才", "不", "很", "更", "就", "得", "地", "被", "给"]);
const HANGING_START = new Set(["的", "了", "着", "过", "吗", "呢", "啊", "呀", "而"]);
export const PROTECTED_ZH_TERMS: string[] = [
  "多学科", "肠镜", "胃肠镜", "免疫组化", "错配修复", "微卫星", "新辅助", "内分泌", "骨盆韧带", "耻骨联合", "盆底肌", "骨盆", "盆底", "耻骨", "维生素D", "维生素", "免疫球蛋白", "抗组胺药", "肾上腺素", "处方药",
  "克诺索斯", "普罗米修斯", "吉尔伽美什", "奥林匹斯", "圣托里尼", "波托西", "马尼拉", "茶马古道", "大西洋", "地中海", "两河流域", "美索不达米亚", "尼罗河", "米曲霉",
  "《神谱》", "《工作与时日》", "《库马比之歌》", "《埃努玛·埃利什》", "《盐铁论》", "才是", "不是", "还是", "也是", "就是", "以及", "或者", "因为", "所以",
];
export const registerProtectedTerms = (terms: readonly string[]): void => { for (const t of terms) if (t && !PROTECTED_ZH_TERMS.includes(t)) PROTECTED_ZH_TERMS.push(t); };
const _ZH_SEGMENTER = (typeof Intl !== "undefined" && typeof (Intl as any).Segmenter === "function") ? new (Intl as any).Segmenter("zh-CN", { granularity: "word" }) : null;

function _sampleCaptionDarkCached(s: Stage, g: CanvasRenderingContext2D, mode: "bi" | "mo", ys: number[]): boolean {
  if ((s as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron === true && ys.every((yy) => yy >= 558)) return true;
  const curId = (s as unknown as { _currentShotId?: string })._currentShotId || "", shotKey = `${curId}:${mode}:${ys.join(",")}`;
  const lumaCache = (s as unknown as { _lumaCache?: Map<string, boolean> })._lumaCache;
  if (lumaCache && curId && lumaCache.has(shotKey)) return lumaCache.get(shotKey)!;
  let lum = mode === "bi" ? 60 : 200;
  try {
    const sx0 = Math.round(s.width * 0.25), stripW = Math.max(1, Math.round(s.width * 0.75) - sx0 + 1);
    let sum = 0, cnt = 0;
    for (const yy of ys) {
      const strip = g.getImageData(sx0, Math.round(yy), stripW, 1).data;
      for (const f of [0.25, 0.375, 0.5, 0.625, 0.75]) {
        const i = Math.min(stripW - 1, Math.max(0, Math.round(s.width * f) - sx0)) * 4;
        sum += strip[i] * 0.2126 + strip[i + 1] * 0.7152 + strip[i + 2] * 0.0722; cnt += 1;
      }
    }
    if (cnt > 0) lum = sum / cnt;
  } catch {}
  const dark = lum < 152;
  if (lumaCache && curId) _setBounded(lumaCache, shotKey, dark, 128);
  return dark;
}

export function wordBoundaries(raw: string): Set<number> {
  const bounds = new Set<number>();
  if (_ZH_SEGMENTER) { for (const p of _ZH_SEGMENTER.segment(raw)) if (p.index > 0) bounds.add(p.index); }
  else { for (let i = 1; i < raw.length; i++) bounds.add(i); }
  for (const m of raw.matchAll(/[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*|Dr\.\s*[\u4e00-\u9fff]{1,4}(?:Pro)?/gi)) {
    const st = m.index ?? 0; for (let p = st + 1; p < st + m[0].length; p++) bounds.delete(p);
  }
  for (const term of PROTECTED_ZH_TERMS) {
    for (let idx = raw.indexOf(term); idx >= 0; idx = raw.indexOf(term, idx + 1)) for (let p = idx + 1; p < idx + term.length; p++) bounds.delete(p);
  }
  return bounds;
}

export function splitBalancedLines(raw: string, measureWidth: (text: string) => number, targetW: number, hardMaxW: number): string[] {
  if (!raw || measureWidth(raw) <= targetW) return [raw];
  const chars = Array.from(raw), punct = /^[。？！；，、：,.!?;:]$/, bounds = wordBoundaries(raw);
  const pick = (maxW: number, mode: "punct" | "word" | "any"): [string, string] | null => {
    let bestIdx = -1, bestScore = -Infinity, utfOff = 0;
    for (let i = 1; i < chars.length; i++) {
      utfOff += chars[i - 1].length;
      const prev = chars[i - 1], next = chars[i];
      if ((mode === "punct" && !punct.test(prev)) || (mode === "word" && !punct.test(prev) && !bounds.has(utfOff)) || punct.test(next)) continue;
      const left = chars.slice(0, i).join(""), right = chars.slice(i).join("");
      const lw = measureWidth(left), rw = measureWidth(right);
      if (!right || lw > maxW || rw > maxW) continue;
      const score = -Math.abs(lw - rw) - (HANGING_END.has(prev) ? 180 : 0) - (HANGING_START.has(next) ? 180 : 0) + (punct.test(prev) ? 120 : 0);
      if (score > bestScore) { bestScore = score; bestIdx = i; }
    }
    return bestIdx > 0 ? [chars.slice(0, bestIdx).join(""), chars.slice(bestIdx).join("")] : null;
  };
  return pick(targetW, "punct") || pick(hardMaxW, "punct") || pick(targetW, "word") || pick(hardMaxW, "word") || pick(hardMaxW, "any") || (() => {
    const out: string[] = []; let cur = "";
    for (const ch of chars) { if (cur && measureWidth(cur + ch) > hardMaxW && !punct.test(ch)) { out.push(cur); cur = ch; } else cur += ch; }
    if (cur) out.push(cur);
    return out;
  })();
}

function wrapCaptionLine(g: CanvasRenderingContext2D, raw: string, targetW: number, hardMaxW: number): string[] {
  const key = `${g.font}|${targetW}|${hardMaxW}|${raw}`, hit = _wrapCaptionCache.get(key);
  if (hit) return hit;
  const out = splitBalancedLines(raw, (t) => g.measureText(t).width, targetW, hardMaxW);
  _setBounded(_wrapCaptionCache, key, out, _WRAP_CACHE_MAX); return out;
}

function fitSingleCaptionFont(g: CanvasRenderingContext2D, text: string, basePx: number, minPx: number, maxW: number, weight: number, family: string): number {
  const key = `${weight}|${basePx}|${minPx}|${maxW}|${family}|${text}`, hit = _fitCaptionFontCache.get(key);
  if (hit !== undefined) { g.font = `${weight} ${hit}px ${family}`; return hit; }
  let px = basePx; g.font = `${weight} ${px}px ${family}`; const w = g.measureText(text).width;
  if (w > maxW && w > 0) {
    px = Math.max(minPx, Math.floor((px * maxW) / w)); g.font = `${weight} ${px}px ${family}`;
    while (g.measureText(text).width > maxW && px > minPx) { px -= 1; g.font = `${weight} ${px}px ${family}`; }
  }
  _setBounded(_fitCaptionFontCache, key, px, _WRAP_CACHE_MAX); return px;
}

function _drawPill(g: CanvasRenderingContext2D, cx: number, yCenter: number, label: string, fam: string, maxTextW: number, opts: { px: number; minPx: number; padX: number; h: number; fill: string; stroke: string; lw: number; color: string; dot?: string }): { halfW: number; topY: number } {
  g.save(); g.shadowColor = "transparent"; g.shadowBlur = 0;
  const px = fitSingleCaptionFont(g, label, opts.px, opts.minPx, maxTextW, 600, fam);
  g.font = `600 ${px}px ${fam}`;
  const dotSpace = opts.dot ? 14 : 0, pillW = Math.ceil(g.measureText(label).width) + dotSpace + opts.padX * 2, x0 = Math.round(cx - pillW / 2), y0 = Math.round(yCenter - opts.h / 2);
  g.fillStyle = opts.fill; g.strokeStyle = opts.stroke; g.lineWidth = opts.lw; b_roundRect(g, x0, y0, pillW, opts.h, opts.h / 2); g.fill(); g.stroke();
  if (opts.dot) {
    g.fillStyle = opts.dot; g.beginPath();
    if (typeof g.arc === "function") g.arc(x0 + opts.padX + 3, yCenter, 3, 0, Math.PI * 2); else g.rect(x0 + opts.padX, yCenter - 3, 6, 6);
    g.fill();
  }
  g.fillStyle = opts.color; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(label, cx + dotSpace * 0.42, yCenter + 0.5); g.restore();
  return { halfW: pillW / 2, topY: y0 };
}

export function caption(s: Stage, score: Score, t: number, activeBeat?: Score["shots"][number]) {
  const c = score.cues.find((x) => t >= x.start && t < x.end);
  if (!c) return;
  const subRaw = typeof c.subtext === "string" ? c.subtext.trim() : "", badgeRaw = typeof c.langBadge === "string" ? c.langBadge.trim() : "";
  const evRaw = (typeof c.evidenceRef === "string" && c.evidenceRef.trim()) ? c.evidenceRef.trim() : (typeof activeBeat?.evidenceRef === "string" ? activeBeat.evidenceRef.trim() : "");
  if (_canBlit(s.g) && (s as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron === true) {
    const capKey = `${s.width}x${s.height}|${c.text}|${subRaw}|${badgeRaw}|${evRaw}`, cached = _captionLayerCache.get(capKey);
    if (cached) { _captionLayerCache.delete(capKey); _captionLayerCache.set(capKey, cached); s.g.drawImage(cached.canvas, 0, cached.yOffset); return cached.rect; }
    const bandH = 180, yOff = Math.max(0, s.height - bandH), off = _makeOverlayOffscreen(s.width, bandH), ox = off?.getContext("2d");
    if (off && ox) {
      ox.save(); ox.translate(0, -yOff);
      const offStage = { width: s.width, height: s.height, g: ox, hasDarkWalnutApron: true, _currentShotId: (s as unknown as { _currentShotId?: string })._currentShotId || "" } as unknown as Stage;
      const rect = _drawCaptionDirect(offStage, ox, c, subRaw, badgeRaw, evRaw); ox.restore();
      _setBounded(_captionLayerCache, capKey, { canvas: off, rect, yOffset: yOff }, 16); s.g.drawImage(off, 0, yOff); return rect;
    }
  }
  return _drawCaptionDirect(s, s.g, c, subRaw, badgeRaw, evRaw);
}

function _drawCaptionDirect(s: Stage, g: CanvasRenderingContext2D, c: Score["cues"][number], subRaw: string, badgeRaw: string, evRaw = ""): Rect {
  const evLabel = evRaw ? (evRaw.startsWith("循证") ? evRaw : `循证出处 · ${evRaw}`) : "";
  const evFam = '"Avenir Next","PingFang SC","Noto Sans CJK SC","Noto Sans",sans-serif';
  if (subRaw) {
    g.save(); g.textAlign = "center"; g.textBaseline = "middle";
    const pLine = c.text.replace(/\s*\r?\n\s*/g, " ").trim(), effBadge = badgeRaw || evLabel, hasBadge = effBadge.length > 0;
    const yBadge = s.height - 131, yTop = hasBadge ? s.height - 91 : s.height - 96, ySub = hasBadge ? s.height - 46 : s.height - 50;
    const dark = _sampleCaptionDarkCached(s, g, "bi", [yTop, ySub]);
    const pill = hasBadge ? _drawPill(g, s.width / 2, yBadge, effBadge, evFam, s.width - 196, { px: 13.5, minPx: 11.5, padX: 11, h: 22, fill: dark ? "rgba(245,223,168,0.14)" : "rgba(28,56,51,0.10)", stroke: dark ? "rgba(245,223,168,0.42)" : "rgba(28,56,51,0.35)", lw: 1, color: dark ? "#ebd297" : "#254a48" }) : { halfW: 0, topY: Infinity };
    g.lineJoin = "round"; g.shadowColor = dark ? "rgba(0,0,0,.44)" : "rgba(255,253,247,.90)"; g.shadowBlur = 2;
    const strokeCol = dark ? "rgba(10,20,18,.98)" : "rgba(255,253,247,.98)";
    const topPx = fitSingleCaptionFont(g, pLine, hasBadge ? 30 : 31, 21, s.width - 136, 700, '"PingFang SC","Noto Sans CJK SC",sans-serif');
    const mTop = g.measureText(pLine); g.lineWidth = 5.2; g.strokeStyle = strokeCol; g.fillStyle = dark ? "#fffdf5" : "#081715"; g.strokeText(pLine, s.width / 2, yTop); g.fillText(pLine, s.width / 2, yTop);
    const subPx = fitSingleCaptionFont(g, subRaw, 22, 16, s.width - 116, 700, '"Avenir Next","Helvetica Neue","PingFang SC","Noto Sans",sans-serif');
    g.lineWidth = 4.6; g.strokeStyle = strokeCol; g.fillStyle = dark ? "#f5dfa8" : "#1c3833"; g.strokeText(subRaw, s.width / 2, ySub); g.fillText(subRaw, s.width / 2, ySub);
    const mSub = g.measureText(subRaw), pad = 7.6;
    const left = Math.max(pill.halfW, mTop.width / 2, mTop.actualBoundingBoxLeft, mSub.width / 2, mSub.actualBoundingBoxLeft) + pad;
    const right = Math.max(pill.halfW, mTop.width / 2, mTop.actualBoundingBoxRight, mSub.width / 2, mSub.actualBoundingBoxRight) + pad;
    const top = Math.min(pill.topY, yTop - Math.ceil(topPx * 0.62) - pad, yTop - mTop.actualBoundingBoxAscent - pad);
    const bottom = Math.max(ySub + Math.ceil(subPx * 0.56) + pad, ySub + mSub.actualBoundingBoxDescent + pad);
    g.restore();
    return { x: s.width / 2 - left, y: top, w: left + right, h: bottom - top, name: hasBadge ? `[${effBadge}] ${pLine}\n${subRaw}` : `${pLine}\n${subRaw}` };
  }
  g.save(); g.font = '700 38px "PingFang SC",sans-serif'; g.textAlign = "center"; g.textBaseline = "middle";
  const hardMaxW = s.width - 120, lines = c.text.split(/\r\n|\r|\n/).flatMap((r) => wrapCaptionLine(g, r, Math.min(hardMaxW, 820), hardMaxW));
  const lh = 52, hasEv = evLabel.length > 0 && lines.length === 1, firstY = (hasEv ? s.height - 54 : s.height - 58) - (lines.length - 1) * lh;
  const dark = _sampleCaptionDarkCached(s, g, "mo", lines.map((_, i) => firstY + i * lh));
  const ev = hasEv ? _drawPill(g, s.width / 2, s.height - 114, evLabel, evFam, Math.max(240, s.width - 208), { px: 13.5, minPx: 11.5, padX: 13, h: 24, fill: dark ? "rgba(17,46,42,0.86)" : "rgba(24,68,60,0.12)", stroke: dark ? "rgba(235,198,122,0.62)" : "rgba(28,76,67,0.42)", lw: 1.15, color: dark ? "#f3dca2" : "#19453e", dot: dark ? "#ebc270" : "#1f6356" }) : { halfW: 0, topY: Infinity };
  g.font = '700 38px "PingFang SC",sans-serif'; const metrics = lines.map((l) => g.measureText(l));
  g.lineJoin = "round"; g.lineWidth = 5.8; g.strokeStyle = dark ? "rgba(10,20,18,.98)" : "rgba(255,253,247,.98)"; g.fillStyle = dark ? "#fffdf5" : "#081715";
  g.shadowColor = dark ? "rgba(0,0,0,.42)" : "rgba(255,253,247,.90)"; g.shadowBlur = 2;
  lines.forEach((l, i) => { g.strokeText(l, s.width / 2, firstY + i * lh); g.fillText(l, s.width / 2, firstY + i * lh); });
  const pad = 6.9, left = Math.max(ev.halfW, ...metrics.map((m) => Math.max(m.width / 2, m.actualBoundingBoxLeft))) + pad;
  const right = Math.max(ev.halfW, ...metrics.map((m) => Math.max(m.width / 2, m.actualBoundingBoxRight))) + pad;
  const top = Math.min(ev.topY, firstY - 20, ...metrics.map((m, i) => firstY + i * lh - m.actualBoundingBoxAscent - pad));
  const bottom = Math.max(s.height - 42, ...metrics.map((m, i) => firstY + i * lh + m.actualBoundingBoxDescent + pad));
  g.restore();
  return { x: s.width / 2 - left, y: top, w: left + right, h: bottom - top, name: c.text };
}

export interface ScholarlyNoteOptions { rightX?: number; y?: number; maxChars?: number; }

export function drawTopScholarlyNote(s: Stage, note: string, opts: ScholarlyNoteOptions = {}): void {
  if (!note || (s as any).clean === true) return;
  const trimmed = Array.from(note.trim()).slice(0, opts.maxChars ?? 28).join("");
  if (!trimmed) return;
  const rightX = opts.rightX ?? 1236, y = opts.y ?? 38;
  const render = (g: CanvasRenderingContext2D, xRight: number, cy: number) => {
    g.save(); if (typeof g.setTransform === "function") g.setTransform(1, 0, 0, 1, 0, 0);
    g.font = '600 16px "Noto Sans SC", "PingFang SC", sans-serif';
    const pillW = Math.ceil(g.measureText(trimmed).width) + 24, x0 = xRight - pillW, y0 = cy - 13;
    g.fillStyle = "rgba(28, 36, 43, 0.72)"; g.strokeStyle = "rgba(255, 243, 216, 0.38)"; g.lineWidth = 1;
    b_roundRect(g, x0, y0, pillW, 26, 13); g.fill(); g.stroke();
    g.fillStyle = "#fff3d8"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(trimmed, x0 + pillW / 2, cy + 0.5); g.restore();
  };
  const drawPill = () => {
    const g = s.g;
    if (_canBlit(g)) {
      const pKey = `${trimmed}|${rightX}|${y}`; let cached = _scholarlyPillCache.get(pKey);
      if (!cached) {
        const off = _makeOverlayOffscreen(760, 48), ox = off?.getContext("2d");
        if (off && ox) { render(ox, 756, 24); cached = { canvas: off, ox: rightX - 756, oy: Math.round(y - 24) }; _setBounded(_scholarlyPillCache, pKey, cached, _OVERLAY_CACHE_MAX); }
      } else { _scholarlyPillCache.delete(pKey); _scholarlyPillCache.set(pKey, cached); }
      if (cached) { g.save(); if (typeof g.setTransform === "function") g.setTransform(1, 0, 0, 1, 0, 0); g.drawImage(cached.canvas, cached.ox, cached.oy); g.restore(); return; }
    }
    render(g, rightX, y);
  };
  if (typeof (s as any).screen === "function") (s as any).screen(drawPill); else drawPill();
}
