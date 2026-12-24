# 多引擎动画平台架构与演进 SSOT（v3.0）

- **状态**：Authoritative SSOT（v3.0 实施蓝图）
- **适用仓库**：`opl-autocast`（通用多引擎动画运行时、SDK、分层合成器与集群调度客户端）
- **配套矩阵文档**：内容矩阵侧的账号默认皮肤、声明式季规划、状态中枢挂钩与母版仓溯源见 `opl-ops-content-matrix/docs/MULTI_ENGINE_MATRIX_INTEGRATION_SSOT.md`
- **基线版本**：`opl-renderd >= 0.6.0`（目标升级至 `0.7.0`）、`autocast_storyboard/v3`（兼容扩展至 `v3.1` 可选字段）、`worker_sub_engines.json`（`voice_engine: 2.8.0`、`stage_engine: 2.7.0`、`subtitle_engine: 2.7.0`）

> 本文档是 `opl-autocast` 多引擎动画平台从 `v2.x`（单引擎主产 + 硬编码模板插件原型）演进到 `v3.0`（可编程场景宿主 + 统一分层合成 + 多节点集群并行）的唯一权威技术契约（Single Source of Truth）。

---

## 1. 定位与 4 条不可变架构铁律

### 定位
`opl-autocast` 底层已通过 Rust `opl-renderd` 将不同语言栈抽象为 `raw_rgba_stream` 与 `clip_render` 两种帧流协议，并由 [runtime/engines/README.md](../runtime/engines/README.md) 所示的 manifest 机制自动发现插件。`v3.0` 在不推翻现有 Rust 底座的前提下，解决上层三个核心瓶颈：
1. 三大主力新引擎（`motion_editorial`、`manim_mechanism`、`three_npr_3d`）仍是固定模板壳，无法承载每集自由编写的场景脚本；
2. 混剪合成依赖先全量渲染 `papercut_theatre` 原片再反向 `crop + vstack` 借底栏字幕，各引擎又重复硬编码橡木边框，无法做纯新引擎剧集、Alpha 叠加与跨镜转场；
3. 混剪编排器仅串行调用本机 `opl-renderd`，集群客户端尚未透传 `engine_id` / `engine_params` / `theme_tokens` / `alpha` / `time_offset_sec`。

### 4 条不可变铁律

1. **地板 + 天花板双层创作模型**
   每个主力引擎（`papercut_theatre`、`motion_editorial`、`manim_mechanism`、`three_npr_3d`）必须同时提供：
   - **地板**：内置声明式模板、语义原语与薄 SDK（开箱即用、低认知成本）；
   - **天花板**：单集外部自定义场景脚本挂载（`scene_script` / `custom_module`），创作新科普机制永不修改引擎本体。
2. **纯内容引擎与公共舞台外壳彻底解耦**
   在 `chrome_mode="external"`（v3 合成默认）下，各内容引擎只输出纯净内容像素（按需保留 RGBA Alpha 透明通道），严禁在各引擎内重复绘制橡木框、胡桃木底栏、Verbatim 字幕或循证角标。统一画框、底栏字幕、`Evidence Micro-Pill`（`y=606`）、Alpha 叠加层与跨镜转场全部收敛到顶层合成器，彻底解除对预先渲染整集 `source_video` 的依赖。
3. **跨引擎共享设计令牌（`theme_tokens/v1`）与语义导演路由**
   色板、字体与安全区布局通过标准 `theme_tokens` 注入所有引擎，统一换肤无需修改多处源码；剧本优先表达语义级 `visual_kind`（如 `3d_cutaway`、`math_dynamics`、`editorial_infographic`），并允许 `engine_override` 显式覆盖。
4. **零回归、沙箱隔离与稳定性红线**
   - 既有单引擎 `papercut_theatre` 剧集、`autocast_storyboard/v2` 与 `paper_theatre_storyboard/v1` 保持 100% 向后兼容，不触发存量重算；
   - 所有自定义脚本执行严格路径沙箱校验（解析后必须位于 `project_root` 或引擎自身 `templates/` 下，拒绝 `..` 逃逸与绝对路径越界）；
   - 所有子进程受 `ProcessGroupKillGuard` 管控（超时按进程组强杀，零孤儿进程），并严格保证离散时间确定性（`t = time_offset_sec + frame / fps`）。

