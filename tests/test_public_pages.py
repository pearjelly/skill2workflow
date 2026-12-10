"""Check public continuation receipts against tied persisted ordering keys."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from skill2workflow.client import WorkflowClient
from skill2workflow.domain.resources import AUDIT_EVENTS, DISPATCH_PAGE, RUN_PAGE
from tests.support.runtime import serving
from tests.test_service import _service_config, _workflow


def seed_pages(runtime):
    stamp = "2026-01-02T03:04:05Z"
    control = runtime.control_plane
    store = runtime.scheduler.dispatcher.store
    for suffix in ("b", "a", "c"):
        run_id = "run_" + suffix
        control.executor.run(_workflow(), {"private": "page-canary"}, assigned_run_id=run_id)
        control.store.append_audit({"type": "page_sample", "run_id": run_id, "timestamp": stamp, "error": "page-canary"})
        dispatch = {"dispatch_id": "dispatch_" + suffix, "schedule_id": "schedule_" + suffix,
                    "scheduled_for": stamp, "status": "completed", "owner_id": "page-canary"}
        with store._connection() as db:
            db.execute("update runs set updated_at=? where run_id=?", (stamp, run_id))
            db.execute("insert into schedule_dispatches(dispatch_id,schedule_id,scheduled_for,status,owner_id,claim_expires_at,record_json) "
                       "values (?, ?, ?, ?, ?, ?, ?)",
                       (dispatch["dispatch_id"], dispatch["schedule_id"], stamp, "completed", "page-canary", 0, json.dumps(dispatch)))


class PublicPageTests(TestCase):
    def test_equal_timestamps_use_their_own_cursor_and_terminal_receipt(self):
        with TemporaryDirectory() as tmp, serving(_service_config(Path(tmp))) as runtime:
            seed_pages(runtime)
            sdk = WorkflowClient("http://127.0.0.1:" + str(runtime.server_address[1]), runtime.config.auth_token_file)
            cases = ((RUN_PAGE, {}, "runs", "run_id", ["run_b", "run_c", "run_a"], None, "has_more"),
                     (DISPATCH_PAGE, {}, "dispatches", "dispatch_id", ["dispatch_b", "dispatch_c", "dispatch_a"], "", "has_more"),
                     (AUDIT_EVENTS, {"event_type": "page_sample"}, "events", "run_id", ["run_a", "run_c", "run_b"], "", "truncated"))
            for resource, query, rows, key, expected, terminal, continuation in cases:
                with self.subTest(resource=resource.operation):
                    first = sdk.read(resource, max_items=2, **query)
                    last = sdk.read(resource, max_items=2, cursor=first.window.next_cursor, **query)
                    self.assertEqual([getattr(row, key) for page in (first, last) for row in getattr(page, rows)], expected)
                    self.assertEqual([first.window.total, last.window.total], [3, 3])
                    self.assertTrue(getattr(first.window, continuation))
                    self.assertFalse(getattr(last.window, continuation))
                    self.assertEqual(last.window.next_cursor, terminal)
                    self.assertNotIn("page-canary", first.model_dump_json() + last.model_dump_json())
