"""Decision expressions compile, validate, persist and run through the public DSL."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.parser import parse_skill_text


def workflow():
    condition = {"and": [
        {"path": "/input/names", "contains": "Ada"},
        {"or": [{"path": "/input/label", "matches": "^review-[0-9]+$"},
                {"path": "/input/names", "len": 3}]},
        {"not": {"path": "/input/skip", "equals": True}},
    ]}
    decision = json.dumps({"branches": [{"when": condition, "to": 2}], "default": "end"})
    skill = "## Steps\n1. Route <!-- skill2workflow: decision " + decision + " -->\n2. Approval <!-- skill2workflow: human_gate -->\n"
    return compile_ir_to_workflow(parse_skill_text(skill))


class ExpressionWorkflowTests(TestCase):
    def test_guarded_group_edges_must_identify_the_declared_child_port(self):
        from tests.test_dag_runner import dag
        for kind, wrong, right in (("parallel", "parallel_1", "parallel_0"), ("for_each", "next", "body")):
            dsl = dag(kind)
            edge = next(e for e in dsl["edges"] if e["from"] == "collect" and e["to"] == "left")
            edge.update(label=wrong, condition={"path": "/input/reviewed", "equals": True})
            self.assertIn("guard_edge_label_invalid", [e["code"] for e in validate_workflow_structured(dsl)])
            edge["label"] = right
            self.assertEqual(validate_workflow_structured(dsl), [])

    def test_publish_and_run_both_outcomes(self):
        dsl = workflow()
        self.assertEqual(dsl["schema_version"], "0.3.0")
        self.assertEqual(validate_workflow_structured(dsl), [])
        with TemporaryDirectory() as temporary:
            control = LocalControlPlane(Path(temporary), storage="sqlite")
            control.publish_workflow(dsl)
            for names, expected in [(["Ada"], "waiting"), (["Other"], "completed")]:
                state = control.executor.run(dsl, context={"input": {"names": names, "label": "review-42"}})
                self.assertEqual(control.get_run(state["run_id"])["status"], expected)

    def test_guards_and_edge_conditions_fence_the_destination(self):
        for field in ("node", "edge"):
            with self.subTest(field=field), TemporaryDirectory() as temporary:
                dsl = workflow()
                check = {"path": "/input/authorized", "equals": True}
                if field == "node":
                    dsl["guards"] = [{"id": "auth", "description": "Require authorization", "when": check}]
                    dsl["nodes"][1]["guard"] = "auth"
                else:
                    dsl["edges"][0]["condition"] = check
                control = LocalControlPlane(Path(temporary), storage="sqlite")
                control.publish_workflow(dsl)
                for allowed, expected in [(False, "failed"), (True, "completed")]:
                    state = control.executor.run(dsl, context={"input": {"authorized": allowed}})
                    self.assertEqual(state["status"], expected)
                    if not allowed:
                        self.assertEqual(state["error_code"], "guard_denied")
                        self.assertNotIn("decision_evaluated", [e["type"] for e in state["events"]])

    def test_invalid_shapes_retain_bounded_structured_errors(self):
        dsl = workflow()
        nested = {"path": "/input", "exists": True}
        for _ in range(32):
            nested = {"not": nested}
        for condition in [nested, {"and": []}, {"or": [None]}, {"path": "/input", "matches": "(?=x)"},
                          {"path": "/input", "len": True}, {"and": [nested] * 65}]:
            invalid = copy.deepcopy(dsl)
            invalid["nodes"][1]["branches"][0]["when"] = condition
            self.assertIn("decision_condition_invalid", [e["code"] for e in validate_workflow_structured(invalid)])
        dsl["schema_version"] = "0.2.0"
        self.assertIn("decision_condition_invalid", [e["code"] for e in validate_workflow_structured(dsl)])

    def test_guard_label_must_correspond_to_its_destination(self):
        dsl = workflow()
        edge = dsl["edges"][0]
        edge.update(label="failure", condition={"path": "/input/allowed", "equals": True})
        self.assertIn("guard_edge_label_invalid", [e["code"] for e in validate_workflow_structured(dsl)])

    def test_versioned_domain_schema_and_runtime_accept_the_compiled_document(self):
        from skill2workflow.domain.dsl import model_for
        dsl = workflow()
        self.assertEqual(model_for(dsl["schema_version"]).model_validate(dsl).entry, dsl["entry"])
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/workflow-0.3.0.schema.json").read_bytes())
        self.assertEqual(schema["properties"]["schema_version"]["const"], "0.3.0")
        from jsonschema import Draft202012Validator
        Draft202012Validator(schema).validate(dsl)
