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
from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .persistence import SQLWorkspaceStore, read_rows, schema
from .persistence.windows import read_snapshot, status_counts as count_statuses, status_inventory, status_page, validate_limit
from .security.safe_io import read_stable_regular_file
from .state_layout import runtime_database
from ._sqlite_access import SQLiteRuntimeConnections, sqlite_connection, sqlite_mode_guard, timer_written
from .control_plane import LocalControlPlane
from .domain import recurring
from .domain.recurring import MAX_SCHEDULE_FILE_BYTES as MAX_SCHEDULE_FILE_BYTES
from .scheduler import DISPATCH_ID_FIELDS, DISPATCH_RESULT_FIELDS, DISPATCH_STATUSES, calendar_fields
from .triggers import (
    MAX_IDEMPOTENCY_KEY_BYTES, normalize_trigger_input, trigger_request_fingerprint,
    valid_trigger_idempotency_key,
)


SCHEDULE_SCHEMA_VERSION = "skill2workflow-schedule-0.1.0"
RECURRING_SCHEDULE_SCHEMA_VERSION = recurring.INTERVAL_VERSION
CRON_SCHEDULE_SCHEMA_VERSION = recurring.CALENDAR_VERSION
LOCAL_SCHEDULE_LIST_SCHEMA_VERSION = "skill2workflow-local-schedule-list-0.1.0"
LOCAL_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION = "skill2workflow-local-schedule-dispatch-list-0.1.0"
RECURRING_DISPATCH_RUN_REVIEW_SCHEMA_VERSION = "skill2workflow-recurring-dispatch-run-review-0.1.0"
RECURRING_SCHEDULE_EDIT_STATE_SCHEMA_VERSION = "skill2workflow-recurring-schedule-edit-state-0.1.0"
MAX_RECURRING_SCHEDULE_EDIT_STATE_BYTES = 16 * 1024
RECURRING_SCHEDULE_UPDATE_RECEIPT_SCHEMA_VERSION = "skill2workflow-recurring-schedule-update-receipt-0.1.0"
MAX_RECURRING_SCHEDULE_UPDATE_RECEIPT_BYTES = 4096
MAX_RECURRING_SCHEDULE_UPDATE_RECEIPTS = 1024
SCHEDULE_PATCH_FIELDS = frozenset(recurring.EDITABLE)
_RECURRING_REVISION = re.compile(r"schedrev_[0-9a-f]{32}")
_RECURRING_UPDATE_OPERATION = re.compile(r"schedop_[0-9a-f]{32}")
MAX_LOCAL_SCHEDULE_LIST_ITEMS = 1000
MAX_LOCAL_SCHEDULE_DISPATCH_LIST_ITEMS = 1000
MAX_SCHEDULE_RUN_DUE_ITEMS = 100
# The recurring formatter emits whole-second UTC with a +00:00 offset.
MAX_RECURRING_KEY_PREFIX_BYTES = recurring.MAX_PREFIX
# An uncertain dispatch is never replayed automatically.  These fixed labels
# let an operator persist what they learned while keeping the scheduler state
# explicitly uncertain and requiring any follow-up action to remain manual.
DISPATCH_REVIEW_OUTCOMES = frozenset(
    {"effect_confirmed", "effect_not_observed", "no_conclusion"}
)
MAX_DISPATCH_REVIEW_OUTCOME_BYTES = 32
MAX_DISPATCH_REVIEW_TIMESTAMP_BYTES = 64
Schedule = Dict[str, object]
ScheduleRunResult = Dict[str, object]


_SCHEDULE_FIELDS = ("workflow_id", "workflow_version", "status", "enabled", "starts_at", "next_run_at",
                    "interval_seconds", "missed_run_policy", "last_activity_at", "last_scheduled_for",
                    "last_run_id", "last_trigger_id")
_SCHEDULE_STATUSES = ("active", "pending", "completed", "disabled", "other")
_CALENDAR_FIELDS = ("cron", "timezone", "jitter_seconds", "concurrency_policy")
_SCHEDULE_UPSERT = schema.projection_upsert("recurring_schedule_summaries", "schedule_id", (*_SCHEDULE_FIELDS, "updated_at"))
_CALENDAR_UPSERT = schema.projection_upsert("schedule_calendars", "schedule_id", _CALENDAR_FIELDS)
_ACQUIRE_LEASE = (
    "insert into scheduler_leases (lease_name,owner_id,expires_at) values (?,?,?) "
    "on conflict(lease_name) do update set owner_id=excluded.owner_id, expires_at=excluded.expires_at "
    "where scheduler_leases.owner_id=excluded.owner_id or scheduler_leases.expires_at <= ?"
)
_REVISION_UPSERT = schema.projection_upsert("recurring_schedule_revisions", "schedule_id", ("revision",))
_DISPATCH_RECORD = "select record_json from schedule_dispatches where dispatch_id = ?"
_UNARMED = object()
_NEXT_ENABLED = "select next_run_at from recurring_schedule_summaries where enabled = 1 order by next_run_at limit 1"
_DUE_SCHEDULE_IDS = "select schedule_id from recurring_schedule_summaries where enabled = 1 and next_run_at <= ?"
_DUE_PROBE = f"select owner_id, expires_at, exists({_DUE_SCHEDULE_IDS}) from scheduler_leases where lease_name = ?"
_DUE_DEFINITIONS = ("select schedule_id, definition_json from recurring_schedules "
                    f"where schedule_id in ({_DUE_SCHEDULE_IDS}) order by schedule_id")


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
        return self._save_normalized(normalize_schedule_definition(definition))

    def _save_normalized(self, schedule):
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

    def definitions(self, *, ordered=False):
        paths = self.schedules_dir.glob("*.json")
        for path in sorted(paths) if ordered else paths:
            yield normalize_schedule_definition(_read_schedule_document(path), persisted=True)

    def list_schedules(self) -> List[Schedule]:
        return list(self.definitions(ordered=True))

    def list_compact_bounded(self, max_items: int) -> Dict[str, object]:
        """Stream one-shot schedules into a bounded value-free projection."""

        _validate_local_window(max_items, "schedule list limit")
        counts = Counter(dict.fromkeys(_SCHEDULE_STATUSES, 0))

        def summaries():
            for definition in self.definitions():
                row = _compact_schedule(definition, "one_shot")
                counts[row["status"] if row["status"] in _SCHEDULE_STATUSES else "other"] += 1
                yield row

        newest = heapq.nlargest(max_items, summaries(), key=_activity_order)
        return {"items": newest[::-1], "total": sum(counts.values()), "status_counts": dict(counts)}

    def _schedule_path(self, schedule_id: str) -> Path:
        return self.schedules_dir / f"{_safe_schedule_id(schedule_id)}.json"


