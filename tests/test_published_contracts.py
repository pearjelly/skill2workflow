"""Published schema invariants and executable examples from the operator guides."""
from pathlib import Path
from scripts.package_smoke import _qualify_installed_skill_http_actions
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.parser import parse_skill_text
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import re
from tests.support.schemas import load_schema

ROOT = Path(__file__).resolve().parents[1]


class PublishedSchemaIdentityTests(TestCase):
    def test_shipped_filenames_keep_their_registered_ids_and_wire_versions(self):
        # Older contracts use .json IDs even though every file now ends in .schema.json.
        registered = {
            ".schema.json": (
                "audit-event-list-0.1.0", "audit-evidence-0.1.0",
                "audit-integrity-0.1.0", "backup-retention-plan-0.1.0",
                "backup-retention-policy-0.1.0", "control-snapshot-0.1.0",
                "local-schedule-dispatch-list-0.1.0", "local-schedule-list-0.1.0",
                "recurring-schedule-0.2.0", "recurring-schedule-create-0.1.0",
                "recurring-schedule-delete-0.1.0", "recurring-schedule-patch-0.1.0",
                "recurring-schedule-update-0.1.0", "remote-backup-inventory-0.1.0",
                "remote-backup-inventory-page-0.1.0", "remote-backup-retention-plan-0.1.0",
                "retention-policy-0.1.0", "retention-policy-0.3.0",
                "run-detail-0.1.0", "run-list-0.1.0",
                "run-list-0.2.0", "service-config-0.2.0",
                "state-backup-list-0.1.0", "state-backup-manifest-0.1.0",
                "state-layout-marker-0.1.0", "support-bundle-0.1.0",
                "workflow-bundle-0.1.0", "workflow-bundle-run-0.1.0",
                "workflow-bundle-summary-0.1.0", "workflow-preflight-0.1.0",
            ),
            ".json": (
                "backup-readiness-0.1.0", "operational-readiness-0.1.0",
                "recurring-schedule-action-0.1.0", "recurring-schedule-dispatch-list-0.1.0",
                "recurring-schedule-dispatch-page-0.1.0", "recurring-schedule-dispatch-review-0.1.0",
                "recurring-schedule-list-0.1.0", "retention-readiness-0.1.0",
                "run-audit-report-0.1.0", "runtime-info-0.1.0",
                "service-probe-0.1.0", "workflow-artifact-report-0.1.0",
                "workflow-bundle-diff-0.1.0", "workflow-diff-0.1.0",
                "workflow-explanation-0.1.0",
            ),
        }
        wire_versions = {
            "recurring-schedule-0.2.0": "skill2workflow-schedule-0.2.0",
            "service-config-0.2.0": "skill2workflow-service-0.2.0",
            "state-backup-manifest-0.1.0": "skill2workflow-state-backup-0.1.0",
        }
        for suffix, stems in registered.items():
            for stem in stems:
                with self.subTest(schema=stem):
                    schema = load_schema(stem + ".schema.json")
                    self.assertEqual(schema["$id"], f"https://skill2workflow.dev/schemas/{stem}{suffix}")
                    self.assertEqual(schema["properties"]["schema_version"]["const"],
                                     wire_versions.get(stem, "skill2workflow-" + stem))


