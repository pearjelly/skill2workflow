"""Validate the bounded Workflow DSL input-schema subset and its trigger values."""

from __future__ import annotations

import json
import math
from typing import Callable, Dict, List, Optional, Sequence

from ._json_values import json_equal
from .domain.pointers import from_tokens as _json_pointer


INPUT_SCHEMA_MAX_BYTES = 64 * 1024
INPUT_SCHEMA_MAX_DEPTH = 8
INPUT_SCHEMA_MAX_PROPERTIES = 128
INPUT_SCHEMA_MAX_ENUM_ITEMS = 128
INPUT_KEYWORD_GROUPS = (
    (("object",), ("properties", "required", "additionalProperties")),
    (("array",), ("items",)),
    (("string",), ("minLength", "maxLength")),
    (("number", "integer"), ("minimum", "maximum")),
    (("boolean", "null"), ()),
)
_KEYS_BY_TYPE = {kind: set(keys) | {"type", "enum"} for kinds, keys in INPUT_KEYWORD_GROUPS for kind in kinds}
_SUPPORTED_KEYS = set.union(*_KEYS_BY_TYPE.values())


class InputSchemaValidationError(ValueError):
    """Raised when a trigger input violates a published input contract."""

    def __init__(self, code: str, message: str, path: Sequence[object]):
        self.code = code
        self.path = list(path)
        super().__init__(message)


def object_fields(schema):
    """Read declared object fields for reviews, including incomplete local drafts."""
    document = schema if isinstance(schema, dict) else {}
    properties, required = document.get("properties"), document.get("required")
    return (properties if isinstance(properties, dict) else {}, required if isinstance(required, list) else [],
            document.get("additionalProperties", True))


def _schema_issue(code, message, path):
    return {"code": "input_schema_" + code, "message": message, "path": list(path), "severity": "error"}


def validate_input_schema_contract(
    schema: object, path: Optional[Sequence[object]] = None,
) -> List[Dict[str, object]]:
    """Return structured findings for the entire schema, including nested properties."""
    root = list(path or ["input_schema"])
    if not isinstance(schema, dict):
        return [_schema_issue("invalid", "input_schema must be an object", root)]
    try:
        size = len(json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return [_schema_issue("invalid", "input_schema must be finite JSON", root)]
    errors = []
    if size > INPUT_SCHEMA_MAX_BYTES:
        errors.append(_schema_issue("too_large", f"input_schema must be at most {INPUT_SCHEMA_MAX_BYTES} UTF-8 bytes", root))
    errors.extend(_schema_findings(schema, root, depth=0))
    return errors


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value):
    # Conversion to float would lose precision and overflow on large JSON integers.
    return _integer(value) or (isinstance(value, float) and math.isfinite(value))


_TYPE_CHECKS = {"null": lambda value: value is None, "boolean": lambda value: isinstance(value, bool),
             "integer": _integer, "number": _number, "string": lambda value: isinstance(value, str),
             "object": lambda value: isinstance(value, dict), "array": lambda value: isinstance(value, list)}
_NUMBER_BOUNDS = ("minimum", "maximum")
_BOUNDS = {"string": ("minLength", "maxLength"), "integer": _NUMBER_BOUNDS, "number": _NUMBER_BOUNDS}


