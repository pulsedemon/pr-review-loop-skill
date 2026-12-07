# Output addendum

Shared by every reviewer, including the adversary. Each reviewer file links here from its own `## Output` section.

Your whole reply is one JSON object: the first character is `{` and the last is `}`. Write no sentence before or after it and no code fence around it.

`reviewers/output.schema.json` rejects any key it does not list, at every level. These are the only keys:

- Top level: `reviewer`, `verdict`, `findings`, `evidence`
- Each finding: `severity`, `scope`, `file`, `line`, `summary`, `detail`, `suggested_fix`, `finding_evidence`, `move_b_pattern`, `move_a1_pattern`
- `evidence`: `files_read`, `symbols_traced`, `notes`
- `finding_evidence`: `file`, `line`, `symbol`, `snippet`

No key accepts `null`. Leave out an optional key you have no value for. Only these keys are required:

- Required at top level: `reviewer`, `verdict`, `findings`
- Required in each finding: `severity`, `scope`, `summary`
- Also required when `scope` is `in_scope`: `file`, `line`, `detail`

Always send `findings`, as `[]` when you have none. `severity` and `scope` take only these values:

- `severity` is one of: `blocker`, `suggestion`, `nit`
- `scope` is one of: `in_scope`, `out_of_scope`

`summary` is a key of a finding. There is no top-level `summary`: an overall assessment has no field, so leave it out. A finding has one `line`; put a range in `detail`.