class PublishedFieldContractTests(TestCase):
    def check_fields(self, stem, checks, assertion=None):
        """Check public fragment paths on the exported schema, identifying each failure."""
        schema = load_schema(stem + ".schema.json")
        compare = assertion or self.assertEqual
        for path, expected in checks:
            with self.subTest(schema=stem, path=path, expected=expected):
                value = schema
                for key in path.split("/"):
                    value = value[int(key)] if isinstance(value, list) else value[key]
                compare(expected, value)

    def test_closed_objects(self):
        for stem in (
            "state-backup-manifest-0.1.0", "workflow-bundle-0.1.0", "workflow-bundle-diff-0.1.0",
            "workflow-bundle-run-0.1.0", "workflow-bundle-summary-0.1.0", "recurring-schedule-0.2.0",
            "recurring-schedule-dispatch-review-0.1.0", "local-schedule-list-0.1.0",
            "local-schedule-dispatch-list-0.1.0", "recurring-schedule-create-0.1.0",
            "recurring-schedule-update-0.1.0", "recurring-schedule-delete-0.1.0",
            "recurring-schedule-patch-0.1.0", "recurring-schedule-dispatch-page-0.1.0", "service-config-0.2.0",
        ):
            with self.subTest(schema=stem, path="additionalProperties"):
                self.assertFalse(load_schema(stem + ".schema.json")["additionalProperties"])

    def test_report_windows_and_page_references(self):
        for stem, path, bound in (
            ("audit-evidence-0.1.0", "$defs/auditPage/properties/events/maxItems", 100),
            ("state-backup-list-0.1.0", "properties/backups/maxItems", 1000),
            ("state-backup-list-0.1.0", "$defs/window/properties/max_items/maximum", 1000),
            ("control-snapshot-0.1.0", "$defs/window/properties/max_items/minimum", 1),
            ("local-schedule-list-0.1.0", "$defs/window/properties/max_items/maximum", 1000),
            ("local-schedule-dispatch-list-0.1.0", "$defs/window/properties/max_items/minimum", 1),
            ("audit-event-list-0.1.0", "properties/events/maxItems", 100),
            ("audit-event-list-0.1.0", "$defs/window/properties/max_items/maximum", 100),
            ("run-detail-0.1.0", "properties/events/maxItems", 50),
            ("run-detail-0.1.0", "$defs/window/properties/max_events/maximum", 50),
            ("run-list-0.1.0", "properties/runs/maxItems", 100),
            ("run-list-0.2.0", "properties/runs/maxItems", 100),
            ("support-bundle-0.1.0", "$defs/runList/properties/runs/maxItems", 100),
        ):
            self.check_fields(stem, [(path, bound)])
        for stem in ("remote-backup-inventory-0.1.0", "remote-backup-inventory-page-0.1.0"):
            self.check_fields(stem, [("properties/backups/maxItems", 100), ("properties/window/$ref", "#/$defs/window")])

    def test_required_and_excluded_fields(self):
        for stem, path, field in (
            ("state-backup-list-0.1.0", "$defs/backup/properties", "path"),
            ("backup-retention-plan-0.1.0", "properties", "delete"),
            ("remote-backup-retention-plan-0.1.0", "properties", "name"),
            ("control-snapshot-0.1.0", "required", "window"),
            ("local-schedule-list-0.1.0", "$defs/schedule/properties", "trigger"),
            ("local-schedule-dispatch-list-0.1.0", "$defs/dispatch/properties", "owner_id"),
            ("service-config-0.2.0", "properties/runtime/required", "backup_parent_dir"),
            ("service-config-0.2.0", "properties/runtime/required", "recurring_dispatch_enabled"),
        ):
            self.check_fields(stem, [(path, field)], self.assertNotIn)
        for stem, fields in (
            ("control-snapshot-0.1.0", ["schema_version"]), ("operational-readiness-0.1.0", ["checks"]),
            ("retention-readiness-0.1.0", ["eligible", "preserved"]), ("service-probe-0.1.0", ["health", "readiness"]),
        ):
            self.check_fields(stem, [("required", field) for field in fields], self.assertIn)

    def test_backup_manifest_inventory_and_retention_plan(self):
        manifest = "state-backup-manifest-0.1.0"
        file_properties = "properties/files/items/properties/"
        self.check_fields(manifest, [
            ("properties/database_count/enum", [1, 3]),
            ("properties/state_layout_version/enum", ["skill2workflow-sqlite-layout-legacy-unversioned",
                                                      "skill2workflow-sqlite-layout-0.1.0", "skill2workflow-sqlite-layout-0.2.0"]),
            ("properties/scheduler_database_synthesized/type", "boolean"),
            (file_properties + "sha256/pattern", "^[0-9a-f]{64}$"),
        ])
        self.assertTrue(load_schema(manifest + ".schema.json")["properties"]["scheduler_leases_cleared"]["const"])
        self.check_fields(manifest, [(file_properties + "path/pattern", "workflows/"),
                                     (file_properties + "kind/enum", "state_layout")], self.assertIn)
        self.check_fields("state-backup-list-0.1.0", [("$defs/backup/properties/status/enum", ["valid", "invalid"])])
        self.check_fields("backup-retention-policy-0.1.0", [("properties/retention/properties/minimum_keep/maximum", 1000)])
        self.check_fields("backup-retention-plan-0.1.0", [("properties/blocking_reasons/items/enum", ["inventory_truncated"])])
        self.check_fields("remote-backup-retention-plan-0.1.0", [("properties/blocking_reasons/items/const", "inventory_truncated")])

    def test_committed_retention_policy_terminal_boundaries(self):
        def retention(version):
            path = ROOT / "schemas" / f"retention-policy-{version}.schema.json"
            return json.loads(path.read_bytes())["properties"]["retention"]

        with self.subTest(schema="retention-policy-0.1.0"):
            first = retention("0.1.0")
            self.assertFalse(first["additionalProperties"])
            fields = first["properties"]
            self.assertEqual(fields["terminal_run_statuses"]["prefixItems"][0]["const"], "completed")
            self.assertEqual(fields["terminal_dispatch_statuses"]["maxItems"], 4)
        with self.subTest(schema="retention-policy-0.2.0"):
            cancelled = retention("0.2.0")["properties"]["terminal_run_statuses"]
            self.assertEqual([item["const"] for item in cancelled["prefixItems"]], ["completed", "failed", "cancelled"])
            self.assertEqual(cancelled["minItems"], 3)
            self.assertEqual(cancelled["maxItems"], 3)
        with self.subTest(schema="retention-policy-0.3.0"):
            interrupted = retention("0.3.0")["properties"]["terminal_run_statuses"]
            self.assertEqual(interrupted["maxItems"], 4)
            self.assertEqual(interrupted["prefixItems"][-1]["const"], "interrupted")

    def test_recurrence_and_idempotency_fields(self):
        self.check_fields("recurring-schedule-0.2.0", [
            ("properties/schedule/properties/missed_run_policy/enum", ["latest", "skip"]),
            ("properties/schedule/properties/interval_seconds/minimum", 1),
            ("properties/trigger/properties/idempotency_key_prefix/pattern", "^[A-Za-z0-9_.:-]+$"),
            ("properties/trigger/properties/idempotency_key_prefix/maxLength", 102),
            ("allOf/0/then/properties/schedule/properties/id/maxLength", 102),
        ])

    def test_service_and_runtime_policy(self):
        self.check_fields("workflow", [
            ("$defs/policies/properties/default_timeout_ms/maximum", 86_400_000),
            ("$defs/retry_policy/properties/backoff_ms/maximum", 60_000),
            ("$defs/policies/properties/workflow_timeout_ms/maximum", 2_592_000_000),
            ("$defs/node/properties/timeout_ms/maximum", 86_400_000),
        ])
        self.check_fields("service-probe-0.1.0", [("properties/status/enum", ["ready", "not_ready", "unavailable"])])
        self.check_fields("service-config-0.2.0", [
            ("properties/auth/properties/provider/const", "bearer_token_file"),
            ("properties/credentials/properties/provider/const", "directory"),
            ("properties/runtime/properties/backup_parent_dir/type", "string"),
            ("properties/runtime/properties/recurring_dispatch_enabled", {"type": "boolean", "default": True}),
            ("properties/runtime/properties/http_allowed_origins/type", "array"),
            ("properties/runtime/properties/http_allowed_origins/maxItems", 32),
        ])
        runtime = load_schema("service-config-0.2.0.schema.json")["properties"]["runtime"]["properties"]
        self.assertTrue(runtime["http_allowed_origins"]["uniqueItems"])
        self.assertEqual(set(runtime["storage"]["enum"]), {"sqlite", "postgres"})


