"""Review a model draft, exercise real loopback providers, kill and restart the service."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from contextlib import ExitStack, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx


TRACE_ID = "1234567890abcdef" * 2
TRACEPARENT = f"00-{TRACE_ID}-0123456789abcdef-01"
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}


def reviewed_flow(origin):
    def step(node_id, kind, **fields):
        return {"id": node_id, "title": node_id.title(), "type": kind, **fields}

    def agent(node_id, target, binding, requires):
        return step(node_id, "tool_call", connector={"id": node_id, "kind": "agent", **binding},
                    requires=requires, action={"kind": "agent_instruction", "instruction": "Check the submitted facts"},
                    output_schema=SCHEMA, on_success=target, on_failure="fail")

    def get(node_id, target):
        return step(node_id, "tool_call", side_effect="none", on_success=target, on_failure="fail",
                    connector={"id": "http", "kind": "http", "request": {"method": "GET", "url": origin + "/" + node_id}})

    nodes = [step("start", "start", on_success="collect"),
             step("collect", "parallel", branches=["facts", "stock"], max_concurrency=2, on_success="review"),
             agent("facts", "review", {"tool": "lookup", "argument_paths": {}}, []), get("stock", "review"),
             agent("review", "decide", {}, ["collect"]),
             step("decide", "decision", branches=[{"when": {"path": "/nodes/review/output/ok", "equals": True}, "to": "gate"}], default="fail"),
             step("gate", "human_gate", quorum={"required": 2, "approvers": ["alice", "bob"]}, form_schema=SCHEMA,
                  on_success="confirm", on_failure="fail"),
             get("confirm", "end"), step("end", "end"), step("fail", "failure")]
    pairs = [(n["id"], n[k]) for n in nodes for k in ("on_success", "on_failure", "default") if k in n]
    pairs.extend([("collect", "facts"), ("collect", "stock"), ("decide", "gate")])
    return {"schema_version": "0.3.0", "workflow": {"id": "reconcile", "name": "Reconcile", "version": "1", "status": "draft"},
            "entry": "start", "nodes": nodes, "edges": [{"id": a + "_" + b, "from": a, "to": b, **({"label": "default" if b == "fail" else "branch_0"} if a == "decide" else {})} for a, b in pairs]}


class Providers(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ProviderRequest)
        self.fanout = threading.Barrier(2)
        self.confirm = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.errors = []
        self.origin = "http://127.0.0.1:" + str(self.server_port)


class ProviderRequest(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)

    def record(self, action):
        self.server.calls.append((action, self.headers.get("traceparent", "")))

    def do_GET(self):
        self.record(self.path)
        if self.path == "/stock":
            self.server.fanout.wait(6)
        if self.path == "/confirm" and not self.server.confirm.is_set():
            self.server.confirm.set()
            self.server.release.wait(12)
        self.reply({"available": True})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/mcp":
            op = body["method"]
            self.record(op)
            if op == "notifications/initialized":
                return self.reply({}, 202)
            if op == "tools/call":
                self.server.fanout.wait(6)
                result = {"structuredContent": {"ok": True}}
            else:
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
            return self.reply({"jsonrpc": "2.0", "id": body["id"], "result": result})
        prompt = json.loads(body["messages"][-1]["content"])
        if "source" in prompt:
            self.record("draft")
            result = {"workflow_json": json.dumps(reviewed_flow(self.server.origin)), "skill_markdown": "",
                      "confidence": 0.9, "evidence": [{"line": 2, "risk": "two approvals before confirming"}]}
        else:
            self.record("decision")
            if set(prompt["nodes"]) != {"collect"} or not all(k in str(prompt) for k in ("stock", "facts")):
                self.server.errors.append("model missing declared branch results")
            result = {"ok": True}
        self.reply({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
                    "usage": {"prompt_tokens": 34, "completion_tokens": 10}})


def launch_service(root, origin):
    from skill2workflow.service import RuntimeService, ServiceConfig
    if have_otel():
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
        class FileSpans(SpanExporter):
            def export(self, spans):
                with (root / "spans").open("a") as file:
                    for span in spans:
                        print(json.dumps([span.name, format(span.context.trace_id, "032x")]), file=file)
                return SpanExportResult.SUCCESS
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(FileSpans()))
        trace.set_tracer_provider(provider)
    config = ServiceConfig("127.0.0.1", 0, root / "state", "sqlite", root / "admin", root / "credentials",
                           http_allowed_origins=[origin], access_file=root / "access", adapters_file=root / "profiles")
    runtime = RuntimeService(config)
    runtime.serve(ready_callback=lambda service: (root / "port").write_text(str(service.server_address[1])))


def have_otel():
    try:
        from opentelemetry.sdk import trace  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(os.name == "posix", "requires SIGKILL")
class EnterpriseJourney(unittest.TestCase):
    def test_review_parallel_decision_quorum_kill_and_continue(self):
        from skill2workflow.control_plane import LocalControlPlane
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            providers = Providers()
            threading.Thread(target=providers.serve_forever, daemon=True).start()
            stack.callback(providers.server_close)
            stack.callback(providers.shutdown)
            stack.callback(providers.release.set)
            def private(path, value):
                path.write_text(value if isinstance(value, str) else json.dumps(value))
                path.chmod(0o600)
                return str(path)
            (root / "state").mkdir(mode=0o700)
            (root / "credentials").mkdir(mode=0o700)
            private(root / "credentials/key", "model-key-value")
            model = {"provider": "openai_compatible", "model": "local", "endpoint": providers.origin + "/model", "credential_handle": "key"}
            profiles = private(root / "profiles", {"default": model, "review": model,
                               "facts": {"provider": "mcp_http", "endpoint": providers.origin + "/mcp", "tools": {"lookup": "read"}}})
            keys = []
            for actor in ("admin", "alice", "bob"):
                path = private(root / actor, (actor + "-") * 12)
                if actor != "admin":
                    keys.append({"actor_id": actor, "role": "approver", "tenant_id": "default", "token_file": path})
            private(root / "access", {"keys": keys})
            source = root / "SKILL.md"
            source.write_text("Reconcile the MCP lookup with HTTP stock in parallel and ask the model to check them.\n"
                              "Ask Alice and Bob to approve, then read the confirmation.\n")
            draft, saved = root / "draft.json", root / "accepted.json"
            def cli(*args):
                res = subprocess.run([sys.executable, "-m", "skill2workflow.cli", *map(str, args)],
                                     capture_output=True, text=True, timeout=20)
                self.assertEqual(res.returncode, 0, res.stderr)
            cli("compile", source, "--assist-llm", "--connector-config", profiles,
                "--credential-file", private(root / "compiler-key", {"credentials": {"key": "model-key-value"}}), "-o", draft)
            review = json.loads(draft.read_bytes())
            cli("accept-draft", draft, "--expected-candidate-checksum", review["candidate_checksum"], "-o", saved)
            control = LocalControlPlane(root / "state", storage="sqlite")
            control.publish_workflow(json.loads(saved.read_bytes()))
            client = stack.enter_context(httpx.Client(trust_env=False, timeout=20))
            def boot():
                port = root / "port"
                port.unlink(missing_ok=True)
                log = stack.enter_context((root / "service-log").open("a+"))
                proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), root, providers.origin],
                                        stdout=log, stderr=log)
                def stop():
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(5)
                stack.callback(stop)
                for _ in range(400):
                    if proc.poll() is not None:
                        self.fail((root / "service-log").read_text()[-2500:])
                    if port.exists() and port.read_text():
                        url = "http://127.0.0.1:" + port.read_text()
                        try:
                            if client.get(url + "/readyz").status_code == 200:
                                return proc, url
                        except httpx.NetworkError:
                            pass
                    time.sleep(0.05)
                self.fail("service did not become ready")

            proc, url = boot()
            def post(path, payload, actor="admin", wait=True):
                endpoint = url + path + ("?wait_ms=7000" if wait else "")
                return client.post(endpoint, json=payload, headers={"Authorization": "Bearer " + (root / actor).read_text(),
                                                                    "traceparent": TRACEPARENT})
            run = post("/api/v1/triggers/reconcile/1", {"input": {}, "idempotency_key": "journey"})
            self.assertEqual(run.status_code, 200, run.text)
            run_id = run.json()["run_id"]
            state = control.get_run(run_id)
            self.assertEqual(state["status"], "waiting", state.get("error"))
            votes = {"approved": True, "form": {"ok": True}, "expected_waiting_sequence": len(state["events"])}
            resume = "/api/v1/runs/" + run_id + "/resume"
            first = post(resume, votes, "alice")
            self.assertEqual(first.json()["status"], "waiting", first.text)
            second = post(resume, votes, "bob", wait=False)
            self.assertEqual(second.status_code, 202, second.text)
            self.assertTrue(providers.confirm.wait(8))
            proc.kill()
            proc.wait(5)
            providers.release.set()
            _, url = boot()
            current = control.get_run(run_id)
            if current["status"] != "completed":
                resumed = post("/api/v1/runs/" + run_id + "/resume-from-checkpoint", {})
                self.assertEqual(resumed.status_code, 200, resumed.text)
            final = control.get_run(run_id)
            self.assertEqual(final["status"], "completed")
            self.assertEqual(set(final["node_results"]["gate"]["output"]["forms"]), {"alice", "bob"})
            self.assertEqual(control.verify_audit_integrity()["status"], "valid")
            events = control.list_audit_events(run_id=run_id)
            self.assertTrue(any(e.get("type") == "gate_vote_recorded" and e.get("actor_id") == "bob" for e in events))
            self.assertTrue(any(e.get("trace_id") == TRACE_ID for e in events))
            self.assertFalse(providers.errors)
            calls = Counter(action for action, _ in providers.calls)
            self.assertEqual({k: calls[k] for k in ("draft", "decision", "/stock", "tools/call", "/confirm")},
                             {"draft": 1, "decision": 1, "/stock": 1, "tools/call": 1, "/confirm": 2})
            if have_otel():
                self.assertTrue(all(header.split("-")[1:2] == [TRACE_ID] for key, header in providers.calls if key != "draft"))
                spans = [json.loads(line) for line in (root / "spans").read_text().splitlines()]
                for name in ("workflow.trigger", "HTTP POST", "HTTP GET", "workflow.resume"):
                    self.assertIn([name, TRACE_ID], spans)


if __name__ == "__main__":
    launch_service(Path(sys.argv[1]), sys.argv[2])
