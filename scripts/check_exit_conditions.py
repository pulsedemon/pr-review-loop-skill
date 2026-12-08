#!/usr/bin/env python3
"""decide iteration boundaries, comment completion, NO_PROGRESS, and CI_STUCK.

stdin accepts blockers and ci_failed_checks for the existing comparisons.
phases entry and comments use state.iteration + 1; comments requires a complete
comment envelope, as `comments` or inside the reviewed history `entry`, and returns
disposition_root_ids plus continue_full_panel.
edit requires the active iteration; at the last one it admits only an edit marked
fixed_after_approval. See docs/exit-conditions.md for completion
inputs and the persisted review evidence they match.
stdout contains a decision with the fields documented in docs/exit-conditions.md.
--state selects the persisted state file.
With --selected-iteration, validate the retained count and LOOP_IDENTITY before
deciding. Exit 15 indicates a superseded selection, another invocation's
reservation or a pending summary.
Exit 0 emits a decision.
Exit 2 reports malformed input or an unusable schema.
"""

import argparse
import json
import sys
from pathlib import Path

from comment_context import (
    comment_projection,
    discussion_changes,
    disposition_roots,
    reviewed_comments,
)
from finding_contract import is_open_blocker, located_fields_ok
from finding_matcher import is_match_or_summary
from jsonschema.exceptions import SchemaError
from pr_loop_state import (
    APPROVER_LIST,
    adversary_gave_up,
    iteration_committed,
    load_selected_state,
    promotion_sources,
    reviewed_head,
    valid_panel_reviewers,
    validate_comment_ledger,
    validate_persisted_findings,
    validate_review_base,
)
from state_errors import LoopConflict, StateSchemaError, StateValidationError
from summary_comment import SummaryError
from summary_recovery import base_holds, head_causes
from validate_reviewer_output import has_read_evidence, load_validator, response_errors

LOOKBACK = 2


def _blockers(entry: dict) -> list[dict] | None:
    """The entry's effective blocker set, or None if it cannot be trusted.

    state.json was written by a previous iteration, so malformed data is not a
    caller error to reject with exit 2. But skipping the bad items would leave
    a smaller set that a current set could match exactly, firing NO_PROGRESS on
    a blocker set that genuinely shrank. Treat the whole entry as unusable.
    """
    findings = entry.get("findings")
    try:
        validate_persisted_findings(findings)
    except StateSchemaError:
        raise
    except StateValidationError:
        return None
    promoted = promotion_sources(entry)
    if promoted is None:
        return None
    return [finding for finding in findings if is_open_blocker(finding, promoted)]


def _pairs_off(current: list[dict], previous: list[dict]) -> bool:
    """Whether every current blocker pairs with a distinct previous one.

    Augmenting-path matching rather than two containment scans: matching is
    neither transitive nor injective, so one current blocker can satisfy two
    previous ones (lines 10 and 20 both within the window of 15) and a set
    shrinking from two to one would read as unchanged.
    """
    partner: dict[int, int] = {}

    def assign(ci: int, seen: set[int]) -> bool:
        for pi, prev in enumerate(previous):
            if pi in seen or not is_match_or_summary(current[ci], prev):
                continue
            seen.add(pi)
            if pi not in partner or assign(partner[pi], seen):
                partner[pi] = ci
                return True
        return False

    return all(assign(ci, set()) for ci in range(len(current)))


def _same_set(current: list[dict], previous: list[dict]) -> bool:
    """Whether two blocker sets describe the same issues.

    Equal cardinality plus a one-to-one pairing. Containment alone, in either
    or both directions, lets candidates be reused: three blockers dropping to
    one is progress and must keep iterating.
    """
    if not current or not previous or len(current) != len(previous):
        return False
    return _pairs_off(current, previous)


def _check_no_progress(blockers: list[dict], history: list[dict]) -> str | None:
    if not blockers:
        return None
    # Compare against each of the last two entries separately. Pooling them
    # would let a current {A,B} match a union of {B} and {A} and fire on a set
    # that repeats neither iteration. An oscillation (A/B/A) repeats no
    # consecutive iteration, which is why history[-2] is consulted at all.
    for offset in range(1, LOOKBACK + 1):
        if len(history) < offset:
            break
        entry = history[-offset]
        if not isinstance(entry, dict):
            continue
        previous = _blockers(entry)
        if previous is not None and _same_set(blockers, previous):
            return f"blockers repeat history[-{offset}]"
    return None


