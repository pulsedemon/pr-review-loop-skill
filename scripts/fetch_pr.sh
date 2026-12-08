#!/usr/bin/env bash
# fetch_pr.sh: prepare the CURRENT repo to work on a PR.
# Usage: LOOP_IDENTITY=<selection> fetch_pr.sh <owner> <repo> <pr_number>
# Bound resumes also require the retained LOOP_ITERATION.
#
# Behavior:
#   - Fresh setup and iteration resume require a clean working tree.
#   - Verifies `origin` remote matches <owner>/<repo>.
#   - fresh runs check out the pr head branch; unfinished resumes never switch or pull.
#   - an at-cap resume whose last entry is a required-fix commit prints `Finish fix commit: true`.
#   - Pending summaries go to recovery before checking the working tree or heads.
# Does NOT clone anywhere. Does NOT use /tmp/.
#
# Exits:
#   2: usage error
#   3: not inside a git repo
#   4: origin URL unavailable
#   5: origin remote does not match <owner>/<repo>
#   6: working tree is dirty
#   7: gh version unavailable or older than 2.50.0 (required for `gh pr checks --json`)
#   8: invalid state, or unfinished state for a different pr
#   12: EXTERNAL_PUSH on unsafe resume, with one `External push cause:` line per cause
#   13: MAX_ITERATIONS on exhausted resume
#   14: SCOPE_SPLIT_RECOMMENDED on recorded scope abort
#   15: the selected loop changed or an iteration writer already holds it
#   16: selected loop has a pending PR summary

set -euo pipefail
# gh formats JSON for a terminal when either is set, which breaks parsing.
unset GH_FORCE_TTY CLICOLOR_FORCE

if [[ $# -ne 3 ]]; then
  echo "Usage: $0 <owner> <repo> <pr_number>" >&2
  exit 2
fi

if [[ -z "${LOOP_IDENTITY+x}" ]]; then
  echo "fetch_pr: LOOP_IDENTITY is required. Reload the skill or restart the host." >&2
  exit 2
fi

OWNER="$1"
REPO="$2"
PR="$3"

if ! command -v gh >/dev/null 2>&1; then
  echo "ERROR: gh CLI not installed." >&2
  exit 7
fi

GH_MIN="2.50.0"
GH_VERSION_TEXT=$(gh --version) || {
  echo "ERROR: gh version check failed (exit $?)." >&2
  exit 7
}
GH_VER=$(awk 'NR == 1 { print $3; exit }' <<<"$GH_VERSION_TEXT")
if [[ -z "$GH_VER" ]]; then
  echo "ERROR: could not determine gh version from 'gh --version'." >&2
  exit 7
fi
GH_LOWEST=$(printf '%s\n%s\n' "$GH_MIN" "$GH_VER" | sort -V | head -n1)
if [[ "$GH_LOWEST" != "$GH_MIN" ]]; then
  echo "ERROR: gh $GH_VER is older than required $GH_MIN. 'gh pr checks --json link' is unavailable on older versions, which breaks CI log fetching. Upgrade gh (https://cli.github.com) and retry." >&2
  exit 7
fi

if ! git rev-parse --is-inside-work-tree >/dev/null; then
  echo "ERROR: not inside a git repository." >&2
  exit 3
fi

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/_git_remote_ref.sh
source "${HERE}/_git_remote_ref.sh"
cd "$(git rev-parse --show-toplevel)"

ORIGIN_URL=$(git remote get-url origin) || exit 4
if [[ -z "$ORIGIN_URL" ]]; then
  echo "ERROR: current repo has no URL for 'origin'." >&2
  exit 4
fi

EXPECTED_SLUG="${OWNER}/${REPO}"
if ! github_origin_matches "$ORIGIN_URL" "$EXPECTED_SLUG"; then
  echo "ERROR: origin remote does not match PR repo ($EXPECTED_SLUG)." >&2
  echo "Run this from a checkout of ${EXPECTED_SLUG}." >&2
  exit 5
fi

GIT_DIR=$(git rev-parse --git-dir)
ITERATION_FLAG=()
if [[ "$LOOP_IDENTITY" != null && -n "${LOOP_ITERATION:-}" ]]; then
  ITERATION_FLAG=(--iteration "$LOOP_ITERATION")
fi
SELECTION=$(python3 "${HERE}/pr_loop_state.py" select-loop \
  --state "${GIT_DIR}/pr-loop/state.json" --owner "$OWNER" --repo "$REPO" --pr-number "$PR" \
  ${ITERATION_FLAG[@]+"${ITERATION_FLAG[@]}"}) || {
  result=$?
  if [[ "$result" == 15 ]]; then
    exit 15
  fi
  exit 8
}
IDENTITY=$(jq -c '.identity' <<<"$SELECTION")
echo "Loop identity: $IDENTITY"
RESUMING=false
if [[ "$IDENTITY" != null ]]; then
  echo "Loop iteration: $(jq -r '.iteration' <<<"$SELECTION")"
  if jq -e '.state.pending_summary != null' <<<"$SELECTION" >/dev/null; then
    exit 16
  fi
  if jq -e '.state.iteration_reservation != null' <<<"$SELECTION" >/dev/null; then
    echo "fetch_pr: an invocation owns the selected iteration" >&2
    exit 15
  fi
  if ! RECORDED_BRANCH=$(jq -er '.state.head_branch | select(type == "string" and length > 0)' <<<"$SELECTION"); then
    echo "error: state has no recorded head branch" >&2
    exit 8
  fi
  RESUMING=true
fi

if ! git diff --quiet ||
  ! git diff --cached --quiet ||
  [[ -n "$(git ls-files --others --exclude-standard)" ]]; then
  if [[ "$RESUMING" == true ]]; then
    echo "EXTERNAL_PUSH: working tree has uncommitted changes during resume" >&2
    echo "External push cause: dirty_tree" >&2
    git status --short >&2
    exit 12
  fi
  echo "ERROR: working tree has uncommitted, staged, or untracked files. Commit, stash, or discard and retry." >&2
  git status --short >&2
  exit 6
fi

if [[ "$RESUMING" == true ]]; then
  # validate before checkout or pull can hide a moved head.
  if [[ "$(git branch --show-current)" != "$RECORDED_BRANCH" ]]; then
    echo "EXTERNAL_PUSH: current branch differs from the recorded head branch" >&2
    echo "External push cause: branch" >&2
    exit 12
  fi
  REMOTE_HEAD=$(remote_ref_sha origin "refs/pull/${PR}/head") || REMOTE_HEAD=""
  DECISION=$(python3 "${HERE}/pr_loop_state.py" resume-decision \
    --live-state "${GIT_DIR}/pr-loop/state.json" \
    --current-head "$(git rev-parse HEAD)" --remote-head "$REMOTE_HEAD" <<<"$SELECTION") || {
    result=$?
    if [[ "$result" == 15 || "$result" == 16 ]]; then
      exit "$result"
    fi
    exit 8
  }
  TERMINAL_STATUS=$(jq -r '.terminal_status // empty' <<<"$DECISION")
  if [[ -n "$TERMINAL_STATUS" ]]; then
    echo "$TERMINAL_STATUS: $(jq -r '.reason' <<<"$DECISION")" >&2
    jq -r '.causes[]? | "External push cause: \(.)"' <<<"$DECISION" >&2
    case "$TERMINAL_STATUS" in
      EXTERNAL_PUSH) exit 12 ;;
      MAX_ITERATIONS) exit 13 ;;
      SCOPE_SPLIT_RECOMMENDED) exit 14 ;;
      *) exit 8 ;;
    esac
  fi
