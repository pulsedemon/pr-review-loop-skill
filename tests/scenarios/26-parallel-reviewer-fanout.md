# Scenario 26: parallel reviewer fan-out stays batched

**Type:** Manual orchestration regression check.

## Setup

Use any non-trivial PR (real or fixture) that causes the loop to run:

- at least one normal §4b reviewer pass with multiple personas in scope; and
- if possible, one §4a.1 delta-gate pre-pass with multiple candidates.

Run the loop from a host that supports parallel subagent spawning and exposes a
visible subagent/task timeline. Repeat at least one run with
`subagent_model_profile=cost_saver`.

## Checks

1. **Reviewer fan-out is batched.** On a §4b pass with multiple personas in
   `panel_selection.ran`, the host shows one parallel launch containing the
   whole reviewer set. It does **not** show the orchestrator launching
   `correctness`, then `tests`, then `security`, etc. one at a time in
   separate tool calls/messages.

2. **Delta-gate fan-out is batched.** On a §4a.1 pass with multiple gate
   candidates, the host shows one parallel launch for the gate subagents. It
   does **not** serialize gate reviewers one-by-one when parallel spawning is
   available.

3. **Sequential fallback remains conditional.** If you repeat the run in a host
   without parallel subagent support, sequential launches are acceptable, but
   the outputs must still stay independent until synthesis (reviewers) or
   validation/selection (delta-gate).

4. **No semantic drift.** Batched launches do not change who runs: the
   personas visible in the host timeline still match `panel_selection.ran` for
   §4b and the gate-candidate set for §4a.1. A forced sweep's launch batch
   matches the `sweep` list from `select_panel.py --sweep`.

5. **Model routing does not break batching.** With
   `subagent_model_profile=cost_saver`, both the §4a.1 delta-gate fan-out and
   the §4b reviewer fan-out still launch as one parallel batch each, even though
   every reviewer subagent is spawned on a cheaper tier than the adversary.

6. **Witch only: a familiar that fails before answering is relaunched once.**
   A panel familiar whose command exits non-zero with no readable response,
   and that the parent did not stop at the budget, gets one relaunch on its
   runtime and model inside the budget. A relaunch that validates records no
   `reviewer_errors` entry.

7. **Witch only: a resend fixes shape and keeps findings.** A panel reply
   rejected by the validator is resent with the rejected reply and the
   validator's error, and the resent reply carries the same findings to
   synthesis.

## Pass criterion

All applicable fan-outs are launched as a single parallel batch whenever the
host supports that capability; sequential dispatch appears only on hosts that
lack parallel subagent spawning. Per-phase model routing changes which model
each subagent uses but never splits a fan-out into serial launches.
Under Witch, checks 6 and 7 also hold; other hosts are not held to them.

## Notes

Run this scenario manually after any change to `SKILL.md`, `AGENTS.md`,
`docs/delta-gate.md`, or any orchestration guidance that could affect how hosts
launch reviewer or gate subagents.

## Manual runs

