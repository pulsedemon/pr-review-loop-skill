# Scenario 20: Human-comments feed — filter, ordering, panel-only contract, metric counters

**Type:** Manual regression check covering `scripts/fetch_pr_comments.sh` and the §4a → §4b wiring.

## Setup

Pick any open PR with at least: one resolved review thread, two unresolved inline comments, two issue comments, one review with `state: CHANGES_REQUESTED`, one review submitted with an empty body (such as an approval without a comment), and the loop's own prior summary comment (run the loop once first to plant it). Set `SUMMARY_ID` to that summary's REST ID.

For the marker-retention check, use a foreign issue comment, an unresolved
inline root and a submitted review that each have a reserved marker on the
first line. Set `FOREIGN_ID`, `ROOT_ID` and `REVIEW_ID` to their REST IDs and
set `FOREIGN_BODY`, `ROOT_BODY` and `REVIEW_BODY` to their full bodies.
Confirm an owned marker reply exists under that unresolved root and set
`REPLY_ID` to its REST ID before capturing the baseline.

Capture a baseline and its diagnostics:

```bash
LOOP_ACCOUNT=$(gh api user --jq .login)
LOOP_DIR=$(git rev-parse --git-path pr-loop)
HC=$(mktemp -d)
bash scripts/fetch_pr_comments.sh "$OWNER" "$REPO" "$PR" "$PR_AUTHOR" > "$HC/hc.json" 2> "$HC/hc.err" &&
  jq -se 'length == 1 and (.[0] | has("fetch_error") and .fetch_error == null)' "$HC/hc.json"
```

Checks 1, 2, 3 and 9 read this baseline. A failed discussion fetch returns empty
arrays, so capture again until this block exits 0.

## Checks

