#!/usr/bin/env bash
# fetch_ci_log.sh: fetch the last N lines of the failing log for a named check.
#
# Usage:
#   fetch_ci_log.sh <pr_number> <check_name> [lines]
#
# Defaults: lines=50.
#
# Resolves the run/job IDs from the check's `link` field in `gh pr checks`,
# then invokes `gh run view --log-failed [--job <job_id>]` and tails the
# last <lines> lines. Output goes to stdout; errors to stderr.
#
# requires: gh >=2.50.0 for `gh pr checks --json name,link,bucket`.
#
# Must be run from a checkout of the PR's repository. `gh pr checks` is
# invoked without `--repo`, so it resolves the PR via the current directory's
# git remote. Step 2 of the skill (clean checkout on the PR head branch)
# guarantees this.
#
# Exits:
#   0: log fetched (may be empty if gh produced nothing)
#   1: usage or local setup error, including failure to process check JSON
#   2: `gh` CLI missing (CI-tooling class, not a harness bug)
#   3: the failed check has no link, or its link could not be parsed into a run ID
#   4: `gh run view` failed
#   5: no failed/cancelled check with the given name, or no check output

set -euo pipefail
# gh formats JSON for a terminal when either is set, which breaks parsing.
unset GH_FORCE_TTY CLICOLOR_FORCE

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <pr_number> <check_name> [lines]" >&2
  exit 1
fi

PR="$1"
CHECK_NAME="$2"
LINES="${3:-50}"

if ! [[ "$LINES" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: lines must be a positive integer, got: $LINES" >&2
  exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
  echo "ERROR: jq is required." >&2
  exit 1
fi
if ! command -v gh >/dev/null 2>&1; then
  echo "ERROR: gh is required." >&2
  exit 2
fi

GH_ERR=$(mktemp) || exit 1
trap 'rm -f "$GH_ERR"' EXIT

# process check output even when gh reports a nonzero status.
RAW_CHECKS=$(gh pr checks "$PR" --json name,link,bucket 2>"$GH_ERR") || true
if [[ "$RAW_CHECKS" != *[![:space:]]* ]]; then
  echo "ERROR: could not read checks for PR #$PR (gh returned no JSON)." >&2
  cat "$GH_ERR" >&2 || exit 1
  exit 5
fi
# prints `link=<link>` for the first matching check, so an empty link stays
# distinguishable from no match.
MATCH=$(jq -sr --arg n "$CHECK_NAME" '
  if length == 1 and (.[0] | type) == "array" then .[0]
  else error("expected one check array")
  end
  | map(select(.name == $n and (.bucket == "fail" or .bucket == "cancel")))
  | .[0] // empty
  | "link=\(.link // "")"
' <<<"$RAW_CHECKS") || {
  cat "$GH_ERR" >&2 || true
  exit 1
}

if [[ -z "$MATCH" ]]; then
  echo "ERROR: no failed or cancelled check named '$CHECK_NAME' found on PR #$PR." >&2
  exit 5
fi
LINK=${MATCH#link=}
if [[ -z "$LINK" ]]; then
  echo "ERROR: check '$CHECK_NAME' failed on PR #$PR but has no log link." >&2
  exit 3
fi

# `link` values look like:
#   https://github.com/owner/repo/actions/runs/<run_id>/job/<job_id>
#   https://github.com/owner/repo/actions/runs/<run_id>
RUN_ID="" JOB_ID=""
if [[ "$LINK" =~ ^.*/runs/([0-9]+)([/?#].*)?$ ]]; then
  RUN_ID=${BASH_REMATCH[1]}
fi
if [[ "$LINK" =~ ^.*/runs/[0-9]+/job/([0-9]+)([/?#].*)?$ ]]; then
  JOB_ID=${BASH_REMATCH[1]}
fi

if [[ -z "$RUN_ID" ]]; then
  echo "ERROR: could not extract run ID from link: $LINK" >&2
  exit 3
fi

LOG_ARGS=("$RUN_ID" --log-failed)
if [[ -n "$JOB_ID" ]]; then
  LOG_ARGS+=(--job "$JOB_ID")
else
  echo "WARN: no job ID in check link for '$CHECK_NAME'; returning last $LINES lines across all failed jobs in run $RUN_ID." >&2
fi
if ! LOG=$(gh run view "${LOG_ARGS[@]}" 2>"$GH_ERR"); then
  echo "ERROR: gh run view failed for run=$RUN_ID${JOB_ID:+ job=$JOB_ID}" >&2
  cat "$GH_ERR" >&2 || exit 1
  exit 4
fi
if ! printf '%s\n' "$LOG" | tail -n "$LINES"; then
  echo "ERROR: could not write the last $LINES log lines for '$CHECK_NAME'." >&2
  exit 1
fi
