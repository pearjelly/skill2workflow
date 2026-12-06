"""A deadline ends a lease-owned drive with one complete, inspectable checkpoint."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.rehearsal import _FixtureHandler, _serving
from skill2workflow.run_event_page import build_event_page, render_event_page
from tests.test_approval_preconditions import _service
from tests.test_approval_review import _invoke
from tests.support.connector_runtime import WorkflowClock
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN


def _plan(origin, code, *, gated=False, retry=False):
    policies = {"workflow_timeout_ms": 60000, "default_timeout_ms": 60000}
    action = {"id": "write", "type": "tool_call", "timeout_ms": 60000,
              "connector": {"id": "http", "kind": "http", "request": {"method": "POST", "url": origin + "/write"}},
              "on_success": "next", "on_failure": "fail"}
    if code == "node_timeout":
        action["timeout_ms"] = 5
    else:
        policies["workflow_timeout_ms" if code == "workflow_timeout" else "default_timeout_ms"] = 5
    if retry:
        action["retry"] = {"max_attempts": 2, "backoff_ms": 10}
    nodes = [action, dict(id="next", type="end"), dict(id="fail", type="failure")]
    if gated:
        nodes.insert(0, dict(id="gate", type="human_gate", on_success="write", on_failure="fail"))
    for node in nodes:
        node["title"] = node["id"]
    return {"schema_version": "0.1.0", "workflow": {"id": "slow", "name": "Slow provider", "version": "0.1.0",
            "status": "draft"}, "entry": nodes[0]["id"], "nodes": nodes, "policies": policies,
            "edges": [{"id": n["id"] + k, "from": n["id"], "to": n[k], "label": k}
                      for n in nodes for k in ("on_success", "on_failure") if k in n]}


class DeadlineCheckpointTests(TestCase):
    def test_waiting_deadline_preserves_the_original_evidence_for_its_writer(self):
        for writer in ("sweeper", "resume"):
            with self.subTest(writer=writer), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="lease-owner")
                self.addCleanup(control.close)
                clock = WorkflowClock()
                control.executor._clock = clock
                control.publish_workflow(_plan("http://127.0.0.1:1", "workflow_timeout", gated=True))
                waiting = control.run_published_workflow("slow", "0.1.0")
                run_id = waiting["run_id"]
                waiting["execution"].update(node_id="historical", node_timeout_ms=99, node_started_at=clock())
                control.executor.store.save(waiting)
                clock.advance(5)
                if writer == "sweeper":
                    self.assertEqual(control.expire_workflow_deadlines(now=clock())["expired_count"], 1)
                else:
                    control.resume_published_run(run_id, approved=True)
                saved = control.executor.get_run(run_id)
                marker = saved["events"][-1]
                self.assertEqual((saved["status"], marker["type"], marker["error_code"], marker["timeout_ms"]),
                                 ("failed", "run_failed", "workflow_timeout", 5))
                self.assertEqual(marker.get("source"), "deadline_sweeper" if writer == "sweeper" else None)
                execution = saved["execution"]
                self.assertEqual((execution["workflow_deadline_at"], execution["deadline_at"]), ("", ""))
                self.assertEqual(execution["node_id"], "historical" if writer == "sweeper" else "")
                self.assertEqual(control.inspect_run_audit(run_id)["status"], "clean")

    def test_node_deadline_before_work_records_no_attempt(self):
        with TemporaryDirectory() as tmp:
            c = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="lease-owner")
            clock = WorkflowClock()
            c.executor._clock = clock
            start = c.executor._start_node_window

            def expire_on_entry(state, node):
                start(state, node)
                clock.advance(5)

            c.publish_workflow(_plan("http://127.0.0.1:1", "node_timeout"))
            with patch.object(c.executor, "_start_node_window", side_effect=expire_on_entry), \
                    patch.object(c.executor.connector_runtime, "execute_connector", side_effect=AssertionError):
                final = c.run_published_workflow("slow", "0.1.0")
            self.assertEqual(final["node_results"]["write"], {
                "status": "failed", "title": "write", "error_code": "node_timeout", "execution": "enforced",
                "timestamp": final["events"][-1]["timestamp"],
            })
            self.assertEqual([event["type"] for event in final["events"]], ["run_failed"])
            self.assertEqual(c.get_run(final["run_id"]), final)

    def test_post_attempt_priority_when_multiple_budgets_expire(self):
        for workflow_ms, code in ((5, "workflow_timeout"), (60000, "node_timeout")):
            with self.subTest(code=code), TemporaryDirectory() as tmp:
                clock = WorkflowClock()
                c = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="lease-owner")
                c.executor._clock = clock
                w = _plan("http://127.0.0.1:1", "node_timeout")
                w["policies"].update(workflow_timeout_ms=workflow_ms, default_timeout_ms=5)
                c.publish_workflow(w)
                def respond(*args, clock=clock, **kwargs):
                    clock.advance(5)
                    return {"status": "completed"}
                with patch.object(c.executor.connector_runtime, "execute_connector", side_effect=respond) as runtime:
                    final = c.run_published_workflow("slow", "0.1.0")
                runtime.assert_called_once()
                self.assertEqual(final["node_results"]["write"]["error_code"], code)

    def test_service_decision_reports_settled_failure_after_one_real_provider_write(self):
        clock, posts = WorkflowClock(), []
        node_budget_ms = 5000

        class Receiver(_FixtureHandler):
            def do_POST(self):
                posts.append(self.path)
                clock.advance(node_budget_ms + 1)
                self.reply(201, b'{"private":"response"}')

        with TemporaryDirectory() as tmp, _service(Path(tmp)) as (svc, _, _, cfg), _serving(Receiver) as origin:
            c = svc.control_plane
            c.executor._clock = clock
            c.executor.connector_runtime = ConnectorRuntime(http_allowed_origins=[origin])
            w = _plan(origin, "node_timeout", gated=True)
            # The provider advances the executor clock. Give the real loopback
            # transport time to deliver the request before that deadline fires.
            next(node for node in w["nodes"] if node["id"] == "write")["timeout_ms"] = node_budget_ms
            w["policies"].pop("workflow_timeout_ms")
            c.publish_workflow(w)
            first = c.run_published_workflow("slow", "0.1.0")
            rid, seq = first["run_id"], len(first["events"])
            route, body = f"/runs/{rid}/resume", json.dumps({"approved": True, "expected_waiting_sequence": seq})
            self.assertEqual(_post(svc.server_address, route, body, token=AUTH_TOKEN),
                             (200, {"run_id": rid, "approved": True, "status": "failed"}))
            saved = c.get_run(rid)
            self.assertEqual(saved["error_code"], "node_timeout")
            self.assertEqual(saved["node_results"]["write"]["attempts"], 1)
            self.assertNotIn("private", json.dumps(saved["node_results"]))
            self.assertEqual([e["type"] for e in saved["events"][-2:]], ["connector_started", "run_failed"])
            self.assertEqual(c.inspect_run_audit(rid)["status"], "clean")
            text = render_event_page(build_event_page(c.executor.store, rid, limit=2, before_sequence=None))
            self.assertIn("No connector finish recorded between start", text)
            self.assertIn("and failure", text)
            self.assertIn("provider", text)
            self.assertNotIn("private", text)
            url = f"http://127.0.0.1:{svc.server_address[1]}"
            rc, text, err = _invoke(["service-run-events", rid, "--explain-stop", "--format", "text",
                                     "--service-url", url, "--auth-token-file", str(cfg.auth_token_file)])
            self.assertEqual((rc, err), (0, ""))
            self.assertIn(f"node execution deadline (node.timeout_ms), {node_budget_ms} ms", text)
            self.assertIn("No connector finish recorded", text)
            rc, trace, err = _invoke(["show", rid, "--gate-trace", str(seq), "--format", "text",
                                      "--state-dir", str(cfg.state_dir), "--storage", "sqlite"])
            self.assertEqual((rc, err), (0, ""))
            self.assertIn(f"node execution deadline (node.timeout_ms), {node_budget_ms} ms", trace)
            self.assertIn("outcome unconfirmed", trace)
            self.assertEqual(_post(svc.server_address, route, body, token=AUTH_TOKEN),
                             (409, {"error": "run is not waiting"}))
            self.assertEqual(c.get_run(rid), saved)
            self.assertEqual(len(c.list_audit_events(run_id=rid, event_type="run_failed")), 1)
            self.assertEqual(posts, ["/write"])

    def test_one_terminal_save_after_connector_or_backoff_for_all_three_budgets(self):
        for storage, owner in (("json", ""), ("sqlite", ""), ("sqlite", "lease-owner")):
            for code in ("workflow_timeout", "execution_timeout", "node_timeout"):
                for backoff in (False, True):
                    with self.subTest(storage=storage, owner=owner, code=code, backoff=backoff), TemporaryDirectory() as tmp:
                        clock, calls = WorkflowClock(), []
                        class Runtime:
                            def execute_connector(self, node, *, backoff=backoff, calls=calls, clock=clock, **kwargs):
                                calls.append(node["id"])
                                if backoff:
                                    return {"status": "failed", "error": "HTTP 503", "output": {"status_code": 503}}
                                clock.advance(10)
                                return {"status": "completed", "output": {"status_code": 201}}

                        c = LocalControlPlane(Path(tmp), storage=storage, execution_owner=owner, connector_runtime=Runtime())
                        c.executor._clock, c.executor._sleep = clock, lambda s, clock=clock: clock.advance(int(s * 1000))
                        w = _plan("http://127.0.0.1:1", code, retry=backoff)
                        c.publish_workflow(w)
                        snapshots, save = [], c.executor._save
                        def save_and_observe(state, c=c, save=save, snapshots=snapshots):
                            save(state)
                            if state["status"] == "failed":
                                snapshots.append(c.get_run(state["run_id"]))
                        with patch.object(c.executor, "_save", side_effect=save_and_observe):
                            final = c.run_published_workflow("slow", "0.1.0")
                        self.assertEqual(snapshots, [final])
                        self.assertEqual((final["status"], final["error_code"], calls), ("failed", code, ["write"]))
                        result = final["node_results"]["write"]
                        self.assertEqual((result["error_code"], result["attempts"], result.get("backoff_ms")),
                                         (code, 1, 10 if backoff else None))
                        self.assertEqual(final["events"][-1]["timeout_ms"], 5)
                        self.assertEqual([e["type"] for e in final["events"][-2:]],
                                         ["node_retrying" if backoff else "connector_started", "run_failed"])
                        self.assertNotIn("next", final["node_results"])
                        self.assertTrue(all(not final["execution"][k] for k in
                                            ("deadline_at", "node_deadline_at", "workflow_deadline_at")))
                        row, = c.list_audit_events(run_id=final["run_id"], event_type="run_failed")
                        self.assertEqual(row["timestamp"], final["events"][-1]["timestamp"])
                        self.assertEqual(c.inspect_run_audit(final["run_id"])["status"], "clean")

    def test_cancellation_before_timeout_commit_preserves_only_durable_attempts(self):
        for owner in ("", "lease-owner"):
            for backoff in (False, True):
                with self.subTest(owner=owner, backoff=backoff), TemporaryDirectory() as tmp:
                    clock, calls = WorkflowClock(), []
                    class Runtime:
                        def execute_connector(self, node, *, backoff=backoff, calls=calls, clock=clock, **kwargs):
                            calls.append(node["id"])
                            if backoff:
                                return {"status": "failed", "error": "HTTP 503"}
                            clock.advance(10)
                            return {"status": "completed", "output": {"status_code": 201}}

                    c = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner=owner, connector_runtime=Runtime())
                    c.executor._clock, c.executor._sleep = clock, lambda s, clock=clock: clock.advance(int(s * 1000))
                    c.publish_workflow(_plan("http://127.0.0.1:1", "node_timeout", retry=backoff, gated=True))
                    first = c.run_published_workflow("slow", "0.1.0")
                    rid = first["run_id"]
                    prefix, save = [], c.executor._save
                    def cancel_first(state, c=c, prefix=prefix, rid=rid, save=save):
                        if state["status"] == "failed":
                            prefix.extend(c.get_run(rid)["events"])
                            self.assertEqual(c.cancel_published_run(rid)["status"], "cancel_requested")
                        return save(state)
                    with patch.object(c.executor, "_save", side_effect=cancel_first):
                        result = c.resume_published_run(rid, expected_waiting_sequence=len(first["events"]))
                    self.assertEqual((result["status"], calls), ("cancelled", ["write"]))
                    self.assertEqual(result["events"][:-2], prefix)
                    self.assertEqual([e["type"] for e in result["events"][-2:]], ["run_cancel_requested", "run_cancelled"])
                    self.assertNotIn("write", result["node_results"])
                    self.assertNotIn("error_code", result)
                    self.assertEqual(c.list_audit_events(run_id=rid, event_type="run_failed"), [])
                    self.assertEqual(c.get_run(rid), result)
                    text = render_event_page(build_event_page(c.executor.store, rid, limit=10, before_sequence=None))
                    if backoff:
                        self.assertNotIn("No connector finish recorded", text)
                    else:
                        self.assertIn("and cancellation", text)
