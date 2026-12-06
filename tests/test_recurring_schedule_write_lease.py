import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow import service
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from tests.test_recurring_schedules import _recurring_definition
from tests.test_schedule_trigger_key_admission import _seed_legacy_prefix
from tests.test_service import AUTH_TOKEN, _delete_json, _get_json, _patch_json, _post_json, _put_json, _service_config


SCHEDULE_ID = "schedule_hourly_report"
STARTS_AT = "2099-08-11T00:00:00Z"


@contextmanager
def _running(config):
    ready = threading.Event()
    runtime = service.RuntimeService(config)
    thread = threading.Thread(target=runtime.serve,
                              kwargs={"ready_callback": lambda _: ready.set()}, daemon=True)
    thread.start()
    try:
        if not ready.wait(4):
            raise AssertionError("runtime did not start")
        yield runtime
    finally:
        runtime.begin_shutdown()
        thread.join(4)
        if thread.is_alive():
            raise AssertionError("runtime did not stop")


class RecurringScheduleWriteLeaseTests(TestCase):
    def test_heartbeat_blocked_on_acquire_yields_to_replica_after_dispatch_failure(self):
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=1) as pool:
            loop = service.ServiceScheduleLoop(Path(tmp))
            replacement = RecurringScheduleDispatcher(Path(tmp), owner_id="replacement-owner", lease_seconds=10)
            entered, proceed = threading.Event(), threading.Event()
            acquire = loop.dispatcher.try_acquire

            def blocked_acquire():
                entered.set()
                if not proceed.wait(3):
                    raise AssertionError("acquisition was not released")
                return acquire()

            with patch.object(loop.dispatcher, "try_acquire", side_effect=blocked_acquire), \
                    patch.object(loop, "_recover_after_acquire") as recover:
                pending = pool.submit(loop._try_recover_scheduler)
                try:
                    self.assertTrue(entered.wait(3))
                    loop._record_failure(service.sqlite3.OperationalError("disk I/O error"))
                finally:
                    proceed.set()
                pending.result(timeout=3)
                self.assertTrue(replacement.try_acquire())
                recover.assert_not_called()
                self.assertFalse(loop.is_ready())
                replacement.release()

    def test_lost_lease_after_readiness_refuses_every_remote_schedule_write(self):
        operations = {
            "create": (_post_json, "", {"schedule": _recurring_definition(extra_schedule={
                "id": "new-schedule", "enabled": False, "starts_at": STARTS_AT})}),
            "update": (_put_json, "/" + SCHEDULE_ID, {"schedule": _recurring_definition(
                interval_seconds=120, extra_schedule={"enabled": False, "starts_at": STARTS_AT})}),
            "patch": (_patch_json, "/" + SCHEDULE_ID, {"schedule": {"interval_seconds": 120}}),
            "repair": (_patch_json, "/" + SCHEDULE_ID, {"repair_key_prefix": "repair"}),
            "enable": (_post_json, "/" + SCHEDULE_ID + "/enable", {}),
            "delete": (_delete_json, "/" + SCHEDULE_ID, {"confirm": True}),
            "review": (_post_json, "", {}),
        }
        for name, (request, suffix, body) in operations.items():
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                store = RecurringScheduleStore(config.state_dir)
                store.add(_recurring_definition(extra_schedule={"enabled": False, "starts_at": STARTS_AT}))
                if name == "repair":
                    _seed_legacy_prefix(store)
                if name == "review":
                    store.add(_recurring_definition(extra_schedule={"id": "historical"}))
                    historical = RecurringScheduleDispatcher(config.state_dir, owner_id="historical", lease_seconds=5)
                    self.assertTrue(historical.try_acquire(now_epoch=1000))
                    historical.claim_due("2026-08-11T00:00:00Z", now_epoch=1001)
                    self.assertTrue(historical.try_acquire(now_epoch=1007))
                    self.assertEqual(historical.recover_stale_claims(now_epoch=1007), 1)
                    historical.release()
                    store.set_enabled("historical", False)
                    record, = store.list_dispatches()
                    suffix = "/api/v1/recurring-schedule-dispatches/" + record["dispatch_id"] + "/review"
                    body = {"expected_completed_at": record["completed_at"], "outcome": "effect_not_observed"}
                before = store.get_edit_state(SCHEDULE_ID)
                body = dict(body)
                if name in {"update", "patch", "repair", "delete"}:
                    body.update(expected_next_run_at=before["next_run_at"], expected_revision=before["revision"])
                replacement = RecurringScheduleDispatcher(config.state_dir, owner_id="replacement")
                entered, resume = threading.Event(), threading.Event()
                read_body = service.read_request_body

                def wait_for_takeover(handler, entered=entered, read_body=read_body, resume=resume):
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("body barrier was not released")
                    return read_body(handler)

                with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as executor, \
                        patch.object(service, "read_request_body", side_effect=wait_for_takeover):
                    address = "http://{}:{}".format(*runtime.server_address)
                    origin = address + "/api/v1/recurring-schedules"
                    submitted = executor.submit(request, (address if name == "review" else origin) + suffix,
                                                body, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3), "old request did not pass its readiness check")
                        now = time.time() + runtime.scheduler.dispatcher.lease_seconds + 1
                        self.assertTrue(replacement.try_acquire(now_epoch=now))
                        self.assertTrue(replacement.has_lease(now_epoch=time.time()))
                    finally:
                        resume.set()
                    self.assertEqual(submitted.result(timeout=5), (503, {"error": "service is not ready"}))
                    self.assertEqual(_get_json(origin + "/" + SCHEDULE_ID, token=AUTH_TOKEN), (200, before))
                    self.assertIsNone(store.get_edit_state("new-schedule"))
                    if name == "review":
                        self.assertEqual(store.list_dispatches(), [record])
                    audit = runtime.control_plane.list_audit_events()
                    self.assertFalse(any(event["type"].startswith("recurring_schedule_") for event in audit))
                self.assertTrue(replacement.has_lease(now_epoch=time.time()))
                replacement.release()

    def test_write_checks_lease_after_waiting_for_the_sqlite_writer(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_recurring_definition(extra_schedule={"enabled": False, "starts_at": STARTS_AT}))
            before = store.get_edit_state(SCHEDULE_ID)
            operation_id = "schedop_" + "a" * 32
            body = {"schedule": {"interval_seconds": 120}, "expected_next_run_at": before["next_run_at"],
                    "expected_revision": before["revision"], "operation_id": operation_id}
            entered, resume, attempted = threading.Event(), threading.Event(), threading.Event()
            read_body = service.read_request_body
            request_thread = None

            def pause(handler):
                nonlocal request_thread
                request_thread = threading.get_ident()
                entered.set()
                if not resume.wait(4):
                    raise AssertionError("body barrier was not released")
                return read_body(handler)

            with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as executor:
                original_connection = runtime.scheduler.dispatcher.store._connection

                @contextmanager
                def traced_connection():
                    with original_connection() as connection:
                        if threading.get_ident() == request_thread:
                            connection.set_trace_callback(
                                lambda statement: attempted.set() if statement.lower() == "begin immediate" else None
                            )
                        yield connection

                address = "http://{}:{}/api/v1/recurring-schedules/".format(*runtime.server_address) + SCHEDULE_ID
                with patch.object(service, "read_request_body", side_effect=pause), \
                        patch.object(runtime.scheduler.dispatcher.store, "_connection", side_effect=traced_connection):
                    submitted = executor.submit(_patch_json, address, body, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        with store._connection() as connection:
                            connection.execute("begin immediate")
                            connection.execute("update scheduler_leases set owner_id = ?, expires_at = ?",
                                               ("takeover", time.time() + 30))
                            resume.set()
                            self.assertTrue(attempted.wait(3), "write did not reach the locked transaction")
                            self.assertFalse(submitted.done())
                    finally:
                        resume.set()
                    self.assertEqual(submitted.result(timeout=5), (503, {"error": "service is not ready"}))
                    self.assertEqual(store.get_edit_state(SCHEDULE_ID), before)
                    self.assertIsNone(store.get_update_receipt(operation_id))

    def test_write_requires_the_original_recovered_lease_but_can_finish_a_graceful_drain(self):
        for mode in ("expired", "recovered", "drain"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                store = RecurringScheduleStore(config.state_dir)
                store.add(_recurring_definition(extra_schedule={"enabled": False, "starts_at": STARTS_AT}))
                before = store.get_edit_state(SCHEDULE_ID)
                body = {"schedule": {"interval_seconds": 120}, "expected_next_run_at": before["next_run_at"],
                        "expected_revision": before["revision"]}
                entered, resume = threading.Event(), threading.Event()
                read_body = service.read_request_body

                def pause(handler, entered=entered, read_body=read_body, resume=resume):
                    entered.set()
                    if not resume.wait(4):
                        raise AssertionError("body barrier was not released")
                    return read_body(handler)

                with _running(config) as runtime, ThreadPoolExecutor(max_workers=1) as executor, \
                        patch.object(service, "read_request_body", side_effect=pause):
                    address = "http://{}:{}/api/v1/recurring-schedules/".format(*runtime.server_address) + SCHEDULE_ID
                    submitted = executor.submit(_patch_json, address, body, token=AUTH_TOKEN)
                    try:
                        self.assertTrue(entered.wait(3))
                        if mode == "expired":
                            with store._connection() as connection:
                                connection.execute("update scheduler_leases set expires_at = ?", (time.time() - 1,))
                        elif mode == "recovered":
                            dispatcher = runtime.scheduler.dispatcher
                            dispatcher.release()
                            now = time.time()
                            self.assertTrue(dispatcher.try_acquire(now_epoch=now))
                            runtime.scheduler._recover_after_acquire()
                            runtime.scheduler._mark_recovery_complete()
                        else:
                            runtime.begin_shutdown()
                    finally:
                        resume.set()
                    status, response = submitted.result(timeout=5)
                    if mode == "drain":
                        self.assertEqual((status, response["changed"]), (200, True))
                        self.assertEqual(store.get_edit_state(SCHEDULE_ID)["interval_seconds"], 120)
                    else:
                        self.assertEqual((status, response), (503, {"error": "service is not ready"}))
                        self.assertEqual(store.get_edit_state(SCHEDULE_ID), before)
                        if mode == "recovered":
                            self.assertEqual(_patch_json(address, body, token=AUTH_TOKEN)[0], 200)
