"""Historical JSON workspace fixtures for import and compatibility qualification."""
from __future__ import annotations

from collections import Counter, deque
from pathlib import Path
from typing import Dict, List
import heapq
import json

from skill2workflow import storage
from skill2workflow.storage import (
    _attributed_event,
    _decode_audit_event,
    _encode_audit_event,
    _iter_bounded_audit_lines,
    _read_json_control_index,
    _read_json_run_state,
    _validate_audit_event_limit,
    _validate_run_list_limit,
    _validate_snapshot_limit,
    RunState,
    WorkflowRecord,
    AuditEvent,
)

def _audit_event_matches(
    event: object,
    *,
    workflow_id: str = "",
    version: str = "",
    run_id: str = "",
    event_type: str = "",
) -> bool:
    if not isinstance(event, dict):
        return not any((workflow_id, version, run_id, event_type))
    return not any(
        (
            workflow_id and str(event.get("workflow_id", "")) != workflow_id,
            version and str(event.get("workflow_version", "")) != version,
            run_id and str(event.get("run_id", "")) != run_id,
            event_type and str(event.get("type", "")) != event_type,
        )
    )


def _encode_bounded_json_document(value: object, max_bytes: int, label: str) -> bytes:
    """Serialize one local JSON document without exceeding its fixed bound."""

    raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} bytes")
    return raw


def _encode_json_run_state(state: RunState) -> bytes:
    """Serialize one JSON run state without exceeding the local file bound."""

    return _encode_bounded_json_document(
        state, storage.MAX_JSON_RUN_STATE_BYTES, "JSON run state"
    )


def _encode_json_control_index(index: Dict[str, WorkflowRecord]) -> bytes:
    """Serialize the JSON workflow index within its fixed local bound."""

    return _encode_bounded_json_document(
        index, storage.MAX_JSON_CONTROL_INDEX_BYTES, "workflow index"
    )


def _json_run_sort_key(state: RunState, path: Path):
    updated_at = state.get("updated_at")
    if not updated_at:
        events = state.get("events")
        if isinstance(events, list):
            for event in reversed(events):
                if isinstance(event, dict) and event.get("timestamp"):
                    updated_at = event["timestamp"]
                    break
    if updated_at:
        return (1, str(updated_at), str(state.get("run_id", path.stem)), path.name)
    try:
        fallback = f"{path.stat().st_mtime_ns:020d}"
    except OSError:
        fallback = ""
    return (0, fallback, str(state.get("run_id", path.stem)), path.name)



class JsonRunStore:
    """Persist run state as one JSON file per run."""

    def __init__(self, state_dir: Path):
        self.runs_dir = Path(state_dir) / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def save(self, state: RunState) -> None:
        path = self.runs_dir / f"{state['run_id']}.json"
        path.write_bytes(_encode_json_run_state(state))

    def load(self, run_id: str) -> RunState:
        path = self.runs_dir / f"{run_id}.json"
        try:
            return _read_json_run_state(path)
        except FileNotFoundError as error:
            raise FileNotFoundError(f"run not found: {run_id}") from error

    def count(self) -> int:
        """Count persisted run documents without loading their contents."""

        return sum(1 for path in self.runs_dir.glob("*.json") if path.is_file())

    def list(self) -> List[RunState]:
        return [_read_json_run_state(path) for path in sorted(self.runs_dir.glob("*.json"))]

    def list_bounded(self, limit: int) -> List[RunState]:
        """Read only the newest bounded run summaries' source states."""

        _validate_run_list_limit(limit)
        return self._bounded_items(limit)[0]

    def snapshot_window(self, limit: int) -> Dict[str, object]:
        """Read a bounded run tail while retaining aggregate status counts."""

        _validate_snapshot_limit(limit)
        status_counts = Counter()
        items, total = self._bounded_items(limit, status_counts=status_counts)
        return {
            "total": total,
            "status_counts": dict(status_counts),
            "items": items,
        }

    def _bounded_items(self, limit: int, status_counts=None):
        selected = []
        total = 0
        for path in self.runs_dir.glob("*.json"):
            state = _read_json_run_state(path)
            total += 1
            if status_counts is not None:
                status_counts[str(state.get("status", "other"))] += 1
            key = _json_run_sort_key(state, path)
            item = (key, state)
            if len(selected) < limit:
                heapq.heappush(selected, item)
            elif key > selected[0][0]:
                heapq.heapreplace(selected, item)
        return [state for _, state in sorted(selected, key=lambda item: item[0])], total



class JsonControlStore:
    """Persist control-plane registry and audit metadata as JSON files."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.workflows_dir = self.state_dir / "workflows"
        self.index_path = self.workflows_dir / "index.json"
        self.audit_path = self.state_dir / "audit.log.jsonl"
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def load_index(self) -> Dict[str, WorkflowRecord]:
        try:
            index = _read_json_control_index(self.index_path)
        except FileNotFoundError:
            return {}
        if not isinstance(index, dict):
            raise ValueError("workflow index must be an object")
        return index

    def save_index(self, index: Dict[str, WorkflowRecord]) -> None:
        self.index_path.write_bytes(_encode_json_control_index(index))

    def append_audit(self, event: AuditEvent) -> None:
        self.append_audit_batch([event])

    def append_audit_batch(self, events: List[AuditEvent]) -> None:
        """Append one logical audit emission as a single file write."""

        if not isinstance(events, list):
            raise ValueError("audit events must be a list")
        payload = "".join(
            _encode_audit_event(_attributed_event(event)) + "\n"
            for event in events
        )
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(payload)

    def list_audit_events(
        self,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
        limit: int = None,
    ) -> List[AuditEvent]:
        """Return audit events, optionally retaining only the newest matches."""

        _validate_audit_event_limit(limit)
        events = deque(maxlen=limit) if limit is not None else []
        for event in self._iter_audit_events():
            if _audit_event_matches(event, workflow_id=workflow_id, version=version,
                                    run_id=run_id, event_type=event_type):
                events.append(event)
        return list(events)

    def _iter_audit_events(self):
        if not self.audit_path.exists():
            return
        with self.audit_path.open("r", encoding="utf-8") as handle:
            for line in _iter_bounded_audit_lines(handle):
                if line.strip():
                    yield _decode_audit_event(line)
