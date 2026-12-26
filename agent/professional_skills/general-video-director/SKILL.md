---
name: general-video-director
description: Design theatrical 2.5D papercut storyboards (`autocast_storyboard/v2`) with mute-readable visual events, dynamic camera choreography, multi-zone IK puppet blocking, physical paper apparatuses, and unrestricted custom Canvas storytelling.
---

# 分幕叙事导演与 2.5D 纸剧场镜头调度 (`general-video-director`)

本 Skill 负责将单集史料/科学叙事转化为**真正可看的 2.5D 立体剪纸戏剧（而非三栏 PPT 幻灯片）**。效果与戏剧表现力永远优先于批产省事。

## 1. 强制前置分镜契约（`preproduction/storyboard.json`）

在编写任何 TypeScript 镜头代码前，必须先产出 `preproduction/storyboard.json`（`schema: "autocast_storyboard/v2"`）。每一镜（与 `score.json` `shots[]` 一一对应）必须显式声明：
- `shot_id`: 如 `"S01"`
- `silent_read`（**去字静音可读测试**，`>= 10` 字）：把旁白静音、标题与标签全部隐藏（`?clean=1`）后，观众仅凭画面能看到什么具体的物理动作、空间关系变化或反差结果？凡写不出具体物理变化、只能写“展示两张要点卡片”的镜头，一律退回重导。
- `visual_mechanism`: 选用的物理纸剧场交互装置（`theatreDirector.ts` / `actions.ts`）**或**自由创作的专属程序化 Canvas 视觉机关（如 `"freeform_canvas:supernova_1054_shockwave"`、`"freeform_canvas:venice_lazaretto_quarantine_channel"`）。
- `camera_mode`: `"push_in"` | `"pull_back"` | `"pan_follow"` | `"two_point_rack"` | `"tabletop_drift"`（全片主动运镜占比 `>= 70%`，`depth: "flat"` 严禁超过 `25%`）。
- `host_blocking`: `"left_walk_in"` | `"left_stand"` | `"right_walk_in"` | `"right_stand"` | `"center_left_inspect"` | `"desk_left"` | `"desk_right"` | `"offstage"`。
  - 全片必须至少使用 `>= 3` 种走位模式，严禁连续 `> 3` 镜把主持人钉死在同一坐标；
  - 全片必须保留 `>= 20%` 的 `"offstage"` 纯视觉全景/特写大场面，把整个 `1280×450` 舞台完整交给地图展开、天体爆发、地层剥离或天平失衡。

## 2. “保底下限 + 无上限自由探索”双层视觉架构

1. **下限基座（严禁退回三栏 PPT）**：
   - `theatreDirector.ts` 提供 10 种基于 `actions.ts` 物理纸艺动作的剧场装置（翻页古籍与火漆印 `drawOpenChronicleCodex`、四折展开探险地图与指南针航迹 `drawUnfoldingExpeditionMap`、弹簧动平衡天平 `drawArticulatedBalanceScale`、双层折叠剖面揭秘 `drawPeelingStrataCutaway`、1.48x 真实圆镜放大勘验 `drawMagnifyingLoupeInspection`、展开编年长卷与燕尾夹 `drawUnrollingChronologyScroll`、物理撕纸双界对照 `drawSplitWorldTornCompare`、多米诺因果立牌台 `drawCausalDominoWorkbench`、软木线索侦探板 `drawDetectiveEvidenceBoard`、旋转星盘/仪表揭示台 `drawKineticDialAndRevealStage`）。
   - 上述装置**仅用于保证视觉下限**，绝非限制 AI 的固定模版库。
2. **无上限自由探索（鼓励专属程序化 Canvas2D 创作）**：
   - 只要本集题材有独特的空间、物理、天文、航海、建筑、器物或微观机制，导演与动画师应优先编写**本集专属的自由 TypeScript Canvas2D 戏剧机关**（`drawBespoke*` / `freeform_canvas:*`），并与 `opl-autocast-assets` 94+ 件剪纸道具自由混搭。
   - 严禁一季 6 集共用同一张主图撑满全片；每集必须按具体史料语义从资产库精选多件不同道具与自绘动态结构组合。