class LocalScheduleRunner:
    """Execute due local schedules through the existing trigger boundary."""

    def __init__(self, state_dir: Path, storage: str = "sqlite", credential_provider=None):
        from .persistence import runtime_backend
        storage = runtime_backend(storage, state_dir)
        self.state_dir = Path(state_dir)
        self.storage = storage
        self.store = LocalScheduleStore(self.state_dir)
        self.credential_provider = credential_provider
        self.control_plane = LocalControlPlane(
            self.state_dir,
            storage=storage,
            credential_provider=credential_provider,
        )
        self.recurring_store = RecurringScheduleStore(self.state_dir, storage=storage)

    def add_schedule(self, definition: object) -> Schedule:
        if isinstance(definition, dict) and definition.get("schema_version") in (
            RECURRING_SCHEDULE_SCHEMA_VERSION, CRON_SCHEDULE_SCHEMA_VERSION,
        ):
            return self.recurring_store.add(definition)
        # Hold the same writer lock as recurring creation until the one-shot
        # document exists, preventing a concurrent creation of the other kind.
        schedule = normalize_schedule_definition(definition)
        schedule_id = schedule["schedule"]["id"]
        with self.recurring_store._writer() as connection:
            if connection.execute(
                "select 1 from recurring_schedules where schedule_id = ?", (schedule_id,),
            ).fetchone():
                raise ValueError(f"schedule already exists: {schedule_id}")
            return self.store._save_normalized(schedule)

    def get_schedule(self, schedule_id: str) -> Schedule:
        if _path_entry_exists(self.store._schedule_path(schedule_id)):
            return self.store.get_schedule(schedule_id)
        return self.recurring_store.get(schedule_id)

    def list_schedules(self) -> List[Schedule]:
        schedules = self.store.list_schedules()
        schedules.extend(self.recurring_store.list())
        return sorted(schedules, key=lambda item: str(item["schedule"]["id"]))

    def list_schedules_bounded(self, max_items: int) -> Dict[str, object]:
        """Return a bounded local schedule inventory without trigger inputs."""

        _validate_local_window(max_items, "schedule list limit")
        local = self.store.list_compact_bounded(max_items)
        recurring = self.recurring_store.list_compact_bounded(max_items)
        # Both stores have already selected at most max_items rows in activity order.
        selected = sorted(local["items"] + recurring["items"], key=_activity_order, reverse=True)[:max_items][::-1]
        counts = Counter(local["status_counts"])
        counts.update(recurring["status_counts"])
        return status_inventory(LOCAL_SCHEDULE_LIST_SCHEMA_VERSION, "schedules", selected,
                                total=sum(counts.values()), counts=dict(counts), limit=max_items)

    def list_dispatches(self, schedule_id: str = "") -> List[Dict[str, object]]:
        return self.recurring_store.list_dispatches(schedule_id=schedule_id)

    def list_dispatches_bounded(
        self, max_items: int, schedule_id: str = ""
    ) -> Dict[str, object]:
        """Return a bounded local dispatch inventory with no trigger payloads."""

        _validate_local_window(max_items, "schedule dispatch list limit")
        bounded = self.recurring_store.list_dispatches_bounded(
            max_items, schedule_id=schedule_id
        )
        dispatches = [_compact_dispatch(record) for record in bounded["items"]]
        return status_inventory(LOCAL_SCHEDULE_DISPATCH_LIST_SCHEMA_VERSION, "dispatches", dispatches,
                                total=int(bounded["total"]), counts=dict(bounded["status_counts"]),
                                limit=max_items, schedule_id=str(schedule_id))

    def review_uncertain_dispatch(
        self,
        dispatch_id: str,
        *,
        expected_completed_at: str,
        outcome: str,
    ) -> Dict[str, object]:
        """Record one local operator review while preserving uncertain status."""

        review, _changed = self.recurring_store.review_uncertain_dispatch_with_result(
            dispatch_id,
            expected_completed_at=expected_completed_at,
            outcome=outcome,
        )
        return review

    def get_dispatch_review(self, dispatch_id: str) -> Dict[str, object]:
        """Read one local operator review from the recurring dispatch ledger."""

        return self.recurring_store.get_dispatch_review(dispatch_id)

    def set_recurring_enabled(self, schedule_id: str, enabled: bool) -> Schedule:
        return self.recurring_store.set_enabled(schedule_id, enabled)

    def list_due_schedules(self, now: str, max_items: int = None) -> List[Schedule]:
        now_at = _due_time(now, max_items)
        due = (item for item in self.store.definitions(ordered=max_items is None) if _is_due(item, now_at))
        if max_items is None:
            return list(due)
        return heapq.nsmallest(max_items, due, key=lambda item: (item["schedule"]["run_at"], item["schedule"]["id"]))

    def run_due(
        self,
        now: str,
        lease_now_epoch: float = None,
        max_items: int = None,
    ) -> ScheduleRunResult:
        now_at = _due_time(now, max_items)
        dispatcher = RecurringScheduleDispatcher(
            self.state_dir, credential_provider=self.credential_provider, lease_seconds=60, storage=self.storage,
        )
        if not dispatcher.try_acquire(now_epoch=lease_now_epoch):
            raise SchedulerLeaseError("scheduler lease is held by another dispatcher")
        one_shot = []
        lease_keeper = _ManualSchedulerLease(dispatcher, lease_now_epoch)
        try:
            lease_keeper.start()
            dispatcher.recover_stale_claims(now_epoch=lease_now_epoch, after_acquire=True)
            lease_keeper.ensure_owned()
            for schedule in self.list_due_schedules(now_at, max_items=max_items):
                lease_keeper.ensure_owned()
                response = self.control_plane.trigger_workflow(_trigger_request(schedule))
                meta = {**schedule["schedule"], "status": "completed", "last_run_at": now_at,
                        "last_run_id": response["run_id"], "last_trigger_id": response["trigger_id"]}
                # Fence the file publication against the same writer that admits lease takeovers.
                with dispatcher.store._writer() as connection:
                    lease_keeper.ensure_owned(connection)
                    _require_one_shot_key(schedule["trigger"]["idempotency_key"])
                    for field in ("last_run_id", "last_trigger_id"):
                        meta[field] = _optional_text(meta, field)
                    self.store._save_normalized({**schedule, "schedule": meta})
                one_shot.append({**response, "schedule_id": str(meta["id"])})

            processed = len(one_shot)
            result = _dispatch_result(now_at, one_shot)
            remaining = None if max_items is None else max_items - processed
            if remaining != 0:
                lease_keeper.ensure_owned()
                processed += dispatcher._dispatch_into(result, lease_keeper.transaction_epoch(), remaining,
                                                       lease_keeper.admit_trigger, claim_guard=None)
                lease_keeper.ensure_owned()
            if max_items is not None:
                result["window"] = {"max_items": max_items, "processed": processed, "budget_exhausted": processed >= max_items}
            return result
        finally:
            lease_keeper.stop()
            dispatcher.release()


def _dispatch_result(now, runs):
    return {"now": now, "count": len(runs), "skipped": 0, "failures": 0, "runs": runs}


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
                if self.dispatcher.renew(now_epoch=self.transaction_epoch()):
                    continue
            except Exception:
                pass
            self._lost.set()
            return

    def ensure_owned(self, connection=None):
        try:
            epoch = self.transaction_epoch()
            owned = not self._lost.is_set() and (
                self.dispatcher.has_lease(now_epoch=epoch) if connection is None
                else self.dispatcher._owns_lease(connection, epoch)
            )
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

    raw = read_stable_regular_file(path, label="schedule file", max_bytes=MAX_SCHEDULE_FILE_BYTES,
                                   oversized_message=f"schedule file exceeds {MAX_SCHEDULE_FILE_BYTES} bytes",
                                   owner_only=False, follow_links=True, preserve_os_errors=True)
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

    schedule = definition.get("schedule")
    if not isinstance(schedule, dict):
        raise ValueError("schedule must be a JSON object")
    schedule_id = _safe_schedule_id(_required_text(schedule, "id"))
    state = {"id": schedule_id, **_workflow_target(schedule)}
    run_at = _start_timestamp(schedule, "run_at")
    enabled = _schedule_enabled(schedule)
    status = _optional_text(schedule, "status") or ("pending" if enabled else "disabled")
    if status not in {"pending", "completed", "disabled"}:
        raise ValueError("schedule.status must be pending, completed, or disabled")
    state.update(run_at=run_at, enabled=enabled, status=status)

    trigger = definition.get("trigger")
    if trigger is None:
        trigger = {}
    if not isinstance(trigger, dict):
        raise ValueError("schedule trigger must be a JSON object")
    trigger_input = trigger.get("input")
    if trigger_input is None:
        trigger_input = {}
    if not isinstance(trigger_input, dict):
        raise ValueError("schedule trigger input must be a JSON object")
    key = _optional_text(trigger, "idempotency_key") if persisted else trigger.get("idempotency_key")
    if key is None or key == "":
        key = f"{schedule_id}:{run_at}"
    if not persisted:
        _require_one_shot_key(key)
    inputs = normalize_trigger_input(trigger_input, "schedule trigger input")
    for field in ("last_run_at", "last_run_id", "last_trigger_id"):
        state[field] = _optional_text(schedule, field)
    source = _schedule_source(schedule_id, _optional_text(trigger, "source"))
    return _dispatch_definition(schema_version, state, source, key, inputs)


