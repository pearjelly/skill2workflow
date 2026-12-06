from pathlib import Path
from unittest import TestCase

from tests.support.smoke import check_smoke_evidence


ROOT = Path(__file__).resolve().parents[1]


class ObservabilityRulesTests(TestCase):
    def test_alert_guide_defines_operator_boundary_and_verification(self):
        guide = (ROOT / "docs/prometheus-alerts.md").read_text(encoding="utf-8")
        self.assertIn("prometheus-alerts.yml", guide)
        self.assertIn("promtool check rules", guide)
        self.assertIn("do not cancel runs", guide)
        self.assertIn("change service lifecycle state", guide)
        self.assertIn("scripts/observability_rules_smoke.py", guide)

    def test_prometheus_rule_pack_is_fixed_and_value_free(self):
        rules = (ROOT / "examples/observability/prometheus-alerts.yml").read_text(
            encoding="utf-8"
        )
        for alert in (
            "Skill2WorkflowServiceNotReady",
            "Skill2WorkflowSchedulerLeaseLost",
            "Skill2WorkflowUncertainDispatch",
            "Skill2WorkflowBusinessRequestSaturation",
            "Skill2WorkflowDeadlineSweepBacklog",
            "Skill2WorkflowHttp5xxResponses",
        ):
            self.assertIn(f"alert: {alert}", rules)
        self.assertEqual(rules.count("- alert:"), 6)
        deadline_rule = rules.split("- alert: Skill2WorkflowDeadlineSweepBacklog", 1)[1].split("- alert:", 1)[0]
        self.assertIn("skill2workflow_workflow_deadline_sweep_age_seconds > 10", deadline_rule)
        self.assertIn("skill2workflow_workflow_deadline_due_runs > 256", deadline_rule)
        self.assertIn("and skill2workflow_scheduler_lease_owned == 1", deadline_rule)
        self.assertIn('status="uncertain"', rules)
        self.assertIn('status_class="5xx"', rules)
        for forbidden in ("Authorization", "Bearer ", "customer", "run_id"):
            self.assertNotIn(forbidden.lower(), rules.lower())

    def test_rule_smoke_produces_passing_value_free_evidence(self):
        evidence = check_smoke_evidence(self, "observability_rules_smoke.py")
        self.assertEqual(evidence["alert_count"], 6)
