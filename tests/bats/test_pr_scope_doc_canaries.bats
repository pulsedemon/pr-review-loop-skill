#!/usr/bin/env bats

# Canary for docs/pr-scope.md, the canonical home for SKILL.md §3.5
# four-substep mechanics, verdict branches, non-interactive defaults,
# and the resume contract, and for the gates/pr-scope.md prompt it feeds.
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
#   6. The gate prompt's atomic shape passes validate_pr_scope_output.py,
#      and the prompt forbids split fields on an atomic verdict.
#
# Mutation-tested before requesting review:
#   - delete one verdict from the table → "missing verdict" failure.
#   - delete one user_decision value → "missing user_decision" failure.
#   - delete the SCOPE_SPLIT_RECOMMENDED non-interactive default →
#     "missing non-interactive abort default" failure.
#   - restore the empty-array allowance, or add `"splits": []` to the gate's
#     atomic example → atomic-shape test failure.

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

@test "scope prompts validate a recommendation before the decision step" {
  local prose prompt expected
  prose=$(read_markdown_section "$CANONICAL" "## Substeps" \
    'user_decision: "declined_agent"' 'action: "continue"' '--agent-error <error>' 'user_decision: "agent_failed"')
  grep -Fq 'The agent returns `atomic` or `request_split`. Substep 2 can record `under_threshold` before the agent runs.' <<<"$prose"
  prompt=$(awk '/^3\. / { active=1 } /^4\. / { active=0 } active' <<<"$prose")
  expected=$(cat <<'EOF'
3. **Prompt the user.** Ask once: "This PR has <N> new LOC (threshold <T>). Run the PR-scope agent to suggest how it could be split into smaller PRs?"
- **No** → `finalize` with `user_decision: "declined_agent"`, then `persist` (infers `action: "continue"` from finalize output); continue to Step 4.
- **Yes** → spawn one subagent with the prompt from `gates/pr-scope.md`, passing PR metadata + body + linked tickets, the full diff against base, the per-file breakdown from step 1, `new_loc_total`, `max_new_loc`, and `excluded_paths`. The agent returns strict JSON matching `gates/pr-scope.md`; validate every gate result with [`scripts/validate_pr_scope_output.py`](../scripts/validate_pr_scope_output.py), then pass the valid result to substep 4.
Report agent errors, timeouts, or invalid output and supply one `--agent-error <error>` per failed agent when finalizing the decision. If no result is valid, finalize and persist `user_decision: "agent_failed"` before continuing to Step 4.
- **Non-interactive default:** skip and continue (record `user_decision: "declined_agent"`, proceed to Step 4).
EOF
  )
  [[ "$prompt" == "$expected" ]]
}


_check_scope_routes() {
  jq -e '
    [
      ["verdict: under_threshold", "(substep 2 sets this; agent never returns it)", "not_prompted", "Step 4 silently"],
      ["verdict: atomic",
        "Present `summary` to the user as a one-line note (\"scope agent: <summary>\"); `finalize` + `persist`.",
        "continue", "Step 4"],
      ["verdict: request_split (continue anyway)",
        "Present `summary`, each split (name, rationale, file count, estimated_new_loc, depends_on if any), and the `remaining_in_original` list; `finalize` + `persist`.",
        "continue", "Step 4"],
      ["verdict: request_split (abort to split)",
        "Present the split recommendation as above. Pass the `finalize` result to `persist`, which infers the terminal action from `status: \"scope_split_recommended\"`.",
        "abort", "Exit `SCOPE_SPLIT_RECOMMENDED` through [Step 5](../SKILL.md#step-5-post-final-summary-comment)."],
      ["No verdict (substep 3 No path)", "Set when user opts out of running the agent; no `verdict` is recorded.",
        "declined_agent", "Step 4"],
      ["No valid agent output", "The agent errored, timed out or returned invalid output; report the error; no `verdict` is recorded; `finalize` + `persist`.",
        "agent_failed", "Step 4"]
    ] as $expected |
    sort == ($expected | sort)
  '
}

