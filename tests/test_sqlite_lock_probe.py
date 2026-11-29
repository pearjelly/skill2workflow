import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import sqlite_lock_probe


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sqlite_lock_probe.py"


class SQLiteLockProbeTests(TestCase):
    def test_wal_profile_reports_cold_and_live_read_only_checks_independently(self):
        schema = json.loads((ROOT / 'schemas/sqlite-wal-read-probe-0.1.0.schema.json').read_text(encoding='utf-8'))
        for entry in ([sys.executable, '-m', 'skill2workflow.cli', 'sqlite-lock-probe'],
                      [sys.executable, str(SCRIPT)]):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory(prefix='wal-private-parent-') as temporary:
                parent = Path(temporary)
                marker = parent / 'keep'
                marker.write_text('untouched', encoding='utf-8')
                result = subprocess.run([*entry, '--wal-read', '--temp-dir', str(parent)], cwd=ROOT,
                                        capture_output=True, text=True, timeout=25)
                self.assertEqual(result.stderr, '')
                report = json.loads(result.stdout)
                self.assertEqual(report['schema_version'], 'skill2workflow-sqlite-wal-read-probe-0.1.0')
                self.assertEqual(set(report), set(schema['required']))
                self.assertIn(report['cold_read']['status'], {'passed', 'failed'})
                self.assertIs(type(report['cold_read']['wal_present_before']), bool)
                self.assertIs(type(report['cold_read']['shm_present_before']), bool)
                self.assertEqual(report['live_snapshot'], {'status': 'passed', 'snapshot_stable': True,
                                                          'fresh_read_sees_commit': True, 'integrity': 'ok', 'failure': None})
                self.assertEqual(result.returncode, 0 if report['cold_read']['status'] == 'passed' else 1)
                self.assertIsNone(report['failure'])
                self.assertNotIn(str(parent), result.stdout)
                self.assertEqual(list(parent.iterdir()), [marker])
                self.assertEqual(marker.read_text(encoding='utf-8'), 'untouched')

    def test_wal_writer_is_reaped_when_the_reader_fails_before_commit(self):
        import multiprocessing

        before = {child.pid for child in multiprocessing.active_children()}
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / 'fixture.sqlite3'
            connection = sqlite3.connect(database)
            try:
                connection.execute('create table counter (value integer)')
            finally:
                connection.close()
            with self.assertRaisesRegex(ValueError, 'reader stopped'):
                with sqlite_lock_probe._wal_writer(database, sqlite_lock_probe._set_wal_counter):
                    raise ValueError('reader stopped')
        self.assertEqual({child.pid for child in multiprocessing.active_children()}, before)

    def test_wal_cold_failure_does_not_suppress_live_snapshot_or_print_raw_error(self):
        with patch.object(sqlite_lock_probe, '_read_cold_wal', side_effect=sqlite3.OperationalError('private WAL diagnostic')):
            report = sqlite_lock_probe.probe_wal_read()
        self.assertEqual(report['outcome'], 'error_observed')
        self.assertEqual(report['cold_read']['status'], 'failed')
        self.assertEqual(report['cold_read']['failure']['operation'], 'cold_read')
        self.assertEqual(report['live_snapshot']['status'], 'passed')
        self.assertNotIn('private WAL diagnostic', json.dumps(report))

    def test_wal_setup_refusal_and_incompatible_iterations_are_bounded(self):
        with tempfile.TemporaryDirectory(prefix='wal-private-parent-') as temporary:
            report = sqlite_lock_probe.probe_wal_read(temp_dir=Path(temporary) / 'absent')
        self.assertEqual(report['outcome'], 'probe_unavailable')
        self.assertEqual(report['failure']['operation'], 'setup')
        self.assertEqual(report['cold_read']['status'], 'not_checked')
        self.assertEqual(report['live_snapshot']['status'], 'not_checked')
        self.assertNotIn('wal-private-parent-', json.dumps(report))
        for entry in ([sys.executable, '-m', 'skill2workflow.cli', 'sqlite-lock-probe'],
                      [sys.executable, str(SCRIPT)]):
            refused = subprocess.run([*entry, '--wal-read', '--iterations', '3'], cwd=ROOT,
                                     capture_output=True, text=True, timeout=10)
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))
            self.assertIn('--iterations cannot be used with --wal-read', refused.stderr)

    def test_installed_cli_exit_code_tracks_each_probe_outcome(self):
        from skill2workflow import cli
        for outcome, expected in (("no_failure_observed", 0), ("error_observed", 1), ("probe_unavailable", 1)):
            report = {"outcome": outcome}
            output = StringIO()
            with self.subTest(outcome=outcome), patch.object(cli, "probe_sqlite_locks", return_value=report) as probe:
                with redirect_stdout(output):
                    status = cli.main(["sqlite-lock-probe", "--iterations", "3", "--temp-dir", "/tmp"])
                self.assertEqual(status, expected)
                self.assertEqual(json.loads(output.getvalue()), report)
                probe.assert_called_once_with(3, temp_dir=Path("/tmp"))

    def test_installed_style_cli_runs_probe_and_preserves_directory_privacy(self):
        with tempfile.TemporaryDirectory(prefix="private-parent-canary-") as parent:
            marker = Path(parent) / "existing-state"
            marker.write_text("untouched", encoding="utf-8")
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
            result = subprocess.run([sys.executable, "-m", "skill2workflow.cli", "sqlite-lock-probe",
                                     "--iterations", "3", "--temp-dir", parent],
                                    cwd=parent, env=env, capture_output=True, text=True, timeout=20)
            report = json.loads(result.stdout)
            self.assertEqual(report["schema_version"], "skill2workflow-sqlite-lock-probe-0.1.0")
            self.assertIn(report["outcome"], {"no_failure_observed", "error_observed"})
            self.assertEqual(result.returncode, 0 if report["outcome"] == "no_failure_observed" else 1)
            self.assertEqual(list(Path(parent).iterdir()), [marker])
            self.assertEqual(marker.read_text(encoding="utf-8"), "untouched")
            self.assertNotIn(parent, result.stdout + result.stderr)
            self.assertEqual(result.stderr, "")

    def test_installed_style_cli_rejects_invalid_limits_and_redacts_missing_parent(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        for value in ("0", "10001", "not-a-number"):
            result = subprocess.run([sys.executable, "-m", "skill2workflow.cli", "sqlite-lock-probe",
                                     "--iterations", value], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
        with tempfile.TemporaryDirectory(prefix="private-parent-canary-") as parent:
            missing = str(Path(parent) / "missing")
            result = subprocess.run([sys.executable, "-m", "skill2workflow.cli", "sqlite-lock-probe",
                                     "--iterations", "3", "--temp-dir", missing], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["outcome"], "probe_unavailable")
            self.assertNotIn(parent, result.stdout + result.stderr)
            self.assertFalse(Path(missing).exists())

    def test_fixed_failure_indicators_prefer_codes_and_never_echo_messages(self):
        cases = [
            ("disk I/O error", None, "sqlite_io_error", "standard_message"),
            ("database is locked", None, "sqlite_lock_contention", "standard_message"),
            ("database table is locked", None, "sqlite_lock_contention", "standard_message"),
            ("private-error-canary", None, "other_or_unknown", "unavailable"),
            ("private-error-canary", 3850, "sqlite_io_error", "error_code"),
            ("disk I/O error", 5, "sqlite_lock_contention", "error_code"),
            ("private-error-canary", 19, "other_or_unknown", "error_code"),
        ]
        for message, code, indicator, evidence in cases:
            with self.subTest(message=message, code=code):
                error = sqlite3.OperationalError(message)
                if code is not None:
                    error.sqlite_errorcode = code
                result = sqlite_lock_probe._failure("write", error)
                self.assertEqual(result["indicator"], indicator)
                self.assertEqual(result["indicator_source"], evidence)
                self.assertNotIn("private-error-canary", json.dumps(result))

    def test_non_sqlite_and_unprintable_errors_are_not_interpreted_as_sqlite_codes(self):
        class Unprintable(sqlite3.OperationalError):
            def __str__(self):
                raise RuntimeError("private-canary")

        for error in (OSError("disk I/O error"), Unprintable()):
            with self.subTest(error=type(error).__name__):
                result = sqlite_lock_probe._failure("read", error)
                self.assertEqual(result["indicator"], "other_or_unknown")
                self.assertEqual(result["indicator_source"], "unavailable")
                self.assertNotIn("private-canary", json.dumps(result))

    def test_invalid_iteration_limits_are_rejected_without_starting_threads(self):
        for value in (0, -1, 10001, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sqlite_lock_probe.probe(value)

    def test_reader_uses_sqlite_read_only_mode_and_reports_bounded_counts(self):
        real_connect = sqlite3.connect
        calls = []

        def observe(database, *args, **kwargs):
            if kwargs.get("uri"):
                calls.append((str(database).endswith("?mode=ro"), kwargs.get("uri")))
            return real_connect(database, *args, **kwargs)

        with patch.object(sqlite_lock_probe.sqlite3, "connect", side_effect=observe):
            report = sqlite_lock_probe.probe(3)
        self.assertTrue(calls)
        self.assertTrue(all(readonly and uri for readonly, uri in calls))
        self.assertIn(report["outcome"], {"no_failure_observed", "error_observed"})
        self.assertLessEqual(report["reads_completed"], 6)
        self.assertLessEqual(report["writes_completed"], 6)
        if report["outcome"] == "no_failure_observed":
            self.assertEqual((report["reads_completed"], report["writes_completed"]), (6, 6))
            self.assertEqual(report["integrity"], "ok")
            self.assertTrue(report["committed_writes_match"])
        else:
            self.assertIsNotNone(report["failure"])
        self.assertNotIn("s2w-sqlite-lock-probe-temp-", json.dumps(report))

    def test_failure_is_reported_without_exception_text_or_temporary_path(self):
        real_connect = sqlite3.connect

        def reject_readonly(database, *args, **kwargs):
            if kwargs.get("uri"):
                raise sqlite3.OperationalError("private-error-canary")
            return real_connect(database, *args, **kwargs)

        with patch.object(sqlite_lock_probe.sqlite3, "connect", side_effect=reject_readonly):
            report = sqlite_lock_probe.probe(3)
        self.assertEqual(report["outcome"], "error_observed")
        self.assertEqual(report["failure"]["operation"], "read")
        self.assertEqual(report["failure"]["category"], "sqlite_operational_error")
        self.assertNotIn("private-error-canary", json.dumps(report))
        self.assertNotIn("s2w-sqlite-lock-probe-temp-", json.dumps(report))

    def test_setup_failure_is_reported_without_internal_exception_text(self):
        with patch.object(sqlite_lock_probe.tempfile, "TemporaryDirectory",
                          side_effect=OSError("private-directory-canary")):
            report = sqlite_lock_probe.probe(3)
        self.assertEqual(report["outcome"], "probe_unavailable")
        self.assertEqual(report["failure"]["operation"], "setup")
        self.assertEqual(report["failure"]["category"], "os_error")
        self.assertNotIn("private-directory-canary", json.dumps(report))

    def test_custom_directory_contains_only_a_cleaned_up_synthetic_database(self):
        with tempfile.TemporaryDirectory(prefix="private-parent-canary-") as parent:
            marker = Path(parent) / "existing-state"
            marker.write_text("untouched", encoding="utf-8")
            real_connect = sqlite3.connect
            paths = []

            def observe(database, *args, **kwargs):
                paths.append(str(database))
                return real_connect(database, *args, **kwargs)

            with patch.object(sqlite_lock_probe.sqlite3, "connect", side_effect=observe):
                report = sqlite_lock_probe.probe(3, temp_dir=parent)
            self.assertTrue(paths)
            self.assertTrue(all(parent in path for path in paths))
            self.assertEqual(list(Path(parent).iterdir()), [marker])
            self.assertEqual(marker.read_text(encoding="utf-8"), "untouched")
            self.assertNotIn(parent, json.dumps(report))
            self.assertIn(report["outcome"], {"no_failure_observed", "error_observed"})

    def test_cli_missing_custom_directory_is_redacted_and_unavailable(self):
        with tempfile.TemporaryDirectory(prefix="private-parent-canary-") as parent:
            missing = str(Path(parent) / "missing")
            result = subprocess.run([sys.executable, str(SCRIPT), "--iterations", "3",
                                     "--temp-dir", missing], cwd=ROOT,
                                    capture_output=True, text=True, timeout=20)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(report["outcome"], "probe_unavailable")
            self.assertEqual(report["failure"]["operation"], "setup")
            self.assertNotIn(parent, result.stdout + result.stderr)
            self.assertFalse(Path(missing).exists())

    def test_cli_custom_directory_is_cleaned_and_not_reported(self):
        with tempfile.TemporaryDirectory(prefix="private-parent-canary-") as parent:
            result = subprocess.run([sys.executable, str(SCRIPT), "--iterations", "3",
                                     "--temp-dir", parent], cwd=ROOT,
                                    capture_output=True, text=True, timeout=20)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 0 if report["outcome"] == "no_failure_observed" else 1)
            self.assertIn(report["outcome"], {"no_failure_observed", "error_observed"})
            self.assertEqual(list(Path(parent).iterdir()), [])
            self.assertNotIn(parent, result.stdout + result.stderr)

    def test_cli_relative_directory_with_uri_characters_is_supported(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = Path(parent) / "test space %中文"
            directory.mkdir()
            result = subprocess.run([sys.executable, str(SCRIPT), "--iterations", "3",
                                     "--temp-dir", directory.name], cwd=parent,
                                    capture_output=True, text=True, timeout=20)
            report = json.loads(result.stdout)
            self.assertIn(report["outcome"], {"no_failure_observed", "error_observed"})
            if report["failure"]:
                self.assertIn(report["failure"]["category"], {"sqlite_operational_error", "sqlite_database_error", "sqlite_error"})
            self.assertEqual(list(directory.iterdir()), [])
            self.assertNotIn(parent, result.stdout + result.stderr)
            self.assertNotIn(directory.name, result.stdout + result.stderr)

    def test_cli_output_is_json_and_exit_code_tracks_observed_outcome(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--iterations", "3"],
                                cwd=ROOT, capture_output=True, text=True, timeout=20)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], "skill2workflow-sqlite-lock-probe-0.1.0")
        self.assertEqual(report["python_version"], ".".join(map(str, sys.version_info[:3])))
        self.assertEqual(result.returncode, 0 if report["outcome"] == "no_failure_observed" else 1)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("s2w-sqlite-lock-probe-temp-", result.stdout)

    def test_cli_rejects_invalid_iterations(self):
        for value in ("0", "10001", "not-a-number"):
            with self.subTest(value=value):
                result = subprocess.run([sys.executable, str(SCRIPT), "--iterations", value],
                                        cwd=ROOT, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
