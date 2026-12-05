import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.visualizer import workflow_to_litegraph
from tests.test_visualizer import _authoring_workflow


class HttpDraftExportTests(TestCase):
    def test_untouched_invalid_http_fields_require_explicit_export(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source, graph_path, draft = (root / name for name in ("source.json", "graph.json", "draft.json"))
            workflow = _authoring_workflow()
            request = workflow["nodes"][2]["connector"]["request"]
            request.update(method=False, url=None, headers=["original"])
            original = json.dumps(workflow)
            source.write_text(original)
            graph = workflow_to_litegraph(workflow)
            graph["nodes"][2]["title"] = "Edited title"
            graph_path.write_text(json.dumps(graph))
            args = ["write-back", str(source), str(graph_path), "-o"]
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main([*args, str(source)]), 1)
                self.assertEqual(source.read_text(), original)
                self.assertEqual(main([*args, str(draft), "--export-draft"]), 0)
                exported = json.loads(draft.read_text())
                self.assertEqual(exported["nodes"][2]["title"], "Edited title")
                self.assertIs(exported["nodes"][2]["connector"]["request"]["method"], False)
                self.assertEqual(exported["nodes"][2]["connector"]["request"], request)
                self.assertEqual(main([*args, str(source), "--export-draft"]), 1)
                self.assertEqual(source.read_text(), original)
                self.assertEqual(main(["validate", str(draft)]), 1)
                with self.assertRaises(ValueError):
                    LocalControlPlane(root / "state").publish_workflow(exported)
                graph["nodes"][2]["properties"]["connector"]["request"]["method"] = 0
                graph_path.write_text(json.dumps(graph))
                self.assertEqual(main([*args, str(root / "new.json"), "--export-draft"]), 1)
                self.assertFalse((root / "new.json").exists())

    def test_corrected_field_can_be_written_back_normally(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            workflow = _authoring_workflow()
            workflow["nodes"][2]["connector"]["request"]["method"] = False
            graph = workflow_to_litegraph(workflow)
            graph["nodes"][2]["properties"]["connector"]["request"]["method"] = "POST"
            source, graph_path, output = (root / name for name in ("source", "graph", "result"))
            source.write_text(json.dumps(workflow))
            graph_path.write_text(json.dumps(graph))
            self.assertEqual(main(["write-back", str(source), str(graph_path), "-o", str(output)]), 0)
            self.assertEqual(json.loads(output.read_text())["nodes"][2]["connector"]["request"]["method"], "POST")
