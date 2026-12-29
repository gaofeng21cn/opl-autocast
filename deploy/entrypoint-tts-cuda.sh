#!/usr/bin/env bash
set -euo pipefail

RUNTIME_DIR="/data/runtime"
IMAGE_SCRIPTS_DIR="/app/runtime/workbench/scripts"
IMAGE_DATA_DIR="/app/runtime/workbench/data"
IMAGE_WB_DIR="/app/runtime/workbench"

mkdir -p "${RUNTIME_DIR}/anchors" "${RUNTIME_DIR}/runs"

# Optionally sync versioned daemon/plugin scripts from the immutable image into the
# bind-mounted runtime root while preserving anchors/, runs/, and daemon_config.json.
# Runtime hot-sync via scp to the host runtime dir continues to work seamlessly.
if [[ "${OPL_TTS_SYNC_IMAGE_SCRIPTS:-1}" != "0" ]]; then
  for mod in \
    tts_worker.py \
    tts_engine_plugins.py \
    voxcpm_plugin_worker.py \
    voxcpm_plugin_backends.py \
    chatterbox_plugin_worker.py \
    tts_daemon.py \
    tts_backends.py \
    breeze_fast_depth.py \
    polyglot_seedvc.py \
    breeze_homophone_compiler.py \
    brand_rules.py \
    brand_pronunciation_gate.py \
    _opl_audio_codec.py \
    chinese_prosody_lexicon.py \
    narration_text_guard.py \
    one_take_continuity.py \
    voice_noise_guard.py \
    conlang_proxies.json; do
    src="${IMAGE_SCRIPTS_DIR}/${mod}"
    if [[ ! -f "${src}" ]]; then
      src="${IMAGE_DATA_DIR}/${mod}"
    fi
    if [[ -f "${src}" ]]; then
      tmp_dst="${RUNTIME_DIR}/.${mod}.tmp.$$"
      cp -f "${src}" "${tmp_dst}"
      mv -f "${tmp_dst}" "${RUNTIME_DIR}/${mod}"
    fi
  done
  if [[ -f "${IMAGE_WB_DIR}/worker_sub_engines.json" ]]; then
    tmp_se="${RUNTIME_DIR}/.worker_sub_engines.json.tmp.$$"
    cp -f "${IMAGE_WB_DIR}/worker_sub_engines.json" "${tmp_se}"
    mv -f "${tmp_se}" "${RUNTIME_DIR}/worker_sub_engines.json"
  fi
fi

# Fall back to code-only /opt/seed-vc inside the image if host seed-vc dir is not mounted.
if [[ ! -f "${OPL_SEED_VC_ROOT:-/data/seed-vc}/inference.py" && -f "/opt/seed-vc/inference.py" ]]; then
  export OPL_SEED_VC_ROOT="/opt/seed-vc"
fi

BREEZE_PY="${OPL_BREEZE_PYTHON:-/opt/venvs/breeze/bin/python}"
exec "${BREEZE_PY}" -u "${RUNTIME_DIR}/tts_daemon.py" \
  --device cuda \
  --host "${OPL_TTS_HOST:-0.0.0.0}" \
  --port "${OPL_TTS_PORT:-18940}" \
  --runtime-root "${RUNTIME_DIR}" \
  --model-root "${OPL_BREEZE_MODEL_DIR:-/data/checkpoints/Breeze-TTS-2}" \
  --venv-py "${BREEZE_PY}" \
  --workers "${OPL_TTS_WORKERS:-1}" \
  --max-batch-size "${OPL_BREEZE_MAX_BATCH_SIZE:-24}" \
  --idle-unload-sec "${OPL_TTS_IDLE_UNLOAD_SEC:-180}"
