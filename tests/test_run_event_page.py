"""Authenticated, bounded history for a known run; never execute or export the run."""

import copy
import http.client
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.sqlite import install_run_fixture
from skill2workflow.service_client import fetch_run_detail
from skill2workflow.service import RuntimeService
from tests.test_approval_concurrency import _workflow
from tests.test_approval_preconditions import _service
from tests.test_approval_review import _invoke
from tests.test_service import AUTH_TOKEN, _get_json


class RunEventPageTests(TestCase):
    def test_both_history_profiles_read_only_their_public_event_fields(self):
        from skill2workflow.run_event_page import build_event_page
        from tests.test_approval_preconditions import _control

        class HistoryEvent(dict):
            def __contains__(self, field):
                if field in ("branch_index", "execution"):
                    raise AssertionError(f"history page read execution-only field {field}")
                return super().__contains__(field)

        with TemporaryDirectory() as tmp:
            control, _, waiting = _control(Path(tmp))
            self.addCleanup(control.close)
            store, run_id = control.executor.store, waiting["run_id"]
            status, total, rows = store.read_event_window(run_id, limit=50, before_sequence=None)
            observed = [(sequence, HistoryEvent(event)) for sequence, event in rows]
            with patch.object(store, "read_event_window", return_value=(status, total, observed)):
                for explained in (True, False):
                    page = build_event_page(store, run_id, limit=50, before_sequence=None, explain_stop=explained)
                    self.assertEqual([event["type"] for event in page["events"]], [event["type"] for _, event in rows])

    def test_explain_stop_reads_only_the_terminal_marker_in_this_page(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (svc, runtime, first, cfg):
            c, rid = svc.control_plane, first["run_id"]
            store = c.executor.store
            base = f"http://127.0.0.1:{svc.server_address[1]}"
            args = ["service-run-events", rid, "--service-url", base, "--auth-token-file", str(cfg.auth_token_file)]
            secret = "private-terminal-reason-canary"
            for code, field, budget, wording in (
                ("workflow_timeout", "timeout_ms", 2592000000, "workflow wall-clock deadline"),
                ("execution_timeout", "timeout_ms", 86400000, "active execution deadline"),
                ("node_timeout", "timeout_ms", 500, "node execution deadline"),
                ("execution_visit_limit", "visit_limit", 3, "node-visit limit"),
            ):
                with self.subTest(code=code):
                    count = len(first["events"]) + 1
                    marker = {"type": "run_failed", "node_id": first["current_node"], "error_code": code,
                              field: budget, "error": secret, "source": secret, "timestamp": "t"}
                    state = dict(first, events=[*first["events"], marker], status="failed")
                    install_run_fixture(store, state)
                    with patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=AssertionError("raw run")), \
                            patch.object(c, "list_audit_events", side_effect=AssertionError("audit scan")):
                        rc, raw, err = _invoke(args + ["--explain-stop", "--limit", "1"])
                        self.assertEqual((rc, err), (0, ""))
                        explained = json.loads(raw)
                        self.assertEqual(explained["runtime_limit"], {"sequence": count, "code": code, field: budget})
                        self.assertNotIn(secret, raw)
                        rc, text, err = _invoke(args + ["--explain-stop", "--format", "text"])
                        self.assertEqual((rc, err), (0, ""))
                        self.assertIn(wording, text)
                        self.assertIn(str(budget), text)
                        self.assertNotIn(secret, text)
                        _, old, _ = _invoke(args + ["--limit", "1"])
                        self.assertNotIn("runtime_limit", json.loads(old))
                        self.assertEqual(explained["events"], json.loads(old)["events"])
                        _, earlier, _ = _invoke(args + ["--explain-stop", "--before-sequence", str(count)])
                        self.assertIsNone(json.loads(earlier)["runtime_limit"])
            self.assertEqual(runtime.calls, [])

    def test_explanation_never_infers_a_budget_from_wrong_or_missing_evidence(self):
        from skill2workflow.run_event_page import build_event_page, render_event_page
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (svc, _, first, _):
            rid, store = first["run_id"], svc.control_plane.executor.store
            code = "node_timeout"
            for status, kind, payload in (
                ("failed", "run_failed", {}), ("failed", "run_failed", {"error_code": code, "timeout_ms": True}),
                ("failed", "run_failed", {"error_code": code, "timeout_ms": 86400001}),
                ("failed", "run_failed", {"error_code": "private-value", "timeout_ms": 5}),
                ("failed", "run_failed", {"error_code": [code], "timeout_ms": 5}),
                ("failed", "run_failed", {"error_code": code, "timeout_ms": "5"}),
                ("failed", "run_failed", {"error_code": code, "timeout_ms": 0}),
                ("failed", "run_failed", {"error_code": code, "timeout_ms": 5, "visit_limit": 2}),
                ("cancelled", "run_cancelled", {"error_code": code, "timeout_ms": 5}),
                ("running", "run_failed", {"error_code": code, "timeout_ms": 5}),
            ):
                with self.subTest(status=status, kind=kind, payload=payload):
                    event = {"type": kind, "node_id": first["current_node"], "error": "private-value", **payload}
                    install_run_fixture(store, dict(first, events=[event], status=status))
                    page = build_event_page(store, rid, limit=1, before_sequence=None, explain_stop=True)
                    self.assertIsNone(page["runtime_limit"])
                    self.assertNotIn("private-value", render_event_page(page) + json.dumps(page))

    def test_explained_page_authentication_node_binding_and_client_contract(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (svc, _, first, cfg):
            store, rid = svc.control_plane.executor.store, first["run_id"]
            base = f"http://127.0.0.1:{svc.server_address[1]}"
            route = f"{base}/runs/{rid}?event_page=2&limit=1"
            self.assertEqual(_get_json(route)[0], 401)
            self.assertEqual(_get_json(route + "&event_page=1", AUTH_TOKEN)[0], 400)
            self.assertEqual(_get_json(route.replace("event_page=2", "event_page=3"), AUTH_TOKEN)[0], 400)
            event = {"type": "run_failed", "node_id": first["current_node"], "error_code": "node_timeout", "timeout_ms": 5}
            install_run_fixture(store, dict(first, status="failed", events=[event]))
            code, page = _get_json(route, AUTH_TOKEN)
            self.assertEqual(code, 200)
            _, legacy = _get_json(route.replace("event_page=2", "event_page=1"), AUTH_TOKEN)
            args = ["service-run-events", rid, "--service-url", base, "--auth-token-file", str(cfg.auth_token_file),
                    "--explain-stop", "--limit", "1", "--format", "text"]
            with patch("skill2workflow.service_client._get_json", return_value=legacy) as request:
                rc, text, err = _invoke(args)
                self.assertEqual((rc, text), (1, ""))
                self.assertIn("check the service version", err)
                request.assert_called_once()
                self.assertEqual(request.call_args.args[2], f"/runs/{rid}?event_page=2&limit=1")
            for change in (lambda p: p.update(run_status="cancelled"), lambda p: p["events"][0].update(type="node_failed"),
                           lambda p: p["events"][0].update(has_error=False),
                           lambda p: p["runtime_limit"].update(code="unknown", timeout_ms=42),
                           lambda p: p["runtime_limit"].update(sequence=True), lambda p: p["runtime_limit"].update(sequence=2),
                           lambda p: p["runtime_limit"].update(timeout_ms=True), lambda p: p["runtime_limit"].update(timeout_ms=5.0),
                           lambda p: p["runtime_limit"].update(private="private-value"), lambda p: p.pop("runtime_limit")):
                bad = copy.deepcopy(page)
                change(bad)
                with patch("skill2workflow.service_client._get_json", return_value=bad) as request:
                    self.assertEqual(_invoke(args), (1, "", "run event page unavailable\n"))
                    request.assert_called_once()
            for table in ("runs", "run_summaries"):
                with store._connection() as db:
                    db.execute(f"update {table} set current_node=? where run_id=?", ("another", rid))
                self.assertEqual(_get_json(route, AUTH_TOKEN), (503, {"error": "run event page unavailable"}))
                self.assertEqual(_get_json(route.replace("event_page=2", "event_page=1"), AUTH_TOKEN)[0], 200)

    def test_wal_advance_between_summary_and_events_keeps_one_snapshot(self):
        from skill2workflow import storage
        from skill2workflow.run_event_page import build_event_page
        from skill2workflow.sqlite_lock_probe import _wal_writer
        from tests.test_approval_preconditions import _approve_in_wal_writer, _control

        with TemporaryDirectory() as tmp:
            c, _, first = _control(Path(tmp))
            rid, store = first["run_id"], c.executor.store
            original, changes = storage.sqlite_connection, []
            with _wal_writer(store.db_path, _approve_in_wal_writer) as advance:
                @contextmanager
                def pinned(path, *, mode):
                    self.assertEqual(mode, "ro")
                    with original(path, mode=mode) as db:
                        def during_page(sql):
                            if not changes and "from run_events" in sql.lower():
                                changes.append(advance(Path(tmp), rid))
                        db.set_trace_callback(during_page)
                        yield db
                with patch.object(storage, "sqlite_connection", pinned):
                    page = build_event_page(store, rid, limit=1, before_sequence=None)
            self.assertEqual(changes, [("gate_two", ["effect_one"])])
            self.assertEqual((page["window"]["total"], page["events"][-1]["node_id"]), (3, "gate_one"))
            fresh = build_event_page(store, rid, limit=1, before_sequence=None)
            self.assertEqual((fresh["window"]["total"], fresh["events"][-1]["node_id"]), (9, "gate_two"))

    def test_earlier_connector_is_found_without_replaying_or_reading_raw_run(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, runtime, _, config):
            c, w = service.control_plane, _workflow()
            w["workflow"]["id"] = "long_progress"
            w["nodes"][2]["on_success"] = "step0"
            next(e for e in w["edges"] if e["id"] == "effect_one_success")["to"] = "step0"
            for i in range(30):
                key, target = f"step{i}", f"step{i+1}" if i < 29 else "gate_two"
                w["nodes"].append({"id": key, "type": "step", "on_success": target, "title": "private-page-canary"})
                w["edges"].append({"id": key, "from": key, "to": target, "label": "success"})
            c.publish_workflow(w)
            first = c.run_published_workflow("long_progress", "0.1.0")
            rid = first["run_id"]
            c.resume_published_run(rid)
            url = f"http://127.0.0.1:{service.server_address[1]}"
            args = ["service-run-events", rid, "--service-url", url, "--auth-token-file", str(config.auth_token_file)]
            detail = fetch_run_detail(url, config.auth_token_file, rid)
            self.assertFalse(any(e["type"] == "connector_started" for e in detail["events"]))
            audit = c.list_audit_events(run_id=rid)
            with patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=AssertionError("no state_json")), \
                    patch.object(c, "list_audit_events", side_effect=AssertionError("no audit scan")):
                code, raw, err = _invoke(args + ["--limit", "50"])
                self.assertEqual((code, err), (0, ""))
                page = json.loads(raw)
                legacy_rows = [{k: v for k, v in event.items() if k not in {"execution", "branch_index"}}
                               for event in detail["events"]]
                self.assertEqual(page["events"], legacy_rows)
            cursor = page["window"]["next_before_sequence"]
            self.assertEqual(cursor, 20)
            self.assertEqual(c.list_audit_events(run_id=rid), audit)
            # A newer decision is committed between requests. Exclusive ordinals still
            # return the exact preceding window, not 50 rows offset from a moving end.
            final = c.resume_published_run(rid, approved=False)
            audit = c.list_audit_events(run_id=rid)
            opts = ["--before-sequence", str(cursor), "--limit", "50"]
            code, raw, err = _invoke(args + opts)
            self.assertEqual((code, err), (0, ""))
            older = json.loads(raw)
            self.assertEqual((older["run_status"], older["window"]["total"], older["window"]["next_before_sequence"]),
                             ("failed", len(final["events"]), None))
            self.assertEqual([e["sequence"] for e in older["events"] + page["events"]], list(range(1, 70)))
            self.assertEqual([e["type"] for e in older["events"] if e["type"].startswith("connector_")],
                             ["connector_started", "connector_completed"])
            code, text, err = _invoke(args + opts + ["--format", "text"])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("attempt 1 started", text)
            self.assertIn("attempt 1 completed", text)
            self.assertIn("later events", text.lower())
            self.assertNotIn("private-page-canary", text + raw)
            self.assertEqual(c.get_run(rid), final)
            self.assertEqual(c.list_audit_events(run_id=rid), audit)
            self.assertEqual(runtime.calls, ["effect_one"])

    def test_auth_bounds_and_inconsistent_sqlite_pages(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, _, first, _):
            route = f"/runs/{first['run_id']}?event_page=1"
            url = f"http://127.0.0.1:{service.server_address[1]}" + route
            self.assertEqual(_get_json(url)[0], 401)
            self.assertEqual(_get_json(url + "&other=1")[0], 401)
            self.assertEqual(_get_json(url.replace(first["run_id"], "run_missing"), AUTH_TOKEN)[0], 404)
            self.assertEqual(_get_json(url + "&before_sequence=999", AUTH_TOKEN)[0], 409)
            connection = http.client.HTTPConnection(*service.server_address, timeout=2)
            try:
                connection.request("GET", route, body=b"x",
                                   headers={"Authorization": "Bearer " + AUTH_TOKEN})
                self.assertEqual(connection.getresponse().status, 400)
            finally:
                connection.close()
            for query in ("limit=0", "limit=51", "before_sequence=01", "limit=1&limit=2", "other=1",
                          "event_page=1", "approval_outcome=1"):
                self.assertEqual(_get_json(url + "&" + query, AUTH_TOKEN)[0], 400, query)
            code, empty = _get_json(url + "&before_sequence=1", AUTH_TOKEN)
            self.assertEqual((code, empty["events"], empty["window"]["next_before_sequence"]), (200, [], None))
            store = service.control_plane.executor.store
            with store._connection() as db:
                db.execute("update run_events set event_type='wrong' where run_id=? and sequence=1", (first["run_id"],))
            self.assertEqual(_get_json(url + "&limit=1", AUTH_TOKEN)[0], 200)
            self.assertEqual(_get_json(url + "&before_sequence=2", AUTH_TOKEN),
                             (503, {"error": "run event page unavailable"}))

    def test_sensitive_fields_are_omitted_and_oversized_or_duplicate_rows_never_skipped(self):
        secret = "private-page-canary"
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, _, first, _):
            store = service.control_plane.executor.store
            rid = first["run_id"]
            state = copy.deepcopy(first)
            state["events"] = [
                {"type": "connector_started", "attempt": 1, "connector_id": "http", "node_id": "a\nnode",
                 "connector_status": "running", "output": {"body": secret}, "headers": {"private": secret}},
                {"type": "run_interrupted", "node_id": "a\nnode", "error": secret}]
            state["status"] = "interrupted"
            install_run_fixture(store, state)
            url = f"http://127.0.0.1:{service.server_address[1]}/runs/{rid}?event_page=1"
            code, page = _get_json(url, AUTH_TOKEN)
            self.assertEqual(code, 200)
            self.assertTrue(page["events"][-1]["has_error"])
            self.assertNotIn(secret, json.dumps(page))
            from skill2workflow.run_event_page import render_event_page
            text = render_event_page(page)
            self.assertIn("No connector finish recorded between start #1 and interruption #2", text)
            self.assertNotIn("a\nnode", text)
            self.assertNotIn(secret, text)
            for payload in ('{"type":"run_interrupted","type":"run_interrupted","node_id":"a\\nnode"}',
                            json.dumps(dict(state["events"][-1], output="x" * 65536))):
                with store._connection() as db:
                    db.execute("update run_events set payload_json=? where run_id=? and sequence=2", (payload, rid))
                self.assertEqual(_get_json(url, AUTH_TOKEN), (503, {"error": "run event page unavailable"}))
                self.assertEqual(_get_json(url + "&before_sequence=2", AUTH_TOKEN)[0], 200)

    def test_client_refuses_mismatched_pages_without_retry_or_partial_output(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, _, first, cfg):
            url = f"http://127.0.0.1:{service.server_address[1]}"
            rid = first["run_id"]
            _, page = _get_json(f"{url}/runs/{rid}?event_page=1&limit=2", AUTH_TOKEN)
            args = ["service-run-events", rid, "--limit", "2", "--service-url", url,
                    "--auth-token-file", str(cfg.auth_token_file)]
            old_detail = fetch_run_detail(url, cfg.auth_token_file, rid)
            with patch("skill2workflow.service_client._get_json", return_value=old_detail) as get:
                self.assertEqual(_invoke(args), (1, "", "service returned run detail instead of event history; check the service version\n"))
                self.assertEqual(get.call_args.args[2], f"/runs/{rid}?event_page=1&limit=2")
                get.assert_called_once()
            for change in (lambda p: p.update(schema_version="unknown"),
                           lambda p: p.update(run_id="run_different"),
                           lambda p: p["window"].update(before_sequence=4),
                           lambda p: p["window"].update(next_before_sequence=True),
                           lambda p: p["events"].reverse(),
                           lambda p: p["events"][0].update(attempt=True),
                           lambda p: p["events"][0].update(private="private-page-canary")):
                invalid = copy.deepcopy(page)
                change(invalid)
                with patch("skill2workflow.service_client._get_json", return_value=invalid) as get:
                    self.assertEqual(_invoke(args + ["--format", "text"]), (1, "", "run event page unavailable\n"))
                    get.assert_called_once()
            with patch("skill2workflow.service_client._get_json") as get:
                for opts in (["--limit", "0"], ["--before-sequence", "-1"]):
                    with self.assertRaises(SystemExit) as exit:
                        _invoke(args + opts)
                    self.assertEqual(exit.exception.code, 2)
                get.assert_not_called()

    def test_readable_on_a_second_instance_before_activation_and_only_within_size_limit(self):
        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (service, _, first, cfg):
            rid = first["run_id"]
            # Legitimate event positions with wide display fields exceed the complete
            # output cap, even though each individual source row is small.
            events = [{"type": "connector_started", "node_id": "界" * 256, "timestamp": "t",
                       "attempt": 1, "connector_id": "界" * 256, "connector_status": "running"}
                      for _ in range(50)]
            install_run_fixture(service.control_plane.executor.store, dict(first, events=events, status="running"))
            standby = RuntimeService(cfg)
            from tests.support.runtime import asgi_client
            with asgi_client(standby) as client:
                self.assertEqual(standby.status, "starting")
                for limit, expected in ((50, 503), (1, 200)):
                    response = client.get(f"/runs/{rid}?event_page=1&limit={limit}",
                                          headers={"Authorization": f"Bearer {AUTH_TOKEN}"})
                    self.assertEqual(response.status_code, expected)
                page = response.json()
                self.assertEqual(page["events"][0]["sequence"], 50)
                self.assertEqual(standby.status, "starting")
                from skill2workflow.run_event_page import render_event_page
                self.assertIn("No connector finish recorded after start #50", render_event_page(page))
