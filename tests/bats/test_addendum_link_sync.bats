#!/usr/bin/env bats

# Shared addendums in reviewers/ are read by personas but are not personas
# themselves. The mechanism is a convention, not a generator: the file is
# declared in reviewers/personas.yaml under `addendums:`, and each reviewer
# file links it from its own H2 section. Nothing concatenates anything, so a
# persona that drops its link silently stops honoring the addendum with no
# panel-level signal.
#
# test_reviewer_enum_filesystem_sync.bats already pins the file set against
# the manifest. It does NOT pin the per-persona links, which is the half that
# actually delivers the rules to the reviewer. This file pins those.
#
# Covered addendums:
#
#   _working_tree_addendum.md: every panel persona AND the adversary. The
#     adversary is not in `panel:`, so a panel-driven loop misses it; it gets
#     its own @test, mirroring how test_move_c_drift_guard.bats handles Move C
#     inheritance.
#   _human_comments_addendum.md and _loop_history_addendum.md: panel
#     personas only. The adversary is deliberately excluded (it receives
#     neither human_comments nor loop_history; SKILL.md §4b), and that
#     exclusion is asserted rather than assumed.
#   _output_addendum.md: every panel persona AND the adversary, linked
#     from `## Output`. Its key lists restate reviewers/output.schema.json, so
#     they are compared with the schema here.
#   _context_addendum.md: the panel personas with a shared context procedure.

load test_helper

@test "the Markdown guards distinguish active prose and links from examples" {
  local fixture="${BATS_TEST_TMPDIR}/links.md"
  cat >"$fixture" <<'EOF'
`unclosed

Read [the rules](_context_addendum.md).

`unclosed

![example](_context_addendum.md)
[escaped closer\](_context_addendum.md)
<!-- [comment](_context_addendum.md) -->
`[inline example](_context_addendum.md)`
<pre
 data-kind="x < y">[HTML example](_context_addendum.md)</pre>
    [indented example](_context_addendum.md)

\`quoted `Read [escaped-delimiter example](_context_addendum.md)`

~~~
~~~`
Read [fenced example](_context_addendum.md).
~~~

<div>
<!-- Raw HTML -->
Read [raw HTML example](_context_addendum.md).
</div>

> Follow [the retired procedure](_context_addendum.md).

\```retired instructions``

Example output: <pre>value

</pre>

## Before example

<code>

</pre>

## Hidden heading

Read [standalone example](_context_addendum.md) and hidden procedure text.

</code>

Read [active rules](_output_addendum.md).

## **Active** heading
Read [the output rules](_output_addendum.md).
EOF
  local addendum="_context_addendum.md" expected prose resolved
  touch "${BATS_TEST_TMPDIR}/$addendum" "${BATS_TEST_TMPDIR}/_output_addendum.md"
  expected="$(cd "$BATS_TEST_TMPDIR" && pwd -P)/$addendum"
  [[ "$(resolve_markdown_link "$fixture" "$addendum")" == "$expected" ]]
  resolved=$(resolve_markdown_link "$fixture" _output_addendum.md '## Active heading')
  [[ "$resolved" == "${expected%/*}/_output_addendum.md" ]]
  resolved=$(resolve_markdown_link "$fixture" _output_addendum.md '## Before example')
  [[ "$resolved" == "${expected%/*}/_output_addendum.md" ]]
  sed '/^Read \[the rules\]/d' "$fixture" >"${fixture}.inactive"
  resolved=$(resolve_markdown_link "${fixture}.inactive" "$addendum")
  [[ -z "$resolved" ]]
  prose=$(read_markdown_prose "$fixture")
  [[ "$prose" == *'[the rules]'* ]]
  [[ "$prose" == *'## Active heading'* ]]
  [[ "$prose" != *'[fenced example]'* && "$prose" != *'[raw HTML example]'* ]]
  [[ "$prose" != *'hidden procedure text'* && "$prose" != *'## Hidden heading'* ]]
  [[ "$prose" != *'the retired procedure'* && "$prose" != *'retired instructions'* ]]
}

@test "prose excludes link metadata and keeps headings after unmatched backticks" {
  local fixture="${BATS_TEST_TMPDIR}/prose.md" prose
  cat >"$fixture" <<'EOF'
[unused]: help.md "retired reference instructions"

[Read more](help.md "retired link instructions")

An example <code>[inside</code>](help.md) ends here.

A literal unmatched `
## Active heading
Follow the `active` rule.
EOF
  prose=$(read_markdown_prose "$fixture")
  [[ "$prose" != *'retired reference instructions'* && "$prose" != *'retired link instructions'* ]]
  [[ "$prose" == *'ends here.'*'## Active heading'*'Follow the `active` rule.'* ]]
}

