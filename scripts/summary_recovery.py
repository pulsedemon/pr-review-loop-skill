"""Refresh the evidence that can admit a saved terminal summary."""

import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from comment_context import comment_projection
from state_errors import StateSchemaError
from summary_comment import SummaryError, Target, github_json, held_stop_signals

EXTERNAL_PUSH_CAUSES = ("branch", "local_head", "remote_head", "dirty_tree")
_BRANCH, _LOCAL_HEAD, _REMOTE_HEAD, _DIRTY_TREE = EXTERNAL_PUSH_CAUSES
_PROTECTED_BRANCHES = {"main", "master", "develop", "release", "prod", "production"}
_CI_SENTENCES = {
    "pass": "CI is green.",
    "skipping": "All CI checks were skipped.",
    "empty": "No CI checks were found on this PR.",
}
_READY_LEAD = re.compile(
    rf"All review checks pass\. ({'|'.join(map(re.escape, _CI_SENTENCES.values()))})\s*",
    re.IGNORECASE,
)
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_RUN_BUCKETS = {
    "SUCCESS": "pass",
    "SKIPPED": "skipping",
    "NEUTRAL": "skipping",
    "ACTION_REQUIRED": "fail",
    "CANCELLED": "fail",
    "FAILURE": "fail",
    "STALE": "fail",
    "STARTUP_FAILURE": "fail",
    "TIMED_OUT": "fail",
    "IN_PROGRESS": "pending",
    "PENDING": "pending",
    "QUEUED": "pending",
    "WAITING": "pending",
}
_CONTEXT_BUCKETS = {
    "SUCCESS": "pass",
    "ERROR": "fail",
    "FAILURE": "fail",
    "EXPECTED": "pending",
    "PENDING": "pending",
}
CI_TIMEOUT = "timed out refreshing CI for approval"
_PR_FIELDS = """
    isDraft headRefName baseRefName headRefOid baseRef { target { oid } }
"""
_CI_FIELDS = """
    commits(last: 1) { nodes { commit {
        oid
        statusCheckRollup { contexts(first: 1) {
            totalCount checkRunCount statusContextCount
            checkRunCountsByState { count state }
            statusContextCountsByState { count state }
        } }
    } } }
"""


@dataclass(frozen=True)
class Recovery:
    action: str
    status: str | None = None
    reason: str = ""
    ci: str | None = None


class _InvalidMetadata(SummaryError):
    """GitHub answered with PR metadata that cannot serve as ref evidence, not a failed CI read."""


def _read_pr(target: Target, include_ci: bool, *, check_refs: bool = True) -> dict[str, Any]:
    from pr_loop_state import validate_review_base  # pr_loop_state imports this module.

    fields = _PR_FIELDS + (_CI_FIELDS if include_ci else "")
    query = """
        query($owner: String!, $repo: String!, $number: Int!) {
            repository(owner: $owner, name: $repo) {
                pullRequest(number: $number) { FIELDS }
            }
        }
    """.replace("FIELDS", fields)
    result = github_json(
        "graphql",
        "-f",
        f"query={query}",
        "-f",
        f"owner={target.owner}",
        "-f",
        f"repo={target.repo}",
        "-F",
        f"number={target.number}",
    )
    if isinstance(result, dict) and result.get("errors"):
        raise SummaryError(f"could not verify current PR metadata ({result['errors']})")
    try:
        pr = result["data"]["repository"]["pullRequest"]
        if not isinstance(pr, dict) or type(pr.get("isDraft")) is not bool:
            raise ValueError("missing PR metadata")
        if not check_refs:
            if not all(
                isinstance(pr[key], str) for key in ("headRefName", "baseRefName", "headRefOid")
            ):
                raise ValueError("PR refs must be strings")
            return pr
        validate_review_base(_review_base(pr), "PR base")
        validate_review_base({"branch": pr["headRefName"], "sha": pr["headRefOid"]}, "PR head")
        return pr
    except StateSchemaError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise _InvalidMetadata(f"could not verify current PR metadata ({exc})") from exc


