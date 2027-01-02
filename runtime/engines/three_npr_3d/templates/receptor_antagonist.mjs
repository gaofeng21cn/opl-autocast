// Built-in `three_npr_3d` template: `receptor_antagonist` (A2A receptor competitive blockade).
import { THREE, makeToon, clamp01, easeOutCubic } from '/sdk.mjs';

export function createScene(studio, params = {}) {
  const { scene, camera, gradMap, transparent } = studio;
  if (!transparent) {
    const grid = new THREE.GridHelper(32, 32, 0x94a3b8, 0xcbd5e1);
    grid.position.y = -3.1; grid.material.opacity = 0.30; grid.material.transparent = true; scene.add(grid);
  }
  const memGeo = new THREE.BoxGeometry(10.8, 0.72, 4.6, 12, 2, 4), pa = memGeo.attributes.position;
  for (let i = 0; i < pa.count; i++) pa.setY(i, pa.getY(i) + Math.sin(pa.getX(i) * 0.35) * 0.22);
  memGeo.computeVertexNormals();
  const membrane = makeToon(memGeo, 0x334155, { outlineScale: 1.03, opacity: 0.96 });
  membrane.group.position.set(0, -1.35, 0); scene.add(membrane.group);

  const cupGeo = new THREE.CylinderGeometry(0.92, 0.68, 1.15, 24, 1, false), ringGeo = new THREE.TorusGeometry(0.96, 0.09, 12, 32);
  const adenoGeo = new THREE.SphereGeometry(0.46, 28, 22), caffGeo = new THREE.OctahedronGeometry(0.52, 0), miniGeo = new THREE.OctahedronGeometry(0.14, 0);
  const receptors = [-2.9, 0.0, 2.9].map((x) => {
    const rg = new THREE.Group(), my = -0.92 + Math.sin(x * 0.35) * 0.22; rg.position.set(x, my, 0);
    const cup = makeToon(cupGeo, 0x6366f1, { outlineScale: 1.06, opacity: 0.94, emissive: 0x4338ca, emissiveIntensity: 0.35 }); cup.group.position.y = 0.25;
    const ringMat = new THREE.MeshBasicMaterial({ color: 0xfbbf24 }), ring = new THREE.Mesh(ringGeo, ringMat); ring.rotation.x = Math.PI / 2; ring.position.y = 0.85;
    rg.add(cup.group, ring); scene.add(rg);
    const adeno = makeToon(adenoGeo, 0xfbbf24, { outlineScale: 1.07, emissive: 0xf59e0b, emissiveIntensity: 0.65 });
    const caff = makeToon(caffGeo, 0x38bdf8, { outlineScale: 1.08, emissive: 0x0284c7, emissiveIntensity: 0.72 });
    scene.add(adeno.group, caff.group);
    return { cup, ring, ringMat, x, topY: my + 0.88, adeno, caff };
  });
  const minis = Array.from({ length: 36 }, (_, i) => {
    const m = new THREE.Mesh(miniGeo, new THREE.MeshToonMaterial({ color: i % 3 === 0 ? 0xfcd34d : 0x60a5fa, gradientMap: gradMap, emissive: i % 3 === 0 ? 0xf59e0b : 0x0284c7, emissiveIntensity: 0.45 }));
    scene.add(m);
    return { m, sx: Math.sin(i * 19.3) * 5.6, sy: 0.9 + (i % 7) * 0.52, sz: Math.cos(i * 13.7) * 2.8, ph: i * 0.7 };
  });

  return {
    update(t, duration) {
      const p = clamp01(t / Math.max(0.2, duration)), dockP = clamp01((p - 0.16) / 0.36), easeDock = easeOutCubic(dockP);
      const ang = -0.26 + p * 0.56, rad = 11.2 - p * 1.1;
      camera.position.set(Math.sin(ang) * rad * 0.55, 2.35 + Math.sin(t * 0.5) * 0.3, Math.cos(ang) * rad); camera.lookAt(0, -0.2, 0);
      receptors.forEach((rec, i) => {
        const ed = easeOutCubic(clamp01((p - 0.18 - i * 0.10) / 0.24)), bounce = clamp01((p - 0.22 - i * 0.10) / 0.34);
        rec.caff.group.position.set(rec.x + (1 - ed) * (2.6 + i * 0.4), rec.topY + 0.18 + (1 - ed) * 3.1, (1 - ed) * 1.4);
        rec.caff.group.rotation.set(t * 0.7, t * 1.4 + i, 0);
        rec.adeno.group.position.set(rec.x - bounce * (1.25 + (i % 2) * 0.35), rec.topY + 0.3 + (1 - Math.min(1, p * 2.6)) * 1.8 + Math.sin(bounce * Math.PI) * 1.35 + bounce * 0.95, Math.sin(bounce * Math.PI) * 0.95);
        rec.ringMat.color.setHex(ed > 0.45 ? 0x38bdf8 : 0xfbbf24); rec.cup.mat.emissive.setHex(ed > 0.45 ? 0x0284c7 : 0x4338ca);
        rec.ring.scale.setScalar(1 + Math.sin(t * 5 + i) * 0.06);
      });
      for (const it of minis) { it.m.position.set(it.sx + Math.sin(t * 0.8 + it.ph) * 0.4, it.sy + Math.cos(t * 1.2 + it.ph) * 0.28, it.sz); it.m.rotation.y = t + it.ph; }
      studio.render(); studio.clearHud();
      studio.drawHeader(params.kicker || '机理放大镜 · 神经突触剖面', params.title || '咖啡因抢占困意受体，把“腺苷”挡在门外', { text: dockP > 0.45 ? (params.badge_text || '困意信号被强行拦截') : '等待腺苷结合...', color: dockP > 0.45 ? '#0284C7' : '#B45309' });
      studio.drawCallout(studio.projectToScreen(new THREE.Vector3(-2.9, 1.0, 0)), params.ligand_a_label || '腺苷（困意分子）', '被弹开无法入座', '#D97706', { dy: 42, dx: -155 });
      studio.drawCallout(studio.projectToScreen(new THREE.Vector3(0.0, 0.25 + (1 - easeDock) * 1.4, 0)), params.ligand_b_label || '咖啡因晶块', '提前卡死受体口袋', '#0284C7', { dy: -58, dx: 26 });
      studio.drawCallout(studio.projectToScreen(new THREE.Vector3(2.9, -0.9, 0)), params.receptor_label || 'A2A 困意受体', '神经突触膜表面', '#4F46E5', { dy: 38, dx: -148 });
    },
  };
}
