"""Workspace tables and indexes shared by SQLite and PostgreSQL.

SQL stays in the database dialects. Only scalar widths and generated keys differ.
Group boundaries let historical split workspaces install each domain independently.
"""
import sqlite3
from contextlib import closing
from functools import lru_cache


REGISTRY_FIELDS = ("workflow_id", "name", "version", "status", "checksum", "artifact", "published_at", "deprecated_at")
RUN_HEADER = ("run_id", "workflow_id", "workflow_version", "status", "current_node")
RUN_COUNTS = ("event_count", "node_result_count")
RUN_SUMMARY_FIELDS = (*RUN_HEADER, *RUN_COUNTS)
EVENT_FIELDS = ("event_type", "node_id", "timestamp", "payload_json")
AUDIT_IDENTITY = ("workflow_id", "workflow_version", "run_id", "timestamp")
AUDIT_INDEX = ("event_type", *AUDIT_IDENTITY)
AUDIT_SEALS = ("prev_digest", "digest")
AUDIT_FIELDS = (*AUDIT_INDEX, "payload_json", *AUDIT_SEALS)
AUDIT_SEAL_TYPE = "text not null default ''"
SCHEDULE_FIELDS = ("workflow_id", "workflow_version", "status", "enabled", "starts_at", "next_run_at",
                   "interval_seconds", "missed_run_policy", "last_activity_at", "last_scheduled_for",
                   "last_run_id", "last_trigger_id")


def _required_columns(fields, *, integers=()):
    """Declare each positional projection in the same order used by its readers and writers."""
    return ",\n    ".join(f"{field} {'integer' if field in integers else 'text'} not null" for field in fields)


WORKFLOWS = f"""
CREATE TABLE IF NOT EXISTS workflow_versions (
    record_key text primary key,
    {_required_columns((*REGISTRY_FIELDS, "record_json"))}
);
create table if not exists workflow_topology_counts (
    record_key text primary key references workflow_versions(record_key) on delete cascade,
    node_count integer not null check(node_count>=0),
    edge_count integer not null check(edge_count>=0)
);
"""

RUNS = f"""
CREATE TABLE IF NOT EXISTS runs (
    run_id text primary key,
    {_required_columns((*RUN_HEADER[1:], "state_json", "updated_at"))}
);
CREATE TABLE IF NOT EXISTS run_timers (
    run_id text primary key references runs(run_id) on delete cascade,
    sequence integer not null, due_at {{real}} not null, identity_json text not null);
CREATE INDEX IF NOT EXISTS run_timers_due on run_timers(due_at,run_id);
CREATE TABLE IF NOT EXISTS run_projection_revisions (projection text primary key);
CREATE INDEX IF NOT EXISTS runs_updated_run_id on runs(updated_at desc, run_id desc);
CREATE INDEX IF NOT EXISTS runs_status_run_id on runs(status, run_id);
CREATE TABLE IF NOT EXISTS trigger_run_bindings (
    request_fingerprint text primary key not null,
    run_id text not null unique,
    workflow_id text not null,
    workflow_version text not null,
    foreign key (run_id) references runs(run_id) on delete cascade
);
CREATE TABLE IF NOT EXISTS run_cancellations (
    run_id text primary key,
    requested_at text not null,
    status text not null check(status in ('requested', 'applied')),
    applied_at text not null,
    foreign key (run_id) references runs(run_id) on delete cascade
);
CREATE TABLE IF NOT EXISTS run_executions (
    run_id text primary key,
    owner_id text not null,
    execution_id text not null,
    status text not null check(status in ('active', 'released', 'interrupted')),
    claimed_at text not null,
    updated_at text not null,
    foreign key (run_id) references runs(run_id) on delete cascade
);
CREATE TABLE IF NOT EXISTS run_events (
    run_id text not null,
    sequence integer not null,
    {_required_columns(EVENT_FIELDS)},
    primary key (run_id, sequence),
    foreign key (run_id) references runs(run_id) on delete cascade
);
CREATE INDEX IF NOT EXISTS run_interruption_marker on run_events(run_id, sequence) where event_type='run_interrupted';
CREATE TABLE IF NOT EXISTS run_summaries (
    run_id text primary key,
    {_required_columns((*RUN_SUMMARY_FIELDS[1:], "updated_at"), integers=RUN_COUNTS)},
    detail_projection_json text not null default '',
    snapshot_errors_json text not null default '',
    foreign key (run_id) references runs(run_id) on delete cascade
);
"""

