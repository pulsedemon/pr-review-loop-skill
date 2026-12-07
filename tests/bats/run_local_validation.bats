#!/usr/bin/env bats

load test_helper

setup() {
  make_tmp_repo
}

@test "exits 2 when no recognized stack" {
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"no recognized stack"* ]]
}

@test "node stack does not run the test script" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "test": "touch TEST_RAN && exit 1", "lint": "exit 0" } }
EOF
  if ! command -v npm >/dev/null 2>&1; then skip "npm not installed"; fi
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ ! -e TEST_RAN ]]
  [[ "$output" != *"run test"* ]]
}

@test "node stack with failing lint exits 3" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "lint": "echo BOOM && exit 1" } }
EOF
  if ! command -v npm >/dev/null 2>&1; then skip "npm not installed"; fi
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"# fail: npm run lint"* ]]
}

@test "exits 1 outside a git repo" {
  cd "${BATS_TEST_TMPDIR}"
  rm -rf not-a-repo
  mkdir not-a-repo
  cd not-a-repo
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
}

@test "Git metadata directory reports a validation setup error before detection" {
  cd .git
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 && "$output" == *"Git root lookup failed (exit 128)"* ]]
  [[ "$output" == *"must be run in a work tree"* ]]
}

@test "node stack with no PM on PATH is a setup error (exit 1)" {
  cat > package.json <<'EOF'
{ "name": "t" }
EOF
  git add package.json
  git commit -q -m "add package.json"
  # Empty PATH so no PM can be found, but keep coreutils available via absolute
  # paths the script already uses (git is resolved via the repo, command builtin
  # works without PATH for itself, etc.).
  local p="${BATS_TEST_TMPDIR}/no-pm"
  restricted_path "$p" bash git sed awk grep mkdir rm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"setup-error"* ]]
}

@test "pnpm-lock.yaml without pnpm is a setup error (exit 1)" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "test": "exit 0" } }
EOF
  : > pnpm-lock.yaml
  git add package.json pnpm-lock.yaml
  git commit -q -m "add lockfile"
  local p="${BATS_TEST_TMPDIR}/no-pnpm"
  # provide npm and friends but NOT pnpm; the script must refuse to fall back to npm.
  restricted_path "$p" bash git sed awk grep mkdir rm npm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"pnpm-lock.yaml"* ]]
}

@test "yarn.lock without yarn is a setup error (exit 1)" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "test": "exit 0" } }
EOF
  : > yarn.lock
  git add package.json yarn.lock
  git commit -q -m "add yarn lockfile"
  local p="${BATS_TEST_TMPDIR}/no-yarn"
  # provide npm but NOT yarn; the script must refuse to fall back to npm.
  restricted_path "$p" bash git sed awk grep mkdir rm npm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"yarn.lock"* ]]
}

@test "python stack does not run pytest" {
  : > pyproject.toml
  stub_cmd pytest 'touch "$PWD/PYTEST_RAN"; exit 1'
  stub_cmd ruff 'exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ ! -e PYTEST_RAN ]]
  [[ "$output" == *"# pass: ruff check"* ]]
}

@test "python stack with failing ruff exits 3" {
  : > pyproject.toml
  stub_cmd ruff 'echo BOOM; exit 1'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"# fail: ruff check"* ]]
}

@test "a failing validator's full output reaches the reported file past the stderr tail" {
  bats_require_minimum_version 1.5.0
  : > pyproject.toml
  stub_cmd ruff '
    for i in $(seq 1 80); do echo "FAILED tests/test_mod.py::test_case_$i"; done
    echo "=== 80 failed ==="
    exit 1
  '
  run --separate-stderr bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$stderr" != *"test_case_1"$'\n'* ]]
  local file
  file=$(sed -n 's/^# full output: //p' <<<"$stderr")
  [[ "$file" == "$(git rev-parse --absolute-git-dir)/pr-loop/last_validation_output.log" ]]
  local i
  for i in $(seq 1 80); do
    grep -qxF "FAILED tests/test_mod.py::test_case_$i" "$file"
  done
}

@test "each run replaces the previous run's full output" {
  : > pyproject.toml
  stub_cmd ruff 'echo FIRST_RUN; exit 1'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  stub_cmd ruff 'echo SECOND_RUN; exit 1'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  local file
  file="$(git rev-parse --absolute-git-dir)/pr-loop/last_validation_output.log"
  grep -qx SECOND_RUN "$file"
  run grep -c FIRST_RUN "$file"
  [[ "$output" == 0 ]]
}

