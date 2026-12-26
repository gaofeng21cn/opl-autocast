// Original OPL radiometric thermal/cutaway 3D scene (three_npr_3d v3.0).
// Non-graphic iron-palette thermal visualization compliant with medical content guidelines.

function ironColorHex(norm) {
  const t = Math.max(0, Math.min(1, norm));
  if (t < 0.25) return 0x312e81; // indigo
  if (t < 0.50) return 0x7e22ce; // purple
  if (t < 0.72) return 0xea580c; // orange
  if (t < 0.88) return 0xfacc15; // amber-yellow
  return 0xfef9c3;               // near-white peak
}

export function createScene(studio, params = {}) {
  const { THREE, scene, camera, hctx, width, height, tokens, chromeMode, transparent } = studio;
  const pal = tokens?.palette || {};
  const stageH = chromeMode === 'external' ? Number(tokens?.layout?.stage_height || 556) : height;
  const fontCjk = tokens?.typography?.font_cjk || 'PingFang SC';
  const fontStack = `"${fontCjk}", "Hiragino Sans GB", sans-serif`;

  // Cool cutaway torso/shell envelope (clean geometric cutaway, zero graphic gore)
  const shellGeo = new THREE.CapsuleGeometry(1.18, 1.5, 16, 28);
  const shell = studio.makeToon(shellGeo, 0x1e1b4b, {
    outlineScale: 1.05,
    outlineColor: 0x6366f1,
    opacity: 0.34,
    emissive: 0x1e1b4b,
    emissiveIntensity: 0.45,
  });
  shell.group.rotation.z = Math.PI * 0.06;
  scene.add(shell.group);

  // Nested thermal gradient zones (outer cool -> mid warm -> inner peak hotspot)
  const midZone = studio.makeToon(new THREE.SphereGeometry(0.95, 24, 20), 0x9333ea, {
    outlineScale: 1.04,
    outlineColor: 0xc084fc,
    opacity: 0.46,
    emissive: 0x7e22ce,
    emissiveIntensity: 0.35,
  });
  midZone.group.position.set(0.18, 0.25, 0.12);
  scene.add(midZone.group);

  const hotCore = studio.makeToon(new THREE.SphereGeometry(0.54, 24, 20), 0xf97316, {
    outlineScale: 1.07,
    outlineColor: 0xfacc15,
    emissive: 0xea580c,
    emissiveIntensity: 0.55,
  });
  hotCore.group.position.set(0.22, 0.30, 0.18);
  scene.add(hotCore.group);

  // Secondary distal cooler zone
  const coolNode = studio.makeToon(new THREE.SphereGeometry(0.42, 20, 16), 0x3b82f6, {
    outlineScale: 1.06,
    outlineColor: 0x60a5fa,
    emissive: 0x1d4ed8,
    emissiveIntensity: 0.30,
  });
  coolNode.group.position.set(-0.52, -0.58, 0.28);
  scene.add(coolNode.group);

  // Subtle horizontal reference grid under model
  const grid = new THREE.GridHelper(9, 12, 0x4c1d95, transparent ? 0x312e81 : 0x1e1b4b);
  grid.position.y = -1.95;
  scene.add(grid);

  const kicker = String(params.kicker || 'THERMAL CUTAWAY  ·  相对热场透视示意');
  const title = String(params.title || '代谢活跃区与散热梯度分布');
  const badge = String(params.badge || '相对温差 · 示意');

  return {
    update(t, duration) {
      const safeDur = Math.max(0.5, Number(duration) || 4);
      const p = Math.max(0, Math.min(1, t / safeDur));

      const camAng = 0.28 - p * 0.72;
      camera.position.set(Math.sin(camAng) * 8.4, 0.85 + Math.cos(t * 1.1) * 0.18, Math.cos(camAng) * 8.4);
      camera.lookAt(0, 0.05, 0);

      // Reveal thermal intensity smoothly from baseline -> peak -> equilibrium
      const heatPhase = Math.sin(p * Math.PI);
      const pulse = 0.5 + 0.5 * Math.sin(t * 3.8);
      const normTemp = 0.48 + 0.44 * heatPhase + 0.08 * pulse;
      hotCore.mat.color.setHex(ironColorHex(normTemp));
      hotCore.mat.emissive.setHex(ironColorHex(Math.min(1, normTemp + 0.1)));
      hotCore.group.scale.setScalar(0.92 + 0.22 * heatPhase + 0.04 * pulse);
      midZone.group.scale.setScalar(0.95 + 0.14 * heatPhase);
      shell.group.rotation.y = t * 0.25;

      studio.clearHud();
      studio.render();

      // Right-hand radiometric iron palette scale bar (strictly above apron)
      const barX = width - 84;
      const barY = 136;
      const barW = 24;
      const barH = Math.min(stageH - 210, 310);
      hctx.save();
      const grad = hctx.createLinearGradient(0, barY, 0, barY + barH);
      grad.addColorStop(0.0, '#FEF9C3');
      grad.addColorStop(0.22, '#FACC15');
      grad.addColorStop(0.45, '#EA580C');
      grad.addColorStop(0.72, '#7E22CE');
      grad.addColorStop(1.0, '#1E1B4B');
      hctx.fillStyle = grad;
      hctx.beginPath();
      hctx.roundRect(barX, barY, barW, barH, 6);
      hctx.fill();
      hctx.strokeStyle = '#E2E8F0';
      hctx.lineWidth = 1.6;
      hctx.stroke();

      hctx.font = `800 12px ${fontStack}`;
      hctx.textAlign = 'center';
      hctx.textBaseline = 'middle';
      for (const [pillText, pillCy] of [['高热', barY - 14], ['基准', barY + barH + 16]]) {
        const pillW = 46;
        const pillH = 20;
        const pillX = barX + barW * 0.5 - pillW * 0.5;
        hctx.fillStyle = 'rgba(15, 23, 42, 0.84)';
        hctx.beginPath();
        hctx.roundRect(pillX, pillCy - pillH * 0.5, pillW, pillH, 6);
        hctx.fill();
        hctx.fillStyle = '#FEF3C7';
        hctx.fillText(pillText, barX + barW * 0.5, pillCy + 0.5);
      }
      hctx.textBaseline = 'alphabetic';

      // Moving peak marker tick on scale
      const tickY = barY + (1 - Math.max(0.05, Math.min(0.95, normTemp))) * barH;
      hctx.strokeStyle = '#FFFFFF';
      hctx.lineWidth = 3;
      hctx.beginPath();
      hctx.moveTo(barX - 8, tickY);
      hctx.lineTo(barX + barW + 8, tickY);
      hctx.stroke();
      hctx.restore();

      // Dynamic ROI hotspot tracking reticle
      const pHot = studio.projectToScreen(hotCore.group.position);
      const pCool = studio.projectToScreen(coolNode.group.position);
      const box = 74;
      hctx.save();
      hctx.strokeStyle = '#FACC15';
      hctx.lineWidth = 2.2;
      hctx.strokeRect(pHot.x - box * 0.5, pHot.y - box * 0.5, box, box);
      hctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
      hctx.fillRect(pHot.x - box * 0.5, pHot.y - box * 0.5 - 22, 92, 20);
      hctx.fillStyle = '#FACC15';
      hctx.font = `800 12px ${fontStack}`;
      const deltaC = (0.4 + 2.8 * heatPhase).toFixed(1);
      hctx.fillText(`ΔT +${deltaC}°C`, pHot.x - box * 0.5 + 6, pHot.y - box * 0.5 - 7);
      hctx.restore();

      studio.drawCallout(pHot, String(params.labelHot || '高代谢热点区'), `相对温差 +${deltaC}°C`, pal.accent || '#F97316', {
        dx: -245, dy: -52, cardWidth: 190,
      });
      studio.drawCallout(pCool, String(params.labelCool || '外周低热基准'), '对照参考区域', '#60A5FA', {
        dx: 28, dy: 20, cardWidth: 182,
      });

      studio.drawHeader(kicker, title, badge, { badgeColor: pal.accent || '#F97316' });
    },
  };
}
