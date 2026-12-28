# 0→1 声音克隆与全语种 / 人造语快速上手指南（Voice Studio Quickstart）

本指南面向内容创作者与开发者，演示如何仅用**一部手机 + 5 分钟安静录音**，在 `opl-autocast` 中建立第 1 代棚级干声锚点（`voice_engine = 3.0.0`），并一键解锁**普通话、英语、粤语、30+ 现实外语以及辛达语（`sjn`）/ 昆雅语（`qya`）等人造语**的同声纹配音。

> 架构与接口权威规范参见：[VOICE_STUDIO_MODULE_AND_ONBOARDING_SSOT.md](VOICE_STUDIO_MODULE_AND_ONBOARDING_SSOT.md) · [多语种配音与选择性双语字幕规范](multilingual-production.md) · [安装与环境准备](installation.md)

## 第 1 步：用手机 5 分钟录 4 段无损中文干声

**核心原则**：你只需要录制 **4 段各 6–10 秒的中文自然原声**。英语、粤语、日语、法语、阿拉伯语及精灵语全部由这 4 段第 1 代中文干声自动派生，**无需录制任何外语或方言真声**。

先使用统一 CLI 生成专属试音提示卡（以下统一以中性主播 `host_a` / `示例主播` / `Dr. Lin` 为例）：

```bash
python3 runtime/cli/opl_autocast_ctl.py voice script-card \
  --host host_a \
  --name "示例主播" \
  --brand "Dr. Lin" \
  --gender female \
  --out ./tmp_voice_onboarding/script_card_host_a.md
```

### 手机录音避坑清单

1. **开启无损录音**：在 iPhone「设置 → 语音备忘录 → 音频质量」中选择 **无损（Lossless）**，关闭任何通话增强或会议实时降噪功能（防止高频齿音被手机算法提前削平）。
2. **黄金收音角度**：手机底部麦克风距嘴 **15–20 cm**，斜 **45°** 对准嘴角侧方，彻底避开正前方喷麦气流。
3. **安静软装小空间**：关闭空调、新风、风扇、空气净化器与电脑高转速风扇；优先在有窗帘、床品、衣柜或书架的小房间录制，避开空旷客厅与瓷砖墙混响。
4. **首尾留白与整条重录**：每段开读前与读完后各留 **0.5–0.8 秒** 自然静止；读错或卡壳时直接整条重录，不做句中硬剪。

将录好的 4 段音频（支持 `.m4a` / `.wav` / `.flac` / `.mp3`）放入同一目录（建议按 `01_`、`02_`、`03_`、`04_` 前缀命名，对应 `01_storyteller_brand`、`02_explainer_clean`、`03_standup_brand`、`04_dialogue_brand`）。

## 第 2 步：运行 `voice ingest` 去噪、硬门禁体检与入库

### 安装 `DeepFilterNet3`（推荐，消除室内底噪且保全 48 kHz 齿音）

在独立 **Python 3.11** 虚拟环境中安装兼容的 `deepfilternet==0.5.6` + `torch==2.1.2` + `torchaudio==2.1.2`（注意：`torchaudio >= 2.2` 已移除 `deepfilternet==0.5.6` 依赖的 `torchaudio.backend.common.AudioMetaData`，且严禁对 `.venv/bin/python` 软链调用 `Path.resolve()`）：

```bash
uv venv --python 3.11 "$HOME/ai/.venv-deepfilter"
uv pip install --python "$HOME/ai/.venv-deepfilter/bin/python" \
  "deepfilternet==0.5.6" "torch==2.1.2" "torchaudio==2.1.2" soundfile "numpy<2"
export OPL_DEEPFILTER_BIN="$HOME/ai/.venv-deepfilter/bin/deepFilter"
```

> 若在专业声学棚内录制且原始停顿底噪已满足 `<= -60.0 dBFS`（推荐 `<= -63.0 dBFS`），也可显式传入 `--denoiser none`（仅执行 `ffmpeg` `48 kHz` 单声道 `PCM_16` + `80 Hz` 高通滤波）。

### 执行入库与 `author.yaml` 非破坏绑定

```bash
python3 runtime/cli/opl_autocast_ctl.py voice ingest \
  --input-dir ./tmp_voice_onboarding/raw_phone_takes \
  --host host_a \
  --name "示例主播" \
  --brand "Dr. Lin" \
  --gender female \
  --out-dir ./workspace_demo/assets/anchors/host_a \
  --author-yaml ./workspace_demo/profiles/authors/host_a.yaml \
  --denoiser deepfilternet3 \
  --json
```

