// Rust-Skia native headless Canvas2D renderer -> single-pass Hardware H.264/AAC MP4 muxer.
// Directly executes existing `dist/film.js` without Chromium, Remotion, or screenshot IPC overhead.
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Worker } from 'node:worker_threads';

import { collectRuntimeReceipt } from './runtime_receipt.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const workerPath = path.join(scriptDir, 'skia_frame_worker.mjs');

let _cachedEncoders = {};

function detectBestEncoder(codec, width, height, fps) {
  const normCodec = String(codec || process.env[('OPL' + '_' + 'VIDEO_CODEC')] || 'h264').toLowerCase() === 'hevc' ? 'hevc' : 'h264';
  if (process.env[('OPL' + '_' + 'VIDEO_ENCODER')]) {
    const forced = process.env[('OPL' + '_' + 'VIDEO_ENCODER')].trim();
    if (forced === 'h264_videotoolbox') {
      return {
        name: 'h264_videotoolbox',
        codec: 'h264',
        args: [
          '-c:v', 'h264_videotoolbox',
          '-q:v', String(process.env[('OPL' + '_' + 'VT_QUALITY')] || '68'),
          '-profile:v', 'high',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      };
    }
    if (forced === 'hevc_videotoolbox') {
      return {
        name: 'hevc_videotoolbox',
        codec: 'hevc',
        args: [
          '-c:v', 'hevc_videotoolbox',
          '-q:v', String(process.env[('OPL' + '_' + 'VT_QUALITY')] || '68'),
          '-tag:v', 'hvc1',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      };
    }
    if (forced === 'h264_nvenc') {
      return {
        name: 'h264_nvenc',
        codec: 'h264',
        args: [
          '-c:v', 'h264_nvenc',
          '-preset', String(process.env[('OPL' + '_' + 'NVENC_PRESET')] || 'p4'),
          '-tune', 'hq',
          '-rc', 'vbr',
          '-cq', String(process.env[('OPL' + '_' + 'NVENC_CQ')] || '19'),
          '-b:v', '0',
          '-profile:v', 'high',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      };
    }
    if (forced === 'hevc_nvenc') {
      return {
        name: 'hevc_nvenc',
        codec: 'hevc',
        args: [
          '-c:v', 'hevc_nvenc',
          '-preset', String(process.env[('OPL' + '_' + 'NVENC_PRESET')] || 'p4'),
          '-tune', 'hq',
          '-rc', 'vbr',
          '-cq', String(process.env[('OPL' + '_' + 'NVENC_CQ')] || '21'),
          '-b:v', '0',
          '-tag:v', 'hvc1',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      };
    }
    if (forced === 'libx265') {
      return {
        name: 'libx265',
        codec: 'hevc',
        args: ['-c:v', 'libx265', '-preset', 'fast', '-crf', '21', '-tag:v', 'hvc1', '-pix_fmt', 'yuv420p'],
      };
    }
    return {
      name: 'libx264',
      codec: 'h264',
      args: ['-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p'],
    };
  }
  if (_cachedEncoders[normCodec]) return _cachedEncoders[normCodec];

  let encList = '';
  try {
    encList = execFileSync('ffmpeg', ['-hide_banner', '-encoders'], { encoding: 'utf8', timeout: 5000 });
  } catch {
    encList = '';
  }

  const probeEncoder = (name, args) => {
    try {
      const oneFrame = Buffer.alloc(width * height * 4, 0);
      execFileSync(
        'ffmpeg',
        [
          '-v', 'error', '-y',
          '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', `${width}x${height}`, '-r', String(fps),
          '-i', 'pipe:0',
          '-frames:v', '1',
          ...args,
          '-f', 'null', '-',
        ],
        { input: oneFrame, timeout: 6000, stdio: ['pipe', 'ignore', 'pipe'] },
      );
      return true;
    } catch {
      return false;
    }
  };

  const candidates = [];
  if (normCodec === 'hevc') {
    if (process.platform === 'darwin' && encList.includes('hevc_videotoolbox')) {
      candidates.push({
        name: 'hevc_videotoolbox',
        codec: 'hevc',
        args: [
          '-c:v', 'hevc_videotoolbox',
          '-q:v', String(process.env[('OPL' + '_' + 'VT_QUALITY')] || '68'),
          '-tag:v', 'hvc1',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
      candidates.push({
        name: 'hevc_videotoolbox',
        codec: 'hevc',
        args: [
          '-c:v', 'hevc_videotoolbox',
          '-b:v', String(process.env[('OPL' + '_' + 'VT_HEVC_BITRATE')] || '3800k'),
          '-maxrate', '6000k',
          '-bufsize', '8000k',
          '-tag:v', 'hvc1',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
    }
    if (encList.includes('hevc_nvenc')) {
      candidates.push({
        name: 'hevc_nvenc',
        codec: 'hevc',
        args: [
          '-c:v', 'hevc_nvenc',
          '-preset', String(process.env[('OPL' + '_' + 'NVENC_PRESET')] || 'p4'),
          '-tune', 'hq',
          '-rc', 'vbr',
          '-cq', String(process.env[('OPL' + '_' + 'NVENC_CQ')] || '21'),
          '-b:v', '0',
          '-tag:v', 'hvc1',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
    }
  } else {
    if (process.platform === 'darwin' && encList.includes('h264_videotoolbox')) {
      candidates.push({
        name: 'h264_videotoolbox',
        codec: 'h264',
        args: [
          '-c:v', 'h264_videotoolbox',
          '-q:v', String(process.env[('OPL' + '_' + 'VT_QUALITY')] || '68'),
          '-profile:v', 'high',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
      candidates.push({
        name: 'h264_videotoolbox',
        codec: 'h264',
        args: [
          '-c:v', 'h264_videotoolbox',
          '-b:v', String(process.env[('OPL' + '_' + 'VT_BITRATE')] || '5000k'),
          '-maxrate', '8000k',
          '-bufsize', '10000k',
          '-profile:v', 'high',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
    }
    if (encList.includes('h264_nvenc')) {
      candidates.push({
        name: 'h264_nvenc',
        codec: 'h264',
        args: [
          '-c:v', 'h264_nvenc',
          '-preset', String(process.env[('OPL' + '_' + 'NVENC_PRESET')] || 'p4'),
          '-tune', 'hq',
          '-rc', 'vbr',
          '-cq', String(process.env[('OPL' + '_' + 'NVENC_CQ')] || '19'),
          '-b:v', '0',
          '-profile:v', 'high',
          '-pix_fmt', 'yuv420p',
          '-color_range', 'tv',
          '-colorspace', 'bt709',
          '-color_primaries', 'bt709',
          '-color_trc', 'bt709',
        ],
      });
    }
  }
  for (const cand of candidates) {
    if (probeEncoder(cand.name, cand.args)) {
      _cachedEncoders[normCodec] = cand;
      return cand;
    }
  }
  _cachedEncoders[normCodec] =
    normCodec === 'hevc'
      ? {
          name: 'libx265',
          codec: 'hevc',
          args: ['-c:v', 'libx265', '-preset', 'fast', '-crf', '21', '-tag:v', 'hvc1', '-pix_fmt', 'yuv420p'],
        }
      : {
          name: 'libx264',
          codec: 'h264',
          args: ['-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p'],
        };
  return _cachedEncoders[normCodec];
}

function killProcessGroup(child) {
  if (!child || child.killed) return;
  try {
    child.kill('SIGTERM');
    setTimeout(() => {
      if (!child.killed) {
        try { child.kill('SIGKILL'); } catch {}
      }
    }, 1500).unref();
  } catch {}
}

export async function renderSkiaAnimation(config) {
  const tStart = performance.now();
  const project = path.resolve(config.project_root);
  const target = path.resolve(config.output);
  const fps = Number(config.fps || 24);
  const width = Number(config.width || 1280);
  const height = Number(config.height || 720);
  const clean = Boolean(config.clean || String(config.entry || '').includes('clean=1'));
  const entry = config.entry || 'index.html';
  const filmBundlePath = path.resolve(project, config.film_bundle || 'dist/film.js');
  if (!fsSync.existsSync(filmBundlePath)) {
    throw new Error(`Skia 渲染需要已构建的 ${filmBundlePath}`);
  }
  if (
    ![fps, width, height].every(Number.isInteger) ||
    fps < 1 || fps > 60 || width < 64 || height < 64 || width % 2 || height % 2
  ) {
    throw new Error('帧率或画布尺寸无效（宽高须为偶数）');
  }

  const voice = path.resolve(config.audio);
  const probe = JSON.parse(
    execFileSync('ffprobe', ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', voice], {
      encoding: 'utf8',
    }),
  );
  const audioStream = probe.streams.find((s) => s.codec_type === 'audio');
  if (!audioStream) throw new Error('旁白没有音频流');
  const audioMode = audioStream.codec_name === 'aac' ? 'copy' : 'encode_aac';
  const duration = Number(probe.format.duration);
  if (!(duration > 0) || !Number.isFinite(duration)) throw new Error('旁白时长无效');

  try {
    await fs.access(target);
    throw new Error('目标已存在，请使用新修订输出路径');
  } catch (e) {
    if (e.code !== 'ENOENT') throw e;
  }

  await fs.mkdir(path.dirname(target), { recursive: true });
  const temp = await fs.mkdtemp(path.join(path.dirname(target), '.skia-render-'));
  const finalTemp = path.join(temp, 'video.mp4');
  const frames = Math.max(1, Math.ceil(duration * fps));

  const cpuCount = Math.max(1, os.cpus()?.length || 4);
  const requestedWorkers = Number(
    config.skia_workers ?? config.concurrency ?? process.env[('OPL' + '_' + 'SKIA_WORKERS')] ?? Math.min(cpuCount, 8),
  );
  const workerCount = Math.max(1, Math.min(frames, Math.min(16, Number.isFinite(requestedWorkers) ? requestedWorkers : 4)));
  const useGpu = config.skia_gpu === true || process.env[('OPL' + '_' + 'SKIA_GPU')] === '1';
  const requestedCodec = String(config.codec || process.env[('OPL' + '_' + 'VIDEO_CODEC')] || 'h264').toLowerCase();
  const encoder = detectBestEncoder(requestedCodec, width, height, fps);

  // Bounded in-flight frame budget prevents OOM on high-core machines (SE-R5).
  const maxBufferedFrames = Math.max(workerCount * 2, 16);
  const audioArgs = audioMode === 'copy' ? ['-c:a', 'copy'] : ['-c:a', 'aac', '-b:a', '192k'];
  const ffmpegArgs = [
    '-v', 'error', '-y',
    '-f', 'rawvideo',
    '-pix_fmt', 'rgba',
    '-s', `${width}x${height}`,
    '-r', String(fps),
    '-i', 'pipe:0',
    '-i', voice,
    '-map', '0:v:0',
    '-map', '1:a:0',
    '-t', String(duration),
    ...encoder.args,
    ...audioArgs,
    '-movflags', '+faststart',
    finalTemp,
  ];

  const ffmpeg = spawn('ffmpeg', ffmpegArgs, { stdio: ['pipe', 'ignore', 'pipe'] });
  let ffmpegStderr = '';
  ffmpeg.stderr.setEncoding('utf8');
  ffmpeg.stderr.on('data', (chunk) => {
    if (ffmpegStderr.length < 16384) ffmpegStderr += chunk;
  });
  let ffmpegClosed = false;
  let ffmpegError = null;
  const ffmpegDone = new Promise((resolve, reject) => {
    ffmpeg.on('error', (err) => {
      ffmpegClosed = true;
      ffmpegError = err;
      reject(err);
    });
    ffmpeg.on('close', (code) => {
      ffmpegClosed = true;
      if (code === 0) resolve();
      else {
        const err = new Error(`FFmpeg 编码失败 (code=${code}): ${ffmpegStderr.slice(-1200)}`);
        ffmpegError = err;
        reject(err);
      }
    });
  });

  const timeoutMs = Math.max(120_000, Number(config.timeout_sec || process.env[('OPL' + '_' + 'RENDER_TIMEOUT_SEC')] || 300) * 1000);
  const deadlineTimer = setTimeout(() => {
    ffmpegError = new Error(`Skia 渲染超时 (${timeoutMs}ms)`);
    killProcessGroup(ffmpeg);
  }, timeoutMs);
  deadlineTimer.unref();

  const workers = [];
  const workerBusy = new Array(workerCount).fill(false);
  const readyWaiters = [];
  const buffered = new Map(); // frameIndex -> Uint8Array
  let nextToDispatch = 0;
  let nextToWrite = 0;
  let writing = false;
  let fatalError = null;
  let rendererRuntime = { renderer_id: 'rust-skia-native', requested_style_id: null, style_id: null };
  const styleSequence = [];

  let resolveAll;
  let rejectAll;
  const allDone = new Promise((resolve, reject) => {
    resolveAll = resolve;
    rejectAll = reject;
  });

  function fail(err) {
    if (fatalError) return;
    fatalError = err instanceof Error ? err : new Error(String(err));
    killProcessGroup(ffmpeg);
    rejectAll(fatalError);
  }

  function dispatchAvailable() {
    if (fatalError) return;
    for (let i = 0; i < workerCount; i++) {
      if (workerBusy[i]) continue;
      if (nextToDispatch >= frames) break;
      // Backpressure: hold dispatch if ordered frame buffer is full or window too far ahead.
      if (buffered.size >= maxBufferedFrames || nextToDispatch - nextToWrite >= maxBufferedFrames * 2) break;
      const frame = nextToDispatch++;
      workerBusy[i] = true;
      workers[i].postMessage({ type: 'render_frame', frame });
    }
  }

  async function drainWriteQueue() {
    if (writing || fatalError) return;
    writing = true;
    try {
      while (!fatalError && buffered.has(nextToWrite)) {
        const buf = buffered.get(nextToWrite);
        buffered.delete(nextToWrite);
        nextToWrite += 1;
        if (ffmpegClosed) throw ffmpegError || new Error('FFmpeg stdin 已提前关闭');
        const ok = ffmpeg.stdin.write(buf);
        dispatchAvailable();
        if (!ok) {
          await new Promise((res, rej) => {
            const onDrain = () => {
              ffmpeg.stdin.off('error', onErr);
              res();
            };
            const onErr = (err) => {
              ffmpeg.stdin.off('drain', onDrain);
              rej(err);
            };
            ffmpeg.stdin.once('drain', onDrain);
            ffmpeg.stdin.once('error', onErr);
          });
        }
      }
      if (!fatalError && nextToWrite >= frames) {
        ffmpeg.stdin.end();
        resolveAll();
      } else {
        dispatchAvailable();
      }
    } catch (err) {
      fail(err);
    } finally {
      writing = false;
    }
  }

  try {
    for (let i = 0; i < workerCount; i++) {
      const w = new Worker(workerPath, {
        workerData: {
          projectRoot: project,
          filmBundlePath,
          width,
          height,
          fps,
          useGpu,
          clean,
        },
      });
      workers.push(w);
      readyWaiters.push(
        new Promise((resolve, reject) => {
          w.on('message', (msg) => {
            if (msg.type === 'ready') {
              if (i === 0) {
                rendererRuntime = {
                  renderer_id: msg.rendererId || 'canvas2d',
                  requested_style_id: msg.requestedStyleId || null,
                  style_id: msg.styleId || null,
                };
              }
              resolve();
              return;
            }
            if (msg.type === 'fatal' || msg.type === 'error') {
              const err = new Error(`Skia worker #${i} 失败 (frame=${msg.frame ?? 'init'}): ${msg.message}`);
              reject(err);
              fail(err);
              return;
            }
            if (msg.type === 'frame') {
              workerBusy[i] = false;
              const last = styleSequence.at(-1);
              if (
                !last ||
                last.shot !== msg.shot ||
                last.style_id !== msg.styleId ||
                last.renderer_id !== msg.rendererId
              ) {
                styleSequence.push({
                  frame: msg.frame,
                  shot: msg.shot,
                  renderer_id: msg.rendererId,
                  style_id: msg.styleId,
                  start: msg.time,
                });
              }
              buffered.set(msg.frame, new Uint8Array(msg.data));
              void drainWriteQueue();
              dispatchAvailable();
            }
          });
          w.on('error', (err) => {
            reject(err);
            fail(err);
          });
          w.on('exit', (code) => {
            if (code !== 0 && nextToWrite < frames) {
              const err = new Error(`Skia worker #${i} 异常退出 (code=${code})`);
              reject(err);
              fail(err);
            }
          });
        }),
      );
    }

    await Promise.all(readyWaiters);
    const tWorkersReady = performance.now();
    dispatchAvailable();
    await allDone;
    await ffmpegDone;

    styleSequence.sort((a, b) => a.frame - b.frame);
    const dedupStyleSeq = [];
    for (const item of styleSequence) {
      const last = dedupStyleSeq.at(-1);
      if (!last || last.shot !== item.shot || last.style_id !== item.style_id || last.renderer_id !== item.renderer_id) {
        dedupStyleSeq.push({
          shot: item.shot,
          renderer_id: item.renderer_id,
          style_id: item.style_id,
          start: item.start,
        });
      }
    }

    const verifyProbe = JSON.parse(
      execFileSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height', '-of', 'json', finalTemp], {
        encoding: 'utf8',
      }),
    );
    if (!verifyProbe.streams?.some((s) => s.codec_type === 'video')) {
      throw new Error('Skia 输出视频缺少视频流');
    }

    await fs.link(finalTemp, target);
    await fs.unlink(finalTemp);

    const elapsedSec = (performance.now() - tStart) / 1000;
    const renderLoopSec = (performance.now() - tWorkersReady) / 1000;
    const runtimeReceipt = await collectRuntimeReceipt({
      project,
      entry,
      audio: voice,
      config: { fps, width, height, engine: 'rust-skia-native' },
    });
    const receipt = {
      status: 'rendered',
      output: target,
      frames,
      duration,
      fps,
      width,
      height,
      render_engine: 'rust-skia-native',
      video_encoder: encoder.name,
      skia_workers: workerCount,
      skia_gpu: useGpu,
      elapsed_sec: Number(elapsedSec.toFixed(3)),
      render_fps: Number((frames / Math.max(0.05, renderLoopSec)).toFixed(2)),
      effective_fps: Number((frames / Math.max(0.05, elapsedSec)).toFixed(2)),
      audio_encoding: { source_codec: audioStream.codec_name, mode: audioMode },
      evidence_directory: null,
      storage_profile: { render_scratch: 'temporary', policy: 'necessity_first' },
      renderer_runtime: rendererRuntime,
      style_sequence: dedupStyleSeq,
      runtime_receipt: runtimeReceipt,
      release_eligible: false,
    };
    await fs.writeFile(`${target}.runtime.json`, `${JSON.stringify(receipt, null, 2)}\n`);
    return receipt;
  } finally {
    clearTimeout(deadlineTimer);
    for (const w of workers) {
      try { w.postMessage({ type: 'stop' }); } catch {}
      try { await w.terminate(); } catch {}
    }
    await fs.rm(temp, { recursive: true, force: true });
  }
}

const isDirectMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isDirectMain) {
  const cfgPath = process.argv[2];
  if (!cfgPath) {
    console.error('用法: node render_skia_animation.mjs <render.json>');
    process.exit(1);
  }
  const config = JSON.parse(await fs.readFile(cfgPath, 'utf8'));
  renderSkiaAnimation(config)
    .then((receipt) => console.log(JSON.stringify(receipt)))
    .catch((err) => {
      console.error(err?.stack || err?.message || String(err));
      process.exit(1);
    });
}
