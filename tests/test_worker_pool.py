import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow import input_schema
from skill2workflow.engine.worker_pool import WorkerPool
from skill2workflow.triggers import TriggerIdempotencyError
from tests.test_service import _approval_workflow


class WorkerPoolTests(IsolatedAsyncioTestCase):
    async def test_failed_pump_drains_started_job_before_closing_its_receipt_writer(self):
        from contextlib import closing
        from threading import Event, Timer
        from skill2workflow.engine.job_store import SQLiteJobQueue

        release, entered = Event(), asyncio.Event()
        loop = asyncio.get_running_loop()
        execute = self.pool._execute

        def active(job):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise RuntimeError("admitted work did not drain")
            return execute(job)

        with patch.object(self.pool, "_execute", active):
            await self.pool.start()
            job = await self.pool.submit_trigger(self.request)
            await asyncio.wait_for(entered.wait(), 3)
            self.pool._pump.cancel()
            unblock = Timer(0.1, release.set)
            unblock.start()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await self.pool.close()
            finally:
                release.set()
                unblock.join()
        with closing(SQLiteJobQueue(self.control.executor.store.db_path)) as reopened:
            self.assertEqual(reopened.get(job["job_id"])["status"], "succeeded")

    async def test_batch_failure_finishes_other_batch_and_closes_all_worker_resources(self):
        first = OSError("audit batch failed")
        order = []

        async def fail():
            raise first

        async def pending():
            await asyncio.sleep(0)
            order.append("admissions settled")

        self.pool._audit_batch.task = asyncio.create_task(fail())
        self.pool._trigger_batch.task = asyncio.create_task(pending())
        with patch.object(self.pool.queue, "close", wraps=self.pool.queue.close) as close:
            with self.assertRaises(OSError) as error:
                await self.pool.close()
            self.assertIs(error.exception, first)
            self.assertEqual(order, ["admissions settled"])
            close.assert_called_once_with()
        for executor in (self.pool._io, self.pool._execution, self.pool._branches):
            with self.assertRaises(RuntimeError):
                executor.submit(int)

    async def test_worker_retries_a_claim_after_an_external_sqlite_writer_releases(self):
        import sqlite3
        from contextlib import closing

        queue = self.pool.queue

        def short_wait():
            with queue._connections.connection() as db:
                db.execute("pragma busy_timeout=50")

        await self.pool._db(short_wait)
        claim = queue.claim
        hit = asyncio.Event()
        loop = asyncio.get_running_loop()

        def observe_busy(*args):
            try:
                return claim(*args)
            except sqlite3.OperationalError:
                loop.call_soon_threadsafe(hit.set)
                raise

        with patch.object(queue, "claim", observe_busy):
            job = await self.pool.submit_trigger(self.request)
            await self.pool.start()
            with closing(sqlite3.connect(self.control.executor.store.db_path)) as writer:
                writer.execute("begin immediate")
                await asyncio.wait_for(hit.wait(), 10)
            await check_worker_continuity(self, self.pool, self.request, job)

    async def test_idle_claim_and_recovery_read_past_a_peer_writer(self):
        import sqlite3
        from contextlib import closing, contextmanager

        queue = self.pool.queue
        first = queue.enqueue("signal", "root", {}, None, "")
        queue.claim("owner", 1, 10, now=100)
        self.assertTrue(queue.begin(first["job_id"], "owner", now=100))
        second = queue.enqueue("resume", "root", {}, None, "")

        connect = queue._connections.connection

        @contextmanager
        def short_wait():
            with connect() as db:
                db.execute("pragma busy_timeout=50")
                yield db

        with closing(sqlite3.connect(self.control.executor.store.db_path)) as peer:
            peer.execute("begin immediate")
            peer.execute("update worker_jobs set status='succeeded' where job_id=?", (first["job_id"],))
            with patch.object(queue._connections, "connection", short_wait):
                with self.subTest(probe="claim blocked continuation"):
                    self.assertEqual(queue.claim("standby", 1, 10, now=105), [])
                with self.subTest(probe="recover live lease"):
                    queue.recover(now=105)
            peer.commit()
        claimed, = queue.claim("standby", 1, 10, now=106)
        self.assertEqual(claimed["job_id"], second["job_id"])

    async def test_worker_rechecks_eligibility_and_expiry_after_another_writer_commits(self):
        import sqlite3
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import closing
        from threading import Event, get_ident
        from tests.support.lease_races import trace_writer

        queue = self.pool.queue
        leased = queue.enqueue("resume", "alpha", {}, None, "")
        queue.claim("owner", 1, 10, now=100)
        pending = queue.enqueue("signal", "bravo", {}, None, "")
        with ThreadPoolExecutor(1) as pool, closing(sqlite3.connect(self.control.executor.store.db_path)) as peer:
            for change, operation, expected in (
                (("status='cancelled'", pending), lambda: queue.claim("racer", 1, 10, now=101), []),
                (("lease_until=150", leased), lambda: queue.recover(now=120), None),
            ):
                assignment, job = change
                peer.execute("update worker_jobs set " + assignment + " where job_id=?", (job["job_id"],))
                attempting = Event()
                with trace_writer(queue._connections, "connection", get_ident, attempting):
                    result = pool.submit(operation)
                    try:
                        self.assertTrue(attempting.wait(3))
                    finally:
                        peer.commit()
                    self.assertEqual(result.result(timeout=3), expected)
        self.assertTrue(queue.begin(leased["job_id"], "owner", now=130))
        self.assertEqual(queue.get(pending["job_id"])["status"], "cancelled")
        queue.recover(now=150)
        self.assertEqual(queue.get(leased["job_id"])["status"], "uncertain")

    async def test_worker_renews_only_claims_bound_to_live_tasks(self):
        from threading import Event

        self.pool.lease_seconds = 1
        job = await self.pool.submit_trigger(self.request)
        # A committed claim can lose its response before the pump has an execution task.
        claimed, = self.pool.queue.claim(self.pool.owner, 1, self.pool.lease_seconds)
        self.assertEqual(claimed["job_id"], job["job_id"])
        active = await self.pool.submit_trigger({**self.request, "idempotency_key": "live-task"})
        release = Event()
        execute = self.pool._execute
        attempts = []

        def hold_active(work):
            if work["job_id"] == active["job_id"]:
                attempts.append(work["job_id"])
                if not release.wait(10):
                    raise RuntimeError("live task was never released")
            return execute(work)

        with patch.object(self.pool, "_execute", hold_active):
            await self.pool.start()
            try:
                await check_worker_continuity(self, self.pool, self.request, job)
            finally:
                release.set()
            self.assertEqual((await self.pool.wait(active["job_id"], 3000))["status"], "succeeded")
            self.assertEqual(attempts, [active["job_id"]])

    async def test_successive_parallel_jobs_reuse_branch_workers_and_bind_each_jobs_actor(self):
        from threading import current_thread
        from skill2workflow.api.identity import bound_identity, current_identity
        from tests.test_dag_runner import ConcurrentEffects, dag

        observed = {}
        class Effects(ConcurrentEffects):
            def execute_connector(self, node, **options):
                observed.setdefault(current_identity()["actor_id"], set()).add(current_thread())
                return super().execute_connector(node, **options)

        self.control.executor.connector_runtime = Effects()
        self.control.publish_workflow(dag())
        await self.pool.start()
        for actor in ("alice", "bob"):
            with bound_identity(actor_id=actor):
                job = await self.pool.submit_trigger({"workflow_id": "fan", "version": "1"})
            result = await self.pool.wait(job["job_id"], 3000)
            self.assertEqual(result["result"]["run_status"], "completed")
        self.assertEqual(len(observed["alice"]), 2)
        self.assertEqual(observed["alice"], observed["bob"])
        # Both workers now run parents. Their nested groups must complete on the same bounded pool.
        parent = dag()
        parent["workflow"]["id"] = "nested"
        for node in parent["nodes"]:
            if node["type"] == "tool_call":
                del node["connector"]
                node.update(type="sub_workflow", workflow_id="fan", version="1")
        self.control.publish_workflow(parent)
        with bound_identity(actor_id="carol"):
            job = await self.pool.submit_trigger({"workflow_id": "nested", "version": "1"})
        result = await self.pool.wait(job["job_id"], 3000)
        self.assertEqual(result["result"]["run_status"], "completed")
        self.assertEqual(observed["carol"], observed["alice"])
        self.assertEqual(len(self.control.executor.connector_runtime.items), 8)
        await self.pool.close()
        self.assertFalse(any(worker.is_alive() for threads in observed.values() for worker in threads))

    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.control = LocalControlPlane(Path(self.tmp.name), storage="sqlite", execution_owner="test-service")
        self.control.publish_workflow(_approval_workflow())
        with patch("skill2workflow.engine.worker_pool.MAX_DAG_CONCURRENCY", 2):
            self.pool = WorkerPool(self.control, workers=2)
        self.addAsyncCleanup(self.pool.close)
        self.request = {"workflow_id": "workflow_service_approval", "version": "0.1.0",
                        "idempotency_key": "ticket.101", "input": {"team": "A"}}

    async def test_terminal_trigger_replay_leaves_the_dispatcher_asleep(self):
        first = await self.pool.submit_trigger(self.request)
        self.pool.queue.claim("owner", 1, 30, now=1)
        self.assertTrue(self.pool.queue.begin(first["job_id"], "owner", now=2))
        self.assertTrue(self.pool.queue.finish(first["job_id"], "owner", result={"run_id": first["run_id"]}, now=3))
        self.pool._wake.clear()
        replay = await self.pool.submit_trigger(self.request)
        self.assertEqual(replay, dict(first, status="succeeded", result={"run_id": first["run_id"]}))
        self.assertFalse(self.pool._wake.is_set())

    async def test_trigger_batch_checks_one_contract_per_scope_and_refreshes_aliases_between_batches(self):
        for version, field in (("0.1.0", "team"), ("0.2.0", "division")):
            workflow = _approval_workflow()
            workflow["workflow"].update(id="batch_inputs", version=version)
            workflow["input_schema"] = {
                "type": "object", "properties": {field: {"type": "string", "minLength": 2}},
                "required": [field], "additionalProperties": False,
            }
            self.control.publish_workflow(workflow)
        self.control.promote_workflow("batch_inputs", "0.1.0")
        read_workflow = self.control.get_workflow_with_publication_status

        def move_alias_after_read(workflow_id, version):
            document = read_workflow(workflow_id, version)
            if version == "0.1.0":
                self.control.promote_workflow("batch_inputs", "0.2.0")
            return document

        def request(version, value):
            return {"workflow_id": "batch_inputs", "version": version, "input": value}, {"actor_id": "operator"}

        with patch.object(self.control, "get_workflow_with_publication_status",
                          side_effect=move_alias_after_read), patch.object(
            input_schema, "validate_input_schema_contract", wraps=input_schema.validate_input_schema_contract,
        ) as check:
            short, team, undeclared, division = await self.pool._db(self.pool._enqueue_many, [
                request("production", {"team": "A"}),
                request("production", {"team": "AB"}),
                request("production", {"team": "AB", "undeclared": True}),
                request("0.2.0", {"division": "EU"}),
            ])
            next_batch, = await self.pool._db(
                self.pool._enqueue_many, [request("production", {"division": "AP"})],
            )
        self.assertIsInstance(short, input_schema.InputSchemaValidationError)
        self.assertEqual((short.code, short.path), ("input_string_too_short", ["input", "team"]))
        self.assertIsInstance(undeclared, input_schema.InputSchemaValidationError)
        self.assertEqual((undeclared.code, undeclared.path), ("input_unknown_property", ["input", "undeclared"]))
        claimed = await self.pool._db(self.pool.queue.claim, self.pool.owner, 8, self.pool.lease_seconds)
        self.assertEqual(
            [(job["job_id"], job["request"]["pinned_version"], job["request"]["trigger"]["input"]) for job in claimed],
            [(team["job_id"], "0.1.0", {"team": "AB"}), (division["job_id"], "0.2.0", {"division": "EU"}),
             (next_batch["job_id"], "0.2.0", {"division": "AP"})],
        )
        self.assertEqual(check.call_count, 3)

    async def test_trigger_batch_reuses_invalid_contract_without_sharing_exceptions(self):
        request = {"workflow_id": "workflow_service_approval", "version": "0.1.0", "input": {"team": "AB"}}
        with patch.object(self.control, "get_workflow_with_publication_status", side_effect=[
            ({"input_schema": {"type": "string"}}, "published"), ({}, "published"),
        ]) as read, patch.object(
            input_schema, "validate_input_schema_contract", wraps=input_schema.validate_input_schema_contract,
        ) as check:
            first, second = await self.pool._db(self.pool._enqueue_many, [(request, {}), (request, {})])
            accepted, = await self.pool._db(self.pool._enqueue_many, [(request, {})])
        for error in (first, second):
            self.assertIsInstance(error, input_schema.InputSchemaValidationError)
            self.assertEqual((error.code, error.path, str(error)), (
                "input_schema_root_invalid", ["input_schema", "type"], "published workflow input_schema is invalid",
            ))
        self.assertIsNot(first, second)
        self.assertIsNot(first.path, second.path)
        self.assertEqual(accepted["status"], "queued")
        self.assertEqual(read.call_count, 2)
        check.assert_called_once_with({"type": "string"})

    async def test_submit_replay_wait_and_resume_use_original_run_and_gate(self):
        a, b = await asyncio.gather(self.pool.submit_trigger(self.request), self.pool.submit_trigger(self.request))
        self.assertEqual(a, b)
        self.assertEqual(a["status"], "queued")
        self.assertNotIn("input", a)
        with self.assertRaises(TriggerIdempotencyError):
            await self.pool.submit_trigger({**self.request, "input": {"team": "B"}})
        await self.pool.start()
        done = await self.pool.wait(a["job_id"], 3000)
        self.assertEqual(done["result"]["run_status"], "waiting")
        self.assertEqual(done["result"]["run_id"], a["run_id"])
        resume = await self.pool.submit_resume(a["run_id"], True)
        resumed = await self.pool.wait(resume["job_id"], 3000)
        self.assertEqual(resumed["result"], {"run_id": a["run_id"], "status": "completed", "approved": True})

    async def test_committed_queue_cancellation_wakes_only_its_receipt_waiters(self):
        import sqlite3

        first = await self.pool.submit_trigger(self.request)
        other = await self.pool.submit_trigger({**self.request, "idempotency_key": "other-wait"})
        initial_reads = asyncio.Event()
        reads = []
        get = self.pool.get

        async def observe(key):
            result = await get(key)
            reads.append(key)
            if len(reads) == 3:
                initial_reads.set()
            return result

        with patch.object(self.pool, "get", observe):
            jobs = [asyncio.create_task(self.pool.wait(key, 30000))
                    for key in (first["job_id"], first["job_id"], other["job_id"])]
            try:
                await asyncio.wait_for(initial_reads.wait(), 3)
                self.assertFalse(await self.pool.cancel_queued("missing"))
                with self.pool.queue._write() as db:
                    db.execute("create table reject_commit(id text references worker_jobs(job_id) "
                               "deferrable initially deferred)")
                    db.execute("create trigger reject_cancel after update of status on worker_jobs "
                               "begin insert into reject_commit values('missing'); end")
                with self.assertRaises(sqlite3.IntegrityError):
                    await self.pool.cancel_queued(first["run_id"])
                self.assertEqual((await get(first["job_id"]))["status"], "queued")
                self.assertFalse(any(job.done() for job in jobs))
                with self.pool.queue._write() as db:
                    db.execute("drop trigger reject_cancel")
                self.assertTrue(await self.pool.cancel_queued(first["run_id"]))
                completed, _ = await asyncio.wait(jobs, timeout=3, return_when=asyncio.FIRST_COMPLETED)
                self.assertTrue(completed)
                reports = await asyncio.wait_for(asyncio.gather(*jobs[:2]), 2)
                self.assertEqual(reports, [dict(first, status="cancelled")] * 2)
                self.assertFalse(jobs[2].done())
                self.assertEqual(reads.count(other["job_id"]), 1)
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
        self.assertFalse(self.pool._waiters)

    async def test_split_recovery_holds_run_evidence_across_the_workers_lease_guard(self):
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker

        root = Path(self.tmp.name) / "split"
        write_state_layout_marker(root, layout=SPLIT_STATE_LAYOUT_VERSION)
        with patch("skill2workflow._sqlite_access._needs_mode_isolation", return_value=True):
            control = LocalControlPlane(root, storage="sqlite", execution_owner="original")
            pool = WorkerPool(control, workers=1)
            try:
                await check_recovered_trigger(self, control, pool)
            finally:
                await pool.close()
                control.close()

    async def test_recovered_trigger_replays_only_its_bound_receipt_without_changing_audit(self):
        await check_recovered_trigger(self, self.control, self.pool)

    async def test_queued_job_reopens_or_cancels_before_starting_work(self):
        job = await self.pool.submit_trigger(self.request)
        await self.pool.close()
        self.pool = WorkerPool(self.control, workers=1)
        self.addAsyncCleanup(self.pool.close)
        self.assertTrue(await self.pool.cancel_queued(job["run_id"]))
        await self.pool.start()
        self.assertEqual((await self.pool.get(job["job_id"]))["status"], "cancelled")
        self.assertEqual(self.control.list_runs(), [])

    async def test_votes_for_same_run_claim_in_order_across_workers(self):
        check_concurrent_votes(self, self.pool.queue, self.pool.queue)

    async def test_expired_claim_is_fenced_and_unknown_side_effect_never_replayed(self):
        job = await self.pool.submit_trigger(self.request)
        store = self.pool.queue
        claimed, = store.claim("old-worker", 1, 10, now=100)
        self.assertTrue(store.begin(claimed["job_id"], "old-worker", now=101))
        store.recover(now=111)
        self.assertEqual(store.claim("replacement", 1, 10, now=111), [])
        self.assertEqual((await self.pool.get(job["job_id"]))["status"], "uncertain")
        self.assertFalse(store.finish(job["job_id"], "old-worker", result={}, now=112))

    async def test_background_timer_keeps_the_original_approval_or_signal_across_reopen(self):
        from tests.test_dag_runner import mixed_timer_dag
        from skill2workflow.engine.signals import current_approval

        pending = []
        for signal in (False, True):
            flow = mixed_timer_dag(signal=signal, repeat_timer=True)
            flow["workflow"]["id"] = "mixed_signal" if signal else "mixed_gate"
            self.control.publish_workflow(flow)
            root = self.control.run_published_workflow(flow["workflow"]["id"], "1")
            timer = root["execution"]["group"]["children"][1]
            visible = (root["execution"]["wait"] if signal else
                       current_approval(self.control.executor.store, root["run_id"]).gate)
            self.assertIsNotNone(visible)
            pending.append((signal, root["run_id"], timer, visible))

        await self.pool.close()
        self.control.close()
        self.control = LocalControlPlane(Path(self.tmp.name), storage="sqlite", execution_owner="replacement")
        self.addCleanup(self.control.close)
        pool = WorkerPool(self.control, workers=2, lease_seconds=3)
        self.addAsyncCleanup(pool.close)
        await pool.start()

        for signal, root, timer, visible in pending:
            with self.subTest(wait="signal" if signal else "approval"):
                for _ in range(100):
                    if self.control.get_run(timer)["status"] == "completed":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(self.control.get_run(timer)["status"], "completed")
                self.assertEqual(self.control.get_run(root)["status"], "waiting")
                if signal:
                    self.assertEqual(self.control.get_run(root)["execution"]["wait"], visible)
                    job = await pool.submit_signal(root, "reviewed", {"checked": True}, visible["sequence"])
                else:
                    self.assertEqual(current_approval(self.control.executor.store, root).gate, visible)
                    job = await pool.submit_resume(root, True, visible.expected_waiting_sequence,
                                                   form={"memo": "original gate"}, actor_id="alice")
                result = await pool.wait(job["job_id"], 3000)
                self.assertEqual(result["status"], "succeeded", result)
                self.assertEqual(self.control.get_run(root)["status"], "completed")
                child = self.control.get_run(timer)
                self.assertEqual(sum(event["type"] == "timer_elapsed" for event in child["events"]), 2)

    async def test_older_nested_wait_backfills_the_timer_without_reissuing_the_gate(self):
        from contextlib import closing
        from skill2workflow.engine.signals import current_approval
        from tests.test_dag_runner import mixed_timer_dag
        from tests.test_engine_checkpoints import chain

        root = Path(self.tmp.name) / "older"
        with patch("skill2workflow.storage.repair_group_timers", create=True), \
                patch("skill2workflow.engine.dag_runner.refresh_group_timer"):
            with closing(LocalControlPlane(root, storage="sqlite", execution_owner="old")) as old:
                old.publish_workflow(mixed_timer_dag())
                old.publish_workflow(chain([{"id": "child", "title": "Child", "type": "sub_workflow",
                                             "workflow_id": "fan", "version": "1"}]))
                parent = old.run_published_workflow("flow", "1")
                run_id = parent["run_id"]
                nested = old.get_run(parent["execution"]["group"]["children"][0])
                timer_id = nested["execution"]["group"]["children"][1]
                gate = current_approval(old.executor.store, run_id).gate
                with old.executor.store._connection() as db:
                    self.assertIsNone(db.execute("select 1 from run_timers").fetchone())
        with closing(LocalControlPlane(root, storage="sqlite", execution_owner="new")) as control:
            pool = WorkerPool(control, workers=2, lease_seconds=3)
            await pool.start()
            try:
                for _ in range(100):
                    if control.get_run(timer_id)["status"] == "completed":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(control.get_run(timer_id)["status"], "completed")
                self.assertEqual(control.get_run(run_id)["events"], parent["events"])
                self.assertEqual(current_approval(control.executor.store, run_id).gate, gate)
                job = await pool.submit_resume(run_id, True, gate.expected_waiting_sequence,
                                               form={"memo": "same saved approval"}, actor_id="alice")
                self.assertEqual((await pool.wait(job["job_id"], 3000))["status"], "succeeded")
                self.assertEqual(control.get_run(run_id)["status"], "completed")
                self.assertEqual(control.inspect_run_audit(summary_only=True)["status"], "clean")
            finally:
                await pool.close()

    async def test_signal_and_persisted_timer_run_through_queue_after_restart(self):
        from tests.test_engine_checkpoints import chain
        from skill2workflow.api.identity import bound_identity
        flow = chain([{"id": "s", "title": "S", "type": "wait_signal", "signal": "go"},
                      {"id": "t", "title": "T", "type": "timer", "delay_ms": 20}])
        self.control.publish_workflow(flow)
        with bound_identity(actor_id="alice", tenant_id="west", trace_id="trace"):
            trigger = await self.pool.submit_trigger({"workflow_id": "flow", "version": "1"})
        await self.pool.start()
        await self.pool.wait(trigger["job_id"], 3000)
        state = self.control.get_run(trigger["run_id"])
        self.assertEqual(state["execution"]["identity"]["actor_id"], "alice")
        signal = await self.pool.submit_signal(state["run_id"], "go", {"ok": True}, state["execution"]["wait"]["sequence"])
        self.assertEqual((await self.pool.wait(signal["job_id"], 3000))["result"]["status"], "waiting")
        await self.pool.close()
        self.pool = WorkerPool(self.control, workers=1)
        self.addAsyncCleanup(self.pool.close)
        await self.pool.start()
        for _ in range(100):
            if self.control.get_run(state["run_id"])["status"] == "completed":
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.control.get_run(state["run_id"])["status"], "completed")


