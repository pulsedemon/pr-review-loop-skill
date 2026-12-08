"""Tests for scripts/pr_loop_state.py."""

from __future__ import annotations

import copy
import fcntl
import io
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import finding_contract
import pr_loop_state as loop_state
import pytest
from jsonschema import Draft202012Validator
from personas_manifest import load_manifest
from pr_loop_state import (
    APPROVER_LIST,
    StateValidationError,
    _load_state_schema,
    _main,
    append_history_entry,
    apply_pr_scope_update,
    build_initial_state,
    build_iteration_metric,
    build_terminal_metric,
    load_state,
    panel_history,
    resume_decision,
)
from pr_scope_step import _main as scope_main
from referencing import Registry

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Distinguishes "key absent" from "key present but empty" in the parametrize tables.
_MISSING = object()
_META = {
    "number": 42,
    "title": "Test PR",
    "url": "https://github.com/o/r/pull/42",
    "headRefName": "feature",
    "baseRefName": "main",
    "headRefOid": "deadbeef",
    "author": {"login": "alice"},
}


@pytest.fixture
def selected_loop(monkeypatch):
    monkeypatch.setenv("LOOP_IDENTITY", '["o","r",9,null]')
    monkeypatch.setenv("LOOP_ITERATION", "0")


@pytest.fixture
def isolated_schema_path(tmp_path, monkeypatch):
    path = tmp_path / "state.schema.json"
    monkeypatch.setattr("pr_loop_state.STATE_SCHEMA_PATH", path)
    _load_state_schema.cache_clear()
    yield path
    _load_state_schema.cache_clear()


@pytest.mark.parametrize("completed", [0, 1])
def test_resume_decision_starts_after_completed_iterations(completed: int) -> None:
    state = {
        "initial_head_sha": "initial",
        "iteration": completed,
        "max_iterations": 2,
        "history": [{"iteration": 1, "head_sha_after": "latest"}] if completed else [],
    }
    expected_head = "latest" if completed else "initial"

    decision = resume_decision(state=state, current_head=expected_head, remote_head=expected_head)

    assert decision["terminal_status"] is None
    assert decision["next_iteration"] == completed + 1


@pytest.mark.parametrize(
    ("history", "current", "remote", "causes"),
    [
        ([], "unrecorded", "initial", ["local_head"]),
        ([], "initial", "moved", ["remote_head"]),
        ([], "initial", "", ["remote_head"]),
        ([], "unrecorded", "moved", ["local_head", "remote_head"]),
        (
            [{"iteration": 1, "head_sha_before": "initial", "head_sha_after": "latest"}],
            "initial",
            "latest",
            ["local_head"],
        ),
        ([{"iteration": 1, "head_sha_after": "latest"}], "unrecorded", "latest", ["local_head"]),
        ([{"iteration": 1, "head_sha_after": "latest"}], "latest", "moved", ["remote_head"]),
    ],
)
def test_resume_decision_refuses_unowned_checkout(
    history: list[dict], current: str, remote: str, causes: list[str]
) -> None:
    decision = resume_decision(
        state={
            "initial_head_sha": "initial",
            "iteration": len(history),
            "max_iterations": 3,
            "history": history,
        },
        current_head=current,
        remote_head=remote,
    )

    assert decision["terminal_status"] == "EXTERNAL_PUSH"
    assert decision["causes"] == causes
    assert decision["next_iteration"] is None


@pytest.mark.parametrize("abort", [False, True])
def test_resume_decision_honors_scope_abort_before_exhausted_budget(abort: bool) -> None:
    decision = resume_decision(
        state={
            "iteration": 1,
            "max_iterations": 1,
            "history": [{"iteration": 1, "head_sha_after": "latest"}],
            "pr_scope": {"user_decision": "abort" if abort else "continue"},
        },
        current_head="latest",
        remote_head="latest",
    )

    assert decision["terminal_status"] == ("SCOPE_SPLIT_RECOMMENDED" if abort else "MAX_ITERATIONS")
    assert decision["next_iteration"] is None


def _fix_commit_state(*, iteration: int, maximum: int, marker=_MISSING, scope=None) -> dict:
    entry = {"iteration": iteration, "head_sha_after": "latest"}
    if marker is not _MISSING:
        entry["fixed_after_approval"] = marker
    state = {"iteration": iteration, "max_iterations": maximum, "history": [entry]}
    if scope:
        state["pr_scope"] = {"user_decision": scope}
    return state


def test_resume_decision_finishes_a_required_fix_commit_at_the_cap() -> None:
    decision = resume_decision(
        state=_fix_commit_state(iteration=1, maximum=1, marker=True),
        current_head="latest",
        remote_head="latest",
    )

    assert decision["terminal_status"] is None
    assert decision["next_iteration"] is None
    assert decision["finish_fix_commit"] is True


@pytest.mark.parametrize("marker", [_MISSING, False, "true", 1])
def test_resume_decision_at_the_cap_admits_only_a_json_true_marker(marker) -> None:
    decision = resume_decision(
        state=_fix_commit_state(iteration=1, maximum=1, marker=marker),
        current_head="latest",
        remote_head="latest",
    )

    assert decision["terminal_status"] == "MAX_ITERATIONS"
    assert "finish_fix_commit" not in decision


def test_resume_decision_below_the_cap_keeps_the_next_iteration_for_a_fix_commit() -> None:
    decision = resume_decision(
        state=_fix_commit_state(iteration=1, maximum=2, marker=True),
        current_head="latest",
        remote_head="latest",
    )

    assert decision["terminal_status"] is None
    assert decision["next_iteration"] == 2
    assert "finish_fix_commit" not in decision


def test_resume_decision_scope_abort_outranks_a_fix_commit_at_the_cap() -> None:
    decision = resume_decision(
        state=_fix_commit_state(iteration=1, maximum=1, marker=True, scope="abort"),
        current_head="latest",
        remote_head="latest",
    )

    assert decision["terminal_status"] == "SCOPE_SPLIT_RECOMMENDED"
    assert "finish_fix_commit" not in decision


def test_resume_decision_moved_head_outranks_a_fix_commit_at_the_cap() -> None:
    decision = resume_decision(
        state=_fix_commit_state(iteration=1, maximum=1, marker=True),
        current_head="latest",
        remote_head="moved",
    )

    assert decision["terminal_status"] == "EXTERNAL_PUSH"
    assert "finish_fix_commit" not in decision


@pytest.mark.parametrize(
    "updates",
    [
        {"iteration": 1},
        {"history": [{}]},
        {"iteration": 1, "history": [{"iteration": 2, "head_sha_after": "initial"}]},
        {"iteration": 1, "history": [{"iteration": True, "head_sha_after": "initial"}]},
        {"iteration": 1, "history": [{"iteration": 1}]},
        {"max_iterations": 0},
        {"initial_head_sha": ""},
    ],
)
def test_resume_decision_rejects_inconsistent_state(updates: dict) -> None:
    state = {"iteration": 0, "max_iterations": 2, "initial_head_sha": "initial", "history": []}
    state.update(updates)

    with pytest.raises(StateValidationError):
        resume_decision(state=state, current_head="initial", remote_head="initial")


