"""Minimal local enterprise control plane for Workflow DSL artifacts."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Callable, Dict, List, Optional, Tuple

from ._json_values import unique_json_object
from ._deadlines import DEADLINES
from ._visit_limit import VISIT_LIMIT_CODE
from .connectors import default_connectors
from .compiler import validate_workflow
from .artifact_io import (
    MAX_WORKFLOW_ARTIFACT_BYTES,
    WorkflowCandidateMismatch,
    encode_workflow_artifact,
    read_workflow_artifact,
    validate_expected_candidate_checksum,
    workflow_content_checksum,
)
from .executor import (
    MAX_WORKFLOW_DEADLINE_SWEEP_RUNS,
    LocalExecutor,
    RunState,
)
from .input_schema import InputSchemaValidationError, validate_trigger_input
from .storage import ExecutionFencedError, MAX_EXPECTED_WAITING_SEQUENCE, MAX_INTERRUPTED_RECOVERY_BATCH, create_control_store, runtime_audit_event_type
from .triggers import (
    TRIGGER_RUN_REVIEW_SCHEMA_VERSION,
    TriggerIdempotencyError,
    normalize_trigger_request,
    trigger_audit_fields,
    trigger_request_fingerprint,
    trigger_response,
    trigger_run_context,
    valid_trigger_run_review,
)
from .workflow_diff import workflow_diff_changes


Workflow = Dict[str, object]
WorkflowRecord = Dict[str, object]
AuditEvent = Dict[str, object]
WORKFLOW_DIFF_SCHEMA_VERSION = "skill2workflow-workflow-diff-0.1.0"
WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION = (
    "skill2workflow-workflow-artifact-report-0.1.0"
)
RUN_AUDIT_REPORT_SCHEMA_VERSION = "skill2workflow-run-audit-report-0.1.0"
RUN_AUDIT_SUMMARY_SCHEMA_VERSION = "skill2workflow-run-audit-summary-0.1.0"
MAX_RUN_AUDIT_SUMMARY_RESPONSE_BYTES = 2048
RUN_AUDIT_PAGE_SCHEMA_VERSION = "skill2workflow-run-audit-page-0.1.0"
MAX_RUN_AUDIT_PAGE_ITEMS = 32
MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES = 64 * 1024
_RUN_AUDIT_CURSOR_PREFIX = "audit1_"
_RUN_AUDIT_ID = re.compile(r"run_[A-Za-z0-9_-]{1,124}\Z")
MAX_WORKFLOW_ARTIFACT_REPORT_ISSUES = 256
MAX_RUN_AUDIT_REPORT_RUNS = 256
MAX_RUN_AUDIT_REPORT_TYPES = 64


def run_audit_page_position(max_items: int, cursor: str) -> str:
    if type(max_items) is not int or not 1 <= max_items <= MAX_RUN_AUDIT_PAGE_ITEMS:
        raise ValueError("run audit page limit is invalid")
    if cursor == "":
        return ""
    if isinstance(cursor, str) and cursor.startswith(_RUN_AUDIT_CURSOR_PREFIX):
        run_id = cursor[len(_RUN_AUDIT_CURSOR_PREFIX):]
        if _RUN_AUDIT_ID.fullmatch(run_id):
            return run_id
    raise ValueError("run audit page cursor is invalid")


def run_audit_page_cursor(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_AUDIT_ID.fullmatch(run_id):
        raise ValueError("run audit page position is invalid")
    return _RUN_AUDIT_CURSOR_PREFIX + run_id


class WaitingAuditConflict(ValueError):
    """Waiting evidence is neither missing nor a complete recognized batch."""


def normalize_expected_waiting_sequence(value: object) -> int:
    if (isinstance(value, bool) or not isinstance(value, int)
            or not 1 <= value <= MAX_EXPECTED_WAITING_SEQUENCE):
        raise ValueError('expected waiting sequence must be an integer from 1 through 1000000000')
    return value


def _current_waiting_sequence(state: RunState):
    if state.get('status') != 'waiting' or not isinstance(state.get('events'), list):
        return None
    events = state['events']
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if isinstance(event, dict) and event.get('type') == 'human_gate_waiting':
            return index + 1 if event.get('node_id') == state.get('current_node') else None
    return None


def _waiting_sequence_before_latest_resume(state: RunState):
    events = state.get('events')
    if not isinstance(events, list):
        return None
    resumed = None
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if not isinstance(event, dict):
            continue
        if resumed is None:
            if event.get('type') == 'human_gate_resumed':
                resumed = event
        elif event.get('type') == 'human_gate_waiting':
            return index + 1 if event.get('node_id') == resumed.get('node_id') else None
    return None


def _trigger_receipt_matches(response: object, trigger: Dict[str, object]) -> bool:
    """Reject malformed or mismatched compact replay data without echoing it."""
    fields = {
        "trigger_id", "workflow_id", "workflow_version", "run_id",
        "run_status", "source", "idempotency_key", "input_keys",
    }
    if not isinstance(response, dict) or set(response) != fields:
        return False
    for name in fields - {"input_keys"}:
        value = response[name]
        if not isinstance(value, str) or not value:
            return False
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
    return (
        response["workflow_id"] == trigger["workflow_id"]
        and response["source"] == trigger["source"]
        and response["idempotency_key"] == trigger["idempotency_key"]
        and isinstance(response["input_keys"], list)
        and response["input_keys"] == trigger["input_keys"]
    )


def _replay_trigger_claim(claim: Dict[str, object], fingerprint: str, trigger: Dict[str, object]) -> Dict[str, object]:
    if str(claim.get("request_fingerprint", "")) != fingerprint:
        raise TriggerIdempotencyError("conflict")
    if str(claim.get("status", "")) != "completed":
        raise TriggerIdempotencyError("unresolved")
    try:
        cached = json.loads(str(claim.get("response_json", "")), object_pairs_hook=unique_json_object)
    except (TypeError, ValueError, RecursionError):
        raise TriggerIdempotencyError("unresolved") from None
    if not _trigger_receipt_matches(cached, trigger):
        raise TriggerIdempotencyError("unresolved")
    return copy.deepcopy(cached)


class LocalControlPlane:
    """Manage local workflow versions, published runs, and audit events."""

    def __init__(
        self,
        state_dir: Path,
        storage: str = "json",
        credential_provider=None,
        connector_runtime=None,
        execution_owner: str = "",
        execution_guard=None,
    ):
        self.state_dir = Path(state_dir)
        self.storage = storage
        self._workflow_timeout_audit_after = ""
        self.workflows_dir = self.state_dir / "workflows"
        self.connectors_path = self.state_dir / "connectors.json"
        self.connector_runtime = connector_runtime
        self.executor = LocalExecutor(
            self.state_dir,
            storage=storage,
            credential_provider=credential_provider,
            connector_runtime=connector_runtime,
            execution_owner=execution_owner,
            **({"execution_guard": execution_guard} if execution_guard is not None else {}),
        )
        self.store = create_control_store(self.state_dir, storage=storage)
        self.workflows_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def publish_workflow(
        self, workflow: Workflow, *, expected_candidate_checksum: Optional[str] = None,
    ) -> WorkflowRecord:
        """Publish a validated workflow version as an immutable artifact."""
        if expected_candidate_checksum is not None:
            expected_candidate_checksum = validate_expected_candidate_checksum(expected_candidate_checksum)
        errors = validate_workflow(workflow)
        if errors:
            raise ValueError("; ".join(errors))

        published = copy.deepcopy(workflow)
        workflow_id, version = _workflow_identity(published)
        workflow_meta = published.setdefault("workflow", {})
        if not isinstance(workflow_meta, dict):
            raise ValueError("workflow.workflow must be an object")
        workflow_meta["status"] = "published"
        checksum = workflow_content_checksum(published)
        if expected_candidate_checksum is not None and checksum != expected_candidate_checksum:
            raise WorkflowCandidateMismatch()

        artifact_path = self._artifact_path(workflow_id, version)
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        index = self._load_index() if self.storage != "sqlite" else {}
        existing_record = index.get(_record_key(workflow_id, version))

        artifact_created = _ensure_immutable_artifact(
            artifact_path,
            published,
            checksum,
            workflow_id=workflow_id,
            version=version,
            root=self.state_dir,
        )
        now = _now()
        record = {
            "workflow_id": workflow_id,
            "name": workflow_meta.get("name", workflow_id),
            "version": version,
            "status": "published",
            "checksum": checksum,
            "artifact": str(artifact_path.relative_to(self.state_dir)),
            "published_at": now,
        }
        try:
            if self.storage == "sqlite" and hasattr(self.store, "publish_workflow_record"):
                return self.store.publish_workflow_record(
                    record,
                    artifact_path=artifact_path,
                    audit_event={
                        "type": "workflow_published",
                        "workflow_id": workflow_id,
                        "workflow_version": version,
                        "checksum": checksum,
                        "timestamp": now,
                    },
                )
            if existing_record:
                return existing_record
            index[_record_key(workflow_id, version)] = record
            self._save_index(index)
            self._append_audit(
                {
                    "type": "workflow_published",
                    "workflow_id": workflow_id,
                    "workflow_version": version,
                    "checksum": checksum,
                    "timestamp": now,
                }
            )
            return record
        except BaseException:
            if artifact_created and self.storage == "sqlite" and hasattr(
                self.store, "cleanup_unregistered_artifact"
            ):
                try:
                    self.store.cleanup_unregistered_artifact(
                        _record_key(workflow_id, version),
                        artifact_path,
                        checksum,
                    )
                except Exception:
                    pass
            raise

    def deprecate_workflow(
        self,
        workflow_id: str,
        version: str,
        *,
        expected_checksum: str = "",
        expected_aliases: Optional[List[str]] = None,
    ) -> WorkflowRecord:
        """Deprecate a version without mutating its artifact.

        ``expected_checksum`` plus ``expected_aliases`` form an optional
        compare-and-swap guard.  The legacy call remains supported for local
        scripts, while protected callers can fail closed when their inventory
        is stale.
        """
        normalized_checksum, normalized_aliases = _normalize_deprecation_precondition(
            expected_checksum, expected_aliases
        )
        if self.storage == "sqlite" and hasattr(self.store, "deprecate_workflow_record"):
            deprecated_at = _now()
            return self.store.deprecate_workflow_record(
                workflow_id,
                version,
                deprecated_at=deprecated_at,
                expected_checksum=normalized_checksum,
                expected_aliases=normalized_aliases,
                audit_event={
                    "type": "workflow_deprecated",
                    "workflow_id": workflow_id,
                    "workflow_version": version,
                    "timestamp": deprecated_at,
                },
            )

        index = self._load_index()
        key = _record_key(workflow_id, version)
        if key not in index:
            raise ValueError(f"workflow version not found: {workflow_id}@{version}")

        record = dict(index[key])
        if normalized_checksum:
            current_checksum = str(record.get("checksum", ""))
            current_aliases = sorted(_record_aliases(record))
            if (
                current_checksum != normalized_checksum
                or current_aliases != normalized_aliases
            ):
                raise ValueError("workflow deprecation precondition failed")
        was_deprecated = record.get("status") == "deprecated"
        aliases_removed = bool(_record_aliases(record))
        if aliases_removed:
            record.pop("aliases", None)
        if not was_deprecated:
            record["status"] = "deprecated"
            record["deprecated_at"] = _now()
        if aliases_removed or not was_deprecated:
            index[key] = record
            self._save_index(index)
        if not was_deprecated:
            self._append_audit(
                {
                    "type": "workflow_deprecated",
                    "workflow_id": workflow_id,
                    "workflow_version": version,
                    "timestamp": record["deprecated_at"],
                }
            )
        return record

    def promote_workflow(
        self,
        workflow_id: str,
        version: str,
        alias: str = "production",
        expected_current_version: str = "",
    ) -> WorkflowRecord:
        """Point a stable alias at one version with an optional CAS guard."""

        normalized_alias = _normalize_workflow_alias(alias)
        if self.storage == "sqlite" and hasattr(self.store, "promote_workflow_alias"):
            target = dict(self._workflow_record(workflow_id, version))
            if target.get("status") != "published":
                raise ValueError(f"workflow version is not published: {workflow_id}@{version}")
            # Verify before changing alias metadata so a corrupted release cannot
            # become reachable through a stable production target.
            self.get_workflow(workflow_id, version)
            return self.store.promote_workflow_alias(
                workflow_id,
                version,
                normalized_alias,
                expected_current_version=expected_current_version,
                audit_event={
                    "type": "workflow_promoted",
                    "workflow_id": workflow_id,
                    "workflow_version": version,
                    "alias": normalized_alias,
                    "timestamp": _now(),
                },
            )
        index = self._load_index()
        target_key = _record_key(workflow_id, version)
        if target_key not in index:
            raise ValueError(f"workflow version not found: {workflow_id}@{version}")
        target = dict(index[target_key])
        if target.get("status") != "published":
            raise ValueError(f"workflow version is not published: {workflow_id}@{version}")
        # Verify before changing alias metadata so a corrupted release cannot
        # become reachable through a stable production target.
        self.get_workflow(workflow_id, version)
        current_versions = _published_alias_versions(
            index, workflow_id, normalized_alias
        )
        if expected_current_version and current_versions != [str(expected_current_version)]:
            raise ValueError(
                f"workflow alias precondition failed: {workflow_id}@{normalized_alias}"
            )
        if current_versions == [version] and normalized_alias in _record_aliases(target):
            return target
        changed = False
        for key, existing in list(index.items()):
            if str(existing.get("workflow_id", "")) != str(workflow_id):
                continue
            existing_aliases = _record_aliases(existing)
            if normalized_alias not in existing_aliases:
                continue
            updated = dict(existing)
            existing_aliases.remove(normalized_alias)
            if existing_aliases:
                updated["aliases"] = existing_aliases
            else:
                updated.pop("aliases", None)
            index[key] = updated
            changed = True

        target = dict(index[target_key])
        target_aliases = _record_aliases(target)
        if normalized_alias not in target_aliases:
            target_aliases.append(normalized_alias)
            target["aliases"] = sorted(set(target_aliases))
            index[target_key] = target
            changed = True

        if changed:
            self._save_index(index)
            self._append_audit(
                {
                    "type": "workflow_promoted",
                    "workflow_id": workflow_id,
                    "workflow_version": version,
                    "alias": normalized_alias,
                    "timestamp": _now(),
                }
            )
        return target

    def list_workflows(self) -> List[WorkflowRecord]:
        records = list(self._load_index().values())
        return sorted(records, key=lambda record: (str(record["workflow_id"]), str(record["version"])))

    def check_workflow_registry(self) -> int:
        """Check registry readability without materializing SQLite records."""

        counter = getattr(self.store, "count_workflow_records", None)
        if callable(counter):
            return int(counter())
        return len(self.list_workflows())

    def inspect_workflow_artifacts(
        self, max_issues: int = MAX_WORKFLOW_ARTIFACT_REPORT_ISSUES
    ) -> Dict[str, object]:
        """Return a value-free report with bounded retained issue records."""

        _validate_artifact_issue_limit(max_issues)

        bounded_sqlite = all(
            hasattr(self.store, name)
            for name in (
                "count_workflow_records",
                "iter_workflow_records",
                "count_referenced_artifacts",
                "artifact_reference_exists",
            )
        )
        if bounded_sqlite:
            registry_records = self.store.count_workflow_records()
            records = self.store.iter_workflow_records()
            referenced_count = self.store.count_referenced_artifacts()
        else:
            index = self._load_index()
            registry_records = len(index)
            records = sorted(index.items(), key=lambda item: str(item[0]))
            referenced = set()
            referenced_count = None
        issues = []
        healthy = 0
        issue_counts = {
            kind: 0
            for kind in (
                "missing",
                "unsafe_reference",
                "unsafe_artifact",
                "invalid_json",
                "oversized",
                "checksum_mismatch",
                "orphaned",
            )
        }

        def record_issue(issue: Dict[str, object]) -> None:
            issue_counts[str(issue["kind"])] += 1
            _retain_artifact_issue(issues, issue, max_issues)

        for _key, record in records:
            workflow_id = str(record.get("workflow_id", ""))
            version = str(record.get("version", ""))
            artifact_value = record.get("artifact")
            relative = _safe_artifact_reference(artifact_value)
            if relative is None:
                record_issue(
                    _artifact_issue(
                        "unsafe_reference", "<invalid>", workflow_id, version
                    )
                )
                continue
            if not bounded_sqlite:
                referenced.add(relative)
            path = self.state_dir.joinpath(*PurePosixPath(relative).parts)
            issue_kind = _inspect_artifact_file(
                self.state_dir,
                path,
                str(record.get("checksum", "")),
            )
            if issue_kind:
                record_issue(_artifact_issue(issue_kind, relative, workflow_id, version))
            else:
                healthy += 1

        filesystem_count = 0
        filesystem = [] if not bounded_sqlite else None
        for relative in _iter_workflow_artifacts(self.workflows_dir, self.state_dir):
            filesystem_count += 1
            if bounded_sqlite:
                if not self.store.artifact_reference_exists(relative):
                    record_issue(_artifact_issue("orphaned", relative))
            else:
                filesystem.append(relative)
        if not bounded_sqlite:
            for relative in sorted(set(filesystem) - referenced):
                record_issue(_artifact_issue("orphaned", relative))

        issues.sort(key=lambda issue: (str(issue["kind"]), str(issue["artifact"])))

        issue_count = sum(issue_counts.values())
        truncated = issue_count > max_issues
        return {
            "schema_version": WORKFLOW_ARTIFACT_REPORT_SCHEMA_VERSION,
            "status": "clean" if issue_count == 0 else "attention",
            "summary": {
                "registry_records": registry_records,
                "referenced_artifacts": referenced_count if bounded_sqlite else len(referenced),
                "filesystem_artifacts": filesystem_count,
                "healthy": healthy,
                "issue_count": issue_count,
                **issue_counts,
                "truncated": truncated,
            },
            "issues": issues,
        }

    def inspect_run_audit(self, run_id: str = "", *, summary_only: bool = False) -> Dict[str, object]:
        """Compare durable run-state event counts with control-plane audit counts.

        This is intentionally diagnostic only. It never replays a connector or
        rewrites an audit chain; it exposes enough bounded metadata for an
        operator to identify a cross-database interruption safely.
        """

        if summary_only:
            if run_id or self.storage != "sqlite":
                raise ValueError("run audit summary requires a global SQLite window")
            total_runs, summaries = self.executor.store.list_bounded_with_count(MAX_RUN_AUDIT_REPORT_RUNS)
            if len(summaries) != min(total_runs, MAX_RUN_AUDIT_REPORT_RUNS):
                raise ValueError("run audit summary window is incomplete")
            truncated = len(summaries) < total_runs
        elif run_id:
            try:
                summaries = [self.executor.get_run_summary(run_id)]
            except FileNotFoundError as error:
                raise ValueError(f"run not found: {run_id}") from error
            total_runs = 1
            truncated = False
        else:
            total_runs = self.executor.count_runs()
            truncated = total_runs > MAX_RUN_AUDIT_REPORT_RUNS
            summaries = self.executor.list_runs(limit=MAX_RUN_AUDIT_REPORT_RUNS)
        event_counts_by_run = None
        try:
            event_counts_by_run = self.executor.run_event_type_counts([str(row.get("run_id", "")) for row in summaries])
        except (AttributeError, ValueError):
            if summary_only:
                raise ValueError("run audit event counts unavailable") from None
            event_counts_by_run = None

        counts, reports = self._compare_run_audit(
            summaries, event_counts_by_run, read_audit_counts=self.store.audit_event_type_counts,
            include_details=not summary_only, load_run=self.executor.get_run,
        )
        result = {
            "schema_version": RUN_AUDIT_SUMMARY_SCHEMA_VERSION if summary_only else RUN_AUDIT_REPORT_SCHEMA_VERSION,
            "status": "attention" if counts["attention_runs"] or truncated else "clean",
            "summary": {"run_count": total_runs, **counts, "truncated": truncated},
        }
        if not summary_only:
            result["runs"] = reports
        return result

    def inspect_run_audit_page(self, max_items: int = MAX_RUN_AUDIT_PAGE_ITEMS, *, cursor: str = "") -> Dict[str, object]:
        """Walk immutable run IDs without scanning or materializing the whole history."""
        if self.storage != "sqlite":
            raise ValueError("run audit pages require SQLite state")
        return build_run_audit_page(self.executor.store.read_run_audit_page, self.store.audit_event_type_counts,
                                    max_items=max_items, cursor=cursor)

    @staticmethod
    def _compare_run_audit(summaries, event_counts_by_run, *, read_audit_counts, include_details,
                           load_run=None, detail_budget=None):
        run_ids = [str(summary.get("run_id", "")) for summary in summaries]
        audit_by_run = read_audit_counts(run_ids)
        reports = []
        counts = dict.fromkeys(("checked_runs", "attention_runs", "missing_events", "duplicate_events", "unexpected_events"), 0)
        for summary in summaries:
            current_run_id = str(summary.get("run_id", ""))
            if event_counts_by_run is None:
                state = load_run(current_run_id)
                expected = _expected_run_audit_counts(state)
            else:
                expected = _expected_run_audit_counts_from_summary(
                    summary,
                    event_counts_by_run.get(current_run_id, {}),
                )
            observed = Counter(audit_by_run.get(current_run_id, {}))
            missing = _counter_differences(expected, observed)
            excess = _counter_differences(observed, expected)
            missing_total = sum(missing.values())
            duplicate_total = sum(
                count for event_type, count in excess.items() if event_type in expected
            )
            unexpected_total = sum(excess.values()) - duplicate_total
            has_attention = bool(missing or excess)
            if include_details:
                report = {
                    "run_id": current_run_id,
                    "workflow_id": str(summary.get("workflow_id", "")),
                    "workflow_version": str(summary.get("workflow_version", "")),
                    "run_status": str(summary.get("status", "")),
                    "status": "attention" if has_attention else "clean",
                    "expected_event_count": sum(expected.values()),
                    "observed_event_count": sum(observed.values()),
                    "missing": _run_audit_differences(missing.items()),
                    "duplicate": _run_audit_differences((kind, count) for kind, count in excess.items() if kind in expected),
                    "unexpected": _run_audit_differences((kind, count) for kind, count in excess.items() if kind not in expected),
                }
                if detail_budget is not None:
                    detail_budget -= len(json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
                    if detail_budget < 0:
                        if not reports:
                            raise ValueError("run audit page row exceeds response limit")
                        break
                reports.append(report)
            counts["checked_runs"] += 1
            counts["attention_runs"] += int(has_attention)
            counts["missing_events"] += missing_total
            counts["duplicate_events"] += duplicate_total
            counts["unexpected_events"] += unexpected_total
        return counts, reports

    def diff_workflow_versions(
        self, workflow_id: str, from_version: str, to_version: str
    ) -> Dict[str, object]:
        """Return a bounded structural diff without copying workflow values."""

        from_record = self._workflow_record(workflow_id, from_version)
        to_record = self._workflow_record(workflow_id, to_version)
        from_workflow = self.get_workflow(workflow_id, from_version)
        to_workflow = self.get_workflow(workflow_id, to_version)
        changes = workflow_diff_changes(from_workflow, to_workflow)
        return {
            "schema_version": WORKFLOW_DIFF_SCHEMA_VERSION,
            "workflow_id": str(workflow_id),
            "from": _workflow_diff_record(from_record),
            "to": _workflow_diff_record(to_record),
            "changed": bool(changes["sections"]),
            "changes": changes,
        }

    def get_workflow(self, workflow_id: str, version: str) -> Workflow:
        record = self._workflow_record(workflow_id, version)
        return self._read_recorded_workflow(record, workflow_id, version)

    def get_workflow_with_publication_status(
        self, workflow_id: str, version: str,
    ) -> Tuple[Workflow, str]:
        """Read a verified exact artifact and the status of its registry record."""
        record = self._workflow_record(workflow_id, version)
        status = record.get("status")
        if status not in ("published", "deprecated"):
            raise ValueError("workflow registry status is invalid")
        return self._read_recorded_workflow(record, workflow_id, version), status

    def _read_recorded_workflow(
        self, record: WorkflowRecord, workflow_id: str, version: str,
    ) -> Workflow:
        artifact_path = self.state_dir / str(record.get("artifact", ""))
        try:
            if _path_has_symlink_component(self.state_dir, artifact_path):
                raise ValueError("published workflow artifact path is unsafe")
            workflow = read_workflow_artifact(artifact_path)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(
                f"published workflow artifact unavailable: {workflow_id}@{version}"
            ) from error

        expected_checksum = str(record.get("checksum", ""))
        if not expected_checksum:
            raise ValueError(
                f"published workflow artifact checksum unavailable: {workflow_id}@{version}"
            )
        if _checksum(workflow) != expected_checksum:
            raise ValueError(
                f"published workflow artifact checksum mismatch: {workflow_id}@{version}"
            )
        return workflow

    def run_published_workflow(self, workflow_id: str, version: str, trigger: Dict[str, object] = None, *,
                               trigger_fingerprint: str = "") -> RunState:
        record = self._workflow_record(workflow_id, version)
        if record.get("status") != "published":
            raise ValueError(f"workflow version is not published: {workflow_id}@{version}")

        workflow = self.get_workflow(workflow_id, version)
        if trigger:
            try:
                validate_trigger_input(workflow.get("input_schema"), trigger.get("input", {}))
            except InputSchemaValidationError as error:
                raise ValueError(str(error)) from error

        started_at = _now()
        context = trigger_run_context(trigger) if trigger else None
        state = self.executor.run(workflow, context=context,
                                  **({"trigger_fingerprint": trigger_fingerprint} if trigger_fingerprint else {}))
        started_event = {
            "type": "run_started",
            "run_id": state["run_id"],
            "workflow_id": workflow_id,
            "workflow_version": version,
            "timestamp": started_at,
        }
        if trigger:
            started_event.update(trigger_audit_fields(trigger))
        terminal_event = {
            "type": f"run_{state['status']}",
            "run_id": state["run_id"],
            "workflow_id": workflow_id,
            "workflow_version": version,
            "timestamp": _now(),
        }
        if state.get("error_code"):
            terminal_event["error_code"] = str(state["error_code"])
        is_workflow_timeout = state.get("error_code") == "workflow_timeout"
        if is_workflow_timeout:
            terminal_event = _workflow_timeout_audit_event(state, workflow_id, version)
        elif state.get("error_code") == VISIT_LIMIT_CODE or state.get("error_code") in DEADLINES:
            terminal_event["timestamp"] = _terminal_checkpoint_timestamp(state)
        events = (
            [started_event]
            + self._runtime_audit_events(state, workflow_id, version)
            + [terminal_event]
        )
        if is_workflow_timeout:
            # A sweep can repair the committed terminal state before this
            # writer publishes its audit batch. Both use the same payload.
            self._append_missing_audit_events(events)
        else:
            self._append_audit_batch(events)
        return state

    def lookup_trigger_receipt(self, request: Dict[str, object]) -> Optional[Dict[str, object]]:
        """Read a matching completed SQLite claim without admission or registry access."""
        trigger = normalize_trigger_request(request)
        key = str(trigger["idempotency_key"])
        if not key or self.storage != "sqlite":
            raise ValueError("trigger receipt lookup requires SQLite and an idempotency key")
        existing = self._lookup_trigger_claim(str(trigger["workflow_id"]), str(trigger["version"]), key)
        if existing is None:
            return None
        return _replay_trigger_claim(existing, trigger_request_fingerprint(trigger), trigger)

    def lookup_trigger_run(self, request: Dict[str, object]) -> Optional[Dict[str, object]]:
        """Find run-state evidence bound to the exact request, not a replay receipt."""
        trigger = normalize_trigger_request(request)
        if self.storage != "sqlite" or not trigger["idempotency_key"]:
            raise ValueError("trigger run lookup requires SQLite and an idempotency key")
        return self.lookup_bound_trigger_run(str(trigger["workflow_id"]), trigger_request_fingerprint(trigger))

    def lookup_bound_trigger_run(self, workflow_id: str, request_fingerprint: str) -> Optional[Dict[str, object]]:
        """Look up a saved run from a trusted local binding rather than a public input."""
        run = self.executor.lookup_trigger_run(request_fingerprint, workflow_id)
        if run is None:
            return None
        report = {"schema_version": TRIGGER_RUN_REVIEW_SCHEMA_VERSION, **run}
        return report if valid_trigger_run_review(report, workflow_id) else None

    def _lookup_trigger_claim(self, workflow_id: str, requested_version: str, key: str):
        try:
            return self.store.lookup_trigger_idempotency(workflow_id, requested_version, key)
        except (TypeError, ValueError, RecursionError) as error:
            raise TriggerIdempotencyError("unresolved") from error

    def trigger_workflow(self, request: Dict[str, object]) -> Dict[str, object]:
        """Trigger a published workflow through the local control-plane boundary."""

        trigger = normalize_trigger_request(request)
        workflow_id = str(trigger["workflow_id"])
        requested_version = str(trigger["version"])
        workflow_version = self.resolve_workflow_version(workflow_id, requested_version)
        trigger["idempotency_version"] = requested_version
        trigger["version"] = workflow_version
        idempotency_key = str(trigger.get("idempotency_key", ""))
        if self.storage != "sqlite" or not idempotency_key:
            self._validate_trigger_input(workflow_id, workflow_version, trigger.get("input", {}))
            return self._execute_trigger(trigger)

        record = self._workflow_record(workflow_id, workflow_version)
        if record.get("status") != "published":
            raise ValueError(
                f"workflow version is not published: {workflow_id}@{workflow_version}"
            )
        request_fingerprint = trigger_request_fingerprint(trigger)
        idempotency_version = str(trigger.get("idempotency_version", workflow_version))
        def lookup_existing():
            return self._lookup_trigger_claim(workflow_id, idempotency_version, idempotency_key)

        existing = lookup_existing()
        if existing is not None:
            return _replay_trigger_claim(existing, request_fingerprint, trigger)
        try:
            self._validate_trigger_input(workflow_id, workflow_version, trigger.get("input", {}))
        except ValueError:
            # Another request may have claimed this key after the first read.
            existing = lookup_existing()
            if existing is not None:
                return _replay_trigger_claim(existing, request_fingerprint, trigger)
            raise
        try:
            claim = self.store.claim_trigger_idempotency(
                workflow_id,
                idempotency_version,
                idempotency_key,
                request_fingerprint,
            )
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            # A completed ledger row with an invalid replay document is not
            # safe to execute again. Keep the public idempotency contract
            # fail-closed instead of exposing a storage/parser traceback.
            raise TriggerIdempotencyError("unresolved") from error
        if str(claim.get("request_fingerprint", "")) != request_fingerprint:
            raise TriggerIdempotencyError("conflict")
        if str(claim.get("status", "")) != "claimed":
            return _replay_trigger_claim(claim, request_fingerprint, trigger)

        try:
            response = self._execute_trigger(trigger, trigger_fingerprint=request_fingerprint)
            self.store.complete_trigger_idempotency(
                workflow_id,
                idempotency_version,
                idempotency_key,
                request_fingerprint,
                response,
            )
            return response
        except BaseException:
            self.store.mark_trigger_idempotency_unresolved(
                workflow_id,
                idempotency_version,
                idempotency_key,
                request_fingerprint,
            )
            raise

    def resolve_workflow_version(self, workflow_id: str, version: str) -> str:
        """Resolve an exact version or a published stable alias to its version."""

        requested = str(version)
        resolver = getattr(self.store, "resolve_workflow_version", None)
        if callable(resolver):
            return str(resolver(workflow_id, requested))
        index = self._load_index()
        if _record_key(workflow_id, requested) in index:
            return requested
        matches = [
            str(record.get("version", ""))
            for record in index.values()
            if str(record.get("workflow_id", "")) == str(workflow_id)
            and record.get("status") == "published"
            and requested in _record_aliases(record)
        ]
        if len(matches) > 1:
            raise ValueError(f"workflow alias is ambiguous: {workflow_id}@{requested}")
        return matches[0] if matches else requested

    def _execute_trigger(self, trigger: Dict[str, object], *, trigger_fingerprint: str = "") -> Dict[str, object]:
        state = self.run_published_workflow(
            str(trigger["workflow_id"]),
            str(trigger["version"]),
            trigger=trigger,
            **({"trigger_fingerprint": trigger_fingerprint} if trigger_fingerprint else {}),
        )
        return trigger_response(trigger, state)

    def _validate_trigger_input(self, workflow_id: str, version: str, value: object) -> None:
        record = self._workflow_record(workflow_id, version)
        if record.get("status") != "published":
            raise ValueError(f"workflow version is not published: {workflow_id}@{version}")
        workflow = self.get_workflow(workflow_id, version)
        try:
            validate_trigger_input(workflow.get("input_schema"), value)
        except InputSchemaValidationError as error:
            raise ValueError(str(error)) from error

    def resume_published_run(
        self, run_id: str, approved: bool = True, *, expected_waiting_sequence: int = None
    ) -> RunState:
        if expected_waiting_sequence is not None:
            normalize_expected_waiting_sequence(expected_waiting_sequence)
        if not isinstance(approved, bool):
            raise ValueError('approved must be a boolean')
        current = self.executor.get_run(run_id)
        return self._resume_published_snapshot(run_id, current, approved, expected_waiting_sequence)

    def _resume_published_snapshot(self, run_id, current, approved, expected_waiting_sequence):
        """Carry one loaded decision target through audit recovery and the executor's atomic claim."""
        workflow_id = str(current.get("workflow_id", "workflow"))
        workflow_version = str(current.get("workflow_version", "0.1.0"))
        self._workflow_record(workflow_id, workflow_version)

        resume_index = _last_run_event_index(current, "human_gate_resumed")
        latest_resumed = current["events"][resume_index] if resume_index is not None else None
        bound_current = (expected_waiting_sequence is not None
                         and _current_waiting_sequence(current) == expected_waiting_sequence)
        bound_retry = (expected_waiting_sequence is not None and latest_resumed is not None
                       and latest_resumed.get('approved') is approved
                       and _waiting_sequence_before_latest_resume(current) == expected_waiting_sequence)
        if expected_waiting_sequence is not None and not (bound_current or bound_retry):
            raise ExecutionFencedError('execution ownership was fenced')
        status = current.get("status")
        if status != "waiting":
            # A committed decision is visible before its connector returns. The
            # live writer still owns that segment; there is no audit batch to
            # repair yet. Only the recorded choice may repair a settled stop.
            if (status not in ("completed", "failed", "cancelled", "interrupted")
                    or latest_resumed is None or latest_resumed.get("approved") is not approved):
                raise ValueError(f"run {run_id} is not waiting")
        if latest_resumed is not None:
            recovery_events = self._resume_audit_events(
                current,
                workflow_id,
                workflow_version,
                start_index=resume_index,
                approved=latest_resumed.get("approved"),
            )
            missing = self._missing_resume_audit_events(current, recovery_events)
            if missing:
                # Repair a committed decision without replay. A legacy request
                # or matching old-gate retry returns only that repair; an
                # explicitly bound current-gate decision may continue below.
                self._append_missing_audit_events(missing)
                if not bound_current:
                    return current

        if expected_waiting_sequence is not None and not bound_current:
            # An already-audited old decision never becomes a new gate decision.
            raise ExecutionFencedError('execution ownership was fenced')

        if status != "waiting":
            raise ValueError(f"run {run_id} is not waiting")

        previous_event_count = (
            len(current.get("events", []))
            if isinstance(current.get("events"), list)
            else 0
        )
        state = self.executor.resume(run_id, approved=approved, expected_state=current)
        events = state.get("events")
        if not isinstance(events, list) or not any(
            isinstance(event, dict) and event.get("type") == "human_gate_resumed"
            for event in events[previous_event_count:]
        ):
            # A cancellation can win before a legacy ownerless resume saves.
            # Project only a decision actually present in this run segment.
            return state
        self._append_missing_audit_events(
            self._resume_audit_events(
                state,
                workflow_id,
                workflow_version,
                start_index=previous_event_count,
                approved=approved,
            )
        )
        return state

    def _missing_resume_audit_events(self, state: RunState, batch: List[AuditEvent]) -> List[AuditEvent]:
        missing = self._missing_audit_events(batch)
        if state.get("status") != "waiting" or not missing or missing[-1]["type"] != "run_waiting":
            return missing

        # Old writers used their UTC wall clock for the batch's last row. Only
        # recognize that row in the *same decision batch*, never by type alone.
        durable = Counter(e["type"] for e in state["events"] if isinstance(e, dict)
                          and e.get("type") in ("human_gate_resumed", "human_gate_waiting"))
        decision_ordinal = durable["human_gate_resumed"]
        wait_ordinal = durable["human_gate_waiting"]
        resumes = waits = 0
        matched = None
        for row in self.store.iter_run_audit_events(state["run_id"]):
            kind = row.get("type")
            if kind == "run_resumed":
                resumes += 1
                matched = 0 if resumes == decision_ordinal else None
            if kind == "run_waiting":
                waits += 1
            if matched is None or matched == len(batch):
                continue
            expected = batch[matched]
            if matched == len(batch) - 1:
                if not _writer_utc_timestamp(row.get("timestamp")):
                    matched = None
                    continue
                row = dict(row, timestamp=expected["timestamp"])
            # Match canonical JSON types as well as values (true is not 1).
            if json.dumps(row, sort_keys=True) == json.dumps(expected, sort_keys=True):
                matched += 1
            else:
                matched = None

        if (len(missing) == 1 and matched == len(batch)
                and resumes == decision_ordinal and waits == wait_ordinal):
            return []
        if waits == wait_ordinal - 1:
            if resumes == decision_ordinal - 1 and len(missing) == len(batch):
                return missing  # The previous decision committed only to the run store.
            if resumes == decision_ordinal and matched is not None and missing == batch[matched:]:
                return missing  # Only an ordered prefix made it to the audit store.
        # A contradictory or already duplicated wait cannot be repaired by
        # appending another one. Leave both stores exactly as found.
        raise WaitingAuditConflict("waiting run audit requires review")

    def _resume_audit_events(
        self,
        state: RunState,
        workflow_id: str,
        workflow_version: str,
        start_index: int,
        approved: bool,
    ) -> List[AuditEvent]:
        run_id = str(state.get("run_id", ""))
        resumed = state["events"][start_index]
        resumed_timestamp = resumed.get("timestamp") if isinstance(resumed, dict) else None
        if (not isinstance(resumed_timestamp, str) or not resumed_timestamp
                or resumed.get("type") != "human_gate_resumed" or type(approved) is not bool
                or resumed.get("approved") is not approved):
            raise ValueError(f"run {run_id} is not waiting; decision audit evidence unavailable")
        if state["status"] == "waiting":
            wait_index = _last_run_event_index(state, "human_gate_waiting")
            if wait_index is None or wait_index <= start_index:
                raise WaitingAuditConflict("waiting run audit requires review")
            wait = state["events"][wait_index]
            terminal_timestamp = wait.get("timestamp")
            if (wait.get("node_id") != state.get("current_node")
                    or not isinstance(terminal_timestamp, str) or not terminal_timestamp):
                raise WaitingAuditConflict("waiting run audit requires review")
        else:
            terminal_timestamp = _terminal_checkpoint_timestamp(state)
        terminal_event = {
            "type": f"run_{state['status']}",
            "run_id": run_id,
            "workflow_id": workflow_id,
            "workflow_version": workflow_version,
            "timestamp": terminal_timestamp,
        }
        if state.get("error_code"):
            terminal_event["error_code"] = str(state["error_code"])
        return (
            [
                {
                    "type": "run_resumed",
                    "execution": "enforced",
                    "run_id": run_id,
                    "workflow_id": workflow_id,
                    "workflow_version": workflow_version,
                    "approved": approved,
                    "timestamp": resumed_timestamp,
                }
            ]
            + self._runtime_audit_events(
                state,
                workflow_id,
                workflow_version,
                start_index=start_index,
                require_saved_time=True,
            )
            + [terminal_event]
        )

    def cancel_published_run(self, run_id: str) -> RunState:
        """Request an idempotent cancellation without accepting arbitrary reason text."""

        current = self.executor.get_run(run_id)
        workflow_id = str(current.get("workflow_id", "workflow"))
        workflow_version = str(current.get("workflow_version", "0.1.0"))
        self._workflow_record(workflow_id, workflow_version)
        state, _newly_requested = self.executor.request_cancel(run_id)
        events = [
            {
                "type": "run_cancel_requested",
                "run_id": run_id,
                "workflow_id": workflow_id,
                "workflow_version": workflow_version,
                "timestamp": _last_run_event_timestamp(
                    state, "run_cancel_requested"
                )
                or _now(),
            }
        ]
        if state["status"] == "cancelled":
            events.append(
                {
                    "type": "run_cancelled",
                    "run_id": run_id,
                    "workflow_id": workflow_id,
                    "workflow_version": workflow_version,
                    "timestamp": _last_run_event_timestamp(state, "run_cancelled")
                    or _now(),
                }
            )
        self._append_missing_audit_event_types(run_id, events)
        return state

    def list_runs(self, limit: int = None) -> List[RunState]:
        return self.executor.list_runs(limit=limit)

    def get_run(self, run_id: str) -> RunState:
        return self.executor.get_run(run_id)

    def read_recorded_approval(self, run_id: str, waiting_sequence: int) -> Optional[bool]:
        """Inspect the indexed SQLite gate evidence without replay or audit repair."""
        if self.storage != "sqlite":
            raise ValueError("approval outcome requires SQLite state")
        return self.executor.store.read_recorded_approval(run_id, waiting_sequence)

    def recover_interrupted_runs(self) -> int:
        """Fence abandoned service executions and expose their unknown outcome."""

        recovered = self.executor.recover_interrupted_runs()
        self.reconcile_interrupted_run_audits()
        return len(recovered)

    def recover_interrupted_runs_batch(
        self, max_items: int, *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[List[RunState], int]:
        """Fence at most one bounded batch without replaying audit repair."""

        guard_options = {"write_guard": write_guard} if write_guard is not None else {}
        return self.executor.recover_interrupted_runs_batch(max_items, **guard_options)

    def reconcile_interrupted_run_audits(self) -> int:
        """Repair missing control-plane evidence for interrupted states."""

        repaired = 0
        after_run_id = ""
        while True:
            batch_repaired, processed, next_run_id = (
                self.reconcile_interrupted_run_audits_batch(
                    MAX_INTERRUPTED_RECOVERY_BATCH,
                    after_run_id=after_run_id,
                )
            )
            repaired += batch_repaired
            if processed < MAX_INTERRUPTED_RECOVERY_BATCH:
                break
            if not next_run_id or next_run_id == after_run_id:
                break
            after_run_id = next_run_id
        return repaired

    def reconcile_interrupted_run_audits_batch(
        self, max_items: int, after_run_id: str = "", *, write_guard: Optional[Callable[[], None]] = None,
    ) -> Tuple[int, int, str]:
        """Repair one bounded cursor page of interrupted-run audit evidence."""

        _validate_interrupted_reconciliation_limit(max_items)
        repaired_events = []
        processed = 0
        next_run_id = str(after_run_id or "")
        for state in self.executor.iter_interrupted_runs(after_run_id=next_run_id):
            processed += 1
            run_id = str(state.get("run_id", ""))
            if run_id:
                next_run_id = run_id
            interruption = next(
                (
                    event
                    for event in state.get("events", [])
                    if isinstance(event, dict)
                    and event.get("type") == "run_interrupted"
                ),
                None,
            )
            if (
                run_id
                and interruption
                and not self.store.audit_event_type_exists_for_run(
                    run_id, "run_interrupted"
                )
            ):
                repaired_events.append(
                    {
                        "type": "run_interrupted",
                        "run_id": run_id,
                        "workflow_id": str(
                            state.get("workflow_id", "workflow")
                        ),
                        "workflow_version": str(
                            state.get("workflow_version", "0.1.0")
                        ),
                        "timestamp": str(interruption.get("timestamp", ""))
                        or _now(),
                    }
                )
            if processed >= max_items:
                break
        guard_options = {"write_guard": write_guard} if write_guard is not None else {}
        self._append_missing_audit_events(repaired_events, **guard_options)
        return len(repaired_events), processed, next_run_id

    def expire_workflow_deadlines(
        self, now: str = None, limit: int = MAX_WORKFLOW_DEADLINE_SWEEP_RUNS, *,
        write_guard: Optional[Callable[[], None]] = None,
    ) -> Dict[str, int]:
        """Expire waiting deadlines and reconcile their terminal audit evidence."""

        guard_options = {"write_guard": write_guard} if write_guard is not None else {}
        expired = self.executor.expire_workflow_deadlines(now=now, limit=limit, **guard_options)
        candidates = {
            str(state.get("run_id", "")): state
            for state in expired
            if str(state.get("run_id", ""))
        }
        next_after = ""
        if self.storage == "sqlite":
            # Reconciliation has its own bounded budget so a steady stream
            # of new expiries cannot indefinitely starve older repairs.
            historical_ids, next_after = self.executor.workflow_timeout_page(
                limit, self._workflow_timeout_audit_after
            )
            for run_id in historical_ids:
                candidates.setdefault(run_id, None)
        else:
            remaining = max(0, int(limit) - len(candidates))
            historical = self.executor.list_workflow_timeout_runs(limit=remaining) if remaining else []
            for state in historical:
                run_id = str(state.get("run_id", ""))
                if run_id:
                    candidates.setdefault(run_id, state)
        audit_events = []
        for run_id, state in candidates.items():
            # Older versions could emit the same terminal type with another
            # timestamp. Preserve that evidence rather than adding a second.
            if self.store.audit_event_type_exists_for_run(run_id, "run_failed"):
                continue
            if state is None:
                state = self.executor.get_run(run_id)
                if (state.get("run_id") != run_id or state.get("status") != "failed"
                        or state.get("error_code") != "workflow_timeout"):
                    continue
            audit_events.append(
                _workflow_timeout_audit_event(
                    state,
                    str(state.get("workflow_id", "workflow")),
                    str(state.get("workflow_version", "0.1.0")),
                )
            )
        self._append_missing_audit_events(audit_events, **guard_options)
        if write_guard is not None:
            write_guard()
        self._workflow_timeout_audit_after = next_after
        return {
            "expired_count": len(expired),
            "audit_candidate_count": len(candidates),
        }

    def list_audit_events(
        self,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
        limit: int = None,
    ) -> List[AuditEvent]:
        return self.store.list_audit_events(
            workflow_id=workflow_id,
            version=version,
            run_id=run_id,
            event_type=event_type,
            limit=limit,
        )

    def audit_page(
        self,
        max_items: int,
        *,
        before_sequence: int = 0,
        workflow_id: str = "",
        version: str = "",
        run_id: str = "",
        event_type: str = "",
    ) -> Dict[str, object]:
        """Read a bounded SQLite audit page without exposing raw state."""

        reader = getattr(self.store, "audit_page", None)
        if not callable(reader):
            raise ValueError("audit event pages require sqlite storage")
        return reader(
            max_items,
            before_sequence=before_sequence,
            workflow_id=workflow_id,
            version=version,
            run_id=run_id,
            event_type=event_type,
        )

    def verify_audit_integrity(self) -> Dict[str, object]:
        """Verify the storage-backed audit evidence without exposing payloads."""

        return self.store.verify_audit_integrity()

    def record_ingress_authentication(
        self,
        authenticated: bool,
        method: str,
        route: str,
        reason: str = "",
    ) -> None:
        """Persist allowlisted authentication evidence without request credentials."""

        normalized_method = str(method).upper()
        if normalized_method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            normalized_method = "OTHER"
        normalized_route = str(route)
        if normalized_route not in {
            "workflow_trigger",
            "run_cancel",
            "run_resume",
            "run_list",
            "run_page",
            "run_detail",
            "recurring_schedule_create",
            "recurring_schedule_action",
            "recurring_schedule_update",
            "recurring_schedule_patch",
            "recurring_schedule_delete",
            "recurring_schedule_dispatch_review",
            "workflow_release",
            "workflow_promotion",
            "workflow_deprecation",
            "unknown",
        }:
            normalized_route = "unknown"
        normalized_reason = str(reason)
        if normalized_reason not in {"missing_or_malformed", "invalid", "provider_unavailable"}:
            normalized_reason = "unspecified"
        event = {
            "type": "ingress_authenticated" if authenticated else "ingress_authentication_denied",
            "method": normalized_method,
            "route": normalized_route,
            "timestamp": _now(),
        }
        if not authenticated:
            event["reason"] = normalized_reason
        self._append_audit(event)

    def record_recurring_schedule_change(
        self,
        schedule_id: str,
        enabled: bool,
        changed: bool,
    ) -> None:
        """Persist bounded evidence for an authenticated schedule mutation."""

        normalized_id = str(schedule_id)
        if (
            not normalized_id
            or len(normalized_id) > 128
            or any(not (char.isalnum() or char in {"-", "_", "."}) for char in normalized_id)
        ):
            raise ValueError("schedule_id must be a safe schedule identifier")
        if not isinstance(enabled, bool) or not isinstance(changed, bool):
            raise ValueError("schedule mutation state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_updated",
                "schedule_id": normalized_id,
                "enabled": enabled,
                "changed": changed,
                "timestamp": _now(),
            }
        )

    def record_recurring_schedule_created(
        self,
        schedule_id: str,
        created: bool,
    ) -> None:
        """Persist bounded evidence for a remote schedule create or replay."""

        normalized_id = str(schedule_id)
        if (
            not normalized_id
            or len(normalized_id) > 128
            or any(not (char.isalnum() or char in {"-", "_", "."}) for char in normalized_id)
        ):
            raise ValueError("schedule_id must be a safe schedule identifier")
        if not isinstance(created, bool):
            raise ValueError("schedule creation state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_created",
                "schedule_id": normalized_id,
                "created": created,
                "timestamp": _now(),
            }
        )

    def record_recurring_schedule_patched(
        self,
        schedule_id: str,
        changed: bool,
    ) -> None:
        """Persist bounded evidence for a remote safe schedule patch."""

        normalized_id = str(schedule_id)
        if (
            not normalized_id
            or len(normalized_id) > 128
            or any(not (char.isalnum() or char in {"-", "_", "."}) for char in normalized_id)
        ):
            raise ValueError("schedule_id must be a safe schedule identifier")
        if not isinstance(changed, bool):
            raise ValueError("recurring schedule patch state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_patched",
                "schedule_id": normalized_id,
                "changed": changed,
                "timestamp": _now(),
            }
        )

    def record_recurring_schedule_definition_updated(
        self,
        schedule_id: str,
        changed: bool,
    ) -> None:
        """Persist value-free evidence for a remote definition update."""

        normalized_id = str(schedule_id)
        if (
            not normalized_id
            or len(normalized_id) > 128
            or any(not (char.isalnum() or char in {"-", "_", "."}) for char in normalized_id)
        ):
            raise ValueError("schedule_id must be a safe schedule identifier")
        if not isinstance(changed, bool):
            raise ValueError("schedule update state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_definition_updated",
                "schedule_id": normalized_id,
                "changed": changed,
                "timestamp": _now(),
            }
        )

    def record_recurring_schedule_deleted(
        self,
        schedule_id: str,
        deleted: bool,
    ) -> None:
        """Persist value-free evidence for a remote schedule retirement."""

        normalized_id = str(schedule_id)
        if (
            not normalized_id
            or len(normalized_id) > 128
            or any(not (char.isalnum() or char in {"-", "_", "."}) for char in normalized_id)
        ):
            raise ValueError("schedule_id must be a safe schedule identifier")
        if not isinstance(deleted, bool):
            raise ValueError("schedule deletion state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_deleted",
                "schedule_id": normalized_id,
                "deleted": deleted,
                "timestamp": _now(),
            }
        )

    def record_recurring_schedule_dispatch_review(
        self,
        dispatch_id: str,
        schedule_id: str,
        outcome: str,
        changed: bool,
    ) -> None:
        """Persist bounded evidence for an explicit uncertain-dispatch review."""

        normalized_dispatch_id = str(dispatch_id)
        normalized_schedule_id = str(schedule_id)
        for value, label in (
            (normalized_dispatch_id, "dispatch_id"),
            (normalized_schedule_id, "schedule_id"),
        ):
            if (
                not value
                or len(value) > 128
                or any(not (char.isalnum() or char in {"-", "_", "."}) for char in value)
            ):
                raise ValueError(f"{label} must be a safe identifier")
        if not isinstance(outcome, str) or outcome not in {
            "effect_confirmed", "effect_not_observed", "no_conclusion"
        }:
            raise ValueError("recurring dispatch review outcome is invalid")
        if not isinstance(changed, bool):
            raise ValueError("recurring dispatch review state must be boolean")
        self._append_audit(
            {
                "type": "recurring_schedule_dispatch_reviewed",
                "dispatch_id": normalized_dispatch_id,
                "schedule_id": normalized_schedule_id,
                "outcome": outcome,
                "changed": changed,
                "timestamp": _now(),
            }
        )

    def list_connectors(self) -> List[Dict[str, object]]:
        if self.connectors_path.exists():
            connectors = _load_json(self.connectors_path)
            if isinstance(connectors, list):
                return connectors
        if self.connector_runtime is not None:
            return self.connector_runtime.list_connectors()
        return default_connectors()

    def _workflow_record(self, workflow_id: str, version: str) -> WorkflowRecord:
        direct = getattr(self.store, "get_workflow_record", None)
        if callable(direct):
            return direct(workflow_id, version)
        index = self._load_index()
        key = _record_key(workflow_id, version)
        if key not in index:
            raise ValueError(f"workflow version not found: {workflow_id}@{version}")
        return index[key]

    def _artifact_path(self, workflow_id: str, version: str) -> Path:
        return self.workflows_dir / _safe_name(workflow_id) / f"{_safe_name(version)}.json"

    def _load_index(self) -> Dict[str, WorkflowRecord]:
        return self.store.load_index()

    def _save_index(self, index: Dict[str, WorkflowRecord]) -> None:
        self.store.save_index(index)

    def _append_audit(self, event: AuditEvent) -> None:
        self.store.append_audit(event)

    def _append_audit_batch(self, events: List[AuditEvent]) -> None:
        if not events:
            return
        self.store.append_audit_batch(events)

    def _missing_audit_events(self, events: List[AuditEvent]) -> List[AuditEvent]:
        """Return only canonical audit payloads absent from the control store."""

        return [event for event in events if not self.store.audit_event_exists(event)]

    def _append_missing_audit_events(
        self, events: List[AuditEvent], *, write_guard: Optional[Callable[[], None]] = None,
    ) -> None:
        missing = self._missing_audit_events(events)
        if not missing:
            return
        append_if_missing = getattr(self.store, "append_audit_batch_if_missing", None)
        if callable(append_if_missing):
            append_if_missing(missing, **({"write_guard": write_guard} if write_guard is not None else {}))
            return
        if write_guard is not None:
            write_guard()
        self._append_audit_batch(missing)

    def _append_missing_audit_event_types(
        self, run_id: str, events: List[AuditEvent]
    ) -> None:
        """Repair one-run lifecycle evidence without duplicating old timestamps."""

        observed = Counter(self.store.audit_event_type_counts([str(run_id)]).get(str(run_id), {}))
        missing = []
        for event in events:
            event_type = str(event.get("type", "event"))
            if observed.get(event_type, 0):
                observed[event_type] -= 1
            else:
                missing.append(event)
        self._append_missing_audit_events(missing)

    def _append_runtime_audit_events(
        self,
        state: RunState,
        workflow_id: str,
        workflow_version: str,
        start_index: int = 0,
    ) -> None:
        self._append_audit_batch(
            self._runtime_audit_events(
                state,
                workflow_id,
                workflow_version,
                start_index=start_index,
            )
        )

    def _runtime_audit_events(
        self,
        state: RunState,
        workflow_id: str,
        workflow_version: str,
        start_index: int = 0,
        *,
        require_saved_time: bool = False,
    ) -> List[AuditEvent]:
        events = state.get("events", [])
        projected = []
        if not isinstance(events, list):
            return projected
        run_id = str(state.get("run_id", ""))
        for event in events[start_index:]:
            if not isinstance(event, dict):
                continue
            event_type = runtime_audit_event_type(event)
            if not _promote_runtime_event(event_type):
                continue
            timestamp = event.get("timestamp")
            if require_saved_time and (not isinstance(timestamp, str) or not timestamp):
                raise ValueError(f"run {run_id} is not waiting; decision audit evidence unavailable")
            audit_event = {
                "type": event_type,
                "run_id": run_id,
                "workflow_id": workflow_id,
                "workflow_version": workflow_version,
                "node_id": event.get("node_id", ""),
                "timestamp": timestamp if "timestamp" in event else _now(),
            }
            for key in (
                "connector_id",
                "connector_kind",
                "connector_status",
                "attempt",
                "next_attempt",
                "max_attempts",
                "backoff_ms",
                "target",
                "fallback_target",
                "error",
                "input_mapping_status",
                "input_mapping_keys",
                "credential_status",
                "credential_handles",
                "connector_metadata",
                "execution",
                "branch_index",
            ):
                if key in event:
                    audit_event[key] = event[key]
            projected.append(audit_event)
        return projected


