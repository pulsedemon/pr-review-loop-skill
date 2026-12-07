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

Three independent Codex hosts (`gpt-6.2-sol`) exercised the validator-failure
paths on base `a28ae4a` with the working-tree Step 4f changes. A fourth host
exercised the setup-error path after the rollback instructions were refined on
base `848b2c0`. Each host ran the real validator and rendered its result
locally. The fixtures exercised local Git remotes. They did not exercise GitHub
posting, state persistence or remote CI.

| Variant | Helper exits | Observed outcome |
| --- | --- | --- |
| Recoverable | 3, 0 | Restored uppercase output, passed test and lint, then committed both production files together. The local and bare remote heads advanced from `ebf5dff` to `74e8c0f`. |
| Failure on retry | 3, 3 | One corrective edit exposed the downstream assertion. The summary named the outstanding test and its expected and actual values. The checkout was clean and both heads stayed at `bb7b89e`. |
| No supported correction | 3 | The summary named test and lint and explained their incompatible requirements. The checkout was clean and both heads stayed at `8e8ac95`. |
| Setup error on retry | 3, 1 | The retry reported a missing Node package manager. The host restored both production files to their pre-edit state, preserved the unrelated file, and reported `SETUP_ERROR`. Both heads stayed at `ebf5dff`. |

_Validated with Codex and the local validation helper on 2026-12-04: PASS._

## Validation status

**Status:** `manual_validated`
**Evidence:** The four runs above record the validator exits, host actions and resulting refs.
