// Three.js NPR 3D Engine Plugin v3.0.0 (`raw_rgba_stream`):
// - Exposes `/sdk.mjs` (`createToonStudio`, `makeToon`, `projectToScreen`, `drawCallout`, `drawHeader`)
// - Mounts sandboxed `engine_params.scene_script` at `/custom_scene.mjs` (or built-in `templates/*.mjs`)
// - Injects `opl.theme_tokens.v1`, supports `transparent: true` (real RGBA WebGL alpha) & `chrome_mode: "external"`
// - Supports optional `OPL_THREE_WARM_POOL=1` BrowserContext warm pool with automatic Fail-Open fallback.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolveSandboxedScriptPath, resolveThemeTokens } from '../shared/theme_tokens.mjs';
import { buildChromiumLaunchOptions } from './browser_launch.mjs';

const ENGINE_DIR = path.dirname(fileURLToPath(import.meta.url));
const SDK_PATH = path.join(ENGINE_DIR, 'sdk.mjs');
const WARM_POOL_SCRIPT = path.join(ENGINE_DIR, 'warm_pool.mjs');

const cfgPath = process.argv[2];
if (!cfgPath) {
  console.error('Usage: node producer.mjs <stream_cfg.json>');
  process.exit(1);
}
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(ENGINE_DIR, '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json'));
const { chromium } = req('playwright');
const { WebSocketServer } = req('ws');

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const TIME_OFFSET = Number(cfg.time_offset_sec || 0);
const params = cfg.engine_params || {};
const projectRoot = path.resolve(String(cfg.project_root || cfg.project_dir || params.project_root || process.cwd()));

const transparent = Boolean(cfg.alpha || params.transparent);
const legacyInset = Boolean(params.stage_inset);
const chromeMode = String(params.chrome_mode || (legacyInset ? 'legacy_inset' : 'external'));
const tokens = resolveThemeTokens(
  params.theme_preset || 'papercut_warm',
  cfg.theme_tokens || null,
  params.theme_tokens || null,
);

const BUILTIN_TEMPLATES = {
  optic_pathway: path.join(ENGINE_DIR, 'templates/optic_pathway.mjs'),
  receptor_antagonist: path.join(ENGINE_DIR, 'templates/receptor_antagonist.mjs'),
};

let resolvedSceneFile;
let sceneLabel;
if (typeof params.scene_script === 'string' && params.scene_script.trim()) {
  resolvedSceneFile = resolveSandboxedScriptPath(params.scene_script, projectRoot, ENGINE_DIR, {
    mustExist: true,
    allowedExtensions: ['.mjs', '.js'],
  });
  sceneLabel = `custom:${params.scene_script.trim()}`;
} else {
  const tplName = String(params.template || 'optic_pathway').trim();
  resolvedSceneFile = BUILTIN_TEMPLATES[tplName] || BUILTIN_TEMPLATES.optic_pathway;
  sceneLabel = `template:${tplName}`;
}

const THREE_BUILD_DIR = path.join(wbDir, 'node_modules/three/build');
const bodyBgCss = transparent ? 'transparent' : (tokens?.palette?.bg0 || '#F1EFE4');

const SCENE_HTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<style>html,body{margin:0;padding:0;overflow:hidden;background:${bodyBgCss};width:${W}px;height:${H}px}canvas{display:block;position:absolute;left:0;top:0}</style>
</head><body><canvas id="gl" width="${W}" height="${H}"></canvas><canvas id="hud" width="${W}" height="${H}"></canvas>
<script type="module">
import { createToonStudio } from '/sdk.mjs';
import * as CustomMod from '/custom_scene.mjs';

const W = ${W}, H = ${H}, TOTAL_DUR = ${TOTAL_DUR};
const PARAMS = ${JSON.stringify(params)};
const TOKENS = ${JSON.stringify(tokens)};
const TRANSPARENT = ${JSON.stringify(transparent)};
const CHROME_MODE = ${JSON.stringify(chromeMode)};

const studio = createToonStudio({
  width: W,
  height: H,
  tokens: TOKENS,
  transparent: TRANSPARENT,
  fov: CHROME_MODE === 'legacy_inset' ? 34 : Number(PARAMS.fov || 36),
  chromeMode: CHROME_MODE,
});

