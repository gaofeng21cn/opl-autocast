// Headless Rust-Skia frame worker for paper_theatre `dist/film.js` projects.
// Supports BOTH one-shot mode (`workerData.projectRoot` set at startup) AND persistent warm-pool mode
// (`msg.type === 'load_project'`, keeping Node V8 + native `skia-canvas` + system FontMgr + LRU asset cache warm across episodes).
//
// Performance upgrades (v0.5.0):
// 1. Pre-decodes encoded images (WebP/PNG/JPEG) once into raw raster `Canvas` bitmaps so Skia never
//    re-runs `VP8LDecodeImage` / PNG inflation on every animation frame (+31% single-thread FPS).
// 2. Bounded dual-limit LRU image cache (entry count + byte budget) keyed by `(dev, ino, size, mtimeMs)`.
// 3. Bounded `vm.Script` compilation cache keyed by content SHA-256 (plus optional `dist/kit.js` + `dist/episode.js`).
// 4. Optional `SharedArrayBuffer` ring-buffer frame return (`type: 'frame_slot'`) eliminating per-frame 3.7 MB allocations.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { parentPort, workerData } from 'node:worker_threads';
import { Canvas, loadImage } from 'skia-canvas';
import { loadCompiledPosixShmAddon } from './opl_posix_shm_loader.mjs';

const posixShmAddon = workerData?.shmAddonPath
  ? loadCompiledPosixShmAddon(workerData.shmAddonPath)
  : null;

const IMAGE_CACHE_MAX_ENTRIES = 128;
const IMAGE_CACHE_MAX_BYTES = 256 * 1024 * 1024;
const SCRIPT_CACHE_MAX_ENTRIES = 8;

const globalImageCache = new Map(); // key -> { drawable, width, height, bytes }
let globalImageCacheBytes = 0;
const globalScriptCache = new Map(); // sha256 -> { script, filename }

function cacheGetImage(key) {
  const entry = globalImageCache.get(key);
  if (!entry) return null;
  globalImageCache.delete(key);
  globalImageCache.set(key, entry);
  return entry;
}

function cacheSetImage(key, entry) {
  if (globalImageCache.has(key)) {
    const prev = globalImageCache.get(key);
    globalImageCacheBytes = Math.max(0, globalImageCacheBytes - (prev?.bytes || 0));
    globalImageCache.delete(key);
  }
  globalImageCache.set(key, entry);
  globalImageCacheBytes += entry.bytes || 0;
  while (
    globalImageCache.size > IMAGE_CACHE_MAX_ENTRIES
    || (globalImageCache.size > 1 && globalImageCacheBytes > IMAGE_CACHE_MAX_BYTES)
  ) {
    const oldestKey = globalImageCache.keys().next().value;
    const oldest = globalImageCache.get(oldestKey);
    globalImageCacheBytes = Math.max(0, globalImageCacheBytes - (oldest?.bytes || 0));
    globalImageCache.delete(oldestKey);
  }
}

function getCompiledScript(filePath) {
  const code = fs.readFileSync(filePath, 'utf8');
  const sha = crypto.createHash('sha256').update(code).digest('hex');
  const hit = globalScriptCache.get(sha);
  if (hit) {
    globalScriptCache.delete(sha);
    globalScriptCache.set(sha, hit);
    return hit.script;
  }
  const script = new vm.Script(code, { filename: filePath });
  if (globalScriptCache.size >= SCRIPT_CACHE_MAX_ENTRIES) {
    const oldest = globalScriptCache.keys().next().value;
    globalScriptCache.delete(oldest);
  }
  globalScriptCache.set(sha, { script, filename: filePath });
  return script;
}

function predecodeToRasterCanvas(im) {
  const w = Math.max(1, Math.round(im.width || 1));
  const h = Math.max(1, Math.round(im.height || 1));
  // Drawing an encoded SkImage into a CPU Canvas and round-tripping pixels through getImageData/putImageData
  // materializes a flat uncompressed raster SkBitmap so repeated drawImage() calls skip VP8L/PNG decoding forever.
  const scratch = new Canvas(w, h);
  scratch.gpu = false;
  const sctx = scratch.getContext('2d');
  sctx.drawImage(im, 0, 0, w, h);
  const pixels = sctx.getImageData(0, 0, w, h);
  const flat = new Canvas(w, h);
  flat.gpu = false;
  flat.getContext('2d').putImageData(pixels, 0, 0);
  return { drawable: flat, width: w, height: h, bytes: w * h * 4 };
}

