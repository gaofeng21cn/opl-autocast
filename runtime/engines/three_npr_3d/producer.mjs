// Three.js NPR 3D Engine Plugin (`raw_rgba_stream`):
// - Launches headless Chromium via Playwright with WebGL ANGLE enabled
// - Serves a local static page + binary WebSocket receiver (`127.0.0.1:0`) for zero-base64 RGBA streaming
// - Pure deterministic function `window.__renderFrame(t)` renders:
//   * Translucent cutaway 3D eye -> optic nerve -> SCN -> pineal pathway
//   * Cel/Toon shaded forms + inverted-hull comic ink outlines
//   * 650+ glowing 460nm blue photon particles streaming along 3D CatmullRomCurve3
//   * Crisp 2D canvas HUD overlay composited inside the browser so Chinese text is pixel-sharp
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
const mode = String(params.mode || 'full');

const THREE_BUILD_DIR = path.join(wbDir, 'node_modules/three/build');
const SCENE_HTML = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  html, body { margin: 0; padding: 0; overflow: hidden; background: #070D19; width: ${W}px; height: ${H}px; }
  canvas { display: block; position: absolute; left: 0; top: 0; }
</style>
</head>
<body>
<canvas id="gl" width="${W}" height="${H}"></canvas>
<canvas id="hud" width="${W}" height="${H}"></canvas>
<script type="module">
import * as THREE from '/three.module.js';

const W = ${W}, H = ${H}, TOTAL_DUR = ${TOTAL_DUR}, MODE = ${JSON.stringify(mode)};
const glCanvas = document.getElementById('gl');
const hudCanvas = document.getElementById('hud');
const hctx = hudCanvas.getContext('2d');
const compCanvas = document.createElement('canvas');
compCanvas.width = W; compCanvas.height = H;
const cctx = compCanvas.getContext('2d', { willReadFrequently: true });

const renderer = new THREE.WebGLRenderer({
  canvas: glCanvas,
  antialias: true,
  alpha: false,
  preserveDrawingBuffer: true,
  powerPreference: 'high-performance',
});
renderer.setSize(W, H, false);
renderer.setPixelRatio(1);
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x070d19);
scene.fog = new THREE.FogExp2(0x070d19, 0.036);

const camera = new THREE.PerspectiveCamera(38, W / H, 0.1, 100);

// 4-step quantized toon gradient map (Cel shading)
const gradData = new Uint8Array([
  65, 65, 65, 255,
  128, 128, 128, 255,
  205, 205, 205, 255,
  255, 255, 255, 255,
]);
const gradMap = new THREE.DataTexture(gradData, 4, 1, THREE.RGBAFormat);
gradMap.minFilter = THREE.NearestFilter;
gradMap.magFilter = THREE.NearestFilter;
gradMap.needsUpdate = true;

// Lights: crisp cool rim + warm fill for 3D legibility
const keyLight = new THREE.DirectionalLight(0xeef6ff, 2.2);
keyLight.position.set(6, 9, 8);
scene.add(keyLight);
const rimLight = new THREE.DirectionalLight(0x3b82f6, 1.5);
rimLight.position.set(-8, 2, -6);
scene.add(rimLight);
const ambLight = new THREE.HemisphereLight(0x93c5fd, 0x1e293b, 0.72);
scene.add(ambLight);

function makeToonWithOutline(geo, color, outlineScale = 1.055, opacity = 1.0, emissive = 0x000000, emissiveIntensity = 0.0) {
  const g = new THREE.Group();
  const mat = new THREE.MeshToonMaterial({
    color,
    gradientMap: gradMap,
    transparent: opacity < 1.0,
    opacity,
    emissive,
    emissiveIntensity,
  });
  const mesh = new THREE.Mesh(geo, mat);
  g.add(mesh);
  const outMat = new THREE.MeshBasicMaterial({
    color: 0x050914,
    side: THREE.BackSide,
    transparent: opacity < 1.0,
    opacity: opacity * 0.85,
  });
  const hull = new THREE.Mesh(geo, outMat);
  hull.scale.setScalar(outlineScale);
  g.add(hull);
  return { group: g, mesh, mat, hull };
}

