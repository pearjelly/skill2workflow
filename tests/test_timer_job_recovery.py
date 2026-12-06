"""Recover a timer only while the durable wait it would consume is still intact."""
import os
import time
import uuid
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.engine.job_store import SQLiteJobQueue
from skill2workflow.storage import ExecutionFencedError
from tests.test_dag_runner import mixed_timer_dag
from tests.test_engine_checkpoints import chain


class TimerJobRecoveryTests(TestCase):
    def test_sqlite_timer_handoff(self):
        with TemporaryDirectory() as tmp, closing(LocalControlPlane(Path(tmp), execution_owner="first")) as control:
            with closing(SQLiteJobQueue(control.executor.store.db_path)) as queue:
                self.check_recovery(control, queue)

    @skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
    def test_postgres_timer_handoff(self):
        from tests.test_cron_replace_failover import _dispatcher
        with TemporaryDirectory() as tmp, _dispatcher(Path(tmp), uuid.uuid4().hex, cleanup=True) as owner:
            with closing(owner.control_plane.backend.job_queue()) as queue:
                self.check_recovery(owner.control_plane, queue)

    def check_recovery(self, control, queue):
        control.publish_workflow(mixed_timer_dag())
        control.publish_workflow(chain([{"id": "child", "title": "Fan", "type": "sub_workflow",
                                         "workflow_id": "fan", "version": "1"}]))
        for scenario in ("consumed", "active_child", "cancelled", "unstarted"):
            with self.subTest(scenario=scenario):
                root = control.run_published_workflow("flow", "1")
                run_id = root["run_id"]
                sequence = root["execution"]["group"]["timer"]["sequence"]
                middle = control.get_run(root["execution"]["group"]["children"][0])
                leaf_id = middle["execution"]["group"]["children"][1]
                time.sleep(max(0, root["execution"]["group"]["timer"]["due_at"] - time.time()))
                queue.admit_timers()
                epoch = time.time()
                job, = queue.claim("old", 1, 30, now=epoch)
                key = job["job_id"]
                self.assertEqual((job["run_id"], job["request"]["sequence"]), (run_id, sequence))
                self.assertTrue(queue.begin(key, "old", now=epoch))

                if scenario == "consumed":
                    # The leaf commits before the parent refreshes its hidden timer.
                    with patch("skill2workflow.engine.dag_runner.execute_group", side_effect=RuntimeError("lost")):
                        with self.assertRaisesRegex(RuntimeError, "lost"):
                            control._wake_persisted_timer(run_id, sequence)
                    control.executor.store.recover_interrupted_batch("replacement")
                    with control.executor.store._connection() as db:
                        tickets = db.execute("select status from run_executions where run_id in (?,?)",
                                             (run_id, middle["run_id"])).fetchall()
                    self.assertEqual(tickets, [("released",), ("released",)])
                    self.assertEqual(control.get_run(leaf_id)["status"], "completed")
                    self.assertEqual(control.get_run(run_id)["execution"]["group"]["timer"]["sequence"], sequence)
                elif scenario == "active_child":
                    control.executor.store.claim_execution(leaf_id, "old", "held", expected_state=control.get_run(leaf_id))
                elif scenario == "cancelled":
                    control.cancel_published_run(run_id)

                queue.recover(now=epoch + 31)
                with self.assertRaises(ExecutionFencedError):
                    queue.guard(key, "old")
                claims = queue.claim("replacement", 1, 30, now=epoch + 31)
                if scenario == "unstarted":
                    self.assertEqual([item["job_id"] for item in claims], [key])
                    self.assertTrue(queue.begin(key, "replacement", now=epoch + 31))
                    with control.executor.bind_execution_guard(partial(queue.guard, key, "old")):
                        with self.assertRaises(ExecutionFencedError):
                            control._wake_persisted_timer(run_id, sequence)
                    with control.executor.bind_execution_guard(partial(queue.guard, key, "replacement")):
                        after = control._wake_persisted_timer(run_id, sequence)
                        control.audit_continuation(after)
                    self.assertTrue(queue.finish(key, "replacement", result={"run_id": run_id, "status": after["status"]}))
                    self.assertEqual(after["events"], root["events"])
                    self.assertEqual(sum(e["type"] == "timer_elapsed" for e in control.get_run(leaf_id)["events"]), 1)
                    self.assertEqual(control.inspect_run_audit(leaf_id)["status"], "clean")
                else:
                    self.assertEqual(claims, [])
                    self.assertEqual(queue.get(key)["status"], "uncertain")
