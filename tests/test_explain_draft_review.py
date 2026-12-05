import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.cli import main
from tests.test_explain import _workflow


def invoke(*args):
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main([str(arg) for arg in args])
    return code, stdout.getvalue(), stderr.getvalue()


class DraftExplanationTests(TestCase):
    def test_legacy_request_can_be_reviewed_and_is_still_rejected_at_publication(self):
        workflow = _workflow()
        del workflow["nodes"][2]["connector"]["request"]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.json"
            original = json.dumps(workflow).encode()
            path.write_bytes(original)
            strict = invoke("explain", path)
            self.assertEqual(strict[:2], (1, ""))
            self.assertIn("requires connector.request", strict[2])
            for fmt in ("json", "text"):
                code, output, error = invoke("explain", path, "--draft-review", "--format", fmt)
                self.assertEqual((code, error), (0, ""))
                self.assertIn("call_api", output)
                if fmt == "json":
                    self.assertEqual(json.loads(output)["schema_version"], "skill2workflow-workflow-explanation-0.1.0")
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(invoke("explain", path), strict)
            self.assertEqual(invoke("publish", path, "--state-dir", Path(tmp) / "state")[:2], (1, ""))
            workflow["entry"] = "unknown_node"
            path.write_text(json.dumps(workflow))
            self.assertEqual(invoke("explain", path, "--draft-review")[:2], (1, ""))

    def test_draft_option_preserves_valid_output_and_rejects_malformed_request_data(self):
        workflow = _workflow()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "workflow.json"
            path.write_text(json.dumps(workflow))
            expected = invoke("explain", path)
            self.assertEqual(expected[0], 0)
            self.assertEqual(invoke("explain", path, "--draft-review"), expected)
            workflow["nodes"][2]["connector"]["request"]["method"] = False
            path.write_text(json.dumps(workflow))
            self.assertEqual(invoke("explain", path, "--draft-review")[:2], (1, ""))
