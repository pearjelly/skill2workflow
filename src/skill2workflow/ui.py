"""Serve the bundled workspace from a loopback-only listener."""
from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import socketserver
import sysconfig
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from .api.authoring import AUTHORING_ROUTES, AuthoringRoutes
from .security.safe_io import read_stable_regular_file
from .service import read_service_bearer_token
from .client.operations import service_endpoint

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_DATA_ROOT = Path("share") / "skill2workflow"
# Keep this inventory equal to the release's public UI set, not CLI-only data.
UI_STATIC_FILES = frozenset({
    "web/assets/workspace.js", "web/assets/vendor.js", "web/assets/workspace.css", "web/assets/licenses.md",
    "web/control.html", "web/editor-json.js", "web/index.html",
    "examples/control-plane-snapshot.json",
    "examples/workflows/approval-flow.litegraph.json",
    "examples/workflows/approval-flow.workflow.json",
    "examples/workflows/customer-service-escalation.litegraph.json",
    "examples/workflows/customer-service-escalation.workflow.json",
    "examples/workflows/http-connector.litegraph.json",
    "examples/workflows/http-connector.workflow.json",
    "examples/workflows/http-action-flow.litegraph.json",
    "examples/workflows/http-action-flow.workflow.json",
    "examples/workflows/http-operation-retry.litegraph.json",
    "examples/workflows/http-operation-retry.workflow.json",
    "examples/workflows/operations-analysis.litegraph.json",
    "examples/workflows/operations-analysis.workflow.json",
    "examples/workflows/risk-review.litegraph.json",
    "examples/workflows/risk-review.workflow.json",
    "examples/workflows/risk-routing.litegraph.json",
    "examples/workflows/risk-routing.workflow.json",
    "examples/workflows/sales-follow-up.litegraph.json",
    "examples/workflows/sales-follow-up.workflow.json",
    "examples/workflows/two-stage-http.litegraph.json",
    "examples/workflows/two-stage-http.workflow.json",
})
_MAX_UI_ASSET_BYTES = 8 * 1024 * 1024


def find_ui_root() -> Path:
    """Return the repository or installed data root containing the UI assets."""

    candidates = [
        Path(__file__).resolve().parents[2],
        Path(sysconfig.get_path("data")) / _DATA_ROOT,
    ]
    seen = set()
    for candidate in candidates:
        candidate = candidate.resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        web_root = candidate / "web"
        examples_root = candidate / "examples"
        if (
            web_root.is_dir()
            and (web_root / "index.html").is_file()
            and (web_root / "assets" / "workspace.js").is_file()
            and (web_root / "assets" / "workspace.css").is_file()
            and (examples_root / "control-plane-snapshot.json").is_file()
            and (examples_root / "workflows").is_dir()
        ):
            return candidate
    raise ValueError(
        "skill2workflow UI assets are unavailable; install the complete package "
        "or run from a source checkout"
    )


def static_cache_headers(relative: str, data: bytes) -> dict[str, str]:
    if relative == "web/assets/vendor.js":
        return {"Cache-Control": "public, no-cache", "ETag": '"' + hashlib.sha256(data).hexdigest() + '"'}
    return {"Cache-Control": "no-store"}


