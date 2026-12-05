"""Agreement between graph write-back, static review and actual connector retries."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.executor import LocalExecutor
from skill2workflow.explain import build_workflow_explanation
from skill2workflow.visualizer import apply_litegraph_edits_to_workflow, workflow_to_litegraph
from tests.test_executor import _http_connector_workflow, _SequenceConnectorRuntime


class RetryInheritanceTests(TestCase):
    def test_first_tool_retry_round_trips_only_an_explicit_graph_declaration(self):
        for initial in ({}, {"retry": None}):
            workflow = _http_connector_workflow("https://example.invalid")
            node = next(n for n in workflow["nodes"] if n["id"] == "call_api")
            node.pop("retry", None)
            node.update(initial)
            graph = workflow_to_litegraph(workflow)
            props = next(n["properties"] for n in graph["nodes"] if n["properties"]["workflow_node_id"] == "call_api")
            props["retry"] = {"max_attempts": 2, "unexpected_field": 7}
            for old_flag in (None, False, 1, "true"):
                props["declare_retry"] = old_flag
                self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)
            props["declare_retry"] = True
            edited = apply_litegraph_edits_to_workflow(workflow, graph)
            expected = copy.deepcopy(workflow)
            next(n for n in expected["nodes"] if n["id"] == "call_api")["retry"] = {"max_attempts": 2}
            self.assertEqual(edited, expected)
            runtime = _SequenceConnectorRuntime([{"status": "failed", "error": "temporary", "output": {}}] * 2
                                                + [{"status": "completed", "output": {}}])
            with TemporaryDirectory() as tmp:
                self.assertEqual(LocalExecutor(Path(tmp), connector_runtime=runtime).run(edited)["status"], "completed")
                self.assertEqual(runtime.calls, 3)
            props["retry"] = {"backoff_ms": 0}
            edited = apply_litegraph_edits_to_workflow(workflow, graph)
            self.assertEqual(next(n["retry"] for n in edited["nodes"] if n["id"] == "call_api"), {"backoff_ms": 0})
            props["retry"]["backoff_ms"] = None
            self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)
            props["retry"]["backoff_ms"] = True
            with self.assertRaisesRegex(ValueError, "backoff_ms"):
                apply_litegraph_edits_to_workflow(workflow, graph)

    def test_first_retry_cannot_be_declared_on_a_recording_or_control_node(self):
        workflow = _http_connector_workflow("https://example.invalid")
        graph = workflow_to_litegraph(workflow)
        for node in workflow["nodes"]:
            if node["type"] != "tool_call":
                node.pop("retry", None)
                props = next(n["properties"] for n in graph["nodes"] if n["properties"]["workflow_node_id"] == node["id"])
                props.update(declare_retry=True, retry={"max_attempts": 4})
        self.assertEqual(apply_litegraph_edits_to_workflow(workflow, graph), workflow)

    def test_partial_null_and_zero_retry_fields_match_execution_after_round_trip(self):
        for retry, count, delay in (({}, 2, 125), ({"max_attempts": None, "backoff_ms": None}, 2, 125),
                                    ({"max_attempts": 1}, 1, 125), ({"backoff_ms": 0}, 2, 0),
                                    ({"max_attempts": 0, "backoff_ms": None}, 0, 125)):
            with self.subTest(retry=retry), TemporaryDirectory() as tmp:
                workflow = _http_connector_workflow("https://example.invalid")
                workflow["policies"] = {"default_retry": {"max_attempts": 2, "backoff_ms": 125}}
                node = next(n for n in workflow["nodes"] if n["id"] == "call_api")
                node["retry"] = retry.copy()
                graph = workflow_to_litegraph(workflow)
                graph["nodes"][0]["pos"] = [20, 35]
                edited = apply_litegraph_edits_to_workflow(workflow, graph)
                self.assertEqual(next(n["retry"] for n in edited["nodes"] if n["id"] == "call_api"), retry)
                explanation = build_workflow_explanation(edited)
                policy = next(n["retry"] for n in explanation["nodes"] if n["id"] == "call_api")
                self.assertEqual(policy, {"max_attempts": count, "backoff_ms": delay})
                runtime = _SequenceConnectorRuntime([{"status": "failed", "error": "temporary", "output": {}}] * count
                                                    + [{"status": "completed", "output": {}}])
                sleeps = []
                state = LocalExecutor(Path(tmp), connector_runtime=runtime, sleeper=sleeps.append).run(edited)
                self.assertEqual(state["status"], "completed")
                self.assertEqual(runtime.calls, count + 1)
                self.assertEqual(sleeps, [delay / 1000] * count if delay else [])

    def test_write_back_rejects_non_integer_retry_and_node_timeout_edits(self):
        workflow = _http_connector_workflow("https://example.invalid")
        next(n for n in workflow["nodes"] if n["id"] == "call_api")["retry"] = {"max_attempts": 0}
        original = copy.deepcopy(workflow)
        for field in ("max_attempts", "backoff_ms", "timeout_ms"):
            for value in (True, False, 1.5, -0.5, []):
                with self.subTest(field=field, value=value):
                    graph = workflow_to_litegraph(workflow)
                    props = next(n["properties"] for n in graph["nodes"] if n["properties"]["workflow_node_id"] == "call_api")
                    (props if field == "timeout_ms" else props["retry"])[field] = value
                    with self.assertRaisesRegex(ValueError, field):
                        apply_litegraph_edits_to_workflow(workflow, graph)
        self.assertEqual(workflow, original)

    def test_portable_graph_text_is_exact_for_retry_and_both_timeouts(self):
        workflow = _http_connector_workflow("https://example.invalid")
        node = next(n for n in workflow["nodes"] if n["id"] == "call_api")
        node["retry"] = {"max_attempts": 0}
        graph = workflow_to_litegraph(workflow)
        props = next(n["properties"] for n in graph["nodes"] if n["properties"]["workflow_node_id"] == "call_api")
        props["retry"].update(max_attempts="90071992547409910e-1", backoff_ms=".60E+5")
        props["timeout_ms"] = "86400000."
        props["connector"]["request"]["timeout_ms"] = "12500e-2"
        def result():
            return next(n for n in apply_litegraph_edits_to_workflow(workflow, graph)["nodes"] if n["id"] == "call_api")
        edited = result()
        for actual, expected in [(edited["retry"]["max_attempts"], 9007199254740991), (edited["retry"]["backoff_ms"], 60000),
                                 (edited["timeout_ms"], 86400000), (edited["connector"]["request"]["timeout_ms"], 125)]:
            self.assertIs(type(actual), int)
            self.assertEqual(actual, expected)
        for text in ["1.0000000000000001", "1e-99999999999999999", "1e99999999999999999",
                     "9007199254740992.0", "-.01e2", ".1_0e2", " 1e1", "1.0" + "0" * 254]:
            with self.subTest(text=text):
                props["retry"]["max_attempts"] = text
                with self.assertRaisesRegex(ValueError, "retry.max_attempts"):
                    result()
        props["retry"]["max_attempts"] = "-.0e" + "9" * 200
        self.assertEqual(result()["retry"]["max_attempts"], 0)
        for where, key, text in [(props["retry"], "backoff_ms", "60000.1e1"), (props, "timeout_ms", "86400001.0")]:
            with self.subTest(key=key):
                before = where[key]
                where[key] = text
                with self.assertRaisesRegex(ValueError, key):
                    result()
                where[key] = before

    def test_return_to_inheritance_omits_overrides_instead_of_creating_new_nulls(self):
        workflow = _http_connector_workflow("https://example.invalid")
        node = next(n for n in workflow["nodes"] if n["id"] == "call_api")
        node["retry"] = {"max_attempts": 0}
        workflow["policies"] = {"default_retry": {"max_attempts": 1, "backoff_ms": 200}}
        graph = workflow_to_litegraph(workflow)
        props = next(n["properties"] for n in graph["nodes"] if n["properties"]["workflow_node_id"] == "call_api")
        props["retry"].update(max_attempts=None, backoff_ms=None)
        edited = apply_litegraph_edits_to_workflow(workflow, graph)
        self.assertEqual(next(n["retry"] for n in edited["nodes"] if n["id"] == "call_api"), {})
        self.assertEqual(node["retry"], {"max_attempts": 0})
        result = build_workflow_explanation(edited)
        self.assertEqual(next(n["retry"] for n in result["nodes"] if n["id"] == "call_api"),
                         {"max_attempts": 1, "backoff_ms": 200})
