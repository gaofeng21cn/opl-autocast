# 安装与环境准备

## 通过 OPL 软件中心或 CLI 安装

```bash
opl pack install opl-autocast --json
```

## 本地独立开发环境

- Python `>= 3.10`（安装 `PyYAML`、`numpy` 及可选 `runtime/workbench/requirements.txt`）
- Node.js `>= 20`（用于构建 `runtime/workbench/templates/animation/paper_theatre` 与无头 Chromium 渲染）
- `ffmpeg` / `ffprobe`（用于 `48 kHz` 干声预处理、`-stream_loop -1` 循环侧链配乐混音与视频封装）

## 声音克隆与统一多引擎 TTS 运行时（可选，`voice_engine = 3.0.0`）

- **0→1 手机录音去噪**：在独立 Python `3.10–3.12` 虚拟环境中安装 `DeepFilterNet3`（`pip install deepfilternet`，通过 `OPL_DEEPFILTER_BIN` 指向可执行文件；严禁对 `.venv/bin/python` 软链调用 `Path.resolve()`，须用 `os.path.abspath`）。
- **`:18940` 统一多插件守护进程（`tts_daemon.py`）**：按需懒加载、闲置 `180s` 自动卸载三套隔离环境——`breeze_tts_2`（普通话 `zh` + 跨语种指令英语 `en`）、`voxcpm_2` `nano_vllm`（粤语 `yue` 双槽分离暖引子）与 `polyglot_seedvc`（30+ 现实外语 + `conlang_proxies.json` 声明式辛达语 `sjn` / 昆雅语 `qya` 音系代理）。完整配置步骤见 [0→1 声音克隆与全语种快速上手指南](VOICE_CLONING_QUICKSTART.md)。

运行自检：

```bash
python3 runtime/cli/opl_autocast_ctl.py doctor
python3 runtime/cli/opl_autocast_ctl.py voice list-languages --json
bash scripts/verify.sh fast
```
