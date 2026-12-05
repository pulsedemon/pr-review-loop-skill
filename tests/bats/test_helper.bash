# Test helpers for bats. Sourced by every *.bats file via `load test_helper`.
#
# Conventions:
#   - REPO_ROOT points at the skill repo root.
#   - SCRIPTS points at $REPO_ROOT/scripts.
#   - Each test that needs an isolated git repo calls `make_tmp_repo` in setup().
#   - PATH stubs go in $BATS_TEST_TMPDIR/stubs and are prepended to PATH by
#     `stub_cmd <name> <script body>`.

REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
# Physical path — matches install.sh SOURCE_DIR (pwd -P) for marker assertions.
# shellcheck disable=SC2034  # used by *.bats files that `load` this helper
REPO_ROOT_PHYSICAL="$(cd "${REPO_ROOT}" && pwd -P)"

# Match install.sh inode_of: GNU -c first, then BSD -f.
inode_of() {
  local path="$1"
  stat -c '%i' "$path" 2>/dev/null || stat -f '%i' "$path"
}
# shellcheck disable=SC2034  # used by *.bats files that `load` this helper
SCRIPTS="${REPO_ROOT}/scripts"

# project active Markdown text and keep the markers used by contract checks.
read_markdown_prose() {
  PYTHONIOENCODING=utf-8 python3 -c '
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt

file, *literal = sys.argv[1:]
blocks = MarkdownIt().parse(Path(file).read_text(encoding="utf-8"))
quote_depth = code_depth = 0
heading = item = ""
for block in blocks:
    if block.type in ("blockquote_open", "blockquote_close"):
        quote_depth += block.nesting
    if quote_depth:
        continue
    if block.type == "html_block" and re.match(r"\s*</(?:pre|code)\b", block.content, re.I):
        code_depth = max(0, code_depth - 1)
    if block.type == "heading_open":
        heading = "#" * int(block.tag[1:]) + " " if block.level == 0 else ""
    if block.type == "list_item_open":
        item = block.info + block.markup + " "
    if block.type != "inline":
        continue
    if heading:
        if not code_depth:
            title = "".join(t.content for t in block.children if t.type in ("text", "code_inline"))
            print(heading + title)
        heading = item = ""
        continue
    parts = []
    for token in block.children or []:
        if token.type == "html_inline":
            tag = re.match(r"<(/?)(?:pre|code)\b", token.content, re.I)
            if tag and not token.content.endswith("/>"):
                code_depth = max(0, code_depth + (-1 if tag[1] else 1))
        if code_depth:
            continue
        if token.type == "text":
            parts.append(token.content.replace("[", "&#91;").replace("]", "&#93;"))
        elif token.type in ("strong_open", "strong_close", "em_open", "em_close"):
            parts.append(token.markup)
        elif token.type == "code_inline" and (
            token.content in literal
            or re.fullmatch(r"[^\s\[\]]+|<!-- pr-review-loop-summary -->", token.content)
        ):
            parts.append(f"`{token.content}`")
        elif token.type == "code_inline":
            parts.append("code")
        elif token.type == "link_open":
            href = token.attrGet("href")
            parts.append("[")
        elif token.type == "link_close":
            parts.append(f"]({href})")
        elif token.type in ("softbreak", "hardbreak"):
            parts.append("\n")
    prose = "".join(parts)
    if prose:
        print(item + re.sub(r"(?m)^(#{1,6} )", r"\\\1", prose))
    heading = item = ""
' "$@"
}

read_markdown_section() {
  local file="$1" heading="$2"
  shift 2
  read_markdown_prose "$file" "$@" | awk -v h="$heading" '
    BEGIN { level = index(h, " ") }
    $0 == h { active = 1; next }
    active && /^#+ / && index($0, " ") <= level { active = 0 }
    active { print }
  '
}

