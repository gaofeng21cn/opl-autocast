// Persistent Node Skia Worker Pool daemon for Rust `opl-renderd` (v0.5.0).
// Pre-warms `totalWorkers` `node:worker_threads` (`skia-canvas` + system FontMgr + pre-decoded raster LRU)
// once at daemon boot, eliminating per-episode Node + Skia native addon cold-start (`0ms` cold-start).
//
// Performance & reliability upgrades (v0.5.0):
// 1. Multi-process isolation ready: supports `--workers <N> --socket <unix_path> --parent-pid <pid>`
//    so `opl-renderd` runs one small isolated pool process per concurrent render slot, eliminating
//    macOS CoreText/Skia process-wide lock contention and single-event-loop head-of-line blocking.
// 2. SharedArrayBuffer frame ring: eliminates per-frame 3.7 MB ArrayBuffer allocations & GC pressure.
// 3. Corked writev framing (`[u32le frameIndex][RGBA bytes]`) over Unix Domain Socket (with TCP fallback).
// 4. Zero orphan leak guarantee: calls `process.stdin.resume()`, exits immediately on stdin EOF/close,
//    AND runs an unref'd 2s parent-PID / `ppid === 1` watchdog that unlinks the socket before exit.
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Worker } from 'node:worker_threads';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const workerPath = path.join(scriptDir, 'skia_frame_worker.mjs');

function parseCliArgs(argv) {
  let workers = null;
  let socketPath = null;
  let parentPid = null;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--workers' && i + 1 < argv.length) {
      workers = Number(argv[++i]);
    } else if (a === '--socket' && i + 1 < argv.length) {
      socketPath = String(argv[++i]).trim() || null;
    } else if (a === '--parent-pid' && i + 1 < argv.length) {
      parentPid = Number(argv[++i]);
    } else if (/^\d+$/.test(a) && workers === null) {
      workers = Number(a);
    }
  }
  const totalWorkers = Math.max(
    1,
    Math.min(24, Number(workers || process.env.OPL_SKIA_POOL_WORKERS || Math.max(4, (os.cpus()?.length || 8) - 2))),
  );
  return {
    totalWorkers,
    socketPath,
    parentPid: Number.isInteger(parentPid) && parentPid > 1 ? parentPid : null,
  };
}

const cli = parseCliArgs(process.argv.slice(2));
const totalWorkers = cli.totalWorkers;
const listenSocketPath = cli.socketPath;
const watchedParentPid = cli.parentPid;

function cleanupSocketFile() {
  if (!listenSocketPath) return;
  try {
    if (fs.existsSync(listenSocketPath)) fs.unlinkSync(listenSocketPath);
  } catch {}
}

let exiting = false;
function gracefulExit(code = 0) {
  if (exiting) return;
  exiting = true;
  cleanupSocketFile();
  process.exit(code);
}

// Keep stdin flowing so EOF reliably fires when parent (`opl-renderd`) dies or closes its pipe handle.
try {
  process.stdin.resume();
  process.stdin.on('end', () => gracefulExit(0));
  process.stdin.on('close', () => gracefulExit(0));
  process.stdin.on('error', () => gracefulExit(0));
} catch {}

// Secondary orphan safeguard: detect reparenting (`ppid === 1`) or dead explicit parent PID.
if (watchedParentPid) {
  const wd = setInterval(() => {
    try {
      if (process.ppid === 1) {
        gracefulExit(0);
        return;
      }
      process.kill(watchedParentPid, 0);
    } catch (err) {
      if (err && err.code === 'ESRCH') {
        gracefulExit(0);
      }
    }
  }, 2000);
  if (typeof wd.unref === 'function') wd.unref();
}

process.on('SIGTERM', () => gracefulExit(0));
process.on('SIGINT', () => gracefulExit(0));
process.on('exit', cleanupSocketFile);

class WarmWorkerSlot {
  constructor(id) {
    this.id = id;
    this.busy = false;
    this.currentHandler = null;
    this.worker = null;
  }

  async init() {
    this.worker = new Worker(workerPath, { workerData: { poolMode: true } });
    await new Promise((resolve, reject) => {
      const onMsg = (msg) => {
        if (msg.type === 'pool_worker_warm') {
          this.worker.off('message', onMsg);
          this.worker.off('error', onErr);
          resolve();
        }
      };
      const onErr = (err) => {
        this.worker.off('message', onMsg);
        reject(err);
      };
      this.worker.on('message', onMsg);
      this.worker.once('error', onErr);
    });

    this.worker.on('message', (msg) => {
      if (this.currentHandler) {
        this.currentHandler(msg);
      }
    });
    this.worker.on('exit', (code) => {
      const h = this.currentHandler;
      this.currentHandler = null;
      if (h) h({ type: 'fatal', message: `pool worker#${this.id} exited(${code})` });
      if (!exiting) {
        // Self-heal dead worker slot asynchronously
        this.init().catch((e) => console.error(`[skia-pool] respawn worker#${this.id} failed:`, e));
      }
    });
  }
}

