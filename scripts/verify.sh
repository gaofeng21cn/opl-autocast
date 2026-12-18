#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1

py_bin="${PYTHON_BIN:-python3}"
"${py_bin}" -m unittest discover -s "${repo_dir}/tests" -v
"${py_bin}" "${repo_dir}/scripts/verify_contracts.py"
if command -v node >/dev/null 2>&1 && [[ -d "${repo_dir}/media-review/node_modules" ]]; then
  (cd "${repo_dir}/media-review" && node --test test/*.test.mjs)
fi

if [[ "${1:-fast}" == "full" ]]; then
  opl_bin="${OPL_BIN:-}"
  if [[ -z "${opl_bin}" && -x "${repo_dir}/../one-person-lab/bin/opl" ]]; then
    opl_bin="${repo_dir}/../one-person-lab/bin/opl"
  elif [[ -z "${opl_bin}" ]]; then
    opl_bin="$(command -v opl || true)"
  fi
  [[ -n "${opl_bin}" && -x "${opl_bin}" ]] || { echo "OPL CLI unavailable" >&2; exit 1; }
  "${opl_bin}" pack inspect "${repo_dir}" --json >/dev/null
fi
