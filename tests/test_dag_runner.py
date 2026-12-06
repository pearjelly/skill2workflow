import threading
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.compiler import validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane


def dag(group_type="parallel"):
    work = {"id": "collect", "type": group_type, "title": "Collect", "on_success": "join", "max_concurrency": 2}
    if group_type == "parallel":
        work["branches"] = ["left", "right"]
        steps = ["left", "right"]
    else:
        work.update(items="/input/rows", body="left", max_items=3)
        steps = ["left"]
    nodes = [
        {"id": "start", "title": "Start", "type": "start", "on_success": "collect"},
        work,
        *[{"id": key, "title": key, "type": "tool_call", "connector": {"id": "test", "kind": "tool"},
           "on_success": "join", "on_failure": "failure"} for key in steps],
        {"id": "join", "title": "Join", "type": "step", "on_success": "end"},
        {"id": "end", "title": "End", "type": "end"},
        {"id": "failure", "title": "Failure", "type": "failure"},
    ]
    pairs = [(n["id"], n[field]) for n in nodes for field in ("on_success", "on_failure") if field in n]
    pairs.extend(("collect", key) for key in steps)
    return {"schema_version": "0.3.0", "workflow": {"id": "fan", "name": "Fan", "version": "1", "status": "draft"},
            "entry": "start", "nodes": nodes,
            "edges": [{"id": a+"_"+b, "from": a, "to": b} for a,b in pairs]}


def mixed_timer_dag(*, signal=False, repeat_timer=False):
    workflow = dag()
    visible, timer = workflow["nodes"][2:4]
    if signal:
        visible.update(type="wait_signal", signal="reviewed")
        del visible["connector"], visible["on_failure"]
    else:
        visible.update(type="human_gate", connector={"id": "manual", "kind": "manual"},
                       form_schema={"type": "object", "properties": {"memo": {"type": "string"}},
                                    "required": ["memo"], "additionalProperties": False})
    timer.update(type="timer", delay_ms=40)
    del timer["connector"], timer["on_failure"]
    removed = {"right", "left"} if signal else {"right"}
    workflow["edges"] = [edge for edge in workflow["edges"]
                         if not (edge["from"] in removed and edge["to"] == "failure")]
    if signal:
        workflow["nodes"].pop()
    if repeat_timer:
        timer["on_success"] = "second_timer"
        workflow["nodes"].append({"id": "second_timer", "title": "Second timer", "type": "timer",
                                  "delay_ms": 30, "on_success": "join"})
        edge = next(edge for edge in workflow["edges"] if edge["id"] == "right_join")
        edge.update(id="right_second_timer", to="second_timer")
        workflow["edges"].append({"id": "second_timer_join", "from": "second_timer", "to": "join"})
    return workflow


class ConcurrentEffects:
    def __init__(self):
        self.barrier = threading.Barrier(2)
        self.items = []

    def execute_connector(self, node, *, context, **kwargs):
        self.items.append(context.get("input", {}).get("item"))
        self.barrier.wait(timeout=2)
        return {"status": "completed", "connector": node["connector"], "output": {}}


