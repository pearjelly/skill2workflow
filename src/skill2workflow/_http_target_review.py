"""Static target review shared by execution notes and HTTP preflight."""

from typing import Optional, Tuple
from urllib.parse import SplitResult, urlsplit

from .connectors import (
    ConnectorExecutionError, MAX_HTTP_URL_BYTES, _validate_http_url,
    _validated_http_request_host,
)
from .http_assertions import _wire_safe_http_target


def local_url_correction(request: object) -> Optional[str]:
    """Describe a recognizable cause of an already-rejected URL; never return draft text."""
    url = request.get("url") if isinstance(request, dict) else None
    if not isinstance(url, str):
        return "The URL is not text. Replace it with an http:// or https:// address." if url is not None else None
    if "\r" in url or "\n" in url:
        return "Remove the line break from the URL. The address must be a single line."
    try:
        if len(url) > MAX_HTTP_URL_BYTES or len(url.encode("utf-8")) > MAX_HTTP_URL_BYTES:
            return "Shorten the URL to at most 16,384 UTF-8 bytes, including its query and fragment."
        parsed = urlsplit(url)
    except ValueError:
        return None
    if not url.startswith(("http://", "https://")):
        if url[:8].lower().startswith(("http://", "https://")):
            return "Use lowercase http:// or https:// at the start of the URL. Keep the rest of the address unchanged."
        return None
    if not parsed.hostname or "\x00" in url:
        return None
    if parsed.username is not None or parsed.password is not None:
        return "Remove the username or password from the URL; configure credentials separately."
    try:
        _ = parsed.port
    except ValueError:
        return "Use a numeric port from 0 to 65535, or omit the port."
    # urlsplit strips literal tabs; inspect the original before classifying the
    # parsed path or query. Fragments never participate in the wire target.
    address, _, query = url.partition("#")[0].partition("?")
    authority = address.partition("://")[2].partition("/")[0]
    if "\t" in authority:
        return None
    if not _wire_safe_http_target(address):
        return "Percent-encode spaces, controls and non-ASCII characters in the URL path."
    if "\t" in query:
        return "Replace the literal tab in the query string with %09."
    if not _maps_query(request) and not _wire_safe_http_target(url):
        return "Percent-encode spaces, controls and non-ASCII characters in the query string."
    return None


def _maps_query(request: dict) -> bool:
    return any(m["to"].startswith("/query/") for m in request.get("input_mapping", []))


def review_http_target(request: object) -> Tuple[Optional[str], str, Optional[SplitResult]]:
    """Return a fixed issue, or the wire host and parsed URL for subsequent checks.

    Call after structural DSL validation. Never resolve the host or credentials.
    The host is internal to review and must not be included in reports.
    """
    if not isinstance(request, dict):
        return "missing_request", "", None
    url = request.get("url")
    if url is None or (isinstance(url, str) and not url):
        return "missing_url", "", None
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > MAX_HTTP_URL_BYTES:
        return "invalid_url", "", None
    # A query mapping rebuilds the query, even if the optional input is absent.
    # The path stays literal and the fragment is not part of the wire target.
    maps_query = _maps_query(request)
    try:
        parsed = _validate_http_url(url)
        if not _wire_safe_http_target(url, parsed=parsed, include_query=not maps_query):
            return "invalid_url", "", None
        return None, _validated_http_request_host(url), parsed
    except ConnectorExecutionError:
        return "invalid_url", "", None


def http_review_document(workflow: dict, *, omitted_only=False) -> dict:
    """Allow the read-only profile to diagnose malformed request fields itself.

    Validate all other DSL fields and graph semantics normally. The report
    inspects the original binding. Publication always validates the original DSL.
    """
    if not isinstance(workflow, dict):
        return workflow
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return workflow
    checked = []
    for node in nodes:
        binding = node.get("connector") if isinstance(node, dict) else None
        if (isinstance(binding, dict) and node.get("type") == "tool_call"
                and binding.get("id") in ("http", "http_assert") and (not omitted_only or "request" not in binding)):
            request = binding.get("request")
            review = request if isinstance(request, dict) else {}
            malformed = [key for key, kind in (("url", str), ("method", str), ("headers", dict))
                         if key in review and not isinstance(review[key], kind)]
            if malformed or review is not request:
                review = {key: value for key, value in review.items() if key not in malformed}
                node = {**node, "connector": {**binding, "request": review}}
        checked.append(node)
    return {**workflow, "nodes": checked}
