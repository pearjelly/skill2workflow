"""Exercise the installed rehearsal through the real connector and durable assertion."""

import json
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from skill2workflow import connectors
from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.example_skills import read_example_skill


def invoke(choice, *flags):
    out, err = StringIO(), StringIO()
    with patch("sys.stdin", StringIO(choice)), redirect_stdout(out), redirect_stderr(err):
        code = main(["rehearse", "http-action-flow", *flags])
    return code, out.getvalue(), err.getvalue()


class ActionRehearsalTests(TestCase):
    def test_two_successful_responses_only_reach_delivery_when_the_stored_assertion_matches(self):
        for ready, flags in ((True, ()), (False, ("--provider-result", "not-ready"))):
            with self.subTest(ready=ready), TemporaryDirectory() as parent:
                admitted, calls = [], []
                real_open, resume = connectors._open_http_request, LocalControlPlane.resume_published_run

                def decide(control, run_id, *, approved, expected_waiting_sequence, admitted=admitted, resume=resume):
                    self.assertTrue(approved)
                    run = control.get_run(run_id)
                    self.assertEqual(expected_waiting_sequence, len(run["events"]))
                    self.assertEqual(run["status"], "waiting")
                    admitted.append(run_id)
                    return resume(control, run_id, approved=approved, expected_waiting_sequence=expected_waiting_sequence)

                def transport(request, timeout, admitted=admitted, calls=calls, real_open=real_open):
                    self.assertEqual(len(admitted), 1)
                    url = urlsplit(request.full_url)
                    self.assertEqual((url.scheme, url.hostname), ("http", "127.0.0.1"))
                    response = real_open(request, timeout)
                    calls.append((request.method, url, request.data, request.get_header("Authorization"), response.status))
                    return response

                with patch.object(connectors, "_open_http_request", transport), patch("tempfile.tempdir", parent), \
                        patch.object(LocalControlPlane, "resume_published_run", decide):
                    code, out, err = invoke("approve\n", *flags)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual([(method, url.path, status) for method, url, _, _, status in calls],
                                 [("POST", "/tasks", 201), ("GET", "/tasks/status", 200)])
                body = json.loads(calls[0][2])
                self.assertEqual(parse_qs(calls[1][1].query), {"id": [body["id"]]})
                self.assertEqual(calls[0][1].port, calls[1][1].port)
                self.assertTrue(calls[0][3])
                self.assertEqual(calls[0][3], calls[1][3])
                for raw in (body["id"], calls[0][3], calls[1][1].netloc):
                    self.assertNotIn(raw, out + err)
                for evidence in ("SQLite audit: approved", "POST /tasks: HTTP 201", "GET /tasks/status: HTTP 200",
                                 "Assertion /ready == true: " + ("matched" if ready else "not matched"),
                                 "Delivery step: " + ("recorded" if ready else "not reached"),
                                 "Run status: " + ("completed" if ready else "failed")):
                    self.assertIn(evidence, out)
                self.assertEqual(list(Path(parent).iterdir()), [])

    def test_no_implicit_approval_or_credential_access_on_reject_quit_or_eof(self):
        with patch.object(connectors, "_open_http_request", side_effect=AssertionError), \
                patch("skill2workflow.credentials.StaticCredentialProvider.resolve", side_effect=AssertionError):
            for decision, status in (("reject\n", 0), ("quit\n", 0), ("\n", 1)):
                with self.subTest(decision=decision):
                    code, out, err = invoke(decision, "--provider-result", "ready")
                    self.assertEqual((code, err), (status, ""))
                    self.assertIn("Receiver observed: no requests", out)
                    self.assertNotIn("Assertion /ready == true:", out)
                    self.assertEqual("SQLite audit: rejected" in out, decision == "reject\n")

    def test_wrong_scenario_options_and_drifted_assertion_are_refused_before_triggering(self):
        with self.assertRaises(SystemExit) as caught, redirect_stderr(StringIO()):
            main(["rehearse", "two-stage-http", "--provider-result", "not-ready"])
        self.assertEqual(caught.exception.code, 2)
        source = read_example_skill("http-action-flow")
        for changed in (source.replace('"/ready","equals":true', '"/ready","equals":1'),
                        source.replace("https://example.invalid/tasks/status", "https://other.invalid/status")):
            with patch("skill2workflow.rehearsal.read_example_skill", return_value=changed), \
                    patch.object(LocalControlPlane, "trigger_workflow") as trigger:
                code, out, err = invoke("approve\n")
                self.assertEqual(code, 1)
                self.assertNotIn("other.invalid", out + err)
                trigger.assert_not_called()

    def test_missing_saved_assertion_evidence_cannot_be_replaced_by_the_chosen_fixture_mode(self):
        load = LocalControlPlane.get_run

        def missing(control, run_id):
            run = load(control, run_id)
            if run["status"] == "completed":
                for result in run["node_results"].values():
                    if result.get("connector", {}).get("id") == "http_assert":
                        result["output"].pop("matched", None)
            return run

        with patch.object(LocalControlPlane, "get_run", missing):
            code, out, err = invoke("approve\n")
        self.assertEqual(code, 1)
        self.assertIn("stored", err)
        self.assertIn("Receiver observed: POST /tasks, GET /tasks/status", out)
        self.assertNotIn("Assertion /ready == true: matched", out)

    def test_receiver_only_reports_a_result_for_the_record_it_accepted(self):
        from skill2workflow.rehearsal_action import _task_receiver
        with _task_receiver("case-A", "fixture-only", False) as (origin, observed):
            url = urlsplit(origin)
            for method, path, handle, record_id, expected in (
                    ("GET", "/tasks/status?id=case-A", "fixture-only", None, 400),
                    ("POST", "/tasks", "fixture-only", "case-B", 400),
                    ("POST", "/tasks", "fixture-only", "case-A", 201),
                    ("GET", "/tasks/status?id=case-B", "fixture-only", None, 400),
                    ("GET", "/tasks/status?id=case-A", "other", None, 400),
                    ("GET", "/tasks/status?id=case-A", "fixture-only", None, 200)):
                conn = HTTPConnection(url.hostname, url.port, timeout=2)
                try:
                    body = json.dumps({"source": "skill2workflow", "id": record_id, "title": "Example task"}) if record_id else None
                    conn.request(method, path, body=body, headers={"Authorization": handle})
                    response = conn.getresponse()
                    self.assertEqual(response.status, expected)
                    if expected == 200:
                        self.assertEqual(json.loads(response.read()), {"ready": False})
                finally:
                    conn.close()
            self.assertEqual(observed, ["POST /tasks", "GET /tasks/status"])
