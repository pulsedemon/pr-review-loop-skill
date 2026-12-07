#!/usr/bin/env bats
# tests/bats/test_reply_pr_comments.bats: idempotent, marker-tagged reply poster.
# hermetic fake gh on PATH; persists remote comments and records mutations.

load test_helper

setup() {
  TMP="$(mktemp -d)"
  FAKEBIN="$TMP/bin"
  mkdir -p "$FAKEBIN"
  export REMOTE_COMMENTS="$TMP/remote-comments.json"
  export REMOTE_REVIEWS="$TMP/remote-reviews.json"
  export CURRENT_USER_FILE="$TMP/current-user"
  export MUTATION_LOG="$TMP/mutations.jsonl"
  export AUTH_FAIL="$TMP/auth-fail"
  export SCAN_FAIL="$TMP/scan-fail"
  export POST_FAIL="$TMP/post-fail"
  export PATCH_FAIL="$TMP/patch-fail"
  export ARGV_LOG="$TMP/argv.log"
  export REAL_JQ
  REAL_JQ="$(command -v jq)"
  export GH_FORCE_TTY=1 CLICOLOR_FORCE=1
  printf 'loop-author\n' > "$CURRENT_USER_FILE"
  : > "$MUTATION_LOG"
  : > "$ARGV_LOG"
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"user":{"login":"reviewer"},"body":"root feedback","path":"a.ts","line":1,"pull_request_review_id":77,"created_at":"2026-09-21T10:00:00Z"}]]
JSON
  echo '[[]]' > "$REMOTE_REVIEWS"
  cat > "$FAKEBIN/gh" <<'GHEOF'
#!/usr/bin/env bash
[[ -z "${GH_FORCE_TTY+x}${CLICOLOR_FORCE+x}" ]] || { echo "terminal formatting reached gh" >&2; exit 97; }
printf 'gh %s\n' "$*" >> "$ARGV_LOG"
jq() { "$REAL_JQ" "$@"; }
method=GET
endpoint=""
body=""
while (($#)); do
  case "$1" in
    api) shift ;;
    -X) method="$2"; shift 2 ;;
    --input)
      [[ "$2" == - ]] || { echo "unexpected input: $2" >&2; exit 98; }
      body=$(jq -j .body)
      shift 2
      ;;
    -f|-F) shift 2 ;;
    --jq) shift 2 ;;
    --paginate|--slurp) shift ;;
    *)
      if [[ -z "$endpoint" ]]; then endpoint="$1"; fi
      shift
      ;;
  esac
done

if [[ "$endpoint" == user ]]; then
  [[ ! -f "$AUTH_FAIL" ]] || exit 1
  cat "$CURRENT_USER_FILE"
  exit 0
fi

if [[ "$method" == GET && "$endpoint" == "repos/owner/repo/pulls/1/comments" ]]; then
  [[ ! -f "$SCAN_FAIL" ]] || { echo "scan failed" >&2; exit 1; }
  if [[ -n "${MOVE_REPLY_BODY:-}" ]]; then
    mv "$MOVE_REPLY_BODY" "$MOVE_REPLY_BODY.moved"
  fi
  cat "$REMOTE_COMMENTS"
  if [[ -n "${SWITCH_USER_AFTER_SCAN:-}" ]]; then
    printf '%s\n' "$SWITCH_USER_AFTER_SCAN" > "$CURRENT_USER_FILE"
  fi
  [[ -z "${AUTH_FAIL_AFTER_SCAN:-}" ]] || touch "$AUTH_FAIL"
  exit 0
fi

if [[ "$method" == GET && "$endpoint" == "repos/owner/repo/issues/1/comments" ]]; then
  echo '[[]]'
  exit 0
fi

if [[ "$method" == GET && "$endpoint" == "repos/owner/repo/pulls/1/reviews" ]]; then
  cat "$REMOTE_REVIEWS"
  exit 0
fi

