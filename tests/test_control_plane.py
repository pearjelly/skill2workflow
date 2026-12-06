import json
import importlib.util
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from scripts.skill2workflow_testing.service import approval_workflow, linear_workflow
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack, closing
from tests.support.workflows import bearer_header, tool_workflow
from tests.support.http import ConnectorPeer
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.support.state import StateWorkspaceTestCase, published_control
from unittest.mock import patch

from tests.support.sqlite import install_run_fixture
from skill2workflow.connectors import ConnectorRuntime, ExternalConnector
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.credentials import StaticCredentialProvider
from skill2workflow.artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES
from skill2workflow.storage import MAX_SQLITE_TRIGGER_RESPONSE_BYTES
from skill2workflow.triggers import TriggerIdempotencyError


def _race(state_dir, *operations):
    """Run independent service connections through the same transaction boundary."""
    barrier = threading.Barrier(len(operations))
    def run(operation):
        control = LocalControlPlane(state_dir, storage="sqlite")
        barrier.wait(timeout=10)
        return operation(control)

    results, failures = [], []
    with ThreadPoolExecutor(max_workers=len(operations)) as workers:
        futures = [workers.submit(run, operation) for operation in operations]
        for future in futures:
            try:
                results.append(future.result())
            except Exception as error:
                failures.append(error)
    return results, failures


def _publish(workflow):
    return lambda operator: operator.publish_workflow(workflow)


def _control_trigger(version, key, **fields):
    return {"workflow_id": "workflow_control", "version": version, "idempotency_key": key, **fields}


def check_racing_trigger_claim(test, control, request):
    from skill2workflow.triggers import normalize_trigger_request, trigger_request_fingerprint

    fingerprint = trigger_request_fingerprint(normalize_trigger_request(request))
    validate = control._validate_trigger_input

    def competing_row(*args):
        validate(*args)
        with control.store._connection() as db:
            db.execute("insert into trigger_idempotency values (?,?,?,?,'claimed','','now','now')",
                       (request["workflow_id"], request["version"], request["idempotency_key"], fingerprint))

    before = control.list_runs(), control.list_audit_events()
    with patch.object(control, "_validate_trigger_input", side_effect=competing_row):
        with test.assertRaises(TriggerIdempotencyError) as refused:
            control.trigger_workflow(request)
    test.assertEqual(refused.exception.reason, "unresolved")
    test.assertEqual((control.list_runs(), control.list_audit_events()), before)


def check_deadline_sweep_without_idle_writer(case, control):
    """A held writer must not delay an idle tick, even with live timers or repaired history."""
    clock = _TestClock()
    workflow = _approval_workflow("8.0.0")
    workflow["policies"] = {"workflow_timeout_ms": 5}
    control.publish_workflow(workflow)
    control.executor._clock = clock
    store = control.executor.store

    def idle_tick():
        with ThreadPoolExecutor(1) as worker, ExitStack() as locks:
            locks.enter_context(store._writer())
            if not control._unified:
                locks.enter_context(control.store._writer())
            tick = worker.submit(control.expire_workflow_deadlines, clock())
            case.assertEqual(tick.result(timeout=5)["expired_count"], 0)

    idle_tick()
    def lost_lease():
        raise ValueError("lease changed")
    with case.assertRaisesRegex(ValueError, "lease changed"):
        control.expire_workflow_deadlines(clock(), write_guard=lost_lease)
    first = control.run_published_workflow("workflow_control", "8.0.0")["run_id"]
    idle_tick()
    clock.advance(5)
    expired, = control.executor.expire_workflow_deadlines(clock())
    case.assertEqual(expired["run_id"], first)
    case.assertEqual(control.list_audit_events(run_id=first, event_type="run_failed"), [])
    case.assertEqual(control.expire_workflow_deadlines(clock()), {"expired_count": 0, "audit_candidate_count": 1})

    second = control.run_published_workflow("workflow_control", "8.0.0")["run_id"]
    clock.advance(5)
    case.assertEqual(control.expire_workflow_deadlines(clock())["expired_count"], 1)
    idle_tick()
    for run_id in (first, second):
        terminal, = control.list_audit_events(run_id=run_id, event_type="run_failed")
        case.assertEqual(terminal["error_code"], "workflow_timeout")
        case.assertEqual(control.inspect_run_audit(run_id)["status"], "clean")


def check_artifact_report_snapshot(case, control, remove_record):
    control.publish_workflow(_workflow("1.0.0"))
    stable = control.inspect_workflow_artifacts()
    count = control.store.count_referenced_artifacts

    def remove_after_count():
        observed = count()
        remove_record()
        return observed

    with patch.object(control.store, "count_referenced_artifacts", side_effect=remove_after_count):
        case.assertEqual(control.inspect_workflow_artifacts(), stable)
    updated = control.inspect_workflow_artifacts()["summary"]
    case.assertEqual(updated["registry_records"], 0)
    case.assertEqual(updated["orphaned"], int(control.storage == "sqlite"))