def test_bound_selector_locks_read_but_releases_before_output(tmp_path, monkeypatch, capsys):
    path = tmp_path / "state.json"
    path.write_text(
        '{"owner":"o","repo":"r","pr_number":9,"loop_id":"selected","iteration":1,'
        '"pr_scope":{"user_decision":"continue"}}'
    )
    monkeypatch.setenv("LOOP_IDENTITY", '["o","r",9,"selected"]')
    read_state = loop_state._read_state
    print_json = loop_state.print_json

    def check_read(state_path, *, missing_ok):
        with path.with_name("state.lock").open("a") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return read_state(state_path, missing_ok=missing_ok)

    def check_output(value):
        with path.with_name("state.lock").open("a") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return print_json(value)

    monkeypatch.setattr(loop_state, "_read_state", check_read)
    monkeypatch.setattr(loop_state, "print_json", check_output)
    assert (
        _main(
            [
                "select-loop",
                "--state",
                str(path),
                "--owner",
                "o",
                "--repo",
                "r",
                "--pr-number",
                "9",
                "--iteration",
                "1",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["state"]["pr_scope"]["user_decision"] == "continue"


def test_main_resume_decision_uses_published_scope_without_writing(
    tmp_path, capsys, isolated_schema_path, monkeypatch
) -> None:
    path = tmp_path / "state.json"
    original = json.dumps(
        {
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "iteration": 1,
            "max_iterations": 2,
            "pr_scope": {"user_decision": "continue"},
            "history": [
                make_history_entry(iteration=1, ci_status="pending", head_sha_after="head")
            ],
        }
    )
    path.write_text(original)
    selection = json.loads(original)
    selection["pr_scope"]["user_decision"] = "abort"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"state": selection})))
    original_decision = loop_state.resume_decision

    def check_locked_decision(**kwargs):
        with path.with_name("state.lock").open("a") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return original_decision(**kwargs)

    monkeypatch.setattr(loop_state, "resume_decision", check_locked_decision)

    assert (
        _main(
            [
                "resume-decision",
                "--live-state",
                str(path),
                "--current-head",
                "head",
                "--remote-head",
                "head",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["next_iteration"] == 2
    assert path.read_text() == original


def test_main_resume_decision_reports_malformed_state(tmp_path, capsys, monkeypatch) -> None:
    path = tmp_path / "state.json"
    path.write_text("{broken")
    monkeypatch.setattr(
        "sys.stdin", io.StringIO('{"state":{"owner":"o","repo":"r","pr_number":9}}')
    )

    assert (
        _main(
            [
                "resume-decision",
                "--live-state",
                str(path),
                "--current-head",
                "head",
                "--remote-head",
                "head",
            ]
        )
        == 2
    )
    assert "failed to parse state.json" in capsys.readouterr().err


def test_approver_list_matches_manifest() -> None:
    # APPROVER_LIST in pr_loop_state.py duplicates reviewers/personas.yaml `panel:`
    # (kept inline to avoid a runtime pyyaml dependency). This pins the two together.
    manifest = load_manifest(_REPO_ROOT / "reviewers" / "personas.yaml")
    assert APPROVER_LIST == [persona.name for persona in manifest.panel]


def test_build_initial_state_uses_expected_defaults() -> None:
    state = build_initial_state(
        owner="o",
        repo="r",
        max_iterations=15,
        started_at="2026-05-20T02:01:51Z",
        meta=_META,
    )

    assert state["pr_url"] == _META["url"]
    assert state["pr_number"] == 42
    assert state["owner"] == "o"
    assert state["repo"] == "r"
    assert state["initial_head_sha"] == "deadbeef"
    assert state["pr_author"] == "alice"
    assert state["iteration"] == 0
    assert state["status"] == "running"
    assert state["history"] == []
    assert state["pr_scope_mode"] == "auto"
    assert state["max_new_loc"] == 1000
    assert state["approvers_required"] == "all"
    assert state["approvers_required_list"] == APPROVER_LIST
    assert state["suggestion_promotion_threshold"] == 0
    assert state["adversary_promotion"] is False
    assert state["adversary_solo_promotion"] is False
    assert state["adversary_panel_visibility"] == "full"
    assert state["shallow_adversary_runs"] == 0
    assert "shallow_approval_adversary_runs" not in state


def test_build_initial_state_copies_default_approver_list() -> None:
    first = build_initial_state(
        owner="o",
        repo="r",
        max_iterations=15,
        started_at="2026-05-20T02:01:51Z",
        meta=_META,
    )
    second = build_initial_state(
        owner="o",
        repo="r",
        max_iterations=15,
        started_at="2026-05-20T02:01:51Z",
        meta=_META,
    )

    first["approvers_required_list"].append("extra-reviewer")

    assert "extra-reviewer" not in second["approvers_required_list"]


def test_build_initial_state_rejects_non_positive_max_iterations() -> None:
    with pytest.raises(ValueError, match="max_iterations must be >= 1"):
        build_initial_state(
            owner="o",
            repo="r",
            max_iterations=0,
            started_at="2026-05-20T02:01:51Z",
            meta=_META,
        )


def test_build_initial_state_rejects_missing_meta_key() -> None:
    meta = {key: value for key, value in _META.items() if key != "url"}

    with pytest.raises(StateValidationError, match="missing required key.*url"):
        build_initial_state(
            owner="o",
            repo="r",
            max_iterations=15,
            started_at="2026-05-20T02:01:51Z",
            meta=meta,
        )


@pytest.mark.parametrize(
    "raw",
    [
        "{broken",
        pytest.param(
            "9" * (sys.get_int_max_str_digits() + 1),
            marks=pytest.mark.skipif(
                sys.get_int_max_str_digits() == 0, reason="digit limit disabled"
            ),
            id="integer-over-digit-limit",
        ),
    ],
)
def test_start_loop_rejects_malformed_meta_json(raw, monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("LOOP_IDENTITY", "null")
    monkeypatch.setattr("pr_loop_state.subprocess.check_output", lambda *args, **kwargs: raw)
    state = tmp_path / "state.json"
    result = _main(
        [
            "start-loop",
            "--state",
            str(state),
            "--owner",
            "o",
            "--repo",
            "r",
            "--pr-number",
            "42",
            "--max-iterations",
            "5",
        ]
    )
    assert result == 2
    assert "pr_loop_state: failed to parse meta JSON" in capsys.readouterr().err
    assert not state.exists()


@pytest.mark.parametrize("command", ["start-loop", "append-history", "increment-forced-adversary"])
def test_state_publish_holds_the_shared_lock(command, monkeypatch, tmp_path) -> None:
    state_path = tmp_path / "state.json"
    args = [command, "--state", str(state_path)]
    if command == "start-loop":
        monkeypatch.setenv("LOOP_IDENTITY", "null")

        def check_output(argv, **kwargs):
            if argv[:2] == ["gh", "pr"]:
                return json.dumps(_META)
            return {
                ("git", "branch", "--show-current"): _META["headRefName"],
                ("git", "rev-parse", "HEAD"): _META["headRefOid"],
            }[tuple(argv)]

        monkeypatch.setattr("pr_loop_state.subprocess.check_output", check_output)
        args += ["--owner", "o", "--repo", "r", "--pr-number", "42", "--max-iterations", "5"]
    else:
        monkeypatch.setenv("LOOP_IDENTITY", '["o","r",9,null]')
        monkeypatch.setenv("LOOP_ITERATION", "0")
        state_path.write_text('{"owner":"o","repo":"r","pr_number":9,"iteration":0,"history":[]}')
        if command == "append-history":
            args += ["--input-json", json.dumps({"entry": make_history_entry()})]

    replaced = []
    original_replace = Path.replace

    def checked_replace(source, target):
        with state_path.with_name("state.lock").open("a") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        replaced.append(target)
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", checked_replace)
    assert _main(args) == 0
    assert replaced == [state_path]


def _demotion(line: int, reason: str) -> dict[str, object]:
    return {"file": "a", "line": line, "summary": "s", "reviewer": "tests", "reason": reason}


def test_build_iteration_metric_counts_findings_and_promotions() -> None:
    state = {
        "iteration": 2,
        "shallow_adversary_runs": 1,
        "history": [
            {
                "ci_status": "skipped",
                "findings": [
                    {
                        "severity": "blocker",
                        "scope": "in_scope",
                        "summary": "blocker",
                        "file": "a",
                        "line": 1,
                        "detail": "detail",
                    },
                    {
                        "severity": "suggestion",
                        "scope": "in_scope",
                        "summary": "suggestion",
                        "file": "b",
                        "line": 2,
                        "detail": "detail",
                    },
                    {
                        "severity": "nit",
                        "scope": "out_of_scope",
                        "summary": "nit",
                    },
                ],
                "demoted": [
                    _demotion(1, "not_a_problem"),
                    _demotion(2, "synthesis_demoted"),
                    _demotion(3, "loop_written_test"),
                ],
                "shallow_review": ["tests"],
                "reviewer_errors": [{"reviewer": "security", "error": "bad json"}],
                "human_comments": {
                    "issue_comments": [{}],
                    "review_comments": [{}, {}],
                    "reviews": [{"body": ""}, {"body": "looks good"}],
                },
                "addressed": [
                    "legacy-string",
                    {"promotion_reason": "multi_source"},
                    {"promotion_reason": "adversary_endorsed"},
                    {"promotion_reason": "evidence_gated_solo_adversary"},
                ],
                "deferred": [
                    "legacy-string",
                    {"promotion_reason": "evidence_verification_failed"},
                ],
                "adversary": {"verdict": "approve", "findings": []},
                "model_routing": {
                    "delta_gate": {"tier": "cheap", "model": "haiku"},
                    "reviewer": {"tier": "standard", "model": "sonnet"},
                    "adversary": {"tier": "inherit"},
                },
            }
        ],
    }

    metric = build_iteration_metric(
        state={"owner": "o", "repo": "r", "pr_number": 9, **state},
        timestamp="2026-05-20T02:04:14Z",
    )

    assert metric == {
        "kind": "iteration",
        "ts": "2026-05-20T02:04:14Z",
        "pr": "o/r#9",
        "iteration": 2,
        "ci_status": "skipped",
        "n_blockers": 1,
        "n_suggestions": 1,
        "n_nits": 1,
        "n_demoted": 2,
        "n_shallow": 1,
        "n_reviewer_errors": 1,
        "n_issue_comments": 1,
        "n_review_comments": 2,
        "n_reviews": 1,
        "promoted": {
            "multi_source": 1,
            "adversary_endorsed": 1,
            "evidence_gated_solo_adversary": 1,
        },
        "failed": {"evidence_verification": 1},
        "adversary_ran": True,
        "shallow_adversary_runs": 1,
        "models": {
            "delta_gate": "haiku",
            "reviewer": "sonnet",
            "adversary": "inherit",
        },
    }


def test_build_iteration_metric_models_empty_when_routing_absent() -> None:
    metric = build_iteration_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "iteration": 1,
            "history": [
                {
                    "ci_status": "skipped",
                    "findings": [],
                    "addressed": [],
                    "deferred": [],
                }
            ],
        },
        timestamp="2026-05-20T02:04:14Z",
    )

    assert metric["models"] == {}


def test_build_iteration_metric_models_skip_malformed_phase_entries() -> None:
    metric = build_iteration_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "iteration": 1,
            "history": [
                {
                    "ci_status": "skipped",
                    "findings": [],
                    "addressed": [],
                    "deferred": [],
                    "model_routing": {
                        "reviewer": {"tier": "standard", "model": "sonnet"},
                        "adversary": "not-an-object",
                        "delta_gate": {"tier": "cheap"},
                    },
                }
            ],
        },
        timestamp="2026-05-20T02:04:14Z",
    )

    assert metric["models"] == {"reviewer": "sonnet", "delta_gate": "cheap"}


def test_build_iteration_metric_rejects_non_dict_model_routing() -> None:
    with pytest.raises(ValueError, match="history\\[-1\\] field 'model_routing' must be an object"):
        build_iteration_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "iteration": 1,
                "history": [
                    {
                        "ci_status": "skipped",
                        "findings": [],
                        "addressed": [],
                        "deferred": [],
                        "model_routing": ["not", "an", "object"],
                    }
                ],
            },
            timestamp="2026-05-20T02:04:14Z",
        )


def test_build_iteration_metric_requires_non_empty_history() -> None:
    with pytest.raises(ValueError, match="history\\[\\] is empty"):
        build_iteration_metric(
            state={"owner": "o", "repo": "r", "pr_number": 9, "iteration": 2, "history": []},
            timestamp="2026-05-20T02:04:14Z",
        )


def test_build_iteration_metric_treats_explicit_nulls_as_defaults() -> None:
    metric = build_iteration_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "iteration": 2,
            "shallow_adversary_runs": None,
            "history": [
                {
                    "ci_status": None,
                    "findings": [],
                    "addressed": [],
                    "deferred": [],
                }
            ],
        },
        timestamp="2026-05-20T02:04:14Z",
    )

    assert metric["ci_status"] == "skipped"
    assert metric["shallow_adversary_runs"] == 0


def test_build_iteration_metric_treats_false_adversary_fields_as_absent() -> None:
    metric = build_iteration_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "iteration": 2,
            "history": [
                {
                    "ci_status": "skipped",
                    "findings": [],
                    "addressed": [],
                    "deferred": [],
                    "adversary": False,
                    "adversary_error": False,
                }
            ],
        },
        timestamp="2026-05-20T02:04:14Z",
    )

    assert metric["adversary_ran"] is False


def test_build_iteration_metric_rejects_wrong_nested_types() -> None:
    with pytest.raises(ValueError, match="history\\[-1\\] field 'findings' must be a list"):
        build_iteration_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "iteration": 2,
                "history": [
                    {
                        "ci_status": "skipped",
                        "findings": {},
                        "addressed": [],
                        "deferred": [],
                    }
                ],
            },
            timestamp="2026-05-20T02:04:14Z",
        )


