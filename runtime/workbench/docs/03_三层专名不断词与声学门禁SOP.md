# 三层专名不断词与声学门禁 SOP

1. **VoxCPM2 韵律注音层**：在 `narration.json` `tts_text` 中用 `<词|PIN1 YIN2>` 锁定多音字与长专名。
2. **Whisper + Jieba 字幕原子切行层**：将专名与带书名号文献（如 `《神谱》`）注册入 `subtitle_terms.yaml`，由 `zero_split_guard.py` 强制校验零跨行断词、零悬空标点。
3. **Canvas2D `Intl.Segmenter` 保护层**：在 `src/kit/overlays.ts` 中通过 `PROTECTED_ZH_TERMS` / `registerProtectedTerms` 同步锁定画布文本切行。
