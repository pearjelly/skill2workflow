"""Verified offline backup and restore for the self-hosted SQLite state boundary."""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import sqlite3
import stat
import time
from collections import OrderedDict
from contextlib import ExitStack, closing, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Callable, Dict, Optional, Tuple

from .domain.retention import (BACKUP_POLICY, MAX_BACKUP_LIST_ITEMS, normalize, utc_timestamp,
                               BACKUP_RETENTION_POLICY_SCHEMA_VERSION as BACKUP_RETENTION_POLICY_SCHEMA_VERSION)
from .domain.backup import (
    BACKUP_SCHEMA_VERSION, BACKUP_LIST_SCHEMA_VERSION, BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
    WORKSPACE_BACKUP_SCHEMA_VERSION, WORKSPACE_MEMBER_KINDS, BackupManifest, WorkspaceBackupManifest,
    LocalBackupInventory, LocalBackupPlan, workflow_artifact_path,
)
from .domain.inventory import BackupInventory, BackupPage
from .domain.operations import BackupPlanCounts, BackupRetentionPlan
from .persistence.windows import read_snapshot, validate_limit
from .persistence import schema, snapshot_shapes
from .security.safe_io import (existing_directory, file_identity, new_output_path, open_directory_fd, path_has_symlink_component,
                               read_stable_regular_file, regular_file_info, require_private_directory, stable_descriptor)
from ._directory_publish import publish_directory, staged_directory
from ._cursors import decode_cursor, encode_cursor
from ._json_values import canonical_json_checksum, is_sha256, unique_json_object
from ._sqlite_access import sqlite_connection
from .artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES as MAX_WORKFLOW_ARTIFACT_BYTES, read_workflow_artifact_bytes
from .state_layout import (
    CURRENT_STATE_LAYOUT_VERSION,
    LEGACY_STATE_LAYOUT_VERSION,
    STATE_LAYOUT_MARKER,
    inspect_state_layout,
    database_names,
    read_state_layout_marker_bytes,
    UNIFIED_DATABASE,
    VERSIONED_LAYOUTS,
)
from .storage import _verify_audit_integrity_connection


BACKUP_READINESS_SCHEMA_VERSION = "skill2workflow-backup-readiness-0.1.0"
REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-retention-plan-0.1.0"
)
REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-inventory-0.1.0"
)
REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-inventory-page-0.1.0"
)
MAX_BACKUP_MANIFEST_BYTES = 16 * 1024 * 1024
_BACKUP_CHUNK_BYTES = 1024 * 1024
_BACKUP_DIR_FD = (
    os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)
_BACKUP_SCAN_FD = _BACKUP_DIR_FD and os.scandir in os.supports_fd
MAX_REMOTE_BACKUP_INVENTORY_ITEMS = 100
MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS = 100
STATE_LAYOUT_VERSION = CURRENT_STATE_LAYOUT_VERSION
_DATABASES = ("control.sqlite3", "runs.sqlite3", "scheduler.sqlite3")
# Historical split files need only the original tables. Validate newer
# projections against the runtime schema whenever the file contains them.
_BACKUP_TABLES = {
    "control.sqlite3": (
        {"workflow_versions", "audit_events"},
        {"workflow_alias_index", "workflow_topology_counts", "trigger_idempotency"},
    ),
    "runs.sqlite3": (
        {"runs", "run_events"},
        {"trigger_run_bindings", "run_deadline_index", "run_cancellations", "run_executions", "run_summaries",
         "run_workflow_documents", "run_checkpoint_workflows", "run_checkpoint_changes", "worker_jobs", "run_timers",
         "run_projection_revisions"},
    ),
    "scheduler.sqlite3": (
        {"recurring_schedules", "schedule_dispatches", "scheduler_leases"},
        {"dispatch_trigger_bindings", "recurring_schedule_revisions", "recurring_schedule_update_receipts",
         "recurring_schedule_summaries", "schedule_jobs"},
    ),
}


def _backup_source(state_dir):
    source = existing_directory(state_dir, "state directory")
    layout = inspect_state_layout(source)
    if layout not in VERSIONED_LAYOUTS and layout != LEGACY_STATE_LAYOUT_VERSION:
        raise ValueError("state backup requires initialized SQLite state")
    files = _require_database_files(source, allow_missing_scheduler=layout == LEGACY_STATE_LAYOUT_VERSION, layout=layout)
    return source, layout, files


def _active_backup_lease(scheduler, now_epoch, *, require_stopped):
    now = time.time() if now_epoch is None else float(now_epoch)
    active = scheduler.execute("select 1 from scheduler_leases where expires_at > ? limit 1", (now,)).fetchone()
    if active and require_stopped:
        raise ValueError("state backup requires the service to be stopped; active scheduler lease found")
    return bool(active)


@contextmanager
def _publish_backup_directory(destination, label, prefix):
    with staged_directory(destination, prefix + "-") as staging:
        yield staging
        publish_directory(staging, destination, label)


def inspect_state_backup_readiness(
    state_dir: Path,
    now_epoch: float = None,
    require_stopped: bool = True,
) -> Dict[str, object]:
    """Read and validate the complete offline state boundary without changing it."""

    source, layout, source_databases = _backup_source(state_dir)
    scheduler_synthesized = source_databases.get("scheduler.sqlite3", False) is None
    with _checked_state_databases(source, layout, source_databases) as (control, scheduler):
        active_lease = scheduler is not None and _active_backup_lease(scheduler, now_epoch, require_stopped=require_stopped)
        artifact_count = _verify_registered_workflows(source, control)
    return {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "status": "ready",
        "state_layout_version": layout,
        "database_count": len(source_databases),
        "workflow_artifact_count": artifact_count,
        "active_scheduler_lease": active_lease,
        "scheduler_database_synthesized": scheduler_synthesized,
    }


