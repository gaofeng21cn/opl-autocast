# 安装与环境准备

## 通过 OPL 软件中心或 CLI 安装

```bash
opl pack install opl-autocast --json
```

## 本地独立开发环境

- Python `>= 3.10`（安装 `PyYAML` 及可选 `runtime/workbench/requirements.txt`）
- Node.js `>= 20`（用于构建 `runtime/workbench/templates/animation/paper_theatre` 与无头 Chromium 渲染）
- `ffmpeg` / `ffprobe`（用于 `-stream_loop -1` 循环侧链配乐混音与视频封装）

运行自检：

```bash
python3 runtime/cli/opl_autocast_ctl.py doctor
bash scripts/verify.sh fast
```