@test "the resolver fails when its Markdown source is missing" {
  run resolve_markdown_link "${BATS_TEST_TMPDIR}/missing.md" _context_addendum.md
  [[ "$status" -ne 0 && "$output" == *FileNotFoundError* ]]
}

@test "section reads propagate a missing Markdown source" {
  run read_markdown_section "${BATS_TEST_TMPDIR}/missing.md" '## Heading'
  [[ "$status" -ne 0 && "$output" == *FileNotFoundError* ]]
}

@test "a link in a heading belongs to that section" {
  local source="${BATS_TEST_TMPDIR}/heading-link.md" target="${BATS_TEST_TMPDIR}/rules.md"
  touch "$target"
  printf '%s\n' '## [Context gathering](rules.md)' >"$source"
  local expected="$(cd "$BATS_TEST_TMPDIR" && pwd -P)/rules.md"
  [[ "$(resolve_markdown_link "$source" rules.md "## Context gathering")" == "$expected" ]]
  [[ "$(resolve_markdown_link "$source" rules.md)" == "$expected" ]]
}

@test "the resolver uses the destination of a complete Markdown link" {
  local source="${BATS_TEST_TMPDIR}/links.md"
  local addendum="_context_addendum.md" expected input resolved
  touch "${BATS_TEST_TMPDIR}/$addendum"
  expected="$(cd "$BATS_TEST_TMPDIR" && pwd -P)/$addendum"
  cat >"$source" <<'EOF'
## Context gathering ##

[rules](_context_addendum.md "context")

## Output

> ## Context gathering

<code>[example](_context_addendum.md)</code>

[rules under Output](_context_addendum.md)
EOF
  [[ "$(resolve_markdown_link "$source" "$addendum" "## Context gathering")" == "$expected" ]]
  [[ "$(resolve_markdown_link "$source" "$addendum" "## Output")" == "$expected" ]]
  sed '/^\[rules\]/d' "$source" >"${source}.quoted"
  resolved=$(resolve_markdown_link "${source}.quoted" "$addendum" "## Context gathering")
  [[ -z "$resolved" ]]
  sed '/^\[rules under Output\]/d' "$source" >"${source}.example"
  resolved=$(resolve_markdown_link "${source}.example" "$addendum" "## Output")
  [[ -z "$resolved" ]]

  for input in \
    '[rules](_context_addendum.md/)' \
    '[rules](_context_addendum.md unquoted title)' \
    '[rules](_context_addendum.md "unterminated title)' \
    '[rules](tests.md "See [context](_context_addendum.md)")' \
    '[rules](tests.md "See \"context\" [context](_context_addendum.md)")' \
    '[rules [v2]]( tests.md "See [context](_context_addendum.md)")' \
    '![rules](tests.md "See [context](_context_addendum.md)")' \
    '[rules]<!-- hidden -->(_context_addendum.md)' \
    '[rules](_context<!-- hidden -->_addendum.md)'; do
    printf '%s\n' "$input" >"$source"
    resolved=$(resolve_markdown_link "$source" "$addendum")
    [[ -z "$resolved" ]]
  done
}

WORKING_TREE_ADDENDUM="_working_tree_addendum.md"
HUMAN_COMMENTS_ADDENDUM="_human_comments_addendum.md"
LOOP_HISTORY_ADDENDUM="_loop_history_addendum.md"
OUTPUT_ADDENDUM="_output_addendum.md"
CONTEXT_ADDENDUM="_context_addendum.md"

# Maximum non-blank line count for a persona's "## Working tree" section.
# The stub is the heading plus a one-line pointer. The cap exists because a
# preserved link does not stop someone re-inlining the canonical body: the
# canonical addendum is well over that, so any real re-inline trips this
# even when the link survives. Raise it with a comment explaining why, never
# silently.
PERSONA_WORKING_TREE_MAX_LINES=5

_panel_files() {
  local f
  while read -r f; do
    printf '%s\n' "${REPO_ROOT}/reviewers/${f}"
  done < <(python3 "${SCRIPTS}/personas_manifest.py" --list panel-files)
}

setup_file() {
  local file
  local files=()
  mkdir -p "${BATS_FILE_TMPDIR}/prose"
  while IFS= read -r file; do
    files+=("$file")
  done < <(_panel_files)
  files+=("${REPO_ROOT}/reviewers/adversary.md")
  write_markdown_prose_files "${BATS_FILE_TMPDIR}/prose" "${files[@]}" || return 1
  read_markdown_links "${files[@]}" >"${BATS_FILE_TMPDIR}/prompt-links.json"
}

_resolve_persona_link() {
  resolve_markdown_link "$@" "${BATS_FILE_TMPDIR}/prompt-links.json"
}

# extract an H2 section up to the next H1 or H2.
_extract_section() {
  local file="$1" heading="$2"
  extract_markdown_section "$heading" true <"${BATS_FILE_TMPDIR}/prose/${file##*/}"
}

@test "addendums: manifest reports at least 1 panel file (link checks are non-vacuous)" {
  # A loop over an empty list passes for the wrong reason. Every per-persona
  # assertion below iterates the manifest, so this guards all of them.
  local count
  count=$(python3 "${SCRIPTS}/personas_manifest.py" --list panel-files | wc -l | tr -d ' ')
  [[ "$count" -ge 1 ]] || {
    echo "manifest reports $count panel files; the link checks below have"
    echo "nothing to assert against. Fix reviewers/personas.yaml."
    return 1
  }
}

@test "addendums: every shared addendum is declared in the manifest and exists on disk" {
  local declared
  declared=$(python3 "${SCRIPTS}/personas_manifest.py" --list addendums)

  local a
  for a in "$WORKING_TREE_ADDENDUM" "$HUMAN_COMMENTS_ADDENDUM" "$LOOP_HISTORY_ADDENDUM" "$OUTPUT_ADDENDUM" "$CONTEXT_ADDENDUM"; do
    grep -qxF "$a" <<<"$declared" || {
      echo "$a is not declared in reviewers/personas.yaml addendums:"
      echo "manifest addendums: $declared"
      echo ""
      echo "Fix reviewers/personas.yaml. An undeclared addendum also fails"
      echo "test_reviewer_enum_filesystem_sync.bats."
      return 1
    }
    [[ -f "${REPO_ROOT}/reviewers/${a}" ]] || {
      echo "$a is declared in reviewers/personas.yaml but missing from reviewers/"
      return 1
    }
  done
}

@test "addendums: every panel persona links the working-tree addendum, resolved on disk" {
  local files=()
  while IFS= read -r line; do files+=("$line"); done < <(_panel_files)

  local f section resolved expected
  expected="${REPO_ROOT_PHYSICAL}/reviewers/${WORKING_TREE_ADDENDUM}"
  for f in "${files[@]}"; do
    section=$(_extract_section "$f" "## Working tree")
    [[ -n "$section" ]] || {
      echo "'## Working tree' section missing in $f"
      echo "(every panel persona in reviewers/personas.yaml must carry the"
      echo " section linking ${WORKING_TREE_ADDENDUM}; without it the reviewer"
      echo " never reads the no-mutation rules and can revert the"
      echo " orchestrator's in-progress edit.)"
      return 1
    }
    resolved=$(_resolve_persona_link "$f" "$WORKING_TREE_ADDENDUM" "## Working tree")
    [[ -n "$resolved" ]] || {
      echo "'## Working tree' section in $f does not link ${WORKING_TREE_ADDENDUM}"
      echo "section body:"
      echo "$section" | sed 's/^/    /'
      return 1
    }
    [[ "$resolved" = "$expected" ]] || {
      echo "working-tree link in $f resolves to '$resolved', not '$expected'"
      return 1
    }
  done
}

@test "addendum link checks accept a symlinked checkout" {
  local linked_checkout="${BATS_TEST_TMPDIR}/checkout alias"
  ln -s "$REPO_ROOT_PHYSICAL" "$linked_checkout"
  run "$BATS_ROOT/bin/bats" -f '^addendums: every panel persona links the working-tree addendum, resolved on disk$' \
    "$linked_checkout/tests/bats/test_addendum_link_sync.bats"
  [[ "$status" -eq 0 && "$output" == *"ok 1 addendums: every panel persona links the working-tree addendum"* ]]
}

@test "addendums: the adversary links the working-tree addendum too" {
  # adversary.md is not in personas.yaml `panel:`, so the panel-driven test
  # above does not cover it. It runs in §4d.0, later in the iteration than the
  # panel and therefore closest in time to the §4e edit phase, which makes it
  # the highest-risk reviewer for clobbering work in progress.
  local f section resolved expected
  f="${REPO_ROOT}/reviewers/adversary.md"
  expected="${REPO_ROOT_PHYSICAL}/reviewers/${WORKING_TREE_ADDENDUM}"

  section=$(_extract_section "$f" "## Working tree")
  [[ -n "$section" ]] || {
    echo "'## Working tree' section missing in reviewers/adversary.md"
    echo "(the adversary is not in personas.yaml panel:, so the panel test"
    echo " above cannot catch this. It shares the same checkout and needs"
    echo " the same rules.)"
    return 1
  }
  resolved=$(_resolve_persona_link "$f" "$WORKING_TREE_ADDENDUM" "## Working tree")
  [[ "$resolved" = "$expected" ]] || {
    echo "adversary working-tree link resolves to '$resolved', not '$expected'"
    return 1
  }
}

@test "addendums: every panel persona links each panel-only addendum, resolved on disk" {
  local files=()
  while IFS= read -r line; do files+=("$line"); done < <(_panel_files)

  local f heading addendum section resolved expected
  for heading in "## Human comments addendum" "## Loop history addendum"; do
    case "$heading" in
    "## Human comments addendum") addendum="$HUMAN_COMMENTS_ADDENDUM" ;;
    *) addendum="$LOOP_HISTORY_ADDENDUM" ;;
    esac
    expected="${REPO_ROOT_PHYSICAL}/reviewers/${addendum}"
    for f in "${files[@]}"; do
      section=$(_extract_section "$f" "$heading")
      [[ -n "$section" ]] || {
        echo "'$heading' section missing in $f"
        return 1
      }
      resolved=$(_resolve_persona_link "$f" "$addendum" "$heading")
      [[ "$resolved" = "$expected" ]] || {
        echo "$addendum link in $f resolves to '$resolved', not '$expected'"
        return 1
      }
    done
  done
}

@test "addendums: history is checked before gates and delivered to the panel" {
  local skill="${REPO_ROOT}/SKILL.md" prepass handoff
  local command='LOOP_IDENTITY="$LOOP_IDENTITY" python3 "$SKILL_ROOT/scripts/pr_loop_state.py" panel-history --state <state.json> --selected-iteration "$LOOP_ITERATION"'
  prepass=$(read_markdown_section "$skill" '#### 4a. Gather context for this iteration' "$command" |
    sed -n '/^- PR comments for the panel: .*comments-phase entry decision/,$p' |
    grep -F "$command")
  [[ "$prepass" == *'`.loop_history`'*'`.previous_entry`'*'capture stderr for Step 5 and exit `SETUP_ERROR` before dispatching any gate or panel reviewer'* ]] || return 1
  handoff=$(read_markdown_section "$skill" '#### 4b. Run reviewers in parallel' |
    grep -F 'persona prompt from')
  [[ "$handoff" == *'`loop_history` computed in §4a, including on a forced full sweep'* ]]
}

@test "addendums: the adversary links neither panel-only addendum" {
  # Deliberate asymmetry, not an oversight: the adversary receives neither
  # human_comments nor loop_history (SKILL.md §4b, docs/adversary.md).
  # Asserting the absence keeps a future "add the missing link everywhere"
  # sweep from quietly handing it context the design withholds.
  local f addendum
  f="${REPO_ROOT}/reviewers/adversary.md"
  for addendum in "$HUMAN_COMMENTS_ADDENDUM" "$LOOP_HISTORY_ADDENDUM"; do
    # any mention covers inline, relative and reference-style links. grep exits 1 on
    # no match and 2 when it cannot read the file; only 1 passes.
    run grep -qF "$addendum" "$f"
    [[ "$status" -eq 1 ]] || {
      echo "reviewers/adversary.md links ${addendum} or could not be read (grep status $status);"
      echo "the adversary is intentionally not given that input (SKILL.md §4b)."
      return 1
    }
  done
}

@test "addendums: loop-history addendum keeps its re-raise rules" {
  local canonical="${REPO_ROOT}/reviewers/${LOOP_HISTORY_ADDENDUM}"
  local phrase

  # The links above pass with these rules edited out. Dropping the suggestions
  # rule turns a quiet persona into a withdrawal in Step 5; dropping the fixed
  # or Move B rules lets settled history hide a defect still at head.
  for phrase in \
    'A challenge requires new evidence' \
    'record or a decline only as a challenge' \
    'may be carried forward below `blocker`' \
    'still present at the current' \
    'the decline wins' \
    'record does not outrank `fixed`' \
    'would undo an earlier fix' \
    'Re-raise open in-scope suggestions and nits' \
    'If your procedure includes Move B, run it' \
    'A settled record matching a second instance takes precedence over' \
    'judge the remaining defect against the later fix'; do
    grep -qF "$phrase" "$canonical" || {
      echo "loop-history addendum no longer says '$phrase'"
      return 1
    }
  done
}

@test "addendums: working-tree addendum keeps its prohibition and permission canaries" {
  local canonical="${REPO_ROOT}/reviewers/${WORKING_TREE_ADDENDUM}"
  local phrase

  # Every destructive command the addendum prohibits. `git checkout --` is the
  # one that actually destroyed an in-progress edit; the rest are the same
  # hazard by another name. Losing any one of them from the prose guts the
  # rule while every link above still passes.
  for phrase in 'git checkout' 'git stash' 'git restore' 'git reset' 'git clean'; do
    grep -qF "$phrase" "$canonical" || {
      echo "working-tree addendum no longer names '$phrase'"
      echo "(the prohibition list is the whole point of the file; a rewrite"
      echo " that drops one of these leaves the link intact and the rule gone.)"
      return 1
    }
  done

  # a copy lets reviewers test mutations without changing the shared checkout.
  grep -qF 'on a copy' "$canonical" || {
    echo "working-tree addendum no longer permits mutation testing 'on a copy'"
    echo "reviewers need a separate copy for mutation checks"
    return 1
  }
}

@test "addendums: working-tree addendum keeps the no-write and re-verify rules" {
  local canonical="${REPO_ROOT}/reviewers/${WORKING_TREE_ADDENDUM}"

  # The destructive-git list is only half the contract. These two rules cover
  # the other half, and neither shares a phrase with that list, so the canaries
  # above pass with either one deleted outright.

  # No writes to the checkout. This is what stops a reviewer leaving a mutation
  # behind, tracked or untracked; an untracked leftover trips the Step 3.6
  # porcelain guard on the next resume just as an edit does.
  grep -qF 'Do not modify anything inside this checkout' "$canonical" || {
    echo "working-tree addendum no longer carries the no-write rule"
    echo "(without it a reviewer may leave a mutation behind, which is one of"
    echo " the two failure modes this addendum exists to prevent.)"
    return 1
  }

  # Re-verify against the supplied SHA when the tree is dirty. This is what
  # stops a finding raised against uncommitted bytes that are not part of the
  # PR at all.
  grep -qF 'every modified file the finding rests on' "$canonical" || {
    echo "working-tree addendum no longer tells reviewers to re-verify every"
    echo "modified file a finding rests on"
    echo "(this is the rule that keeps a finding from being raised against"
    echo " uncommitted bytes. do not pin it on 'git show <head_sha>:<path>':"
    echo " that string also appears in the mutation-testing block above, so"
    echo " the canary would pass with this paragraph deleted.)"
    return 1
  }
  grep -qF 'Uncommitted bytes are not this PR' "$canonical" || {
    echo "working-tree addendum lost the 'uncommitted bytes are not this PR' rule"
    return 1
  }
}

@test "addendums: each persona's Working tree section stays at or below the size cap" {
  local files=()
  while IFS= read -r line; do files+=("$line"); done < <(_panel_files)
  files+=("${REPO_ROOT}/reviewers/adversary.md")

  local f section nonblank
  for f in "${files[@]}"; do
    section=$(_extract_section "$f" "## Working tree")
    [[ -n "$section" ]] || continue # missing-section case is covered above
    nonblank=$(echo "$section" | grep -cE '\S' || true)
    [[ "$nonblank" -le "$PERSONA_WORKING_TREE_MAX_LINES" ]] || {
      echo "Working tree section in $f has $nonblank non-blank lines, cap is $PERSONA_WORKING_TREE_MAX_LINES"
      echo "(the cap exists so re-inlining the canonical body trips the test"
      echo " even when the link is preserved. If the stub legitimately needs"
      echo " to grow, raise PERSONA_WORKING_TREE_MAX_LINES with a comment.)"
      echo "section body:"
      echo "$section" | sed 's/^/    /'
      return 1
    }
  done
}

@test "addendums: every panel persona links the output addendum, resolved on disk" {
  local files=()
  while IFS= read -r line; do files+=("$line"); done < <(_panel_files)

  local f section resolved expected
  expected="${REPO_ROOT_PHYSICAL}/reviewers/${OUTPUT_ADDENDUM}"
  for f in "${files[@]}"; do
    section=$(_extract_section "$f" "## Output")
    [[ -n "$section" ]] || {
      echo "'## Output' section missing in $f"
      return 1
    }
    resolved=$(_resolve_persona_link "$f" "$OUTPUT_ADDENDUM" "## Output")
    [[ "$resolved" = "$expected" ]] || {
      echo "output link in $f resolves to '$resolved', not '$expected'"
      echo "(without it the reviewer is never told which keys the schema"
      echo " accepts, and an unlisted key costs a resend.)"
      return 1
    }
  done
}

@test "addendums: the adversary links the output addendum too" {
  local f section resolved expected
  f="${REPO_ROOT}/reviewers/adversary.md"
  expected="${REPO_ROOT_PHYSICAL}/reviewers/${OUTPUT_ADDENDUM}"

  section=$(_extract_section "$f" "## Output")
  [[ -n "$section" ]] || {
    echo "'## Output' section missing in reviewers/adversary.md"
    return 1
  }
  resolved=$(_resolve_persona_link "$f" "$OUTPUT_ADDENDUM" "## Output")
  [[ "$resolved" = "$expected" ]] || {
    echo "adversary output link resolves to '$resolved', not '$expected'"
    return 1
  }
}

# Asserts the output addendum has exactly one line starting with $1, and that the
# backticked values on it are exactly the strings jq filter $2 yields from the schema.
_assert_addendum_line_matches_schema() {
  local prefix="$1" filter="$2"
  local canonical="${REPO_ROOT}/reviewers/${OUTPUT_ADDENDUM}"
  local schema="${REPO_ROOT}/reviewers/output.schema.json"
  local count line listed expected

  count=$(grep -cF -- "$prefix" "$canonical" || true)
  [[ "$count" -eq 1 ]] || {
    echo "expected one addendum line starting '$prefix', found $count"
    return 1
  }
  line=$(grep -F -- "$prefix" "$canonical")
  listed=$(printf '%s\n' "${line#"$prefix"}" | grep -oE '`[^`]+`' | tr -d '`' | sort)
  expected=$(jq -r "${filter} | .[]" "$schema" | sort)
  [[ -n "$expected" && "$listed" = "$expected" ]] || {
    echo "addendum line '$prefix' does not match the schema at ${filter}"
    echo "addendum: $(echo "$listed" | tr '\n' ' ')"
    echo "schema:   $(echo "$expected" | tr '\n' ' ')"
    return 1
  }
}

@test "addendums: output addendum names exactly the schema's keys at each level" {
  local schema="${REPO_ROOT}/reviewers/output.schema.json"

  local pairs=(
    '- Top level:|.'
    '- Each finding:|.properties.findings.items'
    '- `evidence`:|.properties.evidence'
    '- `finding_evidence`:|.properties.findings.items.properties.finding_evidence'
  )

  local pair prefix object
  for pair in "${pairs[@]}"; do
    prefix="${pair%%|*}"
    object="${pair#*|}"
    _assert_addendum_line_matches_schema "$prefix" "${object} | .properties | keys"

    # "rejects any key it does not list" is only true of a closed object.
    jq -e "${object} | .additionalProperties == false" "$schema" >/dev/null || {
      echo "schema object ${object} is no longer closed; the addendum says"
      echo "the schema rejects any key it does not list, at every level."
      return 1
    }
  done
}

@test "addendums: output addendum names the schema's required keys and severity/scope values" {
  local items='.properties.findings.items'

  _assert_addendum_line_matches_schema '- Required at top level:' '.required'
  _assert_addendum_line_matches_schema '- Required in each finding:' "${items}.required"
  # Lists only the keys then.required adds to the finding's own required.
  _assert_addendum_line_matches_schema '- Also required when `scope` is `in_scope`:' \
    "${items}.required as \$base | ${items}.then.required - \$base"
  _assert_addendum_line_matches_schema '- `severity` is one of:' "${items}.properties.severity.enum"
  _assert_addendum_line_matches_schema '- `scope` is one of:' "${items}.properties.scope.enum"
}

@test "addendums: output addendum keeps its no-prose, no-null and no-top-level-summary canaries" {
  local canonical="${REPO_ROOT}/reviewers/${OUTPUT_ADDENDUM}"

  grep -qF 'the first character is' "$canonical" || {
    echo "output addendum no longer says the reply starts with the object"
    return 1
  }
  grep -qF 'No key accepts `null`. Leave out an optional key you have no value for.' "$canonical" || {
    echo "output addendum no longer tells reviewers to omit an unused key instead of sending null"
    return 1
  }
  grep -qF 'There is no top-level' "$canonical" || {
    echo "output addendum no longer rules out a top-level summary"
    return 1
  }
}

@test "addendums: the untuned panel personas link the context addendum instead of a copy" {
  local p f section resolved nonblank
  local expected="${REPO_ROOT_PHYSICAL}/reviewers/${CONTEXT_ADDENDUM}"
  for p in comments correctness performance readability requirements security tests; do
    f="${REPO_ROOT}/reviewers/${p}.md"
    section=$(_extract_section "$f" "## Context gathering")
    [[ -n "$section" ]] || {
      echo "Context gathering section missing in $f"
      return 1
    }
    resolved=$(_resolve_persona_link "$f" "$CONTEXT_ADDENDUM" "## Context gathering")
    [[ "$resolved" = "$expected" ]] || {
      echo "context link in $f resolves to '$resolved', expected '$expected'"
      return 1
    }
    nonblank=$(echo "$section" | grep -cE '\S' || true)
    [[ "$nonblank" -le 2 ]] || {
      echo "Context gathering section in $f has $nonblank non-blank lines, cap is 2"
      return 1
    }
    ! grep -qE '^## Procedure(:| —) context-gathering' "${BATS_FILE_TMPDIR}/prose/${f##*/}" || {
      echo "$f links ${CONTEXT_ADDENDUM} and still carries the old inline section"
      return 1
    }
  done
}

@test "addendums: shared context keeps the procedure and shallow-review rule" {
  local procedure
  procedure=$(read_markdown_prose "${REPO_ROOT}/reviewers/${CONTEXT_ADDENDUM}")
  grep -Fq '1. For every file in the diff, read it **in full**' <<<"$procedure"
  grep -Fq '2. For every changed exported/public symbol, grep the repo for callers and for tests that reference it' <<<"$procedure"
  grep -Fq 'skim them to verify the change is compatible' <<<"$procedure"
  grep -Fq 'verify they still cover the new behavior' <<<"$procedure"
  grep -Fq '3. For new files, grep for the basename and any new exports to confirm something consumes them' <<<"$procedure"
  grep -Fq '4. Record what you read in `evidence`' <<<"$procedure"
  grep -Fq 'An `approve` verdict with missing or empty `evidence.files_read` is flagged as a shallow review' <<<"$procedure"
}
