# mid-iteration resume

the executable decision lives in `scripts/pr_loop_state.py resume-decision`.
`fetch_pr.sh` calls it for unfinished state before any checkout changes,
using the current local HEAD and the fetched remote head. resume requires the
recorded branch and never checks out or pulls. it fetches the pr head for validation
and refreshes the base ref. fetch exits 12, 13,
and 14 map to `EXTERNAL_PUSH`, `MAX_ITERATIONS`, and `SCOPE_SPLIT_RECOMMENDED`;
exit 8 maps to `SETUP_ERROR`.

## dispatch

`fetch_pr.sh` passes its retained selection to the resume helper and prints
`next iteration` on success. Step 3.6 consumes that result. The base fetch
overwrites `FETCH_HEAD`. If the selected iteration has advanced during the
head fetch, exit 15 ends setup locally.

Output is `{terminal_status, reason, next_iteration}`; only a null terminal
status permits resume. malformed state exits 2 and maps to `SETUP_ERROR`.

- empty history requires both heads to equal `initial_head_sha`; start iteration 1.
- completed history requires both heads to equal the latest `head_sha_after`;
  start the next completed iteration number.
- a rewind to `head_sha_before` and unrecorded local or remote commits return
  `EXTERNAL_PUSH`. the loop does not infer who made those changes.
- a dirty checkout never reaches the decision: `fetch_pr.sh` exits 12 before
  asking for it.
- a recorded scope abort returns `SCOPE_SPLIT_RECOMMENDED`; otherwise exhausted
  iteration budget returns `MAX_ITERATIONS` before another review.

Checkout safety runs before scope and budget decisions. For completed state
and a different PR's unfinished state, follow the [Step 3 rules](../SKILL.md#step-3-initialize-loop-state). an unfinished scope decision still follows
[the scope rules](pr-scope.md).

## interrupted work

history records completed iterations only. an interrupted commit or push cannot
be recovered from the preceding entry's `head_sha_before`. preserve the checkout
and state for inspection instead of replaying work from that commit.

a reply posted before the atomic history append leaves the old comment baseline.
resume replays that disposition safely through the marker-aware helper. an
unrecorded push still fails the head check above. do not guess or reset. see
[`comment-handling.md#interruption-safety`](comment-handling.md#interruption-safety).

resume uses persisted `dry_run`; omitting the invocation flag cannot turn a dry
run into a normal run. absent fields keep their existing legacy defaults.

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
across shell calls. For JSON `null`, retain a null identity and no iteration. A bound
identity includes the repository, PR number and loop generation. The legacy
generation represents older saved state without a loop ID. Pass the retained identity to Step 2 and keep any identity and iteration it emits. Step 3 resumes that exact
unfinished loop or initializes from the explicit fresh selection (`null`).
A different unfinished loop requires a new invocation. On success, retain
Step 3's identity for every subsequent state write. Never derive it again
from the state path. At iteration entry, retain the completed count from the
state used for the entry decision. Replace it with the count returned by a
successful history append. Use that retained count for terminal operations.

For Step 3, set `LOOP_SETTINGS` to a JSON object containing only explicit
initial overrides. Set `pr_scope_mode` to the JSON string `"auto"`, `"true"` or `"false"`. Use the input names for
`max_new_loc`, `approvers_required`, `suggestion_promotion_threshold`,
`adversary_promotion`, `adversary_solo_promotion` and
`adversary_panel_visibility`. Use `{}` when there are no overrides.
