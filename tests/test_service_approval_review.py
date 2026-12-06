import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from skill2workflow.dashboard import build_run_detail_from_control
from tests.support.approvals import ApprovalReviewCase
from tests.support.http import LoopbackServer, bearer_file, json_peer
from tests.test_approval_preconditions import _control, _service
from tests.test_approval_review import _invoke
from tests.test_service import AUTH_TOKEN


SCHEMA = Path(__file__).resolve().parents[1] / "schemas/service-approval-review-0.1.0.schema.json"


def _review(run_id, url, token, *extra):
    return ["service-approval-review", run_id, "--service-url", url,
            "--auth-token-file", str(token), *extra]


class ServiceApprovalReviewTests(ApprovalReviewCase):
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

                review = _review(run_id, url, token)
                first, pasted = self.review_commands(review, SCHEMA, waiting, AUTH_TOKEN)
                self.assertEqual(first["service_url"], f"http://127.0.0.1:{port}")
                self.assertEqual(service.control_plane.get_run(run_id), before)
                self.assertEqual(runtime.calls, [])
                self.assertEqual(service.control_plane.list_audit_events(run_id=run_id, event_type="run_resumed"), [])

                second = self.advance_and_check_stale(service.control_plane, run_id, pasted, "run is not waiting\n")
                self.assertEqual(runtime.calls, ["effect_one"])
                commands = self.next_commands(review, first, second)
                self.assertEqual(runtime.calls, ["effect_one"])
                choice = "approve_run" if approve_second else "reject_run"
                self.decide(commands[choice], "completed" if approve_second else "failed")
                self.assertEqual(runtime.calls, ["effect_one", "effect_two", "effect_three"]
                                 if approve_second else ["effect_one"])
                self.assert_inspect_only(self.review_json(review), "not_waiting")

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
                        self.assert_inspect_only(report, "waiting_evidence_unavailable")

    def test_service_detail_rejects_duplicate_json_over_authenticated_get(self):
        with TemporaryDirectory() as tmp:
            control, _, waiting = _control(Path(tmp))
            run_id = waiting["run_id"]
            valid = json.dumps(build_run_detail_from_control(control, run_id)).encode("utf-8")
            ambiguous = b'{"window":{},' + valid[1:]  # A last-wins parser would accept this.
            requests = []

            def reply(_path):
                return valid if len(requests) == 1 else ambiguous

            handler = json_peer("GET", reply, observed=requests, fields=("method", "path", "authorization"))
            with LoopbackServer(handler) as peer, bearer_file(AUTH_TOKEN) as token:
                args = _review(run_id, peer.url(), token, "--format", "json")
                status, output, errors = _invoke(args)
                self.assertEqual((status, errors), (0, ""))
                self.assertEqual(json.loads(output)["status"], "ready_for_review")
                self.assertEqual(_invoke(args), (1, "", "service action unavailable\n"))
            expected = {"method": "GET", "path": f"/runs/{run_id}", "authorization": f"Bearer {AUTH_TOKEN}"}
            self.assertEqual(requests, [expected, expected])

    def test_refused_origin_cannot_read_credentials_or_print_embedded_values(self):
        for url in ("https://private-user:private-password@service.example", "http://service.example", "https://service.example/\n"):
            with self.subTest(url=url), patch("skill2workflow.service_client.fetch_run_detail") as fetch:
                errors = _invoke(_review("run_example", url, "/unused/token")).refusal(self)
                self.assertIn("service URL", errors)
                self.assertNotIn("private-", errors)
                fetch.assert_not_called()
