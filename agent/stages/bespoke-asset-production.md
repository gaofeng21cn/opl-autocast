# Stage: Bespoke Papercut & Articulated Rig Production (`bespoke-asset-production`)

Execute per-episode semantic asset fitness audit (`opl-autocast-assets/tools/audit_episode_fitness.py`) immediately after `story-directing` and BEFORE `media-production`:

1. **Reuse Only When Fit (Zero Forced Reuse)**:
   - Reuse existing `atomic_cutout`, `articulated_rig`, `modular_part`, or `morph_pair_member` entries from `opl-autocast-assets` ONLY when they genuinely match the episode's exact artifact, historical era, and mechanism (`fitness_score >= 4.0`).
   - Block legacy multi-object `composite_platter` (`reuse_policy: "exact_source_episode_only"`) from cross-topic reuse so unrelated side props never leak onto the stage.
2. **Uncapped Bespoke Asset & Skeletal Rig Creation**:
   - Creating bespoke cutouts and multi-part skeletal/kinetic rigs is a first-class step of every episode — never cap new asset creation to chase an artificial reuse ratio.
   - Design new assets natively for future composability:
     - **`atomic_cutout`**: Strictly one coherent single subject per file with calibrated `ground` / `top` / `sockets` anchors so parts snap cleanly together via `drawComposableAssembly`.
     - **`articulated_rig`** (`opl.autocast_assets.articulated_rig.v1`): Separate moving parts (gears, pendulums, dragon jaws, ship hulls + sails + oars, creature mantles + tentacles/wings) onto a clean RGBA sprite atlas + `rig.json` animated via `drawArticulatedRig`.
     - **`morph_pair`**: Lock outer silhouettes (`IoU >= 0.95`) across `from_asset_id -> to_asset_id` for climax myth-to-history or artifact-to-field reveals.
3. **Tri-Background & Multi-Pose QA**:
   - Pack through `tools/pack_papercut_asset.py` (`cwebp -lossless -exact -q 100`, `alpha <= 10 -> 0` zero-fringe defringe), inspect `qa/boards/<id>_qa.jpg` and `qa/rigs/<id>_poses.jpg` multimodally, stage into the episode project, and precipitate universal assets back into `opl-autocast-assets`.