def _require_one_shot_key(key):
    if not valid_trigger_idempotency_key(key):
        raise ScheduleTriggerKeyError(
            f"trigger.idempotency_key must use 1-{MAX_IDEMPOTENCY_KEY_BYTES} ASCII letters, digits, "
            "_, ., :, +, or -; set an explicit key if the schedule ID cannot be used"
        )


def _validate_local_window(value: object, label: str) -> None:
    validate_limit(value, MAX_LOCAL_SCHEDULE_LIST_ITEMS, label)


def _validate_dispatch_limit(value: object) -> None:
    if value is not None:
        validate_limit(value, MAX_SCHEDULE_RUN_DUE_ITEMS, "schedule run limit")


def _due_time(now, max_items):
    now_at = _normalize_timestamp(now, "now")
    _validate_dispatch_limit(max_items)
    return now_at


def _activity_order(row):
    return row["last_activity_at"], row["schedule_id"], row["kind"]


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
    times = ("last_run_at", "last_scheduled_for", "next_run_at", "run_at", "starts_at")
    fields = ("workflow_id", "status", "missed_run_policy", "last_run_id", "last_trigger_id", *times)
    row = {key: _optional_text(meta, key) for key in fields}
    return {
        **row, **calendar_fields(meta), "kind": kind,
        "schedule_id": _optional_text(meta, "id"),
        "workflow_version": _optional_text(meta, "version"),
        "last_activity_at": next((row[key] for key in times if row[key]), ""),
        "enabled": bool(meta.get("enabled", False)),
        "interval_seconds": _non_negative_int(meta.get("interval_seconds", 0)),
    }


def _compact_recurring_summary(row) -> Dict[str, object]:
    """Convert one durable recurring summary row to the public compact shape."""

    fields = ("schedule_id", *_SCHEDULE_FIELDS)
    raw = dict(zip(fields, row[:len(fields)], strict=True))
    result = {name: str(value) for name, value in raw.items()}
    result.update(kind="recurring", enabled=bool(raw["enabled"]), run_at="", last_run_at="",
                  interval_seconds=max(0, int(raw["interval_seconds"])))
    result.update(_calendar_projection(row))
    return result


def _calendar_projection(row):
    return dict(zip(_CALENDAR_FIELDS, row[-4:], strict=True)) if row[-4] is not None else {}


def _compact_dispatch(record: object) -> Dict[str, object]:
    if not isinstance(record, dict):
        raise ValueError("schedule dispatch record must be an object")
    fields = {key: _optional_text(record, key) for key in (*DISPATCH_ID_FIELDS, *DISPATCH_RESULT_FIELDS)}
    return {**fields, "coalesced_occurrences": _non_negative_int(record.get("coalesced_occurrences", 0))}


def _trigger_request(schedule: Schedule, scheduled_for: Optional[str] = None) -> Dict[str, object]:
    """One-shot completion reuses this definition after dispatch. Recurring requests own their decoded row."""
    schedule_meta = schedule["schedule"]
    trigger = schedule["trigger"]
    key = str(trigger["idempotency_key"]) if scheduled_for is None else f"{trigger['idempotency_key_prefix']}:{scheduled_for}"
    return {
        "workflow_id": str(schedule_meta["workflow_id"]),
        "version": str(schedule_meta["version"]),
        "source": str(trigger["source"]),
        "idempotency_key": key,
        "input": copy.deepcopy(trigger["input"]) if scheduled_for is None else trigger["input"],
    }


def _is_due(schedule: Schedule, now_at: str) -> bool:
    meta = schedule["schedule"]
    # File admission normalizes run_at to the same fixed-width UTC key as the due index.
    return meta["enabled"] and meta["status"] != "completed" and not meta["last_run_id"] and meta["run_at"] <= now_at


_WHOLE_UTC_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:Z|\+00:00)")


def _normalize_timestamp(value: str, field: str, *, require_zone=False) -> str:
    try:
        text = str(value)
        if _WHOLE_UTC_TIMESTAMP.fullmatch(text):
            # The shape is canonical; still validate the Gregorian calendar date.
            datetime.fromisoformat(text[:19])
            return text[:19] + "+00:00" if text.endswith("Z") else text
        parsed = _parse_timestamp(text, assume_utc=not require_zone)
    except ValueError as error:
        raise ValueError(f"{field} must be an ISO-8601 timestamp: {error}") from error
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.isoformat("T", "seconds")


def _parse_timestamp(value: str, *, assume_utc=True) -> datetime:
    text = str(value)
    if assume_utc and not text.strip():
        raise ValueError("empty timestamp")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc) if assume_utc else parsed
    return parsed.astimezone(timezone.utc)


def _schedule_source(schedule_id: str, source: str) -> str:
    base = f"local-schedule:{schedule_id}"
    if source == base or source.startswith(f"{base}:"):
        return source
    return base if not source else f"{base}:{source}"


def _required_text(schedule, field):
    return recurring.checked_field(recurring.Text, schedule.get(field), f"schedule.{field} is required")


def _workflow_target(schedule):
    return {key: _required_text(schedule, key) for key in ("workflow_id", "version")}


def _start_timestamp(schedule, field):
    return _normalize_timestamp(_required_text(schedule, field), f"schedule.{field}", require_zone=field == "starts_at")


def _schedule_enabled(schedule):
    return recurring.checked_field(bool, schedule.get("enabled", True), "schedule.enabled must be a boolean")


def _dispatch_definition(version, state, source, key, inputs):
    """Keep the workflow target, cursor and idempotency template together in persisted definitions."""
    key_field = "idempotency_key" if version == SCHEDULE_SCHEMA_VERSION else "idempotency_key_prefix"
    return {"schema_version": version, "schedule": state, "trigger": {"source": source, key_field: key, "input": inputs}}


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


def _decode_dispatch_record(row, dispatch_id):
    if row is None:
        raise ValueError(f"recurring dispatch not found: {dispatch_id}")
    record = json.loads(str(row[0]))
    if not isinstance(record, dict):
        raise ValueError("recurring dispatch record is invalid")
    return record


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
    return recurring.checked_field(recurring.Identifier, str(schedule_id),
                                   "schedule.id may only contain letters, numbers, '-', '_', and '.'")


