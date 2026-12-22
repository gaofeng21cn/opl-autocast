// Headless Rust-Skia frame worker for paper_theatre `dist/film.js` projects.
// Supports BOTH one-shot mode (`workerData.projectRoot` set at startup) AND persistent warm-pool mode
// (`msg.type === 'load_project'`, keeping Node V8 + native `skia-canvas` + system FontMgr + LRU asset cache warm across episodes).
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { parentPort, workerData } from 'node:worker_threads';
import { Canvas, loadImage } from 'skia-canvas';

const IMAGE_CACHE_MAX = 256;
const globalImageCache = new Map(); // key: sha256 or realpath+mtime+size -> skia Image

function cacheSetBounded(key, img) {
  if (globalImageCache.has(key)) globalImageCache.delete(key);
  globalImageCache.set(key, img);
  while (globalImageCache.size > IMAGE_CACHE_MAX) {
    const oldest = globalImageCache.keys().next().value;
    globalImageCache.delete(oldest);
  }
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
  let flat = null;
  return {
    __skiaNative: native,
    get width() { return native.width; },
    set width(v) { native.width = Math.max(1, Number(v) || 1); dirty = true; flat = null; },
    get height() { return native.height; },
    set height(v) { native.height = Math.max(1, Number(v) || 1); dirty = true; flat = null; },
    get gpu() { return native.gpu; },
    set gpu(v) { native.gpu = Boolean(v); },
    _getDrawable() {
      if (isMain) return native;
      if (dirty || !flat) {
        const f = new Canvas(native.width, native.height);
        f.gpu = false;
        f.getContext('2d').putImageData(
          native.getContext('2d').getImageData(0, 0, native.width, native.height),
          0,
          0,
        );
        flat = f;
        dirty = false;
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
            return origDI(src && src._getDrawable ? src._getDrawable() : src, ...args);
          };
          for (const fn of ['fillRect', 'strokeRect', 'clearRect', 'fill', 'stroke', 'fillText', 'strokeText', 'putImageData']) {
            if (typeof ctx[fn] === 'function') {
              const orig = ctx[fn].bind(ctx);
              ctx[fn] = (...args) => { dirty = true; return orig(...args); };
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
  const width = Number(spec.width || 1280);
  const height = Number(spec.height || 720);
  const fps = Number(spec.fps || 24);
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
        let nativeImg;
        if (resolved.kind === 'data') {
          const comma = resolved.value.indexOf(',');
          const b64 = comma >= 0 ? resolved.value.slice(comma + 1) : '';
          const cacheKey = 'data:' + crypto.createHash('sha1').update(b64).digest('hex');
          nativeImg = globalImageCache.get(cacheKey);
          if (!nativeImg) {
            nativeImg = await loadImage(Buffer.from(b64, 'base64'));
            cacheSetBounded(cacheKey, nativeImg);
          }
        } else {
          const st = fs.statSync(resolved.value);
          // Key by (dev, ino, size, mtimeMs) so CAS hardlinks share decoded Skia bitmaps in O(1)!
          const cacheKey = `ino:${st.dev}:${st.ino}:${st.size}:${Math.trunc(st.mtimeMs)}`;
          nativeImg = globalImageCache.get(cacheKey);
          if (!nativeImg) {
            nativeImg = await loadImage(fs.readFileSync(resolved.value));
            cacheSetBounded(cacheKey, nativeImg);
          }
        }
        this._native = nativeImg;
        this.naturalWidth = nativeImg.width;
        this.naturalHeight = nativeImg.height;
        this.width = nativeImg.width;
        this.height = nativeImg.height;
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
    navigator: { userAgent: 'OPL-Rust-Skia-Renderer/1.2' },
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

  const code = fs.readFileSync(filmBundlePath, 'utf8');
  const ctx = vm.createContext(win);
  vm.runInContext(code, ctx, { filename: filmBundlePath });
  if (win.__ready) {
    await win.__ready;
  }
  if (typeof win.__seek !== 'function') {
    throw new Error('dist/film.js 未导出 window.__seek(t)');
  }
  return { win, mainCanvas, width, height, fps };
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
    const { frame, jobId } = msg;
    try {
      const { win, mainCanvas, width, height, fps } = activeSession;
      const t = frame / fps;
      const mctx = mainCanvas.getContext('2d');
      mctx.setTransform(1, 0, 0, 1, 0, 0);
      mctx.clearRect(0, 0, width, height);
      win.__seek(t);
      const rawBuf = mainCanvas.toBufferSync('raw');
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
