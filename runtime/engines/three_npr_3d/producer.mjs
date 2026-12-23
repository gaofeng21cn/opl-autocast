// Three.js NPR 3D Engine Plugin v2.0.0 (`raw_rgba_stream`):
// Declarative parameterized templates:
//   - "optic_pathway" (default): eye -> retina ipRGC -> optic nerve -> SCN -> pineal
//   - "receptor_antagonist": synaptic membrane + A2A receptors + golden adenosine vs blue caffeine competitive blockade
// Supports `stage_inset: true` (1280x556 compact layout designed to slot straight into papercut stage window).
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';

const cfgPath = process.argv[2];
if (!cfgPath) {
  console.error('Usage: node producer.mjs <stream_cfg.json>');
  process.exit(1);
}
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const wbDir = path.resolve(cfg.workbench_dir || path.join(path.dirname(new URL(import.meta.url).pathname), '../../workbench'));
const req = createRequire(path.join(wbDir, 'package.json'));
const { chromium } = req('playwright');
const { WebSocketServer } = req('ws');

const W = Number(cfg.width || 1280);
const H = Number(cfg.height || 720);
const FPS = Number(cfg.fps || 24);
const FRAMES = Number(cfg.frames || 1);
const TOTAL_DUR = Number(cfg.duration || FRAMES / FPS);
const params = cfg.engine_params || {};
const template = String(params.template || 'optic_pathway');
const inset = Boolean(params.stage_inset);
const THREE_BUILD_DIR = path.join(wbDir, 'node_modules/three/build');

const SCENE_HTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<style>html,body{margin:0;padding:0;overflow:hidden;background:#081020;width:${W}px;height:${H}px}canvas{display:block;position:absolute;left:0;top:0}</style>
</head><body><canvas id="gl" width="${W}" height="${H}"></canvas><canvas id="hud" width="${W}" height="${H}"></canvas>
<script type="module">
import * as THREE from '/three.module.js';

const W = ${W}, H = ${H}, TOTAL_DUR = ${TOTAL_DUR};
const PARAMS = ${JSON.stringify(params)};
const TEMPLATE = ${JSON.stringify(template)};
const INSET = ${JSON.stringify(inset)};
const FONT = '"PingFang SC", "Hiragino Sans GB", sans-serif';

const glCanvas = document.getElementById('gl');
const hudCanvas = document.getElementById('hud');
const hctx = hudCanvas.getContext('2d');
const compCanvas = document.createElement('canvas');
compCanvas.width = W; compCanvas.height = H;
const cctx = compCanvas.getContext('2d', { willReadFrequently: true });

const renderer = new THREE.WebGLRenderer({ canvas: glCanvas, antialias: true, preserveDrawingBuffer: true });
renderer.setSize(W, H, false);
renderer.setPixelRatio(1);
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();
scene.background = new THREE.Color(INSET ? 0xefe9da : 0x070d19);
scene.fog = new THREE.FogExp2(INSET ? 0xefe9da : 0x070d19, 0.022);
const camera = new THREE.PerspectiveCamera(INSET ? 34 : 38, W / H, 0.1, 100);

const gradData = new Uint8Array([70,70,70,255, 138,138,138,255, 210,210,210,255, 255,255,255,255]);
const gradMap = new THREE.DataTexture(gradData, 4, 1, THREE.RGBAFormat);
gradMap.minFilter = THREE.NearestFilter; gradMap.magFilter = THREE.NearestFilter; gradMap.needsUpdate = true;

scene.add(new THREE.DirectionalLight(0xf1f6ff, 2.2).translateX(6).translateY(9).translateZ(8));
scene.add(new THREE.DirectionalLight(0x38bdf8, 1.45).translateX(-8).translateY(3).translateZ(-6));
scene.add(new THREE.HemisphereLight(0xa5b4fc, 0x1e293b, 0.78));

function makeToon(geo, color, outScale = 1.06, opacity = 1.0, emissive = 0x000000, emInt = 0.0) {
  const g = new THREE.Group();
  const mat = new THREE.MeshToonMaterial({ color, gradientMap: gradMap, transparent: opacity < 1, opacity, emissive, emissiveIntensity: emInt });
  g.add(new THREE.Mesh(geo, mat));
  const hull = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: 0x050914, side: THREE.BackSide, transparent: opacity < 1, opacity: opacity * 0.85 }));
  hull.scale.setScalar(outScale);
  g.add(hull);
  return { group: g, mat };
}

