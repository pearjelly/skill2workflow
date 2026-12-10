from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.client import WorkflowClient
from skill2workflow.domain.api import Trigger
from skill2workflow.service_client import ServiceActionError


class ClientContractTests(TestCase):
    def test_remote_client_does_not_import_the_local_backup_runtime(self):
        import subprocess
        import sys

        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from skill2workflow.client import WorkflowClient
client = WorkflowClient("http://127.0.0.1", Path("unused"))
assert client.service_url == "http://127.0.0.1"
assert "skill2workflow.backup" not in sys.modules
"""
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-I", "-c", script, str(root / "src")],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_loopback_http_requests_do_not_initialize_https(self):
        from urllib.request import HTTPSHandler
        from skill2workflow.service_client import fetch_service_probe
        from tests.support.http import GATEWAY_TOKEN, LoopbackServer, bearer_file, json_peer
        from tests.test_service_client import PROBE_HEALTH, PROBE_READY

        payloads = {"/healthz": PROBE_HEALTH, "/readyz": PROBE_READY, "/api/v1/workspace-access": {"role": "admin"}}
        requests = []
        with LoopbackServer(json_peer("GET", payloads.get, observed=requests)) as peer, bearer_file(GATEWAY_TOKEN) as token:
            with patch.object(HTTPSHandler, "__init__", side_effect=AssertionError("unexpected TLS setup")):
                self.assertEqual(fetch_service_probe(peer.url())["status"], "ready")
                self.assertEqual(WorkflowClient(peer.url(), token).access().role, "admin")
        self.assertEqual(requests, [
            {"path": "/healthz", "authorization": None}, {"path": "/readyz", "authorization": None},
            {"path": "/api/v1/workspace-access", "authorization": f"Bearer {GATEWAY_TOKEN}"},
        ])

    def test_interrupt_while_http_response_initializes_preserves_clean_stderr(self):
        import gc
        import http.client
        import socket
        import sys
        from skill2workflow.client.transport import open_response

        client, peer = socket.socketpair()
        with client, peer, patch.object(http.client.HTTPConnection, "connect", lambda connection: setattr(connection, "sock", client)):
            with patch.object(sys, "unraisablehook") as unraisable:
                with patch.object(http.client.HTTPResponse, "__init__", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    with open_response("http://127.0.0.1/test", method="GET", timeout=1):
                        self.fail("interrupted response reached caller")
                gc.collect()
                unraisable.assert_not_called()

    def test_release_preflight_remains_bound_to_the_draft_sent_before_the_response(self):
        from skill2workflow.client.operations import post_workflow_release_preflight
        from skill2workflow.preflight import build_workflow_release_request_preflight
        from tests.test_http_request_preflight import _example

        draft = _example()

        def respond(_url, _token, _route, body, **options):
            reply = build_workflow_release_request_preflight(body["workflow"], None, input_present=False)
            draft["nodes"].clear()
            return reply

        with patch("skill2workflow.client.operations._post_json", side_effect=respond):
            report = post_workflow_release_preflight("http://127.0.0.1", Path("unused"), draft, http_request_checks=True)
        self.assertGreater(report["preflight"]["summary"]["node_count"], 0)

    def test_route_urls_encode_segments_and_preserve_legacy_and_durable_targets(self):
        from skill2workflow.service_routes import ENDPOINTS, ROUTES, resolve, url_for

        self.assertEqual(len(ROUTES), len({route.operation for route in ROUTES}))
        self.assertEqual(url_for("run_resume", run_id="run_one"), "/runs/run_one/resume")
        self.assertEqual(url_for("submit_resume", run_id="run_one"), "/api/v1/runs/run_one/resume")
        path = url_for("workflow_diff", workflow_id="客户 A", from_version="v#1", to_version="v?2")
        self.assertEqual(resolve("GET", path)[1][0], (("客户 A", "v#1", "v?2"),))
        self.assertEqual(ENDPOINTS["recurring_schedule_enable"].method, "POST")
        self.assertTrue(url_for("recurring_schedule_disable", schedule_id="monthly").endswith("/monthly/disable"))
        with self.assertRaises(ValueError):
            url_for("run_detail", run_id="run_one", private="unrelated")
        with self.assertRaises(ValueError):
            url_for("run_detail")

    def test_discovery_binds_requested_filter_and_page_size(self):
        from skill2workflow.domain.resources import AUDIT_EVENTS
        from tests.support.service_reports import audit_page
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        with patch("skill2workflow.client.operations._get_json", return_value=audit_page("run_a")):
            for options in ({"run_id": "run_b", "max_items": 10}, {"run_id": "run_a", "max_items": 3}):
                with self.subTest(options=options), self.assertRaises(ServiceActionError):
                    sdk.read(AUDIT_EVENTS, **options)

    def test_audit_page_checks_each_record_and_omitted_filters(self):
        from skill2workflow.domain.resources import AUDIT_EVENTS
        from tests.support.service_reports import audit_page
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        response = audit_page("run_a")
        for options in ({"run_id": "run_a", "max_items": 10}, {**response["filters"], "max_items": 10}):
            if "workflow_id" in options:
                response["events"][0]["run_id"] = "run_other"
            with self.subTest(options=options), patch("skill2workflow.client.operations._get_json", return_value=response):
                with self.assertRaises(ServiceActionError):
                    sdk.read(AUDIT_EVENTS, **options)

    def test_last_run_page_keeps_the_filtered_total_after_a_cursor(self):
        from tempfile import TemporaryDirectory
        from skill2workflow.domain.resources import RUN_PAGE
        from tests.support.runtime import serving
        from tests.test_service import _service_config, _workflow
        with TemporaryDirectory() as tmp, serving(_service_config(Path(tmp))) as runtime:
            control = runtime.control_plane
            control.publish_workflow(_workflow())
            ids = {control.run_published_workflow("workflow_service", "0.1.0")["run_id"] for _ in range(2)}
            sdk = WorkflowClient("http://127.0.0.1:" + str(runtime.server_address[1]), runtime.config.auth_token_file)
            first = sdk.read(RUN_PAGE, status="completed", max_items=1)
            last = sdk.read(RUN_PAGE, status="completed", max_items=1, cursor=first.window.next_cursor)
            self.assertEqual(ids, {first.runs[0].run_id, last.runs[0].run_id})
            self.assertTrue(first.window.has_more)
            self.assertFalse(last.window.has_more)
            self.assertEqual(last.window.total, 2)
            self.assertIsNone(last.window.next_cursor)

    def test_discovery_default_page_binds_the_window_without_changing_the_url(self):
        from skill2workflow.domain.resources import DISPATCH_PAGE
        from tests.support.service_reports import dispatch_page
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        body = dispatch_page()
        with patch("skill2workflow.client.operations._get_json", return_value=body) as get:
            with self.assertRaisesRegex(ServiceActionError, "different page size"):
                sdk.read(DISPATCH_PAGE)
            self.assertEqual(get.call_args.args[2], "/api/v1/recurring-schedule-dispatch-pages")
            body["window"]["max_items"] = 100
            self.assertEqual(sdk.read(DISPATCH_PAGE).window.max_items, 100)

    def test_dispatch_page_is_bound_to_requested_window_and_schedule(self):
        from skill2workflow.service_client import fetch_recurring_schedule_dispatch_page
        from tests.support.service_reports import dispatch_page
        for schedule_id, max_items in (("schedule_hourly_report", 2), ("schedule_b", 1)):
            with self.subTest(schedule=schedule_id, size=max_items):
                with patch("skill2workflow.client.operations._get_json", return_value=dispatch_page("schedule_hourly_report")):
                    with self.assertRaises(ServiceActionError):
                        fetch_recurring_schedule_dispatch_page("http://127.0.0.1", Path("unused"),
                                                               schedule_id=schedule_id, max_items=max_items)

    def test_schedule_sdk_requires_the_observed_revision_and_redacts_receipts(self):
        from tempfile import TemporaryDirectory
        from tests.support.runtime import serving_address
        from tests.test_recurring_schedule_update_receipt import _definition, _operation, SCHEDULE
        from tests.test_service import _service_config
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            with serving_address(config) as (host, port):
                sdk = WorkflowClient(f"http://{host}:{port}", config.auth_token_file)
                created = sdk.create_schedule(_definition("private-schedule-input"))
                self.assertTrue(created.created)
                initial = sdk.schedule(SCHEDULE)
                op = _operation(8)
                changed = sdk.patch_schedule(initial, {"interval_seconds": 180}, operation_id=op)
                self.assertEqual(changed.interval_seconds, 180)
                confirmed = sdk.schedule_receipt(op)
                self.assertEqual(confirmed.previous_revision, initial.revision)
                with self.assertRaises(ServiceActionError) as stale:
                    sdk.set_schedule_enabled(initial, True)
                self.assertEqual(stale.exception.status_code, 409)
                current = sdk.schedule(SCHEDULE)
                self.assertEqual(current.revision, confirmed.revision)
                self.assertTrue(sdk.set_schedule_enabled(current, True).changed)
                disabled = sdk.update_schedule(sdk.schedule(SCHEDULE), _definition("updated-private-input"))
                self.assertFalse(disabled.enabled)
                self.assertTrue(sdk.delete_schedule(sdk.schedule(SCHEDULE)).deleted)
                self.assertNotIn("private", confirmed.model_dump_json())

    def test_schedule_toggle_binds_both_id_and_requested_state_before_confirming_a_guarded_write(self):
        from skill2workflow.service_client import post_recurring_schedule_state
        from tests.support.http import authenticated_peer, json_peer
        from tests.support.service_reports import schedule_state

        reply = schedule_state(enabled=False)
        guards = dict(expected_next_run_at="2099-08-11T00:00:00Z", expected_revision="schedrev_" + "a" * 32)
        for schedule_id, enabled in (("another_schedule", False), (reply["schedule_id"], True)):
            for receipt in ({}, {"operation_id": "schedop_" + "a" * 32}):
                with self.subTest(schedule=schedule_id, enabled=enabled, guarded=bool(receipt)):
                    with authenticated_peer(json_peer("POST", reply), "t" * 32) as (url, token):
                        message = "outcome unconfirmed" if receipt else "service action unavailable"
                        with self.assertRaisesRegex(ServiceActionError, message):
                            post_recurring_schedule_state(url, token, schedule_id, enabled, **guards, **receipt)

    def test_guarded_approval_network_and_invalid_receipts_remain_unconfirmed(self):
        from skill2workflow.client.operations import ApprovalOutcomeUnconfirmed
        from skill2workflow.domain.api import Resume
        from tests.support.http import authenticated_peer, json_peer
        vote = Resume(approved=True, form={"memo": "private"}, expected_waiting_sequence=4)
        for status, reply in ((503, {}), (200, {"run_id": "run_x", "status": "running", "approved": True}),
                              (200, {"run_id": "run_x", "status": "waiting", "approved": True, "votes_recorded": -1})):
            observed = []
            with self.subTest(reply=reply), authenticated_peer(json_peer("POST", reply, status=status, observed=observed), "t" * 32) as (url, token):
                with self.assertRaises(ApprovalOutcomeUnconfirmed) as error:
                    WorkflowClient(url, token).resume("run_x", vote, wait_ms=1000)
                self.assertEqual(error.exception.status_code, status)
                self.assertEqual(len(observed), 1)

    def test_sdk_encodes_target_before_checking_wait_budget(self):
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        with self.assertRaises(UnicodeEncodeError):
            sdk.trigger("draft" + chr(0xD800), "1", Trigger(), wait_ms=-1)

    def test_sdk_rejects_requests_that_exceed_each_http_resources_byte_limit_before_sending(self):
        from skill2workflow._skill_source import MAX_SKILL_FILE_BYTES
        from skill2workflow.domain.api import SkillCompile, Trigger
        from skill2workflow.webhooks import MAX_REQUEST_BODY_BYTES
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        with patch("skill2workflow.client.operations._request_json") as send:
            for submit in (lambda: sdk.trigger("demo", "1", Trigger(input={"text": "x" * MAX_REQUEST_BODY_BYTES})),
                           lambda: sdk.compile(SkillCompile(skill_markdown="x" * (MAX_SKILL_FILE_BYTES + 1024)))):
                with self.subTest(submit=submit):
                    with self.assertRaises(ServiceActionError) as error:
                        submit()
                    self.assertEqual(error.exception.status_code, 413)
            send.assert_not_called()

    def test_openapi_uses_domain_types_without_reading_schema_files(self):
        from skill2workflow.api.app import create_app
        from skill2workflow.domain.api import HTTP_RESPONSES
        from skill2workflow.domain.requests import OPERATIONS
        from skill2workflow.domain.resources import DISCOVERY
        from skill2workflow.service_routes import ENDPOINTS
        app = create_app()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("read static contract")):
            schema = app.openapi()
        self.assertIn("RunEventPage020", schema["components"]["schemas"])
        self.assertEqual(schema["security"], [{"Bearer": []}])
        self.assertEqual(schema["paths"]["/healthz"]["get"]["security"], [])
        submit = schema["paths"]["/api/v1/triggers/{workflow_id}/{version}"]["post"]
        self.assertIn("wait_ms", {entry["name"] for entry in submit["parameters"]})
        json_routes = set(HTTP_RESPONSES) | set(OPERATIONS) | {item.operation for item in DISCOVERY}
        self.assertEqual(set(ENDPOINTS) - json_routes, {"metrics", "run_event_stream"})
        for path, methods in schema["paths"].items():
            for method, operation in methods.items():
                if method in {"post", "put", "patch", "delete"}:
                    with self.subTest(path=path, method=method):
                        self.assertIn("requestBody", operation)
                for code, response in operation["responses"].items():
                    content = response.get("content", {})
                    if code.startswith("2") and "application/json" in content:
                        with self.subTest(path=path, method=method, status=code):
                            self.assertTrue(content["application/json"]["schema"])

    def test_review_dag_forms_with_typed_client_and_legacy_projections(self):
        from copy import deepcopy
        from tempfile import TemporaryDirectory
        from skill2workflow.client import operations
        from tests.test_dag_runner import dag
        from tests.test_http_json_admission import _runtime
        from tests.test_service import _service_config

        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            with _runtime(config) as (host, port):
                url = f"http://{host}:{port}"
                token = config.auth_token_file
                sdk = WorkflowClient(url, token)
                old = dag()
                gate = old["nodes"][2]
                gate.update(type="human_gate", connector={"id": "manual", "kind": "manual"},
                            form_schema={"type": "object", "properties": {"memo": {"type": "string"}}},
                            quorum={"required": 1, "approvers": ["alice", "bob"]})
                new = deepcopy(old)
                new["workflow"]["version"] = "2"
                new["nodes"][2]["quorum"]["required"] = 2
                new["nodes"][2]["form_schema"]["required"] = ["memo"]
                revisions = []
                for draft in (old, new):
                    review = sdk.review_publication(draft)
                    revisions.append(sdk.publish(draft, expected_candidate_checksum=review.candidate_checksum))
                preflight = sdk.preflight("fan", "2", report_version="0.3.0")
                self.assertTrue(preflight.ready)
                self.assertEqual(preflight.nodes[1].type, "parallel")
                self.assertEqual(operations.fetch_workflow_preflight(url, token, "fan", "2", http_request_checks=True),
                                 preflight.model_dump(by_alias=True, exclude_unset=True))
                explanation = sdk.explain("fan", "2")
                self.assertEqual(explanation.summary.human_gate_count, 1)
                self.assertEqual(explanation.nodes[1].type, "parallel")
                page = sdk.explanation_page("fan", "2", node_page=1)
                self.assertEqual([row.behavior for row in page.nodes[1:3]], ["parallel", "wait_for_approval"])
                self.assertEqual(sdk.explanation_page("fan", "2", node_page=1, expected_checksum=page.workflow_checksum), page)
                for options, code in (({"node_page": 2}, 400), ({"node_page": 1, "expected_checksum": "0"*64}, 409)):
                    with self.assertRaises(ServiceActionError) as rejected:
                        sdk.explanation_page("fan", "2", **options)
                    self.assertEqual(rejected.exception.status_code, code)
                self.assertEqual(sdk.diff("fan", "1", "2").changes.nodes.changed, ["left"])
                self.assertEqual(sdk.topology("fan", "2").nodes[2].quorum.required, 2)
                self.assertEqual(sdk.promote("fan", "2", alias="stable").alias, "stable")
                receipt = sdk.deprecate("fan", "1", expected_checksum=revisions[0].checksum, expected_aliases=[])
                self.assertEqual((receipt.version, receipt.status), ("1", "deprecated"))

    def test_cancel_binds_receipt_identity_and_requires_a_status(self):
        sdk = WorkflowClient("http://127.0.0.1", Path("unused"))
        for response in ({"run_id": "run_other", "status": "cancelled"}, {"run_id": "run_test", "status": ""}):
            with self.subTest(response=response), patch("skill2workflow.client.operations._post_json",
                                                         return_value=response), self.assertRaises(ServiceActionError):
                sdk.cancel("run_test")

    def test_sdk_validation_errors_do_not_expose_unreviewed_response_values(self):
        from tests.support.http import authenticated_peer, json_peer
        malformed = {"job_id": "job_" + "a" * 32, "operation": {"private": "response-canary"}}
        with authenticated_peer(json_peer("GET", malformed), "t" * 32) as (url, token), self.assertRaises(ServiceActionError) as caught:
            WorkflowClient(url, token).job(malformed["job_id"])
        self.assertEqual(caught.exception.status_code, 0)
        self.assertNotIn("response-canary", str(caught.exception))

    def test_job_admission_checks_one_wire_representation_then_binds_its_operation(self):
        from skill2workflow.domain.api import Job, Signal
        from tests.support.http import authenticated_peer, json_peer

        job = {"job_id": "job_" + "a" * 32, "operation": "signal", "run_id": "run_test", "status": "queued"}
        for operation, status in (("signal", None), ("resume", 0)):
            body = {**job, "operation": operation}
            with self.subTest(operation=operation), authenticated_peer(json_peer("POST", body, status=202), "t" * 32) as (url, token):
                sdk = WorkflowClient(url, token)
                with patch.object(Job, "model_validate", wraps=Job.model_validate) as admit:
                    if status is None:
                        self.assertEqual(sdk.signal("run_test", Signal(signal="ready", payload={}, expected_waiting_sequence=1)).operation, "signal")
                    else:
                        with self.assertRaises(ServiceActionError) as error:
                            sdk.signal("run_test", Signal(signal="ready", payload={}, expected_waiting_sequence=1))
                        self.assertEqual(error.exception.status_code, status)
                    admit.assert_called_once_with(body)

    def test_durable_sdk_validates_the_representation_for_the_actual_http_status(self):
        from tests.support.http import authenticated_peer, json_peer
        from tests.test_service import AUTH_TOKEN
        job = {"job_id": "job_" + "a" * 32, "operation": "trigger", "run_id": "run_test", "status": "queued"}
        receipt = {"trigger_id": "trigger_example", "workflow_id": "example", "workflow_version": "2",
                   "run_id": "run_test", "run_status": "completed", "source": "local-webhook",
                   "idempotency_key": "", "input_keys": []}
        for status, payload in ((200, job), (202, receipt)):
            with self.subTest(status=status), authenticated_peer(json_peer("POST", payload, status=status), AUTH_TOKEN) as (url, token):
                with self.assertRaises(ServiceActionError) as error:
                    WorkflowClient(url, token).trigger("example", "2", Trigger(), wait_ms=100)
                self.assertEqual(error.exception.status_code, status)

    def test_trigger_receipt_binds_requested_version_and_allows_workflow_aliases(self):
        from tests.support.http import authenticated_peer, json_peer
        receipt = {"trigger_id": "trigger_example", "workflow_id": "example", "workflow_version": "2.0",
                   "run_id": "run_test", "run_status": "waiting", "source": "local-webhook",
                   "idempotency_key": "", "input_keys": []}
        with authenticated_peer(json_peer("POST", {**receipt, "run_id": "another/resource"}), "t" * 32) as (url, token):
            sdk = WorkflowClient(url, token)
            with self.assertRaises(ServiceActionError):
                sdk.trigger("example", "2.0", Trigger(), wait_ms=100)
        handler = json_peer("POST", receipt)
        with authenticated_peer(handler, "t" * 32, handler) as (url, token):
            sdk = WorkflowClient(url, token)
            with self.assertRaises(ServiceActionError):
                sdk.trigger("example", "1.0", Trigger(), wait_ms=100)
            self.assertEqual(sdk.trigger("example", "stable", Trigger(), wait_ms=100).workflow_version, "2.0")