def _schema_findings(schema, path, depth):
    def issue(code, message, *fields):
        return _schema_issue(code, message, [*path, *fields])

    if depth > INPUT_SCHEMA_MAX_DEPTH:
        yield issue("depth_exceeded", f"input_schema nesting must be at most {INPUT_SCHEMA_MAX_DEPTH} levels")
        return
    if not isinstance(schema, dict):
        yield issue("node_invalid", "input_schema nodes must be objects")
        return
    for key in sorted(schema.keys() - _SUPPORTED_KEYS):
        yield issue("keyword_unsupported", f"input_schema keyword is not supported: {key}", key)
    kind = schema.get("type")
    if not isinstance(kind, str) or kind not in _KEYS_BY_TYPE:
        yield issue("type_invalid", "input_schema.type must be one of array, boolean, integer, null, number, object, string", "type")
        return
    if depth == 0 and kind != "object":
        yield issue("root_invalid", "input_schema root type must be object", "type")
    if "enum" in schema:
        choices = schema["enum"]
        if not isinstance(choices, list) or not 1 <= len(choices) <= INPUT_SCHEMA_MAX_ENUM_ITEMS:
            yield issue("enum_invalid",
                        f"input_schema.enum must be a non-empty list of at most {INPUT_SCHEMA_MAX_ENUM_ITEMS} items", "enum")
    for key in sorted(schema.keys() & (_SUPPORTED_KEYS - _KEYS_BY_TYPE[kind])):
        yield issue("keyword_invalid", f"input_schema keyword {key} is not valid for type {kind}", key)

    if kind == "array" and "items" in schema:
        yield from _schema_findings(schema["items"], [*path, "items"], depth + 1)
    if kind == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            yield issue("properties_invalid", "input_schema.properties must be an object", "properties")
        elif len(properties) > INPUT_SCHEMA_MAX_PROPERTIES:
            yield issue("properties_too_many",
                        f"input_schema.properties must contain at most {INPUT_SCHEMA_MAX_PROPERTIES} properties", "properties")
        else:
            for name, child in properties.items():
                if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 128:
                    yield issue("property_name_invalid",
                                "input_schema property names must be non-empty strings of at most 128 UTF-8 bytes", "properties")
                else:
                    yield from _schema_findings(child, [*path, "properties", name], depth + 1)
        required = schema.get("required", [])
        if not isinstance(required, list) or any(not isinstance(key, str) or not key for key in required):
            yield issue("required_invalid", "input_schema.required must be a list of property names", "required")
        elif len(required) != len(set(required)):
            yield issue("required_invalid", "input_schema.required must not contain duplicates", "required")
        elif isinstance(properties, dict) and set(required) - properties.keys():
            yield issue("required_unknown", "input_schema.required must reference declared properties", "required")
        if not isinstance(schema.get("additionalProperties", True), bool):
            yield issue("additional_properties_invalid", "input_schema.additionalProperties must be a boolean", "additionalProperties")

    if kind in _BOUNDS:
        low, high = _BOUNDS[kind]
        length = kind == "string"
        is_number = _integer if length else _number
        for key in (low, high):
            if key in schema and (not is_number(schema[key]) or length and schema[key] < 0):
                expected = "a non-negative integer" if length else "a finite number"
                yield issue("keyword_invalid", f"input_schema.{key} must be {expected}", key)
        if is_number(schema.get(low)) and is_number(schema.get(high)) and schema[low] > schema[high]:
            yield issue("length_range_invalid" if length else "number_range_invalid", f"input_schema.{low} must not exceed {high}")
        if length and is_number(schema.get(high)) and schema[high] > 1024 * 1024:
            yield issue("length_range_invalid", "input_schema.maxLength is too large", high)


def validate_trigger_input(schema: object, value: object) -> None:
    """Validate the contract, then refuse the first invalid input location."""
    if schema is not None:
        trigger_input_validator(schema)(value)


def trigger_input_validator(schema: object) -> Callable[[object], None]:
    """Check one published schema snapshot and reuse it for multiple inputs."""
    errors = validate_input_schema_contract(schema) if schema is not None else []
    issue = errors[0] if errors else None

    def validate(value):
        if issue is not None:
            raise InputSchemaValidationError(issue["code"], "published workflow input_schema is invalid", issue["path"])
        if schema is not None:
            _check_input(schema, value, ["input"])

    return validate


def _check_input(schema, value, path):
    def reject(code, reason):
        raise InputSchemaValidationError("input_" + code, f"trigger input at {_json_pointer(path)} {reason}", path)

    kind = schema["type"]
    if not _TYPE_CHECKS[kind](value):
        reject("type", "has the wrong type")
    if "enum" in schema and not any(type(value) is type(choice) and json_equal(value, choice) for choice in schema["enum"]):
        reject("enum", "is not an allowed value")
    if kind == "object":
        properties = schema.get("properties", {})
        for name in schema.get("required", ()):
            if name not in value:
                field = [*path, name]
                raise InputSchemaValidationError("input_required",
                                                f"required trigger input property is missing at {_json_pointer(field)}", field)
        if schema.get("additionalProperties") is False and (unknown := value.keys() - properties.keys()):
            field = [*path, sorted(unknown)[0]]
            raise InputSchemaValidationError("input_unknown_property",
                                            f"trigger input contains an undeclared property at {_json_pointer(field)}", field)
        for name, child in properties.items():
            if name in value:
                _check_input(child, value[name], [*path, name])
    elif kind == "array" and "items" in schema:
        for index, item in enumerate(value):
            _check_input(schema["items"], item, [*path, index])
    elif kind in _BOUNDS:
        low, high = _BOUNDS[kind]
        length = kind == "string"
        measured = len(value) if length else value
        if low in schema and measured < schema[low]:
            if length:
                reject("string_too_short", "is shorter than allowed")
            reject("number_too_small", "is below the allowed minimum")
        if high in schema and measured > schema[high]:
            if length:
                reject("string_too_long", "is longer than allowed")
            reject("number_too_large", "exceeds the allowed maximum")