def _expected_schedule_cursor(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected_next_run_at must be an ISO-8601 timestamp")
    return _normalize_aware_timestamp(value, "expected_next_run_at")


def _stored_schedule(connection, schedule_id, *, cursor=None, revision=None, action="", required=True):
    # Compare the guards against the same definition used to build the edit.
    # An ordinary lookup does not need to visit the revisions table.
    if revision is None:
        query = "select definition_json from recurring_schedules where schedule_id = ?"
    else:
        query = (
            "select definition_json, revision from recurring_schedules "
            "left join recurring_schedule_revisions using(schedule_id) where schedule_id = ?"
        )
    row = connection.execute(query, (schedule_id,)).fetchone()
    if row is None:
        if required:
            raise ValueError(f"recurring schedule not found: {schedule_id}")
        return None
    definition = _load_recurring_definition(row[0], schedule_id)
    if cursor is not None and definition["schedule"]["next_run_at"] != cursor:
        raise ValueError(f"recurring schedule {action} precondition failed")
    if revision is not None:
        validate_recurring_schedule_revision(revision)
        if row[1] != revision:
            raise ScheduleRevisionConflict("recurring schedule revision precondition failed")
    return definition


def _retain_dispatch_progress(candidate, existing):
    for field in ("next_run_at", "last_scheduled_for", "last_run_id", "last_trigger_id"):
        candidate["schedule"][field] = existing["schedule"][field]


class RecurringScheduleStore(SQLWorkspaceStore):
    """Persist recurring definitions, dispatch records, and the global lease in SQLite."""

    def __init__(self, state_dir: Path, *, storage="sqlite"):
        self.state_dir = Path(state_dir)
        self.changed = threading.Event()
        self._armed_timer = _UNARMED
        self.timer_listening = None
        self.distributed = getattr(storage, "name", None) == "postgres"
        if self.distributed:
            self.db_path = self._connections = storage
            return
        self.db_path = runtime_database(self.state_dir, "scheduler.sqlite3", initialize=True)
        self._connections = SQLiteRuntimeConnections(self.db_path)
        with self._connection() as connection:
            self.initialize_schema(connection)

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
            existing = _stored_schedule(connection, schedule_id, required=False)
            if existing is not None:
                # Creation compares author-controlled fields. An admitted
                # dispatch may already have advanced the cursor before retry.
                _retain_dispatch_progress(normalized, existing)
                if _same_schedule_definition(existing, normalized):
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
        expected = _expected_schedule_cursor(expected_next_run_at)
        if not isinstance(definition, dict):
            raise ValueError("recurring schedule definition must be a JSON object")
        raw_schedule = definition.get("schedule")
        if not isinstance(raw_schedule, dict) or "enabled" not in raw_schedule:
            raise ValueError("recurring schedule update requires schedule.enabled")
        normalized = normalize_recurring_schedule_definition(definition)
        if str(normalized["schedule"]["id"]) != normalized_id:
            raise ValueError("recurring schedule definition id does not match path")
        def replace(existing):
            _retain_dispatch_progress(normalized, existing)
            return _changed_schedule_definition(existing, normalized)

        return self._edit(normalized_id, expected, expected_revision, operation_id, lease_guard, "update", replace)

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
        expected = _expected_schedule_cursor(expected_next_run_at)
        if not isinstance(patch, dict) or not patch:
            raise ValueError("recurring schedule patch must contain at least one field")
        unknown = set(patch) - SCHEDULE_PATCH_FIELDS
        if unknown:
            raise ValueError(
                "recurring schedule patch has unknown fields: "
                + ", ".join(sorted(unknown))
            )
        def merge(existing):
            meta = {**existing["schedule"], **patch}
            if "enabled" in patch:
                meta["status"] = "active" if meta["enabled"] else "disabled"
            # _stored_schedule has already admitted this trigger in the same transaction.
            effective = _recurring_fields({**existing, "schedule": meta}, persisted=True)
            effective["trigger"] = existing["trigger"]
            if effective["schedule"]["enabled"]:
                validate_recurring_key_prefix(effective["trigger"]["idempotency_key_prefix"])
            return _changed_schedule_definition(existing, effective)

        return self._edit(normalized_id, expected, expected_revision, operation_id, lease_guard, "patch", merge)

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
        expected = _expected_schedule_cursor(expected_next_run_at)
        def repair(definition):
            previous = definition["trigger"]["idempotency_key_prefix"]
            if previous != prefix and _valid_recurring_key_prefix(previous):
                raise ScheduleKeyRepairConflict("recurring schedule key prefix is already usable")
            definition["trigger"]["idempotency_key_prefix"] = prefix
            return definition, previous != prefix

        return self._edit(schedule_id, expected, expected_revision, operation_id, lease_guard, "patch", repair)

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
        expected = _expected_schedule_cursor(expected_next_run_at)
        with self._operator_write(lease_guard) as connection:
            if expected_revision is not None:
                validate_recurring_schedule_revision(expected_revision)
            tombstone = connection.execute(
                "select 1 from recurring_schedule_tombstones where schedule_id = ?",
                (normalized_id,),
            ).fetchone()
            if tombstone is not None:
                return False
            existing = _stored_schedule(connection, normalized_id, cursor=expected, revision=expected_revision, action="delete")
            current_schedule = existing["schedule"]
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
            timer_written(connection)
            connection.execute("delete from recurring_schedule_revisions where schedule_id = ?", (normalized_id,))
            connection.execute(
                "delete from recurring_schedules where schedule_id = ?",
                (normalized_id,),
            )
        return True

    def get_edit_state(self, schedule_id: str) -> Optional[Dict[str, object]]:
        """Read redacted configuration and both guards from one SQLite snapshot."""
        schedule_id = _safe_schedule_id(schedule_id)
        with self._read_connection() as connection:
            row = connection.execute(
                """
                select d.schedule_id,
                       case when length(cast(s.workflow_id as blob)) <= 4096 then s.workflow_id end,
                       case when length(cast(s.workflow_version as blob)) <= 4096 then s.workflow_version end,
                       s.status, s.enabled,
                       s.starts_at, s.next_run_at, s.interval_seconds, s.missed_run_policy, r.revision, c.cron, c.timezone, c.jitter_seconds, c.concurrency_policy
                from recurring_schedules d
                left join recurring_schedule_summaries s using (schedule_id)
                left join recurring_schedule_revisions r using (schedule_id)
                left join schedule_calendars c using (schedule_id)
                where d.schedule_id = ?
                """,
                (schedule_id,),
            ).fetchone()
        if row is None:
            return None
        report = dict(zip(("schedule_id", "workflow_id", "workflow_version", "status", "enabled",
                           "starts_at", "next_run_at", "interval_seconds", "missed_run_policy", "revision"), row[:10], strict=True))
        report.update(_calendar_projection(row))
        validate_recurring_schedule_revision(report["revision"])
        if report["enabled"] not in (0, 1):
            raise ValueError("recurring schedule edit state is invalid")
        report["enabled"] = bool(report["enabled"])
        return {"schema_version": RECURRING_SCHEDULE_EDIT_STATE_SCHEMA_VERSION, **report}

    def get(self, schedule_id: str) -> Schedule:
        with self._connection() as connection:
            return _stored_schedule(connection, str(schedule_id))

    def get_update_receipt(self, operation_id: str) -> Optional[Dict[str, object]]:
        """Read a recent outcome without reading the definition or acquiring a lease."""
        validate_recurring_schedule_update_operation_id(operation_id)
        with self._read_connection() as connection:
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

    def _list_rows(self, query, parameters, decode):
        with self._connection() as db, read_rows(db, query, parameters) as rows:
            return [decode(*row) for row in rows]

    def list(self) -> List[Schedule]:
        return self._list_rows("select definition_json, schedule_id from recurring_schedules order by schedule_id",
                               (), _load_recurring_definition)

    def list_bounded(self, max_items: int) -> Dict[str, object]:
        """Return the selected full definitions, with counts for the complete population."""
        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items <= 0:
            raise ValueError("max_items must be a positive integer")
        return self._inventory(max_items, ("active", "disabled", "other"),
                               "select definition_json, schedule_id from recurring_schedules order by schedule_id desc",
                               lambda row: _load_recurring_definition(*row))

    def list_compact_bounded(self, max_items: int) -> Dict[str, object]:
        """Read a bounded value-free projection without parsing trigger input."""
        _validate_local_window(max_items, "schedule list limit")
        columns = ", ".join((*_SCHEDULE_FIELDS, *_CALENDAR_FIELDS))
        return self._inventory(max_items, _SCHEDULE_STATUSES,
                               f"select schedule_id, {columns} from recurring_schedule_summaries "
                               "left join schedule_calendars using (schedule_id) order by last_activity_at desc, schedule_id desc",
                               _compact_recurring_summary)

    def _inventory(self, limit, buckets, query, decode):
        with self._connection() as db, read_snapshot(db):
            counts = count_statuses(db, "recurring_schedule_summaries", buckets=buckets)
            rows = db.execute(query + " limit ?", (limit,)).fetchall()
        return {
            "items": [decode(row) for row in reversed(rows)],
            "total": sum(counts.values()),
            "status_counts": counts,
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
        expected = _expected_schedule_cursor(expected_next_run_at) if expected_next_run_at is not None else None
        def set_mode(definition):
            if enabled:
                validate_recurring_key_prefix(definition["trigger"]["idempotency_key_prefix"])
            meta = definition["schedule"]
            changed = bool(meta.get("enabled", False)) != enabled
            if changed:
                meta.update(enabled=enabled, status="active" if enabled else "disabled")
            return definition, changed

        return self._edit(normalized_id, expected, expected_revision, operation_id, lease_guard, "action", set_mode)

    def _edit(self, schedule_id, cursor, revision, operation, guard, action, update):
        """Fence the cursor and revision, then commit the definition, projections and receipt together."""
        with self._operator_write(guard, operation_id=operation) as db:
            existing = _stored_schedule(db, schedule_id, cursor=cursor, revision=revision, action=action)
            definition, changed = update(existing)
            result_revision = revision
            if changed:
                _update_recurring_definition(db, definition)
                result_revision = _rotate_recurring_revision(db, schedule_id)
            if operation is not None:
                _record_recurring_schedule_update_receipt(db, operation, schedule_id, revision, result_revision, changed)
            return definition, changed

    def list_dispatches(self, schedule_id: str = "") -> List[Dict[str, object]]:
        scope = " where schedule_id = ?" if schedule_id else ""
        return self._list_rows("select record_json from schedule_dispatches" + scope + " order by scheduled_for, dispatch_id",
                               (str(schedule_id),) if schedule_id else (), lambda raw: json.loads(str(raw)))

    def list_dispatches_bounded(
        self, max_items: int, schedule_id: str = ""
    ) -> Dict[str, object]:
        """Return bounded recent dispatch records and aggregate status counts."""

        page = self.list_dispatches_page(max_items, schedule_id=str(schedule_id))
        return {key: page[key] for key in ("items", "total", "status_counts")}

    def list_dead_letters(self, max_items: int = 100, schedule_id: str = "") -> List[Dict[str, object]]:
        """Project unacknowledged trigger failures from the durable dispatch ledger."""
        _validate_local_window(max_items, "dead-letter list limit")
        scope = "and schedule_id = ?" if schedule_id else ""
        parameters = (_safe_schedule_id(schedule_id), max_items) if schedule_id else (max_items,)
        with self._connection() as db:
            return [_compact_dispatch(json.loads(raw)) for (raw,) in db.execute(
                "select record_json from schedule_dispatches d where status = 'failed' "
                f"{scope} and not exists (select 1 from schedule_dead_letter_acks a where a.dispatch_id=d.dispatch_id) "
                "order by scheduled_for desc, dispatch_id desc limit ?", parameters,
            )]

    def acknowledge_dead_letter(self, dispatch_id: str) -> Dict[str, object]:
        """Idempotently remove a failure from the DLQ while retaining its ledger row."""
        key = _safe_dispatch_id(dispatch_id)
        with self._writer() as db:
            if not db.execute(
                "select 1 from schedule_dispatches where dispatch_id=? and status='failed'", (key,),
            ).fetchone():
                raise ValueError("failed dispatch not found")
            changed = db.execute(
                "insert into schedule_dead_letter_acks values(?,?) on conflict(dispatch_id) do nothing",
                (key, _utc_now()),
            ).rowcount == 1
            at, = db.execute(
                "select acknowledged_at from schedule_dead_letter_acks where dispatch_id=?", (key,),
            ).fetchone()
        return {"dispatch_id": key, "acknowledged_at": at, "changed": changed}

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
        with self._connection() as connection:
            return status_page(
                connection, table="schedule_dispatches", columns="record_json",
                order=("scheduled_for", "dispatch_id"), limit=max_items,
                before=(before_scheduled_for, before_dispatch_id), label="dispatch",
                filters=(("schedule_id", schedule_id),), decode=lambda row: json.loads(str(row[0])),
                buckets=DISPATCH_STATUSES,
            )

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
        conclusion = {
            "expected_completed_at": _validate_dispatch_review_timestamp(expected_completed_at, "expected_completed_at"),
            "outcome": _validate_dispatch_review_outcome(outcome),
        }
        with self._operator_write(lease_guard) as connection:
            row = connection.execute(_DISPATCH_RECORD, (normalized_id,)).fetchone()
            record = _decode_dispatch_record(row, normalized_id)
            if str(record.get("status", "")) != "uncertain":
                raise ValueError("recurring dispatch is not uncertain")
            if str(record.get("completed_at", "")) != conclusion["expected_completed_at"]:
                raise ValueError("recurring dispatch review precondition failed")
            existing = record.get("review")
            if existing is not None:
                same = isinstance(existing, dict) and all(
                    str(existing.get(field, "")) == value for field, value in conclusion.items()
                )
                if same and isinstance(existing.get("reviewed_at"), str) and existing["reviewed_at"]:
                    return _dispatch_review_projection(record, changed=False), False
                raise ValueError("recurring dispatch review already exists")
            record["review"] = {**conclusion, "reviewed_at": _utc_now()}
            connection.execute(
                "update schedule_dispatches set record_json = ? where dispatch_id = ?",
                (_json_text(record), normalized_id),
            )
        return _dispatch_review_projection(record, changed=True), True

    def get_dispatch_review(self, dispatch_id: str) -> Dict[str, object]:
        """Read one persisted operator review without exposing raw record data."""
        normalized_id = _safe_dispatch_id(dispatch_id)
        with self._connection() as connection:
            row = connection.execute(_DISPATCH_RECORD, (normalized_id,)).fetchone()
        record = _decode_dispatch_record(row, normalized_id)
        if not isinstance(record.get("review"), dict):
            raise ValueError("recurring dispatch review not found")
        return _dispatch_review_projection(record, changed=False)

    def lookup_dispatch_trigger_binding(self, dispatch_id: str) -> Optional[Tuple[str, str]]:
        """Read the private claim-time scope without loading any trigger input."""
        normalized = _safe_dispatch_id(dispatch_id)
        with self._read_connection() as connection:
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

    @staticmethod
    def initialize_schema(connection):
        connection.execute("begin immediate")
        schema.install(connection, schema.SCHEDULES)
        connection.execute("insert or ignore into schedule_changes values(1, 0)")
        _initialize_recurring_revisions(connection)
        removed = connection.execute(
            "delete from recurring_schedule_summaries where schedule_id not in (select schedule_id from recurring_schedules)"
        )
        if removed.rowcount:
            timer_written(connection)
        rows = connection.execute(
            "select d.schedule_id, d.definition_json from recurring_schedules d left join recurring_schedule_summaries s "
            "using (schedule_id) where s.schedule_id is null order by d.schedule_id"
        )
        for schedule_id, raw_definition in rows:
            try:
                definition = _load_recurring_definition(raw_definition, schedule_id)
            except (TypeError, ValueError) as error:
                raise ValueError("SQLite recurring schedule is not valid JSON") from error
            _upsert_recurring_schedule_summary(connection, definition)

    def next_enabled_at(self, *, arm_timer=False) -> Optional[float]:
        """Remember the exact index head when the service arms its timer, including an empty queue."""
        with self._connection() as connection:
            row = connection.execute(_NEXT_ENABLED).fetchone()
        if arm_timer:
            self._armed_timer = row
        return _parse_timestamp(row[0]).timestamp() if row else None

    def _timer_moved(self, db):
        # Historical writers and repaired projections can move the head without a revision update.
        listening = self.timer_listening
        return (self._armed_timer is not _UNARMED and (listening is None or not listening.is_set())
                and self._armed_timer != db.execute(_NEXT_ENABLED).fetchone())

    def _read_connection(self):
        return self._connections.connection() if self.distributed else sqlite_connection(self.db_path, mode="ro")

    def _connection(self):
        return self._connections.connection()

    @contextmanager
    def _operator_write(
        self, lease_guard: Optional[Callable[[sqlite3.Connection], None]], *, operation_id: Optional[str] = None,
    ):
        with self._writer() as connection:
            if lease_guard is not None:
                lease_guard(connection)
            if operation_id is not None and connection.execute(
                "select 1 from recurring_schedule_update_receipts where operation_id = ?", (operation_id,),
            ).fetchone() is not None:
                raise ScheduleUpdateOperationConflict("recurring schedule update operation already recorded")
            before = connection.total_changes
            yield connection
            changed = connection.total_changes != before
            if changed:
                connection.execute("update schedule_changes set revision = revision + 1 where singleton = 1")
        if changed:
            self.changed.set()


class _SchedulerLease:
    """Own the shared SQLite scheduler lease without initializing run execution."""

    LEASE_NAME = "recurring-dispatcher"

    def __init__(self, state_dir: Path, *, owner_id: str = "", lease_seconds: int = 10, storage="sqlite"):
        self.state_dir = Path(state_dir)
        self.store = RecurringScheduleStore(self.state_dir, storage=storage)
        self.owner_id = str(owner_id or f"owner_{secrets.token_hex(8)}")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds < 2:
            raise ValueError("scheduler lease_seconds must be an integer of at least 2")
        self.lease_seconds = lease_seconds

    def try_acquire(self, now_epoch: Optional[float] = None) -> bool:
        with self.store._writer() as db:
            now = _scheduler_epoch(now_epoch)
            return db.execute(_ACQUIRE_LEASE, (self.LEASE_NAME, self.owner_id, now + self.lease_seconds, now)).rowcount == 1

    def renew(self, now_epoch: Optional[float] = None) -> bool:
        tracker = self.store.timer_listening
        track = getattr(tracker, "renew_lease", None)
        generation = tracker.generation if track else None
        with self.store._writer() as db:
            now = _scheduler_epoch(now_epoch)
            args = (now + self.lease_seconds, self.LEASE_NAME, self.owner_id, now)
            update = "update scheduler_leases set expires_at=? where lease_name=? and owner_id=? and expires_at>?"
            if track and not tracker.stopped:
                held, stamp = track(db, update, args)
            else:
                held, stamp = db.execute(update, args).rowcount == 1, None
            wake = held and self.store._timer_moved(db)
        if track and stamp is not None:
            tracker.observe(stamp, generation, args[0])
        if wake:
            self.store.changed.set()
        return held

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
        row = connection.execute("select owner_id, expires_at from scheduler_leases where lease_name=?",
                                 (self.LEASE_NAME,)).fetchone()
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
        storage="sqlite",
    ):
        super().__init__(state_dir, owner_id=owner_id, lease_seconds=lease_seconds, storage=storage)
        try:
            self.control_plane = LocalControlPlane(
                self.state_dir, storage=storage, credential_provider=credential_provider,
                connector_runtime=connector_runtime, execution_owner=self.owner_id,
            )
        except BaseException:
            if not self.store.distributed:
                with suppress(Exception):
                    self.store._connections.close()
            raise

    def claim_due(
        self, now: str, now_epoch: Optional[float] = None, max_items: int = None,
    ) -> List[Dict[str, object]]:
        now_at = _due_time(now, max_items)
        return [record for record, _, _ in self._claim_due_with_bindings(now_at, now_epoch, max_items=max_items)]

    def _claim_due_with_bindings(
        self, now_at: str, now_epoch: Optional[float], max_items: int = None, *,
        claim_guard: Optional[Callable[[], None]] = None, enqueue=False,
    ) -> List[Tuple[Dict[str, object], str, str]]:
        with self.store._connection() as connection:
            probe = connection.execute(_DUE_PROBE, (now_at, self.LEASE_NAME)).fetchone()
            if probe is None or not probe[2]:
                if claim_guard is not None:
                    claim_guard()
                if probe is None or probe[0] != self.owner_id or probe[1] <= _scheduler_epoch(now_epoch):
                    raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")
                return []
            # Re-read the eligible set and lease after taking the writer.
            # Sorting the eligible ids preserves the public batch order.
            connection.execute("begin immediate")
            if claim_guard is not None:
                claim_guard()
            now_value = _scheduler_epoch(now_epoch)
            if not self._owns_lease(connection, now_value):
                raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")
            current_at = _parse_timestamp(now_at)
            claimed = []
            with read_rows(connection, _DUE_DEFINITIONS, (now_at,), batch_size=max_items) as rows:
                for schedule_id, raw_definition in rows:
                    definition = _load_recurring_definition(raw_definition, schedule_id)
                    schedule = definition["schedule"]
                    if not schedule["enabled"] or schedule["status"] != "active":
                        continue
                    next_at = _parse_timestamp(str(schedule["next_run_at"]))
                    if next_at > current_at:
                        continue
                    if "cron" in schedule:
                        from .scheduler.cron import due_window, jitter_offset

                        offset = jitter_offset(schedule)
                        latest_at, future_at, due_count = due_window(
                            schedule["cron"], schedule["timezone"], next_at - offset, current_at - offset,
                        )
                        latest_at += offset
                        future_at += offset
                    else:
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
                    inserted = connection.execute(
                        "insert into schedule_dispatches(dispatch_id, schedule_id, scheduled_for, status, "
                        "owner_id, claim_expires_at, record_json) values (?, ?, ?, ?, ?, ?, ?) "
                        "on conflict(schedule_id,scheduled_for) do nothing",
                        (record["dispatch_id"], schedule_id, scheduled_for, status,
                         self.owner_id, record["claim_expires_at"], _json_text(record)),
                    )
                    if not inserted.rowcount:
                        continue
                    fingerprint = ""
                    if status == "claimed":
                        request = _trigger_request(definition, scheduled_for)
                        fingerprint = trigger_request_fingerprint(request)
                        connection.execute(
                            """
                            insert into dispatch_trigger_bindings (dispatch_id, workflow_id, request_fingerprint)
                            values (?, ?, ?)
                            """,
                            (record["dispatch_id"], request["workflow_id"], fingerprint),
                        )
                        if enqueue:
                            # The schedule cursor, fingerprint and queued job commit together, including in split layouts.
                            connection.execute("insert into schedule_jobs(dispatch_id,concurrency_policy) values(?,?)",
                                               (record["dispatch_id"], schedule.get("concurrency_policy", "allow")))
                    schedule["next_run_at"] = next_run_at
                    schedule["last_scheduled_for"] = scheduled_for
                    _update_recurring_definition(connection, definition)
                    claimed.append((record, fingerprint, schedule.get("concurrency_policy", "allow")))
                    if max_items is not None and len(claimed) >= max_items:
                        break
            if claimed:
                if now_epoch is None:
                    self.require_current_lease(connection)
                if claim_guard is not None:
                    claim_guard()
        return claimed

    def enqueue_due(self, now, *, max_items, claim_guard):
        claims = self._claim_due_with_bindings(_due_time(now, max_items), None, max_items,
                                               claim_guard=claim_guard, enqueue=True)
        return any(record["status"] == "claimed" for record, _, _ in claims)

    def dispatch_due(
        self, now: str, now_epoch: Optional[float] = None, max_items: int = None, admit_trigger=None, *,
        claim_guard: Optional[Callable[[], None]] = None,
    ) -> ScheduleRunResult:
        _validate_dispatch_limit(max_items)
        result = _dispatch_result(_normalize_timestamp(now, "now"), [])
        processed = self._dispatch_into(result, now_epoch, max_items, admit_trigger, claim_guard)
        if max_items is not None:
            result["processed"] = processed
        return result

    def _dispatch_into(self, result, now_epoch, max_items, admit_trigger, claim_guard):
        """Append each confirmed occurrence to this batch, consuming one slot per durable claim."""
        claims = self._claim_due_with_bindings(result["now"], now_epoch, max_items=max_items, claim_guard=claim_guard)
        admission_closed = False
        for claim, fingerprint, concurrency in claims:
            if claim["status"] == "skipped":
                result["skipped"] += int(claim["coalesced_occurrences"])
                continue
            if admission_closed or (admit_trigger is not None and not admit_trigger()):
                admission_closed = True
                self._finish_claim(claim, "uncertain", error_type="DispatchNotAdmitted")
                continue
            status, response = self.execute_claim(claim, fingerprint, concurrency,
                                                  admit_trigger or (lambda: self.has_lease(now_epoch)))
            if status == "completed":
                result["runs"].append(response)
            elif status == "failed":
                result["failures"] += 1
            elif status == "skipped":
                result["skipped"] += 1
        result["count"] = len(result["runs"])
        return len(claims)

    def execute_claim(self, claim, fingerprint, concurrency, admit_trigger):
        try:
            schedule = self.store.get(str(claim["schedule_id"]))
            request = _trigger_request(schedule, str(claim["scheduled_for"]))
            matches = trigger_request_fingerprint(request) == fingerprint
        except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError):
            self._finish_claim(claim, "uncertain", error_type="DispatchRequestUnavailable")
            return "uncertain", None
        if not matches:
            self._finish_claim(claim, "uncertain", error_type="DispatchRequestChanged")
            return "uncertain", None
        try:
            if concurrency != "allow" and not self._admit_overlap(
                claim, concurrency, admit_trigger,
            ):
                self._finish_claim(claim, "skipped", error_type="ScheduleOverlap")
                return "skipped", None
            response = self.control_plane.trigger_workflow(request)
        except SchedulerLeaseError:
            self._finish_claim(claim, "uncertain", error_type="DispatchNotAdmitted")
            return "uncertain", None
        except Exception as error:
            self._finish_claim(claim, "failed", error_type=type(error).__name__)
            return "failed", None
        self._finish_claim(
            claim,
            "completed",
            run_id=str(response["run_id"]),
            trigger_id=str(response["trigger_id"]),
        )
        identity = ("schedule_id", "scheduled_for", "coalesced_occurrences", "dispatch_id")
        return "completed", {**response, **{key: claim[key] for key in identity}}

    def take_jobs(self, limit, guard):
        """Reserve execution slots under the current scheduler lease, before any external effect."""
        with self.store._writer(guard) as db:
            self.require_current_lease(db)
            rows = db.execute("""
                select d.record_json, d.dispatch_id, d.schedule_id, d.scheduled_for, b.request_fingerprint, j.concurrency_policy
                from schedule_jobs j join schedule_dispatches d using(dispatch_id)
                join dispatch_trigger_bindings b using(dispatch_id)
                where j.started=0 and d.status='claimed' and (j.concurrency_policy='allow' or not exists (
                    select 1 from schedule_dispatches prior join schedule_jobs earlier using(dispatch_id)
                    where prior.schedule_id=d.schedule_id and prior.status='claimed' and prior.scheduled_for<d.scheduled_for))
                order by d.scheduled_for,d.schedule_id limit ?
            """, (limit,)).fetchall()
            jobs = []
            for raw, dispatch_id, schedule_id, scheduled_for, fingerprint, policy in rows:
                record = json.loads(raw)
                if (record["dispatch_id"], record["schedule_id"], record["scheduled_for"]) != (dispatch_id, schedule_id, scheduled_for):
                    raise ValueError("scheduled job identity is inconsistent")
                if record["owner_id"] != self.owner_id:
                    # Only a job with no execution start can move to a successor.
                    record.update(owner_id=self.owner_id, claim_expires_at=time.time() + self.lease_seconds)
                    db.execute("update schedule_dispatches set owner_id=?, claim_expires_at=?, record_json=? where dispatch_id=?",
                               (self.owner_id, record["claim_expires_at"], _json_text(record), dispatch_id))
                db.execute("update schedule_jobs set started=1 where dispatch_id=?", (dispatch_id,))
                jobs.append((record, fingerprint, policy))
            guard()
            self.require_current_lease(db)
        return jobs

    def _admit_overlap(self, claim: Dict[str, object], policy: str, admit) -> bool:
        def require_admission():
            if not admit():
                raise SchedulerLeaseError("scheduler lease was lost during dispatch")

        with ExitStack() as scopes:
            run_path = self.control_plane.executor.store.db_path
            schema = "main"
            if run_path != self.store.db_path:
                scopes.enter_context(sqlite_mode_guard(run_path, read_only=True))
            db = scopes.enter_context(self.store._read_connection())
            if run_path != self.store.db_path:
                db.execute("attach database ? as run_state", (run_path.resolve().as_uri() + "?mode=ro",))
                schema = "run_state"
            bounds = (claim["schedule_id"], claim["scheduled_for"])
            # An earlier owner can lose a run result after an external effect.
            # Only an explicit negative review clears an unknown-effect fence.
            unknown = db.execute(
                "select 1 from schedule_dispatches where schedule_id = ? and scheduled_for < ? "
                "and (status = 'claimed' or (status = 'uncertain' "
                "and coalesce(json_extract(record_json, '$.review.outcome'), '') <> 'effect_not_observed')) limit 1",
                bounds,
            ).fetchone()
            if unknown:
                return False
            # Authenticate ownership using the two immutable trigger bindings.
            # Neither a caller-provided source nor a free-form run id suffices.
            query = f"""
                select distinct r.run_id from {schema}.runs r
                join {schema}.trigger_run_bindings b using (run_id)
                join dispatch_trigger_bindings d on d.request_fingerprint = b.request_fingerprint
                    and d.workflow_id = r.workflow_id
                join schedule_dispatches s using (dispatch_id)
                where s.schedule_id = ? and s.scheduled_for < ?
                    and r.status in ('pending','queued','running','waiting','cancel_requested')
            """
            if policy == "forbid":
                return db.execute(query + " limit 1", bounds).fetchone() is None
            active = db.execute(query, bounds).fetchall()
        all_terminal = True
        for (run_id,) in active:
            require_admission()
            try:
                with self.control_plane.executor.bind_execution_guard(require_admission):
                    state = self.control_plane.cancel_published_run(run_id)
            except SchedulerLeaseError:
                raise
            except ValueError:
                # The run can finish between the active snapshot and the CAS.
                state = self.control_plane.executor.store.get_run_summary(run_id)
            if state["status"] not in ("cancelled", "completed", "failed", "interrupted"):
                all_terminal = False
        if all_terminal:
            require_admission()
        return all_terminal

    def recover_stale_claims(
        self, now_epoch: Optional[float] = None, max_items: int = None, *, after_acquire: bool = False,
    ) -> int:
        """Recover expired claims, or all preexisting claims before activating a newly held lease."""

        _validate_dispatch_limit(max_items)
        with self.store._writer() as connection:
            now_value = _scheduler_epoch(now_epoch)
            if not self._owns_lease(connection, now_value):
                raise SchedulerLeaseError("scheduler lease is not held by this dispatcher")
            # Before activation, no claim can belong to the new generation.
            # The former owner's claim deadline can outlive its global lease.
            recovered = 0
            with _stale_claims(connection, now_value, after_acquire, max_items) as rows:
                for dispatch_id, raw_record in islice(rows, max_items):
                    _write_claim_result(connection, dispatch_id, json.loads(str(raw_record)), "uncertain", _utc_now())
                    recovered += 1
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
        record = dict(claim, run_id=run_id, trigger_id=trigger_id, error_type=error_type)
        completed_at = _utc_now()
        with self.store._writer() as connection:
            if not _write_claim_result(connection, claim["dispatch_id"], record, status, completed_at, owner=self.owner_id):
                return
            if status in ("uncertain", "skipped"):
                # Retain the prior last-run fields when no new run was confirmed.
                return
            definition = _stored_schedule(connection, str(claim["schedule_id"]))
            schedule = definition["schedule"]
            if str(schedule["last_scheduled_for"]) == str(claim["scheduled_for"]):
                schedule["last_run_id"] = run_id
                schedule["last_trigger_id"] = trigger_id
                _update_recurring_definition(connection, definition)

