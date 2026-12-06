#!/usr/bin/env bats

load test_helper

setup() {
  make_tmp_repo
  mkdir -p .git/pr-loop
  export LOOP_ITERATION=0
  export LOOP_IDENTITY='["o","r",9,null]'
}

@test "review incomplete records a completed non-success run" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"status":"running","history":[]}
EOF
  TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  jq -es 'length == 1 and .[0].status == "review_incomplete"' .git/pr-loop/state.json
  jq -e '.completed_at | fromdateiso8601' .git/pr-loop/state.json
  jq -es 'length == 1 and .[0].terminal_status == "REVIEW_INCOMPLETE"' .git/pr-loop/metrics.jsonl
  jq -e '.properties.status.enum | index("review_incomplete") != null' "${REPO_ROOT}/templates/state.schema.json"
}

@test "write_terminal_metric emits expected rollup shape" {
  cat > .git/pr-loop/state.json <<'EOF'
{
  "owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":2,
  "loop_started_at":"2026-05-16T12:00:00Z",
  "history":[
    {"findings":[{"severity":"blocker","scope":"in_scope","summary":"s","file":"a","line":1,"detail":"d"}],"addressed":["legacy note",{"promotion_reason":"multi_source"}],"deferred":["legacy deferral",{"promotion_reason":"evidence_verification_failed"}]},
    {"findings":[{"severity":"suggestion","scope":"in_scope","summary":"s2","file":"b","line":2,"detail":"d"}],"addressed":[],"deferred":[]}
  ]
}
EOF
  LOOP_ITERATION=2 TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]

  local line
  line=$(tail -1 .git/pr-loop/metrics.jsonl)
  [[ "$(jq -r .kind                 <<<"$line")" == "terminal" ]]
  [[ "$(jq -r .terminal_status      <<<"$line")" == "REVIEW_INCOMPLETE" ]]
  [[ "$(jq -r .iterations_completed <<<"$line")" == "2" ]]
  [[ "$(jq -r .totals.blockers      <<<"$line")" == "1" ]]
  [[ "$(jq -r .totals.suggestions   <<<"$line")" == "1" ]]
  [[ "$(jq -r .pr                   <<<"$line")" == "o/r#9" ]]
  jq -e '.totals.promoted_multi_source == 1 and .totals.evidence_verification_failed == 1' <<<"$line"
  # wall_clock_seconds must be a non-negative int when loop_started_at is set
  local wall
  wall=$(jq -r .wall_clock_seconds <<<"$line")
  [[ "$wall" -ge 0 ]]
}

@test "write_terminal_metric marks state.json completed with the lowercase terminal status" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":1,"status":"running","history":[]}
EOF
  LOOP_ITERATION=1 TERMINAL_STATUS=SETUP_ERROR run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r .status .git/pr-loop/state.json)" == "setup_error" ]]
  [[ "$(jq -r .completed_at .git/pr-loop/state.json)" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]
  [[ "$(jq -r .iteration .git/pr-loop/state.json)" == "1" ]]
}

@test "write_terminal_metric records failed runs without the schema" {
  copy_skill_tree
  mv "${BATS_TEST_TMPDIR}/skill/templates/state.schema.json" "${BATS_TEST_TMPDIR}/disabled-schema.json"
  # the recorded branch and head differ from this checkout, so an EXTERNAL_PUSH still holds.
  cat > "${BATS_TEST_TMPDIR}/initial-state.json" <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"status":"running","history":[],"head_branch":"topic","initial_head_sha":"0000000000000000000000000000000000000000"}