def _totals(rows: Any, buckets: dict[str, str], expected: int) -> dict[str, int]:
    counts: dict[str, int] = dict.fromkeys(("pass", "skipping", "fail", "pending"), 0)
    if not isinstance(rows, list) or type(expected) is not int or expected < 0:
        raise ValueError("invalid state counts")
    seen = set()
    for row in rows:
        state = row["state"]
        count = row["count"]
        if type(count) is not int or count < 0 or state in seen:
            raise ValueError("invalid or duplicate check state count")
        seen.add(state)
        if count:
            counts[buckets[state]] += count
    if sum(counts.values()) != expected:
        raise ValueError("state counts do not match the check total")
    return counts


def classify_ci(pr: dict[str, Any], reviewed_head: str) -> str:
    """Classify one SHA-bound observation of the whole check rollup."""
    try:
        commits = pr["commits"]["nodes"]
        if len(commits) != 1:
            raise ValueError("expected one PR head commit")
        commit = commits[0]["commit"]
        if commit["oid"] != reviewed_head or pr["headRefOid"] != reviewed_head:
            raise ValueError("CI rollup does not belong to the reviewed head")
        rollup = commit["statusCheckRollup"]
        if rollup is None:
            return "empty"
        contexts = rollup["contexts"]
        checks = _totals(contexts["checkRunCountsByState"], _RUN_BUCKETS, contexts["checkRunCount"])
        statuses = _totals(
            contexts["statusContextCountsByState"], _CONTEXT_BUCKETS, contexts["statusContextCount"]
        )
        counts = {key: checks[key] + statuses[key] for key in checks}
        total = contexts["totalCount"]
        if type(total) is not int or sum(counts.values()) != total:
            raise ValueError("check and status totals disagree")
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise SummaryError(f"could not verify the reviewed commit's CI rollup ({exc})") from exc
    return next((key for key in ("fail", "pending", "pass", "skipping") if counts[key]), "empty")


def _visible(line: str) -> bool:
    # Markdown counts only spaces and tabs as blank; str.strip would also drop U+00A0.
    return bool(line.strip(" \t\r\n"))


def _lead_line(body: str) -> tuple[int, int]:
    """Span of the first line after the marker that is neither blank nor an ATX heading.

    The ready template's lead line, "All review checks pass." followed by the CI sentence,
    belongs there. A nonblank next line empties the span, since it could make the lead a
    Setext heading or join it to more text.
    """
    start = body.find("\n") + 1
    # split at LF only: splitlines also breaks at U+2028, which Markdown keeps in one line.
    lines = re.findall(r"[^\n]*\n|[^\n]+$", body[start:])
    for index, line in enumerate(lines):
        if _visible(line) and not _HEADING.match(line):
            if index + 1 < len(lines) and _visible(lines[index + 1]):
                return start, start
            return start, start + len(line)
        start += len(line)
    return start, start


def has_ci_sentence(body: str) -> bool:
    return _READY_LEAD.fullmatch(body, *_lead_line(body)) is not None


def with_ci_sentence(body: str, ci: str) -> str:
    # callers validate the body first, so the lead is present.
    lead = cast(re.Match[str], _READY_LEAD.fullmatch(body, *_lead_line(body)))
    previous, sentence = lead[1], _CI_SENTENCES[ci]
    if previous.casefold() == sentence.casefold():
        return body
    start, end = lead.span(1)
    return body[:start] + (sentence.lower() if previous[0].islower() else sentence) + body[end:]


def _local_git(*args: str) -> str:
    try:
        # surrogateescape keeps a non-UTF-8 branch or path comparable instead of fatal.
        return subprocess.check_output(
            ["git", *args],
            encoding="utf-8",
            errors="surrogateescape",
            stderr=subprocess.PIPE,
            timeout=15,
        ).removesuffix("\n")
    except subprocess.CalledProcessError as exc:
        raise SummaryError(f"cannot verify checkout ({exc.stderr.strip() or exc})") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SummaryError(f"cannot verify checkout ({exc})") from exc


