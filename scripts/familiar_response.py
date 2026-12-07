#!/usr/bin/env python3
"""Print the response object from a Witch familiar report as JSON.

The response is the last JSON object that is followed only by blank lines,
Witch's `Permission denied:` lines, its `This run was suspended for ` note or its
`Familiar reporting failed: ` line, and either starts a line outside a code fence or
is the only content of a code fence. Witch appends the last one when it fails to
deliver the report to its host, which leaves a reply already written intact.
Exits 1 when no object qualifies. The object is printed as decoded, never repaired.
Contract: docs/model-overrides.md#witch.
"""

import argparse
import json
import sys
from pathlib import Path

FENCE = "```"
WITCH_TRAILERS = (
    "Permission denied:",
    "This run was suspended for ",
    "Familiar reporting failed: ",
)


def _trailer_only(text: str) -> bool:
    return all(not line.strip() or line.startswith(WITCH_TRAILERS) for line in text.splitlines())


def _candidates(text: str):
    """Yield (source, start, accepts_rest) for each place a response object may begin."""
    offset = 0
    fence_body = None
    for line in text.splitlines(keepends=True):
        line_end = offset + len(line)
        if line.startswith(FENCE):
            if fence_body is None:
                fence_body = line_end
            else:
                if _trailer_only(text[line_end:]):
                    yield text[fence_body:offset].strip(), 0, lambda rest: not rest
                fence_body = None
        elif line.startswith("{") and fence_body is None:
            yield text, offset, _trailer_only
        offset = line_end


def last_object(text: str) -> dict | None:
    decoder = json.JSONDecoder()
    found = None
    decode_error = None
    for source, start, accepts_rest in _candidates(text):
        try:
            value, end = decoder.raw_decode(source, start)
        except json.JSONDecodeError:
            pass
        except ValueError as exc:
            decode_error = exc
        else:
            if isinstance(value, dict) and accepts_rest(source[end:]):
                found = value
    if found is None and decode_error is not None:
        raise decode_error
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="print a familiar report's response object")
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    report = args.report.read_text()
    try:
        value = last_object(report)
    except ValueError as exc:
        print(f"familiar_response: cannot decode response in {args.report}: {exc}", file=sys.stderr)
        return 1
    if value is None:
        print(f"familiar_response: no response object in {args.report}", file=sys.stderr)
        return 1
    print(json.dumps(value))
    return 0


if __name__ == "__main__":
    sys.exit(main())