def _check_ci_stuck(failed: list[str], history: list[dict]) -> str | None:
    # a skipped or unreadable entry cannot replace the last usable failure.
    if not failed:
        return None
    for entry in reversed(history):
        if not isinstance(entry, dict):
            continue
        # §4i records names only on a failure, so names riding on a success or
        # skipped entry are stale or malformed. Counting them would both fire
        # CI_STUCK spuriously and mask an older real failure behind them.
        if entry.get("ci_status") != "failure":
            continue
        previous = entry.get("ci_failed_checks")
        if (
            not isinstance(previous, list)
            or not previous
            or any(not isinstance(c, str) or not c.strip() for c in previous)
        ):
            continue
        # Intersection, not equality: {build, lint} followed by {build} is a
        # stuck build, and equality would read the departed lint as progress.
        shared = sorted(set(failed).intersection(previous))
        if shared:
            names = ", ".join(shared)
            return f"still failing since iteration {entry.get('iteration')}: {names}"
        return None
    return None


def _review_completion_reason(state: dict) -> str | None:
    required = state.get("approvers_required_list", APPROVER_LIST)
    if not valid_panel_reviewers(required) or not required:
        raise StateValidationError("invalid approvers_required_list")

    history = state.get("history")
    if not isinstance(history, list) or not history:
        return "missing current review record"
    entry = history[-1]
    if (
        not isinstance(entry, dict)
        or type(entry.get("iteration")) is not int
        or entry["iteration"] != state.get("iteration")
    ):
        return "missing current review record"
    head = reviewed_head(entry)
    if not isinstance(head, str) or not head.strip() or head != entry.get("head_sha_after"):
        return "current head requires review"

    completed = entry.get("reviewers_completed")
    if not valid_panel_reviewers(completed) or set(completed) != set(required):
        return "required panel reviews did not complete"
    reviewer_errors = entry.get("reviewer_errors", [])
    if not isinstance(reviewer_errors, list) or reviewer_errors:
        return "required panel review failed"
    if "adversary_error" in entry:
        return "final adversary review failed"

    try:
        adversary = entry.get("adversary")
        validator = load_validator()
        error = next(response_errors(validator, adversary), None)
    except (OSError, SchemaError, ValueError) as exc:
        raise StateValidationError(f"invalid or unreadable reviewer schema: {exc}") from exc
    if error is not None:
        return "missing or invalid final adversary response"
    if adversary.get("reviewer") != "adversary":
        return "final adversary identity mismatch"
    if not adversary["findings"] and adversary["verdict"] != "approve":
        return "final adversary returned no findings without approval"
    if adversary["verdict"] == "approve" and not has_read_evidence(adversary):
        return "final adversary approval lacks read evidence"
    if adversary_gave_up(entry):
        return "final adversary review did not complete"
    return None


def _completion(data: dict, state: dict) -> dict:
    for name in ("current_head", "remote_head"):
        value = data.get(name)
        if not isinstance(value, str) or not value.strip():
            raise StateValidationError(f"completion requires {name}")
    reason = _review_completion_reason(state)
    if reason is not None:
        return {"terminal_status": "REVIEW_INCOMPLETE", "reason": reason}
    entry = state["history"][-1]
    head = reviewed_head(entry)
    causes = head_causes(head, current_head=data["current_head"], remote_head=data["remote_head"])
    if causes:
        return {
            "terminal_status": "EXTERNAL_PUSH",
            "reason": "head changed after review",
            "causes": causes,
        }
    if "review_base" not in entry:
        return {"terminal_status": "REVIEW_INCOMPLETE", "reason": "missing reviewed PR base"}
    remote_base = data.get("remote_base")
    validate_review_base(remote_base, "remote_base")
    if not base_holds(entry["review_base"], remote_base, head):
        return {
            "terminal_status": "EXTERNAL_PUSH",
            "reason": "PR base changed after review",
            "base_changed": True,
        }
    current = comment_projection(data.get("comments"))
    if current is None:
        return {"terminal_status": "REVIEW_INCOMPLETE", "reason": "incomplete comment content"}
    previous = reviewed_comments(state)
    if previous is None:
        return {"terminal_status": "REVIEW_INCOMPLETE", "reason": "missing reviewed comments"}
    ledger = state.get("comment_ledger", [])
    validate_comment_ledger(ledger)
    handled = {entry["id"] for entry in ledger}
    previous_required = {
        root_id for root_id, thread in previous["threads"].items() if thread["required"]
    }
    if previous_required - handled:
        return {
            "terminal_status": "REVIEW_INCOMPLETE",
            "reason": "required replies remain unhandled",
        }
    changed_roots, feedback_changed = discussion_changes(previous, current)
    current_required = {
        root_id for root_id, thread in current["threads"].items() if thread["required"]
    }
    unchanged_unhandled = current_required & set(previous["threads"]) - handled - changed_roots
    if unchanged_unhandled:
        return {
            "terminal_status": "REVIEW_INCOMPLETE",
            "reason": "required replies remain unhandled",
        }
    if feedback_changed:
        if data["iteration"] >= state["max_iterations"]:
            return {
                "terminal_status": "MAX_ITERATIONS",
                "reason": "new comments require another iteration",
            }
        return {
            "terminal_status": None,
            "reason": "new review comments",
            "continue_full_panel": True,
        }
    return {
        "terminal_status": None,
        "reason": "comment handling complete",
        "continue_full_panel": False,
    }


