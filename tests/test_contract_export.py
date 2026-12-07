from hashlib import sha256
import json
from shutil import copyfile
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.api.app import create_app
from tests.support.schemas import load_schema


class ExportedContractTests(TestCase):
    def test_stdlib_workspace_catalog_matches_every_versioned_runtime_model_in_order(self):
        from skill2workflow.domain.schema import workflow_schema
        from skill2workflow.example_skills import EXAMPLE_WORKFLOW_NAMES

        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as directory:
            checkout = Path(directory) / "catalog"
            for relative in ("scripts/workspace_catalog.py", "src/skill2workflow/__init__.py",
                             "src/skill2workflow/example_skills.py", "src/skill2workflow/domain/__init__.py",
                             "src/skill2workflow/domain/node_types.py"):
                destination = checkout / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                copyfile(root / relative, destination)
            output = subprocess.check_output(
                [sys.executable, "-I", "-S", str(checkout / "scripts/workspace_catalog.py")], cwd=directory,
            )
        types = {}
        for version in ("0.1.0", "0.2.0", "0.3.0"):
            node = workflow_schema(version)["$defs"]["node"]
            types[version] = list(node["discriminator"]["mapping"]) if "discriminator" in node else node["properties"]["type"]["enum"]
        self.assertEqual(json.loads(output), {"examples": list(EXAMPLE_WORKFLOW_NAMES), "nodeTypes": types})

    def test_standalone_contracts_export_to_an_independent_directory(self):
        from skill2workflow.api.__main__ import openapi_bytes
        from scripts.export_contracts import CHECKOUT_PROJECTIONS
        from scripts.response_schemas import responses

        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "contracts"
            result = subprocess.run([sys.executable, str(root / "scripts/export_contracts.py"),
                                     "--output-directory", str(destination)],
                                    cwd=temporary, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((destination / "openapi.json").read_bytes(), openapi_bytes())
            for name, contract in responses().items():
                with self.subTest(name=name):
                    self.assertEqual(json.loads((destination / name).read_bytes()), contract)
            for name in ("workflow.schema.json", "service-config-0.2.0.schema.json", "skill-compile-diagnostic-0.1.0.schema.json"):
                self.assertEqual((destination / name).read_bytes(), (root / "schemas" / name).read_bytes())
            for name in (
                "state-backup-manifest-0.1.0", "state-backup-manifest-0.2.0", "state-layout-marker-0.1.0",
                "recurring-schedule-0.2.0", "recurring-schedule-0.3.0", "backup-retention-policy-0.1.0",
                "retention-policy-0.1.0", "retention-policy-0.2.0", "retention-policy-0.3.0",
                "draft-diff-0.1.0", "workflow-bundle-diff-0.1.0", "workflow-bundle-diff-0.2.0",
                "workflow-0.2.0", "workflow-0.3.0",
            ):
                filename = name + ".schema.json"
                self.assertTrue((destination / filename).is_file())
                self.assertNotIn(filename, CHECKOUT_PROJECTIONS)
            inventory = "".join(f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                                for path in sorted(destination.glob("*.schema.json")))
            expected = sha256(inventory.encode("utf-8")).hexdigest() + "\n"
            self.assertEqual((destination / "standalone.sha256").read_text(), expected)
            self.assertEqual((root / "schemas/standalone.sha256").read_text(), expected)

    def test_verified_export_refuses_stale_checkout_before_writing_artifacts(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from shutil import copytree
        from unittest.mock import patch
        from scripts import export_contracts as exporter

        with TemporaryDirectory() as directory:
            checkout = Path(directory)
            schemas = copytree(exporter.SCHEMA_DIRECTORY, checkout / "schemas")
            destination = checkout / "public-contracts"
            (schemas / "openapi.sha256").write_text("outdated\n")
            command = ["export_contracts", "--verify-before-export", "--output-directory", str(destination)]
            with patch.object(exporter, "SCHEMA_DIRECTORY", schemas), patch.object(exporter, "ROOT", checkout), \
                 patch.object(sys, "argv", command), redirect_stderr(StringIO()) as errors:
                self.assertEqual(exporter.main(), 1)
            self.assertEqual(errors.getvalue(), "contract export is out of date: schemas/openapi.sha256\n")
            self.assertFalse(destination.exists())

    def test_local_diff_contracts_use_the_same_structural_change_model_as_the_api(self):
        from scripts.diff_schemas import workflow_diff_files
        from skill2workflow.domain.mutations import StructuralChanges

        change_model = StructuralChanges.model_json_schema()["properties"]
        for name, payload in workflow_diff_files():
            with self.subTest(name=name):
                definitions = json.loads(payload)["$defs"]
                changes = definitions["changes"]["properties"]
                self.assertEqual(changes.keys(), change_model.keys())
                self.assertEqual(changes["sections"]["items"], change_model["sections"]["items"])

    def test_retention_policy_versions_publish_and_enforce_the_same_terminal_sets(self):
        from skill2workflow.domain.requests import RETENTION_POLICY
        from skill2workflow.retention import normalize_retention_policy
        from jsonschema import Draft202012Validator
        from tests.support.schemas import load_schema
        for minor, runs in enumerate((["completed", "failed"], ["completed", "failed", "cancelled"],
                                      ["completed", "failed", "cancelled", "interrupted"]), start=1):
            version = f"0.{minor}.0"
            schema = load_schema(f"retention-policy-{version}.schema.json")
            policy = {"schema_version": "skill2workflow-retention-policy-" + version, "retention": {
                "delete_before": "2030-01-01T01:00:00+01:00", "terminal_run_statuses": runs,
                "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"]}}
            validator = Draft202012Validator(schema)
            self.assertTrue(validator.is_valid(policy))
            self.assertEqual(normalize_retention_policy(policy)["retention"]["delete_before"], "2030-01-01T00:00:00+00:00")
            RETENTION_POLICY.parse({"policy": policy}, "retention policy invalid")
            policy["retention"]["terminal_run_statuses"] = list(reversed(runs))
            self.assertFalse(validator.is_valid(policy))
            with self.subTest(version=version), self.assertRaises(ValueError):
                RETENTION_POLICY.parse({"policy": policy}, "retention policy invalid")

    def test_published_openapi_matches_runtime_including_execution_and_authoring(self):
        import hashlib
        from skill2workflow.api.__main__ import openapi_bytes
        wire = openapi_bytes()
        stored = (Path(__file__).resolve().parents[1] / "schemas/openapi.sha256").read_text().strip()
        self.assertEqual(hashlib.sha256(wire).hexdigest(), stored)
        schema = json.loads(wire)
        self.assertEqual(schema["openapi"], "3.1.0")
        for path in ("/api/v1/skill-compiles", "/api/v1/triggers/{workflow_id}/{version}", "/api/v1/workflow-validations"):
            self.assertIn("requestBody", schema["paths"][path]["post"])
        self.assertIn("bearer", schema["components"]["securitySchemes"]["Bearer"]["scheme"])

    def test_offline_openapi_export_matches_the_service_and_works_without_a_listener(self):
        import subprocess
        import sys
        completed = subprocess.run([sys.executable, "-m", "skill2workflow.api"], capture_output=True, check=True)
        self.assertEqual(json.loads(completed.stdout), create_app().openapi())

    def test_read_only_definition_excludes_actions_inputs_and_credential_handles(self):
        from fastapi.testclient import TestClient
        from tempfile import TemporaryDirectory
        from tests.test_service import _service_config, _approval_workflow, AUTH_TOKEN
        from skill2workflow.service import RuntimeService
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            dsl = _approval_workflow()
            dsl["nodes"][0]["metadata"] = {"sensitive": "not-shared"}
            runtime.control_plane.publish_workflow(dsl)
            path = "/api/v1/workflow-definitions/workflow_service_approval/0.1.0"
            with TestClient(create_app(runtime)) as http:
                self.assertEqual(http.get(path).status_code, 401)
                response = http.get(path, headers={"Authorization": "Bearer " + AUTH_TOKEN})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["entry"], dsl["entry"])
                self.assertNotIn("not-shared", response.text)
                self.assertEqual(http.get("/examples/workflows/approval-flow.workflow.json").status_code, 200)

    def test_v3_node_kinds_inherit_the_same_field_contract(self):
        from skill2workflow.domain.schema import workflow_schema
        from jsonschema import Draft202012Validator
        schema = workflow_schema("0.3.0")
        variants = schema["$defs"]["node"]["oneOf"]
        for variant in variants:
            definition = schema["$defs"][variant["$ref"].split("/")[-1]]
            self.assertIn({"$ref": "#/$defs/node_fields"}, definition["allOf"])
            self.assertNotIn("timeout_ms", definition["properties"])
        common = schema["$defs"]["node_fields"]
        self.assertIn("id", common["required"])
        self.assertEqual(common["properties"]["timeout_ms"]["maximum"], 86400000)
        Draft202012Validator.check_schema(schema)

    def test_dag_node_schema_rejects_missing_or_unbounded_fanout_before_execution(self):
        from pydantic import ValidationError
        from skill2workflow.domain.dsl import WorkflowV3
        from tests.test_dag_runner import dag
        from jsonschema import Draft202012Validator
        schema = Draft202012Validator(WorkflowV3.model_json_schema(by_alias=True))
        for group, field, invalid in (("parallel", "branches", [5]), ("parallel", "max_concurrency", 65),
                                      ("for_each", "max_items", 0), ("for_each", "items", "/credentials/key")):
            flow = dag(group)
            self.assertTrue(schema.is_valid(flow))
            flow["nodes"][1][field] = invalid
            with self.subTest(group=group, field=field):
                self.assertFalse(schema.is_valid(flow))
                with self.assertRaises(ValidationError):
                    WorkflowV3.model_validate(flow)

    def test_explicit_tool_output_contract_agrees_with_public_dsl(self):
        from jsonschema import Draft202012Validator
        from skill2workflow.compiler import validate_workflow_structured
        from skill2workflow.domain.schema import workflow_schema
        from tests.test_dag_runner import dag
        flow = dag()
        published = Draft202012Validator(workflow_schema("0.3.0"))
        for schema, valid in (({"type": "object"}, True), ({"type": "string"}, False),
                              ({"type": "object", "properties": {"item": {"type": "missing"}}}, False)):
            with self.subTest(schema=schema):
                flow["nodes"][2]["output_schema"] = schema
                self.assertEqual(published.is_valid(flow), valid)
                issues = validate_workflow_structured(flow)
                self.assertEqual(not issues, valid)
                if issues:
                    self.assertEqual(issues[0]["path"][:3], ["nodes", 2, "output_schema"])

    def test_all_published_dsl_schemas_are_versioned_projections_with_stable_anchors(self):
        from skill2workflow.domain.schema import workflow_schema
        from jsonschema import Draft202012Validator
        for version in ("0.1.0", "0.2.0", "0.3.0"):
            with self.subTest(version=version):
                filename = "workflow.schema.json" if version == "0.1.0" else f"workflow-{version}.schema.json"
                schema = workflow_schema(version)
                self.assertEqual(load_schema(filename), schema)
                self.assertEqual(schema["$id"], f"https://skill2workflow.dev/schemas/workflow-{version}.json")
                for anchor in ("workflow_metadata", "node", "edge", "connector_binding", "policies",
                               "retry_policy", "input_schema", "input_schema_node"):
                    self.assertIn(anchor, schema["$defs"])
                Draft202012Validator.check_schema(schema)
