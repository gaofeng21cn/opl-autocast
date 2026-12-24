# OPL AutoCast Pluggable Animation Engines (`runtime/engines/`)

Every subdirectory containing `engine.manifest.json` is auto-discovered by both:
- Rust daemon: `runtime/opl-renderd/src/engines.rs` (`opl-renderd >= 0.6.0`)
- Python registry & hybrid orchestrator: `runtime/workbench/scripts/engine_registry.py`

External independent engine repositories can also be mounted without modifying core code via `OPL_ENGINE_PLUGIN_PATHS=/path/to/plugins_a:/path/to/plugins_b`.

For the authoritative `v3.0` evolution contract (custom scene script hosting, thin SDKs, `theme_tokens/v1`, unified stage chrome & Alpha compositor, `time_offset_sec` slicing, and cluster parallel dispatch), see [../../docs/MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md](../../docs/MULTI_ENGINE_ANIMATION_ARCHITECTURE_SSOT.md).

## Two Universal Protocols

1. **`raw_rgba_stream`**: Producer prints strictly `[u32le frameIndex][W*H*4 RGBA bytes]` to `stdout` (logs to `stderr`). Piped straight into `opl-renderd`'s 4-slot double buffer -> parameterized inline `Qa50Accumulator` -> hardware encoder (`h264_videotoolbox` / `hevc_nvenc`).
2. **`clip_render`**: Producer writes a high-bitrate intermediate video to `cfg.clip_out` (for engines with native renderers like ManimCE or Blender). `opl-renderd` decodes it through the exact same `Qa50Accumulator` and hardware muxer.

## Built-in Plugins

| `engine_id` | Protocol | Maturity | Stack |
| :--- | :--- | :--- | :--- |
| `papercut_theatre` | `raw_rgba_stream` (warm pool) | `production` | Skia persistent worker pool + 2.5D cardstock stage |
| `motion_editorial` | `raw_rgba_stream` | `beta` | `skia-canvas` + `roughjs` + `d3-scale`/`d3-shape` |
| `soft_rig_2d` | `raw_rgba_stream` | `beta` | `skia-canvas` Bezier spine + closed-form spring physics |
| `manim_mechanism` | `clip_render` | `beta` | ManimCE 0.22 + Pango CJK (zero `dvisvgm` dependency) |
| `three_npr_3d` | `raw_rgba_stream` | `beta` | Playwright WebGL + Three.js Toon/Outline + binary WS |
| `blender_gp3` | `clip_render` | `experimental` | Headless Blender 5.3 + Grease Pencil 3 + Geometry Nodes |
| `hybrid_flf_broll` | `raw_rgba_stream` | `experimental` | Text-free watercolor/FLF plates + deterministic Skia HUD |
