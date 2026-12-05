#!/usr/bin/env bats

load test_helper

setup() {
  make_tmp_repo
}

@test "all checks pass returns 0" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SUCCESS\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 0 ]]
}

@test "any failed check returns 1" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"FAILURE\",\"bucket\":\"fail\",\"link\":\"https://x\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 1 ]]
}

@test "nonzero gh output preserves backslashes in failed check names" {
  stub_cmd gh '
    cat <<JSON
[{"name":"build \\\\ smoke","state":"FAILURE","bucket":"fail","link":"https://x"}]
JSON
    exit 1
  '
  run bash -O xpg_echo "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 1 && "$output" == *'build \ smoke [fail]'* ]]
}

@test "a failed snapshot write returns a local setup error" {
  bats_require_minimum_version 1.5.0
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SUCCESS\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  mkdir -p .git/pr-loop/last_ci_status.json
  run --separate-stderr bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == *"failed=0"* ]]
  [[ "$stderr" == *"last_ci_status.json"* ]]
}

@test "a failed summary directory setup stops before polling" {
  export CI_POLL_LOG="${BATS_TEST_TMPDIR}/ci-poll"
  export CI_REAL_MKDIR
  CI_REAL_MKDIR=$(command -v mkdir)
  stub_cmd gh ': >"$CI_POLL_LOG"; exit 99'
  stub_cmd mkdir '
    if [[ "$#" -eq 2 && "$1" == "-p" && "$2" == */pr-loop ]]; then
      echo "ci summary directory unavailable" >&2
      exit 23
    fi
    exec "$CI_REAL_MKDIR" "$@"
  '
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci summary directory unavailable" && ! -e "$CI_POLL_LOG" ]]
}

@test "a failed stderr scratch allocation stops before polling" {
  export CI_POLL_LOG="${BATS_TEST_TMPDIR}/ci-poll"
  stub_cmd gh ': >"$CI_POLL_LOG"; exit 99'
  stub_cmd mktemp 'echo "ci scratch file unavailable" >&2; exit 23'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci scratch file unavailable" && ! -e "$CI_POLL_LOG" ]]
}

@test "a failed Git directory probe preserves stderr and forwards an explicit repo" {
  bats_require_minimum_version 1.5.0
  export CI_POLL_LOG="${BATS_TEST_TMPDIR}/ci-poll"
  stub_cmd git 'echo "fatal: checkout ownership refused" >&2; exit 128'
  stub_cmd gh '
    printf "%s\n" "$@" >"$CI_POLL_LOG"
    [[ "$1" == pr && "$2" == checks && "$3" == 42 && "$4" == --repo && "$5" == owner/repo ]] || exit 99
    cat <<JSON
[{"name":"build","state":"SUCCESS","bucket":"pass","link":""}]
JSON'
  run --separate-stderr bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && -z "$output" && "$stderr" == *"checkout ownership refused"* && ! -e "$CI_POLL_LOG" ]]
  run --separate-stderr bash "${SCRIPTS}/ci_wait.sh" --repo owner/repo 42 5 1
  [[ "$status" -eq 0 && -z "$stderr" && -e "$CI_POLL_LOG" ]]
}

@test "CI saves the check snapshot from a Git metadata directory" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SUCCESS\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  cd .git
  run bash "${SCRIPTS}/ci_wait.sh" --repo owner/repo 42 5 1
  [[ "$status" -eq 0 ]]
  jq -e '.[0].bucket == "pass"' pr-loop/last_ci_status.json
}

@test "a failed CI diagnostic read returns a setup error" {
  stub_cmd gh 'echo "remote lookup failed" >&2; exit 1'
  stub_cmd cat 'echo "ci diagnostic read failed" >&2; exit 1'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci diagnostic read failed" ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
}

@test "a failed CI JSON transformation returns a setup error" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SUCCESS\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  stub_cmd jq 'echo "ci JSON processing failed" >&2; exit 23'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci JSON processing failed" ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
}

@test "a failed CI JSON transformation reports its diagnostic even after nonzero gh" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://x\"}]"; exit 1'
  stub_cmd jq 'echo "ci check parsing failed" >&2; exit 23'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci check parsing failed" ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
}

@test "failed check alongside a pending check returns 1 (not a timeout)" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"FAILURE\",\"bucket\":\"fail\",\"link\":\"https://x\"},{\"name\":\"lint\",\"state\":\"IN_PROGRESS\",\"bucket\":\"pending\",\"link\":\"\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 1 ]]
}

@test "gh failure with non-JSON stderr exits 5 and writes gh_error summary" {
  stub_cmd gh 'echo "HTTP 401: Bad credentials" >&2; exit 1'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 5 ]]
  test -f .git/pr-loop/last_ci_status.json
  run jq -e '.status == "gh_error"' .git/pr-loop/last_ci_status.json
  [[ "$status" -eq 0 ]]
  run jq -e '.error | contains("HTTP 401")' .git/pr-loop/last_ci_status.json
  [[ "$status" -eq 0 ]]
}

@test "a failed gh-error summary build returns a setup error without writing a snapshot" {
  stub_cmd gh 'echo "remote lookup failed" >&2; exit 1'
  stub_cmd jq '[[ "$1" == -n ]] || exit 99; echo "ci error summary build failed" >&2; exit 23'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == *"ci error summary build failed"* ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
}

@test "no checks reported routes to exit 4 with no_checks summary" {
  stub_cmd gh 'echo "no checks reported on the feature branch" >&2; exit 1'
  run bash "${SCRIPTS}/ci_wait.sh" 42 30 0
  [[ "$status" -eq 4 ]]
  test -f .git/pr-loop/last_ci_status.json
  run jq -e '.status == "no_checks"' .git/pr-loop/last_ci_status.json
  [[ "$status" -eq 0 ]]
}

@test "usage error exits 3" {
  run bash "${SCRIPTS}/ci_wait.sh"
  [[ "$status" -eq 3 ]]
}