async def check_recovered_trigger(test, control, pool):
    import json
    from skill2workflow.storage import MAX_SQLITE_TRIGGER_RESPONSE_BYTES
    from tests.test_service import _workflow

    control.publish_workflow(_workflow())
    request = {"workflow_id": "workflow_service", "version": "0.1.0", "idempotency_key": "recover-original"}
    ticket = await pool.submit_trigger(request)
    queue, key = pool.queue, ticket["job_id"]
    old, = queue.claim("lost-worker", 1, 10, now=100)
    test.assertTrue(queue.begin(key, "lost-worker", now=101))
    receipt = control.trigger_workflow(old["request"]["trigger"], assigned_run_id=ticket["run_id"])
    audit = control.list_audit_events(run_id=ticket["run_id"])
    # The run, binding and receipt committed, but the worker never acknowledged the queue.
    queue.recover(now=111)
    recovered, = queue.claim(pool.owner, 1, 60)
    test.assertTrue(queue.begin(key, pool.owner))
    test.assertTrue(recovered["request"]["_checkpoint_recovery"])
    with patch("skill2workflow.storage._read_checkpoint", side_effect=AssertionError("completed receipt loaded full run state")):
        test.assertEqual(pool._execute(recovered), receipt)
    with test.subTest(case="original audit"):
        test.assertEqual(control.list_audit_events(run_id=ticket["run_id"]), audit)
    variants = {
        "wrong run": json.dumps({**receipt, "run_id": "run_other"}),
        "wrong version": json.dumps({**receipt, "workflow_version": "other"}),
        "extra field": json.dumps({**receipt, "private_field": "private-value"}),
        "duplicate key": json.dumps(receipt)[:-1] + ', "run_id":"other"}',
        "oversize": " " * MAX_SQLITE_TRIGGER_RESPONSE_BYTES + json.dumps(receipt),
    }
    for name, raw in variants.items():
        with test.subTest(case=name):
            with control.store._connection() as db:
                db.execute("update trigger_idempotency set response_json=? where idempotency_key=?", (raw, request["idempotency_key"]))
            with test.assertRaises(ValueError):
                pool._execute(recovered)
            with control.store._connection() as db:
                test.assertEqual(db.execute("select response_json from trigger_idempotency where idempotency_key=?",
                                            (request["idempotency_key"],)).fetchone(), (raw,))
            test.assertEqual(control.list_audit_events(run_id=ticket["run_id"]), audit)

    with control.store._connection() as db:
        db.execute("update trigger_idempotency set status='unresolved', response_json='' where idempotency_key=?",
                   (request["idempotency_key"],))
    with test.subTest(case="settled checkpoint and unresolved receipt"):
        test.assertEqual(pool._execute(recovered), receipt)
        test.assertEqual(control.lookup_trigger_receipt(request), receipt)
        test.assertEqual(control.list_audit_events(run_id=ticket["run_id"]), audit)

    with control.store._connection() as db:
        db.execute("delete from audit_events where run_id=? and event_type='run_completed'", (ticket["run_id"],))
        db.execute("update trigger_idempotency set status='pending',response_json='' where idempotency_key=?", (request["idempotency_key"],))
    missing = control.list_audit_events(run_id=ticket["run_id"])
    with patch.object(pool.control.store, "complete_trigger_idempotency", side_effect=OSError("commit interrupted")), test.assertRaises(OSError):
        pool._execute(recovered)
    test.assertEqual(control.list_audit_events(run_id=ticket["run_id"]), missing)
    test.assertEqual(pool._execute(recovered), receipt)
    test.assertEqual(control.verify_audit_integrity()["status"], "valid")
    test.assertEqual(len(control.list_audit_events(run_id=ticket["run_id"])), len(audit))

    with control.executor.store._connection() as db:
        db.execute("delete from trigger_run_bindings where run_id=?", (ticket["run_id"],))
    with test.assertRaisesRegex(ValueError, "original run binding"):
        pool._execute(recovered)


