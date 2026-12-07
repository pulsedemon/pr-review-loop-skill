#!/usr/bin/env bats

load test_helper

# the worktree is registered in a throwaway snapshot of the skill tree, so the
# real checkout is never touched and bats' tmpdir cleanup removes both.
setup() {
  SOURCE_REPO="${BATS_TEST_TMPDIR}/source"
  WORKTREE_PATH="${BATS_TEST_TMPDIR}/worktree"
  DEST_PATH="${BATS_TEST_TMPDIR}/copied-skill"
  copy_skill_tree --git "${SOURCE_REPO}"
}

@test "copy_skill_tree excludes .git when the source repo is a worktree" {
  run git -C "${SOURCE_REPO}" worktree add --detach "${WORKTREE_PATH}" HEAD
  [ "$status" -eq 0 ]
  [ -f "${WORKTREE_PATH}/.git" ]

  run bash -c '
    set -euo pipefail
    export BATS_TEST_DIRNAME="$1/tests/bats"
    export BATS_TEST_TMPDIR="$2"
    # shellcheck source=/dev/null
    source "$1/tests/bats/test_helper.bash"
    copy_skill_tree "$3"
  ' bash "${WORKTREE_PATH}" "${BATS_TEST_TMPDIR}/subtmp" "${DEST_PATH}"
  [ "$status" -eq 0 ]
  [ ! -e "${DEST_PATH}/.git" ]
}
