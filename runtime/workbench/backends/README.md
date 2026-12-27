# 媒体后端目录

这里保存视频和音频后端的可移植能力定义与可复现部署入口，不保存凭据、模型权重、运行输出或某台机器的私有路径。

## 目录职责

```text
backends/
├── config/media_backends.yaml  # 通用能力与供应商协议目录
└── h3/                         # ComfyUI H3 可选部署实现
```

- 编排代码合并 `config/media_backends.yaml` 与 `workbench.yaml` 选中的 `profiles/backends/<id>.yaml`；前者持有通用能力，后者持有当前部署实例和默认值。
- 声音唯一生产后端为 `breeze_tts_2`（`voice_engine: "3.0.0"`，由 `scripts/tts_backends.py`、`tts_worker.py`、`tts_daemon.py` 统一驱动，使用 48 kHz 授权参考音频与两轮品牌锚点对）；历史 `voxcpm/` 已彻底退役移除。
- `h3/` 负责可选视频生成安装与启动实现；镜头职责、医学内容和视觉验收由 `docs/`、`content/` 与 `productions/` 的各自负责人决定。
- endpoint、模型目录和运行时路径在部署档案中指定。设备实测、NAS 挂载和临时状态只写入 `docs/local/`。
- 新用户默认本地 JS 动画，声音统一使用 `breeze_tts_2`（`3.0.0`）；模型视频为显式备选。具体部署默认由工作区选择。
- 需要模型生成时显式选择已部署且可达的 ComfyUI H3。
- H3 安装脚本和平台适配随包保留；具体执行主机、设备、地址和可调用状态由各工作区部署档案持有。
- 图像生成使用调用方会话提供的 ImageGen，不属于此后端目录；MAC 不选择或校验调用方的语言模型和图像模型。

## 标准入口

```bash
python3 scripts/media_backend.py list --pretty
python3 scripts/media_backend.py resolve --media video --pretty
python3 scripts/media_backend.py doctor --pretty
python3 scripts/workbench_config.py validate --pretty
```

能力定义见 `docs/05_多后端本地与远程运行.md`，日常生产顺序见 `docs/06_媒体后端运行SOP.md`，H3 部署细节见 `backends/h3/README.md`。
