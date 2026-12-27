# 多语种配音、选择性双语字幕与零溢出舞台排版规范 (`multilingual-production.md`)

本规范沉淀自 `VoxCPM2 (v2.0.3)` 与 `2.5D 立体剪纸剧场 (papercut_theatre)` 在纯英文双语版（全英文口播 + 中英双字幕）及中外语混用版（中文主讲 + 原地外语代码切换）中的实测声学与视觉工程基线，统一适用于 `opl-autocast`、`med-autocast` 与各科普制作工作台。

## 一、两种标准多语种节目形态、同语种 100% 逐字同源铁律与字幕分级

> **同语种配音与字幕 100% 逐字逐词同源红线（Fail-Closed 硬门禁）**：
> - **严禁把字幕写成“独立摘要稿”**：只要字幕行与配音属于同一语种（中文配音段的单行中文 `cues`/`caption_text`，以及纯英文或多语混用外语配音段的下行原文 `subtext`），**字幕文字必须 100% 等于 `strip_annotations(text)` 的逐字逐词完整文本**——严禁同义词改写、严禁省略前半句修饰语或过渡词、严禁将从句缩写简化、严禁用 `...` 截断尾词！
> - **超长句唯一合法处理方式是“跨多条顺序字幕切分”，绝不是删字缩写**：当一句中文配音超过单行 `21.5` 宽度单元（`<= 20` 汉字），或一句英文/拉丁/西里尔/希腊外语配音超过下行 `54.0` 宽度单元时，必须通过 `chinese_prosody_lexicon.py`（`split_zh_cues_word_safe` / `build_verbatim_bilingual_cues` / `project_verbatim_cues_onto_timings`）按语法意群与完整词界拆分为 **2～N 条连续时间窗字幕**，在 `[t0, t1]` 原声区间内无漂移顺序呈现完整原句。
> - **唯一合规豁免边界**：(1) 粤语口语节目（`language: "yue"`，按广播规范采用粤语口语配音 + 规范书面语字幕）；(2) 经显式声明 `allow_non_verbatim_cues: true` 的平台风控词库级最小同义规避（如小红书规则 #195 视频 OCR 合规词替换）；(3) 双层双语字幕的**跨语种翻译上行**（外语配音时上行中文意译行，允许精炼达意，而下行外语 `subtext` 仍须 100% 逐词忠实于外语配音 `text`）。

1. **纯外语双语字幕模式（如海外科普 UP 主风格纯英文版 `language: "en"`）**
   - **舞台视觉 100% 纯目标外语（零中英混杂锚点）**：画布舞台区（`y = 0..565`）内的全部元素——包括左上角品牌纸章（`brand.json` 使用 `overlay_text_en`，如 `"Traveling Anthropologist"`、`"Dr. Mie"`）、顶部大标题（`drawFittedStageHeading`）、圆形/胶囊视觉锚点徽标（如 `01`/`02`、`T`/`C`、`HINTS`、`CT`/`MRI`，严禁混入单字或双字中文锚点）、清单卡片与顶部文献角注——必须保持 **100% 纯目标外语**。
   - **底部胡桃木字幕台双层中英字幕（下行英文 100% 逐词对齐配音）**：双语信息仅承载于底部深胡桃木字幕台（`y = 570..720`）及导出的 `subtitles.srt`：上行主字幕（`cue.text`，`28px` 暖象牙白 `#fffdf5`，单行 `<= 36` 宽度单元 / 约 `<= 32` 汉字）呈现精准中文释义，下行副字幕（`cue.subtext`，`21px` 暖金杏色 `#f5dfa8`，单行 `<= 54` 宽度单元 / 约 `<= 92` 英文字符）**必须 100% 逐词完整呈现英文配音原句 `text`（句子过长时拆分为多条 `bilingual_cues` 连续滚动，严禁压缩删词）**。

