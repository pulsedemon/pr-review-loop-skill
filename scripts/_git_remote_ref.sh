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
