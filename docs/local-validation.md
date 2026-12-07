# Local validation (§4f)

§4f validates an iteration's edits in two parts. `scripts/run_local_validation.sh` runs the
stack's static checks in full; its header lists the checks and exit codes. The host then runs the
tests that cover the edits. The whole test suite is left to CI.

## Covering tests

Run the covering tests after the helper exits 0, 2 or 3, so one correction sees every failing
check. Skip them after exit 1, which is `SETUP_ERROR`.

The covering tests are:

- every test file this iteration created or edited
- the tests that exercise the edited source, found through the runner's related-tests mode when
  it has one (for example `vitest related --run <files>` or `jest --findRelatedTests <files>`),
  otherwise the test files that import or are named after the edited modules

The repository's own instructions on scoped test runs win over these defaults. Run the tests in
as few commands as the runner allows, through the repository's package manager or toolchain.
Never run the whole suite locally, including the repository's `test` script that runs it, not even
to look for covering tests: find them from the diff and the test files.

When nothing covers the edits, run no tests and add `"local tests skipped: no covering tests"` to
the history entry's `addressed`. A runner that reports no matching tests is this case, not a
failing check.

CI runs the full suite: a failed check becomes a blocker through
[`ci-conversion.md`](ci-conversion.md). A repository without CI checks gets no full-suite run.

## Failures

A failing covering-test command is a failing local check under §4f exit 3, with the same single
correction, rerun and rollback rules. Decide on the correction only after reading every failing
check from both parts; when any of them has no supported in-scope correction, make none and roll
back. Keep each failing command's complete output in its own file
under `<git-dir>/pr-loop/`, not in the helper's output file, which each helper run deletes. Read
it in full, as for the helper's failures. It stays local.

A rerun repeats the helper and the covering tests for the corrected edits, always including every
covering test that failed before. Continuing still requires confirming that each previously failing
check ran and passed.

Any failing test in the covering set counts, whatever its cause. Do not reclassify it as
pre-existing or flaky.

A runner that cannot start is a setup error (`SETUP_ERROR`): its binary is missing, or it exits
before collecting any test for a reason unrelated to the edited files. A collection, import or
compile error in the covering set is a failing check.
