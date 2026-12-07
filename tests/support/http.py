"""Loopback peers for checking the SDK's actual HTTP wire contract."""
from concurrent.futures import Future
from contextlib import closing, contextmanager, ExitStack
from http.client import HTTPConnection
from functools import partial
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import urllib.error
import urllib.request

from tests.http_fixtures import HTTPServer
from scripts.smoke_http_fixture import LoopbackPeer


GATEWAY_TOKEN = "ui-test-token-012345678901234567890123456789"


class LoopbackServer(LoopbackPeer):
    """Run an owned HTTP fixture until the caller has inspected every request."""
    def __init__(self, handler, **attributes):
        self.requests = []
        super().__init__(handler, **{"requests": self.requests, **attributes})


@contextmanager
def recorded_action_posts(*, status=200):
    """Record each real action in order and return its empty success response."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.server.requests.append((self.path, json.loads(body)))
            response = b"" if status == 204 else b"{}"
            self.send_response(status)
            if response:
                self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_):
            pass

    with LoopbackServer(Handler) as peer:
        yield peer.url(), peer.requests


class BlockingConnectorPeer(LoopbackServer):
    """Hold a real GET or POST until the test releases the in-flight connector request."""
    def __init__(self, response=b'{"ok":true}', *, threaded=False, method="GET",
                 hold_seconds=8, reply_on_timeout=False, raw_response=False):
        self.entered, self.release = Event(), Event()
        handler = {"GET": _BlockedGET, "POST": _BlockedPOST}[method]
        super().__init__(handler, entered=self.entered, release=self.release, response=response, threaded=threaded,
                         hold_seconds=hold_seconds, reply_on_timeout=reply_on_timeout, raw_response=raw_response)

    def close(self):
        self.release.set()
        super().close()


class _BlockedRequest(BaseHTTPRequestHandler):
    def wait_for_release(self):
        self.server.requests.append(self.path)
        self.server.entered.set()
        if not self.server.release.wait(self.server.hold_seconds) and not self.server.reply_on_timeout:
            return
        data = self.server.response
        try:
            if self.server.raw_response:
                self.close_connection = True
                self.connection.sendall(data)
                return
            self.send_response(200)
            if data is not None:
                self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if data is not None:
                self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError):
            # The connector may already have closed on cancellation.
            pass

    def log_message(self, *_):
        pass


class _BlockedGET(_BlockedRequest):
    do_GET = _BlockedRequest.wait_for_release


class _BlockedPOST(_BlockedRequest):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.wait_for_release()


class ConnectorPeer(LoopbackServer):
    """Record real connector requests and optionally fail the first attempt."""
    def __init__(self, path="/connector", *, methods=("POST",), fail_first=False):
        super().__init__(ConnectorHandler, methods=methods, fail_first=fail_first)
        self.endpoint = self.url(path)


class ConnectorHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.command not in self.server.methods:
            self.send_error(405)
            return
        payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                     "body": json.loads(payload) if payload else None})
        self.reply()

    def reply(self):
        failed = self.server.fail_first and len(self.server.requests) == 1
        send_json(self, 503 if failed else 200, {"error": "temporary"} if failed else {"ok": True})

    do_GET = do_POST

    def log_message(self, *_):
        pass


class MalformedStatusHandler(ConnectorHandler):
    """Send the fixture's invalid status line, optionally recovering on the second real request."""
    def reply(self):
        if self.server.recover and len(self.server.requests) > 1:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
        else:
            self.connection.sendall(b"private-provider-canary\r\n\r\n")
            self.close_connection = True


class JSONPeer(BaseHTTPRequestHandler):
    def __init__(self, *args, method, payload, status, observed, raw_body, fields, headers):
        self.method, self.payload, self.status = method, payload, status
        self.observed, self.raw_body, self.fields = observed, raw_body, fields
        self.extra_headers = headers
        super().__init__(*args)

    def dispatch(self):
        if self.command != self.method:
            self.send_error(405)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.observed is not None:
            entry = {"method": self.command, "path": self.path, "authorization": self.headers.get("Authorization"),
                     "content_length": self.headers.get("Content-Length"), "body": body if self.raw_body or not body else json.loads(body)}
            entry = {key: entry[key] for key in self.fields}
            if isinstance(self.observed, list):
                self.observed.append(entry)
            else:
                self.observed.update(entry)
        value = self.payload(self.path) if callable(self.payload) else self.payload
        if value is None:
            self.send_error(404)
        else:
            send_json(self, self.status, value, headers=self.extra_headers)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = dispatch

    def log_message(self, *_):
        pass


def json_peer(method, payload, *, status=200, observed=None, raw_body=False, fields=("path", "authorization"), headers=None):
    return partial(JSONPeer, method=method, payload=payload, status=status, observed=observed,
                   raw_body=raw_body, fields=fields, headers=headers)


def send_json(handler, status, value, *, headers=None):
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    handler.send_response(status)
    outgoing = {"Content-Type": "application/json", "Cache-Control": "no-store", "Content-Length": str(len(data))}
    outgoing.update(headers or {})
    for name, value in outgoing.items():
        if value is not None:
            handler.send_header(name, value)
    handler.end_headers()
    try:
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError):
        # Bounded clients may reject Content-Length before reading the body.
        pass


