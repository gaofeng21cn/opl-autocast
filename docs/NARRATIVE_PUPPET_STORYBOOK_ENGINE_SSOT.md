# 叙事木偶与连环画立体剪纸剧场引擎 SSOT（Narrative Puppet & Storybook Engine）

> 适用范围：`opl-autocast` 中单人长视频叙事与演艺体裁（`solo_storyteller`、`cantonese_storyteller`、`solo_polyglot_storyteller`、`solo_fieldwork_flaneur`、`solo_standup`、`solo_standup_social`），作为传统 `standard` 科普模式之外的**独立体裁导演层**。  
> 兼容承诺：`format_mode` 缺省或为 `"standard"` 时，既有 `BLOCKING_CYCLE`、`CAMERA_CYCLE`、`BACKDROP_THEMES`、6 个基础 `GESTURE_PRESETS` 与 `anti_ppt_gate` 规则保持 100% 不变。

---

## 1. 背景与 6 个已实测根因

对 Dr.咩（`dr-mie`）单人长视频实片（`s101` 医学评书、`s102` 人体 Bug 脱口秀、`s103` 养生考古脱口秀）的源码级排查发现，将 90 秒科普展板轮播范式直接套用于 4–6 分钟叙事/演艺长片会产生以下 6 个结构性问题：

1. **无关医疗图库硬凑穿帮**：`autocast_v2_rebuilder.py` 在找不到匹配资产时兜底强凑 `flat_target = 6` 与 `r_rank == 0` 临床骨架，导致维也纳产房洗手悬案里出现 SMILE/LASIK 角膜、ICL、避孕器与认知时钟，咽喉十字路口脱口秀里出现 CPR/AED 与癫痫急救。
2. **现成书场道具未接通**：`theatreDirector.ts` 虽已实现 `storyteller_desk`（含醒木 `gavelAt`、折扇）和 `standup_mic_left`，`sound_materials.py` 已有 `gavel`/`fan_snap`，但自动编排器仍按 `BLOCKING_CYCLE` 取模轮转，导致实片中 `storyteller_desk` 与 `standup_mic_left` 使用次数均为 `0`，主持偶每 6 秒在左右两侧瞬移。
3. **短科普反 PPT 规则造成的 6.4s 等距轮盘赌**：每集把 15–16 种科普装置均匀播一遍，缺乏“固定书场 + 连续大幕”的叙事连贯性，包袱与反转处缺少视觉重音。
4. **口播碎片重复贴签**：`object_tags` 截取 `"我是Dr.咩"`、`"醒木一拍"`、`"啥也没吃"` 等半截口播词重复贴在舞台上，与底部逐字字幕形成噪声冗余。
5. **主持偶表情与群演偶不足**：主持偶缺少 `shock`/`deadpan`/`smirk`/`sigh` 喜剧/戏剧差分与近景特写机位，且缺乏纯程序化可动剧情群演纸偶（`storyPuppets.ts`）来表演历史人物与拟人化器官小品。
6. **程序化拟音未落盘 `score.json`**：`sound_materials.py` 具备醒木/折扇合成能力，但重建器未向 `shot["events"]` 与 `score.json["sounds"]` 写入事件绑定。

---

## 2. 社区经验对齐的 4 条核心设计原则

1. **纸芝居 / 木偶箱剧场（Kamishibai / Toy Theatre）**：说书人/脱口秀主持保持**固定空间锚点**（书桌或话筒），绝不左右瞬移；把 **60–75%** 的舞台完整让渡给书中连环画与木偶戏台。
2. **OverSimplified 模块化纸偶短剧**：不依赖逐帧原画，以少量高复用原型纸偶（医生、老学究/权威、市民/患者、岭南长者、拟人器官工人、助产士/护士）叠加夸张眉眼与 12fps 定格肢体，把枯燥叙述演成微短剧。
3. **Sam O'Nella 字面化隐喻（Literalized Metaphors）**：脱口秀吐槽与比喻直接以情景小品与漫画符号呈现，配合包袱瞬间的急推特写与阻尼微震。
4. **宏观大幕稳定（15–40s）、幕内微变化（3–5s）**：同一幕内保持统一背景氛围与色彩基调，通过角色入场/转念、表情切换、漫画分格递进、印章落下与镜头推拉维持注意力。

---

## 3. 四层改造技术契约