def build_state_backup_readiness_report(
    state_dir: Path,
    now_epoch: float = None,
) -> Dict[str, object]:
    """Return the fixed, value-free preflight projection for local and remote operators."""

    readiness = inspect_state_backup_readiness(
        state_dir,
        now_epoch=now_epoch,
        require_stopped=False,
    )
    active_lease = bool(readiness["active_scheduler_lease"])
    return {
        "schema_version": BACKUP_READINESS_SCHEMA_VERSION,
        "status": "blocked" if active_lease else "ready",
        "storage": "sqlite",
        "state_layout_version": readiness["state_layout_version"],
        "database_count": readiness["database_count"],
        "workflow_artifact_count": readiness["workflow_artifact_count"],
        "active_scheduler_lease": active_lease,
        "scheduler_database_synthesized": readiness["scheduler_database_synthesized"],
        "backup_allowed": not active_lease,
        "blocking_reasons": ["active_scheduler_lease"] if active_lease else [],
    }


def render_state_backup_readiness_text(report: Dict[str, object]) -> str:
    """Explain the trusted local report without rereading state or exporting values."""
    ready = report["backup_allowed"]
    lines = [
        "Backup preflight: " + ("READY" if ready else "BLOCKED"),
        f"Database boundary: {report['database_count']}",
        f"Workflow artifacts checked: {report['workflow_artifact_count']}",
    ]
    if ready:
        lines.extend([
            "No active scheduler lease was observed.",
            "Keep the service and other writers stopped. Run backup, then backup-verify.",
        ])
    else:
        lines.extend([
            "An active scheduler lease was observed.",
            "Confirm the service has exited and is not being restarted; then wait for the lease to expire and rerun this check.",
            "Do not delete or edit the lease. Keep the service and other writers stopped.",
        ])
    if report["scheduler_database_synthesized"]:
        lines.append("Legacy state has no scheduler database; a backup would synthesize an empty one.")
    if report["state_layout_version"] == LEGACY_STATE_LAYOUT_VERSION:
        lines.append("Upgrade a separate copy before starting the current service.")
    lines.append("This is a point-in-time preflight, not proof of process exit, a writer lock or a clean run audit.")
    lines.append("No backup was created. No lease was acquired or removed.")
    return "\n".join(lines) + "\n"


def create_state_backup(
    state_dir: Path,
    output_dir: Path,
    now_epoch: float = None,
    *, online: bool = False, include_workspace_files: bool = False,
) -> Dict[str, object]:
    """Create a verified SQLite snapshot, optionally including offline workspace files."""

    manifest = _create_state_backup(state_dir, output_dir, now_epoch, online=online,
                                    include_workspace_files=include_workspace_files)
    return _state_summary("created", manifest)


def _create_state_backup(state_dir, output_dir, now_epoch=None, *, online=False, capture_locked=None,
                         include_workspace_files=False, follow_schedule_links=True, retained_from=None):
    if online and include_workspace_files:
        raise ValueError("workspace file backup requires an offline SQLite workspace")
    source, source_layout, source_databases = _backup_source(state_dir)
    if online and source_layout != CURRENT_STATE_LAYOUT_VERSION:
        raise ValueError("online backup requires a unified SQLite state layout")
    output = new_output_path(output_dir, "backup output directory")
    if output.is_relative_to(source):
        raise ValueError("backup output directory must be outside the state directory")
    scheduler_synthesized = source_databases.get("scheduler.sqlite3", False) is None
    members = dict.fromkeys(source_databases, "sqlite")
    with _publish_backup_directory(output, "backup output directory", "tmp") as staging:
        with ExitStack() as stack:
            # A unified WAL snapshot covers all three domains atomically.
            # Legacy split backups still require a stopped, fenced source.
            guards = ({} if online else
                      _lock_databases(source, stack, source_databases))
            scheduler = guards.get(UNIFIED_DATABASE) or guards.get("scheduler.sqlite3")
            if scheduler is not None:
                _active_backup_lease(scheduler, now_epoch, require_stopped=True)
            for database in source_databases:
                destination = staging / database
                if database == "scheduler.sqlite3" and scheduler_synthesized:
                    _initialize_empty_scheduler_database(destination)
                else:
                    _backup_database(source / database, destination, source_databases[database])
                if database in ("scheduler.sqlite3", UNIFIED_DATABASE):
                    with closing(sqlite3.connect(destination)) as connection:
                        connection.execute("delete from scheduler_leases")
                        connection.commit()
                destination.chmod(0o600)
            # Read the immutable artifact inventory from the same database
            # snapshot that will be shipped, even if a publish races a backup.
            catalog = UNIFIED_DATABASE if source_layout == CURRENT_STATE_LAYOUT_VERSION else "control.sqlite3"
            try:
                with sqlite_connection(staging / catalog, mode="ro") as registry:
                    for relative, _ in _iter_workflow_artifact_records(registry):
                        _write_private_member(staging, relative, _workflow_artifact_bytes(source, relative))
                        members[relative] = "workflow_artifact"
            except sqlite3.Error:
                # Preserve the integrity diagnosis when the catalog cannot even be enumerated.
                _validate_database(staging / catalog, catalog)
                raise
            if source_layout in VERSIONED_LAYOUTS:
                _write_private_member(staging, STATE_LAYOUT_MARKER, read_state_layout_marker_bytes(source / STATE_LAYOUT_MARKER))
                members[STATE_LAYOUT_MARKER] = "state_layout"
            if include_workspace_files:
                from .persistence.json_exchange import copy_workspace_files
                members.update(copy_workspace_files(source, staging, preserve_bytes=True,
                                                    follow_schedule_links=follow_schedule_links))
            if capture_locked is not None:
                capture_locked()
            for database, identity in source_databases.items():
                _require_source_database_identity(source / database, identity)
            if inspect_state_layout(source) != source_layout:
                raise ValueError("source state layout changed during backup")

        unchanged = ({entry["path"]: entry for entry in retained_from["files"] if entry["kind"] != "sqlite"}
                     if retained_from is not None else {})
        if retained_from is not None and (
                {path: kind for path, kind in members.items() if kind != "sqlite"}
                != {path: entry["kind"] for path, entry in unchanged.items()}):
            raise ValueError("retention workspace files differ from the verified snapshot")
        entries = [unchanged.get(path) or _manifest_entry(staging, path, kind)
                   for path, kind in sorted(members.items())]
        manifest = {
            "schema_version": BACKUP_SCHEMA_VERSION,
            "state_layout_version": source_layout,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "storage": "sqlite",
            "database_count": len(source_databases),
            "workflow_artifact_count": sum(kind == "workflow_artifact" for kind in members.values()),
            "scheduler_leases_cleared": True,
            "scheduler_database_synthesized": scheduler_synthesized,
            "files": entries,
        }
        if include_workspace_files:
            manifest.update(schema_version=WORKSPACE_BACKUP_SCHEMA_VERSION,
                            local_schedule_count=sum(kind == "schedule" for kind in members.values()),
                            connector_inventory="connectors.json" in members)
        _write_backup_manifest(staging / "manifest.json", manifest)
        verified = _verify_backup_directory(staging)
        if retained_from is not None:
            _verify_backup_tree(source, _declared_members(retained_from))
    return verified


