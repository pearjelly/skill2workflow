import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.artifact_io import (
    MAX_WORKFLOW_ARTIFACT_BYTES,
    encode_workflow_artifact,
    inspect_workflow_artifact,
    read_workflow_artifact,
    workflow_content_checksum,
)
from tests.support.file_races import mutate_on_open


class WorkflowArtifactIoTests(TestCase):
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
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "artifact.json"
            path.write_bytes(b" " * (MAX_WORKFLOW_ARTIFACT_BYTES + 1))

            with patch("skill2workflow.security.safe_io.os.open") as open_file:
                with self.assertRaisesRegex(
                    ValueError,
                    f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
                ):
                    read_workflow_artifact(path)
            open_file.assert_not_called()

    def test_read_rejects_symlink_and_path_replacement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "artifact.json"
            outside = root / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            path.symlink_to(outside)

            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                read_workflow_artifact(path)

            path.unlink()
            path.write_text("{}", encoding="utf-8")
            replacement = root / "replacement.json"
            replacement.write_text("{}", encoding="utf-8")
            with mutate_on_open(path, lambda: replacement.replace(path)):
                with self.assertRaisesRegex(
                    ValueError, "workflow artifact changed while being read"
                ):
                    read_workflow_artifact(path)
    def test_read_rejects_growth_past_bound(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "artifact.json"
            path.write_text("{}", encoding="utf-8")
            with patch(
                "skill2workflow.security.safe_io.os.read",
                return_value=b"x" * (MAX_WORKFLOW_ARTIFACT_BYTES + 1),
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
                ):
                    read_workflow_artifact(path)