CHECKPOINTS = """
CREATE TABLE IF NOT EXISTS run_workflow_documents (
    digest text primary key, document text not null);
CREATE TABLE IF NOT EXISTS run_checkpoint_workflows (
    run_id text primary key references runs(run_id) on delete cascade,
    digest text not null references run_workflow_documents(digest),
    record_key text references workflow_versions(record_key) on delete set null);
CREATE INDEX IF NOT EXISTS checkpoint_workflow_digest on run_checkpoint_workflows(digest);
CREATE TABLE IF NOT EXISTS run_checkpoint_changes (
    run_id text not null references runs(run_id) on delete cascade,
    revision integer not null, event_sequence integer not null, event_bytes integer not null,
    kind text not null, workflow_digest text not null, changes_json text not null, updated_at text not null,
    primary key(run_id,revision));
"""

_SEAL_COLUMNS = ",\n    ".join(f"{field} {AUDIT_SEAL_TYPE}" for field in AUDIT_SEALS)

AUDIT = f"""
CREATE TABLE IF NOT EXISTS audit_events (
    sequence {{auto_sequence}},
    {_required_columns((*AUDIT_INDEX, "payload_json"))},
    {_SEAL_COLUMNS}
);
CREATE TABLE IF NOT EXISTS trigger_idempotency (
    workflow_id text not null,
    workflow_version text not null,
    idempotency_key text not null,
    request_fingerprint text not null,
    status text not null,
    response_json text not null,
    created_at text not null,
    updated_at text not null,
    primary key (workflow_id, workflow_version, idempotency_key)
);
CREATE INDEX IF NOT EXISTS audit_events_run_sequence_idx on audit_events(run_id, sequence);
CREATE INDEX IF NOT EXISTS audit_events_type_sequence_idx on audit_events(event_type, sequence);
"""

ALIASES = """
CREATE TABLE IF NOT EXISTS workflow_alias_index (
    workflow_id text not null,
    alias text not null,
    record_key text not null,
    primary key (workflow_id, alias, record_key),
    foreign key (record_key) references workflow_versions(record_key) on delete cascade
);
CREATE INDEX IF NOT EXISTS workflow_alias_index_by_record on workflow_alias_index(record_key);
"""

DEADLINES = """
CREATE TABLE IF NOT EXISTS run_deadline_index (
    run_id text primary key,
    deadline_us {wide_int},
    foreign key (run_id) references runs(run_id) on delete cascade
);
CREATE INDEX IF NOT EXISTS run_deadline_due on run_deadline_index(deadline_us, run_id) where deadline_us is not null;
CREATE INDEX IF NOT EXISTS run_deadline_timeout on run_deadline_index(run_id) where deadline_us is null;
"""

TIMEOUT_AUDITS = """
CREATE TABLE IF NOT EXISTS pending_timeout_audits (
    run_id text primary key references run_deadline_index(run_id) on delete cascade);
"""

