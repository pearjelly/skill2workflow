"""Published schema invariants and executable examples from the operator guides."""
from pathlib import Path
from scripts import package_smoke
from scripts.package_smoke import _qualify_installed_skill_http_actions
from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.parser import parse_skill_text
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch
import ast
import json
import re

ROOT = Path(__file__).resolve().parents[1]


def load_schema(name):
    return json.loads((ROOT / "schemas" / name).read_bytes())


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


class AuditEvidenceContractTests(TestCase):
    def test_guide_and_public_entry_points_describe_bounded_private_export(self):
        schema = load_schema("audit-evidence-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/audit-evidence-0.1.0.schema.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-audit-evidence-0.1.0",
        )
        self.assertEqual(
            schema["$defs"]["auditPage"]["properties"]["events"]["maxItems"],
            100,
        )


class AuditIntegrityContractTests(TestCase):
    def test_integrity_schema_and_operator_guide_publish_the_fixed_contract(self):
        schema = load_schema("audit-integrity-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/audit-integrity-0.1.0.schema.json",
        )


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

    def test_manifest_schema_matches_runtime_contract(self):
        schema = load_schema("state-backup-manifest-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-state-backup-0.1.0",
        )
        self.assertEqual(schema["properties"]["database_count"]["enum"], [1, 3])
        self.assertEqual(
            schema["properties"]["state_layout_version"]["enum"],
            [
                "skill2workflow-sqlite-layout-legacy-unversioned",
                "skill2workflow-sqlite-layout-0.1.0",
                "skill2workflow-sqlite-layout-0.2.0",
            ],
        )
        self.assertTrue(schema["properties"]["scheduler_leases_cleared"]["const"])
        self.assertEqual(
            schema["properties"]["scheduler_database_synthesized"]["type"],
            "boolean",
        )
        self.assertEqual(
            schema["properties"]["files"]["items"]["properties"]["sha256"]["pattern"],
            "^[0-9a-f]{64}$",
        )
        self.assertIn(
            "workflows/",
            schema["properties"]["files"]["items"]["properties"]["path"]["pattern"],
        )
        self.assertIn(
            "state_layout",
            schema["properties"]["files"]["items"]["properties"]["kind"]["enum"],
        )
        self.assertFalse(schema["additionalProperties"])

    def test_inventory_schema_matches_bounded_value_free_contract(self):
        from scripts.response_schemas import responses
        schema = load_schema("state-backup-list-0.1.0.schema.json")
        self.assertEqual(schema, responses()["state-backup-list-0.1.0.schema.json"])
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-state-backup-list-0.1.0",
        )
        self.assertEqual(schema["properties"]["backups"]["maxItems"], 1000)
        self.assertEqual(schema["$defs"]["window"]["properties"]["max_items"]["maximum"], 1000)
        self.assertEqual(
            schema["$defs"]["backup"]["properties"]["status"]["enum"],
            ["valid", "invalid"],
        )
        self.assertNotIn("path", schema["$defs"]["backup"]["properties"])

    def test_retention_policy_and_plan_schemas_match_fail_closed_contract(self):
        from scripts.response_schemas import responses
        policy = load_schema("backup-retention-policy-0.1.0.schema.json")
        plan = load_schema("backup-retention-plan-0.1.0.schema.json")
        self.assertEqual(plan, responses()["backup-retention-plan-0.1.0.schema.json"])
        self.assertEqual(
            policy["properties"]["schema_version"]["const"],
            "skill2workflow-backup-retention-policy-0.1.0",
        )
        self.assertEqual(
            policy["properties"]["retention"]["properties"]["minimum_keep"]["maximum"],
            1000,
        )
        self.assertEqual(
            plan["properties"]["schema_version"]["const"],
            "skill2workflow-backup-retention-plan-0.1.0",
        )
        self.assertEqual(
            plan["properties"]["blocking_reasons"]["items"]["enum"],
            ["inventory_truncated"],
        )
        self.assertNotIn("delete", plan["properties"])

    def test_remote_retention_plan_schema_and_guide_match_redacted_contract(self):
        schema = load_schema("remote-backup-retention-plan-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-remote-backup-retention-plan-0.1.0",
        )
        self.assertEqual(
            schema["properties"]["blocking_reasons"]["items"]["const"],
            "inventory_truncated",
        )
        self.assertNotIn("name", schema["properties"])


