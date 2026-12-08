#!/usr/bin/env bats

load test_helper

SUMMARY_DOC="${REPO_ROOT}/docs/step5-summary.md"
ROUTING_INDEX="${BATS_FILE_TMPDIR}/terminal-statuses.json"

_summary_routing_index() {
  local rows
  rows=$(read_markdown_table "$1" "Terminal-status routing" "Status|PR comment template" 0) || return
  jq --slurpfile schema "${REPO_ROOT}/templates/state.schema.json" '
    ($schema[0].properties.status.enum | map(select(. != "running") | ascii_upcase) | sort) as $expected |
    reduce (.[] | .[0] as $statuses | .[1] as $instruction |
    $statuses | split(",")[] | {key: gsub("^\\s+|\\s+$"; ""), value: $instruction}) as $entry
    ({}; if has($entry.key) then error("duplicate terminal status " + $entry.key)
     else . + {($entry.key): $entry.value} end) |
    if keys == $expected then . else error("terminal routing statuses differ from the state schema") end
  ' <<<"$rows"
}

setup_file() {
  _summary_routing_index "$SUMMARY_DOC" >"$ROUTING_INDEX" || return
  write_markdown_prose_files "$BATS_FILE_TMPDIR" "${REPO_ROOT}/SKILL.md" "$SUMMARY_DOC" \
    "${REPO_ROOT}/docs/adversary.md" "${REPO_ROOT}/docs/synthesis.md"
}

_cached_section() {
  extract_markdown_section "$2" <"${BATS_FILE_TMPDIR}/$1"
}

_step5_section() {
  _cached_section SKILL.md "### Step 5: Post final summary comment"
}

_summary_section() {
  _cached_section step5-summary.md "## $1"
}

_summary_routing_instruction() {
  jq -er --arg status "$1" '.[$status]' "$ROUTING_INDEX"
}

@test "Sonar routes its log fallback through the shared fetch exit convention" {
  local fallback
  fallback=$(read_markdown_section "${REPO_ROOT}/ci-integrations/sonar.md" "## Exit-code fallbacks")
  [[ "$fallback" == *'](../docs/ci-conversion.md#fetch-helper-exit-convention) to every fetch, including the log fallback below.'* ]]
}

@test "iteration entry and completion compare the same base branch tip" {
  local entry completion origin head tip other forced diagnostic="${BATS_TEST_TMPDIR}/completion.err"
  local base_diagnostic="${BATS_TEST_TMPDIR}/review-base.err"
  local after=$'\nprintf "AFTER %s %s\\n" "$REVIEW_BASE" "$BASE_SHA"'
  entry=$(read_markdown_bash "${REPO_ROOT}/SKILL.md" "#### 4a. Gather context for this iteration")
  entry=${entry//<owner>/owner}
  entry=${entry//<repo>/repo}
  entry=${entry//<pr_number>/7}
  completion=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## SUCCESS gate (§4d.1)")
  make_tmp_repo
  origin="${BATS_TEST_TMPDIR}/origin.git"
  git init -q --bare "$origin"
  git remote add origin "$origin"
  git commit -q --allow-empty -m "base tip"
  tip=$(git rev-parse HEAD)
  git push -q origin main
  git update-ref -d refs/remotes/origin/main
  git checkout -q -b topic
  git commit -q --allow-empty -m "head"
  head=$(git rev-parse HEAD)
  other=$(git rev-parse HEAD~1^{tree})
  other=$(git commit-tree "$other" -m "third")
  # the gh stub answers only a query that selects baseRef.target.oid; baseRefOid is a decoy.
  stub_cmd gh '
    [[ "$1" == --version ]] && { echo "gh version 2.50.0"; exit 0; }
    [[ "$1 $2" == "api graphql" ]] || exit 99
    if [[ -n "${GH_FAIL:-}" ]]; then echo "github unavailable" >&2; exit 1; fi
    query=$(printf "%s " "$@" | tr "\n" " ")
    grep -Eq "baseRef[[:space:]]*\{[[:space:]]*target[[:space:]]*\{[[:space:]]*oid" <<<"$query" || exit 98
    jq -nc --arg head "$HEAD_SHA" --arg name "$BASE_NAME" --arg tip "$BASE_TIP" \
      "{data:{repository:{pullRequest:{isDraft:false,headRefName:\"topic\",headRefOid:\$head,
        baseRefName:\$name,baseRefOid:\"3333333333333333333333333333333333333333\",
        baseRef:{target:{oid:\$tip}}}}}}"
  '
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1 REVIEW_BASE_DIAGNOSTIC="$base_diagnostic"

  run env HEAD_SHA="$head" BASE_NAME=main BASE_TIP="$tip" SKILL_ROOT="$REPO_ROOT" bash -c "$entry$after"
  [[ "$status" -eq 0 && "$output" == "AFTER {\"branch\":\"main\",\"sha\":\"$tip\"} $tip" ]]
  [[ "$(git rev-parse refs/remotes/origin/main)" == "$tip" ]]

  mkdir -p .git/pr-loop
  PYTHONPATH="${SCRIPTS}/tests" python3 -B - "$head" "$tip" <<'PY'
import json
import sys
from pathlib import Path

from completion_fixtures import state_reviewed_by

