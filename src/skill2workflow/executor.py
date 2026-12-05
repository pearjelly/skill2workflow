"""Durable local Workflow DSL executor."""

from __future__ import annotations

import copy
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple, Optional, Mapping

from .connectors import (
    BUILTIN_CONNECTOR_IDS,
    EXTERNAL_CONNECTOR_DURABLE_FAILURE,
    ConnectorExecutionError,
    ConnectorRuntime,
    connector_ref,
)
from .retry_policy import MAX_RETRY_BACKOFF_MS
from .storage import create_run_store
from .decisions import data_context, evaluate_decision


from .models import RunState, Workflow
MAX_ACTIVE_TIMEOUT_MS = 86_400_000
MAX_NODE_TIMEOUT_MS = 86_400_000
MAX_WORKFLOW_TIMEOUT_MS = 2_592_000_000
MAX_WORKFLOW_DEADLINE_SWEEP_RUNS = 256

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
        storage: str = "json",
        credential_provider=None,
        connector_runtime=None,
        execution_owner: str = "",
        clock: Optional[Callable[[], str]] = None,
        sleeper: Optional[Callable[[float], None]] = None,
    ):
        self.state_dir = Path(state_dir)
        self.store = create_run_store(self.state_dir, storage)
        self.credential_provider = credential_provider
        self.connector_runtime = connector_runtime or ConnectorRuntime()
        self.execution_owner = str(execution_owner or "")
        self._clock = clock or _now
        self._sleep = sleeper or time.sleep
        self._execution_ids: Dict[str, str] = {}

    def run(self, workflow: Workflow, context: Optional[Dict[str, Any]] = None) -> RunState:
        workflow_meta = workflow.get("workflow", {})
        if not isinstance(workflow_meta, dict):
            workflow_meta = {}
        if context is None:
            run_context = {}
        elif isinstance(context, dict):
            run_context = copy.deepcopy(context)
        else:
            raise ValueError("run context must be a JSON object")

        timeout_ms = _execution_timeout_ms(workflow)
        workflow_timeout_ms = _workflow_timeout_ms(workflow)

        state: RunState = {
            "run_id": f"run_{uuid.uuid4().hex[:12]}",
            "workflow_id": workflow_meta.get("id", "workflow"),
            "workflow_version": workflow_meta.get("version", "0.1.0"),
            "status": "created",
            "current_node": workflow.get("entry", "start"),
            "context": run_context,
            "node_results": {},
            "events": [],
            "workflow": workflow,
            "execution": {
                "timeout_ms": timeout_ms,
                "started_at": "",
                "deadline_at": "",
                "workflow_timeout_ms": workflow_timeout_ms,
                "workflow_started_at": "",
                "workflow_deadline_at": "",
                "node_timeout_ms": 0,
                "node_id": "",
                "node_started_at": "",
                "node_deadline_at": "",
            },
        }
        self._start_workflow_window(state)
        if self.execution_owner:
            execution_id = f"execution_{uuid.uuid4().hex}"
            self.store.start_execution(
                state, self.execution_owner, execution_id
            )
            self._execution_ids[str(state["run_id"])] = execution_id
        else:
            self._save(state)
        try:
            return self._drive(state)
        finally:
            self._execution_ids.pop(str(state["run_id"]), None)

    def resume(self, run_id: str, approved: bool = True) -> RunState:
        state = self._load(run_id)
        if state["status"] != "waiting":
            raise ValueError(f"run {run_id} is not waiting")

        workflow = state["workflow"]
        node = self._node_map(workflow)[state["current_node"]]
        next_node = node.get("on_success") if approved else node.get("on_failure")
        if not isinstance(next_node, str):
            raise ValueError(f"run {run_id} cannot resume from {node['id']}")

        if self.execution_owner:
            execution_id = f"execution_{uuid.uuid4().hex}"
            self.store.claim_execution(
                run_id, self.execution_owner, execution_id
            )
            self._execution_ids[run_id] = execution_id

        result = {
            "status": "approved" if approved else "rejected",
            "execution": "enforced",
            "title": node.get("title", node["id"]),
            "approved": approved,
            "timestamp": self._now(),
        }
        if node.get("type") == "human_gate":
            result["connector"] = connector_ref(node.get("connector") or {"id": "manual", "kind": "manual"})
        state["node_results"][node["id"]] = result
        state["events"].append(
            {
                "type": "human_gate_resumed",
                "node_id": node["id"],
                "approved": approved,
                "execution": "enforced",
                "connector_id": "manual",
                "connector_kind": "manual",
                "timestamp": self._now(),
            }
        )
        state["status"] = "running"
        self._start_workflow_window(state)
        timed_out = self._workflow_timeout_if_exceeded(state)
        if timed_out is not None:
            return timed_out
        state["current_node"] = next_node
        self._clear_execution_window(state)
        try:
            self._save(state)
            if state["status"] == "cancelled":
                return state
            return self._drive(state)
        finally:
            self._execution_ids.pop(run_id, None)

    def cancel(self, run_id: str) -> RunState:
        """Request durable cancellation and apply it immediately when safely waiting."""

        state, _ = self.request_cancel(run_id)
        return state

    def request_cancel(self, run_id: str):
        """Return cancellation state plus whether this call created the request."""

        return self.store.request_cancellation(run_id)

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
        self, max_items: int
    ) -> Tuple[List[RunState], int]:
        if not self.execution_owner:
            raise ValueError("interrupted run recovery requires an execution owner")
        return self.store.recover_interrupted_batch(
            self.execution_owner, max_items=max_items
        )

    def iter_interrupted_runs(self, after_run_id: str = ""):
        """Stream interrupted run states for cursor-bounded reconciliation."""

        return self.store.iter_interrupted_runs(after_run_id=after_run_id)

    def expire_workflow_deadlines(
        self, now: Optional[str] = None, limit: int = MAX_WORKFLOW_DEADLINE_SWEEP_RUNS
    ) -> List[RunState]:
        """Expire bounded waiting runs without resuming workflow execution."""

        timestamp = self._now() if now is None else str(now)
        return self.store.expire_waiting_workflow_deadlines(timestamp, limit=limit)

    def list_workflow_timeout_runs(
        self, limit: int = MAX_WORKFLOW_DEADLINE_SWEEP_RUNS
    ) -> List[RunState]:
        """Return bounded terminal timeout states for audit reconciliation."""

        return self.store.list_workflow_timeout_runs(limit=limit)

    def _drive(self, state: RunState) -> RunState:
        if state.get("status") == "cancelled":
            return state
        workflow = state["workflow"]
        node_map = self._node_map(workflow)
        state["status"] = "running"
        self._start_workflow_window(state)
        self._start_execution_window(state)
        self._save(state)
        if state["status"] == "cancelled":
            return state

        cancelled = self._cancel_if_requested(state)
        if cancelled is not None:
            return cancelled

        for _ in range(len(node_map) + 1):
            cancelled = self._cancel_if_requested(state)
            if cancelled is not None:
                return cancelled
            timed_out = self._workflow_timeout_if_exceeded(state)
            if timed_out is not None:
                return timed_out
            timed_out = self._timeout_if_exceeded(state)
            if timed_out is not None:
                return timed_out
            self._ensure_execution_active(state)
            current_id = state["current_node"]
            node = node_map[current_id]
            node_type = node.get("type")
            self._start_node_window(state, node)
            timed_out = self._node_timeout_if_exceeded(state)
            if timed_out is not None:
                timed_out.setdefault("node_results", {})
                timed_out["node_results"].setdefault(
                    current_id,
                    {
                        "status": "failed",
                        "title": node.get("title", current_id),
                        "error_code": timed_out.get("error_code", "node_timeout"),
                        "timestamp": self._now(),
                    },
                )
                self._save(timed_out)
                return timed_out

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
                    if workflow.get("schema_version") != "0.2.0":
                        raise ValueError("unsupported decision version")
                    target, branch_index = evaluate_decision(node, data_context(state))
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
                state["current_node"] = target
                self._save(state)
                continue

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

            self._event(state, "node_started", current_id)
            state["node_results"][current_id] = {
                "status": "completed",
                "title": node.get("title", current_id),
                "timestamp": self._now(),
            }
            self._event(state, "node_completed", current_id)

            next_node = node.get("on_success")
            if not isinstance(next_node, str) or next_node not in node_map:
                state["status"] = "failed"
                state["error"] = f"{current_id} has no valid on_success target"
                self._clear_workflow_window(state)
                self._event(state, "run_failed", current_id)
                self._save(state)
                return state

            state["current_node"] = next_node
            self._save(state)

        state["status"] = "failed"
        state["error"] = "execution exceeded workflow node count"
        self._clear_workflow_window(state)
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

        max_attempts = _retry_max_attempts(node, state.get("workflow", {}))
        backoff_ms = _retry_backoff_ms(node, state.get("workflow", {}))
        self._event(
            state,
            "node_started",
            current_id,
            {"max_attempts": max_attempts, "backoff_ms": backoff_ms},
        )
        last_error = ""
        connector_result: Dict[str, Any] = {}
        attempts = 0
        recovered = False

        for attempt in range(1, max_attempts + 2):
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
                if ref["kind"] == "agent" and state["workflow"].get("schema_version") != "0.2.0":
                    raise ConnectorExecutionError("agent requires Workflow DSL 0.2.0")
                connector_result = self.connector_runtime.execute_connector(
                    node,
                    credential_provider=self.credential_provider,
                    context=_connector_context(state, current_id),
                )
            except ConnectorExecutionError as error:
                connector_result = {
                    "status": "failed",
                    "connector": ref,
                    "error": str(error),
                    "output": {},
                }

            timed_out = self._workflow_timeout_if_exceeded(state)
            if timed_out is None:
                timed_out = self._node_timeout_if_exceeded(state)
            if timed_out is None:
                timed_out = self._timeout_if_exceeded(state)
            if timed_out is not None:
                timed_out["node_results"][current_id] = {
                    "status": "failed",
                    "title": node.get("title", current_id),
                    "connector": ref,
                    "attempts": attempts,
                    "max_attempts": max_attempts,
                    "error_code": timed_out.get("error_code", "execution_timeout"),
                    "timestamp": self._now(),
                }
                self._save(timed_out)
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
            self._save(state)
            if state.get("status") == "cancelled":
                return state
            if attempt <= max_attempts and backoff_ms:
                self._sleep(backoff_ms / 1000.0)
                cancelled = self._cancel_if_requested(state)
                if cancelled is not None:
                    return cancelled
                timed_out = self._workflow_timeout_if_exceeded(state)
                if timed_out is None:
                    timed_out = self._node_timeout_if_exceeded(state)
                if timed_out is None:
                    timed_out = self._timeout_if_exceeded(state)
                if timed_out is not None:
                    timed_out["node_results"][current_id] = {
                        "status": "failed",
                        "title": node.get("title", current_id),
                        "connector": ref,
                        "attempts": attempts,
                        "max_attempts": max_attempts,
                        "backoff_ms": backoff_ms,
                        "error_code": timed_out.get("error_code", "execution_timeout"),
                        "timestamp": self._now(),
                    }
                    self._save(timed_out)
                    return timed_out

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
        if (state["workflow"].get("schema_version") == "0.2.0" and ref["kind"] == "agent"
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

        state["current_node"] = next_node
        self._save(state)
        return None

    def _cancel_if_requested(self, state: RunState):
        run_id = str(state.get("run_id", ""))
        if not run_id or not self.store.cancellation_requested(run_id):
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

    def _event(self, state: RunState, event_type: str, node_id: str, extra: Optional[Dict[str, Any]] = None) -> None:
        event: Dict[str, Any] = {
            "type": event_type,
            "node_id": node_id,
            "timestamp": self._now(),
        }
        node = self._node_map(state["workflow"]).get(node_id)
        if node:
            event["execution"] = _execution_kind(node)
        if extra:
            event.update(extra)
        state["events"].append(event)

    def _now(self) -> str:
        return str(self._clock())

    def _start_execution_window(self, state: RunState) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            execution = {
                "timeout_ms": _execution_timeout_ms(state.get("workflow", {})),
                "started_at": "",
                "deadline_at": "",
                "workflow_timeout_ms": _workflow_timeout_ms(state.get("workflow", {})),
                "workflow_started_at": "",
                "workflow_deadline_at": "",
                "node_timeout_ms": 0,
                "node_id": "",
                "node_started_at": "",
                "node_deadline_at": "",
            }
            state["execution"] = execution
        timeout_ms = _non_negative_int(execution.get("timeout_ms"))
        if timeout_ms <= 0 or str(execution.get("deadline_at", "")):
            return
        started_at = self._now()
        execution["started_at"] = started_at
        execution["deadline_at"] = _deadline_after(started_at, timeout_ms)

    def _start_workflow_window(self, state: RunState) -> None:
        execution = state.get("execution")
        if not isinstance(execution, dict):
            execution = {
                "timeout_ms": _execution_timeout_ms(state.get("workflow", {})),
                "started_at": "",
                "deadline_at": "",
                "workflow_timeout_ms": _workflow_timeout_ms(state.get("workflow", {})),
                "workflow_started_at": "",
                "workflow_deadline_at": "",
                "node_timeout_ms": 0,
                "node_id": "",
                "node_started_at": "",
                "node_deadline_at": "",
            }
            state["execution"] = execution
        execution.setdefault(
            "workflow_timeout_ms",
            _workflow_timeout_ms(state.get("workflow", {})),
        )
        execution.setdefault("workflow_started_at", "")
        execution.setdefault("workflow_deadline_at", "")
        timeout_ms = _non_negative_int(execution.get("workflow_timeout_ms"))
        if timeout_ms <= 0 or str(execution.get("workflow_deadline_at", "")):
            return
        started_at = str(execution.get("workflow_started_at", "")) or self._now()
        execution["workflow_started_at"] = started_at
        execution["workflow_deadline_at"] = _deadline_after(started_at, timeout_ms)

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

    def _workflow_timeout_if_exceeded(self, state: RunState):
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return None
        deadline_at = str(execution.get("workflow_deadline_at", ""))
        if not deadline_at:
            return None
        try:
            expired = _parse_timestamp(self._now()) >= _parse_timestamp(deadline_at)
        except ValueError:
            expired = True
        if not expired:
            return None
        current_id = str(state.get("current_node", ""))
        timeout_ms = _non_negative_int(execution.get("workflow_timeout_ms"))
        state["status"] = "failed"
        state["error_code"] = "workflow_timeout"
        state["error"] = "workflow wall-clock deadline exceeded"
        self._clear_execution_window(state)
        self._clear_node_window(state)
        self._clear_workflow_window(state)
        self._event(
            state,
            "run_failed",
            current_id,
            {"error_code": "workflow_timeout", "timeout_ms": timeout_ms},
        )
        self._save(state)
        return state

    def _timeout_if_exceeded(self, state: RunState):
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return None
        deadline_at = str(execution.get("deadline_at", ""))
        if not deadline_at:
            return None
        try:
            expired = _parse_timestamp(self._now()) >= _parse_timestamp(deadline_at)
        except ValueError:
            expired = True
        if not expired:
            return None
        current_id = str(state.get("current_node", ""))
        timeout_ms = _non_negative_int(execution.get("timeout_ms"))
        state["status"] = "failed"
        state["error_code"] = "execution_timeout"
        state["error"] = "workflow active execution exceeded default_timeout_ms"
        self._clear_execution_window(state)
        self._clear_node_window(state)
        self._event(
            state,
            "run_failed",
            current_id,
            {"error_code": "execution_timeout", "timeout_ms": timeout_ms},
        )
        self._save(state)
        return state

    def _node_timeout_if_exceeded(self, state: RunState):
        execution = state.get("execution")
        if not isinstance(execution, dict):
            return None
        deadline_at = str(execution.get("node_deadline_at", ""))
        if not deadline_at:
            return None
        try:
            expired = _parse_timestamp(self._now()) >= _parse_timestamp(deadline_at)
        except ValueError:
            expired = True
        if not expired:
            return None
        current_id = str(state.get("current_node", ""))
        timeout_ms = _non_negative_int(execution.get("node_timeout_ms"))
        state["status"] = "failed"
        state["error_code"] = "node_timeout"
        state["error"] = "workflow node active execution exceeded timeout_ms"
        self._clear_execution_window(state)
        self._clear_node_window(state)
        self._clear_workflow_window(state)
        self._event(
            state,
            "run_failed",
            current_id,
            {"error_code": "node_timeout", "timeout_ms": timeout_ms},
        )
        self._save(state)
        return state

    def _save(self, state: RunState) -> None:
        node_map = self._node_map(state["workflow"])
        for node_id, result in state.get("node_results", {}).items():
            if node_id in node_map:
                result.setdefault("execution", _execution_kind(node_map[node_id]))
        run_id = str(state.get("run_id", ""))
        execution_id = self._execution_ids.get(run_id, "")
        if self.execution_owner and execution_id:
            self.store.save_execution(
                state, self.execution_owner, execution_id
            )
            return
        self.store.save(state)

    def _ensure_execution_active(self, state: RunState) -> None:
        run_id = str(state.get("run_id", ""))
        execution_id = self._execution_ids.get(run_id, "")
        if self.execution_owner and execution_id:
            self.store.ensure_execution_active(
                run_id, self.execution_owner, execution_id
            )

    def _load(self, run_id: str) -> RunState:
        return self.store.load(run_id)

    @staticmethod
    def _node_map(workflow: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
        return {node["id"]: node for node in workflow.get("nodes", [])}


def _durable_connector_failure(ref: Dict[str, str], error: object) -> str:
    """Return the value-safe error that may cross into durable run state."""

    if ref.get("id") not in BUILTIN_CONNECTOR_IDS:
        return EXTERNAL_CONNECTOR_DURABLE_FAILURE
    return str(error or "connector failed")


def _execution_kind(node: Dict[str, Any]) -> str:
    return "descriptive" if node.get("type") in {"step", "verification", "instruction"} else "enforced"


def _connector_context(state: RunState, node_id: str) -> Dict[str, Any]:
    durable = state.get("context", {})
    context = copy.deepcopy(durable) if isinstance(durable, dict) else {}
    if state.get("workflow", {}).get("schema_version") == "0.2.0":
        context.update(data_context(state))
    context["_execution"] = {
        "workflow_id": str(state.get("workflow_id", "")),
        "workflow_version": str(state.get("workflow_version", "")),
        "run_id": str(state.get("run_id", "")),
        "node_id": str(node_id),
    }
    return context


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _execution_timeout_ms(workflow: object) -> int:
    if not isinstance(workflow, dict):
        return 0
    policies = workflow.get("policies")
    if policies is None:
        return 0
    if not isinstance(policies, dict):
        raise ValueError("workflow.policies must be an object")
    if "default_timeout_ms" not in policies:
        return 0
    value = policies.get("default_timeout_ms")
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > MAX_ACTIVE_TIMEOUT_MS
    ):
        raise ValueError(
            "policies.default_timeout_ms must be an integer between 0 and "
            f"{MAX_ACTIVE_TIMEOUT_MS}"
        )
    return value


def _workflow_timeout_ms(workflow: object) -> int:
    if not isinstance(workflow, dict):
        return 0
    policies = workflow.get("policies")
    if policies is None:
        return 0
    if not isinstance(policies, dict):
        raise ValueError("workflow.policies must be an object")
    if "workflow_timeout_ms" not in policies:
        return 0
    value = policies.get("workflow_timeout_ms")
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > MAX_WORKFLOW_TIMEOUT_MS
    ):
        raise ValueError(
            "policies.workflow_timeout_ms must be an integer between 0 and "
            f"{MAX_WORKFLOW_TIMEOUT_MS}"
        )
    return value


