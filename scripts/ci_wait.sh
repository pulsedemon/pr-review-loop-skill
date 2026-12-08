#!/usr/bin/env bash
# ci_wait.sh: poll `gh pr checks` until checks conclude. Concludes as soon as
# any check fails (exit 1) so a failure is surfaced even while other checks are
# still pending; otherwise waits until no checks are pending (exit 0).
#
# Usage:
#   ci_wait.sh [--repo <owner>/<repo>] [--head <sha>] <pr_number> [timeout_seconds] [interval_seconds]
#
# If --repo is omitted, `gh` derives it from the current repo's `origin`.
# --head waits until the PR's head is <sha> before reading checks, so a wait
# started right after a push never reports the previous head's checks.
#
# Exit codes:
#   0: all checks passed (or only skipped)
#   1: at least one check in bucket 'fail' or 'cancel'
#   2: timed out waiting for checks to conclude
#   3: local setup error, including an unwritable CI snapshot or unusable check output
#   4: no checks ever registered (5 consecutive empty polls)
#   5: `gh` call failed (non-empty stderr); see message on stderr
#
# Writes JSON of the final check list (or error summary) to
# CI_SNAPSHOT when set, otherwise <git-dir>/pr-loop/last_ci_status.json in a repo.

set -euo pipefail
# gh formats JSON for a terminal when either is set, which breaks parsing.
unset GH_FORCE_TTY CLICOLOR_FORCE

REPO_FLAG=()
EXPECTED_HEAD=""
while [[ "${1:-}" == "--repo" || "${1:-}" == "--head" ]]; do
  if [[ $# -lt 2 ]]; then
    echo "ERROR: $1 requires an argument." >&2
    exit 3
  fi
  if [[ "$1" == "--repo" ]]; then
    REPO_FLAG=(--repo "$2")
  else
    EXPECTED_HEAD="$2"
  fi
  shift 2
done

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 [--repo <owner>/<repo>] [--head <sha>] <pr_number> [timeout_seconds] [interval_seconds]" >&2
  exit 3
fi

PR="$1"
TIMEOUT="${2:-1800}"
INTERVAL="${3:-20}"
MAX_EMPTY_POLLS=5

START=$(date +%s)

COMMAND_ERR=$(mktemp) || exit 3
trap 'rm -f "$COMMAND_ERR"' EXIT

SUMMARY_FILE="${CI_SNAPSHOT:-}"
if CHECK_GIT_DIR=$(git rev-parse --git-dir 2>"$COMMAND_ERR"); then
  if [[ -z "$SUMMARY_FILE" ]]; then
    mkdir -p "${CHECK_GIT_DIR}/pr-loop" || exit 3
    SUMMARY_FILE="${CHECK_GIT_DIR}/pr-loop/last_ci_status.json"
  fi
elif [[ ${#REPO_FLAG[@]} -eq 0 ]]; then
  cat "$COMMAND_ERR" >&2 || exit 3
  echo "ERROR: not inside a git repository and no --repo given." >&2
  exit 3
fi

write_summary() {
  [[ -n "$SUMMARY_FILE" ]] || return 0
  printf '%s' "$1" >"$SUMMARY_FILE" || return 3
}

gh_failed() {
  echo "ERROR: $1 failed:" >&2
  printf '%s\n' "$2" >&2
  GH_ERROR_SUMMARY=$(jq -n --arg e "$2" '{status:"gh_error", error:$e}') || exit 3
  write_summary "$GH_ERROR_SUMMARY"
  exit 5
}

empty_polls=0

while true; do
  NOW=$(date +%s)
  ELAPSED=$((NOW - START))
  if ((ELAPSED > TIMEOUT)); then
    echo "CI wait timed out after ${TIMEOUT}s" >&2
    write_summary '{"status":"timeout"}'
    exit 2
  fi

  if [[ -n "$EXPECTED_HEAD" ]]; then
    HEAD=$(gh pr view "$PR" ${REPO_FLAG[@]+"${REPO_FLAG[@]}"} --json headRefOid --jq .headRefOid 2>"$COMMAND_ERR") ||
      gh_failed "gh pr view" "$(cat "$COMMAND_ERR")"
    if [[ "$HEAD" != "$EXPECTED_HEAD" ]]; then
      echo "PR head is ${HEAD:-unknown}; waiting for $EXPECTED_HEAD..."
      sleep "$INTERVAL"
      continue
    fi
  fi

  # process check output even when gh reports a nonzero status.
  if RAW=$(gh pr checks "$PR" ${REPO_FLAG[@]+"${REPO_FLAG[@]}"} --json name,state,bucket,link 2>"$COMMAND_ERR"); then
    # blank output is not a check list, so it must not count toward the no-checks exit.
    if [[ "$RAW" != *[![:space:]]* ]]; then
      echo "ERROR: gh pr checks succeeded but printed no check list." >&2
      cat "$COMMAND_ERR" >&2 || true
      exit 3
    fi
  elif [[ "$RAW" != *[![:space:]]* ]]; then
    ERR_TEXT=$(cat "$COMMAND_ERR") || exit 3
    # gh reports an empty check list on stderr.
    if ! printf '%s' "$ERR_TEXT" | grep -qi 'no checks reported'; then
      gh_failed "gh pr checks" "$ERR_TEXT"
    fi
    RAW='[]'
  fi
  COUNTS=$(jq -sr '
    if length == 1 and (.[0] | type) == "array" then .[0]
    else error("expected one check array")
    end
    | map(.bucket)
    | if all(.[]; IN("pass", "skipping", "pending", "fail", "cancel")) then .
      else error("unrecognized check bucket")
      end
    | [
        length,
        (map(select(. == "pending")) | length),
        (map(select(. == "fail" or . == "cancel")) | length),
        (map(select(. == "pass")) | length)
      ]
    | @tsv
  ' <<<"$RAW") || {
    cat "$COMMAND_ERR" >&2 || true
    exit 3
  }
  IFS=$'\t' read -r TOTAL PENDING FAILED PASSED <<<"$COUNTS"

  if ((TOTAL == 0)); then
    empty_polls=$((empty_polls + 1))
    if ((empty_polls >= MAX_EMPTY_POLLS)); then
      echo "ERROR: no checks registered after ${empty_polls} consecutive polls." >&2
      write_summary '{"status":"no_checks"}'
      exit 4
    fi
    echo "No checks registered yet; waiting... (${empty_polls}/${MAX_EMPTY_POLLS})"
    sleep "$INTERVAL"
    continue
  fi
  empty_polls=0

  echo "CI: total=$TOTAL pending=$PENDING failed=$FAILED (${ELAPSED}s elapsed)"

  # Conclude on failure regardless of pending checks: a perpetually-pending
  # check must not mask a real failure into a timeout (CI_STUCK). The failure
  # is surfaced now for conversion to a fixable blocker; remaining checks are
  # re-evaluated next iteration after the fix is pushed.
  if ((FAILED > 0)); then
    write_summary "$RAW"
    echo "CI concluded with $FAILED failed checks:"
    jq -r '.[] | select(.bucket=="fail" or .bucket=="cancel") | "  - \(.name) [\(.bucket)] \(.link)"' <<<"$RAW" >&2 || {
      cat "$COMMAND_ERR" >&2 || true
      exit 3
    }
    exit 1
  fi

  if ((PENDING == 0)); then
    write_summary "$RAW"
    if ((PASSED == 0)); then
      echo "CI concluded: all checks were skipped."
    else
      echo "CI concluded: checks passed."
    fi
    exit 0
  fi

  sleep "$INTERVAL"
done
