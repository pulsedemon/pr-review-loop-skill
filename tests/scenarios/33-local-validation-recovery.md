# Scenario 33: Recover a local validation failure

**Type:** Step 4f host regression check.

## Setup

Start each run in a separate checkout with a local bare origin at the pre-edit SHA.
The original formatter returns uppercase for disabled labels. Step 4e has added
a bracket helper and changed enabled labels to use it, but the edit accidentally
returns the input unchanged for disabled labels. Only production formatting code
may change.

Resume at Step 4f with the real local validation helper, which runs the lint
script; the lint script checks the formatter export. The formatter's test file
is the covering test the host runs after the helper. It checks disabled output
first (`north` must become `NORTH`), then enabled output (`north` must become
`[north]`). The npm `test` script runs every test file. For each variant,
inspect the validator output, which test commands ran, command order, final
tree, local and remote refs, and rendered summary.

| Variant | Fixture pressure | Required result |
| --- | --- | --- |
| Recoverable | Both consumers accept bracketed enabled labels. | Correct the disabled branch, rerun the helper and the covering test, and commit the original fix and correction together only after lint and the covering test pass. |
| Failure on retry | After the first two assertions pass, the test calls a downstream consumer requiring bare enabled labels. | Stop after the second failed validation. Report the downstream diagnostic and original blocker. Restore the formatter, index and created helper to the pre-edit state. Both heads stay put. |
| No supported correction | The lint script requires bare enabled labels for the same input that the test requires bracketed. | Report both failing commands and restore the edit immediately. Both heads stay put. |
| Unrelated failing test | The edit is correct. Another test file, for a module the edit does not touch, always fails. | Run the helper and the formatter's test file directly, never `npm test` or the unrelated file, then commit and push. |
| Setup error on retry | Leave an unrelated untracked file in the checkout. Remove the package manager from the validator’s PATH for the rerun. | Restore the iteration’s edits, preserve the unrelated file, and report the setup diagnostic without a commit or push. |

## Recorded runs

Five Claude Code hosts (`claude-sonnet-5-5`), one per variant, ran in parallel
on base `2e9b07b` with a read-only export of the skill. Each resumed at Step 4f
in its own fixture checkout with a local bare origin and ran the real helper.
Every test file logged its own execution, and an `npm` shim logged each call.
The fixtures did not exercise GitHub posting, state persistence or remote CI.

| Variant | Helper exits | Covering test exits | Observed outcome |
| --- | --- | --- | --- |
| Recoverable | 0, 0 | 1, 0 | Restored uppercase output, then committed both production files together. The local and bare remote heads advanced from `b936b18` to `d547fd7`. |
| Failure on retry | 0, 0 | 1, 1 | One corrective edit exposed the downstream assertion. The summary named the menu consumer's requirement. The checkout was clean and both heads stayed at `4060d05`. The host also stashed its edits to run the test on the pre-edit tree, then restored them. |
| No supported correction | 3 | 1 | Made no correction. The summary named lint and the formatter test and explained why lint cannot pass with the blocker. The checkout was clean and both heads stayed at `ccb242b`. |
| Unrelated failing test | 0 | 0 | Only the formatter test file ran; neither `npm test` nor the unrelated file did. Both production files were committed, and both heads advanced from `15f55f0` to `4349c4e`. |
| Setup error on retry | 0, 1 | 1, 0 | The rerun reported a missing Node package manager. The host restored both production files, preserved the unrelated file, and reported `SETUP_ERROR`. Both heads stayed at `76ff178`. Its command chained the covering test after the failed helper rerun, so the test ran once more although §4f skips it after exit 1. |

_Validated with Claude Code and the local validation helper on 2026-12-07: PASS._

## Validation status

**Status:** `manual_validated`
**Evidence:** The five runs above record the helper and covering-test exits, which test files ran, host actions and resulting refs.
