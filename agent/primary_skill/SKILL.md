---
name: opl-autocast
description: Universal general-science, humanities, mythology, and engineering 2.5D papercut-theatre animation agent supporting unconstrained episode durations, primary-source verification, 4-layer smooth prosody, 3-layer zero-split subtitles, neural voice alignment, and standard content-bundle delivery.
---

# OPL AutoCast — 通用科普与人文叙事动画智能体

`opl-autocast` 将跨学科通识、神话文明、世界历史、工程机械与自然科学主题转化为 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 叙事动画。

## 核心能力

1. **自由时长叙事（不受 60 秒短视频上限束缚）**：通过 [duration_profiles.json](../../contracts/duration_profiles.json) 原生支持 `short_explainer`（40–75s）、`narrative_chapter`（95–240s，去句首吸气紧凑叙事基线）与 `deep_documentary`（240–900s），单镜跨度控制在 `6.5–12.8s`，配乐通过 `mix_looped_bgm.py` 自动无缝循环与侧链闪避混音（目标 `-14.5 ± 0.6 LUFS`）。
2. **四层丝滑配音韵律架构（初稿零喘气、零断句卡顿）**：
   - **初稿文稿韵律门禁（TTS 合成前必跑）**：所有 `narration.json` 初稿必须在合成前通过 `opl_autocast_ctl.py audit-narration`（底层 `narration_text_guard.py`），强制每个自然意群分句 `<= 22` 个汉字（严禁 30–40 字长句憋气，也严禁按固定字数几何硬切词语）、零裸英文缩写/阿拉伯单位直读。
   - **零句中喘气参考音 + 纯 `direction` 声线引导**：参考音必须选用 `5–8s` 连续饱满、句中无 `>0.25s` 换气孔的干声片段，并将 `prompt_text` 置空改走纪录片叙事 `direction` 模式，彻底杜绝 VoxCPM2 将参考音的字词停顿对齐强行克隆到目标句中。
   - **`prepare_model_text` 非朗读标点净化**：送入模型前自动剥离 `《》“”‘’【】` 并把破折号 `——`、冒号 `：` 归一为自然口语逗号，同时完整保留屏幕字幕的学术书名号与引号。
   - **辅音保护型句首吸气裁剪 + 恒定 `0.30s` 段间呼吸**：启用 `trim_preroll_breath: true` 切除句首 `0.8–1.5s` 空白与吸气噪声（自动回退保护 `s/sh/x/f/h/q/c/ch/t/k/p` 清擦音与送气塞音字头），并以 `gap_seconds: 0.30` 拼接为松弛连贯的纪录片语流。
3. **三层专名、书名号与数量词零拆词硬锁（单行 `<= 20` 字）**：
   - 口播 `<词|PIN1 YIN2>` 韵律注音；
   - `zero_split_guard.py` 同时锁定领域专名表、`《书名号》` 原子词以及全部中文数词+量词复合结构（如 `一万两千只`、`两千五百年`、`三百八十公里`），并强制单行显示宽度 `<= 20` 个汉字（`< 760px`，低于画布 `820px` 安全折行阈值），从源头杜绝画布二次硬折行拆词；
   - Canvas2D `src/kit/overlays.ts` `PROTECTED_ZH_TERMS` 同步注入全集词表。
4. **万兆局域网多卡分片缓存合成与稳健渲染**：
   - 按 `sha256(model_text)` 内容寻址缓存语音干声，避免跨集/微调重复合成；在具备局域网 RTX 4090（24 GiB VRAM）时优先以 3 路 CUDA Worker 并行合成（锁死本地 0 路 MPS 竞争）；
   - `render_javascript_animation.py` 并发控制在 `<= 4` 路 Chromium Worker 并内置 3 次幂等重试门禁。
5. **标准内容包交付 (`opl.content_bundle.v1`)**：完片后经八帧九宫格多模态视觉抽检输出 `video.mp4`、`封面.jpg`、`subtitles.srt`、平台文案与精确 SHA-256 `bundle.json`。
