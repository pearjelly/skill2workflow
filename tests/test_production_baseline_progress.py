import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from scripts import production_baseline_smoke as baseline


class BaselineProgressTests(TestCase):
    def workspace(self):
        temporary = TemporaryDirectory(prefix="private-progress-path-canary-")
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name) / "baseline"

    def test_default_remains_quiet_and_keeps_the_existing_evidence_contract(self):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            report = baseline.run_baseline(self.workspace(), command_runner=lambda *args: 0)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(set(report), {"schema_version", "status", "check_count", "passed_count", "checks"})
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["check_count"], 19)

    def test_progress_has_only_fixed_names_and_started_then_completed_states(self):
        progress, root = io.StringIO(), self.workspace()
        report = baseline.run_baseline(root, command_runner=lambda *args: 0, progress_stream=progress)
        expected = []
        for index, check in enumerate(report["checks"], 1):
            expected.extend([f"[{index}/19] {check['name']}: started", f"[{index}/19] {check['name']}: passed"])
        self.assertEqual(progress.getvalue().splitlines(), expected)
        self.assertNotIn(str(root), progress.getvalue())
        self.assertEqual(json.loads((root / "production-baseline-evidence.json").read_text()), report)

    def test_failure_timeout_and_runner_error_are_not_reported_as_success_or_raw_logs(self):
        progress = io.StringIO()
        outcomes = [7, (124, True), ValueError("private-runner-error-canary")] + [0] * 16

        def runner(*args):
            result = outcomes.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        report = baseline.run_baseline(self.workspace(), command_runner=runner, progress_stream=progress)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["passed_count"], 16)
        for index, check in enumerate(report["checks"][:3], 1):
            self.assertIn(f"[{index}/19] {check['name']}: failed\n", progress.getvalue())
        self.assertNotIn("private-runner-error-canary", progress.getvalue())
        self.assertNotIn("private-progress-path-canary", progress.getvalue())

    def test_exhausted_budget_reports_skips_without_started_lines_or_child_launches(self):
        progress, runner = io.StringIO(), Mock()
        with patch.object(baseline.time, "monotonic", side_effect=[0] + [600] * 19):
            report = baseline.run_baseline(self.workspace(), command_runner=runner, progress_stream=progress)
        runner.assert_not_called()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["passed_count"], 0)
        self.assertEqual(len(progress.getvalue().splitlines()), 19)
        self.assertTrue(all(line.endswith(": skipped") for line in progress.getvalue().splitlines()))

    def test_progress_output_cannot_restart_or_extend_the_suite_budget(self):
        now = [0]

        class SlowProgress(io.StringIO):
            def write(self, value):
                if value.endswith(": started\n"):
                    now[0] = 600.1
                return super().write(value)

        progress = SlowProgress()
        with patch.object(baseline.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(baseline, "_process_group_available", return_value=True), \
             patch.object(baseline.subprocess, "Popen") as launch:
            report = baseline.run_baseline(self.workspace(), progress_stream=progress)
        launch.assert_not_called()
        self.assertEqual(report["status"], "failed")
        self.assertTrue(report["checks"][0]["timed_out"])
        self.assertTrue(all(item["status"] == "skipped" for item in report["checks"][1:]))
        self.assertIn("[1/19] unit_tests: failed\n", progress.getvalue())

    def test_unconfirmed_cleanup_stops_progress_and_preserves_artifacts_without_a_verdict(self):
        root, progress = self.workspace(), io.StringIO()
        child = root / "package"

        def runner(*args):
            child.mkdir()
            (child / "retained.txt").write_text("private-child-canary")
            raise baseline._ProcessCleanupError()

        with patch.object(baseline, "_suite", return_value=[("package_smoke", ["private-command-canary"], child)]), \
             patch.object(baseline, "_remove_owned_path") as cleanup, \
             self.assertRaises(baseline._ProcessCleanupError):
            baseline.run_baseline(root, command_runner=runner, progress_stream=progress)
        cleanup.assert_not_called()
        self.assertEqual(progress.getvalue(), "[1/1] package_smoke: started\n[1/1] package_smoke: cleanup_unconfirmed\n")
        self.assertTrue((child / "retained.txt").exists())
        self.assertFalse((root / "production-baseline-evidence.json").exists())

    def test_broken_or_closed_progress_stream_cannot_change_the_check_verdict(self):
        class BrokenStream:
            def __init__(self, phase):
                self.phase = phase

            def write(self, value):
                if self.phase == "write":
                    raise BrokenPipeError("private-stream-canary")

            def flush(self):
                raise RuntimeError("private-stream-canary")

        closed = io.StringIO()
        closed.close()
        for stream in (closed, BrokenStream("write"), BrokenStream("flush")):
            with self.subTest(stream=type(stream).__name__):
                report = baseline.run_baseline(self.workspace(), command_runner=lambda *args: 0, progress_stream=stream)
                self.assertEqual(report["status"], "passed")
                self.assertEqual(report["passed_count"], 19)

    def test_cli_progress_is_opt_in_stderr_only_and_does_not_change_json(self):
        real_run = baseline.run_baseline
        for outcome in (0, 7):
            reports = []
            for enabled in (False, True):
                output, errors = io.StringIO(), io.StringIO()
                arguments = ["--work-dir", str(self.workspace())] + (["--progress"] if enabled else [])
                with patch.object(baseline, "run_baseline", side_effect=lambda root, *, outcome=outcome, **options:
                                  real_run(root, command_runner=lambda *args: outcome, **options)), \
                     contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(baseline.main(arguments), 0 if outcome == 0 else 1)
                reports.append(json.loads(output.getvalue()))
                self.assertEqual(len(errors.getvalue().splitlines()), 38 if enabled else 0)
            self.assertEqual(reports[0], reports[1])

    @skipUnless(os.name == "posix", "production baseline process supervision is POSIX-only")
    def test_cli_closed_progress_pipe_preserves_real_success_and_failure_exit_codes(self):
        code = ("from scripts import production_baseline_smoke as b\nimport sys\n"
                "b._suite=lambda root:[('py_compile',[sys.executable,'-c',"
                "'raise SystemExit('+sys.argv[2]+')'],None)]\n"
                "raise SystemExit(b.main(['--work-dir',sys.argv[1],'--progress']))")
        for outcome in (0, 7):
            with self.subTest(outcome=outcome):
                reader, writer = os.pipe()
                os.close(reader)
                try:
                    result = subprocess.run(
                        [sys.executable, "-c", code, str(self.workspace()), str(outcome)],
                        cwd=str(baseline.ROOT), stdout=subprocess.PIPE, stderr=writer,
                        text=True, timeout=10,
                    )
                finally:
                    os.close(writer)
                self.assertEqual(result.returncode, 0 if outcome == 0 else 1)
                self.assertEqual(json.loads(result.stdout)["status"], "passed" if outcome == 0 else "failed")

    def test_descriptor_progress_handles_partial_and_zero_writes_without_text_buffering(self):
        stream = Mock()
        stream.fileno.return_value = 12345
        message = b"[1/19] unit_tests: started\n"
        with patch.object(baseline.os, "write", side_effect=[5, len(message) - 5]) as write:
            baseline._write_progress(stream, 1, 19, "unit_tests", "started")
        self.assertEqual([call.args for call in write.call_args_list], [(12345, message), (12345, message[5:])])
        stream.write.assert_not_called()
        stream.flush.assert_not_called()
        with patch.object(baseline.os, "write", return_value=0) as write:
            baseline._write_progress(stream, 1, 19, "unit_tests", "started")
        write.assert_called_once()

    @skipUnless(os.name == "posix", "production baseline process supervision is POSIX-only")
    def test_real_child_output_is_not_forwarded_to_progress(self):
        progress, output, errors = io.StringIO(), io.StringIO(), io.StringIO()
        suite = [("service_boundary_smoke", [sys.executable, "-c", "print('private-child-output-canary')"], None)]
        with patch.object(baseline, "_suite", return_value=suite), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            report = baseline.run_baseline(self.workspace(), progress_stream=progress)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(output.getvalue() + errors.getvalue(), "")
        self.assertEqual(progress.getvalue(), "[1/1] service_boundary_smoke: started\n[1/1] service_boundary_smoke: passed\n")
