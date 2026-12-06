#!/usr/bin/env bats

load test_helper

promote() {
  local stdin="$1"
  printf '%s\n' "$stdin" | python3 "${SCRIPTS}/promote_findings.py"
}

@test "fresh state keeps agreement endorsement and anchored solo suggestions nonblocking" {
  make_tmp_repo
  git switch -qc feat/x
  export FIXTURE_PR_HEAD
  FIXTURE_PR_HEAD=$(git rev-parse HEAD)
  stub_cmd gh 'cat <<JSON
{"number":42,"title":"Test","url":"https://github.com/o/r/pull/42","headRefName":"feat/x","baseRefName":"main","headRefOid":"$FIXTURE_PR_HEAD"}
JSON'
  LOOP_IDENTITY=null run bash "${SCRIPTS}/state_init.sh" o r 42
  [[ "$status" -eq 0 ]]
  printf '%s\n' 'value = 1' > sample.py
  local input
  input=$(jq '{
    suggestion_promotion_threshold, adversary_promotion, adversary_solo_promotion,
    demoted: [],
    findings: [
      {reviewer:"correctness",severity:"suggestion",scope:"in_scope",file:"sample.py",line:1,
       summary:"agreement",detail:"optional clarity",source_reviewers:["correctness","tests"]},
      {reviewer:"correctness",severity:"suggestion",scope:"in_scope",file:"sample.py",line:1,
       summary:"endorsement",detail:"optional clarity",source_reviewers:["correctness","adversary"]},
      {reviewer:"adversary",severity:"suggestion",scope:"in_scope",file:"sample.py",line:1,
       summary:"solo",detail:"optional clarity",source_reviewers:["adversary"],
       finding_evidence:{file:"sample.py",line:1,symbol:"value"}}
    ]
  }' .git/pr-loop/state.json)
  run promote "$input"
  [[ "$status" -eq 0 ]]
  jq -e '
    .blockers == [] and .addressed == [] and .deferred == [] and
    [.suggestions[].summary] == ["agreement", "endorsement", "solo"] and
    .suggestions[2].finding_evidence.symbol == "value"
  ' <<<"$output"
}

@test "a legacy whole-number threshold still promotes by reviewer agreement" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["correctness","security"]
    }],
    "suggestion_promotion_threshold": 2.0,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | map(.summary)) == ["missing null check"] and
    (.addressed | map(.promotion_reason)) == ["multi_source"]' <<<"$output"
}

@test "multi_source threshold not met: suggestion stays in suggestions[]" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'multi_source'* ]]
  [[ "$output" == *'"suggestions"'* ]]
}

@test "promotion reports invalid finding entries before counting agreement" {
  bats_require_minimum_version 1.5.0
  local input='{
    "findings": [{
      "reviewer":"tests","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["tests", " "]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": false,
    "adversary_solo_promotion": false,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"findings[0]: source_reviewers contains a blank owner"* ]]
  local split
  split=$(jq '.panel_findings = .findings | del(.findings) | .adversary_findings = []' <<<"$input")
  run promote "$split"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"panel_findings[0]: source_reviewers contains a blank owner"* ]]
  split=$(jq '.adversary_findings = .panel_findings | .panel_findings = []' <<<"$split")
  run promote "$split"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"adversary_findings[0]: source_reviewers contains a blank owner"* ]]

  run promote "$(jq '.findings[0].source_reviewers[1] = "unknown"' <<<"$input")"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"findings[0]: unknown source reviewer 'unknown'"* ]]

  run promote "$(jq '.findings[0] = null' <<<"$input")"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"findings[0]: expected an object"* ]]

  run --separate-stderr promote "$(jq '.findings[0].source_reviewers = {"tests":1,"security":1}' <<<"$input")"
  [[ "$status" -eq 2 ]]
  [[ -z "$output" ]]
  [[ "$stderr" == *"findings[0]: source_reviewers must be a list of strings"* ]]

  split=$(jq '
    .panel_findings = [.findings[0] | .reviewer = " " | .severity = "nit" | .source_reviewers = ["tests"]]
    | .adversary_findings = [.findings[0] | .reviewer = "adversary" | .severity = "blocker" | .source_reviewers = ["adversary"]]
    | del(.findings)
  ' <<<"$input")
  run promote "$split"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"panel_findings[0]: invalid reviewer ' '"* ]]
}

@test "threshold=1 with one source still promotes (verifies >= not >)" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"s","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "suggestion_promotion_threshold": 1,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'multi_source'* ]]
  [[ "$output" == *'"blockers"'* ]]
}

@test "the promotion threshold cannot be negative" {
  run promote '{"findings":[],"suggestion_promotion_threshold":-1,"adversary_promotion":false,"adversary_solo_promotion":false,"demoted":[]}'
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"'suggestion_promotion_threshold' must be non-negative"* ]]
}

@test "a suggestion without a location stays open above the promotion threshold" {
  run promote '{"findings":[
    {"severity":"suggestion","scope":"in_scope","summary":"cover the empty input case","source_reviewers":["tests"]},
    {"severity":"suggestion","scope":"in_scope","summary":"cover the blank input case","file":"a.py","source_reviewers":["tests"]},
    {"severity":"suggestion","scope":"in_scope","summary":"cover the absent input case","line":7,"source_reviewers":["tests"]}
  ],"suggestion_promotion_threshold":1,"adversary_promotion":false,"adversary_solo_promotion":false,"demoted":[]}'
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and .addressed == [] and
    [.suggestions[].summary] == ["cover the empty input case","cover the blank input case","cover the absent input case"]' <<<"$output"
}