def _comment_iteration(data: dict, state: dict) -> dict:
    if "entry" in data:
        entry = data["entry"]
        if not isinstance(entry, dict):
            raise StateValidationError("entry must be an object")
        comments = entry.get("human_comments")
        code_changed = iteration_committed(entry)
    else:
        comments = data.get("comments")
        code_changed = False
    current = comment_projection(comments)
    if current is None:
        return {"terminal_status": "REVIEW_INCOMPLETE", "reason": "incomplete comment content"}
    ledger = state.get("comment_ledger", [])
    validate_comment_ledger(ledger)
    previous = reviewed_comments(state)
    handled = {receipt["id"] for receipt in ledger}
    roots = disposition_roots(
        previous,
        current,
        handled,
        code_changed=code_changed,
    )
    _, feedback_changed = discussion_changes(previous, current)
    return {
        "terminal_status": None,
        "reason": "discussion context inspected",
        "disposition_root_ids": sorted(roots),
        "continue_full_panel": feedback_changed,
    }


def decide(data: dict, state: dict) -> dict:
    phase = data.get("phase")
    if phase is not None:
        if not isinstance(phase, str) or phase not in {"entry", "comments", "edit", "completion"}:
            raise StateValidationError("phase must be entry, comments, edit, or completion")
        limit = state.get("max_iterations")
        completed = state.get("iteration")
        if type(limit) is not int or limit < 1 or type(completed) is not int or completed < 0:
            raise StateValidationError("state requires valid iteration and max_iterations")
        iteration = completed + 1 if phase in {"entry", "comments"} else data.get("iteration")
        if type(iteration) is not int or iteration < 1:
            raise StateValidationError("iteration must be a positive integer")
        expected = completed if phase == "completion" else completed + 1
        if iteration != expected:
            raise StateValidationError("iteration does not match the persisted completed count")
        edit_needs_review = (
            phase == "edit" and iteration == limit and data.get("fixed_after_approval") is not True
        )
        if iteration > limit or edit_needs_review:
            return {"terminal_status": "MAX_ITERATIONS", "reason": "iteration budget exhausted"}
        if phase == "completion":
            return _completion(data, state)
        if phase == "comments":
            return _comment_iteration(data, state)
        if phase == "entry":
            return {"terminal_status": None, "reason": "iteration budget available"}

    history = state.get("history")
    if not isinstance(history, list):
        history = []

    blockers = data.get("blockers") or []
    reason = _check_no_progress(blockers, history)
    if reason:
        return {"terminal_status": "NO_PROGRESS", "reason": reason}

    failed = data.get("ci_failed_checks") or []
    reason = _check_ci_stuck(failed, history)
    if reason:
        return {"terminal_status": "CI_STUCK", "reason": reason}

    return {"terminal_status": None, "reason": "no exit condition met"}


def _fail(message: str, status: int = 2) -> int:
    print(f"check_exit_conditions: {message}", file=sys.stderr)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="check iteration, review completion, and repeated failures"
    )
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--selected-iteration", type=int)
    args = parser.parse_args(argv)

    try:
        data = json.load(sys.stdin)
    except ValueError as e:
        return _fail(f"stdin is not valid JSON: {e}")
    if not isinstance(data, dict):
        return _fail("stdin must be a JSON object")

    for key in ("blockers", "ci_failed_checks"):
        value = data.get(key)
        if value is not None and not isinstance(value, list):
            return _fail(f"{key} must be a list or null")
    for finding in data.get("blockers") or []:
        if not isinstance(finding, dict):
            return _fail("every blocker must be an object")
        if not isinstance(finding.get("summary"), str):
            return _fail("every blocker needs a string 'summary'")
        if not located_fields_ok(finding):
            return _fail("every blocker's 'file'/'line' must be a string/integer")
    for check in data.get("ci_failed_checks") or []:
        if not isinstance(check, str):
            return _fail("every ci_failed_checks entry must be a string")

    try:
        state = load_selected_state(args.state, args.selected_iteration)
    except LoopConflict as e:
        return _fail(str(e), 15)
    except StateValidationError as e:
        return _fail(str(e))

    try:
        decision = decide(data, state)
    except (StateValidationError, SummaryError) as e:
        return _fail(str(e))
    json.dump(decision, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
