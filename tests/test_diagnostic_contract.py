import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane


class DiagnosticContractTests(TestCase):
    def test_metadata_type_uses_one_diagnostic_in_each_profile_and_blocks_publish(self):
        source = Path(__file__).resolve().parents[1] / "examples/workflows/http-connector.workflow.json"
        workflow = json.loads(source.read_bytes())
        workflow["workflow"]["id"] = False
        original = copy.deepcopy(workflow)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.json"
            path.write_text(json.dumps(workflow), encoding="utf-8")
            for flags, code, message in (
                ([], "workflow_field_invalid", "workflow.workflow.id does not match the documented JSON shape"),
                (["--legacy-diagnostics"], "workflow_metadata_invalid", "workflow.id must be a non-empty string"),
            ):
                with self.subTest(flags=flags), redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                    self.assertEqual(main(["validate", str(path), "--format", "json", *flags]), 1)
                    report = json.loads(stdout.getvalue())
                    self.assertFalse(report["valid"])
                    self.assertEqual(report["errors"], [
                        {"code": code, "message": message, "path": ["workflow", "id"], "severity": "error"}
                    ])
                    self.assertEqual(stderr.getvalue(), "")
            control = LocalControlPlane(Path(tmp) / "state", storage="sqlite")
            with self.assertRaises(ValueError):
                control.publish_workflow(workflow)
            self.assertEqual(control.list_workflows(), [])
            self.assertEqual(workflow, original)
