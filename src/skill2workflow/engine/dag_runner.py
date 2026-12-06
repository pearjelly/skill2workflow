"""Structured fan-out with durable child identifiers and a single join decision."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from ..decisions import data_context, predicate_context
from ..domain.graph import child_routes
from ..domain.dsl import MAX_DAG_CONCURRENCY
from ..domain.expr import condition_matches, valid_data_pointer
from ..domain.pointers import lookup, tokens
from ..storage import ExecutionFencedError

GROUPS = {"parallel", "for_each", "sub_workflow"}


def entries(node):
    return [target for _, target in child_routes(node)]


def validate_dag(workflow, nodes, successors, edges):
    issues = []

    def issue(index, field, code):
        issues.append({"code": code, "message": "invalid DAG " + field, "severity": "error", "path": ["nodes", index, field]})

    for index, node in enumerate(workflow["nodes"]):
        key = node.get("type")
        if "form_schema" in node or "quorum" in node:
            from ..input_schema import validate_input_schema_contract
            if key != "human_gate":
                issue(index, "type", "form_gate_required")
            if "form_schema" in node:
                issues.extend(validate_input_schema_contract(node["form_schema"], ["nodes", index, "form_schema"]))
            if "quorum" in node:
                rule = node["quorum"]
                actors = rule.get("approvers") if isinstance(rule, dict) else None
                if (not isinstance(actors, list) or not 1 <= len(actors) <= 128 or
                        any(not isinstance(actor, str) or not 1 <= len(actor) <= 128 for actor in actors)
                        or len(set(actors)) != len(actors) or set(rule) != {"approvers", "required"}
                        or type(rule["required"]) is not int or not 1 <= rule["required"] <= len(actors)):
                    issue(index, "quorum", "gate_quorum_invalid")
        if key == "wait_signal" and (not isinstance(node.get("signal"), str) or not 1 <= len(node["signal"]) <= 128):
            issue(index, "signal", "invalid_signal")
        if key == "timer" and (type(node.get("delay_ms")) is not int or not 0 <= node["delay_ms"] <= 31536000000):
            issue(index, "delay_ms", "invalid_timer")
        if node.get("side_effect", "unknown") not in ("none", "idempotent", "unknown"):
            issue(index, "side_effect", "invalid_side_effect")
        for field, reference in (("workflow_id", node if key == "sub_workflow" else None),
                                 ("compensation", node.get("compensation"))):
            if reference is not None and (not isinstance(reference, dict) or any(
                not isinstance(reference.get(k), str) or not reference[k] for k in ("workflow_id", "version")
            )):
                issue(index, field, "workflow_reference_invalid")
        if key not in ("parallel", "for_each"):
            continue
        limit = node.get("max_concurrency", 16 if key == "parallel" else None)
        if type(limit) is not int or not 1 <= limit <= MAX_DAG_CONCURRENCY:
            issue(index, "max_concurrency", "dag_concurrency_invalid")
        targets = entries(node)
        if key == "for_each":
            if not valid_data_pointer(node.get("items")):
                issue(index, "items", "for_each_pointer_invalid")
            bound = node.get("max_items")
            if type(bound) is not int or not 1 <= bound <= 1024:
                issue(index, "max_items", "for_each_limit_invalid")
        elif (not isinstance(node.get("branches"), list) or len(targets) != len(node["branches"])
              or len(set(targets)) != len(targets) or len(targets) > 64):
            issue(index, "branches", "parallel_branches_invalid")
        visited = set()
        join = node.get("on_success")
        for entry in targets:
            pending, branch = [entry], set()
            while pending:
                current = pending.pop()
                if current == join or current in branch:
                    continue
                branch.add(current)
                if current not in nodes or nodes[current]["type"] == "end":
                    issue(index, "branches" if key == "parallel" else "body", "dag_join_unreachable")
                    break
                if nodes[current]["type"] != "failure":
                    pending.extend(successors[current])
            branch = {n for n in branch if n in nodes and nodes[n]["type"] != "failure"}
            if visited.intersection(branch):
                issue(index, "branches", "dag_branches_overlap")
            visited.update(branch)
        if not targets or any(t not in nodes or t == join for t in targets):
            issue(index, "branches" if key == "parallel" else "body", "dag_entry_invalid")
        if any((node["id"], target) not in edges for target in targets):
            issue(index, "branches" if key == "parallel" else "body", "transition_edge_missing")
    return issues


def _blocking(coro):
    # The synchronous public executor may be used from an existing ASGI loop.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(copy_context().run, asyncio.run, coro).result()


async def _drain(count, limit, invoke, pool):
    ready = asyncio.Queue()
    for index in range(count):
        ready.put_nowait(index)
    outcomes = [None] * count
    loop = asyncio.get_running_loop()

    async def worker():
        while not ready.empty():
            index = ready.get_nowait()
            outcomes[index] = await loop.run_in_executor(pool, copy_context().run, invoke, index)

    tasks = [asyncio.create_task(worker()) for _ in range(min(limit, count))]
    # Every admitted branch must settle before the join can admit successors.
    errors = await asyncio.gather(*tasks, return_exceptions=True)
    for error in errors:
        if isinstance(error, BaseException):
            raise error
    return outcomes


def fail(executor, state, code):
    state.update(status="failed", error_code=code, error=code.replace("_", " "))
    executor._clear_execution_window(state)
    executor._clear_workflow_window(state)
    executor._event(state, "run_failed", state["current_node"], {"error_code": code})
    executor._save(state)
    return state


def execute_group(executor, state, node):
    from .checkpoints import branch_workers
    key, kind = node["id"], node["type"]
    cursor = state["execution"]
    if cursor.get("depth", 0) >= 16:
        return fail(executor, state, "sub_workflow_depth")
    items = None
    if kind == "for_each":
        parts = tokens(node["items"])
        source = data_context(state, parts[1:2] if parts[0] == "nodes" else (), detached=False)
        items = lookup(source, node["items"])
        if not isinstance(items, list) or len(items) > node["max_items"]:
            return fail(executor, state, "for_each_limit")
        starts = [node["body"]] * len(items)
    elif kind == "parallel":
        starts = node["branches"]
    else:
        starts = [None]
    frame = cursor.get("group")
    if frame is None:
        frame = {"node_id": key, "children": ["run_" + uuid.uuid4().hex[:12] for _ in starts]}
        cursor["group"] = frame
        executor._event(state, "node_started", key)
        executor._save(state)
    if frame["node_id"] != key or len(frame["children"]) != len(starts):
        return fail(executor, state, "dag_checkpoint_invalid")
    if kind == "sub_workflow":
        try:
            workflow = executor.resolve_child_workflow(node["workflow_id"], node["version"])
        except (ValueError, FileNotFoundError):
            return fail(executor, state, "dag_child_unavailable")
    else:
        workflow = state["workflow"]
        graph = executor._graph_for(workflow)
        if starts:
            for port, target in child_routes(node):
                for condition in graph.conditions(key, target, port):
                    if not condition_matches(condition, predicate_context(state, [condition])):
                        return fail(executor, state, "guard_denied")

    upstream = data_context(state, detached=False)["nodes"] if kind != "sub_workflow" else {}

    def invoke(index):
        child_id = frame["children"][index]
        try:
            child = executor.get_run(child_id)
            if child["status"] == "interrupted":
                from .checkpoints import replayable
                if replayable(child):
                    return executor.resume_from_checkpoint(child_id)
            return child
        except FileNotFoundError:
            pass
        executor._ensure_execution_active(state)
        if executor.store.cancellation_requested(state["run_id"]):
            return {"status": "cancelled"}
        context = dict(state["context"])
        if items is not None:
            context["input"] = {**context.get("input", {}), "item": items[index], "index": index}
        spec = {"parent_run_id": state["run_id"], "ancestors": [state["run_id"], *cursor.get("ancestors", [])],
                "depth": cursor.get("depth", 0) + 1}
        if kind != "sub_workflow":
            spec.update(stop_at=node["on_success"], upstream=upstream)
        deadlines = [cursor[k] for k in ("parent_deadline_at", "workflow_deadline_at", "deadline_at", "node_deadline_at")
                     if cursor.get(k)]
        if deadlines:
            from datetime import datetime
            spec["parent_deadline_at"] = min(deadlines, key=datetime.fromisoformat)
        if kind == "sub_workflow":
            from ..input_schema import validate_trigger_input
            validate_trigger_input(workflow.get("input_schema"), context.get("input", {}))
        return executor.run(workflow, context, assigned_run_id=child_id, branch_execution=spec,
                            entry=starts[index] or workflow["entry"])

    try:
        # Nested groups need independent workers while their parent branches wait at the join.
        pool = None if cursor.get("depth", 0) else branch_workers.get()
        children = _blocking(_drain(len(starts), node.get("max_concurrency", 16), invoke, pool))
    except ExecutionFencedError:
        raise
    except (FileNotFoundError, ValueError):
        return fail(executor, state, "dag_child_unavailable")
    cancelled = executor._cancel_if_requested(state)
    if cancelled is not None:
        return cancelled
    timed_out = executor._fail_if_expired(state)
    if timed_out is not None:
        return timed_out
    if any(child["status"] in ("failed", "cancelled", "interrupted") for child in children):
        if node.get("on_failure"):
            target = node["on_failure"]
            label = "failure"
        else:
            return fail(executor, state, "dag_child_failed")
    elif waiting := next((child for child in children if child["status"] == "waiting"), None):
        frame["waiting_child"] = waiting["run_id"]
        state["status"] = "waiting"
        child_wait = waiting["execution"].get("wait")
        if child_wait:
            wait = {**child_wait, "child_run_id": waiting["run_id"], "child_sequence": child_wait["sequence"],
                    "sequence": len(state["events"]) + 1}
            cursor["wait"] = wait
            executor._event(state, "child_waiting", key, wait)
        else:
            from ..control_plane import _current_waiting_sequence
            frame["waiting_sequence"] = _current_waiting_sequence(waiting)
            executor._event(state, "human_gate_waiting", key, {"child_run_id": waiting["run_id"]})
        executor._save(state)
        return state
    elif any(child["status"] != "completed" for child in children):
        return fail(executor, state, "dag_child_uncertain")
    else:
        target, label = node["on_success"], "next"
    results = []
    for child in children:
        results.append({n: result.get("output") for n, result in child["node_results"].items() if "output" in result})
        if kind == "parallel":
            state["node_results"].update(child["node_results"])
    state["node_results"][key] = {"status": "completed" if label == "next" else "failed", "execution": "enforced",
                                  "output": results, "child_run_ids": frame["children"], "timestamp": executor._now()}
    del cursor["group"]
    executor._event(state, "node_completed" if label == "next" else "node_failed", key)
    if not executor._transition(state, target, label):
        return state
    executor._save(state)
    return None
