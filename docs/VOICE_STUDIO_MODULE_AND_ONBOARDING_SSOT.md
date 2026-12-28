# 声音克隆工作室模块、全语种/人造语路由与 0→1 向导实施 SSOT

- **文档编号**：`opl.voice_studio_module_and_onboarding_ssot`
- **状态**：`approved_for_implementation`（Rev 1.0 · `2026-12-28`）
- **适用仓库**：`opl-autocast`（唯一核心引擎；不含任何私有品牌、IP 或硬编码本机路径）
- **目标**：在不立刻拆仓的前提下，将「手机录音 → AI 去噪 → 第 1 代棚级锚点入库验收 → 普通话 / 英语 / 粤语 / 30+ 现实外语 / 精灵语等人造语全自动路由 → 盲听试听」收敛为 **`runtime/voice_studio/` 低耦合独立子包 + CLI 向导 + Agent 交互 Skill + 0→1 快速指引**，并预留未来零摩擦抽离为独立仓库的架构边界。

> 关联现有文档：[安装与环境准备](installation.md) · [多语种配音与选择性双语字幕规范](multilingual-production.md) · [TTS 并发与性能压测经验手册](TTS_CONCURRENCY_AND_PERF_PLAYBOOK.md) · [Breeze TTS 2 运行布局说明](../runtime/workbench/backends/breeze_tts_2/README.md)

---

## 1. 架构决策（ADR）：Modular Monolith 优先，严边界预留拆仓

### 1.1 为什么现阶段不立刻拆出独立仓库

1. **当前唯一真实消费方只有 `opl-autocast`**：生态内其他文档/幻灯片/个人数字分身工具尚无长文配音管线代码，提前拆仓属于过度抽象。
2. **与字幕、韵律、多音字与合规强联动**：中文破词逗号修复、多音字注音、双层字幕零断词切分及停顿分级均与 TTS 输出紧耦合；此时强行拆仓会把一次修复放大为三仓联动 PR、三套 CI 与三份节点热同步版本锁。
3. **复用既有 `:18940` 守护进程与热同步机制**：留在 `opl-autocast` 内可直接复用 [tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py) 与现有插件注册表 [tts_engine_plugins.py](../runtime/workbench/scripts/tts_engine_plugins.py)，零额外运维负担。

### 1.2 单向依赖架构边界（为未来抽离保留干净接口）

- `runtime/voice_studio/` **严格单向无反向依赖**：严禁导入 `paper_theatre`、`opl-renderd`、`compose_episode_cover`、`anti_ppt_gate`、`storyboard`、`render_hybrid_episode` 或任何视觉/封面/分镜模块（由离线 AST 静态测试强制守卫）。
- **对外契约保持极简**：外部仅通过「作者声纹档案 `voice_profile` + 人造语代理注册表 `conlang_proxies` + 守护进程/合成入口 `synthesize`」交互。
- **远端平铺热同步向后兼容**：保留 `runtime/workbench/scripts/` 全部既有模块导入路径；远端 GPU 节点平铺运行时（仅同步 `_SYNC_FILES` 脚本文件、不含 `runtime/voice_studio/` 目录树）必须零报错运行。

### 1.3 未来拆仓为独立项目（如 `opl-voice`）的 3 条客观触发条件

满足以下**任意一条**时，可将 `runtime/voice_studio/` 连同 `tts_daemon.py` / `tts_engine_plugins.py` / `polyglot_seedvc.py` / `voice_noise_guard.py` 平滑抽离为独立仓库，`opl-autocast` 退化为其 1 号调用方：

1. **出现第 2 个真实落地消费项目**（例如有声书、演示讲演或语音播报类应用真正接入长文配音流水线）；
2. **需要面向外部创作者独立分发**轻量「全语种声纹克隆工作台 / CLI / MCP」，而不希望捆绑 Node / Skia / 剪纸动画与 Rust 渲染栈；
3. **核心声学参数、多引擎插件协议与人造语代理格式连续数周收敛稳定**，不再与字幕/分镜高频联动修改。

---

## 2. 全链路声音克隆与多语言/方言/人造语定稿技术基线

### 2.1 五路统一能力矩阵

所有路线均由 [tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py)（`:18940`）统一调度，各引擎运行于独立隔离 `.venv` 中，显存互斥按需懒加载、闲置 `180s` 自动卸载；严禁对 `.venv/bin/python` 软链调用 `Path.resolve()`（必须使用 `os.path.abspath` 保留 `pyvenv.cfg`）。

