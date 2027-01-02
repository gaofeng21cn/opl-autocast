// Thin browser-side NPR 3D Toon SDK (`/sdk.mjs`) for `three_npr_3d` v3.0.0.
import * as THREE from '/three.module.js';
export { THREE };

export const clamp01 = (v) => Math.max(0, Math.min(1, Number(v) || 0));
export const lerp = (a, b, t) => a + (b - a) * t;
export const easeOutCubic = (x) => 1 - Math.pow(1 - clamp01(x), 3);
export const easeInOutCubic = (x) => { const t = clamp01(x); return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; };

let _sharedGradMap = null;
function getGradMap() {
  if (_sharedGradMap) return _sharedGradMap;
  const tex = new THREE.DataTexture(new Uint8Array([70, 70, 70, 255, 138, 138, 138, 255, 210, 210, 210, 255, 255, 255, 255, 255]), 4, 1, THREE.RGBAFormat);
  tex.minFilter = tex.magFilter = THREE.NearestFilter; tex.needsUpdate = true;
  return (_sharedGradMap = tex);
}

const isDarkHex = (hex) => {
  const s = String(hex || '').trim().replace(/^#/, '');
  return s.length === 6 && (0.299 * (parseInt(s.slice(0, 2), 16) || 0) + 0.587 * (parseInt(s.slice(2, 4), 16) || 0) + 0.114 * (parseInt(s.slice(4, 6), 16) || 0)) < 110;
};

export function makeToon(geometry, color, opts = {}, legacyOpacity, legacyEmissive, legacyEmInt) {
  const o = typeof opts === 'number'
    ? { outlineScale: opts, opacity: legacyOpacity, emissive: legacyEmissive, emissiveIntensity: legacyEmInt }
    : (opts || {});
  const outlineScale = o.outlineScale ?? 1.06, opacity = o.opacity ?? 1.0;
  const group = new THREE.Group();
  const mat = new THREE.MeshToonMaterial({ color, gradientMap: getGradMap(), transparent: opacity < 1, opacity, emissive: o.emissive ?? 0x000000, emissiveIntensity: o.emissiveIntensity ?? 0 });
  const mesh = new THREE.Mesh(geometry, mat);
  group.add(mesh);
  if (outlineScale > 1.0) {
    const hull = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color: o.outlineColor ?? 0x050914, side: THREE.BackSide, transparent: opacity < 1, opacity: opacity * 0.85 }));
    hull.scale.setScalar(outlineScale); group.add(hull);
  }
  return { group, mesh, mat };
}

export function projectToScreen(vec3, camera, width, height) {
  const p = vec3.clone().project(camera);
  return { x: (p.x * 0.5 + 0.5) * width, y: (-p.y * 0.5 + 0.5) * height };
}

export function drawCallout(hctx, pos, title, sub, color, opts = {}) {
  const W = Number(opts.width || hctx.canvas?.width || 1280), H = Number(opts.height || hctx.canvas?.height || 720);
  const tokens = opts.tokens || {}, pal = tokens.palette || {}, fontStack = `"${tokens.typography?.font_cjk || 'PingFang SC'}", "Hiragino Sans GB", sans-serif`;
  const dark = isDarkHex(pal.bg0 || '#F1EFE4') && !opts.lightCards;
  const stageH = (opts.chromeMode === 'external' && H >= 680) ? Number(tokens.layout?.stage_height || 556) : H;
  const cardW = Number(opts.cardWidth || 184), cardH = sub ? 52 : 36;
  const lx = Math.max(28, Math.min(W - cardW - 24, pos.x + (opts.dx ?? 14)));
  const ly = Math.max(opts.chromeMode === 'legacy_inset' ? 124 : 132, Math.min(stageH - 34, pos.y + (opts.dy ?? -34)));
  hctx.save();
  hctx.fillStyle = color; hctx.beginPath(); hctx.arc(pos.x, pos.y, 5, 0, Math.PI * 2); hctx.fill();
  hctx.strokeStyle = color; hctx.lineWidth = 2.2; hctx.beginPath(); hctx.moveTo(pos.x, pos.y); hctx.lineTo(lx, ly); hctx.lineTo(lx + cardW - 16, ly); hctx.stroke();
  hctx.fillStyle = dark ? 'rgba(15,23,42,0.90)' : 'rgba(255,253,247,0.95)'; hctx.beginPath(); hctx.roundRect(lx, ly - 28, cardW, cardH, 8); hctx.fill();
  hctx.strokeStyle = color; hctx.lineWidth = 1.6; hctx.stroke();
  hctx.fillStyle = dark ? '#F8FAFC' : (pal.ink || '#1E293B'); hctx.font = `800 16px ${fontStack}`; hctx.fillText(String(title || ''), lx + 10, ly - (sub ? 7 : 3), cardW - 20);
  if (sub) { hctx.fillStyle = dark ? 'rgba(203,213,225,0.92)' : (pal.muted || '#475569'); hctx.font = `700 13px ${fontStack}`; hctx.fillText(String(sub), lx + 10, ly + 15, cardW - 20); }
  hctx.restore();
}