if [[ "$method" == GET && "$endpoint" == graphql ]]; then
  jq '
    [.[][]] as $comments |
    [$comments[] | select(.in_reply_to_id == null) |
      . as $root |
      {id: ("thread-" + ($root.id | tostring)), isResolved: false,
       comments: {
         nodes: ([{databaseId:$root.id}] +
           [$comments[] | select(.in_reply_to_id == $root.id) | {databaseId:.id}]),
         pageInfo: {hasNextPage:false,endCursor:null}}}] |
    {data:{repository:{pullRequest:{reviewThreads:{nodes:.,pageInfo:{hasNextPage:false,endCursor:null}}}}}}
  ' "$REMOTE_COMMENTS"
  exit 0
fi

current_user=$(cat "$CURRENT_USER_FILE")
jq -cn --arg method "$method" --arg endpoint "$endpoint" --arg body "$body" \
  '{method:$method,endpoint:$endpoint,body:$body}' >> "$MUTATION_LOG"

if [[ "$method" == POST && "$endpoint" == repos/owner/repo/pulls/1/comments/*/replies ]]; then
  [[ ! -f "$POST_FAIL" ]] || exit 1
  root="${endpoint%/replies}"
  root="${root##*/}"
  jq --arg body "$body" --arg user "$current_user" --argjson root "$root" '
    .[0] += [{id:999,user:{login:$user},body:$body,path:"a.ts",line:1,
      pull_request_review_id:888,in_reply_to_id:$root,created_at:"2026-09-21T10:01:00Z"}]
  ' "$REMOTE_COMMENTS" > "$REMOTE_COMMENTS.next"
  mv "$REMOTE_COMMENTS.next" "$REMOTE_COMMENTS"
  jq --arg user "$current_user" '
    .[0] += [{id:888,user:{login:$user},body:"",state:"COMMENTED",
      submitted_at:"2026-09-21T10:01:00Z"}]
  ' "$REMOTE_REVIEWS" > "$REMOTE_REVIEWS.next"
  mv "$REMOTE_REVIEWS.next" "$REMOTE_REVIEWS"
  if [[ -n "${RECEIPT_OVERRIDE+x}" ]]; then printf '%s' "$RECEIPT_OVERRIDE"; exit 0; fi
  jq -cn --arg user "$current_user" --arg body "$body" '{id:999,user:{login:$user},body:$body}'
  exit 0
fi

if [[ "$method" == PATCH && "$endpoint" == repos/owner/repo/pulls/comments/* ]]; then
  [[ ! -f "$PATCH_FAIL" ]] || exit 1
  comment_id="${endpoint##*/}"
  jq --arg body "$body" --argjson id "$comment_id" '
    map(map(if .id == $id then .body = $body else . end))
  ' "$REMOTE_COMMENTS" > "$REMOTE_COMMENTS.next"
  mv "$REMOTE_COMMENTS.next" "$REMOTE_COMMENTS"
  if [[ -n "${RECEIPT_OVERRIDE+x}" ]]; then printf '%s' "$RECEIPT_OVERRIDE"; exit 0; fi
  jq -c --argjson id "$comment_id" '[.[][] | select(.id == $id)][0]' "$REMOTE_COMMENTS"
  exit 0
fi

echo "unmocked: $method $endpoint" >&2
exit 99
GHEOF
  cat > "$FAKEBIN/jq" <<'JQEOF'
#!/usr/bin/env bash
printf 'jq %s\n' "$*" >> "$ARGV_LOG"
exec "$REAL_JQ" "$@"
JQEOF
  chmod +x "$FAKEBIN/gh" "$FAKEBIN/jq"
  export PATH="$FAKEBIN:$PATH"
  SCRIPT="${SCRIPTS}/reply_pr_comments.sh"
  BODY="$TMP/body.md"
  printf '<!-- pr-review-loop-reply -->\nnot changed in this review: out of scope\n' > "$BODY"
}

teardown() { rm -rf "$TMP"; }

run_reply_artifact_lifecycle() {
  local iteration="$1"
  local completed=$((iteration - 1))
  make_tmp_repo "$TMP/repo-$iteration"
  mkdir -p .git/pr-loop
  local state="$PWD/.git/pr-loop/state.json"
  local recipe="$TMP/append-$iteration.sh"
  read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "## atomic append" >"$recipe"
  local state_before="$TMP/state-before-$iteration.json"
  local original="$TMP/original-$iteration.json"
  local final="$TMP/final-$iteration.json"
  local packet="$TMP/packet-$iteration.json"
  local identity='["owner","repo",1,"reply-lifecycle"]'

  : > "$MUTATION_LOG"
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"user":{"login":"ordinary-reviewer"},"body":"ordinary inline feedback","path":"fixture.py","line":2,"pull_request_review_id":77,"created_at":"2026-09-21T10:00:00Z"}]]
JSON
  cat > "$REMOTE_REVIEWS" <<'JSON'