### Layer 1：主持偶戏剧表情扩展 + 通用程序化剪纸群演偶

1. **`src/kit/puppetRig.ts`**：
   - `PuppetMood` 扩展：`neutral | focus | warm | shock | deadpan | smirk | sigh`。
   - `PuppetGesture` 扩展：新增 `gavel_strike | fan_point | shrug | facepalm | mic_lean`（保留原有 6 种预设值逐字段不变）。
   - `PuppetRigSpec.expressions` 新增可选键 `shock? | deadpan? | smirk? | sigh?`；另提供独立的 `expressionOverlay?: PuppetExpressionOverlaySpec`（`anchorX? / eyeY? / browY? / eyeSpan? / browWidth? / skinColor?`），供使用手绘 `mouthVisemes`（如 `anthropologist-rig.json`）的主持偶在不关闭口型贴图的前提下精准校准眉眼贴片坐标与肤色。当图集缺少对应 PNG 头图时，自动回退基础头图并在 `drawPuppetRig` 中叠加**纯剪纸眉眼/汗滴情绪贴片**（`drawMoodExpressionOverlay`），并在 `PuppetSolvedPose.expressionOverlayMood` 中显式标记。
2. **`src/kit/storyPuppets.ts`**（零外部 PNG 依赖，双兼容 `esbuild` 与 `node --experimental-strip-types`）：
   - 12 类原型 `StoryPuppetArchetype`：医学基础 6 类（`historical_doctor | pompous_authority | citizen_patient | cantonese_elder | organ_worker | midwife_nurse`）+ 跨账号人文/商业/职场 6 类（`merchant_trader | aristocrat_dandy | craftsman_artisan | office_worker | customs_clerk | traveler_explorer`）。
   - 6 种情绪 `StoryPuppetMood`：`neutral | happy | shocked | smug | annoyed | panicked`。
   - 9 种动作 `StoryPuppetAction`：`idle | talk | argue | point | hold_prop | panic_wave | bow | work_lever | recoil`。
   - 20 种道具 `StoryPuppetProp`：基础 12 类（`none | clipboard | flask | loupe | soap_basin | wrench | signboard | paintbrush | teacup | fan | bell | magnet_wand`）+ 人文差旅 8 类（`ledger_book | coin_pouch | suitcase | spyglass | coffee_cup | briefcase | quill_pen | map_scroll`）。
   - 导出 `solveStoryPuppetPose`、`drawStoryPuppet` 与 `actStoryPuppetVignette`（支持 1–3 名群演纸偶走位、对视、持械、12fps 定格动画与黄铜铆钉关节；`c.clean === true` 时隐藏角色短签）。

### Layer 2：戏剧化摄影机 + 连环画/木偶戏台原语 + 叙事拟音

1. **`src/kit/cameraDirector.ts`**（原有 5 个导出保持不变）：
   - `cameraPunchIn(target, opts)`：包袱/惊雷急推特写（默认 `toZoom: 1.32`，安全夹紧 `zoom ∈ [1.0, 1.48]`、`x ∈ [210, 1070]`、`y ∈ [190, 420]`）。
   - `cameraImpactShake(base, opts)`：醒木落桌与反转瞬间的欠阻尼弹簧微震（默认 `0.28s`）。
   - `cameraComicPanelSweep(panelPts, opts)`：2–4 格连环画顺序横移扫格并短暂停留。
2. **`src/kit/theatreDirector.ts`**：
   - `HostBlockingMode` 扩展：`storyteller_desk_closeup`、`standup_mic_closeup`、`standup_spotlight_center`。
   - `StagePuppetOptions` 扩展：`dramaStyle?`、`punchAt?`、`moodPunch?`、`gesturePunch?`、`fanSnapAt?`、`fxBadge?`。
   - 新增 4 个第一类叙事视觉原语（所有装饰层 `stage.tracking = false`，`c.clean === true` 自动退隐全部文字/印章）：
     - `drawComicFxBadge`（`exclamation | question | shock_bolts | sweat_drop | steam_puff | sparkle_eureka | stamp_seal`）
     - `drawChapterScrollInterlude`（章回篆印卡 + 醒木拍击波纹）
     - `drawComicPanelStrip`（2–3 格剪纸连环画递进板，兼容 `assetId` 与程序化 `StoryPuppet` 迷你格）
     - `drawStoryPuppetTheatreStage`（内拱纸剧场 2.5D 多层实景底板：医学基础 8 套 `vienna_snow_street | hospital_twin_doors | anatomy_crossroad | laboratory_bench | victorian_salon | teahouse_parlor | evolution_blueprint | generic_theatre` + 跨账号人文 6 套 `harbor_bazaar | stock_exchange_hall | european_palace_court | office_cubicle_floor | railway_terminal_platform | artisan_workshop_guild` + 动态雪花/水波/蒸汽/吊灯视差 + 群演偶演出 + 可选核心数据铭牌）
