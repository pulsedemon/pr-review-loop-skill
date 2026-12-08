"""CLI diagnostics for valid JSON numbers that exceed Python's decoder limit."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
NUMBER = "oversized integer"
FINDING = {
    "file": "x.py",
    "line": NUMBER,
    "summary": "a finding",
    "detail": "details",
    "scope": "in_scope",
    "severity": "suggestion",
}
REPORT = {"reviewer": "tests", "verdict": "comment", "findings": [FINDING]}
SCOPE_ARGS = (
    "--new-loc-total",
    "1",
    "--per-file-json",
    '[{"path":"x.py","added":1,"deleted":0}]',
    "--excluded-paths-json",
    "[]",
)


def _encode(payload):
    return json.dumps(payload).replace(json.dumps(NUMBER), "1" * 641)


@pytest.mark.parametrize(
    ("script", "args", "payload", "exit_code", "diagnostic"),
    [
        (
            "select_panel",
            (),
            {
                "panel": ["tests"],
                "iteration": NUMBER,
                "delta_gate": True,
                "delta_gate_min_candidates": 4,
            },
            2,
            "stdin is not valid JSON",
        ),
        (
            "select_panel",
            ("--sweep",),
            {"panel": ["tests"], "reviewers_completed": [NUMBER], "reviewer_errors": []},
            2,
            "stdin is not valid JSON",
        ),
        (
            "check_exit_conditions",
            ("--state", "STATE_FILE"),
            {"phase": "edit", "iteration": NUMBER},
            2,
            "stdin is not valid JSON",
        ),
        (
            "collect_open_findings",
            ("--state", "STATE_FILE"),
            {"iteration": NUMBER, "suggestions": [], "nits": []},
            2,
            "stdin is not valid JSON",
        ),
        ("flag_shallow_reviews", (), [REPORT], 2, "stdin is not valid JSON"),
        ("match_findings", ("-", "FINDING_FILE"), FINDING, 2, "cannot read input"),
        (
            "promote_findings",
            (),
            {
                "findings": [],
                "suggestion_promotion_threshold": NUMBER,
                "adversary_promotion": False,
                "adversary_solo_promotion": False,
                "demoted": [],
            },
            2,
            "invalid JSON on stdin",
        ),
        (
            "validate_reviewer_output",
            ("--reviewer", "tests"),
            REPORT,
            1,
            "invalid JSON or unreadable input",
        ),
        (
            "validate_pr_scope_output",
            SCOPE_ARGS,
            {
                "verdict": "request_split",
                "summary": "split",
                "splits": [
                    {
                        "name": "one",
                        "rationale": "one file",
                        "files": ["x.py"],
                        "estimated_new_loc": NUMBER,
                        "depends_on": [],
                    }
                ],
                "remaining_in_original": [],
            },
            2,
            "validate_pr_scope_output:",
        ),
        (
            "validate_pr_scope_output",
            (
                *SCOPE_ARGS[:3],
                _encode([{"path": "x.py", "added": NUMBER, "deleted": 0}]),
                *SCOPE_ARGS[4:],
            ),
            {"verdict": "atomic", "summary": "one file"},
            2,
            "failed to parse per-file JSON",
        ),
    ],
)
def test_cli_reports_integer_decode_limit(
    script, args, payload, exit_code, diagnostic, tmp_path, monkeypatch
):
    state = tmp_path / "state.json"
    state.write_text('{"status":"running","iteration":0,"max_iterations":2,"history":[]}')
    finding = tmp_path / "finding.json"
    finding.write_text(json.dumps({**FINDING, "line": 1}))
    paths = {"STATE_FILE": str(state), "FINDING_FILE": str(finding)}
    monkeypatch.setenv("PYTHONINTMAXSTRDIGITS", "640")

    result = subprocess.run(
        [sys.executable, SCRIPTS / f"{script}.py", *(paths.get(arg, arg) for arg in args)],
        input=_encode(payload),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == exit_code, result.stderr
    assert diagnostic in result.stderr
    assert "641 digits" in result.stderr
    assert "Traceback" not in result.stderr