def verify_state_backup(backup_dir: Path) -> Dict[str, object]:
    """Verify the manifest, every checksum, SQLite integrity, and artifact references."""

    backup = existing_directory(backup_dir, "backup directory")
    return _state_summary("valid", _verify_backup_directory(backup))


def list_state_backups(
    parent_dir: Path,
    limit: int = 100,
    *,
    scan_limit: Optional[int] = None,
) -> Dict[str, object]:
    """Return a bounded, read-only inventory of direct child backup sets.

    ``scan_limit`` is an internal early-stop guard for callers that only need
    to know whether the inventory exceeds a fixed budget.  When present, the
    returned ``total`` is a lower bound once the guard trips; callers must use
    ``window.truncated`` rather than treating it as a complete count.
    """

    validate_limit(limit, MAX_BACKUP_LIST_ITEMS, "backup list limit")
    if scan_limit is not None and (isinstance(scan_limit, bool) or not isinstance(scan_limit, int) or scan_limit < 1):
        raise ValueError("backup scan limit must be a positive integer")
    return _inventory_report(parent_dir, limit, LocalBackupInventory, BACKUP_LIST_SCHEMA_VERSION, scan_limit=scan_limit)


def build_remote_backup_inventory(parent_dir: Path, max_items: int = MAX_REMOTE_BACKUP_INVENTORY_ITEMS) -> Dict[str, object]:
    """Return newest-first backup metadata without exporting operator-chosen names."""
    _remote_limit(max_items, MAX_REMOTE_BACKUP_INVENTORY_ITEMS, "remote backup inventory")
    return _inventory_report(parent_dir, max_items, BackupInventory, REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION)


def build_remote_backup_inventory_page(
    parent_dir: Path, max_items: int = MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS, cursor: str = "",
) -> Dict[str, object]:
    """Seek by a normalized ordering timestamp and a digest of the private backup name."""
    _remote_limit(max_items, MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS, "remote backup inventory page")
    return _inventory_report(parent_dir, max_items, BackupPage, REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION,
                             before=_decode_remote_backup_inventory_cursor(cursor))


def _remote_limit(limit, maximum, label):
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"{label} max_items must be an integer from 1 through {maximum}")


def _inventory_report(parent_dir, limit, model, version, *, scan_limit=None, before=None):
    paged = model is BackupPage
    total, selected = _select_backups(parent_dir, limit + int(paged), scan_limit=scan_limit, paged=paged, before=before)
    has_more = len(selected) > limit
    rows = selected[:limit]
    local = model is LocalBackupInventory
    backups = []
    ordered = reversed(rows) if local else rows
    for _, path, metadata, signature in ordered:
        item = _checked_backup_item(path, metadata, signature)
        if local:
            item["name"] = path.name
        backups.append(item)
    window = {"max_items": limit, "returned": len(rows)}
    if paged:
        next_cursor = _encode_remote_backup_inventory_cursor(rows[-1][0]) if has_more else ""
        window.update(total=total, has_more=has_more, next_cursor=next_cursor)
    else:
        window["truncated"] = len(rows) < total
    return model(schema_version=version, status="ok", total=total, backups=backups, window=window).model_dump()


def _select_backups(parent_dir, limit, *, scan_limit=None, paged=False, before=None):
    parent = existing_directory(parent_dir, "backup parent directory")
    require_private_directory(parent, "backup parent directory")
    total = 0

    def candidates():
        nonlocal total
        with os.scandir(parent) as entries:
            for entry in entries:
                path = Path(entry.path)
                if path.is_symlink() or not path.is_dir():
                    continue
                total += 1
                if scan_limit is not None and total > scan_limit:
                    return
                metadata, key, signature = _backup_inventory_metadata(path)
                if paged:
                    name_digest = hashlib.sha256(path.name.encode("utf-8")).hexdigest()
                    key = (key[0], key[1], name_digest)
                if before is None or key < before:
                    yield key, path, metadata, signature

    selected = heapq.nlargest(limit, candidates(), key=lambda item: (item[0], item[1].name))
    return total, selected


def _checked_backup_item(path, metadata, signature):
    if signature is not None:
        try:
            _verify_inventory_snapshot(path, signature)
            return {**metadata, "status": "valid"}
        except (OSError, ValueError, sqlite3.Error):
            pass
    return metadata


def _encode_remote_backup_inventory_cursor(
    value: Tuple[int, str, str]
) -> str:
    rank, sort_value, name_digest = value
    return encode_cursor({"rank": rank, "sort_value": sort_value, "name_digest": name_digest})


def _decode_remote_backup_inventory_cursor(cursor):
    if cursor == "":
        return None
    value = decode_cursor(cursor, keys={"rank", "sort_value", "name_digest"}, label="remote backup inventory")
    rank = value.get("rank")
    sort_value = value.get("sort_value")
    name_digest = value.get("name_digest")
    if (
        isinstance(rank, bool)
        or not isinstance(rank, int)
        or rank not in {0, 1}
        or not isinstance(sort_value, str)
        or not sort_value
        or len(sort_value) > 128
        or not is_sha256(name_digest)
    ):
        raise ValueError("remote backup inventory cursor is invalid")
    return rank, sort_value, name_digest


def normalize_backup_retention_policy(policy: object) -> Dict[str, object]:
    """Validate and canonicalize the deliberately narrow backup policy."""

    return normalize(policy, BACKUP_POLICY)


