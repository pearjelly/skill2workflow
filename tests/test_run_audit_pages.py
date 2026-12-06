import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service_client
from skill2workflow.control_plane import LocalControlPlane
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _get_json, _service_config, _workflow


def _fixture(root):
    config = _service_config(root)
    control = LocalControlPlane(config.state_dir, storage='sqlite')
    control.publish_workflow(_workflow())
    seed = control.run_published_workflow('workflow_service', '0.1.0')
    return config, control, seed, control.list_audit_events(run_id=seed['run_id'])


class RunAuditPageTests(TestCase):
    def test_run_page_and_control_counts_observe_one_commit(self):
        for view in ("page", "recent", "summary", "run"):
            with self.subTest(view=view), TemporaryDirectory() as tmp:
                self._check_audit_snapshot(view, Path(tmp))

    def _check_audit_snapshot(self, view, root):
        from skill2workflow.storage import SqliteRunStore
        _, control, run, _ = _fixture(root)
        read = SqliteRunStore._run_event_counts

        def commit_after_runs(*args):
            counts = read(*args)
            control.store.append_audit({"type": "additional_evidence", "run_id": run["run_id"]})
            return counts

        def report():
            if view == "page":
                return control.inspect_run_audit_page()
            return control.inspect_run_audit(run["run_id"] if view == "run" else "", summary_only=view == "summary")

        with patch.object(SqliteRunStore, "_run_event_counts", side_effect=commit_after_runs):
            self.assertEqual(report()["status"], "clean")
        self.assertEqual(report()["status"], "attention")

    def test_missing_selected_summary_cannot_produce_a_clean_report(self):
        with TemporaryDirectory() as tmp:
            _, control, run, _ = _fixture(Path(tmp))
            store = control.executor.store
            with store._writer() as db:
                db.execute("delete from run_summaries where run_id=?", (run["run_id"],))
            for read in (control.inspect_run_audit, lambda: control.inspect_run_audit(summary_only=True), control.inspect_run_audit_page):
                with self.subTest(view=read), self.assertRaisesRegex(ValueError, "incomplete"):
                    read()
            store.rebuild_run_projections(run["run_id"])
            self.assertEqual(control.inspect_run_audit()["status"], "clean")

    def test_page_walk_finds_an_older_gap_without_skipping_an_updated_run(self):
        with TemporaryDirectory() as tmp:
            config, control, seed, events = _fixture(Path(tmp))
            gap = 'run_zy_older'
            store = control.executor.store
            store.save({**seed, 'run_id': gap})
            ids = [f'run_zz_{number:03d}' for number in range(256)]
            for run_id in ids:
                store.save({**seed, 'run_id': run_id})
            # The gap must precede every member of the recent window, even across clock adjustments.
            with store._writer() as db:
                db.execute("update runs set updated_at='2000-01-01' where run_id=?", (gap,))
            control.store.append_audit_batch([{**event, 'run_id': run_id} for run_id in ids for event in events])
            recent = control.inspect_run_audit(summary_only=True)['summary']
            self.assertEqual((recent['run_count'], recent['attention_runs'], recent['truncated']), (258, 0, True))
            before = control.verify_audit_integrity()

            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                endpoint = url + '/api/v1/audit-consistency'
                self.assertEqual(_get_json(endpoint + '?page=1')[0], 401)
                for query in ('page=0', 'page=1&page=1', 'page=1&max_items=33', 'page=1&cursor=run_example',
                              'page=1&summary=1', 'page=1&private-option=1'):
                    with self.subTest(query=query):
                        self.assertEqual(_get_json(endpoint + '?' + query, AUTH_TOKEN),
                                         (400, {'error': 'audit consistency query is invalid'}))
                cli = ['service-audit-consistency', '--service-url', url,
                       '--auth-token-file', str(config.auth_token_file), '--page', '--max-items', '32']
                with patch('skill2workflow.storage._decode_sqlite_run_state', side_effect=AssertionError('must not load state')):
                    status, stdout, stderr = _invoke(cli)
                    self.assertEqual((status, stderr), (0, ''))
                    report = json.loads(stdout)
                    self.assertEqual(report['schema_version'], 'skill2workflow-run-audit-page-0.1.0')
                    self.assertTrue(report['window']['has_more'])
                    with store._connection() as connection:
                        connection.execute('update runs set updated_at = ? where run_id = ?', ('2099-01-01', ids[-1]))
                    seen, attention = [], []
                    for _ in range(10):
                        seen.extend(run['run_id'] for run in report['runs'])
                        attention.extend(run['run_id'] for run in report['runs'] if run['status'] == 'attention')
                        cursor = report['window']['next_cursor']
                        if cursor is None:
                            break
                        report = service_client.fetch_run_audit_page(url, config.auth_token_file, cursor=cursor)
                    self.assertIsNone(cursor)
                self.assertEqual(seen, sorted([seed['run_id'], gap, *ids]))
                self.assertEqual(attention, [gap])
                self.assertEqual(control.verify_audit_integrity(), before)

                with store._connection() as connection:
                    connection.execute('delete from run_events where run_id = ? and sequence = 1', (seed['run_id'],))
                self.assertEqual(_get_json(endpoint + '?page=1', AUTH_TOKEN),
                                 (503, {'error': 'audit consistency unavailable'}))

    def test_byte_budget_returns_a_shorter_page_and_resumes_without_dropping_rows(self):
        with TemporaryDirectory() as tmp:
            config, control, seed, events = _fixture(Path(tmp))
            ids = [f'run_zz_{number:03d}' for number in range(32)]
            for run_id in ids:
                control.executor.store.save({**seed, 'run_id': run_id})
            control.store.append_audit_batch(
                [{**event, 'run_id': run_id} for run_id in ids for event in events]
                + [{'run_id': run_id, 'type': 'synthetic_' + ('x' * 64) + f'_{index:02d}'}
                   for run_id in ids for index in range(40)]
            )
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                report = service_client.fetch_run_audit_page(url, config.auth_token_file)
                self.assertGreater(len(report['runs']), 0)
                self.assertLess(len(report['runs']), 32)
                self.assertTrue(report['window']['has_more'])
                seen, unexpected = [], 0
                for _ in range(6):
                    seen.extend(run['run_id'] for run in report['runs'])
                    unexpected += report['summary']['unexpected_events']
                    cursor = report['window']['next_cursor']
                    if cursor is None:
                        break
                    report = service_client.fetch_run_audit_page(url, config.auth_token_file, cursor=cursor)
                self.assertIsNone(cursor)
                self.assertEqual(seen, sorted([seed['run_id'], *ids]))
                self.assertEqual(unexpected, 32 * 40)

    def test_client_checks_page_identity_order_and_coverage_without_fallback(self):
        run = {'run_id': 'run_a', 'workflow_id': 'workflow_service', 'workflow_version': '0.1.0',
               'run_status': 'completed', 'status': 'clean', 'expected_event_count': 2,
               'observed_event_count': 2, 'missing': [], 'duplicate': [], 'unexpected': []}
        valid = {'schema_version': 'skill2workflow-run-audit-page-0.1.0', 'status': 'clean',
                 'summary': {'checked_runs': 2, 'attention_runs': 0, 'missing_events': 0,
                             'duplicate_events': 0, 'unexpected_events': 0},
                 'runs': [run, {**run, 'run_id': 'run_b'}],
                 'window': {'max_items': 2, 'has_more': True, 'next_cursor': 'audit1_run_b'}}
        args = ('https://service.example', Path('token'))
        with patch('skill2workflow.service_client._get_json', return_value=valid) as get:
            self.assertEqual(service_client.fetch_run_audit_page(*args, max_items=2), valid)
            get.assert_called_once()
            self.assertEqual(get.call_args.args[2], '/api/v1/audit-consistency?page=1&max_items=2')
            self.assertTrue(get.call_args.kwargs['reject_duplicate_keys'])
        for report in ({**valid, 'schema_version': 'skill2workflow-run-audit-report-0.1.0'},
                       {**valid, 'runs': [run, run]}, {**valid, 'runs': list(reversed(valid['runs']))},
                       {**valid, 'window': {**valid['window'], 'next_cursor': 'audit1_run_a'}},
                       {**valid, 'summary': {**valid['summary'], 'missing_events': 1}},
                       {**valid, 'status': 'attention'}):
            with self.subTest(report=report), patch('skill2workflow.service_client._get_json', return_value=report) as get:
                with self.assertRaises(service_client.ServiceActionError):
                    service_client.fetch_run_audit_page(*args, max_items=2)
                get.assert_called_once()
        with patch('skill2workflow.service_client._get_json', return_value=valid) as get:
            with self.assertRaises(service_client.ServiceActionError):
                service_client.fetch_run_audit_page(*args, max_items=2, cursor='audit1_run_a')
            get.assert_called_once()