// Background subtle scientific coordinate grid floor
const grid = new THREE.GridHelper(32, 32, 0x1d4ed8, 0x13223f);
grid.position.y = -3.1;
scene.add(grid);

// Smartphone slab (left foreground emitter)
const phoneGeo = new THREE.BoxGeometry(0.28, 2.55, 1.42);
const phone = makeToonWithOutline(phoneGeo, 0x1e293b, 1.04);
phone.group.position.set(-5.7, 0.0, 0.0);
scene.add(phone.group);
const screenGeo = new THREE.PlaneGeometry(1.24, 2.28);
const screenMat = new THREE.MeshBasicMaterial({ color: 0x60a5fa, side: THREE.DoubleSide });
const screenMesh = new THREE.Mesh(screenGeo, screenMat);
screenMesh.rotation.y = Math.PI / 2;
screenMesh.position.set(-5.54, 0.0, 0.0);
scene.add(screenMesh);

// Translucent Cutaway 3D Eyeball (sphere + cornea bulge + glowing retina shell)
const eyeGroup = new THREE.Group();
eyeGroup.position.set(-1.9, 0.1, 0.0);
const scleraGeo = new THREE.SphereGeometry(1.38, 32, 24, 0, Math.PI * 1.45, 0, Math.PI);
const sclera = makeToonWithOutline(scleraGeo, 0xe2e8f0, 1.04, 0.62);
sclera.group.rotation.y = -Math.PI * 0.25;
eyeGroup.add(sclera.group);

// Cornea + Lens
const lensGeo = new THREE.SphereGeometry(0.55, 24, 18);
const lens = makeToonWithOutline(lensGeo, 0xbae6fd, 1.06, 0.82, 0x38bdf8, 0.25);
lens.group.scale.set(0.45, 1.0, 1.0);
lens.group.position.set(-1.12, 0, 0);
eyeGroup.add(lens.group);

// Inner retina sensitive band (ipRGC)
const retinaGeo = new THREE.SphereGeometry(1.18, 28, 20, -Math.PI * 0.38, Math.PI * 0.76, Math.PI * 0.28, Math.PI * 0.44);
const retinaMat = new THREE.MeshToonMaterial({
  color: 0x38bdf8,
  emissive: 0x2563eb,
  emissiveIntensity: 0.9,
  gradientMap: gradMap,
  side: THREE.DoubleSide,
});
const retinaMesh = new THREE.Mesh(retinaGeo, retinaMat);
eyeGroup.add(retinaMesh);
scene.add(eyeGroup);

// Stylized translucent brain silhouette dome behind eye
const brainGeo = new THREE.SphereGeometry(2.55, 28, 20);
const brainShell = new THREE.Mesh(
  brainGeo,
  new THREE.MeshBasicMaterial({ color: 0x1e3a8a, wireframe: true, transparent: true, opacity: 0.16 }),
);
brainShell.scale.set(1.25, 0.95, 0.92);
brainShell.position.set(2.8, 0.45, 0.0);
scene.add(brainShell);

// Optic nerve -> SCN -> Pineal neural spline curve
const pathCurve = new THREE.CatmullRomCurve3([
  new THREE.Vector3(-5.5, 0.0, 0.0),
  new THREE.Vector3(-3.0, 0.05, 0.0),
  new THREE.Vector3(-0.7, 0.08, 0.0),
  new THREE.Vector3(0.8, 0.12, 0.15),
  new THREE.Vector3(2.2, -0.35, 0.0),
  new THREE.Vector3(3.9, 0.55, -0.1),
]);
const nerveCurve = new THREE.CatmullRomCurve3([
  new THREE.Vector3(-0.72, 0.08, 0.0),
  new THREE.Vector3(0.85, 0.02, 0.12),
  new THREE.Vector3(2.2, -0.35, 0.0),
  new THREE.Vector3(3.9, 0.55, -0.1),
]);
const tubeGeo = new THREE.TubeGeometry(nerveCurve, 48, 0.22, 12, false);
const tube = makeToonWithOutline(tubeGeo, 0x60a5fa, 1.15, 0.72, 0x1d4ed8, 0.45);
scene.add(tube.group);

