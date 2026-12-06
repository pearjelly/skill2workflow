import json
from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.lark_task_connector_smoke import run_lark_task_connector_smoke


class LarkTaskConnectorSmokeTests(ArtifactJourneyTests):
    def test_lark_task_connector_smoke_runs_explicit_dry_run_package(self):
        result = self.run_journey(run_lark_task_connector_smoke, "lark-task-connector")
        docs = self.artifact_documents(result, "audit", files=("workflow", "run", "snapshot", "connectors", "trigger_response"))
        audit_events = docs["audit"]
        self.assert_lark_dry_run(result, "workflow_lark_task_connector_smoke",
                                 ["assignee_open_id", "description", "due_at", "title"])
        encoded_result = json.dumps(result, ensure_ascii=False)
        encoded_audit = json.dumps(audit_events, ensure_ascii=False)
        self.assertNotIn("local-lark-secret", encoded_result)
        self.assertNotIn("local-lark-secret", encoded_audit)
        self.assertNotIn("Renewal risk follow-up", encoded_audit)
        self.assertNotIn("Customer ACME needs executive review", encoded_audit)
        self.assertNotIn("ou_lark_task_owner", encoded_audit)
        self.assertNotIn("2026-07-09T09:00:00Z", encoded_audit)
