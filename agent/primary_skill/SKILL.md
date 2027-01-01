---
name: opl-autocast
description: Universal general-science, humanities, mythology, and engineering 2.5D papercut-theatre animation agent supporting unconstrained episode durations, primary-source verification, AutoCast v2 theatrical storyboarding, 4D cross-sentence voice continuity, 220+ polyphone & jieba lexical zero-split guards, and standard content-bundle delivery.
---

# OPL AutoCast — 通用科普与人文叙事动画智能体

`opl-autocast` 将跨学科通识、神话文明、世界历史、工程机械与自然科学主题转化为 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 叙事动画。

## 核心能力与初稿一次成片防线

1. **自由时长叙事与前置戏剧分镜契约（`autocast_storyboard/v2`）**：
   - 通过 [duration_profiles.json](../../contracts/duration_profiles.json) 原生支持 `short_explainer`（40–75s）、`narrative_chapter`（95–240s）与 `deep_documentary`（240–900s），单镜跨度控制在 `6.5–12.8s`（`< 13.0s` 硬上限）。
   - 编写 TypeScript 镜头前必须产出 `preproduction/storyboard.json`（含逐镜 `silent_read` 去字静音可见物理事件、`visual_mechanism`、`camera_mode` 与 `host_blocking`），以 10 套物理纸艺机关（`theatreDirector.ts`）为下限、自由程序化 Canvas2D 机关（`freeform_canvas:*`）为无上限探索空间，由 `anti_ppt_gate.py` 闭环拦截三栏 PPT 退化并计算实测 50 分制动态视觉报告（`qa/visual_review_report.json`）。
2. **初稿文稿词法自愈、同语种字幕 100% 逐字同源与 220+ 多音字硬门禁（TTS 合成前必跑两步）**：
   - **同语种配音字幕 100% 逐字逐词同源铁律**：编写 `narration.json` 时严禁手写与配音 `text` 措辞不一致的“摘要式/改写式字幕”！中文配音段 `cues` 必须 100% 逐字等于 `strip_annotations(text)`，英文及拉丁/西里尔/希腊外语配音段下行 `subtext` 必须 100% 逐词等于外语配音 `text`（长句一律拆成多条顺序字幕，严禁删字缩写或 `...` 截断；锁定音频的历史工程通过 `polish-narration --preserve-spoken-text` / `project_verbatim_cues_onto_timings` 零漂移重投影）。
   - **Step 1 自动润色自愈**：初稿写出后立即执行 `opl_autocast_ctl.py polish-narration --narration preproduction/narration.json --terms subtitle_terms.yaml --in-place`（底层 `chinese_prosody_lexicon.py` 与 `mandarin_pronunciation_ssot.json`），自动基于 `jieba`（`HMM=False`）+ 领域复合词表（含 `意为/称为/名为/译为` 等跨字边界保护）清除词中误插逗点（如 `自，己`、`的，` 裂口），自愈意外叠词错漏（如 `全身全身`、`甲胎蛋白甲胎蛋白`），按词界重切超长从句，自动折行超长中英双语字幕对（`<= 35.2 / 53.0` 宽度单元），并在 `tts_text` 中自动注入/纠偏高危多音字与语境多音结构（如 `<长没长|ZHANG3 MEI2 ZHANG3>`、`<干不干|GAN1 BU4 GAN1>`、`<结不结实|JIE1 BU4 JIE1 SHI2>`、`<调去年|...>`、`<龟兹|QIU1 CI2>`、`<拓片|TA4 PIAN4>`），同时保持屏幕 `text` 与 `cues` 纯净无注音标记。
   - **Step 2 零警告严格准入**：合成前必须通过 `opl_autocast_ctl.py audit-narration --narration preproduction/narration.json --strict-warnings`（**0 errors, 0 warnings**），同时拦截未标注高危多音字、显式注音静默丢弃（`silent_polyphone_annotation_drop`）、意外叠词错漏（`duplicate_word_stutter`）、词中破词逗号、第三方录音报幕套话（`请听原声` / `先听某语`，强制第一人称多语主讲人语码切换）、裸英文缩写及平台风控违禁措辞。
