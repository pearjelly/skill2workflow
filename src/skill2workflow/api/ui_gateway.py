"""Forward fixed browser resource paths to the configured service origin."""
import re
from contextlib import nullcontext
from http.cookiejar import CookieJar

import httpx

from ..adapters.http import DiscardCookies
from ..artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from ..service_routes import ENDPOINTS
from ..credentials import read_service_bearer_token
from ..webhooks import MAX_REQUEST_BODY_BYTES
from ..domain.requests import OPERATIONS
from ..domain.resources import DISCOVERY
from ..client.transport import MAX_SERVICE_ACTION_RESPONSE_BYTES, service_endpoint


_REFERENCE = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_FIELDS = {
    **dict.fromkeys(("workflow_id", "version", "from_version", "to_version", "schedule_id", "dispatch_id"), _REFERENCE),
    "run_id": r"run_[a-zA-Z0-9_-]{1,124}", "job_id": r"job_[0-9a-f]{32}",
    "waiting_sequence": r"(?:[1-9][0-9]{0,8}|1000000000)",
}

# Only these operations may receive the workspace gateway's service credential.
_WORKSPACE_OPERATIONS = (
    "health", "readiness", "run_detail", "run_event_stream", "run_approval", "run_vote", "job_detail",
    "run_page", "audit_event_list", "control_snapshot", "workflow_inventory", "recurring_schedule_list",
    "operational_readiness", "support_bundle", "workspace_access", "recurring_schedule_dispatch_page",
    "workflow_definition", "workflow_explanation", "workflow_diff", "run_resume", "run_cancel", "submit_resume",
    "record_dispatch_review", "submit_trigger", "workflow_preflight", "workflow_promotion", "workflow_deprecation",
    "workflow_release_preflight", "workflow_release_target_review", "workflow_release",
)
_ROUTES = tuple((name, ENDPOINTS[name].method, re.compile(ENDPOINTS[name].path.format_map(_FIELDS)))
                for name in _WORKSPACE_OPERATIONS)
_RESPONSE_LIMITS = {**{resource.operation: resource.byte_limit for resource in DISCOVERY},
                    **{name: contract.byte_limit for name, contract in OPERATIONS.items()},
                    "workflow_definition": MAX_WORKFLOW_ARTIFACT_BYTES}


def gateway_operation(method, path):
    return next((name for name, verb, pattern in _ROUTES if method == verb and pattern.fullmatch(path)), None)


def upstream_connections(enabled):
    """Own live connections for one workspace listener without a cookie session."""
    if not enabled:
        return nullcontext(None)
    return httpx.Client(trust_env=False, follow_redirects=False, timeout=30,
                        cookies=CookieJar(policy=DiscardCookies()),
                        limits=httpx.Limits(max_connections=None, max_keepalive_connections=32))


def admit_local_browser(handler):
    # Bind browser authority to this listener before attaching its service credential.
    port = handler.server.server_port
    authorities = {f"127.0.0.1:{port}", f"[::1]:{port}", f"localhost:{port}"}
    if port == 80:
        authorities |= {"127.0.0.1", "[::1]", "localhost"}
    hosts = handler.headers.get_all("Host", [])
    origins = handler.headers.get_all("Origin", [])
    if (len(hosts) != 1 or hosts[0].lower() not in authorities
            or (origins and origins != ["http://" + hosts[0]])
            or handler.headers.get("Sec-Fetch-Site", "") == "cross-site"):
        handler._write_json(403, {"error": "local browser origin required"})
        return False
    return True


def forward_resource(handler):
    """Return False for static files, offline authoring and unpublished routes."""
    path = handler.path
    resource = path.partition("?")[0]
    operation = gateway_operation(handler.command, resource)
    if operation is None:
        return False
    server = handler.server
    if server.live_service_url is None:
        handler._write_json(503, {"error": "live service is not configured"})
        return True

    if not admit_local_browser(handler):
        return True
    stream = operation == "run_event_stream"
    headers = {"Accept": "text/event-stream" if stream else "application/json",
               "Accept-Encoding": "identity"}
    cursor = handler.headers.get_all("Last-Event-ID", [])
    if cursor:
        if (not stream or len(cursor) != 1 or not re.fullmatch(r"0|[1-9][0-9]{0,9}", cursor[0])
                or int(cursor[0]) > 10**9):
            handler._write_json(400, {"error": "invalid event cursor"})
            return True
        headers["Last-Event-ID"] = cursor[0]
    lengths = handler.headers.get_all("Content-Length", [])
    if handler.headers.get("Transfer-Encoding") or len(lengths) > 1:
        handler._write_json(400, {"error": "invalid request framing"})
        return True
    content = None
    if handler.command == "POST":
        if (handler.headers.get_content_type() != "application/json" or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,9}", lengths[0])):
            handler._write_json(400, {"error": "expected a JSON request"})
            return True
        size = int(lengths[0])
        if size > MAX_REQUEST_BODY_BYTES:
            handler._write_json(413, {"error": "request body too large"})
            return True
        content = handler.rfile.read(size)
        if len(content) != size:
            handler._write_json(400, {"error": "incomplete request body"})
            return True
        headers["Content-Type"] = "application/json"
    elif lengths and lengths != ["0"]:
        handler._write_json(400, {"error": "unexpected request body"})
        return True
    committed = False
    try:
        if operation not in ("health", "readiness"):
            headers["Authorization"] = "Bearer " + read_service_bearer_token(server.live_auth_token_file)
        outgoing = list(headers.items())
        if operation == "submit_trigger":
            outgoing.extend(("Idempotency-Key", key) for key in handler.headers.get_all("Idempotency-Key", []))
        address = service_endpoint(server.live_service_url, path)
        with server.live_client.stream(handler.command, address, content=content, headers=outgoing) as upstream:
            if 300 <= upstream.status_code < 400:
                raise ValueError("unexpected upstream redirect")
            stream = stream and upstream.is_success
            expected = "text/event-stream" if stream else "application/json"
            if (upstream.headers.get("content-type", "").split(";")[0].strip().lower() != expected
                    or upstream.headers.get("content-encoding", "identity") != "identity"):
                raise ValueError("unexpected service response")
            if stream:
                handler.send_response(200)
                handler.send_header("Content-Type", expected)
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("X-Content-Type-Options", "nosniff")
                handler.send_header("Connection", "close")
                committed = True
                handler.end_headers()
                handler.close_connection = True
                for block in upstream.iter_raw():
                    handler.wfile.write(block)
                    handler.wfile.flush()
            else:
                limit = _RESPONSE_LIMITS.get(operation, MAX_SERVICE_ACTION_RESPONSE_BYTES)
                body = bytearray()
                for block in upstream.iter_raw():
                    if len(body) + len(block) > limit:
                        raise ValueError("oversized service response")
                    body.extend(block)
                metadata = {}
                location = upstream.headers.get("Location", "")
                if upstream.status_code == 202 and gateway_operation("GET", location) == "job_detail":
                    metadata["Location"] = location
                if upstream.headers.get("WWW-Authenticate") == "Bearer":
                    metadata["WWW-Authenticate"] = "Bearer"
                retry = upstream.headers.get("Retry-After", "")
                if re.fullmatch(r"[0-9]{1,10}", retry):
                    metadata["Retry-After"] = retry
                handler._write_json(upstream.status_code, bytes(body), content_type=expected, headers=metadata)
    except (httpx.HTTPError, OSError, ValueError):
        if not committed:
            handler._write_json(502, {"error": "service response unavailable"})
    return True