也可随时对既有锚点目录单独执行声学复检：

```bash
python3 runtime/cli/opl_autocast_ctl.py voice audit-anchors \
  --dir ./workspace_demo/assets/anchors/host_a \
  --json
```

### 第 1 代棚级干声硬声学门禁解读

| 指标 | 准入红线 | 未通过时的快速重录动作 |
| :--- | :--- | :--- |
| 采样率 / 格式 | `48000 Hz` · 单声道 · `PCM_16` | 由 `voice ingest` 调用 `ffmpeg` 自动对齐 |
| 单条有效时长 | `5.0s <= duration_sec <= 12.0s`（推荐 `6–10s`） | 过短音色不足，过长易带喘气；整条重录至 6–10s |
| 停顿底噪 `p10_floor_db` | `<= -63.0 dBFS` 绿灯；`-63.0～-60.0 dBFS` 警告；`> -60.0 dBFS` 拦截 | 关空调/风扇，确认 `DeepFilterNet3` 生效或换软装房间 |
| 活跃人声 `p90_speech_db` | `>= -18.0 dBFS` 绿灯；`-28.0～-18.0 dBFS` 警告（未归一化手机原声常见区间，SNR 达标可放行）；`< -28.0 dBFS` 拦截 | 手机拉近至 15–20 cm 斜 45°，保持日常面对面讲述音量 |
| 干声信噪比 `snr_db` | `>= 38.0 dB` 绿灯；`35–38 dB` 警告；`< 35 dB` 拦截 | 减少房间混响与电器底噪后重录 |
| 齿音保留率 `sibilance_retention_6_12k` | `>= 90%`（`< 80%` 判定过度降噪闷罐音） | 检查手机是否误开了通话降噪 |
| 峰值与削波 | `clipping_samples == 0` 且 `peak_dbfs <= -0.5 dBFS` | 稍微拉远手机距离或放缓爆破音重录 |
| `Slot 1` 防合成污染 | 文件名严禁含 `_guide` / `primer` / `anchor_v` / `cantonese_anchor` | `Slot 1` (`reference_audio`) 永远只放第 1 代真人干声 |

入库通过后，输出目录将原子生成 `breeze_host_a_01_storyteller_brand.wav`..`04_dialogue_brand.wav`、同名 `.txt` 与带 `provenance: "gen1_human_recording"` 及 SHA-256 的 `anchor_manifest.json`，并在 `host_a.yaml` 中非破坏更新 `voice_engine: "3.0.0"` 与 `brand_anchor_pair`。

## 第 3 步：运行环境搭建（`:18940` 统一多插件守护进程）

所有语种统一由 [tts_daemon.py](../runtime/workbench/scripts/tts_daemon.py)（默认监听 `http://127.0.0.1:18940`）按需调度，三套语音引擎各自运行在独立隔离 `.venv` 中，显存互斥懒加载、闲置 `180s` 自动释放显存：

1. **三套隔离运行时目录约定**：
   - **`breeze_tts_2`（普通话 `zh` + 英语 `cross_lingual_edit` `en` 主力）**：默认位于 `$HOME/ai/breeze-tts-prod/.venv` 与 `checkpoints/Breeze-TTS-2`（详见 [Breeze TTS 2 运行布局说明](../runtime/workbench/backends/breeze_tts_2/README.md)）。
   - **`voxcpm_2`（粤语 `yue` 双槽分离热接话插件）**：通过 `OPL_VOXCPM_ROOT` 指向含 `models/VoxCPM2` 与 `.venv-nanovllm`（CUDA 高速推理）或 `.venv` 的目录。
   - **`polyglot_seedvc`（30+ 现实外语 + 精灵语等人造语换声边车）**：位于 `$HOME/ai/breeze-tts-prod/.venv-polyglot`（安装 `edge-tts>=7.4.3`、`transformers`、PyTorch 与音频库）及 `seed-vc` 权重目录（亦可通过 `OPL_POLYGLOT_PYTHON` 与 `OPL_SEED_VC_ROOT` 指定）。
