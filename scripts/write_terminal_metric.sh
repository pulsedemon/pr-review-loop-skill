#!/usr/bin/env bash
# write_terminal_metric.sh: complete the selected loop and append its rollup.
#
# Env: LOOP_IDENTITY from setup and TERMINAL_STATUS (e.g. SUCCESS).
# Exit 0 completes the selected loop or skips a stale or completed loop.
# Exit 2 reports invalid input or state. An append failure leaves completion recorded.
set -euo pipefail

if [[ -z "${TERMINAL_STATUS:-}" ]]; then
  echo "write_terminal_metric: TERMINAL_STATUS must be set" >&2
  exit 2
fi
if [[ -z "${LOOP_IDENTITY+x}" ]]; then
  echo "write_terminal_metric: LOOP_IDENTITY is required. Reload the skill or restart the host." >&2
  exit 2
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
GIT_DIR=$(git rev-parse --git-dir)
STATE="${GIT_DIR}/pr-loop/state.json"
if [[ ! -d "${STATE%/*}" ]]; then
  echo "write_terminal_metric: state file missing at $STATE" >&2
  exit 2
fi
STAMP="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
exec python3 "${HERE}/pr_loop_state.py" complete-loop \
  --state "$STATE" --terminal-status "$TERMINAL_STATUS" --timestamp "$STAMP"
