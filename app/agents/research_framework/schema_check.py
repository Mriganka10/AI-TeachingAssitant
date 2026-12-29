"""A small JSON Schema checker in plain Python, used in place of the jsonschema package.

jsonschema depends on rpds, a compiled library that Windows Application Control (Smart App
Control, company policies) can block, which stops the app from starting. The framework's schemas
use only these keywords, which this module checks as JSON Schema 2020-12 does:
type, properties, required, additionalProperties, items, enum, const, minItems, maxItems,
minLength, maxLength, minimum, maximum, if / then / else and allOf. Annotations ($schema, title,
description) are ignored. An unknown keyword raises, so a schema change cannot be skipped silently.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

ANNOTATIONS = {"$schema", "$id", "title", "description", "default", "examples", "$comment"}
CHECKED = {"type", "properties", "required", "additionalProperties", "items", "enum", "const", "minItems",
           "maxItems", "minLength", "maxLength", "minimum", "maximum", "if", "then", "else", "allOf"}


@dataclass
class SchemaError:
    message: str
    path: list = field(default_factory=list)


def _is_type(value, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and value.is_integer())
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    raise ValueError(f"unknown schema type {name!r}")


def _same(a, b) -> bool:
    # JSON equality: true is not 1, and 1 equals 1.0.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def iter_errors(schema, data, path: list | None = None) -> Iterator[SchemaError]:
    path = path or []
    if schema is True or schema == {}:
        return
    if schema is False:
        yield SchemaError("False schema does not allow this value", path)
        return
    unknown = set(schema) - CHECKED - ANNOTATIONS
    if unknown:
        raise ValueError(f"schema keyword(s) not supported: {sorted(unknown)}")

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(data, t) for t in types):
            yield SchemaError(f"{data!r:.60} is not of type {', '.join(repr(t) for t in types)}", path)
            return
    if "enum" in schema and not any(_same(data, option) for option in schema["enum"]):
        yield SchemaError(f"{data!r:.60} is not one of {schema['enum']!r:.80}", path)
    if "const" in schema and not _same(data, schema["const"]):
        yield SchemaError(f"{schema['const']!r} was expected", path)

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            yield SchemaError(f"{data} is less than the minimum of {schema['minimum']}", path)
        if "maximum" in schema and data > schema["maximum"]:
            yield SchemaError(f"{data} is greater than the maximum of {schema['maximum']}", path)
    if isinstance(data, str):
        if "minLength" in schema and len(data) < schema["minLength"]:
            yield SchemaError(f"{data!r:.60} is too short", path)
        if "maxLength" in schema and len(data) > schema["maxLength"]:
            yield SchemaError(f"{data!r:.60} is too long", path)

    if isinstance(data, list):
        if "minItems" in schema and len(data) < schema["minItems"]:
            yield SchemaError(f"should have at least {schema['minItems']} item(s), has {len(data)}", path)
        if "maxItems" in schema and len(data) > schema["maxItems"]:
            yield SchemaError(f"should have at most {schema['maxItems']} item(s), has {len(data)}", path)
        if "items" in schema:
            for index, item in enumerate(data):
                yield from iter_errors(schema["items"], item, [*path, index])

    if isinstance(data, dict):
        for name in schema.get("required", []):
            if name not in data:
                yield SchemaError(f"{name!r} is a required property", path)
        properties = schema.get("properties", {})
        for name, value in data.items():
            if name in properties:
                yield from iter_errors(properties[name], value, [*path, name])
        extra = schema.get("additionalProperties", True)
        others = [name for name in data if name not in properties]
        if extra is False and others:
            yield SchemaError(f"additional properties are not allowed ({', '.join(map(repr, others))} unexpected)", path)
        elif isinstance(extra, dict):
            for name in others:
                yield from iter_errors(extra, data[name], [*path, name])

    for part in schema.get("allOf", []):
        yield from iter_errors(part, data, path)
    if "if" in schema:
        matched = not any(True for _ in iter_errors(schema["if"], data, path))
        branch = schema.get("then") if matched else schema.get("else")
        if branch is not None:
            yield from iter_errors(branch, data, path)


def check_schemas_supported(schema) -> None:
    """Raise ValueError if a schema uses a keyword this module does not check."""
    def walk(node):
        if isinstance(node, dict):
            unknown = set(node) - CHECKED - ANNOTATIONS
            if unknown:
                raise ValueError(f"schema keyword(s) not supported: {sorted(unknown)}")
            for key, value in node.items():
                if key == "properties":
                    for sub in value.values():
                        walk(sub)
                elif key in ("items", "additionalProperties", "if", "then", "else"):
                    walk(value)
                elif key == "allOf":
                    for sub in value:
                        walk(sub)
    walk(schema)
