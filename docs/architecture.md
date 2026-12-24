# 架构、阶段契约与三层不断词设计

`opl-autocast` 遵循 `opl.package.v2` 标准智能体架构，由声明式七阶段工作流（`agent/stages/manifest.json`）、独立工作台引擎（`runtime/workbench/`）、命令行控制器（`runtime/cli/opl_autocast_ctl.py`）以及 `media-review` MCP 审片应用组成。

## 三层专名与书名号零断词锁

1. **TTS 韵律层**：`<词|PIN1 YIN2>` 整词声调锁定。
2. **字幕对齐层**：`subtitle_terms.yaml` + `zero_split_guard.py` 拦截跨行/跨条断词与悬空标点。
3. **Canvas2D 排版层**：`PROTECTED_ZH_TERMS` 与 `registerProtectedTerms()` 在 V8 `Intl.Segmenter` 分词边界上锁定复合专名。

## 插件化多引擎与分层合成架构 (v3.0)

在保留 `papercut_theatre` 为默认主产能引擎的同时，平台通过 Rust `opl-renderd` 统一帧流总线接入多类可编程动画引擎插件（`motion_editorial`、`manim_mechanism`、`three_npr_3d` 等），支持「内置模板/SDK（地板）+ 单集外部场景脚本（天花板）」、`theme_tokens/v1` 跨引擎共享设计令牌、无损 Alpha 叠层与统一舞台外框/字幕合成。完整权威契约与分阶段落地计划见 [MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md](MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md)。
