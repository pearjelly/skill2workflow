"""An opt-in local gate check must precede every effect of that decision."""

import json
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundle_runs
from tests.http_fixtures import HTTPServer
from tests.test_approval_review import _invoke
from tests.test_bundle_gate_preview import PRIVATE, _routes, _start, _two_stage


GUARD = "--require-ready-http-request"


class BundleGateGuardTests(TestCase):
    def test_blocked_later_action_preserves_the_gate_and_permits_its_other_choice(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                workflow = _two_stage()
                gates = [n for n in workflow["nodes"] if n["type"] == "human_gate"]
                gates[1]["type"] = "step"  # both actions are part of one decision now
                second = [n for n in workflow["nodes"] if n["type"] == "tool_call"][1]
                second["connector"]["request"]["allowed_origins"] = ["http://127.0.0.1:2"]
                summary, args, decide = _start(self, Path(tmp), storage, workflow)
                show = ["show", summary["run_id"], *args]
                original = _invoke(show)
                with patch("skill2workflow.cli._credential_provider") as credentials, \
                        patch("skill2workflow.cli._connector_runtime") as runtime, \
                        patch.object(bundle_runs, "LocalExecutor") as writer:
                    code, out, err = _invoke([*decide, GUARD, "--credential-file", "absent",
                                              "--connector-fixture", "absent"])
                    self.assertEqual((code, out), (1, ""))
                    for text in ("not submitted", "approve", second["id"], "http_workflow_origin_blocked"):
                        self.assertIn(text, err)
                    for text in (PRIVATE, "127.0.0.1", "/prepare", "/commit"):
                        self.assertNotIn(text, err)
                    credentials.assert_not_called()
                    runtime.assert_not_called()
                    writer.assert_not_called()
                self.assertEqual(_invoke(show), original)
                code, out, err = _invoke([*decide, "--reject", GUARD])
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out)["status"], "failed")  # rejected by an actual decision
                self.assertEqual(_invoke([*decide, GUARD])[:2], (1, ""))
                with patch("skill2workflow.preflight._http_request_status", side_effect=AssertionError):
                    code, out, err = _invoke([*decide, GUARD, "--reject", "--outcome-only"])
                    self.assertEqual((code, err, json.loads(out)["status"]), (0, "", "recorded"))

    def test_next_gate_is_checked_only_after_first_real_request_and_needs_a_fresh_summary(self):
        hits = []

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Provider) as server, TemporaryDirectory() as tmp:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                workflow = _two_stage()
                first, second = [n for n in workflow["nodes"] if n["type"] == "tool_call"]
                origin = "http://127.0.0.1:" + str(server.server_port)
                first["connector"]["request"].update(url=origin + "/prepare", allowed_origins=[origin])
                second["connector"]["request"].update(url=origin + "/commit", allowed_origins=["http://127.0.0.1:2"])
                summary, args, decide = _start(self, Path(tmp), "sqlite", workflow)
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, err, json.loads(out)["status"]), (0, "", "waiting"))
                self.assertEqual(hits, [("/prepare", {"stage": "prepare", "case_id": PRIVATE})])
                self.assertIn("no longer matches", _invoke([*decide, GUARD])[2])
                next_review = Path(tmp) / "second.json"
                next_review.write_text(out, encoding="utf-8")
                decide = ["resume", summary["run_id"], *args, "--reviewed-bundle-summary", str(next_review)]
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("http_workflow_origin_blocked", err)
                self.assertEqual(json.loads(_invoke(["show", summary["run_id"], *args, "--bundle-summary"])[1]),
                                 json.loads(next_review.read_bytes()))
                self.assertEqual(len(hits), 1)
            finally:
                server.shutdown()
                thread.join(3)

    def test_rejection_and_effective_fallback_are_checked_but_unselected_work_is_not(self):
        workflow = _routes()
        rows = {n["id"]: n for n in workflow["nodes"]}
        rows["notify"]["connector"] = {"id": "http", "request": {"url": "http://127.0.0.1:1",
            "input_mapping": [{"from": "/input/case_id", "to": "/query/q"}]}}
        rows["prepare"]["connector"] = {"id": "http", "request": {"url": "http://127.0.0.1:1"}}
        rows["backup"]["connector"] = {"id": "http", "request": {}}  # possible via on_fallback, even if prepare would succeed
        with TemporaryDirectory() as tmp:
            _, _, decide = _start(self, Path(tmp), "json", workflow, payload={"case_id": [PRIVATE]})
            from skill2workflow import preflight
            with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError), \
                    patch.object(preflight, "_http_request_status", wraps=preflight._http_request_status) as checks:
                code, out, err = _invoke([*decide, GUARD, "--reject"])
                self.assertEqual((code, out), (1, ""))
                for text in ("reject", "notify", "http_query_value_invalid"):
                    self.assertIn(text, err)
                self.assertEqual(checks.call_count, 1)
                checks.reset_mock()
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("backup", err)
                self.assertIn("http_url_missing", err)
                self.assertEqual(checks.call_count, 2)

    def test_guard_uses_locked_state_not_first_read_and_refuses_over_budget_or_interrupted_checks(self):
        workflow = _two_stage()
        first = next(n for n in workflow["nodes"] if n["type"] == "tool_call")
        first["connector"]["request"]["input_mapping"][0]["to"] = "/query/id"
        with TemporaryDirectory() as tmp:
            summary, args, decide = _start(self, Path(tmp), "sqlite", workflow)
            before = _invoke(["show", summary["run_id"], *args])
            read = bundle_runs.read_existing_run_state
            reads = []
            def changed_input(*args):
                state = read(*args)
                if reads:
                    state["context"]["input"]["case_id"] = [PRIVATE]
                reads.append(True)
                return state
            with patch.object(bundle_runs, "read_existing_run_state", side_effect=changed_input), \
                    patch.object(bundle_runs, "LocalExecutor") as writer:
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("http_query_value_invalid", err)
                self.assertEqual(len(reads), 2)
                writer.assert_not_called()
            with patch("skill2workflow.preflight.MAX_HTTP_MAPPING_PREFLIGHT_WORK_BYTES", 1):
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("work budget", err)
            with patch("skill2workflow.preflight._mapped_http_request", side_effect=KeyboardInterrupt):
                code, out, err = _invoke([*decide, GUARD])
                self.assertEqual((code, out), (130, ""))
                self.assertIn("still waiting", err)
            self.assertEqual(_invoke(["show", summary["run_id"], *args]), before)
            for bad in (["resume", summary["run_id"], GUARD], [*decide, GUARD, "--dry-run"]):
                with self.assertRaises(SystemExit) as caught:
                    _invoke(bad)
                self.assertEqual(caught.exception.code, 2)
