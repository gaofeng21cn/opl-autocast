#!/usr/bin/env bash
set -euo pipefail

RUNTIME_DIR="/data/runtime"
IMAGE_SCRIPTS_DIR="/app/runtime/workbench/scripts"

mkdir -p "${RUNTIME_DIR}/anchors" "${RUNTIME_DIR}/runs"

export OPL_TTS_CONTAINERIZED=1
export OPL_TTS_IMMUTABLE_CODE="${OPL_TTS_IMMUTABLE_CODE:-1}"

# Prefer clean code-only `/opt/seed-vc` inside the image with host weights mounted at `/opt/seed-vc/checkpoints`
# (or legacy `/data/seed-vc/checkpoints` via `OPL_SEED_VC_CHECKPOINTS_DIR`).
if [[ -f "/opt/seed-vc/inference.py" ]]; then
  export OPL_SEED_VC_ROOT="/opt/seed-vc"
  if [[ -z "${OPL_SEED_VC_CHECKPOINTS_DIR:-}" ]]; then
    if [[ -d "/opt/seed-vc/checkpoints" ]] && [[ -n "$(ls -A /opt/seed-vc/checkpoints 2>/dev/null || true)" ]]; then
      export OPL_SEED_VC_CHECKPOINTS_DIR="/opt/seed-vc/checkpoints"
    elif [[ -d "/data/seed-vc/checkpoints" ]]; then
      export OPL_SEED_VC_CHECKPOINTS_DIR="/data/seed-vc/checkpoints"
    fi
  fi
elif [[ -f "${OPL_SEED_VC_ROOT:-/data/seed-vc}/inference.py" ]]; then
  export OPL_SEED_VC_ROOT="${OPL_SEED_VC_ROOT:-/data/seed-vc}"
fi

BREEZE_PY="${OPL_BREEZE_PYTHON:-/opt/venvs/breeze/bin/python}"
exec "${BREEZE_PY}" -u "${IMAGE_SCRIPTS_DIR}/tts_daemon.py" \
  --device cuda \
  --host "${OPL_TTS_HOST:-0.0.0.0}" \
  --port "${OPL_TTS_PORT:-18940}" \
  --runtime-root "${RUNTIME_DIR}" \
  --worker-py "${IMAGE_SCRIPTS_DIR}/tts_worker.py" \
  --model-root "${OPL_BREEZE_MODEL_DIR:-/data/checkpoints/Breeze-TTS-2}" \
  --venv-py "${BREEZE_PY}" \
  --workers "${OPL_TTS_WORKERS:-1}" \
  --max-batch-size "${OPL_BREEZE_MAX_BATCH_SIZE:-24}" \
  --idle-unload-sec "${OPL_TTS_IDLE_UNLOAD_SEC:-600}" \
  --default-backend "${OPL_TTS_DEFAULT_BACKEND:-breeze_tts_2}"
