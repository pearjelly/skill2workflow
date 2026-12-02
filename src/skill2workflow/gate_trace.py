"""Describe the saved attempts between one observed decision and the next gate or stop."""

import json

from ._gate_evidence import bounded_text, declared_nodes, saved_events
from ._http_attempts import ConnectorVisit
from ._operator_text import operator_text
from ._runtime_limit import describe_runtime_limit, recorded_runtime_limit
from ._visit_limit import recorded_visit_limit


_INVALID = "gate trace unavailable: inconsistent or unsupported saved evidence"
_NO_DECISION = "no matching recorded decision at that waiting sequence; inspect the run without resubmitting"
_LIMIT = "gate trace exceeds the local review limit"
_STOPS = {"human_gate_waiting": "next_gate", "run_completed": "completed", "run_failed": "failed",
          "run_cancelled": "cancelled", "run_interrupted": "interrupted"}
_ATTEMPT_EVENTS = ("connector_started", "connector_completed", "connector_failed", "node_retrying")


def _event(events, index, nodes):
    event = events[index]
    key = event.get("node_id") if isinstance(event, dict) else None
    if not isinstance(key, str) or key not in nodes or not isinstance(event.get("type"), str):
        raise ValueError(_INVALID)
    if len(key) > 512:
        raise ValueError(_LIMIT)
    return event, key, nodes[key]


def build_gate_trace(state, waiting_sequence):
    """Use one saved document; never apply today's per-node result to a historical visit."""
    events = saved_events(state, _INVALID, _LIMIT)
    if type(waiting_sequence) is not int or not 1 <= waiting_sequence <= 10**9:
        raise ValueError(_INVALID)
    if waiting_sequence >= len(events):
        raise ValueError(_NO_DECISION)
    nodes = declared_nodes(state, _INVALID, _LIMIT)
    wait, gate, node = _event(events, waiting_sequence - 1, nodes)
    resume, resumed_node, _ = _event(events, waiting_sequence, nodes)
    if (wait["type"] != "human_gate_waiting" or node["type"] != "human_gate"
            or resume["type"] != "human_gate_resumed" or resumed_node != gate or type(resume.get("approved")) is not bool):
        raise ValueError(_NO_DECISION)

    attempts = []
    stop = {"kind": "open", "node_id": None, "sequence": None}
    visit = visiting = None
    for index in range(waiting_sequence + 1, len(events)):
        event, key, node = _event(events, index, nodes)
        tag, seq = event["type"], index + 1
        if tag in _STOPS:
            kind = _STOPS[tag]
            if kind == "next_gate":
                if node["type"] != "human_gate" or visit is not None:
                    raise ValueError(_INVALID)
            elif seq != len(events) or (kind == "completed" and (visit is not None or node["type"] != "end")):
                raise ValueError(_INVALID)
            if seq == len(events) and (state.get("current_node") != key
                    or state.get("status") != ("waiting" if kind == "next_gate" else kind)):
                raise ValueError(_INVALID)
            stop = {"kind": kind, "node_id": key, "sequence": seq}
            break
        if tag == "node_started":
            if visit is not None:
                raise ValueError(_INVALID)
            if node["type"] == "tool_call":
                binding = node.get("connector")
                connector = binding.get("id") if isinstance(binding, dict) else None
                if not isinstance(connector, str) or not connector:
                    raise ValueError(_INVALID)
                visit, visiting = ConnectorVisit(connector), key
        elif tag in _ATTEMPT_EVENTS or tag in ("node_failed", "node_completed"):
            if visit is None or visiting != key:
                if visit is None and node["type"] != "tool_call" and tag in ("node_failed", "node_completed"):
                    continue
                raise ValueError(_INVALID)
            visit.observe(event)
            if visit.phase == "inconsistent":
                raise ValueError(_INVALID)
            if tag == "connector_started":
                if len(attempts) >= 256:
                    raise ValueError(_LIMIT)
                attempts.append({"node_id": key,
                                 "connector": visit.kind if visit.kind in ("http", "http_assert", "manual") else "external",
                                 "attempt": visit.attempt, "start_sequence": seq, "finish_sequence": None,
                                 "outcome": "unconfirmed", "retry_sequence": None})
            elif tag == "node_retrying":
                attempts[-1]["retry_sequence"] = seq
            elif tag in ("connector_failed", "connector_completed"):
                attempts[-1].update(finish_sequence=seq, outcome=visit.phase)
            else:
                visit = visiting = None
        elif tag == "node_recovered":
            if (key != visiting or visit is None or visit.phase != "completed" or visit.attempt < 2
                    or type(event.get("attempt")) is not int or event["attempt"] != visit.attempt):
                raise ValueError(_INVALID)
        elif tag == "node_fallback":
            previous = events[index - 1]
            if (previous.get("type") != "node_failed" or previous.get("node_id") != key
                    or not attempts or attempts[-1]["node_id"] != key or attempts[-1]["outcome"] != "failed"):
                raise ValueError(_INVALID)
        elif tag != "run_cancel_requested":
            # A missing gate boundary or a newer event vocabulary must not
            # silently widen the slice or produce an empty-looking success.
            raise ValueError(_INVALID)
    else:
        if state.get("status") != "running":
            raise ValueError(_INVALID)

    report = {"schema_version": "skill2workflow-gate-trace-0.1.0", "run_id": state["run_id"], "gate_node": gate,
              "waiting_event_sequence": waiting_sequence, "approved": resume["approved"], "stop": stop,
              "attempts": attempts}
    bounded_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", _INVALID, _LIMIT)
    return report


def render_gate_trace(report, *, events=()):
    choice = "approved" if report["approved"] else "rejected"
    lines = [f"Run: {report['run_id']}",
             f"Gate {operator_text(report['gate_node'])}, waiting event #{report['waiting_event_sequence']}: {choice}",
             "Recorded connector attempts for this decision:"]
    for row in report["attempts"]:
        end = (f"{row['outcome']} at #{row['finish_sequence']}" if row["finish_sequence"] is not None
               else "no finish recorded; outcome unconfirmed")
        retry = f"; retry scheduled at #{row['retry_sequence']}" if row["retry_sequence"] is not None else ""
        lines.append(f"  {operator_text(row['node_id'])} ({row['connector']}), attempt {row['attempt']}: "
                     f"start #{row['start_sequence']}; {end}{retry}")
    if not report["attempts"]:
        lines.append("  No connector start recorded in this slice.")
    stop = report["stop"]
    if stop["kind"] == "open":
        lines.append("No next gate or terminal event recorded yet. Check again without resubmitting.")
    else:
        label = "Next gate" if stop["kind"] == "next_gate" else "Run " + stop["kind"]
        lines.append(f"{label}: {operator_text(stop['node_id'])} at #{stop['sequence']}.")
        if stop["kind"] == "failed" and events and stop["sequence"] == len(events):
            marker = events[-1]
            reason = recorded_runtime_limit(marker, stop["sequence"])
            if reason and "timeout_ms" in reason and marker.get("node_id") == stop["node_id"]:
                lines.append(describe_runtime_limit(reason))
            limit = recorded_visit_limit(marker)
            if (limit is not None and marker.get("node_id") == stop["node_id"] and limit == sum(
                    e.get("type") == "node_started" for e in events[report["waiting_event_sequence"] + 1:-1])):
                lines.append(f"This segment reached its limit of {limit} node visits. The next visit did not start.")
    lines.append("Runtime records do not prove provider writes or request counts. No request was replayed.")
    return bounded_text("\n".join(lines) + "\n", _INVALID, _LIMIT)
