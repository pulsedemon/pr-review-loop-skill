#!/usr/bin/env bats

# Canary for docs/pr-scope.md, the canonical home for SKILL.md §3.5
# four-substep mechanics, verdict branches, non-interactive defaults,
# and the resume contract.
#
# Pins:
#   1. The doc exists at the expected path.
#   2. All five `pr_scope.user_decision` values appear (not_prompted,
#      declined_agent, agent_failed, continue, abort): these are the
#      resume-skip branches; missing one means the resume contract is
#      unreadable.
#   3. The stored scope verdicts appear (under_threshold, atomic,
#      request_split), the schema's `pr_scope.verdict.enum`.
#      `declined_agent` is a `user_decision` value (covered by the
#      check above), not a verdict.
#   4. Both non-interactive defaults appear ("declined_agent" for the
#      Yes/No prompt, "SCOPE_SPLIT_RECOMMENDED" for the
#      request_split prompt).
#   5. The failed-agent row of the verdict table: the error is reported,
#      no verdict is recorded, `agent_failed`, Step 4.
#
# Mutation-tested before requesting review:
#   - delete one verdict from the table → "missing verdict" failure.
#   - delete one user_decision value → "missing user_decision" failure.
#   - delete the SCOPE_SPLIT_RECOMMENDED non-interactive default →
#     "missing non-interactive abort default" failure.

load test_helper

CANONICAL_PATH_FROM_REPO="docs/pr-scope.md"
CANONICAL="${REPO_ROOT}/${CANONICAL_PATH_FROM_REPO}"

@test "docs/pr-scope.md exists" {
  [[ -f "$CANONICAL" ]] || {
    echo "canonical PR-scope mechanics doc not found at $CANONICAL"
    return 1
  }
}

@test "docs/pr-scope.md names every pr_scope.user_decision value" {
  local v
  for v in not_prompted declined_agent agent_failed continue abort; do
    grep -qwF "$v" "$CANONICAL" || {
      echo "docs/pr-scope.md missing user_decision value '${v}'"
      echo "  the resume-skip contract relies on all five values being present"
      return 1
    }
  done
}

@test "docs/pr-scope.md distinguishes agent verdicts and stored scope outcomes" {
  local prose
  prose=$(read_markdown_section "$CANONICAL" "## Substeps")
  grep -Fq 'The agent returns `atomic` or `request_split`. Substep 2 can record `under_threshold` before the agent runs.' <<<"$prose"
}

_check_scope_abort_route() {
  jq -e '
    map(select(.[2] == "abort")) |
    length == 1 and .[0][0] == "verdict: request_split (abort to split)" and
    .[0][3] == "Exit `SCOPE_SPLIT_RECOMMENDED` through [Step 5](../SKILL.md#step-5-post-final-summary-comment)."
  '
}

@test "the scope branch table includes all verdicts and hands aborts to Step 5" {
  local rows
  rows=$(read_markdown_table "$CANONICAL" Substeps Branch 0 2)
  jq -e '
    any(.[]; .[0] == "verdict: under_threshold") and
    any(.[]; .[0] == "verdict: atomic") and
    any(.[]; .[0] == "verdict: request_split (continue anyway)")
  ' <<<"$rows"
  _check_scope_abort_route <<<"$rows"
}

@test "the scope branch table rejects a formatted duplicate abort decision" {
  local fixture="${BATS_TEST_TMPDIR}/scope.md" rows
  cat >"$fixture" <<'EOF'
## Substeps

| Branch | Action | user_decision | Next step |
| --- | --- | --- | --- |
| `verdict: request_split` (abort to split) | Save the decision. | `abort` | Exit `SCOPE_SPLIT_RECOMMENDED` through [Step 5](../SKILL.md#step-5-post-final-summary-comment). |
| `verdict: request_split` (abort to split) | Stop. | **``abort``** | Post immediately. |
EOF
  rows=$(read_markdown_table "$fixture" Substeps Branch 0 2)
  run _check_scope_abort_route <<<"$rows"
  [[ "$status" -eq 1 && "$output" == "false" ]]
}

@test "the scope gate prompt accepts below-threshold reviews" {
  local introduction
  introduction=$(read_markdown_prose "${REPO_ROOT}/gates/pr-scope.md" |
    awk '/^## / { exit } /^# / || !NF { next } { print; exit }')
  [[ "$introduction" == 'The orchestrator measured this GitHub PR diff and the user opted in to a split review. Recommend how the PR could be split into smaller, mergeable sub-PRs, or declare it atomic if no reasonable split exists.' ]]
}

@test "docs/pr-scope.md documents both non-interactive defaults" {
  grep -qE 'declined_agent' "$CANONICAL" || {
    echo "docs/pr-scope.md missing the 'declined_agent' non-interactive default"
    return 1
  }
  grep -qE '(SCOPE_SPLIT_RECOMMENDED|scope_split_recommended)' "$CANONICAL" || {
    echo "docs/pr-scope.md missing the SCOPE_SPLIT_RECOMMENDED non-interactive abort default"
    echo "  this is the contract for the request_split prompt's non-interactive path"
    return 1
  }
  grep -qE 'Non-interactive' "$CANONICAL" || {
    echo "docs/pr-scope.md missing the 'Non-interactive' definition section"
    return 1
  }
}

@test "docs/pr-scope.md routes a failed scope agent to Step 4 as agent_failed" {
  local row
  row=$(grep -E '^[[:space:]]*\| No valid agent output \|' "$CANONICAL") || {
    echo "docs/pr-scope.md has no '| No valid agent output |' row in the verdict table"
    return 1
  }
  local cell
  for cell in 'report the error' 'no `verdict` is recorded' '| `agent_failed` |' '| Step 4 |'; do
    grep -qF -- "$cell" <<<"$row" || {
      echo "failed-agent row missing: $cell"
      echo "  without it a host whose scope agent fails improvises the outcome or the record"
      return 1
    }
  done
}
