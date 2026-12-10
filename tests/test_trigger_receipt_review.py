import http.client
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.service_client import ServiceActionError, post_workflow_trigger
from skill2workflow.storage import MAX_SQLITE_TRIGGER_RESPONSE_BYTES, SqliteControlStore
from skill2workflow.triggers import normalize_trigger_request, trigger_request_fingerprint
from tests.support.state import published_control
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_service import AUTH_TOKEN, _service_config, _workflow


WORKFLOW = 'workflow_service'
VERSION = '0.1.0'
INPUT = {'term': 'private-trigger-input-canary'}


def _receipt(address, target=VERSION, body=None, token=AUTH_TOKEN, suffix='', content_length=None, method='POST'):
    with closing(http.client.HTTPConnection(*address, timeout=3)) as connection:
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'}
        if content_length is not None:
            headers['Content-Length'] = str(content_length)
        connection.request(method, f'/api/v1/trigger-receipts/{WORKFLOW}/{target}{suffix}',
                           body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.getheader('Cache-Control'), json.loads(response.read())


def _request(key, value=INPUT):
    return json.dumps({'source': 'service-cli', 'idempotency_key': key, 'input': value})


class TriggerReceiptReviewTests(TestCase):
    def test_receipt_only_recovers_an_unconfirmed_result_after_alias_and_version_retirement(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _service_config(root)
            control = published_control(config.state_dir, _workflow())
            control.promote_workflow(WORKFLOW, VERSION, alias='production')
            input_path = root / 'input.json'
            input_path.write_text(json.dumps(INPUT), encoding='utf-8')
            with _runtime(config) as (host, port):
                url = f'http://{host}:{port}'
                with patch('skill2workflow.service_client._decode_response', side_effect=ServiceActionError()):
                    with self.assertRaises(ServiceActionError):
                        post_workflow_trigger(url, config.auth_token_file, WORKFLOW, 'production',
                                              idempotency_key='received', trigger_input=INPUT)
                exact = post_workflow_trigger(url, config.auth_token_file, WORKFLOW, VERSION,
                                              idempotency_key='received', trigger_input=INPUT)
                control.deprecate_workflow(WORKFLOW, VERSION)
                before = control.list_audit_events()
                with patch.object(LocalControlPlane, 'trigger_workflow', side_effect=AssertionError('write route')), \
                        patch.object(LocalControlPlane, 'resolve_workflow_version', side_effect=AssertionError('registry')):
                    for target in ('production', VERSION):
                        out = _invoke([
                            'service-trigger', WORKFLOW, '--version', target, '--service-url', url,
                            '--auth-token-file', str(config.auth_token_file), '--idempotency-key', 'received',
                            '--input', str(input_path), '--receipt-only',
                        ]).checked_stdout(self)
                        receipt = json.loads(out)
                        stored = control.store.lookup_trigger_idempotency(WORKFLOW, target, 'received')
                        self.assertEqual(receipt, json.loads(stored['response_json']))
                        self.assertEqual(receipt['workflow_version'], VERSION)
                        self.assertNotIn(INPUT['term'], out)
                        if target == VERSION:
                            self.assertEqual(receipt, exact)
                self.assertEqual(control.list_audit_events(), before)
                self.assertEqual(len(control.list_runs()), 2)

    def test_matching_replay_decodes_the_stored_receipt_once(self):
        with TemporaryDirectory() as tmp:
            control = published_control(Path(tmp), _workflow())
            request = {"workflow_id": WORKFLOW, "version": VERSION, "idempotency_key": "replay"}
            expected = control.trigger_workflow(request)
            raw = control.store.lookup_trigger_idempotency(WORKFLOW, VERSION, "replay")["response_json"]
            for read in (control.lookup_trigger_receipt, control.trigger_workflow):
                with self.subTest(method=read.__name__), patch.object(json, "loads", wraps=json.loads) as loads:
                    self.assertEqual(read(request), expected)
                    self.assertEqual(sum(call.args[0] == raw for call in loads.call_args_list), 1)
            control.close()

    def test_missing_pending_conflicting_and_corrupt_records_do_not_claim_or_run(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = published_control(config.state_dir, _workflow())
            trigger = normalize_trigger_request({'workflow_id': WORKFLOW, 'version': VERSION,
                'idempotency_key': 'pending', 'source': 'service-cli', 'input': INPUT})
            fingerprint = trigger_request_fingerprint(trigger)
            control.store.claim_trigger_idempotency(WORKFLOW, VERSION, 'pending', fingerprint)
            corrupt = trigger_request_fingerprint({**trigger, 'idempotency_key': 'corrupt'})
            control.store.claim_trigger_idempotency(WORKFLOW, VERSION, 'corrupt', corrupt)
            duplicate = trigger_request_fingerprint({**trigger, 'idempotency_key': 'duplicate'})
            control.store.claim_trigger_idempotency(WORKFLOW, VERSION, 'duplicate', duplicate)
            duplicate_receipt = ('{"source":"private-first-source", "trigger_id":"trigger_test", '
                                 '"workflow_id":"workflow_service","workflow_version":"0.1.0",'
                                 '"run_id":"run_test","run_status":"waiting","source":"service-cli",'
                                 '"idempotency_key":"duplicate","input_keys":["term"]}')
            with closing(sqlite3.connect(config.state_dir / 'state.sqlite3')) as connection:
                connection.execute("update trigger_idempotency set status='completed', response_json=? "
                                   "where idempotency_key='corrupt'", ('{"private":true}',))
                connection.execute("update trigger_idempotency set status='completed', response_json=? "
                                   "where idempotency_key='duplicate'", (duplicate_receipt,))
                connection.commit()
            before = control.list_audit_events()
            with _runtime(config) as address, \
                    patch.object(LocalControlPlane, '_execute_trigger', side_effect=AssertionError('execute')):
                for key, value, status in (('missing', INPUT, 404), ('pending', INPUT, 409),
                                          ('pending', {'term': 'different'}, 409), ('corrupt', INPUT, 409),
                                          ('duplicate', INPUT, 409), ('duplicate', {'term': 'changed'}, 409)):
                    with self.subTest(key=key, value=value):
                        actual, cache, response = _receipt(address, body=_request(key, value))
                        self.assertEqual((actual, cache), (status, 'no-store'))
                        self.assertEqual(set(response), {'error'})
                        self.assertNotIn(INPUT['term'], response['error'])
                        self.assertNotIn('new key', response['error'])
                        self.assertNotIn('private', response['error'])
                        if key == 'duplicate':
                            self.assertEqual(response['error'], 'trigger receipt cannot be confirmed')
                            with self.assertRaisesRegex(ValueError, 'unresolved' if value == INPUT else 'conflicts'):
                                control.lookup_trigger_receipt({**trigger, "idempotency_key": key, "input": value})
            self.assertIsNone(control.store.lookup_trigger_idempotency(WORKFLOW, VERSION, 'missing'))
            self.assertEqual(control.store.lookup_trigger_idempotency(WORKFLOW, VERSION, 'pending')['status'], 'pending')
            self.assertEqual(control.list_runs(), [])
            self.assertEqual(control.list_audit_events(), before)

    def test_fixed_request_contract_is_authenticated_and_checks_before_lookup(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            with _runtime(config) as address, \
                    patch.object(SqliteControlStore, 'lookup_trigger_idempotency', autospec=True) as lookup:
                self.assertEqual(_receipt(address, body=_request('key'), token='wrong')[0], 401)
                invalid_bodies = ('{}', '{"source":"service-cli","idempotency_key":[],"input":{}}',
                                  '{"source":"service-cli","idempotency_key":"key","input":{"x":1,"x":2}}',
                                  '{"source":"service-cli","idempotency_key":"key","input":{"x":NaN}}',
                                  '{"source":"service-cli","idempotency_key":"key","input":{},"execute":true}')
                for body in invalid_bodies:
                    self.assertEqual(_receipt(address, body=body)[0], 400)
                self.assertEqual(_receipt(address, content_length=1024 * 1024 + 1)[0], 413)
                self.assertEqual(_receipt(address, body=_request('key'), suffix='?input=ignored')[0], 404)
                self.assertEqual(_receipt(address, body=_request('key'), target='%2F')[0], 404)
                self.assertEqual(_receipt(address, body=_request('key'), target='%FF')[0], 404)
                self.assertEqual(_receipt(address, method='GET')[0], 405)
                lookup.assert_not_called()

    def test_compact_saved_receipt_at_byte_limit_remains_readable(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            control = LocalControlPlane(config.state_dir, storage='sqlite')
            receipt = {'trigger_id': 'trigger_saved', 'workflow_id': WORKFLOW, 'workflow_version': VERSION,
                       'run_id': 'run_saved', 'run_status': 'waiting', 'source': 'service-cli',
                       'idempotency_key': 'exact-limit', 'input_keys': ['']}
            key = 'k' * (MAX_SQLITE_TRIGGER_RESPONSE_BYTES - len(json.dumps(receipt, separators=(',', ':'))))
            receipt['input_keys'] = [key]
            value = {key: 'private-value'}
            trigger = normalize_trigger_request({'workflow_id': WORKFLOW, 'version': VERSION,
                'idempotency_key': 'exact-limit', 'source': 'service-cli', 'input': value})
            fingerprint = trigger_request_fingerprint(trigger)
            control.store.claim_trigger_idempotency(WORKFLOW, VERSION, 'exact-limit', fingerprint)
            control.store.complete_trigger_idempotency(WORKFLOW, VERSION, 'exact-limit', fingerprint, receipt)
            with _runtime(config) as (host, port):
                self.assertEqual(post_workflow_trigger(f'http://{host}:{port}', config.auth_token_file, WORKFLOW,
                    VERSION, idempotency_key='exact-limit', trigger_input=value, receipt_only=True), receipt)
            self.assertEqual(control.list_runs(), [])

    def test_lookup_is_single_strict_read_request_and_never_falls_back(self):
        with patch('skill2workflow.service_client.preflight_workflow') as preflight, \
                patch('skill2workflow.service_client._request_json', side_effect=ServiceActionError(status_code=404)) as request:
            with self.assertRaises(ServiceActionError):
                post_workflow_trigger('http://127.0.0.1', Path('/unused/token'), WORKFLOW, 'production',
                                      idempotency_key='key', trigger_input=INPUT, receipt_only=True)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[2], f'/api/v1/trigger-receipts/{WORKFLOW}/production')
            self.assertTrue(request.call_args.kwargs['reject_duplicate_keys'])
            preflight.assert_not_called()
            with self.assertRaises(ValueError):
                post_workflow_trigger('http://127.0.0.1', Path('/unused/token'), WORKFLOW, VERSION,
                                      idempotency_key='key', receipt_only=True, require_ready_input=True)
            request.assert_called_once()
