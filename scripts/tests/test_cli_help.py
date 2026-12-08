"""`--help` on stdin-reading helpers prints usage without reading stdin.

Hosts call `--help` from shell tools that leave stdin open, so a helper that reads stdin first
hangs until the tool times out. Stdin at EOF makes that regression fail fast instead: the helper
reads empty input and exits 2.
"""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "script", ["promote_findings", "select_panel", "flag_shallow_reviews", "match_findings"]
)
def test_help_prints_usage_without_reading_stdin(script):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / f"{script}.py"), "--help"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"usage: {script}.py ")
