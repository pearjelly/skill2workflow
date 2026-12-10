import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import skill2workflow
from skill2workflow import service_client
from skill2workflow.control_plane import LocalControlPlane
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_run_audit_pages import _fixture


def _command(url, token):
    return ['service-audit-consistency', '--service-url', url, '--auth-token-file', str(token), '--scan']


def _page(run_id, *, more=True):
    return {'schema_version': 'skill2workflow-run-audit-page-0.1.0', 'status': 'clean',
            'summary': {'checked_runs': 1, 'attention_runs': 0, 'missing_events': 0,
                        'duplicate_events': 0, 'unexpected_events': 0},
            'runs': [{'run_id': run_id, 'workflow_id': 'workflow_example', 'workflow_version': '0.1.0',
                      'run_status': 'completed', 'status': 'clean', 'expected_event_count': 2,
                      'observed_event_count': 2, 'missing': [], 'duplicate': [], 'unexpected': []}],
            'window': {'max_items': 1, 'has_more': more, 'next_cursor': 'audit1_' + run_id if more else None}}


class RunAuditScanTests(TestCase):
    def test_scan_budget_can_resume_and_a_complete_scan_finds_an_old_gap(self):
        with TemporaryDirectory() as tmp:
            config, control, seed, events = _fixture(Path(tmp))
            gap = 'run_zzz_older'
            control.executor.store.save({**seed, 'run_id': gap})
            with control.executor.store._connection() as connection:
                connection.execute('update runs set updated_at = ? where run_id = ?', ('2000-01-01', gap))
            ids = [f'run_zz_{number:03d}' for number in range(256)]
            for run_id in ids:
                control.executor.store.save({**seed, 'run_id': run_id})
            control.store.append_audit_batch([{**event, 'run_id': run_id} for run_id in ids for event in events])
            recent = control.inspect_run_audit(summary_only=True)['summary']
            self.assertEqual((recent['attention_runs'], recent['truncated']), (0, True))
            before = control.verify_audit_integrity()

            with _runtime(config) as (host, port):
                argv = _command(f'http://{host}:{port}', config.auth_token_file)
                code, output, errors = _invoke(argv + ['--max-pages', '3'])
                self.assertEqual((code, errors), (3, ''))
                prefix = json.loads(output)
                self.assertEqual((prefix['status'], prefix['window']['stop_reason']), ('incomplete', 'page_limit'))
                self.assertEqual(prefix['window']['pages_checked'], 3)
                self.assertEqual(prefix['summary']['checked_runs'], 96)
                cursor = prefix['window']['next_cursor']
                self.assertIsInstance(cursor, str)

                code, output, errors = _invoke(argv + ['--cursor', cursor])
                self.assertEqual((code, errors), (1, ''))
                suffix = json.loads(output)
                self.assertEqual((suffix['status'], suffix['window']['stop_reason']), ('attention', 'end'))
                self.assertTrue(suffix['window']['started_from_cursor'])
                self.assertIsNone(suffix['window']['next_cursor'])
                self.assertEqual(suffix['summary']['checked_runs'], 162)

                code, output, errors = _invoke(argv)
                self.assertEqual((code, errors), (1, ''))
                whole = json.loads(output)
                self.assertEqual(whole['schema_version'], 'skill2workflow-run-audit-scan-0.1.0')
                self.assertEqual(whole['status'], 'attention')
                self.assertFalse(whole['window']['started_from_cursor'])
                self.assertEqual(whole['summary']['checked_runs'], 258)
                self.assertEqual(whole['summary']['attention_runs'], 1)
                self.assertEqual(whole['first_attention_run_id'], gap)
                for value in (tmp, seed['run_id'], ids[0], 'workflow_service'):
                    self.assertNotIn(value, output)
            self.assertEqual(control.verify_audit_integrity(), before)

    def test_unavailable_or_nonadvancing_page_preserves_the_last_accepted_cursor(self):
        first = _page('run_a')
        first['status'] = 'attention'
        first['summary'].update(attention_runs=1, missing_events=1)
        first['runs'][0].update(status='attention', observed_event_count=1,
                                missing=[{'type': 'run_completed', 'count': 1}])
        args = _command('https://service.example', '/private-token-path') + ['--max-items', '1']
        for second in (service_client.ServiceActionError('private-response-canary'), OSError('private-token-canary'), first):
            with self.subTest(second=second), patch('skill2workflow.service_client._get_json', side_effect=[first, second]) as get:
                code, output, errors = _invoke(args)
                self.assertEqual((code, errors), (3, ''))
                report = json.loads(output)
                self.assertEqual(report['status'], 'incomplete')
                self.assertEqual(report['summary']['checked_runs'], 1)
                self.assertEqual(report['summary']['missing_events'], 1)
                self.assertEqual(report['first_attention_run_id'], 'run_a')
                self.assertEqual(report['window']['stop_reason'], 'page_unavailable')
                self.assertEqual(report['window']['next_cursor'], 'audit1_run_a')
                self.assertEqual(get.call_count, 2)
                self.assertIn('cursor=audit1_run_a', get.call_args.args[2])
                self.assertNotIn('private-', output)

    def test_complete_clean_and_initial_unavailable_are_distinct(self):
        args = _command('https://service.example', '/unused/token') + ['--max-items', '1']
        with patch('skill2workflow.service_client._get_json', return_value=_page('run_a', more=False)) as get:
            code, output, errors = _invoke(args + ['--max-pages', '1'])
            self.assertEqual((code, errors), (0, ''))
            report = json.loads(output)
            self.assertEqual((report['status'], report['window']['stop_reason']), ('clean', 'end'))
            self.assertIsNone(report['window']['next_cursor'])
            get.assert_called_once()
        with patch('skill2workflow.service_client._get_json', side_effect=service_client.ServiceActionError()) as get:
            code, output, errors = _invoke(args)
            self.assertEqual((code, errors), (3, ''))
            report = json.loads(output)
            self.assertEqual((report['status'], report['window']['pages_checked']), ('incomplete', 0))
            self.assertIsNone(report['window']['next_cursor'])
            get.assert_called_once()
            code, output, errors = _invoke(args + ['--cursor', 'audit1_run_a'])
            self.assertEqual((code, errors), (3, ''))
            self.assertEqual(json.loads(output)['window']['next_cursor'], 'audit1_run_a')
        with patch('skill2workflow.service_client._get_json') as get:
            for limit in ('0', '101'):
                self.assertEqual(_invoke(args + ['--max-pages', limit])[0], 1)
            get.assert_not_called()

    @skipUnless(os.name == 'posix', 'requires POSIX signal delivery to the CLI process')
    def test_interrupt_during_second_request_reports_only_the_completed_page(self):
        with TemporaryDirectory() as tmp:
            config, control, seed, events = _fixture(Path(tmp))
            last = 'run_zz_last'
            control.executor.store.save({**seed, 'run_id': last})
            control.store.append_audit_batch([{**event, 'run_id': last} for event in events])
            before = control.verify_audit_integrity()
            waiting, release = threading.Event(), threading.Event()
            original = LocalControlPlane.inspect_run_audit_page

            def hold_second(instance, *args, **kwargs):
                if kwargs.get('cursor'):
                    waiting.set()
                    if not release.wait(10):
                        raise AssertionError('second page was not released')
                return original(instance, *args, **kwargs)

            with _runtime(config) as (host, port):
                argv = _command(f'http://{host}:{port}', config.auth_token_file) + ['--max-items', '1']
                command = [sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, sys.argv.pop(1)); '
                           'from skill2workflow.cli import main; raise SystemExit(main())',
                           str(Path(skill2workflow.__file__).resolve().parents[1]), *argv]
                with patch.object(LocalControlPlane, 'inspect_run_audit_page', new=hold_second):
                    try:
                        with subprocess.Popen(command, cwd=tmp, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, text=True) as client:
                            try:
                                self.assertTrue(waiting.wait(6), 'second page request did not arrive')
                                client.send_signal(signal.SIGINT)
                                stdout, stderr = client.communicate(timeout=6)
                            finally:
                                if client.poll() is None:
                                    client.kill()
                        self.assertEqual((client.returncode, stderr), (130, ''))
                        report = json.loads(stdout)
                        self.assertEqual((report['status'], report['window']['stop_reason']), ('incomplete', 'interrupted'))
                        self.assertEqual(report['summary']['checked_runs'], 1)
                        self.assertEqual(report['window']['next_cursor'], 'audit1_' + seed['run_id'])
                    finally:
                        release.set()
                code, output, errors = _invoke(argv + ['--cursor', report['window']['next_cursor']])
                self.assertEqual((code, errors), (0, ''))
                self.assertEqual(json.loads(output)['summary']['checked_runs'], 1)
            self.assertEqual(control.verify_audit_integrity(), before)
