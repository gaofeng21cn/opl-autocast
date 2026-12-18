# 工作台与内容矩阵适配

`runtime/native_helpers/` 同时兼容 `general_video_workbench/v2` 与 `medical_video_workbench/v2` 工作台配置，既可作为独立创作目录运行，也可无缝挂接 `opl-ops-content-matrix` 多车间内容矩阵（通过环境变量 `OPL_CONTENT_VAULT_ROOT` 指定交付金库根目录）。
