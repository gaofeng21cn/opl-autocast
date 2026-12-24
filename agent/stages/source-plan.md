# 原典考据与系列规划 (Source & Series Plan)

梳理一手文献、考古或科学事实库，规划单集/多季叙事结构与时长制式。

## 两级视觉决策 · 第一级（季级视觉模式自动推荐）

规划新系列/新季时，先评估选题认知密度与视觉结构，主动推荐**一种**全季统一的视觉模式与皮肤（默认回落 `pure_papercut`）：

- **`pure_papercut`（默认）**：人物故事、神话人文、温情叙事科普 → `papercut_theatre`（`autocast_storyboard/v2`），产能最高。
- **`hybrid_70_30`**：医学/生物/物理/工程机制与临床循证专题（含空间剖面、动力学曲线、森林图/对照表）→ `autocast_storyboard/v3`（约 70% `papercut_theatre` 主叙事 + 30% 机制镜头按 `visual_kind` 自动路由新引擎，搭配 `papercut_walnut` 或 `clinical_minimal` 外框）。
- **`pure_editorial_multi`**：传播路线、地理/历史图解、数据对比或重杂志信息图专题 → `autocast_storyboard/v3`（`motion_editorial` 打底 + `manim_mechanism` / `three_npr_3d` + Alpha 标注叠层，`editorial_clean` 统一外框，可跳过剪纸素材制作；地图类严守零海岸线 `schematic_route_map` 或含 `GS(YYYY)NNN号` 审图号的 `official_standard_map`）。

同步锁定季级 `theme_preset`（`papercut_warm` / `editorial_ivory` / `clinical_slate` / `midnight_cosmos`）与 `chrome_preset`（`papercut_walnut` / `editorial_clean` / `clinical_minimal` / `none`）。详见 [MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md](../../docs/MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md)。
