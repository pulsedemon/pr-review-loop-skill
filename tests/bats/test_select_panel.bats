#!/usr/bin/env bats

load test_helper

select_panel() {
  echo "$1" | python3 "${SCRIPTS}/select_panel.py"
}

PANEL='["correctness","tests","security","performance","readability","yagni","requirements","comments","error_handling","type_design","blind_spots"]'

@test "iteration 1 runs the full panel regardless of inputs" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:1, delta_gate:true, delta_gate_min_candidates:4, prev_history:null, gate_results:[]}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "full" ]
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 11 ]
  [ "$(jq -r '.skipped | length' <<<"$out")" -eq 0 ]
}

@test "delta_gate=false runs the full panel on iteration 5" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:5, delta_gate:false, delta_gate_min_candidates:4,
      prev_history:{findings:[]}, gate_results:[]}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "full" ]
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 11 ]
}

@test "non-JSON stdin exits 2" {
  run bash -c "echo 'nope' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "missing required key exits 2" {
  run bash -c "echo '{\"iteration\":1}' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "valid-JSON non-object stdin exits 2" {
  run bash -c "echo '[1,2]' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "empty panel exits 2" {
  local input
  input=$(jq -nc \
    '{panel:[], iteration:1, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "non-array panel exits 2" {
  local input
  input=$(jq -nc \
    '{panel:"correctness", iteration:1, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "panel with duplicate persona names exits 2" {
  local input
  input=$(jq -nc \
    '{panel:["correctness","tests","correctness"], iteration:1, delta_gate:true,
      delta_gate_min_candidates:4, prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "panel with non-string entry exits 2" {
  local input
  input=$(jq -nc \
    '{panel:["correctness", {"name":"tests"}], iteration:1, delta_gate:true,
      delta_gate_min_candidates:4, prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "non-integer iteration exits 2" {
  local input
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:"5", delta_gate:true, delta_gate_min_candidates:4,
      prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "non-boolean delta_gate exits 2" {
  local input
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:5, delta_gate:"false", delta_gate_min_candidates:4,
      prev_history:{findings:[]}, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "non-integer delta_gate_min_candidates exits 2" {
  local input
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:5, delta_gate:true, delta_gate_min_candidates:"4",
      prev_history:{findings:[]}, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "boolean iteration exits 2 (bool is not an integer)" {
  # bool is an int subclass: a bare isinstance(_, int) check would accept
  # `true`/`false`. This guards the explicit bool-rejection clause.
  local input
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:true, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:null, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "boolean delta_gate_min_candidates exits 2 (bool is not an integer)" {
  # Same bool-as-int-subclass guard, for delta_gate_min_candidates.
  local input
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:5, delta_gate:true, delta_gate_min_candidates:false,
      prev_history:{findings:[]}, gate_results:[]}')
  run bash -c "echo '$input' | python3 '${SCRIPTS}/select_panel.py'"
  [ "$status" -eq 2 ]
}

@test "missing prev_history fails open to full panel on gated iterations" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4, gate_results:[]}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "full" ]
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 11 ]
  [ "$(jq -r '.skipped | length' <<<"$out")" -eq 0 ]
}

@test "non-dict prev_history fails open to full panel on gated iterations" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:"broken", gate_results:[]}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "full" ]
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 11 ]
  [ "$(jq -r '.skipped | length' <<<"$out")" -eq 0 ]
}

# A history entry whose findings include a blocker raised by `security`.
# Findings use the singular `reviewer` field, the shape templates/state.schema.json
# requires for a persisted history[].findings entry.
PREV_WITH_BLOCKER='{"findings":[
  {"reviewer":"security","severity":"blocker","scope":"in_scope","file":"a.py","line":1,"summary":"sql injection"},
  {"reviewer":"readability","severity":"suggestion","scope":"in_scope","file":"b.py","line":2,"summary":"rename"}
]}'

@test "open-blocker persona is always in ran, even with no gate result" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$PREV_WITH_BLOCKER" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:$h, gate_results:[]}')
  out=$(select_panel "$input")
  jq -e '.ran | index("security")' <<<"$out"
  jq -e '.open_blocker_carryover | index("security")' <<<"$out"
  [ "$(jq -r '.gate_fail_open | length' <<<"$out")" -eq 10 ]
}