def _read_ui_asset(root: Path, relative: str) -> bytes:
    """Read only one declared regular asset through no-follow descriptors."""

    if relative not in UI_STATIC_FILES or not getattr(os, "O_NOFOLLOW", 0):
        raise ValueError("UI asset unavailable")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_flags = flags | os.O_DIRECTORY
    descriptors = []
    try:
        descriptors.append(os.open(root, directory_flags))
        parts = relative.split("/")
        for part in parts[:-1]:
            descriptors.append(os.open(part, directory_flags, dir_fd=descriptors[-1]))
        return read_stable_regular_file(Path(parts[-1]), label="UI asset", max_bytes=_MAX_UI_ASSET_BYTES,
                                        oversized_message="UI asset unavailable", dir_fd=descriptors[-1],
                                        owner_only=False)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def serve_ui(
    host: str = "127.0.0.1",
    port: int = 4173,
    *,
    once: bool = False,
    ready_callback: Optional[Callable[[ThreadingHTTPServer], None]] = None,
    service_url: Optional[str] = None,
    auth_token_file: Optional[Path] = None,
) -> None:
    """Serve the UI, optionally adding fixed authenticated live routes.

    Static mode never accesses runtime state. Live mode is opt-in and keeps the
    Bearer token server-side: the browser can request only the fixed documented
    snapshot, diagnostics, and confirmation-protected operator-action paths,
    while the UI process reads the owner-only token file per request.
    """

    from .api.ui_gateway import forward_resource

    if str(host).lower() not in _LOOPBACK_HOSTS:
        raise ValueError("UI server must bind to a loopback host")
    if str(host).lower() == "localhost":
        host = "127.0.0.1"
    if (service_url is None) != (auth_token_file is None):
        raise ValueError("live UI mode requires both --service-url and --auth-token-file")
    if service_url is not None:
        service_endpoint(service_url, "/api/v1/control-snapshot")
        read_service_bearer_token(Path(auth_token_file))
    root = find_ui_root()

    class QuietHandler(AuthoringRoutes, SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def send_head(self):
            # Both static GET and inherited HEAD enter this exact admission path.
            try:
                parsed = urlsplit(self.path)
                if parsed.scheme or parsed.netloc or parsed.fragment:
                    raise ValueError("UI asset unavailable")
                path = parsed.path
                if path in {"/", "/web"}:
                    self.send_response(307)
                    self.send_header("Location", "/web/")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    return None
                if path == "/web/":
                    path = "/web/index.html"
                relative = path[1:] if path.startswith("/") else ""
                body = _read_ui_asset(root, relative)
            except (OSError, ValueError, TypeError, NotImplementedError, AttributeError):
                self._write_json(404, {"error": "UI asset is not available"})
                return None
            cache = static_cache_headers(relative, body)
            unchanged = "ETag" in cache and self.headers.get("If-None-Match") == cache["ETag"]
            self.send_response(304 if unchanged else 200)
            for key, value in cache.items():
                self.send_header(key, value)
            if unchanged:
                self.end_headers()
                return None
            self.send_header("Content-Type", self.guess_type(relative))
            if relative == "web/index.html":
                self.send_header("X-Skill2workflow-Editor-Helpers", "local-v1")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return io.BytesIO(body)

        def do_GET(self):
            if not self._dispatch_resource():
                super().do_GET()

        def do_POST(self):
            if not self._dispatch_resource():
                self.send_error(404)

        def _dispatch_resource(self):
            if forward_resource(self):
                return True
            if self.command == "POST" and self.path in AUTHORING_ROUTES:
                getattr(self, AUTHORING_ROUTES[self.path])()
                return True
            if self.path.startswith("/api/"):
                self._write_json(404, {"error": "workspace resource unavailable"})
                return True
            return False

        def _write_json(
            self,
            status,
            payload,
            *,
            content_type="application/json",
            headers=None,
        ):
            if isinstance(payload, dict):
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            else:
                body = bytes(payload)
            self.send_response(int(status))
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

    class NoReverseDns:
        def server_bind(self):
            # HTTPServer normally resolves the bound address back to a name;
            # the UI does not need that lookup to serve loopback requests.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    class SingleUiServer(NoReverseDns, HTTPServer):
        pass

    class ThreadedUiServer(NoReverseDns, ThreadingHTTPServer):
        pass

    handler = partial(QuietHandler, directory=str(root))
    server_class = SingleUiServer if once else ThreadedUiServer
    if host == "::1":
        class IPv6UiServer(server_class):
            address_family = socket.AF_INET6

        server_class = IPv6UiServer
    server = server_class((host, int(port)), handler)
    server.live_service_url = service_url
    server.live_auth_token_file = Path(auth_token_file) if auth_token_file else None
    try:
        if ready_callback:
            ready_callback(server)
        elif int(port) == 0:
            address = "[::1]" if host == "::1" else "127.0.0.1"
            print(f"http://{address}:{server.server_port}/web/", flush=True)
        if once:
            server.handle_request()
        else:
            server.serve_forever()
    finally:
        server.server_close()
