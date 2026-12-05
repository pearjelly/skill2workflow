import json
import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler
from tests.http_fixtures import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import (
    LocalScheduleRunner,
    LocalScheduleStore,
    MAX_SCHEDULE_FILE_BYTES,
    RecurringScheduleDispatcher,
    SchedulerLeaseError,
    normalize_schedule_definition,
)
from skill2workflow.triggers import MAX_TRIGGER_INPUT_BYTES, TriggerIdempotencyError


class ScheduleTests(TestCase):
    def test_cross_kind_lock_releases_on_failed_one_shot_write(self):
        for partial in (False, True):
            with self.subTest(partial=partial), TemporaryDirectory() as tmp:
                runner = LocalScheduleRunner(Path(tmp), storage='sqlite')
                recurring = {
                    'schema_version': 'skill2workflow-schedule-0.2.0',
                    'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                                 'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                                 'missed_run_policy': 'latest'},
                    'trigger': {'input': {}},
                }
                def fail_write(path, content, partial=partial):
                    if partial:
                        path.write_bytes(b'{')
                    raise OSError('synthetic write failure')
                with patch('skill2workflow.schedules._write_schedule_document', side_effect=fail_write):
                    with self.assertRaisesRegex(OSError, 'synthetic write failure'):
                        runner.add_schedule(_schedule_definition(schedule_id='shared'))
                if partial:
                    with self.assertRaisesRegex(ValueError, 'schedule already exists'):
                        runner.recurring_store.add_with_result(recurring)
                    self.assertEqual(runner.store._schedule_path('shared').read_bytes(), b'{')
                else:
                    created, was_created = runner.recurring_store.add_with_result(recurring)
                    self.assertTrue(was_created)
                    self.assertEqual(created['schedule']['id'], 'shared')

    def test_sqlite_cross_kind_creates_serialize_in_both_orders(self):
        from skill2workflow import schedules
        for first_kind in ('one_shot', 'recurring'):
            with self.subTest(first_kind=first_kind), TemporaryDirectory() as tmp:
                root = Path(tmp)
                one_shot = LocalScheduleRunner(root, storage='sqlite')
                recurring = LocalScheduleRunner(root, storage='sqlite')
                definition = {
                    'schema_version': 'skill2workflow-schedule-0.2.0',
                    'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                                 'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                                 'missed_run_policy': 'latest'},
                    'trigger': {'input': {}},
                }
                entered, release, second_done = threading.Event(), threading.Event(), threading.Event()
                outcomes = {}
                original_write, original_exists = schedules._write_schedule_document, schedules._path_entry_exists
                def blocked_write(path, content, entered=entered, original_write=original_write, release=release):
                    entered.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError('test did not release one-shot writer')
                    return original_write(path, content)
                def blocked_exists(path, entered=entered, original_exists=original_exists, release=release):
                    value = original_exists(path)
                    entered.set()
                    if not release.wait(timeout=5):
                        raise RuntimeError('test did not release recurring writer')
                    return value
                def worker(name, operation, outcomes=outcomes, second_done=second_done):
                    try:
                        outcomes[name] = ('ok', operation())
                    except Exception as error:
                        outcomes[name] = ('error', error)
                    finally:
                        if name == 'second':
                            second_done.set()
                def one_operation(one_shot=one_shot):
                    return one_shot.add_schedule(_schedule_definition(schedule_id='shared'))

                def recurring_operation(definition=definition, recurring=recurring):
                    return recurring.recurring_store.add_with_result(definition)

                first_operation, second_operation = ((one_operation, recurring_operation) if first_kind == 'one_shot'
                                                     else (recurring_operation, one_operation))
                target, side_effect = (('_write_schedule_document', blocked_write) if first_kind == 'one_shot'
                                       else ('_path_entry_exists', blocked_exists))
                first = threading.Thread(target=worker, args=('first', first_operation), daemon=True)
                second = threading.Thread(target=worker, args=('second', second_operation), daemon=True)
                with patch.object(schedules, target, side_effect=side_effect):
                    try:
                        first.start()
                        self.assertTrue(entered.wait(timeout=3))
                        second.start()
                        finished_early = second_done.wait(timeout=0.3)
                    finally:
                        release.set()
                        first.join(timeout=5)
                        if second.ident is not None:
                            second.join(timeout=5)
                self.assertFalse(first.is_alive())
                self.assertFalse(second.is_alive())
                self.assertFalse(finished_early, 'competing creation bypassed the shared SQLite writer lock')
                self.assertEqual(outcomes['first'][0], 'ok')
                self.assertEqual(outcomes['second'][0], 'error')
                self.assertIsInstance(outcomes['second'][1], ValueError)
                self.assertIn('already exists', str(outcomes['second'][1]))
                path_exists = one_shot.store._schedule_path('shared').exists()
                with recurring.recurring_store._connection() as connection:
                    row_exists = connection.execute("select 1 from recurring_schedules where schedule_id = 'shared'").fetchone() is not None
                self.assertEqual((path_exists, row_exists), (first_kind == 'one_shot', first_kind == 'recurring'))

    def test_cross_kind_checks_do_not_treat_path_access_failure_as_absence(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp), storage='sqlite')
            recurring = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                             'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            with patch.object(Path, 'lstat', side_effect=PermissionError('synthetic path denial')):
                with self.assertRaises(PermissionError):
                    runner.get_schedule('shared')
                with self.assertRaises(PermissionError):
                    runner.add_schedule(recurring)
            with runner.recurring_store._connection() as connection:
                self.assertIsNone(connection.execute("select 1 from recurring_schedules where schedule_id = 'shared'").fetchone())

    def test_cross_kind_checks_keep_valid_lookup_and_one_shot_update_behavior(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp), storage='sqlite')
            recurring = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'recurring', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                             'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            saved = runner.add_schedule(recurring)
            self.assertEqual(runner.get_schedule('recurring'), saved)
            with self.assertRaisesRegex(ValueError, 'schedule already exists'):
                runner.add_schedule(_schedule_definition(schedule_id='recurring'))
            runner.add_schedule(_schedule_definition(schedule_id='one_shot'))
            updated = runner.add_schedule(_schedule_definition(schedule_id='one_shot', input_value={'customer_id': 'new'}))
            self.assertEqual(runner.get_schedule('one_shot'), updated)
            with self.assertRaisesRegex(ValueError, 'recurring schedule not found'):
                runner.get_schedule('missing')

    def test_dangling_one_shot_link_blocks_cross_kind_collision(self):
        if os.name != 'posix':
            self.skipTest('requires POSIX symlink support')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage='sqlite')
            path = runner.store._schedule_path('shared')
            path.symlink_to(root / 'missing-target')
            recurring = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                             'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            with self.assertRaisesRegex(ValueError, 'schedule already exists'):
                runner.add_schedule(recurring)
            with self.assertRaisesRegex(ValueError, 'schedule not found'):
                runner.get_schedule('shared')
            self.assertTrue(path.is_symlink())
            self.assertFalse((root / 'missing-target').exists())

    def test_corrupt_one_shot_lookup_and_cross_kind_add_fail_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage='sqlite')
            runner.add_schedule(_schedule_definition(schedule_id='shared'))
            path = runner.store._schedule_path('shared')
            corrupt = b'{"private-canary":'
            path.write_bytes(corrupt)
            with self.assertRaisesRegex(ValueError, 'schedule file cannot be decoded as JSON') as error:
                runner.get_schedule('shared')
            self.assertNotIn('private-canary', str(error.exception))
            recurring = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                             'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            with self.assertRaisesRegex(ValueError, 'schedule already exists'):
                runner.add_schedule(recurring)
            self.assertEqual(path.read_bytes(), corrupt)
            with runner.recurring_store._connection() as connection:
                self.assertIsNone(connection.execute("select 1 from recurring_schedules where schedule_id = 'shared'").fetchone())

    def test_corrupt_recurring_row_cannot_be_shadowed_by_one_shot_add(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = LocalScheduleRunner(root, storage='sqlite')
            recurring = {
                'schema_version': 'skill2workflow-schedule-0.2.0',
                'schedule': {'id': 'shared', 'workflow_id': 'workflow_control', 'version': '1.0.0',
                             'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 60,
                             'missed_run_policy': 'latest'},
                'trigger': {'input': {}},
            }
            runner.add_schedule(recurring)
            with runner.recurring_store._connection() as connection:
                connection.execute("update recurring_schedules set definition_json = '{' where schedule_id = 'shared'")
            with self.assertRaisesRegex(ValueError, 'schedule already exists'):
                runner.add_schedule(_schedule_definition(schedule_id='shared'))
            self.assertFalse(runner.store._schedule_path('shared').exists())
            with runner.recurring_store._connection() as connection:
                row = connection.execute("select definition_json from recurring_schedules where schedule_id = 'shared'").fetchone()
            self.assertEqual(row, ('{',))

    def test_manual_due_renews_lease_during_slow_http_trigger(self):
        self._exercise_manual_lease_during_http(force_takeover=False)

    def test_manual_due_stops_after_losing_lease_during_http_trigger(self):
        self._exercise_manual_lease_during_http(force_takeover=True)

    def test_manual_recurring_batch_stops_after_losing_lease_during_http_trigger(self):
        self._exercise_manual_lease_during_http(force_takeover=True, recurring=True)

    def test_manual_due_stops_when_lease_renewal_fails(self):
        self._exercise_manual_lease_during_http(force_takeover=False, renewal_error=True)

    def _exercise_manual_lease_during_http(self, force_takeover, recurring=False, renewal_error=False):
        entered, release, renewal_failed = threading.Event(), threading.Event(), threading.Event()
        calls, errors, results = [], [], []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                calls.append(self.path)
                entered.set()
                if not release.wait(timeout=8):
                    return
                payload = b'{"ok":true}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        worker = None
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                runner = LocalScheduleRunner(root, storage='sqlite')
                url = 'http://127.0.0.1:' + str(server.server_address[1]) + '/effect'
                workflow = _mapped_connector_workflow('1.0.0', url)
                workflow['nodes'][1]['connector']['request']['timeout_ms'] = 10000
                runner.control_plane.publish_workflow(workflow)
                if recurring:
                    for schedule_id in ('a_first', 'b_second'):
                        runner.add_schedule({
                            'schema_version': 'skill2workflow-schedule-0.2.0',
                            'schedule': {'id': schedule_id, 'workflow_id': 'workflow_control', 'version': '1.0.0',
                                         'starts_at': '2026-07-06T00:00:00Z', 'interval_seconds': 3600,
                                         'missed_run_policy': 'latest'},
                            'trigger': {'input': {'customer_id': 'test'}},
                        })
                else:
                    runner.add_schedule(_schedule_definition(schedule_id='a_first'))
                    if force_takeover or renewal_error:
                        runner.add_schedule(_schedule_definition(schedule_id='b_second'))
                competitor = RecurringScheduleDispatcher(root, owner_id='competitor', lease_seconds=10)
                def short_dispatcher(*args, **kwargs):
                    kwargs['lease_seconds'] = 2
                    return RecurringScheduleDispatcher(*args, **kwargs)
                def run():
                    try:
                        results.append(runner.run_due('2026-07-06T00:00:00Z'))
                    except Exception as error:
                        errors.append(error)
                def fail_renew(*args, **kwargs):
                    renewal_failed.set()
                    raise OSError('private-renewal-error')
                renewal_patch = (patch.object(RecurringScheduleDispatcher, 'renew', side_effect=fail_renew)
                                 if renewal_error else nullcontext())
                with patch('skill2workflow.schedules.RecurringScheduleDispatcher', side_effect=short_dispatcher), renewal_patch:
                    worker = threading.Thread(target=run, daemon=True)
                    worker.start()
                    self.assertTrue(entered.wait(timeout=5))
                    if renewal_error:
                        self.assertTrue(renewal_failed.wait(timeout=5))
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and any(
                            item.name == 'skill2workflow-manual-lease' and item.is_alive()
                            for item in threading.enumerate()
                        ):
                            time.sleep(0.01)
                        self.assertFalse(any(item.name == 'skill2workflow-manual-lease' and item.is_alive()
                                             for item in threading.enumerate()))
                    elif force_takeover:
                        with competitor.store._connection() as connection:
                            connection.execute('update scheduler_leases set expires_at = 0')
                        self.assertTrue(competitor.try_acquire(now_epoch=time.time()))
                    else:
                        time.sleep(2.3)
                        self.assertFalse(competitor.try_acquire(now_epoch=time.time()))
                    release.set()
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())
                self.assertEqual(calls, ['/effect'])
                if force_takeover or renewal_error:
                    self.assertEqual(len(errors), 1)
                    self.assertIsInstance(errors[0], SchedulerLeaseError)
                    self.assertNotIn('private-renewal-error', str(errors[0]))
                    if force_takeover:
                        self.assertTrue(competitor.has_lease(now_epoch=time.time()))
                    if recurring:
                        records = {row['schedule_id']: row for row in runner.list_dispatches()}
                        self.assertEqual(records['a_first']['status'], 'completed')
                        self.assertEqual(records['b_second']['status'], 'uncertain')
                        self.assertEqual(records['b_second']['error_type'], 'DispatchNotAdmitted')
                    else:
                        self.assertEqual(runner.get_schedule('a_first')['schedule']['status'], 'pending')
                        self.assertEqual(runner.get_schedule('b_second')['schedule']['status'], 'pending')
                        first_run_id = runner.control_plane.list_runs()[0]['run_id']
                        if force_takeover:
                            competitor.release()
                        replay = runner.run_due('2026-07-06T00:00:00Z')
                        by_schedule = {item['schedule_id']: item for item in replay['runs']}
                        self.assertEqual(by_schedule['a_first']['run_id'], first_run_id)
                        self.assertEqual(len(calls), 2)
                        self.assertEqual(len(runner.control_plane.list_runs()), 2)
                else:
                    self.assertEqual(errors, [])
                    self.assertEqual(results[0]['count'], 1)
                    self.assertEqual(runner.get_schedule('a_first')['schedule']['status'], 'completed')
        finally:
            release.set()
            if worker is not None:
                worker.join(timeout=5)
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=3)

    def test_one_shot_fifo_write_or_swapped_file_fails_without_blocking(self):
        if not hasattr(os, 'mkfifo') or not hasattr(os, 'O_NONBLOCK'):
            self.skipTest('requires POSIX FIFO and nonblocking open')
        from skill2workflow import schedules
        program = '''
import json, os, sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
from skill2workflow.schedules import LocalScheduleStore
root = Path(sys.argv[2]); mode = sys.argv[3]
store = LocalScheduleStore(root)
definition = json.loads(sys.argv[4])
path = store._schedule_path('schedule_daily_report')
if mode == 'fifo':
    os.mkfifo(path, 0o600)
else:
    path.write_text('{}', encoding='utf-8')
    original_stat = Path.stat
    changed = [False]
    reader = [None]
    def swap_after_stat(self, *args, **kwargs):
        result = original_stat(self, *args, **kwargs)
        if self == path and not changed[0]:
            changed[0] = True
            os.unlink(path)
            os.mkfifo(path, 0o600)
            if mode == 'swap_reader':
                reader[0] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        return result
try:
    if mode == 'fifo':
        store.save(definition)
    else:
        with patch.object(Path, 'stat', swap_after_stat):
            store.save(definition)
except ValueError as error:
    assert str(error) == 'schedule file must be a regular file'
else:
    raise AssertionError('FIFO write was accepted')
assert path.exists()
if mode == 'swap_reader':
    assert os.read(reader[0], 1) == b''
    os.close(reader[0])
source = root / 'definition.json'
source.write_text(json.dumps(definition), encoding='utf-8')
output, error = StringIO(), StringIO()
with redirect_stdout(output), redirect_stderr(error):
    status = main(['schedule-add', str(source), '--state-dir', str(root)])
assert status == 1, status
assert error.getvalue().strip() == 'schedule file must be a regular file'
'''
        with TemporaryDirectory() as tmp:
            for mode in ('fifo', 'swap', 'swap_reader'):
                with self.subTest(mode=mode):
                    child = subprocess.run(
                        [sys.executable, '-c', program, str(Path(schedules.__file__).resolve().parent.parent),
                         str(Path(tmp) / mode), mode, json.dumps(_schedule_definition())],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(child.returncode, 0, child.stderr)

    def test_one_shot_write_preserves_inode_permissions_and_links(self):
        if os.name != 'posix':
            self.skipTest('requires POSIX links and permissions')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = LocalScheduleStore(root)
            store.save(_schedule_definition())
            path = store._schedule_path('schedule_daily_report')
            path.chmod(0o640)
            target = root / 'target.json'
            hardlink = root / 'hardlink.json'
            path.rename(target)
            os.link(target, hardlink)
            path.symlink_to(target)
            before = target.stat()
            saved = store.save(_schedule_definition(input_value={'customer_id': 'updated'}))
            after = target.stat()
            self.assertTrue(path.is_symlink())
            self.assertEqual((after.st_dev, after.st_ino, after.st_uid, after.st_gid, after.st_mode),
                             (before.st_dev, before.st_ino, before.st_uid, before.st_gid, before.st_mode))
            self.assertEqual(json.loads(hardlink.read_text(encoding='utf-8')), saved)
            self.assertEqual(store.get_schedule('schedule_daily_report'), saved)

    def test_fifo_at_post_trigger_save_keeps_sqlite_receipt_for_manual_recovery(self):
        if not hasattr(os, 'mkfifo') or not hasattr(os, 'O_NONBLOCK'):
            self.skipTest('requires POSIX FIFO and nonblocking open')
        from skill2workflow.schedules import _write_schedule_document
        server = _ConnectorTestServer()
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                control = LocalControlPlane(root, storage='sqlite')
                control.publish_workflow(_mapped_connector_workflow(version='1.0.0', url=server.url))
                runner = LocalScheduleRunner(root, storage='sqlite')
                runner.add_schedule(_schedule_definition())
                path = runner.store._schedule_path('schedule_daily_report')
                original = path.read_bytes()
                def replace_after_trigger(destination, serialized):
                    destination.unlink()
                    os.mkfifo(destination, 0o600)
                    _write_schedule_document(destination, serialized)
                with patch('skill2workflow.schedules._write_schedule_document', side_effect=replace_after_trigger):
                    with self.assertRaisesRegex(ValueError, 'schedule file must be a regular file'):
                        runner.run_due('2026-07-06T00:00:00Z')
                self.assertEqual(len(server.requests), 1)
                first_run = control.list_runs()[0]['run_id']
                path.unlink()
                path.write_bytes(original)
                replay = LocalScheduleRunner(root, storage='sqlite').run_due('2026-07-06T00:00:00Z')
                self.assertEqual(replay['runs'][0]['run_id'], first_run)
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(len(control.list_runs()), 1)
                self.assertEqual(runner.get_schedule('schedule_daily_report')['schedule']['status'], 'completed')
        finally:
            server.close()

    def test_one_shot_fifo_or_swapped_file_fails_without_blocking(self):
        if not hasattr(os, 'mkfifo') or not hasattr(os, 'O_NONBLOCK'):
            self.skipTest('requires POSIX FIFO and nonblocking open')
        from skill2workflow import schedules
        program = '''
import os, sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from skill2workflow.cli import main
from skill2workflow.schedules import _read_schedule_document
path = Path(sys.argv[2])
mode = sys.argv[3]
path.parent.mkdir(parents=True)
if mode == 'fifo':
    os.mkfifo(path, 0o600)
else:
    path.write_text('{}', encoding='utf-8')
    original_stat = Path.stat
    changed = [False]
    def swap_after_stat(self, *args, **kwargs):
        result = original_stat(self, *args, **kwargs)
        if self == path and not changed[0]:
            changed[0] = True
            os.unlink(path)
            os.mkfifo(path, 0o600)
        return result
try:
    if mode == 'fifo':
        _read_schedule_document(path)
    else:
        with patch.object(Path, 'stat', swap_after_stat):
            _read_schedule_document(path)
except ValueError as error:
    assert str(error) == 'schedule file must be a regular file'
else:
    raise AssertionError('non-regular file was accepted')
for command in (['schedules'], ['schedule-run-due', '--now', '2026-07-06T00:00:00Z']):
    output, error = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(error):
        status = main(command + ['--state-dir', str(path.parent.parent)])
    assert status == 1, status
    assert error.getvalue().strip() == 'schedule file must be a regular file'
'''
        with TemporaryDirectory() as tmp:
            for mode in ('fifo', 'swap'):
                with self.subTest(mode=mode):
                    child = subprocess.run(
                        [sys.executable, '-c', program, str(Path(schedules.__file__).resolve().parent.parent),
                         str(Path(tmp) / mode / 'schedules' / (mode + '.json')), mode],
                        capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(child.returncode, 0, child.stderr)

    def test_one_shot_read_continues_to_follow_regular_file_symlinks(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = LocalScheduleStore(root)
            saved = store.save(_schedule_definition())
            path = store._schedule_path('schedule_daily_report')
            target = root / 'schedule-target'
            path.rename(target)
            path.symlink_to(target)
            self.assertEqual(store.get_schedule('schedule_daily_report'), saved)
            self.assertEqual(store.list_schedules(), [saved])

    def test_corrupt_one_shot_documents_fail_closed_without_source_details(self):
        corruptions = [
            b'{"private-canary":',
            b'{"private-canary":"\xff"}',
            b'[' * 200000 + b'"private-canary"' + b']' * 200000,
        ]
        limit = getattr(sys, 'get_int_max_str_digits', lambda: 0)()
        if limit and limit + 30 < MAX_SCHEDULE_FILE_BYTES:
            corruptions.append(b'{"private-canary":' + b'9' * (limit + 1) + b'}')
        for raw in corruptions:
            with self.subTest(kind=raw[:20]), TemporaryDirectory() as tmp:
                root = Path(tmp)
                control = LocalControlPlane(root, storage='sqlite')
                control.publish_workflow(_workflow(version='1.0.0'))
                runner = LocalScheduleRunner(root, storage='sqlite')
                runner.add_schedule(_schedule_definition())
                corrupt = root / 'schedules' / 'broken.json'
                corrupt.write_bytes(raw)
                operations = (
                    lambda runner=runner: runner.store.get_schedule('broken'),
                    runner.store.list_schedules,
                    lambda runner=runner: runner.list_schedules_bounded(1),
                    lambda runner=runner: runner.run_due('2026-07-06T00:00:00Z'),
                )
                for operation in operations:
                    with self.assertRaises(ValueError) as caught:
                        operation()
                    self.assertEqual(str(caught.exception), 'schedule file cannot be decoded as JSON')
                    self.assertIsNone(caught.exception.__cause__)
                    self.assertNotIn('private-canary', str(caught.exception))
                self.assertEqual(control.list_runs(), [])
                self.assertEqual(corrupt.read_bytes(), raw)

    def test_unresolved_trigger_claim_blocks_one_shot_retry_without_second_effect(self):
        server = _ConnectorTestServer()
        try:
            with TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                control = LocalControlPlane(state_dir, storage='sqlite')
                control.publish_workflow(_mapped_connector_workflow(version='1.0.0', url=server.url))
                runner = LocalScheduleRunner(state_dir, storage='sqlite')
                runner.add_schedule(_schedule_definition())
                with patch.object(runner.control_plane.store, 'complete_trigger_idempotency',
                                  side_effect=OSError('synthetic-ledger-failure')):
                    with self.assertRaisesRegex(OSError, 'synthetic-ledger-failure'):
                        runner.run_due('2026-07-06T00:00:00Z')
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(len(control.list_runs()), 1)
                restarted = LocalScheduleRunner(state_dir, storage='sqlite')
                self.assertEqual(restarted.get_schedule('schedule_daily_report')['schedule']['status'], 'pending')
                with self.assertRaisesRegex(TriggerIdempotencyError, 'unresolved outcome'):
                    restarted.run_due('2026-07-06T00:00:00Z')
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(len(control.list_runs()), 1)
                self.assertEqual(restarted.get_schedule('schedule_daily_report')['schedule']['status'], 'pending')
        finally:
            server.close()

    def test_one_shot_retry_after_schedule_save_failure_respects_storage_boundary(self):
        for storage in ('sqlite', 'json'):
            with self.subTest(storage=storage):
                server = _ConnectorTestServer()
                try:
                    with TemporaryDirectory() as tmp:
                        state_dir = Path(tmp)
                        control = LocalControlPlane(state_dir, storage=storage)
                        control.publish_workflow(_mapped_connector_workflow(version='1.0.0', url=server.url))
                        runner = LocalScheduleRunner(state_dir, storage=storage)
                        runner.add_schedule(_schedule_definition())
                        with patch.object(runner.store, 'save', side_effect=OSError('synthetic-save-failure')):
                            with self.assertRaisesRegex(OSError, 'synthetic-save-failure'):
                                runner.run_due('2026-07-06T00:00:00Z')
                        before = control.list_runs()
                        self.assertEqual(len(before), 1)
                        self.assertEqual(len(server.requests), 1)
                        restarted = LocalScheduleRunner(state_dir, storage=storage)
                        self.assertEqual(restarted.get_schedule('schedule_daily_report')['schedule']['status'], 'pending')
                        replay = restarted.run_due('2026-07-06T00:00:00Z')
                        after = control.list_runs()
                        self.assertEqual(replay['count'], 1)
                        self.assertEqual(restarted.get_schedule('schedule_daily_report')['schedule']['status'], 'completed')
                        if storage == 'sqlite':
                            self.assertEqual(len(server.requests), 1)
                            self.assertEqual(len(after), 1)
                            self.assertEqual(replay['runs'][0]['run_id'], before[0]['run_id'])
                        else:
                            self.assertEqual(len(server.requests), 2)
                            self.assertEqual(len(after), 2)
                            self.assertNotEqual(replay['runs'][0]['run_id'], before[0]['run_id'])
                finally:
                    server.close()

    def test_ascii_one_shot_id_at_default_key_byte_limit_runs_with_sqlite(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage='sqlite')
            control.publish_workflow(_workflow(version='1.0.0'))
            runner = LocalScheduleRunner(state_dir, storage='sqlite')
            runner.add_schedule(_schedule_definition(schedule_id='a' * 102))
            result = runner.run_due('2026-07-06T00:00:00Z')
            self.assertEqual(result['count'], 1)
            self.assertEqual(len(result['runs'][0]['idempotency_key'].encode('utf-8')), 128)
            self.assertEqual(runner.get_schedule('a' * 102)['schedule']['status'], 'completed')

    def test_normalize_schedule_definition_accepts_one_shot_trigger_template(self):
        schedule = normalize_schedule_definition(
            {
                "schema_version": "skill2workflow-schedule-0.1.0",
                "schedule": {
                    "id": "schedule_daily_report",
                    "workflow_id": "workflow_control",
                    "version": "1.0.0",
                    "run_at": "2026-07-06T00:00:00Z",
                },
                "trigger": {
                    "input": {
                        "customer_id": "customer_123",
                        "priority": "high",
                    }
                },
            }
        )

        self.assertEqual(schedule["schema_version"], "skill2workflow-schedule-0.1.0")
        self.assertEqual(
            schedule["schedule"],
            {
                "id": "schedule_daily_report",
                "workflow_id": "workflow_control",
                "version": "1.0.0",
                "run_at": "2026-07-06T00:00:00+00:00",
                "enabled": True,
                "status": "pending",
                "last_run_at": "",
                "last_run_id": "",
                "last_trigger_id": "",
            },
        )
        self.assertEqual(
            schedule["trigger"],
            {
                "source": "local-schedule:schedule_daily_report",
                "idempotency_key": "schedule_daily_report:2026-07-06T00:00:00+00:00",
                "input": {
                    "customer_id": "customer_123",
                    "priority": "high",
                },
            },
        )

    def test_normalize_schedule_definition_rejects_invalid_contracts(self):
        with self.assertRaisesRegex(ValueError, "schedule definition must be a JSON object"):
            normalize_schedule_definition([])
        with self.assertRaisesRegex(ValueError, "schedule.id is required"):
            normalize_schedule_definition(
                {
                    "schema_version": "skill2workflow-schedule-0.1.0",
                    "schedule": {"workflow_id": "workflow_control", "version": "1.0.0", "run_at": "2026-07-06T00:00:00Z"},
                }
            )

        with self.assertRaisesRegex(ValueError, "schedule trigger input exceeds"):
            normalize_schedule_definition(
                {
                    "schema_version": "skill2workflow-schedule-0.1.0",
                    "schedule": {
                        "id": "schedule_daily_report",
                        "workflow_id": "workflow_control",
                        "version": "1.0.0",
                        "run_at": "2026-07-06T00:00:00Z",
                    },
                    "trigger": {"input": {"payload": "x" * MAX_TRIGGER_INPUT_BYTES}},
                }
            )
        with self.assertRaisesRegex(ValueError, "schedule.run_at must be an ISO-8601 timestamp"):
            normalize_schedule_definition(
                {
                    "schema_version": "skill2workflow-schedule-0.1.0",
                    "schedule": {
                        "id": "schedule_daily_report",
                        "workflow_id": "workflow_control",
                        "version": "1.0.0",
                        "run_at": "tomorrow",
                    },
                }
            )
        with self.assertRaisesRegex(ValueError, "schedule trigger input must be a JSON object"):
            normalize_schedule_definition(
                {
                    "schema_version": "skill2workflow-schedule-0.1.0",
                    "schedule": {
                        "id": "schedule_daily_report",
                        "workflow_id": "workflow_control",
                        "version": "1.0.0",
                        "run_at": "2026-07-06T00:00:00Z",
                    },
                    "trigger": {"input": []},
                }
            )

    def test_schedule_store_persists_json_documents_under_state_dir(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = LocalScheduleStore(state_dir)

            saved = store.save(_schedule_definition())
            loaded = LocalScheduleStore(state_dir).list_schedules()

        self.assertEqual(saved["schedule"]["id"], "schedule_daily_report")
        self.assertEqual([item["schedule"]["id"] for item in loaded], ["schedule_daily_report"])
        self.assertEqual(loaded[0]["trigger"]["input"], {"customer_id": "customer_123"})

    def test_one_shot_schedule_file_reads_reject_oversized_documents(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = LocalScheduleStore(state_dir)
            store.save(_schedule_definition(schedule_id="oversized"))
            path = state_dir / "schedules" / "oversized.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["unused_metadata"] = "x" * MAX_SCHEDULE_FILE_BYTES
            path.write_text(json.dumps(document), encoding="utf-8")
            runner = LocalScheduleRunner(state_dir)

            operations = (
                lambda: store.get_schedule("oversized"),
                store.list_schedules,
                lambda: runner.list_schedules_bounded(1),
                lambda: runner.list_due_schedules("2026-07-06T00:00:00Z", max_items=1),
            )
            for operation in operations:
                with self.assertRaisesRegex(ValueError, "schedule file exceeds"):
                    operation()

            path.write_text(json.dumps(_schedule_definition(schedule_id="oversized")), encoding="utf-8")
            real_fstat = os.fstat
            def grow_after_stat(descriptor):
                details = real_fstat(descriptor)
                path.write_bytes(b"x" * (MAX_SCHEDULE_FILE_BYTES + 1))
                return details
            with patch('skill2workflow.schedules.os.fstat', side_effect=grow_after_stat):
                with self.assertRaisesRegex(ValueError, "schedule file exceeds"):
                    store.get_schedule("oversized")

    def test_bounded_local_schedule_inventory_is_newest_compact_and_value_free(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = LocalScheduleStore(state_dir)
            store.save(_schedule_definition(schedule_id="schedule_old", run_at="2026-07-06T00:00:00Z"))
            store.save(
                _schedule_definition(
                    schedule_id="schedule_new",
                    run_at="2026-07-07T00:00:00Z",
                    input_value={"private": "must-not-be-in-bounded-view"},
                )
            )
            inventory = LocalScheduleRunner(state_dir).list_schedules_bounded(1)

        self.assertEqual(inventory["schema_version"], "skill2workflow-local-schedule-list-0.1.0")
        self.assertEqual(inventory["summary"]["total"], 2)
        self.assertEqual(inventory["window"], {"max_items": 1, "total": 2, "returned": 1, "truncated": True})
        self.assertEqual(inventory["schedules"][0]["schedule_id"], "schedule_new")
        self.assertNotIn("trigger", inventory["schedules"][0])
        self.assertNotIn("must-not-be-in-bounded-view", json.dumps(inventory))

        for limit in (0, -1, 1001, True, "2"):
            with self.assertRaisesRegex(ValueError, "schedule list limit"):
                LocalScheduleRunner(state_dir).list_schedules_bounded(limit)

    def test_runner_selects_due_schedules_without_wall_clock_waiting(self):
        with TemporaryDirectory() as tmp:
            runner = LocalScheduleRunner(Path(tmp))
            runner.add_schedule(_schedule_definition())

            before = runner.list_due_schedules("2026-07-05T23:59:59Z")
            due = runner.list_due_schedules("2026-07-06T00:00:00Z")

        self.assertEqual(before, [])
        self.assertEqual([item["schedule"]["id"] for item in due], ["schedule_daily_report"])

    def test_runner_executes_due_schedules_through_trigger_boundary(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0"))
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(_schedule_definition())

            result = runner.run_due("2026-07-06T00:00:00Z")
            second_result = runner.run_due("2026-07-06T00:00:01Z")
            stored_schedule = runner.get_schedule("schedule_daily_report")
            run_detail = control.get_run(result["runs"][0]["run_id"])
            started_event = control.list_audit_events(run_id=result["runs"][0]["run_id"], event_type="run_started")[0]

        self.assertEqual(result["count"], 1)
        self.assertEqual(second_result["count"], 0)
        self.assertEqual(result["runs"][0]["schedule_id"], "schedule_daily_report")
        self.assertEqual(result["runs"][0]["source"], "local-schedule:schedule_daily_report")
        self.assertEqual(run_detail["context"]["input"], {"customer_id": "customer_123"})
        self.assertEqual(run_detail["context"]["trigger"]["source"], "local-schedule:schedule_daily_report")
        self.assertEqual(started_event["trigger_source"], "local-schedule:schedule_daily_report")
        self.assertEqual(started_event["input_keys"], ["customer_id"])
        self.assertNotIn("input", started_event)
        self.assertEqual(stored_schedule["schedule"]["status"], "completed")
        self.assertEqual(stored_schedule["schedule"]["last_run_id"], result["runs"][0]["run_id"])
        self.assertEqual(stored_schedule["schedule"]["last_trigger_id"], result["runs"][0]["trigger_id"])

    def test_runner_can_bound_one_shot_due_batch_without_consuming_remaining_schedules(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0"))
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(_schedule_definition(schedule_id="schedule_a"))
            runner.add_schedule(_schedule_definition(schedule_id="schedule_b"))

            result = runner.run_due("2026-07-06T00:00:00Z", max_items=1)
            remaining = runner.list_due_schedules("2026-07-06T00:00:00Z")

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["window"], {
            "max_items": 1,
            "processed": 1,
            "budget_exhausted": True,
        })
        self.assertEqual([item["schedule"]["id"] for item in remaining], ["schedule_b"])

        for invalid in (0, -1, 101, True, "1"):
            with self.assertRaisesRegex(ValueError, "schedule run limit"):
                runner.run_due("2026-07-06T00:00:00Z", max_items=invalid)

    def test_bounded_due_selection_is_timestamp_ordered_without_materializing_paths(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            runner = LocalScheduleRunner(state_dir)
            runner.add_schedule(
                _schedule_definition(
                    schedule_id="schedule_later",
                    run_at="2026-07-06T00:00:02Z",
                )
            )
            runner.add_schedule(
                _schedule_definition(
                    schedule_id="schedule_earlier",
                    run_at="2026-07-06T00:00:01Z",
                )
            )

            with patch(
                "builtins.sorted",
                side_effect=AssertionError("bounded due discovery materialized paths"),
            ):
                due = runner.list_due_schedules(
                    "2026-07-06T00:00:02Z", max_items=1
                )

        self.assertEqual([item["schedule"]["id"] for item in due], ["schedule_earlier"])

    def test_bounded_schedule_inventory_does_not_sort_directory_entries(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            runner = LocalScheduleRunner(state_dir)
            runner.add_schedule(_schedule_definition(schedule_id="schedule_a"))
            runner.add_schedule(_schedule_definition(schedule_id="schedule_b"))

            import builtins

            original_sorted = builtins.sorted

            def reject_path_sort(iterable, *args, **kwargs):
                values = list(iterable)
                if values and isinstance(values[0], Path):
                    raise AssertionError("bounded schedule inventory sorted paths")
                return original_sorted(values, *args, **kwargs)

            with patch(
                "builtins.sorted",
                side_effect=reject_path_sort,
            ):
                inventory = runner.list_schedules_bounded(1)

        self.assertEqual(inventory["summary"]["total"], 2)
        self.assertEqual(inventory["window"]["returned"], 1)

    def test_runner_resolves_a_promoted_version_alias(self):
        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            control = LocalControlPlane(state_dir, storage="sqlite")
            control.publish_workflow(_workflow(version="1.0.0"))
            control.publish_workflow(_workflow(version="2.0.0"))
            control.promote_workflow("workflow_control", "2.0.0", alias="production")
            definition = _schedule_definition()
            definition["schedule"]["version"] = "production"
            runner = LocalScheduleRunner(state_dir, storage="sqlite")
            runner.add_schedule(definition)

            result = runner.run_due("2026-07-06T00:00:00Z")

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["runs"][0]["workflow_version"], "2.0.0")

    def test_runner_maps_schedule_input_into_connector_body(self):
        server = _ConnectorTestServer()

        try:
            with TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                control = LocalControlPlane(state_dir, storage="sqlite")
                control.publish_workflow(_mapped_connector_workflow(version="1.0.0", url=server.url))
                runner = LocalScheduleRunner(state_dir, storage="sqlite")
                runner.add_schedule(_schedule_definition())

                result = runner.run_due("2026-07-06T00:00:00Z")
                completed_events = control.list_audit_events(
                    run_id=result["runs"][0]["run_id"],
                    event_type="connector_completed",
                )
        finally:
            server.close()

        self.assertEqual(result["count"], 1)
        self.assertEqual(server.requests[0]["body"], {"source": "schedule", "customer_id": "customer_123"})
        self.assertEqual(completed_events[0]["input_mapping_status"], "applied")
        self.assertEqual(completed_events[0]["input_mapping_keys"], ["customer_id"])


def _schedule_definition(
    schedule_id="schedule_daily_report",
    run_at="2026-07-06T00:00:00Z",
    input_value=None,
):
    if input_value is None:
        input_value = {"customer_id": "customer_123"}
    return {
        "schema_version": "skill2workflow-schedule-0.1.0",
        "schedule": {
            "id": schedule_id,
            "workflow_id": "workflow_control",
            "version": "1.0.0",
            "run_at": run_at,
        },
        "trigger": {
            "input": {
                **input_value,
            }
        },
    }


def _workflow(version: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_control",
            "name": "control",
            "version": version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "end"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [{"id": "edge_start_end", "from": "start", "to": "end", "label": "next"}],
    }


def _mapped_connector_workflow(version: str, url: str):
    return {
        "schema_version": "0.1.0",
        "workflow": {
            "id": "workflow_control",
            "name": "control",
            "version": version,
            "status": "draft",
        },
        "entry": "start",
        "nodes": [
            {"id": "start", "type": "start", "title": "Start", "on_success": "call_api"},
            {
                "id": "call_api",
                "type": "tool_call",
                "title": "Call API",
                "connector": {
                    "id": "http",
                    "kind": "http",
                    "request": {
                        "method": "POST",
                        "url": url,
                        "headers": {"Content-Type": "application/json"},
                        "body": {"source": "schedule"},
                        "input_mapping": [
                            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
                        ],
                        "timeout_ms": 2000,
                    },
                },
                "on_success": "end",
                "on_failure": "failure",
            },
            {"id": "failure", "type": "failure", "title": "Failure"},
            {"id": "end", "type": "end", "title": "End"},
        ],
        "edges": [
            {"id": "edge_start_call", "from": "start", "to": "call_api", "label": "next"},
            {"id": "edge_call_end", "from": "call_api", "to": "end", "label": "next"},
            {"id": "edge_call_failure", "from": "call_api", "to": "failure", "label": "failure"},
        ],
    }


class _ConnectorRequestHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw_body) if raw_body else None
        self.server.requests.append({"body": body})
        payload = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


class _ConnectorTestServer:
    def __init__(self):
        self._server = HTTPServer(("127.0.0.1", 0), _ConnectorRequestHandler)
        self._server.requests = []
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/connector"

    @property
    def requests(self):
        return self._server.requests

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
