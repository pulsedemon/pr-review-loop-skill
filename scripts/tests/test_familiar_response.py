"""Tests for scripts/familiar_response.py, which pulls the reply object out of a
Witch familiar report before the existing validators read it."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from familiar_response import last_object

SCRIPT = Path(__file__).resolve().parents[1] / "familiar_response.py"
REVIEW = {"reviewer": "tests", "verdict": "approve", "findings": []}
REVIEW_TEXT = json.dumps(REVIEW)


def test_bare_object():
    assert last_object(REVIEW_TEXT) == REVIEW


def test_prose_before_object():
    assert last_object(f"checking the diff now.\n{REVIEW_TEXT}\n") == REVIEW


def test_fenced_reply():
    assert last_object(f"```json\n{REVIEW_TEXT}\n```\n") == REVIEW
    assert last_object(f"```\n{REVIEW_TEXT}\n```") == REVIEW


def test_prose_and_bullets_before_fenced_reply():
    prose = "reviewed the diff.\n\n- one nit\n- nothing blocking\n\n"
    text = f"{prose}```json\n{json.dumps(REVIEW, indent=2)}\n```\n"
    assert last_object(text) == REVIEW


def test_fenced_reply_before_witch_trailer():
    text = f"```json\n{REVIEW_TEXT}\n```\n\nPermission denied: Bash  x  $ gh pr view\n"
    assert last_object(text) == REVIEW


def test_fenced_example_before_bare_reply():
    example = {"reviewer": "example", "verdict": "comment", "findings": []}
    text = f"the shape is:\n```json\n{json.dumps(example)}\n```\nanswer:\n{REVIEW_TEXT}\n"
    assert last_object(text) == REVIEW


def test_fenced_rejected():
    assert last_object(f"```json\n{REVIEW_TEXT}\n") is None
    assert last_object(f"```json\n{REVIEW_TEXT}\n```\nhope that helps\n") is None
    assert last_object(f"```json\n{REVIEW_TEXT}\nalso this\n```\n") is None
    assert last_object(f"```json\n{REVIEW_TEXT}\n{REVIEW_TEXT}\n```\n") is None
    assert last_object(f"```json\n[{REVIEW_TEXT}]\n```\n") is None


def test_last_of_several():
    final = {"reviewer": "b", "verdict": "comment", "findings": [{"summary": "s"}]}
    text = '{"x": 1}\n\nprogress\n' + json.dumps(final)
    assert last_object(text) == final


def test_trailing_witch_lines():
    denied = f"{REVIEW_TEXT}\nPermission denied: Bash  x  $ gh pr view\n"
    suspended = (
        f"{REVIEW_TEXT}\n\nThis run was suspended for 4m of its 9m, as when the Mac sleeps, "
        "so its elapsed time overstates its work."
    )
    assert last_object(denied) == REVIEW
    assert last_object(suspended) == REVIEW


def test_reply_kept_when_witch_fails_to_deliver_report():
    failed = (
        "\n\nFamiliar reporting failed: Coordination result unknown. Query peers before "
        "doing work. The host did not reply before the deadline.\n"
    )
    assert last_object(REVIEW_TEXT + failed) == REVIEW
    assert last_object(f"```json\n{REVIEW_TEXT}\n```{failed}") == REVIEW


def test_pretty_printed():
    assert last_object("done.\n" + json.dumps(REVIEW, indent=2)) == REVIEW


def test_array_wrapped():
    assert last_object(f"[{REVIEW_TEXT}]") is None
    assert last_object(json.dumps([REVIEW], indent=2)) is None


def test_text_after_object():
    assert last_object(f"{REVIEW_TEXT}\nmore prose") is None


def test_no_object(tmp_path):
    report = tmp_path / "report.md"
    report.write_text("no json here {")
    assert last_object(report.read_text()) is None
    result = subprocess.run([sys.executable, SCRIPT, report], capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stdout == ""


def test_cli_prints_object(tmp_path):
    report = tmp_path / "report.md"
    report.write_text(f"reviewing.\n{json.dumps(REVIEW, indent=2)}\n")
    result = subprocess.run([sys.executable, SCRIPT, report], capture_output=True, text=True)
    assert result.returncode == 0
    assert json.loads(result.stdout) == REVIEW


def test_cli_skips_integer_decode_error_before_final_object(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text('{"line":' + "1" * 641 + "}\n" + REVIEW_TEXT + "\n")
    monkeypatch.setenv("PYTHONINTMAXSTRDIGITS", "640")

    result = subprocess.run([sys.executable, SCRIPT, report], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == REVIEW


def test_cli_reports_integer_decode_error_in_final_object(tmp_path, monkeypatch):
    report = tmp_path / "report.md"
    report.write_text(REVIEW_TEXT + '\n{"line":' + "1" * 641 + "}\n")
    monkeypatch.setenv("PYTHONINTMAXSTRDIGITS", "640")

    result = subprocess.run([sys.executable, SCRIPT, report], capture_output=True, text=True)

    assert result.returncode == 1
    assert result.stdout == ""
    assert str(report) in result.stderr
    assert "641 digits" in result.stderr