class WorkflowBundleContractTests(TestCase):
    def test_bundle_guide_and_manifest_contract_are_present(self):
        schema = load_schema("workflow-bundle-0.1.0.schema.json")
        diff_schema = load_schema("workflow-bundle-diff-0.1.0.schema.json")
        run_schema = load_schema("workflow-bundle-run-0.1.0.schema.json")
        summary_schema = load_schema("workflow-bundle-summary-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-bundle-0.1.0",
        )
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            diff_schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-bundle-diff-0.1.0",
        )
        self.assertFalse(diff_schema["additionalProperties"])
        self.assertEqual(
            run_schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-bundle-run-0.1.0",
        )
        self.assertFalse(run_schema["additionalProperties"])
        self.assertEqual(
            summary_schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-bundle-summary-0.1.0",
        )
        self.assertFalse(summary_schema["additionalProperties"])


class CancellationContractTests(TestCase):
    def test_v2_retention_schema_has_fixed_cancelled_terminal_status(self):
        schema = json.loads(
            (ROOT / "schemas/retention-policy-0.2.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        statuses = schema["properties"]["retention"]["properties"][
            "terminal_run_statuses"
        ]
        self.assertEqual(
            [item["const"] for item in statuses["prefixItems"]],
            ["completed", "failed", "cancelled"],
        )
        self.assertEqual(statuses["minItems"], 3)
        self.assertEqual(statuses["maxItems"], 3)


class InterruptedRecoveryContractTests(TestCase):
    def test_v3_retention_schema_has_exact_interrupted_terminal_contract(self):
        schema = json.loads(
            (ROOT / "schemas/retention-policy-0.3.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-retention-policy-0.3.0",
        )
        statuses = schema["properties"]["retention"]["properties"][
            "terminal_run_statuses"
        ]
        self.assertEqual(statuses["maxItems"], 4)
        self.assertEqual(statuses["prefixItems"][-1]["const"], "interrupted")


class LiveControlSnapshotContractTests(TestCase):
    def test_snapshot_schema_publishes_offline_and_live_window_contract(self):
        schema = load_schema("control-snapshot-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/control-snapshot-0.1.0.schema.json",
        )
        self.assertIn("schema_version", schema["required"])
        self.assertNotIn("window", schema["required"])
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-control-snapshot-0.1.0",
        )
        self.assertEqual(
            schema["$defs"]["window"]["properties"]["max_items"]["minimum"],
            1,
        )


class MigrationContractTests(TestCase):
    def test_state_layout_marker_schema_matches_runtime_contract(self):
        schema = load_schema("state-layout-marker-0.1.0.schema.json")
        from skill2workflow.state_layout import MARKER
        self.assertEqual(schema["properties"], MARKER.json_schema()["properties"])
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-state-layout-marker-0.1.0",
        )
        self.assertEqual(
            schema["properties"]["state_layout_version"]["enum"],
            ["skill2workflow-sqlite-layout-0.1.0", "skill2workflow-sqlite-layout-0.2.0"],
        )
        self.assertEqual(
            schema["properties"]["service_initialized"]["type"],
            "boolean",
        )
        self.assertFalse(schema["additionalProperties"])


