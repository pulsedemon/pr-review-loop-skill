# Loop commit message format

Use Conventional Commits. One commit per iteration. The subject describes the
code change, never the trigger. "address iteration <N> blockers", "address
review findings", "round <N>", and any other subject that names the review pass
instead of the change are banned. A year from now `git log` is read by someone
debugging the code, not someone reconstructing the loop that produced it.

## Before committing

Pipe the final `addressed` array into `python3 "$SKILL_ROOT/scripts/pr_loop_state.py" validate-addressed`. Correct invalid records and repeat the check before committing or pushing. A schema load failure exits `SETUP_ERROR`.

## Format

```
<type>(<scope>): <what the code now does or stops doing>

Addressed:
- <summary> (<file>:<line>)
- <summary> (<file>:<line>)

Deferred (out of scope, left as questions for human):
- <summary>
```

## Example

```
fix(db): parameterize SQL in searchUsers

Addressed:
- parameterize SQL in searchUsers (src/db.ts:88)
- handle null user in formatName (src/user.ts:42)
- add regression test for empty input (src/user.test.ts)

Deferred (out of scope, left as questions for human):
- extract helper for repeated mapping pattern
```

## Rules

- Subject describes the change (lowercase by default; preserve case for proper
  nouns, identifiers, and acronyms, e.g. `GitHub`, `searchUsers`, `SQL`; <= 72
  chars). Pick the most significant addressed blocker (or required fix, when no
  blocker was addressed) for the subject; list the rest in the body.
- Never name the trigger in the subject or body ("address review findings",
  "round <N>", "respond to reviewer", "iteration <N> blockers", etc.). Body
  lines describe code changes, not the conversation that produced them.
- Never include reviewer commentary or PR scope changes in the commit body
- If nothing was addressed in this iteration, do not commit. The loop should have exited instead.
- Never reference internal agent names, tool names, or prompt text in the commit message
- Omit from Deferred an item this iteration fixed as a required fix (SKILL.md §4e); it belongs with what was addressed