@test "open-blocker carryover reads source_reviewers on a promoted/merged finding" {
  # A finding promoted via adversary/multi-source merge carries source_reviewers
  # instead of (or alongside) a singular reviewer. Carryover must honor it too.
  local prev input out
  prev='{"findings":[
    {"severity":"blocker","scope":"in_scope","file":"a.py","line":1,"summary":"promoted",
     "source_reviewers":["error_handling","adversary"]}
  ]}'
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$prev" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:99,
      prev_history:$h, gate_results:[]}')
  out=$(select_panel "$input")
  # error_handling is a panel persona and must carry over; adversary is not in
  # the panel, so it is correctly absent from the carryover.
  jq -e '.open_blocker_carryover | index("error_handling")' <<<"$out"
  [ "$(jq -r '.open_blocker_carryover | index("adversary")' <<<"$out")" = "null" ]
}

@test "a suggestion does NOT make its persona open-blocker" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$PREV_WITH_BLOCKER" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:99,
      prev_history:$h, gate_results:[]}')
  out=$(select_panel "$input")
  # min_candidates 99 forces the gate to be skipped; below the cap every
  # candidate runs. The assertion checks open_blocker_carryover, not ran:
  # readability raised only a suggestion, so it must not be carried over.
  [ "$(jq -r '.open_blocker_carryover | index("readability")' <<<"$out")" = "null" ]
}

# Gate results marking every persona except `correctness` irrelevant, so only
# carryover can put another persona in `ran`.
only_correctness_relevant() {
  jq -nc --argjson p "$PANEL" \
    '[$p[] | select(. != "correctness") | {reviewer:., relevant:false, reason:"no relevant changes"}]'
}

@test "a deferred out-of-scope blocker does not force its persona to rerun" {
  local prev input out
  prev='{"findings":[
    {"reviewer":"correctness","severity":"blocker","scope":"in_scope","file":"a.py","line":1,"summary":"lost update"},
    {"reviewer":"security","severity":"blocker","scope":"out_of_scope","file":"b.py","line":2,"summary":"token in logs"}
  ]}'
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$prev" --argjson g "$(only_correctness_relevant)" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:$h, gate_results:$g}')
  out=$(select_panel "$input")
  [ "$(jq -c '.open_blocker_carryover' <<<"$out")" = '["correctness"]' ]
  [ "$(jq -c '.ran' <<<"$out")" = '["correctness"]' ]
  jq -e '.skipped | index("security")' <<<"$out"
}

@test "an out-of-scope finding sharing a promoted key does not carry its persona over" {
  # §4d.0.5 keeps a scope disagreement as two findings with one key. Only the
  # in-scope one was promoted.
  local prev input out
  prev='{"findings":[
    {"reviewer":"correctness","severity":"suggestion","scope":"in_scope","file":"c.py","line":7,"summary":"retry never backs off"},
    {"reviewer":"security","severity":"suggestion","scope":"out_of_scope","file":"c.py","line":7,"summary":"retry never backs off"}
  ],"addressed":[
    {"file":"c.py","line":7,"summary":"retry never backs off","promoted_from":"suggestion",
     "promoted_by":"multi-persona","source_reviewers":["correctness","tests"],"promotion_reason":"multi_source"}
  ]}'
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$prev" --argjson g "$(only_correctness_relevant)" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:$h, gate_results:$g}')
  out=$(select_panel "$input")
  [ "$(jq -c '.open_blocker_carryover' <<<"$out")" = '["correctness","tests"]' ]
  jq -e '(.ran | index("tests")) != null and (.skipped | index("security")) != null' <<<"$out"
}

@test "unusable findings run the full panel despite negative gate verdicts" {
  local malformed input out
  for malformed in '{"severity":"blocker"}' '{"scope":"in_scope","severity":"unknown"}'; do
    input=$(jq -nc --argjson p "$PANEL" --argjson bad "$malformed" --argjson prev "$PREV_WITH_BLOCKER" '
      {panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:1,
       prev_history:{findings:($prev.findings + [({reviewer:"security",summary:"broken"} + $bad)])},
       gate_results:[$p[] | {reviewer:.,relevant:false,reason:"documentation only"}]}')
    out=$(select_panel "$input")
    jq -e --argjson p "$PANEL" '. == {mode:"full",ran:$p,skipped:[],gate_relevant:[],
      gate_fail_open:[],open_blocker_carryover:[]}' <<<"$out"
  done
}

