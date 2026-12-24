import { Stage } from "./stage";
import { brandMark, caption } from "./overlays";
import { clamp } from "./motion";
import type { ActingProfile, Asset, Brand, Score, Shot, ShotContext } from "./types";
import { foreground, paperWorld } from "./staging";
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
    s.camera(camera, () => shot.render(ctx));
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