class BundleSummaryContractTests(TestCase):
    def test_standalone_schema_matches_the_saved_summary(self):
        from jsonschema import Draft202012Validator
        from skill2workflow.bundle_runs import bundle_run_summary
        from tests.test_reviewed_bundle import bundle_summary_state

        validate = Draft202012Validator(load_schema("workflow-bundle-summary-0.1.0.schema.json"))
        summary = bundle_run_summary(bundle_summary_state())
        validate.validate(summary)
        for key, wrong in (("run_id", "bad/id"), ("status", "other"), ("workflow_version", "")):
            with self.subTest(field=key):
                self.assertFalse(validate.is_valid({**summary, key: wrong}))


class BackupContractTests(TestCase):
    def test_manifest_schema_rejects_synthesized_versioned_scheduler_and_mismatched_file_kind(self):
        from jsonschema import Draft202012Validator
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION
        validate = Draft202012Validator(load_schema("state-backup-manifest-0.1.0.schema.json")).is_valid
        files = [{"path": name + ".sqlite3", "kind": "sqlite", "size_bytes": 0, "sha256": "0" * 64}
                 for name in ("runs", "control", "scheduler")]
        manifest = {"schema_version": "skill2workflow-state-backup-0.1.0",
                    "state_layout_version": SPLIT_STATE_LAYOUT_VERSION, "created_at": "2026-01-01T00:00:00Z",
                    "storage": "sqlite", "database_count": 3, "workflow_artifact_count": 0,
                    "scheduler_leases_cleared": True, "scheduler_database_synthesized": False, "files": files}
        self.assertTrue(validate(manifest))
        self.assertFalse(validate({**manifest, "scheduler_database_synthesized": True}))
        self.assertFalse(validate({**manifest, "files": [{**files[0], "kind": "workflow_artifact"}, *files[1:]]}))

    def test_workspace_backup_schema_bounds_members_by_kind(self):
        from jsonschema import Draft202012Validator
        from skill2workflow.domain.backup import MAX_CONNECTOR_INVENTORY_BYTES
        from skill2workflow.schedules import MAX_SCHEDULE_FILE_BYTES

        schema = load_schema("state-backup-manifest-0.2.0.schema.json")
        self.assertEqual(schema["properties"]["schema_version"]["const"], "skill2workflow-state-backup-0.2.0")
        validate = Draft202012Validator(schema["properties"]["files"]["items"]).is_valid
        for kind, path, limit in (("schedule", "schedules/计划.json", MAX_SCHEDULE_FILE_BYTES),
                                  ("connectors", "connectors.json", MAX_CONNECTOR_INVENTORY_BYTES)):
            with self.subTest(kind=kind):
                member = {"path": path, "kind": kind, "size_bytes": limit, "sha256": "0" * 64}
                self.assertTrue(validate(member))
                self.assertFalse(validate({**member, "size_bytes": limit + 1}))
                self.assertFalse(validate({**member, "path": "schedules/../connectors.json"}))
                self.assertFalse(validate({**member, "path": "state.sqlite3"}))


