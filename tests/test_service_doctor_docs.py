from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class ServiceDoctorDocumentationTests(TestCase):
    def test_operator_guide_defines_read_only_contract_and_fixed_codes(self):
        guide = (ROOT / "docs" / "service-doctor.md").read_text(encoding="utf-8")

        self.assertIn("skill2workflow service-doctor --config", guide)
        self.assertIn("config`, `auth`, `credentials`, `state`, and `bind", guide)
        self.assertIn("never starts the service", guide)
        self.assertIn("does not modify", guide)
        self.assertIn("exit code `0`", guide)
        self.assertIn("exit code `1`", guide)
        self.assertIn("scripts/service_doctor_smoke.py", guide)
        self.assertIn("## Running-Service Go-Live Check", guide)
        self.assertIn("skill2workflow service-go-live-check", guide)
        self.assertIn("/srv/skill2workflow/team-a/secrets/ingress-token", guide)
        self.assertNotIn("secrets/ingress.token", guide)
        self.assertIn("running_service", guide)
        self.assertIn("--verify-lark-tenant-credential", guide)
        self.assertIn("[single-instance go-live checklist](go-live.md)", guide)
        self.assertIn("sqlite-lock-probe --wal-read", guide)
        self.assertIn("Do not fabricate or remove sidecars", guide)

    def test_readme_and_roadmap_publish_completed_loop_53(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        roadmap = (ROOT / "docs/loops/history.md").read_text(encoding="utf-8")

        self.assertIn("Delivery Loops 1-285 are complete", readme)
        self.assertIn("service-doctor", readme)
        assert_guide_reachable(self, 'docs/service-doctor.md')
        self.assertIn("Completed delivery loops: 1-285", roadmap)
        self.assertIn("Loop 53: Operational Readiness Doctor", roadmap)
        self.assertIn("| Loop 53: Operational Readiness Doctor | Complete |", roadmap)