@test "the scope branch table gives each branch one decision and destination" {
  local rows
  rows=$(read_markdown_table "$CANONICAL" Substeps 'Branch|Action|user_decision|Next step' 0 2)
  _check_scope_routes <<<"$rows"
}

@test "the scope branch table rejects conflicting routes regardless of label formatting" {
  local fixture="${BATS_TEST_TMPDIR}/scope.md" rows branch
  for branch in \
    '| **``verdict: atomic``** | Stop. | `continue` | Step 5 |' \
    '| `verdict: request_split` (abort to split) | Stop. | **&#32;abort&#32;** | Post immediately. |' \
    '| `verdict: request_split` (abort to split) | Stop. | `continue` | Post immediately. |'; do
    awk -v extra="$branch" '/^ *\| No verdict / { print "   " extra } { print }' "$CANONICAL" >"$fixture"
    rows=$(read_markdown_table "$fixture" Substeps 'Branch|Action|user_decision|Next step' 0 2)
    run _check_scope_routes <<<"$rows"
    [[ "$status" -eq 1 && "$output" == "false" ]]
  done
}

@test "the scope branch table requires active error reporting and split persistence" {
  local fixture="${BATS_TEST_TMPDIR}/scope.md" rows branch action
  for branch in 'No valid agent output' 'abort to split' 'continue anyway'; do
    if [[ "$branch" == 'No valid agent output' ]]; then
      action='Continue silently. <!-- report the error; no `verdict` is recorded -->'
    else
      action='Post directly before Step 5.'
    fi
    awk -F '|' -v OFS='|' -v branch="$branch" -v action="$action" '
      index($2, branch) { $3 = " " action " " }
      { print }
    ' "$CANONICAL" >"$fixture"
    rows=$(read_markdown_table "$fixture" Substeps 'Branch|Action|user_decision|Next step' 0 2)
    run _check_scope_routes <<<"$rows"
    [[ "$status" -eq 1 && "$output" == "false" ]]
  done
}

@test "the scope branch table rejects swapped decision and destination columns" {
  local fixture="${BATS_TEST_TMPDIR}/scope.md"
  sed 's/`user_decision` | Next step/Next step | `user_decision`/' "$CANONICAL" >"$fixture"
  run read_markdown_table "$fixture" Substeps 'Branch|Action|user_decision|Next step' 0 2
  [[ "$status" -ne 0 && "$output" == *"unexpected columns in the Substeps table"* ]]
}

@test "the scope gate prompt accepts below-threshold reviews" {
  local inputs
  inputs=$(read_markdown_section "${REPO_ROOT}/SKILL.md" "## Inputs")
  grep -Fq '`true` runs the count and offers the scope review at any size. [Step 3.5](#step-35-pr-scope-check-optional) governs the opt-in.' <<<"$inputs"

  local introduction
  introduction=$(read_markdown_prose "${REPO_ROOT}/gates/pr-scope.md" |
    awk '/^## / { exit } /^# / || !NF { next } { print; exit }')
  [[ "$introduction" == 'The orchestrator measured this GitHub PR diff and the user opted in to a split review. Recommend how the PR could be split into smaller, mergeable sub-PRs, or declare it atomic if no reasonable split exists.' ]]
}

@test "the scope gate prompt's atomic shape passes the validator" {
  local gate="${REPO_ROOT}/gates/pr-scope.md" example
  example=$(awk '
    /^\*\*Output shape when `verdict == "atomic"`/ { found = 1; next }
    found && /^```json$/ { inside = 1; next }
    inside && /^```$/ { exit }
    inside { print }
  ' "$gate")
  run python3 "${SCRIPTS}/validate_pr_scope_output.py" \
    --per-file-json '[]' --excluded-paths-json '[]' --new-loc-total 0 <<<"$example"
  [[ "$status" -eq 0 ]] || { echo "$output"; return 1; }

  grep -Fqx -- '- `splits` and `remaining_in_original` appear **only** in the `request_split` shape. Omit both when the verdict is `atomic`; the validator rejects them there, even as empty arrays.' "$gate"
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
