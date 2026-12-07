#!/usr/bin/env bash
# reply_pr_comments.sh <owner> <repo> <pr_number> <comment_id> <body_file>
# reply_pr_comments.sh --print-existing <owner> <repo> <pr_number> <comment_id>
#
# posts or updates a single marker-tagged reply to an inline review comment
# thread. idempotent via a mandatory thread scan: an unchanged reply owned by
# the authenticated user does nothing and exits 0. The scan uses its own gh
# fetch because the feedback envelope omits the authenticated user's marker
# replies. This is the sole cross-run guard. state
# (comment_ledger) is ephemeral.
#
# --print-existing runs the same scan and checks, writes nothing, and prints the
# owned marker reply as {id, body, html_url}, or null when there is none.
#
# callers must put the reply marker alone on the first line so it is recognized
# as a loop reply.
#
# <comment_id> MUST be the thread-ROOT review comment id: GitHub flattens
# threads so replies carry in_reply_to_id == root id, and the scan keys on
# that root id (not on a mid-thread reply's id).
#
# exit codes:
#   0 - posted, updated, no-op (reply body is unchanged), or printed
#   1 - authentication, reply scan, POST, or PATCH failed, the write's receipt
#       does not confirm a reply by the scanned account (as the patched comment
#       on PATCH), the authenticated account changed during the write, or the
#       thread has duplicate owned marker replies or a marker reply with unknown
#       ownership
#   2 - local setup failure (invalid arguments, reply body, or scratch file)
#   7 - gh missing (SETUP_ERROR)

set -euo pipefail
# gh formats JSON for a terminal when either is set, which breaks parsing.
unset GH_FORCE_TTY CLICOLOR_FORCE

usage() {
  echo "usage: reply_pr_comments.sh <owner> <repo> <pr_number> <comment_id> <body_file>" >&2
  echo "       reply_pr_comments.sh --print-existing <owner> <repo> <pr_number> <comment_id>" >&2
  exit 2
}

