"""Recover gate visits by run ID without reading business values into the report."""

import json
import shlex
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.compiler import compile_ir_to_workflow
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from tests.test_approval_review import _invoke


def _workflow(middle=0):
    steps = ["First review <!-- skill2workflow: human_gate -->",
             *(f"Record checkpoint {i}" for i in range(middle)), "Final review <!-- skill2workflow: human_gate -->"]
    source = "---\nname: gate-recovery\n---\n## Checklist\n" + "\n".join(
        f"{i}. {step}" for i, step in enumerate(steps, 1))
    return compile_ir_to_workflow(parse_skill_text(source))


class GateHistoryTests(TestCase):
    def test_discover_then_trace_both_decisions_beyond_compact_tail(self):
        with TemporaryDirectory() as directory:
            control = LocalControlPlane(Path(directory), storage="sqlite")
            w = _workflow(31)
            control.publish_workflow(w)
            run = control.run_published_workflow(w["workflow"]["id"], w["workflow"]["version"])
            rid = run["run_id"]
            first = len(run["events"])
            second = len(control.resume_published_run(rid, approved=True, expected_waiting_sequence=first)["events"])
            saved = control.resume_published_run(rid, approved=False, expected_waiting_sequence=second)
            data = ["--storage", "sqlite", "--state-dir", directory]
            tail = json.loads(_invoke(["control-run", rid, *data, "--redacted"])[1])["events"]
            self.assertGreater(tail[0]["sequence"], first)
            audit = control.list_audit_events(run_id=rid)
            with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError), \
                    patch("skill2workflow.cli._credential_provider", side_effect=AssertionError):
                code, raw, err = _invoke(["show", rid, *data, "--list-gates"])
                self.assertEqual((code, err), (0, ""))
                page = json.loads(raw)
                self.assertEqual((page["total_visits"], page["next_before_waiting_sequence"]), (2, None))
                self.assertEqual([(r["waiting_event_sequence"], r["status"], r["decision_event_sequence"])
                                  for r in page["visits"]], [(second, "rejected", second+1), (first, "approved", first+1)])
                for row in page["visits"]:
                    args = ["show", rid, *data, "--gate-trace", str(row["waiting_event_sequence"])]
                    trace = json.loads(_invoke(args)[1])
                    self.assertEqual((trace["gate_node"], trace["approved"]), (row["gate_node"], row["status"] == "approved"))
                code, text, err = _invoke(["show", rid, *data, "--list-gates", "--format", "text"])
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"--gate-trace {first}", text)
                self.assertIn(f"--gate-trace {second}", text)
                self.assertNotIn("resume-published", text)
                self.assertNotIn("checkpoint", text + raw)
                review = _invoke(["approval-review", rid, "--state-dir", directory, "--show-effects"])
                history = shlex.split(review[1].splitlines()[-1])
                self.assertEqual(history[1:3], ["show", rid])
                self.assertEqual(_invoke(history[1:]), (0, text, ""))
            self.assertEqual(control.get_run(rid), saved)
            self.assertEqual(control.list_audit_events(run_id=rid), audit)

    def test_wait_cancel_and_no_gate_are_not_rejections_or_traceable_choices(self):
        for backend in ("json", "sqlite"):
            with self.subTest(storage=backend), TemporaryDirectory() as directory:
                executor = LocalExecutor(Path(directory), storage=backend)
                run = executor.run(_workflow(), context={"input": {"example": "private-input-canary"}})
                args = ["show", run["run_id"], "--state-dir", directory, "--storage", backend, "--list-gates"]
                for status in ("waiting", "stopped_without_decision"):
                    code, raw, err = _invoke(args)
                    self.assertEqual((code, err), (0, ""))
                    row, = json.loads(raw)["visits"]
                    self.assertEqual((row["status"], row["decision_event_sequence"]), (status, None))
                    self.assertEqual(row["waiting_event_sequence"], len(run["events"]))
                    code, text, err = _invoke([*args, "--format", "text"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertNotIn("private-input-canary", raw + text)
                    self.assertNotIn("--gate-trace ", text)
                    if status == "waiting":
                        executor.cancel(run["run_id"])
                plain = executor.run(compile_ir_to_workflow(parse_skill_text(
                    "---\nname: no-gates\n---\n## Checklist\n1. Record the result\n")))
                code, raw, err = _invoke(["show", plain["run_id"], *args[2:]])
                self.assertEqual((code, err), (0, ""))
                self.assertEqual((json.loads(raw)["visits"], json.loads(raw)["total_visits"]), ([], 0))

    def test_paging_a_revisited_gate_never_coalesces_visits_or_shifts_after_append(self):
        with TemporaryDirectory() as directory:
            executor = LocalExecutor(Path(directory))
            w = _workflow()
            gate = next(n for n in w["nodes"] if n["type"] == "human_gate")
            gate["on_success"] = gate["id"]
            run = executor.run(w)
            args = ["show", run["run_id"], "--state-dir", directory, "--storage", "json", "--list-gates"]
            seqs = [len(run["events"])]
            for _ in range(11):
                seqs.append(len(executor.resume(run["run_id"])["events"]))
            page = json.loads(_invoke(args)[1])
            self.assertEqual(page["total_visits"], 12)
            rows = page["visits"]
            self.assertEqual([r["waiting_event_sequence"] for r in rows], list(reversed(seqs[-10:])))
            self.assertEqual([r["status"] for r in rows], ["waiting"] + ["approved"] * 9)
            self.assertEqual({r["gate_node"] for r in rows}, {gate["id"]})
            cursor = page["next_before_waiting_sequence"]
            self.assertEqual(cursor, seqs[2])
            executor.resume(run["run_id"])
            prior = json.loads(_invoke([*args, "--before-waiting-sequence", str(cursor)])[1])
            self.assertEqual([r["waiting_event_sequence"] for r in prior["visits"]], list(reversed(seqs[:2])))
            self.assertEqual((prior["total_visits"], prior["next_before_waiting_sequence"]), (13, None))

    def test_contradictory_gate_evidence_fails_without_a_partial_page(self):
        from skill2workflow.gate_history import build_gate_history
        wait = {"type": "human_gate_waiting", "node_id": "gate"}
        resume = {"type": "human_gate_resumed", "node_id": "gate", "approved": True}
        base = {"run_id": "run_history", "current_node": "gate", "status": "waiting",
                "workflow": {"nodes": [{"id": "gate", "type": "human_gate"}, {"id": "step", "type": "step"}]},
                "events": [wait, resume, wait]}
        self.assertEqual(build_gate_history(base)["total_visits"], 2)
        for change in ({"events": [wait, wait]}, {"events": [resume]}, {"events": [wait, {**resume, "approved": 1}]},
                       {"events": [wait, {**resume, "node_id": "step"}]}, {"events": [{**wait, "node_id": "step"}]},
                       {"events": [wait, {"type": "checkpoint", "node_id": "gate"}, resume]},
                       {"events": [wait, resume, None]}, {"events": []}, {"status": "completed"},
                       {"current_node": "step"}, {"events": [{"type": "run_completed", "node_id": "step"}, wait]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_gate_history({**base, **change})
        with self.assertRaisesRegex(ValueError, "limit"):
            build_gate_history({**base, "events": [wait] * 100_001})
        with TemporaryDirectory() as directory:
            path = Path(directory, "runs")
            path.mkdir()
            raw = json.dumps(base).replace('"approved": true', '"approved":false,"approved":true')
            Path(path, "run_history.json").write_text(raw)
            self.assertEqual(_invoke(["show", "run_history", "--state-dir", directory, "--list-gates"])[:2], (1, ""))
            self.assertEqual(Path(path, "run_history.json").read_text(), raw)

    def test_conflicting_options_do_not_create_state_or_switch_to_raw_show(self):
        with TemporaryDirectory() as directory:
            absent = Path(directory, "absent")
            args = ["show", "run_history", "--state-dir", str(absent)]
            for extra in (["--before-waiting-sequence", "3"], ["--list-gates", "--before-waiting-sequence", "0"],
                          ["--list-gates", "--http-results"], ["--list-gates", "--gate-trace", "3"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit) as caught:
                    _invoke([*args, *extra])
                self.assertEqual(caught.exception.code, 2)
            for backend in ("json", "sqlite"):
                self.assertEqual(_invoke([*args, "--storage", backend, "--list-gates"])[:2], (1, ""))
            self.assertFalse(absent.exists())

    def test_a_deadline_is_not_rejection_and_a_real_rejection_survives_failure(self):
        from skill2workflow.gate_history import build_gate_history
        w = _workflow()
        key = next(n["id"] for n in w["nodes"] if n["type"] == "human_gate")
        wait = {"type": "human_gate_waiting", "node_id": key}
        failed = {"type": "run_failed", "node_id": key, "error_code": "workflow_timeout"}
        state = {"run_id": "run_deadline", "status": "failed", "current_node": key,
                 "workflow": w, "events": [wait, failed]}
        visit, = build_gate_history(state)["visits"]
        self.assertEqual((visit["status"], visit["decision_event_sequence"]), ("stopped_without_decision", None))
        state["events"].insert(1, {"type": "human_gate_resumed", "node_id": key, "approved": False})
        visit, = build_gate_history(state)["visits"]
        self.assertEqual((visit["status"], visit["decision_event_sequence"]), ("rejected", 2))

    def test_long_control_character_ids_fit_one_page_without_forging_terminal_text(self):
        from skill2workflow.gate_history import build_gate_history, render_gate_history
        key = chr(0xe0001) * 512  # non-BMP formatting control; each character needs 12 ASCII escape bytes
        pair = [{"type": "human_gate_waiting", "node_id": key},
                {"type": "human_gate_resumed", "node_id": key, "approved": True}]
        state = {"run_id": "run_controls", "status": "running", "current_node": key, "events": pair * 11,
                 "workflow": {"nodes": [{"id": key, "type": "human_gate"}]}}
        page = build_gate_history(state)
        self.assertEqual(len(page["visits"]), 10)
        text = render_gate_history(page)
        self.assertNotIn(chr(0xe0001), text)
        self.assertLessEqual(len(text.encode("utf-8")), 65536)
        self.assertIn("--before-waiting-sequence 3", text)
