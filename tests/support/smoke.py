"""Run a repository smoke as a real process and check its public evidence."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.support.state import StateWorkspaceTestCase


def check_smoke_evidence(case, script, *arguments, timeout=None, required=(), private=()):
    result = subprocess.run(
        [sys.executable, "scripts/" + script, *arguments],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=timeout,
    )
    case.assertEqual(result.returncode, 0, result.stderr or result.stdout)
    evidence = json.loads(result.stdout)
    case.assertEqual(evidence["status"], "passed")
    checks = evidence["checks"]
    case.assertTrue(checks)
    for name in (*required, *checks):
        case.assertIs(checks[name], True, name)
    for value in private:
        case.assertNotIn(value.lower(), result.stdout.lower())
    return evidence


def check_workspace_smoke(case, script, timeout, *, required=(), private=(), evidence_file=None):
    with TemporaryDirectory() as temporary:
        workspace = Path(temporary) / "smoke"
        evidence = check_smoke_evidence(case, script, "--work-dir", str(workspace),
                                        timeout=timeout, required=required, private=private)
        if evidence_file:
            case.assertEqual(evidence, json.loads((workspace / evidence_file).read_text(encoding="utf-8")))
        return evidence


def assert_installed_receipts(case, check, complete, rejected, *, root, cli, cwd):
    """Feed captured drill stdout into the actual package qualification boundary."""
    arguments = tuple(map(Path, (root, cli, cwd)))
    with patch("scripts.package_smoke._run", return_value=json.dumps(complete)):
        case.assertTrue(check(*arguments))
    for report in rejected:
        with case.subTest(report=report), patch("scripts.package_smoke._run", return_value=json.dumps(report)):
            with case.assertRaisesRegex(RuntimeError, "qualification failed"):
                check(*arguments)


class ArtifactJourneyTests(StateWorkspaceTestCase):
    """Run the checkout journey and inspect the files named in its own receipt."""

    def run_journey(self, operation, directory, *, reset=True):
        return operation(repo_root=Path(__file__).resolve().parents[2], work_dir=self.root / directory, reset=reset)

    def artifact_documents(self, receipt, *documents, files=()):
        paths = receipt["artifacts"]
        for name in (*files, *documents):
            self.assertTrue(Path(paths[name]).is_file(), name)
        return {name: json.loads(Path(paths[name]).read_text(encoding="utf-8")) for name in documents}

    def assert_connector_run(self, receipt, workflow, connector, credential, input_keys):
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["workflow_id"], workflow)
        self.assertEqual(receipt["run_status"], "completed")
        builtins = ["manual", "http", "http_assert"]
        self.assertEqual(receipt["default_connector_ids"], builtins)
        self.assertEqual(receipt["connector_ids"], [*builtins, connector])
        self.assertEqual(receipt["connector_summary"]["credential_handles"], [credential])
        self.assertEqual(receipt["connector_summary"]["input_mapping_keys"], input_keys)
        self.assertEqual(receipt["snapshot_summary"]["run_status_counts"], {"completed": 1})
        self.assertEqual(receipt["snapshot_summary"]["connector_count"], 4)

    def assert_lark_dry_run(self, receipt, workflow, input_keys):
        self.assert_connector_run(receipt, workflow, "lark_task", "lark_bot_access_token", input_keys)
        summary = receipt["connector_summary"]
        self.assertEqual(summary["connector_id"], "lark_task")
        self.assertEqual(summary["operation"], "create_task")
        self.assertEqual(summary["mode"], "dry_run")
        for flag in ("task_title_present", "task_description_present", "assignee_present", "due_at_present"):
            self.assertTrue(summary[flag], flag)
