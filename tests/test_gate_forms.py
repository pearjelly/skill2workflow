from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from tests.test_service import _approval_workflow


class GateFormTests(TestCase):
    def test_vote_replay_compares_nested_form_values_using_json_types(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="service")
            flow = _approval_workflow()
            flow["schema_version"] = "0.3.0"
            flow["nodes"][1].update(form_schema={"type": "object"},
                                    quorum={"required": 2, "approvers": ["alice", "bob"]})
            control.publish_workflow(flow)
            state = control.run_published_workflow(flow["workflow"]["id"], "0.1.0")
            def vote(value):
                return control.resume_published_run(state["run_id"], True, actor_id="alice",
                                                    form={"checks": [value]}, expected_waiting_sequence=len(state["events"]))
            first = vote(1)
            self.assertEqual(vote(1.0), first)
            with self.assertRaisesRegex(ValueError, "already voted differently"):
                vote(True)
            stored = control.get_run(state["run_id"])
            self.assertEqual(sum(e["type"] == "gate_vote_recorded" for e in stored["events"]), 1)

    def test_distinct_authenticated_approvers_validate_forms_and_merge_votes(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="service")
            workflow = _approval_workflow()
            workflow["schema_version"] = "0.3.0"
            gate = workflow["nodes"][1]
            gate.update(quorum={"required": 2, "approvers": ["alice", "bob", "carl"]},
                        form_schema={"type": "object", "properties": {"memo": {"type": "string"}},
                                     "required": ["memo"], "additionalProperties": False})
            control.publish_workflow(workflow)
            state = control.run_published_workflow(workflow["workflow"]["id"], "0.1.0")
            seq = len(state["events"])
            def vote(actor, form):
                return control.resume_published_run(state["run_id"], True, actor_id=actor, form=form,
                                                    expected_waiting_sequence=seq)
            for actor, form in (("alice", {}), ("eve", {"memo": "x"})):
                with self.assertRaises((ValueError, PermissionError)):
                    vote(actor, form)
            first = vote("alice", {"memo": "a"})
            self.assertEqual(first["status"], "waiting")
            self.assertEqual(vote("alice", {"memo": "a"}), first)
            with self.assertRaises(ValueError):
                vote("alice", {"memo": "changed"})
            final = vote("bob", {"memo": "b"})
            self.assertEqual(final["status"], "completed")
            self.assertEqual(final["node_results"]["review"]["output"]["forms"],
                             {"alice": {"memo": "a"}, "bob": {"memo": "b"}})

    def test_group_partial_vote_preserves_parent_wait_sequence_and_invalid_vote_can_retry(self):
        from tests.test_dag_runner import dag
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="service")
            flow = dag()
            branch = flow["nodes"][2]
            branch.update(type="human_gate", connector={"id": "manual", "kind": "manual"},
                          quorum={"required": 2, "approvers": ["alice", "bob"]})
            flow["nodes"][3].update(type="step")
            flow["nodes"][3].pop("connector")
            control.publish_workflow(flow)
            waiting = control.run_published_workflow("fan", "1")
            seq = len(waiting["events"])
            def deliver(actor):
                return control.resume_published_run(waiting["run_id"], True, actor_id=actor, expected_waiting_sequence=seq)
            with self.assertRaises(PermissionError):
                deliver("carol")
            partial = deliver("alice")
            self.assertEqual(partial["status"], "waiting")
            self.assertEqual(len(partial["execution"]["gate_votes"][str(seq)]["votes"]), 1)
            self.assertEqual(deliver("alice")["events"], partial["events"])
            self.assertEqual(deliver("bob")["status"], "completed")


def with_second_approver(config, root):
    import json
    from dataclasses import replace
    token = root / 'second.token'
    token.write_text('secondary-test-key' * 4)
    token.chmod(0o600)
    access = root / 'approvers.json'
    access.write_text(json.dumps({'keys': [{'actor_id': 'second', 'role': 'approver', 'tenant_id': 'default',
                                           'token_file': str(token)}]}))
    access.chmod(0o600)
    return replace(config, access_file=access)