state = state_reviewed_by(("tests", "security"), iteration=2)
state.update(owner="owner", repo="repo", pr_number=7, iteration_reservation="writer")
state["history"][-1].update(
    head_sha_before=sys.argv[1], head_sha_after=sys.argv[1],
    review_base={"branch": "main", "sha": sys.argv[2]},
)
Path(".git/pr-loop/state.json").write_text(json.dumps(state), encoding="utf-8")
PY
  local final_comments
  final_comments=$(PYTHONPATH="${SCRIPTS}/tests" python3 -B -c 'import json; from completion_fixtures import comments; print(json.dumps(comments()))')
  _complete() {
    run env HEAD_SHA="$head" BASE_NAME="$1" BASE_TIP="$2" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
      LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=writer PR_NUMBER=7 LOOP_ITERATION=2 \
      FINAL_COMMENTS="$final_comments" COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$completion"
  }
  _complete main "$tip"
  [[ "$status" -eq 0 && ! -s "$diagnostic" ]]
  jq -e '.terminal_status == null and .continue_full_panel == false' <<<"$output"
  _complete release/1 "$tip"
  [[ "$status" -eq 0 ]]
  jq -e '.terminal_status == "EXTERNAL_PUSH" and .base_changed == true' <<<"$output"
  _complete main "$other"
  [[ "$status" -eq 0 ]]
  jq -e '.terminal_status == "EXTERNAL_PUSH" and .base_changed == true' <<<"$output"
  fast_forward=$(git commit-tree "$(git rev-parse "${tip}^{tree}")" -p "$tip" -m "fast-forward")
  git push -q origin "$fast_forward:refs/heads/main"
  _complete main "$fast_forward"
  [[ "$status" -eq 0 && ! -s "$diagnostic" ]]
  jq -e '.terminal_status == null and .continue_full_panel == false' <<<"$output"

  forced=$(git commit-tree "$(git hash-object -t tree /dev/null)" -m "rewritten base")
  git push -q -f origin "$forced:refs/heads/main"
  run env HEAD_SHA="$head" BASE_NAME=main BASE_TIP="$forced" SKILL_ROOT="$REPO_ROOT" bash -c "$entry$after"
  [[ "$status" -eq 0 && "$output" == *" $forced" ]]
  [[ "$(git rev-parse refs/remotes/origin/main)" == "$forced" ]]

  # a tip that exists nowhere must stop the block; plain bash adds no errexit.
  run env HEAD_SHA="$head" BASE_NAME=main BASE_TIP=4444444444444444444444444444444444444444 \
    SKILL_ROOT="$REPO_ROOT" bash -c "$entry$after"
  [[ "$status" -ne 0 && -z "$output" ]]
  [[ "$(cat "$base_diagnostic")" == *"base 4444444444444444444444444444444444444444 is not available locally" ]]

  run env GH_FAIL=1 HEAD_SHA="$head" BASE_NAME=main BASE_TIP="$tip" SKILL_ROOT="$REPO_ROOT" bash -c "$entry$after"
  [[ "$status" -eq 1 && -z "$output" && "$(cat "$base_diagnostic")" == "pr_refs: github unavailable" ]]
}

@test "terminal routing rejects a formatted duplicate status in a grouped row" {
  local fixture="${BATS_TEST_TMPDIR}/routing.md"
  cat >"$fixture" <<'EOF'
## Terminal-status routing

| Status | PR comment template |
| --- | --- |
| `MAX_ITERATIONS`, **``SETUP_ERROR``** | Needs-attention template |
| `SETUP_ERROR` | No PR comment |
EOF
  run _summary_routing_index "$fixture"
  [[ "$status" -ne 0 && "$output" == *"duplicate terminal status SETUP_ERROR"* ]]
}

@test "terminal routing rejects duplicate and unknown rendered labels" {
  local fixture="${BATS_TEST_TMPDIR}/routing.md" label expected
  while IFS='|' read -r label expected; do
    awk -v label="$label" '/^\| `SETUP_ERROR` / { print "| " label " | Needs-attention template |" } { print }' \
      "$SUMMARY_DOC" >"$fixture"
    run _summary_routing_index "$fixture"
    [[ "$status" -ne 0 && "$output" == *"$expected"* ]]
  done <<'EOF'
SETUP_ERROR&#8203;|duplicate terminal status SETUP_ERROR
`SETUP_ERROR`<br>`CI_STUCK`|terminal routing statuses differ from the state schema
EOF
}

@test "terminal routing detects conflicts across equivalent or hidden headings" {
  local heading fixture="${BATS_TEST_TMPDIR}/routing.md"
  for heading in '## Terminal-status  routing' '## <code>Example heading</code>' '## Terminal-status<br>routing' $'Terminal-status\nrouting\n-------'; do
    ROUTE_HEADING="$heading" awk '
      /^## Terminal metric write/ {
        print ENVIRON["ROUTE_HEADING"] "\n\n| Status&#8203; | PR comment template |\n| --- | --- |"
        print "| `SETUP_ERROR` | Needs-attention template |\n"
      }
      { print }
    ' "$SUMMARY_DOC" >"$fixture"
    run _summary_routing_index "$fixture"
    [[ "$status" -ne 0 && "$output" == *"duplicate terminal status SETUP_ERROR"* ]]
  done
}

@test "terminal routing ignores unrelated deeply nested emphasis" {
  local fixture="${BATS_TEST_TMPDIR}/routing.md" index padding="" routes
  for ((index = 0; index < 512; index++)); do
    padding="*start ${padding} end*"
  done
  cp "$SUMMARY_DOC" "$fixture"
  printf '\n\n%s\n' "$padding" >>"$fixture"
  routes=$(_summary_routing_index "$fixture")
  jq -e '.SETUP_ERROR | startswith("No PR comment.")' <<<"$routes"
}

@test "SKILL.md Step 5 pins the single marker-tagged summary comment rule" {
  local step5
  step5=$(_step5_section)
  grep -Fq 'Put `<!-- pr-review-loop-summary -->` alone on the first line' <<<"$step5"
  grep -Fq '`<!-- pr-review-loop-summary -->`' <<<"$step5"
  grep -Fq "Update that account's existing summary across runs" <<<"$step5"
}

@test "docs/step5-summary.md routes scope_split_recommended to split addendum" {
  local routing split
  routing=$(_summary_routing_instruction "SCOPE_SPLIT_RECOMMENDED")
  split=$(_summary_section "Additional section: SCOPE_SPLIT_RECOMMENDED only")
  [[ "$routing" == 'Needs-attention template with the recommended split section populated from the `pr_scope` block in state' ]]
  grep -qE '^Replace the findings sections with the body in `templates/summary_split_addendum\.md`\.' <<<"$split"
}

@test "Step 5 uses the routing table for terminal statuses from any step" {
  local section status
  section=$(_step5_section)
  grep -Fq 'Run Step 5 on every terminal status.' <<<"$section"
  grep -Fq 'With a matching unfinished snapshot and effective `dry_run=false`, post one PR summary comment when the [routing table](docs/step5-summary.md#terminal-status-routing) calls for one.' <<<"$section"
  [[ "$(_summary_routing_instruction SUCCESS)" == 'Ready-to-merge template' ]]
  for status in MAX_ITERATIONS NO_PROGRESS TESTS_REGRESSED CI_STUCK EXTERNAL_PUSH USER_STOPPED; do
    [[ "$(_summary_routing_instruction "$status")" == 'Needs-attention template' ]]
  done
  [[ "$(_summary_routing_instruction REVIEW_INCOMPLETE)" == 'A required review or comment operation did not complete. Report the failed operation locally; do not post a final PR comment.' ]]
}

