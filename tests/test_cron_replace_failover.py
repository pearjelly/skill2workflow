import multiprocessing
import os
import threading
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.skill2workflow_testing.service import recovery_workflow
from skill2workflow.connectors import ConnectorRuntime
from skill2workflow.persistence.postgres import PostgresBackend
from skill2workflow.schedules import RecurringScheduleDispatcher
from tests.test_cron_schedules import _calendar


@contextmanager
def _dispatcher(root, workspace, *, connector=None, cleanup=False):
    with ExitStack() as stack:
        storage = "sqlite"
        if workspace is not None:
            import psycopg

            dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
            storage = PostgresBackend(dsn, workspace=workspace)
            if cleanup:
                def drop_schema():
                    with psycopg.connect(dsn) as db:
                        db.execute(psycopg.sql.SQL("drop schema {} cascade").format(psycopg.sql.Identifier(storage.namespace)))
                stack.callback(drop_schema)
            stack.callback(storage.close)
        owner = RecurringScheduleDispatcher(root, storage=storage, connector_runtime=connector)
        stack.callback(owner.control_plane.close)
        if workspace is None:
            stack.callback(owner.store._connections.close)
        yield owner


def _replace_on_new_owner(root, workspace, run_ids):
    with _dispatcher(root, workspace) as owner:
        if not owner.try_acquire(now_epoch=1015):
            raise AssertionError("successor failed to acquire the expired lease")
        result = owner.dispatch_due("2026-01-01T00:02:00Z", now_epoch=1016)
        return result, [owner.control_plane.executor.store.cancellation_requested(run_id) for run_id in run_ids]


class CronReplaceFailoverTests(unittest.TestCase):
    def test_sqlite_replace_after_failover(self):
        check_replace_after_failover(self, None)


def check_replace_after_failover(case, workspace):
    started = threading.Semaphore(0)
    release = threading.Event()

    class HeldConnector(ConnectorRuntime):
        def execute_connector(self, *args, **kwargs):
            started.release()
            if not release.wait(20):
                raise AssertionError("test did not release connector")
            return {"status": "completed", "output": {}}

    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory()))
        owner = stack.enter_context(_dispatcher(root, workspace, connector=HeldConnector(), cleanup=True))
        flow = recovery_workflow("workflow_recurring", "Replace running work", [
            {"id": "gate", "type": "human_gate", "title": "Approve"},
            {"id": "call", "type": "tool_call", "title": "Call", "connector": {"id": "http", "kind": "http",
              "request": {"url": "https://example.invalid/held"}}},
        ], version="1.0.0")
        owner.control_plane.publish_workflow(flow)
        definition = _calendar("* * * * *", "UTC", "2026-01-01T00:00:00Z")
        schedule = owner.store.add(definition)["schedule"]
        case.assertTrue(owner.try_acquire(now_epoch=1000))
        run_ids = []
        for minute in (0, 1):
            tick = owner.dispatch_due(f"2026-01-01T00:0{minute}:00Z", now_epoch=1001 + minute)
            run_ids.append(tick["runs"][0]["run_id"])
        owner.store.patch_with_result(schedule["id"], {"concurrency_policy": "replace"},
                                     expected_next_run_at="2026-01-01T00:02:00+00:00")
        workers = stack.enter_context(ThreadPoolExecutor(2))
        stack.callback(release.set)
        runs = [workers.submit(owner.control_plane.resume_published_run, run_id) for run_id in run_ids]
        for _ in runs:
            case.assertTrue(started.acquire(timeout=5), "worker did not reach its connector")
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as process:
            tick, requested = process.submit(_replace_on_new_owner, root, workspace, run_ids).result(timeout=15)
        case.assertEqual((tick["count"], tick["skipped"]), (0, 1))
        case.assertEqual(requested, [True, True])
        release.set()
        case.assertEqual([worker.result()["status"] for worker in runs], ["cancelled", "cancelled"])
        case.assertTrue(owner.try_acquire(now_epoch=1030))
        next_tick = owner.dispatch_due("2026-01-01T00:03:00Z", now_epoch=1031)
        case.assertEqual(next_tick["count"], 1)
        case.assertEqual(owner.control_plane.get_run(next_tick["runs"][0]["run_id"])["status"], "waiting")
        case.assertEqual(owner.control_plane.verify_audit_integrity()["status"], "valid")