def test_build_terminal_metric_computes_totals_and_wall_clock() -> None:
    state = {
        "owner": "o",
        "repo": "r",
        "pr_number": 9,
        "max_iterations": 15,
        "approvers_required": "all",
        "pr_scope_mode": "auto",
        "max_new_loc": 1000,
        "suggestion_promotion_threshold": 2,
        "adversary_promotion": True,
        "adversary_solo_promotion": True,
        "adversary_panel_visibility": "full",
        "approvers_required_list": ["correctness", "tests"],
        "iteration": 2,
        "loop_started_at": "2026-05-16T12:00:00Z",
        "history": [
            {
                "findings": [
                    {
                        "severity": "blocker",
                        "scope": "in_scope",
                        "summary": "blocker",
                        "file": "a",
                        "line": 1,
                        "detail": "detail",
                    }
                ],
                "addressed": [
                    {"promotion_reason": "multi_source"},
                    {"promotion_reason": "adversary_endorsed"},
                ],
                "deferred": [
                    {"promotion_reason": "evidence_verification_failed"},
                ],
                "demoted": [
                    _demotion(1, "not_a_problem"),
                    _demotion(2, "loop_written_test"),
                    _demotion(3, "loop_written_test"),
                ],
                "shallow_review": ["tests"],
                "reviewer_errors": [{"reviewer": "security", "error": "bad json"}],
                "human_comments": {
                    "issue_comments": [{}],
                    "review_comments": [{}, {}],
                    "reviews": [{"body": ""}, {"body": "review body"}],
                },
            },
            {
                "findings": [
                    {
                        "severity": "suggestion",
                        "scope": "in_scope",
                        "summary": "suggestion",
                        "file": "b",
                        "line": 2,
                        "detail": "detail",
                    },
                    {"severity": "nit", "scope": "out_of_scope", "summary": "nit"},
                ],
                "addressed": [
                    {"promotion_reason": "multi_source"},
                    {"promotion_reason": "evidence_gated_solo_adversary"},
                ],
                "deferred": [],
                "demoted": [
                    _demotion(4, "synthesis_demoted"),
                    _demotion(5, "loop_written_test"),
                ],
                "shallow_review": [],
                "reviewer_errors": [],
                "human_comments": {
                    "issue_comments": [],
                    "review_comments": [{}],
                    "reviews": [{"body": "another review"}],
                },
            },
        ],
    }

    metric = build_terminal_metric(
        state=state,
        terminal_status="SUCCESS",
        timestamp="2026-05-20T02:04:14Z",
        now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
    )

    assert metric == {
        "kind": "terminal",
        "ts": "2026-05-20T02:04:14Z",
        "pr": "o/r#9",
        "terminal_status": "SUCCESS",
        "iterations_completed": 2,
        "wall_clock_seconds": 309854,
        "knobs": {
            "max_iterations": 15,
            "approvers_required": "all",
            "pr_scope": "auto",
            "max_new_loc": 1000,
            "suggestion_promotion_threshold": 2,
            "adversary_promotion": True,
            "adversary_solo_promotion": True,
            "adversary_panel_visibility": "full",
        },
        "panel_size": 2,
        "totals": {
            "blockers": 1,
            "suggestions": 1,
            "nits": 1,
            "demoted": 2,
            "shallow_iterations": 1,
            "reviewer_errors": 1,
            "promoted_multi_source": 2,
            "promoted_adversary_endorsed": 1,
            "promoted_evidence_gated_solo_adversary": 1,
            "evidence_verification_failed": 1,
            "issue_comments_seen_total": 1,
            "review_comments_seen_total": 3,
            "reviews_seen_total": 2,
        },
    }


def test_build_terminal_metric_rejects_unknown_terminal_status() -> None:
    state = {"owner": "o", "repo": "r", "pr_number": 1, "iteration": 0, "history": []}
    with pytest.raises(StateValidationError, match="terminal status must be one of"):
        build_terminal_metric(
            state=state, terminal_status="SUCESS", timestamp="2026-09-10T00:00:00Z"
        )
    with pytest.raises(StateValidationError, match="terminal status must be one of"):
        build_terminal_metric(
            state=state, terminal_status="RUNNING", timestamp="2026-09-10T00:00:00Z"
        )


def test_build_terminal_metric_defaults_missing_iteration_and_started_at() -> None:
    metric = build_terminal_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "max_iterations": 15,
            "history": [],
        },
        terminal_status="SETUP_ERROR",
        timestamp="2026-05-20T02:04:14Z",
        now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
    )

    assert metric["iterations_completed"] == 0
    assert metric["wall_clock_seconds"] == -1


def test_build_terminal_metric_treats_explicit_nulls_as_defaults() -> None:
    metric = build_terminal_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "max_iterations": 15,
            "approvers_required": None,
            "pr_scope_mode": None,
            "max_new_loc": None,
            "suggestion_promotion_threshold": None,
            "adversary_promotion": None,
            "adversary_solo_promotion": None,
            "adversary_panel_visibility": None,
            "approvers_required_list": None,
            "history": [],
        },
        terminal_status="SETUP_ERROR",
        timestamp="2026-05-20T02:04:14Z",
        now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
    )

    assert metric["knobs"] == {
        "max_iterations": 15,
        "approvers_required": "all",
        "pr_scope": "auto",
        "max_new_loc": 1000,
        "suggestion_promotion_threshold": 2,
        "adversary_promotion": True,
        "adversary_solo_promotion": True,
        "adversary_panel_visibility": "full",
    }
    assert metric["panel_size"] == 0


def test_build_terminal_metric_preserves_false_boolean_knobs() -> None:
    metric = build_terminal_metric(
        state={
            "owner": "o",
            "repo": "r",
            "pr_number": 9,
            "max_iterations": 15,
            "adversary_promotion": False,
            "adversary_solo_promotion": False,
            "history": [],
        },
        terminal_status="SETUP_ERROR",
        timestamp="2026-05-20T02:04:14Z",
        now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
    )

    assert metric["knobs"]["adversary_promotion"] is False
    assert metric["knobs"]["adversary_solo_promotion"] is False


def test_build_terminal_metric_requires_pr_identity_fields() -> None:
    with pytest.raises(ValueError, match="state.json missing required field 'owner'"):
        build_terminal_metric(
            state={
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "history": [],
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_build_terminal_metric_rejects_invalid_loop_started_at() -> None:
    with pytest.raises(ValueError, match="loop_started_at must be an ISO 8601 timestamp"):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "loop_started_at": "not-a-date",
                "history": [],
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_build_terminal_metric_rejects_timezone_less_loop_started_at() -> None:
    with pytest.raises(ValueError, match="must include a timezone offset or Z suffix"):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "loop_started_at": "2026-05-20T02:04:14",
                "history": [],
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_build_terminal_metric_requires_history_list() -> None:
    with pytest.raises(ValueError, match="state.json field 'history' must be a present list"):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "history": {},
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


@pytest.mark.parametrize("state_kwargs", [{}, {"history": None}])
def test_build_terminal_metric_rejects_missing_or_null_history(
    state_kwargs: dict[str, object],
) -> None:
    """Missing/null history is structural corruption; the prior jq impl errored too."""
    with pytest.raises(ValueError, match="state.json field 'history' must be a present list"):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                **state_kwargs,
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_build_terminal_metric_rejects_non_string_loop_started_at() -> None:
    with pytest.raises(ValueError, match="loop_started_at must be a string when present"):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "loop_started_at": 123,
                "history": [],
            },
            terminal_status="SETUP_ERROR",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_build_iteration_metric_rejects_bool_iteration() -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        build_iteration_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "iteration": True,
                "history": [
                    {
                        "ci_status": "skipped",
                        "findings": [],
                        "addressed": [],
                        "deferred": [],
                    }
                ],
            },
            timestamp="2026-05-20T02:04:14Z",
        )


def test_build_terminal_metric_rejects_bad_approver_list_type() -> None:
    with pytest.raises(
        ValueError, match="state.json field 'approvers_required_list' must be a list"
    ):
        build_terminal_metric(
            state={
                "owner": "o",
                "repo": "r",
                "pr_number": 9,
                "max_iterations": 15,
                "iteration": 0,
                "approvers_required_list": {},
                "history": [],
            },
            terminal_status="SUCCESS",
            timestamp="2026-05-20T02:04:14Z",
            now=datetime(2026, 5, 20, 2, 4, 14, tzinfo=UTC),
        )


