from tests.support.smoke import ArtifactJourneyTests

from scripts.skill2workflow_testing.demo import run_demo_bootstrap


class DemoBootstrapTests(ArtifactJourneyTests):
    def test_demo_bootstrap_generates_repeatable_local_onboarding_artifacts(self):
        result = self.run_journey(run_demo_bootstrap, "demo")
        snapshot = self.artifact_documents(result, "snapshot", files=("workflow", "litegraph"))["snapshot"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["workflow_id"], "workflow_approval_flow")
        self.assertEqual(result["workflow_version"], "0.1.0")
        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(snapshot["summary"]["workflow_count"], 1)
        self.assertEqual(snapshot["summary"]["run_count"], 1)
        self.assertEqual(snapshot["summary"]["run_status_counts"], {"completed": 1})
        self.assertIn("operator_insights", snapshot)
        self.assertEqual(result["commands"]["ui_url"], "http://localhost:4173/web/control.html")

    def test_demo_bootstrap_reset_replaces_previous_demo_state(self):
        work_dir = self.root / "demo"
        self.run_journey(run_demo_bootstrap, "demo")
        stale_file = work_dir / "stale.txt"
        stale_file.write_text("old", encoding="utf-8")
        self.run_journey(run_demo_bootstrap, "demo")
        self.assertFalse(stale_file.exists())
        self.assertTrue((work_dir / "artifacts" / "workflow.json").exists())
