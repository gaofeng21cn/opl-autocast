# 三层专名不断词与四层声学韵律门禁 SOP

## 一、四层声学韵律门禁（消除“上气不接下气”与断句卡顿）

1. **文稿意群前置门禁 (`opl_autocast_ctl.py audit-narration`)**：
   - 合成前对 `preproduction/narration.json` 执行语法与气息审计：每个逗号/句号分句控制在 `8–22` 个汉字（上限 `23` 字），严禁超过 25 字的无标点长句导致模型憋气加速，也严禁不顾语法边界的 17 字机械硬切。
   - 所有数字、年份、化学式与计量单位必须在 `tts_text` 中写为自然中文读法（如 `6,6-二溴靛蓝` 写作 `六六二溴靛蓝`，`1.4克` 写作 `一点四克`）。
2. **参考音选型与 `direction` 模式 (`voice_reference_prosody_v2`)**：
   - 参考音须为 `5–8s` 句中无喘气、基频稳定的连续干声，禁止含长停顿或深吸气片段。
   - 配置文件将 `prompt_text` 置为 `""` 并使用 `direction` 叙事风格提示，避免模型克隆参考文本的句中停顿位置。
3. **推理输入标点净化与同音字编译 (`prepare_model_text` + `breeze_homophone_compiler.py`)**：
   - 送入 Breeze TTS 2（`3.0.0`）前自动剔除 `《》“”‘’【】` 等视觉符号，将 `——`、`：`、`;` 转换为自然单逗号停顿，并将高危多音词与台湾腔易偏音词编译为精准单读音简体同音字（兼容 `<词|PINYIN>` 自动映射回退）。
4. **清辅音保护型句首吸气裁剪与恒定段间停顿 (`tts_worker.py` / `render_narration.py`)**：
   - 开启 `trim_preroll_breath: true` 切除句首吸气与底噪，同时保留清辅音起音包络；段间统一使用 `gap_seconds: 0.30` 恒定呼吸间隔与 4D/6D 声学护栏（含削波、静音、停顿底噪门禁，超限批内 Best-of-2 重采样）。

## 二、三层专名、书名号与数量词不断词门禁

1. **Breeze TTS 2 同音字编译与两轮品牌锚定层**：在 `narration.json` `tts_text` 中由 `breeze_homophone_compiler.py` 锁定高危多音字（亦支持手工 `<词|PIN1 YIN2>` 自动转写），`Dr.咩` 保留原文并经 `two_turn_anchor_pair` 两轮 48 kHz 锚点锁死读音（禁止旧 `{PIN1 YIN2}`/`{D AA1 K T ER0}` 花括号）。
2. **Whisper 词级对齐 + 20 字上限零拆词切行层 (`zero_split_guard.py`)**：
   - 将领域专名与带书名号文献（如 `《自然史》`、`《查士丁尼法典》`）注册入 `subtitle_terms.yaml`；
   - `zero_split_guard.py` 自动识别全部中文数词+量词复合词（如 `一万两千只`、`两千五百年`）并校验单行宽度 `<= 20` 个汉字（`<= 21.5` 显示单元），确保零跨行拆词、零跨轴拆词、零悬空标点。
3. **Canvas2D `Intl.Segmenter` 保护层**：在 `src/kit/overlays.ts` 中通过 `PROTECTED_ZH_TERMS` 同步锁定画布文本切行，确保单行像素宽度恒小于 `820px` 安全折行阈值。
