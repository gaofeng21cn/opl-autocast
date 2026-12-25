// Original OPL darkfield microscope 3D cutaway scene (three_npr_3d v3.0).
// Pure deterministic function of `t`. Supports `transparent` and `chrome_mode: "external"`.

export function createScene(studio, params = {}) {
  const { THREE, scene, camera, hctx, width, height, tokens, chromeMode, transparent } = studio;
  const pal = tokens?.palette || {};
  const stageH = chromeMode === 'external' ? Number(tokens?.layout?.stage_height || 556) : height;
  const accentA = new THREE.Color(pal.accent || '#22D3EE').getHex();
  const accentB = new THREE.Color(pal.accent2 || '#F59E0B').getHex();

  // Specimen stage base rings (optical darkfield illumination disc)
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0x1e293b,
    transparent: true,
    opacity: transparent ? 0.25 : 0.72,
    wireframe: true,
  });
  const slideRing = new THREE.Mesh(new THREE.RingGeometry(2.3, 3.6, 48), ringMat);
  slideRing.rotation.x = -Math.PI * 0.5;
  slideRing.position.y = -1.25;
  scene.add(slideRing);

  // Outer translucent membrane sphere (cellular model)
  const outerGeo = new THREE.SphereGeometry(1.75, 28, 22);
  const outerMem = studio.makeToon(outerGeo, 0x1e3a5f, {
    outlineScale: 1.045,
    outlineColor: accentA,
    opacity: 0.30,
    emissive: 0x082f49,
    emissiveIntensity: 0.35,
  });
  scene.add(outerMem.group);

  // Inner nucleus core
  const nuc = studio.makeToon(new THREE.IcosahedronGeometry(0.68, 2), accentA, {
    outlineScale: 1.08,
    outlineColor: 0x04121f,
    emissive: accentA,
    emissiveIntensity: 0.22,
  });
  scene.add(nuc.group);

  // Orbiting receptor/ligand clusters (amber + cyan)
  const clusters = [];
  const ligandGeo = new THREE.SphereGeometry(0.18, 16, 12);
  const targetGeo = new THREE.OctahedronGeometry(0.22, 0);
  for (let i = 0; i < 10; i++) {
    const isLigand = i % 2 === 0;
    const obj = studio.makeToon(
      isLigand ? ligandGeo : targetGeo,
      isLigand ? accentB : accentA,
      {
        outlineScale: 1.09,
        emissive: isLigand ? accentB : accentA,
        emissiveIntensity: 0.25,
      },
    );
    const angle = (i / 10) * Math.PI * 2;
    const radius = isLigand ? 2.15 : 1.32;
    const yOff = Math.sin(i * 1.7) * 0.75;
    scene.add(obj.group);
    clusters.push({ obj, angle, radius, yOff, isLigand, speed: isLigand ? 0.55 : -0.42 });
  }

  // Soft golden micro-particles drifting in focal depth
  const pCount = 80;
  const pPositions = new Float32Array(pCount * 3);
  for (let i = 0; i < pCount; i++) {
    const a = i * 2.39996;
    const r = 2.6 + (i % 7) * 0.35;
    pPositions[i * 3] = Math.cos(a) * r;
    pPositions[i * 3 + 1] = ((i % 11) - 5) * 0.38;
    pPositions[i * 3 + 2] = Math.sin(a) * r;
  }
  const pGeo = new THREE.BufferGeometry();
  pGeo.setAttribute('position', new THREE.BufferAttribute(pPositions, 3));
  const pMat = new THREE.PointsMaterial({ color: accentA, size: 0.065, transparent: true, opacity: 0.7 });
  const dust = new THREE.Points(pGeo, pMat);
  scene.add(dust);

  const kicker = String(params.kicker || 'MICROSCOPE DARKFIELD  ·  暗场光学观察');
  const title = String(params.title || '微观受体与信号分子结合机制');
  const badge = String(params.badge || 'MAG 400× · 示意');

  return {
    update(t, duration) {
      const safeDur = Math.max(0.5, Number(duration) || 4);
      const p = Math.max(0, Math.min(1, t / safeDur));

      // Continuous smooth orbit & gentle vertical breathing
      const camAng = -0.35 + p * 0.85;
      camera.position.set(Math.sin(camAng) * 7.0, 1.35 + Math.sin(t * 1.1) * 0.25, Math.cos(camAng) * 7.0);
      camera.lookAt(0, -0.15, 0);

      outerMem.group.rotation.y = t * 0.22;
      outerMem.group.scale.setScalar(1.0 + Math.sin(t * 1.6) * 0.025);
      nuc.group.rotation.y = -t * 0.48;
      nuc.group.rotation.x = t * 0.28;
      dust.rotation.y = t * 0.09;

      for (const c of clusters) {
        const a = c.angle + t * c.speed;
        const dockPull = c.isLigand ? Math.max(0, Math.sin(p * Math.PI)) * 0.42 : 0;
        const r = c.radius - dockPull;
        c.obj.group.position.set(Math.cos(a) * r, c.yOff + Math.sin(t * 1.8 + c.angle) * 0.14, Math.sin(a) * r);
        c.obj.group.rotation.y = a * 2;
      }

      studio.clearHud();
      studio.render();

      // Subtle optical focal sweep ring (HUD)
      const cx = width * 0.5;
      const cy = stageH * 0.52;
      const focusR = 135 + Math.sin(p * Math.PI * 2) * 32;
      hctx.save();
      hctx.strokeStyle = 'rgba(34, 211, 238, 0.26)';
      hctx.lineWidth = 1.6;
      hctx.setLineDash([10, 8]);
      hctx.beginPath();
      hctx.arc(cx, cy, focusR, 0, Math.PI * 2);
      hctx.stroke();
      hctx.setLineDash([]);
      hctx.restore();

      // Anchored callouts projected from live 3D positions
      const pNuc = studio.projectToScreen(new THREE.Vector3(0, 0.25, 0));
      const leadLig = clusters[0].obj.group.position.clone();
      const pLig = studio.projectToScreen(leadLig);

      studio.drawCallout(pNuc, String(params.labelA || '核心靶点区'), '暗场荧光定位', pal.accent || '#22D3EE', {
        dx: -240, dy: -46, cardWidth: 186,
      });
      studio.drawCallout(pLig, String(params.labelB || '活性信号簇'), '动态趋近结合', pal.accent2 || '#F59E0B', {
        dx: 28, dy: 24, cardWidth: 186,
      });

      studio.drawHeader(kicker, title, badge, { badgeColor: pal.accent || '#22D3EE' });
    },
  };
}