function projectToScreen(v) {
  const p = v.clone().project(camera);
  return { x: (p.x * 0.5 + 0.5) * W, y: (-p.y * 0.5 + 0.5) * H };
}

function drawCallout(pos, title, sub, color, dy = -34, dx = 14) {
  hctx.save();
  hctx.fillStyle = color;
  hctx.beginPath(); hctx.arc(pos.x, pos.y, 5, 0, Math.PI * 2); hctx.fill();
  const lx = Math.max(28, Math.min(W - 208, pos.x + dx));
  const ly = Math.max(INSET ? 126 : 108, Math.min(H - 42, pos.y + dy));
  hctx.strokeStyle = color; hctx.lineWidth = 2.2;
  hctx.beginPath(); hctx.moveTo(pos.x, pos.y); hctx.lineTo(lx, ly); hctx.lineTo(lx + 158, ly); hctx.stroke();
  hctx.fillStyle = INSET ? 'rgba(255,253,247,0.95)' : 'rgba(15,23,42,0.88)';
  hctx.beginPath(); hctx.roundRect(lx, ly - 28, 174, 52, 8); hctx.fill();
  hctx.strokeStyle = color; hctx.lineWidth = 1.6; hctx.stroke();
  hctx.fillStyle = INSET ? '#1E293B' : '#F8FAFC'; hctx.font = '800 17px ' + FONT; hctx.fillText(title, lx + 10, ly - 7);
  hctx.fillStyle = INSET ? '#475569' : 'rgba(203,213,225,0.92)'; hctx.font = '700 14px ' + FONT; hctx.fillText(sub, lx + 10, ly + 15);
  hctx.restore();
}

function drawFrameBorderAndHeader(kicker, title, badgeTxt, badgeCol) {
  if (INSET) {
    // Seamless oak bevel frame matching Dr.咩 papercut stage (rgb(178,133,89) at y=556)
    hctx.fillStyle = '#B28559';
    hctx.fillRect(0, H - 12, W, 12);
    hctx.fillRect(0, 0, 12, H);
    hctx.fillRect(W - 12, 0, 12, H);
    hctx.fillRect(0, 0, W, 10);
    hctx.strokeStyle = '#7A5B3E'; hctx.lineWidth = 2; hctx.strokeRect(12, 10, W - 24, H - 22);
  }
  if (!INSET) {
    const topScrim = hctx.createLinearGradient(0, 0, 0, 118);
    topScrim.addColorStop(0, 'rgba(6,12,24,0.78)'); topScrim.addColorStop(1, 'rgba(6,12,24,0)');
    hctx.fillStyle = topScrim; hctx.fillRect(0, 0, W, 118);
  }
  hctx.fillStyle = INSET ? '#C2593F' : '#60A5FA'; hctx.font = '800 15px ' + FONT; hctx.fillText(kicker, 42, INSET ? 40 : 46);
  hctx.fillStyle = INSET ? '#22302B' : '#F8FAFC'; hctx.font = '900 ' + (INSET ? 28 : 34) + 'px ' + FONT; hctx.fillText(title, 42, INSET ? 78 : 90);
  if (badgeTxt) {
    hctx.save();
    hctx.fillStyle = INSET ? 'rgba(255,253,247,0.95)' : 'rgba(15,23,42,0.85)'; hctx.strokeStyle = badgeCol; hctx.lineWidth = 2.5;
    hctx.beginPath(); hctx.roundRect(W - 312, INSET ? 26 : 36, 268, 52, 10); hctx.fill(); hctx.stroke();
    hctx.fillStyle = badgeCol; hctx.font = '800 18px ' + FONT; hctx.textAlign = 'center'; hctx.textBaseline = 'middle';
    hctx.fillText(badgeTxt, W - 178, (INSET ? 26 : 36) + 26);
    hctx.restore();
  }
}

let updateFn = () => {};

