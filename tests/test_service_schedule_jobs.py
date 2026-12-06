"""Unattended Cron work is durable and independent of the scheduler's wake loop."""
import os
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from skill2workflow.service import RuntimeService
from tests.support.http import BlockingConnectorPeer
from tests.support.runtime import asgi_client, poll_until, serving
from tests.test_cron_schedules import _calendar
from tests.test_service import AUTH_TOKEN, _approval_workflow, _credential_workflow, _service_config


def add_daily(dispatcher, name, peer, *, starts_at=None, policy="allow"):
    workflow = _credential_workflow(peer.url("/effect"))
    workflow["workflow"]["id"] = name
    node = workflow["nodes"][1]["connector"]
    node.pop("credentials")
    node["request"]["timeout_ms"] = 8000
    dispatcher.control_plane.publish_workflow(workflow)
    starts_at = starts_at or (datetime.now(timezone.utc) - timedelta(days=1))
    definition = _calendar("0 0 * * *", "UTC", starts_at.isoformat())
    definition["schedule"].update(id=name, workflow_id=name, version=workflow["workflow"]["version"], concurrency_policy=policy)
    return dispatcher.store.add(definition)


def service_config(root, storage, stack, *peers):
    config = _service_config(root, http_allowed_origins=[peer.url() for peer in peers])
    if storage == "split":
        from skill2workflow.state_layout import SPLIT_STATE_LAYOUT_VERSION, write_state_layout_marker
        write_state_layout_marker(config.state_dir, layout=SPLIT_STATE_LAYOUT_VERSION)
    if storage == "postgres":
        import psycopg
        from psycopg import sql
        from uuid import uuid4
        from skill2workflow.persistence.postgres import _namespace

        dsn = os.environ["HALFBEAK_TEST_POSTGRES_DSN"]
        secret = root / "dsn"
        secret.write_text(dsn)
        secret.chmod(0o600)
        config = replace(config, storage=storage, postgres_workspace=uuid4().hex, postgres_dsn_file=secret)
        def remove_workspace():
            with psycopg.connect(dsn) as db:
                db.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(_namespace(config.postgres_workspace))))
        stack.callback(remove_workspace)
    return config


