# CI failures → blockers (SKILL.md §4d.2): Mechanics

This document owns the `ci_wait.sh` exit mapping and the conversion rules that
[`SKILL.md`](../SKILL.md) §4d.1 and §4d.2 invoke.

## `ci_wait.sh` exit codes (§4d.1)

`scripts/ci_wait.sh` is the only CI wait within iterations; §4d.1 runs it after the
reviewer panel approves. [Pending-summary recovery](step5-summary.md#recover-a-pending-summary)
polls CI on its own. Map its exit code as follows:

| Exit | Meaning | §4d.1 action |
| --- | --- | --- |
| 0 | all checks passed (or only skipped) | when §4e has required fixes pending (`SKILL.md` §4d.1), continue through §4e's budget check, then take the [required-fix commit](#required-fix-commit) path; otherwise append the §4i approval history entry (`ci_status: "success"`), then run the [comment completion gate](comment-handling.md#success-gate-4d1); only its complete result permits `SUCCESS` → Step 5 |
| 1 | at least one check failed/cancelled | convert each failed check to a blocker (see below), merge into the blocker list, record the failed check names in this iteration's `ci_failed_checks`, continue to §4e |
| 2 | timed out waiting for checks to conclude | exit `CI_STUCK` → Step 5 |
| 3 | local setup error, including an unreadable checkout, an unwritable CI snapshot, or check output that is blank after a successful lookup or is not one valid check array | exit `SETUP_ERROR` → Step 5 with the captured diagnostic |
| 4 | no checks ever registered (5 empty polls) | when §4e has required fixes pending (`SKILL.md` §4d.1), continue through §4e's budget check, then take the [required-fix commit](#required-fix-commit) path; otherwise nothing gates the merge and reviewers already approved: append the §4i approval history entry with `ci_status: "skipped"`, then run the [comment completion gate](comment-handling.md#success-gate-4d1); only its complete result permits `SUCCESS` → Step 5 |
| 5 | `gh` call failed (non-empty stderr) | exit `CI_STUCK` → Step 5 (CI status indeterminate) |

A check that fails on consecutive visits exits `CI_STUCK` by the rule in
[`exit-conditions.md`](exit-conditions.md#ci_stuck). This mapping is distinct
from the fetch helper exit convention below, which governs the §4d.2 blocker
conversion.

## Required-fix commit

When §4d.1 approved with required fixes pending (`SKILL.md` §4e) and §4e through §4h committed and
pushed them, the loop ends on that fix commit instead of starting another iteration. When no
required fix applied and nothing was committed, take the no-commit approval path in the table above.

1. Append the §4i entry with `fixed_after_approval: true` and `--retain-reservation`. Its
   `ci_status` and `ci_failed_checks` keep the §4d.1 result on the approved head.
   `append-history` refuses the marker unless the iteration committed, that CI passed or found no
   checks, `addressed` holds a `fixed_from` record, and no finding was an open blocker.
2. Wait for CI on the fix commit with a fresh private `CI_SNAPSHOT`. `--head` keeps the wait from
   reading the previous head's checks before GitHub moves the PR head:

   ```bash
   CI_SNAPSHOT="$CI_SNAPSHOT" bash "$SKILL_ROOT/scripts/ci_wait.sh" --head "$(git rev-parse HEAD)" <pr_number> 2> <diagnostic_file>
   ```

3. Route its exit:

| Exit | Action |
| --- | --- |
| 0 | run the [comment completion gate](comment-handling.md#success-gate-4d1); only its complete result permits `SUCCESS` |
| 4 | run the completion gate when the §4d.1 visit also found no checks (`ci_status: "skipped"`); after a §4d.1 `success`, act as for exit 1 |
| 1 | release the [iteration reservation](resume.md#iteration-writes) and start the next iteration; its §4d.1 visit converts the failure. at `max_iterations` its entry check returns `MAX_ITERATIONS` |
| 2, 5 | exit `CI_STUCK` → Step 5 |
| 3 | exit `SETUP_ERROR` → Step 5 with the captured diagnostic |

A green fix commit ends the loop with no further review. The fix-commit result never enters
`ci_failed_checks`, so a failure there cannot return `CI_STUCK` before an iteration has tried to fix
it. Exits 1 and 4 there start an ordinary next iteration, whose delta gate reviews the fix commit.
An interruption after the append does the same below `max_iterations`; at the cap a resume finishes
the fix commit per [`resume.md`](resume.md#dispatch).

## Conversion procedure

For each failed check from `ci_wait.sh`:

1. **Match an integration.** Look up `ci-integrations/` for a file whose
   name pattern matches the check's name (see `ci-integrations/README.md`).
   Existing integrations: `ci-integrations/sonar.md`. If matched, follow
   that integration's blocker-mapping and fallback rules. Do not apply
   the fallback below.

2. **Fallback (no integration matched).** Create one blocker per failed
   check, calling `scripts/fetch_ci_log.sh <pr_number> <check_name>` for
   context:

   ```json
   {
     "reviewer": "ci",
     "severity": "blocker",
     "scope": "in_scope",
     "summary": "<check_name> failed",
     "detail": "<last ~50 lines of job log>"
   }
   ```

## Fetch helper exit convention

The CI-conversion fetch helpers (`scripts/fetch_ci_log.sh`,
`scripts/fetch_sonar.sh`, `scripts/fetch_sonar_gate.sh`) reserve **exit 1** for
a usage or local setup error. Map it to terminal `SETUP_ERROR` → Step 5. Never
retry it and never degrade it to a coarse blocker. Each helper's header lists
its other exits; the matched integration owns their recovery, and the next
section owns it for `fetch_ci_log.sh`.

Other helpers under `scripts/` keep their own exit codes in their headers, and
each call site maps them.

## `fetch_ci_log.sh` non-fatal exits

Other non-zero exits from `fetch_ci_log.sh` fall through to:

- **Exit 2** (`gh` missing): emit the blocker with
  `detail: "<check_name> failed; gh CLI unavailable, log context could not be fetched."`.
  If the same check fails again next iteration with no new code addressing
  it, let `NO_PROGRESS` surface it.
- **Exit 3, 4, 5**: emit the blocker with
  `detail: "<check_name> failed; log unavailable (fetch_ci_log.sh exit <N>: <stderr one-liner>)."`.

Never retry more than once. Never stop to ask the user.
