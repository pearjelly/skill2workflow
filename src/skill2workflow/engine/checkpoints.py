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


def scheduled_timer(execution):
    """Return the next timer an execution can deliver independently of its public wait."""
    background = execution.get("group", {}).get("timer")
    wait = execution.get("wait", {})
    return background or (wait if wait.get("kind") == "timer" else None)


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


def claim(executor, state, *, checkpoint=False):
    if not executor.execution_owner or not hasattr(executor.store, "_connection"):
        raise ValueError("durable continuation requires an owned SQLite executor")
    return executor._execution_claim(state, checkpoint=checkpoint)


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


def _branch_steps(executor, state, child_ids, depth):
    steps = []
    for child_id in child_ids:
        try:
            child = executor.get_run(child_id)
        except FileNotFoundError:
            # A persisted group can fail before every child has been admitted.
            continue
        if child["execution"].get("parent_run_id") != state["run_id"]:
            raise ValueError("compensation branch is not owned by the parent run")
        # A failed child owns its own compensation. An interrupted child can
        # have an unknown outcome and is never replayed from the parent.
        if child["status"] == "completed":
            steps.extend(_compensable_steps(executor, child, depth + 1))
    return sorted(steps, reverse=True)


def _compensable_steps(executor, state, depth=0):
    if depth >= 16:
        return
    group = state["execution"].get("group", {})
    yield from _branch_steps(executor, state, group.get("children", ()), depth)
    nodes = executor._node_map(state["workflow"])
    events = state["events"]
    for sequence in reversed(range(len(events))):
        event = events[sequence]
        node_id, kind = event["node_id"], event["type"]
        if kind == "node_completed" and nodes.get(node_id, {}).get("compensation"):
            yield event["timestamp"], state["run_id"], sequence, node_id
        if kind in ("node_completed", "node_failed"):
            result = state["node_results"].get(node_id, {})
            yield from _branch_steps(executor, state, result.get("child_run_ids", ()), depth)


def compensate(executor, state):
    from ..storage import ExecutionFencedError
    flow = state["execution"]
    if flow.get("depth", 0) >= 16 or flow.get("compensation_finished"):
        return
    ledger = flow.get("compensations")
    if ledger is None:
        ledger = [{"node": node, "run_id": "run_" + uuid4().hex[:12], "source_run_id": origin}
                  for _, origin, _, node in _compensable_steps(executor, state)]
        if not ledger:
            return
        flow["compensations"] = ledger
    state["status"] = "running"
    executor._save(state)
    for step in ledger:
        if state["status"] == "cancelled":
            return
        if step.get("status") == "completed":
            continue
        if "status" in step:
            break
        node_id = step["node"]
        try:
            try:
                child = executor.get_run(step["run_id"])
            except FileNotFoundError:
                origin = step.get("source_run_id", state["run_id"])
                source = state if origin == state["run_id"] else executor.get_run(origin)
                reference = executor._node_map(source["workflow"])[node_id]["compensation"]
                workflow = executor.resolve_child_workflow(reference["workflow_id"], reference["version"])
                from ..input_schema import validate_trigger_input
                inputs = source["context"].get("input", {})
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
