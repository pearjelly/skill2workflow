"""Local persistence backends."""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ._json_values import encode_finite_json, unique_json_object
from ._sqlite_access import sqlite_connection
from ._deadlines import DEADLINES
from ._visit_limit import VISIT_LIMIT_CODE, recorded_visit_limit
from .artifact_io import read_workflow_artifact
from .state_layout import ensure_current_state_layout, validate_current_state_marker


RunState = Dict[str, object]
WorkflowRecord = Dict[str, object]
AuditEvent = Dict[str, object]


def runtime_audit_event_type(event: Dict[str, object]) -> str:
    """Distinguish completions written before node execution audit existed."""
    event_type = str(event.get("type", "event"))
    if event_type == "node_completed" and event.get("execution") not in {"descriptive", "enforced"}:
        return "legacy_node_completed"
    return event_type


AUDIT_INTEGRITY_SCHEMA_VERSION = "skill2workflow-audit-integrity-0.1.0"
AUDIT_INTEGRITY_ALGORITHM = "sha256-chain-v1"
MAX_AUDIT_LIST_ITEMS = 1000
MAX_RUN_LIST_ITEMS = 1000
MAX_INTERRUPTED_RECOVERY_BATCH = 100
MAX_WORKFLOW_DEADLINE_SWEEP_RUNS = 256
MAX_EXPECTED_WAITING_SEQUENCE = 1_000_000_000
_MAX_APPROVAL_EVENT_BYTES = 16 * 1024
MAX_JSON_RUN_STATE_BYTES = 8 * 1024 * 1024
# Keep the SQLite run document on the same fixed persistence boundary as the
# dependency-light JSON backend.  SQLite is the production path, so it must
# not become an unbounded escape hatch for workflow/context/result state.
MAX_SQLITE_RUN_STATE_BYTES = MAX_JSON_RUN_STATE_BYTES
MAX_JSON_CONTROL_INDEX_BYTES = 8 * 1024 * 1024
# A registry row carries only published-version metadata, but it is still a
# durable SQLite document. Keep one row below the published-artifact ceiling so
# metadata cannot become an unbounded side channel or a decode-time allocation.
MAX_SQLITE_WORKFLOW_RECORD_BYTES = 2 * 1024 * 1024
# Trigger responses are compact replay metadata, never the trigger input or
# provider payload. Keep the SQLite idempotency ledger on a small fixed UTF-8
# envelope so completed rows cannot become an unbounded control-plane sink.
MAX_SQLITE_TRIGGER_RESPONSE_BYTES = 64 * 1024
# Audit events are compact metadata by contract. Keep both local backends on
# one fixed UTF-8 envelope so JSONL and SQLite cannot become unbounded sinks.
MAX_AUDIT_EVENT_BYTES = 1 * 1024 * 1024
_JSON_RUN_STATE_READ_CHUNK_BYTES = 64 * 1024
_AUDIT_GENESIS_DIGEST = ""
_LEGACY_AUDIT_COLUMNS = {
    "sequence",
    "event_type",
    "workflow_id",
    "workflow_version",
    "run_id",
    "timestamp",
    "payload_json",
}
_CURRENT_AUDIT_COLUMNS = _LEGACY_AUDIT_COLUMNS | {"prev_digest", "digest"}

_DUE_WORKFLOW_DEADLINES_SQL = """
    select d.run_id
    from run_deadline_index d indexed by run_deadline_due
    cross join runs r on r.run_id = d.run_id
    where d.deadline_us <= ? and r.status = 'waiting'
      and not exists (
          select 1 from run_cancellations c
          where c.run_id = d.run_id and c.status = 'requested'
      )
    order by d.deadline_us, d.run_id
    limit ?
"""


class ExecutionFencedError(ValueError):
    """Raised when an obsolete runtime owner attempts to mutate a recovered run."""


def _validate_audit_event_limit(limit: object) -> None:
    if limit is None:
        return
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > MAX_AUDIT_LIST_ITEMS
    ):
        raise ValueError(
            f"audit event limit must be an integer from 1 to {MAX_AUDIT_LIST_ITEMS}"
        )


def _audit_event_matches(
    event: object,
    *,
    workflow_id: str = "",
    version: str = "",
    run_id: str = "",
    event_type: str = "",
) -> bool:
    if not isinstance(event, dict):
        return not any((workflow_id, version, run_id, event_type))
    return not any(
        (
            workflow_id and str(event.get("workflow_id", "")) != workflow_id,
            version and str(event.get("workflow_version", "")) != version,
            run_id and str(event.get("run_id", "")) != run_id,
            event_type and str(event.get("type", "")) != event_type,
        )
    )