export function drawHeader(hctx, kicker, title, badge, tokens = {}, opts = {}) {
  const W = Number(opts.width || hctx.canvas?.width || 1280), H = Number(opts.height || hctx.canvas?.height || 720);
  const chromeMode = String(opts.chromeMode || 'external'), transparent = Boolean(opts.transparent), pal = tokens.palette || {}, layout = tokens.layout || {};
  const fontStack = `"${tokens.typography?.font_cjk || 'PingFang SC'}", "Hiragino Sans GB", sans-serif`, dark = isDarkHex(pal.bg0 || '#F1EFE4'), padX = Number(layout.padding_x || 42);
  const isLegacyInset = chromeMode === 'legacy_inset';
  hctx.save();
  if (isLegacyInset && !transparent) {
    hctx.fillStyle = pal.bevel || '#B28559'; hctx.fillRect(0, H - 12, W, 12); hctx.fillRect(0, 0, 12, H); hctx.fillRect(W - 12, 0, 12, H); hctx.fillRect(0, 0, W, 10);
    hctx.strokeStyle = pal.bevel_stroke || '#7A5B3E'; hctx.lineWidth = 2; hctx.strokeRect(12, 10, W - 24, H - 22);
  } else if (dark && !transparent) {
    const g = hctx.createLinearGradient(0, 0, 0, 114); g.addColorStop(0, 'rgba(6,12,24,0.72)'); g.addColorStop(1, 'rgba(6,12,24,0)'); hctx.fillStyle = g; hctx.fillRect(0, 0, W, 114);
  }
  const badgeText = typeof badge === 'string' ? badge : (badge?.text || ''), badgeCol = (typeof badge === 'object' && badge?.color) || opts.badgeColor || pal.accent2 || '#0284C7';
  if (kicker) { hctx.fillStyle = pal.accent || (dark ? '#60A5FA' : '#C2593F'); hctx.font = `800 15px ${fontStack}`; hctx.fillText(String(kicker), padX, Number(layout.header_kicker_y ?? (isLegacyInset ? 44 : 54))); }
  if (title) { hctx.fillStyle = pal.ink || (dark ? '#F8FAFC' : '#22302B'); hctx.font = `900 ${isLegacyInset ? 28 : 31}px ${fontStack}`; hctx.fillText(String(title), padX, Number(layout.header_title_y ?? (isLegacyInset ? 82 : 98)), W - padX * 2 - (badgeText ? 290 : 0)); }
  if (badgeText) {
    const by = isLegacyInset ? 28 : 38;
    hctx.fillStyle = dark ? 'rgba(15,23,42,0.86)' : 'rgba(255,253,247,0.95)'; hctx.strokeStyle = badgeCol; hctx.lineWidth = 2.4;
    hctx.beginPath(); hctx.roundRect(W - 312, by, 268, 50, 10); hctx.fill(); hctx.stroke();
    hctx.fillStyle = badgeCol; hctx.font = `800 17px ${fontStack}`; hctx.textAlign = 'center'; hctx.textBaseline = 'middle'; hctx.fillText(String(badgeText), W - 178, by + 25, 248);
  }
  hctx.restore();
}

export function createToonStudio({ width = 1280, height = 720, tokens = {}, transparent = false, fov = 36, chromeMode = 'external' } = {}) {
  const glCanvas = document.getElementById('gl'), hudCanvas = document.getElementById('hud'), hctx = hudCanvas.getContext('2d');
  const compCanvas = document.createElement('canvas'); compCanvas.width = width; compCanvas.height = height;
  const cctx = compCanvas.getContext('2d', { willReadFrequently: true });
  const renderer = new THREE.WebGLRenderer({ canvas: glCanvas, alpha: Boolean(transparent), antialias: true, preserveDrawingBuffer: true });
  renderer.setSize(width, height, false); renderer.setPixelRatio(1); renderer.outputColorSpace = THREE.SRGBColorSpace;
  const scene = new THREE.Scene(), bgHex = tokens?.palette?.bg0 || '#F1EFE4';
  if (transparent) { renderer.setClearColor(0x000000, 0); scene.background = null; scene.fog = null; }
  else { const c = new THREE.Color(bgHex); scene.background = c; scene.fog = new THREE.FogExp2(c.getHex(), 0.02); }
  const camera = new THREE.PerspectiveCamera(fov, width / height, 0.1, 100); camera.position.set(0, 1.2, 7.5); camera.lookAt(0, 0, 0);
  const key = new THREE.DirectionalLight(0xf8fafc, 2.25); key.position.set(6, 9, 8);
  const rim = new THREE.DirectionalLight(0x38bdf8, 1.35); rim.position.set(-8, 3, -6);
  scene.add(key, rim, new THREE.HemisphereLight(0xcbd5e1, 0x1e293b, 0.82));
  return {
    THREE, width, height, tokens, transparent: Boolean(transparent), chromeMode, glCanvas, hudCanvas, hctx, compCanvas, cctx, renderer, scene, camera, gradMap: getGradMap(), makeToon,
    clearHud: () => hctx.clearRect(0, 0, width, height),
    projectToScreen: (v) => projectToScreen(v, camera, width, height),
    drawCallout: (pos, title, sub, color, opts = {}) => drawCallout(hctx, pos, title, sub, color, { width, height, tokens, chromeMode, ...opts }),
    drawHeader: (kicker, title, badge = '', opts = {}) => drawHeader(hctx, kicker, title, badge, tokens, { width, height, chromeMode, transparent, ...opts }),
    render: () => renderer.render(scene, camera),
    compositeRgba: () => { cctx.clearRect(0, 0, width, height); cctx.drawImage(glCanvas, 0, 0); cctx.drawImage(hudCanvas, 0, 0); return cctx.getImageData(0, 0, width, height); },
  };
}
