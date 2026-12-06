"""Verified offline backup and restore for the self-hosted SQLite state boundary."""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import sqlite3
import stat
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Optional, Tuple

from .security.safe_io import new_output_path
from .persistence import schema
from .security.safe_io import file_identity, read_stable_regular_file, stable_descriptor
from ._directory_publish import publish_directory
from ._cursors import decode_cursor, encode_cursor
from ._json_values import canonical_json_checksum, unique_json_object
from ._sqlite_access import sqlite_connection
from .artifact_io import MAX_WORKFLOW_ARTIFACT_BYTES, read_workflow_artifact_bytes
from .state_layout import (
    CURRENT_STATE_LAYOUT_VERSION,
    LEGACY_STATE_LAYOUT_VERSION,
    STATE_LAYOUT_MARKER,
    inspect_state_layout,
    database_names,
    runtime_database,
    read_state_layout_marker_bytes,
    UNIFIED_DATABASE,
    VERSIONED_LAYOUTS,
    validate_current_state_marker,
)
from .storage import _verify_audit_integrity_connection


BACKUP_SCHEMA_VERSION = "skill2workflow-state-backup-0.1.0"
BACKUP_READINESS_SCHEMA_VERSION = "skill2workflow-backup-readiness-0.1.0"
BACKUP_LIST_SCHEMA_VERSION = "skill2workflow-state-backup-list-0.1.0"
BACKUP_RETENTION_POLICY_SCHEMA_VERSION = "skill2workflow-backup-retention-policy-0.1.0"
BACKUP_RETENTION_PLAN_SCHEMA_VERSION = "skill2workflow-backup-retention-plan-0.1.0"
REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-retention-plan-0.1.0"
)
REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-inventory-0.1.0"
)
REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION = (
    "skill2workflow-remote-backup-inventory-page-0.1.0"
)
MAX_BACKUP_LIST_ITEMS = 1000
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
         "run_workflow_documents", "run_checkpoint_workflows", "run_checkpoint_changes", "worker_jobs", "run_timers"},
    ),
    "scheduler.sqlite3": (
        {"recurring_schedules", "schedule_dispatches", "scheduler_leases"},
        {"dispatch_trigger_bindings", "recurring_schedule_revisions", "recurring_schedule_update_receipts",
         "recurring_schedule_summaries"},
    ),
}
_MANIFEST_KEYS = {
    "schema_version",
    "state_layout_version",
    "created_at",
    "storage",
    "database_count",
    "workflow_artifact_count",
    "scheduler_leases_cleared",
    "scheduler_database_synthesized",
    "files",
}
_FILE_KEYS = {"path", "kind", "size_bytes", "sha256"}