2. **中文主讲 + 外语混用模式（面向中文受众的第一人称语码切换科普，如 `language: "zh-it"` / `"zh-en"` / 30 语语言人类学）**
   - **选择性双语字幕 + 中文段/外语段双端 100% 逐字逐词忠实**：面向母语为中文的观众时，普通中文讲解句段（`lang: "zh"`）**不配置 `subtext`**，保持清爽利落的单行 `38px` 大字号中文字幕（严格 `<= 20` 汉字 / `21.5` 宽度单元），且**所有 `cues` 拼接后必须与该段中文配音 `text` 100% 逐字一致**；**仅在主讲人切入外语示范句段**（`lang: "it"` / `"en"` / `"fr"` / `"ru"` / `"el"` 等）启用上下双层双语字幕（上行中文释义 + **下行 100% 逐词忠实于外语配音 `text` 的外语原文**）。
   - **句内分语种独立合成拼接（`segments` + `intra_gap_seconds: 0.14`）**：在 `narration.json` 的同一声段内通过 `segments` 数组拆分中文引语与外语示范句，分别指定各自语种的 `lang` 与 `direction`，由 `render_narration.py` 独立合成并按逐子段响度均衡与 `140ms` 自然气口无损拼接，输出精确 `segment_timings` 驱动单/双语字幕帧级切换。
   - **第一人称多语主讲人人设铁律（严禁“请听原声 / 先听某语”第三方报幕腔）**：由于 `VoxCPM2` 全程以 UP 主同一声纹跨语种发声，所有外语示范句在听感上均为主讲人本人信手拈来的多语表达。旁白正文（`text` / `tts_text`）、烧录字幕（`cues` / `caption_text` / `bilingual_cues`）及平台发布文案（`06_release_catalog.yaml`）**严禁使用“请听原声 / X语原声 / 母语原声 / 纪录片原声 / 先听X语怎么说”等暗示播放外部无来源录音的播音报幕措辞**（由 `narration_text_guard.py` 静态拦截），统一采用自然第一人称语码切换（如“在西班牙语里，至今保留着响亮的词首鼻音：……”、“用韩语直接读出这句话，就能体会它的仿生设计：……”，文案统一表述为“全英文主讲 + 中英双语字幕”或“中文结合X语多语主讲”）。
   - **博物馆自称微章字幕规范（`Editorial Language Micro-Badge v2`，严禁行首 `"xxx语：“……”"` 前缀）**：
     - 对齐 Netflix / BBC 纪录片多语字幕工业准则与双语语码切换视觉防闪烁规范：**严禁在 `caption_text` 或 `bilingual_cues[].text` 正文前拼接 `"阿拉伯语："`、`"葡萄牙语："` 等冒号前缀及整句外层包裹引号 `"“……”"`**（不仅冗余笨重，且极易在超宽折行时切出孤立两字 `"葡萄牙语"` 废卡）。
     - 语种元数据统一解耦至结构化字段 `lang_badge` / `Cue.langBadge`（30 语全量映射 `"中文名 · 原语自称 Endonym"`，如 `"阿拉伯语 · العربية"`、`"葡萄牙语 · Português"`、`"缅甸语 · မြန်မာ"`），由 `overlays.ts` 在底部胡桃木字幕台顶缘（`yBadge = 589px`，`22px` 高半透明古铜描边胶囊）渲染；**仅在多语混用剧集切入外语示范句时显示**，在普通中文讲解句、纯中文剧集与纯英文双语剧集中自动隐藏。
     - 拉丁字母外语副字幕 `subtext` 必须 100% 保留 `text` 原生变音符与西语倒置标点（如 `capitão`、`pão`、`¿Cómo está?`、`l'océan`），非拉丁文字（如梵天系缅/高棉/老挝/泰/天城文及阿拉伯/希伯来/日/韩文）保留学术罗马化转写或原文双轨，`narration_text_guard.py`（`inline_language_prefix_in_caption`）与 `polish-narration` 自动拦截并自愈。

## 二、`Breeze TTS 2` 跨语种声纹克隆、两轮品牌锚定与同音字编译硬规律

1. **跨语种参考隔离 + `two_turn_anchor_pair` 声学锚定锁死**：
   - 在 `tts_worker.py` 中，中文/粤语推理固定锁定 `cfg=1.0`（严禁传 `cfg>1.0`），纯英文采用 `cfg=4.0`。`Dr.咩` 等双语品牌词保留原文，由 `two_turn_anchor_pair` / `brand_anchor_pair` 两轮同风格 48 kHz 锚点对锁死发音，禁止退回单锚点覆盖或旧 `{D AA1 K T ER0}` 花括号。
   - **锁死机制**：
     1. `render_narration.py` 在 `cross_lingual_edit` 模式下保留中文 `prompt_text`，在纯英文轨下按锚点语言匹配避免中文韵律串扰；`tts_worker.py` 统一输出 `24 kHz -> 48 kHz` 高阶 `resample_poly` 重采样波形。
     2. **30+ 全语种零降级路由（`PolyglotSeedVC`）**：中文、英文与粤语走原生 `Breeze TTS 2`；其余 30+ 语种（覆盖 `LANGUAGE_BADGE_REGISTRY` 全部条目：`ar/da/de/el/grc/es/fa/fi/fr/he/hi/id/it/ja/km/ko/la/lo/ms/my/nl/no/pl/pt/ru/sa/sv/sw/th/tl/tr/vi`）由 `polyglot_seedvc.py` 自动按主播性别经 `Edge-TTS >= 7.4.3`（P0）或本地 `Meta MMS-TTS`（P1 离线自动兜底）生成母语自然韵律源音，再经本地懒加载常驻 `Seed-VC DiT`（`~1.5 GiB` VRAM，闲置 `180s` 自动卸载）迁移至当前锚点声纹并升采样至 `48 kHz PCM_16`（跳过中文标点改写与 CJK/拉丁语速启发式，保留完整 4D/6D F0/倾斜/音色/底噪护栏）。未安装 `.venv-polyglot` / `seed-vc` 的节点直接 Fail-Closed 报错，禁止静默送入 Breeze 中文朗读。
     3. 远端双卡并发合成（WS-4090 + WS-3090，各 `--workers 1 --max-batch-size 24`）必须按**整集连续分片**派发，严禁将同一集或同一幕的 `s1/s2` 奇偶交错拆分至不同 worker 进程。
