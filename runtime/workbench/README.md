# OPL AutoCast Standalone Workbench (`runtime/workbench`)

`runtime/workbench` 是 `opl-autocast` 的内置独立动画与音视频合成引擎，包含：

- `scripts/`：自由时长循环侧链混音器（`mix_looped_bgm.py`）、三层专名与书名号零断词校验器（`zero_split_guard.py`）、无头 Chromium 时间寻址渲染（`render_javascript_animation.py` / `paper_project.py`）、神经语音与对齐管线以及配套素材库桥接（`media_asset_library.py`）。
- `templates/animation/paper_theatre/`：完整的 **2.5D 立体剪纸剧场 (`papercut_theatre`)** TypeScript/Canvas2D 确定性舞台与关节纸偶组件库（含 `papercutStage.ts`、`overlays.ts` `drawTopScholarlyNote` 及 16 套自动化测试）。
- `backends/`：本地 Apple Silicon MPS / MLX 与远端 GPU 媒体合成后端配置模板。
- `docs/`：
  - [01_跨学科通识与人文叙事生产SOP.md](docs/01_跨学科通识与人文叙事生产SOP.md)
  - [02_立体剪纸剧场代码动画技法.md](docs/02_立体剪纸剧场代码动画技法.md)
  - [03_三层专名不断词与声学门禁SOP.md](docs/03_三层专名不断词与声学门禁SOP.md)
  - [04_自由时长循环混音与交付目录SOP.md](docs/04_自由时长循环混音与交付目录SOP.md)
  - [05_可复用剪纸素材策展与私有形象隔离.md](docs/05_可复用剪纸素材策展与私有形象隔离.md)
