# PR Review Loop (Codex-compatible guidance)

This file provides Codex-specific routing for the PR Review Loop skill. The full contract
lives in [`SKILL.md`](SKILL.md).

## When to invoke

User provides a PR reference (URL, `#123`, "the current branch's PR", or
similar) and asks to: auto-review, auto-fix, iterate on, babysit, drive to
merge, or ship the PR end-to-end. Also: handle reviewer feedback (including
bot reviewers like Copilot or CodeRabbit) and CI failures on a PR without
further approval.

## Preconditions and layout

Read the [skill preconditions](SKILL.md#preconditions) and [repository layout](README.md#layout).

## Codex-specific notes

1. **Parallel fan-out.** Launch each reviewer or delta-gate phase as one batch:
   one subagent call per reviewer or gate candidate, all inside a single
   message, and await results only after the last launch. When the host cannot
   spawn subagents in parallel, either fan-out may run sequentially,
   but those outputs must still stay independent until synthesis (reviewers) or
   validation/selection (delta-gate). For Codex, non-inherited model
   tiers map to `spawn_agent.model`. Under Witch, delegate through familiars instead; see [`docs/model-overrides.md`](docs/model-overrides.md#witch).
2. **State file.** Maintain `<git-dir>/pr-loop/state.json`, where `<git-dir>` is `git rev-parse --git-dir` (never tracked); read before each iteration, write after.
3. **Scripts over re-implementation.** Prefer the helpers in `scripts/` over re-implementing logic (e.g., `write_iteration_metric.sh`, `write_terminal_metric.sh`).

See `SKILL.md` for everything else. See [`docs/editing-personas.md`](docs/editing-personas.md) for the persona manifest workflow and [evaluation guidance](docs/editing-personas.md#evaluating-reviewer-changes).
