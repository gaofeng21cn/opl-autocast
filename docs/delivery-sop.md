# 制作与交付 SOP

1. **脚手架创建单集**：`python3 runtime/cli/opl_autocast_ctl.py scaffold-episode --output-dir ./my_ep --duration-profile narrative_chapter`
2. **循环配乐侧链混音**：`python3 runtime/cli/opl_autocast_ctl.py mix-looped-bgm --voice voice.wav --output audio.wav`
3. **字幕零断词审计**：`python3 runtime/cli/opl_autocast_ctl.py audit-zero-split --srt subtitles.srt --terms subtitle_terms.yaml`
4. **单集节奏门禁与内容包导出**：`audit-episode` 核验无 `>= 13.0s` 静态长镜后，通过 `emit-vault-bundle` 输出标准 `opl.content_bundle.v1`。
5. **封面初稿去重（`v5`）与文案卫生**：调用 `compose_episode_cover.py`（`2026-12-25-editorial-v5-diverse-4x3`）时必须传入同系列及同账号近期封面的 `avoid_cover_paths`，跨 6 版式 × 8 色板满足 `dHash >= 16/64` 且 RGB 余弦相似度 `< 0.90`；开场镜头由 `autocast_v2_rebuilder.py` 按集独立播种，避免跨集同质化模板感；封存前消除词中错逗点、重复词替换及双份免责声明。
6. **发布节奏协同**：下游分发须配合账号治理策略（白天时段、限频、跨系列打散与警告冷静期），不在单次批产后执行脉冲式集中连发。