const createFn = CustomMod.createScene || CustomMod.default;
if (typeof createFn !== 'function') {
  throw new Error('custom_scene.mjs must export createScene(studio, params)');
}
const sceneController = await createFn(studio, PARAMS);

let ws = null;
window.__connectWs = async (wsUrl) => {
  await new Promise((resolve, reject) => {
    ws = new WebSocket(wsUrl);
    ws.binaryType = 'arraybuffer';
    ws.onopen = resolve;
    ws.onerror = reject;
  });
};
window.__renderAndSend = (frameIdx, t) => {
  if (sceneController && typeof sceneController.update === 'function') {
    sceneController.update(t, TOTAL_DUR);
  } else {
    studio.render();
  }
  const img = studio.compositeRgba();
  const pkt = new Uint8Array(4 + img.data.byteLength);
  new DataView(pkt.buffer).setUint32(0, frameIdx, true);
  pkt.set(new Uint8Array(img.data.buffer, img.data.byteOffset, img.data.byteLength), 4);
  ws.send(pkt.buffer);
};
window.__flushAndCloseWs = async () => {
  if (!ws) return;
  while (ws.bufferedAmount > 0) {
    await new Promise((r) => setTimeout(r, 5));
  }
};
window.__ready = true;
</script></body></html>`;

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => {
    process.stdout.once('drain', resolve);
    process.stdout.once('error', reject);
  });
}

function getWarmPoolSocketPath() {
  if (process.env.OPL_THREE_WARM_POOL_SOCKET) {
    return process.env.OPL_THREE_WARM_POOL_SOCKET;
  }
  const uid = typeof os.userInfo === 'function' ? os.userInfo().uid : process.pid;
  return path.join(os.tmpdir(), `opl_three_warm_pool_${uid}.sock`);
}

function sendSocketJson(socketPath, payload, timeoutMs = 60000) {
  return new Promise((resolve, reject) => {
    const client = net.createConnection(socketPath);
    let buf = '';
    const timer = setTimeout(() => {
      client.destroy();
      reject(new Error('warm_pool_socket_timeout'));
    }, timeoutMs);
    client.on('connect', () => {
      client.write(JSON.stringify(payload) + '\n');
    });
    client.on('data', (chunk) => {
      buf += chunk.toString('utf8');
      const nl = buf.indexOf('\n');
      if (nl >= 0) {
        clearTimeout(timer);
        client.end();
        try {
          resolve(JSON.parse(buf.slice(0, nl).trim()));
        } catch (err) {
          reject(err);
        }
      }
    });
    client.on('error', (err) => {
      clearTimeout(timer);
      reject(err);
    });
  });
}

async function ensureWarmPoolDaemon(socketPath) {
  try {
    const pong = await sendSocketJson(socketPath, { ping: true }, 1200);
    if (pong && pong.ok) return true;
  } catch {}
  const child = spawn(process.execPath, [WARM_POOL_SCRIPT, '--socket', socketPath, '--workbench', wbDir], {
    detached: true,
    stdio: 'ignore',
  });
  child.unref();
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 180));
    try {
      const pong = await sendSocketJson(socketPath, { ping: true }, 1200);
      if (pong && pong.ok) return true;
    } catch {}
  }
  return false;
}

async function runViaOneshotChromium(port, drainAllFramesPromise) {
  const runOnce = async (forceSoftware) => {
    let browser;
    try {
      browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware }));
      const page = await browser.newPage({ viewport: { width: W, height: H } });
      page.on('pageerror', (e) => console.error('THREE_PAGE_ERR:', e.message));
      page.on('console', (m) => {
        if (m.type() === 'error') console.error('THREE_CONSOLE_ERR:', m.text());
      });
      await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
      await page.evaluate((url) => window.__connectWs(url), `ws://127.0.0.1:${port}/`);
      for (let f = 0; f < FRAMES; f++) {
        const ts = TIME_OFFSET + f / FPS;
        await page.evaluate(([fi, t]) => window.__renderAndSend(fi, t), [f, ts]);
      }
      await drainAllFramesPromise;
    } finally {
      if (browser) await browser.close().catch(() => {});
    }
  };
  const explicitSw = String(process.env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase() === 'swiftshader';
  try {
    await runOnce(explicitSw);
  } catch (err) {
    if (explicitSw || process.platform !== 'linux') throw err;
    console.error(`[three_npr_3d] hardware WebGL failed (${err?.message || err}), falling back to swiftshader`);
    await runOnce(true);
  }
}

