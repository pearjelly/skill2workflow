"""Bounded run/audit scans over authenticated pages or local SQLite snapshots."""

from contextlib import ExitStack
from itertools import islice
from pathlib import Path
import sqlite3
import stat
import time

from .state_layout import runtime_database
from ._sqlite_access import sqlite_connection
from .control_plane import (
    LocalControlPlane, MAX_RUN_AUDIT_PAGE_ITEMS, build_run_audit_page, run_audit_page_cursor, run_audit_page_position,
)
from .state_layout import STATE_LAYOUT_MARKER, validate_current_state_marker
from .storage import SqliteControlStore, SqliteRunStore, _sqlite_read_snapshot


RUN_AUDIT_SCAN_SCHEMA_VERSION = "skill2workflow-run-audit-scan-0.1.0"
DEFAULT_RUN_AUDIT_SCAN_PAGES = 32
MAX_RUN_AUDIT_SCAN_PAGES = 100
MAX_LIVE_RUN_AUDIT_BATCHES = 100


def _validate_scan_options(max_items, max_pages, cursor):
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_RUN_AUDIT_SCAN_PAGES:
        raise ValueError("run audit scan max_pages must be an integer from 1 through 100")
    run_audit_page_position(max_items, cursor)


def scan_run_audit_pages(read_page, *, max_items=MAX_RUN_AUDIT_PAGE_ITEMS,
                         max_pages=DEFAULT_RUN_AUDIT_SCAN_PAGES, cursor=""):
    _validate_scan_options(max_items, max_pages, cursor)
    counts = dict.fromkeys(("checked_runs", "attention_runs", "missing_events", "duplicate_events", "unexpected_events"), 0)
    progress = (counts, 0, cursor or None, None)
    stop_reason = "page_limit"
    try:
        for _ in range(max_pages):
            counts, pages, next_cursor, first_attention = progress
            try:
                page = read_page(max_items=max_items, cursor=next_cursor or "")
            except (ValueError, OSError, sqlite3.Error):
                stop_reason = "page_unavailable"
                break
            new_counts = {key: count + page["summary"][key] for key, count in counts.items()}
            if first_attention is None and page["summary"]["attention_runs"]:
                first_attention = next(run["run_id"] for run in page["runs"] if run["status"] == "attention")
            # Commit counts and the cursor together even if SIGINT arrives.
            progress = (new_counts, pages + 1, page["window"]["next_cursor"], first_attention)
            if progress[2] is None:
                break
    except KeyboardInterrupt:
        stop_reason = "interrupted"

    counts, pages, next_cursor, first_attention = progress
    status = "incomplete"
    if pages and next_cursor is None:
        stop_reason = "end"
        status = "attention" if counts["attention_runs"] else "clean"
    return {
        "schema_version": RUN_AUDIT_SCAN_SCHEMA_VERSION,
        "status": status,
        "summary": counts,
        "first_attention_run_id": first_attention,
        "window": {"max_pages": max_pages, "pages_checked": pages,
                   "started_from_cursor": bool(cursor), "stop_reason": stop_reason, "next_cursor": next_cursor},
    }


class _RunAuditScanRefusal(ValueError):
    pass


def scan_offline_run_audit(state_dir: Path, *, max_items=MAX_RUN_AUDIT_PAGE_ITEMS,
                           max_pages=DEFAULT_RUN_AUDIT_SCAN_PAGES, cursor=""):
    """Check an existing stopped workspace without initialization or a lease."""
    _validate_scan_options(max_items, max_pages, cursor)

    def evaluate(runs, control):
        def read_page(**options):
            return build_run_audit_page(
                lambda limit, **position: SqliteRunStore._read_run_audit_page(runs, limit, **position),
                lambda run_ids: SqliteControlStore._audit_event_type_counts(control, run_ids),
                **options,
            )

        return scan_run_audit_pages(read_page, max_items=max_items, max_pages=max_pages, cursor=cursor)

    return _with_offline_audit_snapshots(state_dir, evaluate)


def _audit_coverage_batches(runs, control):
    after_run_id = ""
    while True:
        summaries, events, has_more = SqliteRunStore._read_run_audit_page(
            runs, MAX_RUN_AUDIT_PAGE_ITEMS, after_run_id=after_run_id,
        )
        if has_more and not summaries:
            raise ValueError("run audit coverage did not advance")
        for row in summaries:
            run_id = row["run_id"]
            run_audit_page_cursor(run_id)
            if run_id <= after_run_id:
                raise ValueError("run audit coverage did not advance")
            after_run_id = run_id
        counts, _ = LocalControlPlane._compare_run_audit(
            summaries, events, include_details=False,
            read_audit_counts=lambda ids: SqliteControlStore._audit_event_type_counts(control, ids),
        )
        yield counts, has_more
        if not has_more:
            return


