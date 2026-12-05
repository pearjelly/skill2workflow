"""Source-declared retry policies for explicit HTTP actions and assertions."""

import copy
import json
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow_structured
from skill2workflow.parser import parse_skill_text


def _source(kind, **options):
    config = {"request": {"url": "https://example.invalid/result"}}
    if kind == "http_assert":
        config["assertions"] = [{"path": "/ready", "equals": True}]
    return "## Steps\n1. Check result <!-- skill2workflow: " + kind + " " + json.dumps({**config, **options}) + " -->\n"


class SkillHttpRetryTests(TestCase):
    def test_policy_compiles_to_node_only_without_changing_source_or_other_steps(self):
        with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError):
            for kind in ("http", "http_assert"):
                for policy in ({"max_attempts": 0}, {"max_attempts": 1, "backoff_ms": 0},
                               {"max_attempts": 3, "backoff_ms": 60000}):
                    ir = parse_skill_text(_source(kind, retry=policy))
                    original = copy.deepcopy(ir)
                    compiled = compile_ir_to_workflow(ir)
                    node = compiled["nodes"][1]
                    self.assertEqual(node["retry"], policy)
                    self.assertNotIn("retry", node["connector"])
                    self.assertEqual(compiled["schema_version"], "0.1.0")
                    self.assertEqual(validate_workflow_structured(compiled), [])
                    self.assertEqual(node["metadata"]["source"]["line"], 2)
                    node["retry"]["max_attempts"] = 7
                    self.assertEqual(ir, original)
                legacy = parse_skill_text(_source(kind))
                self.assertNotIn("http_retry", legacy["ordered_step_details"][0])
                self.assertEqual(compile_ir_to_workflow(legacy)["nodes"][1]["retry"], {"max_attempts": 0})

    def test_invalid_policy_or_forged_ir_never_creates_a_retry(self):
        for value in (None, [], {}, {"backoff_ms": 1}, {"max_attempts": True}, {"max_attempts": "1"},
                      {"max_attempts": 1.5}, {"max_attempts": -1}, {"max_attempts": 4},
                      {"max_attempts": 1, "backoff_ms": 60001}, {"max_attempts": 1, "backoff_ms": False},
                      {"max_attempts": 1, "backoff_ms": -1}, {"max_attempts": 1, "provider-private": True}):
            for kind in ("http", "http_assert"):
                with self.subTest(value=value, kind=kind), self.assertRaisesRegex(ValueError, "^Invalid Skill step annotation$"):
                    parse_skill_text(_source(kind, retry=value))
            ir = parse_skill_text(_source("http"))
            ir["ordered_step_details"][0]["http_retry"] = value
            with self.assertRaisesRegex(ValueError, "^Invalid Skill step annotation$"):
                compile_ir_to_workflow(ir)
        for source in ("## Steps\n1. Local step\n", "## Steps\n1. Review <!-- skill2workflow: human_gate -->\n"):
            ir = parse_skill_text(source)
            ir["ordered_step_details"][0]["http_retry"] = {"max_attempts": 1}
            with self.assertRaisesRegex(ValueError, "^Invalid Skill step annotation$"):
                compile_ir_to_workflow(ir)
