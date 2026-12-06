import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tests.support.cli import invoke_cli
from tests.support.http import authenticated_peer, json_peer
from skill2workflow.service_client import (
    ServiceActionError,
    fetch_workflow_explanation,
    fetch_workflow_preflight,
)


AUTH_TOKEN = "explain-client-test-token-0123456789abcdef"


def _workflow_command(command):
    return invoke_cli(
        command, "workflow_private", "--version", "0.1.0",
        "--service-url", "https://service.example", "--auth-token-file", "/private/token",
    )


class WorkflowExplanationClientTests(TestCase):
    def test_cli_service_workflow_explain_uses_versioned_remote_read(self):
        expected = _explanation()
        with patch("skill2workflow.cli.fetch_workflow_explanation", return_value=expected) as fetch:
            result = _workflow_command("service-workflow-explain")
        self.assertEqual((result.status, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), expected)
        fetch.assert_called_once_with(
            "https://service.example", Path("/private/token"), "workflow_private", "0.1.0",
        )

    def test_fetch_workflow_explanation_uses_authenticated_value_free_route(self):
        observed, expected = {}, _explanation()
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
        observed, expected = {}, _preflight()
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
        expected = _preflight()
        with patch("skill2workflow.cli.fetch_workflow_preflight", return_value=expected) as fetch:
            result = _workflow_command("service-workflow-preflight")
        self.assertEqual((result.status, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), expected)
        fetch.assert_called_once_with(
            "https://service.example", Path("/private/token"), "workflow_private", "0.1.0",
            input_value=None, input_present=False,
        )


def _explanation():
    return {
        "schema_version": "skill2workflow-workflow-explanation-0.1.0",
        "workflow": {
            "id": "workflow_private",
            "version": "0.1.0",
            "status": "published",
        },
        "entry": "start",
        "summary": {
            "node_count": 2,
            "edge_count": 1,
            "human_gate_count": 0,
            "connector_node_count": 0,
            "side_effecting_node_count": 0,
            "terminal_node_count": 1,
            "retrying_node_count": 0,
            "timed_node_count": 0,
            "input_property_count": 0,
            "required_input_count": 0,
        },
        "nodes": [
            {
                "id": "start",
                "type": "start",
                "transitions": {"success": "end", "failure": None, "fallback": None},
                "connector": None,
                "external_side_effect": False,
                "retry": {"max_attempts": 0, "backoff_ms": 0},
                "timeout_ms": None,
            },
            {
                "id": "end",
                "type": "end",
                "transitions": {"success": None, "failure": None, "fallback": None},
                "connector": None,
                "external_side_effect": False,
                "retry": {"max_attempts": 0, "backoff_ms": 0},
                "timeout_ms": None,
            },
        ],
        "edges": [{"from": "start", "to": "end", "label": "next", "conditioned": False}],
        "input_contract": {
            "present": False,
            "type": "object",
            "required": [],
            "properties": [],
            "additional_properties": True,
        },
        "policies": {
            "default_retry": {"max_attempts": 0, "backoff_ms": 0},
            "default_timeout_ms": None,
            "workflow_timeout_ms": None,
        },
        "safety": {
            "side_effect_free": True,
            "connector_calls": False,
            "credentials_resolved": False,
            "raw_values_included": False,
        },
    }


def _preflight():
    return {
        "schema_version": "skill2workflow-workflow-preflight-0.1.0",
        "workflow": {"id": "workflow_private", "version": "0.1.0", "status": "published"},
        "ready": True,
        "input": {
            "provided": False,
            "status": "valid",
            "provided_property_count": 0,
            "declared_property_count": 0,
            "required_property_count": 0,
            "missing_required_count": 0,
            "unknown_property_count": 0,
            "error_code": None,
            "error_path": None,
        },
        "summary": {
            "node_count": 2,
            "connector_node_count": 0,
            "side_effecting_node_count": 0,
            "mapping_count": 0,
            "blocked_node_count": 0,
            "issue_count": 0,
        },
        "nodes": [
            {"id": "start", "type": "start", "connector": None, "input_mapping": {"status": "not_applicable", "mapping_count": 0, "mapped_count": 0, "missing_required_count": 0, "missing_optional_count": 0}},
            {"id": "end", "type": "end", "connector": None, "input_mapping": {"status": "not_applicable", "mapping_count": 0, "mapped_count": 0, "missing_required_count": 0, "missing_optional_count": 0}},
        ],
        "issues": [],
        "safety": {"side_effect_free": True, "connector_calls": False, "credentials_resolved": False, "raw_values_included": False},
    }