## 3. 严禁偷工减料红线（由 `anti_ppt_gate.py` 闭环拦截）

- 严禁 `bi % 3` 机械套用“左纸偶 + 中小图 + 右两张大 ChecklistCard”三栏幻灯片（`ChecklistCard` 全片占比 `<= 20%`，严禁相邻两镜连续出现，严禁跨镜复制卡片文字）。
- 需要命名局部结构或史料锚点时，使用紧贴物体的短签 `drawAnchoredObjectTag`（宽 `<= 336px` + 指向道具实体部位的引线），在 `?clean=1` 纯净审片模式下自动退隐。
- 严禁用 `AUTO_SUBSHOTS` + `shots.find(...)` 克隆同一个 `render(c)` 伪造分镜切分；长句拆镜必须赋予前后两镜截然不同的景别、机位或机关推进阶段。
- **同语种配音与字幕 100% 逐字逐词同源（严禁把字幕写成摘要稿）**：在 `narration.json` 中，中文配音段的 `cues` 必须与 `strip_annotations(text)` 100% 逐字一致，外语配音段的下行 `subtext` 必须与外语配音 `text` 100% 逐词一致（严禁改写句式、省略半句、缩写短语或 `...` 截词；超长句必须拆分为多条连续字幕顺序滚动）。
- **专业循证题材的三触点文献编创标化（`evidence_policy: "required"`，`subtitle_engine 2.7.0` + `stage_engine 2.7.0`）**：撰写临床指南、顶刊 RCT 与方法学脚本时，配音口播保持自然流畅（不口播 `[1]` 文献号），在单集顶层声明 `2–4` 条无外链紧凑温哥华 `references[]`，在实质论据段（`B02..Bn-1`，`B01` 开场钩子留白）填写 `evidence_ref`（`<= 48` 字、严禁含外部 URL 或平台违禁商品名）驱动底栏 `y = 606` 黄铜循证微铭牌，片尾镜 `shots[-1]` 在 `warm_desk` 舞台上编排 `drawEvidenceDossierCard` 桌面文献档案卡，并在发布文案声明前附无外链 `参考文献：`。

- 制作总则：[production-policy.md](../../policies/production-policy.md)
- 剪纸技法与 API 手册：[02_立体剪纸剧场代码动画技法.md](../../../runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)

## 4. 叙事木偶与连环画长视频规范（`solo_storyteller` / `cantonese_storyteller` / `solo_standup`）

对于评书、粤语讲古、单口脱口秀等单人长视频体裁，遵守以下固定空间地理与演出契约（详见 [NARRATIVE_PUPPET_STORYBOOK_ENGINE_SSOT.md](../../../docs/NARRATIVE_PUPPET_STORYBOOK_ENGINE_SSOT.md)）：

- **固定主持空间锚点，严禁左右瞬移**：
  - 评书/讲古锁定 `storyteller_desk` 与 `storyteller_desk_closeup`（开场拍醒木、章回转场与点评，占比 ~20–25%）；其余 `>= 40%` 镜头切入 `offstage` 全屏连环画与木偶戏台。
  - 脱口秀锁定 `standup_mic_left`、`standup_mic_closeup` 与 `standup_spotlight_center`（吐槽与包袱镜占比 ~35–45%）；其余 `>= 35%` 镜头切入 `offstage` 字面化隐喻小品与 3 格漫画。
- **宏观大幕连贯与群演短剧**：按 3–5 幕规划连续底景，允许相邻镜头连续使用 `drawStoryPuppetTheatreStage` 或 `drawComicPanelStrip`，用 `storyPuppets.ts` 群演偶与 `cameraPunchIn`/`cameraImpactShake`/`cameraComicPanelSweep` 制造幕内微变化与包袱重音。
- **严格资产隔离与干净锚点**：启用 `asset_policy: "narrative_strict_quarantine"`，禁止用零重合临床医疗图硬凑画面；禁止把“我是Dr.咩 / 醒木一拍 / 啥也没吃”等口语寒暄碎片贴成画面短签。
