---
name: general-video-backends
description: Coordinate VoxCPM2 narration, Whisper + jieba zero-split SRT alignment, and -stream_loop -1 sidechain-ducked BGM mastering.
---

# 神经语音合成、对齐与循环混音 (`general-video-backends`)

Coordinate VoxCPM2 narration, Whisper + jieba zero-split SRT alignment, and -stream_loop -1 sidechain-ducked BGM mastering.

- 制作总则：[production-policy.md](../../policies/production-policy.md)
- 剪纸技法：[02_立体剪纸剧场代码动画技法.md](../../../runtime/workbench/docs/02_立体剪纸剧场代码动画技法.md)
- 多语种配音与分段拼接：[multilingual-production.md](../../../docs/multilingual-production.md)（外语声段自动清空中文 `prompt_text` 走纯参考声纹克隆 + 外语 `direction`；句内 `segments` `140ms` 无损拼接；`{...}` 花括号仅限中文带调拼音；`105ms/145ms` 首尾辅音保护垫与男女声自适应 `f0_guard`）