class ServiceScheduleJobTests(TestCase):
    def test_two_due_calendar_occurrences_enter_real_connectors_before_either_returns(self):
        self.check_concurrent_schedules("sqlite")

    def test_legacy_split_workspace_runs_simultaneous_jobs(self):
        self.check_concurrent_schedules("split")

    @skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
    def test_postgres_workers_execute_independent_cron_jobs(self):
        self.check_concurrent_schedules("postgres")

    def check_concurrent_schedules(self, storage):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            first, second = [stack.enter_context(BlockingConnectorPeer()) for _ in range(2)]
            config = service_config(Path(tmp), storage, stack, first, second)
            service = RuntimeService(config)
            dispatcher = service.scheduler.dispatcher
            for name, peer in (("cron_first", first), ("cron_second", second)):
                add_daily(dispatcher, name, peer)
            with serving(service):
                try:
                    self.assertTrue(first.entered.wait(3))
                    self.assertTrue(second.entered.wait(3), "an independent occurrence was blocked by the first connector")
                    self.assertGreaterEqual(service.telemetry.inflight_scheduler_dispatches(), 2)
                    records = dispatcher.store.list_dispatches()
                    self.assertEqual([r["status"] for r in records], ["claimed", "claimed"])
                finally:
                    first.release.set()
                    second.release.set()
                records = poll_until(dispatcher.store.list_dispatches,
                                     lambda rows: all(r["status"] == "completed" for r in rows), timeout=3)
                self.assertEqual([r["status"] for r in records], ["completed", "completed"])
                self.assertEqual(len({r["run_id"] for r in records}), 2)
                self.assertEqual(len({r["trigger_id"] for r in records}), 2)
            self.assertEqual(first.requests, ["/effect"])
            self.assertEqual(second.requests, ["/effect"])

    def test_a_single_slot_serves_an_http_job_between_queued_occurrences(self):
        with TemporaryDirectory() as tmp, BlockingConnectorPeer() as first, BlockingConnectorPeer() as second:
            config = replace(_service_config(Path(tmp), http_allowed_origins=[first.url(), second.url()]),
                             worker_concurrency=1)
            service = RuntimeService(config)
            dispatcher = service.scheduler.dispatcher
            dispatcher.control_plane.publish_workflow(_approval_workflow())
            for key, peer in (("cron_first", first), ("cron_second", second)):
                add_daily(dispatcher, key, peer)
            with asgi_client(service, ready=True) as client:
                try:
                    self.assertTrue(first.entered.wait(3))
                    auth = {"Authorization": f"Bearer {AUTH_TOKEN}"}
                    reply = client.post("/api/v1/triggers/workflow_service_approval/0.1.0?wait_ms=0", json={}, headers=auth)
                    self.assertEqual(reply.status_code, 202)
                    location = reply.headers["Location"]
                    self.assertEqual(client.get(location, headers=auth).json()["status"], "queued")
                    first.release.set()
                    self.assertTrue(second.entered.wait(3))
                    done = client.get(location, headers=auth).json()
                    self.assertEqual((done["status"], done["result"]["run_status"]), ("succeeded", "waiting"))
                finally:
                    first.release.set()
                    second.release.set()

    def test_two_queued_dates_on_the_same_schedule_respect_execution_order_for_restrictive_policies(self):
        for policy in ("allow", "forbid", "replace"):
            with self.subTest(policy=policy), TemporaryDirectory() as tmp, BlockingConnectorPeer(threaded=True) as peer:
                config = _service_config(Path(tmp), http_allowed_origins=[peer.url()])
                with serving(config) as service:
                    scheduler = service.scheduler
                    dispatcher = scheduler.dispatcher
                    day = datetime(2099, 1, 1, tzinfo=timezone.utc)
                    add_daily(dispatcher, "daily", peer, starts_at=day, policy=policy)
                    for due in (day, day + timedelta(days=1)):
                        dispatcher.enqueue_due(due.isoformat(), max_items=1, claim_guard=lambda: None)
                    scheduler._notify_workers()
                    try:
                        self.assertTrue(peer.entered.wait(3))
                        if policy == "allow":
                            self.assertEqual(poll_until(lambda: len(peer.requests), lambda n: n == 2, timeout=3), 2)
                        else:
                            with dispatcher.store._connection() as db:
                                self.assertEqual(db.execute(
                                    "select started from schedule_jobs join schedule_dispatches using(dispatch_id) "
                                    "order by scheduled_for"
                                ).fetchall(), [(1,), (0,)])
                    finally:
                        peer.release.set()
                    statuses = poll_until(lambda dispatcher=dispatcher: [r["status"] for r in dispatcher.store.list_dispatches()],
                                          lambda rows: "claimed" not in rows, timeout=3)
                    self.assertEqual(statuses, ["completed", "completed"])
                    self.assertEqual(peer.requests, ["/effect", "/effect"])

    def test_queued_occurrences_keep_allow_forbid_replace_and_missed_slot_semantics(self):
        with TemporaryDirectory() as tmp, serving(_service_config(Path(tmp))) as service:
            scheduler = service.scheduler
            dispatcher = scheduler.dispatcher
            dispatcher.control_plane.publish_workflow(_approval_workflow())
            for policy in ("allow", "forbid", "replace"):
                definition = _calendar("* * * * *", "UTC", "2099-01-01T00:00:00Z")
                definition["schedule"].update(id=policy, concurrency_policy=policy, workflow_id="workflow_service_approval",
                                              version="0.1.0")
                dispatcher.store.add(definition)

            def tick(now):
                dispatcher.enqueue_due(now, max_items=100, claim_guard=lambda: None)
                scheduler._notify_workers()
                records = poll_until(dispatcher.store.list_dispatches, lambda rows: all(r["status"] != "claimed" for r in rows),
                                     timeout=4)
                return {r["schedule_id"]: r for r in records if r["scheduled_for"] == now}

            first = tick("2099-01-01T00:00:00+00:00")
            self.assertEqual([r["status"] for r in first.values()], ["completed"] * 3)
            missed = _calendar("* * * * *", "UTC", "2099-01-01T00:00:00Z", "skip")
            missed["schedule"]["id"] = "missed"
            dispatcher.store.add(missed)
            second = tick("2099-01-01T00:01:00+00:00")
            self.assertEqual({k: r["status"] for k, r in second.items()},
                             {"allow": "completed", "forbid": "skipped", "replace": "completed", "missed": "skipped"})
            self.assertEqual(second["missed"]["coalesced_occurrences"], 2)
            self.assertEqual(second["forbid"]["error_type"], "ScheduleOverlap")
            for key in first:
                prior = dispatcher.control_plane.get_run(first[key]["run_id"])
                self.assertEqual(prior["status"], "cancelled" if key == "replace" else "waiting")

    def test_enqueue_rolls_back_the_claim_and_cursor_together_then_checks_the_original_request(self):
        import sqlite3
        from contextlib import closing

        with TemporaryDirectory() as tmp, BlockingConnectorPeer() as peer:
            config = _service_config(Path(tmp), http_allowed_origins=[peer.url()])
            service = RuntimeService(config, _bind_listener=False)
            with closing(service.scheduler.dispatcher.control_plane), closing(service.scheduler.dispatcher.store._connections):
                dispatcher = service.scheduler.dispatcher
                saved = add_daily(dispatcher, "cron_guard", peer)
                store = dispatcher.store
                now = datetime.now(timezone.utc).isoformat()
                self.assertTrue(dispatcher.try_acquire())
                with store._connection() as db:
                    db.execute("create trigger reject_enqueue before insert on schedule_jobs begin "
                               "select raise(abort,'injected admission failure'); end")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "injected admission failure"):
                    dispatcher.enqueue_due(now, max_items=1, claim_guard=lambda: None)
                self.assertEqual(store.get("cron_guard"), saved)
                self.assertEqual(store.list_dispatches(), [])
                with store._connection() as db:
                    self.assertEqual(db.execute("select count(*) from dispatch_trigger_bindings").fetchone()[0], 0)
                    db.execute("drop trigger reject_enqueue")
                self.assertTrue(dispatcher.enqueue_due(now, max_items=1, claim_guard=lambda: None))
                original = store.get("cron_guard")
                definition = _calendar("0 0 * * *", "UTC", saved["schedule"]["starts_at"])
                definition["schedule"].update(id="cron_guard", workflow_id="cron_guard", version="0.1.0", enabled=True)
                definition["trigger"]["input"] = {"edited": True}
                store.update_with_result("cron_guard", definition, expected_next_run_at=original["schedule"]["next_run_at"])
                dispatcher.release()
                with serving(config):
                    records = poll_until(store.list_dispatches, lambda rows: rows[0]["status"] == "uncertain", timeout=3)
                self.assertEqual((records[0]["status"], records[0]["error_type"]), ("uncertain", "DispatchRequestChanged"))
                self.assertFalse(peer.requests)

    def test_restart_runs_only_the_queued_occurrence_and_fences_the_inflight_effect(self):
        self.check_crash_handoff("sqlite")

    @skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
    def test_postgres_new_scheduler_resumes_only_the_never_started_job(self):
        self.check_crash_handoff("postgres")

    @skipUnless(os.environ.get("HALFBEAK_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL database")
    def test_listening_postgres_standby_takes_over_an_existing_queued_job(self):
        self.check_crash_handoff("postgres", standing=True)

    def test_running_standby_wakes_after_takeover_with_no_new_due_schedule(self):
        self.check_crash_handoff("sqlite", standing=True)

    def check_crash_handoff(self, storage, *, standing=False):
        import multiprocessing

        with TemporaryDirectory() as tmp, ExitStack() as stack:
            first, second = [stack.enter_context(BlockingConnectorPeer()) for _ in range(2)]
            config = replace(service_config(Path(tmp), storage, stack, first, second), worker_concurrency=1)
            old = RuntimeService(config, _bind_listener=False)
            stack.callback(old.close_storage)
            store = old.scheduler.dispatcher.store
            for name, peer in (("cron_first", first), ("cron_second", second)):
                add_daily(old.scheduler.dispatcher, name, peer)
            child = multiprocessing.get_context("spawn").Process(target=_serve, args=(config,))
            child.start()
            successor = None
            try:
                self.assertTrue(first.entered.wait(6))
                with store._connection() as db:
                    jobs = db.execute("select schedule_id, started from schedule_jobs join schedule_dispatches "
                                      "using(dispatch_id) order by schedule_id").fetchall()
                self.assertEqual(jobs, [("cron_first", 1), ("cron_second", 0)])
                if standing:
                    from threading import Event
                    from unittest.mock import patch
                    successor = RuntimeService(config)
                    idle = Event()
                    take = successor.scheduler.take_jobs
                    def initial_probe(limit):
                        jobs = take(limit)
                        if not jobs and not successor.scheduler._recovery_complete.is_set():
                            idle.set()
                        return jobs
                    stack.enter_context(patch.object(successor.scheduler, "take_jobs", side_effect=initial_probe))
                    stack.enter_context(serving(successor))
                    self.assertTrue(idle.wait(3), "standby never observed the live leader")

            finally:
                child.kill()
                child.join(5)
                first.release.set()
                self.assertFalse(child.is_alive())
            with store._connection() as db:
                # Simulate elapsed wall time after the process died, without sleeping through its lease.
                db.execute("update scheduler_leases set expires_at=0")
            if successor is None:
                successor = stack.enter_context(serving(config))
            try:
                self.assertTrue(second.entered.wait(3))
            finally:
                second.release.set()
            records = poll_until(store.list_dispatches, lambda rows: all(r["status"] != "claimed" for r in rows),
                                 timeout=3)
            records = {r["schedule_id"]: r for r in records}
            self.assertEqual(records["cron_first"]["status"], "uncertain")
            self.assertEqual(records["cron_second"]["status"], "completed")
            self.assertEqual(records["cron_second"]["owner_id"], successor.scheduler.dispatcher.owner_id)
            self.assertNotEqual(records["cron_first"]["owner_id"], records["cron_second"]["owner_id"])
            self.assertEqual(successor.control_plane.get_run(records["cron_second"]["run_id"])["status"], "completed")
            self.assertEqual(first.requests, ["/effect"])
            self.assertEqual(second.requests, ["/effect"])


def _serve(config):
    RuntimeService(config).serve()