3. **`runtime/workbench/templates/animation/paper_theatre/scripts/sound_materials.py`**：
   - 新增 4 类程序化叙事/喜剧拟音：`rimshot`、`whoosh_flip`、`stamp_thud`、`record_stop`（原有 10 类保持不变）。

### Layer 3：体裁感知自动编排、严格资产隔离与拟音事件接线

`runtime/workbench/scripts/autocast_v2_rebuilder.py` 新增：

1. `resolve_format_mode(nar_doc, proj_doc, series_slug)`：识别 `solo_storyteller`、`cantonese_storyteller`、`solo_polyglot_storyteller`、`solo_fieldwork_flaneur`、`solo_standup`、`solo_standup_social` 或默认 `standard`（并兼容 `fraud_and_heist` / `espionage_chronicles` / `civilization_duel` / `absurdities` / `awkward_history` / `status_tax` 等无后缀系列 slug 兜底识别）。
2. **严格资产隔离（`asset_policy: "narrative_strict_quarantine"`）**：
   - 医学与非医学叙事/演艺体裁均启用严格隔离，禁止跨题材资产硬凑回填；`is_medical=False` 时 `_pick_narrative_backdrop_and_cast(..., is_medical=False)` 走独立人文/商业/职场/差旅表驱动路由，绝不派发 `organ_worker` / `historical_doctor` / `midwife_nurse` / `cantonese_elder`，连环画 3 格短题自动按本镜分句提取。
3. **宏观大幕规划与固定空间地理（`plan_narrative_acts` / `_build_narrative_episode_shots`）**：
   - 整集切分为 3–5 幕连贯大幕，幕内共享统一背景与主题色彩。
   - **评书/讲古（`solo_storyteller` / `cantonese_storyteller`）**：开场 `storyteller_desk_closeup` 拍醒木；章回切换/点评锁定 `storyteller_desk`（占比 ~20–25%，零右台瞬移）；其余 ~70–75% 为 `offstage` 全屏 `drawStoryPuppetTheatreStage` 与 `drawComicPanelStrip` 连续演戏。
   - **脱口秀（`solo_standup` / `solo_standup_social`）**：开场 `standup_spotlight_center` 或 `standup_mic_closeup`；吐槽/包袱镜在 `standup_mic_left` 与 `standup_mic_closeup` 之间自然切景（占比 ~35–45%，零右台瞬移）并触发 `moodPunch`/`gesturePunch`；其余 ~55–65% 为 `offstage` 隐喻小品舞台与 3 格反转漫画。
4. **干净锚点文案（`extract_narrative_stage_copy`）**：过滤 `我是Dr.咩`、`醒木一拍`、`啥也没吃`、`各位好` 等口语寒暄碎片，仅提取年份、百分比、比值或关键短词（`<= 10` 字）作为画面锚点/印章。
5. **真实音效接线**：在 `score.json` 中同步写入 `shot["events"]` 与 `score["sounds"]`（`gavel_strike` -> `gavel`、`chapter_flip` -> `paper`、`fan_snap` -> `fan_snap`、`panel_sweep` -> `whoosh_flip`、`punch_hit` -> `rimshot`/`stamp_thud`），确保 `mix_audio.foley()` 零未解析 Cue。
6. **分镜扩展元数据**：在 `preproduction/storyboard.json` 顶层写入 `format_mode`、`director_profile`（`narrative_storyteller` / `narrative_standup`）、`asset_policy`、`acts[]`，单镜写入 `act_id` 与 `narrative_role`（向后兼容既有 `autocast_storyboard/v2`）。

### Layer 4：体裁感知质量门禁

