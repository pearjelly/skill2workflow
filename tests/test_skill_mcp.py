"""Exercise authored MCP bindings from Markdown to a real, approved tool call."""
import json
import os
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow, validate_workflow_structured
from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from tests.support import mcp_peer
from tests.support.http import LoopbackServer, send_json


def agent(tool, **fields):
    return {"connector": "orders", "instruction": "Process order", "requires": [], "tool": tool,
            "output_schema": {"type": "object"}, **fields}


def skill(*steps):
    lines = ["## Steps"]
    for index, (title, config) in enumerate(steps, 1):
        annotation = "agent " + json.dumps(config) if isinstance(config, dict) else config or "human_gate"
        lines.append(f"{index}. {title} <!-- skill2workflow: {annotation} -->")
    return "\n".join(lines)


def compile_skill(*steps):
    return compile_ir_to_workflow(parse_skill_text(skill(*steps)))


class Peer(BaseHTTPRequestHandler):
    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        result = mcp_peer.reply(message, self.server.journal)
        send_json(self, 200 if result is not None else 202, result)

    def log_message(self, *_):
        pass


@contextmanager
def profile(transport, journal):
    tools = {"lookup": "read", "reserve": "side_effect"}
    if transport == "stdio":
        yield {"provider": "mcp_stdio", "command": [sys.executable, "-I", mcp_peer.__file__, str(journal)], "tools": tools}
    else:
        with LoopbackServer(Peer, journal=journal) as server:
            yield {"provider": "mcp_http", "endpoint": server.url("/mcp"), "tools": tools}


