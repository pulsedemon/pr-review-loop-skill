#!/usr/bin/env bats

load test_helper

external_push_causes() {
  sed -n 's/^External push cause: //p' <<<"$output" | paste -sd ' ' -
}

setup() {
  make_tmp_repo
  export LOOP_IDENTITY=null
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1
}

prepare_resume() {
  git remote add origin https://github.com/owner/repo.git
  git branch -m feature
  export FETCH_TEST_GIT
  FETCH_TEST_GIT=$(command -v git)
  export FETCH_TEST_REMOTE
  FETCH_TEST_REMOTE=$(git rev-parse HEAD)
  export FETCH_TEST_ACTIONS="${BATS_TEST_TMPDIR}/actions"
  mkdir -p .git/pr-loop
  jq -n --arg head "$FETCH_TEST_REMOTE" '{
    owner: "owner", repo: "repo", pr_number: 1, head_branch: "feature", initial_head_sha: $head,
    iteration: 0, max_iterations: 2, history: []
  }' >.git/pr-loop/state.json
  stub_cmd gh '
    if [[ "$1" != --version && -n "${FETCH_TEST_TRACE:-}" ]]; then
      { printf gh; printf " [%s]" "$@"; echo; } >> "$FETCH_TEST_TRACE"
    fi
    case "$*" in
      --version) echo "gh version 2.50.0" ;;
      "pr view "*)
        if [[ "${FETCH_TEST_MOVE_REMOTE:-}" == true ]]; then
          echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa > .git/moved-remote
        fi
        printf "%s\tmain\n" "${FETCH_TEST_PR_BRANCH:-feature}" ;;
      "pr checkout "*) echo checkout >> "$FETCH_TEST_ACTIONS" ;;
      *) exit 1 ;;
    esac'
  stub_cmd git '
    case "$1" in
      ls-remote|fetch|pull|checkout)
        if [[ -n "${FETCH_TEST_TRACE:-}" ]]; then
          { printf git; printf " [%s]" "$@"; echo; } >> "$FETCH_TEST_TRACE"
        fi ;;
    esac
    case "$1" in
      ls-remote)
        [[ "$2" == origin && "$3" == refs/pull/1/head ]] || exit 99
        if [[ "${FETCH_TEST_FETCH_FAIL:-}" == true ]]; then exit 1; fi
        if [[ -n "${FETCH_TEST_NEW_STATE:-}" ]]; then
          cp "$FETCH_TEST_NEW_STATE" .git/pr-loop/state.json
        fi
        if [[ -n "${FETCH_TEST_SUFFIX:-}" ]]; then
          printf "%s\t%s\n" "${FETCH_TEST_SUFFIX_SHA:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" \
            refs/heads/topic/refs/pull/1/head
          if [[ "$FETCH_TEST_SUFFIX" == only ]]; then exit 0; fi
        fi
        if [[ -f .git/moved-remote ]]; then
          printf "%s\t%s\n" "$(cat .git/moved-remote)" refs/pull/1/head
        else
          printf "%s\t%s\n" "$FETCH_TEST_REMOTE" refs/pull/1/head
        fi ;;
      fetch)
        if [[ -n "${FETCH_TEST_LOCAL_REMOTE:-}" ]]; then
          shift 2
          exec "$FETCH_TEST_GIT" fetch "$FETCH_TEST_LOCAL_REMOTE" "$@"
        fi
        echo base-ref > .git/FETCH_HEAD ;;
      pull) echo pull >> "$FETCH_TEST_ACTIONS" ;;
      *) exec "$FETCH_TEST_GIT" "$@" ;;
    esac'
}

@test "exits 7 when gh CLI missing" {
  # constrain the subprocess PATH so an installed gh cannot satisfy the check.
  local p
  p="${BATS_TEST_TMPDIR}/empty-path"
  mkdir -p "$p"
  ln -sf /bin/bash "$p/bash"
  ln -sf /usr/bin/git "$p/git"
  PATH="$p" run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 7 ]]
  [[ "$output" == *"gh CLI"* ]]
}