@contextmanager
def bearer_file(token):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "token"
        path.write_text(token, encoding="utf-8")
        path.chmod(0o600)
        yield path


@contextmanager
def authenticated_peer(handler, token, *next_handlers):
    """Serve each expected request on the same loopback port in protocol order."""
    with bearer_file(token) as path, request_peer(handler, *next_handlers) as url:
        yield url, path


@contextmanager
def asserted_exchanges(case, token, *exchanges):
    """Verify the full ordered request transcript recorded by a loopback peer."""
    observed, expected, handlers = [], [], []
    for method, path, body, response in exchanges:
        entry = {"method": method, "path": path, "authorization": f"Bearer {token}", "body": body}
        if method == "GET":
            entry["content_length"] = None
        expected.append(entry)
        handlers.append(json_peer(method, response, observed=observed, raw_body=isinstance(body, bytes),
                                  fields=tuple(entry)))
    with authenticated_peer(handlers[0], token, *handlers[1:]) as remote:
        yield remote
    case.assertEqual(observed, expected)


@contextmanager
def request_peer(handler, *next_handlers):
    """Serve a fixed sequence of real HTTP requests on one loopback port."""
    handlers = (handler, *next_handlers)
    following = iter(handlers)

    def dispatch(*args):
        next(following)(*args)

    with HTTPServer(("127.0.0.1", 0), dispatch) as server:
        server.timeout = 2

        def serve():
            for _ in handlers:
                server.handle_request()

        thread = Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            thread.join(2 * len(handlers) + 1)
            if thread.is_alive():
                raise TimeoutError("loopback peer did not finish its requests")


@contextmanager
def serving_listener(serve, *, once=True, timeout=3, join_timeout=None, accept_timeout=None, **options):
    """Run a public port-zero listener, propagate worker errors and check that it exits."""
    bound = Future()
    errors = []

    def ready(server):
        if accept_timeout is not None:
            server.timeout = accept_timeout
        bound.set_result(server)

    def run():
        try:
            serve(port=0, once=once, ready_callback=ready, **options)
        except BaseException as error:
            if not bound.done():
                bound.set_exception(error)
            else:
                errors.append(error)

    worker = Thread(target=run, daemon=True)
    worker.start()
    try:
        server = bound.result(timeout)
        try:
            yield server
        finally:
            if not once and worker.is_alive():
                server.shutdown()
    finally:
        worker.join(timeout if join_timeout is None else join_timeout)
        if worker.is_alive():
            raise TimeoutError(f"{serve.__name__} did not stop")
        if errors:
            raise errors[0]


@contextmanager
def workspace_gateway(peer=None, *, service_url=None, token_file=None, once=True):
    """Serve browser requests against an owned upstream, closing both on exit."""
    from skill2workflow.ui import serve_ui

    with ExitStack() as stack:
        if peer is not None:
            upstream = stack.enter_context(LoopbackServer(peer))
            service_url = upstream.url()
        options = {}
        if service_url is not None and token_file is None:
            token_file = Path(stack.enter_context(TemporaryDirectory())) / "ingress.token"
            token_file.write_text(GATEWAY_TOKEN + "\n", encoding="utf-8")
            token_file.chmod(0o600)
        if service_url is not None:
            options = {"service_url": service_url, "auth_token_file": token_file}

        with serving_listener(serve_ui, once=once, accept_timeout=3, join_timeout=4, **options) as server:
            yield server.server_port


def workspace_request(port, method, path, *, body=None, headers=None):
    """Read a complete browser response, preserving explicitly repeated headers."""
    with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as connection:
        if isinstance(headers, list):
            connection.putrequest(method, path)
            for name, value in headers:
                connection.putheader(name, value)
            connection.endheaders(body)
        else:
            connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.headers), response.read()

def get_raw(url, token=None, *, method="GET", body=None):
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        response = urllib.request.urlopen(request, timeout=2)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.headers.get("Content-Type", ""), response.read().decode("utf-8")


def request_json(method, url, payload=None, token=None, *, raw_request=False, body=b""):
    if not raw_request:
        body = None if method == "GET" else json.dumps(payload).encode("utf-8")
    status, _, text = get_raw(url, token, method=method, body=body)
    return status, json.loads(text)


def recv_http_response(connection):
    """Read one complete Content-Length framed response from a raw socket."""

    response = bytearray()
    expected_body_bytes = None
    while True:
        chunk = connection.recv(4096)
        if not chunk:
            break
        response.extend(chunk)
        header_end = response.find(b"\r\n\r\n")
        if header_end < 0:
            continue
        if expected_body_bytes is None:
            headers = response[:header_end].lower().split(b"\r\n")
            for header in headers:
                if header.startswith(b"content-length:"):
                    expected_body_bytes = int(header.split(b":", 1)[1].strip())
                    break
        if expected_body_bytes is not None:
            body_start = header_end + 4
            if len(response) - body_start >= expected_body_bytes:
                break
    return bytes(response)

