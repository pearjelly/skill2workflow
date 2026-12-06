"""Validate explicit Skill HTTP actions without credential or network access."""

import copy
import json

from . import connectors
from .frontmatter import SkillHttpSchemeError, SkillHttpUrlError
from .http_assertions import _validate_skill_http_url, validate_http_assertion_binding
from .retry_policy import MAX_RETRY_BACKOFF_MS


_REQUEST_FIELDS = frozenset({"url", "method", "headers", "timeout_ms", "allowed_origins", "input_mapping", "response_mode"})


def skill_http_retry(value):
    """Accept only an explicit, bounded source opt-in; never clamp or coerce."""
    if not isinstance(value, dict) or set(value) - {"max_attempts", "backoff_ms"}:
        raise ValueError("Invalid Skill step annotation")
    retries, delay = value.get("max_attempts"), value.get("backoff_ms", 0)
    if (type(retries) is not int or not 0 <= retries <= 3
            or type(delay) is not int or not 0 <= delay <= MAX_RETRY_BACKOFF_MS):
        raise ValueError("Invalid Skill step annotation")
    return dict(value)


def skill_http_action_binding(config):
    """Return a copied existing HTTP binding with metadata-only retention default."""
    return skill_http_binding("http", config)


def skill_http_binding(kind, config):
    """Validate either authored HTTP declaration without resolving a credential."""
    try:
        if kind not in ("http", "http_assert"):
            raise ValueError()
        assertion = kind == "http_assert"
        allowed = {"request", "credentials", "assertions"} if assertion else {"request", "credentials"}
        if not isinstance(config, dict) or set(config) - allowed:
            raise ValueError()
        request = config.get("request")
        fields = _REQUEST_FIELDS if assertion else _REQUEST_FIELDS | {"body"}
        if not isinstance(request, dict) or set(request) - fields:
            raise ValueError()
        return _assertion_binding(config, request) if assertion else _action_binding(config, request)
    except SkillHttpUrlError:
        raise
    except (connectors.ConnectorExecutionError, ValueError, TypeError, AttributeError,
            UnicodeError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid Skill step annotation") from error


def _action_binding(config, request):
    url, method = request.get("url"), request.get("method", "GET")
    if not isinstance(url, str) or not isinstance(method, str):
        raise ValueError()
    headers = _skill_headers(request)
    parsed = connectors._validate_http_request_metadata(url, method, headers)
    _check_timeout(request)
    if request.get("response_mode", "metadata") not in connectors.HTTP_RESPONSE_MODES:
        raise ValueError()
    if "allowed_origins" in request:
        if not isinstance(request["allowed_origins"], list):
            raise ValueError()
        connectors.normalize_http_allowed_origins(request["allowed_origins"])
    mappings = request.get("input_mapping", [])
    if not isinstance(mappings, list) or any(
        not isinstance(item, dict) or set(item) - {"from", "to", "required"}
        or not isinstance(item.get("from"), str) or not isinstance(item.get("to"), str) for item in mappings
    ):
        raise ValueError()
    targets = {mapping["target_kind"] for mapping in connectors._normalize_input_mapping(mappings)}
    _validate_skill_http_url(url, parsed=parsed, include_query="query" not in targets)
    body = request.get("body")
    if body is not None and not isinstance(body, dict) and "body" in targets:
        raise ValueError()
    if "body" in request and len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")) > connectors.MAX_HTTP_PAYLOAD_BYTES:
        raise ValueError()
    names = _credential_headers(config)
    if names:
        connectors._validate_http_headers({**headers, **dict.fromkeys(names, "")})
    binding = copy.deepcopy(config)
    binding.update(id="http", kind="http")
    binding["request"].setdefault("response_mode", "metadata")
    return binding


def _assertion_binding(config, request):
    binding = dict(config, id="http_assert", kind="http_assert")
    if validate_http_assertion_binding(binding):
        raise ValueError()
    url = request.get("url")
    if not isinstance(url, str):
        raise ValueError()
    if not url.startswith(("http://", "https://")):
        if url.lower().startswith(("http://", "https://")):
            raise SkillHttpSchemeError()
        raise ValueError()
    parsed = connectors._validate_http_url(url)
    _validate_skill_http_url(url, parsed=parsed, include_query=not request.get("input_mapping"))
    _check_timeout(request)
    connectors._validate_http_headers(_skill_headers(request))
    _credential_headers(config)
    return binding


def _skill_headers(request):
    headers = request.get("headers", {})
    if not isinstance(headers, dict) or any(not isinstance(key, str) or not isinstance(value, str)
                                            for key, value in headers.items()):
        raise ValueError()
    return headers


def _check_timeout(request):
    timeout = request.get("timeout_ms", 0)
    if type(timeout) is not int or not 0 <= timeout <= 86_400_000:
        raise ValueError()


def _credential_headers(config):
    credentials = config.get("credentials", [])
    if not isinstance(credentials, list) or len(credentials) > 32:
        raise ValueError()
    names = []
    for item in credentials:
        if (not isinstance(item, dict) or set(item) != {"target", "name", "handle"}
                or item["target"] != "header" or not isinstance(item["name"], str)
                or not item["name"] or not connectors._is_http_token(item["name"])
                or not isinstance(item["handle"], str) or not item["handle"]
                or len(item["handle"].encode("utf-8")) > 1024):
            raise ValueError()
        names.append(item["name"])
    return names