@test "exits 2 on usage error" {
  run bash "${SCRIPTS}/fetch_pr.sh"
  [[ "$status" -eq 2 ]]
}

@test "exits 7 when gh version is too old" {
  stub_cmd gh 'echo "gh version 2.49.2 (2024-05-01)"; exit 0'
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 7 ]]
  [[ "$output" == *"older than required"* ]]
  [[ "$output" == *"2.50.0"* ]]
}

@test "exits 5 on origin mismatch" {
  stub_cmd gh 'echo "gh version 2.50.0 (2024-01-01)"; exit 0'
  git remote add origin https://fixture-user:fixture-password@github.com/other/repo.git
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 5 ]]
  [[ "$output" == *"does not match"* ]]
  [[ "$output" != *"fixture-password"* ]]
}

@test "origin lookup reports the invalid refspec on an existing remote" {
  stub_cmd gh '[[ "$1" == --version ]] || exit 99; echo "gh version 2.50.0"'
  git remote add origin https://github.com/owner/repo.git
  git config remote.origin.fetch invalid:ref:spec
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 4 && "$output" == *"invalid refspec 'invalid:ref:spec'"* ]]
}

@test "exits 5 when origin is a prefixed sibling repo (no substring false-accept)" {
  stub_cmd gh 'echo "gh version 2.50.0 (2024-01-01)"; exit 0'
  git remote add origin https://github.com/owner/repo-internal.git
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 5 ]]
  [[ "$output" == *"does not match"* ]]
}

@test "rejects foreign origin authorities before outbound operations on fresh and resumed runs" {
  prepare_resume
  export FETCH_TEST_TRACE="${BATS_TEST_TMPDIR}/origin-actions"
  local state_file=.git/pr-loop/state.json
  local saved_state="${BATS_TEST_TMPDIR}/saved-state.json"
  local mode origin
  cp "$state_file" "$saved_state"

  for mode in fresh resume; do
    if [[ "$mode" == resume ]]; then
      cp "$saved_state" "$state_file"
    else
      rm "$state_file"
    fi
    for origin in \
      https://evilgithub.com/owner/repo.git \
      https://github.com.evil.example/owner/repo.git \
      https://github.com/evil-owner/repo.git \
      git@github.com:evil-owner/repo.git \
      https://example.com/path/https://github.com/owner/repo.git \
      https://example.com/path@github.com/owner/repo.git \
      https://example.com/github.com/owner/repo.git \
      file:///tmp/github.com/owner/repo.git \
      evil.example:git@github.com:owner/repo.git \
      git@evilgithub.com:owner/repo.git \
      'https://example.com?@github.com/owner/repo.git' \
      'https://example.com#@github.com/owner/repo.git' \
      https://www.github.com/owner/repo.git \
      https://github.com:443/owner/repo.git \
      'https://github.com/owner/repo.git?query' \
      'https://github.com/owner/repo.git#fragment' \
      https://github.com/owner/repo/; do
      echo "$mode: $origin"
      git remote set-url origin "$origin"
      : >"$FETCH_TEST_TRACE"
      run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
      [[ "$status" -eq 5 ]]
      [[ "$output" == *"does not match"* ]]
      [[ ! -s "$FETCH_TEST_TRACE" ]]
      [[ "$(git rev-parse HEAD)" == "$FETCH_TEST_REMOTE" ]]
      [[ "$(git branch --show-current)" == feature ]]
      if [[ "$mode" == resume ]]; then
        cmp "$saved_state" "$state_file"
      else
        [[ ! -e "$state_file" ]]
      fi
    done
  done
}