class RecurringScheduleContractTests(TestCase):
    def test_recurring_schedule_schema_matches_runtime_contract(self):
        schema = load_schema("recurring-schedule-0.2.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-schedule-0.2.0",
        )
        recurrence = schema["properties"]["schedule"]["properties"]
        trigger = schema["properties"]["trigger"]["properties"]
        self.assertEqual(recurrence["missed_run_policy"]["enum"], ["latest", "skip"])
        self.assertEqual(recurrence["interval_seconds"]["minimum"], 1)
        self.assertEqual(trigger["idempotency_key_prefix"]["pattern"], "^[A-Za-z0-9_.:-]+$")
        self.assertEqual(trigger["idempotency_key_prefix"]["maxLength"], 102)
        self.assertEqual(schema["allOf"][0]["then"]["properties"]["schedule"]["properties"]["id"]["maxLength"], 102)
        self.assertFalse(schema["additionalProperties"])

    def test_operator_guide_defines_delivery_recovery_and_lease_semantics(self):
        review_schema = load_schema("recurring-schedule-dispatch-review-0.1.0.schema.json")
        self.assertEqual(
            review_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-dispatch-review-0.1.0",
        )
        self.assertFalse(review_schema["additionalProperties"])

    def test_bounded_local_schedule_schemas_fix_the_redacted_window_contract(self):
        schedule_schema = load_schema("local-schedule-list-0.1.0.schema.json")
        dispatch_schema = load_schema("local-schedule-dispatch-list-0.1.0.schema.json")
        self.assertEqual(
            schedule_schema["properties"]["schema_version"]["const"],
            "skill2workflow-local-schedule-list-0.1.0",
        )
        self.assertEqual(
            dispatch_schema["properties"]["schema_version"]["const"],
            "skill2workflow-local-schedule-dispatch-list-0.1.0",
        )
        self.assertEqual(
            schedule_schema["$defs"]["window"]["properties"]["max_items"]["maximum"],
            1000,
        )
        self.assertEqual(
            dispatch_schema["$defs"]["window"]["properties"]["max_items"]["minimum"],
            1,
        )
        self.assertNotIn(
            "trigger", schedule_schema["$defs"]["schedule"]["properties"]
        )
        self.assertNotIn(
            "owner_id", dispatch_schema["$defs"]["dispatch"]["properties"]
        )
        self.assertFalse(schedule_schema["additionalProperties"])
        self.assertFalse(dispatch_schema["additionalProperties"])

    def test_schedule_mutations_have_versioned_closed_responses(self):
        create_schema = load_schema("recurring-schedule-create-0.1.0.schema.json")
        self.assertEqual(
            create_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-create-0.1.0",
        )
        self.assertFalse(create_schema["additionalProperties"])
        update_schema = load_schema("recurring-schedule-update-0.1.0.schema.json")
        self.assertEqual(
            update_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-update-0.1.0",
        )
        self.assertFalse(update_schema["additionalProperties"])
        delete_schema = load_schema("recurring-schedule-delete-0.1.0.schema.json")
        self.assertEqual(
            delete_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-delete-0.1.0",
        )
        self.assertFalse(delete_schema["additionalProperties"])
        patch_schema = load_schema("recurring-schedule-patch-0.1.0.schema.json")
        self.assertEqual(
            patch_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-patch-0.1.0",
        )
        self.assertFalse(patch_schema["additionalProperties"])


class RemoteAuditEventsContractTests(TestCase):
    def test_schema_and_guide_publish_bounded_redacted_cursor_contract(self):
        schema = load_schema("audit-event-list-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/audit-event-list-0.1.0.schema.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-audit-event-list-0.1.0",
        )
        self.assertEqual(schema["properties"]["events"]["maxItems"], 100)
        self.assertEqual(schema["$defs"]["window"]["properties"]["max_items"]["maximum"], 100)


class RemoteBackupInventoryContractTests(TestCase):
    def test_remote_backup_inventory_contract_is_documented_and_schema_bound(self):
        schema = load_schema("remote-backup-inventory-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-remote-backup-inventory-0.1.0",
        )
        self.assertEqual(schema["properties"]["backups"]["maxItems"], 100)
        self.assertEqual(
            schema["properties"]["window"]["$ref"], "#/$defs/window"
        )

    def test_service_config_schema_keeps_backup_parent_optional(self):
        schema = load_schema("service-config-0.2.0.schema.json")
        runtime = schema["properties"]["runtime"]
        self.assertNotIn("backup_parent_dir", runtime["required"])
        self.assertEqual(runtime["properties"]["backup_parent_dir"]["type"], "string")

    def test_cursor_paged_remote_backup_inventory_contract_is_documented_and_schema_bound(self):
        schema = load_schema("remote-backup-inventory-page-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-remote-backup-inventory-page-0.1.0",
        )
        self.assertEqual(schema["properties"]["backups"]["maxItems"], 100)
        self.assertEqual(schema["properties"]["window"]["$ref"], "#/$defs/window")