| 环节 / 语种 | 主引擎 / 路由 | 核心锁定参数与策略 | 锚点 / 输入要求 | 关键护栏 |
| :--- | :--- | :--- | :--- | :--- |
| **0→1 原料制备** | `ffmpeg` + `DeepFilterNet3` | 手机无损录音 → `48 kHz` 单声道 `PCM_16` + `highpass=f=80` → `DeepFilterNet3` 去噪 | 推荐 4 条 6–10s 中文原声：`01_storyteller_brand`、`02_explainer_clean`、`03_standup_brand`、`04_dialogue_brand` | 见 2.2 节硬声学门禁；严禁递归使用合成音作为 `Slot 1` |
| **普通话 (`zh` / `cmn`)** | `breeze_tts_2` | `cfg=1.0`、`PRESET_TIGHT` / `PRESET_MID`、确定性同音字编译、两轮 `brand_anchor_pair` 品牌锚定、Best-of-2 重抽、`resample_poly` `48 kHz PCM_16` | 第 1 代真人中文棚级干声（`Slot 1`） | 4D/6D F0、频谱斜率、16 频带音色、削波/静音/停顿嘶声护栏 |
| **英语 (`en`)** | `breeze_tts_2` (`cross_lingual_edit`) | `cfg=4.0`、按主播性别自动匹配英文自然指令（无需录制英文真声） | 直接复用第 1 代中文棚级干声（`Slot 1`） | 严禁混入中文 `prompt_text` 跨语种串扰；保持 `48 kHz` 输出 |
| **粤语 (`yue`) 及可扩展方言** | `voxcpm_2` (`nano_vllm`) | **双槽分离热接话（Dual-Slot Warm Separation）**：`25 steps`、`cfg=1.82`、`disable_direction_prefix=true`、`rolling_beat_continuation=true`、`auto_lang_continuation=true` | `Slot 1 (reference_audio)` 永久锁死第 1 代最温暖的真人故事锚点（`breeze_*_01_storyteller*.wav`）；`Slot 2 (prompt_wav_path + prompt_text)` 挂载经声学门禁筛选的暖中音韵律引子（`yue_prosody_primer_<host>_warm_v1.wav` + `.txt` sidecar） | 无 `Slot 2` 时自动回落低 CFG 口语化 `ref_only` 兜底；配合 [voice_noise_guard.py](../runtime/workbench/scripts/voice_noise_guard.py) **Do-No-Harm 非退化保护**（降噪未让停顿底噪下降 `>= 1.5 dB` 时自动退回原音，防压闷齿音） |
| **30+ 现实外语 (`ja/fr/es/ar/...`)** | `polyglot_seedvc` | P0 `Edge-TTS >= 7.4.3` 同性别母语源音；P1 本地 `Meta MMS-TTS` 离线自动兜底 → 常驻懒加载 `Seed-VC DiT` 换声：`diffusion_steps=25`、`inference_cfg_rate=0.7`、`prealign_f0=False`（保全 Whisper 语义特征）、`48 kHz PCM_16` | 直接复用主播第 1 代棚级干声作为目标音色参考 | 闲置 `180s` 自动卸载释放显存；未安装运行时的节点 Fail-Closed 报错，严禁静默落回 Breeze 中文朗读 |
| **人造语 / 古语 (`sjn`/`qya` 等)** | `polyglot_seedvc` + **声明式音系代理** | 音系亲妈代理（Phonetic Proxy）+ 有序正字法转写规则 + 同性别 `Edge-TTS`/`MMS` + `Seed-VC DiT` `48 kHz`；建议纯原速 `rate=0%`、`gap=0.34–0.36s` | 复用主播第 1 代棚级干声；如辛达语 `sjn` → 威尔士语 `cy`（`cy-GB-NiaNeural` / `cy-GB-AledNeural`），昆雅语 `qya` → 芬兰语 `fi`（`fi-FI-NooraNeural` / `fi-FI-HarriNeural`） | **屏幕主/副字幕必须严格保留人造语原始正字法**，仅将表音转写文本 `spoken_proxy_text` 送给源语种 TTS 前端 |

> 硬件并发默认基线：CUDA 主力节点锁定 `--workers 1 --max-batch-size 24`（纯 `bfloat16 + attn_implementation="sdpa"` + 参考音频 Token LRU 缓存；严禁在共享守护进程启用 `BatchDepthDecoder` 避免 `codebooks_head` 转为 `fp32` 后破坏 `cfg=1.0` 推理）；Apple Silicon MPS 节点作为 P1 溢出/离线兜底锁定 `--workers 1 --max-batch-size 8`。

### 2.2 第一代棚级干声入库硬声学门禁（`audit_anchor_wav`）

