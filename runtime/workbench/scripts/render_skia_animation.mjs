// Rust-Skia native headless Canvas2D renderer -> single-pass Hardware H.264/AAC MP4 muxer.
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Worker } from 'node:worker_threads';
import { collectRuntimeReceipt } from './runtime_receipt.mjs';

const workerPath = path.join(path.dirname(fileURLToPath(import.meta.url)), 'skia_frame_worker.mjs');
const BT709 = ['-pix_fmt', 'yuv420p', '-color_range', 'tv', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709'];
const _cachedEncoders = {};

function makeEncSpec(name, codec) {
  const vtQ = String(process.env.OPL_VT_QUALITY || '68'), nvP = String(process.env.OPL_NVENC_PRESET || 'p4');
  const map = {
    h264_videotoolbox: ['-c:v', 'h264_videotoolbox', '-q:v', vtQ, '-profile:v', 'high', ...BT709],
    hevc_videotoolbox: ['-c:v', 'hevc_videotoolbox', '-q:v', vtQ, '-tag:v', 'hvc1', ...BT709],
    h264_nvenc: ['-c:v', 'h264_nvenc', '-preset', nvP, '-tune', 'hq', '-rc', 'vbr', '-cq', String(process.env.OPL_NVENC_CQ || '19'), '-b:v', '0', '-profile:v', 'high', ...BT709],
    hevc_nvenc: ['-c:v', 'hevc_nvenc', '-preset', nvP, '-tune', 'hq', '-rc', 'vbr', '-cq', String(process.env.OPL_NVENC_CQ || '21'), '-b:v', '0', '-tag:v', 'hvc1', ...BT709],
    libx265: ['-c:v', 'libx265', '-preset', 'fast', '-crf', '21', '-tag:v', 'hvc1', '-pix_fmt', 'yuv420p'],
    libx264: ['-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p'],
  };
  return { name: map[name] ? name : 'libx264', codec: map[name] ? codec : 'h264', args: map[name] || map.libx264 };
}

function detectBestEncoder(codec, width, height, fps) {
  const norm = String(codec || process.env.OPL_VIDEO_CODEC || 'h264').toLowerCase() === 'hevc' ? 'hevc' : 'h264';
  if (process.env.OPL_VIDEO_ENCODER) {
    const f = process.env.OPL_VIDEO_ENCODER.trim();
    return makeEncSpec(f, f.startsWith('hevc') || f === 'libx265' ? 'hevc' : 'h264');
  }
  if (_cachedEncoders[norm]) return _cachedEncoders[norm];
  let encList = '';
  try { encList = execFileSync('ffmpeg', ['-hide_banner', '-encoders'], { encoding: 'utf8', timeout: 5000 }); } catch {}
  const cands = [];
  if (norm === 'hevc') {
    if (process.platform === 'darwin' && encList.includes('hevc_videotoolbox')) {
      cands.push(makeEncSpec('hevc_videotoolbox', 'hevc'), { name: 'hevc_videotoolbox', codec: 'hevc', args: ['-c:v', 'hevc_videotoolbox', '-b:v', String(process.env.OPL_VT_HEVC_BITRATE || '3800k'), '-maxrate', '6000k', '-bufsize', '8000k', '-tag:v', 'hvc1', ...BT709] });
    }
    if (encList.includes('hevc_nvenc')) cands.push(makeEncSpec('hevc_nvenc', 'hevc'));
  } else {
    if (process.platform === 'darwin' && encList.includes('h264_videotoolbox')) {
      cands.push(makeEncSpec('h264_videotoolbox', 'h264'), { name: 'h264_videotoolbox', codec: 'h264', args: ['-c:v', 'h264_videotoolbox', '-b:v', String(process.env.OPL_VT_BITRATE || '5000k'), '-maxrate', '8000k', '-bufsize', '10000k', '-profile:v', 'high', ...BT709] });
    }
    if (encList.includes('h264_nvenc')) cands.push(makeEncSpec('h264_nvenc', 'h264'));
  }
  const oneFrame = Buffer.alloc(width * height * 4, 0);
  const hit = cands.find((c) => {
    try { execFileSync('ffmpeg', ['-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', `${width}x${height}`, '-r', String(fps), '-i', 'pipe:0', '-frames:v', '1', ...c.args, '-f', 'null', '-'], { input: oneFrame, timeout: 6000, stdio: ['pipe', 'ignore', 'pipe'] }); return true; }
    catch { return false; }
  });
  return (_cachedEncoders[norm] = hit || makeEncSpec(norm === 'hevc' ? 'libx265' : 'libx264', norm));
}

const killProcessGroup = (child) => {
  if (!child || child.killed) return;
  try { child.kill('SIGTERM'); setTimeout(() => { if (!child.killed) try { child.kill('SIGKILL'); } catch {} }, 1500).unref(); } catch {}
};

export async function renderSkiaAnimation(config) {
  const tStart = performance.now(), project = path.resolve(config.project_root), target = path.resolve(config.output);
  const fps = Number(config.fps || 24), width = Number(config.width || 1280), height = Number(config.height || 720);
  const clean = Boolean(config.clean || String(config.entry || '').includes('clean=1')), entry = config.entry || 'index.html';
  const filmBundlePath = path.resolve(project, config.film_bundle || 'dist/film.js');
  if (!fsSync.existsSync(filmBundlePath)) throw new Error(`Skia 渲染需要已构建的 ${filmBundlePath}`);
  if (![fps, width, height].every(Number.isInteger) || fps < 1 || fps > 60 || width < 64 || height < 64 || width % 2 || height % 2) throw new Error('帧率或画布尺寸无效（宽高须为偶数）');
  const voice = path.resolve(config.audio);
  const probe = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_format', '-show_streams', '-of', 'json', voice], { encoding: 'utf8' }));
  const audioStream = probe.streams.find((s) => s.codec_type === 'audio');
  if (!audioStream) throw new Error('旁白没有音频流');
  const audioMode = audioStream.codec_name === 'aac' ? 'copy' : 'encode_aac', duration = Number(probe.format.duration);
  if (!(duration > 0) || !Number.isFinite(duration)) throw new Error('旁白时长无效');
  try { await fs.access(target); throw new Error('目标已存在，请使用新修订输出路径'); } catch (e) { if (e.code !== 'ENOENT') throw e; }

  await fs.mkdir(path.dirname(target), { recursive: true });
  const temp = await fs.mkdtemp(path.join(path.dirname(target), '.skia-render-')), finalTemp = path.join(temp, 'video.mp4');
  const frames = Math.max(1, Math.ceil(duration * fps));
  const reqW = Number(config.skia_workers ?? config.concurrency ?? process.env.OPL_SKIA_WORKERS ?? Math.min(Math.max(1, os.cpus()?.length || 4), 8));
  const workerCount = Math.max(1, Math.min(frames, Math.min(16, Number.isFinite(reqW) ? reqW : 4)));
  const useGpu = config.skia_gpu === true || process.env.OPL_SKIA_GPU === '1', encoder = detectBestEncoder(config.codec || process.env.OPL_VIDEO_CODEC || 'h264', width, height, fps);
  const maxBuf = Math.max(workerCount * 2, 16);

  const ffmpeg = spawn('ffmpeg', ['-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', `${width}x${height}`, '-r', String(fps), '-i', 'pipe:0', '-i', voice, '-map', '0:v:0', '-map', '1:a:0', '-t', String(duration), ...encoder.args, ...(audioMode === 'copy' ? ['-c:a', 'copy'] : ['-c:a', 'aac', '-b:a', '192k']), '-movflags', '+faststart', finalTemp], { stdio: ['pipe', 'ignore', 'pipe'] });
  let ffErrStr = '', ffClosed = false, ffErr = null;
  ffmpeg.stderr.setEncoding('utf8'); ffmpeg.stderr.on('data', (c) => { if (ffErrStr.length < 16384) ffErrStr += c; });
  const ffDone = new Promise((res, rej) => {
    ffmpeg.on('error', (e) => { ffClosed = true; ffErr = e; rej(e); });
    ffmpeg.on('close', (code) => { ffClosed = true; if (code === 0) res(); else rej(ffErr = new Error(`FFmpeg 编码失败 (code=${code}): ${ffErrStr.slice(-1200)}`)); });
  });
  const timeoutMs = Math.max(120_000, Number(config.timeout_sec || process.env.OPL_RENDER_TIMEOUT_SEC || 300) * 1000);
  const timer = setTimeout(() => { ffErr = new Error(`Skia 渲染超时 (${timeoutMs}ms)`); killProcessGroup(ffmpeg); }, timeoutMs); timer.unref();

  const workers = [], busy = new Array(workerCount).fill(false), buffered = new Map(), styleSeq = [];
  let nextDisp = 0, nextWrite = 0, writing = false, fatal = null, rt = { renderer_id: 'rust-skia-native', requested_style_id: null, style_id: null };
  let resAll, rejAll; const allDone = new Promise((r, j) => { resAll = r; rejAll = j; });
  const fail = (err) => { if (fatal) return; fatal = err instanceof Error ? err : new Error(String(err)); killProcessGroup(ffmpeg); rejAll(fatal); };
  const dispatch = () => {
    if (fatal) return;
    for (let i = 0; i < workerCount && nextDisp < frames && buffered.size < maxBuf && nextDisp - nextWrite < maxBuf * 2; i++) {
      if (!busy[i]) { busy[i] = true; workers[i].postMessage({ type: 'render_frame', frame: nextDisp++ }); }
    }
  };
  const drain = async () => {
    if (writing || fatal) return; writing = true;
    try {
      while (!fatal && buffered.has(nextWrite)) {
        const buf = buffered.get(nextWrite); buffered.delete(nextWrite++);
        if (ffClosed) throw ffErr || new Error('FFmpeg stdin 已提前关闭');
        const ok = ffmpeg.stdin.write(buf); dispatch();
        if (!ok) await new Promise((r, j) => { const onD = () => { ffmpeg.stdin.off('error', onE); r(); }, onE = (e) => { ffmpeg.stdin.off('drain', onD); j(e); }; ffmpeg.stdin.once('drain', onD); ffmpeg.stdin.once('error', onE); });
      }
      if (!fatal && nextWrite >= frames) { ffmpeg.stdin.end(); resAll(); } else dispatch();
    } catch (e) { fail(e); } finally { writing = false; }
  };

  try {
    const ready = Array.from({ length: workerCount }, (_, i) => {
      const w = new Worker(workerPath, { workerData: { projectRoot: project, filmBundlePath, width, height, fps, useGpu, clean } });
      workers.push(w);
      return new Promise((res, rej) => {
        w.on('message', (msg) => {
          if (msg.type === 'ready') { if (i === 0) rt = { renderer_id: msg.rendererId || 'canvas2d', requested_style_id: msg.requestedStyleId || null, style_id: msg.styleId || null }; res(); }
          else if (msg.type === 'fatal' || msg.type === 'error') { const e = new Error(`Skia worker #${i} 失败 (frame=${msg.frame ?? 'init'}): ${msg.message}`); rej(e); fail(e); }
          else if (msg.type === 'frame') {
            busy[i] = false; const last = styleSeq.at(-1);
            if (!last || last.shot !== msg.shot || last.style_id !== msg.styleId || last.renderer_id !== msg.rendererId) styleSeq.push({ frame: msg.frame, shot: msg.shot, renderer_id: msg.rendererId, style_id: msg.styleId, start: msg.time });
            buffered.set(msg.frame, new Uint8Array(msg.data)); void drain(); dispatch();
          }
        });
        w.on('error', (e) => { rej(e); fail(e); });
        w.on('exit', (code) => { if (code !== 0 && nextWrite < frames) { const e = new Error(`Skia worker #${i} 异常退出 (code=${code})`); rej(e); fail(e); } });
      });
    });
    await Promise.all(ready); const tReady = performance.now(); dispatch(); await allDone; await ffDone;
    const dedup = [];
    for (const it of styleSeq.sort((a, b) => a.frame - b.frame)) {
      const last = dedup.at(-1);
      if (!last || last.shot !== it.shot || last.style_id !== it.style_id || last.renderer_id !== it.renderer_id) dedup.push({ shot: it.shot, renderer_id: it.renderer_id, style_id: it.style_id, start: it.start });
    }
    const vp = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height', '-of', 'json', finalTemp], { encoding: 'utf8' }));
    if (!vp.streams?.some((s) => s.codec_type === 'video')) throw new Error('Skia 输出视频缺少视频流');
    await fs.link(finalTemp, target); await fs.unlink(finalTemp);
    const el = (performance.now() - tStart) / 1000, rl = (performance.now() - tReady) / 1000;
    const receipt = { status: 'rendered', output: target, frames, duration, fps, width, height, render_engine: 'rust-skia-native', video_encoder: encoder.name, skia_workers: workerCount, skia_gpu: useGpu, elapsed_sec: Number(el.toFixed(3)), render_fps: Number((frames / Math.max(0.05, rl)).toFixed(2)), effective_fps: Number((frames / Math.max(0.05, el)).toFixed(2)), audio_encoding: { source_codec: audioStream.codec_name, mode: audioMode }, evidence_directory: null, storage_profile: { render_scratch: 'temporary', policy: 'necessity_first' }, renderer_runtime: rt, style_sequence: dedup, runtime_receipt: await collectRuntimeReceipt({ project, entry, audio: voice, config: { fps, width, height, engine: 'rust-skia-native' } }), release_eligible: false };
    await fs.writeFile(`${target}.runtime.json`, `${JSON.stringify(receipt, null, 2)}\n`);
    return receipt;
  } finally {
    clearTimeout(timer);
    for (const w of workers) { try { w.postMessage({ type: 'stop' }); } catch {} try { await w.terminate(); } catch {} }
    await fs.rm(temp, { recursive: true, force: true });
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const cfgPath = process.argv[2];
  if (!cfgPath) { console.error('用法: node render_skia_animation.mjs <render.json>'); process.exit(1); }
  renderSkiaAnimation(JSON.parse(await fs.readFile(cfgPath, 'utf8'))).then((r) => console.log(JSON.stringify(r))).catch((e) => { console.error(e?.stack || e?.message || String(e)); process.exit(1); });
}
