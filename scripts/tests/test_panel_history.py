"""Tests for pr_loop_state.panel_history, the §4b panel's `loop_history` input."""

from __future__ import annotations

import json

import pytest
from pr_loop_state import (  # type: ignore[import-not-found]
    StateValidationError,
    _main,
    panel_history,
)

FAILED_EVIDENCE = {
    "file": "a.py",
    "line": 1,
    "summary": "unverified",
    "promoted_by": "adversary",
    "promoted_from": "suggestion",
    "source_reviewers": ["adversary"],
    "promotion_reason": "evidence_verification_failed",
}


def _finding(severity: str, file: str, line: int, summary: str, **extra) -> dict:
    return {
        "reviewer": extra.pop("reviewer", "correctness"),
        "severity": severity,
        "scope": extra.pop("scope", "in_scope"),
        "file": file,
        "line": line,
        "summary": summary,
        **extra,
    }


def _entry(iteration: int, *, committed: bool = True, **fields) -> dict:
    return {
        "iteration": iteration,
        "head_sha_before": f"sha{iteration - 1}",
        "head_sha_after": f"sha{iteration}" if committed else f"sha{iteration - 1}",
        "findings": [],
        **fields,
    }


def _demotion(file: str, line: int, summary: str, reviewer: str, reason: str, **extra) -> dict:
    return {
        "file": file,
        "line": line,
        "summary": summary,
        "reviewer": reviewer,
        "reason": reason,
        **extra,
    }


def test_demotions_from_every_earlier_iteration_keep_iteration_and_note() -> None:
    state = {
        "history": [
            _entry(
                1,
                demoted=[
                    _demotion(
                        "a.py",
                        3,
                        "unchecked input",
                        "security",
                        "not_a_problem",
                        note="caller validates",
                    )
                ],
            ),
            _entry(
                2,
                demoted=[_demotion("b.py", 9, "too long", "readability", "synthesis_demoted")],
            ),
        ]
    }

    demoted = panel_history(state)["demoted"]

    assert demoted == [
        {
            "iteration": 1,
            "file": "a.py",
            "line": 3,
            "summary": "unchecked input",
            "reviewer": "security",
            "reason": "not_a_problem",
            "note": "caller validates",
        },
        {
            "iteration": 2,
            "file": "b.py",
            "line": 9,
            "summary": "too long",
            "reviewer": "readability",
            "reason": "synthesis_demoted",
        },
    ]


def test_fixed_holds_in_scope_blockers_from_committed_iterations_only() -> None:
    fixed_blocker = _finding(
        "blocker", "q.py", 10, "reentry", detail="nested call", suggested_fix="guard"
    )
    state = {
        "history": [
            _entry(
                1,
                findings=[
                    fixed_blocker,
                    _finding("blocker", "z.py", 3, "second instance", scope="out_of_scope"),
                    _finding("suggestion", "s.py", 1, "rename"),
                    _finding("nit", "n.py", 1, "typo"),
                ],
            ),
            _entry(2, committed=False, findings=[_finding("blocker", "w.py", 1, "no commit")]),
            _entry(3, tests_regressed=True, findings=[_finding("blocker", "r.py", 1, "reverted")]),
        ]
    }

    fixed = panel_history(state)["fixed"]

    assert fixed == [
        {
            "iteration": 1,
            "commit": "sha1",
            "file": "q.py",
            "line": 10,
            "summary": "reentry",
            "reviewers": ["correctness"],
            "detail": "nested call",
            "suggested_fix": "guard",
        }
    ]


@pytest.mark.parametrize(
    ("finding_owners", "expected_reviewers"),
    [
        ({"reviewer": "yagni"}, ["adversary", "yagni"]),
        ({"source_reviewers": ["tests", "yagni"]}, ["adversary", "tests", "yagni"]),
    ],
)
def test_fixed_includes_promoted_suggestions_even_when_also_demoted(
    finding_owners, expected_reviewers
) -> None:
    promoted = _finding(
        "suggestion",
        "h.py",
        5,
        "duplicate id set",
        detail="rows already hold the ids",
        suggested_fix="reuse the row ids",
        **finding_owners,
    )
    neighbour = _finding("nit", "h.py", 5, "duplicate id set", detail="separate nit")
    deferred_twin = _finding(
        "suggestion", "h.py", 5, "duplicate id set", scope="out_of_scope", detail="other scope"
    )
    promotion = {
        "file": "h.py",
        "line": 5,
        "summary": "duplicate id set",
        "promoted_from": "suggestion",
        "promoted_by": "adversary",
        "promotion_reason": "adversary_endorsed",
        "source_reviewers": ["yagni", "adversary"],
    }
    state = {
        "history": [
            _entry(
                1,
                findings=[neighbour, deferred_twin, promoted],
                demoted=[_demotion("h.py", 5, "duplicate id set", "yagni", "synthesis_demoted")],
                addressed=[promotion, {"summary": "fixed typo", "fixed_from": "nit"}],
            )
        ]
    }

    fixed = panel_history(state)["fixed"]

    assert [
        (f["summary"], f.get("reviewers"), f.get("detail"), f.get("suggested_fix")) for f in fixed
    ] == [
        ("duplicate id set", expected_reviewers, "rows already hold the ids", "reuse the row ids"),
        ("fixed typo", None, None, None),
    ]