| 指标 | 硬门槛 / 推荐目标 | 判定级别 | 未通过时的用户指引 |
| :--- | :--- | :--- | :--- |
| 格式与采样率 | `48000 Hz`、单声道、`PCM_16` | 硬门禁（fail） | 使用 `ffmpeg` 重采样转码 |
| 有效时长 `duration_sec` | `5.0 <= duration_sec <= 12.0`（推荐 6–10s） | 硬门禁（fail） | 过短音色特征不足；过长易混入喘气，请重录或裁切至句间静音谷底 |
| 停顿底噪 `p10_floor_db` | `<= -63.0 dBFS` 绿灯；`-63.0～-60.0 dBFS` 警告；`> -60.0 dBFS` 失败 | 硬门禁（fail/warn） | 关空调/风扇，确认 `DeepFilterNet3` 已执行或换更安静房间重录 |
| 活跃人声电平 `p90_speech_db` | `>= -18.0 dBFS` 绿灯；`-28.0～-18.0 dBFS` 警告（兼容未归一化 iPhone 原声）；`< -28.0 dBFS` 失败 | 硬门禁（fail/warn） | 手机距嘴约 15–20 cm 斜 45° 收音，避免过轻导致后期放大底噪 |
| 干声信噪比 `snr_db` | `>= 38.0 dB` 绿灯；`35.0 <= snr_db < 38.0` 警告；`< 35.0` 失败 | 硬门禁（fail/warn） | 检查房间混响与环境噪音并重录 |
| 齿音保真度 `sibilance_retention_6_12k` | 对比去噪前原始 48 kHz：`>= 90%`（推荐 `>= 100%`） | 提供 `raw_wav_path` 时核验（warn/fail） | 防止过度降噪造成“闷罐音” |
| 削波控制 | `clipping_samples == 0` 且 `peak_dbfs <= -0.5 dBFS` | 硬门禁（fail） | 拉远麦克风距离或降低输入增益重录 |
| 防污染红线 | 文件名严禁含 `_guide`、`primer`、`anchor_v`、`cantonese_anchor`，溯源必须标记 `gen1_human_recording` | 硬门禁（fail） | 严禁将合成音频或跨引擎输出放入 `Slot 1` (`reference_audio`) |

---

## 3. 目标目录布局

实施完成后，新增/调整文件边界如下（反引号标注待新增文件，链接标注已存在文件）：

- `runtime/voice_studio/`（新增，低耦合独立子包，零视觉/动画反向依赖）
  - `__init__.py`
  - `script_cards.py`
  - `ingest.py`
  - `dialect_bootstrap.py`
  - `audition.py`
  - `conlang.py`
- `runtime/workbench/data/conlang_proxies.json`（新增，声明式人造语/古语音系代理表）
- [runtime/workbench/scripts/polyglot_seedvc.py](../runtime/workbench/scripts/polyglot_seedvc.py)（补充 `cy` 威尔士语映射 + 接入人造语代理与平铺容错）
- [runtime/workbench/scripts/chinese_prosody_lexicon.py](../runtime/workbench/scripts/chinese_prosody_lexicon.py)（在 `LANGUAGE_BADGE_REGISTRY` 补充 `cy` / `sjn` / `qya`）
- [runtime/workbench/scripts/tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py)（核查 `_SYNC_FILES` 并在 `/healthz` 兼容声明人造语代理能力）
- [runtime/workbench/scripts/configure_voice.py](../runtime/workbench/scripts/configure_voice.py)（兼容升级 `voice_engine: "3.0.0"` 与 `Slot 1` 防合成污染校验）
- [runtime/cli/opl_autocast_ctl.py](../runtime/cli/opl_autocast_ctl.py)（新增 `voice` 向导子命令组）
- `docs/VOICE_CLONING_QUICKSTART.md`（新增，面向创作者的 0→1 中文完整教程）
- `agent/professional_skills/general-video-voice-studio/SKILL.md`（新增，交互式声音克隆向导 Skill）
- `tests/test_voice_studio_onboarding.py`、`tests/test_conlang_proxy_and_routing.py`、`tests/test_voice_studio_boundary.py`（新增，全量离线无 GPU 单测）

---

## 4. 五个可执行工作包（WP1–WP5）详细规格

### WP1：`runtime/voice_studio/` 独立核心子包

所有纯分析/配置模块（`script_cards.py`、`conlang.py`、`audit_anchor_wav`、`score_dialect_primer_candidate` 的纯 `numpy`/`wave` 路径）必须在**无 PyTorch、无 CUDA、无 DeepFilterNet、无网络**的 CI 环境下正常导入与单测。

1. **`runtime/voice_studio/__init__.py`**
   - 仅导出核心公共符号与子包说明，不在模块顶层导入重型依赖（`torch`、`soundfile`、`librosa`）。

2. **`runtime/voice_studio/script_cards.py`**
   - 函数签名：
     ```python
     def generate_recording_script_card(
         host_id: str,
         display_name: str,
         *,
         brand_name: str | None = None,
         gender: str = "female",
         include_dialects: bool = True,
     ) -> dict[str, Any]
     ```
   - 返回结构化字典（含 `host_id`、`display_name`、`brand_name`、`gender`、`device_checklist`、`environment_checklist`、`takes`、`markdown`）：
     - `takes` 固定给出 4 条标准 `6–10s` 中文录稿（对应 `01_storyteller_brand`、`02_explainer_clean`、`03_standup_brand`、`04_dialogue_brand`），若提供 `brand_name` 自动嵌入 `01`/`03`/`04`，未提供时使用 `display_name`；
     - `device_checklist` 覆盖 iPhone 语音备忘录“音频质量 → 无损”、关闭背景降噪干扰、口麦距离 15–20 cm 斜 45°、每段前后留 0.5s 静默；
     - `include_dialects=True` 时补充一段说明：英语、粤语（Slot-2 自动自举）、30+ 外语及精灵语**无需额外录制真人外语/方言素材**；
     - 提供 `render_script_card_markdown(card: dict[str, Any]) -> str` 便于 CLI 直接写出可读卡片。

