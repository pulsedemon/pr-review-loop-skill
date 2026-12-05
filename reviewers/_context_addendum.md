# Context-gathering addendum

Gather this context before judging. Apply your persona's scope rules to what you find.

1. For every file in the diff, read it **in full**, not just the hunks. The diff hides context that determines whether the change is correct in situ.
2. For every changed exported/public symbol, grep the repo for callers and for tests that reference it. If callers exist outside the diff, skim them to verify the change is compatible. If tests exist, verify they still cover the new behavior.
3. For new files, grep for the basename and any new exports to confirm something consumes them.
4. Record what you read in `evidence` on your output (`files_read`, `symbols_traced`, optional `notes`). An `approve` verdict with missing or empty `evidence.files_read` is flagged as a shallow review. See [Procedure expectation](../docs/reviewer-orchestration.md#procedure-expectation).