[[{"id":77,"user":{"login":"ordinary-reviewer"},"body":"ordinary review body","state":"COMMENTED","submitted_at":"2026-09-21T10:00:00Z"}]]
JSON
  jq -n --argjson completed "$completed" '
    def comments: {fetch_error:null,issue_comments:[],review_comments:[],reviews:[],review_threads:[]};
    def panel: {mode:"full",ran:["tests"],skipped:[],gate_relevant:[],gate_fail_open:[],open_blocker_carryover:[]};
    def adversary: {reviewer:"adversary",verdict:"approve",findings:[],evidence:{files_read:["fixture.py"]}};
    {owner:"owner",repo:"repo",pr_number:1,loop_id:"reply-lifecycle",
     iteration:$completed,max_iterations:15,status:"running",dry_run:false,
     initial_head_sha:"reviewed-head",approvers_required_list:["tests"],comment_ledger:[],
     history:[range(1;$completed + 1) as $i |
       {iteration:$i,head_sha_before:"reviewed-head",head_sha_after:"reviewed-head",
        findings:[],ci_status:"skipped",panel_selection:panel,
        reviewers_completed:["tests"],reviewer_errors:[],adversary:adversary,
        human_comments:comments}]}
  ' > "$state"

  run bash "$SCRIPTS/fetch_pr_comments.sh" owner repo 1 author
  [ "$status" -eq 0 ]
  printf '%s\n' "$output" > "$original"
  jq -e '
    .fetch_error == null and
    [.review_threads[].root_comment_id] == ["10"] and
    .review_threads[0].has_reply == false' "$original"
  cp "$state" "$state_before"

  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  cmp "$state_before" "$state"
  jq -e '.[][] | select(.id == 999) | .pull_request_review_id == 888 and .in_reply_to_id == 10' \
    "$REMOTE_COMMENTS"

  local selection
  selection=$(jq -c '{state:.}' "$state")
  run python3 "$SCRIPTS/pr_loop_state.py" resume-decision --live-state "$state" \
    --current-head reviewed-head --remote-head reviewed-head <<<"$selection"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e --argjson iteration "$iteration" '
    .terminal_status == null and .next_iteration == $iteration'
  cmp "$state_before" "$state"

  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$MUTATION_LOG" | tr -d ' ')" -eq 1 ]
  jq -e '[.[][] | select(.id == 888)] | length == 1' "$REMOTE_REVIEWS"
  cmp "$state_before" "$state"

  jq -n --slurpfile original "$original" '
    {entry:{head_sha_before:"reviewed-head",head_sha_after:"reviewed-head",
      review_base:{branch:"main",sha:"1111111111111111111111111111111111111111"},
      findings:[],ci_status:"skipped",
      panel_selection:{mode:"full",ran:["tests"],skipped:[],gate_relevant:[],gate_fail_open:[],open_blocker_carryover:[]},
      reviewers_completed:["tests"],reviewer_errors:[],
      adversary:{reviewer:"adversary",verdict:"approve",findings:[],evidence:{files_read:["fixture.py"]}},
      human_comments:$original[0]},comment_updates:[]}
  ' > "$packet"
  run env SKILL_ROOT="$REPO_ROOT" LOOP_IDENTITY="$identity" LOOP_ITERATION="$completed" COMMENT_DIAGNOSTIC="$TMP/append.err" bash -ec '
    ENTRY=$(jq -e .entry "$1")
    COMMENT_UPDATES=$(jq -e .comment_updates "$1")
    source "$2"
  ' _ "$packet" "$recipe"
  [ "$status" -eq 2 ]
  cmp "$state_before" "$state"

  jq '.comment_updates = [{id:"10",source:"review_comment",disposition:"deferred",
    reason:"ordinary feedback remains open",replied_at:"2026-09-21T10:02:00Z"}]' \
    "$packet" > "$TMP/packet-next-$iteration.json"
  mv "$TMP/packet-next-$iteration.json" "$packet"
  run env SKILL_ROOT="$REPO_ROOT" LOOP_IDENTITY="$identity" LOOP_ITERATION="$completed" COMMENT_DIAGNOSTIC="$TMP/append.err" bash -ec '
    ENTRY=$(jq -e .entry "$1")
    COMMENT_UPDATES=$(jq -e .comment_updates "$1")
    source "$2"
  ' _ "$packet" "$recipe"
  [ "$status" -eq 0 ]
  jq -e --argjson iteration "$iteration" --slurpfile original "$original" '
    .iteration == $iteration and
    (.history | length) == $iteration and
    .history[-1].human_comments == $original[0] and
    .comment_ledger == [{id:"10",source:"review_comment",disposition:"deferred",
      reason:"ordinary feedback remains open",replied_at:"2026-09-21T10:02:00Z"}]' "$state"

  run bash "$SCRIPTS/fetch_pr_comments.sh" owner repo 1 author
  [ "$status" -eq 0 ]
  printf '%s\n' "$output" > "$final"
  jq -e '
    .fetch_error == null and
    ([.reviews[] | select(.id == "888" and .loop_reply_artifact == true)] | length) == 1 and
    .review_threads[0].has_reply == true and
    .review_threads[0].replies == []' "$final"
  jq -e '.[][] | select(.id == 999) | .pull_request_review_id == 888' "$REMOTE_COMMENTS"

  jq -n --argjson iteration "$iteration" --slurpfile comments "$final" '
    {phase:"completion",iteration:$iteration,comments:$comments[0],
     current_head:"reviewed-head",remote_head:"reviewed-head",
     remote_base:{branch:"main",sha:"1111111111111111111111111111111111111111"}}' > "$TMP/completion-$iteration.json"
  run python3 "$SCRIPTS/check_exit_conditions.py" --state "$state" < "$TMP/completion-$iteration.json"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.terminal_status == null and .continue_full_panel == false'
}

