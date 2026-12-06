import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.cli import main


class AssistedCompileTests(TestCase):
    def test_only_reviewed_candidate_can_be_extracted_for_publication(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "SKILL.md"
            skill.write_text("## Steps\n1. Review the form\n")
            profiles = root / "profiles"
            profiles.write_text(json.dumps({"default": {"provider": "openai", "model": "sample",
                "endpoint": "https://example.test/chat", "credential_handle": "model"}}))
            profiles.chmod(0o600)
            credential = root / "credential"
            credential.write_text('{"credentials":{"model":"secret-value"}}')
            credential.chmod(0o600)
            draft, accepted = root / "review.json", root / "workflow.json"
            suggestion = {"workflow_json": "", "skill_markdown": skill.read_text(), "confidence": 0.8,
                          "evidence": [{"line": 2, "risk": "human_approval"}]}
            with patch("skill2workflow.adapters.native.structured_model", return_value=(suggestion, {})), redirect_stdout(StringIO()):
                self.assertEqual(main(["compile", str(skill), "--assist-llm", "--connector-config", str(profiles),
                                       "--credential-file", str(credential), "-o", str(draft)]), 0)
            result = json.loads(draft.read_bytes())
            from skill2workflow.compiler import validate_workflow_structured
            self.assertTrue(validate_workflow_structured(result))
            self.assertNotIn("secret-value", draft.read_text())
            with redirect_stdout(StringIO()):
                args = ["accept-draft", str(draft), "--expected-candidate-checksum", result["candidate_checksum"], "-o", str(accepted)]
                self.assertEqual(main(args), 0)
                self.assertEqual(validate_workflow_structured(json.loads(accepted.read_bytes())), [])
                result["workflow"]["entry"] = "changed"
                draft.write_text(json.dumps(result))
                self.assertEqual(main(args), 1)
