import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.compiler import validate_workflow_structured
from skill2workflow.control_plane import LocalControlPlane


class ConnectorRequestValidationTests(TestCase):
    def test_missing_requests_are_rejected_by_validator_cli_and_publication(self):
        original = json.loads(Path("examples/workflows/http-connector.workflow.json").read_text())
        for connector_id in ("http", "http_assert"):
            for request in (None, "not an object"):
                with self.subTest(connector=connector_id, request=request), TemporaryDirectory() as temporary:
                    workflow = copy.deepcopy(original)
                    index, node = next((i, n) for i, n in enumerate(workflow["nodes"]) if n["type"] == "tool_call")
                    node["connector"] = {"id": connector_id}
                    if request is not None:
                        node["connector"]["request"] = request
                    errors = validate_workflow_structured(workflow)
                    self.assertIn(
                        ("connector_request_missing", ["nodes", index, "connector", "request"]),
                        [(error["code"], error["path"]) for error in errors],
                    )
                    path = Path(temporary) / "workflow.json"
                    path.write_text(json.dumps(workflow))
                    stdout = StringIO()
                    with redirect_stdout(stdout):
                        self.assertEqual(main(["validate", str(path), "--format", "json"]), 1)
                    self.assertFalse(json.loads(stdout.getvalue())["valid"])
                    control = LocalControlPlane(Path(temporary) / "state")
                    with self.assertRaises(ValueError):
                        control.publish_workflow(workflow)
                    self.assertEqual(control.list_workflows(), [])

    def test_draft_preflight_locates_invalid_request_and_only_repaired_draft_publishes(self):
        for kind in ("http", "http_assert"):
            with self.subTest(kind=kind), TemporaryDirectory() as temporary:
                draft = json.loads(Path("examples/workflows/http-connector.workflow.json").read_text())
                index, node = next((i, n) for i, n in enumerate(draft["nodes"]) if n["type"] == "tool_call")
                node["metadata"] = {"source": {"kind": "ordered_step", "line": 17, "file": "private-source"}}
                node["connector"] = {"id": kind}
                if kind == "http_assert":
                    node["connector"]["assertions"] = [{"path": "/ok", "equals": True}]
                path = Path(temporary) / "draft.json"
                state = Path(temporary) / "state"
                publish = ["publish", str(path), "--state-dir", str(state)]
                preflight = ["preflight", str(path), "--format", "text"]
                for invalid in ({}, {"request": None}, {"request": "private-value"}):
                    node["connector"].update(invalid)
                    path.write_text(json.dumps(draft))
                    for command in (preflight, publish):
                        stderr = StringIO()
                        with redirect_stderr(stderr), redirect_stdout(StringIO()):
                            self.assertEqual(main(command), 1)
                        self.assertIn(f"/nodes/{index}/connector/request", stderr.getvalue())
                        self.assertIn("recorded Skill line 17", stderr.getvalue())
                        self.assertIn("url", stderr.getvalue())
                        self.assertNotIn("private-", stderr.getvalue())
                    self.assertEqual(LocalControlPlane(state, storage="sqlite").list_workflows(), [])
                node["connector"]["request"] = {"url": "https://example.invalid/check"}
                path.write_text(json.dumps(draft))
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(preflight), 0)
                    self.assertEqual(main(publish), 0)
                self.assertEqual(len(LocalControlPlane(state, storage="sqlite").list_workflows()), 1)

    def test_request_location_omits_unusable_source_lines(self):
        draft = json.loads(Path("examples/workflows/http-connector.workflow.json").read_text())
        index, node = next((i, n) for i, n in enumerate(draft["nodes"]) if n["type"] == "tool_call")
        node["connector"] = {"id": "http"}
        for source in (None, {"kind": "generated", "line": 7}, {"kind": "ordered_step", "line": True},
                       {"kind": "ordered_step", "line": -1}, {"kind": "ordered_step", "line": 10**12}):
            with self.subTest(source=source):
                node["metadata"] = {"source": source}
                error = next(e for e in validate_workflow_structured(draft) if e["code"] == "connector_request_missing")
                self.assertIn(f"/nodes/{index}/connector/request", error["message"])
                self.assertNotIn("Skill line", error["message"])