EOF
  local body="${BATS_TEST_TMPDIR}/summary.md"
  printf '%s\n' '<!-- pr-review-loop-summary -->' 'stopped' > "$body"
  stub_cmd gh '
    case "$2" in
      user) printf "%s\n" "{\"login\":\"owner\"}" ;;
      repos/o/r/issues/9/comments)
        printf "%s\n" "[{\"id\":1,\"body\":\"<!-- pr-review-loop-summary -->\\nstopped\\n\",\"user\":{\"login\":\"owner\"}}]"
        ;;
      graphql)
        echo read >>"${BATS_TEST_TMPDIR}/pr-reads"
        printf "%s\n" "{\"data\":{\"repository\":{\"pullRequest\":{\"isDraft\":false,\"headRefName\":\"topic\",\"baseRefName\":\"main\",\"headRefOid\":\"0000000000000000000000000000000000000000\",\"baseRefOid\":\"1111111111111111111111111111111111111111\"}}}}"
        ;;
      *) exit 99 ;;
    esac
  '
  local count=0
  for terminal in EXTERNAL_PUSH MAX_ITERATIONS SCOPE_SPLIT_RECOMMENDED SETUP_ERROR REVIEW_INCOMPLETE CI_STUCK NO_PROGRESS TESTS_REGRESSED; do
    local args=()
    if [[ "$terminal" == SCOPE_SPLIT_RECOMMENDED ]]; then
      jq '.pr_scope.user_decision = "abort"' "${BATS_TEST_TMPDIR}/initial-state.json" >.git/pr-loop/state.json
    else
      cp "${BATS_TEST_TMPDIR}/initial-state.json" .git/pr-loop/state.json
    fi
    if [[ "$terminal" != SETUP_ERROR && "$terminal" != REVIEW_INCOMPLETE ]]; then
      args=(--summary-body "$body" --summary-state .git/pr-loop/state.json)
    fi
    rm -f "${BATS_TEST_TMPDIR}/pr-reads"
    TERMINAL_STATUS="$terminal" run bash "${BATS_TEST_TMPDIR}/skill/scripts/write_terminal_metric.sh" "${args[@]}"
    [[ "$status" -eq 0 ]]
    if ((${#args[@]})); then
      [[ "$(cat "${BATS_TEST_TMPDIR}/pr-reads")" == read ]]
    fi
    jq -es --arg expected "$terminal" 'length == 1 and .[0].status == ($expected | ascii_downcase)' .git/pr-loop/state.json
    jq -e '.completed_at | fromdateiso8601' .git/pr-loop/state.json
    count=$((count + 1))
    jq -es --arg expected "$terminal" --argjson count "$count" 'length == $count and .[-1].terminal_status == $expected' .git/pr-loop/metrics.jsonl
  done
}

@test "write_terminal_metric records setup failures for malformed schemas" {
  copy_skill_tree
  local schema="${BATS_TEST_TMPDIR}/skill/templates/state.schema.json"
  cat > "${BATS_TEST_TMPDIR}/initial-state.json" <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"status":"running","history":[]}
EOF

  local count=0
  for filter in '.["$id"] = "https://[#"' '.properties.title.pattern = "a{18446744073709551616}"'; do
    jq "$filter" "${REPO_ROOT}/templates/state.schema.json" > "$schema"
    cp "${BATS_TEST_TMPDIR}/initial-state.json" .git/pr-loop/state.json
    TERMINAL_STATUS=SETUP_ERROR run bash "${BATS_TEST_TMPDIR}/skill/scripts/write_terminal_metric.sh"
    [[ "$status" -eq 0 ]]
    jq -es 'length == 1 and .[0].status == "setup_error"' .git/pr-loop/state.json
    count=$((count + 1))
    jq -es --argjson count "$count" 'length == $count and .[-1].terminal_status == "SETUP_ERROR"' .git/pr-loop/metrics.jsonl
    jq -e '.completed_at | fromdateiso8601' .git/pr-loop/state.json
  done
}

@test "write_terminal_metric rejects a misspelled status before marking state" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":1,"status":"running","history":[]}
EOF
  LOOP_ITERATION=1 TERMINAL_STATUS=SUCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"terminal status must be one of"* ]]
  [[ "$(jq -r .status .git/pr-loop/state.json)" == "running" ]]
  [[ -z "$(jq -r '.completed_at // empty' .git/pr-loop/state.json)" ]]
  [[ ! -f .git/pr-loop/metrics.jsonl ]]
}

@test "write_terminal_metric marks state.json completed even when the metric append fails" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":1,"status":"running","history":[]}
EOF
  mkdir .git/pr-loop/metrics.jsonl
  LOOP_ITERATION=1 TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -ne 0 ]]
  [[ "$(jq -r .status .git/pr-loop/state.json)" == "review_incomplete" ]]
  [[ -n "$(jq -r '.completed_at // empty' .git/pr-loop/state.json)" ]]
  [[ -z "$(find .git/pr-loop -name '.pr-loop-*' -print)" ]]
}

@test "write_terminal_metric emits wall -1 when loop_started_at missing" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"history":[]}
EOF
  TERMINAL_STATUS=SETUP_ERROR run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r .wall_clock_seconds < <(tail -1 .git/pr-loop/metrics.jsonl))" == "-1" ]]
}