@test "threshold=1 with solo-adversary source routes through solo-adversary gate (not multi_source)" {
  # pin the §4d.0.5 invariant: a solo-adversary suggestion must always go
  # through the evidence-gated path so finding_evidence is verified and
  # demoted[] objection is honored. previously, threshold=1 silently routed
  # such findings through multi_source (distinct_count=1 >= 1), bypassing
  # verification entirely.
  make_tmp_repo
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/missing.ts","line":1,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 1,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" != *'multi_source'* ]] || return 1
  [[ "$output" == *'evidence_verification_failed'* ]] || return 1
}

@test "threshold=1 with two distinct sources still promotes via multi_source" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"s","detail":"d",
      "source_reviewers":["correctness","security"]
    }],
    "suggestion_promotion_threshold": 1,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" == *'multi_source'* ]] || return 1
}

@test "threshold=0 disables multi_source promotion" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"s","detail":"d",
      "source_reviewers":["correctness","security","tests"]
    }],
    "suggestion_promotion_threshold": 0,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'multi_source'* ]]
}

@test "out_of_scope finding goes to deferred as plain string" {
  local input='{
    "findings": [{
      "reviewer":"readability","severity":"suggestion","scope":"out_of_scope",
      "summary":"prefer guard clause","source_reviewers":["readability"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'"deferred"'* ]]
  [[ "$output" == *'prefer guard clause'* ]]
}

@test "deferred root-file location survives summary collection" {
  local input='{
    "findings": [{
      "reviewer":"readability","severity":"suggestion","scope":"out_of_scope",
      "file":"a.py","line":7.0,"summary":"optional readability","detail":"preference"
    }],
    "suggestion_promotion_threshold":0,"adversary_promotion":false,
    "adversary_solo_promotion":false,"demoted":[]
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  local rendered
  rendered=$(jq -r '.deferred[0]' <<<"$output")
  run python3 - "$REPO_ROOT" "$rendered" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/tools/recall-harness")
from collect_pr_corpus import SUMMARY_MARKER, parse_summary_bullets
anchored, unanchored = parse_summary_bullets(SUMMARY_MARKER + "\n- " + sys.argv[2])
assert anchored == [{"file": "a.py", "line": 7, "summary": "optional readability"}]
assert unanchored == []
PY
  [[ "$status" -eq 0 ]]
}

@test "structured evidence deferral retains its integral decimal anchor" {
  run promote '{"findings":[{"reviewer":"adversary","severity":"suggestion","scope":"in_scope",
    "file":"a.py","line":73.0,"summary":"cover empty input","source_reviewers":["adversary"],
    "finding_evidence":{"file":"absent-evidence.py","line":73,"symbol":"parse"}}],
    "suggestion_promotion_threshold":0,"adversary_promotion":false,
    "adversary_solo_promotion":true,"demoted":[]}'
  [[ "$status" -eq 0 ]]
  run python3 - "$REPO_ROOT" "$output" <<'PY'
import json
import sys
sys.path.insert(0, sys.argv[1] + "/tools/recall-harness")
from collect_pr_corpus import SUMMARY_MARKER, parse_summary_bullets
item, = json.loads(sys.argv[2])["deferred"]
rendered = f"{SUMMARY_MARKER}\n- `{item['file']}:{item['line']}`: {item['summary']}"
anchored, unanchored = parse_summary_bullets(rendered)
assert not unanchored
assert [(row["file"], row["line"]) for row in anchored] == [("a.py", 73)]
PY
  [[ "$status" -eq 0 ]]
}

@test "in_scope blocker passes through to blockers[]" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"blocker","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"null deref","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'"blockers"'* ]]
  [[ "$output" == *'null deref'* ]]
}

@test "in_scope nit passes through to nits[]" {
  local input='{
    "findings": [{
      "reviewer":"readability","severity":"nit","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"trailing whitespace","detail":"d",
      "source_reviewers":["readability"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'"nits"'* ]]
  [[ "$output" == *'trailing whitespace'* ]]
}

@test "multi-source nit stays a nit at the promotion threshold" {
  # The reason the tier exists. `suggestion` with two distinct sources promotes
  # to blocker at threshold 2; `nit` must not, however many personas raise it.
  # The other two nit tests are single-source, so they pass with the nit branch
  # moved below multi-source promotion -- verified by mutation, all 41 green --
  # which would silently reintroduce the escalation this tier prevents.
  local input='{
    "findings": [{
      "reviewer":"tests","severity":"nit","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"pass-through branch untested","detail":"d",
      "source_reviewers":["tests","yagni"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r '.nits | length' <<<"$output")" -eq 1 ]]
  [[ "$(jq -r '.blockers | length' <<<"$output")" -eq 0 ]]
  [[ "$(jq -r '.addressed | length' <<<"$output")" -eq 0 ]]
}

@test "malformed JSON exits 2" {
  run bash -c "echo 'not json' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 2 ]]
}

@test "missing required top-level field exits 2" {
  run bash -c "echo '{}' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 2 ]]
}

@test "adversary endorsement promotes regardless of threshold (threshold=99)" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["adversary","correctness"]
    }],
    "suggestion_promotion_threshold": 99,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'adversary_endorsed'* ]]
  [[ "$output" == *'"blockers"'* ]]
}

@test "adversary endorsement wins over multi-source when both would fire" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["adversary","correctness"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'adversary_endorsed'* ]]
  [[ "$output" != *'multi_source'* ]]
}

@test "adversary_promotion=false disables endorsement path; falls through to multi_source when threshold met" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"s","detail":"d",
      "source_reviewers":["adversary","correctness"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": false,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'adversary_endorsed'* ]]
  [[ "$output" == *'multi_source'* ]]
}

