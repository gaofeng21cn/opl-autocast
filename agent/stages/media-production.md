# Stage: Media Production & 2.5D Canvas2D Animation

Synthesize 4D/6D-continuity unified `voice_engine = 3.0.0` narration (`breeze_tts_2` for `zh`/`en`, `voxcpm_2` `nano_vllm` Dual-Slot Warm Separation for `yue`, and `polyglot_seedvc` for 30+ foreign languages & declarative `sjn`/`qya` conlang proxies; 0->1 host onboarding via [general-video-voice-studio](../professional_skills/general-video-voice-studio/SKILL.md) and [VOICE_CLONING_QUICKSTART.md](../../docs/VOICE_CLONING_QUICKSTART.md)), align zero-split cues (subdividing any `>= 12.6s` visual shot strictly at cue midpoints), implement deterministic `window.__seek(t)` TypeScript scenes passing `first_draft_preflight.py` and `paper_project.py build` (`anti_ppt_gate`), mix looped BGM, and render 24fps H.264 MP4.

## 多引擎 v3 制作与统一分层合成路径（`autocast_storyboard/v3`）

当 `preproduction/storyboard.json` 为 `autocast_storyboard/v3` 时，在 `preproduction/scenes/*.py|*.mjs` 基于薄 v3.0 SDK（`opl_manim_sdk.OplMechanismScene`、`three_npr_3d/sdk.mjs`、`motion_editorial` `custom_module` / `scene_script`）编写沙箱化单集脚本并消费 `theme_tokens/v1`（`chrome_mode: "external"`）；通过 `render_hybrid_episode.py`（`--dispatch-mode cluster|local`）执行 `time_offset_sec` 实时切片、`qtrle` RGBA 叠层、`xfade` 重叠帧补偿与 `stage_chrome.mjs` 流式统一外框/字幕/循证微铭牌叠加，并经 `evaluate_rendered_video_50pt` 核验。