def _write_claim_result(connection, dispatch_id, record, status, completed_at, *, owner=None):
    """Keep ledger status and JSON in sync. Recovery has already fenced the former owner."""
    record["status"] = status
    record["completed_at"] = completed_at
    sql = "update schedule_dispatches set status = ?, record_json = ? where dispatch_id = ?"
    params = (record["status"], _json_text(record), str(dispatch_id))
    if owner is not None:
        sql += " and status = 'claimed' and owner_id = ?"
        params += (owner,)
    changed = connection.execute(sql, params).rowcount == 1
    if changed:
        connection.execute("delete from schedule_jobs where dispatch_id=?", (dispatch_id,))
    return changed


def _valid_recurring_key_prefix(prefix: object) -> bool:
    return recurring.valid_field(recurring.KeyPrefix, prefix)


def validate_recurring_key_prefix(prefix: object) -> None:
    if not _valid_recurring_key_prefix(prefix):
        raise ScheduleTriggerKeyError(
            f"trigger.idempotency_key_prefix must use 1-{MAX_RECURRING_KEY_PREFIX_BYTES} ASCII letters, "
            "digits, _, ., :, or -; set an explicit prefix if the schedule ID cannot be used"
        )


def normalize_recurring_schedule_definition(definition: object, persisted: bool = False) -> Schedule:
    """Admit a schedule definition and take an independent, bounded copy of its trigger input."""
    result = _recurring_fields(definition, persisted)
    trigger = result["trigger"]
    trigger["input"] = normalize_trigger_input(trigger["input"], "recurring schedule trigger input")
    return result


