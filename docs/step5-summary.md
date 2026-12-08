# Step 5: final summary comment

This document owns final-summary routing and rendering. [Step 5 in `SKILL.md`](../SKILL.md#step-5-post-final-summary-comment) owns the posted comment contract.

## Terminal-status routing

A stale selection during setup or iteration entry (exit 15) ends locally before routing. Apply [Step 5's snapshot and dry-run rules](../SKILL.md#step-5-post-final-summary-comment) before choosing a comment template.

| Status | PR comment template |
| --- | --- |
| `SUCCESS` | Ready-to-merge template |
| `MAX_ITERATIONS`, `NO_PROGRESS`, `TESTS_REGRESSED`, `CI_STUCK`, `EXTERNAL_PUSH`, `USER_STOPPED` | Needs-attention template |
| `SCOPE_SPLIT_RECOMMENDED` | Needs-attention template with the recommended split section populated from the `pr_scope` block in state |
| `REVIEW_INCOMPLETE` | A required review or comment operation did not complete. Report the failed operation locally; do not post a final PR comment. |
| `SETUP_ERROR` | No PR comment. If the saved loop is eligible, write the terminal metric before printing the diagnostic. Print a concise stderr message naming the script and exit code (e.g. `SETUP_ERROR: scripts/fetch_sonar.sh exited 1: jq not installed`) and return. |
| `DRY_RUN_COMPLETE` | No PR comment. Report all partitions from [§4c](../SKILL.md#4c-synthesize) in the session and return. §4c already recorded the findings through §4i's no-commit path and skipped comment disposition and replies. |

## Terminal metric write (mandatory)

Use the retained `LOOP_IDENTITY` from setup. With no bound identity, report
the terminal outcome locally. With a bound identity, run the [Step 1
selection recipe](resume.md#loop-identity) with `LOOP_IDENTITY` set and
`--iteration "$LOOP_ITERATION"` in place of `--observe`. If the selected
loop is gone, completed, different or at a different iteration, report locally. Use the returned `state` snapshot for the dry-run
decision and saved summary inputs. The selector reads the snapshot under the
state lock so it sees the result of scope persistence or rollback. Save it to a private temporary
file and retain its path as `SUMMARY_STATE` for rendering helpers.

For a comment route, write the rendered body to `SUMMARY_BODY` and pass the
body and its state snapshot to the terminal helper. This helper is the sole
summary publisher. On a local-only route, omit both file arguments and run the
helper before returning, including for a dry-run scope split. Include the
invocation’s reservation when it still owns the iteration.
For a terminal decision from Step 4, pass `--from-iteration` so the locked
admission still honors a scope abort that appeared during review.
Pass `--allow-draft` on the initial publication when the invocation permits drafts.
If the completion decision reports `base_changed: true`, pass `--base-changed`
so recovery can distinguish a base mismatch from another `EXTERNAL_PUSH` cause.
Any other `EXTERNAL_PUSH` summary needs `--cause` on its first publication,
once for each cause its producer reported: an `External push cause:` line from
`fetch_pr.sh` or `safe_push.sh`, a `causes` entry from the completion decision,
or `dirty_tree` for the §3.6 working-tree guard. A replacement render takes none.

```bash
LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="$LOOP_ITERATION" \
  LOOP_RESERVATION="${LOOP_RESERVATION:-}" TERMINAL_STATUS=<status> \
  bash "$SKILL_ROOT/scripts/write_terminal_metric.sh" \
  --summary-body "$SUMMARY_BODY" --summary-state "$SUMMARY_STATE"
```

The helper holds the state lock through selection validation, marker lookup,
publication, completion and the metric append. After the marker lookup it
checks an approval's reviewed refs, CI and feedback again. Every other summary
needs a PR that is still eligible for review-loop writes, and an `EXTERNAL_PUSH`
summary also needs every recorded cause, or its base mismatch, to still hold
(base mismatch per the [base rule](exit-conditions.md#required-reviews-at-completion)).
A summary saved before causes were recorded holds on any checkout or head mismatch.
A changed result exits 17 with `action: "recover"`. With no outstanding attempt, an owned
comment with the same rendered body confirms publication without a write.
Exit 15 ends locally for a
superseded selection, a competing writer or another invocation's pending summary. A superseded local-only invocation
exits 0 without recording completion or a metric. Exit 16 reports a publication failure
and leaves the loop unfinished. Stop there so a later invocation can recover
the saved intent. Exit 17 supplies current state in `.state` when the saved
scope decision changed. Apply the live abort or continue decision, rerender a
split from that state when applicable, and preserve checkout-safety precedence.
If exit 17 returns `action: "recover"`, discard the rendered candidate and
repeat recovery with the returned `.identity` and `.iteration`.
Other failures report locally. A metric append failure after completion does
not roll back a confirmed publication.

## Recover a pending summary

When Step 1 observes a matching pending intent, append `--reconcile-only` to
the recovery command below after authentication and before the PR eligibility
decision. This can confirm an outstanding mutation even if the PR is now a
draft. Surface an unconfirmed result and retain the intent. The normal
eligibility checks still apply to subsequent publication, completion, and
review.

When Step 2 exits 16, retain the identity and count that it emitted. Run
recovery with `--allow-draft` only when the invocation allows drafts.

```bash
LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="$LOOP_ITERATION" \
  bash "$SKILL_ROOT/scripts/write_terminal_metric.sh" --recover
```

- `action: "complete"` has recorded the terminal result. For a local-only
  result, report its `reason`.
- For `action: "render"`, replace `LOOP_IDENTITY` and `LOOP_ITERATION` with
  the returned `.identity` and `.iteration` before publication or another retry.
  Render `.state.pending_summary.replacement.status` from that snapshot. Use
  the replacement’s `reason` for the local diagnostic and its `ci` field for
  the failed or indeterminate CI statement when present. Save the exact `.state` as
  `SUMMARY_STATE` and invoke the terminal helper with the rendered body.
  Pass `--allow-draft` here as well if the invocation permits drafts.
- `action: "continue"` supplies a new identity and the preserved count. Start
  at Step 2 with that selection. Normal resume refreshes the base ref and
  dispatches a full panel.
- Exit 17 with `action: "recover"` means the terminal evidence changed
  during publication. Run recovery again with the returned `.identity`
  and `.iteration`.

Recovery checks checkout safety before replaying a terminal decision. For
`SUCCESS`, the PR's base must still hold against `history[-1].review_base` under the
[base rule](exit-conditions.md#required-reviews-at-completion).
Recovery also checks current CI on the reviewed head, the fix commit for a
`fixed_after_approval` entry, and reruns the
completion gate. While the reviewed refs and checkout still match, a failed
feedback fetch leaves the summary pending. Recovery refreshes the ready
summary’s CI sentence, and publication verifies it again. When CI now fails, recovery starts a new
review if budget remains or reports the budget exit with failed CI. New
review work uses the normal CI failure handling.

Each mutation includes a hidden marker with its saved attempt ID. Reconciliation
requires that marker on the matching comment. A missing comment or matching
visible wording without the marker does not prove that the attempt resolved.
Keep the intent until the write is observed or there is
definitive rejection evidence. After obtaining that evidence, run recovery
with `--rejected-attempt <attempt-id>` to mark that specific attempt retryable.
This prepares a retry without publishing.

## Local terminal output (not the posted comment)

Separate from the posted PR comment, the Step 5 terminal (stdout) output may include a per-iteration model-routing recap read from `history[].model_routing`, e.g. `iter 2: reviewer=sonnet, adversary=opus, delta_gate=haiku`. This is local observability for the operator and is governed by [`model-overrides.md`](model-overrides.md#observability-and-recording). It must **never** be written into the posted PR comment: concrete model/tool names there violate the [Step 5 attribution rule](../SKILL.md#step-5-post-final-summary-comment).

## Promoted-item provenance suffix

For any `addressed` or outstanding item whose history record carries `promoted_from: "suggestion"`, key the suffix on `promotion_reason` (the schema's canonical field on `addressed[]`/`deferred[]` provenance objects), not on `promoted_by` alone. Three of the schema's `promotion_reason` values carry `promoted_by: "adversary"` and they describe different paths:

- `promoted from suggestion, agreed by <N> personas` when `promotion_reason: "multi_source"` (N = `source_reviewers.length`).
- `promoted from suggestion, endorsed by adversary` when `promotion_reason: "adversary_endorsed"`: the adversary endorsed an existing panel suggestion via the [§4d.0.5 matcher](synthesis.md#matcher).
- `promoted from suggestion, adversary finding with verified evidence` when `promotion_reason: "evidence_gated_solo_adversary"`: the adversary raised the suggestion alone and the [§4d.0.5 evidence gate](adversary.md#evidence-gate-verification-evidence-gated-solo-adversary-path) promoted it; no panel suggestion was endorsed.
- For `promotion_reason: "evidence_verification_failed"` the item lives on `deferred[]` (not promoted), so no suffix renders; the deferred bullet uses the standard ``<file:line>`: <summary>`` shape from `templates/summary_needs_attention.md`.

The canonical home for the `promotion_reason` enum is `templates/state.schema.json`; if values are added or removed there, update the bullet list above to match.

The suffix is a trailing parenthetical after the `` `<file:line>`: <summary> `` text on the same bullet, separated by a space.

> Example of a promoted-item bullet:
> ``- `src/auth.ts:42`: missing audit log on login (promoted from suggestion, agreed by 2 personas)``

## Carrying open suggestions and nits

Both templates render their suggestion and nit bullets from the **open sets**, every such finding the loop raised and nothing has settled since, not from one iteration's partitions:

```bash
echo '{"iteration": <n>, "suggestions": [...], "nits": [...], "blockers": [...], "findings": [...], "deferred": [...],
       "panel_ran": [...], "reviewer_errors": [...], "shallow_review": [...],
       "forced_full_sweep": <bool>}' \
  | python3 "$SKILL_ROOT/scripts/collect_open_findings.py" --state "$SUMMARY_STATE"
```

stdin is this iteration's synthesized partitions, passed through from `promote_findings.py` unchanged, plus the raw findings used to build this iteration's history and what §4a.1 and §4c know about who reviewed. Retain out-of-scope findings for this input before rendering their deferral strings. The script walks `history[]` and returns `{suggestions, nits, carried}`.

For a history-only resume, pass `{"iteration": <n>}`. A live round can withdraw a suggestion or nit by omission only when its corresponding array is present. Supply all three of `suggestions`, `nits`, and `blockers` to complete an older approval whose findings were omitted. Pass any `deferred` findings separately, including when all three arrays are empty.

| Field | What to pass |
| --- | --- |
| `iteration` | The iteration Step 5 is exiting from, read off `history[]` rather than computed: `history[-1].iteration` when §4i already appended this iteration (the §4d.1 `SUCCESS` path, and any other path where you ran §4i), `history[-1].iteration + 1` when it did not, and `0` when `history[]` is empty. Do not derive it from `state.iteration`: that is the *last appended* entry's number, which is the same value in the first case and one short in the second. |
| `suggestions`, `nits` | This iteration's partitions verbatim. Do not add a `reviewer` field; the owner is read from `source_reviewers`, which is what a synthesized finding carries. |
| `blockers` | De-duplicate promoted suggestions. Include this array when supplying the complete result for an older approval. |
| `findings`, `deferred` | Raw current findings, including out-of-scope items, and the current deferral partition. These settle prior open items even before history is appended. Deferral strings remain presentation text; structured provenance retains the identity of failed-evidence findings. |
| `panel_ran` | `panel_selection.ran` for this iteration. |
| `reviewer_errors`, `shallow_review` | This iteration's, from §4c. Selection is not review: without these, a persona whose output failed validation or came back shallow reads as having looked again. |
| `adversary`, `adversary_shallow_giveup` | Optional, and shaped like their `history[]` counterparts. Pass them when §4d.0 ran this iteration; the adversary is not in `panel_ran`, so without them it reads as not having reviewed. |
| `forced_full_sweep` | `true` when the pre-approval sweep completed the full panel. |

Run it on every terminal status that posts a comment; an empty set omits its section like any other. `iteration: 0` is legal and is what an empty `history[]` calls for (`SCOPE_SPLIT_RECOMMENDED` from Step 3.5, and `EXTERNAL_PUSH` from §3.6 on a first run), and it returns empty sets because there is nothing to accumulate. A §3.6 abort on a *resume* is not that case: `history[]` is populated, so pass the real number and the accumulated sets come back. `DRY_RUN_COMPLETE` posts no comment and reports its own partitions from §4c.

Why it exists: a delta-gated iteration runs a subset of the panel (`docs/delta-gate.md`), so a suggestion or nit raised earlier is persisted in `history[].findings` and counted in `n_suggestions` / `n_nits`, then never revisited. Rendering only the last iteration's partitions drops it. The pre-approval forced full sweep closes that gap on the approval path alone; `MAX_ITERATIONS`, `NO_PROGRESS`, `TESTS_REGRESSED`, `EXTERNAL_PUSH` and `USER_STOPPED` all exit without one.

### Resolution rule

An item raised in iteration `i` stays open unless some later iteration settled it:

| What a later iteration did | Effect on the item |
| --- | --- |
| Re-raised it (matched per [the blocker lookback rule](exit-conditions.md#no_progress)) | Stays open with the newer file/line, still dated `first_seen_iteration: i` |
| Re-raised it as a blocker, promoted it, or deferred it | Dropped: that section owns it now |
| Fixed it: `addressed[]` holds its `fixed_from` record, which the raising iteration can also carry | Dropped; a later re-raise opens it again |
| Ran its owning persona and did not re-raise it | Dropped: the owner looked again and let it go |
| Skipped its owning persona | Settles nothing; the item carries |

When a re-raise and a deferral match an earlier finding equally well, the re-raised open item keeps
the earlier date. This applies to both live summaries and saved replay.

An item's owning personas are its `source_reviewers`, every one of them. Persisted rounds use `reviewers_completed` when present. Legacy rounds use a valid `panel_selection.ran`, or the effective panel after a recorded `forced_full_sweep`. The current stdin round uses `panel_ran`, or the effective panel for a forced sweep. `reviewer_errors[]` and `shallow_review[]` disqualify the named reviewers. Unreadable review evidence cannot withdraw a finding.

Owners **accumulate across sightings**, including those from earlier partial panels. If any sighting has unknown ownership, a later partial re-raise cannot establish all its owners. A legacy finding with only the singular `reviewer` is treated as that persona's alone. The adversary is not a panel persona. An adversary-owned finding requires a usable adversary review before its absence can withdraw it.

New entries carry `findings_recorded`, so an empty saved approval can establish a withdrawal. An empty legacy approval can represent omitted findings and leaves them open when its partitions are unavailable. Pass the current iteration number and its `suggestions`, `nits`, and `blockers` arrays to fold the live result into a saved round. The fold retains saved review evidence and honors a forced sweep for a legacy round without receipts.

### What this does not accumulate

`deferred[]` is still rendered from the last iteration's partition. An item a later iteration re-raised as `out_of_scope` therefore leaves the open sets (its owner did look again and re-tiered it) and appears under the deferred section only if that happened in the final iteration. Only the suggestion and nit partitions accumulate, because they have no other venue; carrying deferrals would be the same work on a third partition. Omit a deferred item whose `fixed_from` record its iteration's `history[]` entry carries: it was fixed, not deferred.

### Rendering the open sets

Bullets keep the `` `<file:line>`: <summary> `` shape. The script drops `reviewer` from every item deliberately: the posted body must not claim attribution, and a field the renderer never receives cannot leak into it. `first_seen_iteration` and `carried` are local observability. Order by them if it helps, but neither is rendered.

## Template: ready to merge (internal status `SUCCESS`)

Body lives in `templates/summary_ready.md`. Render verbatim, substituting `<N>`, the per-iteration `<...>` bullets, and the suggestion and nit bullets from the open sets above.

Each iteration bullet describes that iteration's merged review result from its `history[]` entry: blockers, suggestions, nits and deferrals from every reviewer that ran, and what was addressed. Deferrals are the items in `deferred[]`, including out-of-scope findings whatever their severity. Count legacy `addressed[]` entries with `promotion_reason: "evidence_verification_failed"` as deferrals too. Count an in-scope finding as a blocker when its severity is `blocker` or `addressed[]` holds its promotion record; a promoted suggestion keeps `severity: "suggestion"` in `findings`. A `fixed_from` record is a suggestion or nit fixed that iteration: describe it as addressed, not as a blocker or a deferral. State the blocker count separately from the other findings, and describe findings by severity, never by the reviewer that raised them. Write "no findings" only when the iteration's complete result is known to be empty. For the final iteration, use the partitions passed to `collect_open_findings.py`; they equal its recorded findings when those exist. The `findings_recorded: true` marker makes an earlier approval's empty findings array authoritative. Check the deferral records before describing the iteration as empty. For a legacy empty approval with no marker, say it had no blockers and that its non-blocking result was not recorded.

Use `no ci checks were found on this pr.` for `ci_status: "skipped"` when the CI wait found no registered checks. For `ci_status: "success"`, use the snapshot recipe below. For a `fixed_after_approval` entry, key the sentence on the [fix-commit wait](ci-conversion.md#required-fix-commit) instead: exit 0 uses the recipe on that wait's `CI_SNAPSHOT`, exit 4 the no-checks sentence.
Keep the lead line, `all review checks pass.` followed by the CI sentence, intact as the first line after the marker that is neither blank nor an ATX (`#`) heading, with a blank line after it, so pending approval recovery can refresh it. Other templates never open with that lead.

`ci_wait.sh` also exits 0 when every registered check has bucket `skipping` (all checks passed or only skipped). With `ci_status: "success"`, read the buckets from the private `CI_SNAPSHOT` retained by §4d.1.

```bash
set -e
HAS_PASS=$(jq -rs '
  if length == 1 and (.[0] | type == "array" and length > 0 and
    all(.[]; .bucket == "pass" or .bucket == "skipping"))
  then .[0] | any(.[]; .bucket == "pass")
  else error("invalid CI snapshot for a successful wait")
  end
' "$CI_SNAPSHOT")
if [[ "$HAS_PASS" == true ]]; then
  printf '%s\n' 'ci is green.'
else
  printf '%s\n' 'all ci checks were skipped.'
fi
```

## Template: not merge-ready (every other status that posts a comment)

Body lives in `templates/summary_needs_attention.md`. Render verbatim, substituting the lead sentence, blocker bullets, CI status, iteration count, deferred bullets, and the suggestion and nit bullets from the open sets above.

For `EXTERNAL_PUSH`, the lead sentence states the verified outcome from the producer's diagnostic and claims no mismatch outside the recorded causes. A `safe_push.sh` exit recorded as `local_head` gates only the unpushed commit, so its lead reports the remote state as observed at the time. A replacement claims only the mismatch its `reason` names: a cleared-cause or checkout replacement says the checkout or PR head no longer matches the reviewed state, and a base replacement says the PR base moved off the reviewed base.

For `TESTS_REGRESSED`, use the lead sentence to identify the discarded edit. Under outstanding blockers, keep the original unresolved finding and list each local check that still failed or did not run, with a sanitized explanation. Keep raw validator output local. Keep remote CI in the CI status field. Exclude reverted fixes from addressed items.

For `USER_STOPPED`, the lead sentence is "the review was stopped on request after reviewing round <N>, with the blockers below still open." The stop lands before that round's edits and §4i record, so `iterations completed` stays the persisted count, one less than the round named in the lead.

When the last `history[]` entry is `fixed_after_approval`, its `ci_status` describes the approved head, not the fix commit. Take the CI status from this run's [fix-commit wait](ci-conversion.md#required-fix-commit) instead: `green` on exit 0, the failing check names on exit 1, `not run` on exit 4, and `indeterminate` when this run did not observe that wait.

## Additional section: `SCOPE_SPLIT_RECOMMENDED` only

When the terminal status is `SCOPE_SPLIT_RECOMMENDED`, the needs-attention body's lead sentence is "this pr was paused to split its changes into smaller prs (\<new_loc_total\> new LOC, configured threshold \<threshold\>)."

Replace the findings sections with the body in `templates/summary_split_addendum.md`. Replace the outstanding blockers, ci status, iterations completed, suggestions, deferred and nits sections.

If the agent returned `verdict: "atomic"` the loop never reaches this status (it continues to Step 4 instead), so this section never renders for atomic verdicts.

## Rules

- Prose is neutral: no "this loop did X", no "the agent concluded Y". No headings, bold labels or em dashes. Sentence starts are lowercase, except identifiers, file paths, check names, proper nouns and acronyms other than `pr` and `ci`.
- Omit empty sections entirely (no "deferred: none").
- Keep under ~60 lines. Link to the PR diff or file lines for anything that needs depth.
- Do not list reviewer persona names as sources. Aggregate findings by file/line, not by reviewer.
- Never name subagent models/tiers in the posted comment; model routing is local-only (see the local terminal output section above).
- a reviewer comments section renders each root's latest successful disposition from `comment_ledger`, plus a brief acknowledgement of issue/review-level comments from the reviewed `human_comments` snapshot. omit the section when there were no reviewer comments. reply, ledger, and baseline mechanics: [`comment-handling.md`](comment-handling.md).
