// Three.js NPR 3D Engine Plugin v3.0.0 (`raw_rgba_stream`) with optional `OPL_THREE_WARM_POOL=1` fail-open fallback.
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
const SDK_PATH = path.join(ENGINE_DIR, 'sdk.mjs'), WARM_POOL_SCRIPT = path.join(ENGINE_DIR, 'warm_pool.mjs');
const cfgPath = process.argv[2];
if (!cfgPath) { console.error('Usage: node producer.mjs <stream_cfg.json>'); process.exit(1); }
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(ENGINE_DIR, '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json')), { chromium } = req('playwright'), { WebSocketServer } = req('ws');
const W = Number(cfg.width || 1280), H = Number(cfg.height || 720), FPS = Number(cfg.fps || 24), FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS), TIME_OFFSET = Number(cfg.time_offset_sec || 0), params = cfg.engine_params || {};
const projectRoot = path.resolve(String(cfg.project_root || cfg.project_dir || params.project_root || process.cwd()));
const transparent = Boolean(cfg.alpha || params.transparent), legacyInset = Boolean(params.stage_inset);
const chromeMode = String(params.chrome_mode || (legacyInset ? 'legacy_inset' : 'external'));
const tokens = resolveThemeTokens(params.theme_preset || 'papercut_warm', cfg.theme_tokens || null, params.theme_tokens || null);

const BUILTIN = { optic_pathway: path.join(ENGINE_DIR, 'templates/optic_pathway.mjs'), receptor_antagonist: path.join(ENGINE_DIR, 'templates/receptor_antagonist.mjs') };
const hasCustom = typeof params.scene_script === 'string' && params.scene_script.trim();
const tplName = String(params.template || 'optic_pathway').trim();
const resolvedSceneFile = hasCustom ? resolveSandboxedScriptPath(params.scene_script, projectRoot, ENGINE_DIR, { mustExist: true, allowedExtensions: ['.mjs', '.js'] }) : (BUILTIN[tplName] || BUILTIN.optic_pathway);
const sceneLabel = hasCustom ? `custom:${params.scene_script.trim()}` : `template:${tplName}`;
const THREE_BUILD_DIR = path.join(wbDir, 'node_modules/three/build');
const bodyBgCss = transparent ? 'transparent' : (tokens?.palette?.bg0 || '#F1EFE4');

const SCENE_HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" /><style>html,body{margin:0;padding:0;overflow:hidden;background:${bodyBgCss};width:${W}px;height:${H}px}canvas{display:block;position:absolute;left:0;top:0}</style></head><body><canvas id="gl" width="${W}" height="${H}"></canvas><canvas id="hud" width="${W}" height="${H}"></canvas><script type="module">
import { createToonStudio } from '/sdk.mjs';
import * as CustomMod from '/custom_scene.mjs';
const W = ${W}, H = ${H}, TOTAL_DUR = ${TOTAL_DUR}, PARAMS = ${JSON.stringify(params)}, TOKENS = ${JSON.stringify(tokens)}, TRANSPARENT = ${JSON.stringify(transparent)}, CHROME_MODE = ${JSON.stringify(chromeMode)};
const studio = createToonStudio({ width: W, height: H, tokens: TOKENS, transparent: TRANSPARENT, fov: CHROME_MODE === 'legacy_inset' ? 34 : Number(PARAMS.fov || 36), chromeMode: CHROME_MODE });
const createFn = CustomMod.createScene || CustomMod.default;
if (typeof createFn !== 'function') throw new Error('custom_scene.mjs must export createScene(studio, params)');
const sceneController = await createFn(studio, PARAMS);
let ws = null;
window.__connectWs = async (wsUrl) => { await new Promise((res, rej) => { ws = new WebSocket(wsUrl); ws.binaryType = 'arraybuffer'; ws.onopen = res; ws.onerror = rej; }); };
window.__renderAndSend = (fi, t) => { if (sceneController?.update) sceneController.update(t, TOTAL_DUR); else studio.render(); const img = studio.compositeRgba(); const pkt = new Uint8Array(4 + img.data.byteLength); new DataView(pkt.buffer).setUint32(0, fi, true); pkt.set(new Uint8Array(img.data.buffer, img.data.byteOffset, img.data.byteLength), 4); ws.send(pkt.buffer); };
window.__flushAndCloseWs = async () => { while (ws && ws.bufferedAmount > 0) await new Promise((r) => setTimeout(r, 5)); };
window.__ready = true;
</script></body></html>`;

const writeChunk = (buf) => process.stdout.write(buf) ? Promise.resolve() : new Promise((res, rej) => { process.stdout.once('drain', res); process.stdout.once('error', rej); });
const getSockPath = () => process.env.OPL_THREE_WARM_POOL_SOCKET || path.join(os.tmpdir(), `opl_three_warm_pool_${typeof os.userInfo === 'function' ? os.userInfo().uid : process.pid}.sock`);

const sendSocketJson = (sockPath, payload, timeoutMs = 60000) => new Promise((resolve, reject) => {
  const c = net.createConnection(sockPath); let buf = '';
  const timer = setTimeout(() => { c.destroy(); reject(new Error('warm_pool_socket_timeout')); }, timeoutMs);
  c.on('connect', () => c.write(JSON.stringify(payload) + '\n'));
  c.on('error', (e) => { clearTimeout(timer); reject(e); });
  c.on('data', (ch) => {
    buf += ch.toString('utf8'); const nl = buf.indexOf('\n');
    if (nl >= 0) { clearTimeout(timer); c.end(); try { resolve(JSON.parse(buf.slice(0, nl).trim())); } catch (e) { reject(e); } }
  });
});

async function ensureWarmPoolDaemon(sockPath) {
  try { if ((await sendSocketJson(sockPath, { ping: true }, 1200))?.ok) return true; } catch {}
  spawn(process.execPath, [WARM_POOL_SCRIPT, '--socket', sockPath, '--workbench', wbDir], { detached: true, stdio: 'ignore' }).unref();
  for (let end = Date.now() + 8000; Date.now() < end;) {
    await new Promise((r) => setTimeout(r, 180));
    try { if ((await sendSocketJson(sockPath, { ping: true }, 1200))?.ok) return true; } catch {}
  }
  return false;
}

async function runViaOneshotChromium(port, drain) {
  const runOnce = async (forceSoftware) => {
    let browser;
    try {
      browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware }));
      const page = await browser.newPage({ viewport: { width: W, height: H } });
      page.on('pageerror', (e) => console.error('THREE_PAGE_ERR:', e.message));
      page.on('console', (m) => { if (m.type() === 'error') console.error('THREE_CONSOLE_ERR:', m.text()); });
      await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
      await page.evaluate((u) => window.__connectWs(u), `ws://127.0.0.1:${port}/`);
      for (let f = 0; f < FRAMES; f++) await page.evaluate(([fi, t]) => window.__renderAndSend(fi, t), [f, TIME_OFFSET + f / FPS]);
      await drain;
    } finally { if (browser) await browser.close().catch(() => {}); }
  };
  const explicitSw = String(process.env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase() === 'swiftshader';
  try { await runOnce(explicitSw); } catch (err) {
    if (explicitSw || process.platform !== 'linux') throw err;
    console.error(`[three_npr_3d] hardware WebGL failed (${err?.message || err}), falling back to swiftshader`);
    await runOnce(true);
  }
}