1. **`runtime/workbench/scripts/anti_ppt_gate.py`**：
   - 将 `drawStoryPuppetTheatreStage`、`drawComicPanelStrip`、`drawChapterScrollInterlude`、`actStoryPuppetVignette`、`drawComicFxBadge`、`drawStoryMapRoute`、`drawSplitContrastStage`、`drawArtifactLedgerBoard`、`drawIllustratedStoryStage`、`drawParallaxDioramaStage` 纳入 `PHYSICAL_MECHANISM_TOKENS`。
   - `1b` 抠图检查豁免 `story_plate` / `comic_panel` / `parallax_bg` / `parallax_mid` / `parallax_fg` 故事图板层。
   - 对叙事体裁独立校验：至少 `>= 3` 种视觉机制（`<= 4` 镜至少 `>= 2` 种）、至少 `>= 2` 种走位模式、**强制锚点到位**（评书含 `storyteller_desk*`，脱口秀含 `standup_mic*`/`standup_spotlight*`）、`offstage` 比例门槛（评书 `>= 40%`，脱口秀 `>= 35%`）、连站同一机位放宽至 `<= 4` 镜，并拦截口语寒暄碎片贴签（`conversational_filler_stage_tag`）。
2. **`runtime/workbench/scripts/validate_paper_theatre_storyboard.py`**：
   - 叙事体裁允许连续镜头复用 `drawStoryPuppetTheatreStage`、`drawComicPanelStrip` 及 Phase A/B/C 叙事图板原语以保持大幕连贯；其余 `standard` 模式校验完全不变。

### Layer 5（Phase A）：LLM 导演剧本 DSL、多拍子表演、漫画气泡与叙事图板原语

1. **`contracts/narrative_director.v1.schema.json` + `runtime/workbench/scripts/narrative_director.py`**：
   - 可选 `preproduction/narrative_director.json`（向前兼容 `additionalProperties: true`，缺失时无缝回落默认节拍编排），支持角色卡司复用（`cast`）、大幕自定义（`acts`）、统一风格无字图板清单（`visual_plates`）以及 11 种镜头角色（`opener | chapter_interlude | puppet_skit | comic_strip | illustrated_stage | parallax_diorama | map_route | split_contrast | artifact_ledger | host_closeup | closing_dossier`）。
2. **`storyPuppets.ts` 扩展**：
   - 确定性 `resolveStoryPuppetBeatState` 支持镜内 `beats[]` 累积切换情绪、动作、道具、朝向、位移与短对白气泡（`speech | shout | thought | whisper`，`c.clean === true` 自动隐藏）。
   - 模块配件覆写（`coatColor`、`hatOverride`、`facialHair`、`eyewear`、`cape`）与 6 类叙事道具（`scroll_edict | money_bag | mirror_hand | gavel_small | letter_sealed | lantern`）。
3. **`theatreDirector.ts` 新增 3 个高叙事原语**：
   - `drawStoryMapRoute`（复古羊皮纸路线/迁徙/演化地图，支持可选 `mapAssetId` 无字复古羊皮纸底图并在终点停靠旅者图标避让火漆圆点）、`drawSplitContrastStage`（左右分屏手撕纸缝打脸对照台）、`drawArtifactLedgerBoard`（账本/悬赏令/敕令/小票物证板）。
4. **预生产先行 / 音频解耦（Preproduction-Only）流水线**：
   - 在配音引擎（如 Breeze-TTS-2 或粤语新音色）迭代定型前，可先行落盘 `preproduction/narrative_director.json` 与经 `qa-and-stage --strict-ocr` 校验的 `assets/story_plates/*.webp` 资产包，暂缓合成片；
   - `narrative_director.py` 支持 `shot_id` 精确匹配、`beat_id` 匹配，以及未来语速变化触发 `normalize_visual_shots` 将 `S03` 拆分为 `S03a`/`S03b` 时自动继承 `S03` 导演设定，实现零重绘一键换声重编成片。

### Layer 6（Phase B）：无字一致性剪纸插画与连环画图板通道

1. **`drawIllustratedStoryStage` + 全出血 `drawComicPanelStrip`**：
   - 漫画格支持 cover-fit 全出血插画 + 格内 Ken Burns 推进 + 顶部短气泡；故事大舞台支持缓慢推拉、体积光尘与确定性矢量红圈批注 `callouts[]`（生图严格 `NO TEXT`，所有汉字与气泡由 Canvas2D 确定性叠加）。
   - 缺图或质检未通过时 Fail-Open 回退 `drawStoryBackdropScenery`，保证零黑框。
