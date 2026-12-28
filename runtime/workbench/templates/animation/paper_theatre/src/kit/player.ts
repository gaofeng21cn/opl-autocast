import { Stage } from "./stage";
import { brandMark, caption } from "./overlays";
import { clamp } from "./motion";
import type {
  ActingProfile,
  Asset,
  Brand,
  PaperTransitionKind,
  Score,
  Shot,
  ShotContext,
  ShotTransitionSpec,
} from "./types";
import { foreground, paperWorld } from "./staging";

export function resolveTransitionProgress(
  localT: number,
  shotDuration: number,
  spec?: ShotTransitionSpec,
): { active: boolean; u: number; kind: PaperTransitionKind; dir: 1 | -1 } {
  const kind: PaperTransitionKind = spec?.kind ?? "none";
  const dir: 1 | -1 = spec?.direction === "right" ? -1 : 1;
  if (!spec || kind === "none" || !Number.isFinite(localT)) {
    return { active: false, u: 1, kind: "none", dir };
  }
  const maxDur = Math.min(0.5, Math.max(0.18, shotDuration * 0.28));
  const dur = clamp(spec.duration ?? 0.36, 0.18, maxDur);
  if (localT < 0 || localT >= dur) {
    return { active: false, u: localT < 0 ? 0 : 1, kind, dir };
  }
  const rawU = clamp(localT / Math.max(1e-3, dur), 0, 1);
  const u = 0.5 - 0.5 * Math.cos(rawU * Math.PI);
  return { active: true, u, kind, dir };
}

