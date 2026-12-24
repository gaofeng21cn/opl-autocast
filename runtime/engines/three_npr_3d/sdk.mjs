// Thin browser-side NPR 3D Toon SDK (`/sdk.mjs`) for `three_npr_3d` v3.0.0.
import * as THREE from '/three.module.js';

export { THREE };

export const clamp01 = (v) => Math.max(0, Math.min(1, Number(v) || 0));
export const lerp = (a, b, t) => a + (b - a) * t;
export const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
export const easeInOutCubic = (x) => {
  const t = clamp01(x);
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
};

let _sharedGradMap = null;
function getSharedToonGradientMap() {
  if (_sharedGradMap) return _sharedGradMap;
  const gradData = new Uint8Array([
    70, 70, 70, 255,
    138, 138, 138, 255,
    210, 210, 210, 255,
    255, 255, 255, 255,
  ]);
  const tex = new THREE.DataTexture(gradData, 4, 1, THREE.RGBAFormat);
  tex.minFilter = THREE.NearestFilter;
  tex.magFilter = THREE.NearestFilter;
  tex.needsUpdate = true;
  _sharedGradMap = tex;
  return tex;
}

function isDarkHex(hexStr) {
  const s = String(hexStr || '').trim().replace(/^#/, '');
  if (s.length !== 6) return false;
  const r = parseInt(s.slice(0, 2), 16) || 0;
  const g = parseInt(s.slice(2, 4), 16) || 0;
  const b = parseInt(s.slice(4, 6), 16) || 0;
  return (0.299 * r + 0.587 * g + 0.114 * b) < 110;
}

export function makeToon(geometry, color, opts = {}, legacyOpacity, legacyEmissive, legacyEmInt) {
  let outlineScale = 1.06;
  let opacity = 1.0;
  let emissive = 0x000000;
  let emissiveIntensity = 0.0;
  let outlineColor = 0x050914;
  if (typeof opts === 'number') {
    outlineScale = opts;
    if (typeof legacyOpacity === 'number') opacity = legacyOpacity;
    if (legacyEmissive !== undefined) emissive = legacyEmissive;
    if (typeof legacyEmInt === 'number') emissiveIntensity = legacyEmInt;
  } else if (opts && typeof opts === 'object') {
    if (typeof opts.outlineScale === 'number') outlineScale = opts.outlineScale;
    if (typeof opts.opacity === 'number') opacity = opts.opacity;
    if (opts.emissive !== undefined) emissive = opts.emissive;
    if (typeof opts.emissiveIntensity === 'number') emissiveIntensity = opts.emissiveIntensity;
    if (opts.outlineColor !== undefined) outlineColor = opts.outlineColor;
  }
  const gradMap = getSharedToonGradientMap();
  const group = new THREE.Group();
  const mat = new THREE.MeshToonMaterial({
    color,
    gradientMap: gradMap,
    transparent: opacity < 1,
    opacity,
    emissive,
    emissiveIntensity,
  });
  const mesh = new THREE.Mesh(geometry, mat);
  group.add(mesh);
  if (outlineScale > 1.0) {
    const hullMat = new THREE.MeshBasicMaterial({
      color: outlineColor,
      side: THREE.BackSide,
      transparent: opacity < 1,
      opacity: opacity * 0.85,
    });
    const hull = new THREE.Mesh(geometry, hullMat);
    hull.scale.setScalar(outlineScale);
    group.add(hull);
  }
  return { group, mesh, mat };
}

export function projectToScreen(vec3, camera, width, height) {
  const p = vec3.clone().project(camera);
  return {
    x: (p.x * 0.5 + 0.5) * width,
    y: (-p.y * 0.5 + 0.5) * height,
  };
}

export function drawCallout(hctx, pos, title, sub, color, opts = {}) {
  const W = Number(opts.width || hctx.canvas?.width || 1280);
  const H = Number(opts.height || hctx.canvas?.height || 720);
  const tokens = opts.tokens || {};
  const pal = tokens.palette || {};
  const fontCjk = tokens.typography?.font_cjk || 'PingFang SC';
  const fontStack = `"${fontCjk}", "Hiragino Sans GB", sans-serif`;
  const darkTheme = isDarkHex(pal.bg0 || '#F1EFE4') && !opts.lightCards;
  const stageH = (opts.chromeMode === 'external' && H >= 680)
    ? Number(tokens.layout?.stage_height || 556)
    : H;
  const dx = typeof opts.dx === 'number' ? opts.dx : 14;
  const dy = typeof opts.dy === 'number' ? opts.dy : -34;
  const cardW = Number(opts.cardWidth || 184);
  const cardH = sub ? 52 : 36;

  hctx.save();
  hctx.fillStyle = color;
  hctx.beginPath();
  hctx.arc(pos.x, pos.y, 5, 0, Math.PI * 2);
  hctx.fill();

  const lx = Math.max(28, Math.min(W - cardW - 24, pos.x + dx));
  const ly = Math.max(opts.chromeMode === 'legacy_inset' ? 124 : 132, Math.min(stageH - 34, pos.y + dy));
  hctx.strokeStyle = color;
  hctx.lineWidth = 2.2;
  hctx.beginPath();
  hctx.moveTo(pos.x, pos.y);
  hctx.lineTo(lx, ly);
  hctx.lineTo(lx + cardW - 16, ly);
  hctx.stroke();

  hctx.fillStyle = darkTheme ? 'rgba(15,23,42,0.90)' : 'rgba(255,253,247,0.95)';
  hctx.beginPath();
  hctx.roundRect(lx, ly - 28, cardW, cardH, 8);
  hctx.fill();
  hctx.strokeStyle = color;
  hctx.lineWidth = 1.6;
  hctx.stroke();

  hctx.fillStyle = darkTheme ? '#F8FAFC' : (pal.ink || '#1E293B');
  hctx.font = `800 16px ${fontStack}`;
  hctx.fillText(String(title || ''), lx + 10, ly - (sub ? 7 : 3), cardW - 20);
  if (sub) {
    hctx.fillStyle = darkTheme ? 'rgba(203,213,225,0.92)' : (pal.muted || '#475569');
    hctx.font = `700 13px ${fontStack}`;
    hctx.fillText(String(sub), lx + 10, ly + 15, cardW - 20);
  }
  hctx.restore();
}

export function drawHeader(hctx, kicker, title, badge, tokens = {}, opts = {}) {
  const W = Number(opts.width || hctx.canvas?.width || 1280);
  const H = Number(opts.height || hctx.canvas?.height || 720);
  const chromeMode = String(opts.chromeMode || 'external');
  const transparent = Boolean(opts.transparent);
  const pal = tokens.palette || {};
  const fontCjk = tokens.typography?.font_cjk || 'PingFang SC';
  const fontStack = `"${fontCjk}", "Hiragino Sans GB", sans-serif`;
  const darkTheme = isDarkHex(pal.bg0 || '#F1EFE4');
  const padX = Number(tokens.layout?.padding_x || 42);

  hctx.save();
  if (chromeMode === 'legacy_inset' && !transparent) {
    const bevel = pal.bevel || '#B28559';
    hctx.fillStyle = bevel;
    hctx.fillRect(0, H - 12, W, 12);
    hctx.fillRect(0, 0, 12, H);
    hctx.fillRect(W - 12, 0, 12, H);
    hctx.fillRect(0, 0, W, 10);
    hctx.strokeStyle = pal.bevel_stroke || '#7A5B3E';
    hctx.lineWidth = 2;
    hctx.strokeRect(12, 10, W - 24, H - 22);
  } else if (darkTheme && !transparent) {
    const topScrim = hctx.createLinearGradient(0, 0, 0, 114);
    topScrim.addColorStop(0, 'rgba(6,12,24,0.72)');
    topScrim.addColorStop(1, 'rgba(6,12,24,0)');
    hctx.fillStyle = topScrim;
    hctx.fillRect(0, 0, W, 114);
  }

  const layout = tokens.layout || {};
  const isLegacyInset = chromeMode === 'legacy_inset';
  const kickerY = Number(layout.header_kicker_y ?? (isLegacyInset ? 44 : 54));
  const titleY = Number(layout.header_title_y ?? (isLegacyInset ? 82 : 98));
  const badgeY = isLegacyInset ? 28 : 38;

  if (kicker) {
    hctx.fillStyle = pal.accent || (darkTheme ? '#60A5FA' : '#C2593F');
    hctx.font = `800 15px ${fontStack}`;
    hctx.fillText(String(kicker), padX, kickerY);
  }
  if (title) {
    hctx.fillStyle = pal.ink || (darkTheme ? '#F8FAFC' : '#22302B');
    hctx.font = `900 ${isLegacyInset ? 28 : 31}px ${fontStack}`;
    hctx.fillText(String(title), padX, titleY, W - padX * 2 - (badge ? 290 : 0));
  }
  const badgeText = typeof badge === 'string' ? badge : (badge?.text || '');
  const badgeCol = (typeof badge === 'object' && badge?.color) || opts.badgeColor || pal.accent2 || '#0284C7';
  if (badgeText) {
    hctx.save();
    hctx.fillStyle = darkTheme ? 'rgba(15,23,42,0.86)' : 'rgba(255,253,247,0.95)';
    hctx.strokeStyle = badgeCol;
    hctx.lineWidth = 2.4;
    hctx.beginPath();
    hctx.roundRect(W - 312, badgeY, 268, 50, 10);
    hctx.fill();
    hctx.stroke();
    hctx.fillStyle = badgeCol;
    hctx.font = `800 17px ${fontStack}`;
    hctx.textAlign = 'center';
    hctx.textBaseline = 'middle';
    hctx.fillText(String(badgeText), W - 178, badgeY + 25, 248);
    hctx.restore();
  }
  hctx.restore();
}

export function createToonStudio({
  width = 1280,
  height = 720,
  tokens = {},
  transparent = false,
  fov = 36,
  chromeMode = 'external',
} = {}) {
  const glCanvas = document.getElementById('gl');
  const hudCanvas = document.getElementById('hud');
  const hctx = hudCanvas.getContext('2d');
  const compCanvas = document.createElement('canvas');
  compCanvas.width = width;
  compCanvas.height = height;
  const cctx = compCanvas.getContext('2d', { willReadFrequently: true });

  const renderer = new THREE.WebGLRenderer({
    canvas: glCanvas,
    alpha: Boolean(transparent),
    antialias: true,
    preserveDrawingBuffer: true,
  });
  renderer.setSize(width, height, false);
  renderer.setPixelRatio(1);
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  const bgHex = tokens?.palette?.bg0 || '#F1EFE4';
  if (transparent) {
    renderer.setClearColor(0x000000, 0);
    scene.background = null;
    scene.fog = null;
  } else {
    const col = new THREE.Color(bgHex);
    scene.background = col;
    scene.fog = new THREE.FogExp2(col.getHex(), 0.020);
  }

  const camera = new THREE.PerspectiveCamera(fov, width / height, 0.1, 100);
  camera.position.set(0, 1.2, 7.5);
  camera.lookAt(0, 0, 0);
  const gradMap = getSharedToonGradientMap();

  const keyLight = new THREE.DirectionalLight(0xf8fafc, 2.25);
  keyLight.position.set(6, 9, 8);
  scene.add(keyLight);

  const rimLight = new THREE.DirectionalLight(0x38bdf8, 1.35);
  rimLight.position.set(-8, 3, -6);
  scene.add(rimLight);

  const hemiLight = new THREE.HemisphereLight(0xcbd5e1, 0x1e293b, 0.82);
  scene.add(hemiLight);

  return {
    THREE,
    width,
    height,
    tokens,
    transparent: Boolean(transparent),
    chromeMode,
    glCanvas,
    hudCanvas,
    hctx,
    compCanvas,
    cctx,
    renderer,
    scene,
    camera,
    gradMap,
    makeToon,
    clearHud() {
      hctx.clearRect(0, 0, width, height);
    },
    projectToScreen(vec3) {
      return projectToScreen(vec3, camera, width, height);
    },
    drawCallout(pos, title, sub, color, opts = {}) {
      drawCallout(hctx, pos, title, sub, color, { width, height, tokens, chromeMode, ...opts });
    },
    drawHeader(kicker, title, badge = '', opts = {}) {
      drawHeader(hctx, kicker, title, badge, tokens, { width, height, chromeMode, transparent, ...opts });
    },
    render() {
      renderer.render(scene, camera);
    },
    compositeRgba() {
      cctx.clearRect(0, 0, width, height);
      cctx.drawImage(glCanvas, 0, 0);
      cctx.drawImage(hudCanvas, 0, 0);
      return cctx.getImageData(0, 0, width, height);
    },
  };
}