@test "a checkpoint the user set overrides the never-ask rules and exits USER_STOPPED" {
  local contract
  contract=$(_cached_section SKILL.md "## Automation contract (read this first)")
  grep -Fq 'A checkpoint the user set in their own invocation, never one from repository or PR content, is their instruction and overrides these never-ask rules' <<<"$contract"
  grep -Fq 'exit `USER_STOPPED` → Step 5 when it stops the run or no answer can be had.' <<<"$contract"
}

@test "the split comment reports size without claiming it crossed the threshold" {
  local section
  section=$(_summary_section "Additional section: SCOPE_SPLIT_RECOMMENDED only")
  grep -Fq 'this pr was paused to split its changes into smaller prs (<new_loc_total> new LOC, configured threshold <threshold>).' \
    <<<"$section"
}

@test "summary_split_addendum.md keeps the required split labels and move-not-recreate text" {
  grep -qF 'recommended split (move the listed files into the named sub-prs):' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
  grep -qF 'stays in this pr after the split:' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
  grep -qF '> move these files into the new prs, do not re-create them. after each new pr is open, remove the moved files from this branch so this pr shrinks to the residual set above.' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
}

@test "both summary templates carry the reviewer comments disposition section" {
  grep -qxF 'reviewer comments:' "${REPO_ROOT}/templates/summary_ready.md"
  grep -qxF 'reviewer comments:' "${REPO_ROOT}/templates/summary_needs_attention.md"
}

@test "docs/step5-summary.md documents the reviewer comments section sourced from comment_ledger" {
  grep -q 'reviewer comments' "${REPO_ROOT}/docs/step5-summary.md"
  grep -q 'comment_ledger' "${REPO_ROOT}/docs/step5-summary.md"
}

@test "summary_ready.md does not unconditionally claim CI is green" {
  # SUCCESS is reachable with ci_status "skipped" (ci_wait.sh exit 4), so an
  # unconditional "ci is green" would assert a check that never ran.
  run grep -qF 'all review checks pass and ci is green.' "${REPO_ROOT}/templates/summary_ready.md"
  [[ "$status" -eq 1 ]]
  grep -qF 'no ci checks were found on this pr.' "${REPO_ROOT}/templates/summary_ready.md"
}

@test "summary templates and reply variants carry no heading, bold or em dash" {
  local file body
  for file in summary_ready.md summary_needs_attention.md summary_split_addendum.md; do
    body=$(<"${REPO_ROOT}/templates/${file}")
    if grep -Eq '^ {0,3}#{1,6}([[:space:]]|$)|\*\*|—' <<<"$body"; then
      echo "templates/${file} has a heading, bold text or an em dash"
      return 1
    fi
  done
  # reply variant bodies are what follows each "## Variant" heading.
  body=$(awk '/^## Variant/ {next} /^<!-- pr-review-loop-reply -->$/ {on=1} on' \
    "${REPO_ROOT}/templates/comment_reply.md")
  [[ -n "$body" ]]
  if grep -Eq '\*\*|—' <<<"$body"; then
    echo "templates/comment_reply.md variant body has bold text or an em dash"
    return 1
  fi
}

@test "docs/step5-summary.md routes the ready-template CI sentence on ci_status" {
  grep -q 'ci_status' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'no ci checks were found on this pr.' "${REPO_ROOT}/docs/step5-summary.md"
}

