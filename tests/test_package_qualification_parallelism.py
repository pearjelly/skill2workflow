import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import package_smoke
from scripts.quickstart_input_smoke import INPUT_CHECKS


AUTHORING_JOURNEYS = (
    '_qualify_installed_skill_compile_recovery', '_qualify_installed_skill_versions',
    '_qualify_installed_draft_input_ui', '_qualify_installed_quickstart_inputs',
    '_qualify_installed_preflight_inputs', '_qualify_installed_skill_compiles',
)


class PackageQualificationParallelismTests(TestCase):
    def test_artifact_chains_overlap_and_preserve_the_first_failure(self):
        together = threading.Barrier(2)
        finished = threading.Event()

        def authoring(*args):
            together.wait(timeout=5)
            raise RuntimeError("authoring evidence failed")

        def bundle(*args):
            try:
                together.wait(timeout=5)
                raise RuntimeError("bundle evidence failed")
            finally:
                finished.set()

        with (patch.object(package_smoke, "_qualify_authoring_artifacts", authoring),
              patch.object(package_smoke, "_qualify_fixture_bundle", bundle)):
            with self.assertRaisesRegex(RuntimeError, "authoring evidence failed"):
                package_smoke._qualify_artifact_archives(None, Path("SKILL.md"), Path("workflow.json"))
        self.assertTrue(finished.is_set())

    def test_sqlite_probes_and_installed_readers_share_three_qualification_slots(self):
        root, python, isolated, cli, fixture = map(Path, ('/repo', '/installed/python', '/isolated', '/installed/cli', '/workflow'))
        barrier = threading.Barrier(3)

        def run(command, *, cwd):
            if command[-1] == 'audit':
                barrier.wait(timeout=5)
            return ''

        def probe(*args):
            barrier.wait(timeout=5)
            return True

        with (patch.object(package_smoke, '_run', side_effect=run) as invoked,
              patch.object(package_smoke, '_qualify_installed_sqlite_probe', side_effect=probe) as lock,
              patch.object(package_smoke, '_qualify_installed_backup_uri_paths', side_effect=probe) as uri):
            self.assertTrue(package_smoke._qualify_installed_sqlite_and_readers(root, python, cli, fixture, isolated))
        lock.assert_called_once_with(cli, isolated)
        uri.assert_called_once_with(python, cli, fixture, isolated)
        prefix = [str(python), '-I', str(root / 'tests/compat/installed.py')]
        self.assertCountEqual([(call.args[0], call.kwargs['cwd']) for call in invoked.call_args_list],
                              [(prefix + [group], isolated) for group in ('audit', 'readers', 'comments')])

    def test_live_snapshot_and_ui_checks_run_together_after_bootstrap(self):
        root, python, cli, isolated, token = map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated', '/token'))
        barrier = threading.Barrier(3)

        def check(*args):
            barrier.wait(timeout=5)
            return True

        with (patch.object(package_smoke, '_qualify_live_snapshot', side_effect=check) as snapshot,
              patch.object(package_smoke, '_qualify_installed_ui', side_effect=check) as ui,
              patch.object(package_smoke, '_installed_suite', side_effect=check) as cursor):
            package_smoke._qualify_installed_live_ui(root, python, cli, isolated, token)
        snapshot.assert_called_once_with(cli, isolated, token)
        ui.assert_called_once_with(cli, isolated)
        cursor.assert_called_once_with(root, python, isolated, 'ui')

    def test_venv_setup_overlaps_separate_builders_and_drains_a_sibling_on_failure(self):
        barrier = threading.Barrier(2)
        failed, release, finished, returned = (threading.Event() for _ in range(4))
        seen, errors = {}, []

        class Builder:
            def __init__(self, **options):
                self.options = options

            def create(self, path):
                seen[path] = self
                barrier.wait(timeout=5)
                if path == Path('build'):
                    failed.set()
                    raise RuntimeError('build failed')
                if not release.wait(timeout=5):
                    raise AssertionError('runtime environment was not released')
                finished.set()

        def prepare():
            try:
                package_smoke._create_package_venvs(Path('build'), Path('runtime'))
            except Exception as error:
                errors.append(str(error))
            finally:
                returned.set()

        with patch.object(package_smoke.venv, 'EnvBuilder', Builder):
            thread = threading.Thread(target=prepare)
            thread.start()
            try:
                self.assertTrue(failed.wait(timeout=5))
                self.assertFalse(returned.wait(timeout=0.05))
            finally:
                release.set()
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(finished.is_set())
        self.assertEqual(errors, ['build failed'])
        self.assertIsNot(seen[Path('build')], seen[Path('runtime')])

    def test_authoring_journeys_keep_each_installed_check_under_three_workers(self):
        root, python, cli, isolated = map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated'))
        proof = dict.fromkeys(INPUT_CHECKS, True)
        barrier, lock = threading.Barrier(3), threading.Lock()
        active = peak = 0

        def execute(index):
            def run(*actual):
                nonlocal active, peak
                expected = (cli, isolated, {}) if index == 3 else ((cli, isolated) if index == 5 else (root, cli, isolated))
                self.assertEqual(actual, expected)
                with lock:
                    active += 1
                    peak = max(active, peak)
                try:
                    if index < 3:
                        barrier.wait(timeout=5)
                    if index == 3:
                        actual[2].update(proof)
                    return True
                finally:
                    with lock:
                        active -= 1
            return run

        checks = {name: Mock(side_effect=execute(index)) for index, name in enumerate(AUTHORING_JOURNEYS)}
        with patch.multiple(package_smoke, **checks), patch.object(package_smoke, '_installed_runtime_checks', return_value=()):
            self.assertEqual(package_smoke._qualify_installed_runtime_and_authoring(root, python, cli, isolated), proof)
        self.assertEqual((active, peak), (0, 3))
        for check in checks.values():
            check.assert_called_once()

    def test_runtime_and_trigger_checks_run_once_under_three_workers(self):
        root, python, cli, isolated = map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated'))
        barrier, lock = threading.Barrier(3), threading.Lock()
        authoring_started = threading.Event()
        active = peak = 0
        first = (['runtime', '1'], ['triggers'], ['runtime', '0'])

        def run(command, *, cwd):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            try:
                if command[3:] in first and command[1] == '-I':
                    barrier.wait(timeout=5)
                    if command[3] == 'runtime':
                        self.assertTrue(authoring_started.wait(timeout=5))
                script = Path(command[1]).name
                if script == 'http_assertion_smoke.py':
                    return '{"ok": true, "installed": true, "cases_verified": 10, "precision_refusals_verified": 3}'
                if script == 'skill_http_action_smoke.py':
                    return '{"ok": true, "installed": true, "cases_verified": 9}'
                return ''
            finally:
                with lock:
                    active -= 1

        checks = {name: Mock(return_value=True) for name in AUTHORING_JOURNEYS}

        def begin_authoring(*args):
            authoring_started.set()
            return True

        checks[AUTHORING_JOURNEYS[0]].side_effect = begin_authoring
        with patch.multiple(package_smoke, **checks), patch.object(package_smoke, '_run', side_effect=run) as invoked:
            self.assertEqual(package_smoke._qualify_installed_runtime_and_authoring(root, python, cli, isolated), {})
        for check in checks.values():
            check.assert_called_once()
        prefix = [str(python), '-I', str(root / 'tests/compat/installed.py')]
        for arguments in (*first, ['release']):
            invoked.assert_any_call(prefix + arguments, cwd=isolated)
        drills = [command for (command,), _ in invoked.call_args_list if command[1] != '-I']
        self.assertCountEqual([Path(command[1]).name for command in drills],
                              ['http_assertion_smoke.py', 'skill_http_action_smoke.py'])
        self.assertTrue(all(command[2:] == ['--executable', str(cli)]
                            for command in drills))
        self.assertTrue(all(call.kwargs == {'cwd': isolated} for call in invoked.call_args_list))
        self.assertEqual((invoked.call_count, active, peak), (6, 0, 3))

    def test_isolated_batch_rejects_incomplete_checks_and_drains_on_failure(self):
        for failure in (False, None, RuntimeError('child failed')):
            with self.subTest(failure=failure):
                self._assert_batch_failure_drains(failure)

    def _assert_batch_failure_drains(self, failure):
        failed, started, release, returned = (threading.Event() for _ in range(4))
        finished, errors = [], []

        def refuse():
            failed.set()
            if isinstance(failure, Exception):
                raise failure
            return failure

        def sibling():
            started.set()
            self.assertTrue(release.wait(timeout=5))
            finished.append(True)
            return True

        def qualify():
            try:
                package_smoke._qualify_isolated_checks(('batch failed', ((refuse, ()), (sibling, ()))))
            except RuntimeError as error:
                errors.append((str(error), bool(finished)))
            finally:
                returned.set()

        worker = threading.Thread(target=qualify)
        worker.start()
        try:
            self.assertTrue(failed.wait(timeout=5) and started.wait(timeout=5))
            self.assertFalse(returned.is_set())
        finally:
            release.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        message = 'child failed' if isinstance(failure, Exception) else 'batch failed'
        self.assertEqual(errors, [(message, True)])

    def test_help_checks_remain_real_commands_with_four_bounded_workers(self):
        commands = tuple('command_' + str(index) for index in range(9))
        barrier, lock = threading.Barrier(4), threading.Lock()
        observed, active, peak = [], 0, 0

        def run(command, cwd):
            nonlocal active, peak
            with lock:
                observed.append((command, cwd))
                active += 1
                peak = max(peak, active)
            try:
                if command[1] != commands[-1]:
                    barrier.wait(timeout=5)
                return 'usage: skill2workflow\n'
            finally:
                with lock:
                    active -= 1

        executable, isolated = Path('/installed/skill2workflow'), Path('/isolated')
        with patch.object(package_smoke, 'REQUIRED_CONSOLE_COMMANDS', commands), \
             patch.object(package_smoke, '_run', side_effect=run):
            self.assertTrue(package_smoke._qualify_installed_command_help(executable, isolated))
        self.assertEqual(peak, 4)
        self.assertEqual(active, 0)
        self.assertEqual(sorted(command for command, cwd in observed),
                         sorted([str(executable), name, '--help'] for name in commands))
        self.assertTrue(all(cwd == isolated for command, cwd in observed))

    def test_help_failure_drains_current_batch_without_admitting_later_commands(self):
        commands = tuple('command_' + str(index) for index in range(8))
        observed = []

        def run(command, cwd):
            observed.append(command[1])
            return 'invalid response' if command[1] == commands[0] else 'usage: skill2workflow\n'

        with patch.object(package_smoke, 'REQUIRED_CONSOLE_COMMANDS', commands), \
             patch.object(package_smoke, '_run', side_effect=run):
            with self.assertRaisesRegex(RuntimeError, 'command_0 --help did not print usage text'):
                package_smoke._qualify_installed_command_help(Path('/installed/cli'), Path('/isolated'))
        self.assertEqual(set(observed), set(commands[:4]))
        self.assertEqual(len(observed), 4)

    def test_failed_help_process_remains_a_failure(self):
        with patch.object(package_smoke, 'REQUIRED_CONSOLE_COMMANDS', ('first',)), \
             patch.object(package_smoke, '_run', side_effect=RuntimeError('child failed')):
            with self.assertRaisesRegex(RuntimeError, '^child failed$'):
                package_smoke._qualify_installed_command_help(Path('/installed/cli'), Path('/isolated'))
