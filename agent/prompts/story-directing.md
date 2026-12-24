# Stage: Story & Theatrical Storyboard Directing

Author primary-source narration (`narration.json` with 100% verbatim same-language `cues` / `subtext` derived directly from `strip_annotations(text)` — never paraphrase, condense, or omit clauses in subtitles; split long sentences across sequential cues), curate `6–8` diverse episode props, and write `preproduction/storyboard.json` (`autocast_storyboard/v2`) pairing physical `theatreDirector.ts` apparatuses with bespoke freeform Canvas2D scenes (`bespokeCanvasScenes.ts` / `freeform_canvas:*`), 2.5D camera choreography, and multi-zone Target-IK puppet blocking (`>= 20%` `offstage`).

## 两级视觉决策 · 第二级（镜头级 `visual_kind` 语义自动路由，`autocast_storyboard/v3`）

当季级模式为 `hybrid_70_30` 或 `pure_editorial_multi`（或单集显式 Opt-In 多引擎）时，改为产出 `schema: "autocast_storyboard/v3"`（`runtime/workbench/contracts/storyboard_v3.schema.json`）。分镜阶段优先为每个镜头标注语义化 `visual_kind`，交由 `runtime/engines/shared/director_routing.json` 与集群节点能力并集自动选择最佳引擎（仅在确需锁定特定插件时使用 `engine_override`）：

- 人物叙事 / 情绪 / 生活场景 → `visual_kind: "papercut_story"`（→ `papercut_theatre`）
- 器官 / 分子 / 光路 / 机械空间剖面 → `visual_kind: "3d_cutaway"`（→ `three_npr_3d`，降级 `motion_editorial`）
- 曲线 / 衰减 / 相位 / 概率动力学 → `visual_kind: "math_dynamics"`（→ `manim_mechanism`，降级 `motion_editorial`）
- 清单 / 对比 / 森林图 / 时间轴 / 合规拓扑图 → `visual_kind: "editorial_infographic"` / `"editorial_route_map"`（→ `motion_editorial`）

统一在内容镜头设置 `chrome_mode: "external"`（严禁在各引擎内重复绘制边框或字幕）；需要透明标注叠加时声明 `overlays[]`（输出无损 RGBA）；转场可按需声明 `transition_in`（如 `fade` / `wipeleft`，`0.2–0.35s`）；单集自定义场景脚本引用严格写成相对 `project_root` 的 `scene_script: "preproduction/scenes/..."`。
