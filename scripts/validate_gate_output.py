#!/usr/bin/env python3
# validate_gate_output.py — validate one delta-gate subagent's JSON output
# against reviewers/gate.schema.json. Used by §4a.1 before panel selection.
#
# A failed/malformed gate output is fail-open at the orchestrator level: the
# persona is treated as relevant and runs. This script's only job is to tell
# the orchestrator whether a given gate output can be trusted.
#
# stdin:  one gate output object.
# stdout: nothing (errors go to stderr).
#
# exit codes:
#   0 — output is valid against the schema
#   2 — output is missing, malformed, or schema-invalid
#   exit 1 is intentionally unused; callers need only test for a non-zero exit.

import argparse
import json
import sys
from pathlib import Path

import jsonschema
from jsonschema import Draft202012Validator
from validate_reviewer_output import require_response_fields, response_errors, response_validator

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "reviewers" / "gate.schema.json"


def load_gate_validator() -> Draft202012Validator:
    try:
        schema = json.loads(SCHEMA_PATH.read_text())
    except (OSError, RecursionError, ValueError) as exc:
        raise ValueError(f"cannot load schema ({exc})") from exc
    if not isinstance(schema, dict):
        raise ValueError("schema root must be an object")
    try:
        Draft202012Validator.check_schema(schema)
    except (jsonschema.SchemaError, OverflowError, RecursionError) as exc:
        raise ValueError(f"schema is malformed ({exc})") from exc
    require_response_fields(
        schema, {"reviewer": "string", "relevant": "boolean", "reason": "string"}
    )
    if schema["properties"]["reason"].get("minLength", 0) < 1:
        raise ValueError("schema must require a nonempty reason")
    return response_validator(schema, SCHEMA_PATH)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a delta gate response.")
    parser.add_argument("--reviewer")
    args = parser.parse_args()
    try:
        validator = load_gate_validator()
    except ValueError as exc:
        print(f"validate_gate_output: {exc}", file=sys.stderr)
        return 2

    try:
        data = json.load(sys.stdin)
    except ValueError as exc:
        print(f"validate_gate_output: stdin is not valid JSON ({exc})", file=sys.stderr)
        return 2

    try:
        error = next(response_errors(validator, data), None)
    except ValueError as exc:
        print(f"validate_gate_output: {exc}", file=sys.stderr)
        return 2
    if error is not None:
        print(f"validate_gate_output: schema validation failed ({error.message})", file=sys.stderr)
        return 2

    if args.reviewer is not None and data["reviewer"] != args.reviewer:
        print(
            f"validate_gate_output: expected reviewer {args.reviewer!r}, got {data['reviewer']!r}",
            file=sys.stderr,
        )
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
