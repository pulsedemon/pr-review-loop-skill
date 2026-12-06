"""Read and publish the loop's marker comment through GitHub."""

import json
import os
import re
import signal
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

MARKER = "<!-- pr-review-loop-summary -->"
ATTEMPT_PREFIX = "<!-- pr-review-loop-attempt:"
ATTEMPT_LINE = re.compile(rf"{re.escape(ATTEMPT_PREFIX)}[0-9a-f]{{32}} -->")
HTTP_STATUS = re.compile(r"^HTTP/\S+ (\d{3})[^\r\n]*(?:\r?\n)")
REJECTED = {400, 401, 403, 404, 405, 409, 410, 415, 422, 429}


class SummaryError(ValueError):
    """The requested summary operation could not be confirmed."""


class MutationRejected(SummaryError):
    """The mutation did not reach GitHub or was definitively rejected."""


@dataclass(frozen=True)
class Target:
    owner: str
    repo: str
    number: int

    @property
    def comments(self) -> str:
        return f"repos/{self.owner}/{self.repo}/issues/{self.number}/comments"

    def comment(self, identifier: int) -> str:
        return f"repos/{self.owner}/{self.repo}/issues/comments/{identifier}"


def stop_for(signum: int) -> None:
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + signum)


class StopSignals:
    """SIGINT and SIGTERM handling that cannot strand a child process.

    Signals are held until arm(kill) runs. After that, the first one kills the child,
    holds any later ones and raises KeyboardInterrupt or SystemExit.
    """

    def __init__(self, active: bool) -> None:
        self.active = active
        self.received: list[int] = []

    def hold(self) -> None:
        if self.active:
            for signum in _STOP_SIGNALS:
                signal.signal(signum, lambda n, _: self.received.append(n))

    def arm(self, kill: Callable[[], None]) -> None:
        def stop(signum: int, _frame: object) -> None:
            self.hold()
            kill()
            stop_for(signum)

        if self.active:
            for signum in _STOP_SIGNALS:
                signal.signal(signum, stop)
            if self.received:
                stop(self.received[0], None)


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
_outermost: StopSignals | None = None


@contextmanager
def held_stop_signals() -> Iterator[StopSignals]:
    """Run child calls under StopSignals, then restore the caller's handlers.

    Nested scopes share the outermost one, so a caller can finish cleanup, such as clearing a
    rejected write attempt, before a held signal stops it. Signals only reach the main thread.
    """
    global _outermost
    if threading.current_thread() is not threading.main_thread():
        yield StopSignals(active=False)
        return
    if (shared := _outermost) is not None:
        try:
            yield shared
        finally:
            shared.hold()
        return
    previous = {signum: signal.getsignal(signum) for signum in _STOP_SIGNALS}
    signals = _outermost = StopSignals(active=True)

    def restore() -> int | None:
        global _outermost
        _outermost = None
        # check only after restoring, so no signal lands in a holder nobody reads.
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        return signals.received[0] if signals.received else None

    signals.hold()
    try:
        yield signals
    except BaseException as exc:
        held = restore()
        if held is not None and isinstance(exc, Exception):
            stop_for(held)
        raise
    held = restore()
    if held is not None:
        stop_for(held)


def _gh(*args: str, body: str | None = None) -> subprocess.CompletedProcess[str]:
    with held_stop_signals() as signals:
        return _run_gh(signals, *args, body=body)


def _run_gh(signals: StopSignals, *args: str, body: str | None) -> subprocess.CompletedProcess[str]:
    command = ["gh", "api", *args]
    # only a write needs to know the request never left, to clear its saved attempt.
    error = MutationRejected if body is not None else SummaryError
    if signals.received:
        raise error("a stop signal arrived before the GitHub CLI started")
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE if body is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # gh formats JSON for a terminal when either is set, which breaks parsing.
            env={
                **{
                    key: value
                    for key, value in os.environ.items()
                    if key not in {"GH_FORCE_TTY", "CLICOLOR_FORCE"}
                },
                "GH_PROMPT_DISABLED": "1",
            },
        )
    except OSError as exc:
        raise error(f"GitHub CLI did not start ({exc})") from exc
    with child:
        try:
            signals.arm(child.kill)
            output, stderr = child.communicate(body, timeout=30)
            signals.hold()
        except BaseException as exc:
            signals.hold()
            child.kill()
            if isinstance(exc, (OSError, subprocess.TimeoutExpired)):
                raise SummaryError(f"GitHub request did not finish ({exc})") from exc
            raise
    return subprocess.CompletedProcess(command, child.returncode, output, stderr)


