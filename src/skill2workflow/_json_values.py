"""Value-free JSON source admission and finite UTF-8 encoding."""

import json


class DuplicateJsonKeyError(ValueError):
    """An object contains the same decoded key more than once."""


def unique_json_object(pairs):
    """Decode one source object without silently discarding repeated fields."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError("JSON document contains duplicate object keys")
        result[key] = value
    return result


def request_json_object(pairs):
    """Preserve each HTTP route's malformed-JSON error handling on duplicates."""
    try:
        return unique_json_object(pairs)
    except ValueError:
        # Use no source document, key or value in the exception. HTTP handlers
        # already translate JSONDecodeError into their fixed 400 vocabulary.
        raise json.JSONDecodeError("JSON document contains duplicate object keys", "", 0) from None


def encode_finite_json(value, *, label: str, indent=None, sort_keys=True, compact=True) -> bytes:
    options = {"ensure_ascii": False, "allow_nan": False, "sort_keys": sort_keys, "indent": indent}
    if compact:
        options["separators"] = (",", ":")
    try:
        text = json.dumps(value, **options)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError(f"{label} must be JSON serializable") from None
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{label} must be valid UTF-8") from None
