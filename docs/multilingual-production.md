# 多语种配音、声明式人造语代理、选择性双语字幕与零溢出舞台排版规范 (`multilingual-production.md`)

本规范沉淀自统一多插件语音架构（`voice_engine = 3.0.0`：`breeze_tts_2` 普通话/英语 + `voxcpm_2` `nano_vllm` 双槽暖引子粤语 + `polyglot_seedvc` 30+ 现实外语与声明式人造语代理 `sjn`/`qya`）与 `2.5D 立体剪纸剧场 (papercut_theatre)` 在纯外语双语版及中外语混用版中的实测声学与视觉工程基线，统一适用于 `opl-autocast` 与各科普制作工作台。

> 0→1 手机录音入库、粤语暖引子自举与精灵语扩展操作步骤详见：[0→1 声音克隆快速上手指南](VOICE_CLONING_QUICKSTART.md) · [声音克隆工作室模块实施 SSOT](VOICE_STUDIO_MODULE_AND_ONBOARDING_SSOT.md)

## 一、两种标准多语种节目形态、同语种 100% 逐字同源铁律与字幕分级

> **同语种配音与字幕 100% 逐字逐词同源红线（Fail-Closed 硬门禁）**：
> - **严禁把字幕写成“独立摘要稿”**：只要字幕行与配音属于同一语种（中文配音段的单行中文 `cues`/`caption_text`，以及纯英文、多语混用外语或人造语配音段的下行原文 `subtext`），**字幕文字必须 100% 等于 `strip_annotations(text)` 的逐字逐词完整文本**——严禁同义词改写、严禁省略前半句修饰语或过渡词、严禁将从句缩写简化、严禁用 `...` 截断尾词！
> - **超长句唯一合法处理方式是“跨多条顺序字幕切分”，绝不是删字缩写**：当一句中文配音超过单行 `21.5` 宽度单元（`<= 20` 汉字），或一句英文/拉丁/西里尔/希腊/精灵语配音超过下行 `54.0` 宽度单元时，必须通过 `chinese_prosody_lexicon.py`（`split_zh_cues_word_safe` / `build_verbatim_bilingual_cues` / `project_verbatim_cues_onto_timings`）按语法意群与完整词界拆分为 **2～N 条连续时间窗字幕**，在 `[t0, t1]` 原声区间内无漂移顺序呈现完整原句。
> - **唯一合规豁免边界**：(1) 粤语口语节目（`language: "yue"`，按广播规范采用粤语口语配音 + 规范书面语字幕）；(2) 经显式声明 `allow_non_verbatim_cues: true` 的平台风控词库级最小同义规避（如小红书规则 #195 视频 OCR 合规词替换）；(3) 双层双语字幕的**跨语种翻译上行**（外语或人造语配音时上行中文意译行允许精炼达意，而下行原文 `subtext` 仍须 100% 逐词忠实于原始配音 `text` 正字法拼写）。

1. **纯外语双语字幕模式（如海外科普风格纯英文版 `language: "en"`）**
   - **舞台视觉 100% 纯目标外语（零中英混杂锚点）**：画布舞台区（`y = 0..565`）内的全部元素——包括左上角品牌纸章（`brand.json` 使用 `overlay_text_en`，如 `"Host Studio"`、`"Dr. Lin"`）、顶部大标题（`drawFittedStageHeading`）、圆形/胶囊视觉锚点徽标（如 `01`/`02`、`T`/`C`、`HINTS`、`CT`/`MRI`，严禁混入单字或双字中文锚点）、清单卡片与顶部文献角注——必须保持 **100% 纯目标外语**。
   - **底部胡桃木字幕台双层中英字幕（下行英文 100% 逐词对齐配音）**：双语信息仅承载于底部深胡桃木字幕台（`y = 570..720`）及导出的 `subtitles.srt`：上行主字幕（`cue.text`，`28px` 暖象牙白 `#fffdf5`，单行 `<= 36` 宽度单元 / 约 `<= 32` 汉字）呈现精准中文释义，下行副字幕（`cue.subtext`，`21px` 暖金杏色 `#f5dfa8`，单行 `<= 54` 宽度单元 / 约 `<= 92` 英文字符）**必须 100% 逐词完整呈现英文配音原句 `text`（句子过长时拆分为多条 `bilingual_cues` 连续滚动，严禁压缩删词）**。