@test "dry-run terminal never writes to the PR" {
  # The load-bearing dry_run guarantee. These are prose instructions a host
  # follows, so nothing else fails if the wording drifts back to posting.
  grep -qF 'never** on the §4c `DRY_RUN_COMPLETE` path' "${REPO_ROOT}/SKILL.md"
  local section summary
  section=$(_step5_section)
  summary=$(_summary_routing_instruction "DRY_RUN_COMPLETE")
  grep -Fq 'Before routing, read `dry_run` and summary inputs from the [matching unfinished snapshot](docs/step5-summary.md#terminal-metric-write-mandatory), including on Step 2 exits. Use the invocation value for a fresh run and the normal-run default for legacy state without the field.' <<<"$section"
  grep -Eq '^Run Step 5 on every terminal status\..* With the effective `dry_run=true`, make no PR writes\..* With a matching unfinished snapshot and effective `dry_run=false`, post one PR summary comment when the \[routing table\]' <<<"$section"
  grep -Fq 'Report the outcome and any collected findings locally, including partial partitions for an incomplete review.' <<<"$section"
  grep -Fq 'On a dry-run `SCOPE_SPLIT_RECOMMENDED` exit, report the saved split recommendation and remaining work from `pr_scope` in the session.' <<<"$section"
  [[ "$summary" == 'No PR comment. Report all partitions from [§4c](../SKILL.md#4c-synthesize) in the session and return. §4c already recorded the findings through §4i'\''s no-commit path and skipped comment disposition and replies.' ]]
  grep -qF 'not** run on that one' "${REPO_ROOT}/docs/comment-handling.md"
}

@test "terminal summary recipe passes the retained selection and publication inputs" {
  local contract summary routing validation resynthesis synthesis push completion push_prose
  contract=$(_cached_section SKILL.md "## Automation contract (read this first)")
  summary=$(_summary_section "Terminal metric write (mandatory)")
  routing=$(_summary_routing_instruction "SETUP_ERROR")
  validation=$(_cached_section SKILL.md "#### 4f. Run local validation")
  resynthesis=$(_cached_section adversary.md "## §4d.0.5 Re-synthesize after adversary")
  synthesis=$(_cached_section synthesis.md "## Promotion paths")
  grep -Fq 'For operations that can route to `SETUP_ERROR`, capture diagnostics at the source, including helper stderr. Preserve the exit code and pass the diagnostic to Step 5 for reporting.' <<<"$contract"
  grep -Fq 'Use the retained `LOOP_IDENTITY` from setup.' <<<"$summary"
  grep -Fq 'at a different iteration, report locally. Use the returned `state` snapshot' <<<"$summary"
  grep -Fq 'Pass `--allow-draft` on the initial publication when the invocation permits drafts.' <<<"$summary"
  local recipe
  recipe=$(read_markdown_bash "$SUMMARY_DOC" "## Terminal metric write (mandatory)")
  local stub_root="${BATS_TEST_TMPDIR}/recipe-root" received="${BATS_TEST_TMPDIR}/recipe-received"
  mkdir -p "${stub_root}/scripts"
  cat >"${stub_root}/scripts/write_terminal_metric.sh" <<'STUB'
printf '%s\n' "$LOOP_IDENTITY" "$LOOP_ITERATION" "$LOOP_RESERVATION" "$TERMINAL_STATUS" "$@" >"$RECEIVED"
STUB
  # unexported, so only the recipe's own assignments can hand these to the helper.
  run env -i PATH="$PATH" RECEIVED="$received" SKILL_ROOT="$stub_root" bash -c '
    LOOP_IDENTITY="[\"o\",\"r\",1,\"gen\"]" LOOP_ITERATION=4 LOOP_RESERVATION=token
    SUMMARY_BODY=/body.md SUMMARY_STATE=/state.json
    eval "$1"' _ "${recipe//<status>/NO_PROGRESS}"
  [[ "$status" -eq 0 ]]
  [[ "$(cat "$received")" == '["o","r",1,"gen"]
4
token
NO_PROGRESS
--summary-body
/body.md
--summary-state
/state.json' ]]
  [[ "$routing" == 'No PR comment. If the saved loop is eligible, write the terminal metric before printing the diagnostic. Print a concise stderr message naming the script and exit code (e.g. `SETUP_ERROR: scripts/fetch_sonar.sh exited 1: jq not installed`) and return.' ]]
  grep -Fxq -- '- **1**: harness or setup error. Capture the stderr diagnostic for Step 5 and exit `SETUP_ERROR`.' <<<"$validation"
  grep -Fq 'If any command fails, pass its exit code and captured stderr to Step 5 and exit `SETUP_ERROR` before using the result.' <<<"$resynthesis"
  grep -Fxq -- '- Any nonzero status: pass the exit code and captured stderr to Step 5 and exit `SETUP_ERROR`.' <<<"$synthesis"
  push=$(read_markdown_bash "${REPO_ROOT}/SKILL.md" "#### 4h. Push")
  grep -Fxq 'bash "$SKILL_ROOT/scripts/safe_push.sh" <head_branch> <expected_remote_sha> 2> <diagnostic_file>' <<<"$push"
  push_prose=$(_cached_section SKILL.md "#### 4h. Push")
  grep -Fq 'Exit 12 of `safe_push.sh` maps to `EXTERNAL_PUSH`. Report the captured diagnostic in the session.' <<<"$push_prose"
  grep -Fq 'Other nonzero exits map to `SETUP_ERROR` with the exit code and captured diagnostic.' <<<"$push_prose"
  completion=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## SUCCESS gate (§4d.1)")
  grep -Fxq '} 2> "$COMPLETION_DIAGNOSTIC"' <<<"$completion"
}

@test "setup commands in steps 1 through 3 capture and route diagnostics" {
  local startup fetch init startup_code init_code
  local fetch_command='LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="${LOOP_ITERATION:-}" bash "$SKILL_ROOT/scripts/fetch_pr.sh" <owner> <repo> <pr_number> 2> <diagnostic_file>'
  startup=$(_cached_section SKILL.md "### Step 1: Parse & validate inputs")
  startup_code=$(read_markdown_bash "${REPO_ROOT}/SKILL.md" "### Step 1: Parse & validate inputs")
  fetch=$(read_markdown_section "${REPO_ROOT}/SKILL.md" \
    "### Step 2: Verify repo + clean working tree; switch to PR branch" "$fetch_command")
  init=$(_cached_section SKILL.md "### Step 3: Initialize loop state")
  init_code=$(read_markdown_bash "${REPO_ROOT}/SKILL.md" "### Step 3: Initialize loop state")
  grep -Fq 'Route a failed authentication or metadata command to `SETUP_ERROR` with its exit code and captured diagnostic.' <<<"$startup"
  grep -Fxq 'env -u GH_FORCE_TTY -u CLICOLOR_FORCE gh auth status 2> <diagnostic_file> &&' <<<"$startup_code"
  grep -Eq '^ *env -u GH_FORCE_TTY -u CLICOLOR_FORCE gh pr view .+ 2> <diagnostic_file>$' <<<"$startup_code"
  grep -Fq "$fetch_command" <<<"$fetch"
  grep -Fq 'Other nonzero exits route to `SETUP_ERROR` with their captured diagnostics.' <<<"$fetch"
  grep -Fq 'Other nonzero initialization exits route to `SETUP_ERROR` with the captured diagnostic.' <<<"$init"
  grep -Fxq 'LOOP_IDENTITY="$LOOP_IDENTITY" LOOP_ITERATION="${LOOP_ITERATION:-}" LOOP_SETTINGS="$LOOP_SETTINGS" bash "$SKILL_ROOT/scripts/state_init.sh" <owner> <repo> <pr_number> <max_iterations> <dry_run> 2> <diagnostic_file>' <<<"$init_code"
}

@test "startup and validation helpers retain Git setup diagnostics" {
  bats_require_minimum_version 1.5.0
  local expected command
  local args=()
  stub_cmd gh '
    [[ "$1" == --version ]] || exit 99
    echo "gh version 2.50.0"
  '
  stub_cmd git 'echo "fatal: checkout data unavailable" >&2; exit 128'
  while IFS='|' read -r expected command; do
    read -r -a args <<<"$command"
    LOOP_IDENTITY=null run --separate-stderr bash "${SCRIPTS}/${args[0]}" "${args[@]:1}"
    [[ "$status" -eq "$expected" && -z "$output" && "$stderr" == *"checkout data unavailable"* ]]
  done <<'EOF'
3|fetch_pr.sh owner repo 1
4|state_init.sh owner repo 1 15 false
1|run_local_validation.sh
EOF
}

@test "fetch preserves a failed gh version check and its diagnostic" {
  bats_require_minimum_version 1.5.0
  stub_cmd gh 'echo "gh launcher unavailable" >&2; exit "$VERSION_CODE"'
  local code
  for code in 12 13 14 23; do
    LOOP_IDENTITY=null VERSION_CODE="$code" run --separate-stderr bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
    [[ "$status" -eq 7 && -z "$output" ]]
    [[ "$stderr" == *"gh launcher unavailable"* && "$stderr" == *"exit $code"* ]]
  done
}

@test "the completion recipe uses the retained iteration to approve reviewed feedback" {
  local recipe head final_comments diagnostic="${BATS_TEST_TMPDIR}/completion.err"
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## SUCCESS gate (§4d.1)")
  make_tmp_repo
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1
  head=$(git rev-parse HEAD)
  mkdir -p .git/pr-loop
  final_comments=$(PYTHONPATH="${SCRIPTS}/tests" python3 -B - "$head" <<'PY'
import json
import sys
from pathlib import Path

from completion_fixtures import comments, state_reviewed_by

feedback = comments(issues=[{"id": "issue-1", "body": "Reviewed feedback"}])
state = state_reviewed_by(("tests", "security"), iteration=2, baseline=feedback)
state.update(owner="owner", repo="repo", pr_number=7, iteration_reservation="writer")
state["history"][-1].update(
    head_sha_before=sys.argv[1], head_sha_after=sys.argv[1],
    review_base={"branch": "release/1", "sha": "1" * 40},
)
Path(".git/pr-loop/state.json").write_text(json.dumps(state), encoding="utf-8")
print(json.dumps(feedback))
PY
  )
  stub_cmd gh '
    [[ "$1" == --version ]] && { echo "gh version 2.50.0"; exit 0; }
    [[ "$1 $2" == "api graphql" ]] || exit 99
    jq -nc --arg head "$REVIEWED_HEAD" --arg tip "$BASE_SHA" --arg name "${BASE_NAME:-release/1}" \
      "{data:{repository:{pullRequest:{isDraft:false,headRefName:\"topic\",headRefOid:\$head,
        baseRefName:\$name,baseRef:{target:{oid:\$tip}}}}}}"
  '

  unset ITERATION
  run env REVIEWED_HEAD="$head" BASE_SHA=1111111111111111111111111111111111111111 SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
    LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=writer \
    PR_NUMBER=7 LOOP_ITERATION=2 FINAL_COMMENTS="$final_comments" \
    COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 0 && ! -s "$diagnostic" ]]
  jq -e '.terminal_status == null and .continue_full_panel == false and .reason == "comment handling complete"' <<<"$output"

  run env REVIEWED_HEAD="$head" BASE_SHA=1111111111111111111111111111111111111111 SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
    LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=other \
    PR_NUMBER=7 LOOP_ITERATION=2 FINAL_COMMENTS="$final_comments" \
    COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 15 && -z "$output" && -s "$diagnostic" ]]

  run env REVIEWED_HEAD="$head" BASE_SHA=1111111111111111111111111111111111111111 SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
    LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=writer \
    PR_NUMBER=7 LOOP_ITERATION=1 FINAL_COMMENTS="$final_comments" \
    COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 15 && -z "$output" && -s "$diagnostic" ]]

  run env REVIEWED_HEAD="$head" BASE_NAME=main BASE_SHA=1111111111111111111111111111111111111111 SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
    LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=writer \
    PR_NUMBER=7 LOOP_ITERATION=2 FINAL_COMMENTS="$final_comments" \
    COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 0 && ! -s "$diagnostic" ]]
  jq -e '.terminal_status == "EXTERNAL_PUSH" and .base_changed == true and
    .reason == "PR base changed after review"' <<<"$output"

  jq 'del(.history[-1].review_base)' .git/pr-loop/state.json > "$BATS_TEST_TMPDIR/legacy-state.json"
  cp "$BATS_TEST_TMPDIR/legacy-state.json" .git/pr-loop/state.json
  run env REVIEWED_HEAD="$head" BASE_SHA=1111111111111111111111111111111111111111 SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
    LOOP_IDENTITY='["owner","repo",7,null]' LOOP_RESERVATION=writer \
    PR_NUMBER=7 LOOP_ITERATION=2 FINAL_COMMENTS="$final_comments" \
    COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 0 && ! -s "$diagnostic" ]]
  jq -e '.terminal_status == "REVIEW_INCOMPLETE" and .reason == "missing reviewed PR base"' <<<"$output"
}

