"""Deterministic local schedule helpers for published workflow triggers."""

from __future__ import annotations

import copy
import errno
import heapq
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ._sqlite_access import sqlite_connection
from .control_plane import LocalControlPlane
from .state_layout import ensure_current_state_layout
from .triggers import (
    MAX_IDEMPOTENCY_KEY_BYTES, normalize_trigger_input, trigger_request_fingerprint,
    valid_trigger_idempotency_key,
)


SCHEDULE_SCHEMA_VERSION = "skill2workflow-schedule-0.1.0"
RECURRING_SCHEDULE_SCHEMA_VERSION = "skill2workflow-schedule-0.2.0"
LOCAL_SCHEDULE_LIST_SCHEMA_VERSION = "skill2workflow-local-schedule-list-0.1.0"
LOCAL_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION = "skill2workflow-local-schedule-dispatch-list-0.1.0"
RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION = "skill2workflow-recurring-dispatch-run-review-0.1.0"
RECURRING_SCHEDULE_EDIT_STATE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-edit-state-0.1.0"
MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES = 16 * 1024
RECURRING_SCHEDULE_UPDATE_RECEIPT_SCHEMA_VERSION = "skill2workflow-recurring-schedule-update-receipt-0.1.0"
MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES = 4096
MAX_RECURRING_SCHEDULE_UPDATE_RECEIPTS = 1024
_RECURRING_REVISION = re.compile(r"schedrev_[0-9a-f]{32}")
_RECURRING_UPDATE_OPERATION = re.compile(r"schedop_[0-9a-f]{32}")
MAX_LOCAL_SCHEDULE_LIST_ITEMS = 1000
MAX_LOCAL_SCHEDULE_DISPATCH_LIST_ITEMS = 1000
MAX_SCHEDULE_RUN_DUE_ITEMS = 100
# The recurring formatter emits whole-second UTC with a +00:00 offset.
MAX_RECURRING_KEY_PREFIX_BYTES = MAX_IDEMPOTENCY_KEY_BYTES - len(":2000-01-01T00:00:00+00:00")
# An uncertain dispatch is never replayed automatically.  These fixed labels
# let an operator persist what they learned while keeping the scheduler state
# explicitly uncertain and requiring any follow-up action to remain manual.
DISPATCH_REVIEW_OUTCOMES = frozenset(
    {"effect_confirmed", "effect_not_observed", "no_conclusion"}
)
MAX_DISPATCH_REVIEW_OUTCOME_BYTES = 32
MAX_DISPATCH_REVIEW_TIMESTAMP_BYTES = 64
# One-shot files are local state, but every operator/read path still needs a
# finite parser boundary.  The trigger input itself is capped at 1 MiB; this
# larger envelope leaves room for the schedule metadata and canonical JSON
# while keeping malformed files from becoming an unbounded allocation.
MAX_SCHEDULE_FILE_BYTES = 2 * 1024 * 1024

Schedule = Dict[str, object]
ScheduleRunResult = Dict[str, object]


class SchedulerLeaseError(ValueError):
    """Raised when a lease-owned scheduler operation cannot be admitted."""


class ScheduleTriggerKeyError(ValueError):
    """A schedule write would leave an unusable trigger idempotency key."""


class ScheduleKeyRepairConflict(ValueError):
    """A repair would replace an already usable key prefix."""


class ScheduleRevisionConflict(ValueError):
    """The observed recurring configuration has changed."""


class ScheduleUpdateOperationConflict(ValueError):
    """The update operation identifier already has a durable receipt."""