2. **中文主讲 + 外语 / 人造语混用模式（面向中文受众的第一人称语码切换科普，如 `language: "zh-it"` / `"zh-sjn"` / 30+ 语语言人类学）**
   - **选择性双语字幕 + 中文段/外语段双端 100% 逐字逐词忠实**：面向母语为中文的观众时，普通中文讲解句段（`lang: "zh"`）**不配置 `subtext`**，保持清爽利落的单行 `38px` 大字号中文字幕（严格 `<= 20` 汉字 / `21.5` 宽度单元），且**所有 `cues` 拼接后必须与该段中文配音 `text` 100% 逐字一致**；**仅在主讲人切入外语或精灵语示范句段**（`lang: "it"` / `"en"` / `"fr"` / `"cy"` / `"sjn"` / `"qya"` 等）启用上下双层双语字幕（上行中文释义 + **下行 100% 逐词忠实于原始正字法 `text` 的外语/人造语原文**）。
   - **句内分语种独立合成拼接（`segments` + `intra_gap_seconds: 0.14`）**：在 `narration.json` 的同一声段内通过 `segments` 数组拆分中文引语与外语示范句，分别指定各自语种的 `lang`，由 `render_narration.py` 独立合成并按逐子段响度均衡与 `140ms` 自然气口无损拼接，输出精确 `segment_timings` 驱动单/双语字幕帧级切换。
   - **第一人称多语主讲人人设铁律（严禁“请听原声 / 先听某语”第三方报幕腔）**：由于统一语音架构全程以主播同一第 1 代干声声纹跨语种发声，所有外语与人造语示范句在听感上均为主讲人本人信手拈来的表达。旁白正文（`text` / `tts_text`）、烧录字幕（`cues` / `caption_text` / `bilingual_cues`）及平台发布文案（`06_release_catalog.yaml`）**严禁使用“请听原声 / X语原声 / 母语原声 / 纪录片原声 / 先听X语怎么说”等暗示播放外部无来源录音的播音报幕措辞**（由 `narration_text_guard.py` 静态拦截），统一采用自然第一人称语码切换。
   - **博物馆自称微章字幕规范（`Editorial Language Micro-Badge v2`，严禁行首 `"xxx语：“……”"` 前缀）**：
     - 对齐纪录片多语字幕工业准则与双语语码切换视觉防闪烁规范：**严禁在 `caption_text` 或 `bilingual_cues[].text` 正文前拼接 `"阿拉伯语："`、`"辛达语："` 等冒号前缀及整句外层包裹引号 `"“……”"`**。
     - 语种元数据统一解耦至结构化字段 `lang_badge` / `Cue.langBadge`（`LANGUAGE_BADGE_REGISTRY` 全量映射 `"中文名 · 原语自称 Endonym"`，如 `"阿拉伯语 · العربية"`、`"威尔士语 · Cymraeg"`、`"辛达语 · Sindarin"`、`"昆雅语 · Quenya"`），由 `overlays.ts` 在底部胡桃木字幕台顶缘（`yBadge = 589px`）渲染；**仅在多语混用剧集切入外语/人造语示范句时显示**。
     - 拉丁字母外语及精灵语副字幕 `subtext` 必须 100% 保留 `text` 原生变音符与原始拼写（如 `capitão`、`Fíriel`、`lhûg`、`lúmenn'`），严禁将表音代理转写文本泄漏到屏幕字幕。

## 二、五路统一语音路由、粤语双槽暖引子与声明式人造语代理（`voice_engine = 3.0.0`）

所有路线由 [tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py)（`:18940`）统一调度，各引擎运行于独立 `.venv` 显存互斥懒加载、闲置 `180s` 自动卸载（严禁对 `.venv/bin/python` 调用 `Path.resolve()`，一律用 `os.path.abspath`）：

1. **普通话（`zh` / `cmn` → `breeze_tts_2`）**：
   - 固定锁定 `cfg=1.0`，由 `breeze_homophone_compiler.py` 执行 220+ 多音词确定性同音字编译；含品牌称谓（如 `Dr. Lin`）句段使用第 1 代干声 `brand_anchor_pair` 两轮同风格 48 kHz 锚点锁死读音；严禁任何含 `_guide` / `primer` / `anchor_v` / `cantonese_anchor` 的合成文件进入 `Slot 1` (`reference_audio`)。
2. **英语（`en` → `breeze_tts_2` `cross_lingual_edit`）**：
   - 固定采用 `cfg=4.0` 与按主播性别自动匹配的英文自然指令，直接复用第 1 代中文棚级干声（无需录制英文真声），严禁混入中文 `prompt_text` 造成跨语种韵律串扰。
3. **粤语（`yue` → `voxcpm_2` `nano_vllm` 双槽分离热接话）**：
   - 采用 **Dual-Slot Warm Separation**（`25 steps`、`cfg=1.82`、`disable_direction_prefix=true`、`rolling_beat_continuation=true`、`auto_lang_continuation=true`）：`Slot 1 (reference_audio)` 永久锁死第 1 代最温暖的真人中文故事锚点（`breeze_<host>_01_storyteller*.wav`），`Slot 2 (prompt_wav_path + prompt_text)` 挂载经 `voice bootstrap-dialect` 声学暖度窗口筛选的 `yue_prosody_primer_<host>_warm_v1.wav` + `.txt` sidecar；缺失 `Slot 2` 时自动回退低 CFG 口语 `ref_only` 兜底，并由 `voice_noise_guard.py` 执行 **Do-No-Harm 非退化保护**（降噪未让停顿底噪净降 `>= 1.5 dB` 时自动退回原波形，杜绝压闷齿音）。
