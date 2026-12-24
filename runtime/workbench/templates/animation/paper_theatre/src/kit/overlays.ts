import type { Stage } from "./stage";
import type { Brand, Rect, Score } from "./types";
const _OVERLAY_CACHE_MAX = 24;
const _captionLayerCache = new Map<string, { canvas: HTMLCanvasElement; rect: Rect; yOffset: number }>();
const _scholarlyPillCache = new Map<string, { canvas: HTMLCanvasElement; ox: number; oy: number }>();
const _brandMarkCache = new Map<string, { canvas: HTMLCanvasElement; rect: Rect }>();

function _makeOverlayOffscreen(w: number, h: number): HTMLCanvasElement | null {
  try {
    if (typeof document !== "undefined" && typeof document.createElement === "function") {
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.ceil(w));
      c.height = Math.max(1, Math.ceil(h));
      return c;
    }
    if (typeof OffscreenCanvas !== "undefined") {
      return new OffscreenCanvas(Math.max(1, Math.ceil(w)), Math.max(1, Math.ceil(h))) as unknown as HTMLCanvasElement;
    }
  } catch {}
  return null;
}

function _canBlitOverlay(g: CanvasRenderingContext2D): boolean {
  return typeof g.drawImage === "function";
}

export function brandMark(s: Stage, brand: Brand): Rect {
  if (brand.text) {
    const baseBrand = brand.text.replace(/\s*Pro$/i, "").trim();
    registerProtectedTerms(baseBrand && baseBrand !== brand.text ? [brand.text, baseBrand] : [brand.text]);
  }
  const g = s.g;
  const bKey = `${brand.text}|${brand.paper}|${brand.ink}|${brand.accent}`;
  if (_canBlitOverlay(g) && !s.tracking) {
    const hit = _brandMarkCache.get(bKey);
    if (hit) {
      _brandMarkCache.delete(bKey);
      _brandMarkCache.set(bKey, hit);
      g.drawImage(hit.canvas, 0, 0);
      return hit.rect;
    }
  }
  const isLatin = /[A-Za-z]/.test(brand.text) && !/[\u4e00-\u9fff]/.test(brand.text);
  const isWideCoBrand = brand.text.length >= 11 && !isLatin;
  const maxBadgeW = isWideCoBrand ? 214 : (isLatin ? 212 : 158);
  const padX = isWideCoBrand ? 18 : (isLatin ? 22 : 20);
  let fontSize = isLatin
    ? (brand.text.length >= 18 ? 13 : 15)
    : (isWideCoBrand ? 14.5 : (brand.text.length >= 7 ? 15 : 18));
  g.save();
  g.font = `700 ${fontSize}px "PingFang SC","Noto Sans CJK SC",sans-serif`;
  let mainW = g.measureText(brand.text).width;
  while (mainW + padX > maxBadgeW && fontSize > 11) {
    fontSize -= 0.5;
    g.font = `700 ${fontSize}px "PingFang SC","Noto Sans CJK SC",sans-serif`;
    mainW = g.measureText(brand.text).width;
  }
  g.restore();

  const w = Math.min(maxBadgeW, Math.max(97, Math.ceil(mainW + padX)));
  const h = isLatin ? 38 : 40;
  const cx = Math.round(brand.text.length >= 7 ? 12 + w / 2 : 69);
  const cy = isLatin ? 38 : (brand.text.length >= 7 ? 42 : 44);

  const rect = { x: cx - w / 2, y: cy - h / 2, w, h, name: "brand" };
  if (_canBlitOverlay(g) && !s.tracking && typeof (s as unknown as { constructor?: any }).constructor === "function") {
    const off = _makeOverlayOffscreen(Math.ceil(cx + w / 2 + 28), Math.ceil(cy + h / 2 + 28));
    const ox = off?.getContext("2d");
    if (off && ox) {
      const StageCtor = (s as unknown as { constructor: new (ctx: CanvasRenderingContext2D, cw: number, ch: number) => Stage }).constructor;
      const offStage = new StageCtor(ox, off.width, off.height);
      offStage.tracking = false;
      offStage.group({ x: cx, y: cy, rotation: -0.025 }, () => {
        offStage.paper({ x: 0, y: 0, w, h, color: brand.paper, seed: 99, name: "brand" });
        offStage.text(brand.text, 0, -2, fontSize, brand.ink);
        const sg = offStage.g;
        sg.strokeStyle = brand.accent;
        sg.lineWidth = 2;
        sg.beginPath();
        sg.moveTo(-w * 0.36, 11.5);
        sg.lineTo(w * 0.36, 10.5);
        sg.stroke();
      });
      _setBounded(_brandMarkCache, bKey, { canvas: off, rect }, 16);
      g.drawImage(off, 0, 0);
      return rect;
    }
  }
  s.group({ x: cx, y: cy, rotation: -0.025 }, () => {
    s.paper({
      x: 0,
      y: 0,
      w,
      h,
      color: brand.paper,
      seed: 99,
      name: "brand",
    });
    s.text(brand.text, 0, -2, fontSize, brand.ink);
    const sg = s.g;
    sg.strokeStyle = brand.accent;
    sg.lineWidth = 2;
    sg.beginPath();
    sg.moveTo(-w * 0.36, 11.5);
    sg.lineTo(w * 0.36, 10.5);
    sg.stroke();
  });
  return rect;
}
export function imprint(s: Stage, brand: Brand, x: number, y: number) {
  const rx = Math.max(47, Math.min(118, Math.ceil(brand.text.length * 8.2 + 16)));
  s.group({ x, y, rotation: -0.08 }, () => {
    const g = s.g;
    g.strokeStyle = brand.paper;
    g.lineWidth = 2.2;
    g.beginPath();
    g.ellipse(0, 0, rx, 26, 0, 0, Math.PI * 2);
    g.stroke();
    s.text(
      brand.text,
      0,
      -1,
      brand.text.length >= 11 ? 13.5 : (brand.text.length > 5 ? 15 : 20),
      brand.paper,
    );
  });
}
const HANGING_END = new Set(["的", "了", "和", "与", "或", "在", "把", "让", "是", "并", "仍", "才", "不", "很", "更", "就", "得", "地", "被", "给"]);
const HANGING_START = new Set(["的", "了", "着", "过", "吗", "呢", "啊", "呀", "而"]);
export const PROTECTED_ZH_TERMS: string[] = [
  "多学科", "肠镜", "胃肠镜", "免疫组化", "错配修复", "微卫星", "新辅助", "内分泌",
  "骨盆韧带", "耻骨联合", "盆底肌", "骨盆", "盆底", "耻骨", "维生素D", "维生素",
  "免疫球蛋白", "抗组胺药", "肾上腺素", "处方药",
  "克诺索斯", "普罗米修斯", "吉尔伽美什", "奥林匹斯", "圣托里尼", "波托西", "马尼拉",
  "茶马古道", "大西洋", "地中海", "两河流域", "美索不达米亚", "尼罗河", "米曲霉",
  "《神谱》", "《工作与时日》", "《库马比之歌》", "《埃努玛·埃利什》", "《盐铁论》",
  "才是", "不是", "还是", "也是", "就是", "以及", "或者", "因为", "所以",
];

