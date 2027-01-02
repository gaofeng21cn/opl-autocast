// Radiometric thermal/cutaway 3D scene (three_npr_3d v3.0; iron palette).
const ironHex = (n) => { const t = Math.max(0, Math.min(1, n)); return t < 0.25 ? 0x312e81 : t < 0.5 ? 0x7e22ce : t < 0.72 ? 0xea580c : t < 0.88 ? 0xfacc15 : 0xfef9c3; };

export function createScene(studio, params = {}) {
  const { THREE, scene, camera, hctx, width, height, tokens, chromeMode, transparent } = studio;
  const pal = tokens?.palette || {}, stageH = chromeMode === 'external' ? Number(tokens?.layout?.stage_height || 556) : height;
  const fontStack = `"${tokens?.typography?.font_cjk || 'PingFang SC'}", "Hiragino Sans GB", sans-serif`;
  const shell = studio.makeToon(new THREE.CapsuleGeometry(1.18, 1.5, 16, 28), 0x1e1b4b, { outlineScale: 1.05, outlineColor: 0x6366f1, opacity: 0.34, emissive: 0x1e1b4b, emissiveIntensity: 0.45 });
  shell.group.rotation.z = Math.PI * 0.06;
  const midZone = studio.makeToon(new THREE.SphereGeometry(0.95, 24, 20), 0x9333ea, { outlineScale: 1.04, outlineColor: 0xc084fc, opacity: 0.46, emissive: 0x7e22ce, emissiveIntensity: 0.35 });
  midZone.group.position.set(0.18, 0.25, 0.12);
  const hotCore = studio.makeToon(new THREE.SphereGeometry(0.54, 24, 20), 0xf97316, { outlineScale: 1.07, outlineColor: 0xfacc15, emissive: 0xea580c, emissiveIntensity: 0.55 });
  hotCore.group.position.set(0.22, 0.30, 0.18);
  const coolNode = studio.makeToon(new THREE.SphereGeometry(0.42, 20, 16), 0x3b82f6, { outlineScale: 1.06, outlineColor: 0x60a5fa, emissive: 0x1d4ed8, emissiveIntensity: 0.30 });
  coolNode.group.position.set(-0.52, -0.58, 0.28);
  const grid = new THREE.GridHelper(9, 12, 0x4c1d95, transparent ? 0x312e81 : 0x1e1b4b); grid.position.y = -1.95;
  scene.add(shell.group, midZone.group, hotCore.group, coolNode.group, grid);
  const kicker = String(params.kicker || 'THERMAL CUTAWAY  ·  相对热场透视示意'), title = String(params.title || '代谢活跃区与散热梯度分布'), badge = String(params.badge || '相对温差 · 示意');

  return {
    update(t, dur) {
      const p = Math.max(0, Math.min(1, t / Math.max(0.5, Number(dur) || 4))), ang = 0.28 - p * 0.72;
      camera.position.set(Math.sin(ang) * 8.4, 0.85 + Math.cos(t * 1.1) * 0.18, Math.cos(ang) * 8.4); camera.lookAt(0, 0.05, 0);
      const heat = Math.sin(p * Math.PI), pulse = 0.5 + 0.5 * Math.sin(t * 3.8), normT = 0.48 + 0.44 * heat + 0.08 * pulse;
      hotCore.mat.color.setHex(ironHex(normT)); hotCore.mat.emissive.setHex(ironHex(Math.min(1, normT + 0.1)));
      hotCore.group.scale.setScalar(0.92 + 0.22 * heat + 0.04 * pulse); midZone.group.scale.setScalar(0.95 + 0.14 * heat); shell.group.rotation.y = t * 0.25;
      studio.clearHud(); studio.render();

      const barX = width - 84, barY = 136, barW = 24, barH = Math.min(stageH - 210, 310);
      hctx.save();
      const grad = hctx.createLinearGradient(0, barY, 0, barY + barH);
      [[0, '#FEF9C3'], [0.22, '#FACC15'], [0.45, '#EA580C'], [0.72, '#7E22CE'], [1, '#1E1B4B']].forEach(([s, c]) => grad.addColorStop(s, c));
      hctx.fillStyle = grad; hctx.beginPath(); hctx.roundRect(barX, barY, barW, barH, 6); hctx.fill();
      hctx.strokeStyle = '#E2E8F0'; hctx.lineWidth = 1.6; hctx.stroke();
      hctx.font = `800 12px ${fontStack}`; hctx.textAlign = 'center'; hctx.textBaseline = 'middle';
      for (const [txt, cy] of [['高热', barY - 14], ['基准', barY + barH + 16]]) {
        hctx.fillStyle = 'rgba(15,23,42,0.84)'; hctx.beginPath(); hctx.roundRect(barX + barW * 0.5 - 23, cy - 10, 46, 20, 6); hctx.fill();
        hctx.fillStyle = '#FEF3C7'; hctx.fillText(txt, barX + barW * 0.5, cy + 0.5);
      }
      const tickY = barY + (1 - Math.max(0.05, Math.min(0.95, normT))) * barH;
      hctx.strokeStyle = '#FFFFFF'; hctx.lineWidth = 3; hctx.beginPath(); hctx.moveTo(barX - 8, tickY); hctx.lineTo(barX + barW + 8, tickY); hctx.stroke();
      hctx.textBaseline = 'alphabetic'; hctx.textAlign = 'left';

      const pHot = studio.projectToScreen(hotCore.group.position), pCool = studio.projectToScreen(coolNode.group.position), dC = (0.4 + 2.8 * heat).toFixed(1);
      hctx.strokeStyle = '#FACC15'; hctx.lineWidth = 2.2; hctx.strokeRect(pHot.x - 37, pHot.y - 37, 74, 74);
      hctx.fillStyle = 'rgba(15,23,42,0.85)'; hctx.fillRect(pHot.x - 37, pHot.y - 59, 92, 20);
      hctx.fillStyle = '#FACC15'; hctx.fillText(`ΔT +${dC}°C`, pHot.x - 31, pHot.y - 44); hctx.restore();
      studio.drawCallout(pHot, String(params.labelHot || '高代谢热点区'), `相对温差 +${dC}°C`, pal.accent || '#F97316', { dx: -245, dy: -52, cardWidth: 190 });
      studio.drawCallout(pCool, String(params.labelCool || '外周低热基准'), '对照参考区域', '#60A5FA', { dx: 28, dy: 20, cardWidth: 182 });
      studio.drawHeader(kicker, title, badge, { badgeColor: pal.accent || '#F97316' });
    },
  };
}
