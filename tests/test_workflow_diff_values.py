"""Structural review must not merge distinct JSON values inside a workflow."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from skill2workflow import bundles
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.service_client import fetch_workflow_diff
from skill2workflow.workflow_diff import workflow_diff_changes
from tests.test_http_json_admission import _runtime
from tests.test_service import _service_config


FIXTURE = Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json"


def draft(value):
    workflow = json.loads(FIXTURE.read_bytes())
    node = next(n for n in workflow["nodes"] if n["type"] == "tool_call")
    node["connector"]["request"]["body"] = {"private-field": [{"item": value}]}
    return workflow


class WorkflowDiffValueTests(TestCase):
    def test_bundle_and_published_diff_identify_a_changed_http_node_without_values(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = draft(True), draft(1)
            new["workflow"]["version"] = "0.2.0"
            a, b = root / "a.s2w", root / "b.s2w"
            bundles.create_workflow_bundle(old, a)
            bundles.create_workflow_bundle(new, b)
            report = bundles.diff_workflow_bundles(a, b)
            self.assertNotEqual(report["from"]["sha256"], report["to"]["sha256"])
            self.assertTrue(report["changed"])
            self.assertEqual(report["changes"]["sections"], ["nodes"])
            self.assertEqual(report["changes"]["nodes"], {"added": [], "removed": [], "changed": ["call_api"]})
            self.assertNotIn("private-field", json.dumps(report))
            for backend in ("json", "sqlite"):
                with self.subTest(backend=backend):
                    control = LocalControlPlane(root / backend, storage=backend)
                    control.publish_workflow(old)
                    control.publish_workflow(new)
                    diff = control.diff_workflow_versions(old["workflow"]["id"], "0.1.0", "0.2.0")
                    self.assertTrue(diff["changed"])
                    self.assertEqual(diff["changes"], report["changes"])
                    self.assertNotIn("private-field", json.dumps(diff))

    def test_every_value_bearing_section_preserves_nested_json_distinctions(self):
        for before, after in ((True, 1), (0, False), (1, 1.0), (0.0, -0.0), (None, "null")):
            with self.subTest(before=before, after=after):
                def sample(value):
                    nested = {"private-field": [[value]]}
                    return {"workflow": {"metadata": nested}, "input_schema": nested, "policies": nested,
                            "nodes": [{"id": "n", "metadata": nested}], "edges": [{"id": "e", "metadata": nested}],
                            "extension": nested}
                changes = workflow_diff_changes(sample(before), sample(after))
                self.assertEqual(changes["sections"], ["workflow", "input_schema", "policies", "nodes", "edges", "other"])
                self.assertEqual(changes["nodes"]["changed"], ["n"])
                self.assertEqual(changes["edges"]["changed"], ["e"])
                self.assertNotIn("private-field", json.dumps(changes))

    def test_identity_ordering_and_missing_field_conventions_remain_unchanged(self):
        before = draft([1, 2])
        after = copy.deepcopy(before)
        after["workflow"].update(version="0.2.0", status="published")
        after["nodes"].reverse()
        after["edges"].reverse()
        for n in after["nodes"]:
            if "connector" in n:
                n["connector"] = dict(reversed(list(n["connector"].items())))
        self.assertEqual(workflow_diff_changes(before, after)["sections"], [])
        after["review_extension"] = None
        self.assertEqual(workflow_diff_changes(before, after)["sections"], ["other"])
        self.assertEqual(workflow_diff_changes(before, draft([2, 1]))["nodes"]["changed"], ["call_api"])

    def test_partial_shape_diff_preserves_last_named_item_and_redacts_extension_payloads(self):
        old = {"entry": None, "nodes": [None, {"id": 7}, {"id": "n", "title": "ignored"},
                                       {"id": "n", "private-key": [False]}, {"id": "gone"}],
               "edges": "unsupported"}
        new = {"policies": None, "input_schema": None,
               "nodes": [{"id": "z"}, {"id": "n", "private-key": [0]}, {"id": "a"}],
               "edges": [{"id": "e"}], "private-key": None}
        self.assertEqual(workflow_diff_changes(old, new), {
            "sections": ["input_schema", "policies", "nodes", "edges", "other"],
            "workflow_changed": False, "entry_changed": False, "input_schema_changed": True,
            "policies_changed": True, "other_changed": True,
            "nodes": {"added": ["a", "z"], "removed": ["gone"], "changed": ["n"]},
            "edges": {"added": ["e"], "removed": [], "changed": []},
        })
        new["nodes"][1]["private-key"] = [False]
        self.assertEqual(workflow_diff_changes(old, new)["nodes"]["changed"], [])

    def test_each_verified_bundle_is_read_only_once_for_both_digest_and_changes(self):
        with TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.s2w", Path(tmp) / "b.s2w"
            bundles.create_workflow_bundle(draft(1), a)
            bundles.create_workflow_bundle(draft(2), b)
            with patch.object(bundles, "_read_bundle_bytes", wraps=bundles._read_bundle_bytes) as reader:
                report = bundles.diff_workflow_bundles(a, b)
                self.assertEqual(reader.call_args_list, [call(a), call(b)])
            self.assertTrue(report["changed"])

    def test_read_only_service_reports_the_same_typed_change(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage="sqlite")
            old, new = draft(False), draft(0)
            new["workflow"]["version"] = "0.2.0"
            control.publish_workflow(old)
            control.publish_workflow(new)
            before = control.list_audit_events()
            with _runtime(config) as (host, port):
                report = fetch_workflow_diff(f"http://{host}:{port}", config.auth_token_file,
                                             old["workflow"]["id"], "0.1.0", "0.2.0")
            self.assertTrue(report["changed"])
            self.assertEqual(report["changes"]["nodes"]["changed"], ["call_api"])
            self.assertNotIn("private-field", json.dumps(report))
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(control.list_audit_events(), before)
