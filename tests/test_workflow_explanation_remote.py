import hashlib
import json
from pathlib import Path
from unittest import TestCase

from scripts.skill2workflow_testing.service import linear_workflow
from skill2workflow.explain import build_workflow_explanation
from skill2workflow.preflight import build_workflow_preflight
from tests.support.cli import assert_service_report
from tests.support.http import authenticated_peer, json_peer
from skill2workflow.service_client import (
    ServiceActionError,
    fetch_workflow_explanation,
    fetch_workflow_preflight,
)


AUTH_TOKEN = "explain-client-test-token-0123456789abcdef"


def published_workflow():
    workflow = linear_workflow("workflow_private", "fixture")
    workflow["workflow"]["status"] = "published"
    return workflow


class WorkflowExplanationClientTests(TestCase):
    def test_published_peer_reports_match_legacy_wire_documents(self):
        # These digests are from the two independently authored 0.1 responses.
        for builder, expected in (
            (build_workflow_explanation, "e715e029f908310b73d2232e67b90b2703527b0600d018dd373bfc3a2a26d615"),
            (build_workflow_preflight, "7231c7a55696ceeeddacdba08fe9305507f1f819a9e668e2f5f78f971d452427"),
        ):
            with self.subTest(builder=builder.__name__):
                data = json.dumps(builder(published_workflow()), sort_keys=True, separators=(",", ":"))
                self.assertEqual(hashlib.sha256(data.encode("utf-8")).hexdigest(), expected)

    def test_cli_service_workflow_explain_uses_versioned_remote_read(self):
        assert_service_report(self, "fetch_workflow_explanation",
                              ["service-workflow-explain", "workflow_private", "--version", "0.1.0"],
                              build_workflow_explanation(published_workflow()),
                              "workflow_private", "0.1.0", token=Path("/private/token"))

    def test_fetch_workflow_explanation_uses_authenticated_value_free_route(self):
        observed, expected = {}, build_workflow_explanation(published_workflow())
        fields = ("path", "authorization", "content_length")
        with authenticated_peer(json_peer("GET", expected, observed=observed, fields=fields), AUTH_TOKEN) as (url, token):
            result = fetch_workflow_explanation(url, token, "workflow_private", "0.1.0")
        self.assertEqual(result, expected)
        self.assertEqual(observed["path"], "/api/v1/workflow-explanations/workflow_private/0.1.0")
        self.assertEqual(observed["authorization"], f"Bearer {AUTH_TOKEN}")
        self.assertIn(observed["content_length"], (None, "0"))

    def test_fetch_workflow_explanation_rejects_unexpected_contract(self):
        with authenticated_peer(json_peer("GET", {"schema_version": "wrong"}), AUTH_TOKEN) as (url, token):
            with self.assertRaises(ServiceActionError):
                fetch_workflow_explanation(url, token, "workflow_private", "0.1.0")

    def test_fetch_workflow_preflight_posts_value_free_input_envelope(self):
        observed, expected = {}, build_workflow_preflight(published_workflow())
        fields = ("path", "authorization", "body")
        with authenticated_peer(json_peer("POST", expected, observed=observed, fields=fields), AUTH_TOKEN) as (url, token):
            result = fetch_workflow_preflight(
                url, token, "workflow_private", "0.1.0", input_value={"customer_id": "secret"}, input_present=True,
            )
        self.assertEqual(result, expected)
        self.assertEqual(observed["path"], "/api/v1/workflow-preflights/workflow_private/0.1.0")
        self.assertEqual(observed["authorization"], f"Bearer {AUTH_TOKEN}")
        self.assertEqual(observed["body"], {"input": {"customer_id": "secret"}})

    def test_cli_service_workflow_preflight_uses_optional_input(self):
        assert_service_report(self, "fetch_workflow_preflight",
                              ["service-workflow-preflight", "workflow_private", "--version", "0.1.0"],
                              build_workflow_preflight(published_workflow()),
                              "workflow_private", "0.1.0", token=Path("/private/token"), input_value=None, input_present=False)