@test "malformed finding_evidence.file (non-string) defers instead of tracebacking" {
  # _verify_evidence is the trust boundary between LLM JSON and the script.
  # A non-string `file` would previously hit os.path.isabs(int) and crash;
  # now it routes to deferred[] with a typed shape reason.
  make_tmp_repo
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":42,"line":1,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" == *'evidence_verification_failed'* ]] || return 1
  [[ "$output" == *'file must be non-empty string'* ]] || return 1
  [[ "$output" != *'Traceback'* ]] || return 1
}

@test "adversary_promotion=false with threshold unmet leaves endorsement candidate in suggestions[]" {
  local input='{
    "findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"s","detail":"d",
      "source_reviewers":["adversary","correctness"]
    }],
    "suggestion_promotion_threshold": 99,
    "adversary_promotion": false,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'adversary_endorsed'* ]]
  [[ "$output" != *'multi_source'* ]]
  [[ "$output" == *'"suggestions"'* ]]
}

@test "solo-adversary suggestion with integral decimal evidence and no objection promotes" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"adversary caught X","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42.0,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" == *'evidence_gated_solo_adversary'* ]] || return 1
  # confirm the finding lands in blockers[], not deferred[]
  local block_count
  block_count=$(echo "$output" | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["blockers"]))')
  [[ "$block_count" -eq 1 ]] || return 1
}

@test "solo-adversary gate fails when finding_evidence missing" {
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"]
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"suggestions"'* ]]
}

@test "solo-adversary gate fails when severity is nit" {
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"nit","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"nits"'* ]]
}

@test "solo-adversary gate fails when scope is out_of_scope" {
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"out_of_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"deferred"'* ]]
}

@test "solo-adversary gate fails when panelist objected within 5 lines (same file)" {
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"adversary caught X","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/a.ts","line":40,"summary":"explicitly not a problem",
      "reviewer":"correctness","reason":"not_a_problem"
    }]
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"suggestions"'* ]]
}

@test "solo-adversary gate counts current and stored objections in one run, a stored line as 40.0" {
  # raw JSON skips jq, which can rewrite 40.0 as 40 before Python reads it
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"adversary caught X","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }, {
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"adversary caught Y","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":10,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 0,
    "adversary_promotion": false,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/a.ts","line":12,"summary":"not a problem",
      "reviewer":"tests","reason":"not_a_problem"
    }],
    "history": [{"iteration":1,"demoted":[{
      "file":"src/a.ts","line":40.0,"summary":"too broad",
      "reviewer":"correctness","reason":"synthesis_demoted"
    }]}, {"iteration":2,"demoted":[]}]
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq '.blockers | length' <<<"$output")" -eq 0 ]]
  [[ "$(jq '.suggestions | length' <<<"$output")" -eq 2 ]]
}

@test "integral-float objections use the exact distance to integer evidence lines" {
  cd "$BATS_TEST_TMPDIR"
  printf 'symbol\n%.0s' {1..7} > source.txt
  local huge_line line demoted_line input
  huge_line=$(python3 -c 'print(10**400)')
  for line in 6 7 "$huge_line" 1152921504606846982; do
    demoted_line=1.0
    if [[ "$line" == 1152921504606846982 ]]; then
      # float subtraction rounds this six-line distance to zero
      demoted_line=1152921504606846976.0
    fi
    input='{
      "findings": [{
        "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
        "file":"source.txt","line":1,"summary":"example","detail":"detail",
        "source_reviewers":["adversary"],
        "finding_evidence":{"file":"source.txt","line":'"$line"',"symbol":"symbol"}
      }],
      "suggestion_promotion_threshold":0,"adversary_promotion":false,"adversary_solo_promotion":true,
      "demoted":[{"file":"source.txt","line":'"$demoted_line"',"summary":"example","reviewer":"tests","reason":"not_a_problem"}]
    }'
    run promote "$input"
    [[ "$status" -eq 0 ]]
    case "$line" in
      6) jq -e '(.suggestions | length) == 1 and .blockers == []' <<<"$output" ;;
      7) jq -e '(.blockers | length) == 1 and .addressed[0].promotion_reason == "evidence_gated_solo_adversary"' <<<"$output" ;;
      *) jq -e '.blockers == [] and .addressed == [] and (.deferred | length) == 1
           and .deferred[0].promotion_reason == "evidence_verification_failed"
           and (.deferred[0].summary | contains("out of bounds"))' <<<"$output" ;;
    esac
  done
}

