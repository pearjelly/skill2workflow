import copy
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.skill2workflow_testing.service import linear_workflow
from tests.http_fixtures import HTTPServer
from tests.support.http import LoopbackServer, authenticated_peer, bearer_file, json_peer, request_peer, send_json as _send_json
from tests.support.service_reports import (
    filtered_run_page, probe_report, run_listing, run_status_counts, schedule_deleted, schedule_write, workflow_diff, workflow_inventory, workflow_receipt,
    artifact_report, audit_consistency, backup_inventory, backup_page, backup_plan, backup_readiness, dispatch_review,
    audit_integrity, audit_page, schedule_state, dispatch_list, dispatch_page,
    release_preflight, release_target_review, runtime_info, schedule_list, trigger_receipt,
)

from skill2workflow.artifact_io import publication_candidate_checksum
from skill2workflow.service_client import (
    MAX_SERVICE_ACTION_RESPONSE_BYTES,
    MAX_SUPPORT_BUNDLE_RESPONSE_BYTES,
    MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES,
    MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES,
    MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES,
    MAX_BACKUP_READINESS_RESPONSE_BYTES,
    MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES,
    MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES,
    MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES,
    MAX_RETENTION_READINESS_RESPONSE_BYTES,
    MAX_OPERATIONAL_READINESS_RESPONSE_BYTES,
    SERVICE_PROBE_SCHEMA_VERSION,
    SERVICE_WAIT_MAX_POLL_INTERVAL_SECONDS,
    SERVICE_WAIT_MAX_TIMEOUT_SECONDS,
    MAX_AUDIT_INTEGRITY_RESPONSE_BYTES,
    MAX_RUNTIME_INFO_RESPONSE_BYTES,
    MAX_REMOTE_TRIGGER_REQUEST_BYTES,
    MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES,
    ServiceActionError,
    service_endpoint,
    post_recurring_schedule_state,
    post_recurring_schedule_create,
    put_recurring_schedule_update,
    patch_recurring_schedule,
    delete_recurring_schedule,
    post_run_cancel,
    post_run_resume,
    fetch_run_detail,
    fetch_run_list,
    fetch_run_page,
    fetch_audit_events,
    fetch_recurring_schedule_list,
    fetch_recurring_schedule_dispatches,
    fetch_recurring_schedule_dispatch_page,
    fetch_recurring_schedule_dispatch_review,
    post_recurring_schedule_dispatch_review,
    fetch_workflow_artifact_report,
    fetch_workflow_inventory,
    fetch_backup_readiness,
    fetch_backup_inventory,
    fetch_backup_inventory_page,
    fetch_backup_retention_plan,
    fetch_retention_readiness,
    fetch_operational_readiness,
    fetch_service_probe,
    wait_for_service_ready,
    fetch_audit_integrity,
    fetch_runtime_info,
    fetch_support_bundle,
    fetch_audit_consistency,
    post_workflow_trigger,
    post_workflow_release,
    post_workflow_release_preflight,
    post_workflow_release_target_review,
    post_workflow_promotion,
    post_workflow_deprecation,
    fetch_workflow_diff,
)


AUTH_TOKEN = "service-client-test-token-0123456789abcdef"
RUN_ID = "run_service_client_001"
PROBE_HEALTH = {"service": "skill2workflow", "status": "ok"}
PROBE_READY = {"service": "skill2workflow", "status": "ready", "storage": "sqlite"}
PROBE_NOT_READY = {"service": "skill2workflow", "status": "not_ready"}


