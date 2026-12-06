"""Recover an expired worker job using only durable run and execution evidence."""

import json

from ..storage import (_cancel_state, _decode_sqlite_run_state, _interrupt_state, _read_checkpoint, _upsert_sqlite_state)
from .checkpoints import child_ids, replayable, scheduled_timer


def _fence_tree(db, run_id, job_id):
    row = db.execute("select state_json from runs where run_id=?", (run_id,)).fetchone()
    if row is None:
        return None
    state = _decode_sqlite_run_state(row[0], db)
    if state["status"] not in ("created", "running", "interrupted"):
        return state
    if state["execution"].get("job_id") != job_id:
        return None
    children = [_fence_tree(db, key, job_id) for key in child_ids(state)]
    unknown = any(child and child["status"] == "interrupted" and not replayable(child) for child in children)
    if state["status"] != "interrupted":
        cancelled = db.execute("select 1 from run_cancellations where run_id=?", (run_id,)).fetchone()
        state = _cancel_state(state) if cancelled else _interrupt_state(state)
        if unknown and not cancelled:
            state["execution"]["recovery"] = "uncertain"
        _upsert_sqlite_state(db, state)
        db.execute("update run_executions set status=?, updated_at=datetime('now') where run_id=? and status='active'",
                   ("released" if cancelled else "interrupted", run_id))
        if cancelled:
            db.execute("update run_cancellations set status='applied',applied_at=datetime('now') where run_id=?", (run_id,))
    elif unknown:
        state["execution"]["recovery"] = "uncertain"
        _upsert_sqlite_state(db, state)
    return state


def _unconsumed_timer(db, run_id, sequence):
    """Prove each visit, down to the actual timer, while holding the workspace writer."""
    parent = None
    for _ in range(17):  # A group can create children up to depth 16.
        if type(sequence) is not int or sequence == 0:
            return False
        busy = db.execute("""select 1 from run_executions where run_id=? and status!='released'
                             union all select 1 from run_cancellations where run_id=?""", (run_id, run_id)).fetchone()
        if busy:
            return False
        try:
            state = _read_checkpoint(db, run_id)
            execution = state["execution"]
            wait = scheduled_timer(execution)
            if (state["status"] != "waiting" or execution.get("parent_run_id") != parent or not wait
                    or wait.get("kind") != "timer" or wait.get("sequence") != sequence):
                return False
            child = wait.get("child_run_id")
            if child is None:
                if execution.get("group") or not 0 < sequence <= len(state["events"]):
                    return False
                event = state["events"][sequence - 1]
                return (event["type"] == "timer_waiting" and event["node_id"] == state["current_node"]
                        and event["sequence"] == sequence and event["due_at"] == wait["due_at"])
            if not isinstance(child, str) or child not in execution["group"]["children"]:
                return False
            parent, run_id, sequence = run_id, child, wait["child_sequence"]
        except (AttributeError, FileNotFoundError, KeyError, TypeError, ValueError):
            return False
    return False


def recover_expired(db, epoch):
    db.execute("update worker_jobs set status='queued',owner=null,lease_until=null where status='leased' and lease_until<=?",
               (epoch,))
    jobs = db.execute("select job_id,run_id,operation,request_json from worker_jobs "
                      "where status='running' and lease_until<=? limit 100", (epoch,)).fetchall()
    for key, run_id, operation, raw in jobs:
        status = "uncertain"
        request = json.loads(raw)
        # A trigger owns the run allocation. A resume, signal, or timer operates
        # on another command's run and cannot reclaim arbitrary work on it.
        if operation == "trigger":
            state = _fence_tree(db, run_id, key)
            if state and (state["status"] in ("waiting", "completed", "failed", "cancelled")
                          or state["status"] == "interrupted" and replayable(state)):
                request["_checkpoint_recovery"] = True
                status = "queued"
        elif operation == "timer" and _unconsumed_timer(db, run_id, request.get("sequence")):
            status = "queued"
        error = {"status_code": 409, "message": "execution interrupted; review the run before retrying"}
        db.execute("update worker_jobs set owner=null,lease_until=null,status=?,request_json=?,error_json=? where job_id=?",
                   (status, json.dumps(request), json.dumps(error) if status == "uncertain" else None, key))
