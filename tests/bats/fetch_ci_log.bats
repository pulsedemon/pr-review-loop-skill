#!/usr/bin/env bats

load test_helper

setup() {
  make_tmp_repo
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1
}

@test "exits 1 on usage error" {
  run bash "${SCRIPTS}/fetch_ci_log.sh"
  [[ "$status" -eq 1 ]]
}

@test "exits 5 when check not found" {
  stub_cmd gh 'echo "[]"'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 nope
  [[ "$status" -eq 5 ]]
  [[ "$output" == *"no failed or cancelled check named 'nope'"* ]]
}

@test "exits 3 when link unparseable" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://example.com/no-run-id\"}]"'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 3 ]]
}

@test "a failed check without a link exits 3 without requesting a log" {
  stub_cmd gh 'case "$1" in
    pr) echo "[{\"name\":\"build\",\"bucket\":\"fail\"$LINK_FIELD}]" ;;
    *) touch "$BATS_TEST_TMPDIR/log-requested"; exit 99 ;;
  esac'
  local field
  for field in ',"link":""' ',"link":null' ''; do
    LINK_FIELD="$field" run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
    [[ "$status" -eq 3 && "$output" == "ERROR: check 'build' failed on PR #42 but has no log link." ]]
  done
  [[ ! -e "$BATS_TEST_TMPDIR/log-requested" ]]
}

@test "a passing check without a link is not a failed match" {
  stub_cmd gh 'echo "[{\"name\":\"build\",\"bucket\":\"pass\",\"link\":\"\"}]"'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 5 && "$output" == *"no failed or cancelled check named 'build'"* ]]
}

@test "a failed log truncation is a setup error" {
  stub_cmd gh 'case "$1" in
    pr) echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]" ;;
    run) echo "build failed: boom" ;;
  esac'
  stub_cmd tail 'echo "ci log truncation failed" >&2; exit 4'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 1 && "$output" == *"ci log truncation failed"* ]]
}

@test "a failed log fetch exits 4 with gh's diagnostic" {
  stub_cmd gh 'case "$1" in
    pr) echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]" ;;
    run) echo "HTTP 404: job log expired" >&2; exit 1 ;;
  esac'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 4 && "$output" == *"HTTP 404: job log expired"* ]]
}

@test "failing checks (gh exits non-zero with valid JSON) still resolve the link" {
  stub_cmd gh 'case "$1" in
    "pr")
      echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]"
      exit 1 ;;
    "run")
      echo "build failed: boom"
      exit 0 ;;
  esac'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"boom"* ]]
}

@test "a failed check lookup preserves the local jq diagnostic as a setup error" {
  stub_cmd gh 'case "$1" in
    pr)
      echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]"
      exit 1 ;;
    *) touch "$BATS_TEST_TMPDIR/log-requested"; exit 99 ;;
  esac'
  stub_cmd jq 'echo "ci log link lookup failed" >&2; exit 23'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 1 && "$output" == "ci log link lookup failed" ]]
  [[ ! -e "$BATS_TEST_TMPDIR/log-requested" ]]
}

@test "a truncated check response preserves the parser and gh diagnostics" {
  stub_cmd gh '
    [[ "$1" == pr ]] || exit 99
    printf "[\n"
    echo "ci log lookup interrupted" >&2
    exit 1
  '
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 1 && "$output" == *"parse error"* && "$output" == *"ci log lookup interrupted"* ]]
}

@test "a failed diagnostic scratch allocation stops before fetching checks" {
  stub_cmd gh 'echo "unexpected fetch"; exit 99'
  stub_cmd mktemp 'echo "ci log scratch unavailable" >&2; exit 4'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 1 && "$output" == "ci log scratch unavailable" ]]
}

@test "diagnostic read failures for checks and logs are setup errors" {
  stub_cmd gh '
    case "$1:$FAIL_AT" in
      pr:pr|run:run) echo "remote lookup failed" >&2; exit 1 ;;
      pr:run) echo "[{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5\"}]" ;;
      *) exit 99 ;;
    esac
  '
  stub_cmd cat 'echo "ci log diagnostic read failed" >&2; exit 4'
  local stage
  for stage in pr run; do
    FAIL_AT="$stage" run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
    [[ "$status" -eq 1 && "$output" == *"ci log diagnostic read failed"* ]]
  done
}

@test "selects the failing job when a passing check has the same name" {
  stub_cmd gh 'case "$1 $2" in
    "pr checks")
      [[ "$*" == *"--json name,link,bucket"* ]] || exit 99
      echo "[{\"name\":\"build\",\"bucket\":\"pass\",\"link\":\"https://github.com/o/r/actions/runs/1/job/2\"},{\"name\":\"build\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]"
      exit 1 ;;
    "run view")
      [[ "$3" == 5 && "$4" == --log-failed && "$5" == --job && "$6" == 9 ]] || exit 99
      echo "failing job log" ;;
    *) exit 99 ;;
  esac'

  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build

  [[ "$status" -eq 0 ]]
  [[ "$output" == "failing job log" ]]
}

@test "selects the cancelled job when a passing check has the same name" {
  stub_cmd gh 'case "$1 $2" in
    "pr checks")
      echo "[{\"name\":\"build\",\"bucket\":\"pass\",\"link\":\"https://github.com/o/r/actions/runs/1/job/2\"},{\"name\":\"build\",\"bucket\":\"cancel\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]"
      exit 1 ;;
    "run view")
      [[ "$3" == 5 && "$4" == --log-failed && "$5" == --job && "$6" == 9 ]] || exit 99
      echo "cancelled job log" ;;
    *) exit 99 ;;
  esac'

  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build

  [[ "$status" -eq 0 ]]
  [[ "$output" == "cancelled job log" ]]
}

@test "exits 5 without reading a passing job when no matching failed check exists" {
  stub_cmd gh 'case "$1 $2" in
    "pr checks")
      echo "[{\"name\":\"build\",\"bucket\":\"pass\",\"link\":\"https://github.com/o/r/actions/runs/1/job/2\"},{\"name\":\"other\",\"bucket\":\"fail\",\"link\":\"https://github.com/o/r/actions/runs/5/job/9\"}]"
      exit 1 ;;
    *) touch "$BATS_TEST_TMPDIR/log-requested"; exit 99 ;;
  esac'

  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build

  [[ "$status" -eq 5 ]]
  [[ "$output" == *"no failed or cancelled check named 'build'"* ]]
  [[ ! -e "$BATS_TEST_TMPDIR/log-requested" ]]
}

@test "exits 5 when gh returns no JSON (genuine gh failure)" {
  stub_cmd gh 'exit 1'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 5 ]]
  [[ "$output" == *"no JSON"* ]]
}

@test "surfaces gh's stderr on the no-JSON failure path (not just /dev/null)" {
  # A genuine gh failure prints its cause to stderr and no JSON to stdout. The
  # script must echo that cause rather than discard it, so an auth/rate-limit
  # outage is not misread as a missing check.
  stub_cmd gh 'printf " \t\n"; echo "HTTP 401: Bad credentials (gh auth login)" >&2; exit 1'
  run bash "${SCRIPTS}/fetch_ci_log.sh" 42 build
  [[ "$status" -eq 5 ]]
  [[ "$output" == *"no JSON"* ]]
  [[ "$output" == *"Bad credentials"* ]]
}
