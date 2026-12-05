"""CLI contract tests for local audit evidence export."""

from __future__ import annotations

import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane


class AuditEvidenceCliTests(TestCase):
    def test_cli_verifies_large_integer_without_echoing_it(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            control = LocalControlPlane(state, storage="sqlite")
            control.store.append_audit({"type": "test_event"})
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(["audit-evidence", "--state-dir", str(state), "--output", str(output)]), 0)
            text = output.read_text(encoding="utf-8")
            self.assertIn('"attempt": 0', text)
            output.write_text(text.replace('"attempt": 0', '"attempt": ' + "9" * 5000, 1), encoding="utf-8")
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["audit-evidence-verify", str(output), "--check-page-consistency"])
            self.assertEqual(result, 0)
            self.assertTrue(json.loads(stdout.getvalue())["valid"])
            self.assertNotIn("9" * 100, stdout.getvalue())
            self.assertEqual(stderr.getvalue(), "")

    def test_optional_page_consistency_rejects_legacy_count_mismatch_without_echoing_values(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, output = root / "state", root / "audit.json"
            control = LocalControlPlane(state, storage="sqlite")
            control.store.append_audit({"type":"test_event", "run_id":"private-run-canary"})
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(["audit-evidence", "--state-dir", str(state), "--output", str(output)]), 0)
            evidence = json.loads(output.read_text(encoding="utf-8"))
            evidence["integrity"]["event_count"] += 1
            output.write_text(json.dumps(evidence), encoding="utf-8")
            output.chmod(0o600)
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(["audit-evidence-verify", str(output)]), 0)
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["audit-evidence-verify", str(output), "--check-page-consistency"])
            self.assertEqual(result, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "audit evidence page consistency check failed\n")
            self.assertNotIn("private-run-canary", stderr.getvalue())

    def test_missing_state_is_not_initialized_and_failure_does_not_expose_path(self):
        with TemporaryDirectory(prefix="private-source-canary-") as temporary:
            root = Path(temporary)
            state, output = root / "missing-state", root / "audit.json"
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["audit-evidence", "--state-dir", str(state), "--output", str(output)])
            self.assertEqual(result, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "audit evidence source unavailable\n")
            self.assertNotIn(temporary, stderr.getvalue())
            self.assertFalse(state.exists())
            self.assertFalse(output.exists())

    def test_deep_evidence_json_fails_without_traceback_or_source_disclosure(self):
        with TemporaryDirectory(prefix="private-input-canary-") as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
            path.chmod(0o600)
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = main(["audit-evidence-verify", str(path), "--check-page-consistency"])
            self.assertEqual(result, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn(stderr.getvalue(), {"anchored JSON file is invalid\n", "audit evidence is invalid\n"})
            self.assertNotIn(temporary, stderr.getvalue())

    def test_cli_writes_compact_value_free_summary(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.store.append_audit(
                {
                    "type": "connector_failed",
                    "workflow_id": "workflow_evidence",
                    "workflow_version": "1.0.0",
                    "run_id": "run_evidence",
                    "timestamp": "2026-08-31T00:00:00Z",
                    "error": "private raw error",
                }
            )
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = main(
                    [
                        "audit-evidence",
                        "--state-dir", str(state_dir),
                        "--output", str(output),
                        "--max-items", "1",
                    ]
                )

        summary = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(summary["output"], str(output))
        self.assertEqual(summary["event_count"], 1)
        self.assertNotIn("private raw error", stdout.getvalue())
        self.assertNotIn("events", summary)

    def test_cli_verifies_private_export_without_printing_events(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_dir = root / "state"
            output = root / "audit.json"
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.store.append_audit(
                {
                    "type": "connector_failed",
                    "workflow_id": "workflow_evidence",
                    "workflow_version": "1.0.0",
                    "run_id": "run_evidence",
                    "timestamp": "2026-08-31T00:00:00Z",
                    "error": "private raw error",
                }
            )
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(
                    main(["audit-evidence", "--state-dir", str(state_dir), "--output", str(output)]),
                    0,
                )
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = main(["audit-evidence-verify", str(output)])

        summary = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["event_count"], 1)
        self.assertNotIn("private raw error", stdout.getvalue())
        self.assertNotIn("events", summary)
