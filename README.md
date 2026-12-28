<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-autocast-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-autocast-logo.webp" />
    <img src="assets/branding/opl-autocast-logo.webp" alt="OPL AutoCast logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><a href="./README.en.md">English</a> | <strong>中文</strong></p>

<h1 align="center">OPL AutoCast</h1>

<p align="center"><strong>突破短视频时长束缚，将通识科普、神话历史与工程博物主题做成可审看的 2.5D 立体剪纸叙事动画。</strong></p>

OPL AutoCast 是遵循 `opl.package.v2` 标准的通用跨学科科普与人文叙事动画智能体。给它研究主题、一手文献或已有旁白，它可以从原典考据、自由时长分幕编剧一路推进到神经语音合成、三层专名零断词字幕对齐、2.5D 立体剪纸代码动画渲染、循环侧链配乐混音与 50 分制多模态审看包交付。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-autocast-overview.en-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-autocast-overview.en.webp" />
    <img src="assets/branding/opl-autocast-overview.en.webp" alt="OPL AutoCast 从原典考据、自由时长编剧、配音与立体剪纸动画合成、50分制审校到标准内容包交付与素材沉淀的六阶段流程" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## 直接这样开始

说明你想讲清楚的主题、目标受众与期望篇幅（既可以是 60 秒快节奏通识短片，也可以是 2–15 分钟的多幕历史/科学叙事章节）：

> “围绕古希腊神话背后的青铜时代考古证据规划一季 6 集立体剪纸长片，每集 2 分钟左右，锚定一手文献，先给我分集大纲与第一集口播稿。”

> “在当前空目录初始化一集关于大航海时代香料航线与季风规律的 2.5D 立体剪纸动画工程，从素材库导入三角帆船与罗盘原件，先出分镜与审看预览。”

> “这一集的旁白已经确认。请校验专名与书名号零断词，自动循环古典里拉琴配乐做侧链闪避混音，并修正第 4 镜的标题排版。”

## 核心特性与工程基线

- **自由时长叙事制式**：通过 [duration_profiles.json](contracts/duration_profiles.json) 原生支持 `short_explainer`（40–75s）、`narrative_chapter`（105–240s 多幕叙事章节）与 `deep_documentary`（240–900s 深度纪录长片），单镜跨度严格控制在 `6.5–12.8s`（杜绝 `>= 13.0s` 静态长镜），配乐通过 FFmpeg `-stream_loop -1` 与侧链闪避自动贴合任意成片时长。
- **2.5D 立体剪纸剧场 (`papercut_theatre`) 独立组件库**：内置完整的 TypeScript/Canvas2D 确定性时间寻址舞台引擎（`window.__seek(t_seconds)`），含 `measureText` 自适应防裁切标题、右上角半透明原典文献微注（`drawTopScholarlyNote`）、`0.99+ IoU` 锁轮廓 1:1 状态叠化以及 2.5 头身关节纸偶骨骼驱动。
- **五路全语种与人造语声音克隆工作室 (`voice_engine = 3.0.0`)**：仅需手机录制 4 段 6–10 秒中文无损原声并经 `DeepFilterNet3` 去噪与声学硬门禁入库，即可通过 `:18940` 统一多插件守护进程解锁 `breeze_tts_2`（普通话 `zh` + 跨语种指令英语 `en`）、`voxcpm_2` `nano_vllm` 双槽分离暖引子（粤语 `yue`）与 `polyglot_seedvc`（30+ 现实外语 + [conlang_proxies.json](runtime/workbench/data/conlang_proxies.json) 声明式辛达语 `sjn` / 昆雅语 `qya` 音系代理，字幕保留原拼写），详见 [0→1 声音克隆快速上手指南](docs/VOICE_CLONING_QUICKSTART.md)。
- **三层专名与书名号零断词锁**：打通 `breeze_homophone_compiler.py` 确定性同音字与 `<词|PIN1 YIN2>` 兼容编译、`zero_split_guard.py` 字幕原子词组与书名号防悬空切行校验，以及画布 V8 `Intl.Segmenter` 保护词表，根治跨学科长专名被切碎的问题。
- **交互式审片小应用与开放交付包**：自带遵循 OPL 壳画分离规范的 `media-review` MCP 审片应用，完片输出含精确 SHA-256 的 `opl.content_bundle.v1`（`video.mp4`、`封面.jpg`、`subtitles.srt` 与双平台文案）。
- **长片精编基座（Longform Editorial Suite）**：支持作者 YAML `voice.track_profiles` 分形态声纹叠层、简体思源封面字体解析与无损折行、`paper_theatre/bili_editorial` 动态片头/章节卡舞台，以及基于 `20ms` RMS 曲线的静默谷底裁切吸附、零尾音漏音与接缝响度连续性门禁（`audio_baseline.py`）。

## 安装与快速体验

在 OPL 软件中心一键安装 **OPL AutoCast**，或通过命令行运行：

```bash
opl pack install opl-autocast --json
python3 runtime/cli/opl_autocast_ctl.py doctor
python3 runtime/cli/opl_autocast_ctl.py scaffold-episode \
  --output-dir ./demo_episode \
  --duration-profile narrative_chapter \
  --asset-id pandora_pithos_closed \
  --asset-id pandora_pithos_hope
```

[安装与环境准备](docs/installation.md) · [0→1 声音克隆快速上手](docs/VOICE_CLONING_QUICKSTART.md) · [架构与三层不断词设计](docs/architecture.md) · [制作与交付 SOP](docs/delivery-sop.md)

## 配套素材库：OPL AutoCast Assets

标准安装会自动关联配套公开素材库 [OPL AutoCast Assets](https://github.com/gaofeng21cn/opl-autocast-assets)（收录五大类无损 RGBA 立体剪纸原件、1:1 叠化对、三底色质检板与 48 kHz 无词剧场配乐）；创作者专属形象与克隆声线由本地私有档案独立挂载，互不混染。[素材库接入说明](docs/assets-integration.md)

## 进一步了解

- [文档索引](docs/README.md)：全仓文档分工与验证入口。
- [制作政策](agent/policies/production-policy.md)：原典考据、镜头节奏、视听门禁与公私资产边界。
- [立体剪纸剧场技法](runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)：Canvas2D 舞台、叠化与原典微注规范。
- [三层专名不断词与声学门禁](runtime/workbench/docs/03_三层专名不断词与声学门禁SOP.md)：多音字、书名号与字幕切行校验。
- [工作台与矩阵适配](docs/workspace-adapter.md) · [容器与 Cloud Run 部署](docs/CONTAINER_AND_CLOUD_RUN.md) · [当前能力与验证范围](docs/status.md) · [AGENTS.md](AGENTS.md)

## 许可

Apache License 2.0，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。Copyright 2026 FengGao Lab contributors。