def _workflow_identity(workflow: Workflow) -> tuple:
    workflow_meta = workflow.get("workflow")
    if not isinstance(workflow_meta, dict):
        raise ValueError("workflow.workflow must be an object")

    workflow_id = workflow_meta.get("id")
    version = workflow_meta.get("version")
    if not workflow_id:
        raise ValueError("workflow.workflow.id is required")
    if not version:
        raise ValueError("workflow.workflow.version is required")
    return str(workflow_id), str(version)


def _record_key(workflow_id: str, version: str) -> str:
    return f"{workflow_id}@{version}"


_WORKFLOW_ALIAS_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")
MAX_WORKFLOW_ALIAS_BYTES = 64


def _normalize_deprecation_precondition(
    expected_checksum: str,
    expected_aliases: Optional[List[str]],
) -> Tuple[str, Optional[List[str]]]:
    """Validate and canonicalize the optional deprecation CAS fields."""

    if not isinstance(expected_checksum, str):
        raise ValueError("expected_checksum must be a string")
    if not expected_checksum and expected_aliases is None:
        return "", None
    if not expected_checksum or expected_aliases is None:
        raise ValueError("workflow deprecation precondition is incomplete")
    if (
        len(expected_checksum) != 64
        or any(char not in "0123456789abcdef" for char in expected_checksum)
    ):
        raise ValueError("expected_checksum must be a lowercase SHA-256 digest")
    if not isinstance(expected_aliases, list) or len(expected_aliases) > 16:
        raise ValueError("expected_aliases must be a list of at most 16 aliases")
    normalized = []
    seen = set()
    for alias in expected_aliases:
        if not isinstance(alias, str):
            raise ValueError("expected_aliases must contain strings")
        normalized_alias = _normalize_workflow_alias(alias)
        if normalized_alias in seen:
            raise ValueError("expected_aliases must be unique")
        seen.add(normalized_alias)
        normalized.append(normalized_alias)
    return expected_checksum, sorted(normalized)


