# mid-iteration resume

the executable decision lives in `scripts/pr_loop_state.py resume-decision`.
`fetch_pr.sh` calls it for unfinished state before any checkout changes,
using the current local HEAD and the fetched remote head. resume requires the
recorded branch and never checks out or pulls. It reads the PR head directly from
the remote ref and refreshes the base ref after validation. fetch exits 12, 13,
and 14 map to `EXTERNAL_PUSH`, `MAX_ITERATIONS`, and `SCOPE_SPLIT_RECOMMENDED`;
exit 8 maps to `SETUP_ERROR`. Exit 12 prints one `External push cause:` line
per cause for [Step 5](step5-summary.md#terminal-metric-write-mandatory).
Exit 16 takes the [pending summary recovery path](step5-summary.md#recover-a-pending-summary)
before checkout, scope or iteration-budget dispatch.

## dispatch

`fetch_pr.sh` passes its retained selection to the resume helper. The helper
checks it against the state published under the write lock after the remote
lookup. It decides from that published state so a rolled-back scope decision
cannot end the loop. Step 3.6 consumes the printed `next iteration`, or
`Finish fix commit: true` for a required-fix commit at the cap. Exit 15
ends setup locally when the selected iteration has advanced.

Output is `{terminal_status, reason, next_iteration}`, plus `finish_fix_commit: true`
for a required-fix commit at the cap and `causes` (`local_head`, `remote_head` or
both) for `EXTERNAL_PUSH`; only a null terminal status permits
resume. malformed state exits 2 and maps to `SETUP_ERROR`.
`force_full_panel: true` also appears when summary recovery resumes review.
The next history append clears it.

- empty history requires both heads to equal `initial_head_sha`; start iteration 1.
- completed history requires both heads to equal the latest `head_sha_after`;
  start the next completed iteration number.
- a rewind to `head_sha_before` and unrecorded local or remote commits return
  `EXTERNAL_PUSH`. the loop does not infer who made those changes.
- a dirty checkout never reaches the decision: `fetch_pr.sh` exits 12 before
  asking for it.
- a recorded scope abort returns `SCOPE_SPLIT_RECOMMENDED`; otherwise exhausted
  iteration budget returns `MAX_ITERATIONS` before another review, except as
  the next bullet describes.
- at `max_iterations` with a `fixed_after_approval` last entry, the helper
  reports `finish_fix_commit` with no next iteration. [Reserve the
  iteration](#iteration-writes), then resume the [required-fix
  commit](ci-conversion.md#required-fix-commit) at its CI wait (step 2). Its
  exit routing reads the §4d.1 result from `history[-1].ci_status`.

Checkout safety runs before scope and budget decisions. For completed state
and a different PR's unfinished state, follow the [Step 3 rules](../SKILL.md#step-3-initialize-loop-state). an unfinished scope decision still follows
[the scope rules](pr-scope.md).

## interrupted work

history records completed iterations only. an interrupted commit or push cannot
be recovered from the preceding entry's `head_sha_before`. preserve the checkout
and state for inspection instead of replaying work from that commit.

See [reply interruption and replay](comment-handling.md#interruption-safety).

resume uses persisted `dry_run`; omitting the invocation flag cannot turn a dry
run into a normal run. absent fields keep their existing legacy defaults.

## Iteration writes

Before the first edit or approval reply write, run this command and retain its
stdout as `LOOP_RESERVATION` across shell calls. Exit 15 ends locally if the selected
loop is no longer current or has advanced, another invocation owns the iteration, a
summary is pending, or the saved scope decision calls for a split.

```bash
LOOP_GIT_DIR=$(git rev-parse --git-dir)
LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="$LOOP_ITERATION" \
  python3 "$SKILL_ROOT/scripts/pr_loop_state.py" reserve-iteration \
    --state "$LOOP_GIT_DIR/pr-loop/state.json"
```

Pass the token to every guarded command between reservation and append,
including the approval completion gate. On a terminal exit keep the token for
Step 5. If the approval gate sends the loop back to review, run
`release-iteration` with the same state path and the retained identity, count
and token. Ordinary code-changing append releases it automatically. Clear the
invocation’s token after release.

If a reservation was interrupted, verify that the writer and its commands have
exited. Inspect the checkout and remote against the recorded history. Apply
the interruption rules above for any unrecorded commit or push. With that
inspection complete, `release-iteration --abandoned <saved-token>` takes the
old selection and rotates its identity before clearing the exact reservation.
Use only the identity it returns. Do not adopt another invocation’s token to
perform its work.

## Loop identity

In Step 1, use the invocation's `OWNER`, `REPO` and `PR_NUMBER`. If
`git rev-parse --git-dir` cannot find a checkout, retain JSON `null` as
`LOOP_IDENTITY` and let Step 2 report the checkout error. Otherwise observe the
matching unfinished loop with this recipe. Capture a failed observation as
`SETUP_ERROR` and retain `null` on that exit.

```bash
set -euo pipefail
LOOP_GIT_DIR=$(git rev-parse --git-dir)
python3 "$SKILL_ROOT/scripts/pr_loop_state.py" select-loop --observe \
  --state "$LOOP_GIT_DIR/pr-loop/state.json" \
  --owner "$OWNER" --repo "$REPO" --pr-number "$PR_NUMBER"
```

Keep `.identity` as `LOOP_IDENTITY` and `.iteration` as `LOOP_ITERATION`
across shell calls. `.pending_summary` is `true` when the matching loop has a saved
summary intent. For JSON `null`, retain a null identity and no iteration. A bound
identity includes the repository, PR number and loop generation. The legacy
generation represents older saved state without a loop ID. Pass both retained values to Step 2 when bound. If Step 1 was unbound, keep
the selection Step 2 emits. Step 3 resumes that exact
unfinished loop or initializes from the explicit fresh selection (`null`).
A bound Step 3 checks both retained values under the state lock. It exits
locally if the selected iteration has advanced. Retain the selected values
through dispatch and iteration entry. Advance `LOOP_ITERATION` only to the
completed count returned by this invocation's successful history append.

For Step 3, set `LOOP_SETTINGS` to a JSON object containing only explicit
initial overrides. Set `pr_scope_mode` to the JSON string `"auto"`, `"true"` or `"false"`. Use the input names for
`max_new_loc`, `approvers_required`, `suggestion_promotion_threshold`,
`adversary_promotion`, `adversary_solo_promotion` and
`adversary_panel_visibility`. Use `{}` when there are no overrides.
