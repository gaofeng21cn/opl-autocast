# Quality Gate: Authentic 50-Point Visual & Temporal-Motion Review (`visual-review`)

1. `qa/visual_review_report.json` (`opl_visual_review_report/v2`, bound to `video_sha256`) computed by `anti_ppt_gate.evaluate_rendered_video_50pt`:
   - `anti_ppt_passed == true`
   - `blank_strip_violations == 0`
   - `mean_intra_shot_motion_l1 >= 2.0`
   - `total_score_50 >= 43.0` (hardcoded scores abolished)
2. Multimodal visual inspection passes on both `?clean=1` text-free contact sheet and `qa/qa_8frames.jpg` full composited frames, plus `audit_delivery_compliance` across copy, narration, SRT, and `src/**/*.ts`.