class ServiceClientTests(TestCase):
    def probe_service(self, ready=PROBE_READY, *, status=200, health=PROBE_HEALTH, health_status=200, headers=None):
        observed = []
        with request_peer(
            json_peer("GET", health, status=health_status, observed=observed, headers=headers),
            json_peer("GET", ready, status=status, observed=observed, headers=headers),
        ) as url:
            report = fetch_service_probe(url)
        self.assertEqual(observed, [{"path": path, "authorization": None} for path in ("/healthz", "/readyz")])
        return report

    @contextmanager
    def assert_peer(self, *exchanges):
        observed, expected, handlers = [], [], []
        for method, path, body, response in exchanges:
            entry = {"method": method, "path": path, "authorization": f"Bearer {AUTH_TOKEN}", "body": body}
            if method == "GET":
                entry["content_length"] = None
            expected.append(entry)
            handlers.append(json_peer(method, response, observed=observed, raw_body=isinstance(body, bytes),
                                      fields=tuple(entry)))
        with authenticated_peer(handlers[0], AUTH_TOKEN, *handlers[1:]) as remote:
            yield remote
        self.assertEqual(observed, expected)

    def assert_wire(self, fetch, method, path, payload, *args, body=b"", **options):
        with self.assert_peer((method, path, body, payload)) as (url, token_file):
            report = fetch(url, token_file, *args, **options)
        self.assertEqual(report, payload)
        return report

    def assert_oversize_refused(self, fetch, limit, *args, method="GET"):
        with authenticated_peer(json_peer(method, b"x" * (limit + 1)), AUTH_TOKEN) as (url, token_file):
            with self.assertRaises(ServiceActionError):
                fetch(url, token_file, *args)

    def test_preflight_rejects_malformed_status_and_nonboolean_safety(self):
        from skill2workflow.preflight import build_workflow_preflight
        from skill2workflow.service_client import fetch_workflow_preflight
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        workflow['workflow']['status'] = 'published'
        for detailed in (False, True):
            report = build_workflow_preflight(workflow, http_mapping_checks=detailed)
            for location, value in ((('workflow', 'status'), ['private-canary']),
                                    (('input', 'status'), {'private-canary': True}),
                                    (('nodes', 0, 'input_mapping', 'status'), ['private-canary']),
                                    (('safety', 'side_effect_free'), 1),
                                    (('safety', 'connector_calls'), 0),
                                    (('safety', 'credentials_resolved'), 0),
                                    (('safety', 'raw_values_included'), 0)):
                bad = json.loads(json.dumps(report))
                target = bad
                for key in location[:-1]:
                    target = target[key]
                target[location[-1]] = value
                with self.subTest(detailed=detailed, location=location), patch('skill2workflow.service_client._post_json', return_value=bad):
                    with self.assertRaises(ServiceActionError) as error:
                        fetch_workflow_preflight('http://127.0.0.1:1', Path('/unused'),
                                                 workflow['workflow']['id'], workflow['workflow']['version'],
                                                 http_mapping_checks=detailed)
                    self.assertEqual(str(error.exception), 'service action unavailable')

    def test_http_preflight_version_and_value_free_response_are_strict(self):
        from skill2workflow.preflight import build_workflow_preflight
        from skill2workflow.service_client import fetch_workflow_preflight
        fixture = Path(__file__).resolve().parents[1] / 'examples/workflows/http-connector.workflow.json'
        workflow = json.loads(fixture.read_text(encoding='utf-8'))
        workflow['workflow']['status'] = 'published'
        node = next(item for item in workflow['nodes'] if item.get('connector', {}).get('id') == 'http')
        node['connector']['request']['input_mapping'] = [{'from': '/input/v', 'to': '/query/v'}]
        report = build_workflow_preflight(workflow, {'v': {}}, input_present=True, http_mapping_checks=True)
        workflow_id, version = workflow['workflow']['id'], workflow['workflow']['version']
        def fetch(**kwargs):
            return fetch_workflow_preflight('http://127.0.0.1:1', Path('/unused'), workflow_id, version, **kwargs)
        with patch('skill2workflow.service_client._post_json', return_value=report) as post:
            self.assertEqual(fetch(input_value={'v': {}}, input_present=True, http_mapping_checks=True), report)
            self.assertEqual(post.call_args.args[3], {'input': {'v': {}}, 'report_version': '0.2.0'})
        legacy = build_workflow_preflight(workflow, {'v': {}}, input_present=True)
        with patch('skill2workflow.service_client._post_json', return_value=legacy) as post:
            self.assertEqual(fetch(input_value={'v': {}}, input_present=True), legacy)
            self.assertEqual(post.call_args.args[3], {'input': {'v': {}}})
        with patch('skill2workflow.service_client._post_json', return_value=report):
            with self.assertRaises(ServiceActionError):
                fetch(input_value={"v": {}}, input_present=True)
        bad_reports = []
        for field, value in [('path', ['private-canary']), ('node_id', 'unknown'), ('code', 'private-canary'), ('code', ['private-canary'])]:
            bad = json.loads(json.dumps(report))
            bad["issues"][0][field] = value
            bad_reports.append(bad)
        bad = json.loads(json.dumps(report))
        bad["schema_version"] = "skill2workflow-workflow-preflight-0.1.0"
        bad_reports.append(bad)
        bad = json.loads(json.dumps(report))
        bad["nodes"].append(dict(bad["nodes"][0]))
        bad["summary"]["node_count"] += 1
        bad_reports.append(bad)
        bad = json.loads(json.dumps(report))
        next(item for item in bad["nodes"] if item["id"] == node["id"])["type"] = "step"
        bad_reports.append(bad)
        bad = json.loads(json.dumps(report))
        next(item for item in bad["nodes"] if item["id"] == node["id"])["connector"]["id"] = "other"
        bad_reports.append(bad)
        for bad in bad_reports:
            with self.subTest(bad=bad), patch('skill2workflow.service_client._post_json', return_value=bad):
                with self.assertRaises(ServiceActionError):
                    fetch(input_value={"v": {}}, input_present=True, http_mapping_checks=True)
        with patch('skill2workflow.service_client._post_json') as post:
            with self.assertRaises(ValueError):
                fetch(http_mapping_checks=1)
            post.assert_not_called()

    def test_plain_localhost_cannot_be_redirected_by_resolver(self):
        if not socket.has_ipv6:
            self.skipTest('IPv6 unavailable')

        class IPv6Server(HTTPServer):
            address_family = socket.AF_INET6

        observed = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.append((self.server.server_name, self.headers.get('Authorization')))
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                _send_json(self, 200, {'run_id': RUN_ID, 'status': 'cancelled'})

            def log_message(self, *_args):
                pass

        try:
            ipv4 = HTTPServer(('127.0.0.1', 0), Handler)
            ipv6 = IPv6Server(('::1', ipv4.server_port), Handler)
        except OSError:
            if 'ipv4' in locals():
                ipv4.server_close()
            self.skipTest('IPv6 loopback unavailable')
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (ipv4, ipv6)]
        for thread in threads:
            thread.start()
        real_getaddrinfo = socket.getaddrinfo

        def diverted(host, port, *args, **kwargs):
            return real_getaddrinfo('::1' if host == 'localhost' else host, port, *args, **kwargs)

        try:
            with TemporaryDirectory() as temporary:
                token = Path(temporary) / 'token'
                token.write_text(AUTH_TOKEN, encoding='utf-8')
                token.chmod(0o600)
                with patch('socket.getaddrinfo', side_effect=diverted):
                    result = post_run_cancel(f'http://localhost:{ipv4.server_port}', token, RUN_ID)
            self.assertEqual(result['status'], 'cancelled')
            self.assertEqual(observed, [('127.0.0.1', 'Bearer ' + AUTH_TOKEN)])
        finally:
            for server in (ipv4, ipv6):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(3)

    def test_localhost_normalization_does_not_change_https_or_ipv6(self):
        self.assertEqual(service_endpoint('http://LOCALHOST:8080', '/runs?limit=1'), 'http://127.0.0.1:8080/runs?limit=1')
        self.assertEqual(service_endpoint('https://localhost:8443', '/runs'), 'https://localhost:8443/runs')
        self.assertEqual(service_endpoint('http://[::1]:8080', '/runs'), 'http://[::1]:8080/runs')
        self.assertEqual(service_endpoint('https://example.invalid', '/runs'), 'https://example.invalid/runs')

    def test_recurring_schedule_delete_uses_authenticated_delete_and_validates_contract(self):
        payload = schedule_deleted("schedule_hourly_report")

        result = self.assert_wire(
            delete_recurring_schedule, "DELETE", "/api/v1/recurring-schedules/schedule_hourly_report",
            payload, "schedule_hourly_report", expected_next_run_at="2026-08-11T00:00:00+00:00",
            body={'expected_next_run_at': '2026-08-11T00:00:00+00:00', 'confirm': True},
        )

        self.assertTrue(result["deleted"])

    def assert_refused_before_transport(self, cases, *, origin="https://service.example"):
        with bearer_file(AUTH_TOKEN) as token, patch("urllib.request.build_opener") as transport:
            for operation, args, options, diagnostic in cases:
                with self.subTest(operation=operation.__name__, args=args, options=options):
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        operation(origin, token, *args, **options)
                    transport.assert_not_called()

    def test_invalid_schedule_arguments_are_refused_before_transport(self):
        cases = (
            (delete_recurring_schedule, ("schedule_hourly_report",),
             {"expected_next_run_at": ""}, None),
            (put_recurring_schedule_update, ("schedule_hourly_report", _recurring_definition()),
             {"expected_next_run_at": ""}, None),
            (patch_recurring_schedule, ("schedule_hourly_report", {"trigger": {"input": {"private": "no"}}}),
             {"expected_next_run_at": "2026-08-11T00:00:00+00:00"}, None),
            (patch_recurring_schedule, ("schedule_hourly_report", {}),
             {"expected_next_run_at": "2026-08-11T00:00:00+00:00"}, None),
            (post_recurring_schedule_create, ({"schedule": "not-a-definition"},),
             {}, None),
        )
        self.assert_refused_before_transport(cases)

    def test_recurring_schedule_update_uses_authenticated_put_and_validates_redacted_contract(self):
        definition = _recurring_definition()
        definition["schedule"].update(
            {
                "workflow_id": "workflow_recurring_v2",
                "version": "2.0.0",
                "interval_seconds": 120,
            }
        )
        definition["trigger"]["input"] = {"report": "updated"}

        payload = schedule_write(
            "update", workflow_id="workflow_recurring_v2", version="2.0.0", interval=120,
            next_run_at="2026-08-11T00:01:00+00:00", changed=True,
        )

        result = self.assert_wire(
            put_recurring_schedule_update, "PUT", "/api/v1/recurring-schedules/schedule_hourly_report",
            payload, "schedule_hourly_report", definition, expected_next_run_at="2026-08-11T00:00:00+00:00",
            body={'schedule': definition, 'expected_next_run_at': '2026-08-11T00:00:00+00:00'},
        )

        self.assertTrue(result["changed"])

    def test_recurring_schedule_patch_uses_authenticated_patch_and_rejects_trigger_input(self):
        patch_fields = {"workflow_id": "workflow_recurring_v2", "version": "2.0.0", "interval_seconds": 120}

        payload = schedule_write(
            "patch", workflow_id="workflow_recurring_v2", version="2.0.0", interval=120,
            next_run_at="2026-08-11T00:01:00+00:00", changed=True,
        )

        result = self.assert_wire(
            patch_recurring_schedule, "PATCH", "/api/v1/recurring-schedules/schedule_hourly_report",
            payload, "schedule_hourly_report", patch_fields,
            expected_next_run_at="2026-08-11T00:00:00+00:00",
            body={'schedule': patch_fields, 'expected_next_run_at': '2026-08-11T00:00:00+00:00'},
        )

        self.assertTrue(result["changed"])

    def test_recurring_schedule_create_uses_authenticated_post_and_redacted_contract(self):
        definition = _recurring_definition()

        payload = schedule_write("create", created=True)

        result = self.assert_wire(
            post_recurring_schedule_create, "POST", "/api/v1/recurring-schedules", payload, definition,
            body={"schedule": definition},
        )

        self.assertTrue(result["created"])

    def test_recurring_schedule_create_accepts_replay_with_advanced_progress(self):
        definition = _recurring_definition()
        payload = schedule_write("create", next_run_at="2026-08-11T01:00:00+00:00", created=False)
        self.assert_wire(post_recurring_schedule_create, "POST", "/api/v1/recurring-schedules",
                         payload, definition, body={"schedule": definition})

    def test_audit_event_page_uses_authenticated_get_and_validates_contract(self):
        self.assert_wire(
            fetch_audit_events, "GET", "/api/v1/audit-events?max_items=10&cursor=cursor-token"
            f"&workflow_id=workflow&workflow_version=0.1.0&run_id={RUN_ID}&event_type=connector_failed",
            audit_page(RUN_ID), max_items=10, cursor="cursor-token", workflow_id="workflow",
            workflow_version="0.1.0", run_id=RUN_ID, event_type="connector_failed",
        )

    def test_invalid_identifiers_are_refused_before_transport(self):
        cases = (
            (fetch_audit_events, "https://service.example", (),
             {"event_type": "bad\nvalue"}, None),
            (post_run_cancel, "http://example.com", (RUN_ID,),
             {}, "service URL"),
            (post_run_cancel, "http://127.0.0.1:1", ("run_bad/segment",),
             {}, "safe run identifier"),
            (fetch_audit_consistency, "http://127.0.0.1:1", (), {"run_id": "../private"}, None),
        )
        for operation, origin, args, options, diagnostic in cases:
            self.assert_refused_before_transport([(operation, args, options, diagnostic)], origin=origin)


    def test_run_page_uses_authenticated_get_with_filters_and_cursor(self):
        self.assert_wire(fetch_run_page, "GET", "/api/v1/runs?max_items=10&cursor=cursor-token&status=failed&workflow_id=workflow",
                         filtered_run_page(10, failed=1, cursor="cursor-token"), status="failed",
                         workflow_id="workflow", cursor="cursor-token", max_items=10)

    def test_service_probe_returns_fixed_ready_contract_without_credentials(self):
        expected = probe_report()
        self.assertEqual(expected["schema_version"], SERVICE_PROBE_SCHEMA_VERSION)
        self.assertEqual(self.probe_service(), expected)

    def test_service_probe_distinguishes_not_ready_from_unavailable(self):
        report = self.probe_service(PROBE_NOT_READY, status=503)
        self.assertEqual(report["status"], "not_ready")
        self.assertEqual(report["health"], {"status": "ok", "http_status": 200})
        self.assertEqual(
            report["readiness"], {"status": "not_ready", "http_status": 503}
        )

    def test_service_probe_rejects_redirects_and_does_not_disclose_body(self):
        report = self.probe_service(b"", status=302, health=b"", health_status=302,
                                    headers={"Location": "https://example.invalid/secret"})
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["health"], {"status": "unavailable", "http_status": 302})
        self.assertEqual(
            report["readiness"], {"status": "unavailable", "http_status": 302}
        )
        self.assertNotIn("example.invalid", json.dumps(report))

    def test_service_probe_rejects_unsafe_origin_before_network(self):
        with self.assertRaisesRegex(ValueError, "unambiguous HTTPS"):
            fetch_service_probe("http://service.example")

    def assert_probe_sequence(self, statuses, *, timeout, sleeps):
        probes = [probe_report(status) for status in statuses]
        elapsed = []

        with patch("skill2workflow.service_client._fetch_service_probe", side_effect=probes) as probe:
            result = wait_for_service_ready("http://127.0.0.1:8080", timeout_seconds=timeout, poll_interval_seconds=2,
                                            monotonic=lambda: sum(elapsed), sleep=elapsed.append)
        self.assertEqual(result, probes[-1])
        self.assertEqual(probe.call_count, len(probes))
        self.assertEqual(elapsed, sleeps)

    def test_service_wait_polls_until_ready_with_bounded_sleep(self):
        self.assert_probe_sequence(["not_ready", "ready"], timeout=5, sleeps=[2.0])

    def test_service_wait_returns_last_not_ready_probe_at_deadline(self):
        self.assert_probe_sequence(["not_ready", "not_ready"], timeout=3, sleeps=[2.0, 1.0])

    def test_service_wait_refuses_late_ready_and_retains_the_last_complete_probe(self):
        for completed_at in (3.0, 3.5):
            with self.subTest(completed_at=completed_at):
                now, paths = [0.0], []

                def endpoint(_origin, path, *, completed_at=completed_at, now=now, paths=paths, **_options):
                    paths.append(path)
                    if path == "/healthz":
                        return {"status": "ok", "http_status": 200}
                    if len(paths) == 2:
                        return {"status": "not_ready", "http_status": 503}
                    now[0] = completed_at
                    return {"status": "ready", "http_status": 200}

                with patch("skill2workflow.service_client._fetch_probe_endpoint", side_effect=endpoint):
                    result = wait_for_service_ready(
                        "http://127.0.0.1:8080",
                        timeout_seconds=3,
                        monotonic=lambda now=now: now[0],
                        sleep=lambda seconds, now=now: now.__setitem__(0, now[0] + seconds),
                    )

                self.assertEqual(result, probe_report("not_ready"))
                self.assertEqual(paths, ["/healthz", "/readyz"] * 2)

    def test_service_wait_shares_real_transport_budget_and_does_not_contact_after_expiry(self):
        replies = {
            "/healthz": PROBE_HEALTH,
            "/readyz": PROBE_READY,
        }
        for blocked in ("/healthz", "/readyz"):
            with self.subTest(blocked=blocked):
                seen, release = [], threading.Event()

                class Handler(BaseHTTPRequestHandler):
                    def do_GET(self, blocked=blocked, release=release, seen=seen):
                        seen.append(self.path)
                        if self.path == blocked:
                            release.wait(2.5)
                        _send_json(self, 200, replies[self.path])

                    def log_message(self, *_args):
                        pass

                with LoopbackServer(Handler) as server:
                    try:
                        start = time.monotonic()
                        report = wait_for_service_ready(server.url(), timeout_seconds=0.3)
                        elapsed = time.monotonic() - start
                    finally:
                        release.set()
                self.assertLess(elapsed, 1.5)
                self.assertEqual(report["status"], "unavailable")
                self.assertEqual(seen, ["/healthz"] if blocked == "/healthz" else ["/healthz", "/readyz"])
                self.assertFalse(server.thread.is_alive())

    def test_service_wait_zero_budget_is_one_ordinary_probe(self):
        ready = {"status": "ready"}
        with patch("skill2workflow.service_client.fetch_service_probe", return_value=ready) as probe:
            self.assertIs(wait_for_service_ready("http://127.0.0.1:8080", timeout_seconds=0), ready)
            probe.assert_called_once_with("http://127.0.0.1:8080")

    def test_service_probe_refuses_duplicate_fields_in_an_otherwise_ready_reply(self):
        raw = b'{"service":"skill2workflow","status":"not_ready","status":"ready","storage":"sqlite"}'
        report = self.probe_service(raw)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["readiness"], {"status": "unavailable", "http_status": 200})

    def test_service_probe_contains_unreadable_not_ready_body(self):
        with patch("skill2workflow.service_client._decode_response", side_effect=[PROBE_HEALTH, IncompleteRead(b"partial", 1)]):
            report = self.probe_service(PROBE_NOT_READY, status=503)

        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["readiness"], {"status": "unavailable", "http_status": 503})

    def test_service_wait_rejects_unbounded_timing_options(self):
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            wait_for_service_ready(
                "http://127.0.0.1:8080",
                timeout_seconds=SERVICE_WAIT_MAX_TIMEOUT_SECONDS + 1,
            )
        with self.assertRaisesRegex(ValueError, "poll_interval_seconds"):
            wait_for_service_ready(
                "http://127.0.0.1:8080",
                poll_interval_seconds=SERVICE_WAIT_MAX_POLL_INTERVAL_SECONDS + 1,
            )
        with self.assertRaisesRegex(ValueError, "greater than 0"):
            wait_for_service_ready(
                "http://127.0.0.1:8080",
                poll_interval_seconds=0,
            )

    def test_service_workflow_inventory_uses_fixed_redacted_contract(self):
        payload = workflow_inventory("workflow_remote_release", "1.2.3")

        self.assert_wire(
            fetch_workflow_inventory, "GET", "/api/v1/workflows", payload,
        )

    def test_service_workflow_diff_uses_fixed_redacted_contract(self):
        payload = workflow_diff(
            "workflow_remote_release", "1.2.2", "1.2.3",
            production_version="1.2.2", sections=("workflow", "policies", "nodes"), added_nodes=("review",),
        )

        self.assert_wire(
            fetch_workflow_diff, "GET", "/api/v1/workflow-diffs/workflow_remote_release/1.2.2/1.2.3",
            payload, "workflow_remote_release", "1.2.2", "1.2.3",
        )

    def test_service_workflow_deprecate_uses_fixed_redacted_contract(self):
        payload = workflow_receipt("deprecation", "workflow_remote_release", "1.2.2", "deprecated", "a" * 64)

        self.assert_wire(
            post_workflow_deprecation, "POST", "/api/v1/workflow-deprecations", payload,
            "workflow_remote_release", "1.2.2",
            body={"workflow_id": "workflow_remote_release", "version": "1.2.2"},
        )

    def test_service_workflow_deprecate_sends_compare_and_swap_metadata(self):
        payload = workflow_receipt("deprecation", "workflow_remote_release", "1.2.2", "deprecated", "a" * 64)
        guard = {"expected_checksum": "a" * 64, "expected_aliases": []}
        self.assert_wire(post_workflow_deprecation, "POST", "/api/v1/workflow-deprecations", payload,
                         "workflow_remote_release", "1.2.2", **guard,
                         body={"workflow_id": "workflow_remote_release", "version": "1.2.2", **guard})

    def test_invalid_workflow_arguments_are_refused_before_transport(self):
        cases = (
            (post_workflow_deprecation, ("workflow_remote_release", "1.2.2"),
             {"expected_checksum": "a" * 64}, "precondition is incomplete"),
            (post_workflow_deprecation, ("workflow/unsafe", "1.2.3"),
             {}, "workflow_id"),
            (fetch_workflow_diff, ("workflow/unsafe", "1.0.0", "2.0.0"),
             {}, "safe workflow identifier"),
            (post_workflow_promotion, ("workflow_remote_release", "1.2.3"),
             {"alias": "../production"}, "workflow alias"),
            (post_workflow_trigger, ("workflow_remote", "0.1.0"),
             {"idempotency_key": ""}, "idempotency_key is required"),
            (post_workflow_trigger, ("../private", "0.1.0"),
             {"idempotency_key": "remote-001"}, "safe workflow identifier"),
        )
        self.assert_refused_before_transport(cases)

    def test_service_workflow_promote_uses_fixed_contract(self):
        payload = workflow_receipt(
            "promotion", "workflow_remote_release", "1.2.3", "promoted", "b" * 64, alias="production",
        )

        self.assert_wire(
            post_workflow_promotion, "POST", "/api/v1/workflow-promotions", payload,
            "workflow_remote_release", "1.2.3", alias="production", expected_current_version="1.2.2",
            body={'workflow_id': 'workflow_remote_release', 'version': '1.2.3', 'alias': 'production', 'expected_current_version': '1.2.2'},
        )

    def test_service_workflow_publish_uses_fixed_contract(self):
        workflow = _workflow_document()
        payload = workflow_receipt("release", "workflow_remote_release", "1.2.3", "published", publication_candidate_checksum(workflow))

        self.assert_wire(
            post_workflow_release, "POST", "/api/v1/workflow-releases", payload, workflow,
            body={"workflow": workflow},
        )

    def test_service_workflow_release_preflight_uses_fixed_value_free_contract(self):
        payload = release_preflight("workflow_remote_release", "1.2.3", nodes=2)


        workflow = _workflow_document()
        self.assert_wire(
            post_workflow_release_preflight, "POST", "/api/v1/workflow-release-preflights", payload,
            workflow, body={"workflow": workflow},
        )

    def test_service_workflow_release_target_review_uses_fixed_value_free_contract(self):
        workflow = _workflow_document()
        payload = release_target_review(
            "workflow_remote_release", "1.2.3", nodes=2, checksum=publication_candidate_checksum(workflow),
        )

        self.assert_wire(
            post_workflow_release_target_review, "POST", "/api/v1/workflow-release-target-reviews", payload,
            workflow, body={"workflow": workflow},
        )

    def test_service_workflow_publish_rejects_oversized_request_before_network(self):
        with bearer_file(AUTH_TOKEN) as token_file:
            workflow = _workflow_document()
            workflow["description"] = "x" * MAX_REMOTE_WORKFLOW_RELEASE_REQUEST_BYTES
            with self.assertRaises(ServiceActionError) as raised:
                post_workflow_release("https://service.example", token_file, workflow)

        self.assertEqual(raised.exception.status_code, 413)

    def test_service_trigger_posts_bounded_idempotent_envelope(self):
        payload = trigger_receipt()

        self.assert_wire(
            post_workflow_trigger, "POST", "/webhooks/workflow_remote/production", payload,
            "workflow_remote", "production", idempotency_key="remote-001",
            trigger_input={"customer_id": "customer_123"},
            body={'source': 'service-cli', 'idempotency_key': 'remote-001', 'input': {'customer_id': 'customer_123'}},
        )

    def test_service_trigger_rejects_oversized_complete_body_before_network(self):
        with bearer_file(AUTH_TOKEN) as token_file:
            with self.assertRaises(ServiceActionError) as raised:
                post_workflow_trigger(
                    "https://service.example",
                    token_file,
                    "workflow_remote",
                    "0.1.0",
                    idempotency_key="oversize-001",
                    trigger_input={
                        "value": "x" * (MAX_REMOTE_TRIGGER_REQUEST_BYTES - 60)
                    },
                )

        self.assertEqual(raised.exception.status_code, 413)

    def test_report_paths_and_response_size_limits(self):
        cases = (
            (fetch_audit_consistency, audit_consistency(RUN_ID),
             "/api/v1/audit-consistency", MAX_AUDIT_CONSISTENCY_RESPONSE_BYTES, {}),
            (fetch_support_bundle, _support_bundle_payload(),
             "/api/v1/support-bundle", MAX_SUPPORT_BUNDLE_RESPONSE_BYTES, {}),
            (fetch_recurring_schedule_list, schedule_list(),
             "/api/v1/recurring-schedules", MAX_RECURRING_SCHEDULE_LIST_RESPONSE_BYTES, {}),
            (fetch_workflow_artifact_report, artifact_report(),
             "/api/v1/workflow-artifacts", MAX_WORKFLOW_ARTIFACT_REPORT_RESPONSE_BYTES, {}),
            (fetch_backup_readiness, backup_readiness(),
             "/api/v1/backup-readiness", MAX_BACKUP_READINESS_RESPONSE_BYTES, {}),
            (fetch_backup_inventory, backup_inventory(),
             "/api/v1/backup-inventory?max_items=7", MAX_REMOTE_BACKUP_INVENTORY_RESPONSE_BYTES, {"max_items": 7}),
            (fetch_backup_inventory_page, backup_page(),
             "/api/v1/backup-inventory-pages?max_items=7&cursor=cursor-token", MAX_REMOTE_BACKUP_INVENTORY_PAGE_RESPONSE_BYTES, {"max_items": 7, "cursor": 'cursor-token'}),
            (fetch_operational_readiness, self._ready_operational_payload(),
             "/api/v1/operational-readiness", MAX_OPERATIONAL_READINESS_RESPONSE_BYTES, {}),
            (fetch_audit_integrity, audit_integrity(),
             "/api/v1/audit-integrity", MAX_AUDIT_INTEGRITY_RESPONSE_BYTES, {}),
            (fetch_runtime_info, runtime_info(),
             "/api/v1/runtime-info", MAX_RUNTIME_INFO_RESPONSE_BYTES, {}),
        )
        for fetch, report, path, limit, options in cases:
            with self.subTest(endpoint=path, check="wire"):
                self.assert_wire(fetch, "GET", path, report, **options)
            with self.subTest(endpoint=path, check="response budget"):
                self.assert_oversize_refused(fetch, limit)

    def test_audit_consistency_can_target_one_safe_run_id(self):
        self.assert_wire(fetch_audit_consistency, "GET", f"/api/v1/audit-consistency/{RUN_ID}",
                         audit_consistency(RUN_ID), run_id=RUN_ID)

    def test_run_list_uses_authenticated_get_and_validates_contract(self):
        self.assert_wire(fetch_run_list, "GET", "/runs", run_listing({
            "run_id": RUN_ID, "workflow_id": "workflow", "workflow_version": "0.1.0",
            "status": "waiting", "current_node": "review", "event_count": 2, "node_result_count": 0,
        }))

    def test_backup_retention_plan_posts_authenticated_policy_and_validates_contract(self):
        payload = backup_plan()
        policy = {"schema_version": "skill2workflow-backup-retention-policy-0.1.0"}

        self.assert_wire(
            fetch_backup_retention_plan, "POST", "/api/v1/backup-retention-plan", payload, policy,
            body={"policy": policy},
        )

    def test_backup_retention_plan_rejects_oversized_response(self):
        self.assert_oversize_refused(fetch_backup_retention_plan, MAX_REMOTE_BACKUP_RETENTION_PLAN_RESPONSE_BYTES, {}, method='POST')

    def test_retention_readiness_posts_policy_and_validates_fixed_contract(self):
        policy = _retention_policy()
        payload = {
            "schema_version": "skill2workflow-retention-readiness-0.1.0",
            "status": "blocked",
            "storage": "sqlite",
            "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
            "active_scheduler_lease": True,
            "plan_available": False,
            "policy_sha256": "a" * 64,
            "delete_before": "2026-01-01T00:00:00+00:00",
            "eligible": {
                "terminal_runs": None,
                "run_events": None,
                "run_cancellations": None,
                "run_executions": None,
                "run_audit_events": None,
                "terminal_dispatches": None,
            },
            "preserved": {"nonterminal_runs": None, "claimed_dispatches": None},
            "blocking_reasons": ["active_scheduler_lease"],
        }

        self.assert_wire(
            fetch_retention_readiness, "POST", "/api/v1/retention-readiness", payload, policy,
            body={"policy": policy},
        )

    def test_retention_readiness_rejects_oversized_response(self):
        policy = _retention_policy()
        self.assert_oversize_refused(fetch_retention_readiness, MAX_RETENTION_READINESS_RESPONSE_BYTES,
                                     policy, method="POST")

    @staticmethod
    def _ready_operational_payload():
        return {
            "schema_version": "skill2workflow-operational-readiness-0.1.0",
            "status": "ready",
            "service": {
                "status": "ready",
                "ready": True,
                "storage": "sqlite",
                "state_layout_version": "skill2workflow-sqlite-layout-0.1.0",
                "scheduler_lease_owned": True,
            },
            "checks": {
                "workflow_artifacts": {"status": "clean", "issue_count": 0},
                "audit_integrity": {"status": "valid"},
                "offline_backup": {
                    "status": "blocked",
                    "active_scheduler_lease": True,
                },
            },
            "blocking_reasons": [],
            "operator_notes": ["offline_backup_requires_stop"],
        }

    def test_operational_readiness_rejects_contradictions_without_changing_valid_report_order(self):
        valid = self._ready_operational_payload()
        changes = (
            (("checks", "audit_integrity", "status"), "invalid"),
            (("checks", "audit_integrity", "status"), "legacy_unsealed"),
            (("checks", "audit_integrity", "status"), "unavailable"),
            (("checks", "audit_integrity", "status"), []),
            (("checks", "workflow_artifacts"), {"status": "attention", "issue_count": 1}),
            (("checks", "workflow_artifacts"), {"status": "unavailable", "issue_count": None}),
            (("checks", "workflow_artifacts", "issue_count"), 1),
            (("checks", "offline_backup", "active_scheduler_lease"), False),
            (("service", "ready"), False),
            (("service", "status"), "draining"),
            (("service", "scheduler_lease_owned"), False),
            (("blocking_reasons",), [[]]),
        )

        def fetch(report):
            with patch("skill2workflow.service_client._get_json", return_value=report):
                return fetch_operational_readiness("https://service.example", Path("token"))

        for path, value in changes:
            with self.subTest(path=path, value=value):
                report = copy.deepcopy(valid)
                parent = report
                for field in path[:-1]:
                    parent = parent[field]
                parent[path[-1]] = value
                with self.assertRaisesRegex(ServiceActionError, "^service action unavailable$"):
                    fetch(report)

        report = copy.deepcopy(valid)
        report["checks"]["offline_backup"] = {"status": "unavailable", "active_scheduler_lease": None}
        report["operator_notes"] = []
        with self.assertRaises(ServiceActionError):
            fetch(report)
        self.assertEqual(fetch({**report, "status": "attention", "blocking_reasons": ["offline_backup_unavailable"]}),
                         {**report, "status": "attention", "blocking_reasons": ["offline_backup_unavailable"]})

        report = copy.deepcopy(valid)
        report["checks"]["audit_integrity"]["status"] = "invalid"
        report["service"]["ready"] = False
        report["status"] = "attention"
        report["blocking_reasons"] = ["audit_integrity_not_valid", "service_not_ready"]
        self.assertEqual(fetch(report), report)
        for invalid_reasons in (["service_not_ready"], ["audit_integrity_not_valid", "service_not_ready", "service_not_ready"],
                                ["audit_integrity_not_valid", "service_not_ready", "workflow_artifacts_attention"]):
            with self.subTest(reasons=invalid_reasons), self.assertRaises(ServiceActionError):
                fetch({**report, "blocking_reasons": invalid_reasons})

    def test_operational_readiness_rejects_duplicate_raw_status(self):
        valid = json.dumps(self._ready_operational_payload()).encode("utf-8")
        raw = valid.replace(b'"status": "ready"', b'"status": "attention", "status": "ready"', 1)

        with authenticated_peer(json_peer("GET", raw), AUTH_TOKEN) as (url, token):
            with self.assertRaisesRegex(ServiceActionError, "^service action unavailable$"):
                fetch_operational_readiness(url, token)

    def test_recurring_dispatch_list_uses_authenticated_global_and_targeted_paths(self):
        schedule_id = "schedule_hourly_report"
        global_listing, targeted = dispatch_list(), dispatch_list(schedule_id)
        with self.assert_peer(
            ("GET", "/api/v1/recurring-schedule-dispatches", b"", global_listing),
            ("GET", f"/api/v1/recurring-schedules/{schedule_id}/dispatches", b"", targeted),
        ) as (url, token):
            self.assertEqual(fetch_recurring_schedule_dispatches(url, token), global_listing)
            self.assertEqual(fetch_recurring_schedule_dispatches(url, token, schedule_id=schedule_id), targeted)

    def test_recurring_dispatch_list_rejects_oversized_response(self):
        self.assert_oversize_refused(fetch_recurring_schedule_dispatches, MAX_RECURRING_SCHEDULE_DISPATCH_LIST_RESPONSE_BYTES)

    def test_recurring_dispatch_page_uses_cursor_and_validates_contract(self):
        schedule_id = "schedule_hourly_report"
        self.assert_wire(fetch_recurring_schedule_dispatch_page, "GET",
                         f"/api/v1/recurring-schedules/{schedule_id}/dispatch-pages?max_items=1&cursor=cursor-token",
                         dispatch_page(schedule_id, next_cursor="next-page"), schedule_id=schedule_id,
                         max_items=1, cursor="cursor-token")

    def test_recurring_dispatch_page_rejects_oversized_response(self):
        self.assert_oversize_refused(fetch_recurring_schedule_dispatch_page, MAX_RECURRING_SCHEDULE_DISPATCH_PAGE_RESPONSE_BYTES)

    def test_recurring_dispatch_review_posts_cas_payload_and_fetches_projection(self):
        path = "/api/v1/recurring-schedule-dispatches/dispatch_001/review"
        body = {"expected_completed_at": "2026-08-11T00:01:00+00:00", "outcome": "effect_not_observed"}
        posted = dispatch_review(changed=True)
        fetched = dispatch_review(changed=False)
        with self.assert_peer(("POST", path, body, posted), ("GET", path, b"", fetched)) as (url, token):
            self.assertEqual(post_recurring_schedule_dispatch_review(url, token, "dispatch_001", **body), posted)
            self.assertEqual(fetch_recurring_schedule_dispatch_review(url, token, "dispatch_001"), fetched)

    def test_recurring_dispatch_review_rejects_oversized_response(self):
        self.assert_oversize_refused(fetch_recurring_schedule_dispatch_review, MAX_RECURRING_SCHEDULE_DISPATCH_REVIEW_RESPONSE_BYTES, 'dispatch_001')

    def test_recurring_schedule_state_sends_empty_body_or_cas_precondition(self):
        schedule_id = "schedule_hourly_report"
        path = f"/api/v1/recurring-schedules/{schedule_id}/disable"
        expected_at = "2026-08-11T00:00:00Z"
        for options, body in (({}, b"{}"), ({"expected_next_run_at": expected_at}, {"expected_next_run_at": expected_at})):
            with self.subTest(options=options):
                self.assert_wire(post_recurring_schedule_state, "POST", path, schedule_state(enabled=False),
                                 schedule_id, body=body, enabled=False, **options)

    def test_recurring_schedule_state_rejects_unsafe_identifier_and_contract_drift(self):
        with bearer_file(AUTH_TOKEN) as token, patch("urllib.request.build_opener") as transport:
            for schedule, options in (("../scheduler", {}), ("schedule_hourly_report", {"expected_next_run_at": "\x00"})):
                with self.subTest(schedule=schedule), self.assertRaises(ValueError):
                    post_recurring_schedule_state("http://127.0.0.1:1", token, schedule, enabled=True, **options)
            transport.assert_not_called()
        with authenticated_peer(json_peer("POST", {"schema_version": "wrong"}), AUTH_TOKEN) as (url, token):
            with self.assertRaises(ServiceActionError):
                post_recurring_schedule_state(url, token, "schedule_hourly_report", enabled=True)

    def test_run_detail_uses_authenticated_get_and_validates_redacted_contract(self):
        run = {
            "run_id": RUN_ID, "workflow_id": "workflow", "workflow_version": "0.1.0", "status": "waiting",
            "current_node": "review", "event_count": 1, "node_result_count": 0, "node_overlays": {},
            "created_at": "", "updated_at": "",
        }
        self.assert_wire(fetch_run_detail, "GET", f"/runs/{RUN_ID}", {
            "schema_version": "skill2workflow-run-detail-0.1.0", "run": run,
            "events": [{"sequence": 1, "type": "human_gate_waiting", "has_error": False}],
            "window": {"max_events": 50, "total": 1, "returned": 1, "truncated": False},
        }, RUN_ID)

    def test_run_detail_rejects_extra_fields_in_provider_response(self):
        handler = json_peer("GET", {
            "schema_version": "skill2workflow-run-detail-0.1.0",
            "run": {"run_id": RUN_ID},
            "events": [],
            "window": {},
            "private": "must-not-be-accepted",
        })

        with authenticated_peer(handler, AUTH_TOKEN) as (url, token_file):
            with self.assertRaises(ServiceActionError):
                fetch_run_detail(
                    url,
                    token_file,
                    RUN_ID,
                )

    def test_resume_and_cancel_send_bearer_token_and_exact_json_contracts(self):
        resumed = {"run_id": RUN_ID, "status": "completed", "approved": True}
        cancelled = {"run_id": RUN_ID, "status": "cancelled"}
        with self.assert_peer(
            ("POST", f"/runs/{RUN_ID}/resume", {"approved": True}, resumed),
            ("POST", f"/runs/{RUN_ID}/cancel", {}, cancelled),
        ) as (url, token):
            self.assertEqual(post_run_resume(url, token, RUN_ID, approved=True), resumed)
            self.assertEqual(post_run_cancel(url, token, RUN_ID), cancelled)

    def test_http_error_is_fixed_and_does_not_echo_provider_body(self):
        handler = json_peer("POST", {"error": "private provider response"}, status=409)
        with authenticated_peer(handler, AUTH_TOKEN) as (url, token_file):
            with self.assertRaises(ServiceActionError) as caught:
                post_run_resume(url, token_file, RUN_ID, approved=True)
        self.assertEqual(str(caught.exception), "run is not waiting")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertNotIn("private provider response", str(caught.exception))

    def test_redirect_and_oversized_response_are_rejected(self):
        contacted = threading.Event()

        class TargetHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                contacted.set()
                self.send_response(200)
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *_args):
                return

        with LoopbackServer(TargetHandler) as target:
            redirect = json_peer("POST", b"", status=302, headers={"Location": target.url("/target")})
            with authenticated_peer(redirect, AUTH_TOKEN) as (url, token):
                with self.assertRaises(ServiceActionError):
                    post_run_cancel(url, token, RUN_ID)
            self.assertFalse(contacted.is_set())

        self.assert_oversize_refused(post_run_cancel, MAX_SERVICE_ACTION_RESPONSE_BYTES, RUN_ID, method="POST")