@test "the disposition recipe stops when another writer holds the iteration" {
  local recipe diagnostic="${BATS_TEST_TMPDIR}/disposition.err" entry
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## disposition and reply")
  make_tmp_repo
  mkdir -p .git/pr-loop
  PYTHONPATH="${SCRIPTS}/tests" python3 -B - <<'PY'
import json
from pathlib import Path

from completion_fixtures import state_reviewed_by

state = state_reviewed_by(("tests",))
state.update(owner="owner", repo="repo", pr_number=1, iteration_reservation="writer")
Path(".git/pr-loop/state.json").write_text(json.dumps(state), encoding="utf-8")
PY
  entry='{"head_sha_before":"a","head_sha_after":"b","human_comments":{"fetch_error":null,"issue_comments":[],"review_comments":[],"reviews":[],"review_threads":[]}}'

  run env SKILL_ROOT="$REPO_ROOT" LOOP_IDENTITY='["owner","repo",1,null]' LOOP_RESERVATION=writer \
    LOOP_ITERATION=1 ENTRY="$entry" COMMENT_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 0 ]]
  jq -e '.disposition_root_ids == []' <<<"$output"

  run env SKILL_ROOT="$REPO_ROOT" LOOP_IDENTITY='["owner","repo",1,null]' LOOP_RESERVATION=other \
    LOOP_ITERATION=1 ENTRY="$entry" COMMENT_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 15 ]]
}

@test "the completion recipe captures failing lookups and checker diagnostics" {
  local recipe diagnostic="${BATS_TEST_TMPDIR}/completion.err" failure code reason real_git
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## SUCCESS gate (§4d.1)")
  make_tmp_repo
  mkdir -p .git/pr-loop
  printf '%s\n' '{"owner":"owner","repo":"repo","pr_number":1,"iteration":1,"max_iterations":15}' >.git/pr-loop/state.json
  real_git=$(command -v git)
  stub_cmd git '
    if [[ "$FAILURE" == "directory" && "$*" == "rev-parse --git-dir" ]]; then
      echo "loop Git directory unavailable" >&2
      exit 19
    fi
    if [[ "$FAILURE" == "local" ]]; then
      echo "local head unavailable" >&2
      exit 17
    fi
    exec "$REAL_GIT" "$@"
  '
  stub_cmd gh '
    [[ "$1" == --version ]] && { echo "gh version 2.50.0"; exit 0; }
    if [[ "$FAILURE" == "remote" ]]; then
      echo "remote head unavailable" >&2
      exit 18
    fi
    if [[ "$FAILURE" == "empty" ]]; then
      printf "%s\n" "{}"
      exit 0
    fi
    printf "%s\n" "{\"data\":{\"repository\":{\"pullRequest\":{\"isDraft\":false,\"headRefName\":\"topic\",\"headRefOid\":\"1111111111111111111111111111111111111111\",\"baseRefName\":\"main\",\"baseRef\":{\"target\":{\"oid\":\"2222222222222222222222222222222222222222\"}}}}}}"
  '

  while IFS='|' read -r failure code reason; do
    run env FAILURE="$failure" REAL_GIT="$real_git" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo \
      LOOP_IDENTITY='["owner","repo",1,null]' LOOP_RESERVATION='' \
      PR_NUMBER=1 LOOP_ITERATION=1 FINAL_COMMENTS='{}' COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
    [[ "$status" -eq "$code" && -z "$output" && "$(cat "$diagnostic")" == "$reason" ]]
  done <<'EOF'
local|17|local head unavailable
remote|1|pr_refs: remote head unavailable
directory|19|loop Git directory unavailable
empty|1|pr_refs: could not verify current PR metadata ('data')
EOF
}