async function main() {
  const sendJs = (res, fp) => { res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' }); fs.createReadStream(fp).pipe(res); };
  const server = http.createServer((reqHttp, res) => {
    const reqPath = (reqHttp.url || '/').split('?')[0];
    if (reqPath === '/sdk.mjs') return sendJs(res, SDK_PATH);
    if (reqPath === '/custom_scene.mjs') return sendJs(res, resolvedSceneFile);
    if (reqPath.endsWith('.js') || reqPath.endsWith('.mjs')) {
      const baseThree = path.join(THREE_BUILD_DIR, path.basename(reqPath));
      if (fs.existsSync(baseThree) && fs.statSync(baseThree).isFile()) return sendJs(res, baseThree);
      try { return sendJs(res, resolveSandboxedScriptPath(reqPath.replace(/^\/+/, ''), projectRoot, ENGINE_DIR, { mustExist: true, allowedExtensions: ['.mjs', '.js'] })); }
      catch { res.writeHead(404); res.end('not found'); return; }
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); res.end(SCENE_HTML);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = server.address().port, wss = new WebSocketServer({ server, maxPayload: W * H * 4 + 1024 });
  let framesWritten = 0, writeChain = Promise.resolve(), resolveAll, rejectAll;
  const mkDrain = () => new Promise((res, rej) => { resolveAll = res; rejectAll = rej; });
  let drain = mkDrain();
  wss.on('connection', (sock) => sock.on('message', (data) => {
    const buf = Buffer.isBuffer(data) ? data : Buffer.from(data);
    writeChain = writeChain.then(async () => { await writeChunk(buf); if (++framesWritten >= FRAMES) resolveAll(); }).catch((e) => rejectAll(e));
  }));

  try {
    console.error(JSON.stringify({ event: 'engine_ready', engine: 'three_npr_3d', version: '3.0.0', scene: sceneLabel, transparent, chrome_mode: chromeMode, width: W, height: H, fps: FPS, frames: FRAMES }));
    let donePool = false;
    if (process.env.OPL_THREE_WARM_POOL === '1') {
      const sp = getSockPath();
      try {
        if (await ensureWarmPoolDaemon(sp)) {
          const resp = await sendSocketJson(sp, { pageUrl: `http://127.0.0.1:${port}/`, wsUrl: `ws://127.0.0.1:${port}/`, width: W, height: H, fps: FPS, frames: FRAMES, timeOffsetSec: TIME_OFFSET }, Math.max(60_000, FRAMES * 500));
          if (resp?.ok) { await drain; donePool = true; }
          else if (framesWritten > 0) throw new Error(`three_warm_pool mid-stream failure: ${resp?.error || 'unknown'}`);
        }
      } catch (e) {
        if (framesWritten > 0) throw e;
        console.error(`[three_npr_3d] warm_pool fail-open fallback to oneshot: ${e?.message || e}`); drain = mkDrain();
      }
    }
    if (!donePool) await runViaOneshotChromium(port, drain);
    await writeChain; process.stdout.end();
  } finally { wss.close(); server.close(); }
}
main().catch((err) => { console.error(err?.stack || err); process.exit(1); });