function unwrapDrawable(obj) {
  return obj && obj.__skiaNative ? obj.__skiaNative : obj;
}

function wrapContext2D(ctx) {
  if (!ctx || ctx.__oplWrapped) return ctx;
  const origDrawImage = ctx.drawImage.bind(ctx);
  ctx.drawImage = function wrappedDrawImage(src, ...args) {
    return origDrawImage(unwrapDrawable(src), ...args);
  };
  if (typeof ctx.createPattern === 'function') {
    const origCreatePattern = ctx.createPattern.bind(ctx);
    ctx.createPattern = function wrappedCreatePattern(src, rep) {
      return origCreatePattern(unwrapDrawable(src), rep);
    };
  }
  if (typeof ctx.roundRect !== 'function') {
    ctx.roundRect = function fallbackRoundRect(x, y, w, h, r = 0) {
      const rad = Array.isArray(r) ? Number(r[0] || 0) : Number(r || 0);
      const rr = Math.max(0, Math.min(rad, Math.abs(w) / 2, Math.abs(h) / 2));
      ctx.moveTo(x + rr, y);
      ctx.arcTo(x + w, y, x + w, y + h, rr);
      ctx.arcTo(x + w, y + h, x, y + h, rr);
      ctx.arcTo(x, y + h, x, y, rr);
      ctx.arcTo(x, y, x + w, y, rr);
      ctx.closePath();
    };
  }
  Object.defineProperty(ctx, '__oplWrapped', { value: true, enumerable: false });
  return ctx;
}

function createCanvasWrapper(w, h, useGpu, isMain = false) {
  const native = new Canvas(w, h);
  native.gpu = Boolean(useGpu);
  let cachedCtx = null;
  let dirty = true;
  let cleanDraws = 0;
  let flat = null;
  return {
    __skiaNative: native,
    get width() { return native.width; },
    set width(v) { native.width = Math.max(1, Number(v) || 1); dirty = true; cleanDraws = 0; flat = null; },
    get height() { return native.height; },
    set height(v) { native.height = Math.max(1, Number(v) || 1); dirty = true; cleanDraws = 0; flat = null; },
    get gpu() { return native.gpu; },
    set gpu(v) { native.gpu = Boolean(v); },
    _getDrawable() {
      if (isMain) return native;
      // Animated offscreen canvases mutated per frame draw directly from `native` (zero getImageData/putImageData thrash);
      // static offscreen canvases reused across 2+ consecutive frames without mutation flatten once into reusable `flat`.
      if (dirty) {
        dirty = false;
        cleanDraws = 1;
        return native;
      }
      cleanDraws += 1;
      if (cleanDraws === 2 || !flat) {
        if (!flat || flat.width !== native.width || flat.height !== native.height) {
          flat = new Canvas(native.width, native.height);
          flat.gpu = false;
        }
        flat.getContext('2d').putImageData(
          native.getContext('2d').getImageData(0, 0, native.width, native.height),
          0,
          0,
        );
      }
      return flat;
    },
    getContext(type) {
      if (type !== '2d') return null;
      if (!cachedCtx) {
        const ctx = wrapContext2D(native.getContext('2d'));
        if (!isMain && !ctx.__oplDirtyTracked) {
          const origDI = ctx.drawImage.bind(ctx);
          ctx.drawImage = (src, ...args) => {
            dirty = true;
            cleanDraws = 0;
            return origDI(src && src._getDrawable ? src._getDrawable() : src, ...args);
          };
          for (const fn of ['fillRect', 'strokeRect', 'clearRect', 'fill', 'stroke', 'fillText', 'strokeText', 'putImageData']) {
            if (typeof ctx[fn] === 'function') {
              const orig = ctx[fn].bind(ctx);
              ctx[fn] = (...args) => { dirty = true; cleanDraws = 0; return orig(...args); };
            }
          }
          Object.defineProperty(ctx, '__oplDirtyTracked', { value: true, enumerable: false });
        } else if (isMain && !ctx.__oplMainUnwrap) {
          const origDI = ctx.drawImage.bind(ctx);
          ctx.drawImage = (src, ...args) => origDI(src && src._getDrawable ? src._getDrawable() : src, ...args);
          Object.defineProperty(ctx, '__oplMainUnwrap', { value: true, enumerable: false });
        }
        cachedCtx = ctx;
      }
      return cachedCtx;
    },
    toBufferSync(format, opts) { return native.toBufferSync(format, opts); },
    setAttribute() {},
    getAttribute() { return null; },
    addEventListener() {},
    removeEventListener() {},
    style: {},
    classList: { add() {}, remove() {}, contains() { return false; } },
  };
}