@test "command extraction keeps the first UTF-8 Bash fence under the C locale" {
  local fixture="${BATS_TEST_TMPDIR}/recipe.md"
  cat >"$fixture" <<'EOF'
## Recipe

```bash
printf '%s\n' 'café'
```

### Example

```bash
exit 99
```
EOF
  export LC_ALL=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0
  run read_markdown_bash "$fixture" "## Recipe"
  [[ "$status" -eq 0 && "$output" == "printf '%s\n' 'café'" ]]
}

@test "synthesis preserves jq errors with and without partial output" {
  local recipe file heading diagnostic="${BATS_TEST_TMPDIR}/synthesis.err"
  local valid='{"history":[],"suggestion_promotion_threshold":0,"adversary_promotion":false,"adversary_solo_promotion":false}'
  local prefix jq_status
  make_tmp_repo
  mkdir -p .git/pr-loop
  while IFS='|' read -r file heading; do
    recipe=$(read_markdown_bash "${REPO_ROOT}/docs/$file" "$heading")
    for prefix in '' "$valid"; do
      printf '%s\n' "$prefix" '{broken' >.git/pr-loop/state.json
      # jq versions return different nonzero codes for malformed input.
      run jq -e . .git/pr-loop/state.json
      jq_status="$status"
      [[ "$jq_status" -ne 0 && "$output" == *"parse error"* ]]
      run env SKILL_ROOT="$REPO_ROOT" findings='[]' panel_addressed='[]' panel_findings='[]' \
        adversary_findings='[]' demoted='[]' head_sha=HEAD SYNTHESIS_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
      [[ "$status" -eq "$jq_status" && -z "$output" ]]
      grep -Fq "parse error" "$diagnostic"
    done
  done <<'EOF'
synthesis.md|## Promotion paths
adversary.md|## §4d.0.5 Re-synthesize after adversary
EOF
}

@test "comment and promotion recipes preserve a failed Git directory lookup" {
  local recipe file heading diagnostic="${BATS_TEST_TMPDIR}/synthesis.err"
  stub_cmd git 'echo "loop Git directory unavailable" >&2; exit 19'
  while IFS='|' read -r file heading; do
    recipe=$(read_markdown_bash "${REPO_ROOT}/docs/$file" "$heading")
    run env SKILL_ROOT="$REPO_ROOT" findings='[]' panel_addressed='[]' panel_findings='[]' \
      adversary_findings='[]' demoted='[]' COMMENT_DIAGNOSTIC="$diagnostic" SYNTHESIS_DIAGNOSTIC="$diagnostic" CHECK_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
    [[ "$status" -eq 19 && -z "$output" && "$(cat "$diagnostic")" == "loop Git directory unavailable" ]]
  done <<'EOF'
synthesis.md|## Promotion paths
adversary.md|## §4d.0.5 Re-synthesize after adversary
comment-handling.md|## entry decision and reviewed baseline
comment-handling.md|## disposition and reply
comment-handling.md|## atomic append
comment-handling.md|## fetch envelope
exit-conditions.md|## Calling it
EOF
}

@test "comment recipes preserve a failed request build without calling the state helper" {
  local recipe heading diagnostic="${BATS_TEST_TMPDIR}/comment.err" called="${BATS_TEST_TMPDIR}/checker-called"
  local recipe_python
  recipe_python=$(command -v python3)
  make_tmp_repo
  stub_cmd jq 'echo "jq request build failed" >&2; exit 23'
  stub_cmd gh '
    [[ "$1" == --version ]] && { echo "gh version 2.50.0"; exit 0; }
    printf "%s\n" "{\"data\":{\"repository\":{\"pullRequest\":{\"isDraft\":false,\"headRefName\":\"topic\",\"headRefOid\":\"1111111111111111111111111111111111111111\",\"baseRefName\":\"main\",\"baseRef\":{\"target\":{\"oid\":\"2222222222222222222222222222222222222222\"}}}}}}"
  '
  stub_cmd python3 '
    case "$1" in
      */check_exit_conditions.py|*/pr_loop_state.py)
        : >"$HANDLER_CALLED"
        exit 2
        ;;
    esac
    exec "$RECIPE_PYTHON" "$@"
  '
  export RECIPE_PYTHON="$recipe_python"
  while IFS= read -r heading; do
    recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "$heading")
    run env SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 LOOP_ITERATION=1 \
      HUMAN_COMMENTS='{}' ENTRY='{}' COMMENT_UPDATES='[]' FINAL_COMMENTS='{}' HANDLER_CALLED="$called" \
      COMMENT_DIAGNOSTIC="$diagnostic" COMPLETION_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
    [[ "$status" -eq 23 && -z "$output" && ! -e "$called" ]]
    [[ "$(cat "$diagnostic")" == 'jq request build failed' ]]
  done <<'EOF'
## entry decision and reviewed baseline
## disposition and reply
## atomic append
## SUCCESS gate (§4d.1)
EOF
}

