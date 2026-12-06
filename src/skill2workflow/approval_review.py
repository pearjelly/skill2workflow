"""Read-only approval handoffs from bounded local or service run evidence."""

from __future__ import annotations

import re
import json
import shlex
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from ._operator_text import operator_text
from .control_plane import normalize_expected_waiting_sequence
from .dashboard import MAX_RUN_DETAIL_EVENTS, MAX_RUN_DETAIL_TEXT_CHARS
from .storage import SqliteRunStore


APPROVAL_REVIEW_SCHEMA_VERSION = "skill2workflow-approval-review-0.1.0"
APPROVAL_EFFECTS_SCHEMA_VERSION = "skill2workflow-approval-review-0.2.0"
APPROVAL_HTTP_CHECKS_SCHEMA_VERSION = "skill2workflow-approval-review-0.3.0"
SERVICE_APPROVAL_REVIEW_SCHEMA_VERSION = "skill2workflow-service-approval-review-0.1.0"
APPROVAL_OUTCOME_SCHEMA_VERSION = "skill2workflow-approval-outcome-0.1.0"
_RUN_ID = re.compile(r"run_[A-Za-z0-9_-]{1,123}")
_RUN_STATES = {"created", "running", "waiting", "completed", "failed", "cancelled", "interrupted"}
_REVIEW_FIELDS = ("run_id", "workflow_id", "workflow_version", "status", "current_node")
_SUPERSEDING_EVENTS = {
    "human_gate_resumed", "run_completed", "run_failed", "run_cancelled", "run_interrupted",
}


def local_run_inspection_argv(run_id: str, state_dir: str) -> List[str]:
    return ["skill2workflow", "control-run", run_id, "--state-dir", state_dir,
            "--storage", "sqlite", "--redacted"]


def local_approval_decision_argv(run_id: str, state_dir: str, waiting_sequence: int) -> List[str]:
    sequence = normalize_expected_waiting_sequence(waiting_sequence)
    return ["skill2workflow", "resume-published", run_id, "--state-dir", state_dir,
            "--storage", "sqlite", "--summary", "--expected-waiting-sequence", str(sequence)]


