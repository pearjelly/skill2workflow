"""Graph-field shape admission before topology and connector dispatch checks."""

import copy
import json
import threading
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow_notices, validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.preflight import build_workflow_preflight
from skill2workflow.ui import serve_ui


ROOT = Path(__file__).resolve().parents[1]
FIELDS = (
    (("entry",), "entry_missing", "workflow.entry must reference an existing node"),
    (("nodes", 0, "id"), "node_id_invalid", "node id must be a non-empty string"),
    (("nodes", 0, "type"), "node_type_invalid", "node type must be a non-empty string"),
    (("nodes", 0, "on_success"), "node_transition_target_invalid", "on_success must be a string or null"),
    (("nodes", 0, "on_failure"), "node_transition_target_invalid", "on_failure must be a string or null"),
    (("nodes", 2, "on_fallback"), "node_transition_target_invalid", "on_fallback must be a string or null"),
    (("nodes", 2, "connector", "id"), "connector_id_invalid", "connector.id must be a string"),
    (("edges", 0, "id"), "edge_id_invalid", "edge id must be a non-empty string"),
    (("edges", 0, "from"), "edge_source_invalid", "edge.from must be a non-empty string"),
    (("edges", 0, "to"), "edge_target_invalid", "edge.to must be a non-empty string"),
)


MAIN_FIELDS = tuple(
    (path, code, "workflow." + ".".join(map(str, path)) + " does not match the documented JSON shape")
    for (path, _, _), code in zip(FIELDS, (
        "entry_missing", "node_id_invalid", "node_type_invalid",
        "workflow_field_invalid", "workflow_field_invalid", "workflow_field_invalid",
        "connector_binding_invalid", "workflow_field_invalid", "workflow_field_invalid", "workflow_field_invalid",
    ), strict=False)
)


def workflow_fixture():
    return json.loads((ROOT / "examples/workflows/http-connector.workflow.json").read_text(encoding="utf-8"))


def set_field(workflow, path, value):
    parent = workflow
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = copy.deepcopy(value)


def finding(path, code, message):
    return {"code": code, "message": message, "path": list(path), "severity": "error"}