SCHEDULES = f"""
CREATE TABLE IF NOT EXISTS recurring_schedules (
    schedule_id text primary key,
    definition_json text not null,
    updated_at text not null
);
CREATE TABLE IF NOT EXISTS schedule_changes (singleton integer primary key check(singleton = 1), revision integer not null);
CREATE TABLE IF NOT EXISTS schedule_calendars (schedule_id text primary key references recurring_schedules(schedule_id) on delete cascade, cron text not null, timezone text not null, jitter_seconds integer not null, concurrency_policy text not null);
CREATE TABLE IF NOT EXISTS recurring_schedule_update_receipts (
    sequence {{sequence}},
    operation_id text not null unique check(length(operation_id) = 40),
    schedule_id text not null check(length(schedule_id) between 1 and 128),
    previous_revision text not null check(length(previous_revision) = 41),
    revision text not null check(length(revision) = 41),
    changed integer not null check(changed in (0, 1)),
    committed_at text not null check(length(committed_at) = 25),
    check((previous_revision <> revision) = (changed = 1))
);
CREATE TABLE IF NOT EXISTS recurring_schedule_tombstones (
    schedule_id text primary key,
    deleted_at text not null
);
CREATE TABLE IF NOT EXISTS recurring_schedule_summaries (
    schedule_id text primary key,
    {_required_columns((*SCHEDULE_FIELDS, "updated_at"), integers=("enabled", "interval_seconds"))},
    foreign key (schedule_id) references recurring_schedules(schedule_id) on delete cascade
);
CREATE INDEX IF NOT EXISTS recurring_schedule_summaries_activity_idx
    on recurring_schedule_summaries (last_activity_at, schedule_id);
CREATE INDEX IF NOT EXISTS recurring_schedules_due_idx on recurring_schedule_summaries(enabled, next_run_at, schedule_id);
CREATE TABLE IF NOT EXISTS schedule_dispatches (
    dispatch_id text primary key,
    schedule_id text not null,
    scheduled_for text not null,
    status text not null,
    owner_id text not null,
    claim_expires_at {{real}} not null,
    record_json text not null,
    unique(schedule_id, scheduled_for)
);
CREATE TABLE IF NOT EXISTS dispatch_trigger_bindings (
    dispatch_id text primary key not null,
    workflow_id text not null,
    request_fingerprint text not null,
    foreign key (dispatch_id) references schedule_dispatches(dispatch_id) on delete cascade
);
CREATE TABLE IF NOT EXISTS schedule_jobs (
    dispatch_id text primary key references dispatch_trigger_bindings(dispatch_id) on delete cascade,
    concurrency_policy text not null check (concurrency_policy in ('allow','forbid','replace')),
    started integer not null default 0 check (started in (0,1))
);
CREATE TABLE IF NOT EXISTS schedule_dead_letter_acks (dispatch_id text primary key references schedule_dispatches(dispatch_id) on delete cascade, acknowledged_at text not null);
CREATE INDEX IF NOT EXISTS dispatch_status_idx on schedule_dispatches(status);
CREATE INDEX IF NOT EXISTS dispatch_recent_idx on schedule_dispatches(scheduled_for desc, dispatch_id desc);
CREATE INDEX IF NOT EXISTS dispatch_dead_letters_idx on schedule_dispatches (scheduled_for desc, dispatch_id desc) where status = 'failed';
CREATE INDEX IF NOT EXISTS dispatch_binding_fingerprint_idx on dispatch_trigger_bindings(request_fingerprint, workflow_id);
CREATE INDEX IF NOT EXISTS dispatch_schedule_status_idx on schedule_dispatches(schedule_id, status, scheduled_for);
CREATE TABLE IF NOT EXISTS scheduler_leases (
    lease_name text primary key,
    owner_id text not null,
    expires_at {{real}} not null
);
"""

SCHEDULE_REVISIONS = """
CREATE TABLE IF NOT EXISTS recurring_schedule_revisions (
    schedule_id text primary key not null,
    revision text not null check(length(revision) = 41),
    foreign key (schedule_id) references recurring_schedules(schedule_id) on delete cascade
);
"""

RETENTION = """
CREATE TABLE IF NOT EXISTS audit_retention_links (
    sequence {wide_int} primary key, prev_digest text not null, digest text not null,
    receipt {wide_int} not null references audit_events(sequence));
CREATE INDEX IF NOT EXISTS retention_link_receipt ON audit_retention_links(receipt,sequence);
"""

