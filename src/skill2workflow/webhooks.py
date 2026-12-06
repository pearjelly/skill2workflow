"""Local webhook adapter for published workflow triggers."""

from __future__ import annotations

import json
import socket
import socketserver
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Dict
from urllib.parse import unquote, urlsplit

from .triggers import TriggerIdempotencyError
from .triggers import normalize_trigger_input
from ._json_values import request_json_object


MAX_REQUEST_BODY_BYTES = 1024 * 1024
REQUEST_SOCKET_TIMEOUT_SECONDS = 5.0
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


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

    if str(host).lower() not in _LOOPBACK_HOSTS:
        raise ValueError("local webhook server must bind to a loopback host")
    if str(host).lower() == "localhost":
        host = "127.0.0.1"

    class LocalWebhookServer(HTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server_class = LocalWebhookServer
    if host == "::1":
        class IPv6WebhookServer(LocalWebhookServer):
            address_family = socket.AF_INET6

        server_class = IPv6WebhookServer
    handler = _handler_for(control_plane)
    server = server_class((host, int(port)), handler)
    try:
        if ready_callback:
            ready_callback(server)
        if once:
            server.handle_request()
        else:
            server.serve_forever()
    finally:
        server.server_close()


def _handler_for(control_plane):
    class LocalWebhookRequestHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(REQUEST_SOCKET_TIMEOUT_SECONDS)

        def do_POST(self):
            self._handle_webhook()

        def do_GET(self):
            self._handle_webhook()

        def do_PUT(self):
            self._handle_webhook()

        def do_DELETE(self):
            self._handle_webhook()

        def _handle_webhook(self):
            try:
                body = read_request_body(self)
                payload = handle_webhook_request(control_plane, self.command, self.path, body)
                self._send_json(200, payload)
            except WebhookError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except TriggerIdempotencyError as error:
                self._send_json(error.status_code, {"error": str(error)})
            except ValueError as error:
                self._send_json(400, {"error": str(error)})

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


def _content_length(handler: BaseHTTPRequestHandler) -> int:
    if handler.headers.get("Transfer-Encoding"):
        raise WebhookError("transfer encoding is not supported", status_code=400)
    content_lengths = handler.headers.get_all("Content-Length", [])
    if len(content_lengths) > 1:
        raise WebhookError("multiple content lengths are not supported", status_code=400)
    raw_value = content_lengths[0] if content_lengths else "0"
    try:
        value = int(raw_value)
    except ValueError:
        raise WebhookError(
            "content length must be a non-negative integer",
            status_code=400,
        ) from None
    if value < 0:
        raise WebhookError(
            "content length must be a non-negative integer",
            status_code=400,
        )
    if value > MAX_REQUEST_BODY_BYTES:
        raise WebhookError(
            f"request body exceeds {MAX_REQUEST_BODY_BYTES} bytes",
            status_code=413,
        )
    return value


def read_request_body(handler: BaseHTTPRequestHandler) -> bytes:
    """Read one complete bounded body and classify stalls or early EOFs."""

    try:
        content_length = _content_length(handler)
        body = bytearray()
        while len(body) < content_length:
            chunk = handler.rfile.read(content_length - len(body))
            if not chunk:
                raise WebhookError("request body incomplete", status_code=400)
            body.extend(chunk)
        return bytes(body)
    except socket.timeout as error:
        raise WebhookError("request timed out", status_code=408) from error
