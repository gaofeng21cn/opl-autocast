# Quality Gate: Story & Theatrical Storyboard v2 (`story-directing`)

1. `preproduction/narration.json` passes `opl_autocast_ctl.py audit-narration --strict-warnings` (**100% verbatim same-language `cues` and foreign `subtext` matching spoken `text` with zero paraphrasing/condensing**, First-Person Polyglot Host framing, natural clause length, 220+ polyphone lexicon).
2. `preproduction/storyboard.json` conforms to `autocast_storyboard/v2` (`contracts/storyboard_v2.schema.json`):
   - Every shot (`6.5–12.5s`, subdivided strictly at `score.cues` boundaries when long) defines a concrete `silent_read` (`>= 10` chars), `visual_mechanism` (`theatreDirector.ts` physical apparatus or `freeform_canvas:*` bespoke Canvas2D), `camera_mode` (`>= 70%` active), and `host_blocking` (`>= 3` zones, `>= 20%` `offstage`).
3. Curates `6–8` semantically matched, non-repeating 2.5D papercut props per episode (`asset_manifest.json` passing `check_animation_assets.py`).