3. **`runtime/voice_studio/ingest.py`**
   - `audit_anchor_wav(wav_path: str | Path, raw_wav_path: str | Path | None = None) -> dict[str, Any]`
     - 纯 `wave` + `numpy` 实现（读取 `PCM_16` WAV；必要时支持 `soundfile` 回退），不得在导入阶段依赖 `torch`；
     - 返回：`path`、`sample_rate`、`channels`、`sample_width_bytes`、`duration_sec`、`p10_floor_db`、`p90_speech_db`、`snr_db`、`peak_dbfs`、`clipping_samples`、`sibilance_retention_6_12k`（当 `raw_wav_path` 提供时计算 `6–12 kHz` 能量比）、`passed`、`warnings`、`failures`、`suggestions`、`forbidden_synthetic_name`；
     - 严格执行 2.2 节全部阈值与防污染命名拦截。
   - `denoise_with_deepfilternet3(input_wav: str | Path, output_wav: str | Path, *, df_bin: str | None = None, df_python: str | None = None, ffmpeg_bin: str | None = None) -> dict[str, Any]`
     - 先用 `ffmpeg` 将任意 `.m4a` / `.wav` / `.flac` / `.mp3` 转为临时 `48 kHz` 单声道 `PCM_16` + `highpass=f=80`（所有 `subprocess.run` 必须设置 `timeout` 并并发排空输出）；
     - 再按优先级探测 `DeepFilterNet3`：`df_bin` 参数 → 环境变量 `OPL_DEEPFILTER_BIN` → `shutil.which("deepFilter")` → `df_python` / 当前解释器 `import df.enhance` API；
     - 未找到时抛出 `RuntimeError`，错误信息包含清晰的 `DeepFilterNet3` 安装指引与显式跳过开关 `--denoiser none`；严禁静默伪造去噪结果。
     - 原子落盘至 `output_wav`（同目录临时文件 + `fsync` + `os.replace`）。
   - `ingest_host_recordings(input_dir, output_dir, host_id, display_name, gender, *, brand_name=None, denoiser="deepfilternet3", transcripts=None, author_yaml_path=None, dry_run=False) -> dict[str, Any]`
     - 扫描 `input_dir` 内的 `.m4a` / `.wav` / `.flac` / `.mp3`（按槽位前缀 `01_`..`04_` 优先匹配，否则按字典序取前 4 条）；
     - `denoiser="deepfilternet3"` 时执行去噪 + 对比原声齿音保留率；`denoiser="none"` 时仅执行 `ffmpeg` `48 kHz` 单声道 + `highpass=f=80` 并显式记录 `denoiser: "none"`；
     - 逐条跑 `audit_anchor_wav`，校验 `Slot 1` 严禁命中合成文件名；
     - 非 `dry_run` 时原子写入 `breeze_<host_id>_01_storyteller_brand.wav`..`04_dialogue_brand.wav` + 同名 `.txt` + `anchor_manifest.json`（记录 `provenance: "gen1_human_recording"`、`denoiser`、声学指标与 SHA-256 校验）；
     - 若传入 `author_yaml_path`，以**非破坏、向前兼容**方式创建或更新 `voice` 段落（保留 YAML 中全部未知字段与既有 `visual_identity`/`persona` 配置，写入 `voice_engine: "3.0.0"`、`gender`、`reference_audio`、`prompt_wav_path`、`prompt_text`、`brand_anchor_pair`）。

4. **`runtime/voice_studio/dialect_bootstrap.py`**
   - `score_dialect_primer_candidate(wav_path, *, expected_text="", target_gender="female", ref_anchor_path=None, transcribe_fn=None) -> dict[str, Any]`
     - 基于 `numpy` FFT/自相关或可选 `librosa` 计算：`f0_med_hz`、`f0_span_st`、胸腔暖中低频段占比 `band_80_500_ratio`、偏尖中频占比 `band_500_2000_ratio`、清晰齿音占比 `band_4000_8000_ratio`、`p10_floor_db`；
     - 可选调用 `transcribe_fn(wav_path)` 计算与 `expected_text` 的字符重合率 `transcript_score`；
     - 硬窗口（可传参覆盖）：女声默认 `f0 ∈ [155.0, 185.0] Hz` 且 `band_500_2000_ratio <= 0.23`；男声默认 `f0 ∈ [95.0, 140.0] Hz` 且 `band_500_2000_ratio <= 0.26`；输出 `passed`、`score`、`metrics`、`reasons`。
   - `bootstrap_dialect_primer(host_id, author_assets_dir, *, lang="yue", gender="female", daemon_url="http://127.0.0.1:18940", candidates=6, primer_text=None, synthesize_fn=None, transcribe_fn=None, dry_run=False) -> dict[str, Any]`
     - 自动定位 `author_assets_dir` 下第 1 代真人故事锚点（优先 `breeze_*_01_storyteller*.wav`），**硬拒绝**任何含 `_guide`、`primer`、`anchor_v`、`cantonese_anchor` 的文件作为 `Slot 1`；
     - 生成 `candidates`（默认 `6`）个不同随机种子候选（优先走注入的 `synthesize_fn`，否则经 HTTP `POST <daemon_url>` 调 `voxcpm_2` `nano_vllm`）；
     - 逐候选调用 `score_dialect_primer_candidate` 择优（过滤未过窗候选；若全部未过窗则返还失败诊断与最优候选项指标，不写入生产目录）；
     - 非 `dry_run` 且命中合格候选时，原子写入 `yue_prosody_primer_<host_id>_warm_v1.wav` + `.txt` sidecar，**绝不覆写 `Slot 1`**。

