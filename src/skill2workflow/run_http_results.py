"""Read-only, value-free interpretation of saved built-in HTTP node results."""

import json

from ._gate_evidence import MAX_REVIEW_TEXT_BYTES, bounded_text, declared_nodes, saved_events
from ._http_attempts import LOCAL_REQUEST_ERRORS, attempt_details
from .models import RUN_STATES
from ._operator_text import operator_text


SCHEMA_VERSION = "skill2workflow-run-http-results-0.1.0"
_UNAVAILABLE = "HTTP run result evidence is unavailable"
_LIMIT = "HTTP run result report exceeds the review limit"
_PHASE = dict.fromkeys(("node_started", "connector_started", "connector_failed", "connector_completed", "node_retrying"), "open")
_PHASE.update(node_completed="completed", node_failed="failed")
_MEANING = {
    "no_result": "no node result or connector start is recorded",
    "unconfirmed": "latest node outcome is unconfirmed",
    "response_received": "successful HTTP response recorded; business outcome not checked",
    "http_error": "provider returned an HTTP error",
    "assertion_matched": "JSON assertion matched",
    "assertion_mismatch": "JSON assertion did not match",
    "invalid_assertion_response": "response could not be evaluated as assertion JSON",
    "local_request_refused": "saved error indicates local request configuration was refused",
    "no_response_recorded": "connector failed without a recorded HTTP response",
}


def _outcome(kind, status, output, error):
    code = output.get("status_code")
    if "status_code" not in output and status == "failed" and not output:
        return ("local_request_refused" if error in LOCAL_REQUEST_ERRORS else "no_response_recorded"), None
    if type(code) is not int or not 100 <= code <= 599:
        return "unconfirmed", None
    if kind == "http":
        if status == "completed" and 200 <= code < 300 and not error:
            return "response_received", code
        if status == "failed" and code >= 400 and error == f"HTTP {code}":
            return "http_error", code
    else:
        count, matched = output.get("assertion_count"), output.get("matched")
        if type(count) is int and 1 <= count <= 16 and type(matched) is bool:
            if status == "completed" and matched and 200 <= code < 300 and not error:
                return "assertion_matched", code
            if status == "failed" and not matched:
                if code >= 400 and error == "http assertion request failed":
                    return "http_error", code
                if 200 <= code < 300:
                    if error == "http assertion did not match":
                        return "assertion_mismatch", code
                    if error == "http assertion response is invalid":
                        return "invalid_assertion_response", code
    return "unconfirmed", None


def _result(node_id, kind, results, phase):
    row = {"node_id": node_id, "connector": kind, "outcome": "unconfirmed", "http_status": None, "attempts": None}
    if node_id not in results:
        if phase is None:
            row["outcome"] = "no_result"
        return row
    result = results[node_id]
    if not isinstance(result, dict) or phase == "open":
        return row
    ref, status = result.get("connector"), result.get("status")
    output, attempts, error = result.get("output"), result.get("attempts"), result.get("error")
    if (not isinstance(ref, dict) or ref.get("id") != kind or status not in ("completed", "failed")
            or (phase is not None and phase != status) or not isinstance(output, dict)
            or (error is not None and not isinstance(error, str))
            or (attempts is not None and (type(attempts) is not int or not 1 <= attempts <= 10**9))):
        return row
    row["outcome"], row["http_status"] = _outcome(kind, status, output, error)
    if row["outcome"] != "unconfirmed":
        row["attempts"] = attempts
    return row


def build_run_http_results(state):
    return project_run_http_results(state)[0]


def project_run_http_results(state, *, attempts=False):
    """Build the public report and optionally the matching latest-visit details for text."""
    if not isinstance(state, dict):
        raise ValueError(_UNAVAILABLE)
    run_id, status = state.get("run_id"), state.get("status")
    results = state.get("node_results")
    if status not in RUN_STATES or not isinstance(results, dict):
        raise ValueError(_UNAVAILABLE)
    events = saved_events(state, _UNAVAILABLE, _LIMIT)
    bindings = {}
    for node_id, node in declared_nodes(state, _UNAVAILABLE, _LIMIT).items():
        if node["type"] == "tool_call":
            ref = node.get("connector")
            if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or not ref["id"]:
                raise ValueError(_UNAVAILABLE)
            if ref["id"] in ("http", "http_assert"):
                if len(node_id) > 512:
                    raise ValueError(_LIMIT)
                bindings[node_id] = ref["id"]

    # A node ID can be visited repeatedly. A new start can be durable even
    # while node_results still contains the preceding visit's success.
    # Walk back to the last visit per HTTP node while checking older event types.
    phases, starts = {}, {}
    pending = set(bindings)
    for offset, event in enumerate(reversed(events), 1):
        tag = event.get("type") if isinstance(event, dict) else None
        if not isinstance(tag, str):
            raise ValueError(_UNAVAILABLE)
        if pending and isinstance(node := event.get("node_id"), str) and node in pending:
            if node not in phases and (phase := _PHASE.get(tag)):
                phases[node] = phase
            if tag == "node_started":
                starts[node] = len(events) - offset
                pending.remove(node)
            elif not attempts and node in phases:
                pending.remove(node)
    report = {"schema_version": SCHEMA_VERSION, "run_id": run_id, "run_status": status,
              "nodes": [_result(key, kind, results, phases.get(key)) for key, kind in bindings.items()]}
    bounded_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", _UNAVAILABLE, _LIMIT)
    return report, attempt_details(report["nodes"], events, starts) if attempts else None


def render_run_http_results(report, *, events=(), details=None):
    if details is None:
        details = attempt_details(report["nodes"], events)
    compact = [f"Run {report['run_id']}: {report['run_status']}", "Saved HTTP node results (workflow order):"]
    if not report["nodes"]:
        compact.append("  No built-in HTTP tool nodes in this workflow.")
    lines = list(compact)
    for row in report["nodes"]:
        parts = ([f"HTTP {row['http_status']}"] if row["http_status"] is not None else []) + [_MEANING[row["outcome"]]]
        if (row["attempts"] or 0) > 1:
            parts[0] = f"final attempt {row['attempts']}: " + parts[0]
        elif row["attempts"] is not None:
            parts.append(f"attempts: {row['attempts']}")
        lines.append(f"  {operator_text(row['node_id'])} ({row['connector']}): " + "; ".join(parts))
        compact.append(lines[-1])
        lines.extend("    " + detail for detail in details.get(row["node_id"], ()))
    footer = ["Missing response evidence does not prove a request was never sent. No request was replayed."]
    if any(details.values()):
        footer.insert(0, "Check provider records before replaying an action; earlier attempts may already have had effects.")
    text = "\n".join(lines + footer) + "\n"
    if len(lines) > len(compact) and len(text.encode("utf-8")) > MAX_REVIEW_TEXT_BYTES:
        text = "\n".join([*compact, "Attempt details omitted to fit the report limit.", *footer]) + "\n"
    return bounded_text(text, _UNAVAILABLE, _LIMIT)