@test "python stack with only pytest passes with a skip marker" {
  : > pyproject.toml
  git add pyproject.toml
  git commit -q -m "add pyproject.toml"
  local p="${BATS_TEST_TMPDIR}/no-py"
  restricted_path "$p" bash git sed awk grep mkdir rm
  printf '#!/usr/bin/env bash\ntouch "$PWD/PYTEST_RAN"; exit 1\n' > "$p/pytest"
  chmod +x "$p/pytest"
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ ! -e PYTEST_RAN ]]
  [[ "$output" == *"# skip: python: no static checks to run"* ]]
  [[ "$output" == *"ruff not on PATH"* ]]
  [[ "$output" == *"mypy not on PATH"* ]]
}

@test "python stack: mypy runs when [tool.mypy] section present" {
  cat > pyproject.toml <<'EOF'
[tool.mypy]
strict = true
EOF
  stub_cmd mypy 'exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"pass: mypy"* ]]
}

@test "python stack: mypy skipped when no [tool.mypy] section" {
  cat > pyproject.toml <<'EOF'
[project]
name = "x"
EOF
  # mypy stubbed to fail; if it were called, the overall run would exit 3.
  stub_cmd mypy 'echo "should not be called"; exit 1'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" != *"pass: mypy"* ]]
  [[ "$output" != *"fail: mypy"* ]]
}

@test "go stack with go not on PATH is a setup error (exit 1)" {
  : > go.mod
  git add go.mod
  git commit -q -m "add go.mod"
  local p="${BATS_TEST_TMPDIR}/no-go"
  restricted_path "$p" bash git sed awk grep mkdir rm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"go.mod present but go not on PATH"* ]]
}

@test "go stack runs go vet and not go test" {
  : > go.mod
  local argv="${BATS_TEST_TMPDIR}/go.argv"
  stub_cmd go "echo \"\$*\" >> '${argv}'"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$(cat "$argv")" == "vet ./..." ]]
}

@test "go stack with failing go vet exits 3" {
  : > go.mod
  stub_cmd go 'echo BOOM; exit 1'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"# fail: go vet"* ]]
}

@test "rust stack with cargo not on PATH is a setup error (exit 1)" {
  : > Cargo.toml
  git add Cargo.toml
  git commit -q -m "add Cargo.toml"
  local p="${BATS_TEST_TMPDIR}/no-cargo"
  restricted_path "$p" bash git sed awk grep mkdir rm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"Cargo.toml present but cargo not on PATH"* ]]
}

@test "rust stack does not run cargo test" {
  : > Cargo.toml
  local argv="${BATS_TEST_TMPDIR}/cargo.argv"
  stub_cmd cargo "echo \"\$*\" >> '${argv}'"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  grep -qx 'clippy --no-deps -- -D warnings' "$argv"
  run grep -c '^test' "$argv"
  [[ "$output" == 0 ]]
}

@test "rust stack without clippy runs cargo check" {
  : > Cargo.toml
  local argv="${BATS_TEST_TMPDIR}/cargo.argv"
  stub_cmd cargo "[[ \"\$1\" == clippy ]] && exit 1
echo \"\$*\" >> '${argv}'
echo BOOM; exit 1"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"# fail: cargo check"* ]]
  [[ "$(cat "$argv")" == "check --all-targets --quiet" ]]
}

@test "ruby stack with bundle not on PATH is a setup error (exit 1)" {
  : > Gemfile
  git add Gemfile
  git commit -q -m "add Gemfile"
  local p="${BATS_TEST_TMPDIR}/no-bundle"
  restricted_path "$p" bash git sed awk grep mkdir rm
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"Gemfile present but bundle not on PATH"* ]]
}

@test "ruby stack with a spec dir runs rubocop and not rspec" {
  : > Gemfile
  mkdir spec
  : > .rubocop.yml
  local argv="${BATS_TEST_TMPDIR}/bundle.argv"
  stub_cmd bundle "echo \"\$*\" >> '${argv}'"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$(cat "$argv")" == "exec rubocop" ]]
}

@test "ruby stack without .rubocop.yml passes with a skip marker" {
  : > Gemfile
  mkdir spec
  local argv="${BATS_TEST_TMPDIR}/bundle.argv"
  stub_cmd bundle "echo \"\$*\" >> '${argv}'; exit 1"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"# skip: ruby: no static checks to run"* ]]
  [[ ! -e "$argv" ]]
}