5. **`runtime/voice_studio/audition.py`**
   - `build_voice_audition_pack(host_id, author_yaml_path, output_dir, *, langs=("zh", "en", "yue", "ja", "sjn"), daemon_url="http://127.0.0.1:18940", synthesize_fn=None) -> dict[str, Any]`
     - 读取 `author_yaml_path` 的 `voice` 配置，对每种语言调用 [tts_engine_plugins.py](../runtime/workbench/scripts/tts_engine_plugins.py) 的 `resolve_unified_language_route()` 解析真实命中路由；
     - 使用中性、简短、无私人品牌词的标准 8–12s 测试语料（覆盖 `zh`/`en`/`yue`/`ja`/`fr`/`es`/`ar`/`sjn`/`qya`）；
     - 通过 `synthesize_fn` 或 `:18940` 守护进程合成各路音频，在句间插 `0.6s` 静音拼接 `00_audition_compare_<host_id>.wav`（`48 kHz PCM_16`），并生成 `AUDITION_REPORT.md`（列出每路语种、命中路由/插件、源语代理、RTF、时长、基频与声学健康度）。

6. **`runtime/voice_studio/conlang.py`**
   - 默认加载 `runtime/workbench/data/conlang_proxies.json`，若文件不存在则回退内建 `BUILTIN_CONLANG_PROXIES`（保证同步至精简环境时零故障）；支持 `extra_registry_paths` 向前兼容合并用户自定义人造语条目（忽略未知字段）。
   - 提供公共函数：
     - `list_conlang_proxies(*, registry_path=None, extra_registry_paths=None) -> dict[str, dict[str, Any]]`
     - `get_conlang_proxy(lang: str | None, *, registry_path=None, extra_registry_paths=None) -> dict[str, Any] | None`
     - `is_conlang_lang(lang: str | None, *, registry_path=None, extra_registry_paths=None) -> bool`
     - `transliterate_conlang(text: str | None, lang: str | None, *, registry_path=None, extra_registry_paths=None) -> str`
   - 转写规则严格按配置列表顺序执行（支持 `pattern` 正则、`replacement`、`flags` 如 `IGNORECASE` 及可选大小写保真），**绝不修改外部显示的原始字幕文字**。

---

### WP2：主引擎与数据表无缝接线

1. **新增 `runtime/workbench/data/conlang_proxies.json`**
   - 顶层含 `schema_version: "opl.conlang_proxies.v1"`、`notes`（5 分钟扩展新语种说明）与 `proxies` 对象；
   - 必须内置两条完整实测基线：
     - **`sjn`（辛达语 · Sindarin）**：
       - `display_name`: `"Sindarin"`、`endonym`: `"辛达语 · Sindarin"`、`proxy_lang`: `"cy"`
       - `edge_female`: `"cy-GB-NiaNeural"`、`edge_male`: `"cy-GB-AledNeural"`、`mms_repo`: `"facebook/mms-tts-cym"`
       - `rate_pct`: `0`、`gap_seconds`: `0.36`、`rule_set_id`: `"sindarin_to_welsh_v1"`
       - **6 条有序规则**：① `dh -> dd`（浊齿擦音 `/ð/`）；② `lh -> ll`（清边擦音 `/ɬ/`）；③ 非词尾 `f -> ff`（`/f/`）；④ 词尾 `f` 或任意 `v -> f`（`/v/`）；⑤ `u -> w` 与 `û -> ŵ`（闭后元音对齐）；⑥ `au -> aw`（双元音对齐）；保留 `ch`/`th`/`rh` 与长元音 `â`/`ê`/`î`/`ô`。
       - **注意规则顺序防止二次改写**：先处理 `v -> f` 还是 `f -> ff`？必须先把词尾 `f` / `v` 暂存或利用负向先行断言精确处理——例如词尾 `(?:f|v)(?=\b)` 保持 `f`，非词尾 `f(?!\b)` 变 `ff`（且避免刚把 `v` 转成的词中 `f` 误变 `ff`），确保测试样例 `galvorn` / `elloth` / `alf` / `fíriel` / `daur` / `lhûg` / `dadh` 全部按预期准确输出。
     - **`qya`（昆雅语 · Quenya）**：
       - `display_name`: `"Quenya"`、`endonym`: `"昆雅语 · Quenya"`、`proxy_lang`: `"fi"`
       - `edge_female`: `"fi-FI-NooraNeural"`、`edge_male`: `"fi-FI-HarriNeural"`、`mms_repo`: `"facebook/mms-tts-fin"`
       - `rate_pct`: `0`、`gap_seconds`: `0.34`、`rule_set_id`: `"quenya_to_finnish_v1"`
       - 有序规则：`qu -> kv`（大小写敏感匹配）、`c -> k`（保留元音长音与规则双辅音）。
   - 同时保留 `description` 示例说明如何按同样 10 行 JSON 声明新增克林贡语、瓦雷利亚语、世界语或古典语。