2. **彻底下线英文 CMU 音素花括号（`{...}` 仅限中文带调拼音）**：
   - 实测听辨证实：`VoxCPM2` 原生 `{...}` 音素标记**仅支持小写带调汉语拼音**（如 `<还|HAI2>` → `{hai2}`、`<拓片|TA4 PIAN4>` → `{ta4}{pian4}`），传入英文 CMU ARPAbet（如 `{HH AH0 L OW1}`）会导致严重乱码吞音。`render_narration.py` 已在合成前静态拦截任何非拼音花括号注音。
3. **规避单裸词英语化、句首软辅音截切与短句响度跳变**：
   - 夹在中文句子里的孤立单个拉丁裸词会被前端默认按英语拼读；需地道发声的非英语外语词汇应携带原语种冠词或完整短语形态放入独立外语 `segment` 合成。
   - `trim_waveform_breath_edges` 统一保留 `pre_cushion_ms = 105`、`post_cushion_ms = 145` 与 `20ms` 余弦淡出；`audio_baseline.py` `level_beat()` 对 `< 4.2s` 短子句自动切换有效语音段 RMS 均衡（`-19.5 dBFS` 对应 `-16 LUFS`），消除 `ebur128` 短窗门限失稳导致的跨句音量突变。
4. **四维相邻句声纹连续性护栏（`measure_waveform_acoustics` + `score_f0_guard`）**：
   - 在全局男女声自适应基频区间基础上，同步考核全局中位数偏移（`<= 2.4st`）、**相邻句基频跳变（`f0_max_adj_jump_semitones <= 1.9st`）**、**高频/低频频谱倾斜跳变（`max_tilt_jump_db <= 3.8 dB`）**与 **16 频带声道音色包络距离（`max_timbre_dist <= 0.32`）**，超限自动多随机种子重采样择优。

## 三、舞台卡片、拉丁徽标与双层字幕零溢出几何防线

1. **拉丁品牌角标自适应拓宽（`overlays.ts` `brandMark`）**：左上品牌纸章按 `measureText` 自适应宽度（上限 `212px`，超出时在 `13–17px` 区间自动缩字），确保 `"Traveling Anthropologist"`、`"Dr. Mie"` 等英文品牌名完整容纳于纸章内且不侵入居中标题区。
2. **清单卡与胶囊签双行词界折行 + 画框内侧硬夹紧（`papercutStage.ts`）**：
   - `drawFittedChecklistCard` 与 `drawFittedPillTag` 先在单行可读字号下限（`17px`）内尝试排版；若仍超出卡片净空，自动调用 `_splitBalancedCardLines` 按空格词界（外语）或语义中点拆分为均衡双行（卡高自适应增至 `78–80px`），杜绝长外语术语穿出卡纸边界。
   - 所有卡片与胶囊水平外缘严格夹紧在舞台内衬框以内（`edgeMargin = 82`，即左缘 `>= 82px`、右缘 `<= 1198px`）；三栏并排布局中右侧栏（`x >= 970`）自动限宽 `maxCardW = 396`，防止向右溢出画框或向左压入中央主视觉。
3. **双模式零断词与自动折行门禁（`chinese_prosody_lexicon.py` + `zero_split_guard.py`）**：
   - 初稿阶段运行 `opl_autocast_ctl.py polish-narration --in-place` 自动修复双语字幕上行中文的词中错逗点，并将超长 `caption_text`/`subtext` 或 `bilingual_cues` 按词法与英文短语边界自动拆分为合规双语字幕条（`normalize_timed_cues_within_limits`）；
   - 单行中文模式维持 `<= 21.5` 宽度单元（`<= 20` 汉字）与数量词/专名/书名号/`jieba`（`HMM=False`）通用多字词零断词硬门禁；
   - 双层双语 SRT 块由 `is_bilingual_two_tier_block()` 自动识别，分别校验上行中文（`<= 36.0` 单元）与下行外语（`<= 54.0` 单元）及词法完整性，`paper_project.py package` 自动将 `score.json` 中的 `cue.subtext` 同步写入 `subtitles.srt` 第二行。
