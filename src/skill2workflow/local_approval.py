"""Lease-owned execution for an explicitly reviewed offline SQLite decision."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .control_plane import LocalControlPlane, _current_waiting_sequence, normalize_expected_waiting_sequence
from .schedules import SchedulerLeaseError, _ManualSchedulerLease, _SchedulerLease
from .storage import SqliteRunStore, read_existing_run_state


def _check_selected_requests(state, approved):
    from .gate_preview import GateHttpRequestBlocked, require_gate_http_ready

    try:
        context = state["context"]
        if not isinstance(context, dict):
            raise ValueError("invalid saved context")
        require_gate_http_ready(state["workflow"], state, approved=approved, saved_input=context.get("input", {}))
    except GateHttpRequestBlocked as error:
        raise ValueError(f"Decision not submitted: {error}") from None
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("Decision not submitted: cannot check the selected branch from the saved run") from None


def resume_reviewed_sqlite_run(
    state_dir: Path,
    run_id: str,
    *,
    approved: bool,
    expected_waiting_sequence: int,
    credential_provider_factory: Callable[[], object],
    require_ready_http_request: bool = False,
):
    """Arbitrate with the service and other cooperating local decisions."""
    sequence = normalize_expected_waiting_sequence(expected_waiting_sequence)
    if not isinstance(approved, bool):
        raise ValueError("approved must be a boolean")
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
        checked_state = None
        if require_ready_http_request:
            checked_state = read_existing_run_state(state_dir, "sqlite", run_id, reject_duplicates=True)
            # An old gate may repair an already committed audit batch, never
            # recheck another gate, load credentials for it, or decide it.
            if _current_waiting_sequence(checked_state) == sequence:
                _check_selected_requests(checked_state, approved)
                keeper.ensure_owned()
                credentials = credential_provider_factory()
            else:
                credentials = None
        else:
            credentials = credential_provider_factory()
        control = LocalControlPlane(
            state_dir, storage="sqlite", credential_provider=credentials,
            execution_owner=lease.owner_id, execution_guard=keeper.ensure_owned,
        )
        keeper.ensure_owned()
        decision_started = True
        if checked_state is None:
            result = control.resume_published_run(run_id, approved=approved, expected_waiting_sequence=sequence)
        else:
            result = control._resume_published_snapshot(run_id, checked_state, approved, sequence)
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