---

## 2. 总体架构分层图

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ Authoring Layer                                                            │
│  storyboard.json (autocast_storyboard/v3, 可选 theme_tokens/chrome_preset) │
│  preproduction/scenes/*.py | *.mjs   +   subtitles.srt / score.json cues   │
└──────────────────────────────────┬─────────────────────────────────────────┘
                                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ Director Resolver Layer                                                    │
│  runtime/engines/shared/director_routing.json                              │
│  解析顺序: shot.engine_override > visual_kind 可用首选项 > root.engine_id   │
│  令牌合并: preset defaults < storyboard.theme_tokens < shot.theme_tokens   │
└──────────────────────────────────┬─────────────────────────────────────────┘
                                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ Cluster Dispatch & Render Bus (renderd_cluster_client.py + opl-renderd)    │
│  /healthz 暴露 engines[id].available + 新能力标志位                         │
│  按能力过滤节点 + ThreadPoolExecutor 并行派发各 shot & overlay              │
│   ├─ raw_rgba_stream: papercut_theatre (支持 time_offset_sec 切片+热池)     │
│   │                   motion_editorial / three_npr_3d (可选热池) / ...     │
│   └─ clip_render:     manim_mechanism (-t --format=mov 透明支持) / blender  │
│  输出: 普通不透明 MP4 (alpha=false) 或 无损带 Alpha qtrle MOV (alpha=true)  │
└──────────────────────────────────┬─────────────────────────────────────────┘
                                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ Unified Layered Compositor (render_hybrid_episode.py v3.0)                 │
│  Step A: Shot Base + Alpha Overlays (按 z_index 与 t_offset 叠加)          │
│  Step B: Timeline Concat 或 xfade 转场 (重叠帧精确补偿，误差 <= 1 帧)       │
│  Step C: Unified Stage Chrome (stage_chrome.mjs 流式 Alpha 管道) + 音轨混流 │
│          含统一橡木框/底栏 + Verbatim 双语字幕 (y=666) + Evidence Pill(606) │
│  Step D: Post-Composite 50-Pt Visual QA (anti_ppt_gate)                    │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Phase 1 详细契约：可编程场景宿主、薄 SDK、`theme_tokens/v1` 与语义路由

### 3.1 共享设计令牌 `runtime/engines/shared/theme_tokens.json` (`opl.theme_tokens.v1`)

统一存放于 `runtime/engines/shared/theme_tokens.json`，顶层包含 `"schema": "opl.theme_tokens.v1"` 与 `"presets"` 字典。

**标准字段结构**：
```json
{
  "preset_id": "papercut_warm",
  "palette": {
    "bg0": "#F1EFE4",
    "bg1": "#E6E0CE",
    "ink": "#22302B",
    "muted": "#4B5D55",
    "accent": "#C2593F",
    "accent2": "#0F766E",
    "alert": "#DC2626",
    "card": "#FFFDF7",
    "card_stroke": "#7A6852",
    "bevel": "#B28559",
    "bevel_stroke": "#7A5B3E",
    "apron0": "#63432B",
    "apron1": "#4C321E",
    "badge_bg": "#2B1E14",
    "badge_stroke": "#D4A359"
  },
  "typography": {
    "font_cjk": "PingFang SC",
    "font_latin": "Inter",
    "font_mono": "JetBrains Mono"
  },
  "layout": {
    "width": 1280,
    "height": 720,
    "stage_height": 556,
    "apron_height": 164,
    "padding_x": 42,
    "evidence_pill_y": 606,
    "subtitle_y": 666
  }
}
```

**4 套内置预设（`preset_id`）**：
| 预设 ID | 视觉定位 | 典型场景 |
| :--- | :--- | :--- |
| `papercut_warm` | 暖羊皮纸 + 焦糖橡木 + 深胡桃木底栏 | 默认立体剪纸与温情科普混剪 |
| `editorial_ivory` | 象牙杂志纸 + 墨绿/赤陶重点色 + 干净留白 | Vox 信息杂志与人文历史讲解 |
| `clinical_slate` | 冷静临床灰白 + 钢蓝强调色 + 高对比数据卡 | 专业临床循证与指南解读 |
| `midnight_cosmos` | 深海暗夜 + 冰蓝/琥珀高光 | 物理天文动力学与沉浸式 3D 剖面 |

**合并优先级**：`preset defaults < storyboard.theme_tokens < shot.theme_tokens`（逐字段浅/深合并 `palette`、`typography`、`layout`；未知字段保持透传向前兼容）。

`opl-renderd` 的 `RenderConfig` 新增可选字段 `theme_tokens: Option<serde_json::Value>`，并原样注入传给子进程的 `stream_cfg["theme_tokens"]`。

---

### 3.2 `manim_mechanism` v3.0.0（`runtime/engines/manim_mechanism/`）

1. **薄 SDK：`runtime/engines/manim_mechanism/opl_manim_sdk.py`**
   - 基类 `OplMechanismScene(Scene)`：
     - 读取环境变量 `OPL_MANIM_JOB_JSON`（含 `width`, `height`, `fps`, `duration`, `theme_tokens`, `transparent`, `chrome_mode`, `engine_params`）；
     - 自动锁定坐标系：`FRAME_W = 14.222`，`FRAME_H = FRAME_W * (height / float(width))`；
     - `transparent=True` 时设 `camera.background_opacity = 0`；`chrome_mode="external"` 时绝不绘制硬编码橡木边框。
   - 辅助原语方法：
     - `cjk_text(text, font_size=..., color=..., weight=...)`（默认读取 `theme_tokens.typography.font_cjk`，零 `dvisvgm` 依赖）；
     - `make_header(kicker, title)`；
     - `make_axes(x_range, y_range, x_length, y_length, ...)`；
     - `make_callout(anchor_point, text, color=..., offset=...)`；
     - `pad_to_duration(elapsed)`（自动补齐 `self.wait(...)`，保证与目标镜头时长严格匹配）。
2. **自定义场景脚本挂载（`producer.py`）**
   - 支持 `engine_params.scene_script`（相对 `project_root` 的 `.py` 路径）与可选 `engine_params.scene_class`（缺省时自动选取模块内首个 `Scene` 子类，优先 `OplMechanismScene` 子类）。
   - **路径沙箱（Fail-Closed）**：将 `scene_script` 基于 `project_root` 调用 `Path.resolve()` 后，必须校验其属于 `project_root.resolve()` 或 `engine_dir.resolve() / "templates"` 内部；任何 `..` 逃逸、软链越界或绝对路径越界立即返回非零错误。
   - 将 `runtime/engines/manim_mechanism` 注入 `PYTHONPATH`，确保单集脚本可直接 `from opl_manim_sdk import OplMechanismScene`。
3. **透明通道与旧版兼容**
   - 当 `cfg.alpha == true` 或 `engine_params.transparent == true` 时，调用 Manim `-t --format=mov`（带 Alpha 通道的 QuickTime 输出），写入带 `.mov` 后缀的 `clip_out`；
   - 当 `chrome_mode == "external"`（默认）时不画橡木框；保留 `chrome_mode == "legacy_inset"` 兼容既有 `stage_inset: true` 样板；
   - 现有 `circadian_phase_shift` 与 `exponential_half_life` 迁移至 `runtime/engines/manim_mechanism/templates/`，通过 `template` 参数继续 100% 兼容。

---

### 3.3 `three_npr_3d` v3.0.0（`runtime/engines/three_npr_3d/`）

1. **薄浏览器端 SDK：`runtime/engines/three_npr_3d/sdk.mjs`**
   - 由 `producer.mjs` 内置本地 HTTP 服务暴露为 `/sdk.mjs`，导出：
     - `createToonStudio({ width, height, tokens, transparent, fov })`（封装 `THREE.WebGLRenderer`、`PerspectiveCamera`、标准 4 阶 Toon `DataTexture` 渐变贴图、主/辅/半球灯光、GL+HUD 双画布合成器）；
     - `makeToon(geometry, color, { outlineScale, opacity, emissive, emissiveIntensity })`；
     - `projectToScreen(vec3, camera, width, height)`；
     - `drawCallout(hctx, pos, title, sub, color, opts)`；
     - `drawHeader(hctx, kicker, title, badge, tokens, opts)`；
     - 通用缓动工具：`clamp01`、`easeOutCubic`、`easeInOutCubic`、`lerp`。
2. **自定义场景脚本挂载（`producer.mjs`）**
   - 支持 `engine_params.scene_script`（相对 `project_root` 的 `.mjs` 文件），经严格路径沙箱校验（必须位于 `project_root` 或 `engine_dir/templates` 下）后挂载至 HTTP 路由 `/custom_scene.mjs`。
   - 脚本约定导出：
     ```js
     export function createScene(studio, params) {
       // 构建 Three.js 对象与状态
       return {
         update(t, duration) {
           // 严格按 t 求值，严禁使用 wall-clock delta
           studio.render();
         }
       };
     }
     ```
3. **透明通道与旧版兼容**
   - `transparent: true` 时启用 `WebGLRenderer({ canvas, alpha: true, antialias: true, preserveDrawingBuffer: true })`、`renderer.setClearColor(0x000000, 0)`、`scene.background = null`，并在 `compCanvas` 每帧渲染前 `clearRect(0, 0, W, H)`，完整保留 RGBA Alpha 字节流输出至 `raw_rgba_stream`；
   - `chrome_mode === 'external'` 时跳过橡木边框绘制；保留 `legacy_inset` 兼容旧样板；
   - 现有 `optic_pathway` 与 `receptor_antagonist` 迁移至 `runtime/engines/three_npr_3d/templates/`，保持 100% 参数兼容。

---

### 3.4 `motion_editorial` v3.0.0（`runtime/engines/motion_editorial/`）

1. **全面接入 `theme_tokens` 与透明/外框解耦**
   - `apparatus.mjs` 与 `producer.mjs` 从 `stream_cfg.theme_tokens` 推导颜色、字体和边距（未传入时回落内置预设）；
   - `transparent: true` 时跳过背景底纸与网格填充，仅绘制矢量线条、标注、箭头与卡片（适合做叠在 3D 或剪纸舞台上的手绘标注层）；
   - `chrome_mode === 'external'` 时省略底栏 SRT 字幕与橡木框，统一交给顶层 `stage_chrome.mjs`。
2. **两种自定义扩展入口**
   - **卡片级扩展**：在 `scene_deck.scenes[i]` 中新增 `kind: "custom_module"` + `module_path`（相对 `project_root` 的 `.mjs`），约定导出 `export function renderScene(ctx, rc, scene, sdk, localT, dur)`（其中 `sdk` 暴露 `d3`、`theme`、卡片/箭头/高亮/文字框绘图原语与缓动函数）；
   - **整镜级扩展**：在 `engine_params.scene_script` 指定相对 `project_root` 的 `.mjs`，同样受路径沙箱校验。
3. **合规门禁完整保留**
   - `official_standard_map` 必须继续执行 Fail-Closed `^GS\(\d{4}\)\d+号$` 审图号与实图文件存在校验；
   - 既有 `editorial_title_hook`、`rough_concept_flow`、`schematic_route_map`、`d3_split_compare`、`editorial_quote_summary` 与 legacy `mode` 100% 兼容。

---

### 3.5 语义导演路由与 Storyboard v3.1 可选字段扩展

1. **新增 `runtime/engines/shared/director_routing.json`**
   ```json
   {
     "schema": "opl.director_routing.v1",
     "routes": {
       "papercut_story": ["papercut_theatre"],
       "editorial_infographic": ["motion_editorial"],
       "editorial_route_map": ["motion_editorial"],
       "math_dynamics": ["manim_mechanism", "motion_editorial"],
       "3d_cutaway": ["three_npr_3d", "motion_editorial"],
       "soft_rig_explainer": ["soft_rig_2d", "motion_editorial"]
     }
   }
   ```
   **路由优先级**：`shot.engine_override` > `visual_kind` 对应候选列表中首个 `available == true` 的引擎 > `root.engine_id` > `"papercut_theatre"`。

2. **扩展 [runtime/workbench/contracts/storyboard_v3.schema.json](../runtime/workbench/contracts/storyboard_v3.schema.json) 与 [runtime/workbench/scripts/validate_paper_theatre_storyboard.py](../runtime/workbench/scripts/validate_paper_theatre_storyboard.py)**
   所有新增字段均为可选（`additionalProperties: true` 保持向前兼容）：
   - **Root 可选字段**：
     - `theme_preset`: `"papercut_warm" | "editorial_ivory" | "clinical_slate" | "midnight_cosmos"`（允许扩展字符串）
     - `theme_tokens`: 对象（局部覆盖 `palette` / `typography` / `layout`）
     - `chrome_preset`: `"papercut_walnut" | "editorial_clean" | "clinical_minimal" | "none" | "legacy_inset"`
     - `subtitles_srt`: 字符串（SRT 文件路径，支持环境变量展开）
     - `cues_path`: 字符串（含 `cues` 数组的 JSON 路径，如 `score.json`）
   - **Shot 可选字段**：
     - `visual_kind`: 字符串（匹配 `director_routing.json`）
     - `scene_script`: 字符串（相对 `project_root` 的自定义场景脚本）
     - `chrome_mode`: `"external" | "legacy_inset" | "none"`
     - `theme_tokens`: 对象（单镜令牌覆盖）
     - `overlays`: 数组，元素含 `{ engine_id, scene_script?, engine_params?, z_index?, t_offset?, duration?, blend? }`
     - `transition_in`: 对象 `{ type: "cut" | "fade" | "wipeleft" | "slideleft" | "smoothleft", duration: 0.0..0.5 }`
   - 校验器同步核验 `overlays[i].engine_id` 已注册、`transition_in.duration` 合理、以及 `scene_script` 不包含路径越界（`..` 或绝对路径）。

---

## 4. Phase 2 详细契约：统一分层合成器（切片、Alpha、转场与统一 Stage Chrome）

### 4.1 `papercut_theatre` 时间切片渲染（消除 100% 原片预渲染）
- `runtime/opl-renderd/src/pipeline.rs` `RenderConfig` 新增 `#[serde(default)] pub time_offset_sec: Option<f64>`，写入 `stream_cfg["time_offset_sec"]`（缺省 `0.0`）。
- 同步修改 `runtime/workbench/scripts/skia_raw_stream.mjs`、`skia_frame_worker.mjs`、`skia_persistent_pool.mjs`：将渲染时刻统一计算为 `t = timeOffsetSec + frameIndex / fps`（当 `timeOffsetSec == 0` 时与既有逻辑逐字节等价）。
- 混剪中的 `papercut_theatre` 镜头直接传递 `time_offset_sec = sp["t_start"]`、`duration = sp["duration"]`，无需预先渲染整集 `source_video`。保留 `source_passthrough` 仅用于兼容既有老样板。

### 4.2 `opl-renderd` 透明通道输出模式（`alpha: bool`）
- `RenderConfig` 新增 `#[serde(default)] pub alpha: bool`，注入 `stream_cfg["alpha"]`。
- 选定**单一无损 Alpha 中间编码标准**：QuickTime Animation **`qtrle` (`-c:v qtrle -pix_fmt argb`, `.mov`)**——macOS 与 Linux FFmpeg 均原生内建、无损保留 8-bit Alpha 且解码极快。
- 当 `alpha == true` 时：
  1. `clip_render` 的临时文件扩展名使用 `.mov`（确保 Manim `-t --format=mov` 透明通道不丢失），解码器使用 `-f rawvideo -pix_fmt rgba` 保留 Alpha；
  2. 输出编码参数切换为 `-c:v qtrle -pix_fmt argb`（跳过硬编 H.264），`temp_out` 使用 `.mov` 后缀；
  3. `/render` HTTP 响应头 `Content-Type` 设为 `video/quicktime`（`alpha == false` 时仍为 `video/mp4`，完全零改动）；
  4. `Qa50Accumulator` 切换至透明覆盖轻量 Profile（禁止因大片透明背景触发低纹理或白条误报）。

### 4.3 统一舞台外框与字幕层（`runtime/engines/shared/stage_chrome.mjs`）
- 基于 `skia-canvas` 的独立 Chrome 生成器，输入 `{ width, height, fps, frames, duration, chrome_preset, theme_tokens, cues }`，向 `stdout` 输出标准 `[u32le frameIndex][RGBA]` 透明流（可直接管道接入 FFmpeg `overlay=0:0`，避免落盘巨型无损临时文件）。
- 内置 4 种 `chrome_preset`：
  1. **`papercut_walnut`**：`y=0..556` 中央完全透明（供内容轨透出），绘制橡木内斜角边框 + `y=556..720` 深胡桃木底栏 + Verbatim 双语字幕（`y=666`）+ 古铜金 `Evidence Micro-Pill`（`y=606`，当当前 cue 含 `evidence_ref` 时显示）；
  2. **`editorial_clean`**：全幅透明内容区 + 顶部细进度线 + 底部磨砂杂志字幕带 + `Evidence Micro-Pill`；
  3. **`clinical_minimal`**：冷静深蓝底部信息条 + 细分割线 + 字幕 + `Evidence Micro-Pill`；
  4. **`none`**：跳过 Chrome 叠加。
- 字幕源优先级：`cues_path`（读取 `cues` 数组，含 `text`/`subtext`/`evidence_ref`） > `subtitles_srt`（复用 SRT 解析）。严禁在 Chrome 层对字幕文案做摘要改写或断词。

### 4.4 统一多轨合成管线（`render_hybrid_episode.py` v3.0）
1. **Step A — Shot Base + Overlays**：
   - 每个 shot 按路由解析出的 `engine_id` 渲染基底层；默认传 `chrome_mode="external"`（除非显式指定 `legacy_inset`）；
   - 若含 `overlays[]`，按 `z_index` 升序以 `alpha=True` 渲染 `.mov` 叠层，再用 FFmpeg `overlay=0:0:eof_action=pass` 按 `t_offset`（利用 `setpts=PTS-STARTPTS+<t_offset>/TB`）合成单镜中间视频。
2. **Step B — Timeline Concat / `xfade` Transitions**：
   - 若全部 shot 为 `cut`（无转场），直接 `concat`；
   - 若存在非 `cut` 的 `transition_in`（时长夹紧在 `[0.12, 0.50]` 秒且 `< 0.25 * min(prev_dur, cur_dur)`），将前镜时长额外扩展 `overlap_frames`，再按链式 FFmpeg `xfade=transition=<type>:duration=<d>:offset=<off>` 拼接，确保最终画面总时长与音轨误差 `<= 1` 帧。
3. **Step C — Unified Stage Chrome 流式叠加 + 音轨混流**：
   - 若 `chrome_preset` 为 `papercut_walnut` / `editorial_clean` / `clinical_minimal`，直接启动 `stage_chrome.mjs` 子进程将其 `rawvideo rgba` 管道流（或按 `[u32le][RGBA]` 去 4 字节头桥接流）喂给 FFmpeg 第二路输入，执行一次 `overlay=0:0` + 音轨 AAC 混流 + H.264 编码原子落盘（`temp -> replace`）。
   - 保留 `legacy_inset` + `source_video` 物理 `crop + vstack` 分支用于兼容既有旧样板。
4. **Step D — 成品 50-Pt QA 核验**：
   - 输出 `opl.autocast.hybrid_render_report.v3` 报告 JSON（记录 `engines_used`, `chrome_preset`, `theme_preset`, `dispatch_mode`, 每个 shot 耗时与有效 FPS、转场与叠层明细）；
   - 支持触发 `anti_ppt_gate.evaluate_rendered_video_50pt`（样片最低 `total_score_50 >= 43.0`，正式产线 `>= 48.0`，且 `blank_strip_violations == 0`、`mean_intra_shot_motion_l1 >= 2.0`）。

---

## 5. Phase 3 详细契约：集群并行派发、`three_npr_3d` 热池与性能保障

### 5.1 `opl-renderd` 升级（`0.6.0 -> 0.7.0`）
- `RenderConfig` 新增可选字段：`theme_tokens: Option<serde_json::Value>`、`alpha: bool`（默认 `false`）、`time_offset_sec: Option<f64>`（默认 `None`）；
- `/healthz` `capabilities` 新增布尔标志：`multi_engine_compositor`、`custom_scene_scripts`、`theme_tokens_v1`、`alpha_mov_output`、`time_offset_slicing`；
- **集群向后兼容**：不改动 `worker_sub_engines.json` 中现有 6 大子引擎 SemVer，防止尚未升级的旧节点对既有 `papercut_theatre` 任务触发 `409 version_fenced`。

### 5.2 集群客户端升级（[runtime/workbench/scripts/renderd_cluster_client.py](../runtime/workbench/scripts/renderd_cluster_client.py)）
- `_probe_node_renderd` 在缓存 `capabilities` 的同时缓存 `/healthz` 返回的 `engines` 字典；
- `_pack_render_bundle` 若项目目录存在 `scenes/`、`preproduction/scenes/` 或 `preproduction/storyboard.json`，一并打包进 render bundle（排除 `*.map` 与二进制临时缓存）；
- `_post_renderd_job` 与新增高阶入口 `render_shot_on_cluster(...)`（保持原 `render_on_cluster(...)` 签名 100% 兼容）：
  - 透传 `engine_id`、`engine_params`、`theme_tokens`、`width`、`height`、`clean`、`alpha`、`time_offset_sec`；
  - 选机时过滤 `engines.get(engine_id, {}).get("available") is True`（对 `papercut_theatre` 兼容未上报 `engines` 字段的老节点）；
  - 当 `alpha=True` 时，要求目标节点 `capabilities.get("alpha_mov_output") is True` 并按 `.mov` 校验与落盘（体积门槛放宽为 `> 1024` 字节，适配轻量透明标注层）；
  - 节点因缺少某引擎能力被跳过时，**严禁**记入节点超时熔断集合 `timed_out_nodes`。

### 5.3 `render_hybrid_episode.py` 并发派发
- 新增命令行参数：`--dispatch-mode local|cluster`（默认 `local`）、`--max-parallel <int>`（默认读取 `OPL_HYBRID_MAX_PARALLEL_SHOTS` 或 `3`）、`--theme-preset`、`--chrome-preset`、`--cues-json`、`--subtitles-srt`、`--qa-50pt`。
- 使用 `ThreadPoolExecutor(max_workers=max_parallel)` 并行调度各 shot 与其 `overlays[]` 渲染任务，按 `shot.index` 确定性回填结果后再进入 Step B/C 合成；任一任务异常立即取消未启动任务并清理临时目录。

### 5.4 `three_npr_3d` 可选常驻热池（`OPL_THREE_WARM_POOL=1`）
- 新增 `runtime/engines/three_npr_3d/warm_pool.mjs`（Unix domain socket，单进程复用一个 headless Chromium 实例，每个请求创建并销毁独立 `BrowserContext` + Page 隔离全局状态，空闲 `120s` 自动退出）。
- 默认关闭，仅在 `OPL_THREE_WARM_POOL=1` 时启用；连接或协议异常时自动 Fail-Open 回退一次性子进程模式，并受 `ProcessGroupKillGuard` 管控。

---

## 6. 验收测试矩阵

### 6.1 自动化契约与单元测试
1. `python3 scripts/verify_contracts.py`（零隐私泄漏、零断链、Stage manifest 完整）。
2. `bash scripts/verify.sh fast`（现有 Python 单测 + TS 单测零回归）。
3. `cargo test --manifest-path runtime/opl-renderd/Cargo.toml`（覆盖新字段 serde 兼容、`/healthz` 新能力、`alpha: true` 输出带 Alpha 的 `.mov`、`time_offset_sec` 透传）。
4. 新增 `tests/test_multi_engine_v3.py`：
   - 自定义脚本路径沙箱（拒绝 `../`、符号链接逃逸与非法绝对路径）；
   - `theme_tokens` 三层优先级合并；
   - `visual_kind` 导演路由与可用性回退；
   - `manim_mechanism` / `three_npr_3d` / `motion_editorial` 自定义脚本真实加载与输出校验（缺环境时按能力探测清晰标注或 skip，已安装环境下必须实跑通过）；
   - `stage_chrome.mjs` 4 套皮肤与 `Evidence Micro-Pill` 透明通道输出；
   - `papercut_theatre` `time_offset_sec` 切片时间一致；
   - `renderd_cluster_client.py` 按引擎能力选机过滤与 `scenes/` 打包。

### 6.2 端到端实片验收（2 支真实多引擎成片，产出于本地临时目录，严禁入 Git）
1. **样片 1 — 纯新引擎组合（零剪纸底片）**：
   - 包含 `motion_editorial`（`custom_module`）+ `manim_mechanism`（自定义 `.py` 脚本）+ `three_npr_3d`（自定义 `.mjs` 脚本）+ `editorial_clean` 统一字幕外框 + `fade` 转场 + 1 个 Alpha 手绘标注叠加层。
   - 验证点：总时长与音轨误差 `<= 1` 帧、无剪纸残影、Alpha 叠加透明背景无黑底/白底遮挡、转场流畅、`Evidence Micro-Pill` 与字幕清晰不遮挡内容。
2. **样片 2 — 70/30 剪纸混剪（无 `source_video` 预渲染）**：
   - 包含 `papercut_theatre`（`time_offset_sec` 切片）+ `three_npr_3d` + `manim_mechanism` + `motion_editorial` + `papercut_walnut` 统一外框与 `Evidence Micro-Pill`。
   - 验证点：未传 `--source-video` 也能完整成片、各引擎接缝处无双层橡木框、无旧帧闪烁、`anti_ppt_gate.evaluate_rendered_video_50pt` `total_score_50 >= 43.0`（目标 `>= 48.0`）、`blank_strip_violations == 0`、`mean_intra_shot_motion_l1 >= 2.0`。

---

## 7. 舞台多插件独立 SemVer 契约（`stage_plugins`）与零存量误伤原则

1. **横向插件平行共存、纵向独立 SemVer**：
   - `papercut_theatre`（`2.7.0`）、`motion_editorial`（`3.0.0`）、`manim_mechanism`（`3.0.0`）、`three_npr_3d`（`3.0.0`）、`stage_chrome`（`3.0.0`）与 `paper_theatre`（`2.2.0`）属于平行舞台风格插件，互不替代。
   - **严禁**把全局 `worker_sub_engines.json` 中的 `stage_engine`（保持 `"2.7.0"`）线性抬升至 `"3.0.0"`，以免误伤存量纯剪纸剧集或混淆版本语义。
2. **渲染报告与母版仓溯源字段（`stage_plugins`）**：
   - `render_hybrid_episode.py` 在 `opl.autocast.hybrid_render_report.v3` 中输出 `"stage_plugins": { "<plugin_id>": "<semver>" }`（优先读取各引擎 `engine.manifest.json` 的 `semver`，启用 `papercut_walnut` / `editorial_clean` / `clinical_minimal` 外框时同步附带 `"stage_chrome": "3.0.0"`）。
   - `stage_chrome.mjs` 导出 `STAGE_CHROME_SEMVER = '3.0.0'` 作为统一外框版本单一事实来源。
   - 矩阵侧 `bundle.json` 持久化 `stage_plugins`；**缺失该字段的存量剧集隐式投影为 `{"papercut_theatre": sub_engines.stage_engine}`**，无需批量迁移存量文件。
3. **依赖交集判定与节点围栏透传**：
   - 单集 `stage_engine` 是否滞后（`lagging`），除既有 6 轴底线外，**仅检查该集实际依赖的 `stage_plugins` 键集合**是否各自满足目标底线；未使用插件的底线升级对无关剧集零影响。
   - `opl-renderd` `/healthz` 返回的 `engines`（仅含 `available: true` 且带 `semver` 的插件）由矩阵守护进程透传为算力节点 `slots.stage_plugins`；节点版本围栏同样仅校验该节点已声明安装的插件集合，未安装某插件的节点不被误拦。