3. **四维跨句声线连续性与多语种同声纹锚定（根治英文/外语跨句变声与吞词）**：
   - **五路统一多语种与人造语同声纹架构（`voice_engine = 3.0.0`）**：新主播通过 `opl_autocast_ctl.py voice`（及专业技能 [general-video-voice-studio](../professional_skills/general-video-voice-studio/SKILL.md)、[VOICE_CLONING_QUICKSTART.md](../../docs/VOICE_CLONING_QUICKSTART.md)）仅需入库 4 段第 1 代 48 kHz 中文棚级干声（严禁含 `_guide`/`primer`/`anchor_v`/`cantonese_anchor` 的合成文件污染 `Slot 1` `reference_audio`）即可自动路由：① 普通话 `zh` → `breeze_tts_2`（`cfg=1.0` + 确定性同音字编译 + `brand_anchor_pair` 两轮锚定）；② 英语 `en` → `breeze_tts_2` `cross_lingual_edit`（`cfg=4.0` + 性别匹配英文自然指令，剥离中文 `prompt_text` 防串扰）；③ 粤语 `yue` → `voxcpm_2` `nano_vllm` 双槽分离暖引子（`Slot 1` 锁第 1 代故事干声，`Slot 2` 挂载 `yue_prosody_primer_<host>_warm_v1.wav` + `.txt` sidecar）；④ 30+ 现实外语 → `polyglot_seedvc`（`Edge-TTS >= 7.4.3` / `Meta MMS-TTS` + `Seed-VC DiT` `48 kHz`）；⑤ 辛达语 `sjn` / 昆雅语 `qya` 等人造语 → `conlang_proxies.json` 声明式音系代理（仅转写 `spoken_proxy_text` 送源 TTS，屏幕字幕 100% 保留原始人造语正字法拼写）。旧 `{...}` 花括号与英文 CMU 音素已全面退役。
   - **4D 相邻句声学护栏（`score_f0_guard`）**：逐句联合考核基频中位数偏移（`<= 2.4st`）、**相邻句基频跳变（`f0_max_adj_jump_semitones <= 1.9st`）**、**高低频频谱倾斜跳变（`max_tilt_jump_db <= 3.8 dB`）**与 **16 频带声道音色距离（`max_timbre_dist <= 0.32`）**，超限自动换种重采样择优。
   - **整集连续分片 + 短句有效语音 RMS 均衡**：多卡/多进程 GPU 并发必须按**整集连续分片**派发（严禁将同集相邻句奇偶交错拆至不同 worker）；`< 4.2s` 短子句在 `audio_baseline.py` 中自动切换有效语音段 RMS 均衡（`-19.5 dBFS`），消除 `ebur128` 短窗门限失稳造成的相邻句响度跳变，最终与循环 BGM 侧链闪避混音至 `-15.0 ± 0.6 LUFS`。
4. **四层词法防断词与双模式行宽硬门禁（`zero_split_guard.py` + `subtitle_engine 2.7.0`）**：
   - 同时锁定领域专名表、`《书名号》`、中圆点译名（`路易·巴斯德`）、全部中文数词+量词复合结构（`一万两千只`、`三分之一`）及 `jieba` 通用多字词边界（零 `发/明`、`古罗/马` 跨卡或折行拆词）；
   - `normalize_timed_cues_within_limits` 与 `audit-zero-split` 严格执行单语中文单行 `<= 21.5` 宽度单元（`<= 20` 汉字）、双层双语字幕上行中文 `<= 36.0` 单元 / 下行外语 `<= 54.0` 单元。
   - **三触点循证文献标化架构（`subtitle_engine 2.7.0` + `stage_engine 2.7.0`）**：对临床指南、顶刊 RCT 与医学 AI 方法学等 `evidence_policy: "required"` 题材（及 `"optional"` 深度原典考据集），在 `source-plan` 锁定 `2–4` 条无外链紧凑温哥华文献 `references[]`；在 `story-directing` 保持配音口播与主字幕 100% 自然逐字同源（严禁把文献编号念进语音），于实质论据段（`B02..Bn-1`，留白 `B01` 开场黄金 3 秒）挂载单行 `evidence_ref`（`<= 48` 字，经 Rule #195 视频 OCR 风控审计，自动渲染为底栏 `y = 606` 黄铜循证微铭牌），片尾镜 `shots[-1]` 自动编排 `drawEvidenceDossierCard` 2.5D 桌面文献档案卡，并在平台文案声明上方附无外链 `参考文献：`。
5. **标准内容包交付 (`opl.content_bundle.v1`)**：完片后经实测 50 分制动态与八帧底栏像素完整性核验（`blank_strip_violations == 0`）及全表层风控 OCR 门禁，输出 `video.mp4`、`封面.jpg`、`subtitles.srt`、平台文案与精确 SHA-256 `bundle.json`。
6. **两级视觉模式自动推荐与多引擎 v3 语义路由**：`source-plan` 按选题信息密度主动推荐 `pure_papercut`（默认纯剪纸、`autocast_storyboard/v2`）、`hybrid_70_30`（70% 剪纸 + 30% 机制新引擎、`autocast_storyboard/v3`）或 `pure_editorial_multi`（纯新引擎信息杂志/动力学/3D 组合）并锁定 `theme_preset` / `chrome_preset`；`story-directing` 在 v3 模式下仅需标语义 `visual_kind`（`papercut_story` / `3d_cutaway` / `math_dynamics` / `editorial_infographic` / `editorial_route_map`），由 `director_routing.json` + 集群能力并集自动选引擎；`media-production` 在 `preproduction/scenes/*.py|*.mjs` 编写沙箱化单集脚本并经 `render_hybrid_episode.py` + `stage_chrome.mjs` 统一分层合成，详见 [MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md](../../docs/MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md)。
