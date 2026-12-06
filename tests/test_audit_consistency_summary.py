import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.service_client import ServiceActionError, fetch_audit_consistency
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _get_json, _service_config, _workflow


class AuditConsistencySummaryTests(TestCase):
    def test_large_sqlite_window_reports_missing_audit_without_exporting_run_ids(self):
        with TemporaryDirectory(prefix='private-audit-summary-') as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            seed = control.run_published_workflow('workflow_service', '0.1.0')
            seed_events = control.list_audit_events(run_id=seed['run_id'])
            ids = [f'run_z{number:031x}' for number in range(256)]
            # Model a committed run-state projection without its separate audit emission.
            for run_id in ids:
                control.executor.store.save({**seed, 'run_id': run_id})
            # The window uses the storage timestamp, independently of the workflow document.
            with control.executor.store._connection() as db:
                db.execute("update runs set updated_at = '2000-01-01' where run_id = ?", (seed['run_id'],))
            self.assertEqual(control.verify_audit_integrity()['status'], 'valid')
            expected = control.inspect_run_audit()['summary']
            self.assertEqual((expected['run_count'], expected['checked_runs'], expected['attention_runs']), (257, 256, 256))
            self.assertGreater(expected['missing_events'], 0)
            self.assertTrue(expected['truncated'])

            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                route = url + '/api/v1/audit-consistency'
                argv = ['service-audit-consistency', '--service-url', url,
                        '--auth-token-file', str(config.auth_token_file)]
                before = control.verify_audit_integrity()
                self.assertEqual(_get_json(route, AUTH_TOKEN)[0], 503)
                self.assertEqual(_get_json(route + '?summary=1')[0], 401)
                for suffix in ('?summary=0', '?summary=1&summary=1', '?private-option=1', f'/{ids[0]}?summary=1'):
                    with self.subTest(suffix=suffix):
                        self.assertEqual(_get_json(route + suffix, AUTH_TOKEN),
                                         (400, {'error': 'audit consistency query is invalid'}))
                with patch('skill2workflow.storage._decode_sqlite_run_state', side_effect=AssertionError('must not load run state')):
                    status, stdout, stderr = _invoke(argv + ['--summary'])
                self.assertEqual((status, stderr), (0, ''))
                self.assertEqual(json.loads(stdout), {'schema_version': 'skill2workflow-run-audit-summary-0.1.0',
                                                      'status': 'attention', 'summary': expected})
                for value in (tmp, AUTH_TOKEN, 'workflow_service', ids[0], ids[-1]):
                    self.assertNotIn(value, stdout)
                target = fetch_audit_consistency(url, config.auth_token_file, ids[0])
                self.assertEqual((target['status'], target['runs'][0]['run_id']), ('attention', ids[0]))
                self.assertEqual(control.verify_audit_integrity(), before)

                # A typical complete detail window fits the existing limit with compact JSON.
                control.store.append_audit_batch([{**event, 'run_id': run_id} for run_id in ids for event in seed_events])
                details = fetch_audit_consistency(url, config.auth_token_file)
                self.assertEqual(len(details['runs']), 256)
                self.assertEqual(details['summary']['attention_runs'], 0)
                self.assertTrue(details['summary']['truncated'])

                # A missing projection in the newest window cannot be hidden by
                # silently substituting an older run just beyond that window.
                with control.executor.store._connection() as connection:
                    connection.execute('delete from run_summaries where run_id = ?', (ids[-1],))
                self.assertEqual(_get_json(route + '?summary=1', AUTH_TOKEN),
                                 (503, {'error': 'audit consistency unavailable'}))

    def test_summary_client_refuses_old_wrong_or_contradictory_replies_without_fallback(self):
        valid = {'schema_version': 'skill2workflow-run-audit-summary-0.1.0', 'status': 'attention',
                 'summary': {'run_count': 258, 'checked_runs': 256, 'attention_runs': 0,
                             'missing_events': 0, 'duplicate_events': 0, 'unexpected_events': 0, 'truncated': True}}
        summary = valid['summary']
        invalid = (
            {**valid, 'schema_version': 'skill2workflow-run-audit-report-0.1.0', 'runs': []},
            {**valid, 'runs': []}, {**valid, 'status': 'clean'},
            {**valid, 'summary': {**summary, 'checked_runs': 255}},
            {**valid, 'summary': {**summary, 'truncated': False}},
            {**valid, 'summary': {**summary, 'missing_events': 1}},
            {**valid, 'summary': {**summary, 'attention_runs': 257}},
            {**valid, 'summary': {**summary, 'checked_runs': True}},
        )
        args = ('https://service.example', Path('token'))
        with patch('skill2workflow.service_client._get_json', return_value=valid) as get:
            self.assertEqual(fetch_audit_consistency(*args, summary_only=True), valid)
            get.assert_called_once()
            self.assertEqual(get.call_args.args[2], '/api/v1/audit-consistency?summary=1')
            self.assertEqual(get.call_args.kwargs['max_response_bytes'], 2048)
            self.assertTrue(get.call_args.kwargs['reject_duplicate_keys'])
        for report in invalid:
            with self.subTest(report=report), patch('skill2workflow.service_client._get_json', return_value=report) as get:
                with self.assertRaises(ServiceActionError):
                    fetch_audit_consistency(*args, summary_only=True)
                get.assert_called_once()
        with patch('skill2workflow.service_client._get_json') as get:
            with self.assertRaises(ValueError):
                fetch_audit_consistency(*args, 'run_example', summary_only=True)
            get.assert_not_called()