2. **升级 [runtime/workbench/scripts/polyglot_seedvc.py](../runtime/workbench/scripts/polyglot_seedvc.py)**
   - 在 `POLYGLOT_VOICE_MAP` 补充 `"cy": {"edge_male": "cy-GB-AledNeural", "edge_female": "cy-GB-NiaNeural", "mms_repo": "facebook/mms-tts-cym"}`；
   - 实现轻量化懒加载 `_load_conlang_module()`：优先从 `runtime/voice_studio/conlang.py` 导入，若当前目录为远端平铺运行目录（无 `voice_studio/` 包），自动回退读取同级 `conlang_proxies.json` 及内建 `sjn`/`qya` 最小规则字典，**绝不抛出 `ModuleNotFoundError`**；
   - 接入 3 处入口：
     - `is_polyglot_seedvc_lang(lang)`：支持 `sjn`、`qya` 及任意已注册人造语；
     - `get_polyglot_voice_entry(lang)`：命中人造语时解析为代理语种的男女声与 `mms_repo`（附加 `conlang_proxy: true`、`proxy_lang`、`rule_set_id`、`rate_pct`、`gap_seconds` 元数据）；
     - `synthesize_native_source_wav(...)`：命中人造语时先将 `clean_text` 通过 `transliterate_conlang` 转为 `spoken_proxy_text` 送给源 `Edge-TTS`/`MMS`，并在返回 dict 中附带 `conlang_proxy_applied: True`、`proxy_lang`、`original_text`、`spoken_proxy_text`（**不修改调用方字幕文本**）。

3. **升级 [runtime/workbench/scripts/chinese_prosody_lexicon.py](../runtime/workbench/scripts/chinese_prosody_lexicon.py)**
   - 在 `LANGUAGE_BADGE_REGISTRY` 中补充 `"cy": "威尔士语 · Cymraeg"`、`"sjn": "辛达语 · Sindarin"`、`"qya": "昆雅语 · Quenya"`。

4. **核查与升级 [runtime/workbench/scripts/tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py)**
   - 在 `_SYNC_FILES` 中加入 `"conlang_proxies.json"`（仅当文件存在时计入 `_compute_runtime_manifest`，保持既有向后兼容）；
   - 在 `/healthz` 返回 JSON 中以只增不删的向前兼容方式补充 `"conlang_proxies": sorted(...)`（不修改任何既有字段名与语义）。

---

### WP3：统一 CLI 向导与 `configure_voice.py` 升级

1. **升级 [runtime/cli/opl_autocast_ctl.py](../runtime/cli/opl_autocast_ctl.py)**，新增 `voice` 子命令组（全子命令支持 `--json` 输出）：
   - `voice script-card --host <id> --name <display> [--brand <brand>] [--gender female|male] [--out <file>] [--json]`
   - `voice ingest --input-dir <dir> --host <id> --name <display> --gender female|male --out-dir <dir> [--brand <brand>] [--denoiser deepfilternet3|none] [--author-yaml <path>] [--dry-run] [--json]`
   - `voice audit-anchors --dir <dir> [--raw-dir <dir>] [--json]`
   - `voice bootstrap-dialect --host <id> --assets-dir <dir> [--lang yue] [--gender female|male] [--daemon-url http://127.0.0.1:18940] [--candidates 6] [--dry-run] [--json]`
   - `voice audition --host <id> --author-yaml <path> --out-dir <dir> [--langs zh,en,yue,ja,sjn] [--daemon-url http://127.0.0.1:18940] [--json]`
   - `voice list-languages [--json]`（结构化输出 `native_routes` [`zh`/`en`/`yue`]、`polyglot_languages` [>= 30]、`conlang_proxies` [`sjn`/`qya` 等] 及对应引擎/代理）
   - **懒导入要求**：仅在执行 `voice` 子命令时导入 `runtime/voice_studio/`，不影响 `doctor`、`audit-narration` 等既有子命令启动速度。

2. **升级 [runtime/workbench/scripts/configure_voice.py](../runtime/workbench/scripts/configure_voice.py)**
   - 严格保留原有 `--workspace`、`--series`、`--mode reference|edge` 参数与返回字段向后兼容；
   - 在 `mode == "reference"` 时，阻断含 `_guide` / `primer` / `anchor_v` / `cantonese_anchor` 的合成音频文件名误作 `voice.reference_audio`，并自动写入 `voice_engine: "3.0.0"`（当未显式指定其他版本时）。

---

### WP4：面向人的文档真源同步 + Agent 交互向导 Skill

