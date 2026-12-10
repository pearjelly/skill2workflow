"""Optional live PostgreSQL integration. Use a disposable test database."""
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.persistence.postgres import PostgresBackend
from skill2workflow.triggers import TriggerIdempotencyError


@skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
class PostgresJobsTests(TestCase):
    def test_idle_recovery_can_pass_a_busy_workspace_but_expired_jobs_still_need_the_fence(self):
        from tests.support.runtime import poll_until
        from tests.test_cron_replace_failover import _dispatcher

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            backend = owner.control_plane.backend
            queue = backend.job_queue()
            job = queue.enqueue("signal", "run", {}, None, "")
            queue.claim("owner", 1, 10, now=100)
            self.assertTrue(queue.begin(job["job_id"], "owner", now=101))
            with ThreadPoolExecutor(1) as worker:
                with backend.pool.connection() as lock:
                    lock.execute("select pg_advisory_xact_lock(hashtext(%s))", (backend.namespace,))
                    self.assertIsNone(worker.submit(queue.recover, now=109).result(timeout=3))
                    expired = worker.submit(queue.recover, now=110)
                    waiting = "select exists(select 1 from pg_locks where not granted and locktype='advisory' " \
                              "and pg_backend_pid()=any(pg_blocking_pids(pid)))"
                    poll_until(lambda: lock.execute(waiting).fetchone()[0], bool, timeout=3)
                    self.assertEqual(queue.get(job["job_id"])["status"], "running")
                    lock.execute("update worker_jobs set lease_until=115,owner=null where job_id=%s", (job["job_id"],))
                expired.result(timeout=3)
            self.assertEqual(queue.get(job["job_id"])["status"], "running")
            queue.recover(now=115)
            self.assertEqual(queue.get(job["job_id"])["status"], "uncertain")
            with backend.connection(), backend.pool.connection() as peer:
                queue.recover(now=116)
                self.assertFalse(peer.execute("select pg_try_advisory_xact_lock(hashtext(%s))",
                                              (backend.namespace,)).fetchone()[0])

    def test_claim_and_takeover_stream_only_their_requested_batch(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from skill2workflow.persistence.postgres import _Transaction
        from tests.test_cron_replace_failover import _dispatcher
        from tests.test_recurring_schedules import _recurring_definition

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            for name in ('one', 'three', 'two'):
                owner.store.add(_recurring_definition(extra_schedule={'id': name}))
            seen = []
            original = _Transaction.read_rows

            @contextmanager
            def observed(transaction, statement, parameters, **options):
                with original(transaction, statement, parameters, **options) as rows:
                    active, = transaction.db.execute("select count(*) from pg_cursors where name=%s", (rows.name,)).fetchone()
                    self.assertEqual(active, 1)
                    yield rows
                    seen.append(rows.itersize)
                closed, = transaction.db.execute("select count(*) from pg_cursors where name=%s", (rows.name,)).fetchone()
                self.assertEqual(closed, 0)

            with patch.object(_Transaction, 'read_rows', observed):
                self.assertTrue(owner.try_acquire(now_epoch=1000))
                claimed = owner.claim_due('2026-08-11T00:00:00Z', now_epoch=1001, max_items=2)
                self.assertEqual([row['schedule_id'] for row in claimed], ['one', 'three'])
                self.assertEqual(owner.recover_stale_claims(now_epoch=1002, after_acquire=True, max_items=1), 1)
            self.assertEqual(seen, [2, 1])
            records = owner.store.list_dispatches()
            self.assertCountEqual([row['status'] for row in records], ['uncertain', 'claimed'])

    def test_audit_retention_verification_releases_all_server_cursors(self):
        from tests.test_audit_integrity import _seal_batches
        from tests.test_cron_replace_failover import _dispatcher
        from skill2workflow.storage import _verify_audit_integrity_connection

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            with owner.control_plane.store._connection() as db:
                db.execute("begin immediate")
                _seal_batches(self, db, 70)
                self.assertEqual(_verify_audit_integrity_connection(db)["status"], "valid")
                db.execute("update audit_events set digest='changed' where sequence=3")
                self.assertEqual(_verify_audit_integrity_connection(db)["first_invalid_sequence"], 3)
                db.execute("update audit_retention_links set receipt=3 where sequence=208")
                invalid = _verify_audit_integrity_connection(db)
                self.assertEqual((invalid["reason"], invalid["first_invalid_sequence"]), ("digest_mismatch", 0))
                self.assertEqual(db.execute("select count(*) from pg_cursors").fetchone()[0], 0)

    def test_workflow_inventory_reads_only_the_registry(self):
        from tests.test_cron_replace_failover import _dispatcher
        from tests.test_dashboard import check_registry_inventory

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            check_registry_inventory(self, owner.control_plane)

    def test_artifact_report_pins_catalog_and_postgres_body(self):
        import psycopg
        from tests.test_control_plane import check_artifact_report_snapshot
        from tests.test_cron_replace_failover import _dispatcher

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            control = owner.control_plane
            def remove_record():
                with psycopg.connect(os.environ["HALFBEAK_TEST_POSTGRES_DSN"]) as other:
                    other.execute(f"delete from {control.backend.namespace}.workflow_versions")
            check_artifact_report_snapshot(self, control, remove_record)

    def test_idle_deadline_sweep_does_not_contend_for_the_workspace_writer(self):
        from tests.test_control_plane import check_deadline_sweep_without_idle_writer
        from tests.test_cron_replace_failover import _dispatcher

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            check_deadline_sweep_without_idle_writer(self, owner.control_plane)

    def test_registry_iterator_streams_one_server_cursor_and_preserves_its_transaction(self):
        from contextlib import closing
        from tests.test_cron_replace_failover import _dispatcher
        from tests.test_dashboard import _workflow

        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            control = owner.control_plane
            control.publish_workflow(_workflow("1.0.0", "Start"))
            store = control.store
            with store._connection() as db:
                def open_cursors():
                    return db.db.execute("select count(*) from pg_cursors where name like 's2w_%'").fetchone()[0]

                with closing(store.iter_workflow_records()) as records:
                    self.assertEqual(next(records)[1]["version"], "1.0.0")
                    self.assertEqual(open_cursors(), 1)
                    with store._snapshot() as nested:
                        self.assertIs(nested, db)
                self.assertEqual(open_cursors(), 0)

    def test_bounded_operator_snapshots_match_sqlite_and_own_their_overlays(self):
        import json
        import psycopg
        from psycopg import sql
        from contextlib import ExitStack, closing
        from scripts.skill2workflow_testing.service import linear_workflow
        from skill2workflow.dashboard import build_control_snapshot_from_control

        workflow = linear_workflow("workflow_parity", "Shared fixture")
        instant = "2026-02-01T10:00:00+00:00"
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
            backend = PostgresBackend(dsn, workspace=uuid.uuid4().hex)
            def drop_namespace():
                with psycopg.connect(dsn) as db:
                    db.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(backend.namespace)))
            stack.callback(drop_namespace)
            stack.callback(backend.close)
            with backend.connection() as db:
                self.assertIsNone(db.execute("select to_regclass('run_snapshot_rows')").fetchone()[0])
            controls = [stack.enter_context(closing(LocalControlPlane(Path(tmp) / name, storage=storage)))
                        for name, storage in (("local", "sqlite"), ("remote", backend))]
            for control in controls:
                store = control.executor.store
                for i in range(40):
                    failed = i == 0
                    run_id = f"run_parity_{i:02}"
                    result = {"status": "failed", "error": "same failure"} if failed else {"status": "completed"}
                    store.save({
                        "run_id": run_id, "workflow_id": workflow["workflow"]["id"], "workflow_version": "0.1.0",
                        "workflow": workflow, "status": "failed" if failed else "completed", "current_node": "end",
                        "context": {"input": {"message": "private-input"}}, "node_results": {"start": result},
                        "events": [{"type": "node_completed", "node_id": "start", "timestamp": instant}],
                    })
                    with store._connection() as db:
                        # Equal persisted times exercise the run-ID tie breaker on both engines.
                        db.execute("update runs set updated_at=? where run_id=?", (instant, run_id))
            for limit in (32, 40):
                local, remote = [build_control_snapshot_from_control(control, max_items=limit) for control in controls]
                self.assertEqual(local, remote)
                self.assertEqual(local["window"]["runs"], {"total": 40, "returned": limit, "truncated": limit < 40})
                self.assertEqual(local["summary"]["run_status_counts"], {"completed": 39, "failed": 1})
                ids = [f"run_parity_{i:02}" for i in range(40 - limit, 40)]
                self.assertEqual([row["run_id"] for row in local["runs"]], ids)
                self.assertNotIn("private-input", json.dumps(local))
                if limit == 40:
                    self.assertEqual(local["runs"][0]["node_overlays"]["start"]["error"], "same failure")
                for page, control in zip((local, remote), controls, strict=True):
                    page["runs"][-1]["node_overlays"]["start"]["status"] = "changed"
                    self.assertNotEqual(page["runs"][-2]["node_overlays"]["start"]["status"], "changed")
                    again = build_control_snapshot_from_control(control, max_items=limit)
                    self.assertNotEqual(again["runs"][-1]["node_overlays"]["start"]["status"], "changed")

    def test_republication_verifies_existing_postgres_artifact_and_rolls_back_a_rejected_insert(self):
        import psycopg
        from contextlib import closing
        from dataclasses import replace
        from tests.support.runtime import serving_address
        from tests.test_service import _service_config
        from tests.test_guarded_workflow_publication import check_existing_publication, _publication_events
        from tests.test_http_request_preflight import _example

        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        name = uuid.uuid4().hex
        with TemporaryDirectory() as tmp, closing(PostgresBackend(dsn, workspace=name)) as backend:
            try:
                control = LocalControlPlane(Path(tmp), storage=backend)
                def replace_body(record, body):
                    key = record["workflow_id"] + "@" + record["version"]
                    with backend.connection() as db:
                        if body is None:
                            db.execute("delete from workflow_artifacts where record_key=?", (key,))
                        else:
                            db.execute("update workflow_artifacts set document=? where record_key=?", (body, key))
                secret = Path(tmp) / "dsn"
                secret.write_text(dsn)
                secret.chmod(0o600)
                config = replace(_service_config(Path(tmp)), storage="postgres", postgres_dsn_file=secret,
                                 postgres_workspace=name)
                with serving_address(config) as address:
                    check_existing_publication(self, control, replace_body, address)
                events = _publication_events(control)
                registry = control.list_workflows()
                with backend.connection() as db:
                    db.execute("alter table workflow_artifacts add check (record_key not like 'rollback_doc@%')")
                other = _example()
                other["workflow"]["id"] = "rollback_doc"
                with self.assertRaises(OSError):
                    control.publish_workflow(other)
                self.assertEqual(_publication_events(control), events)
                self.assertEqual(control.list_workflows(), registry)
                with backend.connection() as db:
                    self.assertIsNone(db.execute("select 1 from workflow_topology_counts where record_key like 'rollback_doc@%'").fetchone())
            finally:
                with psycopg.connect(dsn) as db:
                    db.execute(f"drop schema {backend.namespace} cascade")

    def test_recovered_trigger_replays_only_its_bound_receipt(self):
        import asyncio
        from contextlib import closing
        from skill2workflow.engine.worker_pool import WorkerPool
        from tests.test_worker_pool import check_recovered_trigger

        async def exercise(root, backend):
            control = LocalControlPlane(root, storage=backend)
            pool = WorkerPool(control, workers=1)
            try:
                await check_recovered_trigger(self, control, pool)
                from tests.test_control_plane import check_racing_trigger_claim
                check_racing_trigger_claim(self, control, {"workflow_id": "workflow_service", "version": "0.1.0",
                                                           "idempotency_key": "contended"})
            finally:
                await pool.close()

        with TemporaryDirectory() as tmp, closing(PostgresBackend(os.environ["HALFBEAK_TEST_POSTGRES_DSN"], workspace=uuid.uuid4().hex)) as backend:
            asyncio.run(exercise(Path(tmp), backend))

    def test_go_live_audit_reads_the_proven_postgres_workspace_and_rejects_an_unrelated_local_store(self):
        import json
        from contextlib import closing
        from dataclasses import replace
        from unittest.mock import patch
        from skill2workflow.run_audit_scan import live_audit_coverage
        from skill2workflow.service import load_service_config
        from tests.test_configured_go_live import _invoke, _runtime
        from skill2workflow.service_bootstrap import initialize_service_workspace
        from skill2workflow.schedules import RecurringScheduleStore
        import socket

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            path = Path(initialize_service_workspace(root/"local", port=port)["config_file"])
            state_dir = load_service_config(path).state_dir
            LocalControlPlane(state_dir, storage="sqlite").close()
            RecurringScheduleStore(state_dir)  # Unrelated clean SQLite state in the same directory.
            document = json.loads(path.read_bytes())
            sqlite_config = path.with_name("sqlite.json")
            sqlite_config.write_bytes(path.read_bytes())
            sqlite_config.chmod(0o600)
            secret = root / "dsn"
            secret.write_text(os.environ["HALFBEAK_TEST_POSTGRES_DSN"])
            secret.chmod(0o600)
            name = uuid.uuid4().hex
            document["runtime"].update(storage="postgres", postgres_dsn_file=str(secret), postgres_workspace=name,
                                       recurring_dispatch_enabled=False)
            path.write_text(json.dumps(document))
            config = load_service_config(path)

            def check(config_path, *options):
                code, output, errors = _invoke(["service-go-live-check", "--configured-instance", "--config",
                                                str(config_path), "--require-clean-run-audit", *options])
                self.assertEqual(errors, "")
                return code, json.loads(output)

            with _runtime(config), closing(PostgresBackend.from_config(config)) as backend:
                control = LocalControlPlane(root/"operator", storage=backend)
                from tests.test_service import _workflow
                def commit_during_scan(runs, audit):
                    self.assertIs(runs, audit)
                    self.assertEqual(runs.execute("select current_setting('transaction_read_only'), "
                                                  "current_setting('transaction_isolation')").fetchone(), ("on", "repeatable read"))
                    control.executor.run(_workflow())  # Independent writer, with no control-plane evidence.
                    return live_audit_coverage(runs, audit)
                with patch("skill2workflow.run_audit_scan.live_audit_coverage", side_effect=commit_during_scan) as observed:
                    code, report = check(path, "--require-recurring-dispatch-held")
                    observed.assert_called_once()
                self.assertEqual((code, report["run_audit"]), (0, {"status": "clean", "checked_runs": 0, "attention_runs": 0}), report)
                with patch("skill2workflow.run_audit_scan.live_audit_coverage") as skipped:
                    with patch("skill2workflow.operational_readiness._audit_check", return_value={"status": "unavailable"}):
                        code, report = check(path)
                        self.assertNotEqual(code, 0)
                        self.assertEqual(report["run_audit"]["status"], "not_checked")
                    code, _, _ = _invoke(["service-go-live-check", "--configured-instance", "--config", str(path)])
                    self.assertEqual(code, 0)
                    skipped.assert_not_called()
                code, report = check(path)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["run_audit"], {"status": "attention", "checked_runs": 1, "attention_runs": 1})
                with patch("skill2workflow.run_audit_scan.live_audit_coverage", side_effect=ValueError("private corrupted state")):
                    code, report = check(path)
                    self.assertEqual((report["status"], report["run_audit"]), ("unavailable", {
                        "status": "unavailable", "checked_runs": None, "attention_runs": None}))
                    self.assertNotEqual(code, 0)
                with backend.connection() as tx:
                    tx.db.execute("""insert into runs(run_id,workflow_id,workflow_version,status,current_node,state_json,updated_at)
                                   select 'run_cap_'||i,'check','1','created','','{}','now' from generate_series(1,3200) i""")
                    tx.db.execute("""insert into run_summaries(run_id,workflow_id,workflow_version,status,current_node,
                                   event_count,node_result_count,updated_at) select run_id,workflow_id,workflow_version,
                                   status,current_node,0,0,updated_at from runs where workflow_id='check'""")
                code, report = check(path)
                self.assertNotEqual(code, 0)
                self.assertEqual((report["run_audit"]["status"], report["run_audit"]["checked_runs"]), ("incomplete", 3200))
                with backend.connection() as tx:
                    tx.db.execute("delete from runs where workflow_id='check'")
                with patch("skill2workflow.go_live.scan_live_run_audit", side_effect=AssertionError("wrong store")):
                    code, report = check(sqlite_config)
                self.assertNotEqual(code, 0)
                self.assertEqual(report["configured_instance"]["status"], "mismatch")
                self.assertEqual(report["run_audit"]["status"], "not_checked")
                document["runtime"]["postgres_workspace"] = name + "_other"
                with closing(PostgresBackend(os.environ["HALFBEAK_TEST_POSTGRES_DSN"], workspace=name+"_other")):
                    path.write_text(json.dumps(document))
                    code, report = check(path)
                    self.assertNotEqual(code, 0)
                    self.assertEqual(report["configured_instance"]["status"], "mismatch")
                    self.assertEqual(report["run_audit"]["status"], "not_checked")

            document["runtime"]["postgres_workspace"] = name
            path.write_text(json.dumps(document))
            with _runtime(replace(config, recurring_dispatch_enabled=True)), patch("skill2workflow.run_audit_scan.live_audit_coverage") as skipped:
                code, report = check(path, "--require-recurring-dispatch-held")
                self.assertNotEqual(code, 0)
                self.assertEqual(report["recurring_dispatch"]["status"], "enabled")
                self.assertEqual(report["run_audit"]["status"], "not_checked")
                skipped.assert_not_called()
            with _runtime(load_service_config(sqlite_config)):
                code, report = check(path)
                self.assertNotEqual(code, 0)
                self.assertEqual((report["configured_instance"]["status"], report["run_audit"]["status"]),
                                 ("mismatch", "not_checked"))

    def test_provisioned_schema_proof_with_only_workspace_privileges_and_dsn_alias(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from contextlib import closing
        from types import SimpleNamespace
        from skill2workflow.persistence.postgres import configured_audit_target, _namespace

        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        name = uuid.uuid4().hex
        role, namespace, password = "limited_" + name, _namespace(name), uuid.uuid4().hex
        with TemporaryDirectory() as tmp, psycopg.connect(dsn, autocommit=True) as admin:
            if not admin.execute("select rolsuper from pg_roles where rolname=current_user").fetchone()[0]:
                self.skipTest("disposable role provisioning needs a test administrator")
            admin.execute(sql.SQL("create role {} login password {}").format(sql.Identifier(role), sql.Literal(password)))
            try:
                admin.execute(sql.SQL("create schema {} authorization {}").format(sql.Identifier(namespace), sql.Identifier(role)))
                target = make_conninfo(dsn, dbname=admin.info.dbname, user=role, password=password)
                with closing(PostgresBackend(target, workspace=name)) as backend:
                    with backend.connection() as tx:
                        rights = tx.db.execute("""select rolsuper,pg_has_role(current_user,'pg_monitor','member'),
                            has_database_privilege(current_database(),'CREATE') from pg_roles where rolname=current_user""").fetchone()
                        self.assertEqual(rights, (False, False, False))
                    # The service can own its workspace while a provisioner owns the immutable bodies.
                    table = sql.Identifier(namespace, "workflow_artifacts")
                    admin.execute(sql.SQL("alter table {} owner to current_user").format(table))
                    admin.execute(sql.SQL("grant select,insert on {} to {}").format(table, sql.Identifier(role)))
                    with backend.connection() as tx:
                        self.assertEqual(tx.db.execute("""select has_table_privilege('workflow_artifacts','INSERT'),
                            has_any_column_privilege('workflow_artifacts','UPDATE')""").fetchone(), (True, False))
                    from tests.test_http_request_preflight import _example
                    control = LocalControlPlane(Path(tmp), storage=backend)
                    workflow = _example()
                    record = control.publish_workflow(workflow)
                    with backend.connection():
                        self.assertEqual(control.publish_workflow(workflow), record)
                        self.assertFalse(admin.execute("select pg_try_advisory_xact_lock(hashtext(%s))", (namespace,)).fetchone()[0])
                    admin.execute(sql.SQL("delete from {}").format(table))
                    self.assertEqual(control.publish_workflow(workflow), record)
                    self.assertEqual(len(control.list_audit_events()), 1)
                    secret = Path(tmp)/"dsn"
                    secret.write_text(make_conninfo(target, application_name="same target through alternate DSN"))
                    secret.chmod(0o600)
                    challenge = uuid.uuid4().hex
                    config = SimpleNamespace(postgres_dsn_file=secret, postgres_workspace=name)
                    with configured_audit_target(config, challenge) as proof:
                        self.assertEqual(backend.workspace_run_audit(challenge, proof, permitted=True),
                                         {"status": "clean", "checked_runs": 0, "attention_runs": 0})
                    self.assertIsNone(backend.workspace_run_audit(challenge, proof, permitted=True))
            finally:
                admin.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(namespace)))
                admin.execute(sql.SQL("drop role {}").format(sql.Identifier(role)))

    def test_skip_locked_cross_connection_replay_fencing_and_tenant_isolation(self):
        import psycopg
        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        with TemporaryDirectory():
            namespace = uuid.uuid4().hex
            backends = [PostgresBackend(dsn, workspace=w) for w in (namespace, namespace, namespace + "_other")]
            first, second, other = (b.job_queue() for b in backends)
            try:
                jobs = [first.enqueue("trigger", f"run_{i}", {"n": i}, str(i), str(i)) for i in range(9)]
                self.assertEqual(second.replay("0", "0"), jobs[0])
                with self.assertRaises(TriggerIdempotencyError):
                    second.replay("0", "different")
                with self.assertRaises(FileNotFoundError):
                    other.get(jobs[0]["job_id"])
                now = time.time()
                with first._pool.connection() as blocker:
                    blocker.execute("select job_id from worker_jobs where job_id=%s for update", (jobs[0]["job_id"],))
                    with ThreadPoolExecutor(2) as workers:
                        futures = [workers.submit(q.claim, owner, 4, 30, now=now) for q, owner in
                                   ((first, "a"), (second, "b"))]
                        claims = [f.result(timeout=3) for f in futures]
                    ids = {x["job_id"] for group in claims for x in group}
                    self.assertEqual(ids, {j["job_id"] for j in jobs[1:]})
                key = claims[0][0]["job_id"]
                self.assertTrue(first.begin(key, "a", now=now+1))
                second.recover(now=now+31)
                self.assertEqual(first.get(key)["status"], "uncertain")
                self.assertFalse(first.finish(key, "a", result={}, now=now+32))
                self.assertTrue(second.cancel_queued(jobs[0]["run_id"]))
            finally:
                for b in backends:
                    b.close()
                with psycopg.connect(dsn) as db:
                    for schema in {b.namespace for b in backends}:
                        db.execute(f"drop schema {schema} cascade")

    def test_replica_runs_queued_background_timer_without_changing_the_approval(self):
        import asyncio
        import psycopg
        from contextlib import closing
        from skill2workflow.engine.signals import current_approval
        from skill2workflow.engine.worker_pool import WorkerPool
        from tests.test_dag_runner import mixed_timer_dag

        dsn, name = os.environ["HALFBEAK_TEST_POSTGRES_DSN"], uuid.uuid4().hex

        async def run_timer(replica, root, child, gate):
            pool = WorkerPool(replica, workers=2, lease_seconds=3)
            await pool.start()
            try:
                for _ in range(100):
                    if replica.get_run(child)["status"] == "completed":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(replica.get_run(child)["status"], "completed")
                self.assertEqual(current_approval(replica.executor.store, root).gate, gate)
                job = await pool.submit_resume(root, True, gate.expected_waiting_sequence,
                                               form={"memo": "original form"}, actor_id="operator")
                self.assertEqual((await pool.wait(job["job_id"], 3000))["status"], "succeeded")
                self.assertEqual(replica.get_run(root)["status"], "completed")
                self.assertEqual(replica.verify_audit_integrity()["status"], "valid")
                self.assertEqual(replica.inspect_run_audit(summary_only=True)["status"], "clean")
            finally:
                await pool.close()

        with TemporaryDirectory() as tmp, closing(PostgresBackend(dsn, workspace=name)) as first:
            try:
                folder = Path(tmp)
                control = LocalControlPlane(folder / "first", storage=first, execution_owner="first")
                control.publish_workflow(mixed_timer_dag())
                state = control.run_published_workflow("fan", "1")
                root = state["run_id"]
                child = state["execution"]["group"]["children"][1]
                gate = current_approval(control.executor.store, root).gate
                with closing(PostgresBackend(dsn, workspace=name)) as second:
                    replica = LocalControlPlane(folder / "second", storage=second, execution_owner="second")
                    asyncio.run(run_timer(replica, root, child, gate))
            finally:
                with psycopg.connect(dsn) as db:
                    db.execute(f"drop schema {first.namespace} cascade")

    def test_durable_control_and_run_across_separate_service_hosts(self):
        import psycopg
        from tests.test_service import _approval_workflow

        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        name = uuid.uuid4().hex
        with TemporaryDirectory() as tmp:
            first = PostgresBackend(dsn, workspace=name)
            second = PostgresBackend(dsn, workspace=name)
            try:
                control = LocalControlPlane(Path(tmp) / "a", storage=first, execution_owner="first")
                replica = LocalControlPlane(Path(tmp) / "b", storage=second, execution_owner="second")
                control.publish_workflow(_approval_workflow())
                request = {"workflow_id": "workflow_service_approval", "version": "0.1.0", "idempotency_key": "ticket1"}
                waiting = replica.trigger_workflow(request)
                self.assertEqual(control.trigger_workflow(request), waiting)
                run_id = waiting["run_id"]
                self.assertEqual(replica.inspect_workflow_artifacts()["status"], "clean")
                self.assertEqual(control.get_run(run_id)["status"], "waiting")
                initial_wait = control.get_run(run_id)
                with first.connection() as db:
                    wait_revision, = db.execute("select max(revision) from run_checkpoint_changes where run_id=?", (run_id,)).fetchone()
                terminal = control.resume_published_run(run_id, approved=True)
                self.assertEqual(terminal["status"], "completed")
                self.assertEqual(replica.get_run(run_id)["events"], terminal["events"])
                self.assertEqual(replica.verify_audit_integrity()["status"], "valid")
                self.assertEqual(replica.inspect_run_audit_page(1)["status"], "clean")
                self.assertEqual(replica.inspect_run_audit(summary_only=True)["status"], "clean")
                self.assertEqual(replica.executor.store.snapshot_runs(limit=1)["items"][0]["run_id"], run_id)
                with first.connection() as db:
                    db.execute("delete from run_summaries where run_id=?", (run_id,))
                    db.execute("update runs set state_json='',status='',updated_at='' where run_id=?", (run_id,))
                self.assertEqual(replica.executor.store.replay_run(run_id, revision=wait_revision), initial_wait)
                self.assertEqual(replica.executor.store.rebuild_run_projections(run_id), terminal)
                self.assertEqual(control.executor.store.get_run_summary(run_id)["status"], "completed")
                from tests.test_worker_pool import check_concurrent_votes
                check_concurrent_votes(self, first.job_queue(), second.job_queue())
                from skill2workflow.persistence import schema
                with first.connection() as db:
                    self.assertLessEqual(set(schema.reference_columns()) - {"sqlite_sequence"}, set(schema.table_names(db)))
                    for table, expected in schema.reference_columns().items():
                        if table == "sqlite_sequence":
                            continue
                        with self.subTest(table=table):
                            columns = set(schema.column_names(db, table))
                            generated = {"sequence"} if table == "worker_jobs" else {"retention_sequence"}
                            self.assertEqual(columns - generated, expected)
                    previous, = db.execute("select digest from run_checkpoint_workflows where run_id=?", (run_id,)).fetchone()
                    db.execute("insert into run_workflow_documents values ('replacement','{}')")
                    db.execute("update run_checkpoint_workflows set digest='replacement' where run_id=?", (run_id,))
                    self.assertIsNone(db.execute("select 1 from run_workflow_documents where digest=?", (previous,)).fetchone())
                    db.rollback()
                from unittest.mock import patch
                from skill2workflow.storage import SqliteRunStore
                grouped = SqliteRunStore._run_event_counts
                def concurrent_evidence(*args):
                    counts = grouped(*args)
                    control.store.append_audit({"type": "concurrent_evidence", "run_id": run_id})
                    return counts
                with patch.object(SqliteRunStore, "_run_event_counts", side_effect=concurrent_evidence):
                    self.assertEqual(replica.inspect_run_audit(run_id)["status"], "clean")
                self.assertEqual(replica.inspect_run_audit(run_id)["status"], "attention")
                self.assertFalse(list(Path(tmp).rglob("*.sqlite3")))
            finally:
                first.close()
                second.close()
                with psycopg.connect(dsn) as db:
                    db.execute(f"drop schema {first.namespace} cascade")

    def test_two_service_replicas_admit_execute_and_observe_the_same_queue(self):
        import psycopg
        from contextlib import ExitStack
        from dataclasses import replace
        from fastapi.testclient import TestClient
        from skill2workflow.api.app import create_app
        from skill2workflow.service import RuntimeService
        from tests.test_service import _service_config, AUTH_TOKEN, _approval_workflow
        from tests.test_gate_forms import with_second_approver, check_parent_approval

        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        name = uuid.uuid4().hex
        headers = {"Authorization": "Bearer " + AUTH_TOKEN, "Idempotency-Key": "replica-ticket"}
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            secret = root / "dsn"
            secret.write_text(dsn)
            secret.chmod(0o600)
            hosts, clients = [], []
            for directory in ("host-a", "host-b"):
                base = root / directory
                base.mkdir()
                config = replace(_service_config(base), storage="postgres", postgres_dsn_file=secret,
                                 postgres_workspace=name, worker_concurrency=2)
                service = RuntimeService(with_second_approver(config, base))
                if not hosts:
                    def drop_schema(namespace=service.backend.namespace):
                        with psycopg.connect(dsn) as db:
                            db.execute(f"drop schema {namespace} cascade")
                    stack.callback(drop_schema)
                hosts.append(service)
                stack.callback(service.backend.close)
                stack.callback(service._server.server_close)
                service.scheduler.start()
                stack.callback(service.scheduler.stop)
                service._status = "ready"
                self.assertEqual(service.readiness()[0], 200)
                clients.append(stack.enter_context(TestClient(create_app(service))))
            from skill2workflow.service_client import wait_for_service_ready
            from tests.support.runtime import serving_address
            with serving_address(config) as (host, port):
                probe = wait_for_service_ready(f"http://{host}:{port}", timeout_seconds=0)
                self.assertEqual(probe["status"], "ready", probe)
            self.assertTrue(hosts[0].scheduler.dispatcher.has_current_lease())
            self.assertFalse(hosts[1].scheduler.dispatcher.has_current_lease())
            from skill2workflow.domain.operations import OperationalReadiness, RuntimeInfo, SupportBundle
            for replica in clients:
                support = SupportBundle.model_validate(replica.get("/api/v1/support-bundle", headers=headers).json())
                self.assertEqual(support.service.storage, "postgres")
                info = RuntimeInfo.model_validate(replica.get("/api/v1/runtime-info", headers=headers).json())
                self.assertEqual(info.state_layout_version, "skill2workflow-postgres-layout-0.2.0")
                report = OperationalReadiness.model_validate(replica.get("/api/v1/operational-readiness", headers=headers).json())
                self.assertTrue(report.service.ready)
                self.assertEqual(report.checks.offline_backup.status, "not_applicable")
            from tests.test_retention import _policy_v3
            from skill2workflow.domain.operations import RetentionReadiness
            for replica in clients:
                response = replica.post("/api/v1/retention-readiness", headers=headers, json={"policy": _policy_v3()})
                self.assertEqual(response.status_code, 200, response.text)
                retention = RetentionReadiness.model_validate(response.json())
                self.assertTrue(retention.plan_available)
                self.assertTrue(retention.active_scheduler_lease)
                self.assertEqual(retention.eligible.terminal_runs, 0)
            hosts[0].control_plane.publish_workflow(_approval_workflow())
            self.assertEqual(hosts[1].control_plane.store.workflow_topology_counts(["workflow_service_approval@0.1.0"]),
                             {"workflow_service_approval@0.1.0": (4, 3)})
            path = "/api/v1/triggers/workflow_service_approval/0.1.0"
            queued = clients[0].post(path, headers=headers, json={})
            self.assertEqual(queued.status_code, 202, queued.text)
            waited = clients[1].post(path + "?wait_ms=3000", headers=headers, json={})
            self.assertEqual(waited.json().get("run_status"), "waiting", waited.text)
            run_id = waited.json()["run_id"]
            resumed = clients[1].post(f"/api/v1/runs/{run_id}/resume?wait_ms=3000", headers=headers, json={"approved": True})
            self.assertEqual(resumed.json().get("status"), "completed", resumed.text)
            self.assertEqual(hosts[0].control_plane.get_run(run_id)["status"], "completed")
            for action, body, expected in (("cancel", {}, "cancelled"), ("resume", {"approved": True}, "completed")):
                action_headers = dict(headers, **{"Idempotency-Key": "replica-" + action})
                waiting = clients[0].post(path + "?wait_ms=3000", headers=action_headers, json={})
                self.assertEqual(waiting.json().get("run_status"), "waiting", waiting.text)
                waiting_id = waiting.json()["run_id"]
                response = clients[1].post(f"/runs/{waiting_id}/{action}", headers=action_headers, json=body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], expected)
                self.assertEqual(hosts[0].control_plane.get_run(waiting_id)["status"], expected)
            self.assertEqual(hosts[1].control_plane.verify_audit_integrity()["status"], "valid")
            metrics = clients[1].get("/metrics", headers=headers)
            self.assertIn('skill2workflow_runs{status="completed"} 2', metrics.text)
            check_parent_approval(self, hosts[0].control_plane, clients[0], clients[1])
            self.assertFalse(list(root.rglob("*.sqlite3")))

    def test_retention_cli_and_notification_cursors_across_replicas(self):
        import json
        import psycopg
        from contextlib import ExitStack, redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from skill2workflow.api.notifications import Subscription
        from skill2workflow.cli import main
        from skill2workflow.service import SERVICE_SCHEMA_VERSION
        from tests.test_retention import _policy_v3
        from tests.test_service import _workflow
        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            name = uuid.uuid4().hex
            first, second = [PostgresBackend(dsn, workspace=name) for _ in range(2)]
            def drop():
                with psycopg.connect(dsn) as db:
                    db.execute(f"drop schema {first.namespace} cascade")
            stack.callback(drop)
            for backend in (first, second):
                stack.callback(backend.close)
            control, replica = (LocalControlPlane(root / directory, storage=backend) for directory, backend
                                in (("first", first), ("second", second)))
            origin = "http://127.0.0.1:9876"
            sink = {"id": "results", "url": origin + "/sink", "events": ["run_completed"]}
            senders = [Subscription(host, sink, None, [origin]) for host in (control, replica)]
            workflow = _workflow()
            record = control.publish_workflow(workflow)
            run = control.run_published_workflow(record["workflow_id"], record["version"])
            with patch("skill2workflow.api.notifications.request_bytes", return_value=(204, {}, b"")) as send:
                with ThreadPoolExecutor(2) as pool:
                    self.assertCountEqual(pool.map(lambda sub: sub.deliver_one(), senders), [True, False])
                send.assert_called_once()
            self.assertFalse(Subscription(replica, sink, None, [origin]).deliver_one())
            with first.connection() as db:
                db.execute("update runs set updated_at='2000-01-01 00:00:00' where run_id=?", (run["run_id"],))
            secret = root / "dsn"
            secret.write_text(dsn)
            secret.chmod(0o600)
            config = root / "service.json"
            config.write_text(json.dumps({"schema_version": SERVICE_SCHEMA_VERSION, "service": {"host":"127.0.0.1","port":8080},
                "runtime": {"state_dir":str(root/"first"), "storage":"postgres","postgres_dsn_file":str(secret),"postgres_workspace":name},
                "auth":{"provider":"bearer_token_file","token_file":str(root/"token")},
                "credentials":{"provider":"directory","directory":str(root/"credentials")}}))
            config.chmod(0o600)
            policy = root / "policy.json"
            policy.write_text(json.dumps(_policy_v3()))
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["state", "retention-apply", "--online", "--config", str(config), str(policy)]), 0)
            self.assertEqual(json.loads(out.getvalue())["deleted_terminal_runs"], 1)
            self.assertEqual(replica.verify_audit_integrity()["status"], "valid")
            self.assertFalse(replica.list_audit_events(run_id=run["run_id"]))
            self.assertTrue(replica.list_audit_events(event_type="retention_batch_pruned"))
            self.assertEqual(senders[1].status(), "ready")
            self.assertFalse(list(root.rglob("*.sqlite3")))

    def test_cron_replace_after_failover(self):
        from tests.test_cron_replace_failover import check_replace_after_failover
        check_replace_after_failover(self, uuid.uuid4().hex)

    def test_worker_recovers_after_its_postgres_claim_session_is_terminated(self):
        import asyncio
        import psycopg
        from contextlib import ExitStack, closing
        from psycopg_pool import PoolClosed
        from skill2workflow.engine.postgres import PostgresJobQueue
        from skill2workflow.engine.worker_pool import WorkerPool
        from tests.test_service import _approval_workflow
        from tests.test_worker_pool import check_worker_continuity

        self.assertFalse(PostgresJobQueue.transient_dispatch_error(PoolClosed("pool is closed")))
        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            backend = PostgresBackend(dsn, workspace=uuid.uuid4().hex)

            def drop_schema():
                with psycopg.connect(dsn) as db:
                    db.execute(psycopg.sql.SQL("drop schema {} cascade").format(psycopg.sql.Identifier(backend.namespace)))
            stack.callback(drop_schema)
            stack.callback(backend.close)
            control = stack.enter_context(closing(LocalControlPlane(Path(tmp), storage=backend, execution_owner="service")))
            workflow = _approval_workflow()
            control.publish_workflow(workflow)
            request = {"workflow_id": workflow["workflow"]["id"], "version": "0.1.0", "idempotency_key": "before-lock"}

            async def exercise():
                pool = WorkerPool(control, workers=1)
                try:
                    job = await pool.submit_trigger(request)
                    await pool.start()
                    with psycopg.connect(dsn) as lock:
                        table = psycopg.sql.Identifier(backend.namespace, "worker_jobs")
                        lock.execute(psycopg.sql.SQL("lock table {} in exclusive mode").format(table))
                        async def kill_blocked_connection():
                            while True:
                                row = lock.execute("select pid from pg_locks where relation=to_regclass(%s) and not granted",
                                                   (backend.namespace + ".worker_jobs",)).fetchone()
                                if row:
                                    self.assertTrue(lock.execute("select pg_terminate_backend(%s)", row).fetchone()[0])
                                    break
                                await asyncio.sleep(0.01)
                        await asyncio.wait_for(kill_blocked_connection(), 5)
                    await check_worker_continuity(self, pool, request, job)
                finally:
                    await pool.close()
            asyncio.run(exercise())

    def test_cron_failover_overlap_and_dead_letters(self):
        import psycopg
        from skill2workflow.schedules import LocalScheduleRunner, RecurringScheduleDispatcher
        from tests.test_cron_schedules import _calendar
        from tests.test_service import _approval_workflow
        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        name = uuid.uuid4().hex
        with TemporaryDirectory() as tmp:
            backends = [PostgresBackend(dsn, workspace=name) for _ in range(2)]
            try:
                first, second = [RecurringScheduleDispatcher(Path(tmp)/str(i), storage=b) for i, b in enumerate(backends)]
                first.control_plane.publish_workflow(_approval_workflow())
                cron = _calendar("* * * * *", "UTC", "2026-01-01T00:00:00Z")
                cron["schedule"].update(workflow_id="workflow_service_approval", version="0.1.0", concurrency_policy="forbid")
                first.store.add(cron)
                self.assertTrue(first.try_acquire(now_epoch=1000))
                self.assertFalse(second.try_acquire(now_epoch=1001))
                one = first.dispatch_due("2026-01-01T00:00:00Z", now_epoch=1002)
                self.assertEqual(one["count"], 1, (one, first.store.list_dispatches()))
                self.assertTrue(second.try_acquire(now_epoch=1015))
                two = second.dispatch_due("2026-01-01T00:01:00Z", now_epoch=1016)
                self.assertEqual(two["skipped"], 1)
                bad = _calendar("* * * * *", "UTC", "2026-01-01T00:02:00Z")
                bad["schedule"]["id"] = "failed_schedule"
                second.store.add(bad)
                self.assertEqual(second.dispatch_due("2026-01-01T00:02:00Z", now_epoch=1017)["failures"], 1)
                runner = LocalScheduleRunner(Path(tmp)/"operator", storage=backends[0])
                newest = runner.list_dispatches_bounded(1)
                self.assertEqual((newest["summary"]["total"], len(newest["dispatches"])), (4, 1))
                page = first.store.list_dispatches_page(1, schedule_id="failed_schedule")
                self.assertEqual(page["items"][0]["status"], "failed")
                self.assertEqual(page["status_counts"]["failed"], 1)
                letter, = first.store.list_dead_letters()
                self.assertTrue(second.store.acknowledge_dead_letter(letter["dispatch_id"])["changed"])
                self.assertEqual(first.store.list_dead_letters(), [])
            finally:
                for b in backends:
                    b.close()
                with psycopg.connect(dsn) as db:
                    db.execute(f"drop schema {backends[0].namespace} cascade")
