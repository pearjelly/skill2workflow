import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.backup import create_state_backup, restore_state_backup
from skill2workflow.control_plane import LocalControlPlane
from skill2workflow.schedules import RecurringScheduleDispatcher, RecurringScheduleStore
from skill2workflow.service_client import (
    ServiceActionError, fetch_recurring_schedule_update_receipt, put_recurring_schedule_update,
)
from tests.test_approval_review import _invoke
from tests.test_http_json_admission import _runtime
from tests.test_recurring_schedules import _recurring_definition
from tests.test_schedule_trigger_key_admission import _seed_legacy_prefix
from tests.test_service import AUTH_TOKEN, _get_json, _patch_json, _post_json, _put_json, _service_config


SCHEDULE = "schedule_hourly_report"
FIELDS = {"starts_at": "2099-08-11T00:00:00Z", "enabled": False}


def _operation(number):
    return "schedop_" + f"{number:032x}"


def _definition(value):
    return _recurring_definition(extra_schedule=FIELDS, input_value={"private": value})


def _guard(report):
    return {"expected_next_run_at": report["next_run_at"], "expected_revision": report["revision"]}


class RecurringScheduleUpdateReceiptTests(TestCase):
    def test_patch_repair_and_state_actions_share_receipts_after_confirmation_fails(self):
        for mode in ("patch", "repair", "enable", "disable"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                config = _service_config(Path(tmp))
                store = RecurringScheduleStore(config.state_dir)
                store.add(_recurring_definition(extra_schedule={**FIELDS, "enabled": mode == "disable"},
                                                input_value={"private": "retained"}))
                if mode == "repair":
                    _seed_legacy_prefix(store)
                before = store.get_edit_state(SCHEDULE)
                original = store.get(SCHEDULE)
                operation = _operation(1)
                args = ["--expected-next-run-at", before["next_run_at"], "--expected-revision", before["revision"],
                        "--operation-id", operation]
                if mode in {"patch", "repair"}:
                    edit = {"interval_seconds": 120} if mode == "patch" else {"repair_key_prefix": "fixed-prefix"}
                    edit_file = Path(tmp) / "patch.json"
                    edit_file.write_text(json.dumps(edit), encoding="utf-8")
                    command = ["service-recurring-schedule-patch", SCHEDULE, str(edit_file)]
                    audit_method = "record_recurring_schedule_patched"
                else:
                    command = [f"service-schedule-{mode}", SCHEDULE]
                    audit_method = "record_recurring_schedule_change"
                with _runtime(config) as (host, port):
                    origin = f"http://{host}:{port}"
                    with patch.object(LocalControlPlane, audit_method, side_effect=OSError):
                        code, out, error = _invoke(command + args + ["--service-url", origin,
                            "--auth-token-file", str(config.auth_token_file)])
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("outcome unconfirmed", error)
                    after = store.get_edit_state(SCHEDULE)
                    self.assertNotEqual(before["revision"], after["revision"])
                    self.assertEqual(before["next_run_at"], after["next_run_at"])
                    definition = store.get(SCHEDULE)
                    self.assertEqual(definition["trigger"]["input"], original["trigger"]["input"])
                    if mode == "patch":
                        self.assertEqual(definition["schedule"]["interval_seconds"], 120)
                    elif mode == "repair":
                        self.assertEqual(definition["trigger"]["idempotency_key_prefix"], "fixed-prefix")
                    else:
                        self.assertEqual(definition["schedule"]["enabled"], mode == "enable")
                    path = f"{origin}/api/v1/recurring-schedules/{SCHEDULE}"
                    # An operation is unique across methods, not merely within one route.
                    self.assertEqual(_put_json(path, {
                        "schedule": _definition("must-not-be-applied"), "operation_id": operation, **_guard(after),
                    }, token=AUTH_TOKEN)[0], 409)
                    receipt_path = f"{origin}/api/v1/recurring-schedule-update-receipts/{operation}"
                    status, receipt = _get_json(receipt_path, token=AUTH_TOKEN)
                    self.assertEqual(status, 200)
                    self.assertEqual((receipt["previous_revision"], receipt["revision"]),
                                     (before["revision"], after["revision"]))
                    self.assertIs(receipt["changed"], True)
                    self.assertNotIn("fixed-prefix", json.dumps(receipt))
                    self.assertNotIn("private", json.dumps(receipt))
                    self.assertEqual(store.get(SCHEDULE), definition)

    def test_patch_and_state_receipts_require_both_guards_and_record_successful_noops(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            with _runtime(config) as (host, port):
                path = f"http://{host}:{port}/api/v1/recurring-schedules/{SCHEDULE}"
                self.assertEqual(_post_json(path + "/enable", {
                    "expected_revision": before["revision"], "operation_id": _operation(1),
                }, token=AUTH_TOKEN)[0], 400)
                self.assertEqual(_patch_json(path, {
                    "schedule": {"interval_seconds": 120}, "expected_next_run_at": before["next_run_at"],
                    "operation_id": _operation(2),
                }, token=AUTH_TOKEN)[0], 400)
                self.assertIsNone(store.get_update_receipt(_operation(1)))
                self.assertIsNone(store.get_update_receipt(_operation(2)))
                self.assertEqual(_patch_json(path, {
                    "schedule": {"interval_seconds": 60}, "operation_id": _operation(3), **_guard(before),
                }, token=AUTH_TOKEN)[0], 200)
                self.assertEqual(_post_json(path + "/disable", {
                    "operation_id": _operation(4), **_guard(before),
                }, token=AUTH_TOKEN)[0], 200)
                self.assertEqual(_patch_json(path, {
                    "repair_key_prefix": store.get(SCHEDULE)["trigger"]["idempotency_key_prefix"],
                    "operation_id": _operation(5), **_guard(before),
                }, token=AUTH_TOKEN)[0], 200)
                for number in (3, 4, 5):
                    receipt = store.get_update_receipt(_operation(number))
                    self.assertIs(receipt["changed"], False)
                    self.assertEqual((receipt["previous_revision"], receipt["revision"]),
                                     (before["revision"], before["revision"]))
                self.assertEqual(store.get_edit_state(SCHEDULE), before)

    def test_concurrent_noops_with_same_operation_id_record_one_outcome_across_methods(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            body = {"operation_id": _operation(1), **_guard(before)}
            barrier = threading.Barrier(2)

            def request(send, path, payload):
                barrier.wait(timeout=4)
                return send(path, payload, token=AUTH_TOKEN)

            with _runtime(config) as (host, port), ThreadPoolExecutor(max_workers=2) as pool:
                path = f"http://{host}:{port}/api/v1/recurring-schedules/{SCHEDULE}"
                patch_request = pool.submit(request, _patch_json, path, {**body, "schedule": {"interval_seconds": 60}})
                disable_request = pool.submit(request, _post_json, path + "/disable", body)
                results = dict(future.result(timeout=5) for future in (patch_request, disable_request))
                self.assertEqual(set(results), {200, 409})
                self.assertIs(results[200]["changed"], False)
                self.assertEqual(results[409], {"error": "recurring schedule update operation already recorded"})
                self.assertEqual(store.get_edit_state(SCHEDULE), before)
                receipt = store.get_update_receipt(_operation(1))
                self.assertIs(receipt["changed"], False)
                self.assertEqual(receipt["revision"], before["revision"])

    def test_guarded_update_without_receipt_can_commit_and_return_unavailable(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            replacement = _definition("private-replacement")
            with _runtime(config) as (host, port):
                path = f"http://{host}:{port}/api/v1/recurring-schedules/{SCHEDULE}"
                with patch.object(LocalControlPlane, "record_recurring_schedule_definition_updated", side_effect=OSError):
                    self.assertEqual(_put_json(path, {"schedule": replacement, **_guard(before)}, token=AUTH_TOKEN)[0], 503)
                after = _get_json(path, token=AUTH_TOKEN)[1]
                self.assertNotEqual(after["revision"], before["revision"])
                self.assertEqual({**after, "revision": before["revision"]}, before)
                self.assertEqual(_put_json(path, {"schedule": replacement, **_guard(before)}, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(store.get(SCHEDULE)["trigger"]["input"], replacement["trigger"]["input"])

    def test_lookup_proves_private_update_after_audit_failure_and_later_edit(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            operation = _operation(1)
            replacement = _definition("private-replacement")
            update_file = Path(tmp) / "updated-definition.json"
            update_file.write_text(json.dumps(replacement), encoding="utf-8")
            with _runtime(config) as (host, port):
                origin = f"http://{host}:{port}"
                schedule_path = f"{origin}/api/v1/recurring-schedules/{SCHEDULE}"
                receipt_path = f"{origin}/api/v1/recurring-schedule-update-receipts/{operation}"
                self.assertEqual(_get_json(receipt_path, token=AUTH_TOKEN)[0], 404)
                with patch.object(LocalControlPlane, "record_recurring_schedule_definition_updated", side_effect=OSError):
                    code, out, error = _invoke(["service-recurring-schedule-update", SCHEDULE, str(update_file),
                        "--expected-next-run-at", before["next_run_at"], "--expected-revision", before["revision"],
                        "--operation-id", operation, "--service-url", origin,
                        "--auth-token-file", str(config.auth_token_file)])
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("outcome unconfirmed", error)
                    self.assertIn("service-recurring-schedule-update-receipt", error)
                committed = store.get_edit_state(SCHEDULE)
                self.assertNotEqual(committed["revision"], before["revision"])
                self.assertEqual(store.get(SCHEDULE)["trigger"]["input"], replacement["trigger"]["input"])
                next_definition = _definition("private-later")
                self.assertEqual(_put_json(schedule_path, {
                    "schedule": next_definition, **_guard(committed),
                }, token=AUTH_TOKEN)[0], 200)
                current = store.get_edit_state(SCHEDULE)
                self.assertEqual(_put_json(schedule_path, {
                    "schedule": replacement, "operation_id": operation, **_guard(current),
                }, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(store.get(SCHEDULE)["trigger"]["input"], next_definition["trigger"]["input"])
                self.assertTrue(store.delete_with_result(SCHEDULE, **_guard(current)))
                self.assertEqual(_get_json(schedule_path, token=AUTH_TOKEN)[0], 404)
                self.assertEqual(_get_json(receipt_path, token="wrong")[0], 401)
                self.assertEqual(_get_json(receipt_path + "?unexpected=1", token=AUTH_TOKEN)[0], 400)
                audit = LocalControlPlane(config.state_dir, storage="sqlite").list_audit_events()
                code, out, error = _invoke(["service-recurring-schedule-update-receipt", operation,
                    "--service-url", origin, "--auth-token-file", str(config.auth_token_file)])
                self.assertEqual((code, error), (0, ""))
                receipt = json.loads(out)
                self.assertEqual(set(receipt), {"schema_version", "operation_id", "schedule_id", "previous_revision",
                                                "revision", "changed", "committed_at"})
                self.assertEqual(receipt["operation_id"], operation)
                self.assertEqual(receipt["schedule_id"], SCHEDULE)
                self.assertEqual(receipt["previous_revision"], before["revision"])
                self.assertEqual(receipt["revision"], committed["revision"])
                self.assertIs(receipt["changed"], True)
                self.assertNotIn("private", out)
                self.assertEqual(LocalControlPlane(config.state_dir, storage="sqlite").list_audit_events(), audit)

    def test_malformed_or_stale_write_never_creates_receipt(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            with _runtime(config) as (host, port):
                origin = f"http://{host}:{port}"
                schedule_path = f"{origin}/api/v1/recurring-schedules/{SCHEDULE}"
                receipt_path = f"{origin}/api/v1/recurring-schedule-update-receipts/{_operation(1)}"
                body = {"schedule": _definition("private-replacement"), **_guard(before)}
                for operation in (None, "private-invalid", 123):
                    with self.subTest(operation=operation):
                        self.assertEqual(_put_json(schedule_path, {
                            **body, "operation_id": operation,
                        }, token=AUTH_TOKEN)[0], 400)
                self.assertEqual(_put_json(schedule_path, {
                    "schedule": body["schedule"], "expected_next_run_at": before["next_run_at"],
                    "operation_id": _operation(1),
                }, token=AUTH_TOKEN)[0], 400)
                self.assertEqual(_put_json(schedule_path, {
                    **body, "expected_revision": "schedrev_" + "0" * 32, "operation_id": _operation(1),
                }, token=AUTH_TOKEN)[0], 409)
                self.assertEqual(_get_json(receipt_path, token=AUTH_TOKEN)[0], 404)
                self.assertEqual(store.get_edit_state(SCHEDULE), before)

    def test_standby_reads_receipt_without_owning_or_releasing_the_lease(self):
        with TemporaryDirectory() as tmp:
            config = _service_config(Path(tmp))
            store = RecurringScheduleStore(config.state_dir)
            store.add(_definition("private-original"))
            before = store.get_edit_state(SCHEDULE)
            operation = _operation(1)
            store.update_with_result(SCHEDULE, _definition("private-replacement"),
                                     operation_id=operation, **_guard(before))
            owner = RecurringScheduleDispatcher(config.state_dir, owner_id="active", lease_seconds=30)
            self.assertTrue(owner.try_acquire(now_epoch=time.time()))
            try:
                with _runtime(config) as (host, port):
                    origin = f"http://{host}:{port}"
                    self.assertEqual(_get_json(origin + "/readyz")[0], 503)
                    path = f"{origin}/api/v1/recurring-schedule-update-receipts/{operation}"
                    with patch.object(RecurringScheduleStore, "get", side_effect=AssertionError("definition")):
                        self.assertEqual(_get_json(path, token=AUTH_TOKEN), (200, store.get_update_receipt(operation)))
                self.assertTrue(owner.has_lease(now_epoch=time.time()))
            finally:
                owner.release()

    def test_client_never_replays_unconfirmed_writes_and_rejects_mismatched_receipts(self):
        url, token = "https://service.example", Path("/unused")
        operation = _operation(1)
        guard = {"expected_next_run_at": "2099-08-11T00:00:00+00:00", "expected_revision": "schedrev_" + "a" * 32}
        for status in (0, 200, 408, 503):
            with self.subTest(status=status), patch("skill2workflow.service_client._request_json",
                    side_effect=ServiceActionError("private-error", status_code=status)) as request:
                with self.assertRaisesRegex(ServiceActionError, "outcome unconfirmed") as caught:
                    put_recurring_schedule_update(url, token, SCHEDULE, _definition("private"), operation_id=operation, **guard)
                self.assertNotIn("private", str(caught.exception))
                request.assert_called_once()
                self.assertEqual(json.loads(request.call_args.kwargs["body"])["operation_id"], operation)
        with patch("skill2workflow.service_client._get_json", return_value={
            "schema_version": "skill2workflow-recurring-schedule-update-receipt-0.1.0",
            "operation_id": _operation(2), "schedule_id": SCHEDULE, "committed_at": guard["expected_next_run_at"],
            "previous_revision": guard["expected_revision"], "revision": guard["expected_revision"], "changed": False,
        }) as get:
            with self.assertRaises(ServiceActionError):
                fetch_recurring_schedule_update_receipt(url, token, operation)
            self.assertTrue(get.call_args.kwargs["reject_duplicate_keys"])
            self.assertEqual(get.call_args.kwargs["max_response_bytes"], 4096)

    def test_receipt_failure_rolls_back_and_committed_noops_are_bounded_and_backed_up(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, backup, restored = (root / name for name in ("state", "backup", "restored"))
            LocalControlPlane(state, storage="sqlite")
            store = RecurringScheduleStore(state)
            initial = _definition("private-original")
            store.add(initial)
            before = store.get_edit_state(SCHEDULE)
            with patch("skill2workflow.schedules._record_recurring_schedule_update_receipt", side_effect=OSError):
                with self.assertRaises(OSError):
                    store.update_with_result(SCHEDULE, _definition("private-new"),
                                             operation_id=_operation(1), **_guard(before))
            self.assertEqual(store.get_edit_state(SCHEDULE), before)
            self.assertIsNone(store.get_update_receipt(_operation(1)))
            with patch("skill2workflow.schedules.MAX_RECURRING_SCHEDULE_UPDATE_RECEIPTS", 2):
                for number in range(1, 4):
                    self.assertFalse(store.update_with_result(SCHEDULE, initial,
                                                            operation_id=_operation(number), **_guard(before))[1])
            self.assertIsNone(store.get_update_receipt(_operation(1)))
            latest = store.get_update_receipt(_operation(3))
            self.assertIs(latest["changed"], False)
            self.assertEqual(latest["previous_revision"], latest["revision"])
            self.assertEqual(latest["revision"], before["revision"])
            self.assertEqual(store.get_edit_state(SCHEDULE), before)
            create_state_backup(state, backup)
            restore_state_backup(backup, restored)
            self.assertEqual(RecurringScheduleStore(restored).get_update_receipt(_operation(3)), latest)
