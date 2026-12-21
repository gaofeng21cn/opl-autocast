# Prompt Guide: Bespoke Papercut & Articulated Rig Production

在分镜（`story-directing`）完成后、进入渲染（`media-production`）前，调用 `opl-autocast-assets/tools/audit_episode_fitness.py` 审计本集每一幕所需核心器物、神兽、船舰与机械机关：
1. 有高度契合的单主体原子纸件（`atomic_cutout`）或可动骨架组件（`articulated_rig`）时直接复用或通过 `drawComposableAssembly` 模块化拼接；严禁为凑复用率而使用跨时代、跨文明或带无关杂物的 `composite_platter` 拼盘素材。
2. 凡库存缺失或契合度不足的视觉主体，上不封顶按需新创：静态单器物做成纯净单主体 `atomic_cutout`；有传动、摆动、航行、振翅、触腕或开合动作的主体拆件制作为多关节 `articulated_rig`（`atlas.webp + rig.json`）；高潮幕揭示制作为 `1:1` 锁轮廓 `morph_pair`，经 `pack_papercut_asset.py` 无损抠图消溢色与三底色/四姿态实看质检后导入本集并沉淀入 `opl-autocast-assets`。
