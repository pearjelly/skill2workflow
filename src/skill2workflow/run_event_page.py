"""Bounded, redacted event windows for a run on the self-hosted service."""

import json
import re

from ._operator_text import operator_text
from ._runtime_limit import describe_runtime_limit, recorded_runtime_limit
from .dashboard import MAX_RUN_DETAIL_EVENTS, MAX_RUN_DETAIL_TEXT_CHARS, redacted_run_event


SCHEMA = "skill2workflow-run-event-page-0.1.0"
EXPLAINED_SCHEMA = "skill2workflow-run-event-page-0.2.0"
DEFAULT_LIMIT = 25
MAX_BYTES = 64 * 1024
_INVALID = "run event page unavailable"
_STATES = ("created", "running", "waiting", "completed", "failed", "cancelled", "interrupted")
_STRINGS = {"type", "node_id", "timestamp", "connector_id", "connector_kind", "connector_status"}
_NUMBERS = {"attempt", "max_attempts"}
_FIELDS = _STRINGS | _NUMBERS | {"sequence", "has_error", "approved"}


class EventCursorError(ValueError):
    """The named run no longer contains the requested boundary."""


def checked_options(limit, before_sequence):
    if type(limit) is not int or not 1 <= limit <= MAX_RUN_DETAIL_EVENTS:
        raise ValueError("event limit must be an integer from 1 to 50")
    if before_sequence is not None and (type(before_sequence) is not int or not 1 <= before_sequence <= 10**9):
        raise ValueError("event cursor must be an integer from 1 to 1000000000")


def parse_event_query(query):
    # Ignore unrelated legacy detail queries; once the selector is present
    # the entire request must match this profile (including on mixed profiles).
    if not re.search(r"(?:^|&)event_page(?:=|&|$)", query):
        return None
    values = {}
    if len(query) > 80:
        raise ValueError("invalid event page query")
    for field in query.split("&") if query else ():
        match = re.fullmatch(r"(event_page|limit|before_sequence)=([1-9][0-9]{0,9})", field)
        if not match or match[1] in values:
            raise ValueError("invalid event page query")
        values[match[1]] = int(match[2])
    if values.get("event_page") not in (1, 2):
        raise ValueError("invalid event page profile")
    limit, before = values.get("limit", DEFAULT_LIMIT), values.get("before_sequence")
    checked_options(limit, before)
    return {"limit": limit, "before_sequence": before, "explain_stop": values["event_page"] == 2}


def _bounded(text):
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("run event page exceeds 64 KiB; request fewer events")
    return text


def build_event_page(store, run_id, *, limit, before_sequence, explain_stop=False):
    status, total, rows = store.read_event_window(run_id, limit=limit, before_sequence=before_sequence,
                                                 check_terminal_node=explain_stop)
    first = rows[0][0] if rows else 0
    report = {"schema_version": SCHEMA, "run_id": run_id, "run_status": status,
              "events": [{key: value for key, value in redacted_run_event(event, sequence).items() if key in _FIELDS}
                         for sequence, event in rows],
              "window": {"limit": limit, "before_sequence": before_sequence, "total": total,
                         "next_before_sequence": first if first > 1 else None}}
    if explain_stop:
        report["schema_version"] = EXPLAINED_SCHEMA
        report["runtime_limit"] = (recorded_runtime_limit(rows[-1][1], total)
                                   if status == "failed" and rows and rows[-1][0] == total else None)
    validate_event_page(report, run_id, limit=limit, before_sequence=before_sequence, explain_stop=explain_stop)
    return report


