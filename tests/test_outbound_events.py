import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.api.notifications import Subscription
from skill2workflow.control_plane import LocalControlPlane


class NotificationTests(TestCase):
    def test_delivery_cursor_is_durable_and_payload_is_value_free(self):
        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            sink = {"id": "ops", "url": "http://127.0.0.1:9876/events", "events": ["run_completed"]}
            subscription = Subscription(control, sink, None, ["http://127.0.0.1:9876"])
            control.store.append_audit({"type": "run_completed", "run_id": "run_test",
                                        "input": {"record": "private-canary"}})
            with patch("skill2workflow.api.notifications.request_bytes", return_value=(204, {}, b"")) as send:
                self.assertTrue(subscription.deliver_one())
                body = json.loads(send.call_args.args[3])
                self.assertEqual(body["type"], "run_completed")
                self.assertNotIn("private-canary", str(send.call_args))
                self.assertIn("Idempotency-Key", send.call_args.args[2])
                resumed = Subscription(control, sink, None, ["http://127.0.0.1:9876"])
                self.assertFalse(resumed.deliver_one())
                send.assert_called_once()
            control.store.append_audit({"type": "run_completed", "run_id": "run_next"})
            with patch("skill2workflow.api.notifications.request_bytes", side_effect=TimeoutError) as send:
                self.assertTrue(resumed.deliver_one())
                self.assertFalse(resumed.deliver_one())
                send.assert_called_once()
                self.assertEqual(resumed.status(), "uncertain")

    def test_idle_subscription_only_reads_and_racing_publishers_send_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        with TemporaryDirectory() as tmp:
            control = LocalControlPlane(Path(tmp), storage="sqlite")
            target = {"id": "sink", "url": "http://localhost/events", "events": ["run_waiting"]}
            sinks = [Subscription(control, target, None, ["http://localhost"]) for _ in range(2)]
            from contextlib import contextmanager
            connect, sql = control.store._connection, []

            @contextmanager
            def traced():
                with connect() as connection:
                    connection.set_trace_callback(sql.append)
                    try:
                        yield connection
                    finally:
                        connection.set_trace_callback(None)

            with patch.object(control.store, "_connection", traced):
                self.assertFalse(sinks[0].deliver_one())
            self.assertTrue(any("SELECT" in entry.upper() for entry in sql))
            self.assertFalse(any("BEGIN IMMEDIATE" in entry.upper() for entry in sql), sql)
            control.store.append_audit({"type": "run_waiting", "run_id": "run_waiting"})
            barrier = Barrier(2)

            def deliver(sink):
                barrier.wait(timeout=3)
                return sink.deliver_one()

            with patch("skill2workflow.api.notifications.request_bytes", return_value=(204, {}, b"")) as send:
                with ThreadPoolExecutor(2) as pool:
                    self.assertCountEqual(pool.map(deliver, sinks), [True, False])
                send.assert_called_once()
