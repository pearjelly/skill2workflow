"""Strict JSON-over-HTTP framing for authenticated clients and public readiness probes."""
import json
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.client import HTTPResponse
from typing import Dict
from urllib.parse import urlsplit, urlunsplit

from .._json_values import unique_json_object

MAX_SERVICE_ACTION_RESPONSE_BYTES = 64 * 1024
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class ServiceActionError(ValueError):
    """Raised when a remote service action cannot be completed safely."""

    def __init__(self, message: str = "service action unavailable", status_code: int = 0):
        super().__init__(message)
        self.status_code = int(status_code)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class _ServiceResponse(HTTPResponse):
    # IOBase.close can run after SIGINT interrupts HTTPResponse.__init__.
    fp = None


class _ServiceHTTPHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def __init__(self, scheme):
        # This single-request opener refuses redirects. Register both handlers to
        # displace urllib's defaults, but load the trust store only for HTTPS.
        if scheme == "https":
            urllib.request.HTTPSHandler.__init__(self)
        else:
            urllib.request.HTTPHandler.__init__(self)

    def do_open(self, connection_type, request, **options):
        def connect(host, **kwargs):
            connection = connection_type(host, **kwargs)
            connection.response_class = _ServiceResponse
            return connection

        return super().do_open(connect, request, **options)


def service_endpoint(service_url: str, path: str) -> str:
    """Build one path under an unambiguous service origin."""

    if not isinstance(path, str) or not path.startswith("/") or "#" in path:
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    path_parts = urlsplit(path)
    if path_parts.scheme or path_parts.netloc or not path_parts.path.startswith("/"):
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    try:
        parsed = urlsplit(str(service_url))
        port = parsed.port
    except ValueError as error:
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or (parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS)
    ):
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    netloc = parsed.hostname
    if parsed.scheme == "http" and netloc == "localhost":
        # The loopback-only HTTP exception must not depend on name resolution.
        netloc = "127.0.0.1"
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme, netloc, path_parts.path, path_parts.query, ""))


@contextmanager
def open_response(endpoint, *, method, timeout, body=None, token=None):
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
    request = urllib.request.Request(endpoint, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, _ServiceHTTPHandler(request.type))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        yield response


def _safe_json_response_headers(
    response,
    *,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
) -> bool:
    declared_lengths = response.headers.get_all("Content-Length", [])
    if len(declared_lengths) > 1:
        return False
    transfer_encodings = response.headers.get_all("Transfer-Encoding", [])
    if transfer_encodings and (
        declared_lengths or len(transfer_encodings) != 1 or transfer_encodings[0].strip().lower() != "chunked"
    ):
        return False
    if declared_lengths:
        try:
            declared_length = int(declared_lengths[0])
        except (TypeError, ValueError):
            return False
        if declared_length < 0 or declared_length > max_response_bytes:
            return False
    return (
        response.headers.get_content_type() == "application/json"
        and not response.headers.get("Content-Encoding", "")
        and "no-store" in response.headers.get("Cache-Control", "").lower()
    )


def _decode_response(
    response,
    *,
    max_response_bytes: int = MAX_SERVICE_ACTION_RESPONSE_BYTES,
    reject_duplicate_keys: bool = False,
) -> Dict[str, object]:
    if not _safe_json_response_headers(response, max_response_bytes=max_response_bytes):
        raise ServiceActionError(status_code=int(response.status))
    body = response.read(max_response_bytes + 1)
    if len(body) > max_response_bytes:
        raise ServiceActionError()
    declared = response.headers.get("Content-Length")
    if declared is not None and len(body) != int(declared):
        raise ServiceActionError()
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=unique_json_object if reject_duplicate_keys else None,
        )
    except (ValueError, RecursionError) as error:
        raise ServiceActionError() from error
    if not isinstance(payload, dict):
        raise ServiceActionError()
    return payload