export function registerProtectedTerms(terms: readonly string[]): void {
  for (const t of terms) {
    if (t && !PROTECTED_ZH_TERMS.includes(t)) PROTECTED_ZH_TERMS.push(t);
  }
}

const _ZH_SEGMENTER =
  typeof Intl !== "undefined" && typeof (Intl as any).Segmenter === "function"
    ? new (Intl as any).Segmenter("zh-CN", { granularity: "word" })
    : null;
const _WRAP_CACHE_MAX = 256;
const _wrapCaptionCache = new Map<string, string[]>();
const _fitCaptionFontCache = new Map<string, number>();

function _setBounded<K, V>(map: Map<K, V>, key: K, val: V, max: number): void {
  if (map.size >= max) {
    const oldest = map.keys().next().value;
    if (oldest !== undefined) map.delete(oldest);
  }
  map.set(key, val);
}

function _sampleCaptionDarkCached(
  s: Stage,
  g: CanvasRenderingContext2D,
  mode: "bi" | "mo",
  ys: number[],
): boolean {
  // Fast path: real paper_theatre scenes pin a guaranteed dark walnut apron at y >= 558.
  if ((s as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron === true && ys.every((yy) => yy >= 558)) {
    return true;
  }
  const shotKey = `${(s as unknown as { _currentShotId?: string })._currentShotId || ""}:${mode}:${ys.join(",")}`;
  const lumaCache = (s as unknown as { _lumaCache?: Map<string, boolean> })._lumaCache;
  if (lumaCache && (s as unknown as { _currentShotId?: string })._currentShotId) {
    const cached = lumaCache.get(shotKey);
    if (cached !== undefined) return cached;
  }
  let luminance = mode === "bi" ? 60 : 200;
  try {
    const sx0 = Math.round(s.width * 0.25);
    const sx1 = Math.round(s.width * 0.75);
    const stripW = Math.max(1, sx1 - sx0 + 1);
    let sum = 0;
    let cnt = 0;
    const xs = [0.25, 0.375, 0.5, 0.625, 0.75];
    for (const yy of ys) {
      const strip = g.getImageData(sx0, Math.round(yy), stripW, 1).data;
      for (const frac of xs) {
        const idx = Math.min(stripW - 1, Math.max(0, Math.round(s.width * frac) - sx0)) * 4;
        sum += strip[idx] * 0.2126 + strip[idx + 1] * 0.7152 + strip[idx + 2] * 0.0722;
        cnt += 1;
      }
    }
    if (cnt > 0) luminance = sum / cnt;
  } catch { /* Local rendering normally permits pixel reads. */ }
  const dark = luminance < 152;
  if (lumaCache && (s as unknown as { _currentShotId?: string })._currentShotId) {
    _setBounded(lumaCache, shotKey, dark, 128);
  }
  return dark;
}

export function wordBoundaries(raw: string): Set<number> {
  const bounds = new Set<number>();
  if (_ZH_SEGMENTER) {
    for (const part of _ZH_SEGMENTER.segment(raw)) {
      if (part.index > 0) bounds.add(part.index);
    }
  } else {
    for (let i = 1; i < raw.length; i++) bounds.add(i);
  }
  // Keep ASCII/numeric tokens and critical proper nouns intact even across segmenter boundaries
  for (const m of raw.matchAll(/[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*|Dr\.\s*[\u4e00-\u9fff]{1,4}(?:Pro)?/gi)) {
    const st = m.index ?? 0;
    const en = st + m[0].length;
    for (let pos = st + 1; pos < en; pos++) bounds.delete(pos);
  }
  for (const term of PROTECTED_ZH_TERMS) {
    let idx = raw.indexOf(term);
    while (idx >= 0) {
      for (let pos = idx + 1; pos < idx + term.length; pos++) bounds.delete(pos);
      idx = raw.indexOf(term, idx + 1);
    }
  }
  return bounds;
}

export function splitBalancedLines(
  raw: string,
  measureWidth: (text: string) => number,
  targetW: number,
  hardMaxW: number,
): string[] {
  if (!raw || measureWidth(raw) <= targetW) return [raw];
  const chars = Array.from(raw);
  const punct = /^[。？！；，、：,.!?;:]$/;
  const bounds = wordBoundaries(raw);

  const pickSplit = (maxW: number, mode: "punct" | "word" | "any"): [string, string] | null => {
    let bestIdx = -1;
    let bestScore = -Infinity;
    let utfOffset = 0;
    for (let i = 1; i < chars.length; i++) {
      utfOffset += chars[i - 1].length;
      const prev = chars[i - 1];
      const next = chars[i];
      if (mode === "punct" && !punct.test(prev)) continue;
      if (mode === "word" && !punct.test(prev) && !bounds.has(utfOffset)) continue;
      if (punct.test(next)) continue;
      const left = chars.slice(0, i).join("");
      const right = chars.slice(i).join("");
      if (!right) continue;
      const lw = measureWidth(left);
      const rw = measureWidth(right);
      if (lw > maxW || rw > maxW) continue;
      let score = -Math.abs(lw - rw);
      if (HANGING_END.has(prev)) score -= 180;
      if (HANGING_START.has(next)) score -= 180;
      if (punct.test(prev)) score += 120;
      if (score > bestScore) {
        bestScore = score;
        bestIdx = i;
      }
    }
    return bestIdx > 0 ? [chars.slice(0, bestIdx).join(""), chars.slice(bestIdx).join("")] : null;
  };

  return (
    pickSplit(targetW, "punct") ||
    pickSplit(hardMaxW, "punct") ||
    pickSplit(targetW, "word") ||
    pickSplit(hardMaxW, "word") ||
    pickSplit(hardMaxW, "any") ||
    (() => {
      const out: string[] = [];
      let cur = "";
      for (const ch of chars) {
        const cand = cur + ch;
        if (cur && measureWidth(cand) > hardMaxW && !punct.test(ch)) {
          out.push(cur);
          cur = ch;
        } else {
          cur = cand;
        }
      }
      if (cur) out.push(cur);
      return out;
    })()
  );
}

function wrapCaptionLine(
  g: CanvasRenderingContext2D,
  raw: string,
  targetW: number,
  hardMaxW: number,
): string[] {
  const key = `${g.font}|${targetW}|${hardMaxW}|${raw}`;
  const hit = _wrapCaptionCache.get(key);
  if (hit) return hit;
  const out = splitBalancedLines(raw, (t) => g.measureText(t).width, targetW, hardMaxW);
  _setBounded(_wrapCaptionCache, key, out, _WRAP_CACHE_MAX);
  return out;
}

function fitSingleCaptionFont(
  g: CanvasRenderingContext2D,
  text: string,
  basePx: number,
  minPx: number,
  maxW: number,
  weight: number,
  family: string,
): number {
  const key = `${weight}|${basePx}|${minPx}|${maxW}|${family}|${text}`;
  const hit = _fitCaptionFontCache.get(key);
  if (hit !== undefined) {
    g.font = `${weight} ${hit}px ${family}`;
    return hit;
  }
  let px = basePx;
  g.font = `${weight} ${px}px ${family}`;
  let w = g.measureText(text).width;
  if (w > maxW && w > 0) {
    px = Math.max(minPx, Math.floor((px * maxW) / w));
    g.font = `${weight} ${px}px ${family}`;
    while (g.measureText(text).width > maxW && px > minPx) {
      px -= 1;
      g.font = `${weight} ${px}px ${family}`;
    }
  }
  _setBounded(_fitCaptionFontCache, key, px, _WRAP_CACHE_MAX);
  return px;
}

export function caption(s: Stage, score: Score, t: number, activeBeat?: Score["shots"][number]) {
  const c = score.cues.find((c) => t >= c.start && t < c.end);
  if (!c) return;
  const g = s.g;
  const subRaw = typeof c.subtext === "string" ? c.subtext.trim() : "";
  const badgeRaw = typeof c.langBadge === "string" ? c.langBadge.trim() : "";
  const evidenceRaw =
    typeof c.evidenceRef === "string" && c.evidenceRef.trim()
      ? c.evidenceRef.trim()
      : typeof activeBeat?.evidenceRef === "string"
        ? activeBeat.evidenceRef.trim()
        : "";
  const hasWalnutApron = (s as unknown as { hasDarkWalnutApron?: boolean }).hasDarkWalnutApron === true;

  if (_canBlitOverlay(g) && hasWalnutApron) {
    const capKey = `${s.width}x${s.height}|${c.text}|${subRaw}|${badgeRaw}|${evidenceRaw}`;
    const cached = _captionLayerCache.get(capKey);
    if (cached) {
      _captionLayerCache.delete(capKey);
      _captionLayerCache.set(capKey, cached);
      g.drawImage(cached.canvas, 0, cached.yOffset);
      return cached.rect;
    }
    const bandH = 180;
    const yOffset = Math.max(0, s.height - bandH);
    const off = _makeOverlayOffscreen(s.width, bandH);
    const ox = off?.getContext("2d");
    if (off && ox) {
      ox.save();
      ox.translate(0, -yOffset);
      const offStage = {
        width: s.width,
        height: s.height,
        g: ox,
        hasDarkWalnutApron: true,
        _currentShotId: (s as unknown as { _currentShotId?: string })._currentShotId || "",
        _lumaCache: undefined,
      } as unknown as Stage;
      const drawnRect = _drawCaptionDirect(offStage, ox, c, subRaw, badgeRaw, evidenceRaw);
      ox.restore();
      _setBounded(_captionLayerCache, capKey, { canvas: off, rect: drawnRect, yOffset }, 16);
      g.drawImage(off, 0, yOffset);
      return drawnRect;
    }
  }
  return _drawCaptionDirect(s, g, c, subRaw, badgeRaw, evidenceRaw);
}

function _drawEvidenceMicroPill(
  s: Stage,
  g: CanvasRenderingContext2D,
  evidenceRaw: string,
  yCenter: number,
  dark: boolean,
): { halfW: number; topY: number } {
  const pillLabel = evidenceRaw.startsWith("循证") ? evidenceRaw : `循证出处 · ${evidenceRaw}`;
  const evFam = '"Avenir Next","PingFang SC","Noto Sans CJK SC","Noto Sans",sans-serif';
  g.save();
  g.shadowColor = "transparent";
  g.shadowBlur = 0;
  const maxTextW = Math.max(240, s.width - 208);
  const px = fitSingleCaptionFont(g, pillLabel, 13.5, 11.5, maxTextW, 600, evFam);
  g.font = `600 ${px}px ${evFam}`;
  const mEv = g.measureText(pillLabel);
  const dotSpace = 14;
  const padX = 13;
  const pillH = 24;
  const pillW = Math.ceil(mEv.width) + dotSpace + padX * 2;
  const x0 = Math.round(s.width / 2 - pillW / 2);
  const y0 = Math.round(yCenter - pillH / 2);
  g.fillStyle = dark ? "rgba(17, 46, 42, 0.86)" : "rgba(24, 68, 60, 0.12)";
  g.strokeStyle = dark ? "rgba(235, 198, 122, 0.62)" : "rgba(28, 76, 67, 0.42)";
  g.lineWidth = 1.15;
  b_roundRect(g, x0, y0, pillW, pillH, 12);
  g.fill();
  g.stroke();
  g.fillStyle = dark ? "#ebc270" : "#1f6356";
  g.beginPath();
  if (typeof g.arc === "function") {
    g.arc(x0 + padX + 3, yCenter, 3, 0, Math.PI * 2);
  } else {
    g.rect(x0 + padX, yCenter - 3, 6, 6);
  }
  g.fill();
  g.fillStyle = dark ? "#f3dca2" : "#19453e";
  g.textAlign = "center";
  g.textBaseline = "middle";
  g.fillText(pillLabel, s.width / 2 + dotSpace * 0.42, yCenter + 0.5);
  g.restore();
  return { halfW: pillW / 2, topY: y0 };
}

function _drawCaptionDirect(
  s: Stage,
  g: CanvasRenderingContext2D,
  c: Score["cues"][number],
  subRaw: string,
  badgeRaw: string,
  evidenceRaw = "",
): Rect {
  if (subRaw) {
    g.save();
    g.textAlign = "center";
    g.textBaseline = "middle";
    const primaryLine = c.text.replace(/\s*\r?\n\s*/g, " ").trim();
    const effectiveBadge = badgeRaw || (evidenceRaw ? (evidenceRaw.startsWith("循证") ? evidenceRaw : `循证出处 · ${evidenceRaw}`) : "");
    const hasBadge = effectiveBadge.length > 0;
    const maxWPrimary = s.width - 136;
    const maxWSub = s.width - 116;
    const primaryFam = '"PingFang SC","Noto Sans CJK SC",sans-serif';
    const subFam = '"Avenir Next","Helvetica Neue","PingFang SC","Noto Sans",sans-serif';
    const badgeFam = '"Avenir Next","PingFang SC","Noto Sans CJK SC","Noto Sans",sans-serif';
    const yBadge = s.height - 131;
    const yTop = hasBadge ? s.height - 91 : s.height - 96;
    const ySub = hasBadge ? s.height - 46 : s.height - 50;

    const dark = _sampleCaptionDarkCached(s, g, "bi", [yTop, ySub]);

    let badgeHalfW = 0;
    let badgeTopY = Infinity;
    if (hasBadge) {
      g.save();
      g.shadowColor = "transparent";
      g.shadowBlur = 0;
      const bPx = fitSingleCaptionFont(g, effectiveBadge, 13.5, 11.5, s.width - 196, 600, badgeFam);
      g.font = `600 ${bPx}px ${badgeFam}`;
      const mBadge = g.measureText(effectiveBadge);
      const padX = 11;
      const pillH = 22;
      const pillW = Math.ceil(mBadge.width) + padX * 2;
      const x0 = Math.round(s.width / 2 - pillW / 2);
      const y0 = Math.round(yBadge - pillH / 2);
      g.fillStyle = dark ? "rgba(245, 223, 168, 0.14)" : "rgba(28, 56, 51, 0.10)";
      g.strokeStyle = dark ? "rgba(245, 223, 168, 0.42)" : "rgba(28, 56, 51, 0.35)";
      g.lineWidth = 1;
      b_roundRect(g, x0, y0, pillW, pillH, 11);
      g.fill();
      g.stroke();
      g.fillStyle = dark ? "#ebd297" : "#254a48";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillText(effectiveBadge, s.width / 2, yBadge + 0.5);
      g.restore();
      badgeHalfW = pillW / 2;
      badgeTopY = y0;
    }

    g.lineJoin = "round";
    g.shadowColor = dark ? "rgba(0,0,0,.44)" : "rgba(255,253,247,.90)";
    g.shadowBlur = 2;

    const topPx = fitSingleCaptionFont(g, primaryLine, hasBadge ? 30 : 31, 21, maxWPrimary, 700, primaryFam);
    g.font = `700 ${topPx}px ${primaryFam}`;
    const mTop = g.measureText(primaryLine);
    g.lineWidth = 5.2;
    g.strokeStyle = dark ? "rgba(10,20,18,.98)" : "rgba(255,253,247,.98)";
    g.fillStyle = dark ? "#fffdf5" : "#081715";
    g.strokeText(primaryLine, s.width / 2, yTop);
    g.fillText(primaryLine, s.width / 2, yTop);

    const subPx = fitSingleCaptionFont(g, subRaw, 22, 16, maxWSub, 700, subFam);
    g.font = `700 ${subPx}px ${subFam}`;
    g.lineWidth = 4.6;
    g.strokeStyle = dark ? "rgba(10,20,18,.98)" : "rgba(255,253,247,.98)";
    g.fillStyle = dark ? "#f5dfa8" : "#1c3833";
    g.strokeText(subRaw, s.width / 2, ySub);
    g.fillText(subRaw, s.width / 2, ySub);
    const mSub = g.measureText(subRaw);

    g.shadowColor = "transparent";
    g.shadowBlur = 0;
    const pad = 5.2 / 2 + 5;
    const left = Math.max(
      badgeHalfW,
      Math.max(mTop.width / 2, mTop.actualBoundingBoxLeft),
      Math.max(mSub.width / 2, mSub.actualBoundingBoxLeft),
    ) + pad;
    const right = Math.max(
      badgeHalfW,
      Math.max(mTop.width / 2, mTop.actualBoundingBoxRight),
      Math.max(mSub.width / 2, mSub.actualBoundingBoxRight),
    ) + pad;
    const top = Math.min(
      badgeTopY,
      yTop - Math.ceil(topPx * 0.62) - pad,
      yTop - mTop.actualBoundingBoxAscent - pad,
    );
    const bottom = Math.max(ySub + Math.ceil(subPx * 0.56) + pad, ySub + mSub.actualBoundingBoxDescent + pad);
    const rect = {
      x: s.width / 2 - left,
      y: top,
      w: left + right,
      h: bottom - top,
      name: hasBadge ? `[${effectiveBadge}] ${primaryLine}\n${subRaw}` : `${primaryLine}\n${subRaw}`,
    };
    g.restore();
    return rect;
  }
  g.save();
  g.font = '700 38px "PingFang SC",sans-serif';
  g.textAlign = "center";
  g.textBaseline = "middle";
  const hardMaxW = s.width - 120;
  const targetW = Math.min(hardMaxW, 820);
  const lines = c.text
    .split(/\r\n|\r|\n/)
    .flatMap((raw) => wrapCaptionLine(g, raw, targetW, hardMaxW));
  const lineHeight = 52;
  const hasSingleLineEv = evidenceRaw.length > 0 && lines.length === 1;
  const firstY = (hasSingleLineEv ? s.height - 54 : s.height - 58) - (lines.length - 1) * lineHeight;
  const dark = _sampleCaptionDarkCached(
    s,
    g,
    "mo",
    lines.map((_, i) => firstY + i * lineHeight),
  );
  let evHalfW = 0;
  let evTopY = Infinity;
  if (hasSingleLineEv) {
    const evInfo = _drawEvidenceMicroPill(s, g, evidenceRaw, s.height - 114, dark);
    evHalfW = evInfo.halfW;
    evTopY = evInfo.topY;
  }
  g.font = '700 38px "PingFang SC",sans-serif';
  const metrics = lines.map((line) => g.measureText(line));
  g.lineJoin = "round";
  g.lineWidth = 5.8;
  g.strokeStyle = dark ? "rgba(10,20,18,.98)" : "rgba(255,253,247,.98)";
  g.fillStyle = dark ? "#fffdf5" : "#081715";
  g.shadowColor = dark ? "rgba(0,0,0,.42)" : "rgba(255,253,247,.90)";
  g.shadowBlur = 2;
  lines.forEach((line, i) => {
    const y = firstY + i * lineHeight;
    g.strokeText(line, s.width / 2, y);
    g.fillText(line, s.width / 2, y);
  });
  g.shadowColor = "transparent";
  g.shadowBlur = 0;
  const blurPad = 4;
  const pad = 5.8 / 2 + blurPad;
  const left = Math.max(evHalfW, ...metrics.map((m) => Math.max(m.width / 2, m.actualBoundingBoxLeft))) + pad;
  const right = Math.max(evHalfW, ...metrics.map((m) => Math.max(m.width / 2, m.actualBoundingBoxRight))) + pad;
  const top = Math.min(evTopY, firstY-20, ...metrics.map((m, i) => firstY+i*lineHeight-m.actualBoundingBoxAscent-pad));
  const bottom = Math.max(s.height-42, ...metrics.map((m, i) => firstY+i*lineHeight+m.actualBoundingBoxDescent+pad));
  const rect = { x: s.width/2-left, y: top,
    w: left+right, h: bottom-top, name: c.text };
  g.restore();
  return rect;
}

export interface ScholarlyNoteOptions {
  rightX?: number;
  y?: number;
  maxChars?: number;
}

/**
 * Render an unobtrusive upper-right scholarly primary-source micro-caption pill (16px, <= 28 chars).
 * Automatically hidden on clean export passes or when text is empty.
 */
export function drawTopScholarlyNote(
  s: Stage,
  note: string,
  opts: ScholarlyNoteOptions = {},
): void {
  if (!note || (s as any).clean === true) return;
  const maxChars = opts.maxChars ?? 28;
  const trimmed = Array.from(note.trim()).slice(0, maxChars).join("");
  if (!trimmed) return;
  const rightX = opts.rightX ?? 1236;
  const y = opts.y ?? 38;
  const drawPill = () => {
    const g = s.g;
    if (_canBlitOverlay(g)) {
      const pKey = `${trimmed}|${rightX}|${y}`;
      let cached = _scholarlyPillCache.get(pKey);
      if (!cached) {
        const tmpW = 760;
        const tmpH = 48;
        const off = _makeOverlayOffscreen(tmpW, tmpH);
        const ox = off?.getContext("2d");
        if (off && ox) {
          ox.save();
          ox.font = '600 16px "Noto Sans SC", "PingFang SC", sans-serif';
          const textW = Math.ceil(ox.measureText(trimmed).width);
          const padX = 12;
          const pillH = 26;
          const pillW = textW + padX * 2;
          const x0 = tmpW - pillW - 4;
          const y0 = Math.round(tmpH / 2 - pillH / 2);
          ox.fillStyle = "rgba(28, 36, 43, 0.72)";
          ox.strokeStyle = "rgba(255, 243, 216, 0.38)";
          ox.lineWidth = 1;
          b_roundRect(ox, x0, y0, pillW, pillH, 13);
          ox.fill();
          ox.stroke();
          ox.fillStyle = "#fff3d8";
          ox.textAlign = "center";
          ox.textBaseline = "middle";
          ox.fillText(trimmed, x0 + pillW / 2, tmpH / 2 + 0.5);
          ox.restore();
          cached = { canvas: off, ox: rightX - (tmpW - 4), oy: Math.round(y - tmpH / 2) };
          _setBounded(_scholarlyPillCache, pKey, cached, _OVERLAY_CACHE_MAX);
        }
      } else {
        _scholarlyPillCache.delete(pKey);
        _scholarlyPillCache.set(pKey, cached);
      }
      if (cached) {
        g.save();
        if (typeof g.setTransform === "function") g.setTransform(1, 0, 0, 1, 0, 0);
        g.drawImage(cached.canvas, cached.ox, cached.oy);
        g.restore();
        return;
      }
    }
    g.save();
    if (typeof g.setTransform === "function") g.setTransform(1, 0, 0, 1, 0, 0);
    g.font = '600 16px "Noto Sans SC", "PingFang SC", sans-serif';
    const textW = Math.ceil(g.measureText(trimmed).width);
    const padX = 12;
    const pillH = 26;
    const pillW = textW + padX * 2;
    const x0 = rightX - pillW;
    const y0 = y - pillH / 2;
    g.fillStyle = "rgba(28, 36, 43, 0.72)";
    g.strokeStyle = "rgba(255, 243, 216, 0.38)";
    g.lineWidth = 1;
    b_roundRect(g, x0, y0, pillW, pillH, 13);
    g.fill();
    g.stroke();
    g.fillStyle = "#fff3d8";
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.fillText(trimmed, x0 + pillW / 2, y + 0.5);
    g.restore();
  };
  if (typeof (s as any).screen === "function") {
    (s as any).screen(drawPill);
  } else {
    drawPill();
  }
}

function b_roundRect(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
): void {
  g.beginPath();
  if (typeof g.roundRect === "function") {
    g.roundRect(x, y, w, h, r);
  } else {
    g.rect(x, y, w, h);
  }
}
