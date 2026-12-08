# Test helpers for bats. Sourced by every *.bats file via `load test_helper`.
#
# Conventions:
#   - REPO_ROOT points at the skill repo root.
#   - SCRIPTS points at $REPO_ROOT/scripts.
#   - Each test that needs an isolated git repo calls `make_tmp_repo` in setup().
#   - PATH stubs go in $BATS_TEST_TMPDIR/stubs and are prepended to PATH by
#     `stub_cmd <name> <script body>`.

REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
# Physical path, matching install.sh SOURCE_DIR (pwd -P) for marker assertions.
# shellcheck disable=SC2034  # used by *.bats files that `load` this helper
REPO_ROOT_PHYSICAL="$(cd "${REPO_ROOT}" && pwd -P)"

# shellcheck disable=SC2034  # used by *.bats files that `load` this helper
SCRIPTS="${REPO_ROOT}/scripts"

read_markdown_prose() {
  python3 "${REPO_ROOT}/tests/bats/markdown_contracts.py" prose "$@"
}

read_markdown_section() {
  local file="$1" heading="$2" prose
  shift 2
  prose=$(read_markdown_prose "$file" "$@") || return
  extract_markdown_section "$heading" <<<"$prose"
}

# prints only the first section with heading $1. the end check runs first and
# exits, so a duplicate heading later in the file is never appended.
extract_markdown_section() {
  awk -v h="$1" -v include_heading="${2:-false}" '
    BEGIN { level = index(h, " ") }
    active && /^#+ / && index($0, " ") <= level { exit }
    $0 == h { active = 1; if (include_heading == "true") print; next }
    active { print }
  '
}

read_markdown_bash() {
  python3 "${REPO_ROOT}/tests/bats/markdown_contracts.py" bash "$@"
}

write_markdown_prose_files() {
  python3 "${REPO_ROOT}/tests/bats/markdown_contracts.py" prose-files "$@"
}

read_markdown_table() {
  python3 "${REPO_ROOT}/tests/bats/markdown_contracts.py" table "$@"
}

read_markdown_links() {
  python3 "${REPO_ROOT}/tests/bats/markdown_contracts.py" links "$@"
}

# echo the absolute path of each reviewer file in a personas_manifest.py list.
reviewer_manifest_paths() {
  local f
  while read -r f; do
    printf '%s\n' "${REPO_ROOT}/reviewers/${f}"
  done < <(python3 "${SCRIPTS}/personas_manifest.py" --list "$1")
}

# resolve the first active link in the requested section, or in the whole file.
resolve_markdown_link() {
  local source="$1" basename="$2" heading="${3:-}" index="${4:-}"
  local filter='[.[$source][] | select(.basename == $name and ($heading == "" or .section == $heading))][0].destination // empty'
  if [[ -n "$index" ]]; then
    jq -r --arg source "$source" --arg name "$basename" --arg heading "$heading" "$filter" "$index"
  else
    local links
    links=$(read_markdown_links "$source") || return
    jq -r --arg source "$source" --arg name "$basename" --arg heading "$heading" "$filter" <<<"$links"
  fi
}

# isolate a fixture repo from the user's global git config. an inherited
# commit.gpgsign=true would block every fixture commit.
git_test_config() {
  git -C "$1" config user.email "test@example.com"
  git -C "$1" config user.name "test"
  git -C "$1" config commit.gpgsign false
}

# Create a fresh temp git repo under BATS_TEST_TMPDIR/repo and cd into it.
# Initializes an empty commit on branch "main" so HEAD is valid.
make_tmp_repo() {
  local dir="${1:-${BATS_TEST_TMPDIR}/repo}"
  mkdir -p "$dir"
  cd "$dir" || return 1
  git init -q -b main
  git_test_config .
  git config tag.gpgsign false
  git commit -q --allow-empty -m "init"
}

# Copy the skill repo into a temp dir for tests that mutate skill files
# (e.g. corrupting a schema, stripping a version) and then run a script
# against the copy. Excludes dev-only trees: chiefly the 50 MB .venv,
# but also .git and lint caches, none of which any skill script reads.
# A plain `cp -r "$REPO_ROOT"` copies all of it and dominates those tests'
# runtime. Defaults the destination to $BATS_TEST_TMPDIR/skill.
#
# Pass --git to give the copy its own fresh .git: needed when a script run
# against the copy resolves its root via `git rev-parse --show-toplevel`
# (e.g. scripts/regen-check.sh). Without it, git would walk up out of
# the copy and find the real repo, defeating the isolation.
#   copy_skill_tree                  # -> $BATS_TEST_TMPDIR/skill
#   copy_skill_tree "$dest"
#   copy_skill_tree --git "$dest"
copy_skill_tree() {
  local with_git=0
  if [[ "${1:-}" == "--git" ]]; then
    with_git=1
    shift
  fi
  local dest="${1:-${BATS_TEST_TMPDIR}/skill}"
  mkdir -p "$dest"
  # `.git` (no trailing slash) excludes the entry whether it is a directory
  # (normal clone) or a file (a git worktree's gitdir pointer). A trailing
  # slash would match only the directory form and leak the worktree pointer.
  # Generated from manifests/dev-trees.yaml; an array rather than inline flags
  # because a cog marker inside a backslash-continued command would terminate
  # the continuation.
  # [[[cog: dev_trees_rsync ]]]
  local excludes=(
    --exclude='.git'
    --exclude='.venv/'
    --exclude='.pytest_cache/'
    --exclude='.ruff_cache/'
    --exclude='.worktrees/'
    --exclude='worktrees/'
    --exclude='__pycache__/'
    --exclude='.DS_Store'
    --exclude='.claude/'
    --exclude='.superpowers/'
  )
  # [[[end]]]
  # trailing slash on src: copy contents into dest, not nested under it.
  rsync -a "${excludes[@]}" "${REPO_ROOT}/" "${dest}/"
  if ((with_git == 1)); then
    git -C "$dest" init -q
    git_test_config "$dest"
    git -C "$dest" add -A
    git -C "$dest" commit -q -m "snapshot" >/dev/null
  fi
}