def _origin_matches(target: Target) -> bool:
    # keep setup and recovery on the same URL acceptance rules.
    helper = Path(__file__).resolve().with_name("_git_remote_ref.sh")
    try:
        result = subprocess.run(
            ["bash", str(helper), f"{target.owner}/{target.repo}"],
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SummaryError(f"cannot verify checkout origin ({exc})") from exc
    if result.returncode not in {0, 1}:
        raise SummaryError(
            f"cannot verify checkout origin ({result.stderr.strip() or result.returncode})"
        )
    return result.returncode == 0


def _mismatches(state: dict[str, Any], pr: dict[str, Any], reviewed_head: str) -> Iterator[str]:
    """yield each external push cause that holds, lazily, so a match check stops at the first."""
    if not _local_git("branch", "--show-current") == state["head_branch"] == pr["headRefName"]:
        yield _BRANCH
    if _local_git("rev-parse", "HEAD") != reviewed_head:
        yield _LOCAL_HEAD
    if pr["headRefOid"] != reviewed_head:
        yield _REMOTE_HEAD
    if _local_git("status", "--porcelain", "--untracked-files=all"):
        yield _DIRTY_TREE


def head_causes(expected: str, *, current_head: str, remote_head: str) -> list[str]:
    """name which of the local and remote heads moved off `expected`."""
    moved = {_LOCAL_HEAD: current_head, _REMOTE_HEAD: remote_head}
    return [cause for cause, head in moved.items() if head != expected]


def _checkout_matches(state: dict[str, Any], pr: dict[str, Any], reviewed_head: str) -> bool:
    return next(_mismatches(state, pr, reviewed_head), None) is None


def _recorded_change_holds(state: dict[str, Any], pr: dict[str, Any], reviewed_head: str) -> bool:
    """a summary without recorded causes predates them and holds on any mismatch."""
    mismatches = set(_mismatches(state, pr, reviewed_head))
    causes = state["pending_summary"].get("causes")
    return bool(mismatches) if causes is None else set(causes) <= mismatches


def _comments(target: Target, author: str) -> dict[str, Any]:
    script = Path(__file__).resolve().with_name("fetch_pr_comments.sh")
    command = ["bash", str(script), target.owner, target.repo, str(target.number), author]
    # the fetcher runs in its own session, so a stop signal must kill its group here.
    with held_stop_signals() as signals:
        try:
            # own the scratch directory because killing the fetcher bypasses its EXIT trap.
            with (
                TemporaryDirectory(prefix="pr-loop-comments-") as scratch,
                subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    encoding="utf-8",
                    env={**os.environ, "TMPDIR": scratch},
                    start_new_session=True,
                ) as child,
            ):

                def kill() -> None:
                    # macOS reports EPERM for a group whose members have all exited.
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass

                try:
                    signals.arm(kill)
                    output, _ = child.communicate(timeout=45)
                    signals.disarm()
                except BaseException:
                    signals.disarm()
                    kill()
                    raise
                if child.returncode:
                    raise subprocess.CalledProcessError(child.returncode, command)
                return json.loads(output)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise SummaryError(f"could not refresh review feedback ({exc})") from exc


def _eligible(pr: dict[str, Any], allow_draft: bool) -> bool:
    return (
        pr["headRefName"] not in _PROTECTED_BRANCHES
        and pr["headRefName"] != pr["baseRefName"]
        and (allow_draft or not pr["isDraft"])
    )


def _approval_pr(target: Target) -> tuple[dict[str, Any], str | None]:
    try:
        return _read_pr(target, include_ci=True), None
    except _InvalidMetadata:
        raise
    except SummaryError as exc:
        # recovery compares reasons across observations, so request-specific text goes to stderr.
        print(f"summary_recovery: {exc}", file=sys.stderr)
        return _read_pr(target, include_ci=False), "could not read CI for the reviewed commit"