class WorkflowStructureTests(TestCase):
    def test_identifier_string_requirements_are_already_in_the_versioned_schema(self):
        schema = json.loads((ROOT / "schemas/workflow.schema.json").read_text(encoding="utf-8"))
        for field in (schema["properties"]["entry"],
                      schema["$defs"]["node"]["properties"]["id"],
                      *(schema["$defs"]["edge"]["properties"][name] for name in ("id", "from", "to"))):
            self.assertEqual(field["type"], "string")
            self.assertEqual(field["minLength"], 1)
        self.assertEqual(schema["$defs"]["node"]["properties"]["type"]["type"], "string")
        self.assertEqual(schema["$defs"]["connector_binding"]["properties"]["id"]["type"], "string")

    def test_graph_fields_refuse_container_and_scalar_shapes_without_echo_or_mutation(self):
        for path, code, message in FIELDS:
            for value in ([], {"private-graph-canary": True}, False, 0, 7, 1.5):
                with self.subTest(path=path, value=value):
                    workflow = workflow_fixture()
                    set_field(workflow, path, value)
                    before = copy.deepcopy(workflow)
                    self.assertEqual(validate_workflow_structured(workflow, legacy_diagnostics=True), [finding(path, code, message)])
                    self.assertEqual(workflow, before)

    def test_required_graph_strings_refuse_missing_null_and_empty(self):
        for path, code, message in FIELDS:
            if path[-1] in {"on_success", "on_failure", "on_fallback"} or "connector" in path:
                continue
            for value in (None, ""):
                with self.subTest(path=path, value=value):
                    workflow = workflow_fixture()
                    set_field(workflow, path, value)
                    self.assertEqual(validate_workflow_structured(workflow, legacy_diagnostics=True), [finding(path, code, message)])
            workflow = workflow_fixture()
            parent = workflow
            for key in path[:-1]:
                parent = parent[key]
            del parent[path[-1]]
            with self.subTest(path=path, missing=True):
                self.assertEqual(validate_workflow_structured(workflow, legacy_diagnostics=True), [finding(path, code, message)])

    def test_graph_shape_errors_aggregate_in_source_order_before_topology(self):
        workflow = workflow_fixture()
        selected = (FIELDS[0], FIELDS[1], FIELDS[3], FIELDS[6], FIELDS[7], FIELDS[9])
        for path, _, _ in selected:
            set_field(workflow, path, {"private-graph-canary": []})
        self.assertEqual(validate_workflow_structured(workflow, legacy_diagnostics=True), [finding(*field) for field in selected])

    def test_string_ids_and_extension_properties_remain_literal(self):
        workflow = workflow_fixture()
        names = {node["id"]: " 节点/" + node["id"] + " " for node in workflow["nodes"]}
        workflow["entry"] = names[workflow["entry"]]
        for node in workflow["nodes"]:
            node["id"] = names[node["id"]]
            for key in ("on_success", "on_failure", "on_fallback"):
                if node.get(key) is not None:
                    node[key] = names[node[key]]
                else:
                    node.pop(key, None)
        workflow["nodes"][0]["extension"] = "future_extension"
        workflow["nodes"][2]["connector"]["id"] = "external_extension"
        for edge in workflow["edges"]:
            edge["id"] = " 边/" + edge["id"] + " "
            edge["from"] = names[edge["from"]]
            edge["to"] = names[edge["to"]]
        before = copy.deepcopy(workflow)
        self.assertEqual(validate_workflow_structured(workflow), [])
        self.assertEqual(workflow, before)
        for value in (None, ""):
            invalid = copy.deepcopy(workflow)
            invalid["nodes"][2]["connector"]["id"] = value
            self.assertEqual({error["code"] for error in validate_workflow_structured(invalid)}, {"connector_binding_missing"})

    def test_well_shaped_topology_keeps_existing_diagnostics(self):
        workflow = workflow_fixture()
        workflow["entry"] = "missing"
        self.assertEqual(validate_workflow_structured(workflow), [finding(*FIELDS[0])])
        workflow = workflow_fixture()
        workflow["edges"].append(copy.deepcopy(workflow["edges"][0]))
        self.assertEqual(validate_workflow_structured(workflow), [finding(
            ["edges"], "duplicate_edge_id", "edge ids must be unique")])

    def test_cli_graph_shape_refusals_are_structured_and_leave_files_unchanged(self):
        for path, code, message in MAIN_FIELDS:
            for format_name in ("text", "json"):
                with self.subTest(path=path, format=format_name), TemporaryDirectory() as tmp:
                    workflow = workflow_fixture()
                    set_field(workflow, path, {"private-graph-canary": []})
                    source = Path(tmp) / "workflow.json"
                    original = json.dumps(workflow).encode("utf-8")
                    source.write_bytes(original)
                    stdout, stderr = StringIO(), StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        status = main(["validate", str(source), "--format", format_name])
                    self.assertEqual(status, 1)
                    if format_name == "json":
                        self.assertEqual(json.loads(stdout.getvalue()), {
                            "valid": False, "schema_version": "0.1.0",
                            "errors": [finding(path, code, message)], "notices": validate_workflow_notices(workflow),
                        })
                        self.assertEqual(stderr.getvalue(), "")
                    else:
                        self.assertEqual(stdout.getvalue(), "")
                        self.assertEqual(stderr.getvalue(), message + "\n")
                    self.assertNotIn("private-graph-canary", stdout.getvalue() + stderr.getvalue())
                    self.assertEqual(source.read_bytes(), original)
                    self.assertEqual(list(Path(tmp).iterdir()), [source])

    def test_preflight_refuses_shapes_before_transport_or_credentials(self):
        for path, _, message in MAIN_FIELDS:
            for detailed in (False, True):
                workflow = workflow_fixture()
                set_field(workflow, path, {"private-graph-canary": []})
                with self.subTest(path=path, detailed=detailed), \
                     patch("skill2workflow.connectors._open_http_request") as transport, \
                     patch("skill2workflow.connectors._apply_http_credentials") as credentials:
                    with self.assertRaises(ValueError) as refusal:
                        build_workflow_preflight(workflow, http_mapping_checks=detailed)
                    self.assertEqual(str(refusal.exception), message)
                    transport.assert_not_called()
                    credentials.assert_not_called()

    def test_publication_refuses_shapes_without_artifacts_records_runs_or_audit(self):
        for storage in ("json", "sqlite"):
            with TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                for path, _, message in MAIN_FIELDS:
                    workflow = workflow_fixture()
                    set_field(workflow, path, {"private-graph-canary": []})
                    with self.subTest(storage=storage, path=path), self.assertRaises(ValueError) as refusal:
                        control.publish_workflow(workflow)
                    self.assertEqual(str(refusal.exception), message)
                    self.assertEqual(control.list_workflows(), [])
                    self.assertEqual(control.list_runs(), [])
                    self.assertEqual(control.list_audit_events(), [])
                    self.assertEqual(list(control.workflows_dir.rglob("*.json")), [])

    def test_local_validation_route_returns_source_free_graph_shape_locations(self):
        workflow = workflow_fixture()
        for path, _, _ in FIELDS:
            set_field(workflow, path, {"private-graph-canary": []})
        observed, ready = {}, threading.Event()

        def on_ready(server):
            server.timeout = 3
            observed["port"] = server.server_port
            ready.set()

        thread = threading.Thread(target=serve_ui, kwargs={
            "host": "127.0.0.1", "port": 0, "once": True, "ready_callback": on_ready,
        }, daemon=True)
        thread.start()
        try:
            self.assertTrue(ready.wait(3), "local validation listener did not become ready")
            request = urllib.request.Request(
                "http://127.0.0.1:" + str(observed["port"]) + "/api/v1/workflow-validations",
                data=json.dumps({"workflow": workflow}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                response = opener.open(request, timeout=3)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                body = response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            expected = []
            for path, code, _ in MAIN_FIELDS:
                error = {"code": code}
                if path[0] == "nodes":
                    error["node_index"] = path[1]
                expected.append(error)
            self.assertEqual(json.loads(body), {
                "schema_version": "skill2workflow-local-workflow-validation-0.1.0",
                "valid": False, "error_count": len(expected), "errors": expected, "truncated": False,
            })
            self.assertNotIn(b"private-graph-canary", body)
        finally:
            thread.join(timeout=4)
            self.assertFalse(thread.is_alive(), "local validation listener did not stop")
