#!/usr/bin/env python3
"""Shared state and metric helpers for the PR review loop."""

from __future__ import annotations

import argparse
import fcntl
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Any, cast
from uuid import uuid4

from append_metric import append_record
from comment_context import comment_projection, disposition_roots, reviewed_comments
from finding_contract import (
    classification_error,
    finding_key,
    is_open_blocker,
    owners,
    source_reviewers_error,
)
from jsonschema import Draft202012Validator
from jsonschema import exceptions as schema_errors
from referencing.exceptions import Unresolvable
from schema_references import SchemaIndex, index_schema
from select_panel import full_panel_selection
from state_errors import LoopConflict, StateSchemaError, StateValidationError
from summary_comment import (
    MARKER,
    MutationRejected,
    SummaryError,
    Target,
    authenticated_user,
    find_summary,
    held_stop_signals,
    with_attempt_marker,
    without_attempt_marker,
    write_summary,
)
from summary_recovery import (
    CI_TIMEOUT,
    EXTERNAL_PUSH_CAUSES,
    Recovery,
    approval_change,
    has_ci_sentence,
    head_causes,
    observe_recovery,
    still_publishable,
    with_ci_sentence,
)

STATE_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "templates" / "state.schema.json"

# Source of truth: reviewers/personas.yaml `panel:`. This duplicate is kept here
# so state operations stay free of a runtime pyyaml dependency, which the
# preconditions do not require. Drift is guarded by test_approver_list_matches_manifest
# in scripts/tests/test_pr_loop_state.py: update both together.
APPROVER_LIST = [
    "correctness",
    "tests",
    "security",
    "performance",
    "readability",
    "yagni",
    "requirements",
    "comments",
    "error_handling",
    "type_design",
    "blind_spots",
]
DEFAULT_ADVERSARY_PANEL_VISIBILITY = "full"
# promote_findings.py writes these into demoted[]; they are not synthesizer demotions.
LOOP_WRITTEN_TEST_REASON = "loop_written_test"
_STATUS_ENUM = "/properties/status/enum"
_HISTORY_PROPERTIES = "/properties/history/items/properties"
_PANEL_SELECTION = f"{_HISTORY_PROPERTIES}/panel_selection"
SUMMARY_STATUSES = frozenset(
    {
        "SUCCESS",
        "MAX_ITERATIONS",
        "NO_PROGRESS",
        "TESTS_REGRESSED",
        "CI_STUCK",
        "EXTERNAL_PUSH",
        "SCOPE_SPLIT_RECOMMENDED",
        "USER_STOPPED",
    }
)
_TERMINAL_SCHEMA_RECOVERY_STATUSES = frozenset(
    {
        "setup_error",
        "external_push",
        "max_iterations",
        "scope_split_recommended",
        "review_incomplete",
        "ci_stuck",
        "no_progress",
        "tests_regressed",
        "user_stopped",
    }
)
REQUIRED_META_KEYS = (
    "url",
    "number",
    "title",
    "baseRefName",
    "headRefName",
    "headRefOid",
)


@functools.cache
def _load_state_schema() -> tuple[SchemaIndex, Draft202012Validator, set[str]]:
    """defer the schema read so _main can report failures as exit 2."""
    try:
        schema = json.loads(STATE_SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, RecursionError, ValueError) as exc:
        raise StateSchemaError(f"failed to read state schema {STATE_SCHEMA_PATH}: {exc}") from exc
    try:
        Draft202012Validator.check_schema(schema)
    except schema_errors.SchemaError as exc:
        pointer = "/" + "/".join(map(str, exc.absolute_path))
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: {pointer}: {exc.message}") from exc
    except RecursionError as exc:
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: exceeds schema recursion limit") from exc
    except OverflowError as exc:
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: invalid state schema: {exc}") from exc
    try:
        indexed = index_schema(schema, STATE_SCHEMA_PATH)
    except ValueError as exc:
        raise StateSchemaError(str(exc)) from exc
    return indexed, Draft202012Validator(schema, registry=indexed.registry), set()


def _schema_at(pointer: str) -> Any:
    schema, _, _ = _load_state_schema()
    node = schema.document
    try:
        for key in pointer.split("/")[1:]:
            node = node[key]
    except (KeyError, TypeError) as exc:
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: cannot read {pointer} ({exc})") from exc
    return node


def _schema_strings_at(pointer: str) -> list[str]:
    values = _schema_at(pointer)
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: {pointer} must be a list of strings")
    return values


def validate_timestamp(value: Any, label: str) -> None:
    """reject missing, malformed, or timezone-less completion timestamps."""
    if (
        not isinstance(value, str)
        or re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?"
            r"(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
            value,
        )
        is None
    ):
        raise StateValidationError(f"{label} must be a timestamp with a timezone")
    try:
        datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    except ValueError as exc:
        raise StateValidationError(f"{label} must be a timestamp with a timezone") from exc


def has_completion_marker(state: dict[str, Any]) -> bool:
    if "completed_at" not in state:
        return False
    validate_timestamp(state["completed_at"], "completed_at")
    return True


def validate_comment_ledger(ledger: Any) -> None:
    if not isinstance(ledger, list):
        raise StateValidationError("comment_ledger must be a list")
    seen: set[str] = set()
    allowed = {"id", "source", "disposition", "replied_at", "reason"}
    for entry in ledger:
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise StateValidationError("invalid comment_ledger entry")
        comment_id = entry.get("id")
        if not isinstance(comment_id, str) or not comment_id or comment_id in seen:
            raise StateValidationError("invalid comment_ledger entry")
        seen.add(comment_id)
        disposition = entry.get("disposition")
        if (
            entry.get("source") != "review_comment"
            or disposition not in ("addressed", "deferred")
            or (
                (disposition == "deferred" or "reason" in entry)
                and (not isinstance(entry.get("reason"), str) or not entry["reason"])
            )
        ):
            raise StateValidationError("invalid comment_ledger entry")
        validate_timestamp(entry.get("replied_at"), "comment_ledger.replied_at")


