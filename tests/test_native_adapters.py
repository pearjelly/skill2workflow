import json
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorExecutionError, ConnectorRuntime


class NativeModelAdapterTests(TestCase):
    def test_http_wire_limit_and_fragmented_mcp_reply(self):
        from http.server import BaseHTTPRequestHandler
        from threading import Event
        from tests.support.http import LoopbackServer
        from skill2workflow.adapters.http import ResponseTooLarge, request_bytes

        reply = b'{"id":2,\n"result":{}}'
        frames = (b': comment\r', b'\ndata: {"id":1,"result":{}}\r\n\r\n',
                  b'data: {"id":2,\r\ndata: ', b'"result":{}}\r\n\r', b'\n')
        release = Event()

        class Peer(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                if self.path == '/plain':
                    self.send_header('Content-Length', '4')
                    self.end_headers()
                    self.wfile.write(b'body')
                    return
                self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                try:
                    for frame in frames:
                        self.wfile.write(f'{len(frame):x}\r\n'.encode() + frame + b'\r\n')
                    release.wait(3)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_):
                pass

        with LoopbackServer(Peer, threaded=True) as peer:
            try:
                total = sum(map(len, frames))
                self.assertEqual(request_bytes('GET', peer.url('/plain'), {}, None, 2, 4)[2], b'body')
                with self.assertRaises(ResponseTooLarge):
                    request_bytes('GET', peer.url('/plain'), {}, None, 2, 3)
                reply_response = request_bytes('GET', peer.url('/mcp'), {}, None, 2, total, sse_id=2)
                self.assertEqual(reply_response[2], reply)
                with self.assertRaises(ResponseTooLarge):
                    request_bytes('GET', peer.url('/mcp'), {}, None, 2, total - 1, sse_id=2)
            finally:
                release.set()

    def test_structured_responses_are_validated_and_only_declared_inputs_are_transmitted(self):
        for provider in ("openai", "anthropic", "openai_compatible"):
            profile = dict(provider=provider, model="test-model", endpoint="https://provider.example/api",
                           credential_handle="model_key", max_input_tokens=4096, max_output_tokens=32)
            runtime = ConnectorRuntime(profiles={"review": profile})
            node = {"type": "tool_call", "connector": {"id": "review", "kind": "agent"}, "requires": ["known"],
                    "action": {"kind": "agent_instruction", "instruction": "Review"},
                    "output_schema": {"type": "object", "properties": {"ready": {"type": "boolean"}},
                                      "required": ["ready"], "additionalProperties": False}}
            context = {"input": {"id": 1}, "nodes": {"known": {"output": 2}, "other": {"output": "PRIVATE"}}}

            def send(method, url, headers, body, timeout, limit, provider=provider):
                request = json.loads(body)
                self.assertNotIn("PRIVATE", json.dumps(request))
                self.assertNotIn("tools", request)
                self.assertIn("secret-token", " ".join(headers.values()))
                raw = '{"ready":true}'
                payload = ({"content": [{"type": "text", "text": raw}], "stop_reason": "end_turn",
                            "usage": {"input_tokens": 20, "output_tokens": 4}} if provider == "anthropic"
                           else {"choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
                                 "usage": {"prompt_tokens": 20, "completion_tokens": 4}})
                return 200, {}, json.dumps(payload).encode()

            from unittest.mock import Mock
            credentials = Mock()
            credentials.resolve.return_value = "secret-token"
            with self.subTest(provider=provider), patch("skill2workflow.adapters.native.request_bytes", side_effect=send):
                result = runtime.execute_connector(node, credential_provider=credentials, context=context)
                self.assertEqual(result["output"], {"ready": True})
                self.assertTrue(result["agent_output_validated"])
                self.assertEqual(result["usage"]["output_tokens"], 4)
                self.assertNotIn("secret-token", json.dumps(result))
                credentials.resolve.assert_called_once_with("model_key")

    def test_budget_refuses_before_resolving_credentials(self):
        runtime = ConnectorRuntime(profiles={"agent": dict(provider="openai", model="test",
            endpoint="https://provider.example/api", credential_handle="model_key", max_input_tokens=1)})
        node = {"type": "tool_call", "connector": {"id": "agent", "kind": "agent"}, "requires": [],
                "action": {"kind": "agent_instruction", "instruction": "Review"}, "output_schema": {"type": "object"}}
        with patch("skill2workflow.adapters.native.request_bytes") as send, self.assertRaises(ConnectorExecutionError):
            runtime.execute_connector(node, context={})
        send.assert_not_called()

    def test_mcp_session_handshake_and_authorized_arguments(self):
        calls = []
        profile = dict(provider="mcp_http", endpoint="https://provider.example/mcp", tools={"book": "side_effect"})
        runtime = ConnectorRuntime(profiles={"tools": profile})
        node = {"type": "tool_call", "connector": {"id": "tools", "kind": "agent", "tool": "book",
                "approval_gate": "gate", "argument_paths": {"seat": "/input/seat"}}, "requires": [],
                "action": {"kind": "agent_instruction", "instruction": "Book"}, "output_schema": {"type": "object"}}
        def transport(method, url, headers, body, timeout, limit, **kwargs):
            if method == "DELETE":
                return 204, {}, b""
            message = json.loads(body)
            calls.append(message["method"])
            if calls[-1] == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
            else:
                self.assertEqual(headers["Mcp-Session-Id"], "session-1")
                if calls[-1] == "notifications/initialized":
                    return 202, {}, b""
                self.assertEqual(message["params"], {"name": "book", "arguments": {"seat": 4}})
                result = {"structuredContent": {"reserved": True}}
            return 200, {"Mcp-Session-Id": "session-1"}, json.dumps({
                "jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        with patch("skill2workflow.adapters.mcp.request_bytes", side_effect=transport):
            with self.assertRaises(ConnectorExecutionError):
                runtime.execute_connector(node, context={"input": {"seat": 4}})
            self.assertEqual(calls, [])
            result = runtime.execute_connector(node, context={"_execution": {"approved_gates": ["gate"]},
                                                              "input": {"seat": 4, "unshared": "private"}})
            self.assertEqual(result["output"], {"reserved": True})
            self.assertEqual(calls, ["initialize", "notifications/initialized", "tools/call"])

    def test_profile_discovery_exposes_only_the_runtime_contract(self):
        from skill2workflow.connectors import validate_connector_manifest
        profile = {"provider": "openai", "model": "private-model-id", "endpoint": "https://private-host.example/model",
                   "credential_handle": "private-provider-handle"}
        runtime = ConnectorRuntime(profiles={"intake": profile})
        manifest, = [row for row in runtime.list_connectors() if row["id"] == "intake"]
        self.assertEqual(validate_connector_manifest(manifest), [])
        self.assertEqual(manifest["kind"], "agent")
        self.assertNotIn("private-", json.dumps(manifest))

    def test_nonfinite_json_output_cannot_pass_an_open_object_contract(self):
        profile = {"provider": "openai", "model": "review", "endpoint": "https://provider.example",
                   "credential_handle": "test"}
        runtime = ConnectorRuntime(profiles={"review": profile})
        node = {"type": "tool_call", "connector": {"id": "review", "kind": "agent"}, "requires": [],
                "action": {"kind": "agent_instruction", "instruction": "Review"}, "output_schema": {"type": "object"}}
        class Vault:
            def resolve(self, _):
                return "test"
        for invalid in ("NaN", "Infinity", "-Infinity", "1e10000", "1.000000000000000000000001"):
            response = {"choices": [{"finish_reason": "stop", "message": {"content": '{"n":' + invalid + '}'}}],
                        "usage": {"prompt_tokens": 30, "completion_tokens": 5}}
            with self.subTest(invalid=invalid), patch("skill2workflow.adapters.native.request_bytes",
                                                      return_value=(200, {}, json.dumps(response).encode())):
                with self.assertRaises(ConnectorExecutionError):
                    runtime.execute_connector(node, context={}, credential_provider=Vault())
        response["choices"][0]["message"]["content"] = '{"n":9007199254740993.0}'
        with patch("skill2workflow.adapters.native.request_bytes", return_value=(200, {}, json.dumps(response).encode())):
            result = runtime.execute_connector(node, context={}, credential_provider=Vault())
        self.assertEqual(result["output"]["n"], 9007199254740993)

    def test_mcp_operator_effect_classification_cannot_be_downgraded_to_read_only(self):
        profile = {"provider": "mcp_http", "endpoint": "https://provider.example", "tools": {"reserve": "side_effect"}}
        runtime = ConnectorRuntime(profiles={"mcp": profile})
        node = {"type": "tool_call", "connector": {"id": "mcp", "kind": "agent", "tool": "reserve", "approval_gate": "gate"},
                "requires": [], "side_effect": "none", "action": {"kind": "agent_instruction", "instruction": "Reserve"},
                "output_schema": {"type": "object"}}
        with patch("skill2workflow.adapters.mcp.request_bytes") as send:
            with self.assertRaises(ConnectorExecutionError):
                runtime.execute_connector(node, context={"_execution": {"approved_gates": ["gate"]}})
            send.assert_not_called()
