import json
import os
import sqlite3
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import dashboard
from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.executor import LocalExecutor
from skill2workflow.quickstart import initialize_quickstart_workspace
from skill2workflow.sqlite_lock_probe import _wal_writer
from skill2workflow.storage import SqliteControlStore, SqliteRunStore
from tests.test_approval_preconditions import _approve_in_wal_writer, _control, _sequence, _service
from tests.test_executor import _AdvancingConnectorRuntime, _TestClock, _approval_workflow, _http_connector_workflow
from skill2workflow.service_client import ServiceActionError, fetch_run_detail


PRIVATE = 'private-local-review-canary'


def _inspect(root, run_id, *extra):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(['control-run', run_id, '--state-dir', str(root), '--storage', 'sqlite', *extra])
    return status, output.getvalue(), errors.getvalue()


def _files(root):
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob('*') if path.is_file()}


def _page(root, *extra):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        status = main(['control-run-page', '--state-dir', str(root), *extra])
    return status, output.getvalue(), errors.getvalue()


def _page_run(name, *, workflow='workflow_review', status='waiting', node='review'):
    return {'run_id': 'run_' + name, 'workflow_id': workflow, 'workflow_version': '0.1.0',
            'status': status, 'current_node': node, 'events': [],
            'context': {'input': PRIVATE}, 'node_results': {'private': {'output': PRIVATE}}}


def _commit_page_run(_connection, root):
    SqliteRunStore(root).save(_page_run('after'))