1. **新增 `docs/VOICE_CLONING_QUICKSTART.md`**（全程使用中性示例 `host_a` / `示例主播` / `Dr. Lin`，零私人泄露、零断链）：
   - 第 1 步：用手机 5 分钟录 4 段无损干声（调用 `voice script-card` + 录音避坑清单）；
   - 第 2 步：运行 `voice ingest`（`DeepFilterNet3` 安装方式 + 去噪与声学门禁解读 + 未过门禁如何快速重录）；
   - 第 3 步：运行环境搭建（本机 Apple Silicon MPS 溢出/体验机 vs 远端 CUDA 双卡集群；`breeze_tts_2` / `voxcpm_2` / `polyglot_seedvc` 三套隔离 `.venv` 与 `:18940` 守护说明）；
   - 第 4 步：粤语双槽暖引子一键自举（`voice bootstrap-dialect`）；
   - 第 5 步：多语言盲听试听（`voice audition`）、普通话/英语/粤语/30+ 外语/精灵语实际调用方式与 5 分钟扩展新自定义人造语（编辑 `conlang_proxies.json`）；
   - 第 6 步：常见翻车速查表（合成音污染 `Slot 1`、降噪变闷罐、粤语机械腔/偏尖、跨语种 `prompt_text` 串扰、对 `.venv/bin/python` 误用 `Path.resolve()`）。

2. **新增 `agent/professional_skills/general-video-voice-studio/SKILL.md`**
   - 包含合法 YAML frontmatter（`name: general-video-voice-studio`、`description: ...`）；
   - 固化 4 步交互式声音克隆引导 SOP（生成试音卡 → 指导手机录音与 DeepFilterNet3 去噪入库 → 按需自举方言暖引子 → 生成多语言/精灵语试听包并锁定 `author.yaml`），并指向 `docs/VOICE_CLONING_QUICKSTART.md` 与 `docs/VOICE_STUDIO_MODULE_AND_ONBOARDING_SSOT.md`。

3. **清理全仓过时旧口径并登记索引**
   - 逐一检查并更新以下文件，消除过时的“`VoxCPM2` 是唯一主引擎”或“`zh/en/yue` 全走 Breeze”矛盾表述，统一为「`breeze_tts_2`（`zh`/`en`）+ `voxcpm_2` `nano_vllm` 双槽暖引子（`yue`）+ `polyglot_seedvc`（30+ 外语 + 声明式人造语代理 `sjn`/`qya`）」定稿架构：
     - [README.md](../README.md) 与 [README.en.md](../README.en.md)
     - [AGENTS.md](../AGENTS.md)
     - [opl-package.json](../opl-package.json)（更新 `description` 中的旧 `VoxCPM2` 表述）
     - [docs/README.md](README.md)（纳入 `VOICE_CLONING_QUICKSTART.md`、`multilingual-production.md`）
     - [docs/installation.md](installation.md)
     - [docs/multilingual-production.md](multilingual-production.md)
     - [agent/primary_skill/SKILL.md](../agent/primary_skill/SKILL.md)
     - [agent/stages/media-production.md](../agent/stages/media-production.md)
     - [agent/stages/manifest.json](../agent/stages/manifest.json)（在 `media-production` 的 `skill_refs` 与 `knowledge_refs` 挂载 `general-video-voice-studio` 与 `VOICE_CLONING_QUICKSTART.md`）
     - [agent/professional_skills/general-video-backends/SKILL.md](../agent/professional_skills/general-video-backends/SKILL.md)
     - [runtime/workbench/scripts/init_workbench.py](../runtime/workbench/scripts/init_workbench.py)（更新新建工作区 README 中的旧 `VoxCPM2` 文案及 `example_author.yaml` 默认注释，不改变函数签名与目录结构）

---

### WP5：无 GPU 离线单测与架构边界守卫

1. **`tests/test_voice_studio_onboarding.py`**
   - 测试 `generate_recording_script_card` 返回 4 条录稿、嵌入品牌名与无私人硬编码；
   - 合成测试用纯 `numpy`/`wave` 48 kHz WAV 夹具：验证健康干声通过 `audit_anchor_wav`、低 SNR / 削波 / 过短 / 含 `_guide`/`primer`/`cantonese_anchor` 合成名被精准拦截并附重录建议；
   - 验证 `ingest_host_recordings(..., denoiser="none")`（用 fake ffmpeg/跳过转码桩）原子写出 4 槽 WAV、`.txt`、`anchor_manifest.json` 并保留 `author.yaml` 既有未知字段；
   - 验证 `score_dialect_primer_candidate` 准确区分暖中音窗口与高频偏尖音色，验证 `bootstrap_dialect_primer` 通过注入的 `synthesize_fn` + `transcribe_fn` 筛选最优候选写入 Slot-2 sidecar 且拒绝合成音作 Slot-1；
   - 验证 `build_voice_audition_pack` 注入 `synthesize_fn` 产出拼接总试听 `00_audition_compare_<host>.wav` 与 `AUDITION_REPORT.md`；
   - 验证 `opl_autocast_ctl.py voice list-languages --json` 与 `voice script-card --json` CLI 退出码 `0` 且 JSON 结构完整；
   - 验证 `configure_voice.py` 拒绝合成文件名作为 `Slot 1`。

