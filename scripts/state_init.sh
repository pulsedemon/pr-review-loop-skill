#!/usr/bin/env bash
# state_init.sh: bootstrap loop state on the selected pr's head branch.
# Usage: LOOP_IDENTITY=<selection> state_init.sh <owner> <repo> <pr_number> [max_iterations] [dry_run]
# Bound resumes also require the retained LOOP_ITERATION.
# state lives under the git directory for this checkout.
#
# Exit codes (per-script ladder; the orchestrator may bucket by script):
#   0  success (state initialized, or unfinished state already exists for this PR)
#   2  usage error (wrong arg count, or dry_run not exactly true/false), or
#      invalid fresh initialization input
#   3  missing dependency (jq not on PATH)
#   4  not inside a git repo
#   5  invalid or stale state, invalid bound count, or mismatched fresh checkout
#   6  helper scripts/_adversary_caps.sh missing/unreadable or failed to
#      source (e.g., its preset-value guard tripped because ADVERSARY_CAP
#      was preset to a conflicting value), OR ADVERSARY_CAP
#      (scripts/_adversary_caps.sh) disagrees with schema maximum, OR the
#      schema cap could not be read (jq invocation failed — file missing or
#      malformed JSON — or the path is missing/null/non-numeric)
#   7  gh pr view failed for the given owner/repo/PR
#   15 bound iteration or checkout changed, an active writer owns the selection, or a
#      summary is pending

set -euo pipefail
# gh formats JSON for a terminal when either is set, which breaks parsing.
unset GH_FORCE_TTY CLICOLOR_FORCE

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <owner> <repo> <pr_number> [max_iterations] [dry_run]" >&2
  exit 2
fi

if [[ -z "${LOOP_IDENTITY+x}" ]]; then
  echo "state_init: LOOP_IDENTITY is required. Reload the skill or restart the host." >&2
  exit 2
fi

OWNER="$1"
REPO="$2"
PR="$3"
MAX_ITER="${4:-15}"
DRY_RUN="${5:-false}"
# Reject anything but the two literals. This argument gates the no-write path,
# so treating a typo ("True", "tru") as false would silently enable pushing.
DRY_RUN_FLAG=()
case "$DRY_RUN" in
  true) DRY_RUN_FLAG=(--dry-run) ;;
  false) ;;
  *)
    echo "Usage: $0 <owner> <repo> <pr_number> [max_iterations] [dry_run]" >&2
    echo "  dry_run must be exactly 'true' or 'false' (got '$DRY_RUN')." >&2
    exit 2
    ;;
esac

if ! command -v jq >/dev/null 2>&1; then
  echo "ERROR: jq is required." >&2
  exit 3
fi

if ! git rev-parse --is-inside-work-tree >/dev/null; then
  echo "ERROR: not inside a git repository." >&2
  exit 4
fi

HERE=$(cd "$(dirname "$0")" && pwd)
REPO_ROOT=$(cd "${HERE}/.." && pwd)
# Guard helper readability before sourcing. Without this, a missing or
# unreadable _adversary_caps.sh would trip `set -e` on the `.` builtin and
# exit 1 — silently bypassing the documented exit-6 ladder. Surface it as
# exit 6 (the cap-parity bucket) with a remediation hint instead.
HELPER="${HERE}/_adversary_caps.sh"
if [[ ! -r "$HELPER" ]]; then
  echo "ERROR: cannot read ${HELPER}." >&2
  echo "       The helper defining ADVERSARY_CAP is required for the schema parity check." >&2
  exit 6
fi
# Map any helper-sourcing failure (e.g. its preset-value guard rejecting a
# conflicting ADVERSARY_CAP) onto exit 6 and its remediation hint; under
# `set -e` the helper's exit 1 would bypass both.
# shellcheck source=scripts/_adversary_caps.sh
. "$HELPER" || {
  echo "ERROR: failed to source ${HELPER}." >&2
  echo "       If ADVERSARY_CAP was preset in the environment, unset it and retry." >&2
  exit 6
}
CAP_VALUE="${ADVERSARY_CAP:-<unset>}"
# Cross-check ADVERSARY_CAP against BOTH schema maxima at runtime. Reading
# only one would shift the dual-maximum invariant onto a build-time canary
# (scripts/regen_adversary_caps.py writes both maxima from one manifest
# value; tests/bats/test_adversary_cap_behavioral.bats pins behavioral
# parity), but a host checkout running state_init.sh shouldn't depend on
# the bats suite or the generator having been run — read both directly here.
# `jq -r` exits 0 and prints "null" when the path is missing; without the
# `^[0-9]+$` guard the parity check would rubber-stamp a schema where the
# cap field was renamed or removed.
for FIELD in shallow_adversary_runs shallow_approval_adversary_runs; do
  # Capture jq stderr into SCHEMA_CAP so exit 6 owns the "schema unreadable"
  # contract (file missing, malformed JSON, jq absent) rather than letting
  # `set -e` kill the script with no context. The `|| { … }` clause clears
  # `set -e` for the assignment, so the failure-handling branch runs.
  SCHEMA_CAP=$(jq -r ".properties.${FIELD}.maximum" \
    "${REPO_ROOT}/templates/state.schema.json" 2>&1) || {
    echo "ERROR: jq failed to read .properties.${FIELD}.maximum from" >&2
    echo "       ${REPO_ROOT}/templates/state.schema.json: ${SCHEMA_CAP}" >&2
    exit 6
  }
  if [[ ! "$SCHEMA_CAP" =~ ^[0-9]+$ ]]; then
    echo "ERROR: could not read .properties.${FIELD}.maximum from" >&2
    echo "       ${REPO_ROOT}/templates/state.schema.json (got: '$SCHEMA_CAP')." >&2
    echo "       The schema field may have been renamed or removed." >&2
    exit 6
  fi
  if [[ "${ADVERSARY_CAP:-}" != "$SCHEMA_CAP" ]]; then
    echo "ERROR: ADVERSARY_CAP ($CAP_VALUE) disagrees with schema maximum on ${FIELD} ($SCHEMA_CAP)." >&2
    echo "  Fix scripts/_adversary_caps.sh and/or templates/state.schema.json so they agree." >&2
    exit 6
  fi
done

GIT_DIR=$(git rev-parse --git-dir)
exec python3 "${HERE}/pr_loop_state.py" start-loop \
  --state "${GIT_DIR}/pr-loop/state.json" \
  --owner "$OWNER" \
  --repo "$REPO" \
  --pr-number "$PR" \
  --max-iterations "$MAX_ITER" \
  ${DRY_RUN_FLAG[@]+"${DRY_RUN_FLAG[@]}"}