@test "write_terminal_metric writes iterations_completed=0 when .iteration missing" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"history":[]}
EOF
  TERMINAL_STATUS=SETUP_ERROR run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r .iterations_completed < <(tail -1 .git/pr-loop/metrics.jsonl))" == "0" ]]
}

@test "write_terminal_metric exits 2 when TERMINAL_STATUS missing" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"history":[]}
EOF
  run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"TERMINAL_STATUS"* ]]
}

@test "write_terminal_metric exits 2 when .iteration is a JSON string" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":"2","history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *".iteration must be a non-negative integer"* ]]
}

@test "write_terminal_metric exits 2 when .iteration is a float" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":1.5,"history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *".iteration must be a non-negative integer"* ]]
}

@test "write_terminal_metric exits 2 when .iteration is a bool" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":true,"history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *".iteration must be a non-negative integer"* ]]
}

@test "write_terminal_metric treats explicit nulls like jq defaults" {
  cat > .git/pr-loop/state.json <<'EOF'
{
  "owner":"o",
  "repo":"r",
  "pr_number":9,
  "max_iterations":15,
  "iteration":0,
  "approvers_required":null,
  "pr_scope_mode":null,
  "max_new_loc":null,
  "suggestion_promotion_threshold":null,
  "adversary_promotion":null,
  "adversary_solo_promotion":null,
  "adversary_panel_visibility":null,
  "approvers_required_list":null,
  "history":[]
}
EOF
  TERMINAL_STATUS=SETUP_ERROR run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]

  local line
  line=$(tail -1 .git/pr-loop/metrics.jsonl)
  [[ "$(jq -r .panel_size <<<"$line")" == "0" ]]
  [[ "$(jq -r .knobs.approvers_required <<<"$line")" == "all" ]]
  [[ "$(jq -r .knobs.pr_scope <<<"$line")" == "auto" ]]
  [[ "$(jq -r .knobs.max_new_loc <<<"$line")" == "1000" ]]
  [[ "$(jq -r .knobs.suggestion_promotion_threshold <<<"$line")" == "2" ]]
  [[ "$(jq -r .knobs.adversary_promotion <<<"$line")" == "true" ]]
  [[ "$(jq -r .knobs.adversary_solo_promotion <<<"$line")" == "true" ]]
  [[ "$(jq -r .knobs.adversary_panel_visibility <<<"$line")" == "full" ]]
}

@test "write_terminal_metric exits 2 on malformed state json" {
  printf '{broken\n' > .git/pr-loop/state.json
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: failed to parse state.json"* ]]
}

@test "write_terminal_metric exits 2 on invalid utf-8 state json" {
  python3 - <<'PY'
from pathlib import Path
Path(".git/pr-loop/state.json").write_bytes(b'{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"history":[],"bad":"\xff"}')
PY
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: failed to parse state.json"* ]]
}

@test "write_terminal_metric preserves false boolean knobs" {
  cat > .git/pr-loop/state.json <<'EOF'
{
  "owner":"o",
  "repo":"r",
  "pr_number":9,
  "max_iterations":15,
  "iteration":0,
  "adversary_promotion":false,
  "adversary_solo_promotion":false,
  "history":[]
}
EOF
  TERMINAL_STATUS=SETUP_ERROR run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]

  local line
  line=$(tail -1 .git/pr-loop/metrics.jsonl)
  [[ "$(jq -r .knobs.adversary_promotion <<<"$line")" == "false" ]]
  [[ "$(jq -r .knobs.adversary_solo_promotion <<<"$line")" == "false" ]]
}

@test "write_terminal_metric exits 2 when required pr identity is missing" {
  cat > .git/pr-loop/state.json <<'EOF'
{"repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: state.json missing required field 'owner'"* ]]
}

@test "write_terminal_metric exits 2 on invalid loop_started_at" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"loop_started_at":"not-a-date","history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: loop_started_at must be an ISO 8601 timestamp"* ]]
}

@test "write_terminal_metric exits 2 on timezone-less loop_started_at" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"loop_started_at":"2026-05-20T02:04:14","history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: loop_started_at must include a timezone offset or Z suffix"* ]]
}

@test "write_terminal_metric exits 2 on wrong nested state types" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"history":{}}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: state.json field 'history' must be a present list"* ]]
}

@test "write_terminal_metric exits 2 when history is missing" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: state.json field 'history' must be a present list"* ]]
}

