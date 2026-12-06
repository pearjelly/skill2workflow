from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.parser import parse_skill_text


class SkillDagTests(TestCase):
    def test_one_timer_or_signal_compiles_without_a_disconnected_synthetic_terminal(self):
        for annotation in ('timer {"delay_ms":1}', 'wait_signal {"signal":"paid"}'):
            with self.subTest(annotation=annotation):
                text = "## Steps\n1. Wait <!-- skill2workflow: " + annotation + " -->\n"
                dsl = compile_ir_to_workflow(parse_skill_text(text))
                self.assertEqual([node["id"] for node in dsl["nodes"]], ["start", "node_001_wait", "end"])
                self.assertEqual(dsl["schema_version"], "0.3.0")
                self.assertEqual(validate_workflow_structured(dsl), [])

        skipped = """## Steps
1. Wait <!-- skill2workflow: timer {"delay_ms":1,"next":"end"} -->
2. Signal <!-- skill2workflow: wait_signal {"signal":"paid"} -->
"""
        with self.assertRaisesRegex(ValueError, "Invalid Skill step annotation"):
            compile_ir_to_workflow(parse_skill_text(skipped))

    def test_compile_parallel_and_form_gate_and_run_through_both_branches(self):
        text = """## Steps
1. Collect <!-- skill2workflow: parallel {"branches":[2,3],"next":4,"max_concurrency":2} -->
2. Inspect bill <!-- skill2workflow: step {"next":4} -->
3. Inspect dispatch <!-- skill2workflow: step {"next":4} -->
4. Review <!-- skill2workflow: human_gate {"form_schema":{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}} -->
"""
        dsl = compile_ir_to_workflow(parse_skill_text(text))
        self.assertEqual(dsl["schema_version"], "0.3.0")
        self.assertEqual(validate_workflow_structured(dsl), [])
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="owner")
            control.publish_workflow(dsl)
            state = control.run_published_workflow(dsl["workflow"]["id"], dsl["workflow"]["version"])
            self.assertEqual(state["status"], "waiting")
            result = control.resume_published_run(state["run_id"], True, form={"ok": True}, actor_id="reviewer")
            self.assertEqual(result["status"], "completed")
