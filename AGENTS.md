# OPL AutoCast (`opl-autocast`)

通用跨学科科普与人文叙事 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 标准 OPL 智能体（`opl.package.v2`）。

- **本地文件归用户主权**：允许随时手工调整本地分镜脚本与动画素材；构建与混音回执通过 SHA-256 自动感知变更并重渲染。
- **自由时长、同语种配音字幕 100% 逐字同源与三层不断词红线**：支持 `40s–900s+` 任意叙事时长（单镜 `< 13.0s`）；**同语种烧录字幕与 SRT 必须由配音正文 `strip_annotations(text)` 100% 逐字逐词同源切分生成（中文段 `cues` 严禁摘要改写或删减半句；英文及拉丁/西里尔/希腊外语段下行 `subtext` 严禁缩写、省略从句或 `...` 截词；超长句一律按词界跨多条顺序字幕切分）**，由 `polish_narration_doc`、`narration_text_guard.py`、`audit-episode` 与 `emit-vault-bundle` 四道硬门禁 Fail-Closed 锁死，口播、SRT 字幕与 Canvas 画布统一执行零断词校验（`zero_split_guard.py`）。
- **公共/私有严格隔离**：通用立体剪纸原件与无词配乐位于配套扩展包 `opl-autocast-assets`；创作者专属形象与声线始终留在本地私有工作台档案中。
- **状态中枢 Campaign / Lease 强绑定红线 (`v3_batch_lease_gate.py`)**：当 V3 状态中枢守护进程持有 `matrix_v3.sqlite.writer.lock` 时，任何批量（`>= 2` 集）GPU 配音（`fleet_cuda_pool.py`）与集群渲染（`renderd_cluster_client.py`）必须通过 `:18950` `StateHubClient` 注册 Campaign 并认领活跃 `work_lease`（`lease_id` / `OPL_ACTIVE_V3_LEASE_ID`）；严禁编写绕过状态中枢的 `/tmp/*.py` 影子批处理状态机，且禁止对 `.venv/bin/python` 软链调用 `Path.resolve()`（须用 `os.path.abspath` 保留 `pyvenv.cfg`）。
- 修改后请运行 `bash scripts/verify.sh fast` 与 `pytest -q` 验证。
- **多语种配音、选择性双语字幕与零溢出舞台排版**：支持 `VoxCPM2` 跨语种声纹克隆（纯外语集自动清空中文 `prompt_text`、句内 `segments` `140ms` 分语种拼接、禁用英文 CMU `{...}`）、纯外语集 100% 纯外语舞台 + 双层双语字幕、中外混用集仅外语段双语字幕，以及 `x<=1198` 卡片双行词界防溢出，详见 `docs/multilingual-production.md`。
- **长片精编基座能力（Editorial Suite）**：`render_narration.py` 支持作者 YAML `voice.track_profiles` 分形态声纹叠层；`compose_episode_cover.py` 统一提供简体思源字体解析（`load_cjk_font`）与无损标题折行（`wrap_subtitle_lossless`）；`templates/animation/paper_theatre/bili_editorial` + `render_bili_editorial_stage.py` 提供无框纪录片级动态片头/章节卡舞台（`OPL_PLAYWRIGHT_PATH` 可配）；`audio_baseline.py` 内建 `20ms` RMS 静默谷底裁切吸附（`snap_trim_end_to_silence_valley`）、零尾音漏音门禁（`verify_trim_tail_no_speech_bleed`）与接缝响度连续性校验（`verify_audio_seam_continuity`）。
- **封面初稿多版式防撞与文案卫生基线**：`compose_episode_cover.py` 默认使用 `2026-12-25-editorial-v5-diverse-4x3`（6 版式 × 8 色板 + `avoid_cover_paths` 感知避让，目标 `dHash >= 16/64`、RGB 余弦相似度 `< 0.90`）；`autocast_v2_rebuilder.py` 按集独立播种开场与运镜多样性，杜绝跨集开场雷同；`chinese_prosody_lexicon.py` 与 `build_release_packages.py` 自动治愈词中错逗点、重复替换短语与双份免责声明。
- **叙事木偶与连环画长视频引擎（`solo_storyteller` / `cantonese_storyteller` / `solo_standup`）**：单人长视频体裁走固定空间锚点（`storyteller_desk*` / `standup_mic*` / `standup_spotlight_center`）、程序化群演纸偶（`storyPuppets.ts`）、连环画递进板（`drawComicPanelStrip`）、戏台大幕（`drawStoryPuppetTheatreStage`）、戏剧运镜（`cameraPunchIn` / `cameraImpactShake` / `cameraComicPanelSweep`）、严格医疗资产隔离（`narrative_strict_quarantine`）与 `score.json` 拟音事件接线；详见 `docs/NARRATIVE_PUPPET_STORYBOOK_ENGINE_SSOT.md`。
