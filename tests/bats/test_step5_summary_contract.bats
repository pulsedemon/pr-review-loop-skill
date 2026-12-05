#!/usr/bin/env bats

load test_helper

_active_section() {
  python3 -c '
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt

source, level, title = sys.argv[1:]
blocks = MarkdownIt().parse(Path(source).read_text(encoding="utf-8"))
in_section = False
quote_depth = 0
html_depth = 0
for i, block in enumerate(blocks):
    if block.type == "heading_open" and block.level == 0 and block.tag <= level:
        text = "".join(t.content for t in blocks[i + 1].children if t.type in ("text", "code_inline"))
        in_section = block.tag == level and text == title
        continue
    if block.type in ("blockquote_open", "blockquote_close"):
        quote_depth += block.nesting
    if block.type == "html_block" and re.match(r"\s*</(?:pre|code)\b", block.content, re.I):
        html_depth = max(0, html_depth - 1)
    if not in_section or quote_depth or block.type != "inline":
        continue
    line = []
    for token in block.children or []:
        if token.type == "html_inline":
            tag = re.match(r"<(/?)(?:pre|code)\b", token.content, re.I)
            if tag and not token.content.endswith("/>"):
                html_depth = max(0, html_depth + (-1 if tag[1] else 1))
        if html_depth:
            continue
        if token.type == "text":
            line.append(token.content.replace("[", "&#91;").replace("]", "&#93;"))
        elif token.type == "code_inline" and re.fullmatch(
            r"[^\s]+|<!-- pr-review-loop-summary -->", token.content
        ):
            line.append(f"`{token.content}`")
        elif token.type == "link_open":
            href = token.attrs["href"]
            line.append("[")
        elif token.type == "link_close":
            line.append(f"]({href})")
        elif token.type in ("softbreak", "hardbreak"):
            line.append("\n")
    print("".join(line))
' "$@"
}

_step5_section() {
  _active_section "${REPO_ROOT}/SKILL.md" h3 "Step 5: Post final summary comment"
}

_summary_section() {
  _active_section "${REPO_ROOT}/docs/step5-summary.md" h2 "$1"
}

_summary_routing_instruction() {
  python3 -c '
import sys
from pathlib import Path

from markdown_it import MarkdownIt

source = Path(sys.argv[1]).read_text(encoding="utf-8")
status = sys.argv[2]
blocks = MarkdownIt().enable("table").parse(source)
in_routing = False
for i, block in enumerate(blocks):
    if block.type == "heading_open" and block.level == 0 and block.tag in ("h1", "h2"):
        text = "".join(t.content for t in blocks[i + 1].children if t.type in ("text", "code_inline"))
        in_routing = block.tag == "h2" and text == "Terminal-status routing"
    if in_routing and block.type == "table_open" and block.level == 0:
        for j in range(i + 1, len(blocks)):
            cell = blocks[j]
            if cell.type == "table_close":
                break
            if cell.type == "tr_open":
                cells = []
            if cell.type == "td_open":
                cells.append(blocks[j + 1].content)
            if cell.type == "tr_close" and len(cells) == 2 and f"`{status}`" in cells[0].split(", "):
                print(cells[1])
        break
' "${REPO_ROOT}/docs/step5-summary.md" "$1"
}

@test "SKILL.md Step 5 pins the single marker-tagged summary comment rule" {
  local step5
  step5=$(_step5_section)
  grep -Fq '`<!-- pr-review-loop-summary -->` on its first line' <<<"$step5"
  grep -Fq 'Update the existing one across iterations' <<<"$step5"
  grep -Fq 'never post multiple summary comments' <<<"$step5"
}

@test "docs/step5-summary.md routes scope_split_recommended to split addendum" {
  local routing split
  routing=$(_summary_routing_instruction "SCOPE_SPLIT_RECOMMENDED")
  split=$(_summary_section 'Additional section: SCOPE_SPLIT_RECOMMENDED only')
  [[ "$routing" == 'Needs-attention template with the **Recommended split** section populated from the `pr_scope` block in state' ]]
  grep -qE '^Replace the findings sections with the body in `templates/summary_split_addendum\.md`\.' <<<"$split"
}

