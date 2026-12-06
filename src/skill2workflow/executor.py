"""Durable local Workflow DSL executor."""

from __future__ import annotations

import copy
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple, Optional, Mapping

from ._deadlines import DEADLINES, MAX_ACTIVE_TIMEOUT_MS, MAX_NODE_TIMEOUT_MS, MAX_WORKFLOW_TIMEOUT_MS, milliseconds, policy_timeout
from ._visit_limit import VISIT_LIMIT_CODE
from .connectors import (
    BUILTIN_CONNECTOR_IDS,
    EXTERNAL_CONNECTOR_DURABLE_FAILURE,
    ConnectorExecutionError,
    ConnectorCancelled,
    ConnectorRuntime,
    connector_ref,
)
from .storage import ExecutionFencedError, MAX_WORKFLOW_DEADLINE_SWEEP_RUNS, create_run_store
from .retry_policy import effective_retry_policy
from .decisions import data_context, evaluate_decision, predicate_context
from .domain.expr import condition_matches
from .domain.graph import WorkflowGraph

from .models import RunState, Workflow

# External connector results keep their immediate runtime contract, but the
# executor must not persist arbitrary provider/business strings.  This is a
# deliberately small vocabulary shared by the checked-in connector fixtures.
# Unknown fields are dropped at the durable boundary; connector authors can
# still expose value-free presence flags and bounded key-name lists.
_EXTERNAL_METADATA_STRING_VALUES = {
    "operation": frozenset({"create_task"}),
    "mode": frozenset({"dry_run", "live"}),
    "provider_status": frozenset(
        {
            "live_disabled",
            "validation_failed",
            "credential_failed",
            "authorization_failed",
            "permission_denied",
            "rate_limited",
            "resource_not_found",
            "idempotency_conflict",
            "provider_unavailable",
            "timeout",
            "malformed_response",
            "completed",
        }
    ),
    "credential_status": frozenset({"skipped", "resolved", "failed"}),
    "input_mapping_status": frozenset({"applied", "skipped", "not_applied"}),
}
_EXTERNAL_METADATA_BOOLEAN_KEYS = frozenset(
    {
        "task_title_present",
        "task_description_present",
        "assignee_present",
        "due_at_present",
        "idempotency_key_present",
        "lark_task_id_present",
        "provider_payload_constructed",
        "credential_resolution_attempted",
        "network_called",
    }
)
_EXTERNAL_METADATA_LIST_KEYS = frozenset(
    {"body_keys", "received_input_keys", "credential_handles", "input_mapping_keys"}
)
_EXTERNAL_METADATA_MAX_LIST_ITEMS = 32
_EXTERNAL_METADATA_MAX_NAME_BYTES = 128
_EXTERNAL_CREDENTIAL_STATUSES = frozenset({"skipped", "resolved", "failed"})


def _safe_external_metadata_name(value: object) -> str:
    """Return one bounded identifier suitable for durable metadata, or empty."""

    if not isinstance(value, str):
        return ""
    candidate = value
    if not candidate or len(candidate.encode("utf-8")) > _EXTERNAL_METADATA_MAX_NAME_BYTES:
        return ""
    if not all(
        character.isalnum() or character in {"_", ".", ":", "-"}
        for character in candidate
    ):
        return ""
    return candidate


def _safe_external_metadata_names(value: object) -> List[str]:
    if not isinstance(value, list):
        return []
    names = {
        name
        for name in (_safe_external_metadata_name(item) for item in value)
        if name
    }
    return sorted(names)[:_EXTERNAL_METADATA_MAX_LIST_ITEMS]


