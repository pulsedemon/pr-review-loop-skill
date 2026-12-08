"""State and request builders for completion-phase tests."""

from collections.abc import Sequence
from typing import Any

_REVIEWED_HEAD = "reviewed-head"
_REVIEWED_BASE = {"branch": "main", "sha": "1" * 40}


def comments(*, threads=(), issues=(), reviews=(), error=None) -> dict[str, Any]:
    return {
        "fetch_error": error,
        "issue_comments": list(issues),
        "review_comments": [],
        "reviews": list(reviews),
        "review_threads": list(threads),
    }


def state_reviewed_by(
    approvers: Sequence[str], iteration=1, *, baseline=None, ledger=()
) -> dict[str, Any]:
    """build a state whose current entry was reviewed by exactly `approvers`."""
    return {
        "iteration": iteration,
        "max_iterations": 15,
        "approvers_required_list": list(approvers),
        "comment_ledger": list(ledger),
        "history": [
            {
                "iteration": iteration,
                "head_sha_before": _REVIEWED_HEAD,
                "head_sha_after": _REVIEWED_HEAD,
                "review_base": dict(_REVIEWED_BASE),
                "reviewers_completed": list(approvers),
                "reviewer_errors": [],
                "human_comments": comments() if baseline is None else baseline,
                "adversary": {
                    "reviewer": "adversary",
                    "verdict": "approve",
                    "findings": [],
                    "evidence": {"files_read": ["scripts/check_exit_conditions.py"]},
                },
            }
        ],
    }


def completion_request(iteration=1, *, current=None) -> dict[str, Any]:
    return {
        "phase": "completion",
        "iteration": iteration,
        "comments": comments() if current is None else current,
        "current_head": _REVIEWED_HEAD,
        "remote_head": _REVIEWED_HEAD,
        "remote_base": dict(_REVIEWED_BASE),
    }