def test_required_fix_takes_rationale_only_from_a_unique_matching_finding() -> None:
    fixed_nit = _finding(
        "nit", "n.py", 2, "typo in log", detail="says recieve", reviewer="comments"
    )
    # same summary at another line: matching must use the location too
    other_line = _finding("nit", "n.py", 9, "typo in log", detail="says adress", reviewer="tests")
    in_scope = _finding("suggestion", "s.py", 4, "rename flag", detail="in scope")
    out_of_scope = _finding(
        "suggestion", "s.py", 4, "rename flag", detail="out of scope", scope="out_of_scope"
    )
    state = {
        "history": [
            _entry(
                1,
                findings=[fixed_nit, other_line, in_scope, out_of_scope],
                addressed=[
                    {"file": "n.py", "line": 2, "summary": "typo in log", "fixed_from": "nit"},
                    {
                        "file": "s.py",
                        "line": 4,
                        "summary": "rename flag",
                        "fixed_from": "suggestion",
                    },
                ],
            )
        ]
    }

    fixed = panel_history(state)["fixed"]

    assert [(f["summary"], f.get("detail"), f.get("reviewers")) for f in fixed] == [
        ("typo in log", "says recieve", ["comments"]),
        ("rename flag", None, None),
    ]


def test_an_iteration_without_a_commit_still_passes_its_decisions_through() -> None:
    demotion = _demotion("a.py", 3, "unchecked input", "security", "not_a_problem")
    state = {
        "history": [
            _entry(
                2,
                committed=False,
                addressed=["declined: no reentry, jsdoc added"],
                deferred=["`z.py:3`: second instance", FAILED_EVIDENCE],
                demoted=[demotion],
            )
        ]
    }

    history = panel_history(state)

    assert history["notes"] == [{"iteration": 2, "note": "declined: no reentry, jsdoc added"}]
    assert history["deferred"] == [
        {"iteration": 2, "entry": "`z.py:3`: second instance"},
        {"iteration": 2, "entry": FAILED_EVIDENCE},
    ]
    assert history["demoted"] == [{"iteration": 2, **demotion}]


def test_legacy_failed_evidence_in_addressed_remains_deferred() -> None:
    record = FAILED_EVIDENCE
    history = panel_history({"history": [_entry(1, addressed=[record, "declined: old"])]})

    assert history["fixed"] == []
    assert history["deferred"] == [{"iteration": 1, "entry": record}]
    assert history["notes"] == [{"iteration": 1, "note": "declined: old"}]


def test_empty_history_yields_empty_lists() -> None:
    assert panel_history({"history": []}) == {
        "demoted": [],
        "fixed": [],
        "notes": [],
        "deferred": [],
    }


def test_panel_history_omits_generic_ci_log_detail(tmp_path, capsys) -> None:
    ci = {
        "reviewer": "ci",
        "severity": "blocker",
        "scope": "in_scope",
        "summary": "unit failed",
        "detail": "CI_HISTORY_MARKER",
    }
    sonar = _finding("blocker", "a.py", 2, "unused local", reviewer="ci/sonar", detail="rule S1481")
    ordinary = _finding("blocker", "b.py", 3, "lost write", detail="write raced with flush")
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"history": [_entry(1, findings=[ci, sonar, ordinary])]}))

    assert _main(["panel-history", "--state", str(state_path)]) == 0
    output = capsys.readouterr().out
    assert "CI_HISTORY_MARKER" not in output
    ci_item, sonar_item, ordinary_item = json.loads(output)["fixed"]
    assert ci_item == {
        "iteration": 1,
        "commit": "sha1",
        "summary": "unit failed",
        "reviewers": ["ci"],
    }
    assert sonar_item["detail"] == "rule S1481"
    assert ordinary_item["detail"] == "write raced with flush"