@test "§4d.0.5's documented input carries an earlier iteration's objection into the solo gate" {
  # A later panel withholds a settled finding instead of re-raising it, so the
  # objection exists only in history. Runs the filter docs/adversary.md gives.
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local filter adv objection state state_without
  filter=$(grep -oE "'\{panel_findings:[^']*'" "${REPO_ROOT}/docs/adversary.md" | tr -d "'")
  [[ -n "$filter" ]]
  adv='[{"reviewer":"adversary","severity":"suggestion","scope":"in_scope",
    "file":"src/a.ts","line":42,"summary":"adversary caught X","detail":"d",
    "source_reviewers":["adversary"],
    "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}}]'
  objection='{"file":"src/a.ts","line":40,"summary":"too broad","reviewer":"correctness",
    "reason":"synthesis_demoted"}'
  state_without='{"suggestion_promotion_threshold":0,"adversary_promotion":false,
    "adversary_solo_promotion":true,"history":[{"iteration":1,"demoted":[]},{"iteration":2}]}'

  # the objection counts from the first stored list and from a later one
  for state in \
    "$(jq --argjson o "$objection" '.history = [{iteration:1, demoted:[$o]}, {iteration:2, demoted:[]}]' <<<"$state_without")" \
    "$(jq --argjson o "$objection" '.history = [{iteration:1, demoted:[]}, {iteration:2, demoted:[$o]}]' <<<"$state_without")"; do
    run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "[]" --arg head "" "$2" <<<"$3" | python3 "$4"' \
      _ "$adv" "$filter" "$state" "${SCRIPTS}/promote_findings.py"
    [[ "$status" -eq 0 ]]
    [[ "$(jq '.blockers | length' <<<"$output")" -eq 0 ]]
    [[ "$(jq '.suggestions | length' <<<"$output")" -eq 1 ]]
  done

  run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "[]" --arg head "" "$2" <<<"$3" | python3 "$4"' \
    _ "$adv" "$filter" "$state_without" "${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$(jq '.blockers | length' <<<"$output")" -eq 1 ]]

  # this iteration's objection still counts when history holds none
  run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "$5" --arg head "" "$2" <<<"$3" | python3 "$4"' \
    _ "$adv" "$filter" "$state_without" "${SCRIPTS}/promote_findings.py" \
    '[{"file":"src/a.ts","line":44,"summary":"not a problem","reviewer":"tests","reason":"not_a_problem"}]'
  [[ "$status" -eq 0 ]]
  [[ "$(jq '.blockers | length' <<<"$output")" -eq 0 ]]

  # a null current list, or a stored null history list, stops synthesis instead of reading as none
  run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem null --arg head "" "$2" <<<"$3" | python3 "$4"' \
    _ "$adv" "$filter" "$state_without" "${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 2 ]]
  run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "[]" --arg head "" "$2" <<<"$3" | python3 "$4"' \
    _ "$adv" "$filter" '{"suggestion_promotion_threshold":0,"adversary_promotion":false,
    "adversary_solo_promotion":true,"history":[{"demoted":null}]}' "${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 2 ]]

  # a malformed record inside a later stored list stops synthesis and names its place
  run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "[]" --arg head "" "$2" <<<"$3" | python3 "$4"' \
    _ "$adv" "$filter" "$(jq --argjson o "$objection" '.history = [{iteration:1, demoted:[]}, {iteration:2, demoted:[$o | .line = "40"]}]' <<<"$state_without")" \
    "${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"history[2].demoted[0].line"* ]]

  # a null or object history stops synthesis too, instead of reading as no earlier objections
  for history in null '{}' '[null]'; do
    run bash -c 'jq --argjson panel "[]" --argjson adv "$1" --argjson dem "[]" --arg head "" "$2" <<<"$3" | python3 "$4"' \
      _ "$adv" "$filter" "$(jq --argjson h "$history" '.history = $h' <<<"$state_without")" \
      "${SCRIPTS}/promote_findings.py"
    [[ "$status" -eq 2 ]]
  done
}

@test "adversary re-synthesis retains panel notes alongside recomputed promotions" {
  bats_require_minimum_version 1.5.0
  make_tmp_repo
  mkdir -p .git/pr-loop
  echo '{"history":[],"adversary_promotion":true,"adversary_solo_promotion":false,"suggestion_promotion_threshold":0}' > .git/pr-loop/state.json
  local command
  command=$(read_markdown_bash "${REPO_ROOT}/docs/adversary.md" "## §4d.0.5 Re-synthesize after adversary")
  export SKILL_ROOT="$REPO_ROOT" head_sha=HEAD demoted='[]' SYNTHESIS_DIAGNOSTIC="${BATS_TEST_TMPDIR}/synthesis.err"
  export panel_addressed='["declined: no location: verified",{"file":"b.py","line":8,"summary":"old promotion","promoted_from":"suggestion","promoted_by":"multi-persona","source_reviewers":["tests","correctness"]}]'
  export panel_findings='[{"file":"a.py","line":7,"severity":"suggestion","scope":"in_scope","summary":"wrong result","detail":"returns zero","source_reviewers":["tests"]}]'
  export adversary_findings
  adversary_findings=$(jq '.[0].source_reviewers = ["adversary"]' <<<"$panel_findings")
  run bash -c "$command"
  [[ "$status" -eq 0 ]]
  [[ -n "$output" ]]
  jq -e '.addressed | length == 2
    and any(. == "declined: no location: verified")
    and any(.[] | objects; .summary == "wrong result" and .promotion_reason == "adversary_endorsed")' <<<"$output"

  panel_addressed='[]'
  run bash -c "$command"
  [[ "$status" -eq 0 ]]
  [[ -n "$output" ]]
  jq -e '.addressed | length == 1 and .[0].promotion_reason == "adversary_endorsed"' <<<"$output"

  assert_rejected_notes() {
    panel_addressed=$1
    run --separate-stderr bash -c "$command"
    [[ "$status" -eq 2 ]]
    [[ -z "$output" && -z "$stderr" ]]
    local diagnostic
    diagnostic=$(cat "$SYNTHESIS_DIAGNOSTIC")
    [[ "$diagnostic" == "pr_loop_state: $2"* ]]
    [[ "$diagnostic" != *Traceback* ]]
  }
  assert_rejected_notes '[["declined"]]' 'addressed[0]:'
  assert_rejected_notes '["declined",{}]' 'addressed[1]:'
  assert_rejected_notes '{}' 'addressed:'
  export PYTHONINTMAXSTRDIGITS=4300
  assert_rejected_notes "$(printf '[%04500d]' 1 | tr 0 9)" 'failed to parse addressed JSON'

  panel_addressed='[]'
  panel_findings='{}'
  run --separate-stderr bash -c "$command"
  [[ "$status" -eq 2 ]]
  [[ -z "$output" && -z "$stderr" ]]
  grep -Fq 'panel_findings' "$SYNTHESIS_DIAGNOSTIC"
}

@test "solo-adversary gate passes when objection is in a different file" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/b.ts","line":42,"summary":"different file",
      "reviewer":"correctness","reason":"not_a_problem"
    }]
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_gated_solo_adversary'* ]]
}

