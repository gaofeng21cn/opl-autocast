// Persistent Node Skia Worker Pool daemon for Rust `opl-renderd`.
// Pre-warms `totalWorkers` `node:worker_threads` (`skia-canvas` + system FontMgr + decoded asset bitmap LRU)
// once at daemon boot, eliminating per-episode Node + Skia native addon cold-start (`0ms` cold-start).
//
// Protocol over loopback TCP (`127.0.0.1:0`):
// 1. At startup, prints single JSON line to stdout: `{"event":"skia_pool_listening","port":<u16>,"warm_workers":<n>}`
// 2. For each incoming render connection:
//    - Client sends 1 UTF-8 JSON line (`stream_cfg`) terminated by `\n`.
//    - Pool leases `min(cfg.skia_workers, warm_workers)` idle warm workers (waiting seamlessly if concurrent jobs contend),
//      loads the episode `dist/film.js` into those warm workers, streams ordered `[u32le frameIndex][RGBA bytes]`,
//      unloads episode VM context, and closes the TCP stream cleanly.
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Worker } from 'node:worker_threads';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const workerPath = path.join(scriptDir, 'skia_frame_worker.mjs');

const totalWorkers = Math.max(
  2,
  Math.min(24, Number(process.argv[2] || process.env.OPL_SKIA_POOL_WORKERS || Math.max(4, (os.cpus()?.length || 8) - 2))),
);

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
      // Self-heal dead worker slot asynchronously
      this.init().catch((e) => console.error(`[skia-pool] respawn worker#${this.id} failed:`, e));
    });
  }
}

const pool = [];
const waitQueue = [];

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
  const filmBundlePath = path.resolve(projectRoot, cfg.film_bundle || 'dist/film.js');
  const width = Number(cfg.width || 1280);
  const height = Number(cfg.height || 720);
  const fps = Number(cfg.fps || 24);
  const frames = Math.max(1, Number(cfg.frames || 1));
  const clean = Boolean(cfg.clean);
  const useGpu = cfg.skia_gpu === true || process.env.OPL_SKIA_GPU === '1';
  const wantWorkers = Math.max(1, Math.min(frames, Math.min(8, Number(cfg.skia_workers || 4))));
  const jobId = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

  const leased = await acquireWorkers(wantWorkers);
  const wCount = leased.length;
  const maxBuffered = Math.max(wCount * 2, 12);
  const workerBusy = new Array(wCount).fill(false);
  const buffered = new Map();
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
      const frame = nextToDispatch++;
      workerBusy[i] = true;
      leased[i].worker.postMessage({ type: 'render_frame', jobId, frame });
    }
  }

  async function writeChunk(buf) {
    if (aborted) return;
    if (sock.write(buf)) return;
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
        const rgba = buffered.get(f);
        buffered.delete(f);
        nextToWrite += 1;
        hdr.writeUInt32LE(f, 0);
        await writeChunk(hdr);
        await writeChunk(rgba);
        dispatch();
      }
      if (!aborted && nextToWrite >= frames) {
        try {
          sock.end();
        } catch {}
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
              if (msg.type === 'frame') {
                workerBusy[idx] = false;
                buffered.set(msg.frame, new Uint8Array(msg.data));
                void drainFrames();
                dispatch();
              }
            };
            slot.worker.postMessage({
              type: 'load_project',
              jobId,
              projectRoot,
              filmBundlePath,
              width,
              height,
              fps,
              useGpu,
              clean,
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
    sock.setNoDelay(true);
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

  server.listen(0, '127.0.0.1', () => {
    const addr = server.address();
    process.stdout.write(
      JSON.stringify({
        event: 'skia_pool_listening',
        port: addr.port,
        warm_workers: pool.length,
      }) + '\n',
    );
  });

  process.stdin.on('end', () => process.exit(0));
  process.on('SIGTERM', () => process.exit(0));
  process.on('SIGINT', () => process.exit(0));
}

boot().catch((err) => {
  console.error('[skia-pool] fatal boot error:', err?.stack || String(err));
  process.exit(1);
});
