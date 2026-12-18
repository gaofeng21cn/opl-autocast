# 自由时长循环混音与交付目录 SOP

`mix_looped_bgm.py` 通过 FFmpeg `-stream_loop -1` + `sidechaincompress` + `loudnorm` 将 48 kHz 无词剧场配乐自动延展匹配任意成片时长（`40s` 短科普至 `15min` 深度章节），输出标准 `video.mp4`、`封面.jpg`、`subtitles.srt`、双平台文案与 `bundle.json`。
