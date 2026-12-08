"""required reviews must complete before the public completion gate can approve."""

import copy
import io
import json
import os
import subprocess

import pytest
import validate_reviewer_output
from check_exit_conditions import _review_completion_reason, decide, main
from completion_fixtures import completion_request, state_reviewed_by
from pr_loop_state import APPROVER_LIST


def reviewed_state():
    return state_reviewed_by(("tests", "security"))


def test_complete_required_subset_can_finish():
    result = decide(completion_request(), reviewed_state())
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


@pytest.mark.parametrize("observed", [None, {"branch": "main..next", "sha": "1" * 40}])
def test_completion_rejects_malformed_observed_base(observed, tmp_path, monkeypatch, capsys):
    state = reviewed_state()
    state["history"][-1]["review_base"] = {"branch": "main", "sha": "1" * 40}
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))
    request = {**completion_request(), "remote_base": observed}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert main(["--state", str(state_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "remote_base" in captured.err


def _git(repo, *args, input=None):
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.test",
    }
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input,
        env={**os.environ, **env},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo, parent, files):
    rows = "".join(
        f"100644 blob {_git(repo, 'hash-object', '-w', '--stdin', input=text)}\t{name}\n"
        for name, text in files.items()
    )
    parents = ["-p", parent] if parent else []
    return _git(repo, "commit-tree", _git(repo, "mktree", input=rows), *parents, "-m", "c")


@pytest.fixture
def base_repo(tmp_path, monkeypatch):
    """a checkout whose origin holds `main` at `reviewed`; the head descends from it."""
    origin = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "remote", "add", "origin", str(origin))
    reviewed = _commit(repo, None, {"f": "base"})
    head = _commit(repo, reviewed, {"f": "head"})
    _git(repo, "push", "-q", "origin", f"{reviewed}:refs/heads/main")
    monkeypatch.chdir(repo)

    def build(tip, branch="main"):
        state = state_reviewed_by(("tests", "security"))
        state["history"][-1].update(
            head_sha_before=head,
            head_sha_after=head,
            review_base={"branch": "main", "sha": reviewed},
        )
        request = {
            **completion_request(),
            "current_head": head,
            "remote_head": head,
            "remote_base": {"branch": branch, "sha": tip},
        }
        return request, state

    def completion(tip, branch="main"):
        return decide(*build(tip, branch))

    def land(parent, files):
        tip = _commit(repo, parent, files)
        _git(repo, "push", "-q", "-f", "origin", f"{tip}:refs/heads/main")
        return tip

    return completion, land, reviewed, repo, build


def test_completion_continues_after_the_base_fast_forwards(base_repo):
    completion, land, reviewed, *_ = base_repo
    result = completion(land(reviewed, {"f": "base", "extra": "x"}))
    assert result["terminal_status"] is None


def test_completion_flags_a_fast_forward_that_conflicts_with_the_head(base_repo):
    completion, land, reviewed, *_ = base_repo
    result = completion(land(reviewed, {"f": "upstream"}))
    assert result["terminal_status"] == "EXTERNAL_PUSH" and result["base_changed"] is True


def test_completion_flags_a_rewritten_base(base_repo):
    completion, land, *_ = base_repo
    result = completion(land(None, {"f": "rewritten"}))
    assert result["terminal_status"] == "EXTERNAL_PUSH" and result["base_changed"] is True


def test_completion_flags_a_retargeted_base(base_repo):
    completion, _, reviewed, *_ = base_repo
    result = completion(reviewed, branch="release")
    assert result["terminal_status"] == "EXTERNAL_PUSH" and result["base_changed"] is True