2. **`tests/test_conlang_proxy_and_routing.py`**
   - 验证 `conlang_proxies.json` 正确注册 `sjn` 与 `qya`，`LANGUAGE_BADGE_REGISTRY` 包含 `cy`/`sjn`/`qya`；
   - 验证 `transliterate_conlang` 对辛达语 6 条规则（`dh`/`lh`/词尾与非词尾 `f` 与 `v`/`u`/`û`/`au`/保留 `ch`/`th`/`rh`/`â`/`ê`/`î`/`ô`）及昆雅语（`qu`/`c`）转换精确，且不破坏标点与原始字幕；
   - 验证 `is_polyglot_seedvc_lang("sjn")`、`get_polyglot_voice_entry("sjn")` 按性别映射 `cy-GB-NiaNeural` / `cy-GB-AledNeural` 及 `mms_repo="facebook/mms-tts-cym"`；
   - **远端平铺导入测试**：将 `polyglot_seedvc.py`（及可选 `conlang_proxies.json`）单独复制到临时空目录，通过子进程在隔绝 `runtime/voice_studio/` 的 `PYTHONPATH` 下成功 import 并调用 `get_polyglot_voice_entry("sjn")` 与 `synthesize_native_source_wav`（mock 掉 `_edge_synthesize_to_wav`）。

3. **`tests/test_voice_studio_boundary.py`**
   - 用 Python `ast` 扫描 `runtime/voice_studio/**/*.py` 全部 `import` / `from ... import`，硬断言零引用 `paper_theatre`、`opl_renderd`、`compose_episode_cover`、`anti_ppt_gate`、`storyboard`、`render_hybrid_episode`、`render_bili_editorial_stage`、`narrative_plate_studio`。

---

## 5. 必跑验收命令与通过标准

实现完成后，在隔离 `worktree` 内逐条执行并全部通过：

1. **全量单测 + 契约 + Node 测试**：
   ```bash
   bash scripts/verify.sh fast
   ```
   期望：退出码 `0`，全部测试（含新增 3 份测试文件）通过。
2. **契约、零私有泄露与零断链检查**：
   ```bash
   python3 scripts/verify_contracts.py
   ```
   期望：输出 JSON 中 `"status": "passed"`。
3. **CLI 语种矩阵与录音提示卡冒烟**：
   ```bash
   python3 runtime/cli/opl_autocast_ctl.py voice list-languages --json
   python3 runtime/cli/opl_autocast_ctl.py voice script-card --host demo_host --name "示例主播" --brand "Dr. Lin" --gender female --json
   ```
   期望：退出码 `0`；前者包含 `zh`/`en`/`yue`、`>= 30` 个现实外语及 `sjn`/`qya`；后者输出 4 条标准 6–10s 录稿与设备/环境清单。
4. **模拟远端平铺导入测试**：
   仅将 `runtime/workbench/scripts/polyglot_seedvc.py` 复制到空临时目录并用独立子进程 import，验证 `get_polyglot_voice_entry("sjn")` 返回 `cy-GB-NiaNeural` / `cy-GB-AledNeural` 且不依赖 `runtime/voice_studio/` 目录树。
5. **分支保护合规 PR 合并**：
   提交推送独立分支并提 PR → 等待必选 CI 全绿 → `gh pr view <num> --json mergeStateStatus,statusCheckRollup` 确认 `mergeStateStatus == "CLEAN"` → `gh pr merge --merge --delete-branch`（严禁 `--admin`）→ 清理临时 `worktree`。

---

## 6. 常见实施陷阱清单（Pitfalls）

1. **`verify_contracts.py` 强拦截私有信息与断链**：全文（含文档、注释、测试夹具）严禁出现私有局域网 IP（`192.168.*` / `100.*`）、绝对个人路径（`/Users/...`、`/Volumes/...`）及受保护私有账号名；Markdown 相对链接目标必须在当前仓库真实存在，否则校验直接失败。
2. **远端 GPU 节点平铺热同步**：`tts_daemon.py` 向算力节点通常只同步 `_SYNC_FILES` 内的平铺脚本，因此 `polyglot_seedvc.py` 不得强绑定 `runtime/voice_studio/` 包层级导入。
3. **CI 与轻量开发机无 GPU / 无 `DeepFilterNet3` / 无 `ffmpeg`**：所有离线单测必须靠纯 `numpy`/`wave` 与 mock/注入函数跑通，不得在 CI 触发网络下载或强依赖 `torch`/`librosa`/`deepFilter`。
4. **严禁对 `.venv/bin/python` 调用 `Path.resolve()`**：解析至系统 Python 会丢失 `pyvenv.cfg` 与 `site-packages`，一律使用 `os.path.abspath(str(venv_python))`。
5. **`Slot 1` 严禁混入合成音频**：无论是 `ingest`、`configure_voice.py` 还是 `bootstrap_dialect_primer`，均必须阻断 `_guide`/`primer`/`anchor_v`/`cantonese_anchor` 进入 `Slot 1` (`reference_audio`)。
6. **人造语显示与发音双轨分离**：正字法转写规则仅作用于送入 `Edge-TTS`/`MMS` 的 `spoken_proxy_text`；屏幕主字幕与副字幕必须始终保持原始人造语拼写。
7. **保护主工作区与 `.prod` 只读克隆**：全程在基于 `origin/main` 的干净隔离 `git worktree` 中施工；严禁触碰主工作区已有未提交改动，严禁直接修改 `*.prod` 目录。