def github_json(*args: str) -> Any:
    result = _gh(*args)
    if result.returncode:
        raise SummaryError(result.stderr.strip() or f"GitHub request exited {result.returncode}")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise SummaryError("GitHub returned invalid JSON") from exc


def authenticated_user() -> str:
    account = github_json("user")
    login = account.get("login") if isinstance(account, dict) else None
    if not isinstance(login, str) or not login:
        raise SummaryError("GitHub did not identify the authenticated account")
    return login


def with_attempt_marker(body: str, attempt_id: str) -> str:
    first, separator, rest = body.partition("\n")
    return f"{first}\n{ATTEMPT_PREFIX}{attempt_id} -->{separator}{rest}"


def without_attempt_marker(body: str) -> str:
    first, _, rest = body.partition("\n")
    marker, separator, content = rest.partition("\n")
    if ATTEMPT_LINE.fullmatch(marker):
        return f"{first}{separator}{content}"
    return body


def find_summary(target: Target, actor: str) -> dict[str, Any] | None:
    marker_prefix = json.dumps(f"{MARKER}\n")
    marker_crlf_prefix = json.dumps(f"{MARKER}\r\n")
    selector = f"""
        def marker: (.body // "") |
            . == {json.dumps(MARKER)} or startswith({marker_prefix}) or
            startswith({marker_crlf_prefix});
        if type != "array" or any(.[]; type != "object" or
            (has("body") | not) or (.body != null and (.body | type) != "string"))
        then error("invalid issue comment page")
        elif any(.[]; marker and ((.user.login | type) != "string" or .user.login == ""))
        then error("summary marker ownership is missing")
        else [.[] | select(.user.login == {json.dumps(actor)} and marker)] | .[:2]
        end
    """
    result = _gh(target.comments, "--paginate", "--jq", selector)
    if result.returncode:
        raise SummaryError(result.stderr.strip() or f"GitHub request exited {result.returncode}")
    if not result.stdout:
        raise SummaryError("GitHub returned an incomplete summary comment list")
    found = None
    for line in result.stdout.rstrip("\n").split("\n"):
        try:
            page = json.loads(line)
        except ValueError as exc:
            raise SummaryError("GitHub returned an invalid summary comment page") from exc
        if not isinstance(page, list):
            raise SummaryError("GitHub returned an invalid summary comment page")
        for comment in page:
            if found is not None:
                raise SummaryError("duplicate owned summary markers require inspection")
            if not isinstance(comment, dict):
                raise SummaryError("GitHub returned an invalid summary comment")
            if type(comment.get("id")) is not int or comment["id"] <= 0:
                raise SummaryError("GitHub did not identify the summary comment")
            found = comment
    return found


def write_summary(target: Target, actor: str, identifier: int | None, body: str) -> None:
    method = "POST" if identifier is None else "PATCH"
    endpoint = target.comments if identifier is None else target.comment(identifier)
    result = _gh(
        endpoint,
        "--method",
        method,
        "--include",
        "--input",
        "-",
        body=json.dumps({"body": body}),
    )
    header, separator, payload = result.stdout.replace("\r\n", "\n").partition("\n\n")
    status = HTTP_STATUS.match(header + "\n")
    if status and int(status[1]) in REJECTED:
        raise MutationRejected(
            f"GitHub rejected the summary write (HTTP {status[1]}): {result.stderr.strip()}"
        )
    if result.returncode or not separator or not status or int(status[1]) not in {200, 201}:
        raise SummaryError(result.stderr.strip() or "GitHub did not confirm the summary write")
    try:
        comment = json.loads(payload)
        comment_id = comment["id"]
        if (
            type(comment_id) is int
            and comment_id > 0
            and (identifier is None or comment_id == identifier)
            and comment["body"] == body
            and comment["user"]["login"] == actor
        ):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise SummaryError("GitHub returned an unexpected summary write receipt")
