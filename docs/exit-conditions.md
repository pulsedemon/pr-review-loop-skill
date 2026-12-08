# NO_PROGRESS and CI_STUCK mechanics

`scripts/check_exit_conditions.py` owns iteration boundaries, review and comment completion, and both comparisons. SKILL.md §4d and §4d.1 name the script and
link here rather than restating the rules, so a host does not have to reconstruct them and they
cannot drift from `scripts/finding_matcher.py`.

## Calling it

set `CHECK_INPUT` to the JSON request and `CHECK_DIAGNOSTIC` to a private temporary
file. pass a failed lookup or checker call to Step 5 as `SETUP_ERROR` with its
original exit code and diagnostic.

```bash
set -eu
{
  LOOP_GIT_DIR=$(git rev-parse --git-dir)
  python3 "$SKILL_ROOT/scripts/check_exit_conditions.py" \
    --state "$LOOP_GIT_DIR/pr-loop/state.json" <<<"$CHECK_INPUT"
} 2> "$CHECK_DIAGNOSTIC"
```

the comparison call sites send `blockers` from §4d or `ci_failed_checks` from
§4d.1 after `ci_wait.sh`. both live only in the orchestrator's context until
§4i appends them to `history[]`, which is why they arrive on stdin while the
lookback reads the state file.

the comparison output is `{"terminal_status": "NO_PROGRESS"|"CI_STUCK"|null,
"reason": "..."}`. phase calls additionally return `MAX_ITERATIONS`,
`REVIEW_INCOMPLETE`, or `EXTERNAL_PUSH`. comments returns
`disposition_root_ids` and `continue_full_panel`; completion includes
`continue_full_panel` when no terminal status applies. a `null` status means no
exit fires. exit code 2 reports malformed input or an unusable schema. the key matches the
`TERMINAL_STATUS` that `scripts/write_terminal_metric.sh` consumes, so the
value passes straight through to Step 5.

## iteration boundaries