def build_backup_retention_plan(
    parent_dir: Path,
    policy: object,
    limit: int = MAX_BACKUP_LIST_ITEMS,
) -> Dict[str, object]:
    """Return a bounded, read-only plan for expiring old valid backups."""

    validate_limit(limit, MAX_BACKUP_LIST_ITEMS, "backup list limit")
    normalized = normalize_backup_retention_policy(policy)
    # Retention planning fails closed once the fixed inventory budget is
    # exceeded.  Stop enumerating after the first over-budget directory so a
    # remote request cannot spend unbounded time walking a hostile or simply
    # overgrown backup parent before returning the already-determined block.
    inventory = list_state_backups(parent_dir, limit=limit, scan_limit=limit)
    base = {
        "schema_version": BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
        "storage": "filesystem",
        "policy_sha256": canonical_json_checksum(normalized),
        **normalized["retention"],
        "inventory": inventory["window"],
        "candidates": [],
        "preserved": [],
    }
    if inventory["window"]["truncated"]:
        return LocalBackupPlan(
            **base, status="blocked", blocking_reasons=["inventory_truncated"],
            summary=dict.fromkeys(BackupPlanCounts.model_fields),
        ).model_dump()

    backups = inventory["backups"]
    timestamps = {item["name"]: utc_timestamp(item["created_at"]) for item in backups if item["status"] == "valid"}
    newest = heapq.nlargest(base["minimum_keep"], timestamps, key=lambda name: (timestamps[name], name))
    protected = set(newest)
    candidates, preserved = base["candidates"], base["preserved"]
    for item in sorted(backups, key=lambda row: (row["created_at"], row["name"])):
        name = item["name"]
        entry = {field: item[field] for field in ("name", "status", "created_at", "total_bytes")}
        if name not in timestamps:
            reason = "invalid_backup"
        elif name in protected:
            reason = "minimum_keep"
        elif timestamps[name] < base["expire_before"]:
            candidates.append({**entry, "reason": "expired_beyond_minimum_keep"})
            continue
        else:
            reason = "newer_than_expire_before"
        preserved.append({**entry, "reason": reason})

    return LocalBackupPlan.model_validate({
        **base,
        "status": "ready",
        "blocking_reasons": [],
        "summary": {
            "valid_backups": len(timestamps),
            "invalid_backups": len(backups) - len(timestamps),
            "eligible_backups": len(candidates),
            "eligible_bytes": sum(item["total_bytes"] for item in candidates),
            "preserved_backups": len(preserved),
            "preserved_bytes": sum(item["total_bytes"] for item in preserved),
        },
    }).model_dump()


def build_remote_backup_retention_plan(
    parent_dir: Path,
    policy: object,
    limit: int = MAX_BACKUP_LIST_ITEMS,
) -> Dict[str, object]:
    """Return a redacted aggregate backup-expiration plan for remote operators.

    The local plan intentionally includes operator-chosen backup names so a
    shell operator can act on a specific set.  The service projection keeps
    only policy, completeness, counts, and byte totals; names, paths, and
    per-backup reasons never cross the authenticated service boundary.
    """

    plan = build_backup_retention_plan(parent_dir, policy, limit=limit)
    public = {field: plan[field] for field in BackupRetentionPlan.model_fields}
    public["schema_version"] = REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION
    return BackupRetentionPlan.model_validate(public).model_dump()


def restore_state_backup(backup_dir: Path, state_dir: Path, *, require_clean_run_audit: bool = False) -> Dict[str, object]:
    """Restore a verified backup atomically into a destination that does not exist."""

    if not isinstance(require_clean_run_audit, bool):
        raise ValueError("require_clean_run_audit must be a boolean")
    backup = existing_directory(backup_dir, "backup directory")
    manifest = _verify_backup_directory(backup)
    if require_clean_run_audit and manifest["state_layout_version"] not in VERSIONED_LAYOUTS:
        raise ValueError("restore run audit check requires current SQLite layout; destination not published")
    destination = new_output_path(state_dir, "restore state directory")
    if destination.is_relative_to(backup):
        raise ValueError("restore state directory must be outside the backup directory")
    with _publish_backup_directory(destination, "restore state directory", "restore") as staging:
        _verify_backup_payload(staging, manifest, copy_from=backup)
        if require_clean_run_audit:
            from .run_audit_scan import check_clean_offline_run_audit

            try:
                clean = check_clean_offline_run_audit(staging)
            except ValueError:
                raise ValueError("restore run audit check unavailable; destination not published") from None
            if not clean:
                raise ValueError("restore found run audit differences; destination not published")
    return _state_summary("restored", manifest)


def _lock_databases(
    state_dir: Path,
    stack: ExitStack,
    source_databases: Dict[str, Optional[Tuple[int, int]]],
):
    guards = {}
    for name in ((UNIFIED_DATABASE,) if UNIFIED_DATABASE in source_databases else
                 ("scheduler.sqlite3", "control.sqlite3", "runs.sqlite3")):
        path = state_dir / name
        identity = source_databases[name]
        _require_source_database_identity(path, identity)
        if identity is None:
            continue
        wal = path.with_name(path.name + "-wal")
        try:
            preserve_wal = wal.stat().st_size > 0
        except FileNotFoundError:
            preserve_wal = False
        no_checkpoint = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
        # Older Python builds lack sqlite3_db_config. Keep a read-only snapshot
        # until the writer closes so SQLite cannot obtain its final exclusive lock.
        if preserve_wal and no_checkpoint is None:
            reader = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
        connection = stack.enter_context(closing(sqlite3.connect(
            path.as_uri() + "?mode=rw", uri=True, timeout=5,
        )))
        _require_source_database_identity(path, identity)
        # The fencing handle only locks the source. Closing the last read/write
        # handle would otherwise merge its WAL into the rollback copy on Linux.
        if preserve_wal and no_checkpoint is not None:
            connection.setconfig(no_checkpoint, True)
        connection.execute("begin immediate")
        if preserve_wal and no_checkpoint is None:
            reader.execute("begin")
            reader.execute("select count(*) from sqlite_schema").fetchone()
        for domain in (_DATABASES if name == UNIFIED_DATABASE else (name,)):
            _require_tables(connection, domain)
        _require_source_database_identity(path, identity)
        guards[name] = connection
    return guards


def _source_database_identity(path: Path) -> Optional[Tuple[int, int]]:
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(details.st_mode):
        raise ValueError("SQLite database must be a regular non-symlink file")
    return details.st_dev, details.st_ino


