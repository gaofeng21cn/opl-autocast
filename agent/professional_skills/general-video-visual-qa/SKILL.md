---
name: general-video-visual-qa
description: Audit 2.5D papercut theatre episodes via first_draft_preflight.py, anti_ppt_gate.py measured 50-point temporal-motion telemetry, ?clean=1 mute/text-free visual storytelling contact sheets, and full composited multimodal frame inspection.
---

# 多模态动态视觉质检与反 PPT 50 分制审计 (`general-video-visual-qa`)

1. **初稿编译前静态预检 (`first_draft_preflight.py` + `anti_ppt_gate.py`)**：
   - 核验 `preproduction/storyboard.json` (`autocast_storyboard/v2`) 完整性与每镜 `silent_read`；
   - 核验 `depth: "flat" <= 25%`、主动运镜 `>= 70%`、`ChecklistCard <= 20%`（0 连用、0 跨镜重字）、`0` 处 `AUTO_SUBSHOTS` 克隆、`>= 3..5` 种不同物理/自由 Canvas 机关、`>= 3` 种纸偶走位与 `>= 20%` `offstage` 纯视觉镜头；
   - 纯外语剧集 (`papercut_theatre_en`) 必须从英文 `cue.subtext` 或英文 `beats` 提取舞台标题与物签，零 CJK 字符泄漏、零残留标点空标题（`degenerate_stage_heading_or_tag` / `pure_en_stage_cjk_leak`）；
   - **编译态字幕与配音 100% 逐字一致性核验（`verbatim_subtitles.ok == true`）**：`first_draft_preflight.py`、`audit-episode` 与 `audit-compliance` 自动核对编译后的 `score.json#cues` 与 `subtitles.srt` 是否同 `narration.json` 配音正文 100% 逐字逐词一致，杜绝烧录字幕与人声措辞脱节。
2. **双视图多模态逐帧亲审 (`?clean=1` 去字视图 + 正式合成视图)**：
   - 先审 `?clean=1` 去字静音联系表：验证隐去一切标题、标签与字幕后，翻页、折图、撕裂、天平失衡、放大镜扫掠或自由 Canvas 物理过程依然自明可读；
   - 再审带双语字幕与 `drawAnchoredObjectTag` 的正式成片抽帧（`qa/qa_8frames.jpg`）：确认引线精准指向道具、左右侧走位纸偶服装与标签零贴边遮挡、底部胡桃木字幕台（`y=558..720`）零白条（`blank_strip_violations == 0`）。
3. **成片实测 50 分制动态遥测 (`evaluate_rendered_video_50pt`)**：
   - 严禁手写 `49.8 / 49.9` 固定分；必须由 `anti_ppt_gate.py --project <dir> --video <mp4>` 实测五项 10 分制子维度（景深与运镜、帧内物理运动 L1 差值 `dM >= 2.0`、左中右舞台边缘密度均衡、跨镜机关多样性、底栏对比度与音画哈希绑定），总分 `>= 43.0/50` 并落盘 `qa/visual_review_report.json` (`opl_visual_review_report/v2`)。