def build_approval_review(state_dir: Path, run_id: str, *, show_effects: bool = False,
                          http_request_checks: bool = False, source_hints=None) -> Dict[str, object]:
    """Return commands for an observed gate, without initializing state or deciding."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("approval review requires a valid run ID")
    try:
        directory = Path(state_dir).absolute()
        path_arg = str(directory)
        if len(path_arg.encode("utf-8")) > 4096:
            raise ValueError("state path is too long")
        reader = SqliteRunStore(directory, read_only=True)
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError("approval review unavailable") from None
    try:
        if http_request_checks or show_effects:
            snapshot = reader.get_approval_effects_projection(run_id, MAX_RUN_DETAIL_EVENTS,
                                                              include_input=http_request_checks)
        else:
            snapshot = reader.get_run_detail_projection(run_id, MAX_RUN_DETAIL_EVENTS)
        run = _review_run_fields(snapshot, run_id)
    except FileNotFoundError:
        raise FileNotFoundError("run not found") from None
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error):
        raise ValueError("approval review unavailable") from None

    sequence = _observed_waiting_sequence(snapshot)
    version = APPROVAL_EFFECTS_SCHEMA_VERSION if show_effects else APPROVAL_REVIEW_SCHEMA_VERSION
    report = _approval_report(
        APPROVAL_HTTP_CHECKS_SCHEMA_VERSION if http_request_checks else version, run, sequence,
        local_run_inspection_argv(run_id, path_arg),
        local_approval_decision_argv(run_id, path_arg, sequence) if sequence is not None else None,
    )
    if show_effects or http_request_checks:
        from .gate_preview import gate_effects, gate_effects_with_http_checks

        try:
            if http_request_checks:
                report["effects"], report["http_request_checks"] = (gate_effects_with_http_checks(
                    snapshot["workflow"], run, snapshot["saved_input"], source_hints=source_hints
                ) if sequence is not None else (None, None))
            else:
                report["effects"] = gate_effects(snapshot.get("workflow"), run) if sequence is not None else None
            _bound_effects_output(json.dumps(report, ensure_ascii=False, indent=2))
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise ValueError("approval effects unavailable; no decision commands generated") from None
    return report


def _bound_effects_output(text: str) -> None:
    if len(text.encode("utf-8")) + 1 > 64 * 1024:  # Include the CLI's trailing newline.
        raise ValueError("approval effects unavailable; no decision commands generated")


def build_service_approval_review(service_url: str, token_file: Path, run_id: str, *, form_file: Path = None) -> Dict[str, object]:
    """Fetch one authenticated detail and emit commands for its observed gate."""
    from .client.operations import fetch_run_detail, service_endpoint

    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("approval review requires a valid run ID")
    if (
        not isinstance(service_url, str)
        or len(service_url) > 4096
        or operator_text(service_url) != service_url
        or any(char.isspace() for char in service_url)
    ):
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    origin = service_endpoint(service_url, "/").rstrip("/")
    if len(origin) > 4096:
        raise ValueError("service URL must be an unambiguous HTTPS or loopback HTTP origin")
    try:
        token_path = Path(token_file).absolute()
        if len(str(token_path).encode("utf-8")) > 4096:
            raise ValueError("token file path is too long")
    except (OSError, TypeError, ValueError):
        raise ValueError("service auth token file path is unavailable") from None

    detail = fetch_run_detail(origin, token_path, run_id)
    try:
        raw_run, events = _service_detail_tail(detail, run_id)
        run = _review_run_fields(raw_run, run_id)
        count = raw_run["event_count"]
        # The detail endpoint truncates display identifiers. A saturated node
        # ID could be only a prefix, so it cannot establish an exact match.
        sequence = None
        if len(run["current_node"]) < MAX_RUN_DETAIL_TEXT_CHARS:
            sequence = _observed_waiting_sequence({**run, "event_count": count, "events": events})
    except (KeyError, TypeError, ValueError):
        raise ValueError("service approval review unavailable") from None

    target_args = [run_id, "--service-url", origin, "--auth-token-file", str(token_path)]
    inspect = ["skill2workflow", "service-show", *target_args]
    gate = None
    observed_visit = raw_run.get("approval_waiting_sequence", sequence)
    if run["status"] == "waiting" and (form_file is not None or "approval_waiting_sequence" in raw_run):
        from .client import WorkflowClient
        gate = WorkflowClient(origin, token_path).approval(run_id).gate
        if gate is None or gate.expected_waiting_sequence != observed_visit or sequence is not None and sequence != observed_visit:
            sequence = None
            gate = None
        else:
            sequence = gate.expected_waiting_sequence
    approve = (["skill2workflow", "service-resume", *target_args,
                "--expected-waiting-sequence", str(sequence)] if sequence is not None else None)
    if gate is not None and approve is not None:
        if gate.node.form_schema is not None:
            path = str(form_file.absolute()) if form_file is not None else "approval-form.json"
            if len(path.encode("utf-8")) > 4096 or operator_text(path) != path:
                raise ValueError("approval form file path is invalid")
            approve += ["--form-file", path]
        else:
            approve += ["--wait-ms", "30000"]
    schema = "skill2workflow-service-approval-review-0.2.0" if gate is not None else SERVICE_APPROVAL_REVIEW_SCHEMA_VERSION
    report = _approval_report(schema, run, sequence, inspect, approve)
    report["service_url"] = origin
    if gate is not None:
        from .domain.reviews import ServiceGateReview
        report["gate"] = gate.model_dump(exclude_unset=True)
        ServiceGateReview.model_validate(report)
    return report


def fetch_service_approval_outcome(service_url: str, token_file: Path, run_id: str,
                                   waiting_sequence: int, *, approved: bool) -> Dict[str, object]:
    """Look up an exact observed decision, without issuing or repairing it."""
    from .client.operations import fetch_run_approval_evidence

    sequence = _approval_outcome_sequence(run_id, waiting_sequence, approved)
    detail = fetch_run_approval_evidence(service_url, token_file, run_id, sequence)
    if detail.get("schema_version") == APPROVAL_OUTCOME_SCHEMA_VERSION:
        return _approval_outcome_report(run_id, sequence, detail["recorded_approved"], requested=approved)
    try:
        run, events = _service_detail_tail(detail, run_id)
        offset = sequence - (run["event_count"] - len(events) + 1)
        recorded = None
        if 0 <= offset < len(events) - 1:
            waiting, decision = events[offset:offset + 2]
            node = waiting.get("node_id")
            # The executor appends the decision immediately after its waiting
            # event. Never search forward by node ID: a later visit can reuse it.
            if (waiting["type"] == "human_gate_waiting" and decision["type"] == "human_gate_resumed"
                    and isinstance(node, str) and 0 < len(node) < MAX_RUN_DETAIL_TEXT_CHARS
                    and decision.get("node_id") == node and isinstance(decision.get("approved"), bool)):
                recorded = decision["approved"]
    except (KeyError, TypeError, ValueError):
        raise ValueError("approval outcome unavailable") from None
    return _approval_outcome_report(run_id, sequence, recorded, requested=approved)


def read_local_approval_outcome(state_dir: Path, run_id: str, waiting_sequence: int, *,
                                approved: bool) -> Dict[str, object]:
    """Check a recorded gate pair without a writer, scheduler lease or credentials."""
    sequence = _approval_outcome_sequence(run_id, waiting_sequence, approved)
    unavailable = "local approval outcome unavailable; check the existing SQLite state"
    try:
        reader = SqliteRunStore(state_dir, read_only=True)
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError(unavailable) from None
    try:
        recorded = reader.read_recorded_approval(run_id, sequence)
    except FileNotFoundError:
        raise FileNotFoundError("run not found") from None
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError(unavailable) from None
    return _approval_outcome_report(run_id, sequence, recorded, requested=approved)


def _approval_outcome_sequence(run_id: str, waiting_sequence: int, approved: bool) -> int:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("approval outcome requires a valid run ID")
    if not isinstance(approved, bool):
        raise ValueError("approved must be a boolean")
    return normalize_expected_waiting_sequence(waiting_sequence)


def _approval_outcome_report(run_id: str, sequence: int, recorded: Optional[bool], *,
                             requested: Optional[bool] = None) -> Dict[str, object]:
    status = "unconfirmed"
    if recorded is not None:
        status = "recorded" if requested is None or recorded == requested else "different_decision"
    return {
        "schema_version": APPROVAL_OUTCOME_SCHEMA_VERSION,
        "status": status,
        "run_id": run_id,
        "waiting_event_sequence": sequence,
        "decision_event_sequence": sequence + 1 if recorded is not None else None,
        "recorded_approved": recorded,
    }


def _service_detail_tail(detail: Dict[str, object], run_id: str):
    run, events, window = detail["run"], detail["events"], detail["window"]
    count = run["event_count"]
    if (
        run["run_id"] != run_id or type(count) is not int or count < 0
        or type(window["max_events"]) is not int or not 1 <= window["max_events"] <= MAX_RUN_DETAIL_EVENTS
        or not isinstance(events, list) or window["total"] != count or window["returned"] != len(events)
        or len(events) != min(count, window["max_events"]) or window["truncated"] != (len(events) < count)
        or any(type(event["sequence"]) is not int or event["sequence"] != count - len(events) + index + 1
               for index, event in enumerate(events))
    ):
        raise ValueError("inconsistent event tail")
    return run, events


def _review_run_fields(snapshot: Dict[str, object], run_id: str) -> Dict[str, str]:
    run = {field: snapshot[field] for field in _REVIEW_FIELDS}
    if run["run_id"] != run_id or run["status"] not in _RUN_STATES:
        raise ValueError("invalid review identity")
    if any(not isinstance(value, str) or len(value) > MAX_RUN_DETAIL_TEXT_CHARS for value in run.values()):
        raise ValueError("invalid review metadata")
    for value in run.values():
        value.encode("utf-8")
    return run


def _approval_report(
    schema: str, run: Dict[str, str], sequence: Optional[int],
    inspect: List[str], approve: Optional[List[str]],
) -> Dict[str, object]:
    commands = {"inspect_run": inspect}
    if approve is not None:
        status = "ready_for_review"
        commands.update(approve_run=approve, reject_run=approve + ["--reject"])
    else:
        status = "waiting_evidence_unavailable" if run["status"] == "waiting" else "not_waiting"
    return {
        "schema_version": schema,
        "status": status,
        "run": run,
        "waiting_event_sequence": sequence,
        "operator_commands": commands,
    }


def _observed_waiting_sequence(snapshot: Dict[str, object]) -> Optional[int]:
    if snapshot["status"] != "waiting" or not snapshot["current_node"]:
        return None
    # The storage reader verifies continuity and reads the status and tail in
    # one SQLite snapshot. Never treat a bounded tail position as an ordinal.
    for offset, event in enumerate(reversed(snapshot["events"])):
        event_type = event.get("type")
        if not isinstance(event_type, str) or event_type in _SUPERSEDING_EVENTS:
            return None
        if event_type == "human_gate_waiting":
            if event.get("node_id") != snapshot["current_node"]:
                return None
            try:
                return normalize_expected_waiting_sequence(snapshot["event_count"] - offset)
            except ValueError:
                return None
    return None


def _local_show_command(report, *options):
    inspect = report["operator_commands"]["inspect_run"]
    directory = inspect[inspect.index("--state-dir") + 1]
    return shlex.join(["skill2workflow", "show", report["run"]["run_id"], "--state-dir", directory,
                       "--storage", "sqlite", *options, "--format", "text"])


def render_approval_review_text(report: Dict[str, object], *, source_hints=None) -> str:
    """Render copyable POSIX-shell commands without writing terminal controls."""
    run = report["run"]
    commands = report["operator_commands"]
    if any(operator_text(arg) != arg for argv in commands.values() for arg in argv):
        raise ValueError("approval review path cannot be shown as a shell command; use --format json")
    origin = report.get("service_url")
    lines = [f"Service: {origin}"] if origin else []
    lines.extend([
        f"Run: {operator_text(run['run_id'])}",
        f"Workflow: {operator_text(run['workflow_id'])} @ {operator_text(run['workflow_version'])}",
        f"Run status: {run['status']}",
        f"Current node: {operator_text(run['current_node']) or 'none'}",
        "",
        "Inspect the run (read-only; POSIX shell command):",
        "  " + shlex.join(commands["inspect_run"]),
    ])
    if report["status"] == "ready_for_review":
        lines.extend(["", f"Observed waiting event: #{report['waiting_event_sequence']}"])
        if gate := report.get("gate"):
            node = gate["node"]
            quorum = node.get("quorum", {})
            lines.append(f"Approval gate {operator_text(node['id'])} · {gate['votes_recorded']}/{quorum.get('required', 1)} votes")
            if node.get("form_schema") is not None:
                form_path = commands["approve_run"][commands["approve_run"].index("--form-file") + 1]
                lines.append("Save the form answers in " + shlex.quote(form_path) + " using this JSON schema:")
                lines.append(json.dumps(node["form_schema"], ensure_ascii=True, sort_keys=True))
        if report.get("effects") is not None:
            from .gate_preview import render_gate_effect_lines

            lines.extend(["", "Possible effects before the next approval or stop:"])
            lines.extend(render_gate_effect_lines(report["effects"], http_checks=report.get("http_request_checks", ()),
                                                 source_hints=source_hints))
            if "http_request_checks" in report:
                references = any(branch.get("referenced_workflows") for branch in report["effects"].values())
                if not report["http_request_checks"] and not references:
                    lines.append("\nNo reachable HTTP requests before the next gate or stop.")
                lines.append("Checks use saved input and workflow policy only; deployment policy, credentials and "
                             "provider availability are unverified. To enforce these checks for your chosen branch, "
                             "append --require-ready-http-request to its decision command.")
            lines.extend(["", "Static paths only. Attempts are not confirmed requests or provider effects.",
                          "Review destinations and payloads separately; no decision or request was sent.", ""])
        lines.extend([
            ("Review the business request and confirm the service above before choosing one decision."
             if origin else
             "Review the business request before choosing one decision. Run these only with the service stopped."),
            "Approve:",
            "  " + shlex.join(commands["approve_run"]),
            "Reject:",
            "  " + shlex.join(commands["reject_run"]),
        ])
        if report.get("effects") is not None:
            lines.extend(["", "After deciding, inspect the recorded attempts for this gate (read-only):",
                          "  " + _local_show_command(report, "--gate-trace", str(report["waiting_event_sequence"]))])
    elif report["status"] == "waiting_evidence_unavailable":
        lines.extend(["", "Matching waiting-gate evidence is unavailable. No decision command was generated."])
    else:
        lines.extend(["", "This run is not waiting. No decision command was generated."])
        if "effects" in report:
            lines.extend(["", "Find earlier gate visits (read-only):", "  " + _local_show_command(report, "--list-gates")])
    text = "\n".join(lines)
    if "effects" in report:
        _bound_effects_output(text)
    return text