def still_publishable(
    target: Target, state: dict[str, Any], reviewed_head: str | None, allow_draft: bool
) -> bool:
    """recheck a needs-attention summary after the marker lookup.

    false when the PR is no longer eligible or, given the reviewed head of an external
    change, a recorded cause of that change has cleared. the read skips the state schema so
    early exits still finish without one.
    """
    pr = _read_pr(target, include_ci=False, check_refs=False)
    if not _eligible(pr, allow_draft):
        return False
    return reviewed_head is None or _recorded_change_holds(state, pr, reviewed_head)


def _review_base(pr: dict[str, Any]) -> dict[str, str]:
    # the branch tip, not baseRefOid, which GitHub records at the last head sync.
    return {"branch": pr["baseRefName"], "sha": pr["baseRef"]["target"]["oid"]}


def base_holds(reviewed: Any, observed: dict[str, str], head: str) -> bool:
    """Return whether a review of `head` against `reviewed` still holds on the `observed` base.

    The base may only have fast-forwarded on the same branch, with `head` merging cleanly. Git
    failures raise SummaryError, so they never read as unchanged.
    """
    if observed == reviewed:
        return True
    if not isinstance(reviewed, dict) or reviewed.get("branch") != observed["branch"]:
        return False
    branch, sha = observed["branch"], observed["sha"]
    _git_exit(["fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"])
    return _git_exit(["merge-base", "--is-ancestor", reviewed["sha"], sha]) and _git_exit(
        ["merge-tree", "--write-tree", sha, head]
    )


