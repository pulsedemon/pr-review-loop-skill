#!/usr/bin/env bats

load test_helper

validate() {
  echo "$1" | python3 "${SCRIPTS}/validate_gate_output.py"
}

@test "well-formed relevant=true output passes" {
  run validate '{"reviewer":"security","relevant":true,"reason":"new auth code"}'
  [ "$status" -eq 0 ]
}

@test "well-formed relevant=false output passes" {
  run validate '{"reviewer":"performance","relevant":false,"reason":"docs-only delta"}'
  [ "$status" -eq 0 ]
}

@test "missing gate schema exits 2 with schema-load error" {
  copy_skill_tree
  rm "${BATS_TEST_TMPDIR}/skill/reviewers/gate.schema.json"
  run bash -c "echo '{\"reviewer\":\"security\",\"relevant\":true,\"reason\":\"x\"}' | python3 ${BATS_TEST_TMPDIR}/skill/scripts/validate_gate_output.py"
  [ "$status" -eq 2 ]
  [[ "$output" == *"cannot load schema"* ]]
}

@test "gate schema integer decode limit exits 2 with schema-load error" {
  copy_skill_tree
  python3 -c 'print("{\"minimum\":" + "1" * 641 + "}")' > "${BATS_TEST_TMPDIR}/skill/reviewers/gate.schema.json"
  PYTHONINTMAXSTRDIGITS=640 run python3 "${BATS_TEST_TMPDIR}/skill/scripts/validate_gate_output.py"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"cannot load schema"*"641 digits"* ]]
}

@test "malformed gate schema exits 2 with schema-malformed error" {
  copy_skill_tree
  python3 - <<PY
import json
from pathlib import Path
p = Path("${BATS_TEST_TMPDIR}/skill/reviewers/gate.schema.json")
p.write_text(json.dumps({"type": "object", "properties": 1}))
PY
  run bash -c "echo '{\"reviewer\":\"security\",\"relevant\":true,\"reason\":\"x\"}' | python3 ${BATS_TEST_TMPDIR}/skill/scripts/validate_gate_output.py"
  [ "$status" -eq 2 ]
  [[ "$output" == *"schema is malformed"* ]]
}

@test "gate schema regex overflow exits 2 with schema-malformed error" {
  copy_skill_tree
  jq '.pattern = "a{18446744073709551616}"' "${REPO_ROOT}/reviewers/gate.schema.json" > "${BATS_TEST_TMPDIR}/skill/reviewers/gate.schema.json"
  run python3 "${BATS_TEST_TMPDIR}/skill/scripts/validate_gate_output.py" <<< '{"reviewer":"security","relevant":true,"reason":"x"}'
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"schema is malformed"*"repetition number is too large"* ]]
}

@test "unknown reviewer name fails" {
  run validate '{"reviewer":"adversary","relevant":true,"reason":"x"}'
  [ "$status" -eq 2 ]
}

@test "missing relevant field fails" {
  run validate '{"reviewer":"tests","reason":"x"}'
  [ "$status" -eq 2 ]
}

@test "empty reason fails" {
  run validate '{"reviewer":"tests","relevant":true,"reason":""}'
  [ "$status" -eq 2 ]
}

@test "non-boolean relevant fails" {
  run validate '{"reviewer":"tests","relevant":"yes","reason":"x"}'
  [ "$status" -eq 2 ]
}

@test "extra property fails (additionalProperties false)" {
  run validate '{"reviewer":"tests","relevant":true,"reason":"x","extra":1}'
  [ "$status" -eq 2 ]
}

@test "non-JSON stdin fails" {
  run validate 'not json'
  [ "$status" -eq 2 ]
}

@test "gate response integer decode limit exits 2 with a JSON diagnostic" {
  oversized=$(python3 -c 'print("{\"reviewer\":\"tests\",\"relevant\":true,\"reason\":" + "1" * 641 + "}")')
  PYTHONINTMAXSTRDIGITS=640 run validate "$oversized"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"stdin is not valid JSON"*"641 digits"* ]]
}

@test "missing reviewer field fails" {
  run validate '{"relevant":true,"reason":"x"}'
  [ "$status" -eq 2 ]
}