@test "accepts GitHub transports and optional git suffixes through fresh setup" {
  prepare_resume
  rm .git/pr-loop/state.json
  local origin suffix
  for origin in \
    https://github.com/owner/repo \
    https://user:fake-token@github.com/owner/repo \
    http://github.com/owner/repo \
    ssh://git@github.com/owner/repo \
    ssh://github.com/owner/repo \
    git://github.com/owner/repo \
    git+ssh://git@github.com/owner/repo \
    ssh+git://git@github.com/owner/repo \
    git@github.com:owner/repo; do
    for suffix in '' .git; do
      echo "$origin$suffix"
      git remote set-url origin "$origin$suffix"
      : >"$FETCH_TEST_ACTIONS"
      run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
      [[ "$status" -eq 0 ]]
      [[ "$output" == *"Ready in:"* ]]
      [[ "$(cat "$FETCH_TEST_ACTIONS")" == pull ]]
      [[ "$(git rev-parse HEAD)" == "$FETCH_TEST_REMOTE" ]]
      [[ "$(git branch --show-current)" == feature ]]
      [[ ! -e .git/pr-loop/state.json ]]
    done
  done
}

@test "fresh setup requests the pr checkout from a local branch whose name is not UTF-8" {
  prepare_resume
  rm .git/pr-loop/state.json
  # packed-refs holds the name because macOS rejects it as a loose ref file name.
  printf '%s refs/heads/topic-\351\n' "$FETCH_TEST_REMOTE" >> .git/packed-refs
  git symbolic-ref HEAD "$(printf 'refs/heads/topic-\351')"
  export FETCH_TEST_TRACE="${BATS_TEST_TMPDIR}/trace"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"Switching from 'topic-"$'\xef\xbf\xbd'"' to 'feature'"* ]]
  grep -Fxq 'gh [pr] [checkout] [1] [--repo] [owner/repo]' "$FETCH_TEST_TRACE"
}

