# Quality Gate: Story & Theatrical Storyboard v2 (`story-directing`)

1. `preproduction/narration.json` passes `opl_autocast_ctl.py audit-narration --strict-warnings` (**100% verbatim same-language `cues` and foreign `subtext` matching spoken `text` with zero paraphrasing/condensing**, First-Person Polyglot Host framing, natural clause length, 220+ polyphone lexicon).
2. `preproduction/storyboard.json` conforms to `autocast_storyboard/v2` (`contracts/storyboard_v2.schema.json`):
   - Every shot (`6.5–12.5s`, subdivided strictly at `score.cues` boundaries when long) defines a concrete `silent_read` (`>= 10` chars), `visual_mechanism` (`theatreDirector.ts` physical apparatus or `freeform_canvas:*` bespoke Canvas2D), `camera_mode` (`>= 70%` active), and `host_blocking` (`>= 3` zones, `>= 20%` `offstage`).
3. Curates `6–8` semantically matched, non-repeating 2.5D papercut props per episode (`asset_manifest.json` passing `check_animation_assets.py`).
4. For `evidence_policy: "required"` domains/accounts (`subtitle_engine >= 2.7.0` + `stage_engine >= 2.7.0`): `narration.json` / `.season.json` declares `2–4` link-free compact Vancouver `references[]`, substantive beats (`B02..Bn-1`) carry Rule #195 OCR-compliant `evidence_ref` (`<= 48` chars) without polluting spoken `tts_text`, `shots[-1]` stages `drawEvidenceDossierCard`, and platform copy appends a link-free `参考文献：` block (enforced fail-closed by `audit-narration` and `season register`).