fi

if [[ "$RESUMING" == false ]]; then
  git fetch origin --prune --quiet
fi

PR_META=$(gh pr view "$PR" --repo "${OWNER}/${REPO}" --json headRefName,baseRefName --jq '[.headRefName, .baseRefName] | @tsv')
IFS=$'\t' read -r HEAD_BRANCH BASE_BRANCH <<<"$PR_META"

if [[ "$RESUMING" == true ]]; then
  CURRENT_BRANCH=$(git branch --show-current)
  if [[ "$CURRENT_BRANCH" != "$HEAD_BRANCH" ]]; then
    echo "EXTERNAL_PUSH: pr head branch differs from the recorded head branch" >&2
    echo "External push cause: branch" >&2
    exit 12
  fi
  echo "resuming '$CURRENT_BRANCH' at its recorded head"
  if [[ $(jq -r '.finish_fix_commit // false' <<<"$DECISION") == true ]]; then
    echo "Finish fix commit: true"
  else
    echo "next iteration: $(jq -r '.next_iteration' <<<"$DECISION")"
  fi
  if [[ $(jq -r '.force_full_panel // false' <<<"$DECISION") == true ]]; then
    echo "Force full panel: true"
  fi
else
  python3 "${HERE}/pr_loop_state.py" checkout-fresh-loop \
    --state "${GIT_DIR}/pr-loop/state.json" --repository "${OWNER}/${REPO}" \
    --pr-number "$PR" --head-branch "$HEAD_BRANCH"
fi

git fetch origin "+refs/heads/$BASE_BRANCH:refs/remotes/origin/$BASE_BRANCH" --quiet

echo "Ready in: $(git rev-parse --show-toplevel)"
echo "Head branch: $HEAD_BRANCH"
echo "Head SHA: $(git rev-parse HEAD)"
