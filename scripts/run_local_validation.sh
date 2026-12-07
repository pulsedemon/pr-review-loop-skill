#!/usr/bin/env bash
# run_local_validation.sh: detect repo stack and run its static checks (lint,
# typecheck, vet). It runs no tests; §4f runs the tests covering the change per
# docs/local-validation.md.
#
# Usage:
#   run_local_validation.sh
#
# Exits:
#   0  - all detected validators passed (or nothing to run for a recognized stack;
#        a "# skip: <stack>: no static checks to run" line says so)
#   1  - harness/setup error: cwd not a repo, internal error, or a stack was
#        detected (package.json, go.mod, Cargo.toml, Gemfile) but its toolchain
#        is not on PATH. Treated as SETUP_ERROR by
#        the caller: a false-green is worse than a clear failure.
#   2  - no recognized stack (treat as soft pass; skill should log and continue)
#   3  - a validator failed; tail of its output is on stderr, all of it in the
#        output file
#
# stderr carries a "# stack: <name>" line per detected stack, then either
# "# pass: <command>" per success or "# fail: <command> (exit <N>)" plus the
# last 50 lines of stdout/stderr from the failing command and a
# "# full output: <path>" line. That file is <git-dir>/pr-loop/last_validation_output.log;
# each run deletes it first, then appends every failing command's complete output.
# Stdout is silent on success and emits the failing command name on failure.

set -euo pipefail

if ! git rev-parse --is-inside-work-tree >/dev/null; then
  echo "ERROR: not inside a git repository." >&2
  exit 1
fi

ROOT=$(git rev-parse --show-toplevel) || {
  echo "ERROR: Git root lookup failed (exit $?)." >&2
  exit 1
}
cd "$ROOT" || exit 1

GIT_DIR=$(git rev-parse --absolute-git-dir) || {
  echo "ERROR: Git directory lookup failed (exit $?)." >&2
  exit 1
}
OUTPUT_FILE="${GIT_DIR}/pr-loop/last_validation_output.log"
if ! mkdir -p "${GIT_DIR}/pr-loop" || ! rm -f "$OUTPUT_FILE"; then
  echo "# setup-error: cannot reset $OUTPUT_FILE" >&2
  exit 1
fi

# Capture combined stdout+stderr of a command and echo a one-line pass/fail
# marker to stderr. On failure, append the whole output to OUTPUT_FILE and tail
# its last 50 lines to stderr. Returns the command's exit code.
run_check() {
  local desc="$1"
  shift
  local out rc
  out=$("$@" 2>&1)
  rc=$?
  if [[ "$rc" -eq 0 ]]; then
    echo "# pass: $desc" >&2
    return 0
  fi
  if ! printf '# fail: %s (exit %s)\n%s\n# end fail: %s\n' "$desc" "$rc" "$out" "$desc" >>"$OUTPUT_FILE"; then
    echo "# setup-error: cannot write $OUTPUT_FILE" >&2
    exit 1
  fi
  echo "# fail: $desc (exit $rc)" >&2
  echo "$out" | tail -n 50 >&2
  echo "# full output: $OUTPUT_FILE" >&2
  echo "# end fail: $desc" >&2
  return "$rc"
}

DETECTED=0
FIRST_FAIL=""

note_fail() {
  if [[ -z "$FIRST_FAIL" ]]; then
    FIRST_FAIL="$1"
  fi
}

# ---- Node / JS ----
if [[ -f package.json ]]; then
  DETECTED=$((DETECTED + 1))
  echo "# stack: node" >&2
  # If jq is available, validate package.json's structure once. A malformed
  # package.json or non-object .scripts otherwise slips past the yarn branch's
  # `jq -e .scripts[$s]` test (any jq error → "script absent" → silent skip),
  # while npm/pnpm would fail loudly. Treat both cases as setup errors.
  if command -v jq >/dev/null 2>&1; then
    if ! jq -e '.' package.json >/dev/null 2>&1; then
      echo "# setup-error: package.json is not valid JSON" >&2
      exit 1
    fi
    scripts_type=$(jq -r '.scripts | type' package.json)
    if [[ "$scripts_type" != "object" && "$scripts_type" != "null" ]]; then
      echo "# setup-error: package.json .scripts must be an object (got $scripts_type)" >&2
      exit 1
    fi
  fi
  PM=""
  if [[ -f pnpm-lock.yaml ]]; then
    if command -v pnpm >/dev/null 2>&1; then
      PM=pnpm
    else
      echo "# setup-error: pnpm-lock.yaml present but pnpm not on PATH; refusing to fall back to npm" >&2
      exit 1
    fi
  elif [[ -f yarn.lock ]]; then
    if command -v yarn >/dev/null 2>&1; then
      PM=yarn
    else
      echo "# setup-error: yarn.lock present but yarn not on PATH; refusing to fall back to npm" >&2
      exit 1
    fi
  elif command -v npm >/dev/null 2>&1; then
    PM=npm
  fi
  if [[ -z "$PM" ]]; then
    echo "# setup-error: node stack detected but no package manager on PATH" >&2
    exit 1
  fi
  # yarn does not honor `--if-present`, so script presence is read with jq.
  if [[ "$PM" == "yarn" ]] && ! command -v jq >/dev/null 2>&1; then
    echo "# setup-error: yarn stack detected but jq not on PATH; cannot tell which scripts exist" >&2
    exit 1
  fi
  run_node_script() {
    local script="$1"
    if [[ "$PM" == "yarn" ]]; then
      if ! jq -e --arg s "$script" '.scripts[$s] // empty' package.json >/dev/null 2>&1; then
        echo "# skip: no \"$script\" script in package.json" >&2
        return 0
      fi
      run_check "$PM $script" "$PM" "$script" || note_fail "$PM $script"
    else
      # --if-present goes before the script name; pnpm forwards later flags to the script.
      run_check "$PM run $script" "$PM" run --if-present "$script" || note_fail "$PM run $script"
    fi
  }
  run_node_script lint
  run_node_script typecheck