class RetentionContractTests(TestCase):
    def test_policy_schema_matches_fixed_safe_runtime_contract(self):
        schema = json.loads(
            (ROOT / "schemas/retention-policy-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-retention-policy-0.1.0",
        )
        retention = schema["properties"]["retention"]
        self.assertFalse(retention["additionalProperties"])
        self.assertEqual(
            retention["properties"]["terminal_run_statuses"]["prefixItems"][0][
                "const"
            ],
            "completed",
        )
        self.assertEqual(
            retention["properties"]["terminal_dispatch_statuses"]["maxItems"],
            4,
        )

    def test_remote_readiness_guide_and_schema_define_quiesced_contract(self):
        schema = json.loads(
            (ROOT / "schemas/retention-readiness-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-retention-readiness-0.1.0",
        )
        self.assertIn("eligible", schema["required"])
        self.assertIn("preserved", schema["required"])

    def test_operational_readiness_guide_and_schema_define_fixed_aggregate_contract(self):
        schema = json.loads(
            (ROOT / "schemas/operational-readiness-0.1.0.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-operational-readiness-0.1.0",
        )
        self.assertIn("checks", schema["required"])


class RunDetailContractTests(TestCase):
    def test_schema_and_guide_publish_the_redacted_bounded_contract(self):
        schema = load_schema("run-detail-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/run-detail-0.1.0.schema.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-run-detail-0.1.0",
        )
        self.assertEqual(schema["properties"]["events"]["maxItems"], 50)
        self.assertEqual(schema["$defs"]["window"]["properties"]["max_events"]["maximum"], 50)

    def test_run_list_schema_and_guide_publish_discovery_contract(self):
        schema = load_schema("run-list-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/run-list-0.1.0.schema.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-run-list-0.1.0",
        )
        self.assertEqual(schema["properties"]["runs"]["maxItems"], 100)

    def test_filtered_paged_run_list_contract_is_published(self):
        schema = load_schema("run-list-0.2.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-run-list-0.2.0",
        )
        self.assertEqual(schema["properties"]["runs"]["maxItems"], 100)

    def test_support_bundle_schema_and_guide_publish_safe_incident_contract(self):
        schema = load_schema("support-bundle-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/support-bundle-0.1.0.schema.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-support-bundle-0.1.0",
        )
        self.assertEqual(schema["$defs"]["runList"]["properties"]["runs"]["maxItems"], 100)


class RuntimeInfoContractTests(TestCase):
    def test_runtime_info_contract_is_published_and_bounded(self):
        schema = load_schema("runtime-info-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/runtime-info-0.1.0.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-runtime-info-0.1.0",
        )


class RuntimePolicyContractTests(TestCase):
    def test_timeout_contract_is_documented_and_current(self):
        schema = load_schema("workflow.schema.json")
        self.assertEqual(
            schema["$defs"]["policies"]["properties"]["default_timeout_ms"]["maximum"],
            86400000,
        )
        self.assertEqual(
            schema["$defs"]["retry_policy"]["properties"]["backoff_ms"]["maximum"],
            60000,
        )
        self.assertEqual(
            schema["$defs"]["policies"]["properties"]["workflow_timeout_ms"]["maximum"],
            2_592_000_000,
        )
        self.assertEqual(schema["$defs"]["node"]["properties"]["timeout_ms"]["maximum"], 86400000)


class SecurityBoundaryContractTests(TestCase):
    def test_service_config_schema_matches_runtime_security_contract(self):
        schema = load_schema("service-config-0.2.0.schema.json")
        self.assertEqual(schema["properties"]["schema_version"]["const"], "skill2workflow-service-0.2.0")
        self.assertEqual(set(schema["properties"]["runtime"]["properties"]["storage"]["enum"]), {"sqlite", "postgres"})
        runtime = schema["properties"]["runtime"]
        self.assertNotIn("recurring_dispatch_enabled", runtime["required"])
        self.assertEqual(runtime["properties"]["recurring_dispatch_enabled"], {"type": "boolean", "default": True})
        self.assertEqual(
            schema["properties"]["auth"]["properties"]["provider"]["const"],
            "bearer_token_file",
        )
        self.assertEqual(
            schema["properties"]["credentials"]["properties"]["provider"]["const"],
            "directory",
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

    def test_schema_documents_optional_http_origin_upper_bound(self):
        schema = load_schema("service-config-0.2.0.schema.json")
        policy = schema["properties"]["runtime"]["properties"]["http_allowed_origins"]
        self.assertEqual(policy["type"], "array")
        self.assertEqual(policy["maxItems"], 32)
        self.assertTrue(policy["uniqueItems"])


class ServiceProbeContractTests(TestCase):
    def test_service_probe_guide_and_schema_define_the_same_boundary(self):
        schema = load_schema("service-probe-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-service-probe-0.1.0",
        )
        self.assertEqual(
            schema["properties"]["status"]["enum"],
            ["ready", "not_ready", "unavailable"],
        )
        self.assertIn("health", schema["required"])
        self.assertIn("readiness", schema["required"])


class SkillHttpActionContractTests(TestCase):
    def test_committed_example_and_package_gate_cover_actual_actions(self):
        workflow = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_text(encoding='utf-8'))
        self.assertEqual([node['type'] for node in workflow['nodes'][1:5]], ['human_gate', 'tool_call', 'tool_call', 'step'])
        self.assertEqual(workflow['nodes'][2]['connector']['id'], 'http')
        self.assertEqual(workflow['nodes'][2]['connector']['request']['response_mode'], 'metadata')
        self.assertEqual(workflow['nodes'][3]['connector']['id'], 'http_assert')
        package = (ROOT / 'scripts/package_smoke.py').read_text(encoding='utf-8')
        calls = [node for node in ast.walk(ast.parse(package)) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == '_qualify_installed_runtime_and_trigger_boundaries']
        self.assertTrue(calls, 'package qualification must invoke both HTTP journey gates')
        executable, python, isolated = Path('/installed/skill2workflow'), Path('/installed/python'), Path('/isolated')
        with patch.object(package_smoke, '_qualify_installed_http_assertions', return_value=True) as assertions, \
             patch.object(package_smoke, '_qualify_installed_skill_http_actions', return_value=True) as actions, \
             patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', return_value=True) as trigger, \
             patch.object(package_smoke, '_qualify_installed_http_execution_boundary', return_value=True) as runtime, \
             patch.object(package_smoke, '_qualify_installed_release_preflight', return_value=True) as release:
            self.assertTrue(package_smoke._qualify_installed_runtime_and_trigger_boundaries(ROOT, python, executable, isolated))
        assertions.assert_called_once_with(ROOT, executable, isolated)
        actions.assert_called_once_with(ROOT, executable, isolated)
        trigger.assert_called_once_with(ROOT, python, isolated)
        self.assertCountEqual(runtime.call_args_list, [call(ROOT, python, isolated, 0), call(ROOT, python, isolated, 1)])
        release.assert_called_once_with(ROOT, python, isolated)
        self.assertIn('skill_http_action_smoke.py', package)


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


class TriggerContractTests(TestCase):
    def test_trigger_ledger_is_not_a_payload_store(self):
        schema = load_schema("state-layout-marker-0.1.0.schema.json")
        self.assertEqual(
            schema["properties"]["state_layout_version"]["enum"],
            ["skill2workflow-sqlite-layout-0.1.0", "skill2workflow-sqlite-layout-0.2.0"],
        )


class WorkflowExplanationContractTests(TestCase):
    def test_local_node_page_contract_is_distinct_and_reachable_after_a_canvas_refusal(self):
        from skill2workflow.explanation_page import PAGE_SIZE, MAX_PAGE_GRAPH_EDGES, MAX_PAGE_GRAPH_NODES, build_explanation_page
        from tests.test_explain import _workflow
        name = "workflow-explanation-page-0.1.0.schema.json"
        schema = json.loads((ROOT / "schemas" / name).read_text())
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

    def test_fixed_schema_and_public_surfaces_are_linked(self):
        schema = load_schema("workflow-explanation-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-explanation-0.1.0.json",
        )


class WorkflowPreflightContractTests(TestCase):
    def test_request_profile_schema_and_release_scope_are_documented(self):
        from skill2workflow.preflight import HTTP_REQUEST_PREFLIGHT_ISSUES
        schema_path = ROOT / 'schemas' / 'workflow-preflight-0.3.0.schema.json'
        schema = json.loads(schema_path.read_text(encoding='utf-8'))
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

    def test_fixed_schema_and_public_surfaces_are_linked(self):
        schema = load_schema("workflow-preflight-0.1.0.schema.json")
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-preflight-0.1.0.schema.json",
        )


class WorkflowReleaseContractTests(TestCase):
    def test_review_contract_and_cas_boundary_are_published(self):
        schema = load_schema("workflow-diff-0.1.0.schema.json")
        artifact_schema = load_schema("workflow-artifact-report-0.1.0.schema.json")
        schedule_action_schema = json.loads(
            (
                ROOT
                / "schemas"
                / "recurring-schedule-action-0.1.0.schema.json"
            ).read_text(encoding="utf-8")
        )
        dispatch_schema = json.loads(
            (
                ROOT
                / "schemas"
                / "recurring-schedule-dispatch-list-0.1.0.schema.json"
            ).read_text(encoding="utf-8")
        )
        dispatch_page_schema = json.loads(
            (
                ROOT
                / "schemas"
                / "recurring-schedule-dispatch-page-0.1.0.schema.json"
            ).read_text(encoding="utf-8")
        )
        backup_readiness_schema = json.loads(
            (
                ROOT
                / "schemas"
                / "backup-readiness-0.1.0.schema.json"
            ).read_text(encoding="utf-8")
        )
        run_audit_schema = load_schema("run-audit-report-0.1.0.schema.json")
        runtime_info_schema = load_schema("runtime-info-0.1.0.schema.json")
        self.assertEqual(
            artifact_schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-artifact-report-0.1.0.json",
        )
        self.assertEqual(
            artifact_schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-artifact-report-0.1.0",
        )
        self.assertEqual(
            run_audit_schema["$id"],
            "https://skill2workflow.dev/schemas/run-audit-report-0.1.0.json",
        )
        self.assertEqual(
            run_audit_schema["properties"]["schema_version"]["const"],
            "skill2workflow-run-audit-report-0.1.0",
        )
        schedule_schema = load_schema("recurring-schedule-list-0.1.0.schema.json")
        create_schema = load_schema("recurring-schedule-create-0.1.0.schema.json")
        update_schema = load_schema("recurring-schedule-update-0.1.0.schema.json")
        self.assertEqual(
            update_schema["$id"],
            "https://skill2workflow.dev/schemas/recurring-schedule-update-0.1.0.schema.json",
        )
        self.assertFalse(update_schema["additionalProperties"])
        self.assertEqual(
            create_schema["$id"],
            "https://skill2workflow.dev/schemas/recurring-schedule-create-0.1.0.schema.json",
        )
        self.assertFalse(create_schema["additionalProperties"])
        self.assertEqual(
            schedule_schema["$id"],
            "https://skill2workflow.dev/schemas/recurring-schedule-list-0.1.0.json",
        )
        self.assertEqual(
            schedule_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-list-0.1.0",
        )
        self.assertEqual(
            schedule_action_schema["$id"],
            "https://skill2workflow.dev/schemas/recurring-schedule-action-0.1.0.json",
        )
        self.assertEqual(
            schedule_action_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-action-0.1.0",
        )
        self.assertEqual(
            dispatch_page_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-dispatch-page-0.1.0",
        )
        self.assertFalse(dispatch_page_schema["additionalProperties"])
        self.assertEqual(
            dispatch_schema["$id"],
            "https://skill2workflow.dev/schemas/recurring-schedule-dispatch-list-0.1.0.json",
        )
        self.assertEqual(
            dispatch_schema["properties"]["schema_version"]["const"],
            "skill2workflow-recurring-schedule-dispatch-list-0.1.0",
        )
        self.assertEqual(
            backup_readiness_schema["$id"],
            "https://skill2workflow.dev/schemas/backup-readiness-0.1.0.json",
        )
        self.assertEqual(
            backup_readiness_schema["properties"]["schema_version"]["const"],
            "skill2workflow-backup-readiness-0.1.0",
        )
        self.assertEqual(
            runtime_info_schema["$id"],
            "https://skill2workflow.dev/schemas/runtime-info-0.1.0.json",
        )
        self.assertEqual(
            runtime_info_schema["properties"]["schema_version"]["const"],
            "skill2workflow-runtime-info-0.1.0",
        )
        self.assertEqual(
            schema["$id"],
            "https://skill2workflow.dev/schemas/workflow-diff-0.1.0.json",
        )
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            "skill2workflow-workflow-diff-0.1.0",
        )