@test "posts once updates the same reply once and then performs no mutation" {
  local first_body second_body
  first_body=$(cat "$BODY")

  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -e --arg body "$first_body" '
    .method == "POST" and
    .endpoint == "repos/owner/repo/pulls/1/comments/10/replies" and
    .body == $body' "$MUTATION_LOG"
  jq -e --arg body "$first_body" '
    ([.[][] | select((.body // "") | startswith("<!-- pr-review-loop-reply -->"))] | length) == 1 and
    (.[][] | select(.id == 999) | .body) == $body' "$REMOTE_COMMENTS"

  printf '<!-- pr-review-loop-reply -->\naddressed in new-sha with exact body\n' > "$BODY"
  second_body=$(cat "$BODY")
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -s -e --arg first "$first_body" --arg second "$second_body" '
    length == 2 and
    .[0] == {method:"POST",endpoint:"repos/owner/repo/pulls/1/comments/10/replies",body:$first} and
    .[1] == {method:"PATCH",endpoint:"repos/owner/repo/pulls/comments/999",body:$second}' \
    "$MUTATION_LOG"
  jq -e --arg body "$second_body" '
    ([.[][] | select((.body // "") | startswith("<!-- pr-review-loop-reply -->"))] | length) == 1 and
    (.[][] | select(.id == 999) | .body) == $body' "$REMOTE_COMMENTS"

  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$MUTATION_LOG" | tr -d ' ')" -eq 2 ]
  jq -e --arg body "$second_body" '.[][] | select(.id == 999) | .body == $body' "$REMOTE_COMMENTS"
}

@test "posts when an existing reply under the thread is not a marker reply" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"user":{"login":"reviewer"},"body":"root"},{"id":56,"user":{"login":"human"},"body":"thanks","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -e -s 'length == 1 and .[0].method == "POST"' "$MUTATION_LOG"
}

@test "an owned marker on a later page is updated and then reused" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[
  [{"id":10,"user":{"login":"reviewer"},"body":"root"},{"id":56,"user":{"login":"other"},"body":"<!-- pr-review-loop-reply -->\nforeign","in_reply_to_id":10}],
  [{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\r\nold body","in_reply_to_id":10}]
]
JSON
  printf '<!-- pr-review-loop-reply -->\nnew body from later page\n' > "$BODY"
  local expected
  expected=$(cat "$BODY")
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -e -s --arg body "$expected" '
    length == 1 and .[0] ==
      {method:"PATCH",endpoint:"repos/owner/repo/pulls/comments/55",body:$body}' "$MUTATION_LOG"
  jq -e --arg body "$expected" '.[][] | select(.id == 55) | .body == $body' "$REMOTE_COMMENTS"
  jq -e 'any(.[][]; .id == 56 and .body == "<!-- pr-review-loop-reply -->\nforeign")' "$REMOTE_COMMENTS"

  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$MUTATION_LOG" | tr -d ' ')" -eq 1 ]
}

@test "an exact stored CRLF reply is reused without a mutation" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\r\nstored reply\r\n","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [[ "$status" -eq 0 ]]
  jq -j .body <<<"$output" > "$BODY"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [[ "$status" -eq 0 && ! -s "$MUTATION_LOG" ]]

  printf 'changed text' >> "$BODY"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [[ "$status" -eq 2 && ! -s "$MUTATION_LOG" ]]
}

@test "a new reply needs text under an LF-terminated marker line" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"}]]
JSON
  local body
  for body in '<!-- pr-review-loop-reply -->' $'<!-- pr-review-loop-reply -->\n' $'<!-- pr-review-loop-reply -->\n \n'; do
    printf '%s' "$body" > "$BODY"
    run bash "$SCRIPT" owner repo 1 10 "$BODY"
    [[ "$status" -eq 2 && "$output" == *"requires an LF marker line and reply text"* ]]
  done
  [[ ! -s "$MUTATION_LOG" ]]
}

@test "the exact reply snapshot survives the body file moving during the scan" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nstored reply\n","in_reply_to_id":10}]]
JSON
  printf '<!-- pr-review-loop-reply -->\nstored reply\n' > "$BODY"
  MOVE_REPLY_BODY="$BODY" run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [[ "$status" -eq 0 && -f "$BODY.moved" && ! -s "$MUTATION_LOG" ]]
}

@test "a reply read or comparison parse failure is reported without writing" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nstored reply","in_reply_to_id":10}]]
JSON
  export REAL_REPLY_JQ
  REAL_REPLY_JQ=$(command -v jq)
  stub_cmd jq '
    case "$*" in
      *"map({id, body, html_url})"*|*".[0].body == "*) echo "fixture parse failed" >&2; exit 4 ;;
    esac
    exec "$REAL_REPLY_JQ" "$@"
  '
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [[ "$status" -eq 1 && "$output" == *"owned marker reply parse failed: fixture parse failed"* ]]
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [[ "$status" -eq 1 && "$output" == *"comparison failed: fixture parse failed"* && ! -s "$MUTATION_LOG" ]]
}

@test "a marker on the root itself is never selected as the PATCH target" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nroot text"}]]
JSON
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -e -s '
    length == 1 and .[0].method == "POST" and
    .[0].endpoint == "repos/owner/repo/pulls/1/comments/10/replies"' "$MUTATION_LOG"
  jq -e '([.[][] | select(.id == 10)] | length) == 1 and ([.[][] | select(.id == 999)] | length) == 1' \
    "$REMOTE_COMMENTS"
}