2. **`runtime/workbench/scripts/narrative_plate_studio.py`**：
   - 效果优先可插拔后端路由：`staged`（默认）/ `gemini_nano_banana`（主用云端 Nano Banana，支持参考图锁定与净底背景编辑）/ `openai_gpt_image`（备用 `gpt-image-2.6`）/ `qwen_image_local`（预留本地 GPU 槽位）。
   - 支持单张三联 `comic_triptych` 自动分缝裁切与高精独立参考图 `comic_panel_set`，内置分辨率、方差、透明占比与可选 macOS `VNRecognizeTextRequest` OCR 质检，原子写入 `assets/story_plates/*.webp` 与 `asset_manifest.json`（豁免 `narrative_strict_quarantine` 清理）。

### Layer 7（Phase C）：3 层 2.5D 立体书景深视差舞台

1. **`drawParallaxDioramaStage`**：双层压纹立体盒内驱动 `bg`（`0.28×`）→ 空气透视雾带 + 斜射体积光束（God-rays）→ `mid` RGBA（`0.78×` + 软投影）→ 可选群演偶 → `fg` RGBA（`1.34×` + 深投影）→ 近景剪纸舞台暗角框（Proscenium Parallax Frame，`1.52×`）→ 顶层矢量标注与印章；缺层逐级平滑降级。
2. **四级分层策略（`decompose-parallax`，云端优先定案）**：
   - **`native_layer_triple`（P0 云端旗舰首选，100% 走 Google AI Ultra 订阅）**：Nano Banana 连续两次图像编辑（`full` → Edit 1 去前景得 `mid_bg` → Edit 2 去中景得 `bg_far`）+ NumPy FFT 亚像素相位互相关刚体对齐 + 滞后差分提取真前景 `_fg` 与真语义中景 `_mid` + 远景 `_bg` 烘焙 `1.3px` 光学散焦（DoF）。分辨率 `1344×756`、零 4090 显存争抢、零 ComfyUI 运维；
   - **`native_layer_pair_depth`（P1 存量双图包无损升级）**：针对已有 `full + bg_clean` 但无 `bg_far` 的资产包，废止旧版 `y=42%~56%` 水平直线假中景，改用基于局部高频纹理/Sobel 边缘、色彩饱和度/暗部反差与软高度先验的四维结构轮廓分割提取中景建筑/器物/树冠 `_mid`，配合空洞归一化卷积修补与远景 `1.3px` DoF，零重绘原地升级；
   - **`qwen_layered`（P2 可选插拔位）**：保留预拆 `_layer_0/1/2.png` 自动摄入能力，仅用于极少数需要 4–8 层半透明贴纸拆解的特例，不强制本地 4090 部署；
   - **`vision_inpaint`（离线自动回落）**：macOS Vision 掩码 + 10px 膨胀多尺度高斯归一化卷积修补背板。

### Layer 8（v2.0）：导演级真运镜与安全夹紧窗口

1. **`contracts/narrative_director.v1.schema.json` + `narrative_director.py`**：
   - 新增可选 `visual_plates[].bg_far_prompt_en`（云端 `native_layer_triple` 第二次剥离提示词）；
   - 新增可选 `shots[].camera`（`preset`: `push_in | pull_back | pan_follow | rack_focus | comic_sweep | punch_in | impact_shake | tabletop_drift`，含 `zoom / zoom_to / focus_x_ratio / focus_y_ratio / drift_x`）与 `shots[].transition_in`（`kind`: `none | page_turn | curtain_wipe | origami_cut`，`duration`、`direction`）。缺失时自动回落角色默认，100% 向前兼容。
2. **`autocast_v2_rebuilder.py` 真运镜基线**：
   - `comic_strip`：`cameraComicPanelSweep([{x:350,y:302},{x:640,y:302},{x:930,y:302}], {zoom:1.26, startAt:0.2, dwellRatio:0.56})` + `drawComicPanelStrip(..., focusSweep: true)`（当前格高亮微浮，非聚焦格柔和暖褐压暗 26%）；
   - `map_route`：按首尾节点真实舞台坐标联动 `cameraPanFollow(..., {zoom:1.18})` 航线跟拍；
   - `illustrated_stage`：`>=2` 处批注自动 `cameraTwoPointRack(pt0, pt1, {zoomA:1.18, zoomB:1.22})` 摇镜聚焦，单批注定向 `cameraPushIn(pt0, 1.20)`，无批注 `1.11×`；
   - `parallax_diorama`：`cameraPushIn({x:640,y:304}, 1.10)` 与盒内 4 速视差联动。