def _recurring_fields(definition, persisted):
    """Normalize schedule and trigger metadata, retaining the supplied input object."""
    if not isinstance(definition, dict):
        raise ValueError("recurring schedule definition must be a JSON object")
    if definition.keys() != recurring.IntervalDefinition.__required_keys__:
        raise ValueError("recurring schedule requires only schema_version, schedule, and trigger")
    schema_version = definition.get("schema_version")
    calendar = schema_version == CRON_SCHEDULE_SCHEMA_VERSION
    if not calendar and schema_version != RECURRING_SCHEDULE_SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {RECURRING_SCHEDULE_SCHEMA_VERSION}")
    schedule = definition.get("schedule")
    trigger = definition.get("trigger")
    if not isinstance(schedule, dict):
        raise ValueError("recurring schedule.schedule must be an object")
    if not isinstance(trigger, dict):
        raise ValueError("recurring schedule.trigger must be an object")
    fields = recurring.CalendarFields if calendar else recurring.IntervalFields
    state_keys = {"status", "next_run_at", "last_scheduled_for", "last_run_id", "last_trigger_id"} if persisted else set()
    unknown_schedule = set(schedule) - fields.__annotations__.keys() - state_keys
    if unknown_schedule:
        raise ValueError(f"recurring schedule.schedule has unknown fields: {sorted(unknown_schedule)}")
    if not fields.__required_keys__.issubset(schedule):
        raise ValueError("recurring schedule.schedule is missing required fields")
    if set(trigger) - recurring.ScheduleTrigger.__annotations__.keys() - ({"source"} if persisted else set()):
        raise ValueError("recurring schedule.trigger has unknown fields")

    schedule_id = _safe_schedule_id(_required_text(schedule, "id"))
    derived_source = f"recurring-schedule:{schedule_id}"
    if persisted and str(trigger.get("source") or "") != derived_source:
        raise ValueError("recurring schedule.trigger source does not match schedule.id")
    interval = schedule.get("interval_seconds")
    if calendar:
        from .scheduler.cron import first_occurrence, jitter_offset, validate_calendar

        options = {**calendar_fields(schedule), "jitter_seconds": schedule.get("jitter_seconds", 0),
                   "concurrency_policy": schedule.get("concurrency_policy", "allow")}
        validate_calendar(options["cron"], options["timezone"], options["jitter_seconds"], options["concurrency_policy"])
    else:
        recurring.checked_field(recurring.Interval, interval, "schedule.interval_seconds must be an integer from 1 through 31536000")
    policy = recurring.checked_field(recurring.MissedRunPolicy, schedule["missed_run_policy"], "schedule.missed_run_policy must be latest or skip")
    enabled = _schedule_enabled(schedule)
    starts_at = _start_timestamp(schedule, "starts_at")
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
    cursor = schedule.get("next_run_at")
    if not cursor and calendar:
        cursor = _format_timestamp(first_occurrence(schedule["cron"], schedule["timezone"], _parse_timestamp(starts_at)) + jitter_offset(schedule))
    next_run_at = _normalize_aware_timestamp(str(cursor or starts_at), "schedule.next_run_at")
    last_scheduled_for = str(schedule.get("last_scheduled_for") or "")
    if last_scheduled_for:
        last_scheduled_for = _normalize_aware_timestamp(last_scheduled_for, "schedule.last_scheduled_for")
    state = {
        "id": schedule_id, **_workflow_target(schedule), "starts_at": starts_at,
        **(options if calendar else {"interval_seconds": interval}),
        "missed_run_policy": policy, "enabled": enabled, "status": status,
        "next_run_at": next_run_at, "last_scheduled_for": last_scheduled_for,
        **{field: str(schedule.get(field) or "") for field in ("last_run_id", "last_trigger_id")},
    }
    return _dispatch_definition(schema_version, state, derived_source, prefix, input_value)