def _backup_source(state_dir):
    source = _existing_directory(state_dir, "state directory")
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
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{destination.name}.{prefix}-", dir=destination.parent) as temp:
        staging = Path(temp)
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
    for database in source_databases:
        if database == "scheduler.sqlite3" and scheduler_synthesized:
            continue
        _validate_database(source / database, database)
    active_lease = False
    if not scheduler_synthesized:
        with sqlite_connection(runtime_database(source, "scheduler.sqlite3"), mode="ro") as scheduler:
            active_lease = _active_backup_lease(scheduler, now_epoch, require_stopped=require_stopped)
    with sqlite_connection(runtime_database(source, "control.sqlite3"), mode="ro") as control:
        records = _iter_workflow_artifact_records(control)
        artifact_count = 0
        for relative_path, checksum in records:
            artifact_count += 1
            _validate_workflow_artifact(source, relative_path, checksum)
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
    *, online: bool = False,
) -> Dict[str, object]:
    """Create one verified owner-only snapshot while all SQLite writers are locked."""

    source, source_layout, source_databases = _backup_source(state_dir)
    if online and source_layout != CURRENT_STATE_LAYOUT_VERSION:
        raise ValueError("online backup requires a unified SQLite state layout")
    output = new_output_path(output_dir, "backup output directory")
    if _is_within(output, source):
        raise ValueError("backup output directory must be outside the state directory")
    scheduler_synthesized = source_databases.get("scheduler.sqlite3", False) is None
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
                _validate_database(destination, database)
                destination.chmod(0o600)
            # Read the immutable artifact inventory from the same database
            # snapshot that will be shipped, even if a publish races a backup.
            catalog = UNIFIED_DATABASE if source_layout == CURRENT_STATE_LAYOUT_VERSION else "control.sqlite3"
            with sqlite_connection(staging / catalog, mode="ro") as registry:
                for relative_path, checksum in _iter_workflow_artifact_records(registry):
                    _validate_workflow_artifact(source, relative_path, checksum, copy_to=staging)
            if source_layout in VERSIONED_LAYOUTS:
                _copy_state_layout_marker(source, staging)
            for database, identity in source_databases.items():
                _require_source_database_identity(source / database, identity)
            if inspect_state_layout(source) != source_layout:
                raise ValueError("source state layout changed during backup")

        entries = _manifest_entries(staging)
        workflow_count = sum(entry["kind"] == "workflow_artifact" for entry in entries)
        manifest = {
            "schema_version": BACKUP_SCHEMA_VERSION,
            "state_layout_version": source_layout,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "storage": "sqlite",
            "database_count": len(source_databases),
            "workflow_artifact_count": workflow_count,
            "scheduler_leases_cleared": True,
            "scheduler_database_synthesized": scheduler_synthesized,
            "files": entries,
        }
        _write_backup_manifest(staging / "manifest.json", manifest)
        report = _state_summary("created", _verify_backup_directory(staging))
    return report


def verify_state_backup(backup_dir: Path) -> Dict[str, object]:
    """Verify the manifest, every checksum, SQLite integrity, and artifact references."""

    backup = _existing_directory(backup_dir, "backup directory")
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

    _validate_backup_list_limit(limit)
    if scan_limit is not None and (
        isinstance(scan_limit, bool)
        or not isinstance(scan_limit, int)
        or scan_limit < 1
    ):
        raise ValueError("backup scan limit must be a positive integer")
    total, selected = _select_backups(parent_dir, limit, scan_limit=scan_limit)
    backups = [{"name": path.name, **_checked_backup_item(path, metadata)} for _, path, metadata in reversed(selected)]
    return {
        "schema_version": BACKUP_LIST_SCHEMA_VERSION,
        "status": "ok",
        "total": total,
        "backups": backups,
        "window": {
            "max_items": limit,
            "returned": len(backups),
            "truncated": total > len(backups),
        },
    }


def build_remote_backup_inventory(
    parent_dir: Path,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_ITEMS,
) -> Dict[str, object]:
    """Return a bounded, redacted backup inventory for authenticated operators.

    The local inventory intentionally includes the operator-chosen directory
    name so a shell user can verify or restore a specific set.  A service
    response must not export that name (it can contain business identifiers),
    so this projection retains only integrity, age, layout, and size metadata.
    """

    _remote_limit(max_items, MAX_REMOTE_BACKUP_INVENTORY_ITEMS, "remote backup inventory")
    total, selected = _select_backups(parent_dir, max_items)
    backups = [_checked_backup_item(path, metadata) for _, path, metadata in selected]
    return {
        "schema_version": REMOTE_BACKUP_INVENTORY_SCHEMA_VERSION, "status": "ok",
        "total": total, "backups": backups,
        "window": {"max_items": max_items, "returned": len(backups), "truncated": total > len(backups)},
    }


def _remote_limit(limit, maximum, label):
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"{label} max_items must be an integer from 1 through {maximum}")