class LocalScheduleStore:
    """Persist local schedule definitions as inspectable JSON documents."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.schedules_dir = self.state_dir / "schedules"
        self.schedules_dir.mkdir(parents=True, exist_ok=True)

    def save(self, definition: object) -> Schedule:
        schedule = normalize_schedule_definition(definition)
        schedule_id = str(schedule["schedule"]["id"])
        path = self._schedule_path(schedule_id)
        serialized = json.dumps(schedule, ensure_ascii=False, indent=2)
        if len(serialized.encode("utf-8")) > MAX_SCHEDULE_FILE_BYTES:
            raise ValueError(
                f"schedule file exceeds {MAX_SCHEDULE_FILE_BYTES} bytes"
            )
        _write_schedule_document(path, serialized)
        return schedule

    def get_schedule(self, schedule_id: str) -> Schedule:
        path = self._schedule_path(schedule_id)
        if not path.exists():
            raise ValueError(f"schedule not found: {schedule_id}")
        return normalize_schedule_definition(
            _read_schedule_document(path), persisted=True,
        )

    def list_schedules(self) -> List[Schedule]:
        schedules = []
        for path in sorted(self.schedules_dir.glob("*.json")):
            schedules.append(normalize_schedule_definition(_read_schedule_document(path), persisted=True))
        return schedules

    def list_compact_bounded(self, max_items: int) -> Dict[str, object]:
        """Stream one-shot schedules into a bounded value-free projection."""

        _validate_local_window(max_items, "schedule list limit")
        selected = []
        total = 0
        status_counts = _empty_schedule_status_counts()
        # The bounded projection already retains its selected window in a
        # heap, so materializing and sorting every directory entry only adds
        # avoidable memory pressure on large local schedule directories.
        for path in self.schedules_dir.glob("*.json"):
            schedule = normalize_schedule_definition(
                _read_schedule_document(path), persisted=True,
            )
            total += 1
            compact, sort_key = _compact_schedule(schedule, "one_shot")
            status_counts[_schedule_status_bucket(compact["status"])] += 1
            item = (sort_key, compact["schedule_id"], "one_shot", compact)
            if len(selected) < max_items:
                heapq.heappush(selected, item)
            elif item[:3] > selected[0][:3]:
                heapq.heapreplace(selected, item)
        return {
            "items": [item[3] for item in sorted(selected, key=lambda value: value[:3])],
            "total": total,
            "status_counts": status_counts,
        }

    def _schedule_path(self, schedule_id: str) -> Path:
        return self.schedules_dir / f"{_safe_schedule_id(schedule_id)}.json"


class LocalScheduleRunner:
    """Execute due local schedules through the existing trigger boundary."""

    def __init__(self, state_dir: Path, storage: str = "json", credential_provider=None):
        self.state_dir = Path(state_dir)
        self.storage = storage
        self.store = LocalScheduleStore(self.state_dir)
        self.recurring_store = RecurringScheduleStore(self.state_dir) if storage == "sqlite" else None
        self.credential_provider = credential_provider
        self.control_plane = LocalControlPlane(
            self.state_dir,
            storage=storage,
            credential_provider=credential_provider,
        )

    def add_schedule(self, definition: object) -> Schedule:
        if isinstance(definition, dict) and definition.get("schema_version") == RECURRING_SCHEDULE_SCHEMA_VERSION:
            if self.recurring_store is None:
                raise ValueError("recurring schedules requires sqlite storage")
            schedule_id = str(definition.get("schedule", {}).get("id", ""))
            if schedule_id:
                if _path_entry_exists(self.store._schedule_path(schedule_id)):
                    raise ValueError(f"schedule already exists: {schedule_id}")
            return self.recurring_store.add(definition)
        if self.recurring_store is not None and isinstance(definition, dict):
            schedule_id = str(definition.get("schedule", {}).get("id", ""))
            if schedule_id:
                # Serialize the existence check and one-shot write with
                # recurring creation on the shared scheduler database.
                with self.recurring_store._connection() as connection:
                    connection.execute("begin immediate")
                    if connection.execute(
                        "select 1 from recurring_schedules where schedule_id = ?",
                        (schedule_id,),
                    ).fetchone() is not None:
                        raise ValueError(f"schedule already exists: {schedule_id}")
                    return self.store.save(definition)
        return self.store.save(definition)

    def get_schedule(self, schedule_id: str) -> Schedule:
        if self.recurring_store is None or _path_entry_exists(self.store._schedule_path(schedule_id)):
            return self.store.get_schedule(schedule_id)
        return self.recurring_store.get(schedule_id)

    def list_schedules(self) -> List[Schedule]:
        schedules = self.store.list_schedules()
        if self.recurring_store is not None:
            schedules.extend(self.recurring_store.list())
        return sorted(schedules, key=lambda item: str(item["schedule"]["id"]))

    def list_schedules_bounded(self, max_items: int) -> Dict[str, object]:
        """Return a bounded local schedule inventory without trigger inputs."""

        _validate_local_window(max_items, "schedule list limit")
        inventories = [self.store.list_compact_bounded(max_items)]
        if self.recurring_store is not None:
            inventories.append(self.recurring_store.list_compact_bounded(max_items))
        items = [item for inventory in inventories for item in inventory["items"]]
        items.sort(key=lambda item: (str(item["last_activity_at"]), str(item["schedule_id"]), str(item["kind"])))
        selected = items[-max_items:]
        total = sum(int(inventory["total"]) for inventory in inventories)
        status_counts = _empty_schedule_status_counts()
        for inventory in inventories:
            for status, count in inventory["status_counts"].items():
                status_counts[status] += int(count)
        return {
            "schema_version": LOCAL_SCHEDULE_LIST_SCHEMA_VERSION,
            "summary": {"total": total, "status_counts": status_counts},
            "schedules": selected,
            "window": {
                "max_items": max_items,
                "total": total,
                "returned": len(selected),
                "truncated": len(selected) < total,
            },
        }

    def list_dispatches(self, schedule_id: str = "") -> List[Dict[str, object]]:
        if self.recurring_store is None:
            raise ValueError("recurring dispatch records requires sqlite storage")
        return self.recurring_store.list_dispatches(schedule_id=schedule_id)

    def list_dispatches_bounded(
        self, max_items: int, schedule_id: str = ""
    ) -> Dict[str, object]:
        """Return a bounded local dispatch inventory with no trigger payloads."""

        _validate_local_window(max_items, "schedule dispatch list limit")
        if self.recurring_store is None:
            raise ValueError("recurring dispatch records requires sqlite storage")
        bounded = self.recurring_store.list_dispatches_bounded(
            max_items, schedule_id=schedule_id
        )
        dispatches = [_compact_dispatch(record) for record in bounded["items"]]
        return {
            "schema_version": LOCAL_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION,
            "schedule_id": str(schedule_id),
            "summary": {
                "total": int(bounded["total"]),
                "status_counts": dict(bounded["status_counts"]),
            },
            "dispatches": dispatches,
            "window": {
                "max_items": max_items,
                "total": int(bounded["total"]),
                "returned": len(dispatches),
                "truncated": len(dispatches) < int(bounded["total"]),
            },
        }

    def review_uncertain_dispatch(
        self,
        dispatch_id: str,
        *,
        expected_completed_at: str,
        outcome: str,
    ) -> Dict[str, object]:
        """Record one local operator review while preserving uncertain status."""

        if self.recurring_store is None:
            raise ValueError("recurring dispatch reviews require sqlite storage")
        review, _changed = self.recurring_store.review_uncertain_dispatch_with_result(
            dispatch_id,
            expected_completed_at=expected_completed_at,
            outcome=outcome,
        )
        return review

    def get_dispatch_review(self, dispatch_id: str) -> Dict[str, object]:
        """Read one local operator review from the recurring dispatch ledger."""

        if self.recurring_store is None:
            raise ValueError("recurring dispatch reviews require sqlite storage")
        return self.recurring_store.get_dispatch_review(dispatch_id)

    def set_recurring_enabled(self, schedule_id: str, enabled: bool) -> Schedule:
        if self.recurring_store is None:
            raise ValueError("recurring schedules requires sqlite storage")
        return self.recurring_store.set_enabled(schedule_id, enabled)

    def list_due_schedules(self, now: str, max_items: int = None) -> List[Schedule]:
        now_at = _normalize_timestamp(now, "now")
        if max_items is not None:
            _validate_dispatch_limit(max_items)
        if max_items is not None:
            # Keep the bounded batch deterministic by selecting the earliest
            # due records by their normalized run timestamp and id while
            # retaining at most ``max_items`` full definitions.  Iterating
            # the glob lazily avoids materializing every path before the
            # bounded window is known.
            selected = []
            for path in self.store.schedules_dir.glob("*.json"):
                schedule = normalize_schedule_definition(
                    _read_schedule_document(path), persisted=True,
                )
                if not _is_due(schedule, now_at):
                    continue
                schedule_section = schedule["schedule"]
                key = (
                    str(schedule_section["run_at"]),
                    str(schedule_section["id"]),
                )
                item = (key, schedule)
                if len(selected) < max_items:
                    selected.append(item)
                    continue
                worst_index = max(
                    range(len(selected)), key=lambda index: selected[index][0]
                )
                if key < selected[worst_index][0]:
                    selected[worst_index] = item
            selected.sort(key=lambda item: item[0])
            return [schedule for _, schedule in selected]
        due = []
        for path in sorted(self.store.schedules_dir.glob("*.json")):
            schedule = normalize_schedule_definition(
                _read_schedule_document(path), persisted=True,
            )
            if not _is_due(schedule, now_at):
                continue
            due.append(schedule)
            if max_items is not None and len(due) >= max_items:
                break
        return due

    def run_due(
        self,
        now: str,
        lease_now_epoch: float = None,
        max_items: int = None,
    ) -> ScheduleRunResult:
        now_at = _normalize_timestamp(now, "now")
        if max_items is not None:
            _validate_dispatch_limit(max_items)
        dispatcher = None
        if self.recurring_store is not None:
            dispatcher = RecurringScheduleDispatcher(
                self.state_dir,
                credential_provider=self.credential_provider,
                lease_seconds=60,
            )
            if not dispatcher.try_acquire(now_epoch=lease_now_epoch):
                raise SchedulerLeaseError("scheduler lease is held by another dispatcher")
        runs = []
        skipped = 0
        failures = 0
        processed = 0
        lease_keeper = None
        try:
            if dispatcher is not None:
                lease_keeper = _ManualSchedulerLease(dispatcher, lease_now_epoch)
                lease_keeper.start()
                dispatcher.recover_stale_claims(now_epoch=lease_now_epoch, after_acquire=True)
                lease_keeper.ensure_owned()
            for schedule in self.list_due_schedules(now_at, max_items=max_items):
                if lease_keeper is not None:
                    lease_keeper.ensure_owned()
                trigger = _trigger_request(schedule)
                response = self.control_plane.trigger_workflow(trigger)
                if lease_keeper is not None:
                    lease_keeper.ensure_owned()
                updated = copy.deepcopy(schedule)
                updated_schedule = updated["schedule"]
                updated_schedule["status"] = "completed"
                updated_schedule["last_run_at"] = now_at
                updated_schedule["last_run_id"] = response["run_id"]
                updated_schedule["last_trigger_id"] = response["trigger_id"]
                self.store.save(updated)

                run = dict(response)
                run["schedule_id"] = str(schedule["schedule"]["id"])
                runs.append(run)
                processed += 1

            remaining = None if max_items is None else max_items - processed
            if dispatcher is not None and (remaining is None or remaining > 0):
                lease_keeper.ensure_owned()
                recurring_result = dispatcher.dispatch_due(
                    now_at,
                    now_epoch=lease_keeper.transaction_epoch(),
                    max_items=remaining,
                    admit_trigger=lease_keeper.admit_trigger,
                )
                lease_keeper.ensure_owned()
                runs.extend(recurring_result["runs"])
                skipped = int(recurring_result["skipped"])
                failures = int(recurring_result["failures"])
                processed += int(recurring_result.get("processed", len(recurring_result["runs"])))
        finally:
            if lease_keeper is not None:
                lease_keeper.stop()
            if dispatcher is not None:
                dispatcher.release()

        result = {
            "now": now_at,
            "count": len(runs),
            "skipped": skipped,
            "failures": failures,
            "runs": runs,
        }
        if max_items is not None:
            result["window"] = {
                "max_items": max_items,
                "processed": processed,
                "budget_exhausted": processed >= max_items,
            }
        return result


class _ManualSchedulerLease:
    """Renew one manual operation's lease and fail closed after renewal loss."""

    def __init__(self, dispatcher, initial_epoch, *, purpose: str = "due processing"):
        self.dispatcher = dispatcher
        self.initial_epoch = None if initial_epoch is None else float(initial_epoch)
        self.purpose = purpose
        self.initial_monotonic = time.monotonic()
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread = None

    def transaction_epoch(self) -> Optional[float]:
        # In live operation the writer must sample its own time. An explicit
        # historical clock remains available to deterministic local callers.
        if self.initial_epoch is None:
            return None
        return self.initial_epoch + (time.monotonic() - self.initial_monotonic)

    def start(self):
        self._thread = threading.Thread(target=self._renew, name="skill2workflow-manual-lease", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join()

    def _renew(self):
        while not self._stop.wait(self.dispatcher.lease_seconds / 3):
            try:
                if not self.dispatcher.renew(now_epoch=self.transaction_epoch()):
                    self._lost.set()
                    return
            except Exception:
                self._lost.set()
                return

    def ensure_owned(self):
        try:
            owned = not self._lost.is_set() and self.dispatcher.has_lease(now_epoch=self.transaction_epoch())
        except Exception:
            owned = False
        if not owned or self._lost.is_set():
            self._lost.set()
            raise SchedulerLeaseError(f"scheduler lease lost during {self.purpose}") from None

    def admit_trigger(self):
        try:
            self.ensure_owned()
            return True
        except SchedulerLeaseError:
            return False


def _path_entry_exists(path: Path) -> bool:
    """Include dangling symlinks and propagate filesystem access failures."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _write_schedule_document(path: Path, serialized: str) -> None:
    """Update the existing inode only after the opened object is regular."""
    try:
        details = path.stat()
    except FileNotFoundError:
        details = None
    if details is not None and not stat.S_ISREG(details.st_mode):
        raise ValueError("schedule file must be a regular file")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags, 0o666)
    except OSError as error:
        # A FIFO with no reader reports ENXIO under nonblocking open.
        if error.errno == errno.ENXIO and getattr(os, "O_NONBLOCK", 0):
            raise ValueError("schedule file must be a regular file") from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("schedule file must be a regular file")
        os.ftruncate(descriptor, 0)
        stream = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = None
        with stream:
            stream.write(serialized)
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_schedule_document(path: Path) -> object:
    """Read one local schedule JSON document through a bounded byte window."""

    details = path.stat()
    if not stat.S_ISREG(details.st_mode):
        raise ValueError("schedule file must be a regular file")
    if details.st_size > MAX_SCHEDULE_FILE_BYTES:
        raise ValueError(f"schedule file exceeds {MAX_SCHEDULE_FILE_BYTES} bytes")
    # A checked path can be replaced before open.  Nonblocking open avoids
    # waiting on a substituted FIFO where the platform supports it; validate
    # the opened object before reading.  Regular-file symlinks remain valid.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("schedule file must be a regular file")
        if opened.st_size > MAX_SCHEDULE_FILE_BYTES:
            raise ValueError(f"schedule file exceeds {MAX_SCHEDULE_FILE_BYTES} bytes")
        stream = os.fdopen(descriptor, "rb")
        descriptor = None
        with stream:
            raw = stream.read(MAX_SCHEDULE_FILE_BYTES + 1)
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > MAX_SCHEDULE_FILE_BYTES:
        raise ValueError(f"schedule file exceeds {MAX_SCHEDULE_FILE_BYTES} bytes")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("schedule file cannot be decoded as JSON") from None


def normalize_schedule_definition(definition: object, *, persisted: bool = False) -> Schedule:
    """Validate and normalize a one-shot local schedule document."""

    if not isinstance(definition, dict):
        raise ValueError("schedule definition must be a JSON object")

    schema_version = _optional_text(definition, "schema_version") or SCHEDULE_SCHEMA_VERSION
    if schema_version != SCHEDULE_SCHEMA_VERSION:
        raise ValueError(f"unsupported schedule schema_version: {schema_version}")

    schedule_section = definition.get("schedule")
    if not isinstance(schedule_section, dict):
        raise ValueError("schedule must be a JSON object")

    schedule_id = _required_text(schedule_section, "id", "schedule.id")
    _safe_schedule_id(schedule_id)
    workflow_id = _required_text(schedule_section, "workflow_id", "schedule.workflow_id")
    version = _required_text(schedule_section, "version", "schedule.version")
    run_at = _normalize_timestamp(_required_text(schedule_section, "run_at", "schedule.run_at"), "schedule.run_at")
    enabled = schedule_section.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("schedule.enabled must be a boolean")
    status = _optional_text(schedule_section, "status") or ("pending" if enabled else "disabled")
    if status not in {"pending", "completed", "disabled"}:
        raise ValueError("schedule.status must be pending, completed, or disabled")

    trigger_section = definition.get("trigger", {})
    if trigger_section is None:
        trigger_section = {}
    if not isinstance(trigger_section, dict):
        raise ValueError("schedule trigger must be a JSON object")
    trigger_input = trigger_section.get("input", {})
    if trigger_input is None:
        trigger_input = {}
    if not isinstance(trigger_input, dict):
        raise ValueError("schedule trigger input must be a JSON object")
    key = (_optional_text(trigger_section, "idempotency_key") if persisted
           else trigger_section.get("idempotency_key"))
    if key is None or key == "":
        key = f"{schedule_id}:{run_at}"
    if not persisted and not valid_trigger_idempotency_key(key):
        raise ScheduleTriggerKeyError(
            f"trigger.idempotency_key must use 1-{MAX_IDEMPOTENCY_KEY_BYTES} ASCII letters, digits, "
            "_, ., :, +, or -; set an explicit key if the schedule ID cannot be used"
        )
    normalized_input = normalize_trigger_input(trigger_input, "schedule trigger input")

    return {
        "schema_version": schema_version,
        "schedule": {
            "id": schedule_id,
            "workflow_id": workflow_id,
            "version": version,
            "run_at": run_at,
            "enabled": enabled,
            "status": status,
            "last_run_at": _optional_text(schedule_section, "last_run_at"),
            "last_run_id": _optional_text(schedule_section, "last_run_id"),
            "last_trigger_id": _optional_text(schedule_section, "last_trigger_id"),
        },
        "trigger": {
            "source": _schedule_source(schedule_id, _optional_text(trigger_section, "source")),
            "idempotency_key": key,
            "input": normalized_input,
        },
    }


def _validate_local_window(value: object, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= MAX_LOCAL_SCHEDULE_LIST_ITEMS
    ):
        raise ValueError(
            f"{label} must be an integer from 1 through {MAX_LOCAL_SCHEDULE_LIST_ITEMS}"
        )


def _validate_dispatch_limit(value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= MAX_SCHEDULE_RUN_DUE_ITEMS
    ):
        raise ValueError(
            "schedule run limit must be an integer from 1 through "
            f"{MAX_SCHEDULE_RUN_DUE_ITEMS}"
        )


def _empty_schedule_status_counts() -> Dict[str, int]:
    return {
        "active": 0,
        "pending": 0,
        "completed": 0,
        "disabled": 0,
        "other": 0,
    }


def _schedule_status_bucket(status: object) -> str:
    value = str(status)
    return value if value in {"active", "pending", "completed", "disabled"} else "other"


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _compact_schedule(schedule: Schedule, kind: str):
    meta = schedule.get("schedule")
    if not isinstance(meta, dict):
        raise ValueError("schedule metadata must be an object")
    last_run_at = _optional_text(meta, "last_run_at")
    last_scheduled_for = _optional_text(meta, "last_scheduled_for")
    next_run_at = _optional_text(meta, "next_run_at")
    run_at = _optional_text(meta, "run_at")
    starts_at = _optional_text(meta, "starts_at")
    last_activity_at = (
        last_run_at
        or last_scheduled_for
        or next_run_at
        or run_at
        or starts_at
    )
    compact = {
        "kind": kind,
        "schedule_id": _optional_text(meta, "id"),
        "workflow_id": _optional_text(meta, "workflow_id"),
        "workflow_version": _optional_text(meta, "version"),
        "status": _optional_text(meta, "status"),
        "enabled": bool(meta.get("enabled", False)),
        "run_at": run_at,
        "starts_at": starts_at,
        "next_run_at": next_run_at,
        "interval_seconds": _non_negative_int(meta.get("interval_seconds", 0)),
        "missed_run_policy": _optional_text(meta, "missed_run_policy"),
        "last_activity_at": last_activity_at,
        "last_run_at": last_run_at,
        "last_scheduled_for": last_scheduled_for,
        "last_run_id": _optional_text(meta, "last_run_id"),
        "last_trigger_id": _optional_text(meta, "last_trigger_id"),
    }
    return compact, (last_activity_at, compact["schedule_id"])


def _compact_recurring_summary(row) -> Dict[str, object]:
    """Convert one durable recurring summary row to the public compact shape."""

    return {
        "kind": "recurring",
        "schedule_id": str(row[0]),
        "workflow_id": str(row[1]),
        "workflow_version": str(row[2]),
        "status": str(row[3]),
        "enabled": bool(row[4]),
        "run_at": "",
        "starts_at": str(row[5]),
        "next_run_at": str(row[6]),
        "interval_seconds": max(0, int(row[7])),
        "missed_run_policy": str(row[8]),
        "last_activity_at": str(row[9]),
        "last_run_at": "",
        "last_scheduled_for": str(row[10]),
        "last_run_id": str(row[11]),
        "last_trigger_id": str(row[12]),
    }


def _compact_dispatch(record: object) -> Dict[str, object]:
    if not isinstance(record, dict):
        raise ValueError("schedule dispatch record must be an object")
    return {
        "dispatch_id": _optional_text(record, "dispatch_id"),
        "schedule_id": _optional_text(record, "schedule_id"),
        "scheduled_for": _optional_text(record, "scheduled_for"),
        "status": _optional_text(record, "status"),
        "coalesced_occurrences": _non_negative_int(
            record.get("coalesced_occurrences", 0)
        ),
        "run_id": _optional_text(record, "run_id"),
        "trigger_id": _optional_text(record, "trigger_id"),
        "error_type": _optional_text(record, "error_type"),
        "completed_at": _optional_text(record, "completed_at"),
    }


def _trigger_request(schedule: Schedule) -> Dict[str, object]:
    schedule_meta = schedule["schedule"]
    trigger = schedule["trigger"]
    return {
        "workflow_id": str(schedule_meta["workflow_id"]),
        "version": str(schedule_meta["version"]),
        "source": str(trigger["source"]),
        "idempotency_key": str(trigger["idempotency_key"]),
        "input": copy.deepcopy(trigger["input"]),
    }


def _is_due(schedule: Schedule, now_at: str) -> bool:
    schedule_meta = schedule["schedule"]
    if not bool(schedule_meta.get("enabled", True)):
        return False
    if str(schedule_meta.get("status", "")) == "completed":
        return False
    if str(schedule_meta.get("last_run_id", "")):
        return False
    return _parse_timestamp(str(schedule_meta["run_at"])) <= _parse_timestamp(now_at)


def _normalize_timestamp(value: str, field: str) -> str:
    try:
        parsed = _parse_timestamp(value)
    except ValueError as error:
        raise ValueError(f"{field} must be an ISO-8601 timestamp: {error}") from error
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _parse_timestamp(value: str) -> datetime:
    if str(value).strip() == "":
        raise ValueError("empty timestamp")
    normalized = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _schedule_source(schedule_id: str, source: str) -> str:
    base = f"local-schedule:{schedule_id}"
    if source == base or source.startswith(f"{base}:"):
        return source
    return base if not source else f"{base}:{source}"


def _required_text(mapping: Dict[str, object], key: str, label: str) -> str:
    value = mapping.get(key)
    if value is None or str(value).strip() == "":
        raise ValueError(f"{label} is required")
    return str(value)


def _optional_text(mapping: Dict[str, object], key: str) -> str:
    value = mapping.get(key, "")
    if value is None:
        return ""
    return str(value)


def _safe_dispatch_id(dispatch_id: str) -> str:
    value = str(dispatch_id)
    if (
        not value
        or len(value) > 128
        or any(not (char.isalnum() or char in {"-", "_", "."}) for char in value)
    ):
        raise ValueError("dispatch_id must be a safe dispatch identifier")
    return value


def _validate_dispatch_review_outcome(outcome: str) -> str:
    if not isinstance(outcome, str) or outcome not in DISPATCH_REVIEW_OUTCOMES:
        raise ValueError(
            "outcome must be effect_confirmed, effect_not_observed, or no_conclusion"
        )
    if len(outcome.encode("utf-8")) > MAX_DISPATCH_REVIEW_OUTCOME_BYTES:
        raise ValueError("outcome is too large")
    return outcome


def _validate_dispatch_review_timestamp(value: str, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > MAX_DISPATCH_REVIEW_TIMESTAMP_BYTES
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise ValueError(f"{field} must be a non-empty timestamp")
    try:
        _parse_timestamp(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from error
    return value


def _dispatch_review_projection(
    record: Dict[str, object],
    *,
    changed: bool,
) -> Dict[str, object]:
    review = record.get("review")
    if not isinstance(review, dict):
        raise ValueError("recurring dispatch review is invalid")
    outcome = _validate_dispatch_review_outcome(str(review.get("outcome", "")))
    expected_completed_at = _validate_dispatch_review_timestamp(
        str(review.get("expected_completed_at", "")),
        "expected_completed_at",
    )
    reviewed_at = _validate_dispatch_review_timestamp(
        str(review.get("reviewed_at", "")),
        "reviewed_at",
    )
    dispatch_id = _safe_dispatch_id(str(record.get("dispatch_id", "")))
    schedule_id = _safe_schedule_id(str(record.get("schedule_id", "")))
    if str(record.get("status", "")) != "uncertain":
        raise ValueError("recurring dispatch review status is invalid")
    if not isinstance(changed, bool):
        raise ValueError("recurring dispatch review change state must be boolean")
    return {
        "dispatch_id": dispatch_id,
        "schedule_id": schedule_id,
        "scheduled_for": str(record.get("scheduled_for", "")),
        "status": "uncertain",
        "expected_completed_at": expected_completed_at,
        "outcome": outcome,
        "reviewed_at": reviewed_at,
        "changed": changed,
    }


def _safe_schedule_id(schedule_id: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_", "."} else "_" for char in str(schedule_id))
    if not safe or safe != str(schedule_id):
        raise ValueError("schedule.id may only contain letters, numbers, '-', '_', and '.'")
    return safe


class RecurringScheduleStore:
    """Persist recurring definitions, dispatch records, and the global lease in SQLite."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        ensure_current_state_layout(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "scheduler.sqlite3"
        self._initialize()

    def add(self, definition: object) -> Schedule:
        normalized, created = self.add_with_result(definition)
        if not created:
            schedule_id = str(normalized["schedule"]["id"])
            raise ValueError(f"recurring schedule already exists: {schedule_id}")
        return normalized

    def add_with_result(
        self, definition: object, *, lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Schedule, bool]:
        """Create one recurring schedule, or replay an identical definition.

        The transaction is serialized with dispatcher claims.  An identical
        retry is a no-op and returns the persisted definition; a changed
        definition for an existing id is rejected so a retry can never reset
        durable progress such as ``next_run_at``.
        """

        normalized = normalize_recurring_schedule_definition(definition)
        schedule_id = str(normalized["schedule"]["id"])
        with self._operator_write(lease_guard) as connection:
            retired = connection.execute(
                "select 1 from recurring_schedule_tombstones where schedule_id = ?",
                (schedule_id,),
            ).fetchone()
            if retired is not None:
                raise ValueError(f"recurring schedule id was retired: {schedule_id}")
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (schedule_id,),
            ).fetchone()
            if row is not None:
                existing = _load_recurring_definition(row[0])
                if _json_text(existing) == _json_text(normalized):
                    return existing, False
                raise ValueError(f"recurring schedule already exists: {schedule_id}")
            one_shot_path = self.state_dir / "schedules" / f"{_safe_schedule_id(schedule_id)}.json"
            if _path_entry_exists(one_shot_path):
                raise ValueError(f"schedule already exists: {schedule_id}")
            connection.execute(
                "insert into recurring_schedules (schedule_id, definition_json, updated_at) values (?, ?, ?)",
                (schedule_id, _json_text(normalized), _utc_now()),
            )
            _upsert_recurring_schedule_summary(connection, normalized)
            _rotate_recurring_revision(connection, schedule_id)
        return normalized, True

    def update_with_result(
        self,
        schedule_id: str,
        definition: object,
        *,
        expected_next_run_at: str,
        expected_revision: Optional[str] = None,
        operation_id: Optional[str] = None,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Schedule, bool]:
        """Update one definition without resetting durable dispatch progress.

        The caller must provide the ``next_run_at`` value it last observed.
        ``BEGIN IMMEDIATE`` serializes this compare-and-swap with scheduler
        claims, and an optional revision guards concurrent definition edits.
        Runtime progress fields are copied from the persisted row; only
        author-controlled definition and trigger fields are replaced.
        """

        normalized_id = str(schedule_id)
        _safe_schedule_id(normalized_id)
        _validate_recurring_edit_operation(normalized_id, operation_id, expected_revision, expected_next_run_at)
        if not isinstance(expected_next_run_at, str) or not expected_next_run_at:
            raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
        expected = _normalize_aware_timestamp(
            expected_next_run_at,
            "expected_next_run_at",
        )
        if not isinstance(definition, dict):
            raise ValueError("recurring schedule definition must be a JSON object")
        raw_schedule = definition.get("schedule")
        if not isinstance(raw_schedule, dict) or "enabled" not in raw_schedule:
            raise ValueError("recurring schedule update requires schedule.enabled")
        normalized = normalize_recurring_schedule_definition(definition)
        if str(normalized["schedule"]["id"]) != normalized_id:
            raise ValueError("recurring schedule definition id does not match path")
        with self._operator_write(lease_guard, operation_id=operation_id) as connection:
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring schedule not found: {normalized_id}")
            existing = _load_recurring_definition(row[0])
            current_next_run_at = str(existing["schedule"]["next_run_at"])
            if current_next_run_at != expected:
                raise ValueError("recurring schedule update precondition failed")
            _check_recurring_revision(connection, normalized_id, expected_revision)

            effective = copy.deepcopy(normalized)
            existing_schedule = existing["schedule"]
            effective_schedule = effective["schedule"]
            for state_key in (
                "next_run_at",
                "last_scheduled_for",
                "last_run_id",
                "last_trigger_id",
            ):
                effective_schedule[state_key] = existing_schedule[state_key]
            changed = _json_text(existing) != _json_text(effective)
            _persist_recurring_edit(connection, normalized_id, effective, changed=changed,
                                    operation_id=operation_id, expected_revision=expected_revision)
        return effective, changed

    def patch_with_result(
        self,
        schedule_id: str,
        patch: object,
        *,
        expected_next_run_at: str,
        expected_revision: Optional[str] = None,
        operation_id: Optional[str] = None,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Schedule, bool]:
        """Patch author-controlled schedule fields without accepting trigger data.

        Remote inventory intentionally redacts trigger input.  This operation
        therefore merges only the safe schedule fields into the persisted
        definition and keeps the trigger and durable dispatch progress intact.
        The compare-and-swap token is checked in the same ``BEGIN IMMEDIATE``
        transaction as the write. The cursor fences dispatch progress; an
        optional revision also fences concurrent definition edits.
        """

        normalized_id = str(schedule_id)
        _safe_schedule_id(normalized_id)
        _validate_recurring_edit_operation(normalized_id, operation_id, expected_revision, expected_next_run_at)
        if not isinstance(expected_next_run_at, str) or not expected_next_run_at:
            raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
        expected = _normalize_aware_timestamp(
            expected_next_run_at,
            "expected_next_run_at",
        )
        if not isinstance(patch, dict) or not patch:
            raise ValueError("recurring schedule patch must contain at least one field")
        allowed_fields = {
            "workflow_id",
            "version",
            "starts_at",
            "interval_seconds",
            "missed_run_policy",
            "enabled",
        }
        unknown = set(patch) - allowed_fields
        if unknown:
            raise ValueError(
                "recurring schedule patch has unknown fields: "
                + ", ".join(sorted(unknown))
            )
        with self._operator_write(lease_guard, operation_id=operation_id) as connection:
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring schedule not found: {normalized_id}")
            existing = _load_recurring_definition(row[0])
            current_next_run_at = str(existing["schedule"]["next_run_at"])
            if current_next_run_at != expected:
                raise ValueError("recurring schedule patch precondition failed")
            _check_recurring_revision(connection, normalized_id, expected_revision)

            candidate = copy.deepcopy(existing)
            candidate_schedule = candidate["schedule"]
            for field, value in patch.items():
                candidate_schedule[field] = value
            if "enabled" in patch:
                candidate_schedule["status"] = (
                    "active" if patch["enabled"] else "disabled"
                )
            effective = normalize_recurring_schedule_definition(candidate, persisted=True)
            if effective["schedule"]["enabled"]:
                validate_recurring_key_prefix(effective["trigger"]["idempotency_key_prefix"])
            changed = _json_text(existing) != _json_text(effective)
            _persist_recurring_edit(connection, normalized_id, effective, changed=changed,
                                    operation_id=operation_id, expected_revision=expected_revision)
        return effective, changed

    def repair_key_prefix_with_result(
        self, schedule_id: str, prefix: str, *, expected_next_run_at: str,
        expected_revision: Optional[str] = None,
        operation_id: Optional[str] = None,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Schedule, bool]:
        """Replace only an unusable prefix, or replay the same completed repair."""
        schedule_id = _safe_schedule_id(schedule_id)
        _validate_recurring_edit_operation(schedule_id, operation_id, expected_revision, expected_next_run_at)
        validate_recurring_key_prefix(prefix)
        if not isinstance(expected_next_run_at, str) or not expected_next_run_at:
            raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
        expected = _normalize_aware_timestamp(expected_next_run_at, "expected_next_run_at")
        with self._operator_write(lease_guard, operation_id=operation_id) as connection:
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?", (schedule_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring schedule not found: {schedule_id}")
            definition = _load_recurring_definition(row[0])
            if definition["schedule"]["next_run_at"] != expected:
                raise ValueError("recurring schedule patch precondition failed")
            _check_recurring_revision(connection, schedule_id, expected_revision)
            existing = definition["trigger"]["idempotency_key_prefix"]
            changed = existing != prefix
            if changed and _valid_recurring_key_prefix(existing):
                raise ScheduleKeyRepairConflict("recurring schedule key prefix is already usable")
            if changed:
                definition["trigger"]["idempotency_key_prefix"] = prefix
            _persist_recurring_edit(connection, schedule_id, definition, changed=changed,
                                    operation_id=operation_id, expected_revision=expected_revision)
        return definition, changed

    def delete_with_result(
        self,
        schedule_id: str,
        *,
        expected_next_run_at: str,
        expected_revision: Optional[str] = None,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> bool:
        """Retire one disabled schedule without deleting dispatch history.

        The compare-and-swap token and ``BEGIN IMMEDIATE`` transaction serialize
        deletion with dispatcher claims.  A schedule must already be disabled
        and have no in-flight claim.  A tombstone makes a retry after an
        ambiguous audit failure a durable no-op while preventing unsafe ID
        reuse.
        """

        normalized_id = str(schedule_id)
        _safe_schedule_id(normalized_id)
        if not isinstance(expected_next_run_at, str) or not expected_next_run_at:
            raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
        expected = _normalize_aware_timestamp(
            expected_next_run_at,
            "expected_next_run_at",
        )
        with self._operator_write(lease_guard) as connection:
            if expected_revision is not None:
                validate_recurring_schedule_revision(expected_revision)
            tombstone = connection.execute(
                "select 1 from recurring_schedule_tombstones where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if tombstone is not None:
                return False
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring schedule not found: {normalized_id}")
            existing = _load_recurring_definition(row[0])
            current_schedule = existing["schedule"]
            if str(current_schedule["next_run_at"]) != expected:
                raise ValueError("recurring schedule delete precondition failed")
            _check_recurring_revision(connection, normalized_id, expected_revision)
            if bool(current_schedule.get("enabled")) or str(
                current_schedule.get("status", "")
            ) != "disabled":
                raise ValueError("recurring schedule must be disabled before deletion")
            active_claim = connection.execute(
                "select 1 from schedule_dispatches where schedule_id = ? and status = 'claimed' limit 1",
                (normalized_id,),
            ).fetchone()
            if active_claim is not None:
                raise ValueError("recurring schedule has active dispatch")
            connection.execute(
                "insert into recurring_schedule_tombstones (schedule_id, deleted_at) values (?, ?)",
                (normalized_id, _utc_now()),
            )
            connection.execute(
                "delete from recurring_schedule_summaries where schedule_id = ?",
                (normalized_id,),
            )
            connection.execute("delete from recurring_schedule_revisions where schedule_id = ?", (normalized_id,))
            connection.execute(
                "delete from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            )
        return True

    def get_edit_state(self, schedule_id: str) -> Optional[Dict[str, object]]:
        """Read redacted configuration and both guards from one SQLite snapshot."""
        schedule_id = _safe_schedule_id(schedule_id)
        with sqlite_connection(self.db_path, mode="ro") as connection:
            row = connection.execute(
                """
                select d.schedule_id,
                       case when length(cast(s.workflow_id as blob)) <= 4096 then s.workflow_id end,
                       case when length(cast(s.workflow_version as blob)) <= 4096 then s.workflow_version end,
                       s.status, s.enabled,
                       s.starts_at, s.next_run_at, s.interval_seconds, s.missed_run_policy, r.revision
                from recurring_schedules d
                left join recurring_schedule_summaries s using (schedule_id)
                left join recurring_schedule_revisions r using (schedule_id)
                where d.schedule_id = ?
                """,
                (schedule_id,),
            ).fetchone()
        if row is None:
            return None
        report = dict(zip(("schedule_id", "workflow_id", "workflow_version", "status", "enabled",
                           "starts_at", "next_run_at", "interval_seconds", "missed_run_policy", "revision"), row))
        validate_recurring_schedule_revision(report["revision"])
        if report["enabled"] not in (0, 1):
            raise ValueError("recurring schedule edit state is invalid")
        report["enabled"] = bool(report["enabled"])
        return {"schema_version": RECURRING_SCHEDULE_EDIT_STATE_SCHEMA_VERSION, **report}

    def get(self, schedule_id: str) -> Schedule:
        with self._connection() as connection:
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (str(schedule_id),),
            ).fetchone()
        if row is None:
            raise ValueError(f"recurring schedule not found: {schedule_id}")
        return _load_recurring_definition(row[0])

    def get_update_receipt(self, operation_id: str) -> Optional[Dict[str, object]]:
        """Read a recent outcome without reading the definition or acquiring a lease."""
        validate_recurring_schedule_update_operation_id(operation_id)
        with sqlite_connection(self.db_path, mode="ro") as connection:
            row = connection.execute(
                """
                select schedule_id, previous_revision, revision, changed, committed_at
                from recurring_schedule_update_receipts where operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
        if row is None:
            return None
        schedule_id, previous_revision, revision, changed, committed_at = row
        if type(changed) is not int or changed not in (0, 1):
            raise ValueError("recurring schedule update receipt is invalid")
        report = {
            "schema_version": RECURRING_SCHEDULE_UPDATE_RECEIPT_SCHEMA_VERSION,
            "operation_id": operation_id, "schedule_id": schedule_id,
            "previous_revision": previous_revision, "revision": revision,
            "changed": bool(changed), "committed_at": committed_at,
        }
        if not valid_recurring_schedule_update_receipt(report, operation_id):
            raise ValueError("recurring schedule update receipt is invalid")
        return report

    def list(self) -> List[Schedule]:
        with self._connection() as connection:
            rows = connection.execute(
                "select definition_json from recurring_schedules order by schedule_id"
            ).fetchall()
        return [_load_recurring_definition(row[0]) for row in rows]

    def list_bounded(self, max_items: int) -> Dict[str, object]:
        """Stream definitions and retain only a bounded tail for read-only projections."""

        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0:
            raise ValueError("max_items must be a positive integer")
        selected = deque(maxlen=max_items)
        total = 0
        status_counts = {"active": 0, "disabled": 0, "other": 0}
        with self._connection() as connection:
            rows = connection.execute(
                "select definition_json from recurring_schedules order by schedule_id"
            )
            for row in rows:
                definition = _load_recurring_definition(row[0])
                total += 1
                status = str(definition["schedule"].get("status", ""))
                status_counts[status if status in {"active", "disabled"} else "other"] += 1
                selected.append(definition)
        return {
            "items": list(selected),
            "total": total,
            "status_counts": status_counts,
        }

    def list_compact_bounded(self, max_items: int) -> Dict[str, object]:
        """Read a bounded value-free projection without parsing trigger input."""

        _validate_local_window(max_items, "schedule list limit")
        status_counts = _empty_schedule_status_counts()
        with self._connection() as connection:
            total = int(
                connection.execute("select count(*) from recurring_schedule_summaries").fetchone()[0]
            )
            rows = connection.execute(
                "select status, count(*) from recurring_schedule_summaries group by status"
            ).fetchall()
            for status, count in rows:
                status_counts[_schedule_status_bucket(status)] += int(count)
            recent = connection.execute(
                """
                select schedule_id, workflow_id, workflow_version, status, enabled,
                       starts_at, next_run_at, interval_seconds, missed_run_policy,
                       last_activity_at, last_scheduled_for, last_run_id, last_trigger_id
                from recurring_schedule_summaries
                order by last_activity_at desc, schedule_id desc
                limit ?
                """,
                (max_items,),
            ).fetchall()
        selected = [_compact_recurring_summary(row) for row in reversed(recent)]
        return {
            "items": selected,
            "total": total,
            "status_counts": status_counts,
        }

    def set_enabled(self, schedule_id: str, enabled: bool) -> Schedule:
        definition, _changed = self.set_enabled_with_result(schedule_id, enabled)
        return definition

    def set_enabled_with_result(
        self,
        schedule_id: str,
        enabled: bool,
        *,
        expected_next_run_at: Optional[str] = None,
        expected_revision: Optional[str] = None,
        operation_id: Optional[str] = None,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Schedule, bool]:
        """Set one recurring schedule state and report whether it changed.

        The state transition remains serialized with dispatcher claims by the
        same ``BEGIN IMMEDIATE`` transaction used by :meth:`set_enabled`.
        ``changed`` lets a remote operator retry an idempotent action without
        manufacturing a second state transition.  When ``expected_next_run_at``
        is supplied, the same transaction also performs a compare-and-swap so
        an operator cannot apply an intent based on an obsolete inventory read.
        """

        if not isinstance(enabled, bool):
            raise ValueError("schedule enabled state must be a boolean")
        normalized_id = str(schedule_id)
        _validate_recurring_edit_operation(normalized_id, operation_id, expected_revision, expected_next_run_at)
        expected = None
        if expected_next_run_at is not None:
            if not isinstance(expected_next_run_at, str) or not expected_next_run_at:
                raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
            expected = _normalize_aware_timestamp(
                expected_next_run_at,
                "expected_next_run_at",
            )
        with self._operator_write(lease_guard, operation_id=operation_id) as connection:
            row = connection.execute(
                "select definition_json from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring schedule not found: {schedule_id}")
            definition = _load_recurring_definition(row[0])
            if expected is not None and str(
                definition["schedule"]["next_run_at"]
            ) != expected:
                raise ValueError("recurring schedule action precondition failed")
            _check_recurring_revision(connection, normalized_id, expected_revision)
            if enabled:
                validate_recurring_key_prefix(definition["trigger"]["idempotency_key_prefix"])
            previous_enabled = bool(definition["schedule"].get("enabled", False))
            changed = previous_enabled != enabled
            if changed:
                definition["schedule"]["enabled"] = enabled
                definition["schedule"]["status"] = "active" if enabled else "disabled"
            _persist_recurring_edit(connection, normalized_id, definition, changed=changed,
                                    operation_id=operation_id, expected_revision=expected_revision)
        return definition, changed

    def list_dispatches(self, schedule_id: str = "") -> List[Dict[str, object]]:
        query = "select record_json from schedule_dispatches"
        parameters = ()
        if schedule_id:
            query += " where schedule_id = ?"
            parameters = (str(schedule_id),)
        query += " order by scheduled_for, dispatch_id"
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    def list_dispatches_bounded(
        self, max_items: int, schedule_id: str = ""
    ) -> Dict[str, object]:
        """Return bounded recent dispatch records and aggregate status counts."""

        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0:
            raise ValueError("max_items must be a positive integer")
        normalized_schedule_id = str(schedule_id)
        where = ""
        parameters = ()
        if normalized_schedule_id:
            where = " where schedule_id = ?"
            parameters = (normalized_schedule_id,)
        status_counts = {
            "claimed": 0,
            "completed": 0,
            "failed": 0,
            "skipped": 0,
            "uncertain": 0,
            "other": 0,
        }
        with self._connection() as connection:
            total = int(
                connection.execute(
                    f"select count(*) from schedule_dispatches{where}", parameters
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"select status, count(*) from schedule_dispatches{where} group by status",
                parameters,
            ).fetchall()
            for status, count in rows:
                normalized_status = str(status)
                if normalized_status not in status_counts:
                    normalized_status = "other"
                status_counts[normalized_status] += int(count)
            recent = connection.execute(
                f"""
                select record_json from schedule_dispatches{where}
                order by scheduled_for desc, dispatch_id desc limit ?
                """,
                parameters + (max_items,),
            ).fetchall()
        records = [json.loads(str(row[0])) for row in recent]
        records.reverse()
        return {
            "items": records,
            "total": total,
            "status_counts": status_counts,
        }

    def list_dispatches_page(
        self,
        max_items: int,
        *,
        before_scheduled_for: str = "",
        before_dispatch_id: str = "",
        schedule_id: str = "",
    ) -> Dict[str, object]:
        """Read one bounded, newest-first dispatch page without full history."""

        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0:
            raise ValueError("max_items must be a positive integer")
        before_scheduled_for = str(before_scheduled_for or "")
        before_dispatch_id = str(before_dispatch_id or "")
        if bool(before_scheduled_for) != bool(before_dispatch_id):
            raise ValueError("dispatch page cursor must contain scheduled_for and dispatch_id")
        normalized_schedule_id = str(schedule_id or "")
        filter_clauses = []
        filter_values = []
        if normalized_schedule_id:
            filter_clauses.append("schedule_id = ?")
            filter_values.append(normalized_schedule_id)
        clauses = list(filter_clauses)
        values = list(filter_values)
        if before_scheduled_for:
            clauses.append(
                "(scheduled_for < ? or "
                "(scheduled_for = ? and dispatch_id < ?))"
            )
            values.extend([before_scheduled_for, before_scheduled_for, before_dispatch_id])
        filter_where = " where " + " and ".join(filter_clauses) if filter_clauses else ""
        where = " where " + " and ".join(clauses) if clauses else ""
        status_counts = {
            "claimed": 0,
            "completed": 0,
            "failed": 0,
            "skipped": 0,
            "uncertain": 0,
            "other": 0,
        }
        with self._connection() as connection:
            total = int(
                connection.execute(
                    f"select count(*) from schedule_dispatches{filter_where}",
                    filter_values,
                ).fetchone()[0]
            )
            status_rows = connection.execute(
                f"select status, count(*) from schedule_dispatches{filter_where} group by status",
                filter_values,
            ).fetchall()
            for status, count in status_rows:
                normalized_status = str(status)
                if normalized_status not in status_counts:
                    normalized_status = "other"
                status_counts[normalized_status] += int(count)
            rows = connection.execute(
                f"""
                select dispatch_id, scheduled_for, record_json
                from schedule_dispatches{where}
                order by scheduled_for desc, dispatch_id desc
                limit ?
                """,
                values + [max_items + 1],
            ).fetchall()
        has_more = len(rows) > max_items
        selected = rows[:max_items]
        records = [json.loads(str(row[2])) for row in reversed(selected)]
        next_cursor = None
        if has_more and selected:
            next_cursor = {
                "scheduled_for": str(selected[-1][1]),
                "dispatch_id": str(selected[-1][0]),
            }
        return {
            "items": records,
            "total": total,
            "status_counts": status_counts,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    def review_uncertain_dispatch_with_result(
        self,
        dispatch_id: str,
        *,
        expected_completed_at: str,
        outcome: str,
        lease_guard: Optional[Callable[[sqlite3.Connection], None]] = None,
    ) -> Tuple[Dict[str, object], bool]:
        """Persist one explicit operator review without changing dispatch state.

        The completed timestamp is a compare-and-swap token copied from the
        uncertain dispatch projection.  A review is durable and idempotent for
        the same outcome, but a different later conclusion is rejected so the
        evidence cannot be silently rewritten.  This method never retries,
        completes, or otherwise mutates the uncertain dispatch status.
        """

        normalized_id = _safe_dispatch_id(dispatch_id)
        normalized_expected = _validate_dispatch_review_timestamp(
            expected_completed_at, "expected_completed_at"
        )
        normalized_outcome = _validate_dispatch_review_outcome(outcome)
        with self._operator_write(lease_guard) as connection:
            row = connection.execute(
                "select record_json from schedule_dispatches where dispatch_id = ?",
                (normalized_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"recurring dispatch not found: {normalized_id}")
            record = json.loads(str(row[0]))
            if not isinstance(record, dict):
                raise ValueError("recurring dispatch record is invalid")
            if str(record.get("status", "")) != "uncertain":
                raise ValueError("recurring dispatch is not uncertain")
            current_completed_at = str(record.get("completed_at", ""))
            if current_completed_at != normalized_expected:
                raise ValueError("recurring dispatch review precondition failed")
            existing = record.get("review")
            if existing is not None:
                if (
                    isinstance(existing, dict)
                    and str(existing.get("expected_completed_at", ""))
                    == normalized_expected
                    and str(existing.get("outcome", "")) == normalized_outcome
                    and isinstance(existing.get("reviewed_at"), str)
                    and existing.get("reviewed_at")
                ):
                    return _dispatch_review_projection(record, changed=False), False
                raise ValueError("recurring dispatch review already exists")
            record["review"] = {
                "expected_completed_at": normalized_expected,
                "outcome": normalized_outcome,
                "reviewed_at": _utc_now(),
            }
            connection.execute(
                "update schedule_dispatches set record_json = ? where dispatch_id = ?",
                (_json_text(record), normalized_id),
            )
        return _dispatch_review_projection(record, changed=True), True

    def get_dispatch_review(self, dispatch_id: str) -> Dict[str, object]:
        """Read one persisted operator review without exposing raw record data."""

        normalized_id = _safe_dispatch_id(dispatch_id)
        with self._connection() as connection:
            row = connection.execute(
                "select record_json from schedule_dispatches where dispatch_id = ?",
                (normalized_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"recurring dispatch not found: {normalized_id}")
        record = json.loads(str(row[0]))
        if not isinstance(record, dict):
            raise ValueError("recurring dispatch record is invalid")
        if not isinstance(record.get("review"), dict):
            raise ValueError("recurring dispatch review not found")
        return _dispatch_review_projection(record, changed=False)

    def lookup_dispatch_trigger_binding(self, dispatch_id: str) -> Optional[Tuple[str, str]]:
        """Read the private claim-time scope without loading any trigger input."""
        normalized = _safe_dispatch_id(dispatch_id)
        with sqlite_connection(self.db_path, mode="ro") as connection:
            row = connection.execute(
                """
                select b.workflow_id, b.request_fingerprint
                from dispatch_trigger_bindings b join schedule_dispatches d using (dispatch_id)
                where b.dispatch_id = ? and d.status in ('claimed', 'completed', 'failed', 'uncertain')
                  and length(cast(b.workflow_id as blob)) between 1 and 512
                  and length(cast(b.request_fingerprint as blob)) = 64
                """,
                (normalized,),
            ).fetchone()
        if row is None or not all(isinstance(item, str) for item in row):
            return None
        workflow_id, fingerprint = row
        if any(char not in "0123456789abcdef" for char in fingerprint):
            return None
        return workflow_id, fingerprint

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("begin immediate")
            connection.execute(
                """
                create table if not exists recurring_schedules (
                    schedule_id text primary key,
                    definition_json text not null,
                    updated_at text not null
                )
                """
            )
            _initialize_recurring_revisions(connection)
            connection.execute(
                """
                create table if not exists recurring_schedule_update_receipts (
                    sequence integer primary key,
                    operation_id text not null unique check(length(operation_id) = 40),
                    schedule_id text not null check(length(schedule_id) between 1 and 128),
                    previous_revision text not null check(length(previous_revision) = 41),
                    revision text not null check(length(revision) = 41),
                    changed integer not null check(changed in (0, 1)),
                    committed_at text not null check(length(committed_at) = 25),
                    check((previous_revision <> revision) = changed)
                )
                """
            )
            connection.execute(
                """
                create table if not exists recurring_schedule_tombstones (
                    schedule_id text primary key,
                    deleted_at text not null
                )
                """
            )
            connection.execute(
                """
                create table if not exists recurring_schedule_summaries (
                    schedule_id text primary key,
                    workflow_id text not null,
                    workflow_version text not null,
                    status text not null,
                    enabled integer not null,
                    starts_at text not null,
                    next_run_at text not null,
                    interval_seconds integer not null,
                    missed_run_policy text not null,
                    last_activity_at text not null,
                    last_scheduled_for text not null,
                    last_run_id text not null,
                    last_trigger_id text not null,
                    updated_at text not null,
                    foreign key (schedule_id) references recurring_schedules(schedule_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create index if not exists recurring_schedule_summaries_activity_idx
                on recurring_schedule_summaries (last_activity_at, schedule_id)
                """
            )
            connection.execute(
                "delete from recurring_schedule_summaries where schedule_id not in (select schedule_id from recurring_schedules)"
            )
            summary_count = int(
                connection.execute(
                    "select count(*) from recurring_schedule_summaries"
                ).fetchone()[0]
            )
            schedule_count = int(
                connection.execute("select count(*) from recurring_schedules").fetchone()[0]
            )
            if summary_count < schedule_count:
                rows = connection.execute(
                    """
                    select recurring_schedules.schedule_id, recurring_schedules.definition_json
                    from recurring_schedules
                    left join recurring_schedule_summaries
                      on recurring_schedule_summaries.schedule_id = recurring_schedules.schedule_id
                    where recurring_schedule_summaries.schedule_id is null
                    order by recurring_schedules.schedule_id
                    """
                )
                for _schedule_id, raw_definition in rows:
                    try:
                        definition = _load_recurring_definition(raw_definition)
                    except (TypeError, ValueError, json.JSONDecodeError) as error:
                        raise ValueError("SQLite recurring schedule is not valid JSON") from error
                    _upsert_recurring_schedule_summary(connection, definition)
            connection.execute(
                """
                create table if not exists schedule_dispatches (
                    dispatch_id text primary key,
                    schedule_id text not null,
                    scheduled_for text not null,
                    status text not null,
                    owner_id text not null,
                    claim_expires_at real not null,
                    record_json text not null,
                    unique(schedule_id, scheduled_for)
                )
                """
            )
            connection.execute(
                """
                create table if not exists dispatch_trigger_bindings (
                    dispatch_id text primary key not null,
                    workflow_id text not null,
                    request_fingerprint text not null,
                    foreign key (dispatch_id) references schedule_dispatches(dispatch_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create table if not exists scheduler_leases (
                    lease_name text primary key,
                    owner_id text not null,
                    expires_at real not null
                )
                """
            )

    def _connection(self):
        return _scheduler_connection(self.db_path)

    @contextmanager
    def _operator_write(
        self, lease_guard: Optional[Callable[[sqlite3.Connection], None]], *, operation_id: Optional[str] = None,
    ):
        with self._connection() as connection:
            connection.execute("begin immediate")
            if lease_guard is not None:
                lease_guard(connection)
            if operation_id is not None and connection.execute(
                "select 1 from recurring_schedule_update_receipts where operation_id = ?", (operation_id,),
            ).fetchone() is not None:
                raise ScheduleUpdateOperationConflict("recurring schedule update operation already recorded")
            yield connection


class _SchedulerLease:
    """Own the shared SQLite scheduler lease without initializing run execution."""

    LEASE_NAME = "recurring-dispatcher"

    def __init__(self, state_dir: Path, *, owner_id: str = "", lease_seconds: int = 10):
        self.state_dir = Path(state_dir)
        self.store = RecurringScheduleStore(self.state_dir)
        self.owner_id = str(owner_id or f"owner_{secrets.token_hex(8)}")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds < 2:
            raise ValueError("scheduler lease_seconds must be an integer of at least 2")
        self.lease_seconds = lease_seconds

    def try_acquire(self, now_epoch: Optional[float] = None) -> bool:
        with self.store._connection() as connection:
            connection.execute("begin immediate")
            now_value = _scheduler_epoch(now_epoch)
            row = connection.execute(
                "select owner_id, expires_at from scheduler_leases where lease_name = ?",
                (self.LEASE_NAME,),
            ).fetchone()
            if row and str(row[0]) != self.owner_id and float(row[1]) > now_value:
                return False
            connection.execute(
                """
                insert into scheduler_leases (lease_name, owner_id, expires_at)
                values (?, ?, ?)
                on conflict(lease_name) do update set
                    owner_id = excluded.owner_id,
                    expires_at = excluded.expires_at
                """,
                (self.LEASE_NAME, self.owner_id, now_value + self.lease_seconds),
            )
        return True

    def renew(self, now_epoch: Optional[float] = None) -> bool:
        with self.store._connection() as connection:
            connection.execute("begin immediate")
            now_value = _scheduler_epoch(now_epoch)
            cursor = connection.execute(
                """
                update scheduler_leases
                set expires_at = ?
                where lease_name = ? and owner_id = ? and expires_at > ?
                """,
                (now_value + self.lease_seconds, self.LEASE_NAME, self.owner_id, now_value),
            )
        return cursor.rowcount == 1

    def has_lease(self, now_epoch: Optional[float] = None) -> bool:
        with self.store._connection() as connection:
            return self._owns_lease(connection, now_epoch)

    def has_current_lease(self) -> bool:
        """Check expiry after reading the lease, not before a possible lock wait."""
        return self.has_lease()

    def require_current_lease(self, connection: sqlite3.Connection) -> None:
        """Verify ownership after the caller takes the SQLite writer lock."""
        if not self._owns_lease(connection, None):
            raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")

    def release(self) -> None:
        with self.store._connection() as connection:
            connection.execute(
                "delete from scheduler_leases where lease_name = ? and owner_id = ?",
                (self.LEASE_NAME, self.owner_id),
            )

    def _owns_lease(self, connection, now_epoch: Optional[float]) -> bool:
        row = connection.execute(
            "select owner_id, expires_at from scheduler_leases where lease_name = ?",
            (self.LEASE_NAME,),
        ).fetchone()
        now = _scheduler_epoch(now_epoch)
        return bool(row and str(row[0]) == self.owner_id and float(row[1]) > now)


def _scheduler_epoch(now_epoch: Optional[float]) -> float:
    return time.time() if now_epoch is None else float(now_epoch)


class RecurringScheduleDispatcher(_SchedulerLease):
    """Claim and execute recurring occurrences under one persisted SQLite lease."""

    def __init__(
        self,
        state_dir: Path,
        credential_provider=None,
        owner_id: str = "",
        lease_seconds: int = 10,
        connector_runtime=None,
    ):
        super().__init__(state_dir, owner_id=owner_id, lease_seconds=lease_seconds)
        self.control_plane = LocalControlPlane(
            self.state_dir,
            storage="sqlite",
            credential_provider=credential_provider,
            connector_runtime=connector_runtime,
            execution_owner=self.owner_id,
        )

    def claim_due(
        self, now: str, now_epoch: Optional[float] = None, max_items: int = None,
    ) -> List[Dict[str, object]]:
        return [record for record, _ in self._claim_due_with_bindings(now, now_epoch, max_items=max_items)]

    def _claim_due_with_bindings(
        self, now: str, now_epoch: Optional[float], max_items: int = None, *,
        claim_guard: Optional[Callable[[], None]] = None,
    ) -> List[Tuple[Dict[str, object], str]]:
        now_at = _normalize_timestamp(now, "now")
        if max_items is not None:
            _validate_dispatch_limit(max_items)
        with self.store._connection() as connection:
            connection.execute("begin immediate")
            if claim_guard is not None:
                claim_guard()
            now_value = _scheduler_epoch(now_epoch)
            if not self._owns_lease(connection, now_value):
                raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")
            rows = connection.execute(
                "select schedule_id, definition_json from recurring_schedules order by schedule_id"
            )
            claimed = []
            for schedule_id, raw_definition in rows:
                definition = _load_recurring_definition(raw_definition)
                schedule = definition["schedule"]
                if not schedule["enabled"] or schedule["status"] != "active":
                    continue
                next_at = _parse_timestamp(str(schedule["next_run_at"]))
                current_at = _parse_timestamp(now_at)
                if next_at > current_at:
                    continue
                interval = int(schedule["interval_seconds"])
                due_count = int((current_at - next_at).total_seconds() // interval) + 1
                latest_at = next_at + timedelta(seconds=(due_count - 1) * interval)
                future_at = next_at + timedelta(seconds=due_count * interval)
                scheduled_for = _format_timestamp(latest_at)
                next_run_at = _format_timestamp(future_at)
                policy = str(schedule["missed_run_policy"])
                status = "skipped" if policy == "skip" and due_count > 1 else "claimed"
                coalesced = due_count if status == "skipped" else due_count - 1
                record = {
                    "dispatch_id": _dispatch_id(str(schedule_id), scheduled_for),
                    "schedule_id": str(schedule_id),
                    "scheduled_for": scheduled_for,
                    "status": status,
                    "owner_id": self.owner_id,
                    "claim_expires_at": now_value + self.lease_seconds,
                    "coalesced_occurrences": coalesced,
                    "run_id": "",
                    "trigger_id": "",
                    "error_type": "",
                    "completed_at": _utc_now() if status == "skipped" else "",
                }
                try:
                    connection.execute(
                        """
                        insert into schedule_dispatches (
                            dispatch_id, schedule_id, scheduled_for, status,
                            owner_id, claim_expires_at, record_json
                        ) values (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["dispatch_id"],
                            record["schedule_id"],
                            record["scheduled_for"],
                            record["status"],
                            record["owner_id"],
                            record["claim_expires_at"],
                            _json_text(record),
                        ),
                    )
                except sqlite3.IntegrityError:
                    continue
                fingerprint = ""
                if status == "claimed":
                    request = _recurring_trigger_request(definition, scheduled_for)
                    fingerprint = trigger_request_fingerprint(request)
                    connection.execute(
                        """
                        insert into dispatch_trigger_bindings (dispatch_id, workflow_id, request_fingerprint)
                        values (?, ?, ?)
                        """,
                        (record["dispatch_id"], request["workflow_id"], fingerprint),
                    )
                schedule["next_run_at"] = next_run_at
                schedule["last_scheduled_for"] = scheduled_for
                connection.execute(
                    "update recurring_schedules set definition_json = ?, updated_at = ? where schedule_id = ?",
                    (_json_text(definition), _utc_now(), str(schedule_id)),
                )
                _upsert_recurring_schedule_summary(connection, definition)
                claimed.append((record, fingerprint))
                if max_items is not None and len(claimed) >= max_items:
                    break
            if claimed:
                if now_epoch is None:
                    self.require_current_lease(connection)
                if claim_guard is not None:
                    claim_guard()
        return claimed

    def dispatch_due(
        self, now: str, now_epoch: Optional[float] = None, max_items: int = None, admit_trigger=None, *,
        claim_guard: Optional[Callable[[], None]] = None,
    ) -> ScheduleRunResult:
        if max_items is not None:
            _validate_dispatch_limit(max_items)
        claims = self._claim_due_with_bindings(
            now, now_epoch, max_items=max_items, claim_guard=claim_guard,
        )
        runs = []
        skipped = 0
        failures = 0
        admission_closed = False
        for claim, fingerprint in claims:
            if claim["status"] == "skipped":
                skipped += int(claim["coalesced_occurrences"])
                continue
            if admission_closed or (admit_trigger is not None and not admit_trigger()):
                admission_closed = True
                self._finish_claim(claim, "uncertain", error_type="DispatchNotAdmitted")
                continue
            try:
                schedule = self.store.get(str(claim["schedule_id"]))
                request = _recurring_trigger_request(schedule, str(claim["scheduled_for"]))
                matches = trigger_request_fingerprint(request) == fingerprint
            except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError):
                self._finish_claim(claim, "uncertain", error_type="DispatchRequestUnavailable")
                continue
            if not matches:
                self._finish_claim(claim, "uncertain", error_type="DispatchRequestChanged")
                continue
            try:
                response = self.control_plane.trigger_workflow(request)
            except Exception as error:
                failures += 1
                self._finish_claim(claim, "failed", error_type=type(error).__name__)
                continue
            self._finish_claim(
                claim,
                "completed",
                run_id=str(response["run_id"]),
                trigger_id=str(response["trigger_id"]),
            )
            result = dict(response)
            result.update(
                {
                    "schedule_id": claim["schedule_id"],
                    "scheduled_for": claim["scheduled_for"],
                    "coalesced_occurrences": claim["coalesced_occurrences"],
                    "dispatch_id": claim["dispatch_id"],
                }
            )
            runs.append(result)
        result = {
            "now": _normalize_timestamp(now, "now"),
            "count": len(runs),
            "skipped": skipped,
            "failures": failures,
            "runs": runs,
        }
        if max_items is not None:
            result["processed"] = len(claims)
        return result

    def recover_stale_claims(
        self, now_epoch: Optional[float] = None, max_items: int = None, *, after_acquire: bool = False,
    ) -> int:
        """Recover expired claims, or all preexisting claims before activating a newly held lease."""

        if max_items is not None:
            _validate_dispatch_limit(max_items)
        with self.store._connection() as connection:
            connection.execute("begin immediate")
            now_value = _scheduler_epoch(now_epoch)
            if not self._owns_lease(connection, now_value):
                raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")
            # Before activation, no claim can belong to the new generation.
            # The former owner's claim deadline can outlive its global lease.
            rows = _iter_stale_claim_rows(connection, now_value, after_acquire=after_acquire)
            recovered = 0
            for dispatch_id, raw_record in rows:
                record = json.loads(str(raw_record))
                record["status"] = "uncertain"
                record["completed_at"] = _utc_now()
                connection.execute(
                    "update schedule_dispatches set status = 'uncertain', record_json = ? where dispatch_id = ?",
                    (_json_text(record), str(dispatch_id)),
                )
                recovered += 1
                if max_items is not None and recovered >= max_items:
                    break
            if recovered and now_epoch is None:
                self.require_current_lease(connection)
        return recovered

    def _finish_claim(
        self,
        claim: Dict[str, object],
        status: str,
        run_id: str = "",
        trigger_id: str = "",
        error_type: str = "",
    ) -> None:
        record = dict(claim)
        record.update(
            {
                "status": status,
                "run_id": run_id,
                "trigger_id": trigger_id,
                "error_type": error_type,
                "completed_at": _utc_now(),
            }
        )
        with self.store._connection() as connection:
            connection.execute("begin immediate")
            cursor = connection.execute(
                """
                update schedule_dispatches
                set status = ?, record_json = ?
                where dispatch_id = ? and status = 'claimed' and owner_id = ?
                """,
                (status, _json_text(record), str(claim["dispatch_id"]), self.owner_id),
            )
            if cursor.rowcount != 1:
                return
            if status == "uncertain":
                # As in stale-claim recovery, retain the prior last-run fields.
                return
            definition = self.store.get(str(claim["schedule_id"]))
            schedule = definition["schedule"]
            if str(schedule["last_scheduled_for"]) == str(claim["scheduled_for"]):
                schedule["last_run_id"] = run_id
                schedule["last_trigger_id"] = trigger_id
                connection.execute(
                    "update recurring_schedules set definition_json = ?, updated_at = ? where schedule_id = ?",
                    (_json_text(definition), _utc_now(), str(claim["schedule_id"])),
                )
                _upsert_recurring_schedule_summary(connection, definition)

def _valid_recurring_key_prefix(prefix: object) -> bool:
    return (isinstance(prefix, str) and len(prefix) <= MAX_RECURRING_KEY_PREFIX_BYTES
            and "+" not in prefix and valid_trigger_idempotency_key(prefix))


def validate_recurring_key_prefix(prefix: object) -> None:
    if not _valid_recurring_key_prefix(prefix):
        raise ScheduleTriggerKeyError(
            f"trigger.idempotency_key_prefix must use 1-{MAX_RECURRING_KEY_PREFIX_BYTES} ASCII letters, "
            "digits, _, ., :, or -; set an explicit prefix if the schedule ID cannot be used"
        )


def normalize_recurring_schedule_definition(definition: object, persisted: bool = False) -> Schedule:
    """Validate a durable interval schedule and its explicit missed-run policy."""

    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be a JSON object")
    if set(definition) != {"schema_version", "schedule", "trigger"}:
        raise ValueError("recurring schedule requires only schema_version, schedule, and trigger")
    if definition.get("schema_version") != RECURRING_SCHEDULE_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {RECURRING_SCHEDULE_SCHEMA_VERSION}")
    schedule = definition.get("schedule")
    trigger = definition.get("trigger")
    if not isinstance(schedule, dict):
        raise ValueError("recurring schedule.schedule must be an object")
    if not isinstance(trigger, dict):
        raise ValueError("recurring schedule.trigger must be an object")
    base_keys = {
        "id", "workflow_id", "version", "starts_at", "interval_seconds",
        "missed_run_policy", "enabled",
    }
    state_keys = {"status", "next_run_at", "last_scheduled_for", "last_run_id", "last_trigger_id"}
    allowed_schedule_keys = base_keys | (state_keys if persisted else set())
    unknown_schedule = set(schedule) - allowed_schedule_keys
    required_schedule = {"id", "workflow_id", "version", "starts_at", "interval_seconds", "missed_run_policy"}
    if unknown_schedule:
        raise ValueError(f"recurring schedule.schedule has unknown fields: {sorted(unknown_schedule)}")
    if not required_schedule.issubset(schedule):
        raise ValueError("recurring schedule.schedule is missing required fields")
    allowed_trigger_keys = {"idempotency_key_prefix", "input"}
    if persisted:
        allowed_trigger_keys.add("source")
    if set(trigger) - allowed_trigger_keys:
        raise ValueError("recurring schedule.trigger has unknown fields")

    schedule_id = _required_text(schedule, "id", "schedule.id")
    _safe_schedule_id(schedule_id)
    derived_source = f"recurring-schedule:{schedule_id}"
    if persisted and str(trigger.get("source") or "") != derived_source:
        raise ValueError("recurring schedule.trigger source does not match schedule.id")
    interval = schedule.get("interval_seconds")
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 31536000:
        raise ValueError("schedule.interval_seconds must be an integer from 1 through 31536000")
    policy = str(schedule.get("missed_run_policy") or "")
    if policy not in {"latest", "skip"}:
        raise ValueError("schedule.missed_run_policy must be latest or skip")
    enabled = schedule.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("schedule.enabled must be a boolean")
    starts_at = _normalize_aware_timestamp(
        _required_text(schedule, "starts_at", "schedule.starts_at"),
        "schedule.starts_at",
    )
    if persisted:
        # Keep historically accepted values readable for inspection, disable,
        # and explicit repair. Never silently choose a replacement key.
        prefix = str(trigger.get("idempotency_key_prefix") or schedule_id)
        if (not 1 <= len(prefix) <= 128
                or any(not (char.isalnum() or char in {"-", "_", ".", ":"}) for char in prefix)):
            raise ValueError("recurring schedule stored key prefix is invalid")
    else:
        prefix = trigger.get("idempotency_key_prefix", schedule_id)
        validate_recurring_key_prefix(prefix)
    input_value = trigger.get("input", {})
    if not isinstance(input_value, dict):
        raise ValueError("recurring schedule trigger input must be an object")

    status = str(schedule.get("status") or ("active" if enabled else "disabled"))
    if status not in {"active", "disabled"}:
        raise ValueError("schedule.status must be active or disabled")
    if (status == "active") != enabled:
        raise ValueError("schedule.status must agree with schedule.enabled")
    next_run_at = _normalize_aware_timestamp(
        str(schedule.get("next_run_at") or starts_at),
        "schedule.next_run_at",
    )
    last_scheduled_for = str(schedule.get("last_scheduled_for") or "")
    if last_scheduled_for:
        last_scheduled_for = _normalize_aware_timestamp(
            last_scheduled_for,
            "schedule.last_scheduled_for",
        )

    return {
        "schema_version": RECURRING_SCHEDULE_SCHEMA_VERSION,
        "schedule": {
            "id": schedule_id,
            "workflow_id": _required_text(schedule, "workflow_id", "schedule.workflow_id"),
            "version": _required_text(schedule, "version", "schedule.version"),
            "starts_at": starts_at,
            "interval_seconds": interval,
            "missed_run_policy": policy,
            "enabled": enabled,
            "status": status,
            "next_run_at": next_run_at,
            "last_scheduled_for": last_scheduled_for,
            "last_run_id": str(schedule.get("last_run_id") or ""),
            "last_trigger_id": str(schedule.get("last_trigger_id") or ""),
        },
        "trigger": {
            "source": derived_source,
            "idempotency_key_prefix": prefix,
            "input": normalize_trigger_input(input_value, "recurring schedule trigger input"),
        },
    }


def _recurring_trigger_request(schedule: Schedule, scheduled_for: str) -> Dict[str, object]:
    meta = schedule["schedule"]
    trigger = schedule["trigger"]
    return {
        "workflow_id": str(meta["workflow_id"]),
        "version": str(meta["version"]),
        "source": str(trigger["source"]),
        "idempotency_key": f"{trigger['idempotency_key_prefix']}:{scheduled_for}",
        "input": copy.deepcopy(trigger["input"]),
    }


def _iter_stale_claim_rows(connection, now_epoch: float, *, after_acquire: bool = False):
    """Return a cursor for stale claims without materializing the result set."""

    if after_acquire:
        return connection.execute(
            "select dispatch_id, record_json from schedule_dispatches where status = 'claimed'"
        )
    return connection.execute(
        """
        select dispatch_id, record_json from schedule_dispatches
        where status = 'claimed' and claim_expires_at <= ?
        """,
        (float(now_epoch),),
    )


def _load_recurring_definition(value: object) -> Schedule:
    payload = json.loads(str(value))
    return normalize_recurring_schedule_definition(payload, persisted=True)


def _normalize_aware_timestamp(value: str, field: str) -> str:
    normalized = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError(f"{field} must be an ISO-8601 timestamp: {error}") from error
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return _format_timestamp(parsed)


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _dispatch_id(schedule_id: str, scheduled_for: str) -> str:
    digest = hashlib.sha256(f"{schedule_id}\0{scheduled_for}".encode("utf-8")).hexdigest()[:16]
    return f"dispatch_{digest}"


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validate_recurring_schedule_revision(value: object) -> None:
    if not isinstance(value, str) or _RECURRING_REVISION.fullmatch(value) is None:
        raise ValueError("expected_revision must be an opaque recurring schedule revision")


def validate_recurring_schedule_update_operation_id(value: object) -> None:
    if not isinstance(value, str) or _RECURRING_UPDATE_OPERATION.fullmatch(value) is None:
        raise ValueError("operation_id must be an opaque recurring schedule update identifier")


def validate_recurring_schedule_update_operation(
    operation_id: object, expected_revision: object, expected_next_run_at: object,
) -> None:
    validate_recurring_schedule_update_operation_id(operation_id)
    if expected_revision is None:
        raise ValueError("operation_id requires expected_revision")
    if expected_next_run_at is None:
        raise ValueError("operation_id requires expected_next_run_at")
    validate_recurring_schedule_revision(expected_revision)


def _validate_recurring_edit_operation(
    schedule_id: str, operation_id: Optional[str], expected_revision: Optional[str], expected_next_run_at: Optional[str],
) -> None:
    if operation_id is not None:
        validate_recurring_schedule_update_operation(operation_id, expected_revision, expected_next_run_at)
        _safe_schedule_id(schedule_id)
        if len(schedule_id) > 128:
            raise ValueError("schedule_id is too long for an update receipt")


def valid_recurring_schedule_update_receipt(report: object, operation_id: str) -> bool:
    if not isinstance(report, dict) or set(report) != {
        "schema_version", "operation_id", "schedule_id", "previous_revision",
        "revision", "changed", "committed_at",
    }:
        return False
    if (report["schema_version"] != RECURRING_SCHEDULE_UPDATE_RECEIPT_SCHEMA_VERSION
            or report["operation_id"] != operation_id or type(report["changed"]) is not bool
            or report["changed"] != (report["previous_revision"] != report["revision"])):
        return False
    schedule_id, committed_at = report["schedule_id"], report["committed_at"]
    if (not isinstance(schedule_id, str) or not 1 <= len(schedule_id) <= 128
            or not isinstance(committed_at, str) or len(committed_at) != 25):
        return False
    try:
        _safe_schedule_id(schedule_id)
        validate_recurring_schedule_update_operation_id(operation_id)
        validate_recurring_schedule_revision(report["previous_revision"])
        validate_recurring_schedule_revision(report["revision"])
        return _normalize_aware_timestamp(committed_at, "committed_at") == committed_at
    except (ValueError, OverflowError):
        return False


def valid_recurring_schedule_edit_state(report: object, schedule_id: str) -> bool:
    if not isinstance(report, dict) or set(report) != {
        "schema_version", "schedule_id", "workflow_id", "workflow_version", "status", "enabled",
        "starts_at", "next_run_at", "interval_seconds", "missed_run_policy", "revision",
    }:
        return False
    if (report["schema_version"] != RECURRING_SCHEDULE_EDIT_STATE_SCHEMA_VERSION
            or report["schedule_id"] != schedule_id or not isinstance(report["enabled"], bool)
            or report["status"] != ("active" if report["enabled"] else "disabled")
            or type(report["interval_seconds"]) is not int or not 1 <= report["interval_seconds"] <= 31536000
            or report["missed_run_policy"] not in ("latest", "skip")):
        return False
    for field, limit in (("workflow_id", 4096), ("workflow_version", 4096), ("starts_at", 64), ("next_run_at", 64)):
        value = report[field]
        if (not isinstance(value, str) or not 1 <= len(value) <= limit or any(
            ord(char) < 0x20 or ord(char) == 0x7f or 0xd800 <= ord(char) <= 0xdfff for char in value
        )):
            return False
    try:
        validate_recurring_schedule_revision(report["revision"])
        return all(_normalize_aware_timestamp(report[field], field) == report[field]
                   for field in ("starts_at", "next_run_at"))
    except (ValueError, OverflowError):
        return False


def _initialize_recurring_revisions(connection) -> None:
    if connection.execute(
        "select 1 from sqlite_master where type = 'table' and name = 'recurring_schedule_revisions'"
    ).fetchone() is not None:
        return
    connection.execute(
        """
        create table recurring_schedule_revisions (
            schedule_id text primary key not null,
            revision text not null check(length(revision) = 41),
            foreign key (schedule_id) references recurring_schedules(schedule_id) on delete cascade
        )
        """
    )
    # Backfill once in the caller's writer transaction without reading private definitions.
    connection.execute(
        """
        insert into recurring_schedule_revisions (schedule_id, revision)
        select schedule_id, 'schedrev_' || lower(hex(randomblob(16))) from recurring_schedules
        """
    )


def _rotate_recurring_revision(connection, schedule_id: str) -> str:
    revision = "schedrev_" + secrets.token_hex(16)
    connection.execute(
        """
        insert into recurring_schedule_revisions (schedule_id, revision) values (?, ?)
        on conflict(schedule_id) do update set revision = excluded.revision
        """,
        (schedule_id, revision),
    )
    return revision


def _record_recurring_schedule_update_receipt(
    connection, operation_id: str, schedule_id: str, previous_revision: str, revision: str, changed: bool,
) -> None:
    connection.execute(
        """
        insert into recurring_schedule_update_receipts (
            operation_id, schedule_id, previous_revision, revision, changed, committed_at
        ) values (?, ?, ?, ?, ?, ?)
        """,
        (operation_id, schedule_id, previous_revision, revision, int(changed), _format_timestamp(datetime.now(timezone.utc))),
    )
    connection.execute(
        """
        delete from recurring_schedule_update_receipts
        where sequence <= (select sequence from recurring_schedule_update_receipts
                           order by sequence desc limit 1 offset ?)
        """,
        (MAX_RECURRING_SCHEDULE_UPDATE_RECEIPTS,),
    )


def _persist_recurring_edit(
    connection, schedule_id: str, definition: Schedule, *, changed: bool,
    operation_id: Optional[str], expected_revision: Optional[str],
) -> None:
    """Persist an edit and any requested receipt using the same writer."""
    resulting_revision = expected_revision
    if changed:
        connection.execute(
            "update recurring_schedules set definition_json = ?, updated_at = ? where schedule_id = ?",
            (_json_text(definition), _utc_now(), schedule_id),
        )
        _upsert_recurring_schedule_summary(connection, definition)
        resulting_revision = _rotate_recurring_revision(connection, schedule_id)
    if operation_id is not None:
        _record_recurring_schedule_update_receipt(
            connection, operation_id, schedule_id, expected_revision, resulting_revision, changed,
        )


def _check_recurring_revision(connection, schedule_id: str, expected_revision: Optional[str]) -> None:
    if expected_revision is None:
        return
    validate_recurring_schedule_revision(expected_revision)
    row = connection.execute(
        "select revision from recurring_schedule_revisions where schedule_id = ?", (schedule_id,),
    ).fetchone()
    if row is None or row[0] != expected_revision:
        raise ScheduleRevisionConflict("recurring schedule revision precondition failed")


def _upsert_recurring_schedule_summary(connection, definition: Schedule) -> None:
    """Maintain the compact recurring projection in the same transaction as its definition."""

    meta = definition["schedule"]
    last_scheduled_for = str(meta.get("last_scheduled_for", ""))
    last_activity_at = last_scheduled_for or str(meta.get("next_run_at", "")) or str(
        meta.get("starts_at", "")
    )
    connection.execute(
        """
        insert into recurring_schedule_summaries (
            schedule_id, workflow_id, workflow_version, status, enabled,
            starts_at, next_run_at, interval_seconds, missed_run_policy,
            last_activity_at, last_scheduled_for, last_run_id, last_trigger_id,
            updated_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(schedule_id) do update set
            workflow_id = excluded.workflow_id,
            workflow_version = excluded.workflow_version,
            status = excluded.status,
            enabled = excluded.enabled,
            starts_at = excluded.starts_at,
            next_run_at = excluded.next_run_at,
            interval_seconds = excluded.interval_seconds,
            missed_run_policy = excluded.missed_run_policy,
            last_activity_at = excluded.last_activity_at,
            last_scheduled_for = excluded.last_scheduled_for,
            last_run_id = excluded.last_run_id,
            last_trigger_id = excluded.last_trigger_id,
            updated_at = excluded.updated_at
        """,
        (
            str(meta["id"]),
            str(meta["workflow_id"]),
            str(meta["version"]),
            str(meta["status"]),
            1 if bool(meta["enabled"]) else 0,
            str(meta["starts_at"]),
            str(meta["next_run_at"]),
            int(meta["interval_seconds"]),
            str(meta["missed_run_policy"]),
            last_activity_at,
            last_scheduled_for,
            str(meta.get("last_run_id", "")),
            str(meta.get("last_trigger_id", "")),
            _utc_now(),
        ),
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scheduler_connection(path: Path):
    return sqlite_connection(path)
