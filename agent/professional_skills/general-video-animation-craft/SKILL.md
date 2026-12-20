---
name: general-video-animation-craft
description: Author theatrical 2.5D papercut Canvas2D animations combining custom freeform procedural Canvas mechanisms, theatreDirector.ts physical paper apparatuses, cameraDirector.ts 2.5D camera moves, and v2 Target-IK skeletal puppet acting.
---

# 2.5D 立体剪纸剧场代码动画实现 (`general-video-animation-craft`)

按 `preproduction/storyboard.json`（`autocast_storyboard/v2`）逐镜实现确定性 `window.__seek(t)` Canvas2D 戏剧画面：

1. **先搭空间与运镜，拒绝平面 PPT**：默认使用 `depth: "theatre"` 激活前景撕纸侧幕与多层视差，并挂载 `cameraDirector.ts`（`cameraPushIn` / `cameraPullBack` / `cameraPanFollow` / `cameraTwoPointRack` / `cameraTabletopDrift`）或自定义 `camera(c)`。
2. **自由创作优先，十大机关保底**：
   - 优先针对本集具体意象编写**专属自由程序化 Canvas2D 动态机关**（`drawBespoke<Mechanism>(c)`，需完全由 `c.t` 确定性驱动，支持任意逆向跳帧）；
   - 同时可自由组合 `theatreDirector.ts` 十大物理纸剧场交互装置与 `actions.ts` 十一项纸艺物理动作（翻页、折图、撕裂、卷尺、放大镜、天平、折叠剖面等）。
3. **纸偶真演戏与留白退场**：使用 `actStagePuppet` 或 `drawPuppetRig` v2，传入道具真实舞台坐标 `focusTarget` / `lookAt` / `pointAt` 驱动 2D 目标 IK 注视与指物、双臂协同、12fps 走位步态与分层口型；至少 `20%` 镜头设为 `blocking: "offstage"` 让位于全屏视觉奇观。
4. **物签合一与多语种纯净排版**：用 `drawAnchoredObjectTag` 短签贴物引线替代右侧大段讲义框；遵循 [multilingual-production.md](../../../docs/multilingual-production.md) 保证 `x <= 1198` 零裁切与双语字幕区零白边。
5. **构建与成片门禁自检**：运行 `paper_project.py build` 与 `anti_ppt_gate.py --project <dir> --video <mp4>`，确保结构违规为 `0` 且实测 50 分制动态评分 `>= 43.0`。

- 制作总则：[production-policy.md](../../policies/production-policy.md)
- 剪纸技法手册：[02_立体剪纸剧场代码动画技法.md](../../../runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)