def _node_timeout_ms(node: object) -> int:
    """Return the validated active timeout for one node, or zero when absent."""

    if not isinstance(node, dict) or "timeout_ms" not in node:
        return 0
    value = node.get("timeout_ms")
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > MAX_NODE_TIMEOUT_MS
    ):
        raise ValueError(
            "node.timeout_ms must be an integer between 0 and "
            f"{MAX_NODE_TIMEOUT_MS}"
        )
    return value


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _deadline_after(started_at: str, timeout_ms: int) -> str:
    return (_parse_timestamp(started_at) + timedelta(milliseconds=timeout_ms)).isoformat()


def _retry_max_attempts(node: Dict[str, Any], workflow: object) -> int:
    retry = node.get("retry")
    if isinstance(retry, dict) and retry.get("max_attempts") is not None:
        return _non_negative_int(retry.get("max_attempts"))

    if isinstance(workflow, dict):
        policies = workflow.get("policies")
        if isinstance(policies, dict):
            default_retry = policies.get("default_retry")
            if isinstance(default_retry, dict):
                return _non_negative_int(default_retry.get("max_attempts"))
    return 0


def _retry_backoff_ms(node: Dict[str, Any], workflow: object) -> int:
    retry = node.get("retry")
    if isinstance(retry, dict) and retry.get("backoff_ms") is not None:
        return _bounded_non_negative_int(retry.get("backoff_ms"), MAX_RETRY_BACKOFF_MS)

    if isinstance(workflow, dict):
        policies = workflow.get("policies")
        if isinstance(policies, dict):
            default_retry = policies.get("default_retry")
            if isinstance(default_retry, dict):
                return _bounded_non_negative_int(
                    default_retry.get("backoff_ms"), MAX_RETRY_BACKOFF_MS
                )
    return 0


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int) and value > 0:
        return value
    return 0


def _bounded_non_negative_int(value: object, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return min(value, maximum)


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
