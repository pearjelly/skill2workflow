import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.control_plane import LocalControlPlane
from tests.support.http import BlockingConnectorPeer
from tests.test_engine_checkpoints import chain


class IOCancellation(TestCase):
    def test_real_http_wait_is_aborted_by_run_cancel_and_deadline(self):
        with TemporaryDirectory() as tmp, BlockingConnectorPeer(
            response=None, threaded=True, hold_seconds=5, reply_on_timeout=True,
        ) as peer:
            control = LocalControlPlane(Path(tmp), storage="sqlite", execution_owner="worker")
            call = {"id": "http", "title": "HTTP", "type": "tool_call", "connector": {
                "id": "http", "kind": "http", "request": {"url": peer.url(), "timeout_ms": 4000}}}
            flow = chain([call])
            with ThreadPoolExecutor(max_workers=1) as pool:
                done = pool.submit(control.executor.run, flow, assigned_run_id="run_cancelled")
                self.assertTrue(peer.entered.wait(2))
                control.executor.cancel("run_cancelled")
                cancelled = done.result(timeout=1)
                self.assertEqual(cancelled["status"], "cancelled")
                events = [event["type"] for event in cancelled["events"]]
                self.assertIn("connector_cancelled", events)
                self.assertNotIn("connector_failed", events)
                peer.entered.clear()
                # A different OS process has no local transport future to wake.
                remote = pool.submit(control.executor.run, flow, assigned_run_id="run_remote")
                self.assertTrue(peer.entered.wait(2))
                control.executor.store.request_cancellation("run_remote")
                self.assertEqual(remote.result(timeout=2)["status"], "cancelled")
            call["timeout_ms"] = 120
            began = time.monotonic()
            result = control.executor.run(flow)
            self.assertEqual(result.get("error_code"), "node_timeout")
            self.assertLess(time.monotonic() - began, 1)
