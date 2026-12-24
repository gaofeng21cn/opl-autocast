# Stage: Media Production & 2.5D Canvas2D Animation

Synthesize 4D-continuity VoxCPM2 narration, align 100% verbatim zero-split cues (`score.json#cues` and `subtitles.srt` matching spoken `narration.json` character-for-character / word-for-word, subdividing any `>= 12.6s` visual shot strictly at cue midpoints), implement deterministic `window.__seek(t)` TypeScript scenes passing `first_draft_preflight.py` and `paper_project.py build` (`anti_ppt_gate`), mix looped BGM, and render 24fps H.264 MP4.

## 多引擎 v3 制作与统一分层合成路径（`autocast_storyboard/v3`）

当 `preproduction/storyboard.json` 采用 `schema: "autocast_storyboard/v3"` 时：
1. 在 `preproduction/scenes/*.py|*.mjs` 为机制镜头编写沙箱化单集脚本，复用薄 SDK（`opl_manim_sdk.OplMechanismScene`、`three_npr_3d/sdk.mjs`、`motion_editorial` `custom_module` / `scene_script`）并消费注入的 `theme_tokens/v1`（保持 `chrome_mode: "external"`，严禁修改引擎本体模板去堆 `if/elif`）。
2. 调用 `runtime/workbench/scripts/render_hybrid_episode.py`（`--dispatch-mode cluster|local`）执行分层合成：`papercut_theatre` 通过 `time_offset_sec` 实时切片（无需预渲 `source_video`）、叠加层输出无损 `qtrle` RGBA `.mov`、跨镜转场经重叠帧精确补偿（`xfade`，总误差 `<= 1` 帧），最后由 `stage_chrome.mjs` 流式叠加统一外框、Verbatim 双语字幕与 `Evidence Micro-Pill` 并混流音轨。
3. 完片后统一运行 `evaluate_rendered_video_50pt` 验证动态与底栏完整性（`total_score_50 >= 43.0`、正式产线 `>= 48.0`、`blank_strip_violations == 0`、`mean_intra_shot_motion_l1 >= 2.0`）。