4. **30+ 现实外语（`ja/fr/es/ar/cy/...` → `polyglot_seedvc`）**：
   - 覆盖 `LANGUAGE_BADGE_REGISTRY` 全部非 `zh/en/yue` 现实外语：按主播性别经 `Edge-TTS >= 7.4.3`（P0）或本地 `Meta MMS-TTS`（P1 离线自动兜底）合成母语韵律源音，再经懒加载常驻 `Seed-VC DiT`（`diffusion_steps=25`、`inference_cfg_rate=0.7`、`prealign_f0=False`）迁移至主播第 1 代干声声纹并升采样至 `48 kHz PCM_16`。未安装 `.venv-polyglot` / `seed-vc` 的节点直接 Fail-Closed 报错，禁止静默退回中文朗读。
5. **声明式人造语与古语代理（`sjn` / `qya` 等 → `polyglot_seedvc` + [conlang_proxies.json](../runtime/workbench/data/conlang_proxies.json)）**：
   - 辛达语 `sjn`（`sindarin_to_welsh_v1` 6 条有序规则 → 威尔士语 `cy`：`cy-GB-NiaNeural` / `cy-GB-AledNeural` + `facebook/mms-tts-cym`）与昆雅语 `qya`（`quenya_to_finnish_v1` → 芬兰语 `fi`：`fi-FI-NooraNeural` / `fi-FI-HarriNeural` + `facebook/mms-tts-fin`）仅在送往源 TTS 前端时生成表音代理文本 `spoken_proxy_text`，屏幕主/副字幕始终保持原始人造语拼写；新增自定义人造语只需在 `conlang_proxies.json` 追加约 10 行 JSON。
6. **花括号注音下线、整集连续分片与四维相邻句声学护栏**：
   - 旧 `{PIN1 YIN2}` 与英文 CMU `{HH AH0 L OW1}` 花括号注音已全面下线；双卡 CUDA 节点（各 `--workers 1 --max-batch-size 24`）必须按整集连续分片派发；`< 4.2s` 短子句在 `audio_baseline.py` `level_beat()` 中采用有效语音段 RMS `-19.5 dBFS` 均衡，配合 `score_f0_guard` 联合考核基频中位数偏移（`<= 2.4st`）、相邻句基频跳变（`<= 1.9st`）、频谱倾斜跳变（`<= 3.8 dB`）与 16 频带音色包络距离（`<= 0.32`）。

## 三、舞台卡片、拉丁徽标与双层字幕零溢出几何防线

1. **拉丁品牌角标自适应拓宽（`overlays.ts` `brandMark`）**：左上品牌纸章按 `measureText` 自适应宽度（上限 `212px`，超出时在 `13–17px` 区间自动缩字），确保 `"Host Studio"`、`"Dr. Lin"` 等英文品牌名完整容纳于纸章内且不侵入居中标题区。
2. **清单卡与胶囊签双行词界折行 + 画框内侧硬夹紧（`papercutStage.ts`）**：
   - `drawFittedChecklistCard` 与 `drawFittedPillTag` 先在单行可读字号下限（`17px`）内尝试排版；若仍超出卡片净空，自动调用 `_splitBalancedCardLines` 按空格词界（外语）或语义中点拆分为均衡双行（卡高自适应增至 `78–80px`），杜绝长外语术语穿出卡纸边界。
   - 所有卡片与胶囊水平外缘严格夹紧在舞台内衬框以内（`edgeMargin = 82`，即左缘 `>= 82px`、右缘 `<= 1198px`）；三栏并排布局中右侧栏（`x >= 970`）自动限宽 `maxCardW = 396`，防止向右溢出画框或向左压入中央主视觉。
3. **双模式零断词与自动折行门禁（`chinese_prosody_lexicon.py` + `zero_split_guard.py`）**：
   - 初稿阶段运行 `opl_autocast_ctl.py polish-narration --in-place` 自动修复双语字幕上行中文的词中错逗点，并将超长 `caption_text`/`subtext` 或 `bilingual_cues` 按词法与外语短语边界自动拆分为合规双语字幕条（`normalize_timed_cues_within_limits`）；
   - 单行中文模式维持 `<= 21.5` 宽度单元（`<= 20` 汉字）与数量词/专名/书名号/`jieba`（`HMM=False`）通用多字词零断词硬门禁；
   - 双层双语 SRT 块由 `is_bilingual_two_tier_block()` 自动识别，分别校验上行中文（`<= 36.0` 单元）与下行外语/人造语（`<= 54.0` 单元）及词法完整性，`paper_project.py package` 自动将 `score.json` 中的 `cue.subtext` 同步写入 `subtitles.srt` 第二行。
