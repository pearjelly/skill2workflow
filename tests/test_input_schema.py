import json
import sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow, validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.input_schema import (
    INPUT_SCHEMA_MAX_BYTES,
    InputSchemaValidationError,
    validate_input_schema_contract,
    validate_trigger_input,
)


class InputSchemaTests(TestCase):
    def test_nested_contract_errors_keep_diagnostic_order_and_caller_root(self):
        schema = {"type": "object", "unknown": None, "properties": {
            "size": {"type": "string", "maxLength": -1, "minLength": 3},
            "items": {"type": "array", "items": {"type": "integer", "minimum": True}},
        }, "required": ["absent"], "additionalProperties": 1}
        root = ["nodes", 2, "form_schema"]
        errors = validate_input_schema_contract(schema, path=root)
        self.assertEqual([(issue["code"], issue["path"][len(root):]) for issue in errors], [
            ("input_schema_keyword_unsupported", ["unknown"]),
            ("input_schema_keyword_invalid", ["properties", "size", "maxLength"]),
            ("input_schema_length_range_invalid", ["properties", "size"]),
            ("input_schema_keyword_invalid", ["properties", "items", "items", "minimum"]),
            ("input_schema_required_unknown", ["required"]),
            ("input_schema_additional_properties_invalid", ["additionalProperties"]),
        ])
        self.assertTrue(all(issue["path"][:len(root)] == root for issue in errors))

    def test_nested_input_failure_uses_required_then_closed_properties_then_value_order(self):
        child = {"type": "object", "properties": {"x/y": {"type": "string", "minLength": 2}},
                 "required": ["x/y"], "additionalProperties": False}
        schema = {"type": "object", "properties": {"items": {"type": "array", "items": child}}}
        for value, code, key in (({"z": 1}, "input_required", "x/y"), ({"x/y": 0, "z": 1}, "input_unknown_property", "z"),
                                 ({"x/y": "a"}, "input_string_too_short", "x/y")):
            with self.subTest(code=code), self.assertRaises(InputSchemaValidationError) as refused:
                validate_trigger_input(schema, {"items": [value, {"x/y": False}]})
            self.assertEqual((refused.exception.code, refused.exception.path), (code, ["input", "items", 0, key]))
            self.assertIn("/input/items/0/" + key.replace("/", "~1"), str(refused.exception))

    def test_nested_form_enum_distinguishes_booleans_from_numbers(self):
        expected = {"checks": [1, {"approved": False}]}
        schema = {"type": "object", "enum": [expected]}
        validate_trigger_input(schema, {"checks": [1.0, {"approved": False}]})
        for rejected in ({"checks": [True, {"approved": False}]}, {"checks": [1, {"approved": 0}]}):
            with self.subTest(rejected=rejected):
                with self.assertRaises(InputSchemaValidationError) as caught:
                    validate_trigger_input(schema, rejected)
                self.assertEqual(caught.exception.code, "input_enum")

    def test_integer_and_number_contracts_compare_large_integer_bounds_exactly(self):
        limit = 10**400 + 7
        for kind in ("integer", "number"):
            contract = {"type": kind, "minimum": -limit, "maximum": limit}
            schema = {"type": "object", "properties": {"amount": contract}}
            with self.subTest(kind=kind):
                self.assertEqual(validate_input_schema_contract(schema), [])
                for value in (-limit, limit - 1, limit):
                    validate_trigger_input(schema, {"amount": value})
                for value, code in ((limit + 1, "input_number_too_large"),
                                    (-limit - 1, "input_number_too_small")):
                    with self.assertRaises(InputSchemaValidationError) as refused:
                        validate_trigger_input(schema, {"amount": value})
                    self.assertEqual((refused.exception.code, refused.exception.path), (code, ["input", "amount"]))
                    self.assertNotIn(str(value), str(refused.exception))
                contract.update(minimum=limit + 1, maximum=limit)
                self.assertEqual([item["code"] for item in validate_input_schema_contract(schema)],
                                 ["input_schema_number_range_invalid"])

    def test_number_accepts_exact_integers_and_finite_floats_but_not_booleans(self):
        schema = {"type": "object", "properties": {"amount": {"type": "number"}}}
        for value in (10**400 + 1, -(10**400 + 1), 1.25, 1.0):
            validate_trigger_input(schema, {"amount": value})
        for value in (True, False, float("inf"), float("-inf"), float("nan")):
            with self.assertRaises(InputSchemaValidationError) as refused:
                validate_trigger_input(schema, {"amount": value})
            self.assertEqual(refused.exception.code, "input_type")
        schema["properties"]["amount"]["maximum"] = float(2**53)
        validate_trigger_input(schema, {"amount": 2**53})
        with self.assertRaises(InputSchemaValidationError) as refused:
            validate_trigger_input(schema, {"amount": 2**53 + 1})
        self.assertEqual(refused.exception.code, "input_number_too_large")
        schema["properties"]["amount"].update(type="integer", maximum=10**400)
        with self.assertRaises(InputSchemaValidationError) as refused:
            validate_trigger_input(schema, {"amount": 1.0})
        self.assertEqual(refused.exception.code, "input_type")
        schema["properties"]["amount"]["maximum"] = True
        self.assertEqual(validate_input_schema_contract(schema)[0]["code"], "input_schema_keyword_invalid")

    def test_local_preflight_reports_large_integer_bound_without_echoing_the_value(self):
        limit = 10**400 + 7
        workflow = _workflow()
        workflow["input_schema"] = _amount_schema(limit)
        with TemporaryDirectory() as tmp:
            path, payload = Path(tmp) / "workflow.json", Path(tmp) / "input.json"
            path.write_text(json.dumps(workflow), encoding="utf-8")
            for value, expected in ((limit + 1, 1), (limit, 0)):
                payload.write_text(json.dumps({"amount": value}), encoding="utf-8")
                args = ["preflight", str(path), "--input", str(payload)]
                for output_format in ("json", "text"):
                    out, err = StringIO(), StringIO()
                    with self.subTest(code=expected, output_format=output_format), redirect_stdout(out), redirect_stderr(err):
                        self.assertEqual(main(args + ["--format", output_format]), expected)
                    self.assertEqual(err.getvalue(), "")
                    self.assertNotIn(str(value), out.getvalue())
                    if output_format == "json":
                        report = json.loads(out.getvalue())
                        self.assertIs(report["ready"], expected == 0)
                        self.assertEqual(report["input"]["error_code"], "input_number_too_large" if expected else None)
                    elif expected:
                        self.assertIn('Use a number at or below the declared maximum at "/amount".', out.getvalue())

    def test_remote_release_preflight_and_trigger_preserve_the_exact_large_integer(self):
        from skill2workflow.service_client import (
            ServiceActionError, fetch_workflow_preflight, post_workflow_release, post_workflow_trigger,
        )
        from tests.test_http_json_admission import _runtime
        from tests.test_service import _service_config

        limit = 10**400 + 7
        workflow = _workflow()
        workflow["input_schema"] = _amount_schema(limit)
        workflow_id, version, key = workflow["workflow"]["id"], workflow["workflow"]["version"], "exact-numeric-input"
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            with _runtime(config) as (host, port):
                address = (f"http://{host}:{port}", config.auth_token_file)
                post_workflow_release(*address, workflow)
                target = (*address, workflow_id, version)
                for value, ready in ((limit + 1, False), (limit, True)):
                    report = fetch_workflow_preflight(*target, input_value={"amount": value}, input_present=True,
                                                      http_request_checks=True)
                    self.assertIs(report["ready"], ready)
                    self.assertEqual(report["input"]["error_code"], None if ready else "input_number_too_large")
                    self.assertNotIn(str(value), json.dumps(report))
                with self.assertRaises(ServiceActionError) as refused:
                    post_workflow_trigger(*target, idempotency_key=key, trigger_input={"amount": limit + 1})
                self.assertEqual(refused.exception.status_code, 400)
                self.assertNotIn(str(limit + 1), str(refused.exception))
                self.assertEqual(control.list_runs(), [])
                self.assertIsNone(control.store.lookup_trigger_idempotency(workflow_id, version, key))

                options = {"idempotency_key": key, "trigger_input": {"amount": limit}, "require_ready_http_request": True}
                accepted = post_workflow_trigger(*target, **options)
                replay = post_workflow_trigger(*target, **options)
                self.assertEqual(replay["run_id"], accepted["run_id"])
                self.assertEqual(accepted["run_status"], "completed")
                self.assertEqual(len(control.list_runs()), 1)
                saved = control.get_run(accepted["run_id"])["context"]["input"]["amount"]
                self.assertIs(type(saved), int)
                self.assertEqual(saved, limit)
                self.assertNotIn(str(limit), json.dumps(accepted))
                with self.assertRaises(ServiceActionError) as conflict:
                    post_workflow_trigger(*target, idempotency_key=key, trigger_input={"amount": limit - 1})
                self.assertEqual(conflict.exception.status_code, 409)
                self.assertEqual(len(control.list_runs()), 1)

    def test_contract_accepts_bounded_recursive_subset(self):
        schema = _input_schema()

        self.assertEqual(validate_input_schema_contract(schema), [])
        validate_trigger_input(
            schema,
            {"customer_id": "customer_123", "priority": "high", "count": 2},
        )

    def test_contract_rejects_unsupported_keywords_and_unbounded_shape(self):
        errors = validate_input_schema_contract(
            {
                "type": "object",
                "properties": {"name": {"type": "string", "pattern": ".*"}},
                "allOf": [],
            }
        )

        codes = {str(error["code"]) for error in errors}
        self.assertIn("input_schema_keyword_unsupported", codes)
        self.assertNotIn("input_schema_keyword_invalid", codes)

    def test_contract_rejects_oversized_schema_before_publication(self):
        schema = {
            "type": "object",
            "properties": {"payload": {"type": "string", "enum": ["x" * INPUT_SCHEMA_MAX_BYTES]}},
        }

        errors = validate_input_schema_contract(schema)

        self.assertIn("input_schema_too_large", {str(error["code"]) for error in errors})

    def test_runtime_rejects_missing_wrong_and_unknown_values_without_echoing_data(self):
        schema = _input_schema()
        cases = [
            ({"priority": "high"}, "input_required"),
            ({"customer_id": 123}, "input_type"),
            ({"customer_id": "sensitive-value", "unexpected": True}, "input_unknown_property"),
        ]
        for value, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(InputSchemaValidationError) as raised:
                    validate_trigger_input(schema, value)
                self.assertEqual(raised.exception.code, code)
                self.assertNotIn("sensitive-value", str(raised.exception))

    def test_publish_and_trigger_enforce_contract_before_sqlite_idempotency_claim(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            workflow = _workflow()
            control.publish_workflow(workflow)

            with self.assertRaisesRegex(ValueError, "wrong type"):
                control.trigger_workflow(
                    {
                        "workflow_id": "workflow_input_contract",
                        "version": "0.1.0",
                        "idempotency_key": "invalid-input-1",
                        "input": {"customer_id": 123},
                    }
                )

            self.assertEqual(control.list_runs(), [])
            with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection:
                self.assertEqual(
                    connection.execute("select count(*) from trigger_idempotency").fetchone()[0],
                    0,
                )

            result = control.trigger_workflow(
                {
                    "workflow_id": "workflow_input_contract",
                    "version": "0.1.0",
                    "idempotency_key": "valid-input-1",
                    "input": {"customer_id": "customer_123", "priority": "normal"},
                }
            )

        self.assertEqual(result["run_status"], "completed")

    def test_publish_rejects_malformed_input_schema(self):
        workflow = _workflow()
        workflow["input_schema"] = {"type": "string"}

        errors = validate_workflow_structured(workflow)

        self.assertIn("input_schema_root_invalid", {str(error["code"]) for error in errors})
        self.assertTrue(any("input_schema" in message for message in validate_workflow(workflow)))

    def test_workflows_without_input_schema_remain_compatible(self):
        workflow = _workflow()
        workflow.pop("input_schema")

        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            control.publish_workflow(workflow)
            result = control.trigger_workflow(
                {
                    "workflow_id": "workflow_input_contract",
                    "version": "0.1.0",
                    "input": {"legacy": "accepted"},
                }
            )

        self.assertEqual(result["run_status"], "completed")

    def test_contract_docs_and_roadmap_describe_the_boundary(self):
        root = Path(__file__).resolve().parents[1]
        contract_docs = (root / "docs" / "workflow-dsl-contract.md").read_text(encoding="utf-8")
        trigger_docs = (root / "docs" / "triggers.md").read_text(encoding="utf-8")
        roadmap = (root / "docs/loops/history.md").read_text(encoding="utf-8")

        self.assertIn("Declarative Trigger Input Contracts", contract_docs)
        self.assertIn("before SQLite idempotency claims", trigger_docs)
        self.assertIn("Loop 67: Declarative Trigger Input Contracts", roadmap)


def _input_schema():
    return {
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "minLength": 1},
            "priority": {"type": "string", "enum": ["high", "normal"]},
            "count": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["customer_id"],
        "additionalProperties": False,
    }


def _amount_schema(limit):
    return {"type": "object", "properties": {"amount": {"type": "number", "maximum": limit}},
            "required": ["amount"], "additionalProperties": False}


def _workflow():
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_input_contract",
            "name": "Input contract",
            "description": "Input contract test fixture",
            "version": "0.1.0",
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_end", "from": "start", "to": "end", "condition": None, "label": "next"}
        ],
        "input_schema": _input_schema(),
    }