NOTIFICATIONS = """
CREATE TABLE IF NOT EXISTS notification_cursors (
    sink text primary key, last_sequence {wide_int} not null, status text not null);
"""

JOBS = """
CREATE TABLE IF NOT EXISTS worker_jobs (
    {job_key}, run_id text not null, operation text not null, request_key text unique,
    fingerprint text not null, request_json text, status text not null, owner text,
    lease_until {real}, result_json text, error_json text);
CREATE INDEX IF NOT EXISTS worker_jobs_pending ON worker_jobs{job_pending};
CREATE INDEX IF NOT EXISTS worker_jobs_leases ON worker_jobs(lease_until) WHERE owner IS NOT NULL;
CREATE INDEX IF NOT EXISTS worker_jobs_run ON worker_jobs(run_id,operation);
"""

ALL = (WORKFLOWS, RUNS, CHECKPOINTS, AUDIT, ALIASES, DEADLINES, TIMEOUT_AUDITS,
       SCHEDULES, SCHEDULE_REVISIONS, RETENTION, NOTIFICATIONS, JOBS)

_SQLITE = {"real": "real", "wide_int": "integer", "sequence": "integer primary key",
           "job_key": "job_id text primary key", "job_pending": "(status)",
           "auto_sequence": "integer primary key autoincrement"}
_POSTGRES = {"real": "double precision", "wide_int": "bigint",
             "job_key": "sequence bigint generated always as identity primary key, job_id text unique not null",
             "job_pending": "(sequence) where status='queued'",
             "sequence": "bigint generated by default as identity primary key",
             "auto_sequence": "bigint generated by default as identity primary key"}


def postgres_ddl():
    return "\n".join(ALL).format_map(_POSTGRES)


def install(db, group):
    # executescript would commit the caller's migration before its backfill.
    types = getattr(db, "ddl_types", _SQLITE)
    for statement in group.format_map(types).strip().removesuffix(";").split(";"):
        db.execute(statement.strip())


def has_table(db, name):
    return db.execute("select 1 from sqlite_schema where type='table' and name=?", (name,)).fetchone() is not None


def _catalog_prefix(catalog):
    if not catalog.isascii() or not catalog.isidentifier():
        raise ValueError("invalid catalog name")
    return catalog + "."


def table_names(db, *, catalog="main"):
    return tuple(name for (name,) in db.execute(
        f"select name from {_catalog_prefix(catalog)}sqlite_schema where type='table' order by rowid"))


def column_names(db, name, *, catalog=None):
    """Return physical column order, including for historical schemas."""
    if not name.isascii() or not name.isidentifier():
        raise ValueError("invalid table name")
    prefix = _catalog_prefix(catalog) if catalog is not None else ""
    return tuple(row[1] for row in db.execute(f'pragma {prefix}table_info("{name}")'))


def column_projection(trusted, supplied):
    """Build a named SQL projection after admitting a complete, possibly reordered schema."""
    if (not isinstance(supplied, (list, tuple)) or len(supplied) != len(trusted)
            or not all(isinstance(name, str) for name in supplied) or set(supplied) != set(trusted)):
        raise ValueError("unrecognized database column layout")
    return ",".join(f'"{name}"' for name in supplied)


@lru_cache(maxsize=1)
def reference_columns():
    """Let SQLite describe the exact schema installed by this release."""
    with closing(sqlite3.connect(":memory:")) as db:
        for group in ALL:
            install(db, group)
        return {name: frozenset(column_names(db, name)) for name in table_names(db)}


def projection_upsert(table, key, fields, *, values=None, updates=None):
    """Compile a named row projection for both SQL engines from trusted schema fields."""
    fields = (key, *fields)
    values = values or {}
    updates = updates or {}
    placeholders = ", ".join(values.get(field, "?") for field in fields)
    assignments = ", ".join(f"{field} = {updates.get(field, 'excluded.' + field)}" for field in fields[1:])
    return (f"insert into {table} ({', '.join(fields)}) values ({placeholders}) "
            f"on conflict({key}) do update set {assignments}")