def check_clean_offline_run_audit(state_dir: Path) -> bool:
    """Require complete run-to-audit coverage in bounded batches, with no report rows."""
    def evaluate(runs, control):
        total = runs.execute("select count(*) from runs").fetchone()[0]
        checked = 0
        for counts, _ in _audit_coverage_batches(runs, control):
            if counts["attention_runs"]:
                return False
            checked += counts["checked_runs"]
        if checked != total:
            raise ValueError("run audit coverage is incomplete")
        return True

    return _with_offline_audit_snapshots(state_dir, evaluate)


def live_audit_coverage(runs, control):
    """Read bounded counts from one pinned relational snapshot per store."""
    if runs.execute("select 1 from runs where run_id is null or run_id = '' limit 1").fetchone():
        raise ValueError("run audit coverage is incomplete")
    checked = attention = 0
    status = "incomplete"
    for counts, has_more in islice(_audit_coverage_batches(runs, control), MAX_LIVE_RUN_AUDIT_BATCHES):
        checked += counts["checked_runs"]
        attention += counts["attention_runs"]
        if not has_more:
            status = "attention" if attention else "clean"
    return {"status": status, "checked_runs": checked, "attention_runs": attention}


def scan_live_run_audit(state_dir: Path, *, expected_identity: tuple[int, int]) -> dict:
    """Summarize coverage on an authenticated local workspace, without a lease or cursor."""
    if expected_identity is None:
        raise ValueError("configured workspace identity unavailable")
    return _with_run_audit_snapshots(state_dir, live_audit_coverage, stopped=False, expected_identity=expected_identity)


def _with_offline_audit_snapshots(state_dir: Path, evaluate):
    return _with_run_audit_snapshots(state_dir, evaluate, stopped=True)


def _with_run_audit_snapshots(state_dir: Path, evaluate, *, stopped: bool, expected_identity=None):
    root = Path(state_dir)
    paths = tuple(dict.fromkeys(runtime_database(root, name) for name in
                                ("runs.sqlite3", "control.sqlite3", "scheduler.sqlite3")))
    changed = ("offline run audit state changed during scan; stop writers and restart the scan" if stopped
               else "live run audit state changed during scan")

    def identities():
        return (_identity(root, stat.S_ISDIR), *(_identity(path, stat.S_ISREG)
                 for path in (root / STATE_LAYOUT_MARKER, *paths)))

    try:
        before = identities()
        if not stopped and before[0] != expected_identity:
            raise _RunAuditScanRefusal(changed)
        validate_current_state_marker(root)
        with ExitStack() as stack:
            # A live scheduler renews its lease independently. Watch the
            # identity of its database, not its data_version; the scan only
            # draws evidence from the run and control databases.
            connections = tuple(stack.enter_context(sqlite_connection(path, mode="ro"))
                                for path in (paths if stopped else paths[:2]))
            runs = connections[0]
            unified = len(paths) == 1
            control = runs if unified else connections[1]
            scheduler = connections[-1]
            versions = _data_versions(connections)
            if identities() != before:
                raise _RunAuditScanRefusal(changed)
            if stopped and _has_active_lease(scheduler):
                raise _RunAuditScanRefusal("offline run audit scan requires stopped state; active scheduler lease found")

            with _sqlite_read_snapshot(runs), _sqlite_read_snapshot(control):
                result = evaluate(runs, control)
            # Compare each connection's own version after leaving its snapshot.
            # An observed commit invalidates even a partial report and its cursor.
            if ((stopped and _has_active_lease(scheduler)) or _data_versions(connections) != versions
                    or identities() != before):
                raise _RunAuditScanRefusal(changed)
            return result
    except _RunAuditScanRefusal:
        raise
    except (OSError, ValueError, sqlite3.Error):
        mode = "offline" if stopped else "live"
        raise ValueError(f"{mode} run audit scan unavailable; check existing SQLite state") from None


def _identity(path, accepts_mode):
    details = path.lstat()
    if not accepts_mode(details.st_mode) or not details.st_ino:
        raise ValueError("invalid offline scan path")
    return details.st_dev, details.st_ino


def _data_versions(connections):
    return tuple(connection.execute("pragma data_version").fetchone()[0] for connection in connections)


def _has_active_lease(scheduler):
    return scheduler.execute("select 1 from scheduler_leases where expires_at > ? limit 1", (time.time(),)).fetchone() is not None
