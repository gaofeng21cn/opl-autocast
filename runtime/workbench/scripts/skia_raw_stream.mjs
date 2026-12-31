// High-speed raw RGBA frame producer for Rust `opl-renderd`.
// Writes strict frame-ordered binary stream `[u32le frameIndex][RGBA bytes]` to stdout,
// letting Rust perform zero-decode inline 50-pt visual QA and hardware H.264 muxing in one pass.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Worker } from 'node:worker_threads';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const workerPath = path.join(scriptDir, 'skia_frame_worker.mjs');

const configPath = process.argv[2];
if (!configPath) {
  console.error('用法: node skia_raw_stream.mjs <stream_config.json>');
  process.exit(1);
}
const cfg = JSON.parse(fs.readFileSync(configPath, 'utf8'));
const projectRoot = path.resolve(cfg.project_root);
const filmBundlePath = path.resolve(projectRoot, cfg.film_bundle || 'dist/film.js');
const width = Number(cfg.width || 1280);
const height = Number(cfg.height || 720);
const fps = Number(cfg.fps || 24);
const frames = Number(cfg.frames || 1);
const clean = Boolean(cfg.clean);
const timeOffsetSec = Number(cfg.time_offset_sec ?? 0) || 0;
const useGpu = cfg.skia_gpu === true || process.env[('OPL' + '_' + 'SKIA_GPU')] === '1';
const cpuCount = Math.max(1, os.cpus()?.length || 4);
const workerCount = Math.max(
  1,
  Math.min(frames, Math.min(16, Number(cfg.skia_workers ?? process.env[('OPL' + '_' + 'SKIA_WORKERS')] ?? Math.min(cpuCount, 8)))),
);
const maxBufferedFrames = Math.max(workerCount * 2, 16);

const out = process.stdout;
const workers = [];
const workerBusy = new Array(workerCount).fill(false);
const buffered = new Map();
let nextToDispatch = 0;
let nextToWrite = 0;
let writing = false;
let fatal = false;

function die(err) {
  if (fatal) return;
  fatal = true;
  console.error(err?.stack || err?.message || String(err));
  for (const w of workers) {
    try { w.terminate(); } catch {}
  }
  process.exit(1);
}

function dispatch() {
  if (fatal) return;
  for (let i = 0; i < workerCount; i++) {
    if (workerBusy[i] || nextToDispatch >= frames) continue;
    if (buffered.size >= maxBufferedFrames || nextToDispatch - nextToWrite >= maxBufferedFrames * 2) break;
    const frame = nextToDispatch++;
    workerBusy[i] = true;
    workers[i].postMessage({ type: 'render_frame', frame });
  }
}

async function writeFrame(buf) {
  if (out.write(buf)) return;
  await new Promise((resolve, reject) => {
    const onDrain = () => {
      out.off('error', onErr);
      resolve();
    };
    const onErr = (err) => {
      out.off('drain', onDrain);
      reject(err);
    };
    out.once('drain', onDrain);
    out.once('error', onErr);
  });
}

async function drainQueue() {
  if (writing || fatal) return;
  writing = true;
  try {
    const hdr = Buffer.allocUnsafe(4);
    while (!fatal && buffered.has(nextToWrite)) {
      const f = nextToWrite;
      const rgba = buffered.get(f);
      buffered.delete(f);
      nextToWrite += 1;
      hdr.writeUInt32LE(f, 0);
      await writeFrame(hdr);
      await writeFrame(rgba);
      dispatch();
    }
    if (!fatal && nextToWrite >= frames) {
      out.end(() => {
        for (const w of workers) {
          try { w.postMessage({ type: 'stop' }); } catch {}
          try { w.terminate(); } catch {}
        }
        process.exit(0);
      });
    } else {
      dispatch();
    }
  } catch (err) {
    die(err);
  } finally {
    writing = false;
  }
}

const readyWaiters = [];
for (let i = 0; i < workerCount; i++) {
  const w = new Worker(workerPath, {
    workerData: { projectRoot, filmBundlePath, width, height, fps, useGpu, clean, timeOffsetSec },
  });
  workers.push(w);
  readyWaiters.push(
    new Promise((resolve, reject) => {
      w.on('message', (msg) => {
        if (msg.type === 'ready') {
          resolve();
          return;
        }
        if (msg.type === 'fatal' || msg.type === 'error') {
          const e = new Error(`worker#${i} frame=${msg.frame}: ${msg.message}`);
          reject(e);
          die(e);
          return;
        }
        if (msg.type === 'frame') {
          workerBusy[i] = false;
          buffered.set(msg.frame, new Uint8Array(msg.data));
          void drainQueue();
          dispatch();
        }
      });
      w.on('error', (e) => { reject(e); die(e); });
      w.on('exit', (code) => {
        if (code !== 0 && nextToWrite < frames) {
          const e = new Error(`worker#${i} exited with code ${code}`);
          reject(e);
          die(e);
        }
      });
    }),
  );
}

Promise.all(readyWaiters)
  .then(() => {
    console.error(JSON.stringify({ event: 'ready', workers: workerCount, frames, width, height, fps, useGpu }));
    dispatch();
  })
  .catch(die);