def _select_backups(parent_dir, limit, *, scan_limit=None, paged=False, before=None):
    parent = _existing_directory(parent_dir, "backup parent directory")
    _require_owner_only_directory(parent, "backup parent directory")
    total = 0

    def candidates():
        nonlocal total
        for path in parent.iterdir():
            if path.is_symlink() or not path.is_dir():
                continue
            total += 1
            if scan_limit is not None and total > scan_limit:
                return
            metadata, key = _backup_inventory_metadata(path)
            if paged:
                key = _remote_backup_inventory_order_key(path, key)
            if before is None or key < before:
                yield key, path, metadata

    selected = heapq.nlargest(limit, candidates(), key=lambda item: (item[0], item[1].name))
    return total, selected


def build_remote_backup_inventory_page(
    parent_dir: Path,
    max_items: int = MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS,
    cursor: str = "",
) -> Dict[str, object]:
    """Return one newest-first, redacted page of configured backup sets.

    The cursor contains only a normalized ordering timestamp/fallback and a
    digest of the private directory name.  It never carries a backup name or
    filesystem path across the service boundary.
    """

    _remote_limit(max_items, MAX_REMOTE_BACKUP_INVENTORY_PAGE_ITEMS, "remote backup inventory page")
    cursor_key = _decode_remote_backup_inventory_cursor(cursor)
    total, selected = _select_backups(parent_dir, max_items + 1, paged=True, before=cursor_key)
    has_more = len(selected) > max_items
    selected = selected[:max_items]
    backups = [_checked_backup_item(path, metadata) for _, path, metadata in selected]
    next_cursor = ""
    if has_more and selected:
        next_cursor = _encode_remote_backup_inventory_cursor(selected[-1][0])
    return {
        "schema_version": REMOTE_BACKUP_INVENTORY_PAGE_SCHEMA_VERSION,
        "status": "ok",
        "total": total,
        "backups": backups,
        "window": {
            "max_items": max_items,
            "total": total,
            "returned": len(backups),
            "has_more": has_more,
            "next_cursor": next_cursor,
        },
    }


def _checked_backup_item(path, metadata):
    try:
        return {"status": "valid", **_inventory_verified_summary(path)}
    except (OSError, ValueError, sqlite3.Error):
        return {**metadata, "status": "invalid"}


def _remote_backup_inventory_order_key(
    candidate: Path, sort_key: Tuple[object, object, str]
) -> Tuple[int, str, str]:
    rank = int(sort_key[0])
    value = sort_key[1]
    if rank == 1 and isinstance(value, datetime):
        sort_value = value.astimezone(timezone.utc).isoformat()
    else:
        sort_value = str(value)
    name_digest = hashlib.sha256(candidate.name.encode("utf-8")).hexdigest()
    return rank, sort_value, name_digest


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
        or not isinstance(name_digest, str)
        or len(name_digest) != 64
        or any(character not in "0123456789abcdef" for character in name_digest)
    ):
        raise ValueError("remote backup inventory cursor is invalid")
    return rank, sort_value, name_digest


def normalize_backup_retention_policy(policy: object) -> Dict[str, object]:
    """Validate and canonicalize the deliberately narrow backup policy."""

    if not isinstance(policy, dict) or set(policy) != {"schema_version", "retention"}:
        raise ValueError(
            "backup retention policy must contain only schema_version and retention"
        )
    if policy.get("schema_version") != BACKUP_RETENTION_POLICY_SCHEMA_VERSION:
        raise ValueError(
            "backup retention policy schema_version must be "
            f"{BACKUP_RETENTION_POLICY_SCHEMA_VERSION}"
        )
    retention = policy.get("retention")
    if not isinstance(retention, dict) or set(retention) != {
        "expire_before",
        "minimum_keep",
    }:
        raise ValueError("backup retention policy retention section has an invalid shape")
    minimum_keep = retention.get("minimum_keep")
    if (
        isinstance(minimum_keep, bool)
        or not isinstance(minimum_keep, int)
        or not 1 <= minimum_keep <= MAX_BACKUP_LIST_ITEMS
    ):
        raise ValueError(
            "backup retention minimum_keep must be an integer from 1 through "
            f"{MAX_BACKUP_LIST_ITEMS}"
        )
    return {
        "schema_version": BACKUP_RETENTION_POLICY_SCHEMA_VERSION,
        "retention": {
            "expire_before": _aware_timestamp(
                retention.get("expire_before"), "backup retention expire_before"
            ),
            "minimum_keep": minimum_keep,
        },
    }