class ControlPlaneTests(StateWorkspaceTestCase):
    def test_unkeyed_execution_checks_its_published_artifact_once_before_starting(self):
        control = published_control(self.root, _workflow("1.0.0"))
        with patch.object(control, "_read_recorded_workflow", wraps=control._read_recorded_workflow) as reads:
            receipt = control.trigger_workflow({"workflow_id": "workflow_control", "version": "1.0.0"})
        self.assertEqual(receipt["run_status"], "completed")
        self.assertEqual(reads.call_count, 1)

    def test_existing_row_cannot_grant_a_new_reservation_at_claim_time(self):
        control = published_control(self.root, _workflow("1.0.0"))
        check_racing_trigger_claim(self, control, _control_trigger("1.0.0", "contended"))

    def test_unavailable_alias_does_not_replay_completed_receipt(self):
        control = published_control(self.root, _workflow('1.0.0'))
        control.promote_workflow('workflow_control', '1.0.0', alias='production')
        request = _control_trigger('production', 'alias-removed')
        control.trigger_workflow(request)
        control.deprecate_workflow('workflow_control', '1.0.0')
        with self.assertRaises(ValueError):
            control.trigger_workflow(request)
        self.assertEqual(len(control.list_runs()), 1)

    def test_json_alias_trigger_still_validates_current_input_contract(self):
        control = LocalControlPlane(self.root, storage='json')
        for version, field in (('1.0.0', 'old'), ('2.0.0', 'new')):
            workflow = _workflow(version=version)
            workflow['input_schema'] = {'type': 'object', 'properties': {field: {'type': 'string'}},
                                        'required': [field], 'additionalProperties': False}
            control.publish_workflow(workflow)
        control.promote_workflow('workflow_control', '1.0.0', alias='production')
        request = _control_trigger('production', 'key', input={'old': 'value'})
        original = control.trigger_workflow(request)
        control.promote_workflow('workflow_control', '2.0.0', alias='production')
        self.assertEqual(control.trigger_workflow(request), original)
        with self.assertRaisesRegex(ValueError, 'required trigger input property is missing'):
            control.trigger_workflow({**request, 'idempotency_key': 'new'})
        self.assertEqual(len(control.list_runs()), 1)

    def test_alias_replay_ignores_new_input_contract_but_new_keys_still_validate(self):
        with ConnectorPeer() as server:
            root = self.root
            control = LocalControlPlane(root, storage='sqlite')
            first_workflow = _connector_workflow('1.0.0', server.endpoint)
            second_workflow = _connector_workflow('2.0.0', server.endpoint)
            for workflow, field in ((first_workflow, 'old'), (second_workflow, 'new')):
                workflow['input_schema'] = {'type': 'object', 'properties': {field: {'type': 'string'}},
                                            'required': [field], 'additionalProperties': False}
                control.publish_workflow(workflow)
            control.promote_workflow('workflow_connector', '1.0.0', alias='production')
            request = {'workflow_id': 'workflow_connector', 'version': 'production', 'source': 'partner',
                       'idempotency_key': 'alias-example', 'input': {'old': 'value'}}
            first = control.trigger_workflow(request)
            control.promote_workflow('workflow_connector', '2.0.0', alias='production')
            audit_before = control.list_audit_events()
            self.assertEqual(control.trigger_workflow({**request, 'trigger_id': 'retry'}), first)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(control.list_audit_events(), audit_before)
            with self.assertRaises(TriggerIdempotencyError) as changed:
                control.trigger_workflow({**request, 'input': {'old': 'different'}})
            self.assertEqual(changed.exception.reason, 'conflict')
            with self.assertRaisesRegex(ValueError, 'required trigger input property is missing'):
                control.trigger_workflow({**request, 'idempotency_key': 'new-invalid'})
            with self.assertRaisesRegex(ValueError, 'required trigger input property is missing'):
                control.trigger_workflow({**request, 'idempotency_key': ''})
            with closing(sqlite3.connect(root / 'state.sqlite3')) as connection:
                self.assertEqual(connection.execute('select count(*) from trigger_idempotency').fetchone()[0], 1)
            with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
                connection.execute("update trigger_idempotency set status = 'pending'")
            with self.assertRaises(TriggerIdempotencyError) as pending:
                control.trigger_workflow(request)
            self.assertEqual(pending.exception.reason, 'unresolved')
            with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
                connection.execute("update trigger_idempotency set status = 'completed'")
            current = control.trigger_workflow({**request, 'idempotency_key': 'new-valid', 'input': {'new': 'value'}})
            self.assertEqual(current['workflow_version'], '2.0.0')
            self.assertEqual(len(server.requests), 2)
            self.assertEqual(len(control.list_runs()), 2)

    def test_validation_failure_rechecks_completed_claim_created_during_validation(self):
        root = self.root
        control = published_control(root, _workflow('1.0.0'))
        request = _control_trigger('1.0.0', 'race-key')
        first = control.trigger_workflow(request)
        with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
            row = connection.execute('select * from trigger_idempotency').fetchone()
            connection.execute('delete from trigger_idempotency')
        def complete_then_refuse(*args, **kwargs):
            with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
                connection.execute('insert into trigger_idempotency values (?, ?, ?, ?, ?, ?, ?, ?)', row)
            raise ValueError('synthetic schema change')
        with patch.object(control, '_validate_trigger_input', side_effect=complete_then_refuse):
            replay = control.trigger_workflow(request)
        self.assertEqual(replay, first)
        self.assertEqual(len(control.list_runs()), 1)

    def test_sqlite_valid_receipt_replays_legacy_unicode_and_whitespace_metadata(self):
        control = published_control(self.root, _workflow('14.1.0'))
        request = _control_trigger('14.1.0', 'receipt-002',
                      trigger_id='  ', source=' 源😀 ', input={'': 'empty-name', '名称': '测试'})
        first = control.trigger_workflow(request)
        replay = control.trigger_workflow({**request, 'trigger_id': 'new-trigger'})
        self.assertEqual(replay, first)
        self.assertEqual(first['trigger_id'], '  ')
        self.assertEqual(first['source'], ' 源😀 ')
        self.assertEqual(first['input_keys'], ['', '名称'])
        self.assertEqual(len(control.list_runs()), 1)

    def test_sqlite_trigger_rejects_structurally_corrupt_receipts_without_second_http_effect(self):
        with ConnectorPeer() as server:
            root = self.root
            control = published_control(root, _connector_workflow('14.0.0', server.endpoint))
            request = {'workflow_id': 'workflow_connector', 'version': '14.0.0',
                       'source': 'partner', 'idempotency_key': 'receipt-001',
                       'input': {'customer_id': 'synthetic'}}
            first = control.trigger_workflow(request)
            before_audit = control.list_audit_events()
            cases = [
                {},
                {key: value for key, value in first.items() if key != 'run_id'},
                {**first, 'run_id': None},
                {**first, 'run_id': ''},
                {**first, 'trigger_id': '\ud800'},
                {**first, 'workflow_id': 'wrong-workflow'},
                {**first, 'workflow_version': ''},
                {**first, 'run_status': 7},
                {**first, 'source': 'different-source'},
                {**first, 'idempotency_key': 'different-key'},
                {**first, 'input_keys': ['other']},
                {**first, 'private_extra': 'private-canary'},
            ]
            for index, corrupt in enumerate(cases):
                with self.subTest(case=index):
                    raw = json.dumps(corrupt, ensure_ascii=True)
                    with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
                        connection.execute('update trigger_idempotency set response_json = ?', (raw,))
                    with self.assertRaises(TriggerIdempotencyError) as caught:
                        control.trigger_workflow(request)
                    self.assertEqual(caught.exception.reason, 'unresolved')
                    self.assertNotIn('private-canary', str(caught.exception))
                    self.assertEqual(len(server.requests), 1)
                    self.assertEqual(len(control.list_runs()), 1)
                    self.assertEqual(control.list_audit_events(), before_audit)
                    with closing(sqlite3.connect(root / 'state.sqlite3')) as connection:
                        self.assertEqual(connection.execute('select response_json from trigger_idempotency').fetchone()[0], raw)
            with closing(sqlite3.connect(root / 'state.sqlite3')) as connection, connection:
                connection.execute('update trigger_idempotency set response_json = ?', (json.dumps(first),))
            self.assertEqual(control.trigger_workflow(request), first)
            self.assertEqual(len(server.requests), 1)

    def test_sqlite_registry_readiness_check_does_not_load_records(self):
        control = published_control(self.root, _workflow("1.0.0"))
        with patch.object(
            control,
            "list_workflows",
            side_effect=AssertionError("readiness loaded the full workflow registry"),
        ):
            count = control.check_workflow_registry()

        self.assertEqual(count, 1)

    def test_sqlite_alias_resolution_does_not_load_global_registry(self):
        control = published_control(self.root, _workflow("1.0.0"), _workflow("2.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        with patch.object(
            control.store,
            "load_index",
            side_effect=AssertionError("trigger resolution loaded the global registry"),
        ):
            resolved = control.resolve_workflow_version(
                "workflow_control", "production"
            )

        self.assertEqual(resolved, "1.0.0")

    def test_sqlite_alias_lookup_and_promotion_skip_unrelated_versions(self):
        from skill2workflow.storage import _decode_sqlite_workflow_record

        control = LocalControlPlane(self.root, storage="sqlite")
        for number in range(1, 13):
            control.publish_workflow(_workflow(version=f"{number}.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        with patch("skill2workflow.storage._decode_sqlite_workflow_record",
                   wraps=_decode_sqlite_workflow_record) as decode:
            self.assertEqual(control.resolve_workflow_version("workflow_control", "production"), "1.0.0")
            self.assertEqual(decode.call_count, 1)
            decode.reset_mock()
            control.promote_workflow("workflow_control", "12.0.0", alias="production",
                                     expected_current_version="1.0.0")
            decoded_versions = {
                _decode_sqlite_workflow_record(call.args[0])["version"] for call in decode.call_args_list
            }
            self.assertEqual(decoded_versions, {"1.0.0", "12.0.0"})
        self.assertEqual(control.resolve_workflow_version("workflow_control", "production"), "12.0.0")

    def test_sqlite_alias_index_rolls_back_with_failed_promotion_audit(self):
        control = published_control(self.root, _workflow("1.0.0"), _workflow("2.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        before = control.list_audit_events()
        with patch("skill2workflow.storage._append_audit_connection", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):
                control.promote_workflow("workflow_control", "2.0.0", alias="production",
                                         expected_current_version="1.0.0")
        self.assertEqual(control.resolve_workflow_version("workflow_control", "production"), "1.0.0")
        self.assertEqual(control.list_audit_events(), before)
        control.deprecate_workflow("workflow_control", "1.0.0")
        self.assertEqual(control.resolve_workflow_version("workflow_control", "production"), "production")

    def test_timeout_terminal_audit_contains_fixed_error_code(self):
        cases = (("default_timeout_ms", "execution_timeout"), ("workflow_timeout_ms", "workflow_timeout"),
                 ("timeout_ms", "node_timeout"))
        for setting, code in cases:
            with self.subTest(setting=setting):
                workflow = _connector_workflow("8.0.0", "https://unused.invalid")
                if setting == "timeout_ms":
                    workflow["nodes"][1][setting] = 5
                else:
                    workflow["policies"] = {setting: 5}
                control = LocalControlPlane(self.root / setting, storage="sqlite")
                control.publish_workflow(workflow)
                clock = _TestClock()
                control.executor._clock = clock
                control.executor.connector_runtime = _AdvancingConnectorRuntime(clock)
                state = control.run_published_workflow("workflow_connector", "8.0.0")
                last = control.list_audit_events(run_id=state["run_id"])[-1]
                self.assertEqual((state["status"], last["type"], last["error_code"]), ("failed", "run_failed", code))

    def control_with_deadline(self, workflow):
        clock = _TestClock()
        workflow["policies"] = {"workflow_timeout_ms": 5}
        control = published_control(self.root, workflow)
        control.executor._clock = clock
        return control, clock

    def test_idle_sweep_preserves_writer_capacity_for_unified_and_split_workspaces(self):
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker

        for layout in ("unified", "split"):
            with self.subTest(layout=layout):
                root = self.root / layout
                if layout == "split":
                    write_state_layout_marker(root, layout=SPLIT_STATE_LAYOUT_VERSION)
                with closing(LocalControlPlane(root, storage="sqlite")) as control:
                    check_deadline_sweep_without_idle_writer(self, control)

    def test_split_timeout_repair_keeps_other_writers_terminal_timestamp(self):
        from tests.support.storage_layout import split_layout

        split_layout(self.root)
        with closing(LocalControlPlane(self.root, storage="sqlite")) as control, \
                closing(LocalControlPlane(self.root, storage="sqlite")) as other:
            clock = _TestClock()
            run_id = "run_old_timeout"
            control.executor.store.save({"run_id": run_id, "status": "waiting", "current_node": "gate",
                                         "execution": {"workflow_timeout_ms": 5, "workflow_deadline_at": clock()},
                                         "workflow_id": "review", "workflow_version": "1", "events": []})
            expired, = control.executor.expire_workflow_deadlines(clock())
            self.assertEqual(expired["run_id"], run_id)
            historical = {"run_id": run_id, "type": "run_failed", "workflow_id": "review",
                          "workflow_version": "1", "timestamp": "2020-01-01T01:02:03+00:00", "error_code": "workflow_timeout"}

            write_batch = control.store._write_audit_batch
            def finish_other_repair(events, **options):
                other.store.append_audit(historical)
                return write_batch(events, **options)

            with patch.object(control.store, "_write_audit_batch", side_effect=finish_other_repair):
                self.assertEqual(control.expire_workflow_deadlines(clock()),
                                 {"expired_count": 0, "audit_candidate_count": 1})
            self.assertEqual(control.list_audit_events(run_id=run_id, event_type="run_failed"), [historical])
            self.assertEqual(control.verify_audit_integrity()["status"], "valid")

    def test_workflow_deadline_sweeper_reconciles_terminal_audit_and_is_idempotent(self):
        control, clock = self.control_with_deadline(_approval_workflow("8.0.0"))
        waiting = control.run_published_workflow("workflow_control", "8.0.0")
        clock.advance(5)
        first = control.expire_workflow_deadlines(clock())
        second = control.expire_workflow_deadlines(clock())
        events = control.list_audit_events(run_id=waiting["run_id"])
        report = control.inspect_run_audit(waiting["run_id"])

        self.assertEqual(first["expired_count"], 1)
        self.assertEqual(second["expired_count"], 0)
        self.assertEqual([event["type"] for event in events].count("run_failed"), 1)
        self.assertEqual(events[-1]["error_code"], "workflow_timeout")
        self.assertEqual(report["status"], "clean")

    def test_waiting_deadline_scan_advances_past_future_deadlines_and_ignores_input_keys(self):
        clock = _TestClock()
        control = LocalControlPlane(self.root, storage="sqlite")
        store = control.executor.store
        future = (clock.current + timedelta(days=1)).isoformat()
        for run_id, deadline in (("run_first", future), ("run_second", clock())):
            store.save({"run_id": run_id, "status": "waiting", "current_node": "review",
                        "execution": {"workflow_deadline_at": deadline, "workflow_timeout_ms": 5},
                        "context": {"input": {"workflow_deadline_at": ""}}, "events": []})
        self.assertEqual(control.expire_workflow_deadlines(clock(), limit=1)["expired_count"], 1)
        self.assertEqual(control.expire_workflow_deadlines(clock(), limit=1)["expired_count"], 0)
        self.assertEqual(store.load("run_first")["status"], "waiting")
        self.assertEqual(store.load("run_second")["status"], "failed")

    def test_deadline_sweep_does_not_decode_future_unrelated_or_already_audited_states(self):
        from skill2workflow.storage import _decode_sqlite_run_state

        clock = _TestClock()
        control = LocalControlPlane(self.root, storage="sqlite")
        store = control.executor.store
        future = (clock.current + timedelta(days=1)).isoformat()
        store.save({"run_id": "run_future", "status": "waiting",
                    "execution": {"workflow_deadline_at": future}, "context": {"input": "future"}})
        store.save({"run_id": "run_no_deadline", "status": "waiting", "context": {"input": "waiting"}})
        store.save({"run_id": "run_other_failure", "status": "failed",
                    "context": {"input": "workflow_timeout"}})
        store.save({"run_id": "run_audited", "status": "failed", "error_code": "workflow_timeout",
                    "context": {"input": "audited"}})
        control.store.append_audit({"run_id": "run_audited", "type": "run_failed"})
        store.save({"run_id": "run_due", "status": "waiting",
                    "execution": {"workflow_deadline_at": clock()}, "context": {"input": "due"}})
        decoded = []
        def record_decode(*args, **kwargs):
            state = _decode_sqlite_run_state(*args, **kwargs)
            decoded.append(state["run_id"])
            return state
        with patch("skill2workflow.storage._decode_sqlite_run_state", side_effect=record_decode):
            result = control.expire_workflow_deadlines(clock())
        self.assertEqual(result["expired_count"], 1)
        self.assertEqual(decoded, ["run_due"])

    def test_deadline_commit_rolls_back_if_its_audit_cannot_be_written(self):
        control, clock = self.control_with_deadline(_approval_workflow("8.0.0"))
        runs = [control.run_published_workflow("workflow_control", "8.0.0")["run_id"] for _ in range(3)]
        clock.advance(5)
        with patch("skill2workflow.storage._append_audit_connection", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):
                control.expire_workflow_deadlines(clock(), limit=3)
        # Every expiry and its terminal audit row share the same commit.
        self.assertTrue(all(control.get_run(run_id)["status"] == "waiting" for run_id in runs))
        restarted = LocalControlPlane(self.root, storage="sqlite")
        for _ in range(7):
            restarted.expire_workflow_deadlines(clock(), limit=1)
        for run_id in runs:
            with self.subTest(run_id=run_id):
                events = restarted.list_audit_events(run_id=run_id, event_type="run_failed")
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["error_code"], "workflow_timeout")
                self.assertEqual(restarted.inspect_run_audit(run_id)["status"], "clean")

    def test_deadline_recovery_does_not_duplicate_an_existing_terminal_audit(self):
        control, clock = self.control_with_deadline(_connector_workflow("8.0.0", "https://unused.invalid"))
        control.executor.connector_runtime = _AdvancingConnectorRuntime(clock)
        def append_legacy_terminal_timestamp(events):
            events[-1]["timestamp"] = "2026-08-13T00:00:01+00:00"
            control.store.append_audit_batch(events)

        with patch.object(control, "_append_missing_audit_events", side_effect=append_legacy_terminal_timestamp):
            state = control.run_published_workflow("workflow_connector", "8.0.0")
        self.assertNotEqual(state["events"][-1]["timestamp"], "2026-08-13T00:00:01+00:00")
        existing, = control.list_audit_events(run_id=state["run_id"], event_type="run_failed")
        self.assertEqual(existing["timestamp"], "2026-08-13T00:00:01+00:00")
        control.expire_workflow_deadlines(clock())
        self.assertEqual(control.list_audit_events(run_id=state["run_id"], event_type="run_failed"),
                         [existing])
        self.assertEqual(control.inspect_run_audit(state["run_id"])["status"], "clean")

    def test_deadline_repair_budget_survives_a_full_new_expiry_batch(self):
        clock = _TestClock()
        control = LocalControlPlane(self.root, storage="sqlite")
        for run_id in ("run_first", "run_second"):
            control.executor.store.save({
                "run_id": run_id, "status": "waiting", "current_node": "review",
                "execution": {"workflow_deadline_at": clock(), "workflow_timeout_ms": 5}, "events": [],
            })
        expired, = control.executor.expire_workflow_deadlines(clock(), limit=1)
        self.assertEqual(expired["run_id"], "run_first")
        self.assertEqual(control.list_audit_events(run_id="run_first"), [])
        sweep = control.expire_workflow_deadlines(clock(), limit=1)
        self.assertEqual(sweep, {"expired_count": 1, "audit_candidate_count": 2})
        for run_id in ("run_first", "run_second"):
            terminal, = control.list_audit_events(run_id=run_id, event_type="run_failed")
            self.assertEqual(terminal["error_code"], "workflow_timeout")

    def test_deadline_repair_and_initial_publisher_share_terminal_evidence(self):
        clock = _TestClock()
        workflow = _connector_workflow("8.0.0", "https://unused.invalid")
        workflow["policies"] = {"workflow_timeout_ms": 5}
        # Reproduce the historical two-database interleaving.
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
        write_state_layout_marker(self.root, layout=SPLIT_STATE_LAYOUT_VERSION)
        control = LocalControlPlane(self.root, storage="sqlite")
        recovery = LocalControlPlane(self.root, storage="sqlite")
        control.publish_workflow(workflow)
        control.executor._clock = clock
        control.executor.connector_runtime = _AdvancingConnectorRuntime(clock)
        runtime_audit = control._runtime_audit_events

        def repair_after_state_commit(*args, **kwargs):
            self.assertEqual(recovery.expire_workflow_deadlines(clock(), limit=1)["audit_candidate_count"], 1)
            return runtime_audit(*args, **kwargs)

        with patch.object(control, "_runtime_audit_events", side_effect=repair_after_state_commit):
            state = control.run_published_workflow("workflow_connector", "8.0.0")
        terminal, = control.list_audit_events(run_id=state["run_id"], event_type="run_failed")
        self.assertEqual(terminal["timestamp"], state["events"][-1]["timestamp"])
        self.assertEqual(control.inspect_run_audit(state["run_id"])["status"], "clean")

    def test_ingress_authentication_audit_is_strictly_allowlisted(self):
        control = LocalControlPlane(self.root, storage="sqlite")

        control.record_ingress_authentication(
            False,
            "POST secret-method",
            "secret-route",
            reason="secret-reason",
        )
        event = control.list_audit_events()[0]

        self.assertEqual(
            event,
            {
                "type": "ingress_authentication_denied",
                "method": "OTHER",
                "route": "unknown",
                "reason": "unspecified",
                "timestamp": event["timestamp"],
            },
        )

    def test_human_gate_resume_is_a_persisted_ingress_route_class(self):
        control = LocalControlPlane(self.root, storage="sqlite")
        control.record_ingress_authentication(True, "POST", "run_resume")
        event = control.list_audit_events()[0]

        self.assertEqual(event["type"], "ingress_authenticated")
        self.assertEqual(event["method"], "POST")
        self.assertEqual(event["route"], "run_resume")

    def test_recurring_schedule_audit_projects_only_the_changed_fields(self):
        schedule = "schedule_hourly_report"
        cases = (
            ("record_recurring_schedule_change", {"enabled": False, "changed": True}, "recurring_schedule_updated"),
            ("record_recurring_schedule_deleted", {"deleted": False}, "recurring_schedule_deleted"),
            ("record_recurring_schedule_patched", {"changed": True}, "recurring_schedule_patched"),
        )
        for operation, fields, kind in cases:
            with self.subTest(operation=operation):
                control = LocalControlPlane(self.root / kind, storage="sqlite")
                if kind == "recurring_schedule_patched":
                    control.record_ingress_authentication(True, "PATCH", "recurring_schedule_patch")
                getattr(control, operation)(schedule, **fields)
                events = control.list_audit_events()
                if kind == "recurring_schedule_patched":
                    ingress, event = events
                    self.assertEqual((ingress["method"], ingress["route"]), ("PATCH", "recurring_schedule_patch"))
                else:
                    event, = events
                self.assertEqual(event, {"type": kind, "schedule_id": schedule, "timestamp": event["timestamp"], **fields})

    def test_publish_workflow_persists_immutable_version_and_audit(self):
        workflow = _workflow(version="1.0.0")

        control = LocalControlPlane(self.root)
        record = control.publish_workflow(workflow)
        stored = control.get_workflow("workflow_control", "1.0.0")
        audit_events = control.list_audit_events()

        changed = _workflow(version="1.0.0")
        changed["nodes"][0]["title"] = "Changed Start"
        with self.assertRaisesRegex(ValueError, "immutable"):
            control.publish_workflow(changed)

        self.assertEqual(record["workflow_id"], "workflow_control")
        self.assertEqual(record["version"], "1.0.0")
        self.assertEqual(record["status"], "published")
        self.assertEqual(stored["workflow"]["status"], "published")
        self.assertEqual(audit_events[0]["type"], "workflow_published")
        self.assertEqual(audit_events[0]["workflow_id"], "workflow_control")
        self.assertIn("checksum", record)

    def test_sqlite_concurrent_publication_preserves_each_version_and_audit(self):
        state_dir = self.root
        bootstrap = published_control(state_dir, _workflow("1.0.0"))
        results, failures = _race(state_dir, *(_publish(_workflow(v)) for v in ("2.0.0", "3.0.0")))
        published_versions = [record["version"] for record in results]

        records = {
            record["version"]: record for record in bootstrap.list_workflows()
        }
        audits = bootstrap.list_audit_events()

        self.assertEqual(sorted(published_versions), ["2.0.0", "3.0.0"])
        self.assertEqual(failures, [])
        self.assertEqual(
            sorted(records), ["1.0.0", "2.0.0", "3.0.0"]
        )
        self.assertEqual(
            [event["type"] for event in audits].count("workflow_published"),
            3,
        )

    def test_sqlite_concurrent_same_version_publication_is_idempotent(self):
        state_dir = self.root
        workflow = _workflow(version="1.0.0")
        results, failures = _race(state_dir, _publish(workflow), _publish(workflow))

        records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()
        audits = LocalControlPlane(state_dir, storage="sqlite").list_audit_events()

        self.assertEqual(failures, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["version"], "1.0.0")
        self.assertEqual(
            [event["type"] for event in audits].count("workflow_published"),
            1,
        )

    def test_concurrent_different_content_same_version_fails_closed(self):
        state_dir = self.root
        LocalControlPlane(state_dir, storage="sqlite")
        first = _workflow(version="1.0.0")
        second = _workflow(version="1.0.0")
        second["nodes"][0]["title"] = "Different immutable release"
        successes, failures = _race(state_dir, _publish(first), _publish(second))

        control = LocalControlPlane(state_dir, storage="sqlite")
        record = control.list_workflows()[0]
        stored = control.get_workflow("workflow_control", "1.0.0")

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValueError)
        self.assertIn("published workflow version is immutable", str(failures[0]))
        self.assertEqual(record["version"], "1.0.0")
        self.assertIn(
            stored["nodes"][0]["title"],
            {"Start", "Different immutable release"},
        )

    def test_sqlite_publication_rolls_back_registry_when_audit_append_fails(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")
        with patch(
            "skill2workflow.storage._append_audit_connection",
            side_effect=RuntimeError("audit append failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "audit append failed"):
                control.publish_workflow(_workflow(version="1.0.0"))

        self.assertEqual(control.list_workflows(), [])
        self.assertEqual(control.list_audit_events(), [])
        self.assertFalse(
            (state_dir / "workflows" / "workflow_control" / "1.0.0.json").exists()
        )
        record = control.publish_workflow(_workflow(version="1.0.0"))

        self.assertEqual(record["version"], "1.0.0")

    def test_published_run_audit_batch_is_all_or_nothing(self):
        from skill2workflow.storage import _append_audit_connection
        def fail_after_first(db, event, previous_digest=None):
            if previous_digest is not None:
                raise RuntimeError("run audit append failed")
            return _append_audit_connection(db, event)

        state_dir = self.root
        control = published_control(state_dir, _workflow("1.0.0"))
        with patch(
            "skill2workflow.storage._append_audit_connection",
            side_effect=fail_after_first,
        ):
            with self.assertRaisesRegex(RuntimeError, "run audit append failed"):
                control.run_published_workflow("workflow_control", "1.0.0")

        runs = control.list_runs()
        audit_types = [event["type"] for event in control.list_audit_events()]

        self.assertEqual(runs[0]["status"], "running")
        self.assertEqual(audit_types, ["workflow_published", "run_started"])

    def test_run_audit_consistency_report_detects_missing_and_duplicate_events(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.0.0"))
        state = control.run_published_workflow("workflow_control", "1.0.0")
        run_id = state["run_id"]

        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection, connection:
            connection.execute(
                "delete from audit_events where run_id = ? and event_type = 'run_completed'",
                (run_id,),
            )
        control.store.append_audit(
            {
                "type": "run_started",
                "run_id": run_id,
                "workflow_id": "workflow_control",
                "workflow_version": "1.0.0",
                "timestamp": "synthetic-duplicate",
            }
        )

        report = control.inspect_run_audit(run_id=run_id)

        self.assertEqual(
            report["schema_version"],
            "skill2workflow-run-audit-report-0.1.0",
        )
        self.assertEqual(report["status"], "attention")
        self.assertEqual(report["summary"]["checked_runs"], 1)
        run_report = report["runs"][0]
        self.assertEqual(run_report["missing"], [{"type": "run_completed", "count": 1}])
        self.assertEqual(run_report["duplicate"], [{"type": "run_started", "count": 1}])
        self.assertEqual(run_report["unexpected"], [])
        self.assertNotIn("synthetic-duplicate", json.dumps(report))

    def test_run_audit_consistency_report_is_clean_for_waiting_and_resumed_run(self):
        state_dir = self.root
        control = published_control(state_dir, _approval_workflow("1.0.0"))
        waiting = control.run_published_workflow("workflow_control", "1.0.0")
        control.resume_published_run(waiting["run_id"], approved=True)

        report = control.inspect_run_audit()

        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["checked_runs"], 1)
        self.assertEqual(report["summary"]["attention_runs"], 0)

    def test_run_audit_consistency_report_is_clean_for_waiting_run(self):
        control = published_control(self.root, _approval_workflow("1.1.0"))
        waiting = control.run_published_workflow("workflow_control", "1.1.0")

        report = control.inspect_run_audit(run_id=waiting["run_id"])

        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["attention_runs"], 0)

    def test_run_audit_consistency_report_is_clean_for_interrupted_run(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.2.0"))
        state = control.run_published_workflow("workflow_control", "1.2.0")
        state["status"] = "interrupted"
        state["events"] = [
            {
                "type": "run_interrupted",
                "node_id": "start",
                "timestamp": "2026-08-14T00:00:01Z",
            }
        ]
        install_run_fixture(control.executor.store, state)
        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection:
            connection.execute(
                "delete from audit_events where run_id = ?",
                (state["run_id"],),
            )
            connection.commit()
        control.store.append_audit_batch(
            [
                {
                    "type": "run_started",
                    "run_id": state["run_id"],
                    "workflow_id": "workflow_control",
                    "workflow_version": "1.2.0",
                    "timestamp": "2026-08-14T00:00:00Z",
                },
                {
                    "type": "run_interrupted",
                    "run_id": state["run_id"],
                    "workflow_id": "workflow_control",
                    "workflow_version": "1.2.0",
                    "timestamp": "2026-08-14T00:00:01Z",
                },
            ]
        )

        report = control.inspect_run_audit(run_id=state["run_id"])

        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["attention_runs"], 0)

    def test_run_audit_consistency_global_report_uses_bounded_run_window(self):
        control = published_control(self.root, _workflow("1.3.0"))
        control.run_published_workflow("workflow_control", "1.3.0")
        from skill2workflow.storage import SqliteRunStore
        read_window = SqliteRunStore._bounded_run_summary_rows
        with patch.object(SqliteRunStore, "_bounded_run_summary_rows", wraps=read_window) as listed:
            report = control.inspect_run_audit()
        self.assertEqual(listed.call_count, 1)
        self.assertEqual(listed.call_args.args[1], 256)
        self.assertEqual(report["summary"]["checked_runs"], 1)

    def test_run_audit_global_projection_does_not_load_full_sqlite_run_state(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.3.1"))
        control.run_published_workflow("workflow_control", "1.3.1")
        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection:
            connection.execute(
                "update runs set state_json = ?",
                ("not-json",),
            )
            connection.commit()

        report = control.inspect_run_audit()

        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["checked_runs"], 1)

    def test_run_audit_consistency_target_reads_one_run_without_listing_all_runs(self):
        control = published_control(self.root, _workflow("1.4.0"))
        state = control.run_published_workflow("workflow_control", "1.4.0")
        with patch.object(
            control.executor,
            "list_runs",
            side_effect=AssertionError("unbounded run read"),
        ):
            report = control.inspect_run_audit(run_id=state["run_id"])

        self.assertEqual(report["summary"]["checked_runs"], 1)
        self.assertEqual(report["runs"][0]["run_id"], state["run_id"])

    def test_artifact_report_pins_registry_while_another_writer_removes_the_record(self):
        with closing(LocalControlPlane(self.root)) as control:
            def remove_record():
                with closing(sqlite3.connect(control.store.db_path)) as writer, writer:
                    writer.execute("delete from workflow_versions")
            check_artifact_report_snapshot(self, control, remove_record)

    def test_workflow_artifact_report_is_bounded_and_finds_registry_and_orphan_gaps(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.0.0"), _workflow("2.0.0"))

        missing = state_dir / "workflows" / "workflow_control" / "1.0.0.json"
        missing.unlink()
        tampered = state_dir / "workflows" / "workflow_control" / "2.0.0.json"
        tampered.write_text("{}", encoding="utf-8")
        orphan = state_dir / "workflows" / "orphan" / "0.1.0.json"
        orphan.parent.mkdir(parents=True)
        orphan.write_text("{}", encoding="utf-8")

        report = control.inspect_workflow_artifacts()

        self.assertEqual(
            report["schema_version"],
            "skill2workflow-workflow-artifact-report-0.1.0",
        )
        self.assertEqual(report["status"], "attention")
        self.assertEqual(report["summary"]["registry_records"], 2)
        self.assertEqual(report["summary"]["filesystem_artifacts"], 2)
        self.assertEqual(report["summary"]["missing"], 1)
        self.assertEqual(report["summary"]["checksum_mismatch"], 1)
        self.assertEqual(report["summary"]["orphaned"], 1)
        self.assertFalse(report["summary"]["truncated"])
        self.assertEqual(
            [issue["kind"] for issue in report["issues"]],
            ["checksum_mismatch", "missing", "orphaned"],
        )

    def test_workflow_artifact_report_ignores_json_control_index_and_accepts_clean_state(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="json")
        control.publish_workflow(_workflow(version="1.0.0"))

        report = control.inspect_workflow_artifacts()

        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["registry_records"], 1)
        self.assertEqual(report["summary"]["filesystem_artifacts"], 1)
        self.assertEqual(report["summary"]["healthy"], 1)
        self.assertEqual(report["issues"], [])

    def test_workflow_artifact_report_limits_orphan_evidence_without_disclosing_file_values(self):
        for count, options, limit, field, value in (
            (300, {}, 256, "secret", "do-not-print"), (20, {"max_issues": 3}, 3, "private", "must-not-be-returned"),
        ):
            with self.subTest(options=options):
                root = self.root / str(count)
                control = LocalControlPlane(root, storage="json")
                orphans = root / "workflows" / "orphan"
                orphans.mkdir(parents=True)
                for index in range(count):
                    (orphans / f"{index:03d}.json").write_text(json.dumps({field: value}), encoding="utf-8")
                report = control.inspect_workflow_artifacts(**options)
                self.assertEqual(report["status"], "attention")
                self.assertEqual(report["summary"]["issue_count"], count)
                self.assertEqual(report["summary"]["orphaned"], count)
                self.assertTrue(report["summary"]["truncated"])
                self.assertEqual([issue["artifact"] for issue in report["issues"]],
                                 [f"workflows/orphan/{i:03d}.json" for i in range(limit)])
                self.assertNotIn(value, json.dumps(report, ensure_ascii=False))

    def test_sqlite_workflow_artifact_report_streams_registry_without_loading_index(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("3.0.0"))

        with patch.object(
            control.store,
            "load_index",
            side_effect=AssertionError("unbounded workflow registry read"),
        ):
            report = control.inspect_workflow_artifacts()

        self.assertEqual(report["status"], "clean")
        self.assertEqual(report["summary"]["registry_records"], 1)
        self.assertEqual(report["summary"]["referenced_artifacts"], 1)
        self.assertEqual(report["summary"]["filesystem_artifacts"], 1)

    def test_workflow_artifact_report_redacts_unsafe_registry_path(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="json")
        control.publish_workflow(_workflow(version="1.0.0"))
        index = control.store.load_index()
        index["workflow_control@1.0.0"]["artifact"] = "secret-token"
        control.store.save_index(index)

        report = control.inspect_workflow_artifacts()

        unsafe = next(
            issue for issue in report["issues"] if issue["kind"] == "unsafe_reference"
        )
        self.assertEqual(unsafe["artifact"], "<invalid>")
        self.assertNotIn("secret-token", json.dumps(report))

    def test_sqlite_publish_rejects_symlinked_artifact_path(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symbolic links are unavailable")
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")
        target = state_dir / "outside.json"
        target.write_text(json.dumps(_workflow(version="1.0.0")), encoding="utf-8")
        artifact = state_dir / "workflows" / "workflow_control" / "1.0.0.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        try:
            artifact.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links cannot be created")

        with self.assertRaisesRegex(ValueError, "artifact unavailable"):
            control.publish_workflow(_workflow(version="1.0.0"))

        self.assertEqual(control.list_workflows(), [])

    def test_sqlite_known_failure_cleanup_never_removes_registered_artifact(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")
        record = control.publish_workflow(_workflow(version="1.0.0"))
        artifact = state_dir / record["artifact"]

        removed = control.store.cleanup_unregistered_artifact(
            "workflow_control@1.0.0",
            artifact,
            record["checksum"],
        )
        still_exists = artifact.exists()

        self.assertFalse(removed)
        self.assertTrue(still_exists)

    def test_sqlite_concurrent_publication_and_deprecation_preserve_both_mutations(self):
        state_dir = self.root
        bootstrap = published_control(state_dir, _workflow("1.0.0"))
        _, failures = _race(state_dir, _publish(_workflow("2.0.0")),
                            lambda operator: operator.deprecate_workflow("workflow_control", "1.0.0"))

        records = {
            record["version"]: record for record in bootstrap.list_workflows()
        }

        self.assertEqual(failures, [])
        self.assertEqual(records["1.0.0"]["status"], "deprecated")
        self.assertEqual(records["2.0.0"]["status"], "published")

    def test_sqlite_deprecation_rolls_back_registry_when_audit_append_fails(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.0.0"))
        with patch(
            "skill2workflow.storage._append_audit_connection",
            side_effect=RuntimeError("audit append failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "audit append failed"):
                control.deprecate_workflow("workflow_control", "1.0.0")

        record = control.list_workflows()[0]
        audits = control.list_audit_events()

        self.assertEqual(record["status"], "published")
        self.assertEqual(
            [event["type"] for event in audits].count("workflow_deprecated"),
            0,
        )

    def test_tampered_published_artifact_is_rejected_before_execution(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")
        record = control.publish_workflow(_workflow(version="1.0.0"))
        artifact_path = state_dir / record["artifact"]
        tampered = json.loads(artifact_path.read_text(encoding="utf-8"))
        tampered["nodes"][0]["title"] = "Tampered start"
        artifact_path.write_text(
            json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        with self.assertRaisesRegex(ValueError, "published workflow artifact checksum mismatch"):
            control.get_workflow("workflow_control", "1.0.0")
        with self.assertRaisesRegex(ValueError, "published workflow artifact checksum mismatch"):
            control.run_published_workflow("workflow_control", "1.0.0")
        with self.assertRaisesRegex(ValueError, "published workflow artifact checksum mismatch"):
            control.trigger_workflow(
                _control_trigger("1.0.0", "tampered-001", input={})
            )

        self.assertEqual(control.list_runs(), [])
        self.assertEqual(
            [event["type"] for event in control.list_audit_events()],
            ["workflow_published"],
        )

    def test_published_artifact_read_rejects_oversized_file_before_json_decode(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                control = LocalControlPlane(state_dir, storage=storage)
                record = control.publish_workflow(_workflow(version="1.0.0"))
                artifact_path = state_dir / record["artifact"]
                artifact_path.write_bytes(
                    b" " * (MAX_WORKFLOW_ARTIFACT_BYTES + 1)
                )

                with self.assertRaisesRegex(
                    ValueError, "published workflow artifact unavailable"
                ):
                    control.get_workflow("workflow_control", "1.0.0")

    def test_published_artifact_read_rejects_symlinked_parent_directory(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")
        record = control.publish_workflow(_workflow(version="1.0.0"))
        artifact_path = state_dir / record["artifact"]
        original_dir = artifact_path.parent
        outside_dir = state_dir.parent / f"outside-artifacts-{state_dir.name}"
        outside_dir.mkdir()
        (outside_dir / artifact_path.name).write_bytes(artifact_path.read_bytes())
        artifact_path.unlink()
        original_dir.rmdir()
        original_dir.symlink_to(outside_dir, target_is_directory=True)

        with self.assertRaisesRegex(
            ValueError, "published workflow artifact unavailable"
        ):
            control.get_workflow("workflow_control", "1.0.0")

    def test_publication_rejects_oversized_artifact_before_installation(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                control = LocalControlPlane(state_dir, storage=storage)
                workflow = _workflow(version="1.0.0")
                workflow["workflow"]["description"] = "x" * MAX_WORKFLOW_ARTIFACT_BYTES

                with self.assertRaisesRegex(
                    ValueError,
                    f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes",
                ):
                    control.publish_workflow(workflow)

                self.assertFalse(
                    (state_dir / "workflows" / "workflow_control" / "1.0.0.json").exists()
                )

    def test_tampered_published_artifact_cannot_be_promoted(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir)
        _first = control.publish_workflow(_workflow(version="1.0.0"))
        second = control.publish_workflow(_workflow(version="2.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        artifact_path = state_dir / second["artifact"]
        tampered = json.loads(artifact_path.read_text(encoding="utf-8"))
        tampered["nodes"][0]["title"] = "Tampered release"
        artifact_path.write_text(
            json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        with self.assertRaisesRegex(ValueError, "published workflow artifact checksum mismatch"):
            control.promote_workflow("workflow_control", "2.0.0", alias="production")

        records = {record["version"]: record for record in control.list_workflows()}
        self.assertEqual(records["1.0.0"]["aliases"], ["production"])
        self.assertNotIn("aliases", records["2.0.0"])
        self.assertEqual(
            [event["type"] for event in control.list_audit_events()],
            ["workflow_published", "workflow_published", "workflow_promoted"],
        )

    def test_workflow_diff_is_structural_and_does_not_expose_node_values(self):
        control = LocalControlPlane(self.root)
        first = _workflow(version="1.0.0")
        second = _workflow(version="2.0.0")
        second["workflow"]["name"] = "Changed customer workflow"
        second["nodes"][0]["title"] = "Private customer escalation text"
        second["policies"] = {"default_timeout_ms": 5000}
        control.publish_workflow(first)
        control.publish_workflow(second)

        diff = control.diff_workflow_versions(
            "workflow_control", "1.0.0", "2.0.0"
        )
        serialized = json.dumps(diff, ensure_ascii=False)

        self.assertEqual(diff["schema_version"], "skill2workflow-workflow-diff-0.1.0")
        self.assertEqual(diff["workflow_id"], "workflow_control")
        self.assertEqual(diff["from"]["version"], "1.0.0")
        self.assertEqual(diff["to"]["version"], "2.0.0")
        self.assertTrue(diff["changed"])
        self.assertEqual(diff["changes"]["sections"], ["workflow", "policies", "nodes"])
        self.assertEqual(diff["changes"]["nodes"]["changed"], ["start"])
        self.assertNotIn("Private customer escalation text", serialized)
        self.assertNotIn("Changed customer workflow", serialized)

    def test_promotion_expected_version_precondition_is_compare_and_swap(self):
        control = published_control(self.root, _workflow("1.0.0"), _workflow("2.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        promoted = control.promote_workflow(
            "workflow_control",
            "2.0.0",
            alias="production",
            expected_current_version="1.0.0",
        )

        with self.assertRaisesRegex(ValueError, "workflow alias precondition failed"):
            control.promote_workflow(
                "workflow_control",
                "1.0.0",
                alias="production",
                expected_current_version="1.0.0",
            )

        records = {record["version"]: record for record in control.list_workflows()}
        audit_types = [event["type"] for event in control.list_audit_events()]

        self.assertEqual(promoted["aliases"], ["production"])
        self.assertNotIn("aliases", records["1.0.0"])
        self.assertEqual(records["2.0.0"]["aliases"], ["production"])
        self.assertEqual(audit_types.count("workflow_promoted"), 2)

    def test_repeating_same_promotion_is_a_noop_without_duplicate_audit(self):
        control = published_control(self.root, _workflow("1.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        first_audit_count = len(control.list_audit_events())
        repeated = control.promote_workflow(
            "workflow_control",
            "1.0.0",
            alias="production",
            expected_current_version="1.0.0",
        )
        second_audit_count = len(control.list_audit_events())
        with self.assertRaisesRegex(ValueError, "workflow alias precondition failed"):
            control.promote_workflow(
                "workflow_control",
                "1.0.0",
                alias="production",
                expected_current_version="0.9.0",
            )

        self.assertEqual(repeated["aliases"], ["production"])
        self.assertEqual(second_audit_count, first_audit_count)

    def test_sqlite_promotion_does_not_load_the_global_registry(self):
        control = published_control(self.root, _workflow("1.0.0"), _workflow("2.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        control.store.load_index = lambda: (_ for _ in ()).throw(
            AssertionError("sqlite promotion loaded the global registry")
        )

        promoted = control.promote_workflow(
            "workflow_control",
            "2.0.0",
            alias="production",
            expected_current_version="1.0.0",
        )

        self.assertEqual(promoted["aliases"], ["production"])

    def test_sqlite_promotion_cas_is_atomic_across_concurrent_operators(self):
        state_dir = self.root
        bootstrap = LocalControlPlane(state_dir, storage="sqlite")
        for version in ("1.0.0", "2.0.0", "3.0.0"):
            bootstrap.publish_workflow(_workflow(version=version))
        bootstrap.promote_workflow(
            "workflow_control", "1.0.0", alias="production"
        )

        def promote(version):
            return lambda operator: operator.promote_workflow(
                "workflow_control", version, alias="production", expected_current_version="1.0.0",
            )
        successes, failures = _race(state_dir, promote("2.0.0"), promote("3.0.0"))

        records = {
            record["version"]: record for record in bootstrap.list_workflows()
        }
        audit_types = [event["type"] for event in bootstrap.list_audit_events()]
        integrity = bootstrap.verify_audit_integrity()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValueError)
        self.assertIn("workflow alias precondition failed", str(failures[0]))
        winning_version = successes[0]["version"]
        self.assertEqual(records[winning_version]["aliases"], ["production"])
        for version, record in records.items():
            if version != winning_version:
                self.assertNotIn("aliases", record)
        self.assertEqual(audit_types.count("workflow_promoted"), 2)
        self.assertEqual(integrity["status"], "valid")

    def test_publish_rejects_reserved_path_segments_in_workflow_identity(self):
        for field in ("id", "version"):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                workflow = _workflow(version="1.0.0")
                workflow["workflow"][field] = ".."
                control = LocalControlPlane(state_dir)

                with self.assertRaisesRegex(ValueError, "safe path segment"):
                    control.publish_workflow(workflow)

                self.assertEqual(
                    [path for path in control.workflows_dir.rglob("*.json") if path.is_file()],
                    [],
                )

    def test_unsafe_workflow_identity_characters_use_collision_resistant_artifacts(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir)
        first = _workflow(version="1.0.0")
        first["workflow"]["id"] = "workflow/a"
        second = _workflow(version="1.0.0")
        second["workflow"]["id"] = "workflow?a"

        first_record = control.publish_workflow(first)
        second_record = control.publish_workflow(second)

        first_stored = control.get_workflow("workflow/a", "1.0.0")
        second_stored = control.get_workflow("workflow?a", "1.0.0")

        self.assertNotEqual(first_record["artifact"], second_record["artifact"])
        self.assertEqual(first_stored["workflow"]["id"], "workflow/a")
        self.assertEqual(second_stored["workflow"]["id"], "workflow?a")

    def test_deprecate_updates_registry_without_mutating_published_artifact(self):
        control = LocalControlPlane(self.root)
        control.publish_workflow(_workflow(version="1.0.0"))

        record = control.deprecate_workflow("workflow_control", "1.0.0")
        stored = control.get_workflow("workflow_control", "1.0.0")
        audit_types = [event["type"] for event in control.list_audit_events()]

        self.assertEqual(record["status"], "deprecated")
        self.assertEqual(stored["workflow"]["status"], "published")
        self.assertEqual(audit_types, ["workflow_published", "workflow_deprecated"])

    def test_deprecate_compare_and_swap_rejects_stale_checksum_and_aliases(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                first = control.publish_workflow(_workflow(version="1.0.0"))
                second = control.publish_workflow(_workflow(version="2.0.0"))
                control.promote_workflow("workflow_control", "1.0.0")

                control.promote_workflow("workflow_control", "2.0.0")
                with self.assertRaisesRegex(ValueError, "precondition failed"):
                    control.deprecate_workflow(
                        "workflow_control",
                        "2.0.0",
                        expected_checksum=str(second["checksum"]),
                        expected_aliases=[],
                    )

                current = next(
                    item
                    for item in control.list_workflows()
                    if item.get("workflow_id") == "workflow_control"
                    and item.get("version") == "2.0.0"
                )
                self.assertEqual(current["status"], "published")
                self.assertEqual(current["aliases"], ["production"])

                with self.assertRaisesRegex(ValueError, "precondition failed"):
                    control.deprecate_workflow(
                        "workflow_control",
                        "2.0.0",
                        expected_checksum=str(first["checksum"]),
                        expected_aliases=["production"],
                    )

    def test_deprecate_compare_and_swap_accepts_current_metadata(self):
        for storage in ("json", "sqlite"):
            with self.subTest(storage=storage), TemporaryDirectory() as tmp:
                control = LocalControlPlane(Path(tmp), storage=storage)
                published = control.publish_workflow(_workflow(version="1.0.0"))
                result = control.deprecate_workflow(
                    "workflow_control",
                    "1.0.0",
                    expected_checksum=published["checksum"],
                    expected_aliases=[],
                )

                self.assertEqual(result["status"], "deprecated")
                self.assertNotIn("aliases", result)

    def test_workflow_alias_promotion_resolves_triggers_and_pins_replays(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("1.0.0"), _workflow("2.0.0"))

        promoted = control.promote_workflow(
            "workflow_control", "1.0.0", alias="production"
        )
        first_request = _control_trigger("production", "production-event-001",
                        source="partner", input={"customer_id": "customer_123"})
        first = control.trigger_workflow(first_request)

        control.promote_workflow("workflow_control", "2.0.0", alias="production")
        replay = control.trigger_workflow({**first_request, "trigger_id": "retry"})
        second = control.trigger_workflow(
            {**first_request, "idempotency_key": "production-event-002"}
        )
        run_count = len(control.list_runs())
        records = {record["version"]: record for record in control.list_workflows()}
        audit_types = [event["type"] for event in control.list_audit_events()]

        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection:
            idempotency_versions = [
                row[0]
                for row in connection.execute(
                    "select workflow_version from trigger_idempotency order by idempotency_key"
                ).fetchall()
            ]

        self.assertEqual(promoted["aliases"], ["production"])
        self.assertEqual(first["workflow_version"], "1.0.0")
        self.assertEqual(replay, first)
        self.assertEqual(second["workflow_version"], "2.0.0")
        self.assertEqual(run_count, 2)
        self.assertNotIn("aliases", records["1.0.0"])
        self.assertEqual(records["2.0.0"]["aliases"], ["production"])
        self.assertEqual(idempotency_versions, ["production", "production"])
        self.assertEqual(
            audit_types,
            [
                "workflow_published",
                "workflow_published",
                "workflow_promoted",
                "run_started",
                "node_completed",
                "run_completed",
                "workflow_promoted",
                "run_started",
                "node_completed",
                "run_completed",
            ],
        )

    def test_workflow_alias_validation_and_deprecation_fail_closed(self):
        control = LocalControlPlane(self.root)
        control.publish_workflow(_workflow(version="1.0.0"))

        for alias in ("", "1production", "prod/unsafe", "x" * 65):
            with self.subTest(alias=alias), self.assertRaisesRegex(
                ValueError, "workflow alias"
            ):
                control.promote_workflow("workflow_control", "1.0.0", alias=alias)

        with self.assertRaisesRegex(ValueError, "workflow version not found"):
            control.promote_workflow("workflow_control", "missing", alias="production")

        control.promote_workflow("workflow_control", "1.0.0", alias="production")
        deprecated = control.deprecate_workflow("workflow_control", "1.0.0")
        with self.assertRaisesRegex(ValueError, "workflow version not found"):
            control.trigger_workflow(
                {
                    "workflow_id": "workflow_control",
                    "version": "production",
                }
            )

        self.assertNotIn("aliases", deprecated)

    def test_exact_version_takes_precedence_over_same_named_alias(self):
        control = published_control(self.root, _workflow("production"), _workflow("1.0.0"))
        control.promote_workflow("workflow_control", "1.0.0", alias="production")

        result = control.trigger_workflow(
            _control_trigger("production", "exact-version-001")
        )

        self.assertEqual(result["workflow_version"], "production")

    def test_run_published_workflow_binds_run_to_immutable_version_and_audit(self):
        control = LocalControlPlane(self.root)
        control.publish_workflow(_workflow(version="2.0.0"))

        run_state = control.run_published_workflow("workflow_control", "2.0.0")
        run_summary = control.list_runs()[0]
        audit_events = control.list_audit_events()
        audit_types = [event["type"] for event in audit_events]

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(run_state["workflow_id"], "workflow_control")
        self.assertEqual(run_state["workflow_version"], "2.0.0")
        self.assertEqual(run_summary["workflow_version"], "2.0.0")
        self.assertIn("run_started", audit_types)
        self.assertIn("run_completed", audit_types)
        self.assertEqual(audit_events[1]["run_id"], run_state["run_id"])

    def test_trigger_workflow_starts_published_run_with_trigger_metadata(self):
        control = published_control(self.root, _workflow("10.0.0"))

        result = control.trigger_workflow(
            _control_trigger("10.0.0", "demo-1", source="local-test", input={"customer_id": "customer_123"})
        )
        detail = control.get_run(result["run_id"])
        audit_events = control.list_audit_events(run_id=result["run_id"])
        started_events = control.list_audit_events(run_id=result["run_id"], event_type="run_started")

        self.assertTrue(result["trigger_id"].startswith("trigger_"))
        self.assertEqual(result["workflow_id"], "workflow_control")
        self.assertEqual(result["workflow_version"], "10.0.0")
        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(result["source"], "local-test")
        self.assertEqual(result["idempotency_key"], "demo-1")
        self.assertEqual(result["input_keys"], ["customer_id"])
        self.assertEqual(detail["context"]["input"], {"customer_id": "customer_123"})
        self.assertEqual(
            detail["context"]["trigger"],
            {
                "trigger_id": result["trigger_id"],
                "source": "local-test",
                "idempotency_key": "demo-1",
                "input_keys": ["customer_id"],
            },
        )
        self.assertEqual([event["type"] for event in audit_events], ["run_started", "node_completed", "run_completed"])
        self.assertEqual(started_events[0]["trigger_id"], result["trigger_id"])
        self.assertEqual(started_events[0]["trigger_source"], "local-test")
        self.assertEqual(started_events[0]["idempotency_key"], "demo-1")
        self.assertEqual(started_events[0]["input_keys"], ["customer_id"])
        self.assertNotIn("input", started_events[0])

    def test_sqlite_trigger_idempotency_replays_without_new_run_or_audit(self):
        control = published_control(self.root, _workflow("10.1.0"))
        request = _control_trigger("10.1.0", "event-001", source="partner", input={"customer_id": "customer_123"})

        first = control.trigger_workflow(request)
        audit_before_replay = control.list_audit_events()
        second = control.trigger_workflow({**request, "trigger_id": "trigger_retry"})
        runs = control.list_runs()
        audit_after_replay = control.list_audit_events()
        with closing(sqlite3.connect(self.root / "state.sqlite3")) as connection:
            idempotency_rows = connection.execute(
                "select request_fingerprint, response_json from trigger_idempotency"
            ).fetchall()

        self.assertEqual(second, first)
        self.assertEqual(len(runs), 1)
        self.assertEqual(audit_after_replay, audit_before_replay)
        self.assertNotIn("customer_123", json.dumps(idempotency_rows))

    def test_sqlite_trigger_idempotency_conflicts_on_changed_request(self):
        control = published_control(self.root, _workflow("10.2.0"))
        base = _control_trigger("10.2.0", "event-002", source="partner", input={"customer_id": "customer_123"})
        control.trigger_workflow(base)

        with self.assertRaises(TriggerIdempotencyError) as raised:
            control.trigger_workflow({**base, "input": {"customer_id": "customer_456"}})

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(str(raised.exception), "idempotency key conflicts with an existing request")

    def test_sqlite_trigger_idempotency_keeps_unknown_outcome_fail_closed(self):
        control = published_control(self.root, _workflow("10.3.0"))
        request = _control_trigger("10.3.0", "event-003", input={"customer_id": "customer_123"})
        with patch.object(control, "run_published_workflow", side_effect=RuntimeError("private failure")):
            with self.assertRaisesRegex(RuntimeError, "private failure"):
                control.trigger_workflow(request)
        with self.assertRaises(TriggerIdempotencyError) as raised:
            control.trigger_workflow(request)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(str(raised.exception),
                         "idempotency key has an unresolved outcome; inspect existing run and audit evidence before retrying")

    def test_sqlite_trigger_idempotency_rejects_corrupt_replay_document_fail_closed(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("10.3.1"))
        request = _control_trigger("10.3.1", "event-003-corrupt")
        control.trigger_workflow(request)
        oversized = '{"run_id":"' + "x" * MAX_SQLITE_TRIGGER_RESPONSE_BYTES + '"}'
        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection, connection:
            connection.execute(
                "update trigger_idempotency set status = 'completed', response_json = ?",
                (oversized,),
            )

        with self.assertRaises(TriggerIdempotencyError) as raised:
            control.trigger_workflow(request)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(str(raised.exception),
                         "idempotency key has an unresolved outcome; inspect existing run and audit evidence before retrying")

    def test_sqlite_trigger_idempotency_rejects_concurrent_claim_without_duplicate_run(self):
        control = published_control(self.root, _workflow("10.4.0"))
        request = _control_trigger("10.4.0", "event-004")
        entered = threading.Event()
        release = threading.Event()
        result = {}

        def slow_run(*args, **kwargs):
            entered.set()
            release.wait(timeout=2)
            return {
                "run_id": "run_concurrent_001",
                "status": "completed",
                "workflow_id": "workflow_control",
                "workflow_version": "10.4.0",
            }

        with patch.object(control, "run_published_workflow", side_effect=slow_run):
            first_thread = threading.Thread(
                target=lambda: result.update(first=control.trigger_workflow(request)),
                daemon=True,
            )
            first_thread.start()
            self.assertTrue(entered.wait(timeout=2))
            with self.assertRaises(TriggerIdempotencyError):
                control.trigger_workflow(request)
            release.set()
            first_thread.join(timeout=2)

        self.assertFalse(first_thread.is_alive())
        self.assertEqual(result["first"]["run_id"], "run_concurrent_001")

    def test_run_published_workflow_can_use_sqlite_run_storage(self):
        state_dir = self.root
        control = published_control(state_dir, _workflow("2.0.0"))

        run_state = control.run_published_workflow("workflow_control", "2.0.0")
        run_summary = LocalControlPlane(state_dir, storage="sqlite").list_runs()[0]

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(run_summary["run_id"], run_state["run_id"])
        self.assertEqual(run_summary["workflow_id"], "workflow_control")

    def test_sqlite_storage_persists_workflow_registry_and_audit_events(self):
        state_dir = self.root
        control = LocalControlPlane(state_dir, storage="sqlite")

        record = control.publish_workflow(_workflow(version="3.0.0"))
        deprecated = control.deprecate_workflow("workflow_control", "3.0.0")
        records = LocalControlPlane(state_dir, storage="sqlite").list_workflows()
        audit_types = [event["type"] for event in control.list_audit_events()]

        with closing(sqlite3.connect(state_dir / "state.sqlite3")) as connection, connection:
            workflow_rows = connection.execute("select workflow_id, version, status from workflow_versions").fetchall()
            audit_rows = connection.execute("select event_type from audit_events order by sequence").fetchall()

        self.assertEqual(record["workflow_id"], "workflow_control")
        self.assertEqual(deprecated["status"], "deprecated")
        self.assertEqual(records[0]["status"], "deprecated")
        self.assertEqual(workflow_rows, [("workflow_control", "3.0.0", "deprecated")])
        self.assertEqual([row[0] for row in audit_rows], ["workflow_published", "workflow_deprecated"])
        self.assertEqual(audit_types, ["workflow_published", "workflow_deprecated"])

    def test_sqlite_storage_imports_existing_json_registry_and_audit(self):
        state_dir = self.root
        json_control = LocalControlPlane(state_dir)
        json_control.publish_workflow(_workflow(version="4.0.0"))

        sqlite_control = LocalControlPlane(state_dir, storage="sqlite")
        records = sqlite_control.list_workflows()
        audit_types_before_run = [event["type"] for event in sqlite_control.list_audit_events()]
        run_state = sqlite_control.run_published_workflow("workflow_control", "4.0.0")
        audit_types_after_run = [event["type"] for event in sqlite_control.list_audit_events()]

        self.assertEqual(records[0]["workflow_id"], "workflow_control")
        self.assertEqual(records[0]["version"], "4.0.0")
        self.assertEqual(audit_types_before_run, ["workflow_published"])
        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(audit_types_after_run, ["workflow_published", "run_started", "node_completed", "run_completed"])

    def test_resume_published_run_records_resume_and_terminal_audit(self):
        control = published_control(self.root, _approval_workflow("5.0.0"))

        waiting = control.run_published_workflow("workflow_control", "5.0.0")
        completed = control.resume_published_run(waiting["run_id"], approved=True)
        detail = control.get_run(waiting["run_id"])
        audit_events = control.list_audit_events(run_id=waiting["run_id"])
        completed_events = control.list_audit_events(event_type="run_completed")

        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(
            [event["type"] for event in audit_events],
            ["run_started", "node_completed", "run_waiting", "run_resumed", "run_completed"],
        )
        self.assertLessEqual(
            datetime.fromisoformat(audit_events[2]["timestamp"]),
            datetime.fromisoformat(audit_events[3]["timestamp"]),
        )
        self.assertEqual(completed_events[0]["run_id"], waiting["run_id"])

    def test_resume_retry_reconciles_audit_after_run_state_commit(self):
        state_dir = self.root
        control = published_control(state_dir, _approval_workflow("5.1.0"))
        waiting = control.run_published_workflow("workflow_control", "5.1.0")

        with patch(
            "skill2workflow.storage._append_audit_connection",
            side_effect=RuntimeError("resume audit append failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "resume audit append failed"):
                control.resume_published_run(waiting["run_id"], approved=True)

        retried = control.resume_published_run(waiting["run_id"], approved=True)
        events = control.list_audit_events(run_id=waiting["run_id"])
        report = control.inspect_run_audit(run_id=waiting["run_id"])

        with self.assertRaisesRegex(ValueError, "not waiting"):
            control.resume_published_run(waiting["run_id"], approved=True)

        self.assertEqual(retried["status"], "completed")
        self.assertEqual(
            [event["type"] for event in events],
            ["run_started", "node_completed", "run_waiting", "run_resumed", "run_completed"],
        )
        self.assertEqual(report["status"], "clean")

    def test_audit_events_can_filter_by_workflow_version_and_run_id(self):
        control = published_control(self.root, _workflow("6.0.0"), _workflow("7.0.0"))

        first = control.run_published_workflow("workflow_control", "6.0.0")
        second = control.run_published_workflow("workflow_control", "7.0.0")
        version_events = control.list_audit_events(workflow_id="workflow_control", version="6.0.0")
        run_events = control.list_audit_events(run_id=second["run_id"])

        self.assertTrue(all(event.get("workflow_version") == "6.0.0" for event in version_events))
        self.assertEqual([event["type"] for event in run_events], ["run_started", "node_completed", "run_completed"])
        self.assertEqual(run_events[0]["run_id"], second["run_id"])
        self.assertNotEqual(first["run_id"], second["run_id"])

    def test_connector_registry_returns_active_connector_manifests(self):
        connectors = LocalControlPlane(self.root).list_connectors()

        connector_ids = {connector["id"] for connector in connectors}
        http_connector = next(connector for connector in connectors if connector["id"] == "http")
        self.assertIn("manual", connector_ids)
        self.assertIn("http", connector_ids)
        self.assertTrue(all(connector["status"] == "active" for connector in connectors))
        self.assertTrue(all("node_types" in connector for connector in connectors))
        self.assertIn("input_mapping", http_connector["config_schema"]["properties"]["request"]["properties"])
        self.assertEqual(http_connector["manifest_version"], "skill2workflow-connector-0.1.0")
        self.assertEqual(http_connector["execution_contract"]["mode"], "built_in")
        self.assertEqual(http_connector["credential_contract"]["supports_handles"], True)
        self.assertEqual(http_connector["audit_contract"]["value_policy"], "compact_no_payload_values")

    def test_published_connector_run_records_connector_audit_events(self):
        with ConnectorPeer() as server:
            control = published_control(self.root, _connector_workflow("8.0.0", server.endpoint))

            run_state = control.run_published_workflow("workflow_connector", "8.0.0")
            started_events = control.list_audit_events(
                run_id=run_state["run_id"],
                event_type="connector_started",
            )
            completed_events = control.list_audit_events(
                run_id=run_state["run_id"],
                event_type="connector_completed",
            )

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(started_events[0]["workflow_id"], "workflow_connector")
        self.assertEqual(started_events[0]["workflow_version"], "8.0.0")
        self.assertEqual(started_events[0]["node_id"], "call_api")
        self.assertEqual(started_events[0]["connector_id"], "http")
        self.assertEqual(completed_events[0]["connector_status"], "completed")
        self.assertEqual(completed_events[0]["node_id"], "call_api")

    def test_published_connector_run_resolves_credentials_without_audit_leakage(self):
        with ConnectorPeer() as server:
            control = LocalControlPlane(
                self.root,
                storage="sqlite",
                credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
            )
            control.publish_workflow(_credential_connector_workflow("11.0.0", server.endpoint))

            run_state = control.run_published_workflow("workflow_connector", "11.0.0")
            audit_events = control.list_audit_events(run_id=run_state["run_id"])

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(server.requests[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertNotIn("secret-token", json.dumps(run_state["node_results"]))
        self.assertNotIn("secret-token", json.dumps(audit_events))

    def test_triggered_connector_mapping_promotes_compact_audit_metadata(self):
        with ConnectorPeer() as server:
            control = published_control(self.root, _mapped_connector_workflow("12.0.0", server.endpoint))

            result = control.trigger_workflow(
                {
                    "workflow_id": "workflow_connector",
                    "version": "12.0.0",
                    "source": "local-test",
                    "input": {"customer_id": "customer_123"},
                }
            )
            audit_events = control.list_audit_events(run_id=result["run_id"])
            completed_events = control.list_audit_events(
                run_id=result["run_id"],
                event_type="connector_completed",
            )

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(server.requests[0]["body"], {"approved": True, "customer_id": "customer_123"})
        self.assertEqual(completed_events[0]["input_mapping_status"], "applied")
        self.assertEqual(completed_events[0]["input_mapping_keys"], ["customer_id"])
        self.assertNotIn("customer_123", json.dumps(audit_events))

    def test_external_connector_runtime_promotes_compact_audit_metadata(self):
        fixture = _load_local_echo_fixture()
        runtime = ConnectorRuntime([ExternalConnector(fixture.MANIFEST, fixture.execute)])

        control = LocalControlPlane(
            self.root,
            storage="sqlite",
            credential_provider=StaticCredentialProvider({"demo_api_token": "secret-token"}),
            connector_runtime=runtime,
        )
        control.publish_workflow(_external_connector_workflow("13.0.0"))

        result = control.trigger_workflow(
            {
                "workflow_id": "workflow_external_connector",
                "version": "13.0.0",
                "source": "local-test",
                "input": {"customer_id": "customer_123"},
            }
        )
        detail = control.get_run(result["run_id"])
        audit_events = control.list_audit_events(run_id=result["run_id"])
        completed_events = control.list_audit_events(
            run_id=result["run_id"],
            event_type="connector_completed",
        )

        self.assertEqual(result["run_status"], "completed")
        self.assertEqual(detail["node_results"]["call_echo"]["connector"], {"id": "local_echo", "kind": "local_echo"})
        self.assertEqual(
            detail["node_results"]["call_echo"]["credentials"],
            {"status": "resolved", "handles": ["demo_api_token"]},
        )
        self.assertEqual(completed_events[0]["connector_id"], "local_echo")
        self.assertEqual(completed_events[0]["credential_status"], "resolved")
        self.assertEqual(completed_events[0]["credential_handles"], ["demo_api_token"])
        self.assertEqual(completed_events[0]["input_mapping_status"], "applied")
        self.assertEqual(completed_events[0]["input_mapping_keys"], ["customer_id"])
        self.assertNotIn("secret-token", json.dumps(detail))
        self.assertNotIn("secret-token", json.dumps(audit_events))
        self.assertNotIn("customer_123", json.dumps(audit_events))

    def test_published_retry_policy_promotes_policy_events_to_audit(self):
        with ConnectorPeer(fail_first=True) as server:
            control = LocalControlPlane(self.root, storage="sqlite")
            workflow = _connector_workflow("9.0.0", server.endpoint)
            workflow["nodes"][1]["retry"] = {"max_attempts": 1, "backoff_ms": 1}
            control.publish_workflow(workflow)

            run_state = control.run_published_workflow("workflow_connector", "9.0.0")
            retry_events = control.list_audit_events(
                run_id=run_state["run_id"],
                event_type="node_retrying",
            )
            recovered_events = control.list_audit_events(
                run_id=run_state["run_id"],
                event_type="node_recovered",
            )

        self.assertEqual(run_state["status"], "completed")
        self.assertEqual(retry_events[0]["node_id"], "call_api")
        self.assertEqual(retry_events[0]["attempt"], 1)
        self.assertEqual(retry_events[0]["max_attempts"], 1)
        self.assertEqual(retry_events[0]["backoff_ms"], 1)
        self.assertIn("HTTP 503", retry_events[0]["error"])
        self.assertEqual(recovered_events[0]["node_id"], "call_api")
        self.assertEqual(recovered_events[0]["attempt"], 2)

    def test_published_fallback_promotes_fixed_route_evidence_to_audit(self):
        workflow = _connector_workflow("9.1.0", "https://unused.invalid")
        workflow["nodes"][1]["on_fallback"] = "fallback"
        workflow["nodes"].insert(
            2,
            {
                "id": "fallback",
                "type": "step",
                "title": "Fallback handling",
                "on_success": "end",
                "on_failure": "failure",
            },
        )
        workflow["edges"].extend(
            [
                {"id": "edge_call_fallback", "from": "call_api", "to": "fallback", "label": "fallback"},
                {"id": "edge_fallback_end", "from": "fallback", "to": "end", "label": "next"},
                {"id": "edge_fallback_failure", "from": "fallback", "to": "failure", "label": "failure"},
            ]
        )

        control = published_control(self.root, workflow)
        control.executor.connector_runtime = _FailingConnectorRuntime()
        state = control.run_published_workflow("workflow_connector", "9.1.0")
        fallback_events = control.list_audit_events(
            run_id=state["run_id"], event_type="node_fallback"
        )

        self.assertEqual(state["status"], "completed")
        self.assertEqual(fallback_events[0]["node_id"], "call_api")
        self.assertEqual(fallback_events[0]["target"], "fallback")


def _workflow(version: str):
    return linear_workflow('workflow_control', 'control', version)


class _TestClock:
    def __init__(self):
        self.current = datetime(2026, 8, 13, tzinfo=timezone.utc)

    def __call__(self):
        return self.current.isoformat()

    def advance(self, milliseconds):
        self.current += timedelta(milliseconds=milliseconds)


class _AdvancingConnectorRuntime:
    def __init__(self, clock):
        self.clock = clock

    def execute_connector(self, node, credential_provider=None, context=None):
        self.clock.advance(10)
        return {
            "status": "completed",
            "connector": {"id": "http", "kind": "http"},
            "output": {"ok": True},
        }


class _FailingConnectorRuntime:
    def execute_connector(self, node, credential_provider=None, context=None):
        return {
            "status": "failed",
            "connector": {"id": "http", "kind": "http"},
            "error": "provider unavailable",
            "output": {},
        }


def _approval_workflow(version: str):
    return approval_workflow('workflow_control', 'control', version)


def _connector_workflow(version: str, url: str):
    return tool_workflow(version, "workflow_connector", "connector", "call_api", "Call API", {
        "id": "http", "kind": "http",
        "request": {"method": "POST", "url": url, "headers": {"Content-Type": "application/json"},
                    "body": {"approved": True}, "timeout_ms": 2000},
    })


def _credential_connector_workflow(version: str, url: str):
    workflow = _connector_workflow(version, url)
    workflow["nodes"][1]["connector"]["credentials"] = [bearer_header()]
    return workflow


def _mapped_connector_workflow(version: str, url: str):
    workflow = _connector_workflow(version, url)
    workflow["nodes"][1]["connector"]["request"]["input_mapping"] = [
        {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
    ]
    return workflow


def _external_connector_workflow(version: str):
    return tool_workflow(version, 'workflow_external_connector', 'external-connector', "call_echo", "Call external echo", {
        "id": "local_echo", "kind": "local_echo",
        "request": {"body": {"source": "control-plane-test"}, "input_mapping": [
            {"from": "/input/customer_id", "to": "/body/customer_id", "required": True},
        ]},
        "credentials": [{"target": "header", "name": "Authorization", "handle": "demo_api_token", "prefix": "Bearer "}],
    })


def _load_local_echo_fixture():
    path = Path(__file__).resolve().parents[1] / "examples" / "connectors" / "local_echo_connector.py"
    spec = importlib.util.spec_from_file_location("local_echo_connector", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
