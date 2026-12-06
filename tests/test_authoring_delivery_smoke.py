import json
from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.authoring_delivery_smoke import run_authoring_delivery_smoke


class AuthoringDeliverySmokeTests(ArtifactJourneyTests):
    def test_runs_the_local_authoring_to_controlled_runtime_journey(self):
        result = run_authoring_delivery_smoke(work_dir=self.root / "authoring-delivery", reset=True)
        docs = self.artifact_documents(result, "audit", "damaged_authoring_verification", "authoring_repair",
                                       "rejected_audit", files=("bundle", "run", "rejected_run", "snapshot"))
        audit_events, rejected_audit_events = docs["audit"], docs["rejected_audit"]
        damaged_verification, repair = docs["damaged_authoring_verification"], docs["authoring_repair"]
        self.assertEqual(
            result["schema_version"],
            "skill2workflow-authoring-delivery-evidence-0.1.0",
        )
        self.assertEqual(result["status"], "passed")
        self.assertTrue(all(result["checks"].values()))
        self.assertFalse(result["damaged_authoring_valid"])
        self.assertTrue(result["repaired_authoring_valid"])
        self.assertEqual(result["initial_run_status"], "waiting")
        self.assertEqual(result["final_run_status"], "completed")
        self.assertEqual(result["rejected_initial_run_status"], "waiting")
        self.assertEqual(result["rejected_final_run_status"], "failed")
        self.assertIn("run_waiting", [event["type"] for event in audit_events])
        self.assertIn("run_completed", [event["type"] for event in audit_events])
        self.assertIn("run_waiting", [event["type"] for event in rejected_audit_events])
        self.assertIn("run_resumed", [event["type"] for event in rejected_audit_events])
        self.assertIn("run_failed", [event["type"] for event in rejected_audit_events])
        self.assertFalse(damaged_verification["valid"])
        self.assertEqual(repair["status"], "repaired")
        self.assertFalse(repair["previous_valid"])
        for document in (result, *docs.values()):
            self.assertNotIn("private authoring delivery instruction", json.dumps(document))