def messages(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class SkillMCPTests(TestCase):
    def test_authored_args_and_recorded_gate_cross_the_real_transport(self):
        lookup = agent("lookup", argument_paths={"item": "/input/item"})
        reserve = agent("reserve", requires=[1], approval_gate="Approve", arguments={"count": 2},
                        argument_paths={"item": "/nodes/Look up ~1 item/output/item~1id"},
                        output_schema={"type": "object", "properties": {"reserved": {"type": "boolean"}},
                                       "required": ["reserved"], "additionalProperties": False})
        workflow = compile_skill(("Look up / item", lookup), ("Approve", None), ("Reserve", reserve))
        self.assertEqual(workflow["schema_version"], "0.3.0")
        self.assertEqual(validate_workflow(workflow), [])
        downgraded = {**workflow, "schema_version": "0.2.0"}
        self.assertIn("agent_mcp_schema_version", {issue["code"] for issue in validate_workflow_structured(downgraded)})
        read, gate, write = workflow["nodes"][1:4]
        self.assertEqual(write["requires"], [read["id"]])
        self.assertEqual(write["connector"], {
            "id": "orders", "kind": "agent", "protocol": "mcp", "tool": "reserve", "approval_gate": gate["id"],
            "arguments": {"count": 2}, "argument_paths": {"item": f"/nodes/{read['id']}/output/item~1id"},
        })
        for transport in (("http", "stdio") if os.name == "posix" else ("http",)):
            with self.subTest(transport=transport), TemporaryDirectory() as tmp:
                journal = Path(tmp) / "messages"
                with profile(transport, journal) as config:
                    runtime = ConnectorRuntime(profiles={"orders": config})
                    executor = LocalExecutor(Path(tmp) / "state", connector_runtime=runtime)
                    state = executor.run(workflow, context={"input": {"item": 17, "private": "local-only"}})
                    self.assertEqual((state["status"], state["current_node"]), ("waiting", gate["id"]))
                    self.assertEqual([m["method"] for m in messages(journal)], ["initialize", "notifications/initialized", "tools/call"])
                    state = executor.resume(state["run_id"], approved=True)
                    self.assertEqual(state["status"], "completed", state.get("error"))
                    self.assertEqual(state["node_results"][write["id"]]["output"], {"reserved": True})
                    recorded = messages(journal)
                    self.assertEqual([m["method"] for m in recorded], ["initialize", "notifications/initialized", "tools/call"] * 2)
                    self.assertEqual([m["params"] for m in recorded if m["method"] == "tools/call"],
                                     [{"name": "lookup", "arguments": {"item": 17}},
                                      {"name": "reserve", "arguments": {"count": 2, "item": 17}}])

    def test_tool_allowlist_approval_and_output_contract_are_enforced(self):
        for config, expected_sessions in (
            (agent("unlisted"), 0), (agent("reserve"), 0), (agent("reserve", side_effect="none"), 0),
            (agent("lookup", argument_paths={"item": "/input/missing"}), 0),
            (agent("lookup", output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                                             "required": ["ok"]}), 1),
        ):
            with self.subTest(config=config), TemporaryDirectory() as tmp:
                journal = Path(tmp) / "messages"
                workflow = compile_skill(("Call", config))
                self.assertEqual(validate_workflow(workflow), [])
                with profile("http", journal) as settings:
                    executor = LocalExecutor(Path(tmp) / "state", connector_runtime=ConnectorRuntime(profiles={"orders": settings}))
                    state = executor.run(workflow, context={"_execution": {"approved_gates": ["spoofed"]}})
                    self.assertEqual(state["status"], "failed")
                    self.assertEqual([m["method"] for m in messages(journal)],
                                     ["initialize", "notifications/initialized", "tools/call"] * expected_sessions)

    def test_mcp_binding_requires_an_mcp_profile_before_credentials_or_network(self):
        workflow = compile_skill(("Call", agent("lookup")))
        with TemporaryDirectory() as tmp:
            journal = Path(tmp) / "messages"
            with LoopbackServer(Peer, journal=journal) as model:
                credentials = Mock()
                credentials.resolve.return_value = "not-for-mcp"
                runtime = ConnectorRuntime(profiles={"orders": {"provider": "openai", "model": "review",
                    "endpoint": model.url("/model"), "credential_handle": "model_key"}})
                executor = LocalExecutor(Path(tmp) / "state", connector_runtime=runtime, credential_provider=credentials)
                self.assertEqual(executor.run(workflow)["status"], "failed")
                credentials.resolve.assert_not_called()
                self.assertEqual(messages(journal), [])

    def test_refusal_or_read_only_declaration_cannot_authorize_an_effect(self):
        for approved in (False, True):
            with self.subTest(approved=approved), TemporaryDirectory() as tmp:
                journal = Path(tmp) / "messages"
                call = agent("reserve", approval_gate=1)
                if approved:
                    call["side_effect"] = "none"
                workflow = compile_skill(("Approve", None), ("Reserve", call))
                with profile("http", journal) as settings:
                    runtime = ConnectorRuntime(profiles={"orders": settings})
                    executor = LocalExecutor(Path(tmp) / "state", connector_runtime=runtime)
                    state = executor.run(workflow)
                    self.assertEqual(state["status"], "waiting")
                    self.assertEqual(executor.resume(state["run_id"], approved=approved)["status"], "failed")
                    self.assertEqual(messages(journal), [])

    def test_bypassing_a_referenced_gate_cannot_authorize_a_real_call(self):
        route = {"branches": [{"when": {"path": "/input/bypass", "equals": True}, "to": 3}], "default": 2}
        workflow = compile_skill(("Route", f"decision {json.dumps(route)}"),
                                 ("Approve", None), ("Reserve", agent("reserve", approval_gate="Approve")))
        self.assertEqual(validate_workflow(workflow), [])
        gate, action = workflow["nodes"][2:4]
        with TemporaryDirectory() as tmp:
            journal = Path(tmp) / "messages"
            with profile("http", journal) as settings:
                executor = LocalExecutor(Path(tmp) / "state", connector_runtime=ConnectorRuntime(profiles={"orders": settings}))
                state = executor.run(workflow, context={"input": {"bypass": True}, "_execution": {"approved_gates": [gate["id"]]}})
                self.assertEqual(state["status"], "failed")
                self.assertNotIn(gate["id"], state["node_results"])
                self.assertEqual(state["node_results"][action["id"]]["status"], "failed")
                self.assertEqual(messages(journal), [])

    def test_unshared_or_failed_output_never_reaches_the_second_tool(self):
        read = agent("lookup", output_schema={"type": "object", "required": ["valid"],
                                              "properties": {"valid": {"type": "boolean"}}})
        use = agent("lookup", argument_paths={"item": "/nodes/1/output/item~1id"})
        with TemporaryDirectory() as tmp:
            journal = Path(tmp) / "messages"
            with profile("http", journal) as settings:
                with self.assertRaisesRegex(ValueError, "Invalid Skill step reference"):
                    compile_skill(("Read", read), ("Use", use))
                self.assertEqual(messages(journal), [])

                workflow = compile_skill(("Read", read), ("Use", {**use, "requires": [1]}))
                first, second = workflow["nodes"][1:3]
                # Exercise the supported DSL recovery route, so the second Agent actually attempts its dependency.
                first["on_failure"] = second["id"]
                for edge in workflow["edges"]:
                    if edge["from"] == first["id"] and edge["label"] == "failure":
                        edge["to"] = second["id"]
                self.assertEqual(validate_workflow(workflow), [])
                executor = LocalExecutor(Path(tmp) / "state", connector_runtime=ConnectorRuntime(profiles={"orders": settings}))
                state = executor.run(workflow)
                self.assertEqual(state["status"], "failed")
                for node in (first, second):
                    self.assertEqual(state["node_results"][node["id"]]["status"], "failed")
                self.assertEqual([m["method"] for m in messages(journal)], ["initialize", "notifications/initialized", "tools/call"])

    def test_authored_numeric_arguments_keep_exact_values_or_refuse_precision_loss(self):
        text = skill(("Call", agent("lookup", arguments={"item": "replace-me"})))
        exact = compile_ir_to_workflow(parse_skill_text(text.replace('"replace-me"', "9007199254740993.0")))
        item = exact["nodes"][1]["connector"]["arguments"]["item"]
        self.assertIs(type(item), int)
        self.assertEqual(item, 9007199254740993)
        with self.assertRaises(ValueError):
            parse_skill_text(text.replace('"replace-me"', "1.00000000000000000000000001"))

    def test_ambiguous_or_undeclared_bindings_fail_at_compile_time(self):
        cases = [
            {"tool": ""}, {"tool": None}, {"tool": "x" * 129}, {"arguments": []},
            {"argument_paths": {"item": "/execution/key"}}, {"argument_paths": {"item": "/input/x~2"}},
            {"argument_paths": {"item": "/nodes/1/output"}}, {"argument_paths": "not a map"},
            {"arguments": {"item": 1}, "argument_paths": {"item": "/input/item"}},
            {"approval_gate": 1}, {"approval_gate": True}, {"approval_gate": "missing"},
            {"command": ["example"]}, {"endpoint": "http://127.0.0.1:1"},
        ]
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                compile_skill(("Read", agent("lookup")), ("Call", {**agent("reserve"), **fields}))
        for field in ("arguments", "argument_paths", "approval_gate"):
            config = agent("lookup", **{field: 1 if field == "approval_gate" else {}})
            del config["tool"]
            with self.subTest(field=field), self.assertRaises(ValueError):
                compile_skill(("Approve", None), ("Call", config))
