"""Value-free JSON source admission and finite UTF-8 encoding."""

import hashlib
import json
import math
import re


SHA256_PATTERN = r"^[0-9a-f]{64}$"
_DIGEST = re.compile(SHA256_PATTERN)


def is_sha256(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def json_equal(left, right):
    """Compare finite JSON values with distinct boolean and numeric types."""
    if type(left) is not type(right):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(item, right[key]) for key, item in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def canonical_json_checksum(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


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


def bounded_number(token):
    if len(token) > 128:
        raise ValueError("oversized number")
    number = float(token) if any(ch in token for ch in ".eE") else int(token)
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError("nonfinite number")
    return number


class JsonPrecisionError(ValueError):
    """A protocol number would change value when encoded again."""


def decimal_key(value):
    """Normalize equality without expanding even an extremely small exponent."""
    coefficient, _, exponent = value.lower().partition('e')
    whole, _, fraction = coefficient.lstrip('-').partition('.')
    digits = (whole + fraction).lstrip('0')
    if not digits:
        return False, '', 0  # All signed/exponent forms of zero compare equally.
    significant = digits.rstrip('0')
    scale = int(exponent or '0') - len(fraction) + len(digits) - len(significant)
    return coefficient.startswith('-'), significant, scale


def exact_number(value):
    number = bounded_number(value)
    original = decimal_key(value)
    if original == decimal_key(str(number)):
        return number
    negative, significant, scale = original
    # Preserve integer-valued decimals exactly instead of rounding to a float.
    # The guard also bounds expansion independently of the finite-range check.
    if scale >= 0 and len(significant) + scale <= 4096:
        return int(('-' if negative else '') + significant + '0' * scale)
    raise JsonPrecisionError("JSON decimal cannot be represented exactly")


def reject_constant(_):
    raise ValueError("invalid JSON constant")


def load_bounded_json(payload, parse_float=exact_number):
    """Decode finite numbers and unique object keys from a bounded protocol frame."""
    return json.loads(payload, object_pairs_hook=unique_json_object, parse_int=bounded_number,
                      parse_float=parse_float, parse_constant=reject_constant)