def build_backup_retention_plan(
    parent_dir: Path,
    policy: object,
    limit: int = MAX_BACKUP_LIST_ITEMS,
) -> Dict[str, object]:
    """Return a bounded, read-only plan for expiring old valid backups."""

    _validate_backup_list_limit(limit)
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
        "expire_before": normalized["retention"]["expire_before"],
        "minimum_keep": normalized["retention"]["minimum_keep"],
        "inventory": inventory["window"],
        "candidates": [],
        "preserved": [],
    }
    if inventory["window"]["truncated"]:
        return {
            **base,
            "status": "blocked",
            "blocking_reasons": ["inventory_truncated"],
            "summary": {
                "valid_backups": None,
                "invalid_backups": None,
                "eligible_backups": None,
                "eligible_bytes": None,
                "preserved_backups": None,
                "preserved_bytes": None,
            },
        }

    expire_before = str(normalized["retention"]["expire_before"])
    minimum_keep = int(normalized["retention"]["minimum_keep"])
    valid = [item for item in inventory["backups"] if item["status"] == "valid"]
    valid_newest_first = sorted(
        valid,
        key=lambda item: (
            _aware_timestamp(item["created_at"], "backup created_at"),
            str(item["name"]),
        ),
        reverse=True,
    )
    protected_names = {str(item["name"]) for item in valid_newest_first[:minimum_keep]}
    candidates = []
    preserved = []
    for item in sorted(
        inventory["backups"],
        key=lambda value: (str(value["created_at"]), str(value["name"])),
    ):
        name = str(item["name"])
        entry = {
            "name": name,
            "status": str(item["status"]),
            "created_at": str(item["created_at"]),
            "total_bytes": int(item["total_bytes"]),
        }
        if item["status"] != "valid":
            entry["reason"] = "invalid_backup"
            preserved.append(entry)
            continue
        created_at = _aware_timestamp(item["created_at"], "backup created_at")
        if name in protected_names:
            entry["reason"] = "minimum_keep"
            preserved.append(entry)
        elif created_at < expire_before:
            entry["reason"] = "expired_beyond_minimum_keep"
            candidates.append(entry)
        else:
            entry["reason"] = "newer_than_expire_before"
            preserved.append(entry)

    return {
        **base,
        "status": "ready",
        "blocking_reasons": [],
        "summary": {
            "valid_backups": len(valid),
            "invalid_backups": len(inventory["backups"]) - len(valid),
            "eligible_backups": len(candidates),
            "eligible_bytes": sum(item["total_bytes"] for item in candidates),
            "preserved_backups": len(preserved),
            "preserved_bytes": sum(item["total_bytes"] for item in preserved),
        },
        "candidates": candidates,
        "preserved": preserved,
    }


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
    inventory = dict(plan["inventory"])
    inventory.pop("backups", None)
    summary = dict(plan["summary"])
    return {
        "schema_version": REMOTE_BACKUP_RETENTION_PLAN_SCHEMA_VERSION,
        "status": str(plan["status"]),
        "storage": "filesystem",
        "policy_sha256": str(plan["policy_sha256"]),
        "expire_before": str(plan["expire_before"]),
        "minimum_keep": int(plan["minimum_keep"]),
        "inventory": {
            "max_items": int(inventory["max_items"]),
            "returned": int(inventory["returned"]),
            "truncated": bool(inventory["truncated"]),
        },
        "summary": {
            "valid_backups": summary["valid_backups"],
            "invalid_backups": summary["invalid_backups"],
            "eligible_backups": summary["eligible_backups"],
            "eligible_bytes": summary["eligible_bytes"],
            "preserved_backups": summary["preserved_backups"],
            "preserved_bytes": summary["preserved_bytes"],
        },
        "blocking_reasons": [
            str(reason) for reason in plan.get("blocking_reasons", [])
        ],
    }