def test_main_panel_history_prints_the_history_as_json(tmp_path, capsys) -> None:
    demotion = _demotion("a.py", 3, "unchecked input", "security", "not_a_problem")
    state = {
        "history": [
            _entry(1, findings=[_finding("blocker", "q.py", 10, "reentry")], demoted=[demotion])
        ]
    }
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))

    assert _main(["panel-history", "--state", str(state_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "demoted": [{"iteration": 1, **demotion}],
        "fixed": [
            {
                "iteration": 1,
                "commit": "sha1",
                "file": "q.py",
                "line": 10,
                "summary": "reentry",
                "reviewers": ["correctness"],
            }
        ],
        "notes": [],
        "deferred": [],
    }


def _stored(**entry) -> dict:
    return {"history": [{"iteration": 1, "findings": [], **entry}]}


@pytest.mark.parametrize(
    ("state", "message"),
    [
        (_stored(demoted=["x"]), "history[1].demoted[0]: 'x' is not of type 'object'"),
        (
            _stored(
                demoted=[{**_demotion("a.py", 3, "s", "security", "not_a_problem"), "iteration": 9}]
            ),
            "history[1].demoted[0]: Additional properties are not allowed ('iteration'",
        ),
        ({"history": None}, "'history' must be a list"),
        ({}, "'history' must be a list"),
        ({"history": [{**_entry(1), "iteration": None}]}, "history entry iteration"),
        ({"history": [None]}, "'history' entries must be objects"),
        (_stored(head_sha_after="b"), "head_sha_before must be a non-empty string"),
        (_stored(head_sha_before="a"), "head_sha_after must be a non-empty string"),
        (
            {"history": [_entry(1, findings=[{"severity": "blocker", "scope": "in_scope"}])]},
            "history[1].findings[0]: summary",
        ),
        (_stored(findings=None), "history[1].findings must be a list"),
        (_stored(findings=[None]), "history[1].findings[0]: expected an object"),
        (_stored(addressed=[None]), "history[1].addressed[0]"),
        (_stored(addressed=None), "history[1].addressed must be a list"),
        (_stored(deferred=None), "history[1].deferred: None is not of type 'array'"),
        (
            {
                "history": [
                    _entry(
                        2,
                        committed=False,
                        deferred=[
                            {"summary": "x", "promotion_reason": "evidence_verification_failed"}
                        ],
                    )
                ]
            },
            "history[2].deferred[0]: {'summary': 'x',",
        ),
    ],
)
def test_main_panel_history_reports_malformed_history(
    tmp_path, capsys, state: dict, message: str
) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))

    assert _main(["panel-history", "--state", str(state_path)]) == 2
    captured = capsys.readouterr()
    assert message in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("entry_flags", [{}, {"committed": False}, {"tests_regressed": True}])
def test_missing_scope_reports_index_before_filtering(tmp_path, capsys, entry_flags):
    valid = _finding("blocker", "a", 1, "first")
    malformed = _finding("blocker", "b", 2, "second")
    del malformed["scope"]
    state = {"history": [_entry(3, findings=[valid, malformed], **entry_flags)]}
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state))

    assert _main(["panel-history", "--state", str(path)]) == 2
    captured = capsys.readouterr()
    assert "history[3].findings[1]: missing or invalid scope" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize(
    "field,value",
    [
        ("line", None),
        ("line", False),
        ("line", 1.5),
        ("file", None),
        ("source_reviewers", "tests"),
        ("source_reviewers", [[]]),
        ("source_reviewers", [" "]),
        ("reviewer", None),
        ("reviewer", ""),
    ],
)
def test_invalid_classification_field_is_identified(field, value):
    finding = _finding("blocker", "a", 1, "first", reviewer="tests")
    finding[field] = value
    with pytest.raises(StateValidationError, match=rf"findings\[0\].*{field}"):
        panel_history({"history": [_entry(1, findings=[finding])]})


def test_source_only_owner_and_integral_number_survive_history():
    finding = {
        "severity": "blocker",
        "scope": "in_scope",
        "summary": "first",
        "line": 1.0,
        "source_reviewers": ["tests"],
    }
    assert panel_history({"history": [_entry(1, findings=[finding])]})["fixed"] == [
        {"iteration": 1, "commit": "sha1", "summary": "first", "line": 1, "reviewers": ["tests"]}
    ]
