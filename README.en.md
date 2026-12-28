<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-autocast-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-autocast-logo.webp" />
    <img src="assets/branding/opl-autocast-logo.webp" alt="OPL AutoCast logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><strong>English</strong> | <a href="./README.md">中文</a></p>

<h1 align="center">OPL AutoCast</h1>

<p align="center"><strong>Turn primary sources and cross-disciplinary topics into reviewable, unconstrained-length 2.5D papercut narrative films.</strong></p>

OPL AutoCast is a standalone `opl.package.v2` programmatic storytelling agent for general science, mythology, classical civilizations, history, anthropology, and engineering explainers. Hand it a research question, primary texts, or an existing voiceover—it drives source research, multi-act storyboarding, neural voice alignment, 3-layer proper-noun zero-split captioning, deterministic 2.5D papercut Canvas2D animation, looped sidechain-ducked BGM mastering, and 50-point multimodal QA.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-autocast-overview.en-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-autocast-overview.en.webp" />
    <img src="assets/branding/opl-autocast-overview.en.webp" alt="OPL AutoCast six-stage workflow from primary sources and flexible scripting to voice & papercut rendering, 50-point AV review, bundle packaging, and asset curation" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## Start Right Away

> "Plan a 6-episode 2.5D papercut series (~2 minutes per episode) on the Bronze Age archaeological roots behind Greek mythology, anchored in primary texts. Show me the season arc and Episode 1 narration first."

> "Scaffold an episode project on Indian Ocean monsoon navigation and spice routes, stage the dhow and compass cutouts from the companion library, and render a reviewable draft."

> "The voiceover is approved. Run the 3-layer proper-noun zero-split check, master the looped acoustic lyre BGM with sidechain ducking to -16 LUFS, and tighten Shot 4's stage heading."

## Key Capabilities

- **Unconstrained Narrative Duration**: Built-in [duration_profiles.json](contracts/duration_profiles.json) supports `short_explainer` (40–75s), `narrative_chapter` (105–240s multi-act chapters), and `deep_documentary` (240–900s+), enforcing brisk `6.5–12.8s` per-shot pacing (`< 13.0s` hard ceiling) and seamless FFmpeg `-stream_loop -1` sidechain-ducked score mastering.
- **Standalone 2.5D Papercut Theatre Engine**: Ships the full deterministic HTML5 Canvas2D TypeScript stage kit (`window.__seek(t_seconds)`), featuring `measureText` auto-fitted headings, unobtrusive upper-right primary-source micro-captions (`drawTopScholarlyNote`), `0.99+ IoU` silhouette-locked 1:1 cross-dissolves, and 2.5-head articulated cardstock puppet rigs.
- **Unified 5-Route Multilingual & Conlang Voice Studio (`voice_engine = 3.0.0`)**: From 4 short (6–10s) smartphone Mandarin takes denoised via `DeepFilterNet3`, the `:18940` multi-plugin scheduler routes `breeze_tts_2` (`zh` + `cross_lingual_edit` `en`), `voxcpm_2` `nano_vllm` Dual-Slot Warm Separation (`yue`), and `polyglot_seedvc` (30+ foreign languages plus declarative Sindarin `sjn` & Quenya `qya` phonetic proxies in [conlang_proxies.json](runtime/workbench/data/conlang_proxies.json) with original-orthography subtitles). See [0->1 Voice Cloning Quickstart](docs/VOICE_CLONING_QUICKSTART.md).
- **3-Layer Proper-Noun & Guillemet Zero-Split Lock**: Aligns `breeze_homophone_compiler.py` deterministic homophone & `<term|PIN1 YIN2>` compilation, `zero_split_guard.py` SRT cue & guillemet (`《...》`) boundary protection, and Canvas2D V8 `Intl.Segmenter` `PROTECTED_ZH_TERMS`.
- **Interactive Media-Review MCP App & Standard Bundles**: Includes an OPL Workbench Chrome `media-review` MCP App (`ui://opl-autocast/media-review.html`) and emits SHA-256-verified `opl.content_bundle.v1` packages.
- **Longform Editorial Suite**: Adds per-format `voice.track_profiles` layering in author YAML profiles, Simplified Noto CJK SC cover font & lossless wrapping helpers, the dynamic `paper_theatre/bili_editorial` intro/chapter stage renderer, and pure-stdlib acoustic silence-valley trim snapping, zero-bleed tail verification, and seam LUFS continuity checks in `audio_baseline.py`.

## Installation & Quick Start

```bash
opl pack install opl-autocast --json
python3 runtime/cli/opl_autocast_ctl.py doctor
python3 runtime/cli/opl_autocast_ctl.py scaffold-episode \
  --output-dir ./demo_episode \
  --duration-profile narrative_chapter \
  --asset-id pandora_pithos_closed \
  --asset-id pandora_pithos_hope
```

[Installation](docs/installation.md) · [Voice Cloning Quickstart](docs/VOICE_CLONING_QUICKSTART.md) · [Architecture](docs/architecture.md) · [Production & Delivery SOP](docs/delivery-sop.md)

## Companion Library: OPL AutoCast Assets

Standard installation pairs automatically with [OPL AutoCast Assets](https://github.com/gaofeng21cn/opl-autocast-assets) (46 tri-background-verified lossless RGBA papercut cutouts across 5 categories plus a 48 kHz seamless acoustic lyre stage loop), while keeping author-specific character rigs and voice clones isolated in private workspace profiles. See [Assets Integration](docs/assets-integration.md).

## Learn More

- [Documentation Index](docs/README.md)
- [Production Policy](agent/policies/production-policy.md)
- [Workspace & Content-Matrix Adapter](docs/workspace-adapter.md) · [Containers & Cloud Run](docs/CONTAINER_AND_CLOUD_RUN.md)
- [Current Capabilities & Verification Scope](docs/status.md) · [AGENTS.md](AGENTS.md)

## License

Licensed under the Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 FengGao Lab contributors.
