"""Guarded continuations for durable interrupted and waiting executions."""

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4


active_job = ContextVar("workflow_job_id", default="")
branch_workers = ContextVar("workflow_branch_workers", default=None)


@contextmanager
def job_scope(job_id, workers):
    token = active_job.set(job_id)
    branch_token = branch_workers.set(workers)
    try:
        yield
    finally:
        branch_workers.reset(branch_token)
        active_job.reset(token)


def child_ids(state):
    execution = state["execution"]
    yield from execution.get("group", {}).get("children", [])
    yield from (item["run_id"] for item in execution.get("compensations", []))


def replayable_tree(executor, state):
    if not replayable(state):
        return False
    for child_id in child_ids(state):
        try:
            child = executor.get_run(child_id)
        except FileNotFoundError:
            continue
        if child["status"] in ("created", "running") or child["status"] == "interrupted" and not replayable_tree(executor, child):
            return False
    return True


def replayable(state):
    if state["workflow"].get("schema_version") != "0.3.0" or state["execution"].get("recovery") == "uncertain":
        return False
    node = next((n for n in state["workflow"]["nodes"] if n["id"] == state["current_node"]), {})
    if node.get("type") != "tool_call":
        return bool(node)
    return node.get("side_effect") in ("none", "idempotent")


@contextmanager
def claim(executor, state, *, checkpoint=False):
    if not executor.execution_owner or not hasattr(executor.store, "_connection"):
        raise ValueError("durable continuation requires an owned SQLite executor")
    run_id = state["run_id"]
    ticket = "execution_" + uuid4().hex
    guard = executor._current_execution_guard()
    executor.store.claim_execution(run_id, executor.execution_owner, ticket, expected_state=state,
                                  execution_guard=guard, checkpoint=checkpoint)
    token = executor._execution_ids.set({**(executor._execution_ids.get() or {}), run_id: ticket})
    try:
        yield
    finally:
        executor._execution_ids.reset(token)


def resume_checkpoint(executor, state):
    if state["status"] != "interrupted":
        raise ValueError("run has no interrupted checkpoint")
    if not replayable_tree(executor, state):
        raise ValueError("checkpoint has an uncertain side effect")
    with claim(executor, state, checkpoint=True):
        state["status"] = "running"
        state["execution"].pop("recovery", None)
        executor._event(state, "checkpoint_resumed", state["current_node"])
        executor._save(state)
        if state["execution"].get("compensations"):
            state["status"] = "failed"
            executor._save(state)
            return state
        return executor._drive(state)


def compensate(executor, state):
    from ..storage import ExecutionFencedError
    nodes = executor._node_map(state["workflow"])
    flow = state["execution"]
    if flow.get("depth", 0) >= 16 or flow.get("compensation_finished"):
        return
    ledger = flow.get("compensations")
    if ledger is None:
        ledger = [{"node": e["node_id"], "run_id": "run_" + uuid4().hex[:12]}
                  for e in reversed(state["events"]) if e["type"] == "node_completed"
                  and nodes.get(e["node_id"], {}).get("compensation")]
        if not ledger:
            return
        flow["compensations"] = ledger
    state["status"] = "running"
    executor._save(state)
    for step in ledger:
        if state["status"] == "cancelled":
            return
        if "status" in step:
            continue
        node_id = step["node"]
        reference = nodes[node_id]["compensation"]
        try:
            try:
                child = executor.get_run(step["run_id"])
            except FileNotFoundError:
                workflow = executor.resolve_child_workflow(reference["workflow_id"], reference["version"])
                from ..input_schema import validate_trigger_input
                inputs = state["context"].get("input", {})
                validate_trigger_input(workflow.get("input_schema"), inputs)
                child = executor.run(workflow, {"input": inputs, "compensating_node": node_id},
                                     assigned_run_id=step["run_id"], branch_execution={
                                         "parent_run_id": state["run_id"], "depth": flow.get("depth", 0) + 1})
            if child["status"] == "interrupted" and replayable(child):
                child = executor.resume_from_checkpoint(step["run_id"])
            step["status"] = "completed" if child["status"] == "completed" else "uncertain"
        except ExecutionFencedError:
            raise
        except (ValueError, FileNotFoundError):
            step["status"] = "failed"
        executor._event(state, "compensation_" + step["status"], node_id, {"child_run_id": step["run_id"]})
        executor._save(state)
        if step["status"] != "completed":
            break
    flow["compensation_finished"] = True
    if state["status"] != "cancelled":
        state["status"] = "failed"
