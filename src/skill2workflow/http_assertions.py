"""Bounded JSON response assertions; no expressions or executable source."""

import json
import math
import re
from urllib.parse import urlsplit
from .frontmatter import SkillHttpSchemeError, SkillHttpTargetError, SkillNumberPrecisionError


CONFIG_ERROR = "http assertion configuration is invalid"


def _request_target_is_wire_safe(url, *, include_query=True):
    """Match the ASCII request-target restrictions of Python's HTTP client."""
    # urlsplit silently removes tabs, including from host/path/query. Reject
    # them before parsing so query normalization cannot alter the destination.
    # A fragment is never sent and does not participate in request routing.
    if '\t' in url.partition('#')[0]:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    target = parsed.path + (('?' + parsed.query) if include_query and parsed.query else '')
    return all(33 <= ord(character) <= 126 for character in target)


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


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _number(value):
    if len(value) > 128:
        raise ValueError("oversized number")
    result = float(value) if any(char in value for char in ".eE") else int(value)
    if isinstance(result, float) and not math.isfinite(result):
        raise ValueError("nonfinite number")
    return result


def _constant(value):
    raise ValueError("invalid constant")


class _ResponseDecimal(str):
    """Keep a response number's bounded token without binary rounding."""

    __slots__ = ()


def _response_decimal(value):
    _number(value)  # Preserve existing token-length and finite-range refusals.
    return _ResponseDecimal(value)


def _decimal_key(value):
    """Normalize equality without expanding even an extremely small exponent."""
    coefficient, _, exponent = value.lower().partition('e')
    whole, _, fraction = coefficient.lstrip('-').partition('.')
    digits = (whole + fraction).lstrip('0')
    if not digits:
        return False, '', 0  # All signed/exponent forms of zero compare equally.
    significant = digits.rstrip('0')
    scale = int(exponent or '0') - len(fraction) + len(digits) - len(significant)
    return coefficient.startswith('-'), significant, scale


def _load_json(payload, parse_float):
    return json.loads(payload, object_pairs_hook=_object, parse_int=_number,
                      parse_float=parse_float, parse_constant=_constant)


def _source_number(value):
    number = _number(value)
    original = _decimal_key(value)
    if original == _decimal_key(str(number)):
        return number
    negative, significant, scale = original
    # Preserve integer-valued decimals exactly instead of rounding to a float.
    # The guard also bounds expansion independently of the finite-range check.
    if scale >= 0 and len(significant) + scale <= 4096:
        return int(('-' if negative else '') + significant + '0' * scale)
    raise SkillNumberPrecisionError()


def load_assertion_json(payload):
    return _load_json(payload, _source_number)


def skill_http_assertion_binding(config):
    """Build one explicit binding without resolving credentials or using I/O."""
    try:
        if not isinstance(config, dict) or set(config) - {"request", "assertions", "credentials"}:
            raise ValueError()
        binding = dict(config, id="http_assert", kind="http_assert")
        if validate_http_assertion_binding(binding):
            raise ValueError()
        request = config["request"]
        if set(request) - {"url", "method", "headers", "timeout_ms", "allowed_origins", "input_mapping", "response_mode"}:
            raise ValueError()
        url = request.get("url")
        if isinstance(url, str) and not url.startswith(("http://", "https://")) and url.lower().startswith(("http://", "https://")):
            raise SkillHttpSchemeError()
        if (not isinstance(url, str) or not url.startswith(("http://", "https://"))
                or len(url.encode("utf-8")) > 16384 or any(c in url for c in "\r\n\x00")):
            raise ValueError()
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        parsed.port
        if not _request_target_is_wire_safe(url, include_query=not bool(request.get('input_mapping'))):
            raise SkillHttpTargetError()
        if "timeout_ms" in request and (type(request["timeout_ms"]) is not int or not 0 <= request["timeout_ms"] <= 86400000):
            raise ValueError()
        headers = request.get("headers", {})
        if not isinstance(headers, dict) or len(headers) > 64:
            raise ValueError()
        if any(not isinstance(k, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", k)
               or not isinstance(v, str) or any(c in v for c in "\r\n\x00") for k, v in headers.items()):
            raise ValueError()
        if sum(len((k + v).encode("utf-8")) + 2 for k, v in headers.items()) > 65536:
            raise ValueError()
        credentials = config.get("credentials", [])
        if not isinstance(credentials, list) or len(credentials) > 32:
            raise ValueError()
        for item in credentials:
            if (not isinstance(item, dict) or set(item) != {"target", "name", "handle"}
                    or item["target"] != "header" or not isinstance(item["name"], str)
                    or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", item["name"])
                    or not isinstance(item["handle"], str) or not item["handle"]
                    or len(item["handle"].encode("utf-8")) > 1024):
                raise ValueError()
        return binding
    except (SkillHttpSchemeError, SkillHttpTargetError):
        raise
    except (ValueError, TypeError, AttributeError, UnicodeError) as error:
        raise ValueError("Invalid Skill step annotation") from error


def evaluate_http_assertions(payload, checks):
    """Return only a fixed outcome; never return response or expected values."""
    try:
        document = _load_json(payload, _response_decimal)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return "http assertion response is invalid"
    for check in checks:
        actual = document
        try:
            for token in check["path"].split("/")[1:] if check["path"] else []:
                token = token.replace("~1", "/").replace("~0", "~")
                if isinstance(actual, dict):
                    actual = actual[token]
                elif isinstance(actual, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", token):
                    actual = actual[int(token)]
                else:
                    return "http assertion did not match"
        except (KeyError, IndexError):
            return "http assertion did not match"
        expected = check["equals"]
        # JSON numbers compare numerically; booleans never equal 0 or 1.
        if type(actual) in (int, _ResponseDecimal) and type(expected) in (int, float):
            # Expected floats mean their canonical JSON decimal representation,
            # not the implementation's hidden binary fraction.
            matched = _decimal_key(str(actual)) == _decimal_key(str(expected))
        else:
            matched = (type(actual) in (str, bool, type(None))
                       and isinstance(actual, bool) == isinstance(expected, bool)
                       and actual == expected)
        if not matched:
            return "http assertion did not match"
    return None
