from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
import socket
import shutil
import subprocess
import sys
import threading
import time
import unittest

from scripts.release_preflight import (
    CommandResult,
    CommandSpec,
    default_verification_commands,
    production_baseline_command,
    run_release_preflight,
    main,
)


class ReleasePreflightTests(TestCase):
    @unittest.skipUnless(os.name == 'posix' and shutil.which('git'), 'POSIX and Git required')
    def test_release_preflight_checks_real_local_and_remote_git_tags(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "source"
            root.mkdir()
            root = _write_release_repo(root, version='0.1.1')
            remote = parent / 'remote.git'
            env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(parent),
                   'XDG_CONFIG_HOME': str(parent), 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull,
                   'GIT_TERMINAL_PROMPT': '0'}
            def git(*args):
                return subprocess.run(['git', *args], cwd=str(root), env=env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
            with patch.dict(os.environ, env, clear=True):
                git('init', '-q', '--template=', str(root))
                git('init', '-q', '--bare', '--template=', str(remote))
                git('add', '.')
                git('-c', 'user.name=Release Test', '-c', 'user.email=release@example.invalid',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
                git('remote', 'add', 'origin', str(remote))
                def check():
                    return run_release_preflight(root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                                                 skip_commands=True)
                def state(result, name): return next(item for item in result.checks if item.name == name)
                result = check()
                self.assertTrue(result.ok)
                self.assertEqual(state(result, 'git_status').status, 'passed')
                self.assertEqual(state(result, 'tag_available').status, 'passed')
                private = root / "private-name-canary"
                private.write_text("private-value-canary")
                dirty = check()
                self.assertFalse(dirty.ok)
                self.assertEqual(state(dirty, 'git_status').message, 'working tree is not clean')
                self.assertNotIn('private-', json.dumps(dirty.to_dict()))
                private.unlink()
                git('tag', 'v0.1.1')
                local = check()
                self.assertIn('local tag', state(local, 'tag_available').message)
                self.assertFalse(local.ok)
                git('push', '-q', 'origin', 'refs/tags/v0.1.1')
                git('tag', '-d', 'v0.1.1')
                published = check()
                self.assertIn('remote tag', state(published, 'tag_available').message)
                self.assertFalse(published.ok)
                for index in range(600):
                    (root / ('untracked-{:04d}-'.format(index) + 'z' * 110)).touch()
                oversized = check()
                self.assertFalse(oversized.ok)
                self.assertIn('exit 125', state(oversized, 'git_status').message)
                self.assertNotIn('untracked-', json.dumps(oversized.to_dict()))

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg') and shutil.which('git'), 'POSIX and Git required')
    def test_git_remote_timeout_against_real_unresponsive_loopback(self):
        from scripts.release_preflight import _run_command

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(3)
        seen, stop = threading.Event(), threading.Event()
        def serve():
            try:
                connection, _ = listener.accept()
                with connection:
                    seen.set()
                    stop.wait(4)
            except OSError:
                pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with TemporaryDirectory() as tmp:
                result = _run_command(['git', 'ls-remote', '--exit-code',
                    f'git://127.0.0.1:{listener.getsockname()[1]}/synthetic'], Path(tmp), timeout_seconds=1.5)
            self.assertTrue(seen.is_set())
            self.assertEqual(result, CommandResult(124, '', ''))
        finally:
            stop.set()
            listener.close()
            thread.join(timeout=4)
        self.assertFalse(thread.is_alive())

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg'), 'POSIX process groups required')
    def test_git_timeout_reaps_owned_process_group_even_after_parent_exits(self):
        from scripts.release_preflight import _run_command
        child = "import pathlib,socket,sys,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); pathlib.Path(sys.argv[1]).write_text(str(s.getsockname()[1])); time.sleep(30)"
        parent = "import os,pathlib,subprocess,sys,time; subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]); p=pathlib.Path(sys.argv[2]); deadline=time.monotonic()+5\nwhile not p.exists() and time.monotonic()<deadline: time.sleep(.01)\nos._exit(0)"
        with TemporaryDirectory() as tmp:
            port = Path(tmp) / 'port'
            start = time.monotonic()
            result = _run_command([sys.executable, '-c', parent, child, str(port)], Path(tmp), timeout_seconds=1)
            self.assertEqual(result, CommandResult(124, '', ''))
            self.assertLess(time.monotonic() - start, 5)
            self.assertTrue(port.exists(), 'owned child did not start')
            deadline = time.monotonic() + 2
            while True:
                try:
                    connection = socket.create_connection(('127.0.0.1', int(port.read_text())), timeout=.1)
                    connection.close()
                except OSError:
                    break
                if time.monotonic() >= deadline:
                    self.fail('timed-out owned listener survived')
                time.sleep(.02)

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg'), 'POSIX process groups required')
    def test_git_timeout_fails_closed_and_refuses_unconfirmed_cleanup(self):
        from scripts.release_preflight import _run_command, _GitCleanupError
        with TemporaryDirectory() as tmp:
            self.assertEqual(_run_command([sys.executable, '-c', 'import time; time.sleep(30)'], Path(tmp),
                                          timeout_seconds=.1), CommandResult(124, '', ''))
            spawned = []
            original_popen = subprocess.Popen

            def launch(*args, **kwargs):
                process = original_popen(*args, **kwargs)
                spawned.append(process)
                return process

            try:
                with patch('scripts.release_preflight.os.killpg', side_effect=PermissionError), \
                     patch('scripts.release_preflight.subprocess.Popen', side_effect=launch):
                    with self.assertRaises(_GitCleanupError):
                        _run_command([sys.executable, '-c', 'import time; time.sleep(30)'], Path(tmp), timeout_seconds=.1)
            finally:
                for process in spawned:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)

    def test_unconfirmed_git_cleanup_stops_release_before_verification(self):
        from scripts.release_preflight import _GitCleanupError
        with TemporaryDirectory() as tmp:
            root = _write_release_repo(Path(tmp), version='0.1.1')
            output, error = StringIO(), StringIO()
            with patch('scripts.release_preflight._run_command', side_effect=_GitCleanupError('private-canary')), \
                 patch('scripts.release_preflight._run_verification_command') as verification, \
                 redirect_stdout(output), redirect_stderr(error):
                status = main(['--repo-root', str(root), '--version', '0.1.1', '--notes', 'docs/releases/v0.1.1.md'])
            self.assertEqual(status, 1)
            self.assertEqual(output.getvalue(), '')
            self.assertEqual(error.getvalue().strip(), 'release preflight Git process cleanup could not be confirmed')
            verification.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg'), 'POSIX process groups required')
    def test_git_deadline_rejects_invalid_budget_before_launch(self):
        from scripts.release_preflight import _run_command
        with TemporaryDirectory() as tmp, patch('scripts.release_preflight.subprocess.Popen') as launch:
            for budget in (0, -1, float('nan'), float('inf'), True, None):
                with self.subTest(budget=budget):
                    self.assertEqual(_run_command(['git', 'status'], Path(tmp), timeout_seconds=budget),
                                     CommandResult(124, '', ''))
        launch.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg'), 'POSIX process groups required')
    def test_git_late_success_is_not_reported_as_pass_and_reaped_pid_is_not_signaled(self):
        from scripts.release_preflight import _run_command
        process = Mock(pid=12345, returncode=None)
        process.stdout.fileno.return_value = 99

        def wait(timeout=None):
            process.returncode = 0
            return 0

        process.wait.side_effect = wait
        selector = Mock()
        selector.select.return_value = [(None, None)]
        with TemporaryDirectory() as tmp, patch('scripts.release_preflight.time.monotonic', side_effect=[0, .1, .5, 1.1]), \
             patch('scripts.release_preflight.subprocess.Popen', return_value=process) as launch, \
             patch('scripts.release_preflight.selectors.DefaultSelector', return_value=selector), \
             patch('scripts.release_preflight.os.read', return_value=b''), patch('scripts.release_preflight.os.killpg') as stop:
            self.assertEqual(_run_command(['git', 'status'], Path(tmp), timeout_seconds=1), CommandResult(124, '', ''))
        stop.assert_not_called()
        self.assertTrue(launch.call_args.kwargs['start_new_session'])
        self.assertEqual(launch.call_args.kwargs['env']['GIT_TERMINAL_PROMPT'], '0')

    def test_git_runner_preserves_fallback_without_posix_group_support(self):
        from scripts.release_preflight import _run_command
        with TemporaryDirectory() as tmp, patch('scripts.release_preflight.os.killpg', None, create=True):
            result = _run_command([sys.executable, '-c', "print('fallback')"], Path(tmp), timeout_seconds=.001)
        self.assertEqual(result, CommandResult(0, 'fallback\n', ''))

    def test_git_stdout_limit_is_byte_bounded_and_fails_closed(self):
        from scripts.release_preflight import _run_command, MAX_GIT_OUTPUT_BYTES
        with TemporaryDirectory() as tmp:
            for size in (MAX_GIT_OUTPUT_BYTES - 1, MAX_GIT_OUTPUT_BYTES, MAX_GIT_OUTPUT_BYTES + 1, 2_000_000):
                code = "import sys; n=int(sys.argv[1]); sys.stdout.buffer.write(b' '*(n-1)+b'X')"
                result = _run_command([sys.executable, '-c', code, str(size)], Path(tmp))
                with self.subTest(size=size):
                    if size <= MAX_GIT_OUTPUT_BYTES:
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(len(result.stdout.encode('utf-8')), size)
                        self.assertTrue(result.stdout.endswith('X'))
                    else:
                        self.assertEqual(result.returncode, 125)
                        self.assertEqual(result.stdout, '')
                        self.assertEqual(result.stderr, '')
            result = _run_command([sys.executable, '-c',
                "import sys; sys.stdout.buffer.write(b'x'*70000); sys.exit(2)"], Path(tmp))
            self.assertEqual(result, CommandResult(125, '', ''))
            result = _run_command([sys.executable, '-c',
                "import sys; sys.stdout.buffer.write(bytes([255]))"], Path(tmp))
            self.assertEqual(result, CommandResult(125, '', ''))
        with TemporaryDirectory() as tmp:
            root = _write_release_repo(Path(tmp), version='0.1.1')
            status = ('git', 'status', '--porcelain')
            local = ('git', 'rev-parse', '--verify', '--quiet', 'refs/tags/v0.1.1')
            remote = ('git', 'ls-remote', '--exit-code', '--tags', 'origin', 'refs/tags/v0.1.1')
            for failed in (status, local, remote):
                responses = {status: CommandResult(0, '', ''), local: CommandResult(1, '', ''),
                             remote: CommandResult(2, '', '')}
                responses[failed] = CommandResult(125, '', '')
                result = run_release_preflight(root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                                               command_runner=FakeRunner(responses), skip_commands=True)
                self.assertFalse(result.ok, failed)

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'killpg'), 'POSIX process groups required')
    def test_git_output_is_drained_in_bounded_chunks_after_overflow(self):
        from scripts.release_preflight import _run_command, _GIT_READ_CHUNK_BYTES
        class Reader:
            def __init__(self): self.remaining, self.sizes = 2_000_000, []
            def fileno(self): return 99
            def close(self): pass
            def read(self, size):
                self.sizes.append(size)
                length = min(size, self.remaining)
                self.remaining -= length
                return b'x' * length
        reader = Reader()
        class Process:
            stdout = reader
            returncode = None
            pid = 99999

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        class Selector:
            def register(self, *args): pass
            def select(self, timeout=None): return [(None, None)]
            def close(self): pass
        with TemporaryDirectory() as tmp, patch('scripts.release_preflight.subprocess.Popen', return_value=Process()), \
             patch('scripts.release_preflight.selectors.DefaultSelector', return_value=Selector()), \
             patch('scripts.release_preflight.os.read', side_effect=lambda fd, size: reader.read(size)):
            result = _run_command(['git', 'status'], Path(tmp))
        self.assertEqual(result, CommandResult(125, '', ''))
        self.assertEqual(reader.remaining, 0)
        self.assertTrue(reader.sizes)
        self.assertTrue(all(size == _GIT_READ_CHUNK_BYTES for size in reader.sizes))

    def test_git_failures_do_not_echo_private_output(self):
        from scripts.release_preflight import _print_text_result
        with TemporaryDirectory() as tmp:
            root = _write_release_repo(Path(tmp), version='0.1.1')
            status = ('git', 'status', '--porcelain')
            local = ('git', 'rev-parse', '--verify', '--quiet', 'refs/tags/v0.1.1')
            remote = ('git', 'ls-remote', '--exit-code', '--tags', 'origin', 'refs/tags/v0.1.1')
            for failed in (status, remote):
                responses = {status: CommandResult(0, '', ''), local: CommandResult(1, '', ''),
                             remote: CommandResult(2, '', '')}
                responses[failed] = CommandResult(128, 'private-stdout-canary', 'https://private-token-canary@example.invalid')
                result = run_release_preflight(root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                                               command_runner=FakeRunner(responses), skip_commands=True)
                output = StringIO()
                with redirect_stdout(output):
                    _print_text_result(result)
                with self.subTest(failed=failed):
                    self.assertFalse(result.ok)
                    self.assertNotIn('private-', json.dumps(result.to_dict()) + output.getvalue())
                    check = next(item for item in result.checks if item.name == ('git_status' if failed == status else 'tag_available'))
                    self.assertIn('exit 128', check.message)
                    self.assertIn('run', check.message)

    def test_git_runner_discards_stderr_but_retains_status_stdout(self):
        from scripts.release_preflight import _run_command
        code = "import sys; print(' M synthetic'); sys.stderr.write('private-stderr-canary'); sys.exit(7)"
        with TemporaryDirectory() as tmp:
            result = _run_command([sys.executable, '-c', code], Path(tmp))
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, ' M synthetic\n')
        self.assertEqual(result.stderr, '')

    def test_verification_failures_do_not_echo_child_output(self):
        from scripts.release_preflight import _print_text_result
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version='0.1.1')
            runner = FakeRunner({('python', '-m', 'unittest'): CommandResult(
                7, 'private-stdout-canary', 'private-stderr-canary')})
            result = run_release_preflight(repo_root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                skip_git=True, command_runner=runner,
                verification_commands=[CommandSpec('unit_tests', ['python', '-m', 'unittest'])])
            report = json.dumps(result.to_dict())
            output = StringIO()
            with redirect_stdout(output):
                _print_text_result(result)
            self.assertFalse(result.ok)
            self.assertIn('command:unit_tests', report)
            self.assertIn('exit 7', report)
            self.assertIn('python -m unittest', report)
            self.assertNotIn('private-', report + output.getvalue())
            self.assertIn('run the check directly', output.getvalue())

    def test_default_verification_runner_discards_large_child_output(self):
        from scripts.release_preflight import _run_verification_command
        code = "import sys; sys.stdout.write('x'*2000000); sys.stderr.write('y'*2000000); sys.exit(7)"
        original_run = subprocess.run
        with TemporaryDirectory() as tmp, patch('scripts.release_preflight.subprocess.run', wraps=original_run) as run:
            result = _run_verification_command([sys.executable, '-c', code], Path(tmp))
        self.assertEqual(result, CommandResult(7, '', ''))
        self.assertEqual(run.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['stderr'], subprocess.DEVNULL)
        self.assertNotIn('capture_output', run.call_args.kwargs)

    def test_release_preflight_uses_discarding_runner_for_real_verification(self):
        code = "import sys; sys.stdout.write('x'*2000000); sys.stderr.write('y'*2000000); sys.exit(7)"
        original_run = subprocess.run
        with TemporaryDirectory() as tmp:
            root = _write_release_repo(Path(tmp), version='0.1.1')
            with patch('scripts.release_preflight.subprocess.run', wraps=original_run) as run:
                result = run_release_preflight(root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                    skip_git=True, verification_commands=[CommandSpec('noisy', [sys.executable, '-c', code])])
        self.assertFalse(result.ok)
        self.assertIn('exit 7', next(check.message for check in result.checks if check.name == 'command:noisy'))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['stderr'], subprocess.DEVNULL)

    def test_skipped_checks_are_visibly_partial_and_optionally_fail_closed(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version='0.1.1')
            args = ['--repo-root', str(repo_root), '--version', '0.1.1', '--notes', 'docs/releases/v0.1.1.md',
                    '--dry-run', '--skip-git', '--skip-commands']
            for strict in (False, True):
                output = StringIO()
                with redirect_stdout(output):
                    code = main(args + (['--fail-on-skipped'] if strict else []))
                self.assertEqual(code, 1 if strict else 0)
                self.assertTrue(output.getvalue().startswith('PARTIAL release preflight'))
                self.assertIn('skipped checks are not release evidence', output.getvalue())
                output = StringIO()
                with redirect_stdout(output):
                    code = main(args + ['--format', 'json'] + (['--fail-on-skipped'] if strict else []))
                self.assertEqual(code, 1 if strict else 0)
                payload = json.loads(output.getvalue())
                self.assertEqual(set(payload), {'ok', 'version', 'tag', 'dry_run', 'checks'})
                self.assertTrue(payload['ok'])
                self.assertEqual([item['name'] for item in payload['checks'] if item['status'] == 'skipped'],
                                 ['git_status', 'tag_available', 'commands'])

    def test_fail_on_skipped_keeps_complete_pass_and_failed_preflight_status(self):
        from scripts.release_preflight import PreflightCheck, PreflightResult
        args = ['--version', '0.1.1', '--notes', 'docs/releases/v0.1.1.md', '--fail-on-skipped']
        for checks, expected, prefix in (([PreflightCheck('a', 'passed', 'ok')], 0, 'PASS'),
                                         ([PreflightCheck('a', 'failed', 'failed'), PreflightCheck('b', 'skipped', 'skipped')], 1, 'FAIL')):
            result = PreflightResult('0.1.1', 'v0.1.1', True, checks)
            output = StringIO()
            with patch('scripts.release_preflight.run_release_preflight', return_value=result), redirect_stdout(output):
                self.assertEqual(main(args), expected)
            self.assertTrue(output.getvalue().startswith(prefix + ' release preflight'))

    def test_preflight_passes_when_versions_notes_git_and_commands_agree(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            runner = FakeRunner(
                {
                    ("git", "status", "--porcelain"): CommandResult(0, "", ""),
                    ("git", "rev-parse", "--verify", "--quiet", "refs/tags/v0.1.1"): CommandResult(1, "", ""),
                    ("git", "ls-remote", "--exit-code", "--tags", "origin", "refs/tags/v0.1.1"): CommandResult(
                        2, "", ""
                    ),
                    ("python", "-m", "unittest"): CommandResult(0, "tests ok", ""),
                }
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                command_runner=runner,
                verification_commands=[CommandSpec("unit_tests", ["python", "-m", "unittest"])],
            )

        self.assertTrue(result.ok)
        self.assertEqual(result.tag, "v0.1.1")
        self.assertEqual(runner.commands[-1], ("python", "-m", "unittest"))

    def test_preflight_rejects_package_version_mismatch(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.0", init_version="0.1.1")

            result = run_release_preflight(
                repo_root,
                version="0.1.0",
                notes=Path("docs/releases/v0.1.0.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("module_version", _failed_check_names(result))

    def test_preflight_rejects_release_notes_that_do_not_match_requested_version(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            (repo_root / "docs" / "releases" / "v0.1.0.md").write_text(
                "# skill2workflow v0.1.0 Release Notes\n\n- Package version: `0.1.0`\n",
                encoding="utf-8",
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.0.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("release_notes", _failed_check_names(result))

    def test_preflight_rejects_missing_release_notes(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1-missing.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("release_notes", _failed_check_names(result))

    def test_preflight_rejects_missing_changelog(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            (repo_root / "CHANGELOG.md").unlink()

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("changelog", _failed_check_names(result))

    def test_preflight_rejects_changelog_without_target_release(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            (repo_root / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [Unreleased]\n\n- Pending work.\n\n"
                "## [0.1.0] - 2026-07-03\n\n- Initial release.\n",
                encoding="utf-8",
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("changelog", _failed_check_names(result))

    def test_preflight_rejects_invalid_changelog_release_date(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            changelog = repo_root / "CHANGELOG.md"
            changelog.write_text(
                changelog.read_text(encoding="utf-8").replace(
                    "2026-07-03", "2026-02-30"
                ),
                encoding="utf-8",
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                skip_git=True,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("changelog", _failed_check_names(result))

    def test_preflight_rejects_dirty_working_tree(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            runner = FakeRunner({("git", "status", "--porcelain"): CommandResult(0, " M ROADMAP.md\n", "")})

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                command_runner=runner,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("git_status", _failed_check_names(result))

    def test_preflight_rejects_existing_local_tag(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            runner = FakeRunner(
                {
                    ("git", "status", "--porcelain"): CommandResult(0, "", ""),
                    ("git", "rev-parse", "--verify", "--quiet", "refs/tags/v0.1.1"): CommandResult(0, "v0.1.1", ""),
                }
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                command_runner=runner,
                skip_commands=True,
            )

        self.assertFalse(result.ok)
        self.assertIn("tag_available", _failed_check_names(result))

    def test_tag_check_fails_closed_on_local_git_errors_before_remote_query(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version='0.1.1')
            local = ('git', 'rev-parse', '--verify', '--quiet', 'refs/tags/v0.1.1')
            remote = ('git', 'ls-remote', '--exit-code', '--tags', 'origin', 'refs/tags/v0.1.1')
            for code in (2, 124, 128, 129, -9):
                runner = FakeRunner({local: CommandResult(code, 'private-stdout-canary', 'private-stderr-canary'),
                                     remote: CommandResult(2, '', '')})
                result = run_release_preflight(repo_root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                                               command_runner=runner, skip_commands=True)
                with self.subTest(code=code):
                    self.assertFalse(result.ok)
                    check = next(item for item in result.checks if item.name == 'tag_available')
                    self.assertEqual(check.status, 'failed')
                    self.assertEqual(check.message, 'local tag availability could not be determined')
                    self.assertNotIn(remote, runner.commands)
                    self.assertNotIn('private-', str(result.to_dict()))
            runner = FakeRunner({local: CommandResult(1, '', ''), remote: CommandResult(2, '', '')})
            result = run_release_preflight(repo_root, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'),
                                           command_runner=runner, skip_commands=True)
            self.assertTrue(result.ok)
            self.assertEqual(next(item for item in result.checks if item.name == 'tag_available').status, 'passed')
            self.assertIn(remote, runner.commands)

    def test_preflight_rejects_failed_verification_command(self):
        with TemporaryDirectory() as tmp:
            repo_root = _write_release_repo(Path(tmp), version="0.1.1")
            runner = FakeRunner(
                {
                    ("python", "-m", "unittest"): CommandResult(1, "", "failed"),
                }
            )

            result = run_release_preflight(
                repo_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                command_runner=runner,
                skip_git=True,
                verification_commands=[CommandSpec("unit_tests", ["python", "-m", "unittest"])],
            )

        self.assertFalse(result.ok)
        self.assertIn("command:unit_tests", _failed_check_names(result))

    def test_default_preflight_qualifies_the_built_wheel(self):
        repo_root = Path("/tmp/release-source")

        commands = {spec.name: list(spec.command) for spec in default_verification_commands(repo_root)}

        self.assertIn("package_wheel", commands)
        self.assertIn("reproducible_wheel", commands)
        self.assertEqual(commands["package_wheel"][0], commands["unit_tests"][0])
        self.assertEqual(commands["package_wheel"][1:3], ["scripts/package_smoke.py", "--work-dir"])
        self.assertTrue(commands["package_wheel"][3].endswith("skill2workflow-release-package-smoke"))
        self.assertEqual(
            commands["reproducible_wheel"][1:3],
            ["scripts/reproducible_build.py", "--work-dir"],
        )
        self.assertTrue(
            commands["reproducible_wheel"][3].endswith(
                "skill2workflow-release-reproducible-build"
            )
        )

    def test_production_baseline_is_an_explicit_optional_release_check(self):
        repo_root = Path("/tmp/release-source")
        command = production_baseline_command(repo_root)
        self.assertEqual(command.name, "production_baseline")
        self.assertEqual(command.command[1:3], ["scripts/production_baseline_smoke.py", "--work-dir"])
        self.assertTrue(command.command[3].endswith("skill2workflow-production-baseline"))

        with TemporaryDirectory() as tmp:
            release_root = _write_release_repo(Path(tmp), version="0.1.1")
            runner = FakeRunner({("python", "-m", "unittest"): CommandResult(0, "", "")})
            result = run_release_preflight(
                release_root,
                version="0.1.1",
                notes=Path("docs/releases/v0.1.1.md"),
                command_runner=runner,
                verification_commands=[CommandSpec("unit_tests", ["python", "-m", "unittest"])],
                skip_git=True,
                production_baseline=True,
            )
            self.assertTrue(result.ok)
            self.assertTrue(
                any("scripts/production_baseline_smoke.py" in command for command in runner.commands)
            )

    def test_release_baseline_reuses_the_covered_checks_and_names_its_retained_report(self):
        with TemporaryDirectory() as tmp:
            parent = Path(tmp)
            repo = _write_release_repo(parent / 'repo', version='0.1.1')
            work = parent / 'baseline evidence'
            baseline = (sys.executable, 'scripts/production_baseline_smoke.py', '--work-dir', str(work),
                        '--parallel', '--require-new-work-dir')
            runner = FakeRunner({baseline: CommandResult(7, 'private-output', 'private-error')})
            result = run_release_preflight(
                repo, version='0.1.1', notes=Path('docs/releases/v0.1.1.md'), skip_git=True,
                production_baseline=True, production_baseline_work_dir=work, command_runner=runner,
            )
            self.assertEqual(runner.commands, [baseline])
            self.assertFalse(result.ok)
            self.assertEqual([check.name for check in result.checks if check.name.startswith('command:')],
                             ['command:production_baseline'])
            message = result.checks[-1].message
            self.assertIn(str(work / 'production-baseline-evidence.json'), message)
            self.assertIn('exit 7', message)
            self.assertNotIn('private-', message)

    def test_release_baseline_reuses_only_commands_covered_by_the_fixed_suite(self):
        from scripts.production_baseline_smoke import ROOT, _suite

        with TemporaryDirectory() as tmp:
            workspace = Path(tmp) / 'baseline'
            suite = {name: command for name, command, _ in _suite(workspace)}
            defaults = {spec.name: list(spec.command) for spec in default_verification_commands(ROOT)}
            self.assertEqual(suite['unit_tests'], defaults['unit_tests'])
            self.assertEqual(suite['py_compile'], defaults['py_compile'])
            self.assertEqual(suite['package_smoke'][:-1], defaults['package_wheel'][:-1])
            self.assertEqual(suite['reproducible_build'][:-1], defaults['reproducible_wheel'][:-1])
            with patch('scripts.release_preflight.default_verification_commands', return_value=[
                CommandSpec('package_wheel', defaults['package_wheel']), CommandSpec('extra', ['extra-check']),
            ]):
                runner = FakeRunner({})
                result = run_release_preflight(ROOT, version='0.1.0', notes=Path('docs/releases/v0.1.0.md'),
                                               skip_git=True, production_baseline=True, command_runner=runner)
            self.assertTrue(result.ok)
            self.assertEqual(runner.commands, [('extra-check',), tuple(production_baseline_command(ROOT).command)])

    def test_release_rejects_inapplicable_or_relative_baseline_output_before_checks(self):
        args = ['--version', '0.1.1', '--notes', 'docs/releases/v0.1.1.md', '--production-baseline-work-dir']
        for extra in (['/tmp/new-baseline'], ['/tmp/new-baseline', '--production-baseline', '--skip-commands'],
                      ['relative', '--production-baseline']):
            with self.subTest(extra=extra), patch('scripts.release_preflight.run_release_preflight') as run, \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as refused:
                main(args + extra)
            self.assertEqual(refused.exception.code, 2)
            run.assert_not_called()


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses
        self.commands = []

    def __call__(self, command, cwd):
        key = tuple(command)
        self.commands.append(key)
        return self.responses.get(key, CommandResult(0, "", ""))


def _write_release_repo(root: Path, version: str, init_version: str = "") -> Path:
    package_dir = root / "src" / "skill2workflow"
    release_dir = root / "docs" / "releases"
    package_dir.mkdir(parents=True)
    release_dir.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "skill2workflow"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (package_dir / "__init__.py").write_text(
        f'"""test package."""\n\n__version__ = "{init_version or version}"\n',
        encoding="utf-8",
    )
    (release_dir / f"v{version}.md").write_text(
        f"# skill2workflow v{version} Release Notes\n\n- Package version: `{version}`\n",
        encoding="utf-8",
    )
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n- Pending work.\n\n"
        f"## [{version}] - 2026-07-03\n\n- Release {version}.\n",
        encoding="utf-8",
    )
    return root


def _failed_check_names(result):
    return [check.name for check in result.checks if check.status == "failed"]
