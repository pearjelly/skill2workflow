from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from tests.support.storage_layout import split_layout
from tests.test_approval_concurrency import _RecordingRuntime, _workflow
from tests.test_approval_preconditions import _service
from tests.test_http_json_admission import _post
from tests.test_service import AUTH_TOKEN


def seed_second_gate(directory, storage, projection):
    split_layout(directory, storage)
    runtime = _RecordingRuntime()
    control = LocalControlPlane(Path(directory), storage=storage, connector_runtime=runtime)
    control.publish_workflow(_workflow())
    first = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
    run_id = first['run_id']
    append = control._append_missing_audit_events

    def old_writer(events):
        # Pre-fix resume batches used the writer's UTC clock for run_waiting,
        # not the executor's durable human_gate_waiting timestamp.
        old = [*events[:-1], dict(events[-1], timestamp='2025-01-01T00:00:00.123456+00:00')]
        append(projection(old))

    with patch.object(control, '_append_missing_audit_events', side_effect=old_writer):
        second = control.resume_published_run(run_id)
    return control, runtime, second


class LegacyWaitingAuditTests(TestCase):
    def test_repair_checks_the_read_snapshot_once_and_rechecks_inside_the_writer(self):
        with TemporaryDirectory() as directory:
            control, runtime, state = seed_second_gate(directory, "sqlite", lambda events: [])
            self.addCleanup(control.close)
            store = control.store
            append = store.append_audit_batch_if_missing

            def competing_writer(missing, **options):
                append(missing[:1])
                append(missing, **options)

            with patch.object(store, "missing_audit_events", wraps=store.missing_audit_events) as reads, \
                    patch.object(store, "append_audit_batch_if_missing", side_effect=competing_writer):
                self.assertEqual(control.resume_published_run(state["run_id"]), state)
            self.assertEqual(control.inspect_run_audit(state["run_id"])["status"], "clean")
            self.assertEqual(control.verify_audit_integrity()["status"], "valid")
            self.assertEqual(runtime.calls, ["effect_one"])
            self.assertEqual(reads.call_count, 1)

    def test_third_visit_to_same_gate_can_match_the_last_old_writer_batch(self):
        with TemporaryDirectory() as directory:
            split_layout(directory)
            runtime = _RecordingRuntime()
            control = LocalControlPlane(Path(directory), storage='sqlite', connector_runtime=runtime)
            workflow = _workflow()
            workflow['nodes'][2]['on_success'] = 'gate_one'
            keep = {'start', 'gate_one', 'effect_one', 'end'}
            workflow['nodes'][1]['on_failure'] = 'end'
            workflow['nodes'] = [n for n in workflow['nodes'] if n['id'] in keep]
            next(e for e in workflow['edges'] if e['id'] == 'effect_one_success')['to'] = 'gate_one'
            next(e for e in workflow['edges'] if e['id'] == 'gate_one_failure')['to'] = 'end'
            workflow['edges'] = [e for e in workflow['edges'] if e['from'] in keep]
            control.publish_workflow(workflow)
            state = control.run_published_workflow('workflow_concurrent_approval', '0.1.0')
            rid = state['run_id']
            append = control._append_missing_audit_events
            for day in ('01', '02'):
                def old_writer(rows, day=day):
                    append([*rows[:-1], dict(rows[-1], timestamp=f'2025-01-{day}T00:00:00+00:00')])
                with patch.object(control, '_append_missing_audit_events', side_effect=old_writer):
                    state = control.resume_published_run(rid, expected_waiting_sequence=len(state['events']))
            prefix = control.list_audit_events(run_id=rid)
            final = control.resume_published_run(rid, approved=False, expected_waiting_sequence=len(state['events']))
            self.assertEqual(final['status'], 'completed')
            self.assertEqual(runtime.calls, ['effect_one', 'effect_one'])
            rows = control.list_audit_events(run_id=rid)
            self.assertEqual(rows[:len(prefix)], prefix)
            self.assertEqual([e['approved'] for e in rows if e['type'] == 'run_resumed'], [True, True, False])
            self.assertEqual(control.inspect_run_audit(rid)['status'], 'clean')

    def test_complete_legacy_batch_preserves_its_prefix_and_accepts_one_reviewed_decision(self):
        for storage in ('sqlite', 'json'):
            for guarded in (False, True):
                with self.subTest(storage=storage, guarded=guarded), TemporaryDirectory() as directory:
                    control, runtime, state = seed_second_gate(directory, storage, lambda rows: rows)
                    rid = state['run_id']
                    before = control.list_audit_events(run_id=rid)
                    seq = max(i for i, e in enumerate(state['events'], 1) if e['type'] == 'human_gate_waiting')
                    final = control.resume_published_run(rid, approved=guarded,
                                                         **({'expected_waiting_sequence': seq} if guarded else {}))
                    self.assertEqual(final['status'], 'completed' if guarded else 'failed')
                    self.assertEqual(runtime.calls, ['effect_one', 'effect_two', 'effect_three'] if guarded else ['effect_one'])
                    after = control.list_audit_events(run_id=rid)
                    self.assertEqual(after[:len(before)], before)
                    self.assertEqual([e['approved'] for e in after if e['type'] == 'run_resumed'], [True, guarded])
                    self.assertEqual(sum(e['type'] == 'run_waiting' for e in after), 2)
                    self.assertEqual(control.inspect_run_audit(run_id=rid)['status'], 'clean')

    def test_interrupted_legacy_batch_repairs_missing_evidence_without_deciding(self):
        for storage in ('sqlite', 'json'):
            for prefix in ('none', 'all_but_wait'):
                with self.subTest(storage=storage, prefix=prefix), TemporaryDirectory() as directory:
                    control, runtime, state = seed_second_gate(
                        directory, storage, lambda rows, prefix=prefix: [] if prefix == 'none' else rows[:-1])
                    rid = state['run_id']
                    before = control.list_audit_events(run_id=rid)
                    self.assertEqual(control.resume_published_run(rid, approved=False), state)
                    repaired = control.list_audit_events(run_id=rid)
                    self.assertEqual(repaired[:len(before)], before)
                    self.assertEqual(sum(e['type'] == 'run_waiting' for e in repaired), 2)
                    self.assertEqual([e['approved'] for e in repaired if e['type'] == 'run_resumed'], [True])
                    self.assertEqual(control.inspect_run_audit(run_id=rid)['status'], 'clean')
                    self.assertEqual(control.resume_published_run(rid, approved=False)['status'], 'failed')
                    self.assertEqual(runtime.calls, ['effect_one'])

    def test_counts_alone_or_a_different_payload_cannot_authorize_a_decision(self):
        for storage in ('sqlite', 'json'):
            for label, change in (
                ('order', lambda rows: [*rows[:-2], rows[-1], rows[-2]]),
                ('different wait', lambda rows: [*rows[:-1], dict(rows[-1], workflow_version='other')]),
                ('different decision', lambda rows: [dict(rows[0], approved=1), *rows[1:]]),
                ('conflicting prefix', lambda rows: [dict(rows[0], approved=False)]),
                ('extra wait', lambda rows: [*rows, dict(rows[-1], timestamp='2025-02-01T00:00:00+00:00')]),
                ('unusable time', lambda rows: [*rows[:-1], dict(rows[-1], timestamp='not recorded')]),
            ):
                with self.subTest(storage=storage, issue=label), TemporaryDirectory() as directory:
                    control, runtime, state = seed_second_gate(directory, storage, change)
                    rid = state['run_id']
                    before = control.list_audit_events(run_id=rid)
                    with self.assertRaisesRegex(ValueError, 'waiting.*audit'):
                        control.resume_published_run(rid, approved=False)
                    self.assertEqual(control.get_run(rid), state)
                    self.assertEqual(control.list_audit_events(run_id=rid), before)
                    self.assertEqual(runtime.calls, ['effect_one'])

    def test_service_returns_conflict_without_appending_another_wait_or_deciding(self):
        with TemporaryDirectory() as directory, _service(Path(directory), legacy=True) as (service, runtime, first, _):
            control, rid = service.control_plane, first['run_id']
            append = control._append_missing_audit_events

            def ambiguous_history(rows):
                append([*rows[:-1], dict(rows[-1], timestamp='unknown')])

            with patch.object(control, '_append_missing_audit_events', side_effect=ambiguous_history):
                second = control.resume_published_run(rid)
            before = control.list_audit_events(run_id=rid)
            response = _post(service.server_address, '/runs/{}/resume'.format(rid),
                             '{"approved":false}', token=AUTH_TOKEN)
            self.assertEqual(response, (409, {'error': 'waiting run audit requires review'}))
            self.assertEqual(control.get_run(rid), second)
            self.assertEqual(control.list_audit_events(run_id=rid), before)
            self.assertEqual(runtime.calls, ['effect_one'])
