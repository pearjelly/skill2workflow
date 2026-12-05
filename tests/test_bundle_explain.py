"""Read-only behavioral review of the workflow in a portable Bundle."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import bundles
from tests.test_approval_review import _invoke


FIXTURES = Path(__file__).resolve().parents[1] / "examples/workflows"


class BundleExplainTests(TestCase):
    def test_explanation_and_notes_match_dsl_without_disclosing_requests_or_extracting(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, source = root / "received.s2w", root / "draft.json"
            workflow = json.loads((FIXTURES / "http-action-flow.workflow.json").read_bytes())
            for node in workflow["nodes"]:
                if node["type"] == "tool_call":
                    node["connector"]["request"]["url"] = "https://example.invalid/private-review-path"
            source.write_text(json.dumps(workflow), encoding="utf-8")
            bundles.create_workflow_bundle(workflow, bundle)
            original = bundle.read_bytes()
            pin = bundles.verify_workflow_bundle(bundle)["bundle_sha256"]
            for options in ([], ["--format", "text"], ["--format", "text", "--execution-notes"]):
                expected = _invoke(["explain", str(source), *options])
                self.assertEqual((expected[0], expected[2]), (0, ""))
                with patch.object(bundles, "_read_bundle_bytes", wraps=bundles._read_bundle_bytes) as reader:
                    actual = _invoke(["bundle-explain", str(bundle), "--expected-bundle-sha256", pin, *options])
                    reader.assert_called_once_with(bundle)
                self.assertEqual(actual, expected)
                self.assertNotIn("private-review-path", actual[1])
                if "--execution-notes" in options:
                    self.assertIn("waits for an explicit approve/reject decision", actual[1])
                    self.assertIn("checks the declared JSON assertions", actual[1])
            self.assertEqual(bundle.read_bytes(), original)
            self.assertEqual(set(root.iterdir()), {source, bundle})

    def test_missing_request_is_explained_but_does_not_mean_ready(self):
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "draft.s2w"
            workflow = json.loads((FIXTURES / "operations-analysis.workflow.json").read_bytes())
            next(n for n in workflow["nodes"] if (n.get("connector") or {}).get("id") == "http")["connector"]["request"].pop("url")
            bundles.create_workflow_bundle(workflow, bundle)
            code, out, err = _invoke(["bundle-explain", str(bundle), "--format", "text", "--execution-notes"])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("HTTP URL is missing", out)
            self.assertIn("records progress only", out)
            self.assertEqual(_invoke(["bundle-preflight", str(bundle), "--http-request-checks"])[0], 1)

    def test_refused_bundle_or_oversize_explanation_produces_no_partial_plan(self):
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "draft.s2w"
            args = ["bundle-explain", str(bundle), "--format", "text", "--execution-notes"]
            bundle.write_bytes(b"not a bundle")
            self.assertEqual(_invoke(args), (1, "", "workflow bundle verification failed\n"))
            bundles.create_workflow_bundle(json.loads((FIXTURES / "approval-flow.workflow.json").read_bytes()), bundle, overwrite=True)
            self.assertEqual(_invoke([*args, "--expected-bundle-sha256", "0"*64]),
                             (1, "", "workflow bundle does not match the reviewed archive SHA-256\n"))
            with patch("skill2workflow.explain.MAX_WORKFLOW_EXPLANATION_BYTES", 128):
                code, out, err = _invoke(args)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("128 bytes", err)
            with patch.object(bundles, "_read_bundle_bytes") as reader, self.assertRaises(SystemExit) as usage:
                _invoke(["bundle-explain", str(bundle), "--execution-notes"])
            self.assertEqual(usage.exception.code, 2)
            reader.assert_not_called()
