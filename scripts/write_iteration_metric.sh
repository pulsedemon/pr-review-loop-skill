#!/usr/bin/env bash
# write_iteration_metric.sh: append the latest iteration metric for the selected loop.
#
# Reads <git-dir>/pr-loop/state.json and constructs the per-iteration metric
# record from history[-1] and top-level counters under the state lock.
#
# Env (caller-set):
#   LOOP_IDENTITY, ITERATION (the iteration just appended).
#
# Exit codes:
#   0   — line appended or stale loop or iteration skipped.
#   2   — usage error (missing env, state file absent, invalid iteration),
#         OR state validation error from scripts/pr_loop_state.py
#         (malformed JSON, invalid nested types, bad timestamps/iteration, etc.).
#   Other non-zero — forwarded from append_metric.py. The caller (loop
#   orchestrator) is responsible for logging and continuing per SKILL.md
#   §4i ("a missing metric record is preferable to losing the iteration"),
#   not this script.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$(git rev-parse --git-dir)/pr-loop/state.json"

if ! [[ "${ITERATION:-}" =~ ^[1-9][0-9]*$ ]]; then
  echo "write_iteration_metric: ITERATION must be a positive integer" >&2
  exit 2
fi
if [[ ! -f "$STATE" ]]; then
  echo "write_iteration_metric: state file missing at $STATE" >&2
  exit 2
fi

exec python3 "${HERE}/pr_loop_state.py" record-iteration-metric \
  --state "$STATE" \
  --iteration "$ITERATION" \
  --timestamp "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