fi

# ---- Python ----
if [[ -f pyproject.toml || -f setup.py || -f setup.cfg ]]; then
  DETECTED=$((DETECTED + 1))
  echo "# stack: python" >&2
  PY_RAN=0
  PY_REASONS=()
  if command -v ruff >/dev/null 2>&1; then
    PY_RAN=1
    run_check "ruff check" ruff check . || note_fail "ruff check"
  else
    PY_REASONS+=("ruff not on PATH")
  fi
  if command -v mypy >/dev/null 2>&1; then
    mypy_files=()
    [[ -f pyproject.toml ]] && mypy_files+=(pyproject.toml)
    [[ -f mypy.ini ]] && mypy_files+=(mypy.ini)
    [[ -f setup.cfg ]] && mypy_files+=(setup.cfg)
    if ((${#mypy_files[@]} > 0)) && grep -q '\[tool\.mypy\]\|\[mypy\]' ${mypy_files[@]+"${mypy_files[@]}"}; then
      PY_RAN=1
      run_check "mypy" mypy . || note_fail "mypy"
    else
      PY_REASONS+=("mypy installed but no [mypy]/[tool.mypy] section in pyproject.toml/mypy.ini/setup.cfg")
    fi
  else
    PY_REASONS+=("mypy not on PATH")
  fi
  if [[ "$PY_RAN" -eq 0 ]]; then
    echo "# skip: python: no static checks to run (${PY_REASONS[*]+"${PY_REASONS[*]}"})" >&2
  fi
fi

# ---- Go ----
if [[ -f go.mod ]]; then
  DETECTED=$((DETECTED + 1))
  echo "# stack: go" >&2
  if ! command -v go >/dev/null 2>&1; then
    echo "# setup-error: go.mod present but go not on PATH" >&2
    exit 1
  fi
  run_check "go vet ./..." go vet ./... || note_fail "go vet"
fi

# ---- Rust ----
if [[ -f Cargo.toml ]]; then
  DETECTED=$((DETECTED + 1))
  echo "# stack: rust" >&2
  if ! command -v cargo >/dev/null 2>&1; then
    echo "# setup-error: Cargo.toml present but cargo not on PATH" >&2
    exit 1
  fi
  if cargo clippy --help >/dev/null 2>&1; then
    run_check "cargo clippy" cargo clippy --no-deps -- -D warnings || note_fail "cargo clippy"
  else
    run_check "cargo check" cargo check --all-targets --quiet || note_fail "cargo check"
  fi
fi

# ---- Ruby ----
if [[ -f Gemfile ]]; then
  DETECTED=$((DETECTED + 1))
  echo "# stack: ruby" >&2
  if ! command -v bundle >/dev/null 2>&1; then
    echo "# setup-error: Gemfile present but bundle not on PATH" >&2
    exit 1
  fi
  if [[ -f .rubocop.yml ]]; then
    run_check "bundle exec rubocop" bundle exec rubocop || note_fail "rubocop"
  else
    echo "# skip: ruby: no static checks to run (no .rubocop.yml)" >&2
  fi
fi

if [[ "$DETECTED" -eq 0 ]]; then
  echo "# no recognized stack" >&2
  exit 2
fi

if [[ -n "$FIRST_FAIL" ]]; then
  # Any validator failure maps to exit 3; stdout carries the first failing name.
  echo "$FIRST_FAIL"
  exit 3
fi

exit 0
