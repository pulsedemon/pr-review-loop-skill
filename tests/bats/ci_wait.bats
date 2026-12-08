#!/usr/bin/env bats

load test_helper

setup() {
  make_tmp_repo
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1
}

@test "all checks pass returns 0" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SUCCESS\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 0 ]]
}

@test "skipped checks use the GitHub CLI skipping bucket" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"state\":\"SKIPPED\",\"bucket\":\"skipping\",\"link\":\"\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 0 && "$output" == *"all checks were skipped"* ]]
}

@test "a private ci snapshot survives a later wait in the same checkout" {
  local snapshot="${BATS_TEST_TMPDIR}/first-ci.json"
  stub_cmd gh 'echo "[{\"name\":\"first\",\"bucket\":\"skipping\"}]"'
  CI_SNAPSHOT="$snapshot" run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 0 ]]

  stub_cmd gh 'echo "[{\"name\":\"second\",\"bucket\":\"pass\"}]"'
  run bash "${SCRIPTS}/ci_wait.sh" 43 5 1
  [[ "$status" -eq 0 ]]
  jq -e '.[0] == {"name":"first","bucket":"skipping"}' "$snapshot"
  jq -e '.[0] == {"name":"second","bucket":"pass"}' .git/pr-loop/last_ci_status.json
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

@test "a failed checkout diagnostic read keeps the setup exit before polling" {
  stub_cmd gh 'echo "unexpected poll"; exit 99'
  stub_cmd git 'echo "fatal: checkout unavailable" >&2; exit 128'
  stub_cmd cat 'echo "ci checkout diagnostic read failed" >&2; exit 1'
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == "ci checkout diagnostic read failed" ]]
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

@test "invalid check output reports both parser and gh diagnostics" {
  stub_cmd gh '
    printf "%s\n" "$CI_RESPONSE"
    echo "ci lookup interrupted" >&2
    exit 1
  '
  CI_RESPONSE='[' run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == *"parse error"* && "$output" == *"ci lookup interrupted"* ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]

  local response
  for response in '{}' '[] []'; do
    CI_RESPONSE="$response" run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
    [[ "$status" -eq 3 && "$output" == *"expected one check array"* ]]
    [[ ! -e .git/pr-loop/last_ci_status.json ]]
  done

  CI_RESPONSE='[{"name":"build"}]' run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == *"unrecognized check bucket"* ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
}

@test "failed-check formatting errors use the setup exit" {
  export CI_REAL_JQ
  CI_REAL_JQ=$(command -v jq)
  stub_cmd gh 'echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://x\"}]"; echo "ci lookup interrupted" >&2; exit 1'
  stub_cmd jq '
    if [[ "$1" == -r ]]; then
      echo "ci failed-check formatting failed" >&2
      exit 5
    fi
    exec "$CI_REAL_JQ" "$@"
  '
  run bash "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 3 && "$output" == *"total=1 pending=0 failed=1"* ]]
  [[ "$output" == *"ci failed-check formatting failed"* && "$output" == *"ci lookup interrupted"* ]]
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

@test "whitespace from a failed poll preserves the complete gh diagnostic" {
  stub_cmd gh 'printf " \t\n"; printf "%s\n" "lookup failed \\connection closed" >&2; exit 1'
  run bash -O xpg_echo "${SCRIPTS}/ci_wait.sh" 42 5 1
  [[ "$status" -eq 5 && "$output" == *'lookup failed \connection closed'* ]]
  jq -e '.status == "gh_error"' .git/pr-loop/last_ci_status.json
}

@test "a formatted empty array uses the no-checks route" {
  stub_cmd gh 'printf "[  ]\n"'
  run bash "${SCRIPTS}/ci_wait.sh" 42 30 0
  [[ "$status" -eq 4 && "$output" == *"no checks registered after 5 consecutive polls"* ]]
  jq -e '.status == "no_checks"' .git/pr-loop/last_ci_status.json
}

@test "blank output from a successful lookup is a setup error, not the no-checks route" {
  bats_require_minimum_version 1.5.0
  stub_cmd gh 'printf " \t\n"; echo "ci lookup warning" >&2'
  run --separate-stderr bash "${SCRIPTS}/ci_wait.sh" 42 30 0
  [[ "$status" -eq 3 && "$stderr" == *"printed no check list"* && "$stderr" == *"ci lookup warning"* ]]
  [[ ! -e .git/pr-loop/last_ci_status.json ]]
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

# gh stub for --head: `pr view` advances a poll counter and reports the old head
# until poll $CI_NEW_AT; `pr checks` answers for whichever head the last view saw.
stub_head_polls() {
  export CI_POLLS="${BATS_TEST_TMPDIR}/polls" CI_NEW_AT="$1" CI_OLD_CHECKS="$2" CI_NEW_CHECKS="$3"
  stub_cmd gh '
    n=$(cat "$CI_POLLS" 2>/dev/null || echo 0)
    if [[ "$1 $2" == "pr view" ]]; then
      n=$((n + 1)); echo "$n" >"$CI_POLLS"
      if ((n < CI_NEW_AT)); then echo old; else echo new; fi
      exit 0
    fi
    if ((n < CI_NEW_AT)); then checks=$CI_OLD_CHECKS; else checks=$CI_NEW_CHECKS; fi
    if [[ "$checks" == "[]" ]]; then echo "no checks reported" >&2; exit 1; fi
    echo "$checks"
  '
}

@test "--head ignores the previous head's passing checks" {
  stub_head_polls 3 '[{"name":"build","bucket":"pass"}]' '[{"name":"build","bucket":"fail","link":"x"}]'
  run bash "${SCRIPTS}/ci_wait.sh" --head new 42 30 0
  [[ "$status" -eq 1 && "$output" == *"waiting for new"* ]]
}

@test "--head times out when the PR never reaches the expected head" {
  stub_head_polls 1000000 '[{"name":"build","bucket":"pass"}]' '[]'
  export CI_CLOCK="${BATS_TEST_TMPDIR}/clock"
  # each clock read advances ten seconds, so the timeout needs no real wait.
  stub_cmd date 't=$(cat "$CI_CLOCK" 2>/dev/null || echo 0); echo $((t + 10)) >"$CI_CLOCK"; echo "$t"'
  run bash "${SCRIPTS}/ci_wait.sh" --head new 42 25 0
  [[ "$status" -eq 2 && "$(cat "$CI_POLLS")" -ge 2 ]]
}

@test "--head polls on a stale head do not count toward the no-checks exit" {
  stub_head_polls 7 '[]' '[{"name":"build","bucket":"pass"}]'
  run bash "${SCRIPTS}/ci_wait.sh" --head new 42 30 0
  [[ "$status" -eq 0 && "$(cat "$CI_POLLS")" == 7 ]]
}

@test "--head reports a failed head lookup as a gh failure" {
  stub_cmd gh 'echo "lookup refused" >&2; exit 1'
  run bash "${SCRIPTS}/ci_wait.sh" --head new 42 30 0
  [[ "$status" -eq 5 && "$output" == *"gh pr view failed"*"lookup refused"* ]]
  jq -e '.status == "gh_error"' .git/pr-loop/last_ci_status.json
}