class MigrationContractTests(TestCase):
    def test_state_layout_marker_schema_matches_runtime_contract(self):
        schema = load_schema("state-layout-marker-0.1.0.schema.json")
        from skill2workflow.state_layout import MARKER
        self.assertEqual(schema["properties"], MARKER.json_schema()["properties"])
        self.assertEqual(
            schema["properties"]["state_layout_version"]["enum"],
            ["skill2workflow-sqlite-layout-0.1.0", "skill2workflow-sqlite-layout-0.2.0"],
        )
        self.assertEqual(
            schema["properties"]["service_initialized"]["type"],
            "boolean",
        )
        self.assertFalse(schema["additionalProperties"])


class ServiceConfigContractTests(TestCase):
    def test_generated_tenant_descriptor_is_an_optional_closed_schema_object(self):
        from skill2workflow.service_bootstrap import initialize_service_workspace
        schema = json.loads((ROOT / "schemas/service-config-0.2.0.schema.json").read_text(encoding="utf-8"))
        credentials = schema["properties"]["credentials"]
        field = "lark_tenant_access_token"
        self.assertNotIn(field, credentials["required"])
        self.assertFalse(credentials["additionalProperties"])
        with TemporaryDirectory() as tmp:
            for label, options in (("ordinary", {}), ("derived", {"lark_app_id": "cli_example",
                                      "lark_app_secret_handle": "source_handle"})):
                config = initialize_service_workspace(Path(tmp) / label, port=0, **options)
                actual = json.loads(Path(config["config_file"]).read_bytes())["credentials"]
                self.assertLessEqual(set(actual), set(credentials["properties"]))
                self.assertEqual(field in actual, bool(options))
                if options:
                    descriptor = credentials["properties"][field]
                    self.assertEqual(set(descriptor["type"]), {"object", "null"})
                    self.assertFalse(descriptor["additionalProperties"])
                    self.assertEqual(set(actual[field]), set(descriptor["required"]))
                    self.assertEqual(set(actual[field]), set(descriptor["properties"]))
                    handle = descriptor["properties"]["handle"]
                    self.assertEqual(handle, descriptor["properties"]["app_secret_handle"])
                    self.assertEqual(schema["$defs"][handle["$ref"].split("/")[-1]]["maxLength"], 128)
                    self.assertEqual(descriptor["properties"]["app_id"]["maxLength"], 256)

    def test_descriptor_field_patterns_exclude_controls_without_restricting_unicode_app_ids(self):
        schema = json.loads((ROOT / "schemas/service-config-0.2.0.schema.json").read_bytes())
        handle = schema["$defs"]["credentialHandle"]
        self.assertEqual((handle["type"], handle["minLength"], handle["maxLength"]), ("string", 1, 128))
        for name, valid in (("A", True), ("source.v2-1_test", True), ("2name", False),
                            ("a\n", False), ("a/b", False), ("a雪", False)):
            with self.subTest(name=name):
                self.assertEqual(bool(re.search(handle["pattern"], name)) and
                                 not re.search(handle["not"]["pattern"], name), valid)
        app_id = schema["properties"]["credentials"]["properties"]["lark_tenant_access_token"]["properties"]["app_id"]
        self.assertEqual((app_id["type"], app_id["minLength"], app_id["maxLength"]), ("string", 1, 256))
        self.assertNotRegex("示例-app", app_id["not"]["pattern"])
        for invalid in ("\r", "\n", "\x00"):
            self.assertRegex("id" + invalid, app_id["not"]["pattern"])

