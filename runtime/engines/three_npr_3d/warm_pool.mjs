// Persistent headless Chromium warm pool for `three_npr_3d` (`OPL_THREE_WARM_POOL=1`).
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { buildChromiumLaunchOptions } from './browser_launch.mjs';

const DEFAULT_WB_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../workbench');
const argv = process.argv.slice(2);
const argVal = (flag) => { const i = argv.indexOf(flag); return (i >= 0 && i + 1 < argv.length) ? argv[i + 1] : null; };
const socketPath = argVal('--socket') || path.join(os.tmpdir(), `opl_three_warm_pool_${typeof os.userInfo === 'function' ? os.userInfo().uid : process.pid}.sock`);
const wbDir = path.resolve(argVal('--workbench') || DEFAULT_WB_DIR);
const idleMs = Math.max(5_000, Number(argVal('--idle-ms') || process.env.OPL_THREE_POOL_IDLE_MS || 120_000));
const { chromium } = createRequire(path.join(wbDir, 'package.json'))('playwright');

let browser = null, activeJobs = 0, idleTimer = null, shuttingDown = false;
const cleanupSocket = () => { try { if (fs.existsSync(socketPath)) fs.unlinkSync(socketPath); } catch {} };
const shutdown = async (code = 0) => {
  if (shuttingDown) return; shuttingDown = true;
  if (idleTimer) clearTimeout(idleTimer);
  cleanupSocket();
  if (browser) try { await browser.close(); } catch {}
  process.exit(code);
};
const resetIdle = () => {
  if (idleTimer) clearTimeout(idleTimer);
  if (activeJobs > 0) return;
  idleTimer = setTimeout(() => { if (!activeJobs) void shutdown(0); }, idleMs);
  idleTimer.unref?.();
};

async function ensureBrowser() {
  if (browser?.isConnected()) return browser;
  const explicitSw = String(process.env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase() === 'swiftshader';
  try { browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware: explicitSw })); }
  catch (err) {
    if (explicitSw || process.platform !== 'linux') throw err;
    console.error(`[three_npr_3d] hardware WebGL failed (${err?.message || err}), falling back to swiftshader`);
    browser = await chromium.launch(buildChromiumLaunchOptions({ forceSoftware: true }));
  }
  return browser;
}

async function handleJob(job) {
  const b = await ensureBrowser(), fps = Number(job.fps || 24), frames = Number(job.frames || 1), t0 = Number(job.timeOffsetSec || 0);
  const ctx = await b.newContext({ viewport: { width: Number(job.width || 1280), height: Number(job.height || 720) }, deviceScaleFactor: 1 });
  try {
    const page = await ctx.newPage();
    await page.goto(job.pageUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
    await page.evaluate((u) => window.__connectWs(u), job.wsUrl);
    for (let f = 0; f < frames; f++) await page.evaluate(([fi, t]) => window.__renderAndSend(fi, t), [f, t0 + f / fps]);
    await page.evaluate(() => window.__flushAndCloseWs?.());
  } finally { await ctx.close().catch(() => {}); }
}

process.on('SIGTERM', () => void shutdown(0));
process.on('SIGINT', () => void shutdown(0));
process.on('exit', cleanupSocket);

(async () => {
  await ensureBrowser(); cleanupSocket();
  net.createServer((sock) => {
    let buf = '';
    const onData = (ch) => {
      buf += ch.toString('utf8'); const nl = buf.indexOf('\n');
      if (nl < 0) { if (buf.length > 65536) sock.destroy(); return; }
      sock.off('data', onData);
      let reqDoc;
      try { reqDoc = JSON.parse(buf.slice(0, nl).trim()); }
      catch { sock.end(JSON.stringify({ ok: false, error: 'invalid_json' }) + '\n'); return; }
      if (reqDoc?.ping) { resetIdle(); sock.end(JSON.stringify({ ok: true, active_jobs: activeJobs, pid: process.pid }) + '\n'); return; }
      activeJobs += 1; if (idleTimer) clearTimeout(idleTimer);
      handleJob(reqDoc)
        .then(() => sock.end(JSON.stringify({ ok: true, frames: Number(reqDoc.frames || 0) }) + '\n'))
        .catch((err) => sock.end(JSON.stringify({ ok: false, error: err?.message || String(err) }) + '\n'))
        .finally(() => { activeJobs = Math.max(0, activeJobs - 1); resetIdle(); });
    };
    sock.on('data', onData);
  }).listen(socketPath, () => {
    resetIdle();
    process.stdout.write(JSON.stringify({ event: 'three_warm_pool_listening', socket: socketPath, pid: process.pid, idle_ms: idleMs }) + '\n');
  });
})().catch((err) => { console.error('[three-warm-pool] boot failed:', err?.stack || String(err)); cleanupSocket(); process.exit(1); });
