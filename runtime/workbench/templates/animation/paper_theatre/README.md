# 2.5D Papercut Theatre Stage Kit (`paper_theatre`)

通用跨学科科普与人文叙事 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 确定性 HTML5 Canvas2D / TypeScript 动画工程模板。

## 核心能力

- **确定性随机时间寻址**：暴露 `window.__seek(t_seconds)`、`window.__ready`、`window.__total` 与 `window.__cuts`，支持无头 Chromium 多进程并行逐帧抓取。
- **自适应排版与原典微注**：内置 `papercutStage.ts`（`drawFittedStageHeading`、`drawFittedPillTag`、`drawFittedChecklistCard`、`drawAspectMatchedReveal`）与 `overlays.ts`（`drawTopScholarlyNote` 右上角文献微注、`PROTECTED_ZH_TERMS` 三层专名不断词保护）。
- **关节纸偶与物理阴影**：`puppetRig.ts` 与 `actor.ts` 支持多层卡纸关节纸偶眨眼、词级口型与手势调度。

## 相关规范

- [01_跨学科通识与人文叙事生产SOP.md](../../../docs/01_跨学科通识与人文叙事生产SOP.md)
- [02_立体剪纸剧场代码动画技法.md](../../../docs/02_立体剪纸剧场代码动画技法.md)
- [03_三层专名不断词与声学门禁SOP.md](../../../docs/03_三层专名不断词与声学门禁SOP.md)
