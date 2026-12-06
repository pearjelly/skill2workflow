import re

import yaml
from pathlib import Path
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
USE_PATTERN = re.compile(
    r"^\s*-\s+uses:\s+([^@\s]+)@([^\s#]+)\s+#\s+(v\d+\.\d+\.\d+)\s*$",
    re.MULTILINE,
)


class SupplyChainContractTests(TestCase):
    def _workflows(self):
        return sorted(WORKFLOW_DIR.glob("*.yml"))

    def test_third_party_actions_are_pinned_to_reviewable_commits(self):
        local_action = "./.github/actions/checkout-workspace"
        manifest = ROOT / local_action / "action.yml"
        self.assertFalse(manifest.is_symlink() or manifest.parent.is_symlink())
        for path in [*self._workflows(), manifest]:
            workflow = path.read_text(encoding="utf-8")
            document = yaml.safe_load(workflow)
            if path == manifest:
                self.assertEqual(document["runs"]["using"], "composite")
                steps = document["runs"]["steps"]
            else:
                jobs = document["jobs"].values()
                steps = [*jobs, *(step for job in jobs for step in job.get("steps", []))]
            uses = [step["uses"] for step in steps if "uses" in step]
            self.assertTrue(uses, path)
            matches = USE_PATTERN.findall(workflow)
            expected = [f"{action}@{revision}" for action, revision, _ in matches]
            if path != manifest:
                expected.extend(value for value in uses if value == local_action)
            self.assertCountEqual(uses, expected, path)
            for action, revision, version in matches:
                self.assertRegex(action, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
                self.assertRegex(revision, r"^[0-9a-f]{40}$")
                self.assertRegex(version, r"^v\d+\.\d+\.\d+$")

    def test_workflows_use_read_only_permissions_and_bounded_jobs(self):
        for path in self._workflows():
            workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(workflow["permissions"], {"contents": "read"}, path)
            self.assertTrue(workflow["jobs"], path)
            for job in workflow["jobs"].values():
                self.assertIn("runs-on", job)
                self.assertIn(job["timeout-minutes"], range(1, 31), path)

    def test_checkout_does_not_persist_repository_credentials(self):
        for path in self._workflows():
            workflow = path.read_text(encoding="utf-8")
            checkout_steps = workflow.count("uses: actions/checkout@")

            self.assertGreater(checkout_steps, 0, path)
            self.assertEqual(
                workflow.count("          persist-credentials: false"),
                checkout_steps,
                path,
            )

    def test_dependabot_tracks_github_actions_updates(self):
        config = (ROOT / ".github" / "dependabot.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("version: 2", config)
        self.assertIn('package-ecosystem: "github-actions"', config)
        self.assertIn('directory: "/"', config)
        self.assertIn('interval: "weekly"', config)
        self.assertIn("open-pull-requests-limit: 5", config)
        self.assertIn('package-ecosystem: "pip"', config)
