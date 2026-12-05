import ast
import inspect
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import package_smoke


AUTHORING_JOURNEYS = (
    '_qualify_installed_skill_compile_recovery', '_qualify_installed_skill_versions',
    '_qualify_installed_draft_input_ui', '_qualify_installed_quickstart_inputs',
    '_qualify_installed_preflight_inputs', '_qualify_installed_skill_compiles',
)


class PackageQualificationParallelismTests(TestCase):
    def test_installed_source_and_audit_readers_run_once_in_separate_jobs(self):
        args = tuple(map(Path, ('/repo', '/installed/python', '/isolated')))
        names = ('_qualify_installed_audit_snapshot', '_qualify_installed_skill_read_boundary',
                 '_qualify_installed_skill_comment_boundary')
        barrier = threading.Barrier(3)

        def check(*actual):
            self.assertEqual(actual, args)
            barrier.wait(timeout=5)
            return True

        readers = {name: Mock(side_effect=check) for name in names}
        with patch.multiple(package_smoke, **readers):
            self.assertTrue(package_smoke._qualify_installed_reader_boundaries(*args))
        for reader in readers.values():
            reader.assert_called_once_with(*args)
        for refused in names:
            with self.subTest(refused=refused), patch.multiple(package_smoke, **{
                    name: Mock(return_value=name != refused) for name in names}):
                with self.assertRaisesRegex(RuntimeError, 'installed reader qualification failed'):
                    package_smoke._qualify_installed_reader_boundaries(*args)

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
        root, python, cli, isolated = args = tuple(map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated')))
        barrier, lock = threading.Barrier(3), threading.Lock()
        active = peak = 0

        def execute(index):
            def run(*actual):
                nonlocal active, peak
                expected = (python, cli, isolated) if index == 3 else ((cli, isolated) if index == 5 else (root, cli, isolated))
                self.assertEqual(actual, expected)
                with lock:
                    active += 1
                    peak = max(active, peak)
                try:
                    if index < 3:
                        barrier.wait(timeout=5)
                    return True
                finally:
                    with lock:
                        active -= 1
            return run

        checks = {name: Mock(side_effect=execute(index)) for index, name in enumerate(AUTHORING_JOURNEYS)}
        with patch.multiple(package_smoke, **checks):
            self.assertTrue(package_smoke._qualify_installed_authoring_journeys(*args))
        self.assertEqual((active, peak), (0, 3))
        for check in checks.values():
            check.assert_called_once()

    def test_authoring_journeys_propagate_failure_only_after_admitted_checks_drain(self):
        started, release, finished, done = (threading.Event() for _ in range(4))
        args = tuple(map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated')))
        errors = []

        def wait_to_finish(*actual):
            started.set()
            self.assertTrue(release.wait(timeout=5))
            finished.set()
            return True

        def qualify():
            try:
                package_smoke._qualify_installed_authoring_journeys(*args)
            except RuntimeError:
                errors.append(finished.is_set())
            finally:
                done.set()

        checks = {name: Mock(return_value=True) for name in AUTHORING_JOURNEYS}
        checks[AUTHORING_JOURNEYS[0]].return_value = False
        checks[AUTHORING_JOURNEYS[1]].side_effect = wait_to_finish
        with patch.multiple(package_smoke, **checks):
            worker = threading.Thread(target=qualify)
            worker.start()
            try:
                self.assertTrue(started.wait(timeout=5))
                self.assertFalse(done.is_set())
            finally:
                release.set()
                worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [True])
        for check in checks.values():
            check.assert_called_once()

    def test_combined_runtime_trigger_batch_runs_both_partitions_under_three_workers(self):
        names = ('_qualify_installed_http_execution_boundary', '_qualify_installed_release_preflight',
                 '_qualify_installed_trigger_recovery_boundary', '_qualify_installed_http_assertions',
                 '_qualify_installed_skill_http_actions')
        root, python, console, isolated = map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated'))
        barrier, lock = threading.Barrier(3), threading.Lock()
        observed, active, peak = [], 0, 0

        def execute(index):
            def run(*args):
                nonlocal active, peak
                self.assertEqual(args[:3], (root, python if index < 3 else console, isolated))
                self.assertIn(args[3:], ((0,), (1,)) if index == 0 else ((),))
                with lock:
                    observed.append((names[index], args[3:]))
                    active += 1
                    peak = max(peak, active)
                try:
                    if index in (0, 2):
                        barrier.wait(timeout=5)
                    return True
                finally:
                    with lock:
                        active -= 1
            return run

        checks = {name: Mock(side_effect=execute(index)) for index, name in enumerate(names)}
        with patch.multiple(package_smoke, **checks):
            self.assertTrue(package_smoke._qualify_installed_runtime_and_trigger_boundaries(
                root, python, console, isolated))
        self.assertCountEqual(observed, [(names[0], (0,)), (names[0], (1,)),
                                         *((name, ()) for name in names[1:])])
        self.assertEqual((active, peak), (0, 3))
        for name, check in checks.items():
            self.assertEqual(check.call_count, 2 if name == names[0] else 1)

    def test_combined_batch_cannot_pass_any_false_missing_or_exception_result(self):
        names = ('_qualify_installed_http_execution_boundary', '_qualify_installed_release_preflight',
                 '_qualify_installed_trigger_recovery_boundary', '_qualify_installed_http_assertions',
                 '_qualify_installed_skill_http_actions')
        for target in names:
            for failure in (False, None, RuntimeError('isolated check failed')):
                checks = {name: Mock(return_value=True) for name in names}
                checks[target] = (Mock(side_effect=failure) if isinstance(failure, Exception)
                                  else Mock(return_value=failure))
                with self.subTest(target=target, failure=type(failure).__name__), \
                        patch.multiple(package_smoke, **checks), self.assertRaises(RuntimeError):
                    package_smoke._qualify_installed_runtime_and_trigger_boundaries(
                        Path('/repo'), Path('/python'), Path('/cli'), Path('/isolated'))
                for name, check in checks.items():
                    self.assertEqual(check.call_count, 2 if name == names[0] else 1)

    def test_combined_failure_drains_admitted_jobs_before_returning(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        failures = []

        def slow(*args):
            started.set()
            self.assertTrue(release.wait(timeout=5))
            return True

        def qualify():
            try:
                package_smoke._qualify_installed_runtime_and_trigger_boundaries(
                    Path('/repo'), Path('/python'), Path('/cli'), Path('/isolated'))
            except Exception as error:
                failures.append(type(error).__name__)
            finally:
                done.set()

        with patch.object(package_smoke, '_qualify_installed_http_execution_boundary', return_value=False), \
                patch.object(package_smoke, '_qualify_installed_release_preflight', return_value=True), \
                patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', side_effect=slow), \
                patch.object(package_smoke, '_qualify_installed_http_assertions', return_value=True), \
                patch.object(package_smoke, '_qualify_installed_skill_http_actions', return_value=True):
            worker = threading.Thread(target=qualify)
            worker.start()
            try:
                self.assertTrue(started.wait(timeout=5))
                self.assertFalse(done.is_set())
            finally:
                release.set()
                worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['RuntimeError'])

    def test_combined_batch_is_the_only_main_admission_before_authoring(self):
        tree = ast.parse(inspect.getsource(package_smoke._run_package_in_workspace))
        calls = [(node.func.id, node.lineno) for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
        names = [name for name, _ in calls]
        self.assertEqual(names.count('_qualify_installed_runtime_and_trigger_boundaries'), 1)
        self.assertNotIn('_qualify_installed_runtime_boundaries', names)
        self.assertNotIn('_qualify_installed_trigger_http_journeys', names)
        for direct in ('_qualify_installed_http_execution_boundary', '_qualify_installed_release_preflight',
                       '_qualify_installed_trigger_recovery_boundary', '_qualify_installed_http_assertions',
                       '_qualify_installed_skill_http_actions'):
            self.assertNotIn(direct, names)
        positions = dict(calls)
        self.assertLess(positions['_qualify_installed_runtime_and_trigger_boundaries'],
                        positions['_qualify_installed_authoring_journeys'])
        self.assertLess(positions['_qualify_installed_authoring_journeys'], positions['_qualify_installed_ui_static'])
        self.assertNotIn('_qualify_installed_skill_compiles', names)
        self.assertNotIn('_qualify_installed_quickstart_inputs', names)

    def test_independent_runtime_boundaries_run_once_with_the_installed_interpreter(self):
        barrier = threading.Barrier(2)
        observed, lock = [], threading.Lock()
        args = (Path('/repo'), Path('/installed/python'), Path('/isolated'))

        def execute(name):
            def run(*actual):
                self.assertEqual(actual, args)
                with lock:
                    observed.append(name)
                barrier.wait(timeout=5)
                return True
            return run

        with patch.object(package_smoke, '_qualify_installed_http_execution_boundary', side_effect=execute('runtime')), \
             patch.object(package_smoke, '_qualify_installed_release_preflight', side_effect=execute('release')):
            self.assertTrue(package_smoke._qualify_installed_runtime_boundaries(*args))
        self.assertEqual(sorted(observed), ['release', 'runtime'])

    def test_runtime_boundary_group_rejects_either_false_or_exception_result(self):
        for target in ('runtime', 'release'):
            for failure in (False, None, RuntimeError('boundary failed')):
                options = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                with self.subTest(target=target, kind=type(failure).__name__), \
                     patch.object(package_smoke, '_qualify_installed_http_execution_boundary',
                                  **(options if target == 'runtime' else {'return_value': True})) as runtime, \
                     patch.object(package_smoke, '_qualify_installed_release_preflight',
                                  **(options if target == 'release' else {'return_value': True})) as release:
                    with self.assertRaises(RuntimeError):
                        package_smoke._qualify_installed_runtime_boundaries(Path('/repo'), Path('/python'), Path('/isolated'))
                runtime.assert_called_once()
                release.assert_called_once()

    def test_runtime_boundary_failure_drains_the_admitted_release_check(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        failures = []

        def wait_for_release(*args):
            started.set()
            self.assertTrue(release.wait(timeout=5))
            return True

        def qualify():
            try:
                package_smoke._qualify_installed_runtime_boundaries(Path('/repo'), Path('/python'), Path('/isolated'))
            except Exception as error:
                failures.append(type(error).__name__)
            finally:
                done.set()

        with patch.object(package_smoke, '_qualify_installed_http_execution_boundary', return_value=False), \
             patch.object(package_smoke, '_qualify_installed_release_preflight', side_effect=wait_for_release):
            worker = threading.Thread(target=qualify)
            worker.start()
            try:
                self.assertTrue(started.wait(timeout=5))
                self.assertFalse(done.is_set())
            finally:
                release.set()
                worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['RuntimeError'])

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

    def test_independent_http_journeys_both_run_and_complete(self):
        barrier, lock = threading.Barrier(2), threading.Lock()
        observed = []
        root, executable, isolated = Path('/repo'), Path('/installed/cli'), Path('/isolated')

        def execute(name):
            def run(*args):
                self.assertEqual(args, (root, executable, isolated))
                with lock:
                    observed.append(name)
                barrier.wait(timeout=5)
                return True
            return run

        with patch.object(package_smoke, '_qualify_installed_http_assertions', side_effect=execute('assertions')), \
             patch.object(package_smoke, '_qualify_installed_skill_http_actions', side_effect=execute('actions')):
            self.assertTrue(package_smoke._qualify_installed_http_journeys(root, executable, isolated))
        self.assertEqual(set(observed), {'assertions', 'actions'})
        self.assertEqual(len(observed), 2)

    def test_failed_or_incomplete_http_journey_cannot_pass(self):
        for failure in (False, RuntimeError('HTTP assertion check failed')):
            options = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
            with self.subTest(failure=type(failure).__name__), \
                 patch.object(package_smoke, '_qualify_installed_http_assertions', **options) as assertions, \
                 patch.object(package_smoke, '_qualify_installed_skill_http_actions', return_value=True) as actions:
                with self.assertRaises(RuntimeError):
                    package_smoke._qualify_installed_http_journeys(Path('/repo'), Path('/cli'), Path('/isolated'))
            assertions.assert_called_once()
            actions.assert_called_once()

    def test_trigger_and_http_groups_preserve_three_isolated_jobs_and_arguments(self):
        root, python, console, isolated = map(Path, ('/repo', '/installed/python', '/installed/cli', '/isolated'))
        barrier, lock = threading.Barrier(3), threading.Lock()
        observed, active, peak = [], 0, 0

        def execute(name, executable):
            def run(*args):
                nonlocal active, peak
                self.assertEqual(args, (root, executable, isolated))
                with lock:
                    observed.append(name)
                    active += 1
                    peak = max(peak, active)
                try:
                    barrier.wait(timeout=5)
                    return True
                finally:
                    with lock:
                        active -= 1
            return run

        with patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', side_effect=execute('trigger', python)), \
             patch.object(package_smoke, '_qualify_installed_http_assertions', side_effect=execute('assertions', console)), \
             patch.object(package_smoke, '_qualify_installed_skill_http_actions', side_effect=execute('actions', console)):
            self.assertTrue(package_smoke._qualify_installed_trigger_http_journeys(root, python, console, isolated))
        self.assertEqual(sorted(observed), ['actions', 'assertions', 'trigger'])
        self.assertEqual((active, peak), (0, 3))

    def test_either_trigger_or_http_group_failure_cannot_qualify(self):
        for target in ('trigger', 'http'):
            for failure in (False, None, RuntimeError('child check failed')):
                options = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                trigger_options = options if target == 'trigger' else {'return_value': True}
                http_options = options if target == 'http' else {'return_value': True}
                with self.subTest(target=target, failure=type(failure).__name__), \
                     patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', **trigger_options) as trigger, \
                     patch.object(package_smoke, '_qualify_installed_http_journeys', **http_options) as http:
                    with self.assertRaises(RuntimeError):
                        package_smoke._qualify_installed_trigger_http_journeys(Path('/repo'), Path('/python'), Path('/cli'), Path('/isolated'))
                trigger.assert_called_once_with(Path('/repo'), Path('/python'), Path('/isolated'))
                http.assert_called_once_with(Path('/repo'), Path('/cli'), Path('/isolated'))

    def test_failed_trigger_group_drains_an_already_admitted_http_group(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        failures = []

        def http(*args):
            started.set()
            self.assertTrue(release.wait(timeout=5))
            return True

        def qualify():
            try:
                package_smoke._qualify_installed_trigger_http_journeys(Path('/repo'), Path('/python'), Path('/cli'), Path('/isolated'))
            except RuntimeError as error:
                failures.append(str(error))
            finally:
                done.set()

        with patch.object(package_smoke, '_qualify_installed_trigger_recovery_boundary', return_value=False), \
             patch.object(package_smoke, '_qualify_installed_http_journeys', side_effect=http):
            worker = threading.Thread(target=qualify)
            worker.start()
            try:
                self.assertTrue(started.wait(timeout=5))
                self.assertFalse(done.is_set())
            finally:
                release.set()
                worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, ['installed trigger/HTTP journey qualification failed'])