def check_parent_approval(test, control, first, second):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    from tests.test_dag_runner import dag
    from tests.test_service import AUTH_TOKEN
    flow = dag()
    form = {'type': 'object', 'properties': {'memo': {'type': 'string'}}, 'required': ['memo']}
    flow['nodes'][2].update(type='human_gate', connector={'id': 'manual', 'kind': 'manual'}, form_schema=form,
                            quorum={'required': 2, 'approvers': ['local-admin', 'second']})
    flow['nodes'][3]['type'] = 'step'
    flow['nodes'][3].pop('connector')
    control.publish_workflow(flow)
    admin = {'Authorization': 'Bearer ' + AUTH_TOKEN}
    approver = {'Authorization': 'Bearer ' + 'secondary-test-key' * 4}
    reply = first.post('/api/v1/triggers/fan/1?wait_ms=3000', json={}, headers=admin)
    test.assertEqual(reply.json().get('run_status'), 'waiting', reply.text)
    run_id = reply.json()['run_id']
    gate_path = f'/api/v1/runs/{run_id}/approval'
    resume_path = f'/api/v1/runs/{run_id}/resume?wait_ms=3000'
    test.assertEqual(second.get(gate_path).status_code, 401)
    with patch('skill2workflow.engine.signals._decode_sqlite_run_state', side_effect=AssertionError('hydrated a current summary')):
        response = second.get(gate_path, headers=approver)
    test.assertEqual(response.status_code, 200, response.text)
    gate = response.json()['gate']
    test.assertEqual((gate['node']['id'], gate['node']['form_schema'], gate['votes_recorded']), ('left', form, 0))
    # Existing waiting records may have only the older compact read projection.
    child_id = control.get_run(run_id)['execution']['group']['waiting_child']
    with control.executor.store._connection() as db:
        for key in (run_id, child_id):
            projection = json.loads(db.execute('select detail_projection_json from run_summaries where run_id=?', (key,)).fetchone()[0])
            del projection['approval']
            db.execute('update run_summaries set detail_projection_json=? where run_id=?', (json.dumps(projection), key))
    test.assertEqual(second.get(gate_path, headers=approver).json()['gate'], gate)
    sequence = gate['expected_waiting_sequence']
    data = {'approved': True, 'expected_waiting_sequence': sequence}
    test.assertEqual(first.post(resume_path, json=data, headers=admin).status_code, 400)
    data['form'] = {'memo': 'private form value'}
    partial = first.post(resume_path, json=data, headers=admin)
    test.assertEqual(partial.json().get('votes_recorded'), 1, partial.text)
    lookup = second.get(gate_path, headers=approver)
    test.assertEqual(lookup.json()['gate'], {**gate, 'votes_recorded': 1})
    test.assertNotIn('private form value', lookup.text)
    vote_path = f'/api/v1/runs/{run_id}/approval-votes/{sequence}'
    test.assertEqual(second.get(vote_path, headers=admin).json().get('recorded_approved'), True)
    test.assertIsNone(second.get(vote_path, headers=approver).json()['recorded_approved'])
    final = second.post(resume_path, json=data, headers=approver)
    test.assertEqual((final.json().get('status'), final.json().get('votes_recorded')), ('completed', 2), final.text)
    test.assertEqual(first.get(gate_path, headers=admin).json(), {'run_id': run_id, 'gate': None})

    retry = first.post('/api/v1/triggers/fan/1?wait_ms=3000', json={}, headers=admin).json()
    path = '/api/v1/runs/' + retry['run_id']
    data['expected_waiting_sequence'] = first.get(path + '/approval', headers=admin).json()['gate']['expected_waiting_sequence']
    with ThreadPoolExecutor(2) as concurrent:
        votes = [concurrent.submit(client.post, path + '/resume?wait_ms=3000', json=data, headers=headers)
                 for client, headers in ((first, admin), (second, approver))]
        results = [vote.result().json() for vote in votes]
    test.assertEqual(sorted(result.get('votes_recorded', 0) for result in results), [1, 2], results)
    test.assertEqual(control.get_run(retry['run_id'])['status'], 'completed')

    # A vote receipt must identify the same gate visit in the SQL index and the event.
    for ordinal, field in ((sequence, "timestamp"), (sequence + 1, "node_id")):
        with test.subTest(ordinal=ordinal, field=field):
            with control.executor.store._connection() as db:
                key = (run_id, ordinal)
                old = db.execute(f"select {field} from run_events where run_id=? and sequence=?", key).fetchone()[0]
                db.execute(f"update run_events set {field}=? where run_id=? and sequence=?", ("private-alternate", *key))
            try:
                test.assertEqual(second.get(vote_path).status_code, 401)
                damaged = second.get(vote_path, headers=admin)
                test.assertEqual((damaged.status_code, damaged.json()), (503, {"error": "approval unavailable"}))
            finally:
                with control.executor.store._connection() as db:
                    db.execute(f"update run_events set {field}=? where run_id=? and sequence=?", (old, *key))
    test.assertIs(second.get(vote_path, headers=admin).json()["recorded_approved"], True)


class ActiveGateAPITests(TestCase):
    def test_grouped_form_quorum_through_parent_api(self):
        from contextlib import ExitStack
        from fastapi.testclient import TestClient
        from skill2workflow.api.app import create_app
        from skill2workflow.service import RuntimeService
        from tests.test_service import _service_config
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            runtime = RuntimeService(with_second_approver(_service_config(root), root))
            stack.callback(runtime._server.server_close)
            runtime.scheduler.start()
            stack.callback(runtime.scheduler.stop)
            runtime._status = 'ready'
            with TestClient(create_app(runtime)) as client:
                check_parent_approval(self, runtime.control_plane, client, client)