2. **远端 CUDA 主力集群 vs 本机 Apple Silicon MPS 体验/溢出机**：
   - **CUDA 主力节点（如 RTX 3090 / 4090）**：推荐 `--device cuda --workers 1 --max-batch-size 24`，采用纯 `bfloat16 + attn_implementation="sdpa"` 与参考音频 Token LRU 缓存（压测细节见 [TTS 并发与性能压测经验手册](TTS_CONCURRENCY_AND_PERF_PLAYBOOK.md)）。
   - **本机 Apple Silicon MPS 节点（单机体验与 P1 离线兜底）**：推荐 `--device mps --workers 1 --max-batch-size 8`。

启动本机或节点守护进程并自检 `/healthz`：

```bash
python3 runtime/workbench/scripts/tts_daemon.py \
  --runtime-root "$HOME/ai/breeze-tts-prod" \
  --host 127.0.0.1 \
  --port 18940 \
  --workers 1

curl -fsS http://127.0.0.1:18940/healthz
```

`/healthz` 返回 JSON 中将展示 `breeze_tts_2`、`voxcpm_2_ready`、`polyglot_seedvc_ready` 及已注册的 `conlang_proxies`（默认含 `["qya", "sjn"]`）。

## 第 4 步：粤语双槽暖引子一键自举（`voice bootstrap-dialect`）

粤语（`yue`）采用 **双槽分离热接话（Dual-Slot Warm Separation）**：
- **`Slot 1` (`reference_audio`)**：永久锁死第 1 代最温暖的真人中文故事干声（`breeze_host_a_01_storyteller_brand.wav`），锁住主播真实胸腔共鸣与本尊声纹；
- **`Slot 2` (`prompt_wav_path` + `.txt` sidecar)**：挂载经中低频暖度窗口筛选的粤语韵律引子（`yue_prosody_primer_host_a_warm_v1.wav`）。

运行以下命令自动抽样 6 组不同随机种子候选，按基频窗口（女声默认 `155–185 Hz` 且 `band_500_2000_ratio <= 0.23`；男声默认 `95–140 Hz` 且 `band_500_2000_ratio <= 0.26`）择优落盘至 `Slot 2`（全程绝不修改 `Slot 1`）：

```bash
python3 runtime/cli/opl_autocast_ctl.py voice bootstrap-dialect \
  --host host_a \
  --assets-dir ./workspace_demo/assets/anchors/host_a \
  --lang yue \
  --gender female \
  --daemon-url http://127.0.0.1:18940 \
  --candidates 6 \
  --json
```

> 即使尚未生成 `Slot 2` 引子，系统也会自动回退到低 CFG 暖中音口语 `ref_only` 兜底路线，配合 `voice_noise_guard.py` 的 **Do-No-Harm 非退化保护**（仅当停顿底噪净下降 `>= 1.5 dB` 时才采纳轻降噪结果，杜绝把齿音压闷）。

## 第 5 步：多语言盲听试听、日常调用与 5 分钟扩展自定义人造语

### 1. 查看全量支持语种矩阵

```bash
python3 runtime/cli/opl_autocast_ctl.py voice list-languages --json
```

### 2. 一键生成多语种 + 精灵语拼接盲听包

```bash
python3 runtime/cli/opl_autocast_ctl.py voice audition \
  --host host_a \
  --author-yaml ./workspace_demo/profiles/authors/host_a.yaml \
  --out-dir ./tmp_voice_onboarding/audition_host_a \
  --langs zh,en,yue,ja,sjn,qya \
  --daemon-url http://127.0.0.1:18940 \
  --json
```

完成后将在输出目录生成：
- `00_audition_compare_host_a.wav`：插入 `0.6s` 句间静音的 `48 kHz PCM_16` 一镜到底对比试听音频；
- `AUDITION_REPORT.md`：记录每路语种命中的真实引擎路由、音系源代理、时长、RTF、中位基频 `F0`、信噪比以及人造语“屏幕原文 vs 发音转写”对照表。

### 3. 在 `narration.json` 中使用全语种与精灵语

在单集口播稿 `preproduction/narration.json` 的 `segments` 中直接填写目标语种代码（如 `zh`、`en`、`yue`、`ja`、`fr`、`ar`、`sjn`、`qya`）：

```json
{
  "id": "B03",
  "segments": [
    {
      "id": "s1",
      "lang": "zh",
      "text": "在托尔金构拟的灰精灵辛达语里，星光洒落森林的问候可以这样直接念出："
    },
    {
      "id": "s2",
      "lang": "sjn",
      "text": "Elen síla erin daur, galvorn dadh nuin lhûg.",
      "bilingual_cues": [
        {
          "text": "星辰照耀林间，黑曜金属在巨龙之下沉睡。",
          "subtext": "Elen síla erin daur, galvorn dadh nuin lhûg."
        }
      ]
    }
  ]
}
```

