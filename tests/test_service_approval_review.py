import json
import shlex
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.dashboard import build_run_detail_from_control
from tests.http_fixtures import HTTPServer
from tests.test_approval_preconditions import _control, _sequence, _service
from tests.test_approval_review import _invoke
from tests.test_service import AUTH_TOKEN


SCHEMA = Path(__file__).resolve().parents[1] / "schemas/service-approval-review-0.1.0.schema.json"


def _review(run_id, url, token, *extra):
    return ["service-approval-review", run_id, "--service-url", url,
            "--auth-token-file", str(token), *extra]


class ServiceApprovalReviewTests(TestCase):
    def test_authenticated_review_produces_only_fresh_explicit_commands(self):
        for approve_second in (True, False):
            with self.subTest(approve_second=approve_second), TemporaryDirectory() as tmp, \
                    _service(Path(tmp)) as (service, runtime, waiting, _config):
                run_id = waiting["run_id"]
                _, port = service.server_address
                url = f"http://LOCALHOST:{port}/"
                token = Path(tmp) / "token file with ' and $ signs"
                token.write_text(AUTH_TOKEN, encoding="utf-8")
                token.chmod(0o600)
                before = service.control_plane.get_run(run_id)
                if approve_second:
                    wrong_token = Path(tmp) / "wrong-token"
                    wrong_token.write_text("x" * 48, encoding="utf-8")
                    wrong_token.chmod(0o600)
                    self.assertEqual(_invoke(_review(run_id, url, wrong_token)),
                                     (1, "", "authentication required\n"))

                status, text, errors = _invoke(_review(run_id, url, token))
                self.assertEqual((status, errors), (0, ""))
                self.assertNotIn(AUTH_TOKEN, text)
                status, output, errors = _invoke(_review(run_id, url, token, "--format", "json"))
                self.assertEqual((status, errors), (0, ""))
                self.assertNotIn(AUTH_TOKEN, output)
                first = json.loads(output)
                schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
                self.assertEqual(set(first), set(schema["required"]))
                self.assertEqual(first["schema_version"], schema["properties"]["schema_version"]["const"])
                self.assertEqual(first["service_url"], f"http://127.0.0.1:{port}")
                self.assertEqual(first["waiting_event_sequence"], _sequence(waiting))
                commands = first["operator_commands"]
                pasted = [shlex.split(line.strip()) for line in text.splitlines()
                          if line.strip().startswith("skill2workflow ")]
                self.assertEqual(pasted, [commands[key] for key in ("inspect_run", "approve_run", "reject_run")])
                for key, argv in commands.items():
                    rule = schema["properties"]["operator_commands"]["properties"][key]
                    self.assertEqual(len(argv), rule["minItems"])
                    self.assertEqual(len(argv), rule["maxItems"])
                self.assertEqual(service.control_plane.get_run(run_id), before)
                self.assertEqual(runtime.calls, [])
                self.assertEqual(service.control_plane.list_audit_events(
                    run_id=run_id, event_type="run_resumed"), [])

                status, output, errors = _invoke(commands["approve_run"][1:])
                self.assertEqual((status, json.loads(output)["status"], errors), (0, "waiting", ""))
                second = service.control_plane.get_run(run_id)
                for stale in (commands["approve_run"], commands["reject_run"]):
                    self.assertEqual(_invoke(stale[1:]), (1, "", "run is not waiting\n"))
                self.assertEqual(runtime.calls, ["effect_one"])
                self.assertEqual(service.control_plane.get_run(run_id), second)

                status, output, errors = _invoke(_review(run_id, url, token, "--format", "json"))
                self.assertEqual((status, errors), (0, ""))
                refreshed = json.loads(output)
                self.assertEqual(refreshed["waiting_event_sequence"], _sequence(second))
                self.assertGreater(refreshed["waiting_event_sequence"], first["waiting_event_sequence"])
                self.assertEqual(runtime.calls, ["effect_one"])
                decision = "approve_run" if approve_second else "reject_run"
                status, output, errors = _invoke(refreshed["operator_commands"][decision][1:])
                self.assertEqual((status, json.loads(output)["status"], errors),
                                 (0, "completed" if approve_second else "failed", ""))
                self.assertEqual(runtime.calls, ["effect_one", "effect_two", "effect_three"]
                                 if approve_second else ["effect_one"])

                status, output, errors = _invoke(_review(run_id, url, token, "--format", "json"))
                self.assertEqual((status, errors), (0, ""))
                terminal = json.loads(output)
                self.assertEqual(terminal["status"], "not_waiting")
                self.assertEqual(set(terminal["operator_commands"]), {"inspect_run"})

    def test_review_refuses_inconsistent_or_ambiguous_gate_evidence(self):
        with TemporaryDirectory() as tmp:
            control, _, waiting = _control(Path(tmp))
            run_id = waiting["run_id"]
            original = build_run_detail_from_control(control, run_id)
            args = _review(run_id, "https://service.example", Path(tmp) / "token", "--format", "json")
            for variant in ("count", "ordinal", "empty", "mismatched", "superseded", "truncated_id"):
                with self.subTest(variant=variant):
                    detail = json.loads(json.dumps(original))
                    event = detail["events"][-1]
                    self.assertEqual(event["type"], "human_gate_waiting")
                    if variant == "count":
                        detail["run"]["event_count"] += 1
                    elif variant == "ordinal":
                        event["sequence"] += 1
                    elif variant == "empty":
                        detail["events"] = []
                        detail["window"].update(returned=0, truncated=True)
                    elif variant == "mismatched":
                        event["node_id"] = "different_node"
                    elif variant == "superseded":
                        event["type"] = "human_gate_resumed"
                    else:
                        event["node_id"] = detail["run"]["current_node"] = "n" * 256
                    with patch("skill2workflow.service_client.fetch_run_detail", return_value=detail):
                        status, output, errors = _invoke(args)
                    if variant in ("count", "ordinal", "empty"):
                        self.assertEqual((status, output, errors), (1, "", "service approval review unavailable\n"))
                    else:
                        self.assertEqual((status, errors), (0, ""))
                        report = json.loads(output)
                        self.assertEqual(report["status"], "waiting_evidence_unavailable")
                        self.assertIsNone(report["waiting_event_sequence"])
                        self.assertEqual(set(report["operator_commands"]), {"inspect_run"})

    def test_service_detail_rejects_duplicate_json_over_authenticated_get(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control, _, waiting = _control(root)
            token = root / "token"
            token.write_text(AUTH_TOKEN, encoding="utf-8")
            token.chmod(0o600)
            valid = json.dumps(build_run_detail_from_control(control, waiting["run_id"])).encode("utf-8")
            ambiguous = b'{"window":{},' + valid[1:]  # A last-wins parser would accept this.
            requests = []

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    requests.append((self.command, self.path, self.headers.get("Authorization")))
                    body = valid if len(requests) == 1 else ambiguous
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            server = HTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                args = _review(waiting["run_id"], url, token, "--format", "json")
                status, output, errors = _invoke(args)
                self.assertEqual((status, errors), (0, ""))
                self.assertEqual(json.loads(output)["status"], "ready_for_review")
                self.assertEqual(_invoke(args), (1, "", "service action unavailable\n"))
                self.assertEqual(requests, [("GET", f"/runs/{waiting['run_id']}", f"Bearer {AUTH_TOKEN}")] * 2)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())

    def test_refused_origin_cannot_read_credentials_or_print_embedded_values(self):
        for url in ("https://private-user:private-password@service.example", "http://service.example", "https://service.example/\n"):
            with self.subTest(url=url), patch("skill2workflow.service_client.fetch_run_detail") as fetch:
                status, output, errors = _invoke(_review("run_example", url, "/unused/token"))
                self.assertEqual((status, output), (1, ""))
                self.assertIn("service URL", errors)
                self.assertNotIn("private-", errors)
                fetch.assert_not_called()
