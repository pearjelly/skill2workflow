"""A bounded execution segment stops once, without losing or replaying past visits."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.dashboard import build_run_detail_from_control
from skill2workflow.rehearsal import _FixtureHandler, _serving
from skill2workflow.storage import ExecutionFencedError
from skill2workflow.service_client import fetch_run_detail
from tests.support.storage_layout import split_layout
from tests.test_approval_preconditions import _service
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN


def _cycle(origin, *, gated=True):
    # The last completed visit need not be the next, unstarted node.
    nodes = [{"id": "start", "type": "start", "on_success": "gate" if gated else "action"},
             {"id": "action", "type": "tool_call", "timeout_ms": 60000,
              "connector": {"id": "http", "kind": "http", "request": {"url": origin + "/private", "method": "POST"}},
              "on_success": "checkpoint", "on_failure": "failure"},
             {"id": "checkpoint", "type": "step", "timeout_ms": 60000, "on_success": "action", "on_failure": "end"},
             {"id": "end", "type": "end"}, {"id": "failure", "type": "failure"}]
    if gated:
        nodes.append({"id": "gate", "type": "human_gate", "on_success": "action", "on_failure": "failure"})
    for node in nodes:
        node["title"] = node["id"]
    edges = [{"id": n["id"] + key, "from": n["id"], "to": n[key], "label": key}
             for n in nodes for key in ("on_success", "on_failure") if key in n]
    return {"schema_version": "0.1.0", "workflow": {"id": "cycle", "name": "cycle", "version": "0.1.0", "status": "draft"},
            "nodes": nodes, "edges": edges, "entry": "start",
            "policies": {"default_timeout_ms": 60000, "workflow_timeout_ms": 60000}}


class ExecutionVisitLimitTests(TestCase):
    def test_retries_count_inside_visits_and_reaching_a_gate_renews_the_segment(self):
        class Flaky:
            def __init__(self):
                self.calls = 0

            def execute_connector(self, node, **kwargs):
                self.calls += 1
                if self.calls % 2:
                    return {"status": "failed", "error": "HTTP 503"}
                return {"status": "completed", "output": {"status_code": 201}}

        for next_gate in (False, True):
            with self.subTest(next_gate=next_gate), TemporaryDirectory() as root:
                runtime = Flaky()
                w = _cycle("https://example.invalid")
                action, checkpoint = w["nodes"][1:3]
                action["retry"] = {"max_attempts": 1}
                if next_gate:
                    checkpoint["on_success"] = "gate"
                    next(e for e in w["edges"] if e["id"] == "checkpointon_success")["to"] = "gate"
                c = LocalControlPlane(Path(root), storage="sqlite", connector_runtime=runtime)
                c.publish_workflow(w)
                s = c.run_published_workflow("cycle", "0.1.0")
                for _ in range(4 if next_gate else 1):
                    self.assertEqual(s["status"], "waiting")
                    s = c.resume_published_run(s["run_id"], expected_waiting_sequence=len(s["events"]))
                self.assertEqual(runtime.calls, 8)
                self.assertEqual(s["node_results"]["action"]["attempts"], 2)
                if next_gate:
                    self.assertEqual(s["status"], "waiting")
                    self.assertNotIn("error_code", s)
                else:
                    self.assertEqual(s["events"][-1]["visit_limit"], 7)
                    result = _invoke(["show", s["run_id"], "--storage", "sqlite", "--state-dir", root,
                                      "--gate-trace", "3", "--format", "text"])
                    self.assertEqual(result[0], 0)
                    self.assertIn("limit of 7 node visits", result[1])

    def test_service_reports_a_run_level_failure_and_refuses_repeat_without_new_evidence(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, _, config):
            c = service.control_plane
            w = _cycle("http://127.0.0.1:1")
            c.publish_workflow(w)
            s = c.run_published_workflow("cycle", "0.1.0")
            rid, seq = s["run_id"], len(s["events"])
            address = service.server_address
            path, body = "/runs/" + rid + "/resume", json.dumps({"approved": True, "expected_waiting_sequence": seq})
            status, result = _post(address, path, body, token=AUTH_TOKEN)
            self.assertEqual((status, result["status"]), (200, "failed"))
            detail = fetch_run_detail("http://{}:{}".format(*address), config.auth_token_file, rid)
            self.assertTrue(detail["events"][-1]["has_error"])
            self.assertFalse(detail["run"]["node_overlays"]["checkpoint"]["has_error"])
            self.assertNotIn("/private", json.dumps(detail))
            self.assertEqual(_post(address, path, body, token=AUTH_TOKEN), (409, {"error": "run is not waiting"}))
            self.assertEqual(runtime.calls, ["action"] * 4)
            self.assertEqual(len(c.list_audit_events(run_id=rid, event_type="run_failed")), 1)

    def test_sqlite_cancellation_winning_the_final_save_has_no_speculative_failure(self):
        for owner in ("", "test-worker"):
            with self.subTest(owner=owner), TemporaryDirectory() as root:
                c = LocalControlPlane(Path(root), storage="sqlite", execution_owner=owner)
                w = _cycle("http://127.0.0.1:1")
                w["nodes"][1]["type"] = "step"
                del w["nodes"][1]["connector"]
                c.publish_workflow(w)
                s = c.run_published_workflow("cycle", "0.1.0")
                rid, seq = s["run_id"], len(s["events"])
                store = c.executor.store
                method = "save_execution" if owner else "save"
                save, snapshots = getattr(store, method), []
                def cancel_before_save(state, *args, c=c, rid=rid, save=save, snapshots=snapshots, **kwargs):
                    if state.get("error_code") == "execution_visit_limit":
                        snapshots.append(c.get_run(rid))
                        c.cancel_published_run(rid)
                    return save(state, *args, **kwargs)
                with patch.object(store, method, side_effect=cancel_before_save):
                    final = c.resume_published_run(rid, expected_waiting_sequence=seq)
                self.assertEqual(final["status"], "cancelled")
                self.assertEqual(final["events"][:-2], snapshots[0]["events"])
                self.assertEqual(final["node_results"], snapshots[0]["node_results"])
                self.assertEqual([e["type"] for e in final["events"][-2:]], ["run_cancel_requested", "run_cancelled"])
                self.assertNotIn("error_code", final)
                self.assertNotIn("error", final)
                self.assertEqual(c.list_audit_events(run_id=rid, event_type="run_failed"), [])
                self.assertEqual(c.get_run(rid), final)
                trace = _invoke(["show", rid, "--state-dir", root, "--storage", "sqlite", "--gate-trace", str(seq)])
                self.assertEqual((trace[0], json.loads(trace[1])["stop"]["kind"]), (0, "cancelled"))

    def test_limit_records_one_failure_after_the_last_visit_without_changing_prior_results(self):
        for storage in ("json", "sqlite"):
            for gated in (False, True):
                posts = []
                class Receiver(_FixtureHandler):
                    def do_POST(self, posts=posts):
                        posts.append(self.path)
                        self.reply(201)

                with self.subTest(storage=storage, gated=gated), TemporaryDirectory() as root, _serving(Receiver) as origin:
                    c = LocalControlPlane(Path(root), storage=storage,
                                          connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]))
                    w = _cycle(origin, gated=gated)
                    c.publish_workflow(w)
                    s = c.run_published_workflow("cycle", "0.1.0")
                    rid = s["run_id"]
                    if gated:
                        self.assertEqual(posts, [])
                        seq = len(s["events"])
                        s = c.resume_published_run(rid, expected_waiting_sequence=seq)
                    limit = len(w["nodes"]) + 1
                    self.assertEqual((s["status"], s.get("error_code"), s["error"]),
                                     ("failed", "execution_visit_limit", "execution exceeded workflow node count"))
                    self.assertEqual([e["type"] for e in s["events"]].count("run_failed"), 1)
                    terminal = s["events"][-1]
                    self.assertEqual(terminal, {"type": "run_failed", "error_code": "execution_visit_limit",
                                     "visit_limit": limit, "timestamp": terminal["timestamp"], "node_id": s["current_node"],
                                     "execution": s["node_results"][s["current_node"]]["execution"]})
                    self.assertEqual(s["events"][-2]["type"], "node_completed")
                    self.assertNotEqual(s["events"][-2]["node_id"], terminal["node_id"])
                    self.assertTrue(all(not s["execution"][k] for k in ("deadline_at", "node_deadline_at", "workflow_deadline_at")))
                    self.assertEqual(s["node_results"][s["current_node"]]["status"], "completed")
                    segment = s["events"][seq:] if gated else s["events"]
                    self.assertEqual(sum(e["type"] == "node_started" for e in segment), limit)
                    self.assertEqual(len(posts), 4 if gated else 3)
                    row, = c.list_audit_events(run_id=rid, event_type="run_failed")
                    self.assertEqual((row["error_code"], row["timestamp"]), (terminal["error_code"], terminal["timestamp"]))
                    self.assertEqual(c.inspect_run_audit(rid)["status"], "clean")
                    detail = build_run_detail_from_control(c, rid)
                    self.assertTrue(detail["events"][-1]["has_error"])
                    self.assertFalse(detail["run"]["node_overlays"][s["current_node"]]["has_error"])
                    self.assertNotIn("execution_visit_limit", json.dumps(detail))
                    if gated:
                        args = ["show", rid, "--state-dir", root, "--storage", storage, "--gate-trace", str(seq)]
                        code, raw, err = _invoke(args)
                        self.assertEqual((code, err), (0, ""))
                        trace = json.loads(raw)
                        self.assertEqual(trace["stop"], {"kind": "failed", "node_id": s["current_node"], "sequence": len(s["events"])})
                        self.assertEqual([(r["attempt"], r["outcome"]) for r in trace["attempts"]], [(1, "completed")] * 4)
                        text = _invoke([*args, "--format", "text"])[1]
                        self.assertIn(f"limit of {limit} node visits", text)
                        self.assertNotIn(origin, text + raw)
                        self.assertNotIn("/private", text + raw)
                        with self.assertRaises(ExecutionFencedError):
                            c.resume_published_run(rid, expected_waiting_sequence=seq)
                        self.assertEqual(len(posts), 4)
                    self.assertEqual(c.get_run(rid), s)

    def test_repair_of_a_lost_audit_append_uses_the_saved_failure_timestamp_only_once(self):
        with TemporaryDirectory() as root:
            split_layout(root)
            c = LocalControlPlane(Path(root), storage="sqlite")
            w = _cycle("http://127.0.0.1:1")
            w["nodes"][1]["type"] = "step"
            del w["nodes"][1]["connector"]
            c.publish_workflow(w)
            waiting = c.run_published_workflow("cycle", "0.1.0")
            rid, seq = waiting["run_id"], len(waiting["events"])
            with patch.object(c, "_append_missing_audit_events", side_effect=OSError("test append interrupted")), self.assertRaises(OSError):
                c.resume_published_run(rid, expected_waiting_sequence=seq)
            saved = c.get_run(rid)
            self.assertEqual(c.list_audit_events(run_id=rid, event_type="run_failed"), [])
            with patch.object(c.executor, "resume", side_effect=AssertionError("must not re-execute")):
                self.assertEqual(c.resume_published_run(rid, expected_waiting_sequence=seq), saved)
                before = c.list_audit_events(run_id=rid)
                with self.assertRaises(ExecutionFencedError):
                    c.resume_published_run(rid, expected_waiting_sequence=seq)
            self.assertEqual(c.list_audit_events(run_id=rid), before)
            self.assertEqual(before[-1]["timestamp"], saved["events"][-1]["timestamp"])
            self.assertEqual(c.inspect_run_audit(rid)["status"], "clean")

    def test_legacy_markerless_failure_never_appends_a_clock_based_terminal_row(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as root:
                c = LocalControlPlane(Path(root) / "writer", storage=storage)
                w = _cycle("http://127.0.0.1:1")
                w["nodes"][1]["type"] = "step"
                del w["nodes"][1]["connector"]
                c.publish_workflow(w)
                s = c.run_published_workflow("cycle", "0.1.0")
                rid, seq = s["run_id"], len(s["events"])
                saved = c.resume_published_run(rid, expected_waiting_sequence=seq)
                saved["events"] = [e for e in saved["events"] if e["type"] != "run_failed"]
                saved.pop("error_code", None)
                # Seed the legacy history as its own run. A current checkpoint cannot discard a committed event.
                audit = c.list_audit_events(run_id=rid)
                state_dir = Path(root) / "legacy"
                c = LocalControlPlane(state_dir, storage=storage)
                c.publish_workflow(w)
                c.executor.store.save(saved)
                c.store.append_audit_batch(audit)
                for options in ({}, {"expected_waiting_sequence": seq}):
                    with self.assertRaisesRegex(ValueError, "terminal failure evidence"):
                        c.resume_published_run(rid, **options)
                self.assertEqual(c.get_run(rid), saved)
                self.assertEqual(c.list_audit_events(run_id=rid), audit)
                args = ["show", rid, "--storage", storage, "--state-dir", str(state_dir)]
                self.assertEqual(_invoke([*args, "--gate-trace", str(seq)])[:2], (1, ""))
                self.assertEqual(json.loads(_invoke([*args, "--list-gates"])[1])["visits"][0]["status"], "approved")
