"""Check the executable verification matrix and the release evidence boundary."""
from fnmatch import fnmatchcase
from pathlib import Path
from unittest import TestCase

import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_bytes())


def commands(job):
    return "\n".join(step["run"] for step in job["steps"] if "run" in step)


class ContinuousIntegrationContractTests(TestCase):
    def test_unit_shards_partition_the_same_modules_independently_of_discovery_order(self):
        from collections import Counter
        from scripts.test_suite import select_shard
        modules = Counter({"slow": 20, "small": 2, "low": 6, "medium": 12, "other": 6, "tiny": 1})
        reverse = Counter(dict(reversed(list(modules.items()))))
        left, right = [select_shard(modules, n, 2) for n in (1, 2)]
        self.assertFalse(set(left) & set(right))
        self.assertEqual(left + right, modules)
        self.assertEqual(select_shard(reverse, 1, 2), left)
        self.assertLessEqual(abs(sum(left.values()) - sum(right.values())), 2)

    def test_supported_interpreters_run_the_contracts_and_boundary_drills(self):
        job = workflow("ci.yml")["jobs"]["test"]
        matrix = job["strategy"]["matrix"]
        self.assertEqual(matrix["python-version"], ["3.10", "3.12", "3.14"])
        self.assertFalse(job["strategy"]["fail-fast"])
        self.assertEqual({v["python-version"]: v["os"] for v in matrix["include"]}["3.10"], "ubuntu-24.04")
        self.assertEqual(job["runs-on"], "${{ matrix.os }}")
        steps = commands(job)
        self.assertEqual(matrix["shard"], [1, 2])
        for name in ("test_suite.py", "--shard", "compileall -q src/skill2workflow", "--require-hashes",
                     "secret_hygiene.py", "security_boundary_smoke.py",
                     "service_boundary_smoke.py", "observability_smoke.py"):
            self.assertIn(name, steps)
        coverage = workflow("ci.yml")["jobs"]["branch-coverage"]
        self.assertEqual(coverage["needs"], "test")
        self.assertIn("refactor_gates.py --coverage", commands(coverage))

    def test_deployment_and_installed_qualification(self):
        jobs = workflow("ci.yml")["jobs"]
        for job, required in {
            "operational-gates": ("backup_restore", "state_upgrade", "retention", "cancellation", "interrupted_recovery",
                                  "schedule", "recurring_scheduler", "service_doctor", "service_soak"),
            "user-journey-gates": ("pilot_playbook", "pilot_scenario_pack", "external_connector", "authoring_delivery"),
        }.items():
            for scenario in required:
                self.assertIn(f"scripts/{scenario}_smoke.py", commands(jobs[job]))
        self.assertIn("--systemd-analyze-verify", commands(jobs["systemd-verify"]))
        self.assertIn("postgres", jobs["integrations"]["services"])
        self.assertIn("npm run verify", commands(jobs["workspace-assets"]))
        self.assertNotIn("needs", jobs["workspace-assets"])
        for name in ("artifact-gates", "installed-journeys"):
            self.assertEqual(jobs[name]["needs"], "reproducibility")
            downloaded = [step["with"]["name"] for step in jobs[name]["steps"] if "download-artifact" in step.get("uses", "")]
            self.assertEqual(downloaded, ["skill2workflow-wheelhouse-linux"])
        self.assertIn("tests.e2e.test_installed_quickstart", commands(jobs["artifact-gates"]))
        journeys = commands(jobs["installed-journeys"])
        for stage in ("--from-release", "tests/compat/installed.py enterprise", "editor_http_browser_smoke.py",
                      "tests/compat/installed.py browser", "secret_hygiene.py"):
            self.assertIn(stage, journeys)
        self.assertIn("--prepare-wheel", commands(jobs["reproducibility"]))
        self.assertIn("reproducible_build.py", commands(jobs["reproducibility"]))
        self.assertNotIn("needs", jobs["reproducibility"])

    def test_release_uses_the_supported_floor_and_reports_only_summary_evidence(self):
        config = workflow("release-preflight.yml")
        patterns = config[True]["pull_request"]["paths"]  # PyYAML's safe loader reads the YAML 1.1 key 'on' as true.
        for name in ("docs/api-reference.md", "scripts/production_baseline_smoke.py", "tests/test_production_baseline_smoke.py",
                     "src/skill2workflow/service_routes/runs.py", "src/skill2workflow/engine/jobs.py"):
            self.assertTrue(any(fnmatchcase(name, pattern) for pattern in patterns), name)
        job = config["jobs"]["dry-run"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertIn("3.10", [step.get("with", {}).get("python-version") for step in job["steps"]])
        self.assertIn("--production-baseline-work-dir", commands(job))
        summary = next(step for step in job["steps"] if "GITHUB_STEP_SUMMARY" in step.get("run", ""))
        self.assertEqual(summary["if"], "${{ always() }}")
        self.assertIn("production-baseline-evidence.json", summary["run"])
        self.assertNotRegex(summary["run"], r"failures\.log|unit-test-diagnostics")