# read rows from the named table in a document section, including tables under lists.
read_markdown_table() {
  python3 -c '
import json
import sys
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

file, heading, first_column, *plain_columns = sys.argv[1:]
plain_columns = {int(column) for column in plain_columns}

def inline_text(inline):
    return "".join(token.content for token in inline.walk() if token.type in ("text", "code_inline"))

def read_row(row):
    cells = (cell.children[0] for cell in row.children)
    return [inline_text(cell) if index in plain_columns else cell.content for index, cell in enumerate(cells)]

root = SyntaxTreeNode(MarkdownIt().enable("table").parse(Path(file).read_text(encoding="utf-8")))
def tables(node):
    if node.type == "table":
        yield node
    elif node.type != "blockquote":
        for child in node.children:
            yield from tables(child)

active = False
rows = []
for node in root.children:
    if node.type == "heading" and node.tag in ("h1", "h2"):
        active = node.tag == "h2" and inline_text(node.children[0]) == heading
    if active:
        for table in tables(node):
            head, *bodies = table.children
            header, = head.children
            if inline_text(header.children[0].children[0]) != first_column:
                continue
            rows.extend(read_row(row) for body in bodies for row in body.children)
print(json.dumps(rows))
' "$@"
}

# index active links by their file and document-level section.
read_markdown_links() {
  python3 -c '
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

parser = MarkdownIt()
index = {}
for source in sys.argv[1:]:
    blocks = parser.parse(Path(source).read_text(encoding="utf-8"))
    links = []
    index[source] = links
    section = ""
    code_depth = 0
    quote_depth = 0
    for i, block in enumerate(blocks):
        if block.type in ("blockquote_open", "blockquote_close"):
            quote_depth += block.nesting
        if quote_depth:
            continue
        if block.type == "heading_open" and block.level == 0 and block.tag in ("h1", "h2"):
            text = "".join(t.content for t in blocks[i + 1].children if t.type in ("text", "code_inline"))
            section = "#" * int(block.tag[1:]) + " " + text
            continue
        if block.type == "html_block" and re.match(r"\s*</(?:pre|code)\b", block.content, re.I):
            code_depth = max(0, code_depth - 1)
        for token in block.children or []:
            if token.type == "html_inline":
                tag = re.match(r"<(/?)(?:pre|code)\b", token.content, re.I)
                if tag and not token.content.endswith("/>"):
                    code_depth = max(0, code_depth + (-1 if tag[1] else 1))
            if token.type != "link_open" or code_depth:
                continue
            url = urlsplit(token.attrGet("href"))
            if url.scheme or url.netloc:
                continue
            path = unquote(url.path)
            target = os.path.join(os.path.dirname(source), path)
            links.append({
                "section": section,
                "basename": os.path.basename(path),
                "destination": os.path.realpath(target) if os.path.isfile(target) else None,
            })
print(json.dumps(index))
' "$@"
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

# Create a fresh temp git repo under BATS_TEST_TMPDIR/repo and cd into it.
# Initializes an empty commit on branch "main" so HEAD is valid.
make_tmp_repo() {
  local dir="${1:-${BATS_TEST_TMPDIR}/repo}"
  mkdir -p "$dir"
  cd "$dir" || return 1
  git init -q -b main
  git config user.email "test@example.com"
  git config user.name "test"
  # isolate from the user's global signing config; an inherited
  # commit.gpgsign=true would block the empty bootstrap commit below.
  git config commit.gpgsign false
  git config tag.gpgsign false
  git commit -q --allow-empty -m "init"
}

# Copy the skill repo into a temp dir for tests that mutate skill files
# (e.g. corrupting a schema, stripping a version) and then run a script
# against the copy. Excludes dev-only trees — chiefly the 50 MB .venv,
# but also .git and lint caches — none of which any skill script reads.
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
  # (normal clone) or a file (a git worktree's gitdir pointer) — a trailing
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
    git -C "$dest" config user.email "test@example.com"
    git -C "$dest" config user.name "test"
    git -C "$dest" config commit.gpgsign false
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
  cat >"${stubdir}/${name}" <<EOF
#!/usr/bin/env bash
${body}
EOF
  chmod +x "${stubdir}/${name}"
  PATH="${stubdir}:${PATH}"
  export PATH
}

# Shared sonar prerequisite tests. Accepts the script path relative to $SCRIPTS.
# Usage in a @test: assert_sonar_exits_2_missing_cli "fetch_sonar.sh"
# shellcheck disable=SC2154  # $status and $output are set by bats `run`
assert_sonar_exits_2_missing_cli() {
  local script="$1"
  local p="${BATS_TEST_TMPDIR}/no-sonar"
  mkdir -p "$p"
  for cmd in bash git jq sed awk grep dirname cat; do
    if command -v "$cmd" >/dev/null 2>&1; then
      ln -sf "$(command -v "$cmd")" "$p/$cmd"
    fi
  done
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
