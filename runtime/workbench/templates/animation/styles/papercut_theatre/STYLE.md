# 2.5 头身立体剪纸剧场（papercut_theatre）

面向中文医学科普的升级默认视觉与演播风格。与旧版手绘水彩拼贴（`paper_collage`）的核心差异在于：用**干净立体硬卡纸层次 + 2.5 头身 Q 版分层关节偶 + V4.1 自然稳态配音**取代碎裂水彩晕染与整张静态人物图。存量 `paper_collage` 作品保持兼容不动，新建剧集与 Med Auto Cast 默认采用本风格。

## 1. 材质、色彩与舞台物理层级

- **卡纸三叠层（`drawStackedCard`）**：底层赭石/灰棕垫纸 → 中层柔灰绿夹层 → 表层高不透明暖米/奶白硬卡纸，叠边微倾（`-0.02 rad`）配软投影、虚线手缝内框、微粒纸纤维（`fillPaperGrain`）及斜贴锯齿和纸胶带（`drawWashiTape`）。
- **语义配色克制统一**：薄荷浅绿诊室墙板 + 奶白/米白卡片 + 松绿主题/护航（`#185549`）+ 珊瑚砖红风险/炎症/应急（`#a93624` / `#c8513c`）+ 深胡桃木桌台与地板暗带（承载底部 `38px` 白字黑边字幕高对比基底）。
- **景别与桌具物理真实性（严防透视错位）**：
  - **人物近景镜**：使用 `drawPapercutCloseClinicRoom`（无地板纯浅绿墙板 + 护墙线 + 立体植物挂画）配 `drawPapercutDesk`（贴底全宽实心木质前景桌 `clipBottomY`），半身 `示例主讲`（`persona_example_papercut_desk_v1`）稳落桌后，严禁配带腿镂空桌。
  - **人物全身镜**：使用 `drawPapercutClinicFullRoom`（木地板 + 踢脚线 + 采光窗）配 `drawPapercutStandingDesk`（四腿实落木地板带接地投影），2.5 头身站立 `示例主讲`（`persona_example_papercut_fullbody_v1`，头高占总站高约 `41.8%`，稳踩 `FLOOR` 并带椭圆形接地影与墙面软影）；桌面实体道具必须完全位于高悬卡片下缘之下并各自带接触阴影，字幕区不得遮挡鞋底与桌腿底影。

## 2. 2.5 头身分层纸偶与 12fps 拍二停格表演

