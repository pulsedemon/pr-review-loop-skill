"""Discover and validate references within an installed JSON schema."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from referencing import Registry
from referencing.jsonschema import DRAFT202012

_SCHEMA_MAPS = ("$defs", "definitions", "dependentSchemas", "patternProperties", "properties")
_SCHEMA_ARRAYS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SCHEMA_VALUES = (
    "additionalProperties",
    "contains",
    "contentSchema",
    "else",
    "if",
    "items",
    "not",
    "propertyNames",
    "then",
    "unevaluatedItems",
    "unevaluatedProperties",
)


def _schema_uri(base_uri: str, value: str, pointer: str, source: Path) -> tuple[str, str]:
    if value.startswith("#"):
        return base_uri, value[1:]
    try:
        joined = urljoin(base_uri, value)
        urlsplit(joined)
    except ValueError as exc:
        raise ValueError(f"{source}: invalid URI {value!r} at {pointer}: {exc}") from exc
    return urldefrag(joined)


@dataclass(frozen=True)
class _SchemaLocation:
    pointer: str
    value: Any
    resource_uri: str
    is_resource: bool


@dataclass(frozen=True)
class SchemaIndex:
    document: Any
    locations: dict[str, _SchemaLocation]
    registry: Registry


def _schema_locations(schema: Any, retrieval_uri: str, source: Path) -> Iterator[_SchemaLocation]:
    """walk schema-bearing keywords, leaving annotation data untouched."""
    pending = [("", retrieval_uri, schema)]
    while pending:
        pointer, parent_uri, node = pending.pop()
        identifier = node.get("$id") if isinstance(node, dict) else None
        resource_uri = parent_uri
        if identifier is not None:
            resource_uri, _ = _schema_uri(parent_uri, identifier, f"{pointer}/$id", source)
        yield _SchemaLocation(pointer, node, resource_uri, not pointer or identifier is not None)
        if not isinstance(node, dict):
            continue
        for keyword in _SCHEMA_VALUES:
            if keyword in node:
                pending.append((f"{pointer}/{keyword}", resource_uri, node[keyword]))
        for keyword in _SCHEMA_ARRAYS:
            for index, child in enumerate(node.get(keyword, [])):
                pending.append((f"{pointer}/{keyword}/{index}", resource_uri, child))
        for keyword in _SCHEMA_MAPS:
            for name, child in node.get(keyword, {}).items():
                escaped = name.replace("~", "~0").replace("/", "~1")
                pending.append((f"{pointer}/{keyword}/{escaped}", resource_uri, child))


def index_schema(schema: Any, source: Path) -> SchemaIndex:
    """index declared Draft 2020-12 schema locations and resolve references locally."""
    retrieval_uri = source.absolute().as_uri()
    locations = {
        location.pointer: location for location in _schema_locations(schema, retrieval_uri, source)
    }
    resources = {}
    anchors: dict[tuple[str, str], str] = {}
    for location in locations.values():
        if location.is_resource:
            uri = location.resource_uri
            if uri in resources:
                first = resources[uri].pointer or "/"
                raise ValueError(
                    f"{source}: duplicate schema resource {uri!r} at {first} and {location.pointer}"
                )
            resources[uri] = location
        if not isinstance(location.value, dict):
            continue
        for keyword in ("$anchor", "$dynamicAnchor"):
            if keyword in location.value:
                key = (location.resource_uri, location.value[keyword])
                declaration = f"{location.pointer}/{keyword}"
                if key in anchors:
                    raise ValueError(
                        f"{source}: duplicate schema anchor {key[1]!r} in {key[0]} "
                        f"at {anchors[key]} and {declaration}"
                    )
                anchors[key] = declaration

    for location in locations.values():
        if not isinstance(location.value, dict):
            continue
        for keyword in ("$ref", "$dynamicRef"):
            if keyword not in location.value:
                continue
            reference = location.value[keyword]
            uri, fragment = _schema_uri(
                location.resource_uri, reference, f"{location.pointer}/{keyword}", source
            )
            resource = resources.get(uri)
            if resource is None:
                raise ValueError(
                    f"{source}: schema reference {reference!r} points outside the installed schema"
                )
            if fragment and not fragment.startswith("/"):
                declared = (uri, fragment) in anchors
            else:
                declared = resource.pointer + unquote(fragment) in locations
            if not declared:
                raise ValueError(f"{source}: unresolved schema reference {reference!r}")

    try:
        registry = (
            Registry().with_resource(retrieval_uri, DRAFT202012.create_resource(schema)).crawl()
        )
    except (AttributeError, RecursionError) as exc:
        raise ValueError(f"{source}: cannot index schema resources: {exc}") from exc
    return SchemaIndex(schema, locations, registry)