def _require_source_database_identity(path: Path, expected: Optional[Tuple[int, int]]) -> None:
    try:
        current = _source_database_identity(path)
    except (OSError, ValueError):
        raise ValueError("source SQLite database changed during backup") from None
    if current != expected:
        raise ValueError("source SQLite database changed during backup")


def _backup_database(
    source_path: Path, destination_path: Path, identity: Optional[Tuple[int, int]],
) -> None:
    _require_source_database_identity(source_path, identity)
    with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
        _require_source_database_identity(source_path, identity)
        with closing(sqlite3.connect(destination_path)) as destination:
            source.backup(destination)
            # Ship a single independent file, including every committed WAL
            # frame. Read-only backup verification must not need sidecars.
            destination.execute("pragma journal_mode=delete")
        _require_source_database_identity(source_path, identity)


def _initialize_empty_scheduler_database(path):
    from .schedules import RecurringScheduleStore
    with closing(sqlite3.connect(path)) as connection, connection:
        RecurringScheduleStore.initialize_schema(connection)


def _iter_workflow_artifact_records(connection):
    """Stream validated artifact references in stable path order."""

    rows = connection.execute(
        "select artifact, checksum from workflow_versions order by artifact"
    )
    previous_path = None
    for raw_path, raw_checksum in rows:
        path = str(raw_path)
        checksum = str(raw_checksum)
        workflow_artifact_path(path)
        if path == previous_path:
            continue
        if not is_sha256(checksum):
            raise ValueError("workflow record has an invalid checksum")
        previous_path = path
        yield path, checksum


def _workflow_artifact_bytes(root, relative):
    path = root / relative
    _require_regular_no_symlink(path, "workflow artifact")
    _require_no_symlink_components(root, relative)
    return read_workflow_artifact_bytes(path)


