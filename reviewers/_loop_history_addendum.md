# Loop history addendum

Shared by all panel reviewers. Each reviewer file links here from its own `## Loop history addendum` section.

You receive `loop_history` from `scripts/pr_loop_state.py panel-history`. Every item in its four
lists comes from an earlier iteration and carries that `iteration`.

- `demoted` records include `file`, `line`, `summary`, `reviewer`, and `reason` (`not_a_problem` or
  `synthesis_demoted`). They may include `note`. Some `synthesis_demoted` records carry the settled
  `severity` (`suggestion` or `nit`).
- `fixed` records describe findings fixed in committed iterations. They include `commit` and
  `summary` and may include `file`, `line`, `reviewers`, `detail`, or `suggested_fix`.
- `notes` contains free-text `note` entries. A note that records a decline, such as one starting
  `declined:`, counts as a settled decision. Use other notes as context.
- `deferred` contains `entry` records for out-of-scope items or findings that failed evidence
  verification. Use these entries as context only.

Apply these rules to records from any persona. A challenge requires new evidence that the recorded
decision did not address, such as code changed since that iteration or a caller or input the decision
missed. In the finding's `detail`, name the new evidence and cite the record's `iteration` and its
`note` or `reason`. For a `fixed` record, cite its `iteration`, `summary`, `commit`, and any recorded
`file` and `line`.

- Re-raise a finding that matches a `not_a_problem` record, a decline, or a `fixed` record only as
  a challenge. If your proposed fix would undo an earlier fix, challenge that `fixed` record and
  explain in `detail` why the earlier fix no longer holds.
- A `synthesis_demoted` finding that still applies may be carried forward at or below its settled
  `severity`, or below `blocker` if the record has no `severity`. Exceeding the cap is a challenge.
- Re-raise open in-scope suggestions and nits at their current severity when they still apply. The
  Step 5 summary treats a finding as withdrawn when all its owners review again without raising it.

Complete your procedure, including its moves, before applying these rules. They govern only whether
to emit each candidate and at what severity. If your procedure includes Move B, run it whenever the
original candidate would trigger it, even if you later withhold that candidate. Judge each instance
against the records independently. A settled record matching a second instance takes precedence over
Move B's instruction to match the original's severity.