def test_completion_exits_nonzero_when_the_base_fetch_fails(
    base_repo, tmp_path, monkeypatch, capsys
):
    _, land, reviewed, repo, build = base_repo
    tip = land(reviewed, {"f": "base", "extra": "x"})
    _git(repo, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    request, state = build(tip)
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert main(["--state", str(state_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "cannot verify PR base" in captured.err


def test_completion_distinguishes_base_branch_names_with_unicode_whitespace():
    state = reviewed_state()
    state["history"][-1]["review_base"] = {"branch": "main", "sha": "1" * 40}
    request = {**completion_request(), "remote_base": {"branch": "main\u00a0", "sha": "1" * 40}}
    result = decide(request, state)
    assert result["terminal_status"] == "EXTERNAL_PUSH" and result["base_changed"] is True


@pytest.mark.parametrize(
    ("present", "review_comments"),
    [
        pytest.param(False, None, id="missing"),
        pytest.param(True, None, id="null"),
        pytest.param(True, {}, id="nonlist"),
        pytest.param(True, ["not-a-comment"], id="scalar-row"),
        pytest.param(True, [{"id": "review-1"}], id="row-missing-body"),
    ],
)
def test_public_completion_rejects_malformed_review_comment_collection(present, review_comments):
    request = completion_request()
    if present:
        request["comments"]["review_comments"] = review_comments
    else:
        del request["comments"]["review_comments"]

    result = decide(request, reviewed_state())

    assert result["terminal_status"] == "REVIEW_INCOMPLETE"
    assert result["reason"] == "incomplete comment content"


@pytest.mark.parametrize("receipt", [None, [], ["tests"], ["tests", "tests"]])
def test_missing_or_duplicate_receipts_cannot_replace_a_required_review(receipt):
    state = reviewed_state()
    if receipt is None:
        del state["history"][0]["reviewers_completed"]
    else:
        state["history"][0]["reviewers_completed"] = receipt
    assert _review_completion_reason(state) == "required panel reviews did not complete"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"iteration": 0}, "missing current review record"),
        ({"head_sha_after": "edited-head"}, "current head requires review"),
        (
            {"reviewer_errors": [{"reviewer": "tests", "error": "invalid JSON"}]},
            "required panel review failed",
        ),
        ({"adversary_error": "offline"}, "final adversary review failed"),
        ({"adversary": None}, "missing or invalid final adversary response"),
        ({"adversary_shallow_giveup": True}, "final adversary review did not complete"),
        ({"adversary_shallow_giveup": None}, "final adversary review did not complete"),
    ],
)
def test_stale_or_failed_reviews_cannot_finish(change, reason):
    state = reviewed_state()
    if "adversary_error" in change:
        del state["history"][0]["adversary"]
    state["history"][0].update(copy.deepcopy(change))
    assert _review_completion_reason(state) == reason


@pytest.mark.parametrize("legacy_count", [None, 0, 2])
def test_shallow_final_review_cannot_finish_at_any_legacy_count(legacy_count):
    state = reviewed_state()
    if legacy_count is not None:
        state["shallow_approval_adversary_runs"] = legacy_count
    del state["history"][0]["adversary"]["evidence"]
    assert _review_completion_reason(state) == "final adversary approval lacks read evidence"


@pytest.mark.parametrize("files_read", [[""], [" \t\n "], ["", " "]])
def test_blank_read_evidence_cannot_complete_final_approval(files_read):
    state = reviewed_state()
    state["history"][0]["adversary"]["evidence"]["files_read"] = files_read
    result = decide(completion_request(), state)
    assert result["terminal_status"] == "REVIEW_INCOMPLETE"
    assert result["reason"] == "final adversary approval lacks read evidence"


def test_one_named_file_satisfies_final_approval_read_evidence():
    state = reviewed_state()
    state["history"][0]["adversary"]["evidence"]["files_read"] = [
        " ",
        "scripts/check_exit_conditions.py",
        "",
    ]
    result = decide(completion_request(), state)
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


def test_wrong_adversary_identity_cannot_finish():
    state = reviewed_state()
    state["history"][0]["adversary"]["reviewer"] = "security"
    assert _review_completion_reason(state) == "final adversary identity mismatch"


@pytest.mark.parametrize("verdict", ["comment", "request_changes"])
@pytest.mark.parametrize("with_evidence", [False, True])
def test_empty_adversary_response_requires_approval(verdict, with_evidence):
    state = reviewed_state()
    adversary = state["history"][0]["adversary"]
    adversary["verdict"] = verdict
    if not with_evidence:
        del adversary["evidence"]
    result = decide(completion_request(), state)
    assert result["terminal_status"] == "REVIEW_INCOMPLETE"
    assert result["reason"] == "final adversary returned no findings without approval"