def test_load_state_wraps_malformed_json(tmp_path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text("{broken\n", encoding="utf-8")

    with pytest.raises(ValueError, match="failed to parse state.json"):
        load_state(state_path)


def test_load_state_wraps_invalid_utf8(tmp_path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_bytes(b'{"owner": "o", "repo": "r", "bad": "\xff"}')

    with pytest.raises(ValueError, match="failed to parse state.json"):
        load_state(state_path)


def test_load_state_wraps_integer_decode_limit(tmp_path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text('{"iteration":' + "1" * 641 + "}")
    original_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(640)
        with pytest.raises(StateValidationError, match="failed to parse state.json"):
            load_state(state_path)
    finally:
        sys.set_int_max_str_digits(original_limit)


def make_step_pr_scope(**updates: object) -> dict[str, object]:
    pr_scope: dict[str, object] = {
        "threshold": 1000,
        "new_loc_total": 1248,
        "per_file": [
            {
                "path": "scripts/pr_scope_step.py",
                "added": 100,
                "deleted": 0,
            }
        ],
        "excluded_paths": [],
        "verdict": "request_split",
        "summary": "Split the PR.",
        "splits": [
            {
                "name": "scope helper",
                "rationale": "Independent helper.",
                "files": [
                    {
                        "path": "scripts/pr_scope_step.py",
                        "hunks": ["L1-L20"],
                    }
                ],
                "estimated_new_loc": 100,
                "depends_on": [],
            }
        ],
        "remaining_in_original": ["scripts/pr_scope_step.py"],
        "user_decision": "abort",
    }
    pr_scope.update(updates)
    return pr_scope


def make_history_entry(**updates: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "head_sha_before": "abc123",
        "head_sha_after": "def456",
        "findings": [],
        "ci_status": "skipped",
        "panel_selection": {
            "mode": "full",
            "ran": [],
            "skipped": [],
            "gate_relevant": [],
            "gate_fail_open": [],
            "open_blocker_carryover": [],
        },
    }
    entry.update(updates)
    return entry


def test_apply_pr_scope_update_sets_pr_scope_and_status() -> None:
    state = {"status": "running", "history": [], "iteration": 0}

    updated = apply_pr_scope_update(
        state=state,
        pr_scope=make_step_pr_scope(),
        status="scope_split_recommended",
    )

    assert updated == {
        "status": "scope_split_recommended",
        "history": [],
        "iteration": 0,
        "pr_scope": make_step_pr_scope(),
    }
    assert state == {"status": "running", "history": [], "iteration": 0}


def test_apply_pr_scope_update_rejects_non_string_status() -> None:
    with pytest.raises(ValueError, match="status must be a string"):
        apply_pr_scope_update(
            state={"status": "running", "history": [], "iteration": 0},
            pr_scope=make_step_pr_scope(),
            status=123,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("status", ["", " ", "bogus"])
def test_apply_pr_scope_update_rejects_invalid_status(status: str) -> None:
    with pytest.raises(ValueError, match="status must be one of"):
        apply_pr_scope_update(
            state={"status": "running", "history": [], "iteration": 0},
            pr_scope=make_step_pr_scope(),
            status=status,
        )


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"threshold": 0}, "pr_scope.threshold"),
        ({"new_loc_total": -1}, "pr_scope.new_loc_total"),
        ({"per_file": [{"path": "x", "added": 1}]}, "missing required field 'deleted'"),
        ({"excluded_paths": [False]}, "pr_scope.excluded_paths"),
        ({"verdict": "bogus"}, "pr_scope.verdict"),
        ({"summary": False}, "pr_scope.summary"),
        ({"verdict": "atomic", "summary": ""}, "non-empty string for atomic"),
        ({"verdict": "atomic", "summary": "   "}, "non-empty string for atomic"),
        ({"verdict": "request_split", "summary": ""}, "non-empty string for atomic"),
        ({"splits": [{"name": "x"}]}, "missing required field 'rationale'"),
        (
            {
                "splits": [
                    {
                        "name": "x",
                        "rationale": "r",
                        "files": [{"path": "x", "hunks": [False]}],
                        "estimated_new_loc": 1,
                    }
                ]
            },
            "hunks",
        ),
        (
            {
                "splits": [
                    {
                        "name": "x",
                        "rationale": "r",
                        "files": [{"path": "x", "hunks": []}],
                        "estimated_new_loc": 1,
                    }
                ]
            },
            "hunks",
        ),
        (
            {
                "splits": [
                    {
                        "name": "x",
                        "rationale": "r",
                        "files": ["x"],
                        "estimated_new_loc": 1,
                        "depends_on": [False],
                    }
                ]
            },
            "depends_on",
        ),
        ({"remaining_in_original": [False]}, "pr_scope.remaining_in_original"),
        ({"user_decision": "bogus"}, "pr_scope.user_decision"),
    ],
)
def test_apply_pr_scope_update_rejects_schema_invalid_pr_scope(
    updates: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        apply_pr_scope_update(
            state={"status": "running", "history": [], "iteration": 0},
            pr_scope=make_step_pr_scope(**updates),
        )


@pytest.mark.parametrize("verdict", ["atomic", "request_split"])
def test_apply_pr_scope_update_rejects_missing_summary_for_decisive_verdicts(
    verdict: str,
) -> None:
    pr_scope = make_step_pr_scope(verdict=verdict)
    del pr_scope["summary"]
    with pytest.raises(ValueError, match="non-empty string for atomic/request_split"):
        apply_pr_scope_update(
            state={"status": "running", "history": [], "iteration": 0},
            pr_scope=pr_scope,
        )


def test_append_history_entry_appends_and_increments_iteration() -> None:
    updated = append_history_entry(
        state={"status": "running", "iteration": 1, "history": []},
        entry=make_history_entry(),
    )

    assert updated["iteration"] == 2
    assert updated["history"] == [
        {**make_history_entry(), "iteration": 2, "findings_recorded": True}
    ]


@pytest.mark.parametrize("completed", [[], ["tests"], _MISSING])
def test_append_history_entry_preserves_receipts_or_legacy_absence(completed):
    entry = make_history_entry()
    if completed is not _MISSING:
        entry["reviewers_completed"] = completed
    updated = append_history_entry(state={"iteration": 0, "history": []}, entry=entry)
    if completed is _MISSING:
        assert "reviewers_completed" not in updated["history"][0]
    else:
        assert updated["history"][0]["reviewers_completed"] == completed


@pytest.mark.parametrize("completed", [["tests", "tests"], ["unknown"], None])
def test_append_history_entry_rejects_invalid_receipts_without_mutating_state(completed):
    state = {"iteration": 0, "history": []}
    entry = make_history_entry(reviewers_completed=completed)
    original = json.dumps([state, entry], sort_keys=True)
    with pytest.raises(StateValidationError, match="reviewers_completed"):
        append_history_entry(state=state, entry=entry)
    assert json.dumps([state, entry], sort_keys=True) == original


@pytest.mark.parametrize(
    ("field", "value", "diagnostic"),
    [
        ("reviewer_errors", [{"error": "timed out"}], "'reviewer' is a required property"),
        ("reviewer_errors", [{"reviewer": " ", "error": "timed out"}], "each reviewer by name"),
        ("reviewer_errors", [{"reviewer": "tests", "error": " "}], "nonblank diagnostic"),
        ("shallow_review", [None], "shallow_review"),
        ("shallow_review", [" "], "nonblank reviewer names"),
    ],
)
def test_append_history_entry_rejects_unattributed_review_evidence(field, value, diagnostic):
    state = {"iteration": 0, "history": []}
    with pytest.raises(StateValidationError, match=diagnostic):
        append_history_entry(state=state, entry=make_history_entry(**{field: value}))
    assert state == {"iteration": 0, "history": []}


def test_append_history_entry_rejects_an_unreadable_finding():
    state = {"iteration": 0, "history": []}
    with pytest.raises(StateValidationError, match=r"findings\[0\]"):
        append_history_entry(state=state, entry=make_history_entry(findings=[None]))
    assert state == {"iteration": 0, "history": []}


@pytest.mark.parametrize(
    ("ownership", "diagnostic"),
    [
        ({"reviewer": " "}, "expected an owner"),
        ({"reviewer": " ", "source_reviewers": ["tests"]}, "nonblank name"),
        ({"source_reviewers": [" "]}, "blank owner"),
    ],
)
def test_append_history_entry_rejects_unusable_reviewer_names(ownership, diagnostic):
    state = {"iteration": 0, "history": []}
    finding = {
        "reviewer": "tests",
        "scope": "in_scope",
        "severity": "blocker",
        "summary": "blank input",
    }
    with pytest.raises(StateValidationError, match=diagnostic):
        append_history_entry(state=state, entry=make_history_entry(findings=[finding | ownership]))
    assert state == {"iteration": 0, "history": []}


def test_panel_history_attributes_a_legacy_blank_reviewer_to_its_source():
    finding = {
        "reviewer": " ",
        "source_reviewers": ["tests"],
        "scope": "in_scope",
        "severity": "blocker",
        "summary": "parser forgot to clear the cache",
    }
    saved = {"history": [{"iteration": 1, **make_history_entry(findings=[finding])}]}
    assert panel_history(saved)["fixed"][0]["reviewers"] == ["tests"]


@pytest.mark.parametrize("invalid", [{"detail": None}, {"suggested_fix": 5}])
def test_panel_history_rejects_invalid_optional_finding_fields(invalid):
    finding = {
        "reviewer": "tests",
        "scope": "in_scope",
        "severity": "blocker",
        "summary": "blank input",
    }
    record = make_history_entry(findings=[finding | invalid]) | {"iteration": 1}
    with pytest.raises(StateValidationError, match=r"history\[1\]\.findings\[0\]"):
        panel_history({"history": [record]})


def test_append_history_entry_rejects_non_string_status() -> None:
    with pytest.raises(ValueError, match="status must be a string"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(),
            status={"bad": "status"},  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("status", ["", " ", "bogus"])
def test_append_history_entry_rejects_invalid_status(status: str) -> None:
    with pytest.raises(ValueError, match="status must be one of"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(),
            status=status,
        )


def test_append_history_entry_rejects_mismatched_explicit_iteration() -> None:
    with pytest.raises(ValueError, match="history entry iteration must match next iteration"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(iteration=5),
        )


def test_append_history_entry_rejects_missing_required_fields() -> None:
    with pytest.raises(ValueError, match="history entry missing required field"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry={},
        )


def test_append_history_entry_rejects_missing_head_sha_after() -> None:
    with pytest.raises(ValueError, match="history entry missing required field 'head_sha_after'"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry={
                "head_sha_before": "abc123",
                "findings": [],
                "ci_status": "skipped",
                "panel_selection": make_history_entry()["panel_selection"],
            },
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("head_sha_before", "", "head_sha_before must be a non-empty string"),
        ("head_sha_after", None, "head_sha_after must be a non-empty string"),
        ("findings", {}, "findings must be a list"),
        ("ci_status", "", "ci_status must be a non-empty string"),
        ("panel_selection", [], "panel_selection must be an object"),
    ],
)
def test_append_history_entry_rejects_malformed_required_field_types(
    field: str, value: object, message: str
) -> None:
    entry = make_history_entry(**{field: value})

    with pytest.raises(ValueError, match=message):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=entry,
        )


@pytest.mark.parametrize("ci_status", ["bogus", "pending"])
def test_append_history_entry_rejects_invalid_ci_status_value(ci_status: str) -> None:
    with pytest.raises(ValueError, match="ci_status must be one of"):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(ci_status=ci_status),
        )


@pytest.mark.parametrize(
    ("panel_selection", "message"),
    [
        (
            {"mode": "full", "ran": [], "skipped": []},
            "panel_selection missing required field 'gate_relevant'",
        ),
        (
            {
                "mode": "full",
                "ran": [],
                "skipped": [],
                "gate_relevant": [],
                "gate_fail_open": [],
                "open_blocker_carryover": [],
                "extra": [],
            },
            "panel_selection has unexpected field",
        ),
        (
            {
                "mode": "bogus",
                "ran": [],
                "skipped": [],
                "gate_relevant": [],
                "gate_fail_open": [],
                "open_blocker_carryover": [],
            },
            "panel_selection.mode must be one of",
        ),
        (
            {
                "mode": "full",
                "ran": [123],
                "skipped": [],
                "gate_relevant": [],
                "gate_fail_open": [],
                "open_blocker_carryover": [],
            },
            "panel_selection.ran must be a list of strings",
        ),
    ],
)
def test_append_history_entry_rejects_schema_invalid_panel_selection(
    panel_selection: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(panel_selection=panel_selection),
        )


_DEMOTION = {
    "file": "src/a.py",
    "line": 3,
    "summary": "unchecked input",
    "reviewer": "security",
    "reason": "not_a_problem",
}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"line": "3"}, "demoted[0].line: '3' is not of type 'integer'"),
        ({"line": True}, "demoted[0].line: True is not of type 'integer'"),
        ({"line": 0}, "demoted[0].line: 0 is less than the minimum of 1"),
        ({"file": ""}, "demoted[0].file: ''"),
        ({"reason": "dropped"}, "demoted[0].reason: 'dropped' is not one of"),
        ({"reason": ["not_a_problem"]}, "demoted[0].reason: ['not_a_problem'] is not of type"),
        ({"iteration": 7}, "demoted[0]: Additional properties are not allowed ('iteration'"),
        ({"note": {"why": "caller validates"}}, "demoted[0].note: {'why': 'caller validates'} is"),
    ],
)
def test_append_history_entry_rejects_malformed_demotions(
    change: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(demoted=[{**_DEMOTION, **change}]),
        )


@pytest.mark.parametrize(
    ("demoted", "message"),
    [(None, "demoted: None is not of type 'array'"), ([[]], "demoted[0]: [] is not of type")],
)
def test_append_history_entry_rejects_a_malformed_demoted_list(
    demoted: object, message: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=make_history_entry(demoted=demoted),
        )


@pytest.mark.parametrize(
    "change", [{}, {"line": 3.0}, {"summary": " "}, {"note": "caller validates"}]
)
def test_append_history_entry_keeps_schema_valid_demotions(change: dict[str, object]) -> None:
    demotion = {**_DEMOTION, **change}
    updated = append_history_entry(
        state={"status": "running", "iteration": 0, "history": []},
        entry=make_history_entry(demoted=[demotion]),
    )

    assert updated["history"][-1]["demoted"] == [demotion]


def test_append_rejects_an_invalid_addressed_record() -> None:
    with pytest.raises(StateValidationError, match=r"addressed\[0\]"):
        append_history_entry(
            state={"status": "running", "iteration": 0, "history": []},
            entry=make_history_entry(addressed=[None]),
        )


_FAILED_EVIDENCE = {
    "file": "a.py",
    "line": 1,
    "summary": "unverified [evidence_verification_failed: file not found]",
    "promoted_by": "adversary",
    "promoted_from": "suggestion",
    "source_reviewers": ["adversary"],
    "promotion_reason": "evidence_verification_failed",
}