def _same_schedule_definition(existing, candidate):
    # Compare metadata first. A redacted patch retains the exact admitted trigger.
    # Canonical JSON distinguishes booleans, integers and floats in full replacements.
    for key in ("schema_version", "schedule", "trigger"):
        left, right = existing[key], candidate[key]
        if left is not right and _json_text(left) != _json_text(right):
            return False
    return True


def _changed_schedule_definition(existing, candidate):
    old, new = existing["schedule"], candidate["schedule"]
    if old.get("jitter_seconds", 0) != new.get("jitter_seconds", 0):
        from .scheduler.cron import jitter_offset

        new["next_run_at"] = _format_timestamp(
            _parse_timestamp(old["next_run_at"]) - jitter_offset(old) + jitter_offset(new)
        )
    return candidate, not _same_schedule_definition(existing, candidate)


def _stale_claims(connection, now_epoch, after_acquire, max_items):
    query = ("select dispatch_id, record_json from schedule_dispatches d where status = 'claimed' "
             "and not exists(select 1 from schedule_jobs j where j.dispatch_id=d.dispatch_id and j.started=0)")
    return read_rows(connection, query if after_acquire else query + " and claim_expires_at <= ?",
                     () if after_acquire else (now_epoch,), batch_size=max_items)


def _load_recurring_definition(value: object, schedule_id: str) -> Schedule:
    definition = normalize_recurring_schedule_definition(json.loads(str(value)), persisted=True)
    if definition["schedule"]["id"] != schedule_id:
        raise ValueError("recurring schedule definition identity is inconsistent")
    return definition


