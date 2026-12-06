#!/usr/bin/env bash

remote_ref_sha() {
  local remote="$1" ref="$2" rows
  rows=$(git ls-remote "$remote" "$ref") || return
  # ls-remote also matches a pattern against each slash-delimited ref suffix.
  awk -F '\t' -v ref="$ref" '
    $2 == ref { sha = $1; count++ }
    END {
      if (count > 1) exit 1
      if (count == 1) print sha
    }
  ' <<<"$rows"
}

github_origin_matches() {
  local url="$1" expected="$2" path=""
  local pattern='^(https?|ssh|git|git\+ssh|ssh\+git)://([^/@?#]+@)?github\.com/(.+)$'
  # match the authority first; a suffix also accepts foreign hosts and paths.
  if [[ "$url" == git@github.com:* ]]; then
    path="${url#git@github.com:}"
  elif [[ "$url" =~ $pattern ]]; then
    path="${BASH_REMATCH[3]}"
  fi
  [[ "${path%.git}" == "$expected" ]]
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  origin=$(git remote get-url origin) || exit 2
  github_origin_matches "$origin" "$1"
fi