// SCN (Suprachiasmatic Nucleus) core hub
const scnGeo = new THREE.SphereGeometry(0.58, 24, 18);
const scn = makeToonWithOutline(scnGeo, 0xf87171, 1.09, 1.0, 0xdc2626, 0.55);
scn.group.position.set(2.2, -0.35, 0.0);
scene.add(scn.group);

// SCN pulsing halo rings
const ringGeo = new THREE.TorusGeometry(0.92, 0.045, 10, 40);
const ringMat = new THREE.MeshBasicMaterial({ color: 0xfca5a5, transparent: true, opacity: 0.7 });
const scnRing = new THREE.Mesh(ringGeo, ringMat);
scnRing.position.copy(scn.group.position);
scene.add(scnRing);

// Pineal Gland (smooth high-subdivision melatonin core — glows warm amber, dims smoothly)
const pinealGeo = new THREE.SphereGeometry(0.58, 36, 28);
const pineal = makeToonWithOutline(pinealGeo, 0xfbbf24, 1.09, 1.0, 0xf59e0b, 0.85);
pineal.group.position.set(3.9, 0.55, -0.1);
scene.add(pineal.group);

// 650 glowing blue photon particles streaming deterministically along pathCurve
const PARTICLE_COUNT = 650;
const pPositions = new Float32Array(PARTICLE_COUNT * 3);
const pColors = new Float32Array(PARTICLE_COUNT * 3);
const pMeta = [];
function pseudo(i, salt) {
  const x = Math.sin(i * 127.1 + salt * 311.7) * 43758.5453;
  return x - Math.floor(x);
}
for (let i = 0; i < PARTICLE_COUNT; i++) {
  pMeta.push({
    offset: pseudo(i, 1),
    speed: 0.24 + pseudo(i, 2) * 0.22,
    rad: 0.06 + pseudo(i, 3) * 0.42,
    ang: pseudo(i, 4) * Math.PI * 2,
    freq: 3 + pseudo(i, 5) * 6,
  });
}
const pGeo = new THREE.BufferGeometry();
pGeo.setAttribute('position', new THREE.BufferAttribute(pPositions, 3));
pGeo.setAttribute('color', new THREE.BufferAttribute(pColors, 3));
const pMat = new THREE.PointsMaterial({
  size: 0.16,
  vertexColors: true,
  transparent: true,
  opacity: 0.92,
  blending: THREE.AdditiveBlending,
  depthWrite: false,
});
const particles = new THREE.Points(pGeo, pMat);
scene.add(particles);

const tmpPt = new THREE.Vector3();

function projectToScreen(vec3) {
  const p = vec3.clone().project(camera);
  return { x: (p.x * 0.5 + 0.5) * W, y: (-p.y * 0.5 + 0.5) * H };
}

function drawCalloutLabel(pos, title, sub, color, dy = -34, dx = 14) {
  hctx.save();
  hctx.fillStyle = color;
  hctx.beginPath();
  hctx.arc(pos.x, pos.y, 5, 0, Math.PI * 2);
  hctx.fill();
  const lx = pos.x + dx;
  const ly = pos.y + dy;
  hctx.strokeStyle = color;
  hctx.lineWidth = 2;
  hctx.beginPath();
  hctx.moveTo(pos.x, pos.y);
  hctx.lineTo(lx, ly);
  hctx.lineTo(lx + 128, ly);
  hctx.stroke();
  hctx.fillStyle = '#F8FAFC';
  hctx.font = '700 18px "PingFang SC", "Hiragino Sans GB", sans-serif';
  hctx.fillText(title, lx + 4, ly - 8);
  hctx.fillStyle = 'rgba(203,213,225,0.92)';
  hctx.font = '600 13px "PingFang SC", "Hiragino Sans GB", sans-serif';
  hctx.fillText(sub, lx + 4, ly + 17);
  hctx.restore();
}

let ws = null;
window.__connectWs = async (wsUrl) => {
  await new Promise((resolve, reject) => {
    ws = new WebSocket(wsUrl);
    ws.binaryType = 'arraybuffer';
    ws.onopen = resolve;
    ws.onerror = reject;
  });
};

