import json
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from tests.support.sqlite import state_database
from tests.support.state import StateWorkspaceTestCase, cancellation_workflow
from unittest.mock import patch

from skill2workflow.backup import _verify_backup_directory, inspect_state_backup_readiness
from skill2workflow._directory_publish import publish_directory
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.retention import (
    RETENTION_READINESS_SCHEMA_VERSION,
    RETENTION_POLICY_SCHEMA_VERSION,
    apply_online_retention,
    apply_state_retention,
    build_state_retention_readiness_report,
    inspect_state_retention,
    normalize_retention_policy,
    _purge_retained_copy,
)
from skill2workflow.schedules import RecurringScheduleStore
from skill2workflow.storage import rebuild_audit_integrity, verify_audit_integrity


from skill2workflow.state_layout import database_names, inspect_state_layout, runtime_database, SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker


@contextmanager
def _record_sql(prefix):
    statements = []
    connect = sqlite3.connect
    def traced(path, *args, **kwargs):
        db = connect(path, *args, **kwargs)
        def observe(sql):
            if sql.lower().startswith(prefix):
                statements.append((Path(path).name, sql))
        db.set_trace_callback(observe)
        return db
    with patch.object(sqlite3, "connect", side_effect=traced):
        yield statements


class StateRetentionTests(StateWorkspaceTestCase):
    def _retained_pair(self, split):
        source = self.root / f"source-{split}"
        if split:
            write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
        _populate_retention_state(source)
        return source, self.root / f"retained-{split}"

    def test_retention_verifies_the_final_database_without_copying_it_again(self):
        from skill2workflow import backup

        for split in (False, True):
            with self.subTest(split=split):
                source, retained = self._retained_pair(split)
                with patch.object(backup, "_backup_database", wraps=backup._backup_database) as physical:
                    result = apply_state_retention(source, retained, _policy())
                self.assertEqual(result["status"], "retained_copy_created")
                self.assertCountEqual([call.args[0].name for call in physical.call_args_list],
                                      database_names(inspect_state_layout(source)))
                self.assertFalse((retained / "manifest.json").exists())

    def test_retention_fences_writers_and_rejects_changes_after_member_verification(self):
        from skill2workflow import backup

        inspect_state, inspect_members = backup._verify_manifest_state, backup._verify_backup_members
        for split in (False, True):
            with self.subTest(split=split):
                source, retained = self._retained_pair(split)
                (source / "connectors.json").write_bytes(b"[]")
                checked = []

                def verify_state(root, manifest, checked=checked):
                    if root.name == "retained-state":
                        for name in database_names(manifest["state_layout_version"]):
                            with closing(sqlite3.connect(root / name, timeout=0)) as writer:
                                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                                    writer.execute("begin immediate")
                                checked.append(name)
                    inspect_state(root, manifest)

                def change_after_read(root, *args):
                    inspect_members(root, *args)
                    if root.name == "retained-state":
                        (root / "connectors.json").write_bytes(b"[ ]")

                with patch.object(backup, "_verify_manifest_state", side_effect=verify_state), \
                        patch.object(backup, "_verify_backup_members", side_effect=change_after_read), \
                        self.assertRaisesRegex(ValueError, "changed during verification"):
                    apply_state_retention(source, retained, _policy())
                self.assertCountEqual(checked, database_names(inspect_state_layout(source)))
                self.assertFalse(retained.exists())
                self.assertEqual((source / "connectors.json").read_bytes(), b"[]")

    def test_retention_rejects_a_valid_post_purge_database_change(self):
        for split in (False, True):
            with self.subTest(split=split):
                source, retained = self._retained_pair(split)
                before = _database_bytes(source)

                def modify(retained_copy, *args):
                    counts = _purge_retained_copy(retained_copy, *args)
                    # Both database integrity and every audit digest still pass.
                    # This is a different physical database from the planned purge.
                    with closing(sqlite3.connect(runtime_database(retained_copy, "runs.sqlite3"))) as db:
                        db.execute("pragma user_version=13579")
                    return counts

                with patch("skill2workflow.retention._purge_retained_copy", side_effect=modify):
                    with self.assertRaises(ValueError):
                        apply_state_retention(source, retained, _policy())
                self.assertFalse(retained.exists())
                self.assertEqual(_database_bytes(source), before)

    def test_copy_purge_compacts_each_physical_database_once(self):
        for split in (False, True):
            with self.subTest(split=split):
                source, retained = self.root / f"source-{split}", self.root / f"retained-{split}"
                if split:
                    write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
                before = _populate_retention_state(source)
                with _record_sql("vacuum") as vacuums:
                    result = apply_state_retention(source, retained, _policy())
                self.assertCountEqual([path for path, _ in vacuums], database_names(inspect_state_layout(source)))
                self.assertEqual(result["deleted_run_audit_events"], 1)
                self.assertEqual(_database_bytes(source), before)
                self.assertNotIn(b"private-old-customer-value", b"".join(_database_bytes(retained).values()))

    def test_retention_preserves_the_audit_prefix_and_relinks_the_surviving_suffix(self):
        source, output = self.root / "source", self.root / "retained"
        _populate_retention_state(source)
        path = runtime_database(source, "control.sqlite3")
        with closing(sqlite3.connect(path)) as db, db:
            # Only sequence 3's run will be old enough; sequence 4 survives it.
            db.execute("update runs set updated_at='2028-01-01' where status='completed'")
            db.execute("update runs set updated_at='2024-01-01' where status='failed'")
            db.execute("""insert into audit_events(event_type,workflow_id,workflow_version,run_id,timestamp,payload_json)
                          values ('system_event','','','','2025-01-01','{}')""")
        rebuild_audit_integrity(path)

        def links(database):
            with closing(sqlite3.connect(database)) as db:
                return db.execute("select sequence,prev_digest,digest from audit_events order by sequence").fetchall()

        before = links(path)
        with _record_sql("update audit_events set") as updates:
            apply_state_retention(source, output, _policy())
        self.assertEqual(len(updates), 1)
        self.assertEqual(links(path), before)
        after = links(output / path.name)
        self.assertEqual(after[:2], before[:2])
        self.assertEqual(after[2][:2], (4, after[1][2]))
        self.assertNotEqual(after[2][2], before[3][2])
        self.assertEqual(verify_audit_integrity(output / path.name)["status"], "valid")

    def test_copy_retention_seals_surviving_audits_from_the_pre_chain_split_layout(self):
        source, output = self.root / "pre-chain", self.root / "output"
        write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
        _populate_retention_state(source)
        path = source / "control.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("alter table audit_events rename to original_audits")
            db.execute("""create table audit_events (
                sequence integer primary key autoincrement, event_type text not null,
                workflow_id text not null, workflow_version text not null, run_id text not null,
                timestamp text not null, payload_json text not null)""")
            db.execute("""insert into audit_events select sequence,event_type,workflow_id,workflow_version,
                          run_id,timestamp,payload_json from original_audits""")
            db.execute("drop table original_audits")
        before = _database_bytes(source)
        self.assertEqual(verify_audit_integrity(path)["status"], "legacy_unsealed")
        self.assertEqual(apply_state_retention(source, output, _policy())["deleted_run_audit_events"], 1)
        sealed = verify_audit_integrity(output / "control.sqlite3")
        self.assertEqual((sealed["status"], sealed["event_count"]), ("valid", 2))
        self.assertEqual(_database_bytes(source), before)

    def test_copy_preserves_pending_one_shot_and_explicit_empty_connector_inventory(self):
        from skill2workflow.schedules import LocalScheduleRunner
        for split in (False, True):
            with self.subTest(split=split):
                source, retained = self.root / f"source-{split}", self.root / f"retained-{split}"
                if split:
                    write_state_layout_marker(source, layout=SPLIT_STATE_LAYOUT_VERSION)
                runner = LocalScheduleRunner(source)
                definition = runner.add_schedule({"schedule": {"id": "once", "workflow_id": "wf", "version": "1",
                                                               "run_at": "2099-01-01T00:00:00Z"},
                                                  "trigger": {"input": {"memo": "private-future-input"}}})
                (source / "connectors.json").write_bytes(b"[]\n")
                before = {name: (source / name).read_bytes() for name in ("schedules/once.json", "connectors.json")}
                self.assertEqual(runner.control_plane.list_connectors(), [])
                result = apply_state_retention(source, retained, _policy())
                self.assertEqual(result["status"], "retained_copy_created")
                self.assertNotIn("private-future-input", json.dumps(result))
                for name, original in before.items():
                    with self.subTest(member=name):
                        self.assertTrue((retained / name).is_file(), name)
                        self.assertEqual((retained / name).read_bytes(), original)
                        self.assertEqual((source / name).read_bytes(), original)
                reopened = LocalScheduleRunner(retained)
                self.assertEqual([row["schedule"]["id"] for row in reopened.store.list_schedules()], ["once"])
                self.assertEqual(reopened.get_schedule("once"), definition)
                self.assertEqual(reopened.control_plane.list_connectors(), [])

    def test_copy_after_online_retention_binds_each_audit_receipt_to_its_approved_policy(self):
        source, output = self.root / "source", self.root / "retained"
        _populate_retention_state(source)
        online = apply_online_retention(source, _policy())
        policy = _policy(2)
        policy["retention"]["delete_before"] = "2028-01-01T00:00:00Z"
        copied = apply_state_retention(source, output, policy)
        for path, reports in ((source, [online]), (output, [online, copied])):
            with state_database(path, "control.sqlite3") as db:
                receipts = [json.loads(row[0])["policy_sha256"] for row in db.execute(
                    "select payload_json from audit_events where event_type='retention_batch_pruned' order by sequence")]
            self.assertEqual(receipts, [report["policy_sha256"] for report in reports])
            self.assertEqual(verify_audit_integrity(runtime_database(path, "control.sqlite3"))["status"], "valid")

    def test_retention_refuses_changed_or_missing_workspace_members_after_purge(self):
        source = self.root / "source"
        _populate_retention_state(source)
        with closing(LocalControlPlane(source)) as control:
            artifact = control.publish_workflow(_waiting_workflow())["artifact"]
        source_bytes = _database_bytes(source)
        inventory = source / "connectors.json"
        inventory.write_bytes(b"[]\n")
        for action in ("replace", "remove", "add", "artifact", "unexpected_file"):
            with self.subTest(action=action):
                output = self.root / action
                def mutate(copy, *args, action=action):
                    counts = _purge_retained_copy(copy, *args)
                    if action == "remove":
                        (copy / "connectors.json").unlink()
                    elif action == "replace":
                        (copy / "connectors.json").write_bytes(b"[ ]")
                    elif action == "artifact":
                        # Equivalent JSON still has to preserve the registered file's original bytes.
                        with (copy / artifact).open("ab") as member:
                            member.write(b" ")
                    elif action == "unexpected_file":
                        (copy / "unlisted.json").write_bytes(b"private-retired-input")
                    else:
                        schedule = copy / "schedules" / "unexpected.json"
                        schedule.parent.mkdir(exist_ok=True)
                        schedule.write_text(json.dumps({"schedule": {"id": "unexpected", "workflow_id": "w",
                                                                     "version": "1", "run_at": "2099-01-01"}}))
                    return counts

                with patch("skill2workflow.retention._purge_retained_copy", side_effect=mutate):
                    with self.assertRaises(ValueError):
                        apply_state_retention(source, output, _policy())
                self.assertFalse(output.exists())
                self.assertEqual(inventory.read_bytes(), b"[]\n")
                self.assertEqual(_database_bytes(source), source_bytes)

    def test_apply_does_not_replace_destination_created_after_verification(self):
        root = self.root
        source, output = root / "source", root / "retained"
        before = _populate_retention_state(source)
        inodes = []

        def concurrent_publish(stage, destination, label):
            output.mkdir()
            inodes.append(output.stat().st_ino)
            publish_directory(stage, destination, label)

        with patch("skill2workflow.backup._verify_backup_directory", wraps=_verify_backup_directory) as scans, \
                patch("skill2workflow.retention.publish_directory", concurrent_publish):
            with self.assertRaisesRegex(ValueError, "retention output directory must not already exist"):
                apply_state_retention(source, output, _policy())

        self.assertEqual(scans.call_count, 1)  # The final database is verified in its retained directory.
        self.assertEqual(inodes, [output.stat().st_ino])
        self.assertEqual(list(output.iterdir()), [])
        self.assertEqual(set(root.iterdir()), {source, output})
        self.assertEqual(_database_bytes(source), before)

    def test_retention_removes_timeout_projection_only_from_retained_copy(self):
        root = self.root
        source, output = root / "source", root / "retained"
        control = LocalControlPlane(source, storage="sqlite")
        workflow = _waiting_workflow()
        workflow["policies"] = {"workflow_timeout_ms": 5}
        control.publish_workflow(workflow)
        control.executor._clock = lambda: "2025-01-01T00:00:00+00:00"
        run = control.run_published_workflow("workflow_cancel_retention", "0.1.0")
        control.expire_workflow_deadlines("2025-01-01T00:00:01+00:00")
        RecurringScheduleStore(source)
        run_id = run["run_id"]
        with control.executor.store._connection() as connection:
            connection.execute("update runs set updated_at = '2025-01-01' where run_id = ?", (run_id,))
        result = apply_state_retention(source, output, _policy())
        self.assertEqual(result["deleted_terminal_runs"], 1)
        with closing(sqlite3.connect(runtime_database(output, "runs.sqlite3"))) as connection:
            self.assertEqual(connection.execute("select * from run_deadline_index").fetchall(), [])
        self.assertEqual(control.executor.workflow_timeout_page(1, "")[0], [run_id])

    def test_purge_explicitly_enables_uri_and_keeps_attached_runs_read_only(self):
        state = self.root / 'retained #?% 国际'
        write_state_layout_marker(state, layout=SPLIT_STATE_LAYOUT_VERSION)
        _populate_retention_state(state)
        connect = sqlite3.connect
        options = []
        attached = []

        class CheckedConnection:
            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def execute(inner, sql, parameters=()):
                result = inner.connection.execute(sql, parameters)
                if sql.lower().startswith('attach database'):
                    attached.append(parameters[0])
                    with self.assertRaisesRegex(sqlite3.OperationalError, 'readonly'):
                        inner.connection.execute('delete from run_state.runs')
                return result

        def checked_connect(database, *args, **kwargs):
            connection = connect(database, *args, **kwargs)
            if str(database) == str(state / 'control.sqlite3') and not options:
                options.append(kwargs)
                return CheckedConnection(connection)
            return connection

        with patch('skill2workflow.retention.sqlite3.connect', side_effect=checked_connect):
            result = _purge_retained_copy(state, normalize_retention_policy(_policy())["retention"], "unused-for-split")
        self.assertEqual(options, [{'uri': True}])
        self.assertEqual(attached, [(state / 'runs.sqlite3').resolve().as_uri() + '?mode=ro'])
        self.assertEqual(result['deleted_terminal_runs'], 1)
        with closing(connect(state / 'runs.sqlite3')) as connection:
            self.assertCountEqual(connection.execute('select status from runs').fetchall(),
                                  [('waiting',), ('failed',)])

    def test_remote_readiness_returns_counts_only_when_state_is_quiesced(self):
        source = self.root / "source"
        _populate_retention_state(source)
        report = build_state_retention_readiness_report(source, _policy())

        self.assertEqual(report["schema_version"], RETENTION_READINESS_SCHEMA_VERSION)
        self.assertEqual(report["status"], "ready")
        self.assertTrue(report["plan_available"])
        self.assertFalse(report["active_scheduler_lease"])
        self.assertEqual(report["eligible"]["terminal_runs"], 1)
        self.assertEqual(report["eligible"]["run_events"], 1)
        self.assertEqual(report["preserved"]["nonterminal_runs"], 1)
        self.assertEqual(report["blocking_reasons"], [])

    def test_remote_readiness_with_active_lease_is_blocked_without_counts(self):
        source = self.root / "source"
        _populate_retention_state(source)
        with state_database(source, "scheduler.sqlite3") as connection:
            connection.execute(
                "insert into scheduler_leases values (?, ?, ?)",
                ("active-owner", "active-token", 4102444800.0),
            )
        report = build_state_retention_readiness_report(source, _policy())

        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["plan_available"])
        self.assertTrue(report["active_scheduler_lease"])
        self.assertEqual(report["blocking_reasons"], ["active_scheduler_lease"])
        self.assertTrue(all(value is None for value in report["eligible"].values()))
        self.assertTrue(all(value is None for value in report["preserved"].values()))

    def test_remote_readiness_rechecks_the_lease_in_its_counts_snapshot(self):
        source = self.root / "source"
        _populate_retention_state(source)

        def lease_after_preflight(*args, **kwargs):
            checked = inspect_state_backup_readiness(*args, **kwargs)
            with state_database(source, "scheduler.sqlite3") as db:
                db.execute("insert into scheduler_leases values ('worker', 'owner', 4102444800.0)")
            return checked

        with patch("skill2workflow.retention.inspect_state_backup_readiness", side_effect=lease_after_preflight) as preflight:
            report = build_state_retention_readiness_report(source, _policy())
        self.assertEqual(preflight.call_count, 1)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(all(value is None for value in (*report["eligible"].values(), *report["preserved"].values())))

    def test_policy_requires_aware_cutoff_and_exact_safe_terminal_statuses(self):
        normalized = normalize_retention_policy(_policy())

        self.assertEqual(normalized["schema_version"], "skill2workflow-retention-policy-0.1.0")
        self.assertEqual(
            normalize_retention_policy(_policy(2))["schema_version"],
            "skill2workflow-retention-policy-0.2.0",
        )
        self.assertEqual(
            normalize_retention_policy(_policy_v3())["schema_version"],
            RETENTION_POLICY_SCHEMA_VERSION,
        )
        self.assertEqual(normalized["retention"]["delete_before"], "2026-01-01T00:00:00+00:00")
        invalid = [
            {},
            {**_policy(), "unknown": True},
            {
                **_policy(),
                "retention": {**_policy()["retention"], "delete_before": "2026-01-01"},
            },
            {
                **_policy(),
                "retention": {
                    **_policy()["retention"],
                    "terminal_run_statuses": ["completed", "failed", "waiting"],
                },
            },
            {
                **_policy(),
                "retention": {
                    **_policy()["retention"],
                    "terminal_dispatch_statuses": ["completed", "claimed"],
                },
            },
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    normalize_retention_policy(payload)

    def test_v2_policy_disposes_cancelled_runs_and_their_cancellation_ledger(self):
        root = self.root
        source = root / "source"
        control = LocalControlPlane(source, storage="sqlite")
        control.publish_workflow(_waiting_workflow())
        waiting = control.run_published_workflow("workflow_cancel_retention", "0.1.0")
        control.cancel_published_run(waiting["run_id"])
        RecurringScheduleStore(source)
        with state_database(source, "runs.sqlite3") as connection:
            connection.execute(
                "update runs set updated_at = '2025-01-01 00:00:00' where run_id = ?",
                (waiting["run_id"],),
            )
            connection.commit()
        output = root / "retained"

        plan = inspect_state_retention(source, _policy(2))
        result = apply_state_retention(source, output, _policy(2))
        with state_database(output, "runs.sqlite3") as connection:
            run_count = connection.execute(
                "select count(*) from runs where run_id = ?", (waiting["run_id"],)
            ).fetchone()[0]
            cancellation_count = connection.execute(
                "select count(*) from run_cancellations where run_id = ?",
                (waiting["run_id"],),
            ).fetchone()[0]

        self.assertEqual(plan["eligible_terminal_runs"], 1)
        self.assertEqual(plan["eligible_run_cancellations"], 1)
        self.assertEqual(result["deleted_terminal_runs"], 1)
        self.assertEqual(result["deleted_run_cancellations"], 1)
        self.assertEqual(run_count, 0)
        self.assertEqual(cancellation_count, 0)

    def test_v3_policy_disposes_interrupted_runs_and_execution_ledger(self):
        root = self.root
        source = root / "source"
        _populate_retention_state(source)
        run_id = "run_old_interrupted_private"
        timestamp = "2025-01-01T00:00:00+00:00"
        with state_database(source, "runs.sqlite3") as db:
            _seed_run(db, run_id, "interrupted", "2025-01-01 00:00:00", "private-interrupted-value",
                      event_type="run_interrupted", event_at=timestamp)
            db.execute("insert into run_executions values (?, ?, ?, ?, ?, ?)",
                       (run_id, "private-owner", "private-execution", "interrupted", timestamp, timestamp))
        with state_database(source, "control.sqlite3") as db:
            db.execute("""insert into audit_events(event_type, workflow_id, workflow_version, run_id, timestamp, payload_json)
                          values ('run_interrupted', 'workflow_retention_private', '0.1.0', ?, ?, '{}')""", (run_id, timestamp))
        rebuild_audit_integrity(runtime_database(source, "control.sqlite3"))
        output = root / "retained"

        plan = inspect_state_retention(source, _policy_v3())
        result = apply_state_retention(source, output, _policy_v3())
        with state_database(output, "runs.sqlite3") as connection:
            run = connection.execute(
                "select 1 from runs where run_id = ?", (run_id,)
            ).fetchone()
            ticket = connection.execute(
                "select 1 from run_executions where run_id = ?", (run_id,)
            ).fetchone()

        self.assertEqual(plan["eligible_run_executions"], 1)
        self.assertEqual(result["deleted_run_executions"], 1)
        self.assertIsNone(run)
        self.assertIsNone(ticket)

    def test_plan_is_read_only_and_reports_only_eligible_aggregate_counts(self):
        state_dir = self.root / "state"
        expected = _populate_retention_state(state_dir)
        before = _database_bytes(state_dir)

        plan = inspect_state_retention(state_dir, _policy())

        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["strategy"], "copy_on_write")
        self.assertTrue(plan["source_preserved"])
        self.assertEqual(len(plan["policy_sha256"]), 64)
        self.assertEqual(plan["eligible_terminal_runs"], 1)
        self.assertEqual(plan["eligible_run_events"], 1)
        self.assertEqual(plan["eligible_run_audit_events"], 1)
        self.assertEqual(plan["eligible_terminal_dispatches"], 1)
        self.assertEqual(plan["preserved_nonterminal_runs"], 1)
        self.assertEqual(plan["preserved_claimed_dispatches"], 1)
        self.assertEqual(before, expected)
        self.assertNotIn("old-completed-private", json.dumps(plan))

    def test_apply_publishes_verified_copy_and_preserves_protected_and_source_state(self):
        root = self.root
        source = root / "source"
        before = _populate_retention_state(source)
        output = root / "retained"
        plan = inspect_state_retention(source, _policy())

        result = apply_state_retention(source, output, _policy())

        self.assertEqual(_database_bytes(source), before)
        with state_database(output, "runs.sqlite3") as connection:
            runs = dict(connection.execute("select run_id, status from runs"))
            events = {row[0] for row in connection.execute("select run_id from run_events")}
        with state_database(output, "control.sqlite3") as connection:
            audit_runs = {row[0] for row in connection.execute("select run_id from audit_events")}
        with state_database(output, "scheduler.sqlite3") as connection:
            dispatches = dict(
                connection.execute("select dispatch_id, status from schedule_dispatches")
            )
        output_bytes = b"".join(_database_bytes(output).values())

        self.assertEqual(result["status"], "retained_copy_created")
        self.assertEqual(result["policy_sha256"], plan["policy_sha256"])
        self.assertEqual(result["deleted_terminal_runs"], 1)
        self.assertEqual(result["deleted_run_events"], 1)
        self.assertEqual(result["deleted_run_audit_events"], 1)
        self.assertEqual(result["deleted_terminal_dispatches"], 1)
        self.assertNotIn("run_old_completed_private", runs)
        self.assertNotIn("run_old_completed_private", events)
        self.assertNotIn("run_old_completed_private", audit_runs)
        self.assertEqual(runs["run_old_waiting_private"], "waiting")
        self.assertEqual(runs["run_new_failed_private"], "failed")
        self.assertEqual(dispatches["dispatch_old_claimed_private"], "claimed")
        self.assertEqual(dispatches["dispatch_new_failed_private"], "failed")
        self.assertNotIn("dispatch_old_completed_private", dispatches)
        self.assertNotIn(b"private-old-customer-value", output_bytes)
        self.assertNotIn(b"run_old_completed_private", output_bytes)
        self.assertNotIn(b"dispatch_old_completed_private", output_bytes)

    def test_apply_rejects_active_service_existing_or_nested_output_and_is_atomic_on_failure(self):
        root = self.root
        source = root / "source"
        before = _populate_retention_state(source)
        with state_database(source, "scheduler.sqlite3") as connection:
            connection.execute(
                "insert into scheduler_leases values (?, ?, ?)",
                ("recurring-dispatcher", "active", 4_000_000_000),
            )
        with self.assertRaisesRegex(ValueError, "active scheduler lease"):
            apply_state_retention(source, root / "active-output", _policy())
        with state_database(source, "scheduler.sqlite3") as connection:
            connection.execute("delete from scheduler_leases")
        before = _database_bytes(source)

        existing = root / "existing"
        existing.mkdir()
        with self.assertRaisesRegex(ValueError, "must not already exist"):
            apply_state_retention(source, existing, _policy())
        with self.assertRaisesRegex(ValueError, "outside"):
            apply_state_retention(source, source / "nested", _policy())

        output = root / "failed-output"
        with patch(
            "skill2workflow.retention._purge_retained_copy",
            side_effect=OSError("injected private failure"),
        ):
            with self.assertRaisesRegex(OSError, "injected private failure"):
                apply_state_retention(source, output, _policy())

        self.assertFalse(output.exists())
        self.assertEqual(_database_bytes(source), before)

    def test_real_process_retention_smoke_proves_disposal_and_service_cutover(self):
        result = subprocess.run(
            [
                sys.executable,
                "scripts/retention_smoke.py",
                "--work-dir",
                str(self.root / "smoke"),
            ],
            cwd=str(Path(__file__).resolve().parents[1]),
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = json.loads(result.stdout)
        self.assertEqual(evidence["status"], "passed")
        self.assertTrue(evidence["checks"]["active_service_blocked"])
        self.assertTrue(evidence["checks"]["source_preserved"])
        self.assertTrue(evidence["checks"]["terminal_data_removed"])
        self.assertTrue(evidence["checks"]["protected_state_preserved"])
        self.assertTrue(evidence["checks"]["retained_service_ready"])
        self.assertTrue(evidence["checks"]["retained_service_trigger"])
        self.assertTrue(evidence["checks"]["private_values_absent"])


def _policy(version=1):
    statuses = ["completed", "failed"]
    if version >= 2:
        statuses.append("cancelled")
    if version >= 3:
        statuses.append("interrupted")
    return {
        "schema_version": f"skill2workflow-retention-policy-0.{version}.0",
        "retention": {
            "delete_before": "2026-01-01T00:00:00Z",
            "terminal_run_statuses": statuses,
            "terminal_dispatch_statuses": ["completed", "failed", "skipped", "uncertain"],
        },
    }


def _policy_v3():
    return _policy(3)


def _seed_run(db, run_id, status, updated_at, customer, *, event_type="private-event", event_at=None):
    workflow_id, node = "workflow_retention_private", "private-node"
    state = {
        "run_id": run_id, "workflow_id": workflow_id, "workflow_version": "0.1.0",
        "current_node": node, "status": status, "context": {"customer": customer},
        "events": [{"type": event_type, "node_id": node}] if event_at else [],
    }
    db.execute("insert into runs values (?, ?, ?, ?, ?, ?, ?)",
               (run_id, workflow_id, "0.1.0", status, node, json.dumps(state), updated_at))
    db.execute("insert into run_events values (?, ?, ?, ?, ?, ?)",
               (run_id, 1, event_type, node, event_at or updated_at, "{}"))


def _populate_retention_state(state_dir: Path):
    LocalControlPlane(state_dir, storage="sqlite")
    RecurringScheduleStore(state_dir)
    runs = [
        ("run_old_completed_private", "completed", "2025-01-01 00:00:00"),
        ("run_old_waiting_private", "waiting", "2025-01-01 00:00:00"),
        ("run_new_failed_private", "failed", "2027-01-01 00:00:00"),
    ]
    with state_database(state_dir, "runs.sqlite3") as connection:
        for run_id, status, updated_at in runs:
            customer = "private-old-customer-value" if status == "completed" else "private-protected-customer-value"
            _seed_run(connection, run_id, status, updated_at, customer)
    with state_database(state_dir, "control.sqlite3") as connection:
        for index, (run_id, _, timestamp) in enumerate(runs, start=1):
            connection.execute(
                """
                insert into audit_events (
                    sequence, event_type, workflow_id, workflow_version,
                    run_id, timestamp, payload_json
                ) values (?, ?, ?, ?, ?, ?, ?)
                """,
                (index, "run_event", "workflow_retention_private", "0.1.0", run_id, timestamp, "{}"),
            )
    rebuild_audit_integrity(runtime_database(state_dir, "control.sqlite3"))
    dispatches = [
        ("dispatch_old_completed_private", "completed", "2025-01-01T00:00:00+00:00"),
        ("dispatch_old_claimed_private", "claimed", "2025-01-01T00:00:00+00:00"),
        ("dispatch_new_failed_private", "failed", "2027-01-01T00:00:00+00:00"),
    ]
    with state_database(state_dir, "scheduler.sqlite3") as connection:
        for dispatch_id, status, scheduled_for in dispatches:
            connection.execute(
                "insert into schedule_dispatches values (?, ?, ?, ?, ?, ?, ?)",
                (
                    dispatch_id,
                    f"schedule-{dispatch_id}",
                    scheduled_for,
                    status,
                    "owner-private",
                    0,
                    json.dumps({"dispatch_id": dispatch_id, "status": status}),
                ),
            )
    return _database_bytes(state_dir)


def _database_bytes(state_dir: Path):
    return {
        name: (state_dir / name).read_bytes()
        for name in database_names(inspect_state_layout(state_dir))
    }


def _waiting_workflow():
    return cancellation_workflow("workflow_cancel_retention", "Cancellation retention")
