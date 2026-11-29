"""Lease-owned execution for an explicitly reviewed offline SQLite decision."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .control_plane import LocalControlPlane, normalize_expected_waiting_sequence
from .schedules import SchedulerLeaseError, _ManualSchedulerLease, _SchedulerLease
from .storage import SqliteRunStore


def resume_reviewed_sqlite_run(
    state_dir: Path,
    run_id: str,
    *,
    approved: bool,
    expected_waiting_sequence: int,
    credential_provider_factory: Callable[[], object],
):
    """Arbitrate with the service and other cooperating local decisions."""
    sequence = normalize_expected_waiting_sequence(expected_waiting_sequence)
    try:
        # Guarded approval is an operation on an existing database. Do not
        # initialize state or touch credentials when the state path is wrong.
        SqliteRunStore(state_dir, read_only=True)
        lease = _SchedulerLease(state_dir, lease_seconds=60)
        acquired = lease.try_acquire()
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError("local approval unavailable; check the existing SQLite state and scheduler lease") from None
    if not acquired:
        raise ValueError(
            "local approval requires exclusive access; wait for the current local operation "
            "or use service-approval-review when the service is running"
        )

    keeper = _ManualSchedulerLease(lease, None, purpose="local approval")
    complete = False
    decision_started = False
    try:
        keeper.start()
        keeper.ensure_owned()
        control = LocalControlPlane(
            state_dir, storage="sqlite", credential_provider=credential_provider_factory(),
            execution_owner=lease.owner_id, execution_guard=keeper.ensure_owned,
        )
        keeper.ensure_owned()
        decision_started = True
        result = control.resume_published_run(run_id, approved=approved, expected_waiting_sequence=sequence)
        keeper.ensure_owned()
        complete = True
        return result
    except (SchedulerLeaseError, OSError, sqlite3.Error):
        if decision_started:
            raise ValueError("local approval outcome unconfirmed; add --outcome-only to the original command "
                             "to inspect the recorded decision before retrying") from None
        raise ValueError("local approval unavailable before the decision was submitted") from None
    finally:
        keeper.stop()
        try:
            lease.release()
        except (OSError, sqlite3.Error):
            if complete:
                raise ValueError("local approval returned but lease release could not be confirmed; "
                                 "add --outcome-only to the original command to inspect the recorded decision") from None
