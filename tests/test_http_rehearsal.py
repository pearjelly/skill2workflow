"""A wheel user's interactive rehearsal exercises a real, isolated HTTP workflow."""

import json
from http.client import HTTPConnection
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from skill2workflow import connectors
from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.example_skills import read_example_skill


def invoke(decisions):
    out, err = StringIO(), StringIO()
    with patch("sys.stdin", decisions), redirect_stdout(out), redirect_stderr(err):
        code = main(["rehearse", "two-stage-http"])
    return code, out.getvalue(), err.getvalue()


class HttpRehearsalTests(TestCase):
    def test_only_explicit_choices_release_the_corresponding_real_post(self):
        for choices, paths, status in (
                ("approve\napprove\n", ["/prepare", "/commit"], "completed"),
                ("approve\nreject\n", ["/prepare"], "failed"),
                ("reject\n", [], "failed")):
            with self.subTest(choices=choices), TemporaryDirectory() as parent:
                opens, decisions = [], []
                real_open, resume = connectors._open_http_request, LocalControlPlane.resume_published_run

                def observe(request, timeout, decisions=decisions, opens=opens, real_open=real_open):
                    url = urlsplit(request.full_url)
                    self.assertEqual((url.scheme, url.hostname, request.method), ("http", "127.0.0.1", "POST"))
                    self.assertTrue(url.port)
                    body = json.loads(request.data)
                    self.assertEqual(body["stage"], url.path[1:])
                    self.assertTrue(body["case_id"])
                    self.assertEqual(len(opens) + 1, len(decisions))
                    opens.append((url, body))
                    return real_open(request, timeout)

                def decide(control, run_id, *, approved, expected_waiting_sequence, decisions=decisions, resume=resume):
                    state = control.get_run(run_id)
                    self.assertEqual(state["status"], "waiting")
                    self.assertEqual(expected_waiting_sequence, len(state["events"]))
                    self.assertEqual(control.state_dir.parent, Path(parent))
                    self.assertEqual(control.storage, "sqlite")
                    decisions.append(approved)
                    return resume(control, run_id, approved=approved, expected_waiting_sequence=expected_waiting_sequence)

                with patch("tempfile.tempdir", parent), patch.object(connectors, "_open_http_request", observe), \
                        patch.object(LocalControlPlane, "resume_published_run", decide):
                    code, out, err = invoke(StringIO(choices))
                self.assertEqual((code, err), (0, ""))
                self.assertEqual([url.path for url, _ in opens], paths)
                self.assertEqual(decisions, [c == "approve" for c in choices.splitlines()])
                self.assertIn("SQLite audit: " + ", ".join("approved" if value else "rejected" for value in decisions), out)
                self.assertIn("Run status: " + status, out)
                self.assertIn("Receiver observed: " + (", ".join("POST " + p for p in paths) or "no requests"), out)
                self.assertIn("Gate 1 of 2", out)
                self.assertEqual("Gate 2 of 2" in out, decisions[0])
                self.assertEqual("does not undo POST /prepare" in out, decisions[0])
                if opens:
                    self.assertNotIn(opens[0][1]["case_id"], out)
                self.assertEqual(list(Path(parent).iterdir()), [])

    def test_eof_quit_mistyped_input_and_interrupt_do_not_approve_or_leave_a_workspace(self):
        class Interrupt(StringIO):
            def readline(self, *args):
                raise KeyboardInterrupt

        for stream, code in ((StringIO(""), 1), (StringIO("yes\n\nquit\n"), 0), (Interrupt(), 130),
                             (StringIO("x" * 500 + "\napprove\n"), 1)):
            with self.subTest(code=code), TemporaryDirectory() as parent, patch("tempfile.tempdir", parent), \
                    patch.object(connectors, "_open_http_request", side_effect=AssertionError), \
                    patch.object(LocalControlPlane, "resume_published_run", side_effect=AssertionError):
                result, out, err = invoke(stream)
                self.assertEqual(result, code)
                self.assertNotIn("Gate 2", out)
                self.assertNotIn("xxx", out + err)
                self.assertEqual(list(Path(parent).iterdir()), [])
        code, out, err = invoke(StringIO("approve\n"))
        self.assertEqual(code, 1)
        self.assertIn("Receiver observed: POST /prepare", out)
        self.assertNotIn("Receiver observed: POST /prepare, POST /commit", out)

    def test_rehearsal_refuses_changed_destination_or_gate_order_before_execution(self):
        source = read_example_skill("two-stage-http")
        for changed in (source.replace("https://example.invalid/commit", "https://other.invalid/commit"),
                        source.replace("<!-- skill2workflow: human_gate -->", "<!-- skill2workflow: step -->", 1)):
            with patch("skill2workflow.rehearsal.read_example_skill", return_value=changed), \
                    patch.object(LocalControlPlane, "trigger_workflow") as trigger, \
                    patch.object(connectors, "_open_http_request", side_effect=AssertionError):
                code, _, err = invoke(StringIO("approve\napprove\n"))
                self.assertEqual(code, 1)
                self.assertNotIn("other.invalid", err)
                trigger.assert_not_called()

    def test_receiver_observes_only_its_own_mapped_stage_in_order(self):
        from skill2workflow.rehearsal import _receiver
        with _receiver("sample") as (origin, received):
            target = urlsplit(origin)
            for path, case, expected in (("commit", "sample", 400), ("prepare", "another-case", 400),
                                         ("prepare", "sample", 200), ("prepare", "sample", 400),
                                         ("commit", "sample", 200)):
                conn = HTTPConnection(target.hostname, target.port, timeout=2)
                try:
                    conn.request("POST", "/" + path, json.dumps({"case_id": case, "stage": path}))
                    self.assertEqual(conn.getresponse().status, expected)
                finally:
                    conn.close()
            self.assertEqual(received, ["prepare", "commit"])

    def test_an_unconfirmed_decision_stops_before_the_next_prompt_without_hiding_the_first_post(self):
        lookup = LocalControlPlane.list_audit_events

        def missing(control, *args, **kwargs):
            if kwargs.get("event_type") == "run_resumed" and kwargs.get("limit") == 3:
                return []
            return lookup(control, *args, **kwargs)

        with patch.object(LocalControlPlane, "list_audit_events", missing):
            code, out, err = invoke(StringIO("approve\napprove\n"))
        self.assertEqual(code, 1)
        self.assertNotIn("Gate 2 of 2", out)
        self.assertIn("Receiver observed: POST /prepare", out)
        self.assertIn("audit did not confirm", err)