class SkillHttpActionContractTests(TestCase):
    def test_committed_example_places_http_actions_behind_approval(self):
        workflow = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_text(encoding='utf-8'))
        self.assertEqual([node['type'] for node in workflow['nodes'][1:5]], ['human_gate', 'tool_call', 'tool_call', 'step'])
        self.assertEqual(workflow['nodes'][2]['connector']['id'], 'http')
        self.assertEqual(workflow['nodes'][2]['connector']['request']['response_mode'], 'metadata')
        self.assertEqual(workflow['nodes'][3]['connector']['id'], 'http_assert')

class SkillInputSchemaContractTests(TestCase):
    def test_example_declares_required_typed_inputs_without_changing_http_authority(self):
        source = (ROOT / 'examples/skills/http-action-flow/SKILL.md').read_text(encoding='utf-8')
        workflow = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_text(encoding='utf-8'))
        self.assertIn('<!-- skill2workflow: input_schema ', source)
        self.assertEqual(workflow['input_schema']['required'], ['record_id', 'title'])
        self.assertFalse(workflow['input_schema']['additionalProperties'])
        self.assertEqual(workflow['nodes'][1]['type'], 'human_gate')
        self.assertEqual(workflow['nodes'][2]['connector']['request']['response_mode'], 'metadata')

    def test_installed_gate_rejects_incomplete_http_action_evidence(self):
        for count in (4, 7, 9):
            result = json.dumps({'ok': True, 'installed': True, 'cases_verified': count})
            with self.subTest(count=count), patch('scripts.package_smoke._run', return_value=result):
                if count != 9:
                    with self.assertRaisesRegex(RuntimeError, 'qualification failed'):
                        _qualify_installed_skill_http_actions(ROOT, Path('/test/skill2workflow'), Path('/test'))
                else:
                    self.assertTrue(_qualify_installed_skill_http_actions(ROOT, Path('/test/skill2workflow'), Path('/test')))


