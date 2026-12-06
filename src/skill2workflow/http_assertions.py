"""Bounded JSON response assertions; no expressions or executable source."""

import json
import re
from urllib.parse import urlsplit

from ._json_values import JsonPrecisionError, bounded_number as _number, decimal_key, load_bounded_json as _load_json
from .domain.pointers import MISSING as MISSING, lookup as json_pointer_value
from .frontmatter import SkillHttpSchemeError, SkillHttpTargetError, SkillNumberPrecisionError


CONFIG_ERROR = "http assertion configuration is invalid"


def json_scalar_equal(actual, expected):
    return (isinstance(actual, bool) == isinstance(expected, bool)
            and type(actual) in (str, int, float, bool, type(None))
            and actual == expected)


def validate_http_assertion_binding(binding):
    """Return a fixed error or None, before credentials or transport."""
    try:
        request = binding.get("request")
        checks = binding.get("assertions")
        if not isinstance(request, dict) or request.get("method", "GET") != "GET":
            return CONFIG_ERROR
        if "body" in request or request.get("response_mode", "full") != "full":
            return CONFIG_ERROR
        mappings = request.get("input_mapping", [])
        if not isinstance(mappings, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("to"), str)
            or not item["to"].startswith("/query/") for item in mappings
        ):
            return CONFIG_ERROR
        if not isinstance(checks, list) or not 1 <= len(checks) <= 16:
            return CONFIG_ERROR
        for check in checks:
            if not isinstance(check, dict) or set(check) != {"path", "equals"}:
                return CONFIG_ERROR
            path, expected = check["path"], check["equals"]
            if not isinstance(path, str) or len(path.encode("utf-8")) > 1024:
                return CONFIG_ERROR
            if path and (not path.startswith("/") or path.count("/") > 32):
                return CONFIG_ERROR
            if re.search(r"~(?![01])", path):
                return CONFIG_ERROR
            if expected is not None and type(expected) not in (str, int, float, bool):
                return CONFIG_ERROR
            if len(json.dumps(expected, allow_nan=False, ensure_ascii=False).encode("utf-8")) > 4096:
                return CONFIG_ERROR
    except (AttributeError, ValueError, TypeError, OverflowError, UnicodeError):
        return CONFIG_ERROR
    return None


class _ResponseDecimal(str):
    """Keep a response number's bounded token without binary rounding."""

    __slots__ = ()


def _response_decimal(value):
    _number(value)  # Preserve existing token-length and finite-range refusals.
    return _ResponseDecimal(value)


def load_assertion_json(payload):
    return _load_json(payload, _number)


def load_skill_json(payload):
    """Read source numbers without changing their authored decimal value."""
    try:
        return _load_json(payload)
    except JsonPrecisionError:
        raise SkillNumberPrecisionError() from None


def skill_http_assertion_binding(config):
    from .skill_http import skill_http_binding

    return skill_http_binding("http_assert", config)


def evaluate_http_assertions(payload, checks):
    """Return only a fixed outcome; never return response or expected values."""
    try:
        document = _load_json(payload, _response_decimal)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return "http assertion response is invalid"
    for check in checks:
        actual = json_pointer_value(document, check["path"])
        expected = check["equals"]
        # JSON numbers compare numerically; booleans never equal 0 or 1.
        if type(actual) in (int, _ResponseDecimal) and type(expected) in (int, float):
            matches = decimal_key(str(actual)) == decimal_key(str(expected))
        else:
            matches = json_scalar_equal(actual, expected)
        if not matches:
            return "http assertion did not match"
    return None


def _wire_safe_http_target(url, *, include_query=True, parsed=None):
    """Return the parsed target when its wire path and query contain visible ASCII."""
    # urlsplit silently removes tabs, including from host/path/query. Reject
    # them before parsing so query normalization cannot alter the destination.
    # A fragment is never sent and does not participate in request routing.
    if '\t' in url.partition('#')[0]:
        return None
    try:
        if parsed is None:
            parsed = urlsplit(url)
    except ValueError:
        return None
    target = parsed.path + (('?' + parsed.query) if include_query and parsed.query else '')
    return parsed if all(33 <= ord(character) <= 126 for character in target) else None


def _validate_skill_http_url(url, *, include_query, parsed=None):
    if not url.startswith(('http://', 'https://')):
        if url[:8].lower().startswith(('http://', 'https://')):
            raise SkillHttpSchemeError()
        raise ValueError('Invalid Skill step annotation')
    if not _wire_safe_http_target(url, include_query=include_query, parsed=parsed):
        raise SkillHttpTargetError()