def _verify_registered_workflows(root, connection, expected=None):
    remaining = set(expected) if expected is not None else None
    count = 0
    for relative, checksum in _iter_workflow_artifact_records(connection):
        if remaining is not None:
            if relative not in remaining:
                raise ValueError("backup workflow artifacts do not match control state")
            remaining.remove(relative)
        try:
            document = json.loads(_workflow_artifact_bytes(root, relative).decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("workflow artifact is not valid UTF-8 JSON") from error
        if canonical_json_checksum(document) != checksum:
            raise ValueError("workflow artifact checksum does not match control state")
        count += 1
    if remaining:
        raise ValueError("backup workflow artifacts do not match control state")
    return count


def _write_private_member(root, relative, data):
    _make_owner_only_parents(root, PurePosixPath(relative))
    path = root / relative
    with path.open("xb") as output:
        output.write(data)
    path.chmod(0o600)


def _manifest_entry(root, relative, kind):
    path = root / relative
    size = regular_file_info(path, "backup file", owner_only=True).st_size
    digest = _backup_member_digest(root, PurePosixPath(relative), size)
    return {"path": relative, "kind": kind, "size_bytes": size, "sha256": digest}


def _declared_members(manifest):
    members = manifest["files"]
    declared = {PurePosixPath(entry["path"]) for entry in members}
    if len(declared) != len(members):
        raise ValueError("backup manifest contains duplicate paths")
    layout = manifest["state_layout_version"]
    paths = {kind: set() for kind in ("sqlite", "state_layout", "workflow_artifact", *WORKSPACE_MEMBER_KINDS)}
    for entry in members:
        paths[entry["kind"]].add(entry["path"])
    if paths["sqlite"] != set(database_names(layout)):
        raise ValueError("backup manifest database files do not match its layout")
    if len(paths["workflow_artifact"]) != manifest["workflow_artifact_count"]:
        raise ValueError("backup workflow artifact count does not match manifest")
    if paths["state_layout"] != ({STATE_LAYOUT_MARKER} if layout in VERSIONED_LAYOUTS else set()):
        raise ValueError("backup state layout marker does not match manifest")
    return declared


def _verify_backup_directory(backup: Path) -> Dict[str, object]:
    manifest = _read_backup_manifest(backup)
    _verify_backup_tree(backup, _declared_members(manifest))
    _verify_backup_payload(backup, manifest)
    return manifest


def _verify_backup_payload(root, manifest, *, copy_from=None):
    for entry in manifest["files"]:
        relative = PurePosixPath(entry["path"])
        try:
            if copy_from is not None:
                _make_owner_only_parents(root, relative)
                _copy_backup_member(copy_from, relative, entry["size_bytes"], root / relative)
            _verify_backup_member(root, relative, entry)
        except ValueError as error:
            if copy_from is not None:
                raise ValueError("backup file changed during restore") from error
            raise
    artifacts = (entry["path"] for entry in manifest["files"] if entry["kind"] == "workflow_artifact")
    _validate_runtime_state(root, expected_artifacts=artifacts, expected_layout=manifest["state_layout_version"])
    if manifest["scheduler_database_synthesized"]:
        _require_empty_synthesized_scheduler(root / "scheduler.sqlite3")


@contextmanager
def _open_backup_directory(path, parent_fd=None):
    try:
        fd = open_directory_fd(path, dir_fd=parent_fd)
    except OSError as error:
        raise ValueError("backup directory changed or could not be opened safely") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("backup parent path must be a directory")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("backup directory must not be accessible by group or others")
        yield fd
    finally:
        os.close(fd)


def _verify_backup_tree(backup: Path, declared, *, identities=None) -> None:
    """Walk only directories implied by the manifest and stop on the first extra."""
    root = PurePosixPath(".")
    expected = {root: {"manifest.json": False}}
    for relative in declared:
        expected.setdefault(relative.parent, {})[relative.name] = False
        for parent in relative.parents:
            if parent.parts:
                expected.setdefault(parent.parent, {})[parent.name] = True

    def check(directory: PurePosixPath, fd=None):
        children = expected[directory]
        if identities is not None:
            info = os.fstat(fd) if fd is not None else (backup / directory).lstat()
            identities.append((str(directory), file_identity(info)))
        with os.scandir(fd if fd is not None else backup / directory) as entries:
            for entry in entries:
                is_directory = children.pop(entry.name, None)
                if is_directory is True and entry.is_dir(follow_symlinks=False):
                    child = directory / entry.name
                    if fd is None:
                        check(child)
                    else:
                        with _open_backup_directory(entry.name, fd) as child_fd:
                            check(child, child_fd)
                elif is_directory is not False or not entry.is_file(follow_symlinks=False):
                    raise ValueError("backup directory contains undeclared or missing files")
                elif identities is not None:
                    identities.append((str(directory / entry.name), file_identity(entry.stat(follow_symlinks=False))))
        if children:
            raise ValueError("backup directory contains undeclared or missing files")

    if _BACKUP_SCAN_FD:
        with _open_backup_directory(backup) as fd:
            check(root, fd)
    else:
        check(root)


def _inventory_fingerprint(backup, declared):
    identities = []
    _verify_backup_tree(backup, declared, identities=identities)
    digest = hashlib.sha256()
    for record in sorted(identities):
        digest.update(json.dumps(record, ensure_ascii=True).encode())
    return digest.digest()


_verified_inventory = OrderedDict()
_inventory_lock = Lock()


def _inventory_manifest(backup, expected=None):
    require_private_directory(backup, "backup directory")
    path = backup / "manifest.json"
    identity = file_identity(path.lstat())
    payload = _read_manifest_bytes(path)
    signature = identity, hashlib.sha256(payload).digest()
    if identity != file_identity(path.lstat()) or (expected is not None and signature != expected):
        raise ValueError("backup changed during inventory verification")
    return payload, signature


def _verify_inventory_snapshot(backup, signature):
    payload, _ = _inventory_manifest(backup, signature)
    manifest = _parse_backup_manifest(payload)
    declared = _declared_members(manifest)
    fingerprint = _inventory_fingerprint(backup, declared)
    key = (backup, signature, fingerprint)
    with _inventory_lock:
        cached = key in _verified_inventory
        if cached:
            _verified_inventory.move_to_end(key)
    if not cached:
        _verify_backup_payload(backup, manifest)
        if _inventory_fingerprint(backup, declared) != fingerprint:
            raise ValueError("backup changed during inventory verification")
    # Timestamps on the same inode can coincide even across two writes.
    # Compare the actual selected document after checking the payload or cache.
    _inventory_manifest(backup, signature)
    if not cached:
        with _inventory_lock:
            _verified_inventory[key] = None
            if len(_verified_inventory) > 128:
                _verified_inventory.popitem(last=False)


def _stream_backup_member(
    backup: Path, relative: PurePosixPath, size: int, consume: Callable[[bytes], object],
) -> None:
    path = backup.joinpath(*relative.parts)
    changed = "backup file changed while being read"
    with ExitStack() as stack:
        try:
            if _BACKUP_DIR_FD:
                directory_fd = stack.enter_context(_open_backup_directory(backup))
                for name in relative.parts[:-1]:
                    directory_fd = stack.enter_context(_open_backup_directory(name, directory_fd))
                name = relative.name
            else:
                directory_fd, name = None, path
                if backup.is_symlink():
                    raise ValueError(changed)
                require_private_directory(backup, "backup directory")
                _require_no_symlink_components(backup, relative)
                _require_owner_only_parent_directories(backup, relative)
            fd, observed = stack.enter_context(stable_descriptor(name, "backup file", dir_fd=directory_fd))
            if observed != size:
                raise ValueError(f"backup file size mismatch: {relative}")
            remaining = size
            while remaining:
                chunk = os.read(fd, min(_BACKUP_CHUNK_BYTES, remaining))
                if not chunk:
                    raise ValueError(changed)
                consume(chunk)
                remaining -= len(chunk)
            if os.read(fd, 1) or backup.is_symlink() or not os.path.samestat(os.fstat(fd), path.lstat()):
                raise ValueError(changed)
            _require_no_symlink_components(backup, relative)
        except OSError as error:
            raise ValueError(changed) from error


def _backup_member_digest(backup, relative, size):
    digest = hashlib.sha256()
    _stream_backup_member(backup, relative, size, digest.update)
    return digest.hexdigest()


def _verify_backup_member(backup: Path, relative: PurePosixPath, entry: Dict[str, object]) -> None:
    kind = entry["kind"]
    raw = None
    if kind in WORKSPACE_MEMBER_KINDS:
        raw = bytearray()
        _stream_backup_member(backup, relative, entry["size_bytes"], raw.extend)
        actual = hashlib.sha256(raw).hexdigest()
    else:
        actual = _backup_member_digest(backup, relative, entry["size_bytes"])
    if actual != entry["sha256"]:
        raise ValueError(f"backup file checksum mismatch: {relative}")
    if raw is not None:
        from .persistence.json_exchange import validate_workspace_file
        key = relative.name.removesuffix(".json") if kind == "schedule" else relative.name
        validate_workspace_file(kind, key, raw)


def _copy_backup_member(backup: Path, relative: PurePosixPath, size: int, target: Path) -> None:
    with target.open("xb") as handle:
        _stream_backup_member(backup, relative, size, handle.write)
    target.chmod(0o600)


def _validate_runtime_state(
    root: Path,
    expected_artifacts=None,
    expected_layout: str = CURRENT_STATE_LAYOUT_VERSION,
) -> None:
    actual_layout = inspect_state_layout(root)
    if actual_layout != expected_layout:
        raise ValueError("backup state layout marker does not match manifest")
    files = _require_database_files(root, layout=actual_layout)
    with _checked_state_databases(root, actual_layout, files) as (connection, scheduler):
        if scheduler.execute("select 1 from scheduler_leases limit 1").fetchone():
            raise ValueError("backup scheduler lease table must be empty")
        if actual_layout == CURRENT_STATE_LAYOUT_VERSION and schema.has_table(connection, "run_checkpoint_changes"):
            invalid = connection.execute("""with heads as (
                select run_id,min(revision) as first,max(revision) as last,count(*) as revisions
                from run_checkpoint_changes group by run_id)
                select 1 from heads h join run_checkpoint_changes c on c.run_id=h.run_id and c.revision=h.last
                left join run_checkpoint_workflows w on w.run_id=h.run_id
                where h.first!=1 or h.last!=h.revisions or c.kind not in ('workflow','events','document')
                    or (c.kind='workflow' and (w.digest is null or w.digest!=c.workflow_digest))
                    or (c.kind!='document' and c.event_sequence!=(
                        select count(*) from run_events e where e.run_id=h.run_id)) limit 1""").fetchone()
            if invalid:
                raise ValueError("backup run checkpoint history is inconsistent")
        _verify_registered_workflows(root, connection, expected_artifacts)


@contextmanager
def _checked_state_databases(root, layout, files):
    """Pin each physical database once throughout catalog, lease and structural checks."""
    with ExitStack() as opened:
        # Match the mode-admission order used by retention and audit scans.
        names = (UNIFIED_DATABASE,) if UNIFIED_DATABASE in files else ("runs.sqlite3", "control.sqlite3", "scheduler.sqlite3")
        readers = {name: opened.enter_context(sqlite_connection(root / name, mode="ro"))
                   for name in names if files[name] is not None}
        # A split workspace has no single WAL snapshot. Require a quiet interval across every database.
        def versions():
            return tuple(db.execute("pragma data_version").fetchone()[0] for db in readers.values())

        before = versions() if len(readers) > 1 else ()
        with ExitStack() as snapshots:
            for name, identity in files.items():
                if identity is not None:
                    _require_source_database_identity(root / name, identity)
                    snapshots.enter_context(read_snapshot(readers[name]))
                    _validate_database(root / name, name, connection=readers[name])
            unified = readers.get(UNIFIED_DATABASE)
            yield (unified or readers["control.sqlite3"], unified or readers.get("scheduler.sqlite3"))
        if (before and versions() != before) or inspect_state_layout(root) != layout:
            raise ValueError("SQLite state changed during backup validation")
        if any(_source_database_identity(root / name) != identity for name, identity in files.items()):
            raise sqlite3.OperationalError("SQLite database changed during validation")


def _validate_database(path: Path, name: str, *, connection=None) -> None:
    _require_regular_no_symlink(path, "SQLite database")
    try:
        with (nullcontext(connection) if connection is not None else sqlite_connection(path, mode="ro")) as connection:
            integrity = connection.execute("pragma integrity_check").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise ValueError(f"SQLite integrity check failed: {name}")
            if name == UNIFIED_DATABASE and connection.execute("pragma foreign_key_check").fetchone():
                raise ValueError(f"SQLite foreign key check failed: {name}")
            for domain in (_DATABASES if name == UNIFIED_DATABASE else (name,)):
                _require_tables(connection, domain)
            if name in ("runs.sqlite3", UNIFIED_DATABASE):
                snapshot_shapes.validate(connection)
            if name in ("control.sqlite3", UNIFIED_DATABASE):
                audit_result = _verify_audit_integrity_connection(connection)
                if audit_result.get("status") == "invalid":
                    raise ValueError("SQLite audit integrity check failed")
    except sqlite3.Error as error:
        raise ValueError(f"SQLite validation failed: {name}") from error


def _require_empty_synthesized_scheduler(path: Path) -> None:
    try:
        with sqlite_connection(path, mode="ro") as connection:
            counts = [
                int(connection.execute(f'select count(*) from "{table}"').fetchone()[0])
                for table in (
                    "recurring_schedules",
                    "schedule_dispatches",
                    "scheduler_leases",
                )
            ]
    except sqlite3.Error as error:
        raise ValueError("synthesized scheduler database could not be validated") from error
    if any(counts):
        raise ValueError("synthesized scheduler database must be empty")


def _require_tables(connection, name: str) -> None:
    names = set(schema.table_names(connection))
    required, optional = _BACKUP_TABLES[name]
    if required - names:
        raise ValueError(f"SQLite database is missing required tables: {name}")
    for table in (required | optional) & names:
        columns = set(schema.column_names(connection, table))
        expected = schema.reference_columns()[table]
        layouts = [expected]
        if table == "audit_events":
            layouts.append(expected - {"prev_digest", "digest"})
        elif table == "run_summaries":
            # Restoring older backups rebuilds the missing dashboard projections.
            layouts.extend((expected - {"snapshot_errors_json"}, expected - {"detail_projection_json", "snapshot_errors_json"}))
        if columns not in layouts:
            raise ValueError(f"SQLite table has an incompatible layout: {name}:{table}")
    if name == "runs.sqlite3" and "run_executions" in names:
        _validate_run_execution_ledger(connection, has_cancellations="run_cancellations" in names)


def _validate_run_execution_ledger(connection, *, has_cancellations: bool) -> None:
    # Claiming a waiting gate does not persist the decision yet. The active
    # ticket is recoverable if the same durable wait is still the event tail.
    # The event lookup uses the (run_id, sequence) primary key.
    row = connection.execute(
        """
        select 1
        from run_executions e left join runs r on r.run_id = e.run_id
        where r.run_id is null
           or e.owner_id = ''
           or e.execution_id = ''
           or e.claimed_at = ''
           or e.updated_at = ''
           or e.status not in ('active', 'released', 'interrupted')
           or (e.status = 'active' and r.status not in ('created', 'running', 'waiting', 'cancelled', 'failed'))
           or (
                e.status = 'active' and r.status = 'waiting' and not coalesce((
                    select t.sequence > 0 and t.event_type = 'human_gate_waiting'
                           and t.node_id = r.current_node and t.node_id <> ''
                    from run_events t
                    where t.run_id = r.run_id
                    order by t.sequence desc
                    limit 1
                ), 0)
           )
           or (
                e.status = 'released'
                and r.status not in ('waiting', 'completed', 'failed', 'cancelled')
           )
           or (e.status = 'interrupted' and r.status != 'interrupted')
        limit 1
        """
    ).fetchone()
    if row is not None:
        raise ValueError("SQLite run execution ledger is invalid")
    _validate_legacy_terminal_tickets(connection, has_cancellations)


def _validate_legacy_terminal_tickets(connection, has_cancellations: bool) -> None:
    """Recognize only terminal transitions that older writers could leave claimed."""
    cancellation_applied = (
        "exists(select 1 from run_cancellations c where c.run_id = r.run_id "
        "and c.status = 'applied' and c.applied_at <> '')"
        if has_cancellations else "0"
    )
    rows = connection.execute(
        f"""
        select r.status, r.current_node, t.event_type, t.node_id,
               case when length(cast(t.payload_json as blob)) <= 16384 then t.payload_json end,
               {cancellation_applied}
        from run_executions e join runs r on r.run_id = e.run_id
        left join run_events t on t.run_id = r.run_id and t.sequence > 0 and t.sequence = (
            select sequence from run_events where run_id = r.run_id order by sequence desc limit 1
        )
        where e.status = 'active' and r.status in ('cancelled', 'failed')
        """
    )
    for status, current_node, event_type, node_id, payload, applied in rows:
        try:
            event = json.loads(payload, object_pairs_hook=unique_json_object)
        except (TypeError, ValueError, RecursionError):
            raise ValueError("SQLite run execution ledger is invalid") from None
        if (not isinstance(event, dict) or not current_node or current_node != node_id
                or event.get("type") != event_type or event.get("node_id") != node_id):
            raise ValueError("SQLite run execution ledger is invalid")
        if status == "cancelled" and applied and event_type == "run_cancelled":
            continue
        if (status == "failed" and event_type == "run_failed"
                and event.get("source") == "deadline_sweeper" and event.get("error_code") == "workflow_timeout"):
            continue
        raise ValueError("SQLite run execution ledger is invalid")


def _require_database_files(
    state_dir: Path,
    allow_missing_scheduler: bool = False,
    *, layout: str = LEGACY_STATE_LAYOUT_VERSION,
) -> Dict[str, Optional[Tuple[int, int]]]:
    """Validate the source and record identities for subsequent backup checks."""

    identities = {}
    for name in database_names(layout):
        try:
            identity = _source_database_identity(state_dir / name)
        except OSError as error:
            raise ValueError("SQLite database is missing") from error
        if identity is None and not (name == "scheduler.sqlite3" and allow_missing_scheduler):
            raise ValueError("SQLite database is missing")
        identities[name] = identity
    return identities


def _require_no_symlink_components(root: Path, relative: PurePosixPath) -> None:
    if path_has_symlink_component(root, root / relative):
        raise ValueError("backup paths must not contain symbolic links")


def _require_owner_only_parent_directories(
    root: Path, relative: PurePosixPath
) -> None:
    for parent in relative.parents:
        require_private_directory(root / parent, "backup directory")


def _make_owner_only_parents(root: Path, relative: PurePosixPath) -> None:
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        current.mkdir(exist_ok=True)
        current.chmod(0o700)


def _require_regular_no_symlink(path: Path, label: str) -> None:
    try:
        regular_file_info(path, label, owner_only=False)
    except OSError as error:
        raise ValueError(f"{label} is missing") from error


def _backup_inventory_metadata(backup: Path):
    metadata = {
        "status": "invalid",
        "created_at": "",
        "state_layout_version": "",
        "workflow_artifact_count": 0,
        "file_count": 0,
        "total_bytes": 0,
    }
    try:
        payload, signature = _inventory_manifest(backup)
        manifest = _parse_backup_manifest(payload)
        metadata.update(_backup_inventory_summary(manifest))
        return metadata, (1, utc_timestamp(manifest["created_at"]), backup.name), signature
    except (OSError, ValueError):
        try:
            fallback = f"{backup.stat().st_mtime_ns:020d}"
        except OSError:
            fallback = ""
        return metadata, (0, fallback, backup.name), None


def _require_manifest_size(size: int) -> None:
    if size > MAX_BACKUP_MANIFEST_BYTES:
        raise ValueError(f"backup manifest exceeds {MAX_BACKUP_MANIFEST_BYTES} bytes")


def _write_backup_manifest(path: Path, manifest: Dict[str, object]) -> None:
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, indent=2)
    total = 0
    with path.open("xb") as handle:
        for text in encoder.iterencode(manifest):
            chunk = text.encode("utf-8")
            total += len(chunk)
            _require_manifest_size(total)
            handle.write(chunk)
    path.chmod(0o600)


