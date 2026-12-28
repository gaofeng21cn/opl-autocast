---
name: general-video-backends
description: Coordinate unified voice_engine 3.0.0 48 kHz narration (breeze_tts_2 zh/en + voxcpm_2 Dual-Slot warm Cantonese + polyglot_seedvc 30+ foreign & declarative sijn/qya conlang proxies) with 4D/6D cross-sentence voice continuity, pre-TTS homophone compilation, word-safe mono/bilingual SRT alignment, and looped sidechain-ducked BGM mastering.
---

# 神经语音合成、四维/六维声纹连续性与零断词混音 (`general-video-backends`)

本 Skill 负责将 `preproduction/narration.json` 初稿一次合成为声线连贯、读音准确、字幕零破词零溢出的广播级母带与精确时间轴。若需从 0→1 建立新主播棚级干声或自举方言暖引子，请配合 [general-video-voice-studio](../general-video-voice-studio/SKILL.md) 与 [VOICE_CLONING_QUICKSTART.md](../../../docs/VOICE_CLONING_QUICKSTART.md)。

## 标准五步初稿直出流水线（严禁跳步）

1. **Step 1 — 初稿词法自愈与高危多音字同音编译（`polish-narration` + `breeze_homophone_compiler.py`）**：
   - 在任何语音合成前运行：`opl_autocast_ctl.py polish-narration --narration preproduction/narration.json --terms subtitle_terms.yaml --in-place`
   - 自动基于 `jieba`（`HMM=False`）清除词中错逗点（如 `自，己`、`的，` 裂口），按词界重切超长句，自动将超长双语字幕对拆分为 `<= 35.2 / 53.0` 宽度单元的 `bilingual_cues`；送入 `breeze_tts_2 (3.0.0)` 前由 `breeze_homophone_compiler.py` 将 220+ 高危多音词编译为精准单读音简体同音字（兼容 `<词|PINYIN>` 自动映射回退），保持屏幕 `text` 与 `cues` 纯净无标签。
2. **Step 2 — 零警告严格静态准入（`audit-narration --strict-warnings`）**：
   - 运行：`opl_autocast_ctl.py audit-narration --narration preproduction/narration.json --strict-warnings`
   - 必须满足 `errors == []` 且 `warnings == []`：**零非逐字同源字幕（`cues_not_verbatim_with_text` / `subtext_not_verbatim_with_text` == 0）**、零词中逗号、零残留 `{PIN1 YIN2}` / 英文 CMU `{...}` 花括号、零“请听原声”第三方报幕套话、零平台风控违禁词。
3. **Step 3 — `:18940` 五路统一多引擎合成、双槽粤语与人造语双轨分离 + 4D/6D 守卫**：
   - **五路权威路由（`tts_daemon.py` `:18940`，`voice_engine = 3.0.0`）**：
     - 普通话 `zh`/`cmn` → `breeze_tts_2`（锁定 `cfg=1.0`，`Dr. Lin` 等双语品牌词由第 1 代干声 `two_turn_anchor_pair` / `brand_anchor_pair` 两轮同风格 48 kHz 锚点锁死读音；严禁含 `_guide`/`primer`/`anchor_v`/`cantonese_anchor` 的合成文件进入 `Slot 1` `reference_audio`）；
     - 英语 `en` → `breeze_tts_2` `cross_lingual_edit`（锁定 `cfg=4.0` + 性别匹配英文自然指令，剥离中文 `prompt_text` 防韵律串扰）；
     - 粤语 `yue` → `voxcpm_2` `nano_vllm` 双槽分离热接话（`25 steps`、`cfg=1.82`：`Slot 1` 锁第 1 代真人故事干声，`Slot 2` 挂载 `yue_prosody_primer_<host>_warm_v1.wav` + `.txt` sidecar，配合 `voice_noise_guard.py` Do-No-Harm 非退化保护）；
     - 30+ 现实外语（`ja/fr/es/ar/cy/...`）→ `polyglot_seedvc`（同性别 `Edge-TTS >= 7.4.3` / `Meta MMS-TTS` + `Seed-VC DiT` `48 kHz`，缺失运行时直接 Fail-Closed 报错）；
     - 辛达语 `sjn` / 昆雅语 `qya` 等人造语 → `polyglot_seedvc` + [conlang_proxies.json](../../../runtime/workbench/data/conlang_proxies.json) 声明式音系代理（仅对送往源 TTS 的 `spoken_proxy_text` 执行正字法转写，屏幕主/副字幕 100% 保留原始人造语拼写）。
   - **整集连续分片**：向双 RTX CUDA 节点池（各 `--workers 1 --max-batch-size 24`；严禁对 `.venv/bin/python` 调用 `Path.resolve()`）派发任务时，必须按 `voice_style_id` 与**整集连续顺序**分桶，严禁将同集相邻句交错拆分到不同 worker 进程。
   - **4D/6D 声学护栏与批内 Best-of-2**：相邻句强制核验 `f0_max_adj_jump_semitones <= 1.9st`、`max_tilt_jump_db <= 3.8 dB`、16 频带 `max_timbre_dist <= 0.32`，并叠加削波（`peak >= 0.999`）、静音（`active_rms_db < -38.0`）与停顿底噪（`p80_pause_db > -40.0`）门禁，超限批内重采样择优。
4. **Step 4 — 短句有效语音段 RMS 均衡拼接与双模式字幕行宽规整**：
   - `trim_waveform_breath_edges` 保留 `105ms / 145ms` 首尾软辅音保护垫与 `20ms` 余弦淡出；`audio_baseline.level_beat()` 对 `< 4.2s` 短子句自动采用有效语音段 RMS `-19.5 dBFS` 均衡，消除 `ebur128` 短窗门限造成的响度突变。
   - 生成 `score.json["cues"]` 与 `subtitles.srt` 前调用 `chinese_prosody_lexicon.normalize_timed_cues_within_limits`，并运行 `opl_autocast_ctl.py audit-zero-split --srt subtitles.srt --terms subtitle_terms.yaml`（单语 `<= 21.5` 单元 / 双语 `<= 36.0 + 54.0` 单元，零专名/数词量词/通用多字词跨卡拆裂，且 `len(cues) >= len(shots)`）。
5. **Step 5 — 无缝循环侧链闪避混音与谱系哈希绑定**：
   - 调用 `mix_looped_bgm.py` 将语音干声与循环配乐混音至 `-15.0 ± 0.6 LUFS`（`true_peak <= -1.5 dBFS`），校验 `mix-receipt.json` 中 `voice_sha256` 与 `score_sha256` 严格一致后进入 `paper_project.py build` 与 `24fps` 渲染。

- 制作总则：[production-policy.md](../../policies/production-policy.md)
- 0→1 声音克隆向导：[general-video-voice-studio](../general-video-voice-studio/SKILL.md) · [VOICE_CLONING_QUICKSTART.md](../../../docs/VOICE_CLONING_QUICKSTART.md)
- 剪纸技法：[02_立体剪纸剧场代码动画技法.md](../../../runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)
- 多语种配音与分段拼接：[multilingual-production.md](../../../docs/multilingual-production.md)
