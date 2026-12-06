"""Serve the bundled workspace from a loopback-only listener."""
from __future__ import annotations

import hashlib
import mimetypes
import json
import os
import sysconfig
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from ._loopback import local_listener, loopback_host
from .example_skills import EXAMPLE_WORKFLOW_NAMES
from .api.authoring import AUTHORING_ROUTES, AuthoringRoutes
from .security.safe_io import read_stable_regular_file
from .service import read_service_bearer_token
from .client.operations import service_endpoint

_DATA_ROOT = Path("share") / "skill2workflow"
# Keep this inventory equal to the release's public UI set, not CLI-only data.
UI_STATIC_FILES = frozenset({
    "web/assets/workspace.js", "web/assets/vendor.js", "web/assets/workspace.css", "web/assets/licenses.md",
    "web/control.html", "web/editor-json.js", "web/index.html",
    "examples/control-plane-snapshot.json",
    *(f"examples/workflows/{name}.{kind}.json" for name in EXAMPLE_WORKFLOW_NAMES
      for kind in ("workflow", "litegraph")),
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
            and (web_root / "assets" / "vendor.js").is_file()
            and (web_root / "assets" / "workspace.css").is_file()
            and (examples_root / "control-plane-snapshot.json").is_file()
            and (examples_root / "workflows").is_dir()
        ):
            return candidate
        if (candidate / "web" / "src" / "workspace.tsx").is_file():
            raise ValueError("Workspace assets are missing; run python scripts/workspace_assets.py in the checkout")
    raise ValueError(
        "skill2workflow UI assets are unavailable; install the complete package "
        "or run from a source checkout"
    )


def _read_ui_asset(root: Path | None, relative: str) -> bytes:
    """Read only one declared regular asset through no-follow descriptors."""

    if relative not in UI_STATIC_FILES or not getattr(os, "O_NOFOLLOW", 0):
        raise ValueError("UI asset unavailable")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_flags = flags | os.O_DIRECTORY
    descriptors = []
    try:
        descriptors.append(os.open(root or find_ui_root(), directory_flags))
        parts = relative.split("/")
        for part in parts[:-1]:
            descriptors.append(os.open(part, directory_flags, dir_fd=descriptors[-1]))
        return read_stable_regular_file(Path(parts[-1]), label="UI asset", max_bytes=_MAX_UI_ASSET_BYTES,
                                        oversized_message="UI asset unavailable", dir_fd=descriptors[-1],
                                        owner_only=False)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _response(status, body=b"", content_type=None, headers=None):
    metadata = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **(headers or {})}
    if content_type:
        metadata["Content-Type"] = content_type
    if status != 304:
        metadata["Content-Length"] = str(len(body))
    return status, body, metadata


def workspace_asset(target, validator=None, root=None):
    """Return the same public representation for the ASGI service and loopback listener."""
    try:
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/"):
            raise ValueError("UI asset unavailable")
        if parsed.path in {"/", "/web"}:
            return _response(307, headers={"Location": "/web/"})
        relative = "web/index.html" if parsed.path == "/web/" else parsed.path[1:]
        data = _read_ui_asset(root, relative)
    except (OSError, ValueError, TypeError, NotImplementedError, AttributeError):
        return _response(404, b'{"error":"UI asset is not available"}', "application/json; charset=utf-8")
    headers = {}
    if relative == "web/assets/vendor.js":
        headers = {"ETag": '"' + hashlib.sha256(data).hexdigest() + '"', "Cache-Control": "public, no-cache"}
        if validator == headers["ETag"]:
            return _response(304, headers=headers)
    elif relative == "web/index.html":
        headers["X-Skill2workflow-Editor-Helpers"] = "local-v1"
    return _response(200, data, mimetypes.guess_type(relative)[0] or "application/octet-stream", headers)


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

    from .api.ui_gateway import forward_resource, upstream_connections

    host = loopback_host(host, "UI server")
    if (service_url is None) != (auth_token_file is None):
        raise ValueError("live UI mode requires both --service-url and --auth-token-file")
    if service_url is not None:
        service_endpoint(service_url, "/api/v1/control-snapshot")
        read_service_bearer_token(Path(auth_token_file))
    root = find_ui_root()

    class QuietHandler(AuthoringRoutes, BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_HEAD(self):
            self._reply(*workspace_asset(self.path, self.headers.get("If-None-Match"), root))

        def do_GET(self):
            if not self._dispatch_resource():
                self.do_HEAD()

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

        def _write_json(self, status, payload, *, content_type="application/json", headers=None):
            body = json.dumps(payload, separators=(",", ":")).encode() if isinstance(payload, dict) else bytes(payload)
            self._reply(*_response(status, body, content_type + "; charset=utf-8", headers))

        def _reply(self, status, body, headers):
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    with upstream_connections(service_url is not None) as live_client, local_listener(
            host, port, QuietHandler, threaded=not once) as server:
        server.live_client = live_client
        server.live_service_url = service_url
        server.live_auth_token_file = Path(auth_token_file) if auth_token_file else None
        if ready_callback:
            ready_callback(server)
        elif int(port) == 0:
            address = "[::1]" if host == "::1" else "127.0.0.1"
            print(f"http://{address}:{server.server_port}/web/", flush=True)
        if once:
            server.handle_request()
        else:
            server.serve_forever()