@test "a foreign marker does not prevent posting an owned reply" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"someone-else"},"body":"<!-- pr-review-loop-reply -->\nforeign","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -e -s 'length == 1 and .[0].method == "POST" and
    .[0].endpoint == "repos/owner/repo/pulls/1/comments/10/replies"' "$MUTATION_LOG"
  jq -e 'any(.[][]; .id == 55 and .user.login == "someone-else" and
    .body == "<!-- pr-review-loop-reply -->\nforeign")' "$REMOTE_COMMENTS"
}

@test "duplicate owned markers fail without editing or posting" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\none","in_reply_to_id":10},{"id":56,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\ntwo","in_reply_to_id":10}]]
JSON
  cp "$REMOTE_COMMENTS" "$TMP/before.json"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  cmp "$TMP/before.json" "$REMOTE_COMMENTS"
}

@test "a marker with missing ownership fails without editing or posting" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"body":"<!-- pr-review-loop-reply -->\nunknown owner","in_reply_to_id":10}]]
JSON
  cp "$REMOTE_COMMENTS" "$TMP/before.json"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  cmp "$TMP/before.json" "$REMOTE_COMMENTS"
  jq '.[0][1].user = {login:""}' "$TMP/before.json" > "$REMOTE_COMMENTS"
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [[ "$status" -eq 1 && "$output" == *"marker reply ownership is missing"* ]]
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [[ "$status" -eq 1 && "$output" == *"marker reply ownership is missing"* ]]
  [ ! -s "$MUTATION_LOG" ]
}