def build_initial_state(
    *,
    owner: str,
    repo: str,
    max_iterations: int,
    started_at: str,
    meta: dict[str, Any],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build the initial state.json payload."""
    missing = [key for key in REQUIRED_META_KEYS if key not in meta]
    if missing:
        raise StateValidationError(f"meta JSON missing required key(s): {', '.join(missing)}")
    if max_iterations < 1:
        raise StateValidationError(
            f"max_iterations must be >= 1 for initial state (got '{max_iterations}')"
        )
    author = meta.get("author")
    pr_author = author.get("login", "") if isinstance(author, dict) else ""
    return {
        "pr_url": meta["url"],
        "pr_number": meta["number"],
        "owner": owner,
        "repo": repo,
        "title": meta["title"],
        "base_branch": meta["baseRefName"],
        "head_branch": meta["headRefName"],
        "initial_head_sha": meta["headRefOid"],
        "pr_author": pr_author,
        "loop_id": uuid4().hex,
        "loop_started_at": started_at,
        "iteration": 0,
        "max_iterations": max_iterations,
        "dry_run": dry_run,
        "status": "running",
        "history": [],
        "pr_scope_mode": "auto",
        "max_new_loc": 1000,
        "approvers_required": "all",
        "approvers_required_list": APPROVER_LIST.copy(),
        "suggestion_promotion_threshold": 0,
        "adversary_promotion": False,
        "adversary_solo_promotion": False,
        "adversary_panel_visibility": DEFAULT_ADVERSARY_PANEL_VISIBILITY,
        "shallow_adversary_runs": 0,
    }


def load_state(path: str | Path) -> dict[str, Any]:
    """Read and parse state.json."""
    state = _read_state(path, missing_ok=False)
    assert state is not None
    return state


def _validate_summary_body(body: str, status: str) -> None:
    marker, _, text = body.partition("\n")
    if marker != MARKER:
        raise StateValidationError("summary body must begin with the summary marker")
    # an unclosed comment hides the rest of the body on GitHub.
    if not re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.DOTALL).strip():
        raise StateValidationError("summary body must have visible text after the summary marker")
    if status == "SUCCESS" and not has_ci_sentence(body):
        raise StateValidationError(
            'approval summary must lead with "all review checks pass." and its CI statement'
        )
    # catches the ready template under another status; free-form approval wording is the host's.
    if status != "SUCCESS" and has_ci_sentence(body):
        raise StateValidationError(f"{status} summary cannot lead with the approval statement")


def _validate_reviewed_base(state: dict[str, Any]) -> None:
    final_head = _resume_head(state, _validated_iteration(state, require_present=True))
    if not state["history"]:
        raise StateValidationError("approval publication requires a completed review")
    entry = state["history"][-1]
    if reviewed_head(entry) != final_head:
        raise StateValidationError("approval publication requires a review of the final head")
    if "review_base" not in entry:
        raise StateValidationError("approval publication requires a reviewed base")
    validate_review_base(entry["review_base"], "review_base")


def validate_review_base(value: Any, label: str) -> None:
    validate_history_field("review_base", value, label)
    try:
        result = subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{value['branch']}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise StateValidationError(f"cannot validate {label}.branch ({exc})") from exc
    if result.returncode:
        raise StateValidationError(f"{label}.branch must be a valid Git branch name")


def _read_state(path: str | Path, *, missing_ok: bool) -> dict[str, Any] | None:
    try:
        with Path(path).open(encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        if missing_ok and isinstance(exc, FileNotFoundError):
            return None
        raise StateValidationError(f"failed to read state.json ({exc})") from exc
    except ValueError as exc:
        raise StateValidationError(f"failed to parse state.json ({exc})") from exc
    if not isinstance(data, dict):
        raise StateValidationError("state.json top level must be an object")
    if "pending_summary" in data:
        _, validator, _ = _load_state_schema()
        pending = data["pending_summary"]
        error = next(validator.descend(pending, _schema_at("/properties/pending_summary")), None)
        if error is not None:
            field = ".".join(["pending_summary", *map(str, error.absolute_path)])
            raise StateValidationError(f"invalid {field}: {error.message}")
        _validate_summary_body(pending["body"], pending["status"])
        if pending["status"] == "SUCCESS" or pending.get("base_changed"):
            _validate_reviewed_base(data)
        replacement = pending.get("replacement", {})
        if "body" in replacement:
            _validate_summary_body(replacement["body"], replacement["status"])
    return data


def loop_identity(state: dict[str, Any]) -> list[Any]:
    owner, repo, number = (_required_field(state, key) for key in ("owner", "repo", "pr_number"))
    generation = state.get("loop_id")
    identity = [owner, repo, number, generation]
    if not _valid_identity(identity) or ("loop_id" in state and generation is None):
        raise StateValidationError("invalid loop identity in state.json")
    return identity


def _valid_identity(identity: Any) -> bool:
    return (
        isinstance(identity, list)
        and len(identity) == 4
        and all(isinstance(part, str) and part for part in identity[:2])
        and type(identity[2]) is int
        and identity[2] > 0
        and (identity[3] is None or isinstance(identity[3], str) and bool(identity[3]))
    )


def selected_identity(*, allow_unbound: bool = False) -> list[Any] | None:
    raw = os.environ.get("LOOP_IDENTITY")
    if raw is None:
        raise StateValidationError(
            "LOOP_IDENTITY is required. Reload the skill or restart the host."
        )
    identity = _load_json_arg(raw, "LOOP_IDENTITY")
    if identity is None and allow_unbound:
        return None
    if not _valid_identity(identity):
        raise StateValidationError("LOOP_IDENTITY must identify a selected loop")
    return identity


def selected_iteration() -> int:
    iteration = _load_json_arg(os.environ.get("LOOP_ITERATION", "null"), "LOOP_ITERATION")
    if type(iteration) is not int or iteration < 0:
        raise StateValidationError("LOOP_ITERATION must be the retained completed count")
    return iteration


def normalize_whole_number(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


@contextmanager
def state_lock(path: str | Path) -> Iterator[None]:
    with Path(path).with_name("state.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _matches_loop(state: dict[str, Any], expected: list[Any] | None) -> bool:
    return not has_completion_marker(state) and loop_identity(state) == expected


def require_current_loop(state: dict[str, Any], expected: list[Any] | None, iteration: int) -> None:
    if not _matches_loop(state, expected):
        raise LoopConflict("selected loop is no longer the matching unfinished loop")
    if _validated_iteration(state, require_present=False) != iteration:
        raise LoopConflict("selected loop advanced since it was read")


def require_writable_iteration(state: dict[str, Any]) -> None:
    reservation = state.get("iteration_reservation")
    if reservation is not None and reservation != os.environ.get("LOOP_RESERVATION"):
        raise LoopConflict("another invocation has reserved the iteration")
    if state.get("pending_summary") is not None:
        raise LoopConflict("the selected loop has a pending PR summary")


def require_scope_mutable(state: dict[str, Any]) -> None:
    if "iteration_reservation" in state or "pending_summary" in state:
        raise LoopConflict("scope cannot change during iteration writes or summary publication")


def _scope_aborted(state: dict[str, Any]) -> bool:
    return _optional_dict(state.get("pr_scope"), "pr_scope").get("user_decision") == "abort"


def load_selected_state(path: str | Path, iteration: int | None) -> dict[str, Any]:
    state = load_state(path)
    if iteration is not None:
        require_current_loop(state, selected_identity(), iteration)
        require_writable_iteration(state)
    return state


def json_deep_copy(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _validate_optional_status(status: Any) -> None:
    if status is None:
        return
    if not isinstance(status, str):
        raise StateValidationError("status must be a string when present")
    statuses = _schema_strings_at(_STATUS_ENUM)
    if status not in statuses:
        allowed = ", ".join(sorted(statuses))
        raise StateValidationError(f"status must be one of: {allowed}")


def _validate_ci_status(ci_status: Any) -> None:
    if not isinstance(ci_status, str) or not ci_status.strip():
        raise StateValidationError("ci_status must be a non-empty string")
    ci_statuses = _schema_strings_at(f"{_HISTORY_PROPERTIES}/ci_status/enum")
    if ci_status not in ci_statuses:
        allowed = ", ".join(sorted(ci_statuses))
        raise StateValidationError(f"ci_status must be one of: {allowed}")


def _validate_ci_failed_checks(entry: dict[str, Any]) -> None:
    # a recorded failure needs usable names for CI_STUCK to compare.
    if entry.get("ci_status") != "failure":
        return
    checks = entry.get("ci_failed_checks")
    if not isinstance(checks, list) or not checks:
        raise StateValidationError(
            "ci_failed_checks must be a non-empty list when ci_status is 'failure'"
        )
    for check in checks:
        if not isinstance(check, str) or not check.strip():
            raise StateValidationError("every ci_failed_checks entry must be a non-empty string")


def validate_panel_selection(panel_selection: Any) -> None:
    if not isinstance(panel_selection, dict):
        raise StateValidationError("panel_selection must be an object")

    required = _schema_strings_at(f"{_PANEL_SELECTION}/required")
    properties = _schema_at(f"{_PANEL_SELECTION}/properties")
    if set(required) != set(properties) or set(required) != set(full_panel_selection([])):
        raise StateSchemaError(
            f"{STATE_SCHEMA_PATH}: panel_selection.required and properties must match panel output"
        )
    for field in required:
        if field not in panel_selection:
            raise StateValidationError(f"panel_selection missing required field '{field}'")

    unexpected = sorted(set(panel_selection) - set(required))
    if unexpected:
        raise StateValidationError(
            "panel_selection has unexpected field(s): " + ", ".join(unexpected)
        )

    mode = panel_selection["mode"]
    modes = _schema_strings_at(f"{_PANEL_SELECTION}/properties/mode/enum")
    if mode not in modes:
        allowed = ", ".join(sorted(modes))
        raise StateValidationError(f"panel_selection.mode must be one of: {allowed}")

    for field in required:
        if field == "mode":
            continue
        value = panel_selection[field]
        if source_reviewers_error(value):
            raise StateValidationError(f"panel_selection.{field} must be a list of strings")


def valid_panel_reviewers(names: Any) -> bool:
    if source_reviewers_error(names):
        return False
    unique = set(names)
    return len(names) == len(unique) and unique.issubset(APPROVER_LIST)


def adversary_gave_up(entry: dict) -> bool:
    """prevent review completion when the legacy flag is set or unreadable."""
    return entry.get("adversary_shallow_giveup", False) is not False


def _invalid_history_items(field: str) -> list[dict]:
    if field == "findings":
        finding = {
            "reviewer": "tests",
            "severity": "blocker",
            "scope": "in_scope",
            "summary": "finding",
        }
        return [{}] + [
            finding | {key: None} for key in ("detail", "suggested_fix", "finding_evidence")
        ]
    promotion = {
        "file": "example.py",
        "line": 42,
        "summary": "finding",
        "promoted_from": "suggestion",
        "promoted_by": "adversary",
        "source_reviewers": ["adversary"],
    }
    invalid = [{}] + [
        {key: value for key, value in promotion.items() if key != missing} for missing in promotion
    ]
    if field == "addressed":
        invalid.append({"fixed_from": "suggestion"})
    return invalid


def _check_history_items(indexed: SchemaIndex, validator: Draft202012Validator, field: str) -> None:
    pointer = f"{_HISTORY_PROPERTIES}/{field}"
    array_rule = indexed.locations.get(pointer)
    item_rule = indexed.locations.get(f"{pointer}/items")
    if item_rule is None:
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: cannot read {pointer}/items")
    if not isinstance(item_rule.value, dict):
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: {pointer}/items must be a schema object")
    if array_rule.value.get("prefixItems"):
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: {field} must use one item rule")
    resolver = indexed.registry.resolver(item_rule.resource_uri)
    for invalid in _invalid_history_items(field):
        if next(validator.descend(invalid, item_rule.value, resolver=resolver), None) is None:
            raise StateSchemaError(f"{STATE_SCHEMA_PATH}: {field}.items accepts malformed records")


def validate_history_field(field: str, value: Any, label: str, *, item: bool = False) -> None:
    schema, validator, checked_items = _load_state_schema()
    pointer = f"{_HISTORY_PROPERTIES}/{field}"
    if item:
        pointer += "/items"
    location = schema.locations.get(pointer)
    if location is None:
        raise StateSchemaError(f"{STATE_SCHEMA_PATH}: cannot read {pointer}")
    try:
        if field in ("findings", "addressed", "deferred") and field not in checked_items:
            _check_history_items(schema, validator, field)
            checked_items.add(field)
        errors = validator.descend(
            value, location.value, resolver=schema.registry.resolver(location.resource_uri)
        )
        error = schema_errors.best_match(errors)
    except Unresolvable as exc:
        reference = getattr(exc, "ref", None) or str(exc)
        raise StateSchemaError(
            f"{STATE_SCHEMA_PATH}: {pointer} has an unresolved schema reference {reference!r}"
        ) from exc
    except RecursionError as exc:
        raise StateSchemaError(
            f"{STATE_SCHEMA_PATH}: {pointer} exceeds schema recursion limit"
        ) from exc
    if error is not None:
        path = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in error.absolute_path)
        raise StateValidationError(f"{label}{path}: {error.message}")


def addressed_record_field(record: Any, label: str) -> str:
    """validate an addressed record, including legacy deferrals stored there."""
    field = "addressed"
    if (
        isinstance(record, dict)
        and record.get("promotion_reason") == "evidence_verification_failed"
    ):
        field = "deferred"
    validate_history_field(field, record, label, item=True)
    return field


def validate_persisted_findings(
    findings: Any, label: str = "findings", *, allow_source_only: bool = False
) -> None:
    rows = _list(findings, label)
    for index, finding in enumerate(rows):
        if reason := classification_error(finding):
            raise StateValidationError(f"{label}[{index}]: {reason}")
    if allow_source_only:
        rows = [
            {"reviewer": finding["source_reviewers"][0], **finding}
            if "reviewer" not in finding
            else finding
            for finding in rows
        ]
    validate_history_field("findings", rows, label)


def promotion_sources(entry: dict) -> dict[tuple, set[str]] | None:
    """return owners by promotion key, or None when provenance is unreadable."""
    addressed = entry.get("addressed", [])
    if not isinstance(addressed, list):
        return None
    promotions: dict[tuple, set[str]] = {}
    for index, record in enumerate(addressed):
        if isinstance(record, str):
            continue
        try:
            field = addressed_record_field(record, f"addressed[{index}]")
        except StateSchemaError:
            raise
        except StateValidationError:
            return None
        if field == "addressed" and record.get("promoted_from") == "suggestion":
            promotions.setdefault(finding_key(record), set()).update(record["source_reviewers"])
    return promotions


def promotion_source_reviewers_error(sources: Any) -> str | None:
    if error := source_reviewers_error(sources):
        return error
    for source in sources:
        if source != "adversary" and source not in APPROVER_LIST:
            return f"unknown source reviewer {source!r}"
    return None


def _validate_promotion_sources(record: dict, label: str) -> None:
    if error := promotion_source_reviewers_error(record["source_reviewers"]):
        raise StateValidationError(f"{label}: {error}")


def validate_current_deferrals(records: Any) -> None:
    validate_history_field("deferred", records, "deferred")
    for index, record in enumerate(records):
        if isinstance(record, str):
            continue
        label = f"deferred[{index}]"
        _validate_promotion_sources(record, label)
        if (
            record["promoted_by"] != "adversary"
            or record.get("promotion_reason") != "evidence_verification_failed"
            or record["source_reviewers"] != ["adversary"]
        ):
            raise StateValidationError(f"{label}: expected a failed adversary evidence check")


def _validate_new_history_field(field: str, records: Any) -> None:
    if field == "deferred":
        validate_current_deferrals(records)
        return
    validate_history_field(field, records, field)
    if field == "reviewer_errors":
        for record in records:
            if not record["reviewer"].strip():
                raise StateValidationError("reviewer_errors must identify each reviewer by name")
            if not record["error"].strip():
                raise StateValidationError("reviewer_errors must include a nonblank diagnostic")
    if field == "shallow_review" and source_reviewers_error(records):
        raise StateValidationError("shallow_review must contain nonblank reviewer names")
    if field != "addressed" or not isinstance(records, list):
        return
    for index, record in enumerate(records):
        if isinstance(record, dict) and "source_reviewers" in record:
            _validate_promotion_sources(record, f"{field}[{index}]")


def _validate_non_negative_int(value: Any, label: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise StateValidationError(f"{label} must be a non-negative integer")


def _validate_pr_scope_file_entry(file_entry: Any, label: str) -> None:
    if isinstance(file_entry, str):
        if not file_entry.strip():
            raise StateValidationError(f"{label} must be a non-empty string")
        return
    if not isinstance(file_entry, dict):
        raise StateValidationError(f"{label} must be a string or partial-file object")
    path = file_entry.get("path")
    hunks = file_entry.get("hunks")
    if not isinstance(path, str) or not path.strip():
        raise StateValidationError(f"{label}.path must be a non-empty string")
    if (
        not isinstance(hunks, list)
        or not hunks
        or any(not isinstance(item, str) or not item.strip() for item in hunks)
    ):
        raise StateValidationError(f"{label}.hunks must be a non-empty list of non-empty strings")


def _validate_pr_scope_update(pr_scope: dict[str, Any]) -> None:
    if "threshold" in pr_scope:
        threshold = pr_scope["threshold"]
        if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 1:
            raise StateValidationError("pr_scope.threshold must be an integer >= 1")
    if "new_loc_total" in pr_scope:
        _validate_non_negative_int(pr_scope["new_loc_total"], "pr_scope.new_loc_total")
    if "per_file" in pr_scope:
        per_file = pr_scope["per_file"]
        if not isinstance(per_file, list):
            raise StateValidationError("pr_scope.per_file must be a list")
        for index, entry in enumerate(per_file):
            label = f"pr_scope.per_file[{index}]"
            if not isinstance(entry, dict):
                raise StateValidationError(f"{label} must be an object")
            for field in ("path", "added", "deleted"):
                if field not in entry:
                    raise StateValidationError(f"{label} missing required field '{field}'")
            if not isinstance(entry["path"], str) or not entry["path"].strip():
                raise StateValidationError(f"{label}.path must be a non-empty string")
            _validate_non_negative_int(entry["added"], f"{label}.added")
            _validate_non_negative_int(entry["deleted"], f"{label}.deleted")
    if "excluded_paths" in pr_scope:
        excluded_paths = pr_scope["excluded_paths"]
        if not isinstance(excluded_paths, list) or any(
            not isinstance(item, str) or not item.strip() for item in excluded_paths
        ):
            raise StateValidationError("pr_scope.excluded_paths must be a list of strings")
    if "agent_errors" in pr_scope:
        agent_errors = pr_scope["agent_errors"]
        if not isinstance(agent_errors, list) or any(
            not isinstance(item, str) or not item.strip() for item in agent_errors
        ):
            raise StateValidationError("pr_scope.agent_errors must be a list of non-empty strings")
    if "verdict" in pr_scope:
        verdicts = _schema_strings_at("/properties/pr_scope/properties/verdict/enum")
        if pr_scope["verdict"] not in verdicts:
            allowed = ", ".join(sorted(verdicts))
            raise StateValidationError(f"pr_scope.verdict must be one of: {allowed}")
    if "verdict" in pr_scope and pr_scope["verdict"] in {"atomic", "request_split"}:
        summary = pr_scope.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise StateValidationError(
                "pr_scope.summary must be a non-empty string for atomic/request_split verdicts"
            )
    elif "summary" in pr_scope and not isinstance(pr_scope["summary"], str):
        raise StateValidationError("pr_scope.summary must be a string")
    if "splits" in pr_scope:
        splits = pr_scope["splits"]
        if not isinstance(splits, list):
            raise StateValidationError("pr_scope.splits must be a list")
        for split_index, split in enumerate(splits):
            label = f"pr_scope.splits[{split_index}]"
            if not isinstance(split, dict):
                raise StateValidationError(f"{label} must be an object")
            for field in ("name", "rationale", "files", "estimated_new_loc"):
                if field not in split:
                    raise StateValidationError(f"{label} missing required field '{field}'")
            for field in ("name", "rationale"):
                if not isinstance(split[field], str) or not split[field].strip():
                    raise StateValidationError(f"{label}.{field} must be a non-empty string")
            files = split["files"]
            if not isinstance(files, list):
                raise StateValidationError(f"{label}.files must be a list")
            for file_index, file_entry in enumerate(files):
                _validate_pr_scope_file_entry(file_entry, f"{label}.files[{file_index}]")
            _validate_non_negative_int(split["estimated_new_loc"], f"{label}.estimated_new_loc")
            if "depends_on" in split:
                depends_on = split["depends_on"]
                if not isinstance(depends_on, list) or any(
                    not isinstance(item, str) or not item.strip() for item in depends_on
                ):
                    raise StateValidationError(f"{label}.depends_on must be a list of strings")
    if "remaining_in_original" in pr_scope:
        remaining = pr_scope["remaining_in_original"]
        if not isinstance(remaining, list) or any(
            not isinstance(item, str) or not item.strip() for item in remaining
        ):
            raise StateValidationError("pr_scope.remaining_in_original must be a list of strings")
    if "user_decision" in pr_scope:
        decisions = _schema_strings_at("/properties/pr_scope/properties/user_decision/enum")
        if pr_scope["user_decision"] not in decisions:
            allowed = ", ".join(sorted(decisions))
            raise StateValidationError(f"pr_scope.user_decision must be one of: {allowed}")


def apply_pr_scope_update(
    *, state: dict[str, Any], pr_scope: dict[str, Any] | None, status: str | None = None
) -> dict[str, Any]:
    """Return a copy of state with the Step 3.5 pr_scope block updated."""

    _validate_optional_status(status)
    updated = json_deep_copy(state)
    if pr_scope is None:
        updated.pop("pr_scope", None)
    else:
        _validate_pr_scope_update(pr_scope)
        updated["pr_scope"] = json_deep_copy(pr_scope)
    if status is not None:
        updated["status"] = status
    return updated


def _validate_heads(entry: dict[str, Any]) -> None:
    for field in ("head_sha_before", "head_sha_after"):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise StateValidationError(f"{field} must be a non-empty string")


def _validate_fixed_after_approval(entry: dict[str, Any]) -> None:
    validate_history_field(
        "fixed_after_approval", entry["fixed_after_approval"], "fixed_after_approval"
    )
    if not iteration_committed(entry):
        raise StateValidationError("fixed_after_approval requires a fix commit")
    if entry["ci_status"] not in ("success", "skipped"):
        raise StateValidationError(
            "fixed_after_approval requires CI that passed or found no checks"
        )
    if not any(
        isinstance(record, dict) and "fixed_from" in record for record in entry.get("addressed", [])
    ):
        raise StateValidationError("fixed_after_approval requires a fixed_from record")
    promoted = promotion_sources(entry)
    if promoted is None:
        raise StateValidationError("fixed_after_approval requires readable promotion provenance")
    if any(is_open_blocker(finding, promoted) for finding in entry["findings"]):
        raise StateValidationError(
            "fixed_after_approval cannot mark an iteration that fixed a blocker"
        )


def append_history_entry(
    *,
    state: dict[str, Any],
    entry: dict[str, Any],
    status: str | None = None,
    comment_updates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Append one history[] entry and advance the top-level iteration counter."""

    ledger = state.get("comment_ledger", [])
    has_reviewed_comments = "human_comments" in entry and not state.get("dry_run", False)
    if comment_updates is not None or has_reviewed_comments:
        validate_comment_ledger(ledger)
    if comment_updates is not None:
        validate_comment_ledger(comment_updates)
        if comment_updates and not has_reviewed_comments:
            raise StateValidationError(
                "comment updates require reviewed comments in a non-dry-run append"
            )
    for field in ("head_sha_before", "head_sha_after", "findings", "ci_status", "panel_selection"):
        if field not in entry:
            raise StateValidationError(f"history entry missing required field '{field}'")
    _validate_optional_status(status)
    _validate_heads(entry)
    if "review_base" in entry:
        validate_review_base(entry["review_base"], "review_base")
    validate_persisted_findings(entry["findings"])
    for index, finding in enumerate(entry["findings"]):
        if not finding["reviewer"].strip():
            raise StateValidationError(f"findings[{index}].reviewer must be a nonblank name")
    _validate_ci_status(entry["ci_status"])
    _validate_ci_failed_checks(entry)
    validate_panel_selection(entry["panel_selection"])
    for field in (
        "demoted",
        "addressed",
        "deferred",
        "reviewer_errors",
        "shallow_review",
    ):
        if field in entry:
            _validate_new_history_field(field, entry[field])
    if "reviewers_completed" in entry and not valid_panel_reviewers(entry["reviewers_completed"]):
        raise StateValidationError("reviewers_completed must contain unique panel names")
    if "fixed_after_approval" in entry:
        _validate_fixed_after_approval(entry)

    if has_reviewed_comments:
        current_comments = comment_projection(entry["human_comments"])
        if current_comments is None:
            raise StateValidationError("cannot record incomplete reviewed comments")
        handled = {receipt["id"] for receipt in ledger}
        needed = disposition_roots(
            reviewed_comments(state),
            current_comments,
            handled,
            code_changed=iteration_committed(entry),
        )
        recorded = {receipt["id"] for receipt in comment_updates or []}
        missing = sorted(needed - recorded)
        if missing:
            raise StateValidationError("missing fresh comment dispositions: " + ", ".join(missing))

    updated = json_deep_copy(state)
    if comment_updates is not None:
        updated_ledger = {receipt["id"]: receipt for receipt in ledger}
        updated_ledger.update({receipt["id"]: receipt for receipt in comment_updates})
        updated["comment_ledger"] = json_deep_copy(list(updated_ledger.values()))
    history = updated.get("history")
    if history is None:
        history = []
        updated["history"] = history
    if not isinstance(history, list):
        raise StateValidationError("state.json field 'history' must be a list")

    current_iteration = _validated_iteration(updated, require_present=False)
    next_iteration = current_iteration + 1
    entry_copy = json_deep_copy(entry)
    explicit_iteration = entry_copy.get("iteration")
    if explicit_iteration is not None and explicit_iteration != next_iteration:
        raise StateValidationError(
            "history entry iteration must match next iteration "
            f"({next_iteration}, got '{explicit_iteration}')"
        )
    entry_copy["iteration"] = next_iteration
    entry_copy["findings_recorded"] = True
    history.append(entry_copy)
    updated["iteration"] = next_iteration
    if status is not None:
        updated["status"] = status
    return updated


def _validated_iteration(state: dict[str, Any], *, require_present: bool) -> int:
    raw = state.get("iteration")
    if raw is None and require_present:
        raise StateValidationError("state.json missing required .iteration field")
    if raw is None:
        return 0
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise StateValidationError(f".iteration must be a non-negative integer (got '{raw}')")
    return raw


def _resume_head(state: dict[str, Any], completed: int) -> str:
    history = state.get("history")
    if not isinstance(history, list) or len(history) != completed:
        raise StateValidationError("history length must match completed iteration count")
    if history:
        latest = history[-1]
        if (
            not isinstance(latest, dict)
            or not isinstance(latest.get("iteration"), int)
            or isinstance(latest["iteration"], bool)
            or latest["iteration"] != completed
        ):
            raise StateValidationError(
                "latest history iteration must match completed iteration count"
            )
        expected_head = latest.get("head_sha_after")
    else:
        expected_head = state.get("initial_head_sha")
    if not isinstance(expected_head, str) or not expected_head.strip():
        raise StateValidationError("recorded resume head must be a non-empty string")
    return expected_head


def resume_decision(
    *, state: dict[str, Any], current_head: str, remote_head: str
) -> dict[str, Any]:
    """return the next iteration or a terminal decision without changing state.

    an at-cap required-fix commit returns `finish_fix_commit`: it resumes at its CI wait.
    """

    completed = _validated_iteration(state, require_present=True)
    expected_head = _resume_head(state, completed)
    maximum = state.get("max_iterations")
    if not isinstance(maximum, int) or isinstance(maximum, bool) or maximum < 1:
        raise StateValidationError("max_iterations must be an integer >= 1")
    causes = head_causes(expected_head, current_head=current_head, remote_head=remote_head)
    if causes:
        return {
            "terminal_status": "EXTERNAL_PUSH",
            "reason": "local or remote head differs from the recorded resume head",
            "causes": causes,
            "next_iteration": None,
        }

    if _scope_aborted(state):
        return {
            "terminal_status": "SCOPE_SPLIT_RECOMMENDED",
            "reason": "recorded scope decision is abort",
            "next_iteration": None,
        }
    if completed == maximum and state["history"][-1].get("fixed_after_approval") is True:
        return {
            "terminal_status": None,
            "reason": "required-fix commit awaits its CI wait and completion gate",
            "next_iteration": None,
            "finish_fix_commit": True,
        }
    if completed >= maximum:
        return {
            "terminal_status": "MAX_ITERATIONS",
            "reason": "all permitted iterations are complete",
            "next_iteration": None,
        }
    return {
        "terminal_status": None,
        "reason": "local and remote heads match the recorded resume head",
        "next_iteration": completed + 1,
    }


def _list(value: Any, label: str) -> list[Any]:
    """Reject null: read as empty, it would hide the panel's earlier decisions."""
    if not isinstance(value, list):
        raise StateValidationError(f"{label} must be a list")
    return value


def _objects(value: Any, label: str) -> list[dict[str, Any]]:
    if not all(isinstance(item, dict) for item in _list(value, label)):
        raise StateValidationError(f"{label} entries must be objects")
    return value


def _fixed_item(
    record: dict[str, Any], iteration: Any, commit: Any, reviewers: set[str]
) -> dict[str, Any]:
    item: dict[str, Any] = {"iteration": iteration, "commit": commit, "summary": record["summary"]}
    if record.get("reviewer") != "ci" and "detail" in record:
        item["detail"] = record["detail"]
    for key in ("file", "line", "suggested_fix"):
        if key in record:
            item[key] = record[key]
    if reviewers:
        item["reviewers"] = sorted(reviewers)
    return item


def iteration_committed(entry: dict[str, Any]) -> bool:
    """True when the iteration committed; the no-commit paths record equal head SHAs."""
    return entry.get("head_sha_before") != entry.get("head_sha_after")


def reviewed_head(entry: dict[str, Any]) -> Any:
    """The head this entry approved: a required-fix commit after approval counts as reviewed."""
    return entry.get(
        "head_sha_after" if entry.get("fixed_after_approval") is True else "head_sha_before"
    )


def panel_history(state: dict[str, Any]) -> dict[str, list[Any]]:
    """What earlier iterations decided about findings, for the §4b panel prompt's `loop_history`.

    `fixed` reads promotion and `fixed_from` records too, because a promoted suggestion
    keeps `severity: "suggestion"` in `findings` while §4e fixes it as a blocker.
    """
    out: dict[str, list[Any]] = {"demoted": [], "fixed": [], "notes": [], "deferred": []}
    for entry in _objects(state.get("history"), "state.json field 'history'"):
        iteration = entry.get("iteration")
        validate_history_field("iteration", iteration, "history entry iteration")
        label = f"history[{iteration}].findings"
        findings = entry.get("findings")
        validate_persisted_findings(findings, label, allow_source_only=True)
        if "demoted" in entry:
            validate_history_field("demoted", entry["demoted"], f"history[{iteration}].demoted")
            out["demoted"].extend({"iteration": iteration, **record} for record in entry["demoted"])

        addressed = _list(entry.get("addressed", []), f"history[{iteration}].addressed")
        fixed_records = []
        for index, value in enumerate(addressed):
            label = f"history[{iteration}].addressed[{index}]"
            if isinstance(value, str):
                out["notes"].append({"iteration": iteration, "note": value})
            elif addressed_record_field(value, label) == "deferred":
                out["deferred"].append({"iteration": iteration, "entry": value})
            else:
                fixed_records.append(value)
        if "deferred" in entry:
            validate_history_field("deferred", entry["deferred"], f"history[{iteration}].deferred")
            out["deferred"].extend({"iteration": iteration, "entry": d} for d in entry["deferred"])

        _validate_heads(entry)
        commit = entry["head_sha_after"]
        if not iteration_committed(entry) or entry.get("tests_regressed") is True:
            continue
        for f in findings:
            if f.get("severity") == "blocker" and f.get("scope") == "in_scope":
                out["fixed"].append(_fixed_item(f, iteration, commit, owners(f)))
        for record in fixed_records:
            # promotions come only from in-scope findings; a required fix can be either scope
            matches = [
                f
                for f in findings
                if ("fixed_from" in record or f.get("scope") == "in_scope")
                and f.get("severity") == record.get("promoted_from", record.get("fixed_from"))
                and all(f.get(k) == record.get(k) for k in ("file", "line", "summary"))
            ]
            # replay preserves schema-valid legacy labels, even when writers now reject them.
            reviewers = set(record.get("source_reviewers", []))
            if len(matches) == 1:
                record = matches[0]
                reviewers.update(owners(record))
            out["fixed"].append(_fixed_item(record, iteration, commit, reviewers))
    return out


def _jq_default(value: Any, default: Any) -> Any:
    return default if value is None or value is False else value


def _default_if_none(value: Any, default: Any) -> Any:
    return default if value is None else value


def _required_field(state: dict[str, Any], field: str) -> Any:
    value = state.get(field)
    if value is None:
        raise StateValidationError(f"state.json missing required field '{field}'")
    return value


def _optional_list(value: Any, label: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise StateValidationError(f"{label} must be a list")
    return value


def _optional_dict(value: Any, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise StateValidationError(f"{label} must be an object")
    return value


def _count_severity(findings: list[Any], severity: str) -> int:
    return sum(
        1
        for finding in findings
        if isinstance(finding, dict) and finding.get("severity") == severity
    )


def _count_promotion_reason(items: list[Any], promotion_reason: str) -> int:
    return sum(
        1
        for item in items
        if isinstance(item, dict) and item.get("promotion_reason") == promotion_reason
    )


def _count_synthesizer_demotions(demoted: list[Any]) -> int:
    return sum(
        1
        for record in demoted
        if not (isinstance(record, dict) and record.get("reason") == LOOP_WRITTEN_TEST_REASON)
    )


def _count_non_empty_review_bodies(reviews: list[Any]) -> int:
    return sum(1 for review in reviews if isinstance(review, dict) and review.get("body", "") != "")


_MODEL_ROUTING_PHASES = ("delta_gate", "reviewer", "adversary")


def _build_models_summary(model_routing: dict[str, Any]) -> dict[str, str]:
    """Summarize history[-1].model_routing as phase -> resolved model label.

    Value is the concrete `model` string when the host recorded one, else the
    portable `tier` (e.g. 'inherit'). Only phases with a dict entry are
    emitted; non-dict phase entries are skipped. The caller
    (build_iteration_metric) always passes a dict: it runs model_routing
    through _optional_dict first, which normalizes an absent field to {}
    and rejects a non-dict, so this function never sees None itself.
    """
    summary: dict[str, str] = {}
    for phase in _MODEL_ROUTING_PHASES:
        entry = model_routing.get(phase)
        if not isinstance(entry, dict):
            continue
        model = entry.get("model")
        tier = entry.get("tier")
        if isinstance(model, str) and model:
            summary[phase] = model
        elif isinstance(tier, str) and tier:
            summary[phase] = tier
    return summary


def _history_tail(state: dict[str, Any]) -> dict[str, Any]:
    history = state.get("history")
    if history is not None and not isinstance(history, list):
        raise StateValidationError("state.json field 'history' must be a list")
    if not history:
        raise StateValidationError(
            "history[] is empty; refusing to emit zero-filled record "
            "(SKILL.md §4i contract violated)"
        )
    tail = history[-1]
    if not isinstance(tail, dict):
        raise StateValidationError("history[-1] must be an object")
    return tail


def build_iteration_metric(
    *,
    state: dict[str, Any],
    timestamp: str,
) -> dict[str, Any]:
    """Build the per-iteration metric payload from state.json."""
    hist = _history_tail(state)
    iteration = _validated_iteration(state, require_present=True)
    findings = _optional_list(hist.get("findings"), "history[-1] field 'findings'")
    addressed = _optional_list(hist.get("addressed"), "history[-1] field 'addressed'")
    deferred = _optional_list(hist.get("deferred"), "history[-1] field 'deferred'")
    demoted = _optional_list(hist.get("demoted"), "history[-1] field 'demoted'")
    shallow_review = _optional_list(
        hist.get("shallow_review"), "history[-1] field 'shallow_review'"
    )
    reviewer_errors = _optional_list(
        hist.get("reviewer_errors"), "history[-1] field 'reviewer_errors'"
    )
    human_comments = _optional_dict(
        hist.get("human_comments"), "history[-1] field 'human_comments'"
    )
    issue_comments = _optional_list(
        human_comments.get("issue_comments"), "history[-1].human_comments.issue_comments"
    )
    review_comments = _optional_list(
        human_comments.get("review_comments"), "history[-1].human_comments.review_comments"
    )
    reviews = _optional_list(human_comments.get("reviews"), "history[-1].human_comments.reviews")
    model_routing = _optional_dict(hist.get("model_routing"), "history[-1] field 'model_routing'")

    return {
        "kind": "iteration",
        "ts": timestamp,
        "pr": _metric_pr(state),
        "iteration": iteration,
        "ci_status": _jq_default(hist.get("ci_status"), "skipped"),
        "n_blockers": _count_severity(findings, "blocker"),
        "n_suggestions": _count_severity(findings, "suggestion"),
        "n_nits": _count_severity(findings, "nit"),
        "n_demoted": _count_synthesizer_demotions(demoted),
        "n_shallow": len(shallow_review),
        "n_reviewer_errors": len(reviewer_errors),
        "n_issue_comments": len(issue_comments),
        "n_review_comments": len(review_comments),
        "n_reviews": _count_non_empty_review_bodies(reviews),
        "promoted": {
            "multi_source": _count_promotion_reason(addressed, "multi_source"),
            "adversary_endorsed": _count_promotion_reason(addressed, "adversary_endorsed"),
            "evidence_gated_solo_adversary": _count_promotion_reason(
                addressed, "evidence_gated_solo_adversary"
            ),
        },
        "failed": {
            "evidence_verification": _count_promotion_reason(
                deferred, "evidence_verification_failed"
            )
        },
        "adversary_ran": (
            _jq_default(hist.get("adversary"), None) is not None
            or _jq_default(hist.get("adversary_error"), None) is not None
        ),
        "shallow_adversary_runs": _jq_default(state.get("shallow_adversary_runs"), 0),
        "models": _build_models_summary(model_routing),
    }


def _wall_clock_seconds(state: dict[str, Any], now: datetime | None) -> int:
    started_at = state.get("loop_started_at")
    if started_at is None:
        return -1
    if not isinstance(started_at, str):
        raise StateValidationError("loop_started_at must be a string when present")
    if not started_at:
        return -1
    current = now or datetime.now(UTC)
    try:
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StateValidationError(
            f"loop_started_at must be an ISO 8601 timestamp (got '{started_at}')"
        ) from exc
    if started.tzinfo is None:
        raise StateValidationError(
            f"loop_started_at must include a timezone offset or Z suffix (got '{started_at}')"
        )
    return int(current.timestamp()) - int(started.timestamp())


def build_terminal_metric(
    *,
    state: dict[str, Any],
    terminal_status: str,
    timestamp: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the terminal rollup metric payload from state.json."""
    status = terminal_status.lower()
    try:
        terminal = set(_schema_strings_at(_STATUS_ENUM)) - {"running"}
    except StateValidationError:
        # early exits must still be recorded if the schema cannot load.
        if status not in _TERMINAL_SCHEMA_RECOVERY_STATUSES:
            raise
    else:
        if status not in terminal:
            allowed = ", ".join(sorted(s.upper() for s in terminal))
            raise StateValidationError(
                f"terminal status must be one of {allowed}, got '{terminal_status}'"
            )
    iteration = _validated_iteration(state, require_present=False)
    history = state.get("history")
    if not isinstance(history, list):
        raise StateValidationError("state.json field 'history' must be a present list")
    approvers_required_list = _optional_list(
        state.get("approvers_required_list"), "state.json field 'approvers_required_list'"
    )

    totals = {
        "blockers": 0,
        "suggestions": 0,
        "nits": 0,
        "demoted": 0,
        "shallow_iterations": 0,
        "reviewer_errors": 0,
        "promoted_multi_source": 0,
        "promoted_adversary_endorsed": 0,
        "promoted_evidence_gated_solo_adversary": 0,
        "evidence_verification_failed": 0,
        "issue_comments_seen_total": 0,
        "review_comments_seen_total": 0,
        "reviews_seen_total": 0,
    }

    for entry in history:
        if not isinstance(entry, dict):
            continue
        findings = _optional_list(entry.get("findings"), "history entry field 'findings'")
        totals["blockers"] += _count_severity(findings, "blocker")
        totals["suggestions"] += _count_severity(findings, "suggestion")
        totals["nits"] += _count_severity(findings, "nit")

        demoted = _optional_list(entry.get("demoted"), "history entry field 'demoted'")
        totals["demoted"] += _count_synthesizer_demotions(demoted)

        shallow_review = _optional_list(
            entry.get("shallow_review"), "history entry field 'shallow_review'"
        )
        if shallow_review:
            totals["shallow_iterations"] += 1

        reviewer_errors = _optional_list(
            entry.get("reviewer_errors"), "history entry field 'reviewer_errors'"
        )
        totals["reviewer_errors"] += len(reviewer_errors)

        addressed = _optional_list(entry.get("addressed"), "history entry field 'addressed'")
        deferred = _optional_list(entry.get("deferred"), "history entry field 'deferred'")
        totals["promoted_multi_source"] += _count_promotion_reason(addressed, "multi_source")
        totals["promoted_adversary_endorsed"] += _count_promotion_reason(
            addressed, "adversary_endorsed"
        )
        totals["promoted_evidence_gated_solo_adversary"] += _count_promotion_reason(
            addressed, "evidence_gated_solo_adversary"
        )
        totals["evidence_verification_failed"] += _count_promotion_reason(
            deferred, "evidence_verification_failed"
        )

        human_comments = _optional_dict(
            entry.get("human_comments"), "history entry field 'human_comments'"
        )
        totals["issue_comments_seen_total"] += len(
            _optional_list(
                human_comments.get("issue_comments"),
                "history entry human_comments.issue_comments",
            )
        )
        totals["review_comments_seen_total"] += len(
            _optional_list(
                human_comments.get("review_comments"),
                "history entry human_comments.review_comments",
            )
        )
        totals["reviews_seen_total"] += _count_non_empty_review_bodies(
            _optional_list(human_comments.get("reviews"), "history entry human_comments.reviews")
        )

    return {
        "kind": "terminal",
        "ts": timestamp,
        "pr": _metric_pr(state),
        "terminal_status": terminal_status,
        "iterations_completed": iteration,
        "wall_clock_seconds": _wall_clock_seconds(state, now),
        "knobs": {
            "max_iterations": state.get("max_iterations"),
            "approvers_required": _jq_default(state.get("approvers_required"), "all"),
            "pr_scope": _jq_default(state.get("pr_scope_mode"), "auto"),
            "max_new_loc": _jq_default(state.get("max_new_loc"), 1000),
            # older state files ran with these promotion fallbacks, not the fresh-run
            # defaults in build_initial_state; keep them when those defaults change.
            "suggestion_promotion_threshold": _jq_default(
                state.get("suggestion_promotion_threshold"), 2
            ),
            "adversary_promotion": _default_if_none(state.get("adversary_promotion"), True),
            "adversary_solo_promotion": _default_if_none(
                state.get("adversary_solo_promotion"), True
            ),
            "adversary_panel_visibility": _jq_default(
                state.get("adversary_panel_visibility"), DEFAULT_ADVERSARY_PANEL_VISIBILITY
            ),
        },
        "panel_size": len(approvers_required_list),
        "totals": totals,
    }


def _metric_pr(state: dict[str, Any]) -> str:
    return (
        f"{_required_field(state, 'owner')}/"
        f"{_required_field(state, 'repo')}#{_required_field(state, 'pr_number')}"
    )


def print_json(payload: dict[str, Any] | None) -> int:
    json.dump(payload, sys.stdout, separators=(",", ":"), sort_keys=True)
    sys.stdout.write("\n")
    return 0


def atomic_write_text(target: Path, text: str, label: str) -> None:
    """Replace target with text via a sibling temp file; the temp file never outlives a failure."""

    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".pr-loop-", dir=target.parent)
    except OSError as exc:
        raise StateValidationError(f"failed to write {label} ({exc})") from exc

    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        tmp_path.replace(target)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        raise StateValidationError(f"failed to write {label} ({exc})") from exc


def write_state_file(path: str | Path, payload: dict[str, Any]) -> None:
    """Atomically write state.json using the canonical compact format."""

    text = json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n"
    atomic_write_text(Path(path), text, "state.json")


def _load_json_arg(raw: str | bytes, label: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise StateValidationError(f"failed to parse {label} JSON ({exc})") from exc


def _load_append_json_arg(raw: str, label: str) -> Any:
    if raw != "-":
        return _load_json_arg(raw, label)
    try:
        return json.load(sys.stdin)
    except ValueError as exc:
        raise StateValidationError(f"failed to parse {label} JSON ({exc})") from exc


def _select_loop(args: argparse.Namespace) -> int:
    expected = None if args.observe else selected_identity(allow_unbound=True)
    if expected is not None and args.iteration is None:
        raise StateValidationError("the retained iteration is required with a bound identity")
    if args.observe:
        state = _read_state(args.state, missing_ok=True)
    else:
        try:
            with state_lock(args.state):
                state = _read_state(args.state, missing_ok=True)
        except FileNotFoundError:
            state = None
    identity = None
    if state is not None and not has_completion_marker(state):
        saved = loop_identity(state)
        if saved[:3] == [args.owner, args.repo, args.pr_number]:
            identity = saved
        elif expected is None and not args.observe:
            raise StateValidationError(f"{args.state} holds an unfinished loop for a different pr")
    if expected is not None and expected != identity:
        raise LoopConflict("selected loop changed before repository setup")
    if identity is None:
        return print_json(None)
    iteration = _validated_iteration(state, require_present=False)
    if args.iteration is not None and args.iteration != iteration:
        raise LoopConflict("selected loop advanced since it was read")
    result = {"identity": identity, "iteration": iteration}
    if args.observe:
        if "pending_summary" in state:
            result["pending_summary"] = True
        return print_json(result)
    return print_json({**result, "state": state})


def _apply_initial_settings(state: dict[str, Any], raw: str) -> None:
    settings = _load_json_arg(raw, "LOOP_SETTINGS")
    allowed = {
        "pr_scope_mode",
        "max_new_loc",
        "approvers_required",
        "suggestion_promotion_threshold",
        "adversary_promotion",
        "adversary_solo_promotion",
        "adversary_panel_visibility",
    }
    if not isinstance(settings, dict) or settings.keys() - allowed:
        raise StateValidationError("LOOP_SETTINGS must contain only initial review settings")
    for key, value in settings.items():
        schema = _schema_at(f"/properties/{key}")
        if value is None or not Draft202012Validator(schema).is_valid(value):
            raise StateValidationError(f"invalid initial review setting: {key}")
        if key in {"max_new_loc", "suggestion_promotion_threshold"}:
            settings[key] = normalize_whole_number(value)
    approvers = settings.get("approvers_required", "all")
    if approvers != "all":
        names = [name.strip() for name in approvers.split(",")]
        if not valid_panel_reviewers(names):
            raise StateValidationError(
                "approvers_required must name distinct panel reviewers or all"
            )
        state["approvers_required_list"] = names
    state.update(settings)


def _start_loop(args: argparse.Namespace) -> int:
    expected = selected_identity(allow_unbound=True)
    path = Path(args.state)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        try:
            state = _read_state(path, missing_ok=True)
            completed = state is not None and has_completion_marker(state)
            if expected is not None:
                if state is None or not _matches_loop(state, expected):
                    raise LoopConflict("selected loop changed before state initialization")
                if expected[:3] != [args.owner, args.repo, args.pr_number]:
                    raise LoopConflict("selected loop belongs to a different pr")
                completed = _validated_iteration(state, require_present=False)
                if selected_iteration() != completed:
                    print(
                        "state_init: selected loop advanced before initialization", file=sys.stderr
                    )
                    return 15
                if "pending_summary" in state:
                    print("state_init: the selected loop has a pending PR summary", file=sys.stderr)
                    return 15
                if "iteration_reservation" in state:
                    print("state_init: the selected loop has an active writer", file=sys.stderr)
                    return 15
                try:
                    _require_checkout(
                        _required_field(state, "head_branch"), _resume_head(state, completed)
                    )
                except LoopConflict as exc:
                    print(f"state_init: {exc}", file=sys.stderr)
                    return 15
                print(f"State already exists for PR #{args.pr_number} at {path}")
                print("Resume: apply Step 3.5's resume rules, then dispatch per Step 3.6.")
                return _print_loop_identity(state)
            if state is not None and not completed:
                owner, repo, number, _ = loop_identity(state)
                if [owner, repo, number] != [args.owner, args.repo, args.pr_number]:
                    raise LoopConflict(
                        f"{path} holds an unfinished loop for a different PR "
                        f"(#{number}) in {owner}/{repo}"
                    )
                raise LoopConflict(
                    f"{path} holds an unexpected unfinished loop (#{number}) in {owner}/{repo}"
                )
        except StateValidationError as exc:
            print(f"state_init: {exc}", file=sys.stderr)
            return 5

        slug = f"{args.owner}/{args.repo}"
        try:
            raw_meta = subprocess.check_output(
                [
                    "gh",
                    "pr",
                    "view",
                    str(args.pr_number),
                    "--repo",
                    slug,
                    "--json",
                    "number,title,url,headRefName,baseRefName,headRefOid,body,isDraft,author",
                ],
            )
        except (subprocess.CalledProcessError, FileNotFoundError):
            print(f"ERROR: gh pr view failed for {slug}#{args.pr_number}.", file=sys.stderr)
            print(
                "       Verify the PR number, repo, and that 'gh auth status' is healthy.",
                file=sys.stderr,
            )
            return 7
        meta = _load_json_arg(raw_meta, "meta")
        if not isinstance(meta, dict):
            raise StateValidationError("meta JSON must be an object")
        if "number" in meta and meta["number"] != args.pr_number:
            raise StateValidationError("gh pr view returned a different pr number")
        initialized = build_initial_state(
            owner=args.owner,
            repo=args.repo,
            max_iterations=args.max_iterations,
            started_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            meta=meta,
            dry_run=args.dry_run,
        )
        _require_checkout(initialized["head_branch"], initialized["initial_head_sha"])
        _apply_initial_settings(initialized, os.environ.get("LOOP_SETTINGS", "{}"))
        if state is not None:
            print(
                f"Previous loop for PR #{state.get('pr_number')} completed "
                f"({state.get('status', 'unknown')}) at {state['completed_at']}; reinitializing."
            )
            path.with_name("pr-scope.json").unlink(missing_ok=True)
        write_state_file(path, initialized)
        print(f"Initialized {path}")
        return _print_loop_identity(initialized)


def _print_loop_identity(state: dict[str, Any]) -> int:
    print("Loop identity: " + json.dumps(loop_identity(state), separators=(",", ":")))
    print(f"Loop iteration: {_validated_iteration(state, require_present=False)}")
    return 0


def _current_branch() -> str:
    # surrogateescape keeps a non-UTF-8 local branch from matching any PR branch name.
    return subprocess.check_output(
        ["git", "branch", "--show-current"], encoding="utf-8", errors="surrogateescape"
    ).removesuffix("\n")


def _require_checkout(branch: str, expected_head: str) -> None:
    if _current_branch() != branch:
        raise LoopConflict("the checkout changed before state initialization")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != expected_head:
        raise LoopConflict("the checkout head differs from the pr head")


def _checkout_fresh_loop(args: argparse.Namespace) -> int:
    path = Path(args.state)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        state = _read_state(path, missing_ok=True)
        if state is not None and not has_completion_marker(state):
            raise LoopConflict("an unfinished loop appeared before checkout")
        branch = _current_branch()
        if branch != args.head_branch:
            shown = branch.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
            print(
                f"Switching from '{shown or '(detached HEAD)'}' to '{args.head_branch}'...",
                flush=True,
            )
            command = ["gh", "pr", "checkout", str(args.pr_number), "--repo", args.repository]
        else:
            print(f"Already on '{branch}'; fast-forwarding from origin...", flush=True)
            command = ["git", "pull", "--ff-only", "origin", f"refs/heads/{args.head_branch}"]
        return subprocess.call(command)


def _record_loop_metric(args: argparse.Namespace) -> int:
    expected = selected_identity()
    iteration_metric = args.command == "record-iteration-metric"
    publishing = not iteration_metric and args.summary_body is not None
    with state_lock(args.state):
        state = _read_state(args.state, missing_ok=publishing)
        if state is None:
            raise LoopConflict("selected summary loop is missing")
        if not _matches_loop(state, expected):
            if publishing:
                raise LoopConflict("selected summary belongs to a stale loop")
            return 0
        if _validated_iteration(state, require_present=iteration_metric) != args.iteration:
            if publishing:
                raise LoopConflict("selected summary belongs to a stale iteration")
            return 0
        if iteration_metric:
            return append_record(build_iteration_metric(state=state, timestamp=args.timestamp))
        return _complete_selected(args, state)


def _complete_selected(args: argparse.Namespace, state: dict[str, Any]) -> int:
    status = args.terminal_status.upper()
    if args.base_changed and (status != "EXTERNAL_PUSH" or args.summary_body is None):
        raise StateValidationError("--base-changed requires an EXTERNAL_PUSH summary")
    if args.cause and (status != "EXTERNAL_PUSH" or args.summary_body is None or args.base_changed):
        raise StateValidationError("--cause requires a non-base EXTERNAL_PUSH summary")
    validate_timestamp(args.timestamp, "completed_at")
    metric = build_terminal_metric(
        state=state, terminal_status=args.terminal_status, timestamp=args.timestamp
    )
    if args.summary_body is None:
        require_writable_iteration(state)
        if status in SUMMARY_STATUSES and not state.get("dry_run", False):
            raise StateValidationError("this terminal route requires the summary body and snapshot")
        aborted = _scope_aborted(state)
        stale_dry_split = (
            state.get("dry_run", False) and status == "SCOPE_SPLIT_RECOMMENDED" and not aborted
        )
        honors_abort = args.from_iteration or status != "SETUP_ERROR"
        if stale_dry_split or (
            aborted and honors_abort and status not in {"EXTERNAL_PUSH", "SCOPE_SPLIT_RECOMMENDED"}
        ):
            print_json({"action": "scope_changed", "state": state})
            return 17
        return _finish_selected(args.state, state, status, args.timestamp, metric)
    if state.get("dry_run", False) or status not in SUMMARY_STATUSES:
        raise StateValidationError("this terminal route cannot publish a PR summary")
    if status == "SUCCESS" or args.base_changed:
        _validate_reviewed_base(state)
    snapshot = load_state(args.summary_state)
    require_current_loop(snapshot, loop_identity(state), args.iteration)
    pending = state.get("pending_summary")
    replacement = pending.get("replacement") if pending is not None else None
    if pending is None:
        require_writable_iteration(state)
        if "pending_summary" in snapshot:
            raise LoopConflict("the rendered summary intent changed")
    elif pending != snapshot.get("pending_summary") or replacement is None or "body" in replacement:
        raise LoopConflict("recover the pending summary before publishing")
    elif args.cause:
        raise StateValidationError("--cause applies only to a new summary, not a replacement")
    new_cause_required = pending is None and status == "EXTERNAL_PUSH" and not args.base_changed
    if new_cause_required and not args.cause:
        raise StateValidationError("an EXTERNAL_PUSH summary requires --cause")
    split = status == "SCOPE_SPLIT_RECOMMENDED"
    if (status != "EXTERNAL_PUSH" and _scope_aborted(state) != split) or (
        split and snapshot.get("pr_scope") != state.get("pr_scope")
    ):
        print_json({"action": "scope_changed", "state": state})
        return 17
    try:
        body = Path(args.summary_body).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise StateValidationError(f"{args.summary_body} is not UTF-8 ({exc})") from exc
    _validate_summary_body(body, status)
    if replacement is not None:
        if replacement["status"] != status:
            raise LoopConflict("the rendered replacement summary changed")
        replacement["body"] = body
    else:
        state["pending_summary"] = {"status": status, "body": body}
        if args.base_changed:
            state["pending_summary"]["base_changed"] = True
        if args.cause:
            state["pending_summary"]["causes"] = sorted(set(args.cause))
    state.pop("iteration_reservation", None)
    write_state_file(args.state, state)
    _publish_pending(args.state, state, args.allow_draft)
    return _finish_selected(args.state, state, status, args.timestamp, metric)


def _summary_target(state: dict[str, Any]) -> Target:
    owner, repo, number, _ = loop_identity(state)
    return Target(owner, repo, number)


def _reconcile_pending(path: str, state: dict[str, Any]) -> None:
    pending = state["pending_summary"]
    attempt = pending.get("attempt")
    if attempt is None:
        return
    target = _summary_target(state)
    actor = authenticated_user()
    if actor != attempt["actor"]:
        raise SummaryError(f"reconcile the pending summary as {attempt['actor']}")
    comment = find_summary(target, actor)
    identifier = attempt["comment_id"]
    submitted_body = with_attempt_marker(pending.get("replacement", pending)["body"], attempt["id"])
    if (
        comment is None
        or comment["body"] != submitted_body
        or (identifier is not None and comment["id"] != identifier)
    ):
        raise SummaryError(
            f"summary write for {target.owner}/{target.repo}#{target.number} is unconfirmed; "
            f"inspect GitHub for the intended write or definitive rejection ({attempt['id']})"
        )
    del pending["attempt"]
    write_state_file(path, state)


class SummaryNeedsRecovery(Exception):
    def __init__(self, state: dict[str, Any], reason: str = "") -> None:
        super().__init__(reason or "summary evidence changed during publication")
        self.identity = loop_identity(state)
        self.iteration = _validated_iteration(state, require_present=False)


def _publish_pending(path: str, state: dict[str, Any], allow_draft: bool) -> None:
    target = _summary_target(state)
    pending = state["pending_summary"]
    publication = pending.get("replacement", pending)
    body = publication["body"]
    actor = authenticated_user()
    comment = find_summary(target, actor)
    if publication["status"] == "SUCCESS":
        change = approval_change(
            target, state, reviewed_head(state["history"][-1]), body, allow_draft
        )
        if change is not None:
            raise SummaryNeedsRecovery(state, change)
    elif "replacement" in pending:
        observed = _recovery_observation(state, allow_draft, final=True)
        expected = {key: value for key, value in publication.items() if key != "body"}
        if _replacement_facts(observed) != expected:
            raise SummaryNeedsRecovery(state)
    elif pending.get("base_changed"):
        observed = _recovery_observation(state, allow_draft, final=True)
        if observed.action != "resume":
            raise SummaryNeedsRecovery(state)
    else:
        head = None
        if publication["status"] == "EXTERNAL_PUSH":
            head = _resume_head(state, _validated_iteration(state, require_present=False))
        if not still_publishable(target, state, head, allow_draft):
            raise SummaryNeedsRecovery(state)
    if comment is not None and without_attempt_marker(comment["body"]) == body:
        return
    identifier = comment["id"] if comment is not None else None
    attempt_id = uuid4().hex
    # a stop signal waits until a rejected attempt is cleared.
    with held_stop_signals():
        pending["attempt"] = {"id": attempt_id, "actor": actor, "comment_id": identifier}
        write_state_file(path, state)
        try:
            write_summary(target, actor, identifier, with_attempt_marker(body, attempt_id))
        except MutationRejected as rejection:
            attempt = pending.pop("attempt")
            try:
                write_state_file(path, state)
            except (OSError, StateValidationError) as clear_error:
                raise SummaryError(
                    f"{rejection}. Could not clear rejected attempt {attempt['id']} ({clear_error})"
                ) from clear_error
            raise
        except SummaryError as exc:
            attempt = pending["attempt"]
            raise SummaryError(
                f"summary write for {target.owner}/{target.repo}#{target.number} as {actor} "
                f"is unconfirmed (attempt {attempt['id']}, comment {identifier}): {exc}"
            ) from exc


def _finish_selected(
    path: str, state: dict[str, Any], status: str, timestamp: str, metric: dict[str, Any]
) -> int:
    state.pop("pending_summary", None)
    state.pop("iteration_reservation", None)
    state.pop("force_full_panel", None)
    state["status"] = status.lower()
    state["completed_at"] = timestamp
    write_state_file(path, state)
    return append_record(metric)


def _recover_summary(args: argparse.Namespace) -> int:
    expected = selected_identity()
    with state_lock(args.state):
        state = load_state(args.state)
        require_current_loop(state, expected, args.iteration)
        pending = state.get("pending_summary")
        if pending is None:
            return print_json({"action": "none"})
        if state.get("dry_run", False):
            raise StateValidationError("a dry run cannot have a pending PR summary")
        if args.rejected_attempt is not None:
            if pending.get("attempt", {}).get("id") != args.rejected_attempt:
                raise LoopConflict("the summary write attempt changed")
            del pending["attempt"]
            write_state_file(args.state, state)
        _reconcile_pending(args.state, state)
        if args.reconcile_only or args.rejected_attempt is not None:
            return print_json({"action": "reconciled"})

    prior_timeout = pending.get("replacement", {}).get("reason") == CI_TIMEOUT
    deadline = monotonic() + (0 if prior_timeout else args.timeout)
    empty_polls = 0
    while True:
        observed = _recovery_observation(state, args.allow_draft, final=False)
        empty_polls = empty_polls + 1 if observed.ci == "empty" else 0
        waiting = observed.action == "wait" or (observed.ci == "empty" and empty_polls < 5)
        if not waiting or monotonic() >= deadline:
            with state_lock(args.state):
                live = load_state(args.state)
                require_current_loop(live, expected, args.iteration)
                if live.get("pending_summary") != pending:
                    raise LoopConflict("the summary intent changed during recovery")
                final = _recovery_observation(live, args.allow_draft, final=True)
                waiting = final.action == "wait" or (final.ci == "empty" and empty_polls < 5)
                if final.ci != "empty":
                    empty_polls = 0
                if waiting and monotonic() >= deadline:
                    final = Recovery("replace", "CI_STUCK", CI_TIMEOUT)
                    waiting = False
                if not waiting:
                    return _apply_summary_recovery(args, live, final)
        sleep(min(args.interval, max(0, deadline - monotonic())))


def _recovery_observation(state: dict[str, Any], allow_draft: bool, *, final: bool) -> Recovery:
    # older saved loops omit a zero iteration count.
    state = {**state, "iteration": _validated_iteration(state, require_present=False)}
    head = _resume_head(state, state["iteration"])
    result = observe_recovery(_summary_target(state), state, head, allow_draft, final=final)
    pending = state["pending_summary"]
    if (
        result.action != "hold"
        and result.status != "EXTERNAL_PUSH"
        and _scope_aborted(state)
        and pending["status"] != "SCOPE_SPLIT_RECOMMENDED"
    ):
        return Recovery(
            "replace", "SCOPE_SPLIT_RECOMMENDED", "the saved scope decision calls for a split"
        )
    if (
        final
        and (result.action == "wait" or result.ci == "empty")
        and pending.get("replacement", {}).get("reason") == CI_TIMEOUT
    ):
        return Recovery("replace", "CI_STUCK", CI_TIMEOUT)
    return result


def _replacement_facts(result: Recovery) -> dict[str, Any] | None:
    if result.action != "replace" or result.status not in SUMMARY_STATUSES:
        return None
    facts = {"status": result.status, "reason": result.reason}
    if result.status == "CI_STUCK":
        facts["ci"] = "indeterminate"
    elif result.ci is not None:
        facts["ci"] = result.ci
    return facts


def _apply_summary_recovery(
    args: argparse.Namespace, state: dict[str, Any], result: Recovery
) -> int:
    if result.action == "hold":
        raise SummaryError(result.reason)
    pending = state["pending_summary"]
    if result.action == "continue":
        state["iteration"] = _validated_iteration(state, require_present=False)
        state.pop("pending_summary")
        state["loop_id"] = uuid4().hex
        state["force_full_panel"] = True
        write_state_file(args.state, state)
        return print_json(
            {
                "action": "continue",
                "identity": loop_identity(state),
                "iteration": args.iteration,
                "reason": result.reason,
            }
        )
    status = cast(str, result.status)
    replacement = _replacement_facts(result)
    previous = {
        key: value for key, value in pending.get("replacement", {}).items() if key != "body"
    }
    if replacement is not None and replacement != previous:
        state["loop_id"] = uuid4().hex
        pending["replacement"] = replacement
        write_state_file(args.state, state)
    if replacement is not None and "body" not in pending["replacement"]:
        return print_json(
            {
                "action": "render",
                "identity": loop_identity(state),
                "iteration": args.iteration,
                "state": state,
            }
        )
    if replacement is None and "replacement" in pending:
        state["loop_id"] = uuid4().hex
        pending.pop("replacement")
        write_state_file(args.state, state)
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    metric = build_terminal_metric(state=state, terminal_status=status, timestamp=timestamp)
    if status == "SUCCESS":
        updated_body = with_ci_sentence(pending["body"], cast(str, result.ci))
        if updated_body != pending["body"]:
            state["loop_id"] = uuid4().hex
            pending["body"] = updated_body
            write_state_file(args.state, state)
    if status in SUMMARY_STATUSES:
        _publish_pending(args.state, state, args.allow_draft)
    code = _finish_selected(args.state, state, status, timestamp, metric)
    print_json({"action": "complete", "terminal_status": status, "reason": result.reason})
    return code


def _write_loop_update(args: argparse.Namespace) -> int:
    expected = selected_identity()
    iteration = selected_iteration()
    if args.command == "append-history":
        payload = _load_append_json_arg(args.input_json, "append input")
        if not isinstance(payload, dict):
            raise StateValidationError("append input JSON must be an object")
        entry = payload.get("entry")
        if not isinstance(entry, dict):
            raise StateValidationError("history entry JSON must be an object")
    with state_lock(args.state):
        state = load_state(args.state)
        require_current_loop(state, expected, iteration)
        require_writable_iteration(state)
        if _scope_aborted(state):
            raise LoopConflict("the saved scope decision calls for a split")
        if args.command == "increment-forced-adversary":
            field = "shallow_adversary_runs"
            count = state.get(field, 0)
            cap = _schema_at(f"/properties/{field}/maximum")
            if type(count) is not int or not 0 <= count < cap:
                raise StateValidationError(f"cannot increment {field} at {count!r}")
            state[field] = count + 1
        else:
            state = append_history_entry(
                state=state,
                entry=entry,
                status=args.status,
                comment_updates=payload.get("comment_updates"),
            )
            if not args.retain_reservation:
                state.pop("iteration_reservation", None)
            elif "iteration_reservation" not in state:
                state["iteration_reservation"] = uuid4().hex
            state.pop("force_full_panel", None)
        write_state_file(args.state, state)
    if args.command == "append-history":
        return print_json(state)
    return 0


def _iteration_reservation(args: argparse.Namespace) -> int:
    with state_lock(args.state):
        state = load_state(args.state)
        require_current_loop(state, selected_identity(), selected_iteration())
        if args.command == "reserve-iteration":
            require_writable_iteration(state)
            if _scope_aborted(state):
                raise LoopConflict("the saved scope decision calls for a split")
            token = state.setdefault("iteration_reservation", uuid4().hex)
            write_state_file(args.state, state)
            print(token)
            return 0
        if args.abandoned is not None:
            if state.get("iteration_reservation") != args.abandoned:
                raise LoopConflict("the abandoned iteration reservation changed")
            state["loop_id"] = uuid4().hex
        else:
            require_writable_iteration(state)
        state.pop("iteration_reservation", None)
        write_state_file(args.state, state)
        return _print_loop_identity(state)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    select_parser = subparsers.add_parser("select-loop")
    start_parser = subparsers.add_parser("start-loop")
    for setup_parser in (select_parser, start_parser):
        setup_parser.add_argument("--state", required=True)
        setup_parser.add_argument("--owner", required=True)
        setup_parser.add_argument("--repo", required=True)
        setup_parser.add_argument("--pr-number", required=True, type=int)
    select_parser.add_argument("--observe", action="store_true")
    select_parser.add_argument("--iteration", type=int)
    start_parser.add_argument("--max-iterations", required=True, type=int)
    start_parser.add_argument("--dry-run", action="store_true")
    checkout_parser = subparsers.add_parser("checkout-fresh-loop")
    checkout_parser.add_argument("--state", required=True)
    checkout_parser.add_argument("--repository", required=True)
    checkout_parser.add_argument("--pr-number", required=True, type=int)
    checkout_parser.add_argument("--head-branch", required=True)

    iteration_parser = subparsers.add_parser("record-iteration-metric")
    iteration_parser.add_argument("--state", required=True)
    iteration_parser.add_argument("--iteration", required=True, type=int)
    iteration_parser.add_argument("--timestamp", required=True)
    iteration_parser.set_defaults(script_name="write_iteration_metric")

    terminal_parser = subparsers.add_parser("complete-loop")
    terminal_parser.add_argument("--state", required=True)
    terminal_parser.add_argument("--iteration", required=True, type=int)
    terminal_parser.add_argument("--terminal-status", required=True)
    terminal_parser.add_argument("--timestamp", required=True)
    terminal_parser.add_argument("--summary-body")
    terminal_parser.add_argument("--summary-state")
    terminal_parser.add_argument("--allow-draft", action="store_true")
    terminal_parser.add_argument("--base-changed", action="store_true")
    terminal_parser.add_argument(
        "--cause", action="append", choices=EXTERNAL_PUSH_CAUSES, default=[]
    )
    terminal_parser.add_argument("--from-iteration", action="store_true")
    terminal_parser.set_defaults(script_name="write_terminal_metric")

    recovery_parser = subparsers.add_parser("recover-summary")
    recovery_parser.add_argument("--state", required=True)
    recovery_parser.add_argument("--iteration", required=True, type=int)
    recovery_parser.add_argument("--allow-draft", action="store_true")
    recovery_options = recovery_parser.add_mutually_exclusive_group()
    recovery_options.add_argument("--reconcile-only", action="store_true")
    recovery_options.add_argument("--rejected-attempt")
    recovery_parser.add_argument("--timeout", type=int, default=1800)
    recovery_parser.add_argument("--interval", type=int, default=20)

    append_history_parser = subparsers.add_parser("append-history")
    append_history_parser.add_argument("--state", required=True)
    append_history_parser.add_argument("--input-json", required=True)
    append_history_parser.add_argument("--status")
    append_history_parser.add_argument("--retain-reservation", action="store_true")
    increment_parser = subparsers.add_parser("increment-forced-adversary")
    increment_parser.add_argument("--state", required=True)

    reserve_parser = subparsers.add_parser("reserve-iteration")
    reserve_parser.add_argument("--state", required=True)
    release_parser = subparsers.add_parser("release-iteration")
    release_parser.add_argument("--state", required=True)
    release_parser.add_argument("--abandoned")

    resume_parser = subparsers.add_parser("resume-decision")
    resume_parser.add_argument("--live-state", required=True)
    resume_parser.add_argument("--current-head", required=True)
    resume_parser.add_argument("--remote-head", required=True)

    panel_history_parser = subparsers.add_parser("panel-history")
    panel_history_parser.add_argument("--state", required=True)
    panel_history_parser.add_argument("--selected-iteration", type=int)

    subparsers.add_parser("validate-addressed")

    args = parser.parse_args(argv)

    try:
        if args.command == "validate-addressed":
            _validate_new_history_field("addressed", _load_append_json_arg("-", "addressed"))
            return 0
        if args.command == "select-loop":
            return _select_loop(args)
        if args.command == "start-loop":
            return _start_loop(args)
        if args.command == "checkout-fresh-loop":
            return _checkout_fresh_loop(args)
        if args.command in {"complete-loop", "record-iteration-metric"}:
            if args.command == "complete-loop" and (
                (args.summary_body is None) != (args.summary_state is None)
            ):
                raise StateValidationError("summary publication requires both body and state files")
            return _record_loop_metric(args)
        if args.command == "recover-summary":
            if args.timeout < 0 or args.interval < 0:
                raise StateValidationError("summary poll times cannot be negative")
            return _recover_summary(args)
        if args.command in {"append-history", "increment-forced-adversary"}:
            return _write_loop_update(args)
        if args.command in {"reserve-iteration", "release-iteration"}:
            return _iteration_reservation(args)
        if args.command == "resume-decision":
            selection = _load_append_json_arg("-", "loop selection")
            state = selection.get("state") if isinstance(selection, dict) else None
            if not isinstance(state, dict):
                raise StateValidationError("loop selection must contain a state object")
            with state_lock(args.live_state):
                live = _read_state(args.live_state, missing_ok=True)
                if (
                    live is None
                    or not _matches_loop(live, loop_identity(state))
                    or _validated_iteration(live, require_present=False)
                    != _validated_iteration(state, require_present=False)
                ):
                    raise LoopConflict("selected loop advanced during resume")
                if "pending_summary" in live:
                    return 16
                require_writable_iteration(live)
                decision = resume_decision(
                    state=live,
                    current_head=args.current_head,
                    remote_head=args.remote_head,
                )
                if live.get("force_full_panel") and decision["terminal_status"] is None:
                    decision["force_full_panel"] = True
            return print_json(decision)
        if args.command == "panel-history":
            state = load_selected_state(args.state, args.selected_iteration)
            history = panel_history(state)
            if args.selected_iteration is None:
                return print_json(history)
            previous = None
            if state["history"]:
                latest = state["history"][-1]
                fields = ("iteration", "head_sha_before", "head_sha_after", "findings", "addressed")
                previous = {field: latest[field] for field in fields if field in latest}
            return print_json({"loop_history": history, "previous_entry": previous})
    except (OSError, StateValidationError) as exc:
        script_name = getattr(args, "script_name", "pr_loop_state")
        print(f"{script_name}: {exc}", file=sys.stderr)
        if isinstance(exc, LoopConflict):
            if args.command in {
                "select-loop",
                "checkout-fresh-loop",
                "resume-decision",
                "panel-history",
                "append-history",
                "increment-forced-adversary",
                "complete-loop",
                "reserve-iteration",
                "release-iteration",
                "recover-summary",
            }:
                return 15
            if args.command == "start-loop":
                return 5
        return 2
    except SummaryNeedsRecovery as exc:
        print(f"pr_summary: {exc}", file=sys.stderr)
        print_json({"action": "recover", "identity": exc.identity, "iteration": exc.iteration})
        return 17
    except SummaryError as exc:
        print(f"pr_summary: {exc}", file=sys.stderr)
        return 16
    except subprocess.CalledProcessError as exc:
        return exc.returncode


if __name__ == "__main__":
    sys.exit(_main())