@test "solo-adversary gate passes when objection is more than 5 lines away" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/a.ts","line":48,"summary":"not in window",
      "reviewer":"correctness","reason":"not_a_problem"
    }]
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_gated_solo_adversary'* ]]
}

@test "merge mode: adversary endorsement of one panel finding unions source_reviewers" {
  local input='{
    "panel_findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":40,"summary":"missing null check on user input","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"missing null check on user input here","detail":"d",
      "source_reviewers":["adversary"]
    }],
    "suggestion_promotion_threshold": 99,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'adversary_endorsed'* ]]
}

@test "merge mode: unmatched adversary finding stays solo (source_reviewers stays adversary)" {
  local input='{
    "panel_findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":40,"summary":"unrelated thing","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/b.ts","line":10,"summary":"different file finding","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/b.ts","line":10,"symbol":"x"}
    }],
    "suggestion_promotion_threshold": 99,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'adversary_endorsed'* ]]
}

@test "merge mode: line distance > 5 prevents match (matches match_findings.py rule)" {
  local input='{
    "panel_findings": [{
      "reviewer":"correctness","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":10,"summary":"missing null check","detail":"d",
      "source_reviewers":["correctness"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"missing null check","detail":"d",
      "source_reviewers":["adversary"]
    }],
    "suggestion_promotion_threshold": 99,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'adversary_endorsed'* ]]
}

@test "merge mode: stdin with both findings and panel_findings exits 2" {
  local input='{
    "findings": [],
    "panel_findings": [],
    "adversary_findings": [],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 2 ]]
}

@test "merge mode: promote_findings delegates matching to shared matcher" {
  cat > "${BATS_TEST_TMPDIR}/cases.json" <<'JSON'
[
  {"a":{"file":"x.ts","line":10,"summary":"missing null check on user input"},"b":{"file":"x.ts","line":12,"summary":"missing null check on user input"},"expected":0},
  {"a":{"file":"x.ts","line":10,"summary":"missing null check on user input"},"b":{"file":"x.ts","line":16,"summary":"missing null check on user input"},"expected":1},
  {"a":{"file":"x.ts","line":10,"summary":"missing null check"},"b":{"file":"y.ts","line":10,"summary":"missing null check"},"expected":1},
  {"a":{"file":"x.ts","line":10,"summary":"foo bar baz"},"b":{"file":"x.ts","line":10,"summary":"completely unrelated stuff here"},"expected":1},
  {"a":{"file":"x.ts","line":10,"summary":"the and is"},"b":{"file":"x.ts","line":10,"summary":"of for at"},"expected":1},
  {"a":{"file":"x.ts","line":10,"summary":"missing null check"},"b":{"file":"x.ts","line":10,"summary":"the and is"},"expected":1}
]
JSON
  run python3 -c "
import json, sys
sys.path.insert(0, '${SCRIPTS}')
from promote_findings import _is_match
from finding_matcher import is_match
if _is_match is not is_match:
    print('promote_findings._is_match must be the shared finding_matcher.is_match')
    sys.exit(1)
cases = json.load(open('${BATS_TEST_TMPDIR}/cases.json'))
for c in cases:
    a, b, expected = c['a'], c['b'], c['expected']
    actual = 0 if _is_match(a, b) else 1
    if actual != expected:
        print(f'MISMATCH on {c}: _is_match={actual}, expected={expected}')
        sys.exit(1)
"
  [[ "$status" -eq 0 ]]
}

@test "evidence verification fails when file is missing" {
  make_tmp_repo
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/missing.ts","line":1,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
  [[ "$output" == *'"deferred"'* ]]
}

@test "evidence verification fails when line exceeds file length" {
  make_tmp_repo
  printf 'one\ntwo\n' > a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"a.ts","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"a.ts","line":999,"symbol":"one"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
}

@test "evidence verification fails when symbol is not in the file" {
  make_tmp_repo
  printf 'function foo() {}\n' > a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"a.ts","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"a.ts","line":1,"symbol":"bar"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
}

@test "evidence verification fails when snippet is not in the file" {
  make_tmp_repo
  printf 'function foo() {}\n' > a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"a.ts","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"a.ts","line":1,"snippet":"function bar"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
}

@test "evidence verification rejects line=1 on an empty file" {
  make_tmp_repo
  : > empty.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"empty.ts","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"empty.ts","line":1,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
  [[ "$output" == *'out of bounds'* ]]
}

@test "evidence verification passes when symbol AND snippet both match" {
  make_tmp_repo
  printf 'function foo() { return 1; }\n' > a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"a.ts","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"a.ts","line":1,"symbol":"foo","snippet":"return 1"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run bash -c "echo '$input' | python3 ${SCRIPTS}/promote_findings.py"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"blockers"'* ]]
}

@test "evidence verification rejects absolute path with 'path outside repo'" {
  make_tmp_repo
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"/etc/passwd","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"/etc/passwd","line":1,"symbol":"root"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" != *'evidence_gated_solo_adversary'* ]] || return 1
  [[ "$output" == *'path outside repo'* ]] || return 1
}

@test "evidence verification rejects parent-traversal path with 'path outside repo'" {
  make_tmp_repo
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"../escape.txt","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"../escape.txt","line":1,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" != *'evidence_gated_solo_adversary'* ]] || return 1
  [[ "$output" == *'path outside repo'* ]] || return 1
}

@test "evidence verification rejects oversize file with 'file too large'" {
  make_tmp_repo
  # write just past the 5MB cap (cap = 5*1024*1024 = 5242880)
  python3 -c 'open("big.txt","wb").write(b"x"*(5242881))'
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"big.txt","line":1,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"big.txt","line":1,"symbol":"x"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]] || return 1
  [[ "$output" != *'evidence_gated_solo_adversary'* ]] || return 1
  [[ "$output" == *'file too large to verify'* ]] || return 1
}

