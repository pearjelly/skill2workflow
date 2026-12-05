import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.retention import apply_state_retention
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.service_client import ServiceActionError, post_workflow_trigger
from skill2workflow.storage import SqliteControlStore, SqliteRunStore
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_retention import _policy
from tests.test_service import AUTH_TOKEN, _approval_workflow, _post_json, _service_config, _workflow


WORKFLOW = 'workflow_service'
VERSION = '0.1.0'
INPUT = {'record': 'private-trigger-run-review-canary'}


def _request(version=VERSION, key='recover', value=INPUT):
    return {'workflow_id': WORKFLOW, 'version': version, 'idempotency_key': key,
            'source': 'service-cli', 'input': value}


class TriggerRunReviewTests(TestCase):
    def test_find_run_text_guides_recovery_without_repeating_request_data(self):
        base = ['service-trigger', WORKFLOW, '--version', VERSION, '--service-url', 'http://127.0.0.1:8080',
                '--auth-token-file', 'private-token-path', '--idempotency-key', 'private-key',
                '--source', 'private-source', '--find-run']
        for status, guidance in (
            ('interrupted', 'The external outcome is unknown.'),
            ('waiting', 'Review the current waiting gate before deciding.'),
            ('completed', 'Completion does not prove an external action succeeded.'),
            ('failed', 'Review the last node and any provider evidence.'),
            ('cancelled', 'Review the last node and any provider evidence.'),
            ('running', 'Check its current status before taking action.'),
            ('created', 'Check its current status before taking action.'),
        ):
            report = {'schema_version': 'skill2workflow-trigger-run-review-0.1.0', 'run_id': 'run_existing',
                      'workflow_id': '流程\u202e', 'workflow_version': VERSION, 'run_status': status}
            with self.subTest(status=status), patch('skill2workflow.cli.post_workflow_trigger', return_value=report) as read:
                code, out, errors = _invoke(base + ['--format', 'text'])
                self.assertEqual((code, errors), (0, ''))
                self.assertIn(f'Trigger run found: {status}\n', out)
                self.assertIn('Run: run_existing', out)
                self.assertIn('Workflow: 流程\\u202e@0.1.0', out)
                self.assertIn(guidance, out)
                self.assertIn('service-show run_existing', out)
                self.assertEqual('service-run-events run_existing --format text' in out, status == 'interrupted')
                self.assertIn('No trigger was submitted by this lookup.', out)
                self.assertIn('Do not resubmit the trigger or use a new key', out)
                self.assertNotIn('private-', out)
                self.assertNotIn('\u202e', out)
                read.assert_called_once()
                self.assertTrue(read.call_args.kwargs['find_run'])
                self.assertNotIn('receipt_only', read.call_args.kwargs)
            with patch('skill2workflow.cli.post_workflow_trigger', return_value=report):
                self.assertEqual(json.loads(_invoke(base)[1]), report)

    def test_trigger_text_requires_read_only_find_run_before_preparation(self):
        base = ['service-trigger', WORKFLOW, '--version', VERSION, '--service-url', 'http://127.0.0.1:8080',
                '--auth-token-file', 'unused-token', '--idempotency-key', 'unused-key', '--format', 'text']
        for mode in ([], ['--receipt-only'], ['--require-ready-input'], ['--require-ready-http-request']):
            with self.subTest(mode=mode), patch('skill2workflow.cli._load_trigger_input') as load, \
                    patch('skill2workflow.cli.post_workflow_trigger') as post, self.assertRaises(SystemExit) as refused:
                _invoke(base + mode)
            self.assertEqual(refused.exception.code, 2)
            load.assert_not_called()
            post.assert_not_called()

    def test_lost_receipt_finds_exact_run_after_alias_removal_without_replaying(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            control.publish_workflow(_workflow())
            control.promote_workflow(WORKFLOW, VERSION, alias='production')
            input_path = root / 'input.json'
            input_path.write_text(json.dumps(INPUT), encoding='utf-8')
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                with patch.object(SqliteControlStore, 'complete_trigger_idempotency', side_effect=OSError):
                    with self.assertRaises(ServiceActionError) as refused:
                        post_workflow_trigger(url, config.auth_token_file, WORKFLOW, 'production',
                                              idempotency_key='recover', trigger_input=INPUT)
                    self.assertEqual(refused.exception.status_code, 503)
                run = control.list_runs()[0]
                control.deprecate_workflow(WORKFLOW, VERSION)
                before = control.list_audit_events()
                args = ['service-trigger', WORKFLOW, '--version', 'production', '--service-url', url,
                        '--auth-token-file', str(config.auth_token_file), '--idempotency-key', 'recover',
                        '--input', str(input_path), '--find-run']
                with patch.object(LocalControlPlane, 'trigger_workflow', side_effect=AssertionError('write route')), \
                        patch.object(LocalControlPlane, 'resolve_workflow_version', side_effect=AssertionError('registry')), \
                        patch.object(SqliteRunStore, 'load', side_effect=AssertionError('full state')):
                    code, out, errors = _invoke(args)
                    self.assertEqual((code, errors), (0, ''))
                    self.assertEqual(json.loads(out), {
                        'schema_version': 'skill2workflow-trigger-run-review-0.1.0', 'run_id': run['run_id'],
                        'workflow_id': WORKFLOW, 'workflow_version': VERSION, 'run_status': 'completed',
                    })
                    self.assertNotIn(INPUT['record'], out)
                    self.assertNotIn('recover', out)
                    for version, value in ((VERSION, INPUT), ('production', {'record': 'different'})):
                        with self.subTest(version=version, value=value), self.assertRaises(ServiceActionError) as missing:
                            post_workflow_trigger(url, config.auth_token_file, WORKFLOW, version,
                                                  idempotency_key='recover', trigger_input=value, find_run=True)
                        self.assertEqual(missing.exception.status_code, 404)
                route = url + '/api/v1/trigger-run-reviews/workflow_service/production'
                self.assertEqual(_post_json(route, {'source': 'service-cli', 'idempotency_key': 'recover',
                    'input': INPUT}, token='wrong')[0], 401)
                self.assertEqual(control.list_audit_events(), before)
                self.assertEqual(len(control.list_runs()), 1)
                claim = control.store.lookup_trigger_idempotency(WORKFLOW, 'production', 'recover')
                self.assertEqual(claim['status'], 'unresolved')

    def test_initial_run_and_binding_commit_or_rollback_together(self):
        with TemporaryDirectory() as tmp:
            store = SqliteRunStore(Path(tmp))
            initial = {'run_id': 'run_first', 'workflow_id': WORKFLOW, 'workflow_version': VERSION,
                       'status': 'created', 'events': []}
            digest = 'a' * 64
            store.start_trigger_run(initial, digest)
            for write in (lambda state: store.start_trigger_run(state, digest),
                          lambda state: store.start_execution(state, 'owner', 'execution', trigger_fingerprint=digest)):
                with self.assertRaises(sqlite3.IntegrityError):
                    write({**initial, 'run_id': 'run_duplicate'})
                with self.assertRaises(FileNotFoundError):
                    store.load('run_duplicate')
            self.assertEqual(store.lookup_trigger_run(digest, WORKFLOW)['run_id'], 'run_first')
            with store._connection() as connection:
                connection.execute("update runs set workflow_version='wrong' where run_id='run_first'")
            self.assertIsNone(store.lookup_trigger_run(digest, WORKFLOW))

    def test_backup_preserves_lookup_and_retention_removes_only_deleted_run_bindings(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, backup, restored, retained = [root / name for name in ('source', 'backup', 'restored', 'retained')]
            control = LocalControlPlane(source, storage='sqlite')
            control.publish_workflow(_workflow())
            RecurringScheduleStore(source)
            old = control.trigger_workflow(_request(key='old'))
            recent = control.trigger_workflow(_request())
            unkeyed = control.trigger_workflow(_request(key=''))
            with control.executor.store._connection() as connection:
                connection.execute("update runs set updated_at='2025-01-01' where run_id=?", (old['run_id'],))
                connection.execute("update runs set updated_at='2026-02-01' where run_id in (?, ?)",
                                   (recent['run_id'], unkeyed['run_id']))
                self.assertEqual(connection.execute('select count(*) from trigger_run_bindings').fetchone()[0], 2)
                self.assertIsNone(connection.execute('select 1 from trigger_run_bindings where run_id=?',
                    (unkeyed['run_id'],)).fetchone())
            create_state_backup(source, backup)
            restore_state_backup(backup, restored)
            self.assertEqual(LocalControlPlane(restored, storage='sqlite').lookup_trigger_run(_request(key='old'))['run_id'],
                             old['run_id'])
            result = apply_state_retention(source, retained, _policy())
            self.assertEqual(result['deleted_terminal_runs'], 1)
            kept = LocalControlPlane(retained, storage='sqlite')
            self.assertIsNone(kept.lookup_trigger_run(_request(key='old')))
            self.assertEqual(kept.lookup_trigger_run(_request())['run_id'], recent['run_id'])
            self.assertEqual(control.lookup_trigger_run(_request(key='old'))['run_id'], old['run_id'])
            with closing(sqlite3.connect(retained / 'runs.sqlite3')) as connection:
                self.assertEqual(connection.execute('select count(*) from trigger_run_bindings').fetchone()[0], 1)

    def test_find_run_rejects_wrong_response_and_never_submits(self):
        with patch('skill2workflow.service_client._request_json', return_value={
            'schema_version': 'skill2workflow-trigger-run-review-0.1.0', 'run_id': 'run_seen',
            'workflow_id': 'workflow_other', 'workflow_version': VERSION, 'run_status': 'completed',
        }) as request:
            with self.assertRaises(ServiceActionError):
                post_workflow_trigger('http://127.0.0.1', Path('/unused/token'), WORKFLOW, VERSION,
                                      idempotency_key='recover', find_run=True)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[2], '/api/v1/trigger-run-reviews/workflow_service/0.1.0')
            self.assertTrue(request.call_args.kwargs['reject_duplicate_keys'])
            with self.assertRaises(ValueError):
                post_workflow_trigger('http://127.0.0.1', Path('/unused/token'), WORKFLOW, VERSION,
                                      idempotency_key='recover', find_run=True, receipt_only=True)
            request.assert_called_once()

    def test_linked_status_follows_resume_and_legacy_receipts_are_not_backfilled(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            control = LocalControlPlane(root, storage='sqlite')
            workflow = _approval_workflow()
            workflow['workflow']['id'] = WORKFLOW
            control.publish_workflow(workflow)
            receipt = control.trigger_workflow(_request())
            self.assertEqual(receipt['run_status'], 'waiting')
            self.assertEqual(control.lookup_trigger_run(_request())['run_status'], 'waiting')
            control.resume_published_run(receipt['run_id'])
            self.assertEqual(control.lookup_trigger_run(_request())['run_status'], 'completed')
            self.assertEqual(control.lookup_trigger_receipt(_request()), receipt)
            # An earlier database had the original run and receipt but no
            # request-to-run projection. Upgrading does not guess a binding.
            with control.executor.store._connection() as connection:
                connection.execute('drop table trigger_run_bindings')
            upgraded = LocalControlPlane(root, storage='sqlite')
            self.assertIsNone(upgraded.lookup_trigger_run(_request()))
            self.assertEqual(upgraded.lookup_trigger_receipt(_request()), receipt)