**显示与发音双轨分离铁律**：
- 屏幕底部主/副字幕与微章（`辛达语 · Sindarin` / `昆雅语 · Quenya`）**100% 保留原始精灵语拼写**（如 `daur`、`galvorn`、`dadh`、`lhûg`）；
- `polyglot_seedvc.py` 仅在送往威尔士语（`cy-GB-NiaNeural` / `cy-GB-AledNeural`）或芬兰语（`fi-FI-NooraNeural` / `fi-FI-HarriNeural`）源 TTS 时，在内存里通过 `conlang.py` 转为表音代理文本 `spoken_proxy_text`（如 `dawr`、`galforn`、`dadd`、`llŵg`），再经 `Seed-VC DiT` 迁移为主播本人 `48 kHz` 声纹。

### 4. 5 分钟零代码扩展新自定义人造语 / 古语

打开 [runtime/workbench/data/conlang_proxies.json](../runtime/workbench/data/conlang_proxies.json)，在 `proxies` 下新增约 10 行声明即可（无需改动任何 Python 推理核心）：

```json
"epo": {
  "display_name": "Esperanto",
  "endonym": "世界语 · Esperanto",
  "proxy_lang": "it",
  "edge_female": "it-IT-ElsaNeural",
  "edge_male": "it-IT-DiegoNeural",
  "mms_repo": "facebook/mms-tts-epo",
  "rate_pct": 0,
  "gap_seconds": 0.32,
  "rule_set_id": "esperanto_to_italian_v1",
  "rules": [
    { "id": "cx_to_ci", "pattern": "ĉ", "replacement": "ci", "flags": ["IGNORECASE"], "preserve_case": true },
    { "id": "sx_to_sci", "pattern": "ŝ", "replacement": "sci", "flags": ["IGNORECASE"], "preserve_case": true }
  ]
}
```

若需在多语混用字幕台顶部显示博物馆语种微章，同步在 [chinese_prosody_lexicon.py](../runtime/workbench/scripts/chinese_prosody_lexicon.py) 的 `LANGUAGE_BADGE_REGISTRY` 增加一行三元组即可。

## 第 6 步：常见翻车速查表（Troubleshooting）

| 常见症状 | 根因定位 | 标准修复方案 |
| :--- | :--- | :--- |
| **克隆几轮后音色发虚、带电音伪影** | 把 TTS 合成产物或引子（含 `_guide` / `primer` / `anchor_v` / `cantonese_anchor`）误填进了 `Slot 1` (`reference_audio`) | `Slot 1` 永远锁死第 1 代真人录音 `breeze_<host>_01_storyteller_brand.wav`；运行 `configure_voice.py` 或 `voice audit-anchors` 拦截合成名污染 |
| **去噪后人声发闷像“闷罐音”** | 手机录音时开启了系统通话降噪，或二次叠加了激进谱减降噪导致 `6–12 kHz` 齿音丢失 | 关闭手机实时降噪，仅用 `DeepFilterNet3` 单次处理并核验 `sibilance_retention_6_12k >= 90%`；若在静音棚录制改用 `--denoiser none` |
| **粤语听感偏尖、紧绷或带机械播音腔** | 未启用双槽分离，或 `Slot 2` 引子落在了高频偏尖区间（`band_500_2000_ratio` 超限） | 重新运行 `voice bootstrap-dialect --candidates 8`，自动筛选符合暖中音窗口的 `yue_prosody_primer_<host>_warm_v1.wav` |
| **纯英文配音出现中式腔调或吞首词** | 跨语种合成时混入了中文 `prompt_text` 造成韵律串扰，或拉丁续写前缀末尾漏空格 | 英语走 `breeze_tts_2` `cross_lingual_edit`（`cfg=4.0` + 性别匹配英文自然指令），不混入中文 `prompt_text` |
| **外语或守护进程报 `ModuleNotFoundError`** | 对 `.venv/bin/python` 软链调用了 `Path.resolve()`，解析到系统 Python 后丢失 `pyvenv.cfg` 与虚拟环境依赖 | 全仓严禁对虚拟环境解释器调用 `.resolve()`，一律使用 `os.path.abspath(str(venv_python))` |
