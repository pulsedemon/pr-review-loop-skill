#!/usr/bin/env bash
# count_new_loc.sh: count added LOC vs. base, excluding generated/lock/snapshot files.
#
# Usage:
#   count_new_loc.sh <base_branch>
#
# Output to stdout:
#   line 1: total added LOC after exclusions (integer)
#   line 2+: TSV of "<added>\t<deleted>\t<path>" for each INCLUDED file
#
# Output to stderr (diagnostics):
#   one line per excluded file, "# excluded: <path>" or "# excluded (binary): <path>".
#   Capture stderr separately if you need the exclusion list.
#
# Exits:
#   0: counted successfully
#   1: usage error
#   2: git error (not a repo, base ref missing, etc.)

set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 <base_branch>" >&2
  exit 1
fi

BASE="$1"

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "ERROR: not inside a git repository." >&2
  exit 2
fi

# show-ref matches the exact ref; rev-parse would fall back to refs/tags/<name>.
if ! BASE_SHA=$(git show-ref --verify --hash "refs/remotes/origin/$BASE" 2>/dev/null) &&
  ! BASE_SHA=$(git show-ref --verify --hash "refs/heads/$BASE" 2>/dev/null); then
  echo "ERROR: base branch 'origin/$BASE' (and local '$BASE') not found." >&2
  exit 2
fi

# is_excluded: return 0 if path should be excluded from the count.
is_excluded() {
  local path="$1"
  # depth-independent directory excludes (monorepo-safe)
  if [[ "$path" =~ (^|/)(vendor|node_modules|dist|build|\.next|__snapshots__)(/|$) ]]; then
    return 0
  fi
  case "$path" in
    # lock files. a case pattern's * also matches /, so *.lock covers every depth.
    package-lock.json | */package-lock.json) return 0 ;;
    pnpm-lock.yaml | */pnpm-lock.yaml) return 0 ;;
    go.sum | */go.sum) return 0 ;;
    *.lock) return 0 ;;
    # generated markers
    *.generated.*) return 0 ;;
    *.gen.go) return 0 ;;
    *_generated.go) return 0 ;;
    *.pb.go) return 0 ;;
    *.pb.ts) return 0 ;;
    # snapshots (extension-based)
    *.snap) return 0 ;;
  esac
  return 1
}

# captured first: inside process substitution a failed diff would read as a zero count.
# the loop below skips printf when this is empty, or it would read one blank row.
if ! NUMSTAT=$(git -c core.quotepath=false diff --numstat "$BASE_SHA...HEAD"); then
  exit 2
fi

TOTAL=0
INCLUDED_LINES=""
EXCLUDED_LINES=""

while IFS=$'\t' read -r added deleted path; do
  # git diff --numstat emits renames as either
  #   "old/path => new/path"            (whole-path rename)
  # or
  #   "{old => new}/shared/suffix"      (partial-path rename)
  # collapse both to the post-rename path before exclusion matching and TSV emission.
  if [[ "$path" == *"{"*" => "*"}"* ]]; then
    path="${path/\{*\ =\>\ /}"
    path="${path/\}/}"
  elif [[ "$path" == *" => "* ]]; then
    path="${path##*\ =\>\ }"
  fi
  # binary diffs show as "-" for both added and deleted; skip them.
  if [[ "$added" == "-" || "$deleted" == "-" ]]; then
    EXCLUDED_LINES+="# excluded (binary): $path"$'\n'
    continue
  fi
  if is_excluded "$path"; then
    EXCLUDED_LINES+="# excluded: $path"$'\n'
    continue
  fi
  TOTAL=$((TOTAL + added))
  INCLUDED_LINES+="${added}"$'\t'"${deleted}"$'\t'"${path}"$'\n'
done < <(if [[ -n "$NUMSTAT" ]]; then printf '%s\n' "$NUMSTAT"; fi)

printf '%s\n' "$TOTAL"
if [[ -n "$INCLUDED_LINES" ]]; then
  printf '%s' "$INCLUDED_LINES"
fi
if [[ -n "$EXCLUDED_LINES" ]]; then
  printf '%s' "$EXCLUDED_LINES" >&2
fi
