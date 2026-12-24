// Built-in `three_npr_3d` template: `optic_pathway` (eye -> retina ipRGC -> optic nerve -> SCN -> pineal).
import { THREE, makeToon, clamp01 } from '/sdk.mjs';

export function createScene(studio, params = {}) {
  const { scene, camera, transparent } = studio;
  if (!transparent) {
    const grid = new THREE.GridHelper(32, 32, 0x94a3b8, 0xcbd5e1);
    grid.position.y = -3.1;
    grid.material.opacity = 0.35;
    grid.material.transparent = true;
    scene.add(grid);
  }

  const eye = makeToon(
    new THREE.SphereGeometry(1.38, 32, 24, 0, Math.PI * 1.45, 0, Math.PI),
    0xe2e8f0,
    { outlineScale: 1.04, opacity: 0.68 }
  );
  eye.group.position.set(-1.9, 0.25, 0);
  eye.group.rotation.y = -Math.PI * 0.25;
  scene.add(eye.group);

  const scn = makeToon(new THREE.SphereGeometry(0.58, 24, 18), 0xf87171, {
    outlineScale: 1.09,
    emissive: 0xdc2626,
    emissiveIntensity: 0.55,
  });
  scn.group.position.set(2.2, -0.20, 0);
  scene.add(scn.group);

  const pineal = makeToon(new THREE.SphereGeometry(0.58, 36, 28), 0xfbbf24, {
    outlineScale: 1.09,
    emissive: 0xf59e0b,
    emissiveIntensity: 0.85,
  });
  pineal.group.position.set(3.9, 0.68, -0.1);
  scene.add(pineal.group);

  const curve = new THREE.CatmullRomCurve3([
    new THREE.Vector3(-5.5, 0.15, 0),
    new THREE.Vector3(-1.9, 0.23, 0),
    new THREE.Vector3(2.2, -0.20, 0),
    new THREE.Vector3(3.9, 0.68, -0.1),
  ]);
  const tract = makeToon(new THREE.TubeGeometry(curve, 48, 0.2, 12, false), 0x38bdf8, {
    outlineScale: 1.12,
    opacity: 0.76,
    emissive: 0x0284c7,
    emissiveIntensity: 0.45,
  });
  scene.add(tract.group);

  const photon = makeToon(new THREE.SphereGeometry(0.24, 18, 14), 0x38bdf8, {
    outlineScale: 1.08,
    emissive: 0x0ea5e9,
    emissiveIntensity: 0.9,
  });
  scene.add(photon.group);

  return {
    update(t, duration) {
      const p = clamp01(t / Math.max(0.1, duration));
      camera.position.set(Math.sin(-0.4 + p * 0.8) * 9.2, 2.4, Math.cos(-0.4 + p * 0.8) * 12.0);
      camera.lookAt(0.2, -0.15, 0);

      const pulsePos = curve.getPointAt((t * 0.45) % 1);
      photon.group.position.copy(pulsePos);

      studio.render();
      studio.clearHud();
      studio.drawHeader(
        params.kicker || 'THREE.JS NPR 3D · 视神经节律通路',
        params.title || '460nm 光子如何直抵生物钟司令部',
        params.badge_text || ''
      );
      studio.drawCallout(
        studio.projectToScreen(new THREE.Vector3(-1.9, 1.48, 0)),
        params.eye_label || 'ipRGC 感光',
        '视网膜神经节细胞',
        '#0284C7',
        { dy: -38, dx: 14 }
      );
      studio.drawCallout(
        studio.projectToScreen(new THREE.Vector3(2.2, -0.80, 0)),
        params.scn_label || 'SCN 核心',
        '昼夜节律总控核团',
        '#DC2626',
        { dy: 46, dx: 20 }
      );
      studio.drawCallout(
        studio.projectToScreen(new THREE.Vector3(3.9, 1.32, 0)),
        params.pineal_label || '松果体',
        '褪黑素分泌调节',
        '#D97706',
        { dy: -38, dx: -120 }
      );
    },
  };
}