- **核心特征锁定**：`示例主讲` 保留圆润黑框眼镜、齐下巴内扣黑短发+刘海、白大褂+青绿内搭、左手腕方形紫表（面向左时居近侧腕，面向右时居远侧腕并随 `armFarUpperRot` / `restRot` 自然露出或垂放体侧）。
- **关节驱动与 `sourceFacesRight` 适配**：统一通过 `src/kit/puppetRig.ts`（`solvePuppetPose` + `drawPuppetRig`，`quantizeFps: 12` 拍二定格）驱动。`rig.json` 面向右时标 `"sourceFacesRight": true`，由 `resolveTargets` 自动翻转局部转角符号；全身站立采用静态 `lowerBody` 接地并与 `torso` 腹腰下摆重叠防止弯腰开裂。
- **反穿帮铁律（实证定型版）**：
  - **近景 `papercut_desk`**：严禁胸前竖拳（避免形近拳块的 `remind`），统一采用 `read_down -> open_palm` 张指摊掌讲解；设 `clipBottomY = deskTopY + 8` 配合下沉站位（约 `y=586, w=376`），将闲置远侧手腕藏于实木桌挡板后方，彻底杜绝胸前双掌重叠。
  - **全身 `papercut_fullbody`**：通过 `PuppetBeat` 的 `armFarUpperRot` 将带紫表的远侧臂放松垂落至右胯侧，与近侧臂拉开 `>= 120px` 高度落差；`point_card` 单臂自肩肘外伸并以 `~26°–28°` 斜向右上明确指向高悬卡片，远离下巴胸口且在 360px 缩略图保持两手分明。
  - **平视实体桌面道具与立牌**：道具对照（如双色吸入器）彻底撤除墙面圆形贴盘与外层白框，直接将道具与多层厚度剪纸立体文字/问号落于温润木桌面并补接触影；新增桌面折页/小立牌严禁悬空贴墙或被平铺折页压挡底座，须置于裸露桌面并用深色梯形底座+右后方 A 字支架折翼+桌面斜投影坐实。
  - **节奏、浅墙墨字对比与小屏字号**：并列/双错落反例卡首帧即双双入场消除右下大片空等；近景诊桌（`deskTopY ≈ 510`）上方浅绿墙面区（`y <= 480`）的收尾文字必须采用深松墨色 `#163f3a`（严禁使用浅奶色 `cream` `#fff4dc` 造成墙面低对比隐字）；次级胶囊与桌签字号统一 `>= 29–31px`（@1280x720）确保 360px 清晰；重渲前先清理旧 `qa/preview-*`，终检读取最新 `qa/preview-<timestamp>/` 非 `--clean` 预览（`primary_view === "final"`）并满足 50 分制 `>= 40/50`、单项 `>= 7/10`、零硬伤。
  - **图集-骨架 UV 边界锁死与 1:1 病理配对资产标准**：2.5 头身分层纸偶必须严格成套绑定 `1225×1313` `papercut-atlas.png` 与 `papercut-rig.json`（严禁混入旧 `1024×1024` `puppet-atlas.png` 导致躯干/四肢 UV 越界被裁，构建期由 `first_draft_preflight.py` `puppet_rig_atlas_bounds_mismatch` 硬拦截）；新增 2.5D 卡纸剪纸道具统一按纯 `#FF00FF` 洋红底、零文字、四周 `>= 75px` 安全留白生成并经消溢色与 `alpha <= 10 -> 0` 清噪，同器官正常/病变对（`paired_organ_pathology`）强制采用「基准图 → 锁外轮廓像素级 EDIT」双步生成并实测 **Alpha IoU `>= 0.998`** 后入库。

## 3. 360px 移动端排版与 V4.1 自然稳态声线规范

- **顶栏与字号**：屏幕左上角固定 `示例主讲` 徽章，顶栏胶囊标题（`drawPapercutHeading`）严格从 `x = 158 >= 146` 起排；卡片正文用粗体无衬线（`PingFang SC` / `Hiragino Sans GB`）配高不透明柔白卡片，否定语义明确写作「不等于」而不用 `≠`。
- **中文分词字幕折行**：前端 `overlays.ts` 与后端 `build_episode_timelines.py` 统一保护医学双/多字词与关键虚词（`骨盆`、`骨盆韧带`、`才是`、`免疫球蛋白`、`抗组胺药`、`维生素D`），禁止在词内部或单个“才/的/不”后硬拆换行。
- **配音基线（V4.1 Ultimate Cloning）**：默认绑定作者档案 `voice.style_profiles.papercut_theatre`（`10.9s` 纯净中文干声 `voice_reference_clean_10s.wav` + `prompt_text` 续写锁音区、`cfg_value: 1.9`、`pitch_shift_ratio: 1.0` 禁用 `asetrate` 共振峰失真、开启 `f0_guard` 尖音自动重抽 + 逐段响度均衡、句间 `gap_seconds: 0.28` + `-16 LUFS` 归一化，混音叠加轻柔科普配乐）。
- **参考模块与审看边界**：舞台与角色驱动原语沉淀在 `templates/animation/paper_theatre/src/kit/{papercutStage.ts, puppetRig.ts}`；通用组件通过测试和构图验收，每集具体医疗语义与人工终审（`full_listening`、`pronunciation_review`、`clinical_review`）仍独立按集把关。
