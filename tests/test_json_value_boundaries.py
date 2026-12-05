"""Finite UTF-8 JSON admission before durable state and outbound JSON."""

import json
import math
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import cli
from skill2workflow.artifact_io import encode_workflow_artifact
from skill2workflow.compiler import validate_workflow_structured
from skill2workflow.connectors import ConnectorExecutionError, execute_connector
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.triggers import normalize_trigger_request


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_ERROR = {"code": "workflow_invalid", "message": "workflow document must be finite UTF-8 JSON",
                  "path": [], "severity": "error"}


def workflow_fixture():
    return json.loads((ROOT / "examples/workflows/approval-flow.workflow.json").read_text(encoding="utf-8"))


def http_node(body):
    return {"id": "call_http", "type": "tool_call", "connector": {
        "id": "http", "kind": "http", "request": {
            "method": "POST", "url": "http://127.0.0.1:1/not-called", "body": body,
        },
    }}


class JsonValueBoundaryTests(TestCase):
    def test_workflow_refuses_nonfinite_or_unencodable_values_without_echo_or_mutation(self):
        for value in (math.nan, math.inf, -math.inf, "private-value-canary\ud800",
                      {"private-key-canary\ud800": "safe"}):
            for location in ("extension", "workflow", "node"):
                with self.subTest(kind=type(value).__name__, location=location):
                    workflow = workflow_fixture()
                    parent = workflow if location == "extension" else workflow["workflow"] if location == "workflow" else workflow["nodes"][0]
                    parent["extra"] = {"private-field-canary": value}
                    before = json.dumps(workflow, ensure_ascii=True)
                    self.assertEqual(validate_workflow_structured(workflow), [WORKFLOW_ERROR])
                    self.assertEqual(json.dumps(workflow, ensure_ascii=True), before)
                    self.assertNotIn("private-", json.dumps(validate_workflow_structured(workflow)))

    def test_workflow_refuses_cycles_and_unsupported_objects_but_keeps_aliases(self):
        for value in (object(), {"unsupported"}, b"binary"):
            workflow = workflow_fixture()
            workflow["extra"] = value
            with self.subTest(kind=type(value).__name__):
                self.assertEqual(validate_workflow_structured(workflow), [WORKFLOW_ERROR])
                self.assertIs(workflow["extra"], value)
        workflow = workflow_fixture()
        workflow["extra"] = workflow
        with self.subTest(cycle=True):
            self.assertEqual(validate_workflow_structured(workflow), [WORKFLOW_ERROR])
            self.assertIs(workflow["extra"], workflow)
        workflow = workflow_fixture()
        shared = {"finite": [1, 1.5, None, "🧭"]}
        workflow["extra"] = [shared, shared]
        self.assertEqual(validate_workflow_structured(workflow), [])
        self.assertIs(workflow["extra"][0], workflow["extra"][1])

    def test_existing_input_schema_finite_errors_keep_their_code_and_path(self):
        workflow = workflow_fixture()
        workflow["input_schema"] = {"type": "object", "properties": {"amount": {"type": "number", "minimum": math.nan}}}
        self.assertEqual(validate_workflow_structured(workflow), [{
            "code": "input_schema_invalid", "message": "input_schema must be finite JSON",
            "path": ["input_schema"], "severity": "error",
        }])

    def test_cli_refuses_nonfinite_literals_and_surrogates_before_run_or_publication(self):
        for value in (math.nan, math.inf, -math.inf, "private-value-canary\ud800",
                      {"private-key-canary\ud800": "safe"}):
            with TemporaryDirectory() as tmp:
                root, source = Path(tmp), Path(tmp) / "workflow.json"
                workflow = workflow_fixture()
                workflow["extra"] = value
                original = json.dumps(workflow, ensure_ascii=True).encode("utf-8")
                source.write_bytes(original)
                for command, storage in (("validate", "json"), ("run", "json"), ("run", "sqlite"),
                                         ("publish", "json"), ("publish", "sqlite")):
                    with self.subTest(kind=type(value).__name__, command=command, storage=storage):
                        state = root / (command + "-" + storage)
                        args = [command, str(source)]
                        args.extend(["--format", "json"] if command == "validate" else ["--state-dir", str(state), "--storage", storage])
                        output, error = StringIO(), StringIO()
                        with redirect_stdout(output), redirect_stderr(error):
                            status = cli.main(args)
                        self.assertEqual(status, 1)
                        self.assertEqual(output.getvalue(), "")
                        self.assertIn("JSON document must be", error.getvalue())
                        self.assertNotIn("private-", error.getvalue())
                        self.assertNotIn("Traceback", error.getvalue())
                        self.assertFalse(state.exists())
                        self.assertEqual(source.read_bytes(), original)

    def test_overflow_number_is_refused_but_number_like_strings_and_unicode_stay_valid(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "workflow.json"
            workflow = workflow_fixture()
            workflow["extra"] = "PUBLIC_OVERFLOW_NUMBER"
            raw = json.dumps(workflow).replace('"PUBLIC_OVERFLOW_NUMBER"', '1e400')
            source.write_text(raw, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "JSON document must be"):
                cli._load_json(source)
            workflow["extra"] = {"NaN": ["NaN", "Infinity", "🧭", -0.0, 1e308, 9007199254740993]}
            original = json.dumps(workflow, ensure_ascii=True).encode()
            source.write_bytes(original)
            loaded = cli._load_json(source)
            self.assertEqual(loaded, workflow)
            self.assertEqual(math.copysign(1, loaded["extra"]["NaN"][3]), -1)
            self.assertEqual(validate_workflow_structured(loaded), [])
            self.assertEqual(source.read_bytes(), original)

    def test_artifact_refuses_nonstandard_json_and_keeps_finite_output_bytes(self):
        for value in (math.nan, math.inf, -math.inf, "private-value-canary\ud800", object()):
            with self.subTest(kind=type(value).__name__):
                with self.assertRaisesRegex(ValueError, "^workflow artifact must be") as refusal:
                    encode_workflow_artifact({"extra": value})
                self.assertNotIn("private-", str(refusal.exception))
        value = {"ordered": {"z": "🧭", "a": [None, False, 1.5, 9007199254740993]}, "NaN": "Infinity"}
        self.assertEqual(encode_workflow_artifact(value), json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))

    def test_trigger_rejects_nonfinite_without_echo_and_preserves_legacy_key_copy(self):
        base = {"workflow_id": "workflow_test", "version": "0.1.0"}
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "^trigger input must be JSON serializable") as refusal:
                    normalize_trigger_request(dict(base, input={"private-key-canary": [value]}))
                self.assertNotIn("private-", str(refusal.exception))
        # The prior canonical sorter already rejects mixed str/int key sets.
        # Keep each actually supported legacy shape, without widening it here.
        payload = {1: "legacy numeric key"}
        self.assertEqual(normalize_trigger_request(dict(base, input=payload))["input"], {"1": payload[1]})
        self.assertIn(1, payload)
        international = {"国际": [False, None, "🧭", 9007199254740993]}
        self.assertEqual(normalize_trigger_request(dict(base, input=international))["input"], international)

    def test_bad_trigger_does_not_consume_key_or_create_run_and_same_key_can_retry(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                workflow = workflow_fixture()
                record = control.publish_workflow(workflow)
                before = control.list_audit_events()
                request = {"workflow_id": record["workflow_id"], "version": record["version"],
                           "source": "finite-json-test", "idempotency_key": "retry-after-invalid",
                           "input": {"private-key-canary": math.nan}}
                with self.assertRaises(ValueError):
                    control.trigger_workflow(request)
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(control.list_audit_events(), before)
                request["input"] = {"value": 1}
                response = control.trigger_workflow(request)
                self.assertEqual(response["run_status"], "waiting")
                self.assertEqual(len(control.list_runs()), 1)

    def test_invalid_workflow_publication_has_no_artifact_record_run_or_audit(self):
        for storage in ("json", "sqlite"):
            for value in (math.nan, "private-value-canary\ud800"):
                with self.subTest(storage=storage, kind=type(value).__name__), TemporaryDirectory() as tmp:
                    control = LocalControlPlane(Path(tmp), storage=storage)
                    workflow = workflow_fixture()
                    workflow["extra"] = value
                    with self.assertRaisesRegex(ValueError, "^workflow document must be finite UTF-8 JSON$"):
                        control.publish_workflow(workflow)
                    self.assertEqual(control.list_workflows(), [])
                    self.assertEqual(control.list_runs(), [])
                    self.assertEqual(control.list_audit_events(), [])
                    self.assertEqual(list(control.workflows_dir.rglob("*.json")), [])

    def test_http_nonfinite_body_is_refused_before_credentials_or_transport(self):
        for value in (math.nan, math.inf, -math.inf):
            for mapped in (False, True):
                node = http_node({} if mapped else {"private-key-canary": value})
                context = None
                if mapped:
                    node["connector"]["request"]["input_mapping"] = [{"from": "/input/value", "to": "/body/value"}]
                    context = {"input": {"value": value}}
                with self.subTest(value=value, mapped=mapped), \
                     patch("skill2workflow.connectors._apply_http_credentials", side_effect=AssertionError("credentials reached")) as credentials, \
                     patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError("network reached")) as transport:
                    with self.assertRaisesRegex(ConnectorExecutionError, "^http connector request.body must be JSON serializable$"):
                        execute_connector(node, context=context)
                    credentials.assert_not_called()
                    transport.assert_not_called()

    def test_http_finite_body_bytes_are_unchanged(self):
        class Response(BytesIO):
            status = 200
            headers = {"Content-Type": "application/json"}

        body = {"国际": [False, None, 1.5, 9007199254740993], "NaN": "Infinity"}
        with patch("skill2workflow.connectors._open_http_request", return_value=Response(b"{}")) as transport:
            result = execute_connector(http_node(body))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(transport.call_args.args[0].data, json.dumps(body, ensure_ascii=False).encode("utf-8"))
