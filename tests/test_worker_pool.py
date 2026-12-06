import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.engine.worker_pool import WorkerPool
from skill2workflow.triggers import TriggerIdempotencyError
from tests.test_service import _approval_workflow


class WorkerPoolTests(IsolatedAsyncioTestCase):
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
    claimed = first.claim("first", 3, 60)
    test.assertEqual({j["job_id"] for j in claimed}, {one["job_id"], other["job_id"]})
    test.assertEqual(replica.claim("second", 3, 60), [])
    test.assertTrue(first.begin(one["job_id"], "first"))
    test.assertEqual(replica.claim("second", 3, 60), [])
    test.assertTrue(first.finish(one["job_id"], "first", result={}))
    test.assertEqual([j["job_id"] for j in replica.claim("second", 3, 60)], [two["job_id"]])
