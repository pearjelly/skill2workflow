"""Evidence shared by decisions, recovery and operator reviews of a saved gate."""

from .models import is_local_run_id


MAX_REVIEW_TEXT_BYTES = 64 * 1024
TERMINAL_EVENTS = {f"run_{status}": status for status in ("completed", "failed", "cancelled", "interrupted")}


def latest_marker(state, kind, *, before=None, dated=False):
    """Find the last matching saved event strictly before a known index."""
    events = state.get("events")
    if isinstance(events, list):
        for index in range((len(events) if before is None else before) - 1, -1, -1):
            event = events[index]
            if isinstance(event, dict) and event.get("type") == kind and (not dated or event.get("timestamp")):
                return index, event
    return None, None


def gate_markers(waiting, resumed, node):
    return (isinstance(waiting, dict) and waiting.get("type") == "human_gate_waiting" and waiting.get("node_id") == node
            and isinstance(resumed, dict) and resumed.get("type") == "human_gate_resumed" and resumed.get("node_id") == node)


def gate_decision(waiting, resumed, node, *, invalid_choice=None):
    """Read a boolean choice from the same node in two adjacent saved event slots."""
    if not gate_markers(waiting, resumed, node):
        return None
    choice = resumed.get("approved")
    if type(choice) is bool:
        return choice
    if invalid_choice is not None:
        raise ValueError(invalid_choice)
    return None


def saved_events(state, invalid, limit):
    events = state.get("events") if isinstance(state, dict) else None
    if not isinstance(events, list) or not is_local_run_id(state.get("run_id")):
        raise ValueError(invalid)
    if len(events) > 100_000:
        raise ValueError(limit)
    return events


def declared_nodes(state, invalid, limit):
    workflow = state.get("workflow")
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise ValueError(invalid)
    if len(nodes) > 1000:
        raise ValueError(limit)
    result = {}
    for node in nodes:
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key or key in result or not isinstance(node.get("type"), str):
            raise ValueError(invalid)
        result[key] = node
    return result


def bounded_text(text, invalid, limit):
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError:
        raise ValueError(invalid) from None
    if size > MAX_REVIEW_TEXT_BYTES:
        raise ValueError(limit)
    return text