@test "adversary_solo_promotion=false leaves solo-adversary suggestion in suggestions[]" {
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": false,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *'evidence_gated_solo_adversary'* ]]
  [[ "$output" == *'"suggestions"'* ]]
}

@test "demoted[] with non-int line stops synthesis instead of reading as no objection" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/a.ts","line":"40","summary":"string line",
      "reviewer":"correctness","reason":"not_a_problem"
    }]
  }'
  run promote "$input"
  [[ "$status" -eq 2 ]]
  [[ "$output" != *"Traceback"* ]]
  [[ "$output" == *"demoted[0].line: '40' is not of type 'integer'"* ]]
}

@test "demoted[] with null line stops synthesis instead of reading as no objection" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":42,"symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": [{
      "file":"src/a.ts","line":null,"summary":"null line",
      "reviewer":"correctness","reason":"not_a_problem"
    }]
  }'
  run promote "$input"
  [[ "$status" -eq 2 ]]
  [[ "$output" != *"Traceback"* ]]
  [[ "$output" == *"demoted[0].line: None is not of type 'integer'"* ]]
}

@test "finding_evidence with non-int line routes to deferred with controlled reason" {
  make_tmp_repo
  mkdir -p src
  for i in $(seq 1 50); do echo "// line $i foo"; done > src/a.ts
  local input='{
    "findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"src/a.ts","line":42,"summary":"s","detail":"d",
      "source_reviewers":["adversary"],
      "finding_evidence":{"file":"src/a.ts","line":"42","symbol":"foo"}
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *"Traceback"* ]]
  [[ "$output" == *'evidence_verification_failed'* ]]
  [[ "$output" == *'line must be integer'* ]]
}

@test "merge mode: adversary blocker matched to a panel nit escalates to blockers[]" {
  local input='{
    "panel_findings": [{
      "reviewer":"tests","severity":"nit","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d",
      "source_reviewers":["tests"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"blocker","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d"
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r '.blockers | length' <<<"$output")" -eq 1 ]]
  [[ "$(jq -r '.nits | length' <<<"$output")" -eq 0 ]]
  [[ "$(jq -r '.blockers[0].source_reviewers | sort | join(",")' <<<"$output")" == "adversary,tests" ]]
  [[ "$(jq -r '.addressed | length' <<<"$output")" -eq 0 ]]
}

@test "merge mode: disabling promotion preserves a matched blocker and its diagnostics" {
  local severity input
  for severity in nit suggestion; do
    input=$(jq -n --arg severity "$severity" '{
    "panel_findings": [{
      "reviewer":"tests","severity":$severity,"scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value",
      "detail":"optional clarity","suggested_fix":"rename the variable"
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"blocker","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value",
      "detail":"reachable null access","suggested_fix":"check the returned value",
      "finding_evidence":{"file":"a.py","line":10,"symbol":"parse"}
    }],
    "suggestion_promotion_threshold": 0,
    "adversary_promotion": false,
    "adversary_solo_promotion": false,
    "demoted": []
    }')
    run promote "$input"
    [[ "$status" -eq 0 ]]
    jq -e '
      .nits == [] and .suggestions == [] and .addressed == [] and
      (.blockers | length) == 1 and
      .blockers[0].reviewer == "adversary" and
      .blockers[0].detail == "reachable null access" and
      .blockers[0].suggested_fix == "check the returned value" and
      .blockers[0].finding_evidence == {file:"a.py",line:10,symbol:"parse"} and
      (.blockers[0].source_reviewers | sort) == ["adversary", "tests"]
    ' <<<"$output"
  done
}

@test "merge mode: adversary suggestion matched to a panel nit leaves the nit alone" {
  local input='{
    "panel_findings": [{
      "reviewer":"tests","severity":"nit","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d",
      "source_reviewers":["tests"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"suggestion","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d"
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r '.nits | length' <<<"$output")" -eq 1 ]]
  [[ "$(jq -r '.blockers | length' <<<"$output")" -eq 0 ]]
}

@test "merge mode: adversary blocker matched to an out_of_scope nit lands standalone" {
  # partition routes scope-first and _plain_deferred renders a bare string, so
  # escalating into the nit would swallow the blocker. the merge skips the
  # union instead: the blocker arrives standalone, the nit still defers.
  local input='{
    "panel_findings": [{
      "reviewer":"tests","severity":"nit","scope":"out_of_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d",
      "source_reviewers":["tests"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"blocker","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d"
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r '.blockers | length' <<<"$output")" -eq 1 ]]
  [[ "$(jq -r '.blockers[0].source_reviewers | join(",")' <<<"$output")" == "adversary" ]]
  [[ "$(jq -r '.deferred | length' <<<"$output")" -eq 1 ]]
}

@test "merge mode: out_of_scope adversary blocker never escalates a panel nit" {
  # the adversary's verdict includes its own deferral; escalating here would
  # mint an in_scope blocker from a finding the adversary itself deferred.
  # mutation-verified 2026-08-21: dropped the adv scope clause from
  # blocker_over_nit -> this failed (nit escalated, blockers 1).
  local input='{
    "panel_findings": [{
      "reviewer":"tests","severity":"nit","scope":"in_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d",
      "source_reviewers":["tests"]
    }],
    "adversary_findings": [{
      "reviewer":"adversary","severity":"blocker","scope":"out_of_scope",
      "file":"a.py","line":10,"summary":"unchecked json loads return value","detail":"d"
    }],
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": true,
    "adversary_solo_promotion": true,
    "demoted": []
  }'
  run promote "$input"
  [[ "$status" -eq 0 ]]
  [[ "$(jq -r '.nits | length' <<<"$output")" -eq 1 ]]
  [[ "$(jq -r '.blockers | length' <<<"$output")" -eq 0 ]]
}

# author commit A1 writes tests/x.bats lines 1-3 and src/a.py lines 1-2; loop commit L1 writes test lines
# 4-5 and src/a.py line 3; author commit A2 writes test line 6; loop commit L2 writes test line 7.
loop_fixture() {
  make_tmp_repo
  mkdir -p tests src
  printf 'a1\na2\na3\n' > tests/x.bats
  printf 's1\ns2\n' > src/a.py
  git add . && git commit -qm author
  A1=$(git rev-parse HEAD)
  printf 'l4\nl5\n' >> tests/x.bats
  printf 's3\n' >> src/a.py
  git commit -qam loop1
  L1=$(git rev-parse HEAD)
  printf 'b6\n' >> tests/x.bats
  git commit -qam author2
  A2=$(git rev-parse HEAD)
  printf 'l7\n' >> tests/x.bats
  git commit -qam loop2
  L2=$(git rev-parse HEAD)
}

# loop_history: the fixture's iterations; the second records no commit at the author's push.
loop_history() {
  jq -n --arg a1 "$A1" --arg l1 "$L1" --arg a2 "$A2" --arg l2 "$L2" \
    '[{iteration:1, head_sha_before:$a1, head_sha_after:$l1},
      {iteration:2, head_sha_before:$a2, head_sha_after:$a2},
      {iteration:3, head_sha_before:$a2, head_sha_after:$l2}]'
}

# loop_input <findings-json> [extra-fields-json]
loop_input() {
  jq -n --argjson f "$1" --argjson extra "${2:-{\}}" --arg head "$L2" --argjson history "$(loop_history)" \
    '{findings:$f, suggestion_promotion_threshold:0, adversary_promotion:false,
      adversary_solo_promotion:false, demoted:[], reviewed_head:$head,
      history:$history} + $extra'
}

finding() {
  jq -n --arg sev "$1" --arg file "$2" --argjson line "$3" \
    '{reviewer:"tests",severity:$sev,scope:"in_scope",file:$file,line:$line,
      summary:"assertion passes when the guard is removed",detail:"d",source_reviewers:["tests"]}'
}

@test "loop-written test line: a blocker becomes a suggestion with one valid demotion record" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/x.bats 4)]")"
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and (.suggestions | map(.severity)) == ["suggestion"] and
    (.demoted | map([.file, .line, .reason])) == [["tests/x.bats", 4, "loop_written_test"]]' <<<"$output"
  jq '.demoted' <<<"$output" | python3 -c '
