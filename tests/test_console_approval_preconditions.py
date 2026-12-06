import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.support.http import json_peer, workspace_gateway
from tests.test_approval_preconditions import _service, _sequence
from tests.test_http_json_admission import _post
from tests.test_service import _service_config


def _upstream(status, observed):
    def reply(_path):
        if status != 200:
            return {"error": "guard conflict"}
        approved = json.loads(observed[-1]["body"])["approved"]
        return {"run_id": "run_console", "approved": approved, "status": "waiting"}

    return json_peer("POST", reply, status=status, observed=observed, raw_body=True,
                     fields=("path", "authorization", "body"))


@contextmanager
def _proxy(token_file, *, peer=None, service_url=None):
    with workspace_gateway(peer, service_url=service_url, token_file=token_file, once=False) as port:
        yield ('127.0.0.1', port)


class ConsoleApprovalPreconditionTests(TestCase):
    def test_proxy_preserves_exact_guard_and_legacy_body_without_browser_credentials(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            observed = []
            with _proxy(config.auth_token_file, peer=_upstream(200, observed)) as address:
                for body in ('{"approved":true}', '{"approved":false,"expected_waiting_sequence":7}'):
                    status, payload = _post(address, '/runs/run_console/resume', body)
                    self.assertEqual(status, 200)
                    self.assertEqual(payload['approved'], json.loads(body)['approved'])
                    self.assertNotIn('token', json.dumps(payload))
            self.assertEqual([entry["body"] for entry in observed], [
                b'{"approved":true}', b'{"approved":false,"expected_waiting_sequence":7}'])
            self.assertTrue(all(entry["path"] == '/runs/run_console/resume' for entry in observed))
            self.assertTrue(all(entry["authorization"].startswith('Bearer ') for entry in observed))

    def test_service_refuses_invalid_and_ambiguous_guards_via_the_workspace(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, waiting, config):
            url = "http://{}:{}".format(*service.server_address)
            bodies = [json.dumps({"approved": True, "expected_waiting_sequence": value})
                      for value in (None, True, False, 0, -1, 1.0, "private-guard-canary", 1_000_000_001)]
            bodies += ['{"approved":true,"expected_waiting_sequence":7,"expected_waiting_sequence":8}',
                       '{"approved":true,"expected_waiting_sequence":7,"extra":false}']
            with _proxy(config.auth_token_file, service_url=url) as address:
                for body in bodies:
                    status, payload = _post(address, "/runs/" + waiting["run_id"] + "/resume", body)
                    self.assertEqual(status, 400)
                    self.assertNotIn("private-", json.dumps(payload))
            self.assertEqual(service.control_plane.get_run(waiting["run_id"]), waiting)
            self.assertEqual(runtime.calls, [])

    def test_guarded_upstream_refusal_is_fixed_and_never_retried_without_guard(self):
        with TemporaryDirectory() as directory:
            config = _service_config(Path(directory))
            observed = []
            with _proxy(config.auth_token_file, peer=_upstream(400, observed)) as address:
                status, payload = _post(address, '/runs/run_console/resume',
                                        '{"approved":true,"expected_waiting_sequence":7}')
                self.assertEqual((status, payload), (400, {'error': 'guard conflict'}))
            self.assertEqual(len(observed), 1)
            self.assertEqual(json.loads(observed[0]["body"]), {'approved': True, 'expected_waiting_sequence': 7})
            self.assertNotIn('private-', json.dumps(payload))

    def test_real_proxy_rejects_stale_view_without_consuming_later_gate(self):
        with TemporaryDirectory() as directory, _service(Path(directory)) as (service, runtime, first, config):
            url = 'http://{}:{}'.format(*service.server_address)
            route = '/runs/{}/resume'.format(first['run_id'])
            with _proxy(config.auth_token_file, service_url=url) as address:
                status, _ = _post(address, route, json.dumps({
                    'approved': True, 'expected_waiting_sequence': _sequence(first)}))
                self.assertEqual(status, 200)
                second = service.control_plane.get_run(first['run_id'])
                self.assertEqual(second['current_node'], 'gate_two')
                for approved in (True, False):
                    status, payload = _post(address, route, json.dumps({
                        'approved': approved, 'expected_waiting_sequence': _sequence(first)}))
                    self.assertEqual((status, payload), (409, {'error': 'run is not waiting'}))
                    self.assertEqual(service.control_plane.get_run(first['run_id']), second)
                status, result = _post(address, route, json.dumps({
                    'approved': False, 'expected_waiting_sequence': _sequence(second)}))
                self.assertEqual((status, result['status']), (200, 'failed'))
            self.assertEqual(runtime.calls, ['effect_one'])
            decisions = service.control_plane.list_audit_events(run_id=first['run_id'], event_type='run_resumed')
            self.assertEqual([event['approved'] for event in decisions], [True, False])