def restore_state_backup(backup_dir: Path, state_dir: Path, *, require_clean_run_audit: bool = False) -> Dict[str, object]:
    """Restore a verified backup atomically into a destination that does not exist."""

    if not isinstance(require_clean_run_audit, bool):
        raise ValueError("require_clean_run_audit must be a boolean")
    backup = _existing_directory(backup_dir, "backup directory")
    manifest = _verify_backup_directory(backup)
    if require_clean_run_audit and manifest["state_layout_version"] not in VERSIONED_LAYOUTS:
        raise ValueError("restore run audit check requires current SQLite layout; destination not published")
    destination = new_output_path(state_dir, "restore state directory")
    if _is_within(destination, backup):
        raise ValueError("restore state directory must be outside the backup directory")
    with _publish_backup_directory(destination, "restore state directory", "restore") as staging:
        for entry in manifest["files"]:
            relative = PurePosixPath(str(entry["path"]))
            target = staging.joinpath(*relative.parts)
            _make_owner_only_parents(staging, relative)
            try:
                _copy_backup_member(backup, relative, int(entry["size_bytes"]), target)
                _verify_backup_member(staging, relative, entry)
            except ValueError as error:
                raise ValueError("backup file changed during restore") from error
        _validate_runtime_state(
            staging,
            expected_layout=str(manifest["state_layout_version"]),
        )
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
        _safe_relative_path(path, expected_prefix="workflows", expected_suffix=".json")
        if path == previous_path:
            continue
        if len(checksum) != 64 or any(char not in "0123456789abcdef" for char in checksum):
            raise ValueError("workflow record has an invalid checksum")
        previous_path = path
        yield path, checksum


def _validate_workflow_artifact(
    source_root: Path,
    relative_path: str,
    expected_checksum: str,
    *, copy_to: Path = None,
):
    relative = _safe_relative_path(
        relative_path, expected_prefix="workflows", expected_suffix=".json"
    )
    source = source_root.joinpath(*relative.parts)
    _require_regular_no_symlink(source, "workflow artifact")
    _require_no_symlink_components(source_root, relative)
    try:
        raw = read_workflow_artifact_bytes(source)
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("workflow artifact is not valid UTF-8 JSON") from error
    if canonical_json_checksum(payload) != expected_checksum:
        raise ValueError("workflow artifact checksum does not match control state")
    if copy_to is not None:
        _make_owner_only_parents(copy_to, relative)
        target = copy_to.joinpath(*relative.parts)
        target.write_bytes(raw)
        target.chmod(0o600)


def _copy_state_layout_marker(source_root: Path, target_root: Path) -> None:
    target = target_root / STATE_LAYOUT_MARKER
    target.write_bytes(read_state_layout_marker_bytes(source_root / STATE_LAYOUT_MARKER))
    target.chmod(0o600)


def _manifest_entries(root: Path) -> List[Dict[str, object]]:
    databases = database_names(inspect_state_layout(root))
    paths = [root / name for name in databases]
    if (root / STATE_LAYOUT_MARKER).exists():
        paths.append(root / STATE_LAYOUT_MARKER)
    paths.extend(sorted((root / "workflows").rglob("*.json")) if (root / "workflows").exists() else [])
    entries = []
    for path in paths:
        relative = path.relative_to(root).as_posix()
        entries.append(
            {
                "path": relative,
                "kind": (
                    "sqlite"
                    if relative in databases
                    else "state_layout"
                    if relative == STATE_LAYOUT_MARKER
                    else "workflow_artifact"
                ),
                "size_bytes": path.stat().st_size,
                "sha256": _file_checksum(path),
            }
        )
    return sorted(entries, key=lambda entry: str(entry["path"]))