@test "accepts gh 2.50.0 and resumes a matching recorded head without checkout or pull" {
  prepare_resume
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "preserves the recorded head when remote moves after validation" {
  prepare_resume
  export FETCH_TEST_MOVE_REMOTE=true
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 ]]
  [[ -f .git/moved-remote ]]
  [[ "$(git rev-parse HEAD)" == "$FETCH_TEST_REMOTE" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "refuses a different current branch on unfinished resume" {
  prepare_resume
  git branch -m elsewhere
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "branch" ]]
  [[ "$(git rev-parse --abbrev-ref HEAD)" == elsewhere ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "rejects an unrecorded local commit before checkout" {
  prepare_resume
  git commit -q --allow-empty -m "local change"
  local head_before
  head_before=$(git rev-parse HEAD)
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "local_head" ]]
  [[ "$output" == *EXTERNAL_PUSH* ]]
  [[ "$(git rev-parse HEAD)" == "$head_before" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "rejects remote movement before fast-forwarding" {
  prepare_resume
  FETCH_TEST_REMOTE=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "remote_head" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "reports both heads when the local and remote heads moved" {
  prepare_resume
  git commit -q --allow-empty -m "local change"
  FETCH_TEST_REMOTE=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "local_head remote_head" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "rejects a failed remote fetch before checkout" {
  prepare_resume
  export FETCH_TEST_FETCH_FAIL=true
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "remote_head" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "refuses a resume whose pr head branch changed" {
  prepare_resume
  FETCH_TEST_PR_BRANCH=renamed run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "branch" ]]
}

@test "routes dirty unfinished state to external push" {
  prepare_resume
  touch untracked.txt
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 ]]
  [[ "$(external_push_causes)" == "dirty_tree" ]]
  [[ "$output" == *EXTERNAL_PUSH* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "preserves setup refusal for a dirty fresh run" {
  prepare_resume
  rm .git/pr-loop/state.json
  touch untracked.txt
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 6 ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "does not resume completed same-pr state" {
  prepare_resume
  jq '.completed_at = "2026-09-10T00:00:00Z" | .initial_head_sha = "old"' \
    .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 ]]
  [[ -e "$FETCH_TEST_ACTIONS" ]]
}

@test "refuses unfinished state for a different pr before checkout" {
  prepare_resume
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 2
  [[ "$status" -eq 8 ]]
  [[ "$output" == *"unfinished loop for a different pr"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "starts fresh over completed state for a different pr" {
  prepare_resume
  jq '.completed_at = "2026-09-10T00:00:00Z" | .initial_head_sha = "old" | .head_branch = "merged"' \
    .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 2
  [[ "$status" -eq 0 ]]
  [[ "$(cat "$FETCH_TEST_ACTIONS")" == pull ]]
}

@test "refuses malformed state before checkout" {
  prepare_resume
  echo '{broken' >.git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 8 ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "refuses inconsistent history before checkout" {
  prepare_resume
  jq '.iteration = 1' .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 8 ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "resume rejects a float in the saved history iteration" {
  prepare_resume
  printf '{"owner":"owner","repo":"repo","pr_number":1,"head_branch":"feature","max_iterations":2,"iteration":1,"history":[{"iteration":1.0,"head_sha_after":"%s"}]}\n' \
    "$FETCH_TEST_REMOTE" > .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 8 && "$output" == *"latest history iteration must match"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "an iteration recorded during the head fetch ends setup locally" {
  prepare_resume
  export FETCH_TEST_NEW_STATE="${BATS_TEST_TMPDIR}/new-state.json"
  jq '.iteration = 1 | .history = [{iteration:1,head_sha_after:.initial_head_sha}]' \
    .git/pr-loop/state.json >"$FETCH_TEST_NEW_STATE"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" == *"selected loop advanced during resume"* ]]
  cmp "$FETCH_TEST_NEW_STATE" .git/pr-loop/state.json
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "a pending summary saved during head lookup routes to recovery" {
  prepare_resume
  export FETCH_TEST_NEW_STATE="${BATS_TEST_TMPDIR}/pending.json"
  jq '.pending_summary = {status: "NO_PROGRESS", body: "<!-- pr-review-loop-summary -->\nstopped"}' \
    .git/pr-loop/state.json >"$FETCH_TEST_NEW_STATE"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 16 ]]
  [[ "$output" == *'Loop iteration: 0'* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "an iteration reserved during head lookup ends setup locally" {
  prepare_resume
  export FETCH_TEST_NEW_STATE="${BATS_TEST_TMPDIR}/reserved.json"
  jq '.iteration_reservation = "active-writer"' \
    .git/pr-loop/state.json >"$FETCH_TEST_NEW_STATE"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" == *"reserved the iteration"* ]]
  cmp "$FETCH_TEST_NEW_STATE" .git/pr-loop/state.json
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "summary supersession refreshes the base and reports the full-panel signal" {
  prepare_resume
  local base
  export FETCH_TEST_LOCAL_REMOTE="${BATS_TEST_TMPDIR}/base.git"
  git init -q --bare "$FETCH_TEST_LOCAL_REMOTE"
  git update-ref refs/remotes/origin/main HEAD
  base=$(git commit-tree 'HEAD^{tree}' -p HEAD -m "advance base")
  git push -q "$FETCH_TEST_LOCAL_REMOTE" "$base:refs/heads/main"
  # a remote tag sharing the base name must not supply the tracking ref.
  git push -q "$FETCH_TEST_LOCAL_REMOTE" "HEAD:refs/tags/main"
  jq '.loop_id = "successor" | .force_full_panel = true' .git/pr-loop/state.json > successor.json
  mv successor.json .git/pr-loop/state.json
  LOOP_IDENTITY='["owner","repo",1,"successor"]' LOOP_ITERATION=0 \
    run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"Force full panel: true"* ]]
  [[ "$(git rev-parse refs/remotes/origin/main)" == "$base" ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "resume fetches a force-pushed base branch" {
  prepare_resume
  local rewritten
  export FETCH_TEST_LOCAL_REMOTE="${BATS_TEST_TMPDIR}/base.git"
  git init -q --bare "$FETCH_TEST_LOCAL_REMOTE"
  git update-ref refs/remotes/origin/main "$(git commit-tree 'HEAD^{tree}' -p HEAD -m "old base")"
  rewritten=$(git commit-tree 'HEAD^{tree}' -p HEAD -m "rewritten base")
  git push -q "$FETCH_TEST_LOCAL_REMOTE" "$rewritten:refs/heads/main"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 ]]
  [[ "$(git rev-parse refs/remotes/origin/main)" == "$rewritten" ]]
}

@test "a replacement loop at the same iteration ends setup locally" {
  prepare_resume
  export FETCH_TEST_NEW_STATE="${BATS_TEST_TMPDIR}/new-state.json"
  jq '.loop_id = "replacement"' .git/pr-loop/state.json >"$FETCH_TEST_NEW_STATE"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" == *"selected loop advanced during resume"* ]]
  cmp "$FETCH_TEST_NEW_STATE" .git/pr-loop/state.json
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "resume ignores FETCH_HEAD written by another fetch" {
  prepare_resume
  git commit -q --allow-empty -m "completed iteration"
  FETCH_TEST_REMOTE=$(git rev-parse HEAD)
  jq --arg latest "$FETCH_TEST_REMOTE" '.iteration = 1 | .history = [{iteration:1,head_sha_after:$latest}]' \
    .git/pr-loop/state.json > .git/selected
  cp .git/selected .git/pr-loop/state.json
  printf '%s\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa > .git/FETCH_HEAD
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"next iteration: 2"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
  local identity completed
  identity=$(sed -n 's/^Loop identity: //p' <<<"$output")
  completed=$(sed -n 's/^Loop iteration: //p' <<<"$output")
  LOOP_IDENTITY="$identity" LOOP_ITERATION="$completed" run bash "${SCRIPTS}/state_init.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"Loop iteration: 1"* ]]
  cmp .git/selected .git/pr-loop/state.json
}

@test "fresh setup and resume identify the checked out branch when a tag shares its name" {
  prepare_resume
  git tag feature
  export FETCH_TEST_TRACE="${BATS_TEST_TMPDIR}/trace"
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"resuming 'feature'"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]

  rm .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"Already on 'feature'"* ]]
  [[ "$(cat "$FETCH_TEST_ACTIONS")" == pull ]]
  grep -Fxq 'git [pull] [--ff-only] [origin] [refs/heads/feature]' "$FETCH_TEST_TRACE"
}

@test "resume accepts the exact pull ref when a suffix match appears first" {
  prepare_resume
  FETCH_TEST_SUFFIX=also run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 && "$output" == *"next iteration: 1"* ]]
}

@test "a suffix match alone cannot verify the pull ref" {
  prepare_resume
  FETCH_TEST_SUFFIX=only FETCH_TEST_SUFFIX_SHA="$FETCH_TEST_REMOTE" \
    run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 12 && "$output" == *"EXTERNAL_PUSH"* ]]
  [[ "$(external_push_causes)" == "remote_head" ]]
}

@test "a bound iteration advanced before fetch cannot be adopted" {
  prepare_resume
  jq '.iteration = 1 | .history = [{iteration:1,head_sha_after:.initial_head_sha}]' \
    .git/pr-loop/state.json > .git/advanced
  cp .git/advanced .git/pr-loop/state.json
  touch dirty
  LOOP_IDENTITY='["owner","repo",1,null]' LOOP_ITERATION=0 \
    run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" != *"Loop iteration:"* ]]
  cmp .git/advanced .git/pr-loop/state.json
}

@test "routes exhausted resume to max iterations before checkout" {
  prepare_resume
  jq '.iteration = 2 | .history = [
    {iteration: 1, head_sha_after: .initial_head_sha},
    {iteration: 2, head_sha_after: .initial_head_sha}
  ]' .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 13 ]]
  [[ "$output" == *MAX_ITERATIONS* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "resume at the cap finishes a required-fix commit without checkout or pull" {
  prepare_resume
  jq '.iteration = 2 | .history = [
    {iteration: 1, head_sha_after: .initial_head_sha},
    {iteration: 2, head_sha_after: .initial_head_sha, fixed_after_approval: true}
  ]' .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 0 ]]
  [[ "$output" == *"Finish fix commit: true"* ]]
  [[ "$output" != *"next iteration:"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "re-emits scope abort before checkout" {
  prepare_resume
  jq '.pr_scope = {user_decision: "abort"}' \
    .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 14 ]]
  [[ "$output" == *SCOPE_SPLIT_RECOMMENDED* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
}

@test "a scope abort leaves the persisted dry-run mode available for Step 5" {
  prepare_resume
  jq '.dry_run = true | .pr_scope = {user_decision: "abort"}' \
    .git/pr-loop/state.json >"${BATS_TEST_TMPDIR}/updated.json"
  cp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 14 && "$output" == *SCOPE_SPLIT_RECOMMENDED* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" ]]
  cmp "${BATS_TEST_TMPDIR}/updated.json" .git/pr-loop/state.json
}

@test "invalid completion markers cannot bypass resume checks" {
  prepare_resume
  for marker in '0' '{}' 'true' 'null' '"invalid"' '"2026-09-10T00:00:00"' '"2026-09-10X00:00+00:00"'; do
    jq --argjson marker "$marker" '.completed_at = $marker' .git/pr-loop/state.json > .git/pr-loop/edited.json
    mv .git/pr-loop/edited.json .git/pr-loop/state.json
    run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
    [[ "$status" -eq 8 ]]
    [[ "$output" == *"completed_at"* ]]
    [[ ! -e "$FETCH_TEST_ACTIONS" ]]
  done
}

@test "stale setup refuses before fetching or changing the branch" {
  prepare_resume
  export FETCH_TEST_TRACE="${BATS_TEST_TMPDIR}/trace"
  local head
  head=$(git rev-parse HEAD)
  jq '.loop_id = "replacement"' .git/pr-loop/state.json > .git/pr-loop/replacement
  mv .git/pr-loop/replacement .git/pr-loop/state.json

  LOOP_IDENTITY='["owner","repo",1,"old"]' LOOP_ITERATION=0 \
    run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" == *"selected loop changed before repository setup"* ]]
  [[ ! -e "$FETCH_TEST_TRACE" && ! -e "$FETCH_TEST_ACTIONS" ]]
  [[ "$(git branch --show-current)" == feature && "$(git rev-parse HEAD)" == "$head" ]]
}

@test "an unbound setup carries the identity from its early scope abort" {
  prepare_resume
  jq '.loop_id = "observed" | .pr_scope = {user_decision:"abort"}' .git/pr-loop/state.json > .git/pr-loop/observed
  mv .git/pr-loop/observed .git/pr-loop/state.json

  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 14 && "$output" == *'Loop identity: ["owner","repo",1,"observed"]'* ]]
  [[ "$output" == *SCOPE_SPLIT_RECOMMENDED* ]]
}

@test "a new unfinished loop during metadata lookup prevents fresh checkout" {
  prepare_resume
  rm .git/pr-loop/state.json
  stub_cmd gh '
    case "$*" in
      --version) echo "gh version 2.50.0" ;;
      "pr view "*)
        cat > .git/pr-loop/replacement <<JSON
{"owner":"owner","repo":"repo","pr_number":2,"loop_id":"new","status":"running","history":[]}
JSON
        mv .git/pr-loop/replacement .git/pr-loop/state.json
        printf "another-pr\tmain\n" ;;
      "pr checkout "*) echo checkout >> "$FETCH_TEST_ACTIONS" ;;
      *) exit 1 ;;
    esac'

  run bash "${SCRIPTS}/fetch_pr.sh" owner repo 1
  [[ "$status" -eq 15 && "$output" == *"unfinished loop appeared before checkout"* ]]
  [[ ! -e "$FETCH_TEST_ACTIONS" && "$(git branch --show-current)" == feature ]]
  jq -e '.pr_number == 2 and .loop_id == "new"' .git/pr-loop/state.json
}
