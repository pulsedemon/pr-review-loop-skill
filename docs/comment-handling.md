# comment handling

this document owns comment fetch, review-baseline, inline disposition, reply,
state-append, and completion mechanics. other documents link here instead of
restating them.

## fetch envelope

fetch the complete comment envelope at the start of every iteration. set
`COMMENT_DIAGNOSTIC` to a private temporary file and preserve the failed
operation, exit code, and captured stderr for Step 5.

```bash
set -euo pipefail
{
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  PR_AUTHOR=$(jq -r '.pr_author // ""' "$LOOP_GIT_DIR/pr-loop/state.json")
  HUMAN_COMMENTS=$(bash "$SKILL_ROOT/scripts/fetch_pr_comments.sh" "$OWNER" "$REPO" "$PR_NUMBER" "$PR_AUTHOR")
} 2> "$COMMENT_DIAGNOSTIC"
if [[ -s "$COMMENT_DIAGNOSTIC" ]]; then
  cat "$COMMENT_DIAGNOSTIC" >&2
fi
```

a failed Git-directory lookup, failed author-state read, or nonzero fetcher exit routes to `SETUP_ERROR`.

the result is `{fetched_at, fetch_error, issue_comments, review_comments,
reviews, review_threads}`. `fetch_error` must be null. a missing page, malformed
REST response, incomplete GraphQL connection, or disagreement between the REST
comments and GraphQL threads makes the envelope incomplete and exits
`REVIEW_INCOMPLETE` before reviewers run. the fetcher emits incomplete
envelopes on its exit-zero path.

the fetcher applies these rules:

- `issue_comments` contains normalized issue comments after filtering owned
  loop artifacts
- `review_comments` also omits resolved-thread content
- `review_threads[].root_comment` and `replies` retain normalized external text
  for resolved and unresolved threads
- `reviews` retains normalized review rows, including empty bodies. the optional
  `loop_reply_artifact:true` field marks exactly an empty `COMMENTED` review
  whose author matches the authenticated user and whose nonempty, complete raw
  inline group is linked by REST `pull_request_review_id` before resolved or
  marker filtering, and contains only that user's reserved-marker replies with
  no roots
- marker filtering applies to issue comments with either reserved marker and
  to inline replies with the reply marker, when the authenticated account
  owns the comment and the marker occupies the entire first line. stored LF
  and CRLF line endings both delimit that line. review roots and submitted
  review bodies stay in the envelope
- `has_reply` counts raw GraphQL replies before marker filtering
- an unavailable or failed optional identity lookup preserves the content.
  a discussion-fetch failure still makes the envelope incomplete
- bot logins, bot account types, and human-authored model-review comments stay
  in the envelope. `human_comments` is the historical field name, not a
  human-only filter

pass the whole envelope to each §4b panel reviewer as `human_comments`. the
§4d.0 adversary does not receive it. surface every unresolved or unanswered
thread to the panel, including a thread already in `comment_ledger` that needs
no new reply. the ledger narrows disposition work, not reviewer context.

## entry decision and reviewed baseline

before panel selection, ask the comments phase whether the original fetch
changed the reviewed discussion:

```bash
set -eu
{
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  COMMENT_CHECK_INPUT=$(jq -e '{phase:"comments",comments:.}' <<<"$HUMAN_COMMENTS")
  LOOP_IDENTITY="$LOOP_IDENTITY" python3 "$SKILL_ROOT/scripts/check_exit_conditions.py" \
    --state "$LOOP_GIT_DIR/pr-loop/state.json" --selected-iteration "$LOOP_ITERATION" <<<"$COMMENT_CHECK_INPUT"
} 2> "$COMMENT_DIAGNOSTIC"
```

Exit 15 ends locally if the selected loop or iteration changed, another invocation holds the
iteration reservation, or a summary is pending.

consume `continue_full_panel` before panel dispatch. when true, skip delta
selection and run the full panel for the current iteration.

the last completed `history[].human_comments` is the comparison baseline. an
absent or legacy baseline requires the full panel and fresh dispositions for
every currently required root. a root is required when its thread is
unresolved or has no raw reply.

comparison uses comment identity and normalized content only. the first
appearance of a verified `loop_reply_artifact` review is exempt from panel
restart, including replay of that same recorded artifact. existing review
identities always compare normalized body and state, so a transition to or from
empty `COMMENTED` still triggers review:

- a new or edited issue comment triggers review but has no inline ledger entry
- a new or edited review body or state triggers review, except for that first
  artifact appearance, but has no inline ledger entry
