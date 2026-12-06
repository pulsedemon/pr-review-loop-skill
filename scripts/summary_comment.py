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
    """Records SIGINT and SIGTERM and kills the armed child, without raising.

    On exit, the outermost held_stop_signals scope restores the caller's SIGTERM handler, then
    SIGINT, and raises the first signal recorded before then. A signal arriving after its own
    handler is restored reaches the caller's handler.
    """

    def __init__(self) -> None:
        self.received: list[int] = []
        self._kill: Callable[[], None] | None = None

    def record(self, signum: int, _frame: object) -> None:
        self.received.append(signum)
        kill, self._kill = self._kill, None
        if kill is not None:
            kill()

    def disarm(self) -> None:
        self._kill = None

    def arm(self, kill: Callable[[], None]) -> None:
        self._kill = kill
        if self.received:
            self.disarm()
            kill()


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
_outermost: StopSignals | None = None


@contextmanager
def held_stop_signals() -> Iterator[StopSignals]:
    """Record stop signals during child calls, then restore the caller's handlers and raise.

    Nested scopes share the outermost one, so a caller can finish cleanup, such as clearing a
    rejected write attempt, before a recorded signal stops it. Signals only reach the main thread.
    """
    global _outermost
    if threading.current_thread() is not threading.main_thread():
        yield StopSignals()
        return
    if (shared := _outermost) is not None:
        yield shared
        return
    signals = _outermost = StopSignals()
    previous = {signum: signal.signal(signum, signals.record) for signum in _STOP_SIGNALS}

    def restore() -> None:
        global _outermost
        _outermost = None
        # SIGINT goes last because its default handler raises; an earlier SIGINT is recorded.
        try:
            signal.signal(signal.SIGTERM, previous[signal.SIGTERM])
        finally:
            signal.signal(signal.SIGINT, previous[signal.SIGINT])

    try:
        yield signals
    except BaseException as exc:
        restore()
        if signals.received and isinstance(exc, Exception):
            stop_for(signals.received[0])
        raise
    restore()
    if signals.received:
        stop_for(signals.received[0])


def _gh(*args: str, body: str | None = None) -> subprocess.CompletedProcess[str]:
    with held_stop_signals() as signals:
        return _run_gh(signals, *args, body=body)


def _run_gh(signals: StopSignals, *args: str, body: str | None) -> subprocess.CompletedProcess[str]:
    command = ["gh", "api", *args]
    # only a write needs to know the request never left, to clear its saved attempt.
    error = MutationRejected if body is not None else SummaryError
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE if body is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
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
            # a write's body goes out only through communicate, so an earlier stop sent nothing.
            if signals.received:
                raise error("a stop signal arrived before the request was sent")
            raw, raw_stderr = child.communicate(
                body.encode() if body is not None else None, timeout=30
            )
        except BaseException as exc:
            child.kill()
            if isinstance(exc, (OSError, subprocess.TimeoutExpired)):
                raise SummaryError(f"GitHub request did not finish ({exc})") from exc
            raise
    stderr = raw_stderr.decode(errors="replace")
    # GitHub sends UTF-8 whatever the host locale. a malformed response is never evidence,
    # except that a definitive rejection still counts when only its error body is bad.
    try:
        output = raw.decode()
    except UnicodeDecodeError as exc:
        header = raw.replace(b"\r\n", b"\n").partition(b"\n\n")[0].decode("latin-1")
        status = HTTP_STATUS.match(header + "\n")
        if body is not None and status and int(status[1]) in REJECTED:
            raise MutationRejected(
                f"GitHub rejected the summary write (HTTP {status[1]}): {stderr.strip()}"
            ) from exc
        raise SummaryError(f"GitHub returned undecodable output ({stderr.strip() or exc})") from exc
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