PRINT_EXISTING=false
if [[ "${1:-}" == --print-existing ]]; then
  PRINT_EXISTING=true
  shift
  [[ $# -ge 4 && -n "$1" && -n "$2" && -n "$3" && -n "$4" ]] || usage
else
  [[ $# -ge 5 && -n "$1" && -n "$2" && -n "$3" && -n "$4" && -n "$5" ]] || usage
fi
OWNER="$1"
REPO="$2"
PR="$3"
COMMENT_ID="$4"

REPLY_MARKER='<!-- pr-review-loop-reply -->'

if ! command -v gh >/dev/null 2>&1; then
  echo "reply_pr_comments: gh CLI not installed" >&2
  exit 7
fi

if ! $PRINT_EXISTING; then
  BODY_FILE="$5"
  if [[ ! -f "$BODY_FILE" ]]; then
    echo "reply_pr_comments: body file not found: $BODY_FILE" >&2
    exit 2
  fi

  # keep one read for the exact comparison and the legacy trimmed write body.
  ORIGINAL_BODY=$(cat "$BODY_FILE" && printf '.') || exit 2
  ORIGINAL_BODY="${ORIGINAL_BODY%.}"
  BODY=$(printf '%s' "$ORIGINAL_BODY")
  FIRST_LINE="${BODY%%$'\n'*}"
  if [[ "$FIRST_LINE" != "$REPLY_MARKER" && "$FIRST_LINE" != "$REPLY_MARKER"$'\r' ]]; then
    echo "reply_pr_comments: body first line is not the reply marker: $BODY_FILE" >&2
    exit 2
  fi
fi

ERR_FILE="$(mktemp)" || exit 2
trap 'rm -f "$ERR_FILE"' EXIT

if ! CURRENT_USER="$(gh api user --jq .login 2>"$ERR_FILE")" || [[ -z "$CURRENT_USER" ]]; then
  echo "reply_pr_comments: cannot determine authenticated user: $(head -c 200 "$ERR_FILE")" >&2
  exit 1
fi

if ! SCAN_OUT="$(gh api "repos/$OWNER/$REPO/pulls/$PR/comments" --paginate --slurp 2>"$ERR_FILE")"; then
  echo "reply_pr_comments: thread scan failed: $(head -c 200 "$ERR_FILE")" >&2
  exit 1
fi

if ! MARKERS="$(printf '%s' "$SCAN_OUT" | jq -sc --arg id "$COMMENT_ID" --arg rm "$REPLY_MARKER" '
    if length != 1 then error("expected one comment response") else .[0] end |
    if type != "array" or length == 0 or any(.[]; type != "array") or
      any(.[][]; type != "object" or (.id | type != "number") or
        (has("body") | not) or (.body | type != "string" and type != "null"))
    then error("incomplete comment response") else
      [.[][] | select((.in_reply_to_id | tostring) == $id) |
        select((.body // "") | . == $rm or startswith($rm + "\n") or startswith($rm + "\r\n"))]
    end
  ' 2>"$ERR_FILE")"; then
  echo "reply_pr_comments: thread scan jq parse failed: $(head -c 200 "$ERR_FILE")" >&2
  exit 1
fi

if ! printf '%s' "$MARKERS" | jq -e 'all(.[]; .user.login | type == "string" and length > 0)' >/dev/null 2>"$ERR_FILE"; then
  echo "reply_pr_comments: marker reply ownership is missing: $(head -c 200 "$ERR_FILE")" >&2
  exit 1
fi

if ! OWNED="$(printf '%s' "$MARKERS" | jq -c --arg user "$CURRENT_USER" '[.[] | select(.user.login == $user)]' 2>"$ERR_FILE")" ||
  ! OWNED_COUNT="$(printf '%s' "$OWNED" | jq 'length' 2>"$ERR_FILE")"; then
  echo "reply_pr_comments: marker reply ownership parse failed: $(head -c 200 "$ERR_FILE")" >&2
  exit 1
fi

if [[ "$OWNED_COUNT" -gt 1 ]]; then
  echo "reply_pr_comments: duplicate owned marker replies require inspection" >&2
  exit 1
fi

if $PRINT_EXISTING; then
  if ! printf '%s' "$OWNED" | jq -c 'map({id, body, html_url}) | .[0]' 2>"$ERR_FILE"; then
    echo "reply_pr_comments: owned marker reply parse failed: $(head -c 200 "$ERR_FILE")" >&2
    exit 1
  fi
  exit 0
fi

if [[ "$OWNED_COUNT" -eq 1 ]]; then
  if ! UNCHANGED=$(printf '%s' "$OWNED" |
    jq -r --rawfile body <(printf '%s' "$BODY") --rawfile original <(printf '%s' "$ORIGINAL_BODY") \
      '.[0].body == $body or .[0].body == $original' 2>"$ERR_FILE"); then
    echo "reply_pr_comments: owned marker reply comparison failed: $(head -c 200 "$ERR_FILE")" >&2
    exit 1
  fi
  if [[ "$UNCHANGED" == true ]]; then
    exit 0
  fi
fi

# stored CRLF bodies can be replayed as no-ops. writes need an LF marker line and a reply under it.
REPLY_TEXT="${BODY#*$'\n'}"
if [[ "$BODY" != "$REPLY_MARKER"$'\n'* || -z "${REPLY_TEXT//[[:space:]]/}" ]]; then
  echo "reply_pr_comments: new or changed reply requires an LF marker line and reply text: $BODY_FILE" >&2
  exit 2
fi

# reply text stays out of process arguments. a reply written by another account reads as foreign
# to later scans; a PATCH receipt keeps the original author, so the login is read again after it.
write_reply() {
  local failure="$1" method="$2" endpoint="$3" expected_id="$4" receipt written author writer
  if ! receipt=$({ printf '%s' "$BODY" | jq -Rs '{body: .}' |
    gh api -X "$method" "$endpoint" --input -; } 2>"$ERR_FILE"); then
    echo "reply_pr_comments: $failure: $(head -c 200 "$ERR_FILE")" >&2
    exit 1
  fi
  if ! written=$(printf '%s' "$receipt" |
    jq -r 'select(type == "object") | [.id // "unknown", .html_url // empty] | map(tostring) | join(" ")' 2>/dev/null) ||
    [[ -z "$written" ]]; then
    echo "reply_pr_comments: $method receipt is not a JSON object: $(printf '%s' "$receipt" | head -c 200)" >&2
    exit 1
  fi
  if ! printf '%s' "$receipt" | jq -e --arg user "$CURRENT_USER" --arg id "$expected_id" '
      (.id | type == "number" and . > 0) and
      ($id == "" or (.id | tostring) == $id) and .user.login == $user
    ' >/dev/null 2>&1; then
    author=$(printf '%s' "$receipt" | jq -r '.user.login? // "unknown"' 2>/dev/null) || author=unknown
    echo "reply_pr_comments: $method receipt does not confirm a reply by $CURRENT_USER${expected_id:+ as comment $expected_id} (receipt author: $author; wrote comment $written)" >&2
    exit 1
  fi
  if ! writer="$(gh api user --jq .login 2>"$ERR_FILE")"; then
    echo "reply_pr_comments: cannot confirm the account after writing comment $written: $(head -c 200 "$ERR_FILE")" >&2
    exit 1
  fi
  if [[ "$writer" != "$CURRENT_USER" ]]; then
    echo "reply_pr_comments: authenticated account changed from $CURRENT_USER to ${writer:-unknown} while writing comment $written" >&2
    exit 1
  fi
}

if [[ "$OWNED_COUNT" -eq 1 ]]; then
  if ! EXISTING_ID="$(printf '%s' "$OWNED" | jq -r '.[0].id' 2>"$ERR_FILE")"; then
    echo "reply_pr_comments: owned marker reply parse failed: $(head -c 200 "$ERR_FILE")" >&2
    exit 1
  fi
  write_reply "reply update failed for comment $EXISTING_ID" PATCH \
    "repos/$OWNER/$REPO/pulls/comments/$EXISTING_ID" "$EXISTING_ID"
else
  write_reply "reply POST failed for comment $COMMENT_ID" POST \
    "repos/$OWNER/$REPO/pulls/$PR/comments/$COMMENT_ID/replies" ""
fi
