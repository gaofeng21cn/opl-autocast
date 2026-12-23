# 容器化与 Google Cloud Run 部署指南

OPL AutoCast 现提供多阶段 All-in-One `Dockerfile`，将 Rust `opl-renderd` / `opl-artifactd`、Node 22 `paper_theatre` & `skia-canvas` 舞台运行时、FFmpeg、中文字体（`fonts-noto-cjk`）与 Python `workbench` 依赖封装在单一镜像内，免除宿主机多语言环境配置。

## 本地单容器启动

```bash
docker build -t opl-autocast:local .
docker run --rm -p 127.0.0.1:18930:18930 \
  -e OPL_TTS_BACKEND=openai_compat \
  -e OPL_TTS_API_URL=https://tts.example.test/v1/audio/speech \
  -e OPL_TTS_API_KEY="$TTS_API_KEY" \
  opl-autocast:local
curl -sf http://127.0.0.1:18930/healthz
```

> 如需内置 Playwright Chromium（浏览器帧捕捉兜底），构建时附加 `--build-arg INSTALL_PLAYWRIGHT_CHROMIUM=1`。

## Google Cloud Run Service 与 Job 模式

- **HTTP Service 模式（`opl-renderd`）**：
  - 自动读取 Cloud Run 注入的 `PORT`（优先级：`--listen` > `OPL_RENDERD_LISTEN` > `0.0.0.0:${PORT}` > `0.0.0.0:18930`）。
  - 经 Cloud Run 反向代理暴露时设置 `OPL_RENDERD_ALLOW_CLOUD_PROXY=1`；**Fail-Closed 安全护栏**强制要求同时提供非空 `OPL_RENDERD_TOKEN`，否则进程立即以退出码 `2` 拒绝启动。
- **一次性 Job 模式（Cloud Run Jobs）**：
  - 设置 `OPL_RENDER_JOB_CONFIG=/workspace/render-config.json` 或传参 `render-config /workspace/render-config.json`，渲染完成后容器立即退出释放算力。
- **无 GPU 云端配音（`openai_compat`）**：
  - 在 `runtime/workbench/scripts/tts_backends.py` 中新增零依赖 `OpenAICompatTTSBackend`；配置 `OPL_TTS_API_URL`（及可选 `OPL_TTS_API_KEY`、`OPL_TTS_API_MODEL`、`OPL_TTS_API_VOICE`）后，无 GPU 环境 `OPL_TTS_BACKEND=auto` 会自动切换至云端 `/v1/audio/speech` 接口。
