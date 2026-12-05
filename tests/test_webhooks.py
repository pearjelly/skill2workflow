import io
import http.client
import json
import socket
import threading
import urllib.error
import urllib.request
from email.message import Message
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from tests.http_fixtures import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.webhooks import (
    MAX_REQUEST_BODY_BYTES,
    WebhookError,
    handle_webhook_request,
    read_request_body,
    parse_webhook_request,
    serve_webhook_requests,
    _content_length,
)


class WebhookTests(TestCase):
    def test_unencodable_webhook_input_is_rejected_before_control_plane(self):
        for value in ({'payload': 'private-value-canary\ud800'}, {'private-key-canary\ud800': 'value'}):
            control = SimpleNamespace(trigger_workflow=Mock())
            with self.subTest(kind=list(value.keys())[0][:7]):
                body = json.dumps({'input': value}).encode('utf-8')
                with self.assertRaises(WebhookError) as error:
                    handle_webhook_request(control, 'POST', '/webhooks/workflow_demo/0.1.0', body)
                self.assertEqual(error.exception.status_code, 400)
                self.assertEqual(str(error.exception), 'webhook input must be valid UTF-8')
                self.assertNotIn('private-', str(error.exception))
                control.trigger_workflow.assert_not_called()

    def test_localhost_binds_numeric_loopback_without_name_resolution(self):
        class Ready(Exception):
            pass

        real_bind, observed = socket.socket.bind, []

        def bind(sock, address):
            observed.append(address)
            return real_bind(sock, address)

        with patch.object(socket.socket, 'bind', new=bind):
            with self.assertRaises(Ready):
                serve_webhook_requests('LOCALHOST', 0, None, True,
                                       lambda _server: (_ for _ in ()).throw(Ready()))
        self.assertEqual(observed[0][0], '127.0.0.1')

    def test_loopback_servers_handle_requests_without_reverse_dns(self):
        class Control:
            def __init__(self):
                self.requests = []

            def trigger_workflow(self, request):
                self.requests.append(request)
                return {'accepted': True}

        hosts = ['127.0.0.1']
        if socket.has_ipv6:
            try:
                with closing(socket.socket(socket.AF_INET6, socket.SOCK_STREAM)) as probe:
                    probe.bind(('::1', 0))
            except OSError:
                pass
            else:
                hosts.append('::1')
        for host in hosts:
            for once in (True, False):
                with self.subTest(host=host, once=once):
                    ready, observed, control = threading.Event(), {}, Control()

                    def on_ready(server, observed=observed, ready=ready):
                        observed['server'] = server
                        server.timeout = 2
                        ready.set()

                    def run(control=control, host=host, observed=observed, once=once, ready=ready):
                        try:
                            serve_webhook_requests(host, 0, control, once, on_ready)
                        except Exception as error:
                            observed['error'] = error
                            ready.set()

                    with patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')):
                        thread = threading.Thread(target=run, daemon=True)
                        thread.start()
                        self.assertTrue(ready.wait(3))
                        self.assertNotIn('error', observed)
                        server = observed['server']
                        try:
                            with closing(http.client.HTTPConnection(host, server.server_port, timeout=3)) as connection:
                                connection.request('POST', '/webhooks/workflow_demo/1.0.0',
                                                   body='{"input":{"ticket_id":"demo"}}',
                                                   headers={'Content-Type': 'application/json'})
                                response = connection.getresponse()
                                self.assertEqual((response.status, json.loads(response.read())), (200, {'accepted': True}))
                        finally:
                            if not once:
                                server.shutdown()
                            thread.join(3)
                        self.assertFalse(thread.is_alive())
                        self.assertEqual(control.requests[0]['input'], {'ticket_id': 'demo'})

    def test_read_request_body_rejects_early_eof_without_returning_partial_bytes(self):
        headers = Message()
        headers["Content-Length"] = "5"
        handler = SimpleNamespace(headers=headers, rfile=io.BytesIO(b"{}"))

        with self.assertRaises(WebhookError) as raised:
            read_request_body(handler)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(str(raised.exception), "request body incomplete")

    def test_serve_webhook_requests_times_out_incomplete_body_without_triggering(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            control.publish_workflow(_workflow("3.2.0"))
            ready = threading.Event()
            address = {}
            with patch(
                "skill2workflow.webhooks.REQUEST_SOCKET_TIMEOUT_SECONDS",
                0.05,
            ):
                thread = threading.Thread(
                    target=serve_webhook_requests,
                    kwargs={
                        "host": "127.0.0.1",
                        "port": 0,
                        "control_plane": control,
                        "once": True,
                        "ready_callback": lambda server: (
                            address.update({"server": server.server_address}),
                            ready.set(),
                        ),
                    },
                    daemon=True,
                )
                thread.start()
                self.assertTrue(ready.wait(timeout=2))
                host, port = address["server"]
                with socket.create_connection((host, port), timeout=2) as connection:
                    connection.sendall(
                        (
                            "POST /webhooks/workflow_webhook/3.2.0 HTTP/1.1\r\n"
                            f"Host: {host}\r\n"
                            "Content-Length: 2\r\n"
                            "Connection: close\r\n"
                            "\r\n"
                        ).encode("ascii")
                    )
                    connection.settimeout(2)
                    response = _recv_http_response(connection)
                thread.join(timeout=2)
            runs = control.list_runs()

        self.assertIn(b"408 Request Timeout", response)
        self.assertIn(b'"error": "request timed out"', response)
        self.assertEqual(runs, [])
        self.assertFalse(thread.is_alive())

    def test_serve_webhook_requests_rejects_non_loopback_binding(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "loopback host"):
                serve_webhook_requests(
                    host="0.0.0.0",
                    port=0,
                    control_plane=LocalControlPlane(Path(tmp)),
                    once=True,
                )

    def test_content_length_rejects_ambiguous_invalid_and_oversized_metadata(self):
        cases = [
            ({"Content-Length": "not-a-number"}, "non-negative integer", 400),
            ({"Content-Length": "-1"}, "non-negative integer", 400),
            ({"Transfer-Encoding": "chunked"}, "transfer encoding", 400),
            ({"Content-Length": str(MAX_REQUEST_BODY_BYTES + 1)}, "exceeds", 413),
        ]
        for values, message, status_code in cases:
            with self.subTest(values=values):
                headers = Message()
                for name, value in values.items():
                    headers[name] = value
                with self.assertRaises(WebhookError) as raised:
                    _content_length(SimpleNamespace(headers=headers))
                self.assertIn(message, str(raised.exception))
                self.assertEqual(raised.exception.status_code, status_code)

        headers = Message()
        headers["Content-Length"] = "1"
        headers["Content-Length"] = "2"
        with self.assertRaisesRegex(WebhookError, "multiple content lengths"):
            _content_length(SimpleNamespace(headers=headers))

    def test_parse_webhook_request_maps_post_body_to_trigger_request(self):
        request = parse_webhook_request(
            "POST",
            "/webhooks/workflow_demo/0.1.0",
            json.dumps(
                {
                    "source": "partner-system",
                    "idempotency_key": "event-001",
                    "input": {
                        "customer_id": "customer_123",
                        "priority": "high",
                    },
                }
            ).encode("utf-8"),
        )

        self.assertEqual(
            request,
            {
                "workflow_id": "workflow_demo",
                "version": "0.1.0",
                "source": "partner-system",
                "idempotency_key": "event-001",
                "input": {
                    "customer_id": "customer_123",
                    "priority": "high",
                },
            },
        )

    def test_parse_webhook_request_defaults_source_and_input(self):
        request = parse_webhook_request("POST", "/webhooks/workflow_demo/0.1.0", b"{}")

        self.assertEqual(request["workflow_id"], "workflow_demo")
        self.assertEqual(request["version"], "0.1.0")
        self.assertEqual(request["source"], "local-webhook")
        self.assertEqual(request["idempotency_key"], "")
        self.assertEqual(request["input"], {})

    def test_parse_webhook_request_rejects_invalid_requests(self):
        cases = [
            ("GET", "/webhooks/workflow_demo/0.1.0", b"{}", 405, "webhook requests must use POST"),
            ("POST", "/wrong/workflow_demo/0.1.0", b"{}", 404, "webhook path must be /webhooks/<workflow_id>/<version>"),
            ("POST", "/webhooks/workflow_demo", b"{}", 404, "webhook path must be /webhooks/<workflow_id>/<version>"),
            ("POST", "/webhooks/workflow_demo/0.1.0", b"{", 400, "webhook body must be valid JSON"),
            ("POST", "/webhooks/workflow_demo/0.1.0", b"[]", 400, "webhook body must be a JSON object"),
            (
                "POST",
                "/webhooks/workflow_demo/0.1.0",
                json.dumps({"input": []}).encode("utf-8"),
                400,
                "webhook input must be a JSON object",
            ),
        ]

        for method, path, body, status_code, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(WebhookError) as raised:
                    parse_webhook_request(method, path, body)
                self.assertEqual(raised.exception.status_code, status_code)
                self.assertEqual(str(raised.exception), message)

    def test_parse_webhook_request_rejects_oversized_input_with_fixed_error(self):
        with self.assertRaises(WebhookError) as raised:
            parse_webhook_request(
                "POST",
                "/webhooks/workflow_demo/0.1.0",
                json.dumps({"input": {"payload": "x" * (MAX_REQUEST_BODY_BYTES + 1)}}).encode("utf-8"),
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("webhook input exceeds", str(raised.exception))

    def test_handle_webhook_request_triggers_published_workflow_with_compact_audit(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            control.publish_workflow(_workflow("1.0.0"))

            result = handle_webhook_request(
                control,
                "POST",
                "/webhooks/workflow_webhook/1.0.0",
                json.dumps(
                    {
                        "source": "partner-system",
                        "idempotency_key": "event-001",
                        "input": {"customer_id": "customer_123"},
                    }
                ).encode("utf-8"),
            )
            detail = control.get_run(result["run_id"])
            audit_events = control.list_audit_events(run_id=result["run_id"])

        self.assertTrue(result["trigger_id"].startswith("trigger_"))
        self.assertEqual(result["workflow_id"], "workflow_webhook")
        self.assertEqual(result["workflow_version"], "1.0.0")
        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(result["source"], "partner-system")
        self.assertEqual(result["idempotency_key"], "event-001")
        self.assertEqual(result["input_keys"], ["customer_id"])
        self.assertNotIn("input", result)
        self.assertEqual(detail["context"]["input"], {"customer_id": "customer_123"})
        self.assertEqual(detail["context"]["trigger"]["source"], "partner-system")
        self.assertEqual([event["type"] for event in audit_events], ["run_started", "node_completed", "run_completed"])
        self.assertEqual(audit_events[0]["trigger_source"], "partner-system")
        self.assertEqual(audit_events[0]["input_keys"], ["customer_id"])
        self.assertNotIn("input", audit_events[0])

    def test_handle_webhook_request_works_with_sqlite_storage(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow("2.0.0"))

            result = handle_webhook_request(
                control,
                "POST",
                "/webhooks/workflow_webhook/2.0.0",
                json.dumps({"input": {"case_id": "case_123"}}).encode("utf-8"),
            )
            reloaded = LocalControlPlane(state_dir, storage="sqlite")
            detail = reloaded.get_run(result["run_id"])
            audit_events = reloaded.list_audit_events(run_id=result["run_id"])

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(detail["context"]["input"], {"case_id": "case_123"})
        self.assertEqual(audit_events[0]["trigger_source"], "local-webhook")
        self.assertEqual(audit_events[0]["input_keys"], ["case_id"])

    def test_handle_webhook_request_maps_input_into_connector_body(self):
        server = _ConnectorTestServer()

        try:
            with TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp))
                control.publish_workflow(_mapped_connector_workflow("4.0.0", server.url))

                result = handle_webhook_request(
                    control,
                    "POST",
                    "/webhooks/workflow_webhook/4.0.0",
                    json.dumps({"input": {"customer_id": "customer_123"}}).encode("utf-8"),
                )
                completed_events = control.list_audit_events(
                    run_id=result["run_id"],
                    event_type="connector_completed",
                )
        finally:
            server.close()

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(server.requests[0]["body"], {"source": "webhook", "customer_id": "customer_123"})
        self.assertEqual(completed_events[0]["input_mapping_status"], "applied")
        self.assertEqual(completed_events[0]["input_mapping_keys"], ["customer_id"])

    def test_serve_webhook_requests_handles_one_local_post(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            control.publish_workflow(_workflow("3.0.0"))
            ready = threading.Event()
            address = {}

            thread = threading.Thread(
                target=serve_webhook_requests,
                kwargs={
                    "host": "127.0.0.1",
                    "port": 0,
                    "control_plane": control,
                    "once": True,
                    "ready_callback": lambda server: (address.update({"server": server.server_address}), ready.set()),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = address["server"]
            payload = json.dumps({"input": {"ticket_id": "ticket_123"}}).encode("utf-8")
            request = urllib.request.Request(
                f"http://{host}:{port}/webhooks/workflow_webhook/3.0.0",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            with urllib.request.urlopen(request, timeout=2) as response:
                status = response.status
                body = json.loads(response.read().decode("utf-8"))
            thread.join(timeout=2)

        self.assertEqual(status, 200)
        self.assertEqual(body["workflow_id"], "workflow_webhook")
        self.assertEqual(body["workflow_version"], "3.0.0")
        self.assertEqual(body["run_status"], "completed")
        self.assertEqual(body["input_keys"], ["ticket_id"])
        self.assertFalse(thread.is_alive())

    def test_serve_webhook_requests_rejects_oversized_body_without_triggering(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp))
            control.publish_workflow(_workflow("3.1.0"))
            ready = threading.Event()
            address = {}

            thread = threading.Thread(
                target=serve_webhook_requests,
                kwargs={
                    "host": "127.0.0.1",
                    "port": 0,
                    "control_plane": control,
                    "once": True,
                    "ready_callback": lambda server: (
                        address.update({"server": server.server_address}),
                        ready.set(),
                    ),
                },
                daemon=True,
            )
            thread.start()
            self.assertTrue(ready.wait(timeout=2))
            host, port = address["server"]
            request = urllib.request.Request(
                f"http://{host}:{port}/webhooks/workflow_webhook/3.1.0",
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(MAX_REQUEST_BODY_BYTES + 1),
                },
                method="POST",
            )

            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request, timeout=2)
            response = raised.exception
            status = response.status
            body = json.loads(response.read().decode("utf-8"))
            response.close()
            thread.join(timeout=2)
            runs = control.list_runs()

        self.assertEqual(status, 413)
        self.assertEqual(
            body,
            {"error": f"request body exceeds {MAX_REQUEST_BODY_BYTES} bytes"},
        )
        self.assertEqual(runs, [])
        self.assertFalse(thread.is_alive())


def _recv_http_response(connection):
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


def _workflow(version: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_webhook",
            "name": "webhook",
            "version": version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [{"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}],
    }


def _mapped_connector_workflow(version: str, url: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_webhook",
            "name": "webhook",
            "version": version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "call_api"},
            {
                "id": "call_api",
                "type": "tool_call",
                "title": "Call API",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": url,
                        "headers": {"Content-Type": "application/json"},
                        "body": {"source": "webhook"},
                        "input_mapping": [
                            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                        ],
                        "timeout_ms": 2000,
                    },
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_call", "from": "start", "to": "call_api", "label": "next"},
            {"id": "edge_call_end", "from": "call_api", "to": "end", "label": "next"},
            {"id": "edge_call_failure", "from": "call_api", "to": "failure", "label": "failure"},
        ],
    }


class _ConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw_body) if raw_body else None
        self.server.requests.append({"body": body})
        payload = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


class _ConnectorTestServer:
    def __init__(self):
        self._server = HTTPServer(("127.0.0.1", 0), _ConnectorRequestHandler)
        self._server.requests = []
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/connector"

    @property
    def requests(self):
        return self._server.requests

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
