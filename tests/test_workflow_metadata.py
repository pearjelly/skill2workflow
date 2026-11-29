"""Workflow metadata admission without identity coercion or source mutation."""

import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow, validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.explain import build_workflow_explanation
from skill2workflow.preflight import build_workflow_preflight


ROOT = Path(__file__).resolve().parents[1]
MESSAGES = {
    "id": "workflow.id must be a non-empty string",
    "name": "workflow.name must be a non-empty string",
    "version": "workflow.version must be a non-empty string",
    "status": "workflow.status must be draft, published, or deprecated",
    "description": "workflow.description must be a string",
}


def workflow_fixture():
    return json.loads((ROOT / "examples/workflows/http-connector.workflow.json").read_text(encoding="utf-8"))


def finding(field):
    return {"code": "workflow_metadata_invalid", "message": MESSAGES[field],
            "path": ["workflow", field], "severity": "error"}


class WorkflowMetadataTests(TestCase):
    def test_declared_metadata_string_requirements_match_versioned_schema(self):
        schema = json.loads((ROOT / "schemas/workflow.schema.json").read_text(encoding="utf-8"))
        metadata = schema["$defs"]["workflow_metadata"]
        self.assertEqual(metadata["required"], ["id", "name", "version", "status"])
        for key in ("id", "name", "version"):
            self.assertEqual(metadata["properties"][key]["type"], "string")
            self.assertEqual(metadata["properties"][key]["minLength"], 1)
        self.assertEqual(metadata["properties"]["status"]["enum"], ["draft", "published", "deprecated"])
        self.assertEqual(metadata["properties"]["description"]["type"], "string")
        self.assertTrue(metadata["additionalProperties"])

    def test_required_metadata_strings_refuse_wrong_shapes_and_missing_values(self):
        for field in ("id", "name", "version"):
            for value in (None, "", False, 0, 7, 1.5, [], {"private-metadata-canary": 1}):
                with self.subTest(field=field, value=value):
                    workflow = workflow_fixture()
                    workflow["workflow"][field] = value
                    before = copy.deepcopy(workflow)
                    self.assertEqual(validate_workflow_structured(workflow), [finding(field)])
                    self.assertEqual(validate_workflow(workflow), [MESSAGES[field]])
                    self.assertEqual(workflow, before)
            with self.subTest(field=field, missing=True):
                workflow = workflow_fixture()
                del workflow["workflow"][field]
                self.assertEqual(validate_workflow_structured(workflow), [finding(field)])

    def test_status_and_optional_description_refuse_wrong_shapes_without_value_echo(self):
        for value in (None, "", False, 0, 7, [], {"private-metadata-canary": 1}, "private-metadata-canary"):
            with self.subTest(status=value):
                workflow = workflow_fixture()
                workflow["workflow"]["status"] = value
                self.assertEqual(validate_workflow_structured(workflow), [finding("status")])
        workflow = workflow_fixture()
        del workflow["workflow"]["status"]
        with self.subTest(status_missing=True):
            self.assertEqual(validate_workflow_structured(workflow), [finding("status")])
        for value in (None, False, 0, 7, [], {"private-metadata-canary": 1}):
            with self.subTest(description=value):
                workflow = workflow_fixture()
                workflow["workflow"]["description"] = value
                self.assertEqual(validate_workflow_structured(workflow), [finding("description")])

    def test_metadata_findings_aggregate_before_topology_and_keep_existing_code(self):
        workflow = workflow_fixture()
        for field in MESSAGES:
            workflow["workflow"][field] = {"private-metadata-canary": []}
        workflow["entry"] = "missing"
        errors = validate_workflow_structured(workflow)
        self.assertEqual(errors[:5], [finding(field) for field in MESSAGES])
        self.assertEqual(errors[5:6], [{
            "code": "entry_missing", "message": "workflow.entry must reference an existing node",
            "path": ["entry"], "severity": "error",
        }])
        self.assertNotIn("private-metadata-canary", json.dumps(errors))

    def test_valid_metadata_stays_literal_and_extra_fields_remain_open(self):
        for status in ("draft", "published", "deprecated"):
            for description in (None, "", "跨团队说明 🧭"):
                workflow = workflow_fixture()
                workflow["workflow"].update({
                    "id": " 流程 团队 ", "name": " 自定义名称 ", "version": "版本/2026-10-29", "status": status,
                    "extension": {"arbitrary": [False, 42, {"nested": None}]},
                })
                if description is None:
                    del workflow["workflow"]["description"]
                else:
                    workflow["workflow"]["description"] = description
                before = copy.deepcopy(workflow)
                with self.subTest(status=status, description=description):
                    self.assertEqual(validate_workflow_structured(workflow), [])
                    self.assertEqual(workflow, before)

    def test_cli_metadata_refusals_keep_both_formats_and_source_bytes(self):
        for field in MESSAGES:
            for format_name in ("text", "json"):
                with self.subTest(field=field, format=format_name), TemporaryDirectory() as tmp:
                    workflow = workflow_fixture()
                    workflow["workflow"][field] = {"private-metadata-canary": []}
                    source = Path(tmp) / "workflow.json"
                    original = json.dumps(workflow).encode("utf-8")
                    source.write_bytes(original)
                    output, error = StringIO(), StringIO()
                    with redirect_stdout(output), redirect_stderr(error):
                        self.assertEqual(main(["validate", str(source), "--format", format_name]), 1)
                    if format_name == "json":
                        self.assertEqual(error.getvalue(), "")
                        self.assertEqual(json.loads(output.getvalue()), {
                            "valid": False, "schema_version": "0.1.0", "errors": [finding(field)],
                        })
                    else:
                        self.assertEqual(output.getvalue(), "")
                        self.assertEqual(error.getvalue(), MESSAGES[field] + "\n")
                    self.assertNotIn("private-metadata-canary", output.getvalue() + error.getvalue())
                    self.assertEqual(source.read_bytes(), original)
                    self.assertEqual(list(Path(tmp).iterdir()), [source])

    def test_cli_run_refuses_metadata_before_creating_json_or_sqlite_state(self):
        for storage in ("json", "sqlite"):
            for field in MESSAGES:
                with self.subTest(storage=storage, field=field), TemporaryDirectory() as tmp:
                    workflow = workflow_fixture()  # A human gate precedes HTTP even in the negative control.
                    workflow["workflow"][field] = {"private-metadata-canary": []}
                    source, state = Path(tmp) / "workflow.json", Path(tmp) / "state"
                    source.write_text(json.dumps(workflow), encoding="utf-8")
                    output, error = StringIO(), StringIO()
                    with redirect_stdout(output), redirect_stderr(error):
                        self.assertEqual(main(["run", str(source), "--state-dir", str(state), "--storage", storage]), 1)
                    self.assertEqual(output.getvalue(), "")
                    self.assertEqual(error.getvalue(), MESSAGES[field] + "\n")
                    self.assertFalse(state.exists())

    def test_preflight_and_explanation_refuse_metadata_before_execution_side_effects(self):
        for field in MESSAGES:
            workflow = workflow_fixture()
            workflow["workflow"][field] = {"private-metadata-canary": []}
            for detailed in (False, True):
                with self.subTest(field=field, detailed=detailed), \
                     patch("skill2workflow.connectors._open_http_request") as transport, \
                     patch("skill2workflow.connectors._apply_http_credentials") as credentials:
                    with self.assertRaises(ValueError) as refusal:
                        build_workflow_preflight(workflow, http_mapping_checks=detailed)
                    self.assertEqual(str(refusal.exception), MESSAGES[field])
                    transport.assert_not_called()
                    credentials.assert_not_called()
            with self.subTest(field=field, explain=True):
                with self.assertRaises(ValueError) as refusal:
                    build_workflow_explanation(workflow)
                self.assertEqual(str(refusal.exception), MESSAGES[field])

    def test_publication_refuses_metadata_without_artifacts_records_runs_or_audit(self):
        for storage in ("json", "sqlite"):
            for field in MESSAGES:
                with self.subTest(storage=storage, field=field), TemporaryDirectory() as tmp:
                    control = LocalControlPlane(Path(tmp), storage=storage)
                    workflow = workflow_fixture()
                    workflow["workflow"][field] = {"private-metadata-canary": []}
                    with self.assertRaises(ValueError) as refusal:
                        control.publish_workflow(workflow)
                    self.assertEqual(str(refusal.exception), MESSAGES[field])
                    self.assertEqual(control.list_workflows(), [])
                    self.assertEqual(control.list_runs(), [])
                    self.assertEqual(control.list_audit_events(), [])
                    self.assertEqual(list(control.workflows_dir.rglob("*.json")), [])

    def test_publication_keeps_valid_string_identity_and_extended_metadata(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                workflow = workflow_fixture()
                workflow["workflow"].update({
                    "id": "流程 团队", "name": "自定义名称", "version": "版本/2026-10-29",
                    "extension": {"arbitrary": [False, 42]},
                })
                before = copy.deepcopy(workflow)
                record = control.publish_workflow(workflow)
                stored = control.get_workflow(workflow["workflow"]["id"], workflow["workflow"]["version"])
                self.assertEqual(record["workflow_id"], workflow["workflow"]["id"])
                self.assertEqual(record["version"], workflow["workflow"]["version"])
                self.assertEqual(workflow, before)
                expected = copy.deepcopy(workflow)
                expected["workflow"]["status"] = "published"
                self.assertEqual(stored, expected)