@test "same-line text does not turn an existing reply into a patch target" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply --> my follow-up question","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  jq -es 'length == 1 and .[0].method == "POST"' "$MUTATION_LOG"
  jq -e 'any(.[][]; .id == 55 and .body == "<!-- pr-review-loop-reply --> my follow-up question")' "$REMOTE_COMMENTS"
}

@test "authentication failure exits 1 before scanning or mutating" {
  touch "$AUTH_FAIL"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  [[ "$output" == *"cannot determine authenticated user"* ]]
}

@test "PATCH failure exits 1 and preserves the prior reply body" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior body","in_reply_to_id":10}]]
JSON
  touch "$PATCH_FAIL"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  jq -e -s 'length == 1 and .[0].method == "PATCH" and .[0].endpoint == "repos/owner/repo/pulls/comments/55"' \
    "$MUTATION_LOG"
  jq -e '.[][] | select(.id == 55) | .body == "<!-- pr-review-loop-reply -->\nprior body"' \
    "$REMOTE_COMMENTS"
}

@test "POST failure exits 1 without adding a marker reply" {
  touch "$POST_FAIL"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  jq -e -s 'length == 1 and .[0].method == "POST"' "$MUTATION_LOG"
  jq -e '[.[][] | select((.body // "") | startswith("<!-- pr-review-loop-reply -->"))] | length == 0' \
    "$REMOTE_COMMENTS"
}

@test "reply text reaches no gh or jq argument when posting, updating or reusing" {
  printf '<!-- pr-review-loop-reply -->\nfirst-argv-probe\n' > "$BODY"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  printf '<!-- pr-review-loop-reply -->\nsecond-argv-probe\n' > "$BODY"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 0 ]

  grep -q '^jq ' "$ARGV_LOG"
  [ "$(grep -c 'argv-probe' "$ARGV_LOG")" -eq 0 ]
  jq -s -e 'map(.method) == ["POST","PATCH"]' "$MUTATION_LOG"
  jq -e '.[][] | select(.id == 999) | .body == "<!-- pr-review-loop-reply -->\nsecond-argv-probe"' \
    "$REMOTE_COMMENTS"
}

@test "an account switched after the scan exits 1 before posting or patching" {
  local fixture
  cp "$REMOTE_COMMENTS" "$TMP/fresh.json"
  cat > "$TMP/owned.json" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior body","in_reply_to_id":10}]]
JSON
  for fixture in fresh owned; do
    cp "$TMP/$fixture.json" "$REMOTE_COMMENTS"
    printf 'loop-author\n' > "$CURRENT_USER_FILE"
    SWITCH_USER_AFTER_SCAN=other-account run bash "$SCRIPT" owner repo 1 10 "$BODY"
    [ "$status" -eq 1 ]
    [[ "$output" == *"changed from loop-author to other-account after the scan"* ]]
    [ ! -s "$MUTATION_LOG" ]
  done
}