class SkillWorkflowVersionContractTests(TestCase):
    def test_complete_documented_skill_compiles_with_the_intended_identity_version_and_gate(self):
        guide = (ROOT / 'docs/skill-workflow-versions.md').read_text(encoding='utf-8')
        source = guide.split('```markdown\n', 1)[1].split('```', 1)[0]
        workflow = compile_ir_to_workflow(parse_skill_text(source))
        self.assertEqual(workflow['workflow']['id'], 'workflow_team_review')
        self.assertEqual(workflow['workflow']['version'], '0.1.0')
        self.assertEqual(workflow['nodes'][1]['type'], 'human_gate')
        next_version = compile_ir_to_workflow(parse_skill_text(source.replace('workflow_version 0.1.0', 'workflow_version 0.2.0')))
        self.assertEqual(next_version['workflow']['id'], workflow['workflow']['id'])
        self.assertEqual(next_version['workflow']['version'], '0.2.0')


class WorkflowExplanationContractTests(TestCase):
    def test_local_node_page_contract_is_distinct_and_reachable_after_a_canvas_refusal(self):
        from skill2workflow.explanation_page import PAGE_SIZE, MAX_PAGE_GRAPH_EDGES, MAX_PAGE_GRAPH_NODES, build_explanation_page
        from tests.test_explain import _workflow
        name = "workflow-explanation-page-0.1.0.schema.json"
        schema = load_schema(name)
        report = build_explanation_page(_workflow(), 1)
        self.assertEqual(schema["properties"]["schema_version"]["const"], report["schema_version"])
        self.assertEqual(set(schema["required"]), set(report))
        self.assertEqual(set(schema["$defs"]["node"]["required"]), set(report["nodes"][0]))
        review_index = schema["properties"]["review_index"]
        if "$ref" in review_index:
            review_index = schema["$defs"][review_index["$ref"].split("/")[-1]]
        self.assertEqual(set(review_index["required"]), set(report["review_index"]))
        self.assertEqual(schema["properties"]["page_size"]["const"], PAGE_SIZE)
        self.assertEqual(schema["properties"]["node_count"]["maximum"], MAX_PAGE_GRAPH_NODES)
        self.assertEqual(schema["properties"]["edge_count"]["maximum"], MAX_PAGE_GRAPH_EDGES)
        guide = (ROOT / "docs/workflow-explanation.md").read_text()
        self.assertIn(name, guide)
        self.assertIn("--expected-workflow-checksum", guide)
        self.assertIn("explain --skill SKILL.md --node-page 1", (ROOT / "docs/authoring.md").read_text())


class WorkflowPreflightContractTests(TestCase):
    def test_request_profile_schema_and_release_scope_are_documented(self):
        from skill2workflow.preflight import HTTP_REQUEST_PREFLIGHT_ISSUES
        schema = load_schema('workflow-preflight-0.3.0.schema.json')
        from jsonschema import Draft202012Validator
        validator = Draft202012Validator(schema)
        properties = schema["properties"]
        check = validator.evolve(schema=properties["http_requests"]["items"])
        issues = validator.evolve(schema=properties["issues"]["items"])
        for status, (code, path) in HTTP_REQUEST_PREFLIGHT_ISSUES.items():
            with self.subTest(status=status):
                self.assertTrue(check.is_valid({"node_id": "n", "status": status}))
                issue = {"node_id": "n", "code": code, "path": list(path), "severity": "error"}
                self.assertTrue(issues.is_valid(issue))
                self.assertFalse(issues.is_valid(dict(issue, path=["unrelated"])))
        self.assertTrue(check.is_valid({"node_id": "n", "status": "configured"}))
        self.assertFalse(check.is_valid({"node_id": "n", "status": "unrecognized"}))
        self.assertTrue(issues.is_valid({"node_id": None, "code": "input_invalid", "path": [], "severity": "error"}))