class JsonRunStore:
    """Persist run state as one JSON file per run."""

    def __init__(self, state_dir: Path):
        self.runs_dir = Path(state_dir) / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def save(self, state: RunState) -> None:
        path = self.runs_dir / f"{state['run_id']}.json"
        path.write_bytes(_encode_json_run_state(state))

    def load(self, run_id: str) -> RunState:
        path = self.runs_dir / f"{run_id}.json"
        try:
            return _read_json_run_state(path)
        except FileNotFoundError as error:
            raise FileNotFoundError(f"run not found: {run_id}") from error

    def get_run_summary(self, run_id: str) -> RunState:
        return _summarize_run_document(self.load(run_id))

    def count(self) -> int:
        """Count persisted run documents without loading their contents."""

        return sum(1 for path in self.runs_dir.glob("*.json") if path.is_file())

    def list(self) -> List[RunState]:
        return [_read_json_run_state(path) for path in sorted(self.runs_dir.glob("*.json"))]

    def run_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        selected = {str(run_id) for run_id in run_ids if str(run_id)}
        counts = {}
        if not selected:
            return counts
        for state in self.list():
            run_id = str(state.get("run_id", ""))
            if run_id not in selected:
                continue
            counter = Counter()
            events = state.get("events", [])
            if isinstance(events, list):
                for event in events:
                    if isinstance(event, dict):
                        counter[runtime_audit_event_type(event)] += 1
            counts[run_id] = dict(counter)
        return counts

    def list_bounded(self, limit: int) -> List[RunState]:
        """Read only the newest bounded run summaries' source states."""

        _validate_run_list_limit(limit)
        return self._bounded_items(limit)[0]

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read a bounded run tail while retaining aggregate status counts."""

        _validate_snapshot_limit(limit)
        status_counts = Counter()
        items, total = self._bounded_items(limit, status_counts=status_counts)
        return {
            "total": total,
            "status_counts": dict(status_counts),
            "items": items,
        }

    def _bounded_items(self, limit: int, status_counts=None):
        selected = []
        total = 0
        for path in self.runs_dir.glob("*.json"):
            state = _read_json_run_state(path)
            total += 1
            if status_counts is not None:
                status_counts[str(state.get("status", "other"))] += 1
            key = _json_run_sort_key(state, path)
            item = (key, state)
            if len(selected) < limit:
                heapq.heappush(selected, item)
            elif key > selected[0][0]:
                heapq.heapreplace(selected, item)
        return [state for _, state in sorted(selected, key=lambda item: item[0])], total

    def start_execution(self, state: RunState, owner_id: str, execution_id: str) -> None:
        self.save(state)

    def claim_execution(
        self, run_id: str, owner_id: str, execution_id: str, *, expected_state: RunState,
        execution_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        if execution_guard is not None:
            execution_guard()

    def save_execution(
        self, state: RunState, owner_id: str, execution_id: str, *,
        execution_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        if execution_guard is not None:
            execution_guard()
        _replace_json_run_checkpoint(self.runs_dir / f"{state['run_id']}.json", state)

    def finish_interrupted_resume(self, run_id: str, owner_id: str, *, expected_state: RunState, approved: bool) -> str:
        """Called under the local decision lock; JSON has no durable execution ticket."""
        saved = self.load(run_id)
        outcome = _interrupted_resume_checkpoint(saved, expected_state, approved)
        if outcome == "interrupted":
            _replace_json_run_checkpoint(self.runs_dir / f"{run_id}.json", _interrupt_state(saved))
        return outcome

    def ensure_execution_active(
        self, run_id: str, owner_id: str, execution_id: str
    ) -> None:
        return

    def recover_interrupted(self, current_owner: str, max_items: int = None) -> List[RunState]:
        raise ValueError("interrupted run recovery requires sqlite storage")

    def recover_interrupted_batch(
        self, current_owner: str, max_items: int, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[List[RunState], int]:
        raise ValueError("interrupted run recovery requires sqlite storage")

    def iter_interrupted_runs(self, after_run_id: str = ""):
        """Stream interrupted run states in stable, cursor-friendly order."""

        for path in sorted(self.runs_dir.glob("*.json")):
            if not path.is_file():
                continue
            state = _read_json_run_state(path)
            run_id = str(state.get("run_id", ""))
            if (
                str(state.get("status", "")) == "interrupted"
                and (not after_run_id or run_id > str(after_run_id))
            ):
                yield state

    def expire_waiting_workflow_deadlines(
        self, now: str, limit: int = 256, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> List[RunState]:
        """Expire bounded waiting runs whose durable workflow deadline elapsed."""

        _validate_sweep_limit(limit)
        if write_guard is not None:
            write_guard()
        expired = []
        for state in self.list():
            if len(expired) >= limit:
                break
            updated = _expire_waiting_workflow_state(state, now)
            if updated is None:
                continue
            self.save(updated)
            expired.append(updated)
        return expired

    def list_workflow_timeout_runs(self, limit: int = 256) -> List[RunState]:
        """Return a bounded set of terminal workflow-timeout states."""

        _validate_sweep_limit(limit)
        return [
            state
            for state in self.list()
            if str(state.get("status", "")) == "failed"
            and str(state.get("error_code", "")) == "workflow_timeout"
        ][:limit]

    def run_page(
        self,
        limit: int,
        *,
        before_updated_at: str = "",
        before_run_id: str = "",
        status: str = "",
        workflow_id: str = "",
    ) -> Dict[str, object]:
        """Return one bounded filtered page from the SQLite run index."""

        raise ValueError("run pages require sqlite storage")

    def request_cancellation(self, run_id: str, *, execution_guard: Optional[Callable[[], None]] = None):
        if execution_guard is not None:
            execution_guard()
        state = self.load(run_id)
        status = str(state.get("status", ""))
        if status == "cancelled":
            return state, False
        if status in {"completed", "failed", "interrupted"}:
            raise ValueError(f"run {run_id} is already {status}")
        marker = self.runs_dir / f"{run_id}.cancel"
        newly_requested = False
        try:
            with marker.open("x", encoding="utf-8") as handle:
                handle.write(_utc_now())
            marker.chmod(0o600)
            newly_requested = True
        except FileExistsError:
            pass
        except OSError as error:
            raise ValueError(f"run {run_id} cancellation could not be recorded") from error
        if status == "waiting":
            state = _cancel_state(state)
            self.save(state)
        else:
            state = dict(state)
            state["status"] = "cancel_requested"
        return state, newly_requested

    def cancellation_requested(self, run_id: str) -> bool:
        return (self.runs_dir / f"{run_id}.cancel").is_file()

    def mark_cancellation_applied(self, run_id: str) -> None:
        return


class SqliteRunStore:
    """Persist run state and queryable run events in SQLite."""

    def __init__(self, state_dir: Path, *, read_only: bool = False):
        self.state_dir = Path(state_dir)
        self.read_only = read_only
        self.db_path = self.state_dir / "runs.sqlite3"
        if read_only:
            _validate_read_only_database(self.state_dir, self.db_path)
            return
        ensure_current_state_layout(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def save(self, state: RunState) -> None:
        with self._connection() as connection:
            connection.execute("begin immediate")
            cancellation = connection.execute(
                "select status from run_cancellations where run_id = ?",
                (state["run_id"],),
            ).fetchone()
            committed = None
            if cancellation:
                committed = connection.execute(
                    "select state_json from runs where run_id = ? and status = 'cancelled'",
                    (state["run_id"],),
                ).fetchone()
                if committed is not None:
                    terminal = _decode_sqlite_run_state(committed[0])
                    state.clear()
                    state.update(terminal)
                elif str(state.get("status", "")) != "cancelled":
                    cancelled = _cancel_proposed_checkpoint(connection, state)
                    state.clear()
                    state.update(cancelled)
            if committed is None:
                _upsert_sqlite_state(connection, state)
            if cancellation and str(cancellation[0]) == "requested":
                connection.execute(
                    "update run_cancellations set status = 'applied', applied_at = ? where run_id = ?",
                    (_utc_now(), state["run_id"]),
                )

    def start_execution(
        self, state: RunState, owner_id: str, execution_id: str, *, trigger_fingerprint: str = ""
    ) -> None:
        owner = _required_execution_value(owner_id, "owner")
        execution = _required_execution_value(execution_id, "id")
        with self._connection() as connection:
            connection.execute("begin immediate")
            _insert_sqlite_initial_run(connection, state, trigger_fingerprint)
            now = _utc_now()
            connection.execute(
                """
                insert into run_executions (
                    run_id, owner_id, execution_id, status, claimed_at, updated_at
                ) values (?, ?, ?, 'active', ?, ?)
                """,
                (state["run_id"], owner, execution, now, now),
            )

    def start_trigger_run(self, state: RunState, trigger_fingerprint: str) -> None:
        """Save a new local keyed run and its recovery binding before execution."""
        if not trigger_fingerprint:
            raise ValueError("trigger run requires a request fingerprint")
        with self._connection() as connection:
            connection.execute("begin immediate")
            _insert_sqlite_initial_run(connection, state, trigger_fingerprint)

    def claim_execution(
        self, run_id: str, owner_id: str, execution_id: str, *, expected_state: RunState,
        execution_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        owner = _required_execution_value(owner_id, "owner")
        execution = _required_execution_value(execution_id, "id")
        if (not isinstance(expected_state, dict) or expected_state.get("run_id") != run_id
                or expected_state.get("status") != "waiting"):
            raise ExecutionFencedError("execution ownership was fenced")
        expected_document = _encode_sqlite_run_state(expected_state)
        with self._connection() as connection:
            connection.execute("begin immediate")
            if execution_guard is not None:
                execution_guard()
            run = connection.execute(
                "select status, state_json from runs where run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise FileNotFoundError(f"run not found: {run_id}")
            if str(run[0]) != "waiting":
                raise ExecutionFencedError("execution ownership was fenced")
            # A different request may have advanced to another waiting gate
            # since the caller loaded its decision. Never reclaim that newer
            # ticket with the old snapshot, even under the same service owner.
            current_document = _encode_sqlite_run_state(_decode_sqlite_run_state(run[1]))
            if current_document != expected_document:
                raise ExecutionFencedError("execution ownership was fenced")
            ticket = connection.execute(
                "select status from run_executions where run_id = ?", (run_id,)
            ).fetchone()
            if ticket and str(ticket[0]) != "released":
                raise ExecutionFencedError("execution ownership was fenced")
            now = _utc_now()
            connection.execute(
                """
                insert into run_executions (
                    run_id, owner_id, execution_id, status, claimed_at, updated_at
                ) values (?, ?, ?, 'active', ?, ?)
                on conflict(run_id) do update set
                    owner_id = excluded.owner_id,
                    execution_id = excluded.execution_id,
                    status = 'active',
                    claimed_at = excluded.claimed_at,
                    updated_at = excluded.updated_at
                """,
                (run_id, owner, execution, now, now),
            )

    def save_execution(
        self, state: RunState, owner_id: str, execution_id: str, *,
        execution_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        owner = _required_execution_value(owner_id, "owner")
        execution = _required_execution_value(execution_id, "id")
        with self._connection() as connection:
            connection.execute("begin immediate")
            if execution_guard is not None:
                execution_guard()
            ticket = connection.execute(
                """
                select status from run_executions
                where run_id = ? and owner_id = ? and execution_id = ?
                """,
                (state["run_id"], owner, execution),
            ).fetchone()
            if not ticket or str(ticket[0]) != "active":
                raise ExecutionFencedError("execution ownership was fenced")
            cancellation = connection.execute(
                "select status from run_cancellations where run_id = ?",
                (state["run_id"],),
            ).fetchone()
            if cancellation and str(state.get("status", "")) != "cancelled":
                cancelled = _cancel_proposed_checkpoint(connection, state)
                state.clear()
                state.update(cancelled)
            _upsert_sqlite_state(connection, state)
            status = str(state.get("status", ""))
            ticket_status = "active" if status in {"created", "running"} else "released"
            connection.execute(
                """
                update run_executions set status = ?, updated_at = ?
                where run_id = ? and owner_id = ? and execution_id = ? and status = 'active'
                """,
                (ticket_status, _utc_now(), state["run_id"], owner, execution),
            )
            if cancellation and str(cancellation[0]) == "requested":
                connection.execute(
                    """
                    update run_cancellations set status = 'applied', applied_at = ?
                    where run_id = ?
                    """,
                    (_utc_now(), state["run_id"]),
                )

    def ensure_execution_active(
        self, run_id: str, owner_id: str, execution_id: str
    ) -> None:
        owner = _required_execution_value(owner_id, "owner")
        execution = _required_execution_value(execution_id, "id")
        with self._connection() as connection:
            row = connection.execute(
                """
                select 1 from run_executions
                where run_id = ? and owner_id = ? and execution_id = ?
                  and status = 'active'
                """,
                (run_id, owner, execution),
            ).fetchone()
        if row is None:
            raise ExecutionFencedError("execution ownership was fenced")

    def recover_interrupted(self, current_owner: str, max_items: int = None) -> List[RunState]:
        recovered, _processed = self.recover_interrupted_batch(
            current_owner, max_items=max_items
        )
        return recovered

    def finish_interrupted_resume(self, run_id: str, owner_id: str, *, expected_state: RunState, approved: bool) -> str:
        """Settle only the active ticket belonging to this single-invocation owner."""
        owner = _required_execution_value(owner_id, "owner")
        with self._connection() as db:
            db.execute("begin immediate")
            row = db.execute(
                """select e.execution_id, case when typeof(r.state_json) = 'text'
                          and length(cast(r.state_json as blob)) <= ? then r.state_json end
                   from run_executions e join runs r on r.run_id = e.run_id
                   where e.run_id = ? and e.owner_id = ? and e.status = 'active'""",
                (MAX_SQLITE_RUN_STATE_BYTES, run_id, owner),
            ).fetchone()
            if row is None:  # Not yet claimed, already released, or no longer ours.
                return "unchanged"
            saved = _decode_sqlite_run_state(row[1])
            if saved.get("run_id") != run_id:
                return "unconfirmed"
            outcome = _interrupted_resume_checkpoint(saved, expected_state, approved)
            if outcome not in ("waiting", "interrupted"):
                return "unconfirmed"  # Never release a ticket on ambiguous evidence.
            if outcome == "interrupted":
                _upsert_sqlite_state(db, _interrupt_state(saved))
                db.execute("update run_cancellations set status = 'applied', applied_at = ? "
                           "where run_id = ? and status = 'requested'", (_utc_now(), run_id))
            db.execute("update run_executions set status = ?, updated_at = ? "
                       "where run_id = ? and owner_id = ? and execution_id = ? and status = 'active'",
                       ("released" if outcome == "waiting" else "interrupted", _utc_now(), run_id, owner, row[0]))
            return outcome

    def recover_interrupted_batch(
        self, current_owner: str, max_items: int = None, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[List[RunState], int]:
        owner = _required_execution_value(current_owner, "owner")
        if max_items is not None:
            _validate_interrupted_recovery_limit(max_items)
        recovered: List[RunState] = []
        processed = 0
        with self._connection() as connection:
            connection.execute("begin immediate")
            if write_guard is not None:
                write_guard()
            rows = _iter_foreign_active_execution_rows(connection, owner, max_items)
            for run_id, raw_state in rows:
                processed += 1
                state = _decode_sqlite_run_state(raw_state)
                if str(state.get("status", "")) not in {"created", "running"}:
                    connection.execute(
                        "update run_executions set status = 'released', updated_at = ? where run_id = ?",
                        (_utc_now(), str(run_id)),
                    )
                    continue
                interrupted = _interrupt_state(state)
                _upsert_sqlite_state(connection, interrupted)
                connection.execute(
                    """
                    update run_executions set status = 'interrupted', updated_at = ?
                    where run_id = ? and status = 'active'
                    """,
                    (_utc_now(), str(run_id)),
                )
                connection.execute(
                    """
                    update run_cancellations set status = 'applied', applied_at = ?
                    where run_id = ? and status = 'requested'
                    """,
                    (_utc_now(), str(run_id)),
                )
                recovered.append(interrupted)
        return recovered, processed

    def iter_interrupted_runs(self, after_run_id: str = ""):
        """Stream interrupted run states with an optional stable cursor."""

        with self._connection() as connection:
            rows = _iter_interrupted_run_rows(connection, after_run_id=after_run_id)
            for (raw_state,) in rows:
                yield _decode_sqlite_run_state(raw_state)

    def load(self, run_id: str) -> RunState:
        with self._connection() as connection:
            row = connection.execute("select state_json from runs where run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        return _decode_sqlite_run_state(row[0])

    def get_run_summary(self, run_id: str) -> RunState:
        with self._connection() as connection:
            row = connection.execute(
                """
                select run_id, workflow_id, workflow_version, status, current_node,
                       event_count, node_result_count
                from run_summaries where run_id = ?
                """,
                (str(run_id),),
            ).fetchone()
        if row is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        return _run_summary_from_row(row)

    def lookup_trigger_run(self, fingerprint: str, workflow_id: str) -> Optional[RunState]:
        """Read one bound run by exact request fingerprint, without reading its document."""
        with _sqlite_connection(self.db_path, read_only=True) as connection:
            row = connection.execute(
                """
                select r.run_id, r.workflow_id, r.workflow_version, r.status
                from trigger_run_bindings b join runs r on r.run_id = b.run_id
                where b.request_fingerprint = ? and b.workflow_id = ?
                  and r.workflow_id = b.workflow_id and r.workflow_version = b.workflow_version
                  and length(cast(r.run_id as blob)) <= 128
                  and length(cast(r.workflow_version as blob)) <= 512
                  and length(cast(r.status as blob)) <= 16
                """,
                (fingerprint, workflow_id),
            ).fetchone()
        if row is None:
            return None
        return dict(zip(("run_id", "workflow_id", "workflow_version", "run_status"), row))

    def get_run_detail_projection(self, run_id: str, max_events: int) -> RunState:
        """Read the bounded redacted-detail source without loading state_json.

        The complete run document can contain trigger input, workflow DSL,
        connector output, and an arbitrarily long event history.  The detail
        endpoint only needs the compact summary projection, the node overlay
        projection, and a bounded event tail, so keep those reads separate.
        """
        return self._run_detail_snapshot(run_id, max_events, waiting_workflow=False)

    def get_approval_effects_projection(self, run_id: str, max_events: int, *, include_input=False) -> RunState:
        """Include saved DSL and, only for explicit local HTTP checks, its matching input."""
        return self._run_detail_snapshot(run_id, max_events, waiting_workflow=True, include_input=include_input)

    def _run_detail_snapshot(self, run_id: str, max_events: int, *, waiting_workflow: bool,
                             include_input: bool = False) -> RunState:
        _validate_audit_event_limit(max_events)
        state_row = None
        with self._connection() as connection:
            # Keep the current gate and its event ordinal in one read snapshot.
            connection.execute("begin")
            row = connection.execute(
                """
                select summary.run_id, summary.workflow_id, summary.workflow_version, summary.status,
                       summary.current_node, summary.event_count, summary.node_result_count,
                       summary.detail_projection_json,
                       runs.run_id, runs.workflow_id, runs.workflow_version, runs.status, runs.current_node
                from run_summaries as summary
                left join runs on runs.run_id = summary.run_id
                where summary.run_id = ?
                """,
                (str(run_id),),
            ).fetchone()
            if row is None:
                if connection.execute('select 1 from runs where run_id = ?', (str(run_id),)).fetchone():
                    raise ValueError("SQLite run detail projection is inconsistent")
                raise FileNotFoundError(f"run not found: {run_id}")
            if tuple(row[:5]) != tuple(row[8:13]):
                raise ValueError("SQLite run detail projection is inconsistent")
            event_rows = connection.execute(
                """
                select sequence, event_type, node_id, timestamp, payload_json
                from run_events
                where run_id = ?
                order by sequence desc
                limit ?
                """,
                (str(run_id), max_events),
            ).fetchall()
            if waiting_workflow and row[3] == "waiting":
                state_row = connection.execute(
                    """select state_json from runs where run_id = ? and typeof(state_json) = 'text'
                       and length(cast(state_json as blob)) <= ?""",
                    (run_id, MAX_SQLITE_RUN_STATE_BYTES),
                ).fetchone()
                if state_row is None:
                    raise ValueError("saved gate state unavailable")

        try:
            projection = json.loads(str(row[7]))
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("SQLite run detail projection is not valid JSON") from error
        if not isinstance(projection, dict):
            raise ValueError("SQLite run detail projection must be an object")
        node_ids = projection.get("node_ids", [])
        node_overlays = projection.get("node_overlays", {})
        if not isinstance(node_ids, list) or not isinstance(node_overlays, dict):
            raise ValueError("SQLite run detail projection is invalid")
        total = row[5]
        if not isinstance(total, int) or total < 0:
            raise ValueError("SQLite run event projection is inconsistent")
        expected_count = min(total, max_events)
        if len(event_rows) != expected_count:
            raise ValueError("SQLite run event projection is inconsistent")
        events = []
        for index, (sequence, event_type, node_id, timestamp, payload_json) in enumerate(reversed(event_rows)):
            if sequence != total - expected_count + index + 1:
                raise ValueError("SQLite run event projection is inconsistent")
            try:
                event = json.loads(str(payload_json))
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError("SQLite run event is not valid JSON") from error
            if not isinstance(event, dict):
                raise ValueError("SQLite run event projection is inconsistent")
            if (event_type, node_id, timestamp) != (
                _event_value(event, 'type', 'event'),
                _event_value(event, 'node_id', ''),
                _event_value(event, 'timestamp', ''),
            ):
                raise ValueError("SQLite run event projection is inconsistent")
            events.append(event)
        snapshot = {
            "run_id": str(row[0]),
            "workflow_id": str(row[1]),
            "workflow_version": str(row[2]),
            "status": str(row[3]),
            "current_node": str(row[4]),
            "event_count": total,
            "node_result_count": max(0, int(row[6])),
            "events": events,
            "node_ids": [str(node_id) for node_id in node_ids],
            "node_overlays": node_overlays,
            "created_at": "",
            "updated_at": "",
        }
        if state_row is not None:
            state = _decode_sqlite_run_state(state_row[0], reject_duplicates=include_input)
            history = state.get("events")
            if (any(state.get(key) != snapshot[key] for key in
                    ("run_id", "workflow_id", "workflow_version", "status", "current_node"))
                    or not isinstance(history, list) or len(history) != total
                    or history[total - len(events):] != events or not isinstance(state.get("workflow"), dict)):
                raise ValueError("saved gate state is inconsistent")
            snapshot["workflow"] = state["workflow"]
            if include_input:
                context = state.get("context")
                if not isinstance(context, dict):
                    raise ValueError("saved gate input unavailable")
                snapshot["saved_input"] = context.get("input", {})
        return snapshot

    def read_recorded_approval(self, run_id: str, waiting_sequence: int) -> Optional[bool]:
        """Read the exact adjacent gate pair in one snapshot, never the full run."""
        if type(waiting_sequence) is not int or not 1 <= waiting_sequence <= MAX_EXPECTED_WAITING_SEQUENCE:
            raise ValueError("invalid approval waiting sequence")
        inconsistent = "approval outcome projection is inconsistent"
        with _sqlite_connection(self.db_path, read_only=True) as connection:
            connection.execute("begin")
            summary = connection.execute(
                "select s.event_count from runs r left join run_summaries s on s.run_id = r.run_id where r.run_id = ?",
                (run_id,),
            ).fetchone()
            if summary is None:
                raise FileNotFoundError("run not found")
            total = summary[0]
            if type(total) is not int or total < 0:
                raise ValueError(inconsistent)
            if waiting_sequence >= total:
                return None
            rows = connection.execute(
                """
                select sequence,
                       case when event_type in ('human_gate_waiting', 'human_gate_resumed') then event_type end,
                       case when length(cast(node_id as blob)) <= ? then node_id end,
                       case when length(cast(timestamp as blob)) <= ? then timestamp end,
                       case when event_type in ('human_gate_waiting', 'human_gate_resumed')
                             and length(cast(payload_json as blob)) <= ? then payload_json end
                from run_events where run_id = ? and sequence in (?, ?) order by sequence
                """,
                (_MAX_APPROVAL_EVENT_BYTES, _MAX_APPROVAL_EVENT_BYTES, _MAX_APPROVAL_EVENT_BYTES,
                 run_id, waiting_sequence, waiting_sequence + 1),
            ).fetchall()
        if [row[0] for row in rows] != [waiting_sequence, waiting_sequence + 1]:
            raise ValueError(inconsistent)
        if [row[1] for row in rows] != ["human_gate_waiting", "human_gate_resumed"]:
            return None

        decisions = []
        for _, event_type, node_id, timestamp, payload in rows:
            if not isinstance(node_id, str) or not isinstance(timestamp, str) or not isinstance(payload, str):
                raise ValueError(inconsistent)
            try:
                event = json.loads(payload, object_pairs_hook=unique_json_object)
            except (ValueError, RecursionError):
                raise ValueError(inconsistent) from None
            if not isinstance(event, dict) or (event.get("type"), event.get("node_id"), event.get("timestamp")) != (
                event_type, node_id, timestamp,
            ):
                raise ValueError(inconsistent)
            decisions.append(event)
        waiting, resumed = decisions
        if not waiting["node_id"] or waiting["node_id"] != resumed["node_id"]:
            return None
        approved = resumed.get("approved")
        if not isinstance(approved, bool):
            raise ValueError(inconsistent)
        return approved

    def read_event_window(self, run_id, *, limit, before_sequence, check_terminal_node=False):
        """One indexed, read-only page. Never fetch raw run state, overlays or audit."""
        from .run_event_page import EventCursorError, checked_options

        checked_options(limit, before_sequence)
        invalid = "run event page unavailable"
        with _sqlite_connection(self.db_path, read_only=True) as db:
            db.execute("begin")
            row = db.execute("""
                select s.event_count, case when s.status = r.status and length(r.status) <= 32 then r.status end,
                       case when ? and s.current_node = r.current_node and length(cast(r.current_node as blob)) <= 65536
                            then r.current_node end
                from runs r left join run_summaries s on s.run_id = r.run_id where r.run_id = ?
            """, (check_terminal_node, run_id)).fetchone()
            if row is None:
                raise FileNotFoundError("run not found")
            total, status, current_node = row
            if type(total) is not int or not 0 <= total <= 10**9 or not isinstance(status, str):
                raise ValueError(invalid)
            if before_sequence is not None and before_sequence > total + 1:
                raise EventCursorError("event cursor outside current run; inspect the latest page")
            upper = total if before_sequence is None else before_sequence - 1
            # Keep both queries index seeks (no OFFSET or scan for matching types).
            # Apply size guards in the select list, never skip a bad row in WHERE.
            bound = "" if before_sequence is None else " and sequence < ?"
            params = (run_id, limit) if before_sequence is None else (run_id, before_sequence, limit)
            rows = db.execute("""
                select sequence,
                       case when length(cast(event_type as blob)) <= 65536 then event_type end,
                       case when length(cast(node_id as blob)) <= 65536 then node_id end,
                       case when length(cast(timestamp as blob)) <= 65536 then timestamp end,
                       case when length(cast(payload_json as blob)) <= 65536 then payload_json end
                from run_events where run_id = ?
                """ + bound + " order by sequence desc limit ?", params).fetchall()
        if len(rows) != min(upper, limit):
            raise ValueError(invalid)
        events = []
        for index, (sequence, kind, node, stamp, payload) in enumerate(reversed(rows)):
            if sequence != upper - len(rows) + index + 1 or not isinstance(payload, str):
                raise ValueError(invalid)
            try:
                event = json.loads(payload, object_pairs_hook=unique_json_object)
            except (ValueError, RecursionError):
                raise ValueError(invalid) from None
            if (not isinstance(event, dict) or not isinstance(kind, str) or not kind
                    or not isinstance(node, str) or not isinstance(stamp, str)
                    or (event.get("type"), event.get("node_id", ""), event.get("timestamp", "")) != (kind, node, stamp)):
                raise ValueError(invalid)
            events.append((sequence, event))
        if (check_terminal_node and status == "failed" and events and events[-1][0] == total
                and events[-1][1].get("type") == "run_failed"
                and (not isinstance(current_node, str) or not current_node or events[-1][1].get("node_id") != current_node)):
            raise ValueError(invalid)
        return status, total, events

    def count(self) -> int:
        """Count persisted run rows without loading their state documents."""

        with self._connection() as connection:
            return int(connection.execute("select count(*) from runs").fetchone()[0])

    def run_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """Count compact event rows for selected runs without loading state JSON."""

        selected = [str(run_id) for run_id in run_ids if str(run_id)]
        if not selected:
            return {}
        with self._connection() as connection:
            return self._run_event_counts(connection, selected)

    @staticmethod
    def _run_event_counts(connection, run_ids):
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        # Legacy completions predate execution-labelled node audit events.
        # Decode only these compact event rows, never the full run state.
        connection.create_function(
            "s2w_audit_event_type", 1,
            lambda payload: runtime_audit_event_type(json.loads(payload)),
        )
        rows = connection.execute(
            f"""
            select run_id,
                   case when event_type = 'node_completed'
                        then s2w_audit_event_type(payload_json)
                        else event_type end as audit_type,
                   count(*)
            from run_events
            where run_id in ({placeholders})
            group by run_id, audit_type
            order by run_id, audit_type
            """,
            run_ids,
        ).fetchall()
        counts = {}
        for run_id, event_type, count in rows:
            counts.setdefault(str(run_id), {})[str(event_type)] = int(count)
        return counts

    def read_run_audit_page(self, limit: int, *, after_run_id: str = ""):
        """Select stable run IDs and their complete event counts in one snapshot."""
        with _sqlite_connection(self.db_path, read_only=True) as connection, _sqlite_read_snapshot(connection):
            return self._read_run_audit_page(connection, limit, after_run_id=after_run_id)

    @classmethod
    def _read_run_audit_page(cls, connection, limit: int, *, after_run_id: str = ""):
        _validate_page_limit(limit)
        rows = connection.execute(
            """
            select run_summaries.run_id, run_summaries.workflow_id, run_summaries.workflow_version,
                   run_summaries.status, run_summaries.current_node, run_summaries.event_count,
                   run_summaries.node_result_count
            from runs left join run_summaries using (run_id)
            where runs.run_id > ? order by runs.run_id limit ?
            """, (after_run_id, limit + 1),
        ).fetchall()
        selected = rows[:limit]
        if any(row[0] is None for row in selected):
            raise ValueError("run audit page projection is incomplete")
        summaries = [_run_summary_from_row(row) for row in selected]
        counts = cls._run_event_counts(connection, [row["run_id"] for row in summaries])
        if any(sum(counts.get(row["run_id"], {}).values()) != row["event_count"] for row in summaries):
            raise ValueError("run audit page projection is incomplete")
        return summaries, counts, len(rows) > limit

    def list(self) -> List[RunState]:
        with self._connection() as connection:
            rows = connection.execute("select state_json from runs order by run_id").fetchall()
        return [_decode_sqlite_run_state(row[0]) for row in rows]

    def list_bounded(self, limit: int) -> List[RunState]:
        """Read only the newest bounded run states without loading the full table."""

        _validate_run_list_limit(limit)
        with self._connection() as connection:
            rows = self._bounded_run_summary_rows(connection, limit)
        return [_run_summary_from_row(row) for row in reversed(rows)]

    def list_bounded_with_count(self, limit: int) -> Tuple[int, List[RunState]]:
        """Read the coverage count and window from the same SQLite snapshot."""

        _validate_run_list_limit(limit)
        with _sqlite_connection(self.db_path, read_only=True) as connection:
            connection.execute("begin")
            total = int(connection.execute("select count(*) from runs").fetchone()[0])
            rows = self._bounded_run_summary_rows(connection, limit, include_unprojected=True)
        if any(row[0] is None for row in rows):
            raise ValueError("run audit summary window is incomplete")
        return total, [_run_summary_from_row(row) for row in reversed(rows)]

    @staticmethod
    def _bounded_run_summary_rows(connection, limit: int, *, include_unprojected: bool = False):
        join = "left join" if include_unprojected else "join"
        return connection.execute(
            f"""
            select run_summaries.run_id, run_summaries.workflow_id,
                   run_summaries.workflow_version, run_summaries.status,
                   run_summaries.current_node, run_summaries.event_count,
                   run_summaries.node_result_count
            from runs {join} run_summaries using (run_id)
            order by runs.updated_at desc, runs.run_id desc
            limit ?
            """,
            (limit,),
        ).fetchall()

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read recent run state plus aggregate counts without loading all rows."""

        _validate_snapshot_limit(limit)
        with self._connection() as connection:
            total = int(connection.execute("select count(*) from runs").fetchone()[0])
            status_rows = connection.execute(
                "select status, count(*) from run_summaries group by status order by status"
            ).fetchall()
            rows = connection.execute(
                """
                select run_summaries.run_id, run_summaries.workflow_id,
                       run_summaries.workflow_version, run_summaries.status,
                       run_summaries.current_node, run_summaries.event_count,
                       run_summaries.node_result_count
                from run_summaries
                join runs using (run_id)
                order by runs.updated_at desc, run_summaries.run_id desc
                limit ?
                """,
                (limit,),
            ).fetchall()
        return {
            "total": total,
            "status_counts": {
                str(status): int(count) for status, count in status_rows
            },
            "items": [_run_summary_from_row(row) for row in reversed(rows)],
        }

    def run_page(
        self,
        limit: int,
        *,
        before_updated_at: str = "",
        before_run_id: str = "",
        status: str = "",
        workflow_id: str = "",
    ) -> Dict[str, object]:
        """Return a bounded, filtered cursor page without loading all runs."""

        _validate_page_limit(limit)
        before_updated_at = str(before_updated_at or "")
        before_run_id = str(before_run_id or "")
        if bool(before_updated_at) != bool(before_run_id):
            raise ValueError("run page cursor must contain updated_at and run_id")
        filter_clauses = []
        filter_values = []
        if status:
            filter_clauses.append("run_summaries.status = ?")
            filter_values.append(str(status))
        if workflow_id:
            filter_clauses.append("run_summaries.workflow_id = ?")
            filter_values.append(str(workflow_id))
        clauses = list(filter_clauses)
        values = list(filter_values)
        if before_updated_at:
            clauses.append(
                "(runs.updated_at < ? or "
                "(runs.updated_at = ? and run_summaries.run_id < ?))"
            )
            values.extend([before_updated_at, before_updated_at, before_run_id])
        filter_where = (
            " where " + " and ".join(filter_clauses) if filter_clauses else ""
        )
        where = " where " + " and ".join(clauses) if clauses else ""
        with self._connection() as connection, _sqlite_read_snapshot(connection):
            total = int(
                connection.execute(
                    f"select count(*) from run_summaries{filter_where}", filter_values
                ).fetchone()[0]
            )
            status_rows = connection.execute(
                f"select status, count(*) from run_summaries{filter_where} group by status order by status",
                filter_values,
            ).fetchall()
            rows = connection.execute(
                f"""
                select run_summaries.run_id, runs.updated_at,
                       run_summaries.workflow_id, run_summaries.workflow_version,
                       run_summaries.status, run_summaries.current_node,
                       run_summaries.event_count, run_summaries.node_result_count
                from run_summaries join runs using (run_id){where}
                order by runs.updated_at desc, run_summaries.run_id desc
                limit ?
                """,
                values + [limit + 1],
            ).fetchall()
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = None
        if has_more and page_rows:
            next_cursor = {
                "updated_at": str(page_rows[-1][1]),
                "run_id": str(page_rows[-1][0]),
            }
        return {
            "total": total,
            "status_counts": {str(status): int(count) for status, count in status_rows},
            "items": [_run_summary_from_page_row(row) for row in reversed(page_rows)],
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    def expire_waiting_workflow_deadlines(
        self, now: str, limit: int = 256, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> List[RunState]:
        """Atomically expire a bounded set of waiting workflow deadlines."""

        _validate_sweep_limit(limit)
        expired = []
        try:
            now_us = _workflow_deadline_us(now)
        except (TypeError, ValueError, OverflowError):
            # Match the authoritative expiry check's fail-closed behavior.
            now_us = (1 << 63) - 1
        with self._connection() as connection:
            connection.execute("begin immediate")
            if write_guard is not None:
                write_guard()
            rows = connection.execute(_DUE_WORKFLOW_DEADLINES_SQL, (now_us, limit)).fetchall()
            for (run_id,) in rows:
                (raw_state,) = connection.execute(
                    "select state_json from runs where run_id = ?", (run_id,)
                ).fetchone()
                state = _decode_sqlite_run_state(raw_state)
                if state.get("run_id") != run_id:
                    raise ValueError("SQLite workflow deadline state is inconsistent")
                updated = _expire_waiting_workflow_state(state, now)
                if updated is None:
                    _sync_workflow_deadline_index(connection, state)
                    continue
                _save_waiting_terminal_state(connection, updated)
                expired.append(updated)
        return expired

    def workflow_timeout_page(self, limit: int, after_run_id: str) -> Tuple[List[str], str]:
        """Read one bounded page of timeout run IDs without opening their state."""

        _validate_sweep_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """
                select d.run_id
                from run_deadline_index d indexed by run_deadline_timeout
                cross join runs r on r.run_id = d.run_id
                where d.deadline_us is null and r.status = 'failed' and d.run_id > ?
                order by d.run_id
                limit ?
                """,
                (after_run_id, limit),
            ).fetchall()
        run_ids = [str(row[0]) for row in rows]
        return run_ids, run_ids[-1] if len(run_ids) == limit else ""

    def list_workflow_timeout_runs(self, limit: int = 256) -> List[RunState]:
        """Return a bounded set of terminal workflow-timeout states."""

        _validate_sweep_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """
                select r.state_json
                from run_deadline_index d join runs r using (run_id)
                where r.status = 'failed' and d.deadline_us is null
                order by r.updated_at, r.run_id
                limit ?
                """,
                (limit,),
            ).fetchall()
        return [
            state
            for (raw_state,) in rows
            if (state := _decode_sqlite_run_state(raw_state)).get("error_code")
            == "workflow_timeout"
        ]

    def request_cancellation(self, run_id: str, *, execution_guard: Optional[Callable[[], None]] = None):
        with self._connection() as connection:
            connection.execute("begin immediate")
            if execution_guard is not None:
                execution_guard()
            row = connection.execute(
                "select state_json from runs where run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"run not found: {run_id}")
            state = _decode_sqlite_run_state(row[0])
            status = str(state.get("status", ""))
            existing = connection.execute(
                "select status from run_cancellations where run_id = ?", (run_id,)
            ).fetchone()
            if status == "cancelled":
                if existing and str(existing[0]) != "applied":
                    connection.execute(
                        "update run_cancellations set status = 'applied', applied_at = ? where run_id = ?",
                        (_utc_now(), run_id),
                    )
                return state, False
            if status in {"completed", "failed", "interrupted"}:
                raise ValueError(f"run {run_id} is already {status}")
            newly_requested = existing is None
            if newly_requested:
                connection.execute(
                    """
                    insert into run_cancellations (run_id, requested_at, status, applied_at)
                    values (?, ?, 'requested', '')
                    """,
                    (run_id, _utc_now()),
                )
            if status == "waiting":
                state = _cancel_state(state)
                _save_waiting_terminal_state(connection, state)
                connection.execute(
                    "update run_cancellations set status = 'applied', applied_at = ? where run_id = ?",
                    (_utc_now(), run_id),
                )
            else:
                state = dict(state)
                state["status"] = "cancel_requested"
            return state, newly_requested

    def cancellation_requested(self, run_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "select status from run_cancellations where run_id = ?", (run_id,)
            ).fetchone()
        return bool(row and str(row[0]) == "requested")

    def mark_cancellation_applied(self, run_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                update run_cancellations
                set status = 'applied', applied_at = ?
                where run_id = ? and status = 'requested'
                """,
                (_utc_now(), run_id),
            )

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("begin immediate")
            connection.execute(
                """
                create table if not exists runs (
                    run_id text primary key,
                    workflow_id text not null,
                    workflow_version text not null,
                    status text not null,
                    current_node text not null,
                    state_json text not null,
                    updated_at text not null
                )
                """
            )
            connection.execute(
                "create index if not exists runs_status_run_id on runs(status, run_id)"
            )
            connection.execute(
                """
                create table if not exists trigger_run_bindings (
                    request_fingerprint text primary key not null,
                    run_id text not null unique,
                    workflow_id text not null,
                    workflow_version text not null,
                    foreign key (run_id) references runs(run_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create table if not exists run_cancellations (
                    run_id text primary key,
                    requested_at text not null,
                    status text not null check(status in ('requested', 'applied')),
                    applied_at text not null,
                    foreign key (run_id) references runs(run_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create table if not exists run_executions (
                    run_id text primary key,
                    owner_id text not null,
                    execution_id text not null,
                    status text not null check(status in ('active', 'released', 'interrupted')),
                    claimed_at text not null,
                    updated_at text not null,
                    foreign key (run_id) references runs(run_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create table if not exists run_events (
                    run_id text not null,
                    sequence integer not null,
                    event_type text not null,
                    node_id text not null,
                    timestamp text not null,
                    payload_json text not null,
                    primary key (run_id, sequence),
                    foreign key (run_id) references runs(run_id) on delete cascade
                )
                """
            )
            connection.execute(
                """
                create table if not exists run_summaries (
                    run_id text primary key,
                    workflow_id text not null,
                    workflow_version text not null,
                    status text not null,
                    current_node text not null,
                    event_count integer not null,
                    node_result_count integer not null,
                    updated_at text not null,
                    detail_projection_json text not null default '',
                    foreign key (run_id) references runs(run_id) on delete cascade
                )
                """
            )
            summary_columns = {
                str(row[1])
                for row in connection.execute(
                    'pragma table_info("run_summaries")'
                ).fetchall()
            }
            if "detail_projection_json" not in summary_columns:
                connection.execute(
                    "alter table run_summaries add column detail_projection_json text not null default ''"
                )
            connection.execute(
                "delete from run_summaries where run_id not in (select run_id from runs)"
            )
            summary_count = int(
                connection.execute("select count(*) from run_summaries").fetchone()[0]
            )
            run_count = int(connection.execute("select count(*) from runs").fetchone()[0])
            if summary_count < run_count:
                rows = connection.execute(
                    """
                    select runs.run_id, runs.state_json
                    from runs left join run_summaries
                      on run_summaries.run_id = runs.run_id
                    where run_summaries.run_id is null
                    order by runs.run_id
                    """
                )
                for _run_id, raw_state in rows:
                    state = _decode_sqlite_run_state(raw_state)
                    _upsert_sqlite_summary(connection, state)
            projection_rows = connection.execute(
                """
                select runs.run_id, runs.state_json
                from runs join run_summaries using (run_id)
                where run_summaries.detail_projection_json = ''
                order by runs.run_id
                """
            )
            for _run_id, raw_state in projection_rows:
                state = _decode_sqlite_run_state(raw_state)
                _upsert_sqlite_summary(connection, state)
            _initialize_workflow_deadline_index(connection)

    def _connection(self):
        if self.read_only:
            return _sqlite_connection(self.db_path, read_only=True)
        return _sqlite_connection(self.db_path)


def create_run_store(state_dir: Path, storage: str):
    if storage == "json":
        return JsonRunStore(state_dir)
    if storage == "sqlite":
        return SqliteRunStore(state_dir)
    raise ValueError(f"unsupported run storage: {storage}")


def read_existing_run_state(state_dir: Path, storage: str, run_id: str, *, reject_duplicates=False) -> RunState:
    """Read one bounded run document without creating directories or upgrading a store."""
    if not isinstance(run_id, str) or not re.fullmatch(r"run_[A-Za-z0-9_-]{1,123}", run_id):
        raise ValueError("a valid local run ID is required")
    root = Path(state_dir)
    try:
        if storage == "json":
            runs = root / "runs"
            if root.is_symlink() or runs.is_symlink():
                raise ValueError("invalid run directory")
            state = _read_json_run_state(runs / (run_id + ".json"), reject_duplicates=reject_duplicates)
        elif storage == "sqlite":
            db_path = root / "runs.sqlite3"
            _validate_read_only_database(root, db_path)
            with _sqlite_connection(db_path, read_only=True) as db:
                row = db.execute(
                    """select state_json from runs where run_id = ? and typeof(state_json) = 'text'
                       and length(cast(state_json as blob)) <= ?""",
                    (run_id, MAX_SQLITE_RUN_STATE_BYTES),
                ).fetchone()
            if row is None:
                raise ValueError("no readable run record")
            state = _decode_sqlite_run_state(row[0], reject_duplicates=reject_duplicates)
        else:
            raise ValueError("unsupported run storage")
        if not isinstance(state, dict) or state.get("run_id") != run_id:
            raise ValueError("invalid run document")
    except (OSError, ValueError, RecursionError, sqlite3.Error):
        raise ValueError("local run state is unavailable") from None
    return state


class JsonControlStore:
    """Persist control-plane registry and audit metadata as JSON files."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.workflows_dir = self.state_dir / "workflows"
        self.index_path = self.workflows_dir / "index.json"
        self.audit_path = self.state_dir / "audit.log.jsonl"
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def load_index(self) -> Dict[str, WorkflowRecord]:
        try:
            index = _read_json_control_index(self.index_path)
        except FileNotFoundError:
            return {}
        if not isinstance(index, dict):
            raise ValueError("workflow index must be an object")
        return index

    def get_workflow_record(self, workflow_id: str, version: str) -> WorkflowRecord:
        index = self.load_index()
        key = _workflow_record_key(workflow_id, version)
        if key not in index:
            raise ValueError(f"workflow version not found: {workflow_id}@{version}")
        return index[key]

    def save_index(self, index: Dict[str, WorkflowRecord]) -> None:
        self.index_path.write_bytes(_encode_json_control_index(index))

    def count_workflow_records(self) -> int:
        """Count JSON registry records while preserving the complete-list API."""

        return len(self.load_index())

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read a bounded JSON control window with aggregate totals."""

        _validate_snapshot_limit(limit)
        index = self.load_index()
        records = sorted(
            index.values(),
            key=lambda record: (str(record.get("workflow_id", "")), str(record.get("version", ""))),
        )
        status_counts = Counter(str(record.get("status", "other")) for record in records)
        audit_events = self.list_audit_events(limit=limit)
        audit_total = 0
        if self.audit_path.exists():
            with self.audit_path.open("r", encoding="utf-8") as handle:
                audit_total = sum(
                    1 for line in _iter_bounded_audit_lines(handle) if line.strip()
                )
        return {
            "workflow_total": len(records),
            "workflow_status_counts": dict(status_counts),
            "workflows": records[-limit:],
            "audit_total": audit_total,
            "audit_events": audit_events,
        }

    def append_audit(self, event: AuditEvent) -> None:
        self.append_audit_batch([event])

    def append_audit_batch(self, events: List[AuditEvent]) -> None:
        """Append one logical audit emission as a single file write."""

        if not isinstance(events, list):
            raise ValueError("audit events must be a list")
        payload = "".join(
            _encode_audit_event(event) + "\n"
            for event in events
        )
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(payload)

    def append_audit_batch_if_missing(
        self, events: List[AuditEvent], *, write_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        """Append only canonical payloads not already present."""

        missing = [event for event in events if not self.audit_event_exists(event)]
        if missing:
            if write_guard is not None:
                write_guard()
            self.append_audit_batch(missing)

    def list_audit_events(
        self,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
        limit: int = None,
    ) -> List[AuditEvent]:
        """Return audit events, optionally retaining only the newest matches."""

        _validate_audit_event_limit(limit)
        events = deque(maxlen=limit) if limit is not None else []
        for event in self._iter_audit_events():
            if _audit_event_matches(event, workflow_id=workflow_id, version=version,
                                    run_id=run_id, event_type=event_type):
                events.append(event)
        return list(events)

    def _iter_audit_events(self):
        if not self.audit_path.exists():
            return
        with self.audit_path.open("r", encoding="utf-8") as handle:
            for line in _iter_bounded_audit_lines(handle):
                if line.strip():
                    yield _decode_audit_event(line)

    def iter_run_audit_events(self, run_id: str):
        """Stream one run's evidence in append order without retaining history."""
        for event in self._iter_audit_events():
            if event.get("run_id") == run_id:
                yield event

    def audit_event_exists(self, event: AuditEvent) -> bool:
        """Return whether one canonical audit payload is already persisted."""

        expected = _encode_audit_event(event)
        if not self.audit_path.exists():
            return False
        with self.audit_path.open("r", encoding="utf-8") as handle:
            for line in _iter_bounded_audit_lines(handle):
                if not line.strip():
                    continue
                try:
                    candidate = _decode_audit_event(line)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if json.dumps(candidate, ensure_ascii=False, sort_keys=True) == expected:
                    return True
        return False

    def audit_event_type_exists_for_run(self, run_id: str, event_type: str) -> bool:
        """Check one run/event projection without retaining audit history."""

        if not self.audit_path.exists():
            return False
        with self.audit_path.open("r", encoding="utf-8") as handle:
            for line in _iter_bounded_audit_lines(handle):
                if not line.strip():
                    continue
                try:
                    candidate = _decode_audit_event(line)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if _audit_event_matches(
                    candidate,
                    run_id=str(run_id),
                    event_type=str(event_type),
                ):
                    return True
        return False

    def audit_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """Count audit event types for selected runs without retaining payloads."""

        selected = {str(run_id) for run_id in run_ids if str(run_id)}
        counts = {}
        if not selected or not self.audit_path.exists():
            return counts
        with self.audit_path.open("r", encoding="utf-8") as handle:
            for line in _iter_bounded_audit_lines(handle):
                if not line.strip():
                    continue
                event = _decode_audit_event(line)
                if not isinstance(event, dict):
                    raise ValueError("audit event must be an object")
                run_id = str(event.get("run_id", ""))
                if run_id not in selected:
                    continue
                run_counts = counts.setdefault(run_id, Counter())
                run_counts[str(event.get("type", "event"))] += 1
        return {run_id: dict(counter) for run_id, counter in counts.items()}

    def verify_audit_integrity(self) -> Dict[str, object]:
        """Report that JSON audit storage has no durable chain contract."""

        return {
            "schema_version": AUDIT_INTEGRITY_SCHEMA_VERSION,
            "status": "legacy_unsealed",
            "algorithm": "",
            "event_count": len(self.list_audit_events()),
            "head_digest": "",
            "first_invalid_sequence": 0,
            "reason": "sqlite_storage_required",
        }


class SqliteControlStore:
    """Persist workflow registry and audit metadata in SQLite."""

    def __init__(self, state_dir: Path, *, read_only: bool = False):
        self.state_dir = Path(state_dir)
        self.read_only = read_only
        self.workflows_dir = self.state_dir / "workflows"
        self.index_path = self.workflows_dir / "index.json"
        self.audit_path = self.state_dir / "audit.log.jsonl"
        self.db_path = self.state_dir / "control.sqlite3"
        if read_only:
            _validate_read_only_database(self.state_dir, self.db_path)
            return
        ensure_current_state_layout(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self._initialize()
        self._import_json_state()

    def load_index(self) -> Dict[str, WorkflowRecord]:
        with self._connection() as connection:
            rows = connection.execute(
                "select record_key, record_json from workflow_versions order by record_key"
            ).fetchall()
        return {str(row[0]): _decode_sqlite_workflow_record(row[1]) for row in rows}

    def get_workflow_record(self, workflow_id: str, version: str) -> WorkflowRecord:
        key = _workflow_record_key(workflow_id, version)
        with self._connection() as connection:
            row = connection.execute(
                "select record_json from workflow_versions where record_key = ?",
                (key,),
            ).fetchone()
        if row is None:
            raise ValueError(f"workflow version not found: {workflow_id}@{version}")
        return _decode_sqlite_workflow_record(row[0])

    def resolve_workflow_version(self, workflow_id: str, requested: str) -> str:
        """Resolve an exact version or an indexed alias in one SQLite snapshot."""

        workflow_id = str(workflow_id)
        requested = str(requested)
        with self._connection() as connection, _sqlite_read_snapshot(connection):
            exact = connection.execute(
                "select 1 from workflow_versions where record_key = ? limit 1",
                (_workflow_record_key(workflow_id, requested),),
            ).fetchone()
            if exact is not None:
                return requested
            if not self.read_only or _workflow_alias_index_exists(connection):
                matches = [
                    str(record.get("version", ""))
                    for _, record in _iter_indexed_workflow_alias_records(
                        connection, workflow_id, requested, published_only=True
                    )
                ]
            else:
                # Read-only access to an older database must not backfill it.
                matches = []
                for _, raw_record in _iter_workflow_records_for_id(connection, workflow_id):
                    record = _decode_sqlite_workflow_record(raw_record)
                    if record.get("status") == "published" and requested in _sqlite_record_aliases(record):
                        matches.append(str(record.get("version", "")))
        matches = sorted(version for version in matches if version)
        if len(matches) > 1:
            raise ValueError(f"workflow alias is ambiguous: {workflow_id}@{requested}")
        return matches[0] if matches else requested

    def count_workflow_records(self) -> int:
        """Count published registry rows without loading their JSON records."""

        with self._connection() as connection:
            return int(
                connection.execute("select count(*) from workflow_versions").fetchone()[0]
            )

    def iter_workflow_records(self):
        """Stream published registry records in stable key order."""

        with self._connection() as connection:
            rows = connection.execute(
                "select record_key, record_json from workflow_versions order by record_key"
            )
            for record_key, record_json in rows:
                yield str(record_key), _decode_sqlite_workflow_record(record_json)

    def count_referenced_artifacts(self) -> int:
        """Count distinct safe-looking artifact references in SQLite."""

        with self._connection() as connection:
            row = connection.execute(
                """
                select count(distinct artifact)
                from workflow_versions
                where artifact like 'workflows/%'
                  and artifact like '%.json'
                  and artifact <> 'workflows/index.json'
                  and artifact not like '%\\%'
                  and artifact not like '%//%'
                  and artifact not like '%/./%'
                  and artifact not like '%/../%'
                """
            ).fetchone()
        return int(row[0])

    def artifact_reference_exists(self, relative: str) -> bool:
        """Check one normalized artifact reference without loading the registry."""

        with self._connection() as connection:
            row = connection.execute(
                "select 1 from workflow_versions where artifact = ? limit 1",
                (str(relative),),
            ).fetchone()
        return row is not None

    def audit_event_type_exists_for_run(self, run_id: str, event_type: str) -> bool:
        """Check one run/event projection without loading audit payloads."""

        with self._connection() as connection:
            row = connection.execute(
                "select 1 from audit_events where run_id = ? and event_type = ? limit 1",
                (str(run_id), str(event_type)),
            ).fetchone()
        return row is not None

    def save_index(self, index: Dict[str, WorkflowRecord]) -> None:
        serialized_records = [
            (
                key,
                record,
                _encode_sqlite_workflow_record(record),
            )
            for key, record in index.items()
        ]
        with self._connection() as connection:
            connection.execute("delete from workflow_alias_index")
            connection.execute("delete from workflow_versions")
            connection.executemany(
                """
                insert into workflow_versions (
                    record_key,
                    workflow_id,
                    name,
                    version,
                    status,
                    checksum,
                    artifact,
                    published_at,
                    deprecated_at,
                    record_json
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        key,
                        str(record.get("workflow_id", "")),
                        str(record.get("name", "")),
                        str(record.get("version", "")),
                        str(record.get("status", "")),
                        str(record.get("checksum", "")),
                        str(record.get("artifact", "")),
                        str(record.get("published_at", "")),
                        str(record.get("deprecated_at", "")),
                        serialized,
                    )
                    for key, record, serialized in serialized_records
                ],
            )
            for key, record, _ in serialized_records:
                _sync_workflow_alias_index(connection, key, record)

    def publish_workflow_record(
        self,
        record: WorkflowRecord,
        *,
        artifact_path: Path = None,
        audit_event: AuditEvent,
    ) -> WorkflowRecord:
        """Insert one immutable registry record and its audit row atomically."""

        workflow_id = str(record.get("workflow_id", ""))
        version = str(record.get("version", ""))
        key = _workflow_record_key(workflow_id, version)
        serialized_record = _encode_sqlite_workflow_record(record)
        with self._connection() as connection:
            connection.execute("begin immediate")
            row = connection.execute(
                "select record_json from workflow_versions where record_key = ?",
                (key,),
            ).fetchone()
            if row is not None:
                try:
                    existing = _decode_sqlite_workflow_record(row[0])
                except (TypeError, ValueError, json.JSONDecodeError) as error:
                    raise ValueError("workflow registry record is invalid") from error
                if str(existing.get("checksum", "")) != str(record.get("checksum", "")):
                    raise ValueError(
                        f"published workflow version is immutable: {workflow_id}@{version}"
                    )
                return existing

            if artifact_path is not None:
                _require_publish_artifact(
                    artifact_path,
                    str(record.get("checksum", "")),
                    root=self.state_dir,
                )

            connection.execute(
                """
                insert into workflow_versions (
                    record_key,
                    workflow_id,
                    name,
                    version,
                    status,
                    checksum,
                    artifact,
                    published_at,
                    deprecated_at,
                    record_json
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    workflow_id,
                    str(record.get("name", "")),
                    version,
                    str(record.get("status", "")),
                    str(record.get("checksum", "")),
                    str(record.get("artifact", "")),
                    str(record.get("published_at", "")),
                    str(record.get("deprecated_at", "")),
                    serialized_record,
                ),
            )
            _sync_workflow_alias_index(connection, key, record)
            _append_audit_connection(connection, audit_event)
            return dict(record)

    def cleanup_unregistered_artifact(
        self,
        record_key: str,
        artifact_path: Path,
        checksum: str,
    ) -> bool:
        """Remove a newly-created artifact only while its registry key is absent."""

        with self._connection() as connection:
            connection.execute("begin immediate")
            row = connection.execute(
                "select 1 from workflow_versions where record_key = ?",
                (str(record_key),),
            ).fetchone()
            if row is not None:
                return False
            if not _publish_artifact_matches(
                artifact_path, checksum, root=self.state_dir
            ):
                return False
            try:
                artifact_path.unlink()
            except FileNotFoundError:
                return False
            return True

    def deprecate_workflow_record(
        self,
        workflow_id: str,
        version: str,
        *,
        deprecated_at: str,
        expected_checksum: str = "",
        expected_aliases: Optional[List[str]] = None,
        audit_event: AuditEvent,
    ) -> WorkflowRecord:
        """Deprecate one registry record and its audit row atomically."""

        if not isinstance(expected_checksum, str) or bool(expected_checksum) != (
            expected_aliases is not None
        ):
            raise ValueError("workflow deprecation precondition is incomplete")
        key = _workflow_record_key(workflow_id, version)
        with self._connection() as connection:
            connection.execute("begin immediate")
            row = connection.execute(
                "select record_json from workflow_versions where record_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                raise ValueError(f"workflow version not found: {workflow_id}@{version}")
            try:
                current = _decode_sqlite_workflow_record(row[0])
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError("workflow registry record is invalid") from error
            record = dict(current)
            was_deprecated = record.get("status") == "deprecated"
            aliases = _sqlite_record_aliases(record)
            if expected_checksum:
                if expected_aliases is None:
                    raise ValueError("workflow deprecation precondition is incomplete")
                if (
                    str(record.get("checksum", "")) != str(expected_checksum)
                    or sorted(aliases) != sorted(str(alias) for alias in expected_aliases)
                ):
                    raise ValueError("workflow deprecation precondition failed")
            changed = bool(aliases) or not was_deprecated
            if aliases:
                record.pop("aliases", None)
            if not was_deprecated:
                record["status"] = "deprecated"
                record["deprecated_at"] = str(deprecated_at)
            if not changed:
                return record

            connection.execute(
                "update workflow_versions set status = ?, deprecated_at = ?, record_json = ? where record_key = ?",
                (
                    str(record.get("status", "deprecated")),
                    str(record.get("deprecated_at", "")),
                    _encode_sqlite_workflow_record(record),
                    key,
                ),
            )
            _sync_workflow_alias_index(connection, key, record)
            if not was_deprecated:
                _append_audit_connection(connection, audit_event)
            return record

    def promote_workflow_alias(
        self,
        workflow_id: str,
        version: str,
        alias: str,
        *,
        expected_current_version: str = "",
        audit_event: AuditEvent,
    ) -> WorkflowRecord:
        """Atomically move one alias and append its audit event in SQLite."""

        with self._connection() as connection:
            connection.execute("begin immediate")
            target_key = _workflow_record_key(workflow_id, version)
            target_row = connection.execute(
                "select record_json from workflow_versions where record_key = ?",
                (target_key,),
            ).fetchone()
            if target_row is None:
                raise ValueError(f"workflow version not found: {workflow_id}@{version}")
            target = dict(_decode_sqlite_workflow_record(target_row[0]))
            if target.get("status") != "published":
                raise ValueError(
                    f"workflow version is not published: {workflow_id}@{version}"
                )

            current_versions = []
            changed_records = []
            rows = _iter_indexed_workflow_alias_records(connection, workflow_id, alias)
            for record_key, existing in rows:
                existing_aliases = _sqlite_record_aliases(existing)
                if existing.get("status") == "published":
                    current_versions.append(str(existing.get("version", "")))
                updated = dict(existing)
                existing_aliases = [value for value in existing_aliases if value != alias]
                if existing_aliases:
                    updated["aliases"] = existing_aliases
                else:
                    updated.pop("aliases", None)
                changed_records.append((str(record_key), updated))
            current_versions.sort()
            if expected_current_version and current_versions != [
                str(expected_current_version)
            ]:
                raise ValueError(
                    f"workflow alias precondition failed: {workflow_id}@{alias}"
                )
            if current_versions == [version] and alias in _sqlite_record_aliases(target):
                return target

            changed_keys = {key for key, _updated in changed_records}
            updated_by_key = {key: updated for key, updated in changed_records}
            target = dict(updated_by_key.get(target_key, target))
            target_aliases = _sqlite_record_aliases(target)
            if alias not in target_aliases:
                target_aliases.append(alias)
                target["aliases"] = sorted(set(target_aliases))
                updated_by_key[target_key] = target
                changed_keys.add(target_key)

            if changed_keys:
                serialized_updates = [
                    (_encode_sqlite_workflow_record(updated_by_key[key]), key)
                    for key in sorted(changed_keys)
                ]
                connection.executemany(
                    "update workflow_versions set record_json = ? where record_key = ?",
                    serialized_updates,
                )
                for key in sorted(changed_keys):
                    _sync_workflow_alias_index(connection, key, updated_by_key[key])
                _append_audit_connection(connection, audit_event)
            return target

    def append_audit(self, event: AuditEvent) -> None:
        self.append_audit_batch([event])

    def append_audit_batch(self, events: List[AuditEvent]) -> None:
        """Append one logical audit emission in one SQLite transaction."""

        if not isinstance(events, list):
            raise ValueError("audit events must be a list")
        with self._connection() as connection:
            connection.execute("begin immediate")
            for event in events:
                _append_audit_connection(connection, event)

    def append_audit_batch_if_missing(
        self, events: List[AuditEvent], *, write_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        """Atomically append only canonical payloads not already present."""

        if not isinstance(events, list):
            raise ValueError("audit events must be a list")
        with self._connection() as connection:
            connection.execute("begin immediate")
            if write_guard is not None:
                write_guard()
            for event in events:
                payload_json = _encode_audit_event(event)
                exists = connection.execute(
                    "select 1 from audit_events where payload_json = ? limit 1",
                    (payload_json,),
                ).fetchone()
                if exists is None:
                    _append_audit_connection(connection, event)

    def verify_audit_integrity(self) -> Dict[str, object]:
        with self._connection() as connection:
            return _verify_audit_integrity_connection(connection)

    def lookup_trigger_idempotency(
        self, workflow_id: str, workflow_version: str, idempotency_key: str
    ):
        """Read an existing claim without creating or modifying it."""
        # mode=rw retains normal runtime locking but cannot recreate a state
        # database that disappeared after the store was initialized.
        with sqlite_connection(self.db_path, mode="rw") as connection:
            row = _select_trigger_idempotency_row(
                connection, workflow_id, workflow_version, idempotency_key
            )
        return None if row is None else _trigger_idempotency_row(row)

    def claim_trigger_idempotency(
        self,
        workflow_id: str,
        workflow_version: str,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> Dict[str, object]:
        """Atomically reserve one trigger key before executing its side effects."""

        now = _utc_now()
        with self._connection() as connection:
            connection.execute("begin immediate")
            row = _select_trigger_idempotency_row(
                connection, workflow_id, workflow_version, idempotency_key
            )
            if row is None:
                connection.execute(
                    """
                    insert into trigger_idempotency (
                        workflow_id, workflow_version, idempotency_key,
                        request_fingerprint, status, response_json, created_at, updated_at
                    ) values (?, ?, ?, ?, 'pending', '', ?, ?)
                    """,
                    (
                        workflow_id,
                        workflow_version,
                        idempotency_key,
                        request_fingerprint,
                        now,
                        now,
                    ),
                )
                return {
                    "status": "claimed",
                    "request_fingerprint": request_fingerprint,
                    "response_json": "",
                }
            return _trigger_idempotency_row(row)

    def complete_trigger_idempotency(
        self,
        workflow_id: str,
        workflow_version: str,
        idempotency_key: str,
        request_fingerprint: str,
        response: Dict[str, object],
    ) -> None:
        """Persist only the compact trigger response after execution completes."""

        response_json = _encode_sqlite_trigger_response(response)
        with self._connection() as connection:
            updated = connection.execute(
                """
                update trigger_idempotency
                set status = 'completed', response_json = ?, updated_at = ?
                where workflow_id = ? and workflow_version = ? and idempotency_key = ?
                  and request_fingerprint = ? and status = 'pending'
                """,
                (
                    response_json,
                    _utc_now(),
                    workflow_id,
                    workflow_version,
                    idempotency_key,
                    request_fingerprint,
                ),
            ).rowcount
            if updated != 1:
                raise ValueError("trigger idempotency claim is no longer pending")

    def mark_trigger_idempotency_unresolved(
        self,
        workflow_id: str,
        workflow_version: str,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> None:
        """Fail closed when execution outcome is not known to be safe to replay."""

        with self._connection() as connection:
            connection.execute(
                """
                update trigger_idempotency
                set status = 'unresolved', updated_at = ?
                where workflow_id = ? and workflow_version = ? and idempotency_key = ?
                  and request_fingerprint = ? and status = 'pending'
                """,
                (
                    _utc_now(),
                    workflow_id,
                    workflow_version,
                    idempotency_key,
                    request_fingerprint,
                ),
            )

    def list_audit_events(
        self,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
        limit: int = None,
    ) -> List[AuditEvent]:
        """Return audit events, applying filters and a newest-first storage bound."""

        _validate_audit_event_limit(limit)
        clauses = []
        parameters = []
        for column, value in (
            ("workflow_id", workflow_id),
            ("workflow_version", version),
            ("run_id", run_id),
            ("event_type", event_type),
        ):
            if value:
                clauses.append(f"{column} = ?")
                parameters.append(value)
        query = "select payload_json from audit_events"
        if clauses:
            query += " where " + " and ".join(clauses)
        query += " order by sequence"
        if limit is not None:
            query += " desc limit ?"
            parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(query, parameters).fetchall()
        events = [_decode_audit_event(row[0]) for row in rows]
        if limit is not None:
            events.reverse()
        return events

    def iter_run_audit_events(self, run_id: str):
        """Read one indexed run in sequence order from one cursor."""
        with self._connection() as connection:
            for (payload,) in connection.execute(
                "select payload_json from audit_events where run_id = ? order by sequence", (run_id,)
            ):
                event = _decode_audit_event(payload)
                if event.get("run_id") != run_id:
                    raise ValueError("run audit identity is inconsistent")
                yield event

    def audit_page(
        self,
        max_items: int,
        *,
        before_sequence: int = 0,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
    ) -> Dict[str, object]:
        """Read one cursor-bounded audit page without retaining the history."""
        with self._connection() as connection:
            return _audit_page_from_connection(
                connection, max_items, before_sequence=before_sequence,
                workflow_id=workflow_id, version=version, run_id=run_id, event_type=event_type,
            )

    def audit_event_exists(self, event: AuditEvent) -> bool:
        """Return whether one canonical audit payload is already persisted."""

        payload_json = _encode_audit_event(event)
        with self._connection() as connection:
            row = connection.execute(
                "select 1 from audit_events where payload_json = ? limit 1",
                (payload_json,),
            ).fetchone()
        return row is not None

    def audit_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """Count audit event types for selected runs without loading payloads."""

        selected = [str(run_id) for run_id in run_ids if str(run_id)]
        if not selected:
            return {}
        with self._connection() as connection:
            return self._audit_event_type_counts(connection, selected)

    @staticmethod
    def _audit_event_type_counts(connection, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        rows = connection.execute(
            f"""
            select run_id, event_type, count(*)
            from audit_events
            where run_id in ({placeholders})
            group by run_id, event_type
            order by run_id, event_type
            """,
            run_ids,
        ).fetchall()
        counts = {}
        for run_id, event_type, count in rows:
            counts.setdefault(str(run_id), {})[str(event_type)] = int(count)
        return counts

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read recent registry and audit rows plus totals in one SQLite view."""

        with self._connection() as connection:
            workflow_total = int(
                connection.execute("select count(*) from workflow_versions").fetchone()[0]
            )
            workflow_status_rows = connection.execute(
                """
                select status, count(*) from workflow_versions
                group by status order by status
                """
            ).fetchall()
            workflow_rows = connection.execute(
                """
                select record_json from workflow_versions
                order by published_at desc, record_key desc
                limit ?
                """,
                (limit,),
            ).fetchall()
            audit_total = int(
                connection.execute("select count(*) from audit_events").fetchone()[0]
            )
            audit_rows = connection.execute(
                """
                select payload_json from audit_events
                order by sequence desc
                limit ?
                """,
                (limit,),
            ).fetchall()
        return {
            "workflow_total": workflow_total,
            "workflow_status_counts": {
                str(status): int(count) for status, count in workflow_status_rows
            },
            "workflows": [
                _decode_sqlite_workflow_record(row[0]) for row in reversed(workflow_rows)
            ],
            "audit_total": audit_total,
            "audit_events": [
                _decode_audit_event(row[0]) for row in reversed(audit_rows)
            ],
        }

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("begin immediate")
            connection.execute(
                """
                create table if not exists workflow_versions (
                    record_key text primary key,
                    workflow_id text not null,
                    name text not null,
                    version text not null,
                    status text not null,
                    checksum text not null,
                    artifact text not null,
                    published_at text not null,
                    deprecated_at text not null,
                    record_json text not null
                )
                """
            )
            connection.execute(
                """
                create table if not exists audit_events (
                    sequence integer primary key autoincrement,
                    event_type text not null,
                    workflow_id text not null,
                    workflow_version text not null,
                    run_id text not null,
                    timestamp text not null,
                    payload_json text not null,
                    prev_digest text not null default '',
                    digest text not null default ''
                )
                """
            )
            connection.execute(
                """
                create table if not exists trigger_idempotency (
                    workflow_id text not null,
                    workflow_version text not null,
                    idempotency_key text not null,
                    request_fingerprint text not null,
                    status text not null,
                    response_json text not null,
                    created_at text not null,
                    updated_at text not null,
                    primary key (workflow_id, workflow_version, idempotency_key)
                )
                """
            )
            _ensure_audit_integrity_schema(connection)
            connection.execute(
                "create index if not exists audit_events_run_sequence_idx "
                "on audit_events(run_id, sequence)"
            )
            connection.execute(
                "create index if not exists audit_events_type_sequence_idx "
                "on audit_events(event_type, sequence)"
            )
            _initialize_workflow_alias_index(connection)

    def _import_json_state(self) -> None:
        if self.index_path.exists() and not self.load_index():
            index = _read_json_control_index(self.index_path)
            if isinstance(index, dict):
                self.save_index(index)

        if self.audit_path.exists() and not self.list_audit_events():
            with self.audit_path.open("r", encoding="utf-8") as handle:
                for line in _iter_bounded_audit_lines(handle):
                    if line.strip():
                        event = _decode_audit_event(line)
                        self.append_audit(event)

    def _connection(self):
        if self.read_only:
            return _sqlite_connection(self.db_path, read_only=True)
        return _sqlite_connection(self.db_path)


def create_control_store(state_dir: Path, storage: str):
    if storage == "json":
        return JsonControlStore(state_dir)
    if storage == "sqlite":
        return SqliteControlStore(state_dir)
    raise ValueError(f"unsupported control storage: {storage}")


def rebuild_audit_integrity(database: Path) -> Dict[str, object]:
    """Recompute the SQLite audit chain after an intentional row cutover."""

    with sqlite_connection(Path(database)) as connection:
        connection.execute("begin immediate")
        _rebuild_audit_integrity_connection(connection)
        connection.commit()
        return _verify_audit_integrity_connection(connection)


def verify_audit_integrity(database: Path) -> Dict[str, object]:
    """Verify one SQLite audit database without returning event payloads."""

    with sqlite_connection(Path(database), mode="ro") as connection:
        return _verify_audit_integrity_connection(connection)


def _validate_read_only_database(state_dir: Path, db_path: Path) -> None:
    """Require existing current state without repairing or initializing it.

    The caller must control a stable trusted local path. SQLite opens by path;
    this check is not a descriptor-bound defense against concurrent replacement.
    """

    validate_current_state_marker(state_dir)
    if not stat.S_ISREG(db_path.lstat().st_mode):
        raise ValueError("read-only SQLite database must be a regular file")


def _sqlite_connection(db_path: Path, *, read_only: bool = False):
    return sqlite_connection(db_path, mode="ro" if read_only else "rwc")


@contextmanager
def _sqlite_read_snapshot(connection):
    """Use one snapshot while preserving a caller-owned transaction."""

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("begin")
    try:
        yield connection
    finally:
        if owns_transaction:
            connection.rollback()


def _audit_page_from_connection(
    connection, max_items: int, *, before_sequence: int = 0,
    workflow_id: str = "", version: str = "", run_id: str = "", event_type: str = "",
) -> Dict[str, object]:
    """Read one bounded page and its count from the same SQLite snapshot."""

    _validate_audit_event_limit(max_items)
    if isinstance(before_sequence, bool) or not isinstance(before_sequence, int) or before_sequence < 0:
        raise ValueError("audit page cursor must be a non-negative integer")
    clauses = []
    parameters = []
    for column, value in (("workflow_id", workflow_id), ("workflow_version", version),
                          ("run_id", run_id), ("event_type", event_type)):
        if value:
            clauses.append(f"{column} = ?")
            parameters.append(value)
    where = " where " + " and ".join(clauses) if clauses else ""
    cursor_clause = ""
    if before_sequence:
        cursor_clause = (" and " if where else " where ") + "sequence < ?"
        parameters.append(before_sequence)
    with _sqlite_read_snapshot(connection):
        total_parameters = list(parameters[:-1]) if before_sequence else list(parameters)
        total = int(connection.execute("select count(*) from audit_events" + where, total_parameters).fetchone()[0])
        rows = connection.execute(
            "select sequence, payload_json from audit_events" + where + cursor_clause + " order by sequence desc limit ?",
            parameters + [max_items + 1],
        ).fetchall()
    has_more = len(rows) > max_items
    selected = rows[:max_items]
    events = [{"sequence": int(sequence), "event": _decode_audit_event(payload_json)}
              for sequence, payload_json in reversed(selected)]
    return {"total": total, "items": events, "has_more": has_more,
            "next_cursor": int(selected[-1][0]) if has_more and selected else 0}


def _event_value(event: Dict[str, object], key: str, default: str) -> str:
    value = event.get(key, default)
    return str(value) if value is not None else default


def _workflow_record_key(workflow_id: str, version: str) -> str:
    return f"{workflow_id}@{version}"


def _require_publish_artifact(path: Path, checksum: str, *, root: Path) -> None:
    if not _publish_artifact_matches(path, checksum, root=root):
        raise ValueError("published workflow artifact unavailable")


def _publish_artifact_matches(path: Path, checksum: str, *, root: Path) -> bool:
    value = Path(path)
    if _path_has_symlink_component(Path(root), value):
        return False
    try:
        details = value.lstat()
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
            return False
        payload = read_workflow_artifact(value)
    except (OSError, UnicodeDecodeError, TypeError, ValueError, json.JSONDecodeError):
        return False
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return bool(checksum) and hashlib.sha256(canonical.encode("utf-8")).hexdigest() == str(checksum)


def _path_has_symlink_component(root: Path, path: Path) -> bool:
    try:
        relative = Path(path).relative_to(Path(root))
    except ValueError:
        return True
    current = Path(root)
    try:
        if stat.S_ISLNK(current.lstat().st_mode):
            return True
    except OSError:
        return True
    for part in relative.parts:
        current = current / part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def _sqlite_record_aliases(record: WorkflowRecord) -> List[str]:
    aliases = record.get("aliases", [])
    if not isinstance(aliases, list):
        return []
    return [str(alias) for alias in aliases if str(alias)]


def _workflow_alias_index_exists(connection) -> bool:
    return connection.execute(
        "select 1 from sqlite_master where type = 'table' and name = 'workflow_alias_index'"
    ).fetchone() is not None


def _initialize_workflow_alias_index(connection) -> None:
    """Build the derived alias membership index once inside initialization."""

    if _workflow_alias_index_exists(connection):
        return
    connection.execute(
        """
        create table workflow_alias_index (
            workflow_id text not null,
            alias text not null,
            record_key text not null,
            primary key (workflow_id, alias, record_key),
            foreign key (record_key) references workflow_versions(record_key) on delete cascade
        )
        """
    )
    connection.execute("create index workflow_alias_index_by_record on workflow_alias_index(record_key)")
    # Registry writers have always encoded the fixed ASCII key literally.
    # Decode candidates rather than treating text occurrence as membership.
    rows = connection.execute(
        """select record_key, record_json from workflow_versions
           where instr(record_json, '"aliases"') > 0"""
    )
    for record_key, raw_record in rows:
        _sync_workflow_alias_index(connection, str(record_key), _decode_sqlite_workflow_record(raw_record))


def _sync_workflow_alias_index(connection, record_key: str, record: WorkflowRecord) -> None:
    connection.execute("delete from workflow_alias_index where record_key = ?", (record_key,))
    workflow_id = str(record.get("workflow_id", ""))
    aliases = sorted(set(_sqlite_record_aliases(record)))
    connection.executemany(
        "insert into workflow_alias_index (workflow_id, alias, record_key) values (?, ?, ?)",
        ((workflow_id, alias, record_key) for alias in aliases),
    )


def _iter_indexed_workflow_alias_records(connection, workflow_id: str, alias: str, *, published_only: bool = False):
    """Read just the indexed holders; the full record remains authoritative."""

    status_filter = "and v.status = 'published'" if published_only else ""
    limit = "limit 2" if published_only else ""
    rows = connection.execute(
        f"""
        select a.record_key, v.workflow_id, v.version, v.status, v.record_json
        from workflow_alias_index a
        cross join workflow_versions v on v.record_key = a.record_key
        where a.workflow_id = ? and a.alias = ? {status_filter}
        order by a.record_key {limit}
        """,
        (workflow_id, alias),
    )
    for record_key, indexed_workflow_id, version, status, raw_record in rows:
        record = _decode_sqlite_workflow_record(raw_record)
        if (
            not version
            or indexed_workflow_id != workflow_id
            or record_key != _workflow_record_key(workflow_id, version)
            or str(record.get("workflow_id", "")) != workflow_id
            or str(record.get("version", "")) != version
            or str(record.get("status", "")) != status
            or alias not in _sqlite_record_aliases(record)
        ):
            raise ValueError("SQLite workflow alias projection is inconsistent")
        yield str(record_key), record


def _iter_workflow_records_for_id(connection, workflow_id: str):
    """Stream one workflow's registry records without loading other workflows."""

    return connection.execute(
        """
        select record_key, record_json
        from workflow_versions
        where workflow_id = ?
        order by record_key
        """,
        (str(workflow_id),),
    )


def _append_audit_connection(connection, event: AuditEvent) -> None:
    previous_row = connection.execute(
        "select digest from audit_events order by sequence desc limit 1"
    ).fetchone()
    previous_digest = (
        str(previous_row[0]) if previous_row and previous_row[0] is not None else ""
    )
    payload_json = _encode_audit_event(event)
    connection.execute(
        """
        insert into audit_events (
            event_type,
            workflow_id,
            workflow_version,
            run_id,
            timestamp,
            payload_json,
            prev_digest,
            digest
        )
        values (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _event_value(event, "type", "event"),
            _event_value(event, "workflow_id", ""),
            _event_value(event, "workflow_version", ""),
            _event_value(event, "run_id", ""),
            _event_value(event, "timestamp", ""),
            payload_json,
            previous_digest,
            "",
        ),
    )
    sequence = int(connection.execute("select last_insert_rowid()").fetchone()[0])
    digest = _audit_digest(sequence, previous_digest, event)
    connection.execute(
        "update audit_events set digest = ? where sequence = ?",
        (digest, sequence),
    )


def _ensure_audit_integrity_schema(connection) -> None:
    columns = {
        str(row[1])
        for row in connection.execute('pragma table_info("audit_events")').fetchall()
    }
    if columns == _LEGACY_AUDIT_COLUMNS:
        connection.execute(
            "alter table audit_events add column prev_digest text not null default ''"
        )
        connection.execute(
            "alter table audit_events add column digest text not null default ''"
        )
        _rebuild_audit_integrity_connection(connection)
        return
    if columns != _CURRENT_AUDIT_COLUMNS:
        raise ValueError("SQLite table has an incompatible audit_events layout")


def _rebuild_audit_integrity_connection(connection) -> None:
    previous_digest = _AUDIT_GENESIS_DIGEST
    rows = connection.execute(
        "select sequence, payload_json from audit_events order by sequence"
    )
    for sequence, payload_json in rows:
        try:
            payload = _decode_audit_event(payload_json)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("audit event payload is invalid") from error
        if not isinstance(payload, dict):
            raise ValueError("audit event payload is invalid")
        digest = _audit_digest(int(sequence), previous_digest, payload)
        connection.execute(
            "update audit_events set prev_digest = ?, digest = ? where sequence = ?",
            (previous_digest, digest, int(sequence)),
        )
        previous_digest = digest


def _verify_audit_integrity_connection(connection) -> Dict[str, object]:
    """Verify one SQLite snapshot without ending a caller-owned transaction."""

    with _sqlite_read_snapshot(connection):
        return _verify_audit_integrity_snapshot(connection)


def _verify_audit_integrity_snapshot(connection) -> Dict[str, object]:
    columns = {
        str(row[1])
        for row in connection.execute('pragma table_info("audit_events")').fetchall()
    }
    if columns == _LEGACY_AUDIT_COLUMNS:
        count = int(connection.execute("select count(*) from audit_events").fetchone()[0])
        return _audit_integrity_result(
            status="legacy_unsealed",
            event_count=count,
            reason="integrity_columns_missing",
        )
    if columns != _CURRENT_AUDIT_COLUMNS:
        return _audit_integrity_result(status="invalid", reason="schema_mismatch")

    event_count = int(
        connection.execute("select count(*) from audit_events").fetchone()[0]
    )
    rows = connection.execute(
        """
        select sequence, event_type, workflow_id, workflow_version, run_id,
               timestamp, payload_json, prev_digest, digest
        from audit_events order by sequence
        """
    )
    previous_sequence = 0
    previous_digest = _AUDIT_GENESIS_DIGEST
    for (
        sequence_value,
        stored_event_type,
        stored_workflow_id,
        stored_workflow_version,
        stored_run_id,
        stored_timestamp,
        payload_json,
        stored_previous,
        stored_digest,
    ) in rows:
        try:
            sequence = int(sequence_value)
        except (TypeError, ValueError):
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                reason="sequence_invalid",
            )
        if sequence <= previous_sequence:
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="sequence_out_of_order",
            )
        try:
            payload = _decode_audit_event(payload_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="payload_invalid",
            )
        if not isinstance(payload, dict):
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="payload_invalid",
            )
        denormalized = {
            "type": (stored_event_type, "event"),
            "workflow_id": (stored_workflow_id, ""),
            "workflow_version": (stored_workflow_version, ""),
            "run_id": (stored_run_id, ""),
            "timestamp": (stored_timestamp, ""),
        }
        if any(
            key in payload and str(stored or "") != _event_value(payload, key, default)
            for key, (stored, default) in denormalized.items()
        ):
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="column_mismatch",
            )
        if str(stored_previous or "") != previous_digest:
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="prev_digest_mismatch",
            )
        expected_digest = _audit_digest(sequence, previous_digest, payload)
        if str(stored_digest or "") != expected_digest:
            return _audit_integrity_result(
                status="invalid",
                event_count=event_count,
                head_digest=previous_digest,
                first_invalid_sequence=sequence,
                reason="digest_mismatch",
            )
        previous_sequence = sequence
        previous_digest = expected_digest
    return _audit_integrity_result(
        status="valid",
        event_count=event_count,
        head_digest=previous_digest,
    )


def _audit_integrity_result(
    *,
    status: str,
    event_count: int = 0,
    head_digest: str = "",
    first_invalid_sequence: int = 0,
    reason: str = "",
) -> Dict[str, object]:
    return {
        "schema_version": AUDIT_INTEGRITY_SCHEMA_VERSION,
        "status": status,
        "algorithm": AUDIT_INTEGRITY_ALGORITHM if status != "legacy_unsealed" else "",
        "event_count": max(0, int(event_count)),
        "head_digest": head_digest if status == "valid" else "",
        "first_invalid_sequence": max(0, int(first_invalid_sequence)),
        "reason": reason,
    }


def _audit_digest(sequence: int, previous_digest: str, payload: Dict[str, object]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    material = (
        f"{AUDIT_INTEGRITY_ALGORITHM}\n{int(sequence)}\n"
        f"{previous_digest}\n{canonical}"
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _cancel_proposed_checkpoint(connection, state: RunState) -> RunState:
    # If cancellation won the writer lock before a runtime limit, cancel the
    # actual checkpoint, not the proposed failure or its uncommitted node result.
    code = state.get("error_code")
    events = state.get("events")
    marker = events[-1] if isinstance(events, list) and events else None
    if (state.get("status") == "failed" and isinstance(marker, dict)
            and marker.get("type") == "run_failed" and marker.get("node_id") == state.get("current_node")
            and marker.get("error_code") == code
            and ((code == VISIT_LIMIT_CODE and recorded_visit_limit(marker) is not None)
                 or (code in DEADLINES and type(marker.get("timeout_ms")) is int))):
        row = connection.execute(
            """select state_json from runs where run_id=? and status='running' and current_node=?
               and typeof(state_json)='text' and length(cast(state_json as blob)) <= ?""",
            (state["run_id"], state["current_node"], MAX_SQLITE_RUN_STATE_BYTES),
        ).fetchone()
        if row is None:
            raise ExecutionFencedError("execution ownership was fenced")
        checkpoint = _decode_sqlite_run_state(row[0])
        if (checkpoint.get("run_id") != state["run_id"] or checkpoint.get("status") != "running"
                or checkpoint.get("current_node") != state["current_node"]):
            raise ExecutionFencedError("execution ownership was fenced")
        state = {**checkpoint, "execution": state["execution"]}  # retain the cleared clocks
    return _cancel_state(state)


def _cancel_state(state: RunState) -> RunState:
    updated = dict(state)
    events = list(updated.get("events", []))
    node_id = str(updated.get("current_node", ""))
    if not any(
        isinstance(event, dict) and event.get("type") == "run_cancel_requested"
        for event in events
    ):
        events.append(
            {
                "type": "run_cancel_requested",
                "node_id": node_id,
                "timestamp": _utc_now(),
            }
        )
    if not any(
        isinstance(event, dict) and event.get("type") == "run_cancelled"
        for event in events
    ):
        events.append(
            {
                "type": "run_cancelled",
                "node_id": node_id,
                "timestamp": _utc_now(),
            }
        )
    updated["events"] = events
    updated["status"] = "cancelled"
    return updated


def _interrupted_resume_checkpoint(saved: RunState, expected: RunState, approved: bool) -> str:
    """Classify the last committed checkpoint; never persist an unwound executor's memory."""
    if (not isinstance(saved, dict) or not isinstance(saved.get("status"), str)
            or expected.get("status") != "waiting" or type(approved) is not bool):
        return "unconfirmed"
    if saved["status"] == "waiting":
        # Python considers True == 1. Only the identical JSON observation can
        # release a claimed ticket for a still-unsubmitted decision.
        if encode_finite_json(saved, label="run checkpoint") == encode_finite_json(expected, label="run checkpoint"):
            return "waiting"
        return "unchanged"
    if saved["status"] in {"completed", "failed", "cancelled", "interrupted"}:
        return "unchanged"
    if saved.get("status") != "running" or any(
        saved.get(key) != expected.get(key) for key in ("run_id", "workflow_id", "workflow_version", "workflow", "context")
    ):
        return "unconfirmed"
    before, events = expected.get("events"), saved.get("events")
    if not isinstance(before, list) or not before or not isinstance(events, list):
        return "unconfirmed"
    index = len(before)
    node = expected.get("current_node")
    if (len(events) <= index or events[:index] != before or not isinstance(before[-1], dict)
            or before[-1].get("type") != "human_gate_waiting" or before[-1].get("node_id") != node):
        return "unconfirmed"
    decision = events[index]
    if (not isinstance(decision, dict) or decision.get("type") != "human_gate_resumed"
            or decision.get("node_id") != node or decision.get("approved") is not approved):
        return "unconfirmed"
    # A later segment, even a new visit to the same node, is not ours to settle.
    for event in events[index + 1:]:
        if (not isinstance(event, dict) or not isinstance(event.get("type"), str)
                or event["type"] in {"human_gate_waiting", "human_gate_resumed", "run_completed",
                                     "run_failed", "run_cancelled", "run_interrupted"}):
            return "unconfirmed"
    return "interrupted"


def _interrupt_state(state: RunState) -> RunState:
    updated = dict(state)
    events = list(updated.get("events", []))
    if not any(
        isinstance(event, dict) and event.get("type") == "run_interrupted"
        for event in events
    ):
        events.append(
            {
                "type": "run_interrupted",
                "node_id": str(updated.get("current_node", "")),
                "timestamp": _utc_now(),
            }
        )
    updated["events"] = events
    updated["status"] = "interrupted"
    return updated


def _iter_foreign_active_execution_rows(connection, current_owner: str, max_items: Optional[int] = None):
    """Return a cursor for active executions owned by another process."""

    return connection.execute(
        """
        select e.run_id, r.state_json
        from run_executions e join runs r on r.run_id = e.run_id
        where e.status = 'active' and e.owner_id != ?
        order by e.run_id
        limit ?
        """,
        (str(current_owner), -1 if max_items is None else max_items),
    )


def _iter_interrupted_run_rows(connection, after_run_id: str = ""):
    """Return a cursor for interrupted states in stable cursor order."""

    if after_run_id:
        return connection.execute(
            """
            select state_json
            from runs
            where status = 'interrupted' and run_id > ?
            order by run_id
            """,
            (str(after_run_id),),
        )
    return connection.execute(
        """
        select state_json
        from runs
        where status = 'interrupted'
        order by run_id
        """
    )


def _required_execution_value(value: str, field: str) -> str:
    normalized = str(value or "")
    if not normalized or len(normalized) > 128:
        raise ValueError(f"execution {field} must be a non-empty string of at most 128 characters")
    return normalized


def _validate_sweep_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_WORKFLOW_DEADLINE_SWEEP_RUNS:
        raise ValueError("workflow deadline sweep limit must be an integer from 1 through 256")


def _encode_bounded_json_document(value: object, max_bytes: int, label: str) -> bytes:
    """Serialize one local JSON document without exceeding its fixed bound."""

    raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} bytes")
    return raw


def _encode_sqlite_run_state(state: RunState) -> str:
    """Serialize one SQLite run state within the durable document boundary."""

    try:
        raw = json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
        UnicodeError,
    ) as error:
        raise ValueError("SQLite run state is not JSON serializable") from error
    if len(raw) > MAX_SQLITE_RUN_STATE_BYTES:
        raise ValueError(
            f"SQLite run state exceeds {MAX_SQLITE_RUN_STATE_BYTES} bytes"
        )
    return raw.decode("utf-8")


def _encode_sqlite_workflow_record(record: WorkflowRecord) -> str:
    """Serialize one SQLite registry record within its durable byte boundary."""

    if not isinstance(record, dict):
        raise ValueError("SQLite workflow record must be an object")
    try:
        raw = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
        UnicodeError,
    ) as error:
        raise ValueError("SQLite workflow record is not JSON serializable") from error
    if len(raw) > MAX_SQLITE_WORKFLOW_RECORD_BYTES:
        raise ValueError(
            "SQLite workflow record exceeds "
            f"{MAX_SQLITE_WORKFLOW_RECORD_BYTES} bytes"
        )
    return raw.decode("utf-8")


def _encode_sqlite_trigger_response(response: Dict[str, object]) -> str:
    """Serialize one replay response within the durable byte boundary."""

    if not isinstance(response, dict):
        raise ValueError("SQLite trigger response must be an object")
    try:
        raw = json.dumps(
            response,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
        UnicodeError,
    ) as error:
        raise ValueError("SQLite trigger response is not JSON serializable") from error
    if len(raw) > MAX_SQLITE_TRIGGER_RESPONSE_BYTES:
        raise ValueError(
            "SQLite trigger response exceeds "
            f"{MAX_SQLITE_TRIGGER_RESPONSE_BYTES} bytes"
        )
    return raw.decode("utf-8")


def _encode_audit_event(event: AuditEvent) -> str:
    """Serialize one audit object within the shared UTF-8 event boundary."""

    if not isinstance(event, dict):
        raise ValueError("audit event must be an object")
    try:
        raw = json.dumps(event, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
        UnicodeError,
    ) as error:
        raise ValueError("audit event is not JSON serializable") from error
    if len(raw) > MAX_AUDIT_EVENT_BYTES:
        raise ValueError(f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes")
    return raw.decode("utf-8")


def _iter_bounded_audit_lines(handle):
    """Yield JSONL audit lines without allocating an oversized line."""

    while True:
        line = handle.readline(MAX_AUDIT_EVENT_BYTES + 2)
        if not line:
            return
        # A writer emits one LF byte. Permit a legacy CRLF line only when the
        # event payload itself still fits the shared bound.
        if len(line) > MAX_AUDIT_EVENT_BYTES + 1:
            if not (
                len(line) == MAX_AUDIT_EVENT_BYTES + 2
                and line.endswith("\r\n")
            ):
                raise ValueError(f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes")
        elif len(line) == MAX_AUDIT_EVENT_BYTES + 1 and not line.endswith("\n"):
            raise ValueError(f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes")
        yield line


def _decode_audit_event(raw_event: object) -> AuditEvent:
    """Check one stored audit payload before JSON decoding it."""

    try:
        text = (
            raw_event.decode("utf-8")
            if isinstance(raw_event, bytes)
            else str(raw_event)
        ).rstrip("\r\n")
        encoded = text.encode("utf-8")
    except (TypeError, UnicodeError) as error:
        raise ValueError("audit event is not valid UTF-8") from error
    if len(encoded) > MAX_AUDIT_EVENT_BYTES:
        raise ValueError(f"audit event exceeds {MAX_AUDIT_EVENT_BYTES} bytes")
    try:
        event = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("audit event is not valid JSON") from error
    if not isinstance(event, dict):
        raise ValueError("audit event must be an object")
    return event


def _decode_sqlite_run_state(raw_state: object, *, reject_duplicates=False) -> RunState:
    """Decode one SQLite run state only after checking its UTF-8 byte bound."""

    try:
        encoded = str(raw_state).encode("utf-8")
    except UnicodeError as error:
        raise ValueError("SQLite run state is not valid UTF-8") from error
    if len(encoded) > MAX_SQLITE_RUN_STATE_BYTES:
        raise ValueError(
            f"SQLite run state exceeds {MAX_SQLITE_RUN_STATE_BYTES} bytes"
        )
    try:
        state = json.loads(encoded.decode("utf-8"), object_pairs_hook=unique_json_object if reject_duplicates else None)
    except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("SQLite run state is not valid JSON") from error
    if not isinstance(state, dict):
        raise ValueError("SQLite run state must be an object")
    return state


def _decode_sqlite_workflow_record(raw_record: object) -> WorkflowRecord:
    """Decode one registry record only after checking its UTF-8 byte bound."""

    try:
        text = (
            raw_record.decode("utf-8")
            if isinstance(raw_record, bytes)
            else str(raw_record)
        )
        encoded = text.encode("utf-8")
    except (TypeError, UnicodeError) as error:
        raise ValueError("SQLite workflow record is not valid UTF-8") from error
    if len(encoded) > MAX_SQLITE_WORKFLOW_RECORD_BYTES:
        raise ValueError(
            "SQLite workflow record exceeds "
            f"{MAX_SQLITE_WORKFLOW_RECORD_BYTES} bytes"
        )
    try:
        record = json.loads(text)
    except (
        TypeError,
        ValueError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
    ) as error:
        raise ValueError("SQLite workflow record is not valid JSON") from error
    if not isinstance(record, dict):
        raise ValueError("SQLite workflow record must be an object")
    return record


def _select_trigger_idempotency_row(connection, workflow_id, workflow_version, idempotency_key):
    # Do not transfer an oversized receipt into Python. CAST measures bytes,
    # including embedded NULs and multibyte characters, instead of text length.
    return connection.execute(
        """
        select request_fingerprint, status,
               case when length(cast(response_json as blob)) > ?
                    then null else response_json end,
               length(cast(response_json as blob)) > ?
        from trigger_idempotency
        where workflow_id = ? and workflow_version = ? and idempotency_key = ?
        """,
        (MAX_SQLITE_TRIGGER_RESPONSE_BYTES, MAX_SQLITE_TRIGGER_RESPONSE_BYTES,
         workflow_id, workflow_version, idempotency_key),
    ).fetchone()


def _trigger_idempotency_row(row) -> Dict[str, object]:
    if row[3]:
        raise ValueError(
            f"SQLite trigger response exceeds {MAX_SQLITE_TRIGGER_RESPONSE_BYTES} bytes"
        )
    response_json = str(row[2])
    if response_json:
        _decode_sqlite_trigger_response(response_json)
    elif str(row[1]) == "completed":
        raise ValueError("SQLite trigger response is empty")
    return {
        "status": str(row[1]),
        "request_fingerprint": str(row[0]),
        "response_json": response_json,
    }


def _decode_sqlite_trigger_response(raw_response: object) -> Dict[str, object]:
    """Decode one replay response only after checking its UTF-8 byte bound."""

    try:
        text = (
            raw_response.decode("utf-8")
            if isinstance(raw_response, bytes)
            else str(raw_response)
        )
        encoded = text.encode("utf-8")
    except (TypeError, UnicodeError) as error:
        raise ValueError("SQLite trigger response is not valid UTF-8") from error
    if len(encoded) > MAX_SQLITE_TRIGGER_RESPONSE_BYTES:
        raise ValueError(
            "SQLite trigger response exceeds "
            f"{MAX_SQLITE_TRIGGER_RESPONSE_BYTES} bytes"
        )
    try:
        response = json.loads(text)
    except (
        TypeError,
        ValueError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
    ) as error:
        raise ValueError("SQLite trigger response is not valid JSON") from error
    if not isinstance(response, dict):
        raise ValueError("SQLite trigger response must be an object")
    return response


def _read_bounded_json_document(path: Path, max_bytes: int, label: str, *, reject_duplicates=False):
    """Read one local JSON document through an identity-bound descriptor."""

    try:
        before = path.lstat()
    except OSError:
        raise
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise ValueError(f"{label} must be a regular non-symlink file")
    if before.st_size > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} bytes")

    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_dev != before.st_dev
            or opened.st_ino != before.st_ino
        ):
            raise ValueError(f"{label} changed while being read")
        if opened.st_size > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} bytes")

        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(
                descriptor,
                min(_JSON_RUN_STATE_READ_CHUNK_BYTES, remaining),
            )
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} bytes")
        after = path.lstat()
        if after.st_dev != before.st_dev or after.st_ino != before.st_ino:
            raise ValueError(f"{label} changed while being read")
        if after.st_size > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} bytes")
    finally:
        os.close(descriptor)
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json_object if reject_duplicates else None)


def _encode_json_run_state(state: RunState) -> bytes:
    """Serialize one JSON run state without exceeding the local file bound."""

    return _encode_bounded_json_document(
        state, MAX_JSON_RUN_STATE_BYTES, "JSON run state"
    )


def _replace_json_run_checkpoint(path: Path, state: RunState) -> None:
    """Publish an owned update to an existing run without truncating its last checkpoint."""
    payload = _encode_json_run_state(state)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("JSON run state must be a regular non-symlink file")
    fd, temporary = tempfile.mkstemp(prefix=".run-checkpoint-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, stat.S_IMODE(before.st_mode) & 0o777)
        if not os.path.samestat(before, path.lstat()):
            raise ValueError("JSON run state changed before checkpoint replacement")
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _read_json_run_state(path: Path, *, reject_duplicates=False) -> RunState:
    """Read one JSON run state through a bounded, identity-bound descriptor."""

    return _read_bounded_json_document(
        path, MAX_JSON_RUN_STATE_BYTES, "JSON run state", reject_duplicates=reject_duplicates
    )


def _encode_json_control_index(index: Dict[str, WorkflowRecord]) -> bytes:
    """Serialize the JSON workflow index within its fixed local bound."""

    return _encode_bounded_json_document(
        index, MAX_JSON_CONTROL_INDEX_BYTES, "workflow index"
    )


def _read_json_control_index(path: Path):
    """Read the JSON workflow index through the bounded file contract."""

    return _read_bounded_json_document(
        path, MAX_JSON_CONTROL_INDEX_BYTES, "workflow index"
    )


def _validate_interrupted_recovery_limit(limit: int) -> None:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_INTERRUPTED_RECOVERY_BATCH
    ):
        raise ValueError(
            "interrupted recovery limit must be an integer from 1 through "
            f"{MAX_INTERRUPTED_RECOVERY_BATCH}"
        )


def _validate_page_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("run page limit must be an integer from 1 through 100")


def _validate_snapshot_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("control snapshot limit must be an integer from 1 through 1000")


def _validate_run_list_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RUN_LIST_ITEMS:
        raise ValueError(f"run list limit must be an integer from 1 through {MAX_RUN_LIST_ITEMS}")


def _json_run_sort_key(state: RunState, path: Path):
    updated_at = state.get("updated_at")
    if not updated_at:
        events = state.get("events")
        if isinstance(events, list):
            for event in reversed(events):
                if isinstance(event, dict) and event.get("timestamp"):
                    updated_at = event["timestamp"]
                    break
    if updated_at:
        return (1, str(updated_at), str(state.get("run_id", path.stem)), path.name)
    try:
        fallback = f"{path.stat().st_mtime_ns:020d}"
    except OSError:
        fallback = ""
    return (0, fallback, str(state.get("run_id", path.stem)), path.name)


def _expire_waiting_workflow_state(state: RunState, now: str):
    if str(state.get("status", "")) != "waiting":
        return None
    execution = state.get("execution")
    if not isinstance(execution, dict):
        return None
    deadline_at = str(execution.get("workflow_deadline_at", ""))
    if not deadline_at:
        return None
    try:
        current_at = _parse_storage_timestamp(now)
        deadline = _parse_storage_timestamp(deadline_at)
        expired = current_at >= deadline
    except (TypeError, ValueError, OverflowError):
        expired = True
    if not expired:
        return None
    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    events.append(
        {
            "type": "run_failed",
            "node_id": str(state.get("current_node", "")),
            "timestamp": str(now),
            "error_code": "workflow_timeout",
            "timeout_ms": _positive_int(execution.get("workflow_timeout_ms")),
            "source": "deadline_sweeper",
        }
    )
    state["events"] = events
    state["status"] = "failed"
    state["error_code"] = "workflow_timeout"
    state["error"] = "workflow wall-clock deadline exceeded"
    execution["started_at"] = ""
    execution["deadline_at"] = ""
    execution["workflow_started_at"] = ""
    execution["workflow_deadline_at"] = ""
    return state


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _parse_storage_timestamp(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _workflow_deadline_us(value: object) -> int:
    timestamp = _parse_storage_timestamp(value)
    delta = timestamp - datetime(1, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def count_due_workflow_deadlines(connection, now: str) -> Optional[int]:
    """Count at most one sweep batch plus one eligible row without reading state."""

    if not connection.execute(
        "select 1 from sqlite_master where type = 'table' and name = 'run_deadline_index'"
    ).fetchone():
        return None
    row = connection.execute(
        f"select count(*) from ({_DUE_WORKFLOW_DEADLINES_SQL})",
        (_workflow_deadline_us(now), MAX_WORKFLOW_DEADLINE_SWEEP_RUNS + 1),
    ).fetchone()
    return int(row[0])


def _initialize_workflow_deadline_index(connection) -> None:
    """Build the derived index once, in the same transaction as initialization."""

    if connection.execute(
        "select 1 from sqlite_master where type = 'table' and name = 'run_deadline_index'"
    ).fetchone():
        return
    # Non-NULL entries index waiting deadlines; NULL entries identify terminal
    # workflow timeouts whose audit evidence may need reconciliation.
    connection.execute(
        """
        create table run_deadline_index (
            run_id text primary key,
            deadline_us integer,
            foreign key (run_id) references runs(run_id) on delete cascade
        )
        """
    )
    connection.execute(
        "create index run_deadline_due on run_deadline_index(deadline_us, run_id) "
        "where deadline_us is not null"
    )
    connection.execute(
        "create index run_deadline_timeout on run_deadline_index(run_id) where deadline_us is null"
    )
    rows = connection.execute(
        """
        select run_id, state_json from runs
        where status = 'waiting'
           or (status = 'failed' and instr(state_json, '"workflow_timeout"') > 0)
        """
    )
    for run_id, raw_state in rows:
        state = _decode_sqlite_run_state(raw_state)
        if state.get("run_id") != run_id:
            raise ValueError("SQLite workflow deadline state is inconsistent")
        _sync_workflow_deadline_index(connection, state)


def _sync_workflow_deadline_index(connection, state: RunState) -> None:
    execution = state.get("execution")
    deadline_at = str(execution.get("workflow_deadline_at", "")) if isinstance(execution, dict) else ""
    if state.get("status") == "waiting" and deadline_at:
        try:
            deadline_us = _workflow_deadline_us(deadline_at)
        except (TypeError, ValueError, OverflowError):
            # Let the authoritative safe-point check expire a malformed deadline.
            deadline_us = -1
    elif state.get("status") == "failed" and state.get("error_code") == "workflow_timeout":
        deadline_us = None
    else:
        connection.execute("delete from run_deadline_index where run_id = ?", (state["run_id"],))
        return
    connection.execute(
        """
        insert into run_deadline_index (run_id, deadline_us) values (?, ?)
        on conflict(run_id) do update set deadline_us = excluded.deadline_us
        """,
        (state["run_id"], deadline_us),
    )


def _insert_sqlite_initial_run(connection, state: RunState, trigger_fingerprint: str) -> None:
    if connection.execute("select 1 from runs where run_id = ?", (state["run_id"],)).fetchone():
        raise ExecutionFencedError("execution ownership was fenced")
    _upsert_sqlite_state(connection, state)
    if trigger_fingerprint:
        if (not isinstance(trigger_fingerprint, str) or len(trigger_fingerprint) != 64
                or any(char not in "0123456789abcdef" for char in trigger_fingerprint)
                or state.get("status") != "created"):
            raise ValueError("invalid initial trigger run binding")
        connection.execute(
            """
            insert into trigger_run_bindings (request_fingerprint, run_id, workflow_id, workflow_version)
            values (?, ?, ?, ?)
            """,
            (trigger_fingerprint, state["run_id"], state["workflow_id"], state["workflow_version"]),
        )


def _upsert_sqlite_state(connection, state: RunState) -> None:
    payload = _encode_sqlite_run_state(state)
    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    connection.execute(
        """
        insert into runs (
            run_id, workflow_id, workflow_version, status, current_node,
            state_json, updated_at
        ) values (?, ?, ?, ?, ?, ?, datetime('now'))
        on conflict(run_id) do update set
            workflow_id = excluded.workflow_id,
            workflow_version = excluded.workflow_version,
            status = excluded.status,
            current_node = excluded.current_node,
            state_json = excluded.state_json,
            updated_at = excluded.updated_at
        """,
        (
            state["run_id"],
            state.get("workflow_id", "workflow"),
            state.get("workflow_version", "0.1.0"),
            state.get("status", "created"),
            state.get("current_node", ""),
            payload,
        ),
    )
    _upsert_sqlite_summary(connection, state)
    _sync_workflow_deadline_index(connection, state)
    connection.execute("delete from run_events where run_id = ?", (state["run_id"],))
    connection.executemany(
        """
        insert into run_events (
            run_id, sequence, event_type, node_id, timestamp, payload_json
        ) values (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                state["run_id"],
                index,
                _event_value(event, "type", "event"),
                _event_value(event, "node_id", ""),
                _event_value(event, "timestamp", ""),
                json.dumps(event, ensure_ascii=False, sort_keys=True),
            )
            for index, event in enumerate(events, start=1)
            if isinstance(event, dict)
        ],
    )


def _save_waiting_terminal_state(connection, state: RunState) -> None:
    """Save the authoritative terminal state and fence an unsaved resume."""
    _upsert_sqlite_state(connection, state)
    connection.execute(
        "update run_executions set status = 'released', updated_at = ? where run_id = ? and status = 'active'",
        (_utc_now(), state["run_id"]),
    )


def _upsert_sqlite_summary(connection, state: RunState) -> None:
    """Maintain the compact projection used by bounded operator reads."""

    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    node_results = state.get("node_results", {})
    if not isinstance(node_results, dict):
        node_results = {}
    workflow = state.get("workflow", {})
    nodes = workflow.get("nodes", []) if isinstance(workflow, dict) else []
    node_ids = [
        str(node.get("id"))
        for node in nodes
        if isinstance(node, dict) and node.get("id")
    ]
    # Reuse the visualizer's established overlay semantics while persisting
    # only the allowlisted, value-free fields needed by run detail.  Importing
    # lazily keeps storage's low-level module boundary intact.
    from .visualizer import run_overlay_for_nodes

    overlays = run_overlay_for_nodes(node_ids, state, [])
    compact_overlays = {}
    for node_id, overlay in overlays.items():
        compact_overlays[str(node_id)] = {
            key: overlay.get(key)
            for key in (
                "node_id",
                "status",
                "current",
                "event_count",
                "latest_event_type",
                "result_status",
                "execution",
                "attempts",
                "max_attempts",
                "backoff_ms",
                "retry_count",
                "recovered",
                "connector_id",
                "connector_kind",
                "connector_status",
                "audit_event_count",
            )
        }
        compact_overlays[str(node_id)]["has_error"] = bool(overlay.get("error"))
    detail_projection = json.dumps(
        {"node_ids": node_ids, "node_overlays": compact_overlays},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    connection.execute(
        """
        insert into run_summaries (
            run_id, workflow_id, workflow_version, status, current_node,
            event_count, node_result_count, updated_at, detail_projection_json
        ) values (?, ?, ?, ?, ?, ?, ?, datetime('now'), ?)
        on conflict(run_id) do update set
            workflow_id = excluded.workflow_id,
            workflow_version = excluded.workflow_version,
            status = excluded.status,
            current_node = excluded.current_node,
            event_count = excluded.event_count,
            node_result_count = excluded.node_result_count,
            detail_projection_json = excluded.detail_projection_json,
            updated_at = excluded.updated_at
        """,
        (
            state["run_id"],
            state.get("workflow_id", "workflow"),
            state.get("workflow_version", "0.1.0"),
            state.get("status", "created"),
            state.get("current_node", ""),
            len(events),
            len(node_results),
            detail_projection,
        ),
    )


def _run_summary_from_row(row) -> RunState:
    return {
        "run_id": str(row[0]),
        "workflow_id": str(row[1]),
        "workflow_version": str(row[2]),
        "status": str(row[3]),
        "current_node": str(row[4]),
        "event_count": max(0, int(row[5])),
        "node_result_count": max(0, int(row[6])),
    }


def _run_summary_from_page_row(row) -> RunState:
    return {
        "run_id": str(row[0]),
        "workflow_id": str(row[2]),
        "workflow_version": str(row[3]),
        "status": str(row[4]),
        "current_node": str(row[5]),
        "event_count": max(0, int(row[6])),
        "node_result_count": max(0, int(row[7])),
    }


def _summarize_run_document(state: RunState) -> RunState:
    return {
        "run_id": state["run_id"],
        "workflow_id": state["workflow_id"],
        "workflow_version": state["workflow_version"],
        "status": state["status"],
        "current_node": state["current_node"],
        "event_count": len(state.get("events", [])),
        "node_result_count": len(state.get("node_results", {})),
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
