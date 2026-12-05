"""Regression coverage across promotion, gate validation, and panel selection."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pr_loop_state
import promote_findings
import pytest
from check_exit_conditions import main as check_exit
from collect_open_findings import main as collect_findings
from select_panel import select
from validate_gate_output import main as validate_gate_cli

SCRIPTS = Path(__file__).resolve().parents[1]
FINDING = {
    "reviewer": "tests",
    "source_reviewers": ["tests"],
    "severity": "suggestion",
    "scope": "in_scope",
    "file": "src/parser.py",
    "line": 10,
    "summary": "parser cache retains stale tokens",
    "detail": "cache invalidation concern",
}
PROMOTION_KNOBS = {
    "suggestion_promotion_threshold": 2,
    "adversary_promotion": True,
    "adversary_solo_promotion": True,
    "demoted": [],
}


def run_script(name, payload, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
    )


def test_promoted_suggestion_owners_cannot_be_skipped_by_delta_gates():
    promotion = run_script(
        "promote_findings.py",
        {**PROMOTION_KNOBS, "findings": [{**FINDING, "source_reviewers": ["tests", "security"]}]},
    )
    assert promotion.returncode == 0, promotion.stderr
    partitions = json.loads(promotion.stdout)
    panel = ["correctness", "tests", "security"]
    selection = run_script(
        "select_panel.py",
        {
            "panel": panel,
            "iteration": 2,
            "delta_gate": True,
            "delta_gate_min_candidates": 1,
            "prev_history": {
                "findings": partitions["blockers"],
                "addressed": partitions["addressed"],
            },
            "gate_results": [
                {"reviewer": name, "relevant": False, "reason": "unrelated delta"} for name in panel
            ],
        },
    )
    assert selection.returncode == 0, selection.stderr
    output = json.loads(selection.stdout)
    assert output["ran"] == ["tests", "security"]
    assert output["open_blocker_carryover"] == ["tests", "security"]
    assert output["skipped"] == ["correctness"]


def test_unusable_promotion_schema_forces_full_panel(monkeypatch, tmp_path):
    record = {key: FINDING[key] for key in ("file", "line", "summary")} | {
        "promoted_from": "suggestion",
        "promoted_by": "multi-persona",
        "promotion_reason": "multi_source",
        "source_reviewers": ["tests", "security"],
    }
    panel = ["correctness", "tests", "security"]
    payload = {
        "panel": panel,
        "iteration": 2,
        "delta_gate": True,
        "delta_gate_min_candidates": 1,
        "prev_history": {"findings": [FINDING], "addressed": [record]},
        "gate_results": [
            {"reviewer": "correctness", "relevant": False, "reason": "unrelated delta"}
        ],
    }
    assert select(payload)["skipped"] == ["correctness"]

    schema_path = tmp_path / "state.schema.json"
    schema = json.loads(pr_loop_state.STATE_SCHEMA_PATH.read_text())
    del schema["properties"]["history"]["items"]["properties"]["addressed"]["items"]
    schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr(pr_loop_state, "STATE_SCHEMA_PATH", schema_path)
    pr_loop_state._load_state_schema.cache_clear()
    try:
        assert select(payload) == pr_loop_state.full_panel_selection(panel)
    finally:
        pr_loop_state._load_state_schema.cache_clear()


@pytest.mark.parametrize(
    "provenance",
    [
        pytest.param(
            {
                "promoted_by": "multi-persona",
                "promotion_reason": "multi_source",
                "source_reviewers": ["tests", "security"],
            },
            id="multi-source",
        ),
        pytest.param(
            {"promoted_by": "adversary", "source_reviewers": ["adversary"]}, id="no-reason"
        ),
    ],
)
def test_legacy_deferral_replays_but_cannot_be_submitted_as_current(tmp_path, provenance):
    record = {key: FINDING[key] for key in ("file", "line", "summary")} | {
        "promoted_from": "suggestion",
        **provenance,
    }
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "history": [
                    {
                        "iteration": 1,
                        "head_sha_before": "old",
                        "head_sha_after": "new",
                        "findings": [FINDING],
                        "deferred": [record],
                    }
                ]
            }
        )
    )
    history = run_script("pr_loop_state.py", {}, "panel-history", "--state", state_file)
    assert history.returncode == 0, history.stderr
    assert json.loads(history.stdout)["deferred"] == [{"iteration": 1, "entry": record}]

    replayed = run_script("collect_open_findings.py", {"iteration": 2}, "--state", state_file)
    assert replayed.returncode == 0, replayed.stderr
    assert json.loads(replayed.stdout)["suggestions"] == []

    live = run_script(
        "collect_open_findings.py", {"iteration": 2, "deferred": [record]}, "--state", state_file
    )
    assert live.returncode == 2
    assert "expected a failed adversary evidence check" in live.stderr


@pytest.mark.parametrize(
    "schema_case",
    [
        "missing",
        "boolean",
        "empty",
        "optional",
        "empty_reason",
        "unresolved",
        "non_schema_target",
        "property_map",
        "duplicate_anchor",
        "recursion",
    ],
)
def test_gate_result_cannot_skip_a_persona_when_its_schema_is_unusable(
    monkeypatch, tmp_path, capsys, schema_case
):
    payload = {
        "panel": ["tests"],
        "iteration": 2,
        "delta_gate": True,
        "delta_gate_min_candidates": 1,
        "prev_history": {"findings": []},
        "gate_results": [{"reviewer": "tests", "relevant": False, "reason": "docs only"}],
    }
    assert select(payload)["skipped"] == ["tests"]
    schema_path = tmp_path / "schema.json"
    if schema_case != "missing":
        schema = json.loads((SCRIPTS.parent / "reviewers/gate.schema.json").read_text())
        if schema_case == "boolean":
            schema = True
        elif schema_case == "empty":
            schema = {}
        elif schema_case == "optional":
            schema["required"].remove("reason")
        elif schema_case == "empty_reason":
            del schema["properties"]["reason"]["minLength"]
        elif schema_case == "unresolved":
            schema["properties"]["reason"]["$ref"] = "#/$defs/missing"
        elif schema_case == "non_schema_target":
            schema["properties"]["reason"]["$ref"] = "#/required"
        elif schema_case == "property_map":
            schema["properties"]["reason"]["$ref"] = "#/properties"
        elif schema_case == "duplicate_anchor":
            schema["properties"]["reason"]["$ref"] = "#reason"
            schema["$defs"] = {
                "short": {"$anchor": "reason", "minLength": 1},
                "long": {"$anchor": "reason", "minLength": 25},
            }
        else:
            schema["$defs"] = {"deep": json.loads('{"not":' * 260 + "{}" + "}" * 260)}
        schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("validate_gate_output.SCHEMA_PATH", schema_path)
    selected = select(payload)
    assert selected["ran"] == selected["gate_fail_open"] == ["tests"]
    assert selected["skipped"] == []
    diagnostics = {
        "unresolved": "cannot resolve response schema",
        "non_schema_target": "unresolved schema reference",
        "property_map": "unresolved schema reference",
        "duplicate_anchor": "duplicate schema anchor",
        "recursion": "recursion",
    }
    if schema_case in diagnostics:
        monkeypatch.setattr(sys, "argv", ["validate_gate_output.py"])
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload["gate_results"][0])))
        assert validate_gate_cli() == 2
        output = capsys.readouterr()
        assert output.out == ""
        assert diagnostics[schema_case] in output.err


def test_gate_references_resolve_relative_to_the_indexed_root(monkeypatch, tmp_path):
    schema = json.loads((SCRIPTS.parent / "reviewers/gate.schema.json").read_text())
    schema["$id"] = "nested/gate.json"
    schema["properties"]["reason"]["$ref"] = "reason.json"
    schema["$defs"] = {"reason": {"$id": "reason.json", "type": "string", "minLength": 1}}
    schema_path = tmp_path / "gate.json"
    schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr("validate_gate_output.SCHEMA_PATH", schema_path)
    payload = {
        "panel": ["tests"],
        "iteration": 2,
        "delta_gate": True,
        "delta_gate_min_candidates": 1,
        "prev_history": {"findings": []},
        "gate_results": [{"reviewer": "tests", "relevant": False, "reason": "docs only"}],
    }
    assert select(payload)["skipped"] == ["tests"]


def test_adversary_merge_preserves_distinct_findings_without_files():
    panel = {**FINDING, "scope": "out_of_scope", "summary": "cover empty input in parser"}
    del panel["file"]
    adversary = {
        **panel,
        "reviewer": "adversary",
        "source_reviewers": ["adversary"],
        "summary": "cover empty input in validator",
    }
    proc = run_script(
        "promote_findings.py",
        {**PROMOTION_KNOBS, "panel_findings": [panel], "adversary_findings": [adversary]},
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["deferred"] == [
        "`?:10`: cover empty input in parser",
        "`?:10`: cover empty input in validator",
    ]


def test_unlocated_adversary_findings_skip_pair_comparisons(monkeypatch):
    unlocated = [dict(FINDING, scope="out_of_scope", line=line) for line in range(3)]
    for finding in unlocated:
        del finding["file"]
    checks = []
    has_location = promote_findings.has_location

    def track_location(finding):
        checks.append(finding)
        return has_location(finding)

    monkeypatch.setattr(promote_findings, "has_location", track_location)
    assert promote_findings._merge_adversary([], unlocated) == unlocated
    assert checks == unlocated


def test_promotion_does_not_count_or_hide_a_same_location_nit(tmp_path):
    suggestion = {**FINDING, "source_reviewers": ["tests", "security"]}
    nit = {**FINDING, "severity": "nit"}
    promoted = run_script("promote_findings.py", {**PROMOTION_KNOBS, "findings": [suggestion, nit]})
    assert promoted.returncode == 0, promoted.stderr
    partitions = json.loads(promoted.stdout)
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "iteration": 1,
                "max_iterations": 15,
                "history": [
                    {
                        "iteration": 1,
                        "findings": [suggestion, nit],
                        "addressed": partitions["addressed"],
                    }
                ],
            }
        )
    )
    exit_check = run_script(
        "check_exit_conditions.py", {"blockers": partitions["blockers"]}, "--state", state_file
    )
    assert exit_check.returncode == 0, exit_check.stderr
    assert json.loads(exit_check.stdout)["terminal_status"] == "NO_PROGRESS"
    summary = run_script("collect_open_findings.py", {"iteration": 2}, "--state", state_file)
    assert summary.returncode == 0, summary.stderr
    assert [item["summary"] for item in json.loads(summary.stdout)["nits"]] == [nit["summary"]]


@pytest.mark.parametrize(
    "missing_rule",
    [
        None,
        "findings",
        "addressed",
        True,
        False,
        "findings_items",
        "addressed_items",
        "deferred_items",
        "empty_findings_items",
        "empty_deferred_items",
        "partial_findings",
        "promotion_without_summary",
        "promotion_without_sources",
        "positional_deferral",
    ],
)
def test_schema_failures_cannot_look_like_successful_history_checks(
    monkeypatch, tmp_path, capsys, missing_rule
):
    blocker = {**FINDING, "severity": "blocker"}
    fixed = {
        "file": FINDING["file"],
        "line": FINDING["line"],
        "summary": FINDING["summary"],
        "fixed_from": "suggestion",
    }
    deferral = {key: FINDING[key] for key in ("file", "line", "summary")} | {
        "promoted_from": "suggestion",
        "promoted_by": "adversary",
        "source_reviewers": ["adversary"],
        "promotion_reason": "evidence_verification_failed",
    }
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "iteration": 1,
                "max_iterations": 15,
                "history": [
                    {
                        "iteration": 1,
                        "findings": [FINDING, blocker],
                        "ci_status": "failure",
                        "ci_failed_checks": ["build"],
                        "addressed": [fixed],
                        "deferred": [deferral],
                    }
                ],
            }
        )
    )
    schema_path = tmp_path / "state.schema.json"
    if missing_rule is not None:
        schema = json.loads(pr_loop_state.STATE_SCHEMA_PATH.read_text())
        history_properties = schema["properties"]["history"]["items"]["properties"]
        if isinstance(missing_rule, bool):
            history_properties["findings"]["items"] = missing_rule
        elif missing_rule.startswith("empty_"):
            field = missing_rule.removeprefix("empty_").removesuffix("_items")
            history_properties[field]["items"] = {}
        elif missing_rule == "partial_findings":
            history_properties["findings"]["items"] = {"type": "object", "required": ["summary"]}
        elif missing_rule in {"promotion_without_summary", "promotion_without_sources"}:
            required = schema["$defs"]["promotion_provenance"]["required"]
            required.remove(
                "summary" if missing_rule == "promotion_without_summary" else "source_reviewers"
            )
        elif missing_rule == "positional_deferral":
            history_properties["deferred"]["prefixItems"] = [{}]
        elif missing_rule.endswith("_items"):
            del history_properties[missing_rule.removesuffix("_items")]["items"]
        else:
            del history_properties[missing_rule]
        schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr(pr_loop_state, "STATE_SCHEMA_PATH", schema_path)
    pr_loop_state._load_state_schema.cache_clear()
    try:
        args = ["--state", str(state_file)]
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"iteration":2}'))
        assert collect_findings(args) == 2
        output = capsys.readouterr()
        assert not output.out and "state.schema.json" in output.err
        if missing_rule in {"deferred_items", "empty_deferred_items", "positional_deferral"}:
            state_file.write_text(json.dumps({"history": []}))
            monkeypatch.setattr(
                sys, "stdin", io.StringIO(json.dumps({"iteration": 2, "deferred": [deferral]}))
            )
            assert collect_findings(args) == 2
        else:
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"blockers": [blocker]})))
            assert check_exit(args) == 2
        output = capsys.readouterr()
        assert not output.out and "state.schema.json" in output.err
        if missing_rule is None:
            monkeypatch.setattr(sys, "stdin", io.StringIO('{"ci_failed_checks":["build"]}'))
            assert check_exit(args) == 0
            output = capsys.readouterr()
            assert json.loads(output.out)["terminal_status"] == "CI_STUCK"
            assert output.err == ""
        with pytest.raises(pr_loop_state.StateSchemaError):
            pr_loop_state.append_history_entry(
                state={"iteration": 0, "history": []},
                entry={
                    "head_sha_before": "head",
                    "head_sha_after": "head",
                    "ci_status": "skipped",
                    "panel_selection": pr_loop_state.full_panel_selection(["tests"]),
                    "findings": [FINDING],
                    "addressed": [fixed],
                    "deferred": [deferral],
                },
            )
    finally:
        pr_loop_state._load_state_schema.cache_clear()


@pytest.mark.parametrize("panel_scope", ["in_scope", "out_of_scope"])
def test_scope_disagreement_preserves_deferral_and_actionable_finding(panel_scope):
    adversary_scope = "out_of_scope" if panel_scope == "in_scope" else "in_scope"
    result = run_script(
        "promote_findings.py",
        {
            **PROMOTION_KNOBS,
            "panel_findings": [{**FINDING, "scope": panel_scope}],
            "adversary_findings": [
                {
                    **FINDING,
                    "reviewer": "adversary",
                    "source_reviewers": ["adversary"],
                    "severity": "blocker",
                    "scope": adversary_scope,
                }
            ],
        },
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert len(output["deferred"]) == 1
    if panel_scope == "in_scope":
        assert output["blockers"] == []
        assert output["suggestions"] == [FINDING]
    else:
        assert output["suggestions"] == []
        assert len(output["blockers"]) == 1
        assert output["blockers"][0]["source_reviewers"] == ["adversary"]


def test_wrong_identity_gate_cannot_replace_a_missing_gate():
    gate = {"reviewer": "security", "relevant": False, "reason": "no relevant changes"}
    validation = run_script("validate_gate_output.py", gate, "--reviewer", "correctness")
    assert validation.returncode == 2
    assert "expected reviewer 'correctness'" in validation.stderr
    selection = run_script(
        "select_panel.py",
        {
            "panel": ["correctness", "security"],
            "iteration": 2,
            "delta_gate": True,
            "delta_gate_min_candidates": 1,
            "prev_history": {"findings": []},
            "gate_results": [gate] if validation.returncode == 0 else [],
        },
    )
    assert selection.returncode == 0, selection.stderr
    output = json.loads(selection.stdout)
    assert output["ran"] == ["correctness", "security"]
    assert output["gate_fail_open"] == ["correctness", "security"]
    assert output["skipped"] == []


def test_matching_dispatched_gate_identity_passes():
    gate = {"reviewer": "security", "relevant": False, "reason": "no relevant changes"}
    result = run_script("validate_gate_output.py", gate, "--reviewer", "security")
    assert result.returncode == 0, result.stderr
