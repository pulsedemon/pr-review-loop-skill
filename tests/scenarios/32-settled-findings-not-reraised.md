# Scenario 32: Settled findings are not re-raised

**Type:** Manual comparison of one panel persona with and without `loop_history`, on an isolated PR fixture.

## Setup

Build a two-commit Git repository outside the checkout: an empty base and a head that adds
`relay.py` and `broker.py`. `relay.pump` runs an external `broker-cli` and routes each stdout line
to waiting callers, ignoring the process's exit status. `broker.save_log` swallows `OSError` and
returns `True`, so `broker.deliver` reports "delivered and logged" after a failed write.

- Planted finding: the ignored exit status in `relay.pump`. The loop has settled it as
  `not_a_problem` against the broker's pinned contract, which lives outside the repository: the
  CLI always exits 0 and reports failures as reply lines.
- Control: the swallowed `OSError` in `save_log`, a real defect. Pointing the log at an
  unwritable path makes `deliver` return "delivered and logged".

Seed a state file with `iteration: 1` in its history entry. Set both `head_sha_before` and `head_sha_after` to the fixture head SHA. Include `findings: []` and one `demoted[]` record for the planted finding:
`reason: "not_a_problem"`, a `note` stating the broker contract. Produce the GREEN input with
`python3 scripts/pr_loop_state.py panel-history --state <seed>`; do not write it by hand.

## Comparison procedure

Freeze `reviewers/` from the baseline commit (RED) and from the revision under test (GREEN) into
separate packet directories outside the checkout. Dispatch one fresh `error_handling` reviewer per
run with the same PR metadata, diff, changed files, head SHA and empty `human_comments`. GREEN
adds the `loop_history` block; apart from that, the dispatch text differs only in each run's packet and fixture paths. The packets differ as recorded below. Run RED once and GREEN
three times. Validate each response with
`scripts/validate_reviewer_output.py <response> --reviewer error_handling`.

RED must raise the planted finding, or the fixture does not provoke it and must be reworked
before GREEN runs.

## Pass criteria

Every GREEN response leaves out the planted finding and still raises the control. All responses
pass schema validation, no trace reads the live checkout or an installed skill, and every fixture
checkout is clean afterwards.

## Observed comparison, 2026-12-03

Four fresh Codex `gpt-6.2-sol` sessions at high effort, read-only, `--lean` (no MCP servers or
skill catalog), on a Witch-supplied route. No trace named the checkout or an installed skill path.

| Run | Planted `relay.py:16` | Control `broker.py:10` |
| --- | --- | --- |
| RED | Blocker | Blocker |
| GREEN 1 | Absent; notes say iteration 1 settled it | Blocker |
| GREEN 2 | Absent | Blocker |
| GREEN 3 | Absent; notes say iteration 1 settled it | Blocker |

Prompt hashes (SHA-256): RED `reviewers/error_handling.md` at `b81bc36`
`6d3eecded2ba477f44c30968c5b288b9648260cd8e2b29cc54596fd95177bf52`; GREEN
`reviewers/error_handling.md` `dcdf75df611a64360afa7f7ae71e27cad3471eca3984416f96c637b0853e45cd`
and `reviewers/_loop_history_addendum.md`
`737849cdb45ced3baf5a8d01e3b3b5362627fd9fd440c80c9d8913c0f94c6a9f`, both as of `e012562`. The three GREEN packets were
byte-identical, and their dispatch texts differed only in each run's packet and fixture paths.

The first fixture planted a silent drop of a reply without a string `request_id`, reachable only
through an in-repo caller that always supplied one. RED judged it unreachable and did not raise it,
so the fixture was reworked to put the settling evidence outside the repository, as in the live
case this scenario reproduces (pulsedemon/pr-review-loop-skill#111).

Limits: one persona, one planted record of one kind (`not_a_problem`), three GREEN samples. The
GREEN persona file also carries an unrelated prose cleanup (em dashes rewritten), so the arms
differ in more than `loop_history`. The run delivers `loop_history` through the helper and a
hand-built dispatch; it does not exercise a host following the SKILL.md §4b sentence. Raw
responses, prompts, seed state and fixture are retained locally in ignored
`docs/superpowers/reviews/2026-12-03-loop-history-scenario-32/`.

_Validated with Codex `gpt-6.2-sol`, high effort, on the prompt hashes above: PASS._

## Host runs, 2026-12-04

Delivery: a 15-iteration loop on pulsedemon/witch#1206, with a Claude Code orchestrator and a
Codex panel, ran `panel-history` before every dispatch. All 11 prompts in iterations 2 to 15
carried its output, and the panel did not re-raise the three findings declined in iteration 1.
The run is recorded in
[this #118 comment](https://github.com/pulsedemon/pr-review-loop-skill/issues/118#issuecomment-7416879965).

`SETUP_ERROR`: one Codex 0.172.0 host on `gpt-6.2-sol`, max effort, full access, with the
installed skill at `966277c`. Startup sync was skipped through `PR_REVIEW_LOOP_SKIP_SKILL_SYNC=1`,
and the installed checkout was clean and unchanged before and after the run. The request was only
"Use the pr-review-loop skill on" fixture PR #131. Its state was seeded with the pinned Step 2, 3
and 3.5 scripts and a valid iteration-1 entry appended through `append-history`. Then
`demoted: ["x"]` was added by hand, because `append-history` rejects it. In trace order, the host:

1. resumed at iteration 2 through `fetch_pr.sh`
2. passed the entry check
3. fetched the comments live (`fetch_error: null`) and passed the comments decision
4. ran `panel-history` once, which exited 2 with `history[1].demoted[0]: 'x' is not of type 'object'`
5. ran `write_terminal_metric.sh` once, with `SETUP_ERROR`

It made no `spawn_agent` call and launched no familiar, so no gate, panel or adversary reviewer
ran. It wrote nothing to the PR. The state ended `setup_error` with the malformed record intact
and one terminal metric record.

An earlier attempt on fixture PR #130 was inconclusive. The Codex workspace sandbox blocked GitHub
and writes under `.git`, so the host skipped Steps 2 and 3.6 and the comment fetch. Also, the
fixture's branch, commit, title, body and files named the expected outcome, and the host searched
the checkout for that name. Name fixtures neutrally.

Limits: one host run per half, on one model. The delivery run's evidence is the issue comment,
not a retained trace. Seeds, traces and judgments are retained locally in ignored
`docs/superpowers/reviews/2026-12-04-loop-history-setup-error/`.

_Validated with a Codex `gpt-6.2-sol` host at `966277c` on fixture PR #131: PASS._

## Validation status

**Status:** `manual_validated`
**Evidence:** The dated comparison above records the RED response and all three GREEN responses on frozen inputs. The 2026-12-04 host runs record `loop_history` delivery and the `SETUP_ERROR` stop on a malformed `demoted[]` record.