- a new or edited thread root or reply triggers review and fresh disposition
- reopening a resolved thread triggers review and fresh disposition
- ordering, timestamps, line movement, and resolution without
  reopening do not trigger review
- deletion by itself does not trigger review

## disposition and reply

§4i runs disposition after §4h on the commit and push path and on §4d.1's
no-commit approval path. §4i has a third caller, §4c before the
`DRY_RUN_COMPLETE` exit; disposition does **not** run on that one. a dry run
reads the pr and must not write to it. incomplete reviews also skip disposition
and replies.

first recompute from the original reviewed `ENTRY`:

```bash
set -eu
{
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  COMMENT_CHECK_INPUT=$(jq -e '{phase:"comments",entry:.}' <<<"$ENTRY")
  LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_RESERVATION="${LOOP_RESERVATION:-}" \
    python3 "$SKILL_ROOT/scripts/check_exit_conditions.py" \
    --state "$LOOP_GIT_DIR/pr-loop/state.json" --selected-iteration "$LOOP_ITERATION" \
    <<<"$COMMENT_CHECK_INPUT"
} 2> "$COMMENT_DIAGNOSTIC"
```

Exit 15 ends locally if the selected loop or iteration changed, another invocation holds the
iteration reservation, or a summary is pending.
the checker decides whether code changed from `entry` with the same rule the
append uses. consume only `disposition_root_ids` here. the panel already reviewed this
envelope, so this call does not start another panel. the returned roots include
every required root missing from the ledger. when code changed, they also
include every ledgered root still present in the snapshot. this revalidation
catches a prior deferral that is now fixed and a prior fix that regressed even
when the thread text did not change.

make one current disposition for the whole thread using the reviewed head and
the root plus every reply in the original `ENTRY`.
the two dispositions are:

- `addressed`: current behavior resolves the thread's supported concern
- `deferred`: current behavior does not resolve it, or the original claim is
  false. give the factual reason

a responsive diff can prove a fix. an empty diff in a new run does not prove
that a concern is unaddressed. inspect the cited code and current behavior.
unchanged code is not a fix. after a code-changing iteration, call a thread
addressed only after its fix is committed and pushed, then cite that commit SHA.

### Read the existing reply

before composing a reply, read the existing marker reply with the helper's
read mode. this read is separate from the filtered panel context and from the
helper's own rescan before it writes:

```bash
EXISTING_REPLY=$(bash "$SKILL_ROOT/scripts/reply_pr_comments.sh" --print-existing \
  "$OWNER" "$REPO" "$PR_NUMBER" "$ROOT_ID" 2> "$COMMENT_DIAGNOSTIC")
```

it prints the current user's marker reply as `{id, body, html_url}`, or `null`
when there is none, and writes nothing. exit 1 (failed authentication, fetch,
or parse, missing marker ownership, or duplicate owned marker replies) maps to `REVIEW_INCOMPLETE`.
exits 2 (local setup failure) and 7 (missing `gh`) map to `SETUP_ERROR`. on a fresh run, inspect the commit cited by
an existing reply and current behavior. when the reply remains valid, reuse its
exact body and SHA. do not replace a supported reply with an invented deferral
when verification fails. exit `REVIEW_INCOMPLETE` instead.

### Send the disposition

new or changed bodies follow the LF marker format in
`templates/comment_reply.md`. call the helper with the thread root id:

```bash
bash "$SKILL_ROOT/scripts/reply_pr_comments.sh" \
  "$OWNER" "$REPO" "$PR_NUMBER" "$ROOT_ID" "$BODY_FILE" 2> "$COMMENT_DIAGNOSTIC"
```

the helper independently authenticates and scans every REST page. it considers
only owned marker replies and rejects duplicates. it posts a new reply or
patches a changed one. it exits 1 before writing when the authenticated account
changed after the scan, and after writing unless the receipt confirms a reply by
that account, as the patched comment on a patch. reusing an exact owned body is
a no-op, including a stored CRLF body. successful operations exit 0. exit 1
maps to `REVIEW_INCOMPLETE`. exit 2 for local setup failure and exit 7 for
missing `gh` map to `SETUP_ERROR`. the loop never resolves or reopens a thread.

## atomic append

finish every required disposition and successful post, patch, or no-op before
writing state. create one fresh receipt per `disposition_root_ids` entry:
`{id, source:"review_comment", disposition, replied_at[, reason]}`. `reason` is
required only for `deferred`.

append the original reviewed snapshot and all receipts in one state operation:

