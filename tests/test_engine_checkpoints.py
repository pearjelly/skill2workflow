from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from tests.test_dag_runner import dag


def chain(nodes, workflow_id="flow"):
    steps = [{"id": "start", "title": "Start", "type": "start"}, *nodes,
             {"id": "end", "title": "End", "type": "end"}]
    for before, after in zip(steps, steps[1:], strict=False):
        before.setdefault("on_success", after["id"])
    workflow = dag()
    workflow["workflow"]["id"] = workflow_id
    workflow["nodes"] = steps
    workflow["edges"] = [{"id": n["id"] + "_" + n[k], "from": n["id"], "to": n[k]} for n in steps
                         for k in ("on_success", "on_failure") if k in n]
    return workflow


def effect(key, **fields):
    return {"id": key, "title": key, "type": "tool_call", "connector": {"id": key, "kind": "tool"}, **fields}


class Effects:
    def __init__(self):
        self.calls = []
        self.crash = None

    def execute_connector(self, node, **kwargs):
        self.calls.append(node["id"])
        if node["id"] == self.crash:
            raise RuntimeError("process interrupted")
        return {"status": "completed", "connector": node["connector"], "output": {}}


class EngineCheckpoints(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.runtime = Effects()
        self.control = self.open("first")

    def open(self, owner):
        return LocalControlPlane(self.path, storage="sqlite", execution_owner=owner, connector_runtime=self.runtime)

    def test_repeated_runs_build_execution_evidence_from_the_current_workflow(self):
        flow = chain([{"id": "item", "type": "step", "title": "Review item"}])
        first = self.control.executor.run(flow)
        self.assertEqual(first["node_results"]["item"]["execution"], "descriptive")
        flow["nodes"][1] = effect("item", on_success="end")
        second = self.control.executor.run(flow)
        self.assertEqual(second["node_results"]["item"]["execution"], "enforced")
        self.assertEqual(self.runtime.calls, ["item"])

    def test_recovery_replays_only_current_safe_node(self):
        for mode in ("none", "idempotent", "unknown"):
            control = self.open("old-" + mode)
            flow = chain([effect("once"), effect("crash", side_effect=mode)])
            self.runtime.calls.clear()
            self.runtime.crash = "crash"
            with self.assertRaises(RuntimeError):
                control.executor.run(flow, assigned_run_id="run_" + mode)
            owner = self.open("new-" + mode)
            owner.recover_interrupted_runs()
            self.runtime.crash = None
            if mode == "unknown":
                with self.assertRaisesRegex(ValueError, "uncertain"):
                    owner.executor.resume_from_checkpoint("run_" + mode)
                self.assertEqual(self.runtime.calls, ["once", "crash"])
            else:
                state = owner.executor.resume_from_checkpoint("run_" + mode)
                self.assertEqual(state["status"], "completed")
                self.assertEqual(self.runtime.calls, ["once", "crash", "crash"])

    def test_saga_reverses_completed_steps(self):
        for key in ("a", "b"):
            self.control.publish_workflow(chain([effect("undo_" + key)], "undo_" + key))
        flow = chain([effect(k, compensation={"workflow_id": "undo_" + k, "version": "1"}) for k in ("a", "b")])
        flow["nodes"][-1]["type"] = "failure"
        run = self.control.executor.run(flow)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(self.runtime.calls, ["a", "b", "undo_b", "undo_a"])
        self.assertEqual([e["node_id"] for e in run["events"] if e["type"] == "compensation_completed"], ["b", "a"])

    def test_saga_uses_successful_parallel_and_loop_branch_contexts(self):
        class TrackInput(Effects):
            def __init__(self):
                super().__init__()
                self.undone = []

            def execute_connector(self, node, *, context, **kwargs):
                if node["id"] == "undo_left":
                    self.undone.append(context["input"].get("item"))
                return super().execute_connector(node, **kwargs)

        runtime = TrackInput()
        self.control.executor.connector_runtime = runtime
        self.control.publish_workflow(chain([effect("undo_left")], "undo_left"))
        for kind, expected in (("parallel", [None]), ("for_each", ["first", "second"])):
            with self.subTest(kind=kind):
                runtime.undone.clear()
                workflow = dag(kind)
                workflow["workflow"]["id"] = kind
                next(node for node in workflow["nodes"] if node["id"] == "collect")["max_concurrency"] = 1
                next(node for node in workflow["nodes"] if node["id"] == "left")["compensation"] = {
                    "workflow_id": "undo_left", "version": "1",
                }
                join = next(node for node in workflow["nodes"] if node["id"] == "join")
                join.pop("on_success")
                join.update(type="decision", branches=[{"when": {"path": "/input/commit", "exists": True}, "to": "end"}],
                            default="failure")
                next(edge for edge in workflow["edges"] if edge["id"] == "join_end")["label"] = "branch_0"
                workflow["edges"].append({"id": "join_failure", "from": "join", "to": "failure", "label": "default"})
                self.control.publish_workflow(workflow)
                run = self.control.run_published_workflow(kind, "1", {"input": {"rows": expected}})
                self.assertEqual(run["status"], "failed")
                self.assertEqual(runtime.undone, expected[::-1])
                compensated = [e for e in run["events"] if e["type"] == "compensation_completed"]
                self.assertEqual([e["node_id"] for e in compensated], ["left"] * len(expected))
                self.assertEqual(len({e["child_run_id"] for e in compensated}), len(expected))

    def test_saga_recovers_joined_compensation_without_repeating_completed_undo(self):
        self.control.publish_workflow(chain([effect("undo_left")], "undo_left"))
        flow = dag()
        next(node for node in flow["nodes"] if node["id"] == "left")["compensation"] = {
            "workflow_id": "undo_left", "version": "1",
        }
        next(node for node in flow["nodes"] if node["id"] == "end")["type"] = "failure"
        executor = self.control.executor
        original = executor._event

        def crash_after_undo(state, kind, node_id, extra=None, **options):
            if kind == "compensation_completed":
                raise RuntimeError("before saving compensation receipt")
            return original(state, kind, node_id, extra, **options)

        with patch.object(executor, "_event", side_effect=crash_after_undo):
            with self.assertRaisesRegex(RuntimeError, "before saving compensation receipt"):
                executor.run(flow, assigned_run_id="run_saga")
        pending = self.control.get_run("run_saga")["execution"]["compensations"][0]
        self.assertNotIn("status", pending)
        self.assertEqual(self.control.get_run(pending["run_id"])["status"], "completed")
        owner = self.open("recovery")
        owner.recover_interrupted_runs()
        recovered = owner.executor.resume_from_checkpoint("run_saga")
        self.assertEqual(recovered["status"], "failed")
        self.assertEqual(self.runtime.calls.count("undo_left"), 1)
        self.assertEqual([e["child_run_id"] for e in recovered["events"] if e["type"] == "compensation_completed"],
                         [pending["run_id"]])

    def test_durable_signal_matches_exact_wait_and_timer_survives_reopen(self):
        flow = chain([{"id": "go", "type": "wait_signal", "title": "Go", "signal": "release"},
                      {"id": "delay", "type": "timer", "title": "Delay", "delay_ms": 10}])
        self.control.publish_workflow(flow)
        waiting = self.control.run_published_workflow("flow", "1")
        key = waiting["run_id"]
        seq = waiting["execution"]["wait"]["sequence"]
        with self.assertRaises(ValueError):
            self.control.executor.deliver_signal(key, "wrong", {}, seq)
        timer = self.control.executor.deliver_signal(key, "release", {"value": 123}, seq)
        self.assertEqual(timer["node_results"]["go"]["output"], {"value": 123})
        owner = self.open("second")
        due = timer["execution"]["wait"]
        with self.assertRaises(ValueError):
            owner.executor.wake_timer(key, due["sequence"], now=due["due_at"] - 1)
        done = owner.executor.wake_timer(key, due["sequence"], now=due["due_at"])
        self.assertEqual(done["status"], "completed")

    def test_retry_backoff_is_a_persisted_timer_and_preserves_attempt_count(self):
        class FirstFails(Effects):
            def execute_connector(self, node, **kwargs):
                answer = super().execute_connector(node, **kwargs)
                if len(self.calls) == 1:
                    answer.update(status="failed", error="retry")
                return answer
        runtime = FirstFails()
        self.control.executor.connector_runtime = runtime
        self.control.executor._sleep = lambda _: self.fail("a retry must release its worker")
        state = self.control.executor.run(chain([effect("retry", retry={"max_attempts": 1, "backoff_ms": 200})]))
        self.assertEqual(state["status"], "waiting")
        wait = state["execution"]["wait"]
        done = self.control.executor.wake_timer(state["run_id"], wait["sequence"], now=wait["due_at"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["node_results"]["retry"]["attempts"], 2)
        self.assertEqual([e["attempt"] for e in done["events"] if e["type"] == "connector_started"], [1, 2])
