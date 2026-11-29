"""Static target review shared by execution notes and HTTP preflight."""

from typing import Optional, Tuple

from .connectors import (
    ConnectorExecutionError, MAX_HTTP_URL_BYTES, _validate_http_request_metadata,
    _validated_http_request_host,
)
from .http_assertions import _request_target_is_wire_safe


def review_http_target(request: object) -> Tuple[Optional[str], str]:
    """Return a fixed issue or the host for subsequent local header checks.

    Call after structural DSL validation. Never resolve the host or credentials.
    The host is internal to review and must not be included in reports.
    """
    if not isinstance(request, dict):
        return "missing_request", ""
    url = request.get("url")
    if url is None or (isinstance(url, str) and not url):
        return "missing_url", ""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > MAX_HTTP_URL_BYTES:
        return "invalid_url", ""
    # A query mapping rebuilds the query, even if the optional input is absent.
    # The path stays literal and the fragment is not part of the wire target.
    maps_query = any(m["to"].startswith("/query/") for m in request.get("input_mapping", []))
    try:
        _validate_http_request_metadata(url, "GET", {})
        if not _request_target_is_wire_safe(url, include_query=not maps_query):
            return "invalid_url", ""
        return None, _validated_http_request_host(url)
    except ConnectorExecutionError:
        return "invalid_url", ""
