"""Local persistence backends."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import time
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from contextvars import ContextVar
from datetime import datetime, timezone
from itertools import chain, islice
from weakref import ref
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from pydantic_core import PydanticSerializationError, to_json

from .models import is_local_run_id
from .persistence import SQLWorkspaceStore, create_store, read_rows, schema, snapshot_shapes
from .persistence.windows import read_snapshot as _sqlite_read_snapshot, status_counts, status_page, validate_limit
from . import _retention_links, _run_checkpoint
from .visualizer import OVERLAY_DEFAULTS, run_overlay_for_nodes
from .api.identity import current_identity
from ._gate_evidence import gate_decision, gate_markers
from ._json_values import encode_finite_json, unique_json_object
from ._sqlite_access import _RuntimeConnection, SQLiteRuntimeConnections, sqlite_connection, timer_written
from ._deadlines import ACTIVE_CLOCK, WORKFLOW_CLOCK, DEADLINES, clear_clocks, expired_deadline, parse_timestamp
from ._visit_limit import VISIT_LIMIT_CODE, recorded_visit_limit
from .artifact_io import inspect_workflow_artifact, workflow_artifact_issue
from .state_layout import UNIFIED_DATABASE, component_database, runtime_database, validate_current_state_marker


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
# Historical JSON interchange and live checkpoints use the same byte limit.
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

_RUN_HEADER = schema.RUN_HEADER
_RUN_SUMMARY_FIELDS = schema.RUN_SUMMARY_FIELDS
_RUN_UPSERT = schema.projection_upsert(
    "runs", "run_id", (*_RUN_HEADER[1:], "state_json", "updated_at"), values={"updated_at": "datetime('now')"},
    updates={"updated_at": "case when runs.state_json=excluded.state_json then runs.updated_at else excluded.updated_at end"},
)
_RUN_SUMMARY_UPSERT = schema.projection_upsert(
    "run_summaries", "run_id", (*_RUN_SUMMARY_FIELDS[1:], "updated_at", "detail_projection_json", "snapshot_errors_json"),
    values={"updated_at": "(select updated_at from runs where run_id=?)"},
)
_TICKET_FIELDS = ("owner_id", "execution_id", "status", "claimed_at", "updated_at")
_TICKET_UPSERT = schema.projection_upsert("run_executions", "run_id", _TICKET_FIELDS)
_TIMER_UPSERT = schema.projection_upsert("run_timers", "run_id", ("sequence", "due_at", "identity_json"))
_DEADLINE_UPSERT = schema.projection_upsert("run_deadline_index", "run_id", ("deadline_us",))


def _run_header(state):
    return (state["run_id"], state.get("workflow_id", "workflow"), state.get("workflow_version", "0.1.0"),
            state.get("status", "created"), state.get("current_node", ""))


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
_DUE_WORKFLOW_EXISTS = f"exists({_DUE_WORKFLOW_DEADLINES_SQL})"
_DEADLINE_OR_AUDIT_EXISTS = _DUE_WORKFLOW_EXISTS + " or exists(select 1 from pending_timeout_audits)"



class ExecutionFencedError(ValueError):
    """Raised when an obsolete runtime owner attempts to mutate a recovered run."""


def _validate_audit_event_limit(limit: object) -> None:
    if limit is not None:
        validate_limit(limit, MAX_AUDIT_LIST_ITEMS, "audit event limit", through="to")


_checkpoint_observer = ContextVar("checkpoint_observer", default=None)


@contextmanager
def observe_run_checkpoints(run_id, callback, *, descendants=None):
    token = _checkpoint_observer.set((run_id, callback, descendants))
    try:
        yield
    finally:
        _checkpoint_observer.reset(token)


class _SQLiteStore(SQLWorkspaceStore):
    def __init__(self, state_dir: Path, *, read_only: bool = False, _runtime=None):
        self.state_dir = Path(state_dir)
        self.read_only = read_only
        if read_only:
            # SQLite opens by name in a trusted local workspace. Select and
            # validate the physical component against the same marker.
            layout = validate_current_state_marker(self.state_dir)["state_layout_version"]
            self.db_path = _runtime.path if _runtime is not None else component_database(self.state_dir, layout, self.split_name)
            if not stat.S_ISREG(self.db_path.lstat().st_mode):
                raise ValueError("read-only SQLite database must be a regular file")
        else:
            self.db_path = _runtime.path if _runtime is not None else runtime_database(self.state_dir, self.split_name, initialize=True)
        self._runtime = _runtime or SQLiteRuntimeConnections(self.db_path)
        if not read_only and _runtime is None:
            self._initialize()

    def _schema_writer(self, connection):
        return self._writer() if connection is None else nullcontext(connection)

    def _read_connection(self):
        return sqlite_connection(self.db_path, mode="ro")

    def _connection(self):
        return self._read_connection() if self.read_only else self._runtime.connection()

    def _selected_event_counts(self, run_ids, read_counts):
        selected = [str(run_id) for run_id in run_ids if str(run_id)]
        if not selected:
            return {}
        with self._connection() as connection:
            return read_counts(connection, selected)

    @contextmanager
    def _snapshot(self, *, read_only=False):
        opening = self._read_connection if read_only else self._connection
        with opening() as db, _sqlite_read_snapshot(db):
            yield db


class SqliteRunStore(_SQLiteStore):
    """Persist run state and queryable run events in SQLite."""

    split_name = "runs.sqlite3"

    def __init__(self, state_dir: Path, *, read_only: bool = False, _runtime=None):
        super().__init__(state_dir, read_only=read_only, _runtime=_runtime)
        self._begin_write = self._runtime.begin_write

    def save(self, state: RunState, *, append_events: bool = False) -> None:
        with self._writer() as connection:
            row = connection.execute(
                """select c.status, case when c.status is not null and r.status='cancelled' then r.state_json end
                   from runs r left join run_cancellations c using(run_id) where r.run_id=?""",
                (state["run_id"],),
            ).fetchone()
            cancellation, committed = row if row is not None else (None, None)
            _save_cancellable_checkpoint(connection, state, cancellation, committed=committed,
                                         append_events=append_events, initial=row is None)

    def start_execution(
        self, state: RunState, owner_id: str, execution_id: str, *, trigger_fingerprint: str = "", execution_guard=None,
    ) -> None:
        ticket = _ticket_identity(owner_id, execution_id)
        with self._writer(execution_guard) as connection:
            _insert_sqlite_initial_run(connection, state, trigger_fingerprint)
            now = _utc_now()
            connection.execute(
                "insert into run_executions(run_id,owner_id,execution_id,status,claimed_at,updated_at) values(?,?,?,'active',?,?)",
                (state["run_id"], *ticket, now, now),
            )

    def start_trigger_run(self, state: RunState, trigger_fingerprint: str) -> None:
        """Save a new local keyed run and its recovery binding before execution."""
        if not trigger_fingerprint:
            raise ValueError("trigger run requires a request fingerprint")
        with self._writer() as connection:
            _insert_sqlite_initial_run(connection, state, trigger_fingerprint)

    def claim_execution(
        self, run_id: str, owner_id: str, execution_id: str, *, expected_state: RunState,
        execution_guard: Optional[Callable[[], None]] = None, checkpoint: bool = False,
    ) -> None:
        ticket = _ticket_identity(owner_id, execution_id)
        expected_status = "interrupted" if checkpoint else "waiting"
        if (not isinstance(expected_state, dict) or expected_state.get("run_id") != run_id
                or expected_state.get("status") != expected_status):
            raise ExecutionFencedError("execution ownership was fenced")
        expected_document = _encode_sqlite_run_state(expected_state)
        with self._writer(execution_guard) as connection:
            status, raw, previous = _run_ledger(connection, run_id, "run_executions")
            if status != expected_status:
                raise ExecutionFencedError("execution ownership was fenced")
            # A different request may have advanced to another waiting gate
            # since the caller loaded its decision. Never reclaim that newer
            # ticket with the old snapshot, even under the same service owner.
            current_document = _encode_sqlite_run_state(_decode_sqlite_run_state(raw, connection))
            if current_document != expected_document:
                raise ExecutionFencedError("execution ownership was fenced")
            if previous is not None and previous != ("interrupted" if checkpoint else "released"):
                raise ExecutionFencedError("execution ownership was fenced")
            now = _utc_now()
            connection.execute(_TICKET_UPSERT, (run_id, *ticket, "active", now, now))

    def save_execution(
        self, state: RunState, owner_id: str, execution_id: str, *,
        execution_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        ticket = _ticket_identity(owner_id, execution_id)
        with self._writer(execution_guard) as connection:
            cancellation = _active_ticket(connection, state["run_id"], *ticket, read_cancellation=True)
            _save_cancellable_checkpoint(connection, state, cancellation)
            status = str(state.get("status", ""))
            ticket_status = "active" if status in {"created", "running"} else "released"
            _update_active_ticket(connection, state["run_id"], ticket_status, ticket)

    def ensure_execution_active(self, run_id: str, owner_id: str, execution_id: str) -> None:
        ticket = _ticket_identity(owner_id, execution_id)
        with self._connection() as connection:
            _active_ticket(connection, run_id, *ticket)

    def recover_interrupted(self, current_owner: str, max_items: int = None) -> List[RunState]:
        recovered, _processed = self.recover_interrupted_batch(
            current_owner, max_items=max_items
        )
        return recovered

    def finish_interrupted_resume(self, run_id: str, owner_id: str, *, expected_state: RunState, approved: bool) -> str:
        """Settle only the active ticket belonging to this single-invocation owner."""
        owner = _required_execution_value(owner_id, "owner")
        with self._writer() as db:
            row = db.execute(
                """select e.execution_id, case when typeof(r.state_json) = 'text'
                          and length(cast(r.state_json as blob)) <= ? then r.state_json end
                   from run_executions e join runs r on r.run_id = e.run_id
                   where e.run_id = ? and e.owner_id = ? and e.status = 'active'""",
                (MAX_SQLITE_RUN_STATE_BYTES, run_id, owner),
            ).fetchone()
            if row is None:  # Not yet claimed, already released, or no longer ours.
                return "unchanged"
            saved = _decode_sqlite_run_state(row[1], db)
            if saved.get("run_id") != run_id:
                return "unconfirmed"
            outcome = _interrupted_resume_checkpoint(saved, expected_state, approved)
            if outcome not in ("waiting", "interrupted"):
                return "unconfirmed"  # Never release a ticket on ambiguous evidence.
            if outcome == "interrupted":
                _upsert_sqlite_state(db, _interrupt_state(saved))
                _apply_cancellation(db, run_id)
            _update_active_ticket(db, run_id, "released" if outcome == "waiting" else "interrupted", (owner, row[0]))
            return outcome

    def recover_interrupted_batch(
        self, current_owner: str, max_items: int = None, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[List[RunState], int]:
        owner = _required_execution_value(current_owner, "owner")
        if max_items is not None:
            _validate_interrupted_recovery_limit(max_items)
        recovered: List[RunState] = []
        processed = 0
        with self._writer(write_guard) as connection:
            rows = _iter_foreign_active_execution_rows(connection, owner, max_items)
            for run_id, raw_state in rows:
                processed += 1
                state = _decode_sqlite_run_state(raw_state, connection)
                if str(state.get("status", "")) not in {"created", "running"}:
                    _update_active_ticket(connection, run_id, "released")
                    continue
                interrupted = _interrupt_state(state)
                _upsert_sqlite_state(connection, interrupted)
                _update_active_ticket(connection, run_id, "interrupted")
                _apply_cancellation(connection, run_id)
                recovered.append(interrupted)
        return recovered, processed

    def iter_interrupted_runs(self, after_run_id: str = ""):
        """Stream interrupted run states with an optional stable cursor."""

        with self._snapshot() as connection:
            rows = _iter_interrupted_run_rows(connection, after_run_id=after_run_id)
            for (raw_state,) in rows:
                yield _decode_sqlite_run_state(raw_state, connection)

    def interrupted_audit_page(self, after_run_id, limit):
        """Seek the first interruption marker per run. Leave private workflow and result documents unopened."""
        with self._snapshot() as db:
            return db.execute("""
                select r.run_id, r.workflow_id, r.workflow_version,
                       (select e.payload_json from run_events e where e.run_id=r.run_id
                        and e.event_type='run_interrupted' order by e.sequence limit 1)
                from runs r where r.status='interrupted' and r.run_id>? order by r.run_id limit ?
            """, (after_run_id, limit)).fetchall()

    def load(self, run_id: str, *, reject_duplicates=False) -> RunState:
        with self._snapshot() as connection:
            return _read_checkpoint(connection, run_id, reject_duplicates=reject_duplicates)

    def rebuild_run_projections(self, run_id: str) -> RunState:
        """Replay an existing run without executing a node or re-emitting an audit event."""
        with self._writer() as db:
            return _rebuild_run_projections(db, run_id)

    def replay_run(self, run_id: str, *, revision=None) -> RunState:
        """Read the current or specified committed checkpoint, independently of projections."""
        if revision is not None and (type(revision) is not int or not 0 < revision < 2**63):
            raise ValueError("invalid run checkpoint revision")
        with self._snapshot() as db:
            return _run_checkpoint.replay(db, run_id, MAX_SQLITE_RUN_STATE_BYTES,
                                          revision=revision, historical=revision is not None)

    def get_run_summary(self, run_id: str) -> RunState:
        with self._connection() as connection:
            return self._read_run_summary(connection, run_id)

    @staticmethod
    def _read_run_summary(db, run_id):
        row = db.execute(f"select {_run_summary_columns('run_summaries')} from run_summaries where run_id=?",
                         (str(run_id),)).fetchone()
        if row is None:
            raise FileNotFoundError(f"run not found: {run_id}")
        return _run_summary_from_row(row)

    def lookup_trigger_run(self, fingerprint: str, workflow_id: str) -> Optional[RunState]:
        """Read one bound run by exact request fingerprint, without reading its document."""
        with self._read_connection() as connection:
            return self._bound_trigger_run(connection, fingerprint, workflow_id)

    @staticmethod
    def _bound_trigger_run(connection, fingerprint, workflow_id):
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
        return dict(zip(("run_id", "workflow_id", "workflow_version", "run_status"), row, strict=True))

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
        state = None
        with self._snapshot() as connection:
            row = connection.execute(
                f"""
                select {_run_summary_columns("summary")}, summary.detail_projection_json,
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
            event_rows = _event_tail(connection, str(run_id), max_events)
            if waiting_workflow and row[3] == "waiting":
                state = _read_checkpoint(connection, run_id, reject_duplicates=include_input,
                                         unavailable="saved gate state unavailable")

        try:
            projection = json.loads(str(row[7]))
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("SQLite run detail projection is not valid JSON") from error
        if not isinstance(projection, dict):
            raise ValueError("SQLite run detail projection must be an object")
        node_ids = projection.get("node_ids", [])
        node_overlays = _expand_overlays(projection.get("node_overlays", {}))
        if not isinstance(node_ids, list) or not isinstance(node_overlays, dict):
            raise ValueError("SQLite run detail projection is invalid")
        total = row[5]
        if not isinstance(total, int) or total < 0:
            raise ValueError("SQLite run event projection is inconsistent")
        invalid = "SQLite run event projection is inconsistent"
        events = []
        for _, kind, node, stamp, payload in _chronological_rows(event_rows, total, max_events, invalid):
            try:
                event = json.loads(str(payload))
            except (TypeError, ValueError) as error:
                raise ValueError("SQLite run event is not valid JSON") from error
            if not isinstance(event, dict) or (kind, node, stamp) != (
                    _event_value(event, "type", "event"), _event_value(event, "node_id", ""), _event_value(event, "timestamp", "")):
                raise ValueError(invalid)
            events.append(event)
        snapshot = {
            **_run_summary_from_row(row),
            "events": events,
            "node_ids": [str(node_id) for node_id in node_ids],
            "node_overlays": node_overlays,
            "created_at": "",
            "updated_at": "",
        }
        approval = projection.get("approval")
        if isinstance(approval, dict) and (
                approval.get("child") or {"form_schema", "quorum"}.intersection(approval.get("node", {}))):
            snapshot["approval_waiting_sequence"] = approval["sequence"]
        if state is not None:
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
        with self._snapshot(read_only=True) as connection:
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
            rows = gate_event_rows(connection, run_id, waiting_sequence, waiting_sequence + 1, "human_gate_resumed").fetchall()
        if [row[0] for row in rows] != [waiting_sequence, waiting_sequence + 1]:
            raise ValueError(inconsistent)
        if [row[1] for row in rows] != ["human_gate_waiting", "human_gate_resumed"]:
            return None

        waiting, resumed = (checked_indexed_event(row, inconsistent, default=None) for row in rows)
        node = waiting["node_id"]
        return gate_decision(waiting, resumed, node, invalid_choice=inconsistent) if node else None

    def read_event_window(self, run_id, *, limit, before_sequence=None, after_sequence=None, check_terminal_node=False):
        """One indexed, read-only page. Never fetch raw run state, overlays or audit."""
        from .run_event_page import EventCursorError, checked_options

        checked_options(limit, before_sequence)
        if after_sequence is not None and (type(after_sequence) is not int or not 0 <= after_sequence <= 10**9
                                           or before_sequence is not None):
            raise ValueError("invalid forward event cursor")
        invalid = "run event page unavailable"
        with self._snapshot(read_only=True) as db:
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
            if after_sequence is not None:
                if after_sequence > total:
                    raise EventCursorError("event cursor outside current run")
                limit = min(limit, total - after_sequence)
                before_sequence = after_sequence + limit + 1
            if before_sequence is not None and before_sequence > total + 1:
                raise EventCursorError("event cursor outside current run; inspect the latest page")
            upper = total if before_sequence is None else before_sequence - 1
            rows = _event_tail(db, run_id, limit, before=before_sequence, columns=_PAGE_EVENT_COLUMNS)
        events = [(row[0], checked_indexed_event(row, invalid, default=""))
                  for row in _chronological_rows(rows, upper, limit, invalid)]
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

        return self._selected_event_counts(run_ids, self._run_event_counts)

    @staticmethod
    def _run_event_counts(connection, run_ids):
        if not run_ids:
            return {}
        # Only earlier node completions need their compact payload decoded.
        projection = getattr(connection, "completion_audit_type", None)
        if projection is None:
            connection.create_function("s2w_audit_event_type", 1,
                                       lambda payload: runtime_audit_event_type(json.loads(payload)))
            projection = "s2w_audit_event_type(payload_json)"
        event_type = f"case when event_type='node_completed' then {projection} else event_type end"
        return _group_event_counts(connection, run_ids, "run_events", event_type)

    def read_run_audit_page(self, limit: int, *, after_run_id: str = ""):
        """Select stable run IDs and their complete event counts in one snapshot."""
        with self._snapshot(read_only=True) as connection:
            return self._read_run_audit_page(connection, limit, after_run_id=after_run_id)

    @classmethod
    def _read_run_audit_page(cls, connection, limit: int, *, after_run_id: str = ""):
        _validate_page_limit(limit)
        rows = connection.execute(
            f"""
            select {_run_summary_columns("run_summaries")}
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
        return list(self.iter_states())

    def iter_states(self):
        """Hydrate authoritative checkpoints one at a time in a pinned snapshot."""
        with self._snapshot() as connection:
            rows = connection.execute(f"select {_CHECKPOINT_COLUMNS} from runs order by run_id", (MAX_SQLITE_RUN_STATE_BYTES,))
            for row in rows:
                yield _checkpoint_from_row(connection, row)

    def list_bounded(self, limit: int) -> List[RunState]:
        """Read only the newest bounded run states without loading the full table."""

        _validate_run_list_limit(limit)
        with self._connection() as connection:
            return self._bounded_run_summary_rows(connection, limit)

    def list_bounded_with_count(self, limit: int) -> Tuple[int, List[RunState]]:
        """Read the coverage count and window from the same SQLite snapshot."""

        _validate_run_list_limit(limit)
        with self._snapshot(read_only=True) as connection:
            return self._read_audit_window(connection, limit)

    @classmethod
    def _read_audit_window(cls, db, limit):
        total = int(db.execute("select count(*) from runs").fetchone()[0])
        return total, cls._bounded_run_summary_rows(db, limit, expected_total=total)

    @staticmethod
    def _bounded_run_summary_rows(connection, limit: int, *, expected_total=None):
        """Materialize the newest summaries once, requiring complete coverage for audits."""
        join = "left join" if expected_total is not None else "join"
        rows = connection.execute(f"""
            select {_run_summary_columns("run_summaries")} from runs {join} run_summaries using (run_id)
            order by runs.updated_at desc, runs.run_id desc limit ?""", (limit,)).fetchall()
        if expected_total is not None and (len(rows) != min(expected_total, limit) or any(row[0] is None for row in rows)):
            raise ValueError("run audit summary window is incomplete")
        return [_run_summary_from_row(row) for row in reversed(rows)]

    def snapshot_runs(self, limit: Optional[int], *, connection=None, clean_changes=None) -> Dict[str, object]:
        """Read the operator snapshot (including overlays) in one read transaction."""
        if limit is None:
            order_by = "order by s.run_id"
            params = ()
        else:
            _validate_snapshot_limit(limit)
            order_by = "order by r.updated_at desc, r.run_id desc limit ?"
            params = (limit,)
        snapshot = self._snapshot() if connection is None else nullcontext(connection)
        with snapshot as db:
            stamp = None
            repeated = False
            if clean_changes is not None and limit is not None and db.total_changes == clean_changes:
                # data_version is scoped to one connection and to this pinned SQLite snapshot.
                # total_changes and schema_version also cover this handle's own DML and DDL.
                stamp = (ref(db), db.execute("pragma data_version").fetchone()[0],
                         db.execute("pragma schema_version").fetchone()[0], clean_changes, limit)
                cached = getattr(self, "_dashboard_run_window", None)
                repeated = cached is not None and cached[0] == stamp
                if repeated and cached[1] is not None:
                    return _copy_snapshot_runs(*cached[1:])
                if not repeated:
                    # Keep only the version on a first read. Changing workspaces need no retained page.
                    self._dashboard_run_window = stamp, None, None
            if stamp and limit >= 32 and getattr(self, "_has_snapshot_shapes", False):
                page = snapshot_shapes.page(db, limit, stamp[2])
                if page is not None:
                    counts = dict(db.execute("select status,count(*) from runs group by status"))
                    return self._shape_snapshot(page, counts, stamp, repeated)
            rows = db.execute(f"""
                select {_run_summary_columns("s")}, s.detail_projection_json, s.snapshot_errors_json
                from runs r join run_summaries s using (run_id) {order_by}
            """, params).fetchall()
            if limit is not None:
                counts = dict(db.execute("select status, count(*) from runs group by status"))
        if limit is not None:
            return self._shape_snapshot(_inline_shapes(reversed(rows)), counts, stamp, repeated, catalog=False)
        counts = dict(Counter(row[3] for row in rows))
        items = []
        for offset in range(0, len(rows), 128):
            page = _inline_shapes(rows[offset:offset + 128])
            items.extend(self._shape_snapshot(page, counts, None, False, catalog=False)["items"])
        return {"total": sum(counts.values()), "status_counts": counts, "items": items}

    def _shape_snapshot(self, page, counts, stamp, repeated, *, catalog=True):
        rows, definitions = page
        templates = {}
        cached = getattr(self, "_dashboard_shape", None)
        budget = 1024 * 1024 if repeated else 0
        previous = (None, None, None)
        for raw in definitions:
            if catalog and cached and raw == cached[0]:
                item, clone = cached[1], _copy_run_overlays
            else:
                projection = raw[-2:]
                if projection != previous[0]:
                    overlay = _snapshot_overlay(*projection)
                    previous = projection, overlay, _overlay_copier(overlay)
                _, overlay, clone = previous
                item = _run_summary_from_row(raw)
                if not catalog:
                    item["node_overlays"] = overlay  # Preserve the serialized order of inline projections.
                item.update(created_at="", updated_at="", node_overlays=overlay)
                if catalog and clone is not deepcopy and len(overlay) < 256:
                    self._dashboard_shape = raw, item
            templates[raw[0]] = item, clone
            if budget > 0:
                budget = 0 if clone is deepcopy else budget - 1024 * len(item["node_overlays"]) - 4 * sum(
                    len(value) for value in raw if isinstance(value, str))
        if budget > 0 and budget > sum(512 + 4 * len(str(run_id)) for run_id, _ in rows):
            items = [{**templates[shape][0], "run_id": str(run_id)} for run_id, shape in reversed(rows)]
            self._dashboard_run_window = stamp, items, counts
            return _copy_snapshot_runs(items, counts)
        items = []
        for run_id, shape in reversed(rows):
            item, clone = templates[shape]
            items.append({**item, "run_id": str(run_id), "node_overlays": clone(item["node_overlays"])})
        return {"total": sum(counts.values()), "status_counts": counts, "items": items}

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read recent run state plus aggregate counts without loading all rows."""

        _validate_snapshot_limit(limit)
        with self._snapshot() as connection:
            total = int(connection.execute("select count(*) from runs").fetchone()[0])
            counts = status_counts(connection, "run_summaries")
            rows = self._bounded_run_summary_rows(connection, limit)
        return {
            "total": total,
            "status_counts": counts,
            "items": rows,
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
        with self._connection() as connection:
            return status_page(
                connection, table="run_summaries", join="join runs using (run_id)",
                columns=_run_summary_columns("run_summaries"), order=("runs.updated_at", "runs.run_id"),
                limit=limit, before=(before_updated_at, before_run_id), label="run", decode=_run_summary_from_row,
                filters=(("run_summaries.status", status), ("run_summaries.workflow_id", workflow_id)),
            )

    def enable_atomic_timeout_audits(self, connection=None):
        """Track the unacknowledged subset of timeout rows, including imported failures."""
        with self._schema_writer(connection) as db:
            if schema.has_table(db, "pending_timeout_audits"):
                return
            schema.install(db, schema.TIMEOUT_AUDITS)
            existing = "select 1 from audit_events where run_id=d.run_id and event_type='run_failed'"
            db.execute(f"""insert into pending_timeout_audits select d.run_id from run_deadline_index d
                           where deadline_us is null and not exists ({existing})""")
            for operation in ("insert", "update"):
                db.execute(f"""create trigger queue_timeout_{operation} after {operation} on run_deadline_index
                               when new.deadline_us is null and not exists
                               (select 1 from audit_events where run_id=new.run_id and event_type='run_failed')
                               begin insert or ignore into pending_timeout_audits values(new.run_id); end""")
            db.execute("""create trigger acknowledge_timeout after insert on audit_events when new.event_type='run_failed'
                          begin delete from pending_timeout_audits where run_id=new.run_id; end""")

    def expire_and_audit(self, now, limit, event_for, write_guard):
        """Commit each sweep batch and its hash-linked terminal evidence atomically."""
        candidates = 0

        def append_timeout_events(db, expired):
            nonlocal candidates
            for state in expired:
                _append_audit_connection(db, event_for(state))
            # Direct executor checkpoints and imported databases can have a
            # pending timeout. Each acknowledgement removes it permanently.
            rows = db.execute("""select r.run_id, r.state_json from pending_timeout_audits p
                                 join runs r using(run_id) order by p.run_id limit ?""", (limit,)).fetchall()
            for run_id, raw in rows:
                state = _decode_sqlite_run_state(raw, db)
                if state.get("run_id") != run_id:
                    raise ValueError("SQLite workflow deadline state is inconsistent")
                if state.get("status") == "failed" and state.get("error_code") == "workflow_timeout":
                    _append_audit_connection(db, event_for(state))
                else:
                    db.execute("delete from pending_timeout_audits where run_id=?", (run_id,))
            candidates = len(expired) + len(rows)

        expired = self._expire_deadline_batch(now, limit, write_guard, append_timeout_events, repair_pending=True)
        return {"expired_count": len(expired), "audit_candidate_count": candidates}

    def idle_deadline_sweep_for_lease(self, now, lease_name, owner_id):
        """Observe due work and its scheduler owner in the same unified SQLite snapshot."""
        with self._connection() as db:
            row = db.execute(
                f"select expires_at, {_DEADLINE_OR_AUDIT_EXISTS} from scheduler_leases "
                "where lease_name=? and owner_id=? and expires_at>?",
                (_workflow_deadline_us(now), 1, lease_name, owner_id, time.time()),
            ).fetchone()
        return row is not None and float(row[0]) > time.time() and not row[1]

    def expire_waiting_workflow_deadlines(
        self, now: str, limit: int = 256, *, write_guard: Optional[Callable[[], None]] = None,
        on_expiry=None,
    ) -> List[RunState]:
        """Atomically expire a bounded set of waiting workflow deadlines."""
        return self._expire_deadline_batch(now, limit, write_guard, on_expiry)

    def _expire_deadline_batch(self, now, limit, write_guard, on_expiry, *, repair_pending=False):
        _validate_sweep_limit(limit)
        expired = []
        try:
            now_us = _workflow_deadline_us(now)
        except (TypeError, ValueError, OverflowError):
            # Match the authoritative expiry check's fail-closed behavior.
            now_us = (1 << 63) - 1
        # A custom transaction callback can do work even without a due run.
        # The built-in audit repair has its own indexed source of pending work.
        if on_expiry is None or repair_pending:
            probe = "select " + (_DEADLINE_OR_AUDIT_EXISTS if repair_pending else _DUE_WORKFLOW_EXISTS)
            with self._connection() as connection:
                has_work, = connection.execute(probe, (now_us, 1)).fetchone()
            if not has_work:
                if write_guard is not None:
                    write_guard()
                return []
        # A competing writer can change eligibility after the read. Claim only
        # the rows still due after acquiring the writer and rechecking the lease.
        with self._writer(write_guard) as connection:
            rows = connection.execute(_DUE_WORKFLOW_DEADLINES_SQL, (now_us, limit)).fetchall()
            for (run_id,) in rows:
                (raw_state,) = connection.execute(
                    "select state_json from runs where run_id = ?", (run_id,)
                ).fetchone()
                state = _decode_sqlite_run_state(raw_state, connection)
                if state.get("run_id") != run_id:
                    raise ValueError("SQLite workflow deadline state is inconsistent")
                updated = _expire_waiting_workflow_state(state, now)
                if updated is None:
                    _sync_workflow_deadline_index(connection, state)
                    continue
                _save_waiting_terminal_state(connection, updated)
                expired.append(updated)
            if on_expiry is not None:
                on_expiry(connection, expired)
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
        with self._snapshot() as connection:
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
                if (state := _decode_sqlite_run_state(raw_state, connection)).get("error_code")
                == "workflow_timeout"
            ]

    def request_cancellation(self, run_id: str, *, execution_guard: Optional[Callable[[], None]] = None, on_request=None):
        with self._writer(execution_guard) as connection:
            _, raw, existing = _run_ledger(connection, run_id, "run_cancellations")
            state = _decode_sqlite_run_state(raw, connection)
            status = str(state.get("status", ""))
            if status in {"completed", "failed", "interrupted"}:
                raise ValueError(f"run {run_id} is already {status}")
            newly_requested = status != "cancelled" and existing is None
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
            elif status != "cancelled":
                state = dict(state, status="cancel_requested")
            if status == "waiting" or (status == "cancelled" and existing not in (None, "applied")):
                connection.execute("update run_cancellations set status='applied', applied_at=? where run_id=?",
                                   (_utc_now(), run_id))
            if on_request:
                on_request(connection, state)
            return state, newly_requested

    def cancellation_requested(self, run_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "select status from run_cancellations where run_id = ?", (run_id,)
            ).fetchone()
        return bool(row and str(row[0]) == "requested")

    def mark_cancellation_applied(self, run_id: str) -> None:
        with self._connection() as connection:
            _apply_cancellation(connection, run_id)

    def _initialize(self, workspace=None) -> None:
        with self._schema_writer(workspace) as connection:
            schema.install(connection, schema.RUNS)
            if self.db_path.name == UNIFIED_DATABASE:
                had_journal = schema.has_table(connection, "run_checkpoint_changes")
                schema.install(connection, schema.WORKFLOWS)
                _run_checkpoint.initialize_documents(connection)
                if not had_journal:
                    upgrade_run_checkpoints(connection)
            columns = schema.column_names(connection, "run_summaries")
            if "detail_projection_json" not in columns or "snapshot_errors_json" not in columns:
                snapshot_shapes.discard(connection)
            for column in ("detail_projection_json", "snapshot_errors_json"):
                if column not in columns:
                    connection.execute(f"alter table run_summaries add column {column} text not null default ''")
            _initialize_workflow_deadline_index(connection)
            repair_run_projections(connection)
            snapshot_shapes.install(connection)
            self._has_snapshot_shapes = True


def repair_run_projections(db):
    db.execute("delete from run_summaries where run_id not in (select run_id from runs)")
    rows = db.execute("""select r.run_id,r.state_json from runs r left join run_summaries s using(run_id)
        where s.run_id is null or s.detail_projection_json='' or s.snapshot_errors_json='' or r.state_json=''
        order by r.run_id""")
    for run_id, raw in rows:
        if raw == "":
            _rebuild_run_projections(db, run_id)
        else:
            _upsert_sqlite_summary(db, _decode_sqlite_run_state(raw, db))

    repair_group_timers(db)


def create_run_store(state_dir: Path, storage: str):
    return create_store(state_dir, storage, "run")


@contextmanager
def existing_run_review(state_dir, error, *, audit=False, malformed=()):
    """Distinguish unavailable storage at open from an absent run in an admitted workspace."""
    unavailable = (OSError, ValueError, sqlite3.Error)
    try:
        runs = SqliteRunStore(state_dir, read_only=True)
        control = SqliteControlStore(state_dir, read_only=True) if audit else None
    except unavailable:
        raise ValueError(error) from None
    try:
        yield runs, control
    except FileNotFoundError:
        raise FileNotFoundError("run not found") from None
    except (unavailable + malformed):
        raise ValueError(error) from None


def read_existing_run_state(state_dir: Path, storage: str, run_id: str, *, reject_duplicates=False) -> RunState:
    """Read one bounded run document without creating directories or upgrading a store."""
    if not is_local_run_id(run_id):
        raise ValueError("a valid local run ID is required")
    root = Path(state_dir)
    try:
        if storage == "json" and (root / "state-layout.json").exists():
            storage = "sqlite"
        if storage == "json":
            from .persistence.json_exchange import read_legacy_run
            runs = root / "runs"
            if root.is_symlink() or runs.is_symlink():
                raise ValueError("invalid run directory")
            state = read_legacy_run(runs / (run_id + ".json"), reject_duplicates=reject_duplicates)
        elif storage == "sqlite":
            return SqliteRunStore(root, read_only=True).load(run_id, reject_duplicates=reject_duplicates)
        else:
            raise ValueError("unsupported run storage")
        if not isinstance(state, dict) or state.get("run_id") != run_id:
            raise ValueError("invalid run document")
    except (OSError, ValueError, RecursionError, sqlite3.Error):
        raise ValueError("local run state is unavailable") from None
    return state


class SqliteControlStore(_SQLiteStore):
    """Persist the immutable workflow registry, idempotency claims and audit chain."""

    split_name = "control.sqlite3"

    def __init__(self, state_dir: Path, *, read_only: bool = False, _runtime=None):
        self._checkpoint_transaction = ContextVar("control_checkpoint_connection", default=None)
        self.workflows_dir = Path(state_dir) / "workflows"
        super().__init__(state_dir, read_only=read_only, _runtime=_runtime)

    def load_index(self) -> Dict[str, WorkflowRecord]:
        return dict(self.iter_workflow_records())

    def get_workflow_record(self, workflow_id: str, version: str, *, required=True):
        key = _workflow_record_key(workflow_id, version)
        with self._connection() as connection:
            return _registry_record(connection, key, required=required)

    def resolve_workflow_version(self, workflow_id: str, requested: str) -> str:
        """Resolve an exact version or an indexed alias in one SQLite snapshot."""

        workflow_id = str(workflow_id)
        requested = str(requested)
        with self._snapshot() as connection:
            exact = connection.execute(
                "select 1 from workflow_versions where record_key = ? limit 1",
                (_workflow_record_key(workflow_id, requested),),
            ).fetchone()
            if exact is not None:
                return requested
            if not self.read_only or schema.has_table(connection, "workflow_alias_index"):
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
                    if record.get("status") == "published" and requested in workflow_record_aliases(record):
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
        query = "select record_key, record_json from workflow_versions order by record_key"
        with self._connection() as connection, read_rows(connection, query) as rows:
            for record_key, raw in rows:
                yield str(record_key), _decode_sqlite_workflow_record(raw)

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

    def _registry_batches(self, keys, query):
        """Stay below both engines' bind limits while consuming an arbitrary key stream once."""
        keys = iter(keys)
        with self._connection() as db:
            while batch := tuple(islice(keys, 500)):
                marks = ",".join("?" for _ in batch)
                yield batch, db.execute(query.format(marks=marks), batch)

    def artifact_memberships(self, paths):
        """Classify a filesystem walk against registry paths without loading the registry."""
        query = "select distinct artifact from workflow_versions where artifact in ({marks})"
        for batch, rows in self._registry_batches(paths, query):
            known = {row[0] for row in rows}
            for path in batch:
                yield path, path in known

    def artifact_reference_exists(self, relative: str) -> bool:
        return next(self.artifact_memberships((str(relative),)))[1]

    def audit_event_type_exists_for_run(self, run_id: str, event_type: str) -> bool:
        """Check one run/event projection without loading audit payloads."""

        return bool(self.recorded_lifecycles([(str(run_id), str(event_type))]))

    def save_index(self, index: Dict[str, WorkflowRecord]) -> None:
        records = [_registry_values(key, record) for key, record in index.items()]
        with self._writer() as connection:
            connection.execute("delete from workflow_alias_index")
            connection.execute("delete from workflow_versions")
            connection.executemany(_INSERT_REGISTRY_RECORD, records)
            for key, record in index.items():
                _sync_workflow_alias_index(connection, key, record)

    def publish_workflow_record(
        self,
        record: WorkflowRecord,
        *,
        artifact_path: Path = None,
        topology: Tuple[int, int],
        audit_event: AuditEvent,
    ) -> WorkflowRecord:
        """Insert one immutable registry record and its audit row atomically."""

        workflow_id = str(record.get("workflow_id", ""))
        version = str(record.get("version", ""))
        key = _workflow_record_key(workflow_id, version)
        values = _registry_values(key, record)
        with self._writer() as connection:
            existing = _registry_record(connection, key, required=False, mutation=True)
            if existing is not None:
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

            connection.execute(_INSERT_REGISTRY_RECORD, values)
            connection.execute(
                "insert into workflow_topology_counts(record_key,node_count,edge_count) values(?,?,?)",
                (key, *topology),
            )
            _sync_workflow_alias_index(connection, key, record)
            _append_audit_connection(connection, audit_event)
            return dict(record)

    def workflow_topology_counts(self, keys):
        """Read only counts for the currently selected published versions."""
        query = "select record_key,node_count,edge_count from workflow_topology_counts where record_key in ({marks})"
        return {key: (nodes, edges) for _, rows in self._registry_batches(keys, query)
                for key, nodes, edges in rows} if keys else {}

    def inspect_document(self, record):
        path = self.state_dir / str(record.get("artifact", ""))
        return inspect_workflow_artifact(self.state_dir, path, str(record.get("checksum", "")))

    def cleanup_unregistered_artifact(
        self,
        record_key: str,
        artifact_path: Path,
        checksum: str,
    ) -> bool:
        """Remove a newly-created artifact only while its registry key is absent."""

        with self._writer() as connection:
            row = connection.execute(
                "select 1 from workflow_versions where record_key = ?",
                (str(record_key),),
            ).fetchone()
            if row is not None:
                return False
            if workflow_artifact_issue(self.state_dir, artifact_path, checksum) is not None:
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
        with self._writer() as connection:
            record = _registry_record(connection, key, mutation=True)
            was_deprecated = record.get("status") == "deprecated"
            aliases = workflow_record_aliases(record)
            if expected_checksum:
                if (
                    str(record.get("checksum", "")) != str(expected_checksum)
                    or sorted(aliases) != sorted(str(alias) for alias in expected_aliases)
                ):
                    raise ValueError("workflow deprecation precondition failed")
            if not aliases and was_deprecated:
                return record
            if aliases:
                record.pop("aliases", None)
            if not was_deprecated:
                record["status"] = "deprecated"
                record["deprecated_at"] = str(deprecated_at)

            _update_alias_records(connection, {key: record}, columns=("status", "deprecated_at"))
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

        with self._writer() as connection:
            target_key = _workflow_record_key(workflow_id, version)
            target = _registry_record(connection, target_key)
            if target.get("status") != "published":
                raise ValueError(
                    f"workflow version is not published: {workflow_id}@{version}"
                )

            updates = dict(_iter_indexed_workflow_alias_records(connection, workflow_id, alias))
            holders = [str(record.get("version", "")) for record in updates.values() if record.get("status") == "published"]
            if expected_current_version and holders != [str(expected_current_version)]:
                raise ValueError(f"workflow alias precondition failed: {workflow_id}@{alias}")
            if holders == [version] and alias in workflow_record_aliases(target):
                return target

            for record in updates.values():
                remaining = [value for value in workflow_record_aliases(record) if value != alias]
                if remaining:
                    record["aliases"] = remaining
                else:
                    record.pop("aliases", None)
            target = updates.get(target_key, target)
            aliases = workflow_record_aliases(target)
            if alias not in aliases:
                target["aliases"] = sorted({*aliases, alias})
                updates[target_key] = target

            if updates:
                _update_alias_records(connection, updates)
                _append_audit_connection(connection, audit_event)
            return target

    def append_audit(self, event: AuditEvent) -> None:
        self.append_audit_batch([event])

    def append_audit_batch(self, events: List[AuditEvent]) -> None:
        self._write_audit_batch(events)

    def append_audit_batch_if_missing(
        self, events: List[AuditEvent], *, write_guard: Optional[Callable[[], None]] = None, single_terminal=False,
    ) -> None:
        def present(db, event):
            # Legacy writers used wall time for the one durable terminal outcome.
            if single_terminal and event["type"] in ("run_completed", "run_failed", "run_cancelled"):
                return _lifecycle_recorded(db, event)
            return _audit_exists(db, event)

        self._write_audit_batch(events, present=present, write_guard=write_guard)

    def recorded_lifecycles(self, keys):
        """Read existing (run_id, event_type) pairs without decoding audit payloads."""
        if not keys:
            return set()
        seen = set()
        with self._connection() as db:
            # A split deadline sweep may combine two pages. Keep every query
            # below SQLite's historical 999-parameter limit.
            for offset in range(0, len(keys), 400):
                batch = keys[offset:offset + 400]
                values = ", ".join("(?, ?)" for _ in batch)
                seen.update(db.execute(f"""with wanted(run_id, kind) as (values {values})
                    select run_id, kind from wanted w where exists (
                        select 1 from audit_events a where a.run_id=w.run_id and a.event_type=w.kind)""",
                    [value for key in batch for value in key]).fetchall())
        return seen

    def append_lifecycle_if_missing(self, events, *, write_guard=None):
        """Repair one lifecycle occurrence per run and type, regardless of historical writer timestamp."""
        if not events:
            return 0
        keys = [(event["run_id"], event["type"]) for event in events]
        recorded = self.recorded_lifecycles(keys)
        missing = [event for key, event in zip(keys, events, strict=True) if key not in recorded]
        return self._write_audit_batch(missing, present=_lifecycle_recorded, write_guard=write_guard) if missing else 0

    def _write_audit_batch(self, events, *, present=None, write_guard=None):
        if not isinstance(events, list):
            raise ValueError("audit events must be a list")
        with self._connection() as connection:
            if not connection.in_transaction:
                connection.execute("begin immediate")
            if write_guard is not None:
                write_guard()
            previous_digest = None
            appended = 0
            for event in events:
                if present is None or not present(connection, event):
                    _, previous_digest = _append_audit_connection(connection, event, previous_digest)
                    appended += 1
            return appended

    def verify_audit_integrity(self) -> Dict[str, object]:
        with self._connection() as connection:
            return _verify_audit_integrity_connection(connection)

    def lookup_trigger_idempotency(
        self, workflow_id: str, workflow_version: str, idempotency_key: str, *, for_replay=False
    ):
        """Read an existing claim without creating or modifying it."""
        # mode=rw retains normal runtime locking but cannot recreate a state
        # database that disappeared after the store was initialized.
        with self._existing_connection() as connection:
            row = _select_trigger_idempotency_row(
                connection, workflow_id, workflow_version, idempotency_key
            )
        return None if row is None else _trigger_idempotency_row(row, for_replay=for_replay)

    def claim_trigger_idempotency(
        self,
        workflow_id: str,
        workflow_version: str,
        idempotency_key: str,
        request_fingerprint: str,
        *, for_replay=False,
    ) -> Dict[str, object]:
        """Atomically reserve one trigger key before executing its side effects."""

        key = (workflow_id, workflow_version, idempotency_key)
        with self._writer() as connection:
            now = _utc_now()
            claimed = connection.execute(
                """insert into trigger_idempotency (
                       workflow_id, workflow_version, idempotency_key, request_fingerprint,
                       status, response_json, created_at, updated_at
                   ) values (?, ?, ?, ?, 'pending', '', ?, ?)
                   on conflict(workflow_id, workflow_version, idempotency_key) do nothing""",
                (*key, request_fingerprint, now, now),
            ).rowcount
            if claimed:
                return {"status": "claimed", "request_fingerprint": request_fingerprint, "response_json": ""}
            return _trigger_idempotency_row(_select_trigger_idempotency_row(connection, *key), for_replay=for_replay)

    @contextmanager
    def recovering_trigger(self, run_store, key, fingerprint, run_id, version, guard, *, for_replay=False):
        """Fence the receipt against the original run, using one writer on unified workspaces."""
        # Split workers check their lease on a runtime-mode connection to the run file.
        # Join that admission mode, then prohibit writes on the independent evidence reader.
        separate = sqlite_connection(run_store.db_path, mode="rw") if run_store.db_path != self.db_path else nullcontext()
        with separate as reader, self._writer(guard) as db, self.join_checkpoint(db):
            if reader is not None:
                reader.execute("pragma query_only=on")
                reader.execute("begin")
            runs = reader or db
            claim = None
            if fingerprint:
                binding = run_store._bound_trigger_run(runs, fingerprint, key[0])
                if not binding or (binding["run_id"], binding["workflow_version"]) != (run_id, version):
                    raise ValueError("recovered trigger lost its original run binding")
                row = _select_trigger_idempotency_row(db, *key)
                if row is None or row[0] != fingerprint:
                    raise ValueError("recovered trigger lost its idempotency claim")
                claim = _trigger_idempotency_row(row, for_replay=for_replay)
            state = None if claim and claim["status"] == "completed" else _read_checkpoint(runs, run_id)
            yield state, claim

    def complete_trigger_idempotency(
        self, workflow_id: str, workflow_version: str, idempotency_key: str, request_fingerprint: str,
        response: Dict[str, object], *, recovery=False,
    ) -> None:
        key = (workflow_id, workflow_version, idempotency_key, request_fingerprint)
        if not self._settle_trigger(key, "completed", _encode_sqlite_trigger_response(response), recovery=recovery):
            raise ValueError("trigger idempotency claim is no longer pending")

    def mark_trigger_idempotency_unresolved(
        self, workflow_id: str, workflow_version: str, idempotency_key: str, request_fingerprint: str,
    ) -> None:
        self._settle_trigger((workflow_id, workflow_version, idempotency_key, request_fingerprint), "unresolved", None)

    def _settle_trigger(self, key, status, response, *, recovery=False):
        eligible = "in ('pending','unresolved')" if recovery else "= 'pending'"
        with self._connection() as db:
            return db.execute(f"""update trigger_idempotency set status=?,response_json=coalesce(?,response_json),updated_at=?
                where workflow_id=? and workflow_version=? and idempotency_key=? and request_fingerprint=? and status {eligible}""",
                              (status, response, _utc_now(), *key)).rowcount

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
        where, parameters = _audit_filters(workflow_id, version, run_id, event_type)
        query = "select payload_json from audit_events" + where + " order by sequence"
        with self._connection() as connection:
            if limit is not None:
                return _recent_documents(connection, query + " desc", limit, _decode_audit_event, parameters)
            return [_decode_audit_event(raw) for (raw,) in connection.execute(query, parameters)]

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

        return not self.missing_audit_events([event])

    def missing_audit_events(self, events):
        if not events:
            return []
        with self._snapshot() as db:
            return list(_missing_audit_batch(db, events))

    def audit_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """Count audit event types for selected runs without loading payloads."""

        return self._selected_event_counts(run_ids, self._audit_event_type_counts)

    @staticmethod
    def _audit_event_type_counts(connection, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        return _group_event_counts(connection, run_ids, "audit_events", "event_type")

    def snapshot_window(self, limit: Optional[int], *, include_audit=True) -> Dict[str, object]:
        """Read registry documents and audit events in the same SQL snapshot."""
        with self._snapshot() as db:
            if limit is None:
                with self.join_checkpoint(db):
                    workflows = ordered_workflows(self)
                    events = self.list_audit_events() if include_audit else []
                counts = dict(sorted(Counter(str(record.get("status", "unknown")) for record in workflows).items()))
                audit_total = len(events)
            else:
                counts = status_counts(db, "workflow_versions")
                workflows = _recent_documents(db, "select record_json from workflow_versions order by published_at desc, record_key desc",
                                              limit, _decode_sqlite_workflow_record)
                if include_audit:
                    audit_total = db.execute("select count(*) from audit_events").fetchone()[0]
                    events = _recent_documents(db, "select payload_json from audit_events order by sequence desc", limit, _decode_audit_event)
            window = {"workflow_total": sum(counts.values()), "workflow_status_counts": counts, "workflows": workflows}
            if include_audit:
                window.update(audit_total=audit_total, audit_events=events)
            return window

    def _initialize(self, workspace=None) -> None:
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        with self._schema_writer(workspace) as connection:
            # A paired workspace installs the registry with the run checkpoint schema.
            if workspace is None:
                schema.install(connection, schema.WORKFLOWS)
            schema.install(connection, schema.AUDIT)
            _ensure_audit_integrity_schema(connection)
            _initialize_workflow_alias_index(connection)

    @contextmanager
    def dashboard_snapshot(self):
        """Pin control and run reads together. Only a fresh SQLite read can reuse a committed page."""
        with self._connection() as db:
            changes = db.total_changes if isinstance(db, _RuntimeConnection) and not db.in_transaction else None
            with _sqlite_read_snapshot(db), self.join_checkpoint(db):
                yield db, changes

    @contextmanager
    def join_checkpoint(self, connection):
        """Share the enclosing run or control transaction for these related queries."""
        token = self._checkpoint_transaction.set(connection)
        try:
            yield
        finally:
            self._checkpoint_transaction.reset(token)

    def _connection(self):
        owner = self._checkpoint_transaction.get()
        return nullcontext(owner) if owner is not None else super()._connection()

    def _existing_connection(self):
        return sqlite_connection(self.db_path, mode="rw")


def ordered_workflows(store):
    """Keep the original key normalization and decoded workflow/version ordering on full reads."""
    return sorted(store.load_index().values(), key=lambda record: (str(record["workflow_id"]), str(record["version"])))


def create_control_store(state_dir: Path, storage: str):
    return create_store(state_dir, storage, "control")


def open_control_workspace(state_dir, storage):
    """Open both domains. A unified SQLite workspace installs its schema in a single transaction."""
    if storage == "sqlite":
        path = runtime_database(state_dir, SqliteRunStore.split_name, initialize=True)
        if path.name == UNIFIED_DATABASE:
            pool = SQLiteRuntimeConnections(path)
            try:
                runs = SqliteRunStore(state_dir, _runtime=pool)
                control = SqliteControlStore(state_dir, _runtime=pool)
                with runs._writer() as db:
                    runs._initialize(db)
                    control._initialize(db)
                    runs.enable_atomic_timeout_audits(db)
                return runs, control
            except BaseException:
                pool.close()
                raise
    runs, control = create_run_store(state_dir, storage), create_control_store(state_dir, storage)
    if runs.db_path == control.db_path:
        runs.enable_atomic_timeout_audits()
    return runs, control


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


def _group_event_counts(connection, run_ids, table, event_type):
    if not run_ids:
        return {}
    placeholders = ",".join("?" for _ in run_ids)
    rows = connection.execute(
        f"select run_id, {event_type} as audit_type, count(*) from {table} "
        f"where run_id in ({placeholders}) group by run_id, audit_type order by run_id, audit_type",
        run_ids,
    )
    counts = {}
    for run_id, kind, count in rows:
        counts.setdefault(str(run_id), {})[str(kind)] = int(count)
    return counts


def _recent_documents(db, ordered_query, limit, decode, parameters=()):
    """Seek newest records first and present the bounded slice in chronological order."""
    rows = db.execute(ordered_query + " limit ?", (*parameters, limit)).fetchall()
    return [decode(raw) for (raw,) in reversed(rows)]


def _audit_filters(workflow_id, version, run_id, event_type):
    fields = {"workflow_id": workflow_id, "workflow_version": version, "run_id": run_id, "event_type": event_type}
    selected = {key: value for key, value in fields.items() if value}
    where = " where " + " and ".join(f"{key} = ?" for key in selected) if selected else ""
    return where, list(selected.values())


def _audit_page_from_connection(
    connection, max_items: int, *, before_sequence: int = 0,
    workflow_id: str = "", version: str = "", run_id: str = "", event_type: str = "",
) -> Dict[str, object]:
    """Read one bounded page and its count from the same SQLite snapshot."""

    _validate_audit_event_limit(max_items)
    if isinstance(before_sequence, bool) or not isinstance(before_sequence, int) or before_sequence < 0:
        raise ValueError("audit page cursor must be a non-negative integer")
    where, parameters = _audit_filters(workflow_id, version, run_id, event_type)
    with _sqlite_read_snapshot(connection):
        total = int(connection.execute("select count(*) from audit_events" + where, parameters).fetchone()[0])
        if before_sequence:
            where += (" and " if where else " where ") + "sequence < ?"
            parameters.append(before_sequence)
        rows = connection.execute(
            "select sequence, payload_json from audit_events" + where + " order by sequence desc limit ?",
            parameters + [max_items + 1],
        ).fetchall()
    has_more = len(rows) > max_items
    selected = rows[:max_items]
    events = [{"sequence": int(sequence), "event": _decode_audit_event(payload_json)}
              for sequence, payload_json in reversed(selected)]
    return {"total": total, "items": events, "has_more": has_more,
            "next_cursor": int(selected[-1][0]) if has_more and selected else 0}


_AUDIT_INDEX_FIELDS = (("type", "event"), ("workflow_id", ""), ("workflow_version", ""), ("run_id", ""), ("timestamp", ""))


_EVENT_COLUMNS = ("event_type", "node_id", "timestamp", "payload_json")


def _bounded_event_columns(limit, predicate=""):
    return ", ".join(f"case when {predicate}length(cast({column} as blob)) <= {limit} then {column} end"
                     for column in _EVENT_COLUMNS)


_DETAIL_EVENT_COLUMNS = ", ".join(_EVENT_COLUMNS)
_PAGE_EVENT_COLUMNS = _bounded_event_columns(65536)
_GATE_EVENT_COLUMNS = _bounded_event_columns(_MAX_APPROVAL_EVENT_BYTES, "event_type in ('human_gate_waiting', ?) and ")


def gate_event_rows(db, run_id, first, last, decision_kind):
    """Seek one visit without transferring documents or metadata from unrelated events."""
    return db.execute(f"select sequence, {_GATE_EVENT_COLUMNS} from run_events "
                      "where run_id = ? and sequence between ? and ? order by sequence",
                      (decision_kind,) * len(_EVENT_COLUMNS) + (run_id, first, last))


def _event_tail(db, run_id, limit, *, before=None, columns=_DETAIL_EVENT_COLUMNS):
    # The latest tail is intentionally unconstrained by the summary count: excess durable rows must be detected.
    bound, args = ("", ()) if before is None else (" and sequence < ?", (before,))
    return db.execute(f"select sequence, {columns} from run_events where run_id = ?{bound} order by sequence desc limit ?",
                      (run_id, *args, limit)).fetchall()


def _chronological_rows(rows, upper, limit, error):
    if len(rows) != min(upper, limit):
        raise ValueError(error)
    for sequence, row in enumerate(reversed(rows), upper - len(rows) + 1):
        if sequence != row[0]:
            raise ValueError(error)
        yield row


def checked_indexed_event(row, error, *, default):
    """Prove a bounded event document agrees with its separately indexed fields."""
    _, kind, node, stamp, payload = row
    if not isinstance(kind, str) or not kind or not all(isinstance(v, str) for v in (node, stamp, payload)):
        raise ValueError(error)
    try:
        event = json.loads(payload, object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        raise ValueError(error) from None
    if (not isinstance(event, dict)
            or (event.get("type"), event.get("node_id", default), event.get("timestamp", default)) != (kind, node, stamp)):
        raise ValueError(error)
    return event


def _event_value(event: Dict[str, object], key: str, default: str) -> str:
    value = event.get(key, default)
    return str(value) if value is not None else default


_REGISTRY_COLUMNS = ("workflow_id", "name", "version", "status", "checksum", "artifact", "published_at", "deprecated_at")
_INSERT_REGISTRY_RECORD = (
    "insert into workflow_versions(record_key, " + ", ".join(_REGISTRY_COLUMNS)
    + ", record_json) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _registry_fields(record, columns):
    return (str(record.get(field, "")) for field in columns)


def _registry_values(key, record):
    return (key, *_registry_fields(record, _REGISTRY_COLUMNS), _encode_sqlite_workflow_record(record))


def _registry_record(connection, key, *, required=True, mutation=False):
    row = connection.execute("select record_json from workflow_versions where record_key=?", (key,)).fetchone()
    if row is None:
        if required:
            raise ValueError(f"workflow version not found: {key}")
        return None
    try:
        return _decode_sqlite_workflow_record(row[0])
    except (TypeError, ValueError) as error:
        if mutation:
            raise ValueError("workflow registry record is invalid") from error
        raise


def _workflow_record_key(workflow_id: str, version: str) -> str:
    return f"{workflow_id}@{version}"


def _require_publish_artifact(path: Path, checksum: str, *, root: Path) -> None:
    if workflow_artifact_issue(root, path, checksum) is not None:
        raise ValueError("published workflow artifact unavailable")


def workflow_record_aliases(record: WorkflowRecord) -> List[str]:
    aliases = record.get("aliases", [])
    if not isinstance(aliases, list):
        return []
    return [str(alias) for alias in aliases if str(alias)]


def _update_alias_records(connection, updates, *, columns=()):
    """Publish changed registry documents and their alias memberships in the caller's transaction."""
    ordered = sorted(updates.items())
    assignments = "".join(f"{field}=?, " for field in columns)
    connection.executemany(f"update workflow_versions set {assignments}record_json=? where record_key=?",
                           ((*_registry_fields(record, columns), _encode_sqlite_workflow_record(record), key)
                            for key, record in ordered))
    for key, record in ordered:
        _sync_workflow_alias_index(connection, key, record)


def _initialize_workflow_alias_index(connection) -> None:
    """Build the derived alias membership index once inside initialization."""

    if schema.has_table(connection, "workflow_alias_index"):
        return
    schema.install(connection, schema.ALIASES)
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
    aliases = sorted(set(workflow_record_aliases(record)))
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
            or alias not in workflow_record_aliases(record)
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


_AUDIT_ATTRIBUTION = ("actor_id", "tenant_id", "trace_id")


def _attributed_event(event):
    if event.get("type") == "gate_vote_recorded" and "actor_id" in event:
        event = dict(event, voter_id=event.get("voter_id", event["actor_id"]))
    identity = current_identity()
    if not identity:
        return event
    return {**event, **{field: identity[field] for field in _AUDIT_ATTRIBUTION if identity.get(field)}}


def logical_audit_event(event):
    """Canonical business event across multiple request/recovery contexts."""
    logical = {k: v for k, v in event.items() if k not in _AUDIT_ATTRIBUTION}
    if event.get("type") == "gate_vote_recorded" and "actor_id" in event:
        logical.setdefault("voter_id", event["actor_id"])
    return logical


def _lifecycle_recorded(db, event):
    return db.execute("select 1 from audit_events where run_id=? and event_type=? limit 1",
                      (event["run_id"], event["type"])).fetchone() is not None


_ATTRIBUTED_PAYLOAD = " or ".join(f"""instr(payload_json,'"{field}":')""" for field in _AUDIT_ATTRIBUTION)


def _audit_exists(db, event):
    key = _encode_audit_event(logical_audit_event(event))
    keys = {key}
    _subtract_recorded(db, _event_value(event, "run_id", ""), _event_value(event, "type", "event"), keys)
    return not keys


def _subtract_recorded(db, run_id, kind, keys):
    """Only transfer exact candidate payloads or older rows carrying request attribution."""
    marks = ",".join("?" for _ in keys)
    query = f"""select payload_json from audit_events where run_id=? and event_type=?
                and (payload_json in ({marks}) or {_ATTRIBUTED_PAYLOAD})"""
    values = (run_id, kind, *keys)
    # A single admission keeps the historical lightweight client cursor; larger groups
    # stream their shared candidates through the PostgreSQL cursor in bounded blocks.
    with (closing(db.execute(query, values)) if len(keys) == 1 else read_rows(db, query, values)) as rows:
        for (raw,) in rows:
            key = raw if raw in keys else _encode_audit_event(logical_audit_event(_decode_audit_event(raw)))
            keys.discard(key)
            if not keys:
                break


def _missing_audit_batch(db, events):
    # Keep the parameter count and the number of simultaneous canonical payloads bounded.
    for offset in range(0, len(events), 32):
        batch = events[offset:offset + 32]
        requested, missing = [], {}
        try:
            for event in batch:
                key = _encode_audit_event(logical_audit_event(event))
                scope = _event_value(event, "run_id", ""), _event_value(event, "type", "event")
                missing.setdefault(scope, set()).add(key)
                requested.append((scope, key))
            for scope, keys in missing.items():
                _subtract_recorded(db, *scope, keys)
        except (TypeError, ValueError, AttributeError):
            # Preserve the first diagnostic in request order when a historical row is corrupt.
            yield from (event for event in batch if not _audit_exists(db, event))
        else:
            yield from (event for event, (scope, key) in zip(batch, requested, strict=True) if key in missing[scope])


def _append_audit_connection(connection, event: AuditEvent, previous_digest=None):
    event = _attributed_event(event)
    if previous_digest is None:
        row = connection.execute("select digest from audit_events order by sequence desc limit 1").fetchone()
        previous_digest = str(row[0]) if row and row[0] is not None else ""
    indexed = tuple(_event_value(event, key, default) for key, default in _AUDIT_INDEX_FIELDS)
    returning = getattr(connection, "audit_returning", "")
    cursor = connection.execute(
        """insert into audit_events(event_type,workflow_id,workflow_version,run_id,timestamp,payload_json,prev_digest,digest)
           values (?,?,?,?,?,?,?,'')""" + returning,
        (*indexed, _encode_audit_event(event), previous_digest))
    sequence = cursor.fetchone()[0] if returning else cursor.lastrowid
    digest = _audit_digest(sequence, previous_digest, event)
    connection.execute("update audit_events set digest = ? where sequence = ?", (digest, sequence))
    return sequence, digest


def _ensure_audit_integrity_schema(connection, *, rebuild=False) -> None:
    columns = set(schema.column_names(connection, "audit_events"))
    if columns == _LEGACY_AUDIT_COLUMNS:
        connection.execute(
            "alter table audit_events add column prev_digest text not null default ''"
        )
        connection.execute(
            "alter table audit_events add column digest text not null default ''"
        )
        rebuild = True
    elif columns != _CURRENT_AUDIT_COLUMNS:
        raise ValueError("SQLite table has an incompatible audit_events layout")
    if rebuild:
        _rebuild_audit_integrity_connection(connection)


def _rebuild_audit_integrity_connection(connection) -> None:
    if _retention_links.exists(connection) and connection.execute("select 1 from audit_retention_links limit 1").fetchone():
        raise ValueError("audit history contains sealed retention links")
    previous_digest = _AUDIT_GENESIS_DIGEST
    query = "select sequence, payload_json, prev_digest, digest from audit_events order by sequence"
    with read_rows(connection, query) as rows:
        for sequence, raw, stored_previous, stored_digest in rows:
            try:
                payload = _decode_audit_event(raw)
            except (TypeError, ValueError) as error:
                raise ValueError("audit event payload is invalid") from error
            digest = _audit_digest(int(sequence), previous_digest, payload)
            if stored_previous != previous_digest or stored_digest != digest:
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
    columns = set(schema.column_names(connection, "audit_events"))
    if columns not in (_LEGACY_AUDIT_COLUMNS, _CURRENT_AUDIT_COLUMNS):
        return _audit_integrity_result(status="invalid", reason="schema_mismatch")
    def source_count():
        return int(connection.execute("select count(*) from audit_events").fetchone()[0])

    if columns == _LEGACY_AUDIT_COLUMNS:
        return _audit_integrity_result(status="legacy_unsealed", event_count=source_count(), reason="integrity_columns_missing")

    def invalid(reason, sequence=0):
        return _audit_integrity_result(status="invalid", event_count=source_count(), first_invalid_sequence=sequence, reason=reason)

    query = """select sequence, 1 as is_event, event_type, workflow_id, workflow_version, run_id,
                      timestamp, payload_json, prev_digest, digest from audit_events"""
    if _retention_links.exists(connection):
        if not _retention_links.valid_receipts(connection):
            return invalid("digest_mismatch")
        query += """ union all select sequence, 0, null, null, null, null, null, null, prev_digest, digest
                     from audit_retention_links"""
    previous_sequence, previous_digest = 0, _AUDIT_GENESIS_DIGEST
    count = 0
    with read_rows(connection, query + " order by sequence") as rows:
        for sequence_value, is_event, *fields, raw, stored_previous, stored_digest in rows:
            count += is_event
            try:
                sequence = int(sequence_value)
            except (TypeError, ValueError):
                return invalid("sequence_invalid")
            if sequence <= previous_sequence:
                return invalid("sequence_out_of_order", sequence)
            if fields[0] is None and raw is None:
                # Hash-only retention links have already been authenticated by their receipt.
                if stored_previous != previous_digest:
                    return invalid("prev_digest_mismatch", sequence)
            else:
                try:
                    payload = _decode_audit_event(raw)
                except (TypeError, ValueError):
                    return invalid("payload_invalid", sequence)
                if any(key in payload and str(stored or "") != _event_value(payload, key, default)
                       for (key, default), stored in zip(_AUDIT_INDEX_FIELDS, fields, strict=True)):
                    return invalid("column_mismatch", sequence)
                if str(stored_previous or "") != previous_digest:
                    return invalid("prev_digest_mismatch", sequence)
                if str(stored_digest or "") != _audit_digest(sequence, previous_digest, payload):
                    return invalid("digest_mismatch", sequence)
            previous_sequence, previous_digest = sequence, stored_digest
    return _audit_integrity_result(status="valid", event_count=count, head_digest=previous_digest)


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


def _run_ledger(db, run_id, ledger):
    """Read the named run and its optional ticket in the admitting writer transaction."""
    row = db.execute(f"""select r.status, r.state_json,
                            case when t.run_id is not null then coalesce(t.status,'') end
                         from runs r left join {ledger} t using(run_id) where r.run_id=?""", (run_id,)).fetchone()
    if row is None:
        raise FileNotFoundError(f"run not found: {run_id}")
    return row


def _ticket_identity(owner, execution):
    return _required_execution_value(owner, "owner"), _required_execution_value(execution, "id")


def _update_active_ticket(db, run_id, status, ticket=()):
    owner = " and owner_id=? and execution_id=?" if ticket else ""
    db.execute("update run_executions set status=?, updated_at=? where run_id=? and status='active'" + owner,
               (status, _utc_now(), run_id, *ticket))


def _active_ticket(db, run_id, owner, execution, *, read_cancellation=False):
    projection = ("c.status from run_executions e left join run_cancellations c using(run_id)"
                  if read_cancellation else "1 from run_executions e")
    row = db.execute(f"select {projection} where e.run_id=? and e.owner_id=? and e.execution_id=? and e.status='active'",
                     (run_id, owner, execution)).fetchone()
    if row is None:
        raise ExecutionFencedError("execution ownership was fenced")
    return row[0]


def _apply_cancellation(db, run_id):
    db.execute("update run_cancellations set status='applied', applied_at=? where run_id=? and status='requested'",
               (_utc_now(), run_id))


def _save_cancellable_checkpoint(db, state, cancellation, *, committed=None, append_events=True, initial=False):
    if committed is not None:
        # Ownerless checkpoints can arrive after cancellation committed its terminal state.
        terminal = _decode_sqlite_run_state(committed, db)
        state.clear()
        state.update(terminal)
    else:
        if cancellation and state.get("status") != "cancelled":
            cancelled = _cancel_proposed_checkpoint(db, state)
            state.clear()
            state.update(cancelled)
        _upsert_sqlite_state(db, state, append_events=append_events, initial=initial)
    if cancellation == "requested":
        _apply_cancellation(db, state["run_id"])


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
            """select state_json from runs where run_id=? and status='running'
               and typeof(state_json)='text' and length(cast(state_json as blob)) <= ?""",
            (state["run_id"], MAX_SQLITE_RUN_STATE_BYTES),
        ).fetchone()
        if row is None:
            raise ExecutionFencedError("execution ownership was fenced")
        checkpoint = _decode_sqlite_run_state(row[0], connection)
        if checkpoint.get("run_id") != state["run_id"] or checkpoint.get("status") != "running":
            raise ExecutionFencedError("execution ownership was fenced")
        state = {**checkpoint, "execution": state["execution"]}  # retain the cleared clocks
    return _cancel_state(state)


def _terminal_markers(state, status, *kinds):
    events = list(state.get("events", []))
    for kind in kinds:
        if not any(isinstance(event, dict) and event.get("type") == kind for event in events):
            events.append({"type": kind, "node_id": str(state.get("current_node", "")), "timestamp": _utc_now()})
    return {**state, "events": events, "status": status}


def _cancel_state(state: RunState) -> RunState:
    return _terminal_markers(state, "cancelled", "run_cancel_requested", "run_cancelled")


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
    if (len(events) <= index or events[:index] != before
            or not gate_markers(before[-1], events[index], node) or events[index].get("approved") is not approved):
        return "unconfirmed"
    # A later segment, even a new visit to the same node, is not ours to settle.
    for event in events[index + 1:]:
        if (not isinstance(event, dict) or not isinstance(event.get("type"), str)
                or event["type"] in {"human_gate_waiting", "human_gate_resumed", "run_completed",
                                     "run_failed", "run_cancelled", "run_interrupted"}):
            return "unconfirmed"
    return "interrupted"


def _interrupt_state(state: RunState) -> RunState:
    updated = _terminal_markers(state, "interrupted", "run_interrupted")
    if updated["workflow"].get("schema_version") == "0.3.0":
        from .engine.checkpoints import replayable
        updated["execution"] = {**updated["execution"], "recovery": "replayable" if replayable(updated) else "uncertain"}
    return updated


def _iter_foreign_active_execution_rows(connection, current_owner: str, max_items: Optional[int] = None):
    """Return a cursor for active executions owned by another process."""

    # Distributed queue jobs recover under their own lease. Scheduler leadership
    # can change while a worker on another host is still executing a job.
    additional_fence = getattr(connection, "scheduler_recovery_filter", "")
    return connection.execute(
        f"""
        select e.run_id, r.state_json
        from run_executions e join runs r on r.run_id = e.run_id
        where e.status = 'active' and e.owner_id != ? {additional_fence}
        order by e.run_id
        limit ?
        """,
        (str(current_owner), -1 if max_items is None else max_items),
    )


def _iter_interrupted_run_rows(connection, after_run_id: str = ""):
    """Return a cursor for interrupted states in stable cursor order."""

    predicate = " and run_id > ?" if after_run_id else ""
    return connection.execute(
        "select state_json from runs where status = 'interrupted'" + predicate + " order by run_id",
        (str(after_run_id),) if after_run_id else (),
    )


def _required_execution_value(value: str, field: str) -> str:
    normalized = str(value or "")
    if not normalized or len(normalized) > 128:
        raise ValueError(f"execution {field} must be a non-empty string of at most 128 characters")
    return normalized


def _validate_sweep_limit(limit: int) -> None:
    validate_limit(limit, MAX_WORKFLOW_DEADLINE_SWEEP_RUNS, "workflow deadline sweep limit")


def _encode_stored_object(document, label, maximum, *, compact=False):
    if not isinstance(document, dict):
        raise ValueError(f"{label} must be an object")
    try:
        text = json.dumps(document, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":") if compact else None)
        length = len(text.encode("utf-8"))
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError) as error:
        raise ValueError(f"{label} is not JSON serializable") from error
    if length > maximum:
        raise ValueError(f"{label} exceeds {maximum} bytes")
    return text


def _encode_sqlite_run_state(state: RunState) -> str:
    return _encode_stored_object(state, "SQLite run state", MAX_SQLITE_RUN_STATE_BYTES)


def _encode_sqlite_workflow_record(record: WorkflowRecord) -> str:
    return _encode_stored_object(record, "SQLite workflow record", MAX_SQLITE_WORKFLOW_RECORD_BYTES)


def _encode_sqlite_trigger_response(response: Dict[str, object]) -> str:
    return _encode_stored_object(response, "SQLite trigger response", MAX_SQLITE_TRIGGER_RESPONSE_BYTES, compact=True)


def _encode_audit_event(event: AuditEvent) -> str:
    return _encode_stored_object(event, "audit event", MAX_AUDIT_EVENT_BYTES)


def _decode_stored_object(raw, label, maximum, *, json_lines=False, object_pairs_hook=None):
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        if json_lines:
            text = text.rstrip("\r\n")
        length = len(text.encode("utf-8"))
    except (TypeError, UnicodeError) as error:
        raise ValueError(f"{label} is not valid UTF-8") from error
    if length > maximum:
        raise ValueError(f"{label} exceeds {maximum} bytes")
    try:
        document = json.loads(text, object_pairs_hook=object_pairs_hook)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError(f"{label} is not valid JSON") from error
    if not isinstance(document, dict):
        raise ValueError(f"{label} must be an object")
    return document


def _decode_audit_event(raw_event: object) -> AuditEvent:
    return _decode_stored_object(raw_event, "audit event", MAX_AUDIT_EVENT_BYTES, json_lines=True)


_CHECKPOINT_COLUMNS = """run_id, length(cast(state_json as blob)),
    case when typeof(state_json)='text' and length(cast(state_json as blob))<=? then state_json end"""


def _read_checkpoint(db, run_id, *, reject_duplicates=False, unavailable=None):
    row = db.execute(f"select {_CHECKPOINT_COLUMNS} from runs where run_id=?", (MAX_SQLITE_RUN_STATE_BYTES, run_id)).fetchone()
    if unavailable and (row is None or row[2] is None):
        raise ValueError(unavailable)
    if row is None:
        raise FileNotFoundError(f"run not found: {run_id}")
    return _checkpoint_from_row(db, row, reject_duplicates=reject_duplicates)


def _checkpoint_from_row(db, row, *, reject_duplicates=False):
    run_id, size, raw = row
    if raw is None:
        if size is not None and size > MAX_SQLITE_RUN_STATE_BYTES:
            raise ValueError(f"SQLite run state exceeds {MAX_SQLITE_RUN_STATE_BYTES} bytes")
        raise ValueError("SQLite run state is not valid JSON")
    if raw == "" and schema.has_table(db, "run_checkpoint_changes"):
        # Without the materialized revision pointer, require an unbroken journal starting at revision one.
        complete = db.execute("""select 1 from run_checkpoint_changes where run_id=? group by run_id
                                 having min(revision)=1 and max(revision)=count(*)""", (run_id,)).fetchone()
        if complete is None:
            raise ValueError("SQLite run checkpoint revisions are incomplete")
        return _run_checkpoint.replay(db, run_id, MAX_SQLITE_RUN_STATE_BYTES)
    state = _decode_sqlite_run_state(raw, db, reject_duplicates=reject_duplicates)
    if state.get("run_id") != run_id:
        raise ValueError("SQLite run checkpoint reference is inconsistent")
    return state


def _decode_sqlite_run_state(raw_state: object, connection=None, *, reject_duplicates=False) -> RunState:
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
    if isinstance(state, list) and len(state) == 3 and connection is not None:
        if state[0] == _run_checkpoint.REFERENCE:
            if type(state[1]) is not int or not isinstance(state[2],dict) or not isinstance(state[2].get("run_id"),str):
                raise ValueError("SQLite run checkpoint reference is inconsistent")
            return _run_checkpoint.replay(connection, state[2]["run_id"], MAX_SQLITE_RUN_STATE_BYTES, revision=state[1])
        if state[0] == _run_checkpoint.FORMAT:
            state = _run_checkpoint.hydrate(connection, state, max_bytes=MAX_SQLITE_RUN_STATE_BYTES,
                                            bytes_used=len(encoded), object_pairs_hook=unique_json_object if reject_duplicates else None)
    if not isinstance(state, dict):
        raise ValueError("SQLite run state must be an object")
    if (connection is not None and isinstance(state.get("run_id"), str)
            and schema.has_table(connection, "run_checkpoint_changes")
            and connection.execute("select 1 from run_checkpoint_changes where run_id=? limit 1",
                                   (state["run_id"],)).fetchone()):
        authoritative = _run_checkpoint.replay(connection, state["run_id"], MAX_SQLITE_RUN_STATE_BYTES)
        if state != authoritative:
            raise ValueError("SQLite run checkpoint projection disagrees with event history")
        return authoritative
    return state


def _decode_sqlite_workflow_record(raw_record: object) -> WorkflowRecord:
    return _decode_stored_object(raw_record, "SQLite workflow record", MAX_SQLITE_WORKFLOW_RECORD_BYTES)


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


def _trigger_idempotency_row(row, *, for_replay=False) -> Dict[str, object]:
    # Only a successful INSERT may return "claimed". Persisted rows describe previous work.
    if row[1] not in ("pending", "unresolved", "completed"):
        raise ValueError("trigger idempotency status is invalid")
    if row[3]:
        raise ValueError(
            f"SQLite trigger response exceeds {MAX_SQLITE_TRIGGER_RESPONSE_BYTES} bytes"
        )
    response_json = str(row[2])
    claim = {"status": str(row[1]), "request_fingerprint": str(row[0]), "response_json": response_json}
    if response_json:
        receipt = _decode_sqlite_trigger_response(response_json, for_replay=for_replay)
        if for_replay:
            claim["receipt"] = receipt
    elif row[1] == "completed":
        raise ValueError("SQLite trigger response is empty")
    return claim


def _decode_sqlite_trigger_response(raw_response, *, for_replay=False):
    # Historical raw claims accept duplicate keys, but they cannot confirm a replay.
    # Preserve malformed JSON as a storage error before checking the request fingerprint.
    unique = True
    def fields(pairs):
        nonlocal unique
        obj = dict(pairs)
        unique = unique and len(obj) == len(pairs)
        return obj

    value = _decode_stored_object(raw_response, "SQLite trigger response", MAX_SQLITE_TRIGGER_RESPONSE_BYTES,
                                  object_pairs_hook=fields if for_replay else None)
    return value if unique else None


def _validate_interrupted_recovery_limit(limit: int) -> None:
    validate_limit(limit, MAX_INTERRUPTED_RECOVERY_BATCH, "interrupted recovery limit")


def _validate_page_limit(limit: int) -> None:
    validate_limit(limit, 100, "run page limit")


def _validate_snapshot_limit(limit: int) -> None:
    validate_limit(limit, 1000, "control snapshot limit")


def _validate_run_list_limit(limit: int) -> None:
    validate_limit(limit, MAX_RUN_LIST_ITEMS, "run list limit")


def _expire_waiting_workflow_state(state: RunState, now: str):
    if str(state.get("status", "")) != "waiting":
        return None
    expired = expired_deadline(state.get("execution"), ("workflow_timeout",), lambda: now, suspended=True)
    if expired is None:
        return None
    code, budget, reason = expired
    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    events.append({"type": "run_failed", "node_id": str(state.get("current_node", "")), "timestamp": str(now),
                   "error_code": code, "timeout_ms": budget, "source": "deadline_sweeper"})
    state.update(events=events, status="failed", error_code=code, error=reason)
    clear_clocks(state, ACTIVE_CLOCK, WORKFLOW_CLOCK)
    return state


def _workflow_deadline_us(value: object) -> int:
    timestamp = parse_timestamp(value)
    delta = timestamp - datetime(1, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def count_due_workflow_deadlines(connection, now: str) -> Optional[int]:
    """Count at most one sweep batch plus one eligible row without reading state."""

    if not schema.has_table(connection, "run_deadline_index"):
        return None
    row = connection.execute(
        f"select count(*) from ({_DUE_WORKFLOW_DEADLINES_SQL})",
        (_workflow_deadline_us(now), MAX_WORKFLOW_DEADLINE_SWEEP_RUNS + 1),
    ).fetchone()
    return int(row[0])


def _initialize_workflow_deadline_index(connection) -> None:
    """Build the derived index once, in the same transaction as initialization."""

    if schema.has_table(connection, "run_deadline_index"):
        return
    # Non-NULL entries index waiting deadlines; NULL entries identify terminal
    # workflow timeouts whose audit evidence may need reconciliation.
    schema.install(connection, schema.DEADLINES)
    rows = connection.execute(
        """
        select run_id, state_json from runs
        where status = 'waiting'
           or (status = 'failed' and instr(state_json, '"workflow_timeout"') > 0)
        """
    )
    for run_id, raw_state in rows:
        state = _decode_sqlite_run_state(raw_state, connection)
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
    connection.execute(_DEADLINE_UPSERT, (state["run_id"], deadline_us))


def _insert_sqlite_initial_run(connection, state: RunState, trigger_fingerprint: str) -> None:
    if connection.execute("select 1 from runs where run_id = ?", (state["run_id"],)).fetchone():
        raise ExecutionFencedError("execution ownership was fenced")
    _upsert_sqlite_state(connection, state, initial=True)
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


def _upsert_sqlite_state(connection, state: RunState, *, append_events: bool = True, initial=False) -> None:
    unified = getattr(connection, "checkpoint_documents", None)
    if unified is None:
        unified = schema.has_table(connection, "run_checkpoint_workflows")
    base = (_run_checkpoint.replay_fields(connection, state["run_id"], MAX_SQLITE_RUN_STATE_BYTES)
            if unified and not initial else _run_checkpoint.EMPTY)
    prepared = (_run_checkpoint.pack(state, MAX_SQLITE_RUN_STATE_BYTES, _encode_sqlite_run_state,
                start=base.event_sequence if append_events and base.kind != "document" else 0,
                historical_bytes=base.event_bytes if append_events else 0, base=base)
                if unified else None)
    if not prepared:
        payload = _encode_sqlite_run_state(state)
    if unified:
        payload, change = _run_checkpoint.prepare_change(state, prepared, MAX_SQLITE_RUN_STATE_BYTES, base)
    events = state.get("events", [])
    if not isinstance(events, list):
        events = []
    connection.execute(_RUN_UPSERT, (*_run_header(state), payload))
    if unified:
        _run_checkpoint.bind(connection, state, prepared, expected_digest=base.workflow_digest)
        if change:
            _run_checkpoint.append_change(connection, change)
    _project_run(connection, state)
    run_id = state["run_id"]
    if append_events:
        # Fenced execution checkpoints, cancellation and recovery all extend
        # their transaction's existing history. Consult the durable cursor so
        # retries after a rollback cannot skip uncommitted events.
        last = base.event_sequence if unified and prepared and base.kind != "document" else connection.execute(
            "select max(sequence) from run_events where run_id = ?", (run_id,)
        ).fetchone()[0] or 0
        if last > len(events):
            raise ExecutionFencedError("checkpoint event history moved backwards")
    else:
        # Unfenced callers must prove that the prefix is unchanged.
        last = 0
        persisted = connection.execute(
            "select sequence, payload_json from run_events where run_id = ? order by sequence", (run_id,)
        )
        indexed = ((index, event) for index, event in enumerate(events, start=1) if isinstance(event, dict))
        for sequence, previous in persisted:
            index, event = next(indexed, (None, None))
            if index != sequence:
                raise ExecutionFencedError("checkpoint event history is immutable")
            expected = prepared.history[sequence-1] if prepared else json.dumps(event, ensure_ascii=False, sort_keys=True)
            if expected != previous and expected != json.dumps(json.loads(previous, object_pairs_hook=unique_json_object),
                                                               ensure_ascii=False, sort_keys=True):
                raise ExecutionFencedError("checkpoint event history is immutable")
            last = sequence
    if prepared and prepared.indexed_events is not None:
        rows = ((run_id, index + 1, *prepared.indexed_events[index - prepared.start]) for index in range(last, len(events)))
    else:
        rows = ((run_id, index, _event_value(event, "type", "event"), _event_value(event, "node_id", ""),
                 _event_value(event, "timestamp", ""), prepared.history[index-prepared.start-1] if prepared else
                 json.dumps(event, ensure_ascii=False, sort_keys=True))
                for index, event in enumerate(events[last:], start=last + 1) if isinstance(event, dict))
    while batch := tuple(islice(rows, _run_checkpoint.EVENT_BATCH_SIZE)):
        values = ",".join(["(?,?,?,?,?,?)"] * len(batch))
        connection.execute("insert into run_events(run_id,sequence,event_type,node_id,timestamp,payload_json) values " + values,
                           tuple(chain.from_iterable(batch)))
    observer = _checkpoint_observer.get()
    if observer:
        if observer[0] == run_id:
            observer[1](connection, state, last)
        elif observer[2] and state.get("execution", {}).get("parent_run_id"):
            observer[2](connection, state, last)


def _project_run(connection, state):
    if isinstance(state.get("workflow"), dict) and state["workflow"].get("schema_version") == "0.3.0":
        from .engine.checkpoints import scheduled_timer
        execution = state.get("execution", {})
        wait = scheduled_timer(execution)
        if state["status"] == "waiting" and wait and not execution.get("parent_run_id"):
            changed = connection.execute(_TIMER_UPSERT,
                               (state["run_id"], wait["sequence"], wait["due_at"], json.dumps(execution.get("identity", {}))))
        else:
            changed = connection.execute("delete from run_timers where run_id=?", (state["run_id"],))
        if changed.rowcount:
            timer_written(connection)
    _upsert_sqlite_summary(connection, state)
    _sync_workflow_deadline_index(connection, state)


def repair_group_timers(db):
    """Backfill suspended pre-upgrade groups in the schema transaction, without running any node."""
    from .engine.dag_runner import refresh_group_timer
    if not db.execute("insert into run_projection_revisions values ('group-timers-v1') on conflict do nothing").rowcount:
        return

    def rebuild(state):
        execution = state.get("execution", {})
        frame = execution.get("group")
        if not frame:
            return
        children = []
        for child_id in frame["children"]:
            try:
                child = _read_checkpoint(db, child_id)
            except FileNotFoundError:
                continue
            if child["status"] == "waiting" and child["execution"].get("parent_run_id") == state["run_id"]:
                rebuild(child)
                children.append(child)
        previous = frame.get("timer")
        refresh_group_timer(state, children)
        if previous != frame.get("timer"):
            _upsert_sqlite_state(db, state)

    after = ""
    while rows := db.execute("select run_id from runs where status='waiting' and run_id>? "
                             "order by run_id limit 100", (after,)).fetchall():
        for (run_id,) in rows:
            state = _read_checkpoint(db, run_id)
            if not state.get("execution", {}).get("parent_run_id"):
                rebuild(state)
        after = rows[-1][0]


def _rebuild_run_projections(db, run_id):
    row = db.execute("select revision,updated_at from run_checkpoint_changes where run_id=? order by revision desc limit 1",
                     (run_id,)).fetchone()
    if row is None:
        raise ValueError("run has no replayable checkpoint")
    revision, updated_at = row
    state = _run_checkpoint.replay(db, run_id, MAX_SQLITE_RUN_STATE_BYTES, revision=revision)
    db.execute("""update runs set workflow_id=?,workflow_version=?,status=?,current_node=?,state_json=?,updated_at=?
                  where run_id=?""", (state.get("workflow_id","workflow"), state.get("workflow_version","0.1.0"),
                  state.get("status","created"), state.get("current_node",""), _run_checkpoint.reference(state, revision), updated_at, run_id))
    _project_run(db, state)
    return state


def upgrade_run_checkpoints(db):
    """Seed replay from earlier complete/normalized checkpoints only after checking event evidence."""
    rows = db.execute("""select run_id,
        case when typeof(state_json)='text' and length(cast(state_json as blob))<=? then state_json end
        from runs r where not exists (select 1 from run_checkpoint_changes c where c.run_id=r.run_id)
        order by run_id""", (MAX_SQLITE_RUN_STATE_BYTES,))
    for run_id, raw in rows:
        state = _decode_sqlite_run_state(raw, db, reject_duplicates=True)
        if state.get("run_id") != run_id:
            raise ValueError("source run identity disagrees with its checkpoint")
        prepared = _run_checkpoint.pack(state, MAX_SQLITE_RUN_STATE_BYTES, _encode_sqlite_run_state)
        _run_checkpoint.bind(db, state, prepared)
        if prepared:
            hydrated = _run_checkpoint.hydrate(db, [_run_checkpoint.FORMAT, len(prepared.history), dict(prepared.fields)],
                    max_bytes=MAX_SQLITE_RUN_STATE_BYTES, bytes_used=len(prepared.fields_json.encode()),
                    object_pairs_hook=unique_json_object, workflow_document=prepared.kind == "workflow")
            if hydrated != state:
                raise ValueError("source run events disagree with the checkpoint")
        payload, change = _run_checkpoint.prepare_change(state, prepared, MAX_SQLITE_RUN_STATE_BYTES, _run_checkpoint.EMPTY)
        _run_checkpoint.append_change(db, change)
        db.execute("update runs set state_json=? where run_id=?", (payload, run_id))


def validate_run_checkpoints(db):
    rows = db.execute(f"select {_CHECKPOINT_COLUMNS}, status from runs order by run_id", (MAX_SQLITE_RUN_STATE_BYTES,))
    for run_id, size, raw, status in rows:
        state = _checkpoint_from_row(db, (run_id, size, raw), reject_duplicates=True)
        if raw != "" and state.get("status", "created") != status:
            raise ValueError("run checkpoint is inconsistent")


def _save_waiting_terminal_state(connection, state: RunState) -> None:
    """Save the authoritative terminal state and fence an unsaved resume."""
    _upsert_sqlite_state(connection, state)
    _update_active_ticket(connection, state["run_id"], "released")


_OVERLAY_DEFAULTS = {key: value for key, value in OVERLAY_DEFAULTS.items() if key != "error"}
_OVERLAY_DEFAULTS["has_error"] = False


def _expand_overlays(stored):
    if not isinstance(stored, dict):
        raise ValueError("SQLite run detail projection is invalid")
    overlays = {}
    for node_id, values in stored.items():
        if not isinstance(values, dict):
            raise ValueError("SQLite run detail projection is invalid")
        overlay = _OVERLAY_DEFAULTS.copy()
        overlay.update((k, v) for k, v in values.items() if k in _OVERLAY_DEFAULTS)
        overlay["node_id"] = node_id
        overlays[node_id] = overlay
    return overlays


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
    compact_overlays = run_overlay_for_nodes(node_ids, state, compact=True)
    errors = {}
    for node_id, overlay in compact_overlays.items():
        error = overlay.pop("error", "")
        if error:
            errors[node_id] = error
            overlay["has_error"] = True
    projection = {"node_ids": node_ids, "node_overlays": compact_overlays}
    if state.get("status") == "waiting":
        from .engine.signals import approval_projection
        projection["approval"] = approval_projection(state)
    detail_projection = _encode_detail_projection(projection)
    connection.execute(_RUN_SUMMARY_UPSERT, (
        *_run_header(state), len(events), len(node_results), state["run_id"],
        detail_projection, json.dumps(errors) if errors else "{}",
    ))


def _encode_detail_projection(projection):
    if "approval" not in projection:
        # Normalized node overlays contain only strings, integers and booleans.
        try:
            return to_json(projection).decode()
        except PydanticSerializationError:
            pass
    # Keep the historical encoding of user-defined gate fields and invalid Unicode.
    return json.dumps(projection, ensure_ascii=False, separators=(",", ":"))


def _inline_shapes(rows):
    """Represent ordinary SQL rows in the same window format as the SQLite directory."""
    shapes = {}
    members = []
    for row in rows:
        key = shapes.setdefault(row[1:], len(shapes))
        members.append((row[0], key))
    members.reverse()  # Match the directory order after registering definitions oldest first.
    return members, ((key, *fields) for fields, key in shapes.items())


def _snapshot_overlay(projection, raw_errors):
    template = _expand_overlays(json.loads(projection)["node_overlays"])
    errors = json.loads(raw_errors)
    for node_id, overlay in template.items():
        overlay.pop("has_error", None)
        overlay["error"] = errors.get(node_id, "")
    return template


def _overlay_copier(template):
    if any(isinstance(value, (list, dict)) for node in template.values() for value in node.values()):
        return deepcopy
    return _copy_run_overlays


def _copy_run_overlays(template):
    return {node: overlay.copy() for node, overlay in template.items()}


def _copy_snapshot_runs(items, counts):
    rows = [{**item, "node_overlays": _copy_run_overlays(item["node_overlays"])} for item in items]
    return {"total": sum(counts.values()), "status_counts": counts.copy(), "items": rows}


def _run_summary_columns(table):
    return ", ".join(f"{table}.{column}" for column in _RUN_SUMMARY_FIELDS)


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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
