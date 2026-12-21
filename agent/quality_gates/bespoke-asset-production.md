# Quality Gate: Bespoke Papercut & Articulated Rig Production

1. Zero forced reuse of low-fitness props or `exact_source_episode_only` multi-object platters (`blocked_platter_bleed == 0` in staged `asset_manifest.json`).
2. Every newly created `atomic_cutout` contains a single coherent subject (`reject_multi_platter=True`), exact lossless RGBA WebP (`stray_1_10 == 0`), and tri-background QA board (`qa/boards/<id>_qa.jpg`).
3. Every newly created `articulated_rig` passes joint-hierarchy validation (`opl.autocast_assets.articulated_rig.v1`) and 4-pose kinematic seam QA (`qa/rigs/<id>_poses.jpg`).
4. Private host presenter rigs remain strictly isolated in workspace `assets/authors/`.