@test "malformed addressed history keeps all possible blocker owners" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" --argjson prev "$PREV_WITH_BLOCKER" '
    {panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:1,
     prev_history:($prev + {addressed:7}),
     gate_results:[$p[] | {reviewer:., relevant:false, reason:"documentation only"}]}')
  out=$(select_panel "$input")
  jq -e --argjson p "$PANEL" '.ran == $p and .skipped == [] and .open_blocker_carryover == []' <<<"$out"
}

@test "unusable gate results leave candidates eligible" {
  local bad input out
  for bad in 7 '[{"reviewer":[],"relevant":false},{"reviewer":"tests","relevant":0}]' \
    '[{"reviewer":"tests","relevant":false}]'; do
    input=$(jq -nc --argjson p "$PANEL" --argjson bad "$bad" '
      {panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:1,
       prev_history:{findings:[]}, gate_results:$bad}')
    out=$(select_panel "$input")
    jq -e --argjson p "$PANEL" '.ran == $p and .skipped == [] and .gate_fail_open == $p' <<<"$out"
  done
}

@test "conflicting or invalid gate retries leave the candidate eligible in either order" {
  local retry pair ordered input out
  for retry in true '"undecided"'; do
    pair=$(jq -nc --argjson retry "$retry" '[
      {reviewer:"tests",relevant:$retry,reason:"assertions changed"},
      {reviewer:"tests",relevant:false,reason:"documentation only"}]')
    for ordered in "$pair" "$(jq 'reverse' <<<"$pair")"; do
      input=$(jq -nc --argjson p "$PANEL" --argjson g "$ordered" '
        {panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:1,
         prev_history:{findings:[]}, gate_results:$g}')
      out=$(select_panel "$input")
      jq -e '(.ran | index("tests")) != null and (.gate_fail_open | index("tests")) != null' <<<"$out"
    done
  done
}

@test "below the candidate cap, all candidates run without a gate" {
  # No prior blockers => 11 candidates, but cap is 99, so the gate is skipped
  # and every candidate runs => full panel.
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, iteration:4, delta_gate:true, delta_gate_min_candidates:99,
      prev_history:{findings:[]}, gate_results:[]}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "full" ]
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 11 ]
}

@test "at or above the cap, gate relevant=true runs and relevant=false skips" {
  # 11 candidates, cap 4 => gate is consulted. Mark two relevant, the rest
  # not. All 11 have a result, so no fail-open.
  local gate input out
  gate=$(jq -nc '[
    {reviewer:"correctness",relevant:true,reason:"logic touched"},
    {reviewer:"tests",relevant:true,reason:"new test file"},
    {reviewer:"security",relevant:false,reason:"docs delta"},
    {reviewer:"performance",relevant:false,reason:"docs delta"},
    {reviewer:"readability",relevant:false,reason:"docs delta"},
    {reviewer:"yagni",relevant:false,reason:"docs delta"},
    {reviewer:"requirements",relevant:false,reason:"docs delta"},
    {reviewer:"comments",relevant:false,reason:"docs delta"},
    {reviewer:"error_handling",relevant:false,reason:"docs delta"},
    {reviewer:"type_design",relevant:false,reason:"docs delta"},
    {reviewer:"blind_spots",relevant:false,reason:"docs delta"}]')
  input=$(jq -nc --argjson p "$PANEL" --argjson g "$gate" \
    '{panel:$p, iteration:4, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:{findings:[]}, gate_results:$g}')
  out=$(select_panel "$input")
  [ "$(jq -r '.mode' <<<"$out")" = "delta_gated" ]
  [ "$(jq -rc '.ran | sort' <<<"$out")" = '["correctness","tests"]' ]
  [ "$(jq -r '.gate_relevant | sort | join(",")' <<<"$out")" = "correctness,tests" ]
  [ "$(jq -r '.gate_fail_open | length' <<<"$out")" -eq 0 ]
}

@test "a candidate with no gate result fails open into ran and gate_fail_open" {
  # Cap 4, 11 candidates, but only one gate result provided => the other 10
  # fail open.
  local gate input out
  gate=$(jq -nc '[{reviewer:"correctness",relevant:false,reason:"docs delta"}]')
  input=$(jq -nc --argjson p "$PANEL" --argjson g "$gate" \
    '{panel:$p, iteration:4, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:{findings:[]}, gate_results:$g}')
  out=$(select_panel "$input")
  # correctness skipped (relevant:false); the other 10 fail open.
  [ "$(jq -r '.ran | length' <<<"$out")" -eq 10 ]
  [ "$(jq -r '.gate_fail_open | length' <<<"$out")" -eq 10 ]
  [ "$(jq -r '.ran | index("correctness")' <<<"$out")" = "null" ]
}