def _durable_external_metadata(
    summary: object, policy: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Project external metadata to a fixed value-free durable vocabulary."""

    if not isinstance(summary, dict) or not summary:
        return {}
    allowed_string_values = dict(_EXTERNAL_METADATA_STRING_VALUES)
    allowed_boolean_keys = set(_EXTERNAL_METADATA_BOOLEAN_KEYS)
    allowed_list_keys = set(_EXTERNAL_METADATA_LIST_KEYS)
    if isinstance(policy, dict):
        string_enums = policy.get("string_enums")
        if isinstance(string_enums, dict):
            for key, values in string_enums.items():
                if isinstance(key, str) and isinstance(values, (set, frozenset)):
                    allowed_string_values.setdefault(
                        key,
                        frozenset(
                            item for item in values if isinstance(item, str)
                        ),
                    )
        boolean_keys = policy.get("booleans")
        if isinstance(boolean_keys, (set, frozenset)):
            allowed_boolean_keys.update(
                key for key in boolean_keys if isinstance(key, str)
            )
        list_keys = policy.get("lists")
        if isinstance(list_keys, (set, frozenset)):
            allowed_list_keys.update(
                key for key in list_keys if isinstance(key, str)
            )
    normalized: Dict[str, Any] = {}
    for raw_key, value in summary.items():
        key = str(raw_key)
        allowed_values = allowed_string_values.get(key)
        if allowed_values is not None:
            if isinstance(value, str) and value in allowed_values:
                normalized[key] = value
            continue
        if key in allowed_boolean_keys:
            if isinstance(value, bool):
                normalized[key] = value
            continue
        if key in allowed_list_keys:
            normalized[key] = _safe_external_metadata_names(value)
    return normalized


def _durable_external_input_mapping(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    normalized: Dict[str, Any] = {}
    status = summary.get("status")
    if isinstance(status, str) and status in {"applied", "skipped", "not_applied"}:
        normalized["status"] = status
    if "input_keys" in summary:
        normalized["input_keys"] = _safe_external_metadata_names(summary.get("input_keys"))
    return normalized


def _durable_external_credentials(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    normalized: Dict[str, Any] = {}
    status = summary.get("status")
    if isinstance(status, str) and status in _EXTERNAL_CREDENTIAL_STATUSES:
        normalized["status"] = status
    if "handles" in summary:
        normalized["handles"] = _safe_external_metadata_names(summary.get("handles"))
    return normalized


def _durable_connector_output(
    ref: Dict[str, str], output: object, policy: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    if ref.get("id") not in BUILTIN_CONNECTOR_IDS:
        return _durable_external_metadata(output, policy)
    return copy.deepcopy(output) if isinstance(output, dict) else {}


def _external_metadata_policy(runtime: object, ref: Dict[str, str]) -> Dict[str, Any]:
    if ref.get("id") in BUILTIN_CONNECTOR_IDS:
        return {}
    provider = getattr(runtime, "external_durable_metadata_policy", None)
    if not callable(provider):
        return {}
    try:
        policy = provider(ref.get("id", ""))
    except Exception:
        return {}
    return policy if isinstance(policy, dict) else {}


class LocalExecutor:
    """Execute Workflow DSL with pluggable local run-state storage."""

    def __init__(
        self,
        state_dir: Path,
        storage: str = "sqlite",
        credential_provider=None,
        connector_runtime=None,
        execution_owner: str = "",
        clock: Optional[Callable[[], str]] = None,
        sleeper: Optional[Callable[[float], None]] = None,
        execution_guard: Optional[Callable[[], None]] = None,
    ):
        from .persistence import runtime_backend
        storage = runtime_backend(storage, state_dir)
        self.state_dir = Path(state_dir)
        self.store = create_run_store(self.state_dir, storage)
        self._storage = storage
        self.credential_provider = credential_provider
        self.connector_runtime = connector_runtime or ConnectorRuntime()
        self.execution_owner = str(execution_owner or "")
        self._execution_guard = execution_guard
        self._active_graph: ContextVar[WorkflowGraph | None] = ContextVar("active_workflow_graph", default=None)
        self._clock = clock or _now
        self._sleep = sleeper or time.sleep
        self._execution_ids: ContextVar[Optional[Dict[str, str]]] = ContextVar("skill2workflow_execution_ids", default=None)
        self._request_execution_guard: ContextVar[Optional[Callable[[], None]]] = ContextVar("skill2workflow_request_execution_guard", default=None)

    @contextmanager
    def bind_execution_guard(self, guard: Callable[[], None]):
        """Scope a service lease check to the current request."""
        token = self._request_execution_guard.set(guard)
        try:
            yield
        finally:
            self._request_execution_guard.reset(token)

    def _current_execution_guard(self):
        return self._request_execution_guard.get() or self._execution_guard

    def run(
        self, workflow: Workflow, context: Optional[Dict[str, Any]] = None, *,
        trigger_fingerprint: str = "", assigned_run_id: str = "", branch_execution=None, entry=None,
    ) -> RunState:
        workflow_meta = workflow.get("workflow", {})
        if not isinstance(workflow_meta, dict):
            workflow_meta = {}
        if context is None:
            run_context = {}
        elif isinstance(context, dict):
            run_context = copy.deepcopy(context)
        else:
            raise ValueError("run context must be a JSON object")

        state: RunState = {
            "run_id": assigned_run_id or f"run_{uuid.uuid4().hex[:12]}",
            "workflow_id": workflow_meta.get("id", "workflow"),
            "workflow_version": workflow_meta.get("version", "0.1.0"),
            "status": "created",
            "current_node": entry or workflow.get("entry", "start"),
            "context": run_context,
            "node_results": {},
            "events": [],
            "workflow": workflow,
            "execution": _execution_fields(workflow),
        }
        if workflow.get("schema_version") == "0.3.0":
            from .api.identity import current_identity
            from .engine.checkpoints import active_job
            state["execution"]["identity"] = current_identity()
            if active_job.get():
                state["execution"]["job_id"] = active_job.get()
        if branch_execution:
            state["execution"].update(branch_execution)
        self._start_workflow_window(state)
        execution_token = None
        if self.execution_owner:
            execution_id = f"execution_{uuid.uuid4().hex}"
            guard = self._current_execution_guard()
            self.store.start_execution(
                state, self.execution_owner, execution_id,
                **({"execution_guard": guard} if guard is not None else {}),
                **({"trigger_fingerprint": trigger_fingerprint} if trigger_fingerprint else {}),
            )
            execution_ids = dict(self._execution_ids.get() or {})
            execution_ids[str(state["run_id"])] = execution_id
            execution_token = self._execution_ids.set(execution_ids)
        elif trigger_fingerprint:
            self.store.start_trigger_run(state, trigger_fingerprint)
        # For a local unkeyed SQLite run, _drive immediately records the
        # initial running checkpoint before it executes any workflow nodes.
        try:
            return self._drive(state)
        finally:
            if execution_token is not None:
                self._execution_ids.reset(execution_token)

    def resolve_child_workflow(self, workflow_id, version):
        from .control_plane import LocalControlPlane
        control = LocalControlPlane(self.state_dir, storage=self._storage)
        workflow, status = control.get_workflow_with_publication_status(workflow_id, version)
        if status != "published":
            raise ValueError("sub_workflow requires an exact published version")
        return workflow

    def resume(
        self, run_id: str, approved: bool = True, *, expected_state: Optional[RunState] = None, form=None, actor_id=None
    ) -> RunState:
        if expected_state is None:
            state = self._load(run_id)
        else:
            if not isinstance(expected_state, dict) or expected_state.get("run_id") != run_id:
                raise ExecutionFencedError("execution ownership was fenced")
            # Keep the control layer's original decision target through the
            # atomic storage claim; a second load could retarget a later gate.
            state = copy.deepcopy(expected_state)
        if state["status"] != "waiting":
            raise ValueError(f"run {run_id} is not waiting")

        workflow = state["workflow"]
        node = self._node_map(workflow)[state["current_node"]]
        from .control_plane import _current_waiting_sequence
        if state["execution"].get("wait"):
            raise ValueError("run requires its matching signal or timer")
        grouped = state["execution"].get("group", {}).get("waiting_child")
        verdict = None
        if workflow.get("schema_version") == "0.3.0" and ("form_schema" in node or "quorum" in node):
            from .engine.signals import record_vote
            sequence = _current_waiting_sequence(state)
            state, decision = record_vote(self, run_id, node, sequence, actor_id, approved, form)
            if decision is None:
                return state
            approved = decision
            verdict = state["execution"]["gate_votes"][str(sequence)]
        elif form is not None and not grouped:
            raise ValueError("gate has no declared approval form")
        next_node = node.get("on_success") if approved or grouped else node.get("on_failure")
        if not isinstance(next_node, str):
            raise ValueError(f"run {run_id} cannot resume from {node['id']}")

        execution_token = None
        if self.execution_owner:
            guard = self._current_execution_guard()
            execution_id = f"execution_{uuid.uuid4().hex}"
            self.store.claim_execution(
                run_id, self.execution_owner, execution_id, expected_state=state,
                **({"execution_guard": guard} if guard is not None else {}),
            )
            execution_ids = dict(self._execution_ids.get() or {})
            execution_ids[run_id] = execution_id
            execution_token = self._execution_ids.set(execution_ids)

        try:
            result = {
                "status": "approved" if approved else "rejected",
                "title": node.get("title", node["id"]),
                "approved": approved,
                "execution": "enforced",
                "timestamp": self._now(),
            }
            if grouped:
                frame = state["execution"]["group"]
                parent_seq = _current_waiting_sequence(state)
                child_seq = frame["waiting_sequence"]
                child = self.get_run(grouped)
                if _current_waiting_sequence(child) != child_seq:
                    self._save(state)
                    raise ExecutionFencedError("child approval gate changed")
                try:
                    child = self.resume(grouped, approved, form=form, actor_id=actor_id, expected_state=child)
                except (ValueError, PermissionError):
                    self._save(state)
                    raise
                votes = child["execution"].get("gate_votes", {}).get(str(child_seq))
                if votes:
                    parent_votes = state["execution"].setdefault("gate_votes", {})
                    prior_votes = parent_votes.get(str(parent_seq), {}).get("votes", {})
                    parent_votes[str(parent_seq)] = copy.deepcopy(votes)
                    if actor_id in votes["votes"] and actor_id not in prior_votes:
                        self._event(state, "gate_vote_recorded", node["id"], {"actor_id": actor_id,
                                    "approved": approved, "waiting_sequence": parent_seq, "child_run_id": grouped})
                    if "decision" not in votes:
                        self._save(state)
                        return state
                self._event(state, "human_gate_resumed", node["id"],
                            {"approved": votes["decision"] if votes else approved, "child_run_id": grouped})
                state["status"] = "running"
                self._save(state)
                return self._drive(state)
            if verdict:
                result["output"] = {"forms": {actor: vote["form"] for actor, vote in verdict["votes"].items()},
                                    "approved": approved}
                state["context"].setdefault("approvals", {})[node["id"]] = result["output"]
            if node.get("type") == "human_gate":
                result["connector"] = connector_ref(node.get("connector") or {"id": "manual", "kind": "manual"})
            state["node_results"][node["id"]] = result
            state["events"].append(
                {
                    "type": "human_gate_resumed",
                    "execution": "enforced",
                    "node_id": node["id"],
                    "approved": approved,
                    "connector_id": "manual",
                    "connector_kind": "manual",
                    "timestamp": self._now(),
                }
            )
            state["status"] = "running"
            self._start_workflow_window(state)
            timed_out = self._fail_if_expired(state, ("workflow_timeout",))
            if timed_out is not None:
                return timed_out
            if not self._transition(state, next_node, "next" if approved else "failure"):
                return state
            self._clear_execution_window(state)
            self._save(state)
            if state["status"] == "cancelled":
                return state
            return self._drive(state)
        finally:
            if execution_token is not None:
                self._execution_ids.reset(execution_token)

    def resume_from_checkpoint(self, run_id):
        from .engine.checkpoints import resume_checkpoint
        return resume_checkpoint(self, self.get_run(run_id))

    def deliver_signal(self, run_id, signal, payload, expected_waiting_sequence):
        from .engine.signals import wake
        return wake(self, self.get_run(run_id), "wait_signal", expected_waiting_sequence,
                    signal=signal, payload=payload)

    def wake_timer(self, run_id, expected_waiting_sequence, *, now=None):
        from .engine.signals import wake
        return wake(self, self.get_run(run_id), "timer", expected_waiting_sequence, now=now)

    def cancel(self, run_id: str) -> RunState:
        """Request durable cancellation and apply it immediately when safely waiting."""

        state, _ = self.request_cancel(run_id)
        return state

    def request_cancel(self, run_id: str, *, on_request=None):
        """Return cancellation state plus whether this call created the request."""

        guard = self._current_execution_guard()
        outcome = self.store.request_cancellation(
            run_id, **({"execution_guard": guard} if guard is not None else {}),
            **({"on_request": on_request} if on_request else {}),
        )
        from .engine.io_window import cancel
        cancel((str(self.state_dir.resolve()), run_id))
        return outcome

    def list_runs(self, limit: Optional[int] = None) -> List[RunState]:
        states = self.store.list() if limit is None else self.store.list_bounded(limit)
        return [_summarize_run(state) for state in states]

    def snapshot_window(self, limit: int) -> Dict[str, Any]:
        """Return a bounded SQLite run window and aggregate status counts."""

        window = self.store.snapshot_window(limit)
        return {
            "total": window["total"],
            "status_counts": window["status_counts"],
            "items": [_summarize_run(state) for state in window["items"]],
        }

    def run_page(
        self,
        limit: int,
        *,
        before_updated_at: str = "",
        before_run_id: str = "",
        status: str = "",
        workflow_id: str = "",
    ) -> Dict[str, Any]:
        """Return one bounded filtered run page from the durable store."""

        page = self.store.run_page(
            limit,
            before_updated_at=before_updated_at,
            before_run_id=before_run_id,
            status=status,
            workflow_id=workflow_id,
        )
        page["items"] = [_summarize_run(state) for state in page["items"]]
        return page

    def get_run(self, run_id: str) -> RunState:
        return self._load(run_id)

    def get_run_summary(self, run_id: str) -> RunState:
        """Read and redact one run summary without enumerating other runs."""

        reader = getattr(self.store, "get_run_summary", None)
        if callable(reader):
            return reader(run_id)
        return _summarize_run(self._load(run_id))

    def lookup_trigger_run(self, fingerprint: str, workflow_id: str) -> Optional[RunState]:
        reader = getattr(self.store, "lookup_trigger_run", None)
        if not callable(reader):
            raise ValueError("trigger run lookup requires SQLite")
        return reader(fingerprint, workflow_id)

    def get_run_detail_projection(
        self, run_id: str, max_events: int
    ) -> Optional[RunState]:
        """Read a compact SQLite detail source without loading full state."""

        reader = getattr(self.store, "get_run_detail_projection", None)
        if callable(reader):
            return reader(run_id, max_events)
        return None

    def run_event_type_counts(self, run_ids: List[str]) -> Dict[str, Dict[str, int]]:
        """Count persisted event rows for selected runs without loading states."""

        counter = getattr(self.store, "run_event_type_counts", None)
        if not callable(counter):
            raise ValueError("run event counts are unavailable")
        return counter(run_ids)

    def count_runs(self) -> int:
        """Count durable runs without loading their state documents."""

        return self.store.count()

    def recover_interrupted_runs(self, max_items: Optional[int] = None) -> List[RunState]:
        if not self.execution_owner:
            raise ValueError("interrupted run recovery requires an execution owner")
        return self.store.recover_interrupted(
            self.execution_owner, max_items=max_items
        )

    def recover_interrupted_runs_batch(
        self, max_items: int, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[List[RunState], int]:
        if not self.execution_owner:
            raise ValueError("interrupted run recovery requires an execution owner")
        return self.store.recover_interrupted_batch(
            self.execution_owner, max_items=max_items,
            **({"write_guard": write_guard} if write_guard is not None else {}),
        )

    def iter_interrupted_runs(self, after_run_id: str = ""):
        """Stream interrupted run states for cursor-bounded reconciliation."""

        return self.store.iter_interrupted_runs(after_run_id=after_run_id)

    def expire_workflow_deadlines(
        self, now: Optional[str] = None, limit: int = MAX_WORKFLOW_DEADLINE_SWEEP_RUNS, *,
        write_guard: Optional[Callable[[], None]] = None,
    ) -> List[RunState]:
        """Expire bounded waiting runs without resuming workflow execution."""

        timestamp = self._now() if now is None else str(now)
        return self.store.expire_waiting_workflow_deadlines(
            timestamp, limit=limit, **({"write_guard": write_guard} if write_guard is not None else {}),
        )

    def list_workflow_timeout_runs(
        self, limit: int = MAX_WORKFLOW_DEADLINE_SWEEP_RUNS
    ) -> List[RunState]:
        """Return bounded terminal timeout states for audit reconciliation."""

        return self.store.list_workflow_timeout_runs(limit=limit)

    def workflow_timeout_page(self, limit: int, after_run_id: str) -> Tuple[List[str], str]:
        """Read a bounded SQLite page for historical deadline reconciliation."""

        return self.store.workflow_timeout_page(limit, after_run_id)

    def _drive(self, state: RunState) -> RunState:
        if state.get("status") == "cancelled":
            return state
        workflow = state["workflow"]
        graph = self._graph_for(workflow)
        scope = self._active_graph.set(graph)
        try:
            return self._drive_nodes(state, workflow, graph)
        finally:
            self._active_graph.reset(scope)

    def _drive_nodes(self, state, workflow, graph):
        node_map = graph.nodes
        state["status"] = "running"
        self._start_workflow_window(state)
        self._start_execution_window(state)
        self._save(state)
        if state["status"] == "cancelled":
            return state

        visit_limit = len(node_map) + 1
        for visit in range(visit_limit):
            current_id = state["current_node"]
            if state["execution"].get("stop_at") == current_id:
                state["status"] = "completed"
                self._event(state, "branch_completed", current_id)
                self._save(state)
                return state
            node = node_map[current_id]
            node_type = node.get("type")
            # Pure in-memory steps have no external effects. Poll at every
            # enforced node and at least every 16 visits within a long batch.
            if visit % 16 == 0 or _execution_kind(node) != "descriptive":
                cancelled = self._cancel_if_requested(state)
                if cancelled is not None:
                    return cancelled
            timed_out = self._fail_if_expired(state, ("workflow_timeout", "execution_timeout"))
            if timed_out is not None:
                return timed_out
            self._ensure_execution_active(state)
            self._start_node_window(state, node)
            # No new visit has started yet. Keep the result of a previous visit, if any.
            unstarted = None if current_id in state["node_results"] else {"title": node.get("title", current_id)}
            timed_out = self._fail_if_expired(state, ("node_timeout",), node_result=unstarted)
            if timed_out is not None:
                return timed_out

            if workflow.get("schema_version") == "0.3.0" and node.get("guard") is not None:
                guard = node["guard"]
                if isinstance(guard, str):
                    guard = graph.guards[guard]
                if not self._guard_allows(state, guard):
                    return state

            if workflow.get("schema_version") == "0.3.0" and node_type in {"parallel", "for_each", "sub_workflow"}:
                from .engine.dag_runner import execute_group
                stopped = execute_group(self, state, node)
                if stopped is not None:
                    return stopped
                continue

            if node_type == "end":
                state["status"] = "completed"
                self._clear_execution_window(state)
                self._clear_workflow_window(state)
                state["node_results"][current_id] = {
                    "status": "completed",
                    "title": node.get("title", current_id),
                    "timestamp": self._now(),
                }
                self._event(state, "run_completed", current_id)
                self._save(state)
                return state

            if node_type == "failure":
                state["status"] = "failed"
                self._clear_execution_window(state)
                self._clear_workflow_window(state)
                state["node_results"][current_id] = {
                    "status": "failed",
                    "title": node.get("title", current_id),
                    "timestamp": self._now(),
                }
                self._event(state, "run_failed", current_id)
                self._save(state)
                return state

            if node_type == "decision":
                self._event(state, "node_started", current_id)
                try:
                    if workflow.get("schema_version") not in ("0.2.0", "0.3.0"):
                        raise ValueError("unsupported decision version")
                    conditions = (branch["when"] for branch in node["branches"])
                    target, branch_index = evaluate_decision(node, predicate_context(state, conditions))
                    if not isinstance(target, str) or target not in node_map:
                        raise ValueError("decision target unavailable")
                except (KeyError, ValueError, TypeError):
                    state["status"] = "failed"
                    state["error"] = "decision configuration is invalid"
                    self._event(state, "run_failed", current_id)
                    self._save(state)
                    return state
                state["node_results"][current_id] = {
                    "status": "completed", "title": node.get("title", current_id),
                    "execution": "enforced", "branch_index": branch_index, "timestamp": self._now(),
                }
                self._event(state, "decision_evaluated", current_id, {"branch_index": branch_index})
                self._event(state, "node_completed", current_id)
                label = "default" if branch_index is None else f"branch_{branch_index}"
                if not self._transition(state, target, label):
                    return state
                self._save(state)
                continue

            if workflow.get("schema_version") == "0.3.0" and node_type in {"wait_signal", "timer"}:
                from .engine.signals import suspend
                return suspend(self, state, node)

            if node_type == "human_gate":
                state["status"] = "waiting"
                self._clear_execution_window(state)
                self._event(
                    state,
                    "human_gate_waiting",
                    current_id,
                    {"connector_id": "manual", "connector_kind": "manual"},
                )
                self._save(state)
                return state

            if node_type == "tool_call":
                finished = self._execute_connector_node(state, node, current_id, node_map)
                if finished is not None:
                    return finished
                continue

            self._event(state, "node_started", current_id, node=node)
            state["node_results"][current_id] = {
                "status": "completed",
                "title": node.get("title", current_id),
                "timestamp": self._now(),
            }
            self._event(state, "node_completed", current_id, node=node)

            next_node = node.get("on_success")
            if not isinstance(next_node, str) or next_node not in node_map:
                state["status"] = "failed"
                state["error"] = f"{current_id} has no valid on_success target"
                self._clear_workflow_window(state)
                self._event(state, "run_failed", current_id)
                self._save(state)
                return state

            if not self._transition(state, next_node, "next"):
                return state
            # Descriptive steps have no external effects. Their events can be
            # committed together at the next enforced boundary. The
            # last visits retain a checkpoint for fence and cancellation races.
            if (visit + 1 == visit_limit
                    or (node_type != "start" and _execution_kind(node) != "descriptive")):
                self._save(state)

        # The final visit's result and transition are already durable. The
        # current node is the *next* visit; do not start it or change its result.
        if state["status"] == "cancelled":
            return state
        cancelled = self._cancel_if_requested(state)
        if cancelled is not None:
            return cancelled
        state["status"] = "failed"
        state["error_code"] = VISIT_LIMIT_CODE
        state["error"] = "execution exceeded workflow node count"
        self._clear_execution_window(state)
        self._clear_workflow_window(state)
        self._event(state, "run_failed", state["current_node"], {"error_code": VISIT_LIMIT_CODE, "visit_limit": visit_limit})
        self._save(state)
        return state

    def _execute_connector_node(
        self,
        state: RunState,
        node: Dict[str, Any],
        current_id: str,
        node_map: Dict[str, Dict[str, Any]],
    ):
        ref = connector_ref(node.get("connector"))
        if not ref["id"]:
            state["status"] = "failed"
            state["error"] = f"{current_id} has no connector binding"
            self._clear_workflow_window(state)
            state["node_results"][current_id] = {
                "status": "failed",
                "title": node.get("title", current_id),
                "error": state["error"],
                "timestamp": self._now(),
            }
            self._event(state, "run_failed", current_id)
            self._save(state)
            return state

        workflow = state.get("workflow")
        policy = effective_retry_policy(node.get("retry"), workflow.get("policies") if isinstance(workflow, dict) else None)
        max_attempts, backoff_ms = policy["max_attempts"], policy["backoff_ms"]
        retry = state["execution"].get("retry", {})
        if not retry:
            self._event(state, "node_started", current_id, {"max_attempts": max_attempts, "backoff_ms": backoff_ms})
        last_error = retry.get("last_error", "")
        connector_result: Dict[str, Any] = {}
        attempts = 0
        recovered = False

        for attempt in range(retry.get("next_attempt", 1), max_attempts + 2):
            cancelled = self._cancel_if_requested(state)
            if cancelled is not None:
                return cancelled
            self._ensure_execution_active(state)
            attempts = attempt
            self._event(
                state,
                "connector_started",
                current_id,
                {
                    "connector_id": ref["id"],
                    "connector_kind": ref["kind"],
                    "connector_status": "running",
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                },
            )
            self._save(state)
            if state.get("status") == "cancelled":
                return state
            self._ensure_execution_active(state)
            try:
                if ref["kind"] == "agent" and state["workflow"].get("schema_version") not in ("0.2.0", "0.3.0"):
                    raise ConnectorExecutionError("agent requires Workflow DSL 0.2.0")
                from .engine.io_window import bind
                execution = state["execution"]
                deadlines = [execution[k] for k in ("deadline_at", "node_deadline_at", "workflow_deadline_at", "parent_deadline_at")
                             if execution.get(k)]
                remaining = (min(map(_parse_timestamp, deadlines)) - _parse_timestamp(self._now())).total_seconds() if deadlines else None
                ancestors = [state["run_id"], *execution.get("ancestors", [])]
                keys = [(str(self.state_dir.resolve()), key) for key in ancestors]
                with bind(keys, remaining, lambda roots=ancestors: any(self.store.cancellation_requested(key) for key in roots)):
                    connector_result = self.connector_runtime.execute_connector(
                        node, credential_provider=self.credential_provider, context=_connector_context(state, node),
                    )
            except ConnectorCancelled:
                self._event(state, "connector_cancelled", current_id, {
                    "connector_id": ref["id"], "connector_kind": ref["kind"], "connector_status": "unknown",
                    "attempt": attempt, "max_attempts": max_attempts,
                })
                cancelled = self._cancel_if_requested(state)
                if cancelled is not None:
                    return cancelled
                raise
            except ConnectorExecutionError as error:
                connector_result = {
                    "status": "failed",
                    "connector": ref,
                    "error": str(error),
                    "output": {},
                }

            attempt_result = {"title": node.get("title", current_id), "connector": ref,
                              "attempts": attempts, "max_attempts": max_attempts}
            timed_out = self._fail_if_expired(state, node_result=attempt_result)
            if timed_out is not None:
                return timed_out

            result_status = str(connector_result.get("status", "failed"))
            if result_status == "completed":
                recovered = attempt > 1
                break

            last_error = _durable_connector_failure(ref, connector_result.get("error"))
            self._event(
                state,
                "connector_failed",
                current_id,
                {
                    "connector_id": ref["id"],
                    "connector_kind": ref["kind"],
                    "connector_status": "failed",
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "error": last_error,
                },
            )
            cancelled = self._cancel_if_requested(state)
            if cancelled is not None:
                return cancelled
            if attempt <= max_attempts:
                self._event(
                    state,
                    "node_retrying",
                    current_id,
                    {
                        "attempt": attempt,
                        "next_attempt": attempt + 1,
                        "max_attempts": max_attempts,
                        "backoff_ms": backoff_ms,
                        "error": last_error,
                    },
                )
            if attempt <= max_attempts and backoff_ms and state["workflow"].get("schema_version") == "0.3.0":
                from .engine.signals import suspend
                state["execution"]["retry"] = {"next_attempt": attempt + 1, "last_error": last_error}
                return suspend(self, state, node, retry_ms=backoff_ms)
            self._save(state)
            if state.get("status") == "cancelled":
                return state
            if attempt <= max_attempts and backoff_ms:
                self._sleep(backoff_ms / 1000.0)
                cancelled = self._cancel_if_requested(state)
                if cancelled is not None:
                    return cancelled
                timed_out = self._fail_if_expired(state, node_result={**attempt_result, "backoff_ms": backoff_ms})
                if timed_out is not None:
                    return timed_out

        state["execution"].pop("retry", None)
        result_status = str(connector_result.get("status", "failed"))
        external_metadata_policy = _external_metadata_policy(
            self.connector_runtime, ref
        )
        durable_output = _durable_connector_output(
            ref,
            connector_result.get("output", {}),
            external_metadata_policy,
        )
        agent_registered = getattr(self.connector_runtime, "is_agent_connector", lambda connector_id: False)
        if (state["workflow"].get("schema_version") in ("0.2.0", "0.3.0") and ref["kind"] == "agent"
                and agent_registered(ref["id"]) and connector_result.get("agent_output_validated") is True
                and result_status == "completed"):
            durable_output = copy.deepcopy(connector_result["output"])
        mapping_summary = connector_result.get("input_mapping")
        credential_summary = connector_result.get("credentials")
        audit_summary = connector_result.get("audit")
        if ref.get("id") not in BUILTIN_CONNECTOR_IDS:
            mapping_summary = _durable_external_input_mapping(mapping_summary)
            credential_summary = _durable_external_credentials(credential_summary)
            audit_summary = _durable_external_metadata(
                audit_summary, external_metadata_policy
            )
        if ref["id"] in getattr(self.connector_runtime, "profiles", {}):
            usage = connector_result.get("usage") or {}
            audit_summary = {k: usage[k] for k in ("input_tokens", "output_tokens", "cost_microusd")
                             if type(usage.get(k)) is int and usage[k] >= 0}
        node_result = {
            "status": result_status,
            "title": node.get("title", current_id),
            "connector": (
                copy.deepcopy(ref)
                if ref.get("id") not in BUILTIN_CONNECTOR_IDS
                else copy.deepcopy(connector_result.get("connector", ref))
            ),
            "output": durable_output,
            "attempts": attempts,
            "max_attempts": max_attempts,
            "backoff_ms": backoff_ms,
            "timestamp": self._now(),
        }
        if isinstance(mapping_summary, dict) and mapping_summary:
            node_result["input_mapping"] = mapping_summary
        if isinstance(credential_summary, dict) and credential_summary:
            node_result["credentials"] = credential_summary
        if isinstance(audit_summary, dict) and audit_summary:
            node_result["audit"] = audit_summary
        if last_error:
            node_result["last_error"] = last_error
        if connector_result.get("error"):
            node_result["error"] = _durable_connector_failure(
                ref,
                connector_result.get("error"),
            )
        state["node_results"][current_id] = node_result

        if result_status == "completed":
            self._event(
                state,
                "connector_completed",
                current_id,
                {
                    "connector_id": ref["id"],
                    "connector_kind": ref["kind"],
                    "connector_status": "completed",
                    "attempt": attempts,
                    "max_attempts": max_attempts,
                    **_input_mapping_event_fields(mapping_summary),
                    **_credential_event_fields(credential_summary),
                    **_connector_audit_event_fields(audit_summary),
                },
            )
            if recovered:
                self._event(
                    state,
                    "node_recovered",
                    current_id,
                    {
                        "attempt": attempts,
                        "max_attempts": max_attempts,
                        "error": last_error,
                    },
                )
            self._event(state, "node_completed", current_id)
            next_node = node.get("on_success")
        else:
            fallback_target = node.get("on_fallback")
            self._event(
                state,
                "node_failed",
                current_id,
                {
                    "attempt": attempts,
                    "max_attempts": max_attempts,
                    "error": last_error,
                    **_input_mapping_event_fields(mapping_summary),
                    **_credential_event_fields(credential_summary),
                    **_connector_audit_event_fields(audit_summary),
                },
            )
            if isinstance(fallback_target, str) and fallback_target:
                node_result["fallback_target"] = fallback_target
                self._event(
                    state,
                    "node_fallback",
                    current_id,
                    {
                        "target": fallback_target,
                        "attempt": attempts,
                        "max_attempts": max_attempts,
                        "error": last_error,
                    },
                )
                next_node = fallback_target
            else:
                next_node = node.get("on_failure")

        cancelled = self._cancel_if_requested(state)
        if cancelled is not None:
            return cancelled

        if not isinstance(next_node, str) or next_node not in node_map:
            state["status"] = "failed"
            state["error"] = f"{current_id} has no valid connector transition target"
            self._clear_workflow_window(state)
            self._event(state, "run_failed", current_id)
            self._save(state)
            return state

        label = "next" if result_status == "completed" else "fallback" if node_result.get("fallback_target") else "failure"
        if not self._transition(state, next_node, label):
            return state
        self._save(state)
        return None

    def _guard_allows(self, state, condition):
        if condition_matches(condition, predicate_context(state, [condition])):
            return True
        state.update(status="failed", error_code="guard_denied", error="workflow guard denied the transition")
        self._clear_execution_window(state)
        self._clear_workflow_window(state)
        self._event(state, "run_failed", state["current_node"], {"error_code": "guard_denied"})
        self._save(state)
        return False

    def _transition(self, state, target, label):
        workflow = state["workflow"]
        if workflow.get("schema_version") == "0.3.0":
            for condition in self._graph_for(workflow).conditions(state["current_node"], target, label):
                if not self._guard_allows(state, condition):
                    return False
        state["current_node"] = target
        return True

    def _cancel_if_requested(self, state: RunState):
        run_id = str(state.get("run_id", ""))
        ancestors = state.get("execution", {}).get("ancestors", [])
        if not run_id or not any(self.store.cancellation_requested(key) for key in (run_id, *ancestors)):
            return None
        if str(state.get("status", "")) in {
            "completed",
            "failed",
            "cancelled",
            "interrupted",
        }:
            return None
        self._event(state, "run_cancel_requested", str(state.get("current_node", "")))
        state["status"] = "cancelled"
        self._clear_execution_window(state)
        self._clear_workflow_window(state)
        self._event(state, "run_cancelled", str(state.get("current_node", "")))
        self._save(state)
        self.store.mark_cancellation_applied(run_id)
        return state

    def _event(self, state: RunState, event_type: str, node_id: str, extra: Optional[Dict[str, Any]] = None,
               *, node=None) -> None:
        event: Dict[str, Any] = {
            "type": event_type,
            "node_id": node_id,
            "timestamp": self._now(),
        }
        if node is None:
            node = self._node_map(state["workflow"]).get(node_id)
        if node:
            event["execution"] = _execution_kind(node)
        if extra:
            event.update(extra)
        state["events"].append(event)

    def _now(self) -> str:
        return str(self._clock())

    def _start_execution_window(self, state: RunState) -> None:
        execution = _execution_window(state)
        timeout = _non_negative_int(execution.get("timeout_ms"))
        if timeout and not str(execution.get("deadline_at", "")):
            started = self._now()
            execution.update(started_at=started, deadline_at=_deadline_after(started, timeout))

    def _start_workflow_window(self, state: RunState) -> None:
        execution = _execution_window(state)
        if "workflow_timeout_ms" not in execution:
            execution["workflow_timeout_ms"] = _workflow_timeout_ms(state.get("workflow"))
        started = execution.setdefault("workflow_started_at", "")
        deadline = execution.setdefault("workflow_deadline_at", "")
        timeout = _non_negative_int(execution["workflow_timeout_ms"])
        if timeout and not str(deadline):
            started = str(started) or self._now()
            execution.update(workflow_started_at=started, workflow_deadline_at=_deadline_after(started, timeout))

    def _clear_execution_window(self, state: RunState) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return
        execution["started_at"] = ""
        execution["deadline_at"] = ""
        self._clear_node_window(state)

    @staticmethod
    def _clear_node_window(state: RunState) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return
        execution["node_timeout_ms"] = 0
        execution["node_id"] = ""
        execution["node_started_at"] = ""
        execution["node_deadline_at"] = ""

    @staticmethod
    def _clear_workflow_window(state: RunState) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return
        execution["workflow_started_at"] = ""
        execution["workflow_deadline_at"] = ""

    def _start_node_window(self, state: RunState, node: Dict[str, Any]) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            state["execution"] = execution
        node_id = str(node.get("id", state.get("current_node", "")))
        if str(execution.get("node_id", "")) == node_id:
            return
        self._clear_node_window(state)
        timeout_ms = _node_timeout_ms(node)
        execution["node_id"] = node_id
        execution["node_timeout_ms"] = timeout_ms
        if timeout_ms <= 0:
            return
        started_at = self._now()
        execution["node_started_at"] = started_at
        execution["node_deadline_at"] = _deadline_after(started_at, timeout_ms)

    def _fail_if_expired(self, state: RunState, codes=DEADLINES, *, node_result=None):
        """Commit the first expired deadline and its node evidence before releasing ownership."""
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return None
        for code in codes:
            deadline_key, budget_key, reason = DEADLINES[code]
            deadline = str(execution.get(deadline_key, ""))
            if code == "workflow_timeout" and execution.get("parent_deadline_at"):
                deadline = min(filter(None, [deadline, execution["parent_deadline_at"]]), key=_parse_timestamp)
            if not deadline:
                continue
            try:
                if _parse_timestamp(self._now()) < _parse_timestamp(deadline):
                    continue
            except ValueError:
                pass  # A malformed active deadline fails closed.
            current_id = str(state.get("current_node", ""))
            budget = _non_negative_int(execution.get(budget_key))
            state["status"] = "failed"
            state["error_code"] = code
            state["error"] = reason
            self._clear_execution_window(state)
            self._clear_workflow_window(state)
            self._event(state, "run_failed", current_id, {"error_code": code, "timeout_ms": budget})
            if node_result is not None:
                state["node_results"][current_id] = {
                    **node_result, "status": "failed", "error_code": code, "timestamp": state["events"][-1]["timestamp"],
                }
            self._save(state)
            return state
        return None

    def _save(self, state: RunState) -> None:
        if state["workflow"].get("schema_version") == "0.3.0":
            from .engine.checkpoints import active_job
            if active_job.get():
                state["execution"]["job_id"] = active_job.get()
        if state["status"] == "failed" and state["workflow"].get("schema_version") == "0.3.0":
            from .engine.checkpoints import compensate
            compensate(self, state)
        node_map = self._node_map(state["workflow"])
        for node_id, result in state.get("node_results", {}).items():
            if node_id in node_map:
                result.setdefault("execution", _execution_kind(node_map[node_id]))
        run_id = str(state.get("run_id", ""))
        execution_id = (self._execution_ids.get() or {}).get(run_id, "")
        if self.execution_owner and execution_id:
            guard = self._current_execution_guard()
            self.store.save_execution(
                state, self.execution_owner, execution_id,
                **({"execution_guard": guard} if guard is not None else {}),
            )
            return
        self.store.save(state, append_events=True)

    def _ensure_execution_active(self, state: RunState) -> None:
        run_id = str(state.get("run_id", ""))
        execution_id = (self._execution_ids.get() or {}).get(run_id, "")
        if self.execution_owner and execution_id:
            self.store.ensure_execution_active(
                run_id, self.execution_owner, execution_id
            )
            guard = self._current_execution_guard()
            if guard is not None:
                guard()

    def _load(self, run_id: str) -> RunState:
        return self.store.load(run_id)

    def _graph_for(self, workflow):
        active = self._active_graph.get()
        return active if active is not None and active.workflow is workflow else WorkflowGraph(workflow)

    def _node_map(self, workflow: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
        return self._graph_for(workflow).nodes


def _execution_fields(workflow):
    return {
        "timeout_ms": _execution_timeout_ms(workflow), "started_at": "", "deadline_at": "",
        "workflow_timeout_ms": _workflow_timeout_ms(workflow), "workflow_started_at": "", "workflow_deadline_at": "",
        "node_timeout_ms": 0, "node_id": "", "node_started_at": "", "node_deadline_at": "",
    }


def _execution_window(state):
    if not isinstance(state.get("execution"), dict):
        state["execution"] = _execution_fields(state.get("workflow"))
    return state["execution"]


def _durable_connector_failure(ref: Dict[str, str], error: object) -> str:
    """Return the value-safe error that may cross into durable run state."""

    if ref.get("id") not in BUILTIN_CONNECTOR_IDS:
        return EXTERNAL_CONNECTOR_DURABLE_FAILURE
    return str(error or "connector failed")


def _execution_kind(node: Dict[str, Any]) -> str:
    return "descriptive" if node.get("type") in {"step", "verification", "instruction"} else "enforced"


def _connector_context(state: RunState, node: dict) -> Dict[str, Any]:
    durable = state.get("context", {})
    context = dict(durable) if isinstance(durable, dict) else {}
    if state.get("workflow", {}).get("schema_version") in ("0.2.0", "0.3.0"):
        binding = node.get("connector", {})
        dependencies = None
        if binding.get("kind") == "agent":
            dependencies = node.get("requires", ())
        elif binding.get("id") in BUILTIN_CONNECTOR_IDS:
            dependencies = ()
        context.update(data_context(state, dependencies, detached=False))
    context = copy.deepcopy(context)
    context["_execution"] = {
        "workflow_id": str(state.get("workflow_id", "")),
        "workflow_version": str(state.get("workflow_version", "")),
        "run_id": str(state.get("run_id", "")),
        "node_id": node["id"],
    }
    approved = [key for key, result in state.get("node_results", {}).items()
                if result.get("status") == "approved" and result.get("approved") is True]
    if approved:
        context["_execution"]["approved_gates"] = approved
    return context


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _execution_timeout_ms(workflow: object) -> int:
    return policy_timeout(workflow, "default_timeout_ms", MAX_ACTIVE_TIMEOUT_MS)


def _workflow_timeout_ms(workflow: object) -> int:
    return policy_timeout(workflow, "workflow_timeout_ms", MAX_WORKFLOW_TIMEOUT_MS)


def _node_timeout_ms(node: object) -> int:
    return milliseconds(node.get("timeout_ms", 0), MAX_NODE_TIMEOUT_MS, "node.timeout_ms") if isinstance(node, dict) else 0


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _deadline_after(started_at: str, timeout_ms: int) -> str:
    return (_parse_timestamp(started_at) + timedelta(milliseconds=timeout_ms)).isoformat()


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int) and value > 0:
        return value
    return 0


def _input_mapping_event_fields(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    fields: Dict[str, Any] = {"input_mapping_status": str(summary.get("status", ""))}
    keys = summary.get("input_keys", [])
    if isinstance(keys, list):
        fields["input_mapping_keys"] = [str(key) for key in keys]
    return fields


def _credential_event_fields(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    fields: Dict[str, Any] = {"credential_status": str(summary.get("status", ""))}
    handles = summary.get("handles", [])
    if isinstance(handles, list):
        fields["credential_handles"] = [str(handle) for handle in handles]
    return fields


def _connector_audit_event_fields(summary: object) -> Dict[str, Any]:
    if not isinstance(summary, dict) or not summary:
        return {}
    return {"connector_metadata": copy.deepcopy(summary)}


def _summarize_run(state: RunState) -> RunState:
    if "events" not in state and "event_count" in state:
        return {
            "run_id": state["run_id"],
            "workflow_id": state["workflow_id"],
            "workflow_version": state["workflow_version"],
            "status": state["status"],
            "current_node": state["current_node"],
            "event_count": max(0, int(state.get("event_count", 0))),
            "node_result_count": max(0, int(state.get("node_result_count", 0))),
        }
    return {
        "run_id": state["run_id"],
        "workflow_id": state["workflow_id"],
        "workflow_version": state["workflow_version"],
        "status": state["status"],
        "current_node": state["current_node"],
        "event_count": len(state.get("events", [])),
        "node_result_count": len(state.get("node_results", {})),
    }