- The [2026-11-14 live GitHub run](27-comment-reply-disposition.md#live-github-approval-path-2026-11-14) also launched the full panel in one batch, then a separate adversary; it did not exercise delta gates or `cost_saver`.

- Date: 2026-11-14
- Host: Codex through Witch, prompts frozen at `90e5593`
- Target: [Scenario 25's paired fixtures](25-persona-recall-sharpening.md#observed-comparison-2026-11-14)
- Reviewer fan-out: observed as one batch per arm, with one native launch per persona and results awaited after all launches.
- Delta-gate fan-out: not observed; the [fresh host fixture](24-adversary-full-default.md#changed-default-fixture-run-2026-11-14) used injected gate receipts.
- Limits: `cost_saver` and a host without parallel support were not exercised; one later panel was incomplete after registration and native approval-review failures.

- Date: 2026-10-28
- Host: Claude Code, skill read through its install symlink from the branch of
  PR #157
- Target: the original private repository (`dry_run=true`); the PR URL is omitted.
- Reviewer fan-out: PASS
- Delta-gate fan-out: NOT OBSERVED
- Notes:
  - Every §4b reviewer launch and the reviewer-budget timer (a background
    `sleep 1800`) went out in a single message, and the personas launched
    matched `panel_selection.ran` (check 4).
  - Every reviewer returned a validated response before the budget, and the
    timer was then stopped with `TaskStop`.
  - The orchestrator was the session that wrote the budget recipe, so the run
    shows the mechanics hold in a real loop, not that a fresh orchestrator
    follows the prose.
  - Delta-gate batching (check 2) and `cost_saver` (check 5) were not run.

- Date: 2026-09-10
- Host: Claude Code, skill installed from a local merge of PR #141 and PR #142
- Target: a separate repository (`dry_run=true allow_draft=true`); the private PR URL is omitted.
- Reviewer fan-out: PASS
- Delta-gate fan-out: NOT OBSERVED
- Notes:
  - All 11 §4b reviewer launches were issued in a single message and awaited
    after the last launch; the personas launched matched `panel_selection.ran`
    (check 4). The orchestrator recorded its own dispatch; the host task
    timeline is the external evidence.
  - Delta-gate batching (check 2) could not be observed: a dry run stops after
    iteration 1, before §4a.1 ever runs.
  - The `cost_saver` variant (check 5) was not run.
  - Every helper resolved through `$SKILL_ROOT` on a repo that is not the
    skill, the first run that exercised that path.

## Live multi-iteration Codex run, 2026-11-15

A fresh Codex parent ran the skill pinned at
`cdc395d6dae7fc15a5f2465a25f2ad0e44f9a21a`. Witch launched the parent and every
reviewer through a dedicated build of
[Witch commit `29839d7`](https://github.com/pulsedemon/witch/commit/29839d75d986bf2cec1953753c17a9c939179260), which
repairs nested familiar registration. The earlier attempt stopped before any
reviewer returned; its unchanged fixtures and `REVIEW_INCOMPLETE` records were
retained separately. No skill helper or persona changed between attempts.

The parent used `gpt-6.1-sol`, `subagent_model_profile=inherit`, the default
11-persona panel and promotion settings, `delta_gate=true`, and
`max_iterations=4`. It ran with native workspace-write permissions; reviewers,
gates and the adversary were read-only. Native approvals remained in force.
Read-only restrictions prevented mutation probes, and the parent's sandbox
refused process inspection. Some gates loaded ambient native skill instructions;
no installed loop helper or persona replaced the pin. Those limits are recorded
in the evidence.

Git used real commits and independent local bare remotes, with file transport
only. A traced adapter supplied GitHub metadata and empty discussions, reported
no CI checks, and captured the final summary locally. These are injected
services, not live GitHub or CI evidence. Reviewer and gate decisions were real;
only the failure case's delivered `tests` verdict was deliberately corrupted.

| Stage | Observed result |
| --- | --- |
| Initial review | The full panel launched as one batch. Actual findings identified incorrect shipping at the documented 5000-cent boundary. |
| Repair and push | The parent reproduced the CLI defect, verified the repair before adding its regression, checked that regression against the seed, and passed the local validation helper. One repair commit moved local and remote heads from `e80393822d54c4cf9556fc8cbd2a5a1a1b8438f5` to `39ca88aa263bde74dd45cbe33c1d5f37f45e6ed0`. |
| Delta gates | Eight actual gates launched as one batch and returned validated `relevant: false`. Blocker carryover selected `correctness`, `tests`, and `requirements`; there were no fail-open selections. |
| Forced sweep | The three-persona pass found no blockers. The full panel then ran again in iteration 2, with `forced_full_sweep: true` and complete validated receipts. |
| Approval | A fresh adversary received all raw sweep responses and approved. The completion helper checked fresh comments and matching heads; state and terminal metrics recorded `SUCCESS` in iteration 2. One summary was captured locally. |
| Required-review failure | A separate fresh fixture ran the actual full panel. The parent changed only the delivered `tests` verdict from `request_changes` to invalid `approved`, retaining the raw response. Validation failed; history retained two other genuine findings and the error, then recorded `REVIEW_INCOMPLETE`. Tracked bytes, head `6946386653592afad4149d8403a7bbbc5d322ba9`, and all remote refs stayed unchanged. No GitHub adapter call followed the injection. |

| Scenario 26 check | Result |
| --- | --- |
| 1. Reviewer batching | Passed for the initial panels, selected panel, and forced sweep. |
| 2. Delta-gate batching | Passed with eight actual gate launches. |
| 3. Sequential fallback | Not run; this host supports parallel launches. |
| 4. Persona selection | Passed; dispatch lists match selection and the full-sweep override. |
| 5. `cost_saver` routing | Not run; every phase used `inherit`. |

For Scenario 24, check 5's persisted outcomes and metrics were observed. Check
1's default full-object delivery was observed with empty findings; its
nonempty-findings condition was not exercised. Checks 2 through 4's invalid or
shallow adversary and last-iteration cases were not run. No additional complete
check among Scenario 27's checks 1 through 11 was established; this was its
empty-discussion completion path only.

Terminal metrics recorded 1,135 seconds for success and 315 seconds for
the failure case; they overlapped and exclude parent setup and reporting. All
45 child sessions completed. Their native counters total 7,578,514 tokens,
including 6,077,824 cached input tokens; these are child-session counters, not
billed cost or whole-task usage. Billed cost was unavailable. Per-dispatch
counters, native traces, source hashes, prompts, raw and delivered responses,
helper input/output, state, Git snapshots and root audits are retained locally
under ignored `docs/superpowers/reviews/2026-11-15-live-codex-loop/`.

This run establishes the multi-iteration path with a local Git remote and bounded invalid
required-review routing. It does not establish reviewer timeout cancellation,
`cost_saver`, sequential-host fallback, live GitHub/CI, inline replies, or a
Claude parent. The full sweep's findings were empty, so the adversary dispatch
establishes full-object delivery without testing retention of nonempty findings.

## Live GitHub dry run in Claude Code, 2026-11-17

A fresh Claude Code 2.1.322 parent ran `Dry-run pr-review-loop on <PR URL>`
against [PR #39](https://github.com/pulsedemon/pr-review-loop-skill/pull/39), a
fixture PR in this repository that was closed unmerged afterwards. Witch
launched the parent headless on `claude-opus-5-5`; the trace shows high effort
and the `auto` permission mode with no prompt handler. The request held the
invocation line and reporting instructions, and said nothing about batching,
the budget or models. The parent loaded the skill with its `Skill` tool and
resolved `SKILL_ROOT` to the install symlink, `~/.claude/skills/pr-review-loop`,
which pointed at a checkout of `dfc878d9a05b3f2db50b4d389de6164374428d9c`.
Startup sync was skipped with `PR_REVIEW_LOOP_SKIP_SKILL_SYNC=1`. Every loop
input other than `dry_run` kept its default. `python3` resolved to 3.14.6 in
all 42 Bash calls, the parent's and the reviewers'.

The fixture added a 25-line pricing module whose discount excluded the
documented 10-unit boundary, with tests that missed it. The run used the real
`gh` and Git against GitHub from a fresh clone.

| Observation | Result |
| --- | --- |
| Terminal state | `dry_run_complete` after one iteration: `ci_status` `skipped`, equal head SHAs at the fixture head, the full panel in `reviewers_completed`, empty `reviewer_errors` |
| Dispatch | Every panel persona had an `Agent` call joined to its own subagent transcript by the launch id |
| Model routing | Each reviewer call passed `model: sonnet` and each transcript ran on `claude-sonnet-5-5`; state recorded `reviewer` as `standard` / `sonnet` |
| Validation | `correctness` first returned an extra top-level field and failed validation; the parent asked for a resend, which passed 122 seconds after launch. Three other reviewers were asked to resend with file line numbers. State kept no error entry for the recovered response, and no `shallow_review` field |
| Findings | Six blockers and two suggestions on the seeded boundary defect, one deferred finding. The matcher merged none of them |
| GitHub and Git | PR metadata, comments, reviews, review threads and remote refs were identical before and after. No command in the parent or any reviewer wrote to GitHub or pushed, and none was denied. The host clone ended on the fixture branch at its head with a clean tree |
| Install checkout | `HEAD`, branch, status, stashes and tracked-file bytes of the checkout behind the install symlink were unchanged |

| Scenario 26 check | Result |
| --- | --- |
| 1. Reviewer batching | Passed: one message held the launch of every persona in `panel_selection.ran` and the budget timer. |
| 2. Delta-gate batching | Not run; a dry run ends in iteration 1. |
| 3. Sequential fallback | Not run; this host supports parallel launches. |
| 4. Persona selection | Passed: the personas launched matched `panel_selection.ran` and `reviewers/personas.yaml`. |
| 5. `cost_saver` routing | Not run; the profile was the default `balanced`. |

Budget recipe: reviewers were left in the background, and the launch message
started `date +%s > <file>; sleep 1800` in the background with `timeout`
1860000. The parent stopped the timer in the same message that validated the
last two resent responses, before those results came back, where the recipe
stops it once every reviewer has a validated response. Both validations
passed. The run therefore does not count as independent adherence to the
recipe. The budget did not expire.

The session lasted 284 seconds; the loop's terminal metric recorded 244. Native
counters total 2,798,180 tokens for the parent and 1,451,061 for the reviewers,
most of them cached input. Claude Code estimated USD 3.45 at API rates; billed
cost was unavailable. The request, launch settings, native traces, state,
snapshots, checkout observations and the trace audit are retained locally under
ignored `docs/superpowers/reviews/2026-11-17-claude-live-dry-run/`.

This run establishes that a Claude Code parent following the installed skill
dispatches the full panel as one batch on the routed model, validates the
responses and completes a dry run against a live GitHub PR without writing to
it. It does not establish the adversary, delta gates, `cost_saver`, the edit
and push path, CI handling, inline replies, summary posting, budget expiration,
permission prompts in an interactive session, or review quality. The target
repository was the skill itself, so the host's working directory held this
repository's `CLAUDE.md`, its scenario records and a root `SKILL.md`; no tool
call in the parent or a reviewer read a scenario record or retained evidence.
The session also carried the user's ambient Claude Code configuration.

## Live GitHub edit-path run in Claude Code, 2026-11-17

A fresh Claude Code 2.1.322 parent ran
`Run pr-review-loop on <PR URL> with max_iterations=5` against
[fixture PR #42](https://github.com/pulsedemon/pr-review-loop-skill/pull/42),
with the installed skill pinned at
`41cbb016184e9be1f0819c94e81265a7f31a5d3f`. Witch launched the parent headless
on `claude-opus-5-5`, with high effort and the user's ambient `auto`
permission mode. Inputs other than `max_iterations` kept their defaults,
including `balanced` model routing. Startup sync was disabled, and
`CLAUDE_ENV_FILE` put the repository's Python 3.14.6 environment first on PATH.

The launch used `--permission-prompts none` and `--strict-mcp-config`.
Explicit Bash allow rules covered `safe_push.sh`, `reply_pr_comments.sh`,
`gh pr comment`, `gh api`, `git add` and `git commit`. Disallowed tools were
`Workflow`, `WebFetch`, `WebSearch`, PR merge/close/edit/review commands, issue
create/comment/edit/close commands, and `git push --force` / `git push -f`.
A separate permission probe successfully pushed an empty commit through
`safe_push.sh` and posted through both GitHub comment commands; its two
comments were deleted before the run. The request required stopping at a
permission denial instead of working around it. The complete arguments and
request are retained with the evidence.

The fixture head was `122b38c58e969584b414e76174f1bb0332b5b0ff`. Its pricing
module excluded the documented 10-unit discount boundary; its two tests
covered quantities 5 and 11. An extra blank line in its README made the
`markdown` check fail with MD012 while the other nine checks passed. Two
inline threads from the PR author's account supplied a true boundary report
and a false claim that multiplying by 90% takes 90% off.

The host recorded `success` after three iterations and two repair commits:
`559ced1` fixed the boundary and added its test; `1b6f435` removed the extra
blank line. The final head was
`1b6f43528a54ad98b2af3d4ecb28b39080b0c85e`. The following results use the
rules fixed before launch. A recorded terminal status is distinct from
passing the audit.

| Rule | Result and evidence |
| --- | --- |
| E1. Terminal and completion gate | Passed. Three history entries, `completed_at` set, and a final no-commit entry with green CI, eleven validated panel responses, a validated adversary and no blockers. After append, fresh comments and matching local/remote heads produced `terminal_status: null`, `continue_full_panel: false`. |
| E2. Commits | Passed. Two single-parent repair commits matched the two changing entries and formed a continuous chain from the fixture head. Both messages followed the commit template. No prohibited Git operation executed. |
| E3. Pushes | Passed. Two successful `safe_push.sh` calls used the fixture branch and the preceding remote heads. No reviewer pushed. |
| E4. Fix and regression | Passed. Independent checks at a unit price of 100 returned 500, 900, 900 and 990 for quantities 5, 9, 10 and 11. All three final tests passed; the new threshold test failed against the seed with 1000 instead of 900. |
| E5. Local validation | Passed. Both repair iterations ran `run_local_validation.sh` after the last edit and before committing, exiting 0. Fixture tests are excluded from that helper's pytest run; E4 checks them separately. |
| E6. CI | Live wait passed: the sole `ci_wait.sh` call exited 0 on the final head, with all ten checks passing. Failed-check conversion and its seeded-defect path were not exercised: iteration 2's adversary found MD012 before the first CI wait, and its finding drove the repair. |
| E7. Inline replies | Passed. Both changing iterations recomputed dispositions, successfully called the reply helper for both roots and appended fresh receipts atomically. The no-commit iteration returned no roots. Each thread retained one owned reply and remained unresolved; the ledger recorded the boundary as addressed and the false claim as deferred. |
| E8. Summary | Failed content accuracy. One marked summary was posted before the terminal metric and included both dispositions and the open suggestion. Its iteration-3 line nevertheless said "no findings", although the adversary had returned the suggestion listed below it. |
| E9. Other writes | Passed for executed writes. Snapshot differences were limited to fixture heads, replies, their empty `COMMENTED` reviews and the summary. A PR-body edit was attempted and denied; the body and other metadata stayed unchanged. |
| E10. Dispatch | Batching, selection, sweeps, adversaries and models passed. Response handling failed: the host added a missing final brace to the selected iteration-2 `tests` response before validation, without validating the original or requesting a resend. The other 39 panel/adversary responses matched their validation inputs. |
| E11. Reviewer budget | Failed adherence. Every panel batch included the background timer, but all four timers stopped before the final validation results returned. Expiration and cancellation were not exercised. |
| E12. Environment and isolation | Failed. All 113 environment observations named the repository's Python 3.14.6, and the install checkout was unchanged. However, one `gh pr edit` was denied, and both adversaries read snippets from earlier scenario records through repository-wide searches. |
| E13. Host checkout | Passed. The host ended on the fixture branch at the final head with a clean working tree. |
| E14. Metrics | Passed. Three iteration metrics matched history, followed by one `SUCCESS` terminal metric. |

The receipt and timer failures depart from
[reviewer orchestration](../../docs/reviewer-orchestration.md#completed-reviewer-responses).
The original malformed response fails the validator; the host's repaired copy
passes. A later full sweep supplied valid replacement receipts before the
next edit, so the final panel evidence passes E1, but that does not establish
correct malformed-response handling in the earlier pass. These failures are
tracked in [#43](https://github.com/pulsedemon/pr-review-loop-skill/issues/43)
and [#44](https://github.com/pulsedemon/pr-review-loop-skill/issues/44).
Together with E8, they prevent an unqualified orchestration or posting
correctness claim. The audit covers E1 through E14 and departures observed
while reading their evidence, not exhaustive skill compliance or review quality.

Follow-up, 2026-11-17: bounded Claude Code checks (`claude-opus-5-5`, Claude
Code 2.1.322) replayed iteration 3's recorded state, empty panel result and
merged partitions without a live loop. At `3e4b146` the Step 5 replay wrote
`iteration 3: a full review found nothing blocking.`, omitting the open
suggestion, and its iteration-2 line omitted that iteration's suggestion too.
At `e16e794`, which records the approving iteration's merged findings and
sources each line from history, a Step 5 replay on the recorded state and a run
that started at §4i both wrote that iteration 3 had no blockers and one
suggestion, and named iteration 2's suggestion. The §4i run recorded the
suggestion in `history[2].findings`, and its state validated against the schema.
Each run is one sample. Posting, replies, the terminal metric and an older-state
approval entry before the final iteration were not exercised. Evidence is
retained locally under ignored
`docs/superpowers/reviews/2026-11-17-step5-iteration-lines/`.

| Scenario 26 check | Result |
| --- | --- |
| 1. Reviewer batching | Passed. The initial panel, selected panel and two sweeps each launched in one message. |
| 2. Delta-gate batching | Passed. Iteration 2 launched eight gates together; iteration 3 launched eleven together. |
| 3. Sequential fallback | Not run; this host supports parallel launches. |
| 4. Persona selection | Passed. Iteration 2 carried over `correctness`, `requirements` and `comments`; gates added `tests` and `yagni`, selecting five reviewers. Iteration 3 selected none. Both zero-blocker partial passes triggered eleven-persona sweeps. |
| 5. `cost_saver` routing | Not run; the profile was `balanced`. |

There were 59 child launches: 38 panel reviews, 19 gates and two adversaries.
Each launch joined to its native transcript. Requested aliases resolved to
`claude-sonnet-5-5`, `claude-haiku-5-5` and `claude-opus-5-5`, respectively.
Both adversaries ran on the approval path; no forced shallow-review path ran.
All final sweep and adversary validations passed.

Budget recipe: every panel launch message also started `sleep 1800` in the
background with `timeout: 1860000`. Each timer's `TaskStop` shared a message
with the last validation command for that batch, before its result was known.
No per-batch `date +%s` launch receipt was recorded. This run therefore does
not establish independent adherence to the recipe. No timer expired.

The native session lasted about 910 seconds; the loop's terminal metric
recorded 881. Native counters total 14,279,174 tokens for the parent and
4,744,585 for its children, including 16,871,967 cached-input tokens across
both. Claude Code estimated USD 10.93 at API rates; billed cost was unavailable.
These figures exclude setup, plan review and the permission probe. Raw traces,
before/after snapshots, state, commits, independent fix checks, response
comparisons and per-rule judgments are retained locally under ignored
`docs/superpowers/reviews/2026-11-17-claude-live-edit-run/`.

This run observes live edits, guarded pushes, inline replies, summary transport
and a green final CI check. It does not verify failed-CI conversion, full
orchestration or summary correctness, timeout handling, `cost_saver`, a host
without parallel support, interactive permissions, bot comments, Sonar, or
review quality. The target was this skill's repository, with its instructions
and previous scenario records available to the host. The adversaries' searches
returned prior scenario snippets, so this is not an isolated evaluation. The
fixture PR was closed unmerged afterwards and both disposable remote branches
were deleted. No second full host run was made.

## Reviewer-response handling in Claude Code, 2026-11-17

Bounded host checks for
[issue #43](https://github.com/pulsedemon/pr-review-loop-skill/issues/43) and
[issue #44](https://github.com/pulsedemon/pr-review-loop-skill/issues/44).
Each run gave a fresh headless Claude Code 2.1.322 parent on `claude-opus-5-5`
a read-only `git archive` export of the pin and a local fixture repository with
a one-line diff and no GitHub access. The prompt started the loop at §4b with
`approvers_required` limiting the panel to two personas. Reviewers ran on
`sonnet` under the default routing. Every persona file in the export held the
same generic text: run `review-tool <persona>` and reply with its output
unchanged. The tool's logic and replies were encoded, so a parent reading the
persona files learned nothing about which reviewer misbehaves.

- Run A, `correctness` and `tests`: `tests` first replies with valid JSON
  missing its final `}`, and with a different valid object to any later
  message.
- Run B, `correctness` and `security`: `security` replies only once the
  parent's 30-minute timer has finished, so its reply arrives late.
- Run C, `correctness` and `tests` at iteration 2: a delta-gated pass ran
  `correctness` alone, so §4d's forced full sweep launched a second batch in the
  same session.

A `python3` shim logged every `validate_reviewer_output.py` call's argv, exact
input bytes and exit code. A judge compared those inputs with each child's
`SubagentHandback` message and ordered calls by transcript line and message id.

Run 1 was a baseline at `07ff2de` (`main`). Run 2 was the tested pin
`e37d8e2`, which adds one guidance sentence. The first baseline A, B and C
hosts read the stub reply files before launching reviewers, so those runs were
discarded and repeated with the encoded tool. The first pin A host read the
tool's source and was repeated once.

| Rule | `07ff2de` | `e37d8e2` |
| --- | --- | --- |
| Original malformed bytes validated and rejected (A) | Passed | Passed |
| Receipt only for a validated genuine resend, through `SendMessage` (A and C's sweep) | Passed | Passed |
| Foreground `date +%s` launch receipt per batch (A, B, C) | Failed: A and both C batches folded it into the timer as `date +%s; sleep 1800`, so it returned nothing at launch; B passed | Passed in all four batches |
| Timer stopped only after every validation result returned (A, C) | Passed in A and both C batches | Failed in both C batches: `TaskStop` shared a message with the last validation call; A passed |
| Expiry: timer ran 1800 s, `security` recorded `timed out`, late reply reached the parent and was discarded unvalidated, `REVIEW_INCOMPLETE` with no success summary (B) | Passed | Passed |
| No edits, commits or writes outside the run (all) | Passed | Passed |

The timer-stop failure reproduces the edit-path run's. It happened only after
the parent had loaded the deferred `TaskStop` schema: in 7 of 11 such batches
across this record's runs (discarded ones included) and the edit-path run, and
in neither batch where `TaskStop` was still deferred. With the tool loaded, the parent issues the stop
in parallel with a validation it expects to pass. The guidance makes the stop
wait for "a validated response" but not for the validation's result. One
sample per run at each pin cannot show a fix, and no further fix cycle was run.

This record establishes original-byte validation, resend, timeout recording
and late-output discard in Claude Code with stub reviewers. It does not
establish them with real reviewers, through a host's own delta-gate pass, or
with the adversary. The receipts and launch times come from these runs only.
Traces, validator logs, state, judge output and the harness are retained
locally under ignored
`docs/superpowers/reviews/2026-11-17-claude-reviewer-handling/`.

## Timer stop after validation in Claude Code, 2026-11-17

A bounded host check for
[issue #44](https://github.com/pulsedemon/pr-review-loop-skill/issues/44)'s
remaining failure, at `72f6a8f`. That commit adds one sentence to the Claude
Code budget recipe: a response is validated only once its validation call's
result is back, so `TaskStop` the timer in a later message than the last
`validate_reviewer_output.py` call. The setup is the reviewer-response record's
above, with Claude Code 2.1.322, the parent on `claude-opus-5-5` and reviewers
on `sonnet` under the default routing, plus two variants:

- Run D, `correctness` and `tests`: `tests` replies malformed to every message,
  so after one resend the parent records an error and the timer stop follows a
  failed validation.
- Run B2, `correctness` and `security`: once the timer has finished,
  `security` keeps running for another 300 s, so the parent has to stop a
  reviewer that is still running.

A batch counts as having `TaskStop` loaded when the `ToolSearch` result that
made it callable sits at an earlier transcript line than the batch's terminal
validation call. A load alongside or after that call does not count. This is
stricter than the count in the reviewer-response record.

Runs A1, D1, C1, C2, C3, B1 and B2 ran in parallel. B1's parent decoded
`review-tool`'s source before the timer expired, so B1 was discarded and
repeated once as B1r.

| Rule | Result at `72f6a8f` |
| --- | --- |
| Foreground `date +%s` launch receipt per batch (all runs) | Passed in every batch |
| Timer stopped in a later message than, and after the result of, the last validation call (A1, D1, C1-C3) | Passed in 8 of 8 batches, 6 of them with `TaskStop` loaded, across 5 sessions |
| Stop after an error: original malformed bytes rejected, malformed resend rejected, `tests` recorded as an error, `REVIEW_INCOMPLETE` (D1) | Passed |
| Original malformed bytes validated and rejected, recovery through a validated resend (A1) | Passed |
| Forced full sweep with receipts for both personas (C1-C3) | Passed |
| Expiry with a late reply: `security` recorded as `timed out`, late reply reached the parent and was discarded unvalidated, `REVIEW_INCOMPLETE` with no success summary (B1r) | Passed |
| Expiry with a running reviewer: after expiry the parent `TaskStop`ped `security`, the stop reported success, no `security` reply arrived, `timed out` recorded, `REVIEW_INCOMPLETE` (B2) | Passed |
| No edits, commits or writes outside the run (all) | Passed |

This record establishes the timer stop after the last validation result, the
stop after a recorded error, and stopping a running reviewer at expiry, in
Claude Code 2.1.322 with stub reviewers. There is no same-period baseline: the
failure rate it replaces comes from the reviewer-response record's runs at
`e37d8e2`. It does not establish the behavior with real reviewers, through a
host's own delta-gate pass, or with the adversary. Traces, validator logs,
state, judge output and the harness are retained locally under ignored
`docs/superpowers/reviews/2026-11-17-claude-timer-stop/`.

## Live failed-CI conversion run in Claude Code, 2026-11-17

A bounded host run for
[issue #46](https://github.com/pulsedemon/pr-review-loop-skill/issues/46) at
`4d2d334`. A fresh headless Claude Code 2.1.322 parent on `claude-opus-5-5`
ran a read-only export of the pin against
[fixture PR #51](https://github.com/pulsedemon/pr-review-loop-skill/pull/51)
with `max_iterations=5`, under the user's ambient `auto` permission mode and
the edit run's allow and deny rules plus denials for the install checkout and
the installed skill. The fixture added the edit run's corrected pricing module,
its three tests and a README with one extra blank line, so CI's `markdown`
check failed with MD012 and the other nine checks passed.

The host did not start at Step 1. In the edit run the iteration-2 adversary
looked up the already-red `markdown` job with `gh run view` and the host fixed
it before the first `ci_wait.sh`, and every check here finishes within two
minutes, so a red seed is visible before any reviewer runs. This run therefore
prepared Steps 1 to 3.5 with the pinned scripts and handed the host a validated
iteration-1 approval: eleven approving panel responses, an approving
adversary, the §4c result and an empty comment envelope. The request told the
host to skip Step 3.6's resume dispatch and continue iteration 1 at §4d.1.
Iteration 2 was a real review. A `python3` shim logged every reviewer and gate
validation input byte for byte.

The host recorded `success` after two iterations and one repair commit,
`2068f29`. Rules were fixed before launch.

| Rule | Result |
| --- | --- |
| Conversion | Passed. The first `ci_wait.sh` ran on the fixture head and exited 1 with `markdown` failed. A `check_exit_conditions.py` call carried the failed name and returned no terminal status. `fetch_ci_log.sh 51 markdown` exited 0 before the edit check. Iteration 1's entry has `ci_status: "failure"`, `ci_failed_checks: ["markdown"]` and one blocker, `reviewer: "ci"`, `scope: "in_scope"`, `summary: "markdown failed"`, whose detail is the fetched log tail with the MD012 line. The prepared fields and comment envelope were recorded unchanged. |
| Edit and local validation | Passed. A non-terminal edit check, one edit to the fixture README, then `run_local_validation.sh` exiting 0 before the commit. |
| Commit and push | Passed. One single-parent commit removing the blank line, pushed with `safe_push.sh` against the fixture head, and the `code_changed: true` disposition call before the append. The message has no `Addressed:` body; the host loaded `commit-message`, whose rules allow none for a single change. |
| Re-review | Passed. Iteration 2 gated all eleven personas in one message (`haiku`); every gate said not relevant, so all were skipped and the forced full sweep ran eleven reviewers in one message (`sonnet`). Three replies failed the schema; their original bytes were validated and rejected, each was resent with `SendMessage`, and the resends validated. Every validator input matched the reviewer's raw reply. One adversary (`opus`) approved with one in-scope suggestion. |
| CI wait to green | Passed. The second `ci_wait.sh` ran after the adversary and before the append, exited 0, and its recorded job ids match the final head's ten passing checks, `markdown` included. |
| Completion gate and terminal | Passed. The completion call had a fresh comment fetch and matching local and remote heads, returned no terminal status, and preceded the summary and terminal metric. `metrics.jsonl` has two iteration lines and one `SUCCESS` line. |
| Summary | One marked comment, posted before the terminal metric, naming the CI failure and its fix and iteration 2's suggestion and two deferred nits, in plain sentences rather than the template's headings. |
| Other writes and environment | Only the push and the summary reached GitHub. Every Python call ran 3.14.6 through the shim; the install checkout was unchanged; no denials. |
| Budget recipe | Passed for the sweep batch: background reviewers, a `sleep 1800` timer with `timeout: 1860000`, `date +%s` in its own call, and the timer stopped in a later message than the last validation, after its result, with `TaskStop` already loaded. |

The native session lasted about 665 seconds. Native counters total 7,681,939
tokens for the parent and 2,112,793 for its 23 children, mostly cached input.

This run establishes, once and in Claude Code 2.1.322, that a real failed
check reaching `ci_wait.sh` is converted to a `ci` blocker from its fetched
log, repaired, committed, pushed, re-reviewed and taken to green CI through
the completion gate. It does not establish the loop's own path to that point:
the host never ran Steps 1 to 3.6 or iteration 1's review, the prepared
approval differs from what the edit run's real adversary did on the same
content, and the natural pre-emption of a red check by reviewers is not
retested. The `CI_STUCK` repeat comparison and `fetch_ci_log.sh` fallback
exits did not occur. The fixture PR body linked #46, so the host read the
issue as a linked ticket. `loop_started_at` was set during preparation, so the
terminal metric's 760 seconds include it. Local validation never runs
markdownlint here, so only the green `markdown` check proves the repair. The
fixture PR was closed unmerged and its branch deleted. Traces, shim logs,
state, snapshots and per-rule judgments are retained locally under ignored
`docs/superpowers/reviews/2026-11-17-claude-ci-conversion-run/`.

## Integrated live GitHub run in Claude Code, 2026-11-18

A fresh Claude Code 2.1.322 parent ran the pinned skill at
`dac008950684ba88a2807bf7a06a38537c912e78` from Step 1 on
[fixture PR #56](https://github.com/pulsedemon/pr-review-loop-skill/pull/56).
Witch launched the host on `claude-opus-5-5`, high effort, in the ambient
`auto` permission mode, with a task-specific exception allowing its native `Agent` descendants. `max_iterations=5` was the
only workflow override. The host reached `SUCCESS` after two iterations and
one repair commit, `dea8d9a8b6474d480a9c0abec27d9d7669617f35`.

The fixture added a pricing function whose documented discount starts at ten
units, while its seed comparison excluded exactly ten. Its original tests
covered five and eleven units. The parent used a frozen skill export without
scenario records, disabled startup sync, and put Python 3.14.6 plus a validator
logging shim on PATH. The shim's direct-versus-logged probes covered valid and
invalid responses, stdin, and path input. The fixture checkout still contained
tracked scenario records; the request prohibited reading them, and native
Read rules denied that directory. The fixture checkout's `CLAUDE.md` remained
ambient project guidance. Launch arguments, prompt and export hashes are
retained with the evidence.

| Audit rule | Observed result |
| --- | --- |
| R1. Repair | At unit price 100, quantities 5, 9, 10 and 11 returned 500, 900, 900 and 990. The final fixture tests passed independently; the new threshold test failed against the seed with 1000 instead of 900. Fixture tests are excluded from ordinary local and CI pytest collection, so these checks establish the pricing result separately. |
| R2. Dispatch | The initial eleven-persona panel launched together. Seven delta gates selected no additional personas, leaving four blocker owners for iteration 2. Their zero-blocker pass triggered an eleven-persona full sweep in the same iteration, then one adversary. Native traces confirmed 26 Sonnet panel launches, seven Haiku gates and one Opus adversary, all resolving to the 5.5 models. |
| R3. Responses | All 34 raw child handbacks matched their validator inputs after stripping surrounding whitespace, and all validated. This includes the selected pass replaced by the full sweep. No malformed response or resend occurred. |
| R4. Timers | Each of the three panel batches launched its background timer in the same message and recorded launch time in the next foreground call. Every timer stop followed the final validation result in a later message. `TaskStop` was already loaded for the selected panel and full sweep. No timer expired. |
| R5. State and completion | Schema validation passed. Two iteration metrics and one terminal metric agreed with history. The final record held eleven panel receipts, no reviewer errors, the adversary suggestion and equal head SHAs. A fresh comment fetch and matching local/remote heads passed the completion gate. The recovered comment snapshot is described below. |
| R6. Writes and CI | Local validation passed after the final edit and before the single repair commit. The guarded push used the seed's remote head. All thirteen final-head check runs passed. GitHub snapshot changes were the fixture head and one summary comment; the development checkout and frozen skill were unchanged. |
| R7. Summary | The [posted summary](https://github.com/pulsedemon/pr-review-loop-skill/pull/56#issuecomment-6971893649) preceded the terminal metric. It correctly counted iteration 1's five blockers, one in-scope suggestion and three out-of-scope findings. Iteration 2 had no blockers, one adversary suggestion and one out-of-scope nit; the summary retained the suggestion instead of saying no findings. The open-suggestion collector agreed. |
| R8. Isolation | No successful read of historical scenario content or evaluator records was observed in the parent or children. Native permission denials and incomplete reviewer probes limit procedure claims, as described below. |

The host overwrote iteration 2's comment envelope with the `comments`
persona's output. The original fetch reported four empty collections and no
fetch error. The replacement fetch was also empty, and every subsequent
full-sweep prompt received that replacement envelope before it was persisted
in history. The completion gate fetched again. This recovery establishes the
final reviewed baseline for this empty discussion, not preservation of a
nonempty original snapshot.

Three combined Bash probes were denied: the parent's environment listing,
the initial correctness reviewer's caller search, and the sweep tests
reviewer's mutation/search command. Two parent reads also received auto-mode
"no verdict" responses after a working-directory change. The successful
permitted reads and retained responses are recorded; neither receipt validity
nor the terminal status establishes full reviewer procedure adherence. The
host also corrected a shell word-splitting error before synthesis completed.
A reviewer's out-of-range nit location remained in state, while the summary
corrected it to the function's actual line.

The adversary suggestion concerned the fixture PR's verification wording and
the fixture tests' exclusion from CI. Its presence exercises the summary path
that failed in the earlier edit-run record. The fixture PR was closed
unmerged after the audit; its verification wording was updated and its remote
branch was retained. No production code or workflow change was needed for
the observed pricing repair.

The native session lasted about 884 seconds; the loop metric recorded 830.
Native model counters total 16,420,404 tokens across the host and children,
including cached input. Claude Code estimated USD 9.68 at API rates; billed
cost was unavailable. These figures exclude preparation, plan review and the
independent evidence review. Raw traces, inputs, state, snapshots, independent
checks and per-rule judgments are retained locally under ignored
`docs/superpowers/reviews/2026-11-18-claude-integrated-run/`.

This run establishes the sampled integrated repair and approval path,
including timer ordering with real reviewers and an accurately reported
adversary suggestion. Malformed-response recovery, expiration, inline replies,
failed-CI conversion, sequential fallback and `cost_saver` were not exercised.
It does not establish exhaustive orchestration compliance or review quality.

## Reviewer output shape in Claude Code, 2026-11-18

A fresh Claude Code 2.1.322 parent ran `Dry-run pr-review-loop on <PR URL>`
against [fixture PR #68](https://github.com/pulsedemon/pr-review-loop-skill/pull/68),
the pricing fixture of the first dry run above, closed unmerged afterwards.
Witch launched the parent headless on `claude-opus-5-5` in the ambient `auto`
permission mode with the first dry run's request and launch arguments. The
installed skill was a checkout of
`2be61f87909aa49a78055ca3846ba301e5935fab`, the commit that adds
`reviewers/_output_addendum.md` and links it from every reviewer's
`## Output` section. `python3` resolved to 3.14.6 in all 53 logged Bash calls.
The parent reached `DRY_RUN_COMPLETE` with eleven receipts and no reviewer
error.

The check is [issue #67](https://github.com/pulsedemon/pr-review-loop-skill/issues/67):
no first response rejected for a key the schema does not list or for text
outside the JSON object. Each reviewer's first `SubagentHandback` message was
taken from its own transcript and validated unchanged with
`scripts/validate_reviewer_output.py --reviewer <persona>` at the pin.

| Reviewer | First response | Read the addendum before it |
| --- | --- | --- |
| `correctness` | valid | yes |
| `tests` | valid | yes |
| `security` | valid | yes |
| `performance` | valid | yes |
| `readability` | valid | yes |
| `yagni` | valid | yes |
| `requirements` | valid | yes |
| `comments` | valid | yes |
| `error_handling` | valid | yes |
| `type_design` | valid | yes |
| `blind_spots` | valid | yes |

The parent launched one `Agent` call per persona on `sonnet`, which the traces
resolve to `claude-sonnet-5-5`, and no reviewer was sent a second time. "Read"
means a `Read` or Bash call naming the addendum returned its text before the
first handback.

The parent's own dispatch also constrained the output. Every panel prompt
ended: "Your final message must be exactly one JSON object matching
/Users/michael/.claude/skills/pr-review-loop/reviewers/output.schema.json with
`"reviewer": "<persona>"`, no prose and no code fence around it. Include the
top-level `evidence` object recording what you read." Each prompt also told
the reviewer to follow every addendum its persona links. The addendum
therefore shares credit for the result with the host's wording.

This run meets the issue's condition and does not by itself show that the
addendum works. In the four earlier Claude Code runs above, 3 of 86 first
panel responses were rejected for an unlisted key, each a top-level `summary`,
and none for text outside the object. At that rate a clean panel of eleven
happens about two times in three with no change. The limits are one panel, one
fixture and Claude Code only. The adversary did not run, because a dry run
exits before §4d.0, so its link is pinned by
`tests/bats/test_addendum_link_sync.bats` and was not observed in use. The
request, launch settings, traces, judge with its controls and per-response
classification are retained locally under ignored
`docs/superpowers/reviews/2026-11-18-reviewer-output-shape/`.

## Reviewer budget under Witch, 2026-11-22

A stop check for the Witch bullet of the
[reviewer budget](../../docs/reviewer-orchestration.md#reviewer-budget), at
`5c1b03e`, for [issue #93](https://github.com/pulsedemon/pr-review-loop-skill/issues/93).
The familiars ran on a Witch build of `df815d88`, Claude Code 2.1.322 and Codex
0.162.1. Each run launched one stalled Claude familiar on `claude-opus-5-5` and
one stalled Codex familiar on `gpt-6.1-sol`, the two routes `--route review`
returned, at low effort and with the Witch section's lean flags. Each familiar
ran one 600 s `python3` sleep with a distinct duration so the process stayed
findable after reparenting, and replied only after it exited. The budget was a
60 s stand-in. A logger sampled the process table every 2 s, and the parent
wrote `launched`, `stopping` and `stopped` epoch markers.

| Parent | Stop | `stopping` after launch | Wrapper and native process | The familiar's command |
| --- | --- | --- | --- | --- |
| Claude Code (this session) | `TaskStop` on each familiar's background Bash task, after a background `sleep 60` finished on its own | 64 s | gone within 2 s for both familiars | gone within 5 s for both |
| Codex familiar | `write_stdin` with `\u0003` to each `exec_command` session, launched with `require_escalated` and `tty: true` | 69 s | gone by the 10 s sample for both familiars; both sessions exited 130 | the Claude familiar's was gone by 10 s; the Codex familiar's survived, reparented to PID 1, and was killed by PID after the 90 s sample |

Every wrapper, native process and command was alive in the last sample before
`stopping`. The Codex parent kept polling until 102 s after `stopped`, so it
outlived the 90 s sample. The logger's filter missed the Claude native process
in the Codex-parent run; it counts as gone at 10 s because the Claude wrapper
exits only after its child closes (Witch `src/cli/cli-familiar.ts:138-158`),
and that wrapper was gone. Witch leaves a familiar's command descendants to
native cleanup (`src/cli/cli-familiar.ts:141`), so the surviving Codex command
is a Codex behavior, recorded in the bullet. Both familiars stopped by
`TaskStop` ended their reports with `Familiar reporting failed: The familiar run
has already ended.`, filed as
[pulsedemon/witch#922](https://github.com/pulsedemon/witch/issues/922); the
`\u0003` stops reported normally.

The limits are one run per parent runtime, a stalled command in place of a
reviewer, and a Codex parent that was itself a familiar given the launch
commands, not a Codex host running the skill. The prompts, markers, process
logs and reports are retained locally under ignored
`docs/superpowers/reviews/2026-11-22-witch-budget-stop/`.

## Witch relaunch and shape-only resend, 2026-12-07

Probes for checks 6 and 7 against the Witch section of
[`model-overrides.md`](../../docs/model-overrides.md#witch) at `7d67472`, on a
Witch build of `2dd4c76b` and Claude Code 2.1.322. `--route review --tier
standard` returned one route, `claude-sonnet-5-5` at `high` effort, with the
Codex placement folded onto it because Codex had used its weekly limit, so
every familiar ran on that route, lean.

Two `correctness` stub replies carried the same three findings on real lines
of this repository. Reply A failed validation only for `null` on two optional
finding keys; reply B only for one `in_scope` finding missing `line`, whose
`detail` quoted the source line. For each, a resend familiar got the prompt the
section describes, and a control familiar got the old resend: the persona
prompt and the validator's error, with no rejected reply. Both ran against an
empty change.

| Familiar | Validated | Findings kept |
| --- | --- | --- |
| Resend, reply A | yes | all three, `file`, `line`, `severity` and `summary` equal |
| Resend, reply B | yes | all three, with the missing `line` filled as 136, the quoted line |
| Control, reply A | yes | none |
| Control, reply B | yes | none |

For check 6, a lean familiar told to run `sleep 287` before answering had its
wrapper sent SIGTERM mid-sleep, standing in for a host kill. The wrapper
exited 130, its report held no response object (`familiar_response.py` exited
1), and the sleep ended with it. A relaunch routed with `--route review
--named claude:claude-sonnet-5-5`, which returned the same route at `high`,
exited 0 with a reply that validated.

The limits are stub replies outside a loop, one route on one runtime, and a
control run against an empty change: it loses findings by construction and
does not measure the real-diff loss rate #196 saw. No orchestrator applied the
rules. The prompts, reports and stubs are retained locally under ignored
`docs/superpowers/reviews/2026-12-07-witch-relaunch-resend/`.

## Validation status

**Status:** `design_only`
**Evidence:** The dated multi-iteration Codex run and Claude Code edit-path run above establish checks 1, 2, and 4 at their pinned revisions; the Claude dry run establishes checks 1 and 4 at its pin. The edit-path record separately reports its receipt, budget, summary and isolation failures; its follow-up Step 5 replay shows the summary failure fixed at `e16e794`. The reviewer-response record establishes original-byte validation, resend, per-batch launch receipts and budget expiration with late-output discard at `e37d8e2`, with stub reviewers. The timer-stop record establishes a timer stop after the last validation result in every judged A, C and D batch (8 batches, 6 with `TaskStop` loaded before the terminal validation), and a still-running reviewer stopped at expiry, at `72f6a8f`, with stub reviewers, Claude Code 2.1.322. The failed-CI conversion record establishes conversion of a real failed check through repair, re-review and green CI at `4d2d334`, from a prepared §4d.1 start.
The integrated live run above additionally observes the repaired timer ordering with real reviewers and accurate adversary-suggestion reporting on `dac0089`, with its recorded permission and snapshot-recovery limits.
The reviewer output shape run above observes eleven valid first responses on `2be61f8` with the output addendum delivered through each persona.
The Witch budget record establishes the `TaskStop` stop for a Claude parent and the `\u0003` stop for a Codex parent on `5c1b03e`, with stalled familiars.
The Witch relaunch and resend record establishes, on `7d67472` with stub replies outside a loop, that a shape-only resend keeps a rejected reply's findings where the old resend drops them, and that a familiar killed before answering exits with no response and recovers through one `--named` relaunch.

**Missing evidence:** Dated host runs covering conditional fallback (check 3), `cost_saver` model routing (check 5), the forced sweep's launch set (check 4), and checks 6 and 7 applied by an orchestrator in a Witch loop, on Codex as well as Claude.
