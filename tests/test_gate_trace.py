"""A reviewed decision's actual connector attempts, not a whole-run result."""

import copy
import json
import shlex
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.executor import LocalExecutor
from skill2workflow.rehearsal import _FixtureHandler, _bound_plan, _receiver, _serving, _start
from skill2workflow.storage import SqliteRunStore
from tests.test_approval_review import _invoke


class GateTraceTests(TestCase):
    def test_two_real_decisions_can_be_inspected_separately_after_both_posts(self):
        with TemporaryDirectory() as temp, _receiver("private-gate-input") as (origin, calls):
            workflow, (first, prepare, second, commit) = _bound_plan("two-stage-http", origin, (
                ("human_gate", None), ("http", "/prepare"), ("human_gate", None), ("http", "/commit")))
            control, run = _start(workflow, temp, origin, {"case_id": "private-gate-input"}, "two-stage-http", StringIO())
            args = ["show", run["run_id"], "--state-dir", temp, "--storage", "sqlite", "--gate-trace"]
            seq = len(run["events"])
            self.assertEqual(_invoke([*args, str(seq)])[:2], (1, ""))
            review = _invoke(["approval-review", run["run_id"], "--state-dir", temp, "--show-effects"])
            self.assertEqual(review[0], 0)
            handoff = shlex.split(review[1].splitlines()[-1])
            self.assertEqual(handoff, ["skill2workflow", *args, str(seq), "--format", "text"])
            next_run = control.resume_published_run(run["run_id"], approved=True, expected_waiting_sequence=seq)
            next_seq = len(next_run["events"])
            second_wait = _invoke([*args, str(seq)])
            self.assertEqual(second_wait[0], 0)
            final = control.resume_published_run(run["run_id"], approved=True, expected_waiting_sequence=next_seq)
            audit = control.list_audit_events(run_id=run["run_id"])
            with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError), \
                    patch("skill2workflow.connectors._apply_http_credentials", side_effect=AssertionError):
                self.assertEqual(_invoke([*args, str(seq)]), second_wait)
                for n, gate, action, stop in [(seq, first, prepare, "next_gate"), (next_seq, second, commit, "completed")]:
                    code, raw, err = _invoke([*args, str(n)])
                    self.assertEqual((code, err), (0, ""))
                    report = json.loads(raw)
                    self.assertEqual((report["gate_node"], report["approved"], report["waiting_event_sequence"]),
                                     (gate["id"], True, n))
                    self.assertEqual(report["stop"]["kind"], stop)
                    self.assertEqual([(a["node_id"], a["attempt"], a["outcome"]) for a in report["attempts"]],
                                     [(action["id"], 1, "completed")])
                    self.assertLess(report["attempts"][0]["finish_sequence"], report["stop"]["sequence"])
                    code, text, err = _invoke([*args, str(n), "--format", "text"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn(f"waiting event #{n}", text)
                    self.assertIn("attempt 1", text)
                    for private in (origin, "private-gate-input", "/commit", "/prepare", "status_code"):
                        self.assertNotIn(private, raw + text)
                    self.assertNotIn((commit if gate is first else prepare)["id"], raw + text)
            self.assertEqual(calls, ["prepare", "commit"])
            self.assertEqual(control.get_run(run["run_id"]), final)
            self.assertEqual(control.list_audit_events(run_id=run["run_id"]), audit)

    def test_saved_json_retry_and_rejection_match_actual_receiver_not_write_count(self):
        calls = []
        class Provider(_FixtureHandler):
            def do_POST(self):
                calls.append(self.bounded_json())
                self.reply(503 if len(calls) == 1 else 200)

        with TemporaryDirectory() as temp, _serving(Provider) as origin:
            workflow, _ = _bound_plan("http-operation-retry", origin, (("human_gate", None), ("http", "/operations")),
                                      retry_policies={"/operations": {"max_attempts": 1, "backoff_ms": 25}})
            during = []
            executor = LocalExecutor(Path(temp), connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]),
                                     sleeper=lambda _: during.append(_invoke(args)))
            for approved in (True, False):
                s = executor.run(workflow, context={"input": {"operation_id": "private-key", "title": "private-title"}})
                args = ["show", s["run_id"], "--state-dir", temp, "--storage", "json", "--gate-trace", str(len(s["events"]))]
                executor.resume(s["run_id"], approved=approved)
                code, raw, err = _invoke(args)
                self.assertEqual((code, err), (0, ""))
                report = json.loads(raw)
                self.assertEqual(report["approved"], approved)
                self.assertEqual(report["stop"]["kind"], "completed" if approved else "failed")
                self.assertEqual([a["outcome"] for a in report["attempts"]], ["failed", "completed"] if approved else [])
                for secret in (origin, "private-key", "private-title"):
                    self.assertNotIn(secret, raw)
            self.assertEqual(len(during), 1)
            self.assertEqual(during[0][0], 0)
            backoff = json.loads(during[0][1])
            self.assertEqual(backoff["stop"]["kind"], "open")
            self.assertEqual(len(backoff["attempts"]), 1)
            self.assertIsInstance(backoff["attempts"][0]["retry_sequence"], int)
            self.assertEqual(calls, [{"operation_id": "private-key", "title": "private-title"}] * 2)

    def test_refuses_ambiguous_json_in_either_store_without_changing_it(self):
        with TemporaryDirectory() as temp:
            s = self.history()
            root = Path(temp)
            raw = json.dumps(s).replace('"approved": false', '"approved":true,"approved":false')
            (root / "runs").mkdir()
            path = root / "runs/run_saved.json"
            path.write_text(raw)
            current = root / "sqlite"
            store = SqliteRunStore(current)
            store.save(s)
            with store._connection() as db:
                db.execute("update runs set state_json=? where run_id=?", (raw, s["run_id"]))
            for backend, directory in (("json", root), ("sqlite", current)):
                code, out, err = _invoke(["show", s["run_id"], "--storage", backend, "--state-dir", str(directory), "--gate-trace", "1"])
                self.assertEqual((code, out, err), (1, "", "local run state is unavailable\n"))
            self.assertEqual(path.read_text(), raw)

    def test_bounds_and_escapes_reports_without_dropping_attempts(self):
        from skill2workflow.gate_trace import build_gate_trace, render_gate_trace
        s = self.history()
        s = json.loads(json.dumps(s).replace('"action"', json.dumps("node\u202e")))
        self.assertIn(r"node\u202e", render_gate_trace(build_gate_trace(s, 1)))
        for count, key in ((257, "short"), (150, "wide" * 120)):
            state = self.history()
            # Many visits to one connector, each restarting the attempt ordinal at one.
            visit = copy.deepcopy(state["events"][2:4]) + copy.deepcopy(state["events"][7:9])
            visit[2]["attempt"] = 1
            state["events"][2:] = visit * count
            state = json.loads(json.dumps(state).replace('"action"', json.dumps(key)))
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "limit"):
                build_gate_trace(state, 1)

    def test_repeated_gate_and_node_do_not_borrow_a_later_result(self):
        from skill2workflow.gate_trace import build_gate_trace, render_gate_trace
        s = self.history()
        report = build_gate_trace(s, 1)
        self.assertFalse(report["approved"])  # A rejection can lead to a connector.
        self.assertEqual(report["stop"], {"kind": "next_gate", "node_id": "gate", "sequence": 10})
        self.assertEqual([(a["attempt"], a["start_sequence"], a["finish_sequence"], a["outcome"],
                           a["retry_sequence"]) for a in report["attempts"]],
                         [(1, 4, 5, "failed", 6), (2, 7, 8, "completed", None)])
        for stop in ("interrupted", "cancelled", "failed"):
            state = copy.deepcopy(s)
            state["status"] = stop
            state["events"].append({"type": "run_" + stop, "node_id": "action"})
            late = build_gate_trace(state, 10)
            self.assertTrue(late["approved"])
            self.assertEqual(late["stop"]["kind"], stop)
            self.assertEqual(len(late["attempts"]), 1)
            self.assertEqual((late["attempts"][0]["outcome"], late["attempts"][0]["finish_sequence"]),
                             ("unconfirmed", None))
            self.assertNotIn("private", json.dumps(late) + render_gate_trace(late))
        self.assertEqual(build_gate_trace(s, 10)["stop"], {"kind": "open", "node_id": None, "sequence": None})

    @staticmethod
    def history():
        def event(kind, node="action", **attrs):
            return {"type": kind, "node_id": node, **attrs}
        def attempt(phase, n):
            return event("connector_" + phase, attempt=n, connector_id="private-extension",
                         connector_status={"started": "running"}.get(phase, phase), error="private-response")
        events = [event("human_gate_waiting", "gate"), event("human_gate_resumed", "gate", approved=False),
                  event("node_started"), attempt("started", 1), attempt("failed", 1),
                  event("node_retrying", attempt=1, next_attempt=2), attempt("started", 2),
                  attempt("completed", 2), event("node_completed"), event("human_gate_waiting", "gate"),
                  event("human_gate_resumed", "gate", approved=True), event("node_started"), attempt("started", 1)]
        return {"run_id": "run_saved", "status": "running", "current_node": "action",
                "events": events, "workflow": {"nodes": [{"id": "gate", "type": "human_gate"},
                    {"id": "action", "type": "tool_call", "connector": {"id": "private-extension"}}]},
                "node_results": {"action": {"private": "a later overwritten result"}}}

    def test_invalid_or_ambiguous_evidence_never_prints_a_partial_trace(self):
        from skill2workflow.gate_trace import build_gate_trace
        s = self.history()
        for i, change in [(0, {"node_id": "action"}), (1, {"approved": 0}), (1, {"node_id": "action"}),
                          (2, {"type": "other"}), (3, {"attempt": True}), (4, {"connector_id": "other"}),
                          (5, {"next_attempt": 3}), (6, {"type": "human_gate_resumed"}),
                          (7, {"node_id": "other"}), (8, {"type": "node_failed"}),
                          (9, {"node_id": "action"})]:
            bad = copy.deepcopy(s)
            bad["events"][i].update(change)
            with self.subTest(i=i), self.assertRaises(ValueError):
                build_gate_trace(bad, 1)
        for n in (2, 999, False):
            with self.assertRaises(ValueError):
                build_gate_trace(s, n)
        with TemporaryDirectory() as temp:
            args = ["show", "run_missing", "--state-dir", str(Path(temp) / "absent"), "--gate-trace", "1"]
            for storage in ("json", "sqlite"):
                self.assertEqual(_invoke([*args, "--storage", storage])[:2], (1, ""))
            self.assertFalse((Path(temp) / "absent").exists())
