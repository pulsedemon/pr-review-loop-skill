#!/usr/bin/env bats

# every status in the templates/state.schema.json enum must validate in a
# complete state document, so a schema rule keyed on one status cannot reject it.

load test_helper

write_state_with_status() {
  local status="$1"
  cat > "${BATS_TEST_TMPDIR}/state.json" <<JSON
{
  "pr_url": "https://github.com/acme/api/pull/1",
  "pr_number": 1,
  "owner": "acme",
  "repo": "api",
  "base_branch": "main",
  "head_branch": "feat/x",
  "iteration": 0,
  "max_iterations": 15,
  "status": "${status}",
  "history": []
}
JSON
}

@test "every schema status validates in a complete state" {
  local statuses=() s
  while IFS= read -r s; do
    statuses+=("$s")
  done < <(jq -r '.properties.status.enum[]' "${REPO_ROOT}/templates/state.schema.json")
  ((${#statuses[@]} > 0))
  for s in "${statuses[@]}"; do
    write_state_with_status "$s"
    validate_state "${BATS_TEST_TMPDIR}/state.json" || {
      echo "status '$s' failed schema validation" >&2
      return 1
    }
  done
}

@test "the previously-buggy 'aborted' status is rejected" {
  write_state_with_status "aborted"
  run validate_state "${BATS_TEST_TMPDIR}/state.json"
  [[ "$status" -ne 0 ]]
}

@test "unknown status is rejected" {
  write_state_with_status "definitely_not_a_status"
  run validate_state "${BATS_TEST_TMPDIR}/state.json"
  [[ "$status" -ne 0 ]]
}