def _verify_backup_directory(backup: Path) -> Dict[str, object]:
    manifest = _read_backup_manifest(backup)
    declared = {}
    database_paths = set()
    workflow_paths = set()
    state_layout_paths = set()
    for entry in manifest["files"]:
        relative = _validate_file_entry(entry)
        path_text = relative.as_posix()
        if relative in declared:
            raise ValueError("backup manifest contains duplicate paths")
        declared[relative] = entry
        if entry["kind"] == "sqlite":
            database_paths.add(path_text)
        elif entry["kind"] == "workflow_artifact":
            workflow_paths.add(path_text)
        else:
            state_layout_paths.add(path_text)
    if database_paths != set(database_names(manifest["state_layout_version"])):
        raise ValueError("backup manifest database files do not match its layout")
    if len(workflow_paths) != manifest["workflow_artifact_count"]:
        raise ValueError("backup workflow artifact count does not match manifest")
    expected_layout_paths = (
        {STATE_LAYOUT_MARKER}
        if manifest["state_layout_version"] in VERSIONED_LAYOUTS
        else set()
    )
    if state_layout_paths != expected_layout_paths:
        raise ValueError("backup state layout marker does not match manifest")
    _verify_backup_tree(backup, declared)
    for relative, entry in declared.items():
        _verify_backup_member(backup, relative, entry)
    _validate_runtime_state(
        backup,
        expected_artifacts=workflow_paths,
        expected_layout=str(manifest["state_layout_version"]),
    )
    if manifest["scheduler_database_synthesized"]:
        _require_empty_synthesized_scheduler(backup / "scheduler.sqlite3")
    return manifest


@contextmanager
def _open_backup_directory(path, parent_fd=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, dir_fd=parent_fd)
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


def _inventory_fingerprint(backup):
    manifest = _read_backup_manifest(backup)
    declared = [_validate_file_entry(entry) for entry in manifest["files"]]
    identities = []
    _verify_backup_tree(backup, declared, identities=identities)
    digest = hashlib.sha256()
    for record in sorted(identities):
        digest.update(json.dumps(record, ensure_ascii=True).encode())
    return digest.digest()


@lru_cache(maxsize=128)
def _verified_inventory_summary(backup, fingerprint):
    summary = _backup_inventory_summary(_verify_backup_directory(backup))
    if _inventory_fingerprint(backup) != fingerprint:
        raise ValueError("backup changed during inventory verification")
    return summary


def _inventory_verified_summary(backup):
    return _verified_inventory_summary(backup, _inventory_fingerprint(backup))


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
                _require_owner_only_directory(backup, "backup directory")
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


def _verify_backup_member(backup: Path, relative: PurePosixPath, entry: Dict[str, object]) -> None:
    digest = hashlib.sha256()
    _stream_backup_member(backup, relative, int(entry["size_bytes"]), digest.update)
    if digest.hexdigest() != entry["sha256"]:
        raise ValueError(f"backup file checksum mismatch: {relative}")


def _copy_backup_member(backup: Path, relative: PurePosixPath, size: int, target: Path) -> None:
    with target.open("xb") as handle:
        _stream_backup_member(backup, relative, size, handle.write)
    target.chmod(0o600)


def _validate_manifest_shape(manifest: object) -> None:
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("backup manifest has an invalid shape")
    if manifest.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise ValueError(f"backup schema_version must be {BACKUP_SCHEMA_VERSION}")
    if manifest.get("state_layout_version") not in (*VERSIONED_LAYOUTS, LEGACY_STATE_LAYOUT_VERSION):
        raise ValueError("backup state_layout_version is unsupported")
    if manifest.get("storage") != "sqlite":
        raise ValueError("backup storage must be sqlite")
    if type(manifest.get("database_count")) is not int or manifest["database_count"] != len(database_names(manifest["state_layout_version"])):
        raise ValueError("backup database_count does not match the layout")
    if type(manifest.get("workflow_artifact_count")) is not int or manifest["workflow_artifact_count"] < 0:
        raise ValueError("backup workflow_artifact_count must be a non-negative integer")
    if manifest.get("scheduler_leases_cleared") is not True:
        raise ValueError("backup must declare cleared scheduler leases")
    if type(manifest.get("scheduler_database_synthesized")) is not bool:
        raise ValueError("backup scheduler_database_synthesized must be a boolean")
    if (
        manifest.get("state_layout_version") in VERSIONED_LAYOUTS
        and manifest["scheduler_database_synthesized"]
    ):
        raise ValueError("current-layout backup cannot claim a synthesized scheduler database")
    if not isinstance(manifest.get("files"), list):
        raise ValueError("backup files must be a list")
    _aware_timestamp(manifest.get("created_at"), "backup created_at")