def _read_manifest_bytes(path: Path) -> bytes:
    try:
        return read_stable_regular_file(path, label="backup manifest", max_bytes=MAX_BACKUP_MANIFEST_BYTES,
                                        oversized_message=f"backup manifest exceeds {MAX_BACKUP_MANIFEST_BYTES} bytes",
                                        preserve_os_errors=True)
    except FileNotFoundError as error:
        raise ValueError("backup manifest is missing") from error
    except OSError as error:
        raise ValueError("backup manifest changed or could not be read safely") from error


def _manifest_integer(value: str) -> int:
    # File sizes and counts have at most 20 decimal digits. Bound conversion
    # even on Python builds without the interpreter's integer digit limit.
    if len(value) - value.startswith("-") > 20:
        raise ValueError("backup manifest integer is too large")
    return int(value)


def _reject_manifest_number(_value: str):
    raise ValueError("backup manifest numbers must be integers")


def _read_backup_manifest(backup: Path) -> Dict[str, object]:
    require_private_directory(backup, "backup directory")
    return _parse_backup_manifest(_read_manifest_bytes(backup / "manifest.json"))


def _parse_backup_manifest(payload: bytes) -> Dict[str, object]:
    try:
        manifest = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique_json_object,
            parse_int=_manifest_integer,
            parse_float=_reject_manifest_number,
            parse_constant=_reject_manifest_number,
        )
    except (ValueError, RecursionError) as error:
        raise ValueError(
            "backup manifest must be valid UTF-8 JSON with unique keys and integer numbers"
        ) from error
    if isinstance(manifest, dict) and manifest.get("schema_version") == WORKSPACE_BACKUP_SCHEMA_VERSION:
        WorkspaceBackupManifest.check(manifest)
    else:
        BackupManifest.check(manifest)
    return manifest


def _backup_inventory_summary(manifest):
    return {
        "created_at": manifest["created_at"],
        "state_layout_version": manifest["state_layout_version"],
        "workflow_artifact_count": manifest["workflow_artifact_count"],
        "file_count": len(manifest["files"]),
        "total_bytes": sum(entry["size_bytes"] for entry in manifest["files"]),
    }


def _state_summary(status, manifest):
    summary = _backup_inventory_summary(manifest)
    del summary["created_at"]
    fields = ("schema_version", "database_count", "scheduler_database_synthesized")
    if manifest["schema_version"] == WORKSPACE_BACKUP_SCHEMA_VERSION:
        fields += ("local_schedule_count", "connector_inventory")
    return {**summary, "status": status, **{key: manifest[key] for key in fields}}