@test "write_terminal_metric exits 2 on bad approvers_required_list type" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"approvers_required_list":{},"history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: state.json field 'approvers_required_list' must be a list"* ]]
}

@test "write_terminal_metric exits 2 when loop_started_at is non-string" {
  cat > .git/pr-loop/state.json <<'EOF'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"loop_started_at":123,"history":[]}
EOF
  TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"write_terminal_metric: loop_started_at must be a string when present"* ]]
}

@test "a stale invocation cannot write to a replacement loop or append its metrics" {
  local state=.git/pr-loop/state.json
  local metrics=.git/pr-loop/metrics.jsonl
  local old='["o","r",9,"old"]' current='["o","r",9,"replacement"]'
  cat > "$state" <<'JSON'
{"owner":"o","repo":"r","pr_number":9,"loop_id":"replacement","max_iterations":15,"iteration":1,"status":"running","history":[{"ci_status":"success"}]}
JSON
  cp "$state" "${BATS_TEST_TMPDIR}/expected"
  printf '%s\n' '{"kind":"terminal","pr":"o/r#9","terminal_status":"NO_PROGRESS"}' > "$metrics"

  LOOP_IDENTITY="$old" LOOP_ITERATION=1 TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  LOOP_IDENTITY="$old" ITERATION=1 run bash "${SCRIPTS}/write_iteration_metric.sh"
  [[ "$status" -eq 0 ]]
  LOOP_IDENTITY="$old" LOOP_ITERATION=1 run python3 "${SCRIPTS}/pr_loop_state.py" increment-forced-adversary --state "$state"
  [[ "$status" -eq 15 && "$output" == *"no longer the matching unfinished loop"* ]]
  cmp "$state" "${BATS_TEST_TMPDIR}/expected"
  jq -se 'length == 1 and .[0].terminal_status == "NO_PROGRESS"' "$metrics"

  LOOP_IDENTITY="$current" ITERATION=1 run bash "${SCRIPTS}/write_iteration_metric.sh"
  [[ "$status" -eq 0 ]]
  LOOP_IDENTITY="$current" LOOP_ITERATION=1 run python3 "${SCRIPTS}/pr_loop_state.py" increment-forced-adversary --state "$state"
  [[ "$status" -eq 0 ]]
  for attempt in 1 2; do
    LOOP_IDENTITY="$current" LOOP_ITERATION=1 TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
    [[ "$status" -eq 0 ]]
  done
  jq -e '.status == "review_incomplete" and has("completed_at") and .shallow_adversary_runs == 1' "$state"
  jq -se '[.[] | select(.kind == "terminal") | .terminal_status] == ["NO_PROGRESS", "REVIEW_INCOMPLETE"] and [.[] | select(.kind == "iteration") | .iteration] == [1]' "$metrics"
}

@test "a non-finite metric is rejected after recording completion" {
  cat > .git/pr-loop/state.json <<'JSON'
{"owner":"o","repo":"r","pr_number":9,"max_iterations":NaN,"iteration":0,"status":"running","history":[]}
JSON

  TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 2 && "$output" == *"record is not valid JSON"* ]]
  [[ ! -e .git/pr-loop/metrics.jsonl ]]
  jq -e '.status == "review_incomplete" and has("completed_at")' .git/pr-loop/state.json
}

@test "a delayed success cannot complete a newer failed review in the same loop" {
  local state=.git/pr-loop/state.json
  cat > "$state" <<'JSON'
{"owner":"o","repo":"r","pr_number":9,"iteration":2,"status":"running","history":[{},{"reviewer_errors":[{"reviewer":"tests","error":"timed out"}]}]}
JSON
  cp "$state" "${BATS_TEST_TMPDIR}/expected"
  LOOP_ITERATION=1 TERMINAL_STATUS=SUCCESS run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  cmp "$state" "${BATS_TEST_TMPDIR}/expected"
  [[ ! -e .git/pr-loop/metrics.jsonl ]]

  LOOP_ITERATION=2 TERMINAL_STATUS=REVIEW_INCOMPLETE run bash "${SCRIPTS}/write_terminal_metric.sh"
  [[ "$status" -eq 0 ]]
  jq -e '.status == "review_incomplete" and has("completed_at")' "$state"
  jq -se 'length == 1 and .[0].terminal_status == "REVIEW_INCOMPLETE" and .[0].iterations_completed == 2' .git/pr-loop/metrics.jsonl
}
