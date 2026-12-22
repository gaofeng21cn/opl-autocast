# OPL AutoCast (`opl-autocast`)

通用跨学科科普与人文叙事 **2.5D 立体剪纸剧场 (`papercut_theatre`)** 标准 OPL 智能体（`opl.package.v2`）。

- **本地文件归用户主权**：允许随时手工调整本地分镜脚本与动画素材；构建与混音回执通过 SHA-256 自动感知变更并重渲染。
- **自由时长、同语种配音字幕 100% 逐字同源与三层不断词红线**：支持 `40s–900s+` 任意叙事时长（单镜 `< 13.0s`）；**同语种烧录字幕与 SRT 必须由配音正文 `strip_annotations(text)` 100% 逐字逐词同源切分生成（中文段 `cues` 严禁摘要改写或删减半句；英文及拉丁/西里尔/希腊外语段下行 `subtext` 严禁缩写、省略从句或 `...` 截词；超长句一律按词界跨多条顺序字幕切分）**，由 `polish_narration_doc`、`narration_text_guard.py`、`audit-episode` 与 `emit-vault-bundle` 四道硬门禁 Fail-Closed 锁死，口播、SRT 字幕与 Canvas 画布统一执行零断词校验（`zero_split_guard.py`）。
- **公共/私有严格隔离**：通用立体剪纸原件与无词配乐位于配套扩展包 `opl-autocast-assets`；创作者专属形象与声线始终留在本地私有工作台档案中。
- 修改后请运行 `bash scripts/verify.sh fast` 与 `pytest -q` 验证。
- **多语种配音、选择性双语字幕与零溢出舞台排版**：支持 `VoxCPM2` 跨语种声纹克隆（纯外语集自动清空中文 `prompt_text`、句内 `segments` `140ms` 分语种拼接、禁用英文 CMU `{...}`）、纯外语集 100% 纯外语舞台 + 双层双语字幕、中外混用集仅外语段双语字幕，以及 `x<=1198` 卡片双行词界防溢出，详见 `docs/multilingual-production.md`。
