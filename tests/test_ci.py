"""Check the executable verification matrix and the release evidence boundary."""
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_bytes())


def commands(job):
    return "\n".join(step["run"] for step in job["steps"] if "run" in step)


def _report_then_exit(result, module, count, coverage_file):
    with result:
        result.send((count, 0, ""))
    raise SystemExit(int(module))


class ContinuousIntegrationContractTests(TestCase):
    def test_unit_shards_partition_the_same_modules_independently_of_discovery_order(self):
        from collections import Counter
        from scripts.test_suite import _ranked_modules, select_shard
        modules = Counter({"slow": 20, "small": 2, "low": 6, "medium": 12, "other": 6, "tiny": 1})
        reverse = Counter(dict(reversed(list(modules.items()))))
        left, right = [select_shard(modules, n, 2) for n in (1, 2)]
        self.assertFalse(set(left) & set(right))
        self.assertEqual(left + right, modules)
        self.assertEqual(select_shard(reverse, 1, 2), left)
        self.assertLessEqual(abs(sum(left.values()) - sum(right.values())), 2)

        # A high process cost changes scheduling, while reported counts remain exact.
        modules = Counter({"tests.test_interrupted_recovery": 13, "tests.test_production_drill_workspaces": 6,
                           "short": 20, "medium": 12, "tiny": 1})
        first, second = (select_shard(modules, i, 2) for i in (1, 2))
        self.assertFalse(first.keys() & second.keys())
        self.assertEqual(first + second, modules)
        self.assertNotEqual("tests.test_interrupted_recovery" in first, "tests.test_production_drill_workspaces" in first)
        self.assertEqual(_ranked_modules(modules)[:2],
                         ["tests.test_interrupted_recovery", "tests.test_production_drill_workspaces"])

    def test_coverage_preloads_the_library_only_for_a_covered_forkserver_run(self):
        from scripts import test_suite
        if test_suite.CONTEXT.get_start_method() != "forkserver":
            self.skipTest("requires forkserver preloading")
        with patch.object(test_suite, "discovered_modules", return_value={}), patch.object(test_suite, "print",
                create=True), patch.object(test_suite.CONTEXT, "set_forkserver_preload") as preload:
            for options in ([], ["--coverage-file", "unused"]):
                with self.subTest(covered=bool(options)), patch.object(test_suite.sys, "argv", ["test_suite.py", *options]):
                    self.assertEqual(test_suite.main(), 0)
                    self.assertEqual("coverage" in preload.call_args.args[0], bool(options))

    def test_forkserver_workers_read_each_exit_status_once(self):
        from scripts import test_suite
        if test_suite.CONTEXT.get_start_method() != "forkserver":
            self.skipTest("requires the forkserver status pipe")
        from multiprocessing import forkserver

        # forkserver sends the PID and later the exit status through the same fd.
        read = forkserver.read_signed
        first_fd = []
        joining, starting, consumed = Event(), Event(), Event()

        def observe(fd):
            if not first_fd:
                first_fd.append(fd)
            elif first_fd[0] == fd:
                if not joining.is_set():
                    joining.set()
                    self.assertTrue(starting.wait(10))
                    consumed.wait(.25)
                else:
                    value = read(fd)
                    consumed.set()
                    return value
            return read(fd)

        with patch.object(forkserver, "read_signed", observe), patch.object(test_suite, "_child", _report_then_exit), \
                ThreadPoolExecutor(max_workers=1) as thread:
            first = thread.submit(test_suite.isolated_module, "0", 1, None)
            self.assertTrue(joining.wait(10))
            starting.set()
            second = test_suite.isolated_module("9", 1, None)
            self.assertEqual(first.result(), (1, 0, ""))
            self.assertEqual(second, (0, 0, "9 exited with code 9"))

        spawn = test_suite.multiprocessing.get_context("spawn")
        with patch.object(test_suite, "_child", _report_then_exit):
            self.assertEqual(test_suite.isolated_module("0", 1, None, spawn), (1, 0, ""))
            self.assertEqual(test_suite.isolated_module("9", 1, None, spawn), (0, 0, "9 exited with code 9"))

        # A slow phase remains a diagnostic, and its original result stays readable.
        for phase in ("test result", "process exit"):
            with self.subTest(phase=phase):
                reader, writer = test_suite.CONTEXT.Pipe(duplex=False)
                with reader, writer, patch.object(test_suite, "_SLOW_MODULE_SECONDS", 0), \
                        patch.object(test_suite.faulthandler, "is_enabled", return_value=True), \
                        patch("builtins.print", side_effect=lambda *_, send=writer.send, **__: send("original")) as report:
                    test_suite._await_module(reader, "tests.example", 42, phase)
                    report.assert_called_once_with(
                        f"tests.example (pid 42) still waiting for {phase} after 0s",
                        file=test_suite.sys.stderr, flush=True,
                    )
                    self.assertEqual(reader.recv(), "original")
                    writer.send("already ready")
                    test_suite._await_module(reader, "tests.example", 42, phase)
                    self.assertEqual(report.call_count, 1)
                    self.assertEqual(reader.recv(), "already ready")

    def test_supported_interpreters_run_the_contracts_and_boundary_drills(self):
        from scripts.test_suite import discovered_modules, select_shard

        job = workflow("ci.yml")["jobs"]["test"]
        matrix = job["strategy"]["matrix"]
        self.assertEqual(matrix["python-version"], ["3.10", "3.12", "3.14"])
        self.assertFalse(job["strategy"]["fail-fast"])
        self.assertEqual({v["python-version"]: v["os"] for v in matrix["include"]}["3.10"], "ubuntu-24.04")
        self.assertEqual(job["runs-on"], "${{ matrix.os }}")
        steps = commands(job)
        self.assertEqual(matrix["shard"], [1, 2])
        self.assertEqual([(row["python-version"], row["shard"]) for row in matrix["include"] if "shard" in row],
                         [("3.10", 2), ("3.14", 3)])
        self.assertEqual([row for row in matrix["include"] if "start_method_arg" in row], [
            {"python-version": "3.10", "shard": 2, "os": "ubuntu-24.04", "start_method_arg": "--start-method=spawn"},
        ])
        self.assertIn('--shard ${{ matrix.shard }} 2 ${{ matrix.start_method_arg }}', steps)
        for name in ("test_suite.py", "--shard", "compileall -q src/skill2workflow", "--require-hashes",
                     "secret_hygiene.py", "observability_rules_smoke.py", "observability_dashboard_smoke.py"):
            self.assertIn(name, steps)
        for script in ("service_boundary_smoke.py", "security_boundary_smoke.py", "observability_smoke.py"):
            self.assertNotIn(script, steps)
        modules = discovered_modules()
        for total in (2, 3):
            shards = [select_shard(modules, index, total) for index in range(1, total + 1)]
            self.assertEqual(sum(map(len, shards)), len(modules))
            self.assertEqual(set().union(*shards), modules.keys())
        self.assertIn('--shard ${{ matrix.shard }} 3 --coverage-file "$COVERAGE_FILE"', steps)
        coverage = workflow("ci.yml")["jobs"]["branch-coverage"]
        self.assertEqual(coverage["needs"], "test")
        verification = commands(coverage)
        for index in range(1, 4):
            self.assertIn(f'shards/branch-coverage.{index}"', verification)
        self.assertIn("refactor_gates.py --coverage", verification)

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
        self.assertIn("npm run bundle:verify", commands(jobs["workspace-assets"]))
        self.assertNotIn("needs", jobs["workspace-assets"])
        for name in ("artifact-qualification", "installed-journeys"):
            self.assertEqual(jobs[name]["needs"], "reproducibility")
            downloaded = [step["with"]["name"] for step in jobs[name]["steps"] if "download-artifact" in step.get("uses", "")]
            self.assertEqual(downloaded, ["skill2workflow-wheelhouse-linux"])
        qualification = jobs["artifact-qualification"]
        self.assertEqual(qualification["strategy"]["matrix"]["checks"], ["runtime", "operator"])
        self.assertFalse(qualification["strategy"]["fail-fast"])
        runtime, operator, receipt = qualification["steps"][-3:]
        self.assertEqual(runtime["if"], "matrix.checks == 'runtime'")
        self.assertIn("--checks runtime", runtime["run"])
        self.assertEqual(operator["if"], "matrix.checks == 'operator'")
        self.assertIn("tests.e2e.test_installed_quickstart", operator["run"])
        self.assertEqual(operator["env"]["SKILL2WORKFLOW_QUICKSTART_CHECKS"], "operator")
        self.assertEqual(receipt["with"]["name"], "package-qualification-${{ matrix.checks }}")
        self.assertEqual(receipt["with"]["if-no-files-found"], "error")
        self.assertTrue(receipt["with"]["overwrite"])
        release_gate = jobs["artifact-gates"]
        self.assertEqual(release_gate["name"], "release artifact gates")
        self.assertEqual(release_gate["needs"], "artifact-qualification")
        self.assertEqual(release_gate["if"], "${{ always() }}")
        self.assertEqual(release_gate["steps"][0]["env"]["QUALIFICATION_RESULT"], "${{ needs.artifact-qualification.result }}")
        self.assertEqual(release_gate["steps"][0]["run"], 'test "$QUALIFICATION_RESULT" = success')
        self.assertEqual(release_gate["steps"][1]["with"]["pattern"], "package-qualification-*")
        self.assertIn("release_artifact_sha256", commands(release_gate))
        journeys = commands(jobs["installed-journeys"])
        for stage in ("--from-release", "npm run check:source", "tests/compat/installed.py enterprise", "editor_http_browser_smoke.py",
                      "tests/compat/installed.py browser", "secret_hygiene.py"):
            self.assertIn(stage, journeys)
        for script in ("draft_input_ui_smoke.py", "skill_compile_recovery_smoke.py"):
            self.assertNotIn(script, journeys)
        self.assertIn("--prepare-wheel", commands(jobs["reproducibility"]))
        self.assertIn("reproducible_build.py", commands(jobs["reproducibility"]))

    def test_builds_share_only_the_current_run_workspace_and_check_its_bytes(self):
        jobs = workflow("ci.yml")["jobs"]
        artifact = next(step for step in jobs["workspace-assets"]["steps"] if "upload-artifact" in step.get("uses", ""))
        self.assertEqual(artifact["with"]["name"], "workspace-${{ github.sha }}")
        self.assertEqual(set(artifact["with"]["path"].split()), {"web/assets/vendor.js", "web/assets/workspace.js"})
        for name in ("test", "integrations", "docker-service", "user-journey-gates",
                     "reproducibility", "installed-journeys", "artifact-qualification"):
            self.assertIn("./.github/actions/checkout-workspace", [step.get("uses") for step in jobs[name]["steps"]])
            dependency = "reproducibility" if name in ("installed-journeys", "artifact-qualification") else "workspace-assets"
            self.assertEqual(jobs[name]["needs"], dependency)
        action = yaml.safe_load((ROOT / ".github/actions/checkout-workspace/action.yml").read_text())
        download, check = action["runs"]["steps"]
        self.assertEqual(download["with"]["name"], artifact["with"]["name"])
        self.assertEqual(check["run"], "python3 scripts/workspace_assets.py --check")

    def test_release_uses_the_supported_floor_and_reports_only_summary_evidence(self):
        config = workflow("release-preflight.yml")
        patterns = config[True]["pull_request"]["paths"]  # PyYAML's safe loader reads the YAML 1.1 key 'on' as true.
        for name in ("docs/api-reference.md", "scripts/production_baseline_smoke.py", "tests/test_production_baseline_smoke.py",
                     "src/skill2workflow/service_routes/runs.py", "src/skill2workflow/engine/jobs.py"):
            self.assertTrue(any(fnmatchcase(name, pattern) for pattern in patterns), name)
        job = config["jobs"]["dry-run"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertIn("3.10", [step.get("with", {}).get("python-version") for step in job["steps"]])
        self.assertIn("requirements-dev.txt", commands(job))
        self.assertIn("--production-baseline-work-dir", commands(job))
        summary = next(step for step in job["steps"] if "GITHUB_STEP_SUMMARY" in step.get("run", ""))
        self.assertEqual(summary["if"], "${{ always() }}")
        self.assertIn("production-baseline-evidence.json", summary["run"])
        self.assertNotRegex(summary["run"], r"failures\.log|unit-test-diagnostics")
