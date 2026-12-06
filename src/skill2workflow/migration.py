"""Copy-on-write upgrade path for self-hosted SQLite state."""

from __future__ import annotations

import sqlite3
import shutil
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Dict

from .security.safe_io import new_output_path
from ._directory_publish import publish_directory
from .backup import (
    create_state_backup,
    inspect_state_backup_readiness,
    restore_state_backup,
    verify_state_backup,
)
from .persistence import schema
from .state_layout import (
    CURRENT_STATE_LAYOUT_VERSION,
    LEGACY_STATE_LAYOUT_VERSION,
    SPLIT_STATE_LAYOUT_VERSION,
    UNIFIED_DATABASE,
    STATE_LAYOUT_MARKER,
    inspect_state_layout,
    write_state_layout_marker,
)


UPGRADE_EVIDENCE_SCHEMA_VERSION = "skill2workflow-state-upgrade-0.1.0"


def inspect_state_upgrade(
    state_dir: Path,
    now_epoch: float = None,
) -> Dict[str, object]:
    """Return a compact, read-only upgrade decision for one state directory."""

    source = _existing_directory(state_dir, "state directory")
    layout = inspect_state_layout(source)
    if layout == CURRENT_STATE_LAYOUT_VERSION:
        status = "current"
    elif layout in (LEGACY_STATE_LAYOUT_VERSION, SPLIT_STATE_LAYOUT_VERSION):
        status = "upgrade_required"
    else:
        raise ValueError("state upgrade requires initialized SQLite state")
    readiness = inspect_state_backup_readiness(source, now_epoch=now_epoch)
    return {
        "schema_version": UPGRADE_EVIDENCE_SCHEMA_VERSION,
        "status": status,
        "source_layout_version": layout,
        "target_layout_version": CURRENT_STATE_LAYOUT_VERSION,
        "strategy": "copy_on_write",
        "source_preserved": True,
        "preupgrade_backup_required": True,
        "database_count": int(readiness["database_count"]),
        "workflow_artifact_count": int(readiness["workflow_artifact_count"]),
        "scheduler_database_synthesized": bool(
            readiness["scheduler_database_synthesized"]
        ),
    }


def upgrade_state(
    state_dir: Path,
    output_dir: Path,
    backup_dir: Path,
    now_epoch: float = None,
) -> Dict[str, object]:
    """Back up legacy state and atomically publish an upgraded copy."""

    source = _existing_directory(state_dir, "state directory")
    plan = inspect_state_upgrade(source, now_epoch=now_epoch)
    if plan["status"] == "current":
        raise ValueError("state layout is already current; no upgrade is required")
    output = new_output_path(output_dir, "upgrade output directory")
    backup = new_output_path(backup_dir, "pre-upgrade backup directory")
    if _is_within(output, source) or _is_within(backup, source):
        raise ValueError("upgrade output and backup directories must be outside the source state")
    if _is_within(output, backup) or _is_within(backup, output):
        raise ValueError("upgrade output and backup directories must be separate")

    backup_summary = create_state_backup(source, backup, now_epoch=now_epoch)
    if backup_summary["state_layout_version"] != plan["source_layout_version"]:
        raise ValueError("source layout changed during state upgrade")
    verify_state_backup(backup)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.upgrade-", dir=str(output.parent))
    )
    staging_root.chmod(0o700)
    upgraded = staging_root / "state"
    verification_backup = staging_root / "verification-backup"
    completed = False
    try:
        split = staging_root / "split"
        restore_state_backup(backup, split)
        _merge_split_state(split, upgraded)
        current_backup = create_state_backup(upgraded, verification_backup)
        if current_backup["state_layout_version"] != CURRENT_STATE_LAYOUT_VERSION:
            raise ValueError("upgraded state did not reach the current layout")
        verify_state_backup(verification_backup)
        shutil.rmtree(verification_backup)
        publish_directory(upgraded, output, "upgrade output directory")
        completed = True
    finally:
        if staging_root.exists():
            try:
                shutil.rmtree(staging_root)
            except OSError:
                # The output rename is the commit point. A private staging cleanup
                # failure must not turn a published upgrade into ambiguous failure.
                pass

    if not completed:
        raise ValueError("state upgrade did not publish an output directory")
    return {
        "schema_version": UPGRADE_EVIDENCE_SCHEMA_VERSION,
        "status": "upgraded",
        "source_layout_version": plan["source_layout_version"],
        "target_layout_version": CURRENT_STATE_LAYOUT_VERSION,
        "strategy": "copy_on_write",
        "source_preserved": True,
        "preupgrade_backup_status": "valid",
        "database_count": int(backup_summary["database_count"]),
        "workflow_artifact_count": int(backup_summary["workflow_artifact_count"]),
        "scheduler_database_synthesized": bool(
            backup_summary["scheduler_database_synthesized"]
        ),
    }


def _merge_split_state(split: Path, unified: Path) -> None:
    """Import rows into the shipped schema, executing no DDL from the source."""
    from .schedules import RecurringScheduleStore
    from .storage import SqliteControlStore, SqliteRunStore, upgrade_run_checkpoints

    if not (split / STATE_LAYOUT_MARKER).exists():
        write_state_layout_marker(split, layout=SPLIT_STATE_LAYOUT_VERSION)
    write_state_layout_marker(unified, service_initialized=True, layout=CURRENT_STATE_LAYOUT_VERSION)
    if (split / "workflows").exists():
        (split / "workflows").rename(unified / "workflows")

    # Complete derived indexes and hash-chain backfills in the private copy.
    # Initializing the new file independently establishes trusted table DDL.
    for directory in (split, unified):
        SqliteControlStore(directory)
        SqliteRunStore(directory)
        RecurringScheduleStore(directory)

    with closing(sqlite3.connect(unified / UNIFIED_DATABASE, uri=True)) as db, db:
        db.execute("pragma foreign_keys=on")
        for name in ("control", "runs", "scheduler"):
            db.execute(f"attach database ? as {name}", ((split / (name + ".sqlite3")).as_uri() + "?mode=ro",))
        db.execute("begin immediate")
        db.execute("pragma defer_foreign_keys=on")
        schema.install(db, schema.JOBS + schema.NOTIFICATIONS)
        allowed = schema.table_names(db)
        transferred = set()
        for domain in ("control", "runs", "scheduler"):
            names = set(schema.table_names(db, catalog=domain))
            if names.difference(allowed) or names.intersection(transferred):
                raise ValueError("unrecognized or conflicting source table in state upgrade")
            for table in allowed:
                if table not in names or table == "sqlite_sequence":
                    continue
                columns = schema.column_names(db, table)
                projection = schema.column_projection(columns, schema.column_names(db, table, catalog=domain))
                transferred.add(table)
                db.execute(f'delete from main."{table}"')
                db.execute(f'insert into main."{table}" ({projection}) select {projection} from {domain}."{table}"')
            if "sqlite_sequence" in names:
                for table, sequence in db.execute(f"select name, seq from {domain}.sqlite_sequence"):
                    if table not in transferred:
                        raise ValueError("unrecognized AUTOINCREMENT table in state upgrade")
                    db.execute("delete from main.sqlite_sequence where name=?", (table,))
                    db.execute("insert into main.sqlite_sequence(name,seq) values(?,?)", (table, sequence))
        # Normalize only after comparing the independent historical event
        # projection to each full checkpoint. Never discard divergent evidence.
        upgrade_run_checkpoints(db)
        if db.execute("pragma main.foreign_key_check").fetchone() is not None:
            raise ValueError("state upgrade found a broken foreign key")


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
