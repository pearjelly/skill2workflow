"""Discover individual gate visits from a saved run without inferring any choice."""

import json
from collections import deque

from ._gate_evidence import bounded_text, declared_nodes, saved_events
from ._operator_text import operator_text


_INVALID = "gate history unavailable: inconsistent or unsupported saved evidence"
_LIMIT = "gate history exceeds the local review limit"
_STOP = {"run_cancelled": "cancelled", "run_failed": "failed", "run_interrupted": "interrupted",
         "run_completed": "completed"}
_PAGE_SIZE = 10


def build_gate_history(state, before=None):
    """Index waiting ordinals, not distinct node IDs, global audit rows or the latest node results."""
    events = saved_events(state, _INVALID, _LIMIT)
    nodes = declared_nodes(state, _INVALID, _LIMIT)
    run_status, current = state.get("status"), state.get("current_node")
    if (run_status not in ("created", "running", "waiting", *_STOP.values())
            or not isinstance(current, str) or current not in nodes
            or (before is not None and (type(before) is not int or not 1 <= before <= 10**9))):
        raise ValueError(_INVALID)

    # Validate the full gate history even on a later page. Retain only the
    # newest eligible rows; appending new waits cannot shift an older cursor.
    page = deque(maxlen=_PAGE_SIZE)
    total = eligible = 0
    pending = None

    def record(status, decision_sequence=None):
        nonlocal total, eligible, pending
        wait_seq, key = pending
        total += 1
        if before is None or wait_seq < before:
            eligible += 1
            page.append({"gate_node": key, "waiting_event_sequence": wait_seq, "status": status,
                         "decision_event_sequence": decision_sequence})
        pending = None

    for seq, event in enumerate(events, 1):
        tag = event.get("type") if isinstance(event, dict) else None
        if not isinstance(tag, str) or not tag:
            raise ValueError(_INVALID)
        key = event.get("node_id")
        if tag == "human_gate_waiting":
            if pending is not None or not isinstance(key, str) or nodes.get(key, {}).get("type") != "human_gate":
                raise ValueError(_INVALID)
            if len(key) > 512:
                raise ValueError(_LIMIT)
            pending = (seq, key)
        elif tag == "human_gate_resumed":
            if pending != (seq - 1, key) or type(event.get("approved")) is not bool:
                raise ValueError(_INVALID)
            record("approved" if event["approved"] else "rejected", seq)
        elif tag in _STOP:
            if seq != len(events) or _STOP[tag] != run_status or current != key:
                raise ValueError(_INVALID)
            if pending is not None:
                if key != pending[1] or tag == "run_completed":
                    raise ValueError(_INVALID)
                record("stopped_without_decision")
        elif pending is not None and not (tag == "run_cancel_requested" and key == pending[1]):
            # In particular an unrelated later resume must never complete this visit.
            raise ValueError(_INVALID)

    if run_status == "waiting":
        if pending != (len(events), current):
            raise ValueError(_INVALID)
        record("waiting")
    elif pending is not None:
        raise ValueError(_INVALID)
    elif run_status == "created" and events:
        raise ValueError(_INVALID)
    elif run_status in ("completed", "cancelled", "interrupted") and (
            not events or events[-1]["type"] != "run_" + run_status):
        raise ValueError(_INVALID)
    # Older executor step-budget failures can lack a final run_failed event.
    # Previously recorded decision pairs still stand; without a stop event
    # we never describe an unresolved wait as stopped_without_decision.

    visits = list(reversed(page))
    report = {"schema_version": "skill2workflow-gate-history-0.1.0", "run_id": state["run_id"],
              "run_status": run_status, "total_visits": total, "visits": visits,
              "next_before_waiting_sequence": visits[-1]["waiting_event_sequence"] if eligible > len(visits) else None}
    bounded_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", _INVALID, _LIMIT)
    return report


def render_gate_history(report):
    lines = [f"Run: {report['run_id']} ({report['run_status']})",
             f"Recorded gate visits: {report['total_visits']} total. Newest first."]
    if not report["visits"]:
        lines.append("No gate visits on this page." if report["total_visits"] else "No human gate visits recorded.")
    for visit in report["visits"]:
        n, key = visit["waiting_event_sequence"], operator_text(visit["gate_node"])
        status = visit["status"]
        if visit["decision_event_sequence"] is not None:
            note = f"{status} at #{visit['decision_event_sequence']}; inspect with --gate-trace {n}"
        elif status == "waiting":
            note = "waiting; review the current gate before deciding"
        else:
            note = "run stopped while waiting; no decision recorded"
        lines.append(f"  #{n}  {key}: {note}")
    if report["next_before_waiting_sequence"] is not None:
        lines.append(f"Older visits: --list-gates --before-waiting-sequence {report['next_before_waiting_sequence']}")
    return bounded_text("\n".join(lines) + "\n", _INVALID, _LIMIT)
