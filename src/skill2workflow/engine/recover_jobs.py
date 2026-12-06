"""Recover an expired worker job using only durable run and execution evidence."""

import json

from ..storage import (_cancel_state, _decode_sqlite_run_state, _encode_sqlite_trigger_response,
                       _interrupt_state, _upsert_sqlite_state)
from ..triggers import trigger_request_fingerprint, trigger_response
from .checkpoints import child_ids, replayable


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
        error = {"status_code": 409, "message": "execution interrupted; review the run before retrying"}
        db.execute("update worker_jobs set owner=null,lease_until=null,status=?,request_json=?,error_json=? where job_id=?",
                   (status, json.dumps(request), json.dumps(error) if status == "uncertain" else None, key))


def repair_trigger(control, state, payload):
    original = payload["trigger"]
    trigger = {**original, "idempotency_version": original["version"], "version": payload["pinned_version"]}
    response = trigger_response(trigger, state)
    if not trigger["idempotency_key"]:
        return response
    fingerprint = trigger_request_fingerprint(trigger)
    with control.executor.store._connection() as runs:
        bound = runs.execute("select run_id from trigger_run_bindings where request_fingerprint=?", (fingerprint,)).fetchone()
        if not bound or bound[0] != state["run_id"]:
            raise ValueError("recovered trigger lost its original run binding")
    with control.store._connection() as db:
        db.execute("begin immediate")
        guard = control.executor._current_execution_guard()
        if guard:
            guard()
        params = (trigger["workflow_id"], original["version"], trigger["idempotency_key"], fingerprint)
        row = db.execute("select status,response_json from trigger_idempotency where workflow_id=? and workflow_version=? "
                         "and idempotency_key=? and request_fingerprint=?", params).fetchone()
        if row is None:
            raise ValueError("recovered trigger lost its idempotency claim")
        if row[0] == "completed":
            return json.loads(row[1])
        db.execute("update trigger_idempotency set status='completed',response_json=?,updated_at=datetime('now') "
                   "where workflow_id=? and workflow_version=? and idempotency_key=? and request_fingerprint=?",
                   (_encode_sqlite_trigger_response(response), *params))
    return response