def test_append_rejects_a_deferred_record_missing_provenance() -> None:
    record = {"summary": "unverified", "promotion_reason": "evidence_verification_failed"}
    with pytest.raises(StateValidationError, match=r"deferred\[1\]"):
        append_history_entry(
            state={"status": "running", "iteration": 0, "history": []},
            entry=make_history_entry(deferred=["`z.py:3`: second instance", record]),
        )


def test_append_keeps_deferred_notes_and_failed_evidence() -> None:
    deferred = ["`z.py:3`: second instance", _FAILED_EVIDENCE]
    updated = append_history_entry(
        state={"status": "running", "iteration": 0, "history": []},
        entry=make_history_entry(deferred=deferred),
    )

    assert updated["history"][-1]["deferred"] == deferred


def test_append_requires_an_explicit_failure_reason_for_new_deferrals() -> None:
    record = {key: value for key, value in _FAILED_EVIDENCE.items() if key != "promotion_reason"}
    with pytest.raises(StateValidationError, match="expected a failed adversary evidence check"):
        append_history_entry(
            state={"status": "running", "iteration": 0, "history": []},
            entry=make_history_entry(deferred=[record]),
        )


def test_precommit_check_accepts_notes_and_rejects_failed_promotions(monkeypatch, capsys) -> None:
    for records, code in [(["declined: stale: removed"], 0), ([_FAILED_EVIDENCE], 2)]:
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(records)))
        assert _main(["validate-addressed"]) == code
    assert "addressed[0]" in capsys.readouterr().err


