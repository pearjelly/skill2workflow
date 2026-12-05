"""Source-declared retries use the existing node policy and provider-owned key."""

import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.compiler import compile_ir_to_workflow, validate_workflow_structured
from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.example_skills import read_example_skill
from skill2workflow.executor import LocalExecutor
from skill2workflow.parser import parse_skill_text
from skill2workflow.rehearsal import _FixtureHandler, _serving


def _source(kind, **options):
    config = {"request": {"url": "https://example.invalid/result"}}
    if kind == "http_assert":
        config["assertions"] = [{"path": "/ready", "equals": True}]
    return "## Steps\n1. Check result <!-- skill2workflow: " + kind + " " + json.dumps({**config, **options}) + " -->\n"


class SkillHttpRetryTests(TestCase):
    def test_installed_rehearsal_needs_a_decision_and_reports_observed_effects(self):
        from skill2workflow.cli import main
        for choice, expected_status, summary in [
                ("approve\n", 0, "2 POST requests; 1 provider write"),
                ("reject\n", 0, "0 POST requests; 0 provider writes"),
                ("quit\n", 0, "No decision submitted"), ("", 1, "No decision submitted")]:
            out, err = StringIO(), StringIO()
            with patch("sys.stdin", StringIO(choice)), redirect_stdout(out), redirect_stderr(err):
                status = main(["rehearse", "http-operation-retry"])
            self.assertEqual((status, err.getvalue()), (expected_status, ""))
            self.assertIn(summary, out.getvalue())
            self.assertIn("one retry", out.getvalue())
            if choice == "approve\n":
                self.assertIn("attempt 1 failed: HTTP 503", out.getvalue())
            else:
                self.assertNotIn("attempt 1 failed", out.getvalue())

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

    def test_bundled_operation_key_survives_response_failure_without_repeating_provider_effect(self):
        ledger, calls = {}, []

        class Provider(_FixtureHandler):
            def do_POST(self):
                payload = self.bounded_json()
                if self.path != "/operations" or not isinstance(payload, dict) or set(payload) != {"operation_id", "title"}:
                    return self.reply(400)
                key, title = payload["operation_id"], payload["title"]
                if key not in ledger:
                    ledger[key] = title  # The write happened BEFORE the failure.
                    code = 503
                else:
                    code = 200 if ledger[key] == title else 409
                calls.append((key, title, code))
                self.reply(code)

        source = read_example_skill("http-operation-retry")
        workflow = compile_ir_to_workflow(parse_skill_text(source))
        self.assertEqual(validate_workflow_structured(workflow), [])
        post = next(n for n in workflow["nodes"] if n["type"] == "tool_call")
        self.assertEqual(post["retry"]["max_attempts"], 1)
        with TemporaryDirectory() as temp, _serving(Provider) as origin:
            request = post["connector"]["request"]
            self.assertEqual((request["url"], request["allowed_origins"]), ("https://example.invalid/operations", ["https://example.invalid"]))
            request.update(url=origin + "/operations", allowed_origins=[origin])
            executor = LocalExecutor(Path(temp), storage="sqlite", connector_runtime=ConnectorRuntime(http_allowed_origins=[origin]))
            def decide(key, title, approve=True):
                before = list(calls)
                run = executor.run(workflow, context={"input": {"operation_id": key, "title": title}})
                self.assertEqual((run["status"], calls), ("waiting", before))
                return executor.resume(run["run_id"], approved=approve)

            self.assertEqual(decide("ignored", "ignored", False)["status"], "failed")
            self.assertEqual((ledger, calls), ({}, []))
            run = decide("one", "First")
            result = run["node_results"][post["id"]]
            self.assertEqual((run["status"], result["attempts"], result["output"]["status_code"]), ("completed", 2, 200))
            self.assertEqual(calls, [("one", "First", 503), ("one", "First", 200)])
            self.assertEqual(decide("one", "Changed")["status"], "failed")
            self.assertEqual([c[2] for c in calls[-2:]], [409, 409])
            self.assertEqual(ledger, {"one": "First"})
            self.assertEqual(decide("two", "Second")["status"], "completed")
            self.assertEqual(ledger, {"one": "First", "two": "Second"})