window.__renderAndSend = (frameIdx, t) => {
  const progress = Math.min(1, Math.max(0, t / Math.max(0.1, TOTAL_DUR)));
  // Smooth cinematic 3D orbit + zoom-in toward SCN & pineal
  const orbitAngle = MODE === 'pathway_shot'
    ? -0.32 + progress * 0.88
    : -0.45 + Math.sin(progress * Math.PI * 1.15) * 0.62;
  const radius = MODE === 'pathway_shot'
    ? 12.2 - progress * 2.1
    : 13.8 - Math.sin(progress * Math.PI) * 3.0;
  const camY = 2.6 + Math.sin(t * 0.55) * 0.9;
  camera.position.set(Math.sin(orbitAngle) * radius * 0.72 + 0.1, camY, Math.cos(orbitAngle) * radius);
  camera.lookAt(0.2 + Math.sin(progress * Math.PI) * 0.5, 0.05, 0);

  // Subtle biological breathing
  const pulse = 1.0 + 0.08 * Math.sin(t * 5.2);
  scn.group.scale.setScalar(pulse);
  scnRing.rotation.x = t * 1.4;
  scnRing.rotation.y = t * 0.9;
  scnRing.scale.setScalar(0.85 + 0.45 * ((t * 0.85) % 1));
  ringMat.opacity = 0.85 * (1 - ((t * 0.85) % 1));

  const suppression = Math.min(1, Math.max(0, (t - 1.2) / 3.0));
  pineal.mat.emissiveIntensity = 1.0 - suppression * 0.78;
  pineal.group.rotation.y = t * 0.6;
  pineal.group.scale.setScalar(1.0 - suppression * 0.22);
  brainShell.rotation.y = Math.sin(t * 0.3) * 0.08;
  phone.group.position.y = Math.sin(t * 1.8) * 0.08;
  screenMesh.position.y = phone.group.position.y;

  // Update 650 blue photon particles strictly as pure function of t
  const posArr = pGeo.attributes.position.array;
  const colArr = pGeo.attributes.color.array;
  for (let i = 0; i < PARTICLE_COUNT; i++) {
    const m = pMeta[i];
    const u = (m.offset + t * m.speed) % 1.0;
    pathCurve.getPointAt(u, tmpPt);
    const spread = u < 0.35 ? (1.0 - u) * 0.95 : 0.42;
    const rad = m.rad * spread;
    const a = m.ang + t * 2.2 + u * m.freq;
    posArr[i * 3] = tmpPt.x;
    posArr[i * 3 + 1] = tmpPt.y + Math.sin(a) * rad;
    posArr[i * 3 + 2] = tmpPt.z + Math.cos(a) * rad;
    // Color shifts from electric blue (460nm) near eye to alert coral/cyan near SCN
    const r = u > 0.72 ? 0.98 : 0.28 + 0.18 * u;
    const g = u > 0.72 ? 0.46 : 0.62 + 0.22 * (1 - u);
    const b = u > 0.72 ? 0.44 : 1.0;
    colArr[i * 3] = r;
    colArr[i * 3 + 1] = g;
    colArr[i * 3 + 2] = b;
  }
  pGeo.attributes.position.needsUpdate = true;
  pGeo.attributes.color.needsUpdate = true;

  renderer.render(scene, camera);

  // Crisp 2D HUD overlay
  hctx.clearRect(0, 0, W, H);
  hctx.fillStyle = '#60A5FA';
  hctx.font = '700 15px "PingFang SC", "Hiragino Sans GB", sans-serif';
  hctx.fillText('THREE.JS NPR 3D  ·  TOON SHADING + INVERTED-HULL OUTLINE + 650 PHOTONS', 52, 50);

  hctx.fillStyle = '#F8FAFC';
  hctx.font = '900 34px "PingFang SC", "Hiragino Sans GB", sans-serif';
  const hdrTitle = MODE === 'pathway_shot'
    ? '蓝光穿透 3D 视网膜 → 视交叉上核（SCN）通路'
    : '460nm 光子如何直抵大脑“生物钟司令部”';
  hctx.fillText(hdrTitle, 52, 96);

  drawCalloutLabel(projectToScreen(new THREE.Vector3(-5.5, 1.35, 0)), '手机蓝光', '460–480nm 波段', '#60A5FA', -38, 12);
  drawCalloutLabel(projectToScreen(new THREE.Vector3(-1.9, 1.38, 0)), 'ipRGC 感光', '视网膜神经节细胞', '#38BDF8', -42, 14);
  drawCalloutLabel(projectToScreen(new THREE.Vector3(2.2, -0.95, 0)), 'SCN 核心', '昼夜节律总控核团', '#F87171', 56, 22);
  drawCalloutLabel(projectToScreen(new THREE.Vector3(3.9, 1.25, 0)), '松果体', '褪黑素活性 ' + Math.round((1 - suppression * 0.62) * 100) + '%', '#FBBF24', -40, 14);

  hctx.fillStyle = 'rgba(203,213,225,0.65)';
  hctx.font = '600 13px "PingFang SC", "Hiragino Sans GB", sans-serif';
  hctx.fillText('OPL AutoCast Plugin #5 · three_npr_3d · t=' + t.toFixed(2) + 's / ' + TOTAL_DUR.toFixed(2) + 's', 52, H - 22);

  // Composite WebGL + 2D HUD and stream raw RGBA bytes directly over local binary WS
  cctx.drawImage(glCanvas, 0, 0);
  cctx.drawImage(hudCanvas, 0, 0);
  const img = cctx.getImageData(0, 0, W, H);
  const pkt = new Uint8Array(4 + img.data.byteLength);
  new DataView(pkt.buffer).setUint32(0, frameIdx, true);
  pkt.set(new Uint8Array(img.data.buffer, img.data.byteOffset, img.data.byteLength), 4);
  ws.send(pkt.buffer);
};

