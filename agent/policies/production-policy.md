# OPL AutoCast Production Policy

1. **Primary-Source Fidelity**: Every episode anchors claims in primary texts, archaeological/historical records, engineering standards, or peer-reviewed science.
2. **Unconstrained Rhythm Discipline**: Episode length follows narrative depth (`40s` to `900s+`), while every individual shot stays below `13.0s` (`6.5–12.8s` target).
3. **3-Layer Zero-Split & Visual Guardrails**: Zero broken proper nouns or hanging guillemets across TTS, SRT, and Canvas2D; zero clipping or overlap in 50-point multimodal review.
4. **Public/Private Asset Separation**: Universal props live in `opl-autocast-assets`; author-exclusive rigs and voice clones stay in private workspace author profiles.
5. **Multilingual & Zero-Overflow Discipline**: Pure foreign-language editions keep 100% pure target-language stage visuals/badges with two-tier bilingual subtitles in the bottom apron and pure reference timbre cloning (`prompt_text: ""`, zero CMU `{...}` braces); code-switching editions for Chinese audiences show dual subtitles only on spoken foreign segments; all cards and pills clamp inside `x <= 1198` with balanced 2-line word-boundary wrapping (`docs/multilingual-production.md`).