async function main() {
  const server = http.createServer((reqHttp, res) => {
    const reqPath = (reqHttp.url || '/').split('?')[0];
    if (reqPath === '/sdk.mjs') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      fs.createReadStream(SDK_PATH).pipe(res);
      return;
    }
    if (reqPath === '/custom_scene.mjs') {
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      fs.createReadStream(resolvedSceneFile).pipe(res);
      return;
    }
    if (reqPath.endsWith('.js') || reqPath.endsWith('.mjs')) {
      // Allow relative ES imports inside project_root or Three.js build dir
      const baseThree = path.join(THREE_BUILD_DIR, path.basename(reqPath));
      if (fs.existsSync(baseThree) && fs.statSync(baseThree).isFile()) {
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
        fs.createReadStream(baseThree).pipe(res);
        return;
      }
      try {
        const relClean = reqPath.replace(/^\/+/, '');
        const subScript = resolveSandboxedScriptPath(relClean, projectRoot, ENGINE_DIR, {
          mustExist: true,
          allowedExtensions: ['.mjs', '.js'],
        });
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
        fs.createReadStream(subScript).pipe(res);
        return;
      } catch {
        res.writeHead(404);
        res.end('not found');
        return;
      }
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(SCENE_HTML);
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const wss = new WebSocketServer({ server, maxPayload: W * H * 4 + 1024 });

  let framesWritten = 0;
  let writeChain = Promise.resolve();
  let allFramesResolve;
  let allFramesReject;
  const createDrainPromise = () =>
    new Promise((res, rej) => {
      allFramesResolve = res;
      allFramesReject = rej;
    });
  let drainAllFramesPromise = createDrainPromise();

  wss.on('connection', (sock) => {
    sock.on('message', (data) => {
      const buf = Buffer.isBuffer(data) ? data : Buffer.from(data);
      writeChain = writeChain
        .then(async () => {
          await writeChunk(buf);
          framesWritten += 1;
          if (framesWritten >= FRAMES) {
            allFramesResolve();
          }
        })
        .catch((err) => allFramesReject(err));
    });
  });

  try {
    console.error(
      JSON.stringify({
        event: 'engine_ready',
        engine: 'three_npr_3d',
        version: '3.0.0',
        scene: sceneLabel,
        transparent,
        chrome_mode: chromeMode,
        width: W,
        height: H,
        fps: FPS,
        frames: FRAMES,
      })
    );

    const useWarmPool = process.env.OPL_THREE_WARM_POOL === '1';
    let completedViaPool = false;
    if (useWarmPool) {
      const sockPath = getWarmPoolSocketPath();
      try {
        const ready = await ensureWarmPoolDaemon(sockPath);
        if (ready) {
          const resp = await sendSocketJson(
            sockPath,
            {
              pageUrl: `http://127.0.0.1:${port}/`,
              wsUrl: `ws://127.0.0.1:${port}/`,
              width: W,
              height: H,
              fps: FPS,
              frames: FRAMES,
              timeOffsetSec: TIME_OFFSET,
            },
            Math.max(60_000, FRAMES * 500)
          );
          if (resp && resp.ok) {
            await drainAllFramesPromise;
            completedViaPool = true;
          } else if (framesWritten > 0) {
            throw new Error(`three_warm_pool mid-stream failure: ${resp?.error || 'unknown'}`);
          }
        }
      } catch (poolErr) {
        if (framesWritten > 0) throw poolErr;
        console.error(`[three_npr_3d] warm_pool fail-open fallback to oneshot: ${poolErr?.message || poolErr}`);
        drainAllFramesPromise = createDrainPromise();
      }
    }

    if (!completedViaPool) {
      await runViaOneshotChromium(port, drainAllFramesPromise);
    }
    await writeChain;
    process.stdout.end();
  } finally {
    wss.close();
    server.close();
  }
}

main().catch((err) => {
  console.error(err?.stack || err);
  process.exit(1);
});
