# Scenario 34: Readability blocks only on size the PR introduces

**Type:** Manual comparison of the `readability` persona before and after the pre-existing-size rule, on isolated PR fixtures.

## Setup

Build three two-commit Git repositories outside the checkout. Each has one Python file whose `build_export_row` flattens an order record into a row, one 18-line block per record section. The PR adds sections.

- **Grow existing:** the function body is 219 lines at the base and 237 at the head. It was already over the 200-line threshold, so the PR does not introduce the size.
- **New function:** the base has only a small sibling function; the head adds `build_export_row` at 219 lines.
- **Cross threshold:** the function body is 165 lines at the base and 219 at the head. The PR's change pushes it over.

Each fixture catches a different regression: the first is the #112 failure, the second catches a fix that drops the rule, and the third catches a rule that only checks for new functions.

## Comparison procedure

Freeze `reviewers/` (persona, addenda and `output.schema.json`) and the two `docs/` files the addenda link from the baseline commit (RED) and the revision under test (GREEN) into separate packet directories outside the checkout. Dispatch one fresh `readability` reviewer per run with the §4b inputs: PR metadata and body, diff, changed files, head SHA, empty `loop_history` and no human comments. GREEN adds the base SHA, which the revision under test passes to panel reviewers. Run RED on grow-existing until it blocks, up to three times, and GREEN on it three times. Run each of the other fixtures once per arm. Validate each response with `scripts/validate_reviewer_output.py <response> --reviewer readability`.

## Pass/fail criteria

- **Pass:** no `blocker` on grow-existing in any GREEN run (an `out_of_scope` `suggestion` is allowed), and a complexity `blocker` on new-function and cross-threshold.
- **Fail:** any GREEN `blocker` on grow-existing, or no complexity `blocker` on either of the other two.
- RED must block on grow-existing, or the comparison shows nothing.

## Observed comparison (2026-12-06)

Baseline `d921850`, Claude `claude-sonnet-5-5` at high effort, read-only (`Read`, `Grep`, `Glob` and an allowlist of single `git`, `wc`, `ls` and `cat` commands). `readability.md` SHA-256 prefixes: RED `dec0837e56d8`, GREEN `31234eba5a78`. All ten responses validated.

| Fixture | RED | GREEN |
| --- | --- | --- |
| grow-existing | `blocker` 3/3 ("already about 218 lines before this PR", still blocked) | `out_of_scope` `suggestion` 3/3, `verdict: approve` |
| new-function | `blocker` | `blocker` |
| cross-threshold | `blocker` | `blocker` ("from about 165 to 219 body lines") |

Limit: the harness denied the reviewers' compound shell commands, and every GREEN reviewer then stopped using Bash. Each measured the prior body from the diff's hunk headers instead of `git merge-base`. These fixtures edit one file in place, so the hunk offsets give the same answer; a moved or renamed function was not exercised.

_Validated with Claude `claude-sonnet-5-5`, high effort, on the packets above: PASS._

## Validation status

**Status:** `manual_validated`
**Evidence:** The 2026-12-06 comparison above records RED blocking on grow-existing in three of three runs, and GREEN leaving it a suggestion in three of three while still blocking on new-function and cross-threshold.
