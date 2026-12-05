#!/usr/bin/env python3
"""Validate one reviewer subagent's JSON output against reviewers/output.schema.json.

Reads JSON from stdin (or the path passed as $1). Exits 0 on a valid object,
1 on any failure (parse error, schema violation, wrong shape). Errors go to
stderr; stdout stays clean so the caller can pipe through.

invalid output is a failed review; callers record the error and do not
synthesize a replacement response.
"""

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

REPO = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO / "reviewers" / "output.schema.json"
EXPECTED_SCHEMA_ID_PREFIX = (
    "https://github.com/pulsedemon/pr-review-loop-skill/schemas/reviewer-output/"
)
EXPECTED_SCHEMA_VERSION = "0.1.0"
EXPECTED_SCHEMA_ID = f"{EXPECTED_SCHEMA_ID_PREFIX}{EXPECTED_SCHEMA_VERSION}.json"


def has_read_evidence(reviewer: dict) -> bool:
    return any(path.strip() for path in reviewer.get("evidence", {}).get("files_read", []))


def require_response_fields(schema: dict, fields: dict[str, str]) -> None:
    """check the fields callers access after a successful schema validation."""
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    if schema.get("type") != "object":
        raise ValueError("schema must describe a response object")
    for name, field_type in fields.items():
        field = properties.get(name)
        if name not in required or not isinstance(field, dict) or field.get("type") != field_type:
            raise ValueError(f"schema must require {name!r} with type {field_type!r}")


def response_errors(validator: Draft202012Validator, response: object) -> Iterator[ValidationError]:
    try:
        yield from validator.iter_errors(response)
    except (Unresolvable, RecursionError) as exc:
        raise ValueError(f"cannot resolve response schema: {exc}") from exc


def load_validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text())
    if not isinstance(schema, dict):
        raise ValueError(f"{SCHEMA_PATH}: schema root must be an object")
    try:
        Draft202012Validator.check_schema(schema)
    except OverflowError as exc:
        raise ValueError(f"{SCHEMA_PATH}: {exc}") from exc
    schema_id = schema.get("$id")
    if schema_id != EXPECTED_SCHEMA_ID:
        raise ValueError(
            f"schema $id {schema_id!r} does not match expected "
            f"{EXPECTED_SCHEMA_ID!r}; bumping schema version requires "
            f"updating EXPECTED_SCHEMA_VERSION in {Path(__file__).name}"
        )
    require_response_fields(
        schema, {"reviewer": "string", "verdict": "string", "findings": "array"}
    )
    finding = schema["properties"]["findings"].get("items")
    if not isinstance(finding, dict):
        raise ValueError("schema must define a finding object")
    require_response_fields(finding, {"severity": "string", "scope": "string", "summary": "string"})
    evidence = schema["properties"].get("evidence")
    if not isinstance(evidence, dict) or evidence.get("type") != "object":
        raise ValueError("schema must define evidence as an object")
    paths = evidence.get("properties", {}).get("files_read")
    items = paths.get("items") if isinstance(paths, dict) and paths.get("type") == "array" else None
    if not isinstance(items, dict) or items.get("type") != "string":
        raise ValueError("schema must define evidence.files_read as an array of strings")
    return response_validator(schema)


def response_validator(schema: dict) -> Draft202012Validator:
    resource = DRAFT202012.create_resource(schema)
    uri = resource.id() or ""
    registry = Registry().with_resource(uri, resource)
    # instance validation can skip rules such as the item schema of an empty array.
    pending = [(resource, registry.resolver(uri))]
    try:
        while pending:
            node, resolver = pending.pop()
            if isinstance(node.contents, dict):
                for keyword in ("$ref", "$dynamicRef"):
                    if keyword in node.contents:
                        reference = node.contents[keyword]
                        target = resolver.lookup(reference).contents
                        try:
                            Draft202012Validator.check_schema(target)
                        except SchemaError as exc:
                            raise ValueError(
                                f"schema reference {reference!r} has an invalid target: "
                                f"{exc.message}"
                            ) from exc
            pending.extend((child, resolver.in_subresource(child)) for child in node.subresources())
    except (Unresolvable, RecursionError, OverflowError) as exc:
        raise ValueError(f"cannot resolve response schema: {exc}") from exc
    return Draft202012Validator(schema, registry=registry)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--reviewer")
    args = parser.parse_args()

    try:
        validator = load_validator()
    except (OSError, SchemaError, ValueError) as e:
        print(f"ERROR: invalid or unreadable reviewer schema: {e}", file=sys.stderr)
        return 1

    try:
        if args.path is not None:
            raw = args.path.read_text()
        else:
            raw = sys.stdin.read()
        data = json.loads(raw)
    except (OSError, ValueError) as e:
        print(f"ERROR: invalid JSON or unreadable input: {e}", file=sys.stderr)
        return 1

    try:
        errors = sorted(response_errors(validator, data), key=lambda e: list(e.absolute_path))
    except ValueError as e:
        print(f"ERROR: invalid or unreadable reviewer schema: {e}", file=sys.stderr)
        return 1
    if errors:
        for err in errors:
            loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
            print(f"ERROR: {loc}: {err.message}", file=sys.stderr)
        return 1

    if args.reviewer is not None and data["reviewer"] != args.reviewer:
        print(
            f"ERROR: expected reviewer {args.reviewer!r}, got {data['reviewer']!r}",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