class DagRunnerTests(TestCase):
    def test_guarded_fanout_checks_child_edges_before_starting_any_effect(self):
        for kind, label in (("parallel", "parallel_0"), ("for_each", "body")):
            with self.subTest(kind=kind), TemporaryDirectory() as tmp:
                runtime = ConcurrentEffects()
                control = LocalControlPlane(Path(tmp), storage="sqlite", connector_runtime=runtime)
                workflow = dag(kind)
                edge = next(e for e in workflow["edges"] if e["from"] == "collect" and e["to"] == "left")
                edge.update(label=label, condition={"path": "/input/reviewed", "equals": True})
                control.publish_workflow(workflow)
                denied = control.executor.run(workflow, {"input": {"rows": [1, 2]}})
                self.assertEqual((denied["status"], denied["error_code"], runtime.items), ("failed", "guard_denied", []))
                allowed = control.executor.run(workflow, {"input": {"rows": [1, 2], "reviewed": True}})
                self.assertEqual((allowed["status"], len(runtime.items)), ("completed", 2))

    def test_parallel_dag_joins_persisted_concurrent_branches(self):
        with TemporaryDirectory() as tmp:
            runtime = ConcurrentEffects()
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="worker", connector_runtime=runtime)
            workflow = dag()
            self.assertEqual(validate_workflow_structured(workflow), [])
            control.publish_workflow(workflow)
            run = control.run_published_workflow("fan", "1")
            self.assertEqual(run["status"], "completed")
            result = run["node_results"]["collect"]
            self.assertEqual(len(result["child_run_ids"]), 2)
            self.assertEqual(set(run["node_results"]), {n["id"] for n in workflow["nodes"]} - {"failure"})
            children = [control.get_run(key) for key in result["child_run_ids"]]
            self.assertTrue(all(child["execution"]["parent_run_id"] == run["run_id"] for child in children))
            self.assertTrue(all("join" not in child["node_results"] for child in children))

    def test_reopened_group_wakes_its_earliest_timer_before_a_slower_first_branch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage="sqlite", execution_owner="first")
            workflow = dag()
            for node in workflow["nodes"]:
                if node["id"] in ("left", "right"):
                    node.pop("connector")
                    node.pop("on_failure")
                    node.update(type="timer", delay_ms=60000 if node["id"] == "left" else 30)
            workflow["nodes"] = [n for n in workflow["nodes"] if n["id"] != "failure"]
            workflow["edges"] = [e for e in workflow["edges"] if e["to"] != "failure"]
            control.publish_workflow(workflow)
            state = control.run_published_workflow("fan", "1")
            slow_id, fast_id = state["execution"]["group"]["children"]
            fast = control.get_run(fast_id)["execution"]["wait"]
            control.close()
            with closing(LocalControlPlane(root, storage="sqlite", execution_owner="second")) as reopened:
                parent = reopened.get_run(state["run_id"])
                wait = parent["execution"]["wait"]
                self.assertEqual((wait["due_at"], wait["child_run_id"], wait["child_sequence"]),
                                 (fast["due_at"], fast_id, fast["sequence"]))
                after = reopened.executor.wake_timer(state["run_id"], wait["sequence"], now=fast["due_at"])
                self.assertEqual(reopened.get_run(fast_id)["status"], "completed")
                self.assertEqual(reopened.get_run(slow_id)["status"], "waiting")
                second = after["execution"]["wait"]
                self.assertEqual(second["child_run_id"], slow_id)
                with self.assertRaisesRegex(ValueError, "expected wait"):
                    reopened.executor.wake_timer(state["run_id"], wait["sequence"], now=second["due_at"])
                done = reopened.executor.wake_timer(state["run_id"], second["sequence"], now=second["due_at"])
                self.assertEqual(done["status"], "completed")

    def test_for_each_bounds_parallel_work_and_rejects_excess_before_dispatch(self):
        with TemporaryDirectory() as tmp:
            runtime = ConcurrentEffects()
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="worker", connector_runtime=runtime)
            workflow = dag("for_each")
            control.publish_workflow(workflow)
            run = control.executor.run(workflow, {"input": {"rows": ["red", "blue"]}})
            self.assertEqual(run["status"], "completed")
            self.assertCountEqual(runtime.items, ["red", "blue"])
            denied = control.executor.run(workflow, {"input": {"rows": [1, 2, 3, 4]}})
            self.assertEqual((denied["status"], denied["error_code"]), ("failed", "for_each_limit"))
            self.assertEqual(len(runtime.items), 2)

    def test_published_parallel_children_have_independent_hash_chain_evidence(self):
        with TemporaryDirectory() as tmp:
            runtime = ConcurrentEffects()
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="worker", connector_runtime=runtime)
            control.publish_workflow(dag())
            state = control.run_published_workflow("fan", "1")
            for child in state["node_results"]["collect"]["child_run_ids"]:
                events = control.list_audit_events(run_id=child)
                self.assertEqual([e["type"] for e in events], ["run_started", "connector_started", "connector_completed",
                                                               "node_completed", "run_completed"])
                self.assertEqual(events[0]["parent_run_id"], state["run_id"])
