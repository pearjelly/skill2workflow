"""Local webhook adapter for published workflow triggers."""

from __future__ import annotations

import json
import socket
from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Dict
from urllib.parse import unquote, urlsplit

from ._loopback import local_listener, loopback_host
from .triggers import TriggerIdempotencyError
from .triggers import normalize_trigger_input
from ._json_values import request_json_object


MAX_REQUEST_BODY_BYTES = 1024 * 1024
REQUEST_SOCKET_TIMEOUT_SECONDS = 5.0


class WebhookError(Exception):
    """Raised when a local webhook request cannot be accepted."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def parse_webhook_request(method: str, path: str, body: bytes) -> Dict[str, object]:
    """Translate a local webhook HTTP request into a trigger request."""
    from pydantic import ValidationError
    from .domain.api import Trigger

    if str(method).upper() != "POST":
        raise WebhookError("webhook requests must use POST", status_code=405)

    workflow_id, version = _parse_webhook_path(path)
    payload = _parse_json_body(body)
    trigger_input = payload.get("input", {})
    if trigger_input is None:
        trigger_input = {}
    try:
        trigger_input = normalize_trigger_input(trigger_input, "webhook input")
        request = Trigger.model_validate(payload)
    except ValidationError:
        raise WebhookError("invalid webhook request fields") from None
    except ValueError as error:
        raise WebhookError(str(error), status_code=400) from error

    return {
        "workflow_id": workflow_id,
        "version": version,
        "source": request.source or "local-webhook",
        "idempotency_key": request.idempotency_key or "",
        "input": trigger_input,
    }


def handle_webhook_request(control_plane, method: str, path: str, body: bytes) -> Dict[str, object]:
    """Trigger a published workflow through the control-plane boundary."""

    return control_plane.trigger_workflow(parse_webhook_request(method, path, body))


def serve_webhook_requests(
    host: str,
    port: int,
    control_plane,
    once: bool = False,
    ready_callback: Callable[[HTTPServer], None] = None,
) -> None:
    """Serve local webhook requests with the Python standard library."""

    host = loopback_host(host, "local webhook server")
    with local_listener(host, port, _handler_for(control_plane)) as server:
        if ready_callback:
            ready_callback(server)
        if once:
            server.handle_request()
        else:
            server.serve_forever()


def respond_to_webhook(handler, control_plane, dispatch, read_body):
    """Serve the same webhook status and document on both HTTP listeners."""
    try:
        reply = dispatch(control_plane, handler.command, handler.path, read_body(handler))
        return handler._send_json(200, reply)
    except (WebhookError, TriggerIdempotencyError) as error:
        return handler._send_json(error.status_code, {"error": str(error)})
    except ValueError as error:
        return handler._send_json(400, {"error": str(error)})


def _handler_for(control_plane):
    class LocalWebhookRequestHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(REQUEST_SOCKET_TIMEOUT_SECONDS)

        def do_POST(self):
            respond_to_webhook(self, control_plane, handle_webhook_request, read_request_body)

        do_GET = do_PUT = do_DELETE = do_POST

        def _send_json(self, status_code: int, payload: Dict[str, object]) -> None:
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()

        def log_message(self, format, *args):
            return

    return LocalWebhookRequestHandler


def _parse_webhook_path(path: str):
    parsed = urlsplit(str(path))
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    if len(parts) != 3 or parts[0] != "webhooks" or not parts[1] or not parts[2]:
        raise WebhookError("webhook path must be /webhooks/<workflow_id>/<version>", status_code=404)
    return parts[1], parts[2]


def _parse_json_body(body: bytes) -> Dict[str, object]:
    if not body:
        return {}
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=request_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise WebhookError("webhook body must be valid JSON", status_code=400) from None
    if not isinstance(payload, dict):
        raise WebhookError("webhook body must be a JSON object", status_code=400)
    return payload


class BoundedBody:
    """Keep the first immutable chunk and collect further bytes only within the declared length."""

    def __init__(self, size):
        self.remaining = size
        self.first = b""
        self.stream = None

    def append(self, chunk):
        if len(chunk) > self.remaining:
            raise WebhookError("request body exceeds declared length")
        self.remaining -= len(chunk)
        if not self.first:
            self.first = bytes(chunk)
        elif chunk:
            if self.stream is None:
                self.stream = BytesIO(self.first)
                self.stream.seek(0, 2)
            self.stream.write(chunk)

    def value(self, *, complete=True):
        if complete and self.remaining:
            raise WebhookError("request body incomplete")
        return self.stream.getvalue() if self.stream is not None else self.first


def _content_length(handler: BaseHTTPRequestHandler, *, required=False, limit=None) -> int:
    if handler.headers.get("Transfer-Encoding"):
        raise WebhookError("transfer encoding is not supported")
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) > 1:
        raise WebhookError("multiple content lengths are not supported")
    if required and not lengths:
        raise WebhookError("content length is required")
    try:
        size = int(lengths[0]) if lengths else 0
        if size < 0:
            raise ValueError
    except ValueError:
        raise WebhookError("content length must be a non-negative integer") from None
    limit = MAX_REQUEST_BODY_BYTES if limit is None else limit
    if size > limit:
        raise WebhookError(f"request body exceeds {limit} bytes", 413)
    return size


def read_request_body(handler: BaseHTTPRequestHandler) -> bytes:
    """Read one complete bounded body and classify stalls or early EOFs."""
    try:
        body = BoundedBody(_content_length(handler))
        while body.remaining and (chunk := handler.rfile.read(body.remaining)):
            body.append(chunk)
        return body.value()
    except socket.timeout as error:
        raise WebhookError("request timed out", status_code=408) from error
