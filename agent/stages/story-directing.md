# Stage: Story & Theatrical Storyboard Directing

Author primary-source narration (`narration.json`), curate `6–8` diverse episode props, and write `preproduction/storyboard.json` (`autocast_storyboard/v2`) pairing physical `theatreDirector.ts` apparatuses with bespoke freeform Canvas2D scenes (`bespokeCanvasScenes.ts` / `freeform_canvas:*`), 2.5D camera choreography, and multi-zone Target-IK puppet blocking (`>= 20%` `offstage`).

For evidence-governed domains (`evidence_policy: "required"`, such as clinical guidelines, landmark RCTs, and medical AI methodology — or `"optional"` primary-source episodes):
- Keep spoken `text`/`tts_text` and primary `cues` 100% verbatim and conversational (never read `[1] ...` citation codes aloud in voiceover).
- Declare `2–4` link-free compact Vancouver `references[]` (`idxLabel`, `citation`, `detail`, `short`) at the episode level, attach concise `evidence_ref` (`<= 48` chars, OCR-compliant, `[N]`-indexed) to substantive evidence beats (`B02..Bn-1`, leaving `B01` opening hook visually clean) to drive `subtitle_engine 2.7.0` lower-third Evidence Micro-Pills (`y = 606`), stage `drawEvidenceDossierCard` (`stage_engine 2.7.0`) on the closing shot (`shots[-1]`) over `warm_desk`, and append a link-free `参考文献：` block above the disclaimer in platform copy.

## 两级视觉决策 · 第二级（镜头级 `visual_kind` 语义自动路由，`autocast_storyboard/v3`）

当季级模式为 `hybrid_70_30` 或 `pure_editorial_multi`（或单集显式 Opt-In 多引擎）时，产出 `schema: "autocast_storyboard/v3"`（`runtime/workbench/contracts/storyboard_v3.schema.json`），优先通过语义 `visual_kind` 让 `runtime/engines/shared/director_routing.json` 与集群能力并集自动选引擎（仅在必须固定插件时填 `engine_override`）：

- 人物叙事 / 情绪 / 生活场景 → `papercut_story`（`papercut_theatre`）
- 器官 / 分子 / 光路 / 机械空间剖面 → `3d_cutaway`（`three_npr_3d`，降级 `motion_editorial`）
- 曲线 / 衰减 / 相位 / 概率动力学 → `math_dynamics`（`manim_mechanism`，降级 `motion_editorial`）
- 清单 / 对比 / 森林图 / 时间轴 / 合规拓扑图 → `editorial_infographic` / `editorial_route_map`（`motion_editorial`）

内容镜头统一设 `chrome_mode: "external"`（边框、字幕与循证微铭牌交由顶层统一合成器渲染），可按需配置透明 `overlays[]`、柔和 `transition_in`（`0.2–0.35s`）以及严格相对 `project_root` 的 `scene_script: "preproduction/scenes/..."`。

