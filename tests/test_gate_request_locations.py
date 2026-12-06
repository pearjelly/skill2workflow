"""Locate a blocked saved request without printing its input or changing its wire report."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.connectors import ConnectorExecutionError, _mapped_http_request
from skill2workflow.gate_preview import GateHttpRequestBlocked, require_gate_http_ready
from tests.test_approval_review import _invoke
from tests.test_bundle_gate_preview import _routes, _start as start_bundle


PRIVATE = "private-location-canary"
URL = "http://127.0.0.1:1/" + PRIVATE


def _workflow():
    workflow = _routes()  # deliberately not in execution order
    index, node = next((i, n) for i, n in enumerate(workflow["nodes"]) if n["id"] == "prepare")
    node["metadata"] = {"source": {"kind": "ordered_step", "line": 19}}
    node["connector"] = {"id": "http", "request": {"url": URL, "input_mapping": [
        {"from": "/input/unused", "to": "/query/optional", "required": False},
        {"from": "/input/" + PRIVATE, "to": "/query/" + PRIVATE}]}}
    return workflow, node, f"/nodes/{index}/connector/request"


class GateRequestLocationTests(TestCase):
    def test_saved_mapping_issue_is_independent_of_runtime_error_text(self):
        workflow, _, prefix = _workflow()
        summary = {"current_node": "gate", "workflow_id": "route_review", "workflow_version": "0.1.0"}

        def changed_runtime_text(*args, **kwargs):
            try:
                return _mapped_http_request(*args, **kwargs)
            except ConnectorExecutionError as error:
                error.args = (PRIVATE,)
                raise

        with patch("skill2workflow.preflight._mapped_http_request", side_effect=changed_runtime_text):
            with self.assertRaises(GateHttpRequestBlocked) as refusal:
                require_gate_http_ready(workflow, summary, approved=True, saved_input={PRIVATE: []})
        reason = str(refusal.exception)
        self.assertIn("http_query_value_invalid", reason)
        self.assertIn(prefix + "/input_mapping/1/from", reason)
        self.assertNotIn(PRIVATE, reason)

    def test_repeated_source_is_attributed_to_the_actual_failing_mapping(self):
        workflow, node, prefix = _workflow()
        request = node["connector"]["request"]
        request["input_mapping"][0] = {"from": "/input/" + PRIVATE, "to": "/body/allowed"}
        payload = {PRIVATE: {"value": PRIVATE}}
        with self.assertRaises(ConnectorExecutionError) as runtime:
            _mapped_http_request(request, {"input": payload})
        self.assertEqual(str(runtime.exception), "http connector query input mapping value must be a string, number, or boolean")
        self.assertEqual(runtime.exception.mapping_index, 1)
        summary = {"current_node": "gate", "workflow_id": "route_review", "workflow_version": "0.1.0"}
        with self.assertRaises(GateHttpRequestBlocked) as refusal:
            require_gate_http_ready(workflow, summary, approved=True, saved_input=payload)
        self.assertIn(prefix + "/input_mapping/1/from ", str(refusal.exception))
        self.assertNotIn(PRIVATE, str(refusal.exception))

    def test_read_only_preview_and_refusal_locate_the_same_saved_declaration(self):
        for kind in ("published", "bundle"):
            with self.subTest(kind=kind), TemporaryDirectory() as tmp:
                root = Path(tmp)
                workflow, node, prefix = _workflow()
                if kind == "bundle":
                    node["connector"].update(id="http_assert", assertions=[{"path": "/result", "equals": True}])
                    _, _, decide = start_bundle(self, root, "json", workflow, payload={PRIVATE: []})
                    preview = [*decide, "--dry-run", "--http-request-checks"]
                else:
                    control = LocalControlPlane(root, storage="sqlite")
                    control.publish_workflow(workflow)
                    run = control.run_published_workflow("route_review", "0.1.0")
                    preview = ["approval-review", run["run_id"], "--state-dir", tmp, "--http-request-checks"]
                    decide = json.loads(_invoke([*preview, "--format", "json"])[1])["operator_commands"]["approve_run"][1:]
                expected = f"Source field: {prefix}/input_mapping/1/from (recorded Skill line 19)."
                with patch("skill2workflow.connectors._open_http_request", side_effect=AssertionError):
                    code, text, err = _invoke([*preview, "--format", "text"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn(expected, text)
                    self.assertIn("before starting a replacement run", text)
                    code, out, err = _invoke([*decide, "--require-ready-http-request"])
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(expected, err)
                    self.assertNotIn(PRIVATE, text + err)
                    code, raw, err = _invoke([*preview, "--format", "json"])
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(json.loads(raw)["http_request_checks"], [
                        {"node_id": "prepare", "status": "blocked",
                         "issue": "http_query_value_invalid" if kind == "bundle" else "required_mapping_input_missing"}])
                    self.assertNotIn("Source field", raw)
                    self.assertNotIn(PRIVATE, raw)

    def test_exact_mapping_errors_and_aggregate_errors_point_to_different_fields(self):
        for issue, payload, edits, suffix in (
            ("http_query_value_invalid", {PRIVATE: []}, {}, "/input_mapping/1/from"),
            ("http_body_parent_invalid", {PRIVATE: 1}, {"body": {PRIVATE: "not an object"}}, "/input_mapping/1/to"),
            ("http_body_parent_invalid", {PRIVATE: 1}, {"body": []}, "/body"),
            ("http_url_too_large", {PRIVATE: "x" * 17000}, {}, ""),
            ("http_url_invalid", {}, {"url": "no scheme"}, "/url"),
        ):
            with self.subTest(issue=issue, field=suffix):
                workflow, node, prefix = _workflow()
                node["metadata"]["source"]["line"] = True  # not a trusted recorded line
                req = node["connector"]["request"]
                req.update(edits)
                if "body" in edits:
                    req["input_mapping"][1]["to"] = "/body/" + PRIVATE + "/nested"
                summary = {"current_node": "gate", "workflow_id": "route_review", "workflow_version": "0.1.0"}
                with self.assertRaises(GateHttpRequestBlocked) as refusal:
                    require_gate_http_ready(workflow, summary, approved=True, saved_input=payload)
                reason = str(refusal.exception)
                self.assertIn(issue, reason)
                self.assertIn(f"Source field: {prefix}{suffix}.", reason)
                self.assertNotIn(PRIVATE, reason)
                self.assertNotIn("recorded Skill line", reason)
