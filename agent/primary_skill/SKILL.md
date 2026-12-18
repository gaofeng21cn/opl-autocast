---
name: opl-autocast
description: Universal general-science, humanities, mythology, and engineering 2.5D papercut-theatre animation agent supporting unconstrained episode durations, primary-source verification, 3-layer zero-split subtitles, neural voice alignment, and standard content-bundle delivery.
---

# OPL AutoCast — 通用科普与人文叙事动画智能体

`opl-autocast` 将跨学科通识、神话文明、世界历史、工程机械与自然科学主题转化为 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 叙事动画。

## 核心能力

1. **自由时长叙事（不受 60 秒短视频上限束缚）**：通过 [duration_profiles.json](../../contracts/duration_profiles.json) 原生支持 `short_explainer`（40–75s）、`narrative_chapter`（105–240s）与 `deep_documentary`（240–900s），单镜跨度控制在 `6.5–12.8s`，配乐通过 `mix_looped_bgm.py` 自动无缝循环与侧链闪避混音。
2. **2.5D 立体剪纸剧场统一工艺**：基于确定性时间寻址 HTML5 Canvas2D（`window.__seek(t_seconds)`）、`measureText` 自适应防截断排版、`drawTopScholarlyNote` 右上角原典微注与 1:1 锁轮廓叠化，配套 `opl-autocast-assets` 无损透明剪纸资产包。
3. **三层专名与书名号不断词硬锁**：口播 `<词|PIN1 YIN2>` 韵律注音、`zero_split_guard.py` 字幕词组与书名号原子保护、以及画布 `PROTECTED_ZH_TERMS` 同步锁定。
4. **标准内容包交付 (`opl.content_bundle.v1`)**：完片后经 50 分制多模态终审输出 `video.mp4`、`封面.jpg`、`subtitles.srt`、平台文案与精确 SHA-256 `bundle.json`。