function drawPaperStageTransition(
  s: Stage,
  tr: { u: number; kind: PaperTransitionKind; dir: 1 | -1 },
  renderIncoming: () => void,
) {
  const g = s.g;
  const W = s.width;
  const stageH = Math.min(s.height, 562);
  const u = clamp(tr.u, 0, 1);

  if (tr.kind === "curtain_wipe") {
    // Velvet curtains close smoothly (0..0.46) over previous shot, swap cleanly at midpoint, then part (0.46..1.0)
    if (u >= 0.46) {
      renderIncoming();
    }
    const closeU = u < 0.46 ? clamp(u / 0.46, 0, 1) : clamp((1 - u) / 0.54, 0, 1);
    const panelW = (W * 0.5 + 16) * (0.5 - 0.5 * Math.cos(closeU * Math.PI));
    g.save();
    s.tracking = false;
    g.beginPath();
    g.rect(0, 0, W, stageH);
    g.clip();

    // Left velvet curtain panel
    const lGrad = g.createLinearGradient(0, 0, Math.max(12, panelW), 0);
    lGrad.addColorStop(0, "#421512");
    lGrad.addColorStop(0.65, "#6b231d");
    lGrad.addColorStop(1, "#4b1713");
    g.fillStyle = lGrad;
    g.fillRect(0, 0, panelW, stageH);
    // Subtle vertical pleat folds
    g.fillStyle = "rgba(0, 0, 0, 0.16)";
    for (let x = 28; x < panelW - 14; x += 48) {
      g.fillRect(x, 0, 14, stageH);
    }
    g.fillStyle = "#d8b26a";
    g.fillRect(Math.max(0, panelW - 5), 0, 5, stageH);

    // Right velvet curtain panel
    const rx = W - panelW;
    const rGrad = g.createLinearGradient(rx, 0, W, 0);
    rGrad.addColorStop(0, "#4b1713");
    rGrad.addColorStop(0.35, "#6b231d");
    rGrad.addColorStop(1, "#421512");
    g.fillStyle = rGrad;
    g.fillRect(rx, 0, panelW, stageH);
    g.fillStyle = "rgba(0, 0, 0, 0.16)";
    for (let x = rx + 24; x < W - 12; x += 48) {
      g.fillRect(x, 0, 14, stageH);
    }
    g.fillStyle = "#d8b26a";
    g.fillRect(rx, 0, 5, stageH);
    g.restore();
    return;
  }

  if (tr.kind === "origami_cut") {
    const tilt = 165;
    const edgeBase = tr.dir === 1 ? W + tilt - (W + tilt * 2) * u : -tilt + (W + tilt * 2) * u;
    const segs = 12;
    const pts: [number, number][] = [];
    for (let k = 0; k <= segs; k++) {
      const y = (stageH * k) / segs;
      const diag = (k / segs - 0.5) * tilt * tr.dir;
      const tooth = k === 0 || k === segs ? 0 : (k % 2 === 0 ? 7 : -7);
      pts.push([edgeBase + diag + tooth, y]);
    }

    g.save();
    g.beginPath();
    if (tr.dir === 1) {
      g.moveTo(W + 20, 0);
      for (const [px, py] of pts) g.lineTo(px, py);
      g.lineTo(W + 20, stageH);
    } else {
      g.moveTo(-20, 0);
      for (const [px, py] of pts) g.lineTo(px, py);
      g.lineTo(-20, stageH);
    }
    g.closePath();
    g.clip();
    renderIncoming();
    g.restore();

    // Ivory torn paper core & soft drop shadow along the fold edge
    g.save();
    s.tracking = false;
    g.strokeStyle = "rgba(18, 12, 8, 0.34)";
    g.lineWidth = 14;
    g.lineJoin = "round";
    g.beginPath();
    pts.forEach(([px, py], idx) => (idx === 0 ? g.moveTo(px - tr.dir * 5, py) : g.lineTo(px - tr.dir * 5, py)));
    g.stroke();
    g.strokeStyle = "#f4ebd6";
    g.lineWidth = 5;
    g.beginPath();
    pts.forEach(([px, py], idx) => (idx === 0 ? g.moveTo(px, py) : g.lineTo(px, py)));
    g.stroke();
    g.restore();
    return;
  }

  // Default: `page_turn` (curved book-page sweep with curled paper back highlight)
  const curveAmp = Math.sin(u * Math.PI) * 44;
  const edgeX = tr.dir === 1 ? W + 30 - (W + 60) * u : -30 + (W + 60) * u;
  const ctrlX = edgeX + tr.dir * curveAmp;
  const curlW = Math.sin(u * Math.PI) * 34;

  g.save();
  g.beginPath();
  if (tr.dir === 1) {
    g.moveTo(W + 20, 0);
    g.lineTo(edgeX, 0);
    g.quadraticCurveTo(ctrlX, stageH * 0.5, edgeX, stageH);
    g.lineTo(W + 20, stageH);
  } else {
    g.moveTo(-20, 0);
    g.lineTo(edgeX, 0);
    g.quadraticCurveTo(ctrlX, stageH * 0.5, edgeX, stageH);
    g.lineTo(-20, stageH);
  }
  g.closePath();
  g.clip();
  renderIncoming();
  g.restore();

  if (curlW > 1.5) {
    g.save();
    s.tracking = false;
    // Soft cast shadow onto outgoing page
    g.strokeStyle = "rgba(18, 12, 8, 0.34)";
    g.lineWidth = 18;
    g.beginPath();
    g.moveTo(edgeX - tr.dir * 4, 0);
    g.quadraticCurveTo(ctrlX - tr.dir * 4, stageH * 0.5, edgeX - tr.dir * 4, stageH);
    g.stroke();
    // Curled ivory paper backside ribbon
    const pgGrad = g.createLinearGradient(edgeX - curlW, 0, edgeX + curlW, 0);
    pgGrad.addColorStop(0, "#d5c19b");
    pgGrad.addColorStop(0.5, "#f7efe0");
    pgGrad.addColorStop(1, "#cbb38a");
    g.fillStyle = pgGrad;
    g.beginPath();
    g.moveTo(edgeX, 0);
    g.quadraticCurveTo(ctrlX, stageH * 0.5, edgeX, stageH);
    g.lineTo(edgeX + tr.dir * curlW * 0.85, stageH);
    g.quadraticCurveTo(ctrlX + tr.dir * curlW, stageH * 0.5, edgeX + tr.dir * curlW * 0.85, 0);
    g.closePath();
    g.fill();
    g.restore();
  }
}
export function mount(config: {
  assets: Asset[];
  actingProfiles?: ActingProfile[];
  score: Score;
  shots: Shot[];
  brand?: Brand;
}) {
  const canvas = document.querySelector<HTMLCanvasElement>("#film")!,
    s = new Stage(canvas.getContext("2d")!, canvas.width, canvas.height),
    score = config.score;
  const clean = new URLSearchParams(location.search).has("clean");
  const controls = document.querySelector<HTMLElement>("nav")!,
    audio = document.querySelector<HTMLAudioElement>("#voice"),
    play = document.querySelector<HTMLButtonElement>("#play")!,
    seek = document.querySelector<HTMLInputElement>("#seek")!;
  const chooser = document.createElement("select");
  chooser.setAttribute("aria-label", "选择镜头");
  chooser.innerHTML =
    '<option value="all">整片</option>' +
    score.shots
      .map((b) => `<option value="${b.id}">${b.title}</option>`)
      .join("");
  controls.append(chooser);
  const initialShot = new URLSearchParams(location.search).get("shot");
  if (score.shots.some(b => b.id === initialShot)) chooser.value = initialShot!;
  const speed = document.createElement("select");
  speed.setAttribute("aria-label", "播放速度");
  speed.innerHTML =
    '<option value="1">正常速度</option><option value="0.5">半速审片</option>';
  controls.append(speed);
  const loop = document.createElement("input");
  loop.type = "checkbox";
  loop.id = "loop";
  const loopLabel = document.createElement("label");
  loopLabel.append(loop, document.createTextNode("循环"));
  controls.append(loopLabel);
  const cleanLink = document.createElement("a");
  cleanLink.href = clean ? "index.html" : "index.html?clean=1";
  cleanLink.textContent = clean ? "显示字幕" : "去文字审片";
  controls.append(cleanLink);
  const clock = document.createElement("output");
  controls.append(clock);
  let current = 0,
    running = false,
    previous = 0;
  const range = () => {
    const b = score.shots.find((b) => b.id === chooser.value);
    return b ? [b.start, b.end] : [0, score.duration];
  };
  function draw(time: number) {
    current = clamp(time, 0, score.duration - 1e-6);
    const i = Math.max(
      0,
      score.shots.findIndex((b) => current >= b.start && current < b.end),
    );
    const beat = score.shots[i],
      shot = config.shots.find((s) => s.id === beat.id);
    if (!shot) throw Error(`缺少镜头 ${beat.id}`);
    s.reset();
    s._currentShotId = beat.id;
    s.background();
    const ctx: ShotContext = {
      stage: s,
      t: current - beat.start,
      globalTime: current,
      beat,
      score,
      performanceStates: [],
      actingProfiles: Object.fromEntries((config.actingProfiles || []).map(profile => [profile.asset_id, profile])),
      clean,
    };
    const camera = shot.camera?.(ctx) || s.defaultCamera();
    const tr = resolveTransitionProgress(ctx.t, Math.max(0.5, beat.end - beat.start), shot.transitionIn);
    const prevBeat = i > 0 ? score.shots[i - 1] : undefined;
    const prevShot = prevBeat ? config.shots.find((x) => x.id === prevBeat.id) : undefined;
    if (tr.active && prevBeat && prevShot) {
      const prevCtx: ShotContext = {
        stage: s,
        t: Math.max(0, prevBeat.end - prevBeat.start - 1e-3),
        globalTime: Math.max(0, prevBeat.end - 1e-3),
        beat: prevBeat,
        score,
        performanceStates: [],
        actingProfiles: ctx.actingProfiles,
        clean,
      };
      const prevCamera = prevShot.camera?.(prevCtx) || s.defaultCamera();
      s.tracking = false;
      s._currentShotId = prevBeat.id;
      s.camera(prevCamera, () => prevShot.render(prevCtx));
      s._currentShotId = beat.id;
      s.tracking = true;
      drawPaperStageTransition(s, tr, () => {
        s.tracking = true;
        s.background();
        s.camera(camera, () => shot.render(ctx));
      });
    } else {
      s.camera(camera, () => shot.render(ctx));
    }
    // The foreground plane lives outside the shot camera so it can run at a
    // different rate. Without it a collage reads as one flat slide.
    const depth = shot.depth;
    if (depth !== "flat" && depth !== 0) {
      const amount = depth === "theatre" || depth === undefined ? 1 : Number(depth);
      foreground(s, current, camera, {
        amount,
        side: (shot.id.charCodeAt(shot.id.length - 1) % 2) as 0 | 1,
        seed: shot.id.length * 7 + 3,
      });
    }
    if (depth !== "flat" && depth !== 0) {
      paperWorld(s, current, depth === "theatre" || depth === undefined ? 1 : Number(depth));
    }
    s.tracking = false;
    const brandRect = config.brand ? brandMark(s, config.brand) : undefined;
    const subtitle = !clean ? caption(s, score, current, beat) : undefined;
    s.tracking = true;
    window.__layout = {
      ...s.layout(),
      ...(brandRect ? { brand: brandRect } : {}),
      subtitle,
    };
    window.__state = {
      scene: i + 1,
      time: current,
      localTime: ctx.t,
      shot: beat.id,
      progress: ctx.t / (beat.end - beat.start),
      events: beat.events,
      performance: ctx.performanceStates,
    };
    window.__styleId = beat.styleId || score.style?.appliedStyleId;
    if (!(window as unknown as { __headlessRender?: boolean }).__headlessRender) {
      seek.value = String(current / score.duration);
      clock.textContent = `${current.toFixed(2)} / ${score.duration.toFixed(2)} 秒`;
    }
  }
  window.__seek = draw;
  window.__cuts = [...score.shots.map((s) => s.start), score.duration];
  window.__total = score.duration;
  window.__score = score;
  window.__kitVersion = "1.2.0";
  window.__rendererId = "canvas2d";
  window.__requestedStyleId = score.style?.styleId;
  window.__styleId = score.style?.appliedStyleId;
  controls.inert = true;
  const ready = (window.__ready = s.load(config.assets).then(async () => {
    await document.fonts.ready;
    draw(range()[0]);
    controls.inert = false;
  }));
  const pause = () => {
    running = false;
    audio?.pause();
    play.textContent = "播放";
  };
  play.onclick = async () => {
    await ready;
    if (running) {
      pause();
      return;
    }
    const [start, end] = range();
    if (current < start || current >= end - 1 / score.fps) draw(start);
    if (audio) {
      audio.currentTime = current;
      audio.playbackRate = Number(speed.value);
      await audio.play();
    }
    running = true;
    previous = performance.now();
    play.textContent = "暂停";
  };
  seek.oninput = () => {
    draw(Number(seek.value) * score.duration);
    if (audio) audio.currentTime = current;
  };
  chooser.onchange = () => {
    pause();
    draw(range()[0]);
    if (audio) audio.currentTime = current;
  };
  speed.onchange = () => {
    if (audio) audio.playbackRate = Number(speed.value);
  };
  for (const [name, delta] of [
    ["上一帧", -1],
    ["下一帧", 1],
  ] as const) {
    const b = document.createElement("button");
    b.textContent = name;
    b.onclick = () => {
      pause();
      draw(current + delta / score.fps);
      if (audio) audio.currentTime = current;
    };
    controls.append(b);
  }
  if (audio)
    audio.onended = () => {
      if (!loop.checked) pause();
    };
  function tick(now: number) {
    if (running) {
      const [start, end] = range();
      let next = audio
        ? audio.currentTime
        : current + ((now - previous) / 1000) * Number(speed.value);
      if (next >= end - 1 / score.fps) {
        if (loop.checked) {
          next = start;
          if (audio) {
            audio.currentTime = start;
            void audio.play();
          }
        } else {
          next = end - 1 / score.fps;
          pause();
        }
      }
      draw(next);
    }
    previous = now;
    requestAnimationFrame(tick);
  }
  if (!(window as unknown as { __headlessRender?: boolean }).__headlessRender) {
    requestAnimationFrame(tick);
  }
  return { stage: s, ready, draw };
}
