"""Structured fan-out with durable child identifiers and a single join decision."""

import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context

from ..decisions import data_context, predicate_context
from ..domain.dsl import MAX_DAG_CONCURRENCY
from ..domain.graph import child_routes
from ..domain.expr import condition_matches
from ..domain.pointers import lookup, tokens
from ..storage import ExecutionFencedError
from .checkpoints import scheduled_timer

GROUPS = {"parallel", "for_each", "sub_workflow"}


class BranchWorkers(ThreadPoolExecutor):
    """A worker joining its children can execute them without waiting for another slot."""

    def __init__(self, capacity):
        self.slots = threading.BoundedSemaphore(capacity)
        self.local = threading.local()
        super().__init__(max_workers=capacity, thread_name_prefix="workflow-branch",
                         initializer=self._enter_worker)

    def _enter_worker(self):
        self.local.active = True

    def submit(self, fn, /, *args, **kwargs):
        self.slots.acquire()
        return self._submit_reserved(fn, *args, **kwargs)

    def _submit_reserved(self, fn, *args, **kwargs):
        try:
            future = super().submit(fn, *args, **kwargs)
        except BaseException:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        return future

    def group(self, count, limit, invoke):
        indices = iter(range(count))
        lock = threading.Lock()
        results = [None] * count

        def consume():
            while True:
                with lock:
                    index = next(indices, None)
                if index is None:
                    return
                results[index] = copy_context().run(invoke, index)

        worker_count = min(limit, count)
        if not getattr(self.local, "active", False):
            _blocking(_drain(worker_count, consume, self))
            return results

        # This branch already owns a slot. Claim only immediately available
        # peers so saturated nested joins always have a worker to run children.
        peers = []
        try:
            for _ in range(1, worker_count):
                if not self.slots.acquire(blocking=False):
                    break
                peers.append(self._submit_reserved(copy_context().run, consume))
            consume()
        finally:
            wait(peers)
        for peer in peers:
            peer.result()
        return results


def run_branches(starts, limit, invoke):
    from .checkpoints import branch_workers

    pool = branch_workers.get()
    if pool is not None:
        return pool.group(len(starts), limit, invoke)
    with BranchWorkers(MAX_DAG_CONCURRENCY) as pool:
        token = branch_workers.set(pool)
        try:
            return pool.group(len(starts), limit, invoke)
        finally:
            branch_workers.reset(token)


def _blocking(coro):
    # The synchronous public executor may be used from an existing ASGI loop.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(copy_context().run, asyncio.run, coro).result()


async def _drain(worker_count, consume, pool):
    loop = asyncio.get_running_loop()
    workers = [loop.run_in_executor(pool, copy_context().run, consume) for _ in range(worker_count)]
    # A failure must not release the join while an admitted sibling still runs.
    for outcome in await asyncio.gather(*workers, return_exceptions=True):
        if isinstance(outcome, BaseException):
            raise outcome


def fail(executor, state, code):
    return executor._fail_run(state, state["current_node"], code, code.replace("_", " "))


def execute_group(executor, state, node, *, keep_wait=False):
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
        children = run_branches(starts, node.get("max_concurrency", 16), invoke)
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
    elif waiting_children := [child for child in children if child["status"] == "waiting"]:
        state["status"] = "waiting"
        if not keep_wait or not _same_group_wait(state, waiting_children):
            _publish_group_wait(executor, state, waiting_children)
        refresh_group_timer(state, waiting_children)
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
    cursor.pop("wait", None)
    executor._event(state, "node_completed" if label == "next" else "node_failed", key)
    if not executor._transition(state, target, label):
        return state
    executor._save(state)
    return None


def _same_group_wait(state, children):
    from ..control_plane import _current_waiting_sequence
    execution = state["execution"]
    frame = execution["group"]
    previous = execution.get("wait")
    for child in children:
        if child["run_id"] == frame.get("waiting_child"):
            child_wait = child["execution"].get("wait", {})
            if previous is not None:
                return child_wait.get("sequence") == previous["child_sequence"]
            return not child_wait and _current_waiting_sequence(child) == frame.get("waiting_sequence")
    return False


def _publish_group_wait(executor, state, children):
    from ..control_plane import _current_waiting_sequence
    node_id = state["current_node"]
    execution = state["execution"]
    frame = execution["group"]
    waiting = children[0]
    if all(child["execution"].get("wait", {}).get("kind") == "timer" for child in children):
        waiting = min(children, key=lambda child: child["execution"]["wait"]["due_at"])
    frame["waiting_child"] = waiting["run_id"]
    if child_wait := waiting["execution"].get("wait"):
        frame.pop("waiting_sequence", None)
        wait = {**child_wait, "child_run_id": waiting["run_id"], "child_sequence": child_wait["sequence"],
                "sequence": len(state["events"]) + 1}
        execution["wait"] = wait
        executor._event(state, "child_waiting", node_id, wait)
    else:
        execution.pop("wait", None)
        frame["waiting_sequence"] = _current_waiting_sequence(waiting)
        executor._event(state, "human_gate_waiting", node_id, {"child_run_id": waiting["run_id"]})


def refresh_group_timer(state, children):
    """Track one earliest descendant timer while keeping the operator's current visit."""
    execution = state["execution"]
    frame = execution["group"]
    visible = execution.get("wait", {})
    timers = ((child["run_id"], timer) for child in children if (timer := scheduled_timer(child["execution"])))
    child_id, timer = min(timers, key=lambda entry: entry[1]["due_at"], default=(None, None))
    if timer is None or (visible.get("kind") == "timer" and visible["due_at"] <= timer["due_at"]):
        frame.pop("timer", None)
        return
    target = {"child_run_id": child_id, "child_sequence": timer["sequence"], "due_at": timer["due_at"]}
    armed = frame.get("timer", {})
    if any(armed.get(key) != value for key, value in target.items()):
        # Internal Timer jobs may share the root with a public gate or signal.
        # A negative sequence never collides with a public event ordinal.
        sequence = execution.get("background_timer_sequence", 0) - 1
        execution["background_timer_sequence"] = sequence
        frame["timer"] = {**target, "kind": "timer", "sequence": sequence}
