"""Long ordered Skills must preserve topology without re-scanning it per edge."""

import sys
from unittest import TestCase

from skill2workflow import compiler, visualizer
from skill2workflow.parser import parse_skill_text


def checklist(count):
    return parse_skill_text("## Steps\n" + "".join(f"{i}. Record item {i}\n" for i in range(1, count + 1)))


def module_line_visits(module, operation, document):
    # Measure work, not machine speed. Restrict tracing to our module (including
    # its comprehensions), and leave the caller's trace hook as we found it.
    count = 0

    def line(frame, event, arg):
        nonlocal count
        if event == "line":
            count += 1
        return line

    def trace(frame, event, arg):
        return line if frame.f_globals is vars(module) else None

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        operation(document)
    finally:
        sys.settrace(previous)
    return count


class AuthoringScaleTests(TestCase):
    def test_work_grows_with_steps_and_edges(self):
        counts = {}
        for size in (64, 256):
            ir = checklist(size)
            workflow = compiler.compile_ir_to_workflow(ir)
            counts[size] = (
                module_line_visits(compiler, compiler.compile_ir_to_workflow, ir),
                module_line_visits(visualizer, visualizer.workflow_to_litegraph, workflow),
            )
        for operation, small, large in zip(("wiring DSL", "projecting links"), counts[64], counts[256], strict=True):
            with self.subTest(operation=operation):
                self.assertGreater(small, 0)
                self.assertLess(large, 6 * small, "quadrupling a checklist should not cause quadratic scans")

    def test_long_checklist_keeps_success_order_failure_ports_and_exact_write_back(self):
        n = 1001
        workflow = compiler.compile_ir_to_workflow(checklist(n))
        self.assertEqual(compiler.validate_workflow_structured(workflow), [])
        nodes, edges = workflow["nodes"], workflow["edges"]
        ids = [node["id"] for node in nodes]
        self.assertEqual(ids, ["start", *(f"node_{i:03d}_record_item_{i}" for i in range(1, n + 1)), "failure", "end"])
        self.assertEqual(
            [(e["from"], e["to"]) for e in edges],
            list(zip(ids[: n + 1], ids[1 : n + 1] + ["end"], strict=True)) + [(i, "failure") for i in ids[1 : n + 1]],
        )
        graph = visualizer.workflow_to_litegraph(workflow)
        self.assertEqual(graph["links"][n + 1 :], [[n + 2 + i, 2 + i, 1, n + 2, i, "flow"] for i in range(n)])
        self.assertEqual([p["link"] for p in graph["nodes"][-2]["inputs"]], list(range(n + 2, 2 * n + 2)))
        self.assertEqual(visualizer.apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_unvalidated_projection_keeps_first_source_ports_and_skips_unknown_edges(self):
        doc = {
            "nodes": [
                {"id": "dup", "on_success": "end", "on_failure": "failed"},
                {"id": "dup", "on_success": "end"},
                {"id": "end"},
                {"id": "failed"},
            ],
            "edges": [
                {"from": "missing", "to": "failed"},
                {"from": "dup", "to": "failed"},
                {"from": "dup", "to": "missing"},
                {"from": "dup", "to": "failed"},
            ],
        }
        graph = visualizer.workflow_to_litegraph(doc)
        self.assertEqual(graph["links"], [[1, 2, 1, 4, 0, "flow"], [2, 2, 1, 4, 1, "flow"]])
