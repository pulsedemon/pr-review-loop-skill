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

## Validation status

**Status:** `manual_validated`
**Evidence:** The dated comparison above records the RED response and all three GREEN responses on frozen inputs.