function createMockElement(tagName) {
  return {
    tagName: String(tagName || 'div').toUpperCase(),
    value: '',
    textContent: '',
    innerHTML: '',
    href: '',
    type: '',
    id: '',
    checked: false,
    inert: false,
    style: {},
    children: [],
    setAttribute() {},
    getAttribute() { return null; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(node) { this.children.push(node); return node; },
    addEventListener() {},
    removeEventListener() {},
    pause() {},
    play() { return Promise.resolve(); },
    classList: { add() {}, remove() {}, contains() { return false; } },
  };
}

class HeadlessDOMException extends Error {
  constructor(message = '', name = 'Error') {
    super(message);
    this.name = name;
  }
}

let activeSession = null;

async function loadProjectSession(spec) {
  const projectReal = fs.realpathSync(spec.projectRoot);
  const filmBundlePath = path.resolve(spec.filmBundlePath || path.join(projectReal, 'dist/film.js'));
  const kitBundlePath = path.join(projectReal, 'dist/kit.js');
  const episodeBundlePath = path.join(projectReal, 'dist/episode.js');
  const useSplitBundle = fs.existsSync(kitBundlePath) && fs.existsSync(episodeBundlePath) && !spec.filmBundleExplicit;
  const width = Number(spec.width || 1280);
  const height = Number(spec.height || 720);
  const fps = Number(spec.fps || 24);
  const timeOffsetSec = Number(spec.timeOffsetSec ?? spec.time_offset_sec ?? 0) || 0;
  const useGpu = Boolean(spec.useGpu);
  const clean = Boolean(spec.clean);
  const cacheDir = spec.cacheDir || '';

  function resolveLocalAsset(rawSrc) {
    if (!rawSrc || typeof rawSrc !== 'string') return null;
    if (/^data:image\//i.test(rawSrc)) return { kind: 'data', value: rawSrc };
    const stripped = decodeURIComponent(rawSrc.split('?')[0].split('#')[0]).replace(/^\/+/, '');
    const candidate = path.resolve(projectReal, stripped);
    if (!fs.existsSync(candidate)) {
      throw new Error(`Skia worker 找不到素材: ${rawSrc} -> ${candidate}`);
    }
    const real = fs.realpathSync(candidate);
    const rel = path.relative(projectReal, real);
    if (rel.startsWith('..') || path.isAbsolute(rel)) {
      throw new Error(`素材路径越界被拒绝: ${rawSrc}`);
    }
    return { kind: 'file', value: real };
  }

  class HeadlessImage {
    constructor() {
      this._src = '';
      this._native = null;
      this.complete = false;
      this.naturalWidth = 0;
      this.naturalHeight = 0;
      this.width = 0;
      this.height = 0;
      this.onload = null;
      this.onerror = null;
      this._loadPromise = null;
    }
    get __skiaNative() { return this._native; }
    get src() { return this._src; }
    set src(val) {
      this._src = String(val || '');
      this.complete = false;
      this._loadPromise = this._doLoad(this._src);
    }
    async _doLoad(raw) {
      try {
        const resolved = resolveLocalAsset(raw);
        if (!resolved) throw new Error(`空素材路径: ${raw}`);
        let entry;
        if (resolved.kind === 'data') {
          const comma = resolved.value.indexOf(',');
          const b64 = comma >= 0 ? resolved.value.slice(comma + 1) : '';
          const cacheKey = 'data:' + crypto.createHash('sha1').update(b64).digest('hex');
          entry = cacheGetImage(cacheKey);
          if (!entry) {
            const im = await loadImage(Buffer.from(b64, 'base64'));
            entry = predecodeToRasterCanvas(im);
            cacheSetImage(cacheKey, entry);
          }
        } else {
          const st = fs.statSync(resolved.value);
          // Key by (dev, ino, size, mtimeMs) so CAS hardlinks share pre-decoded Skia bitmaps in O(1)!
          const cacheKey = `ino:${st.dev}:${st.ino}:${st.size}:${Math.trunc(st.mtimeMs)}`;
          entry = cacheGetImage(cacheKey);
          if (!entry) {
            const im = await loadImage(fs.readFileSync(resolved.value));
            entry = predecodeToRasterCanvas(im);
            cacheSetImage(cacheKey, entry);
          }
        }
        this._native = entry.drawable;
        this.naturalWidth = entry.width;
        this.naturalHeight = entry.height;
        this.width = entry.width;
        this.height = entry.height;
        this.complete = true;
        if (typeof this.onload === 'function') this.onload();
      } catch (err) {
        this.complete = true;
        if (typeof this.onerror === 'function') this.onerror(err);
        else throw err;
      }
    }
    decode() {
      return this._loadPromise || Promise.resolve();
    }
  }

  class HeadlessOffscreenCanvas {
    constructor(w, h) {
      this._inner = createCanvasWrapper(w, h, useGpu, false);
      this.__skiaNative = this._inner.__skiaNative;
    }
    _getDrawable() { return this._inner._getDrawable(); }
    get width() { return this._inner.width; }
    set width(v) { this._inner.width = v; }
    get height() { return this._inner.height; }
    set height(v) { this._inner.height = v; }
    getContext(type) { return this._inner.getContext(type); }
  }

  const mainCanvas = createCanvasWrapper(width, height, useGpu, true);
  const navEl = createMockElement('nav');
  const voiceEl = createMockElement('audio');
  const playEl = createMockElement('button');
  const seekEl = createMockElement('input');

  const doc = {
    fonts: { ready: Promise.resolve(), status: 'loaded', check: () => true },
    images: [],
    head: createMockElement('head'),
    body: createMockElement('body'),
    readyState: 'complete',
    querySelector(selector) {
      if (selector === '#film' || selector === 'canvas') return mainCanvas;
      if (selector === 'nav') return navEl;
      if (selector === '#voice') return voiceEl;
      if (selector === '#play') return playEl;
      if (selector === '#seek') return seekEl;
      return createMockElement('div');
    },
    querySelectorAll() { return []; },
    createElement(tag) {
      if (String(tag).toLowerCase() === 'canvas') return createCanvasWrapper(width, height, useGpu, false);
      return createMockElement(tag);
    },
    createTextNode(text) { return { textContent: String(text || '') }; },
  };

  const win = {
    __headlessRender: true,
    __cacheDir: cacheDir,
    devicePixelRatio: 1,
    document: doc,
    location: { search: clean ? '?clean=1' : '', href: clean ? 'index.html?clean=1' : 'index.html' },
    navigator: { userAgent: 'OPL-Rust-Skia-Renderer/0.5' },
    performance,
    console,
    URL,
    URLSearchParams,
    Intl,
    Math,
    Date,
    Map,
    Set,
    Promise,
    ArrayBuffer,
    Uint8Array,
    Uint8ClampedArray,
    Float32Array,
    Float64Array,
    Int32Array,
    DataView,
    JSON,
    Error,
    TypeError,
    RangeError,
    Number,
    String,
    Boolean,
    Object,
    Array,
    RegExp,
    Symbol,
    DOMException: HeadlessDOMException,
    Image: HeadlessImage,
    OffscreenCanvas: HeadlessOffscreenCanvas,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    setTimeout,
    clearTimeout,
    addEventListener() {},
    removeEventListener() {},
  };
  win.window = win;
  win.self = win;
  win.globalThis = win;

  const ctx = vm.createContext(win);
  if (useSplitBundle) {
    getCompiledScript(kitBundlePath).runInContext(ctx);
    getCompiledScript(episodeBundlePath).runInContext(ctx);
  } else {
    getCompiledScript(filmBundlePath).runInContext(ctx);
  }
  if (win.__ready) {
    await win.__ready;
  }
  if (typeof win.__seek !== 'function') {
    throw new Error('dist/film.js 未导出 window.__seek(t)');
  }
  const shmBuffer = spec.shmBuffer instanceof SharedArrayBuffer ? spec.shmBuffer : null;
  const posixShmHandle = (posixShmAddon && Number.isInteger(spec.posixShmHandle) && spec.posixShmHandle > 0)
    ? spec.posixShmHandle
    : 0;
  const frameBytes = Number(spec.frameBytes || (width * height * 4));
  return { win, mainCanvas, width, height, fps, timeOffsetSec, shmBuffer, posixShmHandle, frameBytes };
}

let shuttingDown = false;
parentPort.on('message', async (msg) => {
  if (msg.type === 'stop') {
    shuttingDown = true;
    process.exit(0);
  }
  if (msg.type === 'unload_project') {
    activeSession = null;
    parentPort.postMessage({ type: 'unloaded', jobId: msg.jobId || null });
    return;
  }
  if (msg.type === 'load_project') {
    try {
      activeSession = await loadProjectSession(msg);
      parentPort.postMessage({
        type: 'ready',
        jobId: msg.jobId || null,
        rendererId: activeSession.win.__rendererId || 'canvas2d',
        styleId: activeSession.win.__styleId || null,
        cuts: activeSession.win.__cuts || [],
        duration: activeSession.win.__total || null,
      });
    } catch (err) {
      activeSession = null;
      parentPort.postMessage({
        type: 'fatal',
        jobId: msg.jobId || null,
        message: err?.stack || err?.message || String(err),
      });
    }
    return;
  }
  if (msg.type === 'render_frame') {
    if (shuttingDown || !activeSession) return;
    const { frame, jobId, slotIdx } = msg;
    try {
      const { win, mainCanvas, width, height, fps, timeOffsetSec, shmBuffer, posixShmHandle, frameBytes } = activeSession;
      const t = timeOffsetSec === 0 ? (frame / fps) : (timeOffsetSec + frame / fps);
      const mctx = mainCanvas.getContext('2d');
      mctx.setTransform(1, 0, 0, 1, 0, 0);
      mctx.clearRect(0, 0, width, height);
      win.__seek(t);
      const rawBuf = mainCanvas.toBufferSync('raw');
      if (posixShmHandle > 0 && posixShmAddon && Number.isInteger(slotIdx) && slotIdx >= 0 && rawBuf.byteLength === frameBytes) {
        posixShmAddon.writeShmSlot(posixShmHandle, slotIdx * frameBytes, rawBuf);
        parentPort.postMessage({
          type: 'frame_shm',
          jobId: jobId || null,
          frame,
          slotIdx,
          shot: win.__state?.shot || null,
          time: t,
        });
        return;
      }
      if (shmBuffer && Number.isInteger(slotIdx) && slotIdx >= 0 && rawBuf.byteLength === frameBytes) {
        const target = new Uint8Array(shmBuffer, slotIdx * frameBytes, frameBytes);
        target.set(rawBuf);
        parentPort.postMessage({
          type: 'frame_slot',
          jobId: jobId || null,
          frame,
          slotIdx,
          shot: win.__state?.shot || null,
          time: t,
        });
        return;
      }
      if (rawBuf.byteOffset === 0 && rawBuf.byteLength === rawBuf.buffer.byteLength) {
        parentPort.postMessage(
          {
            type: 'frame',
            jobId: jobId || null,
            frame,
            shot: win.__state?.shot || null,
            time: t,
            data: rawBuf.buffer,
          },
          [rawBuf.buffer],
        );
      } else {
        const copy = new Uint8Array(rawBuf.byteLength);
        copy.set(rawBuf);
        parentPort.postMessage(
          {
            type: 'frame',
            jobId: jobId || null,
            frame,
            shot: win.__state?.shot || null,
            time: t,
            data: copy.buffer,
          },
          [copy.buffer],
        );
      }
    } catch (err) {
      parentPort.postMessage({
        type: 'error',
        jobId: jobId || null,
        frame,
        message: err?.stack || err?.message || String(err),
      });
    }
  }
});

// One-shot compatibility mode (`skia_raw_stream.mjs`) vs persistent warm-pool mode (`workerData.poolMode === true`)
if (workerData && workerData.poolMode) {
  // Pre-warm Skia FontMgr & Canvas rasterizer once at pool boot
  const warm = new Canvas(32, 32);
  const wctx = warm.getContext('2d');
  wctx.font = '600 14px sans-serif';
  wctx.fillText('OPL', 2, 18);
  warm.toBufferSync('raw');
  parentPort.postMessage({ type: 'pool_worker_warm' });
} else if (workerData && workerData.projectRoot) {
  loadProjectSession(workerData)
    .then((sess) => {
      activeSession = sess;
      parentPort.postMessage({
        type: 'ready',
        rendererId: sess.win.__rendererId || 'canvas2d',
        requestedStyleId: sess.win.__requestedStyleId || sess.win.__score?.style?.styleId || null,
        styleId: sess.win.__styleId || null,
        cuts: sess.win.__cuts || [],
        duration: sess.win.__total || null,
      });
    })
    .catch((err) => {
      parentPort.postMessage({
        type: 'fatal',
        message: err?.stack || err?.message || String(err),
      });
    });
}