def test_completed_loop_selection_reads_without_schema(
    tmp_path, capsys, isolated_schema_path
) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"status":"success","completed_at":"2026-08-19T00:00:00Z"}')

    assert (
        _main(
            [
                "select-loop",
                "--observe",
                "--state",
                str(path),
                "--owner",
                "o",
                "--repo",
                "r",
                "--pr-number",
                "9",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) is None


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize("command", ["append-history", "complete-loop"])
def test_main_reports_missing_schema(command, tmp_path, capsys, isolated_schema_path) -> None:
    path = tmp_path / "state.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    path.write_text(original)
    args = (
        ["--input-json", json.dumps({"entry": make_history_entry()})]
        if command == "append-history"
        else [
            "--iteration",
            "0",
            "--terminal-status",
            "SUCCESS",
            "--timestamp",
            "2026-08-19T00:00:00Z",
        ]
    )

    assert _main([command, "--state", str(path), *args]) == 2
    assert str(isolated_schema_path) in capsys.readouterr().err
    assert path.read_text() == original


def test_schema_load_reports_integer_decode_limit(
    monkeypatch, capsys, isolated_schema_path
) -> None:
    isolated_schema_path.write_text('{"minimum":' + "1" * 641 + "}")
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    original_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(640)
        assert _main(["validate-addressed"]) == 2
    finally:
        sys.set_int_max_str_digits(original_limit)
    error = capsys.readouterr().err
    assert str(isolated_schema_path) in error
    assert "641 digits" in error


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize("field", ["verdict", "user_decision", "status"])
def test_scope_persist_checks_the_schema_enums(
    field, tmp_path, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    record = {
        "threshold": 1000,
        "new_loc_total": 1,
        "verdict": "under_threshold",
        "user_decision": "not_prompted",
    }
    outcome = {"action": "continue", "pr_scope": record}
    if field == "status":
        status = "scope_split_recommended"
        outcome.update(action="terminal", status=status)
        record.update(new_loc_total=1001, verdict="request_split", user_decision="abort")
        schema["properties"]["status"]["enum"].remove(status)
        diagnostic = "status must be one of"
    else:
        schema["properties"]["pr_scope"]["properties"][field]["enum"].remove(record[field])
        diagnostic = f"pr_scope.{field} must be one of"
    isolated_schema_path.write_text(json.dumps(schema))
    path = tmp_path / "state.json"
    sidecar = tmp_path / "pr-scope.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    path.write_text(original)
    args = [
        "persist",
        "--state",
        str(path),
        "--pr-scope-path",
        str(sidecar),
        "--outcome-json",
        json.dumps(outcome),
    ]

    assert scope_main(args) == 2
    assert diagnostic in capsys.readouterr().err
    assert path.read_text() == original
    assert not sidecar.exists()


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    "enum",
    [_MISSING, "skipped", ["skipped", 1], ["success", "failure", "timeout"]],
    ids=["missing", "string", "mixed", "without-skipped"],
)
def test_append_reports_invalid_ci_enum(enum, tmp_path, capsys, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    ci_status = schema["properties"]["history"]["items"]["properties"]["ci_status"]
    if enum is _MISSING:
        del ci_status["enum"]
    else:
        ci_status["enum"] = enum
    isolated_schema_path.write_text(json.dumps(schema))
    path = tmp_path / "state.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    path.write_text(original)

    entry = make_history_entry(ci_status="skip" if enum == "skipped" else "skipped")
    assert (
        _main(
            ["append-history", "--state", str(path), "--input-json", json.dumps({"entry": entry})]
        )
        == 2
    )
    error = capsys.readouterr().err
    if enum == ["success", "failure", "timeout"]:
        assert "ci_status must be one of: failure, success, timeout" in error
    else:
        assert str(isolated_schema_path) in error
        assert "/ci_status/enum" in error
    assert path.read_text() == original


_NEGATIVE_SCHEMA_INDEX = "#/properties/history/items/properties/addressed/items/oneOf/-1"


def _provenance_reference(schema, field):
    history = schema["properties"]["history"]["items"]["properties"]
    return next(option for option in history[field]["items"]["oneOf"] if "$ref" in option)


@pytest.mark.parametrize(
    "fault",
    [
        "missing_definition",
        "invalid_definition",
        "non_schema_target",
        "missing_anchor",
        "nested_ref",
        "negative_index",
        "nonnumeric_index",
        "property_map",
        "wrong_resource",
        "absolute_ref",
        "dynamic_ref",
        "invalid_uri",
        "invalid_id",
        "encoded_slash",
        "encoded_anchor",
        "empty_query",
        "regex_overflow",
    ],
)
def test_validate_addressed_reports_invalid_provenance(
    fault, monkeypatch, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    expected = "$defs/promotion_provenance"
    if fault == "missing_definition":
        del schema["$defs"]["promotion_provenance"]
    elif fault == "invalid_definition":
        schema["$defs"]["promotion_provenance"] = None
    elif fault == "nested_ref":
        expected = schema["$defs"]["promotion_provenance"]["$ref"] = "#/$defs/missing"
    elif fault == "dynamic_ref":
        expected = schema["$defs"]["promotion_provenance"]["$dynamicRef"] = "#missing"
    elif fault == "wrong_resource":
        _provenance_reference(schema, "addressed")["$id"] = "urn:pr-loop:embedded"
    elif fault == "absolute_ref":
        schema["$id"] = "urn:pr-loop:state"
        expected = "urn:pr-loop:state#/$defs/missing"
        _provenance_reference(schema, "addressed")["$ref"] = expected
    elif fault == "invalid_id":
        expected = "https://[#"
        _provenance_reference(schema, "addressed")["$id"] = expected
    elif fault == "empty_query":
        schema["$id"] = "urn:pr-loop:state?"
        expected = "urn:pr-loop:state#/$defs/promotion_provenance"
        _provenance_reference(schema, "addressed")["$ref"] = expected
    elif fault == "regex_overflow":
        schema["properties"]["title"]["pattern"] = "a{18446744073709551616}"
        expected = "invalid state schema"
    else:
        reference = _provenance_reference(schema, "addressed")
        if fault == "encoded_anchor":
            schema["$defs"]["promotion_provenance"]["$anchor"] = "promotion"
        expected = reference["$ref"] = {
            "non_schema_target": "#/required",
            "missing_anchor": "#missing",
            "negative_index": _NEGATIVE_SCHEMA_INDEX,
            "nonnumeric_index": "#/$defs/promotion_provenance/required/file",
            "property_map": "#/$defs/promotion_provenance/properties",
            "invalid_uri": "https://[broken#target",
            "encoded_slash": "#%2F$defs/promotion_provenance",
            "encoded_anchor": "#prom%6Ftion",
        }[fault]
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    assert _main(["validate-addressed"]) == 2
    error = capsys.readouterr().err
    assert str(isolated_schema_path) in error
    assert expected in error


@pytest.mark.parametrize("root_id", [None, "schemas/state.json"])
def test_validate_addressed_resolves_named_provenance(
    root_id, monkeypatch, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    if root_id:
        schema["$id"] = root_id
    schema["$defs"]["promotion_provenance"]["$anchor"] = "promotion"
    _provenance_reference(schema, "addressed")["$ref"] = "#promotion"
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO('["a valid legacy note"]'))

    assert _main(["validate-addressed"]) == 0


def test_history_replay_indexes_named_targets_once(monkeypatch, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["$defs"]["promotion_provenance"]["$anchor"] = "promotion"
    _provenance_reference(schema, "addressed")["$ref"] = "#promotion"
    isolated_schema_path.write_text(json.dumps(schema))
    record = {
        **_FAILED_EVIDENCE,
        "promotion_reason": "adversary_endorsed",
        "source_reviewers": ["adversary", "tests"],
    }
    records = [{**record, "line": line, "summary": f"finding {line}"} for line in (3, 8, 20)]
    state = {
        "status": "running",
        "iteration": 1,
        "history": [{"iteration": 1, **make_history_entry(addressed=records)}],
    }
    indexed = []
    original_index = loop_state.index_schema

    def index(document, source):
        indexed.append(document)
        return original_index(document, source)

    monkeypatch.setattr(loop_state, "index_schema", index)
    checked = []
    original_check = loop_state._check_history_items

    def check(schema, validator, field):
        checked.append(field)
        return original_check(schema, validator, field)

    monkeypatch.setattr(loop_state, "_check_history_items", check)
    original_crawl = Registry.crawl
    discovered_resources = []

    def crawl(registry):
        if registry._uncrawled:
            discovered_resources.append(registry)
        return original_crawl(registry)

    monkeypatch.setattr(Registry, "crawl", crawl)
    replayed = panel_history(state)
    assert [finding["summary"] for finding in replayed["fixed"]] == [
        record["summary"] for record in records
    ]
    assert len(indexed) == 1
    assert len(discovered_resources) == 1
    assert checked.count("addressed") == 1


@pytest.mark.parametrize("reference", ["#contained", "#/$defs/a~0~1%20b"])
def test_empty_addressed_resolves_targets_in_the_containing_resource(
    reference, monkeypatch, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    branch = _provenance_reference(schema, "addressed")
    branch["$id"] = "urn:pr-loop:embedded"
    provenance = copy.deepcopy(schema["$defs"]["promotion_provenance"])
    provenance["$dynamicAnchor"] = "contained"
    branch["$defs"] = {"a~/ b": provenance}
    branch["$ref"] = reference
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    assert _main(["validate-addressed"]) == 0


def test_schema_examples_do_not_supply_local_references(monkeypatch, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["examples"] = [{"$ref": "#literal-example"}]
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    assert _main(["validate-addressed"]) == 0


@pytest.mark.parametrize("phase", ["metaschema", "instance"])
def test_validate_addressed_reports_recursive_schema(
    phase, monkeypatch, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    if phase == "metaschema":
        nested = True
        for _ in range(sys.getrecursionlimit() // 3):
            nested = {"not": nested}
        schema["$defs"]["too_deep"] = nested
    else:
        schema["$defs"]["promotion_provenance"]["$ref"] = "#/$defs/promotion_provenance"
    isolated_schema_path.write_text(json.dumps(schema))
    record = {
        **_FAILED_EVIDENCE,
        "summary": "matched suggestion",
        "promotion_reason": "adversary_endorsed",
        "source_reviewers": ["adversary", "tests"],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([record])))

    assert _main(["validate-addressed"]) == 2
    error = capsys.readouterr().err
    assert str(isolated_schema_path) in error
    assert "exceeds schema recursion limit" in error


@pytest.mark.parametrize("boolean_ancestor", [False, True])
def test_validate_addressed_reports_missing_schema_path(
    boolean_ancestor, monkeypatch, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    if boolean_ancestor:
        schema["properties"]["history"]["items"] = True
    else:
        del schema["properties"]["history"]["items"]["properties"]["addressed"]
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO('["a valid legacy note"]'))

    assert _main(["validate-addressed"]) == 2
    error = capsys.readouterr().err
    assert str(isolated_schema_path) in error
    assert "cannot read /properties/history/items/properties/addressed" in error


def test_schema_rejects_references_outside_its_resources(
    tmp_path, monkeypatch, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    _provenance_reference(schema, "addressed")["$ref"] = (tmp_path / "other-schema.json").as_uri()
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    assert _main(["validate-addressed"]) == 2
    assert "points outside the installed schema" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["addressed", "deferred"])
@pytest.mark.parametrize(
    "resource_at", ["field", "history", "pointer", "dynamic", "dynamic_branch", "dynamic_outer"]
)
def test_history_writes_and_reads_in_the_field_resource(
    field, resource_at, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    history = schema["properties"]["history"]["items"]
    resource = history if resource_at == "history" else history["properties"][field]
    provenance = copy.deepcopy(schema["$defs"]["promotion_provenance"])
    provenance["required"].append("details")
    provenance["properties"]["details"] = {"type": "string"}
    if resource_at == "pointer":
        branch = _provenance_reference(schema, field)
        branch["$ref"] = "#/$defs/scoped/$defs/target"
        schema["$defs"]["field_detail"] = {"type": "null"}
        provenance["properties"]["details"] = {"$ref": "#/$defs/field_detail"}
        schema["$defs"]["scoped"] = {
            "$id": "urn:pr-loop:field",
            "$defs": {"target": provenance, "field_detail": {"type": "string"}},
        }
    elif resource_at == "dynamic_branch":
        branch = _provenance_reference(schema, field)
        del branch["$ref"]
        provenance["$dynamicAnchor"] = "promotion"
        branch.update(
            {
                "$id": "urn:pr-loop:field",
                "$defs": {"target": provenance},
                "$dynamicRef": "#promotion",
            }
        )
    else:
        resource["$id"] = "urn:pr-loop:field"
        resource["$defs"] = {"promotion_provenance": provenance}
        if resource_at == "history":
            resource["$defs"]["phase_model"] = schema["$defs"]["phase_model"]
        if resource_at in {"dynamic", "dynamic_outer"}:
            schema["$id"] = "https://schema.example.test/state.json"
            provenance["$dynamicAnchor"] = "promotion"
            branch = _provenance_reference(schema, field)
            del branch["$ref"]
            branch["$dynamicRef"] = "#promotion"
            if resource_at == "dynamic_outer":
                schema["$defs"]["fallback"] = {
                    **schema["$defs"]["promotion_provenance"],
                    "$id": "urn:pr-loop:fallback",
                    "$dynamicAnchor": "promotion",
                }
                branch["$dynamicRef"] = "urn:pr-loop:fallback#promotion"
            else:
                schema["$defs"]["promotion_provenance"]["$dynamicAnchor"] = "promotion"
    isolated_schema_path.write_text(json.dumps(schema))
    state = {"status": "running", "iteration": 0, "history": []}
    root_only = dict(_FAILED_EVIDENCE)
    if field == "addressed":
        root_only.update(
            summary="endorsed",
            promotion_reason="adversary_endorsed",
            source_reviewers=["adversary", "tests"],
        )
    record = {**root_only, "details": "from the embedded resource"}

    updated = append_history_entry(state=state, entry=make_history_entry(**{field: [record]}))
    assert updated["history"][0][field] == [record]
    replayed = panel_history(updated)
    if field == "addressed":
        assert replayed["fixed"][0]["summary"] == record["summary"]
    else:
        assert replayed["deferred"] == [{"iteration": 1, "entry": record}]
    with pytest.raises(StateValidationError, match=re.escape(f"{field}[0]")):
        append_history_entry(state=state, entry=make_history_entry(**{field: [root_only]}))
    updated["history"][0][field] = [root_only]
    with pytest.raises(StateValidationError, match=re.escape(f"{field}[0]")):
        panel_history(updated)


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize("field", ["addressed", "deferred"])
@pytest.mark.parametrize("owner", [" ", "retired_persona"])
def test_new_promotion_records_reject_invalid_owners(
    field, owner, tmp_path, monkeypatch, capsys
) -> None:
    record = {
        **_FAILED_EVIDENCE,
        "promotion_reason": "adversary_endorsed"
        if field == "addressed"
        else "evidence_verification_failed",
        "source_reviewers": ["tests", owner],
    }
    state_path = tmp_path / "state.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    state_path.write_text(original)
    entry = make_history_entry(**{field: [record]})
    args = [
        "append-history",
        "--state",
        str(state_path),
        "--input-json",
        json.dumps({"entry": entry}),
    ]
    diagnostic = "blank owner" if owner == " " else f"unknown source reviewer {owner!r}"
    assert _main(args) == 2
    error = capsys.readouterr().err
    assert f"{field}[0]" in error
    assert diagnostic in error
    assert state_path.read_text() == original
    if field == "addressed":
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([record])))
        assert _main(["validate-addressed"]) == 2
        assert diagnostic in capsys.readouterr().err

    replayed = panel_history(
        {
            "status": "running",
            "iteration": 1,
            "history": [{"iteration": 1, **entry}],
        }
    )
    if field == "addressed":
        assert owner in replayed["fixed"][0]["reviewers"]
    else:
        assert replayed["deferred"] == [{"iteration": 1, "entry": record}]


@pytest.mark.parametrize(
    "promotion",
    [
        {"promotion_reason": "evidence_gated_solo_adversary"},
        {"promoted_by": "multi-persona"},
        {"source_reviewers": ["adversary", "tests"]},
    ],
)
def test_new_deferrals_require_an_adversary_evidence_failure(promotion):
    record = {**_FAILED_EVIDENCE, **promotion}
    state = {"iteration": 0, "history": []}
    with pytest.raises(StateValidationError, match=r"deferred\[0\]"):
        append_history_entry(state=state, entry=make_history_entry(deferred=[record]))
    assert state == {"iteration": 0, "history": []}


@pytest.mark.parametrize("field", ["addressed", "deferred"])
def test_history_uses_the_declared_relative_resource(field, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["$id"] = "https://schema.example.test/state.json"
    first = copy.deepcopy(schema["$defs"]["promotion_provenance"])
    second = copy.deepcopy(first)
    first["$id"] = "nested/promotion.json"
    second["$id"] = "nested/nested/promotion.json"
    second["properties"]["line"]["minimum"] = 2
    schema["$defs"].update(first=first, second=second)
    _provenance_reference(schema, field)["$ref"] = second["$id"]
    isolated_schema_path.write_text(json.dumps(schema))
    state = {"status": "running", "iteration": 0, "history": []}
    reason = "adversary_endorsed" if field == "addressed" else "evidence_verification_failed"
    record = {**_FAILED_EVIDENCE, "line": 2, "promotion_reason": reason}
    updated = append_history_entry(state=state, entry=make_history_entry(**{field: [record]}))
    assert updated["history"][0][field] == [record]
    record["line"] = 1
    with pytest.raises(StateValidationError, match=re.escape(f"{field}[0]")):
        append_history_entry(state=state, entry=make_history_entry(**{field: [record]}))


def test_schema_reports_duplicate_resource_ids(monkeypatch, capsys, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["$id"] = "https://schema.example.test/state.json"
    uri = "https://schema.example.test/duplicate.json"
    schema["$defs"]["first"] = {"$id": "duplicate.json", "type": "object"}
    schema["$defs"]["second"] = {"$id": uri, "type": "string"}
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    assert _main(["validate-addressed"]) == 2
    error = capsys.readouterr().err
    assert f"duplicate schema resource {uri!r}" in error
    assert "/$defs/first" in error
    assert "/$defs/second" in error


@pytest.mark.usefixtures("selected_loop")
def test_schema_crawl_failure_still_allows_setup_metric(
    monkeypatch, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["$defs"]["mixed"] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "dependencies": {"a": {"type": "object"}, "b": ["c"]},
    }
    isolated_schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    assert _main(["validate-addressed"]) == 2
    assert f"{isolated_schema_path}: cannot index schema resources" in capsys.readouterr().err

    path = isolated_schema_path.with_name("state.json")
    path.write_text('{"owner":"o","repo":"r","pr_number":9,"iteration":0,"history":[]}')
    records = []
    monkeypatch.setattr("pr_loop_state.append_record", lambda record: records.append(record) or 0)
    assert (
        _main(
            [
                "complete-loop",
                "--iteration",
                "0",
                "--state",
                str(path),
                "--terminal-status",
                "SETUP_ERROR",
                "--timestamp",
                "2026-08-19T00:00:00Z",
            ]
        )
        == 0
    )
    assert records[0]["terminal_status"] == "SETUP_ERROR"


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    "invalid_reference",
    [
        "#$defs/promotion_provenance",
        _NEGATIVE_SCHEMA_INDEX,
        "#prom%6Ftion",
        "urn:pr-loop:state#/$defs/promotion_provenance",
    ],
)
def test_append_rejects_unresolved_deferred_reference(
    invalid_reference, tmp_path, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["$defs"]["promotion_provenance"]["$anchor"] = "promotion"
    if invalid_reference.startswith("urn:"):
        schema["$id"] = "urn:pr-loop:state?"
    _provenance_reference(schema, "deferred")["$ref"] = invalid_reference
    isolated_schema_path.write_text(json.dumps(schema))
    path = tmp_path / "state.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    path.write_text(original)

    entry = make_history_entry(deferred=[])
    args = ["append-history", "--state", str(path), "--input-json", json.dumps({"entry": entry})]
    assert _main(args) == 2
    assert invalid_reference in capsys.readouterr().err
    assert path.read_text() == original


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    "removed",
    ["mode", "ran", "ran.required_and_property", "ran.property_only", "mode.enum", "full"],
)
def test_append_reports_invalid_panel_schema(
    removed, tmp_path, capsys, isolated_schema_path
) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    selection_schema = schema["properties"]["history"]["items"]["properties"]["panel_selection"]
    entry = make_history_entry()
    selection = entry["panel_selection"]
    assert isinstance(selection, dict)
    if removed == "mode.enum":
        del selection_schema["properties"]["mode"]["enum"]
    elif removed == "full":
        selection_schema["properties"]["mode"]["enum"].remove("full")
    elif removed == "ran.property_only":
        del selection_schema["properties"]["ran"]
    else:
        field, _, remainder = removed.partition(".")
        selection_schema["required"].remove(field)
        if remainder:
            del selection_schema["properties"][field]
        del selection[field]
    isolated_schema_path.write_text(json.dumps(schema))
    path = tmp_path / "state.json"
    original = (
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","iteration":0,"history":[]}'
    )
    path.write_text(original)

    args = ["append-history", "--state", str(path), "--input-json", json.dumps({"entry": entry})]
    assert _main(args) == 2
    error = capsys.readouterr().err
    if removed == "full":
        assert "panel_selection.mode must be one of: delta_gated" in error
    else:
        assert str(isolated_schema_path) in error
        assert "panel_selection" in error
    assert path.read_text() == original


@pytest.mark.usefixtures("selected_loop")
def test_terminal_setup_error_obeys_readable_schema(capsys, isolated_schema_path) -> None:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    schema["properties"]["status"]["enum"].remove("setup_error")
    isolated_schema_path.write_text(json.dumps(schema))
    path = isolated_schema_path.with_name("state.json")
    path.write_text('{"owner":"o","repo":"r","pr_number":9,"iteration":0,"history":[]}')

    assert (
        _main(
            [
                "complete-loop",
                "--iteration",
                "0",
                "--state",
                str(path),
                "--terminal-status",
                "SETUP_ERROR",
                "--timestamp",
                "2026-08-19T00:00:00Z",
            ]
        )
        == 2
    )
    assert "terminal status must be one of" in capsys.readouterr().err


@pytest.mark.usefixtures("selected_loop")
def test_main_append_history_returns_updated_state_json(tmp_path, capsys) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","history":[],"iteration":0}\n',
        encoding="utf-8",
    )

    rc = _main(
        [
            "append-history",
            "--state",
            str(state_path),
            "--input-json",
            json.dumps({"entry": make_history_entry()}),
        ]
    )

    assert rc == 0
    out = capsys.readouterr().out
    assert '"iteration":1' in out
    assert '"history":[{"ci_status":"skipped"' in out
    assert '"iteration":1' in state_path.read_text(encoding="utf-8")


def comment_snapshot(body: str = "review this") -> dict[str, object]:
    root = {"id": "root-1", "body": body, "author": "reviewer", "line": 9}
    return {
        "fetch_error": None,
        "fetched_at": "2026-09-10T00:00:00Z",
        "issue_comments": [],
        "review_comments": [copy.deepcopy(root)],
        "reviews": [],
        "review_threads": [
            {
                "root_comment_id": "root-1",
                "root_comment": root,
                "replies": [],
                "is_resolved": False,
                "has_reply": False,
                "comment_ids": ["root-1"],
            }
        ],
    }


def comment_receipt(
    root: str = "root-1",
    *,
    disposition: str = "addressed",
    replied_at: str = "2026-09-10T00:00:00Z",
) -> dict[str, str]:
    receipt = {
        "id": root,
        "source": "review_comment",
        "disposition": disposition,
        "replied_at": replied_at,
    }
    if disposition == "deferred":
        receipt["reason"] = "follow-up is outside this change"
    return receipt


def state_with_reviewed_comments() -> dict[str, object]:
    return {
        "owner": "o",
        "repo": "r",
        "pr_number": 9,
        "iteration": 1,
        "history": [{"iteration": 1, "human_comments": comment_snapshot()}],
        "comment_ledger": [
            comment_receipt(),
            comment_receipt("other-root", replied_at="2026-09-09T00:00:00Z"),
        ],
    }


def history_with_comments(snapshot: dict[str, object], *, code_changed: bool = False):
    return make_history_entry(
        head_sha_before="abc123",
        head_sha_after="def456" if code_changed else "abc123",
        human_comments=snapshot,
    )


@pytest.mark.parametrize("updates", [None, []])
def test_changed_ledgered_root_requires_a_fresh_disposition_without_mutation(updates) -> None:
    state = state_with_reviewed_comments()
    current = comment_snapshot("late objection")
    entry = history_with_comments(current)
    original = copy.deepcopy((state, entry))

    with pytest.raises(StateValidationError, match="missing fresh comment dispositions: root-1"):
        append_history_entry(state=state, entry=entry, comment_updates=updates)

    assert (state, entry) == original


@pytest.mark.parametrize("body", ["review this", "late objection"])
def test_fresh_disposition_upserts_ledger_and_preserves_exact_snapshot(body) -> None:
    state = state_with_reviewed_comments()
    current = comment_snapshot(body)
    current["transport_marker"] = {"request": "second-fetch"}
    entry = history_with_comments(current)
    update = comment_receipt(
        disposition="deferred",
        replied_at="2026-09-11T00:00:00Z",
    )
    original = copy.deepcopy((state, entry))

    updated = append_history_entry(state=state, entry=entry, comment_updates=[update])

    assert updated["iteration"] == 2
    assert updated["history"][-1]["human_comments"] == current
    assert {item["id"]: item for item in updated["comment_ledger"]} == {
        "root-1": update,
        "other-root": comment_receipt("other-root", replied_at="2026-09-09T00:00:00Z"),
    }
    assert (state, entry) == original


def test_code_change_rechecks_unchanged_ledgered_root() -> None:
    state = state_with_reviewed_comments()
    entry = history_with_comments(comment_snapshot(), code_changed=True)

    with pytest.raises(StateValidationError, match="missing fresh comment dispositions: root-1"):
        append_history_entry(state=state, entry=entry)

    updated = append_history_entry(
        state=state,
        entry=entry,
        comment_updates=[comment_receipt(replied_at="2026-09-11T00:00:00Z")],
    )
    assert updated["iteration"] == 2
    assert updated["history"][-1]["human_comments"] == comment_snapshot()


@pytest.mark.parametrize("updates", [None, []])
def test_record_only_append_accepts_absent_or_empty_comment_updates(updates) -> None:
    updated = append_history_entry(
        state={"iteration": 0, "history": []},
        entry=make_history_entry(),
        comment_updates=updates,
    )

    assert updated["iteration"] == 1
    assert "human_comments" not in updated["history"][0]


@pytest.mark.parametrize("updates", [None, []])
def test_dry_run_snapshot_accepts_absent_or_empty_comment_updates(updates) -> None:
    updated = append_history_entry(
        state={"iteration": 0, "history": [], "dry_run": True},
        entry=history_with_comments(comment_snapshot()),
        comment_updates=updates,
    )

    assert updated["iteration"] == 1
    assert updated["history"][0]["human_comments"] == comment_snapshot()


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    ("dry_run", "with_snapshot"),
    [(False, False), (True, False), (True, True)],
)
def test_main_append_input_rejects_updates_without_reviewed_comments_atomically(
    dry_run, with_snapshot, tmp_path, monkeypatch, capsys
) -> None:
    state = {
        "owner": "o",
        "repo": "r",
        "pr_number": 9,
        "iteration": 0,
        "history": [],
        "dry_run": dry_run,
    }
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state, separators=(",", ":")) + "\n", encoding="utf-8")
    original = state_path.read_bytes()
    entry = history_with_comments(comment_snapshot()) if with_snapshot else make_history_entry()
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({"entry": entry, "comment_updates": [comment_receipt()]})),
    )

    assert _main(["append-history", "--state", str(state_path), "--input-json", "-"]) == 2
    assert (
        "comment updates require reviewed comments in a non-dry-run append"
        in capsys.readouterr().err
    )
    assert state_path.read_bytes() == original


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    "review_comments",
    [
        pytest.param(_MISSING, id="missing"),
        pytest.param(None, id="nonlist"),
        pytest.param([{"id": "review-1"}], id="malformed-row"),
    ],
)
def test_main_append_input_rejects_malformed_review_comments_atomically(
    review_comments, tmp_path, monkeypatch, capsys
) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(
        '{"owner":"o","repo":"r","pr_number":9,"iteration":0,"history":[]}\n', encoding="utf-8"
    )
    original = state_path.read_bytes()
    snapshot = comment_snapshot()
    if review_comments is _MISSING:
        del snapshot["review_comments"]
    else:
        snapshot["review_comments"] = review_comments
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "entry": history_with_comments(snapshot),
                    "comment_updates": [comment_receipt()],
                }
            )
        ),
    )

    assert _main(["append-history", "--state", str(state_path), "--input-json", "-"]) == 2
    assert "cannot record incomplete reviewed comments" in capsys.readouterr().err
    assert state_path.read_bytes() == original