def _normalize_workflow_alias(alias: str) -> str:
    value = str(alias).strip()
    if (
        len(value.encode("utf-8")) > MAX_WORKFLOW_ALIAS_BYTES
        or not _WORKFLOW_ALIAS_PATTERN.fullmatch(value)
    ):
        raise ValueError(
            "workflow alias must start with a lowercase letter and contain only "
            "lowercase letters, numbers, ., _, or - (at most 64 UTF-8 bytes)"
        )
    return value


def _record_aliases(record: WorkflowRecord) -> List[str]:
    value = record.get("aliases", [])
    if not isinstance(value, list):
        return []
    aliases = []
    seen = set()
    for alias in value:
        text = str(alias)
        if text and text not in seen:
            aliases.append(text)
            seen.add(text)
    return aliases


def _published_alias_versions(
    index: Dict[str, WorkflowRecord], workflow_id: str, alias: str
) -> List[str]:
    versions = {
        str(record.get("version", ""))
        for record in index.values()
        if str(record.get("workflow_id", "")) == str(workflow_id)
        and record.get("status") == "published"
        and alias in _record_aliases(record)
    }
    return sorted(version for version in versions if version)


def _workflow_diff_record(record: WorkflowRecord) -> Dict[str, object]:
    return {
        "version": str(record.get("version", "")),
        "status": str(record.get("status", "")),
        "checksum": str(record.get("checksum", "")),
        "aliases": sorted(_record_aliases(record)),
    }