### Layer 9（v2.0）：确定性纸艺跨镜转场

1. **`types.ts` + `player.ts`**：`Shot` 新增可选 `transitionIn?: ShotTransitionSpec`；导出纯函数 `resolveTransitionProgress(localT, shotDuration, spec)` 保障 100% 随机 seek 确定性。
2. **三类零依赖纸艺转场**（严格裁剪舞台上区 `y=0..562`，底栏字幕 `y=556..720` 零闪烁；前镜绘制期间 `stage.tracking = false`，零布局框污染）：
   - `page_turn`（绘本翻页）：切入 `comic_strip / illustrated_stage / map_route / parallax_diorama / artifact_ledger` 自动触发（微弧纸背卷边高光 + 投影）；
   - `curtain_wipe`（丝绒幕布合拢再拉开）：跨幕换场与 `chapter_interlude` 自动触发；
   - `origami_cut`（斜向手撕折纸切缝）：`puppet_skit` 与 `host_closeup / split_contrast` 互切触发。
   - 拆分子镜（`subshot_index >= 1`）绝不插入转场，保持连续运镜与视差推进。

### Layer 10（v2.0）：群演纸偶微生命力与动态密度门禁

1. **`storyPuppets.ts` 生命力升级**：
   - 12fps 双腿独立髋关节交替步态（男偶独立双裤腿枢轴旋转，女偶裙下双鞋交替迈步）；
   - 3.6–4.8s 错峰确定性自然眨眼（`shocked / panicked` 情绪抑制眨眼）；
   - 字幕静音感知嘴型（`c.score.cues` 无活动台词且无气泡时自然闭拢，杜绝气口空张嘴）。
2. **`anti_ppt_gate.py` 镜内动态密度收紧**：
   - 叙事模式下未拆子镜且非多拍子动态舞台（`drawStoryPuppetTheatreStage / drawComicPanelStrip / drawParallaxDioramaStage / drawStoryMapRoute`）的静态单镜阈值从 `> 16.0s` 收紧至 `> 12.0s`；
   - 输出 `metrics.narrative_pacing`（`transition_count`、`dynamic_camera_ratio`）供 50-pt QA 与验收对账。

---

## 4. 验收矩阵与落地闭环

| 能力项 | 对应单测 | 实片验收指标 |
| :--- | :--- | :--- |
| 纸艺跨镜转场（`page_turn`/`curtain_wipe`/`origami_cut`） | `narrativePuppetTheatre.test.ts` + `test_narrative_puppet_storybook_engine.py` | 样片转场中间帧可见卷边/幕布/纸缝，底栏字幕零闪烁 |
| 真运镜 + 导演 DSL `camera` + `focusSweep` | `narrativePuppetTheatre.test.ts` + `test_narrative_puppet_storybook_engine.py` | `comic_strip` 推至 `1.26×` 逐格聚焦、`map_route` 航线跟拍 |
| 云端 `native_layer_triple` + 亚像素对齐 | `test_narrative_puppet_storybook_engine.py` | `01_semmelweis` 实跑 `native_layer_triple`、零鬼影、OCR 零漏字 |
| 存量 `native_layer_pair_depth` 无损升级 | `test_narrative_puppet_storybook_engine.py` | 82 套 Stage 1 包 `mid` 占比随真实结构分布（不再恒为 `0.562`） |
| 立体书光学景深（God-rays + DoF + Proscenium） | `narrativePuppetTheatre.test.ts` | 抽帧核查层次纵深与零黑边 |
| 群演交替步态、眨眼与静音闭嘴 | `narrativePuppetTheatre.test.ts` | 走路帧双腿反向摆动、无字幕帧闭嘴 |
| 动态密度门禁（`> 12s` + `narrative_pacing`） | `test_narrative_puppet_storybook_engine.py` | 样片 `anti_ppt_gate` 0 违规、`total_score_50 >= 45.0` |
