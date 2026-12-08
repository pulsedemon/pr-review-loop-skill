"""Exercise Step 5 and recovery with a controlled GitHub client."""

import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event
from time import monotonic, sleep
from unittest.mock import MagicMock

import pr_loop_state
import pytest
import summary_comment
import summary_recovery
from completion_fixtures import comments
from pr_loop_state import _publish_pending
from summary_comment import MARKER, SummaryError
from summary_recovery import classify_ci
from test_pr_loop_state import make_history_entry, make_step_pr_scope

SCRIPTS = Path(__file__).resolve().parents[1]

GH = r"""
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("gh version 2.106.0")
    sys.exit()
if "GH_FORCE_TTY" in os.environ or "CLICOLOR_FORCE" in os.environ:
    sys.exit("terminal formatting reached gh")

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
        if "base_during_feedback" in data:
            data["base_sha"] = data.pop("base_during_feedback")
            remote.write_text(json.dumps(data))
    else:
        include_ci = any("statusCheckRollup" in arg for arg in args)
        if "pending_during_read" in data:
            state_path = Path(".git/pr-loop/state.json")
            state = json.loads(state_path.read_text())
            state["pending_summary"] = data.pop("pending_during_read")
            state_path.write_text(json.dumps(state))
            remote.write_text(json.dumps(data))
        if include_ci and data.get("ci_error") == "per_request":
            sys.exit(f"CI lookup failed (request {os.urandom(4).hex()})")
        if include_ci and data.get("ci_error") == "graphql_errors":
            print(json.dumps({"errors": [{"message": "rate limited"}]}))
            sys.exit()
        if include_ci and data.get("ci_error"):
            sys.exit("CI lookup failed")
        if include_ci and data.get("rollups"):
            data["rollup"] = data["rollups"].pop(0)
            remote.write_text(json.dumps(data))
        pr = {
            "state": "OPEN", "isDraft": data.get("draft", False),
            "headRefName": data.get("head_branch", "topic"),
            "baseRefName": data.get("base", "main"),
            "headRefOid": data.get("ci_head_sha") if include_ci and "ci_head_sha" in data
            else data.get("head_sha", head),
            # GitHub's recorded PR base; the loop compares the branch tip instead.
            "baseRefOid": "3" * 40,
            "commits": {"nodes": [{"commit": {
                "oid": head, "statusCheckRollup": data.get("rollup"),
            }}]},
        }
        if any(re.search(r"baseRef\s*\{\s*target\s*\{\s*oid", arg) for arg in args):
            pr["baseRef"] = (
                data["base_ref"] if "base_ref" in data
                else {"target": {"oid": data.get("base_sha", "1" * 40)}}
            )
    print(json.dumps({"data": {"repository": {"pullRequest": pr}}}))
elif args[0] == "user":
    print("fixture" if "--jq" in args else '{"login": "fixture"}')
elif "--method" in args:
    if data.get("inspect_lock"):
        with Path(".git/pr-loop/state.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                data["locked_writes"] = data.get("locked_writes", 0) + 1
    data["writes"] += 1
    result = {"id": 11, "body": json.load(sys.stdin)["body"], "user": {"login": "fixture"}}
    data["last_submission"] = result
    mode = data.get("mode")
    if mode not in {"rejected", "unconfirmed", "bad_gateway"}:
        data["comment"] = result
    remote.write_text(json.dumps(data))
    if data.get("stop_publisher"):
        os.kill(os.getppid(), signal.SIGTERM)
        time.sleep(10)
    if mode == "rejected":
        sys.stdout.flush()
        sys.stdout.buffer.write(
            b"HTTP/2.0 422 Unprocessable Entity\n\n"
            + (b'{"message":"\xff"}' if data.get("undecodable_receipt") else b"{}")
            + b"\n"
        )
        if data.get("undecodable_stderr"):
            sys.stderr.buffer.write(b"\xff\n")
        sys.exit(1)
    if mode == "bad_gateway":
        print("HTTP/2.0 502 Bad Gateway\n\n{}")
        sys.exit(1)
    if mode == "unconfirmed":
        sys.exit(1)
    receipt = {**result, "id": data.get("receipt_id", 11), **data.get("receipt", {})}
    # GitHub sends raw UTF-8, which an ASCII locale cannot decode.
    raw = ("HTTP/2.0 200 OK\n\n" + json.dumps(receipt, ensure_ascii=False)).encode()
    if data.get("undecodable_receipt"):
        raw = raw.replace("\ufffd".encode(), b"\xff")
    sys.stdout.buffer.write(raw)
elif args[0].endswith("/issues/1/comments"):
    if data.get("incomplete") or (data.get("incomplete_feedback") and "--slurp" in args):
        if "--slurp" in args:
            print("[]")
    else:
        pages = [[comment] if comment else [], data.get("feedback", [])]
        if "--jq" in args:
            for page in pages:
                subprocess.run(
                    ["jq", "-c", args[args.index("--jq") + 1]],
                    input=json.dumps(page), text=True, check=True,
                )
            if "feedback_during_lookup" in data:
                data["feedback"] = data.pop("feedback_during_lookup")
                remote.write_text(json.dumps(data))
            if "rollup_during_lookup" in data:
                data["rollup"] = data.pop("rollup_during_lookup")
                remote.write_text(json.dumps(data))
            if "base_during_lookup" in data:
                data["base_sha"] = data.pop("base_during_lookup")
                remote.write_text(json.dumps(data))
            if "draft_during_lookup" in data:
                data["draft"] = data.pop("draft_during_lookup")
                remote.write_text(json.dumps(data))
            if "remove_during_lookup" in data:
                Path(data.pop("remove_during_lookup")).unlink()
                remote.write_text(json.dumps(data))
            if "create_during_lookup" in data:
                Path(data.pop("create_during_lookup")).write_text("concurrent edit")
                remote.write_text(json.dumps(data))
        else:
            print(json.dumps(pages))
elif args[0].endswith("/pulls/1/reviews"):
    print(json.dumps([data.get("reviews", [])]))
elif args[0].endswith("/pulls/1/comments"):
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


CLEAN_TIP = {"f": "base", "extra": "x"}
CONFLICT_TIP = {"f": "upstream"}


def summary(text):
    return f"{MARKER}\n\n{text}\n"


class Checkout:
    def __init__(self, root):
        self.root = root
        self.repo = root / "target"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "topic")
        self.git("remote", "add", "origin", "https://github.com/o/r.git")
        (self.repo / "f").write_text("base")
        self.git("add", "f")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "f").write_text("head")
        self.commit("fixture", "-a")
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

    def git(self, *args, input=None):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True, input=input
        ).strip()

    def commit(self, message, *options):
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            message,
            *options,
        )

    def push_base(self, files, parent=None):
        """land a commit of `files` on the remote main and return its sha.

        origin keeps its GitHub URL, which recovery requires, and reaches the bare repo through
        an ssh shim, so the base fetch is a real git transport.
        """
        bare = self.root / "origin.git"
        if not bare.exists():
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            ssh = self.bin / "ssh"
            ssh.write_text(f"#!/bin/sh\nexec git upload-pack '{bare}'\n")
            ssh.chmod(0o755)
            self.git("remote", "set-url", "origin", "ssh://git@github.com/o/r.git")
        rows = "".join(
            f"100644 blob {self.git('hash-object', '-w', '--stdin', input=text)}\t{name}\n"
            for name, text in files.items()
        )
        tree = self.git("mktree", input=rows)
        parents = ["-p", parent] if parent else []
        env = {
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.test",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.test",
        }
        sha = subprocess.check_output(
            ["git", "commit-tree", tree, *parents, "-m", "base"],
            cwd=self.repo,
            text=True,
            env={**os.environ, **env},
        ).strip()
        self.git("push", "-q", "-f", str(bare), f"{sha}:refs/heads/main")
        return sha

    def advance_base(self, files):
        return self.push_base(files, parent=self.base)

    def rewrite_base(self):
        return self.push_base({"f": "rewritten"})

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

    def published_body(self):
        body = self.remote_data()["comment"]["body"]
        first, receipt, visible = body.split("\n", 2)
        assert first == MARKER
        assert re.fullmatch(r"<!-- pr-review-loop-attempt:[0-9a-f]{32} -->", receipt)
        return f"{first}\n{visible}"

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

    def environment(self, generation=None, reservation="", status="NO_PROGRESS", iteration=0):
        env = {
            **os.environ,
            "PATH": f"{self.bin}:{Path(sys.executable).parent}:{os.environ['PATH']}",
            "LOOP_IDENTITY": json.dumps(["o", "r", 1, generation or self.generation]),
            "LOOP_ITERATION": str(iteration),
            "LOOP_RESERVATION": reservation,
            "FIXTURE_REMOTE": str(self.remote),
            "FIXTURE_HEAD": self.head,
            "TMPDIR": str(self.root),
            "GIT_ALLOW_PROTOCOL": "file:ssh",
            "GH_FORCE_TTY": "1",
            "CLICOLOR_FORCE": "1",
        }
        if status is None:
            env.pop("TERMINAL_STATUS", None)
        else:
            env["TERMINAL_STATUS"] = status
        return env

    def run(
        self,
        interpreter,
        script,
        *args,
        generation=None,
        reservation="",
        status="NO_PROGRESS",
        iteration=0,
        env=None,
    ):
        result = subprocess.run(
            [interpreter, str(SCRIPTS / script), *args],
            cwd=self.repo,
            env={**self.environment(generation, reservation, status, iteration), **(env or {})},
            check=False,
            capture_output=True,
            text=True,
            # a hang guard, not a speed check: recovery polls run near 30 s on a loaded machine.
            timeout=120,
        )
        return result

    def publish(
        self, snapshot, text, *, allow_draft=False, base_changed=False, causes=(), **options
    ):
        body = self.root / "body.md"
        body.write_text(summary(text))
        return self.run(
            "bash",
            "write_terminal_metric.sh",
            "--summary-body",
            str(body),
            "--summary-state",
            str(snapshot),
            *(["--allow-draft"] if allow_draft else []),
            *(["--base-changed"] if base_changed else []),
            *(arg for cause in causes for arg in ("--cause", cause)),
            **options,
        )

    def recover(self, *args, **options):
        return self.run(
            "bash", "write_terminal_metric.sh", "--recover", *args, status=None, **options
        )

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


def test_delayed_summary_cannot_overwrite_a_replacement(checkout, monkeypatch):
    old = checkout.save_state()
    selected = checkout.run(
        sys.executable,
        "pr_loop_state.py",
        "select-loop",
        "--state",
        str(checkout.state),
        "--owner",
        "o",
        "--repo",
        "r",
        "--pr-number",
        "1",
        "--iteration",
        "0",
    )
    delayed = checkout.root / "selected.json"
    delayed.write_text(json.dumps(json.loads(expect(selected, 0))["state"]))
    checkout.set_remote(inspect_lock=True)
    original_lock = pr_loop_state.state_lock
    unlocked = Event()
    resume = Event()

    @contextmanager
    def pause_at_unlock(state):
        with original_lock(state):
            yield
        if not unlocked.is_set():
            unlocked.set()
            assert resume.wait(timeout=30)

    body = checkout.root / "first.md"
    body.write_text(summary("first"))
    monkeypatch.chdir(checkout.repo)
    for key, value in checkout.environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(pr_loop_state, "state_lock", pause_at_unlock)
    with ThreadPoolExecutor(max_workers=1) as workers:
        first = workers.submit(
            pr_loop_state._main,
            [
                "complete-loop",
                "--state",
                str(checkout.state),
                "--iteration",
                "0",
                "--terminal-status",
                "NO_PROGRESS",
                "--timestamp",
                "2026-12-05T19:00:00Z",
                "--summary-body",
                str(body),
                "--summary-state",
                str(old),
            ],
        )
        try:
            assert unlocked.wait(timeout=30)
            assert checkout.saved()["status"] == "no_progress"
            assert checkout.published_body() == summary("first")
            checkout.generation = "replacement"
            current = checkout.save_state()
            expect(checkout.publish(current, "new result"), 0)
        finally:
            resume.set()
        assert first.result(timeout=30) == 0
    expect(checkout.publish(delayed, "stale result", generation="selected"), 15)
    assert checkout.published_body() == summary("new result")
    assert checkout.remote_data()["writes"] == 2
    assert checkout.remote_data()["locked_writes"] == 2
    assert checkout.metrics() == ["NO_PROGRESS", "NO_PROGRESS"]


def test_a_stale_iteration_cannot_publish_in_the_same_loop(checkout):
    stale = checkout.save_state()
    checkout.save_state(
        iteration=1,
        history=[
            make_history_entry(
                iteration=1, head_sha_before=checkout.head, head_sha_after=checkout.head
            )
        ],
    )
    result = checkout.publish(stale, "stale result", iteration=0)
    expect(result, 15)
    assert "stale iteration" in result.stderr
    assert checkout.remote_data()["writes"] == 0
    assert "completed_at" not in checkout.saved()


def test_comment_route_cannot_complete_without_its_body(checkout):
    checkout.save_state()
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SUCCESS"), 2)
    assert "completed_at" not in checkout.saved()
    assert checkout.requests() == []


@pytest.mark.parametrize(
    "pending",
    [
        {"status": "NO_PROGRESS"},
        {"status": "NO_PROGRESS", "body": "missing marker"},
        {
            "status": "NO_PROGRESS",
            "body": summary("old"),
            "replacement": {"status": "EXTERNAL_PUSH", "reason": "head changed"},
            "attempt": {"id": "a" * 32, "actor": "fixture", "comment_id": None},
        },
    ],
)
def test_recovery_rejects_intent_without_the_body_to_publish(checkout, pending):
    checkout.save_state(pending_summary=pending)
    result = checkout.recover()
    expect(result, 2)
    assert "body" in result.stderr
    assert checkout.requests() == []


@pytest.mark.parametrize("attempt_id", ["malformed", "a" * 32 + "\n"])
def test_recovery_rejects_a_malformed_attempt_id(checkout, attempt_id):
    checkout.save_state(
        pending_summary={
            "status": "NO_PROGRESS",
            "body": summary("new"),
            "attempt": {"id": attempt_id, "actor": "fixture", "comment_id": None},
        }
    )
    result = checkout.recover()
    expect(result, 2)
    assert "attempt.id" in result.stderr
    assert checkout.requests() == []


@pytest.mark.parametrize(
    "pending",
    [
        {"status": "NO_PROGRESS", "causes": ["dirty_tree"]},
        {"status": "EXTERNAL_PUSH", "causes": ["dirty_tree"], "base_changed": True},
        {"status": "EXTERNAL_PUSH", "causes": []},
        {"status": "EXTERNAL_PUSH", "causes": ["moved"]},
    ],
)
def test_recovery_rejects_causes_outside_a_non_base_external_push(checkout, pending):
    checkout.save_state(pending_summary={**pending, "body": summary("old")})
    result = checkout.recover()
    expect(result, 2)
    assert "invalid pending_summary" in result.stderr
    assert checkout.requests() == []


def test_recovery_rejects_an_approval_as_a_replacement(checkout):
    checkout.save_state(
        pending_summary={
            "status": "NO_PROGRESS",
            "body": summary("old"),
            "replacement": {"status": "SUCCESS", "reason": "approved", "body": summary("new")},
        }
    )
    result = checkout.recover()
    expect(result, 2)
    assert "SUCCESS" in result.stderr
    assert checkout.requests() == []


@pytest.mark.parametrize(
    "text",
    [
        "checks cleared",
        "CI is green.",
        "checks cleared\n\n- quoted: All review checks pass. CI is green.",
        "## Ready to merge\n\n- All review checks pass. CI is green.",
        "All review checks pass. CI is green. See below.",
        "#note\n\nAll review checks pass. CI is green.",
        "## Ready to merge\u2028All review checks pass. CI is green.",
        "All review checks pass. CI is green.\n===\n\nThe build still needs attention.",
        "    ## Ready to merge\n\nAll review checks pass. CI is green.",
        "All review checks pass. CI is green.\n\u00a0\n---",
    ],
)
def test_ready_summary_cannot_be_saved_without_its_ci_statement(checkout, text):
    snapshot = approval_snapshot(checkout)
    result = checkout.publish(snapshot, text, status="SUCCESS", iteration=1)
    expect(result, 2)
    assert "CI statement" in result.stderr
    assert "pending_summary" not in checkout.saved()
    assert checkout.requests() == []


def test_a_needs_attention_summary_cannot_use_the_ready_lead(checkout):
    snapshot = checkout.save_state()
    result = checkout.publish(snapshot, "## Ready to merge\n\nAll review checks pass. CI is green.")
    expect(result, 2)
    assert "cannot lead with the approval statement" in result.stderr
    assert "pending_summary" not in checkout.saved()
    assert checkout.requests() == []


def test_a_needs_attention_summary_can_quote_the_ready_lead(checkout):
    snapshot = checkout.save_state()
    text = "Blocked.\n\n- quoted: All review checks pass. CI is green."
    expect(checkout.publish(snapshot, text), 0)
    assert checkout.published_body() == summary(text)


@pytest.mark.parametrize(("text", "receipt"), [("new \ufffd", {}), ("new", {"node_id": "\ufffd"})])
def test_undecodable_receipt_leaves_the_attempt_unconfirmed(checkout, text, receipt):
    snapshot = checkout.save_state()
    checkout.set_remote(undecodable_receipt=True, receipt=receipt)
    result = checkout.publish(snapshot, text)
    expect(result, 16)
    assert "undecodable output" in result.stderr
    assert checkout.saved()["pending_summary"]["attempt"]["comment_id"] is None
    assert "completed_at" not in checkout.saved()


def test_an_undecodable_summary_file_is_an_input_error(checkout):
    snapshot = checkout.save_state()
    body = checkout.root / "body.md"
    body.write_bytes(MARKER.encode() + b"\n\xff\n")
    result = checkout.run(
        "bash",
        "write_terminal_metric.sh",
        "--summary-body",
        str(body),
        "--summary-state",
        str(snapshot),
    )
    expect(result, 2)
    assert "is not UTF-8" in result.stderr
    assert "pending_summary" not in checkout.saved()


def test_rejection_with_an_undecodable_body_clears_the_attempt(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(mode="rejected", undecodable_receipt=True)
    result = checkout.publish(snapshot, "new")
    expect(result, 16)
    assert "rejected the summary write (HTTP 422)" in result.stderr
    assert "attempt" not in checkout.saved()["pending_summary"]


def test_rejection_survives_an_undecodable_diagnostic(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(mode="rejected", undecodable_stderr=True)
    result = checkout.publish(snapshot, "new")
    expect(result, 16)
    assert "rejected the summary write (HTTP 422)" in result.stderr
    assert "attempt" not in checkout.saved()["pending_summary"]


def test_publication_reads_utf8_receipts_in_an_ascii_locale(checkout):
    snapshot = checkout.save_state()
    expect(checkout.publish(snapshot, "café", env={"LC_ALL": "C", "PYTHONUTF8": "0"}), 0)
    assert checkout.published_body() == summary("café")
    assert checkout.metrics() == ["NO_PROGRESS"]


def test_pending_approval_requires_completed_review_history(checkout):
    checkout.save_state(
        pending_summary={
            "status": "SUCCESS",
            "body": summary("All review checks pass. CI is green."),
        }
    )
    result = checkout.recover()
    expect(result, 2)
    assert "completed review" in result.stderr
    assert checkout.requests() == []


def test_first_approval_publication_rechecks_the_reviewed_base(checkout):
    snapshot = approval_snapshot(checkout, base_sha=checkout.base)
    checkout.set_remote(base_sha=checkout.advance_base(CONFLICT_TIP), rollup=rollup())
    result = checkout.publish(
        snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert "base differs" in result.stderr
    assert checkout.remote_data()["writes"] == 0
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    recovery = json.loads(expect(checkout.recover(iteration=1), 0))
    assert recovery["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"


@pytest.mark.parametrize("change", ["ci", "feedback", "marked_feedback", "submitted_review"])
def test_first_approval_publication_rechecks_ci_and_feedback(checkout, change):
    snapshot = approval_snapshot(checkout)
    if change == "ci":
        checkout.set_remote(rollup=rollup("FAILURE"))
    else:
        comment = {
            "id": 27,
            "body": "New feedback" if change == "feedback" else summary("New feedback"),
            "user": {"login": "reviewer"},
            "created_at": "2026-12-05T19:00:00Z",
        }
        if change == "submitted_review":
            checkout.set_remote(reviews=[{**comment, "state": "CHANGES_REQUESTED"}])
        else:
            checkout.set_remote(feedback=[comment])
    result = checkout.publish(
        snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert checkout.remote_data()["writes"] == 0
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert "completed_at" not in checkout.saved()


def test_first_publication_holds_an_approval_with_an_outdated_ci_statement(checkout):
    snapshot = approval_snapshot(checkout)
    result = checkout.publish(
        snapshot,
        "All review checks pass. All CI checks were skipped.",
        status="SUCCESS",
        iteration=1,
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert "CI status changed before publishing approval" in result.stderr
    assert checkout.remote_data()["writes"] == 0
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    expect(checkout.recover(iteration=1), 0)
    assert checkout.published_body() == summary("All review checks pass. CI is green.")


def test_an_indented_heading_can_precede_the_ready_lead():
    body = summary("  ## Ready to merge\n\nAll review checks pass. CI is green.")
    assert summary_recovery.has_ci_sentence(body)


@pytest.mark.parametrize("lead", ["All review checks pass.", "all review checks pass."])
def test_recovery_refreshes_only_the_ready_lead_line(checkout, lead):
    snapshot = approval_snapshot(checkout)
    skipped = "All CI checks were skipped."
    if lead.islower():
        skipped = skipped.lower()
    quote = f"- quoted: {lead} {skipped}"
    body = f"## Ready to merge\n\n{lead} {skipped}\n\n{quote}"
    expect(checkout.publish(snapshot, body, status="SUCCESS", iteration=1), 17)
    expect(checkout.recover(iteration=1), 0)
    green = "ci is green." if lead.islower() else "CI is green."
    assert checkout.published_body() == summary(f"## Ready to merge\n\n{lead} {green}\n\n{quote}")


def test_the_ready_template_lead_satisfies_the_approval_check():
    template = (SCRIPTS.parent / "templates/summary_ready.md").read_text()
    choices = re.search(r"<(ci is green\.[^>]*)>", template)
    assert choices is not None
    for sentence in choices[1].split(" | "):
        rendered = template.replace(choices[0], sentence)
        assert rendered.startswith(f"{MARKER}\n")
        assert summary_recovery.has_ci_sentence(rendered)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<!-- pr-review-loop-attempt: " + "a" * 32 + " -->",
        "<!--\nnote\n-->",
        "<!-- unfinished\n## Needs attention",
    ],
)
def test_summary_needs_visible_text_after_its_marker(checkout, text):
    snapshot = checkout.save_state()
    result = checkout.publish(snapshot, text)
    expect(result, 2)
    assert "visible text after the summary marker" in result.stderr
    assert checkout.requests() == []


def test_recovery_rechecks_feedback_at_the_summary_lookup_boundary(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2)
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(
        mode="ok",
        feedback_during_lookup=[
            {
                "id": 27,
                "body": "New feedback",
                "user": {"login": "fixture"},
                "created_at": "2026-12-05T19:00:00Z",
            }
        ],
    )
    retry = json.loads(expect(checkout.recover(iteration=1), 17))
    assert retry == {"action": "recover", "identity": ["o", "r", 1, "selected"], "iteration": 1}
    assert checkout.remote_data()["writes"] == 1
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert "completed_at" not in checkout.saved()


def test_recovery_completes_a_saved_loop_without_an_iteration_count(checkout):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("old")})
    state = checkout.saved()
    del state["iteration"]
    checkout.state.write_text(json.dumps(state))
    result = json.loads(expect(checkout.recover(), 0))
    assert result["action"] == "complete" and result["terminal_status"] == "NO_PROGRESS"
    assert checkout.published_body() == summary("old")
    assert checkout.saved()["status"] == "no_progress"


def test_recovery_returning_to_review_saves_a_missing_iteration_count(checkout):
    checkout.save_state(
        pending_summary={"status": "EXTERNAL_PUSH", "body": summary("old")}, max_iterations=2
    )
    state = checkout.saved()
    del state["iteration"]
    checkout.state.write_text(json.dumps(state))
    result = json.loads(expect(checkout.recover(), 0))
    assert result["action"] == "continue"
    assert checkout.saved()["iteration"] == 0


def test_recovery_stops_when_the_summary_intent_changes_while_observing(checkout):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("old")})
    newer = {"status": "NO_PROGRESS", "body": summary("newer")}
    checkout.set_remote(pending_during_read=newer)
    result = checkout.recover()
    expect(result, 15)
    assert "summary intent changed during recovery" in result.stderr
    assert checkout.saved()["pending_summary"] == newer
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 0


def test_recovery_returns_the_live_identity_when_a_refreshed_approval_changes(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2)
    checkout.set_remote(mode="rejected", rollup=rollup("SKIPPED"))
    expect(
        checkout.publish(
            snapshot,
            "All review checks pass. All CI checks were skipped.",
            status="SUCCESS",
            iteration=1,
        ),
        16,
    )
    checkout.set_remote(
        mode="ok",
        rollup=rollup(),
        feedback_during_lookup=[
            {
                "id": 27,
                "body": "New feedback",
                "user": {"login": "reviewer"},
                "created_at": "2026-12-05T19:00:00Z",
            }
        ],
    )
    retry = json.loads(expect(checkout.recover(iteration=1), 17))
    assert retry["action"] == "recover" and retry["iteration"] == 1
    assert retry["identity"][-1] != "selected"
    assert checkout.saved()["pending_summary"]["body"] == summary(
        "All review checks pass. CI is green."
    )
    assert checkout.remote_data()["writes"] == 1
    expect(checkout.recover(iteration=1), 15)
    resumed = checkout.recover(iteration=1, generation=retry["identity"][-1])
    assert json.loads(expect(resumed, 0))["action"] == "continue"
    assert checkout.saved()["force_full_panel"]


def test_recovery_reports_malformed_discussion_state_without_a_traceback(checkout):
    approval_snapshot(checkout)
    state = checkout.saved()
    state["comment_ledger"] = {"invalid": True}
    state["pending_summary"] = {
        "status": "SUCCESS",
        "body": summary("All review checks pass. CI is green."),
    }
    checkout.save_state(**state)
    result = checkout.recover(iteration=1)
    expect(result, 2)
    assert "comment_ledger" in result.stderr and "Traceback" not in result.stderr
    assert checkout.remote_data()["writes"] == 0


@pytest.mark.parametrize(
    "stop",
    [
        "timeout",
        "interrupt",
        "terminate",
        "terminate_on_launch",
        "interrupt_on_launch",
        "interrupt_during_cleanup",
        "interrupt_after_timeout",
        "terminate_with_exited_group",
    ],
)
def test_stopping_feedback_kills_the_fetch_child_and_cleans_scratch(tmp_path, monkeypatch, stop):
    executable = tmp_path / "gh"
    started = tmp_path / "started"
    executable.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$$" "$TMPDIR" > "$STARTED.tmp"\n'
        'mv "$STARTED.tmp" "$STARTED"\nexec sleep 12\n'
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("STARTED", str(started))
    communicate = subprocess.Popen.communicate
    execute_child = subprocess.Popen._execute_child
    killpg = os.killpg

    def wait_for_start():
        start_deadline = monotonic() + 4
        while not started.exists():
            assert monotonic() < start_deadline, "feedback child did not start"
            sleep(0.02)

    def signal_on_launch(child, *args, **kwargs):
        execute_child(child, *args, **kwargs)
        wait_for_start()
        os.kill(os.getpid(), signal.SIGINT if stop == "interrupt_on_launch" else signal.SIGTERM)

    def stop_after_start(child, *, timeout):
        wait_for_start()
        if stop == "interrupt":
            raise KeyboardInterrupt
        if stop in {"terminate", "interrupt_during_cleanup", "terminate_with_exited_group"}:
            os.kill(os.getpid(), signal.SIGTERM)
        return communicate(child, timeout=min(timeout, 0.1))

    def interrupt_then_killpg(pid, signum):
        os.kill(os.getpid(), signal.SIGINT)
        return killpg(pid, signum)

    def kill_then_report_exited_group(pid, signum):
        killpg(pid, signum)
        raise PermissionError(errno.EPERM, "group members have exited")

    stopping_error = {
        "timeout": SummaryError,
        "interrupt": KeyboardInterrupt,
        "terminate": SystemExit,
        "terminate_on_launch": SystemExit,
        "interrupt_on_launch": KeyboardInterrupt,
        "interrupt_during_cleanup": SystemExit,
        "interrupt_after_timeout": KeyboardInterrupt,
        "terminate_with_exited_group": SystemExit,
    }[stop]
    handler = signal.getsignal(signal.SIGTERM)
    started_at = monotonic()
    with monkeypatch.context() as patch:
        patch.setattr(subprocess.Popen, "communicate", stop_after_start)
        if stop.endswith("_on_launch"):
            patch.setattr(subprocess.Popen, "_execute_child", signal_on_launch)
        if stop in {"interrupt_during_cleanup", "interrupt_after_timeout"}:
            patch.setattr(summary_recovery.os, "killpg", interrupt_then_killpg)
        if stop == "terminate_with_exited_group":
            patch.setattr(summary_recovery.os, "killpg", kill_then_report_exited_group)
        with pytest.raises(stopping_error) as result:
            summary_recovery._comments(summary_recovery.Target("o", "r", 1), "fixture")
    if stop == "timeout":
        assert "timed out" in str(result.value)
    if stopping_error is SystemExit:
        assert result.value.code == 128 + signal.SIGTERM
        assert signal.getsignal(signal.SIGTERM) is handler
    assert monotonic() - started_at < 8, "feedback stopped only after the child exited naturally"

    pid, scratch = started.read_text().splitlines()
    assert not Path(scratch).exists()
    deadline = monotonic() + 1
    while True:
        process = subprocess.run(
            ["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True, check=False
        )
        assert process.returncode in {0, 1} and not process.stderr
        state = process.stdout.strip()
        if not state or state.startswith("Z"):
            break
        assert monotonic() < deadline, f"feedback process {pid} survived the timeout"
        sleep(0.02)


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ("interrupt", KeyboardInterrupt),
        ("interrupt_on_launch", KeyboardInterrupt),
        ("terminate_on_launch", SystemExit),
        ("interrupt_while_running", KeyboardInterrupt),
        ("terminate_while_running", SystemExit),
        ("interrupt_during_cleanup", SystemExit),
        ("interrupt_after_timeout", KeyboardInterrupt),
    ],
)
def test_stopping_a_github_request_stops_its_child(tmp_path, monkeypatch, stop, expected):
    started = tmp_path / "started"
    executable = tmp_path / "gh"
    executable.write_text('#!/bin/bash\necho "$$" > "$STARTED"\nexec sleep 12\n')
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("STARTED", str(started))

    execute_child = subprocess.Popen._execute_child
    communicate = subprocess.Popen.communicate
    kill = subprocess.Popen.kill

    def wait_for_start():
        deadline = monotonic() + 4
        while not started.exists():
            assert monotonic() < deadline, "GitHub CLI did not start"
            sleep(0.02)

    def interrupt_after_start(child, *args, **kwargs):
        wait_for_start()
        raise KeyboardInterrupt

    def signal_on_launch(child, *args, **kwargs):
        execute_child(child, *args, **kwargs)
        wait_for_start()
        os.kill(os.getpid(), signal.SIGTERM if stop == "terminate_on_launch" else signal.SIGINT)

    def signal_while_running(child, *args, **kwargs):
        wait_for_start()
        running = signal.SIGINT if stop == "interrupt_while_running" else signal.SIGTERM
        os.kill(os.getpid(), running)
        return communicate(child, *args, **kwargs)

    def interrupt_then_kill(child):
        os.kill(os.getpid(), signal.SIGINT)
        return kill(child)

    def time_out_after_start(child, *args, **kwargs):
        wait_for_start()
        raise subprocess.TimeoutExpired(child.args, 30)

    started_at = monotonic()
    with monkeypatch.context() as patch:
        if stop == "interrupt":
            patch.setattr(subprocess.Popen, "communicate", interrupt_after_start)
        elif stop.endswith("_on_launch"):
            patch.setattr(subprocess.Popen, "_execute_child", signal_on_launch)
        elif stop == "interrupt_after_timeout":
            patch.setattr(subprocess.Popen, "communicate", time_out_after_start)
            patch.setattr(subprocess.Popen, "kill", interrupt_then_kill)
        else:
            patch.setattr(subprocess.Popen, "communicate", signal_while_running)
            if stop == "interrupt_during_cleanup":
                patch.setattr(subprocess.Popen, "kill", interrupt_then_kill)
        with pytest.raises(expected):
            summary_comment.github_json("user")
    assert monotonic() - started_at < 8, "the request stopped only after the CLI exited"
    process = subprocess.run(
        ["ps", "-o", "stat=", "-p", started.read_text().strip()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.stdout.strip() in {"", "Z"}, "GitHub CLI survived the interrupt"


def test_an_armed_stop_signal_kills_first_and_holds_a_second_signal():
    kills = []

    def kill():
        kills.append("kill")
        os.kill(os.getpid(), signal.SIGINT)

    with pytest.raises(SystemExit) as result, summary_comment.held_stop_signals() as signals:
        signals.arm(kill)
        os.kill(os.getpid(), signal.SIGTERM)
    assert result.value.code == 128 + signal.SIGTERM
    assert kills == ["kill"]


def test_a_held_stop_signal_stops_a_failed_read_launch(monkeypatch):
    def fail_after_signal(child, *args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        raise OSError(errno.EAGAIN, "no processes")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess.Popen, "_execute_child", fail_after_signal)
        with pytest.raises(SystemExit):
            summary_comment.github_json("user")


@pytest.mark.parametrize("ending", ["fetch_failed", "timeout"])
def test_a_stop_signal_during_scratch_cleanup_waits_for_the_cleanup(tmp_path, monkeypatch, ending):
    executable = tmp_path / "gh"
    executable.write_text("#!/bin/bash\nexit 1\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    scratches = []
    rmtree = summary_recovery.TemporaryDirectory._rmtree

    def interrupt_then_remove(cls, name, *args, **kwargs):
        scratches.append(name)
        os.kill(os.getpid(), signal.SIGINT)
        return rmtree(name, *args, **kwargs)

    def time_out(child, *args, **kwargs):
        raise subprocess.TimeoutExpired(child.args, 45)

    with monkeypatch.context() as patch:
        patch.setattr(
            summary_recovery.TemporaryDirectory, "_rmtree", classmethod(interrupt_then_remove)
        )
        if ending == "timeout":
            patch.setattr(subprocess.Popen, "communicate", time_out)
        with pytest.raises(KeyboardInterrupt):
            summary_recovery._comments(summary_recovery.Target("o", "r", 1), "fixture")
    assert scratches and not Path(scratches[0]).exists()


def test_a_stop_signal_held_through_a_failed_launch_still_stops(monkeypatch):
    def fail_after_signal(child, *args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        raise OSError(errno.ENOENT, "fetcher missing")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess.Popen, "_execute_child", fail_after_signal)
        with pytest.raises(SystemExit) as result:
            summary_recovery._comments(summary_recovery.Target("o", "r", 1), "fixture")
    assert result.value.code == 128 + signal.SIGTERM


@pytest.mark.parametrize("field,suffix", [("branch", "\n"), ("branch", "..next"), ("sha", "\n")])
def test_history_append_rejects_a_malformed_base_ref(checkout, field, suffix):
    checkout.save_state()
    review_base = {"branch": "main", "sha": "1" * 40}
    review_base[field] += suffix
    entry = make_history_entry(
        head_sha_before=checkout.head,
        head_sha_after=checkout.head,
        review_base=review_base,
    )
    result = checkout.run(
        sys.executable,
        "pr_loop_state.py",
        "append-history",
        "--state",
        str(checkout.state),
        "--input-json",
        json.dumps({"entry": entry}),
    )
    expect(result, 2)
    assert f"review_base.{field}" in result.stderr
    assert checkout.saved()["history"] == []


def test_initial_approval_can_publish_with_the_draft_opt_in(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(draft=True, rollup=rollup())
    expect(
        checkout.publish(
            snapshot,
            "All review checks pass. CI is green.",
            status="SUCCESS",
            iteration=1,
            allow_draft=True,
        ),
        0,
    )
    assert checkout.published_body() == summary("All review checks pass. CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


def test_approval_uses_the_checked_out_branch_even_with_a_same_named_tag(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.git("tag", "topic")
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        0,
    )
    assert checkout.published_body() == summary("All review checks pass. CI is green.")


def test_pending_summary_statuses_match_publication_routes():
    schema = json.loads(pr_loop_state.STATE_SCHEMA_PATH.read_text())
    declared = schema["properties"]["pending_summary"]["properties"]["status"]["enum"]
    assert set(declared) == pr_loop_state.SUMMARY_STATUSES


def test_saved_causes_match_the_causes_the_cli_accepts():
    schema = json.loads(pr_loop_state.STATE_SCHEMA_PATH.read_text())
    declared = schema["properties"]["pending_summary"]["properties"]["causes"]["items"]["enum"]
    assert sorted(declared) == sorted(pr_loop_state.EXTERNAL_PUSH_CAUSES)


@pytest.mark.parametrize("mode", ["unconfirmed", "bad_gateway"])
def test_unconfirmed_patch_waits_for_the_original_write(checkout, mode):
    snapshot = checkout.save_state()
    checkout.set_remote(
        mode=mode, comment={"id": 11, "body": summary("old"), "user": {"login": "fixture"}}
    )
    expect(checkout.publish(snapshot, "late"), 16)
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1
    pending = checkout.saved()["pending_summary"]
    expect(checkout.publish(snapshot, "competing summary"), 15)
    assert checkout.saved()["pending_summary"] == pending
    assert checkout.remote_data()["writes"] == 1
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1"), 16)
    expect(checkout.recover(), 16)
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SETUP_ERROR"), 15)
    assert checkout.remote_data()["writes"] == 1
    sent = checkout.remote_data()["last_submission"]
    checkout.set_remote(comment={**sent, "id": 12})
    expect(checkout.recover(), 16)
    assert "attempt" in checkout.saved()["pending_summary"]
    checkout.set_remote(comment={**sent, "body": summary("late")})
    expect(checkout.recover(), 16)
    assert "attempt" in checkout.saved()["pending_summary"]
    attempt_id = checkout.saved()["pending_summary"]["attempt"]["id"]
    assert f"<!-- pr-review-loop-attempt:{attempt_id} -->" in sent["body"]
    wrong_attempt = "f" * 32 if attempt_id != "f" * 32 else "e" * 32
    checkout.set_remote(comment={**sent, "body": sent["body"].replace(attempt_id, wrong_attempt)})
    expect(checkout.recover(), 16)
    assert checkout.saved()["pending_summary"]["attempt"]["id"] == attempt_id
    assert checkout.remote_data()["writes"] == 1
    checkout.set_remote(comment=sent)
    expect(checkout.recover(), 0)
    assert checkout.remote_data()["writes"] == 1
    writes = [args for args in checkout.requests() if "--method" in args]
    assert len(writes) == 1
    assert writes[0][:3] == ["repos/o/r/issues/comments/11", "--method", "PATCH"]
    assert checkout.metrics() == ["NO_PROGRESS"]


def test_reconciliation_requires_the_attempts_authenticated_account(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(mode="unconfirmed")
    expect(checkout.publish(snapshot, "new"), 16)
    state = checkout.saved()
    state["pending_summary"]["attempt"]["actor"] = "other"
    checkout.save_state(**state)
    result = checkout.recover("--reconcile-only")
    expect(result, 16)
    assert "reconcile the pending summary as other" in result.stderr
    assert checkout.saved()["pending_summary"] == state["pending_summary"]
    assert checkout.remote_data()["writes"] == 1


def test_patch_receipt_for_another_comment_leaves_attempt_unconfirmed(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(
        receipt_id=12, comment={"id": 11, "body": summary("old"), "user": {"login": "fixture"}}
    )
    expect(checkout.publish(snapshot, "new"), 16)
    state = checkout.saved()
    assert "completed_at" not in state
    assert state["pending_summary"]["attempt"]["comment_id"] == 11
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("receipt", [{"body": summary("other")}, {"user": {"login": "other"}}])
def test_receipt_for_another_body_or_author_leaves_attempt_unconfirmed(checkout, receipt):
    snapshot = checkout.save_state()
    checkout.set_remote(receipt=receipt)
    expect(checkout.publish(snapshot, "new"), 16)
    state = checkout.saved()
    assert "completed_at" not in state
    assert state["pending_summary"]["attempt"]["comment_id"] is None
    assert checkout.remote_data()["writes"] == 1


def test_confirmed_rejection_clears_only_the_named_attempt(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(mode="unconfirmed")
    expect(checkout.publish(snapshot, "new"), 16)
    attempt = checkout.saved()["pending_summary"]["attempt"]
    expect(checkout.recover("--rejected-attempt", "different-attempt"), 15)
    assert checkout.saved()["pending_summary"]["attempt"] == attempt
    expect(checkout.recover("--rejected-attempt", attempt["id"]), 0)
    assert "attempt" not in checkout.saved()["pending_summary"]
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1
    checkout.set_remote(mode="ok")
    expect(checkout.recover(), 0)
    assert checkout.published_body() == summary("new")


def admit_publication(monkeypatch):
    # the test's launch patches would otherwise fire on the recheck's PR read, not the write.
    monkeypatch.setattr(pr_loop_state, "still_publishable", lambda *args: True)


def test_failed_gh_launch_leaves_summary_retryable(checkout, monkeypatch):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    state = checkout.saved()
    monkeypatch.setattr("pr_loop_state.authenticated_user", lambda: "fixture")
    monkeypatch.setattr("pr_loop_state.find_summary", lambda *args: None)
    admit_publication(monkeypatch)

    def fail_launch(*args, **kwargs):
        raise OSError(errno.ENOEXEC, "invalid executable")

    monkeypatch.setattr(summary_comment.subprocess, "Popen", fail_launch)
    with pytest.raises(SummaryError, match="GitHub CLI did not start"):
        _publish_pending(str(checkout.state), state, allow_draft=False)
    assert checkout.saved()["pending_summary"] == {"status": "NO_PROGRESS", "body": summary("new")}


def test_a_stop_held_through_a_rejected_write_launch_stops_after_clearing(checkout, monkeypatch):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    state = checkout.saved()
    monkeypatch.setattr("pr_loop_state.authenticated_user", lambda: "fixture")
    monkeypatch.setattr("pr_loop_state.find_summary", lambda *args: None)
    admit_publication(monkeypatch)

    def fail_after_signal(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        raise OSError(errno.EAGAIN, "no processes")

    monkeypatch.setattr(summary_comment.subprocess, "Popen", fail_after_signal)
    with pytest.raises(SystemExit) as result:
        _publish_pending(str(checkout.state), state, allow_draft=False)
    assert result.value.code == 128 + signal.SIGTERM
    assert checkout.saved()["pending_summary"] == {"status": "NO_PROGRESS", "body": summary("new")}


def use_fixture_gh(checkout, monkeypatch):
    monkeypatch.setenv("PATH", checkout.environment()["PATH"])
    monkeypatch.setenv("FIXTURE_REMOTE", str(checkout.remote))
    monkeypatch.setenv("FIXTURE_HEAD", checkout.head)
    monkeypatch.chdir(checkout.repo)
    monkeypatch.setattr(pr_loop_state, "authenticated_user", lambda: "fixture")
    monkeypatch.setattr(pr_loop_state, "find_summary", lambda *args: None)


@pytest.mark.parametrize("moment", ["communicate", "__exit__"])
def test_an_interrupt_after_the_response_still_clears_a_rejected_write(
    checkout, monkeypatch, moment
):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    checkout.set_remote(mode="rejected")
    use_fixture_gh(checkout, monkeypatch)
    admit_publication(monkeypatch)
    original = getattr(subprocess.Popen, moment)

    def interrupt_after_response(child, *args, **kwargs):
        if moment == "__exit__":
            os.kill(os.getpid(), signal.SIGINT)
            return original(child, *args, **kwargs)
        result = original(child, *args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)
        return result

    monkeypatch.setattr(subprocess.Popen, moment, interrupt_after_response)
    with pytest.raises(KeyboardInterrupt):
        _publish_pending(str(checkout.state), checkout.saved(), allow_draft=False)
    assert json.loads(checkout.remote.read_text())["writes"] == 1
    assert checkout.saved()["pending_summary"] == {"status": "NO_PROGRESS", "body": summary("new")}


@pytest.mark.parametrize("moment", ["saving the attempt", "launching the CLI"])
def test_an_interrupt_before_the_write_starts_sends_nothing(checkout, monkeypatch, moment):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    checkout.set_remote()
    use_fixture_gh(checkout, monkeypatch)
    admit_publication(monkeypatch)
    save = pr_loop_state.write_state_file
    execute_child = subprocess.Popen._execute_child

    def interrupt_after_saving_the_attempt(path, state):
        save(path, state)
        if "attempt" in state["pending_summary"]:
            os.kill(os.getpid(), signal.SIGINT)

    def interrupt_after_launch(child, *args, **kwargs):
        execute_child(child, *args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)

    if moment == "saving the attempt":
        monkeypatch.setattr(pr_loop_state, "write_state_file", interrupt_after_saving_the_attempt)
    else:
        monkeypatch.setattr(subprocess.Popen, "_execute_child", interrupt_after_launch)
    with pytest.raises(KeyboardInterrupt):
        _publish_pending(str(checkout.state), checkout.saved(), allow_draft=False)
    assert json.loads(checkout.remote.read_text())["writes"] == 0
    assert checkout.saved()["pending_summary"] == {"status": "NO_PROGRESS", "body": summary("new")}


def test_an_interrupt_while_handlers_are_restored_keeps_the_first_stop(monkeypatch):
    handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    set_handler = signal.signal
    restoring = False

    def interrupt_after_the_first_restore(signum, handler):
        nonlocal restoring
        previous = set_handler(signum, handler)
        if restoring:
            restoring = False
            os.kill(os.getpid(), signal.SIGINT)
        return previous

    try:
        with monkeypatch.context() as patch:
            patch.setattr(summary_comment.signal, "signal", interrupt_after_the_first_restore)
            stops = (SystemExit, KeyboardInterrupt)
            with pytest.raises(stops) as result, summary_comment.held_stop_signals():
                os.kill(os.getpid(), signal.SIGTERM)
                restoring = True
        restored = {signum: signal.getsignal(signum) for signum in handlers}
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
    assert result.type is SystemExit and result.value.code == 128 + signal.SIGTERM
    assert restored == handlers


def test_a_stop_after_the_write_reaches_github_keeps_its_attempt(checkout, monkeypatch):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    checkout.set_remote(stop_publisher=True)
    use_fixture_gh(checkout, monkeypatch)
    started_at = monotonic()
    with pytest.raises(SystemExit) as result:
        _publish_pending(str(checkout.state), checkout.saved(), allow_draft=False)
    assert monotonic() - started_at < 8, "the publisher waited for the CLI to exit"
    assert result.value.code == 128 + signal.SIGTERM
    assert checkout.remote_data()["writes"] == 1
    assert checkout.saved()["pending_summary"]["attempt"]["actor"] == "fixture"


def test_timed_out_summary_write_keeps_its_attempt(checkout, monkeypatch):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    monkeypatch.setattr(pr_loop_state, "authenticated_user", lambda: "fixture")
    monkeypatch.setattr(pr_loop_state, "find_summary", lambda *args: None)
    admit_publication(monkeypatch)
    child = MagicMock()
    child.communicate.side_effect = subprocess.TimeoutExpired("gh api", 30)
    monkeypatch.setattr(summary_comment.subprocess, "Popen", lambda *args, **kwargs: child)
    with pytest.raises(SummaryError, match="is unconfirmed"):
        _publish_pending(str(checkout.state), checkout.saved(), allow_draft=False)
    saved = checkout.saved()
    assert saved["pending_summary"]["attempt"]["actor"] == "fixture"
    assert "completed_at" not in saved


def test_failed_attempt_clear_preserves_the_rejection_diagnostic(checkout, monkeypatch):
    checkout.save_state(pending_summary={"status": "NO_PROGRESS", "body": summary("new")})
    put_state = pr_loop_state.write_state_file

    def fail_clear(path, state):
        if "attempt" not in state["pending_summary"]:
            raise pr_loop_state.StateValidationError("storage is full")
        put_state(path, state)

    use_fixture_gh(checkout, monkeypatch)
    monkeypatch.setattr(pr_loop_state, "write_state_file", fail_clear)

    def reject(*args):
        raise summary_comment.MutationRejected("GitHub rejected the summary write (HTTP 422)")

    monkeypatch.setattr(pr_loop_state, "write_summary", reject)
    with pytest.raises(SummaryError) as error:
        _publish_pending(str(checkout.state), checkout.saved(), allow_draft=False)
    attempt = checkout.saved()["pending_summary"]["attempt"]
    assert all(text in str(error.value) for text in ["HTTP 422", attempt["id"], "storage is full"])


@pytest.mark.parametrize("owned", [False, True])
def test_only_owned_markers_are_candidates(checkout, owned):
    snapshot = checkout.save_state()
    foreign = {"id": 44, "body": summary("foreign"), "user": {"login": "other"}}
    empty = {"id": 45, "body": None, "user": None}
    original = {
        "id": 11,
        "body": summary("old").replace("\n", "\r\n"),
        "user": {"login": "fixture"},
    }
    checkout.set_remote(comment=original if owned else None, feedback=[foreign, empty])
    expect(checkout.publish(snapshot, "new"), 0)
    mutation = [args for args in checkout.requests() if "--method" in args]
    expected = (
        ["repos/o/r/issues/comments/11", "--method", "PATCH"]
        if owned
        else ["repos/o/r/issues/1/comments", "--method", "POST"]
    )
    assert [args[:3] for args in mutation] == [expected]
    assert checkout.published_body() == summary("new")


def test_missing_summary_ownership_does_not_allow_a_mutation(checkout):
    snapshot = checkout.save_state()
    checkout.set_remote(comment={"id": 11, "body": summary("old"), "user": None})
    result = checkout.publish(snapshot, "new")
    expect(result, 16)
    assert "ownership is missing" in result.stderr
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 0


def test_duplicate_owned_summaries_do_not_allow_a_mutation(checkout):
    snapshot = checkout.save_state()
    owned = {"id": 11, "body": summary("old"), "user": {"login": "fixture"}}
    checkout.set_remote(comment=owned, feedback=[{**owned, "id": 12}])
    result = checkout.publish(snapshot, "new")
    expect(result, 16)
    assert "duplicate owned summary markers" in result.stderr
    assert checkout.remote_data()["writes"] == 0


@pytest.mark.parametrize(
    "ineligible",
    [
        {"draft": True},
        *({"head_branch": name} for name in sorted(summary_recovery._PROTECTED_BRANCHES)),
        {"head_branch": "topic", "base": "topic"},
    ],
)
def test_ineligible_pr_can_reconcile_before_gate_without_a_write(checkout, ineligible):
    snapshot = checkout.save_state()
    observe = (
        sys.executable,
        "pr_loop_state.py",
        "select-loop",
        "--observe",
        "--state",
        str(checkout.state),
        "--owner",
        "o",
        "--repo",
        "r",
        "--pr-number",
        "1",
    )
    assert "pending_summary" not in json.loads(expect(checkout.run(*observe), 0))
    checkout.set_remote(mode="unconfirmed")
    expect(checkout.publish(snapshot, "created late"), 16)
    assert json.loads(expect(checkout.run(*observe), 0))["pending_summary"] is True
    checkout.set_remote(**ineligible, comment=checkout.remote_data()["last_submission"])
    expect(checkout.recover("--reconcile-only"), 0)
    assert "attempt" not in checkout.saved()["pending_summary"]
    result = checkout.recover()
    expect(result, 16)
    assert "not eligible for review-loop writes" in result.stderr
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


def test_user_stopped_run_publishes_its_summary_and_completes(checkout):
    snapshot = checkout.save_state()
    expect(checkout.publish(snapshot, "stopped on request", status="USER_STOPPED"), 0)
    assert checkout.published_body() == summary("stopped on request")
    assert checkout.saved()["status"] == "user_stopped"
    assert checkout.metrics() == ["USER_STOPPED"]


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


def test_dry_run_scope_abort_completes_without_github_calls(checkout):
    checkout.save_state(dry_run=True, pr_scope=make_step_pr_scope())
    expect(checkout.run("bash", "write_terminal_metric.sh", status="SCOPE_SPLIT_RECOMMENDED"), 0)
    assert checkout.saved()["status"] == "scope_split_recommended"
    assert "completed_at" in checkout.saved()
    assert checkout.metrics() == ["SCOPE_SPLIT_RECOMMENDED"]
    assert checkout.requests() == []


def test_existing_external_push_summary_can_retry_from_a_dirty_checkout(checkout):
    snapshot = checkout.save_state()
    (checkout.repo / "untracked").write_text("existing work")
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "working tree is dirty", status="EXTERNAL_PUSH", causes=["dirty_tree"]
        ),
        16,
    )
    checkout.set_remote(mode="ok")
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1"), 16)
    expect(checkout.recover(), 0)
    assert checkout.published_body() == summary("working tree is dirty")
    assert checkout.metrics() == ["EXTERNAL_PUSH"]
    assert (checkout.repo / "untracked").read_text() == "existing work"


@pytest.mark.parametrize("base_restored", [False, True])
def test_existing_base_change_summary_rechecks_its_cause(checkout, base_restored):
    snapshot = approval_snapshot(checkout, max_iterations=2, base_sha=checkout.base)
    moved = checkout.advance_base(CONFLICT_TIP)
    checkout.set_remote(mode="rejected", base_sha=moved)
    expect(
        checkout.publish(
            snapshot, "PR base changed", status="EXTERNAL_PUSH", iteration=1, base_changed=True
        ),
        16,
    )
    checkout.set_remote(mode="ok", base_sha=checkout.base if base_restored else moved)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    if base_restored:
        assert result["action"] == "continue"
        assert checkout.saved()["force_full_panel"]
        assert checkout.remote_data()["writes"] == 1
        return
    assert result["action"] == "complete" and result["terminal_status"] == "EXTERNAL_PUSH"
    assert checkout.published_body() == summary("PR base changed")
    assert checkout.metrics() == ["EXTERNAL_PUSH"]


@pytest.mark.parametrize("recovering", [False, True])
def test_a_base_change_summary_is_rechecked_after_marker_lookup(checkout, recovering):
    snapshot = approval_snapshot(checkout, max_iterations=2, base_sha=checkout.base)
    moved = checkout.advance_base(CONFLICT_TIP)
    checkout.set_remote(base_sha=moved)
    expected_writes = 0
    if recovering:
        checkout.set_remote(mode="rejected")
        expect(
            checkout.publish(
                snapshot, "PR base changed", status="EXTERNAL_PUSH", iteration=1, base_changed=True
            ),
            16,
        )
        expected_writes = 1
    checkout.set_remote(mode="ok", base_during_lookup=checkout.base)
    if recovering:
        result = checkout.recover(iteration=1)
    else:
        result = checkout.publish(
            snapshot, "PR base changed", status="EXTERNAL_PUSH", iteration=1, base_changed=True
        )
    retry = json.loads(expect(result, 17))
    assert retry == {
        "action": "recover",
        "identity": ["o", "r", 1, checkout.generation],
        "iteration": 1,
    }
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == expected_writes
    resumed = json.loads(expect(checkout.recover(iteration=1), 0))
    assert resumed["action"] == "continue"
    assert checkout.saved()["force_full_panel"]


def publish_with_lookup_change(checkout, snapshot, text, recovering, change, **options):
    """publish with `change` applied during the marker lookup, directly or from recovery."""
    if recovering:
        checkout.set_remote(mode="rejected")
        expect(checkout.publish(snapshot, text, **options), 16)
        checkout.set_remote(mode="ok")
    checkout.set_remote(**change)
    if not recovering:
        return checkout.publish(snapshot, text, **options)
    return checkout.recover(*(["--allow-draft"] if options.get("allow_draft") else []))


@pytest.mark.parametrize("recovering", [False, True])
def test_a_cleared_external_push_is_rechecked_after_marker_lookup(checkout, recovering):
    snapshot = checkout.save_state()
    untracked = checkout.repo / "untracked"
    untracked.write_text("existing work")
    result = publish_with_lookup_change(
        checkout,
        snapshot,
        "working tree is dirty",
        recovering,
        {"remove_during_lookup": str(untracked)},
        status="EXTERNAL_PUSH",
        causes=["dirty_tree"],
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == int(recovering)
    resumed = json.loads(expect(checkout.recover(), 0))
    assert resumed["action"] == "continue"
    assert checkout.saved()["force_full_panel"]


def commit_untracked(checkout):
    checkout.git("add", "untracked")
    checkout.commit("user commit")


def restore_remote_after_a_loop_commit(checkout):
    checkout.set_remote(head_sha=checkout.head)


@pytest.mark.parametrize(
    ("cause", "setup", "clear"),
    [
        # the user commits the files a dirty-tree summary describes before it posts.
        (
            "dirty_tree",
            lambda checkout: (checkout.repo / "untracked").write_text("user work"),
            commit_untracked,
        ),
        # the remote comes back while the loop's own unpushed commit still differs.
        (
            "remote_head",
            lambda checkout: (
                (checkout.repo / "f").write_text("loop fix"),
                checkout.commit("loop fix", "-a"),
                checkout.set_remote(head_sha="f" * 40),
            ),
            restore_remote_after_a_loop_commit,
        ),
        # the user returns to the reviewed branch, leaving work in the tree.
        (
            "branch",
            lambda checkout: (
                (checkout.repo / "untracked").write_text("user work"),
                checkout.git("switch", "-q", "-c", "elsewhere"),
            ),
            lambda checkout: checkout.git("switch", "-q", "topic"),
        ),
    ],
)
def test_a_cleared_cause_renders_again_while_another_mismatch_remains(
    checkout, cause, setup, clear
):
    snapshot = checkout.save_state()
    setup(checkout)
    checkout.set_remote(mode="rejected")
    expect(checkout.publish(snapshot, "stale cause", status="EXTERNAL_PUSH", causes=[cause]), 16)
    checkout.set_remote(mode="ok")
    clear(checkout)
    rendered = json.loads(expect(checkout.recover(), 0))
    assert rendered["action"] == "render"
    assert rendered["state"]["pending_summary"]["replacement"] == {
        "status": "EXTERNAL_PUSH",
        "reason": "the recorded external change cleared but the checkout or PR head still differs",
    }
    expect(checkout.publish_replacement(rendered, "checkout differs"), 0)
    assert checkout.published_body() == summary("checkout differs")
    assert checkout.metrics() == ["EXTERNAL_PUSH"]


@pytest.mark.parametrize("recovering", [False, True])
def test_a_cause_cleared_during_marker_lookup_holds_while_another_mismatch_remains(
    checkout, recovering
):
    snapshot = checkout.save_state()
    untracked = checkout.repo / "untracked"
    untracked.write_text("user work")
    (checkout.repo / "f").write_text("user commit")
    checkout.commit("user commit", "-a")
    result = publish_with_lookup_change(
        checkout,
        snapshot,
        "working tree is dirty",
        recovering,
        {"remove_during_lookup": str(untracked)},
        status="EXTERNAL_PUSH",
        causes=["dirty_tree"],
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == int(recovering)
    rendered = json.loads(expect(checkout.recover(), 0))
    assert rendered["action"] == "render"
    assert rendered["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"


def test_every_recorded_cause_must_still_hold(checkout):
    snapshot = checkout.save_state()
    (checkout.repo / "f").write_text("loop fix")
    checkout.commit("loop fix", "-a")
    checkout.set_remote(mode="rejected", head_sha="f" * 40)
    expect(
        checkout.publish(
            snapshot,
            "local and remote heads moved",
            status="EXTERNAL_PUSH",
            causes=["remote_head", "local_head", "remote_head"],
        ),
        16,
    )
    assert checkout.saved()["pending_summary"]["causes"] == ["local_head", "remote_head"]
    checkout.set_remote(mode="ok", head_sha=checkout.head)
    rendered = json.loads(expect(checkout.recover(), 0))
    assert rendered["action"] == "render"
    assert rendered["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    assert checkout.remote_data()["writes"] == 1


def test_a_recorded_cause_that_still_holds_publishes_beside_a_new_mismatch(checkout):
    snapshot = checkout.save_state()
    (checkout.repo / "untracked").write_text("user work")
    (checkout.repo / "f").write_text("user commit")
    checkout.commit("user commit", "-a")
    expect(
        checkout.publish(snapshot, "dirty tree", status="EXTERNAL_PUSH", causes=["dirty_tree"]), 0
    )
    assert checkout.published_body() == summary("dirty tree")
    assert checkout.saved()["status"] == "external_push"


def test_a_saved_external_push_without_causes_holds_on_any_mismatch(checkout):
    checkout.save_state(pending_summary={"status": "EXTERNAL_PUSH", "body": summary("old")})
    (checkout.repo / "f").write_text("user commit")
    checkout.commit("user commit", "-a")
    result = json.loads(expect(checkout.recover(), 0))
    assert result["action"] == "complete"
    assert checkout.published_body() == summary("old")


@pytest.mark.parametrize(
    ("status", "causes", "base_changed", "error"),
    [
        ("EXTERNAL_PUSH", [], False, "an EXTERNAL_PUSH summary requires --cause"),
        ("EXTERNAL_PUSH", ["branch"], True, "--cause requires a non-base EXTERNAL_PUSH summary"),
        ("NO_PROGRESS", ["branch"], False, "--cause requires a non-base EXTERNAL_PUSH summary"),
    ],
)
def test_a_new_summary_takes_causes_only_for_a_non_base_external_push(
    checkout, status, causes, base_changed, error
):
    snapshot = checkout.save_state()
    result = checkout.publish(
        snapshot, "x", status=status, causes=causes, base_changed=base_changed
    )
    expect(result, 2)
    assert error in result.stderr
    assert "pending_summary" not in checkout.saved()
    assert checkout.requests() == []


def test_a_replacement_render_rejects_causes(checkout):
    snapshot = checkout.save_state()
    (checkout.repo / "untracked").write_text("user work")
    checkout.set_remote(mode="rejected")
    expect(checkout.publish(snapshot, "dirty", status="EXTERNAL_PUSH", causes=["dirty_tree"]), 16)
    checkout.set_remote(mode="ok")
    commit_untracked(checkout)
    rendered = json.loads(expect(checkout.recover(), 0))
    replacement = checkout.root / "replacement.json"
    replacement.write_text(json.dumps(rendered["state"]))
    result = checkout.publish(
        replacement,
        "checkout differs",
        status="EXTERNAL_PUSH",
        causes=["local_head"],
        generation=rendered["identity"][-1],
        iteration=rendered["iteration"],
    )
    expect(result, 2)
    assert "--cause applies only to a new summary" in result.stderr
    assert checkout.saved()["pending_summary"] == rendered["state"]["pending_summary"]


@pytest.mark.parametrize("recovering", [False, True])
def test_a_draft_made_during_marker_lookup_holds_a_needs_attention_summary(checkout, recovering):
    snapshot = checkout.save_state()
    result = publish_with_lookup_change(
        checkout, snapshot, "stuck", recovering, {"draft_during_lookup": True}
    )
    assert json.loads(expect(result, 17))["action"] == "recover"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == int(recovering)
    held = checkout.recover()
    expect(held, 16)
    assert "not eligible for review-loop writes" in held.stderr


@pytest.mark.parametrize("recovering", [False, True])
def test_the_draft_opt_in_admits_a_needs_attention_summary(checkout, recovering):
    snapshot = checkout.save_state()
    result = publish_with_lookup_change(
        checkout, snapshot, "stuck", recovering, {"draft_during_lookup": True}, allow_draft=True
    )
    expect(result, 0)
    assert checkout.published_body() == summary("stuck")
    assert checkout.metrics() == ["NO_PROGRESS"]


@pytest.mark.parametrize("recovering", [False, True])
def test_a_regression_summary_publishes_beside_a_concurrent_edit(checkout, recovering):
    snapshot = checkout.save_state()
    result = publish_with_lookup_change(
        checkout,
        snapshot,
        "tests regressed",
        recovering,
        {"create_during_lookup": str(checkout.repo / "concurrent")},
        status="TESTS_REGRESSED",
    )
    expect(result, 0)
    assert checkout.published_body() == summary("tests regressed")
    assert checkout.metrics() == ["TESTS_REGRESSED"]


def test_recovery_returns_the_current_selection_when_publication_is_interrupted(checkout):
    snapshot = approval_snapshot(checkout, base_sha=checkout.base)
    moved = checkout.advance_base(CONFLICT_TIP)
    checkout.set_remote(mode="rejected", base_sha=moved)
    expect(
        checkout.publish(
            snapshot, "PR base changed", status="EXTERNAL_PUSH", iteration=1, base_changed=True
        ),
        16,
    )
    checkout.set_remote(mode="ok", base_sha=checkout.base)
    replacement = json.loads(expect(checkout.recover(iteration=1), 0))
    assert replacement["state"]["pending_summary"]["replacement"]["status"] == "MAX_ITERATIONS"
    previous = replacement["identity"][-1]

    checkout.set_remote(base_sha=moved, base_during_lookup=checkout.base)
    retry = json.loads(expect(checkout.recover(iteration=1, generation=previous), 17))
    assert retry["action"] == "recover"
    assert retry["identity"][-1] != previous
    assert checkout.remote_data()["writes"] == 1
    assert "completed_at" not in checkout.saved()
    expect(checkout.recover(iteration=1, generation=previous), 15)

    resumed = checkout.recover(iteration=retry["iteration"], generation=retry["identity"][-1])
    assert json.loads(expect(resumed, 0))["action"] == "render"


def test_restored_base_and_dirty_checkout_replace_the_saved_reason(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2, base_sha=checkout.base)
    checkout.set_remote(mode="rejected", base_sha=checkout.advance_base(CONFLICT_TIP))
    expect(
        checkout.publish(
            snapshot, "PR base changed", status="EXTERNAL_PUSH", iteration=1, base_changed=True
        ),
        16,
    )
    (checkout.repo / "local-work").write_text("keep")
    checkout.set_remote(mode="ok", base_sha=checkout.base)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["action"] == "render"
    replacement = result["state"]["pending_summary"]["replacement"]
    assert replacement["status"] == "EXTERNAL_PUSH" and "checkout" in replacement["reason"]
    assert checkout.remote_data()["writes"] == 1


def test_recovery_reads_a_non_utf8_local_branch_as_a_checkout_change(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    # packed-refs holds the name because macOS rejects it as a loose ref file name.
    with (checkout.repo / ".git" / "packed-refs").open("ab") as refs:
        refs.write(f"{checkout.head} ".encode() + b"refs/heads/topic-\xe9\n")
    checkout.git("symbolic-ref", "HEAD", "refs/heads/topic-\udce9")
    checkout.set_remote(mode="ok")
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    replacement = result["state"]["pending_summary"]["replacement"]
    assert replacement["status"] == "EXTERNAL_PUSH" and "checkout" in replacement["reason"]
    assert checkout.remote_data()["writes"] == 1


def test_cleared_checkout_failure_does_not_replay_external_push(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2, base_sha=checkout.base)
    untracked = checkout.repo / "temporary"
    untracked.write_text("fixture work")
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot,
            "working tree is dirty",
            status="EXTERNAL_PUSH",
            iteration=1,
            causes=["dirty_tree"],
        ),
        16,
    )
    untracked.unlink()
    checkout.set_remote(mode="ok", base_sha=checkout.advance_base(CONFLICT_TIP))
    result = json.loads(expect(checkout.recover(iteration=1), 0))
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
    assert checkout.published_body() == summary("1600 lines")


def approval_snapshot(checkout, *, max_iterations=1, branch="main", base_sha="1" * 40, **updates):
    checkout.set_remote(base=branch, base_sha=base_sha, rollup=rollup())
    entry = make_history_entry(
        iteration=1,
        head_sha_before=checkout.head,
        head_sha_after=checkout.head,
        review_base={"branch": branch, "sha": base_sha},
        reviewers_completed=["correctness"],
        human_comments=comments(),
        adversary={
            "reviewer": "adversary",
            "verdict": "approve",
            "findings": [],
            "evidence": {"files_read": ["README.md"]},
        },
    )
    entry.update(updates)
    return checkout.save_state(
        iteration=1,
        history=[entry],
        max_iterations=max_iterations,
        approvers_required_list=["correctness"],
    )


def test_last_iteration_retries_success_and_refreshes_ci_wording(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=None)
    expect(
        checkout.publish(
            snapshot,
            "All review checks pass. No CI checks were found on this PR.",
            status="SUCCESS",
            iteration=1,
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollups=[None] * 5 + [rollup()])
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1", iteration=1), 16)
    completed = json.loads(expect(checkout.recover("--interval", "0", iteration=1), 0))
    assert completed == {"action": "complete", "terminal_status": "SUCCESS", "reason": ""}
    assert checkout.published_body() == summary("All review checks pass. CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


@pytest.mark.parametrize("other_branch", ["different", "topic\u00a0"])
def test_same_sha_branch_change_takes_precedence_over_pending_success(checkout, other_branch):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok")
    checkout.git("switch", "-q", "-c", other_branch)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["action"] == "render"
    assert result["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


def test_checkout_guard_preserves_a_matching_branch_name(checkout, monkeypatch):
    branch = "topic\u00a0"
    checkout.git("switch", "-q", "-c", branch)
    monkeypatch.chdir(checkout.repo)
    pr_loop_state._require_checkout(branch, checkout.head)


def test_recovery_approves_when_base_branch_is_ahead_of_recorded_base(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok")
    completed = json.loads(expect(checkout.recover(iteration=1), 0))
    assert completed == {"action": "complete", "terminal_status": "SUCCESS", "reason": ""}
    assert checkout.published_body() == summary("All review checks pass. CI is green.")


def test_pr_refs_cli_reports_refs_or_fails_cleanly(checkout):
    result = checkout.run("python3", "pr_refs.py", "o", "r", "1")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert json.loads(result.stdout) == {
        "head": checkout.head,
        "base": {"branch": "main", "sha": "1" * 40},
    }
    checkout.set_remote(base_ref=None)
    result = checkout.run("python3", "pr_refs.py", "o", "r", "1")
    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr.startswith("pr_refs: ")


@pytest.mark.parametrize("args", [("o", "r", "notanumber"), ("o", "r")])
def test_pr_refs_cli_rejects_bad_arguments_with_usage(checkout, args):
    result = checkout.run("python3", "pr_refs.py", *args)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr.startswith("usage: pr_refs.py ")


def test_approval_accepts_a_valid_nonbreaking_space_base(checkout):
    snapshot = approval_snapshot(checkout, branch="\u00a0")
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        0,
    )
    assert checkout.published_body() == summary("All review checks pass. CI is green.")


def test_checkout_with_hidden_untracked_files_is_unsafe(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.git("config", "status.showUntrackedFiles", "no")
    (checkout.repo / "hidden").write_text("keep this")
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    assert checkout.remote_data()["writes"] == 1


def test_pending_check_resets_no_check_streak(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(
        mode="ok", rollups=[None] * 5 + [rollup("PENDING"), None, None, None, rollup()]
    )
    expect(checkout.recover("--interval", "0", "--timeout", "10", iteration=1), 0)
    assert checkout.published_body() == summary("All review checks pass. CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


def test_pass_before_final_feedback_fetch_resets_no_check_streak(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollups=[None] * 5 + [rollup()] + [None] * 4 + [rollup()])
    expect(checkout.recover("--interval", "0", "--timeout", "10", iteration=1), 0)
    assert checkout.published_body() == summary("All review checks pass. CI is green.")


def test_final_status_context_failure_blocks_replay_after_green_ci(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    failed = rollup()
    failed["contexts"].update(
        totalCount=2,
        statusContextCount=1,
        statusContextCountsByState=[{"count": 1, "state": "FAILURE"}],
    )
    checkout.set_remote(mode="ok", rollups=[rollup(), rollup(), failed])
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["ci"] == "fail"
    assert checkout.remote_data()["writes"] == 1


def test_failed_feedback_refresh_leaves_approval_retryable(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(
        mode="ok",
        incomplete_feedback=True,
        rollups=[rollup(), rollup(), rollup("FAILURE")],
    )
    result = checkout.recover(iteration=1)
    expect(result, 16)
    assert "could not refresh review feedback" in result.stderr
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1
    checkout.set_remote(incomplete_feedback=False, rollup=rollup())
    expect(checkout.recover(iteration=1), 0)
    assert checkout.metrics() == ["SUCCESS"]


def test_recovery_waits_for_the_matching_origin(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok")
    checkout.git("remote", "set-url", "origin", "https://github.com/other/r.git")
    result = checkout.recover(iteration=1)
    expect(result, 16)
    assert "checkout origin" in result.stderr
    assert checkout.remote_data()["writes"] == 1
    checkout.git("remote", "set-url", "origin", "https://github.com/o/r.git")
    expect(checkout.recover(iteration=1), 0)
    assert checkout.metrics() == ["SUCCESS"]


def test_recovery_reports_an_undecodable_origin_diagnostic(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    stub = checkout.root / "undecodable-git"
    stub.mkdir()
    (stub / "git").write_text(
        "#!/bin/bash\n"
        'if [[ "$1 $2" == "remote get-url" ]]; then printf "fatal: \\377\\n" >&2; exit 2; fi\n'
        f'exec {shutil.which("git")} "$@"\n'
    )
    (stub / "git").chmod(0o755)
    path = f"{stub}:{checkout.environment()['PATH']}"
    result = checkout.recover(iteration=1, env={"PATH": path})
    expect(result, 16)
    assert "cannot verify checkout origin" in result.stderr
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("base", "main..next"),
        ("base_sha", "not-a-sha"),
        ("head_sha", "not-a-sha"),
        ("ci_head_sha", "not-a-sha"),
        ("base_during_feedback", "not-a-sha"),
        ("base_ref", None),
    ],
)
def test_recovery_rejects_malformed_ref_metadata(checkout, field, value):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", **{field: value})
    result = checkout.recover(iteration=1)
    expect(result, 16)
    assert "could not verify current PR metadata" in result.stderr
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert checkout.remote_data()["writes"] == 1


def test_recovery_distinguishes_an_unavailable_origin(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.git("remote", "remove", "origin")
    result = checkout.recover(iteration=1)
    expect(result, 16)
    assert "cannot verify checkout origin" in result.stderr
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("change", ["retarget", "rewritten"])
def test_recovery_cannot_replay_an_approval_after_the_base_changes(checkout, change):
    reviewed_branch = "release-base" if change == "retarget" else "main"
    snapshot = approval_snapshot(checkout, branch=reviewed_branch, base_sha=checkout.base)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    remote_sha = checkout.rewrite_base() if change == "rewritten" else checkout.base
    checkout.set_remote(mode="ok", base="main", base_sha=remote_sha)
    rendered = json.loads(expect(checkout.recover(iteration=1), 0))
    assert rendered["state"]["pending_summary"]["replacement"]["status"] == "EXTERNAL_PUSH"
    expect(checkout.publish_replacement(rendered, "review context changed"), 0)
    assert checkout.published_body() == summary("review context changed")
    assert checkout.metrics() == ["EXTERNAL_PUSH"]


def test_recovery_completes_an_approval_after_the_base_fast_forwards(checkout):
    snapshot = approval_snapshot(checkout, base_sha=checkout.base)
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", base_sha=checkout.advance_base(CLEAN_TIP))
    completed = json.loads(expect(checkout.recover(iteration=1), 0))
    assert completed == {"action": "complete", "terminal_status": "SUCCESS", "reason": ""}
    assert checkout.metrics() == ["SUCCESS"]


def test_recovery_reports_a_failed_base_fetch_instead_of_passing(checkout):
    snapshot = approval_snapshot(checkout, base_sha=checkout.base)
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", base_sha=checkout.advance_base(CLEAN_TIP))
    (checkout.bin / "ssh").write_text("#!/bin/sh\nexit 255\n")
    result = checkout.recover(iteration=1)
    expect(result, 16)
    assert "cannot verify PR base" in result.stderr
    assert checkout.saved()["pending_summary"]["status"] == "SUCCESS"


@pytest.mark.parametrize("ci_error", [True, "graphql_errors"])
def test_ci_lookup_error_routes_to_indeterminate_ci_without_publishing(checkout, ci_error):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", ci_error=ci_error)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    replacement = result["state"]["pending_summary"]["replacement"]
    assert replacement["status"] == "CI_STUCK"
    assert replacement["ci"] == "indeterminate"
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("retry", [False, True])
def test_a_request_specific_ci_error_still_publishes_its_replacement(checkout, retry):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", ci_error="per_request")
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "CI_STUCK"
    if retry:
        checkout.set_remote(mode="rejected")
        expect(checkout.publish_replacement(result, "CI could not be read"), 16)
        checkout.set_remote(mode="ok")
        expect(checkout.recover(iteration=1, generation=result["identity"][-1]), 0)
    else:
        expect(checkout.publish_replacement(result, "CI could not be read"), 0)
    assert checkout.published_body() == summary("CI could not be read")
    assert checkout.metrics() == ["CI_STUCK"]


def test_a_saved_replacement_body_must_be_recovered_before_another_publish(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", ci_error=True)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    checkout.set_remote(mode="rejected")
    expect(checkout.publish_replacement(result, "CI could not be read"), 16)
    pending = checkout.saved()["pending_summary"]
    assert "body" in pending["replacement"]
    checkout.set_remote(mode="ok")
    saved = checkout.root / "saved.json"
    saved.write_text(json.dumps(checkout.saved()))
    published = checkout.publish(
        saved,
        "different text",
        generation=result["identity"][-1],
        iteration=result["iteration"],
        status="CI_STUCK",
    )
    expect(published, 15)
    assert "recover the pending summary before publishing" in published.stderr
    assert checkout.saved()["pending_summary"] == pending
    assert checkout.remote_data()["writes"] == 2


def test_replacement_publishes_only_under_its_rendered_status(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", ci_error=True)
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    pending = result["state"]["pending_summary"]
    assert pending["replacement"]["status"] == "CI_STUCK"
    replacement = checkout.root / "replacement.json"
    replacement.write_text(json.dumps(result["state"]))
    published = checkout.publish(
        replacement,
        "CI could not be read",
        generation=result["identity"][-1],
        iteration=result["iteration"],
        status="NO_PROGRESS",
    )
    expect(published, 15)
    assert "rendered replacement summary changed" in published.stderr
    assert checkout.saved()["pending_summary"] == pending
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("boundary", ["before_rendered_publish", "during_lookup", "during_replay"])
def test_replacement_cannot_publish_after_its_ci_evidence_changes(checkout, boundary):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollup=rollup("FAILURE"))
    result = json.loads(expect(checkout.recover(iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "MAX_ITERATIONS"
    generation = result["identity"][-1]
    if boundary == "during_replay":
        checkout.set_remote(mode="rejected")
        expect(checkout.publish_replacement(result, "CI failed"), 16)
        checkout.set_remote(mode="ok", rollup_during_lookup=rollup())
        publication = checkout.recover(iteration=1, generation=generation)
        completed_attempts = 2
    else:
        key = "rollup_during_lookup" if boundary == "during_lookup" else "rollup"
        checkout.set_remote(**{key: rollup()})
        publication = checkout.publish_replacement(result, "CI failed")
        completed_attempts = 1
    assert json.loads(expect(publication, 17)) == {
        "action": "recover",
        "identity": result["identity"],
        "iteration": 1,
    }
    assert checkout.remote_data()["writes"] == completed_attempts
    assert "completed_at" not in checkout.saved()
    expect(checkout.recover(iteration=1, generation=generation), 0)
    assert checkout.published_body() == summary("All review checks pass. CI is green.")
    assert checkout.metrics() == ["SUCCESS"]


@pytest.mark.parametrize(
    "check_state, terminal", [("FAILURE", "MAX_ITERATIONS"), ("PENDING", "CI_STUCK")]
)
def test_ci_that_no_longer_permits_success_replaces_terminal_intent(
    checkout, check_state, terminal
):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollup=rollup(check_state))
    result = json.loads(expect(checkout.recover("--timeout", "0", iteration=1), 0))
    assert result["action"] == "render"
    assert result["state"]["pending_summary"]["replacement"]["status"] == terminal
    assert "completed_at" not in checkout.saved()
    assert checkout.remote_data()["writes"] == 1


def test_timed_out_recovery_can_publish_after_ci_becomes_empty(checkout):
    snapshot = approval_snapshot(checkout)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollup=rollup("PENDING"))
    result = json.loads(expect(checkout.recover("--timeout", "0", iteration=1), 0))
    assert result["state"]["pending_summary"]["replacement"]["status"] == "CI_STUCK"
    checkout.set_remote(rollup=None)
    expect(checkout.publish_replacement(result, "CI indeterminate"), 0)
    assert checkout.published_body() == summary("CI indeterminate")
    assert checkout.metrics() == ["CI_STUCK"]


def test_ci_failure_restarts_review_with_budget_remaining(checkout):
    snapshot = approval_snapshot(checkout, max_iterations=2)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
    checkout.set_remote(mode="ok", rollup=rollup("FAILURE"))
    resumed = json.loads(expect(checkout.recover(iteration=1), 0))
    assert resumed["action"] == "continue" and resumed["reason"] == "current CI is failing"
    assert resumed["identity"][-1] != checkout.generation
    assert resumed["iteration"] == 1
    saved = checkout.saved()
    assert saved["force_full_panel"] and "completed_at" not in saved
    assert "pending_summary" not in saved
    assert checkout.remote_data()["writes"] == 1


@pytest.mark.parametrize("max_iterations, action", [(1, "render"), (2, "continue")])
def test_fresh_feedback_supersedes_pending_approval(checkout, max_iterations, action):
    snapshot = approval_snapshot(checkout, max_iterations=max_iterations)
    checkout.set_remote(mode="rejected", rollup=rollup())
    expect(
        checkout.publish(
            snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
        ),
        16,
    )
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
        assert checkout.published_body() == summary("new feedback exceeds budget")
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
    expect(checkout.run("bash", "fetch_pr.sh", "o", "r", "1"), 15)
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


@pytest.mark.parametrize("retain", [False, True])
def test_append_hands_off_reservation_and_consumes_full_panel_flag(checkout, retain):
    checkout.save_state(force_full_panel=True)
    entry = make_history_entry(head_sha_before=checkout.head, head_sha_after=checkout.head)
    flags = ("--retain-reservation",) if retain else ()
    reservation = ""
    if not retain:
        reservation = expect(
            checkout.run(
                sys.executable,
                "pr_loop_state.py",
                "reserve-iteration",
                "--state",
                str(checkout.state),
            ),
            0,
        ).strip()
    result = checkout.run(
        sys.executable,
        "pr_loop_state.py",
        "append-history",
        "--state",
        str(checkout.state),
        "--input-json",
        json.dumps({"entry": entry}),
        *flags,
        reservation=reservation,
    )
    saved = json.loads(expect(result, 0))
    assert "force_full_panel" not in saved
    assert "force_full_panel" not in checkout.saved()
    if retain:
        assert saved["iteration_reservation"]
        assert checkout.saved()["iteration_reservation"] == saved["iteration_reservation"]
    else:
        assert "iteration_reservation" not in checkout.saved()


@pytest.mark.parametrize(
    "active",
    [
        {"iteration_reservation": "active-writer"},
        {"pending_summary": {"status": "NO_PROGRESS", "body": summary("pending")}},
    ],
)
def test_bound_initialization_refuses_an_active_writer(checkout, active):
    checkout.save_state(**active)
    before = checkout.saved()
    expect(checkout.run("bash", "state_init.sh", "o", "r", "1", "15", "false"), 15)
    assert checkout.saved() == before


@pytest.mark.parametrize("abandoned", [False, True])
def test_releasing_iteration_checks_ownership_and_reopens_review(checkout, abandoned):
    snapshot = checkout.save_state()
    base_args = (sys.executable, "pr_loop_state.py")
    state_args = ("--state", str(checkout.state))
    reserve = (*base_args, "reserve-iteration", *state_args)
    release = (*base_args, "release-iteration", *state_args)
    token = expect(checkout.run(*reserve), 0).strip()
    if abandoned:
        expect(checkout.run(*release, "--abandoned", "different"), 15)
        expect(checkout.run(*release, "--abandoned", token), 0)
        generation = checkout.saved()["loop_id"]
        assert generation != checkout.generation
        expect(checkout.publish(snapshot, "superseded", reservation=token), 15)
    else:
        expect(checkout.run(*release, reservation="different"), 15)
        expect(checkout.run(*release, reservation=token), 0)
        generation = checkout.generation
        assert checkout.saved()["loop_id"] == generation
    assert "iteration_reservation" not in checkout.saved()
    assert expect(checkout.run(*reserve, generation=generation), 0).strip() != token


@pytest.mark.parametrize(
    "active",
    [
        {"iteration_reservation": "active-writer"},
        {"pending_summary": {"status": "NO_PROGRESS", "body": summary("pending")}},
    ],
)
def test_scope_writer_cannot_change_the_decision_during_an_active_write(checkout, active):
    checkout.save_state(**active)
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


def test_saved_scope_abort_refuses_iteration_writes(checkout):
    checkout.save_state(pr_scope=make_step_pr_scope())
    entry = make_history_entry(head_sha_before=checkout.head, head_sha_after=checkout.head)
    for operation in [
        ("reserve-iteration",),
        ("increment-forced-adversary",),
        ("append-history", "--input-json", json.dumps({"entry": entry})),
    ]:
        expect(
            checkout.run(
                sys.executable, "pr_loop_state.py", *operation, "--state", str(checkout.state)
            ),
            15,
        )
    saved = checkout.saved()
    assert saved["iteration"] == 0 and "iteration_reservation" not in saved
    assert "shallow_adversary_runs" not in saved


def test_cleared_checkout_failure_respects_a_saved_scope_abort(checkout):
    snapshot = checkout.save_state(pr_scope=make_step_pr_scope())
    dirty = checkout.repo / "local-work"
    dirty.write_text("fixture work")
    checkout.set_remote(mode="rejected")
    expect(
        checkout.publish(
            snapshot, "checkout changed", status="EXTERNAL_PUSH", causes=["dirty_tree"]
        ),
        16,
    )
    dirty.unlink()
    checkout.set_remote(mode="ok")
    rendered = json.loads(expect(checkout.recover(), 0))
    assert (
        rendered["state"]["pending_summary"]["replacement"]["status"] == "SCOPE_SPLIT_RECOMMENDED"
    )
    expect(checkout.publish_replacement(rendered, "scope split"), 0)
    assert checkout.metrics() == ["SCOPE_SPLIT_RECOMMENDED"]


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


@pytest.mark.parametrize("marked", [True, False])
def test_approval_publishes_on_a_required_fix_commit_only_when_marked(checkout, marked):
    updates = {"head_sha_before": "0" * 40}
    if marked:
        updates["fixed_after_approval"] = True
    snapshot = approval_snapshot(checkout, **updates)
    result = checkout.publish(
        snapshot, "All review checks pass. CI is green.", status="SUCCESS", iteration=1
    )
    if marked:
        expect(result, 0)
        assert checkout.published_body() == summary("All review checks pass. CI is green.")
    else:
        expect(result, 2)
        assert "approval publication requires a review of the final head" in result.stderr
        assert checkout.remote_data()["writes"] == 0