@test "Step 5 uses the routing table for terminal statuses from any step" {
  local section status
  section=$(_step5_section)
  grep -Fq 'Run Step 5 on every terminal status.' <<<"$section"
  grep -Fq 'With the effective `dry_run=false`, post one PR summary comment when the [routing table](docs/step5-summary.md#terminal-status-routing) calls for one.' <<<"$section"
  [[ "$(_summary_routing_instruction SUCCESS)" == 'Ready-to-merge template' ]]
  for status in MAX_ITERATIONS NO_PROGRESS TESTS_REGRESSED CI_STUCK EXTERNAL_PUSH; do
    [[ "$(_summary_routing_instruction "$status")" == 'Needs-attention template' ]]
  done
  [[ "$(_summary_routing_instruction REVIEW_INCOMPLETE)" == *'Report the failed operation locally; do not post a final PR comment.' ]]
}

@test "the split comment reports size without claiming it crossed the threshold" {
  local section
  section=$(_summary_section 'Additional section: SCOPE_SPLIT_RECOMMENDED only')
  grep -Fq 'This PR was paused to split its changes into smaller PRs (<new_loc_total> new LOC, configured threshold <threshold>).' \
    <<<"$section"
}

@test "summary_split_addendum.md keeps the required split headings and move-not-recreate text" {
  grep -qF '**Recommended split** (move the listed files into the named sub-PRs):' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
  grep -qF '**Stays in this PR after the split:**' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
  grep -qF '> Move these files into the new PRs — do not re-create them. After each new PR is open, remove the moved files from this branch so this PR shrinks to the residual set above.' \
    "${REPO_ROOT}/templates/summary_split_addendum.md"
}

@test "both summary templates carry the Reviewer comments disposition section" {
  grep -qF '**Reviewer comments:**' "${REPO_ROOT}/templates/summary_ready.md"
  grep -qF '**Reviewer comments:**' "${REPO_ROOT}/templates/summary_needs_attention.md"
}

@test "docs/step5-summary.md documents the Reviewer comments section sourced from comment_ledger" {
  grep -q 'Reviewer comments' "${REPO_ROOT}/docs/step5-summary.md"
  grep -q 'comment_ledger' "${REPO_ROOT}/docs/step5-summary.md"
}

@test "summary_ready.md does not unconditionally claim CI is green" {
  # SUCCESS is reachable with ci_status "skipped" (ci_wait.sh exit 4), so an
  # unconditional "CI is green" would assert a check that never ran.
  ! grep -qF 'All review checks pass and CI is green.' "${REPO_ROOT}/templates/summary_ready.md"
  grep -qF 'No CI checks were found on this PR.' "${REPO_ROOT}/templates/summary_ready.md"
}

@test "docs/step5-summary.md routes the ready-template CI sentence on ci_status" {
  grep -q 'ci_status' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'No CI checks were found on this PR.' "${REPO_ROOT}/docs/step5-summary.md"
}

