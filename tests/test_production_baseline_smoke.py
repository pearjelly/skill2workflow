import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.skill2workflow_testing._smoke_workspace import WORKSPACE_LOCK_NAME
from scripts.production_baseline_smoke import (
    EVIDENCE_SCHEMA_VERSION,
    WORK_DIR_MARKER,
    WORK_DIR_MARKER_VALUE,
    _normalize_result,
    _suite,
    run_baseline,
)


class ProductionBaselineSmokeTests(TestCase):
    def test_parallel_release_runs_units_alongside_the_ordered_smokes(self):
        from threading import Event
        with TemporaryDirectory() as temp:
            work = Path(temp).resolve() / "baseline"
            suite = _suite(work)
            names = {tuple(command): name for name, command, _ in suite}
            smoke_started = Event()
            unit_started = Event()
            smokes = []
            def runner(command, cwd):
                name = names[tuple(command)]
                if name == "unit_tests":
                    unit_started.set()
                    return 0 if smoke_started.wait(3) else 1
                smokes.append(name)
                smoke_started.set()
                return 0 if unit_started.wait(3) else 1
            report = run_baseline(work, command_runner=runner, parallel=True)
            self.assertEqual(report["status"], "passed")
            self.assertEqual(smokes, [name for name, _, _ in suite[1:]])
            self.assertEqual([row["name"] for row in report["checks"]], [name for name, _, _ in suite])

    def test_private_unit_diagnostics_are_opt_in_and_documented_without_redaction_claim(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / 'docs/production-baseline-evidence.md').read_text(encoding='utf-8')
        contributing = (root / 'CONTRIBUTING.md').read_text(encoding='utf-8')
        issue = (root / '.github/ISSUE_TEMPLATE/bug_report.yml').read_text(encoding='utf-8')
        for phrase in ('--unit-test-diagnostics', 'failures.log', 'summary.json',
                       '1 MiB', '0600', '0700', 'not redacted', 'fresh',
                       '240', '600', 'capture_error'):
            self.assertIn(phrase, guide)
        self.assertIn('--unit-test-diagnostics', contributing)
        self.assertIn('--unit-test-diagnostics', issue)

    def test_suite_is_fixed_bounded_and_uses_redacted_check_names(self):
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary) / "baseline"
            checks = _suite(work_dir)

        names = [name for name, _command, _child in checks]
        self.assertEqual(len(names), 19)
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("service_soak_smoke", names)
        self.assertIn("reproducible_build", names)
        for _name, command, _child in checks:
            self.assertNotIn("AUTH_TOKEN", " ".join(command))
            self.assertNotIn("secret-value", " ".join(command))

    def test_run_baseline_writes_only_public_summary_and_cleans_children(self):
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary) / "baseline"

            def runner(command, cwd):
                return 0, False

            evidence = run_baseline(work_dir, command_runner=runner)
            self.assertEqual(evidence["schema_version"], EVIDENCE_SCHEMA_VERSION)
            self.assertEqual(evidence["status"], "passed")
            self.assertEqual(evidence["check_count"], 19)
            self.assertEqual(evidence["passed_count"], 19)
            self.assertEqual(
                set(path.name for path in work_dir.iterdir()),
                {WORK_DIR_MARKER, WORKSPACE_LOCK_NAME, "production-baseline-evidence.json"},
            )
            serialized = json.dumps(evidence, ensure_ascii=False)
            self.assertNotIn(str(work_dir), serialized)
            self.assertEqual(
                json.loads((work_dir / "production-baseline-evidence.json").read_text()),
                evidence,
            )
            self.assertEqual((work_dir / "production-baseline-evidence.json").stat().st_mode & 0o777, 0o644)

    def test_failed_and_timed_out_checks_are_explicit_without_raw_output(self):
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary) / "baseline"
            calls = []

            def runner(command, cwd):
                calls.append(command)
                return (124, True) if len(calls) == 1 else (1, False)

            evidence = run_baseline(work_dir, command_runner=runner)
            self.assertEqual(evidence["status"], "failed")
            self.assertEqual(evidence["checks"][0]["timed_out"], True)
            self.assertEqual(evidence["checks"][0]["exit_code"], 124)
            self.assertEqual(evidence["checks"][0]["name"], "unit_tests")
            self.assertNotIn("stdout", json.dumps(evidence))

    def test_existing_work_dir_requires_marker(self):
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary) / "existing"
            work_dir.mkdir()
            artifact = work_dir / 'unrelated-data'
            artifact.write_text('keep', encoding='utf-8')
            with self.assertRaises(ValueError):
                run_baseline(work_dir, command_runner=lambda *args: self.fail('unmarked directory admitted'))
            self.assertEqual(artifact.read_text(), 'keep')
            self.assertFalse((work_dir / WORKSPACE_LOCK_NAME).exists())
            (work_dir / WORK_DIR_MARKER).write_text(WORK_DIR_MARKER_VALUE, encoding="utf-8")
            self.assertEqual(run_baseline(work_dir, command_runner=lambda *args: 0)['passed_count'], 19)
            self.assertFalse(artifact.exists())

    def test_fresh_only_refuses_to_reset_even_a_marked_evidence_directory(self):
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary) / 'baseline'
            first = run_baseline(work_dir, command_runner=lambda *args: 7, require_new_work_dir=True)
            self.assertEqual(first['status'], 'failed')
            evidence_file = work_dir / 'production-baseline-evidence.json'
            before = evidence_file.read_bytes()
            with self.assertRaisesRegex(ValueError, 'already exists'):
                run_baseline(work_dir, command_runner=lambda *args: self.fail('existing evidence reused'),
                             require_new_work_dir=True)
            self.assertEqual(evidence_file.read_bytes(), before)

    def test_normalize_result_rejects_ambiguous_runner_values(self):
        self.assertEqual(_normalize_result(0), (0, False))
        self.assertEqual(_normalize_result((124, True)), (124, True))
        with self.assertRaises(ValueError):
            _normalize_result("passed")
