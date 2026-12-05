#!/usr/bin/env bash
# write_terminal_metric.sh: complete the selected loop and append its rollup.
#
# Env: LOOP_IDENTITY, LOOP_ITERATION for the terminal decision, and TERMINAL_STATUS.
# Exit 0 completes the selected loop or skips a stale or completed selection.
# Exit 2 reports invalid input or state. An append failure leaves completion recorded.
set -euo pipefail

if [[ "${1:-}" != --recover && -z "${TERMINAL_STATUS:-}" ]]; then
  echo "write_terminal_metric: TERMINAL_STATUS must be set" >&2
  exit 2
fi
if [[ -z "${LOOP_IDENTITY+x}" ]]; then
  echo "write_terminal_metric: LOOP_IDENTITY is required. Reload the skill or restart the host." >&2
  exit 2
fi
if ! [[ "${LOOP_ITERATION:-}" =~ ^(0|[1-9][0-9]*)$ ]]; then
  echo "write_terminal_metric: LOOP_ITERATION must be a non-negative integer" >&2
  exit 2
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
GIT_DIR=$(git rev-parse --git-dir)
STATE="${GIT_DIR}/pr-loop/state.json"
if [[ ! -d "${STATE%/*}" ]]; then
  echo "write_terminal_metric: state file missing at $STATE" >&2
  exit 2
fi
if [[ "${1:-}" == --recover ]]; then
  shift
  exec python3 "${HERE}/pr_loop_state.py" recover-summary \
    --state "$STATE" --iteration "$LOOP_ITERATION" "$@"
fi
STAMP="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
exec python3 "${HERE}/pr_loop_state.py" complete-loop \
  --state "$STATE" --iteration "$LOOP_ITERATION" \
  --terminal-status "$TERMINAL_STATUS" --timestamp "$STAMP" "$@"
