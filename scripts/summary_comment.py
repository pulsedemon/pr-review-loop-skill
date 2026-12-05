"""Read and publish the loop's marker comment through GitHub."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any

MARKER = "<!-- pr-review-loop-summary -->"
HTTP_STATUS = re.compile(r"^HTTP/\S+ (\d{3})[^\r\n]*(?:\r?\n)")
REJECTED = {400, 401, 403, 404, 405, 409, 410, 415, 422, 429}


class SummaryError(ValueError):
    """The requested summary operation could not be confirmed."""


class MutationRejected(SummaryError):
    """GitHub definitively rejected the mutation."""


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


def _gh(*args: str, body: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["gh", "api", *args],
            input=body,
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SummaryError(f"GitHub request did not finish ({exc})") from exc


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


def find_summary(target: Target, actor: str) -> dict[str, Any] | None:
    pages = github_json(target.comments, "--paginate", "--slurp")
    if not isinstance(pages, list) or not pages:
        raise SummaryError("GitHub returned an incomplete summary comment list")
    found = None
    for page in pages:
        if not isinstance(page, list):
            raise SummaryError("GitHub returned an invalid summary comment page")
        for comment in page:
            if not isinstance(comment, dict) or not isinstance(comment.get("body"), str):
                raise SummaryError("GitHub returned an invalid issue comment")
            if comment["body"].partition("\n")[0] != MARKER:
                continue
            user = comment.get("user")
            if found is not None or not isinstance(user, dict) or user.get("login") != actor:
                raise SummaryError("foreign or duplicate summary markers require inspection")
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
