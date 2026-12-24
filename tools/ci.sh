#!/usr/bin/env bash
# The CI pipeline (spec 14.3). The workflow runs one job at a time with --job.
#
#   bash tools/ci.sh                every job; the macos job only on a Mac
#   bash tools/ci.sh --python-only  only the python job
#   bash tools/ci.sh --job NAME     one job: python, web, e2e, docs-truth or macos
#
# A part whose folder or tools/ script does not exist yet passes with a notice.
set -euo pipefail
cd "$(dirname "$0")/.."

# No uv command here may change uv.lock.
export UV_FROZEN=1

usage() {
  echo "usage: bash tools/ci.sh [--python-only | --job python|web|e2e|docs-truth|macos]" >&2
  exit 2
}

notice() {
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::notice::$*"
  else
    echo "notice: $*"
  fi
}

run() {
  echo "+ $*"
  "$@"
}

# Exit code 5 means that pytest collected no tests.
run_pytest() {
  local code=0
  run uv run pytest "$@" || code=$?
  if [ "$code" -eq 5 ]; then
    notice "pytest collected no tests"
    return 0
  fi
  return "$code"
}

# run_tool SCRIPT [ARGUMENT...]
run_tool() {
  if [ ! -f "$1" ]; then
    notice "$1 does not exist yet, skipped"
    return 0
  fi
  run uv run python "$@"
}

job_python() {
  run uv sync --frozen
  run uv run ruff check .
  run uv run ruff format --check .
  run uv run mypy --strict src
  run_pytest -m "not macos and not live" --cov=homesentinel --cov-fail-under=85
}

job_web() {
  if [ ! -d web ]; then
    notice "web/ does not exist yet, web job skipped"
    return 0
  fi
  run npm --prefix web ci
  run npm --prefix web run lint
  run npm --prefix web run typecheck
  run npm --prefix web run test -- --run --coverage
  run npm --prefix web run build
}

job_e2e() {
  if [ ! -d web/e2e ] || [ -z "$(find web/e2e -type f -name '*.spec.*')" ]; then
    notice "web/e2e has no spec files yet, e2e job skipped"
    return 0
  fi
  run uv sync --frozen
  run npm --prefix web ci
  run npm --prefix web run build
  run_tool tools/build_web.py
  cd web
  run npx playwright install --with-deps chromium webkit
  run npx playwright test
  cd ..
}

job_docs_truth() {
  run uv sync --frozen
  run_tool tools/gen_openapi.py --check
  run_tool tools/gen_reference.py --check
  run_tool tools/check_docs_truth.py
  run_tool tools/scan_secrets.py .
}

job_macos() {
  run uv sync --frozen
  run_pytest -m "macos and not live" -q
}

case "${1:-}" in
  "")
    [ $# -eq 0 ] || usage
    job_python
    job_web
    job_e2e
    job_docs_truth
    if [ "$(uname -s)" = Darwin ]; then
      job_macos
    else
      notice "not on macOS, macos job skipped"
    fi
    ;;
  --python-only)
    [ $# -eq 1 ] || usage
    job_python
    ;;
  --job)
    [ $# -eq 2 ] || usage
    case "$2" in
      python) job_python ;;
      web) job_web ;;
      e2e) job_e2e ;;
      docs-truth) job_docs_truth ;;
      macos) job_macos ;;
      *) usage ;;
    esac
    ;;
  *) usage ;;
esac
echo "ci.sh: passed"
