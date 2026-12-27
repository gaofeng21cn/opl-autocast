# Breeze TTS 2 (`voice_engine = 3.0.0`)

`breeze_tts_2` (`BreezeBlue/Breeze-TTS-2`) is the **sole production TTS engine** in `opl-autocast` (`WS-4090` RTX 4090 + `WS-3090` RTX 3090 CUDA cluster; zero local MPS spillover).

## Runtime Layout (on CUDA nodes)
- Production root: `~/ai/breeze-tts-prod/`
- Model checkpoint: `~/ai/breeze-tts-prod/checkpoints/Breeze-TTS-2`
- Source repo: `~/ai/breeze-tts-prod/breeze-tts`
- First-gen 48 kHz `DeepFilterNet3` clean anchors: `~/ai/breeze-tts-prod/anchors/`
- Daemon endpoint: `http://<host>:18940` (`tts_daemon.py`)

## Key Production Defaults
- `attn_implementation="sdpa"` + reference audio-token LRU cache (native `bfloat16`; never initialize `FastBreezeStreamingRuntime` or mix `BatchDepthDecoder` into `cfg=1.0` processes).
- Locked low-variance sampling presets (`PRESET_TIGHT` / `PRESET_MID`) + `GeneratedTokenRepetitionPenaltyLogitsProcessor(1.1)`.
- Deterministic homophone/brand pre-compiler (`breeze_homophone_compiler.py`) keeping display text and `subtitles.srt` 100% verbatim.
- Output 24 kHz audio resampled via polyphase filter to 48 kHz PCM and leveled via `audio_baseline.level_beat()` (`-16.5 LUFS` active-speech gated).