@pytest.mark.parametrize(
    ("severity", "scope"),
    [("suggestion", "in_scope"), ("nit", "in_scope"), ("suggestion", "out_of_scope")],
)
def test_nonblocking_adversary_findings_preserve_completion(severity, scope):
    state = reviewed_state()
    state["history"][0]["adversary"].update(
        verdict="comment",
        findings=[
            {
                "severity": severity,
                "scope": scope,
                "summary": "nonblocking follow-up",
                "file": "README.md",
                "line": 1,
                "detail": "optional wording improvement",
            }
        ],
    )
    del state["history"][0]["adversary"]["evidence"]
    result = decide(completion_request(), state)
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


@pytest.mark.parametrize("failure", ["missing_panel", "failed_adversary", "shallow_adversary"])
def test_public_completion_gate_rejects_incomplete_reviews(failure):
    state = reviewed_state()
    entry = state["history"][0]
    if failure == "missing_panel":
        entry["reviewers_completed"] = ["tests"]
    elif failure == "failed_adversary":
        del entry["adversary"]
        entry["adversary_error"] = "offline"
    else:
        del entry["adversary"]["evidence"]
    assert decide(completion_request(), state)["terminal_status"] == "REVIEW_INCOMPLETE"


@pytest.mark.parametrize(
    ("changed", "causes"),
    [
        (["current_head"], ["local_head"]),
        (["remote_head"], ["remote_head"]),
        (["current_head", "remote_head"], ["local_head", "remote_head"]),
    ],
)
def test_public_completion_rejects_a_head_changed_during_review(changed, causes):
    request = completion_request()
    for name in changed:
        request[name] = "external-head"
    result = decide(request, reviewed_state())
    assert result["terminal_status"] == "EXTERNAL_PUSH"
    assert result["causes"] == causes


def test_public_completion_succeeds_at_the_last_iteration():
    state = reviewed_state()
    state["iteration"] = state["max_iterations"]
    state["history"][0]["iteration"] = state["iteration"]
    request = completion_request()
    request["iteration"] = state["iteration"]
    result = decide(request, state)
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


def test_forced_full_sweep_receipts_can_complete_an_initial_partial_selection():
    state = reviewed_state()
    entry = state["history"][0]
    entry["panel_selection"] = {
        "mode": "delta_gated",
        "ran": ["tests"],
        "skipped": ["security"],
        "gate_relevant": ["tests"],
        "gate_fail_open": [],
        "open_blocker_carryover": [],
    }
    entry["forced_full_sweep"] = True
    result = decide(completion_request(), state)
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


def test_absent_required_subset_requires_the_full_panel():
    state = reviewed_state()
    del state["approvers_required_list"]
    assert decide(completion_request(), state)["terminal_status"] == "REVIEW_INCOMPLETE"
    state["history"][0]["reviewers_completed"] = APPROVER_LIST.copy()
    assert decide(completion_request(), state)["continue_full_panel"] is False


