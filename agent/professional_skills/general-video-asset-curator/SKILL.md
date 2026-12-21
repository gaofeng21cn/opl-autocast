---
name: general-video-asset-curator
description: Audit per-episode semantic asset fitness, block Franken-platter forced reuse, produce uncapped bespoke atomic cutouts, 1:1 morph pairs, and multi-part articulated skeletal rigs, and curate reusable RGBA WebP assets into opl-autocast-assets while keeping private personas isolated.
---

# 单集专属剪纸新创、骨架拆件与可复用资产策展 (`general-video-asset-curator`)

## 核心原则：效果至上 · 契合才复用 · 原生可拼接

1. **绝不为复用而凑合**：
   - 制作合适的新剪纸素材是每一集动画的标准生产环节（`bespoke-asset-production`），数量上不封顶，一切以单集叙事与视觉表现力最优为准。
   - 检索 `opl-autocast-assets` 时优先加 `--reuse-safe`，仅在单主体原子纸件（`atomic_cutout`）、可动骨架（`articulated_rig`）或 `1:1` 叠化对（`morph_pair_member`）与本集年代、文明及器物精确契合时复用；历史遗留的多物件杂糅拼盘（`composite_platter`，`reuse_policy: "exact_source_episode_only"`）严禁跨集凑数复用。
2. **做素材时即按“原子化 + 骨架可拼接”设计**：
   - **单主体原子纸件 (`atomic_cutout`)**：一张图只画一件完整器物/建筑/植物，带标准 `ground` / `top` / `sockets` 锚点，可在舞台上通过 `drawComposableAssembly` 自由组合成任意场景，杜绝“咖啡壶旁粘着三脚插头和马车”的拼盘污染。
   - **多部件可动骨架与机关 (`articulated_rig`)**：凡涉及齿轮啮合、悬垂摆动、船体+风帆+船桨、古生物触腕/羽翼/四肢、器物开合的视觉主体，按部件拆分为独立透明图层，通过 `tools/pack_papercut_asset.py` 打包为无损 `atlas.webp` + `rig.json`（`opl.autocast_assets.articulated_rig.v1`），在镜头中由 `src/kit/articulatedRig.ts` (`drawArticulatedRig`) 驱动骨骼与物理运动。
   - **1:1 锁轮廓状态叠化对 (`morph_pair`)**：高潮幕“神话表象 -> 考古真身”或“静态文物 -> 内部机关/发掘现场”制成联合包围盒对齐（`IoU >= 0.95`）的双态剪纸对。
3. **三底色 + 四姿态实看质检与公私隔离**：
   - 新素材经 `python3 tools/pack_papercut_asset.py --spec <spec.json>` 自动完成消溢色精抠（`stray_1_10 == 0`）、`cwebp -lossless -exact` 无损编码、三底色质检板（`qa/boards/<id>_qa.jpg`）与骨架四姿态拼装图（`qa/rigs/<id>_poses.jpg`），实看通过后导入单集并沉淀回公共库；创作者专属主持人纸偶与声线始终隔离于私有目录。