@test "the comment fetch recipe captures local setup failures before using an envelope" {
  local recipe git_path jq_path bash_path bin="${BATS_TEST_TMPDIR}/bin" diagnostic="${BATS_TEST_TMPDIR}/comments.err"
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## fetch envelope")
  git_path=$(command -v git)
  jq_path=$(command -v jq)
  bash_path=$(command -v bash)
  make_tmp_repo
  mkdir -p "$bin" .git/pr-loop
  ln -s "$git_path" "$bin/git"
  ln -s "$jq_path" "$bin/jq"
  ln -s "$bash_path" "$bin/bash"
  run env PATH="$bin" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 \
    COMMENT_DIAGNOSTIC="$diagnostic" "$bash_path" -c "$recipe"
  [[ "$status" -eq 2 && -z "$output" ]]
  grep -Fq "Could not open file" "$diagnostic"
  printf '%s\n' '{"pr_author":"owner"}' >.git/pr-loop/state.json
  run env PATH="$bin" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 \
    COMMENT_DIAGNOSTIC="$diagnostic" "$bash_path" -c "$recipe"
  [[ "$status" -eq 7 && -z "$output" ]]
  grep -Fq "gh CLI not installed" "$diagnostic"
  ln -s "$(command -v date)" "$bin/date"
  cat >"$bin/gh" <<'EOF'
#!/bin/bash
echo "unexpected GitHub call" >&2
exit 100
EOF
  cat >"$bin/mktemp" <<'EOF'
#!/bin/bash
echo "scratch file unavailable" >&2
exit 23
EOF
  chmod u+x "$bin/gh" "$bin/mktemp"
  run env PATH="$bin" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 \
    COMMENT_DIAGNOSTIC="$diagnostic" "$bash_path" -c "$recipe"
  [[ "$status" -eq 23 && -z "$output" && "$(cat "$diagnostic")" == "scratch file unavailable" ]]
}

@test "the comment fetch recipe surfaces diagnostics from a successful fetch" {
  bats_require_minimum_version 1.5.0
  local recipe skill_dir="$BATS_TEST_TMPDIR/skill" diagnostic="$BATS_TEST_TMPDIR/comments.err"
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## fetch envelope")
  make_tmp_repo
  mkdir -p "$skill_dir/scripts" .git/pr-loop
  printf '%s\n' '{"pr_author":"owner"}' > .git/pr-loop/state.json
  cat > "$skill_dir/scripts/fetch_pr_comments.sh" <<'EOF'
printf '%s\n' '{"fetch_error":null}'
printf '%s\n' 'fixture identity unavailable' >&2
EOF
  run --separate-stderr env SKILL_ROOT="$skill_dir" OWNER=owner REPO=repo PR_NUMBER=1 \
    COMMENT_DIAGNOSTIC="$diagnostic" bash -c "$recipe"
  [[ "$status" -eq 0 && -z "$output" && "$stderr" == "fixture identity unavailable" ]]
}

@test "the documented dry-run scope split routes through the terminal helper" {
  local summary step5
  summary=$(_summary_section "Terminal metric write (mandatory)")
  grep -Fq 'helper before returning, including for a dry-run scope split.' <<<"$summary"
  step5=$(_cached_section SKILL.md "### Step 3.5: PR-scope check (optional)")
  grep -Fq 'When the agent recommends a split, the user can **abort** and route `SCOPE_SPLIT_RECOMMENDED` to Step 5' <<<"$step5"
}

@test "dry-run reports in session rather than printing a setup-error message" {
  # SETUP_ERROR and DRY_RUN_COMPLETE share the no-comment path but not the
  # output: grouping them under "print a stderr message" loses the findings.
  ! grep -qF 'do not** post a PR comment — print a stderr message and return.' \
    "${REPO_ROOT}/SKILL.md"
  grep -qF 'reports the synthesized partitions in the session' "${REPO_ROOT}/SKILL.md"
}

@test "dry-run records its findings via the 4i no-commit path" {
  grep -qF 'invoke §4i on its no-commit path' "${REPO_ROOT}/SKILL.md"
  grep -qF 'synthesized `findings` are recorded (not `[]`)' "${REPO_ROOT}/SKILL.md"
}

@test "step5 routing covers the all-skipped CI case, not just no-checks" {
  make_tmp_repo
  mkdir -p .git/pr-loop
  local recipe snapshot="${BATS_TEST_TMPDIR}/ci.json"
  recipe=$(read_markdown_bash "$SUMMARY_DOC" "## Template: ready to merge (internal status SUCCESS)")
  printf '%s\n' '[{"bucket":"pass"}]' >.git/pr-loop/last_ci_status.json
  printf '%s\n' '[{"bucket":"skipping"}]' >"$snapshot"
  CI_SNAPSHOT="$snapshot" run bash -c "$recipe"
  [[ "$status" -eq 0 && "$output" == "all ci checks were skipped." ]]

  printf '%s\n' '[{"bucket":"skipping"},{"bucket":"pass"}]' >"$snapshot"
  CI_SNAPSHOT="$snapshot" run bash -c "$recipe"
  [[ "$status" -eq 0 && "$output" == "ci is green." ]]

  : >"$snapshot"
  CI_SNAPSHOT="$snapshot" run bash -c "$recipe"
  [[ "$status" -ne 0 && "$output" == *"invalid CI snapshot"* ]]
}

@test "the commit step requires validation of the final addressed array" {
  local section
  section=$(sed -n '/^#### 4g\. Commit$/,/^#### 4h\. Push$/p' "${REPO_ROOT}/SKILL.md")
  [[ "$section" == *'Validate the final `addressed` array before committing'*'templates/commit_message.md'* ]]
  grep -Fq 'python3 "$SKILL_ROOT/scripts/pr_loop_state.py" validate-addressed' "${REPO_ROOT}/templates/commit_message.md"
}

@test "the no-commit approval rule requires recording decline notes" {
  # later panels read decline notes through loop_history; an approval entry that
  # drops them lets a declined finding come back if feedback reopens the panel.
  grep -F -- '- On the §4d.1 SUCCESS path' "${REPO_ROOT}/SKILL.md" | grep -qF 'plus any `addressed` decline notes; omit `addressed` only when it is empty'
}

@test "iteration summary lines read each iteration's merged result from history" {
  # an approval entry recorded as `findings: []`, or a bullet with no source rule,
  # let a host print "no findings" over an open adversary suggestion.
  grep -qF 'Record this iteration'"'"'s merged `findings` and `deferred` as on other paths' "${REPO_ROOT}/SKILL.md"
  grep -qF 'Each iteration bullet describes that iteration'"'"'s merged review result from its `history[]` entry' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'including out-of-scope findings whatever their severity' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'Count an in-scope finding as a blocker when its severity is `blocker` or `addressed[]` holds its promotion record' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'State the blocker count separately from the other findings' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'say it had no blockers and that its non-blocking result was not recorded.' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'Write "no findings" only when the iteration'"'"'s complete result is known to be empty.' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF '<blockers found and how each was addressed; other findings by severity>' \
    "${REPO_ROOT}/templates/summary_ready.md"
}

