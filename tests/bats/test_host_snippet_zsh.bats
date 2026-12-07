#!/usr/bin/env bats

load test_helper

# Hosts paste these snippets into their own shell, which can be zsh. zsh reads a bare
# `$name:` as a history modifier (`$BASE_BRANCH:r` strips an extension) and `$name[` as
# a subscript, so both must be braced.
@test "host-run shell snippets brace variables zsh would extend" {
  local hits
  hits="$(
    set -o pipefail
    cd "$REPO_ROOT" &&
      find SKILL.md AGENTS.md docs reviewers gates templates ci-integrations \
        -path docs/superpowers -prune -o -name '*.md' -print | LC_ALL=C sort |
      xargs awk '
        FNR == 1 { fence = 0 }
        /^[[:space:]]*```/ {
          if (fence) { fence = 0 } else { fence = 1; shell = ($0 ~ /```(bash|sh)[[:space:]]*$/) }
          next
        }
        fence && shell && /\$[A-Za-z_][A-Za-z0-9_]*[:[]/ { print FILENAME ":" FNR ": " $0 }
      '
  )"
  [[ -z "$hits" ]] || {
    echo "brace these variables (\${name}) so zsh expands them like bash:"
    echo "$hits"
    return 1
  }
}