import json, sys
sys.path.insert(0, sys.argv[1])
from pr_loop_state import validate_history_field
validate_history_field("demoted", json.load(sys.stdin), "demoted")' "$SCRIPTS"
}

@test "loop-written test line: a Move A.1 vacuity finding stays a blocker" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/x.bats 4 | jq '.move_a1_pattern="missing_state_assertion"')]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: a loop-written line outside a test path stays a blocker" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker src/a.py 3)]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: an author line in a test file the loop edited stays a blocker" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/x.bats 2)]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: an author commit between two loop commits is not the loop's" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/x.bats 6)]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: a test file missing at the reviewed head is not eligible" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/gone.bats 1)]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: agreement does not promote a held suggestion" {
  loop_fixture
  local f
  f=$(finding suggestion tests/x.bats 4 | jq '.source_reviewers = ["tests", "blind_spots"]')
  run promote "$(loop_input "[$f]" '{"suggestion_promotion_threshold":2}')"
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and .addressed == [] and (.suggestions | length) == 1 and
    (.demoted | map(.reason)) == ["loop_written_test"]' <<<"$output"
}

@test "loop-written test line: the adversary merge keeps a Move A.1 marker from either side" {
  loop_fixture
  local panel adv input
  panel=$(finding blocker tests/x.bats 4)
  adv=$(finding blocker tests/x.bats 4 | jq '.reviewer="adversary" | .source_reviewers=["adversary"] | .move_a1_pattern="cross_fixture"')
  input=$(loop_input '[]' "$(jq -n --argjson p "[$panel]" --argjson a "[$adv]" '{panel_findings:$p, adversary_findings:$a}')" | jq 'del(.findings)')
  run promote "$input"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | map(.move_a1_pattern)) == ["cross_fixture"]' <<<"$output"

  panel=$(finding suggestion tests/x.bats 4 | jq '.move_a1_pattern="cross_fixture"')
  adv=$(finding blocker tests/x.bats 4 | jq '.reviewer="adversary" | .source_reviewers=["adversary"]')
  input=$(loop_input '[]' "$(jq -n --argjson p "[$panel]" --argjson a "[$adv]" '{panel_findings:$p, adversary_findings:$a}')" | jq 'del(.findings)')
  run promote "$input"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | map(.move_a1_pattern)) == ["cross_fixture"]' <<<"$output"
}

@test "loop-written test line: its records are not panelist objections to a solo promotion" {
  loop_fixture
  local solo
  solo='{"reviewer":"adversary","severity":"suggestion","scope":"in_scope","file":"tests/x.bats",
    "line":2,"summary":"fixture never resets","detail":"d","source_reviewers":["adversary"],
    "finding_evidence":{"file":"tests/x.bats","line":2,"symbol":"a2"}}'
  run promote "$(loop_input "[$solo]" '{"adversary_solo_promotion":true}' |
    jq '.history[0].demoted = [{"file":"tests/x.bats","line":4,"summary":"s","reviewer":"tests","reason":"loop_written_test"}]')"
  [[ "$status" -eq 0 ]]
  jq -e '(.addressed | map(.promotion_reason)) == ["evidence_gated_solo_adversary"]' <<<"$output"
}

