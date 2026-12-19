# Quality Gate: Voice Prosody, Zero-Split Score & Papercut Render

Verify all `media-production` artifacts and zero-regression receipts before vault emission:

1. **Pre-TTS Narration Prosody Gate (`audit-narration`)**:
   - Run `opl_autocast_ctl.py audit-narration --narration preproduction/narration.json` before voice synthesis (`errors == 0`, clause length `<= 23` CJK chars, zero unspoken punctuation or raw ASCII acronym leaks).
2. **Voice Synthesis & Mastering Baseline**:
   - Use zero-mid-breath reference audio in reference-only `direction` mode (`prompt_text: ""`), `trim_preroll_breath: true`, and `gap_seconds: 0.30`.
   - Content-address beat audio by `sha256(model_text)` when dispatching parallel LAN GPU workers (`3` CUDA shards on 24 GiB VRAM, `0` local MPS fallback contention).
   - Verify median F0 stays inside the author profile's target register (e.g. `108–122 Hz` baritone) and mixed master loudness lands inside `-14.5 ± 0.8 LUFS` (`true_peak <= -1.0 dBFS`).
3. **Zero-Split Subtitle & Visual Layout Gate (`audit-zero-split` + `audit-episode`)**:
   - Run `opl_autocast_ctl.py audit-zero-split --srt subtitles.srt --terms subtitle_terms.yaml` (`split_violations == []`, `hanging_punctuation_violations == []`, `line_length_violations == []` at `<= 20` CJK chars/line including auto-detected numeral-quantifier compounds).
   - Run `opl_autocast_ctl.py audit-episode --project <dir> --duration-profile narrative_chapter` (`duration >= 95s`, `overlong_shots_ge_13s == []`, `cue_count >= shot_count`).
   - Cap concurrent Chromium 24fps renderers at `4` workers with `3` automatic retry attempts verifying `final.mp4` exists and `size > 100 KB`, followed by 8-frame QA grid multimodal visual inspection.