@pytest.mark.parametrize("missing", ["current_head", "remote_head"])
@pytest.mark.parametrize("complete_panel", [True, False])
def test_missing_fresh_head_is_a_cli_setup_error(
    missing, complete_panel, tmp_path, monkeypatch, capsys
):
    state = reviewed_state()
    if not complete_panel:
        state["history"][0]["reviewers_completed"] = ["tests"]
        state["history"][0]["reviewer_errors"] = [{"reviewer": "security", "error": "timed out"}]
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(state))
    request = completion_request()
    del request[missing]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert main(["--state", str(state_path)]) == 2
    assert f"completion requires {missing}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "fault",
    [
        "unreadable",
        "regex_overflow",
        "unresolved",
        "unresolved_finding",
        "non_schema_target",
        "property_map",
        "annotation",
        "boolean_annotation",
        "recursion",
        "boolean_items",
        "positional_findings",
        "positional_read_evidence",
    ],
)
def test_invalid_reviewer_schema_is_a_cli_setup_error(fault, tmp_path, monkeypatch, capsys):
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(reviewed_state()))
    schema_path = tmp_path / "reviewer-schema.json"
    if fault != "unreadable":
        schema = json.loads(validate_reviewer_output.SCHEMA_PATH.read_text())
        if fault == "regex_overflow":
            schema["pattern"] = "a{18446744073709551616}"
        elif fault == "unresolved":
            schema["properties"]["evidence"]["$ref"] = "#/$defs/missing"
        elif fault == "unresolved_finding":
            schema["properties"]["findings"]["items"]["$ref"] = "#/$defs/missing"
        elif fault == "non_schema_target":
            schema["properties"]["findings"]["items"]["$ref"] = "#/title"
        elif fault == "property_map":
            schema["properties"]["findings"]["items"]["$ref"] = "#/properties"
        elif fault == "annotation":
            schema["examples"] = [{"$ref": "#/$defs/missing"}]
            schema["properties"]["findings"]["items"]["$ref"] = "#/examples/0"
        elif fault == "boolean_annotation":
            schema["examples"] = [False]
            schema["properties"]["findings"]["items"]["$ref"] = "#/examples/0"
        elif fault == "recursion":
            schema["$defs"] = {"deep": json.loads('{"not":' * 260 + "{}" + "}" * 260)}
        elif fault == "positional_findings":
            schema["properties"]["findings"]["prefixItems"] = [{}]
        elif fault == "positional_read_evidence":
            schema["properties"]["evidence"]["properties"]["files_read"]["prefixItems"] = [
                {"type": "integer"}
            ]
        else:
            schema["properties"]["findings"]["items"] = True
        schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr(validate_reviewer_output, "SCHEMA_PATH", schema_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(completion_request())))

    assert main(["--state", str(state_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "invalid or unreadable reviewer schema" in captured.err
    if fault == "regex_overflow":
        assert "repetition number is too large" in captured.err
    elif fault in {"unresolved", "unresolved_finding"}:
        assert "cannot resolve response schema" in captured.err
    elif fault in {"non_schema_target", "property_map", "annotation", "boolean_annotation"}:
        assert "unresolved schema reference" in captured.err
    elif fault == "recursion":
        assert "recursion" in captured.err.lower()
    elif fault == "boolean_items":
        assert "must define a finding object" in captured.err
    elif fault == "positional_findings":
        assert "every array position" in captured.err
    elif fault == "positional_read_evidence":
        assert "evidence.files_read" in captured.err


def test_reviewer_cli_rejects_a_schema_that_makes_finding_summary_optional(
    tmp_path, monkeypatch, capsys
):
    schema = json.loads(validate_reviewer_output.SCHEMA_PATH.read_text())
    schema["properties"]["findings"]["items"]["required"].remove("summary")
    schema_path = tmp_path / "reviewer-schema.json"
    schema_path.write_text(json.dumps(schema))
    monkeypatch.setattr(validate_reviewer_output, "SCHEMA_PATH", schema_path)
    monkeypatch.setattr("sys.argv", ["validate_reviewer_output.py"])
    response = {
        "reviewer": "tests",
        "verdict": "comment",
        "findings": [
            {
                "severity": "suggestion",
                "scope": "out_of_scope",
            }
        ],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(response)))
    assert validate_reviewer_output.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "schema must require 'summary'" in captured.err


def _fixed_after_approval(*, marked=True):
    state = reviewed_state()
    entry = state["history"][0]
    entry["head_sha_before"] = "approved-head"
    if marked:
        entry["fixed_after_approval"] = True
    return state


def test_a_required_fix_commit_after_approval_can_finish():
    result = decide(completion_request(), _fixed_after_approval())
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False


def test_a_required_fix_commit_must_still_be_the_observed_head():
    request = completion_request()
    request["current_head"] = request["remote_head"] = "approved-head"
    assert decide(request, _fixed_after_approval())["terminal_status"] == "EXTERNAL_PUSH"


def test_an_unmarked_commit_still_requires_review():
    state = _fixed_after_approval(marked=False)
    assert _review_completion_reason(state) == "current head requires review"
    assert decide(completion_request(), state)["terminal_status"] == "REVIEW_INCOMPLETE"


def test_a_required_fix_commit_at_the_cap_can_finish():
    state = _fixed_after_approval()
    state["max_iterations"] = state["iteration"]
    result = decide(completion_request(), state)
    assert result["terminal_status"] is None
    assert result["continue_full_panel"] is False
