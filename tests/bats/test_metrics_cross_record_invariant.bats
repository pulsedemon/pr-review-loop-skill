#!/usr/bin/env bats
# scenario 21's cross-record invariant, run through both metric writers: the
# Step 5 terminal totals equal the sum of the §4i iteration counters.

load test_helper

METRICS=.git/pr-loop/metrics.jsonl

# appends one history entry and advances .iteration as append-history does, so
# write_iteration_metric.sh reads that entry as history[-1].
append_entry() {
  jq --argjson e "$1" '.history += [$e] | .iteration = (.history | length)' \
    .git/pr-loop/state.json >.git/pr-loop/state.next
  mv .git/pr-loop/state.next .git/pr-loop/state.json
}

setup() {
  make_tmp_repo
  mkdir -p .git/pr-loop
  echo '{"owner":"o","repo":"r","pr_number":9,"max_iterations":15,"iteration":0,"status":"running","history":[]}' \
    >.git/pr-loop/state.json
  export LOOP_IDENTITY='["o","r",9,null]'

  append_entry '{
    "addressed": [{"promotion_reason":"multi_source"},{"promotion_reason":"multi_source"},{"promotion_reason":"adversary_endorsed"}],
    "deferred": [{"promotion_reason":"evidence_verification_failed"}]
  }'
  ITERATION=1 bash "${SCRIPTS}/write_iteration_metric.sh"
  append_entry '{
    "addressed": [{"promotion_reason":"multi_source"},{"promotion_reason":"evidence_gated_solo_adversary"},{"promotion_reason":"evidence_gated_solo_adversary"}],
    "deferred": [{"promotion_reason":"evidence_verification_failed"},{"promotion_reason":"evidence_verification_failed"},{"promotion_reason":"evidence_verification_failed"}]
  }'
  ITERATION=2 bash "${SCRIPTS}/write_iteration_metric.sh"
  # SUCCESS needs a summary body; REVIEW_INCOMPLETE computes the same totals.
  LOOP_ITERATION=2 TERMINAL_STATUS=REVIEW_INCOMPLETE bash "${SCRIPTS}/write_terminal_metric.sh"
}

# both sides must equal $3, so a field missing from both records cannot pass as
# null == null.
assert_pair() {
  local terminal_key="$1" iter_path="$2" expected="$3"
  local term iter_sum
  term=$(jq -s "map(select(.kind == \"terminal\")) | last | .totals.${terminal_key}" "$METRICS")
  iter_sum=$(jq -s "map(select(.kind == \"iteration\") | .${iter_path}) | add" "$METRICS")
  [[ "$term" == "$expected" && "$iter_sum" == "$expected" ]] || {
    echo "totals.${terminal_key}=${term}, sum(${iter_path})=${iter_sum}, expected ${expected}" >&2
    return 1
  }
}

@test "totals.promoted_multi_source == sum(promoted.multi_source)" {
  assert_pair promoted_multi_source promoted.multi_source 3
}

@test "totals.promoted_adversary_endorsed == sum(promoted.adversary_endorsed)" {
  assert_pair promoted_adversary_endorsed promoted.adversary_endorsed 1
}

@test "totals.promoted_evidence_gated_solo_adversary == sum(promoted.evidence_gated_solo_adversary)" {
  assert_pair promoted_evidence_gated_solo_adversary promoted.evidence_gated_solo_adversary 2
}

@test "totals.evidence_verification_failed == sum(failed.evidence_verification)" {
  assert_pair evidence_verification_failed failed.evidence_verification 4
}

@test "divergent terminal totals are caught" {
  jq -c 'if .kind == "terminal" then .totals.promoted_multi_source = 99 else . end' \
    "$METRICS" >"${METRICS}.next"
  mv "${METRICS}.next" "$METRICS"
  run assert_pair promoted_multi_source promoted.multi_source 3
  [ "$status" -ne 0 ]
}