def check_concurrent_votes(test, first, replica):
    one, two, other = [first.enqueue("resume", run, {}, "vote-" + actor, actor)
                       for run, actor in (("run_gate", "alice"), ("run_gate", "bob"), ("run_other", "carl"))]
    timer = first.enqueue("timer", "run_gate", {"sequence": -1}, "branch-timer", "branch-timer")
    claimed = first.claim("first", 4, 60)
    test.assertEqual({j["job_id"] for j in claimed}, {one["job_id"], other["job_id"]})
    test.assertEqual(replica.claim("second", 3, 60), [])
    test.assertTrue(first.begin(one["job_id"], "first"))
    recovery = replica.enqueue("checkpoint", "run_gate", {}, "checkpoint-recovery", "checkpoint-recovery")
    recovered, = replica.claim("second", 3, 60)
    test.assertEqual(recovered["job_id"], recovery["job_id"])
    test.assertEqual(replica.claim("second", 3, 60), [])
    test.assertTrue(first.finish(one["job_id"], "first", result={}))
    test.assertEqual([j["job_id"] for j in replica.claim("second", 3, 60)], [two["job_id"]])
    test.assertTrue(replica.begin(two["job_id"], "second"))
    test.assertTrue(replica.finish(two["job_id"], "second", result={}))
    test.assertEqual([j["job_id"] for j in first.claim("first", 3, 60)], [timer["job_id"]])


async def check_worker_continuity(case, pool, request, admitted):
    report = await pool.wait(admitted["job_id"], 3000)
    case.assertEqual(report["status"], "succeeded", report)
    case.assertEqual(pool.control.get_run(admitted["run_id"])["status"], "waiting")
    replay = await pool.submit_trigger(request)
    case.assertEqual(replay["job_id"], admitted["job_id"])
    next_job = await pool.submit_trigger({**request, "idempotency_key": "after-lock"})
    case.assertEqual((await pool.wait(next_job["job_id"], 3000))["status"], "succeeded")
    case.assertEqual(pool.control.verify_audit_integrity()["status"], "valid")