if (TEMPLATE === 'receptor_antagonist') {
  // === 3D A2A ADENOSINE RECEPTOR ANTAGONISM (Caffeine vs Adenosine) ===
  const grid = new THREE.GridHelper(32, 32, 0x1e3a8a, 0x111f3d); grid.position.y = -3.3; scene.add(grid);

  // Curved stylized neural synaptic membrane slab
  const memGeo = new THREE.BoxGeometry(10.8, 0.72, 4.6, 12, 2, 4);
  const posAttr = memGeo.attributes.position;
  for (let i = 0; i < posAttr.count; i++) {
    const x = posAttr.getX(i);
    posAttr.setY(i, posAttr.getY(i) + Math.sin(x * 0.35) * 0.22);
  }
  memGeo.computeVertexNormals();
  const membrane = makeToon(memGeo, 0x334155, 1.03, 0.96);
  membrane.group.position.set(0, -1.55, 0);
  scene.add(membrane.group);

  // 3 cup-shaped A2A receptor pockets along the membrane
  const receptorXs = [-2.9, 0.0, 2.9];
  const receptors = receptorXs.map((rx) => {
    const rg = new THREE.Group();
    const my = -1.1 + Math.sin(rx * 0.35) * 0.22;
    rg.position.set(rx, my, 0);
    const cupGeo = new THREE.CylinderGeometry(0.92, 0.68, 1.15, 24, 1, false);
    const cup = makeToon(cupGeo, 0x6366f1, 1.06, 0.94, 0x4338ca, 0.35);
    cup.group.position.y = 0.25;
    rg.add(cup.group);
    const ringGeo = new THREE.TorusGeometry(0.96, 0.09, 12, 32);
    const ringMat = new THREE.MeshBasicMaterial({ color: 0xfbbf24 });
    const ring = new THREE.Mesh(ringGeo, ringMat);
    ring.rotation.x = Math.PI / 2; ring.position.y = 0.85;
    rg.add(ring);
    scene.add(rg);
    return { rg, cup, ring, ringMat, x: rx, topY: my + 0.88 };
  });

  // Golden smooth spheres = Adenosine (sleepiness molecules trying to dock)
  const adenoGeo = new THREE.SphereGeometry(0.46, 28, 22);
  const adenosines = receptorXs.map((rx, i) => {
    const a = makeToon(adenoGeo, 0xfbbf24, 1.07, 1.0, 0xf59e0b, 0.65);
    scene.add(a.group);
    return { obj: a, baseX: rx, idx: i };
  });

  // Cool cyan faceted octahedrons = Caffeine antagonist molecules swooping in to block receptors!
  const caffGeo = new THREE.OctahedronGeometry(0.52, 0);
  const caffeines = receptorXs.map((rx, i) => {
    const c = makeToon(caffGeo, 0x38bdf8, 1.08, 1.0, 0x0284c7, 0.72);
    scene.add(c.group);
    return { obj: c, baseX: rx, idx: i };
  });

  // Ambient floating caffeine crystal cloud (42 particles)
  const miniGeo = new THREE.OctahedronGeometry(0.14, 0);
  const minis = [];
  for (let i = 0; i < 42; i++) {
    const m = new THREE.Mesh(miniGeo, new THREE.MeshToonMaterial({ color: i % 3 === 0 ? 0xfcd34d : 0x60a5fa, gradientMap: gradMap, emissive: i % 3 === 0 ? 0xf59e0b : 0x0284c7, emissiveIntensity: 0.45 }));
    scene.add(m);
    minis.push({ m, sx: Math.sin(i * 19.3) * 5.6, sy: 0.8 + (i % 7) * 0.55, sz: Math.cos(i * 13.7) * 2.8, ph: i * 0.7 });
  }

  updateFn = (t) => {
    const p = Math.min(1, Math.max(0, t / Math.max(0.2, TOTAL_DUR)));
    const dockP = Math.min(1, Math.max(0, (p - 0.16) / 0.36));
    const easeDock = 1 - Math.pow(1 - dockP, 3);
    const camAng = -0.26 + p * 0.56;
    const rad = INSET ? 10.6 - p * 1.1 : 11.4 - p * 1.2;
    camera.position.set(Math.sin(camAng) * rad * 0.55, 2.3 + Math.sin(t * 0.5) * 0.35, Math.cos(camAng) * rad);
    camera.lookAt(0, -0.05, 0);

    receptors.forEach((rec, i) => {
      const stagger = Math.min(1, Math.max(0, (p - 0.18 - i * 0.10) / 0.24));
      const ed = 1 - Math.pow(1 - stagger, 3);
      // Caffeine zooms down from upper right and locks right into the receptor pocket!
      const caff = caffeines[i];
      caff.obj.group.position.set(
        rec.x + (1 - ed) * (2.6 + i * 0.4),
        rec.topY + 0.18 + (1 - ed) * 3.1,
        (1 - ed) * 1.4
      );
      caff.obj.group.rotation.y = t * 1.4 + i;
      caff.obj.group.rotation.x = t * 0.7;

      // Adenosine starts descending peacefully, then bounces away blocked!
      const ad = adenosines[i];
      const bounce = Math.min(1, Math.max(0, (p - 0.22 - i * 0.10) / 0.34));
      ad.obj.group.position.set(
        rec.x - bounce * (1.25 + (i % 2) * 0.35),
        rec.topY + 0.3 + (1 - Math.min(1, p * 2.6)) * 1.8 + Math.sin(bounce * Math.PI) * 1.35 + bounce * 0.95,
        Math.sin(bounce * Math.PI) * 0.95
      );

      // Receptor halo flips from warm amber (ready for sleep) to electric cyan (BLOCKED!)
      rec.ringMat.color.setHex(ed > 0.45 ? 0x38bdf8 : 0xfbbf24);
      rec.cup.mat.emissive.setHex(ed > 0.45 ? 0x0284c7 : 0x4338ca);
      rec.ring.scale.setScalar(1.0 + Math.sin(t * 5 + i) * 0.06);
    });

    minis.forEach((it) => {
      it.m.position.set(it.sx + Math.sin(t * 0.8 + it.ph) * 0.4, it.sy + Math.cos(t * 1.2 + it.ph) * 0.28, it.sz);
      it.m.rotation.y = t + it.ph;
    });

    renderer.render(scene, camera);
    hctx.clearRect(0, 0, W, H);
    drawFrameBorderAndHeader(
      PARAMS.kicker || 'Dr.咩 机理放大镜 · 神经突触剖面',
      PARAMS.title || '咖啡因抢占困意受体，把“腺苷”挡在门外',
      dockP > 0.45 ? (PARAMS.badge_text || '困意信号被强行拦截') : '等待腺苷结合...',
      dockP > 0.45 ? '#0284C7' : '#B45309'
    );
    drawCallout(projectToScreen(new THREE.Vector3(-2.9, 0.9, 0)), PARAMS.ligand_a_label || '腺苷（困意分子）', '被弹开无法入座', '#D97706', 44, -155);
    drawCallout(projectToScreen(new THREE.Vector3(0.0, 0.1 + (1 - easeDock) * 1.4, 0)), PARAMS.ligand_b_label || '咖啡因晶块', '提前卡死受体口袋', '#0284C7', -66, 26);
    drawCallout(projectToScreen(new THREE.Vector3(2.9, -1.1, 0)), PARAMS.receptor_label || 'A2A 困意受体', '神经突触膜表面', '#4F46E5', 42, -148);
  };
} else {
  // === Original optic_pathway template preserved ===
  const grid = new THREE.GridHelper(32, 32, 0x1d4ed8, 0x13223f); grid.position.y = -3.1; scene.add(grid);
  const eye = makeToon(new THREE.SphereGeometry(1.38, 32, 24, 0, Math.PI * 1.45, 0, Math.PI), 0xe2e8f0, 1.04, 0.62);
  eye.group.position.set(-1.9, 0.1, 0); eye.group.rotation.y = -Math.PI * 0.25; scene.add(eye.group);
  const scn = makeToon(new THREE.SphereGeometry(0.58, 24, 18), 0xf87171, 1.09, 1.0, 0xdc2626, 0.55);
  scn.group.position.set(2.2, -0.35, 0); scene.add(scn.group);
  const pineal = makeToon(new THREE.SphereGeometry(0.58, 36, 28), 0xfbbf24, 1.09, 1.0, 0xf59e0b, 0.85);
  pineal.group.position.set(3.9, 0.55, -0.1); scene.add(pineal.group);
  const curve = new THREE.CatmullRomCurve3([new THREE.Vector3(-5.5,0,0), new THREE.Vector3(-1.9,0.08,0), new THREE.Vector3(2.2,-0.35,0), new THREE.Vector3(3.9,0.55,-0.1)]);
  scene.add(makeToon(new THREE.TubeGeometry(curve, 48, 0.2, 12, false), 0x60a5fa, 1.14, 0.72, 0x1d4ed8, 0.45).group);

  updateFn = (t) => {
    const p = Math.min(1, t / Math.max(0.1, TOTAL_DUR));
    camera.position.set(Math.sin(-0.4 + p * 0.8) * 9.2, 2.5, Math.cos(-0.4 + p * 0.8) * 12.2);
    camera.lookAt(0.2, 0.05, 0);
    renderer.render(scene, camera);
    hctx.clearRect(0, 0, W, H);
    drawFrameBorderAndHeader('THREE.JS NPR 3D · OPTIC PATHWAY', '460nm 光子如何直抵生物钟司令部', '', '#60A5FA');
    drawCallout(projectToScreen(new THREE.Vector3(-1.9, 1.38, 0)), 'ipRGC 感光', '视网膜神经节细胞', '#38BDF8', -42, 14);
    drawCallout(projectToScreen(new THREE.Vector3(2.2, -0.95, 0)), 'SCN 核心', '昼夜节律总控核团', '#F87171', 56, 22);
    drawCallout(projectToScreen(new THREE.Vector3(3.9, 1.25, 0)), '松果体', '褪黑素分泌', '#FBBF24', -40, 14);
  };
}

