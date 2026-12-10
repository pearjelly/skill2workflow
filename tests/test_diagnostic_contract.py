import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane


class DiagnosticContractTests(TestCase):
    def test_metadata_type_uses_one_diagnostic_in_each_profile_and_blocks_publish(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json"
        workflow = json.loads(source.read_bytes())
        workflow["workflow"]["id"] = False
        original = copy.deepcopy(workflow)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.json"
            path.write_text(json.dumps(workflow), encoding="utf-8")
            for flags, code, message in (
                ([], "workflow_field_invalid", "workflow.workflow.id does not match the documented JSON shape"),
                (["--legacy-diagnostics"], "workflow_metadata_invalid", "workflow.id must be a non-empty string"),
            ):
                with self.subTest(flags=flags), redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                    self.assertEqual(main(["validate", str(path), "--format", "json", *flags]), 1)
                    report = json.loads(stdout.getvalue())
                    self.assertFalse(report["valid"])
                    self.assertEqual(report["errors"], [
                        {"code": code, "message": message, "path": ["workflow", "id"], "severity": "error"}
                    ])
                    self.assertEqual(stderr.getvalue(), "")
            control = LocalControlPlane(Path(tmp) / "state", storage="sqlite")
            with self.assertRaises(ValueError):
                control.publish_workflow(workflow)
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(workflow, original)

    def test_legacy_diagnostics_distinguish_a_missing_node_from_a_malformed_edge(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/approval-flow.workflow.json"
        workflow = json.loads(source.read_bytes())
        workflow["edges"][0]["to"] = "missing_target"
        for legacy in (False, True):
            errors = validate_workflow_structured(workflow, legacy_diagnostics=legacy)
            self.assertEqual([issue["code"] for issue in errors], ["edge_target_missing", "transition_edge_missing"])
            edge = errors[0]
            self.assertEqual(edge["path"], ["edges", 0, "to"])
            self.assertEqual(edge["message"], f"{workflow['edges'][0]['id']}.to references missing node missing_target")
        workflow["edges"][0]["to"] = []
        errors = validate_workflow_structured(workflow, legacy_diagnostics=True)
        self.assertEqual(errors, [{"code": "edge_target_invalid", "path": ["edges", 0, "to"],
                                   "message": "edge.to must be a non-empty string", "severity": "error"}])

    def test_legacy_metadata_and_graph_shape_findings_keep_the_published_order(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/approval-flow.workflow.json"
        workflow = json.loads(source.read_bytes())
        workflow["workflow"]["status"] = ""
        workflow["state_schema"] = False
        workflow["nodes"][0]["title"] = None
        workflow["edges"][0]["to"] = ""
        errors = validate_workflow_structured(workflow, legacy_diagnostics=True)
        self.assertEqual([(e["code"], e["path"]) for e in errors], [
            ("workflow_metadata_invalid", ["workflow", "status"]), ("edge_target_invalid", ["edges", 0, "to"]),
            ("workflow_field_invalid", ["state_schema"]), ("node_title_invalid", ["nodes", 0, "title"]),
        ])

    def test_legacy_binding_credentials_are_reported_before_request_fields(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json"
        workflow = json.loads(source.read_bytes())
        index = next(i for i, node in enumerate(workflow["nodes"]) if node.get("connector", {}).get("id") == "http")
        binding = workflow["nodes"][index]["connector"]
        binding["credentials"] = False
        binding["request"]["url"] = 0
        errors = validate_workflow_structured(workflow, legacy_diagnostics=True)
        self.assertEqual([e["path"][3:] for e in errors], [["credentials"], ["request", "url"]])

    def test_newer_http_errors_still_appear_with_legacy_metadata_codes(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json"
        workflow = json.loads(source.read_bytes())
        workflow["workflow"]["id"] = False
        node = next(n for n in workflow["nodes"] if n.get("connector", {}).get("id") == "http")
        node["connector"]["request"]["method"] = False
        for legacy, metadata_code in ((False, "workflow_field_invalid"), (True, "workflow_metadata_invalid")):
            errors = validate_workflow_structured(workflow, legacy_diagnostics=legacy)
            self.assertEqual([(e["code"], e["path"]) for e in errors], [
                (metadata_code, ["workflow", "id"]),
                ("workflow_field_invalid", ["nodes", workflow["nodes"].index(node), "connector", "request", "method"]),
            ])