def _normalize_aware_timestamp(value: str, field: str) -> str:
    return _normalize_timestamp(value, field, require_zone=True)


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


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
    from .domain.mutations import ScheduleUpdateReceipt
    try:
        return ScheduleUpdateReceipt.model_validate(report).operation_id == operation_id
    except ValueError:
        return False


def valid_recurring_schedule_edit_state(report: object, schedule_id: str) -> bool:
    from .domain.mutations import ScheduleEditState
    try:
        return ScheduleEditState.model_validate(report).schedule_id == schedule_id
    except ValueError:
        return False


def _initialize_recurring_revisions(connection) -> None:
    if schema.has_table(connection, "recurring_schedule_revisions"):
        return
    schema.install(connection, schema.SCHEDULE_REVISIONS)
    # Backfill once in the caller's writer transaction without reading private definitions.
    connection.execute(
        """
        insert into recurring_schedule_revisions (schedule_id, revision)
        select schedule_id, 'schedrev_' || lower(hex(randomblob(16))) from recurring_schedules
        """
    )


def _rotate_recurring_revision(connection, schedule_id: str) -> str:
    revision = "schedrev_" + secrets.token_hex(16)
    connection.execute(_REVISION_UPSERT, (schedule_id, revision))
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


def _update_recurring_definition(connection, definition):
    connection.execute(
        "update recurring_schedules set definition_json = ?, updated_at = ? where schedule_id = ?",
        (_json_text(definition), _utc_now(), definition["schedule"]["id"]),
    )
    _upsert_recurring_schedule_summary(connection, definition)


def _upsert_recurring_schedule_summary(connection, definition: Schedule) -> None:
    """Maintain the compact recurring projection in the same transaction as its definition."""

    meta = definition["schedule"]
    if "cron" in meta:
        connection.execute(
            _CALENDAR_UPSERT, (meta["id"], *(meta[field] for field in _CALENDAR_FIELDS)),
        )
    else:
        connection.execute("delete from schedule_calendars where schedule_id = ?", (meta["id"],))
    summary = _compact_schedule(definition, "recurring")
    summary["enabled"] = int(summary["enabled"])
    connection.execute(_SCHEDULE_UPSERT, (meta["id"], *(summary[field] for field in _SCHEDULE_FIELDS), _utc_now()))
    timer_written(connection)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
