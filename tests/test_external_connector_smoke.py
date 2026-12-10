import json
from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.external_connector_smoke import run_external_connector_smoke


class ExternalConnectorSmokeTests(ArtifactJourneyTests):
    def test_external_connector_smoke_runs_explicit_local_fixture(self):
        result = self.run_journey(run_external_connector_smoke, "external-connector")
        docs = self.artifact_documents(result, "audit", files=("workflow", "run", "snapshot"))
        audit_events = docs["audit"]
        self.assert_connector_run(result, "workflow_external_connector_smoke", "local_echo", "demo_api_token", ["customer_id"])
        self.assertNotIn("local-secret-value", json.dumps(result))
        self.assertNotIn("customer_123", json.dumps(audit_events))
