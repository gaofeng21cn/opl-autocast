// Darkfield microscope 3D cutaway scene (three_npr_3d v3.0).
export function createScene(studio, params = {}) {
  const { THREE, scene, camera, hctx, width, height, tokens, chromeMode, transparent } = studio;
  const pal = tokens?.palette || {}, stageH = chromeMode === 'external' ? Number(tokens?.layout?.stage_height || 556) : height;
  const accentA = new THREE.Color(pal.accent || '#22D3EE').getHex(), accentB = new THREE.Color(pal.accent2 || '#F59E0B').getHex();
  const ring = new THREE.Mesh(new THREE.RingGeometry(2.3, 3.6, 48), new THREE.MeshBasicMaterial({ color: 0x1e293b, transparent: true, opacity: transparent ? 0.25 : 0.72, wireframe: true }));
  ring.rotation.x = -Math.PI * 0.5; ring.position.y = -1.25; scene.add(ring);
  const outer = studio.makeToon(new THREE.SphereGeometry(1.75, 28, 22), 0x1e3a5f, { outlineScale: 1.045, outlineColor: accentA, opacity: 0.30, emissive: 0x082f49, emissiveIntensity: 0.35 });
  const nuc = studio.makeToon(new THREE.IcosahedronGeometry(0.68, 2), accentA, { outlineScale: 1.08, outlineColor: 0x04121f, emissive: accentA, emissiveIntensity: 0.22 });
  scene.add(outer.group, nuc.group);

  const lGeo = new THREE.SphereGeometry(0.18, 16, 12), tGeo = new THREE.OctahedronGeometry(0.22, 0);
  const clusters = Array.from({ length: 10 }, (_, i) => {
    const isLig = i % 2 === 0, col = isLig ? accentB : accentA;
    const obj = studio.makeToon(isLig ? lGeo : tGeo, col, { outlineScale: 1.09, emissive: col, emissiveIntensity: 0.25 });
    scene.add(obj.group);
    return { obj, angle: (i / 10) * Math.PI * 2, radius: isLig ? 2.15 : 1.32, yOff: Math.sin(i * 1.7) * 0.75, isLig, speed: isLig ? 0.55 : -0.42 };
  });
  const pos = new Float32Array(240);
  for (let i = 0; i < 80; i++) { const a = i * 2.39996, r = 2.6 + (i % 7) * 0.35; pos[i * 3] = Math.cos(a) * r; pos[i * 3 + 1] = ((i % 11) - 5) * 0.38; pos[i * 3 + 2] = Math.sin(a) * r; }
  const pGeo = new THREE.BufferGeometry(); pGeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const dust = new THREE.Points(pGeo, new THREE.PointsMaterial({ color: accentA, size: 0.065, transparent: true, opacity: 0.7 }));
  scene.add(dust);
  const kicker = String(params.kicker || 'MICROSCOPE DARKFIELD  ·  暗场光学观察'), title = String(params.title || '微观受体与信号分子结合机制'), badge = String(params.badge || 'MAG 400× · 示意');

  return {
    update(t, dur) {
      const p = Math.max(0, Math.min(1, t / Math.max(0.5, Number(dur) || 4))), ang = -0.35 + p * 0.85;
      camera.position.set(Math.sin(ang) * 7, 1.35 + Math.sin(t * 1.1) * 0.25, Math.cos(ang) * 7); camera.lookAt(0, -0.15, 0);
      outer.group.rotation.y = t * 0.22; outer.group.scale.setScalar(1 + Math.sin(t * 1.6) * 0.025);
      nuc.group.rotation.y = -t * 0.48; nuc.group.rotation.x = t * 0.28; dust.rotation.y = t * 0.09;
      for (const c of clusters) {
        const a = c.angle + t * c.speed, r = c.radius - (c.isLig ? Math.max(0, Math.sin(p * Math.PI)) * 0.42 : 0);
        c.obj.group.position.set(Math.cos(a) * r, c.yOff + Math.sin(t * 1.8 + c.angle) * 0.14, Math.sin(a) * r); c.obj.group.rotation.y = a * 2;
      }
      studio.clearHud(); studio.render();
      hctx.save(); hctx.strokeStyle = 'rgba(34,211,238,0.26)'; hctx.lineWidth = 1.6; hctx.setLineDash([10, 8]);
      hctx.beginPath(); hctx.arc(width * 0.5, stageH * 0.52, 135 + Math.sin(p * Math.PI * 2) * 32, 0, Math.PI * 2); hctx.stroke(); hctx.setLineDash([]); hctx.restore();
      studio.drawCallout(studio.projectToScreen(new THREE.Vector3(0, 0.25, 0)), String(params.labelA || '核心靶点区'), '暗场荧光定位', pal.accent || '#22D3EE', { dx: -240, dy: -46, cardWidth: 186 });
      studio.drawCallout(studio.projectToScreen(clusters[0].obj.group.position.clone()), String(params.labelB || '活性信号簇'), '动态趋近结合', pal.accent2 || '#F59E0B', { dx: 28, dy: 24, cardWidth: 186 });
      studio.drawHeader(kicker, title, badge, { badgeColor: pal.accent || '#22D3EE' });
    },
  };
}