def _git_exit(args: list[str]) -> bool:
    # exit 1 is a verdict for merge-base and merge-tree; fetch has none, so only 0 passes.
    try:
        result = subprocess.run(
            ["git", *args],
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SummaryError(f"cannot verify PR base ({exc})") from exc
    if result.returncode == 0:
        return True
    if result.returncode == 1 and args[0] != "fetch":
        return False
    raise SummaryError(f"cannot verify PR base ({result.stderr.strip() or result.returncode})")


def observe_pr_refs(target: Target) -> dict[str, Any]:
    """Return the PR head and its base branch tip, as §4a and the completion gate compare them."""
    pr = _read_pr(target, include_ci=False)
    return {"head": pr["headRefOid"], "base": _review_base(pr)}


def approval_change(
    target: Target, state: dict[str, Any], reviewed_head: str, body: str, allow_draft: bool
) -> str | None:
    """Return why fresh evidence no longer admits this approval body, or None.

    A failed CI query returns its reason when the PR metadata still reads, unless a
    higher-priority change such as a moved base is found first. Recovery observes CI again
    before choosing a terminal status. An unusable CI rollup and other failed GitHub or checkout
    reads raise SummaryError. An unreadable reviewer schema raises StateValidationError.
    """
    result = observe_recovery(target, state, reviewed_head, allow_draft, final=True)
    if result.action != "resume":
        return result.reason or "CI remains unsettled"
    if with_ci_sentence(body, cast(str, result.ci)) != body:
        return "CI status changed before publishing approval"
    return None


def _blocked_ci(state: dict[str, Any], ci: str) -> Recovery | None:
    if ci == "fail":
        if state["iteration"] >= state["max_iterations"]:
            return Recovery("replace", "MAX_ITERATIONS", "current CI is failing", ci)
        return Recovery("continue", reason="current CI is failing")
    if ci == "pending":
        return Recovery("wait", ci=ci)
    return None


def observe_recovery(
    target: Target,
    state: dict[str, Any],
    reviewed_head: str,
    allow_draft: bool,
    *,
    final: bool,
) -> Recovery:
    from check_exit_conditions import decide

    if not _origin_matches(target):
        return Recovery("hold", reason="checkout origin no longer matches the PR repository")
    pending = state["pending_summary"]
    status = pending["status"]
    if status == "SUCCESS":
        pr, ci_error = _approval_pr(target)
    else:
        pr, ci_error = _read_pr(target, include_ci=False), None
    if not _eligible(pr, allow_draft):
        return Recovery("hold", reason="the PR is not eligible for review-loop writes")
    history = state["history"]
    reviewed_base = history[-1].get("review_base") if history else None
    # fetches only when a pending SUCCESS or a recorded base_changed needs the answer.
    base_changed = False
    if status == "SUCCESS" or pending.get("base_changed"):
        base_changed = not base_holds(reviewed_base, _review_base(pr), reviewed_head)
    recorded_base_mismatch = pending.get("base_changed") and base_changed
    if not _checkout_matches(state, pr, reviewed_head):
        if status == "EXTERNAL_PUSH" and recorded_base_mismatch:
            return Recovery("resume", status)
        if status == "EXTERNAL_PUSH" and not pending.get("base_changed"):
            if _recorded_change_holds(state, pr, reviewed_head):
                return Recovery("resume", status)
            return Recovery(
                "replace",
                "EXTERNAL_PUSH",
                "the recorded external change cleared but the checkout or PR head still differs",
            )
        return Recovery(
            "replace",
            "EXTERNAL_PUSH",
            "checkout or PR head differs from the recorded review",
        )
    if status == "EXTERNAL_PUSH":
        if recorded_base_mismatch:
            return Recovery("resume", status)
        reason = "the recorded external change has cleared"
        if state["iteration"] >= state["max_iterations"]:
            return Recovery("replace", "MAX_ITERATIONS", reason)
        return Recovery("continue", reason=reason)
    if status != "SUCCESS":
        return Recovery("resume", status)
    if base_changed:
        return Recovery("replace", "EXTERNAL_PUSH", "PR base differs from the reviewed base")
    if ci_error is not None:
        return Recovery("replace", "CI_STUCK", ci_error)
    ci = classify_ci(pr, reviewed_head)
    blocked = _blocked_ci(state, ci)
    if blocked is not None:
        return blocked
    if not final:
        return Recovery("resume", status, ci=ci)
    initial_ci = ci
    comments = _comments(target, state.get("pr_author", ""))
    pr, ci_error = _approval_pr(target)
    if not _eligible(pr, allow_draft):
        return Recovery("hold", reason="the PR is not eligible for review-loop writes")
    if not _origin_matches(target):
        return Recovery("hold", reason="checkout origin no longer matches the PR repository")
    if not _checkout_matches(state, pr, reviewed_head):
        return Recovery("replace", "EXTERNAL_PUSH", "checkout changed during summary recovery")
    if not base_holds(reviewed_base, _review_base(pr), reviewed_head):
        return Recovery("replace", "EXTERNAL_PUSH", "PR base changed during summary recovery")
    if comment_projection(comments) is None:
        error = comments.get("fetch_error") if isinstance(comments, dict) else None
        raise SummaryError(f"could not refresh review feedback ({error or 'incomplete content'})")
    if ci_error is not None:
        return Recovery("replace", "CI_STUCK", ci_error)
    ci = classify_ci(pr, reviewed_head)
    blocked = _blocked_ci(state, ci)
    if blocked is not None:
        return blocked
    if ci == "empty" and initial_ci != "empty":
        return Recovery("wait")
    decision = decide(
        {
            "phase": "completion",
            "iteration": state["iteration"],
            "comments": comments,
            "current_head": reviewed_head,
            "remote_head": pr["headRefOid"],
            "remote_base": _review_base(pr),
        },
        state,
    )
    if decision["terminal_status"] is not None:
        return Recovery("replace", decision["terminal_status"], decision["reason"])
    if decision.get("continue_full_panel"):
        return Recovery("continue", reason=decision["reason"])
    return Recovery("resume", status, ci=ci)
