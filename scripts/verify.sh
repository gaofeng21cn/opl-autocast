#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1

py_bin="${PYTHON_BIN:-python3}"
wb_pypath="${repo_dir}/runtime/workbench/scripts:${repo_dir}/runtime/native_helpers${PYTHONPATH:+:${PYTHONPATH}}"

"${py_bin}" -m unittest discover -s "${repo_dir}/tests" -v
PYTHONPATH="${wb_pypath}" "${py_bin}" -m unittest discover -s "${repo_dir}/runtime/workbench/tests" -p "test_*.py" -v
PYTHONPATH="${wb_pypath}" "${py_bin}" -m unittest discover -s "${repo_dir}/runtime/workbench/scripts" -p "test_*.py" -v
"${py_bin}" "${repo_dir}/scripts/verify_contracts.py"

if command -v node >/dev/null 2>&1; then
  if [[ -d "${repo_dir}/media-review/node_modules" ]]; then
    (cd "${repo_dir}/media-review" && node --test test/*.test.mjs)
  fi
  pt_dir="${repo_dir}/runtime/workbench/templates/animation/paper_theatre"
  if [[ -d "${pt_dir}/node_modules" ]]; then
    (cd "${pt_dir}" && node --experimental-strip-types --test tests/*.test.ts)
  elif [[ -f "${pt_dir}/tests/visualGolden6Scenes.test.ts" ]]; then
    (cd "${pt_dir}" && node --experimental-strip-types --test tests/overlays.test.ts tests/visualGolden6Scenes.test.ts)
  fi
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
