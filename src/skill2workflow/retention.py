"""Copy-on-write retention for sensitive self-hosted SQLite runtime state."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from .security.safe_io import new_output_path
from . import _retention_links
from .persistence import schema
from ._json_values import canonical_json_checksum
from ._directory_publish import publish_directory
from ._sqlite_access import SQLiteRuntimeConnections, sqlite_connection, sqlite_mode_guard
from .backup import (
    create_state_backup,
    inspect_state_backup_readiness,
    restore_state_backup,
    verify_state_backup,
)
from .state_layout import CURRENT_STATE_LAYOUT_VERSION, UNIFIED_DATABASE, VERSIONED_LAYOUTS, inspect_state_layout, runtime_database
from .storage import _append_audit_connection, _audit_digest, _decode_audit_event, rebuild_audit_integrity, verify_audit_integrity


LEGACY_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.1.0"
CANCELLATION_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.2.0"
RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-retention-policy-0.3.0"
RETENTION_EVIDENCE_SCHEMA_VERSION = "skill2workflow-state-retention-0.3.0"
RETENTION_READINESS_SCHEMA_VERSION = "skill2workflow-retention-readiness-0.1.0"
LEGACY_TERMINAL_RUN_STATUSES = ("completed", "failed")
CANCELLATION_TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled", "interrupted")
TERMINAL_DISPATCH_STATUSES = ("completed", "failed", "skipped", "uncertain")
_POLICY_KEYS = {"schema_version", "retention"}
_RETENTION_KEYS = {
    "delete_before",
    "terminal_run_statuses",
    "terminal_dispatch_statuses",
}


def normalize_retention_policy(policy: object) -> Dict[str, object]:
    """Validate and canonicalize the deliberately narrow retention policy."""

    if not isinstance(policy, dict) or set(policy) != _POLICY_KEYS:
        raise ValueError("retention policy must contain only schema_version and retention")
    schema_version = policy.get("schema_version")
    if schema_version not in {
        LEGACY_RETENTION_POLICY_SCHEMA_VERSION,
        CANCELLATION_RETENTION_POLICY_SCHEMA_VERSION,
        RETENTION_POLICY_SCHEMA_VERSION,
    }:
        raise ValueError(
            "retention policy schema_version must be a supported version"
        )
    retention = policy.get("retention")
    if not isinstance(retention, dict) or set(retention) != _RETENTION_KEYS:
        raise ValueError("retention policy retention section has an invalid shape")
    cutoff = _normalize_cutoff(retention.get("delete_before"))
    if schema_version == LEGACY_RETENTION_POLICY_SCHEMA_VERSION:
        run_statuses = LEGACY_TERMINAL_RUN_STATUSES
    elif schema_version == CANCELLATION_RETENTION_POLICY_SCHEMA_VERSION:
        run_statuses = CANCELLATION_TERMINAL_RUN_STATUSES
    else:
        run_statuses = TERMINAL_RUN_STATUSES
    if retention.get("terminal_run_statuses") != list(run_statuses):
        raise ValueError(
            "retention terminal_run_statuses do not match the policy version"
        )
    if retention.get("terminal_dispatch_statuses") != list(
        TERMINAL_DISPATCH_STATUSES
    ):
        raise ValueError(
            "retention terminal_dispatch_statuses must be completed, failed, skipped, and uncertain"
        )
    return {
        "schema_version": schema_version,
        "retention": {
            "delete_before": cutoff,
            "terminal_run_statuses": list(run_statuses),
            "terminal_dispatch_statuses": list(TERMINAL_DISPATCH_STATUSES),
        },
    }


def inspect_state_retention(
    state_dir: Path,
    policy: object,
    now_epoch: float = None,
) -> Dict[str, object]:
    """Return a read-only aggregate deletion plan for stopped current state."""

    source = _existing_directory(state_dir, "state directory")
    normalized = normalize_retention_policy(policy)
    if inspect_state_layout(source) not in VERSIONED_LAYOUTS:
        raise ValueError("state retention requires the current SQLite state layout")
    inspect_state_backup_readiness(source, now_epoch=now_epoch, require_stopped=True)
    active, eligible, preserved = _copy_retention_counts(source, normalized["retention"], now_epoch)
    if active:
        raise ValueError("state backup requires the service to be stopped; active scheduler lease found")
    return {
        "schema_version": RETENTION_EVIDENCE_SCHEMA_VERSION, "status": "ready",
        "strategy": "copy_on_write", "source_preserved": True, "policy_sha256": canonical_json_checksum(normalized),
        "delete_before": normalized["retention"]["delete_before"],
        **{"eligible_" + key: value for key, value in eligible.items()},
        **{"preserved_" + key: value for key, value in preserved.items()},
    }


_ELIGIBLE = ("terminal_runs", "run_events", "run_cancellations", "run_executions", "run_audit_events", "terminal_dispatches")
_PRESERVED = ("nonterminal_runs", "claimed_dispatches")


def build_state_retention_readiness_report(state_dir: Path, policy: object, now_epoch: float = None) -> Dict[str, object]:
    """Return aggregate counts when the backend can establish the required snapshot."""
    normalized = normalize_retention_policy(policy)
    settings = normalized["retention"]
    postgres = getattr(state_dir, "name", None) == "postgres" and hasattr(state_dir, "connection")
    if postgres:
        layout = state_dir.layout_version
        with state_dir.connection() as db:
            db.execute("begin")
            active = bool(db.execute("select 1 from scheduler_leases where expires_at>extract(epoch from now()) limit 1").fetchone())
            eligible, preserved = _retention_counts(db, settings, live=True, timestamp="retention_timestamp")
    else:
        source = _existing_directory(state_dir, "state directory")
        readiness = inspect_state_backup_readiness(source, now_epoch=now_epoch, require_stopped=False)
        layout = readiness["state_layout_version"]
        if layout not in VERSIONED_LAYOUTS:
            raise ValueError("state retention requires the current SQLite state layout")
        active = readiness["active_scheduler_lease"]
        if active:
            eligible, preserved = dict.fromkeys(_ELIGIBLE), dict.fromkeys(_PRESERVED)
        else:
            active, eligible, preserved = _copy_retention_counts(source, settings, now_epoch)
    blocked = active and not postgres
    return {
        "schema_version": RETENTION_READINESS_SCHEMA_VERSION, "status": "blocked" if blocked else "ready",
        "storage": "postgres" if postgres else "sqlite", "state_layout_version": layout,
        "active_scheduler_lease": active, "plan_available": not blocked,
        "policy_sha256": canonical_json_checksum(normalized), "delete_before": settings["delete_before"],
        "eligible": eligible, "preserved": preserved, "blocking_reasons": ["active_scheduler_lease"] if blocked else [],
    }


def _eligible_runs_predicate(status_marks, timestamp):
    return f"""r.status in ({status_marks}) and {timestamp}(r.updated_at)<{timestamp}(?)
       and not exists(select 1 from run_executions e where e.run_id=r.run_id and e.status='active')
       and not exists(select 1 from trigger_run_bindings b join trigger_idempotency t
           on t.request_fingerprint=b.request_fingerprint and t.workflow_id=b.workflow_id
          and t.workflow_version=b.workflow_version where b.run_id=r.run_id and t.status!='completed')"""


def _retention_counts(db, settings, *, live, timestamp, audit="", schedule="", missing=()):
    runs, dispatches = settings["terminal_run_statuses"], settings["terminal_dispatch_statuses"]
    cutoff = settings["delete_before"]
    run_marks = ",".join("?" for _ in runs)
    dispatch_marks = ",".join("?" for _ in dispatches)
    predicate = (_eligible_runs_predicate(run_marks, timestamp) if live
                 else f"r.status in ({run_marks}) and {timestamp}(r.updated_at)<{timestamp}(?)")
    ledgers = ("run_events", "run_cancellations", "run_executions", audit + "audit_events")
    ledger_counts = ["0" if table in missing else f"(select count(*) from {table} join eligible using(run_id))"
                     for table in ledgers]
    row = db.execute(f"""
        with eligible as (select r.run_id from runs r where {predicate})
        select (select count(*) from eligible), {", ".join(ledger_counts)},
               (select count(*) from {schedule}schedule_dispatches where status in ({dispatch_marks})
                  and {timestamp}(scheduled_for)<{timestamp}(?)),
               (select count(*) from runs where status not in ({run_marks})),
               (select count(*) from {schedule}schedule_dispatches where status='claimed')
    """, (*runs, cutoff, *dispatches, cutoff, *runs)).fetchone()
    return dict(zip(_ELIGIBLE, row[:6], strict=True)), dict(zip(_PRESERVED, row[6:], strict=True))


def _copy_retention_counts(source, settings, now_epoch):
    """Use one read-only snapshot, attaching split-layout ledgers in runtime lock order."""
    runs, control, scheduler = (runtime_database(source, name) for name in
                                ("runs.sqlite3", "control.sqlite3", "scheduler.sqlite3"))
    with ExitStack() as stack:
        for path in dict.fromkeys((runs, control, scheduler)):
            stack.enter_context(sqlite_mode_guard(path, read_only=True))
        db = stack.enter_context(sqlite_connection(runs, mode="ro"))
        prefixes = []
        for path, catalog in ((control, "control_state"), (scheduler, "schedule_state")):
            if path != runs:
                db.execute(f"attach database ? as {catalog}", (path.resolve().as_uri() + "?mode=ro",))
            prefixes.append(catalog + "." if path != runs else "")
        audit, schedule = prefixes
        db.execute("begin")
        now = time.time() if now_epoch is None else float(now_epoch)
        if db.execute(f"select 1 from {schedule}scheduler_leases where expires_at>? limit 1", (now,)).fetchone():
            return True, dict.fromkeys(_ELIGIBLE), dict.fromkeys(_PRESERVED)
        tables = set(schema.table_names(db))
        # Copies with existing hash-only receipts use the protected live deletion predicate.
        linked = runs == control and "audit_retention_links" in tables
        missing = {"run_cancellations", "run_executions"} - tables
        eligible, preserved = _retention_counts(db, settings, live=linked, timestamp="julianday",
                                               audit=audit, schedule=schedule, missing=missing)
        return False, eligible, preserved


def apply_state_retention(
    state_dir: Path,
    output_dir: Path,
    policy: object,
    now_epoch: float = None,
) -> Dict[str, object]:
    """Atomically publish a verified retained copy while preserving the source."""

    source = _existing_directory(state_dir, "state directory")
    normalized = normalize_retention_policy(policy)
    inspect_state_retention(source, normalized, now_epoch=now_epoch)
    output = new_output_path(output_dir, "retention output directory")
    if _is_within(output, source):
        raise ValueError("retention output directory must be outside the source state")

    output.parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.retention-", dir=str(output.parent))
    )
    staging_root.chmod(0o700)
    source_backup = staging_root / "source-backup"
    retained = staging_root / "retained-state"
    verification_backup = staging_root / "verification-backup"
    published = False
    counts = None
    snapshot_plan = None
    try:
        create_state_backup(source, source_backup, now_epoch=now_epoch)
        verify_state_backup(source_backup)
        restore_state_backup(source_backup, retained)
        snapshot_plan = inspect_state_retention(
            retained,
            normalized,
            now_epoch=now_epoch,
        )
        counts = _purge_retained_copy(
            retained,
            str(normalized["retention"]["delete_before"]),
            tuple(normalized["retention"]["terminal_run_statuses"]),
            tuple(normalized["retention"]["terminal_dispatch_statuses"]),
        )
        expected = {
            "deleted_terminal_runs": snapshot_plan["eligible_terminal_runs"],
            "deleted_run_events": snapshot_plan["eligible_run_events"],
            "deleted_run_cancellations": snapshot_plan[
                "eligible_run_cancellations"
            ],
            "deleted_run_executions": snapshot_plan[
                "eligible_run_executions"
            ],
            "deleted_run_audit_events": snapshot_plan["eligible_run_audit_events"],
            "deleted_terminal_dispatches": snapshot_plan[
                "eligible_terminal_dispatches"
            ],
        }
        if counts != expected:
            raise ValueError("retention result did not match the verified deletion plan")
        inspect_state_backup_readiness(retained, require_stopped=True)
        create_state_backup(retained, verification_backup)
        verify_state_backup(verification_backup)
        shutil.rmtree(source_backup)
        shutil.rmtree(verification_backup)
        publish_directory(retained, output, "retention output directory")
        published = True
    finally:
        if staging_root.exists():
            try:
                shutil.rmtree(staging_root)
            except OSError:
                # The requested output rename is the commit point. Cleanup failure
                # must not turn a published copy into an ambiguous result, and an
                # earlier operation error remains the authoritative failure.
                pass

    if not published or counts is None or snapshot_plan is None:
        raise ValueError("state retention did not publish an output directory")
    return {
        "schema_version": RETENTION_EVIDENCE_SCHEMA_VERSION,
        "status": "retained_copy_created",
        "strategy": "copy_on_write",
        "source_preserved": True,
        "policy_sha256": snapshot_plan["policy_sha256"],
        "delete_before": snapshot_plan["delete_before"],
        **counts,
        "preserved_nonterminal_runs": snapshot_plan["preserved_nonterminal_runs"],
        "preserved_claimed_dispatches": snapshot_plan[
            "preserved_claimed_dispatches"
        ],
    }


def apply_online_retention(state_dir: Path, policy: object) -> Dict[str, object]:
    """Commit batches of up to 500 terminal runs/dispatches on the live unified store."""
    source = _existing_directory(state_dir, "state directory")
    if inspect_state_layout(source) != CURRENT_STATE_LAYOUT_VERSION:
        raise ValueError("online retention requires the unified SQLite state layout")
    database = source / UNIFIED_DATABASE
    if database.is_symlink() or not database.is_file():
        raise ValueError("online retention requires an existing SQLite database")
    if verify_audit_integrity(database)["status"] != "valid":
        raise ValueError("online retention requires a valid audit hash chain")
    return _online_report(database, policy)


def apply_configured_online_retention(config_path: Path, policy: object):
    from .service import load_service_config
    config = load_service_config(config_path)
    if config.storage != "postgres":
        return apply_online_retention(config.state_dir, policy)
    from .persistence.postgres import PostgresBackend, inspect_workspace, STATE_LAYOUT_VERSION
    if inspect_workspace(config) != STATE_LAYOUT_VERSION:
        raise ValueError("online retention requires an initialized PostgreSQL workspace")
    with closing(PostgresBackend.from_config(config)) as backend:
        if backend.control_store(config.state_dir).verify_audit_integrity()["status"] != "valid":
            raise ValueError("online retention requires a valid audit hash chain")
        return _online_report(backend, policy)


def _online_report(database, policy):
    normalized = normalize_retention_policy(policy)
    settings = normalized["retention"]
    policy_digest = canonical_json_checksum(normalized)
    counts = _purge_live(database, settings["delete_before"], tuple(settings["terminal_run_statuses"]),
                         tuple(settings["terminal_dispatch_statuses"]), policy_digest)
    return {"schema_version": "skill2workflow-online-retention-0.1.0", "status": "retention_applied",
            "strategy": "online_batches", "policy_sha256": policy_digest,
            "delete_before": settings["delete_before"], **counts}


def _purge_live(database, cutoff, run_statuses, dispatch_statuses, policy_digest):
    postgres = getattr(database, "name", None) == "postgres"
    pool = database if postgres else SQLiteRuntimeConnections(database)
    ordinal = "retention_sequence" if postgres else "rowid"
    timestamp = "retention_timestamp" if postgres else "julianday"
    counts = dict.fromkeys(("deleted_terminal_runs", "deleted_run_events", "deleted_run_cancellations",
                            "deleted_run_executions", "deleted_run_audit_events", "deleted_terminal_dispatches"), 0)
    run_marks = ",".join("?" for _ in run_statuses)
    dispatch_marks = ",".join("?" for _ in dispatch_statuses)
    with pool.connection() as db:
        upper_run, upper_dispatch = db.execute(f"""select coalesce((select max({ordinal}) from runs),0),
                                                  coalesce((select max({ordinal}) from schedule_dispatches),0)""").fetchone()
    while True:
        with pool.connection() as db:
            if not postgres:
                db.execute("pragma secure_delete=on")
            db.execute("begin immediate")
            run_ids = [r[0] for r in db.execute(f"""select r.run_id from runs r where r.{ordinal}<=?
                       and {_eligible_runs_predicate(run_marks, timestamp)}
                       order by r.run_id limit 500""", (upper_run, *run_statuses, cutoff))]
            if run_ids:
                marks = ",".join("?" for _ in run_ids)
                counts["deleted_run_audit_events"] += _prune_run_audit(db, marks, run_ids, policy_digest)
                for table, key in (("run_events", "deleted_run_events"), ("run_cancellations", "deleted_run_cancellations"),
                                   ("run_executions", "deleted_run_executions")):
                    counts[key] += db.execute(f"delete from {table} where run_id in ({marks})", run_ids).rowcount
                counts["deleted_terminal_runs"] += db.execute(
                    f"delete from runs where run_id in ({marks})", run_ids).rowcount
            deleted = db.execute(f"""delete from schedule_dispatches where dispatch_id in (
                                 select dispatch_id from schedule_dispatches where {ordinal}<=? and status in ({dispatch_marks})
                                 and {timestamp}(scheduled_for)<{timestamp}(?) order by dispatch_id limit 500)""",
                                 (upper_dispatch, *dispatch_statuses, cutoff)).rowcount
            counts["deleted_terminal_dispatches"] += deleted
            if not run_ids and not deleted:
                break
    return counts


def _prune_run_audit(db, marks, run_ids, policy_digest):
    from .storage import _utc_now
    selection = f"from audit_events where run_id in ({marks})"
    def verified_links():
        for seq, previous, digest, payload in db.execute(
                "select sequence,prev_digest,digest,payload_json " + selection + " order by sequence", run_ids):
            if _audit_digest(seq, previous, _decode_audit_event(payload)) != digest:
                raise ValueError("online retention found an invalid audit digest")
            yield seq, previous, digest
    count, digest = _retention_links.commitment(verified_links())
    if not count:
        return 0
    _retention_links.initialize(db)
    receipt, _ = _append_audit_connection(db, {"type": _retention_links.TYPE, "timestamp": _utc_now(),
                                               "count": count, "links_sha256": digest, "policy_sha256": policy_digest})
    db.execute("insert into audit_retention_links select sequence,prev_digest,digest,? " + selection,
               (receipt, *run_ids))
    return db.execute("delete " + selection, run_ids).rowcount


def _purge_retained_copy(
    state_dir: Path,
    cutoff: str,
    run_statuses,
    dispatch_statuses,
) -> Dict[str, int]:
    run_database = runtime_database(state_dir, "runs.sqlite3")
    control_database = runtime_database(state_dir, "control.sqlite3")
    scheduler_database = runtime_database(state_dir, "scheduler.sqlite3")
    if run_database == control_database:
        with sqlite_connection(control_database, mode="ro") as db:
            linked = _retention_links.exists(db)
        if linked:
            counts = _purge_live(run_database, cutoff, run_statuses, dispatch_statuses,
                                 canonical_json_checksum({"retention": {"delete_before": cutoff,
                                     "terminal_run_statuses": list(run_statuses),
                                     "terminal_dispatch_statuses": list(dispatch_statuses)}}))
            with sqlite_connection(run_database, mode="rw") as db:
                db.execute("vacuum")
            return counts
    # ATTACH inherits URI handling from the parent connection. Request it
    # explicitly rather than relying on SQLite's build-time USE_URI default.
    with closing(sqlite3.connect(control_database, uri=True)) as connection:
        connection.execute("pragma secure_delete = on")
        run_catalog = "main"
        if control_database != run_database:
            connection.execute("attach database ? as run_state", (run_database.resolve().as_uri() + "?mode=ro",))
            run_catalog = "run_state"
        placeholders = ",".join("?" for _ in run_statuses)
        cursor = connection.execute(
            f"""
            delete from audit_events
            where exists (
                select 1 from {run_catalog}.runs
                where {run_catalog}.runs.run_id = audit_events.run_id
                  and {run_catalog}.runs.status in ({placeholders})
                  and julianday({run_catalog}.runs.updated_at) < julianday(?)
            )
            """,
            (*run_statuses, cutoff),
        )
        deleted_audit = int(cursor.rowcount)
        connection.commit()
        if run_catalog != "main":
            connection.execute("detach database run_state")
    rebuild_audit_integrity(control_database)
    with closing(sqlite3.connect(control_database)) as connection:
        connection.execute("pragma secure_delete = on")
        connection.execute("vacuum")
    with closing(sqlite3.connect(run_database)) as connection:
        connection.execute("pragma foreign_keys = on")
        connection.execute("pragma secure_delete = on")
        marks = ",".join("?" for _ in run_statuses)
        select_runs = f"select run_id from runs where status in ({marks}) and julianday(updated_at)<julianday(?)"
        params = (*run_statuses, cutoff)
        tables = schema.table_names(connection)
        deleted = {}
        for table in ("run_cancellations", "run_executions", "run_summaries", "run_deadline_index",
                      "trigger_run_bindings", "run_events"):
            if table in tables:
                deleted[table] = connection.execute(f"delete from {table} where run_id in ({select_runs})", params).rowcount
        deleted_runs = connection.execute(f"delete from runs where run_id in ({select_runs})", params).rowcount
        connection.commit()
        connection.execute("vacuum")
    with closing(sqlite3.connect(scheduler_database)) as connection:
        connection.execute("pragma foreign_keys = on")
        connection.execute("pragma secure_delete = on")
        marks = ",".join("?" for _ in dispatch_statuses)
        select_dispatches = (f"select dispatch_id from schedule_dispatches where status in ({marks}) "
                             "and julianday(scheduled_for)<julianday(?)")
        params = (*dispatch_statuses, cutoff)
        if schema.has_table(connection, "dispatch_trigger_bindings"):
            connection.execute(f"delete from dispatch_trigger_bindings where dispatch_id in ({select_dispatches})", params)
        deleted_dispatches = connection.execute(f"delete from schedule_dispatches where dispatch_id in ({select_dispatches})",
                                                params).rowcount
        connection.commit()
        connection.execute("vacuum")
    return {
        "deleted_terminal_runs": deleted_runs, "deleted_run_events": deleted["run_events"],
        "deleted_run_cancellations": deleted.get("run_cancellations", 0),
        "deleted_run_executions": deleted.get("run_executions", 0),
        "deleted_run_audit_events": deleted_audit, "deleted_terminal_dispatches": deleted_dispatches,
    }


def _normalize_cutoff(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("retention delete_before must be an aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(
            "retention delete_before must be an aware ISO-8601 timestamp"
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("retention delete_before must be an aware ISO-8601 timestamp")
    return parsed.astimezone(timezone.utc).isoformat()


def _existing_directory(path: Path, label: str) -> Path:
    value = Path(path).expanduser()
    if value.is_symlink() or not value.exists() or not value.is_dir():
        raise ValueError(f"{label} must be an existing non-symlink directory")
    return value.resolve()


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False