@pytest.mark.usefixtures("selected_loop")
@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (lambda entry: {"entry": entry}, "missing fresh comment dispositions"),
        (
            lambda entry: {"entry": entry, "comment_updates": [{"id": "root-1"}]},
            "invalid comment_ledger entry",
        ),
    ],
)
def test_main_append_input_rejects_missing_or_malformed_receipt_atomically(
    payload, message, tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("LOOP_ITERATION", "1")
    state_path = tmp_path / "state.json"
    state = state_with_reviewed_comments()
    state_path.write_text(json.dumps(state, separators=(",", ":")) + "\n", encoding="utf-8")
    original = state_path.read_bytes()
    entry = history_with_comments(comment_snapshot("late objection"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload(entry))))

    assert _main(["append-history", "--state", str(state_path), "--input-json", "-"]) == 2
    assert message in capsys.readouterr().err
    assert state_path.read_bytes() == original


@pytest.mark.usefixtures("selected_loop")
def test_main_append_input_persists_snapshot_and_ledger_upsert_together(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("LOOP_ITERATION", "1")
    state_path = tmp_path / ("s" * os.pathconf(tmp_path, "PC_NAME_MAX"))
    state_path.write_text(json.dumps(state_with_reviewed_comments()) + "\n", encoding="utf-8")
    current = comment_snapshot("late objection")
    update = comment_receipt(replied_at="2026-09-11T00:00:00Z")
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "entry": history_with_comments(current),
                    "comment_updates": [update],
                }
            )
        ),
    )

    assert _main(["append-history", "--state", str(state_path), "--input-json", "-"]) == 0
    capsys.readouterr()
    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["iteration"] == 2
    assert persisted["history"][-1]["human_comments"] == current
    assert {item["id"]: item for item in persisted["comment_ledger"]}["root-1"] == update


def test_append_history_entry_persists_ci_failed_checks():
    """CI_STUCK compares check names across iterations, so the names must survive
    the append. last_ci_status.json is overwritten per ci_wait.sh call and cannot
    answer what failed on the previous visit."""
    state = {"iteration": 0, "history": []}
    entry = make_history_entry(ci_status="failure", ci_failed_checks=["build", "lint"])
    out = append_history_entry(state=state, entry=entry)
    assert out["history"][0]["ci_failed_checks"] == ["build", "lint"]