def _validate_file_entry(entry: object) -> PurePosixPath:
    if not isinstance(entry, dict) or set(entry) != _FILE_KEYS:
        raise ValueError("backup file entry has an invalid shape")
    path = entry.get("path")
    kind = entry.get("kind")
    if kind == "sqlite":
        relative = _safe_relative_path(path)
        if relative.as_posix() not in (*_DATABASES, UNIFIED_DATABASE):
            raise ValueError("unsafe backup path")
    elif kind == "workflow_artifact":
        relative = _safe_relative_path(
            path, expected_prefix="workflows", expected_suffix=".json"
        )
    elif kind == "state_layout":
        relative = _safe_relative_path(path)
        if relative.as_posix() != STATE_LAYOUT_MARKER:
            raise ValueError("unsafe backup path")
    else:
        raise ValueError(
            "backup file kind must be sqlite, workflow_artifact, or state_layout"
        )
    if type(entry.get("size_bytes")) is not int or entry["size_bytes"] < 0:
        raise ValueError("backup file size_bytes must be a non-negative integer")
    if kind == "workflow_artifact" and entry["size_bytes"] > MAX_WORKFLOW_ARTIFACT_BYTES:
        raise ValueError(
            f"workflow artifact exceeds {MAX_WORKFLOW_ARTIFACT_BYTES} bytes"
        )
    checksum = entry.get("sha256")
    if not isinstance(checksum, str) or len(checksum) != 64 or any(
        char not in "0123456789abcdef" for char in checksum
    ):
        raise ValueError("backup file sha256 must be a lowercase SHA-256 digest")
    return relative


def _validate_runtime_state(
    root: Path,
    expected_artifacts=None,
    expected_layout: str = CURRENT_STATE_LAYOUT_VERSION,
) -> None:
    actual_layout = inspect_state_layout(root)
    if actual_layout != expected_layout:
        raise ValueError("backup state layout marker does not match manifest")
    if actual_layout in VERSIONED_LAYOUTS:
        validate_current_state_marker(root)
    for database in database_names(actual_layout):
        _validate_database(root / database, database)
    with sqlite_connection(runtime_database(root, "scheduler.sqlite3"), mode="ro") as connection:
        leases = connection.execute("select count(*) from scheduler_leases").fetchone()
        if leases and int(leases[0]) != 0:
            raise ValueError("backup scheduler lease table must be empty")
    remaining = set(expected_artifacts) if expected_artifacts is not None else None
    with sqlite_connection(runtime_database(root, "control.sqlite3"), mode="ro") as connection:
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
        records = _iter_workflow_artifact_records(connection)
        for relative_path, expected_checksum in records:
            if remaining is not None:
                if relative_path not in remaining:
                    raise ValueError("backup workflow artifacts do not match control state")
                remaining.remove(relative_path)
            _validate_workflow_artifact(root, relative_path, expected_checksum)
    if remaining:
        raise ValueError("backup workflow artifacts do not match control state")


def _validate_database(path: Path, name: str) -> None:
    _require_regular_no_symlink(path, "SQLite database")
    try:
        with sqlite_connection(path, mode="ro") as connection:
            integrity = connection.execute("pragma integrity_check").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise ValueError(f"SQLite integrity check failed: {name}")
            if name == UNIFIED_DATABASE and connection.execute("pragma foreign_key_check").fetchone():
                raise ValueError(f"SQLite foreign key check failed: {name}")
            for domain in (_DATABASES if name == UNIFIED_DATABASE else (name,)):
                _require_tables(connection, domain)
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