let ws = null;
window.__connectWs = async (wsUrl) => {
  await new Promise((resolve, reject) => {
    ws = new WebSocket(wsUrl); ws.binaryType = 'arraybuffer';
    ws.onopen = resolve; ws.onerror = reject;
  });
};
window.__renderAndSend = (frameIdx, t) => {
  updateFn(t);
  cctx.drawImage(glCanvas, 0, 0);
  cctx.drawImage(hudCanvas, 0, 0);
  const img = cctx.getImageData(0, 0, W, H);
  const pkt = new Uint8Array(4 + img.data.byteLength);
  new DataView(pkt.buffer).setUint32(0, frameIdx, true);
  pkt.set(new Uint8Array(img.data.buffer, img.data.byteOffset, img.data.byteLength), 4);
  ws.send(pkt.buffer);
};
window.__ready = true;
</script></body></html>`;

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => { process.stdout.once('drain', resolve); process.stdout.once('error', reject); });
}

async function main() {
  const server = http.createServer((reqHttp, res) => {
    const reqPath = (reqHttp.url || '/').split('?')[0];
    if (reqPath.endsWith('.js')) {
      const fp = path.join(THREE_BUILD_DIR, path.basename(reqPath));
      if (fs.existsSync(fp) && fs.statSync(fp).isFile()) {
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
        fs.createReadStream(fp).pipe(res);
        return;
      }
      res.writeHead(404); res.end('not found'); return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(SCENE_HTML);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const wss = new WebSocketServer({ server, maxPayload: W * H * 4 + 1024 });
  let frameResolver = null;
  const frameQueue = [];
  wss.on('connection', (sock) => {
    sock.on('message', (data) => {
      const buf = Buffer.isBuffer(data) ? data : Buffer.from(data);
      if (frameResolver) { const fn = frameResolver; frameResolver = null; fn(buf); }
      else frameQueue.push(buf);
    });
  });
  const nextFramePacket = () => frameQueue.length > 0 ? Promise.resolve(frameQueue.shift()) : new Promise((r) => { frameResolver = r; });

  let browser;
  try {
    browser = await chromium.launch({
      headless: true,
      args: ['--use-gl=angle', '--use-angle=metal', '--enable-webgl', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'],
    });
    const page = await browser.newPage({ viewport: { width: W, height: H } });
    page.on('pageerror', (e) => console.error('THREE_PAGE_ERR:', e.message));
    page.on('console', (m) => { if (m.type() === 'error') console.error('THREE_CONSOLE_ERR:', m.text()); });
    await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
    await page.evaluate((url) => window.__connectWs(url), `ws://127.0.0.1:${port}/`);
    console.error(JSON.stringify({ event: 'engine_ready', engine: 'three_npr_3d', version: '2.0.0', template, inset, width: W, height: H, fps: FPS, frames: FRAMES }));
    for (let f = 0; f < FRAMES; f++) {
      const pktPromise = nextFramePacket();
      await page.evaluate(([fi, ts]) => window.__renderAndSend(fi, ts), [f, f / FPS]);
      await writeChunk(await pktPromise);
    }
    process.stdout.end();
  } finally {
    if (browser) await browser.close().catch(() => {});
    wss.close();
    server.close();
  }
}

main().catch((err) => { console.error(err?.stack || err); process.exit(1); });