@test "a failed account lookup before the write exits 1 without writing" {
  AUTH_FAIL_AFTER_SCAN=1 run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [[ "$output" == *"cannot confirm the account before the POST"* ]]
  [ ! -s "$MUTATION_LOG" ]
}

@test "a write receipt naming another account exits 1 for a POST or a PATCH" {
  RECEIPT_OVERRIDE='{"id":999,"user":{"login":"other-account"}}' run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [[ "$output" == *"POST receipt does not confirm a reply by loop-author (receipt author: other-account"* ]]

  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior body","in_reply_to_id":10}]]
JSON
  RECEIPT_OVERRIDE='{"id":55,"user":{"login":"other-account"}}' run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [[ "$output" == *"PATCH receipt does not confirm a reply by loop-author as comment 55 (receipt author: other-account"* ]]
}

@test "a PATCH receipt for another comment exits 1" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior body","in_reply_to_id":10}]]
JSON
  RECEIPT_OVERRIDE='{"id":56,"user":{"login":"loop-author"}}' run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [[ "$output" == *"as comment 55"* ]]
}

@test "a malformed or incomplete write receipt exits 1" {
  local receipt
  cp "$REMOTE_COMMENTS" "$TMP/comments-before"
  for receipt in '' null 'not json' '{"id":0,"user":{"login":"loop-author"}}' '{"id":999}'; do
    cp "$TMP/comments-before" "$REMOTE_COMMENTS"
    RECEIPT_OVERRIDE="$receipt" run bash "$SCRIPT" owner repo 1 10 "$BODY"
    [ "$status" -eq 1 ]
    case "$receipt" in
      '{'*) [[ "$output" == *"POST receipt does not confirm a reply by loop-author"* ]] ;;
      *) [[ "$output" == *"POST receipt is not a JSON object"* ]] ;;
    esac
  done
}

@test "usage error when body file missing" {
  run bash "$SCRIPT" owner repo 1 10 "$TMP/nope.md"
  [ "$status" -eq 2 ]
}

