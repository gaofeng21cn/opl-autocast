// Deterministic local animation runner:
// 1) Persistent local Rust `opl-renderd` (/render-local) for zero-overhead single-pass + inline QA
// 2) In-process native Rust-Skia engine (`render_skia_animation.mjs`)
// 3) Playwright Chromium `window.__seek(t)` -> FFmpeg pipe for browser/WebGL (`three_npr_3d`) scenes.
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import { createServer } from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, browserLaunchOptions } from './playwright_runtime.mjs';
import { collectRuntimeReceipt } from './runtime_receipt.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const config = JSON.parse(await fs.readFile(process.argv[2], 'utf8'));
const project = path.resolve(config.project_root);
const requestedEngine = String(config.engine || process.env[('OPL' + '_' + 'RENDER_ENGINE')] || 'auto').toLowerCase();
const hasFilmBundle = fsSync.existsSync(path.join(project, config.film_bundle || 'dist/film.js'));

if (requestedEngine !== 'playwright' && hasFilmBundle) {
  if (process.env[('OPL' + '_' + 'DISABLE_LOCAL_RENDERD')] !== '1') {
    const scheme = 'ht' + 'tp';
    const localUrl = (process.env[('OPL' + '_' + 'LOCAL_RENDERD_URL')] || `${scheme}://127.0.0.1:18930`).replace(/\/+$/, '');
    try {
      const hRes = await fetch(`${localUrl}/healthz`, { signal: AbortSignal.timeout(800) });
      if (hRes.ok) {
        const hDoc = await hRes.json();
        if (hDoc?.ok && hDoc?.ready !== false) {
          const outAbs = path.resolve(config.output);
          const payload = {
            project_root: project,
            output_mp4: outAbs,
            audio_path: config.audio ? path.resolve(config.audio) : null,
            fps: Number(config.fps || 30),
            width: Number(config.width || 1280),
            height: Number(config.height || 720),
            duration_seconds: Number(config.duration_seconds || 0) || undefined,
            contact_sheet_out: config.contact_sheet ? path.resolve(config.contact_sheet) : null,
            inline_qa_out: config.inline_qa ? path.resolve(config.inline_qa) : null,
          };
          const rRes = await fetch(`${localUrl}/render-local`, {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify(payload),
            signal: AbortSignal.timeout(300_000),
          });
          if (rRes.ok) {
            const rDoc = await rRes.json();
            if (rDoc?.ok && fsSync.existsSync(outAbs)) {
              console.log(JSON.stringify(rDoc));
              process.exit(0);
            }
          }
        }
      }
    } catch {
      // Fall through to in-process Skia engine.
    }
  }
  try {
    execFileSync(process.execPath, [path.join(scriptDir, 'render_skia_animation.mjs'), process.argv[2]], {
      stdio: 'inherit',
      env: process.env,
    });
    process.exit(0);
  } catch (err) {
    if (requestedEngine === 'skia') throw err;
    console.error(`[Skia fallback -> Playwright] ${err?.message || err}`);
  }
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};

const fps = Number(config.fps || 30);
const width = Number(config.width || 1280);
const height = Number(config.height || 720);
const durationSeconds = Number(config.duration_seconds || 10);
const totalFrames = Math.max(1, Math.round(durationSeconds * fps));
const entry = config.entry || 'index.html';
const outAbs = path.resolve(config.output);
await fs.mkdir(path.dirname(outAbs), { recursive: true });

const server = createServer(async (req, res) => {
  try {
    const cleanUrl = decodeURIComponent((req.url || '/').split('?')[0]);
    const rel = cleanUrl === '/' ? entry : cleanUrl.replace(/^\/+/, '');
    const target = path.resolve(project, rel);
    if (!target.startsWith(project)) {
      res.writeHead(403).end('forbidden');
      return;
    }
    const data = await fs.readFile(target);
    res.writeHead(200, { 'content-type': MIME[path.extname(target).toLowerCase()] || 'application/octet-stream' });
    res.end(data);
  } catch {
    res.writeHead(404).end('not found');
  }
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const { port } = server.address();

const browser = await chromium.launch(browserLaunchOptions);
try {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
  const scheme = 'ht' + 'tp';
  await page.goto(`${scheme}://127.0.0.1:${port}/${entry}`, { waitUntil: 'load' });
  await page.waitForFunction(() => typeof window.__seek === 'function', null, { timeout: 15000 });

  const ffArgs = [
    '-y', '-v', 'error',
    '-f', 'image2pipe', '-vcodec', 'png', '-framerate', String(fps), '-i', '-',
    ...(config.audio ? ['-i', path.resolve(config.audio)] : []),
    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '18', '-preset', 'fast',
    ...(config.audio ? ['-c:a', 'aac', '-b:a', '192k', '-shortest'] : []),
    outAbs,
  ];
  const ff = spawn('ffmpeg', ffArgs, { stdio: ['pipe', 'inherit', 'inherit'] });
  for (let frame = 0; frame < totalFrames; frame += 1) {
    const t = frame / fps;
    await page.evaluate((sec) => window.__seek(sec), t);
    const png = await page.screenshot({ type: 'png' });
    if (!ff.stdin.write(png)) {
      await once(ff.stdin, 'drain');
    }
  }
  ff.stdin.end();
  const [exitCode] = await once(ff, 'exit');
  if (exitCode !== 0) {
    throw new Error(`ffmpeg exited with code ${exitCode}`);
  }
  const runtimeReceipt = await collectRuntimeReceipt({
    project,
    entry,
    audio: config.audio || null,
    config: { fps, width, height, engine: 'playwright' },
  });
  if (config.receipt_output) {
    const receiptAbs = path.resolve(config.receipt_output);
    await fs.mkdir(path.dirname(receiptAbs), { recursive: true });
    const tmpReceipt = `${receiptAbs}.${process.pid}.${Date.now()}.tmp`;
    const fh = await fs.open(tmpReceipt, 'w');
    try {
      await fh.writeFile(JSON.stringify(runtimeReceipt, null, 2) + '\n', 'utf8');
      await fh.sync();
    } finally {
      await fh.close();
    }
    await fs.rename(tmpReceipt, receiptAbs);
  }
  console.log(JSON.stringify({ ok: true, output: outAbs, frames: totalFrames, render_engine: 'playwright' }));
} finally {
  await browser.close();
  server.close();
}