@test "loop-written test line: blame reads the reviewed head, not a later HEAD" {
  loop_fixture
  { printf 'n1\nn2\n'; cat tests/x.bats; } > tests/x.tmp && mv tests/x.tmp tests/x.bats
  git commit -qam later
  # at HEAD line 4 is the author's a2; at the reviewed head it is the loop's l4.
  run promote "$(loop_input "[$(finding blocker tests/x.bats 4)]")"
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and (.demoted | length) == 1' <<<"$output"
}

@test "loop-written test line: an unresolvable commit or a missing reviewed head exits 2" {
  loop_fixture
  run promote "$(loop_input '[]' '{"history":[{"head_sha_before":"x","head_sha_after":"0123456789abcdef0123456789abcdef01234567"}]}')"
  [[ "$status" -eq 2 ]]
  # the label names the entry's iteration, not its rank among committing entries
  run promote "$(loop_input '[]' '{"history":[{"iteration":1,"head_sha_before":"x","head_sha_after":"x"},
    {"iteration":2,"head_sha_before":"x","head_sha_after":"42"}]}')"
  [[ "$status" -eq 2 && "$output" == *"history[2].head_sha_after must be a commit SHA"* ]]
  run promote "$(loop_input '[]' | jq 'del(.reviewed_head)')"
  [[ "$status" -eq 2 ]]
}

@test "loop-written test line: output replaces earlier loop records and keeps the synthesizer's" {
  loop_fixture
  local prior
  prior='[{"file":"tests/x.bats","line":4,"summary":"assertion passes when the guard is removed","reviewer":"tests","reason":"loop_written_test"},
    {"file":"src/a.py","line":1,"summary":"unused import","reviewer":"readability","reason":"not_a_problem"}]'
  run promote "$(loop_input "[$(finding blocker tests/x.bats 4)]" "{\"demoted\":$prior}")"
  [[ "$status" -eq 0 ]]
  jq -e '(.demoted | map(.reason) | sort) == ["loop_written_test", "not_a_problem"]' <<<"$output"
}

@test "test-path classifier matches test directories and code names, not substrings or contracts" {
  run python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from promote_findings import is_test_path
hits = ["tests/scenarios/a.md", "scripts/tests/test_a.py", "src/a.test.ts", "a.bats",
        "spec/models/user_spec.rb", "src/a.spec.ts"]
misses = ["latest/a.py", "src/contest.py", "docs/specs/a.md", "api/openapi.spec.yaml",
          "spec/protocol.md"]
bad = [p for p in hits if not is_test_path(p)] + [p for p in misses if is_test_path(p)]
print(bad)
sys.exit(1 if bad else 0)' "$SCRIPTS"
  [[ "$status" -eq 0 ]]
}

@test "loop-written test line: a security finding stays a blocker" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker tests/x.bats 4 | jq '.reviewer="security" | .source_reviewers=["security"]')]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 1 and .demoted == []' <<<"$output"
}

@test "loop-written test line: a path outside the repository stays a blocker without exiting" {
  loop_fixture
  run promote "$(loop_input "[$(finding blocker ../other/tests/a_test.go 1), $(finding blocker /etc/tests/a.py 1)]")"
  [[ "$status" -eq 0 ]]
  jq -e '(.blockers | length) == 2 and .demoted == []' <<<"$output"
}

@test "loop-written test line: a global blame ignore-revs file the repo lacks does not stop synthesis" {
  loop_fixture
  printf '[blame]\n\tignoreRevsFile = .git-blame-ignore-revs\n' > "${BATS_TEST_TMPDIR}/gitconfig"
  GIT_CONFIG_GLOBAL="${BATS_TEST_TMPDIR}/gitconfig" run promote "$(loop_input "[$(finding blocker tests/x.bats 4)]")"
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and (.demoted | length) == 1' <<<"$output"
}

@test "loop-written test line: paths resolve from the repository root, not the working directory" {
  loop_fixture
  local input
  input=$(loop_input "[$(finding blocker tests/x.bats 4)]")
  cd src
  run promote "$input"
  [[ "$status" -eq 0 ]]
  jq -e '.blockers == [] and (.demoted | length) == 1' <<<"$output"
}

@test "loop-written test line: a history that is not a list of objects exits 2" {
  run promote "$(loop_input '[]' '{"history":{}}')"
  [[ "$status" -eq 2 ]]
  run promote "$(loop_input '[]' '{"history":["abc"]}')"
  [[ "$status" -eq 2 ]]
}

@test "loop-written test line: both synthesis recipes read loop commits from state history" {
  loop_fixture
  mkdir -p .git/pr-loop
  jq -n --argjson history "$(loop_history)" \
    '{suggestion_promotion_threshold:0, adversary_promotion:false, adversary_solo_promotion:false,
      history:$history}' > .git/pr-loop/state.json
  local findings recipe file heading
  findings="[$(finding blocker tests/x.bats 7),$(finding blocker tests/x.bats 6)]"
  while IFS='|' read -r file heading; do
    recipe=$(read_markdown_bash "${REPO_ROOT}/docs/$file" "$heading")
    run env SKILL_ROOT="$REPO_ROOT" findings="$findings" panel_findings="$findings" \
      adversary_findings='[]' panel_addressed='[]' demoted='[]' head_sha="$L2" \
      SYNTHESIS_DIAGNOSTIC="${BATS_TEST_TMPDIR}/synthesis.err" bash -c "$recipe"
    [[ "$status" -eq 0 ]]
    jq -e '[.blockers[].line] == [6] and [.suggestions[].line] == [7]
      and [.demoted[] | [.line, .reason]] == [[7, "loop_written_test"]]' <<<"$output"
  done <<'RECIPES'
synthesis.md|## Promotion paths
adversary.md|## §4d.0.5 Re-synthesize after adversary
RECIPES
}
