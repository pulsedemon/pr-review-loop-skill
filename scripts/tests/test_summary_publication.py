"""Exercise Step 5 and recovery with a controlled GitHub client."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest
from completion_fixtures import comments
from summary_comment import MARKER, SummaryError
from summary_recovery import classify_ci
from test_pr_loop_state import make_history_entry, make_step_pr_scope

SCRIPTS = Path(__file__).resolve().parents[1]

GH = r"""
import json
import os
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("gh version 2.106.0")
    sys.exit()

args = sys.argv[2:]
remote = Path(os.environ["FIXTURE_REMOTE"])
with remote.with_suffix(".requests").open("a") as log:
    print(json.dumps(args), file=log)
data = json.loads(remote.read_text())
comment = data.get("comment")
head = os.environ["FIXTURE_HEAD"]
if args[0] == "graphql":
    if any("reviewThreads" in arg for arg in args):
        pr = {"reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
    else:
        include_ci = any("statusCheckRollup" in arg for arg in args)
        if include_ci and data.get("ci_error"):
            sys.exit("CI lookup failed")
        if include_ci and data.get("rollups"):
            data["rollup"] = data["rollups"].pop(0)
            remote.write_text(json.dumps(data))
        pr = {
            "state": "OPEN", "isDraft": data.get("draft", False),
            "headRefName": "topic", "baseRefName": "main", "headRefOid": head,
            "commits": {"nodes": [{"commit": {
                "oid": data.get("ci_head", head), "statusCheckRollup": data.get("rollup"),
            }}]},
        }
    print(json.dumps({"data": {"repository": {"pullRequest": pr}}}))
elif args[0] == "user":
    print('{"login": "fixture"}')
elif "--method" in args:
    data["writes"] += 1
    result = {"id": 11, "body": json.load(sys.stdin)["body"], "user": {"login": "fixture"}}
    mode = data.get("mode")
    if mode not in {"rejected", "unconfirmed"}:
        data["comment"] = result
    remote.write_text(json.dumps(data))
    if mode == "rejected":
        print("HTTP/2.0 422 Unprocessable Entity\n\n{}")
        sys.exit(1)
    if mode == "unconfirmed":
        sys.exit(1)
    print("HTTP/2.0 200 OK\n\n" + json.dumps(result))
elif args[0].endswith("/issues/1/comments"):
    if data.get("incomplete"):
        print("[]")
    else:
        print(json.dumps([[comment] if comment else [], data.get("feedback", [])]))
elif args[0].endswith(("/pulls/1/comments", "/pulls/1/reviews")):
    print("[[]]")
else:
    raise AssertionError(args)
"""


def rollup(run_state="SUCCESS"):
    return {
        "contexts": {
            "totalCount": 1,
            "checkRunCount": 1,
            "checkRunCountsByState": [{"count": 1, "state": run_state}],
            "statusContextCount": 0,
            "statusContextCountsByState": [],
        },
    }


def summary(text):
    return f"{MARKER}\n\n{text}\n"


class Checkout:
    def __init__(self, root):
        self.root = root
        self.repo = root / "target"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "topic")
        self.git("remote", "add", "origin", "https://github.com/o/r.git")
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            "fixture",
            "--allow-empty",
        )
        self.head = self.git("rev-parse", "HEAD")
        self.state = self.repo / ".git/pr-loop/state.json"
        self.state.parent.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(f"#!{sys.executable}\n{GH}")
        gh.chmod(0o755)
        self.remote = root / "github.json"
        self.remote.write_text('{"writes": 0}')
        self.generation = "selected"

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def save_state(self, **overrides):
        state = {
            "owner": "o",
            "repo": "r",
            "pr_number": 1,
            "loop_id": self.generation,
            "status": "running",
            "iteration": 0,
            "history": [],
            "max_iterations": 1,
            "initial_head_sha": self.head,
            "head_branch": "topic",
            "base_branch": "main",
            "pr_author": "fixture",
            **overrides,
        }
        self.state.write_text(json.dumps(state))
        with NamedTemporaryFile(mode="w", dir=self.root, suffix=".json", delete=False) as snapshot:
            json.dump(state, snapshot)
            return Path(snapshot.name)

    def remote_data(self):
        return json.loads(self.remote.read_text())

    def requests(self):
        path = self.remote.with_suffix(".requests")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def set_remote(self, **overrides):
        self.remote.write_text(json.dumps({**self.remote_data(), **overrides}))

    def saved(self):
        return json.loads(self.state.read_text())

    def metrics(self):
        return [
            json.loads(line)["terminal_status"]
            for line in self.state.with_name("metrics.jsonl").read_text().splitlines()
        ]

    def run(
        self,
        interpreter,
        script,
        *args,
        generation=None,
        reservation="",
        status="NO_PROGRESS",
        iteration=0,
    ):
        result = subprocess.run(
            [interpreter, str(SCRIPTS / script), *args],
            cwd=self.repo,
            env={
                **os.environ,
                "PATH": f"{self.bin}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                "LOOP_IDENTITY": json.dumps(["o", "r", 1, generation or self.generation]),
                "LOOP_ITERATION": str(iteration),
                "LOOP_RESERVATION": reservation,
                "TERMINAL_STATUS": status,
                "FIXTURE_REMOTE": str(self.remote),
                "FIXTURE_HEAD": self.head,
                "TMPDIR": str(self.root),
            },
            check=False,
            capture_output=True,
            text=True,
        )
        return result

    def publish(self, snapshot, text, **options):
        body = self.root / "body.md"
        body.write_text(summary(text))
        return self.run(
            "bash",
            "write_terminal_metric.sh",
            "--summary-body",
            str(body),
            "--summary-state",
            str(snapshot),
            **options,
        )

    def recover(self, *args, **options):
        return self.run("bash", "write_terminal_metric.sh", "--recover", *args, **options)

    def publish_replacement(self, result, text):
        snapshot = self.root / "replacement.json"
        snapshot.write_text(json.dumps(result["state"]))
        return self.publish(
            snapshot,
            text,
            generation=result["identity"][-1],
            iteration=result["iteration"],
            status=result["state"]["pending_summary"]["replacement"]["status"],
        )


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path)


def expect(result, code):
    assert result.returncode == code, (result.stdout, result.stderr)
    return result.stdout


def test_delayed_summary_cannot_overwrite_a_replacement(checkout):
    old = checkout.save_state()
    expect(checkout.publish(old, "first"), 0)
    checkout.generation = "replacement"
    current = checkout.save_state()
    expect(checkout.publish(current, "new result"), 0)
    expect(checkout.publish(old, "stale result", generation="selected"), 15)
    assert checkout.remote_data()["comment"]["body"] == summary("new result")
    assert checkout.remote_data()["writes"] == 2
    assert checkout.metrics() == ["NO_PROGRESS", "NO_PROGRESS"]


def test_comment_route_cannot_complete_without_its_body(checkout):
    checkout.save_state()
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SUCCESS"), 2)
    assert "completed_at" not in checkout.saved()
    assert checkout.requests() == []


def test_unconfirmed_patch_waits_for_the_original_write(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(
        mode="unconfirmed", comment={"id": 11, "body": summary("old"), "user": {"login": "fixture"}}
    )
    expect(checkout.publish(snapshot, "late"), 16)
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1"), 16)
    expect(checkout.recover(), 16)
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SETUP_ERROR"), 15)
    assert checkout.remote_data()["writes"] == 1
    checkout.set_remote(comment={"id": 11, "body": summary("late"), "user": {"login": "fixture"}})
    expect(checkout.recover(), 0)
    assert checkout.remote_data()["writes"] == 1
    writes = [args for args in checkout.requests() if "--method" in args]
    assert len(writes) == 1
    assert writes[0][:3] == ["repos/o/r/issues/comments/11", "--method", "PATCH"]
    assert checkout.metrics() == ["NO_PROGRESS"]


def test_ineligible_pr_can_reconcile_before_gate_without_a_write(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(mode="unconfirmed")
    expect(checkout.publish(snapshot, "created late"), 16)
    checkout.set_remote(
        draft=True,
        comment={"id": 11, "body": summary("created late"), "user": {"login": "fixture"}},
    )
    expect(checkout.recover("--reconcile-only"), 0)
    assert "attempt" not in checkout.saved()["pending_summary"]
    expect(checkout.recover(), 16)
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


def test_incomplete_lookup_does_not_create_or_complete(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(incomplete=True)
    expect(checkout.publish(snapshot, "unpublished"), 16)
    assert checkout.remote_data()["writes"] == 0
    assert "completed_at" not in checkout.saved()


def test_dry_run_and_local_completion_do_not_publish(checkout):
    snapshot = checkout.save_state(dry_run=True)
    expect(checkout.publish(snapshot, "invalid"), 2)
    expect(checkout.run("bash", "write_terminal_metric.sh", status="DRY_RUN_COMPLETE"), 0)
    assert checkout.requests() == []
    assert checkout.metrics() == ["DRY_RUN_COMPLETE"]


def test_stale_dry_run_split_cannot_complete_a_scope_continue(checkout):
    checkout.save_state(dry_run=True, pr_scope={"user_decision": "continue"})
    result = json.loads(
        expect(
            checkout.run("bash", "write_terminal_metric.sh", status="SCOPE_SPLIT_RECOMMENDED"), 17
        )
    )
    assert result["state"]["pr_scope"]["user_decision"] == "continue"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 0


def test_existing_external_push_summary_can_retry_from_a_dirty_checkout(checkout):
    snapshot = checkout.save_state()
    (checkout.repo / "untracked").write_text("existing work")
    checkout.set_remote(mode="rejected")
    expect(checkout.publish(snapshot, "working tree is dirty", status="EXTERNAL_PUSH"), 16)
    checkout.set_remote(mode="ok")
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1"), 16)
    expect(checkout.recover(), 0)
    assert checkout.remote_data()["comment"]["body"] == summary("working tree is dirty")
    assert checkout.metrics() == ["EXTERNAL_PUSH"]
    assert (checkout.repo / "untracked").read_text() == "existing work"


def test_cleared_checkout_failure_does_not_replay_external_push(checkout):
    snapshot = checkout.save_state()
    untracked = checkout.repo / "temporary"
    untracked.write_text("fixture work")
    checkout.set_remote(mode="rejected")
    expect(checkout.publish(snapshot, "working tree is dirty", status="EXTERNAL_PUSH"), 16)
    untracked.unlink()
    checkout.set_remote(mode="ok")
    result = json.loads(expect(checkout.recover(), 0))
    assert result["action"] == "continue"
    assert "pending_summary" not in checkout.saved()
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


def test_split_summary_uses_live_scope_and_wins_over_budget_exit(checkout):
    older_scope = make_step_pr_scope(new_loc_total=1500)
    old = checkout.save_state(pr_scope=older_scope)
    new = checkout.save_state(pr_scope=make_step_pr_scope(new_loc_total=1600))
    reroute = json.loads(
        expect(checkout.publish(old, "1500 lines", status="SCOPE_SPLIT_RECOMMENDED"), 17)
    )
    assert reroute["state"]["pr_scope"]["new_loc_total"] == 1600
    budget = json.loads(
        expect(checkout.publish(new, "budget exhausted", status="MAX_ITERATIONS"), 17)
    )
    assert budget["state"]["pr_scope"]["user_decision"] == "abort"
    assert checkout.remote_data()["writes"] == 0
    expect(checkout.publish(new, "1600 lines", status="SCOPE_SPLIT_RECOMMENDED"), 0)
    assert checkout.remote_data()["comment"]["body"] == summary("1600 lines")


def approval_snapshot(checkout, *, max_iterations=1):
    entry = make_history_entry(
        iteration=1,
        head_sha_before=checkout.head,
        head_sha_after=checkout.head,
        reviewers_completed=["correctness"],
        human_comments=comments(),
        adversary={
            "reviewer": "adversary",
            "verdict": "approve",
            "findings": [],
            "evidence": {"files_read": ["README.md"]},
        },
    )
    return checkout.save_state(
        iteration=1,
        history=[entry],
        max_iterations=max_iterations,
        approvers_required_list=["correctness"],
    )


def test_last_iteration_retries_success_and_refreshes_ci_wording(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "No CI checks were found on this PR.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollups=[None] * 5 + [rollup()])
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1", iteration=1), 16)
    expect(checkout.recover("--interval", "0", iteration=1), 0)
    assert checkout.remote_data()["comment"]["body"] == summary("CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


def test_same_sha_branch_change_takes_precedence_over_pending_success(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(mode="ok")
    checkout.git("switch", "-q", "-c", "different")
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["action"] == "render"
    assert result["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


def test_checkout_with_hidden_untracked_files_is_unsafe(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.git("config", "status.showUntrackedFiles", "no")
    (checkout.repo / "hidden").write_text("keep this")
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    assert checkout.remote_data()["writes"] == 1


def test_pending_check_resets_no_check_streak(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(
        mode="ok", rollups=[None] * 5 + [rollup("PENDING"), None, None, None, rollup()]
    )
    expect(checkout.recover("--interval", "0", "--timeout", "10", iteration=1), 0)
    assert checkout.remote_data()["comment"]["body"] == summary("CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


def test_ci_lookup_error_routes_to_indeterminate_ci_without_publishing(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(mode="ok", ci_error=True)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    replacement = result["state"]["pending_summary"]["replacement"]
    assert replacement["status"] == "CI_STUCK"
    assert replacement["ci"] == "indeterminate"
    assert checkout.remote_data()["writes"] == 1


def test_replacement_cannot_publish_after_its_ci_evidence_changes(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(mode="ok", rollup=rollup("FAILURE"))
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "MAX_ITERATIONS"
    checkout.set_remote(rollup=rollup())
    assert json.loads(expect(checkout.publish_replacement(result, "CI failed"), 17)) == {
        "action": "recover"
    }
    expect(checkout.recover(iteration=1, generation=result["identity"][-1]), 0)
    assert checkout.remote_data()["comment"]["body"] == summary("CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


@pytest.mark.parametrize(
    "check_state, terminal", [("FAILURE", "MAX_ITERATIONS"), ("PENDING", "CI_STUCK")]
)
def test_ci_that_no_longer_permits_success_replaces_terminal_intent(
    checkout, check_state, terminal
):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(mode="ok", rollup=rollup(check_state))
    result = json.loads(expect(checkout.recover("--timeout", "0", iteration=1), 0))
    assert result["action"] == "render"
    assert result["state"]["pending_summary"]["replacement"]["status"] == terminal
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("max_iterations, action", [(1, "render"), (2, "continue")])
def test_fresh_feedback_supersedes_pending_approval(checkout, max_iterations, action):
    snapshot = approval_snapshot(checkout, max_iterations=max_iterations)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(checkout.publish(snapshot, "CI is green.", status="SUCCESS", iteration=1), 16)
    checkout.set_remote(
        mode="ok",
        feedback=[
            {
                "id": 27,
                "body": "New feedback",
                "user": {"login": "fixture"},
                "created_at": "2026-12-05T19:00:00Z",
            }
        ],
    )
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["action"] == action
    assert result["identity"][-1] != checkout.generation
    assert checkout.remote_data()["writes"] == 1
    assert "completed_at" not in checkout.saved()
    if action == "render":
        assert result["state"]["pending_summary"]["replacement"]["status"] == "MAX_ITERATIONS"
        expect(checkout.publish_replacement(result, "new feedback exceeds budget"), 0)
        assert checkout.remote_data()["comment"]["body"] == summary("new feedback exceeds budget")
        assert checkout.metrics() == ["MAX_ITERATIONS"]
    else:
        assert checkout.saved()["force_full_panel"]
        expect(checkout.publish(snapshot, "stale", status="SUCCESS", iteration=1), 15)


def test_release_approval_reservation_only_after_terminal_handoff(checkout):
    snapshot = checkout.save_state()
    token = expect(
        checkout.run(
            sys.executable, "pr_loop_state.py", "reserve-iteration", "--state", str(checkout.state)
        ),
        0,
    ).strip()
    entry = make_history_entry(head_sha_before=checkout.head, head_sha_after=checkout.head)
    args = (
        "append-history",
        "--state",
        str(checkout.state),
        "--input-json",
        json.dumps({"entry": entry}),
        "--retain-reservation",
    )
    expect(checkout.run(sys.executable, "pr_loop_state.py", *args), 15)
    expect(checkout.publish(snapshot, "competing summary"), 15)
    updated = json.loads(
        expect(checkout.run(sys.executable, "pr_loop_state.py", *args, reservation=token), 0)
    )
    assert updated["iteration"] == 1
    assert updated["iteration_reservation"] == token
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SETUP_ERROR", iteration=1), 15)
    expect(
        checkout.run(
            "bash",
            "write_terminal_metric.sh",
            status="REVIEW_INCOMPLETE",
            iteration=1,
            reservation=token,
        ),
        0,
    )
    assert "iteration_reservation" not in checkout.saved()
    assert checkout.metrics() == ["REVIEW_INCOMPLETE"]


def test_scope_writer_cannot_change_the_decision_during_a_reserved_iteration(checkout):
    checkout.save_state()
    expect(
        checkout.run(
            sys.executable, "pr_loop_state.py", "reserve-iteration", "--state", str(checkout.state)
        ),
        0,
    )
    expect(
        checkout.run(
            sys.executable,
            "pr_scope_step.py",
            "persist",
            "--state",
            str(checkout.state),
            "--pr-scope-path",
            str(checkout.state.with_name("pr-scope.json")),
            "--outcome-json",
            json.dumps(
                {
                    "status": "scope_split_recommended",
                    "pr_scope": make_step_pr_scope(),
                }
            ),
        ),
        15,
    )
    assert "pr_scope" not in checkout.saved()
    assert not checkout.state.with_name("pr-scope.json").exists()


def test_iteration_setup_error_defers_to_live_scope_abort(checkout):
    checkout.save_state(pr_scope=make_step_pr_scope())
    command = checkout.run(
        "bash", "write_terminal_metric.sh", "--from-iteration", status="SETUP_ERROR"
    )
    assert json.loads(expect(command, 17))["state"]["pr_scope"]["user_decision"] == "abort"
    assert "completed_at" not in checkout.saved()
    assert checkout.requests() == []


def test_ci_observation_must_match_reviewed_head_and_totals():
    pr = {
        "headRefOid": "reviewed",
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": "other",
                        "statusCheckRollup": rollup(),
                    }
                }
            ]
        },
    }
    with pytest.raises(SummaryError, match="does not belong"):
        classify_ci(pr, "reviewed")
    commit = pr["commits"]["nodes"][0]["commit"]
    commit["oid"] = "reviewed"
    assert classify_ci(pr, "reviewed") == "pass"
    commit["statusCheckRollup"]["contexts"]["totalCount"] = 2
    with pytest.raises(SummaryError, match="totals disagree"):
        classify_ci(pr, "reviewed")