Use the [guarded entry call](../SKILL.md#step-4-iteration-loop) before every
§4a. The checker returns `MAX_ITERATIONS` when the retained completed count
plus one exceeds `max_iterations`. Exit 15 ends locally when the selection
has changed, another invocation holds the iteration reservation, or a summary is pending.

send `phase:"comments"` after the entry fetch and again at §4i. comment
inputs, outputs, and the different consumers at those two calls are owned by
[`comment handling`](comment-handling.md).

send `{"phase":"edit","iteration":N}` before §4e, including when the adversary
or CI introduced the blockers. iteration N at the limit may finish review and
approve, but further edits require another review and return `MAX_ITERATIONS`.
the exception is a [required-fix commit](ci-conversion.md#required-fix-commit),
which ends without another review: add `"fixed_after_approval": true` when
§4d.1 approved with only required fixes pending, and the last permitted
iteration admits those edits. only JSON `true` counts, and it never admits an
iteration past the limit. the checker cannot see this iteration's synthesis, so
`append-history` is the check that binds the claim; an entry without the marker
leaves its fix commit unreviewed and completion returns `REVIEW_INCOMPLETE`.
earlier §4d and §4d.1 comparisons keep their existing precedence. after the
edit check, [reserve the iteration](resume.md#iteration-writes) before changing
files. exit 15 from the reservation ends locally.

completion uses `phase:"completion"` with the just-completed iteration number;
its comment inputs and decisions are owned by [comment handling](comment-handling.md#success-gate-4d1).
a newly arrived comment cannot start another iteration at the cap.

phase calls require valid iteration counters. malformed input exits 2 and routes
to `SETUP_ERROR`. callers without `phase` retain the existing comparisons below.

## required reviews at completion

completion requires the last history entry to match `state.iteration`, with
its reviewed head equal to its nonempty `head_sha_after`: equal head SHAs, or a
[required-fix commit](ci-conversion.md#required-fix-commit) marked
`fixed_after_approval`. `reviewed_head()` in `scripts/pr_loop_state.py` owns that rule. `reviewers_completed`
must contain exactly the effective `approvers_required_list`, or the full panel
when that setting is absent. absent legacy receipts cannot establish completion.
receipt production is owned by [reviewer orchestration](reviewer-orchestration.md#completed-reviewer-responses).

any reviewer error, missing or invalid final adversary response, wrong adversary
identity, no-findings response without approval, shallow approval, or legacy
shallow give-up returns `REVIEW_INCOMPLETE`.
final adversary approval requires at least one nonblank `evidence.files_read`
entry. this completion requirement does not change the panel's shallow-review
classification or establish assigned-file coverage.
invalid required-panel configuration or an unreadable reviewer schema is a
`SETUP_ERROR`. incomplete reviews use §4i's no-commit record path and Step 5's
local report, without creating findings or entering the edit phase.

after the final CI wait and comment fetch, observe `current_head` and
`remote_head` immediately before invoking completion. both must equal the
reviewed head; a mismatch returns `EXTERNAL_PUSH` with `causes` naming
`local_head`, `remote_head` or both. missing observations or a
failed observation command are `SETUP_ERROR`. do not reuse iteration-entry SHAs.
Pass `remote_base` as the PR's base branch and that branch's current tip from
the same fresh `pr_refs.py` read as `remote_head`. §4a's `review_base` comes
from an earlier read of that source; never pass it as `remote_base`.
The head comparison comes first. When both heads match, a
missing `review_base` in history returns `REVIEW_INCOMPLETE`.

A base that only fast-forwarded does not invalidate the review. The base holds
when the branch name is unchanged, the reviewed base SHA is an ancestor of the
current tip, and the reviewed head merges cleanly into that tip
(`git merge-tree --write-tree`). Any other difference returns `EXTERNAL_PUSH`
with `base_changed: true` for
[Step 5 publication](step5-summary.md#terminal-metric-write-mandatory). The
check fetches the base branch from `origin`; a failed fetch or other git error
exits nonzero and routes to `SETUP_ERROR`.

the [completion invocation](comment-handling.md#success-gate-4d1) supplies these
inputs and then applies the existing comment gate.

## NO_PROGRESS

Compares the current blocker set against `history[-1]` and `history[-2]`, each **separately**.

- **Equal size plus a one-to-one pairing.** Containment scans are not enough in either direction:
  matching is neither transitive nor injective, so one current blocker can satisfy two previous ones
  (lines 10 and 20 are both within the window of 15) and a genuine shrink from two blockers to one
  would read as unchanged. Each current blocker must pair with a *distinct* previous one.
- **Two entries, never pooled.** An oscillation (a fix for A reintroduces B, whose fix reintroduces
  A) never repeats consecutively, so `history[-1]` alone would run to `MAX_ITERATIONS` pushing a
  commit per iteration. But pooling the two entries into one candidate set is also wrong: a current
  `{A,B}` would match a union of `{B}` and `{A}` and fire on a set that repeats neither iteration.
- **Promoted blockers count.** `promote_findings.py` appends a promoted suggestion to its
  `blockers[]` partition without rewriting `severity` (the severity rewrites are the merge-layer
  adversary-blocker-over-nit override, which lands with `severity: "blocker"` and matches the filter, and the
  `loop_written_test` demotion, which rewrites to `suggestion` and leaves `blockers[]`), so a `severity == "blocker"` filter alone
  drops every promoted blocker from the lookback and an unchanged one would never fire. The
  effective set is reconstructed from `addressed[]`, which records each promotion by file, line and
  summary. Its `fixed_from` records are suggestions and nits §4e fixed, not promotions, and do not
  count. `NO_PROGRESS` never fires on an empty blocker set, so iterations that only apply required
  fixes are bounded by `max_iterations`.
- **Deferred blockers do not count.** `promote_findings.py` routes every `out_of_scope` finding to
  `deferred[]` whatever its severity, so one persisted with `severity: "blocker"` was never in the
  set the loop tried to fix. Counting it adds an entry the current set never has, so an unchanged
  in-scope set fails the equal-size check, and a finding's first in-scope appearance reads as a
  repeat.
- **The two sides are not the same kind of set.** What the caller passes is this iteration's
  synthesized panel blockers, which are **pre-adversary**: §4d evaluates `NO_PROGRESS` before §4d.0
  runs. What it is compared against is the **post-merge** set persisted in `history[].findings`:
  panel blockers plus any adversary endorsements, unmatched adversary findings, and
  blocker-over-nit overrides merged in by §4d.0/§4d.0.5, because §4i writes at iteration end. Don't "fix" the caller to pass a post-adversary set.

### how blockers are matched

`finding_matcher.is_match_or_summary`, which is the §4c dedupe rule (see
[`synthesis.md`](synthesis.md)) plus one fallback. Reviewers reword the same finding between runs, so
string equality lets a stuck loop keep going.

Synthesis requires both `file` and `line` before calling `is_match`. The lookback checks locations
first, then compares normalized summaries by exact equality when either side lacks a location. This lets
CI-derived blockers without a line match a repeat.

Four details in that fallback are load-bearing:

- absence is `is None`, not falsiness, so `line: 0` stays a location rather than becoming a
  summary-only comparison against something hundreds of lines away
- the §4c rule is tried **only** when both sides are located. `is_match` reads two absent `file`
  values as equal, so trying it first would let two unlocated findings with nearby lines match on
  fuzzy overlap instead of the exact summary equality this fallback is for
- a `file` named on **both** sides must agree, or the same summary in two different files reads as
  one repeated finding. One side omitting it is fine, which is the case the fallback is for
- a summary that normalizes to an empty token set never matches, mirroring `token_overlap`'s
  treatment of no-signal input

## CI_STUCK

Walks `history` backwards to the most recent failure with a nonempty list of valid `ci_failed_checks`.
It fires on a **non-empty intersection** with this visit's names.

- **Not `history[-1]`.** §4d.1 runs only when the panel has nothing left to flag, so iterations in
  between persist `ci_status: "skipped"` and no names. Absent and `[]` mean the same thing.
- **Only `ci_status: "failure"` entries count.** §4i records names on a failure, so names riding on
  a success or skipped entry are stale or malformed. Honouring them would fire `CI_STUCK` spuriously
  and, when the stale names are disjoint, hide an older real failure behind them.
- **Not set equality.** `{build, lint}` followed by `{build}` is a stuck `build`; equality would read
  the departed `lint` as progress and keep looping.
- Only names are compared. Whether the commits in between "addressed" the failure is unanswerable in
  practice: the loop commits every iteration, so the answer is always yes and the exit would never
  fire.

See [`ci-conversion.md`](ci-conversion.md) for how `ci_wait.sh` exit codes map to statuses.

## When history is unusable

Missing or empty `history[]` gives both checks no prior evidence. The `NO_PROGRESS` lookback skips an
entry with an unparseable finding or promotion record because dropping just that record could make a
shrinking blocker set appear to repeat. It still consults the other lookback entry. `CI_STUCK` uses
the failure status and check names independently of finding records.

`NO_PROGRESS` validates saved findings against the full
[`history[].findings` schema](../templates/state.schema.json) before filtering for blockers.
A missed repeat costs iterations up to `max_iterations`. A spurious repeat aborts a healthy run.
`select_panel.py` runs the full panel when it cannot trust history, so an open blocker keeps
its reviewer.
