import json
from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.pilot_scenarios import run_pilot_scenario_pack


class PilotScenarioPackTests(ArtifactJourneyTests):
    def test_pilot_scenario_pack_runs_multiple_local_scenarios(self):
        result = self.run_journey(run_pilot_scenario_pack, "pilot-pack")
        pack_index = self.artifact_documents(result, "index")["index"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["scenario_count"], 3)
        self.assertEqual(
            [item["id"] for item in result["scenarios"]],
            ["customer_support", "sales_renewal", "risk_exception"],
        )
        self.assertTrue(all(item["run_status"] == "completed" for item in result["scenarios"]))
        self.assertTrue(all(item["connector_request"]["mapped_body_matched"] for item in result["scenarios"]))
        self.assertTrue(
            all(item["snapshot_summary"]["run_status_counts"] == {"completed": 1} for item in result["scenarios"])
        )
        self.assertNotIn("local-secret-value", json.dumps(result))
        self.assertEqual(pack_index["scenario_count"], 3)
