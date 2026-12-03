"""Tests for pr_loop_state.panel_history, the §4b panel's `loop_history` input."""

from __future__ import annotations

import json

from pr_loop_state import _main, panel_history  # type: ignore[import-not-found]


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
                demoted=[_demotion("b.py", 9, "missing retry", "error_handling", "not_a_problem")],
            ),
        ]
    }

    demoted = panel_history(state)["demoted"]

    assert [(d["iteration"], d["file"], d.get("note")) for d in demoted] == [
        (1, "a.py", "caller validates"),
        (2, "b.py", None),
    ]


def test_settled_severity_comes_from_the_matching_suggestion_or_nit() -> None:
    reworded = _finding("nit", "f.py", 40, "consider splitting", reviewer="readability")
    unmatched = _demotion("g.py", 7, "too long", "readability", "synthesis_demoted")
    state = {
        "history": [
            _entry(
                1,
                findings=[reworded],
                demoted=[
                    _demotion(
                        "f.py", 40, "function is 299 lines", "readability", "synthesis_demoted"
                    ),
                    unmatched,
                ],
            )
        ]
    }

    demoted = panel_history(state)["demoted"]

    assert demoted[0]["severity"] == "nit"
    assert "severity" not in demoted[1]


def test_settled_severity_ignores_blockers_and_ambiguous_matches() -> None:
    merged_blocker = _finding("blocker", "m.py", 5, "endorsed", reviewer="tests")
    twins = [
        _finding("suggestion", "t.py", 2, "first", reviewer="tests"),
        _finding("nit", "t.py", 2, "second", reviewer="tests"),
    ]
    state = {
        "history": [
            _entry(
                1,
                findings=[merged_blocker, *twins],
                demoted=[
                    _demotion("m.py", 5, "endorsed", "tests", "synthesis_demoted"),
                    _demotion("t.py", 2, "twin", "tests", "synthesis_demoted"),
                ],
            )
        ]
    }

    demoted = panel_history(state)["demoted"]

    assert ["severity" in d for d in demoted] == [False, False]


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


def test_fixed_includes_promoted_suggestions_even_when_also_demoted() -> None:
    promoted = _finding(
        "suggestion", "h.py", 5, "duplicate id set", source_reviewers=["yagni", "adversary"]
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
                findings=[promoted],
                demoted=[_demotion("h.py", 5, "duplicate id set", "yagni", "synthesis_demoted")],
                addressed=[promotion, {"summary": "fixed typo", "fixed_from": "nit"}],
            )
        ]
    }

    fixed = panel_history(state)["fixed"]

    assert [(f["summary"], f.get("reviewers")) for f in fixed] == [
        ("duplicate id set", ["adversary", "yagni"]),
        ("fixed typo", None),
    ]


def test_plain_addressed_strings_and_deferred_entries_pass_through_verbatim() -> None:
    failed_evidence = {"summary": "unverified", "promotion_reason": "evidence_verification_failed"}
    state = {
        "history": [
            _entry(
                2,
                addressed=["declined: no reentry, jsdoc added"],
                deferred=["`z.py:3`: second instance", failed_evidence],
            )
        ]
    }

    history = panel_history(state)

    assert history["notes"] == [{"iteration": 2, "note": "declined: no reentry, jsdoc added"}]
    assert history["deferred"] == [
        {"iteration": 2, "entry": "`z.py:3`: second instance"},
        {"iteration": 2, "entry": failed_evidence},
    ]


def test_empty_history_yields_empty_lists() -> None:
    assert panel_history({"history": []}) == {
        "demoted": [],
        "fixed": [],
        "notes": [],
        "deferred": [],
    }


def test_main_panel_history_reports_malformed_history(tmp_path, capsys) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"history": [{"iteration": 1, "demoted": ["x"]}]}))

    assert _main(["panel-history", "--state", str(state_path)]) == 2
    assert "history[1].demoted entries must be objects" in capsys.readouterr().err
