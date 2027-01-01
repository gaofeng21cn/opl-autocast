// Optional persistent headless Chromium warm pool for `three_npr_3d` (`OPL_THREE_WARM_POOL=1`).
// Reuses a single Chromium instance over a Unix domain socket, creating and destroying an isolated
// `BrowserContext` + `Page` per job, and automatically exits after 120s of inactivity.
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { buildChromiumLaunchOptions } from './browser_launch.mjs';

const ENGINE_DIR = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_WB_DIR = path.resolve(ENGINE_DIR, '../../workbench');

function parseArgs(argv) {
  let socketPath = null;
  let wbDir = DEFAULT_WB_DIR;
  let idleMs = Number(process.env.OPL_THREE_POOL_IDLE_MS || 120_000);
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--socket' && i + 1 < argv.length) socketPath = argv[++i];
    else if (argv[i] === '--workbench' && i + 1 < argv.length) wbDir = path.resolve(argv[++i]);
    else if (argv[i] === '--idle-ms' && i + 1 < argv.length) idleMs = Number(argv[++i]);
  }
  if (!socketPath) {
    const uid = typeof os.userInfo === 'function' ? os.userInfo().uid : process.pid;
    socketPath = path.join(os.tmpdir(), `opl_three_warm_pool_${uid}.sock`);
  }
  return { socketPath, wbDir, idleMs: Math.max(5_000, idleMs) };
}

const { socketPath, wbDir, idleMs } = parseArgs(process.argv.slice(2));
const req = createRequire(path.join(wbDir, 'package.json'));
const { chromium } = req('playwright');

let browser = null;
let activeJobs = 0;
let idleTimer = null;
let shuttingDown = false;

function cleanupSocket() {
  try {
    if (fs.existsSync(socketPath)) fs.unlinkSync(socketPath);
  } catch {}
}

async function shutdown(code = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  if (idleTimer) clearTimeout(idleTimer);
  cleanupSocket();
  if (browser) {
    try { await browser.close(); } catch {}
  }
  process.exit(code);
}

function resetIdleTimer() {
  if (idleTimer) clearTimeout(idleTimer);
  if (activeJobs > 0) return;
  idleTimer = setTimeout(() => {
    if (activeJobs === 0) {
      void shutdown(0);
    }
  }, idleMs);
  if (typeof idleTimer.unref === 'function') idleTimer.unref();
}

async function ensureBrowser() {
  if (browser && browser.isConnected()) return browser;
  const explicitSw = String(process.env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase() === 'swiftshader';
  try {
    browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware: explicitSw }));
  } catch (err) {
    if (explicitSw || process.platform !== 'linux') throw err;
    console.error(`[three_npr_3d] hardware WebGL failed (${err?.message || err}), falling back to swiftshader`);
    browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware: true }));
  }
  return browser;
}

async function handleJob(job) {
  const b = await ensureBrowser();
  const width = Number(job.width || 1280);
  const height = Number(job.height || 720);
  const fps = Number(job.fps || 24);
  const frames = Number(job.frames || 1);
  const timeOffsetSec = Number(job.timeOffsetSec || 0);
  const context = await b.newContext({ viewport: { width, height }, deviceScaleFactor: 1 });
  try {
    const page = await context.newPage();
    await page.goto(job.pageUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
    await page.evaluate((wsUrl) => window.__connectWs(wsUrl), job.wsUrl);
    for (let f = 0; f < frames; f++) {
      const ts = timeOffsetSec + f / fps;
      await page.evaluate(([fi, t]) => window.__renderAndSend(fi, t), [f, ts]);
    }
    await page.evaluate(() => window.__flushAndCloseWs && window.__flushAndCloseWs());
  } finally {
    await context.close().catch(() => {});
  }
}

process.on('SIGTERM', () => { void shutdown(0); });
process.on('SIGINT', () => { void shutdown(0); });
process.on('exit', cleanupSocket);

async function boot() {
  await ensureBrowser();
  cleanupSocket();
  const server = net.createServer((sock) => {
    let buf = '';
    const onData = (chunk) => {
      buf += chunk.toString('utf8');
      const nl = buf.indexOf('\n');
      if (nl < 0) {
        if (buf.length > 65536) sock.destroy();
        return;
      }
      sock.off('data', onData);
      let reqDoc;
      try {
        reqDoc = JSON.parse(buf.slice(0, nl).trim());
      } catch (err) {
        sock.end(JSON.stringify({ ok: false, error: 'invalid_json' }) + '\n');
        return;
      }
      if (reqDoc && reqDoc.ping) {
        resetIdleTimer();
        sock.end(JSON.stringify({ ok: true, active_jobs: activeJobs, pid: process.pid }) + '\n');
        return;
      }
      activeJobs += 1;
      if (idleTimer) clearTimeout(idleTimer);
      handleJob(reqDoc)
        .then(() => {
          sock.end(JSON.stringify({ ok: true, frames: Number(reqDoc.frames || 0) }) + '\n');
        })
        .catch((err) => {
          sock.end(JSON.stringify({ ok: false, error: err?.message || String(err) }) + '\n');
        })
        .finally(() => {
          activeJobs = Math.max(0, activeJobs - 1);
          resetIdleTimer();
        });
    };
    sock.on('data', onData);
  });

  server.listen(socketPath, () => {
    resetIdleTimer();
    process.stdout.write(
      JSON.stringify({ event: 'three_warm_pool_listening', socket: socketPath, pid: process.pid, idle_ms: idleMs }) + '\n'
    );
  });
}

boot().catch((err) => {
  console.error('[three-warm-pool] boot failed:', err?.stack || String(err));
  cleanupSocket();
  process.exit(1);
});