@pytest.mark.parametrize(
    ("checks", "message"),
    [
        (_MISSING, "ci_failed_checks must be a non-empty list"),
        ([], "ci_failed_checks must be a non-empty list"),
        ("build", "ci_failed_checks must be a non-empty list"),
        ([""], "every ci_failed_checks entry must be a non-empty string"),
        (["build", 1], "every ci_failed_checks entry must be a non-empty string"),
    ],
)
def test_append_history_entry_rejects_nameless_failure(checks: object, message: str) -> None:
    """reject failure records that CI_STUCK would skip as unreadable."""
    entry = make_history_entry(ci_status="failure")
    if checks is not _MISSING:
        entry["ci_failed_checks"] = checks

    with pytest.raises(ValueError, match=message):
        append_history_entry(
            state={"status": "running", "iteration": 1, "history": []},
            entry=entry,
        )


@pytest.mark.parametrize("ci_status", ["skipped", "success", "timeout"])
def test_append_history_entry_allows_nameless_non_failure(ci_status: str) -> None:
    """Only a failure carries names. ci_wait.sh exit 2 maps timeout straight to
    CI_STUCK without recording any, so the constraint must not reach it."""
    updated = append_history_entry(
        state={"status": "running", "iteration": 1, "history": []},
        entry=make_history_entry(ci_status=ci_status),
    )

    assert "ci_failed_checks" not in updated["history"][0]


@pytest.mark.usefixtures("selected_loop")
def test_main_append_history_rejects_nameless_failure(tmp_path, capsys) -> None:
    """§4i invokes the CLI, not the function. StateValidationError must surface as
    a clean exit 2, not a traceback."""
    state_path = tmp_path / "state.json"
    state_path.write_text(
        '{"owner":"o","repo":"r","pr_number":9,"status":"running","history":[],"iteration":0}\n',
        encoding="utf-8",
    )
    entry = make_history_entry(ci_status="failure")

    rc = _main(
        [
            "append-history",
            "--state",
            str(state_path),
            "--input-json",
            json.dumps({"entry": entry}),
        ]
    )

    assert rc == 2
    captured = capsys.readouterr()
    assert "ci_failed_checks must be a non-empty list" in captured.err
    assert "Traceback" not in captured.err
    assert '"history":[]' in state_path.read_text(encoding="utf-8").replace(" ", "")


def _schema_errors(entry: dict[str, object]) -> list[str]:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    document = {
        "pr_url": "https://github.com/o/r/pull/1",
        "pr_number": 1,
        "owner": "o",
        "repo": "r",
        "base_branch": "main",
        "head_branch": "f",
        "iteration": 1,
        "max_iterations": 15,
        "status": "running",
        "history": [entry],
    }
    return [error.message for error in Draft202012Validator(schema).iter_errors(document)]


@pytest.mark.parametrize(
    ("ci_status", "checks", "valid"),
    [
        ("failure", _MISSING, False),
        ("failure", [], False),
        ("failure", [""], False),
        ("failure", ["build"], True),
        ("skipped", _MISSING, True),
        ("success", ["build"], True),
    ],
)
def test_schema_couples_ci_failed_checks_to_failure(
    ci_status: str, checks: object, valid: bool
) -> None:
    """The helper's rule and the schema's if/then are maintained separately; this
    pins the schema half behaviorally rather than restating its JSON."""
    entry = {**make_history_entry(ci_status=ci_status), "iteration": 1}
    if checks is not _MISSING:
        entry["ci_failed_checks"] = checks
    errors = _schema_errors(entry)

    assert (not errors) is valid, errors


@pytest.mark.parametrize(
    ("field", "value", "valid"),
    [
        ("head_sha_after", _MISSING, False),
        ("head_sha_after", "", False),
        ("head_sha_before", "", False),
        ("head_sha_after", "def456", True),
    ],
)
def test_schema_requires_non_empty_head_shas(field: str, value: object, valid: bool) -> None:
    """append_history_entry has always demanded both SHAs as non-empty strings while
    the schema left head_sha_after optional and unconstrained. §4h passes
    history[-1].head_sha_after to safe_push.sh as the expected remote head, and a
    missing one reads as fast-forwardable, re-pushing over a force-push that rewound
    the remote."""
    entry = {**make_history_entry(), "iteration": 1}
    if value is _MISSING:
        del entry[field]
    else:
        entry[field] = value
    errors = _schema_errors(entry)

    assert (not errors) is valid, errors


@pytest.mark.parametrize(
    "record",
    [
        {"file": "src/a.py", "line": 10, "summary": "typo in a comment", "fixed_from": "nit"},
        {"summary": "unused import in an untouched file", "fixed_from": "suggestion"},
    ],
)
def test_schema_admits_fixed_suggestion_and_nit_records(record: dict) -> None:
    """A located and an unlocated fix record must each match exactly one
    addressed[] branch; a oneOf overlap with the promotion branch rejects them."""
    entry = {**make_history_entry(), "iteration": 1, "addressed": [record]}
    errors = _schema_errors(entry)

    assert not errors, errors


def test_append_history_entry_accepts_dry_run_complete_status() -> None:
    updated = append_history_entry(
        state={"status": "running", "iteration": 1, "history": []},
        entry=make_history_entry(),
        status="dry_run_complete",
    )

    assert updated["status"] == "dry_run_complete"


def test_finding_contract_enums_match_state_schema() -> None:
    """finding_contract keeps its own severity and scope tuples; the schema owns the values."""
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    history_item = schema["properties"]["history"]["items"]["properties"]
    finding = history_item["findings"]["items"]["properties"]
    assert set(finding_contract.SEVERITIES) == set(finding["severity"]["enum"])
    assert set(finding_contract.SCOPES) == set(finding["scope"]["enum"])


def test_build_initial_state_persists_dry_run():
    """Resume re-parses invocation options; without a persisted mode a resumed
    dry run defaults back to false and continues into apply/commit/push."""
    kwargs = {
        "owner": "o",
        "repo": "r",
        "max_iterations": 15,
        "started_at": "2026-08-19T00:00:00Z",
        "meta": _META,
    }
    assert build_initial_state(**kwargs, dry_run=True)["dry_run"] is True
    assert build_initial_state(**kwargs)["dry_run"] is False


def _initial_state_and_schema() -> tuple[dict, dict]:
    schema = json.loads((_REPO_ROOT / "templates" / "state.schema.json").read_text())
    state = build_initial_state(
        owner="o",
        repo="r",
        max_iterations=15,
        started_at="2026-08-19T00:00:00Z",
        meta=_META,
    )
    return state, schema


def test_initial_state_matches_state_schema() -> None:
    """the schema leaves additionalProperties open, so a key the writer adds without
    declaring it passes every whole-document validation."""
    state, schema = _initial_state_and_schema()

    assert set(state) - set(schema["properties"]) == set()
    errors = [error.message for error in Draft202012Validator(schema).iter_errors(state)]
    assert not errors, errors


def test_state_schema_accepts_null_knobs() -> None:
    """the terminal metric maps a null knob to its default, so the schema has to allow one."""
    state, schema = _initial_state_and_schema()
    knobs = (
        "pr_scope_mode",
        "max_new_loc",
        "approvers_required",
        "approvers_required_list",
        "suggestion_promotion_threshold",
        "adversary_promotion",
        "adversary_solo_promotion",
        "adversary_panel_visibility",
    )

    document = {**state, **dict.fromkeys(knobs)}
    errors = [error.message for error in Draft202012Validator(schema).iter_errors(document)]
    assert not errors, errors


@pytest.mark.parametrize(("generation", "selected_count"), [("old", "1"), ("replacement", "0")])
def test_stale_history_append_leaves_replacement_unchanged(
    generation,
    selected_count,
    tmp_path,
    monkeypatch,
    capsys,
):
    path = tmp_path / "state.json"
    state = {
        "owner": "o",
        "repo": "r",
        "pr_number": 9,
        "loop_id": "replacement",
        "iteration": 1,
        "history": [make_history_entry(iteration=1)],
    }
    path.write_text(json.dumps(state))
    original = path.read_bytes()
    args = [
        "append-history",
        "--state",
        str(path),
        "--input-json",
        json.dumps({"entry": make_history_entry()}),
    ]
    monkeypatch.setenv("LOOP_IDENTITY", json.dumps(["o", "r", 9, generation]))
    monkeypatch.setenv("LOOP_ITERATION", selected_count)

    assert _main(args) == 15
    assert "selected loop" in capsys.readouterr().err
    assert path.read_bytes() == original

    monkeypatch.setenv("LOOP_IDENTITY", '["o","r",9,"replacement"]')
    monkeypatch.setenv("LOOP_ITERATION", "1")
    assert _main(args) == 0
    assert json.loads(path.read_text())["iteration"] == 2


_REQUIRED_FIX = {
    "file": "src/a.py",
    "line": 10,
    "summary": "typo in a comment",
    "fixed_from": "nit",
}
_PROMOTED_SUGGESTION = {
    "reviewer": "tests",
    "scope": "in_scope",
    "severity": "suggestion",
    "file": "src/a.py",
    "line": 30,
    "summary": "retry loop never stops",
}


def _required_fix_entry(**updates: object) -> dict[str, object]:
    fixed_nit = {**_REQUIRED_FIX, "reviewer": "comments", "scope": "in_scope", "severity": "nit"}
    defaults = {
        "fixed_after_approval": True,
        "ci_status": "success",
        "addressed": [_REQUIRED_FIX],
        "findings": [fixed_nit],
    }
    return make_history_entry(**{**defaults, **updates})


def test_append_marks_an_approved_iteration_that_committed_only_required_fixes() -> None:
    updated = append_history_entry(
        state={"status": "running", "iteration": 0, "history": []}, entry=_required_fix_entry()
    )

    assert updated["history"][0]["fixed_after_approval"] is True


@pytest.mark.parametrize(
    ("updates", "diagnostic"),
    [
        ({"head_sha_after": "abc123"}, "requires a fix commit"),
        ({"ci_status": "failure", "ci_failed_checks": ["build"]}, "CI that passed"),
        ({"addressed": ["local validation skipped: no recognized stack"]}, "fixed_from"),
        (
            {
                "findings": [
                    {
                        "reviewer": "tests",
                        "scope": "in_scope",
                        "severity": "blocker",
                        "summary": "blank input",
                    }
                ]
            },
            "fixed a blocker",
        ),
        (
            {
                "findings": [_PROMOTED_SUGGESTION],
                "addressed": [
                    _REQUIRED_FIX,
                    {
                        **{k: _PROMOTED_SUGGESTION[k] for k in ("file", "line", "summary")},
                        "promoted_by": "adversary",
                        "promoted_from": "suggestion",
                        "source_reviewers": ["tests", "adversary"],
                        "promotion_reason": "adversary_endorsed",
                    },
                ],
            },
            "fixed a blocker",
        ),
    ],
)
def test_append_refuses_the_required_fix_marker_on_other_iterations(updates, diagnostic) -> None:
    state = {"status": "running", "iteration": 0, "history": []}
    with pytest.raises(StateValidationError, match=diagnostic):
        append_history_entry(state=state, entry=_required_fix_entry(**updates))
    assert state == {"status": "running", "iteration": 0, "history": []}