const pool = [];
const waitQueue = [];
const shmRingCache = new Map(); // `${frameBytes}:${slotCount}` -> { sab, frameBytes, slotCount }

function getOrAllocShmRing(frameBytes, slotCount) {
  const key = `${frameBytes}:${slotCount}`;
  let entry = shmRingCache.get(key);
  if (!entry) {
    // Keep ring cache bounded to prevent runaway memory across mixed resolutions.
    if (shmRingCache.size >= 3) {
      const oldest = shmRingCache.keys().next().value;
      shmRingCache.delete(oldest);
    }
    const sab = new SharedArrayBuffer(frameBytes * slotCount);
    entry = { sab, frameBytes, slotCount };
    shmRingCache.set(key, entry);
  }
  return entry;
}

function notifyPoolWaiters() {
  while (waitQueue.length > 0) {
    const idle = pool.filter((s) => !s.busy && s.worker);
    if (idle.length === 0) break;
    const req = waitQueue.shift();
    const leased = idle.slice(0, req.want);
    for (const s of leased) s.busy = true;
    req.resolve(leased);
  }
}

function acquireWorkers(want) {
  const idle = pool.filter((s) => !s.busy && s.worker);
  if (idle.length > 0) {
    const leased = idle.slice(0, Math.max(1, Math.min(want, idle.length)));
    for (const s of leased) s.busy = true;
    return Promise.resolve(leased);
  }
  return new Promise((resolve) => {
    waitQueue.push({ want: Math.max(1, want), resolve });
  });
}

function releaseWorkers(leased) {
  for (const s of leased) {
    s.currentHandler = null;
    try {
      if (s.worker) s.worker.postMessage({ type: 'unload_project' });
    } catch {}
    s.busy = false;
  }
  notifyPoolWaiters();
}

async function handleJobSocket(sock, cfg) {
  const projectRoot = path.resolve(cfg.project_root);
  const filmBundleExplicit = Boolean(cfg.film_bundle && cfg.film_bundle !== 'dist/film.js');
  const filmBundlePath = path.resolve(projectRoot, cfg.film_bundle || 'dist/film.js');
  const width = Number(cfg.width || 1280);
  const height = Number(cfg.height || 720);
  const fps = Number(cfg.fps || 24);
  const frames = Math.max(1, Number(cfg.frames || 1));
  const clean = Boolean(cfg.clean);
  const timeOffsetSec = Number(cfg.time_offset_sec ?? 0) || 0;
  const useGpu = cfg.skia_gpu === true || process.env.OPL_SKIA_GPU === '1';
  const wantWorkers = Math.max(1, Math.min(frames, Math.min(totalWorkers, Number(cfg.skia_workers || totalWorkers))));
  const jobId = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

  const leased = await acquireWorkers(wantWorkers);
  const wCount = leased.length;
  const frameBytes = width * height * 4;
  // Enable SharedArrayBuffer ring when only 1 concurrent job runs inside this isolated pool process
  // (the default in v0.5.0 multi-process pool mode); safely fallback to transferable buffers if shared.
  const canUseShm = typeof SharedArrayBuffer !== 'undefined' && leased.length === pool.length;
  const slotCount = Math.max(wCount * 3, 12);
  const shmEntry = canUseShm ? getOrAllocShmRing(frameBytes, slotCount) : null;
  const freeSlots = shmEntry ? Array.from({ length: slotCount }, (_, i) => i) : [];
  const shmView = shmEntry ? new Uint8Array(shmEntry.sab) : null;

  const maxBuffered = shmEntry ? slotCount : Math.max(wCount * 2, 12);
  const workerBusy = new Array(wCount).fill(false);
  const buffered = new Map(); // frame -> { kind: 'slot', slotIdx } | { kind: 'buf', data: Uint8Array }
  let nextToDispatch = 0;
  let nextToWrite = 0;
  let writing = false;
  let aborted = false;

  let finishResolve;
  let finishReject;
  const donePromise = new Promise((res, rej) => {
    finishResolve = res;
    finishReject = rej;
  });

  function failJob(err) {
    if (aborted) return;
    aborted = true;
    finishReject(err instanceof Error ? err : new Error(String(err)));
  }

  sock.on('error', (err) => {
    if (nextToWrite >= frames) {
      finishResolve();
    } else {
      failJob(err);
    }
  });
  sock.on('close', () => {
    if (nextToWrite >= frames) {
      finishResolve();
    } else if (!aborted) {
      failJob(new Error('client_socket_closed_early'));
    }
  });

  function dispatch() {
    if (aborted) return;
    for (let i = 0; i < wCount; i++) {
      if (workerBusy[i] || nextToDispatch >= frames) continue;
      if (buffered.size >= maxBuffered || nextToDispatch - nextToWrite >= maxBuffered * 2) break;
      let slotIdx = -1;
      if (shmEntry) {
        if (freeSlots.length === 0) break;
        slotIdx = freeSlots.pop();
      }
      const frame = nextToDispatch++;
      workerBusy[i] = true;
      leased[i].worker.postMessage({ type: 'render_frame', jobId, frame, slotIdx });
    }
  }

  async function waitDrain() {
    await new Promise((resolve, reject) => {
      const onDrain = () => { sock.off('error', onErr); resolve(); };
      const onErr = (e) => { sock.off('drain', onDrain); reject(e); };
      sock.once('drain', onDrain);
      sock.once('error', onErr);
    });
  }

  async function drainFrames() {
    if (writing || aborted) return;
    writing = true;
    try {
      const hdr = Buffer.allocUnsafe(4);
      while (!aborted && buffered.has(nextToWrite)) {
        const f = nextToWrite;
        const item = buffered.get(f);
        buffered.delete(f);
        nextToWrite += 1;
        hdr.writeUInt32LE(f, 0);
        const payload = item.kind === 'slot'
          ? shmView.subarray(item.slotIdx * frameBytes, (item.slotIdx + 1) * frameBytes)
          : item.data;

        sock.cork();
        const ok1 = sock.write(hdr);
        const ok2 = sock.write(payload);
        sock.uncork();
        if (!ok1 || !ok2) {
          await waitDrain();
        }
        if (item.kind === 'slot') {
          freeSlots.push(item.slotIdx);
        }
        dispatch();
      }
      if (!aborted && nextToWrite >= frames) {
        try { sock.end(); } catch {}
        finishResolve();
      } else {
        dispatch();
      }
    } catch (e) {
      failJob(e);
    } finally {
      writing = false;
      if (!aborted && nextToWrite < frames && buffered.has(nextToWrite)) {
        void drainFrames();
      }
    }
  }

  try {
    await Promise.all(
      leased.map(
        (slot, idx) =>
          new Promise((resolve, reject) => {
            slot.currentHandler = (msg) => {
              if (msg.jobId && msg.jobId !== jobId) return;
              if (msg.type === 'ready') {
                resolve();
                return;
              }
              if (msg.type === 'fatal' || msg.type === 'error') {
                const e = new Error(`pool_worker#${slot.id} frame=${msg.frame}: ${msg.message}`);
                reject(e);
                failJob(e);
                return;
              }
              if (msg.type === 'frame_slot') {
                workerBusy[idx] = false;
                buffered.set(msg.frame, { kind: 'slot', slotIdx: msg.slotIdx });
                void drainFrames();
                dispatch();
              } else if (msg.type === 'frame') {
                workerBusy[idx] = false;
                buffered.set(msg.frame, { kind: 'buf', data: new Uint8Array(msg.data) });
                void drainFrames();
                dispatch();
              }
            };
            slot.worker.postMessage({
              type: 'load_project',
              jobId,
              projectRoot,
              filmBundlePath,
              filmBundleExplicit,
              width,
              height,
              fps,
              useGpu,
              clean,
              timeOffsetSec,
              shmBuffer: shmEntry ? shmEntry.sab : null,
              frameBytes,
            });
          }),
      ),
    );
    dispatch();
    await donePromise;
  } finally {
    releaseWorkers(leased);
  }
}