class LocalRunReviewTests(TestCase):
    def test_redacted_detail_marks_each_deadline_without_exposing_its_payload(self):
        for storage in ('sqlite', 'json'):
            for code in ('workflow_timeout', 'execution_timeout', 'node_timeout'):
                with self.subTest(storage=storage, code=code), TemporaryDirectory() as directory:
                    root = Path(directory)
                    clock = _TestClock()
                    connector = _AdvancingConnectorRuntime(clock, milliseconds=10)
                    control = LocalControlPlane(root, storage=storage)
                    control.executor = LocalExecutor(root, storage=storage, clock=clock, connector_runtime=connector)
                    if code == 'workflow_timeout':
                        workflow = _approval_workflow()
                        workflow['policies'] = {'workflow_timeout_ms': 5}
                    else:
                        workflow = _http_connector_workflow('https://unused.invalid')
                        if code == 'execution_timeout':
                            workflow['policies'] = {'default_timeout_ms': 5}
                        else:
                            workflow['nodes'][1]['timeout_ms'] = 5
                    state = control.executor.run(workflow, context={'input': PRIVATE})
                    if code == 'workflow_timeout':
                        self.assertEqual(state['status'], 'waiting')
                        clock.advance(5)
                        state = control.executor.resume(state['run_id'], approved=True)
                    self.assertEqual((state['status'], state['events'][-1]['error_code']), ('failed', code))
                    if storage == 'sqlite':
                        status, output, errors = _inspect(root, state['run_id'], '--redacted')
                        self.assertEqual((status, errors), (0, ''))
                        detail = json.loads(output)
                    else:
                        detail = dashboard.build_run_detail_from_control(control, state['run_id'])
                        output = json.dumps(detail)
                    event = detail['events'][-1]
                    node = detail['run']['node_overlays'][event['node_id']]
                    self.assertEqual(event['type'], 'run_failed')
                    self.assertTrue(event['has_error'])
                    self.assertTrue(node['has_error'])
                    self.assertFalse(detail['run']['node_overlays']['start']['has_error'])
                    self.assertNotIn(PRIVATE, output)
                    self.assertNotIn(code, output)
                    self.assertNotIn('timeout_ms', output)
                    self.assertEqual(control.get_run(state['run_id']), state)

    def test_redacted_detail_does_not_treat_rejection_or_unknown_error_code_as_deadline(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            control, _, waiting = _control(root)
            state = control.resume_published_run(waiting['run_id'], approved=False)
            self.assertEqual(state['status'], 'failed')
            state['events'][-1]['error_code'] = PRIVATE
            control.executor.store.save(state)
            status, output, errors = _inspect(root, state['run_id'], '--redacted')
            self.assertEqual((status, errors), (0, ''))
            detail = json.loads(output)
            decision = next(event for event in detail['events'] if event['type'] == 'human_gate_resumed')
            self.assertFalse(decision['approved'])
            self.assertFalse(decision['has_error'])
            self.assertFalse(detail['events'][-1]['has_error'])
            self.assertFalse(detail['run']['node_overlays'][state['current_node']]['has_error'])
            self.assertNotIn(PRIVATE, output)

    def test_authenticated_detail_marks_waiting_deadline_swept_by_service(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, waiting, config):
            # Simulate an elapsed configured deadline on the fixture's waiting run.
            waiting['execution']['workflow_timeout_ms'] = 5
            waiting['execution']['workflow_deadline_at'] = '2026-08-13T00:00:00+00:00'
            service.control_plane.executor.store.save(waiting)
            service.control_plane.expire_workflow_deadlines(now='2026-08-13T00:00:01+00:00')
            host, port = service.server_address
            detail = fetch_run_detail('http://{}:{}'.format(host, port), config.auth_token_file, waiting['run_id'])
            self.assertEqual(detail['run']['status'], 'failed')
            self.assertTrue(detail['events'][-1]['has_error'])
            self.assertTrue(detail['run']['node_overlays']['gate_one']['has_error'])
            self.assertNotIn('workflow_timeout', json.dumps(detail))
            self.assertEqual(runtime.calls, [])

    def test_local_run_page_filters_and_paginates_without_control_plane_or_full_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = SqliteRunStore(root)
            for run in (_page_run('first'), _page_run('second'), _page_run('third'),
                        _page_run('completed', status='completed'),
                        _page_run('other', workflow='workflow_other')):
                store.save(run)
            with store._connection() as connection:
                connection.execute('update runs set updated_at = ?, state_json = ?',
                                   ('2026-11-11T00:00:00+00:00', PRIVATE))
            before = _files(root)
            args = ('--status', 'waiting', '--workflow-id', 'workflow_review', '--max-items', '2')
            with patch('skill2workflow.cli.LocalControlPlane', side_effect=AssertionError('control created')), \
                 patch.object(SqliteRunStore, '_initialize', side_effect=AssertionError('store initialized')), \
                 patch('skill2workflow.dashboard.SqliteControlStore', side_effect=AssertionError('audit opened')):
                status, output, errors = _page(root, *args)
                self.assertEqual((status, errors), (0, ''))
                first = json.loads(output)
                cursor = first['window']['next_cursor']
                self.assertIsInstance(cursor, str)
                next_status, next_output, next_errors = _page(root, *args, '--cursor', cursor)
            self.assertEqual((next_status, next_errors), (0, ''))
            second = json.loads(next_output)
            self.assertEqual(first['schema_version'], 'skill2workflow-run-list-0.2.0')
            self.assertEqual(first['filters'], {'status': 'waiting', 'workflow_id': 'workflow_review'})
            self.assertEqual(first['summary']['total'], 3)
            self.assertEqual(first['summary']['status_counts']['waiting'], 3)
            self.assertEqual([run['run_id'] for run in first['runs']], ['run_second', 'run_third'])
            self.assertEqual([run['run_id'] for run in second['runs']], ['run_first'])
            self.assertEqual(second['summary'], first['summary'])
            self.assertEqual(second['window'], {'max_items': 2, 'total': 3, 'returned': 1,
                                               'has_more': False, 'next_cursor': None})
            self.assertNotIn(PRIVATE, output + next_output)
            self.assertEqual(_files(root), before)

    def test_local_run_page_refuses_invalid_and_unavailable_state_without_creating_it(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'missing'
            for args in ((), ('--cursor', PRIVATE + '!'), ('--status', PRIVATE), ('--max-items', '101')):
                with self.subTest(args=args):
                    self.assertEqual(_page(root, *args), (1, '', 'local run page unavailable\n'))
                    self.assertFalse(root.exists())
            store = SqliteRunStore(root)
            store.db_path.write_text(PRIVATE, encoding='utf-8')
            before = _files(root)
            self.assertEqual(_page(root), (1, '', 'local run page unavailable\n'))
            self.assertEqual(_files(root), before)

    def test_local_run_page_caps_printed_bytes_without_partial_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = SqliteRunStore(root)
            for index in range(100):
                store.save(_page_run(str(index), node='界' * 256))
            self.assertEqual(_page(root), (1, '', 'local run page unavailable\n'))
            status, output, errors = _page(root, '--max-items', '2')
            self.assertEqual((status, errors), (0, ''))
            self.assertEqual(json.loads(output)['window']['returned'], 2)

    def test_local_run_page_keeps_rows_and_counts_in_one_wal_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            writer = SqliteRunStore(root)
            writer.save(_page_run('before'))
            original, changed = SqliteRunStore._connection, []

            @contextmanager
            def during_read(store):
                with original(store) as connection:
                    if store.read_only:
                        def insert_between_queries(sql):
                            if 'group by status' in sql.lower() and not changed:
                                commit(root)
                                changed.append(True)
                        connection.set_trace_callback(insert_between_queries)
                    yield connection

            with _wal_writer(writer.db_path, _commit_page_run) as commit:
                with patch.object(SqliteRunStore, '_connection', new=during_read):
                    status, output, errors = _page(root, '--status', 'waiting')
                self.assertEqual((status, errors, changed), (0, '', [True]))
                page = json.loads(output)
                self.assertEqual(page['summary']['total'], 1)
                self.assertEqual(page['summary']['status_counts']['waiting'], 1)
                self.assertEqual([run['run_id'] for run in page['runs']], ['run_before'])
                self.assertEqual(json.loads(_page(root)[1])['summary']['total'], 2)

    def test_divergent_sqlite_projection_metadata_refuses_local_review(self):
        for damage in ('summary_status', 'summary_node', 'summary_workflow', 'summary_version',
                       'payload_type', 'payload_node', 'payload_timestamp', 'indexed_type',
                       'indexed_node', 'indexed_timestamp', 'missing_summary', 'missing_run'):
            with self.subTest(damage=damage), TemporaryDirectory() as directory:
                root = Path(directory)
                control, _, waiting = _control(root)
                run_id = waiting['run_id']
                sequence = _sequence(waiting)
                with control.executor.store._connection() as connection:
                    if damage.startswith('summary_'):
                        column = {'summary_status': 'status', 'summary_node': 'current_node',
                                  'summary_workflow': 'workflow_id', 'summary_version': 'workflow_version'}[damage]
                        connection.execute('update run_summaries set ' + column + ' = ? where run_id = ?',
                                           (PRIVATE, run_id))
                    elif damage.startswith('payload_'):
                        event = dict(waiting['events'][sequence - 1])
                        event[{'payload_type': 'type', 'payload_node': 'node_id',
                               'payload_timestamp': 'timestamp'}[damage]] = PRIVATE
                        connection.execute('update run_events set payload_json = ? where run_id = ? and sequence = ?',
                                           (json.dumps(event), run_id, sequence))
                    elif damage.startswith('indexed_'):
                        column = {'indexed_type': 'event_type', 'indexed_node': 'node_id',
                                  'indexed_timestamp': 'timestamp'}[damage]
                        connection.execute('update run_events set ' + column + ' = ? where run_id = ? and sequence = ?',
                                           (PRIVATE, run_id, sequence))
                    else:
                        table = 'run_summaries' if damage == 'missing_summary' else 'runs'
                        connection.execute('delete from ' + table + ' where run_id = ?', (run_id,))
                self.assertEqual(_inspect(root, run_id, '--redacted'), (1, '', 'local run review unavailable\n'))

    def test_divergent_sqlite_gate_payload_refuses_authenticated_service_review(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, _, waiting, config):
            sequence = _sequence(waiting)
            event = dict(waiting['events'][sequence - 1])
            event['node_id'] = PRIVATE
            with service.control_plane.executor.store._connection() as connection:
                connection.execute('update run_events set payload_json = ? where run_id = ? and sequence = ?',
                                   (json.dumps(event), waiting['run_id'], sequence))
            host, port = service.server_address
            with self.assertRaises(ServiceActionError) as error:
                fetch_run_detail('http://{}:{}'.format(host, port), config.auth_token_file, waiting['run_id'])
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn(PRIVATE, str(error.exception))

    def test_inconsistent_sqlite_event_tail_refuses_local_review(self):
        for damage in ('missing_first', 'missing_last', 'misnumbered', 'non_object', 'count_high', 'count_low', 'sparse_state'):
            with self.subTest(damage=damage), TemporaryDirectory() as directory:
                root = Path(directory)
                control, _, waiting = _control(root)
                if damage == 'sparse_state':
                    waiting['events'].append(None)
                    control.executor.store.save(waiting)
                else:
                    with control.executor.store._connection() as connection:
                        if damage == 'missing_first':
                            connection.execute('delete from run_events where run_id = ? and sequence = 1', (waiting['run_id'],))
                        elif damage == 'missing_last':
                            connection.execute('delete from run_events where run_id = ? and sequence = ?',
                                               (waiting['run_id'], len(waiting['events'])))
                        elif damage == 'misnumbered':
                            connection.execute('update run_events set sequence = 1000 where run_id = ? and sequence = 1',
                                               (waiting['run_id'],))
                        elif damage == 'non_object':
                            connection.execute('update run_events set payload_json = ? where run_id = ? and sequence = 1',
                                               (json.dumps([PRIVATE]), waiting['run_id']))
                        else:
                            delta = 1 if damage == 'count_high' else -1
                            connection.execute('update run_summaries set event_count = event_count + ? where run_id = ?',
                                               (delta, waiting['run_id']))
                self.assertEqual(_inspect(root, waiting['run_id'], '--redacted'),
                                 (1, '', 'local run review unavailable\n'))

    def test_inconsistent_sqlite_event_tail_refuses_authenticated_service_review(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, _, waiting, config):
            with service.control_plane.executor.store._connection() as connection:
                connection.execute('delete from run_events where run_id = ? and sequence = ?',
                                   (waiting['run_id'], len(waiting['events'])))
            host, port = service.server_address
            with self.assertRaises(ServiceActionError) as error:
                fetch_run_detail('http://{}:{}'.format(host, port), config.auth_token_file, waiting['run_id'])
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn(PRIVATE, str(error.exception))

    def test_redacted_cli_numbers_events_without_changing_raw_legacy_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            control, _, waiting = _control(root)
            waiting['context'][PRIVATE] = PRIVATE
            waiting['node_results']['private_result'] = {'output': PRIVATE}
            waiting['events'].append({'type': 'diagnostic', 'error': PRIVATE, 'payload': PRIVATE})
            control.executor.store.save(waiting)
            status, output, errors = _inspect(root, waiting['run_id'])
            self.assertEqual((status, errors, json.loads(output)), (0, '', waiting))
            self.assertIn(PRIVATE, output)
            status, output, errors = _inspect(root, waiting['run_id'], '--redacted')
            self.assertEqual((status, errors), (0, ''))
            detail = json.loads(output)
            self.assertEqual(detail['schema_version'], 'skill2workflow-run-detail-0.2.0')
            self.assertEqual(set(detail), {'schema_version', 'run', 'events', 'window'})
            gate = [event for event in detail['events'] if event['type'] == 'human_gate_waiting'][-1]
            self.assertEqual((gate['sequence'], gate['node_id']), (_sequence(waiting), waiting['current_node']))
            self.assertNotIn(PRIVATE, output)
            self.assertNotIn('context', detail['run'])
            self.assertNotIn('node_results', detail['run'])
            self.assertLessEqual(len(output.encode('utf-8')), 64 * 1024)
        for storage in ('json', 'sqlite'):
            with patch('skill2workflow.cli.LocalControlPlane') as factory, redirect_stdout(StringIO()):
                factory.return_value.get_run.return_value = {'legacy': True}
                self.assertEqual(main(['control-run', 'run_legacy', '--storage', storage]), 0)
                factory.assert_called_once_with(Path('.skill2workflow'), storage=storage)
                factory.return_value.get_run.assert_called_once_with('run_legacy')

    def test_read_only_view_skips_initializers_import_and_full_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            control, _, waiting = _control(root)
            with control.executor.store._connection() as connection:
                connection.execute('update runs set state_json = ?', (PRIVATE,))
            (root / 'audit.log.jsonl').write_text(PRIVATE, encoding='utf-8')
            before = _files(root)
            with patch('skill2workflow.dashboard.LocalControlPlane', side_effect=AssertionError('executor created')), \
                    patch.object(SqliteRunStore, '_initialize', side_effect=AssertionError('run schema changed')), \
                    patch.object(SqliteControlStore, '_initialize', side_effect=AssertionError('audit schema changed')), \
                    patch.object(SqliteControlStore, '_import_json_state', side_effect=AssertionError('JSON imported')):
                detail = dashboard.build_local_run_review(root, waiting['run_id'], storage='sqlite')
            self.assertEqual(detail['run']['current_node'], waiting['current_node'])
            self.assertNotIn(PRIVATE, json.dumps(detail))
            self.assertEqual(_files(root), before)

    def test_unavailable_or_unsafe_state_is_not_initialized_or_disclosed(self):
        for kind in ('missing', 'legacy', 'missing_database', 'symlink', 'fifo', 'corrupt', 'schema', 'projection',
                     'missing_control', 'corrupt_audit'):
            with self.subTest(kind=kind), TemporaryDirectory() as directory:
                root = Path(directory) / PRIVATE
                run_id = 'run_' + PRIVATE
                if kind != 'missing':
                    control, _, waiting = _control(root)
                    run_id = waiting['run_id']
                    database = root / 'runs.sqlite3'
                    if kind == 'legacy':
                        (root / 'state-layout.json').unlink()
                    elif kind == 'missing_database':
                        database.unlink()
                    elif kind == 'symlink':
                        target = Path(directory) / 'original.sqlite3'
                        database.rename(target)
                        database.symlink_to(target)
                    elif kind == 'fifo' and hasattr(os, 'mkfifo'):
                        database.unlink()
                        os.mkfifo(database)
                    elif kind == 'corrupt':
                        database.write_text(PRIVATE, encoding='utf-8')
                    elif kind in ('schema', 'projection'):
                        with control.executor.store._connection() as connection:
                            if kind == 'schema':
                                connection.execute('drop table run_events')
                            else:
                                connection.execute('update run_summaries set detail_projection_json = ?', (PRIVATE,))
                    elif kind == 'missing_control':
                        (root / 'control.sqlite3').unlink()
                    elif kind == 'corrupt_audit':
                        with closing(sqlite3.connect(root / 'control.sqlite3')) as connection, connection:
                            connection.execute('update audit_events set payload_json = ?', (PRIVATE,))
                before_names = sorted(str(path.relative_to(Path(directory))) for path in Path(directory).rglob('*'))
                status, output, errors = _inspect(root, run_id, '--redacted')
                self.assertEqual((status, output, errors), (1, '', 'local run review unavailable\n'))
                self.assertEqual(sorted(str(path.relative_to(Path(directory))) for path in Path(directory).rglob('*')),
                                 before_names)
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'not-created'
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                self.assertEqual(main(['control-run', PRIVATE, '--state-dir', str(root), '--storage', 'json', '--redacted']), 1)
            self.assertEqual(errors.getvalue(), 'redacted local run review requires sqlite storage\n')
            self.assertFalse(root.exists())
            control, _, _ = _control(root)
            self.assertEqual(_inspect(root, PRIVATE, '--redacted'), (1, '', 'run not found\n'))

    def test_readonly_connections_use_explicit_uri_and_reject_writes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'state ?#空间'
            _control(root)
            connect = sqlite3.connect
            for store_type in (SqliteRunStore, SqliteControlStore):
                with patch('skill2workflow.storage.sqlite3.connect', wraps=connect) as opened:
                    store = store_type(root, read_only=True)
                    with store._connection() as connection:
                        self.assertEqual(connection.execute('select 1').fetchone()[0], 1)
                        with self.assertRaises(sqlite3.OperationalError):
                            connection.execute('create table forbidden (value text)')
                    self.assertTrue(opened.call_args.kwargs.get('uri'))
                    self.assertTrue(opened.call_args.args[0].endswith('?mode=ro'))
                    self.assertIn('%3F%23', opened.call_args.args[0])
                    self.assertNotIn('immutable', opened.call_args.args[0])
                store.db_path.unlink()
                with self.assertRaises(sqlite3.OperationalError), store._connection():
                    pass
                self.assertFalse(store.db_path.exists())

    def test_event_tail_is_bounded_and_oversized_output_is_refused_not_clipped(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            control, _, waiting = _control(root)
            waiting['events'] = [{'type': 'node_completed', 'node_id': 'start'} for _ in range(75)] + [
                {'type': 'human_gate_waiting', 'node_id': waiting['current_node']}]
            control.executor.store.save(waiting)
            # Damage outside the selected 50-event tail is not a full-history audit.
            with control.executor.store._connection() as connection:
                connection.execute('delete from run_events where run_id = ? and sequence = 1', (waiting['run_id'],))
            status, output, errors = _inspect(root, waiting['run_id'], '--redacted')
            self.assertEqual((status, errors), (0, ''))
            detail = json.loads(output)
            self.assertEqual(detail['window'], {'max_events': 50, 'total': 76, 'returned': 50, 'truncated': True})
            self.assertEqual([event['sequence'] for event in detail['events']], list(range(27, 77)))
            waiting['workflow']['nodes'] += [{'id': 'extra_' + str(index), 'type': 'end'} for index in range(1000)]
            control.executor.store.save(waiting)
            self.assertEqual(_inspect(root, waiting['run_id'], '--redacted'),
                             (1, '', 'local run review unavailable\n'))

    def test_live_wal_summary_and_waiting_ordinal_remain_one_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            writer, _, waiting = _control(root)
            original, changed = SqliteRunStore._connection, []

            class Cursor:
                def __init__(self, cursor):
                    self.cursor = cursor

                def fetchone(self):
                    row = self.cursor.fetchone()
                    changed.append(commit(root, waiting['run_id']))
                    return row

            class Connection:
                def __init__(self, connection):
                    self.connection = connection

                def execute(self, sql, *args):
                    cursor = self.connection.execute(sql, *args)
                    return Cursor(cursor) if 'from run_summaries' in sql else cursor

            @contextmanager
            def during_read(store):
                with original(store) as connection:
                    yield Connection(connection) if store.read_only else connection

            with _wal_writer(writer.executor.store.db_path, _approve_in_wal_writer) as commit:
                with patch.object(SqliteRunStore, '_connection', new=during_read):
                    detail = dashboard.build_local_run_review(root, waiting['run_id'], storage='sqlite')
                gate = [event for event in detail['events'] if event['type'] == 'human_gate_waiting'][-1]
                self.assertEqual((detail['run']['current_node'], gate['node_id'], gate['sequence']),
                                 ('gate_one', 'gate_one', _sequence(waiting)))
                self.assertEqual(changed, [('gate_two', ['effect_one'])])
                self.assertEqual(writer.get_run(waiting['run_id'])['current_node'], 'gate_two')
                fresh = dashboard.build_local_run_review(root, waiting['run_id'], storage='sqlite')
                self.assertEqual(fresh['run']['current_node'], 'gate_two')

    def test_generated_inspection_executes_the_fixed_redacted_review(self):
        with TemporaryDirectory() as directory:
            result = initialize_quickstart_workspace(Path(directory) / 'workspace', token_factory=lambda: 'q' * 48,
                                                     trigger_input={PRIVATE: PRIVATE})
            page_status, page_output, page_errors = _page(Path(result['state_dir']), '--status', 'waiting')
            self.assertEqual((page_status, page_errors), (0, ''))
            self.assertNotIn(PRIVATE, page_output)
            discovered, = json.loads(page_output)['runs']
            self.assertEqual(discovered['run_id'], result['run_id'])
            arguments = result['operator_commands']['inspect_run'][1:]
            self.assertIn('--redacted', arguments)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(arguments), 0)
            detail = json.loads(output.getvalue())
            self.assertNotIn(PRIVATE, output.getvalue())
            self.assertEqual(detail['run']['run_id'], result['run_id'])
            self.assertEqual(detail['run']['status'], 'waiting')
            gate = [event for event in detail['events'] if event['type'] == 'human_gate_waiting'][-1]
            approve = result['operator_commands']['approve_run']
            self.assertEqual(str(gate['sequence']), approve[approve.index('--expected-waiting-sequence') + 1])
            self.assertEqual(result['schema_version'], 'skill2workflow-quickstart-result-0.1.0')
            self.assertLessEqual(len(result['operator_commands']['inspect_run']), 16)
