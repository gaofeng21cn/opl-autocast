# 架构、阶段契约与三层不断词设计

`opl-autocast` 遵循 `opl.package.v2` 标准智能体架构，由声明式七阶段工作流（`agent/stages/manifest.json`）、独立工作台引擎（`runtime/workbench/`）、命令行控制器（`runtime/cli/opl_autocast_ctl.py`）以及 `media-review` MCP 审片应用组成。

## 三层专名与书名号零断词锁

1. **TTS 韵律层**：`<词|PIN1 YIN2>` 整词声调锁定。
2. **字幕对齐层**：`subtitle_terms.yaml` + `zero_split_guard.py` 拦截跨行/跨条断词与悬空标点。
3. **Canvas2D 排版层**：`PROTECTED_ZH_TERMS` 与 `registerProtectedTerms()` 在 V8 `Intl.Segmenter` 分词边界上锁定复合专名。
