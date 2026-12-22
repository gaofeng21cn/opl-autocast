---
name: general-video-backends
description: Coordinate VoxCPM2 18-language narration with 4D cross-sentence voice continuity, pre-TTS Chinese polyphone & lexical anti-split polishing, word-safe mono/bilingual SRT alignment, and looped sidechain-ducked BGM mastering.
---

# 神经语音合成、四维声纹连续性与零断词混音 (`general-video-backends`)

本 Skill 负责将 `preproduction/narration.json` 初稿一次合成为声线连贯、读音准确、字幕零破词零溢出的广播级母带与精确时间轴。

## 标准五步初稿直出流水线（严禁跳步）

1. **Step 1 — 初稿词法自愈与 220+ 多音字自动注音（`polish-narration`）**：
   - 在任何语音合成前运行：`opl_autocast_ctl.py polish-narration --narration preproduction/narration.json --terms subtitle_terms.yaml --in-place`
   - 自动基于 `jieba`（`HMM=False`）清除词中错逗点（如 `自，己`、`的，` 裂口），按词界重切超长句，自动将超长双语字幕对拆分为 `<= 35.2 / 53.0` 宽度单元的 `bilingual_cues`，并在 `tts_text` 注入/规范化 220+ 高危多音字与轻声标签（如 `<龟兹|QIU1 CI2>`、`<作坊|ZUO1 FANG5>`、`<拓片|TA4 PIAN4>`）。
2. **Step 2 — 零警告严格静态准入（`audit-narration --strict-warnings`）**：
   - 运行：`opl_autocast_ctl.py audit-narration --narration preproduction/narration.json --strict-warnings`
   - 必须满足 `errors == []` 且 `warnings == []`：**零非逐字同源字幕（`cues_not_verbatim_with_text` / `subtext_not_verbatim_with_text` == 0，中文 `cues` 与外语下行 `subtext` 必须 100% 逐字逐词忠实于配音 `text`，长句拆多条、绝不缩写改写）**、零未标高危多音字、零词中逗号、零英文 CMU `{...}` 花括号（`VoxCPM2` 原生 `{...}` 仅支持小写带调汉语拼音）、零“请听原声”第三方报幕套话、零平台风控违禁词。
3. **Step 3 — 同语种 `ref_continuation` 锚定 + 整集连续多卡合成 + 4D 跨句连续性护栏**：
   - **纯外语剧集（`papercut_theatre_en`）**：绑定作者同声纹英文锚点 `voice_anchor_en_v1.wav` 与英文 `prompt_text`（自动剥离中文 `prompt_text`；`voxcpm_worker.py` 自动补齐拉丁 `prompt_text` 尾部空格 `" "` 防止词首粘连吞音）。
   - **多语混用外语子段**：自动启用 `auto_lang_continuation`，以同语种首句合格 `merge_prompt_cache` 锁定后续同语种句段共鸣与语速。
   - **整集连续分片**：向多节点 CUDA GPU 池派发任务时，必须按 `voice_style_id` 与**整集连续顺序**分桶，严禁将同集相邻句交错拆分到不同 worker 进程。
   - **4D `score_f0_guard` 重采样择优**：相邻句强制核验 `f0_max_adj_jump_semitones <= 1.9st`、`max_tilt_jump_db <= 3.8 dB`、16 频带 `max_timbre_dist <= 0.32`（`f0_max_retries: 4`）。
4. **Step 4 — 短句有效语音段 RMS 均衡拼接与双模式字幕行宽规整**：
   - `trim_waveform_breath_edges` 保留 `105ms / 145ms` 首尾软辅音保护垫与 `20ms` 余弦淡出；`audio_baseline.level_beat()` 对 `< 4.2s` 短子句自动采用有效语音段 RMS `-19.5 dBFS` 均衡，消除 `ebur128` 短窗门限造成的响度突变。
   - 生成 `score.json["cues"]` 与 `subtitles.srt` 前调用 `chinese_prosody_lexicon.normalize_timed_cues_within_limits`，并运行 `opl_autocast_ctl.py audit-zero-split --srt subtitles.srt --terms subtitle_terms.yaml`（单语 `<= 21.5` 单元 / 双语 `<= 36.0 + 54.0` 单元，零专名/数词量词/通用多字词跨卡拆裂，且 `len(cues) >= len(shots)`）。
5. **Step 5 — 无缝循环侧链闪避混音与谱系哈希绑定**：
   - 调用 `mix_looped_bgm.py` 将语音干声与循环配乐混音至 `-15.0 ± 0.6 LUFS`（`true_peak <= -1.5 dBFS`），校验 `mix-receipt.json` 中 `voice_sha256` 与 `score_sha256` 严格一致后进入 `paper_project.py build` 与 `24fps` 渲染。

- 制作总则：[production-policy.md](../../policies/production-policy.md)
- 剪纸技法：[02_立体剪纸剧场代码动画技法.md](../../../runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)
- 多语种配音与分段拼接：[multilingual-production.md](../../../docs/multilingual-production.md)