window.__ready = true;
</script>
</body>
</html>`;

async function writeChunk(buf) {
  if (process.stdout.write(buf)) return;
  await new Promise((resolve, reject) => {
    process.stdout.once('drain', resolve);
    process.stdout.once('error', reject);
  });
}

async function main() {
  const server = http.createServer((reqHttp, res) => {
    const reqPath = (reqHttp.url || '/').split('?')[0];
    if (reqPath.endsWith('.js')) {
      const safeName = path.basename(reqPath);
      const fp = path.join(THREE_BUILD_DIR, safeName);
      if (fs.existsSync(fp) && fs.statSync(fp).isFile()) {
        res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
        fs.createReadStream(fp).pipe(res);
        return;
      }
      res.writeHead(404);
      res.end('not found');
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(SCENE_HTML);
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const wss = new WebSocketServer({ server, maxPayload: W * H * 4 + 1024 });

  let frameResolver = null;
  let frameQueue = [];
  wss.on('connection', (sock) => {
    sock.on('message', (data) => {
      const buf = Buffer.isBuffer(data) ? data : Buffer.from(data);
      if (frameResolver) {
        const fn = frameResolver;
        frameResolver = null;
        fn(buf);
      } else {
        frameQueue.push(buf);
      }
    });
  });

  function nextFramePacket() {
    if (frameQueue.length > 0) return Promise.resolve(frameQueue.shift());
    return new Promise((resolve) => {
      frameResolver = resolve;
    });
  }

  let browser;
  try {
    browser = await chromium.launch({
      headless: true,
      args: [
        '--use-gl=angle',
        '--use-angle=metal',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ],
    });
    const page = await browser.newPage({ viewport: { width: W, height: H } });
    page.on('pageerror', (e) => console.error('THREE_PAGE_ERR:', e.message));
    page.on('console', (m) => { if (m.type() === 'error') console.error('THREE_CONSOLE_ERR:', m.text()); });
    await page.goto(`http://127.0.0.1:${port}/`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => window.__ready === true, { timeout: 15000 });
    await page.evaluate((url) => window.__connectWs(url), `ws://127.0.0.1:${port}/`);

    console.error(JSON.stringify({ event: 'engine_ready', engine: 'three_npr_3d', width: W, height: H, fps: FPS, frames: FRAMES, mode }));

    for (let f = 0; f < FRAMES; f++) {
      const t = f / FPS;
      const pktPromise = nextFramePacket();
      await page.evaluate(([fi, ts]) => window.__renderAndSend(fi, ts), [f, t]);
      const pkt = await pktPromise;
      await writeChunk(pkt);
    }
    process.stdout.end();
  } finally {
    if (browser) await browser.close().catch(() => {});
    wss.close();
    server.close();
  }
}

main().catch((err) => {
  console.error(err?.stack || err);
  process.exit(1);
});
