"""CLI contract tests for local audit evidence export."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.support.audit import AuditWorkspaceCase, audit_event
from tests.support.cli import invoke_cli


class AuditEvidenceCliTests(AuditWorkspaceCase):
    def export(self, event, *options):
        self.append_events(event)
        return invoke_cli("audit-evidence", "--state-dir", self.state, "--output", self.output, *options)

    def assert_private_summary(self, reply):
        stdout = reply.checked_stdout(self)
        summary = json.loads(stdout)
        self.assertEqual(summary["event_count"], 1)
        self.assertNotIn("private raw error", stdout)
        self.assertNotIn("events", summary)
        return summary

    def test_cli_verifies_large_integer_without_echoing_it(self):
        self.assertEqual(self.export({"type": "test_event"}).status, 0)
        text = self.output.read_text(encoding="utf-8")
        self.assertIn('"attempt": 0', text)
        self.output.write_text(text.replace('"attempt": 0', '"attempt": ' + "9" * 5000, 1), encoding="utf-8")
        result = invoke_cli("audit-evidence-verify", self.output, "--check-page-consistency")
        stdout = result.checked_stdout(self)
        self.assertTrue(json.loads(stdout)["valid"])
        self.assertNotIn("9" * 100, stdout)

    def test_optional_page_consistency_rejects_legacy_count_mismatch_without_echoing_values(self):
        self.assertEqual(self.export({"type": "test_event", "run_id": "private-run-canary"}).status, 0)
        evidence = json.loads(self.output.read_bytes())
        evidence["integrity"]["event_count"] += 1
        self.output.write_text(json.dumps(evidence), encoding="utf-8")
        self.output.chmod(0o600)
        self.assertEqual(invoke_cli("audit-evidence-verify", self.output).status, 0)
        message = invoke_cli("audit-evidence-verify", self.output, "--check-page-consistency").refusal(self)
        self.assertEqual(message, "audit evidence page consistency check failed\n")
        self.assertNotIn("private-run-canary", message)

    def test_missing_state_is_not_initialized_and_failure_does_not_expose_path(self):
        with TemporaryDirectory(prefix="private-source-canary-") as temporary:
            root = Path(temporary)
            state, output = root / "missing-state", root / "audit.json"
            result, stdout, stderr = invoke_cli("audit-evidence", "--state-dir", str(state), "--output", str(output))
            self.assertEqual(result, 1)
            self.assertEqual(stdout, "")
            self.assertEqual(stderr, "audit evidence source unavailable\n")
            self.assertNotIn(temporary, stderr)
            self.assertFalse(state.exists())
            self.assertFalse(output.exists())

    def test_deep_evidence_json_fails_without_traceback_or_source_disclosure(self):
        with TemporaryDirectory(prefix="private-input-canary-") as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            path.chmod(0o600)
            result, stdout, stderr = invoke_cli("audit-evidence-verify", str(path), "--check-page-consistency")
            self.assertEqual(result, 1)
            self.assertEqual(stdout, "")
            self.assertIn(stderr, {"anchored JSON file is invalid\n", "audit evidence is invalid\n"})
            self.assertNotIn(temporary, stderr)

    def test_cli_writes_compact_value_free_summary(self):
        reply = self.export(audit_event("connector_failed", error="private raw error"), "--max-items", "1")
        summary = self.assert_private_summary(reply)
        self.assertEqual(summary["output"], str(self.output))

    def test_cli_verifies_private_export_without_printing_events(self):
        self.assertEqual(self.export(audit_event("connector_failed", error="private raw error")).status, 0)
        summary = self.assert_private_summary(invoke_cli("audit-evidence-verify", self.output))
        self.assertTrue(summary["valid"])
