#!/usr/bin/env bats
# tests/bats/test_append_metric.bats — cover scripts/append_metric.py.

load test_helper

setup() {
  make_tmp_repo
}

write_metric() {
  PYTHONPATH="$SCRIPTS" python3 -c '
import json
import sys

from append_metric import append_record

raise SystemExit(append_record(json.loads(sys.argv[1])))
' "$1"
}

@test "appends a single line for a single object" {
  write_metric '{"kind":"iteration","iteration":1}'
  [ "$?" -eq 0 ]
  run wc -l < .git/pr-loop/metrics.jsonl
  [ "$status" -eq 0 ]
  # exact equality (after trimming whitespace) — `=~ 1` would also accept 10, 11, 21, ...
  [ "${output// /}" = "1" ]
}

@test "two invocations produce two lines" {
  write_metric '{"kind":"iteration","iteration":1}'
  write_metric '{"kind":"iteration","iteration":2}'
  run wc -l < .git/pr-loop/metrics.jsonl
  [ "${output// /}" = "2" ]
}

@test "exits 1 outside a git repo" {
  cd "${BATS_TEST_TMPDIR}"
  mkdir -p outside
  cd outside
  run write_metric '{}'
  [ "$status" -eq 1 ]
}

@test "creates .git/pr-loop/ if missing" {
  [ ! -d .git/pr-loop ]
  write_metric '{}'
  [ -d .git/pr-loop ]
  [ -f .git/pr-loop/metrics.jsonl ]
}

@test "rejects NaN constant with exit 2" {
  # json.loads accepts NaN by default; downstream jq cannot parse it, so we
  # must reject it loudly rather than write an unparseable line.
  run write_metric '{"v": NaN}'
  [ "$status" -eq 2 ]
}

@test "rejects Infinity constant with exit 2" {
  run write_metric '{"v": Infinity}'
  [ "$status" -eq 2 ]
}

@test "round-trips non-ASCII payload under LANG=C" {
  LANG=C LC_ALL=C run write_metric '{"label":"\u2728 ok"}'
  [ "$status" -eq 0 ]
  run jq -r '.label' < .git/pr-loop/metrics.jsonl
  [ "$status" -eq 0 ]
  [ "$output" = "✨ ok" ]
}