@test "the forced counter recipe works without a saved Git directory" {
  make_tmp_repo
  mkdir -p .git/pr-loop
  printf '%s\n' '{"owner":"o","repo":"r","pr_number":9,"loop_id":"selected","iteration":1,"history":[{"iteration":1,"head_sha_before":"base","head_sha_after":"reviewed","findings":[]}]}' > .git/pr-loop/state.json
  local recipe
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/adversary.md" "## Forced-path counter")

  cp .git/pr-loop/state.json initial-state.json
  run env -u LOOP_GIT_DIR LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=0 SKILL_ROOT="$REPO_ROOT" bash -c "$recipe"
  [[ "$status" -eq 15 ]]
  cmp initial-state.json .git/pr-loop/state.json
  run env -u LOOP_GIT_DIR LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=1 SKILL_ROOT="$REPO_ROOT" bash -c "$recipe"
  [[ "$status" -eq 0 && -z "$output" ]]
  jq -e '.shallow_adversary_runs == 1' .git/pr-loop/state.json

  local cap
  cap=$(jq -r '.properties.shallow_adversary_runs.maximum' "${REPO_ROOT}/templates/state.schema.json")
  jq --argjson before "$((cap - 1))" '.shallow_adversary_runs = $before' .git/pr-loop/state.json > state-before-cap.json
  cp state-before-cap.json .git/pr-loop/state.json
  run env -u LOOP_GIT_DIR LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=1 SKILL_ROOT="$REPO_ROOT" bash -c "$recipe"
  [[ "$status" -eq 0 ]]
  jq -e --argjson cap "$cap" '.shallow_adversary_runs == $cap' .git/pr-loop/state.json
  cp .git/pr-loop/state.json state-at-cap.json
  run env -u LOOP_GIT_DIR LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=1 SKILL_ROOT="$REPO_ROOT" bash -c "$recipe"
  [[ "$status" -eq 2 && "$output" == *"cannot increment shallow_adversary_runs"* ]]
  cmp state-at-cap.json .git/pr-loop/state.json
}

@test "entry and panel history refuse a superseded iteration" {
  make_tmp_repo
  mkdir -p .git/pr-loop
  printf '%s\n' '{"owner":"o","repo":"r","pr_number":9,"loop_id":"selected","iteration":2,"max_iterations":2,"history":[{"iteration":1,"head_sha_before":"base","head_sha_after":"earlier","findings":[],"addressed":["first decision"]},{"iteration":2,"head_sha_before":"earlier","head_sha_after":"later","findings":[]}]}' \
    > .git/pr-loop/state.json
  local recipe
  recipe=$(read_markdown_bash "${REPO_ROOT}/SKILL.md" "### Step 4: Iteration loop")
  LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=0 SKILL_ROOT="$REPO_ROOT" run bash -c "$recipe"
  [[ "$status" -eq 15 && "$output" == *"selected loop advanced"* ]]

  LOOP_IDENTITY='["o","r",9,"selected"]' run python3 "${SCRIPTS}/pr_loop_state.py" panel-history \
    --state .git/pr-loop/state.json --selected-iteration 0
  [[ "$status" -eq 15 && "$output" == *"selected loop advanced"* ]]

  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## entry decision and reviewed baseline")
  LOOP_IDENTITY='["o","r",9,"selected"]' LOOP_ITERATION=0 SKILL_ROOT="$REPO_ROOT" \
    COMMENT_DIAGNOSTIC="${BATS_TEST_TMPDIR}/comments.err" HUMAN_COMMENTS='{"fetch_error":null,"issue_comments":[],"review_comments":[],"reviews":[],"review_threads":[]}' \
    run bash -c "$recipe"
  [[ "$status" -eq 15 ]]
  grep -qF 'selected loop advanced' "${BATS_TEST_TMPDIR}/comments.err"

  LOOP_IDENTITY='["o","r",9,"selected"]' run python3 "${SCRIPTS}/pr_loop_state.py" panel-history \
    --state .git/pr-loop/state.json --selected-iteration 2
  [[ "$status" -eq 0 ]]
  jq -e '.previous_entry.head_sha_after == "later" and
    .loop_history.notes == [{"iteration":1,"note":"first decision"}]' <<<"$output"
}

@test "the summary finding recipe consumes the retained snapshot" {
  make_tmp_repo
  mkdir -p .git/pr-loop
  local state=.git/pr-loop/state.json
  cat >"$state" <<'JSON'
{"owner":"o","repo":"r","pr_number":9,"loop_id":"selected","iteration":1,"dry_run":true,"history":[{"iteration":1,"findings_recorded":true,"findings":[{"reviewer":"tests","severity":"nit","scope":"in_scope","file":"src/x","line":1,"summary":"original finding"}]}]}
JSON
  local selection recipe snapshot="${BATS_TEST_TMPDIR}/summary-state.json"
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/resume.md" "## Loop identity")
  selection=$(env -u LOOP_IDENTITY SKILL_ROOT="$REPO_ROOT" OWNER=o REPO=r PR_NUMBER=9 bash -c "$recipe")
  jq -e '.identity == ["o","r",9,"selected"] and .iteration == 1' <<<"$selection"
  [[ "$(env -u LOOP_IDENTITY SKILL_ROOT="$REPO_ROOT" OWNER=o REPO=r PR_NUMBER=99 bash -c "$recipe")" == null ]]
  LOOP_IDENTITY=$(jq -c .identity <<<"$selection") python3 "${SCRIPTS}/pr_loop_state.py" select-loop \
    --state "$state" --owner o --repo r --pr-number 9 --iteration 1 | jq '.state' >"$snapshot"
  jq '.iteration = 2 | .history += [{iteration:2,findings:[]}]' "$snapshot" >"$state"
  LOOP_IDENTITY='["o","r",9,"selected"]' run python3 "${SCRIPTS}/pr_loop_state.py" select-loop \
    --state "$state" --owner o --repo r --pr-number 9 --iteration 1
  [[ "$status" -eq 15 && "$output" == *"selected loop advanced"* ]]
  jq '.loop_id = "replacement" | .dry_run = false | .history[0].findings[0].summary = "replacement finding"' "$snapshot" >"$state"

  recipe=$(read_markdown_bash "$SUMMARY_DOC" "## Carrying open suggestions and nits" | sed -n 's/^  | //p')
  run env SKILL_ROOT="$REPO_ROOT" SUMMARY_STATE="$snapshot" bash -c "$recipe" <<<'{"iteration":1}'
  [[ "$status" -eq 0 ]]
  jq -e '.nits | map(.summary) == ["original finding"]' <<<"$output"
  jq -e '.dry_run == true' "$snapshot"
}