async function boot() {
  for (let i = 0; i < totalWorkers; i++) {
    const slot = new WarmWorkerSlot(i);
    await slot.init();
    pool.push(slot);
  }

  const server = net.createServer((sock) => {
    if (!listenSocketPath) {
      sock.setNoDelay(true);
    }
    let headerBuf = '';
    const onData = (chunk) => {
      headerBuf += chunk.toString('utf8');
      const nl = headerBuf.indexOf('\n');
      if (nl < 0) {
        if (headerBuf.length > 65536) {
          sock.destroy();
        }
        return;
      }
      sock.off('data', onData);
      const line = headerBuf.slice(0, nl).trim();
      let cfg;
      try {
        cfg = JSON.parse(line);
      } catch {
        sock.destroy();
        return;
      }
      if (cfg && cfg.ping) {
        sock.end(JSON.stringify({ ok: true, warm_workers: pool.length, busy_workers: pool.filter((s) => s.busy).length }) + '\n');
        return;
      }
      handleJobSocket(sock, cfg).catch((err) => {
        console.error('[skia-pool] job error:', err?.message || String(err));
        try { sock.destroy(); } catch {}
      });
    };
    sock.on('data', onData);
  });

  if (listenSocketPath) {
    cleanupSocketFile();
    server.listen(listenSocketPath, () => {
      process.stdout.write(
        JSON.stringify({
          event: 'skia_pool_listening',
          socket: listenSocketPath,
          transport: 'unix_socket_shm',
          warm_workers: pool.length,
        }) + '\n',
      );
    });
  } else {
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      process.stdout.write(
        JSON.stringify({
          event: 'skia_pool_listening',
          port: addr.port,
          transport: 'tcp_shm',
          warm_workers: pool.length,
        }) + '\n',
      );
    });
  }
}

boot().catch((err) => {
  console.error('[skia-pool] fatal boot error:', err?.stack || String(err));
  gracefulExit(1);
});