```bash
set -eu
{
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  APPEND_INPUT=$(jq -se '{entry:.[0],comment_updates:.[1]}' <<<"$ENTRY"$'\n'"$COMMENT_UPDATES")
  LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="$LOOP_ITERATION" \
    LOOP_RESERVATION="${LOOP_RESERVATION:-}" \
    python3 "$SKILL_ROOT/scripts/pr_loop_state.py" append-history \
    --state "$LOOP_GIT_DIR/pr-loop/state.json" --input-json - <<<"$APPEND_INPUT"
} 2> "$COMMENT_DIAGNOSTIC"
```

the shared guard rejects an append that lacks a fresh receipt for any required
root. the helper atomically appends `ENTRY`, advances the iteration, and upserts
`comment_ledger` by root id with the latest successful disposition. run
`write_iteration_metric.sh` only after this append, as specified in `SKILL.md`.
Set `--retain-reservation` on the append for an approval gate or direct Step 5
handoff. Use the returned token and completed count through the next decision.

on any disposition, reply, or append failure, do not advance the reviewed
baseline or receipt ledger. Exit 15 ends locally. Other append failures route to `SETUP_ERROR` with their
exit code and captured diagnostic. an incomplete-review record-only path
omits `human_comments` because that snapshot was not dispositioned. a dry run performs no reply writes and
cannot certify reply completion.

## SUCCESS gate (§4d.1)

a [required-fix commit](ci-conversion.md#required-fix-commit) reaches this gate after its own CI
wait. after the final CI wait and successful §4i append, fetch a new complete comment
envelope without writing it into `history[-1].human_comments`. then obtain the
local head and the PR's head and base immediately before the completion call. use the [fetch envelope](#fetch-envelope)
capture rules for the final fetch, but pass an incomplete envelope to the checker, which reports a moved head or base
before incomplete feedback. checker exit 15 ends locally.
other failed head observations or checker errors return `SETUP_ERROR`. set
`COMPLETION_DIAGNOSTIC` to a private temporary file and pass the captured
diagnostic and exit code to Step 5.

```bash
set -eu
{
  CURRENT_HEAD=$(git rev-parse HEAD)
  REMOTE_REFS=$(python3 "$SKILL_ROOT/scripts/pr_refs.py" "$OWNER" "$REPO" "$PR_NUMBER")
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  COMMENT_CHECK_INPUT=$(jq -e --argjson n "$LOOP_ITERATION" --arg local "$CURRENT_HEAD" \
    --argjson remote "$REMOTE_REFS" \
    '{phase:"completion",iteration:$n,comments:.,
      current_head:$local,remote_head:$remote.head,remote_base:$remote.base}' <<<"$FINAL_COMMENTS")
  LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_RESERVATION="$LOOP_RESERVATION" \
    python3 "$SKILL_ROOT/scripts/check_exit_conditions.py" \
      --state "$LOOP_GIT_DIR/pr-loop/state.json" --selected-iteration "$LOOP_ITERATION" \
      <<<"$COMMENT_CHECK_INPUT"
} 2> "$COMPLETION_DIAGNOSTIC"
```

`LOOP_ITERATION` is the completed count retained after the append. The
[completion conditions](exit-conditions.md#required-reviews-at-completion)
cover the required reviews and reviewed refs.

the completion result means:

- missing reviewed context or a failed required reply returns
  `REVIEW_INCOMPLETE`
- changed feedback starts another full-panel iteration when budget remains
- changed feedback at the cap returns `MAX_ITERATIONS`
- unchanged feedback with complete receipts permits `SUCCESS`
- a changed head or base returns `EXTERNAL_PUSH`; a base that only fast-forwarded does not
  ([base rule](exit-conditions.md#required-reviews-at-completion)). carry the base-change flag or the
  `causes` to Step 5

Keep the [iteration reservation](resume.md#iteration-writes) through this gate.
Release it when the gate sends the loop back to a full-panel iteration, or
pass it to Step 5 on any terminal outcome.

issue comments and review bodies never enter the inline ledger. they still
trigger review when added or edited and are acknowledged by the Step 5 summary.
inline dispositions in that summary come from the latest ledger values. see
[`step5-summary.md`](step5-summary.md).

## interruption safety

If a remote reply succeeds before the local append, the old baseline remains.
Follow the [abandoned reservation procedure](resume.md#iteration-writes) first.
Resume then recomputes the same root, and the reply helper posts, patches, or
no-ops before the atomic append. An unrecorded push returns `EXTERNAL_PUSH`
from resume head validation. Preserve the checkout and state for inspection.
