#!/usr/bin/env python3
"""Print a PR's head SHA and base branch tip as one JSON line.

Usage: pr_refs.py <owner> <repo> <pr_number>

Output: {"head": <sha>, "base": {"branch": <name>, "sha": <sha>}}. A failed read exits 1
with a `pr_refs:` diagnostic on stderr and nothing on stdout; bad arguments exit 2.
"""

import json
import sys

from state_errors import StateValidationError
from summary_comment import SummaryError, Target
from summary_recovery import observe_pr_refs


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not argv[2].isdigit():
        print("usage: pr_refs.py <owner> <repo> <pr_number>", file=sys.stderr)
        return 2
    owner, repo, number = argv
    try:
        refs = observe_pr_refs(Target(owner, repo, int(number)))
    except (SummaryError, StateValidationError) as exc:
        print(f"pr_refs: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(refs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
