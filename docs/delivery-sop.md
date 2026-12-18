# 制作与交付 SOP

1. **脚手架创建单集**：`python3 runtime/cli/opl_autocast_ctl.py scaffold-episode --output-dir ./my_ep --duration-profile narrative_chapter`
2. **循环配乐侧链混音**：`python3 runtime/cli/opl_autocast_ctl.py mix-looped-bgm --voice voice.wav --output audio.wav`
3. **字幕零断词审计**：`python3 runtime/cli/opl_autocast_ctl.py audit-zero-split --srt subtitles.srt --terms subtitle_terms.yaml`
4. **单集节奏门禁与内容包导出**：`audit-episode` 核验无 `>= 13.0s` 静态长镜后，通过 `emit-vault-bundle` 输出标准 `opl.content_bundle.v1`。