def _safe_relative_path(
    value: object,
    expected_prefix: str = "",
    expected_suffix: str = "",
) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("unsafe backup path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("unsafe backup path")
    if path.as_posix() != value:
        raise ValueError("unsafe backup path")
    if expected_prefix and (not path.parts or path.parts[0] != expected_prefix):
        raise ValueError("unsafe backup path")
    if expected_prefix == "workflows":
        if len(path.parts) != 3 or any(
            not part
            or any(
                not (char.isalnum() or char in {"-", "_", "."})
                for char in part
            )
            for part in path.parts[1:]
        ):
            raise ValueError("unsafe backup path")
    if expected_suffix and not value.endswith(expected_suffix):
        raise ValueError("unsafe backup path")
    return path


def _require_no_symlink_components(root: Path, relative: PurePosixPath) -> None:
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("backup paths must not contain symbolic links")


def _require_owner_only_parent_directories(
    root: Path, relative: PurePosixPath
) -> None:
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if not current.is_dir():
            raise ValueError("backup parent path must be a directory")
        _require_owner_only_directory(current, "backup directory")


def _make_owner_only_parents(root: Path, relative: PurePosixPath) -> None:
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        current.mkdir(exist_ok=True)
        current.chmod(0o700)


def _existing_directory(path: Path, label: str) -> Path:
    value = Path(path)
    if value.is_symlink() or not value.exists() or not value.is_dir():
        raise ValueError(f"{label} must be an existing non-symlink directory")
    return value.resolve()


def _require_regular_no_symlink(path: Path, label: str) -> None:
    try:
        details = path.lstat()
    except OSError as error:
        raise ValueError(f"{label} is missing") from error
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
        raise ValueError(f"{label} must be a regular non-symlink file")


def _require_owner_only_file(path: Path, label: str) -> None:
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError(f"{label} must not be accessible by group or others")


def _require_owner_only_directory(path: Path, label: str) -> None:
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError(f"{label} must not be accessible by group or others")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _aware_timestamp(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp") from error


def _validate_backup_list_limit(limit: object) -> None:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_BACKUP_LIST_ITEMS
    ):
        raise ValueError(
            f"backup list limit must be an integer from 1 through {MAX_BACKUP_LIST_ITEMS}"
        )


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
        manifest = _read_backup_manifest(backup)
        for entry in manifest["files"]:
            _validate_file_entry(entry)
        metadata.update(_backup_inventory_summary(manifest))
        sort_key = (
            1,
            _aware_timestamp(manifest["created_at"], "backup created_at"),
            backup.name,
        )
        return metadata, sort_key
    except (OSError, ValueError):
        try:
            fallback = f"{backup.stat().st_mtime_ns:020d}"
        except OSError:
            fallback = ""
        return metadata, (0, fallback, backup.name)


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
    _require_owner_only_directory(backup, "backup directory")
    payload = _read_manifest_bytes(backup / "manifest.json")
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
    _validate_manifest_shape(manifest)
    return manifest


def _backup_inventory_summary(manifest: Dict[str, object]) -> Dict[str, object]:
    return {
        "created_at": str(manifest["created_at"]),
        "state_layout_version": str(manifest["state_layout_version"]),
        "workflow_artifact_count": int(manifest["workflow_artifact_count"]),
        "file_count": len(manifest["files"]),
        "total_bytes": sum(int(entry["size_bytes"]) for entry in manifest["files"]),
    }


def _state_summary(status: str, manifest: Dict[str, object]):
    return {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "state_layout_version": str(manifest["state_layout_version"]),
        "status": status,
        "database_count": int(manifest["database_count"]),
        "workflow_artifact_count": int(manifest["workflow_artifact_count"]),
        "scheduler_database_synthesized": bool(
            manifest["scheduler_database_synthesized"]
        ),
        "file_count": len(manifest["files"]),
        "total_bytes": sum(int(entry["size_bytes"]) for entry in manifest["files"]),
    }
