"""Append a metric from a guarded state writer to the checkout's metric log."""

import fcntl
import json
import subprocess
import sys
from pathlib import Path


def _git_dir() -> Path:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--git-dir"], text=True).strip()
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"append_metric: not in a git repo ({exc})", file=sys.stderr)
        sys.exit(1)
    return Path(out)


def append_record(record: dict) -> int:
    try:
        line = json.dumps(record, allow_nan=False, separators=(",", ":"), sort_keys=True) + "\n"
    except ValueError as exc:
        print(f"append_metric: record is not valid JSON ({exc})", file=sys.stderr)
        return 2
    target = _git_dir() / "pr-loop" / "metrics.jsonl"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            # exclusive lock so concurrent §4i + Step 5 writers cannot interleave.
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(line)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        print(
            f"append_metric: write failed ({exc.errno}: {exc.strerror or exc})",
            file=sys.stderr,
        )
        return 3
    return 0
