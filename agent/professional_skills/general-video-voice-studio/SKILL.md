---
name: general-video-voice-studio
description: Guide creators from 0->1 smartphone voice recording, DeepFilterNet3 denoising, and 1st-gen 48 kHz studio-dry anchor gating through Cantonese Dual-Slot warm primer bootstrap, 30+ foreign languages & declarative Elvish/conlang routing (sjn/qya), and multi-language blind audition packs.
---

# 声音克隆工作室与全语种 / 人造语交互向导 (`general-video-voice-studio`)

当用户希望为新主播/新频道克隆专属声线、检查干声质量、自举粤语暖引子、试听多语种或扩展精灵语等人造语发音时，按以下 **4 步交互式向导 SOP** 推进，严禁手工拼凑零散临时脚本或污染第 1 代参考声纹。

> 完整操作手册与技术基线：[0→1 声音克隆快速上手指南](../../../docs/VOICE_CLONING_QUICKSTART.md) · [声音克隆工作室模块与全语种路由 SSOT](../../../docs/VOICE_STUDIO_MODULE_AND_ONBOARDING_SSOT.md)

## 标准 4 步交互引导 SOP

1. **Step 1 — 生成 4 槽位 6–10s 中文试音提示卡（`voice script-card`）**
   - 询问或确认主播标识（如 `host_a`）、展示名（如 `示例主播`）、节目内品牌自称（可选，如 `Dr. Lin`）与声线性别（`female` / `male`）。
   - 调用 CLI 生成标准试音卡并提示录音要点（iPhone 语音备忘录无损模式、距嘴 15–20 cm 斜 45°、关空调风扇、首尾留 0.5–0.8s 静止）：
     ```bash
     python3 runtime/cli/opl_autocast_ctl.py voice script-card \
       --host <host_id> --name "<display_name>" --brand "<brand_name>" --gender <female|male> --json
     ```
   - 明确告知创作者：**只需录这 4 条中文原声**，英语、粤语、30+ 外语与辛达语/昆雅语无需额外录制真人外语音频。

2. **Step 2 — 执行 `DeepFilterNet3` 去噪、硬声学门禁验收与非破坏入库（`voice ingest` / `voice audit-anchors`）**
   - 用户提供原始录音目录后，执行 `voice ingest`（默认 `deepfilternet3` 去噪 + `48 kHz` 单声道 `PCM_16` + `highpass=f=80`；若本机未安装 `DeepFilterNet3`，提示安装指引或仅在棚级超净原声下显式使用 `--denoiser none`，绝不伪造去噪结果）：
     ```bash
     python3 runtime/cli/opl_autocast_ctl.py voice ingest \
       --input-dir <raw_dir> --host <host_id> --name "<display_name>" --gender <female|male> \
       --out-dir <anchors_dir> --author-yaml <author_yaml_path> --json
     ```
   - 逐项核对硬门禁：`duration_sec ∈ [5.0, 12.0]`、`p10_floor_db <= -63.0 dBFS`、`p90_speech_db >= -18.0 dBFS`、`snr_db >= 35.0 dB`（`>= 38.0 dB` 绿灯）、`clipping_samples == 0`、`peak_dbfs <= -0.5 dBFS`、齿音保留率 `>= 90%`。若有未过项，直接按返回的 `suggestions` 指导用户重录对应槽位。
   - **防污染死线**：严禁任何文件名含 `_guide`、`primer`、`anchor_v`、`cantonese_anchor` 的合成音频进入 `Slot 1` (`voice.reference_audio`)。

3. **Step 3 — 按需自举粤语双槽暖引子（`voice bootstrap-dialect`）**
   - 若频道涉及粤语（`yue`）节目或语码切换，确认 `:18940` 守护进程在线后执行双槽暖引子自举：
     ```bash
     python3 runtime/cli/opl_autocast_ctl.py voice bootstrap-dialect \
       --host <host_id> --assets-dir <anchors_dir> --lang yue --gender <female|male> \
       --daemon-url http://127.0.0.1:18940 --candidates 6 --json
     ```
   - `Slot 1` 始终保持第 1 代真人故事锚点 `breeze_<host>_01_storyteller*.wav` 不变；筛出的最佳暖中音候选原子写入 `Slot 2`（`yue_prosody_primer_<host>_warm_v1.wav` + `.txt` sidecar）。

4. **Step 4 — 生成多语种与精灵语盲听试听包并锁定 `author.yaml`（`voice audition`）**
   - 运行 `voice audition` 一次合成 `zh,en,yue,ja,sjn`（或用户指定语种组合）并产出 `00_audition_compare_<host>.wav` 与 `AUDITION_REPORT.md`：
     ```bash
     python3 runtime/cli/opl_autocast_ctl.py voice audition \
       --host <host_id> --author-yaml <author_yaml_path> --out-dir <audition_dir> \
       --langs zh,en,yue,ja,sjn --daemon-url http://127.0.0.1:18940 --json
     ```
   - 核验五路定稿路由：
     - `zh` / `cmn` → `breeze_tts_2`（`cfg=1.0`，确定性同音字编译 + `brand_anchor_pair` 两轮品牌锚定）；
     - `en` → `breeze_tts_2`（`cross_lingual_edit`，`cfg=4.0`，性别匹配英文自然指令，零中文 `prompt_text` 串扰）；
     - `yue` → `voxcpm_2`（`nano_vllm`，`25 steps`，`cfg=1.82`，双槽分离热接话 + `voice_noise_guard.py` Do-No-Harm 保护）；
     - `ja/fr/es/ar/...` 30+ 现实外语 → `polyglot_seedvc`（同性别 `Edge-TTS >= 7.4.3` / `Meta MMS-TTS` + `Seed-VC DiT` `48 kHz`）；
     - `sjn` / `qya` 等人造语 → [conlang_proxies.json](../../../runtime/workbench/data/conlang_proxies.json) 声明式音系代理（仅转写 `spoken_proxy_text` 送源 TTS，屏幕主/副字幕 100% 保留原始人造语正字法拼写）。