def _support_bundle_payload():
    routes = (
        "health", "readiness", "metrics", "control_snapshot", "support_bundle",
        "run_list", "run_detail", "workflow_trigger", "run_cancel", "run_resume", "unknown",
    )
    zero_http = {"2xx": 0, "4xx": 0, "5xx": 0}
    return {
        "schema_version": "skill2workflow-support-bundle-0.1.0",
        "service": {
            "status": "ready",
            "ready": True,
            "storage": "sqlite",
            "scheduler_lease_owned": True,
        },
        "run_list": run_listing(),
        "observability": {
            "service_status": "ready",
            "ready": True,
            "scheduler_lease_owned": True,
            "uptime_seconds": 1.25,
            "workflow_status_counts": {"published": 0, "deprecated": 0, "other": 0},
            "run_status_counts": run_status_counts(),
            "dispatch_status_counts": {
                "claimed": 0, "completed": 0, "failed": 0, "skipped": 0,
                "uncertain": 0, "other": 0,
            },
            "audit_event_count": 0,
            "recurring_schedule_count": 0,
            "http_requests": {route: dict(zero_http) for route in routes},
        },
    }


def _workflow_document():
    return linear_workflow('workflow_remote_release', 'Remote release', '1.2.3')


def _retention_policy():
    return {
        "schema_version": "skill2workflow-retention-policy-0.3.0",
        "retention": {
            "delete_before": "2026-01-01T00:00:00+00:00",
            "terminal_run_statuses": ["completed", "failed", "cancelled", "interrupted"],
            "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"],
        },
    }


def _recurring_definition():
    return {
        "schema_version": "skill2workflow-schedule-0.2.0",
        "schedule": {
            "id": "schedule_hourly_report",
            "workflow_id": "workflow_recurring",
            "version": "1.0.0",
            "starts_at": "2026-08-11T00:00:00Z",
            "interval_seconds": 60,
            "missed_run_policy": "latest",
            "enabled": True,
        },
        "trigger": {"input": {"private": "private-input"}},
    }