@test "open-blocker personas skip the gate even when a result marks them irrelevant" {
  local gate input out
  gate=$(jq -nc '[{reviewer:"security",relevant:false,reason:"stale"}]')
  input=$(jq -nc --argjson p "$PANEL" --argjson h "$PREV_WITH_BLOCKER" --argjson g "$gate" \
    '{panel:$p, iteration:3, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:$h, gate_results:$g}')
  out=$(select_panel "$input")
  # security raised a blocker last iteration; it runs regardless of the
  # (stale) gate result, and is NOT listed under gate_relevant.
  jq -e '.ran | index("security")' <<<"$out"
  [ "$(jq -r '.gate_relevant | index("security")' <<<"$out")" = "null" ]
}

@test "a gate result for a non-panel reviewer is ignored" {
  local gate input out
  gate=$(jq -nc '[
    {reviewer:"ghost",relevant:true,reason:"not a real persona"},
    {reviewer:"correctness",relevant:true,reason:"logic touched"},
    {reviewer:"tests",relevant:false,reason:"x"},
    {reviewer:"security",relevant:false,reason:"x"},
    {reviewer:"performance",relevant:false,reason:"x"},
    {reviewer:"readability",relevant:false,reason:"x"},
    {reviewer:"yagni",relevant:false,reason:"x"},
    {reviewer:"requirements",relevant:false,reason:"x"},
    {reviewer:"comments",relevant:false,reason:"x"},
    {reviewer:"error_handling",relevant:false,reason:"x"},
    {reviewer:"type_design",relevant:false,reason:"x"},
    {reviewer:"blind_spots",relevant:false,reason:"x"}]')
  input=$(jq -nc --argjson p "$PANEL" --argjson g "$gate" \
    '{panel:$p, iteration:4, delta_gate:true, delta_gate_min_candidates:4,
      prev_history:{findings:[]}, gate_results:$g}')
  out=$(select_panel "$input")
  # "ghost" is not in the panel, so it never appears in any output array.
  [ "$(jq -r '.ran | index("ghost")' <<<"$out")" = "null" ]
  [ "$(jq -rc '.ran | sort' <<<"$out")" = '["correctness"]' ]
}

sweep() {
  echo "$1" | python3 "${SCRIPTS}/select_panel.py" --sweep
}

@test "sweep launches only the personas without a clean receipt" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, reviewers_completed:["correctness","security","readability","requirements","error_handling"], reviewer_errors:[]}')
  out=$(sweep "$input")
  [ "$(jq -c '.sweep' <<<"$out")" = '["tests","performance","yagni","comments","type_design","blind_spots"]' ]
}

@test "sweep includes a persona named in reviewer_errors even with a receipt" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" \
    '{panel:$p, reviewers_completed:["correctness","security"], reviewer_errors:[{reviewer:"security",error:"familiar error"}]}')
  out=$(sweep "$input")
  [ "$(jq -r '.sweep | index("security") != null' <<<"$out")" = "true" ]
  [ "$(jq -r '.sweep | index("correctness") == null' <<<"$out")" = "true" ]
}

@test "sweep is empty when every persona has a clean receipt" {
  local input out
  input=$(jq -nc --argjson p "$PANEL" '{panel:$p, reviewers_completed:$p, reviewer_errors:[]}')
  out=$(sweep "$input")
  [ "$(jq -c '.sweep' <<<"$out")" = "[]" ]
}

@test "sweep with malformed input exits 2" {
  run bash -c "echo '{\"panel\":[\"a\"],\"reviewers_completed\":\"a\",\"reviewer_errors\":[]}' | python3 '${SCRIPTS}/select_panel.py' --sweep"
  [ "$status" -eq 2 ]
  run bash -c "echo '{\"panel\":[\"a\"],\"reviewers_completed\":[],\"reviewer_errors\":[\"a\"]}' | python3 '${SCRIPTS}/select_panel.py' --sweep"
  [ "$status" -eq 2 ]
}