def validate_event_page(report, run_id, *, limit, before_sequence, explain_stop=False):
    """Bind every returned ordinal and continuation to the requested run/window."""
    checked_options(limit, before_sequence)
    fields = {"schema_version", "run_id", "run_status", "events", "window"}
    if explain_stop:
        fields.add("runtime_limit")
    if (not isinstance(report, dict) or set(report) != fields
            or report["schema_version"] != (EXPLAINED_SCHEMA if explain_stop else SCHEMA)
            or report["run_id"] != run_id or report["run_status"] not in _STATES):
        raise ValueError(_INVALID)
    window, events = report["window"], report["events"]
    if not isinstance(window, dict) or set(window) != {"limit", "before_sequence", "total", "next_before_sequence"}:
        raise ValueError(_INVALID)
    total, cursor, next_cursor = window["total"], window["before_sequence"], window["next_before_sequence"]
    if (type(total) is not int or not 0 <= total <= 10**9 or type(window["limit"]) is not int or window["limit"] != limit
            or type(cursor) is not type(before_sequence) or cursor != before_sequence
            or (cursor is not None and cursor > total + 1) or not isinstance(events, list)):
        raise ValueError(_INVALID)
    upper = total if cursor is None else cursor - 1
    first = upper - min(upper, limit) + 1
    if (len(events) != min(upper, limit) or (next_cursor is not None and type(next_cursor) is not int)
            or next_cursor != (first if first > 1 else None)):
        raise ValueError(_INVALID)
    for sequence, event in enumerate(events, first):
        if (not isinstance(event, dict) or not {"type", "has_error", "sequence"} <= event.keys() <= _FIELDS
                or type(event["sequence"]) is not int or event["sequence"] != sequence
                or type(event["has_error"]) is not bool or not event["type"]
                or ("approved" in event and type(event["approved"]) is not bool)
                or any(not isinstance(event[k], str) or len(event[k]) > MAX_RUN_DETAIL_TEXT_CHARS for k in _STRINGS & event.keys())
                or any(type(event[k]) is not int or not 0 <= event[k] <= 10**9 for k in _NUMBERS & event.keys())):
            raise ValueError(_INVALID)
    reason = report.get("runtime_limit")
    if reason is not None:
        last = events[-1] if events else {}
        if (not isinstance(reason, dict) or type(reason.get("sequence")) is not int or reason["sequence"] != total
                or report["run_status"] != "failed" or last.get("sequence") != total
                or last.get("type") != "run_failed" or last.get("has_error") is not True
                or reason != recorded_runtime_limit({**reason, "type": "run_failed", "error_code": reason.get("code")}, total)):
            raise ValueError(_INVALID)
    _bounded(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


def render_event_page(report):
    events, window = report["events"], report["window"]
    lines = [f"Run {operator_text(report['run_id'])}: {report['run_status']} (current status)"]
    if events:
        lines.append(f"Events #{events[0]['sequence']}–#{events[-1]['sequence']} of {window['total']}, oldest first:")
    else:
        lines.append("No events in this window.")
    pending = None
    for event in events:
        kind, seq = event["type"], event["sequence"]
        label = operator_text(kind)
        if kind in ("connector_started", "connector_failed", "connector_completed"):
            connector = event.get("connector_id")
            connector = connector if connector in ("http", "http_assert", "manual") else "connector"
            attempt = f"attempt {event['attempt']}" if event.get("attempt") else "attempt"
            label = f"{connector} {attempt} {kind.split('_')[1]}"
        elif kind == "node_retrying":
            label = "retry scheduled (not another recorded start)"
        elif kind == "human_gate_resumed" and "approved" in event:
            label = "gate approved" if event["approved"] else "gate rejected"
        node = operator_text(event.get("node_id", ""))
        lines.append(f"  #{seq} {node}: {label}" if node else f"  #{seq} {label}")
        if pending is not None and kind in ("run_interrupted", "run_failed", "run_cancelled"):
            stop = {"run_interrupted": "interruption", "run_failed": "failure", "run_cancelled": "cancellation"}[kind]
            lines.append(f"    No connector finish recorded between start #{pending} and {stop} #{seq}.")
            if kind != "run_interrupted":
                lines.append("    Check the provider's operation record before repeating the request.")
        if kind != "run_cancel_requested":
            pending = seq if kind == "connector_started" else None
    if window["before_sequence"] is not None and window["before_sequence"] <= window["total"]:
        lines.append("Later events are not shown on this page.")
    elif pending is not None:
        lines.append(f"No connector finish recorded after start #{pending} in this snapshot.")
    if window["next_before_sequence"] is not None:
        lines.append(f"Earlier events: use --before-sequence {window['next_before_sequence']} for this run.")
    if report["run_status"] == "interrupted":
        lines.append("Check the provider's operation record before any follow-up; interruption does not undo an effect.")
    if report.get("runtime_limit") is not None:
        lines.append(describe_runtime_limit(report["runtime_limit"]))
    elif report["run_status"] == "failed" and events and events[-1]["sequence"] == window["total"]:
        if "runtime_limit" in report:
            lines.append("No recognized runtime limit is recorded on the final event.")
        elif events[-1]["has_error"] and events[-1]["type"] == "run_failed":
            lines.append("To check for a recorded deadline or visit limit, add --explain-stop.")
    lines.append("Runtime events are not provider receipts. No request was replayed.")
    return _bounded("\n".join(lines) + "\n")