def _checksum(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ensure_immutable_artifact(
    path: Path,
    workflow: Workflow,
    checksum: str,
    *,
    workflow_id: str,
    version: str,
    root: Path,
) -> bool:
    """Create one artifact without allowing a concurrent writer to replace it."""

    payload = encode_workflow_artifact(workflow)

    def verify_existing() -> None:
        if _path_has_symlink_component(root, path):
            raise ValueError(
                f"published workflow artifact unavailable: {workflow_id}@{version}"
            )
        try:
            existing = read_workflow_artifact(path)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(
                f"published workflow artifact unavailable: {workflow_id}@{version}"
            ) from error
        if _checksum(existing) != checksum:
            raise ValueError(
                f"published workflow version is immutable: {workflow_id}@{version}"
            )

    if _path_has_symlink_component(root, path):
        raise ValueError(
            f"published workflow artifact unavailable: {workflow_id}@{version}"
        )
    if path.exists():
        verify_existing()
        return False

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    descriptor_open = True
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor_open = False
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary_name, str(path))
            return True
        except FileExistsError:
            verify_existing()
        except OSError as error:
            raise ValueError(
                f"published workflow artifact unavailable: {workflow_id}@{version}"
            ) from error
    finally:
        if descriptor_open:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _safe_artifact_reference(value: object):
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    relative = PurePosixPath(value)
    if (
        relative.is_absolute()
        or relative.suffix != ".json"
        or not relative.parts
        or relative.parts[0] != "workflows"
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        return None
    normalized = relative.as_posix()
    if normalized == "workflows/index.json":
        return None
    return normalized


def _inspect_artifact_file(state_dir: Path, path: Path, checksum: str):
    if _path_has_symlink_component(state_dir, path):
        return "unsafe_artifact"
    try:
        details = path.lstat()
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unsafe_artifact"
    if not stat.S_ISREG(details.st_mode):
        return "unsafe_artifact"
    if details.st_size > MAX_WORKFLOW_ARTIFACT_BYTES:
        return "oversized"
    try:
        workflow = read_workflow_artifact(path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return "invalid_json"
    if not checksum or _checksum(workflow) != checksum:
        return "checksum_mismatch"
    return None


def _path_has_symlink_component(root: Path, path: Path) -> bool:
    try:
        relative = Path(path).relative_to(Path(root))
    except ValueError:
        return True
    current = Path(root)
    try:
        if stat.S_ISLNK(current.lstat().st_mode):
            return True
    except OSError:
        return True
    for part in relative.parts:
        current = current / part
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def _iter_workflow_artifacts(root: Path, state_dir: Path):
    if not root.exists() or root.is_symlink():
        return
    for base, directories, filenames in os.walk(root, topdown=True, followlinks=False):
        directories[:] = [
            name for name in directories
            if not (Path(base) / name).is_symlink()
        ]
        for name in filenames:
            if not name.endswith(".json"):
                continue
            path = Path(base) / name
            try:
                relative = path.relative_to(state_dir).as_posix()
            except ValueError:
                continue
            if relative != "workflows/index.json":
                yield relative


def _artifact_issue(kind: str, artifact: object, workflow_id: str = "", version: str = ""):
    issue = {"kind": str(kind), "artifact": str(artifact or "")}
    if workflow_id or version:
        issue["workflow_id"] = workflow_id
        issue["version"] = version
    return issue


def _validate_artifact_issue_limit(max_issues: object) -> None:
    if (
        isinstance(max_issues, bool)
        or not isinstance(max_issues, int)
        or max_issues <= 0
        or max_issues > MAX_WORKFLOW_ARTIFACT_REPORT_ISSUES
    ):
        raise ValueError("max_issues must be a positive bounded integer")


def _validate_interrupted_reconciliation_limit(max_items: object) -> None:
    if (
        isinstance(max_items, bool)
        or not isinstance(max_items, int)
        or not 1 <= max_items <= MAX_INTERRUPTED_RECOVERY_BATCH
    ):
        raise ValueError(
            "interrupted reconciliation limit must be an integer from 1 through "
            f"{MAX_INTERRUPTED_RECOVERY_BATCH}"
        )


def _retain_artifact_issue(
    issues: List[Dict[str, object]],
    issue: Dict[str, object],
    max_issues: int,
) -> None:
    """Keep the lexicographically first issue window without full accumulation."""

    if len(issues) < max_issues:
        issues.append(issue)
        return
    candidate_key = (str(issue.get("kind", "")), str(issue.get("artifact", "")))
    worst_index, worst_issue = max(
        enumerate(issues),
        key=lambda item: (
            str(item[1].get("kind", "")),
            str(item[1].get("artifact", "")),
        ),
    )
    worst_key = (
        str(worst_issue.get("kind", "")),
        str(worst_issue.get("artifact", "")),
    )
    if candidate_key < worst_key:
        issues[worst_index] = issue


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _safe_name(value: str) -> str:
    text = str(value)
    if text in {"", ".", ".."}:
        raise ValueError("workflow id and version must map to a safe path segment")
    if (
        len(text.encode("utf-8")) <= 120
        and all(char.isalnum() or char in {"-", "_", "."} for char in text)
    ):
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
    return f"identity_{digest}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _writer_utc_timestamp(value: object) -> bool:
    """Accept exactly the format produced by the historical _now writer."""
    if not isinstance(value, str) or len(value) not in (25, 32):
        return False
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return False
    return timestamp.tzinfo == timezone.utc and timestamp.isoformat() == value


def _promote_runtime_event(event_type: str) -> bool:
    return event_type.startswith("connector_") or event_type in {
        "node_completed",
        "decision_evaluated",
        "node_retrying",
        "node_recovered",
        "node_failed",
        "node_fallback",
    }


def build_run_audit_page(read_run_page, read_audit_counts, *, max_items: int, cursor: str = "") -> Dict[str, object]:
    """Build the same bounded page from service reads or pinned offline snapshots."""
    after_run_id = run_audit_page_position(max_items, cursor)
    summaries, event_counts, has_more = read_run_page(max_items, after_run_id=after_run_id)
    if any(not _RUN_AUDIT_ID.fullmatch(row["run_id"]) for row in summaries):
        raise ValueError("run audit page projection is invalid")
    counts, reports = LocalControlPlane._compare_run_audit(
        summaries, event_counts, read_audit_counts=read_audit_counts, include_details=True,
        # The remaining fixed envelope (counts and one bounded cursor) fits in 2 KiB.
        detail_budget=MAX_RUN_AUDIT_PAGE_RESPONSE_BYTES - 2048,
    )
    has_more = has_more or len(reports) < len(summaries)
    return {
        "schema_version": RUN_AUDIT_PAGE_SCHEMA_VERSION,
        "status": "attention" if counts["attention_runs"] else "clean",
        "summary": counts,
        "runs": reports,
        "window": {"max_items": max_items, "has_more": has_more,
                   "next_cursor": run_audit_page_cursor(reports[-1]["run_id"]) if has_more else None},
    }


def _run_audit_differences(items):
    return [{"type": kind, "count": count} for kind, count in sorted(items)[:MAX_RUN_AUDIT_REPORT_TYPES]]


def _expected_run_audit_counts(state: RunState) -> Counter:
    """Derive the bounded audit projection expected from one durable run state."""

    event_counts = Counter()
    events = state.get("events", [])
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, dict):
                continue
            event_counts[runtime_audit_event_type(event)] += 1
    return _expected_run_audit_counts_from_summary(state, event_counts)


def _expected_run_audit_counts_from_summary(
    summary: RunState, event_counts: Dict[str, int]
) -> Counter:
    """Derive expected audit counts from compact run metadata and event counts."""

    expected = Counter({"run_started": 1})
    for event_type, count in event_counts.items():
        normalized_type = str(event_type)
        count = max(0, int(count))
        if _promote_runtime_event(normalized_type):
            expected[normalized_type] += count
        elif normalized_type == "human_gate_resumed":
            expected["run_resumed"] += count
        elif normalized_type == "human_gate_waiting":
            expected["run_waiting"] += count
        elif normalized_type in {
            "run_cancel_requested",
            "run_cancelled",
            "run_interrupted",
        }:
            expected[normalized_type] += count

    status = str(summary.get("status", ""))
    if status == "cancel_requested":
        expected["run_cancel_requested"] = max(
            1, expected.get("run_cancel_requested", 0)
        )
    elif status in {"completed", "failed"}:
        expected[f"run_{status}"] += 1
    elif status == "waiting" and expected.get("run_waiting", 0) == 0:
        # A human_gate_waiting event already projects the terminal waiting
        # evidence. Do not count the current status a second time.
        expected["run_waiting"] = 1
    elif status == "interrupted" and expected.get("run_interrupted", 0) == 0:
        # Recovery persists run_interrupted in the run event stream; the
        # event itself is the terminal projection.
        expected["run_interrupted"] = 1
    elif status == "cancelled" and expected.get("run_cancelled", 0) == 0:
        expected["run_cancelled"] = 1
    return expected


def _terminal_checkpoint_timestamp(state: RunState) -> str:
    """A repair must reproduce the writer's row, never timestamp a stop anew."""
    events = state.get("events")
    marker = events[-1] if isinstance(events, list) and events else None
    status = state.get("status")
    if (status not in ("failed", "completed", "cancelled", "interrupted")
            or not isinstance(marker, dict) or marker.get("type") != f"run_{status}"
            or marker.get("node_id") != state.get("current_node")
            or not isinstance(marker.get("timestamp"), str) or not marker["timestamp"]):
        reason = "terminal failure" if status == "failed" else "terminal"
        raise ValueError(f"run {state['run_id']} is not waiting; {reason} evidence unavailable for audit repair")
    return marker["timestamp"]


def last_recorded_approval(state: RunState) -> Optional[bool]:
    index = _last_run_event_index(state, "human_gate_resumed")
    choice = state["events"][index].get("approved") if index is not None else None
    return choice if type(choice) is bool else None


def _last_run_event_timestamp(state: RunState, event_type: str) -> str:
    events = state.get("events", [])
    if not isinstance(events, list):
        return ""
    for event in reversed(events):
        if not isinstance(event, dict) or str(event.get("type", "")) != event_type:
            continue
        timestamp = event.get("timestamp", "")
        if timestamp:
            return str(timestamp)
    return ""


def _workflow_timeout_audit_event(
    state: RunState, workflow_id: str, workflow_version: str
) -> AuditEvent:
    event = {
        "type": "run_failed",
        "run_id": str(state.get("run_id", "")),
        "workflow_id": str(workflow_id),
        "workflow_version": str(workflow_version),
        "timestamp": _last_run_event_timestamp(state, "run_failed") or _now(),
        "error_code": "workflow_timeout",
    }
    return event


def _last_run_event_index(state: RunState, event_type: str) -> Optional[int]:
    events = state.get("events", [])
    if isinstance(events, list):
        for index in range(len(events) - 1, -1, -1):
            event = events[index]
            if isinstance(event, dict) and event.get("type") == event_type:
                return index
    return None


def _counter_differences(left: Counter, right: Counter) -> Dict[str, int]:
    """Return positive count differences without exposing event payloads."""

    return {
        event_type: count
        for event_type, count in (left - right).items()
        if count > 0
    }