# Add a stub on PATH. Writes an executable script with the given body and
# prepends its directory to PATH for the rest of the test.
#   stub_cmd gh 'echo "stubbed gh: $*"; exit 0'
stub_cmd() {
  local name="$1"
  local body="$2"
  local stubdir="${BATS_TEST_TMPDIR}/stubs"
  mkdir -p "$stubdir"
  local guard=""
  # helpers must clear these, or gh formats its JSON for a terminal.
  [[ "$name" != gh ]] || guard='[[ -z "${GH_FORCE_TTY+x}${CLICOLOR_FORCE+x}" ]] || { echo "terminal formatting reached gh" >&2; exit 97; }'
  cat >"${stubdir}/${name}" <<EOF
#!/usr/bin/env bash
${guard}
${body}
EOF
  chmod +x "${stubdir}/${name}"
  PATH="${stubdir}:${PATH}"
  export PATH
}

# validate a state file against templates/state.schema.json. prints one
# `loc: message` line per error to stderr, sorted by location; tests match it.
validate_state() {
  python3 - "${REPO_ROOT}/templates/state.schema.json" "$1" <<'PY'
import json, sys
from jsonschema import Draft202012Validator
schema = json.load(open(sys.argv[1]))
data = json.load(open(sys.argv[2]))
errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.absolute_path))
if errors:
    for e in errors:
        loc = "/".join(str(p) for p in e.absolute_path) or "<root>"
        print(f"{loc}: {e.message}", file=sys.stderr)
    sys.exit(1)
PY
}

# pipe a reviewer JSON payload into a skill tree's validate_reviewer_output.py.
#   validate_reviewer_json "$payload" [skill_root] [--reviewer <name>]
validate_reviewer_json() {
  printf '%s' "$1" | python3 "${2:-$REPO_ROOT}/scripts/validate_reviewer_output.py" "${@:3}"
}

# create <dir> holding symlinks to only the named commands found on PATH, for
# tests that run a script under PATH="<dir>" to simulate missing tools.
restricted_path() {
  local dir="$1" cmd
  shift
  mkdir -p "$dir"
  for cmd in "$@"; do
    if command -v "$cmd" >/dev/null 2>&1; then
      ln -sf "$(command -v "$cmd")" "$dir/$cmd"
    fi
  done
}

# Shared sonar prerequisite tests. Accepts the script path relative to $SCRIPTS.
# Usage in a @test: assert_sonar_exits_2_missing_cli "fetch_sonar.sh"
# shellcheck disable=SC2154  # $status and $output are set by bats `run`
assert_sonar_exits_2_missing_cli() {
  local script="$1"
  local p="${BATS_TEST_TMPDIR}/no-sonar"
  restricted_path "$p" bash git jq sed awk grep dirname cat
  PATH="$p" run bash "${SCRIPTS}/${script}" 42
  [[ "$status" -eq 2 ]]
  [[ "$output" == *"sonar"* ]]
}

# shellcheck disable=SC2154  # $status is set by bats `run`
assert_sonar_exits_3_not_authenticated() {
  local script="$1"
  stub_cmd sonar 'case "$1" in
    "auth")
      if [[ "$2" == "status" ]]; then exit 1; fi ;;
  esac
  exit 1'
  run bash "${SCRIPTS}/${script}" 42
  [[ "$status" -eq 3 ]]
}

# shellcheck disable=SC2154  # $status is set by bats `run`
assert_sonar_exits_1_usage_error() {
  local script="$1"
  run bash "${SCRIPTS}/${script}"
  [[ "$status" -eq 1 ]]
}

# Extract one SKILL.md section by its `#### <id>.` heading, stopping at the
# next `####`. §4a.1 and §4b carry near-identical batching sentences, so a
# whole-file grep cannot tell which one it matched: an alternation like
# `(that phase|a reviewer phase)` is satisfied by either section alone.
#
# The heading is matched as `#### <id>. ` including the trailing space, which
# makes the id exact in both directions:
#   - `4a` must not open at `#### 4a.` and then swallow §4a.1, which would let
#     wording sitting in §4a satisfy §4a.1's pins;
#   - `4a.1` must not open at `#### 4a.1.1.`, which would keep a caller's
#     non-empty check green after §4a.1 was renamed out from under it.
# A nested id has a digit where the separator space belongs, so it fails.
_skill_section() {
  awk -v want="#### $1. " '
    substr($0, 1, length(want)) == want { capturing = 1; print; next }
    capturing && /^#### / { capturing = 0 }
    capturing { print }
  ' "${REPO_ROOT}/SKILL.md"
}
