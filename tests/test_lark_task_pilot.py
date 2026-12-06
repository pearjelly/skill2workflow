import json
from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.lark_task_pilot import (
    build_lark_task_pilot_workflow,
    run_lark_task_pilot,
)


class LarkTaskPilotTests(ArtifactJourneyTests):
    def test_lark_task_pilot_workflow_builder_keeps_dry_run_default(self):
        workflow = build_lark_task_pilot_workflow()
        node = next(item for item in workflow["nodes"] if item["id"] == "create_lark_task")

        self.assertEqual(workflow["workflow"]["id"], "workflow_lark_task_pilot")
        self.assertEqual(workflow["workflow"]["version"], "0.1.0")
        self.assertEqual(node["connector"]["mode"], "dry_run")
        self.assertEqual(
            node["description"],
            "Validate a Lark/Feishu owner follow-up task request without calling the live API.",
        )

    def test_lark_task_pilot_workflow_builder_can_create_separate_live_artifact(self):
        workflow = build_lark_task_pilot_workflow(
            mode="live",
            workflow_id="workflow_controlled_lark_pilot",
            workflow_version="0.1.0",
            workflow_name="controlled-lark-task-sales-renewal-pilot",
        )
        node = next(item for item in workflow["nodes"] if item["id"] == "create_lark_task")

        self.assertEqual(workflow["workflow"]["id"], "workflow_controlled_lark_pilot")
        self.assertEqual(workflow["workflow"]["name"], "controlled-lark-task-sales-renewal-pilot")
        self.assertEqual(node["connector"]["mode"], "live")
        self.assertNotIn("dry-run", node["description"])

    def test_lark_task_pilot_workflow_builder_propagates_non_default_version(self):
        workflow = build_lark_task_pilot_workflow(workflow_version="9.8.7")

        self.assertEqual(workflow["workflow"]["version"], "9.8.7")

    def test_lark_task_pilot_workflow_builder_rejects_unknown_mode(self):
        with self.assertRaisesRegex(ValueError, "mode must be dry_run or live"):
            build_lark_task_pilot_workflow(mode="other")

    def test_lark_task_pilot_runs_sales_renewal_flow_with_control_gate(self):
        result = self.run_journey(run_lark_task_pilot, "lark-task-pilot")
        docs = self.artifact_documents(result, "workflow", "run", "audit",
                                       files=("trigger_response", "snapshot", "litegraph_overlay", "connectors"))
        workflow, run_state, audit_events = docs["workflow"], docs["run"], docs["audit"]
        self.assert_lark_dry_run(result, "workflow_lark_task_pilot", ["account_name", "due_at", "owner_open_id", "renewal_risk"])
        self.assertEqual(result["scenario"]["id"], "sales_renewal_risk_followup")
        self.assertEqual(result["gate_summary"], {"node_id": "review_renewal_risk", "resumed": True, "approved": True})
        self.assertEqual(result["trigger_summary"]["source"], "local-webhook")
        self.assertEqual(
            result["trigger_summary"]["input_keys"],
            ["account_id", "account_name", "due_at", "owner_open_id", "renewal_risk"],
        )

        node_ids = [node["id"] for node in workflow["nodes"]]
        self.assertEqual(node_ids, ["start", "review_renewal_risk", "create_lark_task", "failure", "end"])
        create_node = next(node for node in workflow["nodes"] if node["id"] == "create_lark_task")
        self.assertEqual(create_node["connector"]["id"], "lark_task")
        self.assertEqual(create_node["connector"]["operation"], "create_task")
        self.assertEqual(create_node["connector"]["mode"], "dry_run")

        self.assertEqual(run_state["node_results"]["review_renewal_risk"]["status"], "approved")
        connector_node_result = run_state["node_results"]["create_lark_task"]
        encoded_connector_result = json.dumps(connector_node_result, ensure_ascii=False)
        encoded_audit = json.dumps(audit_events, ensure_ascii=False)
        for raw_value in (
            "ACME Global",
            "High renewal risk because executive sponsor changed",
            "ou_lark_task_owner",
            "2026-08-15T09:00:00Z",
            "local-lark-secret",
        ):
            self.assertNotIn(raw_value, encoded_connector_result)
            self.assertNotIn(raw_value, encoded_audit)

        self.assertIn("run_waiting", [event["type"] for event in audit_events])
        self.assertIn("run_resumed", [event["type"] for event in audit_events])
        self.assertIn("connector_completed", [event["type"] for event in audit_events])
