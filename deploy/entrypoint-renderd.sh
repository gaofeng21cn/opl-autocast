#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == "render-config" ]]; then
  shift
  exec opl-renderd --render-config "$@"
fi

if [[ "${1:-}" == "--render-config" ]]; then
  exec opl-renderd "$@"
fi

if [[ -n "${OPL_RENDER_JOB_CONFIG:-}" ]]; then
  exec opl-renderd --render-config "${OPL_RENDER_JOB_CONFIG}" "$@"
fi

if [[ "${1:-}" == "artifactd" ]]; then
  shift
  exec opl-artifactd "$@"
fi

exec opl-renderd "$@"