@test "dry-run terminal never writes to the PR" {
  # The load-bearing dry_run guarantee. These are prose instructions a host
  # follows, so nothing else fails if the wording drifts back to posting.
  grep -qF 'never** on the §4c `DRY_RUN_COMPLETE` path' "${REPO_ROOT}/SKILL.md"
  local section summary
  section=$(_step5_section)
  summary=$(_summary_routing_instruction "DRY_RUN_COMPLETE")
  grep -Fq 'Before routing, read `dry_run` from the matching unfinished loop state, including on Step 2 exits. Use the invocation value for a fresh run and the normal-run default for legacy state without the field.' <<<"$section"
  grep -Eq '^Run Step 5 on every terminal status\..* With the effective `dry_run=true`, make no PR writes\..* With the effective `dry_run=false`, post one PR summary comment when the \[routing table\]' <<<"$section"
  grep -Fq 'Report the outcome and any collected findings locally, including partial partitions for an incomplete review.' <<<"$section"
  grep -Fq 'On a dry-run `SCOPE_SPLIT_RECOMMENDED` exit, report the saved split recommendation and remaining work from `pr_scope` in the session.' <<<"$section"
  [[ "$summary" == 'No PR comment. Report all partitions from [§4c](../SKILL.md#4c-synthesize) in the session and return. §4c already recorded the findings through §4i'\''s no-commit path and skipped comment disposition and replies.' ]]
  grep -qF 'not** run on that one' "${REPO_ROOT}/docs/comment-handling.md"
}

@test "terminal metrics require matching unfinished loop state" {
  local summary routing validation resynthesis synthesis
  summary=$(_summary_section "Terminal metric write (mandatory)")
  routing=$(_summary_routing_instruction "SETUP_ERROR")
  validation=$(read_markdown_prose "${REPO_ROOT}/SKILL.md" |
    awk '/^#### 4f\./ { found=1; next } /^#### / { found=0 } found')
  resynthesis=$(_active_section "${REPO_ROOT}/docs/adversary.md" h2 "§4d.0.5 Re-synthesize after adversary")
  synthesis=$(read_markdown_prose "${REPO_ROOT}/docs/synthesis.md" |
    awk '/^## Promotion paths$/ { found=1; next } /^## / { found=0 } found')
  grep -Fq 'Before invoking the metric helper, verify that the saved loop is unfinished and its owner, repository, and PR number match the current invocation.' <<<"$summary"
  grep -Fq 'If no matching unfinished state exists, skip the metric and report the terminal result locally.' <<<"$summary"
  [[ "$routing" == 'No PR comment. If the saved loop is eligible, write the terminal metric before printing the diagnostic.'* ]]
  grep -Fxq -- '- **1**: harness or setup error. Capture the stderr diagnostic for Step 5 and exit `SETUP_ERROR`.' <<<"$validation"
  grep -Fq 'If validation or the promotion pipeline fails, capture stderr for Step 5 and exit `SETUP_ERROR` before using the result.' <<<"$resynthesis"
  grep -Fxq -- '- Exit 2: synthesizer error. Capture stderr from the pipeline for Step 5 and exit `SETUP_ERROR`.' <<<"$synthesis"
}

@test "dry-run reports in session rather than printing a setup-error message" {
  # SETUP_ERROR and DRY_RUN_COMPLETE share the no-comment path but not the
  # output: grouping them under "print a stderr message" loses the findings.
  ! grep -qF 'do not** post a PR comment — print a stderr message and return.' \
    "${REPO_ROOT}/SKILL.md"
  grep -qF 'reports the synthesized partitions in the session' "${REPO_ROOT}/SKILL.md"
}

@test "dry-run records its findings via the 4i no-commit path" {
  grep -qF 'invoke §4i on its no-commit path' "${REPO_ROOT}/SKILL.md"
  grep -qF 'synthesized `findings` are recorded (not `[]`)' "${REPO_ROOT}/SKILL.md"
}

@test "step5 routing covers the all-skipped CI case, not just no-checks" {
  # ci_wait.sh exits 0 when every check concluded as `skip`, recording
  # ci_status "success". Routing on that alone renders "CI is green." for
  # checks that never ran, the same false claim the exit-4 rule removes.
  grep -qF 'only skipped' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'last_ci_status.json' "${REPO_ROOT}/docs/step5-summary.md"
}

@test "the commit step requires validation of the final addressed array" {
  local section
  section=$(sed -n '/^#### 4g\. Commit$/,/^#### 4h\. Push$/p' "${REPO_ROOT}/SKILL.md")
  [[ "$section" == *'Validate the final `addressed` array before committing'*'templates/commit_message.md'* ]]
  grep -Fq 'python3 "$SKILL_ROOT/scripts/pr_loop_state.py" validate-addressed' "${REPO_ROOT}/templates/commit_message.md"
}

@test "the no-commit approval rule requires recording decline notes" {
  # later panels read decline notes through loop_history; an approval entry that
  # drops them lets a declined finding come back if feedback reopens the panel.
  grep -F -- '- On the §4d.1 SUCCESS path' "${REPO_ROOT}/SKILL.md" | grep -qF 'plus any `addressed` decline notes; omit `addressed` only when it is empty'
}

@test "iteration summary lines read each iteration's merged result from history" {
  # an approval entry recorded as `findings: []`, or a bullet with no source rule,
  # let a host print "no findings" over an open adversary suggestion.
  grep -qF 'Record this iteration'"'"'s merged `findings` and `deferred` as on other paths' "${REPO_ROOT}/SKILL.md"
  grep -qF 'Each iteration bullet describes that iteration'"'"'s merged review result from its `history[]` entry' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'including out-of-scope findings whatever their severity' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'Count an in-scope finding as a blocker when its severity is `blocker` or `addressed[]` holds its promotion record' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'State the blocker count separately from the other findings' "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'say it had no blockers and that its non-blocking result was not recorded.' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF 'Write "no findings" only when the iteration'"'"'s complete result is known to be empty.' \
    "${REPO_ROOT}/docs/step5-summary.md"
  grep -qF '<blockers found and how each was addressed; other findings by severity>' \
    "${REPO_ROOT}/templates/summary_ready.md"
}