@test "missing or empty arguments are usage errors" {
  run bash "$SCRIPT" owner repo 1 10
  [ "$status" -eq 2 ]
  [[ "$output" == *"usage:"* ]]
  run bash "$SCRIPT" owner "" 1 10 "$BODY"
  [ "$status" -eq 2 ]
  run bash "$SCRIPT" --print-existing owner repo 1
  [ "$status" -eq 2 ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "usage error and no mutation when body first line is not the reply marker" {
  printf 'no marker on this line\nsome reply text\n' > "$TMP/nomarker.md"
  run bash "$SCRIPT" owner repo 1 10 "$TMP/nomarker.md"
  [ "$status" -eq 2 ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "both documented reply calls capture local setup failures" {
  local heading recipe diagnostic="$TMP/reply.err" expected message
  export GITHUB_CALLED="$TMP/gh-called"
  ln -s /bin/bash "$FAKEBIN/bash"
  ln -s "$(command -v cat)" "$FAKEBIN/cat"
  ln -s "$(command -v head)" "$FAKEBIN/head"
  cat >"$FAKEBIN/gh" <<'EOF'
#!/bin/bash
: >"$GITHUB_CALLED"
exit 99
EOF
  cat >"$FAKEBIN/mktemp" <<'EOF'
#!/bin/bash
echo "could not allocate reply scratch" >&2
exit 1
EOF
  chmod u+x "$FAKEBIN/gh" "$FAKEBIN/mktemp"
  for expected in 2 7; do
    if [[ "$expected" == 2 ]]; then
      message='could not allocate reply scratch'
    else
      rm "$FAKEBIN/gh"
      message='reply_pr_comments: gh CLI not installed'
    fi
    for heading in "### Read the existing reply" "### Send the disposition"; do
      recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "$heading")
      run env PATH="$FAKEBIN" SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 ROOT_ID=10 \
        BODY_FILE="$BODY" COMMENT_DIAGNOSTIC="$diagnostic" /bin/bash -c "$recipe"
      [[ "$status" -eq "$expected" && -z "$output" ]]
      [[ "$(cat "$diagnostic")" == "$message" && ! -e "$GITHUB_CALLED" ]]
    done
  done
  [[ ! -s "$MUTATION_LOG" ]]
}

@test "the documented send captures a reply body read failure before contacting GitHub" {
  local recipe diagnostic="$TMP/reply.err"
  export GITHUB_CALLED="$TMP/gh-called"
  recipe=$(read_markdown_bash "${REPO_ROOT}/docs/comment-handling.md" "### Send the disposition")
  stub_cmd gh ': >"$GITHUB_CALLED"; exit 99'
  stub_cmd cat 'echo "reply body read failed" >&2; exit 1'
  run env SKILL_ROOT="$REPO_ROOT" OWNER=owner REPO=repo PR_NUMBER=1 ROOT_ID=10 \
    BODY_FILE="$BODY" COMMENT_DIAGNOSTIC="$diagnostic" /bin/bash -c "$recipe"
  [[ "$status" -eq 2 && -z "$output" && ! -e "$GITHUB_CALLED" ]]
  grep -Fxq 'reply body read failed' "$diagnostic"
}

@test "scan fetch failure stops without posting" {
  touch "$SCAN_FAIL"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  [[ "$output" == *"thread scan failed"* ]]
}

@test "scan parse failure stops without posting and reports failure" {
  echo '[[42]]' > "$REMOTE_COMMENTS"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  [[ "$output" == *"jq parse failed"* ]]
}

@test "missing comment response pages stop without posting" {
  echo '[]' > "$REMOTE_COMMENTS"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "a blank comment scan stops both modes without posting" {
  : > "$REMOTE_COMMENTS"
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  [ -z "$output" ] || [[ "$output" == *"jq parse failed"* ]]
}

@test "a comment scan with more than one JSON value stops both modes without posting" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior","in_reply_to_id":10}]]
[[]]
JSON
  run bash "$SCRIPT" owner repo 1 10 "$BODY"
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [ "$status" -eq 1 ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "print-existing returns the owned marker reply without writing" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[
  [{"id":10,"user":{"login":"reviewer"},"body":"root"},{"id":56,"user":{"login":"other"},"body":"<!-- pr-review-loop-reply -->\nforeign","in_reply_to_id":10}],
  [{"id":55,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nprior body","in_reply_to_id":10,"html_url":"https://github.com/owner/repo/pull/1#discussion_r55"}]
]
JSON
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [ "$status" -eq 0 ]
  [ "$output" = '{"id":55,"body":"<!-- pr-review-loop-reply -->\nprior body","html_url":"https://github.com/owner/repo/pull/1#discussion_r55"}' ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "print-existing prints null when the thread has no marker reply" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"user":{"login":"loop-author"},"body":"<!-- pr-review-loop-reply -->\nroot text"},{"id":56,"user":{"login":"loop-author"},"body":"thanks","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [ "$status" -eq 0 ]
  [ "$output" = "null" ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "print-existing ignores a marker reply owned by another account" {
  cat > "$REMOTE_COMMENTS" <<'JSON'
[[{"id":10,"body":"root"},{"id":55,"user":{"login":"someone-else"},"body":"<!-- pr-review-loop-reply -->\nforeign","in_reply_to_id":10}]]
JSON
  run bash "$SCRIPT" --print-existing owner repo 1 10
  [ "$status" -eq 0 ]
  [ "$output" = "null" ]
  [ ! -s "$MUTATION_LOG" ]
}

@test "reply artifact lifecycle completes iteration 1 without restarting the panel" {
  run_reply_artifact_lifecycle 1
}

@test "reply artifact lifecycle completes iteration 15 without exhausting the budget" {
  run_reply_artifact_lifecycle 15
}