1. **Owned summaries are filtered.** Run checks 1 and 9 with a nonempty
   `LOOP_ACCOUNT` and no `Retaining marker comments` warning in `$HC/hc.err`.
   Capture a new baseline if either identity lookup failed. Account ownership and the
   [complete first-line marker](../../docs/comment-handling.md#fetch-envelope)
   determine which rows are filtered.

   ```bash
   jq -e --arg user "$LOOP_ACCOUNT" --arg summary "$SUMMARY_ID" \
     --arg marker '<!-- pr-review-loop-summary -->' '
     def marker_line: (.body // "") |
       . == $marker or startswith($marker + "\n") or startswith($marker + "\r\n");
     all(.issue_comments[]; .id != $summary) and
     all(.issue_comments[]; .author != $user or (marker_line | not))
   ' "$HC/hc.json"
   ```

2. **Resolved-thread inline comments are dropped.** Set `RESOLVED_ID` to the
   REST ID of a comment in the setup's resolved thread. The baseline keeps it in
   that thread and drops it from `.review_comments`:

   ```bash
   jq -e --arg id "$RESOLVED_ID" '
     any(.review_threads[]; .is_resolved and any(.comment_ids[]; tostring == $id)) and
     all(.review_comments[]; (.id | tostring) != $id)
   ' "$HC/hc.json"
   ```

3. **Ordering: each visible array is ascending by `created_at` / `submitted_at`.**
   Each array needs at least two rows with distinct timestamps:

   ```bash
   jq -e 'def ordered(key): map(.[key]) as $t | ($t | unique | length) >= 2 and $t == ($t | sort);
     (.issue_comments | ordered("created_at")) and
     (.review_comments | ordered("created_at")) and
     (.reviews | ordered("submitted_at"))' "$HC/hc.json"
   ```

4. **PR-author tagging.** At least one comment with `is_pr_author: true` is present if the PR author has commented. If not, this check is N/A.

5. **Panel-only contract: the §4d.0 adversary does NOT receive `human_comments`.** Run the loop and inspect the adversary's prompt input. The five-input list per `docs/adversary.md` should not include `human_comments`. Failing this check means change C5 leaked the block into §4d.0 — fix before merging.

6. **State capture.** After Step 3 initializes the run under test and before
   any reviewer runs, record `LOOP_ID=$(jq -r .loop_id "$LOOP_DIR/state.json")`,
   `BEFORE=$(jq '.history | length' "$LOOP_DIR/state.json")` and
   `METRIC_LINES=$(wc -l < "$LOOP_DIR/metrics.jsonl")`. Save the
   `human_comments` envelope a panel reviewer received as `$HC/panel.json`. Use
   an iteration that reaches the §4d.1 completion check, and post one issue
   comment after the panel starts and before that check. The late comment can
   start a follow-up iteration, so check the entry appended for the iteration
   under test. Its snapshot is exactly that envelope, without the late comment:

   ```bash
   jq -e --arg loop "$LOOP_ID" --argjson before "$BEFORE" --slurpfile panel "$HC/panel.json" '
     ($panel | length) == 1 and
     ($panel[0] | has("fetch_error") and .fetch_error == null and
       (.issue_comments | length) >= 2 and (.review_comments | length) >= 2 and
       (.reviews | length) >= 2 and (.review_threads | length) >= 2) and
     .loop_id == $loop and (.history | length) > $before and
     .history[$before].human_comments == $panel[0]
   ' "$LOOP_DIR/state.json"
   ```

7. **Per-iteration metric record carries the three sub-counters.** The
   iteration under test emits exactly one `iteration` record. Its
   `n_issue_comments`, `n_review_comments` and `n_reviews` equal the counts in
   the discussion snapshot saved for that iteration. `n_reviews` excludes
   empty-body review records:

   ```bash
   tail -n "+$((METRIC_LINES + 1))" "$LOOP_DIR/metrics.jsonl" > "$HC/metrics.jsonl"
   jq -e --argjson before "$BEFORE" --slurpfile rows "$HC/metrics.jsonl" '
     .history[$before] as $entry |
     [$rows[] | select(.kind == "iteration" and .iteration == $entry.iteration)] as $m |
     ($m | length) == 1 and $m[0] as $m |
     $m.pr == "\(.owner)/\(.repo)#\(.pr_number)" and
     $entry.human_comments as $hc |
     any($hc.reviews[]; .body == "") and any($hc.reviews[]; .body != "") and
     $m.n_issue_comments == ($hc.issue_comments | length) and
     $m.n_review_comments == ($hc.review_comments | length) and
     $m.n_reviews == ([$hc.reviews[] | select(.body != "")] | length)' "$LOOP_DIR/state.json"
   ```

8. **Failure behavior.** A missing `gh` exits 7. A failed discussion fetch
   exits 0 with empty arrays and `fetch_error` set. A failed optional identity
   lookup exits 0 with the discussion intact and a warning on stderr.

9. **Owned replies are filtered.** Other accounts' comments, inline roots,
   and submitted reviews retain their content when they carry marker text.

   ```bash
   jq -e --arg user "$LOOP_ACCOUNT" --arg marker '<!-- pr-review-loop-reply -->' \
     --arg foreign "$FOREIGN_ID" --arg foreign_body "$FOREIGN_BODY" \
     --arg root "$ROOT_ID" --arg root_body "$ROOT_BODY" \
     --arg review "$REVIEW_ID" --arg review_body "$REVIEW_BODY" --arg reply "$REPLY_ID" '
     def marker_line: (.body // "") |
       . == $marker or startswith($marker + "\n") or startswith($marker + "\r\n");
     any(.issue_comments[]; .id == $foreign and .body == $foreign_body) and
     any(.review_comments[]; .id == $root and .is_thread_root and .body == $root_body) and
     any(.review_threads[]; .root_comment_id == $root and (.is_resolved | not) and
       .root_comment.id == $root and .root_comment.body == $root_body and .has_reply and
       any(.comment_ids[]; . == $reply)) and
     any(.reviews[]; .id == $review and .body == $review_body) and
     all(.review_comments[] | select(.is_thread_root == false);
       .author != $user or (marker_line | not)) and
     all(.review_threads[].replies[]; .author != $user or (marker_line | not)) and
     all(.review_comments[], .review_threads[].replies[]; .id != $reply)
   ' "$HC/hc.json"
   ```

## Pass criterion

Checks 1, 2, 3, 6, 7, 9 pass. Check 4 is informational. Check 5 is the panel-only contract — regression here means C5 must be fixed. Check 8 depends on which failure mode you induce.

## Validation status

**Status:** `design_only`
**Missing evidence:** Add a dated end-to-end validation run or dedicated automation for the broader loop wiring around the human-comments feed.
