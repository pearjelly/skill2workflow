"""A checked local decision must claim exactly the saved branch it assessed."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.rehearsal import _start
from skill2workflow.storage import SqliteRunStore
from tests.support.storage_layout import split_layout
from tests.test_approval_concurrency import _RecordingRuntime
from tests.test_approval_review import _invoke
from tests.test_bundle_gate_preview import _routes
from tests.test_local_approval_lease import _argv


ORIGIN = "http://127.0.0.1:1"
PRIVATE = "private-approval-canary"
GUARD = "--require-ready-http-request"


def _binding(source):
    return {"id": "http", "request": {"url": ORIGIN + "/" + PRIVATE,
            "input_mapping": [{"from": "/input/" + source, "to": "/query/" + PRIVATE}]}}


class LocalApprovalHttpGuardTests(TestCase):
    def test_refuses_each_selected_branch_before_credentials_claim_audit_or_dispatch(self):
        with TemporaryDirectory() as tmp:
            workflow = _routes()
            nodes = {node["id"]: node for node in workflow["nodes"]}
            # Approve can reach the fallback even though its first request is ready.
            nodes["prepare"]["connector"] = _binding("case")
            nodes["backup"]["connector"] = _binding("missing")
            nodes["notify"]["connector"] = _binding("missing")
            control, run = _start(workflow, tmp, ORIGIN, {"case": PRIVATE}, "routes", StringIO())
            audit = control.list_audit_events(run_id=run["run_id"])
            args = [*_argv(tmp, run), GUARD]
            with patch("skill2workflow.cli._credential_provider", side_effect=AssertionError), \
                    patch.object(SqliteRunStore, "claim_execution", side_effect=AssertionError), \
                    patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError):
                for extra, node in (([], "backup"), (["--reject"], "notify")):
                    code, out, err = _invoke(args + extra)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(f"branch blocked at {node} (required_mapping_input_missing)", err)
                    self.assertNotIn(PRIVATE, err)
                    self.assertNotIn(ORIGIN, err)
                self.assertEqual(json.loads(_invoke([*args, "--outcome-only"])[1])["status"], "unconfirmed")
            self.assertEqual(control.get_run(run["run_id"]), run)
            self.assertEqual(control.list_audit_events(run_id=run["run_id"]), audit)

    def test_invalid_sibling_does_not_block_choice_and_old_choice_cannot_decide_next_gate(self):
        for reject, valid, blocked in ((False, "prepare", "notify"), (True, "notify", "prepare")):
            with self.subTest(reject=reject), TemporaryDirectory() as tmp:
                workflow = _routes()
                nodes = {node["id"]: node for node in workflow["nodes"]}
                nodes[valid]["connector"] = _binding("case")
                nodes[blocked]["connector"] = _binding("missing")
                runtime = _RecordingRuntime()
                control, run = _start(workflow, tmp, ORIGIN, {"case": PRIVATE}, "routes", StringIO())
                args = [*_argv(tmp, run), GUARD] + (["--reject"] if reject else [])
                with patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime):
                    code, out, err = _invoke(args)
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(json.loads(out)["status"], "waiting")
                    self.assertEqual(runtime.calls, [valid])
                    next_gate = control.get_run(run["run_id"])
                    self.assertEqual(next_gate["current_node"], "gate" if reject else "next")
                    with patch("skill2workflow.cli._credential_provider", side_effect=AssertionError):
                        self.assertEqual(_invoke(args)[:2], (1, ""))
                        self.assertEqual(json.loads(_invoke([*args, "--outcome-only"])[1])["status"], "recorded")
                    self.assertEqual(control.get_run(run["run_id"]), next_gate)

    def test_same_gate_input_change_after_check_is_fenced_by_the_execution_claim(self):
        with TemporaryDirectory() as tmp:
            workflow = _routes()
            next(n for n in workflow["nodes"] if n["id"] == "prepare")["connector"] = _binding("case")
            control, run = _start(workflow, tmp, ORIGIN, {"case": PRIVATE}, "routes", StringIO())
            runtime = _RecordingRuntime()
            def concurrent_change(_):
                changed = control.get_run(run["run_id"])
                del changed["context"]["input"]["case"]
                control.executor.store.save(changed)
            with patch("skill2workflow.cli._credential_provider", side_effect=concurrent_change) as changed, \
                    patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime):
                code, out, err = _invoke([*_argv(tmp, run), GUARD])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("fenced", err)
                changed.assert_called_once()
                self.assertEqual(runtime.calls, [])
                self.assertEqual(control.get_run(run["run_id"])["events"], run["events"])

    def test_old_choice_repairs_missing_audit_without_checking_or_running_next_gate(self):
        with TemporaryDirectory() as tmp:
            split_layout(tmp)
            control, run = _start(_routes(), tmp, ORIGIN, {}, "routes", StringIO())
            # Reject visits notify (an external connector), then waits at the same gate again.
            args = [*_argv(tmp, run), "--reject", GUARD]
            runtime = _RecordingRuntime()
            with patch("skill2workflow.executor.ConnectorRuntime", return_value=runtime), \
                    patch.object(LocalControlPlane, "_append_missing_audit_events", side_effect=OSError):
                self.assertEqual(_invoke(args)[:2], (1, ""))
            self.assertEqual(runtime.calls, ["notify"])
            second = control.get_run(run["run_id"])
            self.assertEqual(second["current_node"], run["current_node"])
            self.assertEqual(control.list_audit_events(run_id=run["run_id"], event_type="run_resumed"), [])
            with patch("skill2workflow.cli._credential_provider", side_effect=AssertionError), \
                    patch("skill2workflow.gate_preview.require_gate_http_ready", side_effect=AssertionError):
                self.assertEqual(_invoke(args)[0], 0)  # Audit repair only.
                self.assertEqual(_invoke(args)[0], 1)  # Cannot retarget the later visit.
            self.assertEqual(control.get_run(run["run_id"]), second)
            self.assertEqual(len(control.list_audit_events(run_id=run["run_id"], event_type="run_resumed")), 1)

    def test_unassessable_input_and_mapping_budget_leave_the_gate_waiting(self):
        with TemporaryDirectory() as tmp:
            workflow = _routes()
            next(n for n in workflow["nodes"] if n["id"] == "prepare")["connector"] = _binding("case")
            control, run = _start(workflow, tmp, ORIGIN, {"case": PRIVATE}, "routes", StringIO())
            args = [*_argv(tmp, run), GUARD]
            with patch("skill2workflow.cli._credential_provider", side_effect=AssertionError), \
                    patch.object(SqliteRunStore, "claim_execution", side_effect=AssertionError):
                for context in (None, {"input": PRIVATE}, run["context"]):
                    saved = {**run, "context": context}
                    control.executor.store.save(saved)
                    with patch("skill2workflow.preflight.MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES", 1):
                        code, out, err = _invoke(args)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("Decision not submitted", err)
                    self.assertNotIn(PRIVATE, err)
                    self.assertEqual(control.get_run(run["run_id"]), saved)

    def test_requires_sqlite_and_exact_sequence_before_opening_state(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing"
            for extra in (["--storage", "sqlite"], ["--storage", "json", "--expected-waiting-sequence", "1"]):
                with self.assertRaises(SystemExit) as stopped:
                    _invoke(["resume-published", "run_test", "--state-dir", str(path), GUARD, *extra])
                self.assertEqual(stopped.exception.code, 2)
                self.assertFalse(path.exists())
