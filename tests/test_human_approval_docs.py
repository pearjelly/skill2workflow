from pathlib import Path
from tests.documentation_fixtures import assert_guide_reachable
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class HumanApprovalDocumentationTests(TestCase):
    def test_human_approval_guide_publishes_the_narrow_service_contract(self):
        guide = (ROOT / "docs" / "human-approval.md").read_text(encoding="utf-8")

        for fragment in (
            "POST /runs/{run_id}/resume",
            'Authorization: Bearer <service-ingress-token>',
            '{"approved": true}',
            "exactly one JSON object",
            "Extra fields",
            "401",
            "404",
            "409",
            "LocalControlPlane.resume_published_run",
            "run_resumed",
            "does not implement multi-user RBAC",
            "skill2workflow service-resume",
            "skill2workflow service-cancel",
            "skill2workflow service-show",
            "disables proxy and redirect handling",
            "expected_waiting_sequence",
            "--expected-waiting-sequence",
            "one-based",
            "global audit sequence",
            "bounded read transaction",
            "1,000,000,000",
            "web console always sends the reviewed waiting sequence",
            "Older services reject",
            "Unbound legacy requests retain the repair-only return behavior",
        ):
            self.assertIn(fragment, guide)

        self.assertNotIn("tenant_access_token", guide)
        self.assertNotIn("LARK_BOT_ACCESS_TOKEN", guide)

    def test_current_docs_cross_link_the_stable_human_gate_route(self):
        _readme = (ROOT / "README.md").read_text(encoding="utf-8")
        service = (ROOT / "docs" / "service.md").read_text(encoding="utf-8")
        stability = (ROOT / "docs" / "stability.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

        assert_guide_reachable(self, 'docs/human-approval.md')
        self.assertIn("/runs/{run_id}/resume", service)
        self.assertIn("human-approval.md", stability)
        self.assertIn("exact boolean body", changelog)
