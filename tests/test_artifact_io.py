import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from skill2workflow.artifact_io import (
    MAX_WORKFLOW_ARTIFACT_BYTES,
    encode_workflow_artifact,
    inspect_workflow_artifact,
    read_workflow_artifact,
    workflow_content_checksum,
)
from tests.support.file_races import BoundedReadChecks
from tests.support.state import StateWorkspaceTestCase


class WorkflowArtifactIoTests(BoundedReadChecks, StateWorkspaceTestCase):
    size_error = f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes"

    def test_identical_artifact_reuses_digest_but_reads_fresh_documents(self):
        document = {"workflow": {"id": "repeated-artifact-check"}, "input_schema": {"required": ["label"]}}
        checksum = workflow_content_checksum(document)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "artifact.json"
            path.write_bytes(encode_workflow_artifact(document))
            with patch("skill2workflow.artifact_io.workflow_content_checksum", wraps=workflow_content_checksum) as digest:
                first, issue = inspect_workflow_artifact(root, path, checksum)
                self.assertIsNone(issue)
                first["input_schema"]["required"].clear()
                self.assertEqual(inspect_workflow_artifact(root, path, checksum), (document, None))
                digest.assert_called_once()
                self.assertEqual(inspect_workflow_artifact(root, path, "0" * 64), (None, "checksum_mismatch"))
                path.write_text(json.dumps(document), encoding="utf-8")
                self.assertEqual(inspect_workflow_artifact(root, path, checksum), (document, None))
                path.write_text(json.dumps({**document, "input_schema": {"required": []}}), encoding="utf-8")
                self.assertEqual(inspect_workflow_artifact(root, path, checksum), (None, "checksum_mismatch"))
                path.write_text('{"workflow":{},"workflow":{}}', encoding="utf-8")
                self.assertEqual(inspect_workflow_artifact(root, path, checksum), (None, "invalid_json"))

    def test_encode_rejects_oversized_artifact_before_installation(self):
        with self.assertRaisesRegex(
            ValueError,
            f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
        ):
            encode_workflow_artifact({"description": "x" * MAX_WORKFLOW_ARTIFACT_BYTES})

    def test_read_rejects_oversized_artifact_before_opening(self):
        self.assert_oversize_refused(self.root / "artifact.json", read_workflow_artifact,
                                     b" " * (MAX_WORKFLOW_ARTIFACT_BYTES + 1), self.size_error)

    def test_read_rejects_symlink_and_path_replacement(self):
        contents = ("{}", "{}", "{}")
        self.assert_substitution_refused(self.root / "artifact.json", read_workflow_artifact, contents, "workflow artifact changed while being read")
    def test_read_rejects_growth_past_bound(self):
        self.assert_growth_refused(self.root / "artifact.json", read_workflow_artifact, '{}',
                                   MAX_WORKFLOW_ARTIFACT_BYTES, self.size_error)