@test "rust stack: clippy runs and is reported on pass" {
  : > Cargo.toml
  stub_cmd cargo 'exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"pass: cargo clippy"* ]]
}

@test "rust stack: clippy failure exits 3" {
  : > Cargo.toml
  stub_cmd cargo '
if [[ "$1" == "clippy" && "$2" == "--no-deps" ]]; then echo "warn"; exit 1; fi
exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"cargo clippy"* ]]
}

@test "ruby stack: rubocop failure exits 3" {
  : > Gemfile
  mkdir spec
  : > .rubocop.yml
  stub_cmd bundle '
if [[ "$1" == "exec" && "$2" == "rubocop" ]]; then echo "offense"; exit 1; fi
exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 3 ]]
  [[ "$output" == *"rubocop"* ]]
}

@test "node stack: lint and typecheck scripts are invoked" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "test": "exit 0", "lint": "exit 0", "typecheck": "exit 0" } }
EOF
  if ! command -v npm >/dev/null 2>&1; then skip "npm not installed"; fi
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"pass: npm run lint"* ]]
  [[ "$output" == *"pass: npm run typecheck"* ]]
}

@test "pnpm stack passes --if-present before the script name" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "typecheck": "tsc" } }
EOF
  : > pnpm-lock.yaml
  local argv="${BATS_TEST_TMPDIR}/pnpm.argv"
  # real pnpm forwards a flag after the script name to the script itself.
  stub_cmd pnpm "echo \"\$*\" >> '${argv}'
for arg in \"\${@:3}\"; do
  if [[ \"\$arg\" == --if-present ]]; then echo \"TS5023: Unknown compiler option '--if-present'\" >&2; exit 1; fi
done
exit 0"
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  grep -qx 'run --if-present typecheck' "$argv"
}

@test "node stack: malformed package.json is a setup error (exit 1)" {
  if ! command -v jq >/dev/null 2>&1; then skip "jq not installed"; fi
  printf '{not json' > package.json
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"package.json is not valid JSON"* ]]
}

@test "node stack: non-object .scripts is a setup error (exit 1)" {
  if ! command -v jq >/dev/null 2>&1; then skip "jq not installed"; fi
  cat > package.json <<'EOF'
{ "name": "t", "scripts": "oops" }
EOF
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"scripts must be an object"* ]]
}

@test "python stack: mypy runs when setup.cfg has [mypy] section" {
  : > pyproject.toml
  cat > setup.cfg <<'EOF'
[mypy]
ignore_missing_imports = True
EOF
  stub_cmd mypy 'exit 0'
  run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"pass: mypy"* ]]
}

@test "python stack: mypy installed but no config reports config-skip" {
  : > pyproject.toml
  git add pyproject.toml
  git commit -q -m "add pyproject.toml without mypy config"
  local p="${BATS_TEST_TMPDIR}/mypy-no-cfg"
  restricted_path "$p" bash git sed awk grep mkdir rm
  cat > "$p/mypy" <<'EOFM'
#!/usr/bin/env bash
exit 0
EOFM
  chmod +x "$p/mypy"
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"# skip: python: no static checks to run"* ]]
  [[ "$output" == *"mypy installed but no [mypy]/[tool.mypy] section"* ]]
  [[ "$output" == *"ruff not on PATH"* ]]
  [[ "$output" != *"pass: mypy"* ]]
}

@test "yarn stack without jq is a setup error (exit 1)" {
  cat > package.json <<'EOF'
{ "name": "t", "scripts": { "test": "exit 0" } }
EOF
  : > yarn.lock
  git add package.json yarn.lock
  git commit -q -m "add yarn lockfile"
  local p="${BATS_TEST_TMPDIR}/yarn-no-jq"
  # restricted PATH: coreutils + a yarn stub, but no jq
  restricted_path "$p" bash git sed awk grep mkdir rm
  cat > "$p/yarn" <<'EOFY'
#!/usr/bin/env bash
exit 0
EOFY
  chmod +x "$p/yarn"
  PATH="$p" run bash "${SCRIPTS}/run_local_validation.sh"
  [[ "$status" -eq 1 ]]
  [[ "$output" == *"setup-error"* ]]
  [[ "$output" == *"jq not on PATH"* ]]
}
